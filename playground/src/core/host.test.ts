import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest } from "./host.ts";

it("keeps what the page declared", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }],
    actions: { ProposeMapping: { method: "mapping.apply", label: "应用", preview: { summary: "summary", body: "content" } } },
  };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }, { id: "", label: "x" }, { id: "b" }, "c", null],
    actions: { Good: { method: "m", label: "L" }, NoMethod: { label: "L" }, NotAnObject: 3 },
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A" }], actions: { Good: { method: "m", label: "L", preview: {} } } });
});

it("takes anything that is not an object as nothing declared", () => {
  expect(parseManifest(undefined)).toEqual(EMPTY);
  expect(parseManifest("x")).toEqual(EMPTY);
  expect(parseManifest([])).toEqual(EMPTY);
});

it("has no host to call when none is connected", async () => {
  await expect(NO_HOST.call("manifest.get")).rejects.toThrow("no host page is connected");
});
