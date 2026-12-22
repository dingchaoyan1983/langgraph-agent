# 知识库可切换到 Bedrock Managed Knowledge Base，所有用户共用一个 KB

个人知识库增加第二个后端，整个部署二选一：配置了 KB ID 和数据源 ID 就用 Amazon Bedrock Managed Knowledge Base（Custom 数据源，单文档直接写入），否则仍是 LlamaIndex + LanceDB（ADR 0006、0008）。目的是验证可行性和提升解析能力。工具名、参数和 HTTP 接口不变。

所有用户共用一个 KB，隔离靠服务端在每次 `Retrieve` 里强制加 `user_id` 过滤。AWS 不把元数据过滤当授权边界，所以这条边界只和本服务一样强。没有选每用户一个 KB，是因为要在运行时创建和回收 AWS 资源；没有选 Managed 的 ACL，是因为它以邮箱为身份，而引擎只有调用方给的 `user_id`。

更新文档时新版本用新的 ID 写入，完全入库后再删旧版本，因为没有查到同 ID 覆盖失败时会保留旧内容的保证。

## Consequences

- 切换后端不迁移旧文档，要重新放进去。Bedrock 后端入库和删除时会移除该用户的本地索引，避免切回后答出已删除的内容。
- 从 Bedrock 切回本地后删除的文档，在 Bedrock 里仍留有副本。
- Bedrock 后端单文件上限 4 MB：直接写入的内联内容上限是 5,242,880 字节，整个请求另有 6 MB 配额，内容以 base64 传输会膨胀约三分之一。txt 和 md 也按字节发送：按文本发送时汉字被转义，会膨胀一倍。没有用 S3 中转。
- 换数据源后，旧数据源里的内容不会被删除。
