# 02: 知识库用 IngestionPipeline 增量入库，向量库换成 LanceDB

**Goal:** 同名上传即更新同一份文档：内容没变就跳过，更新成功前和失败后旧内容照常可检索，删除和更新不在磁盘上留下旧正文。

**Architecture:**

- 入库分两步。第一步：`IngestionPipeline(SentenceSplitter)` 切分，再按每批 10 个调 embedding（保留现有进度显示），向量归一化为单位长度；这一步不碰任何存储。第二步：`IngestionPipeline(UPSERTS, SimpleDocumentStore, LanceDBVectorStore)`，变换只是交出第一步算好的片段，所以删旧和写新之间不等任何服务。
- 存储：每个用户、每个 embedding 模型一个目录 `users/<uid>/knowledge/index-<sha1(model_name)[:12]>/`，内含 LanceDB 表和 `docstore.json`（只存内容哈希，不存正文）。下一次入库或删除时移除其他 `index*` 目录（旧模型的，以及旧格式的 `index/`）。
- `documents` 表加 `indexed` 列：有过一次入库成功就是 1。检索用它判断"有没有文档"。
- 写索引在工作线程里跑，持有用户锁，用 `asyncio.shield` 保护，取消入库任务不会中途放开锁。
- 检索：先在锁外算问题向量，再在锁内查 LanceDB；`similarity` 仍是余弦值。

**Tech Stack:** Python 3.12、llama-index-core 0.14.26、`llama-index-vector-stores-lancedb` 0.7、pytest（`asyncio_mode = "auto"`）。

**Spec:** 无独立 spec；需求来自对话（见 Global Constraints），术语见 `CONTEXT.md`，决策见 `docs/adr/0008-knowledge-base-ingestion-pipeline-on-lancedb.md`。

**Ticket:** 无。

**Global Constraints:**

- 仍由用户在网页上传和删除；知识库仍是个人的；HTTP 接口、返回字段和网页界面不变。
- 入库用 `IngestionPipeline`（`docstore_strategy=UPSERTS`），向量库用 LanceDB。
- 增量按文档：内容没变跳过；变了整份重新切分和计算。
- 更新成功前和失败后旧内容可检索；列表里仍是一条文档，状态显示新版本的进度；重试的是新版本。
- v2 入库途中又传 v3：取消 v2，v1 继续可检索。更新途中删除：新旧一起删。
- 换 embedding 模型后，重传同名文件重新计算；旧文档需手动重传。
- 旧索引不做迁移：原来 `ready` 的文档标记为 `failed`，点重试重新入库。
- 代码、注释、错误文字沿用英文；README 沿用中文。命令用 `uv run --no-sync`（Task 1 除外）。不停用户正在运行的 `lgagent serve`。

**Checks:**

- 项目没有 Python 类型检查命令。
- 聚焦测试：`uv run --no-sync pytest tests/test_documents.py tests/test_knowledge.py tests/test_knowledge_engine.py tests/test_server_knowledge.py tests/test_playground_demo.py -q`
- 全量：`uv run --no-sync pytest -q`

**方案里的代码已在临时副本上跑过：** 全量 851 通过、2 跳过、1 失败；失败的 `test_wire_fixture.py` 是因为副本没带 `playground/` 样例文件。下面的 diff 用 `git apply` 应用（存成文件后执行 `git apply <file>`），或按内容手工修改。

## Task 1: 加依赖

**Files:**

- Modify: `pyproject.toml`、`uv.lock`

**Interfaces:**

- Produces: `from llama_index.vector_stores.lancedb import LanceDBVectorStore` 可导入。

**Checks:**

- `uv run --no-sync python -c "import lancedb, llama_index.vector_stores.lancedb"`

- [ ] **Step 1: 安装**

```bash
uv add "llama-index-vector-stores-lancedb>=0.7,<0.8"
uv run --no-sync python -c "import lancedb, llama_index.vector_stores.lancedb; print(lancedb.__version__)"
git diff --stat pyproject.toml uv.lock
```

Expected: 打印 `0.42.1`（或更新的小版本）；`uv.lock` 只有新增行。如果现有包的版本被改动，停下来告诉用户。

## Task 2: `documents` 表记录"有过可检索的版本"

**Files:**

- Modify: `src/lgagent/documents.py`
- Test: `tests/test_documents.py`

**Interfaces:**

- Produces: `Document.indexed: int`；`DocumentStore.update(doc_id, ...)` 多接受 `size`、`indexed`；`setup()` 给旧表加列并把 `ready` 行标记为 `failed`。`as_dict()` 不变。

**Checks:**

- `uv run --no-sync pytest tests/test_documents.py tests/test_knowledge.py -q`

- [ ] **Step 1: 写失败测试**

```diff
diff --git a/tests/test_documents.py b/tests/test_documents.py
--- a/tests/test_documents.py
+++ b/tests/test_documents.py
@@ -3,7 +3,7 @@
 import aiosqlite
 import pytest
 
-from lgagent.documents import DocumentExists, DocumentStore
+from lgagent.documents import SCHEMA, DocumentExists, DocumentStore
 
 
 @pytest.fixture
@@ -65,6 +65,18 @@
     await store.add("d2", "alice", "a.txt", 1)  # the name is free again
 
 
+async def test_a_table_from_before_the_index_format_changed_asks_for_its_ready_documents_to_be_indexed_again():
+    async with aiosqlite.connect(":memory:") as conn:
+        await conn.execute(SCHEMA.replace("    indexed INTEGER NOT NULL DEFAULT 0,\n", ""))
+        for doc_id, status in [("r", "ready"), ("f", "failed")]:
+            await conn.execute("INSERT INTO documents (id, user_id, name, size, status, created_at, updated_at) VALUES (?, 'alice', ?, 1, ?, 0, 0)", (doc_id, doc_id, status))
+        documents = DocumentStore(conn, asyncio.Lock())
+        await documents.setup()
+        await documents.setup()  # a second start changes nothing
+        got = {d.id: (d.status, d.error, d.indexed) for d in await documents.documents("alice")}
+    assert got == {"r": ("failed", "the index format changed, retry to index it again", 0), "f": ("failed", None, 0)}
+
+
 async def test_what_a_restart_interrupted_is_failed_and_what_is_done_stays(store):
     for doc_id, status in [("p", "pending"), ("i", "indexing"), ("r", "ready"), ("f", "failed")]:
         await store.add(doc_id, "alice", f"{doc_id}.txt", 1)
```

