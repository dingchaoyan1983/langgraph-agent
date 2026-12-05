# NeMo Guardrails 话题限制与 LangGraph 集成调研

- 调研日期：2026-12-04（下文所有来源均在该日访问）
- 版本：`nemoguardrails` 0.25.0，PyPI 最新版，2026-11-19 上传，`requires-python` 为 `>=3.11,<3.14`
- 项目约束：`requires-python = ">=3.12,<3.14"`；`uv.lock` 中 `langgraph` 1.2.25、`langchain-core` 1.9.0
- 源码引用以 GitHub tag `v0.25.0` 为准。docs.nvidia.com 的 “latest” 页面与该 tag 有差异，见「风险与限制」第 10 条。
- 凡是没有来源支撑的内容，都标注为「未核实」。

## 结论摘要

1. **能否限制话题？——是（部分）。**
   - 内置输入侧话题控制 `topic safety check input`，依赖单独部署的 NVIDIA Topic Control NIM 模型。
   - 也可以用 `self check input` 加自定义提示词，让主模型判断话题，不需要新部署。
   - 经典的 Colang 对话式话题规则（`define user` / `define flow`）仍能用，但它属于 0.25.0 已弃用的 `LLMRails` + Colang 1.0 路径，IORails 不执行它。
2. **输入话题不对能否直接拦截，在到达 agent / 主模型之前截住？——是。**
   - input rails 在生成回复之前执行。`check_async` 只跑输入规则，不生成回复。
   - 判定本身要一次模型调用。被拦截时返回固定话术 `I'm sorry, I can't respond to that.`，IORails 下不能改。
3. **能否与当前 LangGraph agent 集成？——能，但要改图和事件映射，不是包一层就完事。**
   - 推荐：在 `graph.py` 里于 `START` 与 `agent` 之间加一个 guard 节点，调用 `Guardrails(...).check_async`（方案 A）。
   - 必须配套改 `wire.py` 与 `cli.py`。现在只有 `agent` 节点的 messages 会被渲染成文字，拒绝话术不加改动就显示不出来。
   - 不推荐用 `RunnableRails` 包住模型调用（方案 B）。它底层是已弃用的 `LLMRails`，节点内没有 token 级流式，并且会在每个 agent 步骤重复检查。
   - 依赖上，Python 3.12 与 3.13 都能解析，已有包的版本不会变化（只新增 43 个包）。

## 背景与版本

- **包与 Python 版本**
  - PyPI 元数据：`version` 0.25.0，`requires_python` `<3.14,>=3.11`，分类器列出 3.11–3.13。来源 S1。
  - GitHub README 写的是 “Requires Python 3.11–3.13”。来源 S2。
  - 与本项目 `>=3.12,<3.14` 取交集后为 3.12–3.13。
- **0.25.0 的弃用变化**
  - 弃用 `LLMRails`、Colang 1.0 运行时、Colang 2.x 运行时，移除时间不早于 0.27.0。来源 S5。
  - 推荐的替代是 `Guardrails` 门面。配置满足条件时它运行 IORails，否则回退到 `LLMRails` 并打一条日志。来源 S5、S7。
  - IORails 只运行 input / output / tool 规则，不执行 dialog flow，不支持 Colang 2.x，不接受注入的 LLM 对象。来源 S5、S7。
- **依赖结构**
  - 核心依赖里没有 langchain 相关包。来源 S3（`[project] dependencies`）。
  - langchain 只出现在 `test_integration` 测试组中。来源 S3。
  - `RunnableRails` 位于 `nemoguardrails.integrations.langchain`，需要 `langchain-core`，文档说它不会随 nemoguardrails 安装，由 `langchain-openai` 带入。来源 S14（Prerequisites）。
- **本仓库现状（只读，未修改）**
  - `src/lgagent/graph.py` 的 `build_graph`：`agent → route → tools / task / ask_form → agent`。`agent` 节点 `bind_tools` 后 `ainvoke`。
  - `src/lgagent/engine.py` 的 `_drive`：`stream_mode=["messages", "updates", "custom"]`。`messages` 只转发 `langgraph_node == "agent"` 的块，其余 `messages` 直接丢弃。
  - `src/lgagent/wire.py` 的 `_update`：对非 `agent`、非 `__interrupt__` 的节点，把 `update["messages"]` 逐条当作 ToolMessage 读取（访问 `m.tool_call_id`）。
  - `src/lgagent/cli.py` 的 `render`：`messages` 只打印 `agent` 节点的文字，`updates` 只打印 `agent` 节点的 tool_calls。
  - 文档语言：`README.md`、`CONTEXT.md`、`docs/adr/0001-*.md` 均为中文。
  - `docs/langgraph-engine` 目录在磁盘上不存在，`docs/` 下只有 `adr/`。

