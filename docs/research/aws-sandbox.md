# AWS 上的 Agent Sandbox（执行 shell / 承载文件）调研

- 调研日期：2026-12-09（下文所有来源均在该日访问）
- 项目约束：`requires-python = ">=3.12,<3.14"`；`uv.lock` 中 `langgraph` 1.2.25、`langchain-core` 1.9.0（取自 `docs/research/nemo-guardrails.md`，本次未重新核对 `uv.lock`）
- 本次读取的版本（PyPI，来源 S1）：
  - `bedrock-agentcore` 1.30.0（2026-12-01）、`langchain-aws` 1.10.2（2026-12-08）
  - `langchain-agentcore-codeinterpreter` 0.0.7（2026-11-13）、`deepagents` 0.7.46（2026-12-07）
  - `e2b` 2.67.1、`langchain-e2b` 0.0.7、`daytona` 2.9.0、`langchain-daytona` 0.0.9、`modal` 1.7.0、`langchain-modal` 0.0.8
  - `k8s-agent-sandbox` 1.0.13、`langchain-sandbox` 0.0.6（2025-05，已停止维护）、`langgraph` 最新 1.3.0（2026-12-08）
- 凡是没有一手来源支撑的内容，一律标注「未核实」；仅有搜索摘要或二手来源的，标注「二手」。
- 本文只做调研，没有在本仓库或 AWS 账号里运行任何代码，下文代码均为示意。

## 结论摘要

1. **推荐：Amazon Bedrock AgentCore Code Interpreter（自建 interpreter，VPC 模式）+ 每用户一个 EFS access point。**
   - 它是托管的、每个 session 一个独立 microVM 的沙箱，直接支持 `executeCommand`（bash）、文件读写、最长 8 小时的 session（S2、S5、S7）。
   - 能把每个用户的 EFS access point 挂进 session（`filesystemConfigurations`，需要 VPC 模式），这正好对应本项目"每用户一个 workspace 文件夹"的模型（S6）。
   - 有官方 `langchain-agentcore-codeinterpreter` 包，但它是给 Deep Agents 的 `SandboxBackendProtocol` 用的；本项目有自己的图和工具，更合适的做法是只用 boto3 / `bedrock-agentcore` 的 `CodeInterpreter` 客户端，自己写约 100 行胶水（S15、S20）。
2. **文件工具可以不动，只迁移 `run_shell`。** 若工作区放在 EFS，agent 服务器自己挂载同一个 EFS，六个文件工具保持原样；`run_shell` 改为在沙箱里执行，沙箱挂载同一个用户目录。
3. **要盯住的新选项：AWS Lambda MicroVMs（2026-06-22 发布）。** Firecracker、可挂起/恢复、自带镜像、最长 8 小时（S21、S22）。但它只给"一台带 HTTPS 端点的 microVM"，进程执行 API 要自己在镜像里写；LangChain 沙箱集成索引里没有它（S17）。适合以后需要自定义工具链镜像、保留内存状态时再上。
4. **自建（EKS agent-sandbox、E2B 自托管、Fargate）不推荐用于本 PoC。** E2B 官方明确说 Embed 是"单机包，不是部署模式"，生产要走企业版（S37、S38）；Daytona 开源仓库已在 GitHub 上归档（S40）；Modal 官方文档未提供自托管（未核实）。
5. **必须先确认的事：部署区域。** AgentCore 内置工具在包括中国区在内的所有列出的区域可用（S10）；Lambda MicroVMs 的区域列表里没有看到中国区（S21、S29，未核实）。本项目默认模型端点是 `dmxapi.cn`（见 `nemo-guardrails.md`），请确认云服务器所在区域。

## 背景：本项目现在的工具接口

来源：`src/lgagent/workspace.py`、`src/lgagent/catalog.py`、`tests/test_workspace.py`（S44，只读）。

- **多用户 workspace**
  - `Catalog.toolset(user_id)` 每次 run 调用一次 `workspace_tools(root/users/<user_id>/workspace, load_allowlist(root/global/shell.json))`。
  - 文件夹不存在时创建。用户目录名要与磁盘上的真实名字精确一致（防大小写不敏感文件系统的串号）。
- **六个文件工具**（`Workspace` 类，host 路径上的同步实现）
  - `read_file`（按行分页、2000 行 / 64KB / 单行 2000 字符上限）、`write_file`（1MB 上限）、`edit_file`（`old_string` 唯一匹配、`replace_all`、CRLF 处理）、`list_dir`、`glob`、`grep`。
  - 路径规则：相对路径，不允许绝对路径、`..`、冒号、NUL，沿途遇到 symlink / junction 一律拒绝；错误信息不带绝对路径（`_guarded`）。
  - 这些全是对 host 目录的 Python 实现，与沙箱无关。
- **`run_shell`**（仅当 allowlist 非空才注册）
  - `command` 用 `shlex.split` 解析，**不经 shell**（管道、`&&`、`$(...)` 无效）；`argv[0]` 必须在 allowlist 里，或 allowlist 含 `*`。
  - 在 workspace 目录下执行，超时默认且最多 60 秒，超时 / 取消时杀进程树。
  - 环境变量隔离：只保留 `PATH/LANG/LC_ALL/TZ/SYSTEMROOT/COMSPEC/PATHEXT/TEMP/TMP`，`HOME`/`USERPROFILE` 指向 workspace；测试断言 `DMXAPI_API_KEY` 不会传进去。
  - 输出：stdout+stderr 合并，最多 30,000 字符，超出追加 `[output truncated to 30000 characters]`，非零退出码追加 `[exit code N]`，超时追加 `[timed out after Ns and was killed]`。
  - 测试里用真实 `python` 子进程（见 `test_run_shell_*`），不是 mock。