Expected: 文件保存。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_documents.py -q
```

Expected: 新测试失败（`Document` 没有 `indexed`），其余通过。

- [ ] **Step 3: 实现**

```diff
diff --git a/src/lgagent/documents.py b/src/lgagent/documents.py
--- a/src/lgagent/documents.py
+++ b/src/lgagent/documents.py
@@ -16,11 +16,12 @@
     error TEXT,
     created_at REAL NOT NULL,
     updated_at REAL NOT NULL,
+    indexed INTEGER NOT NULL DEFAULT 0,
     UNIQUE (user_id, name)
 )
 """
-COLUMNS = "id, user_id, name, size, status, stage, done, total, error, created_at, updated_at"
-UPDATABLE = {"status", "stage", "done", "total", "error"}
+COLUMNS = "id, user_id, name, size, status, stage, done, total, error, created_at, updated_at, indexed"
+UPDATABLE = {"size", "status", "stage", "done", "total", "error", "indexed"}
 
 
 class DocumentExists(Exception):
@@ -40,6 +41,7 @@
     error: str | None
     created_at: float
     updated_at: float
+    indexed: int  # 1 once a version of it is searchable, whatever became of the latest one
 
     def as_dict(self) -> dict:
         return {
@@ -65,6 +67,13 @@
     async def setup(self) -> None:
         async with self._lock:
             await self._conn.execute(SCHEMA)
+            cursor = await self._conn.execute("PRAGMA table_info(documents)")
+            if "indexed" not in {row[1] for row in await cursor.fetchall()}:
+                # The table is from before LanceDB: what it calls ready has its vectors in a format nothing reads now.
+                await self._conn.execute("ALTER TABLE documents ADD COLUMN indexed INTEGER NOT NULL DEFAULT 0")
+                await self._conn.execute(
+                    "UPDATE documents SET status = 'failed', stage = NULL, error = 'the index format changed, retry to index it again' WHERE status = 'ready'"
+                )
             await self._conn.commit()
 
     async def add(self, doc_id: str, user_id: str, name: str, size: int) -> Document:
```

Expected: 只改 `documents.py`。

- [ ] **Step 4: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_documents.py tests/test_knowledge.py -q
```

Expected: 全部通过。

## Task 3: `Knowledge` 换成 IngestionPipeline + LanceDB，同名上传改为更新

**Files:**

- Modify: `src/lgagent/knowledge.py`
- Test: `tests/test_knowledge.py`、`tests/test_server_knowledge.py`

**Interfaces:**

- Consumes: `Document.indexed`、`update(size=, indexed=)`（Task 2）；`LanceDBVectorStore`（Task 1）。
- Produces: `Knowledge` 的公开方法和签名不变（`add`、`delete`、`retry`、`search`、`documents`、`tool_for`、`close`），`engine.py`、`server.py` 不用改。行为变化：同名 `add` 返回原来的文档 id，列表位置不变（仍按创建时间排）。

**Checks:**

- `uv run --no-sync pytest tests/test_documents.py tests/test_knowledge.py tests/test_knowledge_engine.py tests/test_server_knowledge.py tests/test_playground_demo.py -q`

- [ ] **Step 1: 写失败测试**

```diff
diff --git a/tests/test_knowledge.py b/tests/test_knowledge.py
--- a/tests/test_knowledge.py
+++ b/tests/test_knowledge.py
@@ -75,14 +75,119 @@
     assert list((tmp_path / "users" / USER / "knowledge" / "files").iterdir()) == []
 
 
-async def test_the_same_name_replaces_the_document(kb):
+async def test_the_same_name_updates_the_document(kb):
     first = await kb.add(USER, "recipe.txt", b"apple pie recipe")
     await settled(kb, first.id)
     second = await kb.add(USER, "recipe.txt", b"banana bread recipe")
+    assert (second.id, second.status, second.size) == (first.id, "pending", 19)
     await settled(kb, second.id)
-    assert [d.id for d in await kb.documents(USER)] == [second.id]
+    assert [d.id for d in await kb.documents(USER)] == [first.id]
     found = await kb.search(USER, "recipe")
     assert "banana bread" in found and "apple pie" not in found
+    assert "[2]" not in found
+
+
+async def test_the_same_content_again_is_not_embedded_again(kb, embed):
+    doc = await kb.add(USER, "apples.txt", b"apple pie")
+    await settled(kb, doc.id)
+    embed.batches.clear()
+    await kb.add(USER, "apples.txt", b"apple pie")
+    assert (await settled(kb, doc.id)).status == "ready"
+    assert embed.batches == []
+    assert "[2]" not in await kb.search(USER, "apple")
+
+
+async def test_the_old_content_is_found_while_an_update_is_indexed_and_after_it_fails(kb, embed):
+    doc = await kb.add(USER, "recipe.txt", b"apple pie")
+    await settled(kb, doc.id)
+    embed.gate = asyncio.Event()
+    await kb.add(USER, "recipe.txt", b"banana bread")
+    await embedding(kb)
+    assert "apple pie" in await kb.search(USER, "apple")
+    embed.fail = True
+    with pytest.raises(RuntimeError):
+        await kb.search(USER, "apple")
+    embed.fail = False
+    await kb.close()  # cancels the update half way
+    assert "apple pie" in await kb.search(USER, "apple")
+
+
+async def test_an_update_that_fails_keeps_the_old_content_and_can_be_retried(kb, embed):
+    doc = await kb.add(USER, "recipe.txt", b"apple pie")
+    await settled(kb, doc.id)
+    embed.fail = True
+    await kb.add(USER, "recipe.txt", b"banana bread")
+    assert (await settled(kb, doc.id)).status == "failed"
+    embed.fail = False
+    assert "apple pie" in await kb.search(USER, "apple")
+    await kb.retry(USER, doc.id)
+    await settled(kb, doc.id)
+    found = await kb.search(USER, "banana")
+    assert "banana bread" in found and "apple pie" not in found
+
+
+async def test_a_second_update_takes_the_place_of_one_still_being_indexed(kb, embed):
+    doc = await kb.add(USER, "recipe.txt", b"apple pie")
+    await settled(kb, doc.id)
+    embed.gate = asyncio.Event()
+    await kb.add(USER, "recipe.txt", b"banana bread")
+    await embedding(kb)
+    await kb.add(USER, "recipe.txt", b"cat food")
+    embed.gate.set()
+    await settled(kb, doc.id)
+    found = await kb.search(USER, "cat")
+    assert "cat food" in found and "banana" not in found and "apple" not in found
+
+
+async def test_the_similarity_is_the_cosine(kb):
+    doc = await kb.add(USER, "apples.txt", b"apple")
+    await settled(kb, doc.id)
+    # The chunk is embedded with its file name in front, so it points the same way as the query but for the 0.01 floor.
+    assert "(similarity 1.00)" in await kb.search(USER, "apple")
+    assert "(similarity 0.0" in await kb.search(USER, "banana")
+
+
+async def test_another_embedding_model_starts_a_new_index_and_removes_the_old_one(kb, embed, tmp_path):
+    doc = await kb.add(USER, "apples.txt", b"apple pie")
+    await settled(kb, doc.id)
+    folder = tmp_path / "users" / USER / "knowledge"
+    [old] = folder.glob("index-*")
+    embed.model_name = "another-model"
+    assert await kb.search(USER, "apple") == "No relevant passages found in the knowledge base."
+    embed.batches.clear()
+    await kb.add(USER, "apples.txt", b"apple pie")
+    await settled(kb, doc.id)
+    assert embed.batches == [1]
+    assert not old.exists() and len(list(folder.glob("index-*"))) == 1
+    assert "apple pie" in await kb.search(USER, "apple")
+
+
+async def test_the_text_of_a_deleted_or_replaced_document_is_not_left_on_disk(kb, tmp_path):
+    def holding(text):
+        return [p for p in (tmp_path / "users" / USER / "knowledge").rglob("*") if p.is_file() and text in p.read_bytes()]
+
+    others = await kb.add(USER, "big.txt", LONG)
+    await settled(kb, others.id)
+    doc = await kb.add(USER, "secret.txt", b"apple zebra-first")
+    await settled(kb, doc.id)
+    await kb.add(USER, "secret.txt", b"apple zebra-second")
+    await settled(kb, doc.id)
+    assert holding(b"zebra-first") == []
+    await kb.delete(USER, doc.id)
+    assert holding(b"zebra-second") == []
+
+
+async def test_deleting_one_document_leaves_the_others_and_it_can_be_added_again(kb):
+    first = await kb.add(USER, "apples.txt", b"apple pie")
+    second = await kb.add(USER, "bananas.txt", b"banana bread")
+    await settled(kb, first.id)
+    await settled(kb, second.id)
+    await kb.delete(USER, first.id)
+    found = await kb.search(USER, "apple")
+    assert "banana bread" in found and "apple pie" not in found
+    again = await kb.add(USER, "apples.txt", b"apple pie")
+    await settled(kb, again.id)
+    assert "apple pie" in await kb.search(USER, "apple")
 
 
 async def test_a_document_belongs_to_its_user(kb):
```

```diff
diff --git a/tests/test_server_knowledge.py b/tests/test_server_knowledge.py
--- a/tests/test_server_knowledge.py
+++ b/tests/test_server_knowledge.py
@@ -44,12 +44,12 @@
         assert [d["name"] for d in await indexed(http)] == ["我的 文档.txt"]
 
 
-async def test_the_same_name_replaces_the_document(db, root):
+async def test_the_same_name_updates_the_document(db, root):
     async with knowledge(db, root) as (http, _):
         first = (await put(http, "a.txt", b"apple one")).json()
         await indexed(http)
         second = (await put(http, "a.txt", b"apple two")).json()
-        assert second["id"] != first["id"]
+        assert second["id"] == first["id"]
         assert [d["id"] for d in await indexed(http)] == [second["id"]]
 
 
```

Expected: 文件保存。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_knowledge.py tests/test_server_knowledge.py -q
```

Expected: 同名更新、内容不变跳过、更新失败保留旧内容、换模型等新测试失败。

- [ ] **Step 3: 实现**

```diff
diff --git a/src/lgagent/knowledge.py b/src/lgagent/knowledge.py
--- a/src/lgagent/knowledge.py
+++ b/src/lgagent/knowledge.py
@@ -1,28 +1,40 @@
 import asyncio
+import hashlib
 import logging
+import math
+import shutil
 import uuid
+import warnings
 from collections.abc import Callable
+from contextlib import suppress
+from datetime import timedelta
 from pathlib import Path, PurePosixPath
 
 from langchain_core.tools import BaseTool, StructuredTool
 from llama_index.core import Document as SourceDocument
-from llama_index.core import StorageContext, VectorStoreIndex, load_index_from_storage
 from llama_index.core.base.embeddings.base import BaseEmbedding
+from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
 from llama_index.core.node_parser import SentenceSplitter
-from llama_index.core.schema import BaseNode, MetadataMode
-from llama_index.core.vector_stores.simple import SimpleVectorStore
+from llama_index.core.schema import BaseNode, MetadataMode, TransformComponent
+from llama_index.core.storage.docstore import SimpleDocumentStore
+from llama_index.core.vector_stores.types import VectorStoreQuery
 from llama_index.readers.file import DocxReader, PDFReader
-from pydantic import BaseModel, Field
+from llama_index.vector_stores.lancedb import LanceDBVectorStore
+from llama_index.vector_stores.lancedb.base import TableNotFoundError
+from pydantic import BaseModel, Field, PrivateAttr
 
 from .attachments import MAX_NAME, clean_name
 from .documents import Document, DocumentExists, DocumentStore
 
 logger = logging.getLogger(__name__)
+# lancedb warns that other readers of old versions would fail; `_compact` is only called with the user's lock held.
+warnings.filterwarnings("ignore", message=r"optimize\(cleanup_older_than=0\)")
 
 EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
 KNOWLEDGE_DIR = "knowledge"
 FILES_DIR = "files"
-INDEX_DIR = "index"
+INDEX_PREFIX = "index"  # one folder per embedding model: vectors of two models cannot be compared
+DOCSTORE_FILE = "docstore.json"
 CHUNK_SIZE = 512
 CHUNK_OVERLAP = 64
 EMBED_BATCH = 10
@@ -95,6 +107,25 @@
     return text
 
 
+def _unit(vector: list[float]) -> list[float]:
+    """Scaled to length 1, so that the store's squared distance can be read back as cosine similarity."""
+    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
+    return [x / norm for x in vector]
+
+
+class _Ready(TransformComponent):
+    """Hands the pipeline that writes the chunks embedded beforehand, so that it waits for no service between removing a document's old chunks and adding the new ones."""
+
+    _nodes: list = PrivateAttr()
+
+    def __init__(self, nodes: list[BaseNode]):
+        super().__init__()
+        self._nodes = nodes
+
+    def __call__(self, nodes, **kwargs):
+        return self._nodes if nodes else []  # nothing to run means the pipeline found the document unchanged
+
+
 class KnowledgeQuery(BaseModel):
     query: str = Field(description="What to look for, as a question or as key terms")
 
