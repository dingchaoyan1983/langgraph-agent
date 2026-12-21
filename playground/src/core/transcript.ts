import type { FileUIPart, UIMessage } from "ai";
import type { AttachmentRef, FormField, KindInfo, SubagentSnapshot } from "./types.ts";

export type CallStatus = "running" | "done" | "error" | "stopped";

/** A Subagent's progress: the snapshot in its message, and its work (what it said, each call it made and what came of it) as it came live, which no message holds. */
export type Task = { title: string; status: "running" | "finished" | "failed" | "stopped"; blocks: Block[]; toolCount: number; lastTool?: string };
export type FormState = { fields: FormField[]; state: "pending" | "answered" | "cancelled" };

export type ToolCall = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: CallStatus;
  result?: string;
  /** The Subagent's work, when this call is a `Task` whose progress was seen live. */
  task?: Task;
  /** The question, when this call is an `AskForm`. */
  form?: FormState;
} & KindInfo;

export type Block = { type: "text"; text: string; blocked?: true } | { type: "tool"; call: ToolCall } | { type: "reasoning"; text: string; streaming: boolean };
export type Work = Record<string, Block[]>;

/** One more frame of a Subagent's work: words join the text before them, a call starts running, a result finishes the call it names. */
export function addWork(work: Work, part: { type: string; data: any }): Work {
  const { subtaskId: id } = part.data;
  const blocks = work[id] ?? [];
  const last = blocks.at(-1);
  if (part.type === "data-subagent-delta") {
    const next: Block[] = last?.type === "text" ? [...blocks.slice(0, -1), { ...last, text: last.text + part.data.text }] : [...blocks, { type: "text", text: part.data.text }];
    return { ...work, [id]: next };
  }
  if (part.type === "data-subagent-call") {
    const { callId, name, args, kind, server } = part.data;
    return { ...work, [id]: [...blocks, { type: "tool", call: { id: callId, name, args, status: "running", kind, ...(server ? { server } : {}) } }] };
  }
  if (part.type === "data-subagent-result") {
    const { callId, content, status } = part.data;
    const finish = (b: Block): Block => (b.type === "tool" && b.call.id === callId ? { ...b, call: { ...b.call, status: status === "error" ? "error" : "done", result: content } } : b);
    return { ...work, [id]: blocks.map(finish) };
  }
  return work;
}
export type UserTurn = { type: "user"; text: string; attachments: AttachmentRef[] };
export type AssistantTurn = {
  type: "assistant";
  blocks: Block[];
  end?: "interrupted" | "error";
  error?: string;
  /** MCP servers the user has to authorize before a Run can use them. */
  needsAuth: string[];
};
export type SummaryTurn = { type: "summary"; text: string };
export type Turn = UserTurn | AssistantTurn | SummaryTurn;

/** What the page knows about the last Run that its messages do not say. */
export type View = {
  /** How the Run ended, when it did not simply end. */
  end?: "interrupted" | "error";
  error?: string;
  /** What Subagents did while the Run was going, by Subagent id. */
  work: Work;
  needsAuth: string[];
};

const TASK_STATUS = { running: "running", completed: "finished", failed: "failed", stopped: "stopped" } as const;
const UNKNOWN: KindInfo = { kind: "unknown" };

type ToolPart = { type: string; toolCallId: string; state: string; input?: unknown; output?: unknown; errorText?: string; callProviderMetadata?: Record<string, any> };
const isTool = (part: { type: string }): part is ToolPart => part.type.startsWith("tool-");

function callOf(part: ToolPart, tasks: Map<string, SubagentSnapshot>, work: Work): ToolCall {
  const name = part.type.slice("tool-".length);
  const args = (part.input ?? {}) as Record<string, unknown>;
  const failed = part.state === "output-error";
  const done = part.state === "output-available";
  const call: ToolCall = {
    id: part.toolCallId,
    name,
    args,
    status: failed ? "error" : done ? "done" : "running",
    ...((part.callProviderMetadata?.lgagent as KindInfo | undefined) ?? UNKNOWN),
  };
  if (done) call.result = typeof part.output === "string" ? part.output : JSON.stringify(part.output);
  if (failed) call.result = part.errorText;
  if (name === "AskForm") {
    const fields = ((args.fields as Partial<FormField>[] | undefined) ?? []).map((f) => ({ key: "", type: "string" as const, label: "", options: [], custom: false, required: true, ...f }));
    call.form = { fields, state: done ? "answered" : failed ? "cancelled" : "pending" };
  }
  const task = tasks.get(part.toolCallId);
  if (task) {
    // A Subagent that is no longer running leaves no call of its own going.
    const settle = (b: Block): Block => (task.status !== "running" && b.type === "tool" && b.call.status === "running" ? { ...b, call: { ...b.call, status: "stopped" } } : b);
    call.task = { title: task.title, status: TASK_STATUS[task.status], blocks: (work[part.toolCallId] ?? []).map(settle), toolCount: task.toolCount, lastTool: task.lastTool };
  }
  return call;
}

