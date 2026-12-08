# 用 Vercel AI SDK 复刻 langgraph-poc 的可行性调研

- 调研日期：2026-12-07（下文所有来源均在该日访问）
- 本仓库 commit：`c5b75efcc7373217baaeba8c0e1281babe528dc4`
- AI SDK 版本：`ai@7.1.1`（npm，`engines.node >=22`，S24）；`@ai-sdk/mcp@2.0.110`（S25）；`@ai-sdk/workflow@2.0.123`，peer `workflow@^5.1.0`（S26）。官方文档为 v7 版本（S21 引用 `/v7/docs`）。
- 说明：任务中提到的 `worker.py` 在仓库中不存在，只有残留的 `src/lgagent/__pycache__/worker.cpython-312.pyc`，因此不做分析。
- 凡无法从官方资料或源码确认的，标注"未验证"；由资料推断的，标注"推断"。外部来源见第 5 节，本地来源用 `L` 编号。

## 1. 结论摘要

**结论：能复刻，但不是"换一个引擎"，而是"换掉循环和协议层"。** AI SDK 原生提供：agent 循环（`ToolLoopAgent`）、工具调用与并发、客户端工具与审批、子 agent 的"工具包装"模式、UI 消息流协议与 `useChat`、MCP 客户端与 OAuth 接口，以及可选的 Workflow 持久化运行时。其余部分需要自研：会话登记与归属、按用户隔离的 MCP 连接池、OAuth 凭据存储与"Run 之外授权"流程、Skill 目录、话题护栏、中断与续跑、单会话互斥、断线重连、附件校验、全部 HTTP 端点与事件映射。AI SDK 官方定位为 TypeScript 工具包（S20），未发现 Python 版本，所以"全部功能"意味着整体迁到 Node 22+ 与 TypeScript；若保留 Python，AI SDK 只能作为前端与协议层。

三个关键判断：

- **暂停询问（Form）与工具审批不需要持久化运行时。** 两者都是"循环结束 + 客户端回填后再次请求"（S3、S4、S9），不占用服务端进程。但这不是 LangGraph 那种"同一 Run 挂起等待"：请求之间服务端不保存会话状态（S4），历史由我们自己存、客户端带回。
- **MCP OAuth 不能直接用 SDK 的默认流程。** SDK 的授权流程是交互式的，需要改写 provider 才能符合 ADR 0001（推断，见 2.5）。
- **真正的长时间挂起（例如等待外部系统回调）只能选 Workflow DevKit**（S5、S6）。自托管需要 Postgres World，它是参考实现，路由无鉴权，需要长驻进程（S27）。

### 功能对照表

难度 1–5：自研部分的估计工作量与风险，1 最易，5 最难。是判断，不是工时。

