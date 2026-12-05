import { describe, expect, it } from "vitest";
import { ACCEPT, LIMITS, checkFile, formatSize, localAttachment, mimeOf, readFile } from "./attachments.ts";

describe("checkFile", () => {
  it("accepts the images and text files the engine takes", () => {
    for (const name of ["a.png", "a.JPG", "a.jpeg", "a.webp", "a.gif", "n.txt", "n.md", "d.json", "main.py", "x.tsx"]) {
      expect(checkFile({ name, size: 10 })).toBeUndefined();
    }
  });

  it("refuses other types, and files without an extension", () => {
    for (const name of ["a.exe", "a.svg", "a.pdf", "noextension", "archive.tar.gz"]) {
      expect(checkFile({ name, size: 10 })).toContain(name);
    }
  });

  it("refuses a file that is too big", () => {
    expect(checkFile({ name: "a.txt", size: LIMITS.maxBytes })).toBeUndefined();
    expect(checkFile({ name: "big.txt", size: LIMITS.maxBytes + 1 })).toContain("big.txt");
  });

  it("offers the same extensions to the file picker", () => {
    expect(ACCEPT.split(",")).toEqual(expect.arrayContaining([".png", ".txt", ".py"]));
    expect(ACCEPT).not.toContain(".exe");
  });
});

describe("readFile", () => {
  it("reads a file as base64 together with its name", async () => {
    expect(await readFile(new File(["hello"], "n.txt"))).toEqual({ name: "n.txt", data: "aGVsbG8=" });
  });

  it("keeps every byte of a binary file, also a big one", async () => {
    const bytes = Uint8Array.from({ length: 100_000 }, (_, i) => i % 256);
    const { data } = await readFile(new File([bytes], "a.png"));
    expect(Uint8Array.from(Buffer.from(data, "base64"))).toEqual(bytes);
  });
});

describe("a file sent from this page", () => {
  const sent = (name: string, text: string) => ({ id: "", name, mime: mimeOf(name), size: text.length, data: Buffer.from(text).toString("base64") });

  it("is told apart as an image or text by its extension", () => {
    expect([mimeOf("a.PNG"), mimeOf("a.jpg"), mimeOf("a.jpeg"), mimeOf("a.webp"), mimeOf("a.gif"), mimeOf("n.md"), mimeOf("noextension")]).toEqual(["image/png", "image/jpeg", "image/jpeg", "image/webp", "image/gif", "text/plain", "text/plain"]);
  });

  it("is shown from its own bytes", async () => {
    const got = localAttachment(sent("n.txt", "hello"));
    expect([got.contentType, got.truncated, await got.blob.text()]).toEqual(["text/plain", false, "hello"]);
  });

  it("is cut to 100 KB in a preview of text, but not when it is downloaded, and never when it is an image", async () => {
    const big = "x".repeat(100 * 1024 + 5);
    expect([localAttachment(sent("n.txt", big), true).blob.size, localAttachment(sent("n.txt", big), true).truncated]).toEqual([100 * 1024, true]);
    expect(localAttachment(sent("n.txt", big)).blob.size).toBe(big.length);
    expect(localAttachment(sent("a.png", big), true)).toMatchObject({ truncated: false });
  });
});

describe("formatSize", () => {
  it("says how big a file is", () => {
    expect([formatSize(12), formatSize(2048), formatSize(5 * 1024 * 1024)]).toEqual(["12 B", "2.0 KB", "5.0 MB"]);
  });
});
