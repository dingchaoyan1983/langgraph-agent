import { useState } from "react";
import { buildAnswer, type Draft } from "../core/form.ts";
import type { FormField } from "../core/types.ts";

function Field({ formId, field, value, onChange }: { formId: string; field: FormField; value: unknown; onChange: (v: unknown) => void }) {
  const [own, setOwn] = useState("");
  const name = `${formId}-${field.key}`;
  const head = <div className="field-label">{(field.label || field.key) + (field.required ? "" : "（可选）")}</div>;

  switch (field.type) {
    case "boolean":
      return (
        <div className="form-field">
          {head}
          <label>
            <input type="radio" name={name} checked={value === true} onChange={() => onChange(true)} /> 是
          </label>
          <label>
            <input type="radio" name={name} checked={value === false} onChange={() => onChange(false)} /> 否
          </label>
        </div>
      );
    case "integer":
    case "number":
      return (
        <div className="form-field">
          {head}
          <input
            type="number"
            step={field.type === "integer" ? 1 : "any"}
            value={typeof value === "number" ? value : ""}
            onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
          />
        </div>
      );
    case "multiselect": {
      const chosen = Array.isArray(value) ? (value as string[]) : [];
      return (
        <div className="form-field">
          {head}
          {field.options.map((o) => (
            <label key={o.value}>
              <input
                type="checkbox"
                checked={chosen.includes(o.value)}
                onChange={(e) => onChange(e.target.checked ? [...chosen, o.value] : chosen.filter((v) => v !== o.value))}
              />{" "}
              {o.value}
            </label>
          ))}
        </div>
      );
    }
    default:
      return (
        <div className="form-field">
          {head}
          {field.options.map((o) => (
            <label key={o.value}>
              <input
                type="radio"
                name={name}
                checked={value === o.value}
                onChange={() => {
                  setOwn("");
                  onChange(o.value);
                }}
              />{" "}
              {o.value}
            </label>
          ))}
          {(field.custom || field.options.length === 0) && (
            <input
              type="text"
              placeholder={field.options.length ? "其他（自己写）" : "请输入"}
              value={own}
              onChange={(e) => {
                setOwn(e.target.value);
                onChange(e.target.value);
              }}
            />
          )}
        </div>
      );
  }
}

/** A question the Agent asked the user; the Run waits until it is answered or cancelled. */
export function FormCard({
  callId,
  fields,
  state,
  disabled,
  onSubmit,
  onCancel,
}: {
  callId: string;
  fields: FormField[];
  state: "pending" | "answered" | "cancelled";
  disabled: boolean;
  onSubmit: (answer: Record<string, unknown>) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Draft>({});
  const [problem, setProblem] = useState<string | null>(null);

  if (state !== "pending") return <p className="form-done">{state === "answered" ? "已回答" : "已取消"}</p>;

  const submit = () => {
    const built = buildAnswer(fields, draft);
    if (!built.ok) return setProblem(built.problems.join("；"));
    setProblem(null);
    onSubmit(built.answer);
  };

  return (
    <fieldset className="form-card" disabled={disabled}>
      <legend>Agent 的问题</legend>
      {fields.map((f) => (
        <Field key={f.key} formId={callId} field={f} value={draft[f.key]} onChange={(v) => setDraft((d) => ({ ...d, [f.key]: v }))} />
      ))}
      {problem && <p role="alert">{problem}</p>}
      <div className="row">
        <button type="button" className="primary" onClick={submit}>
          提交回答
        </button>
        <button type="button" onClick={onCancel}>
          取消
        </button>
      </div>
    </fieldset>
  );
}