| 功能 | langgraph-poc 现状 | AI SDK 原生支持 | 需要自研的部分 | 难度 |
|---|---|---|---|---|
| 会话登记、归属、分页、删除 | `sessions` 表 + keyset 游标，归属不符统一 404（`L6` sessions.py、engine.py） | 无；只有 UIMessage 的保存/加载示例（S10） | 全部 | 2 |
| 多轮对话、恢复、中断后续跑 | LangGraph checkpoint，`durability="sync"`；`resume` 补齐未完成的工具调用 | 无 checkpoint 概念；残留调用可用 `ignoreIncompleteToolCalls` 丢弃（S2）；持久化运行需 WorkflowAgent（S5） | 对话存储、残留调用处理、单会话互斥、续跑语义 | 4 |
| Skill（全局 + 个人） | `skills.py` 扫描目录，`Skill(name, file)` 工具 | 无本地 Skill 概念；`uploadSkill` 是服务商侧，只支持 Anthropic/OpenAI（S16）；`HarnessAgent.skills` 面向完整 harness（S17、S18） | 全部（逻辑可移植为 `tool()`） | 2 |
| MCP 按用户隔离 | `McpPool` 以 (用户, 服务, 配置摘要) 为键持有连接 | `createMCPClient` 只建单个客户端，无池（S12） | 连接池、退避、失效、空闲回收 | 3 |
| MCP 配置与 URL 限制 | `mcp_config.py`：stdio 仅全局；个人仅 https + 公网地址（DNS 预检） | http/sse/stdio、`headers`、`guarded-fetch` 连接时校验（S12） | 配置解析与校验；stdio 是否保留需决定（官方称仅适合本地，S12） | 2 |
| MCP OAuth（Run 之外授权） | `mcp_oauth.py` 的 `Attempt` + `mcp_credentials.py` 的 SQLite 凭据 | `authProvider`、`auth()` 回调、`invalidateCredentials` 等接口（S12） | 凭据存储；把连接时的交互式跳转改为"记录授权地址并拒绝连接"（推断）；授权端点与 state 查找 | 4 |
| 停顿询问用户（Form） | `AskForm` → `interrupt()`；`/form/reply` 用 `Command(resume)` 恢复同一 Run | 无服务端挂起；无 `execute` 的工具使循环以 `tool-without-execute` 结束，客户端 `addToolOutput` 后自动续发（S3、S9） | 表单渲染、答案校验、取消语义、续发后消息是否合并（未验证） | 3 |
| 工具审批（本项目没有） | 无 | `toolApproval` + `addToolApprovalResponse`，可用 HMAC 签名（S4） | 按需接入 | 1 |
| Subagent（并行、隔离、结果回传） | `task` 节点 + `Send` 并行；独立线程；超时；`task.stopped` | 子 agent 作为工具的 `execute` 调用另一个 agent；默认并发；`abortSignal` 透传；生成器与 `readUIMessageStream` 报告进度（S2、S8） | 子 agent 超时、子 agent 对话持久化、`task.stopped` 补发、工具集裁剪 | 3 |
| 话题限制（护栏） | `guard` 节点，单次分类调用，拦截后写拒绝语 | 无内建护栏（官方审批只处理工具调用，S4） | 全部 | 2 |
| 步数、运行、工具超时 | `max_steps=50`、`run_timeout=600`、`tool_timeout=120` | `stopWhen: isStepCount(n)`（默认 20）；`timeout: {totalMs, stepMs}`（S3、S21）；工具级 `toolMs` 仅在 S5 对照表中出现（未验证） | 工具级超时可能需自管 | 1 |
| 流式事件与 HTTP/SSE | `wire.py` 输出 `text.delta`、`tool.call`、`task.*` 等自定义帧 | UI 消息流协议（SSE，含 `tool-*`、`data-*`、`finish`、`abort`），`useChat` 直接消费（S13、S15） | 业务事件映射为 `data-*` 部件（S14）；全部路由 | 3 |
| 断线后接回运行中的 Run | `_Run` 缓冲全部事件，`GET events` 回放 | 官方方案：`resumable-stream` + Redis（S11），或 `WorkflowChatTransport`（S5） | 自建缓冲，或引入 Redis / Workflow | 4 |
| 附件 | `attachments.py`：魔数校验、大小与数量限制、消息只存引用 | `sendMessage({ files })`；`text/*` 与 `image/*` 自动转为多模态内容（S15） | 魔数校验、大小限制、预览与下载、不可信 URL 处理 | 3 |
| 模型接入（DMXAPI） | `ChatOpenAI(base_url=DMXAPI)` | `createOpenAICompatible({ baseURL })`（S22） | DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、reasoning 未验证 | 2 |
| 用户身份 | `X-User-Id` 请求头，引擎不认证 | 无 | 沿用现有做法 | 1 |

## 2. 功能逐项分析

每项按"现状 → AI SDK 对应能力 → 差距 → 建议"写。

### 2.1 会话（sessions）

- **现状**：`sessions` 表（`id`、`user_id`、`title`、`created_at`、`updated_at`）与对话同库存于 `sessions.db`（`L6` sessions.py）。列表按 `updated_at` 倒序分页，游标是 base64 编码的 keyset（sessions.py）。`_check_user` 统一校验归属，`server.py` 的 `own` 把"不是你的"和"不存在"都返回 404。启动时 `_backfill` 把旧 checkpoint 补登记（engine.py）。
- **AI SDK**：不提供会话存储与登记。官方示例是在 `toUIMessageStream` 的 `onEnd` 里保存完整的 `UIMessage[]`，加载后用 `validateUIMessages` 校验（S10）。官方建议入库前就生成稳定的消息 ID（S10）。在已读取的站点索引前半部分（约 470/1144 行，涵盖 Agents、Core、UI、Foundations）中，未见会话归属、分页、删除相关的页面（S23）。
- **差距**：归属、分页、删除、补登记全部自研。持久化格式要二选一：`UIMessage`（前端格式）还是 `ModelMessage`（模型格式），官方推荐存 `UIMessage`（S10）。
- **建议**：自建 `sessions` 与 `messages` 表，消息存 `UIMessage` JSON。若用 prompt cache，列类型要保持键顺序（如 `text` 或 `json`，不用 `jsonb`，S10）。

