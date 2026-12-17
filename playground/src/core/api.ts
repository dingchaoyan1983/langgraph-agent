import type { History, McpServer, NewMcpServer, SessionPage } from "./types.ts";

export class HttpError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

type Init = { method?: string; body?: unknown; signal?: AbortSignal };

export async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.error === "string") return body.error;
    if (res.status === 422 && Array.isArray(body?.detail)) {
      const messages = body.detail.flatMap((item: { msg?: unknown; loc?: unknown } | null) => {
        if (typeof item?.msg !== "string" || !item.msg.trim()) return [];
        const location = Array.isArray(item.loc) && item.loc[0] === "body" ? item.loc.slice(1) : [];
        const field = location.filter((part: unknown) => typeof part === "string" || typeof part === "number").join(".");
        return [field ? `${field}: ${item.msg}` : item.msg];
      });
      if (messages.length) return `Invalid request: ${messages.join("; ")}`;
    }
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
    const raw = body instanceof Blob;
    if (body !== undefined) headers["Content-Type"] = raw ? body.type : "application/json";
    const res = await this.fetcher(path, { method, headers, body: body === undefined ? undefined : raw ? body : JSON.stringify(body), signal });
    if (!res.ok) throw new HttpError(res.status, await errorText(res));
    return res;
  }

  /** Who the next request will say it is. */
  currentUser = (): string => this.user();

  /** The fetch every request goes through, for what streams its own responses (the chat). */
  fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => this.fetcher(input, init);

  private async json<T>(path: string, init?: Init): Promise<T> {
    return (await this.request(path, init)).json() as Promise<T>;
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

  async interrupt(id: string): Promise<void> {
    await this.request(`/sessions/${id}/interrupt`, { method: "POST" });
  }

  async compact(id: string): Promise<void> {
    await this.request(`/sessions/${id}/compact`, { method: "POST" });
  }

  /** What a 16 kHz mono WAV recording says. */
  async transcribe(wav: Blob): Promise<string> {
    return (await this.json<{ text: string }>("/transcribe", { method: "POST", body: wav })).text;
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
