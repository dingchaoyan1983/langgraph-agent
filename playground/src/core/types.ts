// The shapes `lgagent serve` sends; see the HTTP section of the README.

export type ToolKindName = "builtin" | "skill" | "mcp" | "subagent" | "form" | "unknown";
export type KindInfo = { kind: ToolKindName; server?: string };

/** `data` (base64) is only on a file sent from this page, which the engine has not yet given an id: its own bytes stand in for it. */
export type AttachmentRef = { id: string; name: string; mime: string; size: number; data?: string };

export type FormOption = { value: string };
export type FormField = {
  key: string;
  type: "string" | "number" | "integer" | "boolean" | "multiselect";
  label: string;
  options: FormOption[];
  custom: boolean;
};
export type FormSpec = { form_id: string; fields: FormField[] };

export type HistoryCall = { id: string; name: string; args: Record<string, unknown> } & KindInfo;
export type HistoryMessage =
  | { role: "user"; text: string; attachments?: AttachmentRef[] }
  | { role: "assistant"; text: string; tool_calls: HistoryCall[]; blocked?: boolean }
  | ({ role: "tool"; id: string; name: string; content: string; status: "success" | "error" } & KindInfo);
export type History = { messages: HistoryMessage[]; form: FormSpec | null; interrupted: boolean };

export type SessionInfo = { id: string; title: string; created_at: string; updated_at: string; running: boolean };
export type SessionPage = { sessions: SessionInfo[]; next_cursor: string | null };

export type McpStatusName = "connected" | "idle" | "needs_auth" | "failed";
export type McpServer = { name: string; personal: boolean; oauth: boolean; status: McpStatusName };

/** What the engine needs to add a personal MCP server. */
export type NewMcpServer = {
  name: string;
  url: string;
  headers?: Record<string, string>;
  oauth?: true | { scope?: string; client_id?: string; client_secret?: string };
};

export type OutgoingAttachment = { name: string; data: string };

/** One frame of an SSE stream: `{"type": ..., "data": {...}}`. */
export type WireEvent = { type: string; data: Record<string, any> };
