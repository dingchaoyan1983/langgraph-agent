# 09: 工具种类（builtin、skill、mcp、subagent、form）

**Goal:** 让前端能区分一次工具调用是内置工具、Skill、MCP 工具（来自哪个服务）、Subagent 任务还是向用户提问，在事件流和历史里都有。

**Architecture:** 种类在**调用发生的那一刻**由 Run 记进对话，而不是在输出时按当前的工具清单现算。

```
Toolset.kind_of(name) ──┬─ Task / AskForm      -> subagent / form （按名字，是引擎自己的工具）
                         ├─ tool.metadata.kind  -> skill / mcp(+server)  （加载工具时写进去）
                         ├─ 没有 metadata       -> builtin
                         └─ 不在清单里          -> unknown            （模型编造的工具名）

agent / subagent 节点: with_kinds(reply, toolset)  -> AIMessage.additional_kwargs["tool_kinds"] = {call_id: {kind, server?}}
call_tool / _tool_message                           -> ToolMessage.additional_kwargs["tool_kind"] = {kind, server?}
wire.py: tool.call / tool.result / 历史 / task.tool_call / task.tool_result 读出这些标记；没有标记（旧消息）就是 unknown
```

- **为什么记进对话而不是现算：** 历史接口（`GET messages`）不应该为了知道"这是不是 MCP 工具"去加载用户的 MCP 连接；而且 Skill 或 MCP 配置改了之后，旧消息的种类不应该变。记在对话里，两个问题一起解决，`wire.py` 保持无状态。
- **MCP 的 `server` 不从工具名里拆：** 工具名是 `{服务名}_{工具名}`，服务名自己可以带下划线（`my_web`），拆不准。加载工具时把服务名写进 `tool.metadata`。
- **Subagent 内部的调用**（`task.tool_call`、`task.tool_result`、Subagent 自己的历史）按同样的规则带种类。

**Tech Stack:** Python 3.12、LangChain 消息的 `additional_kwargs` 与工具的 `metadata`；测试用 pytest + `FakeModel` + 本地 stdio MCP 假服务。没有新依赖。

**Spec:** 本轮讨论：你问"`wire.py` 里工具调用有没有区分 subagent、skill、mcp 和内置工具"，我答"没有"并给出了方案，你说"按照你的想法来实现"。

**Ticket:** 无（它也是 TODO 里"OpenCode 事件映射"的前置条件）。

**Global Constraints:**

- 种类取值固定为 `builtin`、`skill`、`mcp`、`subagent`、`form`、`unknown`；`mcp` 同时带 `server`（配置里的服务名），其他种类没有 `server` 键。
- 种类只出现在对外的事件和历史里，不改变模型看到的任何东西（真实模型要接受带标记的历史，已在原型里验证）。
- 旧消息（这一功能之前存下的）没有标记，一律输出 `unknown`，**不改检查点**，也不报错。
- `wire.py` 保持无状态，不去查工具清单、不去连 MCP。
- 工具调用失败、超时、模型编造的工具名，结果消息同样带种类。
- 测试只用 `FakeModel` 和本地 stdio MCP 假服务；真实模型只在最后的手工回归里用。
- 仓库约定：工作区文件是 CRLF（新文件无所谓）、不要 BOM、注释用英文、README 用中文。

**Checks:** 项目没有配置类型检查，所以 Checks 只有测试命令：

- `uv run pytest -q <本任务触及的测试文件>`；最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 做法 | 在 `Toolset` 里记每个工具的种类，`wire.py` 的各个事件和历史都带上（你说"按照你的想法来实现"） |
| `kind` 的取值 | `builtin`、`skill`、`mcp`、`subagent`、`form`，加上查不到时的 `unknown` |
| 旧数据 | 输出时标 `unknown`，不改检查点 |

我自己定的、请你在审批时一并看的细节：

1. **种类记进对话。** 模型回复上记 `additional_kwargs["tool_kinds"] = {call_id: {kind, server?}}`，工具结果上记 `additional_kwargs["tool_kind"]`。这是对"输出时现算"的偏离，理由见上面的 Architecture。
2. **`Task` 和 `AskForm` 按名字判断**（它们是引擎自己的工具，不在 `Toolset.tools` 里），Skill 和 MCP 靠 `tool.metadata`，其余没有 metadata 的是内置。
3. **字段名统一是 `kind` 和 `server`**，直接放在事件的 `data` 里，不嵌套；`server` 只对 `mcp` 出现。
4. **`unknown` 有两个来源**：模型编造的工具名（`call_tool` 返回 `Unknown tool: ...`），以及旧消息。前端不需要区分。
5. **不动 CLI**：它只用 `name` 和 `args`。

---

## Task 1: 工具种类的来源

**Files:**

- Modify: `src/lgagent/tools.py`、`src/lgagent/skills.py`、`src/lgagent/mcp_pool.py`
- Create: `tests/test_tool_kinds.py`

**Interfaces:**

- Produces（`lgagent.tools`）：
  - `ToolKind(kind: str, server: str | None = None)`，冻结的数据类，`as_dict()` 给出 `{"kind": ...}`，有 `server` 时再加 `"server"`。
  - 常量 `SUBAGENT = ToolKind("subagent")`、`FORM = ToolKind("form")`、`UNKNOWN = ToolKind("unknown")`。
  - `Toolset.kind_of(name) -> ToolKind`：`Task`→subagent、`AskForm`→form；在清单里的工具读 `metadata["kind"]`（缺省 `builtin`）和 `metadata["server"]`；不在清单里→unknown。
  - `call_tool` 返回的每个 `ToolMessage`（成功、失败、超时、未知工具）都带 `additional_kwargs["tool_kind"]`。
- Produces（其他模块）：`skill_tool` 给 `Skill` 工具设 `metadata={"kind": "skill"}`；`_Connection._own` 在加载 MCP 工具后给每个工具的 `metadata` 合并 `{"kind": "mcp", "server": 服务名}`（合并，不覆盖适配器自己放的 `_meta`）。

**Checks:**

- `uv run pytest -q tests/test_tool_kinds.py tests/test_tools.py tests/test_skills.py tests/test_mcp_pool.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_tool_kinds.py`：

