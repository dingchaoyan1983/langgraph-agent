import { useState } from "react";
import { emptyDraft, newServer, type McpDraft } from "../core/mcp.ts";
import type { NewMcpServer } from "../core/types.ts";

/** Asks for a personal MCP server. A refusal from the engine shows in the page's banner and leaves what was typed. */
export function McpForm({ onSubmit, onCancel }: { onSubmit: (server: NewMcpServer) => Promise<boolean>; onCancel: () => void }) {
  const [draft, setDraft] = useState<McpDraft>(emptyDraft);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (patch: Partial<McpDraft>) => setDraft((d) => ({ ...d, ...patch }));

  const submit = async () => {
    let server: NewMcpServer;
    try {
      server = newServer(draft);
    } catch (err) {
      setError((err as Error).message);
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await onSubmit(server);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="mcp-form"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <input aria-label="名称" placeholder="名称，如 my-web" value={draft.name} onChange={(e) => set({ name: e.target.value })} />
      <input aria-label="URL" placeholder="https://…/mcp" value={draft.url} onChange={(e) => set({ url: e.target.value })} />
      <textarea
        aria-label="请求头"
        rows={2}
        placeholder={"请求头（可选），每行一个：\nAuthorization: Bearer …"}
        value={draft.headers}
        onChange={(e) => set({ headers: e.target.value })}
      />
      <label className="row">
        <input type="checkbox" checked={draft.oauth} onChange={(e) => set({ oauth: e.target.checked })} />
        需要 OAuth 授权
      </label>
      {draft.oauth && (
        <details>
          <summary>高级（可选）</summary>
          <input aria-label="scope" placeholder="scope" value={draft.scope} onChange={(e) => set({ scope: e.target.value })} />
          <input aria-label="client_id" placeholder="client_id" value={draft.clientId} onChange={(e) => set({ clientId: e.target.value })} />
          <input aria-label="client_secret" type="password" placeholder="client_secret" value={draft.clientSecret} onChange={(e) => set({ clientSecret: e.target.value })} />
        </details>
      )}
      {error && <small role="alert">{error}</small>}
      <div className="row">
        <button type="submit" className="primary" disabled={busy || !draft.name || !draft.url}>
          添加
        </button>
        <button type="button" onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  );
}
