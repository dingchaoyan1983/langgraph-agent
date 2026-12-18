# 模型调用接入 Amazon Bedrock（模型推理层）调研

- 调研日期：2026-12-18（下文所有来源均在该日访问）
- 范围：只看"把 `models.py` 的模型调用换成 / 并存 Bedrock 推理"。AgentCore Runtime、Gateway、Memory 等不在本文范围，见 `docs/research/agentcore-integration.md`（下称"AgentCore 调研"）。
- 项目约束：`requires-python = ">=3.12,<3.13"`；`uv.lock` 关键版本：`langchain-core` 1.9.0、`langchain-openai` 1.8.6、`langgraph` 1.2.25、`openai` 3.63.0、`pydantic` 2.14.4（S31）。模型工厂 `ReasoningChatOpenAI(ChatOpenAI)` 走 OpenAI 兼容端点，`streaming=True`、`timeout=LG_MODEL_TIMEOUT`、`max_retries=2`，并把流式 `delta.reasoning_content` 放进 `additional_kwargs["reasoning_content"]`（S31）。
- 本次读取的版本（PyPI，S1）：`langchain-aws` 1.10.4（2026-12-16；源码取自 tag `langchain-aws==1.10.4` = commit `d1b0e8f27916de42374fb45ce797600d8b08952c`，S2）、`boto3`/`botocore` 1.45.3、`aws-bedrock-token-generator` 1.1.0、`langchain-core` 最新 1.9.5、`langchain-openai` 最新 1.8.11、`litellm` 1.114.0、`langchain-litellm` 0.12.0。
- 标注约定同其他调研：没有一手来源的写「未核实」；只有二手来源的写「二手」；我自己的判断或估算写「推断」「估算」。凡是我在本机用假 boto3 客户端或 `uv pip install --dry-run` 做过的验证，标「已验证（本地）」，来源 S32/S33；它们没有调用任何 AWS 接口，也没有改动项目文件。需要真实 AWS 凭证的一律标「未验证」，最小验证步骤见第 7 节。
- 本文只做调研：没有改动项目代码，没有运行任何会产生费用或改动 AWS 资源的命令。第 6 节的代码是示意，**整体未运行**（其中个别片段的行为已用假客户端验证，会逐处注明）。

## 结论摘要

1. **推荐：主路径用 `langchain-aws` 的 `ChatBedrockConverse`（Converse / ConverseStream），按环境变量 `LG_PROVIDER=bedrock` 与现有 OpenAI 兼容路径并存。** 它是唯一同时覆盖 Claude、Nova、DeepSeek、Qwen、gpt-oss 的路径：Claude Sonnet 5.5 在 `bedrock-runtime` 上没有 Chat Completions，Nova 2 Lite 只有 Invoke/Converse（S15）。（见 1 节）
2. **依赖上有一处必须改：** `langchain-aws>=1.10.1` 要求 `langchain-core>=1.9.1`，锁里是 1.9.0。已验证（本地，S32）：钉住 1.9.0 时只能解出 `langchain-aws` 1.10.0；放开 `langchain-core` 后 1.10.4 能解出（core 升到 1.9.3），`langchain-openai`、`langgraph`、`openai`、`pydantic` 都不变；净增 `boto3`、`botocore`、`jmespath`、`s3transfer`、`python-dateutil`、`numpy`、`tzdata`、`langchain-aws`。
3. **代码上要改的只有三处：** `models.py` 加一个分支；`ui_stream.py` 的 reasoning 读取（Converse 把 reasoning 放在 `content` 里类型为 `reasoning_content` 的块，不在 `additional_kwargs`；`message.text` 不含它）；图片大小上限（Bedrock 单图 ≤3.75 MB，引擎默认 5 MiB）。工具调用（含并行）、附件的 `image_url` 数据 URL、`SystemMessage` 位置、摘要、子智能体、`_abandon` 补的 `ToolMessage`，用假客户端验证过都能被转成结构正确的 Converse 请求（S33；只验证了转换结果，没有经过 AWS 的服务端校验）。
4. **OpenAI 兼容端点路径（只改 `LG_BASE_URL` + Bedrock API key）可行但覆盖面窄：** AWS 现在推荐用 `bedrock-runtime` 的 `/openai/v1`，而 `bedrock-mantle` 是兼容保留（S9、S11）。它不支持 Claude Sonnet 5.5 与 Nova 2 Lite；认证只能用 Bedrock API key（短期 key ≤12 小时且只在生成它的区域有效，要自己续）；reasoning 在响应里是什么形态，AWS 文档没写，二手（LiteLLM 文档）说 gpt-oss 在原生路径上是内联 `<reasoning>` 前缀，**未核实**。适合当作 DeepSeek / gpt-oss / Qwen 的零代码试验，不适合当主路径。
5. **异步是 `ChatBedrockConverse` 的隐患：** 它没有 `_astream` / `_agenerate`，langchain-core 回退到 `run_in_executor`，每个活跃流占用默认线程池里的线程（`min(32, cpu+4)`），boto 连接池默认只有 10（S3、S28、S23、S30）。本项目的并行子智能体 + 多会话会碰到。已验证（本地）流确实在 `asyncio_*` 线程里跑；取消时底层流何时关闭**未验证**。
6. **无需改的地方：** 引擎里没有任何 token 计数，压缩是用户触发的一次性摘要（`compaction.py`），所以 `CountTokens` 不可用（DeepSeek V3.2、Nova 2 Lite、Qwen3 Next、Claude Sonnet 5.5 在 `bedrock-runtime` 上都标"不支持"，S15）对现状没有影响；引擎里也没有任何 OpenAI 专属的异常处理，Bedrock 的错误只会让界面显示"出错：ClientError / ValueError"（S31）。
7. **阶段与工作量（估算）：** 先用 0.5 人日做 AWS 前提与零代码试验，再用 1–1.5 人日实现 Converse 分支并补测试，再用 1–2 人日在真实 AWS 上验收并发、取消、reasoning、附件；合计 3–5 人日（见 6 节）。

## 背景：读代码得到的与模型相关的现状

来源：`models.py`、`graph.py`、`engine.py`、`subagent.py`、`compaction.py`、`ui_stream.py`、`attachments.py`、`tools.py`、`topics.py`、`tests/test_models.py`、`tests/fakes.py`、README、ADR 0003（S31）。

- **谁调用模型：** `agent` 节点 `model.bind_tools([AskForm, Task, *tools]).ainvoke([SystemMessage(AGENT_PROMPT[+摘要]), *history])`（`graph.py` L83–89）；子智能体同理（`subagent.py` L22–25）；`guard` 节点经 `topics.classify` 用 `guard_model.ainvoke([SystemMessage, HumanMessage(blocks)])` 并解析 JSON（`topics.py` L98–113）；压缩 `summarize` 用 `model.ainvoke([SystemMessage, HumanMessage(blocks)])`（`compaction.py` L56–66）。全部是 `BaseChatModel` 接口，没有 OpenAI 专属调用。
- **并行：** `route` 对一次回复里的多个工具调用用 `Send` 并行（`graph.py` L91–95）；`task` 节点里再起子智能体图，子智能体内部用 `asyncio.gather` 并行执行工具（`subagent.py` L27–30）；Engine 允许多会话同时有 Run。
- **流式：** 引擎用 `graph.astream(stream_mode=["messages","updates","custom"])`；`ui_stream.RunStream.feed` 只读 `message.text` 与 `message.additional_kwargs["reasoning_content"]`（L45–54）；`history()` 同样读 `additional_kwargs["reasoning_content"]`（L215–216）。除这两处，没有任何地方假定 `AIMessage.content` 是字符串（我 grep 了 `src/lgagent/*.py` 的 `.content` 用法：只有 `HumanMessage`、`ToolMessage` 的内容）。
- **消息历史：** `RemoveMessage` 只用于删掉最后一条未通过话题检查的 `HumanMessage`（`engine.py` L465–470）；摘要是追加在 `messages` 末尾的 `SystemMessage`（ADR 0003），`window()` 取"最后一条摘要 + 它之后的消息"，摘要文字被拼进唯一的开头 `SystemMessage`，所以发给模型的历史里没有中途的 `SystemMessage`；被打断留下的无结果工具调用由 `_abandon` 补上错误 `ToolMessage`（`engine.py` L450–462），所以 `toolUse`/`toolResult` 总是成对。
- **超时/重试：** 模型层 `timeout` + `max_retries=2`；引擎层 `run_timeout=600`、`tool_timeout=120`、`subagent_timeout=120`；引擎没有 OpenAI 专属异常处理，`encode()` 把任何异常只作为 `type(err).__name__` 发出（`ui_stream.py` L166–169）。
- **token 计数：** 没有。`grep` 过 `usage_metadata`、`count_tokens`、`get_num_tokens`：无结果。`summarize` 里的注释写明"整段对话一次调用，超过模型窗口会失败"（`compaction.py` L62）。
- **附件：** 文本内联成 `text` 块；图片转成 `{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}`（`attachments.py` L150–154）；允许 png/jpg/jpeg/webp/gif，引擎默认单文件 5 MiB、每条消息 5 个（`engine.py` L190–191）。

## 1. 接入路径对比与推荐

