// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { UIMessage } from "ai";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HttpError, type Api } from "../core/api.ts";
import type { Opened } from "../core/chat.ts";
import { chatLink } from "../core/transport.ts";
import { Conversation } from "./Conversation.tsx";

afterEach(cleanup);

const sse = (...frames: unknown[]) =>
  new Response([...frames, "[DONE]"].map((f) => `data: ${typeof f === "string" ? f : JSON.stringify(f)}\n\n`).join(""), {
    status: 200,
    headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
  });
const refusal = (status: number, error: string) => new Response(JSON.stringify({ error }), { status, headers: { "content-type": "application/json" } });
const start = { type: "start", messageId: "a-u1" };
const finish = { type: "finish", finishReason: "stop" };
const text = (body: string) => [{ type: "text-start", id: "t" }, { type: "text-delta", id: "t", delta: body }, { type: "text-end", id: "t" }];
const asking = [
  start,
  { type: "tool-input-start", toolCallId: "f1", toolName: "AskForm" },
  { type: "tool-input-available", toolCallId: "f1", toolName: "AskForm", input: { fields: [{ key: "city", type: "string" }] }, providerMetadata: { lgagent: { kind: "form" } } },
  { type: "finish", finishReason: "tool-calls" },
];

type Seen = { method: string; url: string; body: any };

function mount(respond: (seen: Seen) => Response, over: { history?: Opened["history"]; running?: boolean; interrupted?: boolean; onCompact?: () => Promise<Opened["history"]> } = {}) {
  const seen: Seen[] = [];
  const api = {
    currentUser: () => "alice",
    fetch: async (input: RequestInfo | URL, init?: RequestInit) => {
      const call = { method: init?.method ?? "GET", url: String(input), body: init?.body ? JSON.parse(String(init.body)) : undefined };
      seen.push(call);
      return respond(call);
    },
  } as unknown as Api;
  const props = {
    onStop: vi.fn(async () => {}),
    onRunning: vi.fn(),
    onRunEnded: vi.fn(),
    loadInterrupted: vi.fn(async () => over.interrupted ?? false),
    onAuthorize: vi.fn(),
    onCompact: vi.fn(over.onCompact ?? (async () => ({ messages: [], interrupted: false }))),
  };
  const session: Opened = { id: "s1", key: 1, history: over.history ?? { messages: [], interrupted: false }, running: over.running ?? false };
  render(<Conversation session={session} title="t" link={chatLink(api)} {...props} />);
  return { seen, ...props };
}

const say = (body: string) => {
  fireEvent.change(screen.getByRole("textbox"), { target: { value: body } });
  fireEvent.click(screen.getByRole("button", { name: "发送" }));
};
const turns = () => document.querySelectorAll(".turn.assistant").length;