### 2.2 多轮对话、中断与续跑

- **现状**：`Engine._run` 把 Run 放进独立的 asyncio task，`_Run` 缓冲所有事件，订阅者可随时接入（engine.py）。`interrupt` 取消 task；`resume` 时 `_unanswered_calls` 找出没有结果的工具调用，`_abandon` 为它们补上"Interrupted before it finished"的错误结果。同一 Session 同时只能有一个 Run，靠进程内的 `_runs` 字典实现，代码注释已标明是 shortcut。
- **AI SDK**：没有 Run 或 checkpoint 概念。客户端 `stop()` 只关闭连接，不取消服务端（S11）。服务端取消通过 `abortSignal` 传递，工具会收到同一个信号（S8）。`onAbort` 在流被中止或超时时触发，并带上已完成的步骤（S21）。中断后残留的工具调用可用 `convertToModelMessages(..., { ignoreIncompleteToolCalls: true })` 丢弃（S2）。这和现在"补上错误结果"的做法不同，对模型看到的历史影响也不同。
- **差距**：续跑、残留调用的处理、单会话互斥、Run 级超时都要自研。`WorkflowAgent` 提供持久化的步骤与 `run.cancel()`（S5），但要整体切换运行时。
- **建议**：沿用 README 的语义（中断后可续跑，新消息放弃它），用消息历史加自建的会话锁实现。若要求进程崩溃后自动恢复，再评估 Workflow。

### 2.3 Skills

- **现状**：`skills.py` 读取 `global/skills` 与 `users/<id>/skills`，个人同名覆盖全局。校验 frontmatter（`name` 必须等于目录名，`description` 必填），单文件 64KB，总量 2MB，最多 500 个文件，不跟随符号链接。模型通过 `Skill(name, file?)` 工具按需读取。`catalog.toolset` 每个 Run 都重新加载（`L6` skills.py、catalog.py）。
- **AI SDK**：没有"本地 `SKILL.md` 注入"的内建能力。`uploadSkill` 把文件上传到 Anthropic 或 OpenAI 的服务端容器，只支持这两家（S16）。`HarnessAgent` 的 `skills` 是给 Claude Code、Codex 等完整 harness 的配置（S17），而 harness 自己拥有会话与工作区（S18）。
- **差距**：整套机制自研。好处是逻辑可以直接移植：`Skill` 就是一个普通的 `tool()`，`execute` 里读文件（S8）。
- **建议**：把 `skills.py` 移植为 TypeScript 模块，按用户合并进 `tools` 对象。Skill 内容不可执行，与现状一致。

### 2.4 MCP 按用户隔离

- **现状**：`McpPool` 以 `(user_id, server name, config digest)` 为键，每个键一个 `_Connection`，由它自己的 task 持有 MCP session（`L6` mcp_pool.py）。全局配置对所有用户可见；个人配置可以覆盖同名或用 `disabled` 关掉（`load_servers`）。失败后 60 秒内不重试。连接保持到引擎关闭，没有空闲回收（代码注释标明 shortcut）。
- **AI SDK**：`createMCPClient` 创建一个客户端，即一条连接；`tools()` 取工具，`close()` 关闭。官方建议短连接在响应结束时关闭，长连接在应用退出时关闭（S12）。没有连接池，也没有"按用户合并配置"的概念。传输有 `http`（推荐）、`sse`、`stdio`。官方明确 stdio 只适合本地开发，不适合生产（S12）。工具可以用 `toolsContext` 或闭包携带按用户的上下文（S1、S7）。
- **差距**：连接池、按配置摘要失效、退避、空闲回收要自研。全局 stdio 服务与官方"仅本地"的建议冲突，需要决定是否保留。工具名是否符合模型 API 的规则（`[A-Za-z0-9_-]{1,64}`），AI SDK 是否校验，未验证。
- **SSRF**：现状只在连接前做一次 DNS 解析检查，源码注释承认 DNS rebinding 与重定向未覆盖（`check_url`，`L6` mcp_config.py）。AI SDK 文档推荐 `guarded-fetch`，它在连接时做地址校验，通过 `transport.fetch` 传入（S12）。这一点可以直接改进。
- **建议**：自建 `McpPool`，用 `Map` 加"进行中的 Promise"防止同一用户并发重复连接。transport 用 `{ type: 'http', url, headers, authProvider, redirect: 'error', fetch: guardedFetch }`（S12）。

