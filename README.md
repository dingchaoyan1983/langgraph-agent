# langgraph-poc

用 Python LangGraph 重做 bv-agent 的 Agent 引擎：回复消息、向用户提问（Form）、并行启动 Subagent 并收齐结果。术语见 `CONTEXT.md`。

```powershell
uv sync
$env:DMXAPI_API_KEY = "..."
uv run lgagent [session_id]   # 相同 session_id 会接着上次的对话
uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络
```

终端命令：`/watch` 开关 Subagent 过程的实时显示（默认只显示开始与结束）、`/trace <id>` 回看某个 Subagent 的完整过程（id 见 `[task.started <id>]`）、`/resume` 续跑被中断的 Run（会话启动时若有未完成的 Run 会提示；直接发消息则放弃它）、`/exit` 退出。

可选环境变量：`LG_MODEL`（默认 `deepseek-v4.1-flash-1017`）、`LG_BASE_URL`（默认 `https://www.dmxapi.cn/v1`）。
