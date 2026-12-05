---
type: grilling
status: closed
assignee: agent
blocked-by: [02]
---
# 检查放在哪里：guard 节点还是引擎层

## Question

检查代码放哪一层？候选：

- LangGraph 里 `START → guard → agent` 的 guard 节点（调研里的方案 A）；
- `Engine.send` 里、进图之前。

要看的约束：
- 被拦截的用户消息和拒绝回复要「照常留在 Session 的消息里」，Run 正常结束；
- Form 回答（`reply`）和 `resume` 不经过 `START`，要不要检查要明确；
- 同一 Session 同时只有一个 Run，`interrupt` 要能打断进行中的检查；
- 检查出错时 Run 以错误结束，且「用户可以重发」，所以出错时用户消息在 checkpoint 里的状态要定（保留还是丢弃，丢弃会不会让重发重复）；
- Subagent 的任务描述是否检查（`CONTEXT.md` 说是「用户消息」，Subagent 不在其内，需确认）。

## Resolution

1. **位置**：图里 `START → guard → agent` 的 guard 节点，不放在 `Engine.send`。拦截时 guard 追加拒绝回复并走向 END，Run 正常结束；事件走现成的 `updates` 路径，`interrupt` 与 `run_timeout` 自然生效。
2. **覆盖范围**：只检查 `send`。`reply`、`cancel`、`resume` 不经过 `START`，不检查（`resume` 接的是已通过检查的消息）。Form 的回答算不算「用户消息」归 04。
3. **Subagent**：任务描述不检查，guard 只加在主图；`CONTEXT.md` 的「用户消息」不含 Subagent。
4. **出错残留**：用户消息在图开始时已落盘，检查出错、被 interrupt、超时、进程被杀都会残留一条没通过检查的消息。
   - guard 放行时给该消息打标记（`additional_kwargs["checked"]`）。
   - `send` 的 `build()` 里，若末尾是没有标记、也没有回复的 `HumanMessage`，先用 `RemoveMessage` 删掉再追加新消息，重发后 checkpoint 里只有一份。
   - Agent 调模型失败后留下的、已有标记的用户消息不受影响，行为不变。
   - 被删消息的附件文件暂保留不清理，是否清理留给 08。

留给后续 ticket：拒绝消息的事件形态与各端展示（07）、超时重试与附件残留清理（08）；`messages` 流目前只放行 `agent` 节点，guard 写的拒绝回复要从 `updates` 还是放开 `messages` 过滤带出，归 07。