## 话题限制的机制

### 四种做法对比

| 做法 | 配置要点 | 每条消息额外调用 | 引擎支持 | 来源 |
|---|---|---|---|---|
| Topic Control（内置） | `models` 声明 `type: topic_control`、`engine: nim`；`rails.input.flows` 写 `topic safety check input $model=topic_control`；`prompts.yml` 写该任务的话题规则 | 1 次，调用 NIM 上的 topic control 模型 | LLMRails ✓，IORails ✓（仅输入侧） | S6、S7、S9 |
| self check input（自定义提示词） | `rails.input.flows: [self check input]`；提示词写 `self_check_input` 任务 | 1 次，调用配置中的主模型 | LLMRails ✓，IORails ✓ | S6、S11、S13 |
| 通用 instructions | 只靠主模型的对齐 | 0 | 未核实（IORails 是否使用 instructions 未核实） | S12 |
| Colang dialog rails | `define user` 举例 + `define flow` 指向 `bot refuse to respond` | 官方教程示例一条消息共 4 次：`self_check_input`、`generate_user_intent`、`generate_bot_message`、`self_check_output` | 仅 LLMRails；IORails 不运行 dialog flow；0.25.0 弃用 | S5、S7、S12 |

其中，官方教程原文说明：通用 instructions 可以被精心构造的消息绕过（教程中的 “kitchen / apple pie” 例子），所以不能只靠它。来源 S12。

### Colang 对话式话题规则示例（LLMRails 路径，已弃用）

来自官方 Topical Rails 教程，原文路径 `config/rails/disallowed_topics.co`：

```text
define user ask about cooking
  "How can I cook pasta?"
  "How much do I have to boil pasta?"

define flow
  user ask about cooking
  bot refuse to respond about cooking
```

教程也明确提示：dialog rails 的效果强烈依赖示例数量和质量。来源 S12。

### Topic Control 配置示例（IORails 与 LLMRails 都支持）

来源 S9、S10。以下为摘录，未在本仓库运行：

```yaml
models:
  - type: topic_control
    engine: nim
    parameters:
      base_url: "http://localhost:8123/v1"   # 文档另一示例写的是 8000，以实际部署为准
      model_name: "llama-3.1-nemoguard-8b-topic-control"

rails:
  input:
    flows:
      - topic safety check input $model=topic_control
```

`prompts.yml` 中的话题规则写在 `topic_safety_check_input $model=topic_control` 任务下，例如 “Do not answer questions related to personal opinions …”。系统会自动追加输出约束：只能回答 `on-topic` 或 `off-topic`。来源 S9、S10（`actions.py` 的 `TOPIC_SAFETY_OUTPUT_RESTRICTION`）。

## 输入拦截机制

### 规则如何拦截（源码）

`topic safety check input` 的 Colang 流程，来源 S10（`nemoguardrails/library/topic_safety/flows.co`）：

```colang
flow topic safety check input $model
  $response = await TopicSafetyCheckInputAction(model_name=$model)
  global $on_topic
  $on_topic = not $response.is_blocked
  if not $on_topic
    if $system.config.enable_rails_exceptions
      send TopicSafetyCheckInputException(message="...")
    else
      bot refuse to respond
    abort
```

`self check input` 的流程结构相同，只是动作换成 `SelfCheckInputAction`。来源 S11。

判定逻辑（来源 S10，`actions.py`）：

- 调用模型时温度固定为 0.01。
- 只有输出（去空白、小写后）**精确等于** `off-topic` 才判为拦截。其他任何输出都判为 `on-topic`，即放行。

### IORails 返回什么

