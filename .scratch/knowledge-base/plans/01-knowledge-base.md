# 01: 用 LlamaIndex 做个人知识库：上传文档、入库、让 Agent 检索

**Goal:** 每个用户有一个个人知识库：可以上传 txt、md、pdf、docx，后台入库（解析、切分、embedding、写索引）并能看到入库状态；主 Agent 和 Subagent 通过只读工具 `KnowledgeSearch(query)` 检索它。

**Architecture:**

- 新模块 `src/lgagent/documents.py`：`DocumentStore`，`sessions.db` 里的 `documents` 表（状态、阶段、进度、失败原因），写法照 `AttachmentStore`，共用 `saver.conn` 与 `saver.lock`。
- 新模块 `src/lgagent/knowledge.py`：`check`（校验上传）、`parse`（本地 reader 取文本）、`Knowledge`（入库任务、检索、删除、重试，以及按用户生成 `KnowledgeSearch` 工具）。原文件在 `users/<uid>/knowledge/files/`，`SimpleVectorStore` 索引在 `users/<uid>/knowledge/index/`。
- 入库是后台 `asyncio.Task`：`parsing → chunking → embedding（每 10 个片段一批，更新进度）→ writing`。embedding 在锁外做，写索引时才占用户的索引锁，所以检索不会读到写了一半的索引。只有写完的文档在索引里，也就只有 `ready` 的文档能被检索。
- `Catalog` 在 `toolset(user_id)` 里追加 `KnowledgeSearch`，所以 `Task` 的 Subagent 自动也有（它们用同一个 `Toolset`）。`graph.py` 不改。
- `Engine.open(embed_model=...)` 与有 `root` 同时满足才启用；`Engine` 多四个方法 `knowledge_add / knowledge_list / knowledge_retry / knowledge_delete`。`models.make_embed_model()` 读 `LG_EMBED_MODEL`，经 `LG_BASE_URL` 的 OpenAI 兼容接口调用。
- HTTP：`PUT /knowledge/documents/{name}`（请求体是原始字节，同名替换）、`GET /knowledge/documents`、`POST /knowledge/documents/{id}/retry`、`DELETE /knowledge/documents/{id}`。
- Playground：`KnowledgePanel` 放在侧栏，自己轮询列表接口（有 `pending/indexing` 时每 2 秒一次），上传用 XHR 以显示上传进度。

**Tech Stack:** Python 3.12（`llama-index-core`、`llama-index-embeddings-openai`、`llama-index-readers-file`、`docx2txt`、Starlette/FastAPI、aiosqlite、pytest）、TypeScript/React（vitest、Testing Library）。

**Spec:** 无独立 spec，需求与决定来自对话，已写入 `CONTEXT.md`（"知识库""文档""入库"三条）和 `docs/adr/0006-in-process-llamaindex-knowledge-base.md`。

**Ticket:** 无。

**Global Constraints:**

- 范围：每个用户一个知识库，只有本人能上传、查看、删除和检索；不做全局库、不做多库。`user_id` 由调用方给定，检索工具不接收库 ID，库范围由服务端按 `user_id` 固定。
- 工具：内置、只读，名字 `KnowledgeSearch`，参数只有 `query`；主 Agent 和 Subagent 都有；种类沿用 `builtin`，不新增 `knowledge` 种类。
- 文档：只接受 `.txt`、`.md`、`.pdf`（要有文字层）、`.docx`，按内容校验（pdf 以 `%PDF-` 开头，docx 以 `PK\x03\x04` 开头，txt/md 是 UTF-8）；本地 reader，不接 LlamaParse，不做 OCR。单文件上限 20MB，每用户最多 100 份（`Engine.open(max_document_bytes=, max_documents=)`）。名字去掉目录；同名上传替换旧文档（先取消旧的入库任务、删旧文件和片段，再入库新的），不并存，不做版本和软删除。
- 切分：`SentenceSplitter(chunk_size=512, chunk_overlap=64)`，写成常量，不暴露配置。
- 状态：`pending → indexing → ready / failed`；`indexing` 时 `stage` 取 `parsing / chunking / embedding / writing`；`progress` 是 `{done, total}`（embedding 已完成的片段数和总数）；失败时 `error` 有原因。`error` 只放我们自己写的文字或 `indexing failed: <异常类型>`，不带库的异常内容（它可能回显 URL 和密钥）。进程重启时 `pending / indexing` 的文档改为 `failed`，`error` 是 `interrupted by a restart`，用 retry 重新入库。
- 检索：纯向量，`top_k=5`，不重排，不设相似度阈值。结果文本 `[n] 文件名 (similarity 0.83)` 加最多 500 字的摘录。没有任何文档、没有命中、检索出错是三种不同的结果：前两个是普通文本（`The knowledge base has no documents.`、`No relevant passages found in the knowledge base.`），出错是工具错误 `search failed: <异常类型>`。
- 不启用的条件：没有 `LG_ROOT`，或没有 embedding 模型（没设 `LG_EMBED_MODEL`）。此时 `KnowledgeSearch` 不注册，`/knowledge/...` 四个接口返回 503 `the knowledge base is not configured`。
- 接口：只信任 `X-User-Id`（同现有接口）；别人的文档 id 是 404，与不存在无法区分；入库 retry 只对 `failed` 的文档有效，否则 409；上传超过上限是 413（不读完就拒绝）；同名文档正在被另一个请求替换时 409。
- 不做：撤销旧对话里已有的检索结果和引用、结构化来源链接、混合检索、重排、扫描件 OCR、CLI 命令、SSE 推送。话题限制只检查用户消息，检索内容不检查。
- 术语：用 `CONTEXT.md` 的"知识库""文档""入库"；"附件"仍是随消息提交、随 Session 删除的文件，两者不混用。
- 工程：`pyproject.toml` 要加 `[tool.uv] link-mode = "copy"`。uv 默认用硬链接装包，`nltk` 的路径安全检查会拒绝有多个硬链接的文件，`SentenceSplitter` 在这样的环境里会抛 `PermissionError: refusing multiply-linked file`（已在临时环境验证，改成 copy 后正常）。
- 基线（改动前）：`.venv/Scripts/python.exe -m pytest -q` 是 690 passed、2 skipped；`pnpm test` 是 145 passed；`pnpm typecheck` 无错误。新增失败才算问题。
- `uv run` 会先同步项目，若有 `lgagent serve` 在运行，它会因 `lgagent.exe` 被占用而报错；下面的命令都用 `uv run --no-sync`。
- 改带中文的文件只用 edit 或 write 工具，不要用 PowerShell 管道给 Python 传中文。

**Checks:**

- `uv run --no-sync pytest tests/test_documents.py tests/test_knowledge_files.py tests/test_knowledge.py tests/test_embed_model.py tests/test_knowledge_engine.py tests/test_server_knowledge.py tests/test_playground_demo.py`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`
- 最后一个 Task：`uv run --no-sync pytest -q`

## Task 1: 依赖与 uv 的链接方式

**Files:**

- Modify: `pyproject.toml`
- Modify: `uv.lock`（由 `uv sync` 生成）

**Interfaces:**

- Produces: 可以 `import llama_index.core`、`llama_index.embeddings.openai`、`llama_index.readers.file`、`docx2txt`。

**Checks:**

- `uv run --no-sync python -c "from llama_index.core.node_parser import SentenceSplitter; print(len(SentenceSplitter().split_text('你好。再见。')))"`

- [ ] **Step 1: 加依赖和链接方式**

在 `pyproject.toml` 的 `dependencies` 末尾加四项，并在 `[tool.pytest.ini_options]` 之前加 `[tool.uv]`：

```toml
    "jinja2>=3.1.6",
    "llama-index-core>=0.14",
    "llama-index-embeddings-openai>=0.8",
    "llama-index-readers-file>=0.8",
    "docx2txt>=0.9",
]
```

```toml
[tool.uv]
# nltk (pulled in by llama-index) refuses files with several hard links, which is what uv makes by default.
link-mode = "copy"
```

Expected: 文件里有这两处。

- [ ] **Step 2: 同步依赖**

```bash
uv sync
```

Expected: 装上 llama-index 相关包，`uv.lock` 更新。若报 `failed to remove file ...lgagent.exe ... being used by another process`，先停掉正在运行的 `lgagent serve` 再重试。

- [ ] **Step 3: 烟测**

```bash
uv run --no-sync python -c "from llama_index.core.node_parser import SentenceSplitter; print(len(SentenceSplitter().split_text('你好。再见。')))"
uv run --no-sync python -c "from llama_index.readers.file import DocxReader, PDFReader; import docx2txt; print('readers ok')"
```

Expected: 第一条打印 `1`（没有 `PermissionError`）；第二条打印 `readers ok`。第一条若报 `refusing multiply-linked file`，说明 `nltk` 是用硬链接装的：`uv sync --reinstall-package nltk --reinstall-package llama-index-core` 后重试。

## Task 2: `documents` 表：`DocumentStore`

**Files:**

- Create: `src/lgagent/documents.py`
- Test: `tests/test_documents.py`

**Interfaces:**

- Produces:
  - `class DocumentExists(Exception)`：同一用户已有同名文档。
  - `@dataclass(frozen=True) class Document`：`id, user_id, name, size, status, stage, done, total, error, created_at, updated_at`；`as_dict() -> dict`（`id, name, size, status, stage, progress: {done, total}, error, created_at, updated_at`）。
  - `DocumentStore(conn, lock)`：`setup()`、`add(doc_id, user_id, name, size) -> Document`、`get(user_id, doc_id) -> Document | None`、`find(user_id, name) -> Document | None`、`documents(user_id) -> list[Document]`（新的在前）、`count(user_id) -> int`、`update(doc_id, **fields)`（只允许 `status, stage, done, total, error`）、`delete(doc_id)`、`fail_unfinished()`。

**Checks:**

- `uv run --no-sync pytest tests/test_documents.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_documents.py`：

```python
import asyncio

import aiosqlite
import pytest

from lgagent.documents import DocumentExists, DocumentStore


@pytest.fixture
async def store():
    async with aiosqlite.connect(":memory:") as conn:
        documents = DocumentStore(conn, asyncio.Lock())
        await documents.setup()
        yield documents


async def test_a_new_document_is_pending_and_the_newest_is_listed_first(store):
    first = await store.add("d1", "alice", "a.txt", 10)
    await store.add("d2", "alice", "b.txt", 20)
    assert (first.status, first.stage, first.done, first.total, first.error) == ("pending", None, 0, 0, None)
    assert [d.name for d in await store.documents("alice")] == ["b.txt", "a.txt"]
    assert first.as_dict() == {
        "id": "d1",
        "name": "a.txt",
        "size": 10,
        "status": "pending",
        "stage": None,
        "progress": {"done": 0, "total": 0},
        "error": None,
        "created_at": first.created_at,
        "updated_at": first.updated_at,
    }


