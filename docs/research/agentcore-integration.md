# Amazon Bedrock AgentCore 接入本项目的调研

- 调研日期：2026-12-10（下文所有来源均在该日访问）
- 项目约束：`pyproject.toml` 写的是 `requires-python = ">=3.12,<3.13"`（不是 `<3.14`；`ai-sdk-stream-python` 要求 `<3.13`，见 ADR 0002）。`uv.lock` 关键版本：`langgraph` 1.2.25、`langgraph-checkpoint` 4.3.2、`langgraph-checkpoint-sqlite` 3.1.3、`langchain-core` 1.9.0、`langchain-openai` 1.8.6、`langchain-mcp-adapters` 0.3.2、`mcp` 1.30.0、`fastapi` 0.165.2、`starlette` 1.10.0、`uvicorn` 0.55.0、`pydantic` 2.14.4、`opentelemetry-api` 1.46.1（S44）。
- 本次读取的版本（PyPI / npm，来源 S1）：
  - `bedrock-agentcore` 1.30.0（2026-12-01）、`langchain-aws` 1.10.2（2026-12-08）、`langgraph-checkpoint-aws` 1.3.1（2026-12-08）、`langchain-agentcore-codeinterpreter` 0.0.7
  - `bedrock-agentcore-starter-toolkit` 0.3.14（2026-10-06，**已被官方标为弃用**，见 S43）；新 CLI 是 npm 包 `@aws/agentcore` 1.6.0（2026-12-02，要求 Node ≥20.12）
  - `aws-opentelemetry-distro` 0.24.0（2026-11-21）、`opentelemetry-instrumentation-langchain` 0.63.1、`openinference-instrumentation-langchain` 0.1.91
  - `langgraph` 最新 1.3.1（2026-12-10）、`langgraph-checkpoint-postgres` 3.2.1、`boto3` 1.44.22
- 凡是没有一手来源支撑的内容，标注「未核实」；只有二手来源的，标注「二手」。估算（人日、成本）是我根据读到的代码量做的判断，不是来源，会标「估算」。
- 本文只做调研，没有运行任何 AWS 命令，也没有改动项目代码；代码和命令均为示意。关于 Code Interpreter / Browser / `run_shell` 隔离，已有 `docs/research/aws-sandbox.md`（下称"沙箱调研"，S45），本文只引用并补充新信息。

## 结论摘要

1. **推荐方案 C：继续自部署 `lgagent`（单进程、SQLite），只按需接 AgentCore 的 Code Interpreter、Observability，之后再接 Gateway；不要把整个应用搬进 AgentCore Runtime。**
   - Runtime 的单位是"一个 `runtimeSessionId` = 一个 microVM"（S5）。本项目靠"一个进程里的内存 Run 对象 + 一个所有用户共享的 SQLite"来做会话列表、归属认领、MCP 连接池、OAuth 回调、用户级工作区。这些在"每个会话一台 microVM"的模型下都要改写（第 1.7 节表格）。
2. **Runtime 能原样跑 FastAPI 容器，这一点官方文档明确写了**（`/ping` GET + `/invocations` POST，监听 `0.0.0.0:8080`，ARM64 镜像；S19）。SSE 流式返回也支持（S4、S11）。但是：
   - 平台只替你转发 **一个** POST 路径（默认 `/invocations`，可改成固定路径，不能带路径参数；S8）。我们有 20 多个 REST 路由，其余路由只能走"会话端点（session endpoint）"，且每个请求都要 SigV4 或 JWT 认证（S7）。
   - 入站认证二选一：IAM SigV4 或 JWT，不能同时开（S12）。我们现在的 `X-User-Id` 由调用方随便填，在 JWT 模式下应改为取已校验 JWT 的 `sub`（S12、S13）。
3. **"后台 Run、断线重连从头重放、进程重启后续跑"在 Runtime 下只部分成立：**
   - 同一台 microVM 活着时，后台 Run 和 `GET /events` 重放可以成立（前提：`/ping` 在有 Run 时返回 `HealthyBusy`，否则空闲 15 分钟被回收；S10）。
   - microVM 停止后内存 Run 丢失；SQLite 若放在本地盘就跟着丢。SQLite 的 WAL 模式（我们装的 `langgraph-checkpoint-sqlite` 3.1.3 会执行 `PRAGMA journal_mode=WAL`，S44）不能放在网络文件系统上（S42），所以 EFS 不行；托管 session storage 还是预览版，且 runtime 版本更新或 14 天未调用就清空（S16）。**要在 Runtime 上稳定续跑，检查点和会话表必须搬到外部数据库**（Postgres / DynamoDB / AgentCore Memory）。
4. **AgentCore Memory 的 `AgentCoreMemorySaver` 不适合直接替换现有检查点**（S34、S35、S36）：
   - 子 Agent 线程 id `{session}:{subagent}` 含 `:`，而 Memory 的 `sessionId` 只允许 `[a-zA-Z0-9][a-zA-Z0-9-_]*`（S34）。
   - 事件最长保留 365 天（S14），而我们要求对话永久保留；每次读取默认扫描整个线程（S35）。
   - `sessions`、`mcp_credentials`、`attachments` 三张表和检查点共用一个 SQLite 连接，直接 SQL 查 `checkpoints` 表（`engine.py` 的 `_backfill`、`delete_session`），这些都要重写。
   - 需要共享检查点时，`DynamoDBSaver`（同一个包里）或官方 `langgraph-checkpoint-postgres` 更合适（S35、S41）。
5. **Gateway 可以当"全局 MCP Server"用，几乎不用改代码**（在 `global/mcp.json` 里加一条 `streamable_http`，S23、S27）。注意两点：
   - 工具名是 `${target}___${tool}`（三个下划线；S26），再加我们的服务名前缀，可能超过 `mcp_pool.py` 的 64 字符上限，被跳过。
   - 认证方式（JWT / IAM）要与我们现有的 `oauth` 或静态头对接，端到端未验证。
6. **Identity 不能取代我们的 MCP OAuth（ADR 0001）里"用户自己添加任意个人 MCP Server"这一部分**：它要求管理员预先建好每个 OAuth 凭据提供方（默认每账号每区域 50 个；S14、S31），而我们的个人 MCP 靠动态客户端注册（DCR）加任意 URL。适合用它的是管理员定义的少数全局集成（它自带 Google、GitHub、Slack、Salesforce、Atlassian 等；S30），顺带解决"令牌明文存放在 SQLite"的已知限制。
7. **区域是第一个要确认的问题。** 区域表里中国（北京、宁夏）只有 Runtime V1、Gateway、Identity、Observability、内置工具；**没有 Memory、Runtime V2、Instances、Policy、Evaluations**（S22）。V2 才有会话固定（session pinning）和生命周期钩子（S5、S6）。价格页没有标区域，中国区单独定价（页面指向 amazonaws.cn；未核实）。

## 背景：本项目里和 AgentCore 相关的硬约束

来源：`CONTEXT.md`、`README.md`、ADR 0001~0003、`engine.py`、`server.py`、`catalog.py`、`mcp_pool.py`、`mcp_credentials.py`、`sessions.py`、`workspace.py`（S44，只读）。

- **一个进程、一份 SQLite**：`Engine.open()` 用 `AsyncSqliteSaver` 打开 `sessions.db`，并把同一个连接和锁交给 `CredentialStore`、`SessionStore`、`AttachmentStore`。会话列表、归属认领（`claim`）、MCP 令牌、附件都在这个库里。
- **内存里的 Run**：`Engine._runs: dict[str, _Run]`，源码注释写明"in-process registry, valid for a single process"。`_Run.items` 缓冲整个 Run 的事件，任意多个订阅者都能从头重放；订阅者离开不取消 Run（Run 在自己的 `asyncio.Task` 里）。
- **续跑靠检查点**：`graph.astream(..., durability="sync")` 每步落盘；进程被杀后 `interrupted()` 判断"最后一条 AI 消息有无结果的工具调用"，`resume` 重新跑。Form 的 `interrupt()` 也靠检查点。
- **HTTP 面**：FastAPI，`X-User-Id` 头不认证；SSE 为 AI SDK UIMessageStream（`x-vercel-ai-ui-message-stream: v1`，帧 `data: {JSON}`，以 `data: [DONE]` 结束）；路由有 `POST /sessions/{id}/chat`、`GET /sessions/{id}/events` 等 20 多个，其中 `GET /sessions`（列表）、`GET /mcp`、`/oauth/callback` 不属于任何单个会话。
- **多用户**：每用户一个 `users/<id>/workspace/` 文件夹（该用户所有会话共用）、个人 Skill、个人 MCP（只能 `streamable_http`，https + 公网）、OAuth 令牌存 SQLite 明文（README 已声明限制）。MCP 连接按（用户，服务，配置）在引擎生命周期内常驻；授权中的 `Attempt` 对象在 `McpPool._attempts` 内存里，浏览器回调 `/oauth/callback` 必须打到启动授权的同一个进程。
- **模型**：`ChatOpenAI` 指向 OpenAI 兼容端点（默认 `dmxapi.cn`），密钥在服务进程环境变量里。

