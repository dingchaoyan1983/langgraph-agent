import type { AttachmentRef, OutgoingAttachment } from "./types.ts";

// shortcut: these are the engine's defaults (`max_attachments`, `max_attachment_bytes`) and its type lists, copied for a
// pre-check only. The engine is the authority, so change both together.
export const LIMITS = { maxBytes: 5 * 1024 * 1024, maxCount: 5 };
export const IMAGE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
export const TEXT_EXTENSIONS = [".txt", ".md", ".json", ".csv", ".log", ".yaml", ".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java"];
export const ACCEPT = [...IMAGE_EXTENSIONS, ...TEXT_EXTENSIONS].join(",");

const extensionOf = (name: string) => {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot).toLowerCase();
};

export function checkFile(file: { name: string; size: number }): string | undefined {
  if (file.size > LIMITS.maxBytes) return `${file.name} 超过 ${LIMITS.maxBytes / 1024 / 1024} MB`;
  const extension = extensionOf(file.name);
  if (!IMAGE_EXTENSIONS.includes(extension) && !TEXT_EXTENSIONS.includes(extension)) return `不支持的附件类型：${file.name}`;
  return undefined;
}

export async function readFile(file: File): Promise<OutgoingAttachment> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { name: file.name, data: btoa(binary) };
}

// shortcut: the engine's own limit for a text preview (`PREVIEW_TEXT_BYTES`), copied; change both together.
const PREVIEW_BYTES = 100 * 1024;

export function mimeOf(name: string): string {
  const extension = extensionOf(name);
  return IMAGE_EXTENSIONS.includes(extension) ? `image/${extension === ".jpg" ? "jpeg" : extension.slice(1)}` : "text/plain";
}

/** A file sent from this page, read from the bytes it was sent with, in the shape `Api.attachment` gives. */
export function localAttachment(file: AttachmentRef, preview = false) {
  const bytes = Uint8Array.from(atob(file.data ?? ""), (c) => c.charCodeAt(0));
  const cut = preview && !file.mime.startsWith("image/") && bytes.length > PREVIEW_BYTES;
  return { blob: new Blob([cut ? bytes.subarray(0, PREVIEW_BYTES) : bytes], { type: file.mime }), contentType: file.mime, truncated: cut };
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