async def test_a_name_is_taken_once_per_user(store):
    await store.add("d1", "alice", "a.txt", 1)
    with pytest.raises(DocumentExists):
        await store.add("d2", "alice", "a.txt", 1)
    await store.add("d3", "bob", "a.txt", 1)
    assert [d.id for d in await store.documents("bob")] == ["d3"]


async def test_a_document_is_found_by_id_and_by_name_for_its_own_user_only(store):
    await store.add("d1", "alice", "a.txt", 1)
    assert (await store.get("alice", "d1")).name == "a.txt"
    assert (await store.find("alice", "a.txt")).id == "d1"
    assert await store.get("bob", "d1") is None
    assert await store.find("bob", "a.txt") is None
    assert await store.count("alice") == 1 and await store.count("bob") == 0


async def test_an_update_changes_only_the_fields_it_names(store):
    await store.add("d1", "alice", "a.txt", 1)
    await store.update("d1", status="indexing", stage="embedding", total=21)
    await store.update("d1", done=10)
    doc = await store.get("alice", "d1")
    assert (doc.status, doc.stage, doc.done, doc.total, doc.error) == ("indexing", "embedding", 10, 21, None)
    assert doc.updated_at >= doc.created_at


async def test_delete_removes_the_row(store):
    await store.add("d1", "alice", "a.txt", 1)
    await store.delete("d1")
    assert await store.documents("alice") == []
    await store.add("d2", "alice", "a.txt", 1)  # the name is free again


async def test_what_a_restart_interrupted_is_failed_and_what_is_done_stays(store):
    for doc_id, status in [("p", "pending"), ("i", "indexing"), ("r", "ready"), ("f", "failed")]:
        await store.add(doc_id, "alice", f"{doc_id}.txt", 1)
        await store.update(doc_id, status=status)
    await store.fail_unfinished()
    got = {d.id: (d.status, d.error) for d in await store.documents("alice")}
    assert got == {
        "p": ("failed", "interrupted by a restart"),
        "i": ("failed", "interrupted by a restart"),
        "r": ("ready", None),
        "f": ("failed", None),
    }
```

Expected: 新用例都因 `lgagent.documents` 不存在而失败。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_documents.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.documents'`。

- [ ] **Step 3: 写最小实现**

`src/lgagent/documents.py`：

```python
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
    UNIQUE (user_id, name)
)
"""
COLUMNS = "id, user_id, name, size, status, stage, done, total, error, created_at, updated_at"
UPDATABLE = {"status", "stage", "done", "total", "error"}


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
```

Expected: 实现满足上面的行为；`update` 的列名只来自固定的白名单，不会拼进用户输入。

- [ ] **Step 4: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_documents.py
```

Expected: 6 passed。

## Task 3: 校验与解析：`check`、`parse`

**Files:**

- Create: `src/lgagent/knowledge.py`（本 Task 先写错误类型、`check`、`parse`）
- Create: `tests/documents_helpers.py`
- Test: `tests/test_knowledge_files.py`

**Interfaces:**

- Consumes: `clean_name`、`MAX_NAME` from `src/lgagent/attachments.py`。
- Produces:
  - 异常（文字都是我们自己的，可以直接给用户看，除 `KnowledgeDisabled` 的文字由服务端固定）：`InvalidDocument`、`IndexingFailed`、`KnowledgeDisabled`、`DocumentNotFound`、`NotRetryable`。
  - `EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}`。
  - `check(name: str, data: bytes, max_bytes: int) -> str`：返回去掉目录的名字，不合格抛 `InvalidDocument`。
  - `parse(path: Path) -> str`：返回文档的全部文字，没有文字抛 `IndexingFailed`。
  - 测试辅助 `mkpdf(text: str) -> bytes`、`mkdocx(text: str) -> bytes`（手工拼出的最小 pdf / docx，不需要额外依赖）。

**Checks:**

- `uv run --no-sync pytest tests/test_knowledge_files.py`

- [ ] **Step 1: 写测试辅助**

`tests/documents_helpers.py`：

```python
import io
import zipfile


