# 07: Session 管理与附件

**Goal:** 给 Engine 和 HTTP 层加上四项能力：中断 Run、创建 Session、Session 列表与删除、消息附件（图片和文本文件）。

**Architecture:**

```
POST /sessions ─┐
GET  /sessions ─┼─> Engine.create_session / list_sessions / delete_session ──> SessionStore (sessions 表)
DELETE ─────────┘                                                           └> 检查点（删除时按 id 前缀清理 Subagent 线程）
POST .../interrupt ─> Engine.interrupt ─> 取消 Run 任务 ─> 订阅者收到 RunInterrupted ─> wire: run.interrupted
POST .../messages {text, attachments} ─> Engine.send(attachments=) ─> check() ─> AttachmentStore (attachments 表)
                                                       对话里只存引用 ──> agent 节点调模型时 with_attachments() 读出文件
GET  .../attachments/{id}[/preview] ─> Engine.attachment() ─> 校验归属 ─> 字节
```

- **登记表** `sessions`（`id`、`user_id`、`title`、`created_at`、`updated_at`）与检查点在同一个 SQLite，共用连接和锁，与 `CredentialStore` 同一种做法。对话仍在检查点里，登记表只记归属、标题和最近使用的时间。
- **归属**以登记表为准；登记表里没有的 Session，仍然按检查点里的 `user_id` 判断。`send` 先 `claim`（`INSERT OR IGNORE` 再读回归属，是原子的），所以两个用户同时向同一个新 id 发消息，只有一个成功。
- **中断**取消 Run 所在的任务，并等它结束。订阅者看到 `RunInterrupted`，HTTP 层把它变成最后一帧 `run.interrupted`。引擎自己关闭时的取消不带标记，行为不变。
- **删除**占住 Session 的 Run 槽位（放一个空的 `_Run`），这样删除过程中 `send` 得到 `SessionBusy`；先删检查点和 Subagent 线程、附件，最后才删登记行，中途断了可以重来。
- **附件字节**存在 `attachments` 表，对话里的 `HumanMessage` 只带引用（`additional_kwargs["attachments"]`）。每次调模型时才把文件读出来：文本内联，图片做成 data URL。这样每个检查点都不会带一份 base64。

**Tech Stack:** Python 3.12、SQLite（aiosqlite，经 `AsyncSqliteSaver` 的连接）、Starlette；测试用 pytest + `FakeModel` + `httpx.ASGITransport`。没有新依赖。

**Spec:** 本轮讨论的结论，存档在 `.scratch/langgraph-engine/plans/07-decisions.md`（本计划提交时删除，内容已并入这里）；对照物是 `~/projects/agent/src/attachments.ts`、`app.ts`。

**Ticket:** `.scratch/langgraph-engine/TODO.md` 里的 "HTTP：中断 Run、`POST /sessions`、Session 列表与删除、附件" 和 "Session list and metadata"（没有单独的 ticket）。

**Global Constraints:**

- 范围：中断 Run、创建 Session、Session 列表（游标分页）与删除、附件（图片 + UTF-8 文本）。不做：Session 搜索与归档、附件配额、认证、OpenCode 事件映射。
- 新增的 Engine 方法都要带 `user_id` 关键字参数，并经过 `_check_user`：`WrongUser` 对外是 404，与不存在一样。
- `session_id` 与 `user_id` 的字符规则不变（`A-Za-z0-9_-`，最长 64）。
- 对话（检查点）里**不能**出现附件的字节；调模型时才读出来。
- 附件按内容校验：图片看文件头，文本必须是 UTF-8，名字去掉目录。校验失败**什么都不存**，也不能因此登记出一个新 Session。
- 错误响应里不出现库的异常文本；`InvalidAttachment` 的文字是我们自己的，可以直接给。
- 下载附件用校验过的类型并带 `X-Content-Type-Options: nosniff`。
- 测试只用 `FakeModel` 和本地假服务；真实模型只在最后的手工回归里用。
- 仓库约定：工作区文件是 CRLF（新文件无所谓，git 会转换）、不要 BOM、注释用英文、有已知限制的捷径写 `shortcut:` 注释、README 与 CONTEXT.md 用中文。

**Checks:** 项目没有配置类型检查，所以每个任务的 Checks 只有测试命令：

- `uv run pytest -q <本任务触及的测试文件>`
- 最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 计划怎么拆 | 06（HTTP 壳，已提交为 `e38c012`）+ 本计划 07 |
| Session 登记 | `sessions` 表 + 游标分页 + 启动时回填旧会话；标题取第一条用户消息的前 80 个字符；不做搜索和归档 |
| 附件 | 图片 + 文本，存 SQLite，消息里只留引用；默认每条 5 个、每个 5MB，可通过 `Engine.open` 调整；下载和预览两个接口 |
| 中断与删除 | 中断：状态与进程被杀时相同，订阅者收到 `run.interrupted`；删除：Run 进行中拒绝（409），不存在或别人的当作 404 |

我自己定的、请你在审批时一并看的细节：

1. **登记只发生在 `send`。** `reply`、`cancel`、`resume` 不登记，任何用户都不能靠它们给随便一个 id 登记一行。`create_session` 也登记（空标题，第一条消息来时补上标题）。
2. **被拒绝的第一条消息不会开出 Session。** 附件校验在登记之前（`_run` 新增的 `check` 回调），所以 `POST /sessions/x/messages` 带着非法文件只得到 400，列表里不会多出 `x`。
3. **从来没有归属的旧 Session**（四号计划之前创建、至今没有人 `send` 过）不会被回填，列表里没有，删除得到 404，直到有人向它发消息。
4. **删除后 id 对任何人都是空闲的**，别的用户可以用同一个 id 开新 Session。
5. **`POST .../interrupt` 无论有没有 Run 都返回 204**（没有 Run 就什么也不做），不暴露"有没有"。
6. **请求体上限**：所有 JSON 请求体统一限制为 `最多附件数 × 单个上限 × 4/3 + 64KB`（默认约 33MB），超过得到 413，并且是边读边数，不先读完。这顺便取代了 06 里"不限请求体大小"的 `shortcut:` 注释。
7. **文本附件整个内联进提示**：5MB 的文本会撑爆模型上下文，那个 Run 会以 `run.error` 结束。没有做截断（见"已知限制"）。
8. **Subagent 看不到附件**：它们只收到 Task 的 prompt 文字。
9. **`GET /sessions` 的 `limit`** 默认 20、最大 200；不是正整数得到 400。时间是 ISO 8601（UTC）。`running` 是本进程里有没有 Run。
10. CLI 不变（`send` 的 `attachments` 默认为空）。

---

## Task 1: Session 登记（`SessionStore`、创建、列表、归属、回填）

**Files:**

- Create: `src/lgagent/sessions.py`
- Modify: `src/lgagent/engine.py`
- Create: `tests/test_sessions.py`
- Modify: `tests/test_engine.py`（一条用例改成确定性的写法）

**Interfaces:**

- Produces（`lgagent.sessions`）：
  - `SessionStore(conn, lock)`：`setup()`、`claim(session_id, user_id, title="") -> str`（登记并返回归属；归属本人时更新活动时间、补上空标题）、`add_known(...)`、`owner(session_id)`、`ids()`、`touch(session_id)`、`delete(session_id)`、`page(user_id, limit, cursor) -> SessionPage`。
  - `SessionInfo(id, title, created_at, updated_at, running=False)`、`SessionPage(sessions, next_cursor)`、`InvalidCursor`、`make_title(text)`（空白折叠、最多 80 个字符）、`_now()`（测试里替换）。
  - 游标是 `base64url("{updated_at}|{id}")`，按 `(updated_at, id)` 倒序翻页，没有重复也没有遗漏。
- Produces（`Engine`）：
  - `create_session(*, user_id) -> str`（uuid4 的十六进制）、`list_sessions(*, user_id, limit=20, cursor=None) -> SessionPage`（`running` 来自 `_runs`）。
  - `_check_user` 现在也看登记表里的归属；`_run(..., title=None)` 在 `title` 不为 `None`（只有 `send`）时 `claim`，归属不是自己则 `WrongUser`；`_drive` 结束时 `touch`。
  - `Engine.open` 建表后 `_backfill()`：把检查点里有 `user_id`、但登记表里没有的 Session 补进去（跳过名字里有 `:` 的 Subagent 线程；标题取第一条用户消息；创建与活动时间都用最后一个检查点的时间，带 `shortcut:` 注释）。检查点表是懒创建的，回填前要先 `saver.setup()`。
  - `Engine.__init__` 增加 `sessions` 参数。

**Checks:**

- `uv run pytest -q tests/test_sessions.py tests/test_engine.py`
- 这是对 `send`、归属检查都有影响的改动，跑一次全量。

- [ ] **Step 1: 写失败的测试**

`tests/test_sessions.py`（新文件）：

````python
import asyncio
import itertools

import pytest

from fakes import FakeModel, ai
from lgagent import sessions as sessions_module
from lgagent.engine import Engine, SessionBusy, WrongUser
from lgagent.sessions import InvalidCursor

