import type { KnowledgeDocument, KnowledgeStage } from "./types.ts";

const STAGE: Record<KnowledgeStage, string> = { parsing: "解析中", chunking: "切分中", embedding: "向量化中", writing: "写入索引" };

/** Still waiting or being indexed, so its state is going to change. */
export const isActive = (doc: KnowledgeDocument): boolean => doc.status === "pending" || doc.status === "indexing";

export function statusText(doc: KnowledgeDocument): string {
  switch (doc.status) {
    case "pending":
      return "等待入库";
    case "ready":
      return "可检索";
    case "failed":
      return `失败：${doc.error ?? "未知原因"}`;
    case "indexing":
      if (doc.stage === "embedding" && doc.progress.total) return `向量化 ${doc.progress.done}/${doc.progress.total}`;
      return STAGE[doc.stage ?? "parsing"];
  }
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
