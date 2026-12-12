import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest } from "./host.ts";

it("keeps what the page declared", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }],
    review: { method: "mapping.apply", label: "应用", contentTypes: ["python", "jinja"] },
  };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [{ id: "a", label: "A" }, { id: "", label: "x" }, { id: "b" }, "c", null],
    review: { method: "m", label: "L", contentTypes: ["python", "", 3] },
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A" }], review: { method: "m", label: "L", contentTypes: ["python"] } });
});

it("declares no review without a method, a label or a content type", () => {
  const reviews = [{ label: "L", contentTypes: ["python"] }, { method: "m", contentTypes: ["python"] }, { method: "m", label: "L", contentTypes: [] }, "x"];
  for (const review of reviews) expect(parseManifest({ shortcuts: [], review })).toEqual({ shortcuts: [] });
});

it("takes anything that is not an object as nothing declared", () => {
  expect(parseManifest(undefined)).toEqual(EMPTY);
  expect(parseManifest("x")).toEqual(EMPTY);
  expect(parseManifest([])).toEqual(EMPTY);
});

it("has no host to call when none is connected", async () => {
  await expect(NO_HOST.call("manifest.get")).rejects.toThrow("no host page is connected");
});
