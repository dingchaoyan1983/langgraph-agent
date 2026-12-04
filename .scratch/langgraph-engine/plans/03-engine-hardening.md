# 03: 引擎加固：步数上限、超时、事件类型、日志

**Goal:** 让引擎在模型陷入死循环、调用卡住、异常无人订阅时都能收场并留下线索，并把 Subagent 的自定义事件定义成明确的类型，作为对外接口的约定。

**Architecture:** 不改变现有结构，只加护栏：
- `Engine.open` 新增 `max_steps`（LangGraph `recursion_limit`，同时作用于主图和 Subagent 子图）、`run_timeout`（整个 Run 的上限）、`subagent_timeout`（单个 Subagent 的上限）。
- 达到步数上限时，主 Run 抛 `GraphRecursionError` 给订阅者；Subagent 达到上限或超时时，被 `task` 节点捕获，变成 `status="error"` 的工具结果，父 Run 继续。
- Run 超时会取消并抛 `TimeoutError`，Session 锁由 `finally` 释放。
- 真实模型调用带请求超时和重试上限。
- 新增 `lgagent/events.py`：事件名常量、`TaskEvent` 类型和 `task_event` 构造函数，`graph.py` 和 `cli.py` 都用它。
- 用标准库 `logging` 记录 Run 和 Subagent 的失败。
- CLI 遇到步数上限或超时时只打印一行，不再崩溃。

**Tech Stack:** 与前两份计划相同。

**Spec:** 2026-12-04 会话中对内核稳定性的评估与原型验证（见下）。

**Ticket:** 无独立 ticket。

**Global Constraints:**

- 术语沿用 `CONTEXT.md`；Subagent 一律叫 `subagent`。
- 默认值：`max_steps=50`（约 25 轮“模型加工具”）、`run_timeout=600` 秒、`subagent_timeout=120` 秒、模型请求超时 60 秒（环境变量 `LG_MODEL_TIMEOUT` 可改）、重试 2 次。
- 不改变事件的线上格式：`custom` 事件仍是 `{"event": ..., "id": ...}` 字典，名字不变；只是把字符串集中到 `events.py`。
- 达到步数上限的主 Run 会留下没有结果的工具调用，因此 `interrupted()` 为真。`send` 会放弃它们；`resume` 会再给一轮完整的步数预算，是否继续由调用方决定。
- 范围外（不做）：HTTP/SSE 层、OpenCode 事件映射、事件缓冲上限、续跑的幂等键、部分完成的并行 Subagent 的精确处理。

**已验证的事实（原型，已还原）：**

- 修改前：模型一直返回 `add` 工具调用，60 秒内发出 1199 次模型调用仍不停，也不报错。
- 修改后：同样的死循环，默认 `max_steps=50` 时发出 25 次模型调用、0.2 秒内以 `GraphRecursionError` 结束。
- `asyncio.timeout` 抛出的 `TimeoutError` 的字符串是空的，所以错误消息要写成 `str(err) or type(err).__name__`；`bool(err)` 恒为真，不能写成 `err or ...`。
- `ChatOpenAI` 的 `timeout` 参数对应属性 `request_timeout`，`max_retries` 同名。
- 真实模型（DMX API）回归：并行 Subagent、Form 暂停与取消、重启恢复、并发锁都通过，`messages` 流只有 `agent` 的块。

**Checks:** 每个任务用 `uv run pytest <相关文件>`；最后跑 `uv run pytest`。

所有命令在 `C:\Users\daneding\projects\langgraph-poc` 下执行。仓库里的文件是 CRLF，使用编辑工具做“替换”，它会保留行尾。基线是 `uv run pytest` 40 passed。

---

## Task 1: 步数上限

**Files:**

- Modify: `src/lgagent/graph.py`
- Modify: `src/lgagent/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: 计划 01、02 的 `Engine`、`build_graph`、`FakeModel`、`is_subagent`。
- Produces:
  - `build_graph(model, checkpointer, *, max_steps: int)`
  - `Engine.open(db_path, model, *, max_steps: int = 50)`；`Engine.__init__(graph, saver, max_steps)`
  - `Engine._config(self, session_id)` 变为实例方法，带 `recursion_limit`
  - 主 Run 达到上限时订阅者收到 `langgraph.errors.GraphRecursionError`；Subagent 达到上限时 `task` 节点返回 `Subagent failed: ...` 的错误工具结果

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_engine.py` 里把

