# 01: Subagent 面板实时显示完整过程，去掉"查看 Subagent 的过程"按钮

**Goal:** Subagent 运行时，它的卡片里按顺序实时显示文字、工具调用和工具结果；删除"查看 Subagent 的过程"按钮。

**Architecture:** 引擎里 `task.tool_call` / `task.tool_result` 事件补上 `call_id`（工具调用 id）和结果的 `status`。`RunStream.event` 把它们转成两种新的 `transient` 数据帧 `data-subagent-call` 和 `data-subagent-result`，和已有的 `data-subagent-delta` 一起按顺序到达。前端 `Conversation` 用一个纯函数 `addWork` 把这些帧累加成每个 Subagent 的 `Block[]`（和主对话同一种 `Block`），`toTurns` 把它放进 `call.task.blocks`，`SubagentView` 用主对话的 `BlockView` 渲染。刷新后（Run 已结束）没有这些数据，卡片只剩任务描述和最终结果。`GET /sessions/{id}/subagents/{id}/messages` 接口保留，playground 不再调用。

**Tech Stack:** Python（Starlette、`ai-sdk-stream-python`、pytest）、TypeScript/React（AI SDK `useChat`、vitest、Testing Library）。

**Spec:** 无独立 spec，需求与决定来自对话，已写入 `docs/adr/0002-ui-message-stream-wire-protocol.md` 的 Consequences（Subagent 一条）。

**Ticket:** 无。

**Global Constraints:**

- 新帧都是 `transient`，不进消息 `parts`，不进历史接口；刷新后丢失，不持久化。
- 运行中刷新重连（`GET /events`）时，Run 的缓冲会重放这些帧，客户端在收到 `data-subagent` 的起始快照（`running` 且 `toolCount === 0`）时清空该 Subagent 已累加的过程。
- 工具调用和结果用 `call_id` 配对，不能只按名字。
- 实时过程用主对话同一套 `Block` / `ToolCall` 类型和 `BlockView` 渲染，不另做一套。
- 去掉按钮后，`api.subagentHistory` 和它的测试一并删除；服务端 `/subagents/{id}/messages` 保留。
- 不改历史计划文档（`.scratch/ui-message-stream/`、`.scratch/session-chat-route/`）、`docs/research/`、`docs/specs/`。
- 已知的遗留问题：`TOOLS = []`，测试里用的 `add` 工具不存在，全量 pytest 里有 13 个与本计划无关的失败（`Unknown tool: add`）。本计划的新增测试不依赖 `add`。

**Checks:**

- `uv run pytest tests/test_ui_stream.py tests/test_engine.py tests/test_events.py tests/test_cli.py`（其中 `test_engine.py` 里有 3 个遗留失败，见上）
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

## Task 1: 引擎事件补 `call_id`，线上新增两种帧

**Files:**

- Modify: `src/lgagent/events.py:24-31`
- Modify: `src/lgagent/graph.py:122-128`
- Modify: `src/lgagent/ui_stream.py:16`, `:110-128`
- Test: `tests/test_ui_stream.py:122-137`
- Test: `tests/test_engine.py`（`test_subagent_progress_is_streamed_per_id` 之后新增一个用例）

**Interfaces:**

- Consumes: `task_event(event, subagent_id, **fields)`（`events.py`）；`kind_of_call`、`kind_of_result`（`tools.py`）。
- Produces:
  - `task.tool_call` 事件多一个字段 `call_id: str`（该调用的 `tool_call["id"]`）。
  - `task.tool_result` 事件多两个字段 `call_id: str`（`message.tool_call_id`）和 `status: str`（`message.status`，`"success"` 或 `"error"`）。
  - 帧 `data-subagent-call`：`{"type": "data-subagent-call", "data": {"subtaskId", "callId", "name", "args", "kind", "server"?}, "transient": true}`。
  - 帧 `data-subagent-result`：`{"type": "data-subagent-result", "data": {"subtaskId", "callId", "content", "status"}, "transient": true}`。
  - `data-subagent` 快照和 `data-subagent-delta` 不变。

