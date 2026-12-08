import asyncio
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.client.streamable_http import create_mcp_http_client

from .mcp_config import McpServer, RejectedUrl, check_url
from .mcp_credentials import CredentialStore, UserTokenStorage
from .mcp_oauth import (
    Attempt,
    AuthFailed,
    NeedsAuth,
    build_auth,
    refuse_callback,
    refuse_redirect,
    seed_client,
    state_of,
)
from .tools import ToolKind

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 15.0
CLOSE_TIMEOUT = 5.0
RETRY_AFTER = 60.0
ATTEMPT_TTL = 600.0
# The error codes of RFC 6749 section 4.1.2.1; anything else in a callback is text from the server and is not repeated.
OAUTH_ERRORS = {"invalid_request", "unauthorized_client", "access_denied", "unsupported_response_type", "invalid_scope", "server_error", "temporarily_unavailable"}
AUTHORIZE_TIMEOUT = 30.0
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/callback"
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

Key = tuple[str, str, str]


def _leaf(err: BaseException) -> BaseException:
    while isinstance(err, BaseExceptionGroup):
        err = err.exceptions[0]
    return err


def _reason(err: BaseException) -> str:
    """What may be logged about a failure: our own URL rejections, else only the type, since library messages can echo URLs."""
    err = _leaf(err)
    return str(err) if isinstance(err, RejectedUrl) else type(err).__name__


def guarded_client(headers=None, timeout=None, auth=None):
    """An HTTP client that checks every request, redirects and OAuth discovery included, against the rules for personal servers.
    shortcut: the address is resolved at each check and again by the connection, so DNS rebinding is still possible."""
    client = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)

    async def check(request) -> None:
        await check_url(str(request.url), allow_private=False)

    client.event_hooks["request"].append(check)
    return client


