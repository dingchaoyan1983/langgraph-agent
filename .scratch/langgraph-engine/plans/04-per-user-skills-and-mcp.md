# 04: 按用户隔离的 Skill 和 MCP

**Goal:** 引擎按 `user_id` 加载 Skill 和 MCP 服务：每个用户看到「全局的 + 自己的」，别的用户的读不到；Session 归属于第一个向它发消息的用户。

**Architecture:** 所有 `Engine` 方法带 `user_id`，`_check_user` 校验格式和归属（归属存在图状态的 `user_id` 键里，随 checkpoint 持久化）。每次 `send` / `reply` / `cancel` / `resume` 开始时（即每个 Run 的开头，以及被 Form 暂停的 Run 继续的那一次），`Catalog.toolset(user_id)` 读 `root/global/` 和 `root/users/<user_id>/` 下的 `skills/` 与 `mcp.json`，产出一个 `Toolset`（内置 `add` + 可选的 `Skill` 工具 + MCP 工具），放进 `config["configurable"]["toolset"]`；主图和 Subagent 图的 `agent`、`tools` 节点都从 `config` 取工具，不再用模块级常量。MCP 连接由 `McpPool` 按 (用户, 服务名, 配置哈希) 缓存，每个连接由一个专属任务持有，随 `Engine.open` 退出关闭。

**Tech Stack:** Python 3.12、LangGraph 1.2、`langchain-mcp-adapters` 0.3.2（带入 `mcp` 1.30）、`pyyaml`、pytest + pytest-asyncio。测试只用 `FakeModel` 和 `tests/mcp_server.py` 这个本地假 MCP 服务。

**Spec:** 无独立 spec 文件，以本次对话里 grilling 得到并经你确认的共识清单为准（下面的 Global Constraints 是它的逐条抄录）。

**Ticket:** 无。

**Global Constraints:**

- 范围：之前决定的"不做 Workspace、HTTP/SSE、鉴权、MCP OAuth"保持不变；新增"按用户隔离的 MCP 和 Skill"。引擎信任调用方传来的 `user_id`，不做认证。MCP OAuth 是计划 05。
- 用户：所有对外方法（`send`、`reply`、`cancel`、`resume`、`subscribe`、`messages`、`pending_form`、`interrupted`、`subagent_messages`）必填关键字参数 `user_id`，格式 `[A-Za-z0-9_-]{1,64}`（它会进文件路径）。Session 在第一次 `send` 时绑定用户，别的用户访问抛 `WrongUser`；格式不对抛 `InvalidUserId`。两者都是调用方的错误，不记成 `run failed`。
- 存储：`Engine.open(..., root=目录)`，结构 `root/global/{mcp.json,skills/<name>/SKILL.md}` 和 `root/users/<user_id>/{mcp.json,skills/<name>/SKILL.md}`；引擎只读；每次 `send` / `reply` / `cancel` / `resume` 开始前重新读取；同名时个人优先。不给 `root` 时只有内置工具。
- Skill：只有至少一个可见 Skill 时才有 `Skill` 工具；工具描述里每个 Skill 的 `description` 折成一行并截断到 300 个字符。目录名 `[a-z0-9-]{1,64}`，frontmatter 的 `name` 等于目录名，`description` 必填，`SKILL.md` 不超过 64KB；每个 Skill 不超过 500 个文件、2MB；不合格的跳过并记 warning。`Skill(name)` 返回正文（去掉 frontmatter）和其他文件清单；`Skill(name, file=...)` 读目录内一个 UTF-8 文本文件，单个不超过 64KB，不跟随符号链接，路径不能离开该目录。脚本只能读源码，不能执行。
- MCP：传输支持 `streamable_http`（可带静态 `headers`）和 `stdio`；`stdio` 只允许在全局配置；个人服务必须 `https` 且解析到公网地址（`allow_private_urls=True` 关闭这个检查，同时允许 `http`，仅用于测试）。个人配置里写 `{"disabled": true}` 可为自己关掉同名全局服务。工具名 `{server}_{tool}`，名字不合法（`[A-Za-z0-9_-]{1,64}`）或重名的工具跳过并记 warning，内置工具优先，其余先到先得。返回内容只取文本块，非文本块变成 `[image omitted]` 这类占位。连不上的服务跳过并记 warning，凭据（请求头）不进日志和错误消息。连接在用户第一次有 Run 时才建立，按 (用户, 服务名, 配置哈希) 缓存，由专属任务持有，`Engine.open` 退出时关闭；不做空闲回收。
- Subagent：能用 `Skill` 和 MCP 工具；`Task`、`AskForm` 仍然只属于主 Agent。
- 不做：按工具的审批、空闲回收、沙箱执行脚本、Skill/MCP 的上传管理接口、`oauth`。
- 注释和标识符用英文，说明文字用中文；`shortcut:` 注释标明已知限制。

**与共识清单相比的两处细化（请审阅时留意）：**

1. 清单写"连不上的服务不重试"。实现里改成**失败后 60 秒内不重试，之后下一个 Run 会重试一次**，否则一次瞬时故障会让该服务在引擎重启前一直不可用，而一直重试又会让每个 Run 都白等一次连接超时（15 秒）。
2. `allow_private_urls=True` 除了放开私网地址，也放开 `http`，因为测试用的本地假服务没有 TLS。

**已验证的事实（写计划前在工作区做了原型，已还原）：**

- 把不可序列化的 `Toolset` 放进 `config["configurable"]` 不影响 checkpoint，`durability="sync"` 下原有 54 个测试全部通过。
- `load_mcp_tools(session, server_name=..., tool_name_prefix=True)` 返回的 `ainvoke` 结果是内容块列表：文本是 `[{"type": "text", "text": ..., "id": ...}]`，图片是 `{"type": "image", "base64": ..., "mime_type": ...}`。
- MCP 常驻会话是 `async with` 上下文，必须由进入它的任务来退出，而引擎的 Run 跑在后台任务里，所以每个连接由 `_Connection` 的专属任务持有；从 `Engine.open` 退出（另一个任务）关闭它的测试通过。
- 在 Windows 上没有权限创建文件符号链接，测试里目录链接用 junction 覆盖，文件符号链接的用例在没有权限时自动 skip（在有权限的机器上会运行）。
- 真实模型回归（DMX，通过 CLI）已跑通：alice 的会话里模型调用了全局 MCP 的 `weather_whoami`、`Skill(name="antd")` 和 `Skill(name="antd", file="references/table.md")`；bob 看不到 alice 的 antd Skill，但能用全局 MCP；bob 打开 alice 的 Session 得到 `WrongUser`。
- 你本机 `lims-frontend/.agents/skills` 下的 33 个 Skill 全部能被加载，其中 `antd`（75 个文件、108KB）通过上限检查。

**已知限制（有意不做）：**

- MCP 连接中途断开，要到下一个 Run 开始才会重连；服务从配置里删掉后，已建立的连接保持到引擎关闭。
- 同一用户的多个 Session 共享同一个 MCP 连接。
- 个人 URL 的检查发生在连接前，不防 DNS 重绑定和重定向。
- 有副作用的 MCP 工具在 `resume` 时会重复执行（与内置工具的已知限制相同）。
- 个人 `mcp.json` 里的请求头明文存放在磁盘上。
- 每次 `send` / `reply` / `cancel` / `resume` 开始时重读并遍历 Skill 目录（本机 33 个 Skill 约 89 毫秒，会占用事件循环）；Skill 很多、很大或放在网络盘上时要按修改时间加缓存。
- 所有可见 Skill 的名字和描述（每个至多 300 字符）都在 `Skill` 工具的描述里，每次调用 LLM 都会带上（本机 33 个约 6,200 字符、1,800 token）；Skill 到几百个时要换成按需搜索。

**Checks:** 项目没有类型检查，只跑测试：`uv run pytest -q`（全量）以及每个任务列出的聚焦文件。注意 `tests/test_mcp_pool.py` 和 `tests/test_users.py` 会启动 Python 子进程，各需 10 到 15 秒。

**浏览器验证：** 本计划没有界面改动，全部可以用单元测试、集成测试和 CLI 回归证明，不需要浏览器验证。

**怎么读下面的步骤：** 新文件给出完整内容；已有文件给出 `diff`：`-` 开头的是要删除的原文，`+` 开头的是新增，空格开头的是上下文。每个任务都先写测试并看它失败，再写实现，再跑通。

---

## Task 1: 工具集：按 Run 取工具，并规范化工具返回内容

**Files:**

- Modify: `pyproject.toml`、`uv.lock`（新增依赖）
- Create: `tests/test_tools.py`
- Modify: `src/lgagent/tools.py`、`src/lgagent/graph.py`、`src/lgagent/subagent.py`、`src/lgagent/engine.py`

**Interfaces:**

- Produces: `Toolset(tools: list[BaseTool])`，属性 `.tools`、`.by_name`；`call_tool(toolset, call: dict) -> ToolMessage`（未知工具、工具异常都变成 `status="error"` 的结果，非文本块变成 `[<type> omitted]`）；`TOOLS`（内置工具列表，仍是 `[add]`）。
- 图节点从 `config["configurable"]["toolset"]` 读工具；`Engine._drive` 目前放进 `Toolset(TOOLS)`（Task 4 才换成按用户的）。

**Checks:**

- `uv run pytest -q tests/test_tools.py`
- `uv run pytest -q`

- [ ] **Step 1: 加依赖**

```powershell
uv add langchain-mcp-adapters pyyaml
```

Expected: `pyproject.toml` 的 `dependencies` 多出 `langchain-mcp-adapters>=0.3.2` 和 `pyyaml>=6.0.4`；`uv pip list` 里能看到 `langchain-mcp-adapters 0.3.2`、`mcp 1.30.0`。

- [ ] **Step 2: 写失败的测试**

创建 `tests/test_tools.py`：

```python
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from lgagent.tools import TOOLS, Toolset, call_tool


def make(name, result=None, error=None):
    def run():
        if error:
            raise error
        return result

    return StructuredTool.from_function(func=run, name=name, description="test tool")


async def call(toolset, name, args=None) -> ToolMessage:
    return await call_tool(toolset, {"id": "c1", "name": name, "args": args or {}})


async def test_a_plain_tool_result_becomes_text():
    message = await call(Toolset(TOOLS), "add", {"a": 2, "b": 3})
    assert (message.content, message.status, message.tool_call_id, message.name) == ("5", "success", "c1", "add")


async def test_text_blocks_are_joined_and_other_blocks_become_a_placeholder():
    blocks = [{"type": "text", "text": "one"}, {"type": "image", "data": "xx"}, {"type": "text", "text": "two"}]
    message = await call(Toolset([make("m", blocks)]), "m")
    assert message.content == "one\n[image omitted]\ntwo"


async def test_an_unknown_tool_is_an_error_result():
    message = await call(Toolset(TOOLS), "nope")
    assert (message.content, message.status) == ("Unknown tool: nope", "error")


async def test_a_failing_tool_is_an_error_result():
    message = await call(Toolset([make("m", error=RuntimeError("boom"))]), "m")
    assert (message.content, message.status) == ("Tool failed: boom", "error")
```

Expected: 还没有实现。

- [ ] **Step 3: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_tools.py
```

Expected: 收集阶段报 `ImportError: cannot import name 'Toolset' from 'lgagent.tools'`。

- [ ] **Step 4: 实现 `tools.py`（整文件替换）**

```python
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .forms import FormField


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


TOOLS = [add]


class Toolset:
    """The tools one Run may call: the built-ins plus whatever the user's Skills and MCP servers add."""

    def __init__(self, tools: list[BaseTool]):
        self.tools = list(tools)
        self.by_name = {t.name: t for t in self.tools}


def _block_text(block) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return f"[{block.get('type', 'content') if isinstance(block, dict) else 'content'} omitted]"


def _text(content) -> str:
    return "\n".join(_block_text(b) for b in content) if isinstance(content, list) else str(content)


async def call_tool(toolset: Toolset, call: dict) -> ToolMessage:
    """Run one tool call; a failure becomes an error result the model can read, never an exception."""
    tool = toolset.by_name.get(call["name"])
    if tool is None:
        return ToolMessage(f"Unknown tool: {call['name']}", tool_call_id=call["id"], name=call["name"], status="error")
    try:
        content, status = _text(await tool.ainvoke(call["args"])), "success"
    except Exception as err:
        content, status = f"Tool failed: {err}", "error"
    return ToolMessage(content, tool_call_id=call["id"], name=call["name"], status=status)