````diff
@@ -0,0 +1,46 @@
+import asyncio
+
+from langchain_core.tools import StructuredTool
+
+from lgagent.skills import load_skills, skill_tool
+from lgagent.tools import FORM, SUBAGENT, TOOLS, ToolKind, Toolset, call_tool
+
+
+def test_a_kind_is_a_plain_dict_with_the_server_only_when_there_is_one():
+    assert ToolKind("builtin").as_dict() == {"kind": "builtin"}
+    assert ToolKind("mcp", "weather").as_dict() == {"kind": "mcp", "server": "weather"}
+
+
+def an_mcp_tool(name, server):
+    tool = StructuredTool.from_function(func=lambda: "x", name=name, description="d", metadata={"_meta": {"keep": "me"}})
+    tool.metadata = {**tool.metadata, "kind": "mcp", "server": server}
+    return tool
+
+
+def test_every_tool_the_model_can_call_has_a_kind(tmp_path):
+    skill = tmp_path / "s"
+    skill.mkdir()
+    (skill / "SKILL.md").write_text("---\nname: s\ndescription: A skill.\n---\nbody", encoding="utf-8")
+    toolset = Toolset([*TOOLS, skill_tool(load_skills(tmp_path)), an_mcp_tool("my_web_echo", "my_web")])
+    assert toolset.kind_of("add") == ToolKind("builtin")
+    assert toolset.kind_of("Skill") == ToolKind("skill")
+    assert toolset.kind_of("my_web_echo") == ToolKind("mcp", "my_web")
+    assert toolset.kind_of("Task") == SUBAGENT == ToolKind("subagent")
+    assert toolset.kind_of("AskForm") == FORM == ToolKind("form")
+    assert toolset.kind_of("made_up") == ToolKind("unknown")
+
+
+async def test_a_tool_result_says_what_kind_of_tool_made_it():
+    toolset = Toolset([*TOOLS, an_mcp_tool("my_web_echo", "my_web")])
+    for name, args, kind in [("add", {"a": 1, "b": 2}, {"kind": "builtin"}), ("my_web_echo", {}, {"kind": "mcp", "server": "my_web"}), ("made_up", {}, {"kind": "unknown"})]:
+        message = await call_tool(toolset, {"id": "c1", "name": name, "args": args})
+        assert message.additional_kwargs["tool_kind"] == kind
+
+
+async def test_a_failed_or_slow_tool_still_says_what_it_was():
+    async def hang():
+        await asyncio.sleep(5)
+
+    tool = StructuredTool.from_function(coroutine=hang, name="hang", description="never returns")
+    message = await call_tool(Toolset([tool]), {"id": "c1", "name": "hang", "args": {}}, timeout=0.1)
+    assert (message.status, message.additional_kwargs["tool_kind"]) == ("error", {"kind": "builtin"})
````

Expected: 覆盖：`ToolKind.as_dict` 只在有 `server` 时带它；`Toolset.kind_of` 对内置、`Skill`、MCP、`Task`、`AskForm` 和编造的名字各给正确的种类，且 MCP 工具原有的 metadata 被保留；`call_tool` 的结果（正常、未知工具、超时失败）都带 `tool_kind`。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_tool_kinds.py
```

Expected: 收集阶段失败，`cannot import name 'FORM' from 'lgagent.tools'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/tools.py`：

````diff
@@ -1,4 +1,5 @@
 import asyncio
+from dataclasses import dataclass

 from langchain_core.messages import ToolMessage
 from langchain_core.tools import BaseTool, tool
@@ -17,6 +18,22 @@ TOOLS = [add]
 TOOL_TIMEOUT = 120.0


+@dataclass(frozen=True)
+class ToolKind:
+    """What a tool is, for whoever watches the Run: a built-in, a Skill, a tool of an MCP server (which one), a Subagent task, a question to the user, or something the model made up."""
+
+    kind: str
+    server: str | None = None
+
+    def as_dict(self) -> dict:
+        return {"kind": self.kind, **({"server": self.server} if self.server else {})}
+
+
+SUBAGENT = ToolKind("subagent")
+FORM = ToolKind("form")
+UNKNOWN = ToolKind("unknown")
+
+
 class Toolset:
     """The tools one Run may call: the built-ins plus whatever the user's Skills and MCP servers add."""

@@ -26,6 +43,18 @@ class Toolset:
         # Events for the user that belong to this Run's start, e.g. an MCP server that needs authorization.
         self.notices = list(notices or [])

+    def kind_of(self, name: str) -> ToolKind:
+        """The kind of the tool a call names. Skill and MCP tools carry theirs in their metadata; a tool without any is built in."""
+        if name == Task.__name__:
+            return SUBAGENT
+        if name == AskForm.__name__:
+            return FORM
+        tool = self.by_name.get(name)
+        if tool is None:
+            return UNKNOWN
+        meta = tool.metadata or {}
+        return ToolKind(meta.get("kind", "builtin"), meta.get("server"))
+

 def _block_text(block) -> str:
     if isinstance(block, str):
@@ -42,14 +71,15 @@ def _text(content) -> str:
 async def call_tool(toolset: Toolset, call: dict, timeout: float = TOOL_TIMEOUT) -> ToolMessage:
     """Run one tool call; a failure becomes an error result the model can read, never an exception."""
     tool = toolset.by_name.get(call["name"])
+    kind = {"tool_kind": toolset.kind_of(call["name"]).as_dict()}
     if tool is None:
-        return ToolMessage(f"Unknown tool: {call['name']}", tool_call_id=call["id"], name=call["name"], status="error")
+        return ToolMessage(f"Unknown tool: {call['name']}", tool_call_id=call["id"], name=call["name"], status="error", additional_kwargs=kind)
     try:
         async with asyncio.timeout(timeout):  # a dead MCP session leaves the call waiting forever
             content, status = _text(await tool.ainvoke(call["args"])), "success"
     except Exception as err:
         content, status = f"Tool failed: {str(err) or type(err).__name__}", "error"
-    return ToolMessage(content, tool_call_id=call["id"], name=call["name"], status=status)
+    return ToolMessage(content, tool_call_id=call["id"], name=call["name"], status=status, additional_kwargs=kind)


 class Task(BaseModel):
````

`src/lgagent/skills.py`：

````diff
@@ -153,4 +153,5 @@ def skill_tool(skills: dict[str, Skill]) -> StructuredTool:
             f"Available skills:\n{listing}"
         ),
         args_schema=SkillArgs,
+        metadata={"kind": "skill"},
     )
````

`src/lgagent/mcp_pool.py`：

````diff
@@ -85,6 +85,8 @@ class _Connection:
         try:
             async with client.session(server.name) as session:
                 tools = await load_mcp_tools(session, server_name=server.name, tool_name_prefix=True)
+                for tool in tools:  # a tool's name only says which server it is from when the server's own name has no underscore in it
+                    tool.metadata = {**(tool.metadata or {}), "kind": "mcp", "server": server.name}
                 self._ready.set_result(tools)
                 await self._stop.wait()
         except Exception as err:
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_tool_kinds.py tests/test_tools.py tests/test_skills.py tests/test_mcp_pool.py
```

