# 01: 对外流换成 AI SDK 的 UIMessageStream，playground 换成 useChat

**Goal:** 引擎（LangGraph、Run、Form 暂停、Subagent、MCP）不动，把 HTTP 的流从自定义 SSE 换成 Vercel AI SDK v6 的 UIMessageStream；playground 的聊天直接由 `@ai-sdk/react` 的 `useChat` 驱动。

**Architecture:** 引擎仍产出 `(mode, chunk)`。新增 `ui_stream.py`，把每个 Run 喂给一个 `RunStream`（`ai-sdk-stream-python` 的 `StreamContext` 子类），它按 step、text、tool、data 的顺序写帧；HTTP 层只把它变成 `text/event-stream`。历史接口从检查点重建 `UIMessage[]`，待答 Form 就是末尾 assistant 消息里 `AskForm` 部件的 `input-available` 状态。前端的每个会话是一个 `<Conversation key=…>`，里面调用 `useChat`；`chatLink(api)` 给它一个 `DefaultChatTransport`，按最后一条消息的内容把请求路由到 `/messages`、`/form/reply`、`/form/cancel`、`/resume`、`/events`，并给出自定义的 `shouldSend`。外面的 `Chat` store 只管会话列表、MCP、授权、用户、错误和“打开的会话”。

```
POST /sessions/{id}/messages  {messages:[…]}   ← useChat（只发最后一条用户消息）
   └ engine.send → RunStream ──SSE──▶ useChat: start/step/text/tool/data/finish
POST /form/reply | /form/cancel                ← addToolOutput 后由 shouldSend 自动重发（每个答案一次）
POST /resume, GET /events（没有 Run 时 204）    ← 「继续」按钮 / resume: true 的重连
GET /sessions/{id}/messages                    → {messages: UIMessage[], interrupted}
```

**Tech Stack:** Python 3.12（Starlette、pytest + pytest-asyncio）；React 19、Vite、TypeScript、Vitest（jsdom + `@testing-library/react` 测组件）；`ai@6.0.343`、`@ai-sdk/react@3.0.346`、`ai-sdk-stream-python==0.4.1`。

**Spec:** `docs/adr/0002-ui-message-stream-wire-protocol.md`；本轮 grill 的 Q1–Q19（全部按推荐）。术语见 `CONTEXT.md`。

**Ticket:** 无。

**Global Constraints:**

- 引擎的对外行为不变：一个 Session 同时只有一个 Run；Form 让 Run 真正暂停（检查点里），回答后续跑同一个 Run；中断留下的状态可以 `resume`，新消息则放弃；话题拦截、Subagent、MCP 授权、附件校验全部照旧。
- 一个 Run 对应一条 assistant `UIMessage`，`messageId` 是 `a-<该 Run 的用户消息 id>`，由服务端给出；`send` 先定下用户消息 id，流用它命名。
- 请求体是 `{"messages": [...]}`。服务端**只读最后一条**，且必须是 `user`，`parts` 里只认 `text` 和 `file`（`data:` URL）；历史只以检查点为准。
- 首帧之前的拒绝（401/404/409/400/413）仍是普通 JSON 错误响应；首帧之后只以最后一帧 `error`（`errorText` 是异常类型名，绝不带异常正文）或 `abort` 结束。`tool-output-error` 要同时带 `error` 和 `errorText`（库只写 `error`，协议要 `errorText`）。
- `GET /events` 没有 Run 时返回 **204**，一个字节都不发。
- 工具种类走 `tool-input-available` 的 `providerMetadata: {"lgagent": {"kind", "server"}}`；在客户端它保留在部件的 `callProviderMetadata` 里。真实流里的静态工具部件**没有 `toolName`**，工具名只能从 `type: "tool-<名>"` 取。
- Form：`AskForm` 的 `tool-input-available` 之后没有输出，流以 `finish` + `finishReason: "tool-calls"` 结束。回答走 `/form/reply`，取消走 `/form/cancel`（默认话是 `User cancelled this question`）。自动重发用自定义 `shouldSend`，且每个答案只发一次——不用内置的 `lastAssistantMessageIsCompleteWithToolCalls`，也不能让一个没有后续输出的 Run 反复触发重发。
- Subagent 进度：`data-subagent` 持久部件（`{subtaskId, title, status, toolCount, lastTool?}`，同 `id` 整体替换，`description` 不在里面，它在 `tool-Task` 的 input 里）；文字走 `transient` 的 `data-subagent-delta`（`{subtaskId, text}`），客户端累加，收到该 Subagent 的起始帧时清空。终态 `status` 取 `completed` / `failed` / `stopped`。
- `topic.blocked` → 持久的 `data-topic-blocked {text}` 加一段文字；`mcp.needs_auth` → `transient` 的 `data-mcp-needs-auth {server}`。
- 工具名与参数不变（`Task {description, prompt}`、`AskForm {fields}`，`fields` 的 `options` / `custom` / `label` 可能缺省，前端补默认值）；第一版不逐字流出工具参数。
- 不用库的 `ctx.run()`（它把 `str(exc)` 发出去）。
- 重放：`GET /events` 从 `start` 开始，客户端把它当作整条消息的替换，所以历史接口不剔除进行中的 Run。
- 前端换会话靠 `key` 重新挂载（`useChat` 只在 `id` 变化时重建实例）；没有会话时用客户端生成的本地 id（`crypto.randomUUID().replaceAll("-", "")`）作为草稿，由第一条消息隐式创建。
- 仓库约定：现有文件是 CRLF，新文件用 LF 即可（`core.autocrlf=true`）；不要 BOM；代码注释用英文；界面文字与文档用中文。
- 已用真实包验证过的 API 事实（实现时不要再猜）：`DefaultChatTransport` 会把请求头规范成小写（`x-user-id`）；`resumeStreamIsReplay` 默认 true；`abort` 帧后 `onFinish` 的 `finishReason` 为 `undefined`；`error` 帧后 `status === "error"`、`error.message` 是 `errorText`；`useChat({resume: true})` 在挂载时 `resumeStream`。

**Checks:**

- 后端：每个任务跑它自己的测试文件，最后一个任务跑全量 `uv run pytest -q`。项目没有 Python lint / 类型检查。
- 前端（在 `playground/` 里）：`pnpm typecheck`、`pnpm test`、`pnpm build`。任务 4 结束时 `chat.ts` 和各组件还在用旧的类型，所以 `pnpm typecheck` 要到任务 5 才会全绿；任务 4 只跑它列出的测试文件。
- 浏览器：任务 6 的 Playwright 脚本。

**注意：** 计划开始前工作区里只有本轮新增的 `docs/adr/0002-ui-message-stream-wire-protocol.md`（未提交）。补丁和文件内容都来自已经在临时克隆里跑通的实现（后端 `uv run pytest -q` 全绿，前端 `pnpm typecheck`、`pnpm test`、`pnpm build` 全绿，浏览器脚本通过）。

---

## Task 1: 依赖，以及引擎给出 Run 的消息 id

**Files:**

- Modify: `pyproject.toml`（`requires-python`、依赖）
- Modify: `src/lgagent/engine.py`（加 `anchor`，`send` 加 `message_id`）
- Modify: `tests/test_engine.py`
- Modify: `uv.lock`（`uv sync` 生成）

**Interfaces:**

- Produces: `Engine.anchor(session_id, *, user_id) -> str | None`，该 Session 里最后一条用户消息的 id；没有则 `None`。
- Produces: `Engine.send(..., message_id: str | None = None)`，给了就作为这条用户消息的 id。

**Checks:**

- `uv run pytest -q tests/test_engine.py`

- [ ] **Step 1: 收紧 Python 版本，加协议库（`sse-starlette` 到任务 3 才去掉，因为旧的 `server.py` 还在用）**

文件 `pyproject.toml`，把每一处「原文」整段替换成「新文」：

原文：

````toml
requires-python = ">=3.12,<3.14"
````

新文：

````toml
requires-python = ">=3.12,<3.13"
````

原文：

````toml
    "sse-starlette>=3.0",
````

新文：

````toml
    "sse-starlette>=3.0",
    "ai-sdk-stream-python==0.4.1",
````

Expected: 文件里有 `requires-python = ">=3.12,<3.13"` 和 `ai-sdk-stream-python==0.4.1` 两处。

- [ ] **Step 2: 同步环境**

````powershell
uv sync
````

Expected: 装上 `ai-sdk-stream-python 0.4.1`，`uv.lock` 更新；没有报 Python 版本冲突。

- [ ] **Step 3: 先写失败的测试：`anchor` 和 `message_id`**

修改 `tests/test_engine.py`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-01.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-01.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/tests/test_engine.py b/tests/test_engine.py
index 790d072..4a08e18 100644
--- a/tests/test_engine.py
+++ b/tests/test_engine.py
@@ -523,3 +523,24 @@ async def test_a_tool_that_hangs_does_not_hold_a_subagent(db, monkeypatch):
         monkeypatch.setattr(engine._catalog, "toolset", toolset)
         await drain(engine.send("s1", "go", user_id=USER))
         assert last_text(await engine.messages("s1", user_id=USER)) == "sub:error"
+
+
+async def test_a_run_speaks_for_the_user_message_it_answers(db):
+    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
+        items = await drain(engine.send("s1", "hi", user_id=USER, message_id="u1"))
+        human = next(m for mode, m in items if mode == "updates" and "guard" in m)["guard"]["messages"][0]
+        assert human.id == "u1"
+        assert await engine.anchor("s1", user_id=USER) == "u1"
+
+
+async def test_a_later_run_speaks_for_the_latest_user_message(db):
+    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
+        await drain(engine.send("s1", "hi", user_id=USER, message_id="u1"))
+        await drain(engine.send("s1", "more", user_id=USER, message_id="u2"))
+        assert await engine.anchor("s1", user_id=USER) == "u2"
+
+
+async def test_a_session_without_a_user_message_has_no_anchor(db):
+    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
+        session = await engine.create_session(user_id=USER)
+        assert await engine.anchor(session, user_id=USER) is None
````

Expected: 新增 3 个用例：`anchor` 返回最后一条用户消息的 id、没有消息时为 `None`、`send(message_id=)` 指定的 id 被存下。

- [ ] **Step 4: 跑测试，确认红**

````powershell
uv run pytest -q tests/test_engine.py
````

Expected: 新增的 3 个用例失败：`AttributeError: ... has no attribute 'anchor'`、`TypeError: send() got an unexpected keyword argument 'message_id'`；其余通过。

- [ ] **Step 5: 加最小实现**

修改 `src/lgagent/engine.py`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-02.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-02.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/src/lgagent/engine.py b/src/lgagent/engine.py
index 012d869..6c24d81 100644
--- a/src/lgagent/engine.py
+++ b/src/lgagent/engine.py
@@ -287,6 +287,12 @@ class Engine:
         last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
         return [{**c, "kind": kind_of_call(last_ai, c)} for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]
 
+    async def anchor(self, session_id: str, *, user_id: str) -> str | None:
+        """The id of the user message the Session's latest Run answers: what that Run's reply is named after."""
+        await self._check_user(session_id, user_id)
+        users = [m for m in await self._messages(session_id) if isinstance(m, HumanMessage)]
+        return users[-1].id if users else None
+
     async def interrupted(self, session_id: str, *, user_id: str) -> bool:
         await self._check_user(session_id, user_id)
         return session_id not in self._runs and bool(await self._unanswered_calls(session_id))
@@ -431,7 +437,7 @@ class Engine:
             async for item in run.follow():
                 yield item
 
-    def send(self, session_id: str, text: str, *, user_id: str, attachments: Sequence[Attachment] = ()) -> AsyncIterator[tuple]:
+    def send(self, session_id: str, text: str, *, user_id: str, attachments: Sequence[Attachment] = (), message_id: str | None = None) -> AsyncIterator[tuple]:
         """Start a Run with a user message, which may bring files along. A file the engine will not take raises InvalidAttachment, before anything is stored."""
         checked: list[tuple[str, str, bytes]] = []
 
@@ -446,7 +452,7 @@ class Engine:
             await self._abandon(session_id)
             await self._drop_unchecked(session_id)
             refs = [reference(await self._attachments.add(session_id, name, mime, data), name, mime, len(data)) for name, mime, data in checked]
-            message = HumanMessage(text, additional_kwargs={"attachments": refs} if refs else {})
+            message = HumanMessage(text, id=message_id, additional_kwargs={"attachments": refs} if refs else {})
             return {"messages": [message], "user_id": user_id}
 
         title = make_title(text) or (make_title(clean_name(attachments[0].name)) if attachments else "")
````

Expected: 补丁应用成功，没有 reject。

- [ ] **Step 6: 再跑测试**

````powershell
uv run pytest -q tests/test_engine.py
````

Expected: 全部通过。

## Task 2: `ui_stream.py`：把 Run 编码成 UIMessageStream，把历史转成 UIMessage

**Files:**

- Create: `src/lgagent/ui_stream.py`
- Test: `tests/test_ui_stream.py`

**Interfaces:**

- Consumes: `Engine.send` / `resume` 等产出的 `(mode, chunk)` 流；`RunInterrupted`；`lgagent.events` 里的事件名；`lgagent.tools.kind_of_call`
- Produces: `encode(message_id, source, *, refusals, empty_ok=False) -> AsyncIterator[str]`：SSE 行，最后是 `data: [DONE]`；首帧之前的 `refusals` 异常原样抛出；`empty_ok` 时什么都没产出就什么也不写
- Produces: `history(messages, *, session_id) -> list[dict]`（`UIMessage[]`，assistant 消息 id 为 `a-<用户消息 id>`）
- Produces: `session_json(info)`；`user_message(body) -> (text, attachments)`，坏请求抛 `BadMessage`

**Checks:**

- `uv run pytest -q tests/test_ui_stream.py`

- [ ] **Step 1: 先写测试**

新建 `tests/test_ui_stream.py`，内容如下（用 write 工具原样写入）：

````python
import json

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Interrupt

from fakes import calls
from lgagent.attachments import Attachment
from lgagent.engine import RunInterrupted, WrongUser
from lgagent.sessions import SessionInfo
from lgagent.ui_stream import BadMessage, encode, history, session_json, user_message


def agent_chunk(text):
    return ("messages", (AIMessageChunk(content=text), {"langgraph_node": "agent"}))


def update(node, *messages):
    return ("updates", {node: {"messages": list(messages)}})


def custom(**event):
    return ("custom", event)


async def lines_of(*items, then=None, empty_ok=False):
    async def source():
        for item in items:
            yield item
        if then:
            raise then

    return [line async for line in encode("a-1", source(), refusals=(WrongUser,), empty_ok=empty_ok)]


async def run(*items, then=None):
    lines = await lines_of(*items, then=then)
    assert lines[-1] == "data: [DONE]\n\n"
    return [json.loads(line.removeprefix("data: ")) for line in lines[:-1]]


def kinds(frames):
    return [f["type"] for f in frames]


async def test_a_plain_answer_is_one_step_of_text():
    frames = await run(agent_chunk("hel"), agent_chunk("lo"))
    assert kinds(frames) == ["start", "start-step", "text-start", "text-delta", "text-delta", "text-end", "finish-step", "finish"]
    assert [f["delta"] for f in frames if f["type"] == "text-delta"] == ["hel", "lo"]
    assert (frames[0]["messageId"], frames[-1]["finishReason"]) == ("a-1", "stop")


async def test_a_tool_call_its_result_and_the_next_answer_are_two_steps():
    frames = await run(
        agent_chunk("let me add"),
        update("agent", calls(("c1", "add", {"a": 2, "b": 3}))),
        update("tools", ToolMessage("5", tool_call_id="c1", name="add")),
        agent_chunk("sum=5"),
    )
    assert kinds(frames) == [
        "start", "start-step", "text-start", "text-delta", "text-end", "tool-input-start", "tool-input-available", "tool-output-available", "finish-step",
        "start-step", "text-start", "text-delta", "text-end", "finish-step", "finish",
    ]
    assert frames[6] == {"type": "tool-input-available", "toolCallId": "c1", "toolName": "add", "input": {"a": 2, "b": 3}, "providerMetadata": {"lgagent": {"kind": "unknown"}}}
    assert frames[7] == {"type": "tool-output-available", "toolCallId": "c1", "output": "5"}


async def test_a_call_with_no_words_before_it_still_opens_its_step():
    frames = await run(update("agent", calls(("c1", "add", {}))), update("tools", ToolMessage("5", tool_call_id="c1", name="add")))
    assert kinds(frames) == ["start", "start-step", "tool-input-start", "tool-input-available", "tool-output-available", "finish-step", "finish"]


async def test_a_failed_tool_says_so_under_the_name_the_protocol_uses():
    frames = await run(update("tools", ToolMessage("boom", tool_call_id="c1", name="add", status="error")))
    assert frames[2] == {"type": "tool-output-error", "toolCallId": "c1", "error": "boom", "errorText": "boom"}


async def test_a_pending_form_is_a_call_with_no_output_and_the_run_ends_on_it():
    form = ("f1", "AskForm", {"fields": [{"key": "city", "type": "string"}]})
    frames = await run(agent_chunk("I will ask"), update("agent", calls(form)), ("updates", {"__interrupt__": (Interrupt(value={"form_id": "f1", "fields": []}),)}))
    assert kinds(frames)[-4:] == ["tool-input-start", "tool-input-available", "finish-step", "finish"]
    assert frames[-1]["finishReason"] == "tool-calls"


async def test_the_answer_to_a_form_goes_on_in_the_same_message():
    frames = await run(update("ask_form", ToolMessage('{"city": "Paris"}', tool_call_id="f1", name="AskForm")), agent_chunk("thanks"))
    assert kinds(frames) == ["start", "start-step", "tool-output-available", "finish-step", "start-step", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert frames[0]["messageId"] == "a-1"


async def test_a_refusal_is_a_data_part_and_its_words():
    frames = await run(update("guard", HumanMessage("hi")), custom(event="topic.blocked", text="no"))
    assert kinds(frames) == ["start", "start-step", "data-topic-blocked", "text-start", "text-delta", "text-end", "finish-step", "finish"]
    assert frames[2] == {"type": "data-topic-blocked", "data": {"text": "no"}}


async def test_a_server_that_needs_authorization_is_a_transient_notice():
    frames = await run(custom(event="mcp.needs_auth", server="demo"))
    assert frames[1] == {"type": "data-mcp-needs-auth", "data": {"server": "demo"}, "transient": True}


async def test_a_subagent_is_a_small_snapshot_that_grows_and_its_words_are_streamed_apart():
    frames = await run(
        update("agent", calls(("t1", "Task", {"description": "look", "prompt": "p"}))),
        custom(event="task.started", id="t1", description="look"),
        custom(event="task.delta", id="t1", text="rea"),
        custom(event="task.tool_call", id="t1", name="add", args={}, kind="builtin"),
        custom(event="task.tool_result", id="t1", name="add", content="9", kind="builtin"),
        custom(event="task.finished", id="t1"),
    )
    snapshots = [(f["id"], f["data"]) for f in frames if f["type"] == "data-subagent"]
    assert snapshots == [
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 0}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 1, "lastTool": "add"}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "completed", "toolCount": 1, "lastTool": "add"}),
    ]
    assert next(f for f in frames if f["type"] == "data-subagent-delta") == {"type": "data-subagent-delta", "data": {"subtaskId": "t1", "text": "rea"}, "transient": True}


async def test_an_interrupted_run_closes_its_step_and_aborts():
    frames = await run(agent_chunk("so"), then=RunInterrupted("s1"))
    assert kinds(frames)[-3:] == ["text-end", "finish-step", "abort"] or kinds(frames)[-2:] == ["finish-step", "abort"]
    assert frames[-1] == {"type": "abort", "reason": "interrupted"}


async def test_a_run_interrupted_before_it_said_anything_still_aborts():
    assert kinds(await run(then=RunInterrupted("s1"))) == ["start", "abort"]


async def test_a_failure_names_only_its_type_whenever_it_comes():
    for items in ([], [agent_chunk("so")]):
        lines = await lines_of(*items, then=RuntimeError("TOPSECRET"))
        assert '"errorText":"RuntimeError"' in lines[-2] and "TOPSECRET" not in "".join(lines)


async def test_a_refusal_before_anything_came_is_raised_but_a_later_one_is_a_frame():
    with pytest.raises(WrongUser):
        await lines_of(then=WrongUser("s1"))
    assert '"errorText":"WrongUser"' in "".join(await lines_of(agent_chunk("so"), then=WrongUser("s1")))


async def test_a_run_with_nothing_to_say_is_nothing_when_that_is_allowed():
    assert await lines_of(empty_ok=True) == []
    assert kinds(await run()) == ["start", "finish"]


def stamped(message, **kinds_by_id):
    return message.model_copy(update={"additional_kwargs": {"tool_kinds": kinds_by_id}})


def test_a_runs_steps_are_one_message_and_a_new_user_message_starts_the_next():
    first = stamped(AIMessage("here", id="m2", tool_calls=[{"id": "c1", "name": "add", "args": {"a": 1}, "type": "tool_call"}]), c1={"kind": "builtin"})
    messages = [HumanMessage("hi", id="u1"), first, ToolMessage("5", tool_call_id="c1", name="add"), AIMessage("done", id="m3"), HumanMessage("more", id="u2"), AIMessage("ok", id="m4")]
    ui = history(messages, session_id="s1")
    assert [m["id"] for m in ui] == ["u1", "a-u1", "u2", "a-u2"]
    assert ui[1]["parts"] == [
        {"type": "step-start"},
        {"type": "text", "text": "here"},
        {"type": "tool-add", "toolCallId": "c1", "input": {"a": 1}, "callProviderMetadata": {"lgagent": {"kind": "builtin"}}, "state": "output-available", "output": "5"},
        {"type": "step-start"},
        {"type": "text", "text": "done"},
    ]


def test_a_call_without_a_result_waits_and_a_failed_one_is_an_error():
    waiting = AIMessage("", id="m2", tool_calls=[{"id": "f1", "name": "AskForm", "args": {"fields": []}, "type": "tool_call"}])
    [_, reply] = history([HumanMessage("hi", id="u1"), waiting], session_id="s1")
    assert reply["parts"][1] == {"type": "tool-AskForm", "toolCallId": "f1", "input": {"fields": []}, "callProviderMetadata": {"lgagent": {"kind": "unknown"}}, "state": "input-available"}
    failed = AIMessage("", id="m2", tool_calls=[{"id": "c1", "name": "add", "args": {}, "type": "tool_call"}])
    [_, reply] = history([HumanMessage("hi", id="u1"), failed, ToolMessage("boom", tool_call_id="c1", name="add", status="error")], session_id="s1")
    assert (reply["parts"][1]["state"], reply["parts"][1]["errorText"]) == ("output-error", "boom")


def test_a_refusal_and_a_message_with_files_in_the_history():
    [_, reply] = history([HumanMessage("hi", id="u1"), AIMessage("no", additional_kwargs={"blocked": True})], session_id="s1")
    assert [p["type"] for p in reply["parts"]] == ["step-start", "data-topic-blocked", "text"]
    refs = [{"id": "a1", "name": "n.txt", "mime": "text/plain", "size": 3}]
    [ui] = history([HumanMessage("see", id="u1", additional_kwargs={"attachments": refs})], session_id="s1")
    assert ui["parts"][1] == {"type": "file", "url": "/sessions/s1/attachments/a1", "filename": "n.txt", "mediaType": "text/plain", "providerMetadata": {"lgagent": {"id": "a1", "size": 3}}}


def message(*parts, role="user"):
    return {"messages": [{"role": "assistant", "parts": [{"type": "text", "text": "older"}]}, {"role": role, "parts": list(parts)}]}