## 1. AgentCore Runtime

### 1.1 它是什么、契约是什么

- 把容器（或 S3 代码包）部署成一个 AgentCore Runtime，平台按 `runtimeSessionId` 给每个会话分配一台专用 microVM（独立 CPU、内存、文件系统；会话结束后 microVM 终止、内存被清理）（S5）。
- 支持四种协议：HTTP、MCP、A2A、AG-UI（S3）。本项目用 HTTP；AG-UI 是另一套事件协议，与 AI SDK 的 UIMessageStream 不是一回事，无需考虑。
- HTTP 契约（S4）：
  - 容器监听 `0.0.0.0:8080`（可用 `protocolConfiguration.port` 改，范围 8000–12000，避开保留端口）。
  - `POST /invocations`：JSON 入，JSON 或 `text/event-stream` 出。路径可用 `protocolConfiguration.path` 改成一个**固定**字符串（只能含字母数字和 `/-._~`，不能有 `{}`；S8），平台只用 POST 方法调用它。
  - `GET /ping`：返回 `{"status": "Healthy" | "HealthyBusy"}`。`HealthyBusy` 表示有后台任务，会话保持活跃；不要在每次 ping 都更新 `time_of_last_update`，否则空闲超时永远不触发（S4、S10）。
  - 可选 `/ws` WebSocket。
- 流式响应：`InvokeAgentRuntime` 的响应体就是容器返回的字节流；单个流式连接最长 60 分钟，单个同步请求 15 分钟，单个流块 ≤10 MB，请求/响应体 ≤100 MB（S14）。
- 只有 `/invocations` 被 `InvokeAgentRuntime` 转发。要访问容器里的其它路由，需在创建 runtime 时设 `allowedPorts`（1–5 项，端口 8000–12000），之后用**会话端点** URL（每个会话一个，从 `InvokeAgentRuntime` 响应头 `X-Amzn-Bedrock-AgentCore-Runtime-Session-Endpoint-Url` 拿到；用 `8081--` 这样的主机名前缀选端口）。保持方法、路径、查询串不变，响应可流式（含 SSE），每个请求都要认证（SigV4 签名，权限 `bedrock-agentcore:InvokeAgentRuntimeProxy`；或 Bearer JWT）。会话端点是公网 HTTPS，不支持 PrivateLink；Instances 计算类型不支持（S7）。

### 1.2 会话、microVM 生命周期与时限

| 项 | 值 | 来源 |
|---|---|---|
| 会话创建 | 第一次用新 `runtimeSessionId` 调用时创建 microVM；ID 须 33–100 字符 | S5、S18 |
| 空闲超时 | 默认 900 秒，可设 60–28800 秒（`idleRuntimeSessionTimeout`） | S9 |
| 最长寿命 | 默认且最大 8 小时（`maxLifetime`）；到期后同一 `runtimeSessionId` 的下一次调用会新开 microVM | S5、S9 |
| 停止后 | 内存和本地盘清空；会话 ID 本身继续有效；配了 session storage 则挂载目录保留 | S5、S16 |
| 部署新版本 | 已有会话继续用旧版本，直到它们终止 | S9 |
| 同一会话上并行操作 | 平台创建/销毁会话期间，对同一会话的第二个操作返回可重试的 409 | S5 |
| 并发连接 | V2：每会话 150 + 每 vCPU 50（含请求、WebSocket、SSE） | S14 |
| 账号级配额 | 活跃会话 5000（us-east-1、us-west-2）/ 2500（其他区域，可调）；新建会话 25 TPS；数据面 1000 TPS | S14 |
| Instances 计算类型 | 会话最长 14 天，是你账号里的一台 EC2；不支持会话固定、生命周期钩子、会话端点、自定义端口/路径 | S6、S7、S15 |

- **平台版本 V1 / V2**（新建默认 V2）：V2 从快照启动，冷启动与镜像大小/并发无关；镜像上限 10 GB（V1 为 2 GB）；有会话固定、生命周期钩子、x86_64 选项、资源配置（基线 + 4 倍突发，最大 8 vCPU/32 GB）、会话上下文密钥（`aws:AgentCoreRuntimeSourceSid`）（S5、S6、S14）。
- **V2 快照的副作用，对我们有影响**（S20）：快照包含内存、文件和仍在运行的进程；快照前创建的随机数状态、时间戳、`time.monotonic()` 参考点、已打开的套接字都不会按会话刷新。我们的 `Engine.open()` 在 FastAPI lifespan 里打开 SQLite 连接并起 aiosqlite 线程，`mcp_pool.py` 用 `time.monotonic()` 记失败时间，`asyncio.timeout` 也基于单调时钟——这些要在"健康检查通过之后"才初始化，或用 warmup 钩子，否则行为未验证（未核实）。
- 每个会话默认 2 vCPU / 8 GB（V2 可选资源配置）（S6、S14）。

### 1.3 认证与"用户"

| 模式 | 做法 | 与 `X-User-Id` 的关系 | 来源 |
|---|---|---|---|
| IAM SigV4（默认） | 调用方用 AWS 凭据签名，调用 `InvokeAgentRuntime` | 浏览器一般没有 AWS 凭据，需要自己的后端（BFF）代签。后端可以带 `X-Amzn-Bedrock-AgentCore-Runtime-User-Id` 头（需额外 IAM 动作 `InvokeAgentRuntimeForUser`），V2 据此把会话固定给该用户；官方强调该头不核验身份，由调用方负责 | S5、S12 |
| JWT Bearer（`customJWTAuthorizer`：discovery URL、allowedAudience/Clients/Scopes、自定义声明） | 浏览器可直接带 token 访问 `https://bedrock-agentcore.{region}.amazonaws.com/runtimes/{ARN}/invocations`；V2 按 `iss` + `sub` 固定会话 | 要把 `Authorization` 加进 `requestHeaderAllowlist`，应用里自己解码取 `sub`（Runtime 已验签，文档说应用内可不再验）。浏览器直接调用是否有 CORS 限制：未核实 | S5、S12、S13 |
| 两种同时用 | 不支持，一个 runtime 只能二选一 | — | S12 |

- 任意（非受限）请求头都可以进允许列表，最多 20 个、每个值 ≤10 KB；`x-amz-*` 与大部分 `x-amzn-*` 受限，例外是 `X-Amzn-Bedrock-AgentCore-Runtime-Custom-*`（S13）。所以 `X-User-Id` **能**透传到容器里，但在 SigV4 模式下它由调用方（我们的 BFF）写，在 JWT 模式下浏览器自己能写——因此 JWT 模式下应改用 `sub`。
- 用户 id 字符集：我们要求 `[A-Za-z0-9_-]{1,64}`（`engine._ID`）。Cognito 的 `sub` 是带连字符的 UUID，可以；其它 IdP 可能含 `|`、`@`、`.`，需要映射或取哈希（未核实各 IdP 取值）。
- 官方建议在 Runtime 前面放 AgentCore Gateway 作为唯一入口，并用 `allowedWorkloadConfiguration`（JWT）或资源策略（SigV4）禁止绕过（S12、S28）。

### 1.4 与现有 SSE 协议、FastAPI 的兼容性

- **FastAPI 能原样跑**：官方"不用 AgentCore SDK"教程就是 FastAPI + Docker + ARM64 镜像 + `/invocations` + `/ping`（S19）。我们要加的只是这两个路由：`/ping` 在 `Engine._runs` 非空时返回 `HealthyBusy`；`/invocations` 做一个转发层（见方案 B）。
- **SSE 帧原样透传是可行的，但有两处未核实：**
  - `BedrockAgentCoreApp` 对每个 `yield` 的对象做 JSON 编码再包成 `data: {json}\n\n`（`_convert_to_sse`，S39）。如果直接 `yield` 我们已经编码好的帧会被二次编码，所以必须让 handler 返回 Starlette `StreamingResponse`（SDK 源码里"handler 返回 `Response` 则原样返回"，S39）；或者不用 SDK、直接用自己的 FastAPI（S19）。
  - 我们的响应头 `x-vercel-ai-ui-message-stream: v1` 是否经 Runtime 透传、AI SDK 前端是否依赖它：未核实。
- `GET /sessions/{id}/events`（`useChat` 的 `resumeStream` 用 GET）不是 `/invocations`，要么走会话端点，要么在 `/invocations` 里用 `{"op": "events"}` 复用并在前端 `transport.ts` 的统一 `fetch` 包装里把 GET 改成 POST（`playground/src/core/transport.ts` 里已有 `api.fetch(input, init)` 这个入口，只读确认，未改动）。

### 1.5 部署流程

