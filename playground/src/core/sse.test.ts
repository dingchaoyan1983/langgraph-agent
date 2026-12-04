import { describe, expect, it } from "vitest";
import { parseSse } from "./sse.ts";

describe("parseSse", () => {
  it("reads complete frames and keeps the unfinished tail", () => {
    const { events, rest } = parseSse('data: {"type":"a","data":{"n":1}}\n\ndata: {"type":"b"');
    expect(events).toEqual([{ type: "a", data: { n: 1 } }]);
    expect(rest).toBe('data: {"type":"b"');
  });

  it("accepts the CRLF line endings the server sends", () => {
    const { events, rest } = parseSse('data: {"type":"a","data":{}}\r\n\r\ndata: {"type":"b","data":{}}\r\n\r\n');
    expect(events.map((e) => e.type)).toEqual(["a", "b"]);
    expect(rest).toBe("");
  });

  it("ignores the keep-alive comments", () => {
    const { events } = parseSse(': ping - 2026-01-01\r\n\r\ndata: {"type":"a","data":{}}\r\n\r\n');
    expect(events).toHaveLength(1);
  });

  it("accepts a frame with no space after the colon", () => {
    expect(parseSse('data:{"type":"a","data":{}}\n\n').events).toHaveLength(1);
  });

  it("is not fooled by a frame split anywhere", () => {
    const text = 'data: {"type":"a","data":{"t":"é"}}\r\n\r\n';
    for (let cut = 1; cut < text.length; cut++) {
      const first = parseSse(text.slice(0, cut));
      const second = parseSse(first.rest + text.slice(cut));
      expect([...first.events, ...second.events]).toEqual([{ type: "a", data: { t: "é" } }]);
    }
  });
});
