# 02: Run 后台执行与中断恢复

**Goal:** 让 Run 不再依赖读流的一方（刷新或断开连接不再取消 Run），并让被杀掉的进程留下的“未完成 Run”可以被发现、续跑或放弃。

**Architecture:** `Engine` 为每个 Session 保存一个后台 `asyncio.Task`（`_Run`），`astream` 在任务里跑，事件缓冲在 `_Run` 里，任意多个订阅者可以从 Run 开头起跟随；订阅者离开只是取消订阅，不再取消 Run。`Engine.subscribe(session_id)` 让刷新后的客户端重新接入进行中的 Run。每一步用 `durability="sync"` 落盘，所以进程被杀后 checkpoint 是干净的。“未完成的 Run”的判定：最后一条 AI 消息里有没有结果的工具调用，且不是在等 Form。处理方式有两种：`send` 时自动放弃（给悬空的工具调用补上 `status="error"` 的“已中断”工具结果，让对话保持合法）；或者按需调用 `resume` 用 `astream(None, ...)` 续跑（Subagent 从头重跑，先清掉它们残留的 thread）。

**Tech Stack:** 与计划 01 相同：Python 3.12、`langgraph` 1.2、`langgraph-checkpoint-sqlite`、`pytest` + `pytest-asyncio`。

**Spec:** 2026-12-04 会话中的结论与已验证的原型（见 Global Constraints 与“已验证的事实”）。

**Ticket:** 无独立 ticket。

**Global Constraints:**

- 术语沿用 `CONTEXT.md`；Subagent 命名一律用 `subagent`，不要用 `worker`。
- 订阅者离开不得取消 Run。`Engine.open` 退出（进程结束）时才取消所有 Run。
- 同一 Session 一次一个 Run 的规则不变：已有 Run 在进行时，`send` / `reply` / `cancel` / `resume` 抛 `SessionBusy`。
- `subscribe` 只跟随“当前进行中的 Run”，从该 Run 的第一个事件起重放；没有进行中的 Run 时什么也不产出。不做跨 Run 的历史重放，历史用 `messages` 与 `subagent_messages` 补。
- 待答 Form 不算“未完成的 Run”：有待答 Form 时 `interrupted` 为假，`resume` 抛 `NothingToResume`。
- 启动时**不**自动续跑，只在会话被加载时由调用方决定（避免一启动就触发大量模型调用）。
- 续跑会让进行到一半的 Subagent 从头重跑；工具若有副作用会被重复执行，现在唯一的工具 `add` 是纯函数。真实工具上线前要先确保幂等。
- 续跑后同一个 id 的 `task.started` 等事件会再发一遍，订阅方要按 id 去重。
- 范围外（不做）：HTTP/SSE 层、多进程共享锁、Run 中途打断、Subagent 从中途继续。

**已验证的事实（原型，已还原，不在仓库里）：**

- LangGraph 默认异步落盘：进程被杀时最后一步的状态可能没写入，`aget_state` 看到的是错位的状态，且 `aupdate_state` 会从更早的 checkpoint 分叉，丢掉已发出的 AI 消息。加上 `durability="sync"` 后，被杀时的 checkpoint 是 `next=('task','task')`，状态干净。
- 被杀后对同一个 thread 调用 `astream(None, config)` 可以接着完成，Subagent 从头重跑。
- 被杀后补上工具结果再发新消息：`aupdate_state(..., as_node="tools")` 之后消息顺序合法，下一轮 `agent` 只运行一次。
- 真实模型（DMX API）硬杀进程后：`interrupted` 为真；`resume` 完成并回复 42 与 15；`send` 放弃后补出两条 `error` 工具结果，对话继续正常回复。
- `as_node="tools"` 依赖图里有一个叫 `tools` 的节点（`graph.py`）；改名要同步。

**Checks:** 每个任务用 `uv run pytest tests/test_engine.py`；最后一个任务跑 `uv run pytest`。无类型检查器。

所有命令在 `C:\Users\daneding\projects\langgraph-poc` 下执行。仓库里的文件是 CRLF，使用编辑工具做“替换”，它会保留行尾。

---

## Task 1: Run 后台执行与 `subscribe`

**Files:**

