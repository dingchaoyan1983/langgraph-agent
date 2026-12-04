import asyncio
import base64
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath

from langchain_core.messages import BaseMessage, HumanMessage

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TEXT_EXTENSIONS = {".txt", ".md", ".json", ".csv", ".log", ".yaml", ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java"}
MAX_NAME = 255

SCHEMA = """
CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    data BLOB NOT NULL,
    created_at REAL NOT NULL
)
"""
INDEX = "CREATE INDEX IF NOT EXISTS attachments_by_session ON attachments (session_id)"


class InvalidAttachment(Exception):
    """A file the engine will not take. The text is ours and safe to show."""


class AttachmentNotFound(Exception):
    pass


@dataclass(frozen=True)
class Attachment:
    """A file that comes with a message."""

    name: str
    data: bytes


@dataclass(frozen=True)
class StoredAttachment:
    id: str
    session_id: str
    name: str
    mime: str
    data: bytes


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def clean_name(name: str) -> str:
    """The name without any directories, `/` and `\\` both."""
    return PurePosixPath(name.replace("\\", "/")).name


def check(name: str, data: bytes, max_bytes: int) -> tuple[str, str]:
    """The name without any directories, and the type the content really has; raises `InvalidAttachment` for a file that is not allowed."""
    clean = clean_name(name)
    if not clean or len(clean) > MAX_NAME:
        raise InvalidAttachment(f"an attachment needs a name of 1 to {MAX_NAME} characters")
    try:
        clean.encode("utf-8")  # JSON can carry a lone surrogate, which no database can store
    except UnicodeEncodeError:
        raise InvalidAttachment("an attachment name must be valid text") from None
    if len(data) > max_bytes:
        raise InvalidAttachment(f"attachment {clean} is larger than {max_bytes} bytes")
    extension = PurePosixPath(clean).suffix.lower()
    if extension in TEXT_EXTENSIONS:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidAttachment(f"attachment {clean} is not UTF-8 text") from None
        return clean, "text/plain"
    if extension in IMAGE_EXTENSIONS:
        mime = sniff_image(data)
        if mime is None:
            raise InvalidAttachment(f"attachment {clean} is not a valid image")
        return clean, mime
    raise InvalidAttachment(f"attachment {clean} is not a supported type")


class AttachmentStore:
    """The bytes of the files that came with messages, in the engine's SQLite database. The conversation holds only references to them."""

    def __init__(self, conn, lock: asyncio.Lock):
        self._conn = conn
        self._lock = lock

    async def setup(self) -> None:
        async with self._lock:
            await self._conn.execute(SCHEMA)
            await self._conn.execute(INDEX)
            await self._conn.commit()

    async def add(self, session_id: str, name: str, mime: str, data: bytes) -> str:
        attachment_id = uuid.uuid4().hex
        async with self._lock:
            await self._conn.execute(
                "INSERT INTO attachments (id, session_id, name, mime, data, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (attachment_id, session_id, name, mime, data, time.time()),
            )
            await self._conn.commit()
        return attachment_id

    async def get(self, attachment_id: str) -> StoredAttachment | None:
        async with self._lock:
            cursor = await self._conn.execute(
                "SELECT id, session_id, name, mime, data FROM attachments WHERE id = ?", (attachment_id,)
            )
            row = await cursor.fetchone()
        return StoredAttachment(*row) if row else None

    async def delete_session(self, session_id: str) -> None:
        async with self._lock:
            await self._conn.execute("DELETE FROM attachments WHERE session_id = ?", (session_id,))
            await self._conn.commit()


def reference(attachment_id: str, name: str, mime: str, size: int) -> dict:
    return {"id": attachment_id, "name": name, "mime": mime, "size": size}


async def with_attachments(messages: list[BaseMessage], store: AttachmentStore) -> list[BaseMessage]:
    """The messages as the model should read them: each reference replaced by the file, text inline and images as data URLs."""
    prompt = []
    for message in messages:
        refs = message.additional_kwargs.get("attachments") if isinstance(message, HumanMessage) else None
        if not refs:
            prompt.append(message)
            continue
        blocks = [{"type": "text", "text": message.text}] if message.text else []
        for ref in refs:
            stored = await store.get(ref["id"])
            if stored is None:
                blocks.append({"type": "text", "text": f"[attachment {json.dumps(ref['name'])} is no longer available]"})
            elif stored.mime == "text/plain":
                blocks.append({"type": "text", "text": f"<attachment name={json.dumps(stored.name)}>\n{stored.data.decode()}\n</attachment>"})
            else:
                url = f"data:{stored.mime};base64,{base64.b64encode(stored.data).decode()}"
                blocks.append({"type": "image_url", "image_url": {"url": url}})
        prompt.append(HumanMessage(content=blocks))
    return prompt
