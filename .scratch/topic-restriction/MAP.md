---
label: wayfinder:map
---
# 话题限制（Topic Restriction）

## Destination

一份锁定所有设计决定的 spec：`docs/specs/topic-restriction.md`。读完它，就能直接交给 writing-plans 写出实现计划，不再有未决问题。
终点只管「不在话题限制之内的用户消息被拦截，Agent 回一句拒绝」这条链路，含 Engine 事件、HTTP/SSE、CLI、playground 的展示。

## Notes

- 领域术语沿用 `CONTEXT.md`，其中「话题限制」「拦截」已作数：管理员配置的全局白名单；每条用户消息交给 Agent 前先检查；对所有用户、所有 Session 一视同仁；未配置时不检查；被拦截的消息和拒绝回复照常留在 Session 里，Run 正常结束；检查本身出错时不放行，Run 以错误结束，用户可重发。
- 已有调研：`docs/research/nemo-guardrails.md`（NeMo Guardrails 能做什么、方案 A guard 节点、未核实事项）。它是素材，不是结论；是否采用 NeMo 由「判定机制」ticket 决定。
- 本 effort 是规划，不写实现。每个 ticket 产出的是决定，不是代码。
- 与用户沟通用简体中文；文档用中文，与仓库一致。
- 解决 grilling ticket 时调用 grilling 与 domain-modeling；新术语当场写进 `CONTEXT.md`。
- 地图已清空：spec 是 `docs/specs/topic-restriction.md`，实现计划是 `plans/01-topic-restriction.md`（等用户批准后再执行）。

### Tracker 约定（本地 markdown）

- map 是本文件；ticket 是 `tickets/NN-*.md`，都是本 map 的子项。
- ticket 的 front-matter：`type`（research / prototype / grilling / task）、`status`（open / closed）、`assignee`（空 = 未认领；认领即写名字，先于任何工作）、`blocked-by`（ticket 编号列表）。
- 解除阻塞：`blocked-by` 里的 ticket 全部 `status: closed`。frontier = open、未阻塞、未认领的 ticket。
- 解决 ticket：在 ticket 末尾加 `## Resolution` 写答案，`status: closed`，并在本文件「Decisions so far」追加一行。

## Decisions so far

<!-- 一个已关闭 ticket 一行：[标题](链接)：一句话结论 -->