| 路径 | 依赖与版本 | 认证 | 对本项目代码的改动量 | 已知限制 | 判断 |
|---|---|---|---|---|---|
| **a. `ChatBedrockConverse`**（Converse / ConverseStream，`bedrock-runtime`） | `langchain-aws` 1.10.4：`boto3>=1.44.4`、`langchain-core>=1.9.1`、`numpy`、`pydantic>=2.10.6`（S1）。需把 `langchain-core` 从 1.9.0 升到 ≥1.9.1（已验证，S32） | boto3 默认凭证链（环境变量、profile、IAM 角色/IMDS/IRSA 等），或 Bedrock API key（`AWS_BEARER_TOKEN_BEDROCK` / `api_key=`）；同时给出时 API key 优先（S3、S5） | `models.py` 加一个分支；`ui_stream.py` 改两处读 reasoning；README、测试；图片大小上限。约 40–60 行（估算） | 异步靠线程池（S3、S28）；Converse 没有并行工具调用开关（S16：`ToolConfiguration` 只有 `tools`、`toolChoice`）；reasoning 在内容块里；每个模型的参数各异（S3 的 `reasoning_effort` 转换表） | **推荐（主路径）** |
| **b. `ChatBedrock`**（InvokeModel） | 同属 `langchain-aws` | 同 a | 与 a 相当，但没有收益 | 按 provider 写死提示词转换，不认识的 provider 直接 `NotImplementedError("... Please try using ChatBedrockConverse instead.")`；`beta_use_converse_api` 只是转调 Converse（S6） | 不推荐 |
| **c. OpenAI 兼容端点**：`bedrock-runtime` 的 `https://bedrock-runtime.{region}.amazonaws.com/openai/v1`（AWS 推荐）或 `bedrock-mantle` 的 `https://bedrock-mantle.{region}.api.aws/v1`（兼容保留） | 不新增依赖（继续 `langchain-openai` + `openai`）；若要 langchain-aws 现成的 `ChatOpenAIMantle` 则需 `langchain-aws[openai]`（再加 `aws-bedrock-token-generator`，S1、S4） | **只能用 Bedrock API key**（"If you use the OpenAI SDK, you can only authenticate with an Amazon Bedrock API key"，S12）；`bedrock-runtime` 的 `/openai/v1` 另外支持 SigV4，但需要自己签名（S11） | 零代码：`LG_BASE_URL`、`DMXAPI_API_KEY`（装 key）、`LG_MODEL` 三个变量（**未验证**）。保留 `ReasoningChatOpenAI` | Claude Sonnet 5.5 在 `bedrock-runtime` 上没有 Chat Completions，在 `bedrock-mantle` 上只有 Messages；Nova 2 Lite 只有 Invoke/Converse（S15）。DeepSeek V3.2、gpt-oss、Qwen3 Next 有 Chat Completions（S15）。两个端点的模型 ID 不同（如 gpt-oss：runtime `openai.gpt-oss-120b-1:0`，mantle `openai.gpt-oss-120b`；Qwen3 Next：`qwen.qwen3-next-80b-a3b` / `…-instruct`，S15）。Guardrails 只在 `bedrock-runtime` 上有（S9）。reasoning 形态未核实（见 4.1）。短期 key ≤12 小时且只在生成它的区域有效（S13） | 试验用；不当主路径 |
| **d. LiteLLM**（网关或库） | 网关：独立部署 `litellm` 1.114.0，本项目继续用 `ChatOpenAI`；库：`langchain-litellm`。**已验证（本地，S32）：** `langchain-litellm` 0.12.0 在本项目锁下无解（它要 `litellm[mcp]`，而项目是 `mcp>=1.30,<2`），能装上的是 0.4.0；单独 `litellm==1.114.0` 可解 | LiteLLM 自带 AWS 凭证参数与 `AWS_BEARER_TOKEN_BEDROCK`（S27） | 网关形态零代码（改 `LG_BASE_URL`），但多一个要运维的服务 | LiteLLM 文档称对 Claude / DeepSeek R1 / GPT-OSS 会把推理放进 `delta.reasoning_content`（S27，**二手**：这是 LiteLLM 自己的行为说明，不是 AWS 的），正好是现有 `ReasoningChatOpenAI` 能读的字段；`litellm[proxy]` 钉死 `opentelemetry-api==1.45.2`（S1），与锁里 1.46.1（AgentCore 调研 S44）冲突，所以网关必须独立环境部署 | 仅在组织已有 LiteLLM 网关时考虑 |
| a′. `ChatAnthropicBedrock`（Claude 专用，补充） | `langchain-aws[anthropic]`（anthropic SDK + `langchain-anthropic`）；`AsyncAnthropicBedrock`，原生异步（S7） | 同 a | 与 a 类似，但 reasoning 走 `langchain-anthropic` 的内容块格式，`ui_stream` 适配另算（未核实） | 只服务 Claude，走 InvokeModel（Messages API），不是 Converse | 只有在"只用 Claude 且线程池成问题"时再评估 |

- **为什么 a 是主路径：** AWS 模型卡显示不同模型支持的 API 并不一致，Converse 是唯一对这批候选模型都可用的统一接口；AWS 自己的"选 API"表也说"Consistent interface across all models → Converse"（S10、S15）。
- **源码与文档的不一致（需要知道）：** AWS 文档推荐新应用用 `bedrock-runtime` 的 OpenAI 兼容路径并说它支持 Guardrails（S9、S11）；而 `langchain-aws` 的 `ChatOpenAIMantle` 只面向 `bedrock-mantle`，并在构造时拒绝 `guardrail_config` 和 `X-Amzn-Bedrock-Guardrail*` 头（源码注释"TODO: remove after Mantle adds guardrails support"，S4、S5）。它继承 `BaseChatOpenAI`，而 `langchain-openai` 自己声明"`reasoning_content` 等第三方字段不提取、不保留"（S29），所以 `ChatOpenAIMantle` 并不能替代本项目的 `ReasoningChatOpenAI`。

## 2. 认证与配置

### 2.1 认证方式

| 方式 | 说明 | 来源 |
|---|---|---|
| IAM 凭证链（推荐用于服务端） | `ChatBedrockConverse` 用 boto3 默认链：环境变量、`credentials_profile_name`、IAM 角色/IMDS 等；区域取 `region_name`，否则 `AWS_REGION` / `AWS_DEFAULT_REGION` / `~/.aws/config` | S3、S5 |
| 短期 Bedrock API key | 最长 12 小时（或会话剩余时间，取短者）；继承生成它的 IAM 主体的权限；只能在生成它的区域使用；AWS 称"推荐用于生产"；长期运行要用 `aws-bedrock-token-generator` 的 `provide_token()` 每次请求前取（带缓存/续期） | S13 |
| 长期 Bedrock API key | 创建一个 IAM 用户并绑策略，有到期日；AWS 称"仅用于探索" | S13 |
| 使用位置 | 环境变量 `AWS_BEARER_TOKEN_BEDROCK`，或请求头 `Authorization: Bearer …`，或 SDK 参数（OpenAI SDK 的 `api_key`）。API key 不能用于 `InvokeModelWithBidirectionalStream`、Agents、Data Automation | S13 |
| 权限控制 | `bedrock:CallWithBearerToken`（`bedrock-runtime`）、`bedrock-mantle:CallWithBearerToken`（mantle），条件键 `bedrock:bearerTokenType` = `SHORT_TERM`/`LONG_TERM` | S13 |
| 推理所需 IAM | `bedrock:InvokeModel`（含 Converse）、`bedrock:InvokeModelWithResponseStream`（含 ConverseStream）。mantle 是 `bedrock-mantle:CreateInference`。跨区域推理配置文件的资源 ARN 写法：文档示例用 `Resource: "*"`，细粒度写法**未核实** | S9、S24 |

- **文档与源码的不一致：** `ChatBedrockConverse.bedrock_api_key` 字段注释说"会设置进程级环境变量 `AWS_BEARER_TOKEN_BEDROCK`，不适合多租户"；但 1.10.4 的 `create_aws_client` 实际是往 botocore 会话的 token provider 链里插一个静态 provider，并设 `auth_scheme_preference="httpBearerAuth"`，没有写环境变量（S3 与 S5 不一致；代码为准，但它改了 botocore 的私有属性 `_providers`，botocore 内部结构变了会抛 `RuntimeError("Bearer token injection is no longer supported...")`）。
- 本项目是单租户服务端（所有用户共用一份模型凭据），所以两种说法都不构成障碍；部署在 AWS 上时直接用 IAM 角色，不需要 API key。

### 2.2 区域与跨区域推理

- 区域：必须能解析到一个区域。已验证（本地，S33）：清掉 `AWS_REGION` / `AWS_DEFAULT_REGION` 且没有 `~/.aws/config` 时，`ChatBedrockConverse(model=…, api_key=…)` 构造即抛 `ValidationError`（内含 "You must specify a region"，报错文字还写成"Could not load credentials"，容易误导）。所以 `LG_PROVIDER=bedrock` 时缺区域会在启动时就失败，不会拖到第一次调用。
- 模型 ID 分三类（S14、S15）：区内 ID（如 `deepseek.v3.2`）、地理推理配置文件（`us.`、`eu.`、`jp.`、`au.`、`ca.`、`in.` 等前缀）、全球推理配置文件（`global.`）。是否可用逐模型不同：
  - Claude Sonnet 5.5：区内裸 ID `anthropic.claude-sonnet-5-5` 只在 eu-west-2 可用，其他区域必须用 `us.` / `eu.` / `global.` 等配置文件 ID（S15）。
  - Nova 2 Lite：`us.` / `eu.` / `jp.` / `global.amazon.nova-2-lite-v1:0`（S15）。
  - DeepSeek V3.2：地理和全球配置文件都标"不支持"，只能区内（S15）。
  - gpt-oss-120b：只有 GovCloud 的 `us-gov.` 配置文件（S15）。
- 地理 vs 全球：地理保证数据留在该地理范围内；全球"约省 10%"，SCP 需要放行 `aws:RequestedRegion: "unspecified"`；跨区域推理不额外收路由费，按调用方所在区域计价（S14）。**是否有数据驻留要求要先问业务**。
- 查 model ID 的方法：每个模型卡的"Programmatic Access"表（S15）；`ListFoundationModels`、`ListInferenceProfiles`（S11，只读，但要凭证）。`bedrock-runtime` 不提供 OpenAI 的 `GET /models`（S11）。
- 应用推理配置文件（application inference profile）：`ChatBedrockConverse` 构造时若 `model_id` 含 `application-inference-profile` 会调用 `GetInferenceProfile` 来推出基础模型（S3），需要 `bedrock:GetInferenceProfile` 权限；用它做用量归属见 5 节。

### 2.3 模型访问是否需要开通