USER = "alice"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves one second per reading, so the order of activity is never a tie."""
    ticks = itertools.count(1000)
    monkeypatch.setattr(sessions_module, "_now", lambda: float(next(ticks)))


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def drain(stream):
    return [item async for item in stream]


async def say(engine, session, text="hi", user=USER):
    await drain(engine.send(session, text, user_id=user))


async def listed(engine, user=USER, **kwargs):
    return [s.id for s in (await engine.list_sessions(user_id=user, **kwargs)).sessions]


async def test_a_created_session_is_empty_and_belongs_to_its_user(db):
    async with Engine.open(db, hello()) as engine:
        first, second = await engine.create_session(user_id=USER), await engine.create_session(user_id=USER)
        assert first != second
        assert await engine.messages(first, user_id=USER) == []
        with pytest.raises(WrongUser):
            await engine.messages(first, user_id="bob")


async def test_another_user_cannot_take_a_created_session_by_sending_first(db):
    async with Engine.open(db, hello()) as engine:
        session = await engine.create_session(user_id=USER)
        with pytest.raises(WrongUser):
            await drain(engine.send(session, "mine now", user_id="bob"))
        await say(engine, session)
        assert (await engine.messages(session, user_id=USER))[-1].text == "hello"


async def test_two_users_sending_to_a_new_session_at_once_leave_one_winner(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.2)) as engine:
        results = await asyncio.gather(
            drain(engine.send("s1", "a", user_id="alice")), drain(engine.send("s1", "b", user_id="bob")), return_exceptions=True
        )
        assert sorted(type(r).__name__ for r in results) == ["WrongUser", "list"]


async def test_sending_registers_the_session_and_titles_it_from_the_first_message(db, clock):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1", "  plan   a trip\nto Paris  ")
        await say(engine, "s1", "and then something else")
        [info] = (await engine.list_sessions(user_id=USER)).sessions
        assert (info.id, info.title) == ("s1", "plan a trip to Paris")


async def test_a_title_is_cut_at_eighty_characters(db):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1", "x" * 200)
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "x" * 80


async def test_a_created_session_gets_its_title_from_the_first_message(db):
    async with Engine.open(db, hello()) as engine:
        session = await engine.create_session(user_id=USER)
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == ""
        await say(engine, session, "hello there")
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "hello there"


async def test_the_list_is_newest_activity_first_and_only_the_users_own(db, clock):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "s1")
        await say(engine, "s2")
        await say(engine, "other", user="bob")
        assert await listed(engine) == ["s2", "s1"]
        await say(engine, "s1", "again")
        assert await listed(engine) == ["s1", "s2"]
        assert await listed(engine, user="bob") == ["other"]
        assert await listed(engine, user="nobody") == []


async def test_a_run_that_ends_moves_its_session_to_the_top(db, clock):
    model = FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)
    async with Engine.open(db, model) as engine:
        first = asyncio.create_task(say(engine, "s1"))
        await asyncio.sleep(0.1)
        model.agent_delay = 0  # the second Run finishes while the first is still going
        await say(engine, "s2")
        assert await listed(engine) == ["s2", "s1"]
        await first
        assert await listed(engine) == ["s1", "s2"]


async def test_pages_follow_a_cursor_without_repeats_or_gaps(db, clock):
    async with Engine.open(db, hello()) as engine:
        for n in range(5):
            await say(engine, f"s{n}")
        seen, cursor = [], None
        while True:
            page = await engine.list_sessions(user_id=USER, limit=2, cursor=cursor)
            assert len(page.sessions) <= 2
            seen += [s.id for s in page.sessions]
            cursor = page.next_cursor
            if cursor is None:
                break
        assert seen == ["s4", "s3", "s2", "s1", "s0"]


@pytest.mark.parametrize("cursor", ["!!!", "bm90LWEtY3Vyc29y", "", "YWJjfHg="])
async def test_a_bad_cursor_is_refused(db, cursor):
    async with Engine.open(db, hello()) as engine:
        with pytest.raises(InvalidCursor):
            await engine.list_sessions(user_id=USER, cursor=cursor)


async def test_the_list_marks_the_session_that_is_running(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.3)) as engine:
        running = asyncio.create_task(say(engine, "s1"))
        await asyncio.sleep(0.1)
        assert [s.running for s in (await engine.list_sessions(user_id=USER)).sessions] == [True]
        await running
        assert [s.running for s in (await engine.list_sessions(user_id=USER)).sessions] == [False]


async def test_sessions_from_before_the_registry_are_found_again(db):
    async with Engine.open(db, hello()) as engine:
        await say(engine, "old", "an old question")
        await engine._sessions.delete("old")  # what a database from before the registry looks like
        assert await listed(engine) == []
    async with Engine.open(db, hello()) as engine:
        [info] = (await engine.list_sessions(user_id=USER)).sessions
        assert (info.id, info.title) == ("old", "an old question")
        assert await listed(engine, user="bob") == []
        with pytest.raises(WrongUser):
            await engine.messages("old", user_id="bob")


async def test_backfill_skips_subagent_threads(db):
    from fakes import calls, is_subagent
    from langchain_core.messages import ToolMessage

    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await say(engine, "s1")
        await engine._sessions.delete("s1")
    async with Engine.open(db, hello()) as engine:
        assert await listed(engine) == ["s1"]
````

Expected: 覆盖：创建的 Session 空且归属本人、别的用户抢先 `send` 得到 `WrongUser`、两个用户同时向新 id 发消息只有一个成功、标题（折叠空白、80 字符、创建后第一条消息补标题）、列表只含自己的且最近使用的在前、Run 结束后把 Session 顶到最前面、游标翻页没有重复和遗漏、非法游标、`running` 标记、旧 Session 回填且归属不变、回填跳过 Subagent 线程。用一个每次读数加一秒的假时钟，避免 Windows 上 `time.time()` 的 15 毫秒分辨率造成并列。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_sessions.py
```

Expected: 收集阶段失败，`lgagent.sessions` 不存在。

- [ ] **Step 3: 最小实现**

`src/lgagent/sessions.py`（新文件）：

````python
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
````

`src/lgagent/engine.py`：

````diff
@@ -1,8 +1,12 @@
 import asyncio
 import logging
 import re
+import time
+import uuid
+from datetime import datetime
 from collections.abc import AsyncIterator, Awaitable, Callable
 from contextlib import asynccontextmanager
+from dataclasses import replace
 from pathlib import Path

 from langchain_core.language_models import BaseChatModel
@@ -15,6 +19,7 @@ from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
 from .mcp_credentials import CredentialStore
 from .mcp_pool import DEFAULT_REDIRECT_URI, McpPool
+from .sessions import SessionPage, SessionStore, make_title
 from .subagent import subagent_thread
 from .tools import TOOL_TIMEOUT

@@ -95,10 +100,11 @@ class _Run:


 class Engine:
-    def __init__(self, graph, saver, catalog: Catalog, max_steps: int, run_timeout: float):
+    def __init__(self, graph, saver, catalog: Catalog, sessions: SessionStore, max_steps: int, run_timeout: float):
         self._graph = graph
         self._saver = saver
         self._catalog = catalog
+        self._sessions = sessions
         self._max_steps = max_steps
         self._run_timeout = run_timeout
         # shortcut: in-process registry, valid for a single process; use a shared lock if the engine is ever scaled out.
@@ -123,13 +129,35 @@ class Engine:
             graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout, tool_timeout=tool_timeout)
             credentials = CredentialStore(saver.conn, saver.lock)
             await credentials.setup()
+            sessions = SessionStore(saver.conn, saver.lock)
+            await sessions.setup()
             pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
-            engine = cls(graph, saver, Catalog(Path(root) if root else None, pool, credentials), max_steps, run_timeout)
+            engine = cls(graph, saver, Catalog(Path(root) if root else None, pool, credentials), sessions, max_steps, run_timeout)
             try:
+                await engine._backfill()
                 yield engine
             finally:
                 await engine._shutdown()

+    async def _backfill(self) -> None:
+        """Register the Sessions that existed before the registry did, so they show up in the list; one that never had an owner stays out until somebody sends to it."""
+        await self._saver.setup()  # the checkpoint tables are made on first use
+        async with self._saver.lock:
+            cursor = await self._saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints WHERE checkpoint_ns = ''")
+            threads = [row[0] for row in await cursor.fetchall()]
+        known = await self._sessions.ids()
+        for thread in threads:
+            if thread in known or not _ID.fullmatch(thread):  # a Subagent's thread has a ":" in it
+                continue
+            state = await self._graph.aget_state(self._config(thread))
+            owner = state.values.get("user_id")
+            if not owner or not _ID.fullmatch(owner):
+                continue
+            first = next((m for m in state.values.get("messages", []) if isinstance(m, HumanMessage)), None)
+            # shortcut: the time of the last checkpoint stands for both creation and last activity of an old Session.
+            stamp = datetime.fromisoformat(state.created_at).timestamp() if state.created_at else time.time()
+            await self._sessions.add_known(thread, owner, make_title(first.text) if first else "", stamp)
+
     async def _shutdown(self) -> None:
         runs = list(self._runs.values())
         tasks = [run.task for run in runs if run.task]
@@ -153,6 +181,8 @@ class Engine:
         self._require_valid_id(user_id)
         if not _ID.fullmatch(session_id):
             raise InvalidSessionId(session_id)
+        if await self._sessions.owner(session_id) not in (None, user_id):
+            raise WrongUser(session_id)
         # A starting Run has no checkpoint yet (its tools are still loading), so its owner is only known here.
         run = self._runs.get(session_id)
         if run and run.user_id != user_id:
@@ -193,6 +223,19 @@ class Engine:
         await self._check_user(session_id, user_id)
         return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

+    async def create_session(self, *, user_id: str) -> str:
+        """A new, empty Session that belongs to the user, so nobody else can take its id."""
+        self._require_valid_id(user_id)
+        session_id = uuid.uuid4().hex
+        await self._sessions.claim(session_id, user_id)
+        return session_id
+
+    async def list_sessions(self, *, user_id: str, limit: int = 20, cursor: str | None = None) -> SessionPage:
+        """The user's Sessions, most recently used first; pass the previous page's `next_cursor` for the next one."""
+        self._require_valid_id(user_id)
+        page = await self._sessions.page(user_id, limit, cursor)
+        return SessionPage([replace(s, running=s.id in self._runs) for s in page.sessions], page.next_cursor)
+
     async def mcp_status(self, user_id: str) -> list[McpStatus]:
         """The MCP servers the user can use and how each stands."""
         self._require_valid_id(user_id)
@@ -245,7 +288,7 @@ class Engine:
             await self._abandon(session_id)
             return {"messages": [HumanMessage(text)], "user_id": user_id}

-        return self._run(session_id, user_id, build)
+        return self._run(session_id, user_id, build, title=make_title(text))

     def resume(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
@@ -281,9 +324,12 @@ class Engine:
         return form

     # The Run lives in its own task, so a subscriber leaving never cancels it.
-    async def _run(self, session_id: str, user_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
+    async def _run(self, session_id: str, user_id: str, build: Callable[[], Awaitable[object]], title: str | None = None) -> AsyncIterator[tuple]:
         # Before the Run is registered: a stranger must neither hold the Session busy nor learn that it is.
         await self._check_user(session_id, user_id)
+        # Only a message may start a Session; the claim also settles who wins when two users pick the same new id at once.
+        if title is not None and await self._sessions.claim(session_id, user_id, title) != user_id:
+            raise WrongUser(session_id)
         if session_id in self._runs:
             raise SessionBusy(session_id)
         run = self._runs[session_id] = _Run(user_id)
@@ -318,4 +364,8 @@ class Engine:
                 logger.error("run failed: session=%s", session_id, exc_info=err)
         finally:
             self._runs.pop(session_id, None)
+            try:
+                await self._sessions.touch(session_id)
+            except Exception:
+                logger.warning("could not stamp session %s", session_id, exc_info=True)
             await run.finish(error)
````

- [ ] **Step 4: 修一条靠运气的旧测试**

`_run` 现在在登记 Run 之前多了几次 `await`，`test_a_session_has_one_run_at_a_time` 里"取到第一个事件时 Run 还在飞"的前提不再成立（Run 可能在第二次 `send` 检查前就结束了）。行为没有变，是测试靠时序碰巧过。改成让 Run 卡在模型延迟里：

`tests/test_engine.py`：

````diff
@@ -207,12 +207,12 @@ async def test_replying_without_a_pending_form_is_rejected(db):


 async def test_a_session_has_one_run_at_a_time(db):
-    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
-        first = engine.send("s1", "a", user_id=USER)
-        await first.__anext__()  # the Run is now in flight
+    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.3)) as engine:
+        first = asyncio.create_task(drain(engine.send("s1", "a", user_id=USER)))
+        await asyncio.sleep(0.1)  # the Run is now in flight, waiting for the model
         with pytest.raises(SessionBusy):
             await drain(engine.send("s1", "b", user_id=USER))
-        await drain(first)
+        await first
         await drain(engine.send("s1", "c", user_id=USER))  # the lock is released once the Run ends
````

- [ ] **Step 5: 运行测试**

```powershell
uv run pytest -q tests/test_sessions.py tests/test_engine.py
uv run pytest -q
```

Expected: `tests/test_sessions.py` 16 passed（连跑 3 次稳定）；全量 `340 passed, 1 skipped`（跳过的是文件符号链接那条，本机没有权限）。

---

## Task 2: 中断 Run

**Files:**

- Modify: `src/lgagent/engine.py`
- Create: `tests/test_interrupt.py`

**Interfaces:**

- Produces（`lgagent.engine`）：
  - `RunInterrupted(Exception)`：订阅者的流以它结束。
  - `Engine.interrupt(session_id, *, user_id) -> bool`：经过 `_check_user`；没有 Run 返回 `False`；否则置 `run.interrupted = True`、取消 Run 任务、等它结束，返回 `True`。
  - `_Run.interrupted: bool`。`_drive` 新增 `except asyncio.CancelledError`：只有 `run.interrupted` 时才把它变成 `RunInterrupted`（并且不记 "run failed" 日志），否则照旧重新抛出（引擎关闭）。

**Checks:**

- `uv run pytest -q tests/test_interrupt.py tests/test_engine.py tests/test_sessions.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_interrupt.py`（新文件）：

````python
import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine, InvalidSessionId, RunInterrupted, WrongUser

USER = "alice"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def slow(delay=5.0):
    return FakeModel(respond=lambda m: ai("late"), agent_delay=delay)


def with_a_subagent(**delays):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    return FakeModel(respond=respond, **delays)


async def test_interrupting_ends_the_run_and_tells_its_subscribers(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        follower = asyncio.create_task(drain(engine.subscribe("s1", user_id=USER)))
        await asyncio.sleep(0.1)
        assert await engine.interrupt("s1", user_id=USER) is True
        for watcher in (sender, follower):
            with pytest.raises(RunInterrupted):
                await watcher
        assert "s1" not in engine._runs


async def test_interrupting_without_a_run_does_nothing(db):
    async with Engine.open(db, slow(0)) as engine:
        assert await engine.interrupt("s1", user_id=USER) is False
        await drain(engine.send("s1", "hi", user_id=USER))
        assert await engine.interrupt("s1", user_id=USER) is False


async def test_a_session_is_free_again_right_after_an_interrupt(db):
    model = slow()
    async with Engine.open(db, model) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
        model.agent_delay = 0
        await drain(engine.send("s1", "again", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "late"


async def test_only_the_owner_can_interrupt_and_the_ids_are_checked(db):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        with pytest.raises(WrongUser):
            await engine.interrupt("s1", user_id="bob")
        with pytest.raises(InvalidSessionId):
            await engine.interrupt("s1:t1", user_id=USER)
        assert "s1" in engine._runs  # the stranger did not stop it
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)


async def test_an_interrupt_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, slow()) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.2)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
    assert not any("run failed" in r.getMessage() for r in caplog.records)


async def test_an_interrupted_run_that_was_working_can_be_resumed(db):
    async with Engine.open(db, with_a_subagent(subagent_delay=5)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
        assert await engine.interrupted("s1", user_id=USER)
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.resume("s1", user_id=USER))
        assert (await engine.messages("s1", user_id=USER))[-1].text == "all done"


async def test_a_new_message_abandons_what_an_interrupt_left_unfinished(db):
    async with Engine.open(db, with_a_subagent(subagent_delay=5)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.5)
        await engine.interrupt("s1", user_id=USER)
        await asyncio.gather(sender, return_exceptions=True)
    async with Engine.open(db, FakeModel(respond=lambda m: ai("fine"))) as engine:
        await drain(engine.send("s1", "never mind", user_id=USER))
        notes = [m for m in await engine.messages("s1", user_id=USER) if isinstance(m, ToolMessage)]
        assert [(m.status, m.content) for m in notes] == [("error", "Interrupted before it finished; the result is unknown.")]
        assert not await engine.interrupted("s1", user_id=USER)
````

Expected: 覆盖：中断让发送者和跟随者都得到 `RunInterrupted`、没有 Run 时返回 `False`、中断后 Session 立刻可以再发消息、陌生人得到 `WrongUser` 且没有停掉别人的 Run、不记 "run failed"、中断后留下的未完成工具调用可以 `resume`、新消息会放弃它们。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_interrupt.py
```

Expected: 收集阶段失败，`ImportError: cannot import name 'RunInterrupted' from 'lgagent.engine'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/engine.py`：

````diff
@@ -54,6 +54,10 @@ class InvalidSessionId(Exception):
     pass


+class RunInterrupted(Exception):
+    """A Run was stopped by Engine.interrupt; its subscribers get this as the end of their stream."""
+
+
 # Mistakes by the caller: they reach the subscriber, but are not worth a log record.
 _CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId)
 # A user id ends up in file paths, so it must not be able to climb out of its folder. A session id must not contain ":",
@@ -71,6 +75,7 @@ class _Run:
         self.finished = False
         self.error: Exception | None = None
         self.task: asyncio.Task | None = None
+        self.interrupted = False
         self._changed = asyncio.Condition()

     async def publish(self, item: tuple) -> None:
@@ -236,6 +241,17 @@ class Engine:
         page = await self._sessions.page(user_id, limit, cursor)
         return SessionPage([replace(s, running=s.id in self._runs) for s in page.sessions], page.next_cursor)

+    async def interrupt(self, session_id: str, *, user_id: str) -> bool:
+        """Stop the Session's Run and wait until it is gone; False when none was running. What it leaves behind is what a killed process would: `resume` continues it, a new message abandons it."""
+        await self._check_user(session_id, user_id)
+        run = self._runs.get(session_id)
+        if run is None or run.task is None:
+            return False
+        run.interrupted = True
+        run.task.cancel()
+        await asyncio.wait([run.task])
+        return True
+
     async def mcp_status(self, user_id: str) -> list[McpStatus]:
         """The MCP servers the user can use and how each stands."""
         self._require_valid_id(user_id)
