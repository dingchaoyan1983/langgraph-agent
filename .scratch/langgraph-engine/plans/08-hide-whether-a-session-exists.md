# 08: 不让 HTTP 层泄露 Session 是否存在

**Goal:** HTTP 层对"不存在的 Session"和"别人的 Session"给出完全相同的响应，并关掉"任何人都能读无归属旧 Session"的口子。

**Architecture:** Engine 增加一个只读的判断 `owns(session_id, user_id=)`；HTTP 层新增一个包装器 `own`（在 `_guarded` 之上），除创建和发消息外的所有 Session 路由先问它，不是自己的就按 `SessionNotFound` 返回 404。Engine 其余方法的语义不变（CLI 启动时要对还没用过的 Session 调 `pending_form`，现有测试也依赖未知 Session 返回空）。

**Tech Stack:** Python 3.12、Starlette、pytest + `httpx.ASGITransport`。没有新依赖。

**Spec:** 本轮讨论的结论（下面"已确认的决定"）；起因是计划 07 评审里记下的已知限制：`interrupt` 与 `GET messages` 会暴露 Session 是否存在。

**Ticket:** 无（计划 07"已知限制"里的一项）。

**Global Constraints:**

- 对外：除创建和发消息外，所有对 Session 的操作，在"不存在"、"别人的"、"没有登记归属"三种情况下，响应**逐字节相同**（404 `{"error": "not found"}`）。
- id 格式不对仍然是 400（格式不是存在性）。
- Engine 层语义不变：`messages`、`pending_form`、`subscribe`、`reply` 等对未知 Session 仍然返回空或抛 `NoPendingForm`，CLI 不受影响。
- 发消息仍然允许自选 id 隐式创建。已确认接受它的代价：自选的 id 可以被探测到是否被占用；README 要写明，并建议用 `POST /sessions` 返回的 uuid。
- 测试只用 `FakeModel`；这次不需要真实模型。
- 仓库约定：工作区文件是 CRLF（新文件无所谓）、不要 BOM、注释用英文、README 用中文。

**Checks:** 项目没有配置类型检查，所以 Checks 只有测试命令：

- `uv run pytest -q <本任务触及的测试文件>`；最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 发消息的隐式创建 | 只修读取与操作路由，记录这个限制（不要求 HTTP 发消息先创建） |
| 没有归属的旧 Session | 视为不存在，直到被认领（有人向它发消息） |

## 受影响的路由

`GET /sessions/{id}/messages`、`GET .../subagents/{subagent_id}/messages`、`GET .../events`、`POST .../resume`、`POST .../form/reply`、`POST .../form/cancel`、`POST .../interrupt`。其余已经满足：`DELETE` 和附件下载在"不存在"和"别人的"时本来就都是 404；创建和发消息本来就要能对新 id 工作。

修之前的实际差别：

| 路由 | 不存在 | 别人的 |
|---|---|---|
| `GET messages` | 200（空历史） | 404 |
| `interrupt` | 204 | 404 |
| `reply` / `cancel` / `resume` | 409 | 404 |
| `GET events` | 200（只有 `run.done`） | 404 |
| 没有归属的旧 Session 的 `GET messages` | 200，**内容是任何人都能读到的** | 200，同上 |

---

## Task 1: `Engine.owns`

**Files:**

- Modify: `src/lgagent/engine.py`
- Test: `tests/test_sessions.py`

**Interfaces:**

- Produces：`Engine.owns(session_id: str, *, user_id: str) -> bool`。先检查两个 id 的格式（`InvalidUserId`、`InvalidSessionId` 照旧抛出），然后只看登记表：登记给这个用户才是 `True`。没有登记归属的、不存在的、别人的都是 `False`。

**Checks:**

