# DeepSeek Harness（deepseek-harness，`dsh`）接入调研

- 调研日期：2026-12-07（下文所有来源均在该日访问）
- 仓库与 commit：`deepseek-ai/deepseek-harness` master，commit `da0d9842537f4ce472691d53ad9467eaa5a0b0a8`（2026-12-05 合并，S35）。源码与文档均取自该 SHA 的 raw 文件（S1–S32）。
- 版本：Git 最新 release 为 `dsh-v0.2.3-alpha.4`，标记为 prerelease，2026-12-05 发布，指向同一 commit（S33、S34）。npm `@deepseek-ai/dsh` 的 `latest` 为 `0.2.2-rc.5`（S38）。PyPI 的 `deepseek-harness-sdk` 最新为 `0.2.3a3`（S37），与仓库的 alpha.4 不一致，原因未核实。
- Python 版本：SDK 与 runtime 包均为 `>=3.10`（S7、S13）。
- Node 要求：SDK 的 wheel 内置 `dsh` 可执行文件，正常运行不需要系统 Node.js（S6、S13）。从源码构建需要 Node `^24.22.3 || >=26.13.1` 与 pnpm 11（S32）。
- 发布平台：Linux x64/arm64、macOS arm64/x64、Windows x64；没有 Windows arm64 轮子（S13）。本机架构未核实（环境显示为 win32）。
- 许可：MIT（S1、S2）。
- 凡是没有来源支撑的内容，都标注为「未核实」。

## 结论摘要

1. **结论：部分可以。** dsh 提供单个 Agent 的推理循环、工具与 MCP、子智能体、会话恢复、工具审批与用户提问（S15、S20、S22、S24、S27）。但它不是可直接嵌入的 Python 库，也没有对外的 HTTP/SSE 服务和多用户概念。要替代本项目的服务端，仍需自建服务层：多会话 HTTP/SSE、按用户隔离、话题护栏、run 级中断与超时。
2. **语言不匹配是最大成本。** dsh 的扩展单位是 TypeScript 的 Cordis 插件（S4、S31）。Python SDK 只是 JSON-RPC 客户端，通过 stdio 启动内置 `dsh` 子进程，没有注册工具或服务的 Python API（S6、S10、S14）。业务工具只能写成外部 MCP 服务接入（S20），或用 TypeScript 插件实现。
3. **Form 部分可以。** 有原生的 `ask_user_question`，Python SDK 可用 `on_user_question` 回调应答（S6、S22）。但字段只有单选、多选加自定义文本，没有 number、boolean 等类型。进程重启后原工具调用不会恢复，答复变为新的 `user-question-reply` 消息（S22）。这与本项目“答复后同一 Run 续跑”的语义不同。
4. **中断与超时有缺口。** SDK 协议没有 cancel 或关闭 Session 的方法，中止一个 turn 的唯一办法是关闭整个 runtime 进程（S16）。同一进程内的其他 Session 会一起受影响。没有找到 run 级超时或最大步数的配置（未核实）。`request_timeout_seconds` 只限制 RPC 等待，不会停止运行（S6）。
5. **没有多用户概念。** 认证与远程访问以 Owner 为单位（S29）。`DSH_HOME` 是持久化、MCP 配置与凭据的隔离边界（S6、S28）。要做到每用户独立的 MCP 连接与 OAuth 凭据，实际上需要每用户一个 `DSH_HOME`，也就是一个 runtime 进程。
6. **模型接入需要手动声明。** 默认的 `deepseek-official` 路由只接受 Anthropic Messages 协议（S17）。OpenAI 兼容端点（如 DMXAPI）需在 `llm-pi-ai` 的 `providers` 中声明 `api: openai-completions` 与 `baseURL`（S19）。DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling 和流式均未实测。
7. **成熟度低，存在破坏性变更。** 官方 README 写明处于 developer preview，“THERE WILL BE COMPATIBILITY-BREAKING CHANGES”（S1）。alpha.1 至 alpha.4 集中在 2026-11-22 至 2026-12-05 发布（S33）。发行说明中已有要求修改自定义插件的变更（S33）。
8. **安全风险需先评估。** SAFETY.md 声明未经安全审计，项目可执行模型生成的命令、加载第三方插件、访问网络与凭据，并建议在一次性环境中运行（S2）。默认的 base 类 profile 含 shell 与文件编辑工具（S28）。多用户服务端部署前必须评估隔离与权限。

