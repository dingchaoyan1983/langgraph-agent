# 知识库用 LlamaIndex 在进程内自建，不接 RAGFlow 等外部系统

`docs/research/open-source-knowledge-base.md` 推荐用 RAGFlow 做共享知识库。我们改为在引擎进程内用 LlamaIndex 实现个人知识库：文档存在 `users/<user_id>/knowledge/`，Agent 通过内置只读工具检索。理由是它沿用现有的 `user_id` 隔离，不用多部署一套服务，也不必把外部系统的身份和权限映射回本仓库。代价是解析质量（无 OCR、无复杂表格处理）、规模（`SimpleVectorStore` 整个载入内存）和管理界面都要自己承担；需要这些能力时，在检索工具背后换成外部系统，工具的对外形态不变。其中“`SimpleVectorStore` 整个载入内存”这一条已由 ADR 0008 换掉。
