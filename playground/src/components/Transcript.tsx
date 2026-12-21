import { BrainCircuit, ChevronRight } from "lucide-react";
import { memo, useMemo, useState } from "react";
import { Streamdown } from "streamdown";
import "streamdown/styles.css";
import { REVIEW_TOOL, type Review } from "../core/host.ts";
import { errorText, type AssistantTurn, type Block, type Task, type ToolCall, type Turn } from "../core/transcript.ts";
import { ReviewCard } from "./ReviewCard.tsx";
import { AttachmentChips } from "./Attachments.tsx";
import { FormCard } from "./FormCard.tsx";
import { KindBadge } from "./KindBadge.tsx";

const CLIP = 2000;
const short = (value: unknown) => {
  const text = JSON.stringify(value) ?? "";
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
};

/** Long text is drawn from its start only, until the user asks for the rest: a megabyte of it would stall the page. */
function Clipped({ text, as: Tag = "pre", className }: { text: string; as?: "pre" | "div"; className?: string }) {
  const [all, setAll] = useState(false);
  if (all || text.length <= CLIP) return <Tag className={className}>{text}</Tag>;
  return (
    <>
      <Tag className={className}>{text.slice(0, CLIP)}…</Tag>
      <button type="button" onClick={() => setAll(true)}>
        显示全部（共 {text.length} 个字符）
      </button>
    </>
  );
}

/** Whether a `<details>` is open: what the user chose, or else what it is by default. Choosing the default again hands the say back. */
function useOpen(initial: boolean) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  return [chosen ?? initial, (el: HTMLDetailsElement) => setChosen(el.open === initial ? null : el.open)] as const;
}

const STATUS = { running: "运行中", waiting: "等待回答", answered: "已回答", cancelled: "已取消", done: "完成", error: "失败", stopped: "已停止" } as const;

const TASK_STATUS = { running: "running", stopped: "stopped", failed: "error", finished: "done" } as const;

/** What to say about a call: a question says what became of it, which a bare "done" or "failed" would not. */
function label(call: ToolCall): keyof typeof STATUS {
  const form = call.form?.state;
  if (form === "pending") return "waiting";
  if (form === "cancelled") return "cancelled";
  if (form === "answered" && call.status !== "error") return "answered";
  return call.status;
}

function Status({ status }: { status: keyof typeof STATUS }) {
  return (
    <span className={`status ${status}`}>
      {status === "running" && <i className="spinner" aria-hidden />}
      {STATUS[status]}
    </span>
  );
}

export type Actions = {
  sessionId: string;
  busy: boolean;
  onReply: (callId: string, answer: Record<string, unknown>) => void;
  onCancel: (callId: string) => void;
  onAuthorize: (server: string) => void;
  /** The Apply review of the host page's shortcut that takes this content type, if there is one. */
  reviewFor: (contentType: string) => Review | undefined;
  onApply: (method: string, input: Record<string, unknown>) => Promise<boolean>;
};

/** A Subagent's work: how far it got, and what it said and called as the Run's stream brought it. Once the Run is over and the page reloaded, only the call's own result is left. */
function SubagentView({ task }: { task: Task }) {
  return (
    <div className="subagent">
      <div>
        <strong>{task.title}</strong> <Status status={TASK_STATUS[task.status]} />{" "}
        <small className="muted">
          已调用 {task.toolCount} 个工具{task.lastTool ? `，最近：${task.lastTool}` : ""}
        </small>
      </div>
      {task.blocks.map((block, i) => (
        <BlockView key={i} block={block} actions={null} />
      ))}
    </div>
  );
}