- **迁移时必须保留的外部契约**：工具名、参数模型（`RunShellArgs` 等）、上面这些输出格式与错误文本、`run_shell` 的 allowlist 语义、per-user 隔离。

## 评估维度

每个方案按以下维度写：是否托管、隔离机制、shell 与文件系统、会话与持久化、每用户隔离、出站网络控制、启动与时限、计费、区域、Python SDK 与 LangGraph 集成、风险。

## 方案一：Amazon Bedrock AgentCore Code Interpreter（推荐）

- **是否托管**：是。AWS 托管服务（S2）。
- **隔离机制**：
  - 总览页说"运行在容器化环境中"（S2）；session 管理页说"每个 tool session 运行在专用 microVM 中，独立的 CPU、内存、文件系统；结束时 microVM 终止、内存被清理"（S5）。两处措辞不同，以 S5 的 microVM 描述为准。
  - 每个 session 的硬件上限固定为 2 vCPU / 8 GB，磁盘 10 GB（S8）。
- **shell 与文件系统**：
  - 数据面 `InvokeCodeInterpreter` 的工具名包括 `executeCode`（python/javascript/typescript）、`executeCommand`、`startCommandExecution` / `getTask` / `stopTask`（异步，最长 8 小时）、`writeFiles`、`readFiles`、`removeFiles`、`listFiles`（S7、S8）。
  - `executeCommand` 的示例参数只有 `command`，没有 cwd、env、timeout 参数（S7）。`langchain-aws` 工具包把它描述为"运行在 bash shell 环境"（S19）。**与本项目现在"不经 shell"的 `run_shell` 语义不同**，见迁移要点。
  - 文件：内联上传最大 100 MB；通过终端命令传到 S3 最大 5 GB（S2）。
- **会话与持久化**：
  - session 默认 15 分钟，最长 8 小时；session 结束后数据被清除，TTL 保留策略为 30 天（S5；该 TTL 具体指什么，文档未展开，未核实）。
  - `langchain-agentcore-codeinterpreter` README："session 停止后不能重连，每个 session 是全新的 microVM，结束后文件消失"（S15）。
  - **文档明确：Code Interpreter 不提供托管的 session 存储**（AgentCore Runtime 才有），只支持自带的 S3 Files 和 EFS access point（S6）。
- **每用户隔离**：
  - 一个 interpreter 可以同时开多个 session，各自独立状态（S3）。session 与用户的对应关系由我们的后端维护；本文读到的 Code Interpreter 文档里没有 AgentCore Runtime 那样的 "session pinning"（S12 只对 Runtime V2 描述了 pinning）。按文档推断，持有 `bedrock-agentcore:InvokeCodeInterpreter` 权限且知道 sessionId 的调用方可以访问该 session，因此 sessionId 只能放在服务端。
  - 持久工作区：用 `filesystemConfigurations` 把每用户的 EFS access point 挂到 `/mnt/<name>`。access point 固定 POSIX uid/gid 与根目录；每个 `StartCodeInterpreterSession` 最多 2 个 EFS + 2 个 S3 Files；挂载路径必须是 `/mnt/` 下一级目录；要求 interpreter 为 VPC 模式（S6）。
  - EFS 每个文件系统默认最多 10,000 个 access point，可申请提高（S43）。
- **出站网络控制**：三种网络模式——Sandbox（仅限访问 AWS 服务，文档举例为 S3）、Public（公网）、VPC（接入你的 VPC，可用安全组 / NACL 等控制，且仍可与公网隔离）（S4）。系统自带 interpreter（`aws.codeinterpreter.v1`）是"最严格默认配置"（S4）。
- **冷启动与超时**：
  - 单次同步请求最长 15 分钟、请求/响应各 100 MB；异步命令最长 8 小时（S8）。
  - 冷启动时间：文档没有给数字，未核实。
- **配额**：每账号 1000 个并发 session（可调）；`StartCodeInterpreterSession` 与 `InvokeCodeInterpreter` 都是 **30 TPS / 账号**（可调）（S8）。每次工具调用都是一次 `InvokeCodeInterpreter`，多用户并发时要关注这个数。
- **计费**：按实际消耗，CPU $0.0895 / vCPU-小时，内存 $0.00945 / GB-小时；I/O 等待期间的 CPU 不计费；按秒计、最少 1 秒；内存最低按 128 MB 计；数据传输另按 EC2 标准费率（S9）。官方示例：每月 3 万次执行 ≈ $109（S9）。价格页没有标明价格对应的区域，未核实。
- **区域**：内置工具（含 Code Interpreter）在 S10 表中所有列出的区域为 ✓，包括中国（北京、宁夏）和 GovCloud；官方 LangChain 文档示例用 `us-west-2`（S15）。
- **Python SDK 与 LangGraph 集成**：
  - `bedrock-agentcore` 1.30.0 提供 `bedrock_agentcore.tools.code_interpreter_client.CodeInterpreter`（`start/stop/invoke/execute_command/upload_files/download_files`，S20）。它的 `start()` 目前只接受 `identifier`、`name`、`session_timeout_seconds`，**没有 `filesystemConfigurations` 参数**（S20，main 分支源码）。要挂 EFS，需要直接调 boto3 的 `start_code_interpreter_session(filesystemConfigurations=...)`（API 本身支持，S6）。
  - `langchain-aws` 1.10.2：`langchain_aws.tools.create_code_interpreter_toolkit(region=...)` 返回一组 LangChain `BaseTool`：`execute_code`、`execute_command`、`read_files`、`list_files`、`delete_files`、`write_files`、`upload_file`、`install_packages`、`start_command_execution`、`get_task`、`stop_task`。session 按 `config["configurable"]["thread_id"]` 在进程内字典里懒创建（S19）。这套工具名和参数与本项目现有契约不同，且 session 是按会话（thread）而不是按用户，所以不适合直接替换。
  - `langchain-agentcore-codeinterpreter` 0.0.7：`AgentCoreSandbox.create(region=..., session_timeout_seconds=..., identifier=...)`，实现 Deep Agents 的 `SandboxBackendProtocol`；`execute(cmd, timeout=...)` 通过沙箱内 GNU `timeout` 实现，超时退出码 124；另有 `upload_files` / `download_files`（S15、S18）。依赖 `deepagents>=0.5.6`（S1）。