class Task(BaseModel):
    """Delegate a self-contained task to a subagent and receive its result. The subagent cannot see this conversation."""

    description: str = Field(description="Short title, 3-5 words")
    prompt: str = Field(description="Complete, self-contained instructions for the subagent")


class AskForm(BaseModel):
    """Ask the user questions and wait for the answers. Use it when you need information only the user can provide."""

    fields: list[FormField]
```

- [ ] **Step 5: 让主图从 `config` 取工具**

```diff
# src/lgagent/graph.py
@@ -19,7 +19,7 @@ from .events import (
     task_event,
 )
 from .subagent import build_subagent, subagent_thread
-from .tools import TOOLS, TOOLS_BY_NAME, AskForm, Task
+from .tools import AskForm, Task, call_tool

 logger = logging.getLogger(__name__)

@@ -43,10 +43,10 @@ def _tool_message(call: dict, content: str, *, error: bool = False) -> dict:


 def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_timeout: float):
-    bound = model.bind_tools([AskForm, Task, *TOOLS])
     subagent = build_subagent(model, checkpointer)

-    async def agent(state: MessagesState):
+    async def agent(state: MessagesState, config: RunnableConfig):
+        bound = model.bind_tools([AskForm, Task, *config["configurable"]["toolset"].tools])
         return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *state["messages"]])]}

     def route(state: MessagesState):
@@ -55,15 +55,8 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
             return END
         return [Send(NODE_OF_TOOL.get(c["name"], "tools"), {"call": c}) for c in calls]

-    async def tools(payload: dict):
-        call = payload["call"]
-        tool = TOOLS_BY_NAME.get(call["name"])
-        if tool is None:
-            return _tool_message(call, f"Unknown tool: {call['name']}", error=True)
-        try:
-            return _tool_message(call, str(await tool.ainvoke(call["args"])))
-        except Exception as err:
-            return _tool_message(call, f"Tool failed: {err}", error=True)
+    async def tools(payload: dict, config: RunnableConfig):
+        return {"messages": [await call_tool(config["configurable"]["toolset"], payload["call"])]}

     async def task(payload: dict, config: RunnableConfig):
         call = payload["call"]
@@ -80,7 +73,10 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
             async with asyncio.timeout(subagent_timeout):
                 async for mode, chunk in subagent.astream(
                     {"messages": [HumanMessage(spec.prompt)]},
-                    {"configurable": {"thread_id": thread}, "recursion_limit": max_steps},
+                    {
+                        "configurable": {"thread_id": thread, "toolset": config["configurable"]["toolset"]},
+                        "recursion_limit": max_steps,
+                    },
                     stream_mode=["messages", "updates"],
                 ):
                     if mode == "messages":
```

- [ ] **Step 6: Subagent 图也从 `config` 取工具（整文件替换 `src/lgagent/subagent.py`）**

```python
import asyncio

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import tools_condition

from .tools import call_tool

SUBAGENT_PROMPT = (
    "You are a subagent. Complete the task you are given using your tools if needed. "
    "Finish with a concise final answer that contains everything the requester needs."
)


def subagent_thread(session_id: str, subagent_id: str) -> str:
    return f"{session_id}:{subagent_id}"


def build_subagent(model: BaseChatModel, checkpointer):
    async def subagent(state: MessagesState, config: RunnableConfig):
        bound = model.bind_tools(config["configurable"]["toolset"].tools)
        return {"messages": [await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])]}

    async def tools(state: MessagesState, config: RunnableConfig):
        toolset = config["configurable"]["toolset"]
        results = await asyncio.gather(*(call_tool(toolset, c) for c in state["messages"][-1].tool_calls))
        return {"messages": list(results)}

    graph = StateGraph(MessagesState)
    graph.add_node("subagent", subagent)
    graph.add_node("tools", tools)
    graph.add_edge(START, "subagent")
    graph.add_conditional_edges("subagent", tools_condition)
    graph.add_edge("tools", "subagent")
    return graph.compile(checkpointer=checkpointer)
```

- [ ] **Step 7: 引擎把工具集放进 Run 的 `config`**

```diff
# src/lgagent/engine.py
@@ -11,6 +11,7 @@ from langgraph.types import Command
 from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
 from .subagent import subagent_thread
+from .tools import TOOLS, Toolset

 logger = logging.getLogger(__name__)

@@ -212,10 +213,12 @@ class Engine:
         try:
             async with asyncio.timeout(self._run_timeout):
                 graph_input = await build()
+                config = self._config(session_id)
+                config["configurable"]["toolset"] = Toolset(TOOLS)
                 # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                 async for mode, chunk in self._graph.astream(
                     graph_input,
-                    self._config(session_id),
+                    config,
                     stream_mode=["messages", "updates", "custom"],
                     durability="sync",
                 ):
```

- [ ] **Step 8: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_tools.py
uv run pytest -q
```

Expected: `4 passed`；全量 `58 passed`（原有 54 个没有改动，行为不变）。

---

## Task 2: 用户：`user_id` 贯穿引擎，Session 绑定用户

**Files:**

- Modify: `src/lgagent/engine.py`、`src/lgagent/graph.py`、`src/lgagent/cli.py`
- Modify: `tests/test_engine.py`、`tests/test_cli.py`

**Interfaces:**

- Consumes: Task 1 的 `Engine._drive`、`_config`。
- Produces（全部 `user_id` 为必填关键字参数）：`Engine.send(session_id, text, *, user_id)`、`reply(session_id, answer, *, user_id)`、`cancel(session_id, message=None, *, user_id)`、`resume(session_id, *, user_id)`、`subscribe(session_id, *, user_id)`、`messages(session_id, *, user_id)`、`pending_form(session_id, *, user_id)`、`interrupted(session_id, *, user_id)`、`subagent_messages(session_id, subagent_id, *, user_id)`；异常 `WrongUser`、`InvalidUserId`；`State(MessagesState)` 多一个 `user_id: str` 键；`cli.parse_args(argv) -> (session_id, user_id)`。

**Checks:**

- `uv run pytest -q tests/test_engine.py tests/test_cli.py`
- `uv run pytest -q`

- [ ] **Step 1: 批量给现有测试里的引擎调用加上 `user_id=USER`**

现有 `tests/test_engine.py` 里有 62 处 `engine.<方法>(...)` 调用。用一次性脚本（放在仓库外）按语法树精确地在每个调用的右括号前插入 `, user_id=USER`。创建 `C:\Users\daneding\AppData\Local\Temp\opencode\add_user_id.py`：

```python
"""One-off: add `user_id=USER` to every engine call in tests/test_engine.py."""
import ast
import pathlib
import sys

METHODS = {"send", "reply", "cancel", "resume", "subscribe", "messages", "pending_form", "interrupted", "subagent_messages"}
path = pathlib.Path(sys.argv[1])
source = path.read_bytes()
lines = source.split(b"\n")
tree = ast.parse(source)
edits = []
for node in ast.walk(tree):
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "engine"
        and node.func.attr in METHODS
    ):
        edits.append((node.end_lineno - 1, node.end_col_offset - 1))
for line, col in sorted(edits, reverse=True):
    lines[line] = lines[line][:col] + b", user_id=USER" + lines[line][col:]
path.write_bytes(b"\n".join(lines))
print(f"{len(edits)} calls updated")
```

```powershell
uv run python C:\Users\daneding\AppData\Local\Temp\opencode\add_user_id.py tests\test_engine.py
```

Expected: 输出 `62 calls updated`；文件的换行风格（CRLF）不变。

- [ ] **Step 2: 在 `tests/test_engine.py` 里导入新异常并定义 `USER`**

```diff
 from fakes import FakeModel, ai, calls, is_subagent
-from lgagent.engine import Engine, FormPending, NoPendingForm, NothingToResume, SessionBusy
+from lgagent.engine import (
+    Engine,
+    FormPending,
+    InvalidUserId,
+    NoPendingForm,
+    NothingToResume,
+    SessionBusy,
+    WrongUser,
+)
 from lgagent.forms import InvalidAnswer

+USER = "alice"
+
```

- [ ] **Step 3: 在 `tests/test_engine.py` 末尾追加用户归属的测试**

```python


async def test_another_user_cannot_touch_a_session(db):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        for attempt in (
            drain(engine.send("s1", "hi", user_id="bob")),
            drain(engine.resume("s1", user_id="bob")),
            drain(engine.reply("s1", {}, user_id="bob")),
            drain(engine.cancel("s1", user_id="bob")),
            drain(engine.subscribe("s1", user_id="bob")),
            engine.messages("s1", user_id="bob"),
            engine.pending_form("s1", user_id="bob"),
            engine.interrupted("s1", user_id="bob"),
            engine.subagent_messages("s1", "t1", user_id="bob"),
        ):
            with pytest.raises(WrongUser):
                await attempt
        assert last_text(await engine.messages("s1", user_id=USER)) == "hello"


async def test_a_session_stays_with_its_user_after_a_restart(db):
    model = FakeModel(respond=lambda m: ai("hello"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
    async with Engine.open(db, model) as engine:
        with pytest.raises(WrongUser):
            await engine.messages("s1", user_id="bob")
        assert last_text(await engine.messages("s1", user_id=USER)) == "hello"


@pytest.mark.parametrize("bad", ["", "a/b", "..", "a b", "x" * 65])
async def test_a_malformed_user_id_is_rejected(db, bad):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        with pytest.raises(InvalidUserId):
            await engine.messages("s1", user_id=bad)
        with pytest.raises(InvalidUserId):
            await drain(engine.send("s1", "hi", user_id=bad))


async def test_a_wrong_user_is_not_logged_as_a_failed_run(db, caplog):
    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
        await drain(engine.send("s1", "hi", user_id=USER))
        with pytest.raises(WrongUser):
            await drain(engine.send("s1", "hi", user_id="bob"))
    assert not any("run failed" in r.getMessage() for r in caplog.records)
```

- [ ] **Step 4: `tests/test_cli.py` 加命令行参数的测试**

```diff
# tests/test_cli.py
@@ -1,7 +1,7 @@
 import pytest
 from langgraph.errors import GraphRecursionError

-from lgagent.cli import describe, parse_value, show
+from lgagent.cli import describe, parse_args, parse_value, show
 from lgagent.forms import FormField


@@ -47,3 +47,11 @@ async def test_show_reports_a_run_that_hit_a_limit_instead_of_crashing(error, ca

     await show(stream(), watch=False)
     assert f"! run stopped: {type(error).__name__}" in capsys.readouterr().out
+
+
+@pytest.mark.parametrize(
+    "argv, expected",
+    [([], ("default", "default")), (["s1"], ("s1", "default")), (["s1", "--user", "bob"], ("s1", "bob"))],
+)
+def test_parses_the_session_and_the_user(argv, expected):
+    assert parse_args(argv) == expected
```

- [ ] **Step 5: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_engine.py tests/test_cli.py
```

Expected: 两个文件都在收集阶段失败：`ImportError: cannot import name 'InvalidUserId' from 'lgagent.engine'` 和 `cannot import name 'parse_args' from 'lgagent.cli'`。

- [ ] **Step 6: 实现引擎**

```diff
# src/lgagent/engine.py
@@ -1,5 +1,6 @@
 import asyncio
 import logging
+import re
 from collections.abc import AsyncIterator, Awaitable, Callable
 from contextlib import asynccontextmanager

@@ -32,8 +33,18 @@ class NothingToResume(Exception):
     pass


+class WrongUser(Exception):
+    pass
+
+
+class InvalidUserId(Exception):
+    pass
+
+
 # Mistakes by the caller: they reach the subscriber, but are not worth a log record.
-_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer)
+_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId)
+# The id ends up in file paths, so it must not be able to climb out of its folder.
+_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


 class _Run:
@@ -114,26 +125,43 @@ class Engine:
     def _config(self, session_id: str) -> dict:
         return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}