def test_the_request_gives_the_text_and_files_of_its_last_message_only():
    text, files = user_message(message({"type": "text", "text": "hel"}, {"type": "text", "text": "lo"}, {"type": "file", "url": "data:text/plain;base64,eA==", "filename": "a.txt"}))
    assert (text, files) == ("hello", [Attachment("a.txt", b"x")])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": []},
        {"messages": "x"},
        message(role="assistant"),
        {"messages": [{"role": "user", "parts": "x"}]},
        message({"type": "text", "text": 5}),
        message("not an object"),
        message({"type": "file", "url": "https://example.com/a.txt", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,eA=="}),
        message({"type": "file", "url": "data:text/plain;base64,eA==", "filename": 5}),
        message({"type": "file", "url": "data:text/plain;base64,not base64!", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,eA", "filename": "a.txt"}),
        message({"type": "file", "url": "data:text/plain;base64,é", "filename": "a.txt"}),
    ],
)
def test_a_request_it_cannot_read_is_a_bad_message(body):
    with pytest.raises(BadMessage):
        user_message(body)


def test_a_session_becomes_json_with_iso_times():
    info = SessionInfo("s1", "a title", 1_700_000_000.0, 1_700_000_060.5, running=True)
    assert session_json(info) == {"id": "s1", "title": "a title", "created_at": "2023-11-14T22:13:20+00:00", "updated_at": "2023-11-14T22:14:20.500000+00:00", "running": True}
````

Expected: 文件写好，共 32 个用例，覆盖文字、工具、Form 暂停、Subagent、拦截、中断、错误、历史转换和请求解析。

- [ ] **Step 2: 跑测试，确认红**

````powershell
uv run pytest -q tests/test_ui_stream.py
````

Expected: 收集阶段失败：`ModuleNotFoundError: No module named 'lgagent.ui_stream'`。

- [ ] **Step 3: 写实现**

新建 `src/lgagent/ui_stream.py`，内容如下（用 write 工具原样写入）：

````python
"""What the HTTP layer sends: each Run as the Vercel AI SDK's UIMessageStream, and the stored conversation as UIMessages."""

import base64
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any

from ai_sdk_stream_python import StreamContext
from ai_sdk_stream_python.events import ToolInputAvailableEvent, ToolInputStartEvent, ToolOutputAvailableEvent, ToolOutputErrorEvent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from .attachments import Attachment
from .engine import RunInterrupted
from .events import MCP_NEEDS_AUTH, TASK_DELTA, TASK_FAILED, TASK_FINISHED, TASK_STARTED, TASK_STOPPED, TASK_TOOL_CALL, TOPIC_BLOCKED
from .sessions import SessionInfo
from .tools import kind_of_call

# What a Subagent's event says about its state; its tool results say nothing new, so they are not here.
TASK_STATUS = {TASK_STARTED: "running", TASK_TOOL_CALL: "running", TASK_FINISHED: "completed", TASK_FAILED: "failed", TASK_STOPPED: "stopped"}


class RunStream(StreamContext):
    """One Run's frames. Like the AI SDK's own loop, a step is one model call: its text and its tool calls, then the results.

    shortcut: leans on the library's `_queue` and its `_ensure_*` helpers, which the pinned version (0.4.1) has; look again when it is raised.
    """

    def __init__(self, message_id: str) -> None:
        super().__init__(message_id=message_id)
        self.finish_reason = "stop"
        self.in_agent = False
        self.tasks: dict[str, dict] = {}

    def drain(self) -> list[str]:
        """The frames written since the last drain, as SSE lines."""
        lines = []
        while not self._queue.empty():
            event = self._queue.get_nowait()
            lines.append("data: [DONE]\n\n" if event is None else event.encode())
        return lines

    async def feed(self, mode: str, chunk: Any) -> None:
        if mode == "messages":
            message, meta = chunk
            if meta.get("langgraph_node") == "agent" and message.text:
                await self.agent_step()
                await self.write_text(message.text)
        elif mode == "updates":
            for node, update in chunk.items():
                await self.update(node, update)
        elif mode == "custom":
            await self.event(chunk)

    async def agent_step(self) -> None:
        if not self.in_agent:
            await self.new_step()
            self.in_agent = True

    async def update(self, node: str, update: Any) -> None:
        if node == "__interrupt__":
            self.finish_reason = "tool-calls"  # a Form waits for the user: the answer ends here, and goes on when it is answered
        elif node == "agent":
            last = update["messages"][-1]
            for call in last.tool_calls:
                await self.agent_step()
                await self._ensure_text_closed()
                await self._ensure_reasoning_closed()
                self.write_event_to_stream(ToolInputStartEvent(toolCallId=call["id"], toolName=call["name"]))
                self.write_event_to_stream(
                    ToolInputAvailableEvent(toolCallId=call["id"], toolName=call["name"], input=call["args"], providerMetadata={"lgagent": kind_of_call(last, call)})
                )
        elif node != "guard":  # a refusal reaches the page as topic.blocked, not as the guard's update
            await self._ensure_step_open()
            self.in_agent = False  # the next model call is a step of its own
            for message in update["messages"]:
                if message.status == "error":
                    # The protocol calls this field `errorText`; the library writes `error`, so both go out.
                    self.write_event_to_stream(ToolOutputErrorEvent(toolCallId=message.tool_call_id, error=message.text, errorText=message.text))
                else:
                    self.write_event_to_stream(ToolOutputAvailableEvent(toolCallId=message.tool_call_id, output=message.text))

    async def event(self, chunk: dict) -> None:
        name = chunk["event"]
        if name == TOPIC_BLOCKED:
            await self.new_step()
            await self.write_data("topic-blocked", {"text": chunk["text"]})
            await self.write_text(chunk["text"])
        elif name == MCP_NEEDS_AUTH:
            await self.write_data("mcp-needs-auth", {"server": chunk["server"]}, transient=True)
        elif name == TASK_DELTA:
            await self.write_data("subagent-delta", {"subtaskId": chunk["id"], "text": chunk["text"]}, transient=True)
        elif name in TASK_STATUS:
            task = self.tasks.setdefault(chunk["id"], {"subtaskId": chunk["id"], "title": "", "toolCount": 0})
            if name == TASK_STARTED:
                task["title"] = chunk["description"]
            elif name == TASK_TOOL_CALL:
                task["toolCount"] += 1
                task["lastTool"] = chunk["name"]
            task["status"] = TASK_STATUS[name]
            await self.write_data("subagent", dict(task), id=chunk["id"])

    async def interrupt(self) -> None:
        await self._ensure_started()  # the library's abort does not write the start a message needs
        await self._ensure_step_closed()
        await self.abort("interrupted")


async def encode(message_id: str, source: AsyncIterator[tuple], *, refusals: tuple[type[Exception], ...], empty_ok: bool = False) -> AsyncIterator[str]:
    """A Run as SSE lines, `[DONE]` last. A refusal before anything came is raised, so the caller can answer it with a plain error;
    any other failure is the last frame, and says only what type it was, because library errors can echo URLs and tokens.
    With `empty_ok`, a Run with nothing to say produces nothing at all."""
    stream = RunStream(message_id)
    seen = False
    try:
        async with aclosing(source):
            async for mode, chunk in source:
                seen = True
                await stream.feed(mode, chunk)
                for line in stream.drain():
                    yield line
        if not seen and empty_ok:
            return
        await stream.finish(stream.finish_reason)
    except RunInterrupted:
        await stream.interrupt()
    except Exception as err:
        if not seen and isinstance(err, refusals):
            raise
        await stream.error(type(err).__name__)
    for line in stream.drain():
        yield line


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def session_json(info: SessionInfo) -> dict:
    return {"id": info.id, "title": info.title, "created_at": _iso(info.created_at), "updated_at": _iso(info.updated_at), "running": info.running}


def _tool_part(message: AIMessage, call: dict, answer: ToolMessage | None) -> dict:
    part = {"type": f"tool-{call['name']}", "toolCallId": call["id"], "input": call["args"], "callProviderMetadata": {"lgagent": kind_of_call(message, call)}}
    if answer is None:
        return {**part, "state": "input-available"}
    if answer.status == "error":
        return {**part, "state": "output-error", "errorText": answer.text}
    return {**part, "state": "output-available", "output": answer.text}


def history(messages: list[BaseMessage], *, session_id: str) -> list[dict]:
    """The stored conversation as the page reads it: each user message, and the one message the Run that answered it made of its steps.
    A call with no result yet (a Form waiting, or a Run cut off) is `input-available`."""
    ui: list[dict] = []
    reply: dict | None = None
    answers = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    for message in messages:
        if isinstance(message, HumanMessage):
            parts: list[dict] = [{"type": "text", "text": message.text}] if message.text else []
            for ref in message.additional_kwargs.get("attachments", []):
                url = f"/sessions/{session_id}/attachments/{ref['id']}"
                parts.append({"type": "file", "url": url, "filename": ref["name"], "mediaType": ref["mime"], "providerMetadata": {"lgagent": {"id": ref["id"], "size": ref["size"]}}})
            ui.append({"id": message.id, "role": "user", "parts": parts})
            reply = None
        elif isinstance(message, AIMessage):
            if reply is None:
                reply = {"id": f"a-{ui[-1]['id'] if ui else 0}", "role": "assistant", "parts": []}
                ui.append(reply)
            reply["parts"].append({"type": "step-start"})
            if message.additional_kwargs.get("blocked"):
                reply["parts"].append({"type": "data-topic-blocked", "data": {"text": message.text}})
            if message.text:
                reply["parts"].append({"type": "text", "text": message.text})
            reply["parts"].extend(_tool_part(message, call, answers.get(call["id"])) for call in message.tool_calls)
    return ui


class BadMessage(ValueError):
    """A request body that does not hold a user message the engine can take; its text is ours, so it can be shown."""


_DATA_URL = re.compile(r"data:[^,]*;base64,(.*)", re.DOTALL)


def user_message(body: dict) -> tuple[str, list[Attachment]]:
    """The text and the files of the request's last message, which must be the user's. The stored conversation is the engine's: the rest is not read."""
    messages = body.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    if not isinstance(last, dict) or last.get("role") != "user" or not isinstance(last.get("parts"), list):
        raise BadMessage("the last message must be a user message with parts")
    texts, files = [], []
    for part in last["parts"]:
        if not isinstance(part, dict):
            raise BadMessage("a part must be an object")
        if part.get("type") == "text":
            if not isinstance(part.get("text"), str):
                raise BadMessage("text must be a string")
            texts.append(part["text"])
        elif part.get("type") == "file":
            name, url = part.get("filename"), part.get("url")
            found = _DATA_URL.fullmatch(url) if isinstance(url, str) else None
            if not isinstance(name, str) or not found:
                raise BadMessage("a file needs a name and a base64 data URL")
            try:
                files.append(Attachment(name, base64.b64decode(found.group(1), validate=True)))
            except ValueError:  # binascii.Error, or a character that is not ASCII at all
                raise BadMessage(f"attachment {name} is not valid base64") from None
    return "".join(texts), files
````

Expected: 文件写好。

- [ ] **Step 4: 再跑测试**

````powershell
uv run pytest -q tests/test_ui_stream.py
````

Expected: 32 个全部通过。

## Task 3: HTTP 层改用 UIMessageStream，删掉旧的 SSE 编码

**Files:**

- Modify: `src/lgagent/server.py`
- Delete: `src/lgagent/wire.py`、`tests/test_wire.py`
- Modify: `pyproject.toml`（去掉 `sse-starlette`）
- Modify: `tests/http_helpers.py`、`tests/test_server.py`、`tests/test_server_sessions.py`、`tests/test_topic_http.py`、`tests/test_server_attachments.py`、`tests/test_server_ownership.py`、`tests/test_serve.py`、`tests/test_playground_demo.py`

**Interfaces:**

- Consumes: 任务 1 的 `Engine.anchor`、`send(message_id=)`；任务 2 的 `encode`、`history`、`session_json`、`user_message`、`BadMessage`
- Produces: `POST /sessions/{id}/messages` 收 `{messages:[UIMessage]}`；`/form/reply`、`/form/cancel`、`/resume`、`/events` 返回 UIMessageStream；`GET /sessions/{id}/messages` 与 `.../subagents/{id}/messages` 返回 `{messages: UIMessage[], interrupted}` / `{messages: UIMessage[]}`；`/events` 没有 Run 时 204
- Produces: `tests/http_helpers.py` 的 `frames(response)`、`types(frames)`、`user_message(text, files=())`，给 HTTP 测试用

**Checks:**

- `uv run pytest -q tests/test_server.py tests/test_server_sessions.py tests/test_topic_http.py tests/test_server_attachments.py tests/test_server_ownership.py tests/test_serve.py tests/test_playground_demo.py`
- `uv run pytest -q`

- [ ] **Step 1: 先改 HTTP 测试：请求体换成 `{messages:[…]}`，断言换成帧**

修改 `tests/http_helpers.py`、`tests/test_server.py`、`tests/test_server_sessions.py`、`tests/test_topic_http.py`、`tests/test_server_attachments.py`、`tests/test_server_ownership.py`、`tests/test_serve.py`、`tests/test_playground_demo.py`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-03.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-03.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/tests/http_helpers.py b/tests/http_helpers.py
index 156fb16..1c3bd0b 100644
--- a/tests/http_helpers.py
+++ b/tests/http_helpers.py
@@ -1,4 +1,4 @@
-import json
+﻿import json
 from contextlib import asynccontextmanager
 
 import httpx
@@ -17,5 +17,17 @@ async def serving(db, model, user="alice", **engine_args):
 
 
 def frames(response) -> list[dict]:
-    """The events of a finished SSE response."""
-    return [json.loads(line.removeprefix("data:")) for line in response.text.splitlines() if line.startswith("data:")]
+    """The frames of a finished stream; the closing `[DONE]` is not one."""
+    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ") and "[DONE]" not in line]
+
+
+def types(response) -> list[str]:
+    """What the frames say, leaving out the ones that only open and close parts and steps."""
+    return [f["type"] for f in frames(response) if f["type"] not in ("start-step", "finish-step", "text-start", "text-end")]
+
+
+def user_message(text: str = "", *files: dict) -> dict:
+    """The body of a message as `useChat` sends it: the last user message, whose parts are its text and its files ({"name", "data": base64})."""
+    parts = [{"type": "text", "text": text}] if text else []
+    parts += [{"type": "file", "url": f"data:{f.get('mime', 'text/plain')};base64,{f['data']}", "filename": f["name"]} for f in files]
+    return {"messages": [{"id": "u1", "role": "user", "parts": parts}]}
diff --git a/tests/test_playground_demo.py b/tests/test_playground_demo.py
index 4260f5b..4d5cfd5 100644
--- a/tests/test_playground_demo.py
+++ b/tests/test_playground_demo.py
@@ -2,7 +2,7 @@ import json
 
 import pytest
 
-from http_helpers import frames, serving
+from http_helpers import frames, serving, types, user_message
 from playground_demo import make_guard, make_model, make_root
 
 
@@ -16,57 +16,60 @@ def root(tmp_path):
     return make_root(tmp_path / "agent-data")
 
 
+def calls_of(events):
+    return [(e["toolName"], e["providerMetadata"]["lgagent"]["kind"], e["providerMetadata"]["lgagent"].get("server")) for e in events if e["type"] == "tool-input-available"]
+
+
 async def say(http, text, session="s1"):
-    return frames(await http.post(f"/sessions/{session}/messages", json={"text": text}))
+    return frames(await http.post(f"/sessions/{session}/messages", json=user_message(text)))
 
 
 async def test_the_tools_message_shows_every_kind_of_tool_but_a_subagent(db, root):
     async with serving(db, make_model(), root=root) as (http, _):
         events = await say(http, "use all the tools")
-        calls = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "tool.call"]
-        assert calls == [("add", "builtin", None), ("Skill", "skill", None), ("my_web_echo", "mcp", "my_web"), ("made_up_tool", "unknown", None)]
-        assert events[-1]["type"] == "run.done"
+        assert calls_of(events) == [("add", "builtin", None), ("Skill", "skill", None), ("my_web_echo", "mcp", "my_web"), ("made_up_tool", "unknown", None)]
+        assert events[-1]["type"] == "finish"
 
 
 async def test_the_subagent_message_shows_a_subagent_that_uses_tools(db, root):
     async with serving(db, make_model(), root=root) as (http, _):
         events = await say(http, "delegate to a subagent")
-        types = [e["type"] for e in events]
-        assert "task.started" in types and "task.finished" in types
-        inner = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "task.tool_call"]
-        assert inner == [("add", "builtin", None), ("my_web_echo", "mcp", "my_web")]
+        snapshots = [e["data"] for e in events if e["type"] == "data-subagent"]
+        assert [s["status"] for s in snapshots] == ["running", "running", "running", "completed"]
+        assert (snapshots[-1]["title"], snapshots[-1]["toolCount"], snapshots[-1]["lastTool"]) == ("add numbers", 2, "my_web_echo")
 
 
 async def test_the_form_message_asks_a_form_and_goes_on_after_the_answer(db, root):
     async with serving(db, make_model(), root=root) as (http, _):
         events = await say(http, "ask me a form")
-        assert [e["type"] for e in events][-2:] == ["form.requested", "run.done"]
-        form_id = events[-2]["data"]["form_id"]
+        asked = next(e for e in events if e["type"] == "tool-input-available")
+        assert asked["toolName"] == "AskForm" and events[-1] == {"type": "finish", "finishReason": "tool-calls"}
         answer = {"city": "Paris", "guests": 2, "vegan": False, "days": ["Sat"]}
         reply = frames(await http.post("/sessions/s1/form/reply", json={"answer": answer}))
-        assert reply[-1]["type"] == "run.done"
+        assert reply[-1]["type"] == "finish"
         # the answer reached the tool call the form was asked from, with its types intact
-        result = next(e["data"] for e in reply if e["type"] == "tool.result")
-        assert result["name"] == "AskForm" and result["id"] == form_id
-        assert json.loads(result["content"]) == answer
+        result = next(e for e in reply if e["type"] == "tool-output-available")
+        assert result["toolCallId"] == asked["toolCallId"]
+        assert json.loads(result["output"]) == answer
 
 
 async def test_the_whoami_message_calls_the_oauth_servers_tool(db, root):
     async with serving(db, make_model(), root=root) as (http, _):
         events = await say(http, "whoami")
         # this root has no `demo` server, so the call is to a tool nobody has; the playground's own root does have it
-        assert [(e["data"]["name"], e["data"]["kind"]) for e in events if e["type"] == "tool.call"] == [("demo_whoami", "unknown")]
+        assert [(name, kind) for name, kind, _ in calls_of(events)] == [("demo_whoami", "unknown")]
 
 
 async def test_anything_else_is_echoed_with_a_note_on_its_files(db, root):
     async with serving(db, make_model(), root=root) as (http, _):
         events = await say(http, "hello there")
-        assert "You said: 'hello there'." in "".join(e["data"]["text"] for e in events if e["type"] == "text.delta")
+        assert "You said: 'hello there'." in "".join(e["delta"] for e in events if e["type"] == "text-delta")
 
 
 async def test_a_message_about_the_weather_is_blocked_by_the_demo_guard(db, root):
     (root / "global" / "topics.md").write_text("Anything but the weather.", encoding="utf-8")
     async with serving(db, make_model(), guard_model=make_guard(), root=root) as (http, _):
-        assert [e["type"] for e in await say(http, "what is the weather?")] == ["topic.blocked", "run.done"]
-        assert [e["type"] for e in await say(http, "今天天气怎么样？", session="s3")] == ["topic.blocked", "run.done"]
-        assert (await say(http, "hello", session="s2"))[-1]["type"] == "run.done"
+        blocked = ["start", "start-step", "data-topic-blocked", "text-start", "text-delta", "text-end", "finish-step", "finish"]
+        assert [e["type"] for e in await say(http, "what is the weather?")] == blocked
+        assert [e["type"] for e in await say(http, "今天天气怎么样？", session="s3")] == blocked
+        assert (await say(http, "hello", session="s2"))[-1]["type"] == "finish"
diff --git a/tests/test_serve.py b/tests/test_serve.py
index 357f7a1..041c943 100644
--- a/tests/test_serve.py
+++ b/tests/test_serve.py
@@ -8,6 +8,7 @@ import uvicorn
 from langchain_core.messages import ToolMessage
 
 from fakes import FakeModel, ai, calls, is_subagent
+from http_helpers import user_message
 from lgagent import cli
 from lgagent.engine import Engine
 from lgagent.server import Server, create_app, parse_args
@@ -65,17 +66,17 @@ async def test_a_client_leaving_does_not_stop_the_run(db):
         port = server.servers[0].sockets[0].getsockname()[1]
         try:
             async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"X-User-Id": "alice"}) as http:
-                async with http.stream("POST", "/sessions/s1/messages", json={"text": "go"}) as response:
+                async with http.stream("POST", "/sessions/s1/messages", json=user_message("go")) as response:
                     assert response.headers["content-type"].startswith("text/event-stream")
                     lines = []
                     async for line in response.aiter_lines():
                         lines.append(line)
-                        if "task.started" in line:
+                        if '"type":"data-subagent"' in line:
                             break  # leaving while the Subagent is still working
                 async with asyncio.timeout(10):
-                    while (await http.get("/sessions/s1/messages")).json()["messages"][-1].get("text") != "all done":
+                    while "all done" not in str((await http.get("/sessions/s1/messages")).json()["messages"][-1]):
                         await asyncio.sleep(0.1)
         finally:
             server.should_exit = True
             await serving
-        assert any("task.started" in line for line in lines)
+        assert any('"type":"data-subagent"' in line for line in lines)
diff --git a/tests/test_server.py b/tests/test_server.py
index 749effc..6a2342f 100644
--- a/tests/test_server.py
+++ b/tests/test_server.py
@@ -4,9 +4,10 @@ import pytest
 from langchain_core.messages import ToolMessage
 
 from fakes import FakeModel, ai, calls, is_subagent
-from http_helpers import frames, serving
+from http_helpers import frames, serving, types, user_message
 from lgagent.engine import WrongUser
-from lgagent.server import _events, _sse
+from lgagent.server import _sse
+from lgagent.ui_stream import encode
 
 FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}
 
@@ -51,20 +52,16 @@ async def test_the_history_of_a_session(db):
         await drain(engine.send("s1", "hi", user_id="alice"))
         response = await http.get("/sessions/s1/messages")
         assert response.status_code == 200
-        assert response.json() == {
-            "messages": [
-                {"role": "user", "text": "hi"},
-                {"role": "assistant", "text": "hello", "tool_calls": []},
-            ],
-            "form": None,
-            "interrupted": False,
-        }
+        [user, reply] = response.json()["messages"]
+        assert user["role"] == "user" and user["parts"] == [{"type": "text", "text": "hi"}]
+        assert reply == {"id": f"a-{user['id']}", "role": "assistant", "parts": [{"type": "step-start"}, {"type": "text", "text": "hello"}]}
+        assert response.json()["interrupted"] is False
 
 
 async def test_a_session_nobody_used_has_an_empty_history(db):
     async with serving(db, hello()) as (http, _):
         session = (await http.post("/sessions")).json()["session_id"]
-        assert (await http.get(f"/sessions/{session}/messages")).json() == {"messages": [], "form": None, "interrupted": False}
+        assert (await http.get(f"/sessions/{session}/messages")).json() == {"messages": [], "interrupted": False}
 
 
 async def test_another_user_gets_not_found_and_learns_nothing(db):
@@ -79,8 +76,9 @@ async def test_the_history_carries_the_pending_form(db):
     model = FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))
     async with serving(db, model) as (http, engine):
         await drain(engine.send("s1", "go", user_id="alice"))
-        form = (await http.get("/sessions/s1/messages")).json()["form"]
-        assert form == {"form_id": "f1", "fields": [{"key": "city", "type": "string", "label": "City", "options": [], "custom": False}]}
+        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
+        asking = next(p for p in reply["parts"] if p["type"] == "tool-AskForm")
+        assert (asking["toolCallId"], asking["state"], asking["input"]) == ("f1", "input-available", FORM_ARGS)
 
 
 async def test_the_history_of_a_subagent(db):
@@ -94,14 +92,10 @@ async def test_the_history_of_a_subagent(db):
     async with serving(db, FakeModel(respond=respond)) as (http, engine):
         await drain(engine.send("s1", "go", user_id="alice"))
         response = await http.get("/sessions/s1/subagents/c1/messages")
-        assert [m["text"] for m in response.json()["messages"]] == ["p", "sub done"]
+        assert [p["text"] for m in response.json()["messages"] for p in m["parts"] if p["type"] == "text"] == ["p", "sub done"]
         assert (await http.get("/sessions/s1/subagents/c1/messages", headers={"X-User-Id": "bob"})).status_code == 404
 
 
-def types(response):
-    return [e["type"] for e in frames(response)]
-
-
 def form_model(answers=None):
     def respond(messages):
         if isinstance(messages[-1], ToolMessage):
@@ -114,13 +108,13 @@ def form_model(answers=None):
 
 async def test_a_message_streams_the_run_and_ends_it(db):
     async with serving(db, hello()) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"text": "hi"})
+        response = await http.post("/sessions/s1/messages", json=user_message("hi"))
         assert response.status_code == 200
         assert response.headers["content-type"].startswith("text/event-stream")
-        assert frames(response) == [
-            {"type": "text.delta", "data": {"text": "hello"}},
-            {"type": "run.done", "data": {}},
-        ]
+        assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
+        assert types(response) == ["start", "text-delta", "finish"]
+        assert frames(response)[0]["messageId"].startswith("a-")
+        assert next(f for f in frames(response) if f["type"] == "text-delta")["delta"] == "hello"
 
 
 async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db):
@@ -130,40 +124,47 @@ async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db):
         return calls(("c1", "add", {"a": 2, "b": 3}))
 
     async with serving(db, FakeModel(respond=respond)) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"text": "2+3?"})