AWS 现在对大多数模型默认开启访问，首次调用第三方模型时自动在后台订阅（最长约 15 分钟，期间可能偶发 `AccessDeniedException`）；前提是 IAM 角色有 `aws-marketplace:Subscribe`、`Unsubscribe`、`ViewSubscriptions`，账号有有效付款方式；早于 Claude Opus 4.7 的 Anthropic 模型要先填 First Time Use 表单；个别模型需要额外的账号级访问（S24）。Claude Sonnet 5.5 具体是否要 FTU：文档只说"早于 Opus 4.7 的"，5.5 晚于它，**按文字推断不需要，未核实**。

### 2.4 本项目应新增的环境变量（对照现有 LG_*）

| 变量 | 默认 | 说明 |
|---|---|---|
| `LG_PROVIDER` | `openai` | **新增。** `openai`（现状，OpenAI 兼容端点）或 `bedrock`（`ChatBedrockConverse`）。主模型和 `LG_GUARD_MODEL` 同一个 provider |
| `LG_MODEL` | 现有默认值 | 复用。`bedrock` 时必填，值是 Bedrock 模型 ID 或推理配置文件 ID（如 `us.anthropic.claude-sonnet-5-5`，要以模型卡为准）。**不要给 Bedrock 设默认模型 ID**（避免臆造） |
| `LG_MODEL_TIMEOUT` | `60` | 复用。映射到 botocore 的 `connect_timeout` 与 `read_timeout`（S3；已验证本地，S33） |
| `LG_GUARD_MODEL` | 同 `LG_MODEL` | 复用。有图片附件时需要支持图片输入；DeepSeek V3.2 / gpt-oss / Qwen3 Next 不支持图片（S15） |
| `LG_REASONING_EFFORT` | 空 | **新增（可选）。** 传给 `ChatBedrockConverse(reasoning_effort=…)`，`none/low/medium/high/xhigh/max`；只对模型档案里声明了该档位的模型生效，不认识的模型只告警并忽略，非法值抛 `ValueError`（S3） |
| `AWS_REGION` / `AWS_DEFAULT_REGION` | 无 | 复用 AWS 标准变量，不另起 `LG_` 前缀 |
| `AWS_BEARER_TOKEN_BEDROCK` 或 AWS 标准凭证变量 | 无 | 复用 AWS 标准变量（S3、S13） |
| `DMXAPI_API_KEY` | 无 | `LG_PROVIDER=openai` 时仍必填；`bedrock` 时不需要（`make_model` 里的 `SystemExit` 检查要挪到 openai 分支） |
| `LG_BASE_URL` | dmxapi.cn | 仅 `openai` 分支；做路径 c 试验时设成 `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` |

## 3. 模型选择

### 3.1 候选与能力

"supported models and model features"那页（`conversation-inference-supported-models-features.html`）现在显示的是"Models at a glance"，逐模型的能力、API、模型 ID 在各自的模型卡里（S15）。下表全部来自模型卡（`bedrock-runtime` 端点；"工具"指 client-side tool calling）。

| 模型 | model ID（bedrock-runtime） | API（runtime） | 工具 | 流式 | reasoning | 图片输入 | 上下文 / 最大输出 | CountTokens |
|---|---|---|---|---|---|---|---|---|
| Claude Sonnet 5.5 | `anthropic.claude-sonnet-5-5`（仅 eu-west-2 区内）；`us.` `ca.` `eu.` `au.` `jp.` `global.anthropic.claude-sonnet-5-5` | Messages、Converse、Invoke（无 Chat Completions、无 Responses） | 是，`tool_choice` 只支持 auto / none | 是 | 默认开启的自适应思考；`thinking.type:"disabled"` 不支持；强度 low/medium/high/xhigh/max，默认 high | 是 | 1M / 128K | 否（runtime）；mantle 有 |
| Claude Haiku 5.5 | `anthropic.claude-haiku-5-5`；`us.` `ca.` `eu.` `au.` `jp.` `in.` `global.` 前缀（模型卡注明"limited model selection"配置文件） | 未逐项读 | 未逐项读 | — | 未逐项读 | — | 未逐项读 | 未核实 |
| Amazon Nova 2 Lite | `amazon.nova-2-lite-v1:0`；`us.` `eu.` `jp.` `global.amazon.nova-2-lite-v1:0` | Converse、Invoke（无 Chat Completions） | 是 | 是 | 支持，**默认关闭**，用 `reasoningConfig` 开，强度 low/medium/high | 是（含视频） | 1M / 64K | 否 |
| DeepSeek V3.2 | `deepseek.v3.2`（runtime 与 mantle 同名） | Chat Completions、Invoke、Converse（无 Responses） | 是 | 是 | 模型卡**没有 reasoning 条目**；langchain-aws 内部对 `deepseek.v3` 用 `additional_model_request_fields["reasoning_effort"]` 判断是否开启思考（S5），AWS 侧开关与返回格式**未核实** | 否 | 164K / 8K | 否 |
| Qwen3 Next 80B A3B | runtime：`qwen.qwen3-next-80b-a3b`；mantle：`qwen.qwen3-next-80b-a3b-instruct` | Chat Completions、Invoke、Converse | 是 | 是 | 支持 | 否 | 256K / 8K | 否 |
| gpt-oss-120b | runtime：`openai.gpt-oss-120b-1:0`；mantle：`openai.gpt-oss-120b` | runtime：Chat Completions、Converse、Invoke（无 Responses）；mantle：Responses、Chat Completions | 是 | 是 | 默认开启，强度 low/medium/high | 否（仅文本） | 128K / 16K | 否 |

- 模型卡里 DeepSeek V3.2、Qwen3 Next 的 `bedrock-runtime` 都标 Response streaming 支持；`langchain-aws` 对 `deepseek.v3`、`qwen3`、`kimi`、`grok`、`glm` 判为"可流式"，对 Llama、Mistral 等判为"带工具时不流式"（已验证本地：`disable_streaming` 对 Claude Sonnet 5.5、Nova 2 Lite、DeepSeek V3.2、Qwen3 Next、gpt-oss、GLM 5、Kimi K2.5 为 `False`；对 Llama 3.3 70B 为 `"tool_calling"`，S3、S33）。AWS 文档列出"只在非流式 Converse 里支持工具"的模型：Llama 3.1/3.3/4、Mistral Large 1/2、Pixtral Large、Writer Palmyra X4/X5（S17）。
- **与现在用的 DeepSeek 的对应关系：** 现用的是 `deepseek-v4.1-flash-1017`（经 dmxapi.cn）。Bedrock 的"Models at a glance"里 DeepSeek 只列了 V3.2、V3.1、R1（S15），没有 V4 系列；是否有别的入口**未核实**。最近的同厂商替代是 `deepseek.v3.2`：上下文 164K、最大输出 8K、不支持图片，**输出上限 8K 会影响长回复和 `summarize` 的摘要长度**（推断）。需要看图或长输出时选 Claude Sonnet 5.5 / Nova 2 Lite。
- guard 模型的选择（推断）：话题检查只需要一次小的 JSON 分类，且可能带图片。Claude Sonnet 5.5 默认开启自适应思考（S15），拿来做 guard 会多出延迟与输出 token；Nova 2 Lite 默认关闭 reasoning 且支持图片，更合适。具体效果**未验证**。

## 4. 行为兼容性（对照项目代码）

### 4.1 流式与 reasoning

- **形态（已验证本地，S33；事件按 S16 的 `ConverseStreamOutput` 字段构造，不是真实 AWS 响应）：** `ChatBedrockConverse` 把 `contentBlockDelta` 里的 `reasoningContent` 转成 `AIMessageChunk.content` 里的块 `{"type":"reasoning_content","reasoning_content":{"text":"…"},"index":0}`；签名是另一块 `{"reasoning_content":{"signature":"…"}}`；`index` 相同的块合并后得到 `{"type":"reasoning_content","reasoning_content":{"text":"Let me think.","signature":"SIG"}}`。文本块是 `{"type":"text","text":…,"index":1}`。`message.text` 只拼 `type == "text"` 的块（`langchain-core` 源码，S28），所以 **reasoning 不会混进回复，但也不会出现在 `additional_kwargs`**。`additional_kwargs` 恒为空。
- **`ui_stream` 要怎么适配：** 现状只读 `additional_kwargs["reasoning_content"]`（`feed` L49、`history` L215）。加一个读取函数，两处都用（已验证本地：对 Converse 块、DeepSeek 风格的 `additional_kwargs`、签名块、文本块、合并后的最终消息输出分别为 `'Let me '`、`'deepseek style'`、`''`、`''`、`'Let me think.'`）：

  ```python
  def reasoning_of(message: BaseMessage) -> str:
      if text := message.additional_kwargs.get("reasoning_content"):
          return text
      if isinstance(message.content, list):
          return "".join(b["reasoning_content"].get("text", "") for b in message.content if isinstance(b, dict) and b.get("type") == "reasoning_content")
      return ""
  ```

  `redacted_content` 块没有 `text`，返回空串，界面上看不到被加密的推理（S16 `ReasoningContentBlockDelta`）。