- `uv run pytest -q tests/test_sessions.py`

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_sessions.py`，并在 import 里加 `InvalidSessionId`、`InvalidUserId`：

`tests/test_sessions.py`：

````diff
@@ -5,7 +5,7 @@ import pytest

 from fakes import FakeModel, ai
 from lgagent import sessions as sessions_module
-from lgagent.engine import Engine, SessionBusy, WrongUser
+from lgagent.engine import Engine, InvalidSessionId, InvalidUserId, SessionBusy, WrongUser
 from lgagent.sessions import InvalidCursor

 USER = "alice"
@@ -182,3 +182,22 @@ async def test_one_session_that_cannot_be_read_does_not_stop_the_engine_from_ope
     async with Engine.open(db, hello()) as engine:
         assert await listed(engine) == ["good"]
     assert any("could not register session bad" in r.getMessage() for r in caplog.records)
+
+
+async def test_a_session_is_owned_only_by_the_user_it_was_registered_for(db):
+    async with Engine.open(db, hello()) as engine:
+        await say(engine, "s1")
+        created = await engine.create_session(user_id=USER)
+        assert await engine.owns("s1", user_id=USER) and await engine.owns(created, user_id=USER)
+        assert not await engine.owns("s1", user_id="bob")
+        assert not await engine.owns("unknown", user_id=USER)
+        await engine._sessions.delete("s1")  # a conversation nobody is recorded as owning
+        assert not await engine.owns("s1", user_id=USER)
+
+
+async def test_owns_still_refuses_malformed_ids(db):
+    async with Engine.open(db, hello()) as engine:
+        with pytest.raises(InvalidSessionId):
+            await engine.owns("s1:t1", user_id=USER)
+        with pytest.raises(InvalidUserId):
+            await engine.owns("s1", user_id="a/b")
\ No newline at end of file
````

Expected: 覆盖本人 / 别人 / 未知 / 没有归属（删掉登记行，对话还在）四种情况，以及格式错误的 id 仍然抛异常。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_sessions.py
```

Expected: `2 failed`，`AttributeError: 'Engine' object has no attribute 'owns'`。

- [ ] **Step 3: 最小实现**

`src/lgagent/engine.py`：

````diff
@@ -264,6 +264,13 @@ class Engine:
         await self._check_user(session_id, user_id)
         return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

+    async def owns(self, session_id: str, *, user_id: str) -> bool:
+        """Whether the Session is registered to this user. A Session nobody is recorded as owning, one that does not exist and one that belongs to somebody else all give False."""
+        self._require_valid_id(user_id)
+        if not _ID.fullmatch(session_id):
+            raise InvalidSessionId(session_id)
+        return await self._sessions.owner(session_id) == user_id
+
     async def create_session(self, *, user_id: str) -> str:
         """A new, empty Session that belongs to the user, so nobody else can take its id."""
         self._require_valid_id(user_id)
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_sessions.py
```

Expected: `18 passed`。

---

## Task 2: HTTP：不是自己的 Session 一律 404

**Files:**

- Modify: `src/lgagent/server.py`
- Create: `tests/test_server_ownership.py`
- Modify: `tests/test_server.py`、`tests/test_server_sessions.py`（五处旧测试，见 Step 4）

**Interfaces:**

- Consumes：`Engine.owns`、`SessionNotFound`（`_REFUSALS` 里已有，404 `not found`）。
- Produces：`create_app` 里的 `own(handler)`：与 `_guarded` 一样给 `handler(request, user_id)`，但先 `engine.owns(session_id, user_id=...)`，为 `False` 就抛 `SessionNotFound`。七个路由从 `@_guarded` 换成 `@own`。检查在读请求体**之前**，所以畸形请求体也不会让陌生人分辨出 Session 是否存在。

**Checks:**

- `uv run pytest -q tests/test_server_ownership.py tests/test_server.py tests/test_server_sessions.py`
- 全量 `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

`tests/test_server_ownership.py`（新文件）：

````python
import json

import pytest

from fakes import FakeModel, ai
from http_helpers import serving

