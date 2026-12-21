import type { UIMessage } from "ai";
import { describe, expect, it } from "vitest";
import { addWork, canCompact, errorText, toTurns, type AssistantTurn, type View, type Work } from "./transcript.ts";

const view: View = { work: {}, needsAuth: [] };
const user = (text: string, ...parts: UIMessage["parts"]): UIMessage => ({ id: "u1", role: "user", parts: [{ type: "text", text }, ...parts] });
const reply = (...parts: unknown[]): UIMessage => ({ id: "a-u1", role: "assistant", parts: parts as UIMessage["parts"] });
const tool = (name: string, state: string, extra: Record<string, unknown> = {}) => ({ type: `tool-${name}`, toolCallId: `c-${name}`, state, input: {}, ...extra });
const lastTurn = (messages: UIMessage[], v: View = view) => toTurns(messages, v).at(-1) as AssistantTurn;

describe("toTurns", () => {
  it("gives back the same turn for a message that is not the last, so it is not worked out again while the reply grows", () => {
    const asked = user("go");
    const answered = reply({ type: "text", text: "a" });
    const again = user("more");
    const before = toTurns([asked, answered, again, reply({ type: "text", text: "b" })], view);
    const after = toTurns([asked, answered, again, reply({ type: "text", text: "b!" })], view);
    expect(after[0]).toBe(before[0]);
    expect(after[1]).toBe(before[1]);
    expect(after[2]).toBe(before[2]);
    expect(after[3]).not.toBe(before[3]);
  });

  it("turns a user message into its text and its files", () => {
    const file = { type: "file" as const, mediaType: "image/png", filename: "a.png", url: "data:image/png;base64,eA==" };
    const stored = { type: "file" as const, mediaType: "text/plain", filename: "n.txt", url: "/sessions/s1/attachments/x1", providerMetadata: { lgagent: { id: "x1", size: 12 } } };
    expect(toTurns([user("hi", file, stored)], view)).toEqual([
      {
        type: "user",
        text: "hi",
        attachments: [
          { id: "", name: "a.png", mime: "image/png", size: 3, data: "eA==" },
          { id: "x1", name: "n.txt", mime: "text/plain", size: 12 },
        ],
      },
    ]);
  });

  it("takes the name of a tool from its type, which is all a part of a streamed message has", () => {
    const turn = lastTurn([user("go"), reply(tool("add", "output-available", { input: { a: 1 }, output: "3", callProviderMetadata: { lgagent: { kind: "mcp", server: "calc" } } }))]);
    expect(turn.blocks).toEqual([{ type: "tool", call: { id: "c-add", name: "add", args: { a: 1 }, status: "done", result: "3", kind: "mcp", server: "calc" } }]);
  });

  it("shows a call that has no result yet as running, and one that failed with its error", () => {
    const turn = lastTurn([user("go"), reply(tool("a", "input-available"), tool("b", "output-error", { errorText: "boom" }))]);
    expect(turn.blocks.map((b) => b.type === "tool" && [b.call.status, b.call.result])).toEqual([["running", undefined], ["error", "boom"]]);
  });

  it("marks a blocked reply, and only the text that follows the block", () => {
    const turn = lastTurn([user("go"), reply({ type: "data-topic-blocked", data: {} }, { type: "text", text: "no" }, { type: "text", text: "yes" })]);
    expect(turn.blocks).toEqual([{ type: "text", text: "no", blocked: true }, { type: "text", text: "yes" }]);
  });

  it("shows a question as pending, answered or cancelled, filling in what the model left out of its fields", () => {
    const fields = [{ key: "city", type: "string" }];
    const states = [tool("AskForm", "input-available", { input: { fields } }), tool("AskForm", "output-available", { input: { fields }, output: { city: "x" } }), tool("AskForm", "output-error", { input: { fields }, errorText: "" })].map(
      (part) => (lastTurn([user("go"), reply(part)]).blocks[0] as any).call.form,
    );
    expect(states.map((s) => s.state)).toEqual(["pending", "answered", "cancelled"]);
    expect(states[0].fields).toEqual([{ key: "city", type: "string", label: "", options: [], custom: false, required: true }]);
  });

  it("takes a Subagent's progress from the last snapshot of it, and its work from the live frames", () => {
    const snap = (status: string, toolCount: number) => ({ type: "data-subagent", id: "c-Task", data: { subtaskId: "c-Task", title: "dig", status, toolCount, lastTool: "grep" } });
    const turn = lastTurn([user("go"), reply(tool("Task", "input-available"), snap("running", 0), snap("completed", 2))], { ...view, work: { "c-Task": [{ type: "text", text: "found it" }] } });
    expect((turn.blocks[0] as any).call.task).toEqual({ title: "dig", status: "finished", blocks: [{ type: "text", text: "found it" }], toolCount: 2, lastTool: "grep" });
  });

  it("leaves the calls of a Subagent that is no longer running stopped, not spinning", () => {
    const snap = { type: "data-subagent", id: "c-Task", data: { subtaskId: "c-Task", title: "dig", status: "stopped", toolCount: 1 } };
    const work: Work = { "c-Task": [{ type: "tool", call: { id: "k1", name: "grep", args: {}, status: "running", kind: "builtin" } }] };
    const turn = lastTurn([user("go"), reply(tool("Task", "input-available"), snap)], { ...view, work });
    expect(((turn.blocks[0] as any).call.task.blocks[0] as any).call.status).toBe("stopped");
  });

  it("shows a reasoning part as a block of its own, open while it streams", () => {
    const turn = lastTurn([user("go"), reply({ type: "reasoning", text: "hm", state: "streaming" }, { type: "reasoning", text: "so", state: "done" }, { type: "reasoning", text: "", state: "done" }, { type: "text", text: "ok" })]);
    expect(turn.blocks).toEqual([
      { type: "reasoning", text: "hm", streaming: true },
      { type: "reasoning", text: "so", streaming: false },
      { type: "text", text: "ok" },
    ]);
  });

  it("does not leave the reasoning of a Run that was cut short open", () => {
    const turn = lastTurn([user("go"), reply({ type: "reasoning", text: "hm", state: "streaming" })], { ...view, end: "interrupted" });
    expect(turn.blocks).toEqual([{ type: "reasoning", text: "hm", streaming: false }]);
  });

  it("says how a Run that was cut short ended, and leaves its running calls stopped", () => {
    const turn = lastTurn([user("go"), reply(tool("slow", "input-available"))], { ...view, end: "interrupted" });
    expect([turn.end, (turn.blocks[0] as any).call.status]).toEqual(["interrupted", "stopped"]);
  });

  it("keeps the end of a Run for the last reply only, and the servers that need authorization", () => {
    const turns = toTurns([user("a"), reply(tool("x", "input-available")), { ...user("b"), id: "u2" }, { ...reply(), id: "a-u2" }], { ...view, end: "error", error: "Boom", needsAuth: ["demo"] });
    expect(turns.map((t) => t.type === "assistant" && [t.end, t.needsAuth])).toEqual([false, [undefined, []], false, ["error", ["demo"]]]);
  });
});

