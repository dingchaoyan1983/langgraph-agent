import { useChat } from "@ai-sdk/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { HttpError } from "../core/api.ts";
import { mimeOf } from "../core/attachments.ts";
import type { Opened } from "../core/chat.ts";
import { NO_HOST, reviewFor, type Host } from "../core/host.ts";
import { addWork, canCompact, toTurns, type View, type Work } from "../core/transcript.ts";
import type { chatLink } from "../core/transport.ts";
import type { History, OutgoingAttachment } from "../core/types.ts";
import type { Voice } from "../core/voice.ts";
import { Composer } from "./Composer.tsx";
import { Transcript, type Actions } from "./Transcript.tsx";

const NEAR_BOTTOM_PX = 60;
/** How often a streaming reply is repainted: a token per frame would repaint the whole page that often. */
const STREAM_THROTTLE_MS = 80;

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
  /** The host page that opened this window, when there is one. */
  host?: Host;
  /** What the page can do with a microphone, for the Composer. */
  voice?: Voice;
};

/** One open Session: `useChat` holds its messages and talks to the engine, and this shows them. It is made anew for every Session opened. */
export function Conversation({ session, title, link, onStop, onRunning, onRunEnded, loadInterrupted, onCompact, onAuthorize, host = NO_HOST, voice }: Props) {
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
  const queued = useRef<{ type: string; data: any }[]>([]);
  const flushTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  /** Applies the Subagent frames that have waited, in the order they came. */
  const flushWork = () => {
    clearTimeout(flushTimer.current);
    flushTimer.current = undefined;
    const parts = queued.current;
    queued.current = [];
    if (parts.length) setWork((w) => parts.reduce(addWork, w));
  };
  useEffect(() => () => clearTimeout(flushTimer.current), []);

  const { messages, status, sendMessage, addToolOutput, setMessages } = useChat({
    id: session.id,
    messages: session.history.messages,
    transport: link.transport,
    // A Run that is going in the Session: its stream comes again from its start, and replaces what the stored half of it showed.
    resume: session.running,
    throttle: STREAM_THROTTLE_MS,
    sendAutomaticallyWhen: link.shouldSend,
    onData: (part: any) => {
      if (part.type.startsWith("data-subagent-")) {
        queued.current.push(part);
        flushTimer.current ??= setTimeout(flushWork, STREAM_THROTTLE_MS);
        // A Run that is followed from its start says the Subagent's start again: its work starts over too.
      } else if (part.type === "data-subagent" && part.data.status === "running" && part.data.toolCount === 0) {
        flushWork();
        setWork(({ [part.data.subtaskId]: _gone, ...rest }) => rest);
      } else if (part.type === "data-mcp-needs-auth") setNeedsAuth((list) => (list.includes(part.data.server) ? list : [...list, part.data.server]));
    },
    onFinish: ({ isError, finishReason }) => {
      flushWork();
      // A Run that ends without a reason was stopped; one that failed has said so already.
      if (!isError) setOutcome(finishReason ? {} : { end: "interrupted" });
      onRunEnded();
      if (isError || !finishReason) loadInterrupted().then(setResumable, () => {});
      else setResumable(false);
    },
    onError: (err) => {
      flushWork();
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
    if (!el || !following.current) return;
    // Once per frame: reading `scrollHeight` forces a layout, and a commit can come more often than a frame.
    const frame = requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [turns]);

  const begin = () => {
    queued.current = [];
    clearTimeout(flushTimer.current);
    flushTimer.current = undefined;
    setNotice(null);
    setOutcome({});
    setResumable(false);
    setWork({});
    setNeedsAuth([]);
  };

  const send = async (text: string, files: OutgoingAttachment[], shortcut?: string): Promise<boolean> => {
    let body = text;
    if (shortcut) {
      // The page builds the message: the shortcut's instruction, what the user asked for, and the page's own data. The chat does not look inside it.
      try {
        const reply = (await host.call("shortcut.resolve", { id: shortcut, prompt: text }, 5000)) as { text?: unknown } | undefined;
        if (typeof reply?.text !== "string" || !reply.text.trim()) throw new Error("宿主页面没有返回要发送的消息");
        body = reply.text;
      } catch (err) {
        setNotice(err instanceof Error ? err.message : String(err));
        return false;
      }
    }
    following.current = true;
    begin();
    sending.current = true;
    refused.current = false;
    const attached = files.map((f) => ({ type: "file" as const, mediaType: mimeOf(f.name), filename: f.name, url: `data:${mimeOf(f.name)};base64,${f.data}` }));
    await sendMessage({ parts: [...(body ? [{ type: "text" as const, text: body }] : []), ...attached] });
    sending.current = false;
    return !refused.current;
  };

  const resume = () => {
    begin();
    void sendMessage(undefined, { body: { action: "resume" } });
  };

  // The handlers reach for what is current when they are called, so `actions` only changes with the Session and with whether a Run is going.
  const latest = useRef({ begin, addToolOutput, onAuthorize, host });
  latest.current = { begin, addToolOutput, onAuthorize, host };
  const actions = useMemo<Actions>(
    () => ({
      sessionId: session.id,
      busy: running,
      onReply: (callId, answer) => {
        latest.current.begin();
        void latest.current.addToolOutput({ tool: "AskForm", toolCallId: callId, output: answer });
      },
      onCancel: (callId) => {
        latest.current.begin();
        void latest.current.addToolOutput({ tool: "AskForm", toolCallId: callId, state: "output-error", errorText: "" });
      },
      onAuthorize: (server) => latest.current.onAuthorize(server),
      reviewFor: (type) => reviewFor(host.manifest, type),
      onApply: async (method, input) => ((await latest.current.host.call(method, input)) as { applied?: boolean } | undefined)?.applied === true,
    }),
    [session.id, running, host.manifest],
  );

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
        <Transcript turns={turns} running={running} actions={actions} />
      </section>
      {notice && (
        <p role="alert" className="banner">
          {notice} <button type="button" onClick={() => setNotice(null)}>关闭</button>
        </p>
      )}
      <Composer running={running} onSend={send} onStop={() => void onStop()} onCompact={() => void compact()} canCompact={canCompact(messages) && !resumable} compacting={compacting} shortcuts={host.manifest.shortcuts} voice={voice} />
    </>
  );
}