- **存下来的消息要保留这些块：** 签名要原样送回（Converse 文档："You must include the signature and all previous messages in subsequent Converse requests. If any of the messages are changed, the response will throw an error"，S16），所以不要为了"统一"把 reasoning 挪进 `additional_kwargs` 再丢掉内容块。已验证本地（S33）：Claude 写出的带签名块在发回 Claude 时原样转成 `reasoningContent.reasoningText{text,signature}`；换成别的 provider（如中途从 Claude 换 DeepSeek）时会被丢弃（`_drop_foreign_reasoning`，S3）；DeepSeek 路径存下的消息（推理只在 `additional_kwargs`、内容是字符串）发给 Bedrock 时被当成普通文本，没有副作用。
- **Claude 的思考参数与约束：**
  - Claude 5.x（Sonnet 5.5 等）：自适应思考默认开启，`thinking.type:"disabled"` 不支持，强度用 `output_config.effort`；`langchain-aws` 对任意 `claude` 模型把 `reasoning_effort` 翻译成 `{"thinking":{"type":"adaptive"},"output_config":{"effort":…}}`（S5、S15）。
  - 旧版 extended thinking（3.7、4.x）：`budget_tokens` 必须小于 `max_tokens`；思考与 `temperature`/`top_p`/`top_k` 不兼容，也不兼容强制工具选择（`tool_choice` 只能 auto/none）；工具循环里最后一条助手消息必须原样带回思考块；之前轮次的思考块会被忽略、不计入上下文（S18）。本项目不设 `temperature`、不强制 `tool_choice`，所以这几条约束都碰不到；Sonnet 5.5 的 `tool_choice` 也是只支持 auto/none（S15）。
  - Sonnet 5.5 的"保留思考"：思考块绑定到生成它们的模型、对话前缀，并且在 5.5 上还绑定到 AWS 账号；改动更早的轮次可能返回 400（S15）。本项目的 `window()` 只送"摘要之后的消息"，摘要之后产生的思考块是在同样的前缀上生成的，所以压缩本身不改前缀；`_drop_unchecked` 只删最后一条用户消息。我没发现冲突，但真实行为**未验证**。
- **`reasoning_effort` 的现实：** 本项目当前没有任何 reasoning 参数。直接上 Claude Sonnet 5.5 等于默认开启思考（慢、输出 token 多、界面会出现 reasoning 段）。是否要降档，由 `LG_REASONING_EFFORT` 控制（2.4 节）。
- **路径 c（OpenAI 兼容）的 reasoning：** AWS 的 Chat Completions 页与模型卡没有写响应里推理的字段名（S11、S15）。AWS 的 OpenAI 模型页只写了"InvokeModel 时推理用 `<reasoning>` 标签放在文本前"（S12）。LiteLLM 文档（二手）说在原生 Chat Completions 路径上 gpt-oss 的推理"内联在 AWS 返回的 `<reasoning>` 前缀里，LiteLLM 把它拆成 `reasoning_content`"（S27）。如果这属实，`ReasoningChatOpenAI` 直连 Bedrock 时，推理会混在回复文本里，而不是进入 `reasoning_content`。**未核实，需用真实调用验证。**

### 4.2 工具调用

- **schema 转换：** `bind_tools` 先用 `convert_to_openai_tool`，再转成 `toolConfig.tools[].toolSpec{name,description,inputSchema.json}`（S3）。已验证本地：`AskForm`、`Task`（来自项目的 `lgagent.tools`）绑定成功；`AskForm` 的 JSON schema 顶层只有 `properties`/`required`/`type`。Bedrock 对 JSON schema 子集的限制没有文档页可对照，嵌套复杂 schema（如 MCP 工具）是否被某些模型拒绝：**未核实**。
- **名称与 ID 的字符集：** 工具名 `[a-zA-Z0-9_-]+`、1–64 字符；`toolUseId` `[a-zA-Z0-9_.:-]+`、1–64 字符（S16）。项目的 `TOOL_NAME = [A-Za-z0-9_-]{1,64}`（`mcp_pool.py` L36）完全一致；`langchain-aws` 还会把历史里不合法的工具名替换成 `_` 并截到 64 字符（S3 `_make_tool_use_names_valid`）。`toolUseId`：自己定义的工具由 Bedrock 生成 `tooluse_` + 22 字符；个别模型会原样透传提供方的 ID，格式不同（S17）。项目拿 `call["id"]` 拼子智能体线程 ID `{session}:{id}`、也放进界面的 `toolCallId`；ID 里可能出现 `:` 和 `.`（S16 的 pattern 允许），而引擎只禁止 **Session id** 含 `:`（AgentCore 调研 S44 提到 `engine._ID`）。是否有代码会按 `:` 拆线程 ID：我没读到这样的代码，**未核实**。
- **并行工具调用：** Converse 的 `ToolConfiguration` 只有 `tools` 与 `toolChoice`，没有 OpenAI 的 `parallel_tool_calls` 开关（S16）；一次回复里的多个 `toolUse` 取决于模型。已验证本地（S33）：两个 `toolUse` 块的流被合并成 `tool_calls` 里的两条，顺序与 `index` 一致。
- **`toolUse` / `toolResult` 必须成对、消息交替：** AWS 文档页没有逐字写"user/assistant 必须交替"这条规则（我 grep 了 Converse 文档与 API 参考，**未核实**文字依据），但 `langchain-aws` 在发送前会 `merge_message_runs`，把同角色连续消息合并，把连续的 `ToolMessage` 并进同一条 user 消息（S3）。已验证本地（S33），对照项目里真实会出现的形状：
  - 一次回复两个并行工具调用 + 两条 `ToolMessage`（一条 `status="error"`）+ 随后一条新的 `HumanMessage`（如 `_abandon` 之后的新问题）→ 合并成一条 assistant（两个 `toolUse`）加一条 user（两个 `toolResult` + 文本），`status` 保留。
  - 文本 + 文本附件 + 图片的 `HumanMessage` → 一条 user，内容块顺序保持。
  - 开头的 `SystemMessage`（含摘要文字）→ 进入顶层 `system`；中途的 `SystemMessage` 默认被提升进 `system`，不会作为 user/assistant 之间的消息发出（只有模型档案声明了 `mid_conversation_system_messages` 且是 Claude 时才会原位发送，S3）。本项目发给模型的历史里本来没有中途系统消息（见"背景"）。
  - 历史以 `AIMessage` 开头会原样发出 assistant 在前的请求（已验证本地：不会被修）。本项目里历史总以 `HumanMessage` 开头（首条是用户消息；压缩后摘要在末尾、`window()` 只取其后），所以碰不到。
- **`tool_choice`：** 本项目从不传。`ChatBedrockConverse` 对 Claude（开思考时）只允许 auto/none，其余会抛 `ValueError`（S3、S18），与现状无关。
- **与 LangGraph 状态的冲突：** 没有发现。`RemoveMessage`、`_abandon`、摘要都在发给 `ChatBedrockConverse` 之前已被消化成合法的消息序列。

### 4.3 附件（对照 `attachments.py`）

| 项 | 本项目 | Converse | 结论 |
|---|---|---|---|
| 图片格式 | png / jpg / jpeg / webp / gif，按文件头识别（`sniff_image`） | `png | jpeg | gif | webp`（S16 `ImageBlock`） | 一致 |
| 内容块格式 | `{"type":"image_url","image_url":{"url":"data:image/…;base64,…"}}` | `{"image":{"format":"png","source":{"bytes":…}}}` | `langchain-aws` 对 `image_url` 的 data URL 自动转换（S3 `_format_openai_image_url`）；已验证本地：`data:image/png;base64,…` → `format:"png"`，数据为 `bytes`（S33）。**无需改 `attachments.py`** |
| 单图大小 | 引擎默认 `max_attachment_bytes = 5 MiB`（`engine.py` L191） | 单图 ≤3.75 MB，≤8000×8000 像素（S16 `Message`） | **冲突：** 3.75–5 MB 的图通过项目检查但会被 Bedrock 拒绝（请求会以错误结束，错误类型按 S16 推断为 `ValidationException`，未验证）。AWS 没写 3.75 是 MB 还是 MiB（未核实），建议 Bedrock 下把上限取 3,750,000 字节 |
| 数量 | 每条消息 ≤5（默认） | 图片 ≤20，文档 ≤5（S16） | 不冲突 |
| 角色 | 只有 `HumanMessage` 带附件 | 图片/文档只能在 user 消息里（S16） | 不冲突 |
| 文本附件 | 内联为 `text` 块（含 `<attachment name=…>` 包裹） | 普通文本块 | 不冲突；不受文档限制 |
| 文档 | 项目不发文档 | 格式 `pdf csv doc docx xls xlsx html txt md`，≤5 个、每个 ≤4.5 MB、必须同时有文本块、名称只允许字母数字/空格/连字符/括号/方括号（S16 `DocumentBlock`、`Message`） | 若以后要支持 PDF 才相关 |
| 模型是否支持图片 | — | 取决于模型：Claude Sonnet 5.5、Nova 2 Lite 支持；DeepSeek V3.2、gpt-oss、Qwen3 Next 不支持（S15） | 选 guard 与主模型时要考虑（2.4、3.1 节） |

另：Bedrock 的 invocation logging 打开后，Converse 里传的图片和文档会被写进 S3（S25）；本项目的附件含用户文件，开日志前要评估。

### 4.4 token 用量与计数、对压缩的影响

- **用量：** `ChatBedrockConverse` 把 Converse 的 `usage` 转成 `usage_metadata`：`input_tokens = inputTokens + cacheReadInputTokens + cacheWriteInputTokens`，`output_tokens`、`total_tokens`，`input_token_details.cache_read/cache_creation`；若请求了 `additionalModelResponseFields["/usage"]` 还会带 `output_token_details.reasoning`（S3；`TokenUsage` 字段见 S16）。已验证本地：输入 10 + 缓存读 4 → `input_tokens: 14`（S33）。
- **`CountTokens` API：** 存在，不收费，但逐模型支持，且 Claude 部分模型在 `bedrock-runtime` 上不支持、要改走 `bedrock-mantle` 的 Anthropic `count_tokens`（S20）。上表候选模型的卡片：DeepSeek V3.2、Nova 2 Lite、Qwen3 Next、gpt-oss、Claude Sonnet 5.5（runtime）都标"不支持"，Sonnet 5.5 在 mantle 上"支持"（S15）。
- **对压缩的影响：** 现状没有任何 token 计数或自动压缩触发（见"背景"），所以 **今天没有影响**。要做"按窗口自动压缩"时，可用的信号是每次回复的 `usage_metadata`（含缓存拆分）以及超长输入时 `langchain-aws` 抛出的 `BedrockContextOverflowError`（同时继承 boto 的 `ClientError` 子类与 `langchain_core.exceptions.ContextOverflowError`，S3）。`summarize` 里已有的"一次调用超窗口会失败"的 `shortcut` 在 Bedrock 下依然成立，且 DeepSeek V3.2 的 164K 窗口、8K 最大输出比 Claude Sonnet 5.5 的 1M/128K 小得多。

