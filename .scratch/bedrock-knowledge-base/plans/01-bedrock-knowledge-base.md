# 01：知识库可切换到 Bedrock Managed Knowledge Base

**Goal:** 配置了 `LG_BEDROCK_KB_ID` 和 `LG_BEDROCK_DATA_SOURCE_ID` 时，个人知识库改由 Bedrock Managed KB 入库和检索。

**Architecture:** 新增 `BedrockKnowledge(Knowledge)`。上传、重试、配额、后台任务、本地原文件和状态表沿用父类，只覆盖入库、删除、检索三处。每个版本在 Bedrock 里是一个独立文档，ID 为 `<文档 id>-<哈希>`；`documents` 表记录当前版本（`remote_current`）和尚未确认删掉的所有版本（`remote_all`）。检索过滤条件是 `user_id` 加当前版本列表。

**Tech Stack:** Python 3.12、boto3（`bedrock-agent`、`bedrock-agent-runtime`）、aiosqlite、pytest；playground 是 React + vitest。

**Spec:** `docs/adr/0009-knowledge-base-can-run-on-bedrock.md`

**Ticket:** 无（来自本次需求讨论）

**Global Constraints:**

- 整个部署二选一；配置了 Bedrock 时不需要 `LG_EMBED_MODEL`。
- 工具名 `KnowledgeSearch`、参数、HTTP 接口、状态和 `stage` 取值不变。
- 隔离：每次 `Retrieve` 由服务端强制加 `user_id` 过滤。
- 更新：新版本完全入库（`INDEXED`）后才删旧版本；更新中或失败时仍查到旧内容。
- Bedrock 后端单文件上限 6 MB，文件类型不变。
- 旧文档不自动迁移。
- 给用户看的错误只有我们自己写的文字或异常类型名。

**Checks:** 项目没有 Python 类型检查工具。用 `uv run --no-sync pytest`（服务进程占着 `lgagent.exe`，不带 `--no-sync` 会失败）；前端用 `pnpm typecheck` 和 `pnpm test`。改动前的基线：四个相关测试文件 103 passed。

**浏览器验证:** 跳过。前端只改一句提示文字，接口不变。

## Task 1: 状态表新列和父类的扩展点

**Files:**

- Modify: `src/lgagent/documents.py`、`src/lgagent/knowledge.py`
- Test: `tests/test_knowledge.py`

**Interfaces:**

- Produces: `Document.remote_current: str | None`、`Document.remote_all: str`（空格分隔）
- Produces: `Knowledge._in_thread(call, *args, **kwargs)`（静态协程，取消时等线程结束）
- Produces: `Knowledge._remove(folder: Path, doc: Document) -> None`（协程）

**Checks:** `uv run --no-sync pytest tests/test_knowledge.py -q`

- [ ] **Step 1: 写失败测试**，追加到 `tests/test_knowledge.py` 末尾

```python
async def test_a_local_upload_forgets_which_version_bedrock_had(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb._store.update(doc.id, remote_current="v1", remote_all="v1")
    await kb.add(USER, "apples.txt", b"banana bread")
    done = await settled(kb, doc.id)
    assert (done.remote_current, done.remote_all) == (None, "v1")


async def test_a_table_from_before_bedrock_gets_the_new_columns():
    async with aiosqlite.connect(":memory:") as conn:
        await conn.execute(
            "CREATE TABLE documents (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL, "
            "stage TEXT, done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, error TEXT, created_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, indexed INTEGER NOT NULL DEFAULT 0, UNIQUE (user_id, name))"
        )
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        doc = await store.add("d1", USER, "a.txt", 1)
    assert (doc.remote_current, doc.remote_all) == (None, "")
```

Expected: `uv run --no-sync pytest tests/test_knowledge.py -q` 有 2 个失败（没有 `remote_current`）。

- [ ] **Step 2: 改 `src/lgagent/documents.py`**

`SCHEMA` 在 `indexed` 行后、`UNIQUE` 前加两行：

```sql
    remote_current TEXT,
    remote_all TEXT NOT NULL DEFAULT '',
```

两个常量改为：

```python
COLUMNS = "id, user_id, name, size, status, stage, done, total, error, created_at, updated_at, indexed, remote_current, remote_all"
UPDATABLE = {"size", "status", "stage", "done", "total", "error", "indexed", "remote_current", "remote_all"}
```

