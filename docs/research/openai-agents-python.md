# OpenAI Agents SDK（openai-agents-python）接入调研

- 调研日期：2026-12-07（下文所有来源均在该日访问）
- 版本：`openai-agents` 0.26.2，GitHub 最新 release `v0.26.2`（2026-12-01，commit `24c238d28c9910d78d6166a91ddb3cc3c3b2efd0`）。源码引用以该 tag 为准（S2、S3）。
- Python 版本范围：SDK 为 `>=3.10`（S3、S4）；与本项目约束取交集为 3.12–3.13。
- 项目约束：`requires-python = ">=3.12,<3.14"`；`uv.lock` 中 `openai` 3.63.0、`langchain-openai` 1.8.6、`mcp` 1.30.0、`starlette` 1.10.0（S39）。
- 凡是没有来源支撑的内容，都标注为「未核实」。

## 结论摘要

1. **结论：部分可以。**
   - SDK 覆盖本项目的 Agent 循环、并行工具调用、把子 Agent 当工具调用、远程与本地 MCP、对话历史 Session、工具审批的暂停与恢复（状态可序列化）、输入护栏（S7、S12、S13、S14、S18、S24）。
   - 它不提供 HTTP/SSE 服务、结构化 Form、按用户隔离的 MCP 连接与 OAuth 授权流程、非沙箱 Skill、run 级超时、步级检查点。这些要自己实现（S1、S6、S9、S14、S37）。
2. **Form 不能原生支持。** SDK 的暂停只有“工具需要审批”一种（S7）。可以把 `AskForm` 做成 `needs_approval=True` 的工具，但 `approve` / `reject` 不携带结构化答案，需要旁路存储（推断，未实测，见「关键差异」）（S20、S21）。
3. **可以跨进程恢复，但持久化要自己做。** `RunState.to_json()` 与 `RunState.from_json()` 可保存和恢复待审批的 Run（S7）。SDK 不替你存储，快照也不做认证；官方示例明确说它不是可部署的 HTTP 服务（S7、S35）。
4. **数据政策必须先处理。** Tracing 默认开启（S8）。`set_default_openai_client()` 的 `use_for_tracing` 默认为 `True`，会把该客户端的 key 用于 trace 上传（S26、S27）；上传地址在源码中硬编码为 `https://api.openai.com/v1/traces/ingest`（S25）。接入时必须设 `use_for_tracing=False` 并关闭 tracing（S36、S8）。
5. **依赖与 Python 版本可以共存。** 在临时目录按本项目依赖加 `openai-agents==0.26.2` 做解析，3.12 与 3.13 均成功。相对不含它的基线，只新增 `openai-agents` 与 `griffelib` 两个包，已有包版本未变（S38）。这只是解析，未安装、未运行。
6. **迁移不是“只换引擎层”就能完成。** 粗估 `graph.py`、`subagent.py` 需全部重写，`wire.py` 与 `engine.py` 的 Run / 检查点部分也要重写；`server.py`、`sessions.py`、`skills.py`、`mcp_config.py` 等可保留（人工估计，见「接入方式的可选方案」）。
7. **版本风险。** 仓库另有 `v1.0.0-alpha.1` 至 `alpha.4` 预发布线，其中 `openai_agents` 的默认运行时换成了 Codex harness；alpha.3 的说明写明不发布到 PyPI，且未指定版本的安装可能选到 v0（S2）。必须锁定 0.26.x。

## 背景与版本

- SDK 定位为多 Agent 工作流的轻量框架，提供 Agent、Runner、工具、`handoff` 与 `as_tool`、guardrail、Human-in-the-loop、Session 与 tracing；支持 Responses 与 Chat Completions 两种 API（S1、S6）。
- 版本：GitHub 将 `v0.26.2` 标为 Latest（S2）；PyPI 最新版同为 0.26.2（S4）；`main` 分支 `pyproject.toml` 与该 tag 版本号一致（S3）。
- Python 与依赖：`requires-python >=3.10`（S3、S4）。核心依赖包括 `openai>=3.0.0,<4`、`pydantic>=2.12.2,<3`、`mcp>=1.30.0,<3`（排除 2.0 与 2.1）、`httpx2`、`websockets`、`starlette>=1.3.1`、`griffelib`；SQLAlchemy、Redis、LiteLLM、any-llm 等是可选 extras（S3、S4）。

