---
type: grilling
status: closed
assignee: agent
blocked-by: [03, 06]
---
# 拦截在事件与各端的表现

## Question

对外契约怎么表现「这条被拦截了」：

- SSE：拒绝语走现有的 `text.delta` 就够，还是要一个专门事件（如 `run.blocked`）让客户端能区分？`run.done` 还是别的收尾帧？
- `GET /sessions/{id}/messages` 历史里，被拦截的用户消息与拒绝回复如何标记，刷新后客户端是否还能认出它们？
- `Engine.send` 的事件流（`(mode, chunk)`）需要怎样的约定，`wire.py` 的 `_update` 与 `cli.py` 的 `render` 是否要为 guard 节点加分支（调研认为不加会因非 agent 节点按 ToolMessage 读取而出错）。
- playground 是否要有可见区分（徽标之类），还是与普通回复一样？

注意：这是对外契约，改动要同时覆盖 Engine、HTTP/SSE、CLI、playground 四处；README 里的事件约定要同步。

## Resolution

1. **SSE**：拦截时发专门事件 `topic.blocked {text}`，`text` 是拒绝语全文，之后照常 `run.done`（Run 正常结束）。不用 `text.delta`，也不用 `run.*` 命名，避免被当成收尾帧。放行的消息没有额外事件。
2. **历史**：`GET /sessions/{id}/messages` 里，拒绝回复多一个字段 `blocked: true`（来自 `AIMessage.additional_kwargs["blocked"]`，`wire.message_json` 输出）。被拦截的用户消息看起来和普通用户消息一样；`checked` 是引擎内部标记，不对外。
3. **Engine 事件流与各端**：
   - `Engine.send` 的流里，拦截时有一条 `("custom", {"event": "topic.blocked", "text": ...})`，以及 guard 节点自己的 `("updates", {"guard": ...})`。`custom` 块经 `wire.to_events` 原样变成 SSE 事件，不用改。
   - `wire._update` 对 `guard` 节点返回空列表：它的 `updates` 带的是 `HumanMessage` 或 `AIMessage`，没有 `tool_call_id`，按 ToolMessage 读会抛 `AttributeError`（来自代码阅读，未运行验证）。
   - `cli.render` 对 `topic.blocked` 打印 `text`，guard 的 `updates` 照旧忽略。
4. **`reason`**：只进服务端日志，不进任何事件。这条修订 02 里「`reason` 进日志和事件」的说法：事件里不带。日志形态归 08。
5. **playground**：拒绝回复带「已拦截」小徽标，实时（`topic.blocked`）和刷新后（历史的 `blocked: true`）都有，与现有工具种类徽标同类。

要同步的文档与演示：README 的事件约定（SSE 事件列表、历史消息字段）、`playground` 说明、`tests/playground_demo.py`（加一个 `topics.md` 的演示）。这些写进 spec，不在这个 ticket 里改。

留给后续 ticket：guard 日志与指标（08）。