**Checks:**

- `uv run pytest tests/test_ui_stream.py tests/test_events.py tests/test_cli.py`
- `uv run pytest tests/test_engine.py -k "call_id"`

- [ ] **Step 1: 写失败的线上测试**

把 `tests/test_ui_stream.py:122` 那个用例的事件补上 `call_id`，并断言新帧。整段替换为：

```python
async def test_a_subagent_is_a_small_snapshot_that_grows_and_its_work_is_streamed_apart():
    frames = await run(
        update("agent", calls(("t1", "Task", {"description": "look", "prompt": "p"}))),
        custom(event="task.started", id="t1", description="look"),
        custom(event="task.delta", id="t1", text="rea"),
        custom(event="task.tool_call", id="t1", call_id="c1", name="add", args={"a": 1}, kind="builtin"),
        custom(event="task.tool_result", id="t1", call_id="c1", name="add", content="9", kind="builtin", status="success"),
        custom(event="task.finished", id="t1"),
    )
    snapshots = [(f["id"], f["data"]) for f in frames if f["type"] == "data-subagent"]
    assert snapshots == [
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 0}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "running", "toolCount": 1, "lastTool": "add"}),
        ("t1", {"subtaskId": "t1", "title": "look", "status": "completed", "toolCount": 1, "lastTool": "add"}),
    ]
    work = [f for f in frames if f["type"] in ("data-subagent-delta", "data-subagent-call", "data-subagent-result")]
    assert work == [
        {"type": "data-subagent-delta", "data": {"subtaskId": "t1", "text": "rea"}, "transient": True},
        {"type": "data-subagent-call", "data": {"subtaskId": "t1", "callId": "c1", "name": "add", "args": {"a": 1}, "kind": "builtin"}, "transient": True},
        {"type": "data-subagent-result", "data": {"subtaskId": "t1", "callId": "c1", "content": "9", "status": "success"}, "transient": True},
    ]


async def test_an_mcp_tool_a_subagent_calls_says_which_server():
    frames = await run(custom(event="task.tool_call", id="t1", call_id="c1", name="q", args={}, kind="mcp", server="demo"))
    assert next(f for f in frames if f["type"] == "data-subagent-call")["data"]["server"] == "demo"
```

Expected: 本步骤只改测试文件。

- [ ] **Step 2: 写失败的引擎测试**

在 `tests/test_engine.py` 的 `test_subagent_progress_is_streamed_per_id` 之后加（用已有的 `progress_model`、`by_id`、`drain`；不依赖 `add` 工具是否存在，调用不存在的工具也会产出一对调用和结果事件）：

```python
async def test_a_subagent_tool_call_and_its_result_share_a_call_id(db):
    async with Engine.open(db, progress_model()) as engine:
        items = await drain(engine.send("s1", "go", user_id=USER))
    t1 = by_id(items, "t1")
    [call] = [c for c in t1 if c["event"] == "task.tool_call"]
    [result] = [c for c in t1 if c["event"] == "task.tool_result"]
    assert call["call_id"] and call["call_id"] == result["call_id"]
    assert result["status"] in ("success", "error")
```

Expected: 本步骤只改测试文件。

- [ ] **Step 3: 运行，确认是红的**

```powershell
uv run pytest tests/test_ui_stream.py tests/test_engine.py -k "subagent" -q
```

Expected: `test_a_subagent_is_a_small_snapshot...` 因为没有 `data-subagent-call` 帧失败（或 `KeyError: 'call_id'`），`test_a_subagent_tool_call_and_its_result_share_a_call_id` 因为 `KeyError: 'call_id'` 失败。

- [ ] **Step 4: 事件类型加字段**

`src/lgagent/events.py`，`TaskEvent` 里：

