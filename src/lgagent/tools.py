from langchain_core.tools import tool
from pydantic import BaseModel, Field

from .forms import FormField


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


TOOLS = [add]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}


class Task(BaseModel):
    """Delegate a self-contained task to a subagent and receive its result. The subagent cannot see this conversation."""

    description: str = Field(description="Short title, 3-5 words")
    prompt: str = Field(description="Complete, self-contained instructions for the subagent")


class AskForm(BaseModel):
    """Ask the user questions and wait for the answers. Use it when you need information only the user can provide."""

    fields: list[FormField]