- **官方现在的路径是 AgentCore CLI**：`npm i -g @aws/agentcore`（1.6.0）→ `agentcore create` → `agentcore add runtime --name X --language python --protocol HTTP [--platform-version V2] [--authorizer-type CUSTOM_JWT --authorizer-configuration ...] [--request-header-allowlist ...] [--filesystem-configurations ...]` → `agentcore build` → `agentcore deploy`（生成并部署 CDK；自动打开 CloudWatch Transaction Search）→ `agentcore invoke` / `agentcore status --json`。（S6、S12、S13、S37、S43）
- `bedrock-agentcore-starter-toolkit`（PyPI 0.3.14）：GitHub 仓库描述为"DEPRECATED — Do not use this toolkit. Use the AgentCore CLI instead"（S43）。不建议用。
- 已有 FastAPI 代码最直接的做法：自己写 Dockerfile（`FROM --platform=linux/arm64 ghcr.io/astral-sh/uv:python3.12-bookworm-slim`，官方示例用的是 3.11，我们的项目锁在 3.12）→ `docker buildx build --platform linux/arm64 --push` 到 ECR → boto3 `create_agent_runtime(agentRuntimeArtifact={"containerConfiguration": {"containerUri": ...}}, networkConfiguration={"networkMode": "PUBLIC"}, roleArn=..., lifecycleConfiguration=..., platformVersion="V2")` → 轮询 `get_agent_runtime` 到 `READY`（V2 创建/更新要几分钟）→ `invoke_agent_runtime`（S19、S6）。也可用 L1 CDK（`aws_bedrockagentcore`，S39 README 提到）。
- 镜像必须匹配 runtime 的 CPU 架构：默认 ARM64，V2 可选 x86_64，创建后不可改（S6）。我们依赖的 `pydantic-core`、`orjson` 等在 ARM64 上有没有现成 wheel：未核实，需要在 `buildx` 里实测。
- 2026-06-30 起，runtime 必须开 MMDSv2，否则调用返回 `ValidationException`（S17）。新建的 runtime 需要确认该设置。

### 1.6 定价与区域

- 价格（S21，页面未标区域）：microVM v2 ARM 消费型 $0.1276/vCPU-小时、$0.0169/GB-小时；承诺基线型 $0.0997、$0.0132；x86 消费型 $0.1505、$0.0199。按秒计、最少 1 秒；CPU 在等待 I/O（LLM、工具、数据库）时不计费；内存从 microVM 就绪到会话终止计费，V2 空闲 120 秒后回收内存，内存最低按 128 MB 计；ECR 另算；数据传输按 EC2 标准费率。
- 官方示例：每月 100 万个会话，每会话 60 秒活跃 CPU（1 vCPU）、内存 2–2.5 GB，约 $6,703（S21，仅示例假设）。
- Instances：EC2 费用 + 管理费（示例 12%）（S21）；每个会话一台 EC2，不适合聊天场景。
- 区域（S22）：V1 所有区域含中国和 GovCloud；V2 不含中国、GovCloud、旧金山、海得拉巴；Instances 不含中国。

### 1.7 对本项目的结论（有没有用 / 怎么接 / 改动面 / 风险）

- **有没有用**：能托管，但与现有架构不对口。适合"每会话一个干净、隔离的沙箱环境"的 Agent；我们是"单进程多用户 + 用户级共享状态"。
- **怎么接**：见方案 B。
- **改动面**：大。新增 `/ping`、`/invocations` 适配层；`server.py` 的用户识别改成取 JWT `sub`；`engine.py` / `sessions.py` / `mcp_credentials.py` / `attachments.py` 的存储搬离本地 SQLite；`/oauth/callback` 和会话列表等"非会话"路由搬到 Runtime 之外。
- **风险**：见下表。

#### 现有特性在 Runtime 的 session / microVM 模型下是否还成立

| 特性（现状） | 在 Runtime 下 | 依据 |
|---|---|---|
| 后台 Run：客户端断开不取消（`_Run` 在独立 `asyncio.Task`） | **成立**（同一台 microVM 内）。前提：`/ping` 在有 Run 时返回 `HealthyBusy`；Run 上限仍受 `run_timeout`（默认 600 秒）。流式连接 60 分钟、同步请求 15 分钟的上限限制的是单个连接，不是 Run 本身（推断；官方说法是"响应客户端后继续后台处理"） | S4、S10、S14 |
| 断线重连后 `GET /events` 从头重放（内存 `_Run.items`） | **条件成立**：必须路由到同一台 microVM（同一 `runtimeSessionId`）；`/events` 要走会话端点或 `/invocations` 复用；microVM 被回收（空闲 15 分钟无 `HealthyBusy`、8 小时到期、不健康）后缓冲丢失 | S5、S7、S8 |
| 进程重启后 `resume` 续跑（SQLite 检查点，`durability="sync"`） | **取决于检查点放哪**：本地盘随 microVM 清空；session storage（预览）可跨停止/恢复，但 runtime 版本更新或 14 天未调用就清空；EFS 上 SQLite WAL 不可用（S42）；外部库（Postgres / DynamoDB）才可靠 | S16、S42、S44 |
| 同一 Session 同时只有一个 Run（`_runs[session_id]`） | 只在"一个 `runtimeSessionId` 对应一个 lgagent 会话（或用户）"时成立；映射不唯一会双开 | S5 |
| 会话列表、归属认领（`sessions` 表跨会话） | 方案 B1（每会话一台 microVM）下**不成立**，要共享库；方案 B2（每用户一台）下对该用户成立 | S5 |
| MCP OAuth 回调（`McpPool._attempts` 内存） | **不成立**：浏览器重定向不带会话头，也不带认证，进不了特定 microVM；授权必须放到 Runtime 之外（或交给 Identity） | S7、S44 |
| 用户级工作区（同一用户所有会话共用） | 见 1.8 | S16 |
| 部署新版本时进行中的会话 | 继续用旧版，直到终止；session storage 被清空 | S9、S16 |

### 1.8 工作区与存储（Runtime 下）

- `filesystemConfigurations` 是**每个 runtime 一份**的配置：最多 5 项，其中 EFS 访问点最多 2 个、S3 Files 最多 2 个、托管 session storage 最多 1 个；挂载路径必须是 `/mnt/<一级目录>`（S16）。所以"每用户一个 EFS 访问点"在单个 runtime 上做不到。
- S3 桶挂载（Mountpoint）支持前缀里放 `{runtimeSessionId}`，按会话隔离；不支持原地编辑和追加（S16），文件工具的 `edit_file`、SQLite 都不能用它。
- 想做到"用户级"：要么整个 EFS/桶挂上、应用里按 `users/<id>/` 约束（隔离强度回到现在的应用层路径守卫），要么用 `runtimeSessionId = 用户`（方案 B2）并让 session storage / EFS 按用户分。IAM 上能否用会话 ID 前缀（而不是整个 ID）限定 S3 前缀：未核实（文档只展示用完整的 `${aws:AgentCoreRuntimeSourceSid}`，S5、S16）。
- 安全：microVM 内任何代码（包括 `run_shell` 启动的命令）可以读 MMDS 里的执行角色凭据，也能读到容器环境变量（比如模型 API Key）（S17）。**把 lgagent 放进 Runtime 并没有把不可信命令和 Agent 分开**；`InvokeAgentRuntimeCommand`/`Shell` 也是在同一个容器里执行（S18，沙箱调研已记录）。仍然需要 Code Interpreter（方案 A）。

## 2. AgentCore Gateway

- **是什么**：托管的"AI 网关"。MCP 目标（Lambda、API Gateway 阶段、OpenAPI、Smithy、现成 MCP Server、内置连接器如 Salesforce/Slack/Jira）聚合成一个虚拟 MCP Server；HTTP 目标（含 AgentCore Runtime）原样转发；推理目标把 LLM 请求路由到 Bedrock/OpenAI/Anthropic/任意 OpenAI 兼容端点（S23、S24、S28、S29）。
- **入站认证**：JWT（任何 OIDC 提供方）、IAM SigV4，或"只认证/不认证"（后者要自己用 Policy、拦截器 Lambda 或下游兜底）（S27）。
- **作为本项目的"全局 MCP Server"：可以，改动很小。**
  - 在 `agent-data/global/mcp.json` 加一条：`{"corp": {"transport": "streamable_http", "url": "https://<gateway-id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp", ...}}`（URL 格式见 S14；认证见下）。全局服务不走 `check_url` 的"公网 https"限制（该检查只对个人服务生效，`mcp_pool.py`）。
  - 认证对接，三种做法，都没有端到端验证（未核实）：
    1. JWT 网关 + 我们现有的 `"oauth": {"client_id": ..., "client_secret": ...}`（预注册客户端；`mcp_config._oauth`）。网关在 `/.well-known/oauth-protected-resource` 发布受保护资源元数据，401 时带 `WWW-Authenticate`（S27），符合 MCP SDK 的发现流程；是否能与 `mcp_oauth._Provider` 走通，要实测。
    2. IAM 网关：需要给 `streamable_http` 连接加一个 SigV4 的 `httpx.Auth`，`langchain-mcp-adapters` 的连接字典支持 `auth` 参数（`mcp_pool._Connection` 已经在用），属于新增代码。
    3. 静态 `Authorization` 头：只适合测试，令牌会过期。
  - 用户级别的权限：Gateway 的 Policy（Cedar/Dogwood）可按调用者身份和工具参数做授权（S38）；Gateway 工具列表对所有调用者相同，是否支持按用户过滤列表：未核实。
