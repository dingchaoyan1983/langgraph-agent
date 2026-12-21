"""What the HTTP layer sends: each Run as the Vercel AI SDK's UIMessageStream, and the stored conversation as UIMessages."""

import base64
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any

from ai_sdk_stream_python import StreamContext
from ai_sdk_stream_python.events import ToolInputAvailableEvent, ToolInputStartEvent, ToolOutputAvailableEvent, ToolOutputErrorEvent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from .attachments import Attachment
from .compaction import is_summary
from .engine import RunInterrupted
from .events import MCP_NEEDS_AUTH, TASK_DELTA, TASK_FAILED, TASK_FINISHED, TASK_STARTED, TASK_STOPPED, TASK_TOOL_CALL, TASK_TOOL_RESULT, TOPIC_BLOCKED
from .sessions import SessionInfo
from .tools import kind_of_call

# What a Subagent's event says about its state; its tool results say nothing new, so they are not here.
TASK_STATUS = {TASK_STARTED: "running", TASK_TOOL_CALL: "running", TASK_FINISHED: "completed", TASK_FAILED: "failed", TASK_STOPPED: "stopped"}


def reasoning_of(message: BaseMessage) -> str:
    """The reasoning a message carries: OpenAI-compatible services put it in `additional_kwargs`, Bedrock Converse in `reasoning_content` blocks."""
    if text := message.additional_kwargs.get("reasoning_content"):
        return text
    if isinstance(message.content, list):
        return "".join(b["reasoning_content"].get("text", "") for b in message.content if isinstance(b, dict) and b.get("type") == "reasoning_content")
    return ""