- **风险与限制**：
  - 文档里看不到"自带镜像"的选项；创建 interpreter 的可配项是网络、执行角色、文件系统（S4）。需要 `git`、`node` 等工具时只能运行时安装（要出站网络）或放在 EFS 上，具体预装内容见 AWS 的 pre-installed libraries 页（本次未读，未核实）。
  - session 不可重连、不可跨 8 小时；进程状态与挂载外的文件随 session 消失，因此持久数据必须在挂载上。
  - 自建 interpreter 若配了执行角色，沙箱内的代码可以用该角色的权限访问 AWS（S3 文档示例，S4、S6）；最小权限或不配角色。
  - 30 TPS 的账号级调用上限（S8）。

## 方案二：AgentCore Runtime（含 `InvokeAgentRuntimeCommand`）与 Browser

- **AgentCore Runtime**：把整个 agent 作为容器 / 代码部署到 Runtime，每个 session 一个 microVM（V1/V2）；2026-03 起支持 `InvokeAgentRuntimeCommand`，在**同一个容器、同一个文件系统与环境**里执行 shell 命令，一次性 bash 进程，超时 1–3600 秒，命令最大 64 KB，响应最大 100 MB，限速 25 TPS（S11、S8、S14）。
- **与"沙箱"目的的关系**：命令跑在 agent 自己的 microVM 里，能看到 agent 的环境变量和凭据（S11 原话：命令可访问容器文件系统及你配置的任何凭据或密钥）。这是"agent in sandbox"模式，不是"把不可信代码隔离到 agent 之外"。
- **持久化**：microVM runtime 的托管 session storage（**预览版**）每 session 1 GB，停止后可恢复，14 天无调用或 runtime 版本更新时被清空；也可挂 EFS / S3 Files / S3 bucket（S13、S8）。
- **会话隔离**：V2 microVM runtime 有 session pinning（按 JWT `sub` 或 SigV4 的 user-id 头把 session 绑定到用户）；V1 和 Instances 没有（S12）。
- **计费**：microVM v2 ARM $0.1276/vCPU-小时、$0.0169/GB-小时；Instances 为 EC2 费用加 12% 管理费（S9）。
- **结论**：要采用就得把 `Engine`、HTTP 服务、SQLite checkpoint 等整个应用搬进 Runtime，改动面远大于"换一个 `run_shell` 后端"，且不满足"agent 与不可信命令分离"。**不推荐用于本 PoC。**
- **AgentCore Browser**：浏览器自动化沙箱，每 session 1 vCPU / 4 GB（S8），与 shell 执行无关，本文不展开。

## 方案三：AWS Lambda MicroVMs（新，值得跟进）

- **是什么**：2026-06-22 发布的 Lambda 新计算原语，为"运行用户 / AI 生成代码"设计（S21）。
- **是否托管**：是。
- **隔离机制**：Firecracker microVM，每个会话独占一个，无共享内核（S21、S22）。
- **shell 与文件系统**：
  - 没有内置的"执行命令"API。模型是：你用 Dockerfile + 代码包（上传 S3）构建 **MicroVM image**，Lambda 运行 Dockerfile、启动你的应用、对内存和磁盘做 Firecracker 快照；`run-microvm` 从快照恢复，得到一个专属 HTTPS 端点；客户端用 `create-microvm-auth-token` 生成的 JWE token 访问，支持 HTTP/2、WebSocket、gRPC、SSE（S21、S23、S24）。
  - 所以"执行命令、读写文件"的服务要**自己在镜像里实现**（AWS 的 OpenAI / Claude / Cursor 集成示例都是这个模式，S30）。
  - 另有 `SHELL_INGRESS` 连接器可以拿到 shell，但官方说明"只用于开发和排障，不要用在生产 MicroVM 上"（S24）。
  - 支持 `additionalOsCapabilities: ["ALL"]` 以便挂载文件系统等（S26）。
