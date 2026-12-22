# langgraph-agent

用 Python LangGraph 构建的server端 Agent 引擎，然后通过server端agent，通过自己的mcp对自己的资源做各种操作，和集成公司内部的知识库，回复消息、向用户提问（Form）、并行启动 Subagent 并收齐结果。术语见 `CONTEXT.md`。

```powershell
uv sync
$env:DMXAPI_API_KEY = "..."
uv run lgagent [session_id] [--user <id>]   # 相同 session_id 会接着上次的对话
uv run lgagent serve [--host 127.0.0.1] [--port 8000] [--public-url URL]   # HTTP 服务，见下文
uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
```

终端命令：`/watch` 开关 Subagent 过程的实时显示（默认只显示开始与结束）、`/trace <id>` 回看某个 Subagent 的完整过程（id 见 `[task.started <id>]`）、`/resume` 续跑被中断的 Run（会话启动时若有未完成的 Run 会提示；直接发消息则放弃它）、`/topics <句子>` 用当前话题限制判断一句话（不写进 Session，打印 `allowed` 或 `blocked` 与理由）、`/exit` 退出。

## 配置总览

### 环境变量

| 变量 | 默认值 | 用途 |
|---|---|---|
| `LG_PROVIDER` | `openai` | 模型服务类型：`openai`（OpenAI 兼容端点）或 `bedrock`（Amazon Bedrock Converse）。 |
| `DMXAPI_API_KEY` | 无，`LG_PROVIDER=openai` 时必填 | 模型服务的 API Key；不要提交真实密钥。 |
| `LG_MODEL` | `deepseek-v4.1-flash-1017` | 主模型名称；`bedrock` 时必填，为 Bedrock 模型或推理配置文件 ID。 |
| `LG_BASE_URL` | `https://www.dmxapi.cn/v1` | 仅 `openai`：OpenAI 兼容的模型服务地址。 |
| `LG_REASONING_EFFORT` | 空 | 仅 `bedrock`：推理强度（`none/low/medium/high/xhigh/max`），只对支持的模型生效。 |
| `AWS_REGION`、`AWS_BEARER_TOKEN_BEDROCK` 等 | 无 | 仅 `bedrock`：AWS 标准区域与凭证（Bedrock API Key 或 IAM 凭证链）。注意 Bedrock 单张图片上限 3.75 MB，低于附件默认的 5 MiB。详见下文[使用 Amazon Bedrock](#使用-amazon-bedrock)。 |
| `AWS_PROFILE`、`AWS_CA_BUNDLE` | 无 | 仅 `bedrock`：AWS 标准变量，指定 profile 名；公司网络拦截 TLS 时指定网关根证书 PEM。 |
| `LG_MODEL_TIMEOUT` | `60` | 单次模型请求超时，单位为秒。 |
| `LG_GUARD_MODEL` | 同 `LG_MODEL` | 话题检查模型；有图片附件时需要支持图片输入。 |
| `LG_EMBED_MODEL` | 无 | 知识库的 embedding 模型名，没有默认值；不设且没有配置下面的 Bedrock 知识库时没有知识库，见[知识库](#知识库)。`LG_PROVIDER=openai` 时是 `LG_BASE_URL` 服务上的模型（如 `qwen3.7-text-embedding`），经 `DMXAPI_API_KEY` 调用；`bedrock` 时是 Bedrock 嵌入模型 ID（如 `amazon.titan-embed-text-v2:0`），区域与凭证同对话模型，不需要 `DMXAPI_API_KEY`。 |
| `LG_BEDROCK_KB_ID`、`LG_BEDROCK_DATA_SOURCE_ID` | 无 | 两个一起设，知识库改用 Bedrock Managed Knowledge Base（Custom 数据源），不再需要 `LG_EMBED_MODEL`，见[知识库](#知识库)。 |
| `LG_STT_PROVIDER` | 跟随 `LG_PROVIDER` | 语音输入怎么转写：`model`（对话模型，走 `LG_BASE_URL` 的 `/chat/completions`）或 `transcribe`（Amazon Transcribe 同步 API）。没设时 `LG_PROVIDER=bedrock` 用 `transcribe`，否则用 `model`；`LG_PROVIDER=bedrock` 时不能选 `model`，启动会报错。 |
| `LG_STT_MODEL` | `qwen3.8-omni-flash` | 仅 `model`：转写用的对话模型；走 `LG_BASE_URL` 的 `/chat/completions`，要能接收 `input_audio`。 |
| `LG_STT_LANGUAGE` | `zh-CN` | 仅 `transcribe`：说话的语言，取值 `en`、`es`、`fr`、`it`、`de`、`ja`、`pt`、`ko`、`zh-CN`、`zh-TW`、`zh-HK`（不是 `zh`），写错启动会报错。 |
| `LG_STT_REGION` | 同 `AWS_REGION` | 仅 `transcribe`：Transcribe 的区域，没设时依次用 `AWS_REGION`、boto3 的 `AWS_DEFAULT_REGION`、AWS profile 里的区域，都没有则启动报 `NoRegionError`。它的同步 API 只在部分区域有（见下文“使用 Amazon Bedrock”），Bedrock 所在区域没有时用它另指。 |
| `LG_ROOT` | `./agent-data` | CLI 和 HTTP 服务读取配置、Skill 和用户工作区的数据目录。SQLite 仍使用当前工作目录下的 `sessions.db`。 |
| `LG_NACOS_ADDR` | 无 | Nacos 服务地址，如 `127.0.0.1:8848`；不设则不启用 Nacos，见[Nacos 中心配置](#nacos-中心配置)。 |
| `LG_NACOS_NAMESPACE` | `public` | Nacos 命名空间。 |
| `LG_NACOS_GROUP` | `DEFAULT_GROUP` | Nacos 分组。 |
| `LG_NACOS_USERNAME`、`LG_NACOS_PASSWORD` | 无 | Nacos 账号密码；要么都设，要么都不设。Nacos 3.x 默认开启鉴权。 |
| `LG_OAUTH_REDIRECT_URI` | `http://127.0.0.1:8765/callback` | 终端交互模式的 MCP OAuth 回调地址；HTTP 服务不用它。 |
| `LG_PUBLIC_URL` | `http://127.0.0.1:<后端端口>` | 浏览器能访问的 HTTP 服务地址；MCP OAuth 回调为 `{地址}/oauth/callback`。`--public-url` 优先。 |
| `LG_ENV_FILE` | `.env` | `scripts/serve.sh` 和 `scripts/dev.sh` 读取并导出的 Bash 配置文件，默认从仓库根目录读取。 |
| `LG_HOST` | `127.0.0.1` | 启动脚本传给后端的监听地址；直接运行 `uv run lgagent serve` 时用 `--host`。 |
| `LG_PORT` | `8000` | 启动脚本传给后端的监听端口；直接运行 `uv run lgagent serve` 时用 `--port`。 |
| `LG_WEB_PORT` | `5174` | `scripts/dev.sh` 启动 Playground 的端口；直接在 Playground 运行 `pnpm dev` 时，Vite 默认用 `5173`。 |
| `LGAGENT_URL` | `http://127.0.0.1:8000` | Vite 代理转发的后端地址；`scripts/dev.sh` 会根据 `LG_HOST` 和 `LG_PORT` 设置它。 |

修改环境变量后，重启对应的 CLI、HTTP 服务或 Vite。用 `bash scripts/serve.sh` 或 `bash scripts/dev.sh` 启动时可以把变量写进 `.env`；直接运行 `uv run lgagent` 不会自动加载该文件。启动脚本会用 Bash `source` 读取配置，只使用可信文件。

### 使用 Amazon Bedrock

默认走 OpenAI 兼容端点。`LG_PROVIDER=bedrock` 时改用 Bedrock Converse（`langchain-aws` 的 `ChatBedrockConverse`），主模型和 `LG_GUARD_MODEL` 都走 Bedrock。

`.env` 示例：

```bash
LG_PROVIDER=bedrock
LG_MODEL=global.moonshotai.kimi-k3   # Bedrock 模型 ID 或推理配置文件 ID，必填，没有默认值
AWS_REGION=ap-southeast-2
AWS_PROFILE=<profile 名>             # 用 Bedrock API Key 或环境变量里的密钥时不需要
LG_MODEL_TIMEOUT=1200                # 长思考时调大，默认 60 秒
```

区域和凭证由 `langchain-aws` / boto3 读取，项目代码里没有这些变量；缺区域时启动即报 `You must specify a region`。

**认证方式**（任选一种，boto3 按固定顺序查找）：

| 方式 | 配置 | 说明 |
|---|---|---|
| Profile 里的临时密钥 | `~/.aws/credentials` 写 `aws_access_key_id`、`aws_secret_access_key`、`aws_session_token`；`~/.aws/config` 里同名 profile **不要**写 `sso_*` 行 | 可从 SSO 门户的"命令行或编程访问"复制；密钥通常几小时后过期（`ExpiredToken`），到期要重新复制。 |
| SSO | `~/.aws/config` 里配 `[sso-session ...]` 和 profile 的 `sso_session`，再 `aws sso login --profile <名>` | profile 里写了 `sso_*` 时，boto3 优先走 SSO，不会用 `credentials` 里的同名密钥。 |
| Bedrock API Key | `.env` 里设 `AWS_BEARER_TOKEN_BEDROCK` | 短期 key 最长 12 小时，只能在生成它的区域使用。 |
| IAM 凭证链 | 标准 `AWS_ACCESS_KEY_ID` 等变量，或部署在 AWS 上时用实例/容器的 IAM 角色 | 服务端部署推荐。 |

调用身份至少要有 `bedrock:InvokeModel` 和 `bedrock:InvokeModelWithResponseStream`，且账号已开通所选模型。

**语音输入**：`LG_PROVIDER=bedrock` 时默认用 Amazon Transcribe 的同步 API（`TranscribeAudio`：一次请求带整段音频、一次响应拿回文字，音频不落盘）。它只支持 IAM 签名，**不能用 Bedrock API Key**（`AWS_BEARER_TOKEN_BEDROCK`），要另备 IAM 凭证（profile、环境变量密钥或角色）；调用身份要有 `transcribe:TranscribeAudio`。区域要在同步 API 的支持列表里：us-east-1、us-east-2、us-west-2、ap-south-1、ap-northeast-1、ap-northeast-2、ap-southeast-1、ap-southeast-2、ca-central-1、eu-central-1、eu-west-1、eu-west-2、sa-east-1，没有中国区。按转写的秒数计费（AWS 博客写 $0.0070/分钟，悉尼区的价格没有核实），账号第一次调用起每月前 60 分钟免费、共 12 个月。中文词之间会被 Transcribe 插入空格，后端已去掉（只对中文处理，日文和韩文的结果不动）；数字会写成阿拉伯数字（“三点”变成“3点”），这是 Transcribe 固定的行为，无法关闭。

**公司网络（TLS 拦截）**：出现 `CERTIFICATE_VERIFY_FAILED ... self-signed certificate in certificate chain` 时，说明网关（如 Netskope）重签了证书，而 boto3 不读 Windows 证书库。把网关的根证书导出成 PEM，在 `.env` 里设 `AWS_CA_BUNDLE=<PEM 路径>`（Windows 路径用正斜杠），或在 `~/.aws/config` 的 profile 里写 `ca_bundle = <PEM 路径>`。它会替换 boto3 的默认信任库，不要用关闭证书验证的办法绕过。

**已知限制**：

- 推理强度：`LG_REASONING_EFFORT` 只对模型档案里声明了强度档位的模型生效（如 Claude 5.x），其他模型只会告警并忽略。Kimi K3 的档案里没有，所以**目前无法关闭它的思考**，界面上会显示思考过程。
- 图片：Bedrock 单张图片上限 3.75 MB，低于附件默认的 5 MiB；介于两者之间的图片会被 Bedrock 拒绝。
- 并发：`ChatBedrockConverse` 没有原生 async，流在线程池里执行；并发流很多时可能受线程池和 boto 连接池（已设为 50）限制。
- 报错：界面上只显示异常类型（如 `ClientError`），细节在服务端日志里。

**常见错误**：

| 报错 | 原因 |
|---|---|
| `404 ... 未配置模型 <模型 ID>`，堆栈里是 `langchain_openai` | `LG_PROVIDER` 没设成 `bedrock`，请求发到了 OpenAI 兼容端点。 |
| `The specified sso-session does not exist` | profile 的 `sso_session` 在 `config` 里没有对应的 `[sso-session ...]` 段。 |
| `Token for <会话> does not exist` / `InvalidGrantException` | SSO 没登录，或刷新令牌已失效，重新 `aws sso login`。有效期由 IAM Identity Center 管理员设置，本机无法延长。 |
| `ExpiredToken` | `credentials` 里的临时密钥过期。 |
| `AccessDeniedException` | 角色没有 Bedrock 权限，或账号没开通该模型。 |

### 配置文件

下列路径均相对于 `LG_ROOT`。全局配置放在 `global/`，个人配置放在 `users/<user_id>/`。

| 路径 | 用途 |
|---|---|
| `global/shell.json` | 控制是否启用 `run_shell` 及可执行的命令，见[工作区与命令](#工作区与命令)。 |
| `global/topics.md` | 限定 Agent 可回答的话题；不存在或为空则不检查。 |
| `global/refusal.md` | 自定义话题拦截提示，见[话题限制](#话题限制)。 |
| `global/mcp.json`、`users/<user_id>/mcp.json` | 全局和个人的 MCP 服务配置，见[用户、Skill 与 MCP](#用户skill-与-mcp)。 |
| `global/skills/<name>/SKILL.md`、`users/<user_id>/skills/<name>/SKILL.md` | 全局和个人的 Skill。 |
| `users/<user_id>/workspace/` | 用户工作区，不是配置文件；同一用户的所有 Session 共用。 |
| `users/<user_id>/knowledge/` | 用户知识库的原文件（`files/`）和索引（`index-<嵌入模型的哈希>/`），不是配置文件；文档的状态在 `sessions.db` 的 `documents` 表。 |

通过 Python 嵌入时，运行步数、超时和附件上限由 `Engine.open(...)` 参数配置，不是环境变量，见[引擎事件流](#引擎事件流约定)和[附件说明](#session-与附件)。

设置了 `LG_NACOS_ADDR` 时，`global/shell.json`、`global/topics.md`、`global/refusal.md` 和 `global/mcp.json` 由 Nacos 的 `bv_agent_` 配置写入，见[Nacos 中心配置](#nacos-中心配置)。

## Nacos 中心配置

设置了 `LG_NACOS_ADDR`，`lgagent serve` 会读取 Nacos 里的四份配置。前三份同步成 `LG_ROOT/global/` 下的文件，Nacos 里一改就即时更新；环境变量那份只在启动时读：

| Data ID | 对应的文件 |
|---|---|
| `bv_agent_config.json` | `global/mcp.json` 和 `global/shell.json` |
| `bv_agent_topics.md` | `global/topics.md` |
| `bv_agent_refusal.md` | `global/refusal.md` |
| `bv_agent_env.properties` | 不写文件，启动时进进程环境变量 |

`bv_agent_config.json` 是一个 JSON 对象，`mcp` 一节就是 `mcp.json` 的内容，`shell` 一节就是 `shell.json` 的内容；缺一节等于没配置它，JSON 不合法时整份忽略：

```json
{"mcp": {"docs": {"transport": "streamable_http", "url": "https://mcp.example.com/mcp"}}, "shell": {"allowlist": ["pwd", "ls"]}}
```

- **Nacos 为准**：启用后这四个文件以 Nacos 为准，本地同名的手写文件会被覆盖。Nacos 里没有某份（不存在、被删或内容为空）时：之前由同步写入的文件会被删掉，本地手写、同步没写过的文件保持不动。
- **何时生效**：改动只影响之后开始的 Run，进行中的 Run 不受影响。
- **连不上 Nacos**：服务照常启动，沿用本地文件，日志里有警告，每 30 秒重试一次；连上之后断线由 SDK 自己重连。启动时连不上，SDK 会让启动多等约 9 秒。账号密码被拒时，警告里会指明是鉴权问题。
- **端口**：同步走 gRPC，端口是 HTTP 端口加 1000（默认 `8848` 对应 `9848`），Docker 和安全组都要放行。Nacos 2.5.5 和 3.3.1 都用 `8848` 作为 `LG_NACOS_ADDR` 的端口。
- **不在其中**：用户个人的 `mcp.json` 和 Skill 不走 Nacos；终端模式（不带 `serve` 的 `lgagent`）也不连 Nacos，只读本地文件。
- SDK 的缓存和日志在 `LG_ROOT/.nacos/` 下，`managed.json` 记录哪些文件是同步写入的，不要手改。
- 已在 Nacos 2.5.5 和 3.3.1 上验证；命名空间用默认的 `public` 即可，SDK 在 2.x 上会把它当作空 ID 的公共命名空间。

### 环境变量和密钥

`bv_agent_env.properties` 每行一个 `KEY=value`，`#` 开头是注释。只接受下面这些键，其他键忽略并告警：

| 类别 | 键 |
|---|---|
| 通用 | `LG_PROVIDER`、`LG_MODEL_TIMEOUT` |
| 模型 | `LG_MODEL`、`LG_GUARD_MODEL` |
| 知识库 | `LG_EMBED_MODEL`、`LG_BEDROCK_KB_ID`、`LG_BEDROCK_DATA_SOURCE_ID` |
| `openai` | `LG_BASE_URL`、`DMXAPI_API_KEY` |
| `bedrock` | `LG_REASONING_EFFORT`、`AWS_REGION`、`AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`、`AWS_SESSION_TOKEN`、`AWS_BEARER_TOKEN_BEDROCK` |
| 语音输入 | `LG_STT_PROVIDER`、`LG_STT_MODEL`、`LG_STT_LANGUAGE`、`LG_STT_REGION` |

- 只在启动时读一次，改了要重启。启动时没连上 Nacos、之后才连上，也要重启。
- 真实环境变量优先于 Nacos；值为空的键忽略。
- 文件是平铺的，各个模型名只有一个值，要和 `LG_PROVIDER` 匹配。
- 换 `LG_EMBED_MODEL` 后旧向量不兼容：要在界面里删掉所有文档再重新上传，只改 Nacos 并重启会悄悄检索不准。
- 密钥在 Nacos 和 `LG_ROOT/.nacos/cache` 里是明文。用 Nacos 的权限控制限制访问，云上可改用实例角色。

## 引擎事件流（约定）

`Engine.send / reply / cancel / resume / subscribe` 产出 `(mode, chunk)`：

- `("messages", (消息块, meta))`：只有 Agent 的回复 token，`meta["langgraph_node"] == "agent"`。
- `("updates", {节点名: 更新})`：节点完成时的状态更新，工具调用和工具结果在这里；Form 暂停时是 `{"__interrupt__": (...)}`。
- `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。另有 `mcp.needs_auth`（带 `server` 名）：某个 MCP 服务需要用户授权，这个 Run 用不上它的工具。
- 拦截时还有 `("custom", {"event": "topic.blocked", "text": 拒绝语})`，以及 guard 节点自己的 `("updates", {"guard": ...})`（HTTP 层不转发它，CLI 忽略它）。

护栏（`Engine.open` 的参数）：`max_steps`（默认 100，一轮“模型调用 + 工具执行”算两步）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）、`tool_timeout`（默认 120 秒，单个工具调用的上限，超时得到 `Tool failed: TimeoutError`）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`（对话状态保留，客户端可以 `resume` 接着跑，只记一条 warning）；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。

## Session 与附件

`Engine` 在数据库里登记每个 Session（`sessions` 表：归属、标题、创建与最近使用的时间），对话本身仍在检查点里。

- `owns(session_id, user_id=)` 说这个 Session 是否登记给该用户。没有登记归属的、不存在的、别人的都是 `False`；id 不合法仍然抛异常。HTTP 层用它来统一对外的 404。
- `create_session(user_id=)` 返回一个新的、归属该用户的空 Session id（uuid）。直接向一个新 id `send` 也会登记它，标题取第一条消息的前 80 个字符（只有附件时取第一个文件名）。两个用户同时向同一个新 id 发消息，只有一个成功，另一个得到 `WrongUser`。
- `list_sessions(user_id=, limit=20, cursor=None)` 按最近使用倒序分页，返回 `SessionPage(sessions, next_cursor)`，`SessionInfo` 带 `running`；游标不合法得到 `InvalidCursor`。启动时会把登记表出现之前就存在的 Session 补进去（创建时间用最后一个检查点的时间；从来没有归属的旧 Session 要等有人向它发消息才出现）。
- `interrupt(session_id, user_id=)` 取消进行中的 Run，等它结束，返回是否真有 Run 在跑。订阅者的流以 `RunInterrupted` 结束。它留下的状态与进程被杀时相同：有未完成的工具调用时可以 `resume`，直接发新消息则放弃它们。待答 Form 不算进行中的 Run，仍然用 `cancel`。
- `delete_session(session_id, user_id=)` 删除对话、所有 Subagent 的对话、附件和登记。Run 进行中得到 `SessionBusy`，不存在得到 `SessionNotFound`。删除后这个 id 对任何人都是空闲的。
- `send(..., attachments=[Attachment(name, data)])` 让消息带文件。允许图片（png、jpg、jpeg、webp、gif，按文件头校验）和 UTF-8 文本（txt、md、json、csv、log、yaml、ts、tsx、js、jsx、py、go、java）；名字会去掉目录；默认每条消息最多 5 个、每个最多 5MB（`Engine.open(max_attachments=, max_attachment_bytes=)`）。不合格得到 `InvalidAttachment`，并且什么都不会存。字节存在 `attachments` 表里，对话里的消息只带引用（`additional_kwargs["attachments"]`：`id`、`name`、`mime`、`size`）。每次调模型时才把文件读出来：文本内联进消息，图片以 data URL 给模型，所以检查点不会带着 base64。`attachment(session_id, attachment_id, user_id=)` 读回文件。Subagent 看不到附件。

## 用户、Skill 与 MCP

引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。`session_id` 同样只能含这些字符，因为 Subagent 的线程 id 是 `{session_id}:{subagent_id}`，带 `:` 的 session id 会让别的用户碰到它；不合法的得到 `InvalidSessionId`。Session 归属第一个登记它的用户（`create_session` 或第一次 `send`），别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。

`Engine.open(..., root=目录)` 按下面的结构读取（CLI 用环境变量 `LG_ROOT`，默认 `./agent-data`），每次 `send` / `reply` / `cancel` / `resume` 开始前重新读一次，改了文件下一个 Run 就生效。同名时个人优先。

```
agent-data/
  global/topics.md                      话题限制（见「话题限制」一节）
  global/refusal.md                     被拦截时的回复（可选）
  global/mcp.json                       所有用户可见
  global/skills/<name>/SKILL.md
  global/shell.json                     run_shell 的命令白名单（可选）
  users/<user_id>/mcp.json              只有该用户可见
  users/<user_id>/skills/<name>/SKILL.md
  users/<user_id>/workspace/            该用户的工作区，文件工具读写的文件在这里
```

**Skill**：一个目录，必须有 `SKILL.md`，由 YAML frontmatter（`name` 必须等于目录名，`description` 必填）和正文组成，目录里可以放 `references/` 等任意文本文件。模型通过 `Skill` 工具加载：`Skill(name)` 返回正文和其他文件清单，`Skill(name, file="references/x.md")` 读目录内的一个文件。限制：目录名 `[a-z0-9-]{1,64}`，单个文件不超过 64KB 且为 UTF-8，每个 Skill 不超过 500 个文件、2MB，不跟随符号链接。脚本能被读到源码，但不能被执行。不合格的 Skill 会被跳过并记一条 warning。工具描述里每个 Skill 的 `description` 只列前 300 个字符。

**MCP**：`mcp.json` 是 `{服务名: 配置}`，服务名匹配 `[a-z0-9][a-z0-9_-]*`，工具名是 `{服务名}_{工具名}`。

```json
{
  "weather": {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer ..."}},
  "math": {"transport": "stdio", "command": "python", "args": ["math_server.py"], "env": {"A": "1"}}
}
```

- `stdio` 只允许出现在 `global/mcp.json`；个人配置只能是 `streamable_http`，且必须是 `https`、解析到公网地址（`Engine.open(allow_private_urls=True)` 关掉这个检查，库的默认是开着；CLI 与 HTTP 服务一律关掉它，因为内网、VPN 或运营商 NAT 段（100.64.0.0/10）上的服务需要访问，测试里也用它）。
- 个人配置里写 `{"disabled": true}` 可以为自己关掉同名的全局服务。
- 连接在用户第一次有 Run 时建立并保持到引擎关闭；连不上的服务跳过并记 warning，60 秒内不重试。名字不合法（模型 API 要求 `[A-Za-z0-9_-]{1,64}`）或重名的工具被跳过，内置工具优先。
- 工具返回的非文本内容（图片等）只给模型一个 `[image omitted]` 占位。日志不含请求头。
- 升级前创建、没有归属的旧 Session，由第一个向它发消息的用户绑定。

**OAuth**：服务配置里写 `"oauth": true`（只能用于 `streamable_http`），可选 `"scope"`；服务不支持动态注册客户端时，写 `"oauth": {"client_id": "...", "client_secret": "..."}`（`client_secret` 可省略）。授权由用户在 Run 之外完成，见 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md`：

1. `/auth <服务名>`（引擎里是 `mcp_authorize`）打印一个授权地址；用户在浏览器里打开并同意。
2. 浏览器会被重定向到 `LG_OAUTH_REDIRECT_URI`（默认 `http://127.0.0.1:8765/callback`），那里没有服务在监听，页面打不开是正常的。把此时地址栏里的**完整地址**粘贴回来（引擎里是 `mcp_complete`）。HTTP 服务下浏览器会自己回到 `/oauth/callback`，不需要粘贴，见下文。
3. 凭据（令牌和注册的客户端）按（用户，服务名，服务 URL）存进引擎的 SQLite，其他用户读不到，重启后仍有效，过期会自动刷新。
4. 没有凭据的服务，Run 里不会去连接，也看不到它的工具；每个这样的 Run 开头会发一条 `mcp.needs_auth` 事件（CLI 会提示 `/auth <服务名>`）。Run 中途凭据失效时，该次工具调用失败（最长等 `tool_timeout`，默认 120 秒）；下一个 Run 开头重连时发现被拒，才清掉凭据并发出 `mcp.needs_auth`。
5. `/mcp` 列出你能用的服务和状态：`connected`、`idle`（凭据在，还没连接）、`needs_auth`、`failed`。
6. 个人服务的每个 HTTP 请求（包括授权服务器的发现、注册、换令牌和重定向）都要满足"https 且公网地址"。

限制：令牌以明文存放在 SQLite 里；没有"撤销授权"，重新授权会覆盖旧凭据；必须能用本地浏览器打开授权地址。

## 工作区与命令

有 `LG_ROOT` 时，每个用户有一个工作区 `users/<user_id>/workspace/`，该用户所有 Session 共用，不随 Session 删除。Agent 和 Subagent 都有这些工具，种类是 `builtin`：

- `read_file`：读文本文件，带行号，大文件用 `offset`、`limit` 分页（最多 2000 行或 64KB）。
- `write_file`：创建或整体覆盖文件，自动建父目录，内容不超过 1MB。
- `edit_file`：把 `old_string` 换成 `new_string`；`old_string` 必须恰好出现一次，除非 `replace_all=true`。
- `list_dir`、`glob`、`grep`：列目录（一层）、按模式找文件（最近修改的在前）、用正则搜内容（可选 `glob` 过滤，`output_mode` 取 `files_with_matches`、`content`、`count`）。`glob` 和 `grep` 跳过 `.git` 和 `node_modules`；`grep` 跳过二进制、非 UTF-8 和超过 1MB 的文件。结果最多 500（`grep` 250）条，超出会说明。`glob` 的模式不含 `/` 时匹配任意深度的文件名，含 `/` 时匹配相对搜索目录的路径，`**` 跨目录。
- `run_shell`：运行一条命令，只在管理员配置了白名单时才有。

所有路径都相对工作区；绝对路径、盘符、`..`、符号链接和 junction 都会得到 `Invalid path`。大小写不同、撞上别人文件夹的用户 id（见上一节）没有工作区。

**命令白名单**是 `$LG_ROOT/global/shell.json`，默认路径为 `agent-data/global/shell.json`，对该数据目录下的所有用户生效。先用最小白名单验证：

```json
{"allowlist": ["pwd"]}
```

仅在可信的本地单用户环境或有独立隔离的部署中，可用 `{"allowlist": ["*"]}` 允许任意命令。

修改白名单后无需重启服务。发一条新消息，让 Agent 用 `run_shell` 执行 `pwd` 即可验证；引擎在新 Run 开始时重新读取配置，正在运行的 Run 不会中途更新工具列表。

文件不存在、损坏或列表为空时没有 `run_shell`。条目只能是命令名（不能带路径或空格），不合格的被跳过并记一条 warning。条目 `"*"` 表示允许任意命令，不再检查名单。命令用 `shlex` 切分后直接启动，**不经过 shell**，所以管道、重定向、`&&`、`;`、`$(...)` 都不生效；第一个词不在白名单里得到错误结果，并列出可用的命令。命令的 cwd 是工作区，环境变量只有 `PATH`、`LANG`、`LC_ALL`、`TZ`、`SYSTEMROOT`、`COMSPEC`、`PATHEXT`、`TEMP`、`TMP`，另外 `HOME` 和 `USERPROFILE` 指向工作区，服务进程里的其他变量（比如模型的 API key）不会传给命令。超过 60 秒（模型可以调低）就杀掉整棵进程树，输出最多 30,000 字符。非零退出码不是错误结果：输出和 `[exit code N]` 一起返回。

**`run_shell` 不是沙箱。** 白名单只能挡住不在名单里的命令：名单里的 `node`、`npm`、`npx`、`git`、`find` 本来就能执行任意代码，`cat /etc/passwd` 或 `cat ../../bob/…` 这类参数里的路径也不检查，能读到工作区之外，包括别的用户的数据。它只适合可信的部署；需要隔离时要在容器里跑引擎。部署目标是 Linux；在 Windows 上只有真正的可执行文件（`git`、`node`）能用，`npm.cmd` 这类批处理脚本会被拒绝（Windows 会经 `cmd.exe` 运行它们，参数里的 `&` 等会被解释），`ls`、`cat` 要装 Git for Windows 或用 WSL。

## 话题限制

管理员用一份全局白名单规定 Agent 只回应哪些话题（术语见 `CONTEXT.md`）。每条经 `send` 到来的用户消息交给 Agent 之前，主图的 guard 节点先用一次模型调用判断它在不在白名单之内；`reply`、`cancel`、`resume`、Form 的回答与 Subagent 的任务描述不检查。

- `agent-data/global/topics.md`：自然语言，整段放进分类提示词，可以写话题清单、不放行的例子、边界说明。文件不存在或只有空白就不检查（清空文件即关闭）；没给 `root` 也不检查。每个 `send` 开始时重读，改了下一条消息就生效，进行中的 Run 不受影响。文件读不了（权限、不是 UTF-8）算检查出错。
- `agent-data/global/refusal.md`（可选）：被拦截时回复的那句话；不存在、空白或读不了就用内置的一句中文（读不了时记一条 warning）。
- `LG_GUARD_MODEL`：分类用的模型，缺省同 `LG_MODEL`（`Engine.open(guard_model=)`）；它要能看图。超时与重试沿用 `LG_MODEL_TIMEOUT` 和客户端的 2 次重试。
- 判断依据：最新一条消息加最近 2 轮文字；文本附件最多读前 4000 个字符；图片直接给图；整条消息当一个请求来判；拿不准时放行；每条消息独立判定。
- 拦截：Session 里留下这条用户消息和一条拒绝回复（历史里带 `blocked: true`），Agent 不被调用，流里是 `data-topic-blocked {text}`、同样内容的文字，然后正常结束。
- 检查出错（模型调用失败、输出不是 `{"allowed", "reason"}` 的 JSON、`topics.md` 读不了）不放行，Run 以 `error {errorText: "TopicCheckFailed"}` 帧结束；用户重发时，上次没通过检查的那条消息会被删掉，不会出现两份（附件文件留到 Session 删除）。被打断的检查同理，且这种 Session 不能 `resume`，只能重发。
- 日志：拦截记一条 info（session、user、reason，不含消息原文）；检查出错记 error。
- `Engine.check_topic(text, user_id=)` 与终端的 `/topics <句子>` 用当前的 `topics.md` 判断一句话，不写进任何 Session；未配置时返回 `None`。
- 评测：`uv run python tests/eval_topics.py` 用真实模型跑 `tests/eval/topic_cases.jsonl` 并打印准确率与误判（需要 key，不进测试套件）；改提示词、话题或模型后手动跑。

误判排查：被误拦时看服务端日志里的拦截记录（`reason`），再用 `GET /sessions/{id}/messages` 看原消息；改 `topics.md` 后下一条消息生效，用 `/topics` 验证。该拦没拦的（放行的误判）日志里没有，只能从 Session 历史里找。

限制：不防针对分类模型本身的越狱，也不防在消息里伪造 `</message>` 之类的标签；只防单条消息，多轮逐步引导不拦；Agent 通过工具或 MCP 取得的话题外内容、Agent 的回复都不检查；故意写得含糊的消息会因"拿不准放行"而通过；最坏情况下用户约等 3 分钟才收到 `error` 帧（60 秒超时乘上 2 次重试）。

## 知识库

每个用户有一个只属于自己的知识库（术语见 `CONTEXT.md`），用户往里放文档，Agent 用只读工具 `KnowledgeSearch(query)` 检索。为什么在进程内用 LlamaIndex 自建，见 `docs/adr/0006-in-process-llamaindex-knowledge-base.md`。

- **启用**：设了 `LG_EMBED_MODEL`（本地后端）或下面 Bedrock 后端的两个变量才启用，并且要有数据目录（`serve` 和终端默认就有 `LG_ROOT=./agent-data`）；否则 `KnowledgeSearch` 不注册，下面的 `/knowledge` 接口返回 503。通过 Python 嵌入时用 `Engine.open(embed_model=, bedrock_kb=, max_documents=100, max_document_bytes=20MB)`。
- **嵌入模型**：`LG_PROVIDER=bedrock` 时，`LG_EMBED_MODEL` 填 Bedrock 嵌入模型 ID，经 `langchain-aws` 的 `BedrockEmbeddings` 调用；调用身份要有 `bedrock:InvokeModel`。已验证的只有 `amazon.titan-embed-text-v2:0`：真实调用确认输出 1024 维，中文文档入库和检索可用；上下文 8K 来自 Bedrock 模型卡，没有单独验证。Cohere Embed（如 `cohere.embed-multilingual-v3`）可以配置但没有验证：它们走 AWS Marketplace 订阅，v3 的上下文只有 512 token，而我们的片段是 512 token 再加文件名等元数据，可能超长。
- **更换嵌入模型**：每个模型用自己的索引目录。换了模型并重启后，旧文档检索不到，重新上传同名文件（内容没变也会重新计算）即可；旧模型的索引在下一次入库或删除时移除。
- **文档**：txt、md、pdf（要有文字层）、docx，按内容校验；单个最多 20MB（Bedrock 后端 4MB），每个用户最多 100 份。名字去掉目录；同名上传是更新这份文档（文档 id 不变；内容没变就直接是 `ready`，不重新计算向量）。扫描件和图片没有 OCR，入库时失败（`no text could be extracted from the document`）。
- **入库**：上传立即返回，后台依次解析、切分（LlamaIndex `SentenceSplitter`，512 个 token、重叠 64）、embedding（每 10 个片段一批）、写索引（`IngestionPipeline`，`UPSERTS`）。状态 `pending → indexing → ready / failed`，说的是最新上传的内容；`indexing` 时 `stage` 是 `parsing`、`chunking`、`embedding`、`writing`，`progress` 是 embedding 已完成的片段数和总数；失败时 `error` 是原因，只有我们写的文字或 `indexing failed: <异常类型>`。更新还在入库或失败时，检索到的仍是更新前的内容。进程重启时没完成的文档变成 `failed`（`interrupted by a restart`），用 retry 重新入库。
- **存放**：原文件在 `users/<user_id>/knowledge/files/<文档 id>.<扩展名>`，索引（LanceDB 向量表和记录内容哈希的 `docstore.json`）在 `users/<user_id>/knowledge/index-<嵌入模型的哈希>/`，状态在 `sessions.db` 的 `documents` 表。LanceDB 是嵌入式的，一个数据目录只能给一个进程用。从旧版本升级后，原来 `ready` 的文档变成 `failed`（`the index format changed, retry to index it again`），点重试即可。
- **检索**：`KnowledgeSearch` 取最相似的 5 个片段，每个是 `[n] 文件名 (similarity 0.83)` 加整个片段；纯向量，不重排，不设相似度阈值。没有任何入库成功过的文档时（没上传过、都删光了，或只有还没成功过的文档）返回 `The knowledge base has no documents.`，有文档但没有命中时返回 `No relevant passages found in the knowledge base.`；检索出错是工具错误 `search failed: <异常类型>`，不会当作没有命中。主 Agent 和 Subagent 都有这个工具，种类是 `builtin`。
- **限制**：删除文档不清除旧对话里已有的检索结果和引用；话题限制只检查用户消息，不检查检索内容；没有 OCR、重排、混合检索和结构化的来源链接；文档片段会发给 embedding 服务，命中片段会随工具消息发给回答模型；终端 CLI 能检索，但上传只有 HTTP 接口。
- **Bedrock 后端**：设了 `LG_BEDROCK_KB_ID` 和 `LG_BEDROCK_DATA_SOURCE_ID` 就启用（见 `docs/adr/0009-knowledge-base-can-run-on-bedrock.md`）。上面的嵌入模型、入库和检索说明只适用于本地后端。区别：单个文档最多 4MB，扫描件能否解析没有验证；解析、切分、向量化、混合检索和重排都由 Bedrock 做；检索结果不带相似度；状态里 `indexing` 的 `stage` 一直是 `parsing`。
  - 调用身份要有该知识库上的 `bedrock:Retrieve`、`bedrock:StartIngestionJob`、`bedrock:IngestKnowledgeBaseDocuments`、`bedrock:GetKnowledgeBaseDocuments`、`bedrock:DeleteKnowledgeBaseDocuments`。
  - 所有用户共用一个知识库，靠服务端的 `user_id` 过滤隔离；能直接访问这个知识库的人能看到所有人的文档。
  - 切换后端后旧文档检索不到，要重新上传。切回本地后删除的文档，在 Bedrock 里仍留有副本。换数据源前先删掉文档，否则旧数据源里的内容不会被删除。

## 用 Docker 运行

```powershell
cp .env.example .env     # 填好模型凭证；compose 的 env_file 不是 Bash，值里不要写 export
docker compose up --build
curl http://127.0.0.1:8000/health
```

- 只容器化后端，不含 playground 前端。镜像带 Python 3.12 和 Node（给 `npx` 启动的 stdio MCP 服务器用），不带 JDK。
- 数据（`sessions.db`、`LG_ROOT` 下的配置、Skill、工作区、知识库）都在命名 volume `lgagent-data`，挂在容器内 `/data`；`docker compose down` 不会删它，`down -v` 会。
- 凭证只通过环境变量传入，不进镜像。上云后可以不放 `.env`，改用实例角色。
- 服务不做认证，只信任 `X-User-Id`，所以 compose 只把端口绑到 `127.0.0.1`。部署在内网，由 gateway 注入当前登录用户的 `X-User-Id`。
- MCP OAuth 的回调是 `{LG_PUBLIC_URL}/oauth/callback`：上云后把 `LG_PUBLIC_URL` 设成 gateway 的对外地址，并让 gateway 放行 `/oauth/callback`（不带登录态也能访问）。
- 容器以非 root 用户运行。用户之间在同一个容器里，隔离只靠每人一个工作区目录和命令的环境变量白名单，不是沙箱。
- 用 Nacos 时，容器里的 `LG_NACOS_ADDR` 不能写 `127.0.0.1`：Nacos 在宿主机上就写 `host.docker.internal:8848`，并放行 `9848`。

## HTTP 服务

`uv run lgagent serve` 把 Engine 暴露成 HTTP，Run 的流是 [Vercel AI SDK 的 UIMessageStream](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol#ui-message-stream-protocol)（`src/lgagent/server.py`、`src/lgagent/ui_stream.py`），前端直接用 `useChat`。它**信任 `X-User-Id` 请求头，不做认证、不做 TLS**：默认只监听 `127.0.0.1`，对外提供时要放在会做认证的网关后面，由网关写入这个头。`user_id` 和 `session_id` 的字符规则同上，不合法得到 400。

| 请求 | 作用 |
|---|---|
| `GET /health` | 健康检查，不需要用户 |
| `POST /sessions` | 创建一个空 Session，201 `{"session_id": ...}` |
| `GET /sessions?limit=20&cursor=` | `{"sessions": [{"id", "title", "created_at", "updated_at", "running"}], "next_cursor": 游标或 null}`，最近使用的在前 |
| `DELETE /sessions/{id}` | 删除 Session（对话、Subagent、附件），204；Run 进行中是 409 |
| `POST /sessions/{id}/chat` `{"messages": [UIMessage, ...]}` | 发消息，响应是这个 Run 的流。只读最后一条，它必须是 `user` 消息，`parts` 里是 `text` 和 `file`（`url` 为 `data:...;base64,...`），至少要有一个 |
| `POST /sessions/{id}/interrupt` | 中断进行中的 Run，204（没有 Run 时什么也不做）；那条流先为每个还在工作的 Subagent 发一帧终态 `data-subagent`（`stopped`），再以 `abort` 帧结束 |
| `POST /sessions/{id}/form/reply` `{"answer": {...}}` | 回答待答 Form，响应是接着跑的 SSE 流 |
| `POST /sessions/{id}/form/cancel` `{"message": "..."}`（可省略） | 取消待答 Form，响应同上 |
| `POST /sessions/{id}/compact` | 压缩：把此前的对话（含附件内容）写成一份摘要，作为一条消息追加在 Session 末尾，204。之后模型读到的是这份摘要和它之后的消息，更早的原文不再给模型；原消息一条不删。再次压缩时，上一份摘要连同其后的消息写成新摘要。有进行中的 Run（`the session is busy`）或待答 Form 时 409；被中断而没续跑的 Run、上次压缩之后没有新消息时也是 409（说明原因）；摘要写不出来时 502（`could not compress the conversation`），Session 保持原样 |
| `POST /transcribe` | 语音输入：请求体是 16 kHz 单声道 WAV 的原始字节，返回 `{"text": "…"}`（模型没听出内容时是空串）。不是 WAV 时 400，超过 `engine.max_attachment_bytes`（与附件共用的体积上限）时 413，转写失败时 502（`could not transcribe the audio`）；音频不保存、不记日志 |
| `POST /sessions/{id}/resume` | 续跑被打断的 Run，响应同上 |
| `GET /sessions/{id}/events` | 从头接上正在进行的 Run（断线重连用，`useChat` 的 `resumeStream`）；没有 Run 时是 204 |
| `GET /sessions/{id}/messages` | `{"messages": [UIMessage, ...], "interrupted": bool}`：每条用户消息，和回答它的那个 Run 的一条 assistant 消息（id 是 `a-<用户消息 id>`）；带文件的用户消息有 `file` 部件，`url` 是下载地址，`providerMetadata.lgagent` 里是 `{id, size}`；被话题限制拦截的回复前有一个 `data-topic-blocked` 部件；没有结果的调用是 `input-available`（待答的 Form 也是）；模型的推理是该步开头的 `reasoning` 部件；压缩点是一条 `role: "system"` 的消息，部件是 `data-summary {text}` |
| `GET /sessions/{id}/attachments/{attachment_id}` | 下载原文件 |
| `GET /sessions/{id}/attachments/{attachment_id}/preview` | 内联预览；文本最多 100KB，`X-Preview-Truncated` 说明是否被截断 |
| `GET /sessions/{id}/subagents/{subagent_id}/messages` | 某个 Subagent 的完整过程，同样是 `{"messages": [UIMessage, ...]}`（第一条是给它的任务） |
| `GET /mcp` | `{"servers": [{"name", "personal", "oauth", "status"}]}` |
| `POST /mcp/{name}/authorize` | `{"url": 授权地址或 null}`，null 表示已授权 |
| `POST /mcp/{name}/authorize/complete` `{"callback_url": "..."}` | 手工粘贴回调地址完成授权，204 |
| `DELETE /mcp/{name}/authorize` | 取消进行中的授权，204 |
| `GET /oauth/callback` | 浏览器授权后被重定向到这里，不带用户头 |
| `PUT /knowledge/documents/{name}` | 上传文档，请求体是原始字节，201 返回文档 `{id, name, size, status, stage, progress: {done, total}, error, created_at, updated_at}`（`status` 为 `pending`）；同名更新这份文档（`id` 不变）。400 名字不合法、类型不支持、为空、内容与类型不符、超过每用户 100 份；413 超过上限；409 同名文档正被另一个请求替换；503 未启用（先于 413 判断） |
| `GET /knowledge/documents` | `{"documents": [...]}`，新的在前；入库进度靠轮询它 |
| `POST /knowledge/documents/{id}/retry` | 重新入库一份 `failed` 的文档，返回该文档；不是 `failed` 时 409 |
| `DELETE /knowledge/documents/{id}` | 删除文档（原文件、索引片段、记录），正在入库的先取消，204；别人的或不存在的是 404 |

流的每一帧是 `data: {JSON}`，以 `data: [DONE]` 结束，响应头是 `x-vercel-ai-ui-message-stream: v1`。一个 Run 是一条 assistant 消息，`start.messageId` 是 `a-<这个 Run 的用户消息 id>`；一次模型调用是一个 step（`start-step` / `finish-step`），里面依次是推理（`reasoning-start` / `reasoning-delta {delta}` / `reasoning-end`，模型返回了才有）、文字（`text-start` / `text-delta {delta}` / `text-end`）和工具调用（`tool-input-start`、`tool-input-available {toolCallId, toolName, input, providerMetadata: {lgagent: {kind, server?}}}`），工具跑完后是 `tool-output-available {output}` 或 `tool-output-error {errorText}`。引擎自己的事件走 `data-*` 帧：`data-subagent {subtaskId, title, status: running | completed | failed | stopped, toolCount, lastTool?}`（带 `id` = Subagent id，同 id 整体替换，是 Subagent 当前的进度）、`data-subagent-delta {subtaskId, text}`（`transient`，Subagent 说的话）、`data-subagent-call {subtaskId, callId, name, args, kind, server?}`（`transient`，Subagent 调用了一个工具）、`data-subagent-result {subtaskId, callId, content, status}`（`transient`，那个调用的结果，`status` 是 `success` 或 `error`，用 `callId` 和调用配对）；这三种帧都不进消息，客户端自己按到达顺序累加成 Subagent 的过程、`data-topic-blocked {text}`（用户消息被话题限制拦截，之后是同样内容的文字）、`data-mcp-needs-auth {server}`（`transient`）。最后是 `finish {finishReason}`、`abort`（被中断）或 `error {errorText: 异常类型名}`（话题检查失败时是 `TopicCheckFailed`，客户端应提示重发）。Form 暂停时 `AskForm` 的 `tool-input-available` 之后没有输出，流以 `finish {finishReason: "tool-calls"}` 结束；客户端把答案写进同一个工具部件，用 `form/reply`（或取消用 `form/cancel`）开一条新流，它接着写**同一条** assistant 消息。中断时，每个还没结束的 Subagent 先收到一帧终态 `data-subagent`（`stopped`，自己已经结束的不收）；历史接口没有这个信息，刷新之后看到的是没有结果的 `Task` 调用加 `interrupted: true`，客户端自己推断。

错误：401 缺 `X-User-Id`；400 id、游标、请求体、答案或文件不合法（文件的原因写在 `error` 里）；404 不是你的 Session、不存在的 Session 或附件（响应完全相同，不透露它存在；发消息和创建除外，见下）、没有这个 OAuth 服务；409 Session 正忙、有待答 Form、没有待答 Form、没有可续跑的 Run；413 请求体超过上限（发消息的上限是附件个数 × 单个大小 × 4/3 + 64KB，默认约 33MB；回答 Form、取消 Form、粘贴回调地址这几个小请求只有 64KB；都是不读完就拒绝）。这些都在流开始前返回；流开始后的失败以最后一帧 `error` 到达，HTTP 状态仍是 200。第一个事件产生之前不会发响应头（Run 正在加载 MCP 工具）。

- 客户端断开不会取消 Run，用 `GET events` 接回（重放从 `start` 开始，客户端要把它当作整条消息的替换；接着前面回复往下跑的 Run——Form 回答之后、`resume` 之后——的重放，开头先带上那条回复已有的内容：文字、已发出的调用和它们的结果，这样结果前面总有它的调用）；进程收到 Ctrl+C / SIGTERM 最多 5 秒内退出，进行中的 Run 被取消，之后可以 `resume`。
- OAuth：授权地址里的重定向地址是 `{public-url}/oauth/callback`，`--public-url`（或环境变量 `LG_PUBLIC_URL`）默认 `http://127.0.0.1:<port>`，所以浏览器与服务不在同一台机器时必须设置它。浏览器回来时按 URL 里一次性的 `state` 找到对应的授权并完成，不需要用户头；回调页打不开时，仍可以用 `authorize/complete` 贴地址。改了 `public-url` 之后，已动态注册的旧客户端要手工清理（同 `LG_OAUTH_REDIRECT_URI`）。
- 除了创建和发消息，所有对 Session 的操作（读历史、读 Subagent、`events`、`resume`、回答或取消 Form、`interrupt`、删除）都先看它是不是登记给你的，不是就 404，所以分不出“不存在”和“别人的”。没有登记归属的旧 Session 也是 404（附件下载也一样）。认领它的办法是向它发消息：检查点里记着 `user_id` 的，只有原主发消息才会认领成功；从来没有过归属的，由第一个向它发消息的人认领。
- 发消息允许自选 session id 并隐式创建它，所以自选的 id 可以被探测到是否已被占用（向别人的 id 发消息是 404，向没人用的 id 发消息是 200）。要避开这一点，用 `POST /sessions` 返回的 uuid（猜不到）。
- **工具种类**：流里的 `tool-input-available` 和历史里的工具部件（`callProviderMetadata.lgagent`）都带 `kind`，取值是 `builtin`（内置）、`skill`（`Skill` 工具）、`mcp`（MCP 服务的工具，同时带 `server`，是配置里的服务名，不用从工具名里拆）、`subagent`（`Task`）、`form`（`AskForm`）、`unknown`（模型编造的工具名，Subagent 里对 `Task` 或 `AskForm` 的调用——它没有这两个工具，或这一功能之前存下的旧消息）。种类是调用发生时由 Run 记在对话里的（模型回复的 `additional_kwargs["tool_kinds"]`，工具结果的 `additional_kwargs["tool_kind"]`），所以之后改了 Skill 或 MCP 配置，历史里的种类不变。Subagent 的历史按同样的规则带 `kind`；因进程被杀而被放弃的调用，补上的结果消息带的是那次调用原来的种类。
- 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
- 命令行里不能把 Session 命名为 `serve`。

## Playground（网页）

`playground/` 是一个 React + Vite + TypeScript 的网页，用来看引擎的效果：会话列表、流式对话、工具调用（带种类徽标）、Subagent 的过程、Form、附件、停止与续跑、MCP 服务和授权。它只用上面的 HTTP 接口，不改引擎；聊天由 `@ai-sdk/react` 的 `useChat` 驱动，每个会话一个实例。

```powershell
uv run lgagent serve                  # 终端 1：引擎，默认 http://127.0.0.1:8000（需要 DMXAPI_API_KEY，或 LG_PROVIDER=bedrock 与 AWS 凭证）
cd playground; pnpm install; pnpm dev # 终端 2：网页，http://localhost:5173
```

页面通过 Vite 的代理访问引擎，所以没有跨域要配；引擎不在默认地址时设环境变量 `LGAGENT_URL`。`pnpm test` 跑单元测试，`pnpm typecheck` 做类型检查，`pnpm build` 构建。

- **用户**：左上角的输入框就是请求头 `X-User-Id`（只能含 `A-Za-z0-9_-`），存在浏览器里，默认 `alice`。换成别的用户，会话和 MCP 授权都是各自的。
- **工具种类**：每个工具调用有徽标——内置、Skill、MCP（带服务名）、Subagent、提问、未知。Subagent 的卡片实时显示它的标题、调用了几个工具、最近调用的是哪个，以及它的过程：说的话、每次工具调用和结果，按发生的顺序排列。
- **推理**：模型返回了推理（`delta.reasoning_content`，如 DeepSeek 一类的 OpenAI 兼容服务）时，每一步前面有一个"思考过程"块：流式输出时展开，结束后收起，点开可以再看，刷新后仍在。不回传给模型；Subagent 的推理不显示。
- **压缩**：输入框旁的"压缩"按钮，在 Session 空闲时可点（没有进行中的 Run、没有待答的 Form、没有被中断而未续跑的 Run，且上次压缩之后有新消息）。点了以后，此前的对话被写成一份摘要，压缩点显示"早前的对话已压缩"，点开可看摘要全文，刷新后仍在；对话本身一条不少，只是模型之后只读摘要和新消息。附件的内容也进了摘要，压缩后模型不再有它的原文。没有自动压缩，也不能撤销。
- **停止与续跑**：生成时按钮变成"停止"；Run 被打断（比如引擎重启）后，页面提示"继续"，直接发新消息则放弃它。运行中刷新页面，会重新接上这个 Run（`GET events`），从这个 Run 的开头回放。
- **MCP 授权**：侧栏列出能用的 MCP 服务，需要授权的有"授权"按钮，会开一个新窗口走授权页；授权服务器把浏览器重定向回引擎的 `/oauth/callback`（默认 `http://127.0.0.1:8000`，浏览器必须访问得到，不然给 `lgagent serve` 配 `--public-url`），页面轮询状态自动更新。回不来时，在等待的 3 分钟内把浏览器最后的地址贴进输入框也可以完成。
- **附件**：📎 选文件（图片和文本，最多 5 个、每个 5MB，与引擎默认一致），发出后点标签预览或下载；文件是用请求头取回再显示的，不是直接链接。
- **知识库**：侧栏"知识库"一节：选文件上传（txt、md、pdf、docx，可多选）、列出文档的大小和状态、入库时显示 embedding 进度、失败的可以重试、可以删除。有文档在等待或入库时每 2 秒刷新一次，全部结束后停止。上传的字节进度用 XHR 显示。换用户后是那个用户自己的知识库。服务端既没有配置 `LG_EMBED_MODEL` 也没有配置 Bedrock 知识库时这一节提示"知识库未启用"。
- **拦截**：被话题限制拦截的回复带"已拦截"徽标，实时和刷新后都有；`TopicCheckFailed` 显示为"话题检查失败，请重发"。

不需要模型 key 的演示：`uv run python tests/playground_demo.py --port 8000` 起一个用脚本化模型的引擎，再 `pnpm dev`。在页面里发 `tools`（一次调用内置、Skill、MCP 和不存在的工具）、`subagent`、`form`、`slow`（30 秒，用来试"停止"）、`whoami`（授权 `demo` 之后调用它的 OAuth 工具）、`knowledge`（先在页面里上传文档，再发 `knowledge: ……`，演示模型会用整条消息检索；演示的 embedding 只数 apple、banana、cat 三个词，每批等 3 秒，方便看入库过程），其余消息回显（小写）。关键字出现在消息里（包括附件的内容和文件名）就会触发。含 `weather` 或 `天气` 的消息会被话题限制拦截。

限制：工具结果只显示前 2000 个字符；Subagent 的过程只在 Run 进行时可见（运行中刷新重连会重放），Run 结束后刷新只剩 `Task` 调用的最终结果。
