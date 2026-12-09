import type { UIMessage } from "ai";
import { describe, expect, it } from "vitest";
import { errorText, toTurns, type AssistantTurn, type View } from "./transcript.ts";

const view: View = { deltas: {}, needsAuth: [] };
const user = (text: string, ...parts: UIMessage["parts"]): UIMessage => ({ id: "u1", role: "user", parts: [{ type: "text", text }, ...parts] });
const reply = (...parts: unknown[]): UIMessage => ({ id: "a-u1", role: "assistant", parts: parts as UIMessage["parts"] });
const tool = (name: string, state: string, extra: Record<string, unknown> = {}) => ({ type: `tool-${name}`, toolCallId: `c-${name}`, state, input: {}, ...extra });
const lastTurn = (messages: UIMessage[], v: View = view) => toTurns(messages, v).at(-1) as AssistantTurn;

describe("toTurns", () => {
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
    expect(states[0].fields).toEqual([{ key: "city", type: "string", label: "", options: [], custom: false }]);
  });

  it("takes a Subagent's progress from the last snapshot of it, and its words from the live ones", () => {
    const snap = (status: string, toolCount: number) => ({ type: "data-subagent", id: "c-Task", data: { subtaskId: "c-Task", title: "dig", status, toolCount, lastTool: "grep" } });
    const turn = lastTurn([user("go"), reply(tool("Task", "input-available"), snap("running", 0), snap("completed", 2))], { ...view, deltas: { "c-Task": "found it" } });
    expect((turn.blocks[0] as any).call.task).toEqual({ title: "dig", status: "finished", text: "found it", toolCount: 2, lastTool: "grep" });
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