-        assert frames(response) == [
-            {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 2, "b": 3}, "kind": "builtin"}},
-            {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "success", "kind": "builtin"}},
-            {"type": "text.delta", "data": {"text": "sum=5"}},
-            {"type": "run.done", "data": {}},
-        ]
+        response = await http.post("/sessions/s1/messages", json=user_message("2+3?"))
+        sent = frames(response)
+        assert types(response) == ["start", "tool-input-start", "tool-input-available", "tool-output-available", "text-delta", "finish"]
+        assert next(f for f in sent if f["type"] == "tool-input-available") == {
+            "type": "tool-input-available",
+            "toolCallId": "c1",
+            "toolName": "add",
+            "input": {"a": 2, "b": 3},
+            "providerMetadata": {"lgagent": {"kind": "builtin"}},
+        }
+        assert next(f for f in sent if f["type"] == "tool-output-available")["output"] == "5"
+        assert next(f for f in sent if f["type"] == "text-delta")["delta"] == "sum=5"
 
 
 async def test_a_form_pauses_the_run_and_a_reply_continues_it(db):
     answers = []
     async with serving(db, form_model(answers)) as (http, _):
-        first = frames(await http.post("/sessions/s1/messages", json={"text": "go"}))
-        assert [e["type"] for e in first] == ["tool.call", "form.requested", "run.done"]
-        assert first[1]["data"]["form_id"] == "f1"
+        first = await http.post("/sessions/s1/messages", json=user_message("go"))
+        assert types(first) == ["start", "tool-input-start", "tool-input-available", "finish"]
+        assert frames(first)[-1]["finishReason"] == "tool-calls"
         second = await http.post("/sessions/s1/form/reply", json={"answer": {"city": "Paris"}})
-        assert types(second) == ["tool.result", "text.delta", "run.done"]
+        assert types(second) == ["start", "tool-output-available", "text-delta", "finish"]
+        assert frames(second)[0]["messageId"] == frames(first)[0]["messageId"]  # the answer goes on in the same message
         assert answers == [("success", '{"city": "Paris"}')]
-        assert (await http.get("/sessions/s1/messages")).json()["form"] is None
+        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
+        assert [p["state"] for p in reply["parts"] if p["type"] == "tool-AskForm"] == ["output-available"]
 
 
 async def test_a_form_can_be_cancelled(db):
     answers = []
     async with serving(db, form_model(answers)) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         response = await http.post("/sessions/s1/form/cancel", json={"message": "no thanks"})
-        assert types(response) == ["tool.result", "text.delta", "run.done"]
+        assert types(response) == ["start", "tool-output-error", "text-delta", "finish"]
         assert answers == [("error", "User cancelled this question: no thanks")]
 
 
 async def test_a_form_can_be_cancelled_without_a_body(db):
     answers = []
     async with serving(db, form_model(answers)) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         assert (await http.post("/sessions/s1/form/cancel")).status_code == 200
         assert answers == [("error", "User cancelled this question: User cancelled this question")]
 
@@ -181,22 +182,22 @@ async def test_a_bad_message_body_is_refused(db, request_body):
 @pytest.mark.parametrize("request_body", [{"json": {}}, {"json": {"answer": []}}, {"content": b"["}])
 async def test_a_bad_reply_body_is_refused(db, request_body):
     async with serving(db, form_model()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         assert (await http.post("/sessions/s1/form/reply", **request_body)).status_code == 400
 
 
 async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stays(db):
     async with serving(db, form_model()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         response = await http.post("/sessions/s1/form/reply", json={"answer": {"city": 5}})
         assert response.status_code == 400 and "city" in response.json()["error"]
-        assert (await http.get("/sessions/s1/messages")).json()["form"]["form_id"] == "f1"
+        assert (await http.get("/sessions/s1/messages")).json()["messages"][-1]["parts"][-1]["state"] == "input-available"
 
 
 @pytest.mark.parametrize(
     "path, body, error",
     [
-        ("/sessions/s1/messages", {"text": "again"}, "a form is waiting for an answer"),
+        ("/sessions/s1/messages", user_message("again"), "a form is waiting for an answer"),
         ("/sessions/{other}/form/reply", {"answer": {}}, "no form is waiting for an answer"),
         ("/sessions/{other}/form/cancel", {}, "no form is waiting for an answer"),
         ("/sessions/{other}/resume", None, "nothing to resume"),
@@ -204,7 +205,7 @@ async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stay
 )
 async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, error):
     async with serving(db, form_model()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         other = (await http.post("/sessions")).json()["session_id"]  # a Session with no form and nothing to resume
         response = await http.post(path.format(other=other), json=body)
         assert (response.status_code, response.json()) == (409, {"error": error})
@@ -212,9 +213,9 @@ async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, e
 
 async def test_another_user_cannot_use_a_session(db):
     async with serving(db, form_model()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
+        await http.post("/sessions/s1/messages", json=user_message("go"))
         bob = {"X-User-Id": "bob"}
-        for path, body in [("/sessions/s1/messages", {"text": "x"}), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
+        for path, body in [("/sessions/s1/messages", user_message("x")), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
             response = await http.post(path, json=body, headers=bob)
             assert (response.status_code, response.json()) == (404, {"error": "not found"})
         assert (await http.get("/sessions/s1/events", headers=bob)).status_code == 404
@@ -222,26 +223,27 @@ async def test_another_user_cannot_use_a_session(db):
 
 async def test_a_session_has_one_run_at_a_time(db):
     async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
-        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
+        first = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("a")))
         await asyncio.sleep(0.2)
-        response = await http.post("/sessions/s1/messages", json={"text": "b"})
+        response = await http.post("/sessions/s1/messages", json=user_message("b"))
         assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
-        assert types(await first) == ["text.delta", "run.done"]
+        assert types(await first) == ["start", "text-delta", "finish"]
 
 
 async def test_a_second_client_can_follow_a_run_from_its_start(db):
     async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
-        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
+        first = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("a")))
         await asyncio.sleep(0.2)
         follower = await http.get("/sessions/s1/events")
-        assert frames(follower) == frames(await first)
-        assert types(follower) == ["text.delta", "run.done"]
+        assert types(follower) == types(await first) == ["start", "text-delta", "finish"]
+        assert frames(follower)[0] == frames(await first)[0]  # the same message, so a page that follows a Run can replace its own copy
 
 
-async def test_following_a_session_without_a_run_just_ends(db):
+async def test_following_a_session_without_a_run_is_no_content(db):
     async with serving(db, hello()) as (http, _):
         session = (await http.post("/sessions")).json()["session_id"]
-        assert frames(await http.get(f"/sessions/{session}/events")) == [{"type": "run.done", "data": {}}]
+        response = await http.get(f"/sessions/{session}/events")
+        assert (response.status_code, response.content) == (204, b"")
 
 
 async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
@@ -249,9 +251,9 @@ async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
         raise RuntimeError("TOPSECRET")
 
     async with serving(db, FakeModel(respond=respond)) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"text": "go"})
+        response = await http.post("/sessions/s1/messages", json=user_message("go"))
         assert response.status_code == 200
-        assert frames(response) == [{"type": "run.error", "data": {"error": "RuntimeError"}}]
+        assert [f["type"] for f in frames(response)][-1] == "error" and frames(response)[-1]["errorText"] == "RuntimeError"
         assert "TOPSECRET" not in response.text
 
 
@@ -272,7 +274,7 @@ async def test_an_interrupted_run_is_reported_and_can_be_resumed(db):
     async with serving(db, FakeModel(respond=respond)) as (http, _):
         assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is True
         response = await http.post("/sessions/s1/resume")
-        assert types(response)[-2:] == ["text.delta", "run.done"]
+        assert types(response)[-2:] == ["text-delta", "finish"]
         assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is False
 
 
@@ -299,27 +301,31 @@ def a_source(*items, then=None, closed=None):
 STARTED = ("custom", {"event": "task.started", "id": "t1", "description": "d"})
 
 
+def lines_of(source):
+    return encode("a-1", source, refusals=(WrongUser,))
+
+
 async def test_a_refusal_before_the_first_event_escapes_so_it_can_be_an_error_response():
     with pytest.raises(WrongUser):
-        await anext(_events(a_source(then=WrongUser("s1"))))
+        await anext(lines_of(a_source(then=WrongUser("s1"))))
 
 
-async def test_a_refusal_after_the_first_event_is_an_ordinary_run_error():
-    events = [e["type"] async for e in _events(a_source(STARTED, then=WrongUser("s1")))]
-    assert events == ["task.started", "run.error"]
+async def test_a_refusal_after_the_first_event_is_an_ordinary_error_frame():
+    lines = [line async for line in lines_of(a_source(STARTED, then=WrongUser("s1")))]
+    assert '"type":"error"' in lines[-2]
 
 
 async def test_leaving_a_stream_closes_the_source_behind_it():
     closed = []
-    events = _events(a_source(STARTED, STARTED, closed=closed))
-    await anext(events)
-    await events.aclose()
+    lines = lines_of(a_source(STARTED, STARTED, closed=closed))
+    await anext(lines)
+    await lines.aclose()
     assert closed == [True]
 
 
 async def test_a_response_that_is_dropped_closes_the_source_behind_it():
     closed = []
-    response = await _sse(a_source(STARTED, STARTED, closed=closed))
+    response = await _sse(a_source(STARTED, STARTED, closed=closed), "a-1")
     await anext(aiter(response.body_iterator))
     await response.body_iterator.aclose()
     assert closed == [True]
@@ -328,7 +334,7 @@ async def test_a_response_that_is_dropped_closes_the_source_behind_it():
 @pytest.mark.parametrize("path", ["/sessions/s1/form/reply", "/sessions/s1/form/cancel", "/mcp/demo/authorize/complete"])
 async def test_routes_that_take_small_bodies_refuse_large_ones(db, path):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "hi"})  # the Session has to exist for its routes to be reached
+        await http.post("/sessions/s1/messages", json=user_message("hi"))  # the Session has to exist for its routes to be reached
         response = await http.post(path, json={"answer": {"x": "y" * 70_000}, "message": "y" * 70_000, "callback_url": "y" * 70_000})
         assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})
 
@@ -343,7 +349,8 @@ async def test_the_history_says_what_kind_of_tool_each_call_and_result_was(db):
         return ai("sub done") if is_subagent(messages) else respond(messages)
 
     async with serving(db, FakeModel(respond=sub_answer)) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "go"})
-        messages = (await http.get("/sessions/s1/messages")).json()["messages"]
-        assert [(c["name"], c["kind"]) for c in messages[1]["tool_calls"]] == [("add", "builtin"), ("Task", "subagent"), ("nope", "unknown")]
-        assert sorted((m["name"], m["kind"]) for m in messages if m["role"] == "tool") == [("Task", "subagent"), ("add", "builtin"), ("nope", "unknown")]
+        await http.post("/sessions/s1/messages", json=user_message("go"))
+        [_, reply] = (await http.get("/sessions/s1/messages")).json()["messages"]
+        tools = [p for p in reply["parts"] if p["type"].startswith("tool-")]
+        assert [(p["type"], p["callProviderMetadata"]["lgagent"]["kind"]) for p in tools] == [("tool-add", "builtin"), ("tool-Task", "subagent"), ("tool-nope", "unknown")]
+        assert [p["state"] for p in tools] == ["output-available", "output-available", "output-error"]
diff --git a/tests/test_server_attachments.py b/tests/test_server_attachments.py
index b49f7d8..fb47373 100644
--- a/tests/test_server_attachments.py
+++ b/tests/test_server_attachments.py
@@ -4,7 +4,7 @@ import pytest
 from langchain_core.messages import HumanMessage
 
 from fakes import FakeModel, ai
-from http_helpers import frames, serving
+from http_helpers import frames, serving, user_message
 
 BOB = {"X-User-Id": "bob"}
 PNG = b"\x89PNG\r\n\x1a\n" + b"UNIQUE-IMAGE-PAYLOAD"
@@ -24,20 +24,24 @@ def file(name, data):
 
 
 async def upload(http, *files, text="look", session="s1", headers=None):
-    response = await http.post(f"/sessions/{session}/messages", json={"text": text, "attachments": list(files)}, headers=headers)
+    response = await http.post(f"/sessions/{session}/messages", json=user_message(text, *files), headers=headers)
     return response
 
 
 async def attachments_of(http, session="s1"):
     history = (await http.get(f"/sessions/{session}/messages")).json()["messages"]
-    return history[0]["attachments"]
+    return [
+        {"id": p["providerMetadata"]["lgagent"]["id"], "name": p["filename"], "mime": p["mediaType"], "size": p["providerMetadata"]["lgagent"]["size"]}
+        for p in history[0]["parts"]
+        if p["type"] == "file"
+    ]
 
 
 async def test_the_model_gets_the_files_and_the_history_lists_them_without_bytes(db):
     model = hello()
     async with serving(db, model) as (http, _):
         response = await upload(http, file("notes.txt", b"remember the milk"), file("red.png", PNG))
-        assert response.status_code == 200 and frames(response)[-1]["type"] == "run.done"
+        assert response.status_code == 200 and frames(response)[-1]["type"] == "finish"
         listed = await attachments_of(http)
         assert [(a["name"], a["mime"], a["size"]) for a in listed] == [("notes.txt", "text/plain", 17), ("red.png", "image/png", len(PNG))]
         assert "UNIQUE-IMAGE-PAYLOAD" not in str((await http.get("/sessions/s1/messages")).json())
@@ -47,7 +51,7 @@ async def test_the_model_gets_the_files_and_the_history_lists_them_without_bytes
 
 async def test_a_message_can_be_just_files(db):
     async with serving(db, hello()) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"attachments": [file("a.md", b"# hi")]})
+        response = await http.post("/sessions/s1/messages", json=user_message("", file("a.md", b"# hi")))
         assert response.status_code == 200
         assert (await http.get("/sessions")).json()["sessions"][0]["title"] == "a.md"
 
@@ -56,16 +60,14 @@ async def test_a_message_can_be_just_files(db):
     "body",
     [
         {},
-        {"text": " "},
-        {"text": 5},
-        {"text": "x", "attachments": "a.txt"},
-        {"text": "x", "attachments": ["a.txt"]},
-        {"text": "x", "attachments": [{"data": "eA=="}]},
-        {"text": "x", "attachments": [{"name": "a.txt"}]},
-        {"text": "x", "attachments": [{"name": 5, "data": "eA=="}]},
-        {"text": "x", "attachments": [{"name": "a.txt", "data": "not base64!"}]},
-        {"text": "x", "attachments": [{"name": "a.txt", "data": "eA"}]},
-        {"text": "x", "attachments": [{"name": "a.txt", "data": "é"}]},
+        {"messages": []},
+        {"messages": [{"role": "user", "parts": [{"type": "text", "text": 5}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "a.txt"}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "url": "data:text/plain;base64,eA=="}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": 5, "url": "data:text/plain;base64,eA=="}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,not base64!"}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,eA"}]}]},
+        {"messages": [{"role": "user", "parts": [{"type": "file", "filename": "a.txt", "url": "data:text/plain;base64,é"}]}]},
     ],
 )
 async def test_a_malformed_message_body_is_refused(db, body):
@@ -127,7 +129,7 @@ async def test_a_cut_preview_does_not_end_in_half_a_character(db):
 async def test_only_the_owner_can_read_a_file_and_only_through_its_own_session(db):
     async with serving(db, hello()) as (http, _):
         await upload(http, file("a.txt", b"mine"))
-        await http.post("/sessions/s2/messages", json={"text": "other"})
+        await http.post("/sessions/s2/messages", json=user_message("other"))
         [mine] = await attachments_of(http)
         for path, headers in [
             (f"/sessions/s1/attachments/{mine['id']}", BOB),
@@ -150,7 +152,7 @@ async def test_deleting_the_session_deletes_its_files(db):
 async def test_a_body_larger_than_the_attachments_can_make_is_refused_unread(db):
     # one 1000-byte file makes a body of at most ~1.4 KB of base64, plus 64 KB for the rest
     async with serving(db, hello(), max_attachments=1, max_attachment_bytes=1000) as (http, _):
-        big = {"text": "x" * 100_000}
+        big = user_message("x" * 100_000)
         response = await http.post("/sessions/s1/messages", json=big)
         assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})
 
@@ -160,11 +162,11 @@ async def test_a_body_larger_than_the_attachments_can_make_is_refused_unread(db)
 
         response = await http.post("/sessions/s1/messages", content=chunks())  # no Content-Length to go by
         assert response.status_code == 413
-        assert (await http.post("/sessions/s1/messages", json={"text": "fine"})).status_code == 200
+        assert (await http.post("/sessions/s1/messages", json=user_message("fine"))).status_code == 200
 
 
 async def test_a_name_that_is_not_text_is_refused_and_starts_no_session(db):
-    body = b'{"text": "x", "attachments": [{"name": "\\ud800.txt", "data": "eA=="}]}'
+    body = b'{"messages": [{"role": "user", "parts": [{"type": "file", "filename": "\\ud800.txt", "url": "data:text/plain;base64,eA=="}]}]}'
     async with serving(db, hello()) as (http, _):
         response = await http.post("/sessions/s1/messages", content=body, headers={"Content-Type": "application/json"})
         assert response.status_code == 400 and "valid text" in response.json()["error"]
diff --git a/tests/test_server_ownership.py b/tests/test_server_ownership.py
index 258bd9d..998354a 100644
--- a/tests/test_server_ownership.py
+++ b/tests/test_server_ownership.py
@@ -3,7 +3,7 @@ import base64
 import pytest
 
 from fakes import FakeModel, ai
-from http_helpers import serving
+from http_helpers import serving, user_message
 from lgagent.server import create_app
 
 BOB = {"X-User-Id": "bob"}
@@ -44,7 +44,7 @@ async def test_a_session_that_does_not_exist_is_not_found_on_every_route(db, met
 @pytest.mark.parametrize("method, path, body", ROUTES)
 async def test_someone_elses_session_looks_exactly_like_one_that_does_not_exist(db, method, path, body):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "secret"})
+        await http.post("/sessions/s1/messages", json=user_message("secret"))
         theirs = await http.request(method, path.format(id="s1"), json=body, headers=BOB)
         missing = await http.request(method, path.format(id="nope"), json=body, headers=BOB)
         assert (theirs.status_code, theirs.json()) == NOT_FOUND
@@ -55,14 +55,14 @@ async def test_the_owner_still_reaches_a_session_that_has_never_been_used(db):
     async with serving(db, hello()) as (http, _):
         session = (await http.post("/sessions")).json()["session_id"]
         assert (await http.get(f"/sessions/{session}/messages")).status_code == 200
-        assert (await http.get(f"/sessions/{session}/events")).status_code == 200
+        assert (await http.get(f"/sessions/{session}/events")).status_code == 204  # nothing to follow
         assert (await http.post(f"/sessions/{session}/interrupt")).status_code == 204
         assert (await http.post(f"/sessions/{session}/resume")).status_code == 409
 
 
 async def test_a_session_with_a_conversation_but_no_owner_cannot_be_read_by_anyone(db):
     async with serving(db, hello()) as (http, engine):
-        await http.post("/sessions/old/messages", json={"text": "left over from before owners were recorded"})
+        await http.post("/sessions/old/messages", json=user_message("left over from before owners were recorded"))
         await engine._sessions.delete("old")  # what a Session from before the registry looks like to a running engine
         for headers in (None, BOB):
             response = await http.get("/sessions/old/messages", headers=headers)
@@ -72,7 +72,7 @@ async def test_a_session_with_a_conversation_but_no_owner_cannot_be_read_by_anyo
 
 async def test_sending_still_creates_the_session_it_names(db):
     async with serving(db, hello()) as (http, _):
-        assert (await http.post("/sessions/fresh/messages", json={"text": "hi"})).status_code == 200
+        assert (await http.post("/sessions/fresh/messages", json=user_message("hi"))).status_code == 200
         assert (await http.get("/sessions/fresh/messages")).status_code == 200
 
 
@@ -86,7 +86,7 @@ async def test_malformed_ids_are_still_a_bad_request_not_a_not_found(db):
 @pytest.mark.parametrize("headers", [None, BOB], ids=["its former owner", "somebody else"])
 async def test_a_conversation_with_no_recorded_owner_looks_like_one_that_does_not_exist_on_every_route(db, method, path, body, headers):
     async with serving(db, hello()) as (http, engine):
-        await http.post("/sessions/old/messages", json={"text": "left over from before owners were recorded"})
+        await http.post("/sessions/old/messages", json=user_message("left over from before owners were recorded"))
         await engine._sessions.delete("old")
         theirs = await http.request(method, path.format(id="old"), json=body, headers=headers)
         missing = await http.request(method, path.format(id="nope"), json=body, headers=headers)
@@ -98,8 +98,8 @@ async def test_a_conversation_with_no_recorded_owner_looks_like_one_that_does_no
 async def test_a_file_of_a_conversation_with_no_recorded_owner_cannot_be_fetched(db, headers):
     async with serving(db, hello()) as (http, engine):
         file = {"name": "n.txt", "data": base64.b64encode(b"left over").decode()}
-        await http.post("/sessions/old/messages", json={"text": "see", "attachments": [file]})
-        attachment = (await http.get("/sessions/old/messages")).json()["messages"][0]["attachments"][0]["id"]
+        await http.post("/sessions/old/messages", json=user_message("see", file))
+        attachment = (await http.get("/sessions/old/messages")).json()["messages"][0]["parts"][1]["providerMetadata"]["lgagent"]["id"]
         await engine._sessions.delete("old")
         for suffix in ("", "/preview"):
             response = await http.get(f"/sessions/old/attachments/{attachment}{suffix}", headers=headers)
diff --git a/tests/test_server_sessions.py b/tests/test_server_sessions.py
index 8e77377..e744597 100644
--- a/tests/test_server_sessions.py
+++ b/tests/test_server_sessions.py
@@ -3,7 +3,7 @@ import asyncio
 import pytest
 
 from fakes import FakeModel, ai, three_subagents
-from http_helpers import frames, serving
+from http_helpers import frames, serving, types, user_message
 
 BOB = {"X-User-Id": "bob"}
 
@@ -28,15 +28,15 @@ async def test_a_session_is_created_empty_and_belongs_to_its_user(db):
         session = response.json()["session_id"]
         assert (await http.get(f"/sessions/{session}/messages")).json()["messages"] == []
         assert (await http.get(f"/sessions/{session}/messages", headers=BOB)).status_code == 404
-        assert (await http.post(f"/sessions/{session}/messages", json={"text": "mine"}, headers=BOB)).status_code == 404
+        assert (await http.post(f"/sessions/{session}/messages", json=user_message("mine"), headers=BOB)).status_code == 404
         listed = (await http.get("/sessions")).json()["sessions"]
         assert [(s["id"], s["title"], s["running"]) for s in listed] == [(session, "", False)]
 
 
 async def test_the_list_shows_title_and_times_and_only_the_users_own(db):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "plan a trip"})
-        await http.post("/sessions/s2/messages", json={"text": "other"}, headers=BOB)
+        await http.post("/sessions/s1/messages", json=user_message("plan a trip"))
+        await http.post("/sessions/s2/messages", json=user_message("other"), headers=BOB)
         [item] = (await http.get("/sessions")).json()["sessions"]
         assert (item["id"], item["title"]) == ("s1", "plan a trip")
         assert item["created_at"].endswith("+00:00") and item["updated_at"] >= item["created_at"]
@@ -46,7 +46,7 @@ async def test_the_list_shows_title_and_times_and_only_the_users_own(db):
 async def test_the_list_is_paged_with_a_cursor(db):
     async with serving(db, hello()) as (http, _):
         for n in range(5):
-            await http.post(f"/sessions/s{n}/messages", json={"text": f"m{n}"})
+            await http.post(f"/sessions/s{n}/messages", json=user_message(f"m{n}"))
         seen, cursor = [], None
         while True:
             body = (await http.get("/sessions", params={"limit": 2, **({"cursor": cursor} if cursor else {})})).json()
@@ -66,7 +66,7 @@ async def test_a_bad_cursor_or_limit_is_refused(db, params, error):
 
 async def test_an_empty_cursor_means_the_first_page(db):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "hi"})
+        await http.post("/sessions/s1/messages", json=user_message("hi"))
         response = await http.get("/sessions?limit=20&cursor=")
         assert response.status_code == 200 and [s["id"] for s in response.json()["sessions"]] == ["s1"]
 
@@ -82,7 +82,7 @@ async def test_the_session_routes_need_a_user(db):
 
 async def test_a_session_can_be_deleted(db):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "hi"})
+        await http.post("/sessions/s1/messages", json=user_message("hi"))
         assert (await http.delete("/sessions/s1")).status_code == 204
         assert (await http.get("/sessions/s1/messages")).status_code == 404  # gone, like a Session that never was
         assert (await http.get("/sessions")).json()["sessions"] == []
