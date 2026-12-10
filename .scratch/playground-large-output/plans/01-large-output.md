# 01: 消息输出很多时，playground 不再卡死

**Goal:** 一次 Run 输出很长的正文、很多工具调用或很大的参数与结果时，playground 页面在流式期间仍能响应滚动和点击，不再长时间占满主线程。

**Architecture:** 只改 `playground/`，后端和 SSE 协议不动。现状是模型每个 token 一帧，每帧都让 `useChat` 更新 `messages`，`Conversation` 随之重算 `toTurns` 并整页重渲染，每个工具卡片还会 `JSON.stringify` 全部参数并渲染进折叠的 `<details>`。这个计划分四层减负：
1. `useChat` 用 `experimental_throttle` 把消息更新合并成固定间隔一次；Subagent 的 `work` 更新同样按间隔合并。
2. `toTurns` 对不是最后一条的消息复用上次算出的 `Turn`（AI SDK 的 `replaceMessage` 只给被更新的那一条换新对象，其余消息引用不变），`Transcript` 的每一轮用 `memo`，`actions` 保持引用稳定，所以流式期间只有最后一轮重渲染。
3. 折叠的工具卡片、折叠的推理块不渲染内容；展开后参数、结果、推理文本超过 2000 字符只显示开头，附"显示全部"。
4. 先写复现脚本量出基线，改完再量，用基线定验收线。

**Tech Stack:** TypeScript、React 19、`@ai-sdk/react` 3.0.346、`ai` 6.0.343、`streamdown` 2.8.x、vitest 5 + Testing Library（jsdom）、Node 的 `http`（复现用的假引擎）、Playwright（通过会话里的 `browser_run_code_unsafe` 工具运行）。

**Spec:** 无独立 spec，需求与决定来自对话（grill 阶段，用户逐条确认）。不新增领域术语，所以不改 `CONTEXT.md`；改动容易回退，不写 ADR。

**Ticket:** 无。

**Global Constraints:**

- 只改 `playground/` 下的文件，另在 `.scratch/playground-large-output/` 放复现脚本和结果。不改 `src/lgagent/`，不改 SSE 帧格式。工具结果仍完整留在 `messages` 里。
- 本仓库装的 `@ai-sdk/react` 是 3.0.346，它的 `useChat` 选项名是 **`experimental_throttle`**（已读 `dist/index.js` 确认）；官方最新文档里写的 `throttle` 在这个版本里不存在，不要用。
- 不做虚拟列表、不做后端合并文本帧（用户明确排除）。若第 7 个任务的验收没达标，停下来向用户报告，不要自行加。
- 流式文字的刷新间隔统一为 `STREAM_THROTTLE_MS = 80`，长内容截断阈值统一为 2000 字符（沿用原来的 `clip` 默认值）。
- `Subagent` 的 `work` 只属于最后一条助手消息：`begin()` 会在每次发送、续跑、回答、取消时清空它，所以 `toTurns` 对非最后一条消息按空 `work` 处理，与现状等价。
- 保持现有行为：流式时推理块展开、结束后收起；有待答 Form 的卡片默认展开；运行中或有进度的 Subagent 卡片默认展开；用户手动展开或折叠的结果优先于默认值。
- 已知的遗留问题：HEAD 的 `Composer.tsx` 里有两个 `<textarea>`（第 72 和第 81 行），导致 `Conversation.test.tsx` 19 个用例里 13 个失败（`Found multiple elements with the role "textbox"`）。Task 1 先修它，否则后面的回归测试没有意义。这是顺带修的既有缺陷，不属于性能需求。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`
- `cd playground; pnpm build`

## Task 1: 修好重复的输入框，让基线变绿

**Files:**

- Modify: `playground/src/components/Composer.tsx:72,81`
- Test: `playground/src/components/Conversation.test.tsx`（现有用例，不改）

**Interfaces:**

- Consumes: 无
- Produces: `Composer` 只渲染一个 `<textarea aria-label="消息">`，在运行中或压缩中禁用；之后所有任务以"全部测试通过"为基线。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/Conversation.test.tsx`

- [ ] **Step 1: 确认现在是红的**

```powershell
cd playground
pnpm vitest run src/components/Conversation.test.tsx
```

Expected: `13 failed`，报错为 `Found multiple elements with the role "textbox"`。

- [ ] **Step 2: 删掉第 81 行的重复输入框，把它的 `disabled` 和占位文字并入第 72 行**

把第 72 行：

```tsx
      <textarea aria-label="消息" value={text} onChange={(e) => setText(e.target.value)} onKeyDown={key} rows={2} placeholder="输入消息…" disabled={running} />
```

改成：

```tsx
      <textarea aria-label="消息" value={text} onChange={(e) => setText(e.target.value)} onKeyDown={key} rows={2} placeholder="输入消息，Enter 发送，Shift+Enter 换行" disabled={running || compacting} />
```

再删掉第 81 行整行（`composer-bar` 里的那个 `<textarea ... disabled={running || compacting} />`）。

Expected: `Composer.tsx` 里只剩一个 `<textarea`（`Select-String "<textarea" playground/src/components/Composer.tsx` 只有一行）。

- [ ] **Step 3: 跑测试和类型检查**

```powershell
pnpm vitest run src/components/Conversation.test.tsx
pnpm typecheck
```

Expected: `19 passed`，类型检查无输出。

## Task 2: 复现脚本与基线

**Files:**

