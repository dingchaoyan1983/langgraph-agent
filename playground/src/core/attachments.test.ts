import { describe, expect, it } from "vitest";
import { ACCEPT, LIMITS, checkFile, formatSize, readFile } from "./attachments.ts";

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

describe("formatSize", () => {
  it("says how big a file is", () => {
    expect([formatSize(12), formatSize(2048), formatSize(5 * 1024 * 1024)]).toEqual(["12 B", "2.0 KB", "5.0 MB"]);
  });
});