**建议：** 当前不建议整体迁移。先用方案 D 做独立 PoC（不改本仓库），验证 Form、中断、并行子智能体、OpenAI 兼容路由与按用户隔离五个点，再决定 A 或 C。

## 背景与版本

- dsh 是 DeepSeek 发布的 agent harness，架构为“一切皆插件”，基于 Cordis（S1、S4）。
- 运行形态有三种：`dsh web` 启动内置 Web UI（默认 `http://127.0.0.1:3080`，S1）；`dsh --profile sdk` 以 stdio JSON-RPC 服务运行（S15）；`dsh --profile headless` 为一次性运行，无 HTTP 层（S4）。
- Profile 是有序的插件层组合，`web`、`headless`、`sdk`、`sdk-minimal`、`acp` 为内置模板（S4）。`sdk-minimal` 是独立的完整 SDK 树，不继承 `dsh-base`（S28）。
- 仓库 `packages/` 下约有 435 个包（S36）。仓库还带有 `.agents/notes` 下的大量设计笔记。

## 本仓库现状（只读）

- 图：`build_graph` 为 `guard → agent → (tools | task | ask_form) → agent`，由 LangGraph `StateGraph` 编译，检查点存放在 `AsyncSqliteSaver`（S39：`graph.py`、`engine.py`）。
- 暂停：`ask_form` 节点调用 `interrupt()`，恢复时该节点从头执行（S39）。
- Subagent：`task` 节点以 `{session_id}:{subagent_id}` 为线程运行子图，并行由 `Send` 完成，超时 `subagent_timeout`（默认 120 秒）（S39）。
- 护栏：`max_steps=50`、`run_timeout=600` 秒、`tool_timeout=120` 秒（S39）。
- 话题限制：每条 `send` 的消息先经 guard 节点用一次模型调用判断，拦截时写入拒绝回复并正常结束（README 第 85–99 行）。
- 其他：Session 登记表（`sessions` 表）、附件表、每用户每服务的 MCP 连接池、Run 之外的 OAuth 授权（`mcp_oauth.py`）、Skill 工具、HTTP 服务（`server.py`）。
- 模型：默认 DMXAPI 地址 `https://www.dmxapi.cn/v1`，默认模型 `deepseek-v4.1-flash-1017`，超时 60 秒，`max_retries=2`（README 第 15 行、S39：`models.py`）。

## 能力映射