@@ -102,7 +133,9 @@
 class Knowledge:
     """The knowledge bases of all users. Each user's files and index are under `folder_of(user_id)/knowledge`.
 
-    shortcut: the index is read from disk on every search and held in memory by `SimpleVectorStore`; fine for a few hundred documents, move to a real vector store beyond that.
+    Each user's index is a LanceDB table and a docstore with the hash of every document, both written by `IngestionPipeline`.
+
+    shortcut: LanceDB is embedded, so only one process may serve a data folder; move to a vector database server to run several.
     """
 
     def __init__(
@@ -124,6 +157,10 @@
         self._locks: dict[str, asyncio.Lock] = {}
         # One per user too, for checking the quota and putting a document in its place, which must not interleave.
         self._admin: dict[str, asyncio.Lock] = {}
+        self._commits: set[asyncio.Task] = set()  # writes to an index, which run to the end even when their document's task is cancelled
+
+    def _admin_lock(self, user_id: str) -> asyncio.Lock:
+        return self._admin.setdefault(user_id, asyncio.Lock())
 
     def _lock(self, user_id: str) -> asyncio.Lock:
         return self._locks.setdefault(user_id, asyncio.Lock())
@@ -138,19 +175,76 @@
     def _file(folder: Path, doc_id: str, name: str) -> Path:
         return folder / FILES_DIR / f"{doc_id}{PurePosixPath(name).suffix.lower()}"
 
-    def _load(self, folder: Path) -> VectorStoreIndex | None:
-        index_dir = folder / INDEX_DIR
+    def _index_dir(self, folder: Path) -> Path:
+        return folder / f"{INDEX_PREFIX}-{hashlib.sha1(self._embed_model.model_name.encode()).hexdigest()[:12]}"
+
+    def _drop_other_indexes(self, folder: Path) -> None:
+        """Indexes of other embedding models, and of the format before LanceDB, cannot be searched, and would keep the text of what is deleted or replaced."""
+        for path in folder.glob(f"{INDEX_PREFIX}*"):
+            if path != self._index_dir(folder):
+                shutil.rmtree(path, ignore_errors=True)
+
+    @staticmethod
+    def _docstore(index_dir: Path) -> SimpleDocumentStore:
+        path = index_dir / DOCSTORE_FILE
+        return SimpleDocumentStore.from_persist_path(str(path)) if path.exists() else SimpleDocumentStore()
+
+    @staticmethod
+    def _vectors(index_dir: Path) -> LanceDBVectorStore:
+        # Made anew under the user's lock each time: an instance remembers that there was no table, and would overwrite one made since.
+        return LanceDBVectorStore(uri=str(index_dir), mode="create")
+
+    @staticmethod
+    def _delete_chunks(store: LanceDBVectorStore, doc_id: str) -> None:
+        with suppress(TableNotFoundError):
+            store.delete(doc_id)
+
+    @staticmethod
+    def _compact(store: LanceDBVectorStore) -> None:
+        """Drops old versions and rewrites every file with a deleted row in it: deleted text must not stay on disk. Nobody else reads while the user's lock is held."""
+        with suppress(TableNotFoundError):
+            store.table.optimize(
+                cleanup_older_than=timedelta(0), compaction_options={"materialize_deletions": True, "materialize_deletions_threshold": 0.0}
+            )
+
+    def _write(self, folder: Path, source: SourceDocument, nodes: list[BaseNode]) -> None:
+        """Puts `nodes` in place of whatever chunks the document had. Blocking, and called with the user's lock held."""
+        index_dir = self._index_dir(folder)
+        self._drop_other_indexes(folder)
+        docstore, store = self._docstore(index_dir), self._vectors(index_dir)
+        if docstore.get_document_hash(source.id_) is None:
+            self._delete_chunks(store, source.id_)  # what a crash between the two writes below left behind
+        pipeline = IngestionPipeline(
+            transformations=[_Ready(nodes)], docstore=docstore, vector_store=store, docstore_strategy=DocstoreStrategy.UPSERTS, disable_cache=True
+        )
+        # shortcut: if the disk fails between the delete and the add in here, putting the previous content back is skipped as unchanged; delete the document and upload it again.
+        pipeline.run(documents=[source], store_doc_text=False)
+        docstore.persist(str(index_dir / DOCSTORE_FILE))
+        self._compact(store)
+
+    def _erase(self, folder: Path, doc_id: str) -> None:
+        """Blocking, and called with the user's lock held."""
+        index_dir = self._index_dir(folder)
+        self._drop_other_indexes(folder)
         if not index_dir.exists():
-            return None
-        return load_index_from_storage(StorageContext.from_defaults(persist_dir=str(index_dir)), embed_model=self._embed_model)
-
-    def _fresh(self) -> VectorStoreIndex:
-        context = StorageContext.from_defaults(vector_store=SimpleVectorStore())
-        return VectorStoreIndex(nodes=[], storage_context=context, embed_model=self._embed_model)
-
-    @staticmethod
-    def _persist(index: VectorStoreIndex, folder: Path) -> None:
-        index.storage_context.persist(persist_dir=str(folder / INDEX_DIR))
+            return
+        docstore, store = self._docstore(index_dir), self._vectors(index_dir)
+        self._delete_chunks(store, doc_id)
+        docstore.delete_document(doc_id, raise_error=False)
+        docstore.persist(str(index_dir / DOCSTORE_FILE))
+        self._compact(store)
+
+    def _query(self, folder: Path, vector: list[float]) -> list[tuple[BaseNode, float]]:
+        """The closest chunks with their cosine similarity. Blocking, and called with the user's lock held."""
+        index_dir = self._index_dir(folder)
+        if not index_dir.exists():
+            return []
+        try:
+            result = self._vectors(index_dir).query(VectorStoreQuery(query_embedding=vector, similarity_top_k=TOP_K))
+        except (TableNotFoundError, Warning):  # no table yet, or an emptied one
+            return []
+        # LanceDB answers exp(-squared distance), and between unit vectors the squared distance is 2 - 2 cos.
+        return [(node, 1 + math.log(score) / 2) for node, score in zip(result.nodes, result.similarities)]
 
     async def documents(self, user_id: str) -> list[Document]:
         return await self._store.documents(user_id)
@@ -162,55 +256,73 @@
         return doc
 
     async def add(self, user_id: str, name: str, data: bytes) -> Document:
+        """A new document, or, for a name the user has already, new content for that one."""
         clean = check(name, data, self._max_document_bytes)
         folder = self._folder(user_id)
-        doc_id = uuid.uuid4().hex
-        path = self._file(folder, doc_id, clean)
-        async with self._admin.setdefault(user_id, asyncio.Lock()):
+        async with self._admin_lock(user_id):
             old = await self._store.find(user_id, clean)
             if old is None and await self._store.count(user_id) >= self._max_documents:
                 raise InvalidDocument(f"a knowledge base holds at most {self._max_documents} documents")
-            if old is not None:
-                await self._remove(user_id, old)
+            doc_id = old.id if old else uuid.uuid4().hex
+            path = self._file(folder, doc_id, clean)
+            if old:
+                await self._stop(doc_id)
             path.parent.mkdir(parents=True, exist_ok=True)
             path.write_bytes(data)
-            try:
-                doc = await self._store.add(doc_id, user_id, clean, len(data))
-            except DocumentExists:
-                path.unlink(missing_ok=True)
-                raise
-        self._start(doc)
+            if old:
+                await self._store.update(doc_id, size=len(data), status="pending", stage=None, done=0, total=0, error=None)
+                doc = await self._get(user_id, doc_id)
+            else:
+                try:
+                    doc = await self._store.add(doc_id, user_id, clean, len(data))
+                except DocumentExists:
+                    path.unlink(missing_ok=True)
+                    raise
+            self._start(doc)
         return doc
 
     def _start(self, doc: Document) -> None:
         task = asyncio.create_task(self._ingest(doc))
         self._tasks[doc.id] = task
-        task.add_done_callback(lambda _: self._tasks.pop(doc.id, None))
-
-    @staticmethod
-    def _split(doc: Document, text: str) -> list[BaseNode]:
-        source = SourceDocument(text=text, doc_id=doc.id, metadata={"file_name": doc.name})
-        return SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP).get_nodes_from_documents([source])
+        # An update reuses the id, so a finished task must only remove itself.
+        task.add_done_callback(lambda done: self._tasks.get(doc.id) is done and self._tasks.pop(doc.id))
+
+    async def _stop(self, doc_id: str) -> None:
+        task = self._tasks.get(doc_id)
+        if task:
+            task.cancel()
+            await asyncio.gather(task, return_exceptions=True)
+
+    @staticmethod
+    def _split(source: SourceDocument) -> list[BaseNode]:
+        pipeline = IngestionPipeline(transformations=[SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)], disable_cache=True)
+        return list(pipeline.run(documents=[source]))
 
     async def _ingest(self, doc: Document) -> None:
         try:
             folder = self._folder(doc.user_id)
             await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
             text = await asyncio.to_thread(parse, self._file(folder, doc.id, doc.name))
