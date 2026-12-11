// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { CHANNEL, VERSION, connectWindow, createBridge, type Envelope, type Handler } from "./agentBridge.ts";

afterEach(() => vi.useRealTimers());

function pair(a: Record<string, Handler> = {}, b: Record<string, Handler> = {}) {
  const left = createBridge((m) => queueMicrotask(() => void right.receive(m)), a);
  const right = createBridge((m) => queueMicrotask(() => void left.receive(m)), b);
  return { left, right };
}

it("returns what the other side's method returned", async () => {
  const { left } = pair({}, { echo: (p) => ({ got: p }) });
  await expect(left.call("echo", 1)).resolves.toEqual({ got: 1 });
});

it("waits for a slow method when no timeout is asked for", async () => {
  const { left } = pair({}, { slow: () => new Promise((resolve) => setTimeout(() => resolve("done"), 30)) });
  await expect(left.call("slow")).resolves.toBe("done");
});

it("rejects with the message of an error the method threw", async () => {
  const { left } = pair({}, { boom: () => { throw new Error("nope"); } });
  await expect(left.call("boom")).rejects.toThrow("nope");
});

it("rejects a method the other side does not have", async () => {
  const { left } = pair();
  await expect(left.call("missing")).rejects.toThrow("unknown method: missing");
});

it("rejects when the timeout passes first", async () => {
  vi.useFakeTimers();
  const bridge = createBridge(() => {});
  const result = expect(bridge.call("x", undefined, 100)).rejects.toThrow("x timed out");
  await vi.advanceTimersByTimeAsync(100);
  await result;
});

it("runs a notify handler and sends nothing back", async () => {
  const sent: Envelope[] = [];
  const seen: unknown[] = [];
  const bridge = createBridge((m) => void sent.push(m), { ping: (p) => void seen.push(p) });
  await bridge.receive({ channel: CHANNEL, v: VERSION, kind: "notify", method: "ping", payload: 7 });
  expect(seen).toEqual([7]);
  expect(sent).toEqual([]);
});

it("ignores what is not its own: other messages, another version, non-objects", async () => {
  const sent: Envelope[] = [];
  const bridge = createBridge((m) => void sent.push(m), { x: () => 1 });
  await bridge.receive({ type: "webpackOk" });
  await bridge.receive({ channel: CHANNEL, v: 2, kind: "request", id: "1", method: "x" });
  await bridge.receive("text");
  await bridge.receive(null);
  expect(sent).toEqual([]);
});

it("posts to the peer, and takes whoever last wrote as the peer", () => {
  const first = { postMessage: vi.fn() } as unknown as Window;
  const link = connectWindow(first);
  const here = vi.spyOn(window, "postMessage").mockImplementation(() => {});
  link.bridge.notify("a", 1);
  expect(first.postMessage).toHaveBeenCalledWith({ channel: CHANNEL, v: VERSION, kind: "notify", method: "a", payload: 1 }, "*");
  window.dispatchEvent(new MessageEvent("message", { data: { channel: CHANNEL, v: VERSION, kind: "notify", method: "b" }, source: window }));
  link.bridge.notify("a", 2);
  expect(here).toHaveBeenCalledTimes(1);
  link.dispose();
});