| 当前项目能力 | deepseek-harness 的对应 | 支持程度 | 来源 |
|---|---|---|---|
| 多 Session 的 HTTP + SSE 服务 | 没有对外的 HTTP/SSE API。`dsh web` 的 `/api` 是内部 Typert 协议（WebSocket `/api/remote.mux`），文档未说明可供外部后端使用。SDK 通过 stdio 驱动单个 runtime，可处理多个 `sessionId`，prompt 进入队列 | 需自行实现 | S1、S15、S29、S6 |
| 按 `X-User-Id` 隔离用户 | 无用户概念。浏览器 Cookie 认证到同一个由插件持有的共享 Peer；非 Owner Peer 的访问由 remote-access 按角色策略控制 | 不支持 | S29 |
| SQLite 会话登记（归属、标题、分页） | 没有会话登记表。默认持久化为 JSONL；`session-persistence-sqlite` 为可选，每个 Session 只允许一个写入者 | 需自行实现 | S27、S28 |
| 对话持久化与恢复 | `session/resume` 恢复历史并修复被打断的最后一个 turn，不发送新输入；`resume_session` 可替换 permission preset | 原生 | S6、S15、S16 |
| 同一 Session 同时只有一个 Run | 不互斥。并发 prompt 进入队列，Python 侧允许重叠调用 `run()` | 行为不同，需自行加锁 | S6、S15 |
| Form：暂停，答复或取消后继续 | `ask_user_question` 工具阻塞等待；Python 用 `on_user_question` 回调应答；取消返回 `{"cancelled": true}`。字段只有选项加 custom 文本。进程结束后问题变为 `continued`，答复以新消息进入 Agent，不恢复原工具调用 | 部分 | S6、S22 |
| 续跑被打断的 Run | 进程重启后用 `resume_session`。可选的 `session-checkpoint-policy` 在模型请求、顶层工具执行前后落盘；实验性 `session-auto-resume` 在重启后自动恢复会话。被打断的工具调用结果未知，不自动重试 | 部分 | S27、S16 |
| 中断 Run（留下可续跑状态） | 无 cancel 方法。关闭 runtime 进程即可停止，会影响同进程的所有会话 | 不支持（需按 run 单独进程） | S16 |
| Subagent 并行 | `subagent`、`subagent_fork` 工具立即返回子名称；子智能体在后台运行，完成后父级收到 completion notice。`maxActiveSubagents` 默认 8 | 原生（异步模型，不是同步汇总） | S24、S28 |
| Subagent 隔离上下文 | `spawn` 启动空会话的新子智能体；`fork` 复制父级已完成的 turn，隔离性较弱 | 原生（需选择 spawn） | S24 |
| Subagent 超时与结果回传 | 结果经 completion notice 回传父级。未找到子智能体级超时配置 | 部分（超时未核实） | S24 |
| Subagent 不能提问 | `ask()` 拒绝 `origin` 为 subagent 的 Session | 原生 | S22 |
| 流式 token 与工具事件 | `on_notification` 接收 Session 事件与 agent 状态。是否包含 token 级增量未核实 | 部分（未核实） | S6、S15 |
| 工具种类（builtin/skill/mcp/subagent/form/unknown） | 没有 kind 字段。MCP 工具名为 `mcp__<服务名>__<工具名>`，可由前缀推导，其余需自行映射 | 需自行实现 | S20 |
| 自定义工具 | 只能用 TypeScript 插件（`defineTool`）或外部 MCP 服务。Python SDK 没有注册工具的 API | 需自行实现（语言不匹配） | S31、S6、S20 |
| 话题限制（输入护栏） | 无输入分类护栏。`user-approval` 是工具调用审批；`repeat-tool-reminder` 是启发式的重复调用提醒 | 不支持 | S23、S25 |
| 附件（图片、文本） | 图片以 content block（base64）进入，存放在 `DSH_HOME/attachments/v1`。Python 侧不接受通用文件上传 | 部分（仅图片，需模型支持图片输入） | S28、S6、S15 |
| 每用户 MCP（streamable_http） | `mcp-client` 支持 `streamable-http` 与 `stdio`，配置位于 profile/Host 层，不按用户区分。每用户隔离需要独立 `DSH_HOME` | 部分 | S20、S21、S6 |
| MCP stdio（全局） | 支持 | 原生 | S20 |
| MCP OAuth（Run 之外授权、凭据存储） | `mcp-manager` 提供 authorize、cancel、sign-out；凭据由 credentials 服务管理。存储后端是否为 SQLite 未核实，且无按用户隔离 | 部分（未核实） | S21 |
| Skill（`SKILL.md`，全局 + 个人） | `skill-filesystem` 扫描 project、custom directory、user 三类根目录，支持目录包与平面 `.md`。“个人”对应 user 根目录，其具体路径未核实 | 部分 | S26 |
| 工具超时（120 秒） | `timeout-policy` 为协作式超时，工具须响应 `exec.signal`，超时后返回模型可读的错误。MCP 工具默认 `toolCallTimeoutMs` 为 60 秒 | 部分 | S25、S20 |
| run 级超时（600 秒） | 未找到原生配置。`request_timeout_seconds` 不停止运行，需自建 | 需自行实现 | S6 |
| 步数上限（`max_steps=50`） | 未找到原生步数上限。`finish_reason` 有 `max-tokens` 等取值；`max_tokens` 只限单次输出 | 未核实 | S6、S15 |
| OpenAI 兼容端点（DMXAPI）+ 工具调用 + 流式 | 默认 `deepseek-official` 仅支持 Messages 协议。OpenAI 兼容需在 `llm-pi-ai` 中声明 `api: openai-completions` 与 `baseURL`。tool calling 与流式的覆盖范围未逐项核实；DMXAPI 未实测 | 部分（需手动路由） | S17、S19 |
| 会话日志外发 | `session-log-deepseek` 默认只向 `deepseek.com` 及其子域上传 `dsh_session_log`；其他域需设置 `DSH_SESSION_LOG_ALLOW_CUSTOM_ENDPOINTS`。DMXAPI 默认不会收到日志（推断，需核实） | 原生（需确认） | S30 |