@@ -357,6 +373,10 @@ class Engine:
                     if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                         continue
                     await run.publish((mode, chunk))
+        except asyncio.CancelledError:
+            if not run.interrupted:  # the engine is closing
+                raise
+            error = RunInterrupted(session_id)
         except Exception as err:
             error = err
             if not isinstance(err, _CALLER_ERRORS):
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_interrupt.py
1..3 | ForEach-Object { uv run pytest -q tests/test_interrupt.py | Select-Object -Last 1 }
uv run pytest -q tests/test_engine.py tests/test_sessions.py tests/test_users.py tests/test_cli.py
```

Expected: `7 passed`，连续 3 次稳定；其余 100 passed。

---

## Task 3: 删除 Session

**Files:**

- Modify: `src/lgagent/engine.py`
- Create: `tests/test_delete.py`

**Interfaces:**

- Produces：`SessionNotFound(Exception)`；`Engine.delete_session(session_id, *, user_id) -> None`：
  1. `_check_user`（陌生人 `WrongUser`）；有 Run 或正在被删除 → `SessionBusy`；
  2. 占住 `_runs[session_id]`（一个空的 `_Run`），整个删除过程中 `send` 得到 `SessionBusy`；
  3. 登记表里没有 → `SessionNotFound`；
  4. 在锁里查出 `thread_id = id` 或以 `id:` 开头的全部线程（用 `substr` 逐字比较，不用 `LIKE`，因为 id 里的 `_` 是通配符），逐个 `adelete_thread`；
  5. 最后才删登记行（中途断了可以重来）；`finally` 释放槽位并 `finish`。

**Checks:**

- `uv run pytest -q tests/test_delete.py tests/test_engine.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_delete.py`（新文件）：

````python
import asyncio

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine, InvalidSessionId, SessionBusy, SessionNotFound, WrongUser

USER = "alice"
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def with_a_subagent():
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    return FakeModel(respond=respond)


async def threads(engine):
    cursor = await engine._saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints")
    return sorted(row[0] for row in await cursor.fetchall())


async def listed(engine, user=USER):
    return [s.id for s in (await engine.list_sessions(user_id=user)).sessions]


async def test_deleting_removes_the_conversation_its_subagents_and_the_listing(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert await threads(engine) == ["s1", "s1:t1"]
        await engine.delete_session("s1", user_id=USER)
        assert await threads(engine) == []
        assert await listed(engine) == []
        assert await engine.messages("s1", user_id=USER) == []
        assert await engine.subagent_messages("s1", "t1", user_id=USER) == []


async def test_deleting_one_session_leaves_the_others_alone_even_with_similar_ids(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        for session in ("s1", "s10", "s1_"):
            await drain(engine.send(session, "go", user_id=USER))
        await engine.delete_session("s1", user_id=USER)
        assert await threads(engine) == sorted(["s1_", "s1_:t1", "s10", "s10:t1"])
        assert sorted(await listed(engine)) == ["s10", "s1_"]


async def test_a_session_with_a_pending_form_can_be_deleted(db):
    model = FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        assert await engine.pending_form("s1", user_id=USER) is not None
        await engine.delete_session("s1", user_id=USER)
        assert await engine.pending_form("s1", user_id=USER) is None


async def test_a_created_session_that_was_never_used_can_be_deleted(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        session = await engine.create_session(user_id=USER)
        await engine.delete_session(session, user_id=USER)
        assert await listed(engine) == []


async def test_a_session_with_a_run_in_flight_is_not_deleted(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"), agent_delay=0.4)) as engine:
        sender = asyncio.create_task(drain(engine.send("s1", "go", user_id=USER)))
        await asyncio.sleep(0.15)
        with pytest.raises(SessionBusy):
            await engine.delete_session("s1", user_id=USER)
        await sender
        assert await listed(engine) == ["s1"]
        assert (await engine.messages("s1", user_id=USER))[-1].text == "x"


async def test_a_message_sent_while_the_deletion_is_under_way_is_refused(db, monkeypatch):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        real = engine._saver.adelete_thread

        async def slowly(thread_id):
            await asyncio.sleep(0.3)
            await real(thread_id)

        monkeypatch.setattr(engine._saver, "adelete_thread", slowly)
        deleting = asyncio.create_task(engine.delete_session("s1", user_id=USER))
        await asyncio.sleep(0.1)
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "too late", user_id=USER))
        await deleting
        assert await threads(engine) == []


async def test_deleting_what_does_not_exist_or_belongs_to_someone_else_changes_nothing(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        with pytest.raises(SessionNotFound):
            await engine.delete_session("nope", user_id=USER)
        with pytest.raises(WrongUser):
            await engine.delete_session("s1", user_id="bob")
        with pytest.raises(InvalidSessionId):
            await engine.delete_session("s1:t1", user_id=USER)
        assert await threads(engine) == ["s1", "s1:t1"]


async def test_a_deleted_id_is_free_for_anyone(db):
    async with Engine.open(db, with_a_subagent()) as engine:
        await drain(engine.send("s1", "go", user_id=USER))
        await engine.delete_session("s1", user_id=USER)
        await drain(engine.send("s1", "mine", user_id="bob"))
        assert await listed(engine, "bob") == ["s1"]
        assert await listed(engine) == []
````

Expected: 覆盖：删除对话、Subagent 线程和列表项；`s1` 的删除不碰 `s10`、`s1_` 这样相近的 id；待答 Form 的 Session 可以删；从没用过的创建出来的 Session 可以删；Run 进行中被拒绝且数据不变；删除过程中发来的消息被拒绝；不存在、别人的、非法的 id 都不改变任何东西；删除后的 id 别人可以用。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_delete.py
```

Expected: 收集阶段失败，`cannot import name 'SessionNotFound'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/engine.py`：

````diff
@@ -54,6 +54,10 @@ class InvalidSessionId(Exception):
     pass


+class SessionNotFound(Exception):
+    pass
+
+
 class RunInterrupted(Exception):
     """A Run was stopped by Engine.interrupt; its subscribers get this as the end of their stream."""

@@ -252,6 +256,31 @@ class Engine:
         await asyncio.wait([run.task])
         return True

+    async def delete_session(self, session_id: str, *, user_id: str) -> None:
+        """Remove the Session: its conversation, its Subagents' conversations and its place in the list. Refused while a Run is in flight."""
+        await self._check_user(session_id, user_id)
+        if session_id in self._runs:
+            raise SessionBusy(session_id)
+        # Taking the Session's slot keeps a message from starting a Run in the middle of the deletion.
+        slot = self._runs[session_id] = _Run(user_id)
+        try:
+            if await self._sessions.owner(session_id) is None:
+                raise SessionNotFound(session_id)
+            async with self._saver.lock:
+                # Compared as text, not with LIKE, because "_" in an id would be a wildcard.
+                found = await self._saver.conn.execute(
+                    "SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id = ? OR substr(thread_id, 1, ?) = ?",
+                    (session_id, len(session_id) + 1, f"{session_id}:"),
+                )
+                threads = [row[0] for row in await found.fetchall()]
+            for thread in threads:
+                await self._saver.adelete_thread(thread)
+            # Last, so that a deletion that broke off halfway can be run again.
+            await self._sessions.delete(session_id)
+        finally:
+            self._runs.pop(session_id, None)
+            await slot.finish(None)
+
     async def mcp_status(self, user_id: str) -> list[McpStatus]:
         """The MCP servers the user can use and how each stands."""
         self._require_valid_id(user_id)
````