```python
    name: str  # task.tool_call, task.tool_result
    args: dict  # task.tool_call
    content: str  # task.tool_result
    call_id: str  # task.tool_call, task.tool_result: the tool call's id, which pairs a result with its call
    status: str  # task.tool_result: "success" or "error"
    kind: str  # task.tool_call, task.tool_result: builtin, skill, mcp, subagent, form or unknown
    server: str  # task.tool_call, task.tool_result of an MCP tool
```

Expected: 只加了 `call_id` 和 `status` 两行。

- [ ] **Step 5: 引擎发出 `call_id` 和 `status`**

`src/lgagent/graph.py:125` 和 `:128`：

```python
                            write(task_event(TASK_TOOL_CALL, call["id"], call_id=tool_call["id"], name=tool_call["name"], args=tool_call["args"], **kind_of_call(result, tool_call)))
```

```python
                            write(task_event(TASK_TOOL_RESULT, call["id"], call_id=message.tool_call_id, name=message.name, content=message.content, status=message.status, **kind_of_result(message)))
```

Expected: 只改这两行。

- [ ] **Step 6: 线上编码两种新帧**

`src/lgagent/ui_stream.py:16` 导入加上 `TASK_TOOL_RESULT`：

```python
from .events import MCP_NEEDS_AUTH, TASK_DELTA, TASK_FAILED, TASK_FINISHED, TASK_STARTED, TASK_STOPPED, TASK_TOOL_CALL, TASK_TOOL_RESULT, TOPIC_BLOCKED
```

把 `RunStream.event` 里 `TASK_DELTA` 之后到 `TASK_STATUS` 之间改为（结果事件单独一支，调用事件在写快照之前先写 `data-subagent-call`）：

```python
        elif name == TASK_DELTA:
            await self.write_data("subagent-delta", {"subtaskId": chunk["id"], "text": chunk["text"]}, transient=True)
        elif name == TASK_TOOL_RESULT:
            await self.write_data("subagent-result", {"subtaskId": chunk["id"], "callId": chunk["call_id"], "content": chunk["content"], "status": chunk["status"]}, transient=True)
        elif name in TASK_STATUS:
            task = self.tasks.setdefault(chunk["id"], {"subtaskId": chunk["id"], "title": "", "toolCount": 0})
            if name == TASK_STARTED:
                task["title"] = chunk["description"]
            elif name == TASK_TOOL_CALL:
                task["toolCount"] += 1
                task["lastTool"] = chunk["name"]
                call = {"subtaskId": chunk["id"], "callId": chunk["call_id"], "name": chunk["name"], "args": chunk["args"], "kind": chunk["kind"]}
                await self.write_data("subagent-call", {**call, **({"server": chunk["server"]} if "server" in chunk else {})}, transient=True)
            task["status"] = TASK_STATUS[name]
            await self.write_data("subagent", dict(task), id=chunk["id"])
```

同文件 `TASK_STATUS` 上面的注释"its tool results say nothing new, so they are not here"保持成立（结果不改变状态），不用改。

Expected: `data-subagent-call` 在同一个事件的 `data-subagent` 快照之前出现。

- [ ] **Step 7: 运行聚焦测试，确认变绿**

```powershell
uv run pytest tests/test_ui_stream.py tests/test_events.py tests/test_cli.py -q
uv run pytest tests/test_engine.py -k "call_id" -q
```

Expected: 全部通过。`test_cli.py` 里的事件没有 `call_id`，只用于渲染文字，不受影响。

## Task 2: 前端累加实时过程，卡片直接渲染，去掉按钮

**Files:**

- Modify: `playground/src/core/transcript.ts`（`Task`、`View`、`callOf`、`assistantTurn`，新增 `Work` 和 `addWork`）
- Modify: `playground/src/components/Conversation.tsx:31`, `:48-53`, `:81`, `:91`
- Modify: `playground/src/components/Transcript.tsx`（`SubagentView`、`ReadOnly`、`ToolCard`、导入）
- Modify: `playground/src/core/api.ts:66-68`（删除 `subagentHistory`）
- Modify: `playground/src/styles.css:421-425`（删除 `.readonly`）
- Test: `playground/src/core/transcript.test.ts`
- Test: `playground/src/components/Conversation.test.tsx:180-196`
- Test: `playground/src/core/api.test.ts:69-75`

