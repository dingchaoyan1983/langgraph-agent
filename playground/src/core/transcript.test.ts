import { describe, expect, it } from "vitest";
import { applyEvent, errorText, fromHistory, leftUnanswered, markForm, pendingForm, type AssistantTurn, type Turn } from "./transcript.ts";
import type { History, HistoryMessage, WireEvent } from "./types.ts";

const ev = (type: string, data: Record<string, unknown> = {}): WireEvent => ({ type, data });
const run = (events: WireEvent[], from: Turn[] = []) => events.reduce(applyEvent, from);
const last = (turns: Turn[]) => turns[turns.length - 1] as AssistantTurn;
const history = (messages: HistoryMessage[], extra: Partial<History> = {}): History => ({ messages, form: null, interrupted: false, ...extra });

const FIELDS = [{ key: "city", type: "string" as const, label: "City", options: [], custom: false }];

describe("fromHistory", () => {
  it("turns a conversation into user and assistant turns", () => {
    const turns = fromHistory(
      history([
        { role: "user", text: "hi", attachments: [{ id: "a1", name: "n.txt", mime: "text/plain", size: 3 }] },
        { role: "assistant", text: "hello", tool_calls: [] },
      ]),
    );
    expect(turns).toEqual([
      { type: "user", text: "hi", attachments: [{ id: "a1", name: "n.txt", mime: "text/plain", size: 3 }] },
      { type: "assistant", blocks: [{ type: "text", text: "hello" }], needsAuth: [] },
    ]);
  });

  it("puts a tool result into the call it answers, with the kind of tool", () => {
    const turns = fromHistory(
      history([
        { role: "user", text: "go", attachments: undefined },
        { role: "assistant", text: "", tool_calls: [{ id: "c1", name: "my_web_echo", args: { text: "x" }, kind: "mcp", server: "my_web" }, { id: "c2", name: "nope", args: {}, kind: "unknown" }] },
        { role: "tool", id: "c1", name: "my_web_echo", content: "my_web:x", status: "success", kind: "mcp", server: "my_web" },
        { role: "tool", id: "c2", name: "nope", content: "Unknown tool: nope", status: "error", kind: "unknown" },
        { role: "assistant", text: "done", tool_calls: [] },
      ]),
    );
    expect(turns).toHaveLength(2);
    const blocks = (turns[1] as AssistantTurn).blocks;
    expect(blocks.map((b) => b.type)).toEqual(["tool", "tool", "text"]);
    expect(blocks[0]).toMatchObject({ call: { id: "c1", kind: "mcp", server: "my_web", status: "done", result: "my_web:x" } });
    expect(blocks[1]).toMatchObject({ call: { id: "c2", kind: "unknown", status: "error", result: "Unknown tool: nope" } });
  });

  it("leaves a call running until its result is found", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "c1", name: "add", args: {}, kind: "builtin" }] }]));
    expect(((turns[1] as AssistantTurn).blocks[0] as any).call.status).toBe("running");
  });

  it("attaches the pending form to the call that asked it", () => {
    const turns = fromHistory(
      history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "f1", name: "AskForm", args: {}, kind: "form" }] }], { form: { form_id: "f1", fields: FIELDS } }),
    );
    expect(((turns[1] as AssistantTurn).blocks[0] as any).call.form).toEqual({ fields: FIELDS, state: "pending" });
    expect(pendingForm(turns)).toMatchObject({ callId: "f1" });
  });

  it("ignores a pending form that matches no call, and a result that matches none", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "tool", id: "zzz", name: "x", content: "", status: "success", kind: "builtin" }], { form: { form_id: "none", fields: FIELDS } }));
    expect(pendingForm(turns)).toBeUndefined();
  });

  it("marks the last assistant turn as interrupted when the server says the run was", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "t1", name: "Task", args: {}, kind: "subagent" }] }], { interrupted: true }));
    expect((turns[1] as AssistantTurn).end).toBe("interrupted");
  });

  it("shows the calls an interrupted run left without a result as stopped", () => {
    const turns = fromHistory(history([{ role: "user", text: "go" }, { role: "assistant", text: "", tool_calls: [{ id: "t1", name: "Task", args: {}, kind: "subagent" }] }], { interrupted: true }));
    const block = (turns[1] as AssistantTurn).blocks[0];
    expect(block.type === "tool" && block.call.status).toBe("stopped");
  });
});