- **会话与持久化**：运行中保留内存、磁盘、进程；可挂起 / 恢复（自动或 API），挂起期间不收计算费、只收快照存储费；**总时长（含挂起）最长 8 小时**（S23、S28）。8 小时之后状态不保留，长期数据仍须放外部存储。
- **每用户隔离**：每个 MicroVM 有独立端点，**不存在跨 MicroVM 的负载均衡**；用户与 MicroVM 的映射自己维护（二手：dev.to 上 AWS Builders 的社区文章用 DynamoDB 存"用户→MicroVM"映射，未读原文全文）。lifecycle hook 路径和应用共用端口时，持有 token 的调用方可以触达 hook，官方建议把 hook 放在独立端口（S23）。
- **出站网络控制**：默认有公网出站；可用 VPC egress connector 把出站路由进你的 VPC，再由安全组 / NACL / NAT 控制；也可用服务托管的 Elastic IP（S24）。是否有"完全无出站"的内置连接器，本次未找到一手证据，未核实。
- **规格与时限**：基线 0.5–8 GB 内存（vCPU 为 1/2），峰值最多 4 倍，磁盘 10–128 GB（S26）；博客称单个 MicroVM 最多 16 vCPU / 32 GB / 32 GB 磁盘（S21，与 S26 的表在磁盘上限上不一致，以 S26 为准或自行核对）。启动 "near-instant"，无具体数字，未核实。
- **配额**：`RunMicrovm` 5 TPS，`SuspendMicrovm` 2 TPS；默认全账号内存 800 GB（部分区域 2048 GB）（S28）。
- **计费**（US East N. Virginia，ARM，S27）：vCPU $0.0000276944/秒（≈$0.0997/小时），内存 $0.0000036667/GB-秒（≈$0.0132/GB-小时）；快照写 $0.0038/GB、读 $0.00155/GB、存储 $0.08/GB-月；镜像存储最少保留 1 周。
- **区域**：首发 us-east-1/2、us-west-2、eu-west-1、ap-northeast-1，ARM64（S21）；2026-11 起支持 x86（S29，搜索摘要）；2026-11-20 公告扩展到共 21 个区域（S29，搜索摘要）。**未见中国区**（未核实）。
- **Python SDK 与 LangGraph 集成**：boto3 服务名 `lambda-microvms`（S23）。LangChain 沙箱集成索引里没有它（S17）；AWS 文档给的集成对象是 Claude Managed Agents、Cursor Cloud Agents、OpenAI Agents API、GitHub workflows（S30）。**本项目需要自己写：镜像（含执行服务）+ launcher + 会话映射 + 工具封装。**
- **风险**：发布仅半年；总时长 8 小时；无现成的 shell / 文件 API；与 AgentCore 相比运维面更大。

## 方案四：Lambda Event Functions、Lambda Managed Instances、Fargate/ECS、EKS

### Lambda Event Functions（传统 Lambda）

- Firecracker microVM 隔离（S31 对比表）；单次最长 30 分钟，`/tmp` 512 MB–10 GB，请求 / 响应 6 MB，无状态、无会话（S28）。
- 要跑 shell，需自己写一个 handler 去 `subprocess`，没有会话、没有文件系统持久；另有按租户隔离的 "tenant isolation mode"（S27；上线时间未核实），仍是事件函数模型。
- **不适合**多轮交互式 agent 工作区；已被 Lambda MicroVMs 在这类场景上取代（S21）。

### Lambda Managed Instances

- 文档明确：**用 EC2 Nitro 上的容器隔离，而不是 Firecracker；capacity provider 才是安全边界**；只支持 Lambda Event Functions；EC2 费用加 15% 管理费（S31、S27）。
- 不能把它当"每个用户一个不可信代码沙箱"来用。**不适合。**

### Fargate / ECS

- 每个 task 独占隔离的虚拟环境，不与其他 task 共享网卡、临时存储、CPU、内存；不支持特权容器，Linux capability 受限，没有宿主机访问（S32）。
- 执行命令的官方途径是 **ECS Exec**（走 SSM Session Manager）：以 root 运行、空闲 20 分钟超时、只能对新 task 开启、容器根文件系统不能只读（S33）。
- 没有现成的"一次调用开一个沙箱并执行命令"的 API：要自己 `RunTask`、等待就绪（时长未核实）、管理生命周期。出站用安全组 / NACL 控制（S32）。
- 隔离技术（是否 Firecracker）：S32 只写"隔离的虚拟环境"，未核实。

### EKS + `agent-sandbox`（Kubernetes SIG Apps）

- `Sandbox` CRD + 控制器；`SandboxTemplate` / `SandboxClaim` / `SandboxWarmPool`（预热池）；通过 `RuntimeClass` 把低层隔离交给 gVisor 或 Kata；Python SDK `k8s-agent-sandbox`；最新发布 v1.0.13（2026-12-03）（S34）。
- Kata 需要 KVM。EC2 现在支持在 C7i/M7i/R7i、C8i/M8i/R8i 等非 metal 实例上用嵌套虚拟化（S35），但在 EKS 上落地 Kata / gVisor 的具体做法、稳定性，本次没有找到 AWS 一手文档，未核实。
- LangChain 索引里有社区的 `KubernetesSandbox`（`langchain-kubernetes`，GitLab 仓库），属第三方（S17）。
- 运维成本最高：集群、节点镜像、RuntimeClass、预热池、网络策略、存储（EFS CSI）都要自己做。**PoC 阶段不推荐。**

## 方案五：第三方 / 开源，可在 AWS 上用或自托管

### E2B

- **形态**：托管云（E2B Cloud）和开源运行时 `e2b-dev/runtime`（Apache-2.0；原 `e2b-dev/infra` 仓库已改名，S36）。
- **隔离**：每个沙箱一个 Firecracker microVM，独立 cgroup 与网络命名空间，每沙箱 nftables 出站防火墙，支持域名 allow/deny（S36）。
- **shell 与文件**：`sandbox.commands.run(...)`、文件系统、PTY、端口转发（S36）。
- **持久化**：暂停 / 恢复；E2B 官方文档摘要称持续运行上限 Pro 24 小时、Hobby 1 小时，暂停会重置运行窗口，暂停的沙箱默认长期保留，除非设置保留期；暂停约 4 秒 / GiB 内存，恢复约 1 秒（S39，来自搜索摘要，`docs.e2b.dev` 对本次抓取返回 403，原文页面未能直接读取）。
- **出站控制**：`allow_internet_access=False` 等价于 `deny_out=["0.0.0.0/0"]`；支持 `allow_out`（含域名）、`deny_out`（仅 IP / CIDR）（S39，搜索摘要）。
- **计费**：按秒、按分配的 vCPU 与内存，暂停和已终止的沙箱不计算力费（S39，搜索摘要）。Pro 档位费用与按 vCPU 秒单价只在二手文章里看到（$150/月、$0.000014/vCPU-秒），未核实。
- **自托管到 AWS**：
  - `Embed` 提供 Terraform for AWS：创建一台 Ubuntu 24.04、开启嵌套虚拟化的实例（默认 `m8i.xlarge`）、1 个实例的 Auto Scaling 组、Elastic IP、S3 桶；**x86-64 only**；约 3 分钟 `/health` 可用、约 4 分钟可建第一个沙箱（S38）。
  - 限制（S38 原文）：没有持久数据卷，实例被替换后模板丢失；仅公网子网；Graviton 不行（除 metal）。
  - 官方定位："Embed 是单机，by design"；要扩展到生产需联系 E2B 企业版（Bring Your Own Cloud 由 E2B 运营，S37）。