- [ ] **Step 4: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_delete.py | Select-Object -Last 1 }
```

Expected: `8 passed`，连续 3 次稳定。

---

## Task 4: 附件（引擎层）

**Files:**

- Create: `src/lgagent/attachments.py`
- Modify: `src/lgagent/engine.py`
- Modify: `src/lgagent/graph.py`
- Create: `tests/test_attachments.py`

**Interfaces:**

- Produces（`lgagent.attachments`）：
  - `Attachment(name, data)`（输入）、`StoredAttachment(id, session_id, name, mime, data)`、`InvalidAttachment`、`AttachmentNotFound`。
  - `check(name, data, max_bytes) -> (干净的名字, mime)`：名字去掉目录（`/` 和 `\` 都算）、1–255 个字符；超限、扩展名不在白名单、文本不是 UTF-8、图片文件头不对都抛 `InvalidAttachment`。图片扩展名 `png/jpg/jpeg/webp/gif`，文本扩展名 `txt/md/json/csv/log/yaml/ts/tsx/js/jsx/py/go/java`（与 bv-agent 一致）。
  - `AttachmentStore(conn, lock)`：`setup()`、`add(session_id, name, mime, data) -> id`、`get(id)`、`delete_session(session_id)`。
  - `reference(id, name, mime, size) -> dict`、`with_attachments(messages, store) -> messages`：把带引用的 `HumanMessage` 换成内容块列表（文本块、文件的文本块 `<attachment name="...">…</attachment>`、图片的 `image_url` data URL；文件已不存在时写一句 `[attachment "x" is no longer available]`）。
- Produces（`Engine`）：
  - `Engine.open(..., max_attachments=5, max_attachment_bytes=5*1024*1024)`，并作为 `engine.max_attachments`、`engine.max_attachment_bytes` 公开（HTTP 层用来算请求体上限）。
  - `send(session_id, text, *, user_id, attachments=())`：校验在 `_run` 的新 `check` 回调里，位于 `_check_user` 之后、登记之前；存入附件在 `build()` 里，消息只带引用；标题在 `text` 为空时取第一个文件名。
  - `attachment(session_id, attachment_id, *, user_id) -> StoredAttachment`：`_check_user`，且附件必须属于这个 Session，否则 `AttachmentNotFound`。
  - `delete_session` 同时删附件；`InvalidAttachment` 属于调用方错误，不记日志。
- `graph.py` 的 `agent` 节点：`await with_attachments(state["messages"], config["configurable"]["attachments"])`；`_drive` 把 `AttachmentStore` 放进 `config["configurable"]["attachments"]`。

**Checks:**

- `uv run pytest -q tests/test_attachments.py`
- 触及图和 `send`，跑一次全量。

- [ ] **Step 1: 写失败的测试**

`tests/test_attachments.py`（新文件）：

````python
import base64

import pytest
from langchain_core.messages import HumanMessage

from fakes import FakeModel, ai
from lgagent.attachments import Attachment, InvalidAttachment, AttachmentNotFound, check
from lgagent.engine import Engine, WrongUser

USER = "alice"
PNG = b"\x89PNG\r\n\x1a\n" + b"UNIQUE-IMAGE-PAYLOAD"
LIMIT = 1024


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


@pytest.mark.parametrize(
    "name, data, mime",
    [
        ("a.png", PNG, "image/png"),
        ("a.JPG", b"\xff\xd8\xff\xe0rest", "image/jpeg"),
        ("a.jpeg", b"\xff\xd8\xff\xe0rest", "image/jpeg"),
        ("a.gif", b"GIF89a...", "image/gif"),
        ("a.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("notes.txt", "héllo".encode(), "text/plain"),
        ("data.json", b"{}", "text/plain"),
        ("main.py", b"print(1)", "text/plain"),
        ("../../etc/notes.md", b"# hi", "text/plain"),
    ],
)
def test_an_accepted_file_gets_its_type_from_its_content(name, data, mime):
    assert check(name, data, LIMIT)[1] == mime


def test_the_name_loses_its_directories():
    assert check("..\\..\\secret\\notes.md", b"x", LIMIT)[0] == "notes.md"
    assert check("../../etc/notes.md", b"x", LIMIT)[0] == "notes.md"


@pytest.mark.parametrize(
    "name, data, message",
    [
        ("a.png", b"not an image", "not a valid image"),
        ("a.txt", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.exe", b"MZ", "not a supported type"),
        ("a.svg", b"<svg/>", "not a supported type"),
        ("noextension", b"x", "not a supported type"),
        ("", b"x", "needs a name"),
        ("/", b"x", "needs a name"),
        ("x" * 256 + ".txt", b"x", "needs a name"),
        ("big.txt", b"x" * (LIMIT + 1), "larger than"),
    ],
)
def test_a_file_that_is_not_what_it_claims_or_not_allowed_is_refused(name, data, message):
    with pytest.raises(InvalidAttachment, match=message):
        check(name, data, LIMIT)


def prompt_of(model):
    """The last user message of the last prompt the model saw."""
    return [m for m in model.seen[-1] if isinstance(m, HumanMessage)][-1]


async def test_the_model_sees_text_inline_and_images_as_data_urls(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        files = [Attachment("notes.txt", "remember the milk".encode()), Attachment("red.png", PNG)]
        await drain(engine.send("s1", "look at these", user_id=USER, attachments=files))
    blocks = prompt_of(model).content
    assert blocks[0] == {"type": "text", "text": "look at these"}
    assert blocks[1] == {"type": "text", "text": '<attachment name="notes.txt">\nremember the milk\n</attachment>'}
    assert blocks[2] == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}


async def test_the_conversation_keeps_only_references_not_the_bytes(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "look", user_id=USER, attachments=[Attachment("red.png", PNG), Attachment("n.txt", b"TEXT-PAYLOAD")]))
        first = (await engine.messages("s1", user_id=USER))[0]
        assert first.content == "look"
        assert [(r["name"], r["mime"], r["size"]) for r in first.additional_kwargs["attachments"]] == [
            ("red.png", "image/png", len(PNG)),
            ("n.txt", "text/plain", 12),
        ]
        for table in ("checkpoints", "writes"):
            cursor = await engine._saver.conn.execute(f"SELECT * FROM {table}")
            blobs = b"".join(v for row in await cursor.fetchall() for v in row if isinstance(v, bytes))
            assert b"UNIQUE-IMAGE-PAYLOAD" not in blobs and b"TEXT-PAYLOAD" not in blobs and base64.b64encode(PNG) not in blobs


async def test_earlier_attachments_are_part_of_every_later_prompt(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "first", user_id=USER, attachments=[Attachment("n.txt", b"remember")]))
        await drain(engine.send("s1", "second", user_id=USER))
    earlier = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][0]
    assert any("remember" in b["text"] for b in earlier.content)


async def test_a_message_may_be_nothing_but_a_file_and_is_titled_after_it(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "", user_id=USER, attachments=[Attachment("report.md", b"# q3")]))
        assert (await engine.list_sessions(user_id=USER)).sessions[0].title == "report.md"


async def test_an_attachment_that_is_gone_is_said_so_to_the_model(db):
    model = hello()
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "see", user_id=USER, attachments=[Attachment("n.txt", b"x")]))
        await engine._attachments.delete_session("s1")
        await drain(engine.send("s1", "again", user_id=USER))
    earlier = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][0]
    assert earlier.content[-1] == {"type": "text", "text": '[attachment "n.txt" is no longer available]'}


async def test_too_many_or_too_big_files_are_refused_before_anything_is_stored(db):
    async with Engine.open(db, hello(), max_attachments=2, max_attachment_bytes=10) as engine:
        for files, message in [
            ([Attachment(f"{n}.txt", b"x") for n in range(3)], "at most 2"),
            ([Attachment("big.txt", b"x" * 11)], "larger than"),
        ]:
            with pytest.raises(InvalidAttachment, match=message):
                await drain(engine.send("s1", "hi", user_id=USER, attachments=files))
        cursor = await engine._saver.conn.execute("SELECT COUNT(*) FROM attachments")
        assert (await cursor.fetchone())[0] == 0
        assert (await engine.list_sessions(user_id=USER)).sessions == []  # the refused message did not start a Session


async def test_a_stranger_gets_wrong_user_before_the_files_are_even_looked_at(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "mine", user_id=USER))
        with pytest.raises(WrongUser):
            await drain(engine.send("s1", "x", user_id="bob", attachments=[Attachment("a.exe", b"MZ")]))


async def test_an_attachment_can_be_read_back_only_through_its_own_session_by_its_owner(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "a", user_id=USER, attachments=[Attachment("n.txt", b"mine")]))
        await drain(engine.send("s2", "b", user_id=USER))
        ref = (await engine.messages("s1", user_id=USER))[0].additional_kwargs["attachments"][0]
        stored = await engine.attachment("s1", ref["id"], user_id=USER)
        assert (stored.name, stored.mime, stored.data) == ("n.txt", "text/plain", b"mine")
        with pytest.raises(WrongUser):
            await engine.attachment("s1", ref["id"], user_id="bob")
        with pytest.raises(AttachmentNotFound):
            await engine.attachment("s2", ref["id"], user_id=USER)
        with pytest.raises(AttachmentNotFound):
            await engine.attachment("s1", "nope", user_id=USER)


async def test_deleting_a_session_deletes_its_attachments(db):
    async with Engine.open(db, hello()) as engine:
        await drain(engine.send("s1", "a", user_id=USER, attachments=[Attachment("n.txt", b"x")]))
        await drain(engine.send("s2", "b", user_id=USER, attachments=[Attachment("m.txt", b"y")]))
        await engine.delete_session("s1", user_id=USER)
        cursor = await engine._saver.conn.execute("SELECT name FROM attachments")
        assert [row[0] for row in await cursor.fetchall()] == ["m.txt"]
````

Expected: 前两组是 `check` 的单元测试（9 种合法、9 种非法）；其余是引擎行为：模型看到的内容块、**对话和检查点里没有字节**（直接扫 `checkpoints` 和 `writes` 两张表的 blob）、更早的附件出现在之后每一个提示里、只有文件的消息、文件被删后给模型一句说明、超限的校验不存任何东西也不开出 Session、陌生人先得到 `WrongUser` 再谈文件、读回附件的归属检查、删除 Session 同时删附件。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_attachments.py
```

Expected: 收集阶段失败，`lgagent.attachments` 不存在。

- [ ] **Step 3: 最小实现**

`src/lgagent/attachments.py`（新文件）：

````python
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


def check(name: str, data: bytes, max_bytes: int) -> tuple[str, str]:
    """The name without any directories, and the type the content really has; raises `InvalidAttachment` for a file that is not allowed."""
    clean = PurePosixPath(name.replace("\\", "/")).name
    if not clean or len(clean) > MAX_NAME:
        raise InvalidAttachment(f"an attachment needs a name of 1 to {MAX_NAME} characters")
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
````

`src/lgagent/graph.py`：

````diff
@@ -18,6 +18,7 @@ from .events import (
     TASK_TOOL_RESULT,
     task_event,
 )
+from .attachments import with_attachments
 from .subagent import build_subagent, subagent_thread
 from .tools import AskForm, Task, call_tool

@@ -52,7 +53,8 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_

     async def agent(state: MessagesState, config: RunnableConfig):
         bound = model.bind_tools([AskForm, Task, *config["configurable"]["toolset"].tools])
-        return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *state["messages"]])]}
+        history = await with_attachments(state["messages"], config["configurable"]["attachments"])
+        return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *history])]}

     def route(state: MessagesState):
         calls = state["messages"][-1].tool_calls
````

`src/lgagent/engine.py`：

````diff
@@ -4,7 +4,7 @@ import re
 import time
 import uuid
 from datetime import datetime
-from collections.abc import AsyncIterator, Awaitable, Callable
+from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
 from contextlib import asynccontextmanager
 from dataclasses import replace
 from pathlib import Path
@@ -14,6 +14,15 @@ from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMe
 from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
 from langgraph.types import Command

+from .attachments import (
+    Attachment,
+    AttachmentNotFound,
+    AttachmentStore,
+    InvalidAttachment,
+    StoredAttachment,
+    check,
+    reference,
+)
 from .catalog import Catalog, McpStatus
 from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
@@ -63,7 +72,7 @@ class RunInterrupted(Exception):


 # Mistakes by the caller: they reach the subscriber, but are not worth a log record.
-_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId)
+_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId, InvalidAttachment)
 # A user id ends up in file paths, so it must not be able to climb out of its folder. A session id must not contain ":",
 # which joins it to a Subagent's id in that Subagent's thread: a thread has no owner, so another user could address it.
 _ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
@@ -109,11 +118,25 @@ class _Run:


 class Engine:
-    def __init__(self, graph, saver, catalog: Catalog, sessions: SessionStore, max_steps: int, run_timeout: float):
+    def __init__(
+        self,
+        graph,
+        saver,
+        catalog: Catalog,
+        sessions: SessionStore,
+        attachments: AttachmentStore,
+        max_steps: int,
+        run_timeout: float,
+        max_attachments: int,
+        max_attachment_bytes: int,
+    ):
         self._graph = graph
         self._saver = saver
         self._catalog = catalog
         self._sessions = sessions
+        self._attachments = attachments
+        self.max_attachments = max_attachments
+        self.max_attachment_bytes = max_attachment_bytes
         self._max_steps = max_steps
         self._run_timeout = run_timeout
         # shortcut: in-process registry, valid for a single process; use a shared lock if the engine is ever scaled out.
@@ -133,6 +156,8 @@ class Engine:
         run_timeout: float = 600.0,
         subagent_timeout: float = 120.0,
         tool_timeout: float = TOOL_TIMEOUT,
+        max_attachments: int = 5,
+        max_attachment_bytes: int = 5 * 1024 * 1024,
     ) -> AsyncIterator["Engine"]:
         async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
             graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout, tool_timeout=tool_timeout)
@@ -140,8 +165,11 @@ class Engine:
             await credentials.setup()
             sessions = SessionStore(saver.conn, saver.lock)
             await sessions.setup()
+            attachments = AttachmentStore(saver.conn, saver.lock)
+            await attachments.setup()
             pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
-            engine = cls(graph, saver, Catalog(Path(root) if root else None, pool, credentials), sessions, max_steps, run_timeout)
+            catalog = Catalog(Path(root) if root else None, pool, credentials)
+            engine = cls(graph, saver, catalog, sessions, attachments, max_steps, run_timeout, max_attachments, max_attachment_bytes)
             try:
                 await engine._backfill()
                 yield engine
@@ -276,11 +304,20 @@ class Engine:
             for thread in threads:
                 await self._saver.adelete_thread(thread)
             # Last, so that a deletion that broke off halfway can be run again.
+            await self._attachments.delete_session(session_id)
             await self._sessions.delete(session_id)
         finally:
             self._runs.pop(session_id, None)
             await slot.finish(None)

+    async def attachment(self, session_id: str, attachment_id: str, *, user_id: str) -> StoredAttachment:
+        """A file that came with one of the Session's messages."""
+        await self._check_user(session_id, user_id)
+        stored = await self._attachments.get(attachment_id)
+        if stored is None or stored.session_id != session_id:
+            raise AttachmentNotFound(attachment_id)
+        return stored
+
     async def mcp_status(self, user_id: str) -> list[McpStatus]:
         """The MCP servers the user can use and how each stands."""
         self._require_valid_id(user_id)
@@ -326,14 +363,25 @@ class Engine:
             async for item in run.follow():
                 yield item

-    def send(self, session_id: str, text: str, *, user_id: str) -> AsyncIterator[tuple]:
+    def send(self, session_id: str, text: str, *, user_id: str, attachments: Sequence[Attachment] = ()) -> AsyncIterator[tuple]:
+        """Start a Run with a user message, which may bring files along. A file the engine will not take raises InvalidAttachment, before anything is stored."""
+        checked: list[tuple[str, str, bytes]] = []
+
+        def check_files() -> None:
+            if len(attachments) > self.max_attachments:
+                raise InvalidAttachment(f"at most {self.max_attachments} attachments per message")
+            checked.extend((*check(a.name, a.data, self.max_attachment_bytes), a.data) for a in attachments)
+
         async def build():
             if await self._pending_form(session_id):
                 raise FormPending(session_id)
             await self._abandon(session_id)
-            return {"messages": [HumanMessage(text)], "user_id": user_id}
+            refs = [reference(await self._attachments.add(session_id, name, mime, data), name, mime, len(data)) for name, mime, data in checked]
+            message = HumanMessage(text, additional_kwargs={"attachments": refs} if refs else {})
+            return {"messages": [message], "user_id": user_id}