### 2.5 MCP OAuth（Run 之外授权）

- **现状**：`POST /mcp/{name}/authorize` 调用 `McpPool.authorize`，创建一个有效期 600 秒的 `Attempt`，返回授权地址。浏览器回到 `/oauth/callback`，按 URL 中一次性的 `state` 找到对应的 attempt 并完成；或用户手动粘贴回调地址（`complete`）。凭据按 `(user, server, url_hash)` 存在 SQLite 中，明文保存（`mcp_credentials.py`）。无凭据的服务不连接，每个 Run 开头发出 `mcp.needs_auth`（`catalog.py`）。
- **ADR 0001 的决定**：授权独立于 Run。理由有三：Subagent 不能向用户提问；授权最长可能等 10 分钟，与 `run_timeout` 冲突；每个未授权的服务都会卡住每个 Run（`L3`）。
- **AI SDK**：HTTP 与 SSE transport 接受 `authProvider`（OAuthClientProvider），这是官方支持的（S12）。回调处理可用 `auth(provider, { serverUrl, authorizationCode, callbackState, callbackIssuer })`（S12）。provider 还有 `invalidateCredentials`（作用域为 `all` / `client` / `tokens` / `verifier`，要求按 token 条件原子删除，S12）、`validateAuthorizationServerURL`、`validateResourceURL`、`isClientInformationDynamicallyRegistered`（S12）。预注册客户端必须设置 `issuer` 绑定（S12）。`UnauthorizedError` 与 `MCPClientOAuthError` 会被抛出（S12，仅提及）。服务端做 OAuth 发现时需要 guarded fetch（S12）。
- **差距**：
  1. SDK 默认流程在连接时通过 `redirectToAuthorization` 发起跳转，这是交互式的，与 ADR 0001 冲突。要改成"记录授权地址、抛出 `NeedsAuth`、不连接"。这一点是由 provider 接口形态推断的，`redirectToAuthorization` 未在本次读取的官方页面中出现，需要读 `@ai-sdk/mcp` 源码核实（未验证）。
  2. 按 `(user, server)` 的 tokens 与 client 信息的存储、刷新、清理需自研。SDK 只定义接口。
  3. 发起授权的 HTTP 端点、`state` 查找、过期清理需自研。`auth()` 只覆盖回调换 token 这一步。
  4. 多副本同时刷新时，旧 refresh token 可能失效，需要按 token 条件删除（S12）。
- **建议**：保留 ADR 0001，不采用 SDK 默认的交互式流程。provider 的存储沿用现有 SQLite 表结构，`invalidateCredentials` 用条件删除实现。

### 2.6 停顿询问用户（Form）

- **现状**：模型调用 `AskForm`（字段类型为 string、number、integer、boolean、multiselect），`ask_form` 节点调用 `interrupt()`。SSE 发出 `form.requested` 后流结束。`/form/reply` 或 `/form/cancel` 用 `Command(resume=...)` 恢复同一个 Run，节点从头重跑。答案用 pydantic 严格校验（`L6` forms.py、graph.py）。待答 Form 留在检查点里，进程重启后仍有效（`L2` CONTEXT.md）。
- **AI SDK**：没有服务端挂起。与停顿相关的两条路径都是"循环结束，由客户端回填后再次请求"：
  - 工具没有 `execute` 时，循环以 `tool-without-execute` 结束（S3）。前端调用 `addToolOutput` 提交结果，配合 `sendAutomaticallyWhen: lastAssistantMessageIsCompleteWithToolCalls`，会自动再发一次请求（S9）。
  - 需要审批的工具以 `approval` 结束（S3、S4），用 `addToolApprovalResponse` 回填（S4）。
  两条路径都不占用服务端进程或内存，状态留在消息历史中。服务端不保存会话状态，历史由客户端带回，因此服务端必须校验（S4）。审批可用 `experimental_toolApprovalSecret` 做 HMAC 签名，签名绑定工具名、调用 ID 与输入（S4）。
