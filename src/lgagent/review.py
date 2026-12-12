import ast
import json

from jinja2 import Environment, TemplateSyntaxError
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

MAX_CONTENT_CHARS = 200_000
SHOWN = "Shown to the user for review. Nothing is changed until they accept it."


class ProposeContent(BaseModel):
    """Submit finished content for the user to review before it goes anywhere. It changes nothing by itself: the user decides whether to apply it.
    Use it for content the user should look over, including what other tools or a Skill produced. Send it verbatim and complete, never a fragment.
    Submit one proposal per reply."""

    content_type: str = Field(
        min_length=1,
        max_length=50,
        pattern=r"^[a-z0-9][a-z0-9._+-]*$",
        description="The format of the content, lowercase, for example python, jinja, json, java",
    )
    content: str = Field(max_length=MAX_CONTENT_CHARS, description="The complete content, exactly as it should be applied")


def check_syntax(content_type: str, content: str) -> None:
    """Raise a ValueError the model can read when the content does not even parse. Nothing is run; types without a checker pass."""
    if content_type == "python":
        try:
            ast.parse(content)
        except SyntaxError as err:
            raise ValueError(f"Python syntax error at line {err.lineno}: {err.msg}") from None
    elif content_type == "jinja":
        try:
            Environment().parse(content)
        except TemplateSyntaxError as err:
            raise ValueError(f"Jinja syntax error at line {err.lineno}: {err.message}") from None
    elif content_type == "json":
        try:
            json.loads(content)
        except json.JSONDecodeError as err:
            raise ValueError(f"JSON syntax error at line {err.lineno}: {err.msg}") from None


def _propose(content_type: str, content: str) -> str:
    check_syntax(content_type, content)
    return SHOWN


propose_content = StructuredTool.from_function(func=_propose, name="ProposeContent", description=ProposeContent.__doc__, args_schema=ProposeContent)