```python
from langchain_core.messages import HumanMessage, ToolMessage
```

换成

```python
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
```

并在文件末尾追加：

```python
async def test_a_runaway_tool_loop_stops_at_the_step_limit(db):
    count = 0

    def respond(messages):
        nonlocal count
        count += 1
        return calls((f"c{count}", "add", {"a": 1, "b": 1}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        with pytest.raises(GraphRecursionError):
            await drain(engine.send("s1", "go"))
    assert count <= 10


async def test_a_runaway_subagent_stops_at_the_step_limit_and_the_run_continues(db):
    def respond(messages):
        if is_subagent(messages):
            return calls((f"w{len(messages)}", "add", {"a": 1, "b": 1}))
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content[:15]}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), max_steps=10) as engine:
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed"
```

Expected: 两个新用例失败：`TypeError: Engine.open() got an unexpected keyword argument 'max_steps'`。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: 新增的两个用例红，其余通过。

- [ ] **Step 3: 改 `graph.py`**

把

```python
def build_graph(model: BaseChatModel, checkpointer):
```

换成

```python
def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int):
```

把

```python
                {"configurable": {"thread_id": thread}},
```

换成

```python
                {"configurable": {"thread_id": thread}, "recursion_limit": max_steps},
```

Expected: 两处替换命中。

- [ ] **Step 4: 改 `engine.py`**

把

```python
    def __init__(self, graph, saver):
        self._graph = graph
        self._saver = saver
```

换成

```python
    def __init__(self, graph, saver, max_steps: int):
        self._graph = graph
        self._saver = saver
        self._max_steps = max_steps
```

把

```python
    async def open(cls, db_path: str, model: BaseChatModel) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            engine = cls(build_graph(model, saver), saver)
```

换成

```python
    async def open(cls, db_path: str, model: BaseChatModel, *, max_steps: int = 50) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            engine = cls(build_graph(model, saver, max_steps=max_steps), saver, max_steps)
```

把

```python
    @staticmethod
    def _config(session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}
```

换成

```python
    def _config(self, session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}
```

Expected: 三处替换命中。

- [ ] **Step 5: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
uv run pytest -q
```

Expected: engine 22 passed；全量 42 passed。

---

## Task 2: 超时

**Files:**

- Modify: `src/lgagent/graph.py`
- Modify: `src/lgagent/engine.py`
- Modify: `src/lgagent/models.py`
- Modify: `tests/fakes.py`
- Create: `tests/test_models.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 1 的 `build_graph`、`Engine.open`、`Engine.__init__`。
- Produces:
  - `FakeModel.agent_delay: float = 0`：主 Agent 的模型调用前先 `await asyncio.sleep(...)`
  - `build_graph(model, checkpointer, *, max_steps, subagent_timeout: float)`
  - `Engine.open(db_path, model, *, max_steps=50, run_timeout=600.0, subagent_timeout=120.0)`；`Engine.__init__(graph, saver, max_steps, run_timeout)`
  - Run 超时：订阅者收到 `TimeoutError`，Session 锁被释放
  - Subagent 超时：`Subagent failed: TimeoutError` 的错误工具结果，父 Run 继续
  - `make_model()` 带 `timeout`（默认 60 秒，`LG_MODEL_TIMEOUT` 可改）和 `max_retries=2`

**Checks:**

- `uv run pytest tests/test_engine.py tests/test_models.py`

- [ ] **Step 1: 写失败的行为测试**

在 `tests/test_engine.py` 末尾追加：

```python
async def test_a_slow_subagent_times_out_into_an_error_tool_result(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("late")
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    model = FakeModel(respond=respond, subagent_delay=5)
    async with Engine.open(db, model, subagent_timeout=0.2) as engine:
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed: TimeoutError"


async def test_a_stuck_run_times_out_and_releases_the_session(db):
    model = FakeModel(respond=lambda m: ai("x"), agent_delay=5)
    async with Engine.open(db, model, run_timeout=0.2) as engine:
        with pytest.raises(TimeoutError):
            await drain(engine.send("s1", "go"))
        with pytest.raises(TimeoutError):  # the session is free again: this fails by timing out, not with SessionBusy
            await drain(engine.send("s1", "again"))
```

`tests/test_models.py`:

```python
from lgagent.models import make_model


def test_make_model_sets_a_request_timeout_and_a_retry_cap(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    model = make_model()
    assert model.request_timeout == 60
    assert model.max_retries == 2
```

Expected: 超时用例失败：`TypeError: Engine.open() got an unexpected keyword argument 'subagent_timeout'` 与 `'run_timeout'`；模型用例失败：`assert None == 60`。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py tests/test_models.py
```

Expected: 三个新用例红，其余通过。

- [ ] **Step 3: 改 `tests/fakes.py`**

把

```python
    subagent_delay: float = 0
```

换成

```python
    subagent_delay: float = 0
    agent_delay: float = 0
```

把

```python
        if self.subagent_delay and is_subagent(messages):
            await asyncio.sleep(self.subagent_delay)
```

换成

```python
        delay = self.subagent_delay if is_subagent(messages) else self.agent_delay
        if delay:
            await asyncio.sleep(delay)
```

Expected: 两处替换命中。

- [ ] **Step 4: 改 `graph.py`**

把

```python
import json
```

换成

```python
import asyncio
import json
```

把

```python
def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int):
```

换成

```python
def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_timeout: float):
```

把整段

```python
        result = None
        try:
            async for mode, chunk in subagent.astream(
                {"messages": [HumanMessage(spec.prompt)]},
                {"configurable": {"thread_id": thread}, "recursion_limit": max_steps},
                stream_mode=["messages", "updates"],
            ):
                if mode == "messages":
                    message, meta = chunk
                    if meta.get("langgraph_node") == "subagent" and message.text:
                        write({"event": "task.delta", "id": call["id"], "text": message.text})
                elif "subagent" in chunk:
                    result = chunk["subagent"]["messages"][-1]
                    for tool_call in result.tool_calls:
                        write({"event": "task.tool_call", "id": call["id"], "name": tool_call["name"], "args": tool_call["args"]})
                elif "tools" in chunk:
                    for message in chunk["tools"]["messages"]:
                        write({"event": "task.tool_result", "id": call["id"], "name": message.name, "content": message.content})
            if result is None:
                raise RuntimeError("Subagent produced no answer")
        except Exception as err:
            write({"event": "task.failed", "id": call["id"]})
            return _tool_message(call, f"Subagent failed: {err}", error=True)
```

换成

```python
        result = None
        try:
            async with asyncio.timeout(subagent_timeout):
                async for mode, chunk in subagent.astream(
                    {"messages": [HumanMessage(spec.prompt)]},
                    {"configurable": {"thread_id": thread}, "recursion_limit": max_steps},
                    stream_mode=["messages", "updates"],
                ):
                    if mode == "messages":
                        message, meta = chunk
                        if meta.get("langgraph_node") == "subagent" and message.text:
                            write({"event": "task.delta", "id": call["id"], "text": message.text})
                    elif "subagent" in chunk:
                        result = chunk["subagent"]["messages"][-1]
                        for tool_call in result.tool_calls:
                            write({"event": "task.tool_call", "id": call["id"], "name": tool_call["name"], "args": tool_call["args"]})
                    elif "tools" in chunk:
                        for message in chunk["tools"]["messages"]:
                            write({"event": "task.tool_result", "id": call["id"], "name": message.name, "content": message.content})
            if result is None:
                raise RuntimeError("Subagent produced no answer")
        except Exception as err:
            write({"event": "task.failed", "id": call["id"]})
            return _tool_message(call, f"Subagent failed: {str(err) or type(err).__name__}", error=True)
```

Expected: 三处替换命中。`TimeoutError` 的字符串是空的，所以回退到类型名。

- [ ] **Step 5: 改 `engine.py`**

把

```python
    def __init__(self, graph, saver, max_steps: int):
        self._graph = graph
        self._saver = saver
        self._max_steps = max_steps
```

换成

```python
    def __init__(self, graph, saver, max_steps: int, run_timeout: float):
        self._graph = graph
        self._saver = saver
        self._max_steps = max_steps
        self._run_timeout = run_timeout
```

把

```python
    async def open(cls, db_path: str, model: BaseChatModel, *, max_steps: int = 50) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            engine = cls(build_graph(model, saver, max_steps=max_steps), saver, max_steps)