- **差距**：
  - 字段到表单 UI 的渲染、答案校验需自研。`AskForm` 的 `inputSchema` 可以用 zod 描述 `fields`（S8）。
  - "同一 Run 续跑"变成"新请求续跑"，Run 的超时、取消、并发规则要重新定义。
  - 续发后的 assistant 消息是否与前一条合并为同一个 `UIMessage`，官方文档没有说明（未验证），会影响前端展示与持久化。
  - 取消 Form：官方示例用 `output-error` 表达错误（S9），也可以用 `output-denied`（S4）。现在的 `cancelled` 文本要重新设计。
  - Subagent 不能用审批（S2、S4），也不应拿到 `AskForm`，与现状一致。
- **建议**：`AskForm` 不写 `execute`。服务端收到结果后用 zod 重新校验，再继续循环。

### 2.7 Subagent

- **现状**：`Task` 工具进入 `task` 节点，`Send` 并行派发。每个子 agent 在线程 `{session_id}:{subagent_id}` 中运行自己的子图，只收到 prompt，工具集为内置工具加 Skill 与 MCP，没有 `Task` 与 `AskForm`。超时为 `subagent_timeout`（默认 120 秒）。进度用 `task.*` 自定义事件；被中断时由引擎补发 `task.stopped`。结果是子 agent 最后一条消息的文本（`L6` graph.py、subagent.py、engine.py）。
- **AI SDK**：官方模式是把子 agent 包成工具。工具的 `execute` 里调用另一个 agent 的 `generate()` 或 `stream()`。子 agent 有独立的上下文窗口，默认不继承主 agent 的历史（S2）。`abortSignal` 通过工具的第二个参数传入，应当透传（S2、S8）。同一步里的多个工具调用默认并发执行（S8、S21）。进度可用 `async function*` 逐次 `yield`，配合 `readUIMessageStream` 得到累积的 `UIMessage`，前端每次替换显示（S2、S8）。`toModelOutput` 可以只把子 agent 的摘要回给主模型（S2）。官方明确子 agent 的工具不能使用审批（S2、S4）。
- **差距**：
  - 子 agent 超时：`ToolLoopAgent` 的 `timeout` 支持 `totalMs` 与 `stepMs`，其中 `stepMs` 包含本步的工具执行（S21）。能否直接作用于子 agent 的单次调用，未验证。否则要用 `AbortSignal.timeout` 或定时器自管（平台 API，推断）。
  - 子 agent 对话持久化：官方文档没有提到子 agent 历史的存储，需自建，对应现在的 `subagent_messages`。
  - `task.stopped`：中断时要由我们补发，与现状一致。
  - 工具集裁剪：子 agent 的 `tools` 对象里不放 `Task`，在代码里控制，不靠提示词约定。
- **建议**：`Task.execute` 里调用 `subagent.stream({ messages: [{ role: 'user', content: prompt }], abortSignal })`，用 `readUIMessageStream` 把进度写成 `data-task` 部件，同一 `id` 会覆盖更新（S14）。`toModelOutput` 取最后一段文本。

### 2.8 其他功能点

