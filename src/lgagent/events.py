"""Custom events a Run publishes. The task events come while a Subagent works and carry its id; `mcp.needs_auth` carries a server name."""

from typing import TypedDict

TASK_STARTED = "task.started"
TASK_DELTA = "task.delta"
TASK_TOOL_CALL = "task.tool_call"
TASK_TOOL_RESULT = "task.tool_result"
TASK_FINISHED = "task.finished"
TASK_FAILED = "task.failed"
TASK_STOPPED = "task.stopped"  # published by the engine, not by the task: an interrupt cancels the task before it could say so

TASK_LIFECYCLE = {TASK_STARTED, TASK_FINISHED, TASK_FAILED, TASK_STOPPED}

# An MCP server the user must authorize before the Run can use its tools: {"event": MCP_NEEDS_AUTH, "server": name}.
MCP_NEEDS_AUTH = "mcp.needs_auth"

# A message outside the topic restriction was refused: {"event": TOPIC_BLOCKED, "text": the refusal}.
TOPIC_BLOCKED = "topic.blocked"


class TaskEvent(TypedDict, total=False):
    event: str
    id: str
    description: str  # task.started
    text: str  # task.delta
    name: str  # task.tool_call, task.tool_result
    args: dict  # task.tool_call
    content: str  # task.tool_result
    call_id: str  # task.tool_call, task.tool_result: the tool call's id, which pairs a result with its call
    status: str  # task.tool_result: "success" or "error"
    kind: str  # task.tool_call, task.tool_result: builtin, skill, mcp, subagent, form or unknown
    server: str  # task.tool_call, task.tool_result of an MCP tool


def task_event(event: str, subagent_id: str, **fields) -> TaskEvent:
    return {"event": event, "id": subagent_id, **fields}