`Document` 在 `indexed` 后加：

```python
    remote_current: str | None  # the version in the Bedrock knowledge base that is searched
    remote_all: str  # every version that may still be in there, space separated
```

`setup` 里从 `PRAGMA` 到 `commit` 之间改为：

```python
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
```

Expected: 迁移测试通过。

- [ ] **Step 3: 改 `src/lgagent/knowledge.py`**

用下面的方法替换 `_parse`：

```python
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
```

`_ingest` 里：

```python
            text = await self._in_thread(parse, self._file(folder, doc.id, doc.name))
```

`_commit` 里的更新改为：

```python
            await self._store.update(doc.id, indexed=1, remote_current=None)  # what Bedrock had is older than this
```

`_delete` 里的 `async with self._lock(user_id): await asyncio.to_thread(self._erase, ...)` 两行换成 `await self._remove(folder, doc)`，并在 `_delete` 前加：

```python
    async def _remove(self, folder: Path, doc: Document) -> None:
        """Takes the document out of the index."""
        async with self._lock(doc.user_id):
            await asyncio.to_thread(self._erase, folder, doc.id)
```

- [ ] **Step 4: 跑测试**

```bash
uv run --no-sync pytest tests/test_knowledge.py -q
```

Expected: 全部通过。

## Task 2: `BedrockKnowledge` 的入库和检索

**Files:**

- Create: `src/lgagent/bedrock_knowledge.py`、`tests/fake_bedrock.py`、`tests/test_bedrock_knowledge.py`

**Interfaces:**

- Consumes: Task 1 的 `_in_thread`、`remote_current`、`remote_all`
- Produces: `BedrockTarget(knowledge_base_id: str, data_source_id: str, agent, runtime)`
- Produces: `BedrockKnowledge(store, target, folder_of, *, max_documents, max_document_bytes)`
- Produces: `INLINE_LIMIT`、`POLL_SECONDS`
- Produces（测试）: `FakeBedrock().target(source="DS00000000") -> BedrockTarget`

**Checks:** `uv run --no-sync pytest tests/test_bedrock_knowledge.py -q`

- [ ] **Step 1: 写假客户端 `tests/fake_bedrock.py`**（每次调用都用 botocore 的真实接口定义校验参数）

```python
import boto3
from botocore.validate import validate_parameters

from lgagent.bedrock_knowledge import BedrockTarget

_AGENT = boto3.client("bedrock-agent", region_name="us-west-2").meta.service_model
_RUNTIME = boto3.client("bedrock-agent-runtime", region_name="us-west-2").meta.service_model


class FakeBedrock:
    """Stands for both Bedrock clients: the documents of one managed knowledge base, and the filter `BedrockKnowledge` sends."""

    def __init__(self):
        self.documents: dict[str, tuple[str, dict]] = {}  # id -> (text, attributes)
        self.ingested: list[str] = []
        self.contents: list[dict] = []
        self.status = "INDEXED"
        self.refuse_delete = False
        self.fail_search = False

    def target(self, source: str = "DS00000000") -> BedrockTarget:
        return BedrockTarget("KB00000000", source, self, self)

    def ingest_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("IngestKnowledgeBaseDocuments").input_shape)
        for document in params["documents"]:
            custom = document["content"]["custom"]
            inline = custom["inlineContent"]
            text = inline["textContent"]["data"] if inline["type"] == "TEXT" else inline["byteContent"]["data"].decode("latin-1")
            attributes = {a["key"]: a["value"]["stringValue"] for a in document["metadata"]["inlineAttributes"]}
            doc_id = custom["customDocumentIdentifier"]["id"]
            self.documents[doc_id] = (text, attributes)
            self.contents.append(inline)
            self.ingested.append(doc_id)
        return {}

    def get_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("GetKnowledgeBaseDocuments").input_shape)
        return {
            "documentDetails": [
                {"identifier": i, "status": self.status if i["custom"]["id"] in self.documents else "NOT_FOUND"} for i in params["documentIdentifiers"]
            ]
        }

    def delete_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("DeleteKnowledgeBaseDocuments").input_shape)
        if not self.refuse_delete:
            for identifier in params["documentIdentifiers"]:
                self.documents.pop(identifier["custom"]["id"], None)
        status = "IGNORED" if self.refuse_delete else "DELETING"
        return {"documentDetails": [{"identifier": i, "status": status} for i in params["documentIdentifiers"]]}

    def retrieve(self, **params):
        validate_parameters(params, _RUNTIME.operation_model("Retrieve").input_shape)
        if self.fail_search:
            raise RuntimeError("the endpoint and the key")
        search = params["retrievalConfiguration"]["managedSearchConfiguration"]
        user, versions = search["filter"]["andAll"]
        hits = [
            {"content": {"text": text}, "metadata": attributes}
            for text, attributes in self.documents.values()
            if attributes["user_id"] == user["equals"]["value"] and attributes["version"] in versions["in"]["value"]
        ]
        return {"retrievalResults": hits[: search["numberOfResults"]]}
```

