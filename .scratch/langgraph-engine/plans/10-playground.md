# 10: Playground 网页

**Goal:** 做一个网页（React + Vite + TypeScript），用来看引擎的效果：会话列表、流式对话、工具调用的种类徽标、Subagent 的过程、Form、附件、停止与续跑、MCP 服务与授权。仿照 `~/projects/agent/playground` 的界面与交互，但接口不同，不追求消息格式一致。

**Architecture:** 一个与引擎完全分开的前端项目 `playground/`，只消费现有的 HTTP + SSE 接口，不改引擎。

```
React 组件 (App, SessionList, Transcript, FormCard, McpPanel, Composer, Attachments)
      │  useSyncExternalStore
Chat（core/chat.ts：会话、发送、表单、停止、续跑、重新接上、MCP 授权）
      │ applyEvent / fromHistory                     │ Api（core/api.ts：fetch + SSE 解析）
Transcript 模型（core/transcript.ts）  <───────────── HTTP/SSE ───────────>  lgagent serve
      历史消息 与 实时事件 归并成同一种 Turn / Block / ToolCall
```

- **同一种显示结构：** 历史接口（`GET messages`）和实时事件（SSE）都归并成 `Turn[]`（用户一轮、助手一轮；助手一轮里是文字块和工具块），工具调用上带 `kind`（内置、Skill、MCP+服务名、Subagent、提问、未知），Subagent 的过程挂在 `Task` 调用下，Form 挂在 `AskForm` 调用下。
- **`Chat` 是唯一有状态的地方**，纯 TypeScript，不依赖 React，用假接口就能完整测试；组件只订阅它。
- **页面与引擎之间用 Vite 代理**（`/health`、`/sessions`、`/mcp`、`/oauth` → `LGAGENT_URL`，默认 `http://127.0.0.1:8000`），所以没有跨域要配。用户 id 是页面左上角的输入框，作为 `X-User-Id` 随每个请求发出。
- **附件用 fetch 取回再显示**（blob URL），因为请求要带用户头，不能直接用 `<img src>` 或 `<a href>`。
- **一个演示后端** `tests/playground_demo.py`：真实的引擎和 HTTP 应用，配一个脚本化的 `FakeModel`（按消息里的关键字决定调用什么），加一个 Skill、一个 stdio MCP 服务和一个要 OAuth 的 MCP 服务，不需要模型 key。它既是人看效果的入口，也是浏览器验证的固定对象。

**Tech Stack:** React 19、Vite 8、TypeScript 5.9、Vitest 5（pnpm 管理依赖）；演示后端用 Python（`FakeModel`、uvicorn）；浏览器验证用 Playwright 工具。

**Spec:** 本轮讨论：你要"做一个 playground 页面看看效果，可以仿照 `~/projects/agent/playground`，注意两者 agent api 不一样，不必将 message 格式做成一样"，并选定了方案（React + Vite + TypeScript 独立项目）和功能范围。

**Ticket:** 无。

**Global Constraints:**

- 只消费现有接口，**不改引擎**（Python 的 `src/` 一行都不动）。
- 用户 id 由页面决定并随每个请求发出（`X-User-Id`），只允许 `A-Za-z0-9_-`，前端先校验。
- 引擎的响应是 SSE（`data: {...}\r\n\r\n`，带 `: ping` 注释），解析要能容忍 CRLF、注释行、帧和多字节字符被切在任意位置。
- 刷新页面后，页面要能重新接上进行中的 Run；离开页面不会取消 Run（引擎本来就如此）。
- MCP 授权：新窗口必须在点击里同步打开（浏览器只在点击后的几秒内允许），授权页回到引擎的 `/oauth/callback` 由引擎自动完成，页面轮询状态；回不来时可以贴回调地址手工完成。
- 工具结果和参数只做展示，不执行任何东西；用户和模型的文字按纯文本渲染（`white-space: pre-wrap`），不当 HTML 解析，不引入 Markdown 渲染。
- 与引擎默认值一致的前端预检（最多 5 个附件、每个 5MB、类型白名单）只是预检，带 `shortcut:` 注释，以引擎为准。
- 单元测试只测纯逻辑（接口层、事件归并、表单、附件、`Chat`），用假的 `fetch` 或假接口；界面靠类型检查、构建和真实浏览器验证。
- 仓库约定：工作区文件是 CRLF（新文件无所谓）、不要 BOM、注释用英文（界面文字用中文，与原 playground 一致）、README 用中文。

**Checks:** 前端：`pnpm typecheck`、`pnpm test`、`pnpm build`（在 `playground/` 里）；后端：`uv run pytest -q <演示后端的测试>`，最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。

## 已确认的决定

| 议题 | 决定 |
|---|---|
| 技术方案 | React 19 + Vite + TypeScript 独立项目 `playground/`，开发时用 Vite 代理到 `lgagent serve` |
| 功能范围 | 核心（会话、对话、Form、附件、停止与续跑）、工具种类与 Subagent 过程、MCP 面板与授权；**不做**原始事件日志面板 |

我自己定的、请你在审批时一并看的细节：

1. **依赖与仓库：** `playground/` 有自己的 `package.json` 和提交进仓库的 `pnpm-lock.yaml`；`.gitignore` 增加 `node_modules/`、`dist/`、`.playwright-mcp/`。`uv run pytest` 不受影响（不依赖 node）。
2. **不提交端到端测试：** 界面用真实浏览器（Playwright 工具）按演示后端逐项验证，步骤和预期写在计划里，不加 `@playwright/test`（它要另装浏览器）。单元测试覆盖所有纯逻辑。
3. **演示后端放在 `tests/`：** `tests/playground_demo.py`，并且有自己的 5 条 pytest，免得演示脚本悄悄烂掉。
4. **重新接上进行中的 Run：** 打开一个正在运行的会话时，把历史截到最后一条用户消息，再接 `GET events`（它从这个 Run 的开头回放）。这对"发消息触发的 Run"是对的；对"Form 回答之后才继续的 Run"，只看得到回答之后的部分，写进 README 的限制。
5. **Subagent 的过程：** 实时看到的（`task.*` 事件）直接显示；刷新后只有历史，没有这些事件，卡片上给一个按钮，从 `GET .../subagents/{id}/messages` 读它自己的对话再显示。
6. **工具结果最多显示 2000 个字符**，参数在摘要里最多 80 个字符，展开能看全参数。
7. **不改引擎的返回：** 例如乐观显示的用户消息里，附件先只有名字和估算的大小，一轮结束后用历史里的附件（带 id）替换，才能预览。
8. **`docs/research/nemo-guardrails.md` 不是我的：** 工作区里有这个未跟踪的文件（今天 22:33 出现），本计划的提交会用显式路径，不会带上它。

---

## Task 1: 脚手架、接口层、SSE 解析

**Files:**

- Modify: `.gitignore`
- Create: `playground/package.json`、`playground/pnpm-lock.yaml`（`pnpm install` 生成）、`playground/tsconfig.json`、`playground/vite.config.ts`、`playground/index.html`
- Create: `playground/src/core/types.ts`、`playground/src/core/sse.ts`、`playground/src/core/api.ts`
- Test: `playground/src/core/sse.test.ts`、`playground/src/core/api.test.ts`

**Interfaces:**

- Produces（`core/types.ts`）：引擎各个响应的类型——`ToolKindName`、`KindInfo`、`AttachmentRef`、`FormField`、`FormSpec`、`HistoryMessage`、`History`、`SessionInfo`、`SessionPage`、`McpServer`、`OutgoingAttachment`、`WireEvent`。
- Produces（`core/sse.ts`）：`parseSse(buffer) -> {events, rest}`：把已到达的文本切成完整的事件和没结束的尾巴；CRLF 归一，忽略 `: ping` 注释，`data:` 后的空格可有可无。
- Produces（`core/api.ts`）：`HttpError(status, message)`；`Api(user: () => string, fetcher = fetch)`，方法 `createSession`、`listSessions(limit, cursor)`、`deleteSession`、`history`、`subagentHistory`、`send(id, text, attachments, signal)`、`resume`、`reply`、`cancelForm`、`follow`（后五个是异步生成器，流式 `WireEvent`）、`interrupt`、`attachment(id, attachmentId, {preview})`（给出 blob、类型、是否被截断）、`mcpList`、`mcpAuthorize`（`url | null`）、`mcpComplete`、`mcpCancel`。每个请求都带 `X-User-Id`；非 2xx 变成 `HttpError`，消息取引擎 `{"error"}`，没有就用状态行；流的拒绝（409 等）在读第一个事件时抛出。

**Checks:**

- `cd playground; pnpm typecheck; pnpm test`

- [ ] **Step 1: 项目文件**

`.gitignore`：

````diff
@@ -4,3 +4,6 @@ __pycache__/
 *.db
 *.db-wal
 *.db-shm
+node_modules/
+dist/
+.playwright-mcp/
````

`playground/package.json`（新文件）：

````json
{
  "name": "lgagent-playground",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "vite build",
    "typecheck": "tsc --noEmit",
    "test": "vitest run"
  },
  "dependencies": {
    "react": "^19.3.1",
    "react-dom": "^19.3.1"
  },
  "devDependencies": {
    "@types/node": "^26.6.11",
    "@types/react": "^19.3.3",
    "@types/react-dom": "^19.3.0",
    "@vitejs/plugin-react": "^6.3.0",
    "typescript": "^5.9.0",
    "vite": "^8.3.8",
    "vitest": "^5.1.0"
  }
}
````

`playground/tsconfig.json`（新文件）：

````json
{
  "compilerOptions": {
    "target": "ES2023",
    "module": "ESNext",
    "moduleResolution": "bundler",
    "jsx": "react-jsx",
    "lib": ["ES2023", "DOM", "DOM.Iterable"],
    "strict": true,
    "noEmit": true,
    "allowImportingTsExtensions": true,
    "skipLibCheck": true,
    "types": ["vite/client", "node"]
  },
  "include": ["src", "vite.config.ts"]
}
````

`playground/vite.config.ts`（新文件）：

````ts
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// `lgagent serve` listens here by default; the page talks to it through this proxy, so there is no CORS to set up.
const engine = process.env.LGAGENT_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/health": engine,
      "/sessions": engine,
      "/mcp": engine,
      "/oauth": engine,
    },
  },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
````

`playground/index.html`（新文件）：

````html
<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>lgagent playground</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
````

```powershell
cd playground
pnpm install
```

Expected: 装好 react、react-dom、vite、@vitejs/plugin-react、typescript、vitest、@types/*；生成 `pnpm-lock.yaml`（提交它）。

- [ ] **Step 2: 写失败的测试**

`playground/src/core/sse.test.ts`（新文件）：

````ts
import { describe, expect, it } from "vitest";
import { parseSse } from "./sse.ts";

describe("parseSse", () => {
  it("reads complete frames and keeps the unfinished tail", () => {
    const { events, rest } = parseSse('data: {"type":"a","data":{"n":1}}\n\ndata: {"type":"b"');
    expect(events).toEqual([{ type: "a", data: { n: 1 } }]);
    expect(rest).toBe('data: {"type":"b"');
  });

  it("accepts the CRLF line endings the server sends", () => {
    const { events, rest } = parseSse('data: {"type":"a","data":{}}\r\n\r\ndata: {"type":"b","data":{}}\r\n\r\n');
    expect(events.map((e) => e.type)).toEqual(["a", "b"]);
    expect(rest).toBe("");
  });

  it("ignores the keep-alive comments", () => {
    const { events } = parseSse(': ping - 2026-01-01\r\n\r\ndata: {"type":"a","data":{}}\r\n\r\n');
    expect(events).toHaveLength(1);
  });

  it("accepts a frame with no space after the colon", () => {
    expect(parseSse('data:{"type":"a","data":{}}\n\n').events).toHaveLength(1);
  });

  it("is not fooled by a frame split anywhere", () => {
    const text = 'data: {"type":"a","data":{"t":"é"}}\r\n\r\n';
    for (let cut = 1; cut < text.length; cut++) {
      const first = parseSse(text.slice(0, cut));
      const second = parseSse(first.rest + text.slice(cut));
      expect([...first.events, ...second.events]).toEqual([{ type: "a", data: { t: "é" } }]);
    }
  });
});
````

`playground/src/core/api.test.ts`（新文件）：

````ts
import { describe, expect, it } from "vitest";
import { Api, HttpError } from "./api.ts";
import type { WireEvent } from "./types.ts";

type Call = { url: string; method: string; headers: Record<string, string>; body?: string };

function fakeFetch(respond: (call: Call) => Response) {
  const calls: Call[] = [];
  const fetcher = (async (url: string, init: RequestInit = {}) => {
    const call = { url, method: init.method ?? "GET", headers: init.headers as Record<string, string>, body: init.body as string | undefined };
    calls.push(call);
    return respond(call);
  }) as unknown as typeof fetch;
  return { calls, api: new Api(() => "alice", fetcher) };
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function sse(chunks: string[], status = 200) {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { status, headers: { "content-type": "text/event-stream" } });
}

async function drain(stream: AsyncIterable<WireEvent>) {
  const out: WireEvent[] = [];
  for await (const event of stream) out.push(event);
  return out;
}

describe("Api", () => {
  it("sends the user on every request and reads JSON", async () => {
    const { api, calls } = fakeFetch(() => json({ session_id: "s1" }, 201));
    expect(await api.createSession()).toBe("s1");
    expect(calls[0]).toMatchObject({ url: "/sessions", method: "POST", headers: { "X-User-Id": "alice" } });
  });

  it("follows the user it is given at the time of the request", async () => {
    let user = "alice";
    const calls: Call[] = [];
    const api = new Api(
      () => user,
      (async (url: string, init: RequestInit) => {
        calls.push({ url, method: "GET", headers: init.headers as Record<string, string> });
        return json({ sessions: [], next_cursor: null });
      }) as unknown as typeof fetch,
    );
    await api.listSessions();
    user = "bob";
    await api.listSessions();
    expect(calls.map((c) => c.headers["X-User-Id"])).toEqual(["alice", "bob"]);
  });

  it("pages the session list with a limit and a cursor", async () => {
    const { api, calls } = fakeFetch(() => json({ sessions: [], next_cursor: null }));
    await api.listSessions(10, "abc=");
    expect(calls[0].url).toBe("/sessions?limit=10&cursor=abc%3D");
    await api.listSessions();
    expect(calls[1].url).toBe("/sessions?limit=20");
  });

  it("turns an error response into an HttpError carrying the server's words", async () => {
    const { api } = fakeFetch(() => json({ error: "the session is busy" }, 409));
    await expect(api.history("s1")).rejects.toMatchObject({ status: 409, message: "the session is busy" });
    await expect(api.history("s1")).rejects.toBeInstanceOf(HttpError);
  });

  it("falls back to the status when the error has no JSON body", async () => {
    const { api } = fakeFetch(() => new Response("<html>", { status: 502, statusText: "Bad Gateway" }));
    await expect(api.history("s1")).rejects.toMatchObject({ status: 502, message: "502 Bad Gateway" });
  });

  it("posts a message with its files and streams the events", async () => {
    const { api, calls } = fakeFetch(() => sse(['data: {"type":"text.delta","data":{"text":"hi"}}\r\n\r\n', 'data: {"type":"run.done","data":{}}\r\n\r\n']));
    const events = await drain(api.send("s1", "hello", [{ name: "a.txt", data: "eA==" }]));
    expect(events.map((e) => e.type)).toEqual(["text.delta", "run.done"]);
    expect(calls[0]).toMatchObject({ url: "/sessions/s1/messages", method: "POST" });
    expect(JSON.parse(calls[0].body!)).toEqual({ text: "hello", attachments: [{ name: "a.txt", data: "eA==" }] });
  });

  it("raises the refusal of a stream when it is read, before any event", async () => {
    const { api } = fakeFetch(() => json({ error: "a form is waiting for an answer" }, 409));
    await expect(drain(api.send("s1", "again", []))).rejects.toMatchObject({ status: 409 });
  });

  it("reads a stream whose frames and multi-byte characters are split across chunks", async () => {
    const frame = 'data: {"type":"text.delta","data":{"text":"你好"}}\r\n\r\n';
    const bytes = new TextEncoder().encode(frame);
    const cut = new TextEncoder().encode(frame.slice(0, frame.indexOf("你"))).length + 1; // one byte into the first character
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(bytes.slice(0, cut));
        controller.enqueue(bytes.slice(cut));
        controller.close();
      },
    });
    expect(new TextDecoder().decode(bytes.slice(0, cut))).toContain("\ufffd"); // the cut really is inside a character
    const { api } = fakeFetch(() => new Response(body, { status: 200 }));
    expect(await drain(api.resume("s1"))).toEqual([{ type: "text.delta", data: { text: "你好" } }]);
  });

  it("answers, cancels and interrupts", async () => {
    const { api, calls } = fakeFetch((call) => (call.url.endsWith("interrupt") ? new Response(null, { status: 204 }) : sse([])));
    await drain(api.reply("s1", { city: "Paris" }));
    await drain(api.cancelForm("s1", "no thanks"));
    await api.interrupt("s1");
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/sessions/s1/form/reply"],
      ["POST", "/sessions/s1/form/cancel"],
      ["POST", "/sessions/s1/interrupt"],
    ]);
    expect(JSON.parse(calls[0].body!)).toEqual({ answer: { city: "Paris" } });
    expect(JSON.parse(calls[1].body!)).toEqual({ message: "no thanks" });
  });

  it("deletes a session and follows a run", async () => {
    const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : sse([])));
    await api.deleteSession("s1");
    await drain(api.follow("s1"));
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["DELETE", "/sessions/s1"],
      ["GET", "/sessions/s1/events"],
    ]);
  });

  it("drives MCP authorization", async () => {
    const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : call.url.endsWith("complete") ? new Response(null, { status: 204 }) : json({ url: "https://auth.example/x" })));
    expect(await api.mcpAuthorize("my web")).toBe("https://auth.example/x");
    await api.mcpComplete("my web", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
    await api.mcpCancel("my web");
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/mcp/my%20web/authorize"],
      ["POST", "/mcp/my%20web/authorize/complete"],
      ["DELETE", "/mcp/my%20web/authorize"],
    ]);
    expect(JSON.parse(calls[1].body!)).toEqual({ callback_url: "http://127.0.0.1:8000/oauth/callback?code=1&state=2" });
  });

  it("fetches an attachment with the user header, so it can be shown or saved", async () => {
    const { api, calls } = fakeFetch(() => new Response("hello", { status: 200, headers: { "content-type": "text/plain; charset=utf-8", "x-preview-truncated": "true" } }));
    const file = await api.attachment("s1", "a1", { preview: true });
    expect(calls[0]).toMatchObject({ url: "/sessions/s1/attachments/a1/preview", headers: { "X-User-Id": "alice" } });
    expect(await file.blob.text()).toBe("hello");
    expect([file.contentType, file.truncated]).toEqual(["text/plain; charset=utf-8", true]);
  });
});
````

Expected: SSE 的用例覆盖完整帧与尾巴、CRLF、心跳注释、`data:` 后没有空格、**在任意位置切开都解析得出**；接口层的用例覆盖：每个请求带用户（且取请求时的用户）、列表的分页参数、错误响应的两种来源（`{"error"}` 和没有 JSON 的网关页）、发送带附件并流式读事件、流的拒绝在读取时抛出、**汉字被切在字节中间的两个分块**、答复/取消/中断的路径与请求体、删除与重新接上、MCP 授权的三个请求（含服务名里的空格被编码）、附件带用户头取回。

- [ ] **Step 3: 运行，确认红灯**

```powershell
cd playground; pnpm test
```

Expected: 两个测试文件都在收集阶段失败（`sse.ts`、`api.ts` 不存在）。

- [ ] **Step 4: 最小实现**

`playground/src/core/types.ts`（新文件）：

````ts
// The shapes `lgagent serve` sends; see the HTTP section of the README.

export type ToolKindName = "builtin" | "skill" | "mcp" | "subagent" | "form" | "unknown";
export type KindInfo = { kind: ToolKindName; server?: string };

export type AttachmentRef = { id: string; name: string; mime: string; size: number };

export type FormOption = { value: string };
export type FormField = {
  key: string;
  type: "string" | "number" | "integer" | "boolean" | "multiselect";
  label: string;
  options: FormOption[];
  custom: boolean;
};
export type FormSpec = { form_id: string; fields: FormField[] };

export type HistoryCall = { id: string; name: string; args: Record<string, unknown> } & KindInfo;
export type HistoryMessage =
  | { role: "user"; text: string; attachments?: AttachmentRef[] }
  | { role: "assistant"; text: string; tool_calls: HistoryCall[] }
  | ({ role: "tool"; id: string; name: string; content: string; status: "success" | "error" } & KindInfo);
export type History = { messages: HistoryMessage[]; form: FormSpec | null; interrupted: boolean };

export type SessionInfo = { id: string; title: string; created_at: string; updated_at: string; running: boolean };
export type SessionPage = { sessions: SessionInfo[]; next_cursor: string | null };

export type McpStatusName = "connected" | "idle" | "needs_auth" | "failed";
export type McpServer = { name: string; personal: boolean; oauth: boolean; status: McpStatusName };

export type OutgoingAttachment = { name: string; data: string };

/** One frame of an SSE stream: `{"type": ..., "data": {...}}`. */
export type WireEvent = { type: string; data: Record<string, any> };
````