+            source = SourceDocument(text=text, doc_id=doc.id, metadata={"file_name": doc.name})
+            async with self._lock(doc.user_id):
+                unchanged = doc.indexed and self._docstore(self._index_dir(folder)).get_document_hash(doc.id) == source.hash
+            if unchanged:
+                await self._store.update(doc.id, status="ready", stage=None)
+                return
             await self._store.update(doc.id, stage="chunking")
-            nodes = await asyncio.to_thread(self._split, doc, text)
+            nodes = await asyncio.to_thread(self._split, source)
             await self._store.update(doc.id, stage="embedding", total=len(nodes))
             for start in range(0, len(nodes), EMBED_BATCH):
                 batch = nodes[start : start + EMBED_BATCH]
                 vectors = await self._embed_model.aget_text_embedding_batch([n.get_content(metadata_mode=MetadataMode.EMBED) for n in batch])
                 for node, vector in zip(batch, vectors):
-                    node.embedding = vector
+                    node.embedding = _unit(vector)
                 await self._store.update(doc.id, done=start + len(batch))
             await self._store.update(doc.id, stage="writing")
-            async with self._lock(doc.user_id):
-                index = self._load(folder) or self._fresh()
-                index.insert_nodes(nodes)  # the nodes carry their vectors already, so this does not call the embedding service
-                self._persist(index, folder)
+            commit = asyncio.create_task(self._commit(doc, folder, source, nodes))
+            self._commits.add(commit)
+            commit.add_done_callback(self._commits.discard)
+            await asyncio.shield(commit)  # cancelling must not release the lock while a thread is still writing
             await self._store.update(doc.id, status="ready", stage=None)
         except IndexingFailed as err:
             await self._store.update(doc.id, status="failed", stage=None, error=str(err))
