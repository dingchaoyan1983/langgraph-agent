import { useCallback, useEffect, useState } from "react";
import { HttpError } from "../core/api.ts";
import { formatSize, isActive, statusText } from "../core/knowledge.ts";
import type { KnowledgeDocument } from "../core/types.ts";

export type KnowledgeApi = {
  knowledgeList(): Promise<KnowledgeDocument[]>;
  knowledgeUpload(file: File, onProgress: (fraction: number) => void): Promise<KnowledgeDocument>;
  knowledgeRetry(id: string): Promise<KnowledgeDocument>;
  knowledgeRemove(id: string): Promise<void>;
};

const POLL_MS = 2000;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

export function KnowledgePanel({ api, pollMs = POLL_MS }: { api: KnowledgeApi; pollMs?: number }) {
  const [docs, setDocs] = useState<KnowledgeDocument[] | null>(null);
  const [disabled, setDisabled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [uploads, setUploads] = useState<Record<string, number>>({});
  const [listFailed, setListFailed] = useState(false);
  const active = docs?.some(isActive) ?? false;

  const refresh = useCallback(async () => {
    try {
      setDocs(await api.knowledgeList());
      setListFailed(false);
    } catch (err) {
      if (err instanceof HttpError && err.status === 503) setDisabled(true);
      else {
        setError(message(err));
        setListFailed(true);
      }
    }
  }, [api]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!active || listFailed) return;
    const timer = setInterval(() => void refresh(), pollMs);
    return () => clearInterval(timer);
  }, [active, listFailed, pollMs, refresh]);

  const upload = async (files: File[]) => {
    for (const file of files) {
      setUploads((now) => ({ ...now, [file.name]: 0 }));
      try {
        await api.knowledgeUpload(file, (fraction) => setUploads((now) => ({ ...now, [file.name]: fraction })));
      } catch (err) {
        setError(`${file.name}：${message(err)}`);
      } finally {
        setUploads((now) => Object.fromEntries(Object.entries(now).filter(([name]) => name !== file.name)));
      }
      await refresh();
    }
  };

  const act = async (run: () => Promise<unknown>) => {
    try {
      await run();
    } catch (err) {
      setError(message(err));
    }
    await refresh();
  };

  if (disabled) return <p className="muted">知识库未启用（服务端没有配置 LG_EMBED_MODEL 或 Bedrock 知识库）。</p>;

  return (
    <>
      <label className="upload">
        <span className="muted">上传 txt、md、pdf、docx</span>
        <input
          type="file"
          multiple
          accept=".txt,.md,.pdf,.docx"
          aria-label="上传文档"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            void upload(files);
          }}
        />
      </label>
      {Object.entries(uploads).map(([name, fraction]) => (
        <div key={name} className="row">
          <small className="grow">{name}</small>
          <progress aria-label={`上传 ${name}`} value={fraction} max={1} />
        </div>
      ))}
      {error && (
        <p role="alert" className="banner">
          {error} <button type="button" onClick={() => setError(null)}>关闭</button>
        </p>
      )}
      {docs && docs.length === 0 && Object.keys(uploads).length === 0 && <p className="muted">还没有文档。</p>}
      <ul className="mcp knowledge">
        {docs?.map((d) => (
          <li key={d.id} className={d.status}>
            <div className="row">
              <i className="dot" aria-hidden />
              <strong className="grow">{d.name}</strong>
              {d.status === "failed" && (
                <button type="button" aria-label={`重试 ${d.name}`} onClick={() => void act(() => api.knowledgeRetry(d.id))}>
                  重试
                </button>
              )}
              <button
                type="button"
                aria-label={`删除 ${d.name}`}
                onClick={() => window.confirm(`删除文档「${d.name}」？它的内容也会从检索里去掉。`) && void act(() => api.knowledgeRemove(d.id))}
              >
                删除
              </button>
            </div>
            <small className="muted">
              {formatSize(d.size)} · {statusText(d)}
            </small>
            {d.status === "indexing" && d.stage === "embedding" && d.progress.total > 0 && (
              <progress aria-label={`入库 ${d.name}`} value={d.progress.done} max={d.progress.total} />
            )}
          </li>
        ))}
      </ul>
    </>
  );
}
