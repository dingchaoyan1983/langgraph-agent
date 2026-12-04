import asyncio
import base64
import binascii
import time
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
)
"""
INDEX = "CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions (user_id, updated_at DESC, id DESC)"
TITLE_LENGTH = 80
MAX_PAGE = 200


def _now() -> float:
    return time.time()


def make_title(text: str) -> str:
    return " ".join(text.split())[:TITLE_LENGTH]


class InvalidCursor(Exception):
    pass


@dataclass(frozen=True)
class SessionInfo:
    id: str
    title: str
    created_at: float
    updated_at: float
    running: bool = False


@dataclass(frozen=True)
class SessionPage:
    sessions: list[SessionInfo]
    next_cursor: str | None


def _encode(updated_at: float, session_id: str) -> str:
    return base64.urlsafe_b64encode(f"{updated_at!r}|{session_id}".encode()).decode()


def _decode(cursor: str) -> tuple[float, str]:
    try:
        updated_at, _, session_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        if not session_id:
            raise ValueError
        return float(updated_at), session_id
    except (ValueError, binascii.Error):
        raise InvalidCursor(cursor) from None


class SessionStore:
    """Who owns each Session, and when it was last used, in the engine's SQLite database. The conversation itself stays in the checkpoints."""

    def __init__(self, conn, lock: asyncio.Lock):
        self._conn = conn
        self._lock = lock

    async def setup(self) -> None:
        async with self._lock:
            await self._conn.execute(SCHEMA)
            await self._conn.execute(INDEX)
            await self._conn.commit()

    async def claim(self, session_id: str, user_id: str, title: str = "") -> str:
        """Register the Session for `user_id` unless somebody has it already; returns its owner. The owner's claim also stamps the activity and fills a missing title."""
        async with self._lock:
            now = _now()
            await self._conn.execute(
                "INSERT OR IGNORE INTO sessions (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, user_id, title, now, now),
            )
            cursor = await self._conn.execute("SELECT user_id FROM sessions WHERE id = ?", (session_id,))
            owner = (await cursor.fetchone())[0]
            if owner == user_id:
                await self._conn.execute(
                    "UPDATE sessions SET updated_at = ?, title = CASE WHEN title = '' THEN ? ELSE title END WHERE id = ?",
                    (now, title, session_id),
                )
            await self._conn.commit()
            return owner

    async def add_known(self, session_id: str, user_id: str, title: str, stamp: float) -> None:
        """Register a Session that existed before the registry did."""
        async with self._lock:
            await self._conn.execute(
                "INSERT OR IGNORE INTO sessions (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, user_id, title, stamp, stamp),
            )
            await self._conn.commit()

    async def owner(self, session_id: str) -> str | None:
        async with self._lock:
            cursor = await self._conn.execute("SELECT user_id FROM sessions WHERE id = ?", (session_id,))
            row = await cursor.fetchone()
            return row[0] if row else None

    async def ids(self) -> set[str]:
        async with self._lock:
            cursor = await self._conn.execute("SELECT id FROM sessions")
            return {row[0] for row in await cursor.fetchall()}

    async def touch(self, session_id: str) -> None:
        async with self._lock:
            await self._conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (_now(), session_id))
            await self._conn.commit()

    async def delete(self, session_id: str) -> None:
        async with self._lock:
            await self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            await self._conn.commit()

    async def page(self, user_id: str, limit: int, cursor: str | None) -> SessionPage:
        limit = max(1, min(limit, MAX_PAGE))
        after = ""
        args: list = [user_id]
        if cursor is not None:
            updated_at, session_id = _decode(cursor)
            after = "AND (updated_at < ? OR (updated_at = ? AND id < ?))"
            args += [updated_at, updated_at, session_id]
        async with self._lock:
            found = await self._conn.execute(
                f"SELECT id, title, created_at, updated_at FROM sessions WHERE user_id = ? {after} ORDER BY updated_at DESC, id DESC LIMIT ?",
                (*args, limit + 1),
            )
            rows = await found.fetchall()
        page = [SessionInfo(*row) for row in rows[:limit]]
        return SessionPage(page, _encode(page[-1].updated_at, page[-1].id) if len(rows) > limit else None)