```

换成

```python
    async def open(
        cls,
        db_path: str,
        model: BaseChatModel,
        *,
        max_steps: int = 50,
        run_timeout: float = 600.0,
        subagent_timeout: float = 120.0,
    ) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout)
            engine = cls(graph, saver, max_steps, run_timeout)
```

把

```python
            graph_input = await build()
            # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
            async for mode, chunk in self._graph.astream(
                graph_input,
                self._config(session_id),
                stream_mode=["messages", "updates", "custom"],
                durability="sync",
            ):
                # `messages` is the Agent's reply only; Subagent progress arrives as `custom` events and tool results via `updates`.
                if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                    continue
                await run.publish((mode, chunk))
```

换成

```python
            async with asyncio.timeout(self._run_timeout):
                graph_input = await build()
                # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                async for mode, chunk in self._graph.astream(
                    graph_input,
                    self._config(session_id),
                    stream_mode=["messages", "updates", "custom"],
                    durability="sync",
                ):
                    # `messages` is the Agent's reply only; Subagent progress arrives as `custom` events and tool results via `updates`.
                    if mode == "messages" and chunk[1].get("langgraph_node") != "agent":
                        continue
                    await run.publish((mode, chunk))
```

Expected: 三处替换命中。`TimeoutError` 是 `Exception`，被原有的 `except Exception` 捕获并传给订阅者，`finally` 照常释放 Session。

- [ ] **Step 6: 改 `models.py`**

把

```python
        api_key=api_key,
        streaming=True,
    )
```

换成

```python
        api_key=api_key,
        streaming=True,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )
```

Expected: 替换命中。

- [ ] **Step 7: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py tests/test_models.py
uv run pytest -q
1..5 | ForEach-Object { uv run pytest -q tests/test_engine.py | Select-Object -Last 1 }
```

Expected: engine 24 passed、models 1 passed；全量 45 passed；重复 5 次每次约 3 到 4 秒，没有卡住。

---

## Task 3: 事件类型与常量

**Files:**

- Create: `src/lgagent/events.py`
- Modify: `src/lgagent/graph.py`
- Modify: `src/lgagent/cli.py`
- Test: `tests/test_events.py`

**Interfaces:**

- Consumes: Task 2 之后的 `graph.py`（`task` 节点里的 `write({...})`）和 `cli.py`（`TASK_LIFECYCLE`、`describe`）。
- Produces:
  - 常量 `TASK_STARTED`、`TASK_DELTA`、`TASK_TOOL_CALL`、`TASK_TOOL_RESULT`、`TASK_FINISHED`、`TASK_FAILED`，值依次为 `"task.started"` 等
  - `TASK_LIFECYCLE: set[str]`：`{TASK_STARTED, TASK_FINISHED, TASK_FAILED}`
  - `TaskEvent`（`TypedDict`，`total=False`）与 `task_event(event, subagent_id, **fields) -> TaskEvent`
  - 线上格式不变

**Checks:**

- `uv run pytest tests/test_events.py tests/test_cli.py tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_events.py`:

```python
import pytest

from lgagent.events import TASK_DELTA, TASK_LIFECYCLE, task_event


def test_task_event_carries_the_event_name_and_the_subagent_id():
    assert task_event(TASK_DELTA, "t1", text="hi") == {"event": "task.delta", "id": "t1", "text": "hi"}


@pytest.mark.parametrize("event", ["task.started", "task.finished", "task.failed"])
def test_lifecycle_events_are_the_ones_shown_by_default(event):
    assert event in TASK_LIFECYCLE
```

Expected: 因 `lgagent.events` 不存在而失败。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_events.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.events'`。

- [ ] **Step 3: 写 `events.py`**

`src/lgagent/events.py`:

```python
"""Custom events a Run publishes while a Subagent works. Every one carries the Subagent id."""

from typing import TypedDict

TASK_STARTED = "task.started"
TASK_DELTA = "task.delta"
TASK_TOOL_CALL = "task.tool_call"
TASK_TOOL_RESULT = "task.tool_result"
TASK_FINISHED = "task.finished"
TASK_FAILED = "task.failed"

TASK_LIFECYCLE = {TASK_STARTED, TASK_FINISHED, TASK_FAILED}


class TaskEvent(TypedDict, total=False):
    event: str
    id: str
    description: str  # task.started
    text: str  # task.delta
    name: str  # task.tool_call, task.tool_result
    args: dict  # task.tool_call
    content: str  # task.tool_result


def task_event(event: str, subagent_id: str, **fields) -> TaskEvent:
    return {"event": event, "id": subagent_id, **fields}
```