## 本仓库现状（只读）

- 图：`build_graph` 为 `guard → agent → (tools | task | ask_form) → agent`，由 LangGraph `StateGraph` 编译，检查点存放在 `AsyncSqliteSaver`（S39：`graph.py`、`engine.py`）。
- 暂停：`ask_form` 节点调用 `interrupt()`，恢复时该节点从头执行，所以之前不能有副作用（S39：`graph.py` 第 144 行注释）。
- Subagent：`task` 节点以 `{session_id}:{subagent_id}` 为线程运行子图，并行由 `Send` 完成，超时 `subagent_timeout`（默认 120 秒）（S39）。
- 护栏：`max_steps=50`（LangGraph `recursion_limit`）、`run_timeout=600` 秒、`tool_timeout=120` 秒（S39：`engine.py`）。
- 模型：`ChatOpenAI`，默认 DMXAPI 地址，超时 60 秒，`max_retries=2`（S39：`models.py`）。
- 其他：Session 登记表、附件表、每用户每服务的 MCP 连接池、Run 之外的 OAuth 授权、Skill 工具、话题检查节点（S39：`sessions.py`、`attachments.py`、`mcp_pool.py`、`mcp_oauth.py`、`skills.py`、`topics.py`）。

## 能力映射

| 当前项目能力 | openai-agents-python 的对应 | 支持程度 | 来源 |
|---|---|---|---|
| 多 Session 的 HTTP + SSE 服务（`server.py`） | 库，没有内置 HTTP 服务；可用 `Runner.run_streamed` 的事件流作为 SSE 数据源 | 需自行实现（保留现有 `server.py`） | S1、S6、S15 |
| 按 `X-User-Id` 隔离用户 | 无用户概念；用 `context`（`RunContextWrapper`）携带 `user_id`，权限由应用决定 | 需自行实现 | S16、S35 |
| SQLite 会话登记（归属、标题、分页） | 无；`SQLiteSession` 只存对话项，表为 `agent_sessions` / `agent_messages` | 需自行实现 | S24 |
| 对话持久化 | Session 保存对话项，文档称每次 run 后写入；源码中还有多处分批写入点，每轮时机未逐行核实 | 原生（有限） | S10、S40 |
| 同一 Session 同时只有一个 Run | 文档未提及互斥机制；未核实，需自行加锁（推断） | 需自行实现 | 未核实 |
| Form：AskForm 暂停，回答或取消后继续 | 无原生结构化表单。唯一的暂停是工具审批（`approve` / `reject`）。可把 AskForm 做成 `needs_approval=True` 的工具，取消可用 `reject(rejection_message=...)` | 需自行实现（推断，未实测） | S7、S16、S20、S21 |
| 续跑被打断的 Run（审批暂停） | `result.to_state()` → `RunState.to_json()`；之后 `RunState.from_json(agent, data)` 再 `Runner.run(agent, state)`，需用同一顶层 Agent | 原生（仅审批暂停点） | S7、S20 |
| 进程被杀后的中间进展 | 无 LangGraph 式步级检查点；工具已执行但状态未保存时可能重复执行，官方明确 exactly-once 不保证 | 不支持 | S7、S40 |
| 取消 Run，留下可续跑的状态 | `RunResultStreaming.cancel(mode="immediate" \| "after_turn")`；`after_turn` 的结果可续跑；`immediate` 之后能否续跑未核实 | 原生（有限） | S11、S22 |
| 删除 Session（对话、附件、登记） | `SQLiteSession` 提供 `clear_session`；附件与登记不归 SDK 管 | 需自行实现（对话部分原生） | S24 |
| Subagent 并行（一轮内多次 `Task`） | `Agent.as_tool()`；同一轮的多个函数工具调用由 `gather_with_cancel` 并发执行，`max_function_tool_concurrency` 限流。文档未专门描述 `as_tool` 的并行 | 原生（源码确认） | S12、S23、S30 |
| Subagent 隔离上下文，只收任务描述 | `as_tool` 默认只传 `input` 字段；不传 `session` 时子 Run 没有历史。但 context 与审批状态在同一 wrapper 内共享 | 原生（默认行为） | S12、S16 |
| Subagent 不能提问、不能再派生 Subagent | 不是默认约束。子 Agent 的审批会冒泡到外层 Run；子 Agent 能否再 `as_tool` 取决于它拿到的工具，需自行裁剪 | 需自行实现 | S7、S12 |
| Subagent 超时与 `task.*` 事件 | `as_tool` 无超时参数；`ModelSettings.timeout` 只限单次模型调用，不限整个 Run；`function_tool(timeout=)` 只对 async 函数生效；`task.started` / `task.stopped` 事件需自己发 | 需自行实现 | S9、S12、S30、S32 |
| 流式 token 与工具事件 | `Runner.run_streamed` + `stream_events()`：`raw_response_event`（文本增量）、`run_item_stream_event`（工具调用与结果）。审批暂停时流结束，`interruptions` 给出待审批项 | 原生（事件源）；SSE 映射需自行实现 | S15 |
| MCP streamable_http（每用户一个连接） | `MCPServerStreamableHttp`，参数含 `url`、`headers`、`timeout`、`auth`、`httpx_client_factory`。连接生命周期由应用用 `async with` 或自行管理，无按用户的连接池 | 需自行实现（有原生类） | S14、S33 |
| MCP stdio（仅全局） | `MCPServerStdio` | 原生 | S14 |
| MCP OAuth：Run 之外授权、凭据 SQLite 存储、SSRF 检查 | 只提供 `auth`（`httpx.Auth`）与 `httpx_client_factory` 挂接点；无授权流程、无凭据存储、无“Run 之外授权”语义。挂接点可接现有 `mcp_oauth.py` 的思路（推断） | 需自行实现 | S14、S33 |
| Skill（`SKILL.md`，按需用 `Skill` 工具加载） | 非沙箱没有 Skill 机制；Skill 只出现在 `sandbox/capabilities/skills` | 不支持（非沙箱） | S37 |
| 话题限制：输入检查，拦截后不调用 Agent | `input_guardrail`；`run_in_parallel=False` 时在 Agent 之前完成；tripwire 抛出 `InputGuardrailTripwireTriggered`；guardrail 函数内可用另一个 Agent 做判定 | 原生（机制）；拒绝语、`topic.blocked` 事件、失败闭合需自行实现 | S13、S31、S34 |
| 附件（图片、文本，校验后随消息交给模型） | 无附件存储。Chat Completions 转换器接受 `image_url` 内容并转成 `input_image`；文本需自行内联；校验与存储需自行实现 | 需自行实现（图片路径有源码，未实测） | S29 |
| OpenAI 兼容端点（DMXAPI，deepseek 模型）+ 工具调用 + 流式 | `OpenAIChatCompletionsModel(model, openai_client=AsyncOpenAI(base_url=..., api_key=...))`；`set_default_openai_api("chat_completions")`；有 `stream_response`。Chat Completions 下 Responses 专有字段被静默丢弃；音频输出不支持 | 原生（文档与示例支持）；DMXAPI / deepseek 实测未核实 | S9、S28、S36 |
| 模型超时与重试（60 秒，重试 2 次） | `ModelSettings.timeout` 作用于每次尝试；重试需 `ModelSettings(retry=ModelRetrySettings(...))` 显式开启，默认不重试 | 原生（需配置） | S9、S32 |
| 步数上限 `max_steps=50` | `max_turns`，默认 10，计的是 LLM 调用轮数，超出抛 `MaxTurnsExceeded`；`error_handlers` 可改为受控输出。单位与 LangGraph 步数不同 | 原生（单位不同） | S11、S19、S34 |
| run 级超时 `run_timeout=600` 秒 | 无 run 级超时。文档明确 `ModelSettings.timeout` “does not limit the full agent run”；需用 `asyncio.timeout` 包住 Runner 调用（推断） | 需自行实现 | S9 |
| 单工具超时 `tool_timeout=120` 秒（超时得到 `Tool failed: TimeoutError`） | `@function_tool(timeout=...)`，默认 `timeout_behavior="error_as_result"`，把超时文字回给模型；仅 async 函数；MCP 工具是否生效未核实 | 原生（有限） | S12 |
| 追踪（本项目没有） | 默认开启，上传到 `api.openai.com`；`trace_include_sensitive_data` 默认 `True` | 原生，但与数据政策冲突，需关闭 | S8、S25 |
| Python 3.12–3.13 | `requires-python >=3.10`；3.12 与 3.13 解析成功 | 原生（兼容） | S3、S4、S38 |