-    async def pending_form(self, session_id: str) -> dict | None:
+    async def _check_user(self, session_id: str, user_id: str) -> None:
+        if not _USER_ID.fullmatch(user_id):
+            raise InvalidUserId(user_id)
+        owner = (await self._graph.aget_state(self._config(session_id))).values.get("user_id")
+        if owner not in (None, user_id):
+            raise WrongUser(session_id)
+
+    async def _pending_form(self, session_id: str) -> dict | None:
         state = await self._graph.aget_state(self._config(session_id))
         return next((i.value for t in state.tasks for i in t.interrupts), None)

-    async def messages(self, session_id: str) -> list[BaseMessage]:
+    async def _messages(self, session_id: str) -> list[BaseMessage]:
         return (await self._graph.aget_state(self._config(session_id))).values.get("messages", [])

-    async def subagent_messages(self, session_id: str, subagent_id: str) -> list[BaseMessage]:
-        return await self.messages(subagent_thread(session_id, subagent_id))
+    async def pending_form(self, session_id: str, *, user_id: str) -> dict | None:
+        await self._check_user(session_id, user_id)
+        return await self._pending_form(session_id)
+
+    async def messages(self, session_id: str, *, user_id: str) -> list[BaseMessage]:
+        await self._check_user(session_id, user_id)
+        return await self._messages(session_id)
+
+    async def subagent_messages(self, session_id: str, subagent_id: str, *, user_id: str) -> list[BaseMessage]:
+        await self._check_user(session_id, user_id)
+        return await self._messages(subagent_thread(session_id, subagent_id))

     async def _unanswered_calls(self, session_id: str) -> list[dict]:
         """Tool calls of the last AI message that have no result and are not waiting on a Form: what a killed Run leaves behind."""
-        if await self.pending_form(session_id):
+        if await self._pending_form(session_id):
             return []
-        messages = await self.messages(session_id)
+        messages = await self._messages(session_id)
         answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
         last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
         return [c for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]

-    async def interrupted(self, session_id: str) -> bool:
+    async def interrupted(self, session_id: str, *, user_id: str) -> bool:
+        await self._check_user(session_id, user_id)
         return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

     async def _abandon(self, session_id: str) -> None:
@@ -150,24 +178,27 @@ class Engine:
             ]
             await self._graph.aupdate_state(self._config(session_id), {"messages": notes}, as_node="tools")

