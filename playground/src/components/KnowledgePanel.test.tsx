// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HttpError } from "../core/api.ts";
import type { KnowledgeDocument } from "../core/types.ts";
import { type KnowledgeApi, KnowledgePanel } from "./KnowledgePanel.tsx";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const doc = (over: Partial<KnowledgeDocument> = {}): KnowledgeDocument => ({
  id: "d1",
  name: "notes.md",
  size: 2048,
  status: "ready",
  stage: null,
  progress: { done: 0, total: 0 },
  error: null,
  created_at: 1,
  updated_at: 1,
  ...over,
});

const fake = (over: Partial<KnowledgeApi> = {}): KnowledgeApi => ({
  knowledgeList: vi.fn().mockResolvedValue([]),
  knowledgeUpload: vi.fn().mockResolvedValue(doc()),
  knowledgeRetry: vi.fn().mockResolvedValue(doc({ status: "pending" })),
  knowledgeRemove: vi.fn().mockResolvedValue(undefined),
  ...over,
});

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

it("lists the documents with their size and state", async () => {
  render(<KnowledgePanel api={fake({ knowledgeList: vi.fn().mockResolvedValue([doc()]) })} />);
  expect(await screen.findByText("notes.md")).toBeTruthy();
  expect(screen.getByText("2.0 KB · 可检索")).toBeTruthy();
});

it("says so when there are no documents", async () => {
  render(<KnowledgePanel api={fake()} />);
  expect(await screen.findByText("还没有文档。")).toBeTruthy();
});

it("polls while a document is being indexed and stops once none is", async () => {
  const knowledgeList = vi
    .fn()
    .mockResolvedValueOnce([doc({ status: "indexing", stage: "embedding", progress: { done: 3, total: 21 } })])
    .mockResolvedValue([doc()]);
  render(<KnowledgePanel api={fake({ knowledgeList })} pollMs={50} />);
  expect(await screen.findByText("2.0 KB · 向量化 3/21")).toBeTruthy();
  expect(screen.getByRole("progressbar", { name: "入库 notes.md" }).getAttribute("value")).toBe("3");
  expect(await screen.findByText("2.0 KB · 可检索")).toBeTruthy();
  const calls = knowledgeList.mock.calls.length;
  await wait(200);
  expect(knowledgeList.mock.calls.length).toBe(calls);
});

it("shows the upload's progress and lists the document afterwards", async () => {
  let release = () => {};
  const knowledgeUpload = vi.fn(async (_file: File, onProgress: (fraction: number) => void) => {
    onProgress(0.5);
    await new Promise<void>((resolve) => (release = resolve));
    return doc({ name: "a.md", status: "pending" });
  });
  const knowledgeList = vi.fn().mockResolvedValue([]);
  render(<KnowledgePanel api={fake({ knowledgeUpload, knowledgeList })} />);
  await screen.findByText("还没有文档。");
  fireEvent.change(screen.getByLabelText("上传文档"), { target: { files: [new File(["x"], "a.md")] } });
  const bar = await screen.findByRole("progressbar", { name: "上传 a.md" });
  expect(bar.getAttribute("value")).toBe("0.5");
  release();
  await waitFor(() => expect(screen.queryByRole("progressbar", { name: "上传 a.md" })).toBeNull());
  expect(knowledgeList.mock.calls.length).toBeGreaterThan(1);
});

it("tells the user why an upload was refused", async () => {
  const knowledgeUpload = vi.fn().mockRejectedValue(new HttpError(400, "document a.exe is not a supported type (txt, md, pdf, docx)"));
  render(<KnowledgePanel api={fake({ knowledgeUpload })} />);
  await screen.findByText("还没有文档。");
  fireEvent.change(screen.getByLabelText("上传文档"), { target: { files: [new File(["x"], "a.exe")] } });
  expect((await screen.findByRole("alert")).textContent).toContain("a.exe：document a.exe is not a supported type");
});

it("retries a failed document and deletes one after the user confirms", async () => {
  const api = fake({ knowledgeList: vi.fn().mockResolvedValue([doc({ status: "failed", error: "indexing failed: RuntimeError" })]) });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<KnowledgePanel api={api} />);
  expect(await screen.findByText("2.0 KB · 失败：indexing failed: RuntimeError")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "重试 notes.md" }));
  await waitFor(() => expect(api.knowledgeRetry).toHaveBeenCalledWith("d1"));
  fireEvent.click(screen.getByRole("button", { name: "删除 notes.md" }));
  await waitFor(() => expect(api.knowledgeRemove).toHaveBeenCalledWith("d1"));
});

it("does not delete when the user does not confirm", async () => {
  const api = fake({ knowledgeList: vi.fn().mockResolvedValue([doc()]) });
  vi.spyOn(window, "confirm").mockReturnValue(false);
  render(<KnowledgePanel api={api} />);
  fireEvent.click(await screen.findByRole("button", { name: "删除 notes.md" }));
  expect(api.knowledgeRemove).not.toHaveBeenCalled();
});

it("says the knowledge base is off when the engine answers 503", async () => {
  render(<KnowledgePanel api={fake({ knowledgeList: vi.fn().mockRejectedValue(new HttpError(503, "the knowledge base is not configured")) })} />);
  expect(await screen.findByText(/知识库未启用/)).toBeTruthy();
  expect(screen.queryByLabelText("上传文档")).toBeNull();
});

it("stops polling when the list cannot be fetched, and says so once", async () => {
  const knowledgeList = vi
    .fn()
    .mockResolvedValueOnce([doc({ status: "indexing", stage: "parsing" })])
    .mockRejectedValue(new HttpError(500, "500 Internal Server Error"));
  render(<KnowledgePanel api={fake({ knowledgeList })} pollMs={20} />);
  expect((await screen.findByRole("alert")).textContent).toContain("500 Internal Server Error");
  const calls = knowledgeList.mock.calls.length;
  await wait(150);
  expect(knowledgeList.mock.calls.length).toBe(calls);
});