`playground/src/core/sse.ts`（新文件）：

````ts
import type { WireEvent } from "./types.ts";

/**
 * Splits what has arrived of an SSE stream into its complete events and the unfinished rest.
 * The server ends lines with CRLF and sends `: ping` comments to keep the connection alive.
 */
export function parseSse(buffer: string): { events: WireEvent[]; rest: string } {
  const frames = buffer.replaceAll("\r\n", "\n").split("\n\n");
  const rest = frames.pop() ?? "";
  const events: WireEvent[] = [];
  for (const frame of frames) {
    const data = frame
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""));
    if (data.length) events.push(JSON.parse(data.join("\n")) as WireEvent);
  }
  return { events, rest };
}
````

`playground/src/core/api.ts`（新文件）：

````ts
import { parseSse } from "./sse.ts";
import type { History, McpServer, OutgoingAttachment, SessionPage, WireEvent } from "./types.ts";

export class HttpError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

type Init = { method?: string; body?: unknown; signal?: AbortSignal };

async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.error === "string") return body.error;
  } catch {
    // not JSON: a proxy's page, say
  }
  return `${res.status} ${res.statusText}`.trim();
}

/** The HTTP face of `lgagent serve`. The caller says who the user is; the server trusts it. */
export class Api {
  constructor(
    private readonly user: () => string,
    private readonly fetcher: typeof fetch = (input, init) => fetch(input, init),
  ) {}

  private async request(path: string, { method = "GET", body, signal }: Init = {}): Promise<Response> {
    const headers: Record<string, string> = { "X-User-Id": this.user() };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const res = await this.fetcher(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal });
    if (!res.ok) throw new HttpError(res.status, await errorText(res));
    return res;
  }

  private async json<T>(path: string, init?: Init): Promise<T> {
    return (await this.request(path, init)).json() as Promise<T>;
  }

  private async *stream(path: string, init: Init): AsyncGenerator<WireEvent> {
    const res = await this.request(path, init);
    const reader = res.body!.getReader();
    const decoder = new TextDecoder();
    let rest = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const parsed = parseSse(rest + decoder.decode(value, { stream: true }));
      rest = parsed.rest;
      yield* parsed.events;
    }
  }

  async createSession(): Promise<string> {
    return (await this.json<{ session_id: string }>("/sessions", { method: "POST" })).session_id;
  }

  listSessions(limit = 20, cursor?: string): Promise<SessionPage> {
    const query = new URLSearchParams({ limit: String(limit), ...(cursor ? { cursor } : {}) });
    return this.json(`/sessions?${query}`);
  }

  async deleteSession(id: string): Promise<void> {
    await this.request(`/sessions/${id}`, { method: "DELETE" });
  }

  history(id: string): Promise<History> {
    return this.json(`/sessions/${id}/messages`);
  }

  async subagentHistory(id: string, subagentId: string): Promise<History["messages"]> {
    return (await this.json<{ messages: History["messages"] }>(`/sessions/${id}/subagents/${encodeURIComponent(subagentId)}/messages`)).messages;
  }

  send(id: string, text: string, attachments: OutgoingAttachment[], signal?: AbortSignal) {
    return this.stream(`/sessions/${id}/messages`, { method: "POST", body: { text, attachments }, signal });
  }

  resume(id: string, signal?: AbortSignal) {
    return this.stream(`/sessions/${id}/resume`, { method: "POST", signal });
  }

  reply(id: string, answer: Record<string, unknown>, signal?: AbortSignal) {
    return this.stream(`/sessions/${id}/form/reply`, { method: "POST", body: { answer }, signal });
  }

  cancelForm(id: string, message?: string, signal?: AbortSignal) {
    return this.stream(`/sessions/${id}/form/cancel`, { method: "POST", body: { message }, signal });
  }

  follow(id: string, signal?: AbortSignal) {
    return this.stream(`/sessions/${id}/events`, { signal });
  }

  async interrupt(id: string): Promise<void> {
    await this.request(`/sessions/${id}/interrupt`, { method: "POST" });
  }

  /** A file of a message; fetched rather than linked, because the request has to carry the user header. */
  async attachment(sessionId: string, attachmentId: string, { preview = false } = {}) {
    const res = await this.request(`/sessions/${sessionId}/attachments/${attachmentId}${preview ? "/preview" : ""}`);
    return {
      blob: await res.blob(),
      contentType: res.headers.get("content-type") ?? "application/octet-stream",
      truncated: res.headers.get("x-preview-truncated") === "true",
    };
  }

  async mcpList(): Promise<McpServer[]> {
    return (await this.json<{ servers: McpServer[] }>("/mcp")).servers;
  }

  /** The address the user has to open; `null` when the server is authorized already. */
  async mcpAuthorize(name: string): Promise<string | null> {
    return (await this.json<{ url: string | null }>(`/mcp/${encodeURIComponent(name)}/authorize`, { method: "POST" })).url;
  }

  async mcpComplete(name: string, callbackUrl: string): Promise<void> {
    await this.request(`/mcp/${encodeURIComponent(name)}/authorize/complete`, { method: "POST", body: { callback_url: callbackUrl } });
  }

  async mcpCancel(name: string): Promise<void> {
    await this.request(`/mcp/${encodeURIComponent(name)}/authorize`, { method: "DELETE" });
  }
}
````

- [ ] **Step 5: 运行测试与类型检查**

```powershell
cd playground; pnpm test; pnpm typecheck
```

Expected: `17 passed`（SSE 5 + 接口 12），类型检查干净。

---

## Task 2: 对话的数据模型（历史和事件归并成同一种结构）

**Files:**

- Create: `playground/src/core/transcript.ts`
- Test: `playground/src/core/transcript.test.ts`

**Interfaces:**

- Produces（`core/transcript.ts`）：
  - 类型 `ToolCall`（`id`、`name`、`args`、`kind`、`server?`、`status: running|done|error`、`result?`、`task?`、`form?`）、`Task`（Subagent 的描述、状态、实时文字、它自己的调用）、`FormState`、`Block`（文字或工具）、`UserTurn`、`AssistantTurn`（`blocks`、`end?`、`error?`、`needsAuth`）、`Turn`。
  - `fromHistory(history) -> Turn[]`：用户消息成一轮；连续的助手消息和工具结果归成一轮助手，工具结果放进它回答的那个调用；`history.form` 挂到对应的 `AskForm` 调用上；`history.interrupted` 把最后一轮助手标成"已打断"。
  - `applyEvent(turns, event) -> Turn[]`：不改传入的数组。文字增量接在最后一个文字块上，工具之后另起一块；`tool.call`/`tool.result`；`task.*` 挂到发起它的 `Task` 调用下（Subagent 自己的调用没有 id，结果按名字找最早还在运行的那个）；`form.requested` 挂到 `AskForm` 调用；`mcp.needs_auth` 每个服务只记一次；`run.done`/`run.interrupted`/`run.error` 记下这一轮怎么结束，之后再有事件就忘掉（表单回答后接着跑）。重放时已经有的调用不重复显示；指向不存在的调用的事件被忽略。
  - `pendingForm(turns)`、`markForm(turns, callId, state)`。

**Checks:**

- `cd playground; pnpm test; pnpm typecheck`

- [ ] **Step 1: 写失败的测试**

`playground/src/core/transcript.test.ts`（新文件）：

````ts
import { describe, expect, it } from "vitest";
import { applyEvent, fromHistory, markForm, pendingForm, type AssistantTurn, type Turn } from "./transcript.ts";
import type { History, HistoryMessage, WireEvent } from "./types.ts";

const ev = (type: string, data: Record<string, unknown> = {}): WireEvent => ({ type, data });
const run = (events: WireEvent[], from: Turn[] = []) => events.reduce(applyEvent, from);
const last = (turns: Turn[]) => turns[turns.length - 1] as AssistantTurn;
const history = (messages: HistoryMessage[], extra: Partial<History> = {}): History => ({ messages, form: null, interrupted: false, ...extra });

const FIELDS = [{ key: "city", type: "string" as const, label: "City", options: [], custom: false }];

describe("fromHistory", () => {
  it("turns a conversation into user and assistant turns", () => {
    const turns = fromHistory(
      history([
        { role: "user", text: "hi", attachments: [{ id: "a1", name: "n.txt", mime: "text/plain", size: 3 }] },
        { role: "assistant", text: "hello", tool_calls: [] },
      ]),
    );
    expect(turns).toEqual([
      { type: "user", text: "hi", attachments: [{ id: "a1", name: "n.txt", mime: "text/plain", size: 3 }] },
      { type: "assistant", blocks: [{ type: "text", text: "hello" }], needsAuth: [] },
    ]);
  });

  it("puts a tool result into the call it answers, with the kind of tool", () => {
    const turns = fromHistory(
      history([
        { role: "user", text: "go", attachments: undefined },
        { role: "assistant", text: "", tool_calls: [{ id: "c1", name: "my_web_echo", args: { text: "x" }, kind: "mcp", server: "my_web" }, { id: "c2", name: "nope", args: {}, kind: "unknown" }] },
        { role: "tool", id: "c1", name: "my_web_echo", content: "my_web:x", status: "success", kind: "mcp", server: "my_web" },
        { role: "tool", id: "c2", name: "nope", content: "Unknown tool: nope", status: "error", kind: "unknown" },
        { role: "assistant", text: "done", tool_calls: [] },
      ]),
    );
    expect(turns).toHaveLength(2);
    const blocks = (turns[1] as AssistantTurn).blocks;
    expect(blocks.map((b) => b.type)).toEqual(["tool", "tool", "text"]);
    expect(blocks[0]).toMatchObject({ call: { id: "c1", kind: "mcp", server: "my_web", status: "done", result: "my_web:x" } });
    expect(blocks[1]).toMatchObject({ call: { id: "c2", kind: "unknown", status: "error", result: "Unknown tool: nope" } });
  });

  it("leaves a call running until its result is found", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "c1", name: "add", args: {}, kind: "builtin" }] }]));
    expect(((turns[1] as AssistantTurn).blocks[0] as any).call.status).toBe("running");
  });

  it("attaches the pending form to the call that asked it", () => {
    const turns = fromHistory(
      history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "f1", name: "AskForm", args: {}, kind: "form" }] }], { form: { form_id: "f1", fields: FIELDS } }),
    );
    expect(((turns[1] as AssistantTurn).blocks[0] as any).call.form).toEqual({ fields: FIELDS, state: "pending" });
    expect(pendingForm(turns)).toMatchObject({ callId: "f1" });
  });

  it("ignores a pending form that matches no call, and a result that matches none", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "tool", id: "zzz", name: "x", content: "", status: "success", kind: "builtin" }], { form: { form_id: "none", fields: FIELDS } }));
    expect(pendingForm(turns)).toBeUndefined();
  });

  it("marks the last assistant turn as interrupted when the server says the run was", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "t1", name: "Task", args: {}, kind: "subagent" }] }], { interrupted: true }));
    expect((turns[1] as AssistantTurn).end).toBe("interrupted");
  });
});

describe("applyEvent", () => {
  it("appends text to the same block and starts a new one after a tool", () => {
    const turns = run([ev("text.delta", { text: "Hel" }), ev("text.delta", { text: "lo" }), ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" }), ev("text.delta", { text: "done" })]);
    expect(last(turns).blocks.map((b) => (b.type === "text" ? b.text : b.call.id))).toEqual(["Hello", "c1", "done"]);
  });

  it("starts an assistant turn after the user's, and continues it after a form", () => {
    const user: Turn[] = [{ type: "user", text: "hi", attachments: [] }];
    const first = run([ev("text.delta", { text: "a" })], user);
    expect(first.map((t) => t.type)).toEqual(["user", "assistant"]);
    const again = run([ev("text.delta", { text: "b" })], first);
    expect(again).toHaveLength(2);
    expect(last(again).blocks).toEqual([{ type: "text", text: "ab" }]);
  });

  it("fills a call with its result and keeps the kind and server", () => {
    const turns = run([
      ev("tool.call", { id: "c1", name: "my_web_echo", args: { text: "x" }, kind: "mcp", server: "my_web" }),
      ev("tool.result", { id: "c1", name: "my_web_echo", content: "my_web:x", status: "success", kind: "mcp", server: "my_web" }),
    ]);
    expect(last(turns).blocks[0]).toMatchObject({ call: { kind: "mcp", server: "my_web", status: "done", result: "my_web:x" } });
  });

  it("shows a failed tool as failed", () => {
    const turns = run([ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" }), ev("tool.result", { id: "c1", name: "add", content: "Tool failed: x", status: "error", kind: "builtin" })]);
    expect(last(turns).blocks[0]).toMatchObject({ call: { status: "error", result: "Tool failed: x" } });
  });

  it("does not show the same call twice when it is replayed", () => {
    const call = ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" });
    expect(last(run([call, call])).blocks).toHaveLength(1);
  });

  it("follows a Subagent's work under the Task call that started it", () => {
    const turns = run([
      ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }),
      ev("task.started", { id: "t1", description: "add numbers" }),
      ev("task.delta", { id: "t1", text: "thinking " }),
      ev("task.delta", { id: "t1", text: "hard" }),
      ev("task.tool_call", { id: "t1", name: "add", args: { a: 1 }, kind: "builtin" }),
      ev("task.tool_call", { id: "t1", name: "my_web_echo", args: {}, kind: "mcp", server: "my_web" }),
      ev("task.tool_result", { id: "t1", name: "add", content: "3", kind: "builtin" }),
      ev("task.finished", { id: "t1" }),
      ev("tool.result", { id: "t1", name: "Task", content: "sum is 3", status: "success", kind: "subagent" }),
    ]);
    const { call } = last(turns).blocks[0] as any;
    expect(call.task).toEqual({
      description: "add numbers",
      status: "finished",
      text: "thinking hard",
      calls: [
        { name: "add", args: { a: 1 }, kind: "builtin", status: "done", result: "3" },
        { name: "my_web_echo", args: {}, kind: "mcp", server: "my_web", status: "running" },
      ],
    });
    expect(call).toMatchObject({ status: "done", result: "sum is 3" });
  });

  it("marks a Subagent that failed", () => {
    const turns = run([ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }), ev("task.started", { id: "t1", description: "x" }), ev("task.failed", { id: "t1" })]);
    expect(((last(turns).blocks[0] as any).call.task as any).status).toBe("failed");
  });

  it("puts a requested form on the call that asked it", () => {
    const turns = run([ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS }), ev("run.done")]);
    expect((last(turns).blocks[0] as any).call.form).toEqual({ fields: FIELDS, state: "pending" });
    expect(pendingForm(turns)).toMatchObject({ callId: "f1", fields: FIELDS });
  });

  it("remembers each MCP server that needs authorization once", () => {
    const turns = run([ev("mcp.needs_auth", { server: "demo" }), ev("mcp.needs_auth", { server: "demo" }), ev("mcp.needs_auth", { server: "other" })]);
    expect(last(turns).needsAuth).toEqual(["demo", "other"]);
  });

  it("records how the run ended, and forgets it when the turn goes on", () => {
    expect(last(run([ev("text.delta", { text: "a" }), ev("run.done")])).end).toBe("done");
    expect(last(run([ev("text.delta", { text: "a" }), ev("run.interrupted")])).end).toBe("interrupted");
    const failed = run([ev("text.delta", { text: "a" }), ev("run.error", { error: "TimeoutError" })]);
    expect([last(failed).end, last(failed).error]).toEqual(["error", "TimeoutError"]);
    expect(last(run([ev("run.done"), ev("text.delta", { text: "more" })])).end).toBeUndefined();
  });

  it("ignores what refers to a call it does not have", () => {
    const turns = run([ev("tool.result", { id: "zzz", name: "x", content: "", status: "success", kind: "builtin" }), ev("task.delta", { id: "zzz", text: "x" }), ev("form.requested", { form_id: "zzz", fields: FIELDS })]);
    expect(last(turns).blocks).toEqual([]);
  });

  it("does not change the turns it was given", () => {
    const before = run([ev("text.delta", { text: "a" })]);
    const frozen = JSON.stringify(before);
    run([ev("text.delta", { text: "b" })], before);
    expect(JSON.stringify(before)).toBe(frozen);
  });
});

describe("markForm", () => {
  it("records that the form was answered or cancelled", () => {
    const turns = run([ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS })]);
    expect(pendingForm(markForm(turns, "f1", "answered"))).toBeUndefined();
    expect(((last(markForm(turns, "f1", "cancelled")).blocks[0] as any).call.form as any).state).toBe("cancelled");
  });
});
````

Expected: 覆盖历史转换（用户与附件、工具结果归位并带种类与服务名、没有结果的调用仍在运行、待答表单挂对调用、对不上的表单和结果被忽略、被打断的标记），以及每种事件（文字合并与换块、助手轮的开始与延续、工具结果与失败、重放不重复、Subagent 的完整生命周期含失败、表单、授权提示去重、三种结束方式与"继续就忘掉结束"、指向不存在调用的事件、**不改传入的数组**）。

- [ ] **Step 2: 运行，确认红灯**

```powershell
cd playground; pnpm test
```

Expected: `transcript.test.ts` 在收集阶段失败，`transcript.ts` 不存在。

- [ ] **Step 3: 最小实现**

`playground/src/core/transcript.ts`（新文件）：

````ts
import type { AttachmentRef, FormField, History, KindInfo, WireEvent } from "./types.ts";

export type CallStatus = "running" | "done" | "error";

/** What a Subagent's own tool call looked like; the events carry no id for it, so a result finds its call by name. */
export type TaskCall = { name: string; args: Record<string, unknown>; status: CallStatus; result?: string } & KindInfo;
export type Task = { description: string; status: "running" | "finished" | "failed"; text: string; calls: TaskCall[] };
export type FormState = { fields: FormField[]; state: "pending" | "answered" | "cancelled" };

export type ToolCall = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: CallStatus;
  result?: string;
  /** The Subagent's work, when this call is a `Task` and its events were seen live. */
  task?: Task;
  /** The question, when this call is an `AskForm`. */
  form?: FormState;
} & KindInfo;

export type Block = { type: "text"; text: string } | { type: "tool"; call: ToolCall };
export type UserTurn = { type: "user"; text: string; attachments: AttachmentRef[] };
export type AssistantTurn = {
  type: "assistant";
  blocks: Block[];
  end?: "done" | "interrupted" | "error";
  error?: string;
  /** MCP servers the user has to authorize before a Run can use them. */
  needsAuth: string[];
};
export type Turn = UserTurn | AssistantTurn;

const blank = (): AssistantTurn => ({ type: "assistant", blocks: [], needsAuth: [] });

function kindOf(source: KindInfo): KindInfo {
  return { kind: source.kind, ...(source.server ? { server: source.server } : {}) };
}