Expected: `61 passed, 1 skipped`（新增的 4 条在 `test_tool_kinds.py`；跳过的是文件符号链接那条，本机没有权限）。

---

## Task 2: 把种类记进对话（主 Agent、Subagent、Task、AskForm）

**Files:**

- Modify: `src/lgagent/tools.py`、`src/lgagent/graph.py`、`src/lgagent/subagent.py`、`src/lgagent/events.py`
- Modify: `tests/test_tool_kinds.py`

**Interfaces:**

- Produces：
  - `tools.with_kinds(message: AIMessage, toolset) -> AIMessage`：模型回复里有工具调用时，返回一个**副本**（`model_copy`，不改原对象），`additional_kwargs["tool_kinds"] = {call_id: kind.as_dict()}`；没有工具调用时原样返回。
  - `graph.py`：`agent` 节点和 `subagent.py` 的 `subagent` 节点都用 `with_kinds` 包住模型的回复；`_tool_message(call, content, kind, *, error=False)` 多一个 `kind` 参数，给 `Task`（`SUBAGENT`）和 `AskForm`（`FORM`）的结果消息打 `tool_kind`（包括"Invalid task"、"Subagent failed"、"cancelled"等所有出口）。
  - `task` 节点发出的 `task.tool_call`、`task.tool_result` 自定义事件带 `kind`（和 MCP 的 `server`），取自 Subagent 回复和工具结果上的标记，取不到就是 `unknown`；`events.py` 的 `TaskEvent` 补上这两个字段的说明。

**Checks:**

- `uv run pytest -q tests/test_tool_kinds.py`
- 触及图，跑一次全量。

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_tool_kinds.py`，并补上相应的 import（`asyncio` 之外的 `json`、`pytest`、`AIMessage`、`ToolMessage`、`FakeModel`、`Engine`、`stdio_connection` 等）：

`tests/test_tool_kinds.py`：

````diff
@@ -1,8 +1,14 @@
 import asyncio
+import json

+import pytest
+from langchain_core.messages import AIMessage, ToolMessage
 from langchain_core.tools import StructuredTool

+from fakes import FakeModel, ai, calls, is_subagent
+from lgagent.engine import Engine
 from lgagent.skills import load_skills, skill_tool
+from mcp_helpers import stdio_connection
 from lgagent.tools import FORM, SUBAGENT, TOOLS, ToolKind, Toolset, call_tool


@@ -44,3 +50,95 @@ async def test_a_failed_or_slow_tool_still_says_what_it_was():
     tool = StructuredTool.from_function(coroutine=hang, name="hang", description="never returns")
     message = await call_tool(Toolset([tool]), {"id": "c1", "name": "hang", "args": {}}, timeout=0.1)
     assert (message.status, message.additional_kwargs["tool_kind"]) == ("error", {"kind": "builtin"})
+
+
+USER = "alice"
+FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}
+
+
+@pytest.fixture
+def db(tmp_path):
+    return str(tmp_path / "sessions.db")
+
+
+@pytest.fixture
+def root(tmp_path):
+    return tmp_path / "agent-data"
+
+
+async def drain(stream):
+    return [item async for item in stream]
+
+
+def calling_once(*specs):
+    def respond(messages):
+        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(*specs)
+
+    return FakeModel(respond=respond)
+
+
+async def stamps(engine, session="s1"):
+    """The kinds stored with the model's calls, and with the results."""
+    messages = await engine.messages(session, user_id=USER)
+    called = [m for m in messages if isinstance(m, AIMessage) and m.tool_calls]
+    results = [m for m in messages if isinstance(m, ToolMessage)]
+    return called[0].additional_kwargs["tool_kinds"], {m.tool_call_id: m.additional_kwargs["tool_kind"] for m in results}
+
+
+async def test_a_built_in_and_a_made_up_tool_are_told_apart(db):
+    async with Engine.open(db, calling_once(("c1", "add", {"a": 1, "b": 2}), ("c2", "nope", {}))) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        called, results = await stamps(engine)
+    assert called == results == {"c1": {"kind": "builtin"}, "c2": {"kind": "unknown"}}
+
+
+async def test_a_skill_is_a_skill(db, root):
+    folder = root / "global" / "skills" / "antd"
+    folder.mkdir(parents=True)
+    (folder / "SKILL.md").write_text("---\nname: antd\ndescription: A skill.\n---\nbody", encoding="utf-8")
+    async with Engine.open(db, calling_once(("c1", "Skill", {"name": "antd"})), root=root) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        called, results = await stamps(engine)
+    assert called == results == {"c1": {"kind": "skill"}}
+
+
+async def test_an_mcp_tool_says_which_server_even_when_the_server_name_has_an_underscore(db, root):
+    (root / "global").mkdir(parents=True)
+    (root / "global" / "mcp.json").write_text(json.dumps({"my_web": stdio_connection("my_web")}), encoding="utf-8")
+    async with Engine.open(db, calling_once(("c1", "my_web_echo", {"text": "hi"})), root=root) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        called, results = await stamps(engine)
+    assert called == results == {"c1": {"kind": "mcp", "server": "my_web"}}
+
+
+async def test_a_subagent_task_and_what_the_subagent_calls_are_both_stamped(db):
+    def respond(messages):
+        if is_subagent(messages):
+            return ai("sub done") if isinstance(messages[-1], ToolMessage) else calls(("s1", "add", {"a": 1, "b": 2}))
+        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))
+
+    async with Engine.open(db, FakeModel(respond=respond)) as engine:
+        items = await drain(engine.send("s1", "go", user_id=USER))
+        called, results = await stamps(engine)
+        inside = await engine.subagent_messages("s1", "t1", user_id=USER)
+    assert called == results == {"t1": {"kind": "subagent"}}
+    assert [m.additional_kwargs for m in inside if isinstance(m, AIMessage) and m.tool_calls] == [{"tool_kinds": {"s1": {"kind": "builtin"}}}]
+    events = {c["event"]: c for mode, c in items if mode == "custom" and c["event"] in ("task.tool_call", "task.tool_result")}
+    assert (events["task.tool_call"]["kind"], events["task.tool_result"]["kind"]) == ("builtin", "builtin")
+
+
+async def test_a_question_to_the_user_is_a_form(db):
+    async with Engine.open(db, calling_once(("f1", "AskForm", FORM_ARGS))) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        messages = await engine.messages("s1", user_id=USER)
+        assert messages[-1].additional_kwargs["tool_kinds"] == {"f1": {"kind": "form"}}
+        await drain(engine.reply("s1", {"city": "Paris"}, user_id=USER))
+        called, results = await stamps(engine)
+    assert results == {"f1": {"kind": "form"}}
+
+
+async def test_a_task_or_form_that_cannot_be_run_still_says_what_it_was(db):
+    async with Engine.open(db, calling_once(("t1", "Task", {}), ("f1", "AskForm", {}))) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        _, results = await stamps(engine)
+    assert results == {"t1": {"kind": "subagent"}, "f1": {"kind": "form"}}
\ No newline at end of file
````

Expected: 用真实的 `Engine` 跑一遍，读回存下来的对话：内置工具和编造的名字各自带对种类；Skill；**服务名带下划线的 MCP 服务（`my_web`）的工具标成 `mcp` 且 `server` 是 `my_web`**；Subagent 任务（并且 Subagent 自己调用的工具在 `task.tool_call`/`task.tool_result` 事件里是 `builtin`，在它自己的历史里也有标记）；`AskForm` 在提问时就有标记，回答后结果也有；无效的 `Task`/`AskForm` 调用结果也带种类。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_tool_kinds.py
```