- 调用方式：`Guardrails(config).check_async(messages, rail_types=[RailType.INPUT])`。返回 `RailsResult`，字段有 `status`（`PASSED` / `MODIFIED` / `BLOCKED`）、`content`、`rail`、`reason`。来源 S8。
- BLOCKED 时 `content` 是固定话术 `I'm sorry, I can't respond to that.`，配置中的自定义 `define bot refuse to respond` 会被忽略。来源 S5（What IORails Ignores）、S8（Blocked Content）。
- 文档要求以 `status` 为准，不要匹配 `content` 或 `reason` 的文字。来源 S8。
- 规则执行失败：返回 BLOCKED，`content` 为 `I'm sorry, an internal error has occurred.`，`reason` 指明失败的规则。来源 S8。
- 没有可检查的文本（例如只有附件）：该方向被跳过，返回 PASSED。来源 S8（Missing Content for a Requested Direction）。
- `check` 不生成回复、不调用主模型。但 `self check input` 这类规则会调用它配置的模型做判定。来源 S8（Engine Differences）。

### RunnableRails 的行为（对比）

- 被拦截时不抛异常，返回一条 AIMessage，内容为配置的拒绝话术。文档说明它不报告是哪条 rail 拦截的。来源 S14（Rejection Behavior）。
- 源码中 `RunnableRails.__init__` 的 `input_blocked_message` 默认值是 `"I cannot process this request."`，与文档中的拒绝话术不一致。在通读的 `runnable_rails.py` 里，这个参数只被保存，没有任何代码读取它。来源 S4。
- 内部创建的是 `LLMRails`（`self.rails = LLMRails(config=config, ...)`）。来源 S4。

## 与本项目 LangGraph agent 集成的方案

### 当前 Engine 的事件映射（决定了改动范围）

| stream mode | 谁产生 | Engine 的处理 | wire / CLI 的渲染 |
|---|---|---|---|
| `messages` | `agent` 节点的 LLM token | `_drive` 只转发 `agent` 节点的块 | `text.delta` / 打印文字 |
| `updates` | 各节点完成时的状态更新 | 原样转发 | `agent` 节点输出 `tool.call`；其他节点按 ToolMessage 读取 `tool.result` |
| `custom` | `get_stream_writer()` 写入的事件 | 原样转发 | `task.*`、`mcp.needs_auth` 等 |

来源：本仓库 `src/lgagent/engine.py`（`_drive`）、`src/lgagent/wire.py`（`to_events` / `_update`）、`src/lgagent/cli.py`（`render`）。

### 方案对比

| 方案 | 做法 | 优点 | 问题 | 结论 |
|---|---|---|---|---|
| **A. guard 节点（START → guard → agent）** | `guard` 节点在 agent 之前调用 `check_async`；被拦截则写入拒绝消息并直接 `END` | 每条用户消息只检查一次；不改模型调用；agent 的 token 流式不受影响；Form 恢复从 `ask_form` 继续，不经过 `START` | 需要改 `wire.py` 与 `cli.py` 才能显示拒绝话术；每条消息多一次模型调用的延迟 | **推荐** |
| B. 包住模型调用（`RunnableRails(...) \| model`，或 agent 节点内先 check 再 `ainvoke`） | 对每次模型调用加护栏 | 统一包裹模型 | 官方集成文档：护栏在每次经过 chatbot 节点时都运行，即每个 agent 步骤都重复检查；节点内 `invoke` 没有 token 级流式；`RunnableRails` 用的是 `LLMRails`；不报告拦截来源 | 不推荐 |
| C. 独立 Guardrails 服务（`/v1/checks`）或 hooks | 外部进程做检查 | 适合多个应用共享 | 多一跳网络；0.25.0 的服务端默认跑 `LLMRails`，IORails 服务路径标注为 early release | 本 PoC 暂不需要 |
| D. Colang 对话式话题规则（LLMRails） | 经典做法 | 可以定义对话流 | 弃用路径；一条消息约 4 次 LLM 调用；与 Engine 的事件模型不兼容 | 不推荐 |

方案 B 的来源：官方 LangGraph 集成页写明 “the configured rails run on every trip through the chatbot node”，并说明节点内 `invoke` 不产生 messages 流（S13）。

### 方案 A 的具体改动（示意，未运行）

1. **配置**：新增一个 guardrails 配置目录（路径与名称待定），内含 `models`、`rails.input.flows` 和 `prompts.yml`。
2. **`Engine.open`**：创建 `Guardrails(RailsConfig.from_path(...), require_iorails=True)`，用 `async with` 或 `startup()` / `shutdown()` 管理生命周期，并纳入现有的 `_shutdown`。`require_iorails=True` 让配置无法在 IORails 上运行时启动即失败，而不是悄悄回退到 `LLMRails`（来源 S5）。
3. **`graph.py`**：`build_graph` 增加 `rails` 参数，新增 `guard` 节点，`START` 先走 `guard`。

