from pathlib import Path

from .mcp_config import load_servers
from .mcp_pool import McpPool
from .skills import load_skills, skill_tool
from .tools import TOOLS, AskForm, Task, Toolset


class Catalog:
    """What each user may use. `root/global` is for everyone, `root/users/<user_id>` for that user only; a personal entry wins over a global one of the same name."""

    def __init__(self, root: Path | None, pool: McpPool):
        self._root = root
        self._pool = pool

    def _personal_dir(self, user_id: str) -> Path | None:
        folder = self._root / "users" / user_id
        # A case-insensitive filesystem would map `ALICE` onto the folder of `alice`, so only the exact name may use it.
        return None if folder.exists() and folder.resolve().name != user_id else folder

    async def toolset(self, user_id: str) -> Toolset:
        tools = list(TOOLS)
        if self._root:
            everyone, mine = self._root / "global", self._personal_dir(user_id)
            skills = load_skills(everyone / "skills", *([mine / "skills"] if mine else []))
            if skills:
                tools.append(skill_tool(skills))
            servers = load_servers(everyone / "mcp.json", mine / "mcp.json" if mine else None)
            reserved = {t.name for t in tools} | {Task.__name__, AskForm.__name__}
            tools += await self._pool.tools(user_id, servers, reserved)
        return Toolset(tools)

    async def close(self) -> None:
        await self._pool.close()