- Modify: `src/lgagent/engine.py`（整体覆盖）
- Modify: `tests/fakes.py`（新增 `subagent_delay`）
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: 计划 01 的 `Engine`、`FakeModel`、`two_tasks` 风格的 Subagent 场景。
- Produces:
  - `FakeModel.subagent_delay: float = 0`：Subagent 的模型调用前先 `await asyncio.sleep(...)`。
  - `Engine.subscribe(session_id) -> AsyncIterator[tuple]`：跟随进行中的 Run，从其开头重放；没有 Run 时无产出。
  - `Engine.send` / `reply` / `cancel` 的返回值语义不变，但读流者离开后 Run 继续。
  - `Engine.open` 退出时取消仍在进行的 Run（内部 `_shutdown`）。
  - 内部类 `_Run`（`publish` / `finish` / `follow`）。

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 给 FakeModel 加 `subagent_delay`**

在 `tests/fakes.py` 里把

```python
from collections.abc import Callable
```

换成

```python
import asyncio
from collections.abc import Callable
```

把

```python
    seen: list[list[BaseMessage]] = []
```

换成

```python
    seen: list[list[BaseMessage]] = []
    subagent_delay: float = 0
```

把

```python
    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(
```

换成

```python
    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.subagent_delay and is_subagent(messages):
            await asyncio.sleep(self.subagent_delay)
        return self._generate(
```

Expected: 三处替换都命中；`uv run pytest -q` 仍是 34 passed。

- [ ] **Step 2: 写失败的行为测试**

在 `tests/test_engine.py` 里把

```python
        await first.aclose()
        await drain(engine.send("s1", "c"))  # the lock is released once the first Run is closed
```

换成

```python
        await drain(first)
        await drain(engine.send("s1", "c"))  # the lock is released once the Run ends
```

并在文件末尾追加：

```python
def two_tasks_model(delay=0.0):
    def respond(messages):
        if is_subagent(messages):
            return ai("done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all " + ",".join(m.content for m in messages if isinstance(m, ToolMessage)))
        return calls(
            ("t1", "Task", {"description": "one", "prompt": "alpha"}),
            ("t2", "Task", {"description": "two", "prompt": "beta"}),
        )

    return FakeModel(respond=respond, subagent_delay=delay)


async def test_a_run_survives_its_subscriber_leaving(db):
    async with Engine.open(db, two_tasks_model(delay=0.2)) as engine:
        stream = engine.send("s1", "go")
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()
        items = await drain(engine.subscribe("s1"))  # a new subscriber follows the same Run from its start
        assert [c["event"] for m, c in items if m == "custom"].count("task.started") == 2
        assert last_text(await engine.messages("s1")) == "all done,done"


async def test_subscribing_without_a_run_yields_nothing(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        assert await drain(engine.subscribe("s1")) == []
```

Expected: 新增的两个用例失败：`Engine` 没有 `subscribe`。

- [ ] **Step 3: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `test_a_run_survives_its_subscriber_leaving` 与 `test_subscribing_without_a_run_yields_nothing` 因 `AttributeError: 'Engine' object has no attribute 'subscribe'` 失败，其余通过。

- [ ] **Step 4: 用下面的完整内容覆盖 `src/lgagent/engine.py`**

