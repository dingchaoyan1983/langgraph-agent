// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ReviewCard } from "./ReviewCard.tsx";

afterEach(cleanup);

const review = { method: "mapping.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };
const proposal = { contentType: "python", content: "output = input" };

it("shows the content type and the content", () => {
  render(<ReviewCard {...proposal} review={review} onApply={async () => true} />);
  expect(screen.getByText("python")).toBeTruthy();
  expect(screen.getByText("output = input")).toBeTruthy();
});

it("hands the content type and the content to the page's method and says it was applied", async () => {
  const onApply = vi.fn().mockResolvedValue(true);
  render(<ReviewCard {...proposal} review={review} onApply={onApply} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("已应用")).toBeTruthy();
  expect(onApply).toHaveBeenCalledWith("mapping.apply", { content_type: "python", content: "output = input" });
});

it("offers no button when no page is connected or the page does not take this content type", () => {
  const { rerender } = render(<ReviewCard {...proposal} onApply={async () => true} />);
  expect(screen.queryByRole("button")).toBeNull();
  rerender(<ReviewCard contentType="json" content="{}" review={review} onApply={async () => true} />);
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText("{}")).toBeTruthy();
});

it("says it was not applied when the user declined on the page", async () => {
  render(<ReviewCard {...proposal} review={review} onApply={async () => false} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("未应用")).toBeTruthy();
});

it("says why when the page could not be reached", async () => {
  render(<ReviewCard {...proposal} review={review} onApply={() => Promise.reject(new Error("no host page is connected"))} />);
  fireEvent.click(screen.getByRole("button", { name: "应用到映射" }));
  expect(await screen.findByText("失败：no host page is connected")).toBeTruthy();
});
