// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApplyCard } from "./ApplyCard.tsx";

afterEach(cleanup);

const decl = { method: "mapping.apply", label: "应用到映射", preview: { summary: "summary", body: "content" } };
const args = { rule_type: "python", content: "result = input", summary: "copies the input" };

it("shows the summary and the proposal text", () => {
  render(<ApplyCard decl={decl} args={args} onApply={async () => true} />);
  expect(screen.getByText("copies the input")).toBeTruthy();
  expect(screen.getByText("result = input")).toBeTruthy();
});

it("hands the whole input to the page's method and says it was applied", async () => {
  const onApply = vi.fn().mockResolvedValue(true);
  render(<ApplyCard decl={decl} args={args} onApply={onApply} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("已应用")).toBeTruthy();
  expect(onApply).toHaveBeenCalledWith("mapping.apply", args);
});

it("says it was not applied when the user declined on the page", async () => {
  render(<ApplyCard decl={decl} args={args} onApply={async () => false} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("未应用")).toBeTruthy();
});

it("says why when the page could not be reached", async () => {
  render(<ApplyCard decl={decl} args={args} onApply={() => Promise.reject(new Error("no host page is connected"))} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("失败：no host page is connected")).toBeTruthy();
});
