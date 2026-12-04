# 01: LangGraph 版 Agent 引擎 PoC

**Goal:** 用 Python LangGraph 实现 bv-agent 里由 OpenCode SDK 承担的 Agent 引擎，支持三个能力：回复消息、通过 Form 向用户提问并暂停等待、并行启动 Subagent 并收齐结果后继续。

**Architecture:** 一个 LangGraph 图（`agent` 节点循环调用模型）。模型发出的每个工具调用由路由函数用 `Send` 分发到对应节点：`tools`（普通工具）、`task`（在隔离的新上下文里跑一个 Subagent 子图，过程以带 id 的 `custom` 事件流出，并存入它自己的 thread）、`ask_form`（调用 `interrupt()` 暂停）。同一步里所有 `Send` 节点并行执行，全部完成后回到 `agent`。图用 `AsyncSqliteSaver` 持久化，`thread_id` 即 Session id。`Engine` 是图外面的薄封装：负责 Session 级一次一个 Run、待答 Form 的查询、答案校验、`Command(resume=...)` 恢复。对外直接吐 LangGraph 原生的 `stream_mode=["messages","updates","custom"]` 流。一个交互式 CLI 驱动整个流程。

**Tech Stack:** Python 3.12（由 `uv` 管理）、`langgraph` 1.2、`langgraph-checkpoint-sqlite`、`langchain-openai`、`pydantic` 2、`pytest` + `pytest-asyncio`。

**Spec:** `CONTEXT.md`（术语）与 2026-12-04 grilling 会话中确认的决定（见 Global Constraints）。

**Ticket:** 无独立 ticket，需求即上述会话。

**Global Constraints:**

- 范围只有引擎加 CLI：不做 HTTP/SSE、Workspace、Skill 同步、MCP OAuth、鉴权。
- Subagent：阻塞式并行 fan-out/join（用 `Send`）；隔离的新上下文，只收到任务描述；深度为 1（Subagent 不能再启动 Subagent）；不能发起 Form；工具只有演示用的 `add`；它的最终 AI 消息就是返回给父 Agent 的结果。不做后台 Subagent。
- Subagent 可观察：id 即 `Task` 工具调用 id；它的每一步（文本、工具调用、工具结果）以带 id 的 `custom` 事件实时流出，供订阅方按 id 过滤；每个 Subagent 在自己的 thread（`"{session_id}:{subagent_id}"`）里持久化，之后可按 id 回看完整过程。Subagent 的输出不混进用户可见的回复流，CLI 默认只显示生命周期事件。
- Form：字段类型限于 `string / number / integer / boolean / multiselect`，带 `options` 与 `custom`；答案用 pydantic 严格校验，非法答案被拒绝，Form 保持待答；取消则作为工具失败结果交回模型。底层用 `interrupt()` + `Command(resume=...)`。
- 同一 Session 同时只有一个 Run；有待答 Form 时不接受新的用户消息。
- 持久化用 SQLite checkpointer，进程重启后待答 Form 仍可答复。
- 模型：沿用 DMX API（OpenAI 兼容，默认模型 `deepseek-v4.1-flash-1017`，`DMXAPI_API_KEY` 取自环境变量）；测试一律使用确定性的 `FakeModel`，不访问网络。
- 对外事件直接用 LangGraph 原生 `stream_mode`，不做事件名映射。
- 术语沿用 `CONTEXT.md`；一步里不同时发起 Form 和 Task 只靠系统提示约束，引擎不做仲裁。
- 范围外（不做）：Run 中途打断、一步混合 Form 与 Task 的仲裁。

**Checks:** Python 项目未配置类型检查器（PoC 范围外）。每个任务用 `uv run pytest <focused files>`；最后一个任务跑 `uv run pytest`。

所有命令在 `C:\Users\daneding\projects\langgraph-poc` 下执行。本机网络访问 PyPI 偶尔超时，遇到时先 `$env:UV_HTTP_TIMEOUT="120"`。

---

## Task 1: 项目脚手架与环境

**Files:**

- Create: `.python-version`
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `src/lgagent/__init__.py`
- Create: `tests/.gitkeep`

**Interfaces:**

- Produces: 可用的 `uv` 环境（Python 3.12）、可导入的包 `lgagent`、pytest 配置（`asyncio_mode = "auto"`，`pythonpath = ["tests"]`）。

**Checks:**

- `uv run python -c "import lgagent, langgraph, langchain_openai"`

- [ ] **Step 1: 安装 uv 并初始化 git**

```powershell
pip install uv
uv --version
git init
```

Expected: 打印 `uv 0.x.y`；`git init` 提示已初始化空仓库。

- [ ] **Step 2: 写 `.python-version`**

```
3.12
```

Expected: 文件内容为单行 `3.12`。

- [ ] **Step 3: 写 `pyproject.toml`**

```toml
[project]
name = "lgagent"
version = "0.1.0"
description = "LangGraph PoC of the bv-agent engine: messages, Forms and Subagents"
requires-python = ">=3.12,<3.14"
dependencies = [
    "langgraph>=1.2",
    "langgraph-checkpoint-sqlite>=3.1",
    "langchain-openai>=1.8",
]

[project.scripts]
lgagent = "lgagent.cli:run"

[dependency-groups]
dev = ["pytest>=9", "pytest-asyncio>=1.5"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.pytest.ini_options]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
pythonpath = ["tests"]
```

Expected: 文件已保存。

- [ ] **Step 4: 写 `.gitignore`、空包与 tests 占位**

`.gitignore`:

```
.venv/
__pycache__/
.pytest_cache/
*.db
*.db-wal
*.db-shm
```

`src/lgagent/__init__.py`：空文件。`tests/.gitkeep`：空文件。

Expected: 三个文件存在。

- [ ] **Step 5: 安装依赖并验证**

