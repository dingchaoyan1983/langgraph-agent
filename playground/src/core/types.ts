import type { UIMessage } from "ai";

// The shapes `lgagent serve` sends; see the HTTP section of the README.

export type ToolKindName = "builtin" | "skill" | "mcp" | "subagent" | "form" | "unknown";
export type KindInfo = { kind: ToolKindName; server?: string };

/** `data` (base64) is only on a file sent from this page, which the engine has yet to give an id: its own bytes stand in for it. */
export type AttachmentRef = { id: string; name: string; mime: string; size: number; data?: string };

export type FormOption = { value: string };
export type FormField = {
  key: string;
  type: "string" | "number" | "integer" | "boolean" | "multiselect";
  label: string;
  options: FormOption[];
  custom: boolean;
  required: boolean;
};

/** The stored conversation: the user's messages, each with the one message its Run made; `interrupted` says a Run left calls without a result. */
export type History = { messages: UIMessage[]; interrupted: boolean };

/** One `data-subagent` part: a Subagent's progress, small enough to be sent again on every change. */
export type SubagentSnapshot = {
  subtaskId: string;
  title: string;
  status: "running" | "completed" | "failed" | "stopped";
  toolCount: number;
  lastTool?: string;
};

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

export type KnowledgeStatus = "pending" | "indexing" | "ready" | "failed";
export type KnowledgeStage = "parsing" | "chunking" | "embedding" | "writing";
/** A document of the user's knowledge base, as `GET /knowledge/documents` lists it; `progress` counts the chunks embedded so far. */
export type KnowledgeDocument = {
  id: string;
  name: string;
  size: number;
  status: KnowledgeStatus;
  stage: KnowledgeStage | null;
  progress: { done: number; total: number };
  error: string | null;
  created_at: number;
  updated_at: number;
};