### 4.5 超时、重试、错误

| 项 | 现状（OpenAI 路径） | Bedrock（`ChatBedrockConverse`） |
|---|---|---|
| 超时 | `timeout=LG_MODEL_TIMEOUT`（默认 60 秒） | `timeout`（**类型是 `Optional[int]`**）同时设 botocore 的 `connect_timeout` 与 `read_timeout`（S3）。已验证本地：60 → 两者都是 60（S33）。botocore 默认两者各 60 秒（S23）。流式时 `read_timeout` 是两次读之间的间隔，不是总时长（推断）；长时间思考期间没有任何输出事件是否会触发，**未验证**（AWS 容量文档建议"按模型和操作的最长推理时间单独配置超时"，S22） |
| 重试 | `max_retries=2` | `max_retries=2` → `retries={"max_attempts": 2}`。botocore 的 `Config` 里 `max_attempts` 不含首次请求；已验证本地：得到 `{'total_max_attempts': 3, 'mode': 'standard'}`，与 `max_retries=2`（首次 + 2 次重试）语义一致（S23、S33）。标准模式会重试 `ThrottlingException`（429）、超时/连接错误和 500/502/503/504，指数退避最长 20 秒，并尊重 `x-amz-retry-after`（S23）。**这些重试只作用于请求建立阶段；流已经打开之后出错是否重试，文档没写，推断为否，未核实** |
| 流中错误 | OpenAI SDK 抛 `APIError` 类 | `ConverseStream` 的事件流里可以出现 `internalServerException`(500)、`modelStreamErrorException`(424)、`serviceUnavailableException`(503)、`throttlingException`(429)、`validationException`(400)（S16）。`langchain-aws` 对形如 `…Exception` 的事件抛 `ValueError("Received AWS exception …")`，对流中 `ClientError` 只特别处理上下文溢出，其余原样抛出；流结束没收到 `messageStop` 抛 `ConnectionError("Incomplete Bedrock response stream…")`（S3）。实际是走 `ValueError` 还是 `ClientError` 取决于 botocore 的事件流行为，**未验证** |
| 引擎处理 | 没有 OpenAI 专属处理 | 不用改也能跑；`encode()` 只发 `type(err).__name__`（`ClientError`、`ValueError`、`ReadTimeoutError`…），界面显示"出错：<类型名>"（`transcript.ts` 只特判 `TopicCheckFailed`、`GraphRecursionError`）。想要友好提示，可在 `encode()` 里把 `ClientError` 的 `response["Error"]["Code"]`（如 `ThrottlingException`）作为名称发出——这个字段是错误码，不会回显 URL 或令牌（推断，需要符合"错误只记类型名"的项目约定，见 `ui_stream.py` L151 的 docstring） |
| 其他错误码 | — | `ServiceUnavailable` 503、`overloaded_error` 529、`ThrottlingException` 429、`ModelTimeoutException` 408、`ModelNotReadyException` 429 等；503/529 "重试会放大负载"，AWS 建议限并发、退避、必要时换配置文件或备用模型（S16、S22） |
| 空闲连接 | — | 经 NAT 网关、接口 VPC 端点、NLB 的连接空闲 350 秒会被静默断开（S22）。长时间无输出的思考流在 VPC 里可能中招；botocore `tcp_keepalive` 默认关（S23）。**未验证** |

- **并发与线程（最需要实测的一点）：** `ChatBedrockConverse` 没有实现 `_astream` / `_agenerate`（我在 S3 的 `grep` 中没有找到；源码注释还写着"TODO: Add async support once there are async bedrock.converse methods"），`langchain-core` 1.9.0 的默认实现是 `run_in_executor(None, …)`：`_agenerate` 在线程里跑整个同步调用；`_astream` 每取下一个事件就提交一次 `next(iterator)`（S28）。已验证本地：事件处理发生在 `asyncio_0` 线程而不是主线程（S33）。后果：
  - 每个正在等待下一个事件的流占一个默认线程池线程；Python 3.12 的默认池大小是 `min(32, os.cpu_count() + 4)`（S30）。
  - boto 连接池默认 10（`max_pool_connections`，S23）；`ChatBedrockConverse` 接受 `config=Config(...)`，会与 `timeout`/`max_retries` 合并（S3）。
  - 本项目会同时有：多个会话各一个 Run、每个 Run 里 `Send` 并行的多个 `task`、每个 `task` 里一个子智能体流（见"背景"），再加 guard 的一次调用。并发流数超过 10 时会排队，**未验证表现**。
  - 取消：引擎取消 Run 时，`await run_in_executor(next, …)` 被取消，但线程里的 `next` 还会跑完这一次；`_stream` 的 `finally` 才会 `stream.close()`，它在生成器被关闭/回收时才执行（推断）。取消后底层 HTTP 流何时关闭、是否继续计费 token，**未验证**。
- 对应处置（6 节写入示意代码）：`config=Config(max_pool_connections=50)`；在服务启动时把事件循环的默认执行器调大（如 `ThreadPoolExecutor(max_workers=64)`）；真实 AWS 上做并发与取消验收。

### 4.6 Prompt caching（cachePoint）

- 支持范围：逐模型。Claude Sonnet 5.5 的模型卡：显式缓存，每个检查点最少 512 token，每请求最多 4 个检查点，TTL 5 分钟或 1 小时，可放在 `system`、`messages`、`tools`（S15、S19）。Nova：缓存最大 20K token（Nova 2 Lite 模型卡）。DeepSeek V3.2 的卡片没有列提示缓存（S15）。`bedrock-mantle` 上是否支持取决于模型（S9）。
- 机制：Converse 里用 `cachePoint` 块；`ChatBedrockConverse` 支持 `bind_tools(..., cache_control={"ttl":"5m"})` 这类调用参数，自动把缓存点加在 `system` 末尾、最后一条 user 消息末尾、`tools` 末尾（Claude 还会在倒数第二条消息后加一个）（S3）。已验证本地：`model.bind_tools([AskForm, Task], cache_control={"ttl":"5m"})` 发出的请求里，`system` 末尾、最后一条 user 消息、`toolConfig.tools` 末尾各有一个 `cachePoint`（S33）。
- 收益（推断）：本项目每次工具循环迭代都会重发整段历史 + 全部工具定义（MCP 工具可能很多）；缓存命中后输入 token 的计费与延迟都下降。具体折扣与命中率取决于模型与 TTL，价格我没有核实，**不引用数字**。注意：开了思考后，改变思考预算会使含消息的缓存前缀失效，系统提示和工具定义的缓存不受影响（S18）。
- 建议：作为第二阶段的可选项，先做对比实验再决定，不作为首版必做。

### 4.7 guard 模型

话题检查对模型的要求：能返回一个 JSON 文本（`Verdict.model_validate_json(reply.text)`，`reply.text` 不含推理块，已验证本地的 `.text` 行为，S33）；有图片附件时需要图片输入。`make_guard_model()` 在 `LG_PROVIDER=bedrock` 时走同一个工厂，只换 `LG_GUARD_MODEL` 的模型名。一个 provider 对主模型与 guard 模型是同一个；要"主模型 Bedrock、guard 走 DMXAPI"这种混用，需要再加变量，**YAGNI，首版不做**。

## 5. 配额、计费与运维

- **计费形态：** 按调用的随用随付（on-demand）；服务层级 Standard / Priority / Flex / Reserved，用 `service_tier` 请求参数选（Reserved 在账号级、联系 AWS 客户团队开通），逐模型支持不同：DeepSeek V3.2 支持 Standard、Priority、Flex，不支持 Reserved（S15）。`ChatBedrockConverse` 有 `service_tier` 参数（S3）。Provisioned Throughput：购买模型单元的保留容量；"推理配置文件目前不支持 Provisioned Throughput"（S14）。价格我没有核实，不引用数字。
- **默认配额（`bedrock-runtime`，同一模型的配额在 InvokeModel / Converse / Responses / Chat Completions 间共享；mantle 另算）：** 以 AWS General Reference 的默认值为准，账号实际值可能更低，要在 Service Quotas 控制台看（S21）。
  - DeepSeek V3.2：on-demand 每分钟请求 10,000，每分钟 token 100,000,000（均标"不可调"）。
  - Claude Sonnet 5.5：跨区域每分钟 token 6,000,000（可调）；全球跨区域每分钟 token 6,000,000（可调）；每分钟请求数文档只说"部分模型强制 RPM、部分不强制"，Sonnet 5.5 是否有 RPM：**未核实**。
  - Nova 2 Lite：跨区域每分钟 token 8,000,000（可调）、每分钟请求 2,000（不可调）。
  - 账号级"跨模型每日最大 token"：700,000,000，不可调。
  - TPM 把输入与输出合并计；输出 token 按模型相关的"消耗率"折算，并受请求的 `max_tokens` 影响（S21 `quotas-runtime`）。具体折算规则页我没读，**未核实**。
  - 我没有逐个核对 gpt-oss-120b、Qwen3 Next 在 `bedrock-runtime` 上的 RPM/TPM（Qwen3 Next 的 on-demand TPM 页面显示 100,000,000、不可调，gpt-oss 我没找到条目），**未核实**。