```powershell
$env:UV_HTTP_TIMEOUT="120"
uv sync
uv run python -c "import lgagent, langgraph, langchain_openai; print('ok')"
```

Expected: `uv sync` 创建 `.venv`（Python 3.12）并生成 `uv.lock`；第二条命令打印 `ok`。

---

## Task 2: Form 字段模型与答案校验

**Files:**

- Create: `src/lgagent/forms.py`
- Test: `tests/test_forms.py`

**Interfaces:**

- Produces:
  - `FormOption(value: str)`
  - `FormField(key: str, type: Literal["string","number","integer","boolean","multiselect"], label: str = "", options: list[FormOption] = [], custom: bool = False)`
  - `InvalidAnswer(ValueError)`
  - `validate_answer(fields: list[FormField], answer: object) -> dict`：合法则返回字典，否则抛 `InvalidAnswer`。

**Checks:**

- `uv run pytest tests/test_forms.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_forms.py`:

```python
import pytest

from lgagent.forms import FormField, FormOption, InvalidAnswer, validate_answer

FIELDS = [
    FormField(key="name", type="string"),
    FormField(key="color", type="string", options=[FormOption(value="red"), FormOption(value="blue")]),
    FormField(key="nick", type="string", options=[FormOption(value="a")], custom=True),
    FormField(key="age", type="integer"),
    FormField(key="score", type="number"),
    FormField(key="ok", type="boolean"),
    FormField(key="tags", type="multiselect", options=[FormOption(value="x"), FormOption(value="y")]),
]
VALID = {"name": "Ada", "color": "red", "nick": "free text", "age": 3, "score": 1.5, "ok": True, "tags": ["x"]}


def test_accepts_a_valid_answer():
    assert validate_answer(FIELDS, VALID) == VALID


@pytest.mark.parametrize(
    "patch",
    [
        {"color": "green"},
        {"age": 1.5},
        {"age": True},
        {"ok": "yes"},
        {"tags": ["z"]},
        {"extra": 1},
    ],
)
def test_rejects_an_invalid_answer(patch):
    with pytest.raises(InvalidAnswer):
        validate_answer(FIELDS, {**VALID, **patch})


def test_rejects_a_missing_field():
    with pytest.raises(InvalidAnswer):
        validate_answer(FIELDS, {k: v for k, v in VALID.items() if k != "name"})
```

Expected: 用例因 `lgagent.forms` 不存在而失败。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_forms.py
```

Expected: 收集阶段 `ModuleNotFoundError: No module named 'lgagent.forms'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/forms.py`:

```python
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, create_model


class FormOption(BaseModel):
    value: str


class FormField(BaseModel):
    key: str
    type: Literal["string", "number", "integer", "boolean", "multiselect"]
    label: str = ""
    options: list[FormOption] = Field(default_factory=list)
    custom: bool = False


class InvalidAnswer(ValueError):
    pass


def _choice(field: FormField):
    values = tuple(o.value for o in field.options)
    return StrictStr if field.custom or not values else Literal[values]


def _value_type(field: FormField):
    match field.type:
        case "string":
            return _choice(field)
        case "number":
            return StrictInt | StrictFloat
        case "integer":
            return StrictInt
        case "boolean":
            return StrictBool
        case "multiselect":
            return list[_choice(field)]


def validate_answer(fields: list[FormField], answer: object) -> dict:
    shape = {f.key: (_value_type(f), ...) for f in fields}
    model = create_model("Answer", __config__=ConfigDict(extra="forbid"), **shape)
    try:
        return model.model_validate(answer).model_dump()
    except ValidationError as err:
        raise InvalidAnswer(str(err)) from err
```

Expected: 实现只覆盖五种字段类型，严格拒绝类型不符与多余字段。

- [ ] **Step 4: 运行测试确认绿**

```powershell
uv run pytest tests/test_forms.py
```

Expected: 8 passed。

---

## Task 3: 引擎骨架：回复消息与普通工具

**Files:**

- Create: `src/lgagent/tools.py`
- Create: `src/lgagent/graph.py`
- Create: `src/lgagent/engine.py`
- Create: `tests/fakes.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: 无（本任务不依赖 Task 2）。
- Produces:
  - `tools.add`、`tools.TOOLS: list`、`tools.TOOLS_BY_NAME: dict[str, BaseTool]`
  - `graph.build_graph(model: BaseChatModel, checkpointer) -> CompiledStateGraph`；模块级 `AGENT_PROMPT: str`、`SEND_NODES: list[str]`、`NODE_OF_TOOL: dict[str, str]`（后续任务往里加条目）
  - `Engine.open(db_path: str, model: BaseChatModel)`（异步上下文管理器，产出 `Engine`）、`Engine.send(session_id, text) -> AsyncIterator[tuple]`、`Engine.messages(session_id) -> list[BaseMessage]`
  - `tests/fakes.py`: `ai(text)`、`calls(*(call_id, tool_name, args))`、`FakeModel(respond=Callable[[list[BaseMessage]], AIMessage])`，其 `seen` 记录每次收到的完整提示

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写 FakeModel**

`tests/fakes.py`:

```python
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


def ai(text: str) -> AIMessage:
    return AIMessage(content=text)


def calls(*specs: tuple[str, str, dict]) -> AIMessage:
    """Each spec is (call id, tool name, args)."""
    return AIMessage(content="", tool_calls=[{"id": i, "name": n, "args": a} for i, n, a in specs])


class FakeModel(BaseChatModel):
    """Deterministic model: `respond` sees the full prompt (system message included) and returns the next AIMessage."""

    respond: Callable[[list[BaseMessage]], AIMessage]
    seen: list[list[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        return ChatResult(generations=[ChatGeneration(message=self.respond(messages))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop, run_manager, **kwargs)
```

Expected: 文件已保存。

- [ ] **Step 2: 写失败的行为测试**

`tests/test_engine.py`:

