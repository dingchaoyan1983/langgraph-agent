# Amazon Bedrock Knowledge Bases（"AWS knowledge base"）调研

- 调研日期：2026-12-22（下文所有来源均在该日访问；AWS 文档和定价页持续更新，数字以访问当日为准）
- 范围：Amazon Bedrock Knowledge Bases 本身（数据源 → 解析/分块 → 嵌入 → 向量库 → 检索），以及它能否替换或补充本仓库已有的进程内 LlamaIndex + LanceDB 知识库（见 `docs/adr/0006-in-process-llamaindex-knowledge-base.md`、`docs/adr/0008-knowledge-base-ingestion-pipeline-on-lancedb.md`）。AgentCore Runtime / Gateway / Memory 见 `docs/research/agentcore-integration.md`；Bedrock 模型推理见 `docs/research/bedrock-model-integration.md`。
- 来源规则：只用一手来源（docs.aws.amazon.com、AWS API 参考、boto3 文档、aws.amazon.com 定价页）。LangChain 集成部分的来源是 LangChain 官方文档和 `langchain-ai/langchain-aws` 源码，**不是 AWS 自有**，已逐处标明。每条结论后附 URL。
- 标注约定同其他调研：没有一手来源的写「未核实」；我自己的判断写「推断」。本文只做调研：没有调用任何 AWS 接口，没有改动项目代码；第 7、9、14 节的代码是示意，**未运行**。

## 结论摘要

1. **Bedrock Knowledge Bases 现在有两种形态：** 自管型（customer-managed，你选并运维向量库）和 **Managed**（Bedrock 自己管存储、索引、检索，默认自带嵌入和重排模型）。AWS 文档在多个页面顶部写"推荐 Managed"（[kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html)、[s3-data-source-connector](https://docs.aws.amazon.com/bedrock/latest/userguide/s3-data-source-connector.html)）。Managed 在控制台里挂在 "Amazon Bedrock AgentCore > Built-in tools > Knowledge Base" 下（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。
2. **检索接口是 `bedrock-agent-runtime` 的 `Retrieve`**（返回片段数组），不带生成；`RetrieveAndGenerate` 额外调模型并带引用，但**不能用于 Managed 知识库**（[API_agent-runtime_RetrieveAndGenerate](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html)）。本仓库只需要 `Retrieve`：现有 `KnowledgeSearch` 工具自己拿片段给 Agent 用（`src/lgagent/knowledge.py` L428–450）。
3. **入库不是实时的：** 数据源要 `StartIngestionJob` 同步（增量），自管型同一知识库同一时刻只允许 1 个同步任务；Custom 数据源可用 `IngestKnowledgeBaseDocuments` 直接入库（一次最多 25 个文档，6 MB）（[kb-data-source-sync-ingest](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html)、[General Reference 配额](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）。
4. **成本结构：** Managed 按"索引存储 + 检索次数"计价，解析、嵌入、重排默认含在内；自管型的成本来自向量库本身 + 嵌入/解析/语义分块所调用的模型（[定价页](https://aws.amazon.com/bedrock/pricing/)）。具体数字见第 13 节。
5. **和本仓库的关系：** 能换，但不是白送。ADR 0006 已预留"在检索工具背后换成外部系统，工具对外形态不变"。收益是 OCR/表格/图表解析、混合检索 + 重排、多实例；代价是入库延迟、每用户隔离要自己设计、新增 AWS 依赖和运维面。结论与待决问题见"Fit for this repo"。

## 1. 它是什么，架构

- **自管型（customer-managed）流水线：** 数据源 → 解析（默认解析器 / Bedrock Data Automation / 基础模型）→ 分块 → 嵌入模型 → 写入你选的向量库的向量索引；查询时用同一个嵌入模型把问题转成向量，在索引里找相近块，（可选）再交给生成模型（[kb-how-it-works](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-it-works.html)、[kb-how-data](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-data.html)）。
- **Managed 流水线：** 你只提供数据源，Bedrock 管入库管线、数据存储（嵌入、文本、元数据、原始文件）、检索优化；默认用服务托管的嵌入和重排模型，也可以在创建时换自己的嵌入模型、查询时换自己的重排模型（[kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html)）。
- 两种形态的对比（摘自官方表）：

| 项 | Managed | 自管型 | 来源 |
|---|---|---|---|
| 检索 | 混合（关键词 + 语义）+ 智能体检索 | 自选检索策略 | [kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html) |
| 数据存储 | Bedrock 全托管，自动扩缩 | 自己选、自己开、自己扩 | 同上 |
| 嵌入模型 | 内置（无额外费用）或任一 1024 维 float32 的 Bedrock 嵌入模型 | 任选 Bedrock 嵌入模型 | 同上 |
| 重排 | 内置托管重排（无额外费用）或自选 | 自选 | 同上 |
| 解析 | 内置多模态解析 | 默认 / BDA / 基础模型 | 同上 |
| 分块 | 默认或固定大小（控制台另有"不分块"） | 默认/固定/层级/语义/不分块 | 同上、[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)、[kb-chunking](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html) |
| 对向量库的直接访问 | 无 | 有 | [kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html) |
| `RetrieveAndGenerate` | 不支持 | 支持 | [RetrieveAndGenerate](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html) |
| AgentCore Gateway 作为 MCP 工具 | 支持 | 不支持 | [kb-gateway-target](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-gateway-target.html) |

- 另有**结构化数据**形态（Redshift / Glue Data Catalog，自然语言转 SQL，不做向量化）（[kb-how-data](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-data.html)），与本仓库的文档知识库无关，本文不展开。
- 知识库类型在 API 里是 `type`：Managed 为 `MANAGED`（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）；自管型在 langchain-aws 源码里称 "VECTOR-type"（[bedrock.py](https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/aws/langchain_aws/retrievers/bedrock.py)，非 AWS 自有）。

## 2. 数据源与文件类型

**自管型支持的非结构化数据源：** Amazon S3、Confluence、Custom、Google Drive、OneDrive、SharePoint、Web Crawler（[kb-how-data](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-data.html)）。S3 目前只支持通用型（General Purpose）桶，桶必须与知识库同区域（[s3-data-source-connector](https://docs.aws.amazon.com/bedrock/latest/userguide/s3-data-source-connector.html)）。

**Managed 支持的连接器：** S3、Box、Confluence Cloud / Data Center、Dropbox、SharePoint Online、Google Drive、OneDrive、Salesforce、ServiceNow、Zendesk、Web Crawler、Custom（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。同一组文档里的对比表写"7 个原生连接器"（[kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html)），与此处列表不一致，以创建页的列表为准（推断：对比表是旧口径）。

**文件格式（自管型 S3 / Custom）：** `.txt`、`.md`、`.html`（UTF-8）、`.doc/.docx`、`.csv`、`.xls/.xlsx`、`.pdf`；单文件上限 50 MB；多模态图片 JPEG/PNG 单张 ≤3.75 MB（[knowledge-base-ds](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-ds.html)）。本仓库当前允许 txt/md/pdf/docx（`knowledge.py` `check()`，L74–97），都在这个范围内。

**Managed 的文件格式：** 创建页只列出了"高级索引"才处理的模态（图片 `.png .jpg .jpeg .jpe .tif .tiff .gif .bmp .webp .svg .jp2 .heic`，以及嵌在 `.pdf .docx .ppt .pptx` 里的视觉内容；音频 `.mp3 .wav .m4a .flac .ogg`；视频 `.mp4 .mov .m4v`），默认只索引"常见文档里的文本"（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。文本类文档的完整格式清单：**未核实**（Managed 页面引用的是自管型的 "Supported document formats" 页，见 [kb-managed-sync](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-sync.html)）。

**解析选项（自管型）：** 默认解析器只提取文本（`.txt .md .html .doc/.docx .xls/.xlsx .pdf`），不收费；含图表/表格/图片的文档建议用 Bedrock Data Automation（按页收费）或基础模型（Claude / Nova / Llama 4 视觉模型，按 token 收费）。选了 BDA 或基础模型后，**所有 PDF 都走它，即使只有文本**（[kb-advanced-parsing](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-advanced-parsing.html)、[knowledge-base-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-supported.html)）。BDA 解析器在文档里标注为仅 US West (Oregon) 且为预览（同上）。这正对应 ADR 0006 里"无 OCR、无复杂表格处理"的缺口。

**元数据：** S3 数据源里每个文件旁放 `<文件名.扩展名>.metadata.json`，≤10 KB；`includeForEmbedding: true` 时键值对会拼到块文本前面一起嵌入，但不出现在返回文本里（[s3-data-source-connector](https://docs.aws.amazon.com/bedrock/latest/userguide/s3-data-source-connector.html)）。

## 3. 分块策略

| 策略 | 说明 | 来源 |
|---|---|---|
| 默认 | 约 300 token，尊重句子边界 | [kb-chunking](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html) |
| 固定大小 | 配置每块最大 token 和重叠百分比 | 同上 |
| 不分块 | 每个文档一块；选了就没有引用里的页码，也不能按 `x-amz-bedrock-kb-document-page-number` 过滤 | 同上 |
| 层级 | 父/子两级，检索子块、返回时换成父块（所以实际结果数可能少于请求数） | 同上 |
| 语义 | 最大 token、缓冲句数、断点百分位阈值；会调用基础模型，**额外收费** | 同上 |
| 多模态 | Nova 多模态嵌入在嵌入模型层切分（音视频 1–30 秒，默认 5 秒）；BDA 先转成文本再走文本分块 | 同上 |

- 带表格/图表的解析内容：检索可能返回整页文本或整张表（≤10,000 字符时），同上下文的块合并成一条结果（[kb-chunking](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html)）。
- **连接数据源后不能改分块策略**（[s3-data-source-connector](https://docs.aws.amazon.com/bedrock/latest/userguide/s3-data-source-connector.html) 控制台步骤里的 Warning）。
- 可用 Lambda 做自定义转换/分块（[kb-custom-transformation](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-custom-transformation.html)；该页本次未读取，仅引用其他页面对它的链接）。
- 本仓库现状：固定 512 token / 64 重叠（`knowledge.py` L41–42）。Bedrock 自管型的固定大小以"重叠百分比"配置，Managed 只有默认/固定/不分块。

## 4. 嵌入模型

自管型支持（[knowledge-base-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-supported.html)）：

| 模型 | 模型 ID | 向量类型 | 维度 |
|---|---|---|---|
| Titan Embeddings G1 - Text | `amazon.titan-embed-text-v1` | float | 1536 |
| Titan Text Embeddings V2 | `amazon.titan-embed-text-v2:0` | float、binary | 256 / 512 / 1024 |
| Cohere Embed English v3 | `cohere.embed-english-v3` | float、binary | 1024 |
| Cohere Embed Multilingual v3 | `cohere.embed-multilingual-v3` | float、binary | 1024 |
| 多模态：Titan Multimodal G1、Cohere Embed v3（多模态）、Nova Multimodal Embeddings | — | — | 1024 |

- 各模型的单区域支持列表见同页；Titan V2 区域最多，Titan G1 仅 4 个区域（同页）。
- 二进制向量只有 OpenSearch Serverless 和 OpenSearch Managed Cluster 支持（[knowledge-base-setup](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-setup.html)）。
- **Managed：** 默认托管嵌入（无需选模型、无需管 Bedrock 限额）；自选时必须是 1024 维 float32：Titan V2、Cohere Embed English v3、Cohere Embed Multilingual v3、Cohere Embed v4、Nova Multimodal Embeddings；多模态可选 TwelveLabs Marengo Embed 3.0（需额外 S3 存储桶）。**创建后不能改嵌入模型类型**；自选嵌入后托管重排不可用（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。
- 本仓库现状：向量按嵌入模型名分目录（`INDEX_PREFIX`），换模型要重建索引（`knowledge.py` L38）；`LG_PROVIDER=bedrock` 时已能通过 `langchain_aws.BedrockEmbeddings` 调 Titan/Cohere/Nova（`models.py` L62–87、L99–115）。Bedrock KB 的嵌入由 KB 自己调，**不复用**仓库的 `LG_EMBED_MODEL`（推断）。

## 5. 向量库与成本影响（自管型）

支持：OpenSearch Serverless、OpenSearch Managed Clusters、Neptune（Analytics，GraphRAG）、Aurora (RDS)、Pinecone、Redis Enterprise Cloud、MongoDB Atlas、Amazon S3 Vectors（[kb-how-data](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-data.html)）。

| 向量库 | 要点（均来自 [knowledge-base-setup](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-setup.html)，除非另注） |
|---|---|
| OpenSearch Serverless | 控制台"快速创建"可自动建；索引需 `faiss` 引擎（`nmslib` 不能做元数据过滤）；支持二进制向量；混合检索、`startsWith` 过滤最完整（[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)） |
| OpenSearch Managed Cluster | 网络必须选公网访问，**不支持 VPC 内的域**；二进制向量需引擎 ≥2.16 |
| S3 Vectors | 文档称"适合低频查询、可降低 RAG 成本"，亚秒级查询；只支持 float 向量；距离度量 Cosine/Euclidean；KB 页写每向量自定义元数据 ≤1 KB、≤35 个键，超限则入库任务抛错；层级分块不推荐；创建索引时要把 `AMAZON_BEDROCK_TEXT`、`AMAZON_BEDROCK_METADATA` 设为非过滤元数据；不支持 `startsWith` / `stringContains` 过滤 |
| Aurora PostgreSQL | 集群必须与知识库同账号；表需 id/embedding/chunks/metadata（可选 custom_metadata JSONB）列；HNSW 索引 + 文本列 GIN 索引（混合检索要）；用元数据过滤时建议开 pgvector ≥0.8.0 的 HNSW 迭代扫描；走 Data API + Secrets Manager |
| Neptune Analytics | 空图 + 向量索引（只能在建图时创建）；维度要与嵌入模型一致 |
| Pinecone / Redis Enterprise Cloud / MongoDB Atlas | 第三方；凭证放 Secrets Manager；MongoDB 的元数据过滤需手工配置向量索引 |

- **混合检索只对 Amazon RDS、OpenSearch Serverless、MongoDB 且含可过滤文本字段的向量库生效**；其他向量库自动退回纯语义（[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)）。这意味着选 S3 Vectors 就没有混合检索（推断：S3 Vectors 不在上述名单里；同页未单独写 S3 Vectors 的搜索类型）。
- **S3 Vectors 元数据上限文档不一致：** KB 页写 1 KB / 35 键；S3 Vectors 自己的限制页写每向量最多 50 个键、ENHANCED 索引元数据最多 100 KB（CLASSIC 40 KB）、可过滤元数据 ENHANCED 40 KB / CLASSIC 2 KB（[s3-vectors-limitations](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-limitations.html)）。哪个对 KB 生效：**未核实**，用之前要实测。同页还给出：每索引最多 20 亿向量、维度 1–4096、QueryVectors top-K ≤10,000。
- **成本影响：** 文档只说明各向量库的接入方式，没有给出向量库本身的价格。OpenSearch Serverless / Aurora / S3 Vectors 的价格**未核实**（本次未读取对应价格页）；S3、RDS 价格入口见 [aws.amazon.com/s3/pricing](https://aws.amazon.com/s3/pricing/)、[aws.amazon.com/rds/pricing](https://aws.amazon.com/rds/pricing/)（两个链接来自 [Bedrock 定价页](https://aws.amazon.com/bedrock/pricing/) 的导航，页面内容未读）。OpenSearch Serverless 的最低容量成本是否存在及其数额：**未核实**，评估前先查官方价格页。

## 6. "Managed" 知识库（文档已有，新）

- **创建：** `CreateKnowledgeBase`，`knowledgeBaseConfiguration.type = "MANAGED"`，`managedKnowledgeBaseConfiguration.embeddingModelType` 取 `MANAGED`（默认）或 `CUSTOM`（要给 `embeddingModelArn` 和 `embeddingModelConfiguration`，维度 1024、float32）；之后 `CreateDataSource`，数据源类型 `MANAGED_KNOWLEDGE_BASE_CONNECTOR`；控制台创建约 2–5 分钟（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。可选 KMS 密钥加密托管向量存储（[kb-managed-prereqs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-prereqs.html)）。
- **检索：** `Retrieve` 的 `retrievalConfiguration` 用 `managedSearchConfiguration`（不是 `vectorSearchConfiguration`）；**始终是混合检索**，没有纯语义选项；默认开托管重排，`rerankingModelType` 可取 `MANAGED` / `CUSTOM` / `NONE`；不支持 `startsWith`、`stringContains` 元数据过滤；保留元数据字段用下划线前缀（如 `_source_uri`、`_data_source_id`）（[kb-test-retrieve](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html)、[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)）。
- **智能体检索：** `AgenticRetrieveStream` 用模型把复杂问题拆成子查询、迭代检索并判断是否足够，返回去重后的片段和 trace 事件（[kb-how-retrieval](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-retrieval.html)）；只适用于 Managed（[langchain 文档](https://docs.langchain.com/oss/python/integrations/retrievers/bedrock)，非 AWS 自有，与 [kb-build-managed](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-build-managed.html) 对比表一致）。
- **同步：** 增量同步；可设定时同步（每日/每周/每月，时间由系统选）；每个知识库并发同步任务 50（[kb-managed-sync](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-sync.html)、[kb-managed-quotas](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-quotas.html)）。
- **文档级访问控制（ACL）：** 数据源开 `aclEnabled` 后，`Retrieve` 带 `userContext.userId`（用户邮箱）过滤；不带 `userContext` 时 ACL 数据源返回 0 条；失败时"宁可不返回"；AWS 明确写这是"ACL 感知过滤，不是授权"，应用必须自己认证用户（[kb-managed-acl](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-acl.html)、[kb-test-retrieve-acl](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve-acl.html)）。S3 / Custom 数据源的 ACL 由你提供的配置文件定义（全局 ACL JSON 或每文档 `.metadata.json` 的 `accessControlList`，`Name` 为邮箱、`Type` 只能是 `USER`），**没有 ACL 的文档不会入库**，且无实时校验（[kb-managed-ds-s3-acl](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html)）。
- **AgentCore Gateway：** 可把 Managed 知识库作为 MCP 目标暴露 `AgenticRetrieveStream` 和 `Retrieve` 两个工具；只支持 IAM 出站认证（`GATEWAY_IAM_ROLE`）（[kb-gateway-target](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-gateway-target.html)）。
- **区域：** us-east-1、us-west-2、eu-west-1、eu-west-2、eu-central-1、ap-northeast-1、ap-south-1、ap-southeast-1、ap-southeast-2、sa-east-1、us-gov-west-1。GovCloud 没有第三方连接器、ACL、托管嵌入/重排/智能体检索（[kb-managed-regions](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-regions.html)）。
- **不支持：** `RetrieveAndGenerate`（改用 `Retrieve` 或 `AgenticRetrieveStream`）（[RetrieveAndGenerate](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html)）。
- **直接入库（2026-12-22 补查，已确认）：** Managed 知识库支持 Custom 数据源，类型为 `MANAGED_KNOWLEDGE_BASE_CONNECTOR`、`connectorParameters.type = "CUSTOM"`，用 `IngestKnowledgeBaseDocuments` 直接入库，不需要同步（[kb-managed-ds-custom](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-custom.html)）。AWS 博客给了同类多用户方案（共用一个 KB + `user_id` 过滤）：内联上限 6 MB，更大的文件经 S3（文本最大 50 MB）；状态依次为 `STARTING` → `PENDING` → `IN_PROGRESS` → `TEXT_INDEXED` → `INDEXED`；实测纯文本 2–3 秒，PDF 5–30 秒可查文本、约 90 秒完成（非 SLA）（[博客](https://aws.amazon.com/blogs/machine-learning/build-multi-tenant-agentic-chat-applications-on-enterprise-data-with-amazon-bedrock-managed-knowledge-base)）。
- **每请求文档数文档不一致：** API 参考和博客写最多 10 个，用户指南写 25 个（[API](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent_IngestKnowledgeBaseDocuments.html)、[kb-direct-ingestion-add](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-direct-ingestion-add.html)）。
- **未核实：** Managed 的单文件大小上限（配额页没列）。

## 7. Retrieve 与 RetrieveAndGenerate（`bedrock-agent-runtime`）

| | `Retrieve` | `RetrieveAndGenerate` |
|---|---|---|
| 做什么 | 只返回最相关的源片段（文本或图片） | `Retrieve` + 调模型生成带引用的回答 |
| 必填 | `knowledgeBaseId`、`retrievalQuery.text` | `input.text`、`retrieveAndGenerateConfiguration`（`type: KNOWLEDGE_BASE`，`knowledgeBaseConfiguration.knowledgeBaseId` + `modelArn`，可为推理配置文件 ARN） |
| 返回 | `retrievalResults[]`：`content`（`text` / `byteContent` / `row` / 音视频）、`documentId`、`location`（`s3Location.uri` 等）、`metadata`、`score`；`nextToken` 分页；`guardrailAction` | `output.text`、`citations[]`（`generatedResponsePart` + `retrievedReferences[]`）、`sessionId`、`guardrailAction` |
| 其他 | `retrievalConfiguration`（结果数、过滤、搜索类型、重排）、`guardrailConfiguration`、`userContext` | 另有 `orchestrationConfiguration`（含查询分解）、`generationConfiguration`（提示词模板、`inferenceConfig`、护栏）、`sessionId`（由服务生成，不能自己指定）；流式用 `RetrieveAndGenerateStream` |
| Managed KB | 支持（`managedSearchConfiguration`） | **不支持** |

来源：[API_agent-runtime_Retrieve](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_Retrieve.html)、[API_agent-runtime_RetrieveAndGenerate](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html)、[kb-test-retrieve](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html)、[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)。默认返回 5 条（[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)）；用户查询最长 1,000 字符（自管型，[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）/ 10,000 字符（Managed，[kb-managed-quotas](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-quotas.html)）。

**文档不一致：** Retrieve API 参考页的"带过滤"示例把 `vectorSearchConfiguration` 写在请求体顶层，而 boto3 文档和用户指南都把它放在 `retrievalConfiguration` 下（[boto3 retrieve](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agent-runtime/client/retrieve.html)）。以 boto3 为准。

最小 boto3 示例（**示意，未运行**；字段以 [boto3 retrieve](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agent-runtime/client/retrieve.html) 为准）：

```python
import boto3

rt = boto3.client("bedrock-agent-runtime", region_name="us-west-2")

# 自管型（VECTOR）知识库
resp = rt.retrieve(
    knowledgeBaseId="KB12345678",
    retrievalQuery={"text": "报销流程是什么？"},
    retrievalConfiguration={
        "vectorSearchConfiguration": {
            "numberOfResults": 5,
            "overrideSearchType": "HYBRID",  # 仅 RDS / OpenSearch Serverless / MongoDB 生效
            "filter": {"equals": {"key": "user_id", "value": "u1"}},
        }
    },
)
for r in resp["retrievalResults"]:
    print(r["score"], r["location"], r["content"].get("text"), r.get("metadata"))

# Managed 知识库：换成 managedSearchConfiguration（始终混合检索，默认托管重排）
resp = rt.retrieve(
    knowledgeBaseId="KB87654321",
    retrievalQuery={"text": "报销流程是什么？"},
    retrievalConfiguration={"managedSearchConfiguration": {"numberOfResults": 5}},
)

# 自管型才能用：检索 + 生成
ans = rt.retrieve_and_generate(
    input={"text": "报销流程是什么？"},
    retrieveAndGenerateConfiguration={
        "type": "KNOWLEDGE_BASE",
        "knowledgeBaseConfiguration": {
            "knowledgeBaseId": "KB12345678",
            "modelArn": "<foundation-model-or-inference-profile-arn>",
        },
    },
)
print(ans["output"]["text"], ans["citations"])
```

## 8. 元数据过滤、混合检索、重排

- **手动过滤：** 运算符 `equals`、`notEquals`、`greaterThan(OrEquals)`、`lessThan(OrEquals)`、`in`、`notIn`、`startsWith`、`stringContains`、`listContains`；用 `andAll` / `orAll` 组合，每组最多 5 项，可嵌套一层；属性类型 string/number/boolean/string list（[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)）。
- **各向量库的过滤限制：** `startsWith` 只有 OpenSearch Serverless 支持；`in` / `notIn` / `stringContains` / `listContains` 在 OpenSearch Serverless 和 Neptune Analytics 上最完整；S3 Vectors 不能用 `startsWith` / `stringContains`；Aurora 建议用单个 JSONB 自定义元数据列 + GIN 索引（[kb-test-config](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html)）。
- **隐式过滤：** 给出元数据 schema 和模型 ARN，由模型根据问题生成过滤条件；仅 Anthropic Claude 模型支持（同上）。
- **混合检索：** 见第 5 节（自管型只在 RDS / OpenSearch Serverless / MongoDB 生效）和第 6 节（Managed 始终混合）。`overrideSearchType` 取 `HYBRID` / `SEMANTIC`，不填则由服务决定。
- **重排：** `Retrieve` / `RetrieveAndGenerate` 里 `rerankingConfiguration` 选 Bedrock 重排模型：Amazon Rerank 1.0（`amazon.rerank-v1:0`，us-east-1 不支持）、Cohere Rerank 3.5（`cohere.rerank-v3-5:0`）；`numberOfRerankedResults` 大于 `numberOfResults` 时以后者为上限（开查询分解例外，最多 5 倍）（[rerank-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/rerank-supported.html)、[kb-test-retrieve](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html)）。
- **护栏（Guardrails）只作用于输入和模型生成的回答，不作用于检索到的片段**（[kb-test-retrieve](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html)）。
- **多用户隔离的可选做法：**（1）每用户一个知识库——自管型每账号每区域只有 100 个，Managed 为 10,000 个（[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)、[kb-managed-quotas](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-quotas.html)）；（2）一个知识库 + 每文档 `user_id` 元数据，服务端在每次 `Retrieve` 里强制加 `equals` 过滤——AWS 没有把这写成多租户方案，只说明所有同步进来的数据对有 `bedrock:Retrieve` 权限的人都可检索（[s3-data-source-connector](https://docs.aws.amazon.com/bedrock/latest/userguide/s3-data-source-connector.html) 的 Important），所以隔离完全靠我们的服务端过滤（推断）；（3）Managed + ACL + `userContext`（见第 6 节，邮箱为身份，AWS 明确不当作授权边界）。

## 9. 入库任务 / 同步 API（`bedrock-agent`）、延迟、限额

- **同步：** `StartIngestionJob`（`knowledgeBaseId` + `dataSourceId`）→ `GetIngestionJob`（`status` 为 `COMPLETE` 表示结束，`statistics` 给出文档成功/失败情况）→ `ListIngestionJobs`；可 `StopIngestionJob`（[kb-data-source-sync-ingest](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html)）。
- **增量语义：** 无变化则跳过；内容或元数据变了则重新解析、分块、嵌入、写入；新文档只处理新文档；删除的文档从向量库移除。只改 `.metadata.json`（且非 CSV、无自定义转换 Lambda）时有"仅元数据"优化，不重新调用嵌入模型（同上）。
- **直接入库：** S3 或 Custom 数据源可用 `IngestKnowledgeBaseDocuments` / `DeleteKnowledgeBaseDocuments` / `GetKnowledgeBaseDocuments` / `ListKnowledgeBaseDocuments`；Custom 数据源可内联文本或 Base64 字节（需同时内联元数据），同一文档标识再次写入即覆盖；S3 数据源只能引用 S3 位置，且直接入库的内容**不会写回 S3**，下次同步可能被覆盖；**不要同时提交 Ingest 和 StartIngestionJob**（[kb-direct-ingestion](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-direct-ingestion.html)、[kb-direct-ingestion-add](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-direct-ingestion-add.html)）。
- **延迟：** 同步结束后，除 Aurora 外的向量库，新数据"可能要几分钟才可查询"（[kb-data-source-sync-ingest](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html)）。文档没有给出同步耗时或 `Retrieve` 延迟的数字（**未核实**，需实测）。
- **自管型限额（Service Quotas 页，均标"不可调整"；[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）：**

| 项 | 值 |
|---|---|
| 每账号每区域知识库数 | 100 |
| 每知识库数据源数 | 5 |
| 每知识库并发同步任务 / 每数据源 / 每账号 | 1 / 1 / 5 |
| `StartIngestionJob` 请求速率 | 0.1 次/秒 |
| 每次同步新增/更新文件数；删除文件数 | 5,000,000；5,000,000 |
| 同步任务总大小 | 100 GB |
| 文本类单文件大小 | 50 MB |
| BDA 解析器 / 基础模型解析器可处理的文件数 | 各 1,000 |
| `IngestKnowledgeBaseDocuments`：每请求文档数 / 总负载 / 请求速率 / 并发 | 25 / 6 MB / 5 次/秒 / 10（与 Delete 合计） |
| `Retrieve` / `RetrieveAndGenerate(Stream)` 速率 | 各 20 次/秒 |
| `Rerank` 速率 | 10 次/秒 |
| 用户查询长度 | 1,000 字符 |

- **Managed 限额（[kb-managed-quotas](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-quotas.html)）：** 每账号每区域 10,000 个知识库（不可调）；每知识库数据源 200（可调）；每知识库并发同步任务 50（不可调）；原始数据存储 10 TB（可调）；`Retrieve` / `AgenticRetrieveStream` 查询 10,000 字符；`Retrieve` 600 次/分钟/知识库（突发 25 次/秒，可调）；`AgenticRetrieveStream` 300 次/分钟/账号（可调）。
- **示意（未运行）：**

```python
import boto3
ag = boto3.client("bedrock-agent", region_name="us-west-2")
job = ag.start_ingestion_job(knowledgeBaseId="KB12345678", dataSourceId="DS12345678")["ingestionJob"]
status = ag.get_ingestion_job(knowledgeBaseId="KB12345678", dataSourceId="DS12345678",
                              ingestionJobId=job["ingestionJobId"])["ingestionJob"]["status"]
```

## 10. IAM 要求

- **调用方（我们的服务）：** `bedrock:Retrieve`，资源写知识库 ARN `arn:aws:bedrock:<region>:<account>:knowledge-base/<kb-id>`；用智能体检索再加 `bedrock:AgenticRetrieveStream`（[langchain 文档](https://docs.langchain.com/oss/python/integrations/retrievers/bedrock)，非 AWS 自有；AWS 页面里 Gateway 目标的前置条件也要求 `bedrock:Retrieve`，见 [kb-gateway-target](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-gateway-target.html)）。`bedrock:RetrieveAndGenerate` 的示例策略资源写 `"*"`；它同时需要的生成模型调用权限：**未核实**（[kb-permissions](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-permissions.html)）。
- **知识库服务角色（自管型）：** 信任 `bedrock.amazonaws.com`，条件用 `aws:SourceAccount` 和 `AWS:SourceArn`（`knowledge-base/*`）；`bedrock:InvokeModel` 到所用嵌入模型；数据源权限（S3：`s3:ListBucket`、`s3:GetObject`，带 `aws:ResourceAccount` 条件）；向量库权限（S3 Vectors：`s3vectors:PutVectors/GetVectors/DeleteVectors/QueryVectors/GetIndex`；OpenSearch Serverless：`aoss:APIAccessAll`；Aurora：`rds:DescribeDBClusters`、`rds-data:ExecuteStatement/BatchExecuteStatement`；第三方：`secretsmanager:GetSecretValue`）；KMS 解密按需（[kb-permissions](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-permissions.html)）。
- **创建知识库的人：** 需要 `iam:PassRole`（条件 `iam:PassedToService = bedrock.amazonaws.com`）；让控制台自动建角色还需要 `iam:CreateRole`、`iam:CreatePolicy`；用 OpenSearch 还要 `aoss:CreateAccessPolicy`、`iam:CreateServiceLinkedRole`（[knowledge-base-prereq](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-prereq.html)、[kb-managed-prereqs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-prereqs.html)）。
- **要当心的权限放大：** `CreateDataSource` / `UpdateDataSource` / `StartIngestionJob` 不传角色，不触发 `PassRole` 检查，同步用知识库已绑定的角色；能管数据源的人可以把该角色能读的任何位置同步进来再用 `Retrieve` 查，而自己无需 S3 权限——AWS 要求把数据源管理动作当作特权动作，角色只授权必要桶/前缀（[kb-permissions](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-permissions.html)）。
- **Managed 用户身份：** 可从 IAM Identity Center / SAML / OIDC 联合身份的增强会话里取邮箱，代替在 `userContext` 里显式传（[kb-managed-acl](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-acl.html)）。

## 11. 区域

- **自管型 API 端点（`bedrock-agent` 与 `bedrock-agent-runtime`）：** us-east-1、us-west-2、ap-southeast-1、ap-southeast-2、ap-northeast-1、ap-northeast-2、ca-central-1、eu-central-1、eu-west-1、eu-west-2、eu-west-3、ap-south-1、sa-east-1（[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）。嵌入模型、重排模型、结构化数据库存储的区域支持各自不同（[knowledge-base-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-supported.html)、[rerank-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/rerank-supported.html)）。
- **Managed：** 11 个区域，见第 6 节（[kb-managed-regions](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-regions.html)）。
- 以上来源没有列出 AWS 中国区；中国区是否提供：**未核实**。
- 使用跨区域推理（生成/解析时用推理配置文件）时，数据可能在区域间共享（[knowledge-base-supported](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base-supported.html)）。

## 12. 观测与加密（简）

- Managed 有入库日志投递（CloudWatch Logs / S3 / Firehose）（[kb-managed-create](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-create.html)）。
- 自管型可用 KMS 加密入库过程中的临时数据、向量库、第三方凭证（[encryption-kb](https://docs.aws.amazon.com/bedrock/latest/userguide/encryption-kb.html)，本次未读该页，只引用其他页面对它的链接）。

## 13. 定价模型

官方定价页：<https://aws.amazon.com/bedrock/pricing/>（"Knowledge Bases" 标签页）。以下数字是 2026-12-22 从该页读取的，**会变，决策前请重读**：

- **Managed：** 索引存储 $5.00 / GB 原始数据 / 月；标准检索（`Retrieve`）$1.00 / 1,000 次；托管解析、托管嵌入、托管重排 $0（自选嵌入或重排模型则另按模型计费）；智能体检索（托管 LLM 规划）$4.00 / 1,000 次，外加底层 `Retrieve` $1.00 / 1,000 次；通过 AgentCore Gateway 调用另有网关调用费，启用可观测性另按 CloudWatch 计费。页面示例：50 GB、10 万次标准检索 ≈ $350/月（[定价页](https://aws.amazon.com/bedrock/pricing/)）。
- **自管型：** 页面上只单列结构化数据检索（每次生成 SQL 请求计费）和重排模型（按"查询"计，一个查询最多含 100 个文档块；页面列出 Cohere Rerank 3.5 为 $2.00 / 1,000 次查询）。其他成本分散在：嵌入模型按 token 计费（见页面 Amazon Titan / Cohere 小节）、BDA 解析按页（页面示例用标准输出 $0.010/页，1,000 页 $10）、基础模型解析按 token、语义分块调用基础模型（[kb-chunking](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html)）、向量库自身费用（第 5 节，未核实）、S3 存储、`RetrieveAndGenerate` 的生成模型 token（[定价页](https://aws.amazon.com/bedrock/pricing/)、[kb-advanced-parsing](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-advanced-parsing.html)）。
- 本仓库现有方案的边际成本：嵌入调用费 + 本机磁盘（LanceDB 嵌入式）（`knowledge.py`，推断）。

## 14. 接入 LangGraph / LangChain Agent

- **`AmazonKnowledgeBasesRetriever`（`langchain-aws`）。** 来源是 LangChain 官方文档 [Bedrock (knowledge bases) integration](https://docs.langchain.com/oss/python/integrations/retrievers/bedrock) 和源码 [`retrievers/bedrock.py`](https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/aws/langchain_aws/retrievers/bedrock.py)；**不是 AWS 文档**。
- 关键事实（均来自上述两个来源）：
  - 参数：`knowledge_base_id`、`retrieval_config`（字典，自管型用 `vectorSearchConfiguration`，Managed 用 `managedSearchConfiguration`，二者不可同时给）、`guardrail_config`、`min_score_confidence`、`region_name` / `credentials_profile_name` 等；底层是 `bedrock-agent-runtime` 的 `retrieve`。
  - 返回 `Document`：`page_content` 是文本（图片返回 base64，`ROW` 类型返回 JSON），`metadata` 带 `location`、`score`、`type`、`source_metadata`（原始元数据）。
  - 默认客户端配置 `connect_timeout=120, read_timeout=120, retries={"max_attempts": 0}`——**botocore 层不重试**。
  - 源码里只实现了同步的 `_get_relevant_documents`，没有 `_aget_…`；异步调用会走 `BaseRetriever` 的默认实现（推断：线程池，与 `bedrock-model-integration.md` 里 `ChatBedrockConverse` 的情况相同）。
  - 智能体检索用独立函数 `agentic_retrieve(...)`（流式 `AgenticRetrieveStream`，只适用 Managed）。
  - 版本要求：Managed 检索和智能体检索需要 `langchain-aws>=1.6.3`（`boto3>=1.43.32`）。本仓库 `pyproject.toml` 已有 `langchain-aws>=1.10.4`、`boto3>=1.44.9`，满足。
- **用法（示意，未运行）：** 本仓库的知识库工具是 `KnowledgeSearch(query) -> str`，按 `user_id` 绑定（`knowledge.py` L446–450）。换成 Bedrock 时，把检索器包成同名同参数的 `StructuredTool`，在工具里把 `user_id` 放进 `filter`（自管型）：

```python
from langchain_aws.retrievers import AmazonKnowledgeBasesRetriever

def retriever_for(user_id: str) -> AmazonKnowledgeBasesRetriever:
    return AmazonKnowledgeBasesRetriever(
        knowledge_base_id="KB12345678",
        region_name="us-west-2",
        retrieval_config={"vectorSearchConfiguration": {
            "numberOfResults": 5,
            "filter": {"equals": {"key": "user_id", "value": user_id}},
        }},
    )

docs = await retriever_for("u1").ainvoke("报销流程是什么？")
```

  Retriever 在 `retrieval_config` 里是整体传给 `retrieve` 的，每用户一个实例即可，不需要改库（推断）。

## 15. 局限

- **同步模型：** 入库是任务制，自管型同一知识库一次只能跑 1 个同步，`StartIngestionJob` 速率 0.1 次/秒，新数据可能几分钟后才可查（第 9 节）。逐个用户上传即时可检索的体验，在 S3 数据源上做不到，只能指望 Custom 数据源直接入库（25 文档/请求）。
- **分块策略连接后不可改**；Managed 的嵌入模型类型创建后不可改，要换必须重建（第 3、4 节）。
- **向量库功能不齐：** 混合检索、`startsWith` / `stringContains` / `in` 过滤因库而异；S3 Vectors 无混合检索（推断）、元数据上限小；OpenSearch Managed 不支持 VPC 内的域；Aurora 必须同账号（第 5、8 节）。
- **`RetrieveAndGenerate` 不能用于 Managed**；多模态知识库（多模态嵌入 + S3 内容桶）也不支持它；图片查询最多一张（[kb-test-retrieve](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve.html)）。
- **护栏不作用于检索片段**（第 8 节）。
- **ACL 不是授权**，Managed 以邮箱为身份，邮箱不一致时静默无结果（[kb-managed-acl](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-acl.html)）。
- **自管型配额全部标"不可调整"，且 `Retrieve` 20 次/秒是账号级**（[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）；Managed 有每知识库 600 次/分钟的限制（可调）。
- **文档有不一致处**（Retrieve 示例位置、Managed 连接器数量、S3 Vectors 元数据上限）；落地前要在真实账号上实测。
- **查询长度上限 1,000 字符（自管型）**，长问题要先压缩（[General Reference](https://docs.aws.amazon.com/general/latest/gr/bedrock.html)）。
- **服务依赖：** 需要 AWS 账号、IAM、区域可用性；本仓库当前知识库完全本地、不依赖外部服务（ADR 0006）。

## Fit for this repo

**现状（读代码得到）：** `Knowledge`（`src/lgagent/knowledge.py`）在进程内用 `IngestionPipeline`（UPSERTS）+ 每用户一个 LanceDB 表，文件在 `users/<user_id>/knowledge/`；只支持 txt/md/pdf/docx，无 OCR；固定 512/64 分块；向量检索（`_unit` 归一化后查询），无混合检索、无重排；对 Agent 暴露只读工具 `KnowledgeSearch(query)`；LanceDB 是嵌入式，一个数据目录只能一个进程服务（类注释 `shortcut:`，L141）。ADR 0006 写明"需要这些能力时，在检索工具背后换成外部系统，工具的对外形态不变"；ADR 0008 写明多实例时换向量数据库服务。

**可能替换/补充的价值：**

| 项 | 现状 | Bedrock KB 能带来的 |
|---|---|---|
| 解析质量 | 无 OCR、无表格/图表 | BDA 或基础模型解析（自管型）/ 托管多模态解析（Managed） |
| 检索质量 | 纯向量 | 混合检索 + Cohere/Amazon 重排；Managed 默认混合 + 托管重排 |
| 规模/多实例 | 单进程、本机磁盘 | 托管存储，多实例共享 |
| 数据源 | 仅用户上传 | SharePoint / Confluence / S3 / Web 等连接器，定时同步 |
| 多模态 | 无 | 图片/音频/视频索引 |

**代价与风险：**

1. **入库延迟与流程：** 现在是"上传 → 进程内即时切分嵌入写入 → 可查"（ADR 0008 的回滚/占位值机制保证一致性）。Bedrock 是"上传到 S3 → 同步任务 → 几分钟后可查"，除非用 Custom 数据源直接入库（Managed 支持，见第 6 节）。需要重写 `add` / `delete` / `retry` 与文档状态（`indexed`）的语义。
2. **每用户隔离要重新设计：** 现在靠 `user_id` 目录天然隔离。Bedrock 下三种做法（第 8 节）：每用户一个 KB（自管型 100 个上限，Managed 10,000）、单 KB + `user_id` 元数据过滤（隔离靠我们服务端，AWS 不当它是安全边界）、Managed ACL（邮箱为身份，AWS 明确说不是授权）。这是最大的设计问题。
3. **新增 AWS 依赖与运维面：** IAM 角色、向量库（自管型）、区域、配额、费用；离线/本地开发体验变差（需要 AWS 凭证或本地替身）。仓库已有 `boto3`、`langchain-aws`，依赖层面几乎零成本（`pyproject.toml` L21–22）。
4. **成本是持续性的：** Managed 的索引存储按 GB·月 + 检索按次，自管型要加向量库常驻成本（第 13 节）；现有方案只有嵌入调用费和磁盘。
5. **嵌入模型与重建：** KB 的嵌入由 KB 自己调，不复用 `LG_EMBED_MODEL`；换模型要重建（Managed 不可改，自管型改嵌入基本等于重建，推断）。
6. **失去对分块的细控：** 现有 512/64 可调；Managed 只有默认/固定/不分块，自管型连接后不能改。
7. **异步：** `AmazonKnowledgeBasesRetriever` 没有原生异步（第 14 节）；本仓库引擎是 asyncio 并发多会话，需用 `asyncio.to_thread` 或直接用 `aioboto3`（推断）；botocore 层不重试，需要自己加。

**倾向（推断，非决策）：**

- **互补而非替换，放在 `KnowledgeSearch` 后面做可切换后端**：默认保持现有 LlamaIndex + LanceDB；当出现"需要 OCR/表格解析""需要多实例共享""需要接企业数据源（SharePoint/Confluence）"任一需求时，再加一个 Bedrock 后端，工具名和参数不变（与 ADR 0006 一致）。
- 若要试，先试 **Managed + Retrieve**（运维最少、含混合检索和重排），并用 `bedrock-model-integration.md` 里已有的 AWS 凭证与区域前提；不要先试 `RetrieveAndGenerate`（本仓库让模型自己组织答案，不需要，且 Managed 不支持）。
- 不建议把 S3 Vectors 作自管型首选：无混合检索（推断）、元数据上限文档不一致、层级分块不推荐。

**待决问题：**

1. 部署区域是哪里？是否包含 AWS 中国区？（第 11 节来源未列出中国区；Managed 的 11 个区域是否够用？）
2. 用户隔离用哪种方案？能接受"服务端过滤而非 AWS 授权边界"吗？是否有用户邮箱可映射到数据源 ACL 的需求？
3. 上传后"多久可查"的 SLA 是多少？是否能接受分钟级？
4. 现有文档量和检索 QPS 是多少？（用来用第 13 节的价格算月费，并与 Managed 的 600 次/分钟/KB 对照）
5. 是否真的需要 OCR/表格解析？现有场景里扫描件、表格 PDF 占比多少？（决定要不要为 BDA/托管解析付费）
6. 是否要让 Bedrock KB 与 AgentCore Gateway（Managed 作 MCP 工具）一起评估？见 `agentcore-integration.md`。
7. 实测项：S3 Vectors 在 KB 下的元数据实际上限；`Retrieve` 与同步的真实延迟；`AmazonKnowledgeBasesRetriever` 在本仓库并发下的表现；中文文档的 Titan V2 / Cohere Multilingual / 托管嵌入的召回对比（嵌入对中文的效果：**未核实**，来源里没有语言评测）。

## 来源列表（均于 2026-12-22 读取）

AWS 官方文档（docs.aws.amazon.com/bedrock/latest/userguide/）：`kb-how-it-works.html`、`kb-how-data.html`、`kb-how-retrieval.html`、`kb-chunking.html`、`kb-advanced-parsing.html`、`knowledge-base-supported.html`、`knowledge-base-ds.html`、`knowledge-base-prereq.html`、`knowledge-base-setup.html`、`s3-data-source-connector.html`、`kb-data-source-sync-ingest.html`、`kb-direct-ingestion.html`、`kb-direct-ingestion-add.html`、`kb-test-retrieve.html`、`kb-test-config.html`、`kb-test-retrieve-acl.html`、`rerank-supported.html`、`kb-permissions.html`、`kb-build-managed.html`、`kb-managed-prereqs.html`、`kb-managed-create.html`、`kb-managed-sync.html`、`kb-managed-acl.html`、`kb-managed-ds-s3-acl.html`、`kb-managed-quotas.html`、`kb-managed-regions.html`、`kb-gateway-target.html`。

AWS API 参考 / SDK：<https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_Retrieve.html>、<https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html>、<https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agent-runtime/client/retrieve.html>（boto3 1.45.6 文档）。

其他 AWS 一手：<https://docs.aws.amazon.com/general/latest/gr/bedrock.html>（端点与配额）、<https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-limitations.html>、<https://aws.amazon.com/bedrock/pricing/>。

LangChain 官方（**非 AWS 自有**）：<https://docs.langchain.com/oss/python/integrations/retrievers/bedrock>、<https://raw.githubusercontent.com/langchain-ai/langchain-aws/main/libs/aws/langchain_aws/retrievers/bedrock.py>（`main` 分支，未固定到版本）。

仓库内：`docs/adr/0006-in-process-llamaindex-knowledge-base.md`、`docs/adr/0008-knowledge-base-ingestion-pipeline-on-lancedb.md`、`src/lgagent/knowledge.py`、`src/lgagent/models.py`、`pyproject.toml`、`docs/research/bedrock-model-integration.md`（格式参考）。

## 未核实 / 未验证事项汇总

- Managed 知识库的文本文档完整格式清单、单文件大小上限。
- OpenSearch Serverless、Aurora、S3 Vectors 的价格与最低成本（本次未读对应价格页）。
- S3 Vectors 在 KB 下元数据限制以哪一页为准（KB 页 1 KB / 35 键 vs S3 Vectors 页 40–100 KB / 50 键）。
- S3 Vectors 是否确实无混合检索（推断，同页未单独说明）。
- 同步耗时、`Retrieve` 延迟（文档只有"几分钟"这类定性描述）。
- `RetrieveAndGenerate` 所需的生成模型调用权限的具体 IAM 写法。
- AWS 中国区是否提供 Bedrock Knowledge Bases。
- 嵌入模型对中文文档的召回质量。
- `AmazonKnowledgeBasesRetriever` 异步行为（源码无异步实现；线程池属推断）；`main` 分支源码可能与已发布的 `langchain-aws` 1.10.4 有差异。
- `kb-custom-transformation`、`encryption-kb` 页面本次未读取，仅引用其他页面对它们的描述。
- 本文所有代码均未运行，也没有访问过真实 AWS 账号。
