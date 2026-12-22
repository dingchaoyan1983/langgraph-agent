import asyncio
import hashlib
import logging
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .documents import Document, DocumentStore
from .knowledge import INDEX_PREFIX, NO_DOCUMENTS, NO_HITS, TOP_K, IndexingFailed, InvalidDocument, Knowledge

logger = logging.getLogger(__name__)

# Direct ingestion takes 5,242,880 bytes of content in a request of at most 6 MB, and bytes grow by a third in base64.
INLINE_LIMIT = 4 * 1024 * 1024
POLL_SECONDS = 2.0
INDEX_TIMEOUT = 600.0
BATCH = 10  # the most one request takes
GONE_STATUSES = {"DELETING", "DELETE_IN_PROGRESS", "NOT_FOUND"}
FAILED_STATUSES = {"FAILED", "IGNORED", "PARTIALLY_INDEXED", "METADATA_PARTIALLY_INDEXED", "METADATA_UPDATE_FAILED"}
MIME_TYPES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@dataclass(frozen=True)
class BedrockTarget:
    """A managed knowledge base with a custom data source, and the clients that reach it."""

    knowledge_base_id: str
    data_source_id: str
    agent: Any  # boto3 "bedrock-agent"
    runtime: Any  # boto3 "bedrock-agent-runtime"


def bedrock_target_from_env() -> BedrockTarget | None:
    """The knowledge base `LG_BEDROCK_KB_ID` and `LG_BEDROCK_DATA_SOURCE_ID` name; None means the knowledge base is the local one."""
    knowledge_base_id = os.environ.get("LG_BEDROCK_KB_ID")
    data_source_id = os.environ.get("LG_BEDROCK_DATA_SOURCE_ID")
    if not knowledge_base_id and not data_source_id:
        return None
    if not (knowledge_base_id and data_source_id):
        raise SystemExit("LG_BEDROCK_KB_ID and LG_BEDROCK_DATA_SOURCE_ID must be set together")
    import boto3  # imported here so that nothing else loads boto3
    from botocore.config import Config

    config = Config(read_timeout=int(float(os.environ.get("LG_MODEL_TIMEOUT", "60"))), retries={"total_max_attempts": 3})
    region = os.environ.get("AWS_REGION") or None
    return BedrockTarget(
        knowledge_base_id,
        data_source_id,
        boto3.client("bedrock-agent", region_name=region, config=config),
        boto3.client("bedrock-agent-runtime", region_name=region, config=config),
    )


def _identifier(version: str) -> dict:
    return {"dataSourceType": "CUSTOM", "custom": {"id": version}}


def _payload(version: str, user_id: str, name: str, data: bytes) -> dict:
    # Text goes as bytes too: as a string, every Chinese character is sent as a six byte escape. Markdown is not a type it takes.
    mime = MIME_TYPES.get(PurePosixPath(name).suffix.lower(), "text/plain")
    inline = {"type": "BYTE", "byteContent": {"mimeType": mime, "data": data}}
    attributes = [{"key": key, "value": {"type": "STRING", "stringValue": value}} for key, value in (("user_id", user_id), ("version", version))]
    custom = {"customDocumentIdentifier": {"id": version}, "sourceType": "IN_LINE", "inlineContent": inline}
    return {"content": {"dataSourceType": "CUSTOM", "custom": custom}, "metadata": {"type": "IN_LINE_ATTRIBUTE", "inlineAttributes": attributes}}