-        return self._run(session_id, user_id, build, title=make_title(text))
+        title = make_title(text) or (make_title(attachments[0].name) if attachments else "")
+        return self._run(session_id, user_id, build, title=title, check=check_files)

     def resume(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
@@ -369,11 +417,21 @@ class Engine:
         return form

     # The Run lives in its own task, so a subscriber leaving never cancels it.
-    async def _run(self, session_id: str, user_id: str, build: Callable[[], Awaitable[object]], title: str | None = None) -> AsyncIterator[tuple]:
+    async def _run(
+        self,
+        session_id: str,
+        user_id: str,
+        build: Callable[[], Awaitable[object]],
+        title: str | None = None,
+        check: Callable[[], None] | None = None,
+    ) -> AsyncIterator[tuple]:
         # Before the Run is registered: a stranger must neither hold the Session busy nor learn that it is.
         await self._check_user(session_id, user_id)
+        if check:  # before the claim, so that a refused first message does not start a Session
+            check()
         # Only a message may start a Session; the claim also settles who wins when two users pick the same new id at once.
-        if title is not None and await self._sessions.claim(session_id, user_id, title) != user_id:
+        # A Session that is busy is registered already, and one being deleted must not be registered again.
+        if title is not None and session_id not in self._runs and await self._sessions.claim(session_id, user_id, title) != user_id:
             raise WrongUser(session_id)
         if session_id in self._runs:
             raise SessionBusy(session_id)
@@ -389,6 +447,7 @@ class Engine:
                 graph_input = await build()
                 config = self._config(session_id)
                 toolset = config["configurable"]["toolset"] = await self._catalog.toolset(user_id)
+                config["configurable"]["attachments"] = self._attachments
                 for notice in toolset.notices:
                     await run.publish(("custom", notice))
                 # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
````

说明：这个 diff 里 `_run` 还有一处顺序调整——`claim` 在 Session 正忙时跳过。忙的 Session 一定已经登记过；而正在被删除的 Session（Task 3 占着槽位）不能被 `send` 重新登记出一行孤儿记录。

- [ ] **Step 4: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_attachments.py | Select-Object -Last 1 }
uv run pytest -q
```

Expected: `28 passed`，连续 3 次稳定；全量 `383 passed, 1 skipped`。

---

## Task 5: HTTP：创建、列表、删除、中断（含 `wire.py`）

**Files:**

- Modify: `src/lgagent/wire.py`
- Modify: `src/lgagent/server.py`
- Modify: `tests/test_wire.py`
- Create: `tests/test_server_sessions.py`

**Interfaces:**

- Consumes：Task 1–3 的 `create_session / list_sessions / delete_session / interrupt`、`SessionInfo`、`InvalidCursor`、`SessionNotFound`、`RunInterrupted`。
- Produces（`lgagent.wire`）：`interrupted() -> dict`（`run.interrupted`）、`session_json(info) -> dict`（`id`、`title`、`created_at`、`updated_at`（ISO 8601 UTC）、`running`）；`message_json` 对带文件的用户消息多一个 `attachments` 键（没有文件时不出现该键）。
- Produces（`lgagent.server`）：
  - `_REFUSALS` 增加 `SessionNotFound`（404 `not found`）、`InvalidCursor`（400 `invalid cursor`）。
  - `_events` 里 `RunInterrupted` 变成 `run.interrupted` 事件而不是 `run.error`。
  - 路由：`POST /sessions`（201 `{"session_id"}`）、`GET /sessions?limit=&cursor=`（`{"sessions": [...], "next_cursor"}`，`limit` 不是正整数得到 400）、`DELETE /sessions/{session_id}`（204）、`POST /sessions/{session_id}/interrupt`（204，无论有没有 Run）。

**Checks:**

- `uv run pytest -q tests/test_wire.py tests/test_server_sessions.py tests/test_server.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_wire.py`，并在 import 里加 `SessionInfo`、`interrupted`、`session_json`：

`tests/test_wire.py`：

````diff
@@ -3,7 +3,8 @@ from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, Too
 from langgraph.types import Interrupt

 from fakes import calls
-from lgagent.wire import done, failed, message_json, to_events
+from lgagent.sessions import SessionInfo
+from lgagent.wire import done, failed, interrupted, message_json, session_json, to_events


 def agent_chunk(text):
@@ -72,3 +73,24 @@ def test_messages_become_plain_json():
         "content": "5",
         "status": "success",
     }
+
+
+def test_an_interrupted_run_has_its_own_ending():
+    assert interrupted() == {"type": "run.interrupted", "data": {}}
+
+
+def test_a_session_becomes_json_with_iso_times():
+    info = SessionInfo("s1", "a title", 1_700_000_000.0, 1_700_000_060.5, running=True)
+    assert session_json(info) == {
+        "id": "s1",
+        "title": "a title",
+        "created_at": "2023-11-14T22:13:20+00:00",
+        "updated_at": "2023-11-14T22:14:20.500000+00:00",
+        "running": True,
+    }
+
+
+def test_a_user_message_lists_its_attachments_but_not_their_bytes():
+    refs = [{"id": "a1", "name": "n.txt", "mime": "text/plain", "size": 3}]
+    assert message_json(HumanMessage("see", additional_kwargs={"attachments": refs})) == {"role": "user", "text": "see", "attachments": refs}
+    assert "attachments" not in message_json(HumanMessage("plain"))
\ No newline at end of file
````

`tests/test_server_sessions.py`（新文件）：

````python
import asyncio

import pytest

from fakes import FakeModel, ai
from http_helpers import frames, serving

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


def slow(delay=5.0):
    return FakeModel(respond=lambda m: ai("late"), agent_delay=delay)


async def test_a_session_is_created_empty_and_belongs_to_its_user(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions")
        assert response.status_code == 201
        session = response.json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).json()["messages"] == []
        assert (await http.get(f"/sessions/{session}/messages", headers=BOB)).status_code == 404
        assert (await http.post(f"/sessions/{session}/messages", json={"text": "mine"}, headers=BOB)).status_code == 404
        listed = (await http.get("/sessions")).json()["sessions"]
        assert [(s["id"], s["title"], s["running"]) for s in listed] == [(session, "", False)]


async def test_the_list_shows_title_and_times_and_only_the_users_own(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "plan a trip"})
        await http.post("/sessions/s2/messages", json={"text": "other"}, headers=BOB)
        [item] = (await http.get("/sessions")).json()["sessions"]
        assert (item["id"], item["title"]) == ("s1", "plan a trip")
        assert item["created_at"].endswith("+00:00") and item["updated_at"] >= item["created_at"]
        assert [s["id"] for s in (await http.get("/sessions", headers=BOB)).json()["sessions"]] == ["s2"]


async def test_the_list_is_paged_with_a_cursor(db):
    async with serving(db, hello()) as (http, _):
        for n in range(5):
            await http.post(f"/sessions/s{n}/messages", json={"text": f"m{n}"})
        seen, cursor = [], None
        while True:
            body = (await http.get("/sessions", params={"limit": 2, **({"cursor": cursor} if cursor else {})})).json()
            seen += [s["id"] for s in body["sessions"]]
            cursor = body["next_cursor"]
            if cursor is None:
                break
        assert sorted(seen) == ["s0", "s1", "s2", "s3", "s4"] and len(seen) == 5


@pytest.mark.parametrize("params, error", [({"cursor": "!!!"}, "invalid cursor"), ({"limit": "0"}, "limit must be a positive integer"), ({"limit": "x"}, "limit must be a positive integer")])
async def test_a_bad_cursor_or_limit_is_refused(db, params, error):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions", params=params)
        assert (response.status_code, response.json()) == (400, {"error": error})


async def test_the_session_routes_need_a_user(db):
    async with serving(db, hello()) as (http, _):
        nobody = {"X-User-Id": ""}
        assert (await http.post("/sessions", headers=nobody)).status_code == 401
        assert (await http.get("/sessions", headers=nobody)).status_code == 401
        assert (await http.delete("/sessions/s1", headers=nobody)).status_code == 401
        assert (await http.post("/sessions/s1/interrupt", headers=nobody)).status_code == 401


async def test_a_session_can_be_deleted(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "hi"})
        assert (await http.delete("/sessions/s1")).status_code == 204
        assert (await http.get("/sessions/s1/messages")).json()["messages"] == []
        assert (await http.get("/sessions")).json()["sessions"] == []


async def test_deleting_what_is_missing_or_not_yours_is_not_found(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "hi"})
        for session, headers in [("nope", None), ("s1", BOB)]:
            response = await http.delete(f"/sessions/{session}", headers=headers)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions/s1/messages")).json()["messages"] != []
        assert (await http.delete("/sessions/s1:c1")).status_code == 400


async def test_a_session_with_a_run_is_not_deleted(db):
    async with serving(db, slow(0.5)) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
        await asyncio.sleep(0.2)
        response = await http.delete("/sessions/s1")
        assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
        await running
        assert (await http.delete("/sessions/s1")).status_code == 204


async def test_interrupting_ends_the_stream_with_run_interrupted(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
        await asyncio.sleep(0.3)
        assert (await http.post("/sessions/s1/interrupt")).status_code == 204
        response = await running
        assert response.status_code == 200
        assert frames(response) == [{"type": "run.interrupted", "data": {}}]
        assert (await http.get("/sessions")).json()["sessions"][0]["running"] is False


async def test_a_follower_sees_the_interrupt_too(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
        await asyncio.sleep(0.3)
        follower = asyncio.create_task(http.get("/sessions/s1/events"))
        await asyncio.sleep(0.2)
        await http.post("/sessions/s1/interrupt")
        assert frames(await follower) == frames(await running) == [{"type": "run.interrupted", "data": {}}]


async def test_interrupting_a_session_without_a_run_does_nothing(db):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "hi"})
        assert (await http.post("/sessions/s1/interrupt")).status_code == 204


async def test_only_the_owner_can_interrupt(db):
    async with serving(db, slow()) as (http, _):
        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
        await asyncio.sleep(0.3)
        response = await http.post("/sessions/s1/interrupt", headers=BOB)
        assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert (await http.get("/sessions")).json()["sessions"][0]["running"] is True
        await http.post("/sessions/s1/interrupt")
        await running
````

Expected: 覆盖：创建的 Session 空且归属本人（别的用户读、发都是 404）；列表带标题与时间且只含自己的；游标翻页；非法游标和 `limit`；四个新路由都需要用户头；删除成功、缺失或别人的得到 404 且数据不变、Run 进行中得到 409；真实并发的中断：流以单独一帧 `run.interrupted` 结束、跟随者也看到、没有 Run 时 204、陌生人 404 且没有停掉它。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_wire.py
uv run pytest -q tests/test_server_sessions.py
```

Expected: `test_wire.py` 收集阶段失败（`cannot import name 'interrupted'`）；`test_server_sessions.py` `14 failed`。

- [ ] **Step 3: 最小实现**

`src/lgagent/wire.py`：

````diff
@@ -1,7 +1,11 @@
 """What the HTTP layer sends: Engine items and messages as plain JSON, so clients never see LangGraph's own shapes."""

+from datetime import UTC, datetime
+
 from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

+from .sessions import SessionInfo
+

 def event(type_: str, **data) -> dict:
     return {"type": type_, "data": data}
@@ -11,6 +15,10 @@ def done() -> dict:
     return event("run.done")


+def interrupted() -> dict:
+    return event("run.interrupted")
+
+
 def failed(err: Exception) -> dict:
     # Only the type: messages of library errors can echo URLs and tokens.
     return event("run.error", error=type(err).__name__)
@@ -38,9 +46,18 @@ def to_events(mode: str, chunk) -> list[dict]:
     return []


+def _iso(seconds: float) -> str:
+    return datetime.fromtimestamp(seconds, UTC).isoformat()
+
+
+def session_json(info: SessionInfo) -> dict:
+    return {"id": info.id, "title": info.title, "created_at": _iso(info.created_at), "updated_at": _iso(info.updated_at), "running": info.running}
+
+
 def message_json(message: BaseMessage) -> dict:
     if isinstance(message, HumanMessage):
-        return {"role": "user", "text": message.text}
+        files = message.additional_kwargs.get("attachments")
+        return {"role": "user", "text": message.text, **({"attachments": files} if files else {})}
     if isinstance(message, AIMessage):
         calls = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in message.tool_calls]
         return {"role": "assistant", "text": message.text, "tool_calls": calls}
````

`src/lgagent/server.py`：

````diff
@@ -16,11 +16,23 @@ from starlette.routing import Route

 from .catalog import UnknownServer
 from .cli import DB_PATH, ROOT
-from .engine import Engine, FormPending, InvalidSessionId, InvalidUserId, NoPendingForm, NothingToResume, SessionBusy, WrongUser
+from .engine import (
+    Engine,
+    FormPending,
+    InvalidSessionId,
+    InvalidUserId,
+    NoPendingForm,
+    NothingToResume,
+    RunInterrupted,
+    SessionBusy,
+    SessionNotFound,
+    WrongUser,
+)
 from .forms import InvalidAnswer
 from .mcp_oauth import AuthFailed
 from .models import make_model
-from .wire import done, failed, message_json, to_events
+from .sessions import InvalidCursor
+from .wire import done, failed, interrupted, message_json, session_json, to_events


 class BadRequest(Exception):
@@ -39,6 +51,8 @@ _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
     NothingToResume: (409, "nothing to resume"),
     InvalidAnswer: (400, None),
     BadRequest: (400, None),
+    SessionNotFound: (404, "not found"),
+    InvalidCursor: (400, "invalid cursor"),
     UnknownServer: (404, "no such OAuth server"),
     AuthFailed: (400, None),  # its text is ours, never the server's
 }
@@ -79,7 +93,7 @@ async def _events(source):
         # A refusal can only come before the first event; it must reach _sse as an exception then, and be an ordinary failure after.
         if not started and isinstance(err, tuple(_REFUSALS)):
             raise
-        yield failed(err)
+        yield interrupted() if isinstance(err, RunInterrupted) else failed(err)
         return
     yield done()

@@ -125,6 +139,28 @@ def create_app(engine: Engine) -> Starlette:
     async def health(request: Request) -> Response:
         return JSONResponse({"status": "ok"})

+    @_guarded
+    async def create_session(request: Request, user_id: str) -> Response:
+        return JSONResponse({"session_id": await engine.create_session(user_id=user_id)}, status_code=201)
+
+    @_guarded
+    async def list_sessions(request: Request, user_id: str) -> Response:
+        limit = request.query_params.get("limit", "20")
+        if not limit.isdecimal() or int(limit) < 1:
+            raise BadRequest("limit must be a positive integer")
+        page = await engine.list_sessions(user_id=user_id, limit=int(limit), cursor=request.query_params.get("cursor"))
+        return JSONResponse({"sessions": [session_json(s) for s in page.sessions], "next_cursor": page.next_cursor})
+
+    @_guarded
+    async def delete_session(request: Request, user_id: str) -> Response:
+        await engine.delete_session(request.path_params["session_id"], user_id=user_id)
+        return Response(status_code=204)
+
+    @_guarded
+    async def interrupt(request: Request, user_id: str) -> Response:
+        await engine.interrupt(request.path_params["session_id"], user_id=user_id)
+        return Response(status_code=204)
+
     @_guarded
     async def history(request: Request, user_id: str) -> Response:
         session_id = request.path_params["session_id"]
