# TODO

Not started, no plan yet.

- HTTP/SSE transport layer
- OpenCode event mapping
- Idempotency keys for resume
- Session list and metadata


- MCP OAuth（计划 05）：授权在 Run 外进行（`engine.mcp_authorize` / `mcp_complete`），回调 URL 粘贴给 CLI（`/auth <server>`），token 按 (用户, 服务, URL 哈希) 存进 SQLite，Run 里没有 token 的服务跳过并发 `mcp.needs_auth` 事件。写计划前要先验证 `OAuthClientProvider` 能否接进 langchain-mcp-adapters。
- 沙箱执行 Skill 里的脚本
- 空闲回收 MCP 连接（用户很多时）
- Skill 与 MCP 的上传管理接口
