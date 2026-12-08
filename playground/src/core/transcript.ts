import type { AttachmentRef, FormField, History, KindInfo, WireEvent } from "./types.ts";

export type CallStatus = "running" | "done" | "error" | "stopped";

/** What a Subagent's own tool call looked like; the events carry no id for it, so a result finds its call by name. */
export type TaskCall = { name: string; args: Record<string, unknown>; status: CallStatus; result?: string } & KindInfo;
export type Task = { description: string; status: "running" | "finished" | "failed" | "stopped"; text: string; calls: TaskCall[] };
export type FormState = { fields: FormField[]; state: "pending" | "answered" | "cancelled" };

export type ToolCall = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: CallStatus;
  result?: string;
  /** The Subagent's work, when this call is a `Task` and its events were seen live. */
  task?: Task;
  /** The question, when this call is an `AskForm`. */
  form?: FormState;
} & KindInfo;

export type Block = { type: "text"; text: string; blocked?: true } | { type: "tool"; call: ToolCall };
export type UserTurn = { type: "user"; text: string; attachments: AttachmentRef[] };
export type AssistantTurn = {
  type: "assistant";
  blocks: Block[];
  end?: "done" | "interrupted" | "error";
  error?: string;
  /** MCP servers the user has to authorize before a Run can use them. */
  needsAuth: string[];
};
export type Turn = UserTurn | AssistantTurn;

const blank = (): AssistantTurn => ({ type: "assistant", blocks: [], needsAuth: [] });

function kindOf(source: KindInfo): KindInfo {
  return { kind: source.kind, ...(source.server ? { server: source.server } : {}) };
}

/** A stopped Run leaves calls without a result: they read as stopped rather than running for ever, and run again when the Run is resumed. */
function flip(turn: AssistantTurn, from: "running" | "stopped", to: "running" | "stopped"): void {
  for (const block of turn.blocks) {
    if (block.type !== "tool") continue;
    const { call } = block;
    if (call.status === from) call.status = to;
    if (call.task?.status === from) call.task.status = to;
    for (const inner of call.task?.calls ?? []) if (inner.status === from) inner.status = to;
  }
}

function findCall(turns: Turn[], id: string): ToolCall | undefined {
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    if (turn.type !== "assistant") continue;
    for (const block of turn.blocks) if (block.type === "tool" && block.call.id === id) return block.call;
  }
  return undefined;
}

/** The turns of a stored conversation. Tool results are put into the calls they answer. */
export function fromHistory(history: History): Turn[] {
  const turns: Turn[] = [];
  for (const message of history.messages) {
    if (message.role === "user") {
      turns.push({ type: "user", text: message.text, attachments: message.attachments ?? [] });
    } else if (message.role === "assistant") {
      let turn = turns[turns.length - 1];
      if (turn?.type !== "assistant") turns.push((turn = blank()));
      if (message.text) turn.blocks.push({ type: "text", text: message.text, ...(message.blocked ? { blocked: true as const } : {}) });
      for (const call of message.tool_calls) {
        turn.blocks.push({ type: "tool", call: { id: call.id, name: call.name, args: call.args, status: "running", ...kindOf(call) } });
      }
    } else {
      const call = findCall(turns, message.id);
      if (call) Object.assign(call, { status: message.status === "error" ? "error" : "done", result: message.content });
    }
  }
  if (history.form) {
    const call = findCall(turns, history.form.form_id);
    if (call) call.form = { fields: history.form.fields, state: "pending" };
  }
  const tail = turns[turns.length - 1];
  if (history.interrupted && tail?.type === "assistant") {
    tail.end = "interrupted";
    flip(tail, "running", "stopped");
  }
  return turns;
}