@@ -204,6 +240,10 @@ def create_app(engine: Engine) -> Starlette:
     return Starlette(
         routes=[
             Route("/health", health),
+            Route("/sessions", create_session, methods=["POST"]),
+            Route("/sessions", list_sessions, methods=["GET"]),
+            Route("/sessions/{session_id}", delete_session, methods=["DELETE"]),
+            Route("/sessions/{session_id}/interrupt", interrupt, methods=["POST"]),
             Route("/sessions/{session_id}/messages", history, methods=["GET"]),
             Route("/sessions/{session_id}/messages", send, methods=["POST"]),
             Route("/sessions/{session_id}/resume", resume, methods=["POST"]),
````

- [ ] **Step 4: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_wire.py tests/test_server_sessions.py tests/test_server.py | Select-Object -Last 1 }
```

Expected: `67 passed`，连续 3 次稳定。

---

## Task 6: HTTP：附件（上传、下载、预览、请求体上限）

**Files:**

- Modify: `src/lgagent/server.py`
- Create: `tests/test_server_attachments.py`

**Interfaces:**

- Consumes：`Engine.send(attachments=)`、`Engine.attachment`、`Engine.max_attachments / max_attachment_bytes`、`Attachment`、`InvalidAttachment`、`AttachmentNotFound`。
- Produces（`lgagent.server`）：
  - `POST /sessions/{id}/messages` 的请求体 `{"text": "...", "attachments": [{"name", "data": base64}]}`：`text` 缺省为空；`text` 非字符串、`attachments` 不是列表、条目缺 `name`/`data` 或类型不对、base64 不合法（严格解码）、`text` 与 `attachments` 都为空，都得到 400。
  - `GET /sessions/{id}/attachments/{attachment_id}`：原文件，`Content-Disposition: attachment; filename*=UTF-8''<百分号编码的名字>`，校验过的类型，`X-Content-Type-Options: nosniff`。
  - `GET .../attachments/{attachment_id}/preview`：内联；文本最多 100KB（在字符边界截断），`X-Preview-Truncated: true|false`；图片完整。
  - `BodyTooLarge`（413 `the body is too large`）；`_read(request, limit)` 先看 `Content-Length`，再边读边数；`_json_body(request, limit, *, optional=False)`；`create_app` 里 `body_limit = max_attachments × max_attachment_bytes × 4 // 3 + 64KB`，所有 JSON 路由共用。`_REFUSALS` 增加 `InvalidAttachment`（400，用它自己的文字）、`AttachmentNotFound`（404 `not found`）。
  - 06 里 `_json_body` 上那条"不限请求体大小"的 `shortcut:` 注释被真正的上限取代，删除。

**Checks:**

- `uv run pytest -q tests/test_server_attachments.py tests/test_server.py tests/test_server_mcp.py`
- 全量 `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

`tests/test_server_attachments.py`（新文件）：

````python
import base64

import pytest
from langchain_core.messages import HumanMessage

from fakes import FakeModel, ai
from http_helpers import frames, serving

BOB = {"X-User-Id": "bob"}
PNG = b"\x89PNG\r\n\x1a\n" + b"UNIQUE-IMAGE-PAYLOAD"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


def file(name, data):
    return {"name": name, "data": base64.b64encode(data).decode()}


async def upload(http, *files, text="look", session="s1", headers=None):
    response = await http.post(f"/sessions/{session}/messages", json={"text": text, "attachments": list(files)}, headers=headers)
    return response


async def attachments_of(http, session="s1"):
    history = (await http.get(f"/sessions/{session}/messages")).json()["messages"]
    return history[0]["attachments"]


async def test_the_model_gets_the_files_and_the_history_lists_them_without_bytes(db):
    model = hello()
    async with serving(db, model) as (http, _):
        response = await upload(http, file("notes.txt", b"remember the milk"), file("red.png", PNG))
        assert response.status_code == 200 and frames(response)[-1]["type"] == "run.done"
        listed = await attachments_of(http)
        assert [(a["name"], a["mime"], a["size"]) for a in listed] == [("notes.txt", "text/plain", 17), ("red.png", "image/png", len(PNG))]
        assert "UNIQUE-IMAGE-PAYLOAD" not in str((await http.get("/sessions/s1/messages")).json())
    last = [m for m in model.seen[-1] if isinstance(m, HumanMessage)][-1]
    assert [b["type"] for b in last.content] == ["text", "text", "image_url"]


async def test_a_message_can_be_just_files(db):
    async with serving(db, hello()) as (http, _):
        response = await http.post("/sessions/s1/messages", json={"attachments": [file("a.md", b"# hi")]})
        assert response.status_code == 200
        assert (await http.get("/sessions")).json()["sessions"][0]["title"] == "a.md"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"text": " "},
        {"text": 5},
        {"text": "x", "attachments": "a.txt"},
        {"text": "x", "attachments": ["a.txt"]},
        {"text": "x", "attachments": [{"data": "eA=="}]},
        {"text": "x", "attachments": [{"name": "a.txt"}]},
        {"text": "x", "attachments": [{"name": 5, "data": "eA=="}]},
        {"text": "x", "attachments": [{"name": "a.txt", "data": "not base64!"}]},
        {"text": "x", "attachments": [{"name": "a.txt", "data": "eA"}]},
    ],
)
async def test_a_malformed_message_body_is_refused(db, body):
    async with serving(db, hello()) as (http, _):
        assert (await http.post("/sessions/s1/messages", json=body)).status_code == 400
        assert (await http.get("/sessions")).json()["sessions"] == []


@pytest.mark.parametrize(
    "files, message",
    [
        ([file(f"{n}.txt", b"x") for n in range(6)], "at most 5 attachments"),
        ([file("a.exe", b"MZ")], "not a supported type"),
        ([file("a.png", b"not an image")], "not a valid image"),
        ([file("a.txt", b"\xff\xfe")], "not UTF-8 text"),
    ],
)
async def test_a_file_the_engine_will_not_take_is_a_bad_request_with_the_reason(db, files, message):
    async with serving(db, hello()) as (http, _):
        response = await upload(http, *files)
        assert response.status_code == 400 and message in response.json()["error"]
        assert (await http.get("/sessions")).json()["sessions"] == []


async def test_a_file_can_be_downloaded_exactly_as_it_was_sent(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("报告 notes.txt", "héllo".encode()), file("red.png", PNG))
        text, image = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{text['id']}")
        assert (response.status_code, response.content) == (200, "héllo".encode())
        assert response.headers["content-type"].startswith("text/plain")
        assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A%20notes.txt"
        assert response.headers["x-content-type-options"] == "nosniff"
        response = await http.get(f"/sessions/s1/attachments/{image['id']}")
        assert (response.headers["content-type"], response.content) == ("image/png", PNG)


async def test_a_preview_is_shown_inline_and_long_text_is_cut(db):
    async with serving(db, hello(), max_attachment_bytes=300_000) as (http, _):
        await upload(http, file("long.txt", b"a" * 150_000), file("short.txt", b"short"), file("red.png", PNG))
        long, short, image = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{long['id']}/preview")
        assert response.headers["content-disposition"] == "inline"
        assert (len(response.content), response.headers["x-preview-truncated"]) == (100 * 1024, "true")
        response = await http.get(f"/sessions/s1/attachments/{short['id']}/preview")
        assert (response.content, response.headers["x-preview-truncated"]) == (b"short", "false")
        response = await http.get(f"/sessions/s1/attachments/{image['id']}/preview")
        assert (response.headers["content-type"], response.content) == ("image/png", PNG)


async def test_a_cut_preview_does_not_end_in_half_a_character(db):
    async with serving(db, hello(), max_attachment_bytes=300_000) as (http, _):
        await upload(http, file("wide.txt", "€".encode() * 50_000))  # 3 bytes each, so the cut at 102400 lands inside one
        [wide] = await attachments_of(http)
        response = await http.get(f"/sessions/s1/attachments/{wide['id']}/preview")
        response.content.decode("utf-8")


async def test_only_the_owner_can_read_a_file_and_only_through_its_own_session(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("a.txt", b"mine"))
        await http.post("/sessions/s2/messages", json={"text": "other"})
        [mine] = await attachments_of(http)
        for path, headers in [
            (f"/sessions/s1/attachments/{mine['id']}", BOB),
            (f"/sessions/s1/attachments/{mine['id']}/preview", BOB),
            (f"/sessions/s2/attachments/{mine['id']}", None),
            ("/sessions/s1/attachments/nope", None),
        ]:
            response = await http.get(path, headers=headers)
            assert (response.status_code, response.json()) == (404, {"error": "not found"})


async def test_deleting_the_session_deletes_its_files(db):
    async with serving(db, hello()) as (http, _):
        await upload(http, file("a.txt", b"mine"))
        [mine] = await attachments_of(http)
        await http.delete("/sessions/s1")
        assert (await http.get(f"/sessions/s1/attachments/{mine['id']}")).status_code == 404


async def test_a_body_larger_than_the_attachments_can_make_is_refused_unread(db):
    # one 1000-byte file makes a body of at most ~1.4 KB of base64, plus 64 KB for the rest
    async with serving(db, hello(), max_attachments=1, max_attachment_bytes=1000) as (http, _):
        big = {"text": "x" * 100_000}
        response = await http.post("/sessions/s1/messages", json=big)
        assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})

        async def chunks():
            for _ in range(10):
                yield b" " * 10_000

        response = await http.post("/sessions/s1/messages", content=chunks())  # no Content-Length to go by
        assert response.status_code == 413
        assert (await http.post("/sessions/s1/messages", json={"text": "fine"})).status_code == 200
````

Expected: 覆盖：模型拿到文件、历史只列出元数据且没有字节、只有文件的消息、10 种畸形请求体都是 400 且不开出 Session、被引擎拒绝的文件（太多、类型不对、假 PNG、非 UTF-8）得到 400 和原因、下载与原文件逐字节一致且头部正确（含中文文件名）、预览内联且长文本被截断、**在字符中间截断时不留半个字符**（用 3 字节的 `€`，因为 2 字节的 `é` 在 102400 处刚好整除，抓不到这个问题）、归属与会话检查（别的用户、别的 Session、不存在的附件都是 404）、删除 Session 后文件 404、请求体上限（有 `Content-Length` 和没有的分块两种）。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_server_attachments.py
```

Expected: `19 failed, 3 passed`（那 3 条是本来就应该得到 400 的畸形请求体）。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`：

````diff
@@ -1,11 +1,14 @@
 import argparse
 import asyncio
+import base64
+import binascii
 import html
 import json
 import logging
 import os
 from contextlib import aclosing
 from dataclasses import asdict
+from urllib.parse import quote

 import uvicorn
 from sse_starlette import EventSourceResponse
@@ -14,6 +17,7 @@ from starlette.requests import Request
 from starlette.responses import HTMLResponse, JSONResponse, Response
 from starlette.routing import Route

+from .attachments import Attachment, AttachmentNotFound, InvalidAttachment
 from .catalog import UnknownServer
 from .cli import DB_PATH, ROOT
 from .engine import (
@@ -39,6 +43,10 @@ class BadRequest(Exception):
     pass


+class BodyTooLarge(Exception):
+    pass
+
+
 # What a caller is told about a mistake of theirs; `None` means the exception's own text is safe to show.
 # A WrongUser looks like a missing Session, so a stranger learns nothing about it.
 _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
@@ -51,6 +59,9 @@ _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
     NothingToResume: (409, "nothing to resume"),
     InvalidAnswer: (400, None),
     BadRequest: (400, None),
+    BodyTooLarge: (413, "the body is too large"),
+    InvalidAttachment: (400, None),  # its text is ours
+    AttachmentNotFound: (404, "not found"),
     SessionNotFound: (404, "not found"),
     InvalidCursor: (400, "invalid cursor"),
     UnknownServer: (404, "no such OAuth server"),
@@ -67,9 +78,23 @@ def _refuse(err: Exception) -> Response:
     return _error(status, message or str(err))


-async def _json_body(request: Request, *, optional: bool = False) -> dict:
-    # shortcut: the whole body is read with no size limit, so the gateway in front must cap it; cap it here if the server is ever exposed directly.
-    raw = await request.body()
+async def _read(request: Request, limit: int) -> bytes:
+    try:
+        if int(request.headers.get("content-length") or 0) > limit:
+            raise BodyTooLarge
+    except ValueError:
+        raise BadRequest("invalid Content-Length") from None
+    chunks, size = [], 0
+    async for chunk in request.stream():  # a body without a Content-Length is counted as it comes
+        size += len(chunk)
+        if size > limit:
+            raise BodyTooLarge
+        chunks.append(chunk)
+    return b"".join(chunks)
+
+
+async def _json_body(request: Request, limit: int, *, optional: bool = False) -> dict:
+    raw = await _read(request, limit)
     if optional and not raw:
         return {}
     try:
@@ -133,8 +158,31 @@ def _guarded(handler):
     return wrapper


+def _files(items) -> list[Attachment]:
+    if not isinstance(items, list):
+        raise BadRequest("attachments must be a list")
+    files = []
+    for item in items:
+        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("data"), str):
+            raise BadRequest("each attachment needs a name and base64 data")
+        try:
+            files.append(Attachment(item["name"], base64.b64decode(item["data"], validate=True)))
+        except binascii.Error:
+            raise BadRequest(f"attachment {item['name']} is not valid base64") from None
+    return files
+
+
+def _content_disposition(kind: str, name: str) -> str:
+    return f"{kind}; filename*=UTF-8''{quote(name)}"
+
+
+PREVIEW_TEXT_BYTES = 100 * 1024
+
+
 def create_app(engine: Engine) -> Starlette:
     """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does."""
+    # What the most files a message may carry come to in base64, plus room for the rest of the JSON.
+    body_limit = engine.max_attachments * engine.max_attachment_bytes * 4 // 3 + 64 * 1024

     async def health(request: Request) -> Response:
         return JSONResponse({"status": "ok"})
@@ -161,6 +209,24 @@ def create_app(engine: Engine) -> Starlette:
         await engine.interrupt(request.path_params["session_id"], user_id=user_id)
         return Response(status_code=204)

+    @_guarded
+    async def download(request: Request, user_id: str) -> Response:
+        params = request.path_params
+        stored = await engine.attachment(params["session_id"], params["attachment_id"], user_id=user_id)
+        headers = {"Content-Disposition": _content_disposition("attachment", stored.name), "X-Content-Type-Options": "nosniff"}
+        return Response(stored.data, media_type=stored.mime, headers=headers)
+
+    @_guarded
+    async def preview(request: Request, user_id: str) -> Response:
+        params = request.path_params
+        stored = await engine.attachment(params["session_id"], params["attachment_id"], user_id=user_id)
+        data = stored.data
+        cut = stored.mime == "text/plain" and len(data) > PREVIEW_TEXT_BYTES
+        if cut:  # dropping a character the cut may have split
+            data = data[:PREVIEW_TEXT_BYTES].decode("utf-8", "ignore").encode()
+        headers = {"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "X-Preview-Truncated": str(cut).lower()}
+        return Response(data, media_type=stored.mime, headers=headers)
+
     @_guarded
     async def history(request: Request, user_id: str) -> Response:
         session_id = request.path_params["session_id"]
@@ -181,10 +247,14 @@ def create_app(engine: Engine) -> Starlette:

     @_guarded
     async def send(request: Request, user_id: str) -> Response:
-        text = (await _json_body(request)).get("text")
-        if not isinstance(text, str) or not text.strip():
-            raise BadRequest("text must be a non-empty string")
-        return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id))
+        body = await _json_body(request, body_limit)
+        text = body.get("text", "")
+        if not isinstance(text, str):
+            raise BadRequest("text must be a string")
+        files = _files(body.get("attachments", []))
+        if not text.strip() and not files:
+            raise BadRequest("text or attachments are required")
+        return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id, attachments=files))

     @_guarded
     async def resume(request: Request, user_id: str) -> Response:
@@ -192,14 +262,14 @@ def create_app(engine: Engine) -> Starlette:

     @_guarded
     async def reply(request: Request, user_id: str) -> Response:
-        answer = (await _json_body(request)).get("answer")
+        answer = (await _json_body(request, body_limit)).get("answer")
         if not isinstance(answer, dict):
             raise BadRequest("answer must be a JSON object")
         return await _sse(engine.reply(request.path_params["session_id"], answer, user_id=user_id))

     @_guarded
     async def cancel_form(request: Request, user_id: str) -> Response:
-        message = (await _json_body(request, optional=True)).get("message")
+        message = (await _json_body(request, body_limit, optional=True)).get("message")
         if message is not None and not isinstance(message, str):
             raise BadRequest("message must be a string")
         return await _sse(engine.cancel(request.path_params["session_id"], message, user_id=user_id))
@@ -218,7 +288,7 @@ def create_app(engine: Engine) -> Starlette:

     @_guarded
     async def complete(request: Request, user_id: str) -> Response:
-        callback_url = (await _json_body(request)).get("callback_url")
+        callback_url = (await _json_body(request, body_limit)).get("callback_url")
         if not isinstance(callback_url, str) or not callback_url:
             raise BadRequest("callback_url must be a non-empty string")
         await engine.mcp_complete(user_id, request.path_params["name"], callback_url)
@@ -245,6 +315,8 @@ def create_app(engine: Engine) -> Starlette:
             Route("/sessions/{session_id}", delete_session, methods=["DELETE"]),
             Route("/sessions/{session_id}/interrupt", interrupt, methods=["POST"]),
             Route("/sessions/{session_id}/messages", history, methods=["GET"]),
+            Route("/sessions/{session_id}/attachments/{attachment_id}", download, methods=["GET"]),
+            Route("/sessions/{session_id}/attachments/{attachment_id}/preview", preview, methods=["GET"]),
             Route("/sessions/{session_id}/messages", send, methods=["POST"]),
             Route("/sessions/{session_id}/resume", resume, methods=["POST"]),
             Route("/sessions/{session_id}/form/reply", reply, methods=["POST"]),
````

- [ ] **Step 4: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_server_attachments.py | Select-Object -Last 1 }
uv run pytest -q
```

Expected: `22 passed`，连续 3 次稳定；全量 `422 passed, 1 skipped`。

---

## Task 7: 文档与真实回归

**Files:**

- Modify: `README.md`、`CONTEXT.md`、`.scratch/langgraph-engine/TODO.md`
- Delete: `.scratch/langgraph-engine/plans/07-decisions.md`（已并入本计划）

**Interfaces:** 无代码改动。

**Checks:**

- 全量 `uv run pytest -q`
- `git diff --check`、BOM 检查

- [ ] **Step 1: README、CONTEXT.md、TODO**

README 新增"Session 与附件"一节（引擎接口、归属、回填、中断语义、删除、附件规则），HTTP 一节补上新路由、`run.interrupted`、错误码 413、请求体上限；CONTEXT.md 新增术语**附件**和**中断**；TODO 去掉这两项：

`README.md`：

````diff
@@ -24,9 +24,19 @@ uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络

 护栏（`Engine.open` 的参数）：`max_steps`（默认 50）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）、`tool_timeout`（默认 120 秒，单个工具调用的上限，超时得到 `Tool failed: TimeoutError`）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。

+## Session 与附件
+
+`Engine` 在数据库里登记每个 Session（`sessions` 表：归属、标题、创建与最近使用的时间），对话本身仍在检查点里。
+
+- `create_session(user_id=)` 返回一个新的、归属该用户的空 Session id（uuid）。直接向一个新 id `send` 也会登记它，标题取第一条消息的前 80 个字符（只有附件时取第一个文件名）。两个用户同时向同一个新 id 发消息，只有一个成功，另一个得到 `WrongUser`。
+- `list_sessions(user_id=, limit=20, cursor=None)` 按最近使用倒序分页，返回 `SessionPage(sessions, next_cursor)`，`SessionInfo` 带 `running`；游标不合法得到 `InvalidCursor`。启动时会把登记表出现之前就存在的 Session 补进去（创建时间用最后一个检查点的时间；从来没有归属的旧 Session 要等有人向它发消息才出现）。
+- `interrupt(session_id, user_id=)` 取消进行中的 Run，等它结束，返回是否真有 Run 在跑。订阅者的流以 `RunInterrupted` 结束。它留下的状态与进程被杀时相同：有未完成的工具调用时可以 `resume`，直接发新消息则放弃它们。待答 Form 不算进行中的 Run，仍然用 `cancel`。
+- `delete_session(session_id, user_id=)` 删除对话、所有 Subagent 的对话、附件和登记。Run 进行中得到 `SessionBusy`，不存在得到 `SessionNotFound`。删除后这个 id 对任何人都是空闲的。
+- `send(..., attachments=[Attachment(name, data)])` 让消息带文件。允许图片（png、jpg、jpeg、webp、gif，按文件头校验）和 UTF-8 文本（txt、md、json、csv、log、yaml、ts、tsx、js、jsx、py、go、java）；名字会去掉目录；默认每条消息最多 5 个、每个最多 5MB（`Engine.open(max_attachments=, max_attachment_bytes=)`）。不合格得到 `InvalidAttachment`，并且什么都不会存。字节存在 `attachments` 表里，对话里的消息只带引用（`additional_kwargs["attachments"]`：`id`、`name`、`mime`、`size`）。每次调模型时才把文件读出来：文本内联进消息，图片以 data URL 给模型，所以检查点不会带着 base64。`attachment(session_id, attachment_id, user_id=)` 读回文件。Subagent 看不到附件。
+
 ## 用户、Skill 与 MCP

-引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。`session_id` 同样只能含这些字符，因为 Subagent 的线程 id 是 `{session_id}:{subagent_id}`，带 `:` 的 session id 会让别的用户碰到它；不合法的得到 `InvalidSessionId`。Session 在第一次 `send` 时绑定用户，别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。
+引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。`session_id` 同样只能含这些字符，因为 Subagent 的线程 id 是 `{session_id}:{subagent_id}`，带 `:` 的 session id 会让别的用户碰到它；不合法的得到 `InvalidSessionId`。Session 归属第一个登记它的用户（`create_session` 或第一次 `send`），别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。

 `Engine.open(..., root=目录)` 按下面的结构读取（CLI 用环境变量 `LG_ROOT`，默认 `./agent-data`），每次 `send` / `reply` / `cancel` / `resume` 开始前重新读一次，改了文件下一个 Run 就生效。同名时个人优先。

@@ -68,17 +78,23 @@ agent-data/

 ## HTTP 服务

-`uv run lgagent serve` 把 Engine 暴露成 HTTP + SSE（`src/lgagent/server.py`）。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS、不限请求体大小**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。
+`uv run lgagent serve` 把 Engine 暴露成 HTTP + SSE（`src/lgagent/server.py`）。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。

 | 请求 | 作用 |
 |---|---|
 | `GET /health` | 健康检查，不需要用户 |
-| `POST /sessions/{id}/messages` `{"text": "..."}` | 发消息，响应是这个 Run 的 SSE 流 |
+| `POST /sessions` | 创建一个空 Session，201 `{"session_id": ...}` |
+| `GET /sessions?limit=20&cursor=` | `{"sessions": [{"id", "title", "created_at", "updated_at", "running"}], "next_cursor": 游标或 null}`，最近使用的在前 |
+| `DELETE /sessions/{id}` | 删除 Session（对话、Subagent、附件），204；Run 进行中是 409 |
+| `POST /sessions/{id}/messages` `{"text": "...", "attachments": [{"name", "data": base64}]}` | 发消息，响应是这个 Run 的 SSE 流；`text` 和 `attachments` 至少要有一个 |
+| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流以 `run.interrupted` 结束 |
 | `POST /sessions/{id}/form/reply` `{"answer": {...}}` | 回答待答 Form，响应是接着跑的 SSE 流 |
 | `POST /sessions/{id}/form/cancel` `{"message": "..."}`（可省略） | 取消待答 Form，响应同上 |
 | `POST /sessions/{id}/resume` | 续跑被打断的 Run，响应同上 |
 | `GET /sessions/{id}/events` | 从头接上正在进行的 Run（断线重连用）；没有 Run 时只有一条 `run.done` |
-| `GET /sessions/{id}/messages` | `{"messages": [...], "form": 待答 Form 或 null, "interrupted": bool}` |
+| `GET /sessions/{id}/messages` | `{"messages": [...], "form": 待答 Form 或 null, "interrupted": bool}`；带文件的用户消息有 `attachments: [{id, name, mime, size}]`，没有文件内容 |
+| `GET /sessions/{id}/attachments/{attachment_id}` | 下载原文件 |
+| `GET /sessions/{id}/attachments/{attachment_id}/preview` | 内联预览；文本最多 100KB，`X-Preview-Truncated` 说明是否被截断 |
 | `GET /sessions/{id}/subagents/{subagent_id}/messages` | 某个 Subagent 的完整过程 |
 | `GET /mcp` | `{"servers": [{"name", "personal", "oauth", "status"}]}` |
 | `POST /mcp/{name}/authorize` | `{"url": 授权地址或 null}`，null 表示已授权 |
@@ -86,10 +102,11 @@ agent-data/
 | `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
 | `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |

-SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args}`、`tool.result {id, name, content, status}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}` 或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。
+SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args}`、`tool.result {id, name, content, status}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}`、`run.interrupted {}`（被中断）或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。

