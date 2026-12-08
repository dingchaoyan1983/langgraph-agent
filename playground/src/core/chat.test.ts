import { describe, expect, it, vi } from "vitest";
import { HttpError } from "./api.ts";
import { Chat, type ApiLike } from "./chat.ts";
import type { AssistantTurn } from "./transcript.ts";
import type { History, McpServer, NewMcpServer, SessionInfo, WireEvent } from "./types.ts";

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
    mcpAdd: vi.fn(async (_server: NewMcpServer) => {}),
    mcpRemove: vi.fn(async (_name: string) => {}),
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
    let live = [session("s1"), session("s2")];
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: live, next_cursor: null })),
      deleteSession: vi.fn(async (id: string) => void (live = live.filter((s) => s.id !== id))),
    });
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

  it("reads the stored conversation when a resumed stream ended without a single event", async () => {
    const api = fakeApi({
      history: vi.fn(async (): Promise<History> => ({ messages: [{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "t1", name: "Task", args: {}, kind: "subagent" }] }], form: null, interrupted: true })),
      resume: vi.fn(() => events([])),
    });
    const chat = chatOf(api);
    await chat.open("s1");
    expect(chat.getState().resumable).toBe(true);
    await chat.resume();
    expect(api.history).toHaveBeenCalledTimes(2); // the old end of that turn says nothing about what the stream did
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
    expect(api.history).toHaveBeenCalledOnce(); // the one that opening the session made, not another after the replay
  });
});

