# 06: HTTP/SSE 传输层

**Goal:** 给 Engine 加一层 HTTP + SSE（`lgagent serve`），让前端能发消息、回答 Form、断线后接回进行中的 Run、完成 MCP OAuth（包括浏览器自动回到我们的回调地址）。

**Architecture:**

```
网关(认证) --X-User-Id--> Starlette app (server.py) --> Engine 现有接口
                           │  SSE: wire.to_events(mode, chunk) -> {"type", "data"}
                           └  GET /oauth/callback?code&state --> Engine.mcp_complete_callback --> McpPool._attempts[按 state 找]
```

- `wire.py`：唯一知道"对外 JSON 长什么样"的地方。LangGraph 的 `(mode, chunk)` 在这里变成 `{"type", "data"}`；以后改成 OpenCode 事件只改它。
- `server.py`：`create_app(engine)` 返回 Starlette 应用。`_guarded` 取 `X-User-Id` 并把调用方的错误变成状态码；`_sse` 先取到流的第一个事件再决定是返回错误还是开始流式；`serve`/`run` 是 `lgagent serve` 的入口。
- Engine 只改两处：session id 校验（HTTP 让它来自路径，必须挡住 `:`）、`mcp_complete_callback`（按 `state` 完成授权，回调没有用户）。
- 一个 Run 本来就在自己的任务里跑，客户端断开不会取消它；`GET /sessions/{id}/events` 对应已有的 `Engine.subscribe`。

**Tech Stack:** Python 3.12、Starlette、sse-starlette、uvicorn（三者原本就在 `uv.lock` 里，是 `mcp` 的依赖，这次改为直接依赖）；测试用 pytest + `httpx.ASGITransport`，另有一个真实 socket 的用例。

**Spec:** 本轮讨论的结论（下面"已确认的决定"）；对照物是 `~/projects/agent/src/app.ts`。

**Ticket:** `.scratch/langgraph-engine/TODO.md` 里的 "HTTP/SSE transport layer"（没有单独的 ticket）。

**Global Constraints:**

- 范围只有 HTTP + SSE，且只暴露 Engine **已有**的能力。不做：认证、TLS、请求体大小限制、Skill/MCP 管理接口、OpenCode 事件映射。中断 Run、`POST /sessions`、Session 列表与删除、附件需要 Engine 的新能力，已确认放进后续的计划 07（设计决定见 `07-decisions.md`），它建在本计划的代码之上。
- 用户身份：信任 `X-User-Id` 请求头，格式校验交给 Engine（`InvalidUserId` → 400）。默认只监听 `127.0.0.1`。引擎仍不核验身份。
- 对外 JSON 的形状只在 `wire.py` 定义；响应里不出现 LangGraph 的对象，错误只给异常类型名（不给消息，库的错误消息会带 URL 和令牌）。
- `WrongUser` 对外必须与"不存在"一样（404 `not found`），陌生人不能借此得知 Session 存在。
- 调用方的错误在流开始前以普通状态码返回；流开始后的失败只能以最后一帧 `run.error` 到达。
- OAuth 回调不带用户头：只靠 URL 里一次性的 `state` 找到授权；页面文字全部是我们自己的固定文字（`AuthFailed` 的文本已保证安全），并做 HTML 转义。
- `session_id` 只能含 `A-Za-z0-9_-`（最长 64）。理由：Subagent 的线程 id 是 `{session_id}:{subagent_id}` 且线程没有归属，带 `:` 的 session id 会让别的用户读到甚至驱动这个线程。
- 测试只用 `FakeModel` 和本地假 MCP/OAuth 服务；真实模型只在最后的手工回归里用。
- 仓库约定：工作区文件是 CRLF（新文件无所谓，git 会转换）、不要 BOM、注释用英文、有已知限制的捷径写 `shortcut:` 注释、README 用中文。

**Checks:** 项目没有配置类型检查，所以每个任务的 Checks 只有测试命令：

- `uv run pytest -q <本任务触及的测试文件>`
- 最后一个任务跑全量 `uv run pytest -q`（约 80 秒）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| SSE 事件格式 | 自己定义的精简事件 `{"type", "data"}`，集中在 `wire.py`；不兼容 OpenCode（那是 TODO 里单独的一项） |
| 用户身份 | 可信请求头 `X-User-Id`，不做认证，默认监听 `127.0.0.1`，README 写明要放在网关后面 |
| 顺带补的引擎能力 | 本计划只补**自动 OAuth 回调**（`Engine.mcp_complete_callback`）；中断 Run、`POST /sessions`、Session 列表与删除、附件放进计划 07（先执行并提交 06） |
| 实现与启动 | Starlette + sse-starlette，`lgagent serve --host --port --public-url` |

我自己定的、请你在审批时一并看的细节：

1. 流的形状：`POST .../messages`、`form/reply`、`form/cancel`、`resume` 都直接返回这个 Run 的 SSE 流；Form 会让 Run 暂停并结束流（`form.requested` 然后 `run.done`），所以回答 Form 要开新的一条流，这与 bv-agent（原流一直连着，reply 返回 204）不同。
2. 错误码：401 缺头；400 id/请求体/答案不合法；404 不是你的 Session 或没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run。
3. 手工粘贴回调地址的接口 `POST /mcp/{name}/authorize/complete` 保留：浏览器到不了回调地址时（例如服务在远程、`public-url` 没配对）它是唯一的出路。
4. 响应头要等到第一个事件产生才发（Run 开头在加载 MCP 工具，最长等一个连接超时）。换来的是 409/404 等能用真正的状态码返回。
5. `lgagent serve` 不允许 Session 叫 `serve`（命令行分发）。

---

## Task 1: Session id 校验

**Files:**

- Modify: `src/lgagent/engine.py`
- Modify: `src/lgagent/cli.py`
- Modify: `README.md`
- Test: `tests/test_engine.py`

**Interfaces:**

- Produces: `InvalidSessionId(Exception)`（`lgagent.engine`）。`Engine._check_user` 在检查用户之后，拒绝不匹配 `[A-Za-z0-9_-]{1,64}` 的 session id；`pending_form`、`messages`、`subagent_messages`、`interrupted`、`subscribe`、`send`、`resume`、`reply`、`cancel` 都经过它。`InvalidSessionId` 属于调用方错误，不记 "run failed" 日志。
- `_USER_ID` 改名为 `_ID`，user id 和 session id 共用。

**Checks:**

- `uv run pytest -q tests/test_engine.py tests/test_cli.py`
- 因为这是对所有入口的统一收紧，这一步跑一次全量。

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_engine.py`（放在 `test_a_malformed_user_id_is_rejected` 之后），并在 import 里加 `InvalidSessionId`：

`tests/test_engine.py`：

````diff
@@ -9,6 +9,7 @@ from fakes import FakeModel, ai, calls, is_subagent
 from lgagent.engine import (
     Engine,
     FormPending,
+    InvalidSessionId,
     InvalidUserId,
     NoPendingForm,
     NothingToResume,
@@ -426,6 +427,30 @@ async def test_a_malformed_user_id_is_rejected(db, bad):
             await drain(engine.send("s1", "hi", user_id=bad))


+@pytest.mark.parametrize("bad", ["", "s1:c1", "a/b", "..", "a b", "x" * 65])
+async def test_a_malformed_session_id_is_rejected(db, bad):
+    async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
+        with pytest.raises(InvalidSessionId):
+            await engine.messages(bad, user_id=USER)
+        with pytest.raises(InvalidSessionId):
+            await drain(engine.send(bad, "hi", user_id=USER))
+
+
+async def test_another_user_cannot_reach_a_subagent_thread_through_a_session_id(db):
+    def respond(messages):
+        if is_subagent(messages):
+            return ai("sub done")
+        if isinstance(messages[-1], ToolMessage):
+            return ai("done")
+        return calls(("c1", "Task", {"description": "x", "prompt": "p"}))
+
+    async with Engine.open(db, FakeModel(respond=respond)) as engine:
+        await drain(engine.send("s1", "go", user_id=USER))
+        assert (await engine.subagent_messages("s1", "c1", user_id=USER))[-1].text == "sub done"
+        with pytest.raises(InvalidSessionId):
+            await engine.messages("s1:c1", user_id="bob")
+
+
 async def test_a_wrong_user_is_not_logged_as_a_failed_run(db, caplog):
     async with Engine.open(db, FakeModel(respond=lambda m: ai("hello"))) as engine:
         await drain(engine.send("s1", "hi", user_id=USER))
````

Expected: 两条新用例都指向同一个缺口：session id 里的 `:` 能到达 Subagent 线程。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_engine.py -k "malformed_session or subagent_thread"
```

Expected: 收集阶段失败，`ImportError: cannot import name 'InvalidSessionId' from 'lgagent.engine'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/engine.py`：

````diff
@@ -45,10 +45,15 @@ class InvalidUserId(Exception):
     pass


+class InvalidSessionId(Exception):
+    pass
+
+
 # Mistakes by the caller: they reach the subscriber, but are not worth a log record.
-_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId)
-# The id ends up in file paths, so it must not be able to climb out of its folder.
-_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
+_CALLER_ERRORS = (FormPending, NoPendingForm, NothingToResume, InvalidAnswer, WrongUser, InvalidUserId, InvalidSessionId)
+# A user id ends up in file paths, so it must not be able to climb out of its folder. A session id must not contain ":",
+# which joins it to a Subagent's id in that Subagent's thread: a thread has no owner, so another user could address it.
+_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


 class _Run:
@@ -141,11 +146,13 @@ class Engine:

     @staticmethod
     def _require_valid_id(user_id: str) -> None:
-        if not _USER_ID.fullmatch(user_id):
+        if not _ID.fullmatch(user_id):
             raise InvalidUserId(user_id)

     async def _check_user(self, session_id: str, user_id: str) -> None:
         self._require_valid_id(user_id)
+        if not _ID.fullmatch(session_id):
+            raise InvalidSessionId(session_id)
         # A starting Run has no checkpoint yet (its tools are still loading), so its owner is only known here.
         run = self._runs.get(session_id)
         if run and run.user_id != user_id:
````

CLI 启动时本来就捕获 `WrongUser`、`InvalidUserId` 并打印后退出，把新异常加进去，否则 `lgagent "a:b"` 会抛出未捕获的异常：

`src/lgagent/cli.py`：

````diff
@@ -8,7 +8,7 @@ from langgraph.errors import GraphRecursionError

 from . import events
 from .catalog import McpStatus, UnknownServer
