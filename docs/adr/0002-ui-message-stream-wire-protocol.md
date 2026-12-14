# 对外协议换成 AI SDK 的 UIMessageStream，引擎仍是 LangGraph

HTTP 流原来是自定义 SSE（`text.delta`、`tool.call`、`task.*`、`form.requested`、`run.done`），playground 自己解析。我们决定：引擎（Run、Form 的 `interrupt`、Subagent、MCP、会话登记）不动，只把线上格式换成 Vercel AI SDK 的 UIMessageStream（决定时为 v6，之后升到 v7，见第 18 行），后端用 `ai-sdk-stream-python` 写帧，前端用 `useChat`。旧协议完全替换，不并存。

## Considered Options

- **整体迁到 Node + TypeScript，用 AI SDK 的 `ToolLoopAgent`**（见 `docs/research/ai-sdk-agent-feasibility.md`）：AI SDK 原生，但会话登记、MCP 连接池、OAuth、Skill、护栏、中断续跑、附件都要重写，LangGraph 检查点里的历史也带不过去。
- **保留 LangGraph，只换协议层（采用）**：`ai-sdk-stream-python` 只是协议编码器，不含 agent 循环，正好只替换 `wire.py` 和前端；Run 的暂停、续跑、中断语义不变。
- **新旧协议并存**：唯一消费者是 playground，并存只会多维护一套。

## Consequences

- 一个 Run 对应一条 assistant UIMessage，id 为 `a-<该 Run 的用户消息 id>`，所以 Form 回答后的续流、`resume`、断线重放都落在同一条消息上。
- Form 的暂停是"`AskForm` 的 `tool-input-available` 之后没有输出，流以 `finishReason: "tool-calls"` 结束"。回答仍走 `/form/reply`，由自定义 transport 按最后一条 assistant 消息里 `AskForm` 部件的状态选择端点；Run 仍是服务端真正暂停，不是"请求结束 + 客户端回填历史"。
- 服务端只读最后一条用户消息，客户端发来的历史一律忽略，检查点仍是唯一数据源。
- Subagent 进度用 `data-subagent`（`status`、`toolCount`、`lastTool`，按 `id` 整体替换，重放幂等），Subagent 的过程（文字、工具调用、工具结果）用 `transient` 的 `data-subagent-*` 帧按顺序发出，客户端为每个 Subagent 自己拼出过程，不进消息；调用和结果用 `call_id`（工具调用 id）配对，因为一步里可以并行调用多个工具。过程只在 Run 进行时可见（运行中刷新重连，Run 的缓冲会重放这些帧），Run 结束后刷新只剩 `Task` 调用的最终结果。playground 不再有"查看 Subagent 的过程"按钮，`/subagents/{id}/messages` 保留为接口，但没有调用方。接着前面回复往下跑的 Run（Form 回答、`resume`）里，它之前的 Subagent 过程不会重放。把过程写进历史要多读 N 个 Subagent 线程，POC 里不值得。
- 模型的推理用标准的 `reasoning-start / reasoning-delta / reasoning-end` 帧，在这一步文字或工具调用之前发出，成为 assistant 消息里的 `reasoning` 部件，历史接口从检查点里的 `additional_kwargs["reasoning_content"]` 重建它，所以刷新后还在。`ChatOpenAI` 不提取 OpenAI 兼容服务返回的 `delta.reasoning_content`，由 `models.py` 里一个很小的子类放进 `additional_kwargs`。推理不回传给模型。只显示主 Agent 的，Subagent 的不显示。
- 库面向 AI SDK v6 并要求 Python `<3.13`；前端钉在 `ai@7.1.5`。v7 的帧兼容由 `tests/test_wire_fixture.py`（编码器输出与 fixture 逐字节比对）与 `playground/src/core/wire.test.ts`（v7 的 `readUIMessageStream` 解析同一份 `playground/src/core/fixtures/wire.sse`）共同守护。
- 库的 `ctx.run()` 会把 `str(exc)` 发给客户端，我们不用它，终止事件只发异常类型名。
- 断线重放（`GET /events`）从 `start` 开始，客户端把它当作整条消息的替换；所以历史接口不必剔除进行中的 Run，重放覆盖它即可。`useChat` 的自动重发由自定义 `shouldSend` 决定，且每个答案只发一次：Run 在答案之后没有任何输出就结束时，内置的判断会一直重发。
- 接着前面回复往下跑的 Run（Form 回答、`resume`）的重放，以那条回复在 Run 开始时已有的内容开头（`Engine.subscribe` 先给出 `("history", messages)`，`RunStream.carry` 把它写成帧）。客户端在 `start` 把消息清空，如果重放以某个调用的结果开头，AI SDK 会抛 `No tool invocation found for tool call ID`，页面上只剩一行错误。