- **与 `mcp_pool` / `mcp_config` 的摩擦点**：
  - 工具名 `${target}___${tool}`（S26）。我们用 `tool_name_prefix=True`，最终名字为 `{服务名}_{target}___{tool}`；模型 API 与 `mcp_pool.TOOL_NAME` 限制 `[A-Za-z0-9_-]{1,64}`，超长的会被 `logger.warning(... skipped)` 丢掉。Gateway 自己的限制是 256 字符（可调；S14）。
  - 目标处于默认（DEFAULT）列表模式时，工具目录是同步出来的，工具变化后要调 `SynchronizeGatewayTargets`；V2 文档提醒"会变化的数据，比如 Gateway 的工具列表，应每个会话重新取"（S20、S25）。我们的 `McpPool` 在引擎生命周期内缓存工具，需要做失效策略，否则工具更新不可见（`_Connection._ready` 只在连接时取一次工具）。
  - 工具调用超时 15 分钟（不可调）；工具列表/调用速率 2000 TPS（S14）。远大于我们的 `tool_timeout=120`。
  - 价格：每 1,000 次 API 调用 $0.005；搜索 $0.025/千次；索引 $0.02/百个工具/月（S21）。
- **还有一个我们没问过的能力：推理目标（LLM 代理）。** Gateway 可以把 `/inference/v1/chat/completions` 路由到任意 HTTPS OpenAI 兼容端点，并把 API Key 放进凭据库，客户端只带 Gateway 令牌（S29）。这样 `DMXAPI_API_KEY` 可以不再放在 `lgagent` 进程环境里，而且可在 Gateway 统一挂 Guardrails/Policy（S29）。但是：能否正确透传 `reasoning_content`（`models.py` 里自定义子类依赖它）、能否接入 `dmxapi.cn`，未核实。
- **对本项目的结论**：值得接，作为"管理员管理的全局 MCP Server"的承载；个人 MCP 仍走现有 `McpPool`。风险：认证对接和工具名长度，两者都要先做 PoC。

## 3. AgentCore Identity

- **是什么**：工作负载身份目录 + 令牌库（Token Vault）+ 入站 JWT 授权器。入站：Runtime 和 Gateway 都用它验 JWT（S12、S27）。出站：为 Agent 取第三方的 OAuth 令牌或 API Key，支持 2LO（客户端凭据）、3LO（授权码，用户委托）、令牌交换（OBO）、私钥 JWT；自带 Google/GitHub/Slack/Salesforce/Atlassian 的预填提供方，也有可自定义的 OAuth2 提供方（S30、S31）。令牌用 KMS 加密存放，Agent 看不到刷新令牌（S30、S31）。
- **在自托管 Agent 里也能用**：文档说明工作负载身份"不论 Agent 跑在 Runtime、自托管还是混合环境"都可用（S30）。计费：通过 Runtime 或 Gateway 使用不另收费；其它情况每 1,000 次令牌/API Key 请求 $0.010（S21）。
- **3LO 流程与我们的 ADR 0001 同构**：`GetResourceOauth2Token` 返回授权地址和 `sessionUri` → 用户在浏览器同意 → 浏览器被重定向到**我们自己托管的 HTTPS 回调** → 回调里调 `CompleteResourceTokenAuth`，并证明"当前登录用户就是发起授权的用户"（S32）。授权地址和 session URI 10 分钟有效。授权仍然发生在 Run 之外，所以 ADR 0001 的取舍（不在 Run 里暂停等授权）不受影响。
- **与我们的授权/凭据存储能否取代或补充：**

| 我们现在的 | Identity 能做到吗 | 说明 |
|---|---|---|
| 令牌明文存 SQLite（README 已声明限制） | 能，且更好 | KMS 加密、审计、刷新令牌不出库（S30、S31） |
| 用户自己添加任意 URL 的个人 MCP + DCR | **不能** | 每个 OAuth 提供方要管理员先创建并在对方登记回调 URL；默认每账号每区域 50 个，可申请调高（S14、S32）。是否支持 DCR：未核实 |
| 每个用户对同一个 MCP Server 各有一个连接和一份授权 | 能（令牌按工作负载身份 + 用户 ID 绑定） | S12 |
| 回调不带用户头，凭一次性 `state` 找授权（`/oauth/callback`） | 不一样 | Identity 要求回调里校验用户登录会话（cookie），再调 `CompleteResourceTokenAuth`；我们的引擎没有"登录会话"，要由前面的网关/BFF 提供 |
| `mcp.needs_auth` 事件、Run 开头不连未授权服务 | 需自己保留 | Identity 只提供令牌，不提供这个 Run 级语义 |

- **建议**：不替换。只把"管理员定义的少数全局集成"可选地迁到 Identity（或 Gateway 的目标级 3LO，S25）；个人 MCP 的授权继续用现有实现，但可以顺手把 `mcp_credentials.py` 的明文存储改成加密（这是 README 里已知的限制，不一定需要 Identity）。
- 风险：Gateway 在用户未授权时对 MCP 客户端返回什么（是否是 URL elicitation 之类的标准错误）：未核实；`allowedResourceOauth2ReturnUrls` 要配到工作负载身份上（S32）。

## 4. AgentCore Memory

- **两种记忆**（S33）：短期记忆 = 会话内按序的事件（`CreateEvent`、`ListEvents`、`GetEvent`、`ListSessions`），事件保留 7–365 天；长期记忆 = 按"策略"（内置语义/偏好/摘要/情节，或覆盖/自管）从事件里异步抽取成记录，可按命名空间检索。未配策略就不抽取。
- **LangGraph 集成包**：`langgraph-checkpoint-aws` 1.3.1（Python ≥3.11，`langgraph>=1.0.0`，`langgraph-checkpoint>=3.0.0,<5`，`boto3>=1.43.64`；S1）里：
  - `AgentCoreMemorySaver(MEMORY_ID, region_name=...)`：检查点存成"blob 事件"；每次读写都**必须**在 config 里给 `thread_id`（映射成 Memory 的 `sessionId`）和 `actor_id`（S35）。
  - `AgentCoreMemoryStore(MEMORY_ID, region_name=...)`：`BaseStore` 实现，用于长期记忆的写入和语义检索。
  - 同一个包还有 `DynamoDBSaver`（带 S3 外溢）、`ValkeySaver`、`BedrockSessionSaver`（旧）（S35、S41）。LangChain 官方集成页的 AWS 条目列了 AgentCoreMemorySaver 和 Store（S41）。
- **最小用法**（示意，来自 S35 README）：

```python
from langgraph_checkpoint_aws import AgentCoreMemorySaver
checkpointer = AgentCoreMemorySaver(MEMORY_ID, region_name="us-west-2")   # 可加 checkpoint_format="snapshot"（实验性）
graph = builder.compile(checkpointer=checkpointer)
config = {"configurable": {"thread_id": "s1", "actor_id": "alice"}}      # 两个都必填
```

- **与本项目检查点的冲突点：**
  1. **线程 id 字符集**：`CreateEvent` 的 `sessionId` 模式是 `[a-zA-Z0-9][a-zA-Z0-9-_]*`，≤100 字符（S34）；子 Agent 的线程 `f"{session_id}:{subagent_id}"`（`subagent.py`）含 `:`，且 `engine._ID` 禁止 session id 含 `:` 正是为了避免串号。要换分隔方案（按文档推断，未实测）。
  2. **`actor_id` 必填**：`Engine._config` 只放 `thread_id`；所有 `aget_state`、`astream`、`aupdate_state` 的 config 都要补 `actor_id=user_id`。`adelete_thread(thread_id, actor_id="")` 的 `actor_id` 默认是空串，`delete_session` 现在没传（S36）。
  3. **直接 SQL**：`_backfill` 查 `checkpoints` 表、`delete_session` 用 `saver.conn`/`saver.lock`、三个存储类共用 `saver.conn`；换 saver 后这些全部失效。
  4. **保留期**：事件最长 365 天（S14、S34）。我们的会话没有过期（压缩也"检查点只增不减"，ADR 0003）。
  5. **读取代价**：默认格式（`legacy`）读最新检查点要扫整个线程，延迟随检查点数增长；`snapshot` 格式是实验性、不可回退（S35）。`durability="sync"` 每步落盘，写入量大：每 actor 每会话的 `CreateEvent` 限速，非对话载荷 10 TPS、对话载荷 5 TPS（检查点是 blob 载荷，按前者算，推断；S14、S36）；每个事件按 12 KB–64 KB 计 ingestion $1.00/GB、检索 $0.20/GB、存储 $0.10/GB-月（S21）。
  6. **异步**：所有 `a*` 方法是在线程池里跑同步实现（S36），不是原生异步。
  7. **区域**：中国区没有 Memory（S22）。