-from .engine import Engine, InvalidUserId, NothingToResume, WrongUser
+from .engine import Engine, InvalidSessionId, InvalidUserId, NothingToResume, WrongUser
 from .events import MCP_NEEDS_AUTH, TASK_LIFECYCLE
 from .forms import FormField, InvalidAnswer
 from .mcp_oauth import AuthFailed
@@ -132,7 +132,7 @@ async def main(session_id: str, user_id: str) -> None:
         try:
             if await engine.interrupted(session_id, user_id=user_id):
                 print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
-        except (WrongUser, InvalidUserId) as err:
+        except (WrongUser, InvalidUserId, InvalidSessionId) as err:
             print(f"! {type(err).__name__}: {err}")
             return
         while True:
````

Expected: 不改变任何合法 id 的行为。

- [ ] **Step 4: 运行全量**

```powershell
uv run pytest -q
```

Expected: `247 passed, 1 skipped`（跳过的是文件符号链接那条，本机没有权限）。CLI 的这一处捕获没有单测：`main` 需要真实模型的 key，与已有的 `InvalidUserId` 分支一样靠人工验证。

- [ ] **Step 5: README**

在"用户、Skill 与 MCP"一节补上 session id 的规则：

`README.md`：

````diff
@@ -26,5 +26,5 @@
 ## 用户、Skill 与 MCP

-引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。Session 在第一次 `send` 时绑定用户，别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。
+引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。`session_id` 同样只能含这些字符，因为 Subagent 的线程 id 是 `{session_id}:{subagent_id}`，带 `:` 的 session id 会让别的用户碰到它；不合法的得到 `InvalidSessionId`。Session 在第一次 `send` 时绑定用户，别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。

 `Engine.open(..., root=目录)` 按下面的结构读取（CLI 用环境变量 `LG_ROOT`，默认 `./agent-data`），每次 `send` / `reply` / `cancel` / `resume` 开始前重新读一次，改了文件下一个 Run 就生效。同名时个人优先。
````

Expected: 文档与行为一致。

---

## Task 2: 按 `state` 完成授权（引擎层）

**Files:**

- Modify: `src/lgagent/mcp_oauth.py`
- Modify: `src/lgagent/mcp_pool.py`
- Modify: `src/lgagent/catalog.py`
- Modify: `src/lgagent/engine.py`
- Test: `tests/test_mcp_auth.py`

**Interfaces:**

- Consumes: `McpPool.complete(user_id, name, callback_url)`、`McpPool._attempts`（已有）。
- Produces:
  - `Attempt.state: str | None`：`redirect(url)` 被 SDK 调用时从授权地址里取出 `state`。
  - `McpPool.complete_by_state(callback_url: str) -> None`：用 URL 里的 `state` 在 `_attempts` 里找到属于谁，然后调用 `complete`；找不到或没有 `state` 抛 `AuthFailed("no authorization in progress")`。
  - `Catalog.complete_callback(callback_url)`、`Engine.mcp_complete_callback(callback_url)`：不带 `user_id`，因为浏览器回来时没有用户。

**Checks:**

- `uv run pytest -q tests/test_mcp_auth.py tests/test_mcp_pool_oauth.py tests/test_mcp_oauth.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_mcp_auth.py`，并在文件顶部加 `import asyncio` 和 `from urllib.parse import parse_qs, urlsplit`：

`tests/test_mcp_auth.py`：

````diff
@@ -1,4 +1,6 @@
+import asyncio
 import json
+from urllib.parse import parse_qs, urlsplit

 import pytest
 from langchain_core.messages import ToolMessage
@@ -151,3 +153,32 @@ async def test_pending_authorizations_end_with_the_engine(db, root, oauth_url):
         pool = engine._catalog._pool
         connection = pool._attempts[("alice", "demo")][1]
     assert pool._attempts == {} and connection.task.done()
+
+
+async def test_a_callback_without_a_user_completes_the_authorization_its_state_belongs_to(db, root, oauth_url):
+    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
+    async with Engine.open(db, calling_whoami(), root=root) as engine:
+        alice_url, bob_url = await asyncio.gather(engine.mcp_authorize("alice", "demo"), engine.mcp_authorize("bob", "demo"))
+        assert alice_url != bob_url
+        await engine.mcp_complete_callback(await approve(bob_url))
+        assert statuses(await engine.mcp_status("bob")) == {"demo": "connected"}
+        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}
+
+
+@pytest.mark.parametrize("query", ["code=x&state=nope", "code=x", "state=nope", ""])
+async def test_a_callback_nobody_is_waiting_for_is_refused(db, root, oauth_url, query):
+    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
+    async with Engine.open(db, calling_whoami(), root=root) as engine:
+        await engine.mcp_authorize("alice", "demo")
+        with pytest.raises(AuthFailed, match="no authorization in progress"):
+            await engine.mcp_complete_callback(f"http://127.0.0.1:8765/callback?{query}")
+        assert ("alice", "demo") in engine._catalog._pool._attempts
+
+
+async def test_a_refusal_from_the_server_arrives_through_the_state(db, root, oauth_url):
+    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
+    async with Engine.open(db, calling_whoami(), root=root) as engine:
+        state = parse_qs(urlsplit(await engine.mcp_authorize("alice", "demo")).query)["state"][0]
+        with pytest.raises(AuthFailed, match="the server refused: access_denied"):
+            await engine.mcp_complete_callback(f"http://127.0.0.1:8765/callback?error=access_denied&state={state}")
+        assert engine._catalog._pool._attempts == {}
\ No newline at end of file
````

Expected: 第一条用两个用户同时授权同一个服务，确保回调只完成 `state` 所属的那一个；后面几条确保"没人在等"的回调被拒绝且不影响进行中的授权，以及服务端拒绝（`error=`）也经由 `state` 到达。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_mcp_auth.py -k "callback or refusal"
```

Expected: `AttributeError: 'Engine' object has no attribute 'mcp_complete_callback'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/mcp_oauth.py`：

````diff
@@ -1,5 +1,6 @@
 import asyncio
 from collections.abc import Awaitable, Callable
+from urllib.parse import parse_qs, urlsplit

 from mcp.client.auth import OAuthClientProvider
 from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata
@@ -25,10 +26,12 @@ class Attempt:
         loop = asyncio.get_running_loop()
         self.url: asyncio.Future[str] = loop.create_future()
         self.callback: asyncio.Future[tuple[str, str]] = loop.create_future()
+        self.state: str | None = None
         self._ttl = ttl

     async def redirect(self, url: str) -> None:
         if not self.url.done():
+            self.state = parse_qs(urlsplit(url).query).get("state", [None])[0]
             self.url.set_result(url)

     async def wait_callback(self) -> tuple[str, str]:
````

`src/lgagent/mcp_pool.py`：

````diff
@@ -273,6 +273,14 @@ class McpPool:
         self._drop(user_id, name, connection)
         await self._install(key, connection)

+    async def complete_by_state(self, callback_url: str) -> None:
+        """Like `complete`, for a browser that came back on its own: the one-time `state` in the URL tells whose authorization it is."""
+        state = parse_qs(urlsplit(callback_url).query).get("state", [None])[0]
+        for (user_id, name), (attempt, _, _) in list(self._attempts.items()):
+            if state and attempt.state == state:
+                return await self.complete(user_id, name, callback_url)
+        raise AuthFailed("no authorization in progress")
+
     async def cancel(self, user_id: str, name: str) -> None:
         entry = self._attempts.pop((user_id, name), None)
         if entry:
````

`src/lgagent/catalog.py`：

````diff
@@ -87,5 +87,8 @@ class Catalog:
     async def complete(self, user_id: str, name: str, callback_url: str) -> None:
         await self._pool.complete(user_id, name, callback_url)

+    async def complete_callback(self, callback_url: str) -> None:
+        await self._pool.complete_by_state(callback_url)
+
     async def cancel(self, user_id: str, name: str) -> None:
         await self._pool.cancel(user_id, name)
````

`src/lgagent/engine.py`：

````diff
@@ -208,6 +208,10 @@ class Engine:
         self._require_valid_id(user_id)
         await self._catalog.complete(user_id, name, callback_url)

+    async def mcp_complete_callback(self, callback_url: str) -> None:
+        """Like `mcp_complete`, for a callback that carries no user, such as the browser coming back on its own: the `state` in the URL finds the authorization."""
+        await self._catalog.complete_callback(callback_url)
+
     async def mcp_cancel(self, user_id: str, name: str) -> None:
         self._require_valid_id(user_id)
         await self._catalog.cancel(user_id, name)
````

说明：`complete_by_state` 直接复用 `complete`，所以过期、并发完成、服务端拒绝这些情况的处理和用户态的 `complete` 完全一致，不另写一套。`state` 是 SDK 生成的一次性随机串，`attempt.state == state` 的比较不需要常量时间。

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_mcp_auth.py tests/test_mcp_pool_oauth.py tests/test_mcp_oauth.py
```

Expected: `45 passed`（约 45 秒，会起本地 OAuth 子进程）。

---

## Task 3: `wire.py`：事件与消息变成对外 JSON

**Files:**

- Create: `src/lgagent/wire.py`
- Test: `tests/test_wire.py`

**Interfaces:**

- Consumes: `Engine` 产出的 `(mode, chunk)`，三种 mode 的形状见 README 的"引擎事件流"；`events.py` 里的自定义事件。
- Produces（`lgagent.wire`）：
  - `to_events(mode: str, chunk) -> list[dict]`：一条引擎项变成零到多个 `{"type", "data"}`。
  - `done() -> dict`、`failed(err: Exception) -> dict`：`run.done`、`run.error`（只带异常类型名）。
  - `message_json(message) -> dict`：`user`/`assistant`/`tool` 三种。

事件对照：

| 来源 | 对外事件 |
|---|---|
| `messages`，节点是 `agent` 且文本非空 | `text.delta {text}` |
| `updates["agent"]` 的每个工具调用 | `tool.call {id, name, args}` |
| `updates["tools" \| "task" \| "ask_form"]` 的每条工具结果 | `tool.result {id, name, content, status}` |
| `updates["__interrupt__"]` | `form.requested {form_id, fields}` |
| `custom` | 事件名原样做 `type`，其余字段放进 `data` |

**Checks:**

- `uv run pytest -q tests/test_wire.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_wire.py`（新文件）：

````python
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Interrupt

from fakes import calls
from lgagent.wire import done, failed, message_json, to_events


