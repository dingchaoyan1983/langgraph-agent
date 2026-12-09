# 01: 把发消息的 POST 路由改名为 /chat

**Goal:** 把 `POST /sessions/{id}/messages` 改名为 `POST /sessions/{id}/chat`，同时保持 `GET .../messages`（读历史）不变。

**Architecture:** 只改路由路径字符串，不改处理函数 `send`、请求体 `{"messages": [UIMessage]}`、响应流。服务端在 `server.py` 的路由表里改一项；前端 `chatLink` 的 `prepareSendMessagesRequest` 把发消息的 `api` 改成 `${session}/chat`；测试和 README 同步。旧路径直接删除，不留别名。

**Tech Stack:** Python（Starlette、pytest）、TypeScript（vitest、AI SDK `DefaultChatTransport`）。

**Spec:** 无独立 spec，需求来自对话：把 `sessions/{id}/messages` 的 POST 改名为 `sessions/{id}/chat`。

**Ticket:** 无。

**Global Constraints:**

- 只改 POST。`GET /sessions/{id}/messages` 和 `GET /sessions/{id}/subagents/{id}/messages` 保持不变。
- 旧的 `POST /sessions/{id}/messages` 直接删除，不留别名（Starlette 对该路径的 POST 会返回 405，因为同路径还有 GET）。
- 请求体、响应流、鉴权（`X-User-Id`）、会话归属检查都不变。
- `transport.ts` 的分发结构不动，只改 `/messages` 这一项的字符串。
- 不改 `.scratch/ui-message-stream/plans/01-ui-message-stream.md`（已执行完的历史计划）、`docs/research/`、`docs/specs/`、`CONTEXT.md`、ADR（都没有提到这个 POST 路径）。

**Checks:**

- `uv run pytest`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

## Task 1: 服务端路由改名，Python 测试同步

**Files:**

- Modify: `src/lgagent/server.py:322`
- Modify: `tests/test_server.py`、`tests/test_server_sessions.py`、`tests/test_server_ownership.py`、`tests/test_server_attachments.py`、`tests/test_topic_http.py`、`tests/test_serve.py`、`tests/test_playground_demo.py`

**Interfaces:**

- Consumes: 现有处理函数 `send`（`server.py`），签名不变。
- Produces: 路由 `Route("/sessions/{session_id}/chat", send, methods=["POST"])`；`/sessions/{session_id}/messages` 只剩 `GET`。

**Checks:**

- `uv run pytest tests/test_server.py tests/test_server_sessions.py tests/test_server_ownership.py tests/test_server_attachments.py tests/test_topic_http.py tests/test_serve.py tests/test_playground_demo.py`

- [ ] **Step 1: 先把测试里所有 POST 路径改成 `/chat`（红）**

用 Python 做精确替换，只命中 `post(`/`stream("POST", ` 后面的 `/messages"`，GET 不受影响。按字节读写，保持原有换行。

```powershell
@'
import re, pathlib
pat = re.compile(rb'(post\(f?"/sessions/[^"]*|"POST", "/sessions/[^"]*)/messages"')
for name in ["test_server", "test_server_sessions", "test_server_ownership", "test_server_attachments", "test_topic_http", "test_serve", "test_playground_demo"]:
    p = pathlib.Path("tests") / f"{name}.py"
    data = p.read_bytes()
    new, n = pat.subn(rb'\1/chat"', data)
    p.write_bytes(new)
    print(name, n)
'@ | uv run python -
```

Expected: 打印每个文件的替换数，合计约 50 处（`test_server` 约 21、`test_server_sessions` 约 12、`test_server_attachments` 约 8、`test_server_ownership` 约 6、`test_topic_http` 3、`test_serve` 1、`test_playground_demo` 1）。

- [ ] **Step 2: 手工改两处不是 `post(` 直接带路径的测试**

`tests/test_server.py:211` 和 `:229` 是把路径放在列表里再拿去 POST，上一步的正则没命中。

`tests/test_server.py:211`：

```python
        ("/sessions/s1/chat", user_message("again"), "a form is waiting for an answer"),
```

`tests/test_server.py:229`：

```python
        for path, body in [("/sessions/s1/chat", user_message("x")), ("/sessions/s1/form/reply", {"answer": {"city": "x"}}), ("/sessions/s1/resume", None)]:
```

`tests/test_server_ownership.py:116`（按路由表跳过“发消息会创建 Session”的那条）：

```python
                if (method, route.path) == ("POST", "/sessions/{session_id}/chat"):
```

Expected: 三处都已改；`rg -n '"/sessions/[^"]*/messages"' tests` 剩下的只有 `http.get(...)` 和 `test_server_ownership.py:14-15` 的 `("GET", ...)` 条目。

- [ ] **Step 3: 确认剩余的 `/messages` 全是 GET**

```powershell
rg -n 'messages"' tests | rg -v 'http\.get\(|\("GET",' | rg '/sessions/'
```