Expected: `6 failed, 4 passed`（新的 6 条都是 `KeyError: 'tool_kinds'` 或 `'tool_kind'`）。

- [ ] **Step 3: 最小实现**

`src/lgagent/tools.py`：

````diff
@@ -1,7 +1,7 @@
 import asyncio
 from dataclasses import dataclass

-from langchain_core.messages import ToolMessage
+from langchain_core.messages import AIMessage, ToolMessage
 from langchain_core.tools import BaseTool, tool
 from pydantic import BaseModel, Field

@@ -68,6 +68,14 @@ def _text(content) -> str:
     return "\n".join(_block_text(b) for b in content) if isinstance(content, list) else str(content)


+def with_kinds(message: AIMessage, toolset: Toolset) -> AIMessage:
+    """The model's reply with the kind of tool each of its calls names, kept in the conversation: what a call was must not depend on the tools being the same tomorrow."""
+    if not message.tool_calls:
+        return message
+    kinds = {c["id"]: toolset.kind_of(c["name"]).as_dict() for c in message.tool_calls}
+    return message.model_copy(update={"additional_kwargs": {**message.additional_kwargs, "tool_kinds": kinds}})
+
+
 async def call_tool(toolset: Toolset, call: dict, timeout: float = TOOL_TIMEOUT) -> ToolMessage:
     """Run one tool call; a failure becomes an error result the model can read, never an exception."""
     tool = toolset.by_name.get(call["name"])
````

`src/lgagent/graph.py`：

````diff
@@ -20,7 +20,7 @@ from .events import (
     task_event,
 )
 from .subagent import build_subagent, subagent_thread
-from .tools import AskForm, Task, call_tool
+from .tools import FORM, SUBAGENT, UNKNOWN, AskForm, Task, ToolKind, call_tool, with_kinds

 logger = logging.getLogger(__name__)

@@ -40,10 +40,16 @@ SEND_NODES = ["tools", "task", "ask_form"]
 NODE_OF_TOOL = {"Task": "task", "AskForm": "ask_form"}


-def _tool_message(call: dict, content: str, *, error: bool = False) -> dict:
+def _tool_message(call: dict, content: str, kind: ToolKind, *, error: bool = False) -> dict:
     return {
         "messages": [
-            ToolMessage(content, tool_call_id=call["id"], name=call["name"], status="error" if error else "success")
+            ToolMessage(
+                content,
+                tool_call_id=call["id"],
+                name=call["name"],
+                status="error" if error else "success",
+                additional_kwargs={"tool_kind": kind.as_dict()},
+            )
         ]
     }

@@ -54,7 +60,8 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
     async def agent(state: MessagesState, config: RunnableConfig):
         bound = model.bind_tools([AskForm, Task, *config["configurable"]["toolset"].tools])
         history = await with_attachments(state["messages"], config["configurable"]["attachments"])
-        return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *history])]}
+        reply = await bound.ainvoke([SystemMessage(AGENT_PROMPT), *history])
+        return {"messages": [with_kinds(reply, config["configurable"]["toolset"])]}

     def route(state: MessagesState):
         calls = state["messages"][-1].tool_calls
@@ -71,7 +78,7 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
         try:
             spec = Task.model_validate(call["args"])
         except ValueError as err:
-            return _tool_message(call, f"Invalid task: {err}", error=True)
+            return _tool_message(call, f"Invalid task: {err}", SUBAGENT, error=True)
         write(task_event(TASK_STARTED, call["id"], description=spec.description))
         # shortcut: a task node re-run after a crash appends to the same transcript; check the thread state first if that ever matters.
         thread = subagent_thread(config["configurable"]["thread_id"], call["id"])
