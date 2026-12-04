"""Custom events a Run publishes while a Subagent works. Every one carries the Subagent id."""

from typing import TypedDict

TASK_STARTED = "task.started"
TASK_DELTA = "task.delta"
TASK_TOOL_CALL = "task.tool_call"
TASK_TOOL_RESULT = "task.tool_result"
TASK_FINISHED = "task.finished"
TASK_FAILED = "task.failed"

TASK_LIFECYCLE = {TASK_STARTED, TASK_FINISHED, TASK_FAILED}


class TaskEvent(TypedDict, total=False):
    event: str
    id: str
    description: str  # task.started
    text: str  # task.delta
    name: str  # task.tool_call, task.tool_result
    args: dict  # task.tool_call
    content: str  # task.tool_result


def task_event(event: str, subagent_id: str, **fields) -> TaskEvent:
    return {"event": event, "id": subagent_id, **fields}
