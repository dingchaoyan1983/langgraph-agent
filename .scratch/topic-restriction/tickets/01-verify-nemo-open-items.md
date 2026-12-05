---
type: research
status: closed
assignee: research-subagent
blocked-by: []
---
# 核实 NeMo 调研里的未决事项

## Question

`docs/research/nemo-guardrails.md` 末尾列了「未核实事项」。判定机制要不要用 NeMo Guardrails，取决于其中几条。请只靠一手来源（`nemoguardrails` v0.25.0 的源码与官方文档，必要时在临时目录里实际安装并运行，不碰本仓库的 `.venv`）回答：

1. `self check input` 的输出怎么解析成放行/拦截？格式偏离时偏向放行还是拦截？
2. IORails 能不能自定义拒绝话术或拿到「被拦截」的结构化结果，从而由我们自己写中文拒绝语？`Guardrails.check_async` 的 `RailsResult` 够用吗？
3. IORails 是否使用 `instructions` 或 `prompts.yml` 里的自定义提示词作为话题规则？中文话题描述能否正常工作？
4. `Guardrails` 能否指向 OpenAI 兼容的第三方地址（本项目用 DMXAPI，`LG_BASE_URL`、`DMXAPI_API_KEY`）？需要的 config 长什么样？
5. 在 guard 节点内调用 `check_async` 时，NeMo 内部的模型调用会不会以 LangChain 回调形式进入 LangGraph 的 `messages` 流（会被 `Engine._drive` 的 `langgraph_node == "agent"` 过滤，但要确认不会泄漏）？

结论写进 `docs/research/` 下新文件，每条标明来源和「已核实 / 未核实」。不要给出采用与否的建议，那是下一个 ticket 的事。

## Resolution

结论文件：分支 `research/nemo-open-items`（提交 `fe55eb2`）上的 `docs/research/nemo-guardrails-open-items.md`；还没合进当前分支。用临时 venv 装了 `nemoguardrails` 0.25.0，用本地 mock 服务和真实 DMXAPI 验证。

1. **`self check input` 解析（已核实）**：只看回复的前两个词，匹配 `safe` / `unsafe` / `yes` / `no`，匹配不到就拦截，偏向拦截。中文「是/否」和空回复都会被拦。HTTP 401/429/500 让 `check_async` 抛异常，连接失败返回 BLOCKED。
2. **拒绝话术与 `RailsResult`（已核实）**：话术固定英文，自定义中文拒绝语被忽略并报警告。`status == BLOCKED` 够用，中文拒绝语由我们自己写；但「规则自己出错」也是 BLOCKED，只能靠文字区分，没有结构化字段。分类器只收到最后一条用户消息。
3. **`instructions` 与 `prompts.yml`（已核实）**：`prompts.yml` 的 `self_check_input` 提示词就是话题规则；`instructions` 不自动注入，提示词里写 `{{ general_instructions }}` 才进入。中文话题描述在 DMXAPI 上 7 个有明确预期的样例都符合预期（每条只跑一次，不能当准确率）；模糊追问「那它呢？」两次结果不同。
4. **指向 DMXAPI（已核实）**：`engine: openai` + `parameters.base_url` + `api_key_env_var: DMXAPI_API_KEY`，真实调用成功。环境变量必须在加载 `RailsConfig` 时已设置。
5. **是否泄漏进 `messages` 流（已核实，不泄漏）**：IORails 用 aiohttp 直连，guard 阶段没有 LLM 回调事件。但 guard 节点返回的 AIMessage 会以 `langgraph_node == "guard"` 出现在 `messages` 流里，被 `_drive` 的 `!= "agent"` 过滤丢掉，所以拒绝语要走 `updates`。

仍未核实：`Engine.interrupt` 取消 guard 检查的行为；被拦截消息在 checkpoint 里的清理；分类器的真实准确率；超时与重试的默认值。