function findCall(turns: Turn[], id: string): ToolCall | undefined {
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    if (turn.type !== "assistant") continue;
    for (const block of turn.blocks) if (block.type === "tool" && block.call.id === id) return block.call;
  }
  return undefined;
}

/** The turns of a stored conversation. Tool results are put into the calls they answer. */
export function fromHistory(history: History): Turn[] {
  const turns: Turn[] = [];
  for (const message of history.messages) {
    if (message.role === "user") {
      turns.push({ type: "user", text: message.text, attachments: message.attachments ?? [] });
    } else if (message.role === "assistant") {
      let turn = turns[turns.length - 1];
      if (turn?.type !== "assistant") turns.push((turn = blank()));
      if (message.text) turn.blocks.push({ type: "text", text: message.text });
      for (const call of message.tool_calls) {
        turn.blocks.push({ type: "tool", call: { id: call.id, name: call.name, args: call.args, status: "running", ...kindOf(call) } });
      }
    } else {
      const call = findCall(turns, message.id);
      if (call) Object.assign(call, { status: message.status === "error" ? "error" : "done", result: message.content });
    }
  }
  if (history.form) {
    const call = findCall(turns, history.form.form_id);
    if (call) call.form = { fields: history.form.fields, state: "pending" };
  }
  const tail = turns[turns.length - 1];
  if (history.interrupted && tail?.type === "assistant") tail.end = "interrupted";
  return turns;
}

function apply(turn: AssistantTurn, event: WireEvent): void {
  const d = event.data;
  const own = (): ToolCall | undefined => findCall([turn], d.id);
  if (!event.type.startsWith("run.")) delete turn.end;
  switch (event.type) {
    case "text.delta": {
      const tail = turn.blocks[turn.blocks.length - 1];
      if (tail?.type === "text") tail.text += d.text;
      else turn.blocks.push({ type: "text", text: d.text });
      break;
    }
    case "tool.call":
      if (!own()) turn.blocks.push({ type: "tool", call: { id: d.id, name: d.name, args: d.args, status: "running", ...kindOf(d as KindInfo) } });
      break;
    case "tool.result": {
      const call = own();
      if (call) Object.assign(call, { status: d.status === "error" ? "error" : "done", result: d.content });
      break;
    }
    case "task.started": {
      const call = own();
      if (call) call.task = { description: d.description, status: "running", text: "", calls: [] };
      break;
    }
    case "task.delta": {
      const task = own()?.task;
      if (task) task.text += d.text;
      break;
    }
    case "task.tool_call":
      own()?.task?.calls.push({ name: d.name, args: d.args, status: "running", ...kindOf(d as KindInfo) });
      break;
    case "task.tool_result": {
      const call = own()?.task?.calls.find((c) => c.name === d.name && c.status === "running");
      if (call) Object.assign(call, { status: "done", result: d.content });
      break;
    }
    case "task.finished":
    case "task.failed": {
      const task = own()?.task;
      if (task) task.status = event.type === "task.finished" ? "finished" : "failed";
      break;
    }
    case "form.requested": {
      const call = findCall([turn], d.form_id);
      if (call) call.form = { fields: d.fields, state: "pending" };
      break;
    }
    case "mcp.needs_auth":
      if (!turn.needsAuth.includes(d.server)) turn.needsAuth.push(d.server);
      break;
    case "run.done":
      turn.end = "done";
      break;
    case "run.interrupted":
      turn.end = "interrupted";
      break;
    case "run.error":
      turn.end = "error";
      turn.error = d.error;
      break;
  }
}

/** The turns after one more event of a Run. The Run goes on in the assistant turn that is last, or starts one after the user's. */
export function applyEvent(turns: Turn[], event: WireEvent): Turn[] {
  const tail = turns[turns.length - 1];
  const continuing = tail?.type === "assistant";
  const turn = continuing ? structuredClone(tail) : blank();
  apply(turn, event);
  return continuing ? [...turns.slice(0, -1), turn] : [...turns, turn];
}

/** The question the user has yet to answer, if any. */
export function pendingForm(turns: Turn[]): { callId: string; fields: FormField[] } | undefined {
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    if (turn.type !== "assistant") continue;
    for (const block of turn.blocks) {
      if (block.type === "tool" && block.call.form?.state === "pending") return { callId: block.call.id, fields: block.call.form.fields };
    }
  }
  return undefined;
}

/** Records what the user did with a form, so it stops asking. */
export function markForm(turns: Turn[], callId: string, state: "answered" | "cancelled"): Turn[] {
  const copy = structuredClone(turns);
  const call = findCall(copy, callId);
  if (call?.form) call.form.state = state;
  return copy;
}
````

- [ ] **Step 4: 运行测试与类型检查**

```powershell
cd playground; pnpm test; pnpm typecheck
```

Expected: `36 passed`（累计），类型检查干净。

---

## Task 3: 表单与附件的纯逻辑

**Files:**

- Create: `playground/src/core/form.ts`、`playground/src/core/attachments.ts`
- Test: `playground/src/core/form.test.ts`、`playground/src/core/attachments.test.ts`

**Interfaces:**

- Produces（`core/form.ts`）：`buildAnswer(fields, draft) -> {ok: true, answer} | {ok: false, problems}`。每种字段按引擎的规则检查（字符串非空且在给出的选项里，除非允许自己写；整数必须是整数；数字有限；布尔是布尔；多选至少一个且都在选项里），问题用"请填写「标签或 key」"。引擎还会再检查一遍，这里只省一次往返。
- Produces（`core/attachments.ts`）：`LIMITS`（5 个、5MB，带 `shortcut:` 注释说明是引擎默认值的抄本）、`ACCEPT`、`checkFile`、`readFile`（`arrayBuffer` 分块转 base64，大文件也不爆栈）、`formatSize`。

**Checks:**

- `cd playground; pnpm test; pnpm typecheck`

- [ ] **Step 1: 写失败的测试**

`playground/src/core/form.test.ts`（新文件）：

````ts
import { describe, expect, it } from "vitest";
import { buildAnswer } from "./form.ts";
import type { FormField } from "./types.ts";

const field = (over: Partial<FormField> & Pick<FormField, "key" | "type">): FormField => ({ label: "", options: [], custom: false, ...over });

describe("buildAnswer", () => {
  it("builds an answer with a value of the right type for each field", () => {
    const fields = [
      field({ key: "city", type: "string", label: "City" }),
      field({ key: "age", type: "integer" }),
      field({ key: "height", type: "number" }),
      field({ key: "ok", type: "boolean" }),
      field({ key: "tags", type: "multiselect", options: [{ value: "a" }, { value: "b" }] }),
    ];
    const draft = { city: "Paris", age: 30, height: 1.75, ok: false, tags: ["a"] };
    expect(buildAnswer(fields, draft)).toEqual({ ok: true, answer: draft });
  });

  it("names every field that is missing or wrong, by its label or else its key", () => {
    const fields = [field({ key: "city", type: "string", label: "City" }), field({ key: "age", type: "integer" }), field({ key: "ok", type: "boolean" })];
    const result = buildAnswer(fields, { city: "  ", age: 1.5 });
    expect(result.ok).toBe(false);
    expect(!result.ok && result.problems).toEqual(["City", "age", "ok"].map((name) => expect.stringContaining(name)));
  });

  it("only takes a choice that is on offer, unless the field allows its own", () => {
    const choice = field({ key: "size", type: "string", options: [{ value: "S" }, { value: "L" }] });
    expect(buildAnswer([choice], { size: "M" }).ok).toBe(false);
    expect(buildAnswer([choice], { size: "L" }).ok).toBe(true);
    expect(buildAnswer([{ ...choice, custom: true }], { size: "M" }).ok).toBe(true);
  });

  it("wants at least one choice from a multiselect, all of them on offer", () => {
    const tags = field({ key: "tags", type: "multiselect", options: [{ value: "a" }, { value: "b" }] });
    expect(buildAnswer([tags], { tags: [] }).ok).toBe(false);
    expect(buildAnswer([tags], { tags: ["z"] }).ok).toBe(false);
    expect(buildAnswer([tags], { tags: ["a", "b"] }).ok).toBe(true);
  });

  it("refuses numbers that are not finite", () => {
    expect(buildAnswer([field({ key: "n", type: "number" })], { n: Number.NaN }).ok).toBe(false);
    expect(buildAnswer([field({ key: "n", type: "number" })], { n: Number.POSITIVE_INFINITY }).ok).toBe(false);
  });
});
````

`playground/src/core/attachments.test.ts`（新文件）：

````ts
import { describe, expect, it } from "vitest";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "./attachments.ts";

describe("checkFile", () => {
  it("accepts the images and text files the engine takes", () => {
    for (const name of ["a.png", "a.JPG", "a.jpeg", "a.webp", "a.gif", "n.txt", "n.md", "d.json", "main.py", "x.tsx"]) {
      expect(checkFile({ name, size: 10 })).toBeUndefined();
    }
  });

  it("refuses other types, and files without an extension", () => {
    for (const name of ["a.exe", "a.svg", "a.pdf", "noextension", "archive.tar.gz"]) {
      expect(checkFile({ name, size: 10 })).toContain(name);
    }
  });

  it("refuses a file that is too big", () => {
    expect(checkFile({ name: "a.txt", size: LIMITS.maxBytes })).toBeUndefined();
    expect(checkFile({ name: "big.txt", size: LIMITS.maxBytes + 1 })).toContain("big.txt");
  });

  it("offers the same extensions to the file picker", () => {
    expect(ACCEPT.split(",")).toEqual(expect.arrayContaining([".png", ".txt", ".py"]));
    expect(ACCEPT).not.toContain(".exe");
  });
});

describe("readFile", () => {
  it("reads a file as base64 together with its name", async () => {
    expect(await readFile(new File(["hello"], "n.txt"))).toEqual({ name: "n.txt", data: "aGVsbG8=" });
  });

  it("keeps every byte of a binary file, also a big one", async () => {
    const bytes = Uint8Array.from({ length: 100_000 }, (_, i) => i % 256);
    const { data } = await readFile(new File([bytes], "a.png"));
    expect(Uint8Array.from(Buffer.from(data, "base64"))).toEqual(bytes);
  });
});

describe("formatSize", () => {
  it("says how big a file is", () => {
    expect([formatSize(12), formatSize(2048), formatSize(5 * 1024 * 1024)]).toEqual(["12 B", "2.0 KB", "5.0 MB"]);
  });
});
````

Expected: 表单：五种字段各取到正确类型、缺的和错的都按标签点名、选项之外不接受（除非能自己写）、多选的规则、非有限数字被拒；附件：接受引擎收的类型、拒绝其他类型和没有扩展名的、超大被拒、文件选择器的 `accept`、base64 正确且 10 万字节的二进制逐字节一致、大小的显示。

- [ ] **Step 2: 运行，确认红灯**

```powershell
cd playground; pnpm test
```

Expected: 两个新测试文件在收集阶段失败。

- [ ] **Step 3: 最小实现**

`playground/src/core/form.ts`（新文件）：

````ts
import type { FormField } from "./types.ts";

export type Draft = Record<string, unknown>;
export type BuildResult = { ok: true; answer: Record<string, unknown> } | { ok: false; problems: string[] };

const isChoice = (field: FormField, value: unknown) =>
  typeof value === "string" && value.trim() !== "" && (field.custom || field.options.length === 0 || field.options.some((o) => o.value === value));

function valid(field: FormField, value: unknown): boolean {
  switch (field.type) {
    case "string":
      return isChoice(field, value);
    case "integer":
      return Number.isInteger(value);
    case "number":
      return typeof value === "number" && Number.isFinite(value);
    case "boolean":
      return typeof value === "boolean";
    case "multiselect":
      return Array.isArray(value) && value.length > 0 && value.every((v) => field.options.some((o) => o.value === v));
  }
}

/** The answer to a form, or what is wrong with the draft. The engine checks it again; this only saves a round trip. */
export function buildAnswer(fields: FormField[], draft: Draft): BuildResult {
  const problems = fields.filter((f) => !valid(f, draft[f.key])).map((f) => `请填写「${f.label || f.key}」`);
  if (problems.length) return { ok: false, problems };
  return { ok: true, answer: Object.fromEntries(fields.map((f) => [f.key, draft[f.key]])) };
}
````

`playground/src/core/attachments.ts`（新文件）：

````ts
import type { OutgoingAttachment } from "./types.ts";

// shortcut: these are the engine's defaults (`max_attachments`, `max_attachment_bytes`) and its type lists, copied for a
// pre-check only. The engine is the authority, so change both together.
export const LIMITS = { maxBytes: 5 * 1024 * 1024, maxCount: 5 };
export const IMAGE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
export const TEXT_EXTENSIONS = [".txt", ".md", ".json", ".csv", ".log", ".yaml", ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java"];
export const ACCEPT = [...IMAGE_EXTENSIONS, ...TEXT_EXTENSIONS].join(",");

export function checkFile(file: { name: string; size: number }): string | undefined {
  if (file.size > LIMITS.maxBytes) return `${file.name} 超过 ${LIMITS.maxBytes / 1024 / 1024} MB`;
  const dot = file.name.lastIndexOf(".");
  const extension = dot < 0 ? "" : file.name.slice(dot).toLowerCase();
  if (!IMAGE_EXTENSIONS.includes(extension) && !TEXT_EXTENSIONS.includes(extension)) return `不支持的附件类型：${file.name}`;
  return undefined;
}

export async function readFile(file: File): Promise<OutgoingAttachment> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { name: file.name, data: btoa(binary) };
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
````

- [ ] **Step 4: 运行测试与类型检查**

```powershell
cd playground; pnpm test; pnpm typecheck
```

Expected: `48 passed`（累计），类型检查干净。

---

## Task 4: `Chat`：页面的全部状态与动作

**Files:**

- Create: `playground/src/core/chat.ts`
- Test: `playground/src/core/chat.test.ts`

**Interfaces:**

- Consumes：`Api` 的方法（`ApiLike`，测试里用假的）、`transcript.ts`。
- Produces（`core/chat.ts`）：`Chat(api, {user, onUser?, sleep?, authWaitMs?, pollMs?})`，`getState()`、`subscribe(listener)`；`ChatState`：`user`、`sessions`、`nextCursor`、`sessionId`、`turns`、`running`、`resumable`、`error`、`mcp`、`authorizing`。动作：
  - `start`（会话列表 + MCP 状态，打开最近的会话）、`setUser`、`refreshSessions`、`moreSessions`、`newSession`、`open`（历史；如果这个会话还在运行，截到最后一条用户消息再 `follow`）、`remove`（删掉当前的就打开下一个，没有了就清空）、`dismissError`。
  - `send`（没有会话就先创建；先乐观显示用户消息；**引擎在流开始前拒绝，就把视图还原并返回 `false`**，让页面保留输入）、`replyForm`、`cancelForm`（先标记，被拒就还原）、`resume`、`interrupt`（只请求，流自己带着"已停止"结束）。
  - 一轮结束后（`settle`）：重新读历史得到 `interrupted`（是否可续跑）和待答表单，刷新会话列表与 MCP 状态，用历史里带 id 的附件替换乐观显示的。
  - 切换会话或用户时 `epoch` 加一并中止流，旧会话迟到的事件被丢弃。
  - MCP：`refreshMcp`、`authorize(name, open)`（引擎给出地址就调用 `open(url)` 并轮询到不再是"需授权"或超时；返回 `null` 说明已授权，只刷新）、`completeAuth`、`cancelAuth`。

**Checks:**

- `cd playground; pnpm test; pnpm typecheck`

- [ ] **Step 1: 写失败的测试**

`playground/src/core/chat.test.ts`（新文件）：

````ts
import { describe, expect, it, vi } from "vitest";
import { HttpError } from "./api.ts";
import { Chat, type ApiLike } from "./chat.ts";
import type { AssistantTurn } from "./transcript.ts";
import type { History, McpServer, SessionInfo, WireEvent } from "./types.ts";

const ev = (type: string, data: Record<string, unknown> = {}): WireEvent => ({ type, data });
const session = (id: string, over: Partial<SessionInfo> = {}): SessionInfo => ({ id, title: id, created_at: "2026-01-01T00:00:00+00:00", updated_at: "2026-01-01T00:00:00+00:00", running: false, ...over });
const empty: History = { messages: [], form: null, interrupted: false };

async function* events(list: WireEvent[], then?: () => never) {
  for (const e of list) yield e;
  if (then) then();
}

/** An engine that answers from tables, so a test only says what differs. */
function fakeApi(over: Partial<Record<keyof ApiLike, unknown>> = {}) {
  const base = {
    listSessions: vi.fn(async () => ({ sessions: [] as SessionInfo[], next_cursor: null as string | null })),
    createSession: vi.fn(async () => "new1"),
    deleteSession: vi.fn(async (_id: string) => {}),
    history: vi.fn(async (): Promise<History> => empty),
    send: vi.fn(() => events([ev("text.delta", { text: "hi" }), ev("run.done")])),
    resume: vi.fn(() => events([ev("run.done")])),
    reply: vi.fn(() => events([ev("run.done")])),
    cancelForm: vi.fn(() => events([ev("run.done")])),
    follow: vi.fn(() => events([ev("run.done")])),
    interrupt: vi.fn(async () => {}),
    mcpList: vi.fn(async (): Promise<McpServer[]> => []),
    mcpAuthorize: vi.fn(async (): Promise<string | null> => "https://auth.example/x"),
    mcpComplete: vi.fn(async () => {}),
    mcpCancel: vi.fn(async () => {}),
  };
  return { ...base, ...over } as typeof base;
}

const sleep = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
const chatOf = (api: ApiLike, over = {}) => new Chat(api, { user: "alice", sleep, ...over });
const tail = (chat: Chat) => chat.getState().turns.at(-1) as AssistantTurn;

describe("Chat sessions", () => {
  it("loads the sessions and the MCP servers, and opens the most recent session", async () => {
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("s2"), session("s1")], next_cursor: "more" })),
      history: vi.fn(async () => ({ messages: [{ role: "user", text: "old question" }, { role: "assistant", text: "old answer", tool_calls: [] }], form: null, interrupted: false })),
      mcpList: vi.fn(async () => [{ name: "demo", personal: false, oauth: true, status: "needs_auth" as const }]),
    });
    const chat = chatOf(api);
    await chat.start();
    const state = chat.getState();
    expect([state.sessionId, state.nextCursor, state.sessions.map((s) => s.id)]).toEqual(["s2", "more", ["s2", "s1"]]);
    expect(api.history).toHaveBeenCalledWith("s2");
    expect(state.turns.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(state.mcp[0].name).toBe("demo");
  });

  it("starts empty when the user has no session", async () => {
    const chat = chatOf(fakeApi());
    await chat.start();
    expect([chat.getState().sessionId, chat.getState().turns]).toEqual([null, []]);
  });

  it("tells the user when the engine cannot be reached", async () => {
    const chat = chatOf(fakeApi({ listSessions: vi.fn(async () => { throw new HttpError(502, "502 Bad Gateway"); }) }));
    await chat.start();
    expect(chat.getState().error).toBe("502 Bad Gateway");
  });

  it("creates a session and opens it", async () => {
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session("new1")], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.newSession();
    expect([chat.getState().sessionId, chat.getState().sessions.map((s) => s.id)]).toEqual(["new1", ["new1"]]);
  });

  it("opens another session and shows its conversation", async () => {
    const api = fakeApi({ history: vi.fn(async (id: string) => ({ messages: [{ role: "user" as const, text: `in ${id}` }], form: null, interrupted: false })) });
    const chat = chatOf(api);
    await chat.open("s9");
    expect([chat.getState().sessionId, (chat.getState().turns[0] as any).text]).toEqual(["s9", "in s9"]);
  });

  it("pages the list with the cursor", async () => {
    const listSessions = vi.fn(async (_limit?: number, cursor?: string) => (cursor ? { sessions: [session("s3")], next_cursor: null } : { sessions: [session("s1")], next_cursor: "c1" }));
    const chat = chatOf(fakeApi({ listSessions }));
    await chat.refreshSessions();
    await chat.moreSessions();
    expect([chat.getState().sessions.map((s) => s.id), chat.getState().nextCursor]).toEqual([["s1", "s3"], null]);
    expect(listSessions).toHaveBeenLastCalledWith(expect.any(Number), "c1");
  });

  it("deletes a session and opens the next one, or none", async () => {
    const lists = [[session("s1"), session("s2")], [session("s2")], []];
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: lists.shift() ?? [], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.start();
    expect(chat.getState().sessionId).toBe("s1");
    await chat.remove("s1");
    expect([api.deleteSession.mock.calls[0][0], chat.getState().sessionId]).toEqual(["s1", "s2"]);
    await chat.remove("s2");
    expect([chat.getState().sessionId, chat.getState().turns]).toEqual([null, []]);
  });

  it("reloads everything for another user", async () => {
    let user = "alice";
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session(`of-${user}`)], next_cursor: null })) });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    await chat.start();
    await chat.setUser("bob");
    expect([chat.getState().user, chat.getState().sessionId]).toEqual(["bob", "of-bob"]);
  });
});

