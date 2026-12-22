import asyncio
import hashlib
import logging
import math
import os
import shutil
import uuid
import warnings
from collections.abc import Callable, Coroutine
from contextlib import suppress
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from llama_index.core import Document as SourceDocument
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import BaseNode, MetadataMode, TransformComponent
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.vector_stores.types import VectorStoreQuery
from llama_index.readers.file import DocxReader, PDFReader
from llama_index.vector_stores.lancedb import LanceDBVectorStore
from llama_index.vector_stores.lancedb.base import TableNotFoundError
from pydantic import BaseModel, Field, PrivateAttr

from .attachments import MAX_NAME, clean_name
from .documents import Document, DocumentExists, DocumentStore

logger = logging.getLogger(__name__)
# lancedb warns that other readers of old versions would fail; `_compact` is only called with the user's lock held.
warnings.filterwarnings("ignore", message=r"optimize\(cleanup_older_than=0\)")

EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
KNOWLEDGE_DIR = "knowledge"
FILES_DIR = "files"
INDEX_PREFIX = "index"  # one folder per embedding model: vectors of two models cannot be compared
DOCSTORE_FILE = "docstore.json"
WRITING = "writing"  # stands for the hash of a document whose chunks are being replaced, and matches no content
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
EMBED_BATCH = 10
TOP_K = 5
NO_DOCUMENTS = "The knowledge base has no documents."
NO_HITS = "No relevant passages found in the knowledge base."
TOOL_DESCRIPTION = (
    "Search the user's knowledge base of uploaded documents and return the most relevant passages, each numbered like [1] with its file name. "
    "Use it when the user asks about their own documents or knowledge. Answer only from the passages and cite them as [n] with the file name; "
    "if nothing relevant comes back, say so instead of guessing."
)


class InvalidDocument(Exception):
    """A document the engine will not take, or a request about one it cannot serve. The text is ours and safe to show."""


class IndexingFailed(Exception):
    """A document that cannot be indexed for a reason of its own. The text is ours and is what the user is shown."""


class KnowledgeDisabled(Exception):
    """Neither an embedding model nor a Bedrock knowledge base, or no data folder, so there is no knowledge base."""


class DocumentNotFound(Exception):
    pass


class NotRetryable(Exception):
    """Only a failed document can be indexed again."""


def check(name: str, data: bytes, max_bytes: int) -> str:
    """The name without any directories; raises `InvalidDocument` for a file that is not allowed."""
    clean = clean_name(name)
    if not clean or len(clean) > MAX_NAME:
        raise InvalidDocument(f"a document needs a name of 1 to {MAX_NAME} characters")
    try:
        clean.encode("utf-8")  # JSON can carry a lone surrogate, which no database can store
    except UnicodeEncodeError:
        raise InvalidDocument("a document name must be valid text") from None
    extension = PurePosixPath(clean).suffix.lower()
    if extension not in EXTENSIONS:
        raise InvalidDocument(f"document {clean} is not a supported type (txt, md, pdf, docx)")
    if not data:
        raise InvalidDocument(f"document {clean} is empty")
    if len(data) > max_bytes:
        raise InvalidDocument(f"document {clean} is larger than {max_bytes} bytes")
    if (extension == ".pdf" and not data.startswith(b"%PDF-")) or (extension == ".docx" and not data.startswith(b"PK\x03\x04")):
        raise InvalidDocument(f"document {clean} is not a valid {extension[1:]} file")
    if extension in (".txt", ".md"):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidDocument(f"document {clean} is not UTF-8 text") from None
    return clean


def parse(path: Path) -> str:
    """All the text of the file. A scanned PDF has none, since nothing here does OCR."""
    extension = path.suffix.lower()
    if extension in (".txt", ".md"):
        text = path.read_text(encoding="utf-8")
    else:
        reader = PDFReader() if extension == ".pdf" else DocxReader()
        text = "\n\n".join(part.text for part in reader.load_data(path))
    if not text.strip():
        raise IndexingFailed("no text could be extracted from the document")
    return text


def _unit(vector: list[float]) -> list[float]:
    """Scaled to length 1, so that the store's squared distance can be read back as cosine similarity."""
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


class _Embedded(TransformComponent):
    """Hands the pipeline that writes the chunks embedded beforehand, so that it waits for no service between removing a document's old chunks and adding the new ones."""

    _nodes: list = PrivateAttr()

    def __init__(self, nodes: list[BaseNode]):
        super().__init__()
        self._nodes = nodes

    def __call__(self, nodes, **kwargs):
        return self._nodes if nodes else []  # nothing to run means the pipeline found the document unchanged


class KnowledgeQuery(BaseModel):
    query: str = Field(description="What to look for, as a question or as key terms")


