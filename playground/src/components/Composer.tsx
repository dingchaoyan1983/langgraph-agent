import { useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "../core/attachments.ts";
import type { OutgoingAttachment } from "../core/types.ts";

export function Composer({
  running,
  onSend,
  onStop,
}: {
  running: boolean;
  /** Resolves to `false` when the engine would not take the message, so it is kept for another try. */
  onSend: (text: string, files: OutgoingAttachment[]) => Promise<boolean>;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<OutgoingAttachment[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  const pick = async (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (files.length + chosen.length > LIMITS.maxCount) return setProblem(`每条消息最多 ${LIMITS.maxCount} 个附件`);
    const bad = chosen.map(checkFile).find(Boolean);
    if (bad) return setProblem(bad);
    setProblem(null);
    const read = await Promise.all(chosen.map(readFile));
    setFiles((list) => [...list, ...read]);
  };

  const send = async () => {
    const body = text.trim();
    if ((!body && files.length === 0) || running) return;
    const sent = { text: body, files };
    setText("");
    setFiles([]);
    if (!(await onSend(sent.text, sent.files))) {
      setText(sent.text);
      setFiles(sent.files);
    }
  };

  const key = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send();
    }
  };

  return (
    <div className="composer">
      {problem && <p role="alert">{problem}</p>}
      {files.length > 0 && (
        <div className="chips">
          {files.map((f, i) => (
            <span key={i} className="chip">
              📎 {f.name} <small>{formatSize(Math.floor((f.data.length * 3) / 4))}</small>{" "}
              <button type="button" aria-label={`移除 ${f.name}`} onClick={() => setFiles((list) => list.filter((_, j) => j !== i))}>
                ✕
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="row">
        <input ref={picker} type="file" multiple hidden accept={ACCEPT} onChange={pick} aria-label="添加附件" />
        <button type="button" onClick={() => picker.current?.click()} disabled={running}>
          📎
        </button>
        <textarea value={text} onChange={(e) => setText(e.target.value)} onKeyDown={key} rows={2} placeholder="输入消息，Enter 发送，Shift+Enter 换行" disabled={running} />
        {running ? (
          <button type="button" className="danger" onClick={onStop}>
            停止
          </button>
        ) : (
          <button type="button" className="primary" onClick={send} disabled={!text.trim() && files.length === 0}>
            发送
          </button>
        )}
      </div>
    </div>
  );
}