Expected: 文件就位；`bedrock_knowledge` 还不存在。

- [ ] **Step 2: 写失败测试 `tests/test_bedrock_knowledge.py`**

```python
import asyncio

import aiosqlite
import pytest

import lgagent.bedrock_knowledge
from fake_bedrock import FakeBedrock
from lgagent.bedrock_knowledge import BedrockKnowledge
from lgagent.documents import DocumentStore
from lgagent.knowledge import InvalidDocument

USER = "alice"
NO_DOCUMENTS = "The knowledge base has no documents."


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(lgagent.bedrock_knowledge, "POLL_SECONDS", 0.01)
    return FakeBedrock()


@pytest.fixture
async def kb(tmp_path, fake):
    async with aiosqlite.connect(":memory:") as conn:
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        knowledge = BedrockKnowledge(store, fake.target(), lambda user: tmp_path / "users" / user, max_documents=3, max_document_bytes=100_000)
        yield knowledge
        await knowledge.close()


async def settled(kb, doc_id, user=USER):
    async with asyncio.timeout(10):
        while True:
            doc = next(d for d in await kb.documents(user) if d.id == doc_id)
            if doc.status in ("ready", "failed"):
                return doc
            await asyncio.sleep(0.01)


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


async def test_a_document_is_sent_to_the_knowledge_base_and_then_found(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    done = await settled(kb, doc.id)
    assert (done.status, done.stage, done.error) == ("ready", None, None)
    assert await kb.search(USER, "apple") == "[1] apples.txt\napple pie"


async def test_a_binary_document_is_sent_as_bytes(kb, fake):
    doc = await kb.add(USER, "apples.pdf", b"%PDF-1.4 apple")
    await settled(kb, doc.id)
    [content] = fake.contents
    assert content == {"type": "BYTE", "byteContent": {"mimeType": "application/pdf", "data": b"%PDF-1.4 apple"}}


async def test_a_user_finds_only_their_own_documents(kb):
    mine = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, mine.id)
    assert await kb.search("bob", "apple") == NO_DOCUMENTS
    theirs = await kb.add("bob", "bananas.txt", b"banana bread")
    await settled(kb, theirs.id, "bob")
    assert "banana" not in await kb.search(USER, "apple")
    assert "apple" not in await kb.search("bob", "banana")


async def test_a_document_the_knowledge_base_cannot_index_fails_and_can_be_retried(kb, fake):
    fake.status = "FAILED"
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "indexing failed: the knowledge base answered FAILED")
    assert await kb.search(USER, "apple") == NO_DOCUMENTS
    fake.status = "INDEXED"
    await kb.retry(USER, doc.id)
    assert (await settled(kb, doc.id)).status == "ready"


async def test_a_failing_search_is_an_error_without_the_services_own_text(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.fail_search = True
    with pytest.raises(RuntimeError, match=r"^search failed: RuntimeError$"):
        await kb.search(USER, "apple")
```

Expected: `uv run --no-sync pytest tests/test_bedrock_knowledge.py -q` 在导入时失败（`No module named 'lgagent.bedrock_knowledge'`）。

- [ ] **Step 3: 写 `src/lgagent/bedrock_knowledge.py`**

