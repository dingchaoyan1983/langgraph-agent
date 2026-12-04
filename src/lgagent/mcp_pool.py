import asyncio
import logging
import re
import time

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from .mcp_config import McpServer, RejectedUrl, check_url

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 15.0
CLOSE_TIMEOUT = 5.0
RETRY_AFTER = 60.0
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _reason(err: BaseException) -> str:
    """What may be logged about a failure: our own URL rejections, else only the type, since library messages can echo URLs."""
    while isinstance(err, BaseExceptionGroup):
        err = err.exceptions[0]
    return str(err) if isinstance(err, RejectedUrl) else type(err).__name__


class _Connection:
    """One MCP session. A task of its own opens and closes it, because the session's cancel scopes must be left by the task that entered them, and Runs come and go on theirs."""

    def __init__(self, server: McpServer):
        self._stop = asyncio.Event()
        self._ready: asyncio.Future[list[BaseTool]] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._own(server))

    async def _own(self, server: McpServer) -> None:
        client = MultiServerMCPClient({server.name: server.connection}, tool_name_prefix=True)
        try:
            async with client.session(server.name) as session:
                tools = await load_mcp_tools(session, server_name=server.name, tool_name_prefix=True)
                self._ready.set_result(tools)
                await self._stop.wait()
        except Exception as err:
            if self._ready.done():
                logger.warning("mcp server %s disconnected: %s", server.name, _reason(err))
            else:
                self._ready.set_exception(err)

    @property
    def alive(self) -> bool:
        return not self.task.done()

    async def tools(self, timeout: float) -> list[BaseTool]:
        return await asyncio.wait_for(asyncio.shield(self._ready), timeout)

    async def close(self) -> None:
        if self._ready.done():
            self._stop.set()
        else:
            self.task.cancel()
        done, _ = await asyncio.wait({self.task}, timeout=CLOSE_TIMEOUT)
        if not done:  # a server that does not answer the disconnect must not hold the engine's shutdown
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


class McpPool:
    """MCP connections kept open for the life of the engine, one per user, server and config. shortcut: nothing is closed before the engine is, so a long-lived engine with many users needs idle eviction."""

    def __init__(self, *, allow_private_urls: bool, connect_timeout: float = CONNECT_TIMEOUT, retry_after: float = RETRY_AFTER):
        self._allow_private_urls = allow_private_urls
        self._connect_timeout = connect_timeout
        self._retry_after = retry_after
        self._connections: dict[tuple[str, str, str], _Connection] = {}
        self._failed: dict[tuple[str, str, str], float] = {}

    async def tools(self, user_id: str, servers: list[McpServer], reserved: set[str]) -> list[BaseTool]:
        """The user's MCP tools, skipping servers that fail and tools whose name the model API would refuse or that clash with `reserved` or an earlier tool."""
        loaded = await asyncio.gather(*(self._load(user_id, s) for s in servers))
        names, tools = set(reserved), []
        for server_tools in loaded:
            for tool in server_tools:
                if not TOOL_NAME.fullmatch(tool.name) or tool.name in names:
                    logger.warning("mcp tool %s skipped: unusable or duplicate name", tool.name)
                    continue
                names.add(tool.name)
                tools.append(tool)
        return tools

    async def _load(self, user_id: str, server: McpServer) -> list[BaseTool]:
        key = (user_id, server.name, server.digest)
        failed_at = self._failed.get(key)
        if failed_at is not None and time.monotonic() - failed_at < self._retry_after:
            return []
        connection = self._connections.get(key)
        if connection is None or not connection.alive:
            try:
                if server.personal:
                    await check_url(server.connection["url"], allow_private=self._allow_private_urls)
            except Exception as err:
                return self._fail(key, server, err)
            # Another Run may have connected while the URL was being checked.
            connection = self._connections.get(key)
            if connection is None or not connection.alive:
                connection = self._connections[key] = _Connection(server)
                for old in [k for k in self._connections if k[:2] == key[:2] and k != key]:
                    await self._connections.pop(old).close()
        try:
            tools = await connection.tools(self._connect_timeout)
        except Exception as err:
            self._connections.pop(key, None)
            await connection.close()
            return self._fail(key, server, err)
        self._failed.pop(key, None)
        return tools

    def _fail(self, key: tuple[str, str, str], server: McpServer, err: BaseException) -> list[BaseTool]:
        self._failed[key] = time.monotonic()
        logger.warning("mcp server %s failed: %s", server.name, _reason(err))
        return []

    async def close(self) -> None:
        connections = list(self._connections.values())
        self._connections.clear()
        self._failed.clear()
        await asyncio.gather(*(c.close() for c in connections))