-    async def subscribe(self, session_id: str) -> AsyncIterator[tuple]:
+    async def subscribe(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
         """Follow the Session's in-flight Run from its start; yields nothing when no Run is in flight."""
+        await self._check_user(session_id, user_id)
         run = self._runs.get(session_id)
         if run:
             async for item in run.follow():
                 yield item

-    def send(self, session_id: str, text: str) -> AsyncIterator[tuple]:
+    def send(self, session_id: str, text: str, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
-            if await self.pending_form(session_id):
+            await self._check_user(session_id, user_id)
+            if await self._pending_form(session_id):
                 raise FormPending(session_id)
             await self._abandon(session_id)
-            return {"messages": [HumanMessage(text)]}
+            return {"messages": [HumanMessage(text)], "user_id": user_id}

-        return self._run(session_id, build)
+        return self._run(session_id, user_id, build)

-    def resume(self, session_id: str) -> AsyncIterator[tuple]:
+    def resume(self, session_id: str, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
+            await self._check_user(session_id, user_id)
             calls = await self._unanswered_calls(session_id)
             if not calls:
                 raise NothingToResume(session_id)
@@ -176,39 +207,41 @@ class Engine:
                 await self._saver.adelete_thread(subagent_thread(session_id, call["id"]))
             return None

-        return self._run(session_id, build)
+        return self._run(session_id, user_id, build)

-    def reply(self, session_id: str, answer: dict) -> AsyncIterator[tuple]:
+    def reply(self, session_id: str, answer: dict, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
+            await self._check_user(session_id, user_id)
             form = await self._require_form(session_id)
             fields = [FormField.model_validate(f) for f in form["fields"]]
             return Command(resume={"answer": validate_answer(fields, answer)})

-        return self._run(session_id, build)
+        return self._run(session_id, user_id, build)

-    def cancel(self, session_id: str, message: str | None = None) -> AsyncIterator[tuple]:
+    def cancel(self, session_id: str, message: str | None = None, *, user_id: str) -> AsyncIterator[tuple]:
         async def build():
+            await self._check_user(session_id, user_id)
             await self._require_form(session_id)
             return Command(resume={"cancelled": message or "User cancelled this question"})

-        return self._run(session_id, build)
+        return self._run(session_id, user_id, build)

     async def _require_form(self, session_id: str) -> dict:
-        form = await self.pending_form(session_id)
+        form = await self._pending_form(session_id)
         if form is None:
             raise NoPendingForm(session_id)
         return form

     # The Run lives in its own task, so a subscriber leaving never cancels it.
-    async def _run(self, session_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
+    async def _run(self, session_id: str, user_id: str, build: Callable[[], Awaitable[object]]) -> AsyncIterator[tuple]:
         if session_id in self._runs:
             raise SessionBusy(session_id)
         run = self._runs[session_id] = _Run()
-        run.task = asyncio.create_task(self._drive(session_id, run, build))
+        run.task = asyncio.create_task(self._drive(session_id, user_id, run, build))
         async for item in run.follow():
             yield item

-    async def _drive(self, session_id: str, run: _Run, build: Callable[[], Awaitable[object]]) -> None:
+    async def _drive(self, session_id: str, user_id: str, run: _Run, build: Callable[[], Awaitable[object]]) -> None:
         error = None
         try:
             async with asyncio.timeout(self._run_timeout):
```

- [ ] **Step 7: 图状态记录用户**

```diff
# src/lgagent/graph.py
@@ -23,6 +23,10 @@ from .tools import AskForm, Task, call_tool

 logger = logging.getLogger(__name__)

+
+class State(MessagesState):
+    user_id: str
+
 AGENT_PROMPT = (
     "You are a helpful assistant. Reply in the language the user writes in.\n"
     "Use AskForm to ask the user for information only they can provide.\n"
@@ -111,7 +115,7 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
             return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", error=True)
         return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False))

-    graph = StateGraph(MessagesState)
+    graph = StateGraph(State)
     graph.add_node("agent", agent)
     graph.add_node("tools", tools)
     graph.add_node("task", task)
```

- [ ] **Step 8: CLI 接收 `--user`**

```diff
# src/lgagent/cli.py
@@ -1,3 +1,4 @@
+import argparse
 import asyncio
 import logging
 import sys
@@ -5,7 +6,7 @@ import sys
 from langgraph.errors import GraphRecursionError

 from . import events
-from .engine import Engine, NothingToResume
+from .engine import Engine, InvalidUserId, NothingToResume, WrongUser
 from .events import TASK_LIFECYCLE
 from .forms import FormField, InvalidAnswer
 from .models import make_model
@@ -81,21 +82,25 @@ async def show(stream, watch: bool) -> None:
     print()


-async def trace(engine: Engine, session_id: str, subagent_id: str) -> None:
-    messages = await engine.subagent_messages(session_id, subagent_id)
+async def trace(engine: Engine, session_id: str, user_id: str, subagent_id: str) -> None:
+    messages = await engine.subagent_messages(session_id, subagent_id, user_id=user_id)
     if not messages:
         print(f"! no subagent {subagent_id!r} in this session")
     for message in messages:
         print(f"{type(message).__name__}: {message.text or message.tool_calls}")


-async def main(session_id: str) -> None:
+async def main(session_id: str, user_id: str) -> None:
     watch = False
     async with Engine.open(DB_PATH, make_model()) as engine:
-        if await engine.interrupted(session_id):
-            print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
+        try:
+            if await engine.interrupted(session_id, user_id=user_id):
+                print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
+        except (WrongUser, InvalidUserId) as err:
+            print(f"! {type(err).__name__}: {err}")
+            return
         while True:
-            form = await engine.pending_form(session_id)
+            form = await engine.pending_form(session_id, user_id=user_id)
             if form is None:
                 text = await ask("> ")
                 command, _, arg = text.strip().partition(" ")
@@ -105,25 +110,33 @@ async def main(session_id: str) -> None:
                     watch = not watch
                     print(f"watch {'on' if watch else 'off'}")
                 elif command == "/trace":
-                    await trace(engine, session_id, arg.strip())
+                    await trace(engine, session_id, user_id, arg.strip())
                 elif command == "/resume":
                     try:
-                        await show(engine.resume(session_id), watch)
+                        await show(engine.resume(session_id, user_id=user_id), watch)
                     except NothingToResume:
                         print("! nothing to resume")
                 else:
-                    await show(engine.send(session_id, text), watch)
+                    await show(engine.send(session_id, text, user_id=user_id), watch)
                 continue
             answer = await prompt_form([FormField.model_validate(f) for f in form["fields"]])
             if answer is None:
-                await show(engine.cancel(session_id), watch)
+                await show(engine.cancel(session_id, user_id=user_id), watch)
                 continue
             try:
-                await show(engine.reply(session_id, answer), watch)
+                await show(engine.reply(session_id, answer, user_id=user_id), watch)
             except InvalidAnswer as err:
                 print(f"! {err}")


+def parse_args(argv: list[str]) -> tuple[str, str]:
+    parser = argparse.ArgumentParser(prog="lgagent")
+    parser.add_argument("session", nargs="?", default="default")
+    parser.add_argument("--user", default="default")
+    args = parser.parse_args(argv)
+    return args.session, args.user
+
+
 def run() -> None:
     logging.basicConfig(level=logging.WARNING)
-    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "default"))
+    asyncio.run(main(*parse_args(sys.argv[1:])))
```

- [ ] **Step 9: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_engine.py tests/test_cli.py
uv run pytest -q
```

Expected: engine 35 个、cli 17 个通过；全量 `69 passed`。

---

## Task 3: Skill 的读取与 `Skill` 工具

**Files:**

- Create: `src/lgagent/skills.py`
- Create: `tests/test_skills.py`

**Interfaces:**

- Consumes: `pyyaml`（Task 1 已加）。
- Produces: `load_skills(*roots: Path) -> dict[str, Skill]`（后面的 root 按名字覆盖前面的）；`Skill(name, description, directory)`，方法 `files() -> list[str]`、`read(file: str | None = None) -> str`（出错抛 `ValueError`，消息不含绝对路径和文件内容）；`skill_tool(skills) -> StructuredTool`（名字 `Skill`，参数 `name`、可选 `file`）；常量 `MAX_FILE_BYTES`、`MAX_SKILL_BYTES`、`MAX_SKILL_FILES`、`LISTED_DESCRIPTION_CHARS`。

**Checks:**

- `uv run pytest -q tests/test_skills.py`
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_skills.py`：

```python
import os
import subprocess

import pytest

from lgagent.skills import MAX_FILE_BYTES, load_skills, skill_tool


def make_skill(root, name, *, description="Does a thing.", body="Instructions.", files=None, header_name=None):
    folder = root / name
    folder.mkdir(parents=True)
    header = f"---\nname: {header_name or name}\ndescription: {description}\n---\n"
    (folder / "SKILL.md").write_text(header + body, encoding="utf-8")
    for rel, text in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def test_loads_a_valid_skill(tmp_path):
    make_skill(tmp_path, "antd", description="Ant Design\n  reference.")
    skills = load_skills(tmp_path)
    assert list(skills) == ["antd"]
    assert skills["antd"].description == "Ant Design reference."


def test_a_later_root_overrides_an_earlier_one(tmp_path):
    make_skill(tmp_path / "global", "antd", body="global")
    make_skill(tmp_path / "personal", "antd", body="personal")
    make_skill(tmp_path / "global", "other")
    skills = load_skills(tmp_path / "global", tmp_path / "personal")
    assert sorted(skills) == ["antd", "other"]
    assert skills["antd"].read() == "personal"


def test_a_missing_root_is_fine(tmp_path):
    assert load_skills(tmp_path / "nope") == {}


def invalid_cases():
    yield "Bad_Name", lambda r: make_skill(r, "Bad_Name")
    yield "name mismatch", lambda r: make_skill(r, "one", header_name="two")
    yield "no description", lambda r: make_skill(r, "one", description="''")
    yield "no frontmatter", lambda r: (r / "one").mkdir() or (r / "one" / "SKILL.md").write_text("just text")
    yield "no SKILL.md", lambda r: (r / "one").mkdir()
    yield "big SKILL.md", lambda r: make_skill(r, "one", body="x" * (MAX_FILE_BYTES + 1))
    yield "too many files", lambda r: make_skill(r, "one", files={f"f{i}.md": "" for i in range(501)})
    yield "too big", lambda r: make_skill(r, "one", files={f"f{i}.md": "x" * 70_000 for i in range(31)})


@pytest.mark.parametrize("build", [c[1] for c in invalid_cases()], ids=[c[0] for c in invalid_cases()])
def test_an_invalid_skill_is_skipped_and_the_rest_still_load(tmp_path, build, caplog):
    build(tmp_path)
    make_skill(tmp_path, "good")
    assert list(load_skills(tmp_path)) == ["good"]
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_skill_with_many_reference_files_loads(tmp_path):
    make_skill(tmp_path, "antd", files={f"references/c{i}.md": "card" for i in range(74)})
    assert list(load_skills(tmp_path)) == ["antd"]


def test_reading_the_skill_gives_the_body_without_frontmatter_and_lists_other_files(tmp_path):
    make_skill(tmp_path, "antd", body="Read the index.", files={"references/index.md": "i", "scripts/run.py": "print()"})
    text = load_skills(tmp_path)["antd"].read()
    assert text.startswith("Read the index.")
    assert "---" not in text
    assert "- references/index.md" in text and "- scripts/run.py" in text
    assert "SKILL.md" not in text.split("Other files", 1)[1]


def test_a_skill_without_other_files_lists_none(tmp_path):
    make_skill(tmp_path, "plain", body="Only this.")
    assert load_skills(tmp_path)["plain"].read() == "Only this."


def test_reads_a_file_inside_the_skill(tmp_path):
    make_skill(tmp_path, "antd", files={"references/table.md": "table card"})
    skill = load_skills(tmp_path)["antd"]
    assert skill.read("references/table.md") == "table card"
    assert skill.read("references\\table.md") == "table card"


@pytest.mark.parametrize(
    "file",
    ["../secret.txt", "references/../../secret.txt", "..\\secret.txt", "/etc/passwd", "C:/secret.txt", "C:secret.txt", "", "references", "nope.md"],
)
def test_a_path_that_leaves_the_skill_or_misses_is_rejected(tmp_path, file):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd", files={"references/table.md": "t"})
    with pytest.raises(ValueError) as err:
        load_skills(tmp_path / "skills")["antd"].read(file)
    assert "TOPSECRET" not in str(err.value) and str(tmp_path) not in str(err.value)


def test_a_file_over_the_size_limit_or_not_utf8_is_rejected(tmp_path):
    make_skill(tmp_path, "antd", files={"big.md": "x" * (MAX_FILE_BYTES + 1)})
    (tmp_path / "antd" / "bin.dat").write_bytes(b"\xff\xfe\x00\x80")
    skill = load_skills(tmp_path)["antd"]
    for file in ("big.md", "bin.dat"):
        with pytest.raises(ValueError):
            skill.read(file)


def link_dir(link, target):
    """A symlink to a folder, or on Windows without the privilege for that, a junction."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("cannot create symlinks here")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def test_a_linked_folder_is_neither_listed_nor_readable(tmp_path):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd")
    link_dir(tmp_path / "skills" / "antd" / "linked-dir", tmp_path)
    skill = load_skills(tmp_path / "skills")["antd"]
    assert skill.read() == "Instructions."
    with pytest.raises(ValueError):
        skill.read("linked-dir/secret.txt")


def test_a_symlinked_file_is_neither_listed_nor_readable(tmp_path):
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    make_skill(tmp_path / "skills", "antd")
    try:
        os.symlink(tmp_path / "secret.txt", tmp_path / "skills" / "antd" / "link.txt")
    except OSError:
        pytest.skip("cannot create symlinks here")
    skill = load_skills(tmp_path / "skills")["antd"]
    assert skill.read() == "Instructions."
    with pytest.raises(ValueError):
        skill.read("link.txt")


def test_the_tool_lists_skills_with_shortened_descriptions_and_loads_them(tmp_path):
    make_skill(tmp_path, "antd", description="word " * 100, body="antd body")
    make_skill(tmp_path, "tiny", description="short one")
    tool = skill_tool(load_skills(tmp_path))
    assert tool.name == "Skill"
    listing = [line for line in tool.description.splitlines() if line.startswith("- ")]
    assert listing[1] == "- tiny: short one"
    assert len(listing[0]) <= len("- antd: ") + 300 and listing[0].endswith("…")
    assert tool.invoke({"name": "antd"}) == "antd body"


def test_the_tool_rejects_an_unknown_skill_and_names_the_known_ones(tmp_path):
    make_skill(tmp_path, "antd")
    with pytest.raises(ValueError, match="Unknown skill: nope. Available: antd"):
        skill_tool(load_skills(tmp_path)).invoke({"name": "nope"})
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_skills.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.skills'`。

- [ ] **Step 3: 实现 `src/lgagent/skills.py`**

```python
import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

NAME = re.compile(r"[a-z0-9-]{1,64}")
MAX_FILE_BYTES = 64 * 1024
MAX_SKILL_BYTES = 2 * 1024 * 1024
MAX_SKILL_FILES = 500
LISTED_DESCRIPTION_CHARS = 300


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _frontmatter(text: str) -> tuple[dict, str]:
    """Split a SKILL.md into its YAML header and its body."""
    if not text.startswith("---"):
        raise ValueError("SKILL.md has no frontmatter")
    _, header, body = text.split("---", 2)
    meta = yaml.safe_load(header)
    if not isinstance(meta, dict):
        raise ValueError("SKILL.md frontmatter is not a mapping")
    return meta, body.strip()


def _walk(directory: Path) -> Iterator[Path]:
    """Every regular file under the folder; links are never followed, so nothing outside it is reachable."""
    for dirpath, dirnames, filenames in os.walk(directory):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not _is_link(here / d)]
        for name in filenames:
            if not _is_link(here / name):
                yield here / name


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    directory: Path

    def files(self) -> list[str]:
        relative = (p.relative_to(self.directory).as_posix() for p in _walk(self.directory))
        return sorted(f for f in relative if f != "SKILL.md")

    def read(self, file: str | None = None) -> str:
        """The skill's instructions, or one file inside its folder."""
        if file is not None:
            return self._text(self._resolve(file))
        _, body = _frontmatter(self._text(self.directory / "SKILL.md"))
        others = self.files()
        if not others:
            return body
        return body + "\n\nOther files in this skill (read one with the `file` argument):\n" + "\n".join(f"- {f}" for f in others)

    def _resolve(self, file: str) -> Path:
        normalized = file.replace("\\", "/")
        parts = PurePosixPath(normalized).parts
        if not parts or normalized.startswith("/") or any(p == ".." or ":" in p for p in parts):
            raise ValueError(f"Invalid file path: {file}")
        path = self.directory
        for part in parts:
            path = path / part
            if _is_link(path):
                raise ValueError(f"Invalid file path: {file}")
        if not path.is_file():
            raise ValueError(f"No such file in skill {self.name}: {file}")
        return path

    def _text(self, path: Path) -> str:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"{path.name} is over {MAX_FILE_BYTES // 1024}KB")
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{path.name} is not a UTF-8 text file") from None


def _load(directory: Path) -> Skill | None:
    try:
        if not NAME.fullmatch(directory.name):
            raise ValueError("folder name must match [a-z0-9-]{1,64}")
        manifest = directory / "SKILL.md"
        if _is_link(manifest) or not manifest.is_file():
            raise ValueError("no SKILL.md")
        if manifest.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("SKILL.md is over 64KB")
        meta, _ = _frontmatter(manifest.read_text(encoding="utf-8"))
        if meta.get("name") != directory.name:
            raise ValueError("frontmatter name must equal the folder name")
        description = meta.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("frontmatter needs a description")
        files = list(_walk(directory))
        if len(files) > MAX_SKILL_FILES or sum(f.stat().st_size for f in files) > MAX_SKILL_BYTES:
            raise ValueError("over the 500 files / 2MB limit")
    except (ValueError, OSError, UnicodeDecodeError, yaml.YAMLError) as err:
        logger.warning("skill %s skipped: %s", directory.name, err)
        return None
    return Skill(directory.name, " ".join(description.split()), directory)


def load_skills(*roots: Path) -> dict[str, Skill]:
    """Skills found under each root, a later root overriding an earlier one by name."""
    skills: dict[str, Skill] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for directory in sorted(root.iterdir()):
            if directory.is_dir() and not _is_link(directory) and (skill := _load(directory)):
                skills[skill.name] = skill
    return skills


class SkillArgs(BaseModel):
    name: str = Field(description="Name of the skill to load")
    file: str | None = Field(
        default=None,
        description="Path of a file inside the skill, relative to its folder. Omit to read the skill's instructions.",
    )


def _shorten(text: str) -> str:
    return text if len(text) <= LISTED_DESCRIPTION_CHARS else text[: LISTED_DESCRIPTION_CHARS - 1] + "…"


def skill_tool(skills: dict[str, Skill]) -> StructuredTool:
    def load(name: str, file: str | None = None) -> str:
        skill = skills.get(name)
        if skill is None:
            raise ValueError(f"Unknown skill: {name}. Available: {', '.join(skills)}")
        return skill.read(file)

    listing = "\n".join(f"- {s.name}: {_shorten(s.description)}" for s in skills.values())
    return StructuredTool.from_function(
        func=load,
        name="Skill",
        description=(
            "Load a skill's instructions when its description matches the task. "
            "The result also lists the skill's other files; pass `file` to read one of them.\n"
            f"Available skills:\n{listing}"
        ),
        args_schema=SkillArgs,
    )
```

- [ ] **Step 4: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_skills.py -rs
uv run pytest -q
```

Expected: `28 passed, 1 skipped`（skip 的是"文件符号链接"用例，没有符号链接权限时自动跳过）；全量 `97 passed, 1 skipped`。

- [ ] **Step 5: 用你真实的 Skill 目录验证（只读，不改任何文件）**

```powershell
uv run python -c "
from pathlib import Path
from lgagent.skills import load_skills
s = load_skills(Path(r'C:\Users\daneding\projects\lims-frontend\.agents\skills'))
a = s['antd']
print(len(s), len(a.files()), a.read('references/index.md')[:28])
"
```

Expected: 打印 `33 74 # Ant Design Component Index`（Skill 数量取决于该目录当时的内容；`antd` 有 74 个其他文件）。

---

## Task 4: 目录结构 `Catalog`：按用户装配 Skill，并接入引擎

**Files:**

- Create: `src/lgagent/catalog.py`
- Create: `tests/test_users.py`
- Modify: `src/lgagent/engine.py`、`tests/fakes.py`

**Interfaces:**

- Consumes: Task 1 的 `Toolset`、`TOOLS`；Task 2 的 `user_id`；Task 3 的 `load_skills`、`skill_tool`。
- Produces: `Catalog(root: Path | None)`，`await catalog.toolset(user_id) -> Toolset`；`Engine.open(..., root: str | Path | None = None)`；`FakeModel.bound: list[list[str]]`（每次 `bind_tools` 记下工具名）。

**Checks:**

- `uv run pytest -q tests/test_users.py`
- `uv run pytest -q`

- [ ] **Step 1: 让 `FakeModel` 记录绑定的工具名**

```diff
# tests/fakes.py
@@ -4,6 +4,7 @@ from collections.abc import Callable
 from langchain_core.language_models import BaseChatModel
 from langchain_core.messages import AIMessage, BaseMessage
 from langchain_core.outputs import ChatGeneration, ChatResult
+from langchain_core.utils.function_calling import convert_to_openai_tool

 from lgagent.subagent import SUBAGENT_PROMPT

@@ -28,12 +29,14 @@ class FakeModel(BaseChatModel):
     seen: list[list[BaseMessage]] = []
     subagent_delay: float = 0
     agent_delay: float = 0
+    bound: list[list[str]] = []

     @property
     def _llm_type(self) -> str:
         return "fake"

     def bind_tools(self, tools, **kwargs):
+        self.bound.append([convert_to_openai_tool(t)["function"]["name"] for t in tools])
         return self

     def _generate(self, messages, stop=None, run_manager=None, **kwargs):
```

- [ ] **Step 2: 写失败的测试**

创建 `tests/test_users.py`：

```python
import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine


async def drain(stream):
    return [item async for item in stream]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def write_skill(root, scope, name, body, description="A skill."):
    folder = root / scope / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf-8")


def calling(tool, args):
    """A model that calls `tool` once and then repeats what came back, status included."""

    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("c1", tool, args))

    return FakeModel(respond=respond)


async def answer(engine, user, session, text="go"):
    await drain(engine.send(session, text, user_id=user))
    return (await engine.messages(session, user_id=user))[-1].text


async def test_without_a_root_the_model_gets_only_the_built_in_tools(db):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert set(model.bound[0]) == {"AskForm", "Task", "add"}


async def test_users_see_the_global_skills_plus_only_their_own(db, root):
    write_skill(root, "global", "shared", "shared body")
    write_skill(root, "users/alice", "mine", "alice body")
    async with Engine.open(db, calling("Skill", {"name": "mine"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:alice body"
        assert await answer(engine, "bob", "s2") == "error:Tool failed: Unknown skill: mine. Available: shared"
        assert await answer(engine, "carol", "s3") == "error:Tool failed: Unknown skill: mine. Available: shared"


async def test_a_user_without_any_skill_gets_no_skill_tool(db, root):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert "Skill" not in model.bound[0]


async def test_a_personal_skill_overrides_a_global_one_of_the_same_name(db, root):
    write_skill(root, "global", "antd", "global body")
    write_skill(root, "users/alice", "antd", "alice body")
    async with Engine.open(db, calling("Skill", {"name": "antd"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:alice body"
        assert await answer(engine, "bob", "s2") == "success:global body"


async def test_skills_are_read_again_at_the_start_of_every_run(db, root):
    write_skill(root, "users/alice", "mine", "v1")
    async with Engine.open(db, calling("Skill", {"name": "mine"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:v1"
        write_skill(root, "users/alice", "mine", "v2")
        assert await answer(engine, "alice", "s1") == "success:v2"


async def test_a_skill_can_read_a_file_inside_itself_but_not_a_neighbours(db, root):
    write_skill(root, "users/alice", "mine", "body")
    (root / "users" / "alice" / "skills" / "mine" / "ref.md").write_text("reference", encoding="utf-8")
    (root / "users" / "alice" / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    async with Engine.open(db, calling("Skill", {"name": "mine", "file": "ref.md"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:reference"
    async with Engine.open(db, calling("Skill", {"name": "mine", "file": "../../secret.txt"}), root=root) as engine:
        text = await answer(engine, "alice", "s2")
        assert text.startswith("error:Tool failed: Invalid file path") and "TOPSECRET" not in text


async def test_a_subagent_can_use_the_users_skills(db, root):
    write_skill(root, "users/alice", "mine", "alice body")

    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].content}")
            return calls(("s1", "Skill", {"name": "mine"}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "sub:alice body"
```

- [ ] **Step 3: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_users.py
```

Expected: 带 `root=` 的 6 个用例失败，原因是 `TypeError: Engine.open() got an unexpected keyword argument 'root'`；"没有 root 时只有内置工具"的用例已经通过。

- [ ] **Step 4: 创建 `src/lgagent/catalog.py`**

```python
from pathlib import Path

from .skills import load_skills, skill_tool
from .tools import TOOLS, Toolset


class Catalog:
    """What each user may use. `root/global` is for everyone, `root/users/<user_id>` for that user only; a personal entry wins over a global one of the same name."""

    def __init__(self, root: Path | None):
        self._root = root

    async def toolset(self, user_id: str) -> Toolset:
        tools = list(TOOLS)
        if self._root:
            skills = load_skills(self._root / "global" / "skills", self._root / "users" / user_id / "skills")
            if skills:
                tools.append(skill_tool(skills))
        return Toolset(tools)
```

- [ ] **Step 5: 引擎持有 `Catalog`，每次 `send` / `reply` / `cancel` / `resume` 开始时取该用户的工具集**

```diff
# src/lgagent/engine.py
@@ -3,16 +3,17 @@ import logging
 import re
 from collections.abc import AsyncIterator, Awaitable, Callable
 from contextlib import asynccontextmanager
+from pathlib import Path

 from langchain_core.language_models import BaseChatModel
 from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
 from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
 from langgraph.types import Command

+from .catalog import Catalog
 from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
 from .subagent import subagent_thread
-from .tools import TOOLS, Toolset

 logger = logging.getLogger(__name__)

@@ -85,9 +86,10 @@ class _Run:


 class Engine:
-    def __init__(self, graph, saver, max_steps: int, run_timeout: float):
+    def __init__(self, graph, saver, catalog: Catalog, max_steps: int, run_timeout: float):
         self._graph = graph
         self._saver = saver
+        self._catalog = catalog
         self._max_steps = max_steps
         self._run_timeout = run_timeout
         # shortcut: in-process registry, valid for a single process; use a shared lock if the engine is ever scaled out.
@@ -100,13 +102,14 @@ class Engine:
         db_path: str,
         model: BaseChatModel,
         *,
+        root: str | Path | None = None,
         max_steps: int = 50,
         run_timeout: float = 600.0,
         subagent_timeout: float = 120.0,
     ) -> AsyncIterator["Engine"]:
         async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
             graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout)