- **与"压缩/摘要"的关系**：不冲突，也不互相替代。我们的压缩是用户触发、结果是会话内一条可见的 `SystemMessage`（ADR 0003）；Memory 的长期记忆是跨会话、异步抽取、对用户不可见的"事实/偏好"。CONTEXT.md 特意把"记忆"列为 `摘要` 的避免用词——若采用 Memory，要在术语表里另起一个词。
- **对本项目的结论**：
  - 不用 `AgentCoreMemorySaver` 替换检查点。需要共享检查点时选 `DynamoDBSaver` 或 `langgraph-checkpoint-postgres` 3.2.1（S1、S35、S41），并同时把三张业务表迁过去。
  - 长期记忆（跨会话个性化）是**新功能**，可作为后期可选项：`AgentCoreMemoryStore` + 在 `guard`/`agent` 节点前后读写；需要产品先定义要记什么。

## 5. Code Interpreter 与 Browser（只补充新信息）

沙箱调研（S45）的结论仍然成立：Code Interpreter（自建 interpreter、VPC 模式、每用户 EFS 访问点）是承载 `run_shell` 的推荐方案。自 2026-12-09 以来本次读到的新信息：

- **Runtime 现在除了 `InvokeAgentRuntimeCommand`，还有 `InvokeAgentRuntimeCommandShell`**（WebSocket 交互式 shell，最多 10 个并发 shell/runtime，单连接 1 小时；限额见 S14）。仍然是在 Agent 自己的 microVM 里，不是隔离（S17、S18）。
- `bedrock-agentcore` 1.30.0 的 `CodeInterpreter.start()` 仍然只有 `identifier`、`name`、`session_timeout_seconds` 参数，没有 `filesystemConfigurations`（读 main 分支源码；S39 路径下 `tools/code_interpreter_client.py`）。要挂 EFS 仍需直接用 boto3。
- Runtime 的 microVM 不预装 `git`/`npm`/语言运行时，要进镜像或运行时安装（S18）——这是自带镜像的 Runtime 与 Code Interpreter 的差别（后者无自带镜像选项，见 S45）。
- 区域：内置工具在中国区可用；Runtime V2、Memory 不可用（S22）。
- Browser：与本项目当前功能无关，不展开。

## 6. Observability、Policy、Evaluations 与其它组件

- **Observability**：基于 OpenTelemetry，数据落在你账号的 CloudWatch（GenAI 可观测性页面、Transaction Search）。计费按 CloudWatch（S21、S37）。
  - **Runtime 托管的 Agent**：容器里加 `aws-opentelemetry-distro`（0.24.0），入口用 `opentelemetry-instrument python main.py`；Agent 框架需自己发 trace（LangChain/LangGraph 可用 `opentelemetry-instrumentation-langchain` 0.63.1，或 OpenInference 的 `openinference-instrumentation-langchain` 0.1.91；文档列出支持 OpenInference、OpenLLMetry、OpenLit、Traceloop；S37）。
  - **自托管 Agent（方案 C）**：同样可用，设环境变量 `AGENT_OBSERVABILITY_ENABLED=true`、`OTEL_PYTHON_DISTRO=aws_distro`、`OTEL_PYTHON_CONFIGURATOR=aws_configurator`、`OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`、`OTEL_RESOURCE_ATTRIBUTES=service.name=...`，并给出日志组/流头；按 `session.id` baggage 关联多次调用（S37）。有 EKS 的官方样例（S37 里的链接）。
  - **依赖冲突风险**：`aws-opentelemetry-distro` 0.24.0 把 `opentelemetry-api` 钉死为 `==1.45.2`，而 `uv.lock` 里是 1.46.1（S1、S44）；`uv lock` 能不能解析，本次未验证（未核实）。
  - **隐私**：span 里可能含提示词和工具参数；官方建议过滤敏感数据，CloudWatch 有 PII 屏蔽（另计费）（S37）。
  - 与我们现有日志习惯（"日志不含请求头"、错误只记类型名）要对齐，需要定义哪些属性不上报（未核实 LangChain 自动埋点默认会不会记录消息正文）。
- **Evaluations**：对 Strands 或 LangGraph 的会话/trace/span 做 LLM-as-judge 打分（在线/按需/批量/数据集）；中国区不可用（S22、S38）。可作为 `tests/eval_topics.py` 之外的补充，非必要。
- **Policy**：Cedar/Dogwood 策略，拦截经 Gateway 的每次工具调用（S38）。只在用了 Gateway 才有意义。话题限制（`docs/research/nemo-guardrails.md`）是另一类需求，Gateway 的 Guardrails 挂载是并列的选项，本次不评估。
- **Harness**（托管 Agent 循环，一次 API 调用定义模型、提示、工具）：会取代我们的 LangGraph 图（话题限制、Form 的 `interrupt`、Subagent、续跑都要重做），**不适用**（S2）。
- **Registry、Payments、Optimization**：与当前范围无关。

## 7. 与 LangGraph 的官方集成方式

### 7.1 包与版本

| 包 | 版本（日期） | 用途 | 与 `uv.lock` 的关系（只比对了元数据，没运行 `uv lock`） |
|---|---|---|---|
| `bedrock-agentcore` | 1.30.0（2026-12-01） | `BedrockAgentCoreApp`、`CodeInterpreter`、Memory/Identity 客户端；`[langgraph]` extra 带 `langgraph>=1.0.0`、`langchain>=1.0.0`、`langchain-mcp-adapters>=0.1.0`、`httpx` | 需 `boto3>=1.44.15`；`pydantic<2.41.3`（锁里 2.14.4，满足）、`starlette>=0.46.2`、`uvicorn>=0.34.2`、`websockets>=13` 均满足；会新增 boto3/botocore |
| `langgraph-checkpoint-aws` | 1.3.1（2026-12-08） | `AgentCoreMemorySaver`、`AgentCoreMemoryStore`、`DynamoDBSaver`、`ValkeySaver` | Python ≥3.11，`langgraph-checkpoint<5,>=3`（锁里 4.3.2，满足）；需 `boto3>=1.43.64` |
| `langchain-aws` | 1.10.2（2026-12-08） | `ChatBedrockConverse` 等 Bedrock 模型；`create_code_interpreter_toolkit` | **要求 `langchain-core>=1.9.1`，锁里是 1.9.0**，需升级 |
| `langchain-agentcore-codeinterpreter` | 0.0.7 | Deep Agents 的沙箱后端 | 依赖 `deepagents>=0.5.6`，沙箱调研已说明不建议用 |
| `aws-opentelemetry-distro` | 0.24.0 | ADOT，可观测性 | 钉死 `opentelemetry-api==1.45.2`，与锁里 1.46.1 不同 |
| `bedrock-agentcore-starter-toolkit` | 0.3.14 | 已弃用 | 不要用 |

- 我们的模型调用仍是 `langchain-openai`（`ChatOpenAI` + OpenAI 兼容端点），**不需要** `langchain-aws`，除非要改用 Bedrock 模型。Gateway 文档里有一个 Bedrock 的 OpenAI 兼容端点示例（`https://bedrock-mantle.us-east-1.api.aws`，S29），能否让现有 `ChatOpenAI` 直接指过去：未核实。

### 7.2 `BedrockAgentCoreApp` 写法（示意）

```python
from bedrock_agentcore.runtime import BedrockAgentCoreApp
app = BedrockAgentCoreApp()          # 继承自 Starlette，自带 POST /invocations、GET /ping、/ws（S39）

@app.entrypoint                      # 可同步/异步，可接收 (payload, context)
async def invoke(payload, context):  # context.session_id、context.request_headers（只有 Authorization 和 X-Amzn-Bedrock-AgentCore-Runtime-Custom-*）
    async for mode, chunk in graph.astream({"messages": [...]}, config, stream_mode=["messages", "updates"]):
        yield {"mode": mode, "chunk": str(chunk)}     # 每个 yield 被编码成 `data: {json}\n\n`（S11、S39）

app.run()                            # 默认 8080
```

