---
type: grilling
status: closed
assignee: agent
blocked-by: []
---
# 测试与评测

## Question

guard 怎么测，分类质量怎么评：

- 引擎怎么拿到 guard 用的模型：`Engine.open(..., guard_model=...)` 参数（缺省回落到主模型），还是别的方式？`cli.py`、`server.py` 怎么用 `LG_GUARD_MODEL` 构造它？
- 测试里 guard 的模型输出怎么假：`FakeModel` 的 `respond` 返回 JSON 文本（guard 自己解析成 `{allowed, reason}`），还是走 LangChain 的结构化输出（`FakeModel.bind_tools` 只记录、不会产出结构化结果）？
- 要覆盖哪些行为：放行、拦截、检查出错（超时、解析失败、`topics.md` 读不了）、未配置不检查、`reply`/`resume` 不检查、拦截后的消息与拒绝回复在 Session 里、被打断后重发不重复、事件与历史的 `blocked` 标记。
- 分类质量要不要一份评测样本集（样本放哪里、谁维护、怎么跑、跑不跑进 CI）？FakeModel 测不出分类器是否真的把离题消息判对。

## Resolution

1. **guard 的模型**：`Engine.open(..., guard_model: BaseChatModel | None = None)`，缺省用主模型。CLI 与 HTTP 服务里，设了 `LG_GUARD_MODEL` 就用 `make_model` 以该名字另建一个，没设就传 `None`。测试直接传 `FakeModel` 当 guard 模型。现有测试都没有 `topics.md`，按 05 不检查，不受影响。
2. **输出形式**：提示词要求只输出一个 JSON 对象 `{"allowed": bool, "reason": str}`；guard 取文本、去掉可能的代码围栏、用 pydantic 校验；失败抛 `TopicCheckFailed`。不用 `with_structured_output`。这条修订 02 里「结构化输出」的说法：形式仍是 `{allowed, reason}`，实现是「要 JSON 文本、自己解析」。测试里 `respond` 直接返回 `ai('{"allowed": false, "reason": "..."}')`。
3. **自动化测试**：新增 `tests/test_topic_guard.py`，用 `FakeModel`（guard）加临时目录里的 `topics.md`，覆盖：
   - 放行：Agent 正常回复，消息带 `checked` 标记。
   - 拦截：一条 `blocked` 的拒绝 `AIMessage`，Agent 不被调用，Run 正常结束，`topic.blocked` 事件，历史带 `blocked: true`。
   - 检查出错：模型抛错、输出不是 JSON、`topics.md` 不是 UTF-8，都得到 `TopicCheckFailed` 与 `run.error`。
   - 未配置：没有文件、空白文件，guard 模型没被调用。
   - `reply`、`cancel`、`resume` 不触发 guard。
   - 出错或被打断后重发，Session 里只有一份用户消息；Agent 失败后（已有 `checked`）重发不删旧消息。
   - 上下文：最近 2 轮文字、附件内联、文本附件截断 4000 字符、图片给图。
   - `refusal.md`：覆盖、空白、读不了回落默认。
   - 端：`wire` 对 guard 返回空、CLI 打印拒绝语（复用 `tests/http_helpers.py` 与现有 CLI 测试辅助）、playground 徽标（加到现有 vitest）。
4. **评测样本集**：`tests/eval/topic_cases.jsonl`（每行：消息、可选历史、期望 `allowed`）加 `tests/eval_topics.py`，用真实模型跑，打印准确率与误判清单。不进 CI（要 key、结果不确定），改提示词、`topics.md`、`LG_GUARD_MODEL` 时手动跑。初始约 20 条，覆盖：明确在话题内、明确离题、含糊（应放行）、追问（带历史）。样本针对仓库自带的默认示例话题，不绑管理员的真实配置，由改提示词或换模型的人维护。

留给 spec：仓库要自带一份示例 `topics.md`（评测样本集的话题基准）。