def agent_chunk(text):
    return AIMessageChunk(content=text), {"langgraph_node": "agent"}


def test_the_agents_text_becomes_a_delta():
    assert to_events("messages", agent_chunk("hi")) == [{"type": "text.delta", "data": {"text": "hi"}}]


@pytest.mark.parametrize("chunk", [agent_chunk(""), (AIMessageChunk(content="x"), {"langgraph_node": "subagent"})])
def test_empty_text_and_text_from_other_nodes_are_dropped(chunk):
    assert to_events("messages", chunk) == []


def test_tool_calls_become_events():
    update = {"agent": {"messages": [calls(("c1", "add", {"a": 1, "b": 2}), ("c2", "Task", {"prompt": "p"}))]}}
    assert to_events("updates", update) == [
        {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 1, "b": 2}}},
        {"type": "tool.call", "data": {"id": "c2", "name": "Task", "args": {"prompt": "p"}}},
    ]


def test_a_final_answer_has_no_tool_call_events():
    assert to_events("updates", {"agent": {"messages": [AIMessage(content="done")]}}) == []


@pytest.mark.parametrize("node", ["tools", "task", "ask_form"])
def test_tool_results_become_events(node):
    update = {node: {"messages": [ToolMessage("5", tool_call_id="c1", name="add", status="error")]}}
    assert to_events("updates", update) == [
        {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "error"}}
    ]


def test_a_pending_form_becomes_a_form_event():
    form = {"form_id": "c1", "fields": [{"key": "city", "type": "string"}]}
    assert to_events("updates", {"__interrupt__": (Interrupt(value=form),)}) == [{"type": "form.requested", "data": form}]


def test_custom_events_keep_their_fields_under_data():
    assert to_events("custom", {"event": "task.started", "id": "c1", "description": "d"}) == [
        {"type": "task.started", "data": {"id": "c1", "description": "d"}}
    ]
    assert to_events("custom", {"event": "mcp.needs_auth", "server": "demo"}) == [
        {"type": "mcp.needs_auth", "data": {"server": "demo"}}
    ]


def test_a_run_ends_with_done_or_with_the_type_of_its_error():
    assert done() == {"type": "run.done", "data": {}}
    assert failed(TimeoutError("TOPSECRET")) == {"type": "run.error", "data": {"error": "TimeoutError"}}


def test_messages_become_plain_json():
    assert message_json(HumanMessage("hi")) == {"role": "user", "text": "hi"}
    assert message_json(AIMessage(content="ok", tool_calls=[{"id": "c1", "name": "add", "args": {"a": 1}}])) == {
        "role": "assistant",
        "text": "ok",
        "tool_calls": [{"id": "c1", "name": "add", "args": {"a": 1}}],
    }
    assert message_json(ToolMessage("5", tool_call_id="c1", name="add")) == {
        "role": "tool",
        "id": "c1",
        "name": "add",
        "content": "5",
        "status": "success",
    }
````

Expected: 覆盖上表每一行，另有空文本/其他节点丢弃、最终回答没有 `tool.call`、`run.error` 不带异常消息。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_wire.py
```

Expected: 收集阶段失败，`lgagent.wire` 不存在。

- [ ] **Step 3: 最小实现**

`src/lgagent/wire.py`（新文件）：

````python
"""What the HTTP layer sends: Engine items and messages as plain JSON, so clients never see LangGraph's own shapes."""

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


def event(type_: str, **data) -> dict:
    return {"type": type_, "data": data}


def done() -> dict:
    return event("run.done")


def failed(err: Exception) -> dict:
    # Only the type: messages of library errors can echo URLs and tokens.
    return event("run.error", error=type(err).__name__)


def _update(node: str, update) -> list[dict]:
    if node == "__interrupt__":
        return [event("form.requested", **i.value) for i in update]
    messages = update["messages"]
    if node == "agent":
        return [event("tool.call", id=c["id"], name=c["name"], args=c["args"]) for c in messages[-1].tool_calls]
    return [event("tool.result", id=m.tool_call_id, name=m.name, content=m.text, status=m.status) for m in messages]


def to_events(mode: str, chunk) -> list[dict]:
    """The events for one item of `Engine.send` and its siblings."""
    match mode:
        case "messages":
            message, meta = chunk
            return [event("text.delta", text=message.text)] if meta.get("langgraph_node") == "agent" and message.text else []
        case "updates":
            return [e for node, update in chunk.items() for e in _update(node, update)]
        case "custom":
            return [event(chunk["event"], **{k: v for k, v in chunk.items() if k != "event"})]
    return []


def message_json(message: BaseMessage) -> dict:
    if isinstance(message, HumanMessage):
        return {"role": "user", "text": message.text}
    if isinstance(message, AIMessage):
        calls = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in message.tool_calls]
        return {"role": "assistant", "text": message.text, "tool_calls": calls}
    # A Session holds nothing but these three kinds.
    return {"role": "tool", "id": message.tool_call_id, "name": message.name, "content": message.text, "status": message.status}
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_wire.py
```

Expected: `12 passed`。

---

## Task 4: `server.py` 骨架与只读接口

**Files:**

- Create: `src/lgagent/server.py`
- Create: `tests/http_helpers.py`
- Create: `tests/test_server.py`

**Interfaces:**

- Consumes: `Engine.messages / pending_form / interrupted / subagent_messages`、`wire.message_json`。
- Produces（`lgagent.server`）：
  - `create_app(engine: Engine) -> Starlette`。
  - `_REFUSALS: dict[type[Exception], tuple[int, str | None]]`：调用方的错误到（状态码，固定文字）的表，`None` 表示异常自己的文字可以直接给。本任务有 `InvalidUserId`、`InvalidSessionId`、`WrongUser`，后面的任务往里加。
  - `_guarded(handler)`：从 `X-User-Id` 取用户（缺失 401），调用 `handler(request, user_id)`，把 `_REFUSALS` 里的异常变成 `{"error": ...}`。
- Produces（`tests/http_helpers.py`）：`serving(db, model, user="alice", **engine_args)`，异步上下文管理器，给出 `(http, engine)`，`http` 是走 ASGI 传输的 `httpx.AsyncClient`，默认带 `X-User-Id`；`frames(response)` 把已结束的 SSE 响应解析成事件列表。
- 路由：`GET /health`（不要用户）、`GET /sessions/{session_id}/messages`（`{"messages", "form", "interrupted"}`）、`GET /sessions/{session_id}/subagents/{subagent_id}/messages`。

**Checks:**

- `uv run pytest -q tests/test_server.py`

- [ ] **Step 1: 写失败的测试**

`tests/http_helpers.py`（新文件）：

````python
import json
from contextlib import asynccontextmanager

import httpx

from lgagent.engine import Engine
from lgagent.server import create_app


@asynccontextmanager
async def serving(db, model, user="alice", **engine_args):
    """An HTTP client for an app over a real Engine, and that Engine; requests carry `user` unless a test says otherwise."""
    async with Engine.open(db, model, **engine_args) as engine:
        app = create_app(engine)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-User-Id": user}) as http:
            yield http, engine


def frames(response) -> list[dict]:
    """The events of a finished SSE response."""
    return [json.loads(line.removeprefix("data:")) for line in response.text.splitlines() if line.startswith("data:")]
````

`tests/test_server.py`（新文件）：

````python
import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from http_helpers import serving

FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def drain(stream):
    return [item async for item in stream]


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def test_health_needs_no_user(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/health", headers={"X-User-Id": ""})
        assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_a_request_without_a_user_is_refused(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions/s1/messages", headers={"X-User-Id": ""})
        assert (response.status_code, response.json()) == (401, {"error": "X-User-Id is required"})


@pytest.mark.parametrize(
    "user, session, error",
    [("a/b", "s1", "invalid user id"), ("alice", "s1:c1", "invalid session id")],
)
async def test_malformed_ids_are_refused(db, user, session, error):
    async with serving(db, hello()) as (http, _):
        response = await http.get(f"/sessions/{session}/messages", headers={"X-User-Id": user})
        assert (response.status_code, response.json()) == (400, {"error": error})


async def test_the_history_of_a_session(db):
    async with serving(db, hello()) as (http, engine):
        await drain(engine.send("s1", "hi", user_id="alice"))
        response = await http.get("/sessions/s1/messages")
        assert response.status_code == 200
        assert response.json() == {
            "messages": [
                {"role": "user", "text": "hi"},
                {"role": "assistant", "text": "hello", "tool_calls": []},
            ],
            "form": None,
            "interrupted": False,
        }


async def test_a_session_nobody_used_has_an_empty_history(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.get("/sessions/nope/messages")).json() == {"messages": [], "form": None, "interrupted": False}


async def test_another_user_gets_not_found_and_learns_nothing(db):
    async with serving(db, hello()) as (http, engine):
        await drain(engine.send("s1", "secret", user_id="alice"))
        response = await http.get("/sessions/s1/messages", headers={"X-User-Id": "bob"})
        assert (response.status_code, response.json()) == (404, {"error": "not found"})
        assert "secret" not in response.text


async def test_the_history_carries_the_pending_form(db):
    model = FakeModel(respond=lambda m: calls(("f1", "AskForm", FORM_ARGS)))
    async with serving(db, model) as (http, engine):
        await drain(engine.send("s1", "go", user_id="alice"))
        form = (await http.get("/sessions/s1/messages")).json()["form"]
        assert form == {"form_id": "f1", "fields": [{"key": "city", "type": "string", "label": "City", "options": [], "custom": False}]}


async def test_the_history_of_a_subagent(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("done")
        return calls(("c1", "Task", {"description": "x", "prompt": "p"}))

    async with serving(db, FakeModel(respond=respond)) as (http, engine):
        await drain(engine.send("s1", "go", user_id="alice"))
        response = await http.get("/sessions/s1/subagents/c1/messages")
        assert [m["text"] for m in response.json()["messages"]] == ["p", "sub done"]
        assert (await http.get("/sessions/s1/subagents/c1/messages", headers={"X-User-Id": "bob"})).status_code == 404
````

Expected: 覆盖：health 不要用户、缺头 401、id 不合法 400、历史内容与形状、别的用户 404 且不泄漏内容、历史里带着待答 Form、Subagent 历史。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_server.py
```

Expected: 收集阶段失败，`ModuleNotFoundError: No module named 'lgagent.server'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`（新文件）：

````python
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .engine import Engine, InvalidSessionId, InvalidUserId, WrongUser
from .wire import message_json

# What a caller is told about a mistake of theirs; `None` means the exception's own text is safe to show.
# A WrongUser looks like a missing Session, so a stranger learns nothing about it.
_REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
    InvalidUserId: (400, "invalid user id"),
    InvalidSessionId: (400, "invalid session id"),
    WrongUser: (404, "not found"),
}


def _error(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


def _refuse(err: Exception) -> Response:
    status, message = _REFUSALS[type(err)]
    return _error(status, message or str(err))


def _guarded(handler):
    """Gives `handler` the caller's user id, and turns the caller's mistakes into error responses."""

    async def wrapper(request: Request) -> Response:
        user_id = request.headers.get("x-user-id")
        if not user_id:
            return _error(401, "X-User-Id is required")
        try:
            return await handler(request, user_id)
        except tuple(_REFUSALS) as err:
            return _refuse(err)

    return wrapper


def create_app(engine: Engine) -> Starlette:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does."""

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @_guarded
    async def history(request: Request, user_id: str) -> Response:
        session_id = request.path_params["session_id"]
        messages = await engine.messages(session_id, user_id=user_id)
        return JSONResponse(
            {
                "messages": [message_json(m) for m in messages],
                "form": await engine.pending_form(session_id, user_id=user_id),
                "interrupted": await engine.interrupted(session_id, user_id=user_id),
            }
        )

    @_guarded
    async def subagent_history(request: Request, user_id: str) -> Response:
        params = request.path_params
        messages = await engine.subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
        return JSONResponse({"messages": [message_json(m) for m in messages]})

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/sessions/{session_id}/messages", history, methods=["GET"]),
            Route("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, methods=["GET"]),
        ]
    )
````

说明：`GET` 和（下个任务的）`POST` 共用 `/sessions/{session_id}/messages` 这个路径，Starlette 按方法分别匹配，写成两条 `Route`。

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_server.py
```

Expected: `9 passed`。

---

## Task 5: SSE 接口

**Files:**

- Modify: `src/lgagent/server.py`
- Modify: `tests/test_server.py`

**Interfaces:**

- Consumes: `Engine.send / resume / reply / cancel / subscribe`（都是异步生成器，调用方的错误在第一次取值时才抛出）、`wire.to_events / done / failed`。
- Produces：
  - `BadRequest(Exception)`，`_REFUSALS` 增加 `SessionBusy`/`FormPending`/`NoPendingForm`/`NothingToResume`（409）、`InvalidAnswer`/`BadRequest`（400，用异常自己的文字）。
  - `_object(request, *, optional=False) -> dict`：读 JSON 对象；`optional=True` 时空请求体当作 `{}`。
  - `_events(source)`：把引擎项变成事件，最后补 `run.done`；`_REFUSALS` 里的异常原样抛出，其余异常变成 `run.error` 并结束。
  - `_sse(source) -> Response`：先取第一个事件——调用方的错误会在这里抛出，被 `_guarded` 变成普通状态码——然后用 `EventSourceResponse` 流式输出。
  - 路由：`POST /sessions/{id}/messages`（`{"text"}`）、`POST .../resume`、`POST .../form/reply`（`{"answer": {...}}`）、`POST .../form/cancel`（`{"message"}` 可省略）、`GET .../events`。

**Checks:**

- `uv run pytest -q tests/test_server.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_server.py`，并在文件顶部加 `import asyncio`，把 `from http_helpers import serving` 改成 `from http_helpers import frames, serving`：

`tests/test_server.py`：

````diff
@@ -1,8 +1,10 @@
+import asyncio
+
 import pytest
 from langchain_core.messages import ToolMessage

 from fakes import FakeModel, ai, calls, is_subagent
-from http_helpers import serving
+from http_helpers import frames, serving

 FORM_ARGS = {"fields": [{"key": "city", "type": "string", "label": "City"}]}

@@ -91,3 +93,179 @@ async def test_the_history_of_a_subagent(db):
         response = await http.get("/sessions/s1/subagents/c1/messages")
         assert [m["text"] for m in response.json()["messages"]] == ["p", "sub done"]
         assert (await http.get("/sessions/s1/subagents/c1/messages", headers={"X-User-Id": "bob"})).status_code == 404
+
+
+def types(response):
+    return [e["type"] for e in frames(response)]
+
+
+def form_model(answers=None):
+    def respond(messages):
+        if isinstance(messages[-1], ToolMessage):
+            (answers if answers is not None else []).append((messages[-1].status, messages[-1].content))
+            return ai("thanks")
+        return calls(("f1", "AskForm", FORM_ARGS))
+
+    return FakeModel(respond=respond)
+
+
+async def test_a_message_streams_the_run_and_ends_it(db):
+    async with serving(db, hello()) as (http, _):
+        response = await http.post("/sessions/s1/messages", json={"text": "hi"})
+        assert response.status_code == 200
+        assert response.headers["content-type"].startswith("text/event-stream")
+        assert frames(response) == [
+            {"type": "text.delta", "data": {"text": "hello"}},
+            {"type": "run.done", "data": {}},
+        ]
+
+
+async def test_a_tool_run_streams_the_call_the_result_and_the_answer(db):
+    def respond(messages):
+        if isinstance(messages[-1], ToolMessage):
+            return ai(f"sum={messages[-1].content}")
+        return calls(("c1", "add", {"a": 2, "b": 3}))
+
+    async with serving(db, FakeModel(respond=respond)) as (http, _):
+        response = await http.post("/sessions/s1/messages", json={"text": "2+3?"})
+        assert frames(response) == [
+            {"type": "tool.call", "data": {"id": "c1", "name": "add", "args": {"a": 2, "b": 3}}},
+            {"type": "tool.result", "data": {"id": "c1", "name": "add", "content": "5", "status": "success"}},
+            {"type": "text.delta", "data": {"text": "sum=5"}},
+            {"type": "run.done", "data": {}},
+        ]
+
+
+async def test_a_form_pauses_the_run_and_a_reply_continues_it(db):
+    answers = []
+    async with serving(db, form_model(answers)) as (http, _):
+        first = frames(await http.post("/sessions/s1/messages", json={"text": "go"}))
+        assert [e["type"] for e in first] == ["tool.call", "form.requested", "run.done"]
+        assert first[1]["data"]["form_id"] == "f1"
+        second = await http.post("/sessions/s1/form/reply", json={"answer": {"city": "Paris"}})
+        assert types(second) == ["tool.result", "text.delta", "run.done"]
+        assert answers == [("success", '{"city": "Paris"}')]
+        assert (await http.get("/sessions/s1/messages")).json()["form"] is None
+
+
+async def test_a_form_can_be_cancelled(db):
+    answers = []
+    async with serving(db, form_model(answers)) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        response = await http.post("/sessions/s1/form/cancel", json={"message": "no thanks"})
+        assert types(response) == ["tool.result", "text.delta", "run.done"]
+        assert answers == [("error", "User cancelled this question: no thanks")]
+
+
+async def test_a_form_can_be_cancelled_without_a_body(db):
+    answers = []
+    async with serving(db, form_model(answers)) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        assert (await http.post("/sessions/s1/form/cancel")).status_code == 200
+        assert answers == [("error", "User cancelled this question: User cancelled this question")]
+
+
+@pytest.mark.parametrize(
+    "request_body",
+    [{"content": b"not json"}, {"json": []}, {"json": {}}, {"json": {"text": "  "}}, {"json": {"text": 5}}],
+)
+async def test_a_bad_message_body_is_refused(db, request_body):
+    async with serving(db, hello()) as (http, _):
+        response = await http.post("/sessions/s1/messages", **request_body)
+        assert response.status_code == 400 and "error" in response.json()
+
+
+@pytest.mark.parametrize("request_body", [{"json": {}}, {"json": {"answer": []}}, {"content": b"["}])
+async def test_a_bad_reply_body_is_refused(db, request_body):
+    async with serving(db, form_model()) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        assert (await http.post("/sessions/s1/form/reply", **request_body)).status_code == 400
+
+
+async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stays(db):
+    async with serving(db, form_model()) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        response = await http.post("/sessions/s1/form/reply", json={"answer": {"city": 5}})
+        assert response.status_code == 400 and "city" in response.json()["error"]
+        assert (await http.get("/sessions/s1/messages")).json()["form"]["form_id"] == "f1"
+
+
+@pytest.mark.parametrize(
+    "path, body, error",
+    [
+        ("/sessions/s1/messages", {"text": "again"}, "a form is waiting for an answer"),
+        ("/sessions/s2/form/reply", {"answer": {}}, "no form is waiting for an answer"),
+        ("/sessions/s2/form/cancel", {}, "no form is waiting for an answer"),
+        ("/sessions/s2/resume", None, "nothing to resume"),
+    ],
+)
+async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, error):
+    async with serving(db, form_model()) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        response = await http.post(path, json=body)
+        assert (response.status_code, response.json()) == (409, {"error": error})
+
+
+async def test_another_user_cannot_use_a_session(db):
+    async with serving(db, form_model()) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "go"})
+        bob = {"X-User-Id": "bob"}
+        for path, body in [("/sessions/s1/messages", {"text": "x"}), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
+            response = await http.post(path, json=body, headers=bob)
+            assert (response.status_code, response.json()) == (404, {"error": "not found"})
+        assert (await http.get("/sessions/s1/events", headers=bob)).status_code == 404
+
+
+async def test_a_session_has_one_run_at_a_time(db):
+    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
+        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
+        await asyncio.sleep(0.2)
+        response = await http.post("/sessions/s1/messages", json={"text": "b"})
+        assert (response.status_code, response.json()) == (409, {"error": "the session is busy"})
+        assert types(await first) == ["text.delta", "run.done"]
+
+
+async def test_a_second_client_can_follow_a_run_from_its_start(db):
+    async with serving(db, FakeModel(respond=lambda m: ai("slow"), agent_delay=0.5)) as (http, _):
+        first = asyncio.create_task(http.post("/sessions/s1/messages", json={"text": "a"}))
+        await asyncio.sleep(0.2)
+        follower = await http.get("/sessions/s1/events")
+        assert frames(follower) == frames(await first)
+        assert types(follower) == ["text.delta", "run.done"]
+
+
+async def test_following_a_session_without_a_run_just_ends(db):
+    async with serving(db, hello()) as (http, _):
+        assert frames(await http.get("/sessions/s1/events")) == [{"type": "run.done", "data": {}}]
+
+
+async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
+    def respond(messages):
+        raise RuntimeError("TOPSECRET")
+
+    async with serving(db, FakeModel(respond=respond)) as (http, _):
+        response = await http.post("/sessions/s1/messages", json={"text": "go"})
+        assert response.status_code == 200
+        assert frames(response) == [{"type": "run.error", "data": {"error": "RuntimeError"}}]
+        assert "TOPSECRET" not in response.text
+
+
+async def test_an_interrupted_run_is_reported_and_can_be_resumed(db):
+    def respond(messages):
+        if is_subagent(messages):
+            return ai("sub done")
+        if isinstance(messages[-1], ToolMessage):
+            return ai("all done")
+        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))
+
+    async with serving(db, FakeModel(respond=respond, subagent_delay=5)) as (_, engine):
+        stream = engine.send("s1", "go", user_id="alice")
+        async for mode, chunk in stream:
+            if mode == "custom" and chunk["event"] == "task.started":
+                break
+        await stream.aclose()
+    async with serving(db, FakeModel(respond=respond)) as (http, _):
+        assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is True
+        response = await http.post("/sessions/s1/resume")
+        assert types(response)[-2:] == ["text.delta", "run.done"]
+        assert (await http.get("/sessions/s1/messages")).json()["interrupted"] is False
\ No newline at end of file
````