- **集成**：`e2b` 2.67.1、`langchain-e2b` 0.0.7（`E2BSandbox(sandbox=...)`，同样是 Deep Agents backend，依赖 `deepagents>=0.6.0,<0.8`）（S1、S16）。指向自托管只需设置 `E2B_API_URL`、`E2B_SANDBOX_URL`、`E2B_API_KEY`（S38）。
- **风险**：自托管只有单节点；生产需要企业合同；E2B Cloud 的托管区域本次未核实。

### Daytona

- **形态**：托管服务；官方文档摘要称沙箱默认隔离，出站可 `network_block_all`、`domain_allow_list`、`network_allow_list`（S40）。具体隔离技术（microVM / 容器）官方摘要没写，未核实；二手文章称"专用内核、有状态快照"。
- **自托管**：GitHub API 显示 `daytonaio/daytona` 仓库 **archived=true，最后推送 2026-07-24**（S40）。二手文章称"开放仓库已于 2026 年 6 月归档，自托管成为死路"。**不建议依赖。**
- **集成**：`daytona` 2.9.0、`langchain-daytona` 0.0.9（`DaytonaSandbox`，Deep Agents backend）（S1、S16）。`daytona-sdk` 已标记为弃用别名（S1）。
- **计费**：$0.0504/vCPU-小时仅见于二手文章，未核实。

### Modal Sandboxes

- **形态**：托管。官方文档：沙箱运行为 gVisor 容器或硬件虚拟化 microVM；`sb.exec(...)`；默认最长 5 分钟，可配到 24 小时；`idle_timeout`；挂 Volume；Filesystem Snapshots（S41）。
- **出站控制**：`block_network`、CIDR allowlist 只在二手文章里看到，Modal 官方页本次读到的部分没有该节，未核实。
- **自托管 / 是否部署在 AWS**：官方文档未提及，未核实。
- **集成**：`modal` 1.7.0、`langchain-modal` 0.0.8（`ModalSandbox`，Deep Agents backend）（S1、S16）。
- **计费**：$0.00003942/核心-秒仅见于二手文章，未核实。

### LangChain 官方侧的集成情况

- **Deep Agents 沙箱后端**：`BaseSandbox` 只要求实现 `execute()`，其余文件操作（`ls/read/write/edit/glob/grep`）由基类在沙箱里拼脚本并通过 `execute()` 完成；另有 `upload_files` / `download_files` 走各家原生文件 API。LangChain 官方沙箱集成索引（访问日）列了 30 多个提供方，其中官方点名的有 AgentCore、Daytona、Modal、E2B、Runloop、Vercel、LangSmith、Databricks 等（S16、S17）。
- **Deep Agents 的生命周期建议**：线程级（thread-scoped，默认）或助手级（assistant-scoped）一个沙箱；沙箱不防"上下文注入"和"网络外泄"，需要自己限出站、管密钥（S16）。
- **LangSmith Sandboxes**：LangChain 自己的托管沙箱（S16）；托管在哪个云、能否放进你的 AWS，本次未核实。
- **`langchain-sandbox`（Pyodide + Deno）**：README 顶部写明**不再维护、不推荐生产使用**；仅 Python、无文件访问（S42）。**排除。**
- **`langchain-aws[tools]`**：见方案一。

## 对比表

“适配度”指对本项目（保持 `run_shell` + 文件工具契约、每用户 workspace、部署在 AWS）。价格取自各自官方页，区域可能不同，只作量级参考。