describe("leftUnanswered", () => {
  const call = (id: string) => ev("tool.call", { id, name: "slow", args: {}, kind: "builtin" });

  it("is true for a run that stopped or failed with a call that has no result", () => {
    expect(leftUnanswered(run([call("t1"), ev("run.interrupted")]))).toBe(true);
    expect(leftUnanswered(run([call("t1"), ev("run.error", { error: "TimeoutError" })]))).toBe(true);
  });

  it("is false when every call has its result, when nothing was called, and for a run that ended cleanly", () => {
    const answered = [call("t1"), ev("tool.result", { id: "t1", name: "slow", content: "x", status: "success", kind: "builtin" })];
    expect(leftUnanswered(run([...answered, ev("run.interrupted")]))).toBe(false);
    expect(leftUnanswered(run([ev("text.delta", { text: "so" }), ev("run.interrupted")]))).toBe(false);
    expect(leftUnanswered(run([call("t1"), ev("run.done")]))).toBe(false);
    expect(leftUnanswered([])).toBe(false);
  });

  it("is false while a question waits for the user, which is not a run left half way", () => {
    const asking = [ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS }), ev("run.done")];
    expect(leftUnanswered(run(asking))).toBe(false);
  });
});

describe("applyEvent", () => {
  it("appends text to the same block and starts a new one after a tool", () => {
    const turns = run([ev("text.delta", { text: "Hel" }), ev("text.delta", { text: "lo" }), ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" }), ev("text.delta", { text: "done" })]);
    expect(last(turns).blocks.map((b) => (b.type === "text" ? b.text : b.call.id))).toEqual(["Hello", "c1", "done"]);
  });

  it("starts an assistant turn after the user's, and continues it after a form", () => {
    const user: Turn[] = [{ type: "user", text: "hi", attachments: [] }];
    const first = run([ev("text.delta", { text: "a" })], user);
    expect(first.map((t) => t.type)).toEqual(["user", "assistant"]);
    const again = run([ev("text.delta", { text: "b" })], first);
    expect(again).toHaveLength(2);
    expect(last(again).blocks).toEqual([{ type: "text", text: "ab" }]);
  });

  it("fills a call with its result and keeps the kind and server", () => {
    const turns = run([
      ev("tool.call", { id: "c1", name: "my_web_echo", args: { text: "x" }, kind: "mcp", server: "my_web" }),
      ev("tool.result", { id: "c1", name: "my_web_echo", content: "my_web:x", status: "success", kind: "mcp", server: "my_web" }),
    ]);
    expect(last(turns).blocks[0]).toMatchObject({ call: { kind: "mcp", server: "my_web", status: "done", result: "my_web:x" } });
  });

  it("shows a failed tool as failed", () => {
    const turns = run([ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" }), ev("tool.result", { id: "c1", name: "add", content: "Tool failed: x", status: "error", kind: "builtin" })]);
    expect(last(turns).blocks[0]).toMatchObject({ call: { status: "error", result: "Tool failed: x" } });
  });

  it("does not show the same call twice when it is replayed", () => {
    const call = ev("tool.call", { id: "c1", name: "add", args: {}, kind: "builtin" });
    expect(last(run([call, call])).blocks).toHaveLength(1);
  });

  it("follows a Subagent's work under the Task call that started it", () => {
    const turns = run([
      ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }),
      ev("task.started", { id: "t1", description: "add numbers" }),
      ev("task.delta", { id: "t1", text: "thinking " }),
      ev("task.delta", { id: "t1", text: "hard" }),
      ev("task.tool_call", { id: "t1", name: "add", args: { a: 1 }, kind: "builtin" }),
      ev("task.tool_call", { id: "t1", name: "my_web_echo", args: {}, kind: "mcp", server: "my_web" }),
      ev("task.tool_result", { id: "t1", name: "add", content: "3", kind: "builtin" }),
      ev("task.finished", { id: "t1" }),
      ev("tool.result", { id: "t1", name: "Task", content: "sum is 3", status: "success", kind: "subagent" }),
    ]);
    const { call } = last(turns).blocks[0] as any;
    expect(call.task).toEqual({
      description: "add numbers",
      status: "finished",
      text: "thinking hard",
      calls: [
        { name: "add", args: { a: 1 }, kind: "builtin", status: "done", result: "3" },
        { name: "my_web_echo", args: {}, kind: "mcp", server: "my_web", status: "running" },
      ],
    });
    expect(call).toMatchObject({ status: "done", result: "sum is 3" });
  });

  it("marks a Subagent that failed", () => {
    const turns = run([ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }), ev("task.started", { id: "t1", description: "x" }), ev("task.failed", { id: "t1" })]);
    expect(((last(turns).blocks[0] as any).call.task as any).status).toBe("failed");
  });

  it("puts a requested form on the call that asked it", () => {
    const turns = run([ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS }), ev("run.done")]);
    expect((last(turns).blocks[0] as any).call.form).toEqual({ fields: FIELDS, state: "pending" });
    expect(pendingForm(turns)).toMatchObject({ callId: "f1", fields: FIELDS });
  });

  it("remembers each MCP server that needs authorization once", () => {
    const turns = run([ev("mcp.needs_auth", { server: "demo" }), ev("mcp.needs_auth", { server: "demo" }), ev("mcp.needs_auth", { server: "other" })]);
    expect(last(turns).needsAuth).toEqual(["demo", "other"]);
  });

  it("records how the run ended, and forgets it when the turn goes on", () => {
    expect(last(run([ev("text.delta", { text: "a" }), ev("run.done")])).end).toBe("done");
    expect(last(run([ev("text.delta", { text: "a" }), ev("run.interrupted")])).end).toBe("interrupted");
    const failed = run([ev("text.delta", { text: "a" }), ev("run.error", { error: "TimeoutError" })]);
    expect([last(failed).end, last(failed).error]).toEqual(["error", "TimeoutError"]);
    expect(last(run([ev("run.done"), ev("text.delta", { text: "more" })])).end).toBeUndefined();
  });

  it("shows what had no result yet as stopped, not running, when the run is stopped", () => {
    const turns = run([
      ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }),
      ev("tool.call", { id: "t2", name: "add", args: {}, kind: "builtin" }),
      ev("tool.result", { id: "t2", name: "add", content: "2", status: "success", kind: "builtin" }),
      ev("task.started", { id: "t1", description: "write" }),
      ev("task.tool_call", { id: "t1", name: "search", args: {}, kind: "builtin" }),
      ev("run.interrupted"),
    ]);
    const [task, add] = last(turns).blocks.map((b) => (b.type === "tool" ? b.call : undefined));
    expect([task?.status, task?.task?.status, task?.task?.calls[0].status, add?.status]).toEqual(["stopped", "stopped", "stopped", "done"]);
  });

  it("shows a Subagent as stopped when the engine says it was, with the calls it had not finished", () => {
    const turns = run([
      ev("tool.call", { id: "t1", name: "Task", args: {}, kind: "subagent" }),
      ev("task.started", { id: "t1", description: "write" }),
      ev("task.tool_call", { id: "t1", name: "search", args: {}, kind: "builtin" }),
      ev("task.stopped", { id: "t1" }),
    ]);
    const call = last(turns).blocks[0];
    expect(call.type === "tool" && [call.call.task?.status, call.call.task?.calls[0].status]).toEqual(["stopped", "stopped"]);
  });

  it("runs again what was stopped once the run is resumed", () => {
    const stopped = run([ev("tool.call", { id: "t1", name: "slow", args: {}, kind: "builtin" }), ev("run.interrupted")]);
    const resumed = run([ev("text.delta", { text: "back" })], stopped);
    const call = last(resumed).blocks[0];
    expect(call.type === "tool" && call.call.status).toBe("running");
  });

  it("ignores what refers to a call it does not have", () => {
    const turns = run([ev("tool.result", { id: "zzz", name: "x", content: "", status: "success", kind: "builtin" }), ev("task.delta", { id: "zzz", text: "x" }), ev("form.requested", { form_id: "zzz", fields: FIELDS })]);
    expect(last(turns).blocks).toEqual([]);
  });

  it("does not change the turns it was given", () => {
    const before = run([ev("text.delta", { text: "a" })]);
    const frozen = JSON.stringify(before);
    run([ev("text.delta", { text: "b" })], before);
    expect(JSON.stringify(before)).toBe(frozen);
  });
});