describe("Chat stale answers", () => {
  it("reads the list again before deciding that a session has no Run going, so coming back to a running one follows it", async () => {
    let running = false;
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running })], next_cursor: null })),
      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: false })),
      follow: vi.fn(() => events([ev("text.delta", { text: "still going" }), ev("run.done")])),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(api.follow).not.toHaveBeenCalled();
    running = true; // a Run began while the page looked elsewhere; the list it holds does not know
    await chat.open("a");
    expect(api.follow).toHaveBeenCalledWith("a", expect.anything());
    expect(tail(chat).blocks).toEqual([{ type: "text", text: "still going" }]);
  });

  it("shows the stored answer when the Run it follows ended before the replay began", async () => {
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }, { role: "assistant" as const, text: "the whole answer", tool_calls: [] }], form: null, interrupted: false })),
      follow: vi.fn(() => events([ev("run.done")])),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(tail(chat).blocks).toEqual([{ type: "text", text: "the whole answer" }]);
  });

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

  it("closes the replay when the conversation cannot be read after it began", async () => {
    let closed = false;
    async function* replayed() {
      try {
        yield ev("text.delta", { text: "so far" });
        yield ev("run.done");
      } finally {
        closed = true;
      }
    }
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
      follow: vi.fn(() => replayed()),
      history: vi.fn(async () => { throw new HttpError(500, "broken"); }),
    });
    const chat = chatOf(api);
    await chat.start();
    expect([chat.getState().error, closed]).toEqual(["broken", true]);
  });

  it("does not read the conversation of a session it was told to leave while the replay was starting", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    async function* slowStart(_id: string, signal?: AbortSignal) {
      await gate;
      if (signal?.aborted) throw new Error("aborted");
      yield ev("run.done");
    }
    const asked: string[] = [];
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true }), session("b")], next_cursor: null })),
      follow: vi.fn((id: string, signal?: AbortSignal) => slowStart(id, signal)),
      history: vi.fn(async (id: string) => {
        asked.push(id);
        return { messages: [{ role: "user" as const, text: `in ${id}` }], form: null, interrupted: false };
      }),
    });
    const chat = chatOf(api);
    const opening = chat.open("a");
    await sleep();
    await chat.open("b");
    release();
    await opening;
    expect(asked).toEqual(["b"]);
  });

  it("keeps the notice that a followed Run was stopped, which the stored conversation does not have", async () => {
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("a", { running: true })], next_cursor: null })),
      history: vi.fn(async () => ({ messages: [{ role: "user" as const, text: "go" }], form: null, interrupted: false })),
      follow: vi.fn(() => events([ev("run.interrupted")])),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(tail(chat).end).toBe("interrupted");
  });

  it("does not put the previous user's sessions and servers into the next user's view", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let user = "alice";
    const api = fakeApi({
      listSessions: vi.fn(async () => {
        const who = user;
        if (who === "alice") await gate;
        return { sessions: [session(`of-${who}`)], next_cursor: null };
      }),
      mcpList: vi.fn(async () => [{ name: `mcp-of-${user}`, personal: false, oauth: false, status: "connected" as const }]),
    });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    const starting = chat.start();
    await sleep();
    await chat.setUser("bob");
    release();
    await starting;
    const state = chat.getState();
    expect([state.sessionId, state.sessions.map((s) => s.id), state.mcp.map((m) => m.name)]).toEqual(["of-bob", ["of-bob"], ["mcp-of-bob"]]);
  });

  it("does not show the previous user's MCP servers when their answer comes late", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let user = "alice";
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [], next_cursor: null })),
      mcpList: vi.fn(async () => {
        const who = user;
        if (who === "alice") await gate;
        return [{ name: `mcp-of-${who}`, personal: false, oauth: false, status: "connected" as const }];
      }),
    });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    const starting = chat.start();
    await sleep();
    await chat.setUser("bob");
    release();
    await starting;
    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["mcp-of-bob"]);
  });

  it("makes one session for two quick sends", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    const [first, second] = await Promise.all([chat.send("one", []), chat.send("two", [])]);
    expect([first, second, api.createSession.mock.calls.length]).toEqual([true, false, 1]);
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

  it("waits once for a server clicked twice, and stops waiting when the attempt is cancelled", async () => {
    const api = fakeApi({ mcpList: vi.fn(async () => status("needs_auth")) });
    const open = vi.fn();
    const chat = chatOf(api, { authWaitMs: 60_000, pollMs: 1 });
    const waiting = chat.authorize("demo", open);
    await chat.authorize("demo", open);
    await sleep();
    expect([open.mock.calls.length, api.mcpAuthorize.mock.calls.length, chat.getState().authorizing]).toEqual([1, 1, ["demo"]]);
    await chat.cancelAuth("demo");
    await waiting; // would take a minute if cancelling did not end the wait
    expect(chat.getState().authorizing).toEqual([]);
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

describe("Chat MCP management", () => {
  const web = { name: "web", url: "https://example.com/mcp" };

  it("adds a server and shows the new list", async () => {
    const lists: McpServer[][] = [[], [{ name: "web", personal: true, oauth: false, status: "idle" }]];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api);
    await chat.refreshMcp();
    expect(await chat.addMcp(web)).toBe(true);
    expect(api.mcpAdd).toHaveBeenCalledWith(web);
    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["web"]);
  });

  it("reports why a server was refused and says it was not added", async () => {
    const api = fakeApi({ mcpAdd: vi.fn(async () => { throw new HttpError(409, "a server of that name exists already"); }) });
    const chat = chatOf(api);
    expect(await chat.addMcp(web)).toBe(false);
    expect(chat.getState().error).toBe("a server of that name exists already");
    expect(api.mcpList).not.toHaveBeenCalled();
  });

  it("removes a server and shows the new list", async () => {
    const lists: McpServer[][] = [[{ name: "web", personal: true, oauth: true, status: "needs_auth" }], []];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api, { authWaitMs: 60_000, pollMs: 1 });
    await chat.refreshMcp();
    const waiting = chat.authorize("web", vi.fn());
    await sleep();
    expect(chat.getState().authorizing).toEqual(["web"]);
    await chat.removeMcp("web");
    await waiting;
    expect(api.mcpRemove).toHaveBeenCalledWith("web");
    expect([chat.getState().mcp, chat.getState().authorizing]).toEqual([[], []]);
  });

  it("reports a failed removal", async () => {
    const api = fakeApi({ mcpRemove: vi.fn(async () => { throw new HttpError(404, "no such personal server"); }) });
    const chat = chatOf(api);
    await chat.removeMcp("web");
    expect(chat.getState().error).toBe("no such personal server");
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
