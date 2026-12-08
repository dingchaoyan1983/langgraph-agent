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

  it("adds and removes a personal MCP server", async () => {
    const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : json({ name: "my web" }, 201)));
    await api.mcpAdd({ name: "my-web", url: "https://example.com/mcp", oauth: true });
    await api.mcpRemove("my web");
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/mcp"],
      ["DELETE", "/mcp/my%20web"],
    ]);
    expect(JSON.parse(calls[0].body!)).toEqual({ name: "my-web", url: "https://example.com/mcp", oauth: true });
  });

  it("fetches an attachment with the user header, so it can be shown or saved", async () => {
    const { api, calls } = fakeFetch(() => new Response("hello", { status: 200, headers: { "content-type": "text/plain; charset=utf-8", "x-preview-truncated": "true" } }));
    const file = await api.attachment("s1", "a1", { preview: true });
    expect(calls[0]).toMatchObject({ url: "/sessions/s1/attachments/a1/preview", headers: { "X-User-Id": "alice" } });
    expect(await file.blob.text()).toBe("hello");
    expect([file.contentType, file.truncated]).toEqual(["text/plain; charset=utf-8", true]);
  });
});