## 关键差异

1. **执行模型不同。** LangGraph 是显式图：节点、条件边、State、按线程的检查点。本项目的 Subagent、Form、话题检查都是图节点。SDK 是 Runner 的 agent loop：模型 → 工具 → 模型，直到没有工具调用或到达 `max_turns`（S18、S11）。Subagent 变成工具（`as_tool`），话题检查变成 guardrail（S12、S13）。
2. **暂停机制不同，这是 Form 的根本问题。** LangGraph 的 `interrupt()` 可以在节点任何位置暂停，恢复时节点从头执行。SDK 的暂停只有“需要审批的工具”一种，结果里是 `interruptions`（S7）。因此 Form 不是原生能力。
3. **Form 的两种映射（均未实测）。**
   - 方案 F1：保持同一 Run 暂停、答复后继续。`AskForm` 设为 `needs_approval=True`，字段从 `ToolApprovalItem.arguments` 渲染（S21）；答复时先把答案按 `tool_call_id` 存到应用侧，再 `approve`；工具函数通过 `ToolContext.tool_call_id` 取到答案并返回（S16）。取消用 `reject(rejection_message=...)`（S20）。风险：审批语义被挪作他用；`always_approve` 必须保持 `False`（S7）。
   - 方案 F2：不暂停，用“结束 Run”表达。`AskForm` 作为终止工具，`tool_use_behavior` 设为 `"stop_on_first_tool"` 或 `StopAtTools`（S17）；用户的回答作为下一条消息进入新 Run。它与当前语义不同（不是同一个 Run 续跑），但不依赖审批语义（推断）。
   - 两种方案都可以复用 `forms.py` 的 pydantic 校验（S39）。