```python
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .forms import FormField, validate_answer
from .graph import build_graph
from .subagent import subagent_thread


class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class _Run:
    """One in-flight Run. It buffers its events, so any number of subscribers can follow it from its start."""

    def __init__(self):
        self.items: list[tuple] = []
        self.finished = False
        self.error: Exception | None = None
        self.task: asyncio.Task | None = None
        self._changed = asyncio.Condition()

    async def publish(self, item: tuple) -> None:
        async with self._changed:
            self.items.append(item)
            self._changed.notify_all()

    async def finish(self, error: Exception | None) -> None:
        async with self._changed:
            self.finished, self.error = True, error
            self._changed.notify_all()

    async def follow(self) -> AsyncIterator[tuple]:
        seen = 0
        while True:
            async with self._changed:
                await self._changed.wait_for(lambda: len(self.items) > seen or self.finished)
                batch = self.items[seen:]
                seen += len(batch)
                done = self.finished and seen == len(self.items)
            for item in batch:
                yield item
            if done:
                if self.error:
                    raise self.error
                return


class Engine:
    def __init__(self, graph):
        self._graph = graph
        # shortcut: in-process registry, valid for a single process; use a shared lock if the engine is ever scaled out.
        self._runs: dict[str, _Run] = {}

    @classmethod
    @asynccontextmanager
    async def open(cls, db_path: str, model: BaseChatModel) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            engine = cls(build_graph(model, saver))
            try:
                yield engine
            finally:
                await engine._shutdown()

    async def _shutdown(self) -> None:
        tasks = [run.task for run in self._runs.values() if run.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _config(session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}

    async def pending_form(self, session_id: str) -> dict | None:
        state = await self._graph.aget_state(self._config(session_id))
        return next((i.value for t in state.tasks for i in t.interrupts), None)

    async def messages(self, session_id: str) -> list[BaseMessage]:
        return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

    async def subagent_messages(self, session_id: str, subagent_id: str) -> list[BaseMessage]:
        return await self.messages(subagent_thread(session_id, subagent_id))

    async def subscribe(self, session_id: str) -> AsyncIterator[tuple]:
        """Follow the Session's in-flight Run from its start; yields nothing when no Run is in flight."""
        run = self._runs.get(session_id)
        if run:
            async for item in run.follow():
                yield item

    def send(self, session_id: str, text: str) -> AsyncIterator[tuple]:
        async def build():
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)

    def reply(self, session_id: str, answer: dict) -> AsyncIterator[tuple]:
        async def build():
            form = await self._require_form(session_id)
            fields = [FormField.model_validate(f) for f in form["fields"]]
            return Command(resume={"answer": validate_answer(fields, answer)})

        return self._run(session_id, build)

    def cancel(self, session_id: str, message: str | None = None) -> AsyncIterator[tuple]:
        async def build():
            await self._require_form(session_id)
            return Command(resume={"cancelled": message or "User cancelled this question"})

        return self._run(session_id, build)

    async def _require_form(self, session_id: str) -> dict:
        form = await self.pending_form(session_id)
        if form is None:
            raise NoPendingForm(session_id)
        return form

    # The Run lives in its own task, so a subscriber leaving never cancels it.
    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
        if session_id in self._runs:
            raise SessionBusy(session_id)
        run = self._runs[session_id] = _Run()
        run.task = asyncio.create_task(self._drive(session_id, run, build))
        async for item in run.follow():
            yield item

    async def _drive(self, session_id: str, run: _Run, build: Callable[[], Awaitable[object]]) -> None:
        error = None
        try:
            graph_input = await build()
            async for mode, chunk in self._graph.astream(
                graph_input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
            ):
                # `messages` is the Agent's reply only; Subagent progress arrives as `custom` events and tool results via `updates`.
                if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                    continue
                await run.publish((mode, chunk))
        except Exception as err:
            error = err
        finally:
            self._runs.pop(session_id, None)
            await run.finish(error)
```

Expected: 文件已覆盖。`_run` 先注册 `_Run` 再创建任务，注册与 `SessionBusy` 检查之间没有 `await`，所以没有竞态；`_drive` 在 `finish` 之前就把 Session 从注册表里移除，Run 一结束马上可以发下一条消息。

- [ ] **Step 5: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
uv run pytest -q
```

Expected: engine 16 passed；全量 36 passed。

---

## Task 2: 发现未完成的 Run：放弃与续跑

**Files:**

- Modify: `src/lgagent/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 1 的 `Engine`、`_Run`、`_run`、`_drive`；计划 01 的 `subagent_thread`、`graph.py` 里名为 `"tools"` 的节点、`FakeModel`、`two_tasks_model`。
- Produces:
  - 异常 `NothingToResume`
  - `Engine.interrupted(session_id) -> bool`：没有进行中的 Run，且最后一条 AI 消息里有没有结果、也不是在等 Form 的工具调用
  - `Engine.send(...)`：发现这类悬空的工具调用时，先补上 `status="error"` 的“Interrupted: ...”工具结果，再追加用户消息
  - `Engine.resume(session_id) -> AsyncIterator[tuple]`：用 `astream(None, ...)` 续跑；没有可续的 Run 时抛 `NothingToResume`；续跑前先删除这些调用对应的 Subagent thread
  - `Engine.__init__(graph, saver)`
  - `_drive` 使用 `durability="sync"`

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

在 `tests/test_engine.py` 里把

```python
from lgagent.engine import Engine, FormPending, NoPendingForm, SessionBusy
```

换成

```python
from lgagent.engine import Engine, FormPending, NoPendingForm, NothingToResume, SessionBusy
```

并在文件末尾追加：

