# 01: 将 HTTP 应用迁移到 FastAPI

**Goal:** 将 Starlette HTTP 应用替换为 FastAPI，在不改变 Engine 业务行为和既有 HTTP 流契约的前提下，采用 FastAPI lifespan 管理 Engine、用 Pydantic 校验请求体，并启用默认 OpenAPI 文档路由。

**Architecture:** `create_app(engine_factory)` 返回配置了 lifespan 的 FastAPI 应用。应用启动时进入 Engine 异步上下文管理器并将实例放入 `app.state.engine`，关闭时由上下文管理器释放资源；生产 `serve()` 和测试都使用同一生命周期。路由从 Starlette `Route` 转为 FastAPI API routes，使用请求对象取得应用 Engine。固定结构请求体交给 Pydantic；聊天模型额外校验 UIMessage 部件并只提取最后一条用户消息。自定义异常映射、请求体大小限制、SSE 首帧语义、OAuth callback 和身份/所有权检查继续由 HTTP 层负责。

**Tech Stack:** Python 3.12、FastAPI、Uvicorn、pytest、pytest-asyncio、httpx。

**Spec:** `docs/adr/0003-fastapi-http-app.md`；本次已确认的 HTTP 框架迁移请求。

**Ticket:** 无独立 ticket。

**Global Constraints:**

- FastAPI 是 HTTP 应用框架；保留 `/health`、Session、附件、Form、Run、MCP、Subagent 和 OAuth 的现有路径、方法及业务语义。
- Engine 由 FastAPI lifespan 创建并关闭。生产启动代码不得在 Uvicorn 外部持有 Engine 上下文；测试应显式进入应用 lifespan。
- JSON/UIMessage 结构和附件编码格式错误使用 FastAPI 默认 `422` 和 `{"detail": [...]}`。文件内容不受支持、空白聊天消息、Form answer 不符合业务 schema 等业务拒绝仍使用既有 `400`、`404`、`409`、`413` 状态及 `{"error": ...}` 形状。
- 聊天适配仍只读取最后一条用户消息，忽略客户端历史；支持现有文本和附件格式，不改变附件内容校验与 Engine 行为。
- 保留 `X-User-Id` 检查、未知/他人 Session 的相同 404、OAuth callback 不要求身份头，以及 OAuth state 的一次性归属语义。
- 保留请求体上限：聊天请求按 Engine 附件上限计算，其他有限请求体仍为 64 KiB；超限在解析前返回 `413 {"error":"the body is too large"}`，包括无 `Content-Length` 的分块请求。
- 保留 UIMessageStream 帧、响应头、SSE 错误首帧边界、204 空订阅、取消/断线后 Run 继续执行，以及流关闭时关闭底层迭代器的行为。
- 启用 FastAPI 默认 `/docs`、`/redoc`、`/openapi.json`；不改变前端。

**Checks:**

- 每个任务运行列出的定向 pytest 文件；最后运行 `uv run pytest -q`。
- 项目没有独立 Python lint/typecheck 命令。依赖变更后运行 `uv lock`，并用 `uv run lgagent --help` 验证 CLI 入口仍可启动。
- 不做浏览器验证：改动仅在后端 HTTP 层，API、真实 socket 断线和 OAuth 均由 pytest 直接验证，前端没有变化。

## Task 1: FastAPI 工厂与 Engine lifespan

**Files:**

- Modify: `pyproject.toml`
- Modify: `uv.lock`（由 `uv lock` 更新）
- Modify: `src/lgagent/server.py`
- Modify: `tests/http_helpers.py`
- Modify: `tests/test_serve.py`
- Modify: `tests/test_server_ownership.py`
- Modify: `tests/playground_demo.py`
- Test: `tests/test_playground_demo.py`（验证依赖新 lifespan 的 demo 行为）

**Interfaces:**