class Knowledge:
    """The knowledge bases of all users. Each user's files and index are under `folder_of(user_id)/knowledge`.

    Each user's index is a LanceDB table and a docstore with the hash of every document, both written by `IngestionPipeline`.

    shortcut: LanceDB is embedded, so only one process may serve a data folder; move to a vector database server to run several.
    """

    def __init__(
        self,
        store: DocumentStore,
        embed_model: BaseEmbedding,
        folder_of: Callable[[str], Path | None],
        *,
        max_documents: int,
        max_document_bytes: int,
    ):
        self._store = store
        self._embed_model = embed_model
        self._folder_of = folder_of
        self._max_documents = max_documents
        self._max_document_bytes = max_document_bytes
        self._tasks: dict[str, asyncio.Task] = {}
        # One per user: whoever reads or rewrites the index on disk holds it. Nobody holds it while waiting for the embedding service.
        self._locks: dict[str, asyncio.Lock] = {}
        # One per user too, for checking the quota and putting a document in its place, which must not interleave.
        self._admin: dict[str, asyncio.Lock] = {}
        self._commits: set[asyncio.Task] = set()  # changes that run to the end even when whoever asked for them is cancelled

    def _admin_lock(self, user_id: str) -> asyncio.Lock:
        return self._admin.setdefault(user_id, asyncio.Lock())

    def _lock(self, user_id: str) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def _folder(self, user_id: str) -> Path:
        mine = self._folder_of(user_id)
        if mine is None:
            raise InvalidDocument("this user cannot have a knowledge base")
        return mine / KNOWLEDGE_DIR

    @staticmethod
    def _file(folder: Path, doc_id: str, name: str) -> Path:
        return folder / FILES_DIR / f"{doc_id}{PurePosixPath(name).suffix.lower()}"

    def _index_dir(self, folder: Path) -> Path:
        return folder / f"{INDEX_PREFIX}-{hashlib.sha1(self._embed_model.model_name.encode()).hexdigest()[:12]}"

    def _drop_other_indexes(self, folder: Path) -> None:
        """Indexes of other embedding models, and of the format before LanceDB, cannot be searched, and would keep the text of what is deleted or replaced."""
        for path in folder.glob(f"{INDEX_PREFIX}*"):
            if path != self._index_dir(folder):
                shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _docstore(index_dir: Path) -> SimpleDocumentStore:
        path = index_dir / DOCSTORE_FILE
        return SimpleDocumentStore.from_persist_path(str(path)) if path.exists() else SimpleDocumentStore()

    @staticmethod
    def _save(docstore: SimpleDocumentStore, index_dir: Path) -> None:
        temporary = index_dir / f"{DOCSTORE_FILE}.tmp"
        docstore.persist(str(temporary))
        os.replace(temporary, index_dir / DOCSTORE_FILE)

    def _stored_hash(self, folder: Path, doc_id: str) -> str | None:
        return self._docstore(self._index_dir(folder)).get_document_hash(doc_id)

    @staticmethod
    def _vectors(index_dir: Path) -> LanceDBVectorStore:
        # Made anew under the user's lock each time: an instance remembers that there was no table, and would overwrite one made since.
        return LanceDBVectorStore(uri=str(index_dir), mode="create")

    @staticmethod
    def _delete_chunks(store: LanceDBVectorStore, doc_id: str) -> None:
        with suppress(TableNotFoundError):
            store.delete(doc_id)

    @staticmethod
    def _compact(store: LanceDBVectorStore) -> None:
        """Drops old versions and rewrites every file with a deleted row in it: deleted text must not stay on disk. Nobody else reads while the user's lock is held."""
        try:
            store.table.optimize(
                cleanup_older_than=timedelta(0), compaction_options={"materialize_deletions": True, "materialize_deletions_threshold": 0.0}
            )
        except TableNotFoundError:
            pass
        except Exception:
            # What was asked for is written already, so it must not be reported as failed.
            logger.warning("compacting an index failed, removed text stays on disk until the next write", exc_info=True)

    def _write(self, folder: Path, source: SourceDocument, nodes: list[BaseNode]) -> None:
        """Puts `nodes` in place of whatever chunks the document had. Blocking, and called with the user's lock held."""
        index_dir = self._index_dir(folder)
        self._drop_other_indexes(folder)
        docstore, store = self._docstore(index_dir), self._vectors(index_dir)
        try:
            version = store.table.version
        except TableNotFoundError:
            version = None
        else:
            # Saved before the table is touched: cut off anywhere after this, no content passes for unchanged, and the next write removes what is there.
            docstore.set_document_hash(source.id_, WRITING)
            self._save(docstore, index_dir)
        pipeline = IngestionPipeline(
            transformations=[_Embedded(nodes)], docstore=docstore, vector_store=store, docstore_strategy=DocstoreStrategy.UPSERTS, disable_cache=True
        )
        try:
            # shortcut: a process killed in here leaves a failed document with no content (between the pipeline's delete and add) or with the new one (before the save), until it is indexed again.
            pipeline.run(documents=[source], store_doc_text=False)
            self._save(docstore, index_dir)
        except BaseException:
            if version is None:
                self._delete_chunks(store, source.id_)
            else:
                store.table.restore(version)
            self._compact(store)
            raise
        self._compact(store)

    def _erase(self, folder: Path, doc_id: str) -> None:
        """Blocking, and called with the user's lock held."""
        index_dir = self._index_dir(folder)
        self._drop_other_indexes(folder)
        if not index_dir.exists():
            return
        docstore, store = self._docstore(index_dir), self._vectors(index_dir)
        docstore.delete_document(doc_id, raise_error=False)
        self._save(docstore, index_dir)  # before the chunks go: a delete that fails half way must not leave their content passing for indexed
        self._delete_chunks(store, doc_id)
        self._compact(store)

    def _query(self, folder: Path, vector: list[float]) -> list[tuple[BaseNode, float]]:
        """The closest chunks with their cosine similarity. Blocking, and called with the user's lock held."""
        index_dir = self._index_dir(folder)
        if not index_dir.exists():
            return []
        try:
            result = self._vectors(index_dir).query(VectorStoreQuery(query_embedding=vector, similarity_top_k=TOP_K))
        except (TableNotFoundError, Warning):  # no table yet, or an emptied one
            return []
        # LanceDB answers exp(-squared distance), and between unit vectors the squared distance is 2 - 2 cos.
        return [(node, 1 + math.log(score) / 2) for node, score in zip(result.nodes, result.similarities)]

    async def documents(self, user_id: str) -> list[Document]:
        return await self._store.documents(user_id)

    async def _get(self, user_id: str, doc_id: str) -> Document:
        doc = await self._store.get(user_id, doc_id)
        if doc is None:
            raise DocumentNotFound(doc_id)
        return doc

    async def add(self, user_id: str, name: str, data: bytes) -> Document:
        """A new document, or, for a name the user has already, new content for that one."""
        return await self._to_the_end(self._add(user_id, name, data))  # given up half way, it would leave a document nothing is indexing

    async def _add(self, user_id: str, name: str, data: bytes) -> Document:
        clean = check(name, data, self._max_document_bytes)
        folder = self._folder(user_id)
        async with self._admin_lock(user_id):
            old = await self._store.find(user_id, clean)
            if old is None and await self._store.count(user_id) >= self._max_documents:
                raise InvalidDocument(f"a knowledge base holds at most {self._max_documents} documents")
            doc_id = old.id if old else uuid.uuid4().hex
            path = self._file(folder, doc_id, clean)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.tmp")
            try:
                temporary.write_bytes(data)
                if old:
                    await self._stop(doc_id)  # it may be reading the file
                try:
                    os.replace(temporary, path)
                except OSError:
                    if old:
                        await self._store.update(doc_id, status="failed", stage=None, error="the file could not be saved, upload it again")
                    raise
            finally:
                temporary.unlink(missing_ok=True)
            if old:
                await self._store.update(doc_id, size=len(data), status="pending", stage=None, done=0, total=0, error=None)
                doc = await self._get(user_id, doc_id)
            else:
                try:
                    doc = await self._store.add(doc_id, user_id, clean, len(data))
                except DocumentExists:
                    path.unlink(missing_ok=True)
                    raise
            self._start(doc)
        return doc

    def _start(self, doc: Document) -> None:
        task = asyncio.create_task(self._ingest(doc))
        self._tasks[doc.id] = task
        # An update reuses the id, so a finished task must only remove itself.
        task.add_done_callback(lambda done: self._tasks.get(doc.id) is done and self._tasks.pop(doc.id))

    async def _stop(self, doc_id: str) -> None:
        task = self._tasks.get(doc_id)
        if task:
            self._cancel(task)
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def _cancel(task: asyncio.Task) -> None:
        if not task.cancelling():  # a second cancel would cut short the wait for the parsing thread
            task.cancel()

    @staticmethod
    def _split(source: SourceDocument) -> list[BaseNode]:
        pipeline = IngestionPipeline(transformations=[SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)], disable_cache=True)
        return list(pipeline.run(documents=[source]))

    @staticmethod
    async def _in_thread[T](call: Callable[..., T], *args, **kwargs) -> T:
        """Cancelling waits for the thread: what it does (a file held open, which on Windows can then be neither replaced nor removed, or a request under way) must be over before anything else touches the document."""
        running = asyncio.ensure_future(asyncio.to_thread(call, *args, **kwargs))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            await asyncio.wait([running])
            running.exception()  # nobody wants it any more, and unread it would be logged as lost
            raise

    async def _ingest(self, doc: Document) -> None:
        try:
            folder = self._folder(doc.user_id)
            await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
            text = await self._in_thread(parse, self._file(folder, doc.id, doc.name))
            source = SourceDocument(text=text, doc_id=doc.id, metadata={"file_name": doc.name})
            async with self._lock(doc.user_id):
                unchanged = doc.indexed and await asyncio.to_thread(self._stored_hash, folder, doc.id) == source.hash
            if unchanged:
                await self._store.update(doc.id, status="ready", stage=None)
                return
            await self._store.update(doc.id, stage="chunking")
            nodes = await asyncio.to_thread(self._split, source)
            await self._store.update(doc.id, stage="embedding", total=len(nodes))
            for start in range(0, len(nodes), EMBED_BATCH):
                batch = nodes[start : start + EMBED_BATCH]
                vectors = await self._embed_model.aget_text_embedding_batch([n.get_content(metadata_mode=MetadataMode.EMBED) for n in batch])
                for node, vector in zip(batch, vectors):
                    node.embedding = _unit(vector)
                await self._store.update(doc.id, done=start + len(batch))
            await self._store.update(doc.id, stage="writing")
            await self._to_the_end(self._commit(doc, folder, source, nodes))
            await self._store.update(doc.id, status="ready", stage=None)
        except IndexingFailed as err:
            await self._store.update(doc.id, status="failed", stage=None, error=str(err))
        except Exception as err:
            logger.warning("indexing document %s failed", doc.id, exc_info=True)
            # Only the type: a library's own text can echo the service address and the key.
            await self._store.update(doc.id, status="failed", stage=None, error=f"indexing failed: {type(err).__name__}")

    async def _to_the_end[T](self, change: Coroutine[Any, Any, T]) -> T:
        """Runs a change that cancelling the caller must not cut short: a lock would be released while a thread is still writing, or a document left half updated."""
        task = asyncio.create_task(change)
        self._commits.add(task)
        task.add_done_callback(self._commits.discard)
        return await asyncio.shield(task)

    async def _commit(self, doc: Document, folder: Path, source: SourceDocument, nodes: list[BaseNode]) -> None:
        async with self._lock(doc.user_id):
            await asyncio.to_thread(self._write, folder, source, nodes)
            await self._store.update(doc.id, indexed=1, remote_current=None)  # what Bedrock had is older than this

    async def delete(self, user_id: str, doc_id: str) -> None:
        await self._to_the_end(self._delete(user_id, doc_id))

    async def _remove(self, folder: Path, doc: Document) -> None:
        """Takes the document out of the index."""
        async with self._lock(doc.user_id):
            await asyncio.to_thread(self._erase, folder, doc.id)

    async def _delete(self, user_id: str, doc_id: str) -> None:
        async with self._admin_lock(user_id):
            doc = await self._get(user_id, doc_id)
            await self._stop(doc.id)
            folder = self._folder(user_id)
            await self._remove(folder, doc)
            path = self._file(folder, doc.id, doc.name)
            path.unlink(missing_ok=True)
            path.with_name(f"{path.name}.tmp").unlink(missing_ok=True)  # left by an upload the process did not live through
            await self._store.delete(doc.id)

    async def retry(self, user_id: str, doc_id: str) -> Document:
        async with self._admin_lock(user_id):
            doc = await self._get(user_id, doc_id)
            if doc.status != "failed":
                raise NotRetryable(doc_id)
            await self._store.update(doc_id, status="pending", stage=None, done=0, total=0, error=None)
            doc = await self._get(user_id, doc_id)
            self._start(doc)
        return doc

    async def search(self, user_id: str, query: str) -> str:
        folder = self._folder(user_id)
        if not any(doc.indexed for doc in await self._store.documents(user_id)):
            return NO_DOCUMENTS
        try:
            vector = _unit(await self._embed_model.aget_query_embedding(query))
            async with self._lock(user_id):
                hits = await asyncio.to_thread(self._query, folder, vector)
        except Exception as err:
            logger.warning("knowledge search failed", exc_info=True)
            raise RuntimeError(f"search failed: {type(err).__name__}") from None
        if not hits:
            return NO_HITS
        return "\n\n".join(
            f"[{n}] {node.metadata.get('file_name', 'unknown')} (similarity {score:.2f})\n{node.get_content()}"
            for n, (node, score) in enumerate(hits, 1)
        )

    def tool_for(self, user_id: str) -> BaseTool:
        async def search(query: str) -> str:
            return await self.search(user_id, query)

        return StructuredTool.from_function(coroutine=search, name="KnowledgeSearch", description=TOOL_DESCRIPTION, args_schema=KnowledgeQuery)

    async def close(self) -> None:
        while self._tasks or self._commits:  # an upload still under way can start another task
            tasks = list(self._tasks.values())
            for task in tasks:
                self._cancel(task)
            await asyncio.gather(*tasks, *self._commits, return_exceptions=True)
