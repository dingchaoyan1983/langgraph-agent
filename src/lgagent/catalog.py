from dataclasses import dataclass
from pathlib import Path

from .events import MCP_NEEDS_AUTH
from .knowledge import Knowledge
from .mcp_config import McpServer, RejectedUrl, add_server, load_servers, personal_server, remove_server
from .mcp_credentials import CredentialStore
from .mcp_pool import McpPool
from .skills import load_skills, skill_tool
from .tools import TOOLS, AskForm, Task, Toolset
from .workspace import WORKSPACE_DIR, load_allowlist, workspace_tools


class UnknownServer(Exception):
    """No MCP server of that name that the user can authorize."""


class InvalidServer(Exception):
    """A personal MCP server that cannot be added. Its text is ours, so it is safe to show."""


class NoPersonalServer(Exception):
    """The user has no personal MCP server of that name."""


@dataclass(frozen=True)
class McpStatus:
    name: str
    personal: bool
    oauth: bool
    # connected, idle (nothing wrong, not connected yet), needs_auth, or failed (a recent connection attempt did not work).
    status: str


def personal_dir(root: Path, user_id: str) -> Path | None:
    """The user's own folder under `root/users`, or None when the name only reaches it through a case-insensitive match with another user's."""
    folder = root / "users" / user_id
    # A case-insensitive filesystem would map `ALICE` onto the folder of `alice`, so only the exact name may use it.
    if folder.exists() and (
        folder.resolve().name != user_id or not any(entry.name == user_id for entry in folder.parent.iterdir())
    ):
        return None
    return folder


class Catalog:
    """What each user may use. `root/global` is for everyone, `root/users/<user_id>` for that user only; a personal entry wins over a global one of the same name."""

    def __init__(self, root: Path | None, pool: McpPool, credentials: CredentialStore, knowledge: Knowledge | None = None):
        self._root = root
        self._pool = pool
        self._credentials = credentials
        self._knowledge = knowledge

    def _personal_dir(self, user_id: str) -> Path | None:
        return personal_dir(self._root, user_id)

    def _servers(self, user_id: str) -> list[McpServer]:
        if not self._root:
            return []
        mine = self._personal_dir(user_id)
        return load_servers(self._root / "global" / "mcp.json", mine / "mcp.json" if mine else None)

    async def _lacks_credential(self, user_id: str, server: McpServer) -> bool:
        return server.oauth is not None and not await self._credentials.has_tokens(user_id, server.name, server.url)

    async def toolset(self, user_id: str) -> Toolset:
        tools = list(TOOLS)
        notices = []
        if self._root:
            everyone, mine = self._root / "global", self._personal_dir(user_id)
            if mine:
                tools += workspace_tools(mine / WORKSPACE_DIR, load_allowlist(everyone / "shell.json"))
                if self._knowledge:
                    tools.append(self._knowledge.tool_for(user_id))
            skills = load_skills(everyone / "skills", *([mine / "skills"] if mine else []))
            if skills:
                tools.append(skill_tool(skills))
            servers = self._servers(user_id)
            # A server that needs authorization is not even tried: connecting would register a new client with it every time.
            ready = [s for s in servers if not await self._lacks_credential(user_id, s)]
            reserved = {t.name for t in tools} | {Task.__name__, AskForm.__name__}
            tools += await self._pool.tools(user_id, ready, reserved)
            # Checked after connecting, because a credential the server rejected is forgotten by then.
            notices = [{"event": MCP_NEEDS_AUTH, "server": s.name} for s in servers if await self._lacks_credential(user_id, s)]
        return Toolset(tools, notices)

    async def status(self, user_id: str) -> list[McpStatus]:
        return [
            McpStatus(
                s.name,
                s.personal,
                s.oauth is not None,
                "needs_auth" if await self._lacks_credential(user_id, s) else self._pool.state(user_id, s),
            )
            for s in self._servers(user_id)
        ]

    def _personal_file(self, user_id: str) -> Path:
        mine = self._personal_dir(user_id) if self._root else None
        if mine is None:
            raise InvalidServer("this user cannot have personal MCP servers")
        return mine / "mcp.json"

    async def add(self, user_id: str, name: str, *, url, headers=None, oauth=None) -> McpStatus:
        path = self._personal_file(user_id)
        entry = {k: v for k, v in {"transport": "streamable_http", "url": url, "headers": headers, "oauth": oauth}.items() if v is not None and v is not False}
        try:
            server = personal_server(name, entry)
        except ValueError as err:
            raise InvalidServer(str(err)) from None
        try:
            await self._pool.check(server.url)
        except RejectedUrl as err:
            raise InvalidServer(str(err)) from None
        except (OSError, UnicodeError):  # the address did not resolve; the library's own text is not ours to show
            raise InvalidServer("the server address could not be resolved") from None
        try:
            add_server(self._root / "global" / "mcp.json", path, name, entry)
        except ValueError as err:
            raise InvalidServer(str(err)) from None
        return next(s for s in await self.status(user_id) if s.name == name)

    async def remove(self, user_id: str, name: str) -> None:
        server = next((s for s in self._servers(user_id) if s.name == name and s.personal), None)
        if server is None:
            raise NoPersonalServer(name)
        try:
            remove_server(self._personal_file(user_id), name)
        except ValueError as err:
            raise InvalidServer(str(err)) from None
        await self._pool.forget(user_id, name)
        # Only this server's: a global one of the same name, which this one overrode, keeps the user's authorization.
        await self._credentials.delete(user_id, name, server.url)

    def authorizable(self, user_id: str, name: str) -> McpServer:
        server = next((s for s in self._servers(user_id) if s.name == name and s.oauth is not None), None)
        if server is None:
            raise UnknownServer(name)
        return server

    async def close(self) -> None:
        await self._pool.close()

    async def authorize(self, user_id: str, name: str) -> str | None:
        return await self._pool.authorize(user_id, self.authorizable(user_id, name))

    async def complete(self, user_id: str, name: str, callback_url: str) -> None:
        await self._pool.complete(user_id, name, callback_url)

    async def complete_callback(self, callback_url: str) -> None:
        await self._pool.complete_by_state(callback_url)

    async def cancel(self, user_id: str, name: str) -> None:
        await self._pool.cancel(user_id, name)