## 关键差异

1. **扩展语言不同。** 本项目的图节点、工具、护栏都是 Python。dsh 的插件是 TypeScript 的 Cordis 插件，通过 `ctx.tools.register(defineTool(...))` 注册工具（S31）。Python 侧只能通过 profile、patch 文件与 provider/model 参数做配置（S6、S14），不能用 Python 代码扩展 agent 行为。
2. **运行形态不同。** 本项目自己提供 HTTP/SSE。dsh 的 SDK 是子进程，一个 `DeepSeekHarness` 对应一个 runtime（S6）。
3. **暂停语义不同。** LangGraph 的 `interrupt()` 恢复时从节点头部重新执行。dsh 的 `ask_user_question` 是阻塞的工具调用，进程结束后变为“继续”，新消息进入 Agent，原工具调用不会恢复（S22）。
4. **中断粒度不同。** 本项目可以取消单个 Run，留下可续跑状态（README 第 35 行）。dsh 只能关闭整个进程（S16）。
5. **隔离单位不同。** 本项目用 `user_id` 隔离 MCP、Skill 与 Session。dsh 用 `DSH_HOME` 隔离 profile、插件、凭据与会话存储（S6、S28）。
6. **持久化粒度不同。** 本项目每个 step 都有检查点（`durability="sync"`）。dsh 默认是 JSONL，每次请求前后可选 checkpoint（S27）。
7. **子智能体模型不同。** 本项目的 `task` 是同步节点，父图等待全部结果。dsh 的 `subagent` 立即返回名字，结果以通知形式回到父级（S24）。
8. **护栏不同。** 本项目的 guard 拦截后正常结束并写入拒绝回复。dsh 没有对应机制，需要自建（S23）。
9. **模型协议不同。** 本项目使用 OpenAI Chat Completions（`ChatOpenAI`）。默认的 dsh 路由使用 Anthropic Messages（S17）。
10. **数据外发默认值不同。** 会话日志只向官方域上传（S30）。sdk-minimal 不含遥测；完整 `sdk` profile 含遥测（S28）。遥测的默认开关未核实。

## 接入方式的可选方案

- **方案 A：用 TypeScript 重写为 dsh 插件。** 在 dsh 内实现 agent 行为、工具、MCP、子智能体、提问，并自建服务层。
  - 优点：直接使用 dsh 的 agent 循环、MCP、子智能体与会话恢复。Web UI 与 Desktop 也可复用。
  - 缺点：项目从 Python 切换到 TypeScript，团队栈变化。服务层（HTTP/SSE、用户隔离、护栏、run 级超时）仍需自建。开发需要 Node 24.22.3 或更新版本（S32）。工作量大（人工估计，未验证）。
- **方案 B：保留 LangGraph，不迁移。**
  - 优点：零改动，已有测试，步级检查点与 `interrupt()` 的语义完整。
  - 缺点：不获得 dsh 的 MCP、子智能体与插件生态。
- **方案 B'：用 dsh Web UI 作为前端，后端仍为 LangGraph。** 不推荐。dsh Web UI 的后端协议是内部 Typert（S29），文档未说明可接入外部后端，此方案未核实，实际可行性很低。
- **方案 C：Python 服务层 + dsh Python SDK 作为引擎。** 保留现有 FastAPI/Starlette 风格的 `server.py`、SQLite 登记表与 SSE，把 dsh 当作子进程引擎。
  - 事件映射：`on_notification` 翻译为 SSE 事件。
  - Form：用 `on_user_question` 回调把问题推到 HTTP，等待答复。取消通过 `{"cancelled": true}` 返回（S6）。
  - 话题护栏：在调用 `harness.run()` 之前由 Python 侧完成，与 dsh 无关。
  - 业务工具：写成 Python MCP 服务，以 `streamable-http` 接入（S20）。
  - 按用户隔离：每个用户一个 `DSH_HOME`，即一个 runtime 进程（S6）。
  - 中断：必须每个 run 一个进程，否则关闭进程会误伤同进程的其他会话（S16）。
  - 成本：进程数与内存随用户数增长；SDK 为 `0.2.3a3` 预发布版本（S37）。
  - 优点：保留 Python 栈与现有服务层，只替换引擎。
