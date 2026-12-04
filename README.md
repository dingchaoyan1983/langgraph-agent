# langgraph-poc

用 Python LangGraph 重做 bv-agent 的 Agent 引擎：回复消息、向用户提问（Form）、并行启动 Subagent 并收齐结果。术语见 `CONTEXT.md`。

```powershell
uv sync
$env:DMXAPI_API_KEY = "..."
uv run lgagent [session_id] [--user <id>]   # 相同 session_id 会接着上次的对话
uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
```

终端命令：`/watch` 开关 Subagent 过程的实时显示（默认只显示开始与结束）、`/trace <id>` 回看某个 Subagent 的完整过程（id 见 `[task.started <id>]`）、`/resume` 续跑被中断的 Run（会话启动时若有未完成的 Run 会提示；直接发消息则放弃它）、`/exit` 退出。

可选环境变量：`LG_MODEL`（默认 `deepseek-v4.1-flash-1017`）、`LG_BASE_URL`（默认 `https://www.dmxapi.cn/v1`）、`LG_MODEL_TIMEOUT`（模型请求超时秒数，默认 60）。

## 引擎事件流（约定）

`Engine.send / reply / cancel / resume / subscribe` 产出 `(mode, chunk)`：

- `("messages", (消息块, meta))`：只有 Agent 的回复 token，`meta["langgraph_node"] == "agent"`。
- `("updates", {节点名: 更新})`：节点完成时的状态更新，工具调用和工具结果在这里；Form 暂停时是 `{"__interrupt__": (...)}`。
- `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。另有 `mcp.needs_auth`（带 `server` 名）：某个 MCP 服务需要用户授权，这个 Run 用不上它的工具。

护栏（`Engine.open` 的参数）：`max_steps`（默认 50）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）、`tool_timeout`（默认 120 秒，单个工具调用的上限，超时得到 `Tool failed: TimeoutError`）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。

## 用户、Skill 与 MCP

引擎按 `user_id` 隔离 MCP 和 Skill，但不核验身份，由调用方负责。所有 `Engine` 方法都要传关键字参数 `user_id`（只能含 `A-Za-z0-9_-`，最长 64 个字符）。Session 在第一次 `send` 时绑定用户，别的用户访问它会得到 `WrongUser`。CLI 用 `--user <id>`，默认 `default`。

`Engine.open(..., root=目录)` 按下面的结构读取（CLI 用环境变量 `LG_ROOT`，默认 `./agent-data`），每次 `send` / `reply` / `cancel` / `resume` 开始前重新读一次，改了文件下一个 Run 就生效。同名时个人优先。

```
agent-data/
  global/mcp.json                       所有用户可见
  global/skills/<name>/SKILL.md
  users/<user_id>/mcp.json              只有该用户可见
  users/<user_id>/skills/<name>/SKILL.md
```

**Skill**：一个目录，必须有 `SKILL.md`，由 YAML frontmatter（`name` 必须等于目录名，`description` 必填）和正文组成，目录里可以放 `references/` 等任意文本文件。模型通过 `Skill` 工具加载：`Skill(name)` 返回正文和其他文件清单，`Skill(name, file="references/x.md")` 读目录内的一个文件。限制：目录名 `[a-z0-9-]{1,64}`，单个文件不超过 64KB 且为 UTF-8，每个 Skill 不超过 500 个文件、2MB，不跟随符号链接。脚本能被读到源码，但不能被执行。不合格的 Skill 会被跳过并记一条 warning。工具描述里每个 Skill 的 `description` 只列前 300 个字符。

**MCP**：`mcp.json` 是 `{服务名: 配置}`，服务名匹配 `[a-z0-9][a-z0-9_-]*`，工具名是 `{服务名}_{工具名}`。

```json
{
  "weather": {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer ..."}},
  "math": {"transport": "stdio", "command": "python", "args": ["math_server.py"], "env": {"A": "1"}}
}
```

- `stdio` 只允许出现在 `global/mcp.json`；个人配置只能是 `streamable_http`，且必须是 `https`、解析到公网地址（`Engine.open(allow_private_urls=True)` 可关掉这个检查，仅用于测试）。
- 个人配置里写 `{"disabled": true}` 可以为自己关掉同名的全局服务。
- 连接在用户第一次有 Run 时建立并保持到引擎关闭；连不上的服务跳过并记 warning，60 秒内不重试。名字不合法（模型 API 要求 `[A-Za-z0-9_-]{1,64}`）或重名的工具被跳过，内置工具优先。
- 工具返回的非文本内容（图片等）只给模型一个 `[image omitted]` 占位。日志不含请求头。
- 升级前创建、没有归属的旧 Session，由第一个向它发消息的用户绑定。

**OAuth**：服务配置里写 `"oauth": true`（只能用于 `streamable_http`），可选 `"scope"`；服务不支持动态注册客户端时，写 `"oauth": {"client_id": "...", "client_secret": "..."}`（`client_secret` 可省略）。授权由用户在 Run 之外完成，见 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md`：

1. `/auth <服务名>`（引擎里是 `mcp_authorize`）打印一个授权地址；用户在浏览器里打开并同意。
2. 浏览器会被重定向到 `LG_OAUTH_REDIRECT_URI`（默认 `http://127.0.0.1:8765/callback`），那里没有服务在监听，页面打不开是正常的。把此时地址栏里的**完整地址**粘贴回来（引擎里是 `mcp_complete`）。
3. 凭据（令牌和注册的客户端）按（用户，服务名，服务 URL）存进引擎的 SQLite，其他用户读不到，重启后仍有效，过期会自动刷新。
4. 没有凭据的服务，Run 里不会去连接，也看不到它的工具；每个这样的 Run 开头会发一条 `mcp.needs_auth` 事件（CLI 会提示 `/auth <服务名>`）。Run 中途凭据失效时，该次工具调用失败（最长等 `tool_timeout`，默认 120 秒）；下一个 Run 开头重连时发现被拒，才清掉凭据并发出 `mcp.needs_auth`。
5. `/mcp` 列出你能用的服务和状态：`connected`、`idle`（凭据在，还没连接）、`needs_auth`、`failed`。
6. 个人服务的每个 HTTP 请求（包括授权服务器的发现、注册、换令牌和重定向）都要满足"https 且公网地址"。

限制：令牌以明文存放在 SQLite 里；没有"撤销授权"，重新授权会覆盖旧凭据；必须能用本地浏览器打开授权地址。
