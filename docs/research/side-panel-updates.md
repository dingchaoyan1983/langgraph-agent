# 聊天窗口之外的页面区域如何随 Agent 运行而更新：方案调研

- 调研日期：2026-12-10（下文外部来源均在该日访问）
- 本仓库 commit：`61fee31af789ecb7f0379a55e1a7fe932b341f67`；行号均指该 commit 的工作区文件。
- 前端实际依赖：`ai@6.0.343`、`@ai-sdk/react@3.0.346`（`playground/package.json:13-14`）。AI SDK 源码行号取自 `vercel/ai` 的 tag `ai@6.0.343`，与此一致。
- 本仓库后端协议库：`ai-sdk-stream-python==0.4.1`（`pyproject.toml:15`）。
- 标注：**未能确认** = 没查到一手来源或没有实测；**推断** = 由来源与代码推出，不是原文。本文不含任何代码改动，草图均为伪代码。

## 1. 结论摘要

**推荐：在现有聊天流里复用 `data-*` 部件传"面板更新"，同时把每个面板的最新状态写进服务端存储，并加一个只读快照接口。** 推送负责实时，快照负责刷新页面和 Run 结束后的恢复。这是接入草图 B（第 6 节）。

要点：

1. **只用一个 `data-panel` 部件类型，按 `id` 区分面板。** 用 `{kind, v, rev, payload}` 信封，前端按 `kind` 在注册表里找渲染器。AI SDK 对同 `id` 的非 transient 数据部件做整体替换（`existingUIPart.data = dataChunk.data`，V1 `process-ui-message-stream.ts:1025-1026`），不是合并。
2. **transient 部件不够用。** 它只触发 `onData`，不进 `message.parts`（V1 :1009-1011），本仓库也不会把它写进检查点；Run 结束后刷新就没了。本仓库已有这个限制：Subagent 的过程只在 Run 进行时可见（`docs/adr/0002-ui-message-stream-wire-protocol.md:16`）。
3. **非 transient 的 `data-*` 部件在本仓库同样不会自动持久化。** `history()` 只从检查点里的消息重建部件，只有 `data-topic-blocked` 和 `data-summary` 被显式还原（`src/lgagent/ui_stream.py:206,213-214`）。所以面板状态要自己存。
4. **不会污染模型上下文。** 写入走 LangGraph 的 `custom` 流，不进 `State.messages`；`agent` 节点只从 `state["messages"]` 构造提示（`src/lgagent/graph.py:83-89`）。客户端发回的历史也被服务端忽略（`ui_stream.py:230-253`）。
5. **最小侵入。** 不改 `graph.py` 的图结构与 `State`，不改已存 Session 的消息格式，不改已有测试。新增：一个事件常量、`RunStream.event` 里一个分支、一张表、一个 `GET` 路由、前端一个注册表。
6. **只有在"面板更新与 Run 无关"（后台任务、别的用户改动、定时刷新）时，才需要独立推送通道。** 那时再加按 session 订阅的 SSE，并引入跨实例的发布订阅。

## 2. 现状：本仓库已有机制