@@ -219,49 +331,47 @@
             # Only the type: a library's own text can echo the service address and the key.
             await self._store.update(doc.id, status="failed", stage=None, error=f"indexing failed: {type(err).__name__}")
 
-    async def _remove(self, user_id: str, doc: Document) -> None:
-        task = self._tasks.get(doc.id)
-        if task:
-            task.cancel()
-            await asyncio.gather(task, return_exceptions=True)
-        folder = self._folder(user_id)
-        async with self._lock(user_id):
-            index = self._load(folder)
-            if index is not None:
-                index.delete_ref_doc(doc.id, delete_from_docstore=True)
-                self._persist(index, folder)
-        self._file(folder, doc.id, doc.name).unlink(missing_ok=True)
-        await self._store.delete(doc.id)
+    async def _commit(self, doc: Document, folder: Path, source: SourceDocument, nodes: list[BaseNode]) -> None:
+        async with self._lock(doc.user_id):
+            await asyncio.to_thread(self._write, folder, source, nodes)
+            await self._store.update(doc.id, indexed=1)
 
     async def delete(self, user_id: str, doc_id: str) -> None:
-        await self._remove(user_id, await self._get(user_id, doc_id))
+        async with self._admin_lock(user_id):
+            doc = await self._get(user_id, doc_id)
+            await self._stop(doc.id)
+            folder = self._folder(user_id)
+            async with self._lock(user_id):
+                await asyncio.to_thread(self._erase, folder, doc.id)
+            self._file(folder, doc.id, doc.name).unlink(missing_ok=True)
+            await self._store.delete(doc.id)
 
     async def retry(self, user_id: str, doc_id: str) -> Document:
-        doc = await self._get(user_id, doc_id)
-        if doc.status != "failed":
-            raise NotRetryable(doc_id)
-        await self._store.update(doc_id, status="pending", stage=None, done=0, total=0, error=None)
-        doc = await self._get(user_id, doc_id)
-        if doc.id not in self._tasks:  # a second retry that got here while the first was updating must not index it twice
+        async with self._admin_lock(user_id):
+            doc = await self._get(user_id, doc_id)
+            if doc.status != "failed":
+                raise NotRetryable(doc_id)
+            await self._store.update(doc_id, status="pending", stage=None, done=0, total=0, error=None)
+            doc = await self._get(user_id, doc_id)
             self._start(doc)
         return doc
 
     async def search(self, user_id: str, query: str) -> str:
         folder = self._folder(user_id)
+        if not any(doc.indexed for doc in await self._store.documents(user_id)):
+            return NO_DOCUMENTS
         try:
+            vector = _unit(await self._embed_model.aget_query_embedding(query))
             async with self._lock(user_id):
-                index = self._load(folder)
-            if index is None or not index.ref_doc_info:
-                return NO_DOCUMENTS
-            hits = await index.as_retriever(similarity_top_k=TOP_K).aretrieve(query)
+                hits = await asyncio.to_thread(self._query, folder, vector)
         except Exception as err:
             logger.warning("knowledge search failed", exc_info=True)
             raise RuntimeError(f"search failed: {type(err).__name__}") from None
         if not hits:
             return NO_HITS
         return "\n\n".join(
-            f"[{n}] {hit.node.metadata.get('file_name', 'unknown')} (similarity {hit.score or 0:.2f})\n{hit.node.get_content()}"
-            for n, hit in enumerate(hits, 1)
+            f"[{n}] {node.metadata.get('file_name', 'unknown')} (similarity {score:.2f})\n{node.get_content()}"
+            for n, (node, score) in enumerate(hits, 1)
         )
 
     def tool_for(self, user_id: str) -> BaseTool:
@@ -275,3 +385,4 @@
         for task in tasks:
             task.cancel()
         await asyncio.gather(*tasks, return_exceptions=True)
+        await asyncio.gather(*self._commits, return_exceptions=True)
```

Expected: 只改 `knowledge.py`。

- [ ] **Step 4: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_documents.py tests/test_knowledge.py tests/test_knowledge_engine.py tests/test_server_knowledge.py tests/test_playground_demo.py -q
```

Expected: 全部通过。`table_names() is deprecated` 警告来自 LanceDB 集成包，可忽略。

## Task 4: 文档、实机验证、全量测试

**Files:**

- Modify: `README.md`
- Create: `.scratch/knowledge-base/verify_live.py`

**Interfaces:**

- Consumes: Task 3 的行为。

**Checks:**

- `uv run --no-sync pytest -q`

- [ ] **Step 1: 改 README**