-            engine = cls(graph, saver, max_steps, run_timeout)
+            engine = cls(graph, saver, Catalog(Path(root) if root else None), max_steps, run_timeout)
             try:
                 yield engine
             finally:
@@ -247,7 +250,7 @@ class Engine:
             async with asyncio.timeout(self._run_timeout):
                 graph_input = await build()
                 config = self._config(session_id)
-                config["configurable"]["toolset"] = Toolset(TOOLS)
+                config["configurable"]["toolset"] = await self._catalog.toolset(user_id)
                 # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                 async for mode, chunk in self._graph.astream(
                     graph_input,
```

- [ ] **Step 6: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_users.py
uv run pytest -q
```

Expected: `7 passed`；全量 `104 passed, 1 skipped`。

---

## Task 5: MCP 配置的读取、校验与个人 URL 检查

**Files:**

- Create: `src/lgagent/mcp_config.py`
- Create: `tests/test_mcp_config.py`

**Interfaces:**

- Produces: `McpServer(name: str, connection: dict, personal: bool)`，属性 `.digest`（连接内容的 SHA-256，配置一变就变）；`load_servers(global_path: Path, personal_path: Path) -> list[McpServer]`；`await check_url(url, *, allow_private: bool)`（不合格抛 `ValueError`）。`connection` 是 `langchain-mcp-adapters` 能直接用的字典。

**Checks:**

- `uv run pytest -q tests/test_mcp_config.py`
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_mcp_config.py`：

```python
import json

import pytest

from lgagent.mcp_config import McpServer, check_url, load_servers


def write(path, data):
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "global.json", tmp_path / "personal.json"


def names(servers):
    return [s.name for s in servers]


def test_reads_http_and_stdio_servers_from_the_global_file(paths):
    write(
        paths[0],
        {
            "weather": {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer t"}},
            "math": {"transport": "stdio", "command": "python", "args": ["m.py"], "env": {"A": "1"}, "disabled": False},
        },
    )
    weather, math = load_servers(*paths)
    assert weather == McpServer(
        "weather",
        {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer t"}},
        personal=False,
    )
    assert math.connection == {"transport": "stdio", "command": "python", "args": ["m.py"], "env": {"A": "1"}}


def test_missing_files_mean_no_servers(paths):
    assert load_servers(*paths) == []


@pytest.mark.parametrize("content", ["{not json", "[]", '"text"'])
def test_an_unreadable_file_is_ignored_with_a_warning(paths, content, caplog):
    write(paths[0], content)
    assert load_servers(*paths) == []
    assert any("ignored" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "name, entry",
    [
        ("Bad Name", {"transport": "streamable_http", "url": "https://x.example/mcp"}),
        ("a", "not an object"),
        ("a", {"transport": "sse", "url": "https://x.example/mcp"}),
        ("a", {"transport": "streamable_http"}),
        ("a", {"transport": "streamable_http", "url": "ftp://x.example/mcp"}),
        ("a", {"transport": "streamable_http", "url": "https://x.example/mcp", "headers": {"A": 1}}),
        ("a", {"transport": "stdio"}),
        ("a", {"transport": "stdio", "command": "python", "args": "m.py"}),
        ("a", {"transport": "stdio", "command": "python", "env": {"A": 1}}),
    ],
)
def test_an_invalid_server_is_skipped_with_a_warning_and_the_rest_load(paths, name, entry, caplog):
    write(paths[0], {name: entry, "ok": {"transport": "streamable_http", "url": "https://x.example/mcp"}})
    assert names(load_servers(*paths)) == ["ok"]
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_warning_never_contains_the_servers_credentials(paths, caplog):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "headers": {"A": 1, "Authorization": "TOPSECRET"}}})
    load_servers(*paths)
    assert "TOPSECRET" not in caplog.text


def test_a_personal_server_may_not_be_stdio(paths, caplog):
    write(paths[1], {"mine": {"transport": "stdio", "command": "python", "args": []}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_personal_server_overrides_a_global_one_of_the_same_name(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://global.example/mcp"}})
    write(paths[1], {"a": {"transport": "streamable_http", "url": "https://mine.example/mcp"}, "b": {"transport": "streamable_http", "url": "https://b.example/mcp"}})
    a, b = load_servers(*paths)
    assert (a.connection["url"], a.personal, b.personal) == ("https://mine.example/mcp", True, True)


def test_a_personal_disabled_entry_switches_a_global_server_off_for_that_user(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}, "b": {"transport": "streamable_http", "url": "https://b.example/mcp"}})
    write(paths[1], {"a": {"disabled": True}})
    assert names(load_servers(*paths)) == ["b"]


def test_a_disabled_global_server_is_not_loaded(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp", "disabled": True}})
    assert load_servers(*paths) == []


def test_an_invalid_personal_override_keeps_the_global_server(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}})
    write(paths[1], {"a": {"transport": "streamable_http"}})
    assert [(s.name, s.personal) for s in load_servers(*paths)] == [("a", False)]


def test_the_digest_changes_with_the_connection_only(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}})
    first = load_servers(*paths)[0].digest
    assert load_servers(*paths)[0].digest == first
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp", "headers": {"A": "b"}}})
    assert load_servers(*paths)[0].digest != first


@pytest.mark.parametrize(
    "url",
    ["http://93.184.216.34/mcp", "https://127.0.0.1/mcp", "https://localhost/mcp", "https://10.0.0.5/mcp", "https://169.254.169.254/x", "https://192.168.1.1/mcp", "https://[::1]/mcp"],
)
async def test_a_personal_url_must_be_https_and_public(url):
    with pytest.raises(ValueError):
        await check_url(url, allow_private=False)


async def test_a_public_https_address_passes_and_the_check_can_be_switched_off():
    await check_url("https://93.184.216.34/mcp", allow_private=False)
    await check_url("http://127.0.0.1:9/mcp", allow_private=True)
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_config.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.mcp_config'`。

- [ ] **Step 3: 实现 `src/lgagent/mcp_config.py`**