- **话题限制**：AI SDK 没有内建护栏，官方的审批只处理工具调用（S4）。自建一次分类调用，放在 `streamText` 或 `ToolLoopAgent` 之前执行。拦截时返回固定的拒绝语。"检查出错不放行"的语义需自己实现。
- **事件协议**：现在的 `wire.py` 输出 `text.delta`、`tool.call`、`task.*`、`form.requested`、`run.done` 等自定义帧。UI 消息流协议有 `text-*`、`tool-*`、`data-*`、`abort`、`finish`、`error` 等帧（S13）。其中 `finishReason` 只能是固定枚举（`stop`、`length`、`content-filter`、`tool-calls`、`interrupted`、`error`、`other`，S13），所以 `run.error`、`run.interrupted` 需要映射为 `error` 或 `abort` 部件，或用 data 部件表达（推断，需设计）。业务事件用 `data-*` 部件（S14）；只需一次性展示的事件用 `transient: true`，只能在 `onData` 中收到，不进入消息（S14）。
- **断线重连**：`useChat` 的 `resume` 选项挂载时会请求 `GET /api/chat/[id]/stream`，服务端需要用 `resumable-stream` + Redis 保存 UI 流（S11）。Workflow 方案使用 `WorkflowChatTransport`（S5）。两者都要额外基础设施。
- **附件**：`sendMessage({ text, files })`；`text/*` 与 `image/*` 自动转为多模态内容，其他类型需手动处理（S15）。大小、数量、魔数校验、下载时的 `nosniff` 都要自建。客户端传来的 URL 是不可信输入，服务端下载时要用 guarded fetch（S15）。
- **模型**：`createOpenAICompatible({ name, baseURL, apiKey })` 可用于 OpenAI 兼容端点（S22）。DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、reasoning 回放未验证，与 `docs/research/deepseek-harness.md` 中的风险相同（`L8`）。`maxRetries` 默认 2（S21），与 `max_retries=2` 一致。
- **前端**：`useChat` 提供 `messages`、`status`、`stop`、`regenerate`、`addToolOutput`、`addToolApprovalResponse`（S9、S15）。playground 的 `core/chat.ts`（397 行）、`core/sse.ts`、`core/api.ts` 中与事件协议相关的部分可以被 `useChat` 替代，但后端协议要一起改（`L7`）。

## 3. 关键风险与未决问题

1. **暂停跨 HTTP 请求。** Form 与审批的"挂起"实际是"请求结束 + 历史回填"。风险有三：
   - 待答 Form 没有服务端超时。现在的 `run_timeout` 只覆盖 Run，没有 Run 时待答 Form 怎么清理需要定义（例如超过 N 天标记为过期）。
   - 多个实例需要共享历史（数据库）。
   - 回填的审批与 Form 答案必须校验签名或与历史比对（S4）。
   - 若必须让服务端真正等待外部回调，只能用 Workflow DevKit 的 hook（S6）。
2. **同一会话的并发。** AI SDK 不限制同一会话的并发请求（推断，官方文档未提及）。现在的 `_runs` 字典只在单进程有效。多副本需要数据库锁或租约。
3. **MCP OAuth 的存储与刷新。** token 明文存放，与现状相同（`L6` mcp_credentials.py 注释标明）。多副本同时刷新时要按 token 条件删除（S12）。redirect 非交互化的改写未验证（见 2.5）。
4. **Subagent 的并发与取消。** 默认并发（S8）。`toolCallConcurrency` 描述的是单步内工具调用的并发（S21）；它对子 agent 内部工具的并发是否生效，未验证。`abortSignal` 要透传到每个子 agent（S2）。
5. **Durable 选项的成本。** `WorkflowAgent` 要求 `workflow@5`（S26），需要长驻进程；Postgres World 是参考实现，路由无鉴权，生产要在网络层或代理层加保护（S27）。Azure Durable Task 为公开预览（S6）。两者都会改变 API 形态：`WorkflowAgent.stream()` 返回普通对象，没有 `textStream`（S5）。
6. **迁移成本（Python → TypeScript）。**
   - `ai@7.1.1` 要求 Node `>=22`（S24）。
   - LangGraph 的检查点不能直接在 AI SDK 中读取（推断，未核实 LangGraph 检查点格式），`sessions.db` 里的历史会话需要一次性导出，或者放弃。
   - `tests/` 下约 30 个 Python 测试与辅助文件需重写。
   - `langchain-mcp-adapters` 的功能由 `@ai-sdk/mcp` 替代（`L5` pyproject.toml）。
7. **保留 Python 的路线。** 官方支持自定义后端按 UI 消息流协议输出，并举了 Python / FastAPI 的例子（S13、S14）。前端可直接用 `useChat`（S15）。但 `ToolLoopAgent` 的循环、审批、并发都要在 Python 中自己实现，AI SDK 只剩协议与前端，收益主要在前端。
8. **`HarnessAgent` 不适用于替换本项目的循环。** 它包装的是 Claude Code、Codex、OpenCode、Pi 等完整运行时，并接管会话与工作区（S18、S19）。
9. **模型兼容性。** DMXAPI 与 deepseek 的 tool calling、流式、reasoning 未验证（见 2.8）。
10. **安全。** 全局 stdio MCP 的保留与否需要决定，官方建议仅本地使用（S12）。个人 MCP 的 URL 检查要改用 guarded fetch（S12）。客户端附件 URL 同样要过 guarded fetch（S15）。

