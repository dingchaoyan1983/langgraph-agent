// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Composer } from "./Composer.tsx";

afterEach(cleanup);

const base = { running: false, onSend: async () => true, onStop: () => {}, onCompact: () => {}, canCompact: false, compacting: false };
const shortcuts = [
  { id: "mapping.generate", label: "生成映射" },
  { id: "mapping.revise", label: "修改当前映射" },
];
const pressed = (name: string) => (screen.getByRole("button", { name }) as HTMLButtonElement).getAttribute("aria-pressed");
const sendButton = () => screen.getByRole("button", { name: "发送" }) as HTMLButtonElement;
const type = (text: string) => fireEvent.change(screen.getByLabelText("消息"), { target: { value: text } });

it("selects a shortcut on one click and drops it on the next, one at a time", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(pressed("生成映射")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect([pressed("生成映射"), pressed("修改当前映射")]).toEqual(["false", "true"]);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect(pressed("修改当前映射")).toBe("false");
});

it("sends the selected shortcut together with what was typed, and lets the shortcut go afterwards", async () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  type("把 clientId 也映射上");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("把 clientId 也映射上", [], "mapping.revise");
  await waitFor(() => expect(pressed("修改当前映射")).toBe("false"));
});

it("can send a selected shortcut with nothing typed, and cannot send nothing at all", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  expect(sendButton().disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(sendButton().disabled).toBe(false);
});

it("keeps the shortcut and the text when the message was not taken", async () => {
  const onSend = vi.fn().mockResolvedValue(false);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  type("先试试");
  fireEvent.click(sendButton());
  await waitFor(() => expect((screen.getByLabelText("消息") as HTMLTextAreaElement).value).toBe("先试试"));
  expect(pressed("生成映射")).toBe("true");
});

it("sends without a shortcut when none is selected, and ignores one that is no longer offered", () => {
  const onSend = vi.fn().mockResolvedValue(true);
  const { rerender } = render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  rerender(<Composer {...base} onSend={onSend} shortcuts={[]} />);
  type("hello");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("hello", [], undefined);
});

it("does not let a shortcut be picked while a Run is going, and shows no row when there are none", () => {
  const { container, rerender } = render(<Composer {...base} running shortcuts={shortcuts} />);
  expect((screen.getByRole("button", { name: "生成映射" }) as HTMLButtonElement).disabled).toBe(true);
  rerender(<Composer {...base} />);
  expect(container.querySelector(".shortcuts")).toBeNull();
});