```python
import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


@dataclass(frozen=True)
class McpServer:
    name: str
    connection: dict
    personal: bool

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.connection, sort_keys=True).encode()).hexdigest()


def _read(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("top level must be an object")
    except (OSError, ValueError) as err:
        logger.warning("mcp config %s ignored: %s", path.name, err)
        return {}
    return data


def _strings(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def _connection(entry, personal: bool) -> dict:
    """The langchain-mcp-adapters connection for a config entry. Messages are fixed text: an entry may hold credentials."""
    if not isinstance(entry, dict):
        raise ValueError("entry must be an object")
    transport = entry.get("transport")
    if transport == "streamable_http":
        url = entry.get("url")
        parts = urlsplit(url) if isinstance(url, str) else None
        if not parts or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be an http(s) URL")
        connection = {"transport": transport, "url": url}
        if "headers" in entry:
            if not _strings(entry["headers"]):
                raise ValueError("headers must map strings to strings")
            connection["headers"] = entry["headers"]
        return connection
    if transport == "stdio":
        if personal:
            raise ValueError("stdio is only allowed in the global config")
        command, args = entry.get("command"), entry.get("args", [])
        if not isinstance(command, str) or not command:
            raise ValueError("command must be a string")
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ValueError("args must be a list of strings")
        connection = {"transport": transport, "command": command, "args": args}
        if "env" in entry:
            if not _strings(entry["env"]):
                raise ValueError("env must map strings to strings")
            connection["env"] = entry["env"]
        return connection
    raise ValueError("transport must be streamable_http or stdio")


def _add(servers: dict[str, McpServer], name: str, entry, personal: bool) -> None:
    try:
        if not NAME.fullmatch(name):
            raise ValueError("name must match [a-z0-9][a-z0-9_-]*")
        if isinstance(entry, dict) and entry.get("disabled") is True:
            return
        servers[name] = McpServer(name, _connection(entry, personal), personal)
    except ValueError as err:
        logger.warning("mcp server %s skipped: %s", name, err)


def load_servers(global_path: Path, personal_path: Path) -> list[McpServer]:
    """The servers one user may use: the global ones, with the user's own overriding or, with `disabled`, switching them off."""
    servers: dict[str, McpServer] = {}
    for name, entry in _read(global_path).items():
        _add(servers, name, entry, personal=False)
    for name, entry in _read(personal_path).items():
        if isinstance(entry, dict) and entry.get("disabled") is True:
            servers.pop(name, None)
        else:
            _add(servers, name, entry, personal=True)
    return list(servers.values())


async def check_url(url: str, *, allow_private: bool) -> None:
    """Refuse a personal server whose URL is not https or resolves to a non-public address (the engine would call it from inside the network)."""
    if allow_private:
        return
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("personal MCP servers must use https")
    # shortcut: the address is checked here, not at connect time, so DNS rebinding and redirects are not covered; pin the resolved IP if that matters.
    infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    if any(not ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in infos):
        raise ValueError("personal MCP servers must have a public address")
```

- [ ] **Step 4: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_config.py
uv run pytest -q
```

Expected: `29 passed`；全量 `133 passed, 1 skipped`。

---

## Task 6: MCP 连接池：长驻连接、工具加载、过滤、失败冷却

**Files:**

- Create: `src/lgagent/mcp_pool.py`
- Create: `tests/mcp_server.py`、`tests/mcp_helpers.py`、`tests/conftest.py`、`tests/test_mcp_pool.py`

**Interfaces:**

- Consumes: Task 5 的 `McpServer`、`check_url`；`langchain-mcp-adapters` 的 `MultiServerMCPClient.session` 和 `load_mcp_tools`。
- Produces: `McpPool(*, allow_private_urls: bool, connect_timeout: float = 15.0, retry_after: float = 60.0)`；`await pool.tools(user_id, servers, reserved: set[str]) -> list[BaseTool]`（跳过连不上的服务，以及名字不合法、过长、重名的工具）；`await pool.close()`；测试辅助 `stdio_connection(name)`（`tests/mcp_helpers.py`）和会话级 fixture `http_server`（`tests/conftest.py`）。

**Checks:**

- `uv run pytest -q tests/test_mcp_pool.py`（约 15 秒，会启动子进程）
- `uv run pytest -q`

- [ ] **Step 1: 创建本地假 MCP 服务和测试辅助**

`tests/mcp_server.py`（`python mcp_server.py <name> stdio` 或 `<name> http <port>`）：

```python
"""A tiny MCP server for tests: `python mcp_server.py <name> stdio` or `python mcp_server.py <name> http <port>`."""

import sys

from mcp.server.fastmcp import FastMCP, Image

name, transport = sys.argv[1], sys.argv[2]
mcp = FastMCP(name, port=int(sys.argv[3]) if transport == "http" else 8000)


@mcp.tool()
def echo(text: str) -> str:
    """Echo the text back, tagged with the server name."""
    return f"{name}:{text}"


@mcp.tool()
def whoami() -> str:
    """Name of this server."""
    return name


@mcp.tool()
def picture() -> Image:
    """An image, which the engine cannot show to the model."""
    return Image(data=b"\x89PNG", format="png")


@mcp.tool(name="bad.name")
def dotted() -> str:
    """A tool whose name the model API would refuse."""
    return "x"


@mcp.tool(name="b_c")
def b_c() -> str:
    """Together with a server called `a`, this collides with tool `c` of a server called `a_b`."""
    return "b_c"


@mcp.tool(name="c")
def c() -> str:
    """See b_c."""
    return "c"


@mcp.tool(name="long_" + "x" * 60)
def long_name() -> str:
    """A tool whose prefixed name is over 64 characters."""
    return "long"


mcp.run(transport="stdio" if transport == "stdio" else "streamable-http")
```

`tests/mcp_helpers.py`：

```python
import sys
from pathlib import Path

SERVER = str(Path(__file__).parent / "mcp_server.py")


def stdio_connection(name: str) -> dict:
    """A langchain-mcp-adapters connection to `mcp_server.py`, whose tools are all prefixed with `name` once loaded."""
    return {"transport": "stdio", "command": sys.executable, "args": [SERVER, name, "stdio"]}
```

`tests/conftest.py`（会话级 fixture：在随机端口起一个名叫 `web` 的 streamable-http 服务）：

```python
import socket
import subprocess
import sys
import time

import pytest

from mcp_helpers import SERVER


@pytest.fixture(scope="session")
def http_server():
    """URL of a streamable-http MCP server named `web`, running in a subprocess."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen([sys.executable, SERVER, "web", "http", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        process.kill()
        raise RuntimeError("test MCP server did not start")
    yield f"http://127.0.0.1:{port}/mcp"
    process.terminate()
    process.wait()
```

- [ ] **Step 2: 写失败的测试**

创建 `tests/test_mcp_pool.py`：

```python
import asyncio
import logging

import pytest

from lgagent.mcp_config import McpServer
from lgagent.mcp_pool import McpPool
from lgagent.tools import Toolset, call_tool
from mcp_helpers import stdio_connection


def server(name, personal=False, connection=None):
    return McpServer(name, connection or stdio_connection(name), personal)


def tool_names(tools):
    return sorted(t.name for t in tools)


@pytest.fixture
async def pool():
    pool = McpPool(allow_private_urls=True)
    yield pool
    await pool.close()


async def call(tools, name, **args):
    return (await call_tool(Toolset(tools), {"id": "c1", "name": name, "args": args})).content


async def test_loads_a_servers_tools_with_the_server_name_as_prefix_and_calls_them(pool):
    tools = await pool.tools("alice", [server("a")], reserved=set())
    assert {"a_echo", "a_whoami", "a_picture"} <= set(tool_names(tools))
    assert await call(tools, "a_echo", text="hi") == "a:hi"


async def test_a_tool_that_returns_an_image_reaches_the_model_as_a_placeholder(pool):
    tools = await pool.tools("alice", [server("a")], reserved=set())
    assert await call(tools, "a_picture") == "[image omitted]"


async def test_tools_with_an_unusable_or_clashing_name_are_skipped_with_a_warning(pool, caplog):
    tools = await pool.tools("alice", [server("a"), server("a_b")], reserved={"a_whoami"})
    names = tool_names(tools)
    assert "a_bad.name" not in names and not any(n.startswith("a_long_") for n in names)
    assert "a_whoami" not in names
    assert names.count("a_b_c") == 1
    assert "a_b_echo" in names and "a_b_whoami" in names
    assert sum("skipped" in r.getMessage() for r in caplog.records) >= 4


async def test_a_users_connection_is_reused_and_other_users_get_their_own(pool):
    first = await pool.tools("alice", [server("a")], reserved=set())
    again = await pool.tools("alice", [server("a")], reserved=set())
    other = await pool.tools("bob", [server("a")], reserved=set())
    assert first[0] is again[0] and first[0] is not other[0]


async def test_a_changed_config_replaces_the_connection(pool):
    old = await pool.tools("alice", [server("a")], reserved=set())
    changed = server("a", connection={**stdio_connection("a"), "env": {"X": "1"}})
    new = await pool.tools("alice", [changed], reserved=set())
    assert old[0] is not new[0]
    assert len(pool._connections) == 1
    assert "a_echo" in tool_names(new)


async def test_a_server_that_cannot_start_is_skipped_and_the_others_still_load(pool, caplog):
    broken = server("broken", connection={"transport": "stdio", "command": "no-such-command-xyz", "args": []})
    tools = await pool.tools("alice", [broken, server("a")], reserved=set())
    assert "a_echo" in tool_names(tools) and not any(n.startswith("broken") for n in tool_names(tools))
    assert any("mcp server broken failed" in r.getMessage() for r in caplog.records)


async def test_a_failed_server_is_not_retried_until_the_cooldown_has_passed(caplog):
    broken = server("broken", connection={"transport": "stdio", "command": "no-such-command-xyz", "args": []})
    for retry_after, attempts in ((60, 1), (0, 2)):
        caplog.clear()
        pool = McpPool(allow_private_urls=True, retry_after=retry_after)
        for _ in range(2):
            assert await pool.tools("alice", [broken], reserved=set()) == []
        await pool.close()
        assert sum("failed" in r.getMessage() for r in caplog.records) == attempts


async def test_a_server_that_never_answers_times_out(caplog):
    async def silent(reader, writer):
        await asyncio.sleep(30)

    listener = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    hung = server("hung", personal=True, connection={"transport": "streamable_http", "url": f"http://127.0.0.1:{port}/mcp"})
    pool = McpPool(allow_private_urls=True, connect_timeout=0.5)
    try:
        assert await pool.tools("alice", [hung], reserved=set()) == []
    finally:
        await pool.close()
        listener.close()
    assert any("mcp server hung failed" in r.getMessage() for r in caplog.records)


async def test_close_stops_every_connection(pool):
    await pool.tools("alice", [server("a")], reserved=set())
    connections = list(pool._connections.values())
    await pool.close()
    assert pool._connections == {} and all(c.task.done() for c in connections)


async def test_a_personal_server_must_pass_the_url_check_and_never_logs_its_headers(caplog):
    mine = server("mine", personal=True, connection={"transport": "streamable_http", "url": "https://127.0.0.1/mcp", "headers": {"Authorization": "TOPSECRET"}})
    pool = McpPool(allow_private_urls=False)
    assert await pool.tools("alice", [mine], reserved=set()) == []
    await pool.close()
    assert any("mcp server mine failed" in r.getMessage() for r in caplog.records)
    assert "TOPSECRET" not in caplog.text


async def test_a_failed_connection_never_logs_the_headers(caplog):
    caplog.set_level(logging.DEBUG)
    dead = server("dead", personal=True, connection={"transport": "streamable_http", "url": "http://127.0.0.1:1/mcp", "headers": {"Authorization": "TOPSECRET"}})
    pool = McpPool(allow_private_urls=True)
    assert await pool.tools("alice", [dead], reserved=set()) == []
    await pool.close()
    assert "TOPSECRET" not in caplog.text


async def test_a_personal_http_server_works(http_server, pool):
    web = server("web", personal=True, connection={"transport": "streamable_http", "url": http_server})
    tools = await pool.tools("alice", [web], reserved=set())
    assert await call(tools, "web_echo", text="hi") == "web:hi"
```

- [ ] **Step 3: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_pool.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.mcp_pool'`。

- [ ] **Step 4: 实现 `src/lgagent/mcp_pool.py`**

```python
import asyncio
import logging
import re
import time

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from .mcp_config import McpServer, check_url

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 15.0
RETRY_AFTER = 60.0
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _reason(err: BaseException) -> str:
    """What may be logged about a failure: our own messages, else only the type, since library messages can echo URLs."""
    while isinstance(err, BaseExceptionGroup):
        err = err.exceptions[0]
    return str(err) if isinstance(err, ValueError) else type(err).__name__


class _Connection:
    """One MCP session. A task of its own opens and closes it, because the session's cancel scopes must be left by the task that entered them, and Runs come and go on theirs."""

    def __init__(self, server: McpServer):
        self._stop = asyncio.Event()
        self._ready: asyncio.Future[list[BaseTool]] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._own(server))

    async def _own(self, server: McpServer) -> None:
        client = MultiServerMCPClient({server.name: server.connection}, tool_name_prefix=True)
        try:
            async with client.session(server.name) as session:
                tools = await load_mcp_tools(session, server_name=server.name, tool_name_prefix=True)
                self._ready.set_result(tools)
                await self._stop.wait()
        except Exception as err:
            if self._ready.done():
                logger.warning("mcp server %s disconnected: %s", server.name, _reason(err))
            else:
                self._ready.set_exception(err)

    @property
    def alive(self) -> bool:
        return not self.task.done()

    async def tools(self, timeout: float) -> list[BaseTool]:
        return await asyncio.wait_for(asyncio.shield(self._ready), timeout)

    async def close(self) -> None:
        if self._ready.done():
            self._stop.set()
        else:
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