```python
async def start_and_stop_mid_subagents(db):
    """Leaving the Engine cancels its Runs, which is what a killed process leaves behind."""
    async with Engine.open(db, two_tasks_model(delay=5)) as engine:
        stream = engine.send("s1", "go")
        async for mode, chunk in stream:
            if mode == "custom" and chunk["event"] == "task.started":
                break
        await stream.aclose()


async def test_an_interrupted_run_is_detected_and_can_be_resumed(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, two_tasks_model()) as engine:
        assert await engine.interrupted("s1")
        await drain(engine.resume("s1"))
        assert not await engine.interrupted("s1")
        assert last_text(await engine.messages("s1")) == "all done,done"
        # the Subagent restarted from scratch, so its transcript is not duplicated
        assert [type(m).__name__ for m in await engine.subagent_messages("s1", "t1")] == ["HumanMessage", "AIMessage"]


async def test_sending_after_a_kill_abandons_the_interrupted_calls(db):
    await start_and_stop_mid_subagents(db)
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hi"))) as engine:
        await drain(engine.send("s1", "hello"))
        results = [m for m in await engine.messages("s1") if isinstance(m, ToolMessage)]
        assert [(m.status, m.content.split(":")[0]) for m in results] == [("error", "Interrupted")] * 2
        assert last_text(await engine.messages("s1")) == "hi"
        assert not await engine.interrupted("s1")


async def test_resuming_without_an_interrupted_run_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NothingToResume):
            await drain(engine.resume("s1"))
```

Expected: 收集阶段失败：`NothingToResume` 无法从 `lgagent.engine` 导入。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `ImportError: cannot import name 'NothingToResume' from 'lgagent.engine'`。

- [ ] **Step 3: 在 `engine.py` 加入发现、放弃与续跑**

把

```python
from langchain_core.messages import BaseMessage, HumanMessage
```

换成

```python
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
```

把

```python
class NoPendingForm(Exception):
    pass
```

换成

```python
class NoPendingForm(Exception):
    pass


class NothingToResume(Exception):
    pass
```

把

```python
    def __init__(self, graph):
        self._graph = graph
```

换成

```python
    def __init__(self, graph, saver):
        self._graph = graph
        self._saver = saver
```

把

```python
            engine = cls(build_graph(model, saver))
```

换成

```python
            engine = cls(build_graph(model, saver), saver)
```

把

```python
    async def subscribe(self, session_id: str) -> AsyncIterator[tuple]:
```

换成

```python
    async def _unanswered_calls(self, session_id: str) -> list[dict]:
        """Tool calls of the last AI message that have no result and are not waiting on a Form: what a killed Run leaves behind."""
        if await self.pending_form(session_id):
            return []
        messages = await self.messages(session_id)
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        return [c for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]

    async def interrupted(self, session_id: str) -> bool:
        return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

    async def _abandon(self, session_id: str) -> None:
        calls = await self._unanswered_calls(session_id)
        if calls:
            notes = [
                ToolMessage(
                    "Interrupted: the process stopped before this finished.",
                    tool_call_id=c["id"],
                    name=c["name"],
                    status="error",
                )
                for c in calls
            ]
            await self._graph.aupdate_state(self._config(session_id), {"messages": notes}, as_node="tools")

    async def subscribe(self, session_id: str) -> AsyncIterator[tuple]:
```

把

```python
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)
```

换成

```python
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            await self._abandon(session_id)
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)

    def resume(self, session_id: str) -> AsyncIterator[tuple]:
        async def build():
            calls = await self._unanswered_calls(session_id)
            if not calls:
                raise NothingToResume(session_id)
            # Subagents restart from scratch, so drop their partial transcripts first.
            for call in calls:
                await self._saver.adelete_thread(subagent_thread(session_id, call["id"]))
            return None

        return self._run(session_id, build)
```

把

```python
            graph_input = await build()
            async for mode, chunk in self._graph.astream(
                graph_input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
            ):
```

换成

```python
            graph_input = await build()
            # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
            async for mode, chunk in self._graph.astream(
                graph_input,
                self._config(session_id),
                stream_mode=["messages", "updates", "custom"],
                durability="sync",
            ):
```

Expected: 八处替换都命中。`_abandon` 运行在 Run 内部（`build` 里），所以不会和别的 `send` 竞争；`interrupted` 在有进行中的 Run 时恒为假。

