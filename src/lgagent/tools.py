import asyncio
from dataclasses import dataclass

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .forms import FormField
from .plan import update_plan
from .review import propose_content


TOOLS = [propose_content, update_plan]
TOOL_TIMEOUT = 120.0


@dataclass(frozen=True)
class ToolKind:
    """What a tool is, for whoever watches the Run: a built-in, a Skill, a tool of an MCP server (which one), a Subagent task, a question to the user, or something the model made up."""

    kind: str
    server: str | None = None

    def as_dict(self) -> dict:
        return {"kind": self.kind, **({"server": self.server} if self.server else {})}


BUILTIN = ToolKind("builtin")
SKILL = ToolKind("skill")
SUBAGENT = ToolKind("subagent")
FORM = ToolKind("form")
UNKNOWN = ToolKind("unknown")


class Toolset:
    """The tools one Run may call: the built-ins plus whatever the user's Skills and MCP servers add."""

    def __init__(self, tools: list[BaseTool], notices: list[dict] | None = None):
        self.tools = list(tools)
        self.by_name = {t.name: t for t in self.tools}
        # Events for the user that belong to this Run's start, e.g. an MCP server that needs authorization.
        self.notices = list(notices or [])

    def kind_of(self, name: str, *, subagent: bool = False) -> ToolKind:
        """The kind of the tool a call names. Skill and MCP tools carry theirs in their metadata; a tool without any is built in.
        `Task` and `AskForm` are the main Agent's own; a Subagent has neither, so for it they are made up like any other name."""
        if not subagent and name == Task.__name__:
            return SUBAGENT
        if not subagent and name == AskForm.__name__:
            return FORM
        tool = self.by_name.get(name)
        if tool is None:
            return UNKNOWN
        meta = tool.metadata or {}
        return ToolKind(meta.get("kind", BUILTIN.kind), meta.get("server"))


def _block_text(block) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return f"[{block.get('type', 'content') if isinstance(block, dict) else 'content'} omitted]"


def _text(content) -> str:
    return "\n".join(_block_text(b) for b in content) if isinstance(content, list) else str(content)


def with_kinds(message: AIMessage, toolset: Toolset, *, subagent: bool = False) -> AIMessage:
    """The model's reply with the kind of tool each of its calls names, kept in the conversation: what a call was must not depend on the tools being the same tomorrow."""
    if not message.tool_calls:
        return message
    # shortcut: keyed by call id, so two calls of one reply that share an id share a kind; providers do not repeat ids.
    kinds = {c["id"]: toolset.kind_of(c["name"], subagent=subagent).as_dict() for c in message.tool_calls}
    return message.model_copy(update={"additional_kwargs": {**message.additional_kwargs, "tool_kinds": kinds}})


def kind_of_call(message: AIMessage, call: dict) -> dict:
    """What the Run recorded about a call of this reply: `kind` and, for an MCP tool, `server`. A message stored before it was recorded is unknown."""
    return message.additional_kwargs.get("tool_kinds", {}).get(call["id"], UNKNOWN.as_dict())


def kind_of_result(message: ToolMessage) -> dict:
    return message.additional_kwargs.get("tool_kind", UNKNOWN.as_dict())


async def call_tool(toolset: Toolset, call: dict, timeout: float = TOOL_TIMEOUT) -> ToolMessage:
    """Run one tool call; a failure becomes an error result the model can read, never an exception."""
    tool = toolset.by_name.get(call["name"])
    if tool is None:  # whatever it was called, no tool answered it
        unknown = {"tool_kind": UNKNOWN.as_dict()}
        return ToolMessage(f"Unknown tool: {call['name']}", tool_call_id=call["id"], name=call["name"], status="error", additional_kwargs=unknown)
    kind = {"tool_kind": toolset.kind_of(call["name"]).as_dict()}
    try:
        async with asyncio.timeout(timeout):  # a dead MCP session leaves the call waiting forever
            content, status = _text(await tool.ainvoke(call["args"])), "success"
    except Exception as err:
        content, status = f"Tool failed: {str(err) or type(err).__name__}", "error"
    return ToolMessage(content, tool_call_id=call["id"], name=call["name"], status=status, additional_kwargs=kind)


class Task(BaseModel):
    """Delegate a self-contained task to a subagent and receive its result. The subagent cannot see this conversation."""

    description: str = Field(description="Short title, 3-5 words")
    prompt: str = Field(description="Complete, self-contained instructions for the subagent")


class AskForm(BaseModel):
    """Ask the user questions and wait for the answers. Use it when you need information only the user can provide."""

    fields: list[FormField]