```python
import asyncio
import hashlib
import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .documents import Document, DocumentStore
from .knowledge import INDEX_PREFIX, NO_DOCUMENTS, NO_HITS, TOP_K, IndexingFailed, Knowledge

logger = logging.getLogger(__name__)

INLINE_LIMIT = 6 * 1024 * 1024  # the most a direct ingestion takes without going through S3
POLL_SECONDS = 2.0
INDEX_TIMEOUT = 600.0
FAILED_STATUSES = {"FAILED", "IGNORED", "PARTIALLY_INDEXED", "METADATA_PARTIALLY_INDEXED", "METADATA_UPDATE_FAILED"}
BINARY_TYPES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@dataclass(frozen=True)
class BedrockTarget:
    """A managed knowledge base with a custom data source, and the clients that reach it."""

    knowledge_base_id: str
    data_source_id: str
    agent: Any  # boto3 "bedrock-agent"
    runtime: Any  # boto3 "bedrock-agent-runtime"


def _identifier(version: str) -> dict:
    return {"dataSourceType": "CUSTOM", "custom": {"id": version}}


def _payload(version: str, user_id: str, name: str, data: bytes) -> dict:
    mime = BINARY_TYPES.get(PurePosixPath(name).suffix.lower())
    if mime:
        inline = {"type": "BYTE", "byteContent": {"mimeType": mime, "data": data}}
    else:
        inline = {"type": "TEXT", "textContent": {"data": data.decode("utf-8")}}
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

    def _version(self, doc_id: str, data: bytes) -> str:
        # The data source is part of it: the same content has to be sent again when that changes.
        return f"{doc_id}-{hashlib.sha256(self._target.data_source_id.encode() + data).hexdigest()[:16]}"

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

    async def _switch(self, doc: Document, version: str) -> None:
        """Makes `version` the one that is searched."""
        async with self._lock(doc.user_id):
            await self._store.update(doc.id, indexed=1, remote_current=version)

    async def _ingest(self, doc: Document) -> None:
        try:
            folder = self._folder(doc.user_id)
            await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
            data = await self._in_thread(self._file(folder, doc.id, doc.name).read_bytes)
            version = self._version(doc.id, data)
            async with self._lock(doc.user_id):
                current = await self._get(doc.user_id, doc.id)
                await self._in_thread(self._drop_local_indexes, folder)
                unchanged = current.remote_current == version
                if not unchanged:
                    # Written down before it is sent: whatever happens next, deleting the document finds it.
                    await self._store.update(doc.id, remote_all=" ".join(dict.fromkeys([*current.remote_all.split(), version])))
            if not unchanged:
                # shortcut: a full ingestion queue answers ValidationException and the document fails; retry by hand until that happens often.
                await self._call(self._target.agent.ingest_knowledge_base_documents, documents=[_payload(version, doc.user_id, doc.name, data)])
                await self._wait(version)
                await self._to_the_end(self._switch(doc, version))
            await self._store.update(doc.id, status="ready", stage=None)
        except IndexingFailed as err:
            await self._store.update(doc.id, status="failed", stage=None, error=str(err))
        except Exception as err:
            logger.warning("indexing document %s failed", doc.id, exc_info=True)
            await self._store.update(doc.id, status="failed", stage=None, error=f"indexing failed: {type(err).__name__}")

    async def search(self, user_id: str, query: str) -> str:
        self._folder(user_id)
        names = {doc.remote_current: doc.name for doc in await self._store.documents(user_id) if doc.remote_current}
        if not names:
            return NO_DOCUMENTS
        mine = {"andAll": [{"equals": {"key": "user_id", "value": user_id}}, {"in": {"key": "version", "value": list(names)}}]}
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
        hits = [
            (names[version], result["content"]["text"])
            for result in answer["retrievalResults"]
            # Checked again here: a hit that is not one of this user's current versions is never shown.
            if (version := result.get("metadata", {}).get("version")) in names and result["content"].get("text")
        ]
        if not hits:
            return NO_HITS
        return "\n\n".join(f"[{n}] {name}\n{text}" for n, (name, text) in enumerate(hits, 1))
```

- [ ] **Step 4: 跑测试**

```bash
uv run --no-sync pytest tests/test_bedrock_knowledge.py -q
```

Expected: 5 passed。

## Task 3: 更新删旧版本、删除文档

**Files:**

- Modify: `src/lgagent/bedrock_knowledge.py`
- Test: `tests/test_bedrock_knowledge.py`

**Interfaces:**

- Consumes: Task 1 的 `_remove`
- Produces: `BedrockKnowledge._delete_remote(versions: list[str]) -> list[str]`（返回没删掉的）