describe("errorText", () => {
  it("says what the user can do about the errors it knows", () => {
    expect([errorText("TopicCheckFailed"), errorText("GraphRecursionError"), errorText("Boom")]).toEqual(["话题检查失败，请重发", "已达到步数上限，点右上角“继续”接着做", "出错：Boom"]);
  });
});

describe("addWork", () => {
  const delta = (text: string) => ({ type: "data-subagent-delta", data: { subtaskId: "c1", text } });
  const call = (callId: string, name: string) => ({ type: "data-subagent-call", data: { subtaskId: "c1", callId, name, args: { q: 1 }, kind: "builtin" } });
  const result = (callId: string, content: string, status = "success") => ({ type: "data-subagent-result", data: { subtaskId: "c1", callId, content, status } });
  const run = (...parts: { type: string; data: any }[]) => parts.reduce(addWork, {} as Work);

  it("joins words that follow each other into one text, and starts another after a call", () => {
    const work = run(delta("fo"), delta("und "), call("k1", "grep"), delta("done"));
    expect(work.c1.map((b) => (b.type === "tool" ? b.call.name : b.type === "text" ? b.text : ""))).toEqual(["found ", "grep", "done"]);
  });

  it("pairs a result with its call by the call's id, not its name", () => {
    const work = run(call("k1", "grep"), call("k2", "grep"), result("k2", "two"), result("k1", "one", "error"));
    const [first, second] = work.c1.map((b) => (b.type === "tool" ? b.call : null));
    expect([first?.status, first?.result, second?.status, second?.result]).toEqual(["error", "one", "done", "two"]);
  });

  it("leaves the work alone for a frame it does not know", () => {
    const work = run(delta("a"));
    expect(addWork(work, { type: "data-subagent", data: { subtaskId: "c1" } })).toBe(work);
  });
});

const summary = (text: string): UIMessage => ({ id: "s1", role: "system", parts: [{ type: "data-summary", data: { text } }] }) as UIMessage;

describe("summaries", () => {
  it("shows a summary as a turn of its own, where the conversation was compressed", () => {
    expect(toTurns([user("hi"), reply({ type: "text", text: "yo" }), summary("the gist")], view).at(-1)).toEqual({ type: "summary", text: "the gist" });
  });

  it("can compress a conversation that has a message after its last summary and no question waiting", () => {
    expect(canCompact([user("hi"), reply({ type: "text", text: "yo" })])).toBe(true);
  });

  it("cannot compress an empty conversation, one that was just compressed, or one with a question waiting", () => {
    expect(canCompact([])).toBe(false);
    expect(canCompact([user("hi"), reply({ type: "text", text: "yo" }), summary("S")])).toBe(false);
    expect(canCompact([user("hi"), reply(tool("AskForm", "input-available"))])).toBe(false);
  });
});