- **方案 D：先做最小 PoC，再决定 A 或 C。** 在独立目录（不改本仓库，不安装到本仓库 `.venv`）中验证以下五点：
  1. 通过 `llm-pi-ai` 的 `openai-completions` 路由接入 DMXAPI，验证 tool calling 与流式。
  2. `ask_user_question` 经 `on_user_question` 应答，并模拟进程重启，观察问题的 `continued` 行为。
  3. 两个并行子智能体，观察结果回传方式与超时缺口。
  4. 关闭进程中断，再用 `resume_session` 恢复，检查历史是否完整。
  5. 两个 `DSH_HOME` 下的 MCP 与 OAuth 凭据是否互相隔离。

  通过后再选 A 或 C；否则维持 B。

## 风险与限制

1. **预发布与破坏性变更。** README 明确“会有不兼容变更”（S1）。alpha.3 将工具扩展接口改为 Native/PTC 注册表，alpha.4 弃用 `Session.create`，自定义插件需要迁移（S33）。
2. **语言与生态。** 扩展与 Web UI 都在 TypeScript/Node 体系中。Python 团队需要学习 Cordis 插件模型（S4）。
3. **无 run 级中断。** 停止一个 Run 只能关闭进程（S16）。
4. **无原生 run 级超时与步数上限。** 需要在 Python 侧或插件中补充（未核实）。
5. **Form 语义不同。** 字段类型受限，进程重启后不恢复原工具调用（S22）。
6. **没有多用户隔离。** 按用户隔离需要每用户一个 `DSH_HOME` 与 runtime 进程，资源成本高（S6、S29）。
7. **安全。** 项目可执行命令、访问网络与凭据，未经安全审计（S2）。默认工具含 shell（S28）。服务端部署必须在容器或一次性环境中运行，并配置权限策略。默认 `workspace-write/ask` 策略需要客户端审批响应器（S28）；不提供时的具体行为未核实。
8. **模型兼容未实测。** DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、图片输入未验证（S17、S19）。
9. **Messages 与 Chat Completions 的差异。** 默认路由只支持 Messages（S17）。示例教程中的 `DEEPSEEK_BASE_URL=http://127.0.0.1:8000/v1` 与 Messages 根地址要求的关系未核实（S14、S17）。
10. **Python SDK 版本落后于仓库。** PyPI 最新为 `0.2.3a3`，仓库为 `alpha.4`（S37）。
11. **子智能体隔离与超时。** `fork` 会复制父级已完成的 turn（S24）。子智能体级超时未找到（未核实）。
12. **Windows 支持。** Windows x64 轮子已发布（S13），但本机架构未核实。

## 来源列表

访问日期均为 2026-12-07。除 S33–S38 外，所有 raw 链接都使用 commit `da0d9842537f4ce472691d53ad9467eaa5a0b0a8`。