class RunStream(StreamContext):
    """One Run's frames. Like the AI SDK's own loop, a step is one model call: its text and its tool calls, then the results.

    shortcut: leans on the library's `_queue` and its `_ensure_*` helpers, which the pinned version (0.4.1) has; look again when it is raised.
    """

    def __init__(self, message_id: str) -> None:
        super().__init__(message_id=message_id)
        self.finish_reason = "stop"
        self.in_agent = False
        self.tasks: dict[str, dict] = {}

    def drain(self) -> list[str]:
        """The frames written since the last drain, as SSE lines."""
        lines = []
        while not self._queue.empty():
            event = self._queue.get_nowait()
            lines.append("data: [DONE]\n\n" if event is None else event.encode())
        return lines

    async def feed(self, mode: str, chunk: Any) -> None:
        if mode == "messages":
            message, meta = chunk
            if meta.get("langgraph_node") == "agent":
                if reasoning := reasoning_of(message):
                    await self.agent_step()
                    await self.write_reasoning(reasoning)
                if message.text:
                    await self.agent_step()
                    await self.write_text(message.text)
        elif mode == "updates":
            for node, update in chunk.items():
                if node != "__metadata__":  # marks results replayed after a resume (e.g. a plan beside an answered form), already sent
                    await self.update(node, update)
        elif mode == "custom":
            await self.event(chunk)
        elif mode == "history":
            await self.carry(chunk)

    async def carry(self, messages: list[BaseMessage]) -> None:
        """What the reply a Run goes on in already holds, for a follower who gets the Run from its start: the client starts the reply over there,
        and a result is not allowed to be the first it reads of its call."""
        reply = history(messages, session_id="")[-1]
        if reply["role"] != "assistant":
            return
        for part in reply["parts"]:
            kind = part["type"]
            if kind == "step-start":
                await self.new_step()
            elif kind == "text":
                await self.write_text(part["text"])
            elif kind == "reasoning":
                await self.write_reasoning(part["text"])
            elif kind == "data-topic-blocked":
                await self.write_data("topic-blocked", part["data"])
            elif kind.startswith("tool-"):
                await self._ensure_text_closed()
                await self._ensure_reasoning_closed()
                call_id = part["toolCallId"]
                self.write_event_to_stream(ToolInputStartEvent(toolCallId=call_id, toolName=kind.removeprefix("tool-")))
                self.write_event_to_stream(ToolInputAvailableEvent(toolCallId=call_id, toolName=kind.removeprefix("tool-"), input=part["input"], providerMetadata=part["callProviderMetadata"]))
                if part["state"] == "output-error":
                    self.write_event_to_stream(ToolOutputErrorEvent(toolCallId=call_id, error=part["errorText"], errorText=part["errorText"]))
                elif part["state"] == "output-available":
                    self.write_event_to_stream(ToolOutputAvailableEvent(toolCallId=call_id, output=part["output"]))

    async def agent_step(self) -> None:
        if not self.in_agent:
            await self.new_step()
            self.in_agent = True

    async def update(self, node: str, update: Any) -> None:
        if node == "__interrupt__":
            self.finish_reason = "tool-calls"  # a Form waits for the user: the answer ends here, and goes on when it is answered
        elif node == "agent":
            last = update["messages"][-1]
            for call in last.tool_calls:
                await self.agent_step()
                await self._ensure_text_closed()
                await self._ensure_reasoning_closed()
                self.write_event_to_stream(ToolInputStartEvent(toolCallId=call["id"], toolName=call["name"]))
                self.write_event_to_stream(
                    ToolInputAvailableEvent(toolCallId=call["id"], toolName=call["name"], input=call["args"], providerMetadata={"lgagent": kind_of_call(last, call)})
                )
        elif node != "guard":  # a refusal reaches the page as topic.blocked, not as the guard's update
            await self._ensure_step_open()
            self.in_agent = False  # the next model call is a step of its own
            for message in update["messages"]:
                if message.status == "error":
                    # The protocol calls this field `errorText`; the library writes `error`, so both go out.
                    self.write_event_to_stream(ToolOutputErrorEvent(toolCallId=message.tool_call_id, error=message.text, errorText=message.text))
                else:
                    self.write_event_to_stream(ToolOutputAvailableEvent(toolCallId=message.tool_call_id, output=message.text))

    async def event(self, chunk: dict) -> None:
        name = chunk["event"]
        if name == TOPIC_BLOCKED:
            await self.new_step()
            await self.write_data("topic-blocked", {"text": chunk["text"]})
            await self.write_text(chunk["text"])
        elif name == MCP_NEEDS_AUTH:
            await self.write_data("mcp-needs-auth", {"server": chunk["server"]}, transient=True)
        elif name == TASK_DELTA:
            await self.write_data("subagent-delta", {"subtaskId": chunk["id"], "text": chunk["text"]}, transient=True)
        elif name == TASK_TOOL_RESULT:
            await self.write_data("subagent-result", {"subtaskId": chunk["id"], "callId": chunk["call_id"], "content": chunk["content"], "status": chunk["status"]}, transient=True)
        elif name in TASK_STATUS:
            task = self.tasks.setdefault(chunk["id"], {"subtaskId": chunk["id"], "title": "", "toolCount": 0})
            if name == TASK_STARTED:
                task["title"] = chunk["description"]
            elif name == TASK_TOOL_CALL:
                task["toolCount"] += 1
                task["lastTool"] = chunk["name"]
                call = {"subtaskId": chunk["id"], "callId": chunk["call_id"], "name": chunk["name"], "args": chunk["args"], "kind": chunk["kind"]}
                await self.write_data("subagent-call", {**call, **({"server": chunk["server"]} if "server" in chunk else {})}, transient=True)
            task["status"] = TASK_STATUS[name]
            await self.write_data("subagent", dict(task), id=chunk["id"])

    async def interrupt(self) -> None:
        await self._ensure_started()  # the library's abort does not write the start a message needs
        await self._ensure_step_closed()
        await self.abort("interrupted")


async def encode(message_id: str, source: AsyncIterator[tuple], *, refusals: tuple[type[Exception], ...], empty_ok: bool = False) -> AsyncIterator[str]:
    """A Run as SSE lines, `[DONE]` last. A refusal before anything came is raised, so the caller can answer it with a plain error;
    any other failure is the last frame, and says only what type it was, because library errors can echo URLs and tokens.
    With `empty_ok`, a Run with nothing to say produces nothing at all."""
    stream = RunStream(message_id)
    seen = False
    try:
        async with aclosing(source):
            async for mode, chunk in source:
                seen = True
                await stream.feed(mode, chunk)
                for line in stream.drain():
                    yield line
        if not seen and empty_ok:
            return
        await stream.finish(stream.finish_reason)
    except RunInterrupted:
        await stream.interrupt()
    except Exception as err:
        if not seen and isinstance(err, refusals):
            raise
        await stream.error(type(err).__name__)
    for line in stream.drain():
        yield line


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def session_json(info: SessionInfo) -> dict:
    return {"id": info.id, "title": info.title, "created_at": _iso(info.created_at), "updated_at": _iso(info.updated_at), "running": info.running}


