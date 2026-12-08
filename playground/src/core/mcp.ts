import type { NewMcpServer } from "./types.ts";

// shortcut: the same rule as the engine's, only to answer before a round trip; the engine decides.
const NAME = /^[a-z0-9][a-z0-9_-]*$/;

export type McpDraft = { name: string; url: string; headers: string; oauth: boolean; scope: string; clientId: string; clientSecret: string };

export const emptyDraft: McpDraft = { name: "", url: "", headers: "", oauth: false, scope: "", clientId: "", clientSecret: "" };

/** One `Name: value` per line. A bad line is not quoted back: it may hold a secret. */
export function parseHeaders(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const at = line.indexOf(":");
    const name = line.slice(0, at).trim();
    if (at < 0 || !name) throw new Error("请求头每行写成「名称: 值」。");
    headers[name] = line.slice(at + 1).trim();
  }
  return headers;
}

export function newServer(draft: McpDraft): NewMcpServer {
  const name = draft.name.trim();
  if (!NAME.test(name)) throw new Error("名称只能用小写字母、数字、_ 和 -，并以字母或数字开头。");
  const headers = parseHeaders(draft.headers);
  const settings = Object.fromEntries(
    Object.entries({ scope: draft.scope, client_id: draft.clientId, client_secret: draft.clientSecret })
      .map(([key, value]) => [key, value.trim()])
      .filter(([, value]) => value),
  );
  return {
    name,
    url: draft.url.trim(),
    ...(Object.keys(headers).length ? { headers } : {}),
    ...(draft.oauth ? { oauth: Object.keys(settings).length ? settings : (true as const) } : {}),
  };
}
