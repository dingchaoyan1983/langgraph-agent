# 12: Run 结束后不再重读 messages，打开会话时只读一次

**Goal:** 页面不再在 Run 结束后无条件重读 `GET /sessions/{id}/messages`；打开一个正在运行的会话时也只读一次。只有事件流真的没说明结局（流断了）时才在 Run 结束后读。

**Architecture:** `Chat.settle()` 现在每次 Run 结束都并行发 `GET messages`、`GET sessions?limit=20`、`GET mcp`；`Chat.open()` 先读历史、再重放，重放结果为空时 `settle` 还要再读一次。屏幕上的内容始终是事件流实时搭出来的（`adoptAttachments(this.state.turns, …)` 保留的是实时的 turns），`messages` 的结果只被用来补三样东西。这次把它们都换成页面自己能得到的：

| 以前从 `messages` 里取的 | 改成 |
|---|---|
| 附件在引擎里的真实 `id`（没有它附件只是个点不开的 `<span>`） | **用发送时页面手里的 base64 直接预览和下载**（你的思路）。`AttachmentRef` 多一个可选的 `data`，只在从本页发出的文件上有；点开时有 `data` 就用本地数据，没有（刷新、切会话后由历史读出来的）就照旧走 `id` |
| `history.interrupted`，决定显不显示“继续” | 页面从自己的事件推断：Run 以 `interrupted` 或 `error` 结束，没有待答 Form，且最后一个 turn 里有没结果的调用（`running`/`stopped`）。和引擎 `interrupted()` 的规则一样 |
| `history.form`，事件里没有时补上待答 Form | 不需要：`form.requested` 事件已经带了 |
| 重放一个接上时已经结束的 Run 的回答 | **`open` 改成先重放、等它应答之后再读历史**（你的思路：“前面的消息 + 重放的消息就够了”）。重放为空说明 Run 已结束，而 Run 结束前回答已经落盘，所以之后读的历史一定完整；重放有内容就照旧把历史截到最后一条用户消息为止，Run 本身用重放的事件搭 |

`settle` 因此只在一种情况下读历史：流结束时没有说明 Run 怎么结束（网络断了）。

```
open(id):
  读会话列表                                  // 判断 running，比以前的并行读历史晚一步
  running 为真:  发起重放 → 等它应答（第一个事件，或流结束）→ 读历史（只读这一次）
                 重放为空 (run.done)  → 用完整历史（Run 已结束，回答已落盘）
                 重放有内容           → 历史截到最后一条用户消息，Run 用重放的事件搭
  running 为假:  读历史

settle(Run 结束后):
  最后一个 turn 有 end（done / interrupted / error）→ 不读历史；resumable 由页面推断
  没有 end（流断了）                              → 读一次历史
  GET sessions / GET mcp 照旧
```

**Tech Stack:** TypeScript、vitest；只改 `playground/`。引擎和 `api.ts` 不动。

**Spec:** 本轮讨论：你看到每次发送后都紧跟着 `messages`、`sessions?limit=20`、`mcp` 三个请求，说“每次请求完成会刷新这个 message 列表的做法不可接受，需要优化”，又问“这 3 种情况也不调用？”；附件的思路是“user 的 messages 里面存储的是 base64，并没有 id 也没关系，用户点击图片的时候，直接读取 base64 显示”；重放的思路是“前面的消息 + 重放的消息，就够了”，并回答“需要”。

**Ticket:** 无。

**Global Constraints:**

- 屏幕上的内容、“继续”按钮、待答 Form、附件的预览和下载，表现与改之前一致；只是少请求。
- 不改引擎的接口和事件。
- 刷新或切换会话后，附件仍走引擎的 `id`；`open` 仍然读历史（只是读的时机变了）。
- 测试只用 vitest 和假引擎；不新增依赖。
- 仓库约定：工作区文件是 CRLF、不要 BOM、注释用英文、已知限制写 `shortcut:`。

**Checks:** `cd playground; pnpm typecheck; pnpm test; pnpm build`。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 要做什么 | 去掉 Run 结束后无条件的 `GET messages`（你说“不可接受，需要优化”） |
| 三种需要读历史的情况 | 全部想办法不读（你问“这 3 种情况也不调用？”） |
| 附件 | 用发送时的 base64 本地预览和下载（你的思路） |
| 重放 | 先重放、应答后再读一次历史（你的思路，回答“需要”） |

