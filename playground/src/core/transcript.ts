import type { FileUIPart, UIMessage } from "ai";
import type { AttachmentRef, FormField, KindInfo, SubagentSnapshot } from "./types.ts";

export type CallStatus = "running" | "done" | "error" | "stopped";

/** A Subagent's progress: the snapshot in its message, and the words that came live, which no message holds. */
export type Task = { title: string; status: "running" | "finished" | "failed" | "stopped"; text: string; toolCount: number; lastTool?: string };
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

export type Block = { type: "text"; text: string; blocked?: true } | { type: "tool"; call: ToolCall };
export type UserTurn = { type: "user"; text: string; attachments: AttachmentRef[] };
export type AssistantTurn = {
  type: "assistant";
  blocks: Block[];
  end?: "interrupted" | "error";
  error?: string;
  /** MCP servers the user has to authorize before a Run can use them. */
  needsAuth: string[];
};
export type Turn = UserTurn | AssistantTurn;

/** What the page knows about the last Run that its messages do not say. */
export type View = {
  /** How the Run ended, when it did not simply end. */
  end?: "interrupted" | "error";
  error?: string;
  /** What Subagents said while the Run was going, by Subagent id. */
  deltas: Record<string, string>;
  needsAuth: string[];
};

const TASK_STATUS = { running: "running", completed: "finished", failed: "failed", stopped: "stopped" } as const;
const UNKNOWN: KindInfo = { kind: "unknown" };

type ToolPart = { type: string; toolCallId: string; state: string; input?: unknown; output?: unknown; errorText?: string; callProviderMetadata?: Record<string, any> };
const isTool = (part: { type: string }): part is ToolPart => part.type.startsWith("tool-");

function callOf(part: ToolPart, tasks: Map<string, SubagentSnapshot>, deltas: View["deltas"]): ToolCall {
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
    const fields = ((args.fields as Partial<FormField>[] | undefined) ?? []).map((f) => ({ key: "", type: "string" as const, label: "", options: [], custom: false, ...f }));
    call.form = { fields, state: done ? "answered" : failed ? "cancelled" : "pending" };
  }
  const task = tasks.get(part.toolCallId);
  if (task) call.task = { title: task.title, status: TASK_STATUS[task.status], text: deltas[part.toolCallId] ?? "", toolCount: task.toolCount, lastTool: task.lastTool };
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
    else if (part.type === "text") {
      if (part.text) blocks.push({ type: "text", text: part.text, ...(blocked ? { blocked: true as const } : {}) });
      blocked = false;
    } else if (isTool(part)) blocks.push({ type: "tool", call: callOf(part, tasks, view.deltas) });
  }
  return { type: "assistant", blocks, needsAuth: [] };
}

/** A conversation as the page shows it. What `view` says belongs to the last Run: a Run that was cut short leaves its running calls stopped. */
export function toTurns(messages: UIMessage[], view: View): Turn[] {
  const turns = messages.map((message): Turn => {
    if (message.role !== "user") return assistantTurn(message, view);
    const text = message.parts.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("");
    return { type: "user", text, attachments: message.parts.flatMap((p) => (p.type === "file" ? [fileRef(p)] : [])) };
  });
  const last = turns.at(-1);
  if (last?.type === "assistant") {
    last.needsAuth = view.needsAuth;
    if (view.end) {
      last.end = view.end;
      last.error = view.error;
      for (const block of last.blocks) if (block.type === "tool" && block.call.status === "running") block.call.status = "stopped";
    }
  }
  return turns;
}

/** What to tell the user about a Run that ended in an error. */
export const errorText = (error?: string): string => {
  if (error === "TopicCheckFailed") return "话题检查失败，请重发";
  if (error === "GraphRecursionError") return "已达到步数上限，点右上角“继续”接着做";
  return `出错：${error}`;
};