- **容量与限流：** AWS 建议有界重试 + 抖动、限并发、逐步爬坡（每 15 分钟不超过约 50% 增量），503/529 持续时不要靠重试硬顶，可用地理/全球配置文件或备用模型（S22）。本项目的并发形状见 4.5。
- **Guardrails 能否替代/补充话题限制（一句判断）：** 只能补充，不能替代——Guardrails 的 denied topics 是"禁止清单"（每个话题定义 ≤200 字符），检查提示词与回复（S26）；而 `docs/specs/topic-restriction.md` 是"允许清单"的自然语言 Markdown，要结合最近两轮历史与附件摘录做一次分类并写出 `topic.blocked` 事件和拒绝语，语义与行为都不同；另外它只在 `bedrock-runtime` 有（Converse 的 `guardrailConfig`、Chat Completions 的 `X-Amzn-Bedrock-Guardrail*` 头），`bedrock-mantle` 没有（S9、S11）。可作为输出侧或内容过滤的补充（本项目 spec 把输出侧护栏明确排除在范围外）。
- **CloudWatch：** `bedrock-runtime` 发布到 `AWS/Bedrock` 命名空间：`Invocations`（含 Converse/ConverseStream/OpenAI 兼容 API，不含被限流和输入校验失败的请求）、`InvocationLatency`、`InvocationClientErrors`、`InvocationServerErrors` 等；mantle 的指标另外一套（S25）。**模型调用日志默认关闭**，可写到 CloudWatch Logs 或 S3，Converse 里传入的图片和文档会写入 S3（S25）。
- **按用户归属用量：** `bedrock-runtime` 上可用 IAM 主体、每请求的 `requestMetadata`（`ChatBedrockConverse(request_metadata=…)`，S3）、应用推理配置文件；mantle 上用 Projects/Workspaces（S9）。本项目所有用户共用一个服务端凭证，若要按 `user_id` 归属，只能靠 `request_metadata`（需要按 Run 传入，当前 `make_model()` 是进程级单例，要改成在 `bind` 上传；首版不做）。
- **PrivateLink：** `bedrock-runtime` 与 `bedrock-mantle` 都有接口端点（`com.amazonaws.<region>.bedrock-runtime`、`…bedrock-mantle`）以及 FIPS 端点（部分区域）；可启用私有 DNS；用 VPC 端点访问时不再有 NAT 出口流量费（S25、S9）。注意空闲 350 秒断连（4.5 节）。

## 6. 落地方案

### 6.1 最小改动：`models.py`（示意，未运行；其中的构造参数已用假客户端验证过映射，见 7 节）

```python
import os

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI


class ReasoningChatOpenAI(ChatOpenAI):
    ...  # unchanged


def make_model(name: str | None = None) -> BaseChatModel:
    if os.environ.get("LG_PROVIDER", "openai") == "bedrock":
        return _make_bedrock(name or os.environ.get("LG_MODEL"))
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ReasoningChatOpenAI(...)  # unchanged


def _make_bedrock(name: str | None) -> BaseChatModel:
    from botocore.config import Config  # imported here so the OpenAI path does not need boto3 at import time
    from langchain_aws import ChatBedrockConverse

    if not name:
        raise SystemExit("LG_MODEL must name a Bedrock model or inference profile when LG_PROVIDER=bedrock")
    return ChatBedrockConverse(
        model=name,  # region and credentials come from the standard AWS environment variables / credential chain
        streaming=True,
        timeout=int(float(os.environ.get("LG_MODEL_TIMEOUT", "60"))),  # the field is Optional[int]
        max_retries=2,
        reasoning_effort=os.environ.get("LG_REASONING_EFFORT") or None,
        # shortcut: 50 connections for concurrent streams (botocore's default is 10); size it from real traffic.
        config=Config(max_pool_connections=50),
    )


def make_guard_model() -> BaseChatModel | None:
    ...  # unchanged body
```

- 返回类型从 `ReasoningChatOpenAI` 放宽到 `BaseChatModel`：`Engine.open`、`build_graph` 本来就按 `BaseChatModel` 声明参数（`engine.py`、`graph.py`），不需要改。
- 事件循环默认执行器：在 `server.py` 的 lifespan（或 `cli.py` 的入口）里 `asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=64))`，仅 `LG_PROVIDER=bedrock` 时需要；数值是我的估算，要按 7 节第 5 项实测。
- 图片上限：`Engine.open(..., max_attachment_bytes=…)` 在 `LG_PROVIDER=bedrock` 时取 3,750,000（`server.py` L468、`cli.py` L149 两处调用点）。

### 6.2 `ui_stream.py`（示意，未运行整体；`reasoning_of` 已验证）

新增 4.1 节的 `reasoning_of`，把 `feed` 里的 `message.additional_kwargs.get("reasoning_content")`（L49）和 `history` 里的同一写法（L215）换成它。现有的 `tests/test_ui_stream.py` 不会因为这个改动失败（读取顺序是"先 `additional_kwargs`，再内容块"）。

### 6.3 `pyproject.toml` 与锁

```toml
dependencies = [
    ...
    "langchain-aws>=1.10.4",
]
```

- 运行 `uv lock`/`uv sync` 时 `langchain-core` 会从 1.9.0 升到 ≥1.9.1（本地 dry-run 解出 1.9.3，S32）。**升级 core 后要跑一遍全量 `pytest`**（本次没有升级，所以没有跑）。
- 净增包：`langchain-aws`、`boto3`、`botocore`、`jmespath`、`s3transfer`、`python-dateutil`、`numpy`、`tzdata`（S32）。`numpy` 仅因 `langchain-aws` 的依赖而来。
- 备选：放进可选依赖 `[project.optional-dependencies] bedrock = [...]`，代码里本来就是延迟导入；代价是 `uv sync` 默认不装、测试要 `--extra bedrock`。本项目现在没有任何 extras，所以首版建议直接放主依赖。
- 不装 `langchain-aws[openai]`：首版不需要 `aws-bedrock-token-generator`。

### 6.4 README 环境变量表新增项

在 `README.md` L21–25 的表里补充：

| `LG_PROVIDER` | `openai` | 模型服务类型：`openai`（OpenAI 兼容端点）或 `bedrock`（Amazon Bedrock Converse）。 |
| `LG_REASONING_EFFORT` | 空 | 仅 `bedrock`：推理强度（`none/low/medium/high/xhigh/max`），只对支持的模型生效。 |

并改三处文字：`DMXAPI_API_KEY` 的说明加"仅 `LG_PROVIDER=openai` 时必填"；`LG_MODEL` 说明加"`bedrock` 时必填，为 Bedrock 模型或推理配置文件 ID"；`LG_BASE_URL` 说明加"仅 `openai`"；另加一行说明 `bedrock` 用 AWS 标准变量（`AWS_REGION`、`AWS_BEARER_TOKEN_BEDROCK` 或凭证链）。README L7、L208 提到"需要 DMXAPI_API_KEY"的启动说明也要同步。

### 6.5 测试（参考 `tests/test_models.py`、`tests/fakes.py` 的现有风格）

1. `test_models.py`：`LG_PROVIDER=bedrock` 时 `make_model()` 返回 `ChatBedrockConverse`，`model.client.meta.config.read_timeout == 60`、`retries["total_max_attempts"] == 3`（已验证本地可取到，S33）；不设 `LG_MODEL` 时 `SystemExit`；默认仍是 `ReasoningChatOpenAI`；`make_guard_model()` 在 bedrock 下同 provider。构造需要传假的区域与 `api_key`（或设 `AWS_DEFAULT_REGION`、`AWS_BEARER_TOKEN_BEDROCK`），不会发起网络请求（本地验证用了 `api_key="k"` 构造）。
2. `test_ui_stream.py`：喂 Converse 形态的 `AIMessageChunk`（`reasoning_content` 块、签名块、文本块）给 `RunStream.feed`，断言产出 reasoning 帧与文本帧；`history()` 对带 `reasoning_content` 块的 `AIMessage` 产出 `reasoning` 部分。
3. 一个假 `converse_stream` 客户端的端到端用例（参照 7 节脚本）：并行两个 `toolUse` + reasoning + 文本；用 `ChatBedrockConverse(client=MagicMock(), bedrock_client=MagicMock(), …)` 构造，不需要凭证。
4. `test_attachments.py` / `test_engine.py`：`LG_PROVIDER=bedrock` 时 `max_attachment_bytes` 取 3,750,000 的用例（如果实现了 6.1 的最后一项）。
5. 不需要新增 Bedrock 的 `FakeModel`：`tests/fakes.py` 的 `FakeModel` 继承 `BaseChatModel`，引擎测试不受 provider 影响。

### 6.6 与现有路径并存方式

按 `LG_PROVIDER` 切换（2.4 节）；默认 `openai`，不设任何新变量时行为与现在完全一致。主模型与 guard 模型同 provider。想先零代码试 DeepSeek / gpt-oss / Qwen（路径 c）：不改代码，把 `LG_BASE_URL` 设成 `https://bedrock-runtime.<region>.amazonaws.com/openai/v1`，`DMXAPI_API_KEY` 里放 Bedrock API key，`LG_MODEL` 设成该模型在 `bedrock-runtime` 上的 ID（如 `deepseek.v3.2`）。**未验证**；要看的是：能否流式、工具调用是否正常、reasoning 在 `delta` 里叫什么（4.1 节）。

### 6.7 阶段划分（工作量均为估算）

| 阶段 | 内容 | 退出标准 | 估算 |
|---|---|---|---|
| P0 前提 | 选区域、确认数据驻留（地理/全球配置文件）、开通模型访问、建 IAM 角色或 Bedrock API key；跑第 7 节的最小验证脚本；（可选）做路径 c 的零代码试验 | 脚本能流式返回并带工具调用；知道 DeepSeek 路径 c 的 reasoning 形态 | 0.5 人日 |
| P1 实现 | `models.py` 分支、`ui_stream.reasoning_of`、`pyproject`/锁、README、6.5 的测试；升级 core 后跑全量 `pytest` | 全量测试通过；假客户端用例覆盖并行工具 + reasoning | 1–1.5 人日 |
| P2 真实验收 | 在真实 AWS 上：带 `AskForm`、`Task` 并行子智能体、MCP 工具的一轮；图片附件与 3.75 MB 边界；reasoning 展示与"继续"；取消与 `resume`；并发（超过 10 个流）；限流（人为触发 `ThrottlingException`）；压缩；guard | 4.5 节列出的"未验证"项逐条有结论 | 1–2 人日 |
| P3 可选 | prompt caching 对比、`request_metadata` 按用户归属、`encode()` 友好错误名、CloudWatch 告警与调用日志策略、PrivateLink、Guardrails 补充 | 按需 | 1–2 人日 |