```python
import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls
from lgagent.engine import Engine


async def drain(stream):
    return [item async for item in stream]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def last_text(messages):
    return messages[-1].text


async def test_replies_to_a_plain_message(db):
    model = FakeModel(respond=lambda m: ai("hello"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi"))
        assert last_text(await engine.messages("s1")) == "hello"


async def test_runs_a_plain_tool_and_continues(db):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"sum={messages[-1].content}")
        return calls(("c1", "add", {"a": 2, "b": 3}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "2+3?"))
        assert last_text(await engine.messages("s1")) == "sum=5"
```

Expected: 两个用例因 `lgagent.engine` 不存在而失败。

- [ ] **Step 3: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.engine'`。

- [ ] **Step 4: 写工具、图与引擎**

`src/lgagent/tools.py`:

```python
from langchain_core.tools import tool


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


TOOLS = [add]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}
```

`src/lgagent/graph.py`:

```python
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send

from .tools import TOOLS, TOOLS_BY_NAME

AGENT_PROMPT = "You are a helpful assistant. Reply in the language the user writes in."
SEND_NODES = ["tools"]
NODE_OF_TOOL: dict[str, str] = {}


def _tool_message(call: dict, content: str, *, error: bool = False) -> dict:
    return {
        "messages": [
            ToolMessage(content, tool_call_id=call["id"], name=call["name"], status="error" if error else "success")
        ]
    }


def build_graph(model: BaseChatModel, checkpointer):
    bound = model.bind_tools(TOOLS)

    async def agent(state: MessagesState):
        return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *state["messages"]])]}

    def route(state: MessagesState):
        calls = state["messages"][-1].tool_calls
        if not calls:
            return END
        return [Send(NODE_OF_TOOL.get(c["name"], "tools"), {"call": c}) for c in calls]

    async def tools(payload: dict):
        call = payload["call"]
        tool = TOOLS_BY_NAME.get(call["name"])
        if tool is None:
            return _tool_message(call, f"Unknown tool: {call['name']}", error=True)
        try:
            return _tool_message(call, str(await tool.ainvoke(call["args"])))
        except Exception as err:
            return _tool_message(call, f"Tool failed: {err}", error=True)

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, [*SEND_NODES, END])
    for node in SEND_NODES:
        graph.add_edge(node, "agent")
    return graph.compile(checkpointer=checkpointer)
```

`src/lgagent/engine.py`:

```python
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .graph import build_graph


class Engine:
    def __init__(self, graph):
        self._graph = graph

    @classmethod
    @asynccontextmanager
    async def open(cls, db_path: str, model: BaseChatModel) -> AsyncIterator["Engine"]:
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            yield cls(build_graph(model, saver))

    @staticmethod
    def _config(session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}

    async def messages(self, session_id: str) -> list[BaseMessage]:
        return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

    # Not an async generator itself: returning `_run` directly means closing the stream closes the Run and releases its lock.
    def send(self, session_id: str, text: str) -> AsyncIterator[tuple]:
        async def build():
            return {"messages": [HumanMessage(text)]}

        return self._run(session_id, build)

    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
        input = await build()
        async for item in self._graph.astream(
            input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
        ):
            yield item
```

Expected: 三个文件已保存。

- [ ] **Step 5: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py tests/test_forms.py
```

Expected: 全部通过（2 + 8）。

---

## Task 4: Subagent：并行 fan-out、带 id 的过程流与可回看

Subagent 的 id 就是它对应的 `Task` 工具调用 id（同一个 Session 内唯一）。每个 Subagent 在自己的 thread（`"{session_id}:{subagent_id}"`）里持久化，所以既能在 Run 进行时按 id 过滤事件实时观察，也能在之后按 id 读取完整过程。

**Files:**

- Create: `src/lgagent/subagent.py`
- Modify: `src/lgagent/tools.py`（新增 `Task`）
- Modify: `src/lgagent/graph.py`（新增 `task` 节点）
- Modify: `src/lgagent/engine.py`（新增 `subagent_messages`）
- Modify: `tests/fakes.py`（新增 `is_subagent`）
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 3 的 `build_graph`、`SEND_NODES`、`NODE_OF_TOOL`、`_tool_message`、`FakeModel`、`Engine`。
- Produces:
  - `tools.Task(description: str, prompt: str)`（给模型的工具 schema，工具名 `Task`）
  - `subagent.SUBAGENT_PROMPT: str`
  - `subagent.subagent_thread(session_id: str, subagent_id: str) -> str`
  - `subagent.build_subagent(model, checkpointer) -> CompiledStateGraph`（自带 `add` 工具循环，用传入的 checkpointer 持久化）
  - 流中的 `custom` 事件，都带 `"id"`（Subagent id）：
    - `{"event": "task.started", "id", "description"}`
    - `{"event": "task.delta", "id", "text"}`（模型输出文本）
    - `{"event": "task.tool_call", "id", "name", "args"}`
    - `{"event": "task.tool_result", "id", "name", "content"}`
    - `{"event": "task.finished", "id"}` 或 `{"event": "task.failed", "id"}`
  - `Engine.subagent_messages(session_id, subagent_id) -> list[BaseMessage]`：读取某个 Subagent 的完整过程，id 不存在时返回 `[]`
  - `fakes.is_subagent(messages) -> bool`

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 扩展 fakes，写失败的行为测试**

`tests/fakes.py` 里，把

```python
from langchain_core.outputs import ChatGeneration, ChatResult

```

换成

```python
from langchain_core.outputs import ChatGeneration, ChatResult

from lgagent.subagent import SUBAGENT_PROMPT

```

并在 `calls` 函数之后、`class FakeModel` 之前加入：

```python
def is_subagent(messages: list[BaseMessage]) -> bool:
    return messages[0].content == SUBAGENT_PROMPT


