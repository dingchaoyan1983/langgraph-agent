---
type: grilling
status: closed
assignee: agent
blocked-by: []
---
# 白名单运维

## Question

管理员怎么知道 `topics.md` 写得对不对、改了之后什么时候生效：

- 校验：写完怎么试？只能发真实消息看拦不拦，还是要一个命令（如 CLI 的 `/topics-check "某句话"`，或 `python -m lgagent.topics check`）直接对一句话跑一次分类并打印 `{allowed, reason}`？
- 生效：05 定了「每个 `send` 的 Run 开始时重读」。进行中的 Run 不受影响，要不要在 spec 里明说？同时有多个 Run 时各自按开始时读到的为准？
- 可见性：管理员能看到当前生效的是哪份（路径、修改时间）吗，还是不做？
- 误判反馈：用户被误拦，管理员有什么办法发现（日志里的 `reason`、Session 历史）？要不要列一条「如何排查误判」的运维说明？

## Resolution

1. **校验**：`Engine` 加一个无副作用的 `check_topic(text)`，调用 guard 的分类逻辑，返回 `{allowed, reason}`；不写 Session、不起 Run、不发事件。CLI 加 `/topics <句子>` 调它并打印结果。分类出错时也按 08 抛 `TopicCheckFailed`，CLI 打印出错提示。未配置时打印「未配置话题限制」。
2. **生效边界**：按 05，每个 `send` 的 Run 开始时读一次。进行中的 Run 不受影响，同时有多个 Run 各按自己开始时读到的为准。Form 暂停后继续的 Run，guard 早已跑过，不重新检查。写进 spec。
3. **可见性**：不做「当前生效的是哪份」的查询；配置只有 `agent-data/global/topics.md` 一份。
4. **误判排查**：README 里写一小节：
   - 被误拦：看服务端日志里的拦截记录（`reason`），再用 `GET /sessions/{id}/messages` 看原消息；
   - 改 `topics.md` 后下一条消息生效，用 `/topics` 验证；
   - 该拦没拦（放行的误判）：日志里没有（08 定了放行不打日志），只能靠 Session 历史找，这条也写明。

留给 spec：`check_topic` 是 Engine 的新公开方法，要在 spec 的接口一节列出，并与 `user_id` 规则对齐（其他方法都带 `user_id`）。