| 方案 | 托管 | 隔离 | 任意 shell + 文件系统 | 持久化 / 每用户 | 出站控制 | 时限 | 计费 | LangGraph / LangChain 集成 | 适配度 |
|---|---|---|---|---|---|---|---|---|---|
| AgentCore Code Interpreter | 是 | microVM（S5） | 是，`executeCommand`(bash) + 文件 API；不能自带镜像（未见选项） | session 内持久；跨 session 靠 EFS / S3 Files access point，每用户一个 | Sandbox / Public / VPC 三档 | session ≤8h；同步请求 ≤15min | 按活跃 CPU/内存，$0.0895/vCPU-h | 官方 `langchain-aws[tools]`、`langchain-agentcore-codeinterpreter`；本项目建议直接 boto3 | **高（推荐）** |
| AgentCore Runtime + `InvokeAgentRuntimeCommand` | 是 | microVM | 是，但与 agent 同容器同凭据 | session storage 预览版 1GB；V2 有 session pinning | 取决于 runtime 网络配置 | 命令 ≤1h | $0.1276/vCPU-h 起 | 需把整个应用搬进 Runtime | 低 |
| Lambda MicroVMs | 是 | Firecracker | 需自己在镜像里实现执行 / 文件服务 | 可挂起恢复，总时长 ≤8h；每用户一个 MicroVM，映射自管 | 默认公网；VPC egress connector | ≤8h | 约 $0.0997/vCPU-h + 快照费 | 无现成集成，全部自写 | 中（待成熟 / 需要自定义镜像时） |
| Lambda Event Functions | 是 | Firecracker | 需写 handler 调 subprocess | 无状态 | VPC / 安全组 | ≤30min | 请求 + 时长 | 无 | 低 |
| Lambda Managed Instances | 是（跑在你的 EC2） | 容器（Nitro 上） | 仅事件函数 | — | VPC | — | EC2 + 15% | 无 | 不适用 |
| Fargate / ECS (+ECS Exec) | 半托管 | 每 task 隔离环境 | ECS Exec（root、空闲 20 分钟） | 需 EFS，自管生命周期 | 安全组 / NACL | 自管 | Fargate 计费 | 无，自写 | 低 |
| EKS + agent-sandbox | 自建 | gVisor / Kata | 是 | PVC / EFS CSI，自管 | NetworkPolicy 等 | 自管 | 集群 + 节点 | `k8s-agent-sandbox` SDK；社区 `langchain-kubernetes` | 低（运维重） |
| E2B Cloud | 是 | Firecracker | 是 | 暂停 / 恢复，保留期可配 | allow / deny 列表，含域名 | Pro 24h / Hobby 1h（摘要） | 按秒，Pro 含月费（二手） | `langchain-e2b`（Deep Agents backend） | 中（数据出 AWS，托管区域未核实） |
| E2B Embed on AWS | 自托管单机 | Firecracker | 是 | 单机、无持久卷 | 同 E2B | — | 一台 `m8i` 等嵌套虚拟化实例 | `langchain-e2b` | 低（官方说不是生产模式） |
| Daytona | 是（开源仓库已归档） | 未核实 | 是 | 快照 / 归档 | `network_block_all` 等 | — | 二手 | `langchain-daytona` | 低 |
| Modal Sandboxes | 是 | gVisor 或 microVM | 是 | 快照、Volume | 见上（未核实） | ≤24h | 按秒（二手） | `langchain-modal` | 中低（数据出 AWS） |
| `langchain-sandbox`（Pyodide） | 本地 | WASM | 仅 Python，无文件 | — | Deno 权限 | — | 免费 | 已停止维护 | 排除 |

## 推荐方案与迁移要点

### 推荐架构

- **工作区放在 EFS（或 S3 Files）上**，每用户一个 access point：根目录 `/users/<user_id>/workspace`，固定 uid/gid（S6）。
- **agent 服务器**（EC2 / ECS / EKS 任一）挂载同一个 EFS：现有六个文件工具与 `Workspace` 类保持原样，仅把 `Workspace.folder` 指向挂载路径。
- **`run_shell`**：改为调用 AgentCore Code Interpreter。每个用户一个长期存在的 session（带该用户 access point 的挂载）；session 过期就按需重建，工作区数据在 EFS 上不丢。
- **interpreter**：自建（`CreateCodeInterpreter`），VPC 模式，安全组只放需要的出站，执行角色最小权限或不配（S4、S6）。

### 需要改的代码（示意，未运行）

1. 在 `workspace.py` 抽出一个很小的执行接口，例如 `async def run(argv, cwd, timeout) -> (text, exit_code, timed_out)`；现有 `asyncio.create_subprocess_exec` 实现作为 `LocalExecutor`（本地开发与现有测试继续用），新增 `AgentCoreExecutor`。`Workspace.run_shell` 里保留：`shlex.split`、allowlist 校验、`SHELL_TIMEOUT`、`MAX_OUTPUT_CHARS`、`[exit code N]` 与 `[timed out ...]` 文案。
2. `AgentCoreExecutor` 的命令构造：`argv` 用 `shlex.join(argv)` 重新拼成一条字符串，并拼上 `cd <挂载路径> && env -i PATH=... HOME=<挂载路径> timeout <秒> <命令>`；`executeCommand` 只有 `command` 一个参数（S7），cwd、环境变量隔离和超时都得写进命令里。GNU `timeout` 超时退出码 124，对应原来的 `[timed out after Ns and was killed]`（S15）。
3. 输出截断：返回值可达 100 MB（S8），本地再截 30,000 字符；想省带宽可以在命令里加 `| head -c`，但会改变退出码语义，需要权衡。
4. 会话映射：`user_id -> (interpreter_id, session_id)`，放进程内字典或 DynamoDB；session 按需创建（`sessionTimeoutSeconds` ≤ 28800），失效（过期 / 报 session 不存在）时重建；`Catalog` 关闭时调用 `StopCodeInterpreterSession`，避免继续计费（S3）。
5. 挂载 EFS：直接用 boto3 `start_code_interpreter_session(codeInterpreterIdentifier=..., sessionTimeoutSeconds=..., filesystemConfigurations=[{"efsConfiguration": {...}}])`，因为 `bedrock-agentcore` SDK 的 `start()` 不暴露该参数（S20，main 分支）；拿到 `sessionId` 后可构造 `CodeInterpreter` 并设置其 `identifier` / `session_id` 属性来复用客户端方法（属性 setter 见 S20，复用方式未验证）。
6. 并发与限流：对 `InvokeCodeInterpreter` 30 TPS / 账号做退避重试（S8）。
7. 测试：现有 `test_workspace.py` 用真实子进程，这部分继续针对 `LocalExecutor`；`AgentCoreExecutor` 用假客户端（与项目"FakeModel、测试不联网"的做法一致）。
8. IAM：agent 服务角色需要 `bedrock-agentcore:StartCodeInterpreterSession`、`InvokeCodeInterpreter`、`StopCodeInterpreterSession`、`GetCodeInterpreterSession` 等（S3 的策略示例）；EFS 的 `ClientMount` / `ClientWrite` 是**授予 interpreter 执行角色**的，且要带 `AccessPointArn` 条件（S6）。一个 interpreter 执行角色如果要挂多个用户的 access point，权限就是这些 access point 的并集——这对"强隔离"是个问题，见下面风险。