Expected: 无输出。

- [ ] **Step 4: 运行测试，确认是红的**

```powershell
uv run pytest tests/test_server.py tests/test_server_sessions.py tests/test_server_ownership.py tests/test_server_attachments.py tests/test_topic_http.py tests/test_serve.py tests/test_playground_demo.py -x -q
```

Expected: 失败，原因是 `/chat` 路径不存在（404，`test_server_ownership` 的路由表测试除外，它会因为路由表里没有 `/chat` 而把 `/messages` 的 POST 当成需要归属检查的路由）。

- [ ] **Step 5: 改服务端路由**

`src/lgagent/server.py:322`：

```python
            Route("/sessions/{session_id}/chat", send, methods=["POST"]),
```

Expected: 只改这一行，`conversation`（GET `/messages`）和 `subagent_history` 不动。

- [ ] **Step 6: 加一个断言旧路径已删除的测试**

在 `tests/test_server.py` 里，紧跟发消息的第一个用例（`:111` 附近）之后加：

```python
async def test_the_old_messages_route_no_longer_accepts_a_post(db):
    async with serving(db, hello()) as (http, _):
        assert (await http.post("/sessions/s1/messages", json=user_message("hi"))).status_code == 405
```

（`serving`、`hello`、`user_message` 沿用该文件已有的导入和写法；加之前先看一眼相邻用例的签名，保持一致。）

Expected: 用例通过，证明旧路径返回 405 而不是悄悄还能用。

- [ ] **Step 7: 运行测试和全量 Python 测试**

```powershell
uv run pytest -q
```

Expected: 全部通过。

## Task 2: 前端 transport 改名，前端测试与 README 同步

**Files:**

- Modify: `playground/src/core/transport.ts:38`
- Modify: `playground/src/core/transport.test.ts:46`
- Modify: `playground/src/components/Conversation.test.tsx:64`
- Modify: `README.md:135`
- 不动：`playground/src/core/api.ts`、`api.test.ts`（它们读的是 GET `/messages` 历史）

**Interfaces:**

- Consumes: `chatLink(api: Api)`（`transport.ts`），签名不变。
- Produces: 发消息请求发往 `/sessions/{id}/chat`，body 仍是 `{ messages: messages.slice(-1) }`。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/transport.test.ts src/components/Conversation.test.tsx`

- [ ] **Step 1: 先改前端测试（红）**

`playground/src/core/transport.test.ts:46`：

```ts
    expect(seen[0]).toMatchObject({ url: "/sessions/s1/chat", method: "POST", user: "alice" });
```

`playground/src/components/Conversation.test.tsx:64`：

```tsx
    expect(page.seen[0]).toMatchObject({ method: "POST", url: "/sessions/s1/chat" });
```

Expected: 两处改完，`api.test.ts:74` 不改（它断言的是读历史的 GET URL）。

- [ ] **Step 2: 运行聚焦测试，确认是红的**

```powershell
cd playground; pnpm vitest run src/core/transport.test.ts src/components/Conversation.test.tsx
```

Expected: 这两处断言失败，实际 URL 是 `/sessions/s1/messages`。

- [ ] **Step 3: 改 transport**

`playground/src/core/transport.ts:38`：

```ts
      return { api: `${session}/chat`, body: { messages: messages.slice(-1) } };
```

同文件第 16-17 行的文档注释“a message”不涉及路径，不用改。

Expected: 只改这一行。

- [ ] **Step 4: 改 README 接口表**

`README.md:135`，用 edit 工具把行首 `` `POST /sessions/{id}/messages` `` 换成 `` `POST /sessions/{id}/chat` ``，其余内容（请求体说明）不动。README 是 UTF-8 中文，不要用 PowerShell 的 `Set-Content` 重写文件，避免编码被破坏。

`README.md:121` 和 `:141` 写的是 `GET /sessions/{id}/messages`，保持不变。

Expected: `rg -n 'POST /sessions' README.md` 只出现 `/chat`、`/form/reply`、`/form/cancel`、`/resume`、`/interrupt` 等，不再出现 `POST /sessions/{id}/messages`。

- [ ] **Step 5: 运行聚焦测试和类型检查**

```powershell
cd playground; pnpm vitest run src/core/transport.test.ts src/components/Conversation.test.tsx; pnpm typecheck
```

Expected: 两条命令都通过。

- [ ] **Step 6: 全量检查（最后一个任务）**

```powershell
uv run pytest -q
cd playground; pnpm typecheck; pnpm test
```

Expected: Python 和前端全量测试、类型检查全部通过。

- [ ] **浏览器验证：跳过。** 只是路径字符串改名，前端发送路径由 `transport.test.ts` 和 `Conversation.test.tsx` 断言，服务端由 pytest 的 HTTP 测试断言，没有渲染或浏览器 API 层面的新行为。