```diff
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -107,7 +107,7 @@
 | `global/mcp.json`、`users/<user_id>/mcp.json` | 全局和个人的 MCP 服务配置，见[用户、Skill 与 MCP](#用户skill-与-mcp)。 |
 | `global/skills/<name>/SKILL.md`、`users/<user_id>/skills/<name>/SKILL.md` | 全局和个人的 Skill。 |
 | `users/<user_id>/workspace/` | 用户工作区，不是配置文件；同一用户的所有 Session 共用。 |
-| `users/<user_id>/knowledge/` | 用户知识库的原文件（`files/`）和向量索引（`index/`），不是配置文件；文档的状态在 `sessions.db` 的 `documents` 表。 |
+| `users/<user_id>/knowledge/` | 用户知识库的原文件（`files/`）和索引（`index-<嵌入模型的哈希>/`），不是配置文件；文档的状态在 `sessions.db` 的 `documents` 表。 |
 
 通过 Python 嵌入时，运行步数、超时和附件上限由 `Engine.open(...)` 参数配置，不是环境变量，见[引擎事件流](#引擎事件流约定)和[附件说明](#session-与附件)。
 
@@ -275,11 +275,11 @@
 
 - **启用**：设了 `LG_EMBED_MODEL` 才启用，并且要有数据目录（`serve` 和终端默认就有 `LG_ROOT=./agent-data`）；否则 `KnowledgeSearch` 不注册，下面的 `/knowledge` 接口返回 503。通过 Python 嵌入时用 `Engine.open(embed_model=, max_documents=100, max_document_bytes=20MB)`。
 - **嵌入模型**：`LG_PROVIDER=bedrock` 时，`LG_EMBED_MODEL` 填 Bedrock 嵌入模型 ID，经 `langchain-aws` 的 `BedrockEmbeddings` 调用；调用身份要有 `bedrock:InvokeModel`。已验证的只有 `amazon.titan-embed-text-v2:0`：真实调用确认输出 1024 维，中文文档入库和检索可用；上下文 8K 来自 Bedrock 模型卡，没有单独验证。Cohere Embed（如 `cohere.embed-multilingual-v3`）可以配置但没有验证：它们走 AWS Marketplace 订阅，v3 的上下文只有 512 token，而我们的片段是 512 token 再加文件名等元数据，可能超长。
-- **更换嵌入模型**：旧向量不再兼容，也不会被检测。先在界面里把所有文档逐个删除（删除不需要计算向量），再重新上传；只删磁盘文件会留下 `sessions.db` 的 `documents` 表里的旧记录。
-- **文档**：txt、md、pdf（要有文字层）、docx，按内容校验；单个最多 20MB，每个用户最多 100 份。名字去掉目录；同名上传替换旧文档（先取消旧的入库、删旧文件和片段，再入库新的）。扫描件和图片没有 OCR，入库时失败（`no text could be extracted from the document`）。
-- **入库**：上传立即返回，后台依次解析、切分（LlamaIndex `SentenceSplitter`，512 个 token、重叠 64）、embedding（每 10 个片段一批）、写索引。状态 `pending → indexing → ready / failed`；`indexing` 时 `stage` 是 `parsing`、`chunking`、`embedding`、`writing`，`progress` 是 embedding 已完成的片段数和总数；失败时 `error` 是原因，只有我们写的文字或 `indexing failed: <异常类型>`。只有 `ready` 的文档能被检索。进程重启时没完成的文档变成 `failed`（`interrupted by a restart`），用 retry 重新入库。
-- **存放**：原文件在 `users/<user_id>/knowledge/files/<文档 id>.<扩展名>`，向量索引（`SimpleVectorStore`）在 `users/<user_id>/knowledge/index/`，状态在 `sessions.db` 的 `documents` 表。每次检索都把索引读进内存，适合几百份文档以内。
-- **检索**：`KnowledgeSearch` 取最相似的 5 个片段，每个是 `[n] 文件名 (similarity 0.83)` 加最多 500 字的摘录；纯向量，不重排，不设相似度阈值。没有任何文档时（没上传过，或都删光了；只有 `pending`、`failed` 的文档也算没有）返回 `The knowledge base has no documents.`，有文档但没有命中时返回 `No relevant passages found in the knowledge base.`；检索出错是工具错误 `search failed: <异常类型>`，不会当作没有命中。主 Agent 和 Subagent 都有这个工具，种类是 `builtin`。
+- **更换嵌入模型**：每个模型用自己的索引目录。换了模型并重启后，旧文档检索不到，重新上传同名文件（内容没变也会重新计算）即可；旧模型的索引在下一次入库或删除时移除。
+- **文档**：txt、md、pdf（要有文字层）、docx，按内容校验；单个最多 20MB，每个用户最多 100 份。名字去掉目录；同名上传是更新这份文档（文档 id 不变；内容没变就直接是 `ready`，不重新计算向量）。扫描件和图片没有 OCR，入库时失败（`no text could be extracted from the document`）。
+- **入库**：上传立即返回，后台依次解析、切分（LlamaIndex `SentenceSplitter`，512 个 token、重叠 64）、embedding（每 10 个片段一批）、写索引（`IngestionPipeline`，`UPSERTS`）。状态 `pending → indexing → ready / failed`，说的是最新上传的内容；`indexing` 时 `stage` 是 `parsing`、`chunking`、`embedding`、`writing`，`progress` 是 embedding 已完成的片段数和总数；失败时 `error` 是原因，只有我们写的文字或 `indexing failed: <异常类型>`。更新还在入库或失败时，检索到的仍是更新前的内容。进程重启时没完成的文档变成 `failed`（`interrupted by a restart`），用 retry 重新入库。
+- **存放**：原文件在 `users/<user_id>/knowledge/files/<文档 id>.<扩展名>`，索引（LanceDB 向量表和记录内容哈希的 `docstore.json`）在 `users/<user_id>/knowledge/index-<嵌入模型的哈希>/`，状态在 `sessions.db` 的 `documents` 表。LanceDB 是嵌入式的，一个数据目录只能给一个进程用。从旧版本升级后，原来 `ready` 的文档变成 `failed`（`the index format changed, retry to index it again`），点重试即可。
+- **检索**：`KnowledgeSearch` 取最相似的 5 个片段，每个是 `[n] 文件名 (similarity 0.83)` 加整个片段；纯向量，不重排，不设相似度阈值。没有任何入库成功过的文档时（没上传过、都删光了，或只有还没成功过的文档）返回 `The knowledge base has no documents.`，有文档但没有命中时返回 `No relevant passages found in the knowledge base.`；检索出错是工具错误 `search failed: <异常类型>`，不会当作没有命中。主 Agent 和 Subagent 都有这个工具，种类是 `builtin`。
 - **限制**：删除文档不清除旧对话里已有的检索结果和引用；话题限制只检查用户消息，不检查检索内容；没有 OCR、重排、混合检索和结构化的来源链接；文档片段会发给 embedding 服务，命中片段会随工具消息发给回答模型；终端 CLI 能检索，但上传只有 HTTP 接口。
 
 ## 用 Docker 运行
@@ -325,7 +325,7 @@
 | `POST /mcp/{name}/authorize/complete` `{"callback_url": "..."}` | 手工粘贴回调地址完成授权，204 |
 | `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
 | `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |
-| `PUT /knowledge/documents/{name}` | 上传文档，请求体是原始字节，201 返回文档 `{id, name, size, status, stage, progress: {done, total}, error, created_at, updated_at}`（`status` 为 `pending`）；同名替换旧文档。400 名字不合法、类型不支持、为空、内容与类型不符、超过每用户 100 份；413 超过上限；409 同名文档正被另一个请求替换；503 未启用（先于 413 判断） |
+| `PUT /knowledge/documents/{name}` | 上传文档，请求体是原始字节，201 返回文档 `{id, name, size, status, stage, progress: {done, total}, error, created_at, updated_at}`（`status` 为 `pending`）；同名更新这份文档（`id` 不变）。400 名字不合法、类型不支持、为空、内容与类型不符、超过每用户 100 份；413 超过上限；409 同名文档正被另一个请求替换；503 未启用（先于 413 判断） |
 | `GET /knowledge/documents` | `{"documents": [...]}`，新的在前；入库进度靠轮询它 |
 | `POST /knowledge/documents/{id}/retry` | 重新入库一份 `failed` 的文档，返回该文档；不是 `failed` 时 409 |
 | `DELETE /knowledge/documents/{id}` | 删除文档（原文件、索引片段、记录），正在入库的先取消，204；别人的或不存在的是 404 |
```