describe("Conversation", () => {
  it("shows the message at once and the reply as it comes, and tells when the Run is over", async () => {
    const page = mount(() => sse(start, ...text("hello there"), finish));
    say("hi");
    expect(await screen.findByText("hello there")).toBeTruthy();
    expect(screen.getByText("hi")).toBeTruthy();
    expect(page.seen[0]).toMatchObject({ method: "POST", url: "/sessions/s1/chat" });
    expect(page.seen[0].body.messages[0]).toMatchObject({ role: "user", parts: [{ type: "text", text: "hi" }] });
    await waitFor(() => expect(page.onRunEnded).toHaveBeenCalledOnce());
    expect(page.onRunning).toHaveBeenCalledWith(true);
    expect(page.onRunning).toHaveBeenLastCalledWith(false);
  });

  it("sends the files along as data URLs", async () => {
    const page = mount(() => sse(start, finish));
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, { target: { files: [new File(["hello"], "a.txt", { type: "text/plain" })] } });
    await screen.findByText(/a\.txt/);
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(page.seen).toHaveLength(1));
    expect(page.seen[0].body.messages[0].parts).toEqual([{ type: "file", mediaType: "text/plain", filename: "a.txt", url: "data:text/plain;base64,aGVsbG8=" }]);
  });

  it("renders assistant Markdown as structured content without interpreting user text", async () => {
    mount(() => sse(start, ...text("**Ready**\n\n| File |\n| --- |\n| notes.md |\n\n```text\nhello\n```"), finish));
    say("**literal**");
    expect(await screen.findByText("Ready", { selector: '[data-streamdown="strong"]' })).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    expect(document.querySelector(".message-markdown pre")?.textContent).toContain("hello");
    expect(screen.getByText("**literal**")).toBeTruthy();
  });

  it("takes the message back into the composer when the engine refuses it", async () => {
    mount(() => refusal(409, "the session is busy"));
    say("hi");
    expect((await screen.findAllByText(/the session is busy/)).length).toBeGreaterThan(0);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("hi");
    expect(document.querySelectorAll(".turn.user")).toHaveLength(0);
  });

  it("shows a failed Run as an error at the end of its reply", async () => {
    mount(() => sse(start, ...text("so far"), { type: "error", errorText: "TimeoutError" }));
    say("hi");
    expect(await screen.findByText("（出错：TimeoutError）")).toBeTruthy();
    expect(screen.getByText("so far")).toBeTruthy();
  });

  it("answers a question in the same reply, and the Run goes on", async () => {
    const page = mount((seen) => (seen.url.endsWith("/form/reply") ? sse(start, { type: "tool-output-available", toolCallId: "f1", output: "{}" }, ...text("Paris it is"), finish) : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.change(screen.getByPlaceholderText("请输入"), { target: { value: "Paris" } });
    fireEvent.click(screen.getByRole("button", { name: "提交回答" }));
    expect(await screen.findByText("Paris it is")).toBeTruthy();
    expect(page.seen.map((s) => [s.url, s.body]).slice(1)).toEqual([["/sessions/s1/form/reply", { answer: { city: "Paris" } }]]);
    expect(turns()).toBe(1);
    expect(screen.getByText("已回答", { selector: "p" })).toBeTruthy();
  });

  it("cancels a question", async () => {
    const page = mount((seen) => (seen.url.endsWith("/form/cancel") ? sse(start, { type: "tool-output-error", toolCallId: "f1", error: "x", errorText: "x" }, finish) : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(await screen.findByText("已取消", { selector: "p" })).toBeTruthy();
    expect(page.seen.at(-1)).toMatchObject({ url: "/sessions/s1/form/cancel", body: {} });
  });

  it("leaves the question open when its answer is refused", async () => {
    mount((seen) => (seen.url.endsWith("/form/reply") ? refusal(400, "city: bad answer") : sse(...asking)));
    say("plan");
    await screen.findByText("Agent 的问题");
    fireEvent.change(screen.getByPlaceholderText("请输入"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "提交回答" }));
    expect((await screen.findAllByText(/city: bad answer/)).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "提交回答" })).toBeTruthy();
  });

  it("follows a Run that is going when the Session is opened, from its start, replacing what was stored of it", async () => {
    const stored: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "go" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "half" }] },
    ];
    const page = mount(() => sse(start, ...text("the whole answer"), finish), { history: { messages: stored, interrupted: false }, running: true });
    expect(await screen.findByText("the whole answer")).toBeTruthy();
    expect(screen.queryByText("half")).toBeNull();
    expect(page.seen[0]).toMatchObject({ method: "GET", url: "/sessions/s1/events" });
    expect(turns()).toBe(1);
  });

  it("follows a Run that goes on after a Form from its start, whole: the call comes before its result and the words before the call are kept", async () => {
    const stored: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "go" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "I will ask" }, { type: "tool-AskForm", toolCallId: "f1", state: "input-available", input: { fields: [] } } as any] },
    ];
    const replay = [
      { type: "start", messageId: "a-u1" },
      { type: "start-step" },
      ...text("I will ask"),
      { type: "tool-input-start", toolCallId: "f1", toolName: "AskForm" },
      { type: "tool-input-available", toolCallId: "f1", toolName: "AskForm", input: { fields: [] }, providerMetadata: { lgagent: { kind: "form" } } },
      { type: "tool-output-available", toolCallId: "f1", output: "{}" },
      { type: "finish-step" },
      { type: "start-step" },
      ...text("thanks"),
      { type: "finish-step" },
      finish,
    ];
    mount(() => sse(...replay), { history: { messages: stored, interrupted: false }, running: true });
    expect(await screen.findByText("thanks")).toBeTruthy();
    expect(screen.getByText("I will ask")).toBeTruthy();
    expect(screen.queryByText(/No tool invocation/)).toBeNull();
    expect(turns()).toBe(1);
  });

  it("says a Run was stopped, and offers to continue it when the engine holds calls it left unanswered", async () => {
    const page = mount((seen) => (seen.url.endsWith("/resume") ? sse(start, ...text("finished"), finish) : sse(start, { type: "abort", reason: "interrupted" })), { interrupted: true });
    say("go");
    expect(await screen.findByText("（已停止）")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "继续" }));
    expect(await screen.findByText("finished")).toBeTruthy();
    expect(page.seen.at(-1)).toMatchObject({ url: "/sessions/s1/resume", body: {} });
  });

  it("asks the engine to stop when the stop button is pressed", async () => {
    const page = mount(() => new Response(new ReadableStream(), { status: 200, headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" } }));
    say("hi");
    fireEvent.click(await screen.findByRole("button", { name: "停止" }));
    expect(page.onStop).toHaveBeenCalledOnce();
  });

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

  it("shows the reasoning of a reply, collapsed once it is over", async () => {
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
    expect(screen.getByText("let me think")).toBeTruthy();
    expect(screen.getByText("the answer")).toBeTruthy();
    expect(summary.closest("details")!.hasAttribute("open")).toBe(false);
  });

  it("compresses on request and shows the summary where the conversation was cut", async () => {
    const before: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "yo" }] },
    ];
    const summary = { id: "s1", role: "system", parts: [{ type: "data-summary", data: { text: "the gist" } }] } as UIMessage;
    const page = mount(() => sse(start, finish), { history: { messages: before, interrupted: false }, onCompact: async () => ({ messages: [...before, summary], interrupted: false }) });
    fireEvent.click(screen.getByRole("button", { name: "压缩" }));
    expect(await screen.findByText("早前的对话已压缩")).toBeTruthy();
    expect(screen.getByText("the gist")).toBeTruthy();
    expect(screen.getByText("hi")).toBeTruthy();
    expect(page.onCompact).toHaveBeenCalledOnce();
    await waitFor(() => expect((screen.getByRole("button", { name: "压缩" }) as HTMLButtonElement).disabled).toBe(true));
  });

  it("locks the message box while a compression is under way", async () => {
    const before: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "yo" }] },
    ];
    let done!: (h: Opened["history"]) => void;
    mount(() => sse(start, finish), { history: { messages: before, interrupted: false }, onCompact: () => new Promise((resolve) => (done = resolve)) });
    fireEvent.click(screen.getByRole("button", { name: "压缩" }));
    expect(await screen.findByRole("button", { name: "压缩中…" })).toBeTruthy();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "发送" }) as HTMLButtonElement).disabled).toBe(true);
    done({ messages: before, interrupted: false });
    await waitFor(() => expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(false));
  });

  it("has nothing to compress in an empty conversation", () => {
    mount(() => sse(start, finish));
    expect((screen.getByRole("button", { name: "压缩" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says why a compression was refused and leaves the conversation as it was", async () => {
    const before: UIMessage[] = [
      { id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] },
      { id: "a-u1", role: "assistant", parts: [{ type: "text", text: "yo" }] },
    ];
    mount(() => sse(start, finish), { history: { messages: before, interrupted: false }, onCompact: async () => Promise.reject(new HttpError(502, "could not compress the conversation")) });
    fireEvent.click(screen.getByRole("button", { name: "压缩" }));
    expect((await screen.findByRole("alert")).textContent).toContain("could not compress the conversation");
    expect(screen.getByText("yo")).toBeTruthy();
    expect(screen.queryByText("早前的对话已压缩")).toBeNull();
  });

  it("tells the user which MCP server needs authorization, and sends them to it", async () => {
    const page = mount(() => sse(start, { type: "data-mcp-needs-auth", transient: true, data: { server: "demo" } }, ...text("x"), finish));
    say("hi");
    const note = (await screen.findByText(/MCP 服务「demo」需要授权/)).closest("p")!;
    fireEvent.click(within(note).getByRole("button", { name: "去授权" }));
    expect(page.onAuthorize).toHaveBeenCalledWith("demo");
  });
});
