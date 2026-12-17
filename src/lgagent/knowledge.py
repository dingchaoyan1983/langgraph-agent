import asyncio
import logging
import uuid
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from langchain_core.tools import BaseTool, StructuredTool
from llama_index.core import Document as SourceDocument
from llama_index.core import StorageContext, VectorStoreIndex, load_index_from_storage
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import BaseNode, MetadataMode
from llama_index.core.vector_stores.simple import SimpleVectorStore
from llama_index.readers.file import DocxReader, PDFReader
from pydantic import BaseModel, Field

from .attachments import MAX_NAME, clean_name
from .documents import Document, DocumentExists, DocumentStore

logger = logging.getLogger(__name__)

EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
KNOWLEDGE_DIR = "knowledge"
FILES_DIR = "files"
INDEX_DIR = "index"
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
EMBED_BATCH = 10
TOP_K = 5
EXCERPT_CHARS = 500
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
    """No embedding model or no data folder, so there is no knowledge base."""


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


class KnowledgeQuery(BaseModel):
    query: str = Field(description="What to look for, as a question or as key terms")


class Knowledge:
    """The knowledge bases of all users. Each user's files and index are under `folder_of(user_id)/knowledge`.

    shortcut: the index is read from disk on every search and held in memory by `SimpleVectorStore`; fine for a few hundred documents, move to a real vector store beyond that.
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

    def _load(self, folder: Path) -> VectorStoreIndex | None:
        index_dir = folder / INDEX_DIR
        if not index_dir.exists():
            return None
        return load_index_from_storage(StorageContext.from_defaults(persist_dir=str(index_dir)), embed_model=self._embed_model)

    def _fresh(self) -> VectorStoreIndex:
        context = StorageContext.from_defaults(vector_store=SimpleVectorStore())
        return VectorStoreIndex(nodes=[], storage_context=context, embed_model=self._embed_model)

    @staticmethod
    def _persist(index: VectorStoreIndex, folder: Path) -> None:
        index.storage_context.persist(persist_dir=str(folder / INDEX_DIR))

    async def documents(self, user_id: str) -> list[Document]:
        return await self._store.documents(user_id)

    async def _get(self, user_id: str, doc_id: str) -> Document:
        doc = await self._store.get(user_id, doc_id)
        if doc is None:
            raise DocumentNotFound(doc_id)
        return doc

    async def add(self, user_id: str, name: str, data: bytes) -> Document:
        clean = check(name, data, self._max_document_bytes)
        folder = self._folder(user_id)
        doc_id = uuid.uuid4().hex
        path = self._file(folder, doc_id, clean)
        async with self._admin.setdefault(user_id, asyncio.Lock()):
            old = await self._store.find(user_id, clean)
            if old is None and await self._store.count(user_id) >= self._max_documents:
                raise InvalidDocument(f"a knowledge base holds at most {self._max_documents} documents")
            if old is not None:
                await self._remove(user_id, old)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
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
        task.add_done_callback(lambda _: self._tasks.pop(doc.id, None))

    @staticmethod
    def _split(doc: Document, text: str) -> list[BaseNode]:
        source = SourceDocument(text=text, doc_id=doc.id, metadata={"file_name": doc.name})
        return SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP).get_nodes_from_documents([source])

    async def _ingest(self, doc: Document) -> None:
        try:
            folder = self._folder(doc.user_id)
            await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
            text = await asyncio.to_thread(parse, self._file(folder, doc.id, doc.name))
            await self._store.update(doc.id, stage="chunking")
            nodes = await asyncio.to_thread(self._split, doc, text)
            await self._store.update(doc.id, stage="embedding", total=len(nodes))
            for start in range(0, len(nodes), EMBED_BATCH):
                batch = nodes[start : start + EMBED_BATCH]
                vectors = await self._embed_model.aget_text_embedding_batch([n.get_content(metadata_mode=MetadataMode.EMBED) for n in batch])
                for node, vector in zip(batch, vectors):
                    node.embedding = vector
                await self._store.update(doc.id, done=start + len(batch))
            await self._store.update(doc.id, stage="writing")
            async with self._lock(doc.user_id):
                index = self._load(folder) or self._fresh()
                index.insert_nodes(nodes)  # the nodes carry their vectors already, so this does not call the embedding service
                self._persist(index, folder)
            await self._store.update(doc.id, status="ready", stage=None)
        except IndexingFailed as err:
            await self._store.update(doc.id, status="failed", stage=None, error=str(err))
        except Exception as err:
            logger.warning("indexing document %s failed", doc.id, exc_info=True)
            # Only the type: a library's own text can echo the service address and the key.
            await self._store.update(doc.id, status="failed", stage=None, error=f"indexing failed: {type(err).__name__}")

    async def _remove(self, user_id: str, doc: Document) -> None:
        task = self._tasks.get(doc.id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        folder = self._folder(user_id)
        async with self._lock(user_id):
            index = self._load(folder)
            if index is not None:
                index.delete_ref_doc(doc.id, delete_from_docstore=True)
                self._persist(index, folder)
        self._file(folder, doc.id, doc.name).unlink(missing_ok=True)
        await self._store.delete(doc.id)

    async def delete(self, user_id: str, doc_id: str) -> None:
        await self._remove(user_id, await self._get(user_id, doc_id))

    async def retry(self, user_id: str, doc_id: str) -> Document:
        doc = await self._get(user_id, doc_id)
        if doc.status != "failed":
            raise NotRetryable(doc_id)
        await self._store.update(doc_id, status="pending", stage=None, done=0, total=0, error=None)
        doc = await self._get(user_id, doc_id)
        if doc.id not in self._tasks:  # a second retry that got here while the first was updating must not index it twice
            self._start(doc)
        return doc

    async def search(self, user_id: str, query: str) -> str:
        folder = self._folder(user_id)
        try:
            async with self._lock(user_id):
                index = self._load(folder)
            if index is None or not index.ref_doc_info:
                return NO_DOCUMENTS
            hits = await index.as_retriever(similarity_top_k=TOP_K).aretrieve(query)
        except Exception as err:
            logger.warning("knowledge search failed", exc_info=True)
            raise RuntimeError(f"search failed: {type(err).__name__}") from None
        if not hits:
            return NO_HITS
        return "\n\n".join(
            f"[{n}] {hit.node.metadata.get('file_name', 'unknown')} (similarity {hit.score or 0:.2f})\n{hit.node.get_content()[:EXCERPT_CHARS]}"
            for n, hit in enumerate(hits, 1)
        )

    def tool_for(self, user_id: str) -> BaseTool:
        async def search(query: str) -> str:
            return await self.search(user_id, query)

        return StructuredTool.from_function(coroutine=search, name="KnowledgeSearch", description=TOOL_DESCRIPTION, args_schema=KnowledgeQuery)

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