Expected: 覆盖：事件序列（纯文本、工具调用、Form 暂停与回答、取消）、请求体不合法、答案与 Form 不符且 Form 保留、四种 409、别的用户 404、一个 Session 同时只有一个 Run（真正并发的两个请求）、第二个客户端从头接上进行中的 Run、没有 Run 时只有 `run.done`、失败的 Run 以 `run.error` 结束且不泄漏消息、被打断的 Run 可以 `resume`。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_server.py
```

Expected: `24 failed, 9 passed`（新的 24 条都失败，路由不存在）。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`：

````diff
@@ -1,10 +1,18 @@
+import json
+
+from sse_starlette import EventSourceResponse
 from starlette.applications import Starlette
 from starlette.requests import Request
 from starlette.responses import JSONResponse, Response
 from starlette.routing import Route

-from .engine import Engine, InvalidSessionId, InvalidUserId, WrongUser
-from .wire import message_json
+from .engine import Engine, FormPending, InvalidSessionId, InvalidUserId, NoPendingForm, NothingToResume, SessionBusy, WrongUser
+from .forms import InvalidAnswer
+from .wire import done, failed, message_json, to_events
+
+class BadRequest(Exception):
+    pass
+

 # What a caller is told about a mistake of theirs; `None` means the exception's own text is safe to show.
 # A WrongUser looks like a missing Session, so a stranger learns nothing about it.
@@ -12,6 +20,12 @@ _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
     InvalidUserId: (400, "invalid user id"),
     InvalidSessionId: (400, "invalid session id"),
     WrongUser: (404, "not found"),
+    SessionBusy: (409, "the session is busy"),
+    FormPending: (409, "a form is waiting for an answer"),
+    NoPendingForm: (409, "no form is waiting for an answer"),
+    NothingToResume: (409, "nothing to resume"),
+    InvalidAnswer: (400, None),
+    BadRequest: (400, None),
 }


@@ -24,6 +38,45 @@ def _refuse(err: Exception) -> Response:
     return _error(status, message or str(err))


+async def _object(request: Request, *, optional: bool = False) -> dict:
+    raw = await request.body()
+    if optional and not raw:
+        return {}
+    try:
+        body = json.loads(raw)
+    except ValueError:
+        body = None
+    if not isinstance(body, dict):
+        raise BadRequest("the body must be a JSON object")
+    return body
+
+
+async def _events(source):
+    try:
+        async for mode, chunk in source:
+            for event in to_events(mode, chunk):
+                yield event
+    except tuple(_REFUSALS):
+        raise
+    except Exception as err:
+        yield failed(err)
+        return
+    yield done()
+
+
+async def _sse(source) -> Response:
+    """Streams a Run. A refusal ends it as an ordinary error response, because it comes before the first event; any other failure comes as the last event."""
+    events = _events(source)
+    first = await anext(events)
+
+    async def frames():
+        yield {"data": json.dumps(first)}
+        async for event in events:
+            yield {"data": json.dumps(event)}
+
+    return EventSourceResponse(frames())
+
+
 def _guarded(handler):
     """Gives `handler` the caller's user id, and turns the caller's mistakes into error responses."""

@@ -63,10 +116,44 @@ def create_app(engine: Engine) -> Starlette:
         messages = await engine.subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
         return JSONResponse({"messages": [message_json(m) for m in messages]})