4. **状态与检查点。** LangGraph 在每个 step 持久化（`durability="sync"`，S39）。SDK 的对话项由 Session 保存（S10），待审批状态由应用保存 `RunState`（S7）。崩溃恢复的粒度更粗。
5. **护栏行为不同。** 本项目的 guard 节点在拦截时写入一条拒绝 AI 消息并正常结束（S39：`graph.py`）。SDK 的 tripwire 抛出异常并停止 Agent 执行（S13），没有“返回拒绝消息并正常结束”的原生行为。拒绝消息、`topic.blocked` 事件、检查出错时的失败闭合（`TopicCheckFailed`），都要在 catch 处自己实现。
6. **超时层级不同。** 本项目有 run、subagent、tool 三层超时（S39）。SDK 只有模型调用超时与 async 函数工具超时（S9、S12），run 与 subagent 级要自己包 `asyncio.timeout`。
7. **流式事件不同。** LangGraph 的三路 `stream_mode`（`messages`、`updates`、`custom`）被合并为 SDK 的一条 `stream_events()`（S15）。`wire.py` 必须按新事件重写映射，但对外 SSE 事件名可以保持不变。

## 接入方式的可选方案

- **方案 A：在保持对外协议不变的前提下替换引擎内部实现。** 保留 `Engine` 的公共方法与 SSE 事件名，把 `graph.py`、`subagent.py` 换成 `Agent` 定义、`as_tool`、guardrail，并把 `wire.py` 改为从 `stream_events` 映射。
  - 优点：去掉 LangGraph / LangChain 消息层的依赖；Runner、`as_tool`、guardrail、MCP 挂接点的语义更直接（S12、S13、S14）；agent loop 由 SDK 维护。
  - 缺点：失去步级检查点与原生 `interrupt()`；Form 与 Subagent 约束都要补；SDK 大版本（1.x）变化要持续适配；工作量大。
- **方案 B：保留 LangGraph，不迁移。**
  - 优点：零改动，已有测试；步级检查点与原生 `interrupt()` 与 Form 语义一致。
  - 缺点：拿不到 SDK 上游的 tracing 与 HITL 维护。
- **方案 C：混用，子 Agent 在图节点内调用 SDK 的 Runner。**
  - 不推荐。两套循环、两套工具调用记录（`kind`）、两套事件，维护成本高于收益（推断）。
- **方案 D：先做最小 PoC，再决定 A 或 B。** 在独立目录用 SDK 验证四个场景：AskForm 审批暂停、并行 `as_tool`、`RunState` 跨进程恢复、输入 guardrail 拦截。通过后再决定。

**改动范围的人工估计（未实际改写验证）：**