-错误：401 缺 `X-User-Id`；400 id、请求体或答案不合法；404 不是你的 Session（与不存在的响应相同，不透露它存在）或没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。
+错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应相同，不透露它存在）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB，不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。

 - 客户端断开不会取消 Run，用 `GET events` 接回；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
 - OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
+- 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
 - 命令行里不能把 Session 命名为 `serve`。
````

`CONTEXT.md`：

````diff
@@ -27,6 +27,14 @@ _避免_：question（那是创建 Form 的工具名）、popup
 **待答 Form**：
 已创建、尚未被回答或取消的 Form。Run 因它而暂停，进程重启后仍然有效。

+**附件**：
+随某条用户消息一起提交的文件（图片或文本类），只属于该消息所在的 Session，随 Session 一起删除。模型每次读到这条消息时才看到文件内容。
+_避免_：上传文件、file
+
+**中断**：
+用户主动停掉进行中的 Run。留下的状态与进程被杀时相同，可以续跑，或被下一条消息放弃。待答 Form 不算进行中的 Run，用取消它来结束。
+_避免_：取消（那是对 Form 说的）、abort
+
 **Subagent**：
 由 Agent 为完成某项任务而启动的下级 Agent，在隔离的全新上下文中运行，只收到任务描述，不能提问、不能再启动 Subagent。
 _避免_：child agent、worker
````

`.scratch/langgraph-engine/TODO.md`：

````diff
@@ -3,9 +3,7 @@
 Not started, no plan yet.

 - OpenCode event mapping（HTTP 层的事件格式集中在 `src/lgagent/wire.py`，换格式只改它）
