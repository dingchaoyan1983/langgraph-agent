---
type: grilling
status: closed
assignee: agent
blocked-by: [01]
---
# 判定机制：用什么来判断话题

## Question

用户消息是否在话题限制之内，由什么来判断？候选：

- NeMo Guardrails（`self check input`，或 NIM 上的 Topic Control），带来 43 个新依赖，拒绝话术在 IORails 下固定英文；
- 在 guard 节点里自己做一次 LLM 分类调用：提示词 + 本项目已有的模型（`LG_MODEL`），不加依赖，拒绝语和判定输出格式完全自己控制；
- 其他（关键词、向量相似度等），一般不够用。

要定：选哪个，分类用哪个模型（与主模型同一个还是另配、是否允许 `LG_GUARD_MODEL` 之类的覆盖），判定输出的形式（是/否，还是带理由），以及误判时的偏向（`CONTEXT.md` 只定了「检查出错不放行」，没定「分类器拿不准时放不放」）。

## Resolution

1. **机制**：自建 LLM 分类调用，不用 NeMo Guardrails。NeMo 只替我们做「调模型、解析 safe/unsafe」，提示词和中文拒绝语仍要自己写，却带来 43 个依赖，且「规则出错」与「拦截」只能靠文字区分。关键词、向量相似度排除（中文关键词误判多，向量要另配 embedding 模型）。
2. **模型**：默认复用 `make_model()` 的 `LG_MODEL`；允许 `LG_GUARD_MODEL` 单独覆盖，缺省回落到 `LG_MODEL`。`LG_BASE_URL`、key 共用，不加其他配置项。
3. **输出形式**：结构化输出 `{allowed: bool, reason: str}`。`reason` 只进日志和事件（具体字段由「拦截在事件与各端的表现」「检查失败、延迟与可观测性」定），不展示给用户。解析失败按「检查出错」处理：不放行，Run 以错误结束。
4. **拿不准的偏向**：偏向放行。只拦明确不在白名单内的；提示词里明确写「不确定时判为允许」。

留给后续 ticket：是否带上下文（04）、提示词与白名单怎么配置（05）、超时与重试（08）。
