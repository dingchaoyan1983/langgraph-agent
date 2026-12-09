import { useChat } from "@ai-sdk/react";
import { useEffect, useRef, useState } from "react";
import { HttpError } from "../core/api.ts";
import { mimeOf } from "../core/attachments.ts";
import type { Opened } from "../core/chat.ts";
import { addWork, canCompact, toTurns, type View, type Work } from "../core/transcript.ts";
import type { chatLink } from "../core/transport.ts";
import type { History, OutgoingAttachment } from "../core/types.ts";
import { Composer } from "./Composer.tsx";
import { Transcript } from "./Transcript.tsx";

const NEAR_BOTTOM_PX = 60;

type Props = {
  session: Opened;
  title: string;
  link: ReturnType<typeof chatLink>;
  /** Stops the Run on the engine: the chat's own `stop` would only leave it going. */
  onStop: () => Promise<void>;
  /** Told whether a Run is streaming, for the list of sessions. */
  onRunning: (running: boolean) => void;
  /** Told when a Run is over, whatever way it ended. */
  onRunEnded: () => void;
  /** Whether the engine holds calls a cut-off Run left without a result, which `resume` can finish. */
  loadInterrupted: () => Promise<boolean>;
  /** Compresses the Session on the engine and gives back what it now stores. */
  onCompact: () => Promise<History>;
  onAuthorize: (server: string) => void;
};

/** One open Session: `useChat` holds its messages and talks to the engine, and this shows them. It is made anew for every Session opened. */
export function Conversation({ session, title, link, onStop, onRunning, onRunEnded, loadInterrupted, onCompact, onAuthorize }: Props) {
  const [work, setWork] = useState<Work>({});
  const [needsAuth, setNeedsAuth] = useState<string[]>([]);
  const [outcome, setOutcome] = useState<Pick<View, "end" | "error">>(session.history.interrupted ? { end: "interrupted" } : {});
  const [resumable, setResumable] = useState(session.history.interrupted);
  const [notice, setNotice] = useState<string | null>(null);
  const [compacting, setCompacting] = useState(false);
  const sending = useRef(false);
  const refused = useRef(false);
  const transcript = useRef<HTMLElement>(null);
  const following = useRef(true);

  const { messages, status, sendMessage, addToolOutput, setMessages } = useChat({
    id: session.id,
    messages: session.history.messages,
    transport: link.transport,
    // A Run that is going in the Session: its stream comes again from its start, and replaces what the stored half of it showed.
    resume: session.running,
    sendAutomaticallyWhen: link.shouldSend,
    onData: (part: any) => {
      if (part.type.startsWith("data-subagent-")) setWork((w) => addWork(w, part));
      // A Run that is followed from its start says the Subagent's start again: its work starts over too.
      else if (part.type === "data-subagent" && part.data.status === "running" && part.data.toolCount === 0) setWork(({ [part.data.subtaskId]: _gone, ...rest }) => rest);
      else if (part.type === "data-mcp-needs-auth") setNeedsAuth((list) => (list.includes(part.data.server) ? list : [...list, part.data.server]));
    },
    onFinish: ({ isError, finishReason }) => {
      // A Run that ends without a reason was stopped; one that failed has said so already.
      if (!isError) setOutcome(finishReason ? {} : { end: "interrupted" });
      onRunEnded();
      if (isError || !finishReason) loadInterrupted().then(setResumable, () => {});
      else setResumable(false);
    },
    onError: (err) => {
      if (err instanceof HttpError) {
        // The engine would not take it: what was sent is taken back, and an answer that was refused leaves its question open.
        refused.current = sending.current;
        setNotice(err.message);
        setMessages((all) => {
          const reopened = link.reopenAnswer(all);
          if (reopened !== all) return reopened;
          return sending.current && all.at(-1)?.role === "user" ? all.slice(0, -1) : all;
        });
      } else setOutcome({ end: "error", error: err.message });
    },
  });

  const running = status === "submitted" || status === "streaming";
  useEffect(() => {
    onRunning(running);
    return () => onRunning(false);
  }, [running]);

  const turns = toTurns(messages, { ...outcome, work, needsAuth });
  useEffect(() => {
    const el = transcript.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [turns]);

  const begin = () => {
    setNotice(null);
    setOutcome({});
    setResumable(false);
    setWork({});
    setNeedsAuth([]);
  };

  const send = async (text: string, files: OutgoingAttachment[]): Promise<boolean> => {
    following.current = true;
    begin();
    sending.current = true;
    refused.current = false;
    const attached = files.map((f) => ({ type: "file" as const, mediaType: mimeOf(f.name), filename: f.name, url: `data:${mimeOf(f.name)};base64,${f.data}` }));
    await sendMessage({ parts: [...(text ? [{ type: "text" as const, text }] : []), ...attached] });
    sending.current = false;
    return !refused.current;
  };

  const resume = () => {
    begin();
    void sendMessage(undefined, { body: { action: "resume" } });
  };

  const compact = async () => {
    setNotice(null);
    setCompacting(true);
    try {
      setMessages((await onCompact()).messages);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setCompacting(false);
    }
  };

  return (
    <>
      <header>
        <h2>{title}</h2>
        <span className="grow" />
        {resumable && !running && (
          <span className="notice">
            上一次的 Run 被打断了。
            <button type="button" onClick={resume}>
              继续
            </button>
            <small className="muted">（直接发新消息会放弃它）</small>
          </span>
        )}
      </header>
      <section
        className="transcript"
        ref={transcript}
        onScroll={(e) => {
          const el = e.currentTarget;
          following.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
        }}
      >
        <Transcript
          turns={turns}
          running={running}
          actions={{
            sessionId: session.id,
            busy: running,
            onReply: (callId, answer) => {
              begin();
              void addToolOutput({ tool: "AskForm", toolCallId: callId, output: answer });
            },
            onCancel: (callId) => {
              begin();
              void addToolOutput({ tool: "AskForm", toolCallId: callId, state: "output-error", errorText: "" });
            },
            onAuthorize,
          }}
        />
      </section>
      {notice && (
        <p role="alert" className="banner">
          {notice} <button type="button" onClick={() => setNotice(null)}>关闭</button>
        </p>
      )}
      <Composer running={running} onSend={send} onStop={() => void onStop()} onCompact={() => void compact()} canCompact={canCompact(messages) && !resumable} compacting={compacting} />
    </>
  );
}