@@ -90,7 +90,7 @@ async def test_a_session_can_be_deleted(db):
 
 async def test_deleting_what_is_missing_or_not_yours_is_not_found(db):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "hi"})
+        await http.post("/sessions/s1/messages", json=user_message("hi"))
         for session, headers in [("nope", None), ("s1", BOB)]:
             response = await http.delete(f"/sessions/{session}", headers=headers)
             assert (response.status_code, response.json()) == (404, {"error": "not found"})
@@ -100,7 +100,7 @@ async def test_deleting_what_is_missing_or_not_yours_is_not_found(db):
 
 async def test_a_session_with_a_run_is_not_deleted(db):
     async with serving(db, slow(0.5)) as (http, _):
-        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
+        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
         await asyncio.sleep(0.2)
         response = await http.delete("/sessions/s1")
         assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
@@ -110,44 +110,44 @@ async def test_a_session_with_a_run_is_not_deleted(db):
 
 async def test_interrupting_ends_the_stream_with_run_interrupted(db):
     async with serving(db, slow()) as (http, _):
-        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
+        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
         await asyncio.sleep(0.3)
         assert (await http.post("/sessions/s1/interrupt")).status_code == 204
         response = await running
         assert response.status_code == 200
-        assert frames(response) == [{"type": "run.interrupted", "data": {}}]
+        assert frames(response) == [{"type": "start", "messageId": frames(response)[0]["messageId"]}, {"type": "abort", "reason": "interrupted"}]
         assert (await http.get("/sessions")).json()["sessions"][0]["running"] is False
 
 
 async def test_interrupting_tells_the_client_which_subagents_were_stopped(db):
     async with serving(db, three_subagents()) as (http, _):
-        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
+        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
         await asyncio.sleep(0.5)
         await http.post("/sessions/s1/interrupt")
         sent = frames(await running)
-        assert [f["type"] for f in sent][-3:] == ["task.stopped", "task.stopped", "run.interrupted"]
-        assert sorted(f["data"]["id"] for f in sent if f["type"] == "task.stopped") == ["t2", "t3"]
+        assert sent[-1] == {"type": "abort", "reason": "interrupted"}
+        assert sorted(f["id"] for f in sent if f["type"] == "data-subagent" and f["data"]["status"] == "stopped") == ["t2", "t3"]
 
 
 async def test_a_follower_sees_the_interrupt_too(db):
     async with serving(db, slow()) as (http, _):
-        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
+        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
         await asyncio.sleep(0.3)
         follower = asyncio.create_task(http.get("/sessions/s1/events"))
         await asyncio.sleep(0.2)
         await http.post("/sessions/s1/interrupt")
-        assert frames(await follower) == frames(await running) == [{"type": "run.interrupted", "data": {}}]
+        assert types(await follower) == types(await running) == ["start", "abort"]
 
 
 async def test_interrupting_a_session_without_a_run_does_nothing(db):
     async with serving(db, hello()) as (http, _):
-        await http.post("/sessions/s1/messages", json={"text": "hi"})
+        await http.post("/sessions/s1/messages", json=user_message("hi"))
         assert (await http.post("/sessions/s1/interrupt")).status_code == 204
 
 
 async def test_only_the_owner_can_interrupt(db):
     async with serving(db, slow()) as (http, _):
-        running = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "go"}))
+        running = asyncio.create_task(http.post("/sessions/s1/messages", json=user_message("go")))
         await asyncio.sleep(0.3)
         response = await http.post("/sessions/s1/interrupt", headers=BOB)
         assert (response.status_code, response.json()) == (404, {"error": "not found"})
diff --git a/tests/test_topic_http.py b/tests/test_topic_http.py
index 99fda81..9588773 100644
--- a/tests/test_topic_http.py
+++ b/tests/test_topic_http.py
@@ -3,7 +3,7 @@ import json
 import pytest
 
 from fakes import FakeModel, ai
-from http_helpers import frames, serving
+from http_helpers import frames, serving, types, user_message
 from lgagent.topics import DEFAULT_REFUSAL
 
 
@@ -30,20 +30,21 @@ def agent():
 
 async def test_a_blocked_message_streams_the_refusal_and_ends_normally(db, root):
     async with serving(db, agent(), guard_model=judge(False), root=root) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"text": "will it rain?"})
+        response = await http.post("/sessions/s1/messages", json=user_message("will it rain?"))
         assert response.status_code == 200
-        assert frames(response) == [{"type": "topic.blocked", "data": {"text": DEFAULT_REFUSAL}}, {"type": "run.done", "data": {}}]
+        assert types(response) == ["start", "data-topic-blocked", "text-delta", "finish"]
+        assert {"type": "data-topic-blocked", "data": {"text": DEFAULT_REFUSAL}} in frames(response)
         history = (await http.get("/sessions/s1/messages")).json()["messages"]
-    assert history[0] == {"role": "user", "text": "will it rain?"}
-    assert history[1]["blocked"] is True and history[1]["text"] == DEFAULT_REFUSAL
+    assert history[0]["parts"] == [{"type": "text", "text": "will it rain?"}]
+    assert history[1]["parts"][1:] == [{"type": "data-topic-blocked", "data": {"text": DEFAULT_REFUSAL}}, {"type": "text", "text": DEFAULT_REFUSAL}]
 
 
 async def test_an_allowed_message_streams_as_before_and_its_reply_is_not_marked(db, root):
     async with serving(db, agent(), guard_model=judge(True), root=root) as (http, _):
-        events = frames(await http.post("/sessions/s1/messages", json={"text": "resize my ECS"}))
+        events = frames(await http.post("/sessions/s1/messages", json=user_message("resize my ECS")))
         history = (await http.get("/sessions/s1/messages")).json()["messages"]
-    assert "topic.blocked" not in [e["type"] for e in events] and events[-1]["type"] == "run.done"
-    assert "blocked" not in history[1]
+    assert "data-topic-blocked" not in [e["type"] for e in events] and events[-1]["type"] == "finish"
+    assert "data-topic-blocked" not in [p["type"] for p in history[1]["parts"]]
 
 
 async def test_a_failed_check_ends_the_stream_with_its_error_name(db, root):
@@ -51,6 +52,6 @@ async def test_a_failed_check_ends_the_stream_with_its_error_name(db, root):
         raise RuntimeError("down")
 
     async with serving(db, agent(), guard_model=FakeModel(respond=boom), root=root) as (http, _):
-        response = await http.post("/sessions/s1/messages", json={"text": "hi"})
+        response = await http.post("/sessions/s1/messages", json=user_message("hi"))
     assert response.status_code == 200
-    assert frames(response) == [{"type": "run.error", "data": {"error": "TopicCheckFailed"}}]
+    assert types(response) == ["start", "error"] and frames(response)[-1]["errorText"] == "TopicCheckFailed"
````

Expected: 补丁应用成功。

- [ ] **Step 2: 跑测试，确认红**

````powershell
uv run pytest -q tests/test_server.py tests/test_server_sessions.py tests/test_topic_http.py tests/test_server_attachments.py tests/test_server_ownership.py tests/test_serve.py tests/test_playground_demo.py
````

Expected: 大量失败：服务端还在读 `text` / `attachments`、输出旧的 `text.delta` 事件，新测试读不到 `start` / `text-delta` 帧。

- [ ] **Step 3: 改 `server.py`**

修改 `src/lgagent/server.py`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-04.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-04.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/src/lgagent/server.py b/src/lgagent/server.py
index dcc3b83..a736043 100644
--- a/src/lgagent/server.py
+++ b/src/lgagent/server.py
@@ -1,22 +1,20 @@
 import argparse
 import asyncio
-import base64
 import html
 import json
 import logging
 import os
-from contextlib import aclosing
+import uuid
 from dataclasses import asdict
 from urllib.parse import quote
 
 import uvicorn
-from sse_starlette import EventSourceResponse
 from starlette.applications import Starlette
 from starlette.requests import Request
-from starlette.responses import HTMLResponse, JSONResponse, Response
+from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
 from starlette.routing import Route
 
-from .attachments import Attachment, AttachmentNotFound, InvalidAttachment
+from .attachments import AttachmentNotFound, InvalidAttachment
 from .catalog import InvalidServer, NoPersonalServer, UnknownServer
 from .cli import DB_PATH, ROOT
 from .engine import (
@@ -26,7 +24,6 @@ from .engine import (
     InvalidUserId,
     NoPendingForm,
     NothingToResume,
-    RunInterrupted,
     SessionBusy,
     SessionNotFound,
     WrongUser,
@@ -36,7 +33,7 @@ from .mcp_config import ServerExists
 from .mcp_oauth import AuthFailed
 from .models import make_guard_model, make_model
 from .sessions import InvalidCursor
-from .wire import done, failed, interrupted, message_json, session_json, to_events
+from .ui_stream import BadMessage, encode, history, session_json, user_message
 
 
 class BadRequest(Exception):
@@ -59,6 +56,7 @@ _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
     NothingToResume: (409, "nothing to resume"),
     InvalidAnswer: (400, None),
     BadRequest: (400, None),
+    BadMessage: (400, None),  # its text is ours
     BodyTooLarge: (413, "the body is too large"),
     InvalidAttachment: (400, None),  # its text is ours
     AttachmentNotFound: (404, "not found"),
@@ -109,38 +107,23 @@ async def _json_body(request: Request, limit: int, *, optional: bool = False) ->
     return body
 
 
-async def _events(source):
-    started = False
-    try:
-        async with aclosing(source):
-            async for mode, chunk in source:
-                for event in to_events(mode, chunk):
-                    started = True
-                    yield event
-    except Exception as err:
-        # A refusal can only come before the first event; it must reach _sse as an exception then, and be an ordinary failure after.
-        if not started and isinstance(err, tuple(_REFUSALS)):
-            raise
-        yield interrupted() if isinstance(err, RunInterrupted) else failed(err)
-        return
-    yield done()
-
-
-async def _sse(source) -> Response:
-    """Streams a Run. A refusal ends it as an ordinary error response, because it comes before the first event; any other failure comes as the last event."""
-    events = _events(source)
-    first = await anext(events)
-
-    async def frames():
+async def _sse(source, message_id: str, *, empty_ok: bool = False) -> Response:
+    """Streams a Run. A refusal comes before its first frame, so it ends as an ordinary error response; any other failure is the last frame.
+    `empty_ok` says a Run with nothing to say is not a stream but a 204: what following a Session that has no Run is."""
+    lines = encode(message_id, source, refusals=tuple(_REFUSALS), empty_ok=empty_ok)
+    first = await anext(lines, None)
+    if first is None:
+        return Response(status_code=204)
+
+    async def body():
         try:
-            yield {"data": json.dumps(first)}
-            async for event in events:
-                yield {"data": json.dumps(event)}
+            yield first
+            async for line in lines:
+                yield line
         finally:
-            await events.aclose()  # the client may leave at any point
-
-    return EventSourceResponse(frames())
+            await lines.aclose()  # the client may leave at any point
 
+    return StreamingResponse(body(), media_type="text/event-stream", headers={"x-vercel-ai-ui-message-stream": "v1", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
 
 def _page(status: int, text: str) -> Response:
     return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>lgagent</title><p>{html.escape(text)}</p>", status_code=status)
@@ -161,20 +144,6 @@ def _guarded(handler):
     return wrapper
 
 
-def _files(items) -> list[Attachment]:
-    if not isinstance(items, list):
-        raise BadRequest("attachments must be a list")
-    files = []
-    for item in items:
-        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("data"), str):
-            raise BadRequest("each attachment needs a name and base64 data")
-        try:
-            files.append(Attachment(item["name"], base64.b64decode(item["data"], validate=True)))
-        except ValueError:  # binascii.Error, or a character that is not ASCII at all
-            raise BadRequest(f"attachment {item['name']} is not valid base64") from None
-    return files
-
-
 def _content_disposition(kind: str, name: str) -> str:
     return f"{kind}; filename*=UTF-8''{quote(name)}"
 
@@ -245,57 +214,56 @@ def create_app(engine: Engine) -> Starlette:
         headers = {"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "X-Preview-Truncated": str(cut).lower()}
         return Response(data, media_type=stored.mime, headers=headers)
 
+    async def run_of(session_id: str, user_id: str, source, **options) -> Response:
+        """A Run of an existing Session, streamed under the name of the user message it answers."""
+        return await _sse(source, f"a-{await engine.anchor(session_id, user_id=user_id)}", **options)
+
     @own
-    async def history(request: Request, user_id: str) -> Response:
+    async def conversation(request: Request, user_id: str) -> Response:
         session_id = request.path_params["session_id"]
         messages = await engine.messages(session_id, user_id=user_id)
-        return JSONResponse(
-            {
-                "messages": [message_json(m) for m in messages],
-                "form": await engine.pending_form(session_id, user_id=user_id),
-                "interrupted": await engine.interrupted(session_id, user_id=user_id),
-            }
-        )
+        return JSONResponse({"messages": history(messages, session_id=session_id), "interrupted": await engine.interrupted(session_id, user_id=user_id)})
 
     @own
     async def subagent_history(request: Request, user_id: str) -> Response:
         params = request.path_params
         messages = await engine.subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
-        return JSONResponse({"messages": [message_json(m) for m in messages]})
+        return JSONResponse({"messages": history(messages, session_id=params["session_id"])})
 
     @_guarded
     async def send(request: Request, user_id: str) -> Response:
-        body = await _json_body(request, body_limit)
-        text = body.get("text", "")
-        if not isinstance(text, str):
-            raise BadRequest("text must be a string")
-        files = _files(body.get("attachments", []))
+        text, files = user_message(await _json_body(request, body_limit))
         if not text.strip() and not files:
             raise BadRequest("text or attachments are required")
-        return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id, attachments=files))
+        user_message_id = uuid.uuid4().hex
+        source = engine.send(request.path_params["session_id"], text, user_id=user_id, attachments=files, message_id=user_message_id)
+        return await _sse(source, f"a-{user_message_id}")
 
     @own
     async def resume(request: Request, user_id: str) -> Response:
-        return await _sse(engine.resume(request.path_params["session_id"], user_id=user_id))
+        session_id = request.path_params["session_id"]
+        return await run_of(session_id, user_id, engine.resume(session_id, user_id=user_id))
 
     @own
     async def reply(request: Request, user_id: str) -> Response:
         answer = (await _json_body(request, SMALL_BODY)).get("answer")
         if not isinstance(answer, dict):
             raise BadRequest("answer must be a JSON object")
-        return await _sse(engine.reply(request.path_params["session_id"], answer, user_id=user_id))
+        session_id = request.path_params["session_id"]
+        return await run_of(session_id, user_id, engine.reply(session_id, answer, user_id=user_id))
 
     @own
     async def cancel_form(request: Request, user_id: str) -> Response:
         message = (await _json_body(request, SMALL_BODY, optional=True)).get("message")
         if message is not None and not isinstance(message, str):
             raise BadRequest("message must be a string")
-        return await _sse(engine.cancel(request.path_params["session_id"], message, user_id=user_id))
+        session_id = request.path_params["session_id"]
+        return await run_of(session_id, user_id, engine.cancel(session_id, message, user_id=user_id))
 
     @own
     async def follow(request: Request, user_id: str) -> Response:
-        return await _sse(engine.subscribe(request.path_params["session_id"], user_id=user_id))
-
+        session_id = request.path_params["session_id"]
+        return await run_of(session_id, user_id, engine.subscribe(session_id, user_id=user_id), empty_ok=True)
     @_guarded
     async def mcp_list(request: Request, user_id: str) -> Response:
         return JSONResponse({"servers": [asdict(s) for s in await engine.mcp_status(user_id)]})
@@ -346,7 +314,7 @@ def create_app(engine: Engine) -> Starlette:
             Route("/sessions", list_sessions, methods=["GET"]),
             Route("/sessions/{session_id}", delete_session, methods=["DELETE"]),
             Route("/sessions/{session_id}/interrupt", interrupt, methods=["POST"]),
-            Route("/sessions/{session_id}/messages", history, methods=["GET"]),
+            Route("/sessions/{session_id}/messages", conversation, methods=["GET"]),
             Route("/sessions/{session_id}/attachments/{attachment_id}", download, methods=["GET"]),
             Route("/sessions/{session_id}/attachments/{attachment_id}/preview", preview, methods=["GET"]),
             Route("/sessions/{session_id}/messages", send, methods=["POST"]),
````

Expected: 补丁应用成功。

- [ ] **Step 4: 删掉旧的编码和它的测试**

````powershell
git rm -f src/lgagent/wire.py
git rm -f tests/test_wire.py
````

Expected: 两个文件已删除；`grep -r "wire" src tests` 不再有引用旧模块的 import。

- [ ] **Step 5: 去掉不再使用的 `sse-starlette`**

文件 `pyproject.toml`，把每一处「原文」整段替换成「新文」：

原文：

````toml
    "sse-starlette>=3.0",
````

新文：

````toml

````

Expected: 依赖列表里只剩 `ai-sdk-stream-python==0.4.1`。

- [ ] **Step 6: 同步环境并跑这批测试**

````powershell
uv sync
uv run pytest -q tests/test_server.py tests/test_server_sessions.py tests/test_topic_http.py tests/test_server_attachments.py tests/test_server_ownership.py tests/test_serve.py tests/test_playground_demo.py tests/test_ui_stream.py tests/test_engine.py
````

Expected: 全部通过。

- [ ] **Step 7: 全量后端测试（约 2.5 分钟）**

````powershell
uv run pytest -q
````

Expected: 全部通过（642 passed, 2 skipped）。

## Task 4: 前端核心：类型、转写、transport、api

**Files:**

- Modify: `playground/package.json`、`playground/pnpm-lock.yaml`（`pnpm add` 生成）
- Modify: `playground/src/core/types.ts`、`playground/src/core/api.ts`
- Create: `playground/src/core/transport.ts`
- Modify（整个替换）: `playground/src/core/transcript.ts`
- Delete: `playground/src/core/sse.ts`、`playground/src/core/sse.test.ts`
- Test: `playground/src/core/transcript.test.ts`、`playground/src/core/transport.test.ts`、`playground/src/core/api.test.ts`

**Interfaces:**

- Consumes: 任务 3 的流与历史格式
- Produces: `toTurns(messages: UIMessage[], view: View): Turn[]`，`View = {end?, error?, deltas, needsAuth}`；`errorText(error?: string): string`
- Produces: `chatLink(api: Api)` → `{ transport: DefaultChatTransport<UIMessage>, shouldSend, reopenAnswer }`；`answeredForm(messages)`
- Produces: `Api.currentUser(): string`、`Api.fetch(input, init)`、导出的 `errorText(res)`；`Api.history(id): Promise<History>`（`{messages: UIMessage[], interrupted}`）；`Api.subagentHistory(id, subagentId): Promise<UIMessage[]>`；`Api` 不再有 `send` / `resume` / `reply` / `cancelForm` / `follow`

**Checks:**

- `pnpm vitest run src/core/transcript.test.ts src/core/transport.test.ts src/core/api.test.ts`

- [ ] **Step 1: 装依赖**

在 `playground/` 里执行：

````powershell
pnpm add --save-exact ai@6.0.343 @ai-sdk/react@3.0.346
pnpm add -D jsdom@^31.0.1 @testing-library/react@^16.3.3
````

Expected: `package.json` 里多了这四项，`pnpm-lock.yaml` 更新。

- [ ] **Step 2: 先写测试**

整个替换 `playground/src/core/transcript.test.ts`，内容如下（用 write 工具原样写入）：

````ts
import type { UIMessage } from "ai";
import { describe, expect, it } from "vitest";
import { errorText, toTurns, type AssistantTurn, type View } from "./transcript.ts";

const view: View = { deltas: {}, needsAuth: [] };
const user = (text: string, ...parts: UIMessage["parts"]): UIMessage => ({ id: "u1", role: "user", parts: [{ type: "text", text }, ...parts] });
const reply = (...parts: unknown[]): UIMessage => ({ id: "a-u1", role: "assistant", parts: parts as UIMessage["parts"] });
const tool = (name: string, state: string, extra: Record<string, unknown> = {}) => ({ type: `tool-${name}`, toolCallId: `c-${name}`, state, input: {}, ...extra });
const lastTurn = (messages: UIMessage[], v: View = view) => toTurns(messages, v).at(-1) as AssistantTurn;

describe("toTurns", () => {
  it("turns a user message into its text and its files", () => {
    const file = { type: "file" as const, mediaType: "image/png", filename: "a.png", url: "data:image/png;base64,eA==" };
    const stored = { type: "file" as const, mediaType: "text/plain", filename: "n.txt", url: "/sessions/s1/attachments/x1", providerMetadata: { lgagent: { id: "x1", size: 12 } } };
    expect(toTurns([user("hi", file, stored)], view)).toEqual([
      {
        type: "user",
        text: "hi",
        attachments: [
          { id: "", name: "a.png", mime: "image/png", size: 3, data: "eA==" },
          { id: "x1", name: "n.txt", mime: "text/plain", size: 12 },
        ],
      },
    ]);
  });

  it("takes the name of a tool from its type, which is all a part of a streamed message has", () => {
    const turn = lastTurn([user("go"), reply(tool("add", "output-available", { input: { a: 1 }, output: "3", callProviderMetadata: { lgagent: { kind: "mcp", server: "calc" } } }))]);
    expect(turn.blocks).toEqual([{ type: "tool", call: { id: "c-add", name: "add", args: { a: 1 }, status: "done", result: "3", kind: "mcp", server: "calc" } }]);
  });

  it("shows a call that has no result yet as running, and one that failed with its error", () => {
    const turn = lastTurn([user("go"), reply(tool("a", "input-available"), tool("b", "output-error", { errorText: "boom" }))]);
    expect(turn.blocks.map((b) => b.type === "tool" && [b.call.status, b.call.result])).toEqual([["running", undefined], ["error", "boom"]]);
  });

  it("marks a blocked reply, and only the text that follows the block", () => {
    const turn = lastTurn([user("go"), reply({ type: "data-topic-blocked", data: {} }, { type: "text", text: "no" }, { type: "text", text: "yes" })]);
    expect(turn.blocks).toEqual([{ type: "text", text: "no", blocked: true }, { type: "text", text: "yes" }]);
  });

  it("shows a question as pending, answered or cancelled, filling in what the model left out of its fields", () => {
    const fields = [{ key: "city", type: "string" }];
    const states = [tool("AskForm", "input-available", { input: { fields } }), tool("AskForm", "output-available", { input: { fields }, output: { city: "x" } }), tool("AskForm", "output-error", { input: { fields }, errorText: "" })].map(
      (part) => (lastTurn([user("go"), reply(part)]).blocks[0] as any).call.form,
    );
    expect(states.map((s) => s.state)).toEqual(["pending", "answered", "cancelled"]);
    expect(states[0].fields).toEqual([{ key: "city", type: "string", label: "", options: [], custom: false }]);
  });

  it("takes a Subagent's progress from the last snapshot of it, and its words from the live ones", () => {
    const snap = (status: string, toolCount: number) => ({ type: "data-subagent", id: "c-Task", data: { subtaskId: "c-Task", title: "dig", status, toolCount, lastTool: "grep" } });
    const turn = lastTurn([user("go"), reply(tool("Task", "input-available"), snap("running", 0), snap("completed", 2))], { ...view, deltas: { "c-Task": "found it" } });
    expect((turn.blocks[0] as any).call.task).toEqual({ title: "dig", status: "finished", text: "found it", toolCount: 2, lastTool: "grep" });
  });

  it("says how a Run that was cut short ended, and leaves its running calls stopped", () => {
    const turn = lastTurn([user("go"), reply(tool("slow", "input-available"))], { ...view, end: "interrupted" });
    expect([turn.end, (turn.blocks[0] as any).call.status]).toEqual(["interrupted", "stopped"]);
  });

  it("keeps the end of a Run for the last reply only, and the servers that need authorization", () => {
    const turns = toTurns([user("a"), reply(tool("x", "input-available")), { ...user("b"), id: "u2" }, { ...reply(), id: "a-u2" }], { ...view, end: "error", error: "Boom", needsAuth: ["demo"] });
    expect(turns.map((t) => t.type === "assistant" && [t.end, t.needsAuth])).toEqual([false, [undefined, []], false, ["error", ["demo"]]]);
  });
});

describe("errorText", () => {
  it("says what the user can do about the errors it knows", () => {
    expect([errorText("TopicCheckFailed"), errorText("GraphRecursionError"), errorText("Boom")]).toEqual(["话题检查失败，请重发", "已达到步数上限，点右上角“继续”接着做", "出错：Boom"]);
  });
});
````

新建 `playground/src/core/transport.test.ts`，内容如下（用 write 工具原样写入）：

````ts
import { Chat } from "@ai-sdk/react";
import type { UIMessage } from "ai";
import { describe, expect, it } from "vitest";
import { HttpError, type Api } from "./api.ts";
import { answeredForm, chatLink } from "./transport.ts";

const sse = (...frames: unknown[]) =>
  new Response([...frames, "[DONE]"].map((f) => `data: ${typeof f === "string" ? f : JSON.stringify(f)}

`).join(""), {
    status: 200,
    headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
  });
const done = (id = "a-u1") => sse({ type: "start", messageId: id }, { type: "finish", finishReason: "stop" });

type Seen = { url: string; method: string; user: string | null; body: any };

function engine(respond: (seen: Seen) => Response) {
  const seen: Seen[] = [];
  const api = {
    currentUser: () => "alice",
    fetch: async (input: RequestInfo | URL, init?: RequestInit) => {
      const call = { url: String(input), method: init?.method ?? "GET", user: new Headers(init?.headers).get("x-user-id"), body: init?.body ? JSON.parse(String(init.body)) : undefined };
      seen.push(call);
      return respond(call);
    },
  } as unknown as Api;
  return { seen, api };
}

const asking = (state: "input-available" | "output-available" | "output-error" = "input-available", extra: object = {}): UIMessage[] => [
  { id: "u1", role: "user", parts: [{ type: "text", text: "plan" }] },
  { id: "a-u1", role: "assistant", parts: [{ type: "tool-AskForm", toolCallId: "f1", state, input: { fields: [] }, ...extra } as any] },
];

function chatOf(api: Api, messages: UIMessage[] = []) {
  const link = chatLink(api);
  return Object.assign(new Chat<UIMessage>({ id: "s1", messages, transport: link.transport, sendAutomaticallyWhen: link.shouldSend }), { link });
}

describe("transport", () => {
  it("posts only the last message, as the user, to the Session", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, [{ id: "u0", role: "user", parts: [{ type: "text", text: "old" }] }]).sendMessage({ text: "hi" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ url: "/sessions/s1/messages", method: "POST", user: "alice" });
    expect(seen[0].body.messages).toHaveLength(1);
    expect(seen[0].body.messages[0]).toMatchObject({ role: "user", parts: [{ type: "text", text: "hi" }] });
  });

  it("sends an answer to the question to the form endpoint, by itself, and goes on in the same reply", async () => {
    const { api, seen } = engine(() => sse({ type: "start", messageId: "a-u1" }, { type: "tool-output-available", toolCallId: "f1", output: "{}" }, { type: "text-start", id: "t" }, { type: "text-delta", id: "t", delta: "ok" }, { type: "text-end", id: "t" }, { type: "finish", finishReason: "stop" }));
    const chat = chatOf(api, asking());
    await chat.addToolOutput({ tool: "AskForm", toolCallId: "f1", output: { city: "Paris" } });
    await new Promise((r) => setTimeout(r, 20));
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/form/reply", { answer: { city: "Paris" } }]]);
    expect(chat.messages.map((m) => m.id)).toEqual(["u1", "a-u1"]);
    expect(chat.messages[1].parts.map((p) => p.type)).toEqual(["tool-AskForm", "text"]);
  });

  it("sends the cancelling of a question to its own endpoint, with the words if there are any", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, asking()).addToolOutput({ tool: "AskForm", toolCallId: "f1", state: "output-error", errorText: "not now" });
    await new Promise((r) => setTimeout(r, 20));
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/form/cancel", { message: "not now" }]]);
  });

  it("asks to resume a Run that was cut off, with nothing to send", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, [{ id: "u1", role: "user", parts: [{ type: "text", text: "go" }] }]).sendMessage(undefined, { body: { action: "resume" } });
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/resume", {}]]);
  });

  it("follows the Run of a Session from its start", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api).resumeStream();
    expect(seen.map((s) => [s.method, s.url, s.user])).toEqual([["GET", "/sessions/s1/events", "alice"]]);
  });

  it("raises a refusal as an HttpError with the engine's words", async () => {
    const { api } = engine(() => new Response(JSON.stringify({ error: "the session is busy" }), { status: 409, headers: { "content-type": "application/json" } }));
    const chat = chatOf(api);
    await chat.sendMessage({ text: "hi" });
    expect(chat.status).toBe("error");
    expect(chat.error).toBeInstanceOf(HttpError);
    expect(chat.error).toMatchObject({ status: 409, message: "the session is busy" });
  });
});