我自己定的、请你在审批时一并看的细节：

1. **`GET sessions` 和 `GET mcp` 保持每次都发。** 你说的是 messages；这两个请求的结果事件里没有（会话标题、“最近使用”的排序、MCP 连接状态）。要不要一起去掉请你定；我的建议是不去。
2. **“继续”按钮由页面推断，不再问引擎。** 极少数情况下两者会差一点：中断恰好落在“事件已发出、检查点还没写”的瞬间，页面可能少显示一个“继续”；刷新会纠正。
3. **`open` 里列表和历史从并行变成先后。** 要先知道 `running` 才能决定先重放还是直接读历史。多一个来回（本机几毫秒）；对一个正在跑的会话，前面的历史要等重放应答之后才显示，Run 刚启动、还没产生事件时（比如在加载工具）会略晚一点。
4. **流断了（没有收到结局事件）仍读一次历史。** 这时 Run 的结局页面不知道，存档是唯一的真相。
5. **一个极小的缺口：** 重放为空、同时这个 Run 是以中断或出错结束的，页面不会显示“继续”（因为这时 `resumable` 来自重放后的 `settle`，它只看 `done`）；刷新后会显示。要发生需要列表说“在跑”、而接上时它刚好已经以中断或出错结束，窗口只有几毫秒，我没有为它多写代码。
6. **本地数据的类型按扩展名判断：** `.png/.jpg/.jpeg/.webp/.gif` 是图片，其余一律 `text/plain`；这和引擎接受的类型一致。
7. **文本预览在本地也截到 100 KB**，和引擎的 `PREVIEW_TEXT_BYTES` 一致，写成 `shortcut:` 注释；下载不截。
8. **附件的“大小”沿用原来的估算**（`⌊base64 长度×3/4⌋`，不扣补位字符），不是这次要改的。
9. **`adoptAttachments` 和 `run` / `settle` 的 `replay` 参数整个删掉**，不再需要。

---

## Task 1: 附件用本地数据预览和下载

**Files:**

- Modify: `playground/src/core/types.ts`（`AttachmentRef`）
- Modify: `playground/src/core/attachments.ts`（`mimeOf`、`localAttachment`）
- Modify: `playground/src/components/Attachments.tsx`
- Test: `playground/src/core/attachments.test.ts`

**Interfaces:**

- Produces: `AttachmentRef = { id; name; mime; size; data?: string }`；`mimeOf(name: string): string`；`localAttachment(file: AttachmentRef, preview?: boolean): { blob: Blob; contentType: string; truncated: boolean }`（和 `Api.attachment` 返回的形状一致）

**Checks:**

- `cd playground; pnpm typecheck; pnpm vitest run src/core/attachments.test.ts`

- [ ] **Step 1: 写失败的测试**

`attachments.test.ts`：导入行改成

```ts
import { ACCEPT, LIMITS, checkFile, formatSize, localAttachment, mimeOf, readFile } from "./attachments.ts";
```

在 `describe("formatSize", ...)` 之前加：

```ts
describe("a file sent from this page", () => {
  const sent = (name: string, text: string) => ({ id: "", name, mime: mimeOf(name), size: text.length, data: Buffer.from(text).toString("base64") });

  it("is told apart as an image or text by its extension", () => {
    expect([mimeOf("a.PNG"), mimeOf("a.jpg"), mimeOf("a.jpeg"), mimeOf("a.webp"), mimeOf("a.gif"), mimeOf("n.md"), mimeOf("noextension")]).toEqual(["image/png", "image/jpeg", "image/jpeg", "image/webp", "image/gif", "text/plain", "text/plain"]);
  });

  it("is shown from its own bytes", async () => {
    const got = localAttachment(sent("n.txt", "hello"));
    expect([got.contentType, got.truncated, await got.blob.text()]).toEqual(["text/plain", false, "hello"]);
  });

  it("is cut to 100 KB in a preview of text, but not when it is downloaded, and never when it is an image", async () => {
    const big = "x".repeat(100 * 1024 + 5);
    expect([localAttachment(sent("n.txt", big), true).blob.size, localAttachment(sent("n.txt", big), true).truncated]).toEqual([100 * 1024, true]);
    expect(localAttachment(sent("n.txt", big)).blob.size).toBe(big.length);
    expect(localAttachment(sent("a.png", big), true)).toMatchObject({ truncated: false });
  });
});
```

