# 知识库用 IngestionPipeline 入库，向量库换成 LanceDB

增量新增、更新和删除交给 LlamaIndex 的 `IngestionPipeline`（`UPSERTS`）。它要求向量库自己保存原文，`SimpleVectorStore` 不行，所以换成嵌入式的 LanceDB。入库分两步：先不带任何存储切分并计算向量；成功后再让带 docstore 和向量库的流水线写入这些现成的片段，中间不调用任何服务。原因是 `UPSERTS` 先删旧片段再跑变换，一步跑的话 embedding 一失败，旧版本就没了。写入前记下 LanceDB 表的版本号，并先把该文档的哈希换成占位值存盘；写入出错就回滚到那个版本，进程中断则因为占位值不匹配任何内容，下次会整份重写。

## Considered Options

- **Chroma**：安装体积小得多（Windows 约 218MB 对 709MB），但写入即使放进线程也会卡住事件循环（5000 个片段近 8 秒），同时打开多个库时内存占用高。
- **独立的向量数据库服务**（Qdrant、pgvector、Milvus）：当前单实例部署用不到；要多实例时再换。
- **保留 `SimpleVectorStore`，流水线只做切分和 embedding**：更新、删除仍要自己写，没用上 `IngestionPipeline` 的增量能力。
- **一步跑 `UPSERTS`**：代码更少，但更新失败会丢旧版本。
