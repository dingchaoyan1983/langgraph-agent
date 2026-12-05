"""What the HTTP layer sends: Engine items and messages as plain JSON, so clients never see LangGraph's own shapes."""

from datetime import UTC, datetime

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from .sessions import SessionInfo
from .tools import kind_of_call, kind_of_result


def event(type_: str, **data) -> dict:
    return {"type": type_, "data": data}


def done() -> dict:
    return event("run.done")


def interrupted() -> dict:
    return event("run.interrupted")


def failed(err: Exception) -> dict:
    # Only the type: messages of library errors can echo URLs and tokens.
    return event("run.error", error=type(err).__name__)


def _update(node: str, update) -> list[dict]:
    if node == "__interrupt__":
        return [event("form.requested", **i.value) for i in update]
    if node == "guard":
        return []  # a refusal reaches clients as topic.blocked; its update holds no tool call or result
    messages = update["messages"]
    if node == "agent":
        last = messages[-1]
        return [event("tool.call", id=c["id"], name=c["name"], args=c["args"], **kind_of_call(last, c)) for c in last.tool_calls]
    return [event("tool.result", id=m.tool_call_id, name=m.name, content=m.text, status=m.status, **kind_of_result(m)) for m in messages]


def to_events(mode: str, chunk) -> list[dict]:
    """The events for one item of `Engine.send` and its siblings."""
    match mode:
        case "messages":
            message, meta = chunk
            return [event("text.delta", text=message.text)] if meta.get("langgraph_node") == "agent" and message.text else []
        case "updates":
            return [e for node, update in chunk.items() for e in _update(node, update)]
        case "custom":
            return [event(chunk["event"], **{k: v for k, v in chunk.items() if k != "event"})]
    return []


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def session_json(info: SessionInfo) -> dict:
    return {"id": info.id, "title": info.title, "created_at": _iso(info.created_at), "updated_at": _iso(info.updated_at), "running": info.running}


def message_json(message: BaseMessage) -> dict:
    if isinstance(message, HumanMessage):
        files = message.additional_kwargs.get("attachments")
        return {"role": "user", "text": message.text, **({"attachments": files} if files else {})}
    if isinstance(message, AIMessage):
        calls = [{"id": c["id"], "name": c["name"], "args": c["args"], **kind_of_call(message, c)} for c in message.tool_calls]
        return {"role": "assistant", "text": message.text, "tool_calls": calls, **({"blocked": True} if message.additional_kwargs.get("blocked") else {})}
    # A Session holds nothing but these three kinds.
    return {"role": "tool", "id": message.tool_call_id, "name": message.name, "content": message.text, "status": message.status, **kind_of_result(message)}