describe("answers", () => {
  const link = chatLink({} as Api);

  it("finds an answer only when it is the last thing in the reply", () => {
    expect(answeredForm(asking())).toBeUndefined();
    expect(answeredForm(asking("output-available", { output: { a: 1 } }))?.toolCallId).toBe("f1");
    const after = asking("output-available", { output: {} });
    after[1].parts.push({ type: "text", text: "ok" });
    expect([answeredForm(after), link.shouldSend({ messages: after })]).toEqual([undefined, false]);
  });

  it("does not send after a Run that merely ended on a tool result", () => {
    const messages: UIMessage[] = [{ id: "a", role: "assistant", parts: [{ type: "tool-add", toolCallId: "c", state: "output-available", input: {}, output: "3" } as any] }];
    expect(link.shouldSend({ messages })).toBe(false);
  });

  it("sends an answer once, even when the Run that took it ends with nothing after it", async () => {
    const { api, seen } = engine(() => done());
    const chat = chatOf(api, asking());
    await chat.addToolOutput({ tool: "AskForm", toolCallId: "f1", output: { city: "Paris" } });
    await new Promise((r) => setTimeout(r, 50));
    expect(seen).toHaveLength(1);
  });

  it("opens the question again when its answer was refused, and lets it be answered again", () => {
    const answered = asking("output-available", { output: { a: 1 } });
    expect(link.shouldSend({ messages: answered })).toBe(true);
    const reopened = link.reopenAnswer(answered);
    expect(reopened[1].parts.at(-1)).toMatchObject({ state: "input-available", toolCallId: "f1" });
    expect("output" in reopened[1].parts.at(-1)!).toBe(false);
    const open = asking();
    expect(link.reopenAnswer(open)).toBe(open);
  });
});
````

修改 `playground/src/core/api.test.ts`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-05.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-05.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/playground/src/core/api.test.ts b/playground/src/core/api.test.ts
index 5e96cf4..de9c75a 100644
--- a/playground/src/core/api.test.ts
+++ b/playground/src/core/api.test.ts
@@ -1,6 +1,5 @@
 import { describe, expect, it } from "vitest";
 import { Api, HttpError } from "./api.ts";
-import type { WireEvent } from "./types.ts";
 
 type Call = { url: string; method: string; headers: Record<string, string>; body?: string };
 
@@ -16,23 +15,6 @@ function fakeFetch(respond: (call: Call) => Response) {
 
 const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
 
-function sse(chunks: string[], status = 200) {
-  const encoder = new TextEncoder();
-  const body = new ReadableStream<Uint8Array>({
-    start(controller) {
-      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
-      controller.close();
-    },
-  });
-  return new Response(body, { status, headers: { "content-type": "text/event-stream" } });
-}
-
-async function drain(stream: AsyncIterable<WireEvent>) {
-  const out: WireEvent[] = [];
-  for await (const event of stream) out.push(event);
-  return out;
-}
-
 describe("Api", () => {
   it("sends the user on every request and reads JSON", async () => {
     const { api, calls } = fakeFetch(() => json({ session_id: "s1" }, 201));
@@ -75,59 +57,28 @@ describe("Api", () => {
     await expect(api.history("s1")).rejects.toMatchObject({ status: 502, message: "502 Bad Gateway" });
   });
 
-  it("posts a message with its files and streams the events", async () => {
-    const { api, calls } = fakeFetch(() => sse(['data: {"type":"text.delta","data":{"text":"hi"}}\r\n\r\n', 'data: {"type":"run.done","data":{}}\r\n\r\n']));
-    const events = await drain(api.send("s1", "hello", [{ name: "a.txt", data: "eA==" }]));
-    expect(events.map((e) => e.type)).toEqual(["text.delta", "run.done"]);
-    expect(calls[0]).toMatchObject({ url: "/sessions/s1/messages", method: "POST" });
-    expect(JSON.parse(calls[0].body!)).toEqual({ text: "hello", attachments: [{ name: "a.txt", data: "eA==" }] });
-  });
-
-  it("raises the refusal of a stream when it is read, before any event", async () => {
-    const { api } = fakeFetch(() => json({ error: "a form is waiting for an answer" }, 409));
-    await expect(drain(api.send("s1", "again", []))).rejects.toMatchObject({ status: 409 });
-  });
-
-  it("reads a stream whose frames and multi-byte characters are split across chunks", async () => {
-    const frame = 'data: {"type":"text.delta","data":{"text":"你好"}}\r\n\r\n';
-    const bytes = new TextEncoder().encode(frame);
-    const cut = new TextEncoder().encode(frame.slice(0, frame.indexOf("你"))).length + 1; // one byte into the first character
-    const body = new ReadableStream<Uint8Array>({
-      start(controller) {
-        controller.enqueue(bytes.slice(0, cut));
-        controller.enqueue(bytes.slice(cut));
-        controller.close();
-      },
-    });
-    expect(new TextDecoder().decode(bytes.slice(0, cut))).toContain("\ufffd"); // the cut really is inside a character
-    const { api } = fakeFetch(() => new Response(body, { status: 200 }));
-    expect(await drain(api.resume("s1"))).toEqual([{ type: "text.delta", data: { text: "你好" } }]);
-  });
-
-  it("answers, cancels and interrupts", async () => {
-    const { api, calls } = fakeFetch((call) => (call.url.endsWith("interrupt") ? new Response(null, { status: 204 }) : sse([])));
-    await drain(api.reply("s1", { city: "Paris" }));
-    await drain(api.cancelForm("s1", "no thanks"));
+  it("interrupts and deletes a session", async () => {
+    const { api, calls } = fakeFetch(() => new Response(null, { status: 204 }));
     await api.interrupt("s1");
+    await api.deleteSession("s1");
     expect(calls.map((c) => [c.method, c.url])).toEqual([
-      ["POST", "/sessions/s1/form/reply"],
-      ["POST", "/sessions/s1/form/cancel"],
       ["POST", "/sessions/s1/interrupt"],
+      ["DELETE", "/sessions/s1"],
     ]);
-    expect(JSON.parse(calls[0].body!)).toEqual({ answer: { city: "Paris" } });
-    expect(JSON.parse(calls[1].body!)).toEqual({ message: "no thanks" });
   });
 
-  it("deletes a session and follows a run", async () => {
-    const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : sse([])));
-    await api.deleteSession("s1");
-    await drain(api.follow("s1"));
-    expect(calls.map((c) => [c.method, c.url])).toEqual([
-      ["DELETE", "/sessions/s1"],
-      ["GET", "/sessions/s1/events"],
-    ]);
+  it("reads a stored conversation as messages", async () => {
+    const { api, calls } = fakeFetch(() => json({ messages: [{ id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] }], interrupted: true }));
+    expect(await api.history("s1")).toMatchObject({ messages: [{ id: "u1" }], interrupted: true });
+    expect(await api.subagentHistory("s1", "call 1")).toHaveLength(1);
+    expect(calls.map((c) => c.url)).toEqual(["/sessions/s1/messages", "/sessions/s1/subagents/call%201/messages"]);
   });
 
+  it("lends the chat its fetch and its user, so the chat's requests are the page's own", async () => {
+    const { api, calls } = fakeFetch(() => json({}));
+    await api.fetch("/sessions/s1/events", { method: "GET" });
+    expect([api.currentUser(), calls[0].url]).toEqual(["alice", "/sessions/s1/events"]);
+  });
   it("drives MCP authorization", async () => {
     const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : call.url.endsWith("complete") ? new Response(null, { status: 204 }) : json({ url: "https://auth.example/x" })));
     expect(await api.mcpAuthorize("my web")).toBe("https://auth.example/x");
````

Expected: 三个测试文件就位：转写（9 个）、transport（10 个，含“答案只发一次”）、api（11 个）。

- [ ] **Step 3: 跑测试，确认红**

在 `playground/` 里执行：

````powershell
pnpm vitest run src/core/transcript.test.ts src/core/transport.test.ts src/core/api.test.ts
````

Expected: `transcript.test.ts` 因为 `toTurns` 不存在而失败，`transport.test.ts` 因为找不到 `./transport.ts` 而失败，`api.test.ts` 的 `interrupt`、`history`、`fetch` 用例失败。

- [ ] **Step 4: 写实现**

整个替换 `playground/src/core/transcript.ts`，内容如下（用 write 工具原样写入）：

````ts
import type { FileUIPart, UIMessage } from "ai";
import type { AttachmentRef, FormField, KindInfo, SubagentSnapshot } from "./types.ts";

export type CallStatus = "running" | "done" | "error" | "stopped";

/** A Subagent's progress: the snapshot in its message, and the words that came live, which no message holds. */
export type Task = { title: string; status: "running" | "finished" | "failed" | "stopped"; text: string; toolCount: number; lastTool?: string };
export type FormState = { fields: FormField[]; state: "pending" | "answered" | "cancelled" };

export type ToolCall = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: CallStatus;
  result?: string;
  /** The Subagent's work, when this call is a `Task` whose progress was seen live. */
  task?: Task;
  /** The question, when this call is an `AskForm`. */
  form?: FormState;
} & KindInfo;

export type Block = { type: "text"; text: string; blocked?: true } | { type: "tool"; call: ToolCall };
export type UserTurn = { type: "user"; text: string; attachments: AttachmentRef[] };
export type AssistantTurn = {
  type: "assistant";
  blocks: Block[];
  end?: "interrupted" | "error";
  error?: string;
  /** MCP servers the user has to authorize before a Run can use them. */
  needsAuth: string[];
};
export type Turn = UserTurn | AssistantTurn;

/** What the page knows about the last Run that its messages do not say. */
export type View = {
  /** How the Run ended, when it did not simply end. */
  end?: "interrupted" | "error";
  error?: string;
  /** What Subagents said while the Run was going, by Subagent id. */
  deltas: Record<string, string>;
  needsAuth: string[];
};

const TASK_STATUS = { running: "running", completed: "finished", failed: "failed", stopped: "stopped" } as const;
const UNKNOWN: KindInfo = { kind: "unknown" };

type ToolPart = { type: string; toolCallId: string; state: string; input?: unknown; output?: unknown; errorText?: string; callProviderMetadata?: Record<string, any> };
const isTool = (part: { type: string }): part is ToolPart => part.type.startsWith("tool-");

function callOf(part: ToolPart, tasks: Map<string, SubagentSnapshot>, deltas: View["deltas"]): ToolCall {
  const name = part.type.slice("tool-".length);
  const args = (part.input ?? {}) as Record<string, unknown>;
  const failed = part.state === "output-error";
  const done = part.state === "output-available";
  const call: ToolCall = {
    id: part.toolCallId,
    name,
    args,
    status: failed ? "error" : done ? "done" : "running",
    ...((part.callProviderMetadata?.lgagent as KindInfo | undefined) ?? UNKNOWN),
  };
  if (done) call.result = typeof part.output === "string" ? part.output : JSON.stringify(part.output);
  if (failed) call.result = part.errorText;
  if (name === "AskForm") {
    const fields = ((args.fields as Partial<FormField>[] | undefined) ?? []).map((f) => ({ key: "", type: "string" as const, label: "", options: [], custom: false, ...f }));
    call.form = { fields, state: done ? "answered" : failed ? "cancelled" : "pending" };
  }
  const task = tasks.get(part.toolCallId);
  if (task) call.task = { title: task.title, status: TASK_STATUS[task.status], text: deltas[part.toolCallId] ?? "", toolCount: task.toolCount, lastTool: task.lastTool };
  return call;
}

function fileRef(part: FileUIPart): AttachmentRef {
  const name = part.filename ?? "file";
  if (part.url.startsWith("data:")) {
    const data = part.url.slice(part.url.indexOf(",") + 1);
    return { id: "", name, mime: part.mediaType, size: Math.floor((data.length * 3) / 4), data };
  }
  const meta = (part.providerMetadata?.lgagent ?? {}) as { id?: string; size?: number };
  return { id: meta.id ?? "", name, mime: part.mediaType, size: meta.size ?? 0 };
}

function assistantTurn(message: UIMessage, view: View): AssistantTurn {
  // A Subagent's snapshot is a part of its own: the last one of an id is where it stands.
  const tasks = new Map<string, SubagentSnapshot>();
  for (const part of message.parts) if (part.type === "data-subagent") tasks.set((part as { id?: string }).id ?? "", (part as { data: SubagentSnapshot }).data);
  const blocks: Block[] = [];
  let blocked = false;
  for (const part of message.parts) {
    if (part.type === "data-topic-blocked") blocked = true;
    else if (part.type === "text") {
      if (part.text) blocks.push({ type: "text", text: part.text, ...(blocked ? { blocked: true as const } : {}) });
      blocked = false;
    } else if (isTool(part)) blocks.push({ type: "tool", call: callOf(part, tasks, view.deltas) });
  }
  return { type: "assistant", blocks, needsAuth: [] };
}

/** A conversation as the page shows it. What `view` says belongs to the last Run: a Run that was cut short leaves its running calls stopped. */
export function toTurns(messages: UIMessage[], view: View): Turn[] {
  const turns = messages.map((message): Turn => {
    if (message.role !== "user") return assistantTurn(message, view);
    const text = message.parts.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("");
    return { type: "user", text, attachments: message.parts.flatMap((p) => (p.type === "file" ? [fileRef(p)] : [])) };
  });
  const last = turns.at(-1);
  if (last?.type === "assistant") {
    last.needsAuth = view.needsAuth;
    if (view.end) {
      last.end = view.end;
      last.error = view.error;
      for (const block of last.blocks) if (block.type === "tool" && block.call.status === "running") block.call.status = "stopped";
    }
  }
  return turns;
}

/** What to tell the user about a Run that ended in an error. */
export const errorText = (error?: string): string => {
  if (error === "TopicCheckFailed") return "话题检查失败，请重发";
  if (error === "GraphRecursionError") return "已达到步数上限，点右上角“继续”接着做";
  return `出错：${error}`;
};
````

新建 `playground/src/core/transport.ts`，内容如下（用 write 工具原样写入）：

````ts
import { DefaultChatTransport, type UIMessage } from "ai";
import { HttpError, errorText, type Api } from "./api.ts";

type Answered = { toolCallId: string; state: "output-available" | "output-error"; output?: unknown; errorText?: string };

const answered = (part: any): part is Answered => part.type === "tool-AskForm" && (part.state === "output-available" || part.state === "output-error");

/** The answer the user has just given to a question, or the cancelling of it: it is the last thing in the reply, with nothing after it yet. */
export function answeredForm(messages: UIMessage[]): Answered | undefined {
  const last = messages.at(-1);
  const part = last?.role === "assistant" ? last.parts.at(-1) : undefined;
  return part && answered(part) ? part : undefined;
}

/**
 * The chat's way to the engine. `transport` sends each request to the endpoint that suits what the last message says: a question answered, a Run to resume, or a message.
 * An answer is sent once: a Run that ends with nothing after it leaves the answer last in the reply, and sending again for that would never end.
 */
export function chatLink(api: Api) {
  const sent = new Set<string>();
  const headers = () => ({ "X-User-Id": api.currentUser() });

  const transport = new DefaultChatTransport<UIMessage>({
    api: "/sessions",
    headers,
    fetch: (async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = await api.fetch(input, init);
      if (!response.ok) throw new HttpError(response.status, await errorText(response));
      return response;
    }) as typeof fetch,
    prepareSendMessagesRequest: ({ id, messages, body }) => {
      const session = `/sessions/${encodeURIComponent(id)}`;
      const answer = answeredForm(messages);
      if (body?.action === "resume") return { api: `${session}/resume`, body: {} };
      if (answer) sent.add(answer.toolCallId);
      if (answer?.state === "output-error") return { api: `${session}/form/cancel`, body: { message: answer.errorText || undefined } };
      if (answer) return { api: `${session}/form/reply`, body: { answer: answer.output } };
      return { api: `${session}/messages`, body: { messages: messages.slice(-1) } };
    },
    prepareReconnectToStreamRequest: ({ id }) => ({ api: `/sessions/${encodeURIComponent(id)}/events` }),
  });

  /** When the chat sends by itself. The built-in `lastAssistantMessageIsCompleteWithToolCalls` would also send after a Run that merely ended on a tool result. */
  const shouldSend = ({ messages }: { messages: UIMessage[] }): boolean => {
    const answer = answeredForm(messages);
    return answer !== undefined && !sent.has(answer.toolCallId);
  };

  /** The question as it was before the answer, for an answer the engine refused. The same list when there is no answer to take back. */
  const reopenAnswer = (messages: UIMessage[]): UIMessage[] => {
    const last = messages.at(-1);
    const answer = answeredForm(messages);
    if (!answer || !last) return messages;
    sent.delete(answer.toolCallId);
    const { output: _output, errorText: _error, ...asked } = last.parts.at(-1) as any;
    return [...messages.slice(0, -1), { ...last, parts: [...last.parts.slice(0, -1), { ...asked, state: "input-available" }] }];
  };

  return { transport, shouldSend, reopenAnswer };
}
````

修改 `playground/src/core/types.ts`、`playground/src/core/api.ts`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-06.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-06.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/playground/src/core/api.ts b/playground/src/core/api.ts
index b52790a..abb9bc7 100644
--- a/playground/src/core/api.ts
+++ b/playground/src/core/api.ts
@@ -1,5 +1,4 @@
-import { parseSse } from "./sse.ts";
-import type { History, McpServer, NewMcpServer, OutgoingAttachment, SessionPage, WireEvent } from "./types.ts";
+import type { History, McpServer, NewMcpServer, SessionPage } from "./types.ts";
 
 export class HttpError extends Error {
   constructor(
@@ -12,7 +11,7 @@ export class HttpError extends Error {
 
 type Init = { method?: string; body?: unknown; signal?: AbortSignal };
 
-async function errorText(res: Response): Promise<string> {
+export async function errorText(res: Response): Promise<string> {
   try {
     const body = await res.json();
     if (typeof body?.error === "string") return body.error;
@@ -37,24 +36,16 @@ export class Api {
     return res;
   }
 
+  /** Who the next request will say it is. */
+  currentUser = (): string => this.user();
+
+  /** The fetch every request goes through, for what streams its own responses (the chat). */
+  fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => this.fetcher(input, init);
+
   private async json<T>(path: string, init?: Init): Promise<T> {
     return (await this.request(path, init)).json() as Promise<T>;
   }
 
-  private async *stream(path: string, init: Init): AsyncGenerator<WireEvent> {
-    const res = await this.request(path, init);
-    const reader = res.body!.getReader();
-    const decoder = new TextDecoder();
-    let rest = "";
-    for (;;) {
-      const { done, value } = await reader.read();
-      if (done) break;
-      const parsed = parseSse(rest + decoder.decode(value, { stream: true }));
-      rest = parsed.rest;
-      yield* parsed.events;
-    }
-  }
-
   async createSession(): Promise<string> {
     return (await this.json<{ session_id: string }>("/sessions", { method: "POST" })).session_id;
   }
@@ -76,26 +67,6 @@ export class Api {
     return (await this.json<{ messages: History["messages"] }>(`/sessions/${id}/subagents/${encodeURIComponent(subagentId)}/messages`)).messages;
   }
 
-  send(id: string, text: string, attachments: OutgoingAttachment[], signal?: AbortSignal) {
-    return this.stream(`/sessions/${id}/messages`, { method: "POST", body: { text, attachments }, signal });
-  }
-
-  resume(id: string, signal?: AbortSignal) {
-    return this.stream(`/sessions/${id}/resume`, { method: "POST", signal });
-  }
-
-  reply(id: string, answer: Record<string, unknown>, signal?: AbortSignal) {
-    return this.stream(`/sessions/${id}/form/reply`, { method: "POST", body: { answer }, signal });
-  }
-
-  cancelForm(id: string, message?: string, signal?: AbortSignal) {
-    return this.stream(`/sessions/${id}/form/cancel`, { method: "POST", body: { message }, signal });
-  }
-
-  follow(id: string, signal?: AbortSignal) {
-    return this.stream(`/sessions/${id}/events`, { signal });
-  }
-
   async interrupt(id: string): Promise<void> {
     await this.request(`/sessions/${id}/interrupt`, { method: "POST" });
   }
diff --git a/playground/src/core/types.ts b/playground/src/core/types.ts
index 5d79b43..11a2b36 100644
--- a/playground/src/core/types.ts
+++ b/playground/src/core/types.ts
@@ -1,9 +1,11 @@
+import type { UIMessage } from "ai";
+
 // The shapes `lgagent serve` sends; see the HTTP section of the README.
 
 export type ToolKindName = "builtin" | "skill" | "mcp" | "subagent" | "form" | "unknown";
 export type KindInfo = { kind: ToolKindName; server?: string };
 
-/** `data` (base64) is only on a file sent from this page, which the engine has not yet given an id: its own bytes stand in for it. */
+/** `data` (base64) is only on a file sent from this page, which the engine has yet to give an id: its own bytes stand in for it. */
 export type AttachmentRef = { id: string; name: string; mime: string; size: number; data?: string };
 
 export type FormOption = { value: string };
@@ -14,14 +16,18 @@ export type FormField = {
   options: FormOption[];
   custom: boolean;
 };
-export type FormSpec = { form_id: string; fields: FormField[] };
 
-export type HistoryCall = { id: string; name: string; args: Record<string, unknown> } & KindInfo;
-export type HistoryMessage =
-  | { role: "user"; text: string; attachments?: AttachmentRef[] }
-  | { role: "assistant"; text: string; tool_calls: HistoryCall[]; blocked?: boolean }
-  | ({ role: "tool"; id: string; name: string; content: string; status: "success" | "error" } & KindInfo);
-export type History = { messages: HistoryMessage[]; form: FormSpec | null; interrupted: boolean };
+/** The stored conversation: the user's messages, each with the one message its Run made; `interrupted` says a Run left calls without a result. */
+export type History = { messages: UIMessage[]; interrupted: boolean };
+
+/** One `data-subagent` part: a Subagent's progress, small enough to be sent again on every change. */
+export type SubagentSnapshot = {
+  subtaskId: string;
+  title: string;
+  status: "running" | "completed" | "failed" | "stopped";
+  toolCount: number;
+  lastTool?: string;
+};
 
 export type SessionInfo = { id: string; title: string; created_at: string; updated_at: string; running: boolean };
 export type SessionPage = { sessions: SessionInfo[]; next_cursor: string | null };
@@ -38,6 +44,3 @@ export type NewMcpServer = {
 };
 
 export type OutgoingAttachment = { name: string; data: string };
-
-/** One frame of an SSE stream: `{"type": ..., "data": {...}}`. */
-export type WireEvent = { type: string; data: Record<string, any> };
````

Expected: 文件就位。

- [ ] **Step 5: 删掉旧的 SSE 解析**

````powershell
git rm -f playground/src/core/sse.ts
git rm -f playground/src/core/sse.test.ts
````

Expected: 两个文件已删除。

- [ ] **Step 6: 再跑测试**

在 `playground/` 里执行：

````powershell
pnpm vitest run src/core/transcript.test.ts src/core/transport.test.ts src/core/api.test.ts
````

Expected: 三个文件共 30 个用例全部通过。（`pnpm typecheck` 此时仍会因 `chat.ts` 和组件还在用旧类型而报错，任务 5 解决。）

## Task 5: 会话 store 与 `Conversation` 组件，页面接上 `useChat`

**Files:**

- Modify（整个替换）: `playground/src/core/chat.ts`
- Create: `playground/src/components/Conversation.tsx`
- Modify: `playground/src/components/Transcript.tsx`、`playground/src/useChat.ts`、`playground/src/App.tsx`、`playground/vite.config.ts`
- Test: `playground/src/core/chat.test.ts`（整个替换）、`playground/src/components/Conversation.test.tsx`（新）

**Interfaces:**

- Consumes: 任务 4 的 `chatLink`、`toTurns`、`Api`
- Produces: `Chat`（store）：`start()`、`open(id)`、`draft()`、`newSession()`、`remove(id)`、`runEnded()`、`setUser`、MCP 与授权方法；`ChatState.opened: Opened | null`，`Opened = {id, key, history, running}`
- Produces: `<Conversation session title link onStop onRunning onRunEnded loadInterrupted onAuthorize />`：里面用 `useChat({id, messages, transport, resume: session.running, sendAutomaticallyWhen: link.shouldSend, …})`
- Produces: `useChat.ts` 导出 `api`、`chat`、`link`、`USER_ID`、`useChatState`

**Checks:**

- `pnpm typecheck`
- `pnpm test`
- `pnpm build`

- [ ] **Step 1: 先写测试，并让 vitest 收 `.tsx`**

整个替换 `playground/src/core/chat.test.ts`，内容如下（用 write 工具原样写入）：

````ts
import type { UIMessage } from "ai";
import { describe, expect, it, vi } from "vitest";
import { HttpError } from "./api.ts";
import { Chat, type ApiLike } from "./chat.ts";
import type { History, McpServer, NewMcpServer, SessionInfo } from "./types.ts";

const session = (id: string, over: Partial<SessionInfo> = {}): SessionInfo => ({ id, title: id, created_at: "2026-01-01T00:00:00+00:00", updated_at: "2026-01-01T00:00:00+00:00", running: false, ...over });
const said = (id: string, role: "user" | "assistant", text: string): UIMessage => ({ id, role, parts: [{ type: "text", text }] });
const empty: History = { messages: [], interrupted: false };

/** An engine that answers from tables, so a test only says what differs. */
function fakeApi(over: Partial<Record<keyof ApiLike, unknown>> = {}) {
  const base = {
    listSessions: vi.fn(async () => ({ sessions: [] as SessionInfo[], next_cursor: null as string | null })),
    createSession: vi.fn(async () => "new1"),
    deleteSession: vi.fn(async (_id: string) => {}),
    history: vi.fn(async (_id: string): Promise<History> => empty),
    mcpList: vi.fn(async (): Promise<McpServer[]> => []),
    mcpAuthorize: vi.fn(async (): Promise<string | null> => "https://auth.example/x"),
    mcpComplete: vi.fn(async () => {}),
    mcpCancel: vi.fn(async () => {}),
    mcpAdd: vi.fn(async (_server: NewMcpServer) => {}),
    mcpRemove: vi.fn(async (_name: string) => {}),
  };
  return { ...base, ...over } as typeof base;
}

const sleep = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
const chatOf = (api: ApiLike, over = {}) => new Chat(api, { user: "alice", sleep, ...over });

describe("Chat sessions", () => {
  it("loads the sessions and the MCP servers, and opens the most recent session with its conversation", async () => {
    const stored: History = { messages: [said("u1", "user", "old question"), said("a-u1", "assistant", "old answer")], interrupted: true };
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("s2"), session("s1")], next_cursor: "more" })),
      history: vi.fn(async () => stored),
      mcpList: vi.fn(async () => [{ name: "demo", personal: false, oauth: true, status: "needs_auth" as const }]),
    });
    const chat = chatOf(api);
    await chat.start();
    const state = chat.getState();
    expect([state.opened?.id, state.nextCursor, state.sessions.map((s) => s.id)]).toEqual(["s2", "more", ["s2", "s1"]]);
    expect(api.history).toHaveBeenCalledWith("s2");
    expect(state.opened).toMatchObject({ history: stored, running: false });
    expect(state.mcp[0].name).toBe("demo");
  });

  it("opens an empty draft, made under an id of its own, when the user has no session", async () => {
    const chat = chatOf(fakeApi());
    await chat.start();
    const opened = chat.getState().opened!;
    expect(opened.id).toMatch(/^[0-9a-f]{32}$/);
    expect([opened.history, opened.running]).toEqual([empty, false]);
  });

  it("tells the user when the engine cannot be reached", async () => {
    const chat = chatOf(fakeApi({ listSessions: vi.fn(async () => { throw new HttpError(502, "502 Bad Gateway"); }) }));
    await chat.start();
    expect(chat.getState().error).toBe("502 Bad Gateway");
  });

  it("creates a session and opens it", async () => {
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session("new1")], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.newSession();
    expect([chat.getState().opened?.id, chat.getState().sessions.map((s) => s.id)]).toEqual(["new1", ["new1"]]);
  });

  it("opens another session and gives it a key of its own, even when it is the one that is open", async () => {
    const api = fakeApi({ history: vi.fn(async (id: string) => ({ messages: [said("u1", "user", `in ${id}`)], interrupted: false })) });
    const chat = chatOf(api);
    await chat.open("s9");
    const first = chat.getState().opened!;
    await chat.open("s9");
    expect([first.id, first.history.messages[0].parts[0]]).toEqual(["s9", { type: "text", text: "in s9" }]);
    expect(chat.getState().opened!.key).not.toBe(first.key);
  });

  it("reads the list again before deciding that a session has no Run going, so coming back to a running one follows it", async () => {
    let running = false;
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session("a", { running })], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.start();
    expect(chat.getState().opened?.running).toBe(false);
    running = true; // a Run began while the page looked elsewhere; the list it holds does not know
    await chat.open("a");
    expect(chat.getState().opened?.running).toBe(true);
  });

  it("drops the answer of a session it was told to leave while that was loading", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const api = fakeApi({
      history: vi.fn(async (id: string) => {
        if (id === "a") await gate;
        return { messages: [said("u1", "user", `in ${id}`)], interrupted: false };
      }),
    });
    const chat = chatOf(api);
    const opening = chat.open("a");
    await sleep();
    await chat.open("b");
    release();
    await opening;
    expect(chat.getState().opened?.id).toBe("b");
  });

  it("pages the list with the cursor", async () => {
    const listSessions = vi.fn(async (_limit?: number, cursor?: string) => (cursor ? { sessions: [session("s3")], next_cursor: null } : { sessions: [session("s1")], next_cursor: "c1" }));
    const chat = chatOf(fakeApi({ listSessions }));
    await chat.refreshSessions();
    await chat.moreSessions();
    expect([chat.getState().sessions.map((s) => s.id), chat.getState().nextCursor]).toEqual([["s1", "s3"], null]);
    expect(listSessions).toHaveBeenLastCalledWith(expect.any(Number), "c1");
  });

  it("deletes a session and opens the next one, or a draft", async () => {
    let live = [session("s1"), session("s2")];
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: live, next_cursor: null })),
      deleteSession: vi.fn(async (id: string) => void (live = live.filter((s) => s.id !== id))),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(chat.getState().opened?.id).toBe("s1");
    await chat.remove("s1");
    expect([api.deleteSession.mock.calls[0][0], chat.getState().opened?.id]).toEqual(["s1", "s2"]);
    await chat.remove("s2");
    expect(chat.getState().opened?.id).toMatch(/^[0-9a-f]{32}$/);
  });

  it("reloads everything for another user", async () => {
    let user = "alice";
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session(`of-${user}`)], next_cursor: null })) });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    await chat.start();
    await chat.setUser("bob");
    expect([chat.getState().user, chat.getState().opened?.id]).toEqual(["bob", "of-bob"]);
  });

  it("reads the sessions and the servers again after a Run", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    await chat.runEnded();
    expect([api.listSessions.mock.calls.length, api.mcpList.mock.calls.length]).toEqual([1, 1]);
  });

  it("does not put the previous user's sessions and servers into the next user's view", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let user = "alice";
    const api = fakeApi({
      listSessions: vi.fn(async () => {
        const who = user;
        if (who === "alice") await gate;
        return { sessions: [session(`of-${who}`)], next_cursor: null };
      }),
      mcpList: vi.fn(async () => [{ name: `mcp-of-${user}`, personal: false, oauth: false, status: "connected" as const }]),
    });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    const starting = chat.start();
    await sleep();
    await chat.setUser("bob");
    release();
    await starting;
    const state = chat.getState();
    expect([state.opened?.id, state.sessions.map((s) => s.id), state.mcp.map((m) => m.name)]).toEqual(["of-bob", ["of-bob"], ["mcp-of-bob"]]);
  });

  it("does not show the previous user's MCP servers when their answer comes late", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let user = "alice";
    const api = fakeApi({
      mcpList: vi.fn(async () => {
        const who = user;
        if (who === "alice") await gate;
        return [{ name: `mcp-of-${who}`, personal: false, oauth: false, status: "connected" as const }];
      }),
    });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    const starting = chat.start();
    await sleep();
    await chat.setUser("bob");
    release();
    await starting;
    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["mcp-of-bob"]);
  });
});
describe("Chat MCP authorization", () => {
  const status = (s: McpServer["status"]): McpServer[] => [{ name: "demo", personal: false, oauth: true, status: s }];

  it("opens the authorization page and waits until the server is connected", async () => {
    const lists = [status("needs_auth"), status("needs_auth"), status("connected")];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? status("connected")) });
    const open = vi.fn();
    const chat = chatOf(api);
    await chat.refreshMcp();
    await chat.authorize("demo", open);
    expect(open).toHaveBeenCalledWith("https://auth.example/x");
    expect(chat.getState().mcp[0].status).toBe("connected");
    expect(chat.getState().authorizing).toEqual([]);
  });

  it("only looks again when the server was authorized already", async () => {
    const api = fakeApi({ mcpAuthorize: vi.fn(async () => null), mcpList: vi.fn(async () => status("connected")) });
    const open = vi.fn();
    await chatOf(api).authorize("demo", open);
    expect(open).not.toHaveBeenCalled();
  });

  it("gives up waiting after a while, and lets the user paste the address instead", async () => {
    const api = fakeApi({ mcpList: vi.fn(async () => status("needs_auth")) });
    const chat = chatOf(api, { authWaitMs: 5, pollMs: 1, sleep: () => new Promise<void>((r) => setTimeout(r, 2)) });
    await chat.authorize("demo", vi.fn());
    expect(chat.getState().mcp[0].status).toBe("needs_auth");
    expect(chat.getState().authorizing).toEqual([]);
    await chat.completeAuth("demo", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
    expect(api.mcpComplete).toHaveBeenCalledWith("demo", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
  });

  it("waits once for a server clicked twice, and stops waiting when the attempt is cancelled", async () => {
    const api = fakeApi({ mcpList: vi.fn(async () => status("needs_auth")) });
    const open = vi.fn();
    const chat = chatOf(api, { authWaitMs: 60_000, pollMs: 1 });
    const waiting = chat.authorize("demo", open);
    await chat.authorize("demo", open);
    await sleep();
    expect([open.mock.calls.length, api.mcpAuthorize.mock.calls.length, chat.getState().authorizing]).toEqual([1, 1, ["demo"]]);
    await chat.cancelAuth("demo");
    await waiting; // would take a minute if cancelling did not end the wait
    expect(chat.getState().authorizing).toEqual([]);
  });

  it("reports a refusal and lets the attempt be cancelled", async () => {
    const api = fakeApi({ mcpAuthorize: vi.fn(async () => { throw new HttpError(404, "no such OAuth server"); }) });
    const chat = chatOf(api);
    await chat.authorize("nope", vi.fn());
    expect(chat.getState().error).toBe("no such OAuth server");
    await chat.cancelAuth("demo");
    expect(api.mcpCancel).toHaveBeenCalledWith("demo");
  });
});

