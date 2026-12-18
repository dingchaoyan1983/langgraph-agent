import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { Api, HttpError } from "./api.ts";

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

  it("formats validation errors with their body fields and reasons", async () => {
    const { api } = fakeFetch(() => json({ detail: [
      { loc: ["body", "callback_url"], msg: "Field required", input: "not shown" },
      { loc: ["body"], msg: "Invalid JSON" },
    ] }, 422));
    await expect(api.mcpComplete("my web", "")).rejects.toMatchObject({
      status: 422,
      message: "Invalid request: callback_url: Field required; Invalid JSON",
    });
  });

  it("falls back to the status when validation details are unusable", async () => {
    const { api } = fakeFetch(() => json({ detail: [null, { msg: " " }, { msg: 42 }] }, 422));
    await expect(api.mcpComplete("my web", "")).rejects.toMatchObject({ status: 422, message: "422" });
  });

  it("interrupts and deletes a session", async () => {
    const { api, calls } = fakeFetch(() => new Response(null, { status: 204 }));
    await api.interrupt("s1");
    await api.deleteSession("s1");
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/sessions/s1/interrupt"],
      ["DELETE", "/sessions/s1"],
    ]);
  });

  it("asks the engine to compress a session", async () => {
    const { api, calls } = fakeFetch(() => new Response(null, { status: 204 }));
    await api.compact("s1");
    expect(calls[0]).toMatchObject({ url: "/sessions/s1/compact", method: "POST" });
  });

  it("sends a recording as it is, and reads what was said", async () => {
    const { api, calls } = fakeFetch(() => json({ text: "你好。" }));
    const wav = new Blob(["RIFF"], { type: "audio/wav" });
    expect(await api.transcribe(wav)).toBe("你好。");
    expect(calls[0]).toMatchObject({ url: "/transcribe", method: "POST", headers: { "X-User-Id": "alice", "Content-Type": "audio/wav" } });
    expect(calls[0].body).toBe(wav);
  });

  it("turns a refused recording into an HttpError with the server's words", async () => {
    const { api } = fakeFetch(() => json({ error: "could not transcribe the audio" }, 502));
    await expect(api.transcribe(new Blob(["x"], { type: "audio/wav" }))).rejects.toMatchObject({ status: 502, message: "could not transcribe the audio" });
  });

  it("reads a stored conversation as messages", async () => {
    const { api, calls } = fakeFetch(() => json({ messages: [{ id: "u1", role: "user", parts: [{ type: "text", text: "hi" }] }], interrupted: true }));
    expect(await api.history("s1")).toMatchObject({ messages: [{ id: "u1" }], interrupted: true });
    expect(calls.map((c) => c.url)).toEqual(["/sessions/s1/messages"]);
  });

  it("lends the chat its fetch and its user, so the chat's requests are the page's own", async () => {
    const { api, calls } = fakeFetch(() => json({}));
    await api.fetch("/sessions/s1/events", { method: "GET" });
    expect([api.currentUser(), calls[0].url]).toEqual(["alice", "/sessions/s1/events"]);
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

class FakeXhr {
  static last: FakeXhr;
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown;
  status = 0;
  statusText = "";
  responseText = "";
  upload: { onprogress?: (e: { lengthComputable: boolean; loaded: number; total: number }) => void } = {};
  onload: () => void = () => {};
  onerror: () => void = () => {};
  constructor() {
    FakeXhr.last = this;
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send(body: unknown) {
    this.body = body;
  }
}

describe("knowledgeUpload", () => {
  const original = globalThis.XMLHttpRequest;
  beforeEach(() => {
    globalThis.XMLHttpRequest = FakeXhr as unknown as typeof XMLHttpRequest;
  });
  afterEach(() => {
    globalThis.XMLHttpRequest = original;
  });

  it("PUTs the file under its encoded name, as the user, and reports how much has gone", async () => {
    const api = new Api(() => "alice");
    const file = new File(["apple"], "我的 文档.md");
    const seen: number[] = [];
    const done = api.knowledgeUpload(file, (fraction) => seen.push(fraction));
    const xhr = FakeXhr.last;
    expect([xhr.method, xhr.url, xhr.headers["X-User-Id"], xhr.body]).toEqual(["PUT", `/knowledge/documents/${encodeURIComponent("我的 文档.md")}`, "alice", file]);
    xhr.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 4 });
    xhr.upload.onprogress?.({ lengthComputable: false, loaded: 2, total: 0 });
    xhr.status = 201;
    xhr.responseText = JSON.stringify({ id: "d1", name: "我的 文档.md" });
    xhr.onload();
    expect(await done).toMatchObject({ id: "d1" });
    expect(seen).toEqual([0.25]);
  });

  it("rejects with the engine's own message", async () => {
    const api = new Api(() => "alice");
    const done = api.knowledgeUpload(new File(["x"], "a.exe"), () => {});
    const xhr = FakeXhr.last;
    xhr.status = 400;
    xhr.responseText = JSON.stringify({ error: "document a.exe is not a supported type (txt, md, pdf, docx)" });
    xhr.onload();
    await expect(done).rejects.toMatchObject({ status: 400, message: "document a.exe is not a supported type (txt, md, pdf, docx)" });
  });

  it("rejects when the network fails", async () => {
    const done = new Api(() => "alice").knowledgeUpload(new File(["x"], "a.md"), () => {});
    FakeXhr.last.onerror();
    await expect(done).rejects.toThrow("上传失败");
  });
});
