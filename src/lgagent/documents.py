import asyncio
import sqlite3
import time
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    status TEXT NOT NULL,
    stage TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    indexed INTEGER NOT NULL DEFAULT 0,
    remote_current TEXT,
    remote_all TEXT NOT NULL DEFAULT '',
    UNIQUE (user_id, name)
)
"""
COLUMNS = "id, user_id, name, size, status, stage, done, total, error, created_at, updated_at, indexed, remote_current, remote_all"
UPDATABLE = {"size", "status", "stage", "done", "total", "error", "indexed", "remote_current", "remote_all"}


class DocumentExists(Exception):
    """The user has a document of that name already."""


@dataclass(frozen=True)
class Document:
    id: str
    user_id: str
    name: str
    size: int
    status: str
    stage: str | None
    done: int
    total: int
    error: str | None
    created_at: float
    updated_at: float
    indexed: int  # 1 once a version of it is searchable, whatever became of the latest one
    remote_current: str | None  # the version in the Bedrock knowledge base that is searched
    remote_all: str  # every version that may still be in there, space separated

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "size": self.size,
            "status": self.status,
            "stage": self.stage,
            "progress": {"done": self.done, "total": self.total},
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class DocumentStore:
    """The documents of the knowledge bases, in the engine's SQLite database. The files and the index are on disk; this says what state each is in."""

    def __init__(self, conn, lock: asyncio.Lock):
        self._conn = conn
        self._lock = lock

    async def setup(self) -> None:
        async with self._lock:
            await self._conn.execute(SCHEMA)
            cursor = await self._conn.execute("PRAGMA table_info(documents)")
            columns = {row[1] for row in await cursor.fetchall()}
            if "indexed" not in columns:
                # The table is from before LanceDB: what it calls ready has its vectors in a format nothing reads now.
                await self._conn.execute("ALTER TABLE documents ADD COLUMN indexed INTEGER NOT NULL DEFAULT 0")
                await self._conn.execute(
                    "UPDATE documents SET status = 'failed', stage = NULL, error = 'the index format changed, retry to index it again' WHERE status = 'ready'"
                )
            if "remote_all" not in columns:
                await self._conn.execute("ALTER TABLE documents ADD COLUMN remote_current TEXT")
                await self._conn.execute("ALTER TABLE documents ADD COLUMN remote_all TEXT NOT NULL DEFAULT ''")
            await self._conn.commit()

    async def add(self, doc_id: str, user_id: str, name: str, size: int) -> Document:
        now = time.time()
        async with self._lock:
            try:
                await self._conn.execute(
                    "INSERT INTO documents (id, user_id, name, size, status, created_at, updated_at) VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                    (doc_id, user_id, name, size, now, now),
                )
                await self._conn.commit()
            except sqlite3.IntegrityError:
                await self._conn.rollback()
                raise DocumentExists(name) from None
        return await self.get(user_id, doc_id)

    async def _one(self, where: str, args: tuple) -> Document | None:
        async with self._lock:
            cursor = await self._conn.execute(f"SELECT {COLUMNS} FROM documents WHERE {where}", args)
            row = await cursor.fetchone()
        return Document(*row) if row else None

    async def get(self, user_id: str, doc_id: str) -> Document | None:
        return await self._one("user_id = ? AND id = ?", (user_id, doc_id))

    async def find(self, user_id: str, name: str) -> Document | None:
        return await self._one("user_id = ? AND name = ?", (user_id, name))

    async def documents(self, user_id: str) -> list[Document]:
        async with self._lock:
            cursor = await self._conn.execute(
                f"SELECT {COLUMNS} FROM documents WHERE user_id = ? ORDER BY created_at DESC, id DESC", (user_id,)
            )
            return [Document(*row) for row in await cursor.fetchall()]

    async def count(self, user_id: str) -> int:
        async with self._lock:
            cursor = await self._conn.execute("SELECT COUNT(*) FROM documents WHERE user_id = ?", (user_id,))
            return (await cursor.fetchone())[0]

    async def update(self, doc_id: str, **fields) -> None:
        assert fields.keys() <= UPDATABLE, fields.keys()
        assignments = ", ".join(f"{column} = ?" for column in fields)
        async with self._lock:
            await self._conn.execute(
                f"UPDATE documents SET {assignments}, updated_at = ? WHERE id = ?", (*fields.values(), time.time(), doc_id)
            )
            await self._conn.commit()

    async def delete(self, doc_id: str) -> None:
        async with self._lock:
            await self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            await self._conn.commit()

    async def fail_unfinished(self) -> None:
        async with self._lock:
            await self._conn.execute(
                "UPDATE documents SET status = 'failed', stage = NULL, error = 'interrupted by a restart', updated_at = ? WHERE status IN ('pending', 'indexing')",
                (time.time(),),
            )
            await self._conn.commit()
