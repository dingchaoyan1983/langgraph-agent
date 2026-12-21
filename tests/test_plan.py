import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine
from lgagent.graph import AGENT_PROMPT
from lgagent.plan import UPDATED, update_plan
from lgagent.tools import TOOLS, Toolset, call_tool


async def plan(*steps):
    args = {"steps": [{"content": c, "status": s} for c, s in steps]}
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "UpdatePlan", "args": args})


async def test_a_plan_is_accepted():
    message = await plan(("read code", "completed"), ("write fix", "in_progress"), ("run tests", "pending"))
    assert (message.status, message.content) == ("success", UPDATED)


async def test_two_steps_in_progress_is_told_to_the_model():
    message = await plan(("a", "in_progress"), ("b", "in_progress"))
    assert message.status == "error" and "one step" in message.content.lower()


async def test_an_empty_plan_or_blank_step_is_rejected():
    assert (await plan()).status == "error"
    assert (await plan(("  ", "pending"))).status == "error"


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


async def test_a_subagent_is_not_offered_the_plan_tool(db):
    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        return ai("done") if isinstance(messages[-1], ToolMessage) else calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    model = FakeModel(respond=respond)
    async with Engine.open(db, model) as engine:
        async for _ in engine.send("s1", "go", user_id="alice"):
            pass
    offered = [set(b) for b in model.bound]
    assert "UpdatePlan" in offered[0]
    assert any("UpdatePlan" not in b and "Task" not in b for b in offered)
    assert not any("UpdatePlan" in b and "Task" not in b for b in offered)


def test_the_prompt_asks_for_a_plan_on_every_multi_step_task():
    assert "UpdatePlan" in AGENT_PROMPT
    assert "any task with more than one step" in AGENT_PROMPT
    assert "mark each step completed as soon as it is done" in AGENT_PROMPT


def test_the_plan_tool_does_not_tell_the_model_to_skip_it():
    assert "more than one step" in update_plan.description
    assert "Skip" not in update_plan.description

