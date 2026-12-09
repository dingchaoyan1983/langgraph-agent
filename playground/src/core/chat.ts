import type { Api } from "./api.ts";
import type { History, McpServer, NewMcpServer, SessionInfo } from "./types.ts";

export type ApiLike = Pick<Api, "listSessions" | "createSession" | "deleteSession" | "history" | "mcpList" | "mcpAuthorize" | "mcpComplete" | "mcpCancel" | "mcpAdd" | "mcpRemove">;

/** A conversation the page has open. The conversation itself is the chat's (`Conversation`); this is what it starts from. */
export type Opened = {
  id: string;
  /** Changes every time the Session is opened, so the chat starts over even for the Session that was already open. */
  key: number;
  history: History;
  /** A Run is going in it: the chat follows that Run from its start. */
  running: boolean;
};

export type ChatState = {
  user: string;
  sessions: SessionInfo[];
  nextCursor: string | null;
  opened: Opened | null;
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

const PAGE = 20;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));
const noHistory: History = { messages: [], interrupted: false };

/** The page's sessions and MCP servers, and which Session is open. The messages of that Session are the chat's. */
export class Chat {
  private state: ChatState;
  private readonly listeners = new Set<() => void>();
  /** Changes whenever the view moves to another session or user, so a late reply of the old one is ignored. */
  private epoch = 0;
  private opens = 0;
  /** Changes whenever the user does: the session list and the MCP servers are the user's, whatever session is open. */
  private user = 0;
  /** MCP servers being authorized, so a second click does not start a second wait. */
  private readonly authorizing = new Set<string>();

  constructor(
    private readonly api: ApiLike,
    private readonly options: Options,
  ) {
    this.state = this.initial(options.user);
  }

  private initial(user: string): ChatState {
    return { user, sessions: [], nextCursor: null, opened: null, error: null, mcp: [], authorizing: [] };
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

  fail(err: unknown): void {
    this.set({ error: message(err) });
  }

  dismissError(): void {
    this.set({ error: null });
  }

  private sleep = (ms: number) => (this.options.sleep ?? ((n: number) => new Promise<void>((resolve) => setTimeout(resolve, n))))(ms);

  async start(): Promise<void> {
    const user = this.user;
    try {
      await this.refreshSessions();
    } catch (err) {
      if (user === this.user) this.fail(err);
      return;
    }
    if (user !== this.user) return;
    const first = this.state.sessions[0];
    await Promise.all([this.refreshMcp(), first ? this.open(first.id) : Promise.resolve(this.draft())]);
  }

  async setUser(user: string): Promise<void> {
    this.epoch++;
    this.user++;
    this.options.onUser?.(user);
    this.state = this.initial(user);
    this.listeners.forEach((listener) => listener());
    await this.start();
  }

  async refreshSessions(): Promise<void> {
    const user = this.user;
    const page = await this.api.listSessions(PAGE);
    if (user === this.user) this.set({ sessions: page.sessions, nextCursor: page.next_cursor });
  }

  async moreSessions(): Promise<void> {
    const cursor = this.state.nextCursor;
    if (!cursor) return;
    const user = this.user;
    try {
      const page = await this.api.listSessions(PAGE, cursor);
      if (user === this.user) this.set({ sessions: [...this.state.sessions, ...page.sessions], nextCursor: page.next_cursor });
    } catch (err) {
      if (user === this.user) this.fail(err);
    }
  }

  async newSession(): Promise<void> {
    const user = this.user;
    try {
      const id = await this.api.createSession();
      await this.refreshSessions();
      if (user === this.user) await this.open(id);
    } catch (err) {
      if (user === this.user) this.fail(err);
    }
  }

  /** Opens a Session: its stored conversation, and whether a Run is still going in it. */
  async open(id: string): Promise<void> {
    const epoch = ++this.epoch;
    this.set({ opened: null, error: null });
    // The list's `running` is as old as the list, so it is read again: it decides whether the chat follows a Run.
    await this.refreshSessions().catch(() => {});
    if (epoch !== this.epoch) return;
    let history: History;
    try {
      history = await this.api.history(id);
    } catch (err) {
      if (epoch === this.epoch) this.fail(err);
      return;
    }
    if (epoch !== this.epoch) return;
    this.set({ opened: { id, key: ++this.opens, history, running: this.state.sessions.find((s) => s.id === id)?.running === true } });
  }

  /** A Session the engine does not know yet: it is made by the first message sent to it. */
  draft(): void {
    this.epoch++;
    const id = crypto.randomUUID().replaceAll("-", "");
    this.set({ opened: { id, key: ++this.opens, history: noHistory, running: false }, error: null });
  }

  /** After a Run: what the engine now holds about the sessions and servers, which the stream does not say. */
  async runEnded(): Promise<void> {
    await Promise.all([this.refreshSessions().catch(() => {}), this.refreshMcp()]);
  }

  async remove(id: string): Promise<void> {
    try {
      await this.api.deleteSession(id);
      await this.refreshSessions();
    } catch (err) {
      this.fail(err);
      return;
    }
    if (id !== this.state.opened?.id) return;
    const next = this.state.sessions[0];
    if (next) await this.open(next.id);
    else this.draft();
  }

  async refreshMcp(): Promise<void> {
    const user = this.user;
    try {
      const mcp = await this.api.mcpList();
      if (user === this.user) this.set({ mcp });
    } catch {
      // The MCP panel is optional; an unreachable status endpoint must not block the chat.
    }
  }

  /** Sends the user to the authorization page and waits until the server is connected, or for a while. */
  async authorize(name: string, open: (url: string) => void): Promise<void> {
    if (this.authorizing.has(name)) return;
    this.authorizing.add(name);
    const user = this.user;
    try {
      let url: string | null;
      try {
        url = await this.api.mcpAuthorize(name);
      } catch (err) {
        this.fail(err);
        return;
      }
      if (url === null) return await this.refreshMcp();
      open(url);
      this.set({ authorizing: [...this.state.authorizing, name] });
      const deadline = Date.now() + (this.options.authWaitMs ?? 180_000);
      // `cancelAuth` takes the name out of the state, which ends the wait.
      while (Date.now() < deadline && user === this.user && this.state.authorizing.includes(name)) {
        await this.sleep(this.options.pollMs ?? 1500);
        await this.refreshMcp();
        if (this.state.mcp.find((m) => m.name === name)?.status !== "needs_auth") break;
      }
      if (user === this.user) this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
    } finally {
      this.authorizing.delete(name);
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

  /** True when the engine took the server; otherwise the reason is in `error`. */
  async addMcp(server: NewMcpServer): Promise<boolean> {
    try {
      await this.api.mcpAdd(server);
    } catch (err) {
      this.fail(err);
      return false;
    }
    await this.refreshMcp();
    return true;
  }

  async removeMcp(name: string): Promise<void> {
    try {
      await this.api.mcpRemove(name);
      this.set({ authorizing: this.state.authorizing.filter((n) => n !== name) });
    } catch (err) {
      this.fail(err);
    }
    await this.refreshMcp();
  }
}