describe("Chat MCP management", () => {
  const web = { name: "web", url: "https://example.com/mcp" };

  it("adds a server and shows the new list", async () => {
    const lists: McpServer[][] = [[], [{ name: "web", personal: true, oauth: false, status: "idle" }]];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api);
    await chat.refreshMcp();
    expect(await chat.addMcp(web)).toBe(true);
    expect(api.mcpAdd).toHaveBeenCalledWith(web);
    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["web"]);
  });

  it("reports why a server was refused and says it was not added", async () => {
    const api = fakeApi({ mcpAdd: vi.fn(async () => { throw new HttpError(409, "a server of that name exists already"); }) });
    const chat = chatOf(api);
    expect(await chat.addMcp(web)).toBe(false);
    expect(chat.getState().error).toBe("a server of that name exists already");
    expect(api.mcpList).not.toHaveBeenCalled();
  });

  it("removes a server and shows the new list", async () => {
    const lists: McpServer[][] = [[{ name: "web", personal: true, oauth: true, status: "needs_auth" }], []];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api, { authWaitMs: 60_000, pollMs: 1 });
    await chat.refreshMcp();
    const waiting = chat.authorize("web", vi.fn());
    await sleep();
    expect(chat.getState().authorizing).toEqual(["web"]);
    await chat.removeMcp("web");
    await waiting;
    expect(api.mcpRemove).toHaveBeenCalledWith("web");
    expect([chat.getState().mcp, chat.getState().authorizing]).toEqual([[], []]);
  });

  it("reports a failed removal", async () => {
    const api = fakeApi({ mcpRemove: vi.fn(async () => { throw new HttpError(404, "no such personal server"); }) });
    const chat = chatOf(api);
    await chat.removeMcp("web");
    expect(chat.getState().error).toBe("no such personal server");
  });
});

describe("Chat subscription", () => {
  it("tells its listeners about each change, and stops when they leave", async () => {
    const chat = chatOf(fakeApi());
    const listener = vi.fn();
    const leave = chat.subscribe(listener);
    await chat.start();
    const seen = listener.mock.calls.length;
    expect(seen).toBeGreaterThan(0);
    leave();
    await chat.newSession();
    expect(listener.mock.calls.length).toBe(seen);
  });
});
````

新建 `playground/src/components/Conversation.test.tsx`，内容如下（用 write 工具原样写入）：

````tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { UIMessage } from "ai";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Api } from "../core/api.ts";
import type { Opened } from "../core/chat.ts";
import { chatLink } from "../core/transport.ts";
import { Conversation } from "./Conversation.tsx";

afterEach(cleanup);

const sse = (...frames: unknown[]) =>
  new Response([...frames, "[DONE]"].map((f) => `data: ${typeof f === "string" ? f : JSON.stringify(f)}\n\n`).join(""), {
    status: 200,
    headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
  });
const refusal = (status: number, error: string) => new Response(JSON.stringify({ error }), { status, headers: { "content-type": "application/json" } });
const start = { type: "start", messageId: "a-u1" };
const finish = { type: "finish", finishReason: "stop" };
const text = (body: string) => [{ type: "text-start", id: "t" }, { type: "text-delta", id: "t", delta: body }, { type: "text-end", id: "t" }];
const asking = [
  start,
  { type: "tool-input-start", toolCallId: "f1", toolName: "AskForm" },
  { type: "tool-input-available", toolCallId: "f1", toolName: "AskForm", input: { fields: [{ key: "city", type: "string" }] }, providerMetadata: { lgagent: { kind: "form" } } },
  { type: "finish", finishReason: "tool-calls" },
];

type Seen = { method: string; url: string; body: any };

function mount(respond: (seen: Seen) => Response, over: { history?: Opened["history"]; running?: boolean; interrupted?: boolean } = {}) {
  const seen: Seen[] = [];
  const api = {
    currentUser: () => "alice",
    fetch: async (input: RequestInfo | URL, init?: RequestInit) => {
      const call = { method: init?.method ?? "GET", url: String(input), body: init?.body ? JSON.parse(String(init.body)) : undefined };
      seen.push(call);
      return respond(call);
    },
  } as unknown as Api;
  const props = {
    onStop: vi.fn(async () => {}),
    onRunning: vi.fn(),
    onRunEnded: vi.fn(),
    loadInterrupted: vi.fn(async () => over.interrupted ?? false),
    onAuthorize: vi.fn(),
  };
  const session: Opened = { id: "s1", key: 1, history: over.history ?? { messages: [], interrupted: false }, running: over.running ?? false };
  render(<Conversation session={session} title="t" link={chatLink(api)} {...props} />);
  return { seen, ...props };
}

const say = (body: string) => {
  fireEvent.change(screen.getByRole("textbox"), { target: { value: body } });
  fireEvent.click(screen.getByRole("button", { name: "发送" }));
};
const turns = () => document.querySelectorAll(".turn.assistant").length;

describe("Conversation", () => {
  it("shows the message at once and the reply as it comes, and tells when the Run is over", async () => {
    const page = mount(() => sse(start, ...text("hello there"), finish));
    say("hi");
    expect(await screen.findByText("hello there")).toBeTruthy();
    expect(screen.getByText("hi")).toBeTruthy();
    expect(page.seen[0]).toMatchObject({ method: "POST", url: "/sessions/s1/messages" });
    expect(page.seen[0].body.messages[0]).toMatchObject({ role: "user", parts: [{ type: "text", text: "hi" }] });
    await waitFor(() => expect(page.onRunEnded).toHaveBeenCalledOnce());
    expect(page.onRunning).toHaveBeenCalledWith(true);
    expect(page.onRunning).toHaveBeenLastCalledWith(false);
  });

  it("sends the files along as data URLs", async () => {
    const page = mount(() => sse(start, finish));
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, { target: { files: [new File(["hello"], "a.txt", { type: "text/plain" })] } });
    await screen.findByText(/a\.txt/);
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(page.seen).toHaveLength(1));
    expect(page.seen[0].body.messages[0].parts).toEqual([{ type: "file", mediaType: "text/plain", filename: "a.txt", url: "data:text/plain;base64,aGVsbG8=" }]);
  });

  it("takes the message back into the composer when the engine refuses it", async () => {
    mount(() => refusal(409, "the session is busy"));
    say("hi");
    expect((await screen.findAllByText(/the session is busy/)).length).toBeGreaterThan(0);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("hi");
    expect(document.querySelectorAll(".turn.user")).toHaveLength(0);
  });

  it("shows a failed Run as an error at the end of its reply", async () => {
    mount(() => sse(start, ...text("so far"), { type: "error", errorText: "TimeoutError" }));
    say("hi");
    expect(await screen.findByText("（出错：TimeoutError）")).toBeTruthy();
    expect(screen.getByText("so far")).toBeTruthy();
  });

  it("answers a question in the same reply, and the Run goes on", async () => {
    const page = mount((seen) => (seen.url.endsWith("/form/reply") ? sse(start, { type: "tool-output-available", toolCallId: "f1", output: "{}" }, ...text("Paris it is"), finish) : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.change(screen.getByPlaceholderText("请输入"), { target: { value: "Paris" } });
    fireEvent.click(screen.getByRole("button", { name: "提交回答" }));
    expect(await screen.findByText("Paris it is")).toBeTruthy();
    expect(page.seen.map((s) => [s.url, s.body]).slice(1)).toEqual([["/sessions/s1/form/reply", { answer: { city: "Paris" } }]]);
    expect(turns()).toBe(1);
    expect(screen.getByText("已回答", { selector: "p" })).toBeTruthy();
  });

  it("cancels a question", async () => {
    const page = mount((seen) => (seen.url.endsWith("/form/cancel") ? sse(start, { type: "tool-output-error", toolCallId: "f1", error: "x", errorText: "x" }, finish) : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(await screen.findByText("已取消", { selector: "p" })).toBeTruthy();
    expect(page.seen.at(-1)).toMatchObject({ url: "/sessions/s1/form/cancel", body: {} });
  });

  it("leaves the question open when its answer is refused", async () => {
    mount((seen) => (seen.url.endsWith("/form/reply") ? refusal(400, "city: bad answer") : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.change(screen.getByPlaceholderText("请输入"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "提交回答" }));
    expect((await screen.findAllByText(/city: bad answer/)).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "提交回答" })).toBeTruthy();
  });

  it("follows a Run that is going when the Session is opened, from its start, replacing what was stored of it", async () => {
    const stored: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "go" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "half" }] },
    ];
    const page = mount(() => sse(start, ...text("the whole answer"), finish), { history: { messages: stored, interrupted: false }, running: true });
    expect(await screen.findByText("the whole answer")).toBeTruthy();
    expect(screen.queryByText("half")).toBeNull();
    expect(page.seen[0]).toMatchObject({ method: "GET", url: "/sessions/s1/events" });
    expect(turns()).toBe(1);
  });

  it("says a Run was stopped, and offers to continue it when the engine holds calls it left unanswered", async () => {
    const page = mount((seen) => (seen.url.endsWith("/resume") ? sse(start, ...text("finished"), finish) : sse(start, { type: "abort", reason: "interrupted" })), { interrupted: true });
    say("go");
    expect(await screen.findByText("（已停止）")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "继续" }));
    expect(await screen.findByText("finished")).toBeTruthy();
    expect(page.seen.at(-1)).toMatchObject({ url: "/sessions/s1/resume", body: {} });
  });

  it("asks the engine to stop when the stop button is pressed", async () => {
    const page = mount(() => new Response(new ReadableStream(), { status: 200, headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" } }));
    say("hi");
    fireEvent.click(await screen.findByRole("button", { name: "停止" }));
    expect(page.onStop).toHaveBeenCalledOnce();
  });

  it("shows a Subagent's progress and what it said", async () => {
    mount(() =>
      sse(
        start,
        { type: "tool-input-available", toolCallId: "c1", toolName: "Task", input: { description: "dig", prompt: "p" }, providerMetadata: { lgagent: { kind: "subagent" } } },
        { type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status: "running", toolCount: 0 } },
        { type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: "found " } },
        { type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: "it" } },
        { type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status: "completed", toolCount: 2, lastTool: "grep" } },
        finish,
      ),
    );
    say("go");
    expect(await screen.findByText("found it")).toBeTruthy();
    expect(screen.getByText("dig")).toBeTruthy();
    expect(screen.getByText("已调用 2 个工具，最近：grep")).toBeTruthy();
  });

  it("tells the user which MCP server needs authorization, and sends them to it", async () => {
    const page = mount(() => sse(start, { type: "data-mcp-needs-auth", transient: true, data: { server: "demo" } }, ...text("x"), finish));
    say("hi");
    const note = (await screen.findByText(/MCP 服务「demo」需要授权/)).closest("p")!;
    fireEvent.click(within(note).getByRole("button", { name: "去授权" }));
    expect(page.onAuthorize).toHaveBeenCalledWith("demo");
  });
});
````