- [核实 NeMo 调研里的未决事项](tickets/01-verify-nemo-open-items.md)：NeMo 能对接 DMXAPI 且不泄漏进 `messages` 流，但拒绝话术固定英文、「规则出错」与「拦截」靠文字区分、分类器只看最后一条消息；准确率与 interrupt 行为仍未核实。
- [判定机制：用什么来判断话题](tickets/02-classification-mechanism.md)：自建 LLM 分类调用（不用 NeMo），默认复用 `LG_MODEL`、可用 `LG_GUARD_MODEL` 覆盖，输出 `{allowed, reason}`，拿不准时放行，解析失败按检查出错处理。
- [检查放在哪里：guard 节点还是引擎层](tickets/03-where-the-check-lives.md)：主图 `START → guard → agent` 的 guard 节点，只检查 `send`（`reply`/`cancel`/`resume` 与 Subagent 不查）；放行时给消息打 `checked` 标记，`send` 重发时删掉末尾没标记也没回复的用户消息，避免重复。
- [检查什么：消息范围与上下文](tickets/04-what-gets-checked.md)：最新一条加最近 2 轮文字作上下文，每条独立判定；附件与 Agent 看到的一致（文本截断 4000 字符，图片给图），整条消息当一个请求来判；Form 回答不检查。
- [话题限制怎么配置与存放](tickets/05-topic-restriction-config.md)：自然语言 Markdown 文件 `agent-data/global/topics.md`，整段进提示词；每个 `send` 的 Run 开始时重读；不存在或空白 = 不检查，读不了 = 检查出错；2 轮与 4000 字符写成常量；`LG_GUARD_MODEL` 单独配置时须支持图片。
- [拒绝话术](tickets/06-refusal-wording.md)：固定文本，内置默认一句中文，不随用户语言变；管理员可用可选的 `agent-data/global/refusal.md` 覆盖（空白或读不了回落默认）；不自动写话题名；写进 Session 的是普通 `AIMessage`，无前缀，是否带标记归 07。
- [拦截在事件与各端的表现](tickets/07-block-events-and-display.md)：SSE 专门事件 `topic.blocked {text}` 后接 `run.done`；历史里拒绝回复带 `blocked: true`；`wire._update` 对 guard 返回空、CLI 打印 `text`、playground 加「已拦截」徽标；`reason` 只进服务端日志，不进事件（修订 02）。
- [检查失败、延迟与可观测性](tickets/08-failure-latency-observability.md)：模型失败、解析失败、`topics.md` 读不了都算检查出错，统一抛 `TopicCheckFailed`（`run.error` 带此名）；超时与重试沿用 `LG_MODEL_TIMEOUT` 与客户端 `max_retries=2`；不跳过检查；拦截打 `logger.info`（session、user、reason，不含原文）；被打断后重发，旧附件不清理。
- [测试与评测](tickets/09-testing-and-evaluation.md)：`Engine.open(guard_model=)`；guard 要 JSON 文本、自己解析（修订 02）；`tests/test_topic_guard.py` 全覆盖；真实模型评测样本集 `tests/eval/topic_cases.jsonl` 加 `tests/eval_topics.py`，不进 CI。
- [绕过与对抗输入](tickets/10-bypass-and-adversarial-input.md)：规则放 `SystemMessage`、用户内容放 `HumanMessage` 并用标签包起来；不另防附件、图片、历史；接受含糊放行与多轮累积；限制一节列出不防的。
- [白名单运维](tickets/11-topic-restriction-operations.md)：`Engine.check_topic(text)` 加 CLI `/topics <句子>` 验证；进行中的 Run 不受改动影响；README 写误判排查一节。

## Open tickets

<!-- 仅供人看的快照；权威状态以各 ticket 文件为准 -->

| 编号 | 名称 | 类型 | 被谁阻塞 |
|---|---|---|---|
| 01 | ~~核实 NeMo 调研里的未决事项~~ 已关闭 | research (AFK) | — |
| 02 | ~~判定机制：用什么来判断话题~~ 已关闭 | grilling | — |
| 03 | ~~检查放在哪里：guard 节点还是引擎层~~ 已关闭 | grilling | — |
| 04 | ~~检查什么：消息范围与上下文~~ 已关闭 | grilling | — |
| 05 | ~~话题限制怎么配置与存放~~ 已关闭 | grilling | — |
| 06 | ~~拒绝话术~~ 已关闭 | grilling | — |
| 07 | ~~拦截在事件与各端的表现~~ 已关闭 | grilling | — |
| 08 | ~~检查失败、延迟与可观测性~~ 已关闭 | grilling | — |
| 09 | ~~测试与评测~~ 已关闭 | grilling | — |
| 10 | ~~绕过与对抗输入~~ 已关闭 | grilling | — |
| 11 | ~~白名单运维~~ 已关闭 | grilling | — |

## Not yet specified

- **文档同步**：README、CONTEXT.md、playground 说明要更新哪些。并入 spec，不单开 ticket；各 ticket 的 Resolution 已列出需同步的点（README 事件约定、历史消息字段、环境变量说明、playground 徽标、`tests/playground_demo.py` 演示、`CONTEXT.md` 新增术语）。

## Out of scope

- 拒绝话术里的「联系人工」按钮与引导语、「为您推荐」问题列表、欢迎语：属于截图里的整体客服界面，不在「拦截」这条链路内。
- 输出侧护栏（检查 Agent 的回复）：终点只管输入。
- 按用户或按 Session 配置不同的话题限制：`CONTEXT.md` 已定为全局一份。

## Resolution

已实现并验证：spec 见 `docs/specs/topic-restriction.md`，计划见 `plans/01-topic-restriction.md`；全套测试通过，真实模型评测样本 20/20 全对（`tests/eval_topics.py`）。
