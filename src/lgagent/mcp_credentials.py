import asyncio
import hashlib
import time

from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_credentials (
    user_id TEXT NOT NULL,
    server TEXT NOT NULL,
    url_hash TEXT NOT NULL,
    tokens TEXT,
    client_info TEXT,
    expires_at REAL,
    PRIMARY KEY (user_id, server, url_hash)
)
"""


class UserTokenStorage:
    """The MCP SDK's `TokenStorage` for one user's credentials with one server."""

    def __init__(self, store: "CredentialStore", key: tuple[str, str, str]):
        self._store = store
        self._key = key
        # The SDK forgets when stored tokens expire; `get_tokens` fills this so the provider can restore it.
        self.expires_at: float | None = None

    async def get_tokens(self) -> OAuthToken | None:
        row = await self._store.get(self._key)
        self.expires_at = row["expires_at"] if row else None
        return OAuthToken.model_validate_json(row["tokens"]) if row and row["tokens"] else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.expires_at = time.time() + tokens.expires_in if tokens.expires_in else None
        await self._store.put(self._key, tokens=tokens.model_dump_json(), expires_at=self.expires_at)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        row = await self._store.get(self._key)
        return OAuthClientInformationFull.model_validate_json(row["client_info"]) if row and row["client_info"] else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._store.put(self._key, client_info=client_info.model_dump_json())


class CredentialStore:
    """OAuth credentials per (user, MCP server, server URL), in the engine's SQLite database.
    shortcut: tokens are stored as plain text; encrypt them before this holds anything that matters."""

    def __init__(self, conn, lock: asyncio.Lock):
        self._conn = conn
        self._lock = lock

    async def setup(self) -> None:
        async with self._lock:
            await self._conn.execute(SCHEMA)
            await self._conn.commit()

    @staticmethod
    def _key(user_id: str, server: str, url: str) -> tuple[str, str, str]:
        return user_id, server, hashlib.sha256(url.encode()).hexdigest()

    def storage(self, user_id: str, server: str, url: str) -> UserTokenStorage:
        return UserTokenStorage(self, self._key(user_id, server, url))

    async def get(self, key: tuple[str, str, str]) -> dict | None:
        async with self._lock:
            cursor = await self._conn.execute(
                "SELECT tokens, client_info, expires_at FROM mcp_credentials WHERE user_id = ? AND server = ? AND url_hash = ?", key
            )
            row = await cursor.fetchone()
        return {"tokens": row[0], "client_info": row[1], "expires_at": row[2]} if row else None

    async def put(self, key: tuple[str, str, str], **columns) -> None:
        names = ", ".join(columns)
        marks = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns)
        async with self._lock:
            await self._conn.execute(
                f"INSERT INTO mcp_credentials (user_id, server, url_hash, {names}) VALUES (?, ?, ?, {marks}) "
                f"ON CONFLICT (user_id, server, url_hash) DO UPDATE SET {updates}",
                (*key, *columns.values()),
            )
            await self._conn.commit()

    async def has_tokens(self, user_id: str, server: str, url: str) -> bool:
        row = await self.get(self._key(user_id, server, url))
        return bool(row and row["tokens"])

    async def clear_tokens(self, user_id: str, server: str, url: str) -> None:
        await self.put(self._key(user_id, server, url), tokens=None, expires_at=None)

    async def delete(self, user_id: str, server: str, url: str) -> None:
        """Forget everything the user has with a server at this URL."""
        async with self._lock:
            await self._conn.execute("DELETE FROM mcp_credentials WHERE user_id = ? AND server = ? AND url_hash = ?", self._key(user_id, server, url))
            await self._conn.commit()