Expected: 三条红（`mimeOf`、`localAttachment` 不存在）。

- [ ] **Step 2: 跑测试，确认红**

```powershell
cd playground; pnpm vitest run src/core/attachments.test.ts
```

Expected: `a file sent from this page` 下三条失败。

- [ ] **Step 3: 加实现**

`types.ts`：

```ts
/** `data` (base64) is only on a file sent from this page, which the engine has not yet given an id: its own bytes stand in for it. */
export type AttachmentRef = { id: string; name: string; mime: string; size: number; data?: string };
```

`attachments.ts`：第一行改成 `import type { AttachmentRef, OutgoingAttachment } from "./types.ts";`，在 `formatSize` 之前加：

```ts
const IMAGE_MIME: Record<string, string> = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif" };
// shortcut: the engine's own limit for a text preview (`PREVIEW_TEXT_BYTES`), copied; change both together.
const PREVIEW_BYTES = 100 * 1024;

export function mimeOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return IMAGE_MIME[dot < 0 ? "" : name.slice(dot).toLowerCase()] ?? "text/plain";
}

/** A file sent from this page, read from the bytes it was sent with, in the shape `Api.attachment` gives. */
export function localAttachment(file: AttachmentRef, preview = false) {
  const bytes = Uint8Array.from(atob(file.data ?? ""), (c) => c.charCodeAt(0));
  const cut = preview && !file.mime.startsWith("image/") && bytes.length > PREVIEW_BYTES;
  return { blob: new Blob([cut ? bytes.subarray(0, PREVIEW_BYTES) : bytes], { type: file.mime }), contentType: file.mime, truncated: cut };
}
```

`Attachments.tsx`：导入改成 `import { formatSize, localAttachment } from "../core/attachments.ts";`；芯片：有 `id` 或有 `data` 都渲染成可点的按钮（`key={f.id || i}`）；在 `Preview` 之前加

```tsx
const fetchFile = (sessionId: string, file: AttachmentRef, preview: boolean) =>
  file.data ? Promise.resolve(localAttachment(file, preview)) : api.attachment(sessionId, file.id, { preview });
```

`Preview` 里预览改为 `fetchFile(sessionId, file, true).then(…)`，下载改为 `await fetchFile(sessionId, file, false)`，`useEffect` 的依赖改成 `[sessionId, file]`。

Expected: 类型检查通过；`pnpm vitest run src/core/attachments.test.ts` 全绿。