@@ -93,30 +100,32 @@ def build_graph(model: BaseChatModel, checkpointer, *, max_steps: int, subagent_
                     elif "subagent" in chunk:
                         result = chunk["subagent"]["messages"][-1]
                         for tool_call in result.tool_calls:
-                            write(task_event(TASK_TOOL_CALL, call["id"], name=tool_call["name"], args=tool_call["args"]))
+                            kind = result.additional_kwargs.get("tool_kinds", {}).get(tool_call["id"], UNKNOWN.as_dict())
+                            write(task_event(TASK_TOOL_CALL, call["id"], name=tool_call["name"], args=tool_call["args"], **kind))
                     elif "tools" in chunk:
                         for message in chunk["tools"]["messages"]:
-                            write(task_event(TASK_TOOL_RESULT, call["id"], name=message.name, content=message.content))
+                            kind = message.additional_kwargs.get("tool_kind", UNKNOWN.as_dict())
+                            write(task_event(TASK_TOOL_RESULT, call["id"], name=message.name, content=message.content, **kind))
             if result is None:
                 raise RuntimeError("Subagent produced no answer")
         except Exception as err:
             logger.warning("subagent %s failed", call["id"], exc_info=err)
             write(task_event(TASK_FAILED, call["id"]))
-            return _tool_message(call, f"Subagent failed: {str(err) or type(err).__name__}", error=True)
+            return _tool_message(call, f"Subagent failed: {str(err) or type(err).__name__}", SUBAGENT, error=True)
         write(task_event(TASK_FINISHED, call["id"]))
-        return _tool_message(call, result.text)
+        return _tool_message(call, result.text, SUBAGENT)

     def ask_form(payload: dict):
         call = payload["call"]
         try:
             form = AskForm.model_validate(call["args"])
         except ValueError as err:
-            return _tool_message(call, f"Invalid form: {err}", error=True)
+            return _tool_message(call, f"Invalid form: {err}", FORM, error=True)
         # On resume this node re-runs from the top, so nothing before interrupt() may have side effects.
         reply = interrupt({"form_id": call["id"], "fields": [f.model_dump() for f in form.fields]})
         if "cancelled" in reply:
-            return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", error=True)
-        return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False))
+            return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", FORM, error=True)
+        return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False), FORM)

     graph = StateGraph(State)
     graph.add_node("agent", agent)
````

`src/lgagent/subagent.py`：

````diff
@@ -6,7 +6,7 @@ from langchain_core.runnables import RunnableConfig
 from langgraph.graph import START, MessagesState, StateGraph
 from langgraph.prebuilt import tools_condition

-from .tools import call_tool
+from .tools import call_tool, with_kinds

 SUBAGENT_PROMPT = (
     "You are a subagent. Complete the task you are given using your tools if needed. "
@@ -21,7 +21,8 @@ def subagent_thread(session_id: str, subagent_id: str) -> str:
 def build_subagent(model: BaseChatModel, checkpointer, *, tool_timeout: float):
     async def subagent(state: MessagesState, config: RunnableConfig):
         bound = model.bind_tools(config["configurable"]["toolset"].tools)
-        return {"messages": [await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])]}
+        reply = await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])
+        return {"messages": [with_kinds(reply, config["configurable"]["toolset"])]}

     async def tools(state: MessagesState, config: RunnableConfig):
         toolset = config["configurable"]["toolset"]
````

`src/lgagent/events.py`：

````diff
@@ -23,6 +23,8 @@ class TaskEvent(TypedDict, total=False):
     name: str  # task.tool_call, task.tool_result
     args: dict  # task.tool_call
     content: str  # task.tool_result
