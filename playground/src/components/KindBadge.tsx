import type { ToolKindName } from "../core/types.ts";

const LABEL: Record<ToolKindName, string> = {
  builtin: "内置",
  skill: "Skill",
  mcp: "MCP",
  subagent: "Subagent",
  form: "提问",
  unknown: "未知",
};

/** What kind of tool a call was; an MCP tool also says which server it came from. */
export function KindBadge({ kind, server }: { kind: ToolKindName; server?: string }) {
  return (
    <span className={`badge kind-${kind}`} title={server ? `MCP 服务 ${server}` : LABEL[kind]}>
      {LABEL[kind]}
      {server && <b>{server}</b>}
    </span>
  );
}