**Interfaces:**

- Consumes: Task 1 的 `data-subagent-delta`、`data-subagent-call`、`data-subagent-result` 帧（形状见 Task 1 的 Produces）。
- Produces:
  - `export type Work = Record<string, Block[]>`：每个 Subagent id 对应它的过程。
  - `export function addWork(work: Work, part: { type: string; data: any }): Work`：不认识的 `part.type` 原样返回 `work`。
  - `View.deltas: Record<string, string>` 改为 `View.work: Work`。
  - `Task.text: string` 改为 `Task.blocks: Block[]`。
  - `Api.subagentHistory` 删除。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx src/core/api.test.ts`

- [ ] **Step 1: 写 `addWork` 的失败测试**

在 `playground/src/core/transcript.test.ts` 的导入里加 `addWork`，然后加：

```ts
describe("addWork", () => {
  const delta = (text: string) => ({ type: "data-subagent-delta", data: { subtaskId: "c1", text } });
  const call = (callId: string, name: string) => ({ type: "data-subagent-call", data: { subtaskId: "c1", callId, name, args: { q: 1 }, kind: "builtin" } });
  const result = (callId: string, content: string, status = "success") => ({ type: "data-subagent-result", data: { subtaskId: "c1", callId, content, status } });
  const run = (...parts: { type: string; data: any }[]) => parts.reduce(addWork, {} as Work);

  it("joins words that follow each other into one text, and starts another after a call", () => {
    const work = run(delta("fo"), delta("und "), call("k1", "grep"), delta("done"));
    expect(work.c1.map((b) => (b.type === "text" ? b.text : b.call.name))).toEqual(["found ", "grep", "done"]);
  });

  it("pairs a result with its call by the call's id, not its name", () => {
    const work = run(call("k1", "grep"), call("k2", "grep"), result("k2", "two"), result("k1", "one", "error"));
    const [first, second] = work.c1.map((b) => (b.type === "tool" ? b.call : null));
    expect([first?.status, first?.result, second?.status, second?.result]).toEqual(["error", "one", "done", "two"]);
  });

  it("leaves the work alone for a frame it does not know", () => {
    const work = run(delta("a"));
    expect(addWork(work, { type: "data-subagent", data: { subtaskId: "c1" } })).toBe(work);
  });
});
```

并把文件里已有的 `import { ... } from "./transcript.ts"` 加上 `type Work`。

Expected: 本步骤只改测试文件；TypeScript 此时找不到 `addWork`。

- [ ] **Step 2: 改已有的 `toTurns` 测试用 `work`**

`playground/src/core/transcript.test.ts:5`：

```ts
const view: View = { work: {}, needsAuth: [] };
```

`:53-54` 改为：

```ts
    const turn = lastTurn([user("go"), reply(tool("Task", "input-available"), snap("running", 0), snap("completed", 2))], { ...view, work: { "c-Task": [{ type: "text", text: "found it" }] } });
    expect((turn.blocks[0] as any).call.task).toEqual({ title: "dig", status: "finished", blocks: [{ type: "text", text: "found it" }], toolCount: 2, lastTool: "grep" });