- [ ] **Step 4: 跑测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/attachments.test.ts
```

Expected: 都通过。

---

## Task 2: 页面自己推断“继续”

**Files:**

- Modify: `playground/src/core/transcript.ts`（`pendingForm` 之前加 `leftUnanswered`）
- Test: `playground/src/core/transcript.test.ts`

**Interfaces:**

- Produces: `leftUnanswered(turns: Turn[]): boolean`：最后一个 turn 是 assistant、以 `interrupted` 或 `error` 结束、没有待答 Form，且里面有 `running` 或 `stopped` 的调用

**Checks:**

- `cd playground; pnpm typecheck; pnpm vitest run src/core/transcript.test.ts`

- [ ] **Step 1: 写失败的测试**

`transcript.test.ts`：导入行改成 `import { applyEvent, fromHistory, leftUnanswered, markForm, pendingForm, type AssistantTurn, type Turn } from "./transcript.ts";`，在 `describe("applyEvent", ...)` 之前加：

```ts
describe("leftUnanswered", () => {
  const call = (id: string) => ev("tool.call", { id, name: "slow", args: {}, kind: "builtin" });

  it("is true for a run that stopped or failed with a call that has no result", () => {
    expect(leftUnanswered(run([call("t1"), ev("run.interrupted")]))).toBe(true);
    expect(leftUnanswered(run([call("t1"), ev("run.error", { error: "TimeoutError" })]))).toBe(true);
  });

  it("is false when every call has its result, when nothing was called, and for a run that ended cleanly", () => {
    const answered = [call("t1"), ev("tool.result", { id: "t1", name: "slow", content: "x", status: "success", kind: "builtin" })];
    expect(leftUnanswered(run([...answered, ev("run.interrupted")]))).toBe(false);
    expect(leftUnanswered(run([ev("text.delta", { text: "so" }), ev("run.interrupted")]))).toBe(false);
    expect(leftUnanswered(run([call("t1"), ev("run.done")]))).toBe(false);
    expect(leftUnanswered([])).toBe(false);
  });

  it("is false while a question waits for the user, which is not a run left half way", () => {
    const asking = [ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS }), ev("run.done")];
    expect(leftUnanswered(run(asking))).toBe(false);
  });
});
```

Expected: 红（`leftUnanswered` 不存在）。

- [ ] **Step 2: 跑测试，确认红**

```powershell
cd playground; pnpm vitest run src/core/transcript.test.ts
```

Expected: `leftUnanswered` 下三条失败。

- [ ] **Step 3: 加实现**

```ts
/** Whether a Run that ended early left calls without a result, which `resume` can finish: what the engine reports as `interrupted`. */
export function leftUnanswered(turns: Turn[]): boolean {
  const last = turns[turns.length - 1];
  if (last?.type !== "assistant" || (last.end !== "interrupted" && last.end !== "error") || pendingForm(turns)) return false;
  return last.blocks.some((b) => b.type === "tool" && (b.call.status === "stopped" || b.call.status === "running"));
}
```

Expected: `pnpm vitest run src/core/transcript.test.ts` 全绿。

- [ ] **Step 4: 类型检查**

```powershell
cd playground; pnpm typecheck
```

Expected: 通过。

---

## Task 3: `settle` 只在流没说明结局时读，`open` 先重放后读历史

**Files:**

- Modify: `playground/src/core/chat.ts`（`send` 组装附件；`open`；新增私有生成器 `replay`；`settle`；`run`；删 `adoptAttachments`；导入 `History`、`mimeOf`、`leftUnanswered`）
- Test: `playground/src/core/chat.test.ts`

**Interfaces:**

- Consumes: Task 1 的带 `data` 的附件、Task 2 的 `leftUnanswered`、`AssistantTurn.end`、`ApiLike.follow`（返回 `AsyncIterable<WireEvent>`）
- Produces: 行为变化：`settle` 在事件已说明结局时不调用 `api.history`，并自己设置 `resumable`；`open` 对正在运行的会话先发起重放，应答后读一次历史。`run(source, restore?)` 和 `settle(epoch)` 不再有 `replay` 参数

**Checks:**

- `cd playground; pnpm typecheck; pnpm vitest run src/core/chat.test.ts`

- [ ] **Step 1: 写失败的测试**

在 `chat.test.ts` 的 `describe("Chat sending", ...)` 里，`it("takes the message back when the engine refuses it", ...)` 之前加入：

```ts
  it("does not read the stored conversation again after a Run that ended cleanly", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    await chat.send("hi", []);
    expect(api.history).not.toHaveBeenCalled();
    expect(tail(chat)).toMatchObject({ blocks: [{ type: "text", text: "hi" }], end: "done" });
  });

  it("keeps the bytes of a file it sent, to show it without waiting for the engine's id", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    await chat.send("see", [{ name: "a.png", data: "eA==" }]);
    expect(api.history).not.toHaveBeenCalled();
    expect((chat.getState().turns[0] as any).attachments).toEqual([{ id: "", name: "a.png", mime: "image/png", size: 3, data: "eA==" }]);
  });

  it("reads the stored conversation when the stream ended without saying how the Run ended", async () => {
    const api = fakeApi({ send: vi.fn(() => events([ev("text.delta", { text: "part" })])) });
    const chat = chatOf(api);
    await chat.send("hi", []);
    expect(api.history).toHaveBeenCalledOnce();
  });
```

把现有的 `it("learns that a run was cut off from the stored conversation", ...)` 整条换成下面三条：

```ts
  it("learns from its events that a run was cut off with calls left unanswered", async () => {
    const api = fakeApi({ send: vi.fn(() => events([ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }), ev("run.interrupted")])) });
    const chat = chatOf(api);
    await chat.send("go", []);
    expect(api.history).not.toHaveBeenCalled();
    expect([chat.getState().resumable, tail(chat).end]).toEqual([true, "interrupted"]);
  });

  it("offers no continuing for a run that was stopped while it was only talking, or that failed with nothing left unanswered", async () => {
    for (const end of [ev("run.interrupted"), ev("run.error", { error: "TimeoutError" })]) {
      const chat = chatOf(fakeApi({ send: vi.fn(() => events([ev("text.delta", { text: "so" }), end])) }));
      await chat.send("hi", []);
      expect(chat.getState().resumable).toBe(false);
    }
  });

  it("offers continuing after a run that failed with a call left unanswered", async () => {
    const api = fakeApi({ send: vi.fn(() => events([ev("tool.call", { id: "t1", name: "slow", args: {}, kind: "builtin" }), ev("run.error", { error: "TimeoutError" })])) });
    const chat = chatOf(api);
    await chat.send("go", []);
    expect(api.history).not.toHaveBeenCalled();
    expect([tail(chat).end, chat.getState().resumable]).toEqual(["error", true]);
  });