## 4. 推荐架构草图

```
浏览器（React）
  useChat ──POST /api/sessions/:id/messages──▶ 服务端（Node 22+，TypeScript）
     ▲                                          │
     └──── UI 消息流（SSE，v1）◀────────────────┤
  addToolOutput / addToolApprovalResponse ──▶ 再次 POST（续跑）

服务端
  ├─ 鉴权：X-User-Id（沿用，由网关写入）
  ├─ SessionStore（SQLite / PG）：sessions、messages（UIMessage JSON）、attachments、会话锁
  ├─ Catalog(user)，每次请求构建
  │    ├─ Skill：扫描 global + 个人目录 → Skill 工具
  │    ├─ McpPool：key = (user, server, digest)；transport = http + authProvider + guardedFetch
  │    └─ OAuthStore：按 (user, server, url) 存 tokens / client；redirect 改为记录授权地址
  ├─ 护栏：分类新用户消息；拦截则返回拒绝语
  ├─ ToolLoopAgent（每次请求新建）
  │    model: createOpenAICompatible(DMXAPI)
  │    tools: 内置 + Skill + MCP + Task（子 agent）+ AskForm（无 execute）
  │    toolApproval（按需）；stopWhen: isStepCount(50)；timeout: { totalMs: 600000 }
  │    Task.execute → subagent.stream({ abortSignal }) → data-task 部件
  └─ onEnd → 保存 UIMessage[]；客户端断开或 stop → abortSignal

长任务可选：WorkflowAgent（workflow@5）+ Vercel World 或 Postgres World
```

## 5. 来源清单

访问日期均为 2026-12-07。

**AI SDK 官方文档（ai-sdk.dev）**