class McpPool:
    """MCP connections kept open for the life of the engine, one per user, server and config. shortcut: nothing is closed before the engine is, so a long-lived engine with many users needs idle eviction."""

    def __init__(self, *, allow_private_urls: bool, connect_timeout: float = CONNECT_TIMEOUT, retry_after: float = RETRY_AFTER):
        self._allow_private_urls = allow_private_urls
        self._connect_timeout = connect_timeout
        self._retry_after = retry_after
        self._connections: dict[tuple[str, str, str], _Connection] = {}
        self._failed: dict[tuple[str, str, str], float] = {}

    async def tools(self, user_id: str, servers: list[McpServer], reserved: set[str]) -> list[BaseTool]:
        """The user's MCP tools, skipping servers that fail and tools whose name the model API would refuse or that clash with `reserved` or an earlier tool."""
        loaded = await asyncio.gather(*(self._load(user_id, s) for s in servers))
        names, tools = set(reserved), []
        for server_tools in loaded:
            for tool in server_tools:
                if not TOOL_NAME.fullmatch(tool.name) or tool.name in names:
                    logger.warning("mcp tool %s skipped: unusable or duplicate name", tool.name)
                    continue
                names.add(tool.name)
                tools.append(tool)
        return tools

    async def _load(self, user_id: str, server: McpServer) -> list[BaseTool]:
        key = (user_id, server.name, server.digest)
        failed_at = self._failed.get(key)
        if failed_at is not None and time.monotonic() - failed_at < self._retry_after:
            return []
        connection = self._connections.get(key)
        if connection is None or not connection.alive:
            try:
                if server.personal:
                    await check_url(server.connection["url"], allow_private=self._allow_private_urls)
            except Exception as err:
                return self._fail(key, server, err)
            connection = self._connections[key] = _Connection(server)
            for old in [k for k in self._connections if k[:2] == key[:2] and k != key]:
                await self._connections.pop(old).close()
        try:
            tools = await connection.tools(self._connect_timeout)
        except Exception as err:
            self._connections.pop(key, None)
            await connection.close()
            return self._fail(key, server, err)
        self._failed.pop(key, None)
        return tools

    def _fail(self, key: tuple[str, str, str], server: McpServer, err: BaseException) -> list[BaseTool]:
        self._failed[key] = time.monotonic()
        logger.warning("mcp server %s failed: %s", server.name, _reason(err))
        return []

    async def close(self) -> None:
        connections = list(self._connections.values())
        self._connections.clear()
        self._failed.clear()
        await asyncio.gather(*(c.close() for c in connections))
```

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_pool.py
uv run pytest -q
```

Expected: `12 passed`；全量 `145 passed, 1 skipped`。

---

## Task 7: 把 MCP 接进 `Catalog` 和引擎

**Files:**

- Modify: `src/lgagent/catalog.py`（整文件替换）、`src/lgagent/engine.py`
- Modify: `tests/test_users.py`

**Interfaces:**

- Consumes: Task 4 的 `Catalog`；Task 5 的 `load_servers`；Task 6 的 `McpPool`。
- Produces: `Catalog(root: Path | None, pool: McpPool)`，`toolset` 现在还会加入 MCP 工具（保留名：已有工具名 + `Task` + `AskForm`），多一个 `await catalog.close()`；`Engine.open(..., allow_private_urls: bool = False)`；引擎关闭时关闭所有 MCP 连接。

**Checks:**

- `uv run pytest -q tests/test_users.py`（约 10 秒）
- `uv run pytest -q`

- [ ] **Step 1: 在 `tests/test_users.py` 加 MCP 的隔离测试**

```diff
# tests/test_users.py
@@ -1,8 +1,11 @@
+import json
+
 import pytest
 from langchain_core.messages import ToolMessage

 from fakes import FakeModel, ai, calls, is_subagent
 from lgagent.engine import Engine
+from mcp_helpers import stdio_connection


 async def drain(stream):
@@ -105,3 +108,67 @@ async def test_a_subagent_can_use_the_users_skills(db, root):

     async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
         assert await answer(engine, "alice", "s1") == "sub:alice body"
+
+
+def write_mcp(root, scope, servers):
+    folder = root / scope
+    folder.mkdir(parents=True, exist_ok=True)
+    (folder / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")
+
+
+def web_entry(url):
+    return {"transport": "streamable_http", "url": url}
+
+
+async def test_a_global_mcp_server_is_available_to_every_user(db, root):
+    write_mcp(root, "global", {"g": stdio_connection("g")})
+    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
+        assert await answer(engine, "alice", "s1") == "success:g:hi"
+        assert await answer(engine, "bob", "s2") == "success:g:hi"
+
+
+async def test_a_personal_mcp_server_is_available_only_to_its_user(db, root, http_server):
+    write_mcp(root, "users/alice", {"web": web_entry(http_server)})
+    async with Engine.open(db, calling("web_echo", {"text": "hi"}), root=root, allow_private_urls=True) as engine:
+        assert await answer(engine, "alice", "s1") == "success:web:hi"
+        assert await answer(engine, "bob", "s2") == "error:Unknown tool: web_echo"
+
+
+async def test_a_personal_server_must_pass_the_url_check_by_default(db, root, http_server):
+    write_mcp(root, "users/alice", {"web": web_entry(http_server)})
+    async with Engine.open(db, calling("web_echo", {"text": "hi"}), root=root) as engine:
+        assert await answer(engine, "alice", "s1") == "error:Unknown tool: web_echo"
+
+
+async def test_a_user_can_switch_a_global_server_off_for_themselves(db, root):
+    write_mcp(root, "global", {"g": stdio_connection("g")})
+    write_mcp(root, "users/alice", {"g": {"disabled": True}})
+    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
+        assert await answer(engine, "alice", "s1") == "error:Unknown tool: g_echo"
+        assert await answer(engine, "bob", "s2") == "success:g:hi"
+
+
+async def test_a_subagent_can_use_the_users_mcp_tools(db, root):
+    write_mcp(root, "global", {"g": stdio_connection("g")})
+
+    def respond(messages):
+        if is_subagent(messages):
+            if isinstance(messages[-1], ToolMessage):
+                return ai(f"sub:{messages[-1].content}")
+            return calls(("s1", "g_echo", {"text": "hi"}))
+        if isinstance(messages[-1], ToolMessage):
+            return ai(messages[-1].content)
+        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))
+
+    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
+        assert await answer(engine, "alice", "s1") == "sub:g:hi"
+
+
+async def test_closing_the_engine_closes_the_mcp_connections(db, root):
+    write_mcp(root, "global", {"g": stdio_connection("g")})
+    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
+        await answer(engine, "alice", "s1")
+        pool = engine._catalog._pool
+        connections = list(pool._connections.values())
+        assert connections
+    assert pool._connections == {} and all(c.task.done() for c in connections)
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_users.py
```

Expected: 新增的 6 个 MCP 用例失败（`TypeError: ... unexpected keyword argument 'allow_private_urls'`，或模型调用 `g_echo` 得到 `Unknown tool`）；原来 7 个仍通过。

- [ ] **Step 3: `Catalog` 加入 MCP（整文件替换 `src/lgagent/catalog.py`）**

```python
from pathlib import Path

from .mcp_config import load_servers
from .mcp_pool import McpPool
from .skills import load_skills, skill_tool
from .tools import TOOLS, AskForm, Task, Toolset


class Catalog:
    """What each user may use. `root/global` is for everyone, `root/users/<user_id>` for that user only; a personal entry wins over a global one of the same name."""

    def __init__(self, root: Path | None, pool: McpPool):
        self._root = root
        self._pool = pool

    async def toolset(self, user_id: str) -> Toolset:
        tools = list(TOOLS)
        if self._root:
            everyone, mine = self._root / "global", self._root / "users" / user_id
            skills = load_skills(everyone / "skills", mine / "skills")
            if skills:
                tools.append(skill_tool(skills))
            servers = load_servers(everyone / "mcp.json", mine / "mcp.json")
            reserved = {t.name for t in tools} | {Task.__name__, AskForm.__name__}
            tools += await self._pool.tools(user_id, servers, reserved)
        return Toolset(tools)

    async def close(self) -> None:
        await self._pool.close()
```

- [ ] **Step 4: 引擎创建 `McpPool`，关闭时释放连接**

```diff
# src/lgagent/engine.py
@@ -13,6 +13,7 @@ from langgraph.types import Command
 from .catalog import Catalog
 from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
+from .mcp_pool import McpPool
 from .subagent import subagent_thread

 logger = logging.getLogger(__name__)
@@ -103,13 +104,15 @@ class Engine:
         model: BaseChatModel,
         *,
         root: str | Path | None = None,
+        allow_private_urls: bool = False,
         max_steps: int = 50,
         run_timeout: float = 600.0,
         subagent_timeout: float = 120.0,
     ) -> AsyncIterator["Engine"]:
         async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
             graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout)
-            engine = cls(graph, saver, Catalog(Path(root) if root else None), max_steps, run_timeout)
+            catalog = Catalog(Path(root) if root else None, McpPool(allow_private_urls=allow_private_urls))
+            engine = cls(graph, saver, catalog, max_steps, run_timeout)
             try:
                 yield engine
             finally:
@@ -124,6 +127,7 @@ class Engine:
         # A task cancelled before its first step never reaches its own `finish`, which would leave its subscribers waiting forever.
         for run in runs:
             await run.finish(None)
+        await self._catalog.close()

     def _config(self, session_id: str) -> dict:
         return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}
```

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_users.py
uv run pytest -q
```

Expected: `13 passed`；全量 `151 passed, 1 skipped`。

---

## Task 8: CLI、文档、真实模型回归与全量验证

**Files:**

- Modify: `src/lgagent/cli.py`、`README.md`、`CONTEXT.md`、`.scratch/langgraph-engine/TODO.md`

**Interfaces:**

- Consumes: `Engine.open(..., root=...)`。
- Produces: CLI 从环境变量 `LG_ROOT`（默认 `agent-data`）读取根目录；`CONTEXT.md` 新增术语 **用户**、**Skill**、**MCP Server**。

**Checks:**

- `uv run pytest -q`（全量）

- [ ] **Step 1: CLI 读取 `LG_ROOT`**

```diff
# src/lgagent/cli.py
@@ -1,6 +1,7 @@
 import argparse
 import asyncio
 import logging
+import os
 import sys

 from langgraph.errors import GraphRecursionError
@@ -12,6 +13,7 @@ from .forms import FormField, InvalidAnswer
 from .models import make_model

 DB_PATH = "sessions.db"
+ROOT = os.environ.get("LG_ROOT", "agent-data")


 def parse_value(field: FormField, raw: str):
@@ -92,7 +94,7 @@ async def trace(engine: Engine, session_id: str, user_id: str, subagent_id: str)

 async def main(session_id: str, user_id: str) -> None:
     watch = False
-    async with Engine.open(DB_PATH, make_model()) as engine:
+    async with Engine.open(DB_PATH, make_model(), root=ROOT) as engine:
         try:
             if await engine.interrupted(session_id, user_id=user_id):
                 print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
```

- [ ] **Step 2: README 说明用户、Skill 与 MCP**

```diff
# README.md
@@ -5,7 +5,7 @@
 ```powershell
 uv sync
 $env:DMXAPI_API_KEY = "..."
-uv run lgagent [session_id]   # 相同 session_id 会接着上次的对话
+uv run lgagent [session_id] [--user <id>]   # 相同 session_id 会接着上次的对话
 uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
 ```