- [ ] **Step 4: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
uv run pytest -q
```

Expected: engine 19 passed；全量 39 passed。这些用例证明：Engine 被关闭后（等同进程被杀）能发现未完成的 Run；`resume` 完成并且 Subagent 的 transcript 不重复；`send` 会补出两条 `error` 工具结果并正常回复；没有可续的 Run 时 `resume` 被拒绝。

- [ ] **Step 5: 多跑几次，确认没有偶发的卡住**

```powershell
1..10 | ForEach-Object { uv run pytest -q tests/test_engine.py | Select-Object -Last 1 }
```

Expected: 每次都是 `19 passed`，每次约几秒。如果某次明显变慢（几十秒），说明取消 Subagent 的睡眠没有及时生效，要先查清楚再继续。

---

## Task 3: CLI 的 `/resume` 与启动提示，README，真实模型验证

**Files:**

- Modify: `src/lgagent/cli.py`
- Modify: `README.md`
- 无测试文件：CLI 的交互部分没有单元测试，用真实模型加硬杀进程验证。浏览器验证跳过：只有终端 CLI。

**Interfaces:**

- Consumes: Task 2 的 `Engine.interrupted`、`Engine.resume`、`NothingToResume`。
- Produces:
  - 启动时若会话有未完成的 Run，打印一行提示
  - 终端命令 `/resume`

**Checks:**

- `uv run pytest tests/test_cli.py`

- [ ] **Step 1: 改 `cli.py`**

把

```python
from .engine import Engine
```

换成

```python
from .engine import Engine, NothingToResume
```

把

```python
    watch = False
    async with Engine.open(DB_PATH, make_model()) as engine:
```

换成

```python
    watch = False
    async with Engine.open(DB_PATH, make_model()) as engine:
        if await engine.interrupted(session_id):
            print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
```

把

```python
                elif command == "/trace":
                    await trace(engine, session_id, arg.strip())
```

换成

```python
                elif command == "/trace":
                    await trace(engine, session_id, arg.strip())
                elif command == "/resume":
                    try:
                        await show(engine.resume(session_id), watch)
                    except NothingToResume:
                        print("! nothing to resume")
```

Expected: 三处替换都命中。

- [ ] **Step 2: 改 README**

把

```
`/exit` 退出。
```

换成

```
`/resume` 续跑被中断的 Run（会话启动时若有未完成的 Run 会提示；直接发消息则放弃它）、`/exit` 退出。
```

Expected: README 命令说明里多了 `/resume`。

- [ ] **Step 3: 跑 CLI 测试**

```powershell
uv run pytest tests/test_cli.py
```

Expected: 12 passed。

- [ ] **Step 4: 写真实模型验证脚本（放系统临时目录，不进仓库）**

`C:\Users\daneding\AppData\Local\Temp\opencode\real_crash.py`:

```python
import asyncio
import os
import sys
import tempfile

from lgagent.engine import Engine
from lgagent.models import make_model

DB = os.path.join(tempfile.gettempdir(), "opencode", "real_crash.db")
PROMPT = (
    "Call the Task tool twice IN THE SAME STEP. Subagent 1: use the add tool to compute 12+30. "
    "Subagent 2: use the add tool to compute 7+8. Then tell me both results."
)


async def main(mode):
    async with Engine.open(DB, make_model()) as engine:
        if mode == "run":
            async for m, chunk in engine.send("s", PROMPT):
                if m == "custom" and chunk["event"] == "task.started":
                    print("task.started", chunk["id"], flush=True)
                if m == "custom" and chunk["event"] == "task.tool_call":
                    print("KILLME", flush=True)
                    await asyncio.sleep(60)
        elif mode == "inspect":
            print("interrupted:", await engine.interrupted("s"))
            print("roles:", [type(m).__name__ for m in await engine.messages("s")])
        elif mode == "resume":
            async for m, chunk in engine.resume("s"):
                if m == "custom" and chunk["event"] in ("task.started", "task.finished"):
                    print(chunk["event"], chunk["id"][:12])
            print("interrupted:", await engine.interrupted("s"))
            print("final:", (await engine.messages("s"))[-1].text.replace("\n", " ")[:150])
        elif mode == "abandon":
            async for _ in engine.send("s", "Never mind. Just say hello in one short sentence."):
                pass
            msgs = await engine.messages("s")
            print("tool results:", [(m.status, m.content[:25]) for m in msgs if type(m).__name__ == "ToolMessage"])
            print("final:", msgs[-1].text.replace("\n", " ")[:150])