修改 `playground/vite.config.ts`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-07.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-07.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/playground/vite.config.ts b/playground/vite.config.ts
index be631d6..0904250 100644
--- a/playground/vite.config.ts
+++ b/playground/vite.config.ts
@@ -14,5 +14,5 @@ export default defineConfig({
       "/oauth": engine,
     },
   },
-  test: { environment: "node", include: ["src/**/*.test.ts"] },
+  test: { environment: "node", include: ["src/**/*.test.{ts,tsx}"] },
 });
````

Expected: `chat.test.ts`（23 个）测 store；`Conversation.test.tsx`（12 个，jsdom）测发送、文件、被拒取回、错误、Form 回答与取消与被拒、重连替换、中断与继续、停止、Subagent、MCP 授权。

- [ ] **Step 2: 跑测试，确认红**

在 `playground/` 里执行：

````powershell
pnpm vitest run src/core/chat.test.ts src/components/Conversation.test.tsx
````

Expected: `chat.test.ts` 因为 `opened`、`draft`、`runEnded` 不存在而失败；`Conversation.test.tsx` 因为找不到 `./Conversation.tsx` 而失败。

- [ ] **Step 3: 写实现：store、`Conversation`、页面**

整个替换 `playground/src/core/chat.ts`，内容如下（用 write 工具原样写入）：

````ts
import type { Api } from "./api.ts";
import type { History, McpServer, NewMcpServer, SessionInfo } from "./types.ts";

export type ApiLike = Pick<Api, "listSessions" | "createSession" | "deleteSession" | "history" | "mcpList" | "mcpAuthorize" | "mcpComplete" | "mcpCancel" | "mcpAdd" | "mcpRemove">;

/** A conversation the page has open. The conversation itself is the chat's (`Conversation`); this is what it starts from. */
export type Opened = {
  id: string;
  /** Changes every time the Session is opened, so the chat starts over even for the Session that was already open. */
  key: number;
  history: History;
  /** A Run is going in it: the chat follows that Run from its start. */
  running: boolean;
};

export type ChatState = {
  user: string;
  sessions: SessionInfo[];
  nextCursor: string | null;
  opened: Opened | null;
  error: string | null;
  mcp: McpServer[];
  /** MCP servers whose authorization page the user has been sent to and which are still being waited for. */
  authorizing: string[];
};

type Options = {
  user: string;
  /** Told when the user changes, so whatever puts the user on requests follows. */
  onUser?: (user: string) => void;
  sleep?: (ms: number) => Promise<void>;
  authWaitMs?: number;
  pollMs?: number;
};

const PAGE = 20;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));
const noHistory: History = { messages: [], interrupted: false };

/** The page's sessions and MCP servers, and which Session is open. The messages of that Session are the chat's. */
export class Chat {
  private state: ChatState;
  private readonly listeners = new Set<() => void>();
  /** Changes whenever the view moves to another session or user, so a late reply of the old one is ignored. */
  private epoch = 0;
  private opens = 0;
  /** Changes whenever the user does: the session list and the MCP servers are the user's, whatever session is open. */
  private user = 0;
  /** MCP servers being authorized, so a second click does not start a second wait. */
  private readonly authorizing = new Set<string>();

  constructor(
    private readonly api: ApiLike,
    private readonly options: Options,
  ) {
    this.state = this.initial(options.user);
  }

  private initial(user: string): ChatState {
    return { user, sessions: [], nextCursor: null, opened: null, error: null, mcp: [], authorizing: [] };
  }