### 风险与未决问题

- **每用户隔离的强度取决于 IAM 设计。** 若所有用户共用一个 interpreter 执行角色，该角色需要能挂载所有用户的 access point；每个 session 只挂自己的那一个，但角色权限本身是并集。更严的做法是每个用户（或每组用户）一个 interpreter + 一个只允许自己 access point 的角色；`CreateCodeInterpreter` 的配额是 1000 个 / 账号、5 TPS（S8）。是否有更好的做法，本次未核实。
- **语义差异。** `executeCommand` 经 bash，管道、`&&` 在沙箱里会生效；现在的工具描述写明"没有 shell"。可以保留 allowlist 与 `shlex` 校验再用 `shlex.join` 重拼来保持原语义；是否放宽，需要产品上决定。沙箱内用户也不再需要 `ENV_KEPT` 之类的宿主环境白名单，但**agent 服务器的密钥本来就不在沙箱里**，这是迁移带来的实质安全收益。
- **预装工具与自定义镜像。** 需要 `git`、`node` 以外的工具时没有自带镜像可用（S4），要看 pre-installed libraries 页（未读）。这是转向 Lambda MicroVMs 的主要理由。
- **冷启动延迟。** AgentCore 与 Lambda MicroVMs 官方都没有给出具体数字（未核实），上线前要自己测。
- **区域。** 见结论第 5 点。
- **数据面一致性。** 文件工具（agent 服务器直接读 EFS）与沙箱内进程同时写同一目录时，EFS 为 close-to-open 一致性（S13 描述 EFS 语义），一般够用，但并发写同一文件要自己避免。
- **成本。** 每个用户的 session 保持存活就持续有内存计费（CPU 只在活跃时计费，S9）；按空闲超时回收是合理的默认。

### 什么时候改选别的

- **需要自定义工具链、需要保留内存 / 进程状态、需要挂起恢复** → Lambda MicroVMs（自己实现执行服务，参考 AWS 的 OpenAI Agents / Claude Managed Agents 集成示例，S30）。
- **必须数据不出 VPC 且要 E2B 的开发者体验** → 联系 E2B 企业版（BYOC），不要用 Embed 当生产（S37、S38）。
- **已有成熟 K8s 平台和运维团队** → EKS + agent-sandbox。

## 来源列表

访问日期均为 2026-12-09。