**Checks:** `uv run --no-sync pytest tests/test_bedrock_knowledge.py tests/test_knowledge.py -q`

- [ ] **Step 1: 写失败测试**，追加到 `tests/test_bedrock_knowledge.py`

```python
async def test_an_update_keeps_the_old_content_until_the_new_one_is_indexed(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.status = "IN_PROGRESS"
    await kb.add(USER, "recipe.txt", b"banana bread")
    await until(lambda: len(fake.ingested) == 2)
    assert "apple pie" in await kb.search(USER, "apple")
    assert "banana" not in await kb.search(USER, "apple")
    fake.status = "FAILED"
    assert (await settled(kb, doc.id)).status == "failed"
    assert "apple pie" in await kb.search(USER, "apple")
    fake.status = "INDEXED"
    await kb.retry(USER, doc.id)
    await settled(kb, doc.id)
    assert await kb.search(USER, "banana") == "[1] recipe.txt\nbanana bread"
    assert len(fake.documents) == 1


async def test_the_same_content_again_is_not_sent_again(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb.add(USER, "apples.txt", b"apple pie")
    assert (await settled(kb, doc.id)).status == "ready"
    assert len(fake.ingested) == 1


async def test_deleting_removes_every_version_from_the_knowledge_base(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.status = "FAILED"
    await kb.add(USER, "recipe.txt", b"banana bread")
    await settled(kb, doc.id)
    assert len(fake.documents) == 2
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_a_delete_the_knowledge_base_refuses_keeps_the_document_to_delete_again(kb, fake):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.refuse_delete = True
    with pytest.raises(InvalidDocument, match="delete it again"):
        await kb.delete(USER, doc.id)
    [kept] = await kb.documents(USER)
    assert kept.status == "failed"
    assert await kb.search(USER, "apple") == NO_DOCUMENTS
    fake.refuse_delete = False
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_an_old_version_that_could_not_be_removed_goes_with_the_document(kb, fake):
    doc = await kb.add(USER, "recipe.txt", b"apple pie")
    await settled(kb, doc.id)
    fake.refuse_delete = True
    await kb.add(USER, "recipe.txt", b"banana bread")
    assert (await settled(kb, doc.id)).status == "ready"
    assert "apple" not in await kb.search(USER, "apple")
    fake.refuse_delete = False
    await kb.delete(USER, doc.id)
    assert fake.documents == {}


async def test_deleting_while_the_knowledge_base_is_still_indexing_removes_it_there(kb, fake):
    fake.status = "IN_PROGRESS"
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await until(lambda: fake.ingested)
    await kb.delete(USER, doc.id)
    assert fake.documents == {} and await kb.documents(USER) == []


async def test_a_local_index_does_not_keep_the_text(kb, tmp_path):
    local = tmp_path / "users" / USER / "knowledge" / "index-abc"
    local.mkdir(parents=True)
    (local / "docstore.json").write_text("old text")
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    assert not local.exists()
```

Expected: 删除类测试和“更新后只剩一个版本”失败；`test_the_same_content_again_is_not_sent_again` 和 `test_a_local_index_does_not_keep_the_text` 已经通过，用来锁住行为。

- [ ] **Step 2: 改 `src/lgagent/bedrock_knowledge.py`**

导入改为：

```python
from .knowledge import INDEX_PREFIX, NO_DOCUMENTS, NO_HITS, TOP_K, IndexingFailed, InvalidDocument, Knowledge
```

常量区加：

```python
BATCH = 10  # the most one request takes
GONE_STATUSES = {"DELETING", "DELETE_IN_PROGRESS", "NOT_FOUND"}
```

用下面内容替换 `_switch`：

```python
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
```

- [ ] **Step 3: 跑测试**

```bash
uv run --no-sync pytest tests/test_bedrock_knowledge.py tests/test_knowledge.py -q
```

Expected: 全部通过（`test_bedrock_knowledge.py` 12 passed）。

## Task 4: 接线和配置

**Files:**

