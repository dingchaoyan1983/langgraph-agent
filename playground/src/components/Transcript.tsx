import { useState } from "react";
import { api } from "../useChat.ts";
import { errorText, fromHistory, type AssistantTurn, type Block, type ToolCall, type Turn } from "../core/transcript.ts";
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

/** A Subagent's work: live when the events were watched, loaded from its own stored conversation when they were not. */
function SubagentView({ call, sessionId }: { call: ToolCall; sessionId: string }) {
  const [loaded, setLoaded] = useState<{ turns: Turn[] } | { error: string } | null>(null);

  if (call.task) {
    return (
      <div className="subagent">
        <div>
          <strong>{call.task.description}</strong> <Status status={TASK_STATUS[call.task.status]} />
        </div>
        {call.task.text && <div className="text muted">{call.task.text}</div>}
        {call.task.calls.map((c, i) => (
          <details key={i} className="call inner">
            <summary>
              <KindBadge kind={c.kind} server={c.server} /> <code>{c.name}</code> <small className="muted">{short(c.args)}</small> <Status status={c.status} />
            </summary>
            <pre>{JSON.stringify(c.args, null, 2)}</pre>
            {c.result !== undefined && <pre className="result">{clip(c.result)}</pre>}
          </details>
        ))}
      </div>
    );
  }

  const load = async () => {
    try {
      const messages = await api.subagentHistory(sessionId, call.id);
      setLoaded({ turns: fromHistory({ messages, form: null, interrupted: false }) });
    } catch (err) {
      setLoaded({ error: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <div className="subagent">
      {loaded === null && (
        <button type="button" onClick={load}>
          查看 Subagent 的过程
        </button>
      )}
      {loaded && "error" in loaded && <p role="alert">{loaded.error}</p>}
      {loaded && "turns" in loaded && <ReadOnly turns={loaded.turns} />}
    </div>
  );
}

function ReadOnly({ turns }: { turns: Turn[] }) {
  return (
    <div className="readonly">
      {turns.map((turn, i) =>
        turn.type === "user" ? (
          <div key={i} className="muted">
            任务：{turn.text}
          </div>
        ) : (
          turn.blocks.map((block, j) => <BlockView key={`${i}-${j}`} block={block} actions={null} />)
        ),
      )}
    </div>
  );
}

function ToolCard({ call, actions }: { call: ToolCall; actions: Actions | null }) {
  const asking = call.form?.state === "pending";
  return (
    <details className={`call ${call.kind}`} open={asking || (call.kind === "subagent" && (call.status === "running" || call.task !== undefined))}>
      <summary>
        <KindBadge kind={call.kind} server={call.server} /> <code>{call.name}</code> <small className="muted">{short(call.args)}</small> <Status status={label(call)} />
      </summary>
      {call.kind === "subagent" && actions && <SubagentView call={call} sessionId={actions.sessionId} />}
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

function BlockView({ block, actions }: { block: Block; actions: Actions | null }) {
  if (block.type === "tool") return <ToolCard call={block.call} actions={actions} />;
  return (
    <div className="text">
      {block.blocked && (
        <>
          <span className="badge blocked-badge">已拦截</span>{" "}
        </>
      )}
      {block.text}
    </div>
  );
}

function AssistantView({ turn, live, actions }: { turn: AssistantTurn; live: boolean; actions: Actions }) {
  if (!turn.blocks.length && !turn.needsAuth.length && !turn.end && !live) return null;
  return (
    <div className="turn assistant">
      {turn.blocks.map((block, i) => (
        <BlockView key={i} block={block} actions={actions} />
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
