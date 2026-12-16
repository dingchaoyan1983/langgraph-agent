import { ArrowUp, Paperclip, Square, X } from "lucide-react";
import { useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "../core/attachments.ts";
import type { Shortcut } from "../core/host.ts";
import type { OutgoingAttachment } from "../core/types.ts";

export function Composer({
  running,
  onSend,
  onStop,
  onCompact,
  canCompact,
  compacting,
  shortcuts = [],
}: {
  running: boolean;
  /** Resolves to `false` when the message was not taken (the engine refused it, or the host page could not build it), so it is kept for another try. */
  onSend: (text: string, files: OutgoingAttachment[], shortcut?: string) => Promise<boolean>;
  onStop: () => void;
  onCompact: () => void;
  canCompact: boolean;
  compacting: boolean;
  /** What the host page registered. At most one is picked at a time, and it goes with the next message. */
  shortcuts?: Shortcut[];
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<OutgoingAttachment[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  // A shortcut the page no longer offers (it was left) is as good as none.
  const current = shortcuts.find((s) => s.id === picked);
  const shortcut = current?.id ?? null;
  // The shortcut's rule for a request: true must be written, false may not be, otherwise it is up to the user.
  const rule = current?.needsPrompt;
  const typed = rule === false ? "" : text.trim();
  const blocked = (!typed && files.length === 0 && !shortcut) || (rule === true && !typed);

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
    if (blocked || running || compacting) return;
    const sent = { text: typed, files, shortcut };
    if (rule !== false) setText("");
    setFiles([]);
    if (await onSend(sent.text, sent.files, sent.shortcut ?? undefined)) setPicked(null);
    else {
      if (rule !== false) setText(sent.text);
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
      {shortcuts.length > 0 && (
        <div className="shortcuts">
          {shortcuts.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`shortcut${shortcut === s.id ? " on" : ""}`}
              aria-pressed={shortcut === s.id}
              disabled={running || compacting}
              onClick={() => setPicked(shortcut === s.id ? null : s.id)}
            >
              {s.label}
            </button>
          ))}
        </div>
      )}
      {files.length > 0 && (
        <div className="chips">
          {files.map((f, i) => (
            <span key={i} className="chip">
              <Paperclip size={14} aria-hidden /> <span className="composer-filename">{f.name}</span> <small>{formatSize(Math.floor((f.data.length * 3) / 4))}</small>
              <button type="button" aria-label={`移除 ${f.name}`} onClick={() => setFiles((list) => list.filter((_, j) => j !== i))}>
                <X size={14} aria-hidden />
              </button>
            </span>
          ))}
        </div>
      )}
      <textarea
        aria-label="消息"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={key}
        rows={2}
        placeholder={
          rule === false
            ? "这个快捷方式不需要补充要求"
            : rule === true
              ? "必填：请写下你的要求，Enter 发送"
              : shortcut
                ? "补充要求（可留空），Enter 发送"
                : "输入消息，Enter 发送，Shift+Enter 换行"
        }
        disabled={running || compacting || rule === false}
      />
      <div className="composer-bar">
        <input ref={picker} type="file" multiple hidden accept={ACCEPT} onChange={pick} aria-label="添加附件" />
        <button type="button" className="composer-button" aria-label="添加附件" title="添加附件" onClick={() => picker.current?.click()} disabled={running}>
          <Paperclip size={18} aria-hidden />
        </button>
        <button type="button" onClick={onCompact} disabled={!canCompact || running || compacting} title="把此前的对话压成摘要，模型之后只读摘要和新消息">
          {compacting ? "压缩中…" : "压缩"}
        </button>
        {running ? (
          <button type="button" className="composer-button danger" aria-label="停止" title="停止生成" onClick={onStop}>
            <Square size={15} fill="currentColor" aria-hidden />
          </button>
        ) : (
          <button type="button" className="composer-button primary" aria-label="发送" title="发送" onClick={send} disabled={blocked}>
            <ArrowUp size={20} aria-hidden />
          </button>
        )}
      </div>
    </div>
  );
}