- S1 `https://ai-sdk.dev/docs/agents/overview`：ToolLoopAgent 概览，`runtimeContext` 与 `toolsContext`。
- S2 `https://ai-sdk.dev/docs/agents/subagents`：子 agent 作为工具、上下文隔离、`abortSignal`、`toModelOutput`、进度流、子 agent 不能用审批。
- S3 `https://ai-sdk.dev/docs/agents/loop-control`：`stopWhen`、默认 20 步、`stoppedBy`、`tool-without-execute`、`approval`、`prepareStep`、steering（实验性）。
- S4 `https://ai-sdk.dev/docs/agents/tool-approvals`：`toolApproval` 的四种状态、手动审批流程、`useChat` 集成、`experimental_toolApprovalSecret`、服务端不保存会话状态的信任模型。
- S5 `https://ai-sdk.dev/docs/agents/workflow-agent`：WorkflowAgent、`stream()` 结果形态、与 ToolLoopAgent 的差异表（含 `toolMs`）、`WorkflowChatTransport`、`run.cancel()`。
- S6 `https://ai-sdk.dev/docs/agents/durability`：持久化运行方案对比，Azure Durable Task（公开预览），Workflow hook 挂起。
- S7 `https://ai-sdk.dev/docs/agents/building-agents`：ToolLoopAgent 配置项，`createAgentUIStreamResponse`。
- S8 `https://ai-sdk.dev/docs/ai-sdk-core/tools-and-tool-calling`：工具 `execute` 可选、`toolApproval`、`needsApproval` 已弃用、默认并发、`abortSignal` 透传、生成器与预览结果、`toolChoice`。
- S9 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-tool-usage`：客户端工具、`addToolOutput`、`sendAutomaticallyWhen`、审批 UI、错误处理、`redactToolErrors`。
- S10 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-message-persistence`：`onEnd` 保存、`validateUIMessages`、稳定消息 ID、prompt cache 与键顺序。
- S11 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-resume-streams`：`resume` 选项、`resumable-stream` + Redis、stop 端点。
- S12 `https://ai-sdk.dev/docs/ai-sdk-core/mcp-tools`：`createMCPClient`、传输类型、`authProvider`、OAuth 相关接口、`guarded-fetch`、stdio 仅本地、`close()`、工具注解。
- S13 `https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol`：UI 消息流协议各部件、`x-vercel-ai-ui-message-stream: v1`、`finishReason` 枚举、自定义后端（Python）。
- S14 `https://ai-sdk.dev/docs/ai-sdk-ui/streaming-data`：`data-*` 部件、`transient`、按 `id` 覆盖更新、`onData`。
- S15 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot`：`useChat` 的 `status`、`stop`、`regenerate`，`DefaultChatTransport`、`DirectChatTransport`，附件（`text/*`、`image/*` 自动转换）。
- S16 `https://ai-sdk.dev/docs/ai-sdk-core/skill-uploads`：`uploadSkill`，只支持 Anthropic 与 OpenAI。
- S17 `https://ai-sdk.dev/docs/ai-sdk-harnesses/skills`：`HarnessAgent` 的 skills 配置。
- S18 `https://ai-sdk.dev/docs/ai-sdk-harnesses/overview`：harness 拥有会话状态。
- S19 `https://ai-sdk.dev/docs/ai-sdk-harnesses/harness-adapters`：支持的 harness 适配器列表。
- S20 `https://ai-sdk.dev/docs/introduction`：AI SDK 是 TypeScript 工具包。
- S21 `https://ai-sdk.dev/docs/reference/ai-sdk-core/tool-loop-agent`：ToolLoopAgent 完整参数，`timeout`（`totalMs`、`stepMs`）、`toolApproval`、`toolCallConcurrency`、`maxRetries` 默认 2、`onAbort`、`onStepError`、`prepareCall`、`callOptionsSchema`。
- S22 `https://ai-sdk.dev/providers/openai-compatible-providers`：`createOpenAICompatible`。
- S23 `https://ai-sdk.dev/sitemap.md`：全站索引，用于确认没有会话、Skill 内建页面。

**npm 注册表**

- S24 `https://registry.npmjs.org/ai/latest`：`ai@7.1.1`，`engines.node >=22`。
- S25 `https://registry.npmjs.org/@ai-sdk/mcp/latest`：`@ai-sdk/mcp@2.0.110`。
- S26 `https://registry.npmjs.org/@ai-sdk/workflow/latest`：`@ai-sdk/workflow@2.0.123`，peer `workflow@^5.1.0`。

**Workflow DevKit**

- S27 `https://workflow-sdk.dev/worlds/postgres.md`：Postgres World 是参考实现，路由无鉴权，需要长驻进程，不适用于 Serverless。

**本地来源（`C:\Users\daneding\projects\langgraph-poc\`）**

- L1 `README.md`：功能说明、HTTP 接口、Session/Skill/MCP/OAuth 的行为定义。
- L2 `CONTEXT.md`：术语（Session、Run、Form、Subagent、授权、凭据）。
- L3 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md`：授权放在 Run 之外的决定与理由。
- L4 `docs/specs/topic-restriction.md`：话题限制的规格。
- L5 `pyproject.toml`：依赖（`langgraph`、`langchain-mcp-adapters`、`mcp`、`starlette` 等）。
- L6 `src/lgagent/`：`engine.py`、`graph.py`、`sessions.py`、`skills.py`、`subagent.py`、`mcp_pool.py`、`mcp_config.py`、`mcp_oauth.py`、`mcp_credentials.py`、`forms.py`、`wire.py`、`tools.py`、`topics.py`、`catalog.py`、`attachments.py`、`server.py`、`models.py`、`cli.py`。
- L7 `playground/src/useChat.ts`、`playground/src/core/chat.ts`、`core/api.ts`、`core/sse.ts`、`core/form.ts`。
- L8 `docs/research/deepseek-harness.md`：同类调研的格式参考与模型兼容性风险。

## 6. 未核实事项汇总

- `@ai-sdk/mcp` 的 `redirectToAuthorization` 等基础 provider 方法，以及能否在连接时改为非交互，未读源码核实。
- 工具级超时（`toolMs`）在 ToolLoopAgent 中的确切行为，仅见 S5 的对照表。
- 超时与 `toolCallConcurrency` 能否直接作用于子 agent 调用。
- 续发（`sendAutomaticallyWhen`）后的 assistant 消息是否与前一条合并为同一个 `UIMessage`。
- AI SDK 是否校验 MCP 工具名的字符规则。
- DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、reasoning 回放，均未实测。
- LangGraph 检查点是否可被其他系统读取（影响 `sessions.db` 的迁移方式）。
- `WorkflowAgent` 在自托管 Postgres World 上的实际运行表现，未实测。
- 本调研没有安装或运行任何 AI SDK 代码，结论基于官方文档、npm 元数据和本地源码阅读。