@@ -22,3 +22,35 @@ uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
 - `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。

 护栏（`Engine.open` 的参数）：`max_steps`（默认 50）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。
+
+
+## 用户、Skill 与 MCP
+
+引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。Session 在第一次 `send` 时绑定用户，别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。
+
+`Engine.open(..., root=目录)` 按下面的结构读取（CLI 用环境变量 `LG_ROOT`，默认 `./agent-data`），每次 `send` / `reply` / `cancel` / `resume` 开始前重新读一次，改了文件下一个 Run 就生效。同名时个人优先。
+
+```
+agent-data/
+  global/mcp.json                       所有用户可见
+  global/skills/<name>/SKILL.md
+  users/<user_id>/mcp.json              只有该用户可见
+  users/<user_id>/skills/<name>/SKILL.md
+```
+
+**Skill**：一个目录，必须有 `SKILL.md`，由 YAML frontmatter（`name` 必须等于目录名，`description` 必填）和正文组成，目录里可以放 `references/` 等任意文本文件。模型通过 `Skill` 工具加载：`Skill(name)` 返回正文和其他文件清单，`Skill(name, file="references/x.md")` 读目录内的一个文件。限制：目录名 `[a-z0-9-]{1,64}`，单个文件不超过 64KB 且为 UTF-8，每个 Skill 不超过 500 个文件、2MB，不跟随符号链接。脚本能被读到源码，但不能被执行。不合格的 Skill 会被跳过并记一条 warning。工具描述里每个 Skill 的 `description` 只列前 300 个字符。
+
+**MCP**：`mcp.json` 是 `{服务名: 配置}`，服务名匹配 `[a-z0-9][a-z0-9_-]*`，工具名是 `{服务名}_{工具名}`。
+
+```json
+{
+  "weather": {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer ..."}},
+  "math": {"transport": "stdio", "command": "python", "args": ["math_server.py"], "env": {"A": "1"}}
+}
+```
+
+- `stdio` 只允许出现在 `global/mcp.json`；个人配置只能是 `streamable_http`，且必须是 `https`、解析到公网地址（`Engine.open(allow_private_urls=True)` 可关掉这个检查，仅用于测试）。
+- 个人配置里写 `{"disabled": true}` 可以为自己关掉同名的全局服务。
+- 连接在用户第一次有 Run 时建立并保持到引擎关闭；连不上的服务跳过并记 warning，60 秒内不重试。名字不合法（模型 API 要求 `[A-Za-z0-9_-]{1,64}`）或重名的工具被跳过，内置工具优先。
+- 工具返回的非文本内容（图片等）只给模型一个 `[image omitted]` 占位。日志不含请求头。
+- 不支持 OAuth 授权的服务（见 `.scratch/langgraph-engine/TODO.md`）。
```

- [ ] **Step 3: `CONTEXT.md` 增加术语**

```diff
# CONTEXT.md
@@ -34,3 +34,14 @@ _避免_：child agent、worker
 **任务**：
 Agent 交给一个 Subagent 的工作说明，以及 Subagent 返回的结果。Agent 一次可并行派出多个任务，全部完成后收齐结果再继续。
 _避免_：job、子会话
+
+
+**用户**：
+使用 Agent 的人，由调用方以 `user_id` 标识，引擎不核验身份。一个 Session 属于第一次向它发消息的用户，其他用户读不到也操作不了。
+_避免_：账号、租户
+
+**Skill**：
+Agent 可按需加载的一组指令包，由 `SKILL.md` 描述，目录里可带参考文件。分**全局 Skill**（所有用户可见）与**个人 Skill**（仅该用户可见）；同名时个人优先。
+
+**MCP Server**：
+Agent 可使用其工具的外部服务。分**全局 MCP Server**（管理员配置，所有用户可见）与**个人 MCP Server**（仅该用户可见，只能是远程服务）；同名时个人优先。每个用户对同一个 MCP Server 各有一个连接。
```

- [ ] **Step 4: `TODO.md` 记录后续事项**

```diff
# .scratch/langgraph-engine/TODO.md
@@ -6,3 +6,9 @@ Not started, no plan yet.
 - OpenCode event mapping
 - Idempotency keys for resume
 - Session list and metadata
+
+
+- MCP OAuth（计划 05）：授权在 Run 外进行（`engine.mcp_authorize` / `mcp_complete`），回调 URL 粘贴给 CLI（`/auth <server>`），token 按 (用户, 服务, URL 哈希) 存进 SQLite，Run 里没有 token 的服务跳过并发 `mcp.needs_auth` 事件。写计划前要先验证 `OAuthClientProvider` 能否接进 langchain-mcp-adapters。
+- 沙箱执行 Skill 里的脚本
+- 空闲回收 MCP 连接（用户很多时）
+- Skill 与 MCP 的上传管理接口
```

- [ ] **Step 5: 全量测试和空白检查**

```powershell
uv run pytest -q
git add -N .; git diff --check
```

Expected: `151 passed, 1 skipped`；`git diff --check` 没有输出。另外用下面的命令确认没有 BOM：

```powershell
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md'),pathlib.Path('CONTEXT.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
```

Expected: 打印 `[]`。

- [ ] **Step 6: 真实模型回归（DMX，需要 `DMXAPI_API_KEY`；全部在仓库外的临时目录里做）**

准备一个根目录：alice 有个人 Skill `antd`，全局有一个 stdio 的 MCP 服务 `weather`。

```powershell
$d = "C:\Users\daneding\AppData\Local\Temp\opencode\real"
Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$d\agent-data\global", "$d\agent-data\users\alice\skills" | Out-Null
Copy-Item -Recurse "C:\Users\daneding\projects\lims-frontend\.agents\skills\antd" "$d\agent-data\users\alice\skills\antd"
$srv = (Resolve-Path tests\mcp_server.py).Path.Replace('\','/')
$py = (uv run python -c "import sys;print(sys.executable)").Trim().Replace('\','/')
[IO.File]::WriteAllText("$d\agent-data\global\mcp.json", "{`"weather`": {`"transport`": `"stdio`", `"command`": `"$py`", `"args`": [`"$srv`", `"weather`", `"stdio`"]}}", (New-Object Text.UTF8Encoding $false))
Set-Location $d
$env:PYTHONIOENCODING = "utf-8"
"Use the weather_whoami tool and tell me what it returns. Then load the antd skill and tell me which file lists the components.`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent real1 --user alice 2>&1 | Select-Object -First 30
```

Expected: 输出里出现 `[tool] weather_whoami {}` 和 `[tool] Skill {'name': 'antd'}`，回答里说 `weather_whoami` 返回 `weather`、组件清单在 `references/index.md`。

```powershell
"Hello`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent real1 --user alice 2>&1 | Select-Object -Last 2
"Hello`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent real1 --user bob 2>&1 | Select-Object -Last 2
"Do you have a skill called antd or a tool called weather_whoami? Answer yes or no for each.`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent real2 --user bob 2>&1 | Select-Object -Last 4
"Read the antd table card with the Skill tool.`n/exit`n" | uv run --project C:\Users\daneding\projects\langgraph-poc lgagent real3 --user alice 2>&1 | Select-Object -Last 12
```

Expected: 第二条（bob 打开 alice 的 Session）输出 `! WrongUser: real1`；第三条里模型说没有 `antd` Skill、有 `weather_whoami`；第四条出现 `[tool] Skill {'name': 'antd', 'file': 'references/table.md'}`。

清理：

```powershell
Set-Location C:\Users\daneding\projects\langgraph-poc
Remove-Item -Recurse -Force C:\Users\daneding\AppData\Local\Temp\opencode\real, C:\Users\daneding\AppData\Local\Temp\opencode\add_user_id.py -ErrorAction SilentlyContinue
git status --short
```

Expected: `git status` 只列出本计划涉及的文件（`pyproject.toml`、`uv.lock`、`src/`、`tests/`、`README.md`、`CONTEXT.md`、`.scratch/langgraph-engine/` 下的两个文件），没有 `sessions.db`、`agent-data` 之类的残留。

- [ ] **Step 7: 全量测试，然后等待你确认再提交**

```powershell
uv run pytest -q
```

Expected: `151 passed, 1 skipped`。这是最后一个任务，批次评审（Standards 与 Spec 两个轴）和提交由 executing-plans 流程完成。


---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。计划正文里相应的代码以实际仓库为准。

1. **用户校验提前到登记 Run 之前，并覆盖"正在启动的 Run"**（`engine.py`）：`_check_user` 现在先对比 `_runs` 里该 Session 的 Run 所有者（`_Run.user_id`），再查数据库里的归属；`_run` 在登记 Run、判断 `SessionBusy` 之前就调用它，`send`、`reply`、`cancel`、`resume` 的 `build()` 里不再重复校验。原先的问题：新 Session 的第一个 Run 在写入首个 checkpoint 之前（加载工具集最长 15 秒）没有归属，别的用户能 `subscribe` 到它；错误用户发 `send` 会先占住 Session，真正的用户短暂收到 `SessionBusy`，Session 正忙时错误用户得到的是 `SessionBusy` 而不是 `WrongUser`。
   - 连带修改：`tests/test_engine.py` 里的 `test_closing_the_engine_ends_every_subscriber` 原来靠"Run 的任务已创建但还没跑第一步"来复现，现在 `_run` 在登记前要先读一次数据库，这个窗口没了，所以改成等 0.2 秒让 Run 进行中再关闭；并新增 `test_closing_the_engine_ends_subscribers_of_a_run_that_never_took_a_step`，手工登记一个永远不会自己调用 `finish` 的 `_Run`，保住 `_shutdown` 里"替它收尾"的那段逻辑。
2. **大小写不敏感的文件系统上不再串用户**（`catalog.py`）：Windows 上 `users/ALICE` 与 `users/alice` 是同一个目录，原先 `ALICE` 能读到 `alice` 的个人 `mcp.json`（含请求头）和 Skill。现在 `_personal_dir` 在目录已存在时核对 `resolve().name` 与 `user_id` 完全一致，不一致就当作没有个人配置。`user_id` 的格式（`[A-Za-z0-9_-]{1,64}`）不变。`load_servers` 的 `personal_path` 因此可以是 `None`。
3. **同一用户的并发 Run 不再泄漏 MCP 连接**（`mcp_pool.py`）：个人服务在 `await check_url` 之后重新查一次缓存，已有连接就复用。
4. **日志只输出自己的错误消息**（`mcp_config.py`、`mcp_pool.py`）：新增 `RejectedUrl`，`check_url` 只抛它；`_reason` 只对它输出原文，其余（包括库抛出的 `ValueError`）只输出类型名。`urlsplit` 的解析错误（消息会回显 URL）在 `_connection` 和 `check_url` 里改成固定消息。
5. **`close()` 有 5 秒超时**（`mcp_pool.py`，`CLOSE_TIMEOUT`）：服务端不响应断开请求时，超时后取消连接任务，不让它挂住引擎关闭。
6. **符号链接或 junction 形式的 Skill 目录跳过时记 warning**（`skills.py`）。
7. 格式：`graph.py` 里 `State` 后空两行；`CONTEXT.md`、`README.md` 去掉多余的空行。
8. README 补充：升级前创建、没有归属的旧 Session，由第一个向它发消息的用户绑定。

新增的测试：engine 3 个（启动中的 Run、两个关闭相关）、users 1 个（大小写）、mcp_pool 3 个（并发、日志、关闭超时）、mcp_config 2 个（不可解析的 URL）、skills 1 个（链接目录）。

**补充的已知限制（有意不修）：**

- 工具失败的原始消息（`Tool failed: ...`）会原样返回给模型，全局 MCP 服务的 URL 里如果带 query token，可能被该用户看到；token 请放在请求头里。
- Skill 的路径检查与读取之间有 TOCTOU，硬链接无法检测，两者都需要对 Skill 目录有写权限。
- `tests/conftest.py` 里探测空闲端口后再释放，有小概率与其他进程抢端口。
- 评审里的判断性意见（`disabled` 判断与 `NAME` 正则重复、`tuple[str, str, str]` 作 key 重复、`_block_text` 的嵌套 f-string）留作后续整理。