  getState = (): ChatState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private set(patch: Partial<ChatState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  fail(err: unknown): void {
    this.set({ error: message(err) });
  }

  dismissError(): void {
    this.set({ error: null });
  }

  private sleep = (ms: number) => (this.options.sleep ?? ((n: number) => new Promise<void>((resolve) => setTimeout(resolve, n))))(ms);

  async start(): Promise<void> {
    const user = this.user;
    try {
      await this.refreshSessions();
    } catch (err) {
      if (user === this.user) this.fail(err);
      return;
    }
    if (user !== this.user) return;
    const first = this.state.sessions[0];
    await Promise.all([this.refreshMcp(), first ? this.open(first.id) : Promise.resolve(this.draft())]);
  }

  async setUser(user: string): Promise<void> {
    this.epoch++;
    this.user++;
    this.options.onUser?.(user);
    this.state = this.initial(user);
    this.listeners.forEach((listener) => listener());
    await this.start();
  }

  async refreshSessions(): Promise<void> {
    const user = this.user;
    const page = await this.api.listSessions(PAGE);
    if (user === this.user) this.set({ sessions: page.sessions, nextCursor: page.next_cursor });
  }

  async moreSessions(): Promise<void> {
    const cursor = this.state.nextCursor;
    if (!cursor) return;
    const user = this.user;
    try {
      const page = await this.api.listSessions(PAGE, cursor);
      if (user === this.user) this.set({ sessions: [...this.state.sessions, ...page.sessions], nextCursor: page.next_cursor });
    } catch (err) {
      if (user === this.user) this.fail(err);
    }
  }

  async newSession(): Promise<void> {
    const user = this.user;
    try {
      const id = await this.api.createSession();
      await this.refreshSessions();
      if (user === this.user) await this.open(id);
    } catch (err) {
      if (user === this.user) this.fail(err);
    }
  }

  /** Opens a Session: its stored conversation, and whether a Run is still going in it. */
  async open(id: string): Promise<void> {
    const epoch = ++this.epoch;
    this.set({ opened: null, error: null });
    // The list's `running` is as old as the list, so it is read again: it decides whether the chat follows a Run.
    await this.refreshSessions().catch(() => {});
    if (epoch !== this.epoch) return;
    let history: History;
    try {
      history = await this.api.history(id);
    } catch (err) {
      if (epoch === this.epoch) this.fail(err);
      return;
    }
    if (epoch !== this.epoch) return;
    this.set({ opened: { id, key: ++this.opens, history, running: this.state.sessions.find((s) => s.id === id)?.running === true } });
  }

  /** A Session the engine does not know yet: it is made by the first message sent to it. */
  draft(): void {
    this.epoch++;
    const id = crypto.randomUUID().replaceAll("-", "");
    this.set({ opened: { id, key: ++this.opens, history: noHistory, running: false }, error: null });
  }

  /** After a Run: what the engine now holds about the sessions and servers, which the stream does not say. */
  async runEnded(): Promise<void> {
    await Promise.all([this.refreshSessions().catch(() => {}), this.refreshMcp()]);
  }

  async remove(id: string): Promise<void> {
    try {
      await this.api.deleteSession(id);
      await this.refreshSessions();
    } catch (err) {
      this.fail(err);
      return;
    }
    if (id !== this.state.opened?.id) return;
    const next = this.state.sessions[0];
    if (next) await this.open(next.id);
    else this.draft();
  }

  async refreshMcp(): Promise<void> {
    const user = this.user;
    try {
      const mcp = await this.api.mcpList();
      if (user === this.user) this.set({ mcp });
    } catch {
      // The MCP panel is optional; an unreachable status endpoint must not block the chat.
    }
  }

  /** Sends the user to the authorization page and waits until the server is connected, or for a while. */
  async authorize(name: string, open: (url: string) => void): Promise<void> {
    if (this.authorizing.has(name)) return;
    this.authorizing.add(name);
    const user = this.user;
    try {
      let url: string | null;
      try {
        url = await this.api.mcpAuthorize(name);
      } catch (err) {
        this.fail(err);
        return;
      }
      if (url === null) return await this.refreshMcp();
      open(url);
      this.set({ authorizing: [...this.state.authorizing, name] });
      const deadline = Date.now() + (this.options.authWaitMs ?? 180_000);
      // `cancelAuth` takes the name out of the state, which ends the wait.
      while (Date.now() < deadline && user === this.user && this.state.authorizing.includes(name)) {
        await this.sleep(this.options.pollMs ?? 1500);
        await this.refreshMcp();
        if (this.state.mcp.find((m) => m.name === name)?.status !== "needs_auth") break;
      }
      if (user === this.user) this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
    } finally {
      this.authorizing.delete(name);
    }
  }

  /** For when the browser could not come back to the engine by itself: the address it ended up on. */
  async completeAuth(name: string, callbackUrl: string): Promise<void> {
    try {
      await this.api.mcpComplete(name, callbackUrl);
      await this.refreshMcp();
    } catch (err) {
      this.fail(err);
    }
  }

  async cancelAuth(name: string): Promise<void> {
    try {
      await this.api.mcpCancel(name);
    } catch (err) {
      this.fail(err);
    }
    this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
  }

  /** True when the engine took the server; otherwise the reason is in `error`. */
  async addMcp(server: NewMcpServer): Promise<boolean> {
    try {
      await this.api.mcpAdd(server);
    } catch (err) {
      this.fail(err);
      return false;
    }
    await this.refreshMcp();
    return true;
  }

  async removeMcp(name: string): Promise<void> {
    try {
      await this.api.mcpRemove(name);
      this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
    } catch (err) {
      this.fail(err);
    }
    await this.refreshMcp();
  }
}
````

新建 `playground/src/components/Conversation.tsx`，内容如下（用 write 工具原样写入）：

````tsx
import { useChat } from "@ai-sdk/react";
import { useEffect, useRef, useState } from "react";
import { HttpError } from "../core/api.ts";
import { mimeOf } from "../core/attachments.ts";
import type { Opened } from "../core/chat.ts";
import { toTurns, type View } from "../core/transcript.ts";
import type { chatLink } from "../core/transport.ts";
import type { OutgoingAttachment } from "../core/types.ts";
import { Composer } from "./Composer.tsx";
import { Transcript } from "./Transcript.tsx";

const NEAR_BOTTOM_PX = 60;

type Props = {
  session: Opened;
  title: string;
  link: ReturnType<typeof chatLink>;
  /** Stops the Run on the engine: the chat's own `stop` would only leave it going. */
  onStop: () => Promise<void>;
  /** Told whether a Run is streaming, for the list of sessions. */
  onRunning: (running: boolean) => void;
  /** Told when a Run is over, whatever way it ended. */
  onRunEnded: () => void;
  /** Whether the engine holds calls a cut-off Run left without a result, which `resume` can finish. */
  loadInterrupted: () => Promise<boolean>;
  onAuthorize: (server: string) => void;
};

/** One open Session: `useChat` holds its messages and talks to the engine, and this shows them. It is made anew for every Session opened. */
export function Conversation({ session, title, link, onStop, onRunning, onRunEnded, loadInterrupted, onAuthorize }: Props) {
  const [deltas, setDeltas] = useState<Record<string, string>>({});
  const [needsAuth, setNeedsAuth] = useState<string[]>([]);
  const [outcome, setOutcome] = useState<Pick<View, "end" | "error">>(session.history.interrupted ? { end: "interrupted" } : {});
  const [resumable, setResumable] = useState(session.history.interrupted);
  const [notice, setNotice] = useState<string | null>(null);
  const sending = useRef(false);
  const refused = useRef(false);
  const transcript = useRef<HTMLElement>(null);
  const following = useRef(true);

  const { messages, status, sendMessage, addToolOutput, setMessages } = useChat({
    id: session.id,
    messages: session.history.messages,
    transport: link.transport,
    // A Run that is going in the Session: its stream comes again from its start, and replaces what the stored half of it showed.
    resume: session.running,
    sendAutomaticallyWhen: link.shouldSend,
    onData: (part: any) => {
      if (part.type === "data-subagent-delta") setDeltas((d) => ({ ...d, [part.data.subtaskId]: (d[part.data.subtaskId] ?? "") + part.data.text }));
      // A Run that is followed from its start says the Subagent's start again: its words start over too.
      else if (part.type === "data-subagent" && part.data.status === "running" && part.data.toolCount === 0) setDeltas(({ [part.data.subtaskId]: _gone, ...rest }) => rest);
      else if (part.type === "data-mcp-needs-auth") setNeedsAuth((list) => (list.includes(part.data.server) ? list : [...list, part.data.server]));
    },
    onFinish: ({ isError, finishReason }) => {
      // A Run that ends without a reason was stopped; one that failed has said so already.
      if (!isError) setOutcome(finishReason ? {} : { end: "interrupted" });
      onRunEnded();
      if (isError || !finishReason) loadInterrupted().then(setResumable, () => {});
      else setResumable(false);
    },
    onError: (err) => {
      if (err instanceof HttpError) {
        // The engine would not take it: what was sent is taken back, and an answer that was refused leaves its question open.
        refused.current = sending.current;
        setNotice(err.message);
        setMessages((all) => {
          const reopened = link.reopenAnswer(all);
          if (reopened !== all) return reopened;
          return sending.current && all.at(-1)?.role === "user" ? all.slice(0, -1) : all;
        });
      } else setOutcome({ end: "error", error: err.message });
    },
  });

  const running = status === "submitted" || status === "streaming";
  useEffect(() => {
    onRunning(running);
    return () => onRunning(false);
  }, [running]);

  const turns = toTurns(messages, { ...outcome, deltas, needsAuth });
  useEffect(() => {
    const el = transcript.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [turns]);

  const begin = () => {
    setNotice(null);
    setOutcome({});
    setResumable(false);
    setDeltas({});
  };

  const send = async (text: string, files: OutgoingAttachment[]): Promise<boolean> => {
    following.current = true;
    begin();
    sending.current = true;
    refused.current = false;
    const attached = files.map((f) => ({ type: "file" as const, mediaType: mimeOf(f.name), filename: f.name, url: `data:${mimeOf(f.name)};base64,${f.data}` }));
    await sendMessage({ parts: [...(text ? [{ type: "text" as const, text }] : []), ...attached] });
    sending.current = false;
    return !refused.current;
  };

  const resume = () => {
    begin();
    void sendMessage(undefined, { body: { action: "resume" } });
  };

  return (
    <>
      <header>
        <h2>{title}</h2>
        <span className="grow" />
        {resumable && !running && (
          <span className="notice">
            上一次的 Run 被打断了。
            <button type="button" onClick={resume}>
              继续
            </button>
            <small className="muted">（直接发新消息会放弃它）</small>
          </span>
        )}
      </header>
      <section
        className="transcript"
        ref={transcript}
        onScroll={(e) => {
          const el = e.currentTarget;
          following.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
        }}
      >
        <Transcript
          turns={turns}
          running={running}
          actions={{
            sessionId: session.id,
            busy: running,
            onReply: (callId, answer) => {
              begin();
              void addToolOutput({ tool: "AskForm", toolCallId: callId, output: answer });
            },
            onCancel: (callId) => {
              begin();
              void addToolOutput({ tool: "AskForm", toolCallId: callId, state: "output-error", errorText: "" });
            },
            onAuthorize,
          }}
        />
      </section>
      {notice && (
        <p role="alert" className="banner">
          {notice} <button type="button" onClick={() => setNotice(null)}>关闭</button>
        </p>
      )}
      <Composer running={running} onSend={send} onStop={() => void onStop()} />
    </>
  );
}
````

修改 `playground/src/components/Transcript.tsx`、`playground/src/useChat.ts`、`playground/src/App.tsx`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-08.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-08.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/playground/src/App.tsx b/playground/src/App.tsx
index 651410c..620de15 100644
--- a/playground/src/App.tsx
+++ b/playground/src/App.tsx
@@ -1,12 +1,9 @@
-import { useEffect, useRef, useState } from "react";
-import { Composer } from "./components/Composer.tsx";
+import { useEffect, useState } from "react";
+import { Conversation } from "./components/Conversation.tsx";
 import { McpPanel } from "./components/McpPanel.tsx";
 import { SessionList } from "./components/SessionList.tsx";
-import { Transcript } from "./components/Transcript.tsx";
 import type { SessionInfo } from "./core/types.ts";
-import { chat, USER_ID, useChatState } from "./useChat.ts";
-
-const NEAR_BOTTOM_PX = 60;
+import { api, chat, link, USER_ID, useChatState } from "./useChat.ts";
 
 /** Opens the authorization page in a window made inside the click, which is the only time a browser allows it. */
 function authorizeInWindow(name: string) {
@@ -30,19 +27,14 @@ function authorizeInWindow(name: string) {
 export function App() {
   const state = useChatState();
   const [userDraft, setUserDraft] = useState(state.user);
-  const transcript = useRef<HTMLElement>(null);
-  const following = useRef(true);
+  const [running, setRunning] = useState(false);
 
   useEffect(() => {
     void chat.start();
   }, []);
 
-  useEffect(() => {
-    const el = transcript.current;
-    if (el && following.current) el.scrollTop = el.scrollHeight;
-  }, [state.turns]);
-
-  const current = state.sessions.find((s) => s.id === state.sessionId);
+  const opened = state.opened;
+  const current = state.sessions.find((s) => s.id === opened?.id);
   const userValid = USER_ID.test(userDraft);
 
   const remove = (session: SessionInfo) => {
@@ -77,10 +69,10 @@ export function App() {
         </button>
         <SessionList
           sessions={state.sessions}
-          current={state.sessionId}
+          current={opened?.id ?? null}
           hasMore={state.nextCursor !== null}
-          live={state.running ? state.sessionId : null}
-          onOpen={(id) => id !== state.sessionId && void chat.open(id)}
+          live={running ? (opened?.id ?? null) : null}
+          onOpen={(id) => id !== opened?.id && void chat.open(id)}
           onDelete={remove}
           onMore={() => void chat.moreSessions()}
         />
@@ -96,56 +88,26 @@ export function App() {
         />
       </aside>
       <main>
-        <header>
-          <h2>{current?.title || (state.sessionId ? "新会话" : "")}</h2>
-          <span className="grow" />
-          {state.resumable && !state.running && (
-            <span className="notice">
-              上一次的 Run 被打断了。
-              <button type="button" onClick={() => void chat.resume()}>
-                继续
-              </button>
-              <small className="muted">（直接发新消息会放弃它）</small>
-            </span>
-          )}
-        </header>
-        <section
-          className="transcript"
-          ref={transcript}
-          onScroll={(e) => {
-            const el = e.currentTarget;
-            following.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
-          }}
-        >
-          {state.sessionId ? (
-            <Transcript
-              turns={state.turns}
-              running={state.running}
-              actions={{
-                sessionId: state.sessionId,
-                busy: state.running,
-                onReply: (callId, answer) => void chat.replyForm(callId, answer),
-                onCancel: (callId) => void chat.cancelForm(callId),
-                onAuthorize: authorizeInWindow,
-              }}
-            />
-          ) : (
-            <p className="muted empty">还没有打开的会话。发一条消息，或者新建一个。</p>
-          )}
-        </section>
+        {opened ? (
+          <Conversation
+            key={opened.key}
+            session={opened}
+            title={current?.title || "新会话"}
+            link={link}
+            onStop={() => api.interrupt(opened.id).catch((err) => chat.fail(err))}
+            onRunning={setRunning}
+            onRunEnded={() => void chat.runEnded()}
+            loadInterrupted={async () => (await api.history(opened.id)).interrupted}
+            onAuthorize={authorizeInWindow}
+          />
+        ) : (
+          <p className="muted empty">正在加载…</p>
+        )}
         {state.error && (
           <p role="alert" className="banner">
             {state.error} <button type="button" onClick={() => chat.dismissError()}>关闭</button>
           </p>
         )}
-        <Composer
-          running={state.running}
-          onSend={(text, files) => {
-            following.current = true;
-            return chat.send(text, files);
-          }}
-          onStop={() => void chat.interrupt()}
-        />
       </main>
     </div>
   );
diff --git a/playground/src/components/Transcript.tsx b/playground/src/components/Transcript.tsx
index ef667e0..af834fb 100644
--- a/playground/src/components/Transcript.tsx
+++ b/playground/src/components/Transcript.tsx
@@ -1,6 +1,6 @@
 import { useState } from "react";
 import { api } from "../useChat.ts";
-import { errorText, fromHistory, type AssistantTurn, type Block, type ToolCall, type Turn } from "../core/transcript.ts";
+import { errorText, toTurns, type AssistantTurn, type Block, type ToolCall, type Turn } from "../core/transcript.ts";
 import { AttachmentChips } from "./Attachments.tsx";
 import { FormCard } from "./FormCard.tsx";
 import { KindBadge } from "./KindBadge.tsx";
@@ -41,34 +41,14 @@ type Actions = {
   onAuthorize: (server: string) => void;
 };
 
-/** A Subagent's work: live when the events were watched, loaded from its own stored conversation when they were not. */
+/** A Subagent's work: how far it got and what it said, which the Run's own stream carries; its calls are loaded from its stored conversation on request. */
 function SubagentView({ call, sessionId }: { call: ToolCall; sessionId: string }) {
   const [loaded, setLoaded] = useState<{ turns: Turn[] } | { error: string } | null>(null);
 
-  if (call.task) {
-    return (
-      <div className="subagent">
-        <div>
-          <strong>{call.task.description}</strong> <Status status={TASK_STATUS[call.task.status]} />
-        </div>
-        {call.task.text && <div className="text muted">{call.task.text}</div>}
-        {call.task.calls.map((c, i) => (
-          <details key={i} className="call inner">
-            <summary>
-              <KindBadge kind={c.kind} server={c.server} /> <code>{c.name}</code> <small className="muted">{short(c.args)}</small> <Status status={c.status} />
-            </summary>
-            <pre>{JSON.stringify(c.args, null, 2)}</pre>
-            {c.result !== undefined && <pre className="result">{clip(c.result)}</pre>}
-          </details>
-        ))}
-      </div>
-    );
-  }
-
   const load = async () => {
     try {
       const messages = await api.subagentHistory(sessionId, call.id);
-      setLoaded({ turns: fromHistory({ messages, form: null, interrupted: false }) });
+      setLoaded({ turns: toTurns(messages, { deltas: {}, needsAuth: [] }) });
     } catch (err) {
       setLoaded({ error: err instanceof Error ? err.message : String(err) });
     }
@@ -76,6 +56,15 @@ function SubagentView({ call, sessionId }: { call: ToolCall; sessionId: string }
 
   return (
     <div className="subagent">
+      {call.task && (
+        <div>
+          <strong>{call.task.title}</strong> <Status status={TASK_STATUS[call.task.status]} />{" "}
+          <small className="muted">
+            已调用 {call.task.toolCount} 个工具{call.task.lastTool ? `，最近：${call.task.lastTool}` : ""}
+          </small>
+        </div>
+      )}
+      {call.task?.text && <div className="text muted">{call.task.text}</div>}
       {loaded === null && (
         <button type="button" onClick={load}>
           查看 Subagent 的过程
@@ -86,7 +75,6 @@ function SubagentView({ call, sessionId }: { call: ToolCall; sessionId: string }
     </div>
   );
 }
-
 function ReadOnly({ turns }: { turns: Turn[] }) {
   return (
     <div className="readonly">
diff --git a/playground/src/useChat.ts b/playground/src/useChat.ts
index c5a1305..0c72832 100644
--- a/playground/src/useChat.ts
+++ b/playground/src/useChat.ts
@@ -1,6 +1,7 @@
 import { useSyncExternalStore } from "react";
 import { Api } from "./core/api.ts";
 import { Chat } from "./core/chat.ts";
+import { chatLink } from "./core/transport.ts";
 
 const USER_KEY = "lgagent.playground.user";
 
@@ -19,4 +20,6 @@ export const chat = new Chat(api, {
   },
 });
 
+export const link = chatLink(api);
+
 export const useChatState = () => useSyncExternalStore(chat.subscribe, chat.getState);
````

Expected: 文件就位。

- [ ] **Step 4: 类型检查、测试、构建**

在 `playground/` 里执行：

````powershell
pnpm typecheck
pnpm test
pnpm build
````

Expected: 三个命令都通过；`pnpm test` 是 8 个文件、87 个用例全绿。

## Task 6: 浏览器里走一遍真实的前后端流程

**Files:**

- Create（仓库之外）: `$env:TEMP\opencode\pwcheck\verify.mjs`

**Interfaces:**

- Consumes: `tests/playground_demo.py`（脚本化模型，不要 key）与 `pnpm dev`

**Checks:**

- `node verify.mjs`

这一步不能靠单元或组件测试证明：它要真实的 Vite 代理、真实的 SSE 响应、真实的 `useChat` 重连和浏览器刷新。脚本放在仓库之外，不进提交。

- [ ] **Step 1: 起演示引擎和页面（两个后台进程）**

````powershell
Start-Process -FilePath uv -ArgumentList 'run','python','tests/playground_demo.py','--port','8000' -WindowStyle Hidden
Start-Process -FilePath cmd -ArgumentList '/c','pnpm dev --port 5173' -WorkingDirectory playground -WindowStyle Hidden
````

Expected: 几秒后 `http://127.0.0.1:8000/health` 和 `http://localhost:5173/` 都能打开。

- [ ] **Step 2: 写脚本并装 `playwright-core`**

把下面的脚本用 write 工具写到 `$env:TEMP\opencode\pwcheck\verify.mjs`，再执行 `Set-Location "$env:TEMP\opencode\pwcheck"; '{"name":"pwcheck","private":true,"type":"module"}' | Set-Content package.json -Encoding ascii; npm i playwright-core`：

````js
import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage();
const problems = [];
page.on("console", (m) => m.type() === "error" && problems.push(m.text()));
page.on("pageerror", (e) => problems.push(String(e)));
const requests = [];
page.on("request", (r) => requests.push(`${r.method()} ${new URL(r.url()).pathname}`));

const send = async (text) => {
  await page.getByRole("textbox", { name: /输入消息/ }).fill(text);
  await page.getByRole("button", { name: "发送" }).click();
};

await page.goto("http://localhost:5173/");

// A Form pauses the Run; the answer goes on in the same reply.
await send("form");
await page.getByText("Agent 的问题").waitFor();
await page.getByRole("radio", { name: "Paris" }).check();
await page.getByRole("spinbutton").fill("2");
await page.getByRole("radio", { name: "否" }).check();
await page.getByRole("checkbox", { name: "Sat" }).check();
await page.getByRole("button", { name: "提交回答" }).click();
await page.getByText(/The tools returned: AskForm/).waitFor();
assert.equal(await page.locator(".turn.assistant").count(), 1, "the answer goes on in the same reply");
assert.ok(requests.some((r) => r.endsWith("/form/reply")));

// A Subagent's card shows its progress.
await send("subagent");
await page.getByText("已调用 2 个工具，最近：my_web_echo").waitFor();

// A Run that is going comes back after a reload, and Stop ends it.
await send("slow");
await page.getByRole("button", { name: "停止" }).waitFor();
await page.reload();
await page.getByRole("button", { name: "停止" }).waitFor();
assert.ok(requests.some((r) => r.endsWith("/events")), "the reload follows the Run");
await page.getByRole("button", { name: "停止" }).click();
await page.getByText("（已停止）").waitFor();

assert.deepEqual(problems, []);
await browser.close();
console.log("browser check passed");
````

Expected: 脚本写好，`playwright-core` 装好（用系统自带的 Edge，不下载浏览器）。

- [ ] **Step 3: 运行**

````powershell
Set-Location "$env:TEMP\opencode\pwcheck"
node verify.mjs
````

Expected: 输出 `browser check passed`：Form 回答后仍是同一条 assistant 回复；Subagent 卡片显示“已调用 2 个工具，最近：my_web_echo”；`slow` 运行中刷新会发 `GET …/events` 重连，点“停止”后显示“（已停止）”；页面没有 console 错误。

- [ ] **Step 4: 关掉两个后台进程**

````powershell
foreach ($port in 8000,5173) { Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force } }
````

Expected: 两个端口都不再监听。

## Task 7: 文档

**Files:**

- Modify: `README.md`（HTTP 服务、Playground、话题限制里提到旧事件的几处）
- Modify（整个替换）: `docs/adr/0002-ui-message-stream-wire-protocol.md`

**Interfaces:**

- Consumes: 任务 3 的接口与流格式、任务 5 的页面行为
- Produces: README 里的请求表与流格式说明跟实现一致；ADR 记下重放整条替换和“答案只发一次”

**Checks:**

- `uv run pytest -q`
- `pnpm typecheck`
- `pnpm test`
- `pnpm build`

- [ ] **Step 1: 更新 README 与 ADR**

新建 `docs/adr/0002-ui-message-stream-wire-protocol.md`，内容如下（用 write 工具原样写入）：

````markdown
# 对外协议换成 AI SDK 的 UIMessageStream，引擎仍是 LangGraph

HTTP 流原来是自定义 SSE（`text.delta`、`tool.call`、`task.*`、`form.requested`、`run.done`），playground 自己解析。我们决定：引擎（Run、Form 的 `interrupt`、Subagent、MCP、会话登记）不动，只把线上格式换成 Vercel AI SDK v6 的 UIMessageStream，后端用 `ai-sdk-stream-python` 写帧，前端用 `useChat`。旧协议完全替换，不并存。

## Considered Options

- **整体迁到 Node + TypeScript，用 AI SDK 的 `ToolLoopAgent`**（见 `docs/research/ai-sdk-agent-feasibility.md`）：AI SDK 原生，但会话登记、MCP 连接池、OAuth、Skill、护栏、中断续跑、附件都要重写，LangGraph 检查点里的历史也带不过去。
- **保留 LangGraph，只换协议层（采用）**：`ai-sdk-stream-python` 只是协议编码器，不含 agent 循环，正好只替换 `wire.py` 和前端；Run 的暂停、续跑、中断语义不变。
- **新旧协议并存**：唯一消费者是 playground，并存只会多维护一套。

## Consequences

- 一个 Run 对应一条 assistant UIMessage，id 为 `a-<该 Run 的用户消息 id>`，所以 Form 回答后的续流、`resume`、断线重放都落在同一条消息上。
- Form 的暂停是"`AskForm` 的 `tool-input-available` 之后没有输出，流以 `finishReason: "tool-calls"` 结束"。回答仍走 `/form/reply`，由自定义 transport 按最后一条 assistant 消息里 `AskForm` 部件的状态选择端点；Run 仍是服务端真正暂停，不是"请求结束 + 客户端回填历史"。
- 服务端只读最后一条用户消息，客户端发来的历史一律忽略，检查点仍是唯一数据源。
- Subagent 进度用 `data-subagent`（`status`、`toolCount`、`lastTool`，按 `id` 整体替换，重放幂等），文字用 `transient` 的 `data-subagent-delta`，客户端累加，刷新后丢失，完整过程读 `/subagents/{id}/messages`。
- 库面向 AI SDK v6 并要求 Python `<3.13`，前端钉在 `ai@6`；v7 的协议是否兼容未验证，升级前要重新核对。
- 库的 `ctx.run()` 会把 `str(exc)` 发给客户端，我们不用它，终止事件只发异常类型名。
- 断线重放（GET /events）从 start 开始，客户端把它当作整条消息的替换；所以历史接口不必剔除进行中的 Run，重放覆盖它即可。useChat 的自动重发由自定义 shouldSend 决定，且每个答案只发一次：Run 在答案之后没有任何输出就结束时，内置的判断会一直重发。
````

修改 `README.md`：把下面的补丁用 write 工具存成 `$env:TEMP\opencode\plan-09.patch`，然后在仓库根目录执行 `git apply --ignore-whitespace --whitespace=nowarn "$env:TEMP\opencode\plan-09.patch"`（工作区文件是 CRLF，补丁按行尾无关的方式应用）：

````diff
diff --git a/README.md b/README.md
index 5262efd..18f131c 100644
--- a/README.md
+++ b/README.md
@@ -112,19 +112,19 @@ agent-data/
 - `agent-data/global/refusal.md`（可选）：被拦截时回复的那句话；不存在、空白或读不了就用内置的一句中文（读不了时记一条 warning）。
 - `LG_GUARD_MODEL`：分类用的模型，缺省同 `LG_MODEL`（`Engine.open(guard_model=)`）；它要能看图。超时与重试沿用 `LG_MODEL_TIMEOUT` 和客户端的 2 次重试。
 - 判断依据：最新一条消息加最近 2 轮文字；文本附件最多读前 4000 个字符；图片直接给图；整条消息当一个请求来判；拿不准时放行；每条消息独立判定。
-- 拦截：Session 里留下这条用户消息和一条拒绝回复（历史里带 `blocked: true`），Agent 不被调用，流里是 `topic.blocked {text}` 然后 `run.done`。
-- 检查出错（模型调用失败、输出不是 `{"allowed", "reason"}` 的 JSON、`topics.md` 读不了）不放行，Run 以 `run.error {error: "TopicCheckFailed"}` 结束；用户重发时，上次没通过检查的那条消息会被删掉，不会出现两份（附件文件留到 Session 删除）。被打断的检查同理，且这种 Session 不能 `resume`，只能重发。
+- 拦截：Session 里留下这条用户消息和一条拒绝回复（历史里带 `blocked: true`），Agent 不被调用，流里是 `data-topic-blocked {text}`、同样内容的文字，然后正常结束。
+- 检查出错（模型调用失败、输出不是 `{"allowed", "reason"}` 的 JSON、`topics.md` 读不了）不放行，Run 以 `error {errorText: "TopicCheckFailed"}` 帧结束；用户重发时，上次没通过检查的那条消息会被删掉，不会出现两份（附件文件留到 Session 删除）。被打断的检查同理，且这种 Session 不能 `resume`，只能重发。
 - 日志：拦截记一条 info（session、user、reason，不含消息原文）；检查出错记 error。
 - `Engine.check_topic(text, user_id=)` 与终端的 `/topics <句子>` 用当前的 `topics.md` 判断一句话，不写进任何 Session；未配置时返回 `None`。
 - 评测：`uv run python tests/eval_topics.py` 用真实模型跑 `tests/eval/topic_cases.jsonl` 并打印准确率与误判（需要 key，不进测试套件）；改提示词、话题或模型后手动跑。
 
 误判排查：被误拦时看服务端日志里的拦截记录（`reason`），再用 `GET /sessions/{id}/messages` 看原消息；改 `topics.md` 后下一条消息生效，用 `/topics` 验证。该拦没拦的（放行的误判）日志里没有，只能从 Session 历史里找。
 
-限制：不防针对分类模型本身的越狱，也不防在消息里伪造 `</message>` 之类的标签；只防单条消息，多轮逐步引导不拦；Agent 通过工具或 MCP 取得的话题外内容、Agent 的回复都不检查；故意写得含糊的消息会因"拿不准放行"而通过；最坏情况下用户约等 3 分钟才收到 `run.error`（60 秒超时乘上 2 次重试）。
+限制：不防针对分类模型本身的越狱，也不防在消息里伪造 `</message>` 之类的标签；只防单条消息，多轮逐步引导不拦；Agent 通过工具或 MCP 取得的话题外内容、Agent 的回复都不检查；故意写得含糊的消息会因"拿不准放行"而通过；最坏情况下用户约等 3 分钟才收到 `error` 帧（60 秒超时乘上 2 次重试）。
 
 ## HTTP 服务
 
-`uv run lgagent serve` 把 Engine 暴露成 HTTP + SSE（`src/lgagent/server.py`）。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。
+`uv run lgagent serve` 把 Engine 暴露成 HTTP，Run 的流是 [Vercel AI SDK 的 UIMessageStream](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol#ui-message-stream-protocol)（`src/lgagent/server.py`、`src/lgagent/ui_stream.py`），前端直接用 `useChat`。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。
 
 | 请求 | 作用 |
 |---|---|
@@ -132,37 +132,37 @@ agent-data/
 | `POST /sessions` | 创建一个空 Session，201 `{"session_id": ...}` |
 | `GET /sessions?limit=20&cursor=` | `{"sessions": [{"id", "title", "created_at", "updated_at", "running"}], "next_cursor": 游标或 null}`，最近使用的在前 |
 | `DELETE /sessions/{id}` | 删除 Session（对话、Subagent、附件），204；Run 进行中是 409 |
-| `POST /sessions/{id}/messages` `{"text": "...", "attachments": [{"name", "data": base64}]}` | 发消息，响应是这个 Run 的 SSE 流；`text` 和 `attachments` 至少要有一个 |
-| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流先为每个还在工作的 Subagent 发一个 `task.stopped`，再以 `run.interrupted` 结束 |
+| `POST /sessions/{id}/messages` `{"messages": [UIMessage, ...]}` | 发消息，响应是这个 Run 的流。只读最后一条，它必须是 `user` 消息，`parts` 里是 `text` 和 `file`（`url` 为 `data:...;base64,...`），至少要有一个 |
+| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流先为每个还在工作的 Subagent 发一帧终态 `data-subagent`（`stopped`），再以 `abort` 帧结束 |
 | `POST /sessions/{id}/form/reply` `{"answer": {...}}` | 回答待答 Form，响应是接着跑的 SSE 流 |
 | `POST /sessions/{id}/form/cancel` `{"message": "..."}`（可省略） | 取消待答 Form，响应同上 |
 | `POST /sessions/{id}/resume` | 续跑被打断的 Run，响应同上 |
-| `GET /sessions/{id}/events` | 从头接上正在进行的 Run（断线重连用）；没有 Run 时只有一条 `run.done` |
-| `GET /sessions/{id}/messages` | `{"messages": [...], "form": 待答 Form 或 null, "interrupted": bool}`；带文件的用户消息有 `attachments: [{id, name, mime, size}]`，没有文件内容；被话题限制拦截的拒绝回复多一个 `blocked: true` |
+| `GET /sessions/{id}/events` | 从头接上正在进行的 Run（断线重连用，`useChat` 的 `resumeStream`）；没有 Run 时是 204 |
+| `GET /sessions/{id}/messages` | `{"messages": [UIMessage, ...], "interrupted": bool}`：每条用户消息，和回答它的那个 Run 的一条 assistant 消息（id 是 `a-<用户消息 id>`）；带文件的用户消息有 `file` 部件，`url` 是下载地址，`providerMetadata.lgagent` 里是 `{id, size}`；被话题限制拦截的回复前有一个 `data-topic-blocked` 部件；没有结果的调用是 `input-available`（待答的 Form 也是） |
 | `GET /sessions/{id}/attachments/{attachment_id}` | 下载原文件 |
 | `GET /sessions/{id}/attachments/{attachment_id}/preview` | 内联预览；文本最多 100KB，`X-Preview-Truncated` 说明是否被截断 |
-| `GET /sessions/{id}/subagents/{subagent_id}/messages` | 某个 Subagent 的完整过程 |
+| `GET /sessions/{id}/subagents/{subagent_id}/messages` | 某个 Subagent 的完整过程，同样是 `{"messages": [UIMessage, ...]}`（第一条是给它的任务） |
 | `GET /mcp` | `{"servers": [{"name", "personal", "oauth", "status"}]}` |
 | `POST /mcp/{name}/authorize` | `{"url": 授权地址或 null}`，null 表示已授权 |
 | `POST /mcp/{name}/authorize/complete` `{"callback_url": "..."}` | 手工粘贴回调地址完成授权，204 |
 | `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
 | `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |
 
-SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args, kind, server?}`、`tool.result {id, name, content, status, kind, server?}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed` / `task.stopped`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`、`topic.blocked {text}`（用户消息被话题限制拦截，`text` 是拒绝语，之后照常 `run.done`），最后一帧是 `run.done {}`、`run.interrupted {}`（被中断）或 `run.error {error: 异常类型名}`（话题检查失败时是 `TopicCheckFailed`，客户端应提示重发）。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。中断时，每个还没结束的 Subagent 在 `run.interrupted` 之前收到一个 `task.stopped`（自己已经结束的不收）；历史接口没有这个信息，刷新之后看到的是没有结果的 `Task` 调用加 `interrupted: true`，客户端自己推断。
+流的每一帧是 `data: {JSON}`，以 `data: [DONE]` 结束，响应头是 `x-vercel-ai-ui-message-stream: v1`。一个 Run 是一条 assistant 消息，`start.messageId` 是 `a-<这个 Run 的用户消息 id>`；一次模型调用是一个 step（`start-step` / `finish-step`），里面是文字（`text-start` / `text-delta {delta}` / `text-end`）和工具调用（`tool-input-start`、`tool-input-available {toolCallId, toolName, input, providerMetadata: {lgagent: {kind, server?}}}`），工具跑完后是 `tool-output-available {output}` 或 `tool-output-error {errorText}`。引擎自己的事件走 `data-*` 帧：`data-subagent {subtaskId, title, status: running | completed | failed | stopped, toolCount, lastTool?}`（带 `id` = Subagent id，同 id 整体替换，是 Subagent 当前的进度）、`data-subagent-delta {subtaskId, text}`（`transient`，Subagent 说的话，不进消息，客户端自己累加）、`data-topic-blocked {text}`（用户消息被话题限制拦截，之后是同样内容的文字）、`data-mcp-needs-auth {server}`（`transient`）。最后是 `finish {finishReason}`、`abort`（被中断）或 `error {errorText: 异常类型名}`（话题检查失败时是 `TopicCheckFailed`，客户端应提示重发）。Form 暂停时 `AskForm` 的 `tool-input-available` 之后没有输出，流以 `finish {finishReason: "tool-calls"}` 结束；客户端把答案写进同一个工具部件，用 `form/reply`（或取消用 `form/cancel`）开一条新流，它接着写**同一条** assistant 消息。中断时，每个还没结束的 Subagent 先收到一帧终态 `data-subagent`（`stopped`，自己已经结束的不收）；历史接口没有这个信息，刷新之后看到的是没有结果的 `Task` 调用加 `interrupted: true`，客户端自己推断。
 
-错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应完全相同，不透露它存在；发消息和创建除外，见下）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。
+错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应完全相同，不透露它存在；发消息和创建除外，见下）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。
 
-- 客户端断开不会取消 Run，用 `GET events` 接回；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
+- 客户端断开不会取消 Run，用 `GET events` 接回（重放从这个 Run 的 `start` 开始，客户端要把它当作整条消息的替换）；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
 - OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
 - 除了创建和发消息，所有对 Session 的操作（读历史、读 Subagent、`events`、`resume`、回答或取消 Form、`interrupt`、删除）都先看它是不是登记给你的，不是就 404，所以分不出“不存在”和“别人的”。没有登记归属的旧 Session 也是 404（附件下载也一样）。认领它的办法是向它发消息：检查点里记着 `user_id` 的，只有原主发消息才会认领成功；从来没有过归属的，由第一个向它发消息的人认领。
 - 发消息允许自选 session id 并隐式创建它，所以自选的 id 可以被探测到是否已被占用（向别人的 id 发消息是 404，向没人用的 id 发消息是 200）。要避开这一点，用 `POST /sessions` 返回的 uuid（猜不到）。
-- **工具种类**：`tool.call`、`tool.result`、`task.tool_call`、`task.tool_result` 和历史里的 `tool_calls`、工具消息都带 `kind`，取值是 `builtin`（内置）、`skill`（`Skill` 工具）、`mcp`（MCP 服务的工具，同时带 `server`，是配置里的服务名，不用从工具名里拆）、`subagent`（`Task`）、`form`（`AskForm`）、`unknown`（模型编造的工具名，Subagent 里对 `Task` 或 `AskForm` 的调用——它没有这两个工具，或这一功能之前存下的旧消息）。种类是调用发生时由 Run 记在对话里的（模型回复的 `additional_kwargs["tool_kinds"]`，工具结果的 `additional_kwargs["tool_kind"]`），所以之后改了 Skill 或 MCP 配置，历史里的种类不变。Subagent 里的调用（`task.tool_call`、`task.tool_result`、Subagent 的历史）按同样的规则带 `kind`；因进程被杀而被放弃的调用，补上的结果消息带的是那次调用原来的种类。
+- **工具种类**：流里的 `tool-input-available` 和历史里的工具部件（`callProviderMetadata.lgagent`）都带 `kind`，取值是 `builtin`（内置）、`skill`（`Skill` 工具）、`mcp`（MCP 服务的工具，同时带 `server`，是配置里的服务名，不用从工具名里拆）、`subagent`（`Task`）、`form`（`AskForm`）、`unknown`（模型编造的工具名，Subagent 里对 `Task` 或 `AskForm` 的调用——它没有这两个工具，或这一功能之前存下的旧消息）。种类是调用发生时由 Run 记在对话里的（模型回复的 `additional_kwargs["tool_kinds"]`，工具结果的 `additional_kwargs["tool_kind"]`），所以之后改了 Skill 或 MCP 配置，历史里的种类不变。Subagent 的历史按同样的规则带 `kind`；因进程被杀而被放弃的调用，补上的结果消息带的是那次调用原来的种类。
 - 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
 - 命令行里不能把 Session 命名为 `serve`。
 
 ## Playground（网页）
 
-`playground/` 是一个 React + Vite + TypeScript 的网页，用来看引擎的效果：会话列表、流式对话、工具调用（带种类徽标）、Subagent 的过程、Form、附件、停止与续跑、MCP 服务和授权。它只用上面的 HTTP 接口，不改引擎。
+`playground/` 是一个 React + Vite + TypeScript 的网页，用来看引擎的效果：会话列表、流式对话、工具调用（带种类徽标）、Subagent 的过程、Form、附件、停止与续跑、MCP 服务和授权。它只用上面的 HTTP 接口，不改引擎；聊天由 `@ai-sdk/react` 的 `useChat` 驱动，每个会话一个实例。
 
 ```powershell
 uv run lgagent serve                  # 终端 1：引擎，默认 http://127.0.0.1:8000（需要 DMXAPI_API_KEY）
@@ -172,7 +172,7 @@ cd playground; pnpm install; pnpm dev # 终端 2：网页，http://localhost:517
 页面通过 Vite 的代理访问引擎，所以没有跨域要配；引擎不在默认地址时设环境变量 `LGAGENT_URL`。`pnpm test` 跑单元测试，`pnpm typecheck` 做类型检查，`pnpm build` 构建。
 
 - **用户**：左上角的输入框就是请求头 `X-User-Id`（只能含 `A-Za-z0-9_-`），存在浏览器里，默认 `alice`。换成别的用户，会话和 MCP 授权都是各自的。
-- **工具种类**：每个工具调用有徽标——内置、Skill、MCP（带服务名）、Subagent、提问、未知。Subagent 的卡片展开能看到它自己调用的工具；刷新页面后没有实时事件，卡片上有"查看 Subagent 的过程"，从它自己的历史里读。
+- **工具种类**：每个工具调用有徽标——内置、Skill、MCP（带服务名）、Subagent、提问、未知。Subagent 的卡片显示它的标题、调用了几个工具、最近调用的是哪个，以及它说的话；卡片上的"查看 Subagent 的过程"从它自己的历史里读完整的调用。
 - **停止与续跑**：生成时按钮变成"停止"；Run 被打断（比如引擎重启）后，页面提示"继续"，直接发新消息则放弃它。运行中刷新页面，会重新接上这个 Run（`GET events`），从这个 Run 的开头回放。
 - **MCP 授权**：侧栏列出能用的 MCP 服务，需要授权的有"授权"按钮，会开一个新窗口走授权页；授权服务器把浏览器重定向回引擎的 `/oauth/callback`（默认 `http://127.0.0.1:8000`，浏览器必须访问得到，不然给 `lgagent serve` 配 `--public-url`），页面轮询状态自动更新。回不来时，在等待的 3 分钟内把浏览器最后的地址贴进输入框也可以完成。
 - **附件**：📎 选文件（图片和文本，最多 5 个、每个 5MB，与引擎默认一致），发出后点标签预览或下载；文件是用请求头取回再显示的，不是直接链接。
@@ -180,4 +180,4 @@ cd playground; pnpm install; pnpm dev # 终端 2：网页，http://localhost:517
 
 不需要模型 key 的演示：`uv run python tests/playground_demo.py --port 8000` 起一个用脚本化模型的引擎，再 `pnpm dev`。在页面里发 `tools`（一次调用内置、Skill、MCP 和不存在的工具）、`subagent`、`form`、`slow`（30 秒，用来试"停止"）、`whoami`（授权 `demo` 之后调用它的 OAuth 工具），其余消息回显（小写）。关键字出现在消息里（包括附件的内容和文件名）就会触发。含 `weather` 或 `天气` 的消息会被话题限制拦截。
 
-限制：重新接上一个在 Form 回答之后、或被"继续"之后才接着跑的 Run 时，只看得到这个 Run 自己的部分（回放从那个 Run 的开头开始，而页面是从最后一条用户消息之后重建的）；工具结果只显示前 2000 个字符。
+限制：重新接上一个在 Form 回答之后、或被"继续"之后才接着跑的 Run 时，只看得到这个 Run 自己的部分（回放从那个 Run 的 `start` 开始，整条替换这条 assistant 消息，Form 之前的部分不再出现，直到流结束后刷新）；工具结果只显示前 2000 个字符。
````

Expected: README 的 `POST /sessions/{id}/messages`、`GET /events`、`GET .../messages`、流格式说明和 Playground 小节都换成新协议；`grep -n "run\.done\|text\.delta\|tool\.call" README.md` 只剩引擎事件（`mcp.needs_auth`、`task.*`）的说明，没有 HTTP 流里的旧事件名。

- [ ] **Step 2: 全量检查**

````powershell
uv run pytest -q
Set-Location playground
pnpm typecheck
pnpm test
pnpm build
````

Expected: 后端 642 passed, 2 skipped；前端 typecheck 无输出、测试 87 个全绿、build 成功。