- Modify: `src/lgagent/bedrock_knowledge.py`、`src/lgagent/engine.py`、`src/lgagent/server.py:517`、`src/lgagent/cli.py:151`、`src/lgagent/nacos_sync.py:26-29`、`playground/src/components/KnowledgePanel.tsx:70`
- Test: `tests/test_bedrock_knowledge.py`、`tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `BedrockTarget`、`BedrockKnowledge`、`INLINE_LIMIT`
- Produces: `bedrock_target_from_env() -> BedrockTarget | None`
- Produces: `Engine.open(..., bedrock_kb: BedrockTarget | None = None)`

**Checks:**

- `uv run --no-sync pytest -q`
- 在 `playground/`：`pnpm typecheck`、`pnpm test`

- [ ] **Step 1: 写失败测试**

`tests/test_bedrock_knowledge.py`：导入区改为

```python
from fakes import FakeModel, ai
from lgagent.bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, bedrock_target_from_env
from lgagent.engine import Engine
```

末尾追加：

```python
def test_the_target_comes_from_both_ids_or_neither(monkeypatch):
    monkeypatch.delenv("LG_BEDROCK_KB_ID", raising=False)
    monkeypatch.delenv("LG_BEDROCK_DATA_SOURCE_ID", raising=False)
    assert bedrock_target_from_env() is None
    monkeypatch.setenv("LG_BEDROCK_KB_ID", "KB00000000")
    with pytest.raises(SystemExit, match="must be set together"):
        bedrock_target_from_env()
    monkeypatch.setenv("LG_BEDROCK_DATA_SOURCE_ID", "DS00000000")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    target = bedrock_target_from_env()
    assert (target.knowledge_base_id, target.data_source_id, target.runtime.meta.region_name) == ("KB00000000", "DS00000000", "us-west-2")


async def test_the_engine_uses_bedrock_without_an_embedding_model(tmp_path, fake):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(str(tmp_path / "s.db"), model, root=tmp_path / "agent-data", bedrock_kb=fake.target()) as engine:
        assert engine.knowledge_enabled and engine.max_document_bytes == INLINE_LIMIT
        [item async for item in engine.send("s1", "hi", user_id=USER)]
    assert "KnowledgeSearch" in model.bound[-1]
```

`tests/test_nacos_sync.py` 末尾追加：

```python
def test_the_bedrock_knowledge_base_ids_come_from_nacos():
    environ = {}
    apply_environment("LG_BEDROCK_KB_ID=k\nLG_BEDROCK_DATA_SOURCE_ID=d\n", environ)
    assert environ == {"LG_BEDROCK_KB_ID": "k", "LG_BEDROCK_DATA_SOURCE_ID": "d"}
```

Expected: 导入失败（没有 `bedrock_target_from_env`），nacos 测试失败。

- [ ] **Step 2: `src/lgagent/bedrock_knowledge.py`**：导入区加 `import os`，在 `BedrockTarget` 后加

```python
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
```

- [ ] **Step 3: `src/lgagent/engine.py`**

导入加：

```python
from .bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, BedrockTarget
```

`Engine.open` 参数末尾加 `bedrock_kb: BedrockTarget | None = None,`。`root_path = ...` 后加：

```python
        if bedrock_kb is not None:
            max_document_bytes = min(max_document_bytes, INLINE_LIMIT)
```

知识库构造段改为：

```python
            knowledge = None
            if root_path and (bedrock_kb is not None or embed_model is not None):
                documents = DocumentStore(saver.conn, saver.lock)
                await documents.setup()
                await documents.fail_unfinished()
                folder_of = partial(personal_dir, root_path)
                limits = {"max_documents": max_documents, "max_document_bytes": max_document_bytes}
                if bedrock_kb is not None:
                    knowledge = BedrockKnowledge(documents, bedrock_kb, folder_of, **limits)
                else:
                    knowledge = Knowledge(documents, embed_model, folder_of, **limits)
```

- [ ] **Step 4: 入口和白名单**

`server.py` 和 `cli.py` 各加导入 `from .bedrock_knowledge import bedrock_target_from_env`，并在各自的 `Engine.open(...)` 调用里加 `bedrock_kb=bedrock_target_from_env()`。

`nacos_sync.py` 的 `ENV_KEYS` 加一行：

```python
    "LG_BEDROCK_KB_ID", "LG_BEDROCK_DATA_SOURCE_ID",
```

`KnowledgePanel.tsx:70`：

```tsx
  if (disabled) return <p className="muted">知识库未启用（服务端没有配置 LG_EMBED_MODEL 或 Bedrock 知识库）。</p>;
