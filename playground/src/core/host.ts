export type Review = { method: string; label: string; contentTypes: string[] };
export type Shortcut = { id: string; label: string; needsPrompt?: boolean; review?: Review };
export type Manifest = { shortcuts: Shortcut[] };
export type Host = { manifest: Manifest; call: (method: string, payload?: unknown, timeoutMs?: number) => Promise<unknown> };

/** The Agent's tool for content the user should review; the chat shows its finished calls as a review card. */
export const REVIEW_TOOL = "ProposeContent";

export const EMPTY: Manifest = { shortcuts: [] };
export const NO_HOST: Host = { manifest: EMPTY, call: () => Promise.reject(new Error("no host page is connected")) };

const isText = (x: unknown): x is string => typeof x === "string" && x !== "";
const isRecord = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

function parseReview(r: unknown): Review | undefined {
  const contentTypes = isRecord(r) && Array.isArray(r.contentTypes) ? r.contentTypes.filter(isText) : [];
  if (!isRecord(r) || !isText(r.method) || !isText(r.label) || contentTypes.length === 0) return undefined;
  return { method: r.method, label: r.label, contentTypes };
}

/** What the host page said it can do, with whatever is malformed left out: the page is somebody else's code. */
export function parseManifest(raw: unknown): Manifest {
  if (!isRecord(raw)) return EMPTY;
  const shortcuts = (Array.isArray(raw.shortcuts) ? raw.shortcuts : []).flatMap((s): Shortcut[] =>
    isRecord(s) && isText(s.id) && isText(s.label)
      ? [{ id: s.id, label: s.label, needsPrompt: typeof s.needsPrompt === "boolean" ? s.needsPrompt : undefined, review: parseReview(s.review) }]
      : [],
  );
  return { shortcuts };
}

// shortcut: the first shortcut that takes the content type wins, because a proposal does not say which shortcut it came from; carry the shortcut id in the proposal once two shortcuts take the same type but apply it differently.
export const reviewFor = (manifest: Manifest, contentType: string): Review | undefined => manifest.shortcuts.find((s) => s.review?.contentTypes.includes(contentType))?.review;