```

在 `it("follows a run that is still going when its session is opened", ...)` 的最后一个 `expect` 之后加一行：

```ts
    expect(api.history).toHaveBeenCalledOnce(); // the one that opening the session made, not another after the replay
```

在 `describe("Chat stale answers", ...)` 里，`it("keeps the notice that a followed Run was stopped, ...")` 之前加两条：

```ts
  it("reads the stored conversation after the replay has answered, so a Run that ended in between is whole", async () => {
    let answered = false;
    const stored = (text?: string): History => ({ messages: [{ role: "user", text: "go" }, ...(text ? [{ role: "assistant" as const, text, tool_calls: [] }] : [])], form: null, interrupted: false });
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
      follow: vi.fn(() => {
        answered = true;
        return events([ev("run.done")]);
      }),
      history: vi.fn(async () => stored(answered ? "the whole answer" : undefined)),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(api.history).toHaveBeenCalledOnce();
    expect(tail(chat).blocks).toEqual([{ type: "text", text: "the whole answer" }]);
  });

  it("tells the user when the replay is refused, and still shows the conversation up to it", async () => {
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
      follow: vi.fn(() => events([], () => { throw new HttpError(404, "no such session"); })),
      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: false })),
    });
    const chat = chatOf(api);
    await chat.start();
    expect([chat.getState().error, chat.getState().turns.map((t) => t.type), chat.getState().running]).toEqual(["no such session", ["user"], false]);
  });
```

Expected: 文件仍能编译。

- [ ] **Step 2: 跑测试，确认红**

```powershell
cd playground; pnpm vitest run src/core/chat.test.ts
```

Expected: 六条红：`does not read the stored conversation again…`、`keeps the bytes of a file…`（`mime` 为空、`data` 缺）、`learns from its events…`、`offers continuing after a run that failed…`、`follows a run that is still going…`（多读了一次）、`reads the stored conversation after the replay has answered…`（读了两次）。其余三条（流断了读历史、只说话时不显示继续、重放被拒）本来就绿，是防回归。

- [ ] **Step 3: 加实现**

`chat.ts`：导入改成 `import type { History, McpServer, OutgoingAttachment, SessionInfo, WireEvent } from "./types.ts";` 加 `import { mimeOf } from "./attachments.ts";` 加 `import { applyEvent, fromHistory, leftUnanswered, markForm, pendingForm, type Turn } from "./transcript.ts";`；删掉 `adoptAttachments`；`send` 里组装附件改成带本地数据：

```ts
    const attachments = files.map((f) => ({ id: "", name: f.name, mime: mimeOf(f.name), size: Math.floor((f.data.length * 3) / 4), data: f.data }));
```

`open` 的后半（`this.set({ sessionId: id, … })` 之后）改成：

```ts
    // The list's `running` is as old as the list, so it is read again: it decides whether to follow a Run.
    await this.refreshSessions().catch(() => {});
    if (epoch !== this.epoch) return;
    if (this.state.sessions.find((s) => s.id === id)?.running) {
      await this.run((signal) => this.replay(id, epoch, signal));
      return;
    }
    let history;
    try {
      history = await this.api.history(id);
    } catch (err) {
      if (epoch === this.epoch) this.fail(err);
      return;
    }
    if (epoch !== this.epoch) return;
    this.set({ turns: fromHistory(history), resumable: history.interrupted });
  }

  /**
   * A Run that is going, replayed from its start. The stored conversation is read only once the replay has answered: a Run
   * that ended in between has saved its whole answer by then, so what was stored before it and the replay make up everything.
   */
  private async *replay(id: string, epoch: number, signal: AbortSignal): AsyncGenerator<WireEvent> {
    const events = this.api.follow(id, signal)[Symbol.asyncIterator]();
    let first: IteratorResult<WireEvent> | undefined;
    let failure: unknown;
    try {
      first = await events.next();
    } catch (err) {
      failure = err;
    }
    let history: History | undefined;
    try {
      history = await this.api.history(id);
    } catch (err) {
      failure ??= err;
    }
    if (epoch !== this.epoch) return;
    if (history) {
      const turns = fromHistory(history);
      // A Run that ended before the replay began says only that it is done: its answer is in the stored conversation, whole.
      // One that is going is replayed from its start, so what the stored conversation has of it would be shown twice.
      const ended = first?.done || first?.value.type === "run.done";
      this.set({ turns: ended ? turns : untilLastUser(turns) });
    }
    if (failure) throw failure;
    for (let next = first; next && !next.done; next = await events.next()) yield next.value;
  }
