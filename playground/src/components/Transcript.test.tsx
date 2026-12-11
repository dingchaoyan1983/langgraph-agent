// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Turn } from "../core/transcript.ts";
import { Transcript } from "./Transcript.tsx";

const rendered = vi.hoisted(() => [] as string[]);
vi.mock("streamdown", async () => {
  const { createElement } = await import("react");
  return {
    Streamdown: ({ children }: { children: string }) => {
      rendered.push(children);
      return createElement("div", null, children);
    },
  };
});

beforeEach(() => {
  rendered.length = 0;
});
afterEach(cleanup);

const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {}, hostActions: {}, onApply: async () => false };
const answer = (text: string): Turn => ({ type: "assistant", blocks: [{ type: "text", text }], needsAuth: [] });

it("leaves a turn alone when only a later turn changes", () => {
  const settled = answer("settled answer");
  const { rerender } = render(<Transcript turns={[settled, answer("live 1")]} running actions={actions} />);
  rerender(<Transcript turns={[settled, answer("live 2")]} running actions={actions} />);
  expect(rendered.filter((text) => text === "settled answer")).toHaveLength(1);
  expect(rendered).toContain("live 2");
});

const proposal = (status: "done" | "running"): Turn => ({
  type: "assistant",
  needsAuth: [],
  blocks: [{ type: "tool", call: { id: "c1", name: "ProposeMapping", args: { rule_type: "python", content: "result = input", summary: "s" }, status, result: "ok", kind: "builtin" } }],
});
const declared = { ProposeMapping: { method: "mapping.apply", label: "?????", preview: { summary: "summary", body: "content" } } };

it("offers Apply for a finished call of a tool the host page declared", () => {
  const { getByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={{ ...actions, hostActions: declared }} />);
  expect(getByRole("button", { name: "?????" })).toBeTruthy();
});

it("offers nothing for a call that is not finished or not declared", () => {
  const { queryByRole, rerender } = render(<Transcript turns={[proposal("running")]} running actions={{ ...actions, hostActions: declared }} />);
  expect(queryByRole("button", { name: "?????" })).toBeNull();
  rerender(<Transcript turns={[proposal("done")]} running={false} actions={actions} />);
  expect(queryByRole("button", { name: "?????" })).toBeNull();
});