- Produces: `create_app(engine_factory) -> FastAPI`，其中 `engine_factory()` 返回 Engine 异步上下文管理器；lifespan 将 Engine 设置为 `app.state.engine`，并在退出时关闭它。
- Changes: 生产 `serve()` 和本地 demo 传入 `Engine.open(...)` 工厂，不再在 Uvicorn 外部打开 Engine。
- Changes: 测试 `serving()` 进入 `app.router.lifespan_context(app)`，并仍向测试返回 `http` 与活动 Engine。

**Checks:**

- `uv run pytest -q tests/test_serve.py tests/test_server.py tests/test_server_sessions.py tests/test_server_ownership.py tests/test_server_attachments.py tests/test_server_mcp.py tests/test_playground_demo.py`
- `uv run lgagent --help`

- [ ] **Step 1: 将 FastAPI 声明为直接依赖**

在 `pyproject.toml` 的项目依赖中以 FastAPI 替换直接声明的 Starlette 依赖，使用当前解析版本作为兼容基线。同步锁文件：

```diff
-    "starlette>=1.0",
+    "fastapi>=0.165.2",
```

```bash
uv lock
```

Expected: `pyproject.toml` 直接依赖 FastAPI 而不再直接依赖 Starlette；`uv.lock` 项目依赖元数据同步，解析过程无冲突。

- [ ] **Step 2: 先写 lifespan 生命周期测试并确认失败**

在 `tests/test_serve.py` 增加使用可记录进入/退出的异步上下文工厂的测试：

```python
from contextlib import asynccontextmanager


async def test_fastapi_lifespan_owns_the_engine():
    engine = object()
    events = []

    @asynccontextmanager
    async def engine_factory():
        events.append("open")
        yield engine
        events.append("close")

    app = create_app(engine_factory)
    async with app.router.lifespan_context(app):
        assert app.state.engine is engine
        assert events == ["open"]
    assert events == ["open", "close"]
```

运行：

```bash
uv run pytest -q tests/test_serve.py -k lifespan
```

Expected: 新测试在当前 Starlette 工厂上失败，指出 lifespan 尚未托管 Engine。

- [ ] **Step 3: 实现 FastAPI lifespan 和 Engine 查找**

在 `src/lgagent/server.py` 使用 `asynccontextmanager`，为 `create_app` 增加 Engine 上下文工厂参数，并通过 lifespan 保存活动实例。路由从 `request.app.state.engine` 获取 Engine，不再捕获 lifespan 外部的实例。将现有所有路径注册为 FastAPI API routes，使它们同时进入 OpenAPI schema：

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine_factory() as engine:
        app.state.engine = engine
        yield

app = FastAPI(lifespan=lifespan)
```

Expected: 定向 lifespan 测试通过；所有既有 endpoint 仍注册在 FastAPI 应用上。

- [ ] **Step 4: 迁移生产、测试和 demo 的应用启动方式**

生产 `serve()` 和 `tests/playground_demo.py` 以工厂返回 `Engine.open(...)` 上下文管理器并把工厂交给 `create_app`。测试辅助器显式进入 lifespan 后再创建 `httpx.AsyncClient`：

```python
app = create_app(lambda: Engine.open(db, model, **engine_args))
async with app.router.lifespan_context(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-User-Id": user},
    ) as http:
        yield http, app.state.engine
```

同时更新 `tests/test_server_ownership.py` 中仅用于检查路由表的 `create_app(engine)` 调用为 `create_app(lambda: Engine.open(db, hello()))`，并导入 `Engine`。该处不进入 lifespan，不会额外打开数据库。

Expected: 测试辅助器、生产服务和本地 demo 都由 FastAPI lifespan 持有 Engine；所有 `create_app` 调用点使用工厂接口。

- [ ] **Step 5: 跑现有 HTTP 回归切片**

```bash
uv run pytest -q tests/test_serve.py tests/test_server.py tests/test_server_sessions.py tests/test_server_ownership.py tests/test_server_attachments.py tests/test_server_mcp.py tests/test_playground_demo.py
uv run lgagent --help
```

Expected: 路由、真实 socket 断线、附件、Session 所有权、MCP/OAuth、demo 和 CLI 定向测试通过；此阶段尚未改变请求体校验状态码。

## Task 2: Pydantic 请求模型与默认 422

**Files:**

- Modify: `src/lgagent/server.py`
- Modify: `tests/test_server.py`
- Modify: `tests/test_server_attachments.py`
- Modify: `tests/test_server_mcp.py`

**Interfaces:**

- Produces: 固定结构请求模型，覆盖 Form reply、可选 body 的 Form cancel、MCP add、OAuth completion 和聊天 UIMessage envelope/部件格式。
- Changes: FastAPI 路由通过模型接收固定结构 body；聊天模型只读取最后一条用户消息并忽略历史，把 `BadMessage` 形式的 wire-format 错误转换为 Pydantic validation error。
- Preserves: `_REFUSALS` 与业务异常映射；模型校验错误走 FastAPI 默认 `422`，模型通过后的业务拒绝仍走既有状态码和错误体。
- Preserves: `/sessions/{session_id}/form/cancel` 的 body 可省略；省略时 `message` 默认为 `None`，显式传入错误类型仍返回默认 422。

**Checks:**

- `uv run pytest -q tests/test_server.py tests/test_server_attachments.py tests/test_server_mcp.py`

- [ ] **Step 1: 添加默认 422 行为测试**

调整请求体形状错误的既有测试，并明确区分框架校验和业务拒绝：缺少必需字段、错误 JSON 类型、UIMessage 部件结构错误和无效附件 data URL/base64 断言 `422` 与默认 `detail` 字段；空白聊天消息、无附件的空消息、不支持的附件类型/内容、Form answer 不符合业务 schema 等仍断言现有 `400 {"error": ...}`。保留无 body 的 Form cancel 成功用例。

```python
response = await http.post("/sessions/s1/form/reply", json={"answer": []})
assert response.status_code == 422
assert "detail" in response.json()
assert "error" not in response.json()
```

运行：

```bash
uv run pytest -q tests/test_server.py tests/test_server_attachments.py tests/test_server_mcp.py
```

Expected: 新增/调整的模型校验断言在实现前失败，业务拒绝用例保持其原有期望。

- [ ] **Step 2: 定义请求模型并接入 FastAPI 路由**

在 `src/lgagent/server.py` 为固定结构定义 Pydantic 模型并将对应路由改为模型参数。聊天模型调用专用 UIMessage 解析逻辑校验协议结构；把其 `BadMessage` 转换为模型 `ValueError`，从而使用默认 422。Engine 对附件实际内容和 Form answer 的检查仍作为业务错误处理：

```python
class ReplyBody(BaseModel):
    answer: dict[str, Any]


class CancelBody(BaseModel):
    message: str | None = None


class McpAddBody(BaseModel):
    name: str
    url: str | None = None
    headers: dict[str, str] | None = None
    oauth: bool | None = None


class CompleteBody(BaseModel):
    callback_url: str = Field(min_length=1)


class ChatBody(BaseModel):
    messages: list[dict[str, Any]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_wire_message(self):
        try:
            user_message(self.model_dump())
        except BadMessage as error:
            raise ValueError(str(error)) from error
        return self
```

将 Form cancel route body 声明为可选，以保留无 body 请求：

```python
async def cancel_form(request: Request, body: CancelBody | None = None):
    message = body.message if body is not None else None
```

Expected: 请求模型验证错误由 FastAPI 默认处理并返回 `422 {"detail": [...]}`；通过模型的请求仍进入现有 handler 和业务异常映射。

- [ ] **Step 3: 验证 UIMessage 与 MCP 请求行为**

补充/调整测试，覆盖只处理末尾用户消息、忽略客户端历史、文本与文件部件仍能正常发送，以及 MCP add/OAuth completion 的 schema 校验与成功路径。对经 Pydantic 校验后发现的业务错误继续断言 `400` 或 `409`：

```python
response = await http.post("/sessions/s1/chat", json=user_message("hi"))
assert response.status_code == 200
assert types(response)[-1] == "finish"
```

Expected: 模型约束只改变框架请求验证的错误格式，不改变 UIMessageStream 成功帧或 MCP 业务结果。

- [ ] **Step 4: 运行请求模型相关测试**

```bash
uv run pytest -q tests/test_server.py tests/test_server_attachments.py tests/test_server_mcp.py
```

Expected: 所有 422、业务 400/409、聊天附件和 MCP/OAuth 请求测试通过。

## Task 3: 请求体上限、协议兼容和最终验证

**Files:**

- Modify: `src/lgagent/server.py`
- Modify: `tests/test_server.py`
- Modify: `tests/test_server_attachments.py`
- Modify: `tests/test_server_ownership.py`
- Modify: `tests/test_serve.py`
- Modify: `tests/test_server_mcp.py`

**Interfaces:**

- Preserves: 超限请求在 FastAPI/Pydantic 解析前被拒绝；聊天体限制依据活动 Engine 的附件配置，其他受限 body 为 `SMALL_BODY`。
- Preserves: `_sse` 首帧前拒绝作为普通 HTTP 错误，首帧后错误写入流；流关闭调用 `aclose()`；无 Run 的 follow 返回 204。
- Verifies: 新增 OpenAPI 文档 endpoint；所有 Session 路由仍执行所有权检查。

**Checks:**

- `uv run pytest -q tests/test_server.py tests/test_server_attachments.py tests/test_server_ownership.py tests/test_server_mcp.py tests/test_serve.py`
- `uv run pytest -q`
- `uv run lgagent --help`

- [ ] **Step 1: 确保 Pydantic 解析前仍限制请求体**

保留现有大小策略，将流式读取/计数放在 FastAPI body parser 之前（ASGI middleware），并按请求路径区分动态聊天上限与 `SMALL_BODY`。扩展既有超限测试验证有 `Content-Length` 和无 `Content-Length` 分块请求均返回旧的 413 JSON：

```python
response = await http.post("/sessions/s1/chat", content=chunks())
assert (response.status_code, response.json()) == (413, {"error": "the body is too large"})
```

Expected: 超限内容在 Pydantic 读取 body 前终止；后续同一客户端的合法请求仍可成功。

- [ ] **Step 2: 更新路由所有权检查以适配 FastAPI 路由表**

保留 `tests/test_server_ownership.py` 对所有 Session 路由进行枚举的保护，调整枚举以忽略 FastAPI 内建 docs/OpenAPI 路由以及非 API 路由，同时继续对每个包含 `{session_id}` 的 HTTP method 验证不存在 Session 返回相同 404：

```python
app = create_app(lambda: Engine.open(db, hello()))
routes = [route for route in app.routes if "{session_id}" in getattr(route, "path", "")]
assert len(routes) >= 11
```

Expected: Session 新增路由不会绕过所有权检查；FastAPI 内建文档路由不影响此断言。

- [ ] **Step 3: 验证文档路由与现有流式/授权契约**

增加 `/docs`、`/redoc` 和 `/openapi.json` 的成功响应测试；继续运行现有 UIMessageStream、SSE 断线、OAuth callback 和真实 socket 测试，必要时只调整 FastAPI 路由相关断言，不改变响应协议期望：

```python
assert (await http.get("/docs")).status_code == 200
assert (await http.get("/redoc")).status_code == 200
schema = (await http.get("/openapi.json")).json()
assert "/sessions/{session_id}/chat" in schema["paths"]
```

Expected: 三个默认文档 endpoint 可访问，OpenAPI 包含业务 API；既有 SSE/OAuth 行为测试通过。

- [ ] **Step 4: 运行定向和完整检查**

```bash
uv run pytest -q tests/test_server.py tests/test_server_attachments.py tests/test_server_ownership.py tests/test_server_mcp.py tests/test_serve.py
uv run pytest -q
uv run lgagent --help
```

Expected: 定向测试和全量测试通过，CLI 可启动；FastAPI 是直接依赖，工作区没有由本迁移引入的测试失败。

---

**审阅闸门：** 此计划尚未执行。请审阅任务拆分、请求校验状态码边界及 Engine lifespan 工厂接口；收到明确批准后再开始修改应用代码。