BOB = {"X-User-Id": "bob"}
NOT_FOUND = (404, {"error": "not found"})

# Every route that works on an existing Session, with a body that is valid for it.
ROUTES = [
    ("GET", "/sessions/{id}/messages", None),
    ("GET", "/sessions/{id}/subagents/t1/messages", None),
    ("GET", "/sessions/{id}/events", None),
    ("POST", "/sessions/{id}/resume", None),
    ("POST", "/sessions/{id}/form/reply", {"answer": {}}),
    ("POST", "/sessions/{id}/form/cancel", {}),
    ("POST", "/sessions/{id}/interrupt", None),
]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def hello():
    return FakeModel(respond=lambda m: ai("hello"))


async def call(http, method, path, body, headers=None):
    response = await http.request(method, path, json=body, headers=headers)
    return response.status_code, response.json()


@pytest.mark.parametrize("method, path, body", ROUTES)
async def test_a_session_that_does_not_exist_is_not_found_on_every_route(db, method, path, body):
    async with serving(db, hello()) as (http, _):
        assert await call(http, method, path.format(id="nope"), body) == NOT_FOUND


@pytest.mark.parametrize("method, path, body", ROUTES)
async def test_someone_elses_session_looks_exactly_like_one_that_does_not_exist(db, method, path, body):
    async with serving(db, hello()) as (http, _):
        await http.post("/sessions/s1/messages", json={"text": "secret"})
        theirs = await http.request(method, path.format(id="s1"), json=body, headers=BOB)
        missing = await http.request(method, path.format(id="nope"), json=body, headers=BOB)
        assert (theirs.status_code, theirs.json()) == NOT_FOUND
        assert (theirs.status_code, theirs.content, dict(theirs.headers).keys()) == (missing.status_code, missing.content, dict(missing.headers).keys())


async def test_the_owner_still_reaches_a_session_that_has_never_been_used(db):
    async with serving(db, hello()) as (http, _):
        session = (await http.post("/sessions")).json()["session_id"]
        assert (await http.get(f"/sessions/{session}/messages")).status_code == 200
        assert (await http.get(f"/sessions/{session}/events")).status_code == 200
        assert (await http.post(f"/sessions/{session}/interrupt")).status_code == 204
        assert (await http.post(f"/sessions/{session}/resume")).status_code == 409


async def test_a_session_with_a_conversation_but_no_owner_cannot_be_read_by_anyone(db):
    async with serving(db, hello()) as (http, engine):
        await http.post("/sessions/old/messages", json={"text": "left over from before owners were recorded"})
        await engine._sessions.delete("old")  # what a Session from before the registry looks like to a running engine
        for headers in (None, BOB):
            response = await http.get("/sessions/old/messages", headers=headers)
            assert (response.status_code, response.json()) == NOT_FOUND
            assert "left over" not in response.text


async def test_sending_still_creates_the_session_it_names(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.post("/sessions/fresh/messages", json={"text": "hi"})).status_code == 200
        assert (await http.get("/sessions/fresh/messages")).status_code == 200


async def test_malformed_ids_are_still_a_bad_request_not_a_not_found(db):
    async with serving(db, hello()) as (http, _):
        response = await http.get("/sessions/s1:c1/messages")
        assert (response.status_code, response.json()) == (400, {"error": "invalid session id"})
````