- **S1 README.md**：`https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/da0d9842537f4ce472691d53ad9467eaa5a0b0a8/README.md`。定位、developer preview、运行命令、MIT。
- **S2 SAFETY.md**：`https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/da0d9842537f4ce472691d53ad9467eaa5a0b0a8/SAFETY.md`。安全声明。
- **S3 AGENTS.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/AGENTS.md`。破坏性变更需记录到 upgrade guide。
- **S4 docs/architecture.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/docs/architecture.md`。Profile、bundle、Cordis 插件模型。
- **S5 python/README.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/README.md`。Python 包结构。
- **S6 python/sdk/README.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/README.md`。`DeepSeekHarness`、`run`、`resume_session`、`on_user_question`、`request_timeout_seconds`、插件与 patch。
- **S7 python/sdk/pyproject.toml**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/pyproject.toml`。`deepseek-harness-sdk`，`requires-python >=3.10`，依赖 `pydantic` 与 `deepseek-harness-runtime-bin`。
- **S8 python/sdk/src/deepseek_harness/__init__.py**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/src/deepseek_harness/__init__.py`。导出的公共 API。
- **S9 python/sdk/src/deepseek_harness/api.py**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/src/deepseek_harness/api.py`。`DeepSeekHarness`、`Session`、`RunResult` 的签名。
- **S10 python/sdk/src/deepseek_harness/client.py**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/src/deepseek_harness/client.py`。低层 JSON-RPC 客户端方法。
- **S11 python/sdk/src/deepseek_harness/models.py**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/src/deepseek_harness/models.py`。`UserQuestionRequest`、`UserQuestionAnswer` 等模型。
- **S12 python/sdk/src/deepseek_harness/errors.py**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk/src/deepseek_harness/errors.py`。异常类型。
- **S13 python/sdk-runtime/README.md 与 pyproject.toml**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/python/sdk-runtime/README.md`、`.../python/sdk-runtime/pyproject.toml`。runtime wheel、发布平台、内置 Node 与 `dsh` 命令。
- **S14 docs/user/guide/python-sdk.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/docs/user/guide/python-sdk.md`。Python SDK 教程，`DEEPSEEK_BASE_URL` 示例。
- **S15 packages/sdk/server/README.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/packages/sdk/server/README.md`。JSON-RPC 服务、`session/resume`、`session/query`、`streams every session event`。
- **S16 packages/sdk/protocol/README.md**：`.../da0d9842537f4ce472691d53ad9467eaa5a0b0a8/packages/sdk/protocol/README.md`。协议方法；“No cancel or session-close methods”。
- **S17 packages/llm/llm-deepseek/README.md 与 src/config.ts**：`.../packages/llm/llm-deepseek/README.md`、`.../packages/llm/llm-deepseek/src/config.ts`。Messages 协议、`DEEPSEEK_BASE_URL`、`PUBLIC_BASE_URL = https://api.deepseek.com/anthropic`。
- **S18 packages/llm/llm-deepseek-api-key/README.md**：`.../packages/llm/llm-deepseek-api-key/README.md`。`apiKeyEnv` 默认 `DEEPSEEK_API_KEY`。
- **S19 packages/llm/llm-pi-ai/README.md**：`.../packages/llm/llm-pi-ai/README.md`。`providers` 字典、`api: openai-completions`、`baseURL`、`compat`。
- **S20 packages/mcp/mcp-client/README.md**：`.../packages/mcp/mcp-client/README.md`。`stdio` 与 `streamable-http`，`mcp__<服务名>__<工具名>`，`toolCallTimeoutMs` 默认 60,000。
- **S21 packages/mcp/mcp-manager/README.md 与 packages/mcp/mcp-account/README.md**：`.../packages/mcp/mcp-manager/README.md`、`.../packages/mcp/mcp-account/README.md`。全局服务、authorize、sign-out。
- **S22 packages/interaction/user-questions/README.md 与 packages/interaction/tool-ask-user/README.md**：`.../packages/interaction/user-questions/README.md`、`.../packages/interaction/tool-ask-user/README.md`。`ask()` 与 `askTimed()`，`continued`，subagent 不能提问。
- **S23 packages/interaction/user-approval/README.md**：`.../packages/interaction/user-approval/README.md`。工具审批。
- **S24 packages/subagent/subagent/README.md、subagent-spawn-in-process、subagent-fork-in-process、tool-subagent**：`.../packages/subagent/subagent/README.md`、`.../packages/subagent/subagent-spawn-in-process/README.md`、`.../packages/subagent/subagent-fork-in-process/README.md`、`.../packages/subagent/tool-subagent/README.md`。`maxActiveSubagents` 默认 8，spawn 与 fork 的差异，completion notice。
- **S25 packages/guard/timeout-policy/README.md 与 packages/guard/repeat-tool-reminder/README.md**：`.../packages/guard/timeout-policy/README.md`、`.../packages/guard/repeat-tool-reminder/README.md`。协作式超时、重复调用提醒。
- **S26 packages/skill/skill-filesystem/README.md**：`.../packages/skill/skill-filesystem/README.md`。Skill 的扫描根目录。
- **S27 packages/session/session-persistence-jsonl、session-persistence-sqlite、session-checkpoint-policy 与 packages/experimental/session-auto-resume**：对应 README 路径位于 `.../packages/session/`、`.../packages/experimental/`。JSONL 默认、SQLite 可选、checkpoint、自动恢复。
- **S28 packages/bundle/sdk-minimal/README.md、sdk-app/README.md、base/README.md**：`.../packages/bundle/sdk-minimal/README.md`、`.../packages/bundle/sdk-app/README.md`、`.../packages/bundle/base/README.md`。profile 工具清单、图片附件路径、审批策略。
- **S29 packages/api/gateway/README.md、docs/api-gateway.md、packages/host/authentication-token/README.md**：`.../packages/api/gateway/README.md`、`.../docs/api-gateway.md`、`.../packages/host/authentication-token/README.md`。Typert `/api`、Owner 与 Peer、launch token 与 Cookie。
- **S30 packages/session/session-log-deepseek/README.md**：`.../packages/session/session-log-deepseek/README.md`。会话日志上传的默认域与 `DSH_SESSION_LOG_ALLOW_CUSTOM_ENDPOINTS`。
- **S31 docs/user/develop/basic/tool.md**：`.../docs/user/develop/basic/tool.md`。`defineTool` 示例。
- **S32 package.json（根）**：`.../package.json`。`engines`：`node ^24.22.3 || >=26.13.1`，`packageManager: pnpm@11.28.5`。
- **S33 Releases API**：`https://api.github.com/repos/deepseek-ai/deepseek-harness/releases?per_page=10`。alpha.1（2026-11-22）、alpha.2（2026-11-22）、alpha.3（2026-11-28）、alpha.4（2026-12-05）的发布说明与 prerelease 标记。
- **S34 Tags API**：`https://api.github.com/repos/deepseek-ai/deepseek-harness/tags?per_page=10`。`dsh-v0.2.3-alpha.4` 指向 `da0d9842537f4ce472691d53ad9467eaa5a0b0a8`。
- **S35 Commits API**：`https://api.github.com/repos/deepseek-ai/deepseek-harness/commits/master`。确定的 SHA `da0d9842537f4ce472691d53ad9467eaa5a0b0a8`，2026-12-05 合并。
- **S36 文件树 API**：`https://api.github.com/repos/deepseek-ai/deepseek-harness/git/trees/da0d9842537f4ce472691d53ad9467eaa5a0b0a8?recursive=1`。28,849 条，未截断。用于确认 `python/` 目录、包列表与 `docs/user/guide/python-sdk.md` 的存在。
- **S37 PyPI**：`https://pypi.org/pypi/deepseek-harness-sdk/json` 与 `https://pypi.org/pypi/deepseek-harness-runtime-bin/json`。两者版本均为 `0.2.3a3`，`requires_python >=3.10`。
- **S38 npm Registry**：`https://registry.npmjs.org/@deepseek-ai%2fdsh`。`dist-tags.latest` 为 `0.2.2-rc.5`，创建时间 2026-08-10。
- **本地来源**：`C:\Users\daneding\projects\langgraph-poc\README.md`、`CONTEXT.md`、`docs\research\openai-agents-python.md`；S39 为 `src/lgagent/` 下的 `graph.py`、`engine.py`、`models.py` 等（只读）。

