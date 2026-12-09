# langgraph-poc

用 Python LangGraph 重做 `~/projects/agent`（bv-agent）里由 OpenCode SDK 承担的 Agent 引擎，验证它能否支撑“发消息、向用户提问、启动 Subagent 并等待结果”三个能力。术语沿用 bv-agent 的 CONTEXT.md。

## 术语

**Agent**：
由 Session 驱动、以对话方式回应用户的助手。本 PoC 中特指顶层 Agent，即直接与用户对话的那一个。
_避免_：机器人、assistant

**Session**：
一个用户与 Agent 之间的一条对话。同一 Session 同时只有一个 Run。
_避免_：chat、线程

**Run**：
一个 Session 里，由一条用户消息触发、到终止为止的整个过程。Run 可能因待答 Form 而暂停，答复后继续同一个 Run。
_避免_：turn、execution

**消息**：
Session 内的一条记录，包括用户消息、Agent 回复与工具调用等。
_避免_：event、log

**Form**：
Agent 在 Run 中向用户发起、需要用户回答才能继续的一组问题。字段类型限于 string、number、integer、boolean、multiselect。只有顶层 Agent 能发起。
_避免_：question（那是创建 Form 的工具名）、popup

**待答 Form**：
已创建、尚未被回答或取消的 Form。Run 因它而暂停，进程重启后仍然有效。

**附件**：
随某条用户消息一起提交的文件（图片或文本类），只属于该消息所在的 Session，随 Session 一起删除。模型每次读到这条消息时才看到文件内容。
_避免_：上传文件、file

**中断**：
用户主动停掉进行中的 Run。留下的状态与进程被杀时相同，可以续跑，或被下一条消息放弃。进行中的 Subagent 随 Run 一起被停掉，引擎对外为每个发一个 `task.stopped` 事件。待答 Form 不算进行中的 Run，用取消它来结束。
_避免_：取消（那是对 Form 说的）、abort

**话题限制**：
管理员配置的一份全局白名单，规定 Agent 只回应哪些话题。每条用户消息交给 Agent 之前，先对照它检查；对所有用户、所有 Session 一视同仁。未配置时不检查。
_避免_：过滤、审核

**拦截**：
用户消息不在话题限制之内时，Agent 不处理它，改回一句拒绝语。这条消息和拒绝回复照常留在 Session 的消息里，拒绝回复带 `blocked` 标记，事件是 `topic.blocked`，Run 正常结束。检查本身出错时不放行，Run 以错误结束，用户可以重发；重发时，没通过检查的那条旧消息会被删掉。
_避免_：中断（那是用户主动停掉 Run）、拒绝请求

**拒绝语**：
被拦截时 Agent 回复的那一句固定的话，默认是一句中文，管理员可以用 `agent-data/global/refusal.md` 改写。
_避免_：拒绝回复（那是 Session 里承载它的那条消息）

**Subagent**：
由 Agent 为完成某项任务而启动的下级 Agent，在隔离的全新上下文中运行，只收到任务描述，不能提问、不能再启动 Subagent。
_避免_：child agent、worker

**任务**：
Agent 交给一个 Subagent 的工作说明，以及 Subagent 返回的结果。Agent 一次可并行派出多个任务，全部完成后收齐结果再继续。
_避免_：job、子会话

**推理**：
模型在给出回答或调用工具之前产生的思考过程，只有会返回它的模型才有。它属于那一条 Agent 回复，随消息一起留在 Session 里，显示给用户看，但不回传给模型，也不算 Agent 对用户说的话。Subagent 的推理不显示。
_避免_：思维链、thinking、CoT

**用户**：
使用 Agent 的人，由调用方以 `user_id` 标识，引擎不核验身份。一个 Session 属于第一次向它发消息的用户，其他用户读不到也操作不了。
_避免_：账号、租户

**工作区**：
每个用户一块只属于自己的文件夹，Agent 读写文件、搜索文件、运行命令都只在其中进行，该用户的所有 Session 共用，不随 Session 删除。所有路径都相对工作区；指向工作区之外的路径被拒绝。
_避免_：沙箱（命令白名单挡不住所有越界，工作区不等于隔离）、项目目录

**命令白名单**：
管理员配置的一份全局命令名单，Agent 只能运行其中的命令，且不经过 shell 解释。未配置或为空时 Agent 不能运行任何命令。对所有用户一视同仁，没有个人白名单。
_避免_：权限、沙箱

**Skill**：
Agent 可按需加载的一组指令包，由 `SKILL.md` 描述，目录里可带参考文件。分**全局 Skill**（所有用户可见）与**个人 Skill**（仅该用户可见）；同名时个人优先。

**MCP Server**：
Agent 可使用其工具的外部服务。分**全局 MCP Server**（管理员配置，所有用户可见）与**个人 MCP Server**（仅该用户可见，只能是远程服务）；同名时个人优先。每个用户对同一个 MCP Server 各有一个连接。用户可自行添加、删除自己的个人 MCP Server，不能改全局的；个人 MCP Server 不得与现有的全局或个人 MCP Server 同名。

**授权**：
用户在 Run 之外同意某个 MCP Server 访问自己的账号，之后该用户的 Run 才能使用它的工具。每个用户对每个 MCP Server 各自授权，全局 MCP Server 也一样。
_避免_：登录、绑定

**凭据**：
授权的结果，只归授权它的用户使用，其他用户读不到。
_避免_：token、密钥