合计 P0–P2：3–5 人日（估算）。

### 6.8 风险清单

1. **线程池与连接池（高）：** 并发流会受默认执行器与 botocore 连接池限制，取消后底层流何时关闭未验证（4.5）。
2. **reasoning 默认行为变化（中）：** Claude Sonnet 5.5 默认开启自适应思考（S15）：延迟、输出 token 与界面上出现的 reasoning 段都会变；guard 若用同样的模型也会带思考。
3. **依赖升级（中）：** `langchain-core` 1.9.0 → ≥1.9.1；`langchain-aws` 改了 botocore 私有属性来注入 API key（S5），botocore 内部变化时会失效，凭证链方式不受影响。
4. **图片限制（中）：** 3.75 MB / 8000 px（4.3）。
5. **模型能力差异（中）：** DeepSeek V3.2 不支持图片，最大输出 8K，没有 V4；工具 schema 的兼容性按模型各异（4.2、3.1）。
6. **长思考与网络空闲断连（中，未验证）：** `read_timeout` 默认 60 秒、350 秒空闲断连（4.5）。
7. **错误可读性（低）：** 界面显示"出错：ClientError"等；可在 P3 补（4.5）。
8. **AWS 文档变化快（低）：** 本次读到的模型卡与"Models at a glance"都是 2026-12-18 的状态；Claude 5.x、GPT-6.x 等模型的 API 与特性在持续变化，落地前重读相关模型卡。
9. **Sonnet 5.5 的"保留思考绑定账号/前缀"（低，未验证）：** 若以后允许删除或改写历史消息（现在只有 `_drop_unchecked`），要再评估（4.1）。

## 7. 无副作用验证的结果与需要凭证的验证步骤

### 7.1 已验证（本地，没有调用任何 AWS 接口，没有改动项目文件）

环境：临时目录里的独立虚拟环境（`C:\Users\daneding\AppData\Local\Temp\opencode\bedrock\scratch`，Python 3.12），依赖约束取自 `uv export --frozen --no-hashes --no-emit-project` 导出的 `uv.lock`（S32）。`uv add --dry-run` 在本机 uv 0.13.12 上不存在（`error: unexpected argument '--dry-run'`），所以用 `uv pip install --dry-run -c <锁导出>` 代替。

| # | 问题 | 结果 |
|---|---|---|
| 1 | 钉住锁里的 `langchain-core==1.9.0` 时装 `langchain-aws` | 解出 `langchain-aws==1.10.0`（它要求 `langchain-core>=1.8.0`）；要求 `==1.10.4` 则无解："langchain-aws>=1.10.4 depends on langchain-core>=1.9.1 and langchain-core==1.9.0"。PyPI 元数据：1.10.0 要 `>=1.8.0`，1.10.1–1.10.4 要 `>=1.9.1`（S1） |
| 2 | 放开 `langchain-core` 后装 `langchain-aws[openai]==1.10.4` | 解出，`langchain-core==1.9.3`；`langchain-openai==1.8.6`、`langgraph`、`openai==3.63.0`、`pydantic` 保持锁里版本；与锁相比新增 `aws-bedrock-token-generator 1.1.0`（仅 `[openai]`）、`boto3 1.45.3`、`botocore 1.45.3`、`jmespath`、`s3transfer`、`python-dateutil`、`numpy 2.0.2`、`tzdata`、`langchain-aws 1.10.4` |
| 3 | `langchain-litellm` | 0.12.0 在锁下无解（`langchain-litellm>=0.12.0 depends on litellm[mcp]>=1.106.2`，而 `litellm[mcp]` 与锁里的 `mcp` 冲突）；不指定版本时解出旧的 0.4.0；`litellm==1.114.0` 单独可解 |
| 4 | `ChatBedrockConverse(timeout=60, max_retries=2, api_key="k", region_name="us-east-1")` 的 boto 配置 | `read_timeout=60`、`connect_timeout=60`、`retries={'total_max_attempts': 3, 'mode': 'standard'}`、`max_pool_connections=10`（客户端构造不发起请求） |
| 5 | `disable_streaming` 的自动判定 | Claude Sonnet 5.5、Nova 2 Lite、DeepSeek V3.2、Qwen3 Next、gpt-oss-120b、GLM 5、Kimi K2.5：`False`；Llama 3.3 70B：`"tool_calling"` |
| 6 | 假 `converse_stream`（按 S16 的事件字段构造）经 `model.astream` | 17 个 chunk；reasoning/文本/两个 `toolUse` 块的形状见 4.1；合并后 `tool_calls` 两条；`usage_metadata.input_tokens = 10 + 4 = 14`；`message.text` 只含文本块；`additional_kwargs == {}`；事件在 `asyncio_0` 线程处理 |
| 7 | `_messages_to_bedrock` 对项目真实的消息形状 | 见 4.2、4.3：并行工具调用 + 错误 `ToolMessage` + 新 `HumanMessage` 合并正确；`image_url` 数据 URL → `image{format:"png",bytes}`；Claude 的 reasoning 块回放给 Claude 保留签名、给 DeepSeek 时被丢弃；DeepSeek 路径的历史发给 Bedrock 无副作用；中途 `SystemMessage` 被提升到 `system` |
| 8 | `bind_tools([AskForm, Task], cache_control={"ttl":"5m"})` | 请求里 `system`、最后一条 user、`toolConfig.tools` 末尾都有 `cachePoint`；`inferenceConfig` 为空（不发 `maxTokens` / `temperature`） |
| 9 | `reasoning_of` 的行为 | 见 4.1 |
| 10 | 没有区域时构造 `ChatBedrockConverse` | 构造即抛 `ValidationError`（"You must specify a region"） |

这些都是**用 mock 的 boto 客户端和我按 API 参考写的事件**得到的，证明的是 `langchain-aws` 的转换逻辑和本项目消息形状的兼容，**不证明 AWS 真实响应、真实限流、真实延迟**。

### 7.2 未验证（需要真实 AWS 凭证），建议的最小验证脚本

先做不花钱的前置检查（只读 / 无推理）：

```bash
aws sts get-caller-identity                         # 凭证有效
aws bedrock list-inference-profiles --region <r>    # 看到 us./eu./global. 配置文件
aws bedrock list-foundation-models --region <r>     # 看到目标模型在该区域可用
```

再用最小的真实调用（会产生很少量的 token 费用，**请你确认后再跑**；下面是示意，未运行）：

```python
# AWS_REGION and credentials (or AWS_BEARER_TOKEN_BEDROCK) in the environment
import asyncio
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_aws import ChatBedrockConverse
from lgagent.tools import AskForm, Task

MODEL = "<model id from the model card>"
m = ChatBedrockConverse(model=MODEL, streaming=True, timeout=60, max_retries=2)

async def main():
    bound = m.bind_tools([AskForm, Task])
    prompt = [SystemMessage("Call Task twice in one step, with prompts 'a' and 'b'."), HumanMessage("go")]
    total = None
    async for chunk in bound.astream(prompt):
        total = chunk if total is None else total + chunk
        print(type(chunk.content).__name__, repr(chunk.content)[:100])
    print("tool_calls:", total.tool_calls)       # 是否并行返回两个
    print("usage:", total.usage_metadata)
    print("blocks:", [b.get("type") for b in total.content if isinstance(b, dict)])  # 有没有 reasoning_content

asyncio.run(main())
```

验证清单（每项通过再进入下一项）：

1. 流式文本 + 工具调用成功；`blocks` 里是否有 `reasoning_content`，以及 DeepSeek V3.2 / Qwen3 Next / gpt-oss 的 reasoning 开关与返回形态（3.1 节"未核实"）。
2. 把 `total` 与一条 `ToolMessage` 回放：两个并行 `toolUse` 的结果顺序打乱后是否被接受（`langgraph` 并行 `Send` 的完成顺序不保证与调用顺序一致；AWS 没写要求，**未核实**）。
3. 图片：3.7 MB、4.5 MB 的 PNG，观察错误类型与消息。
4. 并发：同时开 15–30 个流（模拟多会话 + 子智能体），观察排队、连接池告警与线程占用；调大 `max_pool_connections` 与默认执行器后复测。
5. 取消：流到一半取消 Run，观察是否继续产生输出 token（CloudWatch `InvocationLatency`、调用日志或 token 用量）。
6. 限流：用低配额模型或并发触发 `ThrottlingException`，确认重试行为与流中错误的具体异常类型（`ValueError` 还是 `ClientError`）。
7. reasoning 长静默：高强度思考 + `LG_MODEL_TIMEOUT=60` 是否触发 `ReadTimeoutError`。
8. 路径 c：`ChatOpenAI` 指向 `bedrock-runtime` 的 `/openai/v1`，看 `delta` 里推理的字段名、`stream_options` 是否被接受（`langchain-openai` 对自定义 `base_url` 默认不发 `stream_options`，S29，所以现状不受影响）。
9. 全链路：`lgagent serve` 下带 `AskForm`、`Task`、MCP 工具、图片附件、压缩、话题限制的一轮。

## 来源列表

访问日期均为 2026-12-18。AWS 文档均在 `https://docs.aws.amazon.com/bedrock/latest/userguide/` 下（下面只写页面名），API 参考在 `https://docs.aws.amazon.com/bedrock/latest/APIReference/`。