```python
from langchain_core.messages import AIMessage
from nemoguardrails.rails.llm.options import RailStatus, RailType

async def guard(state):
    result = await rails.check_async([{"role": "user", "content": state["messages"][-1].text}], rail_types=[RailType.INPUT])
    if result.status == RailStatus.BLOCKED:
        return {"messages": [AIMessage(result.content)], "blocked": True}
    return {"blocked": False}

graph.add_conditional_edges("guard", lambda s: END if s["blocked"] else "agent")
```

   `State` 需要增加 `blocked: bool` 字段。`RailStatus`、`RailType` 的导入路径来自 S8。

4. **`wire.py`**：`_update` 为 `guard` 节点增加分支，把 AIMessage 的文字输出为 `text.delta`。当前代码对非 agent 节点按 ToolMessage 读取，AIMessage 没有 `tool_call_id`。按代码阅读判断会抛 `AttributeError`，未运行验证。
5. **`cli.py`**：`render` 同样为 `guard` 节点打印拒绝话术。
6. **测试**：README 写明测试使用 FakeModel、不需要网络。guard 需要注入一个实现 `check_async` 的假对象，否则测试会依赖网络。

### 方案 A 需要你先决定的事

- **判定方式**：
  - `self check input` + 本项目已有的 DMXAPI 主模型，不需要新部署；可以用 `engine: openai`、`api_key_env_var` 和 `parameters.base_url` 指向 DMXAPI（来源 S5 的 “Models You Pass with llm” 示例）。示意配置：

    ```yaml
    models:
      - type: main
        engine: openai
        model: deepseek-v4.1-flash-1017
        api_key_env_var: DMXAPI_API_KEY
        parameters:
          base_url: https://www.dmxapi.cn/v1
    rails:
      input:
        flows:
          - self check input
    ```

    模型名与地址取自 `README.md` 的默认值（来源：本仓库 README）。该模型能否胜任话题分类，未核实。
  - `topic safety check input` + NIM Topic Control，需要单独部署模型，部署要求未核实。
- **护栏失败时的策略**：IORails 对规则执行失败返回 BLOCKED（见下文风险第 4 条）。选择 fail-closed 还是 fail-open，需要明确。
- **被拦截的消息是否保留在历史里**：方案 A 下，被拦截的用户消息会留在 checkpoint 中（由 `send` 写入 state 推断，未验证）。

## 风险与限制

1. **延迟与成本。** 每条用户消息多一次模型调用，并且发生在首个 token 之前。官方 README 的基准（mock 模型，Apple M4）显示，并发 1–128 时，IORails 额外延迟 p50 为 11–17 ms，LLMRails 为 39–430 ms；该数字不含模型时间。真实模型的延迟未测。来源 S2（Benchmarking 节）。
2. **拦截宽松（fail-open）。** 话题动作只把精确的 `off-topic` 当作拦截，其他输出一律放行。模型输出格式偏离时会漏放。来源 S10（`actions.py`）。`self check input` 的解析逻辑未核实。
3. **拒绝话术固定英文，且不可配置（IORails）。** 本项目的 agent 按用户语言回复（`AGENT_PROMPT`）。要中文拒绝语，只能用 `LLMRails`（已弃用），或在 guard 节点里自己生成话术，但那就绕过了 rail 的文本。来源 S5、S8。
4. **规则内部失败的表现。** IORails 对多数规则执行失败返回 BLOCKED，并带上内部错误话术；但上游返回 HTTP 状态码的错误会直接抛异常。两种都要在 Engine 中明确处理。抛异常时会进入 `_drive` 的 `except`，以 `run.error` 结束。来源 S6（Rail Behavior Differences）、S8。文档要求不要用文字区分这些情况，所以只能依赖 `reason` 的非契约信息，不可靠。
5. **仅附件的消息不会被检查。** 没有文本时 IORails 返回 PASSED。本项目允许仅附件的消息（`Engine.send`），因此需要自行决定如何处理。来源 S8。
6. **无状态检查。** IORails 只检查传入的消息，不保存会话状态（来源 S7）。像“那它呢？”这样依赖上文的追问，可能被误判。未测试。
7. **输出侧护栏与流式冲突。** 默认 `stream_first: true` 时，输出块先发出再检查，因此 output rails 无法拦截已经流出的 token。将来若加输出护栏，需要设置 `stream_first: false`，并接受 buffer 带来的延迟。来源 S2（Proxy Mode 节）、S7（Streaming）。
8. **依赖与版本解析。** 在临时目录用 `uv pip compile` 做了解析（只生成锁文件，未安装，未触碰 `.venv`）。
   - 加入 `nemoguardrails==0.25.0` 后，Python 3.12 与 3.13 均解析成功。
   - 与基线（不含 nemoguardrails，66 个固定版本）相比，新增 43 个包，包括 `aiohttp`、`dataclasses-json`、`fastembed` 0.9.1、`onnxruntime` 1.32.0、`numpy` 2.5.5、`protobuf` 7.36.2、`tokenizers`、`huggingface-hub` 等；已有包的版本没有变化，其中 `langchain-core` 1.9.0、`langgraph` 1.2.25、`pydantic` 2.14.4、`httpx` 0.29.0、`starlette` 1.10.0 与 `uv.lock` 一致。
   - 未核实：实际安装、导入、运行；各平台 wheel 的可用性（解析只能间接说明）；Python 3.13 的运行时表现。
   - 核心依赖不含 `langchain`（S3）。如果用 `RunnableRails`，需要由我们提供 `langchain-core`，项目已经有 1.9.0。方案 A 不需要 `RunnableRails`。
   - `onnxruntime` 与 `fastembed` 是核心硬依赖，安装体积较大。