```

`tests/test_engine.py` 的导入改为：

```python
import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine
```

在文件末尾追加：

```python
def by_id(items, subagent_id):
    return [chunk for mode, chunk in items if mode == "custom" and chunk["id"] == subagent_id]


async def test_runs_subagents_in_parallel_and_collects_their_results(db):
    def respond(messages):
        if is_subagent(messages):
            return ai(f"done:{messages[1].content}")
        if isinstance(messages[-1], ToolMessage):
            results = sorted(m.content for m in messages if isinstance(m, ToolMessage))
            return ai("all " + ",".join(results))
        return calls(
            ("t1", "Task", {"description": "one", "prompt": "alpha"}),
            ("t2", "Task", {"description": "two", "prompt": "beta"}),
        )

    model = FakeModel(respond=respond)
    async with Engine.open(db, model) as engine:
        items = await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "all done:alpha,done:beta"
        lifecycle = [c["event"] for c in by_id(items, "t1") + by_id(items, "t2") if c["event"] != "task.delta"]
        assert sorted(lifecycle) == ["task.finished", "task.finished", "task.started", "task.started"]
    subagent_prompts = [m for m in model.seen if is_subagent(m)]
    assert subagent_prompts
    # isolation: a Subagent sees only its system prompt and the task prompt
    assert all(len(m) == 2 and isinstance(m[1], HumanMessage) for m in subagent_prompts)


async def test_a_failing_subagent_becomes_an_error_tool_result(db):
    def respond(messages):
        if is_subagent(messages):
            raise RuntimeError("boom")
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond)) as engine:
        await drain(engine.send("s1", "go"))
        assert last_text(await engine.messages("s1")) == "error:Subagent failed: boom"


def progress_model():
    def respond(messages):
        if is_subagent(messages):
            if messages[1].content == "plain":
                return ai("plain done")
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sum={messages[-1].content}")
            return calls(("w1", "add", {"a": 1, "b": 2}))
        if isinstance(messages[-1], ToolMessage):
            return ai("fin")
        return calls(
            ("t1", "Task", {"description": "adder", "prompt": "add"}),
            ("t2", "Task", {"description": "plain", "prompt": "plain"}),
        )

    return FakeModel(respond=respond)