- **S1 PyPI 元数据**：`https://pypi.org/pypi/<包名>/json`，包名包括 `bedrock-agentcore`、`langchain-aws`、`langchain-agentcore-codeinterpreter`、`deepagents`、`langgraph`、`e2b`、`langchain-e2b`、`daytona`、`daytona-sdk`、`langchain-daytona`、`modal`、`langchain-modal`、`k8s-agent-sandbox`、`langchain-sandbox`。用于版本、上传时间、`requires_python`、依赖。
- **S2 AgentCore Code Interpreter 总览**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-tool.html`。
- **S3 资源与 session 管理（含 IAM 策略）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-resource-session-management.html`。
- **S4 资源管理（System ARN、网络模式）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-resource-management.html`。
- **S5 Session 管理（超时、持久性、microVM 隔离、30 天 TTL）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-session-characteristics.html`。
- **S6 文件系统配置（EFS / S3 Files access point）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-filesystem-configurations.html`。
- **S7 API 示例（`executeCode` / `executeCommand` / 文件工具）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-api-reference-examples.html`。
- **S8 AgentCore 配额**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html`（Code Interpreter、Runtime、Browser 各节）。
- **S9 AgentCore 定价**：`https://aws.amazon.com/bedrock/agentcore/pricing/`。
- **S10 AgentCore 支持区域**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html`。
- **S11 Runtime 执行 shell 命令**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-execute-command.html`。
- **S12 Runtime session 与 session pinning**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-sessions.html`。
- **S13 Runtime 文件系统配置（session storage 预览、EFS、S3）**：`https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-persistent-filesystems.html`。
- **S14 What's New：Runtime 支持 shell 命令执行**：`https://aws.amazon.com/about-aws/whats-new/2026/03/bedrock-agentcore-runtime-shell-command/`（仅见搜索摘要）。
- **S15 `langchain-agentcore-codeinterpreter` README**：`https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/agentcore-codeinterpreter/README.md`。
- **S16 Deep Agents 沙箱文档**：`https://docs.langchain.com/oss/python/deepagents/sandboxes`（`.md` 版本）。
- **S17 LangChain 沙箱集成索引**：`https://docs.langchain.com/oss/python/integrations/sandboxes`（`.md` 版本）。
- **S18 AgentCoreSandbox 集成页**：`https://docs.langchain.com/oss/python/integrations/sandboxes/aws`（`.md` 版本）。
- **S19 `langchain-aws` 源码**：`https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/aws/langchain_aws/tools/code_interpreter_toolkit.py`（main 分支，版本对应 1.10.2 附近，未逐一核对）。
- **S20 `bedrock-agentcore` SDK 源码**：`https://raw.githubusercontent.com/aws/bedrock-agentcore-sdk-python/main/src/bedrock_agentcore/tools/code_interpreter_client.py`（main 分支）。
- **S21 AWS 新闻博客：Lambda MicroVMs 发布（2026-06-22）**：`https://aws.amazon.com/blogs/aws/run-isolated-sandboxes-with-full-lifecycle-control-aws-lambda-introduces-microvms/`。
- **S22 Lambda MicroVMs 开发者指南总览**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms.html`。
- **S23 运行与使用 MicroVM**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms-launching.html`。
- **S24 MicroVM 网络**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms-networking.html`。
- **S25 MicroVM 安全与权限**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms-security.html`。
- **S26 MicroVM 镜像（规格、架构、OS capabilities）**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms-images.html`。
- **S27 Lambda 定价（含 MicroVMs、Managed Instances、tenant isolation）**：`https://aws.amazon.com/lambda/pricing/`。
- **S28 Lambda 配额（含 Lambda MicroVMs 节）**：`https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html`。
- **S29 What's New：Lambda MicroVMs 新增 7 个区域（2026-11）；x86 支持（2026-11-11）**：`https://aws.amazon.com/about-aws/whats-new/2026/11/aws-lambda-microvms-7-regions/`（仅见搜索摘要）；x86 与 CMK 公告仅在 `https://aws-news.com/` 的关联条目标题中看到，未读正文。
- **S30 Lambda MicroVMs 集成页**：`https://docs.aws.amazon.com/lambda/latest/dg/microvms-integrations.html`（另参考 OpenAI Agents API 集成页与 AWS Compute Blog "Running self-hosted AI agent sandboxes with AWS Lambda MicroVMs"，仅见搜索摘要）。
- **S31 Lambda Managed Instances**：`https://docs.aws.amazon.com/lambda/latest/dg/lambda-managed-instances.html`。
- **S32 Fargate 安全注意事项**：`https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-security-considerations.html`。
- **S33 ECS Exec**：`https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-exec.html`。
- **S34 kubernetes-sigs/agent-sandbox**：`https://raw.githubusercontent.com/kubernetes-sigs/agent-sandbox/main/README.md`；发布号取自 GitHub API `https://api.github.com/repos/kubernetes-sigs/agent-sandbox/releases/latest`。
- **S35 EC2 嵌套虚拟化**：`https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/amazon-ec2-nested-virtualization.html`、`https://aws.amazon.com/about-aws/whats-new/2026/02/amazon-ec2-nested-virtualization-on-virtual/`（搜索摘要）。
- **S36 E2B Runtime README**：`https://raw.githubusercontent.com/e2b-dev/runtime/main/README.md`（`e2b-dev/infra` 现在指向该仓库，GitHub API 返回 `full_name: e2b-dev/runtime`）。
- **S37 E2B Embed README**：`https://raw.githubusercontent.com/e2b-dev/runtime/main/embed/README.md`。
- **S38 E2B Embed on AWS（Terraform）**：`https://raw.githubusercontent.com/e2b-dev/runtime/main/embed/terraform/aws/README.md`。
- **S39 E2B 官方文档（仅搜索摘要，`docs.e2b.dev` 抓取返回 403）**：`https://docs.e2b.dev/sandbox`、`https://docs.e2b.dev/sandbox/persistence`、`https://docs.e2b.dev/network/internet-access`、`https://docs.e2b.dev/faq/sandbox-lifetime`、`https://docs.e2b.dev/billing`。
- **S40 Daytona**：隔离与出站控制：`https://www.daytona.io/docs/en/isolation/`（搜索摘要）；仓库状态：GitHub API `https://api.github.com/repos/daytonaio/daytona`（`archived: true`，`pushed_at: 2026-07-24`）。二手：`https://logicstar.ai/software-factory`。
- **S41 Modal Sandboxes 指南**：`https://modal.com/docs/guide/sandboxes`。
- **S42 `langchain-sandbox` README**：`https://raw.githubusercontent.com/langchain-ai/langchain-sandbox/main/README.md`。
- **S43 EFS 配额（access point 每文件系统 10,000，可调）**：`https://docs.aws.amazon.com/efs/latest/ug/limits.html`。
- **S44 项目文件（只读）**：`src/lgagent/workspace.py`、`src/lgagent/catalog.py`、`tests/test_workspace.py`、`docs/research/nemo-guardrails.md`。

## 未核实事项汇总

- AgentCore Code Interpreter 与 Lambda MicroVMs 的冷启动 / 首次命令延迟。
- Code Interpreter session 页面里"30 天 TTL 保留策略"的具体含义；预装库清单；`executeCommand` 是否支持 cwd / env / timeout 的隐含参数（文档示例只有 `command`）。
- 自建 interpreter 执行角色对"每用户强隔离"的最佳实践（一个角色挂多个 access point 的并集权限问题）。
- `bedrock-agentcore` SDK `CodeInterpreter` 复用 boto3 创建的 session 的可行性（只读了源码里的属性 setter，没运行）。
- Lambda MicroVMs：是否有"无出站"的内置连接器；中国区可用性；与 EFS 挂载配合的可行性；博客与镜像文档里磁盘上限的差异。
- Fargate 的底层隔离技术（Firecracker 与否）与 task 启动时延；EKS 上 gVisor / Kata 的 AWS 一手做法。
- E2B Cloud 的托管区域、各档定价与限额（`docs.e2b.dev` 抓取 403，仅有搜索摘要）；Daytona、Modal 的价格与 Modal 的出站控制、自托管。
- LangSmith Sandboxes 的托管位置、能否在你的 AWS 内使用。
- `deepagents` 0.7.46 要求 `langchain-core>=1.9.1`，而 `nemo-guardrails.md` 记录的 `uv.lock` 为 1.9.0；若引入 `deepagents` 或 `langchain-agentcore-codeinterpreter`，需要重新解析依赖（本次未做）。