- **S1 PyPI 元数据**：`https://pypi.org/pypi/<包名>/json`，包括 `langchain-aws`（及 1.10.0–1.10.4 各版本）、`boto3`、`botocore`、`langchain-core`、`langchain-openai`、`litellm`、`langchain-litellm`、`aws-bedrock-token-generator`。
- **S2 langchain-aws 发布与 commit**：`https://api.github.com/repos/langchain-ai/langchain-aws/releases?per_page=8`（`langchain-aws==1.10.4`，2026-12-16，commit `d1b0e8f27916de42374fb45ce797600d8b08952c`）；`.../git/trees/main?recursive=1`（确认 `chat_models/openai.py` 等存在）。
- **S3 `ChatBedrockConverse` 源码**：`https://raw.githubusercontent.com/langchain-ai/langchain-aws/d1b0e8f27916de42374fb45ce797600d8b08952c/libs/aws/langchain_aws/chat_models/bedrock_converse.py`（字段、`_stream`、`_messages_to_bedrock`、`_parse_stream_event`、`_bedrock_to_lc`、`_format_openai_image_url`、`_apply_cache_points`、`_extract_usage_metadata`、`_handle_bedrock_error`、`disable_streaming` 判定、`bind_tools`）。
- **S4 `ChatOpenAIMantle` 源码**：同 commit 的 `.../chat_models/openai.py`。
- **S5 `langchain_aws/utils.py`**（同 commit）：`create_aws_client`、`reasoning_effort_additional_fields`、`thinking_forced_tool_use_unsupported`、Mantle Guardrails 拒绝。
- **S6 `ChatBedrock` 源码**：同 commit 的 `.../chat_models/bedrock.py`。
- **S7 `ChatAnthropicBedrock` / `ChatAnthropicMantle` 源码**：同 commit 的 `.../chat_models/anthropic.py`。
- **S8 `chat_models/__init__.py`** 与 `libs/aws/README.md`（同 commit）：延迟导入与安装提示。
- **S9 Inference endpoints supported**：`endpoints.html`（两个端点的 API 对照、认证、Guardrails、配额方式、用量归属、PrivateLink 提示）。
- **S10 APIs supported**：`apis.html`。
- **S11 Chat Completions API**：`inference-chat-completions.html`（两个端点的基础 URL、认证、`GET /models` 不可用、Guardrails 头）。
- **S12 OpenAI models**：`model-parameters-openai.html`（"If you use the OpenAI SDK, you can only authenticate with an Amazon Bedrock API key"；InvokeModel 的 `<reasoning>` 标签）。
- **S13 API keys**：`api-keys.html`、`api-keys-generate.html`、`api-keys-use.html`。
- **S14 Cross-Region inference**：`cross-region-inference.html`。
- **S15 模型卡与 Models at a glance**：`conversation-inference-supported-models-features.html`（现为 Models at a glance）、`model-card-anthropic-claude-sonnet-5-5.html`、`model-card-anthropic-claude-haiku-5-5.html`、`model-card-amazon-nova-2-lite.html`、`model-card-deepseek-deepseek-v3-2.html`、`model-card-deepseek-deepseek-v3-1.html`、`model-card-qwen-qwen3-next-80b-a3b.html`、`model-card-openai-gpt-oss-120b.html`、`models-endpoint-availability.html`。
- **S16 Converse 与 API 参考**：`conversation-inference.html`；`API_runtime_Message.html`（图片/文档限制、角色）、`API_runtime_ImageBlock.html`、`API_runtime_DocumentBlock.html`、`API_runtime_ConverseStream.html`（流事件与错误）、`API_runtime_ReasoningContentBlockDelta.html`、`API_runtime_TokenUsage.html`、`API_runtime_ToolConfiguration.html`、`API_runtime_ToolUseBlock.html`（名称与 ID 的 pattern）。
- **S17 Client-side tool use**：`tool-use-client-side.html`（`toolChoice` 的逐模型支持、不支持流式工具的模型、`toolUseId` 的来源）。
- **S18 Claude extended thinking**：`claude-messages-extended-thinking.html`。
- **S19 Prompt caching**：`prompt-caching.html`。
- **S20 CountTokens**：`count-tokens.html`。
- **S21 配额**：`quotas.html`、`quotas-runtime.html`、`https://docs.aws.amazon.com/general/latest/gr/bedrock.html`（Amazon Bedrock service quotas 表：DeepSeek V3.2、Claude Sonnet 5.5、Nova 2 Lite、Qwen3 Next、跨模型每日 token）。
- **S22 容量与错误**：`scaling-throughput-best-practices.html`、`troubleshooting-api-error-codes.html`（503/529/429、重试建议、350 秒空闲断连）。
- **S23 boto3 / botocore 重试与配置**：`https://docs.aws.amazon.com/boto3/latest/guide/retries.html`、`https://botocore.amazonaws.com/v1/documentation/api/latest/reference/config.html`（`read_timeout`、`connect_timeout`、`max_attempts` 的两种语义、`max_pool_connections=10`、`tcp_keepalive`）。
- **S24 模型访问与推理前提**：`model-access.html`、`inference-prereq.html`。
- **S25 运维**：`vpc-interface-endpoints.html`、`monitoring-cw.html`、`model-invocation-logging.html`。
- **S26 Guardrails**：`guardrails-use-converse-api.html`、`guardrails-denied-topics.html`。
- **S27 LiteLLM**：`https://docs.litellm.ai/docs/providers/bedrock`（`AWS_BEARER_TOKEN_BEDROCK`、认证参数、`reasoning_content`/`thinking_blocks`、"Native Chat Completions route"）；`https://raw.githubusercontent.com/langchain-ai/langchain-litellm/main/README.md`。凡涉及 AWS 返回格式的描述按**二手**处理。
- **S28 langchain-core 1.9.0 源码**（本项目 `.venv`）：`langchain_core/messages/base.py` 的 `text`（只取 `type == "text"` 的块）、`language_models/chat_models.py` 的默认 `_agenerate`/`_astream`（`run_in_executor`）与 `_should_stream`。
- **S29 langchain-openai 1.8.6 源码**（本项目 `.venv`）：`chat_models/base.py` 模块文档字符串（`reasoning_content` 不提取）、`stream_usage` 默认只在默认 base URL 下开启。
- **S30 Python 文档**：`https://docs.python.org/3.12/library/concurrent.futures.html`（`ThreadPoolExecutor` 默认 `min(32, os.cpu_count() + 4)`）。
- **S31 项目文件（只读）**：`pyproject.toml`、`uv.lock`、`README.md`、`docs/adr/0003-compression-adds-a-summary-message.md`、`docs/specs/topic-restriction.md`、`docs/research/agentcore-integration.md`、`docs/research/deepseek-harness.md`、`src/lgagent/{models,graph,engine,subagent,compaction,ui_stream,attachments,tools,topics,mcp_pool,server,cli}.py`、`tests/{test_models,fakes}.py`、`playground/src/core/transcript.ts`。
- **S32 本地依赖解析验证**：`uv export --frozen --no-hashes --no-emit-project` 导出锁；在临时虚拟环境里 `uv pip install --dry-run -c locked.txt …`（uv 0.13.12）。
- **S33 本地行为验证**：临时虚拟环境里装 `langchain-aws[openai]==1.10.4`（core 解为 1.9.3），用 `MagicMock` 的 boto 客户端驱动 `ChatBedrockConverse`、`_messages_to_bedrock`；未调用任何 AWS 接口。脚本在 `C:\Users\daneding\AppData\Local\Temp\opencode\bedrock\probe1.py … probe4.py`（不在仓库内）。

## 未核实 / 未验证事项汇总

- **需要真实 AWS 调用才能确认：**
  - Bedrock 上 DeepSeek V3.2 / Qwen3 Next / gpt-oss 的 reasoning 开关与返回格式（Converse 与 Chat Completions 两条路径）；路径 c 里 `ReasoningChatOpenAI` 能否拿到 `reasoning_content`，还是推理被内联进文本（二手说法见 S27）。
  - 并发流超过 10 个时的排队与告警；线程池是否成为瓶颈；取消 Run 后底层 HTTP 流何时关闭、是否继续计费。
  - 流中错误在 `langchain-aws` 里实际表现为 `ValueError` 还是 `ClientError`；流已打开后的错误是否被 botocore 重试（推断为否）。
  - 长时间思考无输出时 `read_timeout=60` 是否触发；VPC 内 350 秒空闲断连是否影响思考流。
  - 并行 `toolResult` 的顺序与 `toolUse` 不一致时是否被接受。
  - 3.75–5 MB 图片的实际错误类型；"3.75 MB"是 MB 还是 MiB。
  - Claude Sonnet 5.5 的思考块绑定（前缀、账号）对压缩/删除消息的实际影响。
  - 复杂 MCP 工具 schema 在各模型上是否被拒绝。
  - 路径 c（`ChatOpenAI` → `bedrock-runtime/openai/v1`）的整体可用性（工具调用、流式、`stream_options`）。
- **文档没写清楚：**
  - AWS 文档中"messages 必须 user/assistant 交替"的逐字依据（只看到 `langchain-aws` 会合并同角色连续消息）。
  - Claude Sonnet 5.5 的 RPM 配额；gpt-oss-120b 在 `bedrock-runtime` 的 RPM/TPM；`max_tokens` 对 TPM 扣减的具体折算规则；价格（未引用任何价格数字）。
  - 跨区域推理配置文件的细粒度 IAM 资源写法。
  - Claude Sonnet 5.5 是否需要 First Time Use 表单（按字面推断不需要）。
  - Claude Haiku 5.5 的 API、工具、reasoning、图片、CountTokens 细节（本次只读了模型 ID）。
  - Bedrock 上是否有 DeepSeek V4 系列的其他入口。
  - 是否有代码会按 `:` 拆分子智能体线程 ID（我没读到）。
  - `ChatAnthropicBedrock` 的 reasoning 块格式与 `ui_stream` 适配（只读了类的存在与异步实现）。
- **已知的文档与源码不一致：** `ChatBedrockConverse.bedrock_api_key` 注释与 `create_aws_client` 的实现（环境变量 vs 静态 token provider）；AWS 文档称 `bedrock-runtime` 的 OpenAI 兼容路径支持 Guardrails，而 `ChatOpenAIMantle` 只服务 mantle 并拒绝 Guardrails 参数。
- **没有做的事：** 没有升级项目依赖、没有跑项目全量测试（升级 `langchain-core` 后必须跑）；没有读 AWS 定价页；没有读 `ChatAnthropicBedrock` 的完整实现。