+    kind: str  # task.tool_call, task.tool_result: builtin, skill, mcp or unknown
+    server: str  # task.tool_call, task.tool_result of an MCP tool


 def task_event(event: str, subagent_id: str, **fields) -> TaskEvent:
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_tool_kinds.py
uv run pytest -q
```

Expected: `10 passed`；全量 `481 passed, 1 skipped`（此时 `wire.py` 还没有输出种类，所以现有的 HTTP 和事件测试不受影响）。

---

## Task 3: `wire.py` 把种类带到事件和历史里

**Files:**

- Modify: `src/lgagent/wire.py`
- Modify: `tests/test_wire.py`、`tests/test_server.py`

**Interfaces:**

- Consumes：Task 2 记在对话里的 `tool_kinds` 和 `tool_kind`。
- Produces（`lgagent.wire`）：
  - `tool.call {id, name, args, kind, server?}`、`tool.result {id, name, content, status, kind, server?}`。
  - `message_json`：assistant 的每个 `tool_calls` 项和 tool 消息都带 `kind`（以及 `server`）。
  - 没有标记（旧消息）一律 `{"kind": "unknown"}`，不报错。`custom` 事件（`task.tool_call`、`task.tool_result`）原样透传，种类已经在事件里。
  - `wire.py` 不查工具清单。

**Checks:**

- `uv run pytest -q tests/test_wire.py tests/test_server.py tests/test_tool_kinds.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_wire.py`：三处旧的期望加上 `"kind": "unknown"`（合成的消息没有标记），并追加四条新用例：

`tests/test_wire.py`：

````diff
@@ -23,8 +23,8 @@ def test_empty_text_and_text_from_other_nodes_are_dropped(chunk):
 def test_tool_calls_become_events():
     update = {"agent": {"messages": [calls(("c1", "add", {"a": 1, "b": 2}), ("c2", "Task", {"prompt": "p"}))]}}
     assert to_events("updates", update) == [
-        {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 1, "b": 2}}},
-        {"type": "tool.call", "data": {"id": "c2", "name": "Task", "args": {"prompt": "p"}}},
+        {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 1, "b": 2}, "kind": "unknown"}},
+        {"type": "tool.call", "data": {"id": "c2", "name": "Task", "args": {"prompt": "p"}, "kind": "unknown"}},
     ]


@@ -36,7 +36,7 @@ def test_a_final_answer_has_no_tool_call_events():
 def test_tool_results_become_events(node):
     update = {node: {"messages": [ToolMessage("5", tool_call_id="c1", name="add", status="error")]}}
     assert to_events("updates", update) == [
-        {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "error"}}
+        {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "error", "kind": "unknown"}}
     ]


@@ -64,7 +64,7 @@ def test_messages_become_plain_json():
     assert message_json(AIMessage(content="ok", tool_calls=[{"id": "c1", "name": "add", "args": {"a": 1}}])) == {
         "role": "assistant",
         "text": "ok",
-        "tool_calls": [{"id": "c1", "name": "add", "args": {"a": 1}}],
+        "tool_calls": [{"id": "c1", "name": "add", "args": {"a": 1}, "kind": "unknown"}],
     }
     assert message_json(ToolMessage("5", tool_call_id="c1", name="add")) == {
         "role": "tool",
@@ -72,6 +72,7 @@ def test_messages_become_plain_json():
         "name": "add",
         "content": "5",
         "status": "success",
+        "kind": "unknown",
     }


@@ -93,4 +94,37 @@ def test_a_session_becomes_json_with_iso_times():
 def test_a_user_message_lists_its_attachments_but_not_their_bytes():
     refs = [{"id": "a1", "name": "n.txt", "mime": "text/plain", "size": 3}]
     assert message_json(HumanMessage("see", additional_kwargs={"attachments": refs})) == {"role": "user", "text": "see", "attachments": refs}
-    assert "attachments" not in message_json(HumanMessage("plain"))
\ No newline at end of file
+    assert "attachments" not in message_json(HumanMessage("plain"))
+
+
+KINDS = {"c1": {"kind": "builtin"}, "c2": {"kind": "mcp", "server": "my_web"}, "c3": {"kind": "subagent"}}
+
+
+def stamped_calls():
+    message = calls(("c1", "add", {"a": 1}), ("c2", "my_web_echo", {}), ("c3", "Task", {"prompt": "p"}))
+    return message.model_copy(update={"additional_kwargs": {"tool_kinds": KINDS}})
+
+
+def test_a_tool_call_event_says_what_kind_of_tool_it_names_and_for_mcp_which_server():
+    data = [e["data"] for e in to_events("updates", {"agent": {"messages": [stamped_calls()]}})]
+    assert [(d["id"], d["kind"], d.get("server")) for d in data] == [("c1", "builtin", None), ("c2", "mcp", "my_web"), ("c3", "subagent", None)]
+    assert "server" not in data[0]
+
+
+def test_a_tool_result_event_says_it_too():
+    result = ToolMessage("x", tool_call_id="c2", name="my_web_echo", additional_kwargs={"tool_kind": KINDS["c2"]})
+    [event] = to_events("updates", {"tools": {"messages": [result]}})
+    assert (event["data"]["kind"], event["data"]["server"]) == ("mcp", "my_web")
+
+
+def test_the_history_carries_the_kinds_too():
+    calls_json = message_json(stamped_calls())["tool_calls"]
+    assert [(c["kind"], c.get("server")) for c in calls_json] == [("builtin", None), ("mcp", "my_web"), ("subagent", None)]
+    result = ToolMessage("x", tool_call_id="c2", name="my_web_echo", additional_kwargs={"tool_kind": KINDS["c2"]})
+    assert (message_json(result)["kind"], message_json(result)["server"]) == ("mcp", "my_web")
+
+
+def test_a_message_stored_before_kinds_were_kept_is_unknown_not_an_error():
+    old = calls(("c1", "add", {"a": 1}))
+    assert message_json(old)["tool_calls"][0]["kind"] == "unknown"
+    assert to_events("updates", {"agent": {"messages": [old]}})[0]["data"]["kind"] == "unknown"
````

`tests/test_server.py`：一条旧用例的期望加上 `"kind": "builtin"`，并追加一条历史接口用例（内置、Subagent、编造的名字三种一起）：

`tests/test_server.py`：

````diff
@@ -132,8 +132,8 @@ async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db):
     async with serving(db, FakeModel(respond=respond)) as (http, _):
         response = await http.post("/sessions/s1/messages", json={"text": "2+3?"})
         assert frames(response) == [
-            {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 2, "b": 3}}},
-            {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "success"}},
+            {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 2, "b": 3}, "kind": "builtin"}},
+            {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "success", "kind": "builtin"}},
             {"type": "text.delta", "data": {"text": "sum=5"}},
             {"type": "run.done", "data": {}},
         ]
@@ -331,3 +331,19 @@ async def test_routes_that_take_small_bodies_refuse_large_ones(db, path):
         await http.post("/sessions/s1/messages", json={"text": "hi"})  # the Session has to exist for its routes to be reached
         response = await http.post(path, json={"answer": {"x": "y" * 70_000}, "message": "y" * 70_000, "callback_url": "y" * 70_000})
         assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})
+
+
+async def test_the_history_says_what_kind_of_tool_each_call_and_result_was(db):
+    def respond(messages):
+        if isinstance(messages[-1], ToolMessage):
+            return ai("done")
+        return calls(("c1", "add", {"a": 2, "b": 3}), ("c2", "Task", {"description": "x", "prompt": "p"}), ("c3", "nope", {}))
+
+    def sub_answer(messages):
+        return ai("sub done") if is_subagent(messages) else respond(messages)
+
+    async with serving(db, FakeModel(respond=sub_answer)) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        messages = (await http.get("/sessions/s1/messages")).json()["messages"]
+        assert [(c["name"], c["kind"]) for c in messages[1]["tool_calls"]] == [("add", "builtin"), ("Task", "subagent"), ("nope", "unknown")]
+        assert sorted((m["name"], m["kind"]) for m in messages if m["role"] == "tool") == [("Task", "subagent"), ("add", "builtin"), ("nope", "unknown")]
````

Expected: 新用例覆盖：带标记的调用事件有 `kind`，MCP 的有 `server` 而其他种类没有 `server` 键；结果事件同样；历史里的 `tool_calls` 和 tool 消息同样；**没有标记的旧消息是 `unknown`，不报错**。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_wire.py tests/test_server.py
```

Expected: `11 failed, 50 passed`（`test_wire.py` 的 9 条、`test_server.py` 的 2 条）。

- [ ] **Step 3: 最小实现**

`src/lgagent/wire.py`：

````diff
@@ -2,9 +2,10 @@

 from datetime import UTC, datetime

-from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
+from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

 from .sessions import SessionInfo
+from .tools import UNKNOWN


 def event(type_: str, **data) -> dict:
@@ -24,13 +25,23 @@ def failed(err: Exception) -> dict:
     return event("run.error", error=type(err).__name__)


+def _kind_of_call(message: AIMessage, call: dict) -> dict:
+    """What the Run recorded about a call: `kind` (builtin, skill, mcp, subagent, form) and, for an MCP tool, `server`. A message from before it was recorded is unknown."""
+    return message.additional_kwargs.get("tool_kinds", {}).get(call["id"], UNKNOWN.as_dict())
+
+
+def _kind_of_result(message: ToolMessage) -> dict:
+    return message.additional_kwargs.get("tool_kind", UNKNOWN.as_dict())
+
+
 def _update(node: str, update) -> list[dict]:
     if node == "__interrupt__":
         return [event("form.requested", **i.value) for i in update]
     messages = update["messages"]
     if node == "agent":
-        return [event("tool.call", id=c["id"], name=c["name"], args=c["args"]) for c in messages[-1].tool_calls]
-    return [event("tool.result", id=m.tool_call_id, name=m.name, content=m.text, status=m.status) for m in messages]
+        last = messages[-1]
+        return [event("tool.call", id=c["id"], name=c["name"], args=c["args"], **_kind_of_call(last, c)) for c in last.tool_calls]
+    return [event("tool.result", id=m.tool_call_id, name=m.name, content=m.text, status=m.status, **_kind_of_result(m)) for m in messages]


 def to_events(mode: str, chunk) -> list[dict]:
@@ -59,7 +70,7 @@ def message_json(message: BaseMessage) -> dict:
         files = message.additional_kwargs.get("attachments")
         return {"role": "user", "text": message.text, **({"attachments": files} if files else {})}
     if isinstance(message, AIMessage):
-        calls = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in message.tool_calls]
+        calls = [{"id": c["id"], "name": c["name"], "args": c["args"], **_kind_of_call(message, c)} for c in message.tool_calls]
         return {"role": "assistant", "text": message.text, "tool_calls": calls}
     # A Session holds nothing but these three kinds.
-    return {"role": "tool", "id": message.tool_call_id, "name": message.name, "content": message.text, "status": message.status}
+    return {"role": "tool", "id": message.tool_call_id, "name": message.name, "content": message.text, "status": message.status, **_kind_of_result(message)}
````

- [ ] **Step 4: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_wire.py tests/test_server.py tests/test_tool_kinds.py | Select-Object -Last 1 }
```

Expected: `71 passed`，连续 3 次稳定。

---

## Task 4: 文档、全量与真实回归

**Files:**

- Modify: `README.md`

**Checks:**

- 全量 `uv run pytest -q`；`git diff --check`；BOM 检查

- [ ] **Step 1: README**

SSE 事件表里的 `tool.call`、`tool.result` 补上 `kind`、`server?`；新增一条说明种类的取值、`server` 的来源、种类记在对话里所以改配置不影响历史、旧消息是 `unknown`：

`README.md`：

````diff
@@ -103,7 +103,7 @@ agent-data/
 | `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
 | `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |

-SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args}`、`tool.result {id, name, content, status}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}`、`run.interrupted {}`（被中断）或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。
+SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args, kind, server?}`、`tool.result {id, name, content, status, kind, server?}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}`、`run.interrupted {}`（被中断）或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。

 错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应完全相同，不透露它存在；发消息和创建除外，见下）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。

@@ -111,5 +111,6 @@ SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.del
 - OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
 - 除了创建和发消息，所有对 Session 的操作（读历史、读 Subagent、`events`、`resume`、回答或取消 Form、`interrupt`、删除）都先看它是不是登记给你的，不是就 404，所以分不出“不存在”和“别人的”。没有登记归属的旧 Session 也是 404（附件下载也一样）。认领它的办法是向它发消息：检查点里记着 `user_id` 的，只有原主发消息才会认领成功；从来没有过归属的，由第一个向它发消息的人认领。
 - 发消息允许自选 session id 并隐式创建它，所以自选的 id 可以被探测到是否已被占用（向别人的 id 发消息是 404，向没人用的 id 发消息是 200）。要避开这一点，用 `POST /sessions` 返回的 uuid（猜不到）。
+- **工具种类**：`tool.call`、`tool.result`、`task.tool_call`、`task.tool_result` 和历史里的 `tool_calls`、工具消息都带 `kind`，取值是 `builtin`（内置）、`skill`（`Skill` 工具）、`mcp`（MCP 服务的工具，同时带 `server`，是配置里的服务名，不用从工具名里拆）、`subagent`（`Task`）、`form`（`AskForm`）、`unknown`（模型编造的工具名，或这一功能之前存下的旧消息）。种类是调用发生时由 Run 记在对话里的（模型回复的 `additional_kwargs["tool_kinds"]`，工具结果的 `additional_kwargs["tool_kind"]`），所以之后改了 Skill 或 MCP 配置，历史里的种类不变。Subagent 里的调用（`task.tool_call`、`task.tool_result`、Subagent 的历史）按同样的规则带 `kind`。
 - 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
 - 命令行里不能把 Session 命名为 `serve`。
````

Expected: README 的事件格式与 `wire.py` 一致。

- [ ] **Step 2: 全量测试与卫生检查**

```powershell
uv run pytest -q
git add -N .; git diff --check
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
```

Expected: `486 passed, 1 skipped`；`git diff --check` 无输出；BOM 列表是 `[]`。

- [ ] **Step 3: 真实回归（真实 `lgagent serve` + 真实模型 + 真实 MCP、Skill、Subagent、Form）**

脚本放在仓库之外（`%TEMP%\opencode\`），用完删除。它在临时目录里放一个 Skill（`antd`）和一个服务名带下划线的 stdio MCP 服务（`my_web`），起真实的 `lgagent.exe serve`，对五种工具各开一个 Session 让模型调用一次，打印事件里和历史里的种类，并在同一个 Session 里再发一条消息，验证**真实模型接受带标记的历史**。

````python
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx

sys.path.insert(0, r"C:\Users\daneding\projects\langgraph-poc\tests")
from mcp_helpers import stdio_connection  # noqa: E402

WORK = Path(r"C:\Users\daneding\AppData\Local\Temp\opencode\real9")
shutil.rmtree(WORK, ignore_errors=True)
skill = WORK / "agent-data" / "global" / "skills" / "antd"
skill.mkdir(parents=True)
(skill / "SKILL.md").write_text("---\nname: antd\ndescription: Notes about the Ant Design library.\n---\nUse Ant Design components.", encoding="utf-8")
(WORK / "agent-data" / "global" / "mcp.json").write_text(json.dumps({"my_web": stdio_connection("my_web")}), encoding="utf-8")


def events(text):
    return [json.loads(l.removeprefix("data:")) for l in text.splitlines() if l.startswith("data:")]


def kinds(evts):
    out = []
    for e in evts:
        d = e["data"]
        if e["type"] in ("tool.call", "tool.result", "task.tool_call", "task.tool_result"):
            out.append((e["type"], d["name"], d["kind"], d.get("server")))
        elif e["type"] == "form.requested":
            out.append(("form.requested", d["form_id"][:8]))
    return out


async def main():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    exe = Path(sys.executable).parent / "lgagent.exe"
    proc = subprocess.Popen([str(exe), "serve", "--port", str(port)], cwd=WORK, env={**os.environ, "PYTHONUNBUFFERED": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"X-User-Id": "alice"}, timeout=180) as http:
            for _ in range(100):
                try:
                    if (await http.get("/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    await asyncio.sleep(0.2)
            asks = [
                ("builtin", "Call the add tool with a=2 and b=3, then tell me the sum."),
                ("mcp", "Call the my_web_echo tool with text hi, then tell me what it returned."),
                ("skill", "Load the skill antd with the Skill tool, then tell me its one instruction."),
                ("subagent", "Use the Task tool to delegate: 'compute 4+5 with the add tool'. Then tell me the result."),
                ("form", "Use AskForm to ask me for my city (one string field named city)."),
            ]
            for label, text in asks:
                session = (await http.post("/sessions")).json()["session_id"]
                r = await http.post(f"/sessions/{session}/messages", json={"text": text})
                print(f"{label}:", kinds(events(r.text)))
                history = (await http.get(f"/sessions/{session}/messages")).json()["messages"]
                print("   history:", [(c["name"], c["kind"], c.get("server")) for m in history if m["role"] == "assistant" for c in m["tool_calls"]], "|", [(m["name"], m["kind"]) for m in history if m["role"] == "tool"])
                if label != "form":
                    r2 = await http.post(f"/sessions/{session}/messages", json={"text": "Thanks. Say OK in one word."})
                    print("   follow-up on the stamped history:", r2.status_code, events(r2.text)[-1]["type"])
    finally:
        proc.kill()


asyncio.run(main())
````

```powershell
$env:DMXAPI_API_KEY = "..."   # 已设置则跳过
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
uv run python $env:TEMP\opencode\p9_real.py
```

Expected（模型的措辞会不同，种类不会）：

1. `builtin`：`tool.call add builtin`、`tool.result add builtin`；历史里同样；后续消息 `200 run.done`。
2. `mcp`：`my_web_echo mcp my_web`（服务名带下划线，没有被拆错）；历史里同样；后续消息 `run.done`。
3. `skill`：`Skill skill`；历史里同样；后续消息 `run.done`。
4. `subagent`：`Task subagent`，中间有 `task.tool_call add builtin` 和 `task.tool_result add builtin`；历史里 `Task subagent`；后续消息 `run.done`。
5. `form`：`AskForm form`，随后 `form.requested`；历史里 `AskForm form`（Form 还在等，所以没有工具结果）。

用完清理：`Remove-Item -Recurse -Force $env:TEMP\opencode\real9, $env:TEMP\opencode\p9_real.py, $env:TEMP\opencode\plan09`。

---

## 自检

- 你问的四类（subagent、skill、mcp、内置）加上"向用户提问"各有 `kind`；MCP 的来源服务用 `server` 表示。Task 1 是来源，Task 2 是记进对话（含 Subagent 内部），Task 3 是对外输出，Task 4 是文档和真实回归。
- 两个已知问题各有对应：服务名带下划线拆不准 → Task 1 的 metadata + Task 2 的 `my_web` 用例；历史接口不能为此去连 MCP → 种类记在对话里，`wire.py` 无状态（Task 3）。
- 每个任务都是"测试 → 红灯 → 实现 → 绿灯"，数字来自原型的实际运行：T1 红灯是收集失败 → `61 passed, 1 skipped`、T2 `6 failed, 4 passed → 10 passed`（全量 481 + 1 跳过）、T3 `11 failed, 50 passed → 71 passed`、全量最终 486 + 1 跳过。
- 原型在一次性分支 `proto-09` 上做完，计划里的代码和 diff 都是从它生成的；分支和标签在呈现计划之前已回滚删除，工作区只剩这份计划。

## 已知限制（有意不做）

- 这一功能之前存下的旧消息是 `unknown`，不回填（没有可靠的信息来源，也不想改检查点）。
- 种类取值是我定的五个加 `unknown`，不对齐 OpenCode 的分类；做 OpenCode 事件映射时只改 `wire.py` 里的映射。
- CLI 不显示种类。
- `Task`/`AskForm` 按名字识别，如果将来有 MCP 或 Skill 工具恰好叫这两个名字，会被引擎自己的工具覆盖（目前 `catalog.py` 本来就把这两个名字列为保留名，同名的 MCP 工具会被跳过）。

---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。上面各任务里的代码以实际仓库为准。

1. **`_abandon` 补种类**（`engine.py`）：进程被杀后再发消息，被放弃的调用会补一条 "Interrupted before it finished" 的结果消息，原来没有标记，历史里 `Task` 的调用是 `subagent`、对应结果却是 `unknown`。计划只列了 `call_tool` 和 `_tool_message` 两个创建点，漏了这个。现在 `_unanswered_calls` 返回的每个调用带上从对话里读出的 `kind`，`_abandon` 用它。
2. **Subagent 里的 `Task`/`AskForm` 是 `unknown`**（`tools.py`、`subagent.py`）：Subagent 的工具里没有这两个，`call_tool` 返回的是 "Unknown tool"，原来 `kind_of` 先按名字判断，把它们标成 `subagent` 和 `form`。现在 `kind_of(name, *, subagent=False)` 和 `with_kinds(..., subagent=False)` 多一个参数，Subagent 节点传 `True`；`call_tool` 在工具不存在时直接标 `unknown`（主 Agent 的 `Task`、`AskForm` 本来就不经过它）。
3. **读种类的两个函数放进 `tools.py`**：`kind_of_call(message, call)`、`kind_of_result(message)`，`wire.py` 和 `graph.py` 共用，原来两处各写了一遍。
4. **补 `BUILTIN`、`SKILL` 常量**：`skills.py` 用 `SKILL.as_dict()`，`mcp_pool.py` 用 `ToolKind("mcp", 服务名).as_dict()`，不再手写字符串。
5. **小整理**：`events.py` 的注释写全六个取值；测试的 import 顺序；`with_kinds` 补一条 `shortcut:` 注释说明重复 call id 的限制；README 补两句（Subagent 里的 `Task`/`AskForm` 是 `unknown`；被放弃的调用带原来的种类）。

新增的测试 5 个：`kind_of_call`/`kind_of_result` 的单元测试、`subagent=True` 时 `kind_of` 的单元测试、`call_tool` 对借用引擎工具名的调用、Subagent 调用 `Task`/`AskForm` 的端到端用例、被杀的 Run 留下的调用的收尾。后两条的修复各自反向验证过：临时恢复旧行为，对应用例会失败。

**补充的已知限制（有意不做）：**

- 种类按 call id 做 key：同一条回复里两个调用共用一个 id 时，后者覆盖前者（真实模型不会重复 id，代码里有 `shortcut:` 注释）。
- `_Connection._own` 直接改工具的 metadata，是个轻微的 Feature Envy，不值得为此拆分。
- 旧消息仍是 `unknown`（计划已确认）。