def _tool_part(message: AIMessage, call: dict, answer: ToolMessage | None) -> dict:
    part = {"type": f"tool-{call['name']}", "toolCallId": call["id"], "input": call["args"], "callProviderMetadata": {"lgagent": kind_of_call(message, call)}}
    if answer is None:
        return {**part, "state": "input-available"}
    if answer.status == "error":
        return {**part, "state": "output-error", "errorText": answer.text}
    return {**part, "state": "output-available", "output": answer.text}


def history(messages: list[BaseMessage], *, session_id: str) -> list[dict]:
    """The stored conversation as the page reads it: each user message, and the one message the Run that answered it made of its steps.
    A call with no result yet (a Form waiting, or a Run cut off) is `input-available`."""
    ui: list[dict] = []
    reply: dict | None = None
    answers = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    for message in messages:
        if isinstance(message, HumanMessage):
            parts: list[dict] = [{"type": "text", "text": message.text}] if message.text else []
            for ref in message.additional_kwargs.get("attachments", []):
                url = f"/sessions/{session_id}/attachments/{ref['id']}"
                parts.append({"type": "file", "url": url, "filename": ref["name"], "mediaType": ref["mime"], "providerMetadata": {"lgagent": {"id": ref["id"], "size": ref["size"]}}})
            ui.append({"id": message.id, "role": "user", "parts": parts})
            reply = None
        elif is_summary(message):
            ui.append({"id": message.id, "role": "system", "parts": [{"type": "data-summary", "data": {"text": message.text}}]})
            reply = None
        elif isinstance(message, AIMessage):
            if reply is None:
                reply = {"id": f"a-{ui[-1]['id'] if ui else 0}", "role": "assistant", "parts": []}
                ui.append(reply)
            reply["parts"].append({"type": "step-start"})
            if message.additional_kwargs.get("blocked"):
                reply["parts"].append({"type": "data-topic-blocked", "data": {"text": message.text}})
            if reasoning := reasoning_of(message):
                reply["parts"].append({"type": "reasoning", "text": reasoning, "state": "done"})
            if message.text:
                reply["parts"].append({"type": "text", "text": message.text})
            reply["parts"].extend(_tool_part(message, call, answers.get(call["id"])) for call in message.tool_calls)
    return ui


class BadMessage(ValueError):
    """A request body that does not hold a user message the engine can take; its text is ours, so it can be shown."""


_DATA_URL = re.compile(r"data:[^,]*;base64,(.*)", re.DOTALL)


def user_message(body: dict) -> tuple[str, list[Attachment]]:
    """The text and the files of the request's last message, which must be the user's. The stored conversation is the engine's: the rest is not read."""
    messages = body.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    if not isinstance(last, dict) or last.get("role") != "user" or not isinstance(last.get("parts"), list):
        raise BadMessage("the last message must be a user message with parts")
    texts, files = [], []
    for part in last["parts"]:
        if not isinstance(part, dict):
            raise BadMessage("a part must be an object")
        if part.get("type") == "text":
            if not isinstance(part.get("text"), str):
                raise BadMessage("text must be a string")
            texts.append(part["text"])
        elif part.get("type") == "file":
            name, url = part.get("filename"), part.get("url")
            found = _DATA_URL.fullmatch(url) if isinstance(url, str) else None
            if not isinstance(name, str) or not found:
                raise BadMessage("a file needs a name and a base64 data URL")
            try:
                files.append(Attachment(name, base64.b64decode(found.group(1), validate=True)))
            except ValueError:  # binascii.Error, or a character that is not ASCII at all
                raise BadMessage(f"attachment {name} is not valid base64") from None
    return "".join(texts), files