class BedrockKnowledge(Knowledge):
    """The knowledge bases of all users in one Bedrock managed knowledge base; only the metadata filter keeps them apart.

    Each version of a document is a document of its own there, so that the one before stays searchable until the new one is.
    The original files stay on disk, for retrying.
    """

    def __init__(
        self,
        store: DocumentStore,
        target: BedrockTarget,
        folder_of: Callable[[str], Path | None],
        *,
        max_documents: int,
        max_document_bytes: int,
    ):
        super().__init__(store, None, folder_of, max_documents=max_documents, max_document_bytes=max_document_bytes)
        self._target = target

    def _content_prefix(self, doc_id: str, data: bytes) -> str:
        """How the version of this content begins. The data source is part of it: the same content has to be sent again when that changes."""
        return f"{doc_id}-{hashlib.sha256(self._target.data_source_id.encode() + data).hexdigest()[:16]}-"

    async def _call(self, operation: Callable[..., dict], **params) -> dict:
        return await self._in_thread(operation, knowledgeBaseId=self._target.knowledge_base_id, dataSourceId=self._target.data_source_id, **params)

    @staticmethod
    def _drop_local_indexes(folder: Path) -> None:
        """A local index would keep the text of what is deleted or replaced here, and answer with it after switching back."""
        for path in folder.glob(f"{INDEX_PREFIX}*"):
            shutil.rmtree(path, ignore_errors=True)

    async def _wait(self, version: str) -> None:
        try:
            async with asyncio.timeout(INDEX_TIMEOUT):
                while True:
                    answer = await self._call(self._target.agent.get_knowledge_base_documents, documentIdentifiers=[_identifier(version)])
                    [detail] = answer["documentDetails"]
                    if detail["status"] == "INDEXED":
                        return
                    if detail["status"] in FAILED_STATUSES:
                        logger.warning("the knowledge base could not index %s: %s", version, detail.get("statusReason"))
                        raise IndexingFailed(f"indexing failed: the knowledge base answered {detail['status']}")
                    await asyncio.sleep(POLL_SECONDS)
        except TimeoutError:
            raise IndexingFailed("the knowledge base did not finish indexing in time") from None

    async def _delete_remote(self, versions: list[str]) -> list[str]:
        """Asks the knowledge base to delete these, and returns the ones it did not take."""
        left = []
        for start in range(0, len(versions), BATCH):
            batch = versions[start : start + BATCH]
            try:
                answer = await self._call(self._target.agent.delete_knowledge_base_documents, documentIdentifiers=[_identifier(v) for v in batch])
                gone = {d["identifier"]["custom"]["id"] for d in answer["documentDetails"] if d["status"] in GONE_STATUSES}
            except Exception:
                logger.warning("deleting from the knowledge base failed", exc_info=True)
                gone = set()
            left += [v for v in batch if v not in gone]
        return left

    async def _switch(self, doc: Document, version: str) -> None:
        """Makes `version` the one that is searched and removes the others."""
        async with self._lock(doc.user_id):
            await self._store.update(doc.id, indexed=1, remote_current=version)  # first: a search from now on asks for the new one
            current = await self._get(doc.user_id, doc.id)
            left = await self._delete_remote([v for v in current.remote_all.split() if v != version])
            await self._store.update(doc.id, remote_all=" ".join([version, *left]))

    async def _remove(self, folder: Path, doc: Document) -> None:
        async with self._lock(doc.user_id):
            doc = await self._get(doc.user_id, doc.id)  # an indexing that was just stopped may have changed it
            left = await self._delete_remote(doc.remote_all.split())
            await self._in_thread(self._drop_local_indexes, folder)
            if left:
                error = "the knowledge base did not delete the document, delete it again in a moment"
                await self._store.update(doc.id, status="failed", stage=None, error=error, remote_current=None, remote_all=" ".join(left))
                raise InvalidDocument(error)

    async def _ingest(self, doc: Document) -> None:
        try:
            folder = self._folder(doc.user_id)
            await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
            data = await self._in_thread(self._file(folder, doc.id, doc.name).read_bytes)
            if len(data) > self._max_document_bytes:  # a retry of a file the local backend took
                raise IndexingFailed(f"document {doc.name} is larger than {self._max_document_bytes} bytes")
            prefix = self._content_prefix(doc.id, data)
            # Never used before: a delete of an earlier version that is still under way cannot take this one with it.
            version = prefix + uuid.uuid4().hex[:8]
            async with self._lock(doc.user_id):
                current = await self._get(doc.user_id, doc.id)
                await self._in_thread(self._drop_local_indexes, folder)
                unchanged = (current.remote_current or "").startswith(prefix)
                if unchanged:
                    version = current.remote_current
                else:
                    # Written down before it is sent: whatever happens next, deleting the document finds it.
                    await self._store.update(doc.id, remote_all=" ".join([*current.remote_all.split(), version]))
            if not unchanged:
                # shortcut: a full ingestion queue answers ValidationException and the document fails; retry by hand until that happens often.
                await self._call(self._target.agent.ingest_knowledge_base_documents, documents=[_payload(version, doc.user_id, doc.name, data)])
                await self._wait(version)
            await self._to_the_end(self._switch(doc, version))  # even when unchanged: an earlier run may have left versions behind
            await self._store.update(doc.id, status="ready", stage=None)
        except IndexingFailed as err:
            await self._store.update(doc.id, status="failed", stage=None, error=str(err))
        except Exception as err:
            logger.warning("indexing document %s failed", doc.id, exc_info=True)
            await self._store.update(doc.id, status="failed", stage=None, error=f"indexing failed: {type(err).__name__}")

    async def _current_versions(self, user_id: str) -> dict[str, str]:
        """The name of each document by the id of the version that is searched."""
        return {doc.remote_current: doc.name for doc in await self._store.documents(user_id) if doc.remote_current}

    async def _retrieve(self, user_id: str, query: str, versions: list[str]) -> list[dict]:
        mine = {"andAll": [{"equals": {"key": "user_id", "value": user_id}}, {"in": {"key": "version", "value": versions}}]}
        try:
            answer = await self._in_thread(
                self._target.runtime.retrieve,
                knowledgeBaseId=self._target.knowledge_base_id,
                retrievalQuery={"text": query},
                retrievalConfiguration={"managedSearchConfiguration": {"numberOfResults": TOP_K, "filter": mine}},
            )
        except Exception as err:
            logger.warning("knowledge search failed", exc_info=True)
            raise RuntimeError(f"search failed: {type(err).__name__}") from None
        return answer["retrievalResults"]

    async def search(self, user_id: str, query: str) -> str:
        self._folder(user_id)
        names = await self._current_versions(user_id)
        # No lock, so that nothing waits for the service. A switch meanwhile may have deleted the versions asked for: ask again.
        for _ in range(3):
            if not names:
                return NO_DOCUMENTS
            results = await self._retrieve(user_id, query, list(names))
            asked, names = names, await self._current_versions(user_id)
            if asked.keys() == names.keys():
                break
        hits = [
            (names[version], result["content"]["text"])
            for result in results
            # Checked again here: a hit that is not one of this user's current versions is never shown.
            if (version := result.get("metadata", {}).get("version")) in names and result["content"].get("text")
        ]
        if not hits:
            return NO_HITS
        return "\n\n".join(f"[{n}] {name}\n{text}" for n, (name, text) in enumerate(hits, 1))