| 事实 | 位置 |
|---|---|
| 一个 Run 的帧由 `RunStream` 写出：`feed` 按 LangGraph 的流模式 `messages`/`updates`/`custom`/`history` 分发 | `src/lgagent/ui_stream.py:45-61` |
| `custom` 模式的块必须是带 `"event"` 键的字典，`event()` 里 `chunk["event"]` 直接取值；未知事件名没有 `else`，被静默忽略 | `ui_stream.py:118-140` |
| 已有数据部件：`data-topic-blocked`（持久，历史里还原）、`data-mcp-needs-auth`（transient）、`data-subagent`（非 transient，`id` = 任务 id，整体替换）、`data-subagent-delta/call/result`（transient） | `ui_stream.py:77-78,122,125,127,129,138,140` |
| 部件写入 API：`write_data(name, data, *, id=None, transient=False, collect=None)`，类型为 `data-{name}` | `.venv/Lib/site-packages/ai_sdk_stream_python/context.py:511-525` |
| 节点内发 `custom` 事件用 `get_stream_writer()`；已有用法在 `guard` 与 `task` | `src/lgagent/graph.py:74,102` |
| 引擎以 `stream_mode=["messages","updates","custom"]` 驱动图，并把每块 `run.publish` 进 Run 的缓冲 | `src/lgagent/engine.py:575-584` |
| `_Run.items` 缓冲整个 Run 的所有块，`subscribe`/`follow` 从头重放；`_runs` 是进程内字典，注释已标明只对单进程有效 | `engine.py:94-142,173-174,472-482` |
| `GET /sessions/{id}/events` 给运行中的 Run 重放；没有 Run 时返回 204 | `src/lgagent/server.py:176-192,345-348` |
| 历史：`GET /sessions/{id}/messages` 由检查点里的消息经 `history()` 重建；检查点是唯一数据源 | `server.py:301-305`；`ui_stream.py:191-220`；ADR 0002:15 |
| 一个 Run 对应一条 assistant 消息，id 为 `a-<用户消息 id>`；Form 回答后的续流落在同一条 | ADR 0002:13；`server.py:297-299` |
| 前端：`useChat` 在 `Conversation` 里，每开一个 Session 重新创建；`onData` 已处理 `data-subagent-*` 与 `data-mcp-needs-auth` | `playground/src/components/Conversation.tsx:31,44-56` |
| 前端只发最后一条消息；重连走 `/events` | `playground/src/core/transport.ts:38,40` |
| Subagent 快照从 `message.parts` 里按 `id` 取最后一个 | `playground/src/core/transcript.ts:111-113` |
| 本仓库已有"流之外刷新"的先例：Run 结束后重拉会话与 MCP 状态；授权时轮询 | `playground/src/core/chat.ts:161-164,206-212` |
| 工具可带 `metadata`，引擎已用它标记工具种类 | `src/lgagent/tools.py:52-53` |
| 表存储先例：`SessionStore(saver.conn, saver.lock)`，每个存储类有 `setup()` 建表 | `engine.py:205-210`；`src/lgagent/sessions.py:8,65-69` |

## 3. 方案对比

多实例一栏的现状前提：本仓库的 Run 登记在进程内（`engine.py:173-174`），检查点是单个 SQLite（`engine.py:195`）。因此"多副本"在现在就不成立，下表是对将来的设计判断，**没有实测**。