9. **遥测。** 默认发送匿名使用统计，不含 prompt、completion、模型名、凭据和端点。需要设置 `NEMO_GUARDRAILS_NO_USAGE_STATS=1` 关闭。来源 S2（Telemetry and Privacy 节）。
10. **版本迭代快，文档不完全一致。**
    - 半年内 `LLMRails` 被弃用、`Guardrails` / IORails 成为推荐路径。
    - docs.nvidia.com “latest” 页面（websearch 摘要，未整页核实）显示 33 个内置规则、78 个 surface；v0.25.0 tag 的 `rail-engine-support.mdx` 显示 36 个规则、86 个 surface。本文以 tag 为准。
    - 话题教程页面标注为 “version Latest (default)”，未锁定版本，内容可能与 0.25.0 不一致。
11. **文档内部不一致与缺失。**
    - topic control 文档中 `base_url` 示例写的是 `localhost:8123`，另一示例写的是 `localhost:8000`。
    - NIM 部署文档在 v0.25.0 tag 下返回 404，因此 GPU 等资源需求未核实。
12. **拒绝话术不一致。** `RunnableRails` 文档说的拒绝话术与其源码默认值不同，且该参数未被使用（见上文）。
13. **被拦截消息的历史。** 方案 A 下被拦截的用户消息留在历史中，是否需要清理未核实。

## 来源列表

访问日期均为 2026-12-04。

