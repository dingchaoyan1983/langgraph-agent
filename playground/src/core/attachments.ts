import type { OutgoingAttachment } from "./types.ts";

// shortcut: these are the engine's defaults (`max_attachments`, `max_attachment_bytes`) and its type lists, copied for a
// pre-check only. The engine is the authority, so change both together.
export const LIMITS = { maxBytes: 5 * 1024 * 1024, maxCount: 5 };
export const IMAGE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
export const TEXT_EXTENSIONS = [".txt", ".md", ".json", ".csv", ".log", ".yaml", ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java"];
export const ACCEPT = [...IMAGE_EXTENSIONS, ...TEXT_EXTENSIONS].join(",");

export function checkFile(file: { name: string; size: number }): string | undefined {
  if (file.size > LIMITS.maxBytes) return `${file.name} 超过 ${LIMITS.maxBytes / 1024 / 1024} MB`;
  const dot = file.name.lastIndexOf(".");
  const extension = dot < 0 ? "" : file.name.slice(dot).toLowerCase();
  if (!IMAGE_EXTENSIONS.includes(extension) && !TEXT_EXTENSIONS.includes(extension)) return `不支持的附件类型：${file.name}`;
  return undefined;
}

export async function readFile(file: File): Promise<OutgoingAttachment> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { name: file.name, data: btoa(binary) };
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
