import { BrainCircuit, ChevronRight } from "lucide-react";
import { Streamdown } from "streamdown";
import "streamdown/styles.css";
import { errorText, type AssistantTurn, type Block, type Task, type ToolCall, type Turn } from "../core/transcript.ts";
import { AttachmentChips } from "./Attachments.tsx";
import { FormCard } from "./FormCard.tsx";
import { KindBadge } from "./KindBadge.tsx";

const clip = (text: string, limit = 2000) => (text.length > limit ? `${text.slice(0, limit)}…（共 ${text.length} 个字符）` : text);
const short = (value: unknown) => {
  const text = JSON.stringify(value) ?? "";
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
};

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

type Actions = {
  sessionId: string;
  busy: boolean;
  onReply: (callId: string, answer: Record<string, unknown>) => void;
  onCancel: (callId: string) => void;
  onAuthorize: (server: string) => void;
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
  return (
    <details className={`call ${call.kind}`} open={asking || (call.kind === "subagent" && (call.status === "running" || call.task !== undefined))}>
      <summary>
        <ChevronRight className="trace-chevron" size={14} aria-hidden />
        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="call-args muted">{short(call.args)}</small> <Status status={label(call)} />
      </summary>
      {call.task && <SubagentView task={call.task} />}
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
      {call.kind !== "subagent" && !call.form && <pre>{JSON.stringify(call.args, null, 2)}</pre>}
      {call.result !== undefined && <pre className="result">{clip(call.result)}</pre>}
    </details>
  );
}

function BlockView({ block, actions, live = false }: { block: Block; actions: Actions | null; live?: boolean }) {
  if (block.type === "tool") return <ToolCard call={block.call} actions={actions} />;
  if (block.type === "reasoning") {
    return (
      <details className="reasoning" open={block.streaming}>
        <summary><ChevronRight className="trace-chevron" size={14} aria-hidden /><BrainCircuit size={15} aria-hidden />{block.streaming ? "思考中…" : "思考过程"}</summary>
        <div className="text muted">{block.text}</div>
      </details>
    );
  }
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

export function Transcript({ turns, running, actions }: { turns: Turn[]; running: boolean; actions: Actions }) {
  return (
    <>
      {turns.map((turn, i) =>
        turn.type === "user" ? (
          <div key={i} className="turn user">
            {turn.text && <div className="text">{turn.text}</div>}
            {turn.attachments.length > 0 && <AttachmentChips sessionId={actions.sessionId} files={turn.attachments} />}
          </div>
        ) : turn.type === "summary" ? (
          <details key={i} className="compacted">
            <summary>早前的对话已压缩</summary>
            <div className="text muted">{turn.text}</div>
          </details>
        ) : (
          <AssistantView key={i} turn={turn} live={running && i === turns.length - 1} actions={actions} />
        ),
      )}
      {running && turns[turns.length - 1]?.type === "user" && (
        <div className="turn assistant">
          <i className="spinner" aria-label="正在生成" />
        </div>
      )}
    </>
  );
}
