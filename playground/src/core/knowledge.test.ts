import { expect, it } from "vitest";
import { formatSize, isActive, statusText } from "./knowledge.ts";
import type { KnowledgeDocument } from "./types.ts";

const doc = (over: Partial<KnowledgeDocument> = {}): KnowledgeDocument => ({
  id: "d1",
  name: "a.md",
  size: 10,
  status: "ready",
  stage: null,
  progress: { done: 0, total: 0 },
  error: null,
  created_at: 1,
  updated_at: 1,
  ...over,
});

it("calls a document active until it is ready or failed", () => {
  expect(["pending", "indexing", "ready", "failed"].map((status) => isActive(doc({ status: status as KnowledgeDocument["status"] })))).toEqual([true, true, false, false]);
});

it("says what a document is doing, with the count while it embeds", () => {
  expect(statusText(doc({ status: "pending" }))).toBe("等待入库");
  expect(statusText(doc({ status: "indexing", stage: "parsing" }))).toBe("解析中");
  expect(statusText(doc({ status: "indexing", stage: "chunking" }))).toBe("切分中");
  expect(statusText(doc({ status: "indexing", stage: "embedding", progress: { done: 3, total: 21 } }))).toBe("向量化 3/21");
  expect(statusText(doc({ status: "indexing", stage: "embedding", progress: { done: 0, total: 0 } }))).toBe("向量化中");
  expect(statusText(doc({ status: "indexing", stage: "writing" }))).toBe("写入索引");
  expect(statusText(doc())).toBe("可检索");
  expect(statusText(doc({ status: "failed", error: "indexing failed: RuntimeError" }))).toBe("失败：indexing failed: RuntimeError");
});

it("shows sizes in the unit that reads best", () => {
  expect([512, 2048, 5 * 1024 * 1024].map(formatSize)).toEqual(["512 B", "2.0 KB", "5.0 MB"]);
});
