import { useState } from "react";
import type { Review } from "../core/host.ts";

type Outcome = "idle" | "applying" | "applied" | "declined" | "failed";

/** A proposal for the user to review: its content type and content, and an Apply button when the host page said it takes this content type. The page asks the user before it changes anything. */
export function ReviewCard({ contentType, content, review, onApply }: { contentType: string; content: string; review?: Review; onApply: (method: string, input: Record<string, unknown>) => Promise<boolean> }) {
  const [outcome, setOutcome] = useState<Outcome>("idle");
  const [error, setError] = useState("");

  const apply = async () => {
    if (!review) return;
    setOutcome("applying");
    setError("");
    try {
      setOutcome((await onApply(review.method, { content_type: contentType, content })) ? "applied" : "declined");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setOutcome("failed");
    }
  };

  return (
    <div className="apply-card">
      <p className="muted">
        <code>{contentType}</code>
      </p>
      <pre className="apply-body">{content}</pre>
      {review?.contentTypes.includes(contentType) && (
        <div className="apply-bar">
          <button type="button" className="primary" onClick={apply} disabled={outcome === "applying"}>
            {outcome === "applying" ? "等待页面确认…" : review.label}
          </button>
          {outcome === "applied" && <span className="status done">已应用</span>}
          {outcome === "declined" && <span className="muted">未应用</span>}
          {outcome === "failed" && <span className="status error">失败：{error}</span>}
        </div>
      )}
    </div>
  );
}