- **S1 PyPI 元数据**：`https://pypi.org/pypi/nemoguardrails/json`。用于确认 `info.version` 0.25.0、`requires_python` `<3.14,>=3.11`、各版本上传时间（0.25.0 为 2026-11-19）、`requires_dist`（不含 langchain）。
- **S2 GitHub README**：`https://github.com/NVIDIA-NeMo/Guardrails`（develop 分支）。用于 “Requires Python 3.11–3.13”、Check Mode / Proxy Mode 说明、`stream_first` 行为、Benchmarking Guardrails Performance 表、Telemetry and Privacy 节。
- **S3 pyproject.toml（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/pyproject.toml`。用于 `requires-python`、`dependencies`、`dependency-groups`（langchain 只在 `test_integration`）。
- **S4 runnable_rails.py（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/nemoguardrails/integrations/langchain/runnable_rails.py`。用于 `self.rails = LLMRails(...)`、`input_blocked_message` 未被使用、`astream` 调用 `stream_async`。
- **S5 Migrating to 0.25（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/migration/0.25.mdx`。用于弃用范围（LLMRails、Colang 1.0 / 2.x）、移除时间（不早于 0.27.0）、`Guardrails` 与 `require_iorails`、IORails 忽略的部分（自定义 refuse 话术）、`api_key_env_var` 用法、回退到 LLMRails 的条件。
- **S6 Rail Engine Support（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/reference/rail-engine-support.mdx`。用于 `topic safety check input` 与 `self check input` 的 ✓/✓；“Rail Behavior Differences” 表（block 呈现、规则异常、HTTP 状态码错误的传播）。
- **S7 Engine Feature Support（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/reference/engine-feature-support.mdx`。用于 dialog rails 在 IORails 为 ✗、Topic control 仅输入侧、LangChain 集成仅 LLMRails、IORails 无状态、流式的 `stream_first` 行为。
- **S8 Checking Messages Against Rails（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/run-rails/using-python-apis/check-messages.mdx`。用于 `check_async` 签名、`RailsResult` 字段、`RailType` 导入路径、Engine Differences 表（不调用主模型、固定拒绝话术、内部失败话术）、Missing Content 行为（PASSED）、“不要匹配文字” 的要求。
- **S9 Topic Control（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/configure-rails/guardrail-catalog/topic-control.mdx`。用于 `type: topic_control` 配置、`topic safety check input $model=...`、prompts 示例、输出约束的自动追加。
- **S10 topic_safety 源码（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/nemoguardrails/library/topic_safety/flows.co`、`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/nemoguardrails/library/topic_safety/actions.py`、`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/examples/configs/topic_safety/config.yml`。用于拦截流程、`off-topic` 精确匹配、温度 0.01、示例配置（`localhost:8000`）。
- **S11 self check input 流程（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/nemoguardrails/library/self_check/input_check/flows.co`。用于拦截流程结构。
- **S12 Topical Rails 教程（Colang 1.0）**：`https://docs.nvidia.com/nemo/guardrails/configure-guardrails/colang/colang-1/tutorials/6-topical-rails`（页面标注为 “version Latest (default)”，未锁定版本）。用于四种话题机制、通用 instructions 可被绕过、`define user` / `define flow` 示例、一条消息 4 次 LLM 调用。
- **S13 LangGraph 集成（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/integration/langchain/langgraph-integration.mdx`。用于 “guardrails run on every trip through the chatbot node”、节点内 invoke 无 token 流式、增加延迟的说明、`prompts.yml` 示例。
- **S14 RunnableRails（v0.25.0）**：`https://raw.githubusercontent.com/NVIDIA-NeMo/Guardrails/v0.25.0/docs/integration/langchain/runnable-rails.mdx`。用于依赖 `langchain-core` 的说明、Rejection Behavior（不报告拦截来源、返回拒绝话术）、Latency（input rails 在首个 token 之前完成）。
- **S15 项目文件（只读）**：`pyproject.toml`、`uv.lock`（`langchain-core` 1.9.0、`langgraph` 1.2.25）、`README.md`（Python / DMXAPI / 测试无网络 / 事件约定）、`CONTEXT.md`、`docs/adr/0001-mcp-oauth-authorization-outside-the-run.md`、`src/lgagent/graph.py`、`src/lgagent/engine.py`（`_drive`）、`src/lgagent/wire.py`（`_update`）、`src/lgagent/cli.py`（`render`）。
- **S16 依赖解析（本地，未安装）**：临时目录 `C:\Users\daneding\AppData\Local\Temp\opencode\nemo-resolve\`，`uv 0.13.12`，`uv pip compile`，输入 `requirements.in`（含 `nemoguardrails==0.25.0`）与 `base.in`（不含），输出 `with-nemo-312.txt`、`with-nemo-313.txt`、`base-312.txt`。这是本机的一次性解析，不是外部来源，仅作证据使用。

## 未核实事项汇总

- 实际安装、导入与运行（未在本仓库或 `.venv` 中执行）。
- 各平台 wheel 可用性（解析结果只能间接说明）。
- `self check input` 的输出解析与误判率。
- NIM Topic Control 的硬件与部署要求（部署文档在 v0.25.0 tag 下 404）。
- IORails 是否使用 `instructions` 配置。
- DMXAPI 上 `deepseek-v4.1-flash-1017` 作为分类器的效果。
- guard 节点内部的 NeMo 模型调用是否会以 LangChain 回调形式进入 `messages` 流（若进入，会被 `_drive` 过滤）。
- `Engine.interrupt` 取消正在进行的 guard 检查的行为。
- 被拦截的消息在 checkpoint 中的清理方式。