describe("markForm", () => {
  it("records that the form was answered or cancelled", () => {
    const turns = run([ev("tool.call", { id: "f1", name: "AskForm", args: {}, kind: "form" }), ev("form.requested", { form_id: "f1", fields: FIELDS })]);
    expect(pendingForm(markForm(turns, "f1", "answered"))).toBeUndefined();
    expect(((last(markForm(turns, "f1", "cancelled")).blocks[0] as any).call.form as any).state).toBe("cancelled");
  });
});

describe("a blocked message", () => {
  const asked: Turn[] = [{ type: "user", text: "will it rain?", attachments: [] }];

  it("shows the refusal from the event as a marked text block", () => {
    const turns = run([ev("topic.blocked", { text: "Only cloud, please." }), ev("run.done")], asked);
    expect(last(turns).blocks).toEqual([{ type: "text", text: "Only cloud, please.", blocked: true }]);
    expect(last(turns).end).toBe("done");
  });

  it("marks the refusal of a stored conversation the same way, and leaves an ordinary reply alone", () => {
    const turns = fromHistory(
      history([
        { role: "user", text: "will it rain?" },
        { role: "assistant", text: "Only cloud, please.", tool_calls: [], blocked: true },
        { role: "user", text: "resize my ECS" },
        { role: "assistant", text: "Done.", tool_calls: [] },
      ]),
    );
    expect(turns.filter((t): t is AssistantTurn => t.type === "assistant").map((t) => t.blocks)).toEqual([
      [{ type: "text", text: "Only cloud, please.", blocked: true }],
      [{ type: "text", text: "Done." }],
    ]);
  });
});

describe("errorText", () => {
  it("asks the user to send again when the topic check failed, tells how to go on after the step limit, and names any other error", () => {
    expect(errorText("TopicCheckFailed")).toBe("话题检查失败，请重发");
    expect(errorText("GraphRecursionError")).toBe("已达到步数上限，点右上角“继续”接着做");
    expect(errorText("TimeoutError")).toBe("出错：TimeoutError");
  });
});