Expected: 七个路由 × 两种情况：不存在的 Session 各是 404；别人的 Session 与不存在的响应**逐字节相同**（状态、正文、头的键）。另有：自己从没用过的 Session（`POST /sessions` 创建的）所有路由都能到达；没有归属但有对话的 Session 对任何人都是 404 且不泄露内容；发消息仍然创建它点名的 Session；格式错误的 id 仍是 400。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_server_ownership.py
```

Expected: `15 failed`（不存在的 Session 得到 200/204/409，没有归属的旧 Session 内容可读）。

- [ ] **Step 3: 最小实现**

`src/lgagent/server.py`：

````diff
@@ -185,6 +185,18 @@ def create_app(engine: Engine) -> Starlette:
     # What the most files a message may carry come to in base64, plus room for the rest of the JSON.
     body_limit = engine.max_attachments * engine.max_attachment_bytes * 4 // 3 + 64 * 1024

+    def own(handler):
+        """Like `_guarded`, for a route on an existing Session: one that is not the caller's is not found, whether it is somebody else's or nobody's."""
+
+        @_guarded
+        async def wrapper(request: Request, user_id: str) -> Response:
+            session_id = request.path_params["session_id"]
+            if not await engine.owns(session_id, user_id=user_id):
+                raise SessionNotFound(session_id)
+            return await handler(request, user_id)
+
+        return wrapper
+
     async def health(request: Request) -> Response:
         return JSONResponse({"status": "ok"})

@@ -206,7 +218,7 @@ def create_app(engine: Engine) -> Starlette:
         await engine.delete_session(request.path_params["session_id"], user_id=user_id)
         return Response(status_code=204)

-    @_guarded
+    @own
     async def interrupt(request: Request, user_id: str) -> Response:
         await engine.interrupt(request.path_params["session_id"], user_id=user_id)
         return Response(status_code=204)
@@ -229,7 +241,7 @@ def create_app(engine: Engine) -> Starlette:
         headers = {"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "X-Preview-Truncated": str(cut).lower()}
         return Response(data, media_type=stored.mime, headers=headers)

-    @_guarded
+    @own
     async def history(request: Request, user_id: str) -> Response:
         session_id = request.path_params["session_id"]
         messages = await engine.messages(session_id, user_id=user_id)
@@ -241,7 +253,7 @@ def create_app(engine: Engine) -> Starlette:
             }
         )

-    @_guarded
+    @own
     async def subagent_history(request: Request, user_id: str) -> Response:
         params = request.path_params
         messages = await engine.subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
@@ -258,25 +270,25 @@ def create_app(engine: Engine) -> Starlette:
             raise BadRequest("text or attachments are required")
         return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id, attachments=files))

-    @_guarded
+    @own
     async def resume(request: Request, user_id: str) -> Response:
         return await _sse(engine.resume(request.path_params["session_id"], user_id=user_id))

-    @_guarded
+    @own
     async def reply(request: Request, user_id: str) -> Response:
         answer = (await _json_body(request, SMALL_BODY)).get("answer")
         if not isinstance(answer, dict):
             raise BadRequest("answer must be a JSON object")
         return await _sse(engine.reply(request.path_params["session_id"], answer, user_id=user_id))

-    @_guarded
+    @own
     async def cancel_form(request: Request, user_id: str) -> Response:
         message = (await _json_body(request, SMALL_BODY, optional=True)).get("message")
         if message is not None and not isinstance(message, str):
             raise BadRequest("message must be a string")
         return await _sse(engine.cancel(request.path_params["session_id"], message, user_id=user_id))

-    @_guarded
+    @own
     async def follow(request: Request, user_id: str) -> Response:
         return await _sse(engine.subscribe(request.path_params["session_id"], user_id=user_id))
````

- [ ] **Step 4: 五处旧测试要改**

它们依赖的正是要消除的行为——"不存在的 Session 返回空结果"：

- `test_a_session_nobody_used_has_an_empty_history`：改成用 `POST /sessions` 创建的 Session 看空历史。
- `test_a_request_the_session_cannot_take_is_a_conflict`：`reply`、`cancel`、`resume` 的 409 改用一个真实存在但没有 Form、没有可续跑 Run 的 Session（`POST /sessions` 创建）。
- `test_following_a_session_without_a_run_just_ends`：先创建 Session。
- `test_routes_that_take_small_bodies_refuse_large_ones`：Session 要先存在，检查才能走到请求体上限。
- `test_a_session_can_be_deleted`：删除之后 `GET messages` 现在是 404，与"从来没有过"一样。

`tests/test_server.py`：

````diff
@@ -63,7 +63,8 @@ async def test_the_history_of_a_session(db):

 async def test_a_session_nobody_used_has_an_empty_history(db):
     async with serving(db, hello()) as (http, _):
-        assert (await http.get("/sessions/nope/messages")).json() == {"messages": [], "form": None, "interrupted": False}
+        session = (await http.post("/sessions")).json()["session_id"]
+        assert (await http.get(f"/sessions/{session}/messages")).json() == {"messages": [], "form": None, "interrupted": False}


 async def test_another_user_gets_not_found_and_learns_nothing(db):
@@ -196,15 +197,16 @@ async def test_an_answer_that_does_not_fit_the_form_is_refused_and_the_form_stay
     "path, body, error",
     [
         ("/sessions/s1/messages", {"text": "again"}, "a form is waiting for an answer"),
-        ("/sessions/s2/form/reply", {"answer": {}}, "no form is waiting for an answer"),
-        ("/sessions/s2/form/cancel", {}, "no form is waiting for an answer"),
-        ("/sessions/s2/resume", None, "nothing to resume"),
+        ("/sessions/{other}/form/reply", {"answer": {}}, "no form is waiting for an answer"),
+        ("/sessions/{other}/form/cancel", {}, "no form is waiting for an answer"),
+        ("/sessions/{other}/resume", None, "nothing to resume"),
     ],
 )
 async def test_a_request_the_session_cannot_take_is_a_conflict(db, path, body, error):
     async with serving(db, form_model()) as (http, _):
         await http.post("/sessions/s1/messages", json={"text": "go"})
-        response = await http.post(path, json=body)
+        other = (await http.post("/sessions")).json()["session_id"]  # a Session with no form and nothing to resume
+        response = await http.post(path.format(other=other), json=body)
         assert (response.status_code, response.json()) == (409, {"error": error})


@@ -238,7 +240,8 @@ async def test_a_second_client_can_follow_a_run_from_its_start(db):

 async def test_following_a_session_without_a_run_just_ends(db):
     async with serving(db, hello()) as (http, _):
-        assert frames(await http.get("/sessions/s1/events")) == [{"type": "run.done", "data": {}}]
+        session = (await http.post("/sessions")).json()["session_id"]
+        assert frames(await http.get(f"/sessions/{session}/events")) == [{"type": "run.done", "data": {}}]


 async def test_a_failing_run_ends_the_stream_with_the_type_of_the_error(db):
@@ -325,5 +328,6 @@ async def test_a_response_that_is_dropped_closes_the_source_behind_it():
 @pytest.mark.parametrize("path", ["/sessions/s1/form/reply", "/sessions/s1/form/cancel", "/mcp/demo/authorize/complete"])
 async def test_routes_that_take_small_bodies_refuse_large_ones(db, path):
     async with serving(db, hello()) as (http, _):
+        await http.post("/sessions/s1/messages", json={"text": "hi"})  # the Session has to exist for its routes to be reached
         response = await http.post(path, json={"answer": {"x": "y" * 70_000}, "message": "y" * 70_000, "callback_url": "y" * 70_000})
         assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})
````

`tests/test_server_sessions.py`：

````diff
@@ -84,7 +84,7 @@ async def test_a_session_can_be_deleted(db):
     async with serving(db, hello()) as (http, _):
         await http.post("/sessions/s1/messages", json={"text": "hi"})
         assert (await http.delete("/sessions/s1")).status_code == 204
-        assert (await http.get("/sessions/s1/messages")).json()["messages"] == []
+        assert (await http.get("/sessions/s1/messages")).status_code == 404  # gone, like a Session that never was
         assert (await http.get("/sessions")).json()["sessions"] == []
````

- [ ] **Step 5: 运行测试**

```powershell
1..3 | ForEach-Object { uv run pytest -q tests/test_server_ownership.py tests/test_sessions.py tests/test_server.py tests/test_server_sessions.py | Select-Object -Last 1 }
uv run pytest -q
```

Expected: `95 passed`，连续 3 次稳定；全量 `454 passed, 1 skipped`（跳过的是文件符号链接那条，本机没有权限）。修之前（只有新测试、旧服务器）的结果是 `16 failed`：新测试的 15 条加上改过的删除用例。

---

## Task 3: 文档

**Files:**

- Modify: `README.md`

**Checks:**

- `git diff --check`、BOM 检查、全量 `uv run pytest -q`

- [ ] **Step 1: README**

引擎一节加 `owns`；HTTP 一节说明统一的 404、没有归属的旧 Session 要等被认领、以及发消息隐式创建带来的探测限制：

`README.md`：

````diff
@@ -28,6 +28,7 @@ uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络

 `Engine` 在数据库里登记每个 Session（`sessions` 表：归属、标题、创建与最近使用的时间），对话本身仍在检查点里。

+- `owns(session_id, user_id=)` 说这个 Session 是否登记给该用户。没有登记归属的、不存在的、别人的都是 `False`；id 不合法仍然抛异常。HTTP 层用它来统一对外的 404。
 - `create_session(user_id=)` 返回一个新的、归属该用户的空 Session id（uuid）。直接向一个新 id `send` 也会登记它，标题取第一条消息的前 80 个字符（只有附件时取第一个文件名）。两个用户同时向同一个新 id 发消息，只有一个成功，另一个得到 `WrongUser`。
 - `list_sessions(user_id=, limit=20, cursor=None)` 按最近使用倒序分页，返回 `SessionPage(sessions, next_cursor)`，`SessionInfo` 带 `running`；游标不合法得到 `InvalidCursor`。启动时会把登记表出现之前就存在的 Session 补进去（创建时间用最后一个检查点的时间；从来没有归属的旧 Session 要等有人向它发消息才出现）。
 - `interrupt(session_id, user_id=)` 取消进行中的 Run，等它结束，返回是否真有 Run 在跑。订阅者的流以 `RunInterrupted` 结束。它留下的状态与进程被杀时相同：有未完成的工具调用时可以 `resume`，直接发新消息则放弃它们。待答 Form 不算进行中的 Run，仍然用 `cancel`。
@@ -104,9 +105,11 @@ agent-data/

 SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.delta {text}`、`tool.call {id, name, args}`、`tool.result {id, name, content, status}`、`form.requested {form_id, fields}`、`task.started` / `task.delta` / `task.tool_call` / `task.tool_result` / `task.finished` / `task.failed`（都带 Subagent 的 `id`）、`mcp.needs_auth {server}`，最后一帧是 `run.done {}`、`run.interrupted {}`（被中断）或 `run.error {error: 异常类型名}`。Form 暂停时流以 `form.requested`、`run.done` 结束，回答后再用 `form/reply` 开一条新流。

