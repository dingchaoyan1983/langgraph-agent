# TODO

Not started, no plan yet.

- OpenCode event mapping（HTTP 层的事件格式集中在 `src/lgagent/wire.py`，换格式只改它）
- HTTP：中断 Run、`POST /sessions`、Session 列表与删除、附件（已定设计，见 plans/07-decisions.md）
- Idempotency keys for resume
- Session list and metadata
- 沙箱执行 Skill 里的脚本
- 空闲回收 MCP 连接（用户很多时）
- Skill 与 MCP 的上传管理接口