```

Expected: 本步骤只改测试文件。

- [ ] **Step 3: 改组件测试：实时显示文字、调用和结果，且没有按钮**

把 `playground/src/components/Conversation.test.tsx:180-196` 的用例整段替换为：

```tsx
  it("shows a Subagent's progress, what it said and each call it made, as they come", async () => {
    mount(() =>
      sse(
        start,
        { type: "tool-input-available", toolCallId: "c1", toolName: "Task", input: { description: "dig", prompt: "p" }, providerMetadata: { lgagent: { kind: "subagent" } } },
        { type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status: "running", toolCount: 0 } },
        { type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: "look" } },
        { type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: "ing " } },
        { type: "data-subagent-call", transient: true, data: { subtaskId: "c1", callId: "k1", name: "grep", args: { q: "x" }, kind: "builtin" } },
        { type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status: "running", toolCount: 1, lastTool: "grep" } },
        { type: "data-subagent-result", transient: true, data: { subtaskId: "c1", callId: "k1", content: "3 hits", status: "success" } },
        { type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: "found it" } },
        { type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status: "completed", toolCount: 1, lastTool: "grep" } },
        finish,
      ),
    );
    say("go");
    expect(await screen.findByText("looking")).toBeTruthy();
    expect(screen.getByText("found it")).toBeTruthy();
    expect(screen.getByText("grep")).toBeTruthy();
    expect(screen.getByText("3 hits")).toBeTruthy();
    expect(screen.getByText("已调用 1 个工具，最近：grep")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "查看 Subagent 的过程" })).toBeNull();
  });
```

注意：`"looking"` 断言的是 `"look" + "ing "` 拼成的文字节点，渲染时尾部空格会被 `getByText` 的默认归一化去掉。

Expected: 本步骤只改测试文件。

- [ ] **Step 4: 删除 `subagentHistory` 的测试部分**

`playground/src/core/api.test.ts:69-75` 改为：

```ts
  it("reads a stored conversation as messages", async () => {
    const { api, calls } = fakeFetch(() => json({ messages: [{ id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] }], interrupted: true }));
    expect(await api.history("s1")).toMatchObject({ messages: [{ id: "u1" }], interrupted: true });
    expect(calls.map((c) => c.url)).toEqual(["/sessions/s1/messages"]);
  });
```

Expected: 本步骤只改测试文件。

- [ ] **Step 5: 运行聚焦测试，确认是红的**

```powershell
cd playground; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx src/core/api.test.ts
```

Expected: `transcript.test.ts` 因为没有 `addWork` / `work` 失败，`Conversation.test.tsx` 因为找不到 `grep`、`3 hits` 失败；`api.test.ts` 通过。

- [ ] **Step 6: `transcript.ts`：类型、`addWork`、`toTurns`**

`playground/src/core/transcript.ts:6-7`：

```ts
/** A Subagent's progress: the snapshot in its message, and its work (what it said, each call it made and what came of it) as it came live, which no message holds. */
export type Task = { title: string; status: "running" | "finished" | "failed" | "stopped"; blocks: Block[]; toolCount: number; lastTool?: string };
```

`:34-42` 的 `View` 里把 `deltas` 换成 `work`：

```ts
  /** What Subagents did while the Run was going, by Subagent id. */
  work: Work;
```

在 `Block` 类型定义之后（`:22` 后）加：

```ts
export type Work = Record<string, Block[]>;

/** One more frame of a Subagent's work: words join the text before them, a call starts running, a result finishes the call it names. */
export function addWork(work: Work, part: { type: string; data: any }): Work {
  const { subtaskId: id } = part.data;
  const blocks = work[id] ?? [];
  const last = blocks.at(-1);
  if (part.type === "data-subagent-delta") {
    const next: Block[] = last?.type === "text" ? [...blocks.slice(0, -1), { ...last, text: last.text + part.data.text }] : [...blocks, { type: "text", text: part.data.text }];
    return { ...work, [id]: next };
  }
  if (part.type === "data-subagent-call") {
    const { callId, name, args, kind, server } = part.data;
    return { ...work, [id]: [...blocks, { type: "tool", call: { id: callId, name, args, status: "running", kind, ...(server ? { server } : {}) } }] };
  }
  if (part.type === "data-subagent-result") {
    const { callId, content, status } = part.data;
    const finish = (b: Block): Block => (b.type === "tool" && b.call.id === callId ? { ...b, call: { ...b.call, status: status === "error" ? "error" : "done", result: content } } : b);
    return { ...work, [id]: blocks.map(finish) };
  }
  return work;
}
```

`callOf` 的签名和 `:69`：

```ts
function callOf(part: ToolPart, tasks: Map<string, SubagentSnapshot>, work: Work): ToolCall {
```

```ts
  if (task) call.task = { title: task.title, status: TASK_STATUS[task.status], blocks: work[part.toolCallId] ?? [], toolCount: task.toolCount, lastTool: task.lastTool };
```

`:94` 的调用处：

```ts
    } else if (isTool(part)) blocks.push({ type: "tool", call: callOf(part, tasks, view.work) });
