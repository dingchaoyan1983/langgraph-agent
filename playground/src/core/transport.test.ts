import { Chat } from "@ai-sdk/react";
import type { UIMessage } from "ai";
import { describe, expect, it } from "vitest";
import { HttpError, type Api } from "./api.ts";
import { answeredForm, chatLink } from "./transport.ts";

const sse = (...frames: unknown[]) =>
  new Response([...frames, "[DONE]"].map((f) => `data: ${typeof f === "string" ? f : JSON.stringify(f)}

`).join(""), {
    status: 200,
    headers: { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1" },
  });
const done = (id = "a-u1") => sse({ type: "start", messageId: id }, { type: "finish", finishReason: "stop" });

type Seen = { url: string; method: string; user: string | null; body: any };

function engine(respond: (seen: Seen) => Response) {
  const seen: Seen[] = [];
  const api = {
    currentUser: () => "alice",
    fetch: async (input: RequestInfo | URL, init?: RequestInit) => {
      const call = { url: String(input), method: init?.method ?? "GET", user: new Headers(init?.headers).get("x-user-id"), body: init?.body ? JSON.parse(String(init.body)) : undefined };
      seen.push(call);
      return respond(call);
    },
  } as unknown as Api;
  return { seen, api };
}

const asking = (state: "input-available" | "output-available" | "output-error" = "input-available", extra: object = {}): UIMessage[] => [
  { id: "u1", role: "user", parts: [{ type: "text", text: "plan" }] },
  { id: "a-u1", role: "assistant", parts: [{ type: "tool-AskForm", toolCallId: "f1", state, input: { fields: [] }, ...extra } as any] },
];

function chatOf(api: Api, messages: UIMessage[] = []) {
  const link = chatLink(api);
  return Object.assign(new Chat<UIMessage>({ id: "s1", messages, transport: link.transport, sendAutomaticallyWhen: link.shouldSend }), { link });
}

describe("transport", () => {
  it("posts only the last message, as the user, to the Session", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, [{ id: "u0", role: "user", parts: [{ type: "text", text: "old" }] }]).sendMessage({ text: "hi" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ url: "/sessions/s1/messages", method: "POST", user: "alice" });
    expect(seen[0].body.messages).toHaveLength(1);
    expect(seen[0].body.messages[0]).toMatchObject({ role: "user", parts: [{ type: "text", text: "hi" }] });
  });

  it("sends an answer to the question to the form endpoint, by itself, and goes on in the same reply", async () => {
    const { api, seen } = engine(() => sse({ type: "start", messageId: "a-u1" }, { type: "tool-output-available", toolCallId: "f1", output: "{}" }, { type: "text-start", id: "t" }, { type: "text-delta", id: "t", delta: "ok" }, { type: "text-end", id: "t" }, { type: "finish", finishReason: "stop" }));
    const chat = chatOf(api, asking());
    await chat.addToolOutput({ tool: "AskForm", toolCallId: "f1", output: { city: "Paris" } });
    await new Promise((r) => setTimeout(r, 20));
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/form/reply", { answer: { city: "Paris" } }]]);
    expect(chat.messages.map((m) => m.id)).toEqual(["u1", "a-u1"]);
    expect(chat.messages[1].parts.map((p) => p.type)).toEqual(["tool-AskForm", "text"]);
  });

  it("sends the cancelling of a question to its own endpoint, with the words if there are any", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, asking()).addToolOutput({ tool: "AskForm", toolCallId: "f1", state: "output-error", errorText: "not now" });
    await new Promise((r) => setTimeout(r, 20));
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/form/cancel", { message: "not now" }]]);
  });

  it("asks to resume a Run that was cut off, with nothing to send", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api, [{ id: "u1", role: "user", parts: [{ type: "text", text: "go" }] }]).sendMessage(undefined, { body: { action: "resume" } });
    expect(seen.map((s) => [s.url, s.body])).toEqual([["/sessions/s1/resume", {}]]);
  });

  it("follows the Run of a Session from its start", async () => {
    const { api, seen } = engine(() => done());
    await chatOf(api).resumeStream();
    expect(seen.map((s) => [s.method, s.url, s.user])).toEqual([["GET", "/sessions/s1/events", "alice"]]);
  });

  it("raises a refusal as an HttpError with the engine's words", async () => {
    const { api } = engine(() => new Response(JSON.stringify({ error: "the session is busy" }), { status: 409, headers: { "content-type": "application/json" } }));
    const chat = chatOf(api);
    await chat.sendMessage({ text: "hi" });
    expect(chat.status).toBe("error");
    expect(chat.error).toBeInstanceOf(HttpError);
    expect(chat.error).toMatchObject({ status: 409, message: "the session is busy" });
  });
});

describe("answers", () => {
  const link = chatLink({} as Api);

  it("finds an answer only when it is the last thing in the reply", () => {
    expect(answeredForm(asking())).toBeUndefined();
    expect(answeredForm(asking("output-available", { output: { a: 1 } }))?.toolCallId).toBe("f1");
    const after = asking("output-available", { output: {} });
    after[1].parts.push({ type: "text", text: "ok" });
    expect([answeredForm(after), link.shouldSend({ messages: after })]).toEqual([undefined, false]);
  });

  it("does not send after a Run that merely ended on a tool result", () => {
    const messages: UIMessage[] = [{ id: "a", role: "assistant", parts: [{ type: "tool-add", toolCallId: "c", state: "output-available", input: {}, output: "3" } as any] }];
    expect(link.shouldSend({ messages })).toBe(false);
  });

  it("sends an answer once, even when the Run that took it ends with nothing after it", async () => {
    const { api, seen } = engine(() => done());
    const chat = chatOf(api, asking());
    await chat.addToolOutput({ tool: "AskForm", toolCallId: "f1", output: { city: "Paris" } });
    await new Promise((r) => setTimeout(r, 50));
    expect(seen).toHaveLength(1);
  });

  it("opens the question again when its answer was refused, and lets it be answered again", () => {
    const answered = asking("output-available", { output: { a: 1 } });
    expect(link.shouldSend({ messages: answered })).toBe(true);
    const reopened = link.reopenAnswer(answered);
    expect(reopened[1].parts.at(-1)).toMatchObject({ state: "input-available", toolCallId: "f1" });
    expect("output" in reopened[1].parts.at(-1)!).toBe(false);
    const open = asking();
    expect(link.reopenAnswer(open)).toBe(open);
  });
});