Expected: 文件已保存。

- [ ] **Step 4: 让 `graph.py` 使用它**

把

```python
from .subagent import build_subagent, subagent_thread
```

换成

```python
from .events import (
    TASK_DELTA,
    TASK_FAILED,
    TASK_FINISHED,
    TASK_STARTED,
    TASK_TOOL_CALL,
    TASK_TOOL_RESULT,
    task_event,
)
from .subagent import build_subagent, subagent_thread
```

把

```python
        write({"event": "task.started", "id": call["id"], "description": spec.description})
```

换成

```python
        write(task_event(TASK_STARTED, call["id"], description=spec.description))
```

把

```python
                            write({"event": "task.delta", "id": call["id"], "text": message.text})
```

换成

```python
                            write(task_event(TASK_DELTA, call["id"], text=message.text))
```

把

```python
                            write({"event": "task.tool_call", "id": call["id"], "name": tool_call["name"], "args": tool_call["args"]})
```

换成

```python
                            write(task_event(TASK_TOOL_CALL, call["id"], name=tool_call["name"], args=tool_call["args"]))
```

把

```python
                            write({"event": "task.tool_result", "id": call["id"], "name": message.name, "content": message.content})
```

换成

```python
                            write(task_event(TASK_TOOL_RESULT, call["id"], name=message.name, content=message.content))
```

把

```python
            write({"event": "task.failed", "id": call["id"]})
```

换成

```python
            write(task_event(TASK_FAILED, call["id"]))
```

把

```python
        write({"event": "task.finished", "id": call["id"]})
```

换成

```python
        write(task_event(TASK_FINISHED, call["id"]))
```

Expected: 七处替换命中。

- [ ] **Step 5: 让 `cli.py` 使用它**

把

```python
from .engine import Engine, NothingToResume
from .forms import FormField, InvalidAnswer
from .models import make_model
```

换成

```python
from . import events
from .engine import Engine, NothingToResume
from .events import TASK_LIFECYCLE
from .forms import FormField, InvalidAnswer
from .models import make_model
```

把

```python
DB_PATH = "sessions.db"
TASK_LIFECYCLE = {"task.started", "task.finished", "task.failed"}
```

换成

```python
DB_PATH = "sessions.db"
```

把

```python
        case "task.tool_call":
```

换成

```python
        case events.TASK_TOOL_CALL:
```

把

```python
        case "task.tool_result":
```

换成

```python
        case events.TASK_TOOL_RESULT:
```

Expected: 四处替换命中。`case events.TASK_TOOL_CALL:` 带点号，是值模式，不会被当成捕获变量。

- [ ] **Step 6: 运行测试确认绿**

```powershell
uv run pytest tests/test_events.py tests/test_cli.py tests/test_engine.py
uv run pytest -q
```

Expected: events 4 passed；全量 49 passed。既有的 engine 与 cli 用例用的仍是字符串字面量，它们同时证明了线上格式没有变。

---

## Task 4: 日志

**Files:**

