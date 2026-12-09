"""Compression: the summary a user asks for, and how the model reads a Session once it has one."""

import json
import uuid
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from .attachments import AttachmentStore, with_attachments

SUMMARY_PROMPT = (
    "You compress a conversation between a user and an assistant into a summary that takes its place. "
    "Write in the language the user writes in. Keep what the assistant needs to carry on: the user's goals and requests, decisions made, "
    "facts and values learned (names, numbers, paths, identifiers), what was done and what is still open, and the key points of every attached file. "
    "Leave out pleasantries and whatever is no longer needed. If the conversation starts with an earlier summary, fold it into yours. Reply with the summary only."
)
# A tool result is usually the biggest thing in a conversation; the summary needs its gist, not all of it.
TOOL_RESULT_CHARS = 4000


def is_summary(message: BaseMessage) -> bool:
    return isinstance(message, SystemMessage) and bool(message.additional_kwargs.get("summary"))


def summary_message(text: str) -> SystemMessage:
    return SystemMessage(text, id=uuid.uuid4().hex, additional_kwargs={"summary": True})


def window(messages: Sequence[BaseMessage]) -> tuple[SystemMessage | None, list[BaseMessage]]:
    """What the model reads of a Session: its last summary, and the messages after it."""
    start = max((i for i, m in enumerate(messages) if is_summary(m)), default=-1)
    return (messages[start] if start >= 0 else None), list(messages[start + 1 :])


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _render(message: BaseMessage) -> list[dict]:
    if isinstance(message, HumanMessage):
        if isinstance(message.content, str):
            return [_text(f"[user]\n{message.content}")]
        return [_text("[user]"), *message.content]
    if isinstance(message, AIMessage):
        calls = [f"[call {c['name']}] {json.dumps(c['args'], ensure_ascii=False)}" for c in message.tool_calls]
        return [_text("\n".join(filter(None, ["[assistant]", message.text, *calls])))]
    if isinstance(message, ToolMessage):
        result = message.text
        if len(result) > TOOL_RESULT_CHARS:
            result = f"{result[:TOOL_RESULT_CHARS]}…(cut: {len(result)} characters in all)"
        return [_text(f"[result of {message.name}]\n{result}")]
    return []


async def summarize(model: BaseChatModel, messages: Sequence[BaseMessage], store: AttachmentStore) -> str:
    """The conversation from its last summary on, written as one summary. Its files are read as the Agent reads them."""
    earlier, recent = window(messages)
    blocks = [_text(f"[summary of the conversation before]\n{earlier.text}")] if earlier else []
    for message in await with_attachments(recent, store):
        blocks.extend(_render(message))
    # shortcut: the whole conversation goes in one call, so one longer than the model's window fails here; summarize it in pieces if that happens.
    reply = await model.ainvoke([SystemMessage(SUMMARY_PROMPT), HumanMessage(blocks)])
    if not reply.text.strip():
        raise ValueError("the model wrote an empty summary")
    return reply.text.strip()
