import { useState } from "react";
import type { ActionDecl } from "../core/host.ts";

type Outcome = "idle" | "applying" | "applied" | "declined" | "failed";

const textOf = (value: unknown): string => (typeof value === "string" ? value : value === undefined ? "" : JSON.stringify(value, null, 2));

/** A proposal the host page can apply: what the Agent proposed, and a button that hands it to the page, which asks the user before it changes anything. */
export function ApplyCard({ decl, args, onApply }: { decl: ActionDecl; args: Record<string, unknown>; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> }) {
  const [outcome, setOutcome] = useState<Outcome>("idle");
  const [error, setError] = useState("");
  const summary = decl.preview?.summary ? textOf(args[decl.preview.summary]) : "";
  const body = textOf(decl.preview?.body ? args[decl.preview.body] : args);

  const apply = async () => {
    setOutcome("applying");
    setError("");
    try {
      setOutcome((await onApply(decl.method, args)) ? "applied" : "declined");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setOutcome("failed");
    }
  };

  return (
    <div className="apply-card">
      {summary && <p>{summary}</p>}
      <pre className="apply-body">{body}</pre>
      <div className="apply-bar">
        <button type="button" className="primary" onClick={apply} disabled={outcome === "applying"}>
          {outcome === "applying" ? "等待页面确认…" : decl.label}
        </button>
        {outcome === "applied" && <span className="status done">已应用</span>}
        {outcome === "declined" && <span className="muted">未应用</span>}
        {outcome === "failed" && <span className="status error">失败：{error}</span>}
      </div>
    </div>
  );
}
