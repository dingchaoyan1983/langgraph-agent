import { useEffect, useState } from "react";
import { api } from "../useChat.ts";
import { formatSize, localAttachment } from "../core/attachments.ts";
import type { AttachmentRef } from "../core/types.ts";

type Body = { kind: "image"; src: string } | { kind: "text"; text: string; truncated: boolean } | { kind: "error"; message: string };

/** The files that came with a message. They are fetched, not linked: the request has to say who is asking. */
export function AttachmentChips({ sessionId, files }: { sessionId: string; files: AttachmentRef[] }) {
  const [open, setOpen] = useState<AttachmentRef | null>(null);
  return (
    <div className="chips">
      {files.map((f, i) =>
        f.id || f.data ? (
          <button key={f.id || i} type="button" className="chip" onClick={() => setOpen(f)}>
            📎 {f.name} <small>{formatSize(f.size)}</small>
          </button>
        ) : (
          <span key={i} className="chip">
            📎 {f.name}
          </span>
        ),
      )}
      {open && <Preview sessionId={sessionId} file={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

const fetchFile = (sessionId: string, file: AttachmentRef, preview: boolean) =>
  file.data ? Promise.resolve(localAttachment(file, preview)) : api.attachment(sessionId, file.id, { preview });

function Preview({ sessionId, file, onClose }: { sessionId: string; file: AttachmentRef; onClose: () => void }) {
  const [body, setBody] = useState<Body | null>(null);

  useEffect(() => {
    let url: string | undefined;
    let gone = false;
    fetchFile(sessionId, file, true)
      .then(async (got) => {
        if (gone) return;
        if (got.contentType.startsWith("image/")) setBody({ kind: "image", src: (url = URL.createObjectURL(got.blob)) });
        else setBody({ kind: "text", text: await got.blob.text(), truncated: got.truncated });
      })
      .catch((err: unknown) => !gone && setBody({ kind: "error", message: err instanceof Error ? err.message : String(err) }));
    return () => {
      gone = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [sessionId, file]);

  const download = async () => {
    const got = await fetchFile(sessionId, file, false);
    const url = URL.createObjectURL(got.blob);
    const link = Object.assign(document.createElement("a"), { href: url, download: file.name });
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="modal" role="dialog" aria-label={file.name}>
      <div className="modal-body">
        <div className="row">
          <strong>{file.name}</strong>
          <span className="grow" />
          <button type="button" onClick={download}>
            下载
          </button>
          <button type="button" onClick={onClose}>
            关闭
          </button>
        </div>
        {body === null && <p>加载中…</p>}
        {body?.kind === "image" && <img src={body.src} alt={file.name} />}
        {body?.kind === "text" && (
          <>
            <pre>{body.text}</pre>
            {body.truncated && <p className="muted">只显示了前 100 KB，完整内容请下载。</p>}
          </>
        )}
        {body?.kind === "error" && <p role="alert">{body.message}</p>}
      </div>
    </div>
  );
}