- 流式写法的官方例子用的是 Strands 的 `agent.stream_async`（S11）；我读到的官方 LangGraph 托管示例（S46 和样例仓库的 `02-langgraph-bedrock`）都是非流式的 `graph.invoke`。上面的 `astream` 写法是我按 SDK 行为推出来的，没有官方 LangGraph 流式样例（未核实）。
- 返回 `Response`（包括 `StreamingResponse`）会被原样返回；生成器会被逐项 JSON 化（S39）。
- `app.add_async_task(...)` / `complete_async_task(...)`、`@app.ping`、`@app.async_task` 管理 `HealthyBusy`（S10、S39）。对我们：用 `@app.ping` 返回"`Engine._runs` 非空 → `HealthyBusy`"。
- V2 才有的 `warmup` 钩子（`HookConfig`）：在快照前做初始化（S20、S39）。
- 官方 LangGraph 样例：
  - 托管：`awslabs/amazon-bedrock-agentcore-samples` → `01-features/02-host-your-agent/01-runtime/01-hosting-agents/01-http-protocol/02-langgraph-bedrock/`（S40）
  - 检查点：`01-features/04-manage-context-of-your-agent/memory/01-short-term-memory/examples/single-agent/with-langgraph-agent/math-agent-with-checkpointing.py`
  - 长期记忆：`.../02-long-term-memory/examples/single-agent/with-langgraph-agent/`
  - 可观测性：`03-integrations/agentic-frameworks/langgraph/observability/`

### 7.3 不用 `BedrockAgentCoreApp`、自带 FastAPI 容器：可行

- 官方有专门教程（S19）：FastAPI，`POST /invocations`、`GET /ping`，`0.0.0.0:8080`，ARM64 镜像；还说明"也可用于用 AgentCore Python SDK 构建的 Agent"。
- 我们的 `create_app()` 已是 FastAPI（ADR 0003），所以只需：
  1. 加 `GET /ping`（`{"status": "Healthy"}`，有 Run 时 `HealthyBusy`）。
  2. 要么配 `protocolConfiguration.path` 指向一个现有的固定路由，要么加 `POST /invocations` 作为转发层（见方案 B）。
  3. `lgagent serve --host 0.0.0.0 --port 8080`（现有 CLI 支持）。
- SDK 带来的额外价值很小（请求上下文、会话 ID 头解析、`HealthyBusy` 管理、warmup 路由）；这些自己写不超过几十行，但要小心 V2 快照的约束（S20）。

## 8. 针对本项目的接入方案

下文"工作量"为我的估算（人日，一人熟悉代码），不是来源。

### 方案 A：只把 `run_shell` 换成 Code Interpreter（引用沙箱调研）

```
浏览器 ─▶ 现有网关(认证,写 X-User-Id) ─▶ lgagent serve（单进程，SQLite，不变）
                                            │  文件工具：host 目录 / EFS 挂载，不变
                                            └─ run_shell ──boto3──▶ AgentCore Code Interpreter
                                                                    (每用户一个 session + 该用户 EFS 访问点)
```

- **要改的文件**：`workspace.py`（抽出执行接口，保留 `shlex.split`、白名单、输出截断、`[exit code N]`/`[timed out ...]` 文案）、新增 `agentcore_exec.py`（会话映射、重试）、`catalog.py`（配置开关）、`tests/`（假客户端）。细节见沙箱调研"需要改的代码"。**约 3–5 人日（估算）。**
- **对现有特性的影响**：SSE 协议、多用户模型、后台 Run、SQLite 持久化**都不变**（只换一个工具的后端）。
- **安全边界**：不可信命令在独立 microVM，模型 API Key 不在沙箱里；**这是三个方案里唯一真正把 Agent 与不可信命令分开的部分**。
- **成本与运维**：Code Interpreter 按活跃 CPU/内存计费（$0.0895/vCPU-小时、$0.00945/GB-小时；S21）；`InvokeCodeInterpreter` 30 TPS/账号（沙箱调研）。
- **主要风险**：沙箱调研列出的那些（`executeCommand` 经 bash、不能自带镜像、每用户 IAM 并集、冷启动未知、区域）。

### 方案 B：把整个 `lgagent` 以容器部署到 AgentCore Runtime

两种会话映射：**B1**（`runtimeSessionId` = lgagent Session，每个对话一台 microVM）和 **B2**（`runtimeSessionId` = 用户，一个用户一台 microVM，里面装该用户的全部对话）。B2 对现有代码的破坏小得多，下面按 B2 写。

```
浏览器 ─JWT─▶ BFF（API Gateway/ALB+Lambda 等，常驻，负责：会话列表、MCP 授权回调、把请求转成 InvokeAgentRuntime）
                 │  控制面路由：GET /sessions、/mcp、/oauth/callback（Runtime 外，常驻）
                 │  数据面：POST /invocations {"op": "chat"|"events"|"resume"|"interrupt"|"form_reply"|...}
                 ▼   runtimeSessionId = "lgagent-<user>"（须 33–100 字符，短用户 id 要补齐或加盐哈希）
        AgentCore Runtime（V2，每用户一台 microVM）
            lgagent（FastAPI :8080，/ping /invocations，Engine 在里面）
              ├─ 检查点 + sessions + credentials：外部库（Aurora/DynamoDB，不是本地 SQLite）
              ├─ 工作区：session storage（预览）或 EFS（整盘挂，应用内按用户目录约束）
              └─ run_shell：仍要 Code Interpreter（方案 A），否则命令和模型密钥同处一台 microVM
```

- **要改的文件与工作量（估算 15–30 人日，且取决于数据库选择）**：
  - `server.py`：新增 `/ping`、`/invocations` 适配（把 `op` 分派到现有 handler，保持 `_sse` 输出不变）；`_guarded` 改成从 JWT `sub` 取用户，并校验 `engine._ID` 字符集。约 3 人日。
  - `engine.py`、`sessions.py`、`mcp_credentials.py`、`attachments.py`：存储抽象。现在它们共享 `saver.conn`、直接查 `checkpoints` 表；改成 Postgres（`langgraph-checkpoint-postgres` 3.2.1）或 DynamoDB（`DynamoDBSaver`），三张表另建。这是最大的一块，约 8–15 人日。
  - `mcp_pool.py` / `catalog.py`：授权拆出 Runtime（回调在 BFF 或 Identity）；连接池每 microVM 一份，要处理 microVM 回收后重连。约 4–6 人日。
  - `workspace.py`：工作区路径指向挂载点；多用户隔离靠应用层路径守卫。约 1–2 人日。
  - Dockerfile（ARM64）、ECR、CDK/CLI 部署、IAM、BFF。约 4–6 人日。
  - playground `transport.ts`：把 `GET /events` 等改写为 `POST /invocations`。约 1–2 人日。
- **对现有特性的影响**：
  - **SSE 协议**：字节流可以保持（返回 `StreamingResponse`）；响应头是否透传、前端是否依赖：未核实。
  - **多用户模型**：JWT 模式下身份由 IdP 保证（比现在"调用方说了算"强），V2 会话固定（`sub`+`iss`）额外保证"别人拿到你的会话 ID 也进不去"（S5）；代价是用户 id 要映射成 `[A-Za-z0-9_-]{1,64}`。
  - **后台 Run / 重连 / 续跑**：见 1.7 的表。B2 下，同一用户的所有会话在同一台 microVM，`_runs` 和 `GET /events` 对该用户成立；microVM 回收（空闲 15 分钟、8 小时）后只能靠外部库续跑。
  - **SQLite 持久化**：不再成立，必须外置（S42：WAL 不能放网络文件系统；S16：session storage 是预览版且会被清空）。
- **安全边界**：Agent 与 `run_shell` 默认在同一台 microVM（MMDS 凭据、环境变量都可读；S17）；需要同时做方案 A 才分离。microVM 之间是强隔离（S5），这对"用户 A 的命令碰不到用户 B"是实质提升（对比现状的"白名单不是沙箱"）。
- **成本与运维**：Runtime 按消费计费（$0.1276/vCPU-小时 + $0.0169/GB-小时，等待 I/O 时 CPU 不计费；S21）；还要 BFF、外部数据库、ECR、NAT/VPC 等的费用；运维面增加一个 BFF 和一个数据库，减少"自己管 EC2"。配额：活跃会话 5000/2500、新建会话 25 TPS（S14）。
- **主要风险**：
  - 改动面大，且会改变架构（会话 = 进程 → 外部库）；
  - V2 快照与 `Engine.open()` 的交互未验证；
  - 浏览器 → Runtime 的 JWT 直连 CORS、响应头透传未核实；
  - 工作区隔离回到应用层；
  - 区域：中国区只有 V1（无会话固定、无钩子），且无 Memory（S22）；
  - Runtime 绑定带来 AWS 专有部署，回退到自托管要再改一次。

### 方案 C：在 ECS/Fargate/EC2 上自部署 `lgagent`，按需用 AgentCore 的 Gateway / Identity / Memory / Observability

```
浏览器 ─▶ 认证网关（ALB + Cognito/OIDC，写 X-User-Id） ─▶ lgagent serve（单个任务/实例，沿用现有 SQLite）
                                                           │ 数据卷：单机块存储/实例盘（WAL 不能放 EFS，S42）
                                                           ├─ run_shell ──▶ AgentCore Code Interpreter（方案 A）
                                                           ├─ global/mcp.json ──▶ AgentCore Gateway（全局 MCP，可选）
                                                           ├─ OTEL ──▶ ADOT ──▶ CloudWatch GenAI 可观测性
                                                           └─ （可选）Identity 令牌库 / Memory 长期记忆
```

