import type { SessionInfo } from "../core/types.ts";

export function SessionList({
  sessions,
  current,
  hasMore,
  live,
  onOpen,
  onDelete,
  onMore,
}: {
  sessions: SessionInfo[];
  current: string | null;
  hasMore: boolean;
  /** The session a Run is streaming into here: its row turns before the list has been fetched again. */
  live: string | null;
  onOpen: (id: string) => void;
  onDelete: (session: SessionInfo) => void;
  onMore: () => void;
}) {
  return (
    <ul className="sessions" aria-label="会话列表">
      {sessions.map((s) => (
        <li key={s.id} className={s.id === current ? "current" : undefined}>
          <button type="button" className="session" onClick={() => onOpen(s.id)} aria-current={s.id === current ? "true" : undefined}>
            <span className="title">
              {(s.running || s.id === live) && <i className="spinner" aria-label="运行中" />}
              {s.title || "未命名"}
            </span>
            <small className="muted">{new Date(s.updated_at).toLocaleString()}</small>
          </button>
          <button type="button" className="delete" onClick={() => onDelete(s)} aria-label={`删除会话 ${s.title || "未命名"}`}>
            ✕
          </button>
        </li>
      ))}
      {sessions.length === 0 && <li className="muted empty">还没有会话，发一条消息就会创建。</li>}
      {hasMore && (
        <li>
          <button type="button" onClick={onMore}>
            加载更多
          </button>
        </li>
      )}
    </ul>
  );
}