```

Expected: `transcript.ts` 里不再有 `deltas`。

- [ ] **Step 7: `Conversation.tsx`：用 `addWork` 累加**

`playground/src/components/Conversation.tsx:6` 导入：

```tsx
import { addWork, toTurns, type View, type Work } from "../core/transcript.ts";
```

`:31`：

```tsx
  const [work, setWork] = useState<Work>({});
```

`:48-53` 里 `onData` 的前两行：

```tsx
    onData: (part: any) => {
      if (part.type.startsWith("data-subagent-")) setWork((w) => addWork(w, part));
      // A Run that is followed from its start says the Subagent's start again: its work starts over too.
      else if (part.type === "data-subagent" && part.data.status === "running" && part.data.toolCount === 0) setWork(({ [part.data.subtaskId]: _gone, ...rest }) => rest);
      else if (part.type === "data-mcp-needs-auth") setNeedsAuth((list) => (list.includes(part.data.server) ? list : [...list, part.data.server]));
    },
```

`:81`：

```tsx
  const turns = toTurns(messages, { ...outcome, work, needsAuth });
```

`:91`（`begin` 里）：

```tsx
    setWork({});
```

注意 `"data-subagent-"` 带结尾的横线，所以 `data-subagent` 快照不会被它匹配。

Expected: `Conversation.tsx` 里不再有 `deltas` / `setDeltas`。

- [ ] **Step 8: `Transcript.tsx`：卡片直接渲染过程，删掉按钮和 `ReadOnly`**

文件顶部导入改为（不再用 `useState`、`api`、`toTurns`）：

```tsx
import { errorText, type AssistantTurn, type Block, type Task, type ToolCall, type Turn } from "../core/transcript.ts";
import { AttachmentChips } from "./Attachments.tsx";
import { FormCard } from "./FormCard.tsx";
import { KindBadge } from "./KindBadge.tsx";
```

把 `SubagentView` 和 `ReadOnly`（原 `:44-93`）整段替换为：

```tsx
/** A Subagent's work: how far it got, and what it said and called as the Run's stream brought it. Once the Run is over and the page reloaded, only the call's own result is left. */
function SubagentView({ task }: { task: Task }) {
  return (
    <div className="subagent">
      <div>
        <strong>{task.title}</strong> <Status status={TASK_STATUS[task.status]} />{" "}
        <small className="muted">
          已调用 {task.toolCount} 个工具{task.lastTool ? `，最近：${task.lastTool}` : ""}
        </small>
      </div>
      {task.blocks.map((block, i) => (
        <BlockView key={i} block={block} actions={null} />
      ))}
    </div>
  );
}
```

`ToolCard` 里原来的这一行：

```tsx
      {call.kind === "subagent" && actions && <SubagentView call={call} sessionId={actions.sessionId} />}
```

改为：

```tsx
      {call.task && <SubagentView task={call.task} />}
```

`TASK_STATUS` 常量（`:16`）保留；`Actions.sessionId` 仍被 `Transcript` 里 `AttachmentChips` 用，保留。

Expected: `Transcript.tsx` 里没有 `查看 Subagent 的过程`、`useState`、`api`。

- [ ] **Step 9: 删除 `Api.subagentHistory` 和 `.readonly` 样式**

`playground/src/core/api.ts`，删除 `:66-68`：

```ts
  async subagentHistory(id: string, subagentId: string): Promise<History["messages"]> {
    return (await this.json<{ messages: History["messages"] }>(`/sessions/${id}/subagents/${encodeURIComponent(subagentId)}/messages`)).messages;
  }
