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
    const user = this.user;
    try {
      await this.refreshSessions();
    } catch (err) {
      if (user === this.user) this.fail(err);
      return;
    }
    if (user !== this.user) return;
    const first = this.state.sessions[0];
    await Promise.all([this.refreshMcp(), first ? this.open(first.id) : Promise.resolve()]);
  }

  async setUser(user: string): Promise<void> {
    this.controller?.abort();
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

  async open(id: string): Promise<void> {
    this.controller?.abort();
    const epoch = ++this.epoch;
    this.set({ sessionId: id, turns: [], running: false, resumable: false, error: null });
    let history;
    try {
      // The list's `running` is as old as the list, so it is read again: it decides whether to follow a Run.
      [history] = await Promise.all([this.api.history(id), this.refreshSessions().catch(() => {})]);
    } catch (err) {
      if (epoch === this.epoch) this.fail(err);
      return;
    }
    if (epoch !== this.epoch) return;
    const going = this.state.sessions.find((s) => s.id === id)?.running ?? false;
    const turns = fromHistory(history);
    // A Run that is going is replayed from its start, so what the stored conversation has of it would be shown twice.
    this.set({ turns: going ? untilLastUser(turns) : turns, resumable: history.interrupted && !going });
    if (going) await this.run((signal) => this.api.follow(id, signal), undefined, true);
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
      const epoch = this.epoch;
      // Busy from here, so a second Enter does not make a second session.
      this.set({ running: true });
      try {
        id = await this.api.createSession();
      } catch (err) {
        if (epoch === this.epoch) this.set({ running: false });
        this.fail(err);
        return false;
      }
      if (epoch !== this.epoch) return false;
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

  /** `replay`: the source replays a Run from its start, and may find it over already. */
  private async run(source: Source, restore?: Turn[], replay = false): Promise<boolean> {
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
        await this.settle(epoch, replay);
      }
    }
    return true;
  }

  /** After a Run: what the engine now holds about the session, which the events do not say. */
  private async settle(epoch: number, replay: boolean): Promise<void> {
    const id = this.state.sessionId;
    if (!id) return;
    try {
      const [history] = await Promise.all([this.api.history(id), this.refreshSessions().catch(() => {}), this.refreshMcp()]);
      if (epoch !== this.epoch) return;
      // A Run that ended before the replay began says only that it is done: its answer is in the stored conversation.
      const last = this.state.turns.at(-1);
      const ended = replay && last?.type === "assistant" && last.end === "done" && last.blocks.length === 0;
      let turns = ended ? fromHistory(history) : adoptAttachments(this.state.turns, fromHistory(history));
      if (history.form && !pendingForm(turns)) turns = applyEvent(turns, { type: "form.requested", data: history.form });
      this.set({ turns, resumable: history.interrupted });
    } catch {
      // The Run's own outcome is on screen already; a failed refresh must not replace it.
    }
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
}
