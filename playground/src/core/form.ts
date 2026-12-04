import type { FormField } from "./types.ts";

export type Draft = Record<string, unknown>;
export type BuildResult = { ok: true; answer: Record<string, unknown> } | { ok: false; problems: string[] };

const isChoice = (field: FormField, value: unknown) =>
  typeof value === "string" && value.trim() !== "" && (field.custom || field.options.length === 0 || field.options.some((o) => o.value === value));

function valid(field: FormField, value: unknown): boolean {
  switch (field.type) {
    case "string":
      return isChoice(field, value);
    case "integer":
      return Number.isInteger(value);
    case "number":
      return typeof value === "number" && Number.isFinite(value);
    case "boolean":
      return typeof value === "boolean";
    case "multiselect":
      return Array.isArray(value) && value.length > 0 && value.every((v) => field.options.some((o) => o.value === v));
  }
}

/** The answer to a form, or what is wrong with the draft. The engine checks it again; this only saves a round trip. */
export function buildAnswer(fields: FormField[], draft: Draft): BuildResult {
  const problems = fields.filter((f) => !valid(f, draft[f.key])).map((f) => `请填写「${f.label || f.key}」`);
  if (problems.length) return { ok: false, problems };
  return { ok: true, answer: Object.fromEntries(fields.map((f) => [f.key, draft[f.key]])) };
}
