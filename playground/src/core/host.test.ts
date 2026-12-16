import { expect, it } from "vitest";
import { EMPTY, NO_HOST, parseManifest, reviewFor } from "./host.ts";

const review = { method: "mapping.generate.apply", label: "应用到映射", contentTypes: ["python", "jinja"] };

it("keeps what the page declared", () => {
  const raw = { shortcuts: [{ id: "mapping.generate", label: "生成映射", review }] };
  expect(parseManifest(raw)).toEqual(raw);
});

it("drops what is malformed and does not trust the shape", () => {
  const raw = {
    shortcuts: [
      { id: "a", label: "A", review: { method: "m", label: "L", contentTypes: ["python", "", 3] } },
      { id: "", label: "x" },
      { id: "b" },
      "c",
      null,
    ],
  };
  expect(parseManifest(raw)).toEqual({ shortcuts: [{ id: "a", label: "A", review: { method: "m", label: "L", contentTypes: ["python"] } }] });
});

it("keeps a boolean needsPrompt and treats anything else as not declared", () => {
  const raw = { shortcuts: [{ id: "a", label: "A", needsPrompt: true }, { id: "b", label: "B", needsPrompt: false }, { id: "c", label: "C", needsPrompt: "yes" }, { id: "d", label: "D" }] };
  expect(parseManifest(raw).shortcuts.map((s) => s.needsPrompt)).toEqual([true, false, undefined, undefined]);
});

it("keeps a shortcut that declares no usable review, without a review", () => {
  const reviews = [{ label: "L", contentTypes: ["python"] }, { method: "m", contentTypes: ["python"] }, { method: "m", label: "L", contentTypes: [] }, "x"];
  for (const bad of reviews) expect(parseManifest({ shortcuts: [{ id: "a", label: "A", review: bad }] })).toEqual({ shortcuts: [{ id: "a", label: "A" }] });
});

it("finds the review of the first shortcut that takes the content type", () => {
  const manifest = parseManifest({
    shortcuts: [
      { id: "none", label: "N" },
      { id: "a", label: "A", review },
      { id: "b", label: "B", review: { method: "b.apply", label: "B", contentTypes: ["python"] } },
    ],
  });
  expect(reviewFor(manifest, "python")).toEqual(review);
  expect(reviewFor(manifest, "json")).toBeUndefined();
  expect(reviewFor(EMPTY, "python")).toBeUndefined();
});

it("takes anything that is not an object as nothing declared", () => {
  expect(parseManifest(undefined)).toEqual(EMPTY);
  expect(parseManifest("x")).toEqual(EMPTY);
  expect(parseManifest([])).toEqual(EMPTY);
});

it("has no host to call when none is connected", async () => {
  await expect(NO_HOST.call("manifest.get")).rejects.toThrow("no host page is connected");
});