class _Connection:
    """One MCP session. A task of its own opens and closes it, because the session's cancel scopes must be left by the task that entered them, and Runs come and go on theirs."""

    def __init__(self, server: McpServer, auth=None, guarded: bool = False):
        self._stop = asyncio.Event()
        self._ready: asyncio.Future[list[BaseTool]] = asyncio.get_running_loop().create_future()
        # Nobody may ever wait for a failed attempt; reading the exception here keeps asyncio from warning about it.
        self._ready.add_done_callback(lambda f: f.cancelled() or f.exception())
        self._connection = {
            **server.connection,
            **({"auth": auth} if auth else {}),
            **({"httpx_client_factory": guarded_client} if guarded else {}),
        }
        self.task = asyncio.create_task(self._own(server))

    @property
    def ready(self) -> asyncio.Future:
        return self._ready

    async def _own(self, server: McpServer) -> None:
        client = MultiServerMCPClient({server.name: self._connection}, tool_name_prefix=True)
        try:
            async with client.session(server.name) as session:
                tools = await load_mcp_tools(session, server_name=server.name, tool_name_prefix=True)
                for tool in tools:  # a tool's name only says which server it is from when the server's own name has no underscore in it
                    tool.metadata = {**(tool.metadata or {}), **ToolKind("mcp", server.name).as_dict()}
                self._ready.set_result(tools)
                await self._stop.wait()
        except Exception as err:
            if self._ready.done():
                logger.warning("mcp server %s disconnected: %s", server.name, _reason(err))
            else:
                self._ready.set_exception(err)
        finally:
            if not self._ready.done():  # cancelled before it was ready: whoever waits must hear that
                self._ready.set_exception(ConnectionError("closed before it was ready"))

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

    def __init__(
        self,
        *,
        allow_private_urls: bool,
        credentials: CredentialStore | None = None,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
        connect_timeout: float = CONNECT_TIMEOUT,
        retry_after: float = RETRY_AFTER,
        attempt_ttl: float = ATTEMPT_TTL,
    ):
        self._allow_private_urls = allow_private_urls
        self._credentials = credentials
        self._redirect_uri = redirect_uri
        self._connect_timeout = connect_timeout
        self._retry_after = retry_after
        self._attempt_ttl = attempt_ttl
        self._connections: dict[Key, _Connection] = {}
        self._failed: dict[Key, float] = {}
        # One pending authorization per (user, server name): its state, the connection waiting on the callback, and the pool key.
        self._attempts: dict[tuple[str, str], tuple[Attempt, _Connection, Key]] = {}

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

    def state(self, user_id: str, server: McpServer) -> str:
        key = (user_id, server.name, server.digest)
        connection = self._connections.get(key)
        if connection and connection.alive:
            return "connected"
        failed_at = self._failed.get(key)
        return "failed" if failed_at is not None and time.monotonic() - failed_at < self._retry_after else "idle"

    def _storage(self, user_id: str, server: McpServer) -> UserTokenStorage:
        if self._credentials is None:
            raise RuntimeError("OAuth needs a credential store")
        return self._credentials.storage(user_id, server.name, server.url)

    async def _load(self, user_id: str, server: McpServer) -> list[BaseTool]:
        key = (user_id, server.name, server.digest)
        failed_at = self._failed.get(key)
        if failed_at is not None and time.monotonic() - failed_at < self._retry_after:
            return []
        connection = self._connections.get(key)
        if connection is None or not connection.alive:
            try:
                auth = None
                if server.personal:
                    await check_url(server.url, allow_private=self._allow_private_urls)
                if server.oauth is not None:
                    storage = self._storage(user_id, server)
                    await seed_client(server, storage, self._redirect_uri)
                    auth = build_auth(server, storage, self._redirect_uri, refuse_redirect, refuse_callback)
            except Exception as err:
                return self._fail(key, server, err)
            # Another Run may have connected while the URL was being checked.
            connection = self._connections.get(key)
            if connection is None or not connection.alive:
                connection = _Connection(server, auth, guarded=server.personal and not self._allow_private_urls)
                await self._install(key, connection)
        try:
            tools = await connection.tools(self._connect_timeout)
        except Exception as err:
            if self._connections.get(key) is connection:
                del self._connections[key]
            await connection.close()
            if server.oauth is not None and isinstance(_leaf(err), NeedsAuth):
                # The credential is dead: forget it, so the next Run asks the user instead of trying again.
                await self._credentials.clear_tokens(user_id, server.name, server.url)
            return self._fail(key, server, err)
        self._failed.pop(key, None)
        return tools

    async def _install(self, key: Key, connection: _Connection) -> None:
        """Make `connection` the one for `key`, closing whatever it replaces, including connections made for an older config of the same server."""
        previous = self._connections.get(key)
        self._connections[key] = connection
        self._failed.pop(key, None)
        stale = [self._connections.pop(k) for k in [k for k in self._connections if k[:2] == key[:2] and k != key]]
        await asyncio.gather(*(c.close() for c in [*stale, *([previous] if previous and previous is not connection else [])]))

    def _fail(self, key: Key, server: McpServer, err: BaseException) -> list[BaseTool]:
        self._failed[key] = time.monotonic()
        logger.warning("mcp server %s failed: %s", server.name, _reason(err))
        return []

    def _drop(self, user_id: str, name: str, connection: _Connection) -> None:
        """Forget a pending authorization, but only this one: a newer attempt for the same server stays."""
        entry = self._attempts.get((user_id, name))
        if entry and entry[1] is connection:
            del self._attempts[(user_id, name)]

    async def authorize(self, user_id: str, server: McpServer) -> str | None:
        """Start an authorization and return the URL the user must open; None when the server is already authorized.
        A call that replaces an earlier one for the same server ends that one."""
        key = (user_id, server.name, server.digest)
        attempt = Attempt(self._attempt_ttl)
        storage = self._storage(user_id, server)
        await seed_client(server, storage, self._redirect_uri)
        auth = build_auth(server, storage, self._redirect_uri, attempt.redirect, attempt.wait_callback)
        connection = _Connection(server, auth, guarded=server.personal and not self._allow_private_urls)
        # No await between taking the slot and registering, so two calls cannot both think they are the only one.
        previous = self._attempts.get((user_id, server.name))
        self._attempts[(user_id, server.name)] = (attempt, connection, key)
        if previous:
            await previous[1].close()
        done, _ = await asyncio.wait({attempt.url, connection.ready}, timeout=AUTHORIZE_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        if attempt.url in done:
            return attempt.url.result()
        self._drop(user_id, server.name, connection)
        if connection.ready in done and connection.ready.exception() is None:
            await self._install(key, connection)
            return None
        reason = _reason(connection.ready.exception()) if connection.ready in done else "the server did not answer in time"
        await connection.close()
        raise AuthFailed(f"could not start the authorization: {reason}")

    async def complete(self, user_id: str, name: str, callback_url: str) -> None:
        """Hand the callback URL the browser ended up on to the pending authorization and wait until the server is connected."""
        entry = self._attempts.get((user_id, name))
        if entry is None:
            raise AuthFailed("no authorization in progress")
        attempt, connection, key = entry
        query = parse_qs(urlsplit(callback_url).query)
        if "error" in query:
            self._drop(user_id, name, connection)
            await connection.close()
            code = query["error"][0]
            raise AuthFailed(f"the server refused: {code}" if code in OAUTH_ERRORS else "the server refused the authorization")
        code, state = (query.get(k, [None])[0] for k in ("code", "state"))
        if not code or not state:
            raise AuthFailed("the callback URL has no code and state")
        if not connection.alive or attempt.callback.cancelled():
            self._drop(user_id, name, connection)
            await connection.close()
            raise AuthFailed("the authorization expired, start it again")
        if attempt.callback.done():
            raise AuthFailed("this authorization is already being completed")
        attempt.callback.set_result((code, state))
        try:
            await connection.tools(AUTHORIZE_TIMEOUT)
        except Exception as err:
            self._drop(user_id, name, connection)
            await connection.close()
            raise AuthFailed(f"authorization failed: {_reason(err)}") from None
        self._drop(user_id, name, connection)
        await self._install(key, connection)

    async def complete_by_state(self, callback_url: str) -> None:
        """Like `complete`, for a browser that came back on its own: the one-time `state` in the URL tells whose authorization it is."""
        state = state_of(callback_url)
        for (user_id, name), (attempt, _, _) in list(self._attempts.items()):
            if state and attempt.state == state:
                return await self.complete(user_id, name, callback_url)
        raise AuthFailed("no authorization in progress")

    async def cancel(self, user_id: str, name: str) -> None:
        entry = self._attempts.pop((user_id, name), None)
        if entry:
            await entry[1].close()

    async def check(self, url: str) -> None:
        """Raises `RejectedUrl` when a personal server may not be called at this URL."""
        await check_url(url, allow_private=self._allow_private_urls)

    async def forget(self, user_id: str, name: str) -> None:
        """For a server that is gone: ends its pending authorization, closes the user's connections to it and drops what is remembered about their failures."""
        await self.cancel(user_id, name)
        keys = [k for k in [*self._connections, *self._failed] if k[:2] == (user_id, name)]
        stale = [c for k in keys if (c := self._connections.pop(k, None))]
        for key in keys:
            self._failed.pop(key, None)
        await asyncio.gather(*(c.close() for c in stale))

    async def close(self) -> None:
        connections = [*self._connections.values(), *(entry[1] for entry in self._attempts.values())]
        self._connections.clear()
        self._attempts.clear()
        self._failed.clear()
        await asyncio.gather(*(c.close() for c in connections))
