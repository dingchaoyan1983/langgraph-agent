import type { UIMessage } from "ai";
import { describe, expect, it, vi } from "vitest";
import { HttpError } from "./api.ts";
import { Chat, type ApiLike } from "./chat.ts";
import type { History, McpServer, NewMcpServer, SessionInfo } from "./types.ts";

const session = (id: string, over: Partial<SessionInfo> = {}): SessionInfo => ({ id, title: id, created_at: "2026-01-01T00:00:00+00:00", updated_at: "2026-01-01T00:00:00+00:00", running: false, ...over });
const said = (id: string, role: "user" | "assistant", text: string): UIMessage => ({ id, role, parts: [{ type: "text", text }] });
const empty: History = { messages: [], interrupted: false };

/** An engine that answers from tables, so a test only says what differs. */
function fakeApi(over: Partial<Record<keyof ApiLike, unknown>> = {}) {
  const base = {
    listSessions: vi.fn(async () => ({ sessions: [] as SessionInfo[], next_cursor: null as string | null })),
    createSession: vi.fn(async () => "new1"),
    deleteSession: vi.fn(async (_id: string) => {}),
    history: vi.fn(async (_id: string): Promise<History> => empty),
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

describe("Chat sessions", () => {
  it("loads the sessions and the MCP servers, and opens the most recent session with its conversation", async () => {
    const stored: History = { messages: [said("u1", "user", "old question"), said("a-u1", "assistant", "old answer")], interrupted: true };
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: [session("s2"), session("s1")], next_cursor: "more" })),
      history: vi.fn(async () => stored),
      mcpList: vi.fn(async () => [{ name: "demo", personal: false, oauth: true, status: "needs_auth" as const }]),
    });
    const chat = chatOf(api);
    await chat.start();
    const state = chat.getState();
    expect([state.opened?.id, state.nextCursor, state.sessions.map((s) => s.id)]).toEqual(["s2", "more", ["s2", "s1"]]);
    expect(api.history).toHaveBeenCalledWith("s2");
    expect(state.opened).toMatchObject({ history: stored, running: false });
    expect(state.mcp[0].name).toBe("demo");
  });

  it("opens an empty draft, made under an id of its own, when the user has no session", async () => {
    const chat = chatOf(fakeApi());
    await chat.start();
    const opened = chat.getState().opened!;
    expect(opened.id).toMatch(/^[0-9a-f]{32}$/);
    expect([opened.history, opened.running]).toEqual([empty, false]);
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
    expect([chat.getState().opened?.id, chat.getState().sessions.map((s) => s.id)]).toEqual(["new1", ["new1"]]);
  });

  it("opens another session and gives it a key of its own, even when it is the one that is open", async () => {
    const api = fakeApi({ history: vi.fn(async (id: string) => ({ messages: [said("u1", "user", `in ${id}`)], interrupted: false })) });
    const chat = chatOf(api);
    await chat.open("s9");
    const first = chat.getState().opened!;
    await chat.open("s9");
    expect([first.id, first.history.messages[0].parts[0]]).toEqual(["s9", { type: "text", text: "in s9" }]);
    expect(chat.getState().opened!.key).not.toBe(first.key);
  });

  it("reads the list again before deciding that a session has no Run going, so coming back to a running one follows it", async () => {
    let running = false;
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session("a", { running })], next_cursor: null })) });
    const chat = chatOf(api);
    await chat.start();
    expect(chat.getState().opened?.running).toBe(false);
    running = true; // a Run began while the page looked elsewhere; the list it holds does not know
    await chat.open("a");
    expect(chat.getState().opened?.running).toBe(true);
  });

  it("drops the answer of a session it was told to leave while that was loading", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const api = fakeApi({
      history: vi.fn(async (id: string) => {
        if (id === "a") await gate;
        return { messages: [said("u1", "user", `in ${id}`)], interrupted: false };
      }),
    });
    const chat = chatOf(api);
    const opening = chat.open("a");
    await sleep();
    await chat.open("b");
    release();
    await opening;
    expect(chat.getState().opened?.id).toBe("b");
  });

  it("pages the list with the cursor", async () => {
    const listSessions = vi.fn(async (_limit?: number, cursor?: string) => (cursor ? { sessions: [session("s3")], next_cursor: null } : { sessions: [session("s1")], next_cursor: "c1" }));
    const chat = chatOf(fakeApi({ listSessions }));
    await chat.refreshSessions();
    await chat.moreSessions();
    expect([chat.getState().sessions.map((s) => s.id), chat.getState().nextCursor]).toEqual([["s1", "s3"], null]);
    expect(listSessions).toHaveBeenLastCalledWith(expect.any(Number), "c1");
  });

  it("deletes a session and opens the next one, or a draft", async () => {
    let live = [session("s1"), session("s2")];
    const api = fakeApi({
      listSessions: vi.fn(async () => ({ sessions: live, next_cursor: null })),
      deleteSession: vi.fn(async (id: string) => void (live = live.filter((s) => s.id !== id))),
    });
    const chat = chatOf(api);
    await chat.start();
    expect(chat.getState().opened?.id).toBe("s1");
    await chat.remove("s1");
    expect([api.deleteSession.mock.calls[0][0], chat.getState().opened?.id]).toEqual(["s1", "s2"]);
    await chat.remove("s2");
    expect(chat.getState().opened?.id).toMatch(/^[0-9a-f]{32}$/);
  });

  it("reloads everything for another user", async () => {
    let user = "alice";
    const api = fakeApi({ listSessions: vi.fn(async () => ({ sessions: [session(`of-${user}`)], next_cursor: null })) });
    const chat = chatOf(api, { onUser: (u: string) => (user = u) });
    await chat.start();
    await chat.setUser("bob");
    expect([chat.getState().user, chat.getState().opened?.id]).toEqual(["bob", "of-bob"]);
  });

  it("reads the sessions and the servers again after a Run", async () => {
    const api = fakeApi();
    const chat = chatOf(api);
    await chat.runEnded();
    expect([api.listSessions.mock.calls.length, api.mcpList.mock.calls.length]).toEqual([1, 1]);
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
    expect([state.opened?.id, state.sessions.map((s) => s.id), state.mcp.map((m) => m.name)]).toEqual(["of-bob", ["of-bob"], ["mcp-of-bob"]]);
  });

  it("does not show the previous user's MCP servers when their answer comes late", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let user = "alice";
    const api = fakeApi({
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