function fileRef(part: FileUIPart): AttachmentRef {
  const name = part.filename ?? "file";
  if (part.url.startsWith("data:")) {
    const data = part.url.slice(part.url.indexOf(",") + 1);
    return { id: "", name, mime: part.mediaType, size: Math.floor((data.length * 3) / 4), data };
  }
  const meta = (part.providerMetadata?.lgagent ?? {}) as { id?: string; size?: number };
  return { id: meta.id ?? "", name, mime: part.mediaType, size: meta.size ?? 0 };
}

function assistantTurn(message: UIMessage, view: View): AssistantTurn {
  // A Subagent's snapshot is a part of its own: the last one of an id is where it stands.
  const tasks = new Map<string, SubagentSnapshot>();
  for (const part of message.parts) if (part.type === "data-subagent") tasks.set((part as { id?: string }).id ?? "", (part as { data: SubagentSnapshot }).data);
  const blocks: Block[] = [];
  let blocked = false;
  for (const part of message.parts) {
    if (part.type === "data-topic-blocked") blocked = true;
    else if (part.type === "reasoning") {
      if (part.text) blocks.push({ type: "reasoning", text: part.text, streaming: part.state === "streaming" });
    } else if (part.type === "text") {
      if (part.text) blocks.push({ type: "text", text: part.text, ...(blocked ? { blocked: true as const } : {}) });
      blocked = false;
    } else if (isTool(part)) blocks.push({ type: "tool", call: callOf(part, tasks, view.work) });
  }
  return { type: "assistant", blocks, needsAuth: [] };
}

const noView: View = { work: {}, needsAuth: [] };
/** A message that is not the last is done: what the page shows of it is worked out once, as long as the chat hands back the same message. */
const settled = new WeakMap<UIMessage, Turn>();

function turnOf(message: UIMessage, view: View): Turn {
  if (message.role === "system") return { type: "summary", text: message.parts.flatMap((p) => (p.type === "data-summary" ? [(p as unknown as { data: { text: string } }).data.text] : [])).join("") };
  if (message.role !== "user") return assistantTurn(message, view);
  const text = message.parts.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("");
  return { type: "user", text, attachments: message.parts.flatMap((p) => (p.type === "file" ? [fileRef(p)] : [])) };
}

/** A conversation as the page shows it. What `view` says belongs to the last Run: a Run that was cut short leaves its running calls stopped. */
export function toTurns(messages: UIMessage[], view: View): Turn[] {
  const turns = messages.map((message, i): Turn => {
    // Only the last reply has live work: `begin` in the page clears it whenever a Run starts again.
    if (i === messages.length - 1) return turnOf(message, view);
    let turn = settled.get(message);
    if (!turn) settled.set(message, (turn = turnOf(message, noView)));
    return turn;
  });
  const last = turns.at(-1);
  if (last?.type === "assistant") {
    last.needsAuth = view.needsAuth;
    if (view.end) {
      last.end = view.end;
      last.error = view.error;
      for (const block of last.blocks) {
        if (block.type === "tool" && block.call.status === "running") block.call.status = "stopped";
        else if (block.type === "reasoning") block.streaming = false;
      }
    }
  }
  return turns;
}

/** Whether there is something to compress: a message after the last summary, and no question waiting for its answer. */
export function canCompact(messages: UIMessage[]): boolean {
  const last = messages.at(-1);
  if (!last || last.role === "system") return false;
  return !last.parts.some((p) => p.type === "tool-AskForm" && (p as { state?: string }).state === "input-available");
}

/** What to tell the user about a Run that ended in an error. */
export const errorText = (error?: string): string => {
  if (error === "TopicCheckFailed") return "话题检查失败，请重发";
  if (error === "GraphRecursionError") return "已达到步数上限，点右上角“继续”接着做";
  return `出错：${error}`;
};