## 未核实事项汇总

- DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、图片输入与 `reasoning_content` 回放，均未实测（S17、S19）。
- `llm-pi-ai` 的 `openai-completions` 路由对 tool calling 与流式的覆盖范围，未逐项核实源码。
- 是否存在 run 级超时、最大步数的原生配置。源码与文档中未找到（S6、S15）。
- 子智能体级超时的配置项（S24）。
- `on_notification` 是否包含 token 级 `text delta` 事件（S15）。
- MCP OAuth 凭据的存储后端是否为 SQLite，以及 `credentials-local` 的具体实现（S21）。
- `skill-filesystem` 中“user 根目录”的具体路径，及是否位于 `DSH_HOME` 之下（S26）。
- 遥测的默认开关，以及完整 `sdk` profile 是否默认上报（S28）。
- `DEEPSEEK_BASE_URL` 应指向 Messages 根地址还是 `/v1`（S14 与 S17 不一致）。
- PyPI 的 `0.2.3a3` 与仓库 `alpha.4` 之间的差异原因，以及 alpha.4 是否发布到了 PyPI（S37）。
- 本机 CPU 架构（需确认为 Windows x64）。
- Cordis 的 arXiv 论文（`arxiv.org/abs/2608.25512`）与 Cordis 仓库未阅读。本文对插件模型的描述只依据 dsh 仓库内的 `docs/architecture.md` 与 `docs/user/develop/basic/tool.md`（S4、S31）。
- 方案 A、C 的工作量估计为人工判断，未做原型验证。
- `session-persistence-sqlite` 与 `session-checkpoint-policy` 在 Python SDK 中的组合方式，未实际运行验证（S27）。
- 本次调研没有安装或运行任何 dsh 代码，结论基于源码、文档与元数据阅读。