```

`playground/src/styles.css`，删除 `.readonly` 规则（`:421-425` 以及它后面的空行）：

```css
.readonly {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
```

Expected: `rg -n "subagentHistory|readonly|deltas|查看 Subagent" playground/src` 没有输出（`readonly` 若在 `.tsx` 里作为 HTML 属性出现，不算，先看一眼再删）。

- [ ] **Step 10: 运行聚焦测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/transcript.test.ts src/components/Conversation.test.tsx src/core/api.test.ts
```

Expected: 类型检查干净，三个测试文件全部通过。

## Task 3: README 同步，全量检查

**Files:**

- Modify: `README.md:151`, `:175`, `:183`（以及检查 `:144`）

**Interfaces:**

- Consumes: Task 1、2 的最终行为。
- Produces: README 里的帧说明、playground 说明与实现一致。

**Checks:**

- `uv run pytest -q`
- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`

- [ ] **Step 1: 改 README 的帧说明**

README 是 UTF-8 中文，只用 edit 工具改，不要用 `Set-Content` 重写。

`README.md:151` 里，把

```
`data-subagent-delta {subtaskId, text}`（`transient`，Subagent 说的话，不进消息，客户端自己累加）
```

换成

```
`data-subagent-delta {subtaskId, text}`（`transient`，Subagent 说的话）、`data-subagent-call {subtaskId, callId, name, args, kind, server?}`（`transient`，Subagent 调用了一个工具）、`data-subagent-result {subtaskId, callId, content, status}`（`transient`，那个调用的结果，`status` 是 `success` 或 `error`，用 `callId` 和调用配对）；这三种帧都不进消息，客户端自己按到达顺序累加成 Subagent 的过程
```

`README.md:175` 里，把

```
Subagent 的卡片显示它的标题、调用了几个工具、最近调用的是哪个，以及它说的话；卡片上的"查看 Subagent 的过程"从它自己的历史里读完整的调用。
```

换成

```
Subagent 的卡片实时显示它的标题、调用了几个工具、最近调用的是哪个，以及它的过程：说的话、每次工具调用和结果，按发生的顺序排列。
```

`README.md:183` 里，把

```
刷新后 Subagent 说的话（`data-subagent-delta`）不再显示，完整过程点"查看 Subagent 的过程"。
```

换成

```
Subagent 的过程只在 Run 进行时可见（运行中刷新重连会重放），Run 结束后刷新只剩 `Task` 调用的最终结果。
```

`README.md:144` 的 `GET /sessions/{id}/subagents/{subagent_id}/messages` 一行保持不变，它是保留的接口。

Expected: `rg -n "查看 Subagent" README.md` 没有输出。

- [ ] **Step 2: 全量检查**

```powershell
uv run pytest -q
cd playground; pnpm typecheck; pnpm test
```

Expected: 前端类型检查和测试全部通过；Python 里只有上面"Global Constraints"说明的 13 个遗留失败（`Unknown tool: add`），没有新增失败。可用下面的命令把失败按文件分组，和之前的分布（`test_engine` 3、`test_playground_demo` 1、`test_server` 2、`test_tool_kinds` 5、`test_tools` 1、`test_users` 1）对照：

```powershell
uv run pytest -q 2>&1 | rg '^FAILED' | ForEach-Object { ($_ -split '::')[0] } | Sort-Object | Group-Object | ForEach-Object { "$($_.Count) $($_.Name)" }
```

- [ ] **浏览器验证：跳过。** 组件测试通过真实的 `useChat` 和 SSE 解析把帧喂给 `Conversation`，断言 DOM 里的文字、调用和结果；没有布局或浏览器 API 方面的新行为。风险：测试把整条 SSE 一次给出，没有验证"逐帧到达时视觉上持续更新"，这一点只能手动跑 `uv run python tests/playground_demo.py --port 8000` 配 `pnpm dev` 看。
