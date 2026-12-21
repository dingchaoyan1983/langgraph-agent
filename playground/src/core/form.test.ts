import { describe, expect, it } from "vitest";
import { buildAnswer } from "./form.ts";
import type { FormField } from "./types.ts";

const field = (over: Partial<FormField> & Pick<FormField, "key" | "type">): FormField => ({ label: "", options: [], custom: false, required: true, ...over });

describe("buildAnswer", () => {
  it("builds an answer with a value of the right type for each field", () => {
    const fields = [
      field({ key: "city", type: "string", label: "City" }),
      field({ key: "age", type: "integer" }),
      field({ key: "height", type: "number" }),
      field({ key: "ok", type: "boolean" }),
      field({ key: "tags", type: "multiselect", options: [{ value: "a" }, { value: "b" }] }),
    ];
    const draft = { city: "Paris", age: 30, height: 1.75, ok: false, tags: ["a"] };
    expect(buildAnswer(fields, draft)).toEqual({ ok: true, answer: draft });
  });

  it("names every field that is missing or wrong, by its label or else its key", () => {
    const fields = [field({ key: "city", type: "string", label: "City" }), field({ key: "age", type: "integer" }), field({ key: "ok", type: "boolean" })];
    const result = buildAnswer(fields, { city: "  ", age: 1.5 });
    expect(result.ok).toBe(false);
    expect(!result.ok && result.problems).toEqual(["City", "age", "ok"].map((name) => expect.stringContaining(name)));
  });

  it("only takes a choice that is on offer, unless the field allows its own", () => {
    const choice = field({ key: "size", type: "string", options: [{ value: "S" }, { value: "L" }] });
    expect(buildAnswer([choice], { size: "M" }).ok).toBe(false);
    expect(buildAnswer([choice], { size: "L" }).ok).toBe(true);
    expect(buildAnswer([{ ...choice, custom: true }], { size: "M" }).ok).toBe(true);
  });

  it("wants at least one choice from a multiselect, all of them on offer", () => {
    const tags = field({ key: "tags", type: "multiselect", options: [{ value: "a" }, { value: "b" }] });
    expect(buildAnswer([tags], { tags: [] }).ok).toBe(false);
    expect(buildAnswer([tags], { tags: ["z"] }).ok).toBe(false);
    expect(buildAnswer([tags], { tags: ["a", "b"] }).ok).toBe(true);
  });

  it("lets an optional field stay empty and leaves it out of the answer", () => {
    const fields = [field({ key: "city", type: "string" }), field({ key: "keyword", type: "string", required: false }), field({ key: "tags", type: "multiselect", options: [{ value: "a" }], required: false })];
    expect(buildAnswer(fields, { city: "Paris", keyword: "  ", tags: [] })).toEqual({ ok: true, answer: { city: "Paris" } });
    expect(buildAnswer(fields, { city: "Paris", keyword: "x" })).toEqual({ ok: true, answer: { city: "Paris", keyword: "x" } });
    expect(buildAnswer(fields, { keyword: "x" }).ok).toBe(false);
    expect(buildAnswer([field({ key: "size", type: "string", options: [{ value: "S" }], required: false })], { size: "M" }).ok).toBe(false);
  });

  it("refuses numbers that are not finite", () => {
    expect(buildAnswer([field({ key: "n", type: "number" })], { n: Number.NaN }).ok).toBe(false);
    expect(buildAnswer([field({ key: "n", type: "number" })], { n: Number.POSITIVE_INFINITY }).ok).toBe(false);
  });
});