+    @_guarded
+    async def send(request: Request, user_id: str) -> Response:
+        text = (await _object(request)).get("text")
+        if not isinstance(text, str) or not text.strip():
+            raise BadRequest("text must be a non-empty string")
+        return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id))
+
+    @_guarded
+    async def resume(request: Request, user_id: str) -> Response:
+        return await _sse(engine.resume(request.path_params["session_id"], user_id=user_id))
+
+    @_guarded
+    async def reply(request: Request, user_id: str) -> Response:
+        answer = (await _object(request)).get("answer")
+        if not isinstance(answer, dict):
+            raise BadRequest("answer must be a JSON object")
+        return await _sse(engine.reply(request.path_params["session_id"], answer, user_id=user_id))
+
+    @_guarded
+    async def cancel_form(request: Request, user_id: str) -> Response:
+        message = (await _object(request, optional=True)).get("message")
+        if message is not None and not isinstance(message, str):
+            raise BadRequest("message must be a string")
+        return await _sse(engine.cancel(request.path_params["session_id"], message, user_id=user_id))
+
+    @_guarded
+    async def follow(request: Request, user_id: str) -> Response:
+        return await _sse(engine.subscribe(request.path_params["session_id"], user_id=user_id))
+
     return Starlette(
         routes=[
             Route("/health", health),
             Route("/sessions/{session_id}/messages", history, methods=["GET"]),
+            Route("/sessions/{session_id}/messages", send, methods=["POST"]),
+            Route("/sessions/{session_id}/resume", resume, methods=["POST"]),
+            Route("/sessions/{session_id}/form/reply", reply, methods=["POST"]),
+            Route("/sessions/{session_id}/form/cancel", cancel_form, methods=["POST"]),
+            Route("/sessions/{session_id}/events", follow, methods=["GET"]),
             Route("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, methods=["GET"]),
         ]
     )
````

说明：

- 流只在 `_sse` 里取第一个事件的那一刻决定"是错误还是流"。`Engine.send` 的调用方错误（忙、有待答 Form……）是在 Run 任务里抛出、再经 `follow()` 传给订阅者的，所以第一次取值就能拿到。
- 客户端断开时 `EventSourceResponse` 取消它的生成器，Run 在自己的任务里继续跑，这与 Engine 现有的设计一致。真实 socket 上的验证在 Task 7。
- `sse-starlette` 自带 15 秒一次的心跳注释帧。

- [ ] **Step 4: 运行测试（并确认不受时序影响）**

```powershell
uv run pytest -q tests/test_server.py
1..3 | ForEach-Object { uv run pytest -q tests/test_server.py | Select-Object -Last 1 }
```

Expected: `33 passed`，连续 3 次稳定（有两条用例依赖 0.2 秒和 0.5 秒的间隔）。

---

## Task 6: MCP 接口与 OAuth 自动回调

**Files:**

- Modify: `src/lgagent/server.py`
- Create: `tests/test_server_mcp.py`

**Interfaces:**

- Consumes: `Engine.mcp_status / mcp_authorize / mcp_complete / mcp_cancel / mcp_complete_callback`（Task 2）、`McpStatus`（数据类）、`UnknownServer`、`AuthFailed`。
- Produces：
  - `_REFUSALS` 增加 `UnknownServer`（404 `no such OAuth server`）、`AuthFailed`（400，文字是我们自己的）。
  - `_refuse` 改成按继承关系查表（`isinstance`），不再用 `type(err)` 精确匹配，免得将来的子类异常变成 `KeyError`。
  - `_page(status, text)`：回调页，文字做 HTML 转义。
  - 路由：`GET /mcp`、`POST /mcp/{name}/authorize`（`{"url": 地址或 null}`）、`POST /mcp/{name}/authorize/complete`（`{"callback_url"}`，204）、`DELETE /mcp/{name}/authorize`（204）、`GET /oauth/callback`（不要用户头）。

**Checks:**

- `uv run pytest -q tests/test_server_mcp.py tests/test_server.py`

- [ ] **Step 1: 写失败的测试**

`tests/test_server_mcp.py`（新文件）：

````python
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from fakes import FakeModel, ai
from http_helpers import serving
from oauth_helpers import approve

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "agent-data" / "global"
    folder.mkdir(parents=True)
    return tmp_path / "agent-data"


def write_servers(root, servers):
    (root / "global" / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")


def demo(url):
    return {"demo": {"transport": "streamable_http", "url": url, "oauth": True}}


def serve(db, root):
    return serving(db, FakeModel(respond=lambda m: ai("x")), root=root)


def callback_path(location):
    return f"/oauth/callback?{urlsplit(location).query}"


async def start(http, headers=None):
    return (await http.post("/mcp/demo/authorize", headers=headers)).json()["url"]


async def statuses(http, headers=None):
    return {s["name"]: s["status"] for s in (await http.get("/mcp", headers=headers)).json()["servers"]}


async def test_the_servers_a_user_can_use_are_listed_with_their_status(db, root, oauth_url):
    write_servers(root, {**demo(oauth_url), "plain": {"transport": "streamable_http", "url": oauth_url}})
    async with serve(db, root) as (http, _):
        assert (await http.get("/mcp")).json() == {
            "servers": [
                {"name": "demo", "personal": False, "oauth": True, "status": "needs_auth"},
                {"name": "plain", "personal": False, "oauth": False, "status": "idle"},
            ]
        }


async def test_the_browser_coming_back_on_its_own_completes_the_authorization(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        # The browser carries no user header: the state in the URL is what ties it to the authorization.
        page = await http.get(callback_path(location), headers={"X-User-Id": ""})
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert await statuses(http) == {"demo": "connected"}
        assert await statuses(http, BOB) == {"demo": "needs_auth"}


async def test_a_pasted_callback_url_completes_it_too(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location})
        assert response.status_code == 204
        assert await statuses(http) == {"demo": "connected"}


async def test_a_callback_nobody_waits_for_gets_a_failure_page(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        page = await http.get("/oauth/callback?code=x&state=nope")
        assert page.status_code == 400 and "no authorization in progress" in page.text


async def test_a_refusal_shows_only_a_standard_error_code_and_never_the_query(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        state = parse_qs(urlsplit(await start(http)).query)["state"][0]
        page = await http.get(f"/oauth/callback?error=access_denied&state={state}")
        assert page.status_code == 400 and "the server refused: access_denied" in page.text
        state = parse_qs(urlsplit(await start(http)).query)["state"][0]
        page = await http.get(f"/oauth/callback?error=%3Cscript%3Ealert(1)%3C/script%3E&state={state}")
        assert "<script>" not in page.text and "the server refused the authorization" in page.text


async def test_a_pasted_callback_cannot_be_used_by_another_user(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location}, headers=BOB)
        assert (response.status_code, response.json()) == (400, {"error": "no authorization in progress"})
        assert await statuses(http) == {"demo": "needs_auth"}


async def test_an_authorization_can_be_cancelled(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        assert (await http.delete("/mcp/demo/authorize")).status_code == 204
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location})
        assert response.status_code == 400


async def test_a_server_that_cannot_be_authorized_is_not_found(db, root, oauth_url):
    write_servers(root, {"plain": {"transport": "streamable_http", "url": oauth_url}})
    async with serve(db, root) as (http, _):
        for name in ("plain", "nope"):
            response = await http.post(f"/mcp/{name}/authorize")
            assert (response.status_code, response.json()) == (404, {"error": "no such OAuth server"})


@pytest.mark.parametrize("body", [{"content": b"x"}, {"json": {}}, {"json": {"callback_url": 5}}])
async def test_a_bad_complete_body_is_refused(db, root, oauth_url, body):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        assert (await http.post("/mcp/demo/authorize/complete", **body)).status_code == 400


async def test_the_mcp_routes_need_a_valid_user(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        assert (await http.get("/mcp", headers={"X-User-Id": ""})).status_code == 401
        assert (await http.post("/mcp/demo/authorize", headers={"X-User-Id": "a/b"})).status_code == 400
````

Expected: 用真实的本地 OAuth 服务器走完整流程。关键用例：浏览器不带用户头回到 `/oauth/callback` 就完成授权且只影响发起的那个用户；粘贴的回调地址不能被别的用户用；服务端的 `error` 只回显 RFC 6749 的标准码，其他（包括 `<script>`）只显示固定文字；`state` 不存在得到失败页。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_server_mcp.py
```

Expected: `12 failed`（路由不存在）。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`：

````diff
@@ -1,13 +1,17 @@
+import html
 import json
+from dataclasses import asdict

 from sse_starlette import EventSourceResponse
 from starlette.applications import Starlette
 from starlette.requests import Request
-from starlette.responses import JSONResponse, Response
+from starlette.responses import HTMLResponse, JSONResponse, Response
 from starlette.routing import Route

+from .catalog import UnknownServer
 from .engine import Engine, FormPending, InvalidSessionId, InvalidUserId, NoPendingForm, NothingToResume, SessionBusy, WrongUser
 from .forms import InvalidAnswer
+from .mcp_oauth import AuthFailed
 from .wire import done, failed, message_json, to_events

 class BadRequest(Exception):
@@ -26,6 +30,8 @@ _REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
     NothingToResume: (409, "nothing to resume"),
     InvalidAnswer: (400, None),
     BadRequest: (400, None),
+    UnknownServer: (404, "no such OAuth server"),
+    AuthFailed: (400, None),  # its text is ours, never the server's
 }


@@ -34,7 +40,7 @@ def _error(status: int, message: str) -> Response:


 def _refuse(err: Exception) -> Response:
-    status, message = _REFUSALS[type(err)]
+    status, message = next(v for k, v in _REFUSALS.items() if isinstance(err, k))
     return _error(status, message or str(err))


@@ -77,6 +83,10 @@ async def _sse(source) -> Response:
     return EventSourceResponse(frames())


+def _page(status: int, text: str) -> Response:
+    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>lgagent</title><p>{html.escape(text)}</p>", status_code=status)
+
+
 def _guarded(handler):
     """Gives `handler` the caller's user id, and turns the caller's mistakes into error responses."""

@@ -145,6 +155,35 @@ def create_app(engine: Engine) -> Starlette:
     async def follow(request: Request, user_id: str) -> Response:
         return await _sse(engine.subscribe(request.path_params["session_id"], user_id=user_id))

+    @_guarded
+    async def mcp_list(request: Request, user_id: str) -> Response:
+        return JSONResponse({"servers": [asdict(s) for s in await engine.mcp_status(user_id)]})
+
+    @_guarded
+    async def authorize(request: Request, user_id: str) -> Response:
+        return JSONResponse({"url": await engine.mcp_authorize(user_id, request.path_params["name"])})
+
+    @_guarded
+    async def complete(request: Request, user_id: str) -> Response:
+        callback_url = (await _object(request)).get("callback_url")
+        if not isinstance(callback_url, str) or not callback_url:
+            raise BadRequest("callback_url must be a non-empty string")
+        await engine.mcp_complete(user_id, request.path_params["name"], callback_url)
+        return Response(status_code=204)
+
+    @_guarded
+    async def cancel_authorization(request: Request, user_id: str) -> Response:
+        await engine.mcp_cancel(user_id, request.path_params["name"])
+        return Response(status_code=204)
+
+    async def oauth_callback(request: Request) -> Response:
+        # The browser comes back here with no user header; the one-time `state` in the URL says whose authorization this is.
+        try:
+            await engine.mcp_complete_callback(str(request.url))
+        except AuthFailed as err:
+            return _page(400, f"Authorization failed: {err}")
+        return _page(200, "Authorization complete. You can close this page.")
+
     return Starlette(
         routes=[
             Route("/health", health),
@@ -154,6 +193,11 @@ def create_app(engine: Engine) -> Starlette:
             Route("/sessions/{session_id}/form/reply", reply, methods=["POST"]),
             Route("/sessions/{session_id}/form/cancel", cancel_form, methods=["POST"]),
             Route("/sessions/{session_id}/events", follow, methods=["GET"]),
+            Route("/mcp", mcp_list, methods=["GET"]),
+            Route("/mcp/{name}/authorize", authorize, methods=["POST"]),
+            Route("/mcp/{name}/authorize", cancel_authorization, methods=["DELETE"]),
+            Route("/mcp/{name}/authorize/complete", complete, methods=["POST"]),
+            Route("/oauth/callback", oauth_callback, methods=["GET"]),
             Route("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, methods=["GET"]),
         ]
     )
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_server_mcp.py tests/test_server.py
```

Expected: `45 passed`。

---

## Task 7: `lgagent serve`、依赖、文档与真实回归

**Files:**

- Modify: `src/lgagent/server.py`
- Modify: `src/lgagent/cli.py`
- Modify: `pyproject.toml`、`uv.lock`
- Modify: `README.md`、`.scratch/langgraph-engine/TODO.md`
- Test: `tests/test_serve.py`

**Interfaces:**

- Consumes: `create_app`、`Engine.open(..., oauth_redirect_uri=)`、`cli.DB_PATH`/`cli.ROOT`（与 CLI 用同一个数据库和根目录）、`make_model()`。
- Produces（`lgagent.server`）：
  - `parse_args(argv) -> Namespace`：`--host`（默认 `127.0.0.1`）、`--port`（默认 8000）、`--public-url`（默认取 `$LG_PUBLIC_URL`，再默认 `http://127.0.0.1:<port>`，去掉末尾的 `/`）。
  - `Server(uvicorn.Server)`：覆盖 `handle_exit`，停止信号只设 `should_exit`，第二次信号才 `force_exit`。
  - `serve(args)`：`Engine.open(DB_PATH, make_model(), root=ROOT, oauth_redirect_uri=f"{public_url}/oauth/callback")`，然后 `Server(config).serve()`，`timeout_graceful_shutdown=5`。
  - `run(argv)`：配日志，`asyncio.run(serve(parse_args(argv)))`。
- `_object` 补一条 `shortcut:` 注释：整体读请求体、不限大小，由前面的网关限制，直接对外时要在这里加上限。
- `cli.run()`：`sys.argv[1:2] == ["serve"]` 时分发到 `server.run(sys.argv[2:])`，延迟导入；带 `shortcut:` 注释说明 Session 不能叫 `serve`。
- 依赖：`starlette>=1.0`、`uvicorn>=0.40`、`sse-starlette>=3.0` 直接写进 `pyproject.toml`（锁文件里原本就有，只是变成直接依赖）。

**Checks:**

- `uv run pytest -q tests/test_serve.py tests/test_server.py tests/test_server_mcp.py`
- 全量 `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

`tests/test_serve.py`（新文件）：

````python
import asyncio
import signal
import sys

import httpx
import pytest
import uvicorn
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent import cli
from lgagent.engine import Engine
from lgagent.server import Server, create_app, parse_args


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def test_serve_listens_on_loopback_by_default_and_derives_its_public_url(monkeypatch):
    monkeypatch.delenv("LG_PUBLIC_URL", raising=False)
    args = parse_args([])
    assert (args.host, args.port, args.public_url) == ("127.0.0.1", 8000, "http://127.0.0.1:8000")
    assert parse_args(["--port", "9000"]).public_url == "http://127.0.0.1:9000"


def test_the_public_url_comes_from_the_flag_then_the_environment(monkeypatch):
    monkeypatch.setenv("LG_PUBLIC_URL", "https://env.example/")
    assert parse_args([]).public_url == "https://env.example"
    assert parse_args(["--public-url", "https://flag.example//"]).public_url == "https://flag.example"


def test_the_serve_subcommand_is_dispatched(monkeypatch):
    seen = []
    monkeypatch.setattr("lgagent.server.run", seen.append)
    monkeypatch.setattr(sys, "argv", ["lgagent", "serve", "--port", "9"])
    cli.run()
    assert seen == [["--port", "9"]]


def test_a_stop_signal_stops_the_server_and_a_second_one_forces_it():
    server = Server(uvicorn.Config(lambda *a: None))
    server.handle_exit(signal.SIGINT, None)
    assert server.should_exit and not server.force_exit
    server.handle_exit(signal.SIGINT, None)
    assert server.force_exit

async def test_a_client_leaving_does_not_stop_the_run(db):
    """Over a real socket, so the stream is incremental and the client can really disconnect."""

    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond, subagent_delay=1.0)) as engine:
        server = uvicorn.Server(uvicorn.Config(create_app(engine), host="127.0.0.1", port=0, log_level="warning"))
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"X-User-Id": "alice"}) as http:
                async with http.stream("POST", "/sessions/s1/messages", json={"text": "go"}) as response:
                    assert response.headers["content-type"].startswith("text/event-stream")
                    lines = []
                    async for line in response.aiter_lines():
                        lines.append(line)
                        if "task.started" in line:
                            break  # leaving while the Subagent is still working
                async with asyncio.timeout(10):
                    while (await http.get("/sessions/s1/messages")).json()["messages"][-1].get("text") != "all done":
                        await asyncio.sleep(0.1)
        finally:
            server.should_exit = True
            await serving
        assert any("task.started" in line for line in lines)
````

Expected: 前三条是参数、环境变量优先级、子命令分发；第四条验证 `handle_exit` 的两次信号语义；最后一条是**真实 socket** 上的用例：流式读到 `task.started` 就断开，Run 仍然跑完，历史里最后一条是 `all done`。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_serve.py
```

Expected: 收集阶段失败，`ImportError: cannot import name 'Server' from 'lgagent.server'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`：

````diff
@@ -1,7 +1,12 @@
+import argparse
+import asyncio
 import html
 import json
+import logging
+import os
 from dataclasses import asdict

+import uvicorn
 from sse_starlette import EventSourceResponse
 from starlette.applications import Starlette
 from starlette.requests import Request
@@ -9,9 +14,11 @@ from starlette.responses import HTMLResponse, JSONResponse, Response
 from starlette.routing import Route

 from .catalog import UnknownServer
+from .cli import DB_PATH, ROOT
 from .engine import Engine, FormPending, InvalidSessionId, InvalidUserId, NoPendingForm, NothingToResume, SessionBusy, WrongUser
 from .forms import InvalidAnswer
 from .mcp_oauth import AuthFailed
+from .models import make_model
 from .wire import done, failed, message_json, to_events

 class BadRequest(Exception):
@@ -45,6 +52,7 @@ def _refuse(err: Exception) -> Response:


 async def _object(request: Request, *, optional: bool = False) -> dict:
+    # shortcut: the whole body is read with no size limit, so the gateway in front must cap it; cap it here if the server is ever exposed directly.
     raw = await request.body()
     if optional and not raw:
         return {}
@@ -201,3 +209,32 @@ def create_app(engine: Engine) -> Starlette:
             Route("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, methods=["GET"]),
         ]
     )
+
+def parse_args(argv: list[str]) -> argparse.Namespace:
+    parser = argparse.ArgumentParser(prog="lgagent serve")
+    parser.add_argument("--host", default="127.0.0.1")
+    parser.add_argument("--port", type=int, default=8000)
+    parser.add_argument("--public-url", help="where browsers reach this server, for the OAuth redirect; default $LG_PUBLIC_URL or http://127.0.0.1:<port>")
+    args = parser.parse_args(argv)
+    args.public_url = (args.public_url or os.environ.get("LG_PUBLIC_URL") or f"http://127.0.0.1:{args.port}").rstrip("/")
+    return args
+
+
+class Server(uvicorn.Server):
+    def handle_exit(self, sig, frame) -> None:
+        # uvicorn's own version remembers the signal and raises it again once it is done, which ends the process
+        # before the Engine has closed its connections and its database, and with a failing exit code.
+        self.force_exit = self.should_exit
+        self.should_exit = True
+
+
+async def serve(args: argparse.Namespace) -> None:
+    async with Engine.open(DB_PATH, make_model(), root=ROOT, oauth_redirect_uri=f"{args.public_url}/oauth/callback") as engine:
+        # Open streams must not hold the shutdown: the Runs behind them go on without a subscriber anyway.
+        config = uvicorn.Config(create_app(engine), host=args.host, port=args.port, timeout_graceful_shutdown=5)
+        await Server(config).serve()
+
+
+def run(argv: list[str]) -> None:
+    logging.basicConfig(level=logging.WARNING)
+    asyncio.run(serve(parse_args(argv)))
````

`src/lgagent/cli.py`：

````diff
@@ -178,5 +178,9 @@ def parse_args(argv: list[str]) -> tuple[str, str]:


 def run() -> None:
+    if sys.argv[1:2] == ["serve"]:  # shortcut: a Session cannot be named "serve" on the command line; give it another name
+        from .server import run as serve
+
+        return serve(sys.argv[2:])
     logging.basicConfig(level=logging.WARNING)
     asyncio.run(main(*parse_args(sys.argv[1:])))
````

`pyproject.toml`：

````diff
@@ -10,6 +10,9 @@ dependencies = [
     "langchain-mcp-adapters>=0.3.2",
     "pyyaml>=6.0.4",
     "mcp>=1.30,<2",
+    "starlette>=1.0",
+    "uvicorn>=0.40",
+    "sse-starlette>=3.0",
 ]

 [project.scripts]
````

然后 `uv sync` 更新锁文件（`uv.lock` 只多出 6 行，是三个依赖出现在 `lgagent` 的依赖列表里）：

```powershell
uv sync
git diff --stat -- uv.lock pyproject.toml
```

Expected: 两个文件各只多出几行。

说明：`Server.handle_exit` 的覆盖是真实回归里发现的。uvicorn 自己的版本会记下收到的信号，停完之后再把它抛一遍，进程立刻被杀（退出码 3），`Engine` 的 `async with` 清理根本不运行；SIGTERM（docker、systemd 发的就是它）也一样。反向验证过：换回 `uvicorn.Server`，退出码是 3，换成 `Server` 是 0。（这个本机上 stdio 子进程两种情况都会退出，因为它们在 stdin 关闭后自己结束；收益是退出码和引擎正常关闭，不是防止子进程泄漏。）

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_serve.py tests/test_server.py tests/test_server_mcp.py
1..3 | ForEach-Object { uv run pytest -q tests/test_serve.py tests/test_server.py tests/test_server_mcp.py | Select-Object -Last 1 }
```

Expected: `50 passed`，连续 3 次稳定。

- [ ] **Step 5: README 与 TODO**

README 加一行启动命令、OAuth 第 2 点补一句、末尾加"HTTP 服务"一节：

`README.md`：

````diff
@@ -7,4 +7,5 @@
 $env:DMXAPI_API_KEY = "..."
 uv run lgagent [session_id] [--user <id>]   # 相同 session_id 会接着上次的对话
+uv run lgagent serve [--host 127.0.0.1] [--port 8000] [--public-url URL]   # HTTP 服务，见下文
 uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
 ```
@@ -58,5 +59,5 @@

 1. `/auth <服务名>`（引擎里是 `mcp_authorize`）打印一个授权地址；用户在浏览器里打开并同意。
-2. 浏览器会被重定向到 `LG_OAUTH_REDIRECT_URI`（默认 `http://127.0.0.1:8765/callback`），那里没有服务在监听，页面打不开是正常的。把此时地址栏里的**完整地址**粘贴回来（引擎里是 `mcp_complete`）。
+2. 浏览器会被重定向到 `LG_OAUTH_REDIRECT_URI`（默认 `http://127.0.0.1:8765/callback`），那里没有服务在监听，页面打不开是正常的。把此时地址栏里的**完整地址**粘贴回来（引擎里是 `mcp_complete`）。HTTP 服务下浏览器会自己回到 `/oauth/callback`，不需要粘贴，见下文。
 3. 凭据（令牌和注册的客户端）按（用户，服务名，服务 URL）存进引擎的 SQLite，其他用户读不到，重启后仍有效，过期会自动刷新。
 4. 没有凭据的服务，Run 里不会去连接，也看不到它的工具；每个这样的 Run 开头会发一条 `mcp.needs_auth` 事件（CLI 会提示 `/auth <服务名>`）。Run 中途凭据失效时，该次工具调用失败（最长等 `tool_timeout`，默认 120 秒）；下一个 Run 开头重连时发现被拒，才清掉凭据并发出 `mcp.needs_auth`。
@@ -66,2 +67,30 @@
 限制：令牌以明文存放在 SQLite 里；没有"撤销授权"，重新授权会覆盖旧凭据；必须能用本地浏览器打开授权地址。

+## HTTP 服务
+
+`uv run lgagent serve` 把 Engine 暴露成 HTTP + SSE（`src/lgagent/server.py`）。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS、不限请求体大小**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。
+
+| 请求 | 作用 |
+|---|---|
+| `GET /health` | 健康检查，不需要用户 |
+| `POST /sessions/{id}/messages` `{"text": "..."}` | 发消息，响应是这个 Run 的 SSE 流 |
+| `POST /sessions/{id}/form/reply` `{"answer": {...}}` | 回答待答 Form，响应是接着跑的 SSE 流 |
+| `POST /sessions/{id}/form/cancel` `{"message": "..."}`（可省略） | 取消待答 Form，响应同上 |
+| `POST /sessions/{id}/resume` | 续跑被打断的 Run，响应同上 |
+| `GET /sessions/{id}/events` | 从头接上正在进行的 Run（断线重连用）；没有 Run 时只有一条 `run.done` |
+| `GET /sessions/{id}/messages` | `{"messages": [...], "form": 待答 Form 或 null, "interrupted": bool}` |
+| `GET /sessions/{id}/subagents/{subagent_id}/messages` | 某个 Subagent 的完整过程 |
+| `GET /mcp` | `{"servers": [{"name", "personal", "oauth", "status"}]}` |
+| `POST /mcp/{name}/authorize` | `{"url": 授权地址或 null}`，null 表示已授权 |
+| `POST /mcp/{name}/authorize/complete` `{"callback_url": "..."}` | 手工粘贴回调地址完成授权，204 |
+| `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
+| `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |
+
+SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args}`、`tool.result {id, name, content, status}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}` 或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。
+
+错误：401 缺 `X-User-Id`；400 id、请求体或答案不合法；404 不是你的 Session（与不存在的响应相同，不透露它存在）或没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。
+
+- 客户端断开不会取消 Run，用 `GET events` 接回；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
+- OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
+- 命令行里不能把 Session 命名为 `serve`。
+
````

TODO 里把 HTTP/SSE 一项换成这次没做的部分：

`.scratch/langgraph-engine/TODO.md`：

````diff
@@ -2,8 +2,8 @@

 Not started, no plan yet.

-- HTTP/SSE transport layer
-- OpenCode event mapping
+- OpenCode event mapping（HTTP 层的事件格式集中在 `src/lgagent/wire.py`，换格式只改它）
+- HTTP：中断 Run、`POST /sessions`、Session 列表与删除、附件（已定设计，见 plans/07-decisions.md）
 - Idempotency keys for resume
 - Session list and metadata
 - 沙箱执行 Skill 里的脚本
````

Expected: README 的接口表、事件表、错误码与 `server.py`、`wire.py` 一致。

- [ ] **Step 6: 全量测试与卫生检查**

```powershell
uv run pytest -q
git add -N .; git diff --check
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
```

Expected: `315 passed, 1 skipped`；`git diff --check` 无输出；BOM 列表是 `[]`。

- [ ] **Step 7: 真实回归（真实 `lgagent serve` + 真实模型 + 本地 OAuth 服务）**

脚本放在仓库之外（`%TEMP%\opencode\`），用完删除。它起一个本地 OAuth 服务和一个 stdio MCP 服务，写进临时目录的 `agent-data/global/mcp.json`，再用 `lgagent.exe serve` 起真实进程，依次验证：纯文本、`mcp.needs_auth` 通知、浏览器**真的**被重定向回 `/oauth/callback`、授权后工具调用、别的用户仍是 `needs_auth`、有打开的流时 Ctrl+Break 关停、重启后状态还在。

````python
import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, r"C:\Users\daneding\projects\langgraph-poc\tests")
from oauth_helpers import run_oauth_server  # noqa: E402
from mcp_helpers import stdio_connection  # noqa: E402

WORK = Path(r"C:\Users\daneding\AppData\Local\Temp\opencode\real6")
shutil.rmtree(WORK, ignore_errors=True)
(WORK / "agent-data" / "global").mkdir(parents=True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def events(text):
    return [json.loads(l.removeprefix("data:")) for l in text.splitlines() if l.startswith("data:")]


def brief(evts):
    out = []
    for e in evts:
        if e["type"] == "text.delta":
            if out and out[-1][0] == "text":
                out[-1] = ("text", out[-1][1] + e["data"]["text"])
            else:
                out.append(("text", e["data"]["text"]))
        else:
            out.append((e["type"], e["data"]))
    return out


async def main():
    port = free_port()
    with run_oauth_server() as oauth_url:
        (WORK / "agent-data" / "global" / "mcp.json").write_text(
            json.dumps({"demo": {"transport": "streamable_http", "url": oauth_url, "oauth": True}, "std": stdio_connection("std")}), encoding="utf-8"
        )
        exe = Path(sys.executable).parent / "lgagent.exe"
        proc = subprocess.Popen(
            [str(exe), "serve", "--port", str(port)],
            cwd=WORK,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        base = f"http://127.0.0.1:{port}"
        alice = {"X-User-Id": "alice"}
        try:
            async with httpx.AsyncClient(base_url=base, headers=alice, timeout=120) as http:
                for _ in range(100):
                    try:
                        if (await http.get("/health")).status_code == 200:
                            break
                    except httpx.HTTPError:
                        await asyncio.sleep(0.2)
                print("1. mcp before:", (await http.get("/mcp")).json())
                r = await http.post("/sessions/s1/messages", json={"text": "Say hello in exactly three words."})
                print("2. plain message:", r.status_code, brief(events(r.text)))
                r = await http.post("/sessions/s2/messages", json={"text": "hi"})
                print("   needs_auth notice present:", any(e["type"] == "mcp.needs_auth" for e in events(r.text)))
                url = (await http.post("/mcp/demo/authorize")).json()["url"]
                async with httpx.AsyncClient(follow_redirects=True) as browser:
                    page = await browser.get(url)
                print("3. browser landed on:", page.url.path, page.status_code, page.text[-60:])
                print("   mcp after:", (await http.get("/mcp")).json())
                print("   bob sees:", (await http.get("/mcp", headers={"X-User-Id": "bob"})).json())
                r = await http.post("/sessions/s3/messages", json={"text": "Call the demo_whoami tool and tell me exactly what it returned."})
                print("4. tool run:", brief(events(r.text)))
                # an open stream while the server is asked to stop
                stream = http.stream("POST", "/sessions/s4/messages", json={"text": "Write a 300 word story about a fox."})
                response = await stream.__aenter__()
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        break
                print("5. stream open, asking the server to stop")
                started = time.monotonic()
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                code = await asyncio.to_thread(proc.wait, 30)
                print(f"   exit code {code} after {time.monotonic() - started:.1f}s")
                left = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match 'mcp_server.py std stdio' }).Count"], capture_output=True, text=True).stdout.strip()
                print("   stdio children left:", left or "0")
            proc2 = subprocess.Popen([str(exe), "serve", "--port", str(port)], cwd=WORK, env={**os.environ, "PYTHONUNBUFFERED": "1"}, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                async with httpx.AsyncClient(base_url=base, headers=alice, timeout=60) as http:
                    for _ in range(100):
                        try:
                            if (await http.get("/health")).status_code == 200:
                                break
                        except httpx.HTTPError:
                            await asyncio.sleep(0.2)
                    body = (await http.get("/sessions/s4/messages")).json()
                    print("6. after restart: s4 interrupted =", body["interrupted"], "| s1 still has", len((await http.get("/sessions/s1/messages")).json()["messages"]), "messages | demo:", (await http.get("/mcp")).json()["servers"][0]["status"])
            finally:
                proc2.kill()
        finally:
            if proc.poll() is None:
                proc.kill()


asyncio.run(main())
````

```powershell
$env:DMXAPI_API_KEY = "..."   # 已设置则跳过
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUNBUFFERED = "1"
uv run python $env:TEMP\opencode\real6_drive.py
```

Expected（模型的具体措辞会不同）：

1. `GET /mcp` 里 `demo` 是 `needs_auth`，`std` 是 `idle`。
2. 纯文本消息：事件是 `mcp.needs_auth {server: demo}`、若干 `text.delta`、`run.done`。
3. 浏览器重定向后落在 `/oauth/callback`，状态 200，页面写着 `Authorization complete`；`GET /mcp` 里 `demo` 变成 `connected`，bob 看到的仍是 `needs_auth`。
4. 工具调用：`tool.call demo_whoami`、`tool.result ... content: authorized, status: success`、`text.delta`、`run.done`。
5. 有打开的流时发 Ctrl+Break：进程在不到 1 秒内以退出码 `0` 结束，`stdio children left: 0`。
6. 重启后 `demo` 是 `idle`（凭据还在，尚未连接），s1 的历史还有 2 条消息。

用完清理：`Remove-Item -Recurse -Force $env:TEMP\opencode\real6, $env:TEMP\opencode\real6_drive.py, $env:TEMP\opencode\plan06`。

---

## 自检

- 讨论里确认的四项决定各自对应：事件格式 → Task 3；用户身份 → Task 4（`_guarded`）与 Task 7（默认 `127.0.0.1`、README）；自动 OAuth 回调 → Task 2 + Task 6；Starlette + `lgagent serve` → Task 4–7。
- 两条"顺带发现"各自有任务：session id 带 `:` 的越权 → Task 1；uvicorn 停止时重抛信号 → Task 7。
- 每个任务都是"测试 → 红灯 → 实现 → 绿灯"，数字来自原型的实际运行：T1 247+1 跳过（全量）、T2 45、T3 12、T4 9、T5 24 失败/9 通过 → 33、T6 12 失败 → 45、T7 50，全量最终 315+1 跳过。
- 原型在一次性分支 `proto-06` 上做完，计划里的代码和 diff 都是从它生成的；分支和标签在呈现计划之前已回滚删除，工作区只剩这份计划。

## 已知限制（有意不做）

- 没有认证、TLS、请求体大小限制（`_object` 有 `shortcut:` 注释）：服务必须放在网关后面，README 已写明。
- 不能中断 Run、不能创建/列出/删除 Session、没有附件：它们依赖 Engine 的新能力，放进计划 07，06 提交后再做。
- 事件格式不是 OpenCode 的：现有 playground 前端不能直接接，要改 `wire.py`。
- 响应头等到第一个事件才发；Run 开头加载 MCP 工具慢时，客户端会等。
- Run 的事件全部缓冲在内存里（Engine 已有的捷径），重连者会收到从头开始的全部事件。
- 自动回调要求浏览器能访问 `public-url`；改了 `public-url` 后已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
- Session 在命令行不能叫 `serve`。


---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。上面各任务里的代码以实际仓库为准。

1. **深层嵌套的 JSON 不再得到 500**（`server.py`）：`json.loads` 对 `b"["*200000` 抛 `RecursionError`，原来只捕获 `ValueError`，违反"请求体不合法 → 400"，这是计划本身的缺陷。现在两者都按 400 处理。
2. **`_events` 里的拒绝异常只在第一个事件之前冒出去**：之后一律变成最后一帧 `run.error`。原来第一个事件之后的拒绝异常也会冒出来，让 SSE 流异常中断；现状下不会触发，但没有被强制保证。
3. **客户端断开时显式关闭底层生成器**：`_events` 用 `aclosing(source)`，`_sse` 的 `frames` 用 `try/finally` 关闭 `events`。原来要靠垃圾回收。
4. **抽出 `state_of(url)`**（`mcp_oauth.py`），`Attempt.redirect` 和 `McpPool.complete_by_state` 共用，原来两处各写一遍同样的 `parse_qs(...)`。`complete` 里同时取 `code` 和 `state`，仍然用它已经解析好的 `query`。
5. **格式**：`class BadRequest`、`def parse_args`、`test_a_client_leaving...` 前补成两个空行，`test_mcp_auth.py` 末尾补换行；`_object` 改名为 `_json_body`。

新增的测试：`test_server.py` 5 个（深层嵌套 JSON、第一个事件之前的拒绝冒出去、之后变成 `run.error`、离开时关闭来源、响应被丢弃时关闭来源）、`test_mcp_oauth.py` 4 个（`state_of`）。每个新测试都先看到失败再改实现。

**补充的已知限制（有意不修）：**

- `server.py` 从 `cli.py` 导入 `DB_PATH` 和 `ROOT`，而 `cli.run` 又惰性导入 `server`：运行正常，等配置变多再抽到中立模块。
- `GET /sessions/{id}/messages` 的三次读取（历史、待答 Form、是否被打断）不是同一个快照，Run 进行中可能互相不一致。
- `GET /events` 的跟随者恰好接上一个在启动阶段就失败的 Run 时，会收到那个 Run 的错误（409/400）；这是 Engine 的 `follow()` 既有行为。
- README 里沿用"令牌"一词。