- 必须重写或删除：`graph.py`（161 行，整体）、`subagent.py`（38 行，整体）。
- 大部分要重写：`engine.py`（541 行）中的 `_backfill`、`_unanswered_calls`、`_abandon`、`_drop_unchecked`、`_drive`、`_run`，以及 `reply` / `cancel` / `resume` 的构造；`wire.py`（69 行）的 `to_events` 与 `_update`。
- 需要改接口但逻辑可留：`topics.py` 的 `classify` 改为 guardrail 函数；`attachments.py` 的 `with_attachments` 依赖 LangChain 消息类型；`catalog.py` 的 `Toolset` 改为 SDK 工具列表；`skills.py` 的 `Skill` 工具改为 SDK 函数工具。
- 基本保留：`server.py` 的路由与错误映射、`sessions.py`、`forms.py`（pydantic 校验）、`mcp_config.py`、`mcp_oauth.py`、`mcp_credentials.py`（需接到 `auth` 挂接点）、`models.py` 的配置读取。
- 粗估：约 800 行的引擎核心代码中，大部分需要改写；外围的 HTTP、会话登记、附件存储、配置读取可保留。

## 风险与限制

1. **版本线分叉。** `v1.0.0-alpha` 系列以 Codex harness 作为 `openai_agents` 的运行时，且不在 PyPI 上发布。未指定版本的安装可能选到 v0（S2）。必须锁定 0.26.x。
2. **数据外发。** Tracing 默认开启（S8），默认包含敏感数据（`trace_include_sensitive_data` 默认 `True`，S8）。trace 上传固定发往 `api.openai.com`（S25）。`set_default_openai_client(client)` 默认 `use_for_tracing=True`，会把 DMXAPI 客户端的 key 用于上传（S26、S27）。这意味着 DMXAPI 的 key 会被发往 OpenAI 端点，必须避免。官方示例的做法是 `use_for_tracing=False` 加 `set_tracing_disabled(True)`（S36）。
3. **暂停快照未认证。** `RunState.from_json()` 不认证快照，也不认证提交人。快照包含工具参数与审批记录。需要服务端存储、鉴权、防重放与原子消费（S7，第 209 至 226 行）。
4. **工具副作用不保证只执行一次。** 审批后、状态保存前进程被杀，恢复时可能重复执行工具（S7，第 226 行）。
5. **无 run 级超时，无步级检查点。** 见上文「能力映射」（S7、S9）。
6. **Chat Completions 的限制。** Responses 专有字段被静默丢弃；音频输出不支持；`finish_reason="length"` 且无内容时抛 `ModelBehaviorError`（S9，第 679、699、701 行）。
7. **目标模型兼容性未实测。** DMXAPI 与 `deepseek-v4.1-flash-1017` 的 tool calling、流式、图片输入未测试（S9、S28）。源码对 `reasoning_content` 有专门的回放逻辑（S29）。是否满足 DeepSeek 思考模式的要求，「未核实」。
8. **输入 tripwire 不生成回复。** guardrail 的 tripwire 抛异常（S13，第 86 行）。拒绝语、事件、失败闭合都要自己做。
9. **子 Agent 隔离只是默认值。** 子 Agent 可以拿到审批工具或再次 `as_tool`（S7、S12），裁剪工具集必须自己做。
10. **MCP 版本分支。** SDK 对 `mcp` v1 与 v2 使用不同的 HTTP 类型。本项目使用 `mcp` 1.30，应传 `httpx.Auth` 与 `httpx.AsyncClient` 的 v1 类型（S14，第 51 至 55 行）。
11. **依赖只在 Windows 标记下解析。** Linux 与 macOS 的 wheel 可用性未核实（S38）。
12. **官方站点与 tag 文档可能不一致。** 本文以 tag `v0.26.2` 的 Markdown 为准，未逐一打开官方站点的子页面（S6）。

## 来源列表

访问日期均为 2026-12-07。