| 方案 | 机制与关键语义 | 优点 | 缺点 | 断线重连 / 刷新恢复 / 多实例 | 适用 |
|---|---|---|---|---|---|
| **(a1) 非 transient 的 `data-*`，带 `id`** | 同 `type`+`id` 的后到部件整体替换前者的 `data`，位置不变；`onData` 对它也会触发（V1 :1014-1031；A1） | 零新通道、零新鉴权；与聊天同序到达；`useChat` 已处理断线重放 | 对账范围只在**一条消息**内（V1 :1014-1024 只查 `state.message.parts`），跨 Run 要自己折叠；不进 LangGraph 检查点，需自存 | 同 `/events`：Run 缓冲重放，重放时客户端在首个 `start` 清空消息（V4 :1031；A4）。Run 结束后只能靠快照。多实例：与聊天同样要粘到持有 `_Run` 的实例 | 面板更新由 Run 内的工具或节点触发 |
| **(a2) transient `data-*`** | 只调 `onData`，不进消息（V1 :1009-1011；A1） | 最轻；不污染消息历史 | 刷新即丢；Run 结束后不可重放 | Run 中刷新可由缓冲重放；Run 后无从恢复 | 进度条、提示、一次性通知 |
| **(b) 独立 SSE，按 session 订阅** | `EventSource` 自动重连并回送 `Last-Event-ID`（WHATWG §9.2.3-9.2.4） | 与 Run 解耦，Run 之外的更新也能推；可用事件 `id` 做续传 | 原生 `EventSource` 构造参数只有 `withCredentials`，**不能设 `X-User-Id`**（WHATWG §9.2.2；本仓库靠该头鉴权，`server.py:199-206`），需改用 `fetch` 流（`useChat` 即如此，`transport.ts:21-23`）或 Cookie；HTTP/1.1 下每浏览器每域名约 6 条 SSE（MDN）；多一套订阅与清理 | 续传需自建事件日志；多实例必须有发布订阅（Redis 等）和共享事件存储。**未能确认**本仓库的部署是否用 HTTP/2 | 后台任务、协作、与 Run 无关的更新 |
| **(b') WebSocket** | 双向 | 同时能上行 | 无背压（MDN）；本场景不需要上行；浏览器 API 不能设自定义头（构造函数只有 URL 与子协议，**未能在 MDN 页面找到原文**，仅凭 API 形态推断）；要自管心跳与重连 | 同 (b)，并且更重 | 不推荐 |
| **(c) 工具结果后重拉 / 轮询** | 前端在 `onFinish` 或工具部件到 `output-available` 后 `GET` 快照；本仓库已有同类做法（`chat.ts:161-164,206-212`） | 最简单；无状态，任意副本都能答；刷新恢复天然成立 | 实时性差；要多出一个读接口；轮询有空耗；"该拉哪个"需要约定 | 天然支持多实例（读共享存储） | 作为 (a1) 的兜底与恢复手段 |
| **(d1) LangGraph `values`/`updates`/`custom` 与 State 通道** | `updates`=各节点的状态增量，`values`=每步后的完整状态，`custom`=`get_stream_writer()` 的任意数据（L1） | 状态进检查点，持久、可 `aget_state` 恢复；Agent 也能读 | 要改 `graph.py` 的 `State`；`RunStream.update` 当前对非 agent 节点直接取 `update["messages"]`（`ui_stream.py:111`），带新键的更新要先改它；`values` 每步全量，体积随状态增长 | 多实例：检查点要换成共享库（现为 SQLite）；其余同 (a1) | 面板状态本身就是 Agent 的工作状态、Agent 要读回来 |
| **(d2) AG-UI `STATE_SNAPSHOT` / `STATE_DELTA`** | 快照整体替换；增量为 RFC 6902 补丁，顺序应用，不一致时可请求新快照；传输不限（SSE 等）（G1、G2、G3） | 语义最完整，直接对应"共享状态"；CopilotKit 的 `useAgent` 就建在它上面（G4） | 这是**另一套事件协议**，不是 UIMessageStream；采用意味着替换线上协议，ADR 0002 刚刚才把协议换成 UIMessageStream | 协议层规定了"快照 + 增量 + 不一致就重拉" | 若将来整体改用 AG-UI 生态 |
| **(d3) assistant-ui / CopilotKit 的生成式 UI** | assistant-ui 有 `Tool UI`、持久的 `Interactables`、LangGraph 节点推送的 `makeAssistantDataUI`；CopilotKit 的 `useAgent` 订阅 agent 状态（G4、G5） | 现成的组件与状态模型 | 要引入整套前端运行时；其细节只读了概览页，**未能确认** | — | 新项目；不适合在现有 playground 上增量加 |
| **(e) 沙箱化 UI 资源** | assistant-ui 页面提到 `MCP Apps`：把 `ui://` 的 MCP UI 资源放进沙箱 iframe 渲染（G5，仅概览） | 隔离不可信 UI | 复杂；**未能确认**细节 | — | 确需渲染第三方给的 HTML 时 |

## 4. 数据结构不固定时的定制

**推荐的最小做法：约定一个小信封，面板内容由 `kind` 决定，前端按 `kind` 注册渲染器。**

```jsonc
// SSE 帧（UIMessageStream 的数据部件）
{ "type": "data-panel", "id": "board-1",
  "data": { "kind": "kanban", "v": 1, "rev": 7, "mode": "replace", "payload": { /* 由 kind+v 决定 */ } } }
```

- `id`：面板实例。AI SDK 对账键是 `(type, id)`（V1 :1014-1024），所以全部面板共用一个 `data-panel` 类型，靠 `id` 区分。
- `kind` + `v`：渲染器与 payload 版本。
- `rev`：该面板在 Session 内单调递增的版本号，用于丢弃乱序或重复帧；发现跳号就重拉快照（推断，借鉴 AG-UI"不一致就重拉"，G1）。
- `mode`：先只支持 `replace`。体积大且更新频繁再加 `patch`。

对比各种做法：

| 做法 | 取舍 |
|---|---|
| **通用信封 + 注册表**（推荐） | 后端不必知道有哪些 UI；新增一种面板只在前端注册一项。未注册、版本不识别或校验失败的面板，回退成转义后的 JSON 文本，不丢弃。 |
| **JSON Schema / Zod 校验** | 前后端各校验一次：服务端在写入快照前校验，前端在渲染前校验。AI SDK 的 `dataPartSchemas` 以**部件类型**为键（V1 :981,994），所以只用一个 `data-panel` 类型时它只能校验信封，各 `kind` 的 payload 要在注册表里校验。本仓库后端用 Pydantic，已用 `model_json_schema()` 导出 JSON Schema（`server.py:434`）；前端目前没有直接的 zod 或 ajv 依赖（`playground/package.json:12-19`）。 |
| **工具声明"面板输出 schema"** | 本仓库工具已有 `metadata`（`tools.py:52-53`），可放 `metadata["panel"]={"kind":…,"v":…}`，引擎在工具返回后据此发事件。MCP 等第三方工具无法自己调 `get_stream_writer`，只能靠这种引擎侧的钩子。 |
| **JSON Merge Patch（RFC 7396）** | 简单，但 `null` 表示删除，所以无法把值设为 `null`；数组只能整体替换，不能改其中几项（RFC 7396 第 2 节，`rfc7396.txt` 约 L136-140、L189-193）。适合浅层对象。 |
| **JSON Patch（RFC 6902）** | 能精确改数组元素；补丁数组按顺序应用，有 `test` 操作（RFC 6902，`rfc6902.txt` 约 L176、L366）。AG-UI 用它做 `STATE_DELTA`（G1）。要求客户端与服务端的文档基线严格一致，所以必须配 `rev` 与快照。 |
| **服务端驱动 UI（把组件树交给模型生成）** | AI SDK 的做法是把工具结果映射到**前端预先写好的** React 组件（A5），不是让后端下发组件代码。风险见下。 |

**安全（推断，除注明外）：**

- 面板内容受模型与工具输出影响，等同不可信输入，也可能被提示注入左右。
- **不要允许 payload 指定组件名或 HTML。** `kind` 只能是注册表里的键；渲染文本一律走 React 的默认转义。React 官方明确：`dangerouslySetInnerHTML` 在内容不可信时有 XSS 风险（G6）。
- payload 里的链接、图片地址做协议白名单（只允许 `http`/`https`），拒绝 `javascript:`。
- **限制体积。** AI SDK 文档没有给数据部件的大小上限（**未能确认**）。本仓库有现成风格：请求体大小限制（`server.py:143-155,219`），面板写入也应在服务端设上限。
- 快照接口必须按 Session 归属鉴权：用现有的 `own` 包装，非本人的 Session 一律 404（`server.py:236-246`）。

## 5. 无破坏性接入点

| 候选点 | 位置 | 对现有行为的影响 |
|---|---|---|
| **事件入口：`get_stream_writer()`** 发 `{"event": "panel.update", …}` | 节点里（`graph.py:74,102` 是先例）或工具钩子里 | 不进 `State`，不进检查点，不进模型上下文；`engine.py:575-584` 已订阅 `custom` 并缓冲。未改 `RunStream` 前，未知事件被静默忽略（`ui_stream.py:118-140`），所以后端可先于前端上线 |
| **编码：`RunStream.event` 增一个分支** | `ui_stream.py:118-140` | 只在新事件名出现时才写帧；已有帧序列不变。`test_ui_stream.py` 中的帧序列断言（如 :115）针对既有事件，不受影响 |
| **持久化：在 `Engine._drive` 的 `custom` 分支里先写库再 `run.publish`** | `engine.py:575-584` | 先存后发，保证"快照 ≥ 已推送的流"，客户端拉快照不会比流旧。新表建在现有 SQLite 连接上，沿用 `SessionStore` 的 `setup()` 模式（`engine.py:205-210`） |
| **工具结果钩子：`call_tool`** | `tools.py:86-98`，同一函数也被 Subagent 用（`subagent.py:29`） | 在返回前读 `tool.metadata["panel"]`，有则由图节点发事件。不改 `ToolMessage` 内容 |
| **读接口：`GET /sessions/{id}/panels`** | `server.py:388-411` 的路由表 | 新增路由，不影响旧路由 |
| **前端：`Conversation` 的 `onData`** | `Conversation.tsx:51-56` | 加一个 `data-panel` 分支；面板放在 `Conversation` 的兄弟节点时，用与 `onRunEnded` 相同的回调属性把状态提给父组件（`Conversation.tsx:14-29`） |

**不要碰的点：** `graph.py` 的图结构与 `State`；`ToolMessage.content`（会被喂给模型）；`history()` 里已有的部件还原；`user_message()` 的只读最后一条规则。

**data part 是否进入持久化历史、重载能否恢复、是否喂回模型：**

| 路径 | 进入检查点（持久） | 重载 Session 能恢复 | 喂回模型 |
|---|---|---|---|
| 经 `write_data` 的 transient 部件 | 否 | 否 | 否 |
| 经 `write_data` 的非 transient 部件（带 `id`） | 否（`history()` 只还原两类部件，`ui_stream.py:206,213-214`） | 否，除非自建快照 | 否 |
| 自建快照表（草图 B） | 与检查点无关，另存 | 是（`GET /panels`） | 否 |
| 写进 `ToolMessage.content` | 是 | 要改 `history()` | **是**，占 token |
| 写进 `ToolMessage.artifact` | 是（推断，**未验证**检查点能否序列化任意对象） | 要改 `history()` | LangChain 参考文档称"不打算发给模型"（G7）；本仓库的 `call_tool` 现在手工构造 `ToolMessage`，且以 `tool.ainvoke(call["args"])` 调用（`tools.py:95`），拿不到 `artifact`，要改成传入完整 tool call，**未验证** |
| 放进 `State` 新键（草图 C） | 是 | 是（`aget_state`） | 默认不进提示（`agent` 只读 `messages`）；但 Agent 若被允许读它则会 |

AI SDK 一侧：数据部件默认不会被转成模型消息，`convertToModelMessages` 只有在传了 `convertDataPart` 时才转换，否则丢弃（V2 :157-160,285-290）。且本仓库不使用客户端历史，服务端只读最后一条用户消息（`ui_stream.py:230-253`，`transport.ts:38`），所以这条路径不适用。

重放与接续：`RunStream.carry` 在"接着前面回复往下跑"的 Run 里，只把 `data-topic-blocked` 写回（`ui_stream.py:77-78`），其他数据部件不会被还原。所以面板必须靠快照恢复，不能指望历史里带着。

## 6. 接入草图

### 草图 A：纯 transient 推送（最小，无持久化）

适用：进度、提示一类可丢的更新。

```
工具/节点  writer({"event": "panel.update", "id": "p1", "kind": "progress", "v": 1, "payload": {...}})
  -> engine._drive 原样 publish (engine.py:584)
  -> RunStream.event: write_data("panel", {kind, v, payload}, id=..., transient=True)
  -> 浏览器 onData(part): if part.type == "data-panel": panelStore.set(part.id, part.data)
Run 中刷新: /events 重放缓冲，面板重建；Run 结束后刷新: 面板消失
```

| 文件 | 改动 |
|---|---|
| `src/lgagent/events.py` | 新增常量 `PANEL_UPDATE` |
| `src/lgagent/ui_stream.py` | `event()` 增一个分支，约 3 行 |
| 工具或节点 | 调 `get_stream_writer()` |
| `playground/src/components/Conversation.tsx` | `onData` 增一个分支；加一个面板组件与父级回调 |
| 测试 | 新增一条 `test_ui_stream.py` 风格的帧断言；既有测试不动 |

### 草图 B：信封 + 持久化快照 + 重拉兜底（推荐）

```
工具声明   tool.metadata["panel"] = {"kind": "kanban", "v": 1}          # 或节点直接发事件
call_tool 之后 / 节点内: writer({"event": "panel.update", "id", "kind", "v", "payload"})

Engine._drive (custom 块):
    if chunk.event == PANEL_UPDATE:
        validate(chunk)                               # Pydantic；大小上限；kind 白名单
        rev = await panels.upsert(session_id, id, kind, v, payload)   # 先存
        chunk = {**chunk, "rev": rev}
    await run.publish(("custom", chunk))              # 再发

RunStream.event:  PANEL_UPDATE -> write_data("panel", {kind, v, rev, mode:"replace", payload}, id=chunk["id"])

浏览器:
    打开 Session            -> GET /sessions/{id}/panels      -> panelStore.replaceAll(snapshot)
    onData(data-panel)      -> if data.rev > store[id].rev: store.set(id, data) else 忽略
    发现 rev 跳号 / onFinish -> 重拉快照
    渲染                    -> registry[kind][v].schema.safeParse(payload) 通过则渲染，否则回退为转义 JSON
```

时序（Run 中刷新）：

```
t0 工具 -> panels.upsert(rev=3) -> publish -> 浏览器渲染 rev=3
t1 用户刷新页面
t2 GET /panels -> 得到 rev=3 的快照；/events 重放 Run 缓冲，其中 rev=1..3 帧到达，均 <= 已有 rev，被忽略
t3 工具 -> upsert(rev=4) -> publish -> 渲染 rev=4
```

| 文件 | 改动 |
|---|---|
| `src/lgagent/events.py` | 新常量 |
| `src/lgagent/panels.py`（新） | `PanelStore`：`setup()`、`upsert()`、`list(session_id)`；沿用 `SessionStore` 的 `(conn, lock)` 模式 |
| `src/lgagent/engine.py` | `open()` 建表并传入（`:205-213` 一带）；`_drive` 的 `custom` 分支加存库；加 `panels(session_id, *, user_id)` 方法并走 `_check_user`；删除 Session 时一并删除（`delete_session`，`:375-399`） |
| `src/lgagent/ui_stream.py` | `event()` 增一个分支 |
| `src/lgagent/server.py` | 路由表加一行 `GET /sessions/{session_id}/panels`，用 `own` 包装 |
| `src/lgagent/tools.py` | 可选：`call_tool` 读 `metadata["panel"]`；不用它也可由节点发事件 |
| `playground/src/core/api.ts`、`Conversation.tsx`、新增 `core/panels.ts` 与组件 | 快照读取、`onData` 分支、注册表与渲染 |
| **不改** | `graph.py` 的图与 `State`、`history()`、`user_message()`、已存消息格式 |

多实例：写入走共享库（需把 SQLite 换成共享数据库，本仓库现状不支持）；推送仍然粘到持有 `_Run` 的实例，与聊天相同；刷新恢复只依赖共享库，任意副本可答。

### 草图 C：状态通道（`State` 加 `panels`，Agent 可读写）

适用：面板就是 Agent 的工作状态，Agent 需要读回来（如看板、待办、文档草稿）。

```
graph.py:  class State(MessagesState): user_id: str; panels: Annotated[dict, merge_by_id]
节点:       return {"messages": [...], "panels": {"board-1": {kind, v, payload}}}
引擎:       stream_mode 已含 "updates"；RunStream.update 对带 panels 的更新写 write_data("panel", ..., id=...)
恢复:       engine 新增 panels() = (await graph.aget_state(config)).values.get("panels", {})   # 与 _messages 同写法 (engine.py:279-280)
```

| 文件 | 改动 |
|---|---|
| `src/lgagent/graph.py` | `State` 加字段与 reducer；相关节点返回 `panels` |
| `src/lgagent/ui_stream.py` | `update()` 现在对非 agent、非 guard 节点直接取 `update["messages"]`（`:111`），带新键且无 `messages` 的更新会出错，必须先改；再加面板分支 |
| `src/lgagent/engine.py`、`server.py` | `panels()` 方法与 `GET` 路由 |
| 前端 | 同草图 B |

代价：触及检查点的状态结构。旧检查点缺这个键时的读取行为**未验证**。面板内容随检查点逐步复制，体积增长。Agent 读到面板时，面板内容会进提示、占 token。

## 7. 多实例、断线重连、刷新恢复

| 场景 | (a) 聊天流复用 | (b) 独立 SSE | (c) 重拉 | (d) 状态通道 |
|---|---|---|---|---|
| 刷新页面 | 流里没有，需快照 | 要有事件日志或快照 | 读快照即可 | `aget_state` 即快照 |
| 断线重连（Run 中） | `useChat` 的 `resume` 请求 `/events`，Run 缓冲整体重放；客户端在首个 `start` 清空已收消息（V4 :1031；A4；本仓库 ADR 0002:20） | `Last-Event-ID` 续传（WHATWG §9.2.4），需服务端存事件 | 重拉一次 | 同 (a) |
| 多副本 | AI SDK 的官方做法是 `resumable-stream` + Redis（A4）；本仓库 `_runs` 为进程内（`engine.py:173-174`），要么会话粘性路由，要么上共享存储 | 需发布订阅 | 读共享库，无粘性要求 | 检查点需共享库 |
| 面板更新晚于 Run 结束 | 不可能，没有流 | 可以 | 靠轮询 | 不可能 |

结论：**把"权威状态"放共享库，把推送当加速器**。这样任一方案都可降级成"重拉快照"。

## 8. 风险与未确认项

风险：

- **单进程限制。** 草图 A 与 B 的实时推送都依赖进程内的 `_Run`，扩成多副本要先解决 Run 登记与检查点的共享，这与面板无关，是现状（`engine.py:173-174`）。
- **跨 Run 的对账。** AI SDK 的 `id` 对账只在一条消息内（V1 :1014-1024）；本仓库每个 Run 一条 assistant 消息，同一面板在下一次 Run 里会变成新消息里的新部件。前端要自己按 `id` 折叠，或直接以快照为准，不靠 `message.parts`。
- **Subagent 里的工具发不出面板事件**（推断）：`task` 节点以 `stream_mode=["messages","updates"]` 驱动子图（`graph.py:119`），没有 `custom`，子图里的 `get_stream_writer` 输出不会出现在外层流中。需要时，在 `task` 节点里转发（`graph.py:121-131` 一带已有转发 `task.*` 的先例）。
- **提示注入与恶意 payload。** 见第 4 节。
- **协议版本。** 前端钉在 `ai@6`；v7 的协议是否兼容，ADR 0002:18 已标为未验证，升级前要重新核对数据部件的行为。

未能确认：

- 数据部件的体积上限：AI SDK 文档与所读源码均未给出。
- `ToolMessage.artifact` 是否能被本仓库的 `AsyncSqliteSaver` 序列化，以及 `ChatOpenAI` 适配层是否确实不发送它：只有 LangChain 参考文档的说明（G7），没读适配层代码。
- 给 `State` 新增键后，旧检查点的读取行为。
- WebSocket 浏览器 API 不能设自定义头：MDN 页面里没找到原文，是由构造函数形态推断。
- 本仓库部署是否用 HTTP/2，会影响 SSE 连接数上限。
- CopilotKit 的生成式 UI 页面与 assistant-ui 各页面的细节：对应 URL 重定向，只读到概览。
- 本调研没有安装或运行任何新代码，所有结论基于文档、源码阅读与现有测试的文本。

## 9. 来源列表

**本仓库（`C:\Users\daneding\projects\langgraph-poc\`）**

- `src/lgagent/ui_stream.py`、`engine.py`、`graph.py`、`tools.py`、`events.py`、`server.py`、`sessions.py`、`subagent.py`：行号见正文。
- `.venv/Lib/site-packages/ai_sdk_stream_python/context.py:511-525`：`write_data` 签名。
- `playground/src/components/Conversation.tsx`、`core/transport.ts`、`core/transcript.ts`、`core/chat.ts`、`package.json`。
- `docs/adr/0002-ui-message-stream-wire-protocol.md`、`docs/research/ai-sdk-agent-feasibility.md`、`CONTEXT.md`、`tests/test_ui_stream.py`。

**AI SDK 文档（ai-sdk.dev，2026-12-10 访问）**

- A1 `https://ai-sdk.dev/docs/ai-sdk-ui/streaming-data`：数据部件、`transient`、同 `id` 对账、`onData`。
- A2 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-message-persistence`：建议存 `UIMessage`；含数据部件时用 `validateUIMessages`；`onEnd` 保存。
- A3 `https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol`：`data-*` 帧格式；自定义后端须带 `x-vercel-ai-ui-message-stream: v1`。
- A4 `https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-resume-streams`：`resume`、整体重放、`resumable-stream` + Redis、多客户端可连同一流。
- A5 `https://ai-sdk.dev/docs/ai-sdk-ui/generative-user-interfaces`：生成式 UI 是把工具调用结果连到 React 组件。

**AI SDK 源码（`vercel/ai`，tag `ai@6.0.343`，`packages/ai/src/`）**

- V1 `ui/process-ui-message-stream.ts`：数据块处理 :979-1035（校验 :981-994，transient :1009-1011，按 `(type,id)` 对账并整体替换 :1014-1026，`onData` :1031），重放重置 :917。
- V2 `ui/convert-to-model-messages.ts`：数据部件只经 `convertDataPart` 转换 :157-160、:285-290。
- V3 `ui-message-stream/ui-message-chunks.ts`：数据块定义含 `transient` :154-161。
- V4 `ui/chat.ts`：`onData` 透传、`resume-stream` 重放 :1029-1033。

**LangGraph / LangChain**

- L1 `https://docs.langchain.com/oss/python/langgraph/streaming`：流模式 `values`/`updates`/`messages`/`custom`；`get_stream_writer`；`version="v2"` 需 LangGraph 1.1+（本仓库用的是 v1 元组形式，`engine.py:575`）。
- G7 `https://reference.langchain.com/v0.3/python/core/messages/langchain_core.messages.tool.ToolMessage.html`：`artifact` 不打算发给模型。

**AG-UI 与前端框架**

- G1 `https://docs.ag-ui.com/concepts/state`：`STATE_SNAPSHOT`、`STATE_DELTA`（RFC 6902）、不一致时请求新快照、CopilotKit 对应关系。
- G2 `https://docs.ag-ui.com/concepts/events`：状态事件、`ActivitySnapshot/Delta`、`Custom`。
- G3 `https://docs.ag-ui.com/concepts/architecture`：传输方式不限定。
- G4 `https://docs.copilotkit.ai/langgraph/shared-state`：`useAgent` 订阅 agent 状态。
- G5 `https://www.assistant-ui.com/docs/guides/tools`：Tool UI、Interactables、`makeAssistantDataUI`、MCP Apps（仅概览）。
- G6 `https://react.dev/reference/react-dom/components/common`：`dangerouslySetInnerHTML` 与 XSS。

**标准与平台文档**

- RFC 6902 `https://www.rfc-editor.org/rfc/rfc6902`：JSON Patch。
- RFC 7396 `https://www.rfc-editor.org/rfc/rfc7396`：JSON Merge Patch。
- WHATWG HTML §9.2 `https://html.spec.whatwg.org/multipage/server-sent-events.html`：`EventSourceInit` 仅 `withCredentials`；重连与 `Last-Event-ID`。
- MDN SSE `https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events`：每浏览器每域名约 6 条连接。
- MDN WebSockets `https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API`：无背压。
