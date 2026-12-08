import { parseSse } from "./sse.ts";
import type { History, McpServer, NewMcpServer, OutgoingAttachment, SessionPage, WireEvent } from "./types.ts";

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

  async mcpAdd(server: NewMcpServer): Promise<void> {
    await this.request("/mcp", { method: "POST", body: server });
  }

  async mcpRemove(name: string): Promise<void> {
    await this.request(`/mcp/${encodeURIComponent(name)}`, { method: "DELETE" });
  }
}