describe("Chat sending", () => {
  it("shows the message at once and the reply as it arrives", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    async function* slow() {
      yield ev("text.delta", { text: "Hel" });
      await gate;
      yield ev("text.delta", { text: "lo" });
      yield ev("run.done");
    }
    const api = fakeApi({ send: vi.fn(() => slow()), listSessions: vi.fn(async () => ({ sessions: [session("s1")], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.open("s1");
    const sending = chat.send("hi", []);
    await sleep();
    expect(chat.getState().running).toBe(true);
    expect(chat.getState().turns.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(tail(chat).blocks).toEqual([{ type: "text", text: "Hel" }]);
    release();
    expect(await sending).toBe(true);
    expect([chat.getState().running, tail(chat).blocks, tail(chat).end]).toEqual([false, [{ type: "text", text: "Hello" }], "done"]);
  });

  it("starts a session when there is none", async () => {
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session("new1", { title: "hi" })], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.send("hi", []);
    expect(api.createSession).toHaveBeenCalledOnce();
    expect(api.send).toHaveBeenCalledWith("new1", "hi", [], expect.anything());
    expect(chat.getState().sessions[0].title).toBe("hi");
  });

  it("sends the files along, and shows them on the message", async () => {
    const chat = chatOf(fakeApi());
    await chat.open("s1");
    await chat.send("see", [{ name: "a.txt", data: "eA==" }]);
    expect((chat.getState().turns[0] as any).attachments).toEqual([expect.objectContaining({ name: "a.txt" })]);
  });

  it("takes the message back when the engine refuses it", async () => {
    const refuse = () => (async function* () { throw new HttpError(409, "the session is busy"); })();
    const chat = chatOf(fakeApi({ send: vi.fn(refuse) }));
    await chat.open("s1");
    expect(await chat.send("hi", [])).toBe(false);
    expect([chat.getState().turns, chat.getState().error, chat.getState().running]).toEqual([[], "the session is busy", false]);
  });

  it("keeps what arrived when the stream breaks, and says so", async () => {
    const broken = () => events([ev("text.delta", { text: "part" })], () => { throw new Error("network down"); });
    const chat = chatOf(fakeApi({ send: vi.fn(broken) }));
    await chat.open("s1");
    await chat.send("hi", []);
    expect([tail(chat).blocks, chat.getState().error, chat.getState().running]).toEqual([[{ type: "text", text: "part" }], "network down", false]);
  });

  it("learns that a run was cut off from the stored conversation", async () => {
    const api = fakeApi({
      send: vi.fn(() => events([ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }), ev("run.interrupted")])),
      history: vi.fn(async () => ({ messages: [], form: null, interrupted: true })),
    });
    const chat = chatOf(api);
    await chat.open("s1");
    await chat.send("go", []);
    expect([chat.getState().resumable, tail(chat).end]).toEqual([true, "interrupted"]);
  });

  it("asks the engine to stop and lets the stream end by itself", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    await chat.open("s1");
    await chat.interrupt();
    expect(api.interrupt).toHaveBeenCalledWith("s1");
  });

  it("continues a cut-off run", async () => {
    const api = fakeApi({ history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: true })), resume: vi.fn(() => events([ev("text.delta", { text: "finished" }), ev("run.done")])) });
    const chat = chatOf(api);
    await chat.open("s1");
    expect(chat.getState().resumable).toBe(true);
    api.history.mockResolvedValue({ messages: [], form: null, interrupted: false });
    await chat.resume();
    expect([chat.getState().resumable, tail(chat).blocks]).toEqual([false, [{ type: "text", text: "finished" }]]);
  });

  it("remembers which MCP server a run could not use, and looks at the servers again afterwards", async () => {
    const api = fakeApi({ send: vi.fn(() => events([ev("mcp.needs_auth", { server: "demo" }), ev("text.delta", { text: "x" }), ev("run.done")])) });
    const chat = chatOf(api);
    await chat.open("s1");
    const before = api.mcpList.mock.calls.length;
    await chat.send("hi", []);
    expect(tail(chat).needsAuth).toEqual(["demo"]);
    expect(api.mcpList.mock.calls.length).toBeGreaterThan(before);
  });
});

describe("Chat forms", () => {
  const FIELDS = [{ key: "city", type: "string" as const, label: "City", options: [], custom: false }];
  const asking = () =>
    events([ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS }), ev("run.done")]);

  it("goes on in the same reply after the form is answered", async () => {
    const api = fakeApi({ send: vi.fn(() => asking()), reply: vi.fn(() => events([ev("tool.result", { id: "f1", name: "AskForm", content: '{"city": "Paris"}', status: "success", kind: "form" }), ev("text.delta", { text: "Paris it is" }), ev("run.done")])) });
    const chat = chatOf(api);
    await chat.open("s1");
    await chat.send("plan", []);
    expect((tail(chat).blocks[0] as any).call.form.state).toBe("pending");
    await chat.replyForm("f1", { city: "Paris" });
    expect(api.reply).toHaveBeenCalledWith("s1", { city: "Paris" }, expect.anything());
    expect(chat.getState().turns.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect((tail(chat).blocks[0] as any).call).toMatchObject({ status: "done", form: { state: "answered" } });
    expect(tail(chat).blocks[1]).toEqual({ type: "text", text: "Paris it is" });
  });

  it("cancels a form", async () => {
    const api = fakeApi({ send: vi.fn(() => asking()) });
    const chat = chatOf(api);
    await chat.open("s1");
    await chat.send("plan", []);
    await chat.cancelForm("f1");
    expect(api.cancelForm).toHaveBeenCalledWith("s1", undefined, expect.anything());
    expect((tail(chat).blocks[0] as any).call.form.state).toBe("cancelled");
  });

  it("finds the question waiting in a stored conversation", async () => {
    const api = fakeApi({ history: vi.fn(async (): Promise<History> => ({ messages: [{ role: "user", text: "plan" }, { role: "assistant", text: "", tool_calls: [{ id: "f1", name: "AskForm", args: {}, kind: "form" }] }], form: { form_id: "f1", fields: FIELDS }, interrupted: false })) });
    const chat = chatOf(api);
    await chat.open("s1");
    expect((tail(chat).blocks[0] as any).call.form.state).toBe("pending");
  });

  it("restores the form when the answer is refused", async () => {
    const api = fakeApi({ send: vi.fn(() => asking()), reply: vi.fn(() => (async function* () { throw new HttpError(400, "city: bad answer"); })()) });
    const chat = chatOf(api);
    await chat.open("s1");
    await chat.send("plan", []);
    await chat.replyForm("f1", { city: 5 });
    expect([(tail(chat).blocks[0] as any).call.form.state, chat.getState().error]).toEqual(["pending", "city: bad answer"]);
  });
});

describe("Chat switching", () => {
  it("drops what a run of the session it left still sends", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    async function* slow(signal?: AbortSignal) {
      yield ev("text.delta", { text: "first" });
      await gate;
      yield ev("text.delta", { text: "late" });
    }
    const api = fakeApi({ send: vi.fn((_i: string, _t: string, _f: unknown, signal?: AbortSignal) => slow(signal)), history: vi.fn(async (id: string) => ({ messages: [{ role: "user" as const, text: `in ${id}` }], form: null, interrupted: false })) });
    const chat = chatOf(api);
    await chat.open("s1");
    const sending = chat.send("hi", []);
    await sleep();
    await chat.open("s2");
    release();
    await sending;
    expect([chat.getState().sessionId, chat.getState().running, chat.getState().turns.map((t) => t.type)]).toEqual(["s2", false, ["user"]]);
    expect(((api.send.mock.calls[0] as unknown[])[3] as AbortSignal).aborted).toBe(true);
  });

  it("follows a run that is still going when its session is opened", async () => {
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("s1", { running: true })], next_cursor: null })),
      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }, { role: "assistant" as const, text: "half", tool_calls: [] }], form: null, interrupted: false })),
      follow: vi.fn(() => events([ev("text.delta", { text: "whole answer" }), ev("run.done")])),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(api.follow).toHaveBeenCalledWith("s1", expect.anything());
    // the replay starts from the beginning of the run, so what the stored conversation has of it is not shown twice
    expect(chat.getState().turns.map((t) => t.type)).toEqual(["user", "assistant"]);
    expect(tail(chat).blocks).toEqual([{ type: "text", text: "whole answer" }]);
  });
});

describe("Chat MCP authorization", () => {
  const status = (s: McpServer["status"]): McpServer[] => [{ name: "demo", personal: false, oauth: true, status: s }];

  it("opens the authorization page and waits until the server is connected", async () => {
    const lists = [status("needs_auth"), status("needs_auth"), status("connected")];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? status("connected")) });
    const open = vi.fn();
    const chat = chatOf(api);
    await chat.refreshMcp();
    await chat.authorize("demo", open);
    expect(open).toHaveBeenCalledWith("https://auth.example/x");
    expect(chat.getState().mcp[0].status).toBe("connected");
    expect(chat.getState().authorizing).toEqual([]);
  });

  it("only looks again when the server was authorized already", async () => {
    const api = fakeApi({ mcpAuthorize: vi.fn(async () => null), mcpList: vi.fn(async () => status("connected")) });
    const open = vi.fn();
    await chatOf(api).authorize("demo", open);
    expect(open).not.toHaveBeenCalled();
  });

  it("gives up waiting after a while, and lets the user paste the address instead", async () => {
    const api = fakeApi({ mcpList: vi.fn(async () => status("needs_auth")) });
    const chat = chatOf(api, { authWaitMs: 5, pollMs: 1, sleep: () => new Promise<void>((r) => setTimeout(r, 2)) });
    await chat.authorize("demo", vi.fn());
    expect(chat.getState().mcp[0].status).toBe("needs_auth");
    expect(chat.getState().authorizing).toEqual([]);
    await chat.completeAuth("demo", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
    expect(api.mcpComplete).toHaveBeenCalledWith("demo", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
  });

  it("reports a refusal and lets the attempt be cancelled", async () => {
    const api = fakeApi({ mcpAuthorize: vi.fn(async () => { throw new HttpError(404, "no such OAuth server"); }) });
    const chat = chatOf(api);
    await chat.authorize("nope", vi.fn());
    expect(chat.getState().error).toBe("no such OAuth server");
    await chat.cancelAuth("demo");
    expect(api.mcpCancel).toHaveBeenCalledWith("demo");
  });
});

describe("Chat subscription", () => {
  it("tells its listeners about each change, and stops when they leave", async () => {
    const chat = chatOf(fakeApi());
    const listener = vi.fn();
    const leave = chat.subscribe(listener);
    await chat.start();
    const seen = listener.mock.calls.length;
    expect(seen).toBeGreaterThan(0);
    leave();
    await chat.newSession();
    expect(listener.mock.calls.length).toBe(seen);
  });
});
````

Expected: 用一个假引擎（每个方法一个 `vi.fn`，流是异步生成器）覆盖：启动并打开最近的会话、没有会话、引擎连不上、新建、打开、分页、删除后切换、换用户重载；发送（乐观显示、流式更新、没有会话时先创建、带文件、**被拒绝时把消息拿回来**、流中途断开保留已有内容并报错、从历史得知被打断、停止、续跑、授权提示与 MCP 刷新）；表单（回答后在同一轮里接着显示、取消、从历史里找到等待中的表单、被拒绝时恢复）；切换（旧会话迟到的事件被丢弃且信号被中止、打开正在运行的会话时接上并且不重复显示）；MCP 授权（轮询到已连接、已授权则不开窗口、超时后可以贴地址、拒绝与取消）；订阅与退订。

- [ ] **Step 2: 运行，确认红灯**

```powershell
cd playground; pnpm test
```

Expected: `chat.test.ts` 在收集阶段失败，`chat.ts` 不存在。

- [ ] **Step 3: 最小实现**

`playground/src/core/chat.ts`（新文件）：

````ts
import type { Api } from "./api.ts";
import { applyEvent, fromHistory, markForm, pendingForm, type Turn } from "./transcript.ts";
import type { McpServer, OutgoingAttachment, SessionInfo, WireEvent } from "./types.ts";

export type ApiLike = Pick<
  Api,
  | "listSessions"
  | "createSession"
  | "deleteSession"
  | "history"
  | "send"
  | "resume"
  | "reply"
  | "cancelForm"
  | "follow"
  | "interrupt"
  | "mcpList"
  | "mcpAuthorize"
  | "mcpComplete"
  | "mcpCancel"
>;

export type ChatState = {
  user: string;
  sessions: SessionInfo[];
  nextCursor: string | null;
  sessionId: string | null;
  turns: Turn[];
  /** A Run is streaming into this view. */
  running: boolean;
  /** The last Run was cut off and left calls unanswered; `resume` continues it. */
  resumable: boolean;
  error: string | null;
  mcp: McpServer[];
  /** MCP servers whose authorization page the user has been sent to and which are still being waited for. */
  authorizing: string[];
};

type Options = {
  user: string;
  /** Told when the user changes, so whatever puts the user on requests follows. */
  onUser?: (user: string) => void;
  sleep?: (ms: number) => Promise<void>;
  authWaitMs?: number;
  pollMs?: number;
};

type Source = (signal: AbortSignal) => AsyncIterable<WireEvent>;

const PAGE = 20;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** The turns up to and including the user's last message: what a replay of the current Run builds on. */
function untilLastUser(turns: Turn[]): Turn[] {
  const at = turns.findLastIndex((t) => t.type === "user");
  return turns.slice(0, at + 1);
}

/** Messages sent from here show their files by name only; the stored conversation knows their ids. */
function adoptAttachments(turns: Turn[], stored: Turn[]): Turn[] {
  const users = stored.filter((t) => t.type === "user");
  let k = -1;
  return turns.map((turn) => {
    if (turn.type !== "user") return turn;
    const known = users[++k];
    return known && turn.attachments.some((a) => !a.id) ? { ...turn, attachments: known.attachments } : turn;
  });
}

/** Everything the page shows and every action it offers. A view subscribes and reads `getState()`. */
export class Chat {
  private state: ChatState;
  private readonly listeners = new Set<() => void>();
  private controller?: AbortController;
  /** Changes whenever the view moves to another session or user, so a late reply of the old one is ignored. */
  private epoch = 0;

  constructor(
    private readonly api: ApiLike,
    private readonly options: Options,
  ) {
    this.state = this.initial(options.user);
  }

  private initial(user: string): ChatState {
    return { user, sessions: [], nextCursor: null, sessionId: null, turns: [], running: false, resumable: false, error: null, mcp: [], authorizing: [] };
  }