```

`run` 去掉第三个参数：`private async run(source: Source, restore?: Turn[]): Promise<boolean>`，删掉它上面“`replay`: …”的注释，里面的 `await this.settle(epoch, replay)` 改成 `await this.settle(epoch)`。

`settle` 改成：

```ts
  /** After a Run: what the engine now holds about the session, which the events do not say. */
  private async settle(epoch: number): Promise<void> {
    const id = this.state.sessionId;
    if (!id) return;
    // The events say how a Run ended, and with it what the stored conversation would add: the answer, the question waiting
    // for the user, the calls left without a result. The conversation is read only when the stream did not say.
    const last = this.state.turns.at(-1);
    const unsaid = (last?.type === "assistant" ? last.end : undefined) === undefined;
    if (!unsaid) this.set({ resumable: leftUnanswered(this.state.turns) });
    try {
      const [history] = await Promise.all([unsaid ? this.api.history(id) : undefined, this.refreshSessions().catch(() => {}), this.refreshMcp()]);
      if (!history || epoch !== this.epoch) return;
      let turns = this.state.turns;
      if (history.form && !pendingForm(turns)) turns = applyEvent(turns, { type: "form.requested", data: history.form });
      this.set({ turns, resumable: history.interrupted });
    } catch {
      // The Run's own outcome is on screen already; a failed refresh must not replace it.
    }
  }