-- HTTP：中断 Run、`POST /sessions`、Session 列表与删除、附件（已定设计，见 plans/07-decisions.md）
 - Idempotency keys for resume
-- Session list and metadata
 - 沙箱执行 Skill 里的脚本
 - 空闲回收 MCP 连接（用户很多时）
 - Skill 与 MCP 的上传管理接口
````

再删除 `07-decisions.md`：

```powershell
git rm -f .scratch/langgraph-engine/plans/07-decisions.md
```

Expected: README 的路由表、事件表、错误码与 `server.py`、`wire.py` 一致；术语与 CONTEXT.md 的"避免"列表没有冲突。

- [ ] **Step 2: 全量测试与卫生检查**

```powershell
uv run pytest -q
git add -N .; git diff --check
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md'),pathlib.Path('CONTEXT.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
```

Expected: `422 passed, 1 skipped`；`git diff --check` 无输出；BOM 列表是 `[]`。

- [ ] **Step 3: 真实回归（真实 `lgagent serve` + 真实模型）**

脚本放在仓库之外（`%TEMP%\opencode\`），用完删除。它起真实的 `lgagent.exe serve`，依次验证：创建 Session、带一个文本文件和一张纯红 PNG 的消息、历史里的附件元数据、下载与预览、**不带文件的后续消息里模型仍然读得到文件**、两种非法文件被拒绝且不开出 Session、模型正在写长文时真实中断、中断后 Session 立即可用、分页、删除后文件 404、重启后列表还在。

````python
import asyncio
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import httpx

WORK = Path(r"C:\Users\daneding\AppData\Local\Temp\opencode\real7")
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)


def png(r, g, b):
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data))

    raw = b"".join(b"\x00" + bytes([r, g, b]) * 32 for _ in range(32))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def events(text):
    return [json.loads(l.removeprefix("data:")) for l in text.splitlines() if l.startswith("data:")]


def said(evts):
    return "".join(e["data"]["text"] for e in evts if e["type"] == "text.delta")


def file(name, data):
    return {"name": name, "data": base64.b64encode(data).decode()}


def start(port):
    exe = Path(sys.executable).parent / "lgagent.exe"
    return subprocess.Popen(
        [str(exe), "serve", "--port", str(port)], cwd=WORK, env={**os.environ, "PYTHONUNBUFFERED": "1"},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


async def wait_ready(http):
    for _ in range(100):
        try:
            if (await http.get("/health")).status_code == 200:
                return
        except httpx.HTTPError:
            await asyncio.sleep(0.2)
    raise SystemExit("server did not start")


async def main():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = start(port)
    base = f"http://127.0.0.1:{port}"
    alice = {"X-User-Id": "alice"}
    try:
        async with httpx.AsyncClient(base_url=base, headers=alice, timeout=120) as http:
            await wait_ready(http)
            session = (await http.post("/sessions")).json()["session_id"]
            print("1. created:", session, "| list:", (await http.get("/sessions")).json()["sessions"][0]["title"] == "")
            body = {"text": "What single color is the image? One word.",
                    "attachments": [file("notes.txt", b"The secret word is PINEAPPLE."), file("red.png", png(255, 0, 0))]}
            r = await http.post(f"/sessions/{session}/messages", json=body)
            print("2. answer:", repr(said(events(r.text))), "| ends:", events(r.text)[-1]["type"])
            history = (await http.get(f"/sessions/{session}/messages")).json()["messages"]
            files = history[0]["attachments"]
            print("3. attachments:", [(f["name"], f["mime"], f["size"]) for f in files])
            dl = await http.get(f"/sessions/{session}/attachments/{files[0]['id']}")
            print("   download:", dl.status_code, dl.content, dl.headers["content-disposition"])
            pv = await http.get(f"/sessions/{session}/attachments/{files[1]['id']}/preview")
            print("   preview:", pv.status_code, pv.headers["content-type"], pv.content[:8] == b"\x89PNG\r\n\x1a\n")
            r = await http.post(f"/sessions/{session}/messages", json={"text": "Which word is in notes.txt? One word."})
            print("4. follow-up without files:", repr(said(events(r.text))))
            print("   title:", (await http.get("/sessions")).json()["sessions"][0]["title"][:40])
            for bad, label in [([file("a.exe", b"MZ")], "exe"), ([file("a.png", b"nope")], "fake png")]:
                r = await http.post("/sessions/x1/messages", json={"text": "hi", "attachments": bad})
                print(f"   refused {label}:", r.status_code, r.json())

            # a real interrupt while the model is writing
            seen_text = False
            async with http.stream("POST", "/sessions/s-story/messages", json={"text": "Write a 600 word story about a fox."}) as response:
                lines = []
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    evt = json.loads(line.removeprefix("data:"))
                    lines.append(evt["type"])
                    if evt["type"] == "text.delta" and not seen_text:
                        seen_text = True
                        interrupt = await http.post("/sessions/s-story/interrupt")
                        print("5. interrupt:", interrupt.status_code)
            print("   stream ended with:", lines[-1], "| running:", [s["running"] for s in (await http.get("/sessions")).json()["sessions"] if s["id"] == "s-story"])
            r = await http.post("/sessions/s-story/messages", json={"text": "Never mind. Say OK."})
            print("   session usable after:", repr(said(events(r.text))))

            listed = (await http.get("/sessions", params={"limit": 2})).json()
            print("6. page of 2:", [s["id"] for s in listed["sessions"]], "| more:", listed["next_cursor"] is not None)
            print("   delete:", (await http.delete(f"/sessions/{session}")).status_code, "| file now:", (await http.get(f"/sessions/{session}/attachments/{files[0]['id']}")).status_code)
            kept = [s["id"] for s in (await http.get("/sessions")).json()["sessions"]]
            print("   left:", kept)

        proc.terminate()
        proc.wait(20)
        proc = start(port)
        async with httpx.AsyncClient(base_url=base, headers=alice, timeout=60) as http:
            await wait_ready(http)
            print("7. after restart:", [s["id"] for s in (await http.get("/sessions")).json()["sessions"]] == kept)
    finally:
        if proc.poll() is None:
            proc.kill()


asyncio.run(main())
````

```powershell
$env:DMXAPI_API_KEY = "..."   # 已设置则跳过
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
uv run python $env:TEMP\opencode\p7_real.py
```

Expected（模型的措辞会不同）：

1. 创建返回 id，列表里它的标题为空。
2. 问"图片是什么颜色"得到 `Red`，以 `run.done` 结束。
3. 历史里两个附件 `notes.txt`（`text/plain`，29 字节）、`red.png`（`image/png`）；下载得到原内容，头里是 `filename*=UTF-8''notes.txt`；预览是 PNG。
4. 后续消息问文本里的词，得到 `PINEAPPLE`；列表里标题是第一条消息的前 80 个字符。`a.exe` 和假 PNG 得到 400 和原因。
5. 模型开始输出后 `POST .../interrupt` 得到 204，那条流以 `run.interrupted` 结束，`running` 是 `False`，随后同一个 Session 能正常回答。
6. `limit=2` 的一页是最近的两个 Session，`next_cursor` 为空（只有两个）；`DELETE` 得到 204，之后文件 404，列表只剩另一个。
7. 重启后列表与重启前一致。

用完清理：`Remove-Item -Recurse -Force $env:TEMP\opencode\real7, $env:TEMP\opencode\p7_real.py, $env:TEMP\opencode\plan07`。

注意：模型被问到"读文本里的词并同时认图片颜色"这种合成问题时偶尔会答错（原型里 4 次有 1 次答成 "white"），而单独问颜色（直接调模型 5 次、经引擎 3 次）都答对；内容块的拼装由测试逐字断言，所以这是模型的不稳定，不是引擎的问题。脚本里把两个问题分开问。

---

## 自检

- 四项能力各有任务：中断 → Task 2 + 5；创建 → Task 1 + 5；列表与删除 → Task 1、3 + 5；附件 → Task 4 + 6。设计决定都对应：登记表与回填 → Task 1；中断语义、删除语义 → Task 2、3；附件的类型、限制、存放和只留引用 → Task 4（并有扫描检查点的用例）；下载与预览 → Task 6。
- 评审时要特别看的两点：`_run` 里"检查 → 校验 → 登记 → 忙则拒绝 → 注册"的顺序（Task 1、4），以及 `delete_session` 占槽位与"最后才删登记行"（Task 3）。
- 每个任务都是"测试 → 红灯 → 实现 → 绿灯"，数字来自原型的实际运行：T1 16（全量 340+1 跳过）、T2 7、T3 8、T4 28（全量 383+1）、T5 14 失败 → 67、T6 19 失败/3 通过 → 22、全量最终 422+1 跳过。
- 原型在一次性分支 `proto-07` 上做完，计划里的代码和 diff 都是从它生成的；分支和标签在呈现计划之前已回滚删除，工作区只剩这份计划（并删去 `07-decisions.md` 的计划）。

## 已知限制（有意不做）

- 没有 Session 搜索和归档；没有每个用户的 Session 数量上限（`POST /sessions` 可以被刷）。
- 没有附件配额：`attachments` 表和检查点在同一个 SQLite 文件里，每条消息最多 5 × 5MB，库会变大。
- 文本附件整个内联进提示，5MB 的文本会超出模型上下文，那个 Run 以 `run.error` 结束；没有截断。
- Subagent 看不到附件。
- 登记表的 `created_at` 对回填的旧 Session 是最后一个检查点的时间；从没有过归属的旧 Session 不会出现在列表里。
- `running` 与中断都只在本进程内有效（Engine 的既有限制：Run 登记表在内存里）。
- 引擎正在关闭时取消的 Run 与中断不同：不会变成 `RunInterrupted`，订阅者的流只是结束。
- 模型对"同时读文本文件和认图片"这类合成问题偶尔答错（见 Task 7）。

---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。上面各任务里的代码以实际仓库为准。

1. **中断的竞态**（`engine.py`）：`_run` 里 `create_task` 之后、任务第一步还没跑时被 `cancel()`，`_drive` 的 `finally` 不会执行，`_runs` 里残留条目，Session 永久忙、订阅者挂起。`interrupt` 在等任务结束后，如果这个 Run 仍登记着，就自己弹出它并 `finish(RunInterrupted)`。同时 `_drive` 的 `finally` 里把 `run.finish` 放进内层 `finally`，`touch` 被取消也不会跳过它。用例把 `_check_user` 换成不让出控制权的版本，保证中断恰好落在这个窗口里，修复前稳定失败。
2. **非 ASCII 的 base64 不再得到 500**（`server.py`）：`b64decode(..., validate=True)` 对 `"é"` 抛的是普通 `ValueError`，不是 `binascii.Error`；现在捕获 `ValueError`。
3. **`limit` 极长不再得到 500**：必须是 ASCII 数字且不超过 9 位，否则 400。
4. **孤立代理字符的文件名被 `check()` 拒绝**（`attachments.py`）：JSON 能带 `"\ud800.txt"`，但数据库写不进去，原来会在 `build()` 里抛 `UnicodeEncodeError`，让被拒的首条消息开出一个 Session。现在得到 `InvalidAttachment("an attachment name must be valid text")`，不开出 Session。
5. **只有文件的消息，标题用去掉目录的文件名**：抽出 `clean_name()`，`check()` 和标题共用。`../../x.txt` 的标题是 `x.txt`。
6. **`?cursor=`（空）当作第一页**：HTTP 层的宽容；引擎层"空串是非法游标"不变。
7. **小接口用小上限**：回答 Form、取消 Form、粘贴回调地址的请求体上限是 64KB（`SMALL_BODY`），只有发消息用按附件算出的上限。
8. **回填逐个 Session 容错**：读不出来的检查点只记一条 warning 并跳过，不再让 `Engine.open` 整体失败。
9. **整理**：import 顺序（`engine.py` 的 `datetime`、`graph.py` 的 `.attachments`）；`_run` 的参数 `check` 改名为 `precheck`，不再遮蔽导入的 `check`。

新增的测试 12 个：`test_interrupt.py` 1 个、`test_attachments.py` 2 个（含 1 个参数化用例）、`test_sessions.py` 1 个、`test_server_sessions.py` 3 个（含 2 个参数化用例）、`test_server_attachments.py` 2 个（含 1 个参数化用例）、`test_server.py` 3 个（参数化）。每个新测试都先看到失败再改实现。

**补充的已知限制（有意不修）：**

- `POST .../interrupt` 对不存在的 id 返回 204、对别人的 Session 返回 404，会暴露 Session 是否存在。`GET .../messages` 从 06 起就是同样的情况；两者要一起加存在性检查，留到下一批（已在计划 08 处理）。
- 文本附件放在 `<attachment name="...">` 标签里，附件内容写 `</attachment>` 能提前闭合标签（prompt 注入层面的软问题）。
- 大请求体按约 4 倍占内存（原始字节、拼接、`json.loads`、base64 解码同时存在），并发时没有总量上限；`check()` 在事件循环里同步解码文本。
- 从没有归属的旧 Session 不会被回填，每次启动都要重新读它的检查点。
- 历史里的图片每次调模型都整份读出再 base64，长对话会越来越重。
- 判断性意见：`delete_session` 和 `_backfill` 直接写检查点表的 SQL、`reference()` 返回 dict 且三处按键名读、`_CALLER_ERRORS` 与 `_REFUSALS` 每个新异常要登记两处、`_run` 里 `title is not None` 隐含"允许创建 Session"。
