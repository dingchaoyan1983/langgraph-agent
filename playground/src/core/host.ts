export type Shortcut = { id: string; label: string };
export type ActionDecl = { method: string; label: string; preview?: { summary?: string; body?: string } };
export type Manifest = { shortcuts: Shortcut[]; actions: Record<string, ActionDecl> };
export type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> };

export const EMPTY: Manifest = { shortcuts: [], actions: {} };
export const NO_HOST: Host = { manifest: EMPTY, call: () => Promise.reject(new Error("no host page is connected")) };

const isText = (x: unknown): x is string => typeof x === "string" && x !== "";
const isRecord = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

/** What the host page said it can do, with whatever is malformed left out: the page is somebody else's code. */
export function parseManifest(raw: unknown): Manifest {
  if (!isRecord(raw)) return EMPTY;
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] => (isRecord(s) && isText(s.id) && isText(s.label) ? [{ id: s.id, label: s.label }] : []));
  const actions: Manifest["actions"] = {};
  if (isRecord(raw.actions)) {
    for (const [tool, d] of Object.entries(raw.actions)) {
      if (!isRecord(d) || !isText(d.method) || !isText(d.label)) continue;
      const p = isRecord(d.preview) ? d.preview : {};
      actions[tool] = { method: d.method, label: d.label, preview: { ...(isText(p.summary) ? { summary: p.summary } : {}), ...(isText(p.body) ? { body: p.body } : {}) } };
    }
  }
  return { shortcuts, actions };
}
