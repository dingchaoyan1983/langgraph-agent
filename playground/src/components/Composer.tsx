import { ArrowUp, LoaderCircle, Mic, Paperclip, Square, X } from "lucide-react";
import { useEffect, useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "../core/attachments.ts";
import type { Shortcut } from "../core/host.ts";
import type { OutgoingAttachment } from "../core/types.ts";
import { MAX_SECONDS, heard, type Recording, type Voice } from "../core/voice.ts";

export function Composer({
  running,
  onSend,
  onStop,
  onCompact,
  canCompact,
  compacting,
  shortcuts = [],
  voice,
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
  /** What the page can do with a microphone; without it there is no voice input. */
  voice?: Voice;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<OutgoingAttachment[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [phase, setPhase] = useState<"idle" | "starting" | "recording" | "transcribing">("idle");
  const recording = useRef<Recording | null>(null);
  const limit = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  /** Counts the times what was under way was given up, so a recording or a transcription that comes back late is not written. */
  const epoch = useRef(0);
  const box = useRef<HTMLTextAreaElement>(null);
  // A shortcut the page no longer offers (it was left) is as good as none.
  const current = shortcuts.find((s) => s.id === picked);
  const shortcut = current?.id ?? null;
  // The shortcut's rule for a request: true must be written, false may not be, otherwise it is up to the user.
  const rule = current?.needsPrompt;
  const typed = rule === false ? "" : text.trim();
  const blocked = (!typed && files.length === 0 && !shortcut) || (rule === true && !typed);
  const off = running || compacting || rule === false;
  const micLabel = phase === "recording" ? "停止录音" : phase === "transcribing" ? "转写中" : "语音输入";

  const drop = () => {
    epoch.current++;
    clearTimeout(limit.current);
    recording.current?.cancel();
    recording.current = null;
    setPhase("idle");
  };
  useEffect(() => {
    if (off) drop();
  }, [off]);
  useEffect(() => drop, []);

  const finish = async () => {
    clearTimeout(limit.current);
    const taken = recording.current;
    if (!taken || !voice) return;
    recording.current = null;
    const mine = epoch.current;
    setPhase("transcribing");
    try {
      const clip = await taken.stop();
      if (mine !== epoch.current) return;
      if (!heard(clip)) return setProblem("没听到声音，请重试");
      const said = (await voice.transcribe(clip.wav)).trim();
      if (mine !== epoch.current) return;
      if (!said) return setProblem("没识别到内容");
      setText((t) => (t && !/\s$/.test(t) ? `${t} ` : t) + said);
      box.current?.focus();
    } catch (err) {
      if (mine === epoch.current) setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      if (mine === epoch.current) setPhase("idle");
    }
  };

  const toggle = async () => {
    if (!voice) return;
    if (phase === "recording") return finish();
    if (phase !== "idle" || off) return;
    setProblem(null);
    setPhase("starting");
    const mine = epoch.current;
    let started: Recording;
    try {
      started = await voice.start();
    } catch {
      if (mine === epoch.current) {
        setPhase("idle");
        setProblem("无法使用麦克风，请检查浏览器权限");
      }
      return;
    }
    if (mine !== epoch.current) return started.cancel();
    recording.current = started;
    setPhase("recording");
    limit.current = setTimeout(() => void finish(), MAX_SECONDS * 1000);
  };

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
    if (blocked || running || compacting || phase !== "idle") return;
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
        ref={box}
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
        disabled={off}
      />
      <div className="composer-bar">
        <div className="composer-tools">
          <input ref={picker} type="file" multiple hidden accept={ACCEPT} onChange={pick} aria-label="添加附件" />
          <button type="button" className="composer-button" aria-label="添加附件" title="添加附件" onClick={() => picker.current?.click()} disabled={running}>
            <Paperclip size={18} aria-hidden />
          </button>
          {voice && (
            <button
              type="button"
              className={`composer-button${phase === "recording" ? " recording" : ""}`}
              aria-label={micLabel}
              title={micLabel}
              onClick={() => void toggle()}
              disabled={phase === "recording" ? false : off || phase !== "idle"}
            >
              {phase === "transcribing" ? <LoaderCircle size={18} className="spin" aria-hidden /> : <Mic size={18} aria-hidden />}
            </button>
          )}
        </div>
        <button type="button" onClick={onCompact} disabled={!canCompact || running || compacting} title="把此前的对话压成摘要，模型之后只读摘要和新消息">
          {compacting ? "压缩中…" : "压缩"}
        </button>
        {running ? (
          <button type="button" className="composer-button danger" aria-label="停止" title="停止生成" onClick={onStop}>
            <Square size={15} fill="currentColor" aria-hidden />
          </button>
        ) : (
          <button type="button" className="composer-button primary" aria-label="发送" title="发送" onClick={send} disabled={blocked || phase !== "idle"}>
            <ArrowUp size={20} aria-hidden />
          </button>
        )}
      </div>
    </div>
  );
}