def mkdocx(text: str) -> bytes:
    """The smallest .docx that docx2txt reads: a zip with the main document part."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return out.getvalue()


def mkpdf(text: str) -> bytes:
    """A one-page PDF with `text` (ASCII, no parentheses) in its text layer."""
    stream = f"BT /F1 12 Tf 10 50 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
```

Expected: 文件存在，可被 `tests` 目录下的测试 `from documents_helpers import ...`（`pythonpath = ["tests"]`）。

- [ ] **Step 2: 写失败的测试**

`tests/test_knowledge_files.py`：

```python
import pytest

from documents_helpers import mkdocx, mkpdf
from lgagent.knowledge import IndexingFailed, InvalidDocument, check, parse

MAX = 1024


def test_check_gives_back_the_name_without_directories():
    assert check("dir\\sub/Notes.MD", b"# hi", MAX) == "Notes.MD"


@pytest.mark.parametrize(
    "name, data, why",
    [
        ("", b"x", "name of 1 to 255"),
        ("a.exe", b"x", "not a supported type"),
        ("noextension", b"x", "not a supported type"),
        ("a.txt", b"", "is empty"),
        ("a.txt", b"x" * (MAX + 1), "larger than"),
        ("a.txt", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.md", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.pdf", b"not a pdf", "not a valid pdf"),
        ("a.docx", b"not a zip", "not a valid docx"),
    ],
)
def test_check_refuses_what_the_engine_cannot_read(name, data, why):
    with pytest.raises(InvalidDocument, match=why):
        check(name, data, MAX)


def test_check_accepts_the_four_types():
    for name, data in [("a.txt", b"hi"), ("a.md", "你好".encode()), ("a.pdf", mkpdf("hi")), ("a.docx", mkdocx("hi"))]:
        assert check(name, data, 100_000) == name


def test_parse_reads_text_markdown_pdf_and_docx(tmp_path):
    files = {
        "a.txt": "plain 文字".encode(),
        "b.md": b"# heading\n\nbody",
        "c.pdf": mkpdf("hello pdf world"),
        "d.docx": mkdocx("你好 docx world"),
    }
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    assert parse(tmp_path / "a.txt") == "plain 文字"
    assert "heading" in parse(tmp_path / "b.md")
    assert "hello pdf world" in parse(tmp_path / "c.pdf")
    assert "你好 docx world" in parse(tmp_path / "d.docx")


def test_parse_of_a_document_without_text_fails_with_a_reason(tmp_path):
    (tmp_path / "blank.txt").write_text("  \n ", encoding="utf-8")
    with pytest.raises(IndexingFailed, match="no text could be extracted"):
        parse(tmp_path / "blank.txt")
```

Expected: 都因 `lgagent.knowledge` 不存在而失败。

- [ ] **Step 3: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_knowledge_files.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.knowledge'`。

- [ ] **Step 4: 写最小实现**

`src/lgagent/knowledge.py`：

```python
from pathlib import Path, PurePosixPath

from llama_index.readers.file import DocxReader, PDFReader

from .attachments import MAX_NAME, clean_name

EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}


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
```

Expected: `parse` 对 pdf 和 docx 经 LlamaIndex 的 `PDFReader`、`DocxReader` 取文字。`check` 里"空"先于"太大"先于"格式"，与测试一致。

- [ ] **Step 5: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_knowledge_files.py
```

Expected: 全部通过。

## Task 4: `Knowledge`：入库、检索、删除、重试

**Files:**

- Modify: `src/lgagent/knowledge.py`
- Modify: `tests/fakes.py`（加 `KeywordEmbedding`）
- Test: `tests/test_knowledge.py`

**Interfaces:**

- Consumes: `DocumentStore`、`Document`、`DocumentExists`（Task 2）；`check`、`parse` 与各异常（Task 3）。
- Produces:
  - `Knowledge(store: DocumentStore, embed_model: BaseEmbedding, folder_of: Callable[[str], Path | None], *, max_documents: int, max_document_bytes: int)`。`folder_of(user_id)` 给出该用户的个人目录（`users/<uid>`），不能有知识库的用户给 `None`。
  - `async add(user_id, name, data) -> Document`（立即返回 `pending`，入库在后台）、`async documents(user_id) -> list[Document]`、`async retry(user_id, doc_id) -> Document`、`async delete(user_id, doc_id) -> None`、`async search(user_id, query) -> str`、`tool_for(user_id) -> BaseTool`（名字 `KnowledgeSearch`）、`async close() -> None`（取消还在跑的入库任务）。
  - 测试用 `KeywordEmbedding(words=[...], fail=False, delay=0, gate=None)`：按关键词出现次数做向量，确定且不联网；`gate` 是 `asyncio.Event`，设了就在 embedding 一批文档前等它；`batches` 记录每批的大小。

**Checks:**

- `uv run --no-sync pytest tests/test_knowledge.py tests/test_knowledge_files.py tests/test_documents.py`

- [ ] **Step 1: 加测试用的 embedding**

在 `tests/fakes.py` 的 import 区加：

```python
from llama_index.core.base.embeddings.base import BaseEmbedding
```

在文件末尾加：

```python
class KeywordEmbedding(BaseEmbedding):
    """Embeds a text as how often each keyword occurs in it, so a search is deterministic and needs no network."""

    words: list[str] = ["apple", "banana", "cat"]
    fail: bool = False
    delay: float = 0
    gate: asyncio.Event | None = None
    batches: list[int] = []

    def _vector(self, text: str) -> list[float]:
        low = text.lower()
        return [float(low.count(word)) + 0.01 for word in self.words]

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._vector(query)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        if self.fail:
            raise RuntimeError("boom https://secret.example/v1?key=abc")
        return self._vector(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._vector(text)

    async def _aget_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(len(texts))
        if self.fail:
            raise RuntimeError("boom https://secret.example/v1?key=abc")
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        return [self._vector(t) for t in texts]
```

Expected: 现有测试仍能 import `fakes`。

- [ ] **Step 2: 写失败的测试**

`tests/test_knowledge.py`：

```python
import asyncio

import aiosqlite
import pytest

from fakes import KeywordEmbedding
from lgagent.documents import DocumentStore
from lgagent.knowledge import DocumentNotFound, InvalidDocument, Knowledge, NotRetryable

USER = "alice"
NO_DOCUMENTS = "The knowledge base has no documents."
NO_HITS = "No relevant passages found in the knowledge base."
LONG = ("Apples are red. " * 1500).encode()  # about 21 chunks, so three embedding batches


@pytest.fixture
def embed():
    return KeywordEmbedding()


@pytest.fixture
async def kb(tmp_path, embed):
    async with aiosqlite.connect(":memory:") as conn:
        store = DocumentStore(conn, asyncio.Lock())
        await store.setup()
        knowledge = Knowledge(store, embed, lambda user: tmp_path / "users" / user, max_documents=3, max_document_bytes=100_000)
        yield knowledge
        await knowledge.close()


async def settled(kb, doc_id, user=USER):
    async with asyncio.timeout(10):
        while True:
            doc = next(d for d in await kb.documents(user) if d.id == doc_id)
            if doc.status in ("ready", "failed"):
                return doc
            await asyncio.sleep(0.01)


async def embedding(kb, user=USER):
    async with asyncio.timeout(10):
        while (doc := (await kb.documents(user))[0]).stage != "embedding":
            await asyncio.sleep(0.01)
    return doc


async def test_a_document_is_indexed_in_the_background_and_then_found(kb, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie is sweet")
    assert (doc.status, doc.name, doc.size) == ("pending", "apples.txt", 18)
    done = await settled(kb, doc.id)
    assert (done.status, done.stage, done.error) == ("ready", None, None)
    assert (tmp_path / "users" / USER / "knowledge" / "files" / f"{doc.id}.txt").read_bytes() == b"apple pie is sweet"
    found = await kb.search(USER, "apple")
    assert found.startswith("[1] apples.txt (similarity ")
    assert "apple pie is sweet" in found


async def test_a_search_with_no_documents_says_so(kb):
    assert await kb.search(USER, "apple") == NO_DOCUMENTS


async def test_deleting_the_last_document_leaves_nothing_to_find(kb, tmp_path):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    await kb.delete(USER, doc.id)
    assert await kb.search(USER, "apple") == NO_HITS
    assert await kb.documents(USER) == []
    assert list((tmp_path / "users" / USER / "knowledge" / "files").iterdir()) == []


async def test_the_same_name_replaces_the_document(kb):
    first = await kb.add(USER, "recipe.txt", b"apple pie recipe")
    await settled(kb, first.id)
    second = await kb.add(USER, "recipe.txt", b"banana bread recipe")
    await settled(kb, second.id)
    assert [d.id for d in await kb.documents(USER)] == [second.id]
    found = await kb.search(USER, "recipe")
    assert "banana bread" in found and "apple pie" not in found


async def test_a_document_belongs_to_its_user(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    assert await kb.search("bob", "apple") == NO_DOCUMENTS
    assert await kb.documents("bob") == []
    with pytest.raises(DocumentNotFound):
        await kb.delete("bob", doc.id)
    with pytest.raises(DocumentNotFound):
        await kb.retry("bob", doc.id)


async def test_progress_shows_while_embedding_and_ends_complete(kb, embed):
    embed.gate = asyncio.Event()
    doc = await kb.add(USER, "long.txt", LONG)
    current = await embedding(kb)
    assert (current.status, current.done) == ("indexing", 0) and current.total > 10
    embed.gate.set()
    done = await settled(kb, doc.id)
    assert (done.status, done.done) == ("ready", done.total)
    assert sum(embed.batches) == done.total and max(embed.batches) <= 10


async def test_a_failed_embedding_fails_the_document_without_leaking_the_error_and_can_be_retried(kb, embed):
    embed.fail = True
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "indexing failed: RuntimeError")
    embed.fail = False
    retried = await kb.retry(USER, doc.id)
    assert (retried.status, retried.error) == ("pending", None)
    assert (await settled(kb, doc.id)).status == "ready"
    with pytest.raises(NotRetryable):
        await kb.retry(USER, doc.id)


async def test_a_document_without_text_fails_with_a_reason(kb):
    doc = await kb.add(USER, "blank.txt", b"   \n")
    failed = await settled(kb, doc.id)
    assert (failed.status, failed.error) == ("failed", "no text could be extracted from the document")


async def test_a_failing_search_is_an_error_and_not_an_empty_result(kb, embed):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    embed.fail = True
    with pytest.raises(RuntimeError, match=r"^search failed: RuntimeError$"):
        await kb.search(USER, "apple")


async def test_the_quota_counts_documents_but_not_replacements(kb):
    for n in range(3):
        await kb.add(USER, f"d{n}.txt", b"apple")
    with pytest.raises(InvalidDocument, match="at most 3"):
        await kb.add(USER, "d3.txt", b"apple")
    await kb.add(USER, "d0.txt", b"apple again")
    assert len(await kb.documents(USER)) == 3


async def test_a_file_that_is_not_allowed_is_refused_before_anything_is_stored(kb):
    with pytest.raises(InvalidDocument, match="not a supported type"):
        await kb.add(USER, "virus.exe", b"x")
    assert await kb.documents(USER) == []


async def test_deleting_a_document_that_is_being_indexed_stops_it(kb, embed):
    embed.gate = asyncio.Event()
    doc = await kb.add(USER, "long.txt", LONG)
    await embedding(kb)
    await kb.delete(USER, doc.id)
    embed.gate.set()
    assert await kb.documents(USER) == []
    assert await kb.search(USER, "apple") == NO_DOCUMENTS


async def test_the_tool_searches_for_its_user(kb):
    doc = await kb.add(USER, "apples.txt", b"apple pie")
    await settled(kb, doc.id)
    tool = kb.tool_for(USER)
    assert tool.name == "KnowledgeSearch"
    assert "apples.txt" in await tool.ainvoke({"query": "apple"})
    assert await kb.tool_for("bob").ainvoke({"query": "apple"}) == NO_DOCUMENTS
```

Expected: 都因 `Knowledge` 不存在而失败（`ImportError`）。

- [ ] **Step 3: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_knowledge.py
```

Expected: `ImportError: cannot import name 'Knowledge'`。

- [ ] **Step 4: 实现 `Knowledge`**

把 `src/lgagent/knowledge.py` 顶部的 import 与常量区换成下面这段（`check`、`parse` 与异常类原样保留在后面）：

```python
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
```

并在文件末尾追加：

```python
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

    def _lock(self, user_id: str) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def _folder(self, user_id: str) -> Path:
        mine = self._folder_of(user_id)
        if mine is None:
            raise InvalidDocument("this user cannot have a knowledge base")
        return mine / KNOWLEDGE_DIR

    @staticmethod
    def _file(folder: Path, doc: Document) -> Path:
        return folder / FILES_DIR / f"{doc.id}{PurePosixPath(doc.name).suffix.lower()}"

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
        old = await self._store.find(user_id, clean)
        if old is None and await self._store.count(user_id) >= self._max_documents:
            raise InvalidDocument(f"a knowledge base holds at most {self._max_documents} documents")
        if old is not None:
            await self._remove(user_id, old)
        doc_id = uuid.uuid4().hex
        path = folder / FILES_DIR / f"{doc_id}{PurePosixPath(clean).suffix.lower()}"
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
        folder = self._folder(doc.user_id)
        try:
            await self._store.update(doc.id, status="indexing", stage="parsing", done=0, total=0, error=None)
            text = await asyncio.to_thread(parse, self._file(folder, doc))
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
        self._file(folder, doc).unlink(missing_ok=True)
        await self._store.delete(doc.id)

    async def delete(self, user_id: str, doc_id: str) -> None:
        await self._remove(user_id, await self._get(user_id, doc_id))

    async def retry(self, user_id: str, doc_id: str) -> Document:
        doc = await self._get(user_id, doc_id)
        if doc.status != "failed":
            raise NotRetryable(doc_id)
        await self._store.update(doc_id, status="pending", stage=None, done=0, total=0, error=None)
        doc = await self._get(user_id, doc_id)
        self._start(doc)
        return doc

    async def search(self, user_id: str, query: str) -> str:
        folder = self._folder(user_id)
        async with self._lock(user_id):
            index = self._load(folder)
        if index is None:
            return NO_DOCUMENTS
        try:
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
```

Expected: 与已验证的探针一致：预先带向量的节点 `insert_nodes` 不再调用 embedding，`delete_ref_doc` 按文档 id 删光它的片段。

- [ ] **Step 5: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_knowledge.py tests/test_knowledge_files.py tests/test_documents.py
```

Expected: 全部通过。若 `test_progress_shows_while_embedding_and_ends_complete` 报 `current.total > 10` 不成立，把 `LONG` 里的 `1500` 调大，直到文本分成多于 10 个片段。

## Task 5: 接入 `Catalog`、`Engine`、`models`、CLI

**Files:**

- Modify: `src/lgagent/catalog.py`（把 `_personal_dir` 的逻辑提成模块函数 `personal_dir`；`Catalog` 接收 `knowledge`）
- Modify: `src/lgagent/engine.py`
- Modify: `src/lgagent/models.py`
- Modify: `src/lgagent/cli.py:149`
- Test: `tests/test_embed_model.py`、`tests/test_knowledge_engine.py`

**Interfaces:**

- Consumes: `Knowledge`、`DocumentStore`、`Document`、`KnowledgeDisabled`。
- Produces:
  - `catalog.personal_dir(root: Path, user_id: str) -> Path | None`。
  - `Catalog(root, pool, credentials, knowledge: Knowledge | None = None)`；`toolset(user_id)` 在 `knowledge` 非空且用户有个人目录时追加 `knowledge.tool_for(user_id)`。
  - `Engine.open(..., embed_model: BaseEmbedding | None = None, max_documents: int = 100, max_document_bytes: int = 20 * 1024 * 1024)`；属性 `engine.max_document_bytes`。
  - `async Engine.knowledge_add(user_id, name, data) -> Document`、`knowledge_list(user_id) -> list[Document]`、`knowledge_retry(user_id, doc_id) -> Document`、`knowledge_delete(user_id, doc_id) -> None`；未启用时抛 `KnowledgeDisabled`，`user_id` 不合法抛 `InvalidUserId`。
  - `models.make_embed_model() -> OpenAIEmbedding | None`。

**Checks:**

- `uv run --no-sync pytest tests/test_embed_model.py tests/test_knowledge_engine.py tests/test_users.py tests/test_engine.py tests/test_cli.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_embed_model.py`：

```python
import pytest
from llama_index.embeddings.openai import OpenAIEmbedding

from lgagent.models import make_embed_model


def test_no_embedding_model_means_no_knowledge_base(monkeypatch):
    monkeypatch.delenv("LG_EMBED_MODEL", raising=False)
    assert make_embed_model() is None


def test_a_named_model_needs_the_key(monkeypatch):
    monkeypatch.setenv("LG_EMBED_MODEL", "some-embedding")
    monkeypatch.delenv("DMXAPI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="DMXAPI_API_KEY"):
        make_embed_model()


def test_the_model_is_called_through_the_chat_models_service(monkeypatch):
    monkeypatch.setenv("LG_EMBED_MODEL", "qwen3.7-text-embedding")
    monkeypatch.setenv("DMXAPI_API_KEY", "key")
    monkeypatch.setenv("LG_BASE_URL", "https://models.example/v1")
    model = make_embed_model()
    assert isinstance(model, OpenAIEmbedding)
    assert (model.model_name, model.api_base) == ("qwen3.7-text-embedding", "https://models.example/v1")
```

`tests/test_knowledge_engine.py`：

```python
import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, KeywordEmbedding, ai, calls, is_subagent
from lgagent.engine import Engine, InvalidUserId
from lgagent.knowledge import KnowledgeDisabled

USER = "alice"
LONG = ("Apples are red. " * 1500).encode()


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


async def drain(stream):
    return [item async for item in stream]


async def indexed(engine, user=USER):
    async with asyncio.timeout(10):
        while any(d.status not in ("ready", "failed") for d in await engine.knowledge_list(user)):
            await asyncio.sleep(0.01)


def hello():
    return FakeModel(respond=lambda m: ai("hi"))


def searching(messages):
    if isinstance(messages[-1], ToolMessage):
        return ai(messages[-1].content)
    return calls(("k1", "KnowledgeSearch", {"query": "apple"}))


def delegating(messages):
    if isinstance(messages[-1], ToolMessage):
        return ai(messages[-1].content)
    if is_subagent(messages):
        return calls(("k1", "KnowledgeSearch", {"query": "apple"}))
    return calls(("t1", "Task", {"description": "look it up", "prompt": "search the knowledge base for apples"}))


async def test_the_search_tool_is_offered_only_when_a_knowledge_base_is_configured(db, root):
    with_kb, without = hello(), hello()
    async with Engine.open(db, with_kb, root=root, embed_model=KeywordEmbedding()) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
    async with Engine.open(db, without, root=root) as engine:
        await drain(engine.send("s2", "hi", user_id=USER))
    assert "KnowledgeSearch" in with_kb.bound[-1]
    assert "KnowledgeSearch" not in without.bound[-1]


async def test_the_agent_finds_what_the_user_put_in_the_knowledge_base(db, root):
    async with Engine.open(db, FakeModel(respond=searching), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "what do my notes say about apples?", user_id=USER))
        last = (await engine.messages("s1", user_id=USER))[-1]
    assert last.text.startswith("[1] apples.txt") and "apple pie is sweet" in last.text


async def test_a_subagent_can_search_too(db, root):
    async with Engine.open(db, FakeModel(respond=delegating), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "look it up", user_id=USER))
        last = (await engine.messages("s1", user_id=USER))[-1]
    assert "[1] apples.txt" in last.text


async def test_another_user_does_not_find_it(db, root):
    async with Engine.open(db, FakeModel(respond=searching), root=root, embed_model=KeywordEmbedding()) as engine:
        await engine.knowledge_add(USER, "apples.txt", b"apple pie is sweet")
        await indexed(engine)
        await drain(engine.send("s1", "apples?", user_id="bob"))
        last = (await engine.messages("s1", user_id="bob"))[-1]
    assert last.text == "The knowledge base has no documents."


async def test_without_an_embedding_model_or_a_data_folder_there_is_no_knowledge_base(db, root):
    async with Engine.open(db, hello(), root=root) as engine:
        for call in (engine.knowledge_list(USER), engine.knowledge_add(USER, "a.txt", b"x"), engine.knowledge_retry(USER, "d"), engine.knowledge_delete(USER, "d")):
            with pytest.raises(KnowledgeDisabled):
                await call
    async with Engine.open(db, hello(), embed_model=KeywordEmbedding()) as engine:
        with pytest.raises(KnowledgeDisabled):
            await engine.knowledge_list(USER)


async def test_a_user_id_that_is_not_allowed_is_refused(db, root):
    async with Engine.open(db, hello(), root=root, embed_model=KeywordEmbedding()) as engine:
        with pytest.raises(InvalidUserId):
            await engine.knowledge_list("../bob")


async def test_a_document_a_restart_cut_off_is_failed_and_can_be_indexed_again(db, root):
    stuck = KeywordEmbedding()
    stuck.gate = asyncio.Event()  # never opened: the document stays in embedding
    async with Engine.open(db, hello(), root=root, embed_model=stuck) as engine:
        await engine.knowledge_add(USER, "long.txt", LONG)
    async with Engine.open(db, hello(), root=root, embed_model=KeywordEmbedding()) as engine:
        [doc] = await engine.knowledge_list(USER)
        assert (doc.status, doc.error) == ("failed", "interrupted by a restart")
        await engine.knowledge_retry(USER, doc.id)
        await indexed(engine)
        assert (await engine.knowledge_list(USER))[0].status == "ready"
```

Expected: 都失败：`make_embed_model` 不存在，`Engine.open` 不认识 `embed_model`。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_embed_model.py tests/test_knowledge_engine.py
```

Expected: `ImportError: cannot import name 'make_embed_model'`；`TypeError: Engine.open() got an unexpected keyword argument 'embed_model'`。

- [ ] **Step 3: `models.py` 加 `make_embed_model`**

在 `src/lgagent/models.py` 顶部 import 区加 `from llama_index.embeddings.openai import OpenAIEmbedding`，文件末尾加：

```python
def make_embed_model() -> OpenAIEmbedding | None:
    """The embedding model for the knowledge base when `LG_EMBED_MODEL` names one, called through the same service as the chat model; None means there is no knowledge base."""
    name = os.environ.get("LG_EMBED_MODEL")
    if not name:
        return None
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return OpenAIEmbedding(
        model_name=name,
        api_base=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )
```

Expected: 与 `make_model` 用同一组环境变量。

- [ ] **Step 4: `catalog.py` 提出 `personal_dir`，接入 `knowledge`**

把 `Catalog._personal_dir` 的方法体提成模块函数，放在 `class Catalog` 之前，并在 import 区加 `from .knowledge import Knowledge`：

```python
def personal_dir(root: Path, user_id: str) -> Path | None:
    """The user's own folder under `root/users`, or None when the name only reaches it through a case-insensitive match with another user's."""
    folder = root / "users" / user_id
    # A case-insensitive filesystem would map `ALICE` onto the folder of `alice`, so only the exact name may use it.
    if folder.exists() and (
        folder.resolve().name != user_id or not any(entry.name == user_id for entry in folder.parent.iterdir())
    ):
        return None
    return folder
```

`Catalog` 的构造和 `_personal_dir` 改成：

```python
    def __init__(self, root: Path | None, pool: McpPool, credentials: CredentialStore, knowledge: Knowledge | None = None):
        self._root = root
        self._pool = pool
        self._credentials = credentials
        self._knowledge = knowledge

    def _personal_dir(self, user_id: str) -> Path | None:
        return personal_dir(self._root, user_id)
```

`toolset` 里，在 `tools += workspace_tools(...)` 之后加（仍在 `if mine:` 里）：

```python
            if mine:
                tools += workspace_tools(mine / WORKSPACE_DIR, load_allowlist(everyone / "shell.json"))
                if self._knowledge:
                    tools.append(self._knowledge.tool_for(user_id))
```

Expected: `reserved = {t.name for t in tools} | ...` 在它之后计算，所以 MCP 工具不能再叫 `KnowledgeSearch`。

- [ ] **Step 5: `engine.py` 接入**

import 区：

```python
from functools import partial

from llama_index.core.base.embeddings.base import BaseEmbedding
```

并把 `from .catalog import Catalog, McpStatus` 改为 `from .catalog import Catalog, McpStatus, personal_dir`，再加：

```python
from .documents import Document, DocumentStore
from .knowledge import Knowledge, KnowledgeDisabled
```

`Engine.__init__` 末尾加两个参数并保存：

```python
        root: Path | None,
        knowledge: Knowledge | None,
        max_document_bytes: int,
    ):
        ...
        self._root = root
        self._knowledge = knowledge
        self.max_document_bytes = max_document_bytes
```

`Engine.open` 的签名加 `embed_model: BaseEmbedding | None = None, max_documents: int = 100, max_document_bytes: int = 20 * 1024 * 1024`；在 `await attachments.setup()` 之后、`pool = McpPool(...)` 之前加，并改 `catalog` 与 `engine` 的构造：

```python
            knowledge = None
            if root_path and embed_model is not None:
                documents = DocumentStore(saver.conn, saver.lock)
                await documents.setup()
                await documents.fail_unfinished()
                knowledge = Knowledge(
                    documents, embed_model, partial(personal_dir, root_path), max_documents=max_documents, max_document_bytes=max_document_bytes
                )
            pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
            catalog = Catalog(root_path, pool, credentials, knowledge)
            engine = cls(graph, saver, catalog, sessions, attachments, max_steps, run_timeout, max_attachments, max_attachment_bytes, model, guard_model or model, root_path, knowledge, max_document_bytes)
```

`_shutdown` 里在 `await self._catalog.close()` 之前加：

```python
        if self._knowledge:
            await self._knowledge.close()
```

在 `mcp_remove` 之后加四个方法：

```python
    def _knowledge_of(self, user_id: str) -> Knowledge:
        self._require_valid_id(user_id)
        if self._knowledge is None:
            raise KnowledgeDisabled
        return self._knowledge

    async def knowledge_add(self, user_id: str, name: str, data: bytes) -> Document:
        return await self._knowledge_of(user_id).add(user_id, name, data)

    async def knowledge_list(self, user_id: str) -> list[Document]:
        return await self._knowledge_of(user_id).documents(user_id)

    async def knowledge_retry(self, user_id: str, doc_id: str) -> Document:
        return await self._knowledge_of(user_id).retry(user_id, doc_id)

    async def knowledge_delete(self, user_id: str, doc_id: str) -> None:
        await self._knowledge_of(user_id).delete(user_id, doc_id)
```

先 `grep -rn "Engine(" src tests` 确认没有别处直接调用 `Engine(...)` 构造器（只有 `cls(...)`）。

Expected: 没有 `root` 或没有 `embed_model` 时 `knowledge` 是 `None`，`documents` 表也不建。

- [ ] **Step 6: CLI 也传 embedding 模型**

`src/lgagent/cli.py` 的 import 改为 `from .models import make_embed_model, make_guard_model, make_model`，第 149 行改为：

```python
    async with Engine.open(DB_PATH, make_model(), guard_model=make_guard_model(), embed_model=make_embed_model(), root=ROOT, allow_private_urls=True, oauth_redirect_uri=REDIRECT_URI) as engine:
```

Expected: 终端里的 Agent 也能检索（上传只有 HTTP 接口）。

- [ ] **Step 7: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_embed_model.py tests/test_knowledge_engine.py tests/test_users.py tests/test_engine.py tests/test_cli.py
```

Expected: 全部通过，原有的测试不受影响。

## Task 6: HTTP 接口

**Files:**

- Modify: `src/lgagent/server.py`
- Modify: `tests/http_helpers.py`（加 `indexed`）
- Test: `tests/test_server_knowledge.py`

**Interfaces:**

- Consumes: `Engine.knowledge_*`、`engine.max_document_bytes`（Task 5）；`DocumentExists`；`DocumentNotFound`、`InvalidDocument`、`KnowledgeDisabled`、`NotRetryable`。
- Produces:
  - `PUT /knowledge/documents/{name}`：请求体是原始字节，201 返回 `Document.as_dict()`。
  - `GET /knowledge/documents`：`{"documents": [Document.as_dict(), ...]}`，新的在前。
  - `POST /knowledge/documents/{document_id}/retry`：200 返回该文档。
  - `DELETE /knowledge/documents/{document_id}`：204。
  - 错误：401 缺 `X-User-Id`；400 `InvalidDocument`（文字是我们的）与不合法的 user id；404 别人的或不存在的文档；409 `NotRetryable` 与 `DocumentExists`；413 超过上限；503 未启用。
  - `http_helpers.indexed(http, timeout=5.0) -> list[dict]`：等到没有文档在 `pending / indexing`，返回文档列表。

**Checks:**

- `uv run --no-sync pytest tests/test_server_knowledge.py tests/test_server.py tests/test_server_attachments.py`

- [ ] **Step 1: 写测试辅助**

`tests/http_helpers.py` 顶部 import 区加 `import asyncio`，文件末尾加：

```python
async def indexed(http, timeout: float = 5.0) -> list[dict]:
    """The documents of the knowledge base once none of them is waiting or being indexed."""
    async with asyncio.timeout(timeout):
        while True:
            documents = (await http.get("/knowledge/documents")).json()["documents"]
            if all(d["status"] in ("ready", "failed") for d in documents):
                return documents
            await asyncio.sleep(0.01)
```

Expected: 不影响现有测试。

- [ ] **Step 2: 写失败的测试**

`tests/test_server_knowledge.py`：

```python
from urllib.parse import quote

import pytest

from fakes import FakeModel, KeywordEmbedding, ai
from http_helpers import indexed, serving

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def knowledge(db, root, **args):
    return serving(db, FakeModel(respond=lambda m: ai("hi")), root=root, embed_model=KeywordEmbedding(), **args)


async def put(http, name, data, **kwargs):
    return await http.put(f"/knowledge/documents/{quote(name)}", content=data, **kwargs)


async def test_an_upload_returns_at_once_and_is_ready_after_indexing(db, root):
    async with knowledge(db, root) as (http, _):
        response = await put(http, "apples.md", b"# Apples\n\napple pie")
        assert response.status_code == 201
        created = response.json()
        assert (created["name"], created["size"], created["status"]) == ("apples.md", 19, "pending")
        [doc] = await indexed(http)
        assert doc["id"] == created["id"]
        assert (doc["status"], doc["stage"], doc["error"]) == ("ready", None, None)
        assert doc["progress"]["done"] == doc["progress"]["total"] > 0


async def test_a_name_with_spaces_and_chinese_is_kept(db, root):
    async with knowledge(db, root) as (http, _):
        assert (await put(http, "我的 文档.txt", "苹果 apple".encode())).status_code == 201
        assert [d["name"] for d in await indexed(http)] == ["我的 文档.txt"]


async def test_the_same_name_replaces_the_document(db, root):
    async with knowledge(db, root) as (http, _):
        first = (await put(http, "a.txt", b"apple one")).json()
        await indexed(http)
        second = (await put(http, "a.txt", b"apple two")).json()
        assert second["id"] != first["id"]
        assert [d["id"] for d in await indexed(http)] == [second["id"]]


@pytest.mark.parametrize(
    "name, data, why",
    [("virus.exe", b"x", "not a supported type"), ("a.txt", b"", "is empty"), ("a.pdf", b"not a pdf", "not a valid pdf")],
)
async def test_a_file_that_is_not_allowed_is_a_400_with_the_reason(db, root, name, data, why):
    async with knowledge(db, root) as (http, _):
        response = await put(http, name, data)
        assert response.status_code == 400 and why in response.json()["error"]
        assert (await http.get("/knowledge/documents")).json() == {"documents": []}


async def test_a_body_over_the_limit_is_a_413(db, root):
    async with knowledge(db, root, max_document_bytes=10) as (http, _):
        assert (await put(http, "a.txt", b"x" * 11)).status_code == 413
        assert (await put(http, "a.txt", b"x" * 10)).status_code == 201


async def test_a_failed_document_can_be_indexed_again_and_a_ready_one_cannot(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "blank.txt", b"   ")
        [doc] = await indexed(http)
        assert (doc["status"], doc["error"]) == ("failed", "no text could be extracted from the document")
        assert (await http.post(f"/knowledge/documents/{doc['id']}/retry")).status_code == 200
        await put(http, "apples.txt", b"apple")
        ready = next(d for d in await indexed(http) if d["name"] == "apples.txt")
        response = await http.post(f"/knowledge/documents/{ready['id']}/retry")
        assert response.status_code == 409 and response.json() == {"error": "only a failed document can be retried"}


async def test_a_document_can_be_deleted_once(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "apples.txt", b"apple")
        [doc] = await indexed(http)
        assert (await http.delete(f"/knowledge/documents/{doc['id']}")).status_code == 204
        assert (await http.get("/knowledge/documents")).json() == {"documents": []}
        assert (await http.delete(f"/knowledge/documents/{doc['id']}")).status_code == 404


async def test_the_documents_of_one_user_are_not_found_by_another(db, root):
    async with knowledge(db, root) as (http, _):
        await put(http, "apples.txt", b"apple")
        [doc] = await indexed(http)
        assert (await http.get("/knowledge/documents", headers=BOB)).json() == {"documents": []}
        for method, path in [("DELETE", f"/knowledge/documents/{doc['id']}"), ("POST", f"/knowledge/documents/{doc['id']}/retry")]:
            response = await http.request(method, path, headers=BOB)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})


async def test_every_route_needs_the_user_header(db, root):
    async with knowledge(db, root) as (http, _):
        empty = {"X-User-Id": ""}
        assert (await http.get("/knowledge/documents", headers=empty)).status_code == 401
        assert (await put(http, "a.txt", b"x", headers=empty)).status_code == 401
        assert (await http.delete("/knowledge/documents/d1", headers=empty)).status_code == 401
        assert (await http.post("/knowledge/documents/d1/retry", headers=empty)).status_code == 401


async def test_a_user_id_that_is_not_allowed_is_a_400(db, root):
    async with knowledge(db, root) as (http, _):
        assert (await http.get("/knowledge/documents", headers={"X-User-Id": "a b"})).status_code == 400


async def test_without_a_knowledge_base_every_route_is_a_503(db, root):
    async with serving(db, FakeModel(respond=lambda m: ai("hi")), root=root) as (http, _):
        refused = {"error": "the knowledge base is not configured"}
        for response in [
            await http.get("/knowledge/documents"),
            await put(http, "a.txt", b"x"),
            await http.post("/knowledge/documents/d1/retry"),
            await http.delete("/knowledge/documents/d1"),
        ]:
            assert (response.status_code, response.json()) == (503, refused)
```

Expected: 都失败（404 或 405，路由还不存在）。

- [ ] **Step 3: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_server_knowledge.py
```

Expected: 断言失败，状态码是 404/405 而不是 201/200 等。

- [ ] **Step 4: 加路由**

`src/lgagent/server.py` import 区加：

```python
from .documents import DocumentExists
from .knowledge import DocumentNotFound, InvalidDocument, KnowledgeDisabled, NotRetryable
```

`_REFUSALS` 末尾（`AuthFailed` 之后）加：

```python
    KnowledgeDisabled: (503, "the knowledge base is not configured"),
    InvalidDocument: (400, None),  # its text is ours
    DocumentNotFound: (404, "not found"),
    DocumentExists: (409, "a document of that name is being replaced; try again"),
    NotRetryable: (409, "only a failed document can be retried"),
```

在 `create_app` 里 `oauth_callback` 之前加三个处理函数加一个列表：

```python
    @_guarded
    async def knowledge_list(request: Request, user_id: str) -> Response:
        documents = await engine_for(request).knowledge_list(user_id)
        return JSONResponse({"documents": [d.as_dict() for d in documents]})

    @_guarded
    async def knowledge_put(request: Request, user_id: str) -> Response:
        engine = engine_for(request)
        data = await _read(request, engine.max_document_bytes)
        doc = await engine.knowledge_add(user_id, request.path_params["name"], data)
        return JSONResponse(doc.as_dict(), status_code=201)

    @_guarded
    async def knowledge_retry(request: Request, user_id: str) -> Response:
        doc = await engine_for(request).knowledge_retry(user_id, request.path_params["document_id"])
        return JSONResponse(doc.as_dict())

    @_guarded
    async def knowledge_delete(request: Request, user_id: str) -> Response:
        await engine_for(request).knowledge_delete(user_id, request.path_params["document_id"])
        return Response(status_code=204)
```

`routes` 里 `("/oauth/callback", ...)` 之前加：

```python
        ("/knowledge/documents", knowledge_list, ["GET"], None),
        ("/knowledge/documents/{name}", knowledge_put, ["PUT"], None),
        ("/knowledge/documents/{document_id}/retry", knowledge_retry, ["POST"], None),
        ("/knowledge/documents/{document_id}", knowledge_delete, ["DELETE"], None),
```

`serve` 里的 `engine_factory` 加 `embed_model=make_embed_model()`，并把 import 改为 `from .models import make_embed_model, make_guard_model, make_model`：

```python
        return Engine.open(DB_PATH, make_model(), guard_model=make_guard_model(), embed_model=make_embed_model(), root=ROOT, allow_private_urls=True, oauth_redirect_uri=f"{args.public_url}/oauth/callback")
```

Expected: 未启用时 `engine.knowledge_*` 抛 `KnowledgeDisabled`，`_guarded` 转成 503；超过 `max_document_bytes` 的请求体由 `_read` 抛 `BodyTooLarge`（413），不读完。

- [ ] **Step 5: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_server_knowledge.py tests/test_server.py tests/test_server_attachments.py
```

Expected: 全部通过。

## Task 7: Playground：`KnowledgePanel`

**Files:**

- Modify: `playground/src/core/types.ts`
- Create: `playground/src/core/knowledge.ts`、`playground/src/core/knowledge.test.ts`
- Modify: `playground/src/core/api.ts`、`playground/src/core/api.test.ts`
- Create: `playground/src/components/KnowledgePanel.tsx`、`playground/src/components/KnowledgePanel.test.tsx`
- Modify: `playground/src/App.tsx`、`playground/src/styles.css`、`playground/vite.config.ts`

**Interfaces:**

- Consumes: 上面四个 HTTP 接口，`HttpError`、`errorText`（`api.ts`）。
- Produces:
  - `types.ts`：`KnowledgeStatus`、`KnowledgeDocument`。
  - `core/knowledge.ts`：`isActive(doc)`、`statusText(doc)`、`formatSize(bytes)`。
  - `Api.knowledgeList()`、`Api.knowledgeUpload(file, onProgress)`、`Api.knowledgeRetry(id)`、`Api.knowledgeRemove(id)`。
  - `KnowledgePanel({ api: KnowledgeApi, pollMs?: number })`，`KnowledgeApi` 是上面四个方法的类型。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/knowledge.test.ts src/core/api.test.ts src/components/KnowledgePanel.test.tsx`

- [ ] **Step 1: 写 `core/knowledge` 的失败测试**

`playground/src/core/knowledge.test.ts`：

```ts
import { expect, it } from "vitest";
import { formatSize, isActive, statusText } from "./knowledge.ts";
import type { KnowledgeDocument } from "./types.ts";

const doc = (over: Partial<KnowledgeDocument> = {}): KnowledgeDocument => ({
  id: "d1",
  name: "a.md",
  size: 10,
  status: "ready",
  stage: null,
  progress: { done: 0, total: 0 },
  error: null,
  created_at: 1,
  updated_at: 1,
  ...over,
});

it("calls a document active until it is ready or failed", () => {
  expect(["pending", "indexing", "ready", "failed"].map((status) => isActive(doc({ status: status as KnowledgeDocument["status"] })))).toEqual([true, true, false, false]);
});

it("says what a document is doing, with the count while it embeds", () => {
  expect(statusText(doc({ status: "pending" }))).toBe("等待入库");
  expect(statusText(doc({ status: "indexing", stage: "parsing" }))).toBe("解析中");
  expect(statusText(doc({ status: "indexing", stage: "chunking" }))).toBe("切分中");
  expect(statusText(doc({ status: "indexing", stage: "embedding", progress: { done: 3, total: 21 } }))).toBe("向量化 3/21");
  expect(statusText(doc({ status: "indexing", stage: "embedding", progress: { done: 0, total: 0 } }))).toBe("向量化中");
  expect(statusText(doc({ status: "indexing", stage: "writing" }))).toBe("写入索引");
  expect(statusText(doc())).toBe("可检索");
  expect(statusText(doc({ status: "failed", error: "indexing failed: RuntimeError" }))).toBe("失败：indexing failed: RuntimeError");
});

it("shows sizes in the unit that reads best", () => {
  expect([512, 2048, 5 * 1024 * 1024].map(formatSize)).toEqual(["512 B", "2.0 KB", "5.0 MB"]);
});
```

Expected: 因 `./knowledge.ts` 不存在而失败。

- [ ] **Step 2: 加类型与 `core/knowledge`**

`playground/src/core/types.ts` 末尾加：

```ts
export type KnowledgeStatus = "pending" | "indexing" | "ready" | "failed";
export type KnowledgeStage = "parsing" | "chunking" | "embedding" | "writing";
/** A document of the user's knowledge base, as `GET /knowledge/documents` lists it; `progress` counts the chunks embedded so far. */
export type KnowledgeDocument = {
  id: string;
  name: string;
  size: number;
  status: KnowledgeStatus;
  stage: KnowledgeStage | null;
  progress: { done: number; total: number };
  error: string | null;
  created_at: number;
  updated_at: number;
};
```

`playground/src/core/knowledge.ts`：

```ts
import type { KnowledgeDocument, KnowledgeStage } from "./types.ts";

const STAGE: Record<KnowledgeStage, string> = { parsing: "解析中", chunking: "切分中", embedding: "向量化中", writing: "写入索引" };

/** Still waiting or being indexed, so its state is going to change. */
export const isActive = (doc: KnowledgeDocument): boolean => doc.status === "pending" || doc.status === "indexing";

export function statusText(doc: KnowledgeDocument): string {
  switch (doc.status) {
    case "pending":
      return "等待入库";
    case "ready":
      return "可检索";
    case "failed":
      return `失败：${doc.error ?? "未知原因"}`;
    case "indexing":
      if (doc.stage === "embedding" && doc.progress.total) return `向量化 ${doc.progress.done}/${doc.progress.total}`;
      return STAGE[doc.stage ?? "parsing"];
  }
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
```

Expected: `pnpm vitest run src/core/knowledge.test.ts` 通过。

- [ ] **Step 3: 写 `Api` 方法的失败测试**

先看 `playground/src/core/api.test.ts` 现有的写法并沿用它的 import，在文件末尾加：

```ts
class FakeXhr {
  static last: FakeXhr;
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown;
  status = 0;
  statusText = "";
  responseText = "";
  upload: { onprogress?: (e: { lengthComputable: boolean; loaded: number; total: number }) => void } = {};
  onload: () => void = () => {};
  onerror: () => void = () => {};
  constructor() {
    FakeXhr.last = this;
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send(body: unknown) {
    this.body = body;
  }
}

describe("knowledgeUpload", () => {
  const original = globalThis.XMLHttpRequest;
  beforeEach(() => {
    globalThis.XMLHttpRequest = FakeXhr as unknown as typeof XMLHttpRequest;
  });
  afterEach(() => {
    globalThis.XMLHttpRequest = original;
  });

  it("PUTs the file under its encoded name, as the user, and reports how much has gone", async () => {
    const api = new Api(() => "alice");
    const file = new File(["apple"], "我的 文档.md");
    const seen: number[] = [];
    const done = api.knowledgeUpload(file, (fraction) => seen.push(fraction));
    const xhr = FakeXhr.last;
    expect([xhr.method, xhr.url, xhr.headers["X-User-Id"], xhr.body]).toEqual(["PUT", `/knowledge/documents/${encodeURIComponent("我的 文档.md")}`, "alice", file]);
    xhr.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 4 });
    xhr.upload.onprogress?.({ lengthComputable: false, loaded: 2, total: 0 });
    xhr.status = 201;
    xhr.responseText = JSON.stringify({ id: "d1", name: "我的 文档.md" });
    xhr.onload();
    expect(await done).toMatchObject({ id: "d1" });
    expect(seen).toEqual([0.25]);
  });

  it("rejects with the engine's own message", async () => {
    const api = new Api(() => "alice");
    const done = api.knowledgeUpload(new File(["x"], "a.exe"), () => {});
    const xhr = FakeXhr.last;
    xhr.status = 400;
    xhr.responseText = JSON.stringify({ error: "document a.exe is not a supported type (txt, md, pdf, docx)" });
    xhr.onload();
    await expect(done).rejects.toMatchObject({ status: 400, message: "document a.exe is not a supported type (txt, md, pdf, docx)" });
  });

  it("rejects when the network fails", async () => {
    const done = new Api(() => "alice").knowledgeUpload(new File(["x"], "a.md"), () => {});
    FakeXhr.last.onerror();
    await expect(done).rejects.toThrow("上传失败");
  });
});
```

若该文件的 import 行里没有 `describe`、`beforeEach`、`afterEach`，补上；`Api` 同理。Expected: 因 `knowledgeUpload` 不存在而失败。

- [ ] **Step 4: 加 `Api` 方法**

`playground/src/core/api.ts` 的 import 改为 `import type { History, KnowledgeDocument, McpServer, NewMcpServer, SessionPage } from "./types.ts";`，在类末尾（`mcpRemove` 之后）加：

```ts
  async knowledgeList(): Promise<KnowledgeDocument[]> {
    return (await this.json<{ documents: KnowledgeDocument[] }>("/knowledge/documents")).documents;
  }

  /** XHR rather than fetch, because only it says how much of the body has gone; `onProgress` gets a fraction from 0 to 1. */
  knowledgeUpload(file: File, onProgress: (fraction: number) => void): Promise<KnowledgeDocument> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", `/knowledge/documents/${encodeURIComponent(file.name)}`);
      xhr.setRequestHeader("X-User-Id", this.user());
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(e.loaded / e.total);
      };
      xhr.onerror = () => reject(new Error("上传失败：网络错误"));
      xhr.onload = async () => {
        if (xhr.status >= 200 && xhr.status < 300) return resolve(JSON.parse(xhr.responseText) as KnowledgeDocument);
        reject(new HttpError(xhr.status, await errorText(new Response(xhr.responseText, { status: xhr.status, statusText: xhr.statusText }))));
      };
      xhr.send(file);
    });
  }

  knowledgeRetry(id: string): Promise<KnowledgeDocument> {
    return this.json(`/knowledge/documents/${encodeURIComponent(id)}/retry`, { method: "POST" });
  }

  async knowledgeRemove(id: string): Promise<void> {
    await this.request(`/knowledge/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
  }
```

Expected: `pnpm vitest run src/core/api.test.ts` 通过。

- [ ] **Step 5: 写 `KnowledgePanel` 的失败测试**

`playground/src/components/KnowledgePanel.test.tsx`：

```tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HttpError } from "../core/api.ts";
import type { KnowledgeDocument } from "../core/types.ts";
import { type KnowledgeApi, KnowledgePanel } from "./KnowledgePanel.tsx";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const doc = (over: Partial<KnowledgeDocument> = {}): KnowledgeDocument => ({
  id: "d1",
  name: "notes.md",
  size: 2048,
  status: "ready",
  stage: null,
  progress: { done: 0, total: 0 },
  error: null,
  created_at: 1,
  updated_at: 1,
  ...over,
});

const fake = (over: Partial<KnowledgeApi> = {}): KnowledgeApi => ({
  knowledgeList: vi.fn().mockResolvedValue([]),
  knowledgeUpload: vi.fn().mockResolvedValue(doc()),
  knowledgeRetry: vi.fn().mockResolvedValue(doc({ status: "pending" })),
  knowledgeRemove: vi.fn().mockResolvedValue(undefined),
  ...over,
});

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

it("lists the documents with their size and state", async () => {
  render(<KnowledgePanel api={fake({ knowledgeList: vi.fn().mockResolvedValue([doc()]) })} />);
  expect(await screen.findByText("notes.md")).toBeTruthy();
  expect(screen.getByText("2.0 KB · 可检索")).toBeTruthy();
});

it("says so when there are no documents", async () => {
  render(<KnowledgePanel api={fake()} />);
  expect(await screen.findByText("还没有文档。")).toBeTruthy();
});

it("polls while a document is being indexed and stops once none is", async () => {
  const knowledgeList = vi
    .fn()
    .mockResolvedValueOnce([doc({ status: "indexing", stage: "embedding", progress: { done: 3, total: 21 } })])
    .mockResolvedValue([doc()]);
  render(<KnowledgePanel api={fake({ knowledgeList })} pollMs={50} />);
  expect(await screen.findByText("2.0 KB · 向量化 3/21")).toBeTruthy();
  expect(screen.getByRole("progressbar", { name: "入库 notes.md" }).getAttribute("value")).toBe("3");
  expect(await screen.findByText("2.0 KB · 可检索")).toBeTruthy();
  const calls = knowledgeList.mock.calls.length;
  await wait(200);
  expect(knowledgeList.mock.calls.length).toBe(calls);
});

it("shows the upload's progress and lists the document afterwards", async () => {
  let release = () => {};
  const knowledgeUpload = vi.fn(async (_file: File, onProgress: (fraction: number) => void) => {
    onProgress(0.5);
    await new Promise<void>((resolve) => (release = resolve));
    return doc({ name: "a.md", status: "pending" });
  });
  const knowledgeList = vi.fn().mockResolvedValue([]);
  render(<KnowledgePanel api={fake({ knowledgeUpload, knowledgeList })} />);
  await screen.findByText("还没有文档。");
  fireEvent.change(screen.getByLabelText("上传文档"), { target: { files: [new File(["x"], "a.md")] } });
  const bar = await screen.findByRole("progressbar", { name: "上传 a.md" });
  expect(bar.getAttribute("value")).toBe("0.5");
  release();
  await waitFor(() => expect(screen.queryByRole("progressbar", { name: "上传 a.md" })).toBeNull());
  expect(knowledgeList.mock.calls.length).toBeGreaterThan(1);
});

it("tells the user why an upload was refused", async () => {
  const knowledgeUpload = vi.fn().mockRejectedValue(new HttpError(400, "document a.exe is not a supported type (txt, md, pdf, docx)"));
  render(<KnowledgePanel api={fake({ knowledgeUpload })} />);
  await screen.findByText("还没有文档。");
  fireEvent.change(screen.getByLabelText("上传文档"), { target: { files: [new File(["x"], "a.exe")] } });
  expect((await screen.findByRole("alert")).textContent).toContain("a.exe：document a.exe is not a supported type");
});

it("retries a failed document and deletes one after the user confirms", async () => {
  const api = fake({ knowledgeList: vi.fn().mockResolvedValue([doc({ status: "failed", error: "indexing failed: RuntimeError" })]) });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<KnowledgePanel api={api} />);
  expect(await screen.findByText("2.0 KB · 失败：indexing failed: RuntimeError")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "重试 notes.md" }));
  await waitFor(() => expect(api.knowledgeRetry).toHaveBeenCalledWith("d1"));
  fireEvent.click(screen.getByRole("button", { name: "删除 notes.md" }));
  await waitFor(() => expect(api.knowledgeRemove).toHaveBeenCalledWith("d1"));
});

it("does not delete when the user does not confirm", async () => {
  const api = fake({ knowledgeList: vi.fn().mockResolvedValue([doc()]) });
  vi.spyOn(window, "confirm").mockReturnValue(false);
  render(<KnowledgePanel api={api} />);
  fireEvent.click(await screen.findByRole("button", { name: "删除 notes.md" }));
  expect(api.knowledgeRemove).not.toHaveBeenCalled();
});

it("says the knowledge base is off when the engine answers 503", async () => {
  render(<KnowledgePanel api={fake({ knowledgeList: vi.fn().mockRejectedValue(new HttpError(503, "the knowledge base is not configured")) })} />);
  expect(await screen.findByText(/知识库未启用/)).toBeTruthy();
  expect(screen.queryByLabelText("上传文档")).toBeNull();
});
```

Expected: 因 `KnowledgePanel.tsx` 不存在而失败。

- [ ] **Step 6: 写 `KnowledgePanel`**

`playground/src/components/KnowledgePanel.tsx`：

```tsx
import { useCallback, useEffect, useState } from "react";
import { HttpError } from "../core/api.ts";
import { formatSize, isActive, statusText } from "../core/knowledge.ts";
import type { KnowledgeDocument } from "../core/types.ts";

export type KnowledgeApi = {
  knowledgeList(): Promise<KnowledgeDocument[]>;
  knowledgeUpload(file: File, onProgress: (fraction: number) => void): Promise<KnowledgeDocument>;
  knowledgeRetry(id: string): Promise<KnowledgeDocument>;
  knowledgeRemove(id: string): Promise<void>;
};

const POLL_MS = 2000;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

export function KnowledgePanel({ api, pollMs = POLL_MS }: { api: KnowledgeApi; pollMs?: number }) {
  const [docs, setDocs] = useState<KnowledgeDocument[] | null>(null);
  const [disabled, setDisabled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [uploads, setUploads] = useState<Record<string, number>>({});
  const active = docs?.some(isActive) ?? false;

  const refresh = useCallback(async () => {
    try {
      setDocs(await api.knowledgeList());
    } catch (err) {
      if (err instanceof HttpError && err.status === 503) setDisabled(true);
      else setError(message(err));
    }
  }, [api]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void refresh(), pollMs);
    return () => clearInterval(timer);
  }, [active, pollMs, refresh]);

  const upload = async (files: File[]) => {
    for (const file of files) {
      setUploads((now) => ({ ...now, [file.name]: 0 }));
      try {
        await api.knowledgeUpload(file, (fraction) => setUploads((now) => ({ ...now, [file.name]: fraction })));
      } catch (err) {
        setError(`${file.name}：${message(err)}`);
      } finally {
        setUploads((now) => Object.fromEntries(Object.entries(now).filter(([name]) => name !== file.name)));
      }
      await refresh();
    }
  };

  const act = async (run: () => Promise<unknown>) => {
    try {
      await run();
    } catch (err) {
      setError(message(err));
    }
    await refresh();
  };

  if (disabled) return <p className="muted">知识库未启用（服务端没有配置 LG_EMBED_MODEL）。</p>;

  return (
    <>
      <label className="upload">
        <span className="muted">上传 txt、md、pdf、docx</span>
        <input
          type="file"
          multiple
          accept=".txt,.md,.pdf,.docx"
          aria-label="上传文档"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            void upload(files);
          }}
        />
      </label>
      {Object.entries(uploads).map(([name, fraction]) => (
        <div key={name} className="row">
          <small className="grow">{name}</small>
          <progress aria-label={`上传 ${name}`} value={fraction} max={1} />
        </div>
      ))}
      {error && (
        <p role="alert" className="banner">
          {error} <button type="button" onClick={() => setError(null)}>关闭</button>
        </p>
      )}
      {docs && docs.length === 0 && Object.keys(uploads).length === 0 && <p className="muted">还没有文档。</p>}
      <ul className="mcp knowledge">
        {docs?.map((d) => (
          <li key={d.id} className={d.status}>
            <div className="row">
              <i className="dot" aria-hidden />
              <strong className="grow">{d.name}</strong>
              {d.status === "failed" && (
                <button type="button" aria-label={`重试 ${d.name}`} onClick={() => void act(() => api.knowledgeRetry(d.id))}>
                  重试
                </button>
              )}
              <button
                type="button"
                aria-label={`删除 ${d.name}`}
                onClick={() => window.confirm(`删除文档「${d.name}」？它的内容也会从检索里去掉。`) && void act(() => api.knowledgeRemove(d.id))}
              >
                删除
              </button>
            </div>
            <small className="muted">
              {formatSize(d.size)} · {statusText(d)}
            </small>
            {d.status === "indexing" && d.stage === "embedding" && d.progress.total > 0 && (
              <progress aria-label={`入库 ${d.name}`} value={d.progress.done} max={d.progress.total} />
            )}
          </li>
        ))}
      </ul>
    </>
  );
}
```

Expected: `pnpm vitest run src/components/KnowledgePanel.test.tsx` 通过；`progressbar` 的 `value` 属性在 jsdom 里读出来是字符串 `"3"`、`"0.5"`。

- [ ] **Step 7: 接进 `App`、样式、代理**

`playground/src/App.tsx`：import 区加 `import { KnowledgePanel } from "./components/KnowledgePanel.tsx";`，在 `<McpPanel ... />` 之后、`</aside>` 之前加：

```tsx
        <h2>知识库</h2>
        <KnowledgePanel key={state.user} api={api} />
```

`playground/vite.config.ts` 的 `proxy` 里加 `"/knowledge": engine,`。

`playground/src/styles.css` 里 `.mcp .failed .dot { ... }` 之后加：

```css
.mcp .ready .dot {
  background: #16a34a;
}

.mcp .indexing .dot,
.mcp .pending .dot {
  background: #d97706;
}

.upload {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 8px;
  font-size: 13px;
}

.knowledge progress {
  width: 100%;
}
```

Expected: 侧栏出现"知识库"一节；换用户（`key={state.user}`）后面板重新取列表。

- [ ] **Step 8: 类型检查与单测**

```bash
cd playground
pnpm typecheck
pnpm test
```

Expected: 类型检查无错误；vitest 全部通过（基线 145 个，加上本 Task 新增的）。

## Task 8: 演示后端、文档、浏览器验证、全量测试

**Files:**

- Modify: `tests/playground_demo.py`
- Modify: `tests/test_playground_demo.py`
- Modify: `tests/fakes.py`（已在 Task 4 加 `KeywordEmbedding`，此处不再改）
- Modify: `README.md`

**Interfaces:**

- Consumes: `KeywordEmbedding`（Task 4）、`indexed`（Task 6）、`Engine.open(embed_model=)`。
- Produces: 演示后端里 `knowledge ...` 消息触发 `KnowledgeSearch`；README 的"知识库"一节。

**Checks:**

- `uv run --no-sync pytest tests/test_playground_demo.py`
- `uv run --no-sync pytest -q`
- `cd playground; pnpm typecheck; pnpm test; pnpm build`

- [ ] **Step 1: 写失败的演示测试**

`tests/test_playground_demo.py`：import 区把 `from http_helpers import frames, serving, types, user_message` 改为 `from http_helpers import frames, indexed, serving, types, user_message`，并加 `from fakes import KeywordEmbedding`；文件末尾加：

```python
async def test_the_knowledge_message_searches_the_documents_the_user_uploaded(db, root):
    async with serving(db, make_model(), root=root, embed_model=KeywordEmbedding()) as (http, _):
        await http.put("/knowledge/documents/apples.md", content=b"apple pie is sweet")
        await indexed(http)
        events = await say(http, "knowledge: tell me about apple")
        assert calls_of(events) == [("KnowledgeSearch", "builtin", None)]
        output = next(e["output"] for e in events if e["type"] == "tool-output-available")
        assert output.startswith("[1] apples.md") and "apple pie is sweet" in output
```

Expected: 失败：演示模型不会调 `KnowledgeSearch`，`calls_of` 是 `[]`。

- [ ] **Step 2: 运行，确认红**

```bash
uv run --no-sync pytest tests/test_playground_demo.py
```

Expected: 新用例红，其余绿。

- [ ] **Step 3: 演示后端支持 `knowledge`**

`tests/playground_demo.py`：

- 文件头的说明里，在 `whoami` 行之后加一行：

```
    knowledge searches the knowledge base for the message (upload a document in the page first; the demo embeds by counting the words apple, banana and cat)
```

- `from fakes import FakeModel, ai, calls, is_subagent` 改为 `from fakes import FakeModel, KeywordEmbedding, ai, calls, is_subagent`。
- 在 `respond` 里，`if "tools" in text:` 之前加：

```python
        if "knowledge" in text:
            return calls((f"k{n}", "KnowledgeSearch", {"query": text}))
```

- `serve` 里的 `engine_factory` 加 `embed_model=KeywordEmbedding(delay=3)`（每批 embedding 等 3 秒，页面上看得到入库的过程）：

```python
            return Engine.open(str(Path(tmp) / "demo.db"), make_model(), guard_model=make_guard(), embed_model=KeywordEmbedding(delay=3), root=root, allow_private_urls=True, oauth_redirect_uri=redirect)
```

Expected: 搜索的查询用 `text`（整条消息，小写），`KeywordEmbedding` 只数 apple、banana、cat。

- [ ] **Step 4: 运行，确认绿**

```bash
uv run --no-sync pytest tests/test_playground_demo.py
```

Expected: 全部通过。

- [ ] **Step 5: 写 README**

在 `README.md` 里做五处修改（中文，沿用该文件的写法）：

1. 环境变量表里，`LG_GUARD_MODEL` 那一行之后加：

```
| `LG_EMBED_MODEL` | 无 | 知识库的 embedding 模型名（如 `qwen3.7-text-embedding`），经 `LG_BASE_URL` 与 `DMXAPI_API_KEY` 调用；不设则没有知识库，见[知识库](#知识库)。 |
```

2. 配置文件表里，`users/<user_id>/workspace/` 那一行之后加：

```
| `users/<user_id>/knowledge/` | 用户知识库的原文件（`files/`）和向量索引（`index/`），不是配置文件；文档的状态在 `sessions.db` 的 `documents` 表。 |
```

3. 在 `## HTTP 服务` 之前加一节：

```
## 知识库

每个用户有一个只属于自己的知识库（术语见 `CONTEXT.md`），用户往里放文档，Agent 用只读工具 `KnowledgeSearch(query)` 检索。为什么在进程内用 LlamaIndex 自建，见 `docs/adr/0006-in-process-llamaindex-knowledge-base.md`。

- **启用**：有 `LG_ROOT` 并设了 `LG_EMBED_MODEL` 才启用；否则 `KnowledgeSearch` 不注册，下面的 `/knowledge` 接口返回 503。通过 Python 嵌入时用 `Engine.open(embed_model=, max_documents=100, max_document_bytes=20MB)`。
- **文档**：txt、md、pdf（要有文字层）、docx，按内容校验；单个最多 20MB，每个用户最多 100 份。名字去掉目录；同名上传替换旧文档（先取消旧的入库、删旧文件和片段，再入库新的）。扫描件和图片没有 OCR，入库时失败（`no text could be extracted from the document`）。
- **入库**：上传立即返回，后台依次解析、切分（LlamaIndex `SentenceSplitter`，512 个 token、重叠 64）、embedding（每 10 个片段一批）、写索引。状态 `pending → indexing → ready / failed`；`indexing` 时 `stage` 是 `parsing`、`chunking`、`embedding`、`writing`，`progress` 是 embedding 已完成的片段数和总数；失败时 `error` 是原因，只有我们写的文字或 `indexing failed: <异常类型>`。只有 `ready` 的文档能被检索。进程重启时没完成的文档变成 `failed`（`interrupted by a restart`），用 retry 重新入库。
- **存放**：原文件在 `users/<user_id>/knowledge/files/<文档 id>.<扩展名>`，向量索引（`SimpleVectorStore`）在 `users/<user_id>/knowledge/index/`，状态在 `sessions.db` 的 `documents` 表。每次检索都把索引读进内存，适合几百份文档以内。
- **检索**：`KnowledgeSearch` 取最相似的 5 个片段，每个是 `[n] 文件名 (similarity 0.83)` 加最多 500 字的摘录；纯向量，不重排，不设相似度阈值。没有任何文档时返回 `The knowledge base has no documents.`，没有命中时返回 `No relevant passages found in the knowledge base.`；检索出错是工具错误 `search failed: <异常类型>`，不会当作没有命中。主 Agent 和 Subagent 都有这个工具，种类是 `builtin`。
- **限制**：删除文档不清除旧对话里已有的检索结果和引用；话题限制只检查用户消息，不检查检索内容；没有 OCR、重排、混合检索和结构化的来源链接；文档片段会发给 embedding 服务，命中片段会随工具消息发给回答模型；终端 CLI 能检索，但上传只有 HTTP 接口。
```

4. HTTP 表里，`GET /oauth/callback` 那一行之后加：

```
| `PUT /knowledge/documents/{name}` | 上传文档，请求体是原始字节，201 返回文档 `{id, name, size, status, stage, progress: {done, total}, error, created_at, updated_at}`（`status` 为 `pending`）；同名替换旧文档。400 类型不支持、为空、内容与类型不符；413 超过上限；409 同名文档正被另一个请求替换；503 未启用 |
| `GET /knowledge/documents` | `{"documents": [...]}`，新的在前；入库进度靠轮询它 |
| `POST /knowledge/documents/{id}/retry` | 重新入库一份 `failed` 的文档，返回该文档；不是 `failed` 时 409 |
| `DELETE /knowledge/documents/{id}` | 删除文档（原文件、索引片段、记录），正在入库的先取消，204；别人的或不存在的是 404 |
```

5. Playground 一节里，`- **拦截**：` 那一条之前加：

```
- **知识库**：侧栏"知识库"一节：选文件上传（txt、md、pdf、docx，可多选）、列出文档的大小和状态、入库时显示 embedding 进度、失败的可以重试、可以删除。有文档在等待或入库时每 2 秒刷新一次，全部结束后停止。上传的字节进度用 XHR 显示。换用户后是那个用户自己的知识库。服务端没有配置 `LG_EMBED_MODEL` 时这一节提示"知识库未启用"。
```

演示那一段（"不需要模型 key 的演示"）末尾的关键字列表里加：`knowledge`（在页面里先上传文档，再发 `knowledge: ……`，演示模型会用整条消息检索；演示的 embedding 只数 apple、banana、cat 三个词，且每批等 3 秒，方便看入库过程）。

Expected: 所有路径、变量名、状态值与代码一致。

- [ ] **Step 6: 浏览器验证（上传到可检索的完整流程）**

这条流程跨前后端（真实的 XHR 上传、轮询、入库进度、Agent 检索），单元测试证明不了，所以用浏览器跑一遍。

准备（用 shell 的 background 模式各起一个）：

```bash
uv run --no-sync python tests/playground_demo.py --port 8000
cd playground && LGAGENT_URL=http://127.0.0.1:8000 pnpm dev --port 5174
```

再写一个样本文件 `C:\Users\daneding\AppData\Local\Temp\opencode\apples.md`，内容 `# Apples\n\nApple pie needs apple, sugar and butter. A cat is not an apple.`。

然后用 Playwright MCP 依次执行：

1. `browser_navigate` 到 `http://localhost:5174`。Expected: 侧栏有"知识库"一节和"还没有文档。"。
2. `browser_file_upload`，把上面的样本文件传给"上传文档"输入框。Expected: 列表里出现 `apples.md`；随后状态在"等待入库 / 解析中 / 切分中 / 向量化 0/1"之间变化（演示每批 embedding 等 3 秒，至少能看到一次非"可检索"的状态）。
3. 等到该行显示"可检索"（`browser_wait_for` 文本"可检索"，超时 15 秒）。Expected: 状态是"可检索"，进度条消失，之后网络里不再有对 `/knowledge/documents` 的轮询请求（`browser_network_requests` 里最后几个请求相隔超过 2 秒或不再出现）。
4. 在聊天框发 `knowledge: tell me about apple`。Expected: 对话里出现一次工具调用 `KnowledgeSearch`（内置徽标），结果以 `[1] apples.md (similarity ` 开头并含 `Apple pie needs apple`。
5. 点 `apples.md` 的"删除"并确认。Expected: 列表回到"还没有文档。"；再发一次 `knowledge: tell me about apple`，结果是 `The knowledge base has no documents.` 或 `No relevant passages found in the knowledge base.`。
6. 上传一个 `.exe` 文件（任意内容）。Expected: 出现红色提示，文字含 `is not a supported type`，列表不变。
7. `browser_console_messages`。Expected: 没有 error 级别的消息。

用完后停掉两个后台进程。

- [ ] **Step 7: 全量检查**

```bash
uv run --no-sync pytest -q
cd playground
pnpm typecheck
pnpm test
pnpm build
```

Expected: pytest 全部通过（基线 690 passed、2 skipped，加上本计划新增的用例，没有新增失败）；类型检查无错误；vitest 全部通过（基线 145 个，加新增的）；构建成功。