-错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应相同，不透露它存在）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。
+错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应完全相同，不透露它存在；发消息和创建除外，见下）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `run.error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。

 - 客户端断开不会取消 Run，用 `GET events` 接回；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
 - OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
+- 除了创建和发消息，所有对 Session 的操作（读历史、读 Subagent、`events`、`resume`、回答或取消 Form、`interrupt`、删除）都先看它是不是登记给你的，不是就 404，所以分不出“不存在”和“别人的”。没有登记归属的旧 Session 也是 404，要等有人向它发消息才会被认领。
+- 发消息允许自选 session id 并隐式创建它，所以自选的 id 可以被探测到是否已被占用（向别人的 id 发消息是 404，向没人用的 id 发消息是 200）。要避开这一点，用 `POST /sessions` 返回的 uuid（猜不到）。
 - 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
 - 命令行里不能把 Session 命名为 `serve`。
````

Expected: README 与行为一致；"已知限制"里的这一条从 07 的计划里转为"已处理"。

- [ ] **Step 2: 卫生检查**

```powershell
git add -N .; git diff --check
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
uv run pytest -q
```

Expected: `git diff --check` 无输出；BOM 列表是 `[]`；`454 passed, 1 skipped`。

---

## 自检

- 两项决定各自对应：发消息保持隐式创建并记录限制 → Task 2 的"发消息仍然创建"用例与 Task 3 的 README；没有归属的旧 Session 视为不存在 → Task 1 的 `owns` 与 Task 2 的"没有归属的 Session 对任何人都是 404"用例。
- 评审里记下的两处泄露都有任务：`interrupt` → Task 2；`GET messages` → Task 2（顺带 `events`、`resume`、`reply`、`cancel`、Subagent 历史）。
- 每个任务都是"测试 → 红灯 → 实现 → 绿灯"，数字来自原型的实际运行：T1 `2 failed → 18 passed`、T2 `16 failed → 95 passed`、全量最终 454 + 1 跳过。
- 原型在一次性分支 `proto-08` 上做完，计划里的代码和 diff 都是从它生成的；分支和标签在呈现计划之前已回滚删除，工作区只剩这份计划。

## 已知限制（有意不做）

- 发消息允许自选 id 并隐式创建，所以自选的 id 可以被探测到是否被占用（向别人的 id 发是 404，向没人用的 id 发是 200）。要避开，用 `POST /sessions` 返回的 uuid。若以后要彻底关闭，需要让 HTTP 发消息必须先创建，是破坏性的接口变化。
- Engine 层仍然对未知 Session 返回空（CLI 依赖它）；统一的 404 只在 HTTP 层。
- 没有归属的旧 Session 每次启动仍会被回填逻辑重读一次检查点（计划 07 已记录）。

---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。上面各任务里的代码以实际仓库为准。

1. **附件下载和预览也套 `own`**（`server.py`）：计划写"其余已经满足"，对没有登记归属的旧 Session 不成立。登记行被删后，如果检查点里 `user_id` 仍是 alice，alice 仍能下载（bob 是 404）；如果检查点没有 `user_id`，任何知道附件 id 的人都能下载。附件 id 是不可猜的 uuid，所以风险低，但违反了"没有登记归属也要 404"的约束。现在九个路由用 `own`（原来的七个加这两个）。
2. **路由守卫测试**：遍历应用里所有带 `{session_id}` 的路由，除了"发消息"这条豁免，对不存在的 Session 都必须是 404 `not found`，以后新增路由漏掉检查会直接失败。反向验证过：去掉 `interrupt` 上的 `own`，守卫和另外三组测试都会失败。
3. **加强测试**：响应头的键和值都比较（原来只比较键）；"没有登记归属"的情况覆盖全部七个路由，并且原主和陌生人各测一遍（原来只在 `GET messages` 上测）。
4. **文档与计划**：`test_sessions.py` 补了末尾换行；README 说明认领的两种情况（检查点里记着 `user_id` 的由原主认领，从来没有过归属的由第一个发消息的人认领）；计划 07 的修订记录里补上"已在计划 08 处理"。

新增的测试 17 个（全量从 454 到 471）：`test_server_ownership.py` 里 14 个（无归属 × 七个路由 × 两种发起者）、2 个（无归属的附件，原主和陌生人）、1 个（路由守卫）；另外加强了原有的“别人的 Session 与不存在的响应相同”用例（头的值也比较）。附件用例是先看到失败再改实现的；其余用例是对已正确行为的补充覆盖，写完就是绿的。

**补充的已知限制（有意不做）：**

- `own` 读起来像"拥有"，`owned` 或 `_owner_only` 更直白；每个 handler 里又取一次 `session_id`。纯命名和重复，不动。
- `own` 的检查和 handler 之间有 TOCTOU：其间 `delete` 可以插进来，但只会让属主自己看到删除后的空结果，不会泄露给别人。