async def test_subagent_progress_is_streamed_per_id(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go"))
    t1 = by_id(items, "t1")
    assert [(c["event"], c.get("text") or c.get("content") or c.get("name")) for c in t1] == [
        ("task.started", None),
        ("task.tool_call", "add"),
        ("task.tool_result", "3"),
        ("task.delta", "sum=3"),
        ("task.finished", None),
    ]
    assert [c["event"] for c in by_id(items, "t2")] == ["task.started", "task.delta", "task.finished"]


async def test_a_subagent_transcript_can_be_replayed_by_id_after_a_restart(db):
    async with Engine.open(db, progress_model()) as engine:
        await drain(engine.send("s1", "go"))
    async with Engine.open(db, progress_model()) as engine:
        transcript = await engine.subagent_messages("s1", "t1")
        assert [type(m).__name__ for m in transcript] == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
        assert last_text(transcript) == "sum=3"
        assert last_text(await engine.subagent_messages("s1", "t2")) == "plain done"
        assert await engine.subagent_messages("s1", "nope") == []
        # a Subagent's messages never leak into the parent Session
        assert all(not isinstance(m, HumanMessage) or m.content == "go" for m in await engine.messages("s1"))
```

Expected: 收集阶段失败：`lgagent.subagent` 不存在。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.subagent'`。

- [ ] **Step 3: 写 `subagent.py`**

`src/lgagent/subagent.py`:

```python
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from .tools import TOOLS

SUBAGENT_PROMPT = (
    "You are a subagent. Complete the task you are given using your tools if needed. "
    "Finish with a concise final answer that contains everything the requester needs."
)


def subagent_thread(session_id: str, subagent_id: str) -> str:
    return f"{session_id}:{subagent_id}"


def build_subagent(model: BaseChatModel, checkpointer):
    bound = model.bind_tools(TOOLS)

    async def subagent(state: MessagesState):
        return {"messages": [await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])]}

    graph = StateGraph(MessagesState)
    graph.add_node("subagent", subagent)
    graph.add_node("tools", ToolNode(TOOLS))
    graph.add_edge(START, "subagent")
    graph.add_conditional_edges("subagent", tools_condition)
    graph.add_edge("tools", "subagent")
    return graph.compile(checkpointer=checkpointer)
```

Expected: 文件已保存。

- [ ] **Step 4: 在 `tools.py` 新增 `Task` 工具 schema**

`src/lgagent/tools.py` 里，把

```python
from langchain_core.tools import tool
```

换成

```python
from langchain_core.tools import tool
from pydantic import BaseModel, Field
```

并在文件末尾追加：

```python


class Task(BaseModel):
    """Delegate a self-contained task to a subagent and receive its result. The subagent cannot see this conversation."""

    description: str = Field(description="Short title, 3-5 words")
    prompt: str = Field(description="Complete, self-contained instructions for the subagent")
```

Expected: `tools.py` 现有 `add`、`TOOLS`、`TOOLS_BY_NAME`、`Task`。

- [ ] **Step 5: 在 `graph.py` 加入 `task` 节点**

先替换文件头部的导入与常量块。把

```python
from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send

from .tools import TOOLS, TOOLS_BY_NAME

AGENT_PROMPT = "You are a helpful assistant. Reply in the language the user writes in."
SEND_NODES = ["tools"]
NODE_OF_TOOL: dict[str, str] = {}
```

换成

```python
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send

from .tools import TOOLS, TOOLS_BY_NAME, Task
from .subagent import build_subagent, subagent_thread

AGENT_PROMPT = (
    "You are a helpful assistant. Reply in the language the user writes in.\n"
    "Use Task to delegate self-contained work to a subagent; call Task several times in one step to run subagents in parallel. "
    "A subagent cannot see this conversation, so put everything it needs in its prompt."
)
SEND_NODES = ["tools", "task"]
NODE_OF_TOOL = {"Task": "task"}
```

再把

```python
    bound = model.bind_tools(TOOLS)
```

换成

```python
    bound = model.bind_tools([Task, *TOOLS])
    subagent = build_subagent(model, checkpointer)
```

最后把

```python
    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
```

换成

```python
    async def task(payload: dict, config: RunnableConfig):
        call = payload["call"]
        write = get_stream_writer()
        try:
            spec = Task.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid task: {err}", error=True)
        write({"event": "task.started", "id": call["id"], "description": spec.description})
        # shortcut: a task node re-run after a crash appends to the same transcript; check the thread state first if that ever matters.
        thread = subagent_thread(config["configurable"]["thread_id"], call["id"])
        result = None
        try:
            async for mode, chunk in subagent.astream(
                {"messages": [HumanMessage(spec.prompt)]},
                {"configurable": {"thread_id": thread}},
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
        except Exception as err:
            write({"event": "task.failed", "id": call["id"]})
            return _tool_message(call, f"Subagent failed: {err}", error=True)
        write({"event": "task.finished", "id": call["id"]})
        return _tool_message(call, result.text)

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("task", task)
```

Expected: 四处替换都命中。Subagent 的最终 AI 消息文本作为 `Task` 的工具结果，异常变为 `status="error"` 的工具结果，父 Run 继续；Subagent 的每一步以带 id 的 `custom` 事件流出。

- [ ] **Step 6: 在 `engine.py` 加入 `subagent_messages`**

把

```python
from .graph import build_graph
```

换成

```python
from .graph import build_graph
from .subagent import subagent_thread
```

把

```python
    # Not an async generator itself: returning `_run` directly means closing the stream closes the Run and releases its lock.
```

换成

```python
    async def subagent_messages(self, session_id: str, subagent_id: str) -> list[BaseMessage]:
        return await self.messages(subagent_thread(session_id, subagent_id))

    # Not an async generator itself: returning `_run` directly means closing the stream closes the Run and releases its lock.
```

Expected: 两处替换命中。

- [ ] **Step 7: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
```

Expected: 6 passed（含 Task 3 的 2 个）。新增用例证明了：并行 Subagent 的结果都进入父 Agent 的上下文；事件按 `id` 能分开且顺序正确；Subagent 只看到系统提示与任务描述；Subagent 的过程重启后仍可按 id 读取，且不会混进父 Session 的消息。

---

## Task 5: Form：暂停、答复、取消与重启恢复

**Files:**

- Modify: `src/lgagent/tools.py`（新增 `AskForm`）
- Modify: `src/lgagent/graph.py`（新增 `ask_form` 节点）
- Modify: `src/lgagent/engine.py`（新增 `pending_form` / `reply` / `cancel` 与两个异常）
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 2 的 `FormField`、`validate_answer`、`InvalidAnswer`；Task 3/4 的 `build_graph`、`Engine`。
- Produces:
  - `tools.AskForm(fields: list[FormField])`（工具名 `AskForm`）
  - `Engine.pending_form(session_id) -> dict | None`：`{"form_id": str, "fields": list[dict]}`，无待答 Form 时为 `None`
  - `Engine.reply(session_id, answer: dict) -> AsyncIterator[tuple]`：校验失败抛 `InvalidAnswer`，Form 保持待答
  - `Engine.cancel(session_id, message: str | None = None) -> AsyncIterator[tuple]`
  - 异常 `FormPending`（有待答 Form 时 `send`）、`NoPendingForm`（无待答 Form 时 `reply`/`cancel`）
  - 暂停时 `updates` 流里出现 `{"__interrupt__": (...)}`

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_engine.py` 的导入改为：

```python
import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine, FormPending, NoPendingForm
from lgagent.forms import InvalidAnswer
```

在文件末尾追加：

```python
FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


def form_model(seen_answers):
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            seen_answers.append((messages[-1].status, messages[-1].content))
            return ai("thanks")
        return calls(("f1", "AskForm", FORM_ARGS))

    return FakeModel(respond=respond)


async def test_pauses_on_a_form_and_resumes_with_the_validated_answer(db):
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        items = await drain(engine.send("s1", "plan a trip"))
        assert any(mode == "updates" and "__interrupt__" in chunk for mode, chunk in items)
        form = await engine.pending_form("s1")
        assert form["form_id"] == "f1" and form["fields"][0]["key"] == "city"
        await drain(engine.reply("s1", {"city": "Paris"}))
        assert await engine.pending_form("s1") is None
        assert seen == [("success", '{"city": "Paris"}')]
        assert last_text(await engine.messages("s1")) == "thanks"


async def test_an_invalid_answer_is_rejected_and_the_form_stays_pending(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
        with pytest.raises(InvalidAnswer):
            await drain(engine.reply("s1", {"city": 5}))
        assert await engine.pending_form("s1") is not None


async def test_cancelling_a_form_becomes_an_error_tool_result(db):
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        await drain(engine.send("s1", "go"))
        await drain(engine.cancel("s1", "no thanks"))
        assert seen == [("error", "User cancelled this question: no thanks")]
        assert await engine.pending_form("s1") is None


async def test_a_pending_form_survives_a_restart(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
    seen: list = []
    async with Engine.open(db, form_model(seen)) as engine:
        assert (await engine.pending_form("s1"))["form_id"] == "f1"
        await drain(engine.reply("s1", {"city": "Rome"}))
        assert seen == [("success", '{"city": "Rome"}')]


async def test_sending_while_a_form_is_pending_is_rejected(db):
    async with Engine.open(db, form_model([])) as engine:
        await drain(engine.send("s1", "go"))
        with pytest.raises(FormPending):
            await drain(engine.send("s1", "again"))


async def test_replying_without_a_pending_form_is_rejected(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        with pytest.raises(NoPendingForm):
            await drain(engine.reply("s1", {}))
```

Expected: 收集阶段因 `FormPending` 等无法导入而失败。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `ImportError: cannot import name 'FormPending' from 'lgagent.engine'`。

- [ ] **Step 3: 在 `tools.py` 新增 `AskForm`**

把 `src/lgagent/tools.py` 开头的

```python
from pydantic import BaseModel, Field
```

换成

```python
from pydantic import BaseModel, Field

from .forms import FormField
```

并在文件末尾追加：

```python


class AskForm(BaseModel):
    """Ask the user questions and wait for the answers. Use it when you need information only the user can provide."""

    fields: list[FormField]
```

Expected: `tools.py` 含 `AskForm`。

- [ ] **Step 4: 在 `graph.py` 加入 `ask_form` 节点**

把文件开头的

```python
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
```

换成

```python
import json

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
```

把

```python
from langgraph.types import Send

from .tools import TOOLS, TOOLS_BY_NAME, Task
```

换成

```python
from langgraph.types import Send, interrupt

from .tools import TOOLS, TOOLS_BY_NAME, AskForm, Task
```

把整段提示、`SEND_NODES`、`NODE_OF_TOOL`：

```python
AGENT_PROMPT = (
    "You are a helpful assistant. Reply in the language the user writes in.\n"
    "Use Task to delegate self-contained work to a subagent; call Task several times in one step to run subagents in parallel. "
    "A subagent cannot see this conversation, so put everything it needs in its prompt."
)
SEND_NODES = ["tools", "task"]
NODE_OF_TOOL = {"Task": "task"}
```

换成

```python
AGENT_PROMPT = (
    "You are a helpful assistant. Reply in the language the user writes in.\n"
    "Use AskForm to ask the user for information only they can provide.\n"
    "Use Task to delegate self-contained work to a subagent; call Task several times in one step to run subagents in parallel. "
    "A subagent cannot see this conversation, so put everything it needs in its prompt.\n"
    "In one step, either ask the user or delegate tasks, never both."
)
SEND_NODES = ["tools", "task", "ask_form"]
NODE_OF_TOOL = {"Task": "task", "AskForm": "ask_form"}
```

把

```python
    bound = model.bind_tools([Task, *TOOLS])
```

换成

```python
    bound = model.bind_tools([AskForm, Task, *TOOLS])
```

最后把

```python
    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("task", task)
```

换成

```python
    def ask_form(payload: dict):
        call = payload["call"]
        try:
            form = AskForm.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid form: {err}", error=True)
        # On resume this node re-runs from the top, so nothing before interrupt() may have side effects.
        reply = interrupt({"form_id": call["id"], "fields": [f.model_dump() for f in form.fields]})
        if "cancelled" in reply:
            return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", error=True)
        return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False))

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("task", task)
    graph.add_node("ask_form", ask_form)
```

Expected: 六处替换都命中。

- [ ] **Step 5: 在 `engine.py` 加入 Form 能力**

把

```python
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .graph import build_graph
from .subagent import subagent_thread


class Engine:
```

换成

```python
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .forms import FormField, validate_answer
from .graph import build_graph
from .subagent import subagent_thread


class FormPending(Exception):
    pass


class NoPendingForm(Exception):
    pass


class Engine:
```

把

```python
    async def messages(self, session_id: str) -> list[BaseMessage]:
```

换成

```python
    async def pending_form(self, session_id: str) -> dict | None:
        state = await self._graph.aget_state(self._config(session_id))
        return next((i.value for t in state.tasks for i in t.interrupts), None)

    async def messages(self, session_id: str) -> list[BaseMessage]:
```

把 `send` 里的

```python
        async def build():
            return {"messages": [HumanMessage(text)]}
```

换成

```python
        async def build():
            if await self.pending_form(session_id):
                raise FormPending(session_id)
            return {"messages": [HumanMessage(text)]}
```

把

```python
    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
```

换成

```python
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

    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
```

Expected: 四处替换都命中。

- [ ] **Step 6: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py tests/test_forms.py
```

Expected: 全部通过（engine 12 + forms 8）。`test_a_pending_form_survives_a_restart` 通过即证明 SQLite checkpointer 让待答 Form 能跨 `Engine` 实例恢复。

---

## Task 6: 同一 Session 一次一个 Run

**Files:**

- Modify: `src/lgagent/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**

- Consumes: Task 5 的 `Engine._run`。
- Produces: 异常 `SessionBusy`；`send` / `reply` / `cancel` 在该 Session 已有 Run 进行中时抛出。

**Checks:**

- `uv run pytest tests/test_engine.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_engine.py` 的引擎导入改为：

```python
from lgagent.engine import Engine, FormPending, NoPendingForm, SessionBusy
```

在文件末尾追加：

```python
async def test_a_session_has_one_run_at_a_time(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("x"))) as engine:
        first = engine.send("s1", "a")
        await first.__anext__()  # the Run is now in flight
        with pytest.raises(SessionBusy):
            await drain(engine.send("s1", "b"))
        await first.aclose()
        await drain(engine.send("s1", "c"))  # the lock is released once the first Run is closed
```

Expected: 收集阶段失败，`SessionBusy` 无法导入。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_engine.py
```

Expected: `ImportError: cannot import name 'SessionBusy' from 'lgagent.engine'`。

- [ ] **Step 3: 最小实现**

在 `src/lgagent/engine.py` 把

```python
class FormPending(Exception):
    pass
```

换成

```python
class SessionBusy(Exception):
    pass


class FormPending(Exception):
    pass
```

把

```python
    def __init__(self, graph):
        self._graph = graph
```

换成

```python
    def __init__(self, graph):
        self._graph = graph
        # shortcut: in-process lock, valid for a single process; use a shared lock if the engine is ever scaled out.
        self._running: set[str] = set()
```

把 `_run` 的函数体

```python
        input = await build()
        async for item in self._graph.astream(
            input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
        ):
            yield item
```

换成

```python
        if session_id in self._running:
            raise SessionBusy(session_id)
        self._running.add(session_id)
        try:
            input = await build()
            async for item in self._graph.astream(
                input, self._config(session_id), stream_mode=["messages", "updates", "custom"]
            ):
                yield item
        finally:
            self._running.discard(session_id)
```

Expected: 三处替换命中。锁在 `build()` 之前占用，所以校验与恢复之间没有竞态窗口。

- [ ] **Step 4: 运行测试确认绿**

```powershell
uv run pytest tests/test_engine.py
```

Expected: 13 passed。

---

## Task 7: DMX 模型工厂与交互式 CLI

**Files:**

- Create: `src/lgagent/models.py`
- Create: `src/lgagent/cli.py`
- Create: `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**

- Consumes: `Engine`（`open` / `send` / `reply` / `cancel` / `pending_form` / `subagent_messages`）、`FormField`、`InvalidAnswer`、Task 4 的 `task.*` 事件。
- Produces:
  - `models.make_model() -> ChatOpenAI`（读 `DMXAPI_API_KEY`，可选 `LG_MODEL`、`LG_BASE_URL`；缺 key 时 `SystemExit`）
  - `cli.parse_value(field: FormField, raw: str)`：按字段类型把终端输入转成值，无法解析时抛 `ValueError`
  - `cli.describe(chunk: dict) -> str`：把一个 `task.*` 事件格式化为 `[事件名 id] 详情`
  - `cli.run()`：脚本入口 `lgagent [session_id]`；终端命令 `/watch`（开关：显示全部 Subagent 过程事件，默认只显示 `task.started` / `task.finished` / `task.failed`）、`/trace <id>`（回看某个 Subagent 的完整过程）、`/exit`

**Checks:**

- `uv run pytest tests/test_cli.py`

- [ ] **Step 1: 写失败的行为测试**

`tests/test_cli.py`:

```python
import pytest

from lgagent.cli import describe, parse_value
from lgagent.forms import FormField


@pytest.mark.parametrize(
    ("type", "raw", "expected"),
    [
        ("string", "hi", "hi"),
        ("integer", "3", 3),
        ("number", "1.5", 1.5),
        ("boolean", "Yes", True),
        ("boolean", "no", False),
        ("multiselect", "a, b,,c", ["a", "b", "c"]),
    ],
)
def test_parses_terminal_input_by_field_type(type, raw, expected):
    assert parse_value(FormField(key="k", type=type), raw) == expected


def test_rejects_an_unreadable_integer():
    with pytest.raises(ValueError):
        parse_value(FormField(key="k", type="integer"), "x")


@pytest.mark.parametrize(
    ("chunk", "expected"),
    [
        ({"event": "task.started", "id": "t1", "description": "adder"}, "[task.started t1] adder"),
        ({"event": "task.finished", "id": "t1"}, "[task.finished t1]"),
        ({"event": "task.delta", "id": "t1", "text": "hi"}, "[task.delta t1] hi"),
        ({"event": "task.tool_call", "id": "t1", "name": "add", "args": {"a": 1}}, "[task.tool_call t1] add {'a': 1}"),
        ({"event": "task.tool_result", "id": "t1", "name": "add", "content": "3"}, "[task.tool_result t1] add: 3"),
    ],
)
def test_describes_subagent_events_with_their_id(chunk, expected):
    assert describe(chunk) == expected
```

Expected: 因 `lgagent.cli` 不存在而失败。

- [ ] **Step 2: 运行测试确认红**

```powershell
uv run pytest tests/test_cli.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.cli'`。

- [ ] **Step 3: 写模型工厂**

`src/lgagent/models.py`:

```python
import os

from langchain_openai import ChatOpenAI


def make_model() -> ChatOpenAI:
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ChatOpenAI(
        model=os.environ.get("LG_MODEL", "deepseek-v4.1-flash-1017"),
        base_url=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        streaming=True,
    )
```

Expected: 文件已保存。

- [ ] **Step 4: 写 CLI**

`src/lgagent/cli.py`:

```python
import asyncio
import sys

from .engine import Engine
from .forms import FormField, InvalidAnswer
from .models import make_model

DB_PATH = "sessions.db"
TASK_LIFECYCLE = {"task.started", "task.finished", "task.failed"}


def parse_value(field: FormField, raw: str):
    match field.type:
        case "integer":
            return int(raw)
        case "number":
            return float(raw)
        case "boolean":
            return raw.strip().lower() in ("y", "yes", "true", "1")
        case "multiselect":
            return [part.strip() for part in raw.split(",") if part.strip()]
        case _:
            return raw


def describe(chunk: dict) -> str:
    match chunk["event"]:
        case "task.tool_call":
            detail = f"{chunk['name']} {chunk['args']}"
        case "task.tool_result":
            detail = f"{chunk['name']}: {chunk['content']}"
        case _:
            detail = chunk.get("description") or chunk.get("text") or ""
    return f"[{chunk['event']} {chunk['id']}] {detail}".rstrip()


async def ask(prompt: str) -> str:
    return await asyncio.to_thread(input, prompt)


async def prompt_form(fields: list[FormField]) -> dict | None:
    """Collect an answer from the terminal; None means the user cancelled."""
    answer = {}
    for field in fields:
        hint = f" ({'/'.join(o.value for o in field.options)})" if field.options else ""
        while True:
            raw = await ask(f"? {field.label or field.key} [{field.type}]{hint} (/cancel to abort): ")
            if raw.strip() == "/cancel":
                return None
            try:
                answer[field.key] = parse_value(field, raw)
                break
            except ValueError:
                print(f"! cannot read {raw!r} as {field.type}")
    return answer


def render(mode: str, chunk, watch: bool = False) -> None:
    if mode == "messages":
        message, meta = chunk
        if meta.get("langgraph_node") == "agent" and message.text:
            print(message.text, end="", flush=True)
    elif mode == "custom":
        if watch or chunk["event"] in TASK_LIFECYCLE:
            print(f"\n{describe(chunk)}")
    elif mode == "updates" and "agent" in chunk:
        for call in chunk["agent"]["messages"][-1].tool_calls:
            print(f"\n[tool] {call['name']} {call['args']}")


async def show(stream, watch: bool) -> None:
    async for mode, chunk in stream:
        render(mode, chunk, watch)
    print()


async def trace(engine: Engine, session_id: str, subagent_id: str) -> None:
    messages = await engine.subagent_messages(session_id, subagent_id)
    if not messages:
        print(f"! no subagent {subagent_id!r} in this session")
    for message in messages:
        print(f"{type(message).__name__}: {message.text or message.tool_calls}")


async def main(session_id: str) -> None:
    watch = False
    async with Engine.open(DB_PATH, make_model()) as engine:
        while True:
            form = await engine.pending_form(session_id)
            if form is None:
                text = await ask("> ")
                command, _, arg = text.strip().partition(" ")
                if command in ("/exit", "/quit"):
                    return
                if command == "/watch":
                    watch = not watch
                    print(f"watch {'on' if watch else 'off'}")
                elif command == "/trace":
                    await trace(engine, session_id, arg.strip())
                else:
                    await show(engine.send(session_id, text), watch)
                continue
            answer = await prompt_form([FormField.model_validate(f) for f in form["fields"]])
            if answer is None:
                await show(engine.cancel(session_id), watch)
                continue
            try:
                await show(engine.reply(session_id, answer), watch)
            except InvalidAnswer as err:
                print(f"! {err}")


def run() -> None:
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "default"))
```

Expected: 文件已保存。CLI 在启动或重启后若发现待答 Form，会直接让你回答。

- [ ] **Step 5: 写 README**

`README.md`:

````markdown
# langgraph-poc

用 Python LangGraph 重做 bv-agent 的 Agent 引擎：回复消息、向用户提问（Form）、并行启动 Subagent 并收齐结果。术语见 `CONTEXT.md`。

```powershell
uv sync
$env:DMXAPI_API_KEY = "..."
uv run lgagent [session_id]   # 相同 session_id 会接着上次的对话
uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
```

终端命令：`/watch` 开关 Subagent 过程的实时显示（默认只显示开始与结束）、`/trace <id>` 回看某个 Subagent 的完整过程（id 见 `[task.started <id>]`）、`/exit` 退出。

可选环境变量：`LG_MODEL`（默认 `deepseek-v4.1-flash-1017`）、`LG_BASE_URL`（默认 `https://www.dmxapi.cn/v1`）。
````

Expected: 文件已保存。

- [ ] **Step 6: 运行测试确认绿**

```powershell
uv run pytest tests/test_cli.py
```

Expected: 12 passed。浏览器验证跳过：本任务只有终端 CLI，没有浏览器界面，输入解析与事件格式化已由单元测试覆盖。

---

## Task 8: 全量验证与真实模型冒烟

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

Expected: 33 passed（forms 8 + engine 13 + cli 12），无警告报错。

- [ ] **Step 2: 真实模型冒烟（需要 `DMXAPI_API_KEY`，没有 key 时跳过并在汇报里说明）**

```powershell
$env:DMXAPI_API_KEY = "<key>"
uv run lgagent smoke
```

依次输入：

1. `用 Task 并行派两个 subagent，分别算 12+30 和 7+8，然后告诉我两个结果`
2. `/watch`，然后再次输入第 1 条的内容
3. `/trace <id>`，其中 `<id>` 取自上面输出的某条 `[task.started <id>]`
4. `我想订一张机票，先问我出发城市（字符串）和是否需要靠窗（布尔），再总结`

Expected:

- 第 1 条：终端出现两条 `[task.started <id>]`、两条 `[task.finished <id>]`，随后 Agent 回复包含 42 和 15。
- 第 2 条：`watch on` 之后，两个 Subagent 的 `task.delta` / `task.tool_call` / `task.tool_result` 事件带各自的 id 打印出来。
- 第 3 条：打印该 Subagent 的完整过程（`HumanMessage`、`AIMessage`……）；输入不存在的 id 时提示 `! no subagent ...`。
- 第 4 条：出现 `? ... [string]` 提示；回答后出现 `? ... [boolean]` 提示；回答完 Agent 继续回复。
- 在第 4 条的第一个提示处直接 Ctrl+C 退出，再次运行 `uv run lgagent smoke`，立刻回到同一个提示（待答 Form 重启后仍在）。

- [ ] **Step 3: 确认工作区干净**

```powershell
git status --short
```

Expected: 只有计划内的文件；`.venv/`、`sessions.db`、`__pycache__/` 被忽略。

---

## 修订记录（首轮代码审查后）

1. **Subagent 文本不再混进 `messages` 流**：`Engine._run` 只放行 `langgraph_node == "agent"` 的 `messages` 事件；新增测试 `test_the_messages_stream_carries_only_the_agent_reply`（引擎用例变为 14 个，全量 34 个）。
2. **`task` 节点**：Subagent 流里没有任何 `subagent` 更新时，抛 `RuntimeError("Subagent produced no answer")`，由原有 `except` 变成 `task.failed` 与错误工具结果，不再崩 Run。
3. **命名**：与 `CONTEXT.md` 一致，`worker` 全部改为 `subagent`（`subagent.py`、`build_subagent`、`SUBAGENT_PROMPT`、节点名 `"subagent"`、`is_subagent`）。上文各任务里的代码块仍是首版写法，以仓库中的实现为准。