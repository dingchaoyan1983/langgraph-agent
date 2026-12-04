import asyncio

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .forms import FormField


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


TOOLS = [add]
TOOL_TIMEOUT = 120.0


class Toolset:
    """The tools one Run may call: the built-ins plus whatever the user's Skills and MCP servers add."""

    def __init__(self, tools: list[BaseTool], notices: list[dict] | None = None):
        self.tools = list(tools)
        self.by_name = {t.name: t for t in self.tools}
        # Events for the user that belong to this Run's start, e.g. an MCP server that needs authorization.
        self.notices = list(notices or [])


def _block_text(block) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return f"[{block.get('type', 'content') if isinstance(block, dict) else 'content'} omitted]"


def _text(content) -> str:
    return "\n".join(_block_text(b) for b in content) if isinstance(content, list) else str(content)


async def call_tool(toolset: Toolset, call: dict, timeout: float = TOOL_TIMEOUT) -> ToolMessage:
    """Run one tool call; a failure becomes an error result the model can read, never an exception."""
    tool = toolset.by_name.get(call["name"])
    if tool is None:
        return ToolMessage(f"Unknown tool: {call['name']}", tool_call_id=call["id"], name=call["name"], status="error")
    try:
        async with asyncio.timeout(timeout):  # a dead MCP session leaves the call waiting forever
            content, status = _text(await tool.ainvoke(call["args"])), "success"
    except Exception as err:
        content, status = f"Tool failed: {str(err) or type(err).__name__}", "error"
    return ToolMessage(content, tool_call_id=call["id"], name=call["name"], status=status)


class Task(BaseModel):
    """Delegate a self-contained task to a subagent and receive its result. The subagent cannot see this conversation."""

    description: str = Field(description="Short title, 3-5 words")
    prompt: str = Field(description="Complete, self-contained instructions for the subagent")


class AskForm(BaseModel):
    """Ask the user questions and wait for the answers. Use it when you need information only the user can provide."""

    fields: list[FormField]
