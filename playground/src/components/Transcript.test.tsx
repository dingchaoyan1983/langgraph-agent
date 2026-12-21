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

const actions = { sessionId: "s1", busy: false, onReply: () => {}, onCancel: () => {}, onAuthorize: () => {}, onApply: async () => false, reviewFor: () => undefined };
const answer = (text: string): Turn => ({ type: "assistant", blocks: [{ type: "text", text }], needsAuth: [] });

it("leaves a turn alone when only a later turn changes", () => {
  const settled = answer("settled answer");
  const { rerender } = render(<Transcript turns={[settled, answer("live 1")]} running actions={actions} />);
  rerender(<Transcript turns={[settled, answer("live 2")]} running actions={actions} />);
  expect(rendered.filter((text) => text === "settled answer")).toHaveLength(1);
  expect(rendered).toContain("live 2");
});

const proposal = (status: "done" | "running", args: Record<string, unknown> = { content_type: "python", content: "output = input" }, name = "ProposeContent"): Turn => ({
  type: "assistant",
  needsAuth: [],
  blocks: [{ type: "tool", call: { id: "c1", name, args, status, result: "ok", kind: "builtin" } }],
});
const review = { method: "mapping.generate.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };
const reviewFor = (type: string) => (review.contentTypes.includes(type) ? review : undefined);

it("shows a finished proposal for review even when no host page is connected", () => {
  const { getByText, queryByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={actions} />);
  expect(getByText("output = input")).toBeTruthy();
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
});

it("offers Apply when the host page takes the content type", () => {
  const { getByRole } = render(<Transcript turns={[proposal("done")]} running={false} actions={{ ...actions, reviewFor }} />);
  expect(getByRole("button", { name: "应用到映射" })).toBeTruthy();
});

it("offers no Apply for a content type the host page does not take", () => {
  const json = { content_type: "json", content: "{}" };
  const { getByText, queryByRole } = render(<Transcript turns={[proposal("done", json)]} running={false} actions={{ ...actions, reviewFor }} />);
  expect(getByText("{}")).toBeTruthy();
  expect(queryByRole("button", { name: "应用到映射" })).toBeNull();
});

it("shows nothing for a proposal still running, and nothing for another tool", () => {
  const { queryByText, rerender } = render(<Transcript turns={[proposal("running")]} running actions={{ ...actions, reviewFor }} />);
  expect(queryByText("output = input")).toBeNull();
  rerender(<Transcript turns={[proposal("done", undefined, "Skill")]} running={false} actions={{ ...actions, reviewFor }} />);
  expect(queryByText("output = input")).toBeNull();
});

it("shows the plan as a checklist with each step's state", () => {
  const steps = [
    { content: "read code", status: "completed" },
    { content: "write fix", status: "in_progress" },
    { content: "run tests", status: "pending" },
  ];
  const { container } = render(<Transcript turns={[proposal("done", { steps }, "UpdatePlan")]} running={false} actions={actions} />);
  const status = [...container.querySelectorAll("li")].map((li) => [li.textContent, li.getAttribute("data-status")]);
  expect(status).toEqual([["☑ read code", "completed"], ["▶ write fix", "in_progress"], ["☐ run tests", "pending"]]);
});