function apply(turn: AssistantTurn, event: WireEvent): void {
  const d = event.data;
  const own = (): ToolCall | undefined => findCall([turn], d.id);
  if (!event.type.startsWith("run.")) {
    if (turn.end === "interrupted") flip(turn, "stopped", "running");
    delete turn.end;
  }
  switch (event.type) {
    case "topic.blocked":
      turn.blocks.push({ type: "text", text: d.text, blocked: true });
      break;
    case "text.delta": {
      const tail = turn.blocks[turn.blocks.length - 1];
      if (tail?.type === "text") tail.text += d.text;
      else turn.blocks.push({ type: "text", text: d.text });
      break;
    }
    case "tool.call":
      if (!own()) turn.blocks.push({ type: "tool", call: { id: d.id, name: d.name, args: d.args, status: "running", ...kindOf(d as KindInfo) } });
      break;
    case "tool.result": {
      const call = own();
      if (call) Object.assign(call, { status: d.status === "error" ? "error" : "done", result: d.content });
      break;
    }
    case "task.started": {
      const call = own();
      if (call) call.task = { description: d.description, status: "running", text: "", calls: [] };
      break;
    }
    case "task.delta": {
      const task = own()?.task;
      if (task) task.text += d.text;
      break;
    }
    case "task.tool_call":
      own()?.task?.calls.push({ name: d.name, args: d.args, status: "running", ...kindOf(d as KindInfo) });
      break;
    case "task.tool_result": {
      // shortcut: a Subagent's calls have no id, so a result goes to the earliest running call of that name; parallel calls of one name may swap results, until the engine sends ids.
      const call = own()?.task?.calls.find((c) => c.name === d.name && c.status === "running");
      if (call) Object.assign(call, { status: "done", result: d.content });
      break;
    }
    case "task.finished":
    case "task.failed": {
      const task = own()?.task;
      if (task) task.status = event.type === "task.finished" ? "finished" : "failed";
      break;
    }
    case "task.stopped": {
      const task = own()?.task;
      if (task) {
        task.status = "stopped";
        for (const inner of task.calls) if (inner.status === "running") inner.status = "stopped";
      }
      break;
    }
    case "form.requested": {
      const call = findCall([turn], d.form_id);
      if (call) call.form = { fields: d.fields, state: "pending" };
      break;
    }
    case "mcp.needs_auth":
      if (!turn.needsAuth.includes(d.server)) turn.needsAuth.push(d.server);
      break;
    case "run.done":
      turn.end = "done";
      break;
    case "run.interrupted":
      turn.end = "interrupted";
      flip(turn, "running", "stopped");
      break;
    case "run.error":
      turn.end = "error";
      turn.error = d.error;
      break;
  }
}

/** The turns after one more event of a Run. The Run goes on in the assistant turn that is last, or starts one after the user's. */
export function applyEvent(turns: Turn[], event: WireEvent): Turn[] {
  const tail = turns[turns.length - 1];
  const continuing = tail?.type === "assistant";
  const turn = continuing ? structuredClone(tail) : blank();
  apply(turn, event);
  return continuing ? [...turns.slice(0, -1), turn] : [...turns, turn];
}

/** Whether a Run that ended early left calls without a result, which `resume` can finish: what the engine reports as `interrupted`. */
export function leftUnanswered(turns: Turn[]): boolean {
  const last = turns[turns.length - 1];
  if (last?.type !== "assistant" || (last.end !== "interrupted" && last.end !== "error") || pendingForm(turns)) return false;
  return last.blocks.some((b) => b.type === "tool" && (b.call.status === "stopped" || b.call.status === "running"));
}

/** The question the user has yet to answer, if any. */
export function pendingForm(turns: Turn[]): { callId: string; fields: FormField[] } | undefined {
  for (let i = turns.length - 1; i >= 0; i--) {
    const turn = turns[i];
    if (turn.type !== "assistant") continue;
    for (const block of turn.blocks) {
      if (block.type === "tool" && block.call.form?.state === "pending") return { callId: block.call.id, fields: block.call.form.fields };
    }
  }
  return undefined;
}

/** Records what the user did with a form, so it stops asking. */
export function markForm(turns: Turn[], callId: string, state: "answered" | "cancelled"): Turn[] {
  const copy = structuredClone(turns);
  const call = findCall(copy, callId);
  if (call?.form) call.form.state = state;
  return copy;
}

/** What to tell the user about a Run that ended in an error. */
export const errorText = (error?: string): string => {
  if (error === "TopicCheckFailed") return "话题检查失败，请重发";
  if (error === "GraphRecursionError") return "已达到步数上限，点右上角“继续”接着做";
  return `出错：${error}`;
};