import pytest
from langgraph.errors import GraphRecursionError

from lgagent.cli import describe, parse_args, parse_value, show
from lgagent.forms import FormField


@pytest.mark.parametrize(
    ("type", "raw", "expected"),
    [
        ("string", "hi", "hi"),
        ("integer", "3", 3),
        ("number", "1.5", 1.5),
        ("boolean", "Yes", True),
        ("boolean", "no", False),
        ("multiselect", "a, b,,c", ["a", "b", "c"]),
    ],
)
def test_parses_terminal_input_by_field_type(type, raw, expected):
    assert parse_value(FormField(key="k", type=type), raw) == expected


def test_rejects_an_unreadable_integer():
    with pytest.raises(ValueError):
        parse_value(FormField(key="k", type="integer"), "x")


@pytest.mark.parametrize(
    ("chunk", "expected"),
    [
        ({"event": "task.started", "id": "t1", "description": "adder"}, "[task.started t1] adder"),
        ({"event": "task.finished", "id": "t1"}, "[task.finished t1]"),
        ({"event": "task.delta", "id": "t1", "text": "hi"}, "[task.delta t1] hi"),
        ({"event": "task.tool_call", "id": "t1", "name": "add", "args": {"a": 1}}, "[task.tool_call t1] add {'a': 1}"),
        ({"event": "task.tool_result", "id": "t1", "name": "add", "content": "3"}, "[task.tool_result t1] add: 3"),
    ],
)
def test_describes_subagent_events_with_their_id(chunk, expected):
    assert describe(chunk) == expected


@pytest.mark.parametrize("error", [TimeoutError(), GraphRecursionError("limit")])
async def test_show_reports_a_run_that_hit_a_limit_instead_of_crashing(error, capsys):
    async def stream():
        raise error
        yield

    await show(stream(), watch=False)
    assert f"! run stopped: {type(error).__name__}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv, expected",
    [([], ("default", "default")), (["s1"], ("s1", "default")), (["s1", "--user", "bob"], ("s1", "bob"))],
)
def test_parses_the_session_and_the_user(argv, expected):
    assert parse_args(argv) == expected