- Create: `.scratch/playground-large-output/mock-engine.mjs`
- Create: `.scratch/playground-large-output/measure.js`
- Create: `.scratch/playground-large-output/results.md`

**Interfaces:**

- Consumes: playground 的请求：`GET /sessions`、`GET /mcp`、`POST /sessions/:id/chat`（见 `playground/src/core/api.ts`、`transport.ts`）。
- Produces: 假引擎，监听 `127.0.0.1:8765`，按用户消息的文字选场景：`long`（约 5 万字的流式 Markdown 正文，每帧 12 个字符、间隔 1ms）、`tools`（40 个工具调用，每个带 5 万字符的参数和 10 万字符的结果）。`measure.js` 是交给 `browser_run_code_unsafe` 的函数，返回 `{ scenario, wallMs, longTaskCount, longTaskTotalMs, longTaskMaxMs, maxFrameGapMs, p95FrameGapMs, domNodes }`。

**Checks:**

- 本任务不改应用代码，没有类型检查与单元测试；以下面的浏览器步骤为准。
- 为什么用浏览器而不是 vitest：jsdom 没有布局和绘制，量不出主线程阻塞和掉帧。

- [ ] **Step 1: 写假引擎**

```js
// .scratch/playground-large-output/mock-engine.mjs
// A stand-in for `lgagent serve` that streams a big reply, so the page can be measured without a model.
import { createServer } from "node:http";

const port = Number(process.argv[2] ?? 8765);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sse = (frame) => `data: ${typeof frame === "string" ? frame : JSON.stringify(frame)}\n\n`;
const json = (res, body) => {
  res.writeHead(200, { "content-type": "application/json" });
  res.end(JSON.stringify(body));
};

const essay = Array.from({ length: 600 }, (_, i) => `## Section ${i}\n\nParagraph with **bold**, \`code\` and a [link](https://example.com/${i}).\n\n`).join("");