- Modify: `src/lgagent/engine.py`
- Modify: `src/lgagent/graph.py`
- Modify: `src/lgagent/cli.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 2、3 之后的 `engine.py`、`graph.py`。
- Produces:
  - `logging.getLogger("lgagent.engine")`：Run 失败时记 `error`，信息为 `run failed: session=<id>`，带异常信息
  - `logging.getLogger("lgagent.graph")`：Subagent 失败时记 `warning`，信息为 `subagent <id> failed`，带异常信息
  - CLI 启动时 `logging.basicConfig(level=logging.WARNING)`

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

在 `tests/test_engine.py` 末尾追加：

```python
async def test_a_failed_run_is_logged(db, caplog):
    def respond(messages):
        raise RuntimeError("model down")

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        with pytest.raises(RuntimeError):
            await drain(engine.send("s1", "go"))
    assert any("run failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_failed_subagent_is_logged(db, caplog):
    def respond(messages):
        if is_subagent(messages):
            raise RuntimeError("boom")
        if isinstance(messages[-1], ToolMessage):
            return ai("handled")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go"))
    assert any("subagent t1 failed" in r.getMessage() and r.exc_info for r in caplog.records)
```

Expected: 两个用例失败：没有任何日志记录。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: 新增的两个用例红，其余通过。

- [ ] **Step 3: 改 `engine.py`**

把

```python
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
```

换成

```python
import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
```

把

```python
from .subagent import subagent_thread
```

换成

```python
from .subagent import subagent_thread

logger = logging.getLogger(__name__)
```

把

```python
        except Exception as err:
            error = err
```

换成

```python
        except Exception as err:
            error = err
            # The error also reaches subscribers, but a Run nobody follows would otherwise fail silently.
            logger.error("run failed: session=%s", session_id, exc_info=err)
```

Expected: 三处替换命中。

- [ ] **Step 4: 改 `graph.py`**

把

```python
import asyncio
import json
```

换成

```python
import asyncio
import json
import logging
```

把

```python
from .tools import TOOLS, TOOLS_BY_NAME, AskForm, Task
```

换成

```python
from .tools import TOOLS, TOOLS_BY_NAME, AskForm, Task

logger = logging.getLogger(__name__)
```

把

```python
        except Exception as err:
            write(task_event(TASK_FAILED, call["id"]))
```

换成

```python
        except Exception as err:
            logger.warning("subagent %s failed", call["id"], exc_info=err)
            write(task_event(TASK_FAILED, call["id"]))
```

Expected: 三处替换命中。

- [ ] **Step 5: 改 `cli.py`**

把

```python
import asyncio
import sys
```

换成

```python
import asyncio
import logging
import sys
```

把

```python
def run() -> None:
    asyncio.run(
```

换成

```python
def run() -> None:
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(
```

Expected: 两处替换命中。

- [ ] **Step 6: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
uv run pytest -q
```

Expected: engine 26 passed；全量 51 passed。

---

## Task 5: CLI 不因上限崩溃；README 记录事件约定

**Files:**

- Modify: `src/lgagent/cli.py`
- Modify: `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**

- Consumes: Task 1、2 抛出的 `GraphRecursionError`、`TimeoutError`。
- Produces: `cli.show` 遇到这两种异常时打印 `! run stopped: <类型名>` 并继续会话；README 的“引擎事件流”约定。

**Checks:**

- `uv run pytest tests/test_cli.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_cli.py` 里把

```python
import pytest

from lgagent.cli import describe, parse_value
```

换成

```python
import pytest
from langgraph.errors import GraphRecursionError

from lgagent.cli import describe, parse_value, show
```

并在文件末尾追加：

```python
@pytest.mark.parametrize("error", [TimeoutError(), GraphRecursionError("limit")])
async def test_show_reports_a_run_that_hit_a_limit_instead_of_crashing(error, capsys):
    async def stream():
        raise error
        yield

    await show(stream(), watch=False)
    assert f"! run stopped: {type(error).__name__}" in capsys.readouterr().out
```

Expected: 两个新用例失败：异常直接抛出。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_cli.py
```

Expected: 新增的两个用例红。

- [ ] **Step 3: 改 `cli.py`**

把

```python
import sys

from . import events
```

换成

```python
import sys

from langgraph.errors import GraphRecursionError

from . import events
```

把

```python
async def show(stream, watch: bool) -> None:
    async for mode, chunk in stream:
        render(mode, chunk, watch)
    print()
```

换成

```python
async def show(stream, watch: bool) -> None:
    try:
        async for mode, chunk in stream:
            render(mode, chunk, watch)
    except (TimeoutError, GraphRecursionError) as err:
        print(f"\n! run stopped: {type(err).__name__}")
    print()
```

Expected: 两处替换命中。

- [ ] **Step 4: 改 README**

把

```
可选环境变量：`LG_MODEL`（默认 `deepseek-v4.1-flash-1017`）、`LG_BASE_URL`（默认 `https://www.dmxapi.cn/v1`）。
```

换成

````
可选环境变量：`LG_MODEL`（默认 `deepseek-v4.1-flash-1017`）、`LG_BASE_URL`（默认 `https://www.dmxapi.cn/v1`）、`LG_MODEL_TIMEOUT`（模型请求超时秒数，默认 60）。

## 引擎事件流（约定）

`Engine.send / reply / cancel / resume / subscribe` 产出 `(mode, chunk)`：

- `("messages", (消息块, meta))`：只有 Agent 的回复 token，`meta["langgraph_node"] == "agent"`。
- `("updates", {节点名: 更新})`：节点完成时的状态更新，工具调用和工具结果在这里；Form 暂停时是 `{"__interrupt__": (...)}`。
- `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。

护栏（`Engine.open` 的参数）：`max_steps`（默认 50）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。
````

Expected: 替换命中。

- [ ] **Step 5: 运行测试确认绿**

```powershell
uv run pytest tests/test_cli.py
uv run pytest -q
```

Expected: cli 14 passed；全量 53 passed。浏览器验证跳过：只有终端 CLI。

---

## Task 6: 全量验证与真实模型回归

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

Expected: 53 passed（forms 8、engine 26、cli 14、events 4、models 1）。

- [ ] **Step 2: 死循环验证（不需要真实 key）**

`C:\Users\daneding\AppData\Local\Temp\opencode\c_check.py`:

```python
import asyncio, sys, time, os, tempfile
sys.path.insert(0, r"C:\Users\daneding\projects\langgraph-poc\tests")
from fakes import FakeModel, calls
from lgagent.engine import Engine

n = 0
def respond(m):
    global n
    n += 1
    return calls(("c" + str(n), "add", {"a": 1, "b": 1}))

async def main():
    db = os.path.join(tempfile.mkdtemp(), "x.db")
    async with Engine.open(db, FakeModel(respond=respond)) as e:
        t = time.time()
        try:
            async def go():
                return [i async for i in e.send("s", "go")]
            await asyncio.wait_for(go(), 60)
        except BaseException as err:
            print("ended:", type(err).__name__, str(err)[:60])
        print("model calls:", n, "seconds: %.1f" % (time.time() - t))

asyncio.run(main())
```

```powershell
uv run python -u C:\Users\daneding\AppData\Local\Temp\opencode\c_check.py
```

Expected: 打印 `ended: GraphRecursionError ...`，`model calls: 25`，耗时不到 2 秒（修改前是 60 秒内 1199 次且不停）。日志里会有一条 `run failed: session=s` 的错误记录。

- [ ] **Step 3: 真实模型回归（需要 `DMXAPI_API_KEY`，没有就跳过并说明）**

```powershell
$d = "C:\Users\daneding\AppData\Local\Temp\opencode\cli"; New-Item -ItemType Directory -Force $d | Out-Null; Set-Location $d
Remove-Item "$d\sessions.db*" -ErrorAction SilentlyContinue
$env:PYTHONIOENCODING = "utf-8"
"Call the Task tool twice in the same step. Subagent 1: use the add tool to compute 12+30. Subagent 2: use the add tool to compute 7+8. Then tell me both results.`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent reg
```

Expected: 出现两条 `[task.started ...]`、两条 `[task.finished ...]`，随后 Agent 的回复包含 42 和 15；没有 `! run stopped`。

- [ ] **Step 4: 清理并确认工作区**

```powershell
Set-Location C:\Users\daneding\projects\langgraph-poc
Remove-Item -Recurse -Force "C:\Users\daneding\AppData\Local\Temp\opencode\cli", "C:\Users\daneding\AppData\Local\Temp\opencode\c_check.py" -ErrorAction SilentlyContinue
git status --short
```

Expected: 只有本计划涉及的文件（`src/lgagent/{engine,graph,cli,models,events}.py`、`tests/{fakes,test_engine,test_cli,test_events,test_models}.py`、`README.md`），没有数据库文件。


## 修订记录（评审后）

评审后做了三处小修，计划正文中的相应代码以实际仓库为准：

1. 去掉 `tests/test_models.py` 开头的 BOM。
2. `FormPending`、`NoPendingForm`、`NothingToResume`、`InvalidAnswer` 是调用方的错误，不再记成 `run failed`（引擎里的 `_CALLER_ERRORS`），并补了一条测试。
3. 放弃未完成工具调用时的提示改为中性的 "Interrupted before it finished; the result is unknown."。

已知限制（有意不修）：

- 触顶或超时后，停在 `tools` 阶段时 `interrupted()` 为真，`/resume` 会重新获得完整的 `max_steps`；停在 `agent` 阶段则无法 `resume`。
- 每个 Subagent 各有自己的 `max_steps` 预算，总量只由 `run_timeout` 兜底。
- Subagent 的错误原文同时进入日志和返回给模型的错误工具结果，可能带出 API 响应内容。
- 三个限额在 `Engine.open` 与 `build_graph` 间逐层透传。