  getState = (): ChatState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private set(patch: Partial<ChatState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  private fail(err: unknown): void {
    this.set({ error: message(err) });
  }

  dismissError(): void {
    this.set({ error: null });
  }

  private sleep = (ms: number) => (this.options.sleep ?? ((n: number) => new Promise<void>((resolve) => setTimeout(resolve, n))))(ms);

  async start(): Promise<void> {
    try {
      await this.refreshSessions();
    } catch (err) {
      this.fail(err);
      return;
    }
    const first = this.state.sessions[0];
    await Promise.all([this.refreshMcp(), first ? this.open(first.id) : Promise.resolve()]);
  }

  async setUser(user: string): Promise<void> {
    this.controller?.abort();
    this.epoch++;
    this.options.onUser?.(user);
    this.state = this.initial(user);
    this.listeners.forEach((listener) => listener());
    await this.start();
  }

  async refreshSessions(): Promise<void> {
    const page = await this.api.listSessions(PAGE);
    this.set({ sessions: page.sessions, nextCursor: page.next_cursor });
  }

  async moreSessions(): Promise<void> {
    const cursor = this.state.nextCursor;
    if (!cursor) return;
    try {
      const page = await this.api.listSessions(PAGE, cursor);
      this.set({ sessions: [...this.state.sessions, ...page.sessions], nextCursor: page.next_cursor });
    } catch (err) {
      this.fail(err);
    }
  }

  async newSession(): Promise<void> {
    try {
      const id = await this.api.createSession();
      await this.refreshSessions();
      await this.open(id);
    } catch (err) {
      this.fail(err);
    }
  }

  async open(id: string): Promise<void> {
    this.controller?.abort();
    const epoch = ++this.epoch;
    this.set({ sessionId: id, turns: [], running: false, resumable: false, error: null });
    let history;
    try {
      history = await this.api.history(id);
    } catch (err) {
      if (epoch === this.epoch) this.fail(err);
      return;
    }
    if (epoch !== this.epoch) return;
    const going = this.state.sessions.find((s) => s.id === id)?.running ?? false;
    const turns = fromHistory(history);
    // A Run that is going is replayed from its start, so what the stored conversation has of it would be shown twice.
    this.set({ turns: going ? untilLastUser(turns) : turns, resumable: history.interrupted && !going });
    if (going) await this.run((signal) => this.api.follow(id, signal));
  }

  async remove(id: string): Promise<void> {
    try {
      await this.api.deleteSession(id);
      await this.refreshSessions();
    } catch (err) {
      this.fail(err);
      return;
    }
    if (id !== this.state.sessionId) return;
    const next = this.state.sessions[0];
    if (next) await this.open(next.id);
    else {
      this.controller?.abort();
      this.epoch++;
      this.set({ sessionId: null, turns: [], running: false, resumable: false });
    }
  }

  /** Sends a message; `false` when the engine would not take it, in which case the view is as it was. */
  async send(text: string, files: OutgoingAttachment[]): Promise<boolean> {
    if (this.state.running) return false;
    let id = this.state.sessionId;
    if (!id) {
      try {
        id = await this.api.createSession();
      } catch (err) {
        this.fail(err);
        return false;
      }
      this.epoch++;
      this.set({ sessionId: id });
    }
    const before = this.state.turns;
    const attachments = files.map((f) => ({ id: "", name: f.name, mime: "", size: Math.floor((f.data.length * 3) / 4) }));
    this.set({ turns: [...before, { type: "user", text, attachments }] });
    const sessionId = id;
    return this.run((signal) => this.api.send(sessionId, text, files, signal), before);
  }

  async replyForm(callId: string, answer: Record<string, unknown>): Promise<boolean> {
    const id = this.state.sessionId;
    if (!id) return false;
    const before = this.state.turns;
    this.set({ turns: markForm(before, callId, "answered") });
    return this.run((signal) => this.api.reply(id, answer, signal), before);
  }

  async cancelForm(callId: string, reason?: string): Promise<boolean> {
    const id = this.state.sessionId;
    if (!id) return false;
    const before = this.state.turns;
    this.set({ turns: markForm(before, callId, "cancelled") });
    return this.run((signal) => this.api.cancelForm(id, reason, signal), before);
  }

  async resume(): Promise<boolean> {
    const id = this.state.sessionId;
    if (!id || this.state.running) return false;
    return this.run((signal) => this.api.resume(id, signal));
  }

  /** Asks the engine to stop the Run; the stream then ends by itself, saying so. */
  async interrupt(): Promise<void> {
    const id = this.state.sessionId;
    if (!id) return;
    try {
      await this.api.interrupt(id);
    } catch (err) {
      this.fail(err);
    }
  }

  private async run(source: Source, restore?: Turn[]): Promise<boolean> {
    const epoch = this.epoch;
    const controller = (this.controller = new AbortController());
    this.set({ running: true, resumable: false, error: null });
    let began = false;
    try {
      for await (const event of source(controller.signal)) {
        if (epoch !== this.epoch) return true;
        began = true;
        this.set({ turns: applyEvent(this.state.turns, event) });
      }
    } catch (err) {
      if (epoch !== this.epoch || controller.signal.aborted) return true;
      // Refused before it began: put the view back, so the user can try again.
      if (!began && restore) this.set({ turns: restore });
      this.fail(err);
      return began;
    } finally {
      if (epoch === this.epoch) {
        this.set({ running: false });
        await this.settle(epoch);
      }
    }
    return true;
  }

  /** After a Run: what the engine now holds about the session, which the events do not say. */
  private async settle(epoch: number): Promise<void> {
    const id = this.state.sessionId;
    if (!id) return;
    try {
      const [history] = await Promise.all([this.api.history(id), this.refreshSessions().catch(() => {}), this.refreshMcp()]);
      if (epoch !== this.epoch) return;
      let turns = adoptAttachments(this.state.turns, fromHistory(history));
      if (history.form && !pendingForm(turns)) turns = applyEvent(turns, { type: "form.requested", data: history.form });
      this.set({ turns, resumable: history.interrupted });
    } catch {
      // The Run's own outcome is on screen already; a failed refresh must not replace it.
    }
  }

  async refreshMcp(): Promise<void> {
    try {
      this.set({ mcp: await this.api.mcpList() });
    } catch {
      // The MCP panel is optional; an unreachable status endpoint must not block the chat.
    }
  }

  /** Sends the user to the authorization page and waits until the server is connected, or for a while. */
  async authorize(name: string, open: (url: string) => void): Promise<void> {
    let url: string | null;
    try {
      url = await this.api.mcpAuthorize(name);
    } catch (err) {
      this.fail(err);
      return;
    }
    if (url === null) return this.refreshMcp();
    open(url);
    this.set({ authorizing: [...this.state.authorizing, name] });
    const deadline = Date.now() + (this.options.authWaitMs ?? 180_000);
    try {
      while (Date.now() < deadline) {
        await this.sleep(this.options.pollMs ?? 1500);
        await this.refreshMcp();
        if (this.state.mcp.find((m) => m.name === name)?.status !== "needs_auth") break;
      }
    } finally {
      this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
    }
  }

  /** For when the browser could not come back to the engine by itself: the address it ended up on. */
  async completeAuth(name: string, callbackUrl: string): Promise<void> {
    try {
      await this.api.mcpComplete(name, callbackUrl);
      await this.refreshMcp();
    } catch (err) {
      this.fail(err);
    }
  }

  async cancelAuth(name: string): Promise<void> {
    try {
      await this.api.mcpCancel(name);
    } catch (err) {
      this.fail(err);
    }
    this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
  }
}
````

- [ ] **Step 4: 运行测试与类型检查**

```powershell
cd playground; pnpm test; pnpm typecheck
```

Expected: `76 passed`（累计），类型检查干净（测试里 `fakeApi` 的类型要保留 `vi.fn` 的 mock 类型，实现里已经处理）。

---

## Task 5: 界面组件、样式、入口

**Files:**

- Create: `playground/src/useChat.ts`、`playground/src/main.tsx`、`playground/src/App.tsx`、`playground/src/styles.css`
- Create: `playground/src/components/KindBadge.tsx`、`FormCard.tsx`、`Attachments.tsx`、`Transcript.tsx`、`SessionList.tsx`、`McpPanel.tsx`、`Composer.tsx`

**Interfaces:**

- `useChat.ts`：单例 `api`（用户来自 `localStorage`，默认 `alice`）、`chat`、`useChatState()`（`useSyncExternalStore`）。
- 组件：`KindBadge`（内置/Skill/MCP·服务名/Subagent/提问/未知，各一种颜色）；`FormCard`（五种字段，提交前用 `buildAnswer`，已回答/已取消后只显示结果）；`AttachmentChips` + 预览弹窗（图片或文本，截断时说明，下载）；`Transcript`（用户气泡、助手的文字块与工具卡片——卡片是 `<details>`，摘要里有徽标、名字、参数摘要、状态；Subagent 卡片里是实时过程或"查看 Subagent 的过程"按钮；表单卡片；授权提示；结束状态）；`SessionList`；`McpPanel`（状态、授权按钮、等待时的粘贴框）；`Composer`（回车发送、Shift+回车换行、文件选择与预检、发送被拒时保留输入、运行时变成"停止"）；`App`（侧栏：用户、新建、会话、MCP；主区：标题、"继续"提示、对话、错误条、输入区；点击里同步开授权窗口）。

**Checks:**

- `cd playground; pnpm typecheck; pnpm build; pnpm test`
- 界面靠类型检查、构建和 Task 6 的真实浏览器验证。这里不写组件的单元测试：组件几乎没有逻辑（逻辑都在 Task 2–4 的纯 TypeScript 里），而它们的样子和交互只有在真实浏览器里才能证明。

- [ ] **Step 1: 入口与状态**

`playground/src/useChat.ts`（新文件）：

````ts
import { useSyncExternalStore } from "react";
import { Api } from "./core/api.ts";
import { Chat } from "./core/chat.ts";

const USER_KEY = "lgagent.playground.user";

let user = localStorage.getItem(USER_KEY) ?? "alice";

/** The engine trusts whoever the request says it is; the page lets you say it, to see how users are kept apart. */
export const api = new Api(() => user);
export const chat = new Chat(api, {
  user,
  onUser: (next) => {
    user = next;
    localStorage.setItem(USER_KEY, next);
  },
});

export const useChatState = () => useSyncExternalStore(chat.subscribe, chat.getState);
````

`playground/src/main.tsx`（新文件）：

````tsx
import { createRoot } from "react-dom/client";
import { App } from "./App.tsx";
import "./styles.css";

createRoot(document.getElementById("root")!).render(<App />);
````

- [ ] **Step 2: 叶子组件**

`playground/src/components/KindBadge.tsx`（新文件）：

````tsx
import type { ToolKindName } from "../core/types.ts";

const LABEL: Record<ToolKindName, string> = {
  builtin: "内置",
  skill: "Skill",
  mcp: "MCP",
  subagent: "Subagent",
  form: "提问",
  unknown: "未知",
};

/** What kind of tool a call was; an MCP tool also says which server it came from. */
export function KindBadge({ kind, server }: { kind: ToolKindName; server?: string }) {
  return (
    <span className={`badge kind-${kind}`} title={server ? `MCP 服务 ${server}` : LABEL[kind]}>
      {LABEL[kind]}
      {server && <b>{server}</b>}
    </span>
  );
}
````

`playground/src/components/FormCard.tsx`（新文件）：

````tsx
import { useState } from "react";
import { buildAnswer, type Draft } from "../core/form.ts";
import type { FormField } from "../core/types.ts";

function Field({ formId, field, value, onChange }: { formId: string; field: FormField; value: unknown; onChange: (v: unknown) => void }) {
  const [own, setOwn] = useState("");
  const name = `${formId}-${field.key}`;
  const head = <div className="field-label">{field.label || field.key}</div>;

  switch (field.type) {
    case "boolean":
      return (
        <div className="form-field">
          {head}
          <label>
            <input type="radio" name={name} checked={value === true} onChange={() => onChange(true)} /> 是
          </label>
          <label>
            <input type="radio" name={name} checked={value === false} onChange={() => onChange(false)} /> 否
          </label>
        </div>
      );
    case "integer":
    case "number":
      return (
        <div className="form-field">
          {head}
          <input
            type="number"
            step={field.type === "integer" ? 1 : "any"}
            value={typeof value === "number" ? value : ""}
            onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
          />
        </div>
      );
    case "multiselect": {
      const chosen = Array.isArray(value) ? (value as string[]) : [];
      return (
        <div className="form-field">
          {head}
          {field.options.map((o) => (
            <label key={o.value}>
              <input
                type="checkbox"
                checked={chosen.includes(o.value)}
                onChange={(e) => onChange(e.target.checked ? [...chosen, o.value] : chosen.filter((v) => v !== o.value))}
              />{" "}
              {o.value}
            </label>
          ))}
        </div>
      );
    }
    default:
      return (
        <div className="form-field">
          {head}
          {field.options.map((o) => (
            <label key={o.value}>
              <input
                type="radio"
                name={name}
                checked={value === o.value}
                onChange={() => {
                  setOwn("");
                  onChange(o.value);
                }}
              />{" "}
              {o.value}
            </label>
          ))}
          {(field.custom || field.options.length === 0) && (
            <input
              type="text"
              placeholder={field.options.length ? "其他（自己写）" : "请输入"}
              value={own}
              onChange={(e) => {
                setOwn(e.target.value);
                onChange(e.target.value);
              }}
            />
          )}
        </div>
      );
  }
}

/** A question the Agent asked the user; the Run waits until it is answered or cancelled. */
export function FormCard({
  callId,
  fields,
  state,
  disabled,
  onSubmit,
  onCancel,
}: {
  callId: string;
  fields: FormField[];
  state: "pending" | "answered" | "cancelled";
  disabled: boolean;
  onSubmit: (answer: Record<string, unknown>) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Draft>({});
  const [problem, setProblem] = useState<string | null>(null);

  if (state !== "pending") return <p className="form-done">{state === "answered" ? "已回答" : "已取消"}</p>;

  const submit = () => {
    const built = buildAnswer(fields, draft);
    if (!built.ok) return setProblem(built.problems.join("；"));
    setProblem(null);
    onSubmit(built.answer);
  };

  return (
    <fieldset className="form-card" disabled={disabled}>
      <legend>Agent 的问题</legend>
      {fields.map((f) => (
        <Field key={f.key} formId={callId} field={f} value={draft[f.key]} onChange={(v) => setDraft((d) => ({ ...d, [f.key]: v }))} />
      ))}
      {problem && <p role="alert">{problem}</p>}
      <div className="row">
        <button type="button" className="primary" onClick={submit}>
          提交回答
        </button>
        <button type="button" onClick={onCancel}>
          取消
        </button>
      </div>
    </fieldset>
  );
}
````

`playground/src/components/Attachments.tsx`（新文件）：

````tsx
import { useEffect, useState } from "react";
import { api } from "../useChat.ts";
import { formatSize } from "../core/attachments.ts";
import type { AttachmentRef } from "../core/types.ts";

type Body = { kind: "image"; src: string } | { kind: "text"; text: string; truncated: boolean } | { kind: "error"; message: string };

/** The files that came with a message. They are fetched, not linked: the request has to say who is asking. */
export function AttachmentChips({ sessionId, files }: { sessionId: string; files: AttachmentRef[] }) {
  const [open, setOpen] = useState<AttachmentRef | null>(null);
  return (
    <div className="chips">
      {files.map((f, i) =>
        f.id ? (
          <button key={f.id} type="button" className="chip" onClick={() => setOpen(f)}>
            📎 {f.name} <small>{formatSize(f.size)}</small>
          </button>
        ) : (
          <span key={i} className="chip">
            📎 {f.name}
          </span>
        ),
      )}
      {open && <Preview sessionId={sessionId} file={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function Preview({ sessionId, file, onClose }: { sessionId: string; file: AttachmentRef; onClose: () => void }) {
  const [body, setBody] = useState<Body | null>(null);

  useEffect(() => {
    let url: string | undefined;
    let gone = false;
    api
      .attachment(sessionId, file.id, { preview: true })
      .then(async (got) => {
        if (gone) return;
        if (got.contentType.startsWith("image/")) setBody({ kind: "image", src: (url = URL.createObjectURL(got.blob)) });
        else setBody({ kind: "text", text: await got.blob.text(), truncated: got.truncated });
      })
      .catch((err: unknown) => !gone && setBody({ kind: "error", message: err instanceof Error ? err.message : String(err) }));
    return () => {
      gone = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [sessionId, file.id]);

  const download = async () => {
    const got = await api.attachment(sessionId, file.id);
    const url = URL.createObjectURL(got.blob);
    const link = Object.assign(document.createElement("a"), { href: url, download: file.name });
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="modal" role="dialog" aria-label={file.name}>
      <div className="modal-body">
        <div className="row">
          <strong>{file.name}</strong>
          <span className="grow" />
          <button type="button" onClick={download}>
            下载
          </button>
          <button type="button" onClick={onClose}>
            关闭
          </button>
        </div>
        {body === null && <p>加载中…</p>}
        {body?.kind === "image" && <img src={body.src} alt={file.name} />}
        {body?.kind === "text" && (
          <>
            <pre>{body.text}</pre>
            {body.truncated && <p className="muted">只显示了前 100 KB，完整内容请下载。</p>}
          </>
        )}
        {body?.kind === "error" && <p role="alert">{body.message}</p>}
      </div>
    </div>
  );
}
````

- [ ] **Step 3: 对话、列表、MCP、输入框**

`playground/src/components/Transcript.tsx`（新文件）：

````tsx
import { useState } from "react";
import { api } from "../useChat.ts";
import { fromHistory, type AssistantTurn, type Block, type ToolCall, type Turn } from "../core/transcript.ts";
import { AttachmentChips } from "./Attachments.tsx";
import { FormCard } from "./FormCard.tsx";
import { KindBadge } from "./KindBadge.tsx";

const clip = (text: string, limit = 2000) => (text.length > limit ? `${text.slice(0, limit)}…（共 ${text.length} 个字符）` : text);
const short = (value: unknown) => {
  const text = JSON.stringify(value) ?? "";
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
};

const STATUS = { running: "运行中", done: "完成", error: "失败" } as const;

function Status({ status }: { status: keyof typeof STATUS }) {
  return (
    <span className={`status ${status}`}>
      {status === "running" && <i className="spinner" aria-hidden />}
      {STATUS[status]}
    </span>
  );
}

type Actions = {
  sessionId: string;
  busy: boolean;
  onReply: (callId: string, answer: Record<string, unknown>) => void;
  onCancel: (callId: string) => void;
  onAuthorize: (server: string) => void;
};

/** A Subagent's work: live when the events were watched, loaded from its own stored conversation when they were not. */
function SubagentView({ call, sessionId }: { call: ToolCall; sessionId: string }) {
  const [loaded, setLoaded] = useState<{ turns: Turn[] } | { error: string } | null>(null);

  if (call.task) {
    return (
      <div className="subagent">
        <div>
          <strong>{call.task.description}</strong> <Status status={call.task.status === "running" ? "running" : call.task.status === "failed" ? "error" : "done"} />
        </div>
        {call.task.text && <div className="text muted">{call.task.text}</div>}
        {call.task.calls.map((c, i) => (
          <details key={i} className="call inner">
            <summary>
              <KindBadge kind={c.kind} server={c.server} /> <code>{c.name}</code> <small className="muted">{short(c.args)}</small> <Status status={c.status} />
            </summary>
            <pre>{JSON.stringify(c.args, null, 2)}</pre>
            {c.result !== undefined && <pre className="result">{clip(c.result)}</pre>}
          </details>
        ))}
      </div>
    );
  }

  const load = async () => {
    try {
      const messages = await api.subagentHistory(sessionId, call.id);
      setLoaded({ turns: fromHistory({ messages, form: null, interrupted: false }) });
    } catch (err) {
      setLoaded({ error: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div className="subagent">
      {loaded === null && (
        <button type="button" onClick={load}>
          查看 Subagent 的过程
        </button>
      )}
      {loaded && "error" in loaded && <p role="alert">{loaded.error}</p>}
      {loaded && "turns" in loaded && <ReadOnly turns={loaded.turns} />}
    </div>
  );
}

function ReadOnly({ turns }: { turns: Turn[] }) {
  return (
    <div className="readonly">
      {turns.map((turn, i) =>
        turn.type === "user" ? (
          <div key={i} className="muted">
            任务：{turn.text}
          </div>
        ) : (
          turn.blocks.map((block, j) => <BlockView key={`${i}-${j}`} block={block} actions={null} />)
        ),
      )}
    </div>
  );
}

function ToolCard({ call, actions }: { call: ToolCall; actions: Actions | null }) {
  const asking = call.form?.state === "pending";
  return (
    <details className={`call ${call.kind}`} open={asking || (call.kind === "subagent" && call.status === "running")}>
      <summary>
        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="muted">{short(call.args)}</small> <Status status={call.status} />
      </summary>
      {call.kind === "subagent" && actions && <SubagentView call={call} sessionId={actions.sessionId} />}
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
      {call.kind !== "subagent" && !call.form && <pre>{JSON.stringify(call.args, null, 2)}</pre>}
      {call.result !== undefined && <pre className="result">{clip(call.result)}</pre>}
    </details>
  );
}

function BlockView({ block, actions }: { block: Block; actions: Actions | null }) {
  return block.type === "text" ? <div className="text">{block.text}</div> : <ToolCard call={block.call} actions={actions} />;
}

function AssistantView({ turn, live, actions }: { turn: AssistantTurn; live: boolean; actions: Actions }) {
  if (!turn.blocks.length && !turn.needsAuth.length && !turn.end && !live) return null;
  return (
    <div className="turn assistant">
      {turn.blocks.map((block, i) => (
        <BlockView key={i} block={block} actions={actions} />
      ))}
      {turn.needsAuth.map((server) => (
        <p key={server} className="notice">
          MCP 服务「{server}」需要授权，这次回答没有用到它的工具。{" "}
          <button type="button" onClick={() => actions.onAuthorize(server)}>
            去授权
          </button>
        </p>
      ))}
      {live && !turn.end && <i className="spinner" aria-label="正在生成" />}
      {turn.end === "interrupted" && <p className="muted">（已停止）</p>}
      {turn.end === "error" && <p role="alert">（出错：{turn.error}）</p>}
    </div>
  );
}

export function Transcript({ turns, running, actions }: { turns: Turn[]; running: boolean; actions: Actions }) {
  return (
    <>
      {turns.map((turn, i) =>
        turn.type === "user" ? (
          <div key={i} className="turn user">
            {turn.text && <div className="text">{turn.text}</div>}
            {turn.attachments.length > 0 && <AttachmentChips sessionId={actions.sessionId} files={turn.attachments} />}
          </div>
        ) : (
          <AssistantView key={i} turn={turn} live={running && i === turns.length - 1} actions={actions} />
        ),
      )}
      {running && turns[turns.length - 1]?.type === "user" && (
        <div className="turn assistant">
          <i className="spinner" aria-label="正在生成" />
        </div>
      )}
    </>
  );
}
````

`playground/src/components/SessionList.tsx`（新文件）：

````tsx
import type { SessionInfo } from "../core/types.ts";

export function SessionList({
  sessions,
  current,
  hasMore,
  onOpen,
  onDelete,
  onMore,
}: {
  sessions: SessionInfo[];
  current: string | null;
  hasMore: boolean;
  onOpen: (id: string) => void;
  onDelete: (session: SessionInfo) => void;
  onMore: () => void;
}) {
  return (
    <ul className="sessions" aria-label="会话列表">
      {sessions.map((s) => (
        <li key={s.id} className={s.id === current ? "current" : undefined}>
          <button type="button" className="session" onClick={() => onOpen(s.id)} aria-current={s.id === current ? "true" : undefined}>
            <span className="title">
              {s.running && <i className="spinner" aria-label="运行中" />}
              {s.title || "未命名"}
            </span>
            <small className="muted">{new Date(s.updated_at).toLocaleString()}</small>
          </button>
          <button type="button" className="delete" onClick={() => onDelete(s)} aria-label={`删除会话 ${s.title || "未命名"}`}>
            ✕
          </button>
        </li>
      ))}
      {sessions.length === 0 && <li className="muted empty">还没有会话，发一条消息就会创建。</li>}
      {hasMore && (
        <li>
          <button type="button" onClick={onMore}>
            加载更多
          </button>
        </li>
      )}
    </ul>
  );
}
````

`playground/src/components/McpPanel.tsx`（新文件）：

````tsx
import { useState } from "react";
import type { McpServer } from "../core/types.ts";

const LABEL: Record<McpServer["status"], string> = { connected: "已连接", idle: "未连接", needs_auth: "需授权", failed: "失败" };

export function McpPanel({
  servers,
  authorizing,
  onAuthorize,
  onComplete,
  onCancel,
}: {
  servers: McpServer[];
  authorizing: string[];
  onAuthorize: (name: string) => void;
  onComplete: (name: string, callbackUrl: string) => void;
  onCancel: (name: string) => void;
}) {
  const [pasted, setPasted] = useState<Record<string, string>>({});
  if (!servers.length) return <p className="muted">没有可用的 MCP 服务。</p>;

  return (
    <ul className="mcp">
      {servers.map((s) => (
        <li key={s.name} className={s.status}>
          <div className="row">
            <i className="dot" aria-hidden />
            <strong>{s.name}</strong>
            <small className="muted">{s.personal ? "个人" : "全局"}</small>
            <span className="grow" />
            <small>{LABEL[s.status]}</small>
          </div>
          {s.oauth && s.status === "needs_auth" && !authorizing.includes(s.name) && (
            <button type="button" onClick={() => onAuthorize(s.name)}>
              授权
            </button>
          )}
          {authorizing.includes(s.name) && (
            <form
              className="paste"
              onSubmit={(e) => {
                e.preventDefault();
                onComplete(s.name, pasted[s.name] ?? "");
              }}
            >
              <small className="muted">在新窗口里同意授权，页面会自动更新。回不来时，把浏览器最后的地址贴在这里：</small>
              <input value={pasted[s.name] ?? ""} onChange={(e) => setPasted({ ...pasted, [s.name]: e.target.value })} placeholder="http://…/oauth/callback?code=…" />
              <div className="row">
                <button type="submit" disabled={!pasted[s.name]}>
                  完成
                </button>
                <button type="button" onClick={() => onCancel(s.name)}>
                  取消
                </button>
              </div>
            </form>
          )}
        </li>
      ))}
    </ul>
  );
}
````

`playground/src/components/Composer.tsx`（新文件）：

````tsx
import { useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "../core/attachments.ts";
import type { OutgoingAttachment } from "../core/types.ts";

export function Composer({
  running,
  onSend,
  onStop,
}: {
  running: boolean;
  /** Resolves to `false` when the engine would not take the message, so it is kept for another try. */
  onSend: (text: string, files: OutgoingAttachment[]) => Promise<boolean>;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<OutgoingAttachment[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  const pick = async (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (files.length + chosen.length > LIMITS.maxCount) return setProblem(`每条消息最多 ${LIMITS.maxCount} 个附件`);
    const bad = chosen.map(checkFile).find(Boolean);
    if (bad) return setProblem(bad);
    setProblem(null);
    const read = await Promise.all(chosen.map(readFile));
    setFiles((list) => [...list, ...read]);
  };

  const send = async () => {
    const body = text.trim();
    if ((!body && files.length === 0) || running) return;
    const sent = { text: body, files };
    setText("");
    setFiles([]);
    if (!(await onSend(sent.text, sent.files))) {
      setText(sent.text);
      setFiles(sent.files);
    }
  };

  const key = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send();
    }
  };

  return (
    <div className="composer">
      {problem && <p role="alert">{problem}</p>}
      {files.length > 0 && (
        <div className="chips">
          {files.map((f, i) => (
            <span key={i} className="chip">
              📎 {f.name} <small>{formatSize(Math.floor((f.data.length * 3) / 4))}</small>{" "}
              <button type="button" aria-label={`移除 ${f.name}`} onClick={() => setFiles((list) => list.filter((_, j) => j !== i))}>
                ✕
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="row">
        <input ref={picker} type="file" multiple hidden accept={ACCEPT} onChange={pick} aria-label="添加附件" />
        <button type="button" onClick={() => picker.current?.click()} disabled={running}>
          📎
        </button>
        <textarea value={text} onChange={(e) => setText(e.target.value)} onKeyDown={key} rows={2} placeholder="输入消息，Enter 发送，Shift+Enter 换行" disabled={running} />
        {running ? (
          <button type="button" className="danger" onClick={onStop}>
            停止
          </button>
        ) : (
          <button type="button" className="primary" onClick={send} disabled={!text.trim() && files.length === 0}>
            发送
          </button>
        )}
      </div>
    </div>
  );
}
````

- [ ] **Step 4: App 与样式**

`playground/src/App.tsx`（新文件）：

````tsx
import { useEffect, useRef, useState } from "react";
import { Composer } from "./components/Composer.tsx";
import { McpPanel } from "./components/McpPanel.tsx";
import { SessionList } from "./components/SessionList.tsx";
import { Transcript } from "./components/Transcript.tsx";
import type { SessionInfo } from "./core/types.ts";
import { chat, useChatState } from "./useChat.ts";

const USER_ID = /^[A-Za-z0-9_-]{1,64}$/;
const NEAR_BOTTOM_PX = 60;

/** Opens the authorization page in a window made inside the click, which is the only time a browser allows it. */
function authorizeInWindow(name: string) {
  const popup = window.open("about:blank", "_blank");
  if (popup) popup.document.body.textContent = "正在连接授权服务器…";
  let opened = false;
  void chat
    .authorize(name, (url) => {
      opened = true;
      if (popup) popup.location.href = url;
      else window.open(url, "_blank");
    })
    .finally(() => {
      if (!opened) popup?.close();
    });
}

export function App() {
  const state = useChatState();
  const [userDraft, setUserDraft] = useState(state.user);
  const transcript = useRef<HTMLElement>(null);
  const following = useRef(true);

  useEffect(() => {
    void chat.start();
  }, []);

  useEffect(() => {
    const el = transcript.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [state.turns]);

  const current = state.sessions.find((s) => s.id === state.sessionId);
  const userValid = USER_ID.test(userDraft);

  const remove = (session: SessionInfo) => {
    if (window.confirm(`删除会话「${session.title || "未命名"}」？`)) void chat.remove(session.id);
  };

  return (
    <div className="app">
      <aside className="side">
        <h1>lgagent playground</h1>
        <form
          className="row user"
          onSubmit={(e) => {
            e.preventDefault();
            if (userValid && userDraft !== state.user) void chat.setUser(userDraft);
          }}
        >
          <label>
            用户
            <input value={userDraft} onChange={(e) => setUserDraft(e.target.value)} aria-invalid={!userValid} aria-label="用户 id" />
          </label>
          <button type="submit" disabled={!userValid || userDraft === state.user}>
            切换
          </button>
        </form>
        <button type="button" className="primary wide" onClick={() => void chat.newSession()}>
          新建会话
        </button>
        <SessionList
          sessions={state.sessions}
          current={state.sessionId}
          hasMore={state.nextCursor !== null}
          onOpen={(id) => id !== state.sessionId && void chat.open(id)}
          onDelete={remove}
          onMore={() => void chat.moreSessions()}
        />
        <h2>MCP</h2>
        <McpPanel
          servers={state.mcp}
          authorizing={state.authorizing}
          onAuthorize={authorizeInWindow}
          onComplete={(name, url) => void chat.completeAuth(name, url)}
          onCancel={(name) => void chat.cancelAuth(name)}
        />
      </aside>
      <main>
        <header>
          <h2>{current?.title || (state.sessionId ? "新会话" : "")}</h2>
          <span className="grow" />
          {state.resumable && !state.running && (
            <span className="notice">
              上一次的 Run 被打断了。
              <button type="button" onClick={() => void chat.resume()}>
                继续
              </button>
              <small className="muted">（直接发新消息会放弃它）</small>
            </span>
          )}
        </header>
        <section
          className="transcript"
          ref={transcript}
          onScroll={(e) => {
            const el = e.currentTarget;
            following.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
          }}
        >
          {state.sessionId ? (
            <Transcript
              turns={state.turns}
              running={state.running}
              actions={{
                sessionId: state.sessionId,
                busy: state.running,
                onReply: (callId, answer) => void chat.replyForm(callId, answer),
                onCancel: (callId) => void chat.cancelForm(callId),
                onAuthorize: authorizeInWindow,
              }}
            />
          ) : (
            <p className="muted empty">还没有打开的会话。发一条消息，或者新建一个。</p>
          )}
        </section>
        {state.error && (
          <p role="alert" className="error">
            {state.error} <button type="button" onClick={() => chat.dismissError()}>关闭</button>
          </p>
        )}
        <Composer
          running={state.running}
          onSend={(text, files) => {
            following.current = true;
            return chat.send(text, files);
          }}
          onStop={() => void chat.interrupt()}
        />
      </main>
    </div>
  );
}
````

`playground/src/styles.css`（新文件）：

````css
:root {
  --bg: #f6f7f9;
  --panel: #fff;
  --line: #dfe3e8;
  --text: #1f2933;
  --muted: #697586;
  --accent: #2563eb;
  --danger: #dc2626;
  font-family: system-ui, "Segoe UI", sans-serif;
  color: var(--text);
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  background: var(--bg);
}

button,
input,
textarea {
  font: inherit;
}

button {
  padding: 4px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel);
  cursor: pointer;
}

button:disabled {
  opacity: 0.5;
  cursor: default;
}

button.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}

button.danger {
  background: var(--danger);
  border-color: var(--danger);
  color: #fff;
}

button.wide {
  width: 100%;
}

input,
textarea {
  padding: 4px 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #fff;
}

pre {
  margin: 4px 0;
  padding: 8px;
  overflow-x: auto;
  border-radius: 6px;
  background: #f1f3f5;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}

code {
  font-size: 13px;
}

.muted {
  color: var(--muted);
}

.row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.grow {
  flex: 1;
}

.app {
  display: flex;
  height: 100vh;
}

.side {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 300px;
  flex: none;
  padding: 12px;
  overflow-y: auto;
  border-right: 1px solid var(--line);
  background: var(--panel);
}

.side h1 {
  margin: 0;
  font-size: 16px;
}

.side h2 {
  margin: 8px 0 0;
  font-size: 13px;
  color: var(--muted);
}

.user label {
  display: flex;
  flex: 1;
  gap: 6px;
  align-items: center;
  font-size: 13px;
}

.user input {
  flex: 1;
  min-width: 0;
}

.user input[aria-invalid="true"] {
  border-color: var(--danger);
}

.sessions,
.mcp {
  margin: 0;
  padding: 0;
  list-style: none;
}

.sessions li {
  display: flex;
  gap: 4px;
  margin-bottom: 4px;
}

.sessions .session {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
  text-align: left;
}

.sessions .current .session {
  border-color: var(--accent);
  background: #eff4ff;
}

.sessions .title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sessions .empty {
  display: block;
  font-size: 13px;
}

.mcp li {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 8px;
  font-size: 13px;
}

.mcp .dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #94a3b8;
}

.mcp .connected .dot {
  background: #16a34a;
}

.mcp .needs_auth .dot {
  background: #d97706;
}

.mcp .failed .dot {
  background: var(--danger);
}

.paste {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  padding: 0 16px 12px;
}

main header {
  display: flex;
  gap: 8px;
  align-items: center;
  min-height: 48px;
}

main header h2 {
  margin: 0;
  font-size: 16px;
}

.transcript {
  flex: 1;
  padding: 8px 0;
  overflow-y: auto;
}

.empty {
  padding: 24px 0;
  text-align: center;
}

.turn {
  max-width: 820px;
  margin: 10px auto;
}

.turn.user {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
}

.turn.user .text {
  padding: 8px 12px;
  border-radius: 12px;
  background: #dbeafe;
}

.text {
  white-space: pre-wrap;
  word-break: break-word;
}

.turn.assistant > .text {
  margin: 6px 0;
}

.notice {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin: 6px 0;
  padding: 6px 10px;
  border-radius: 6px;
  background: #fff7ed;
  font-size: 13px;
}

.error {
  margin: 4px 0;
  padding: 6px 10px;
  border-radius: 6px;
  background: #fef2f2;
  color: var(--danger);
}

.call {
  margin: 6px 0;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-left-width: 4px;
  border-radius: 6px;
  background: var(--panel);
}

.call.inner {
  margin: 4px 0;
  background: #fafbfc;
}

.call summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  cursor: pointer;
}

.call.builtin {
  border-left-color: #64748b;
}

.call.skill {
  border-left-color: #9333ea;
}

.call.mcp {
  border-left-color: #16a34a;
}

.call.subagent {
  border-left-color: #2563eb;
}

.call.form {
  border-left-color: #d97706;
}

.call.unknown {
  border-left-color: var(--danger);
}

.result {
  background: #f0fdf4;
}

.badge {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 1px 8px;
  border-radius: 10px;
  background: #e2e8f0;
  color: #334155;
  font-size: 12px;
}

.badge b {
  font-weight: 600;
}

.kind-skill {
  background: #f3e8ff;
  color: #6b21a8;
}

.kind-mcp {
  background: #dcfce7;
  color: #166534;
}

.kind-subagent {
  background: #dbeafe;
  color: #1e40af;
}

.kind-form {
  background: #ffedd5;
  color: #9a3412;
}

.kind-unknown {
  background: #fee2e2;
  color: #991b1b;
}

.status {
  font-size: 12px;
  color: var(--muted);
}

.status.error {
  color: var(--danger);
}

.status.done {
  color: #16a34a;
}

.subagent {
  margin: 6px 0;
  padding-left: 8px;
}

.readonly {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.form-card {
  margin: 6px 0;
  border: 1px solid #fdba74;
  border-radius: 6px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 8px 0;
}

.field-label {
  font-weight: 600;
}

.form-done {
  margin: 4px 0;
  color: var(--muted);
}

.composer {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 820px;
  width: 100%;
  margin: 0 auto;
}

.composer textarea {
  flex: 1;
  resize: vertical;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: #fff;
  font-size: 13px;
}

.modal {
  position: fixed;
  inset: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgb(15 23 42 / 0.5);
}

.modal-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: min(720px, 92vw);
  max-height: 86vh;
  padding: 12px;
  overflow: auto;
  border-radius: 8px;
  background: #fff;
}

.modal img {
  max-width: 100%;
  max-height: 60vh;
  object-fit: contain;
}

.spinner {
  display: inline-block;
  width: 10px;
  height: 10px;
  margin-right: 4px;
  border: 2px solid #cbd5e1;
  border-top-color: #475569;
  border-radius: 50%;
  vertical-align: -1px;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
````

- [ ] **Step 5: 类型检查与构建**

```powershell
cd playground; pnpm typecheck; pnpm build; pnpm test
```

Expected: 类型检查干净；构建成功（`dist/` 约 250 kB 的 JS）；`76 passed`。

---

## Task 6: 演示后端与真实浏览器验证

**Files:**

- Create: `tests/playground_demo.py`、`tests/test_playground_demo.py`
- Modify（验证中发现的问题，见 Step 6）：`playground/index.html`、`playground/src/App.tsx`、`playground/src/styles.css`、`playground/src/components/SessionList.tsx`、`playground/src/components/Transcript.tsx`
- Modify: `README.md`

**Interfaces:**

- Produces（`tests/playground_demo.py`）：`make_model()`（脚本化的 `FakeModel`：消息里有 `tools`→一次调用内置、Skill、MCP 和不存在的工具；`subagent`→派一个 Subagent，它调用内置工具和 MCP 工具；`form`→提一个有四种字段的问题；`whoami`→调用 OAuth MCP 服务的工具；`slow`→模型 30 秒后才回答，用来试"停止"；其余原样回显并说明带了几个内容块；调用 id 在会话内唯一）、`make_root(folder, oauth_url=None)`（一个 Skill、一个 stdio MCP 服务 `my_web`，给出地址时再加一个要 OAuth 的 `demo`）、`serve(port)` 与命令行入口（临时目录、本地 OAuth 服务器、`allow_private_urls=True`、重定向地址指向自己）。
- 不改任何引擎代码。

**Checks:**

- `uv run pytest -q tests/test_playground_demo.py`；全量 `uv run pytest -q`
- `cd playground; pnpm typecheck; pnpm test; pnpm build`

- [ ] **Step 1: 写失败的测试**

`tests/test_playground_demo.py`（新文件）：

````python
import pytest

from http_helpers import frames, serving
from playground_demo import make_model, make_root


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return make_root(tmp_path / "agent-data")


async def say(http, text, session="s1"):
    return frames(await http.post(f"/sessions/{session}/messages", json={"text": text}))


async def test_the_tools_message_shows_every_kind_of_tool_but_a_subagent(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "use all the tools")
        calls = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "tool.call"]
        assert calls == [("add", "builtin", None), ("Skill", "skill", None), ("my_web_echo", "mcp", "my_web"), ("made_up_tool", "unknown", None)]
        assert events[-1]["type"] == "run.done"


async def test_the_subagent_message_shows_a_subagent_that_uses_tools(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "delegate to a subagent")
        types = [e["type"] for e in events]
        assert "task.started" in types and "task.finished" in types
        inner = [(e["data"]["name"], e["data"]["kind"], e["data"].get("server")) for e in events if e["type"] == "task.tool_call"]
        assert inner == [("add", "builtin", None), ("my_web_echo", "mcp", "my_web")]


async def test_the_form_message_asks_a_form_and_goes_on_after_the_answer(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "ask me a form")
        assert [e["type"] for e in events][-2:] == ["form.requested", "run.done"]
        form_id = events[-2]["data"]["form_id"]
        answer = {"city": "Paris", "guests": 2, "vegan": False, "days": ["Sat"]}
        reply = frames(await http.post("/sessions/s1/form/reply", json={"answer": answer}))
        assert [e["type"] for e in reply if e["type"] == "tool.result"] and reply[-1]["type"] == "run.done"
        assert form_id.startswith("f")


async def test_the_whoami_message_calls_the_oauth_servers_tool(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "whoami")
        # this root has no `demo` server, so the call is to a tool nobody has; the playground's own root does have it
        assert [(e["data"]["name"], e["data"]["kind"]) for e in events if e["type"] == "tool.call"] == [("demo_whoami", "unknown")]


async def test_anything_else_is_echoed_with_a_note_on_its_files(db, root):
    async with serving(db, make_model(), root=root) as (http, _):
        events = await say(http, "hello there")
        assert "You said: 'hello there'." in "".join(e["data"]["text"] for e in events if e["type"] == "text.delta")
````

Expected: 演示后端的行为就是页面要看的东西：`tools` 得到四种种类的调用、`subagent` 得到 Subagent 和它里面的两个调用、`form` 得到表单且回答后接着跑、`whoami` 调用 `demo_whoami`（测试用的根里没有 `demo`，所以种类是 `unknown`）、其余原样回显。

- [ ] **Step 2: 运行，确认红灯**

```powershell
uv run pytest -q tests/test_playground_demo.py
```

Expected: 收集阶段失败，`No module named 'playground_demo'`。

- [ ] **Step 3: 最小实现**

`tests/playground_demo.py`（新文件）：

````python
"""A scripted backend for the playground: the real engine and HTTP app, with a model that does what the message says.

    uv run python tests/playground_demo.py [--port 8000]

No model key is needed. Type one of these in the playground:
    tools     calls a built-in tool, a Skill, an MCP tool and a tool that does not exist, all at once
    subagent  delegates a task; the Subagent calls a built-in tool and an MCP tool
    form      asks a question the page has to answer
    whoami    calls the tool of the OAuth MCP server `demo` (after you have authorized it)
    slow      takes 30 seconds, so there is time to press Stop
anything else is echoed, with a note on the files that came along. The MCP server `demo` needs authorization.
"""

import argparse
import asyncio
import itertools
import json
import tempfile
from pathlib import Path

import uvicorn
from langchain_core.messages import HumanMessage, ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine
from lgagent.server import create_app
from mcp_helpers import stdio_connection
from oauth_helpers import run_oauth_server

FORM = {
    "fields": [
        {"key": "city", "type": "string", "label": "City", "options": [{"value": "Paris"}, {"value": "Rome"}], "custom": True},
        {"key": "guests", "type": "integer", "label": "Guests", "options": [], "custom": False},
        {"key": "vegan", "type": "boolean", "label": "Vegan?", "options": [], "custom": False},
        {"key": "days", "type": "multiselect", "label": "Days", "options": [{"value": "Sat"}, {"value": "Sun"}], "custom": False},
    ]
}


def last_text(messages) -> str:
    return next((m.text for m in reversed(messages) if isinstance(m, HumanMessage)), "").lower()


def make_model() -> FakeModel:
    ids = itertools.count(1)  # call ids are unique within a Session, as a real model's are

    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            tail = []
            for m in reversed(messages):
                if not isinstance(m, ToolMessage):
                    break
                tail.append(f"{m.name} -> {m.content[:60]}")
            return ai(("Subagent: " if is_subagent(messages) else "The tools returned: ") + "; ".join(reversed(tail)))
        n = next(ids)
        if is_subagent(messages):
            return calls((f"s{n}", "add", {"a": 4, "b": 5}), (f"s{n}b", "my_web_echo", {"text": "from the subagent"}))
        text = last_text(messages)
        if "tools" in text:
            return calls(
                (f"c{n}", "add", {"a": 2, "b": 3}),
                (f"c{n}b", "Skill", {"name": "antd"}),
                (f"c{n}c", "my_web_echo", {"text": "hello"}),
                (f"c{n}d", "made_up_tool", {}),
            )
        if "subagent" in text:
            return calls((f"t{n}", "Task", {"description": "add numbers", "prompt": "Compute 4+5, and say hello through my_web."}))
        if "form" in text:
            return calls((f"f{n}", "AskForm", FORM))
        if "whoami" in text:
            return calls((f"w{n}", "demo_whoami", {}))
        if "slow" in text:
            return ai("That took a while.")
        blocks = [b for m in messages if isinstance(m, HumanMessage) and isinstance(m.content, list) for b in m.content]
        return ai(f"You said: {text!r}." + (f" {len(blocks)} content blocks came with it." if blocks else ""))

    class DemoModel(FakeModel):
        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            if "slow" in last_text(messages) and not is_subagent(messages) and not isinstance(messages[-1], ToolMessage):
                await asyncio.sleep(30)
            return self._generate(messages, stop, run_manager, **kwargs)

    return DemoModel(respond=respond)


def make_root(folder: Path, oauth_url: str | None = None) -> Path:
    """Skills and MCP servers for everybody: a Skill, a stdio MCP server, and (given its address) one that needs OAuth."""
    skill = folder / "global" / "skills" / "antd"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: antd\ndescription: Notes about the Ant Design library.\n---\nUse Ant Design components.", encoding="utf-8")
    servers = {"my_web": stdio_connection("my_web")}
    if oauth_url:
        servers["demo"] = {"transport": "streamable_http", "url": oauth_url, "oauth": True}
    (folder / "global" / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    return folder


async def serve(port: int) -> None:
    with tempfile.TemporaryDirectory() as tmp, run_oauth_server() as oauth_url:
        root = make_root(Path(tmp) / "agent-data", oauth_url)
        redirect = f"http://127.0.0.1:{port}/oauth/callback"
        async with Engine.open(str(Path(tmp) / "demo.db"), make_model(), root=root, allow_private_urls=True, oauth_redirect_uri=redirect) as engine:
            config = uvicorn.Config(create_app(engine), host="127.0.0.1", port=port, log_level="warning")
            print(f"demo engine on http://127.0.0.1:{port}  (point the playground at it: LGAGENT_URL=http://127.0.0.1:{port})", flush=True)
            await uvicorn.Server(config).serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    asyncio.run(serve(parser.parse_args().port))
````

- [ ] **Step 4: 运行测试**

```powershell
uv run pytest -q tests/test_playground_demo.py
```

Expected: `5 passed`。

- [ ] **Step 5: 起服务，在真实浏览器里逐项验证**

两个服务各开一个后台终端：

```powershell
uv run python tests/playground_demo.py --port 8000      # 终端 1：演示后端
cd playground; pnpm dev --port 5173 --strictPort        # 终端 2：页面
```

用 Playwright 工具打开 `http://127.0.0.1:5173/`（`browser_navigate`），用 `browser_snapshot` 读页面，`browser_type`/`browser_click`/`browser_wait_for` 操作（工具的参数是 `target`，不是 `ref`；**刷新之后快照里的引用带前缀（如 `f1e8`），匹配时用 `\\w+`**）。截图要存在工作区内（`.playwright-mcp/`，已被 git 忽略）并带 `scale: "css"`；上传文件也要放在工作区内。逐项验证，预期如下（每一项都是原型里实际跑出来的）：

1. **初始：** 控制台没有错误；侧栏用户 `alice`、"还没有会话"；MCP 面板：`my_web` 未连接、`demo` 需授权（带"授权"按钮）。
2. **`use all the tools`：** 四张工具卡片，徽标和颜色分别是 **内置**（`add`）、**Skill**、**MCP · my_web**（`my_web_echo`）、**未知**（`made_up_tool`，状态"失败"）；最终回答；因为 `demo` 没有授权，回答下面有"MCP 服务「demo」需要授权，这次回答没有用到它的工具。"和"去授权"按钮。侧栏出现这个会话（标题取第一条消息），`my_web` 变成已连接。
3. **`ask me a form`：** 出现"提问"卡片，状态"等待回答"，里面是表单：City（Paris/Rome 单选加自己写）、Guests（数字）、Vegan?（是/否）、Days（Sat/Sun 多选）。空着点"提交回答"，提示"请填写「City」；请填写「Guests」；请填写「Vegan?」；请填写「Days」"。选 Paris、填 2、选否、勾 Sat，提交：Run 接着跑，状态变成"已回答"，回答是 `{"city": "Paris", "guests": 2, "vegan": false, "days": ["Sat"]}` 的文字。另开一次，点"取消"：状态"已取消"，Run 接着跑。
4. **`delegate to a subagent`：** "Subagent"卡片默认展开，里面是任务描述"add numbers"、状态"完成"、Subagent 的文字，以及它自己调用的两个工具，徽标分别是 **内置**（`add`）和 **MCP · my_web**。
5. **`slow please`：** 输入框禁用，按钮变"停止"，侧栏这个会话**立刻**转圈；点"停止"，回答下面出现"（已停止）"，按钮变回"发送"。
6. **附件：** 点 📎，选 `notes.txt`（`The secret word is PINEAPPLE.`）和一张 32×32 的红色 PNG，发送前输入框上方有两个可移除的标签；发送 `see the files`：消息下面是两个标签（带大小），演示模型回答里说带来了 3 个内容块；点 `notes.txt` 标签，弹窗里是文本；点 `red.png`，弹窗里是红色图片，有"下载"和"关闭"。
7. **MCP 授权：** 点侧栏 `demo` 的"授权"：新开一个标签页，地址是引擎的 `/oauth/callback?code=…&state=…`（授权服务器已把它重定向回来），原页面的面板自动变成"demo 已连接"。关掉新标签。再发 `whoami`：卡片徽标 **MCP · demo**，工具 `demo_whoami`，回答 `demo_whoami -> authorized`。
8. **用户隔离：** 把用户改成 `bob` 点"切换"：看不到 alice 的会话，"还没有会话"；`demo` 对 bob 仍是"需授权"。刷新页面，用户仍是 `bob`（`localStorage`）。切回 `alice`，会话都在。
9. **刷新后重新接上：** 发 `slow, then reload the page`，在按钮变"停止"后刷新页面：刷新后仍显示这条消息、"停止"按钮、侧栏转圈；点"停止"，出现"（已停止）"。
10. **刷新后的 Subagent：** 在刷新后的页面里展开之前的 Subagent 卡片，只有"查看 Subagent 的过程"按钮（没有实时事件）；点它，显示"任务：Compute 4+5, and say hello through my_web."和里面的 **内置**、**MCP · my_web** 两张调用卡片。

截图（`browser_take_screenshot`）看一眼样子：气泡、卡片左边按种类着色、徽标、MCP 面板的状态点。

- [ ] **Step 6: 验证中发现的问题（原型里已经改了）**

按上面的步骤走一遍，会发现这些问题，它们的修正就是下面的 diff：

1. 控制台有一条 `favicon.ico` 404：`index.html` 加 `<link rel="icon" href="data:," />`。
2. "失败"标签被套上了错误提示条的样式（同名的 CSS 类 `.error`）：提示条改叫 `.banner`。
3. 等待回答的表单，状态写着"运行中"：改成"等待回答"，回答后"已回答"，取消后"已取消"（`label(call)`）。
4. Subagent 完成后卡片折叠，里面的过程看不见：有实时过程时默认展开。
5. 运行中侧栏不转圈（列表里的 `running` 要等刷新才更新）：`SessionList` 新增 `live` 参数，当前正在流式的会话立刻转圈。
6. 演示后端补一个 `whoami`，才能看到 OAuth MCP 工具的调用（并补了对应测试，已包含在上面的 Step 1）。

`playground/index.html`：

````diff
@@ -3,6 +3,7 @@
   <head>
     <meta charset="UTF-8" />
     <meta name="viewport" content="width=device-width, initial-scale=1" />
+    <link rel="icon" href="data:," />
     <title>lgagent playground</title>
   </head>
   <body>
````

`playground/src/App.tsx`：

````diff
@@ -73,6 +73,7 @@ export function App() {
           sessions={state.sessions}
           current={state.sessionId}
           hasMore={state.nextCursor !== null}
+          live={state.running ? state.sessionId : null}
           onOpen={(id) => id !== state.sessionId && void chat.open(id)}
           onDelete={remove}
           onMore={() => void chat.moreSessions()}
@@ -125,7 +126,7 @@ export function App() {
           )}
         </section>
         {state.error && (
-          <p role="alert" className="error">
+          <p role="alert" className="banner">
             {state.error} <button type="button" onClick={() => chat.dismissError()}>关闭</button>
           </p>
         )}
````

`playground/src/components/SessionList.tsx`：

````diff
@@ -4,6 +4,7 @@ export function SessionList({
   sessions,
   current,
   hasMore,
+  live,
   onOpen,
   onDelete,
   onMore,
@@ -11,6 +12,8 @@ export function SessionList({
   sessions: SessionInfo[];
   current: string | null;
   hasMore: boolean;
+  /** The session a Run is streaming into here: its row turns before the list has been fetched again. */
+  live: string | null;
   onOpen: (id: string) => void;
   onDelete: (session: SessionInfo) => void;
   onMore: () => void;
@@ -21,7 +24,7 @@ export function SessionList({
         <li key={s.id} className={s.id === current ? "current" : undefined}>
           <button type="button" className="session" onClick={() => onOpen(s.id)} aria-current={s.id === current ? "true" : undefined}>
             <span className="title">
-              {s.running && <i className="spinner" aria-label="运行中" />}
+              {(s.running || s.id === live) && <i className="spinner" aria-label="运行中" />}
               {s.title || "未命名"}
             </span>
             <small className="muted">{new Date(s.updated_at).toLocaleString()}</small>
````

`playground/src/components/Transcript.tsx`：

````diff
@@ -11,7 +11,16 @@ const short = (value: unknown) => {
   return text.length > 80 ? `${text.slice(0, 80)}…` : text;
 };

-const STATUS = { running: "运行中", done: "完成", error: "失败" } as const;
+const STATUS = { running: "运行中", waiting: "等待回答", answered: "已回答", cancelled: "已取消", done: "完成", error: "失败" } as const;
+
+/** What to say about a call: a question says what became of it, which a bare "done" or "failed" would not. */
+function label(call: ToolCall): keyof typeof STATUS {
+  const form = call.form?.state;
+  if (form === "pending") return "waiting";
+  if (form === "cancelled") return "cancelled";
+  if (form === "answered" && call.status !== "error") return "answered";
+  return call.status;
+}

 function Status({ status }: { status: keyof typeof STATUS }) {
   return (
@@ -95,9 +104,9 @@ function ReadOnly({ turns }: { turns: Turn[] }) {
 function ToolCard({ call, actions }: { call: ToolCall; actions: Actions | null }) {
   const asking = call.form?.state === "pending";
   return (
-    <details className={`call ${call.kind}`} open={asking || (call.kind === "subagent" && call.status === "running")}>
+    <details className={`call ${call.kind}`} open={asking || (call.kind === "subagent" && (call.status === "running" || call.task !== undefined))}>
       <summary>
-        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="muted">{short(call.args)}</small> <Status status={call.status} />
+        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="muted">{short(call.args)}</small> <Status status={label(call)} />
       </summary>
       {call.kind === "subagent" && actions && <SubagentView call={call} sessionId={actions.sessionId} />}
       {call.form && actions && (
````

`playground/src/styles.css`：

````diff
@@ -276,7 +276,7 @@ main header h2 {
   font-size: 13px;
 }

-.error {
+.banner {
   margin: 4px 0;
   padding: 6px 10px;
   border-radius: 6px;
@@ -383,10 +383,15 @@ main header h2 {
   color: var(--danger);
 }

-.status.done {
+.status.done,
+.status.answered {
   color: #16a34a;
 }

+.status.waiting {
+  color: #d97706;
+}
+
 .subagent {
   margin: 6px 0;
   padding-left: 8px;
````

改完之后重新验证第 2、3、4、5、7 项。Expected: 控制台零错误；"失败"标签是普通文字样式；表单状态依次是"等待回答"→"已回答"/"已取消"；Subagent 卡片默认展开；运行中侧栏立刻转圈；授权后 `whoami` 显示 **MCP · demo**。

- [ ] **Step 7: README**

新增"Playground（网页）"一节：怎么起、配置、用户、种类徽标、停止与续跑、MCP 授权、附件、无 key 的演示、限制：

`README.md`：

````diff
@@ -114,3 +114,24 @@ SSE 的每一帧是 `data: {"type": ..., "data": {...}}`，事件有：`text.del
 - **工具种类**：`tool.call`、`tool.result`、`task.tool_call`、`task.tool_result` 和历史里的 `tool_calls`、工具消息都带 `kind`，取值是 `builtin`（内置）、`skill`（`Skill` 工具）、`mcp`（MCP 服务的工具，同时带 `server`，是配置里的服务名，不用从工具名里拆）、`subagent`（`Task`）、`form`（`AskForm`）、`unknown`（模型编造的工具名，Subagent 里对 `Task` 或 `AskForm` 的调用——它没有这两个工具，或这一功能之前存下的旧消息）。种类是调用发生时由 Run 记在对话里的（模型回复的 `additional_kwargs["tool_kinds"]`，工具结果的 `additional_kwargs["tool_kind"]`），所以之后改了 Skill 或 MCP 配置，历史里的种类不变。Subagent 里的调用（`task.tool_call`、`task.tool_result`、Subagent 的历史）按同样的规则带 `kind`；因进程被杀而被放弃的调用，补上的结果消息带的是那次调用原来的种类。
 - 附件按内容校验类型，下载时用校验过的类型并带 `nosniff`。
 - 命令行里不能把 Session 命名为 `serve`。
+
+## Playground（网页）
+
+`playground/` 是一个 React + Vite + TypeScript 的网页，用来看引擎的效果：会话列表、流式对话、工具调用（带种类徽标）、Subagent 的过程、Form、附件、停止与续跑、MCP 服务和授权。它只用上面的 HTTP 接口，不改引擎。
+
+```powershell
+uv run lgagent serve                  # 终端 1：引擎，默认 http://127.0.0.1:8000（需要 DMXAPI_API_KEY）
+cd playground; pnpm install; pnpm dev # 终端 2：网页，http://localhost:5173
+```
+
+页面通过 Vite 的代理访问引擎，所以没有跨域要配；引擎不在默认地址时设环境变量 `LGAGENT_URL`。`pnpm test` 跑单元测试，`pnpm typecheck` 做类型检查，`pnpm build` 构建。
+
+- **用户**：左上角的输入框就是请求头 `X-User-Id`（只能含 `A-Za-z0-9_-`），存在浏览器里，默认 `alice`。换成别的用户，会话和 MCP 授权都是各自的。
+- **工具种类**：每个工具调用有徽标——内置、Skill、MCP（带服务名）、Subagent、提问、未知。Subagent 的卡片展开能看到它自己调用的工具；刷新页面后没有实时事件，卡片上有"查看 Subagent 的过程"，从它自己的历史里读。
+- **停止与续跑**：生成时按钮变成"停止"；Run 被打断（比如引擎重启）后，页面提示"继续"，直接发新消息则放弃它。运行中刷新页面，会重新接上这个 Run（`GET events`），从这个 Run 的开头回放。
+- **MCP 授权**：侧栏列出能用的 MCP 服务，需要授权的有"授权"按钮，会开一个新窗口走授权页；授权服务器把浏览器重定向回引擎的 `/oauth/callback`（默认 `http://127.0.0.1:8000`，浏览器必须访问得到，不然给 `lgagent serve` 配 `--public-url`），页面轮询状态自动更新。回不来时，把浏览器最后的地址贴进输入框也可以完成。
+- **附件**：📎 选文件（图片和文本，最多 5 个、每个 5MB，与引擎默认一致），发出后点标签预览或下载；文件是用请求头取回再显示的，不是直接链接。
+
+不需要模型 key 的演示：`uv run python tests/playground_demo.py --port 8000` 起一个用脚本化模型的引擎，再 `pnpm dev`。在页面里发 `tools`（一次调用内置、Skill、MCP 和不存在的工具）、`subagent`、`form`、`slow`（30 秒，用来试"停止"）、`whoami`（授权 `demo` 之后调用它的 OAuth 工具），其余消息原样回显。
+
+限制：重新接上一个在 Form 回答之后才继续的 Run 时，只看得到回答之后的部分（回放从那个 Run 的开头开始，而页面是从最后一条用户消息之后重建的）；工具结果只显示前 2000 个字符。
````

Expected: 与页面的行为一致。

- [ ] **Step 8: 全量检查与清理**

```powershell
cd playground; pnpm typecheck; pnpm test; pnpm build
cd ..; uv run pytest -q
git diff --check
```

收尾：停掉 Step 5 起的两个服务（按命令行里的 `playground_demo.py` 和 `vite` 精确找进程，**不要**用宽泛的 `Stop-Process` 匹配 `python`/`powershell`，会杀掉工具自己的终端），删掉 `.playwright-mcp/`。

提交时用显式路径（`.gitignore`、`playground/`（不含 `node_modules/`、`dist/`）、`tests/playground_demo.py`、`tests/test_playground_demo.py`、`README.md`、两份计划文件），不要 `git add -A`：工作区里有一个不是本计划的未跟踪文件 `docs/research/nemo-guardrails.md`。

Expected: `pnpm typecheck` 干净；`pnpm test` 76 passed；`pnpm build` 成功；`uv run pytest -q` 是 `496 passed, 1 skipped`（原来 491 + 1，新增演示后端的 5 条）；`git diff --check` 无输出。

---

## 自检

- 你选定的范围各有对应：核心（会话、对话、Form、附件、停止与续跑）→ Task 4（逻辑）+ Task 5（界面）+ Task 6 的第 2、3、5、6、9 项验证；工具种类与 Subagent 过程 → Task 2（模型）+ Task 5 的 `KindBadge`/`SubagentView` + 第 2、4、10 项；MCP 面板与授权 → Task 4 的授权逻辑 + `McpPanel` + 第 1、7 项；"不做事件日志面板"没有对应任务。
- 两个已知的难点各有测试：SSE 解析（CRLF、心跳、任意位置切开、汉字被切在字节中间）→ Task 1；"旧会话迟到的事件"和"打开正在运行的会话不重复显示"→ Task 4。
- 每个任务都是"测试 → 红灯 → 实现 → 绿灯"，数字来自原型的实际运行：前端单元测试 17 → 36 → 48 → 76；Python 491 → 496（+5 条演示后端的测试）。界面（Task 5）没有单元测试，原因写在了那个任务里。
- 原型在一次性分支 `proto-10` 上做完，计划里的代码和 diff 都是从它生成的；分支和标签在呈现计划之前已回滚删除，工作区只剩这份计划。

## 已知限制（有意不做）

- 重新接上一个"Form 回答之后才继续的 Run"时，只看得到回答之后的部分（回放从这个 Run 的开头，而页面从最后一条用户消息之后重建）。
- Subagent 的实时过程只在看着它跑的时候有；刷新后靠"查看 Subagent 的过程"从它自己的历史读（那里没有 `task.*` 的状态和计时）。
- 被取消的表单，刷新后只剩工具结果（"失败"），分不出"取消"和别的失败：历史里没有记录表单的状态。
- 没有 Markdown 渲染、没有代码高亮；工具结果只显示前 2000 个字符。
- 脚本化的 `FakeModel` 一次给出整段回答，看不到逐字流式的效果（真实模型有）。
- 不提交端到端测试，界面的回归要靠按 Task 6 的步骤重新走一遍。
- 前端对附件的预检是引擎默认值的抄本，引擎改了默认值要一起改。

---

## ????

??? Task 1?6 ??????????Standards?Spec???????????????????????????????????????diff ??????????????????????

**??????????????????????"???????"?????**

| # | ??????? | ?? |
|---|---|---|
| 1 | ?????????????????????????? 409?`open` ??????????? `running`??????????????????? | `open` ????????????? `follow`????????? |
| 2 | ???????????????? `run.done`????????????Spec? | ??????????"??"????????????**??????????**???????????????"???"??????????? |
| 3 | ???????????????????MCP ???`start`?`newSession` ??????????Standards? | ?? `user` ???????? MCP ????`start`?`newSession` ? `await` ????? |
| 4 | ?????????? Enter ???????????????????????Standards? | ?????? `running`?`await` ???? `epoch` |
| 5 | MCP ??????????????"??"????????????????????Standards?Spec? | ????????????? `authorizing` ????????? |

?????????????? `http(s):` ????? `window.opener`??????????`localStorage` ??????? `A-Za-z0-9_-` ???`USER_ID` ?? `useChat.ts` ????`transcript.ts` ? Subagent ???????????? `shortcut:` ?????????????????????????????????????????????README ???"??"??? Run ??????????????????????? 3 ???????????????????????????

**????????????????**

- ????`cancelForm` ? `reason`?`HttpError.status`??`/health` ???`sleep` ??????`Transcript`/`Attachments` ?????? `api`?????? base64 ????????????????????
- ?? `text.delta` ????? turn???? O(n?)???????????
- ??? `revokeObjectURL` ?????? Esc ? `aria-modal`?`.status.cancelled` ???`needsAuth` ????????session id ? `encodeURIComponent`?id ????????`pnpm-lock.yaml` ???????? `as any`???????
- ????? `slow` ???? pytest??? 30 ????????????`tests/test_playground_demo.py` ?????? OAuth ???????? Task 6 ??????????
- ????"?? Subagent ???"??????Spec ?????????Task 6 ? 10 ????????????

**???diff ???? Task 4?6 ?????**

`playground/src/core/chat.ts`：

``diff
@@ -74,6 +74,10 @@ export class Chat {
   private controller?: AbortController;
   /** Changes whenever the view moves to another session or user, so a late reply of the old one is ignored. */
   private epoch = 0;
+  /** Changes whenever the user does: the session list and the MCP servers are the user's, whatever session is open. */
+  private user = 0;
+  /** MCP servers being authorized, so a second click does not start a second wait. */
+  private readonly authorizing = new Set<string>();
 
   constructor(
     private readonly api: ApiLike,
@@ -109,12 +113,14 @@ export class Chat {
   private sleep = (ms: number) => (this.options.sleep ?? ((n: number) => new Promise<void>((resolve) => setTimeout(resolve, n))))(ms);
 
   async start(): Promise<void> {
+    const user = this.user;
     try {
       await this.refreshSessions();
     } catch (err) {
-      this.fail(err);
+      if (user === this.user) this.fail(err);
       return;
     }
+    if (user !== this.user) return;
     const first = this.state.sessions[0];
     await Promise.all([this.refreshMcp(), first ? this.open(first.id) : Promise.resolve()]);
   }
@@ -122,6 +128,7 @@ export class Chat {
   async setUser(user: string): Promise<void> {
     this.controller?.abort();
     this.epoch++;
+    this.user++;
     this.options.onUser?.(user);
     this.state = this.initial(user);
     this.listeners.forEach((listener) => listener());
@@ -129,28 +136,31 @@ export class Chat {
   }
 
   async refreshSessions(): Promise<void> {
+    const user = this.user;
     const page = await this.api.listSessions(PAGE);
-    this.set({ sessions: page.sessions, nextCursor: page.next_cursor });
+    if (user === this.user) this.set({ sessions: page.sessions, nextCursor: page.next_cursor });
   }
 
   async moreSessions(): Promise<void> {
     const cursor = this.state.nextCursor;
     if (!cursor) return;
+    const user = this.user;
     try {
       const page = await this.api.listSessions(PAGE, cursor);
-      this.set({ sessions: [...this.state.sessions, ...page.sessions], nextCursor: page.next_cursor });
+      if (user === this.user) this.set({ sessions: [...this.state.sessions, ...page.sessions], nextCursor: page.next_cursor });
     } catch (err) {
-      this.fail(err);
+      if (user === this.user) this.fail(err);
     }
   }
 
   async newSession(): Promise<void> {
+    const user = this.user;
     try {
       const id = await this.api.createSession();
       await this.refreshSessions();
-      await this.open(id);
+      if (user === this.user) await this.open(id);
     } catch (err) {
-      this.fail(err);
+      if (user === this.user) this.fail(err);
     }
   }
 
@@ -160,7 +170,8 @@ export class Chat {
     this.set({ sessionId: id, turns: [], running: false, resumable: false, error: null });
     let history;
     try {
-      history = await this.api.history(id);
+      // The list's `running` is as old as the list, so it is read again: it decides whether to follow a Run.
+      [history] = await Promise.all([this.api.history(id), this.refreshSessions().catch(() => {})]);
     } catch (err) {
       if (epoch === this.epoch) this.fail(err);
       return;
@@ -170,7 +181,7 @@ export class Chat {
     const turns = fromHistory(history);
     // A Run that is going is replayed from its start, so what the stored conversation has of it would be shown twice.
     this.set({ turns: going ? untilLastUser(turns) : turns, resumable: history.interrupted && !going });
-    if (going) await this.run((signal) => this.api.follow(id, signal));
+    if (going) await this.run((signal) => this.api.follow(id, signal), undefined, true);
   }
 
   async remove(id: string): Promise<void> {
@@ -196,12 +207,17 @@ export class Chat {
     if (this.state.running) return false;
     let id = this.state.sessionId;
     if (!id) {
+      const epoch = this.epoch;
+      // Busy from here, so a second Enter does not make a second session.
+      this.set({ running: true });
       try {
         id = await this.api.createSession();
       } catch (err) {
+        if (epoch === this.epoch) this.set({ running: false });
         this.fail(err);
         return false;
       }
+      if (epoch !== this.epoch) return false;
       this.epoch++;
       this.set({ sessionId: id });
     }
@@ -245,7 +261,8 @@ export class Chat {
     }
   }
 
-  private async run(source: Source, restore?: Turn[]): Promise<boolean> {
+  /** `replay`: the source replays a Run from its start, and may find it over already. */
+  private async run(source: Source, restore?: Turn[], replay = false): Promise<boolean> {
     const epoch = this.epoch;
     const controller = (this.controller = new AbortController());
     this.set({ running: true, resumable: false, error: null });
@@ -265,20 +282,23 @@ export class Chat {
     } finally {
       if (epoch === this.epoch) {
         this.set({ running: false });
-        await this.settle(epoch);
+        await this.settle(epoch, replay);
       }
     }
     return true;
   }
 
   /** After a Run: what the engine now holds about the session, which the events do not say. */
-  private async settle(epoch: number): Promise<void> {
+  private async settle(epoch: number, replay: boolean): Promise<void> {
     const id = this.state.sessionId;
     if (!id) return;
     try {
       const [history] = await Promise.all([this.api.history(id), this.refreshSessions().catch(() => {}), this.refreshMcp()]);
       if (epoch !== this.epoch) return;
-      let turns = adoptAttachments(this.state.turns, fromHistory(history));
+      // A Run that ended before the replay began says only that it is done: its answer is in the stored conversation.
+      const last = this.state.turns.at(-1);
+      const ended = replay && last?.type === "assistant" && last.end === "done" && last.blocks.length === 0;
+      let turns = ended ? fromHistory(history) : adoptAttachments(this.state.turns, fromHistory(history));
       if (history.form && !pendingForm(turns)) turns = applyEvent(turns, { type: "form.requested", data: history.form });
       this.set({ turns, resumable: history.interrupted });
     } catch {
@@ -287,8 +307,10 @@ export class Chat {
   }
 
   async refreshMcp(): Promise<void> {
+    const user = this.user;
     try {
-      this.set({ mcp: await this.api.mcpList() });
+      const mcp = await this.api.mcpList();
+      if (user === this.user) this.set({ mcp });
     } catch {
       // The MCP panel is optional; an unreachable status endpoint must not block the chat.
     }
@@ -296,25 +318,30 @@ export class Chat {
 
   /** Sends the user to the authorization page and waits until the server is connected, or for a while. */
   async authorize(name: string, open: (url: string) => void): Promise<void> {
-    let url: string | null;
-    try {
-      url = await this.api.mcpAuthorize(name);
-    } catch (err) {
-      this.fail(err);
-      return;
-    }
-    if (url === null) return this.refreshMcp();
-    open(url);
-    this.set({ authorizing: [...this.state.authorizing, name] });
-    const deadline = Date.now() + (this.options.authWaitMs ?? 180_000);
+    if (this.authorizing.has(name)) return;
+    this.authorizing.add(name);
+    const user = this.user;
     try {
-      while (Date.now() < deadline) {
+      let url: string | null;
+      try {
+        url = await this.api.mcpAuthorize(name);
+      } catch (err) {
+        this.fail(err);
+        return;
+      }
+      if (url === null) return await this.refreshMcp();
+      open(url);
+      this.set({ authorizing: [...this.state.authorizing, name] });
+      const deadline = Date.now() + (this.options.authWaitMs ?? 180_000);
+      // `cancelAuth` takes the name out of the state, which ends the wait.
+      while (Date.now() < deadline && user === this.user && this.state.authorizing.includes(name)) {
         await this.sleep(this.options.pollMs ?? 1500);
         await this.refreshMcp();
         if (this.state.mcp.find((m) => m.name === name)?.status !== "needs_auth") break;
       }
+      if (user === this.user) this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
     } finally {
-      this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
+      this.authorizing.delete(name);
     }
   }
 
``n
`playground/src/core/chat.test.ts`：

``diff
@@ -90,8 +90,11 @@ describe("Chat sessions", () => {
   });
 
   it("deletes a session and opens the next one, or none", async () => {
-    const lists = [[session("s1"), session("s2")], [session("s2")], []];
-    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: lists.shift() ?? [], next_cursor: null })) });
+    let live = [session("s1"), session("s2")];
+    const api = fakeApi({
+      listSessions: vi.fn(async () => ({ sessions: live, next_cursor: null })),
+      deleteSession: vi.fn(async (id: string) => void (live = live.filter((s) => s.id !== id))),
+    });
     const chat = chatOf(api);
     await chat.start();
     expect(chat.getState().sessionId).toBe("s1");
@@ -287,6 +290,96 @@ describe("Chat switching", () => {
   });
 });
 
+describe("Chat stale answers", () => {
+  it("reads the list again before deciding that a session has no Run going, so coming back to a running one follows it", async () => {
+    let running = false;
+    const api = fakeApi({
+      listSessions: vi.fn(async () => ({ sessions: [session("a", { running })], next_cursor: null })),
+      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: false })),
+      follow: vi.fn(() => events([ev("text.delta", { text: "still going" }), ev("run.done")])),
+    });
+    const chat = chatOf(api);
+    await chat.start();
+    expect(api.follow).not.toHaveBeenCalled();
+    running = true; // a Run began while the page looked elsewhere; the list it holds does not know
+    await chat.open("a");
+    expect(api.follow).toHaveBeenCalledWith("a", expect.anything());
+    expect(tail(chat).blocks).toEqual([{ type: "text", text: "still going" }]);
+  });
+
+  it("shows the stored answer when the Run it follows ended before the replay began", async () => {
+    const api = fakeApi({
+      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
+      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }, { role: "assistant" as const, text: "the whole answer", tool_calls: [] }], form: null, interrupted: false })),
+      follow: vi.fn(() => events([ev("run.done")])),
+    });
+    const chat = chatOf(api);
+    await chat.start();
+    expect(tail(chat).blocks).toEqual([{ type: "text", text: "the whole answer" }]);
+  });
+
+  it("keeps the notice that a followed Run was stopped, which the stored conversation does not have", async () => {
+    const api = fakeApi({
+      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
+      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: false })),
+      follow: vi.fn(() => events([ev("run.interrupted")])),
+    });
+    const chat = chatOf(api);
+    await chat.start();
+    expect(tail(chat).end).toBe("interrupted");
+  });
+
+  it("does not put the previous user's sessions and servers into the next user's view", async () => {
+    let release!: () => void;
+    const gate = new Promise<void>((resolve) => (release = resolve));
+    let user = "alice";
+    const api = fakeApi({
+      listSessions: vi.fn(async () => {
+        const who = user;
+        if (who === "alice") await gate;
+        return { sessions: [session(`of-${who}`)], next_cursor: null };
+      }),
+      mcpList: vi.fn(async () => [{ name: `mcp-of-${user}`, personal: false, oauth: false, status: "connected" as const }]),
+    });
+    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
+    const starting = chat.start();
+    await sleep();
+    await chat.setUser("bob");
+    release();
+    await starting;
+    const state = chat.getState();
+    expect([state.sessionId, state.sessions.map((s) => s.id), state.mcp.map((m) => m.name)]).toEqual(["of-bob", ["of-bob"], ["mcp-of-bob"]]);
+  });
+
+  it("does not show the previous user's MCP servers when their answer comes late", async () => {
+    let release!: () => void;
+    const gate = new Promise<void>((resolve) => (release = resolve));
+    let user = "alice";
+    const api = fakeApi({
+      listSessions: vi.fn(async () => ({ sessions: [], next_cursor: null })),
+      mcpList: vi.fn(async () => {
+        const who = user;
+        if (who === "alice") await gate;
+        return [{ name: `mcp-of-${who}`, personal: false, oauth: false, status: "connected" as const }];
+      }),
+    });
+    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
+    const starting = chat.start();
+    await sleep();
+    await chat.setUser("bob");
+    release();
+    await starting;
+    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["mcp-of-bob"]);
+  });
+
+  it("makes one session for two quick sends", async () => {
+    const api = fakeApi();
+    const chat = chatOf(api);
+    const [first, second] = await Promise.all([chat.send("one", []), chat.send("two", [])]);
+    expect([first, second, api.createSession.mock.calls.length]).toEqual([true, false, 1]);
+  });
+});
+
 describe("Chat MCP authorization", () => {
   const status = (s: McpServer["status"]): McpServer[] => [{ name: "demo", personal: false, oauth: true, status: s }];
 
@@ -319,6 +412,19 @@ describe("Chat MCP authorization", () => {
     expect(api.mcpComplete).toHaveBeenCalledWith("demo", "http://127.0.0.1:8000/oauth/callback?code=1&state=2");
   });
 
+  it("waits once for a server clicked twice, and stops waiting when the attempt is cancelled", async () => {
+    const api = fakeApi({ mcpList: vi.fn(async () => status("needs_auth")) });
+    const open = vi.fn();
+    const chat = chatOf(api, { authWaitMs: 60_000, pollMs: 1 });
+    const waiting = chat.authorize("demo", open);
+    await chat.authorize("demo", open);
+    await sleep();
+    expect([open.mock.calls.length, api.mcpAuthorize.mock.calls.length, chat.getState().authorizing]).toEqual([1, 1, ["demo"]]);
+    await chat.cancelAuth("demo");
+    await waiting; // would take a minute if cancelling did not end the wait
+    expect(chat.getState().authorizing).toEqual([]);
+  });
+
   it("reports a refusal and lets the attempt be cancelled", async () => {
     const api = fakeApi({ mcpAuthorize: vi.fn(async () => { throw new HttpError(404, "no such OAuth server"); }) });
     const chat = chatOf(api);
``n
`playground/src/App.tsx`：

``diff
@@ -4,9 +4,8 @@ import { McpPanel } from "./components/McpPanel.tsx";
 import { SessionList } from "./components/SessionList.tsx";
 import { Transcript } from "./components/Transcript.tsx";
 import type { SessionInfo } from "./core/types.ts";
-import { chat, useChatState } from "./useChat.ts";
+import { chat, USER_ID, useChatState } from "./useChat.ts";
 
-const USER_ID = /^[A-Za-z0-9_-]{1,64}$/;
 const NEAR_BOTTOM_PX = 60;
 
 /** Opens the authorization page in a window made inside the click, which is the only time a browser allows it. */
@@ -16,9 +15,12 @@ function authorizeInWindow(name: string) {
   let opened = false;
   void chat
     .authorize(name, (url) => {
+      if (!/^https?:/i.test(url)) return;
       opened = true;
-      if (popup) popup.location.href = url;
-      else window.open(url, "_blank");
+      if (popup) {
+        popup.opener = null; // the authorization page is somebody else's: it must not reach back to this page
+        popup.location.href = url;
+      } else window.open(url, "_blank", "noopener");
     })
     .finally(() => {
       if (!opened) popup?.close();
``n
`playground/src/useChat.ts`：

``diff
@@ -4,7 +4,10 @@ import { Chat } from "./core/chat.ts";
 
 const USER_KEY = "lgagent.playground.user";
 
-let user = localStorage.getItem(USER_KEY) ?? "alice";
+export const USER_ID = /^[A-Za-z0-9_-]{1,64}$/;
+
+const saved = localStorage.getItem(USER_KEY);
+let user = saved !== null && USER_ID.test(saved) ? saved : "alice";
 
 /** The engine trusts whoever the request says it is; the page lets you say it, to see how users are kept apart. */
 export const api = new Api(() => user);
``n
`playground/src/core/transcript.ts`：

``diff
@@ -106,6 +106,7 @@ function apply(turn: AssistantTurn, event: WireEvent): void {
       own()?.task?.calls.push({ name: d.name, args: d.args, status: "running", ...kindOf(d as KindInfo) });
       break;
     case "task.tool_result": {
+      // shortcut: a Subagent's calls have no id, so a result goes to the earliest running call of that name; parallel calls of one name may swap results, until the engine sends ids.
       const call = own()?.task?.calls.find((c) => c.name === d.name && c.status === "running");
       if (call) Object.assign(call, { status: "done", result: d.content });
       break;
``n
`tests/test_playground_demo.py`：

``diff
@@ -1,3 +1,5 @@
+import json
+
 import pytest
 
 from http_helpers import frames, serving
@@ -42,8 +44,11 @@ async def test_the_form_message_asks_a_form_and_goes_on_after_the_answer(db, roo
         form_id = events[-2]["data"]["form_id"]
         answer = {"city": "Paris", "guests": 2, "vegan": False, "days": ["Sat"]}
         reply = frames(await http.post("/sessions/s1/form/reply", json={"answer": answer}))
-        assert [e["type"] for e in reply if e["type"] == "tool.result"] and reply[-1]["type"] == "run.done"
-        assert form_id.startswith("f")
+        assert reply[-1]["type"] == "run.done"
+        # the answer reached the tool call the form was asked from, with its types intact
+        result = next(e["data"] for e in reply if e["type"] == "tool.result")
+        assert result["name"] == "AskForm" and result["id"] == form_id
+        assert json.loads(result["content"]) == answer
 
 
 async def test_the_whoami_message_calls_the_oauth_servers_tool(db, root):
``n

**?????** `pnpm test` ? **83 passed**??? 76??? 7 ????????????????? Run ?????????? Run ???????????????????????? MCP ????????????????????????"????"???????????????????????????`uv run pytest -q` ? `496 passed, 1 skipped`?`git diff --check` ???????????????????????????????????????????"???"?OAuth ????????????