- **S1 GitHub 仓库页**：`https://github.com/openai/openai-agents-python`。用于定位（“provider-agnostic，支持 Responses 与 Chat Completions，以及 100+ 其他 LLM”）、默认分支 `main`、Python 3.10 或更新的说明。
- **S2 Releases 页**：`https://github.com/openai/openai-agents-python/releases`。`v0.26.2` 标为 Latest，2026-12-01，commit `24c238d28c9910d78d6166a91ddb3cc3c3b2efd0`；`v1.0.0-alpha.1` 至 `alpha.4` 为预发布（alpha.3 说明“不发布到 PyPI”，并写明未指定版本的安装可能选到 v0；alpha.2 说明中有 `Agent.as_tool()` 取消时 250 毫秒清理期限的说法，仅作线索，不适用于 0.26.2）。
- **S3 pyproject.toml（tag v0.26.2）**：`https://raw.githubusercontent.com/openai/openai-agents-python/v0.26.2/pyproject.toml`。`requires-python = ">=3.10"`，依赖列表。同一文件在 `main` 分支（`.../main/pyproject.toml`）的版本号也是 0.26.2。
- **S4 PyPI openai-agents 元数据**：`https://pypi.org/pypi/openai-agents/json`。`version` 0.26.2，`requires_python >=3.10`，`requires_dist`。
- **S5 PyPI langchain-openai 元数据**：`https://pypi.org/pypi/langchain-openai/json`。`version` 1.8.7，依赖 `openai>=2.45.0`。
- **S6 官方文档首页**：`https://openai.github.io/openai-agents-python/`。用于库的定位与“Agents SDK 或 Responses API”的选择说明。
- **S7 Human-in-the-loop（tag v0.26.2）**：`https://raw.githubusercontent.com/openai/openai-agents-python/v0.26.2/docs/human_in_the_loop.md`（官方页 `https://openai.github.io/openai-agents-python/human_in_the_loop/`）。审批流程、`to_state` / `to_json` / `from_json`、快照未认证、exactly-once 不保证。
- **S8 Tracing（tag v0.26.2）**：`.../v0.26.2/docs/tracing.md`。默认开启；`OPENAI_AGENTS_DISABLE_TRACING=1` 与 `set_tracing_disabled(True)` 等关闭方式；`trace_include_sensitive_data` 默认值。
- **S9 Models（tag v0.26.2）**：`.../v0.26.2/docs/models/index.md`。Chat Completions 的用法；`ModelSettings.timeout`；`ModelRetrySettings` 显式开启；Chat Completions 兼容性限制（第 677 至 701 行）。
- **S10 Sessions（tag v0.26.2）**：`.../v0.26.2/docs/sessions/index.md`。“每次 run 后写入”；审批恢复时使用同一 Session。
- **S11 Running agents（tag v0.26.2）**：`.../v0.26.2/docs/running_agents.md`。`max_turns` 与 `MaxTurnsExceeded`；`cancel(mode="after_turn")` 后可续跑；`error_handlers`。
- **S12 Tools（tag v0.26.2）**：`.../v0.26.2/docs/tools.md`。`function_tool(timeout=...)` 与 `timeout_behavior`；`Agent.as_tool()` 的参数（第 730 行）、默认 `input` 字段（第 751 行）、`needs_approval` 与嵌套审批（第 781 行）。
- **S13 Guardrails（tag v0.26.2）**：`.../v0.26.2/docs/guardrails.md`。`run_in_parallel`；`InputGuardrailTripwireTriggered`；guardrail 中调用另一个 Agent 的示例。
- **S14 MCP（tag v0.26.2）**：`.../v0.26.2/docs/mcp.md`。`MCPServerStreamableHttp` / `MCPServerStdio`；`auth` 与 `httpx_client_factory` 的类型（第 51 至 55 行）；`async with` 示例（第 227 行）；`require_approval`。
- **S15 Streaming（tag v0.26.2）**：`.../v0.26.2/docs/streaming.md`。`stream_events()`、`raw_response_event`、`run_item_stream_event`、审批暂停时流结束。
- **S16 Context（tag v0.26.2）**：`.../v0.26.2/docs/context.md`。`RunContextWrapper`；同一 run 的 wrapper 共享 app context 与审批状态；`ToolContext` 提供 `tool_call_id`。
- **S17 Agents（tag v0.26.2）**：`.../v0.26.2/docs/agents.md`。`tool_use_behavior` 的 `run_llm_again`、`stop_on_first_tool`、`StopAtTools`；动态 instructions；`clone()`。
- **S18 run.py（tag v0.26.2）**：`.../v0.26.2/src/agents/run.py`。`Runner.run` 与 `run_streamed` 的签名：`max_turns`、`session`、`conversation_id`、`error_handlers`。
- **S19 run_config.py（tag v0.26.2）**：`.../v0.26.2/src/agents/run_config.py`。第 45 行 `DEFAULT_MAX_TURNS = 10`。
- **S20 run_state.py（tag v0.26.2）**：`.../v0.26.2/src/agents/run_state.py`。`approve(approval_item, always_approve=False)`（约第 1430 行）；`reject(approval_item, always_reject=False, *, rejection_message=None)`（约第 1448 行）；`CURRENT_SCHEMA_VERSION = "1.26"`（第 252 行）。
- **S21 items.py（tag v0.26.2）**：`.../v0.26.2/src/agents/items.py`。`ToolApprovalItem`（约第 556 行）；`arguments` 属性（约第 645 行）。
- **S22 result.py（tag v0.26.2）**：`.../v0.26.2/src/agents/result.py`。`RunResultStreaming.cancel(mode: "immediate" | "after_turn")`（约第 949 行）。
- **S23 run_internal/tool_execution.py（tag v0.26.2）**：`.../v0.26.2/src/agents/run_internal/tool_execution.py`。`gather_with_cancel`（约第 591 行）；`max_function_tool_concurrency`（约第 1604 行）。
- **S24 memory/sqlite_session.py（tag v0.26.2）**：`.../v0.26.2/src/agents/memory/sqlite_session.py`。`sqlite3` 加 `threading` 锁；异步方法用 `asyncio.to_thread`；表 `agent_sessions` / `agent_messages`（第 35 至 36 行）；`clear_session`（约第 527 行）。
- **S25 tracing/processors.py（tag v0.26.2）**：`.../v0.26.2/src/agents/tracing/processors.py`。`_OPENAI_TRACING_INGEST_ENDPOINT = "https://api.openai.com/v1/traces/ingest"`（第 46 行）；未设置 key 时跳过导出（约第 146 行）。
- **S26 _config.py（tag v0.26.2）**：`.../v0.26.2/src/agents/_config.py`。`set_default_openai_client`：`use_for_tracing` 为真时调用 `set_tracing_export_api_key(client.api_key)`（第 20 至 24 行）。
- **S27 __init__.py（tag v0.26.2）**：`.../v0.26.2/src/agents/__init__.py`。`set_default_openai_client(client, use_for_tracing=True)` 与 `set_default_openai_api`（约第 295 至 310 行）。
- **S28 models/openai_chatcompletions.py（tag v0.26.2）**：`.../v0.26.2/src/agents/models/openai_chatcompletions.py`。`OpenAIChatCompletionsModel`（第 55 行）；`stream_response`（第 472 行）。
- **S29 models/chatcmpl_converter.py（tag v0.26.2）**：`.../v0.26.2/src/agents/models/chatcmpl_converter.py`。`image_url` 转为 `input_image`（第 442 至 453 行，第 485 至 497 行）；`reasoning_content` 处理（约第 156 至 181 行）。
- **S30 agent.py（tag v0.26.2）**：`.../v0.26.2/src/agents/agent.py`。`clone`（约第 581 行）；`as_tool`（约第 647 行）。
- **S31 guardrail.py（tag v0.26.2）**：`.../v0.26.2/src/agents/guardrail.py`。`run_in_parallel` 默认值 `True`（第 100 行）。
- **S32 model_settings.py（tag v0.26.2）**：`.../v0.26.2/src/agents/model_settings.py`。`timeout` 字段（约第 215 至 220 行），说明只作用于单次尝试。
- **S33 mcp/server.py（tag v0.26.2）**：`.../v0.26.2/src/agents/mcp/server.py`。`MCPServerStreamableHttpParams` 含 `auth`（约第 2248 至 2272 行）。
- **S34 exceptions.py（tag v0.26.2）**：`.../v0.26.2/src/agents/exceptions.py`。`MaxTurnsExceeded`、`ModelTimeoutError`、`ToolTimeoutError`、`InputGuardrailTripwireTriggered` 等。
- **S35 examples/agent_patterns/human_in_the_loop_server.py（tag v0.26.2）**：`.../v0.26.2/examples/agent_patterns/human_in_the_loop_server.py`。文件头说明：服务端保存序列化 RunState，只接受客户端的决定；“不是可部署的 HTTP 服务”。
- **S36 examples/model_providers/custom_example_global.py（tag v0.26.2）**：`.../v0.26.2/examples/model_providers/custom_example_global.py`。`set_default_openai_client(client, use_for_tracing=False)`、`set_default_openai_api("chat_completions")`、`set_tracing_disabled(True)`。
- **S37 文件树（tag v0.26.2）**：`https://api.github.com/repos/openai/openai-agents-python/git/trees/v0.26.2?recursive=1`，共 1985 条。用于确认非沙箱路径下没有 Skill 模块（只有 `docs/ref/sandbox/capabilities/skills.md` 与沙箱路径下的 Skill）；`examples/agent_patterns` 与 `examples/model_providers` 下共 24 个 `.py`。
- **S38 本机临时解析（未安装）**：`C:\Users\daneding\AppData\Local\Temp\opencode\agents-resolve\`，`uv 0.13.12`，`uv pip compile`，平台标记 `x86_64-pc-windows-msvc`。输入 `requirements.in`（含 `openai-agents==0.26.2`）与 `base.in`（不含），输出 `with-agents-312.txt`、`with-agents-313.txt`、`base-312.txt`。这是本机一次性解析，不是外部来源，仅作证据使用；未写入仓库，也未修改 `.venv`。
- **S39 本仓库只读文件**：`README.md`、`CONTEXT.md`、`pyproject.toml`、`uv.lock`（`openai` 3.63.0、`langchain-openai` 1.8.6、`mcp` 1.30.0、`starlette` 1.10.0）、`src/lgagent/graph.py`、`engine.py`、`wire.py`、`server.py`、`subagent.py`、`forms.py`、`sessions.py`、`mcp_pool.py`、`mcp_oauth.py`、`topics.py`、`skills.py`、`attachments.py`、`models.py`、`tools.py`、`catalog.py`。
- **S40 Session 写入点（tag v0.26.2）**：`.../v0.26.2/src/agents/run_internal/session_persistence.py` 与 `.../v0.26.2/src/agents/run_internal/run_loop.py`。`save_result_to_session` 的多处调用（`run_loop.py` 约第 498、919、1333 行）；只能说明存在多个写入点，每轮的精确时机未核实。

## 未核实事项汇总

- 未安装 `openai-agents`，未运行任何 SDK 代码或示例。以上结论基于源码与文档阅读，加上一次临时目录的依赖解析（S38）。
- 未用 DMXAPI 与 `deepseek-v4.1-flash-1017` 测试 tool calling、流式、图片输入、`reasoning_content` 回放（S9、S28、S29）。
- 非流式 Run 中每轮写入 Session 的精确时机；进程被杀时最多丢失多少中间进展（S40 只说明存在多个写入点）。
- `RunResultStreaming.cancel(mode="immediate")` 之后能否 `resume`（S11 只写明 `after_turn` 可续跑）。
- input guardrail 抛出非 tripwire 异常时的行为；tripwire 时用户消息是否写入 Session（S13 只说明 `run_data` 的内容）。
- `function_tool(timeout=...)` 是否对 MCP 工具生效（S12 只写 async `@function_tool`）。
- 同一个 Agent 对象被并发 Run 共享是否安全（文档未说明）。
- 取消 Run 时子 Agent（`as_tool`）的清理时限与事件（S2 的 alpha.2 说明不适用于 0.26.2）。
- `tool_use_behavior` 的全部取值（S17 只列了三种；未逐一核对源码）。
- AskForm 的 F1 方案：`ToolApprovalItem` 除 `approve` / `reject` 外无法携带结构化答案，这是依据 S20 的参数列表做出的推断，未实测。
- 官方站点（S6）上的各子页面与 tag 文档是否一致：只打开了首页，其余以 tag 的 Markdown 为准。
- 依赖解析只在 `x86_64-pc-windows-msvc` 平台标记下进行；Linux 与 macOS 的 wheel 可用性未核实（S38）。
- 解析结果与仓库 `uv.lock` 不同（解析为 `langchain-openai` 1.8.7、`langchain-core` 1.9.2，lock 为 1.8.6、1.9.0）。“只新增两个包”的结论只与同批次的基线解析比较（S38、S39）。
- 方案 A 的改动范围是人工估计，未实际改写验证。
- DMXAPI 对 `openai` 3.x SDK 的兼容性，以及 `httpx2` 依赖是否影响现有 `langchain-openai` 的请求路径：未核实。
