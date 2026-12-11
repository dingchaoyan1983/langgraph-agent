import ast
from typing import Literal

from jinja2 import Environment, TemplateSyntaxError
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

MAX_MAPPING_CHARS = 200_000
SHOWN = "Shown to the user as a proposal. It is not applied to the page until they accept it."


class ProposeMapping(BaseModel):
    """Submit a mapping for the user to review. It does not change the page: the user decides whether to apply it.
    Always send the complete mapping, never a fragment. Submit one proposal per reply."""

    rule_type: Literal["python", "jinja"]
    content: str = Field(max_length=MAX_MAPPING_CHARS, description="The complete mapping text for the rule type")
    summary: str = Field(description="One or two sentences: what the mapping does and what it assumes")


def check_syntax(rule_type: str, content: str) -> None:
    """Raise a ValueError the model can read when the mapping does not even parse. Nothing is run."""
    if rule_type == "python":
        try:
            ast.parse(content)
        except SyntaxError as err:
            raise ValueError(f"Python syntax error at line {err.lineno}: {err.msg}") from None
    else:
        try:
            Environment().parse(content)
        except TemplateSyntaxError as err:
            raise ValueError(f"Jinja syntax error at line {err.lineno}: {err.message}") from None


def _propose(rule_type: str, content: str, summary: str) -> str:
    check_syntax(rule_type, content)
    return SHOWN


propose_mapping = StructuredTool.from_function(func=_propose, name="ProposeMapping", description=ProposeMapping.__doc__, args_schema=ProposeMapping)
