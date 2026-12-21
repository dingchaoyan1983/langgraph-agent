from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

PLAN_TOOL = "UpdatePlan"
UPDATED = "Plan updated and shown to the user."


class PlanStep(BaseModel):
    content: str = Field(min_length=1, pattern=r"\S", description="What this step does, one short sentence")
    status: Literal["pending", "in_progress", "completed"]


class UpdatePlan(BaseModel):
    """Write or update the step list of a task so the user can follow your progress. Use it for any task that needs more than one step or tool call. Send the complete list every time, not only the changed steps.
    Mark exactly one step in_progress while you work on it and completed as soon as it is done."""

    steps: list[PlanStep] = Field(min_length=1, max_length=30)


def _update(steps: list[PlanStep]) -> str:
    if sum(s.status == "in_progress" for s in steps) > 1:
        raise ValueError("Only one step may be in_progress at a time.")
    return UPDATED


update_plan = StructuredTool.from_function(func=_update, name=PLAN_TOOL, description=UpdatePlan.__doc__, args_schema=UpdatePlan)
