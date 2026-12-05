---
type: grilling
status: closed
assignee: agent
blocked-by: [02, 03]
---
# 检查失败、延迟与可观测性

## Question

`CONTEXT.md` 已定「检查出错不放行，Run 以错误结束」。还要落实：

- 「出错」包括哪些：分类模型超时、HTTP 错误、输出无法解析？超时用多少秒，是否沿用 `LG_MODEL_TIMEOUT`，要不要重试一次再判错？
- Run 以错误结束时，`run.error` 带的异常类型名是什么（客户端据此提示「请重发」）？
- 每条消息多一次模型调用带来的首 token 延迟：是否接受，是否值得对明显合规的消息跳过检查（如果跳过，规则是什么，和 04 里「每条都检查」是否冲突）？
- 日志与观测：拦截要不要打一条日志、记录被拦截的原因或次数？日志里能不能含用户消息原文（隐私）？
- `interrupt` 打断进行中的检查时的状态（和 03 的位置选择相关）。

## Resolution

1. **出错范围**：模型调用失败（超时、HTTP 错误、连接失败）、输出无法解析成 `{allowed, reason}`、读不了 `topics.md`、给不支持图片的 `LG_GUARD_MODEL` 发了图片（表现为 API 错误），都算「检查出错」：不放行，Run 以错误结束，用户可重发。超时沿用 `LG_MODEL_TIMEOUT`，重试沿用 OpenAI 客户端的 `max_retries=2`，不新增配置项，也不另加重试层。已知限制：最坏情况下用户约等 3 分钟才收到错误；需要时再加 `LG_GUARD_TIMEOUT`。
2. **`run.error`**：统一抛自定义异常 `TopicCheckFailed`，原异常作为 `__cause__`；`run.error {error: "TopicCheckFailed"}`，客户端据此提示「检查失败，请重发」。它不放进 `_CALLER_ERRORS`，所以照常 `logger.error` 并带原因栈。
3. **延迟**：接受，每条消息都检查，不跳过，与 04 一致，也不让 Agent 与检查并行。需要优化时先换更小的 `LG_GUARD_MODEL`，不改机制。
4. **日志**：
   - 拦截打一条 `logger.info`：`session`、`user`、`reason`；不含用户消息原文。放行不打日志。
   - 检查出错走上面的 `logger.error`。
   - `refusal.md` 读不了：`logger.warning`，带文件名，不含内容。
   - 不做指标，次数靠数日志行。误判排查靠 `reason` 加 Session 里保存的原消息。
5. **`interrupt` 与残留**：guard 与 Agent 同在 `_drive` 的任务里，`interrupt` 取消任务时检查随之取消，不另做处理。被打断后，用户消息已落盘但没标记、没回复，`interrupted()` 返回 False，`resume` 抛 `NothingToResume`；用户只能重发，下一次 `send` 按 03 删掉残留。旧消息的附件文件不清理，随 Session 删除时一起删，上限是每个 Session 一份 `max_attachments`。

留给 spec：「重发后旧附件残留」「最坏约 3 分钟才报错」两条已知限制，要写进 spec 的限制一节。
