"""What the HTTP layer sends: Engine items and messages as plain JSON, so clients never see LangGraph's own shapes."""

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


def event(type_: str, **data) -> dict:
    return {"type": type_, "data": data}


def done() -> dict:
    return event("run.done")


def failed(err: Exception) -> dict:
    # Only the type: messages of library errors can echo URLs and tokens.
    return event("run.error", error=type(err).__name__)


def _update(node: str, update) -> list[dict]:
    if node == "__interrupt__":
        return [event("form.requested", **i.value) for i in update]
    messages = update["messages"]
    if node == "agent":
        return [event("tool.call", id=c["id"], name=c["name"], args=c["args"]) for c in messages[-1].tool_calls]
    return [event("tool.result", id=m.tool_call_id, name=m.name, content=m.text, status=m.status) for m in messages]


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


def message_json(message: BaseMessage) -> dict:
    if isinstance(message, HumanMessage):
        return {"role": "user", "text": message.text}
    if isinstance(message, AIMessage):
        calls = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in message.tool_calls]
        return {"role": "assistant", "text": message.text, "tool_calls": calls}
    # A Session holds nothing but these three kinds.
    return {"role": "tool", "id": message.tool_call_id, "name": message.name, "content": message.text, "status": message.status}