```

- [ ] **Step 5: 跑测试**

```bash
uv run --no-sync pytest -q
pnpm typecheck
pnpm test
```

（后两条在 `playground/` 下执行。）Expected: 全部通过。

## Task 5: 文档和真实验证

**Files:**

- Modify: `README.md`（环境变量表、知识库一节）、`.env.example`、`docs/adr/0009-knowledge-base-can-run-on-bedrock.md`
- Create: `.scratch/bedrock-knowledge-base/verify_live.py`

**Interfaces:**

- Consumes: `bedrock_target_from_env`、`BedrockKnowledge`

**Checks:** `uv run --no-sync pytest -q`

- [ ] **Step 1: 文档**

`.env.example` 在 `# LG_EMBED_MODEL=` 后加：

```bash

# Keep the knowledge base in an Amazon Bedrock managed knowledge base with a custom data source instead.
# Set both or neither; LG_EMBED_MODEL is then not used. Region and credentials as for LG_PROVIDER=bedrock (AWS_REGION).
# LG_BEDROCK_KB_ID=
# LG_BEDROCK_DATA_SOURCE_ID=
```

`README.md` 环境变量表在 `LG_EMBED_MODEL` 行后加：

```markdown
| `LG_BEDROCK_KB_ID`、`LG_BEDROCK_DATA_SOURCE_ID` | 无 | 两个一起设，知识库改用 Bedrock Managed Knowledge Base（Custom 数据源），不再需要 `LG_EMBED_MODEL`，见[知识库](#知识库)。 |
```

知识库一节末尾加：

```markdown
- **Bedrock 后端**：设了 `LG_BEDROCK_KB_ID` 和 `LG_BEDROCK_DATA_SOURCE_ID` 就启用（见 `docs/adr/0009-knowledge-base-can-run-on-bedrock.md`）。上面的嵌入模型、入库和检索说明只适用于本地后端。区别：单个文档最多 6MB；解析、切分、向量化、混合检索和重排都由 Bedrock 做；检索结果不带相似度；状态里 `indexing` 的 `stage` 一直是 `parsing`。
  - 调用身份要有该知识库上的 `bedrock:Retrieve`、`bedrock:StartIngestionJob`、`bedrock:IngestKnowledgeBaseDocuments`、`bedrock:GetKnowledgeBaseDocuments`、`bedrock:DeleteKnowledgeBaseDocuments`。
  - 所有用户共用一个知识库，靠服务端的 `user_id` 过滤隔离；能直接访问这个知识库的人能看到所有人的文档。
  - 切换后端后旧文档检索不到，要重新上传。切回本地后删除的文档，在 Bedrock 里仍留有副本。
```

`docs/adr/0009-...md` 的 `Consequences` 第一条改为：

```markdown
- 切换后端不迁移旧文档，要重新放进去。Bedrock 后端入库和删除时会移除该用户的本地索引，避免切回后答出已删除的内容。
```

Expected: `git diff --stat` 列出这三个文档。

- [ ] **Step 2: 写 `.scratch/bedrock-knowledge-base/verify_live.py`**