asyncio.run(main(sys.argv[1]))
```

Expected: 文件已保存。

- [ ] **Step 5: 用真实模型硬杀进程再恢复（需要 `DMXAPI_API_KEY`，没有就跳过并说明）**

```powershell
$d = "C:\Users\daneding\AppData\Local\Temp\opencode"; $py = "C:\Users\daneding\projects\langgraph-poc\.venv\Scripts\python.exe"; $env:PYTHONIOENCODING = "utf-8"
Get-ChildItem "$d\real_crash.db*","$d\real_base.db*" -ErrorAction SilentlyContinue | Remove-Item
$psi = New-Object System.Diagnostics.ProcessStartInfo($py, "$d\real_crash.py run"); $psi.RedirectStandardOutput = $true; $psi.UseShellExecute = $false
$p = [System.Diagnostics.Process]::Start($psi)
while (-not $p.HasExited) { $line = $p.StandardOutput.ReadLine(); if ($line -eq $null) { break }; $line; if ($line -eq "KILLME") { Stop-Process -Id $p.Id -Force; "-- killed"; break } }
Get-ChildItem "$d\real_crash.db*" | ForEach-Object { Copy-Item $_.FullName ($_.FullName -replace 'real_crash\.db','real_base.db') -Force }
"=== inspect"; & $py "$d\real_crash.py" inspect
"=== resume";  & $py "$d\real_crash.py" resume
Get-ChildItem "$d\real_crash.db*" | Remove-Item; Get-ChildItem "$d\real_base.db*" | ForEach-Object { Copy-Item $_.FullName ($_.FullName -replace 'real_base\.db','real_crash.db') }
"=== abandon"; & $py "$d\real_crash.py" abandon
```

Expected:

- 杀进程前打印两条 `task.started` 和 `KILLME`。
- `inspect`：`interrupted: True`，`roles: ['HumanMessage', 'AIMessage']`。
- `resume`：打印两条 `task.started`、两条 `task.finished`，随后 `interrupted: False`，`final:` 的回复里包含 42 和 15。
- `abandon`：`tool results:` 是两条 `('error', 'Interrupted: the process ')`，`final:` 是对 “say hello” 的正常回复。

---

## Task 4: 全量验证

**Files:**

- 无新增文件。

**Interfaces:**

- Consumes: 全部前序任务。

**Checks:**

- `uv run pytest`

- [ ] **Step 1: 跑全量测试**

```powershell
uv run pytest
```

Expected: 39 passed（forms 8 + engine 19 + cli 12）。

- [ ] **Step 2: 用 CLI 手动验证提示与命令（需要 `DMXAPI_API_KEY`，没有就跳过并说明）**

接着 Task 3 的杀进程场景，把验证库当作 CLI 的数据库：

```powershell
$d = "C:\Users\daneding\AppData\Local\Temp\opencode"; New-Item -ItemType Directory -Force "$d\cli" | Out-Null; Set-Location "$d\cli"
Get-ChildItem "$d\real_base.db*" | ForEach-Object { Copy-Item $_.FullName ($_.FullName -replace 'real_base\.db','cli\sessions.db') -Force }
"/resume`n/resume`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent s
```

Expected: 先打印 `! The last run was interrupted. /resume continues it; ...`；第一个 `/resume` 续跑并回复包含 42 和 15；第二个 `/resume` 打印 `! nothing to resume`。

- [ ] **Step 3: 清理并确认工作区**

```powershell
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\Temp\opencode\cli", "$env:LOCALAPPDATA\Temp\opencode\real_*" -ErrorAction SilentlyContinue
git status --short
```

Expected: 只有本计划涉及的文件（`src/lgagent/engine.py`、`src/lgagent/cli.py`、`tests/fakes.py`、`tests/test_engine.py`、`README.md`），没有数据库文件。

---

## 修订记录（首轮代码审查后）

1. **`Engine._shutdown`**：取消任务后，对每个 Run 再调用一次 `finish`。任务若在第一步之前就被取消，它自己的 `finally` 不会执行，订阅者会永远等下去。新增测试 `test_closing_the_engine_ends_every_subscriber`（引擎用例变为 20 个，全量 40 个）。
2. **`_Run.items`** 补上 `shortcut:` 注释：Run 会缓冲所有事件（含 token 块），直到结束。
3. **已知限制（不修）**：
   - 并行 Subagent 部分完成时被杀：已完成的那个结果还没写进 state，`send` 会把它也标成“已中断”，`resume` 会删掉它的 Subagent thread（LangGraph 缓存的结果仍会交回，只是 `/trace` 看不到它的过程）。
   - 被取消的 Run 对订阅者表现为正常结束，分不清是取消。
   - 订阅者都离开后，后台 Run 的异常存在 `run.error` 里没人读；`interrupted()` 会把它当作“被中断”，可以 `/resume` 重试。
   - `resume` 对非 `Task` 的调用也会执行 `adelete_thread`，无害。