- **要改的文件与工作量（估算 6–12 人日，不含方案 A 的 3–5 人日）**：
  - 部署：Dockerfile（任意架构，不受 ARM64 限制）、ECS/EC2 定义、负载均衡。2–4 人日。
  - 可观测性：`pyproject.toml` 加 `aws-opentelemetry-distro`、`opentelemetry-instrumentation-langchain`（或 OpenInference 版），启动命令改为 `opentelemetry-instrument lgagent serve`，环境变量见 6 节。1–2 人日，先做依赖解析试验（`opentelemetry-api` 钉版问题）。
  - Gateway：`global/mcp.json` 加一条；认证对接按 2 节三种做法之一做 PoC；`mcp_pool` 工具缓存失效策略（可选）。2–4 人日。
  - 工具名长度：Gateway 的 `target` 名取短；或放宽 `mcp_pool.TOOL_NAME` 之前先确认模型 API 的 64 字符限制（README 写明是模型 API 要求）。
  - 令牌加密（可选）：`mcp_credentials.py`，用 KMS/Secrets Manager 加密，或接 Identity 令牌库（仅限全局集成）。2–4 人日。
- **对现有特性的影响**：
  - SSE 协议、多用户模型（`X-User-Id` 仍由前置网关写入）、后台 Run、断线重连、SQLite 持久化：**全部保持不变**（仍是单进程，源码里本来就写明 `_runs` 只在单进程有效）。
  - 水平扩展：此方案**不解决**。想多实例，需要 Postgres/DynamoDB 作检查点 + 会话粘性（ALB 按会话 ID）或共享的 Run 总线，那是另一个独立的改造。
- **安全边界**：与方案 A 相同——靠 Code Interpreter 把不可信命令移出 Agent 进程；Agent 服务器上的 `DMXAPI_API_KEY` 不在沙箱里。若不接 A，`run_shell` 仍然不是沙箱（README 已写明）。
- **成本与运维**：计算按你选的 ECS/EC2 价目表（本文未核实，另算）；Gateway 按调用计费（$0.005/千次）；可观测性按 CloudWatch；Identity 若通过 Gateway 使用则不另收费（S21）。运维面：自己管任务、卷、备份、证书；AgentCore 的部分都是托管。
- **主要风险**：
  - 单点（单进程、单卷）；SQLite 备份和卷故障要自己处理；
  - Gateway 认证对接与工具名长度未验证；
  - ADOT 依赖钉版；
  - 区域：中国区无 Memory、Policy、Evaluations。

### 对比表

| 维度 | A：仅 Code Interpreter | B：整体上 Runtime（B2） | C：自部署 + 按需 AgentCore |
|---|---|---|---|
| 工作量（估算） | 3–5 人日 | 15–30 人日（+A） | 6–12 人日（+A） |
| SSE 协议 | 不变 | 字节流可保持；头透传未核实；`/events` 要改写 | 不变 |
| 多用户模型 | 不变 | JWT `sub`（更强）+ 会话固定（仅 V2） | 不变（仍信任网关写的头） |
| 后台 Run / 重连 | 不变 | 同一台 microVM 内成立；回收后靠外部库 | 不变 |
| SQLite | 不变 | 必须外置 | 不变（单机块存储，EFS 不行） |
| Agent 与不可信命令是否分离 | **是** | 否（需叠加 A） | **是**（叠加 A） |
| 水平扩展 | 否 | 是（平台管） | 否（要另外改造） |
| 新增托管依赖 | 1（Code Interpreter） | Runtime、BFF、数据库、ECR | Code Interpreter，可选 Gateway/Identity/Memory/可观测性 |
| 区域限制 | 中国区可用 | 中国区只有 V1 | 取决于所选组件 |
| 主要风险 | 见沙箱调研 | 架构变更、V2 快照、CORS | 单点、认证对接、依赖钉版 |

### 推荐方案与分阶段迁移

**推荐：C，且第一步就是 A。** 理由：A 解决现在唯一没解决的安全问题；Observability 和 Gateway 是即插即用、可逆的；B 要付出重构存储和 API 形状的代价，换来的是水平扩展与托管，而本项目目前还是单进程 PoC，且 README 对部署形态的描述就是"单进程 + 前置网关"。

1. **阶段 0（0.5–1 周）：确认前提。**
   - 确认部署区域（中国区的限制见结论摘要第 7 点和 S22）与模型端点可达性（`dmxapi.cn`）。
   - 试解析依赖：`uv add boto3 aws-opentelemetry-distro`（不提交），看 `opentelemetry-api` 钉版和 `langchain-core>=1.9.1` 是否冲突。
   - 账号、IAM、CloudTrail 数据事件、成本预算。
2. **阶段 1：方案 A（Code Interpreter）。** 按沙箱调研做；出口标准：真实子进程测试仍过、`AgentCoreExecutor` 的假客户端测试过、模型密钥不在沙箱里的断言。
3. **阶段 2：Observability。** 先在测试环境接 ADOT；确认 span 里不含消息正文或可屏蔽；在 CloudWatch 能按 `session.id` 看到一个 Run 的 LangGraph 步骤。出口标准：一个带 Subagent 和 Form 的 Run 能在 GenAI 可观测性页面看到完整链路。
4. **阶段 3：Gateway 作为全局 MCP。** 先 PoC 认证（2 节三种做法选一种）和工具名长度；把 1~2 个内部 API/Lambda 作为目标；`global/mcp.json` 加一条。出口标准：用户在 playground 里看到这些工具、授权/令牌过期行为符合 ADR 0001。
5. **阶段 4（可选）：令牌加密 / Identity。** 先决定：只加密（改 `mcp_credentials.py`），还是把管理员定义的全局集成迁到 Identity。个人 MCP 不迁。
6. **阶段 5（可选）：Memory 长期记忆、Evaluations。** 只有产品明确要"跨会话个性化"才做；术语表先加词；不替换检查点。
7. **阶段 6（仅当需要托管的水平扩展时）：评估 B2。** 前置工作：存储外置（Postgres/DynamoDB）、`/ping` + `/invocations` 适配、BFF、JWT；先在 V2 区域做 PoC，验证快照与 `Engine.open()`、响应头透传、CORS、一个用户一台 microVM 的并发和成本。

### 需要你先决定的事

- **部署区域**（是否中国区）。这决定 Runtime V2、Memory、Policy 是否可用。
- **是否需要水平扩展或多实例**。需要则 B2 或"C + 外置检查点 + 会话粘性"二选一。
- **个人 MCP（任意 URL + DCR）是否保留**。保留则 Identity 只能补充，不能取代。
- **是否接受 `run_shell` 经 bash**（沙箱调研已提出）。
- **是否要用 Gateway 代理模型**（密钥集中；`reasoning_content` 透传未验证）。

## 风险与限制（跨方案）

- **SQLite + WAL + 网络文件系统**：已装的 `langgraph-checkpoint-sqlite` 3.1.3 在 `aio.py` 里执行 `PRAGMA journal_mode=WAL`（S44），SQLite 官方明确"WAL 不能用于网络文件系统，所有进程必须在同一主机"（S42）。凡是想把 `sessions.db` 放 EFS/S3 挂载上的做法都不可行。
- **文档变化很快**：AgentCore 在 2026 年新增了 V2、Instances、会话端点、Harness、Strands Box、MMDSv2 强制等；本文读到的页面不少带"预览"标记（session storage、PUBLIC 模式的 EFS/S3 Files、JWT-SVID）。采用前要重读相关页面。
- **配额**：Runtime 新建会话 25 TPS、数据面 1000 TPS、活跃会话 5000/2500（S14）；Memory 的 `CreateEvent` 每 actor 每会话 5–10 TPS（S14）；Code Interpreter 的限速见沙箱调研。
- **成本口径**：价格页未标区域，中国区另有价格页（S21）；示例成本均为官方示例的假设值。
- **安全共担**：在 microVM 里执行的命令由我们负责（S17、S18）；`InvokeAgentRuntimeForUser` 头不核验身份，需 IAM 限制谁能用（S12）。
- **术语**：CONTEXT.md 里 **工作区** 明确"不等于沙箱"；Code Interpreter 引入"沙箱"概念，需在术语表里说明与工作区的关系（沙箱调研已有同样提醒）。

## 来源列表

访问日期均为 2026-12-10。文档类来源均为 `docs.aws.amazon.com/bedrock-agentcore/latest/devguide/` 下的页面（下面只写页面名）。

- **S1 PyPI / npm 元数据**：`https://pypi.org/pypi/<包名>/json`，包括 `bedrock-agentcore`、`bedrock-agentcore-starter-toolkit`、`langchain-aws`、`langgraph-checkpoint-aws`、`langchain-agentcore-codeinterpreter`、`aws-opentelemetry-distro`、`opentelemetry-instrumentation-langchain`、`openinference-instrumentation-langchain`、`langgraph`、`langgraph-checkpoint`、`langgraph-checkpoint-postgres`、`langchain-mcp-adapters`、`langchain-openai`、`boto3`；npm：`https://registry.npmjs.org/@aws/agentcore/latest`。
- **S2 AgentCore 总览（含 Harness）**：`.../what-is-bedrock-agentcore.html`。
- **S3 Runtime 服务契约（协议对比、保留端口）**：`.../runtime-service-contract.html`。
- **S4 HTTP 协议契约（`/invocations`、`/ping`、`HealthyBusy`、错误码）**：`.../runtime-http-protocol-contract.html`。
- **S5 会话与会话固定**：`.../runtime-sessions.html`。
- **S6 Runtime 工作原理（平台版本、CPU 架构、资源配置、快照）**：`.../runtime-how-it-works.html`。
- **S7 会话端点（`allowedPorts`）**：`.../runtime-session-endpoints.html`。
- **S8 自定义服务端口与调用路径**：`.../runtime-configure-invocation.html`。
- **S9 生命周期设置**：`.../runtime-lifecycle-settings.html`。
- **S10 异步与长时任务**：`.../runtime-long-run.html`。
- **S11 流式响应**：`.../response-streaming.html`。
- **S12 入站/出站认证（JWT、SigV4、User-Id 头、限定网关）**：`.../runtime-oauth.html`。
- **S13 自定义请求头透传**：`.../runtime-header-allowlist.html`。
- **S14 配额**：`.../bedrock-agentcore-limits.html`（Runtime、Memory、Identity、Gateway 各节）。
- **S15 Instances 计算类型**：`.../runtime-instances-how-it-works.html`。
- **S16 Runtime 文件系统配置（session storage、EFS、S3 Files、S3 桶）**：`.../runtime-filesystem-configurations.html`。
- **S17 Runtime 安全最佳实践（MMDS、命令执行、MMDSv2）**：`.../runtime-security-best-practices.html`。
- **S18 Runtime 执行 shell 命令**：`.../runtime-execute-command.html`。
- **S19 不用 CLI 自行部署（FastAPI + Docker）**：`.../getting-started-custom.html`。
- **S20 为 Runtime V2 优化（快照、预热钩子、单调时钟）**：`.../runtime-v2-optimize.html`。
- **S21 定价**：`https://aws.amazon.com/bedrock/agentcore/pricing/`。
- **S22 支持的区域**：`.../agentcore-regions.html`（按列解析表格，中国（北京/宁夏）列：Runtime V1、Gateway、Identity、内置工具、Observability 为 Yes；Runtime V2、Instances、Memory、Policy、Evaluations 为 No）。
- **S23 Gateway 总览**：`.../gateway.html`。
- **S24 Gateway 目标类型**：`.../gateway-supported-targets.html`、`.../gateway-targets-mcp.html`。
- **S25 MCP Server 目标（列表模式、同步、3LO）**：`.../gateway-target-MCPservers.html`。
- **S26 Gateway 工具命名**：`.../gateway-tool-naming.html`。
- **S27 Gateway 入站认证**：`.../gateway-inbound-auth.html`。
- **S28 Runtime 作为 Gateway 的 HTTP 目标**：`.../gateway-target-http-runtime.html`。
- **S29 推理目标**：`.../gateway-targets-inference.html`、`.../gateway-target-inference-provider.html`。
- **S30 Identity 功能**：`.../identity.html`、`.../key-features-and-benefits.html`。
- **S31 凭据提供方**：`.../identity-outbound-credential-provider.html`、`.../resource-providers.html`。
- **S32 OAuth 授权 URL 会话绑定**：`.../oauth2-authorization-url-session-binding.html`。
- **S33 Memory**：`.../memory.html`、`.../memory-types.html`、`.../memory-strategies.html`。
- **S34 `CreateEvent` API**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_CreateEvent.html`。
- **S35 `langgraph-checkpoint-aws` README**：`https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/langgraph-checkpoint-aws/README.md` 与 `.../langgraph_checkpoint_aws/checkpoint/agentcore/README.md`（main 分支；发布 1.3.1 于 2026-12-08，由 GitHub releases API 确认）。
- **S36 `AgentCoreMemorySaver` 源码**：`.../langgraph_checkpoint_aws/checkpoint/agentcore/saver.py`、`helpers.py`（main 分支，版本对应 1.3.1 附近，未逐一核对）。
- **S37 Observability**：`.../observability.html`、`.../observability-get-started.html`、`.../observability-configure.html`。
- **S38 Evaluations、Policy**：`.../evaluations.html`、`.../policy.html`。
- **S39 `bedrock-agentcore` SDK**：PyPI 描述（1.30.0）、`https://raw.githubusercontent.com/aws/bedrock-agentcore-sdk-python/main/src/bedrock_agentcore/runtime/app.py`（`BedrockAgentCoreApp`、`_handle_invocation`、`_convert_to_sse`）、`.../tools/code_interpreter_client.py`（main 分支）。
- **S40 官方样例仓库**：`https://github.com/awslabs/amazon-bedrock-agentcore-samples`（路径见 7.2；用 GitHub tree API 确认存在）。
- **S41 LangChain 官方文档**：`https://docs.langchain.com/oss/python/integrations/providers/aws.md`、`.../integrations/checkpointers/index.md`。
- **S42 SQLite 官方文档（WAL 与网络文件系统）**：`https://www.sqlite.org/wal.html`。
- **S43 starter toolkit 与新 CLI**：GitHub API `https://api.github.com/repos/aws/bedrock-agentcore-starter-toolkit`（description 为 DEPRECATED）、`https://api.github.com/repos/aws/agentcore-cli/releases/latest`（v1.6.0，2026-12-02）。
- **S44 项目文件（只读）**：`CONTEXT.md`、`README.md`、`docs/adr/*.md`、`src/lgagent/*.py`、`pyproject.toml`、`uv.lock`、`.venv/.../langgraph/checkpoint/sqlite/aio.py`（确认 WAL）、`playground/src/core/transport.ts`（仅读）。
- **S45 本仓库已有调研**：`docs/research/aws-sandbox.md`（2026-12-09）、`docs/research/nemo-guardrails.md`。
- **S46 使用任意 Agent 框架（含 LangGraph 示例）**：`.../using-any-agent-framework.html`。

## 未核实事项汇总

- Runtime / V2：
  - `Engine.open()`（SQLite 连接、aiosqlite 线程、`time.monotonic()` / `asyncio.timeout`）在 V2 快照/恢复下是否正常。
  - 会话端点和 `requestHeaderAllowlist` 在 V1（中国区只有 V1）是否可用。
  - 响应头（`x-vercel-ai-ui-message-stream`）是否透传，AI SDK 前端是否依赖它。
  - 浏览器直接带 JWT 调用 `InvokeAgentRuntime` 的 CORS 行为。
  - 应用是否能看到 `X-Amzn-Bedrock-AgentCore-Runtime-User-Id` 头本身。
  - 客户端断开 `InvokeAgentRuntime` 流时平台是否会中断容器里的处理（文档只说"响应客户端后继续后台处理"）。
  - ARM64 上我们所有依赖是否有现成 wheel。
  - 按会话 ID **前缀**（而不是完整 ID）限定 S3 前缀的 IAM 写法。
- session storage（预览）是否适合 SQLite WAL（是否支持共享内存映射和字节范围锁）。
- AgentCore Memory：`sessionId` 不允许 `:` 对子 Agent 线程的具体影响（按 API 文档推断，未实测）；`adelete_thread` 在 `actor_id=""` 时的行为；`checkpoint_format="snapshot"` 的稳定性。
- Gateway：JWT/IAM 入站与我们 `oauth`/SigV4 的端到端对接；用户未授权 3LO 时返回给 MCP 客户端的形式；工具列表能否按用户过滤；能否经推理目标接入 `dmxapi.cn` 并保留 `reasoning_content`；Bedrock 的 OpenAI 兼容端点能否被 `ChatOpenAI` 直接使用。
- Identity：OAuth2 凭据提供方是否支持动态客户端注册（DCR）。
- 依赖解析：`aws-opentelemetry-distro` 0.24.0 的 `opentelemetry-api==1.45.2` 钉版与锁里 1.46.1、`langchain-aws` 对 `langchain-core>=1.9.1` 的要求，本次只比对了元数据，没有运行 `uv lock`。
- 可观测性：LangChain 自动埋点默认是否记录消息正文、LangGraph 节点级 span 的呈现效果。
- 定价：价格页未标区域，中国区价格单独（未读 amazonaws.cn）；Fargate/EC2/Aurora/DynamoDB/ECR/CloudWatch 的价格本文未查。
- `bedrock-agentcore-starter-toolkit` 的功能与 CLI 是否完全对应（已弃用，未细看）。
