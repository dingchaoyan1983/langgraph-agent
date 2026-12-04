# MCP OAuth 授权放在 Run 之外

MCP 服务要求 OAuth 时，授权需要用户在浏览器里同意，并把回调带回引擎。我们决定授权是独立于 Run 的动作（`mcp_authorize` / `mcp_complete`），Run 里的 MCP 连接一律不交互：没有凭据的服务直接跳过，并通知用户去授权，而不是像 Form 那样用 `interrupt()` 暂停 Run 等用户授权。

## Considered Options

- **在 Run 里暂停等授权（像 Form）**：用户体验连贯，但要把授权状态放进 Run 的暂停与恢复，Subagent 里的 MCP 调用也得能暂停，而 Subagent 本来就不能向用户提问；授权最长要等 10 分钟，会和 `run_timeout`、`subagent_timeout` 冲突；每个没授权的服务都会让每个 Run 卡住。
- **授权放在 Run 之外（采用）**：Run 的行为简单可预测，与 bv-agent 的 `authorize` / `authorizeComplete` 一致。

## Consequences

- 没有凭据的服务，其工具在该用户的 Run 里不可见；用户要先授权，下一个 Run 才能用。
- Run 中途凭据失效（刷新失败）时，只让该次工具调用返回错误，不暂停 Run，下个 Run 开头再提醒授权。
