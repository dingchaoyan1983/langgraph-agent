# 压缩追加一条摘要消息，不删除原消息

用户点压缩时，引擎把此前的对话写成摘要，作为一条 `SystemMessage`（`additional_kwargs["summary"]`）追加在 `messages` 末尾，不用 `RemoveMessage` 删旧消息。模型每一步读到的是"最后一条摘要的内容 + 它之后的消息"，页面和历史接口仍然看到完整对话。

## Considered Options

- **删掉旧消息，换成摘要**：检查点小，但用户的对话历史就此少了一截，刷新后页面也少；`Engine.send` 的回滚和续跑重放按消息 id 操作，也都要跟着改。
- **在 State 里另存 `summary` 和"已摘要到哪条"**：不丢历史，但多一个必须与 `messages` 保持一致的字段。摘要放进 `messages`，它的位置就是压缩点，不需要第二个来源。

## Consequences

- 检查点只增不减：压缩省的是模型的上下文，不是存储。
- 摘要是 `SystemMessage`，话题检查的 `_history`、`Engine.anchor`、标题生成都只认 `HumanMessage` 和 `AIMessage`，所以不会把它当成用户或 Agent 的话。
- 压缩点之前的原文，模型不再看到；原消息还在，所以"撤销压缩"以后要做，删掉那条摘要就行。
- 压缩只在 Session 空闲时做：此时每个工具调用都已有结果，压缩点不会把调用和它的结果拆开。