Expected: README 不再说"同名替换"或 `SimpleVectorStore` 的 `index/`。

- [ ] **Step 2: 写实机验证脚本**

`.scratch/knowledge-base/verify_live.py`：

```python
"""Live check of the knowledge base on LanceDB with the real embedding model: add, update, delete.

    LG_PROVIDER=bedrock LG_EMBED_MODEL=global.cohere.embed-v4:0 AWS_REGION=ap-southeast-1 uv run --no-sync python .scratch/knowledge-base/verify_live.py

Needs AWS credentials (environment or profile).
"""

import asyncio
import tempfile
from pathlib import Path

import aiosqlite

from lgagent.documents import DocumentStore
from lgagent.knowledge import Knowledge
from lgagent.models import make_embed_model

USER = "alice"
QUESTION = "订单多久发货"


async def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = Knowledge(store, make_embed_model(), lambda user: Path(tmp) / "users" / user, max_documents=3, max_document_bytes=100_000)

            async def put(text: str) -> str:
                added = await kb.add(USER, "notes.txt", text.encode())
                while (doc := (await kb.documents(USER))[0]).status not in ("ready", "failed"):
                    await asyncio.sleep(0.2)
                assert doc.status == "ready", doc.error
                found = await kb.search(USER, QUESTION)
                print(found)
                return found

            assert "48 小时" in await put("订单在付款后 48 小时内发货。")
            updated = await put("订单在付款后 24 小时内发货。")
            assert "24 小时" in updated and "48 小时" not in updated
            [doc] = await kb.documents(USER)
            await kb.delete(USER, doc.id)
            assert await kb.search(USER, QUESTION) == "The knowledge base has no documents."
            await kb.close()
    print("OK")


asyncio.run(main())
```

Expected: 文件保存。

- [ ] **Step 3: 用真实 embedding 模型跑一次**

需要有效的 AWS 凭证。临时凭证过期时先让用户刷新 `~/.aws/credentials`。

```bash
AWS_PROFILE=891377395322_AccountOperatorL2 LG_PROVIDER=bedrock LG_EMBED_MODEL=global.cohere.embed-v4:0 AWS_REGION=ap-southeast-1 PYTHONUTF8=1 uv run --no-sync python .scratch/knowledge-base/verify_live.py
```

Expected: 三段检索结果（48 小时、24 小时），最后一行 `OK`。凭证无效时报 `indexing failed: ClientError`，记为未验证，不算通过。

- [ ] **Step 4: 全量测试和差异检查**

```bash
uv run --no-sync pytest -q
git diff --check
git status --short
```

Expected: 全部通过；`git status` 只有本方案涉及的文件，外加 `CONTEXT.md` 和 ADR 0008。

**浏览器验证：跳过。** 前端代码和接口字段都没变，前后端行为由 `test_server_knowledge.py` 和 `test_playground_demo.py` 覆盖。

## 审查后的修订

提交前审查复现了几处故障下的问题，用户同意修复。以下内容优先于 Task 3 的代码，测试见 `tests/test_knowledge.py`。

- 写索引：写之前把文档哈希换成占位值 `writing` 并存盘，记下表版本；流水线或存盘出错就 `restore` 到该版本。`docstore.json` 先写临时文件再 `os.replace`。整理（`optimize`）失败只记日志，不算入库失败。
- 上传：原文件先写临时文件再替换；放不进去时文档标记为 `failed`，不会卡在 `indexing`。
- 删除和写索引一样用 `asyncio.shield` 跑到底。
- `_Ready` 改名 `_Embedded`；读哈希移到工作线程。
- 复审后：取消解析时等线程结束（Windows 上打开的文件不能替换）；上传和删除一样跑到底；删除时先抹哈希再删片段；回滚后也整理一次；只有放置原文件失败才标 `failed`；清理 `.tmp` 残留。

## 未验证和已知限制

- Linux/Docker 镜像没跑过（本机没有 Docker）；Linux 下载量约增加 254MB，Windows 安装约 709MB。
- 真实 embedding 模型的端到端还没通过（写方案时凭证无效），见 Task 4 Step 3。
- LanceDB 是嵌入式的，一个数据目录只能给一个服务进程。
- 进程正好在流水线删旧和写新之间被杀，旧内容会丢，重新入库后恢复。