function ToolCard({ call, actions }: { call: ToolCall; actions: Actions | null }) {
  const asking = call.form?.state === "pending";
  const [open, toggled] = useOpen(asking || (call.kind === "subagent" && (call.status === "running" || call.task !== undefined)));
  const summary = useMemo(() => short(call.args), [call.args]);
  const showArgs = call.kind !== "subagent" && !call.form;
  const argsText = useMemo(() => (open && showArgs ? JSON.stringify(call.args, null, 2) : ""), [open, showArgs, call.args]);
  const { content_type: type, content } = call.args;
  const steps = call.name === "UpdatePlan" && Array.isArray(call.args.steps) ? (call.args.steps as { content: string; status: string }[]) : null;
  return (
    <>
      <details className={`call ${call.kind}`} open={open} onToggle={(e) => toggled(e.currentTarget)}>
        <summary>
          <ChevronRight className="trace-chevron" size={14} aria-hidden />
          <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="call-args muted">{summary}</small> <Status status={label(call)} />
        </summary>
        {call.form && actions && (
          <FormCard
            callId={call.id}
            fields={call.form.fields}
            state={call.form.state}
            disabled={actions.busy}
            onSubmit={(answer) => actions.onReply(call.id, answer)}
            onCancel={() => actions.onCancel(call.id)}
          />
        )}
        {open && (
          <>
            {call.task && <SubagentView task={call.task} />}
            {showArgs && <Clipped text={argsText} />}
            {call.result !== undefined && <Clipped text={call.result} className="result" />}
          </>
        )}
      </details>
      {steps && (
        <ul className="plan">
          {steps.map((s, i) => (
            <li key={i} data-status={s.status}>
              {s.status === "completed" ? "☑" : s.status === "in_progress" ? "▶" : "☐"} {s.content}
            </li>
          ))}
        </ul>
      )}
      {actions && call.name === REVIEW_TOOL && call.status === "done" && typeof type === "string" && typeof content === "string" && (
        <ReviewCard contentType={type} content={content} review={actions.reviewFor(type)} onApply={actions.onApply} />
      )}
    </>
  );
}

function ReasoningView({ block }: { block: Extract<Block, { type: "reasoning" }> }) {
  const [open, toggled] = useOpen(block.streaming);
  return (
    <details className="reasoning" open={open} onToggle={(e) => toggled(e.currentTarget)}>
      <summary>
        <ChevronRight className="trace-chevron" size={14} aria-hidden />
        <BrainCircuit size={15} aria-hidden />
        {block.streaming ? "思考中…" : "思考过程"}
      </summary>
      {open && (block.streaming ? <div className="text muted">{block.text}</div> : <Clipped as="div" className="text muted" text={block.text} />)}
    </details>
  );
}

function BlockView({ block, actions, live = false }: { block: Block; actions: Actions | null; live?: boolean }) {
  if (block.type === "tool") return <ToolCard call={block.call} actions={actions} />;
  if (block.type === "reasoning") return <ReasoningView block={block} />;
  if (block.blocked) return <div className="text"><span className="badge blocked-badge">已拦截</span>{" "}{block.text}</div>;
  return <Streamdown className="message-markdown" mode={live ? "streaming" : "static"} isAnimating={live} controls={false}>{block.text}</Streamdown>;
}

function AssistantView({ turn, live, actions }: { turn: AssistantTurn; live: boolean; actions: Actions }) {
  if (!turn.blocks.length && !turn.needsAuth.length && !turn.end && !live) return null;
  return (
    <div className="turn assistant">
      {turn.blocks.map((block, i) => (
        <BlockView key={i} block={block} actions={actions} live={live && i === turn.blocks.length - 1} />
      ))}
      {turn.needsAuth.map((server) => (
        <p key={server} className="notice">
          MCP 服务「{server}」需要授权，这次回答没有用到它的工具。{" "}
          <button type="button" onClick={() => actions.onAuthorize(server)}>
            去授权
          </button>
        </p>
      ))}
      {live && !turn.end && <i className="spinner" aria-label="正在生成" />}
      {turn.end === "interrupted" && <p className="muted">（已停止）</p>}
      {turn.end === "error" && <p role="alert">（{errorText(turn.error)}）</p>}
    </div>
  );
}

const TurnView = memo(function TurnView({ turn, live, actions }: { turn: Turn; live: boolean; actions: Actions }) {
  if (turn.type === "user") {
    return (
      <div className="turn user">
        {turn.text && <div className="text">{turn.text}</div>}
        {turn.attachments.length > 0 && <AttachmentChips sessionId={actions.sessionId} files={turn.attachments} />}
      </div>
    );
  }
  if (turn.type === "summary") {
    return (
      <details className="compacted">
        <summary>早前的对话已压缩</summary>
        <div className="text muted">{turn.text}</div>
      </details>
    );
  }
  return <AssistantView turn={turn} live={live} actions={actions} />;
});

export function Transcript({ turns, running, actions }: { turns: Turn[]; running: boolean; actions: Actions }) {
  return (
    <>
      {turns.map((turn, i) => (
        <TurnView key={i} turn={turn} live={running && i === turns.length - 1} actions={actions} />
      ))}
      {running && turns[turns.length - 1]?.type === "user" && (
        <div className="turn assistant">
          <i className="spinner" aria-label="正在生成" />
        </div>
      )}
    </>
  );
}