```python
"""Live check against a real Bedrock managed knowledge base: add, search, isolate, update, delete, the size limit.

    AWS_REGION=us-west-2 LG_BEDROCK_KB_ID=... LG_BEDROCK_DATA_SOURCE_ID=... \
        uv run --no-sync python .scratch/bedrock-knowledge-base/verify_live.py [scan.pdf "a question about it"]
"""

import asyncio
import sys
import tempfile
import time
import uuid
from pathlib import Path

import aiosqlite

from lgagent.bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, bedrock_target_from_env
from lgagent.documents import DocumentStore


async def ready(kb, user, name, data):
    started = time.monotonic()
    doc = await kb.add(user, name, data)
    while (doc := next(d for d in await kb.documents(user) if d.id == doc.id)).status not in ("ready", "failed"):
        await asyncio.sleep(1)
    print(name, len(data), doc.status, doc.error, f"{time.monotonic() - started:.0f}s")
    return doc


async def main():
    target = bedrock_target_from_env()
    if target is None:
        raise SystemExit("LG_BEDROCK_KB_ID and LG_BEDROCK_DATA_SOURCE_ID are not set")
    alice, bob = f"verify-{uuid.uuid4().hex[:8]}", f"verify-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory() as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = BedrockKnowledge(store, target, lambda user: Path(tmp) / user, max_documents=10, max_document_bytes=INLINE_LIMIT)
            try:
                doc = await ready(kb, alice, "recipe.txt", "苹果派要用黄油。暗号是 ZEBRA-ONE。".encode())
                assert doc.status == "ready"
                found = await kb.search(alice, "苹果派的暗号是什么")
                print(found)
                assert "ZEBRA-ONE" in found
                await ready(kb, bob, "other.txt", b"bananas are yellow")
                assert "ZEBRA" not in await kb.search(bob, "ZEBRA-ONE")
                assert (await ready(kb, alice, "recipe.txt", "苹果派要用黄油。暗号是 ZEBRA-TWO。".encode())).status == "ready"
                found = await kb.search(alice, "苹果派的暗号是什么")
                assert "ZEBRA-TWO" in found and "ZEBRA-ONE" not in found
                line = b"the apple harvest was good this year. "
                await ready(kb, alice, "big.txt", (line * (INLINE_LIMIT // len(line)))[: INLINE_LIMIT - 1])
                if len(sys.argv) > 2:
                    path = Path(sys.argv[1])
                    await ready(kb, alice, path.name, path.read_bytes())
                    print(await kb.search(alice, sys.argv[2]))
            finally:
                for user in (alice, bob):
                    for doc in await kb.documents(user):
                        await kb.delete(user, doc.id)
                        print("deleted", doc.name)
                await kb.close()
    print("OK")


asyncio.run(main())
```

Expected: 文件就位。

- [ ] **Step 3: 用户建知识库**（需要你操作；控制台会自动建服务角色）

1. 区域选 `us-west-2`，进入 Amazon Bedrock AgentCore > Built-in tools > Knowledge Base，选 **Create Managed Knowledge Base**。
2. Embedding 保持 **Managed**，IAM 选 **Create and use a new service role**。
3. 数据源类型选 **Custom**。
4. 要验证扫描件，在 Advanced configurations 里开启 **Visual content in documents**。
5. 建好后记下知识库 ID 和数据源 ID。
6. 给运行服务的 IAM 身份授予 README 里列出的五个权限。

Expected: 拿到两个 10 位 ID。

- [ ] **Step 4: 跑真实验证**

```bash
AWS_REGION=us-west-2 LG_BEDROCK_KB_ID=<id> LG_BEDROCK_DATA_SOURCE_ID=<id> uv run --no-sync python .scratch/bedrock-knowledge-base/verify_live.py <扫描件.pdf> "<问题>"
```

Expected: 打印各文件的状态和耗时，两次检索结果，删除记录，最后一行 `OK`。`big.txt` 若是 `failed`，说明 6 MB 上限过高，需要调低 `INLINE_LIMIT`。扫描件能否查到只记录结果，不作为通过条件。没有 AWS 账号时本步骤标记为未验证。

- [ ] **Step 5: 全量测试**

```bash
uv run --no-sync pytest -q
```

Expected: 全部通过。

## 修订 1（评审后，已批准）

与上文冲突时以本节为准。

- 单文件上限由 6 MB 改为 4 MB（`INLINE_LIMIT = 4 * 1024 * 1024`）：接口内联内容上限 5,242,880 字节，整个请求另有 6 MB 配额，PDF 和 docx 以 base64 传输会膨胀约三分之一。
- `_ingest` 发送前再检查一次大小（本地后端留下的大文件可能经重试进来）。
- 版本 ID 改为 `<文档 id>-<内容哈希>-<随机串>`，每次发送都是新 ID；“内容没变”按前缀判断。
- `BedrockKnowledge.search` 持有用户锁，版本切换和检索不交错。
- 更换数据源后旧内容留在原数据源里，只在 README 写明。
- 更新过时的 README、`.env.example`、`KnowledgeDisabled` 说明；验证脚本在大文件失败时报错。

## 修订 2（复查后，替换修订 1 的对应条目）

- txt、md 也按 `BYTE` / `text/plain` 发送：按文本发送时汉字被转义，4 MB 中文的请求体约 8.4 MB。
- `search` 不持锁；检索期间当前版本变了就重查，最多 3 次。
- 内容没变时也执行 `_switch`，清掉上次中断留下的旧版本。