async function stream(res, scenario) {
  res.writeHead(200, { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1", "cache-control": "no-cache" });
  const send = (frame) => new Promise((resolve) => (res.write(sse(frame)) ? resolve() : res.once("drain", resolve)));
  await send({ type: "start", messageId: "a-1" });
  if (scenario === "tools") {
    for (let i = 0; i < 40; i++) {
      const id = `c${i}`;
      await send({ type: "start-step" });
      await send({ type: "tool-input-start", toolCallId: id, toolName: "write_file" });
      await send({ type: "tool-input-available", toolCallId: id, toolName: "write_file", input: { path: `f${i}.txt`, content: "x".repeat(50_000) }, providerMetadata: { lgagent: { kind: "builtin" } } });
      await send({ type: "tool-output-available", toolCallId: id, output: "y".repeat(100_000) });
      await send({ type: "finish-step" });
      await sleep(20);
    }
  } else {
    await send({ type: "start-step" });
    await send({ type: "text-start", id: "t" });
    for (let at = 0; at < essay.length; at += 12) {
      await send({ type: "text-delta", id: "t", delta: essay.slice(at, at + 12) });
      await sleep(1);
    }
    await send({ type: "text-end", id: "t" });
    await send({ type: "finish-step" });
  }
  await send({ type: "finish", finishReason: "stop" });
  res.end(sse("[DONE]"));
}

createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  if (req.method === "GET" && url.pathname === "/sessions") return json(res, { sessions: [], next_cursor: null });
  if (req.method === "GET" && url.pathname === "/mcp") return json(res, { servers: [] });
  if (req.method === "POST" && url.pathname.endsWith("/chat")) {
    let body = "";
    for await (const chunk of req) body += chunk;
    const asked = JSON.parse(body).messages?.[0]?.parts?.[0]?.text ?? "long";
    return stream(res, asked.trim() === "tools" ? "tools" : "long");
  }
  res.writeHead(404).end();
}).listen(port, "127.0.0.1", () => console.log(`mock engine on ${port}`));
```

Expected: 文件已创建。

- [ ] **Step 2: 写测量函数**

```js
// .scratch/playground-large-output/measure.js
// Passed to browser_run_code_unsafe. Set `scenario` to "long" or "tools" before running.
async (page) => {
  const scenario = "long";
  await page.addInitScript(() => {
    window.__perf = { long: [], gaps: [] };
    new PerformanceObserver((list) => list.getEntries().forEach((e) => window.__perf.long.push(e.duration))).observe({ type: "longtask", buffered: true });
    let last = performance.now();
    const tick = (now) => {
      window.__perf.gaps.push(now - last);
      last = now;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await page.goto("http://127.0.0.1:5173/");
  await page.getByRole("textbox", { name: "消息" }).fill(scenario);
  await page.getByRole("button", { name: "发送" }).click();
  const began = Date.now();
  await page.getByRole("button", { name: "停止" }).waitFor({ timeout: 30000 });
  await page.getByRole("button", { name: "发送" }).waitFor({ timeout: 180000 });
  const wallMs = Date.now() - began;
  const result = await page.evaluate(() => {
    const { long, gaps } = window.__perf;
    const sorted = [...gaps].sort((a, b) => a - b);
    return {
      longTaskCount: long.length,
      longTaskTotalMs: Math.round(long.reduce((sum, d) => sum + d, 0)),
      longTaskMaxMs: Math.round(Math.max(0, ...long)),
      maxFrameGapMs: Math.round(sorted.at(-1) ?? 0),
      p95FrameGapMs: Math.round(sorted[Math.floor(sorted.length * 0.95)] ?? 0),
      domNodes: document.querySelectorAll("*").length,
    };
  });
  return { scenario, wallMs, ...result };
};
```

Expected: 文件已创建。

- [ ] **Step 3: 起假引擎和预览页面（后台）**

```powershell
node .scratch/playground-large-output/mock-engine.mjs 8765
```

另开一个后台终端：

```powershell
cd playground
pnpm build
$env:LGAGENT_URL = "http://127.0.0.1:8765"
pnpm exec vite preview --port 5173 --strictPort
```

Expected: 打印 `mock engine on 8765`；`vite preview` 监听 `http://localhost:5173/`。用生产构建量，更接近用户看到的卡顿。若 `vite preview` 没有把 `/sessions` 转给假引擎（页面打开后报错或会话列表请求 404），改用 `pnpm exec vite --port 5173 --strictPort`（开发服务器，同样走 `server.proxy`），并且前后两次都用开发服务器量，数字只做前后对比。

- [ ] **Step 4: 量基线，两个场景各跑两次**

用 `tools.playwright.browser_run_code_unsafe` 运行 `measure.js` 的内容，把 `scenario` 分别改成 `"long"` 和 `"tools"`，每个场景跑两次，每次之间重新打开页面（脚本里已 `goto`）。

Expected: 每次返回一个包含上述字段的对象。记下四个数：`longTaskTotalMs`、`longTaskMaxMs`、`maxFrameGapMs`、`wallMs`，两次取更差的一次。

- [ ] **Step 5: 把基线写进结果文件**

新建 `.scratch/playground-large-output/results.md`，把上一步量到的数填进"基线"列：

```markdown
# 基线与验收（playground 大输出）

测量方式：`mock-engine.mjs` + `vite preview` 的生产构建 + `measure.js`，每个场景跑两次取更差。

验收线（按基线定）：改后 `longTaskTotalMs ≤ 0.25 × 基线`，且 `maxFrameGapMs ≤ max(100, 0.25 × 基线)`。

| 场景 | 指标 | 基线 | 改后 | 达标 |
|---|---|---|---|---|
| long | longTaskTotalMs | | | |
| long | longTaskMaxMs | | | |
| long | maxFrameGapMs | | | |
| long | wallMs | | | |
| tools | longTaskTotalMs | | | |
| tools | longTaskMaxMs | | | |
| tools | maxFrameGapMs | | | |
| tools | wallMs | | | |
```

Expected: 基线列八个格子都有数字；若某个场景基线的 `longTaskTotalMs` 本来就低于 100，停下来向用户报告"这个场景在本机复现不了卡顿"，不要继续按它调优。

## Task 3: 流式消息按间隔刷新

**Files:**

- Modify: `playground/src/components/Conversation.tsx:12,44-45`
- Modify: `playground/src/components/Conversation.test.tsx:1-4,30-49`（`mount` 加 `onRender`；加 `paced` 辅助函数；加用例）

**Interfaces:**

- Consumes: `useChat` 的 `experimental_throttle?: number`（`@ai-sdk/react` 3.0.346）。
- Produces: `const STREAM_THROTTLE_MS = 80`（`Conversation.tsx` 内部常量，Task 4 复用）；测试辅助 `paced(frames, pauseMs)`、`mount(..., { onRender })`。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/Conversation.test.tsx`

- [ ] **Step 1: 给测试的 `mount` 加上 Profiler，并写一个按间隔出帧的响应**

`Conversation.test.tsx` 第 1-4 行的 import 改成：

```tsx
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { UIMessage } from "ai";
import { Profiler, type ProfilerOnRenderCallback } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
```

在 `refusal` 定义之后加：

```tsx
/** Frames that arrive `pauseMs` apart, as a model's tokens do, so a page that repaints on every frame shows it. */
const paced = (frames: unknown[], pauseMs: number) => {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream({
      async start(controller) {
        for (const f of [...frames, "[DONE]"]) {
          controller.enqueue(encoder.encode(`data: ${typeof f === "string" ? f : JSON.stringify(f)}\n\n`));
          await new Promise((resolve) => setTimeout(resolve, pauseMs));
        }
        controller.close();
      },
    }),
    { status: 200, headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" } },
  );
};
```

`mount` 的签名和 `render` 改成：

```tsx
function mount(respond: (seen: Seen) => Response, over: { history?: Opened["history"]; running?: boolean; interrupted?: boolean; onCompact?: () => Promise<Opened["history"]>; onRender?: ProfilerOnRenderCallback } = {}) {
```

```tsx
  render(
    <Profiler id="conversation" onRender={over.onRender ?? (() => {})}>
      <Conversation session={session} title="t" link={chatLink(api)} {...props} />
    </Profiler>,
  );
```

Expected: 现有用例仍能编译；`over.onRender` 不传时行为不变。

- [ ] **Step 2: 写失败的测试**

在 `describe("Conversation", ...)` 里 `shows the message at once...` 用例之后加：

```tsx
  it("repaints a streaming reply every few tens of milliseconds, not once per word", async () => {
    const commits = vi.fn();
    const words = Array.from({ length: 100 }, (_, i) => ({ type: "text-delta", id: "t", delta: `w${i} ` }));
    const page = mount(() => paced([start, { type: "text-start", id: "t" }, ...words, { type: "text-end", id: "t" }, finish], 5), { onRender: commits });
    say("hi");
    expect(await screen.findByText(/w99/, {}, { timeout: 4000 })).toBeTruthy();
    await waitFor(() => expect(page.onRunEnded).toHaveBeenCalledOnce(), { timeout: 4000 });
    expect(commits.mock.calls.length).toBeLessThan(30);
  });
```

Expected: 先不改实现。

- [ ] **Step 3: 跑测试，确认红**

```powershell
cd playground
pnpm vitest run src/components/Conversation.test.tsx -t "repaints a streaming reply"
```

Expected: 失败，`expected 1xx to be less than 30`（每个词一次提交，100 多次）。

- [ ] **Step 4: 加上节流**

`Conversation.tsx` 第 12 行下面加常量：

```tsx
const NEAR_BOTTOM_PX = 60;
/** How often a streaming reply is repainted: a token per frame would repaint the whole page that often. */
const STREAM_THROTTLE_MS = 80;
```

`useChat({` 里 `resume: session.running,` 下一行加：

```tsx
    resume: session.running,
    experimental_throttle: STREAM_THROTTLE_MS,
```

Expected: 类型检查通过（若报 `experimental_throttle` 不存在，说明装的版本变了，先看 `node_modules/@ai-sdk/react/dist/index.d.ts` 里的选项名）。

- [ ] **Step 5: 跑测试和类型检查**

```powershell
pnpm vitest run src/components/Conversation.test.tsx
pnpm typecheck
```

Expected: `20 passed`；类型检查无输出。

## Task 4: Subagent 进度按间隔合并

**Files:**

- Modify: `playground/src/components/Conversation.tsx:44-63,90-96`
- Modify: `playground/src/components/Conversation.test.tsx`（加用例）

**Interfaces:**

- Consumes: `STREAM_THROTTLE_MS`（Task 3）；`addWork(work: Work, part: { type: string; data: any }): Work`（`core/transcript.ts`，不改）。
- Produces: `onData` 里 `data-subagent-*` 帧先进队列，最多每 `STREAM_THROTTLE_MS` 毫秒合并成一次 `setWork`；Run 结束、出错、重新开始前立即冲刷。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/Conversation.test.tsx`

- [ ] **Step 1: 写失败的测试**

在 `shows a Subagent's progress...` 用例之后加：

```tsx
  it("takes a Subagent's words in batches, and shows all of them once the Run is over", async () => {
    const commits = vi.fn();
    const ask = { type: "tool-input-available", toolCallId: "c1", toolName: "Task", input: { description: "dig", prompt: "p" }, providerMetadata: { lgagent: { kind: "subagent" } } };
    const snapshot = (status: string) => ({ type: "data-subagent", id: "c1", data: { subtaskId: "c1", title: "dig", status, toolCount: 0 } });
    const words = Array.from({ length: 100 }, (_, i) => ({ type: "data-subagent-delta", transient: true, data: { subtaskId: "c1", text: `d${i} ` } }));
    const page = mount(() => paced([start, ask, snapshot("running"), ...words, snapshot("completed"), finish], 3), { onRender: commits });
    say("go");
    expect(await screen.findByText(/d99/, {}, { timeout: 4000 })).toBeTruthy();
    await waitFor(() => expect(page.onRunEnded).toHaveBeenCalledOnce(), { timeout: 4000 });
    expect(commits.mock.calls.length).toBeLessThan(30);
  });
```

Expected: 先不改实现。

- [ ] **Step 2: 跑测试，确认红**

```powershell
cd playground
pnpm vitest run src/components/Conversation.test.tsx -t "in batches"
```

Expected: 失败，`expected 1xx to be less than 30`（每个 delta 一次 `setWork`）。

- [ ] **Step 3: 把 `data-subagent-*` 帧排队合并**

在 `Conversation.tsx` 的 `const following = useRef(true);` 下面加：

```tsx
  const queued = useRef<{ type: string; data: any }[]>([]);
  const flushTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  /** Applies the Subagent frames that have waited, in the order they came. */
  const flushWork = () => {
    clearTimeout(flushTimer.current);
    flushTimer.current = undefined;
    const parts = queued.current;
    queued.current = [];
    if (parts.length) setWork((w) => parts.reduce(addWork, w));
  };
  useEffect(() => () => clearTimeout(flushTimer.current), []);
```

`useChat` 里的 `onData` 改成：

```tsx
    onData: (part: any) => {
      if (part.type.startsWith("data-subagent-")) {
        queued.current.push(part);
        flushTimer.current ??= setTimeout(flushWork, STREAM_THROTTLE_MS);
        // A Run that is followed from its start says the Subagent's start again: its work starts over too.
      } else if (part.type === "data-subagent" && part.data.status === "running" && part.data.toolCount === 0) {
        flushWork();
        setWork(({ [part.data.subtaskId]: _gone, ...rest }) => rest);
      } else if (part.type === "data-mcp-needs-auth") setNeedsAuth((list) => (list.includes(part.data.server) ? list : [...list, part.data.server]));
    },
```

`onFinish` 和 `onError` 的第一行各加 `flushWork();`：

```tsx
    onFinish: ({ isError, finishReason }) => {
      flushWork();
      // A Run that ends without a reason was stopped; one that failed has said so already.
      ...
    onError: (err) => {
      flushWork();
      if (err instanceof HttpError) {
```

`begin` 里在 `setWork({});` 前先丢掉排队的旧帧：

```tsx
  const begin = () => {
    queued.current = [];
    clearTimeout(flushTimer.current);
    flushTimer.current = undefined;
    setNotice(null);
    setOutcome({});
    setResumable(false);
    setWork({});
    setNeedsAuth([]);
  };
```

Expected: 类型检查通过。

- [ ] **Step 4: 跑测试和类型检查**

```powershell
pnpm vitest run src/components/Conversation.test.tsx
pnpm typecheck
```

Expected: `21 passed`（包括原来的 `shows a Subagent's progress...`，它要求结束后所有文字、调用、结果都在）；类型检查无输出。

## Task 5: 已稳定的轮次不再重渲染

**Files:**

- Modify: `playground/src/core/transcript.ts:129-149`
- Modify: `playground/src/core/transcript.test.ts`（加用例）
- Modify: `playground/src/components/Transcript.tsx:37-43,123-148`（导出 `Actions`；加 `memo`）
- Create: `playground/src/components/Transcript.test.tsx`
- Modify: `playground/src/components/Conversation.tsx:1,84-88,149-165`（稳定的 `actions`；滚动用 `requestAnimationFrame`）

**Interfaces:**

- Consumes: `toTurns(messages: UIMessage[], view: View): Turn[]`（签名不变）。
- Produces: `toTurns` 对不是最后一条的消息，同一个 `UIMessage` 对象永远返回同一个 `Turn` 对象；`export type Actions`（`Transcript.tsx`）；`Transcript` 对未变的轮次不重渲染。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/core/transcript.test.ts src/components/Transcript.test.tsx src/components/Conversation.test.tsx`

- [ ] **Step 1: 写 `toTurns` 复用的失败测试**

在 `transcript.test.ts` 的 `describe("toTurns", ...)` 里加：

```ts
  it("gives back the same turn for a message that is not the last, so it is not worked out again while the reply grows", () => {
    const asked = user("go");
    const answered = reply({ type: "text", text: "a" });
    const again = user("more");
    const before = toTurns([asked, answered, again, reply({ type: "text", text: "b" })], view);
    const after = toTurns([asked, answered, again, reply({ type: "text", text: "b!" })], view);
    expect(after[0]).toBe(before[0]);
    expect(after[1]).toBe(before[1]);
    expect(after[2]).toBe(before[2]);
    expect(after[3]).not.toBe(before[3]);
  });
```

Expected: 先不改实现。

- [ ] **Step 2: 跑，确认红**

```powershell
cd playground
pnpm vitest run src/core/transcript.test.ts -t "same turn"
```

Expected: 失败，`expected { type: 'user', ... } to be { type: 'user', ... }`（引用不同）。

- [ ] **Step 3: 让 `toTurns` 复用非最后一条消息的 `Turn`**

`transcript.ts` 里，把 `toTurns` 整个函数（第 128-149 行）替换成：

```ts
const noView: View = { work: {}, needsAuth: [] };
/** A message that is not the last is done: what the page shows of it is worked out once, as long as the chat hands back the same message. */
const settled = new WeakMap<UIMessage, Turn>();

function turnOf(message: UIMessage, view: View): Turn {
  if (message.role === "system") return { type: "summary", text: message.parts.flatMap((p) => (p.type === "data-summary" ? [(p as unknown as { data: { text: string } }).data.text] : [])).join("") };
  if (message.role !== "user") return assistantTurn(message, view);
  const text = message.parts.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("");
  return { type: "user", text, attachments: message.parts.flatMap((p) => (p.type === "file" ? [fileRef(p)] : [])) };
}

/** A conversation as the page shows it. What `view` says belongs to the last Run: a Run that was cut short leaves its running calls stopped. */
export function toTurns(messages: UIMessage[], view: View): Turn[] {
  const turns = messages.map((message, i): Turn => {
    // Only the last reply has live work: `begin` in the page clears it whenever a Run starts again.
    if (i === messages.length - 1) return turnOf(message, view);
    let turn = settled.get(message);
    if (!turn) settled.set(message, (turn = turnOf(message, noView)));
    return turn;
  });
  const last = turns.at(-1);
  if (last?.type === "assistant") {
    last.needsAuth = view.needsAuth;
    if (view.end) {
      last.end = view.end;
      last.error = view.error;
      for (const block of last.blocks) {
        if (block.type === "tool" && block.call.status === "running") block.call.status = "stopped";
        else if (block.type === "reasoning") block.streaming = false;
      }
    }
  }
  return turns;
}
```

Expected: 类型检查通过。最后一条总是新对象，所以后面对它的改写不会污染缓存。

- [ ] **Step 4: 跑 `transcript` 测试**

```powershell
pnpm vitest run src/core/transcript.test.ts
```

Expected: 全部通过，包括新用例和原有的 `toTurns` 用例。

- [ ] **Step 5: 写 `Transcript` 不重渲染未变轮次的失败测试**

新建 `playground/src/components/Transcript.test.tsx`：

```tsx
// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Turn } from "../core/transcript.ts";
import { Transcript } from "./Transcript.tsx";

const rendered = vi.hoisted(() => [] as string[]);
vi.mock("streamdown", async () => {
  const { createElement } = await import("react");
  return {
    Streamdown: ({ children }: { children: string }) => {
      rendered.push(children);
      return createElement("div", null, children);
    },
  };
});

beforeEach(() => {
  rendered.length = 0;
});
afterEach(cleanup);

const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {} };
const answer = (text: string): Turn => ({ type: "assistant", blocks: [{ type: "text", text }], needsAuth: [] });

it("leaves a turn alone when only a later turn changes", () => {
  const settled = answer("settled answer");
  const { rerender } = render(<Transcript turns={[settled, answer("live 1")]} running actions={actions} />);
  rerender(<Transcript turns={[settled, answer("live 2")]} running actions={actions} />);
  expect(rendered.filter((text) => text === "settled answer")).toHaveLength(1);
  expect(rendered).toContain("live 2");
});
```

Expected: 先不改实现。

- [ ] **Step 6: 跑，确认红**

```powershell
pnpm vitest run src/components/Transcript.test.tsx
```

Expected: 失败，`expected [ 'settled answer', 'settled answer' ] to have a length of 1 but got 2`。

- [ ] **Step 7: `Transcript` 的每一轮用 `memo`，并导出 `Actions`**

`Transcript.tsx` 第 1 行附近：

```tsx
import { BrainCircuit, ChevronRight } from "lucide-react";
import { memo } from "react";
import { Streamdown } from "streamdown";
```

第 37 行 `type Actions = {` 改成 `export type Actions = {`。

把文件末尾的 `Transcript`（第 123-148 行）替换成：

```tsx
const TurnView = memo(function TurnView({ turn, live, actions }: { turn: Turn; live: boolean; actions: Actions }) {
  if (turn.type === "user") {
    return (
      <div className="turn user">
        {turn.text && <div className="text">{turn.text}</div>}
        {turn.attachments.length > 0 && <AttachmentChips sessionId={actions.sessionId} files={turn.attachments} />}
      </div>
    );
  }
  if (turn.type === "summary") {
    return (
      <details className="compacted">
        <summary>早前的对话已压缩</summary>
        <div className="text muted">{turn.text}</div>
      </details>
    );
  }
  return <AssistantView turn={turn} live={live} actions={actions} />;
});

export function Transcript({ turns, running, actions }: { turns: Turn[]; running: boolean; actions: Actions }) {
  return (
    <>
      {turns.map((turn, i) => (
        <TurnView key={i} turn={turn} live={running && i === turns.length - 1} actions={actions} />
      ))}
      {running && turns[turns.length - 1]?.type === "user" && (
        <div className="turn assistant">
          <i className="spinner" aria-label="正在生成" />
        </div>
      )}
    </>
  );
}
```

Expected: `Transcript.test.tsx` 通过。

- [ ] **Step 8: `Conversation` 的 `actions` 保持引用稳定，滚动合并到每帧一次**

`Conversation.tsx` 第 2 行 import 加 `useMemo`，并引入 `Actions`：

```tsx
import { useEffect, useMemo, useRef, useState } from "react";
```

```tsx
import { Transcript, type Actions } from "./Transcript.tsx";
```

把滚动的 effect（`const turns = toTurns(...)` 下面那个）替换成：

```tsx
  const turns = toTurns(messages, { ...outcome, work, needsAuth });
  useEffect(() => {
    const el = transcript.current;
    if (!el || !following.current) return;
    // Once per frame: reading `scrollHeight` forces a layout, and a commit can come more often than a frame.
    const frame = requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [turns]);
```

在 `const resume = () => {` 之前（`begin` 已定义之后）加：

```tsx
  // The handlers reach for what is current when they are called, so `actions` only changes with the Session and with whether a Run is going.
  const latest = useRef({ begin, addToolOutput, onAuthorize });
  latest.current = { begin, addToolOutput, onAuthorize };
  const actions = useMemo<Actions>(
    () => ({
      sessionId: session.id,
      busy: running,
      onReply: (callId, answer) => {
        latest.current.begin();
        void latest.current.addToolOutput({ tool: "AskForm", toolCallId: callId, output: answer });
      },
      onCancel: (callId) => {
        latest.current.begin();
        void latest.current.addToolOutput({ tool: "AskForm", toolCallId: callId, state: "output-error", errorText: "" });
      },
      onAuthorize: (server) => latest.current.onAuthorize(server),
    }),
    [session.id, running],
  );
```

把 JSX 里 `<Transcript ... actions={{ ... }} />` 整段改成：

```tsx
        <Transcript turns={turns} running={running} actions={actions} />
```

Expected: 类型检查通过；`begin` 在 Task 4 里已经在这个位置之前定义。

- [ ] **Step 9: 跑测试和类型检查**

```powershell
pnpm vitest run src/core/transcript.test.ts src/components/Transcript.test.tsx src/components/Conversation.test.tsx
pnpm typecheck
```

Expected: 全部通过；类型检查无输出。不加单独的滚动测试：滚动与布局只有真实浏览器才量得出，由 Task 7 的浏览器验证覆盖；`actions` 引用是否真的稳定也由 Task 7 的数字证明。

## Task 6: 折叠的内容不渲染，过大的内容截断

**Files:**

- Modify: `playground/src/components/Transcript.tsx:1-13,62-99`
- Modify: `playground/src/components/Conversation.test.tsx`（改 2 个现有用例，加 1 个用例）

**Interfaces:**

- Consumes: `ToolCall`、`Block`（`core/transcript.ts`，不改）。
- Produces: 组件 `Clipped({ text, as?, className? })`（`Transcript.tsx` 内部，超过 2000 字符只显示开头，附"显示全部（共 N 个字符）"按钮）；`ToolCard` 与新的 `ReasoningView` 只在展开时渲染内容。用户手动展开或折叠优先于默认状态。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm vitest run src/components/Conversation.test.tsx src/components/Transcript.test.tsx`

- [ ] **Step 1: 写失败的测试，并更新两个依赖"折叠内容在 DOM 里"的旧用例**

在 `Conversation.test.tsx` 里 `shows the reasoning of a reply, collapsed once it is over` 用例整个替换成：

```tsx
  it("shows the reasoning of a reply while it comes, and only a header once it is over, until it is opened", async () => {
    mount(() =>
      sse(
        start,
        { type: "reasoning-start", id: "r" },
        { type: "reasoning-delta", id: "r", delta: "let me think" },
        { type: "reasoning-end", id: "r" },
        ...text("the answer"),
        finish,
      ),
    );
    say("hi");
    const summary = await screen.findByText("思考过程");
    const details = summary.closest("details")!;
    expect(screen.getByText("the answer")).toBeTruthy();
    expect(details.hasAttribute("open")).toBe(false);
    expect(screen.queryByText("let me think")).toBeNull();
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(await screen.findByText("let me think")).toBeTruthy();
  });
```

`shows a Subagent's progress...` 用例里，把

```tsx
    expect(screen.getByText("grep")).toBeTruthy();
    expect(screen.getByText("3 hits")).toBeTruthy();
```

改成：

```tsx
    const call = screen.getByText("grep").closest("details")!;
    call.open = true;
    fireEvent(call, new Event("toggle"));
    expect(await screen.findByText("3 hits")).toBeTruthy();
```

并在该用例前面的 `const turns = ...` 之后新增用例（放在 `shows a Subagent's progress...` 之前）：

```tsx
  it("draws a collapsed call's arguments and result only when it is opened, and cuts what is long", async () => {
    const big = "x".repeat(5000);
    mount(() =>
      sse(
        start,
        { type: "tool-input-start", toolCallId: "w1", toolName: "write_file" },
        { type: "tool-input-available", toolCallId: "w1", toolName: "write_file", input: { content: big }, providerMetadata: { lgagent: { kind: "builtin" } } },
        { type: "tool-output-available", toolCallId: "w1", output: big },
        finish,
      ),
    );
    say("go");
    const card = (await screen.findByText("write_file")).closest("details")!;
    await waitFor(() => expect(card.textContent).toContain("完成"));
    expect(card.querySelector("pre")).toBeNull();
    card.open = true;
    fireEvent(card, new Event("toggle"));
    await waitFor(() => expect(card.querySelectorAll("pre")).toHaveLength(2));
    const more = screen.getAllByRole("button", { name: /显示全部/ });
    expect(more).toHaveLength(2);
    expect(card.querySelector("pre")!.textContent!.length).toBeLessThan(2100);
    fireEvent.click(more[0]);
    expect(card.querySelector("pre")!.textContent!.length).toBeGreaterThan(5000);
  });
```

Expected: 先不改实现。

- [ ] **Step 2: 跑，确认红**

```powershell
cd playground
pnpm vitest run src/components/Conversation.test.tsx -t "collapsed call|reasoning of a reply|Subagent's progress"
```

Expected: 三个都失败：折叠的卡片里已经有 `pre`；推理文字在折叠时仍在 DOM 里；`显示全部` 按钮不存在。

- [ ] **Step 3: 加 `Clipped`，把工具卡片和推理块改成展开时才渲染**

`Transcript.tsx` 第 1-13 行附近改成：

```tsx
import { BrainCircuit, ChevronRight } from "lucide-react";
import { memo, useMemo, useState } from "react";
import { Streamdown } from "streamdown";
import "streamdown/styles.css";
import { errorText, type AssistantTurn, type Block, type Task, type ToolCall, type Turn } from "../core/transcript.ts";
import { AttachmentChips } from "./Attachments.tsx";
import { FormCard } from "./FormCard.tsx";
import { KindBadge } from "./KindBadge.tsx";

const CLIP = 2000;
const short = (value: unknown) => {
  const text = JSON.stringify(value) ?? "";
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
};

/** Long text is drawn from its start only, until the user asks for the rest: a megabyte of it would stall the page. */
function Clipped({ text, as: Tag = "pre", className }: { text: string; as?: "pre" | "div"; className?: string }) {
  const [all, setAll] = useState(false);
  if (all || text.length <= CLIP) return <Tag className={className}>{text}</Tag>;
  return (
    <>
      <Tag className={className}>{text.slice(0, CLIP)}…</Tag>
      <button type="button" onClick={() => setAll(true)}>
        显示全部（共 {text.length} 个字符）
      </button>
    </>
  );
}

/** Whether a `<details>` is open: what the user chose, or else what it is by default. Choosing the default again hands the say back. */
function useOpen(initial: boolean) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  return [chosen ?? initial, (el: HTMLDetailsElement) => setChosen(el.open === initial ? null : el.open)] as const;
}
```

（原来的 `clip` 常量删掉，`short` 保留。）

把 `ToolCard`（原第 62-85 行）替换成：

```tsx
function ToolCard({ call, actions }: { call: ToolCall; actions: Actions | null }) {
  const asking = call.form?.state === "pending";
  const [open, toggled] = useOpen(asking || (call.kind === "subagent" && (call.status === "running" || call.task !== undefined)));
  const summary = useMemo(() => short(call.args), [call.args]);
  const showArgs = call.kind !== "subagent" && !call.form;
  const argsText = useMemo(() => (open && showArgs ? JSON.stringify(call.args, null, 2) : ""), [open, showArgs, call.args]);
  return (
    <details className={`call ${call.kind}`} open={open} onToggle={(e) => toggled(e.currentTarget)}>
      <summary>
        <ChevronRight className="trace-chevron" size={14} aria-hidden />
        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="call-args muted">{summary}</small> <Status status={label(call)} />
      </summary>
      {open && (
        <>
          {call.task && <SubagentView task={call.task} />}
          {call.form && actions && (
            <FormCard
              callId={call.id}
              fields={call.form.fields}
              state={call.form.state}
              disabled={actions.busy}
              onSubmit={(answer) => actions.onReply(call.id, answer)}
              onCancel={() => actions.onCancel(call.id)}
            />
          )}
          {showArgs && <Clipped text={argsText} />}
          {call.result !== undefined && <Clipped text={call.result} className="result" />}
        </>
      )}
    </details>
  );
}

function ReasoningView({ block }: { block: Extract<Block, { type: "reasoning" }> }) {
  const [open, toggled] = useOpen(block.streaming);
  return (
    <details className="reasoning" open={open} onToggle={(e) => toggled(e.currentTarget)}>
      <summary>
        <ChevronRight className="trace-chevron" size={14} aria-hidden />
        <BrainCircuit size={15} aria-hidden />
        {block.streaming ? "思考中…" : "思考过程"}
      </summary>
      {open && (block.streaming ? <div className="text muted">{block.text}</div> : <Clipped as="div" className="text muted" text={block.text} />)}
    </details>
  );
}
```

`BlockView` 里的推理分支改成：

```tsx
  if (block.type === "reasoning") return <ReasoningView block={block} />;
```

（把原来整段 `if (block.type === "reasoning") { return (<details ...>...</details>); }` 替换掉。）

Expected: 类型检查通过。

- [ ] **Step 4: 跑测试和类型检查**

```powershell
pnpm vitest run src/components/Conversation.test.tsx src/components/Transcript.test.tsx src/core/transcript.test.ts
pnpm typecheck
```

Expected: 全部通过；类型检查无输出。`Clipped` 只在 `>2000` 字符时多出按钮，其他展示与之前一致。

## Task 7: 复测、对照验收线、全量检查

**Files:**

- Modify: `.scratch/playground-large-output/results.md`

**Interfaces:**

- Consumes: Task 2 的 `mock-engine.mjs`、`measure.js` 和 `results.md` 里的基线与验收线。
- Produces: `results.md` 的"改后"和"达标"两列；一个结论：达标，或者未达标并停下来向用户报告。

**Checks:**

- `cd playground; pnpm typecheck`
- `cd playground; pnpm test`（全量）
- `cd playground; pnpm build`

- [ ] **Step 1: 全量单元测试、类型检查、构建**

```powershell
cd playground
pnpm typecheck
pnpm test
pnpm build
```

Expected: 类型检查无输出；`pnpm test` 全部通过（8 个测试文件，Task 1 起不再有失败）；构建成功。

- [ ] **Step 2: 重新量，场景和次数同 Task 2**

假引擎若还开着就复用；`vite preview` 要重启以加载新的构建（先停掉旧的，再执行 Task 2 Step 3 的 `pnpm build` 和 `pnpm exec vite preview ...`）。用 `browser_run_code_unsafe` 运行 `measure.js`，`long`、`tools` 各两次，取更差的一次。

Expected: 每次返回一个完整的结果对象。

- [ ] **Step 3: 填 `results.md` 的"改后"列并判定**

对每个场景判定：`longTaskTotalMs ≤ 0.25 × 基线` 且 `maxFrameGapMs ≤ max(100, 0.25 × 基线)`，把结果写进"达标"列。

Expected: 两个场景都达标 → 本计划完成。任何一个场景没达标 → 停下来，把基线、改后和 `domNodes` 给用户看，说明哪层没起作用，由用户决定是否加虚拟列表或合并后端文本帧；不要自行扩大范围。

- [ ] **Step 4: 手动抽查一遍界面（真实浏览器，`long` 场景跑完后）**

用 `browser_snapshot` 看页面：确认正文完整显示、滚动停在底部、工具卡片折叠、点开后参数与结果显示前 2000 字符并有"显示全部"按钮。

Expected: 以上都成立；`browser_console_messages` 没有新的错误。

---

## 自查

- 每条需求对应的任务：基线与复现 → Task 2、7；刷新间隔 → Task 3、4；折叠不渲染、截断 → Task 6；减少整页重渲染（`memo`、`toTurns` 复用、滚动不每帧强制布局）→ Task 5；不改后端、不做虚拟列表 → 全局约束与 Task 7 Step 3 的停止条件。
- 浏览器验证：Task 2、7 用真实浏览器量主线程阻塞和掉帧，因为 jsdom 没有布局和绘制，单元测试量不出来；Task 1、3、4、5、6 的逻辑都有 jsdom 测试。
- 测试里的数字（提交次数 `< 30`）是按"节流前 ≥ 100 次、节流后十几次"留的余量；如果机器很慢导致节流后的次数接近 30，先看是不是真有额外的重渲染，不要直接放宽阈值。
- 未核实 / 风险：`vite preview` 是否沿用 `server.proxy`（Task 2 Step 3 给了退路）；`toTurns` 的复用依赖 AI SDK 不原地修改旧消息（读源码确认 `replaceMessage` 只替换被更新的那条，升级 SDK 后要重看）；`onToggle` 的真实浏览器行为（折叠/展开）只在 jsdom 里用手动触发 `toggle` 事件测过，真实点击由 Task 7 Step 4 抽查。