```

Expected: 事件已说明结局时少一次请求；打开正在运行的会话时历史只读一次，且在重放应答之后。

- [ ] **Step 4: 跑测试和类型检查**

```powershell
cd playground; pnpm typecheck; pnpm vitest run src/core/chat.test.ts
```

Expected: 都通过。

变异（每条都要变红，再还原）：把 `unsaid` 改成 `false`，`reads the stored conversation when the stream ended…` 变红；把 `this.set({ turns: ended ? turns : untilLastUser(turns) })` 改成 `this.set({ turns: untilLastUser(turns) })`，`shows the stored answer when the Run it follows ended before the replay began` 变红；删掉 `if (!unsaid) this.set({ resumable: … })` 一行，`offers continuing after a run that failed…` 变红。

---

## Task 4: 全量检查和真实环境验证

**Files:** 无新增改动。

**Checks:**

- `cd playground; pnpm typecheck; pnpm test; pnpm build`
- `git diff --check`

- [ ] **Step 1: 检查**

```powershell
cd playground; pnpm typecheck; pnpm test; pnpm build
cd ..; git diff --check
```

Expected: `pnpm test` 是 `100 passed`（现有 87 + 13 条新增：附件 3、`leftUnanswered` 3、`chat` 7；其中 `learns that a run was cut off…` 一条被换成了三条）；类型检查、构建干净；`git diff --check` 无输出。引擎没改，不用跑 `pytest`。

- [ ] **Step 2: 浏览器里看请求、附件和刷新**

用新用户 `p12`，在 `.playwright-mcp/` 里放一个 8×8 的 PNG 和一个 `note.txt`：

- 发一条带这两个文件的消息：`browser_network_requests` 看发送之后只有 `GET sessions?limit=20` 和 `GET mcp`，没有 `GET …/messages`；立即点图片和文本的芯片：图片 `naturalWidth` 是 8，文本内容显示，点“下载”不报错，没有任何 `/attachments` 请求。刷新页面再点图片：能显示（走引擎的 `id`，一次 `GET …/attachments/…/preview`）。
- 发一个会派 3 个 Subagent 的消息，**运行到一半刷新页面**：页面显示“运行中 + 停止”，Subagent 卡片都在；请求顺序是 `GET sessions` → `GET …/events` → `GET …/messages`，历史只读一次；点“停止”出现“继续”，点“继续”后又在运行，再停止。
- 让模型用 `AskForm` 问一个问题：表单显示，提交答案后显示“已回答”，请求里只有 `POST …/messages` 和 `POST …/form/reply`。
- 控制台零错误。

Expected: 都符合。浏览器验证不进测试：渲染、`Blob`、刷新时的网络顺序只有真实浏览器能证明。

- [ ] **Step 3: 清理**

删掉验证用的会话和用户 `p12`，确认 `git status` 里只有 `playground/src` 下的这几个文件、计划文件和不是我们的 `docs/research/`，删除 `.playwright-mcp/`。

---

## 修订记录

执行完 Task 1–4 后，两个评审子代理（Standards、Spec）各给了一份报告。Standards 评审没有硬性违规，但指出了两个真实问题；Spec 评审没有发现缺失或越界，并印证了其中一个。上面各任务里嵌入的代码是原型的原样，评审后改动如下，每个新测试都用“去掉修复就变红”确认过。

**已修：**

| # | 问题（谁发现） | 修正 |
|---|---|---|
| 1 | `replay()` 没有关闭底层的重放流：读历史失败后 `throw`、或外层提前停止消费时，那条 SSE 连接一直开着（Standards、Spec） | 生成器的主体包进 `try { … } finally { await events.return?.(undefined) }` |
| 2 | 打开会话时重放还没应答就被切走，`replay` 仍会去读一次已放弃的会话的历史（Standards） | 重放应答之后、读历史之前先检查 `epoch`。我最初还加了 `signal.aborted ||`，变异检查发现它多余（页面里每个 `abort()` 都伴随 `epoch++`），去掉了 |
| 3 | `settle` 用最后一个 turn 有没有 `end` 判断“流有没有说明结局”，而不是这次流有没有给出结局：`resume`/`reply` 的流一个事件都没有、或被拒时，旧的 `end` 会被当成结局，不读历史也不更新“继续”（Standards、Spec） | `run` 把“是否收到过事件”（`began`）传给 `settle`：`said = began && 最后一个 turn 有 end`。因此没有收到任何事件时（包括被拒、被 409 或 400）仍会读一次历史，这比计划里说的“只在一种情况下读”多一种，结果是正确的 |
| 4 | 重放已结束的 Run 时丢掉 `history.interrupted`，计划里写了（决定 5），但代码里没有 `shortcut:` 注释（Standards） | `replay` 里补上 `shortcut:` 注释 |
| 5 | `mimeOf` 重复了 `checkFile` 里取扩展名的代码，且 `IMAGE_MIME` 的键和 `IMAGE_EXTENSIONS` 重复，加一种图片类型要改两处（Standards） | 抽出 `extensionOf` 共用；图片类型从 `IMAGE_EXTENSIONS` 推出（`.jpg` 对应 `image/jpeg`），删掉 `IMAGE_MIME` |
| 6 | 一条测试里 `localAttachment(...)` 求值两次（Standards） | 先存到变量 |

**评审提出、有意不改（记在这里）：**

- `localAttachment(file, preview = false)` 的布尔参数、`file.data ?? ""` 把缺失的数据悄悄变成空 Blob：`fetchFile` 已经只在有 `data` 时才调用它，这是同一处的防御，不另外处理。
- 已结束的 Run 重放时 `end = "done"` 与 `stopped` 的调用卡片会同时出现（Spec 指出）：这是决定 5 已经接受的缺口，刷新后会一致；没有为它多写代码。
- `settle` 里的“双重否定”写法（Standards）：改成 `said` 之后已经不再是双重否定。
- `replay` 里读历史失败就放弃整个重放并报错（Spec 说计划没写）：和旧 `open` 里历史读失败就返回的行为一致，保持不变，并补了测试。

**新增的测试（3 条）：** `resume` 的流一个事件都没有时读历史；读历史失败时关闭重放的流；重放还没应答就被切走时不读已放弃会话的历史。

**最终数字：** `pnpm test` 是 **103 passed**（87 + 13 条计划内新增 + 3 条评审后新增）；类型检查、构建干净；`git diff --check` 无输出。真实浏览器里（改完之后又验证了一遍）：普通发送之后只有 `GET sessions` 和 `GET mcp`；运行到一半刷新，页面显示“运行中”和“停止”，停止后出现“继续”，点“继续”后又在运行；附件发送后可立即预览、下载，没有 `/attachments` 请求，刷新后走引擎 `id`；表单显示并提交，请求里只有 `POST` 两条；控制台零错误。
