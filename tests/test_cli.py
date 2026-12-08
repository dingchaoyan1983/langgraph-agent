import json

import pytest
from langgraph.errors import GraphRecursionError

from fakes import FakeModel, ai
from lgagent import cli
from lgagent.catalog import McpStatus
from lgagent.cli import authorize, describe, format_status, parse_args, parse_value, render, show, topics
from lgagent.engine import Engine
from lgagent.forms import FormField
from lgagent.topics import TopicCheckFailed
from oauth_helpers import approve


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
        ({"event": "task.stopped", "id": "t1"}, "[task.stopped t1]"),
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


def test_the_private_url_switch_is_off_unless_the_environment_turns_it_on(monkeypatch):
    monkeypatch.delenv("LG_ALLOW_PRIVATE_URLS", raising=False)
    assert cli.allow_private_urls() is False
    monkeypatch.setenv("LG_ALLOW_PRIVATE_URLS", "1")
    assert cli.allow_private_urls() is True
    monkeypatch.setenv("LG_ALLOW_PRIVATE_URLS", "yes")
    assert cli.allow_private_urls() is False


def test_the_needs_auth_event_is_always_shown(capsys):
    render("custom", {"event": "mcp.needs_auth", "server": "demo"}, watch=False)
    assert "! demo needs authorization: /auth demo" in capsys.readouterr().out


def test_a_refusal_is_printed_whatever_watch_says(capsys):
    render("custom", {"event": "topic.blocked", "text": "Only cloud, please."}, watch=True)
    assert "Only cloud, please." in capsys.readouterr().out


async def test_show_tells_the_user_to_send_again_when_the_check_failed(capsys):
    async def stream():
        raise TopicCheckFailed("down")
        yield

    await show(stream(), watch=False)
    assert "send the message again" in capsys.readouterr().out


def engine_with_topics(tmp_path, allowed, topics_text="Cloud questions."):
    (tmp_path / "global").mkdir()
    if topics_text is not None:
        (tmp_path / "global" / "topics.md").write_text(topics_text, encoding="utf-8")
    guard = FakeModel(respond=lambda m: ai(json.dumps({"allowed": allowed, "reason": "because"})))
    return Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), guard_model=guard, root=tmp_path)


async def test_the_topics_command_prints_the_verdict(tmp_path, capsys):
    async with engine_with_topics(tmp_path, False) as engine:
        await topics(engine, "alice", "will it rain?")
    assert "blocked: because" in capsys.readouterr().out


async def test_the_topics_command_says_when_nothing_is_configured_and_when_it_has_no_sentence(tmp_path, capsys):
    async with engine_with_topics(tmp_path, True, None) as engine:
        await topics(engine, "alice", "hi")
        await topics(engine, "alice", "")
    out = capsys.readouterr().out
    assert "no topic restriction is configured" in out and "usage: /topics" in out


def test_formats_the_status_of_each_server():
    items = [McpStatus("weather", False, True, "needs_auth"), McpStatus("mine", True, False, "connected")]
    assert format_status(items).splitlines() == [
        "weather  needs_auth  oauth",
        "mine     connected   personal",
    ]


def test_formats_an_empty_status():
    assert format_status([]) == "no MCP servers"


def engine_with_an_oauth_server(tmp_path, url):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "mcp.json").write_text(json.dumps({"demo": {"transport": "streamable_http", "url": url, "oauth": True}}), encoding="utf-8")
    return Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), root=tmp_path)


async def test_auth_authorizes_with_the_pasted_callback(tmp_path, oauth_url, monkeypatch, capsys):
    async with engine_with_an_oauth_server(tmp_path, oauth_url) as engine:
        seen = []
        original = engine.mcp_authorize

        async def recording(user_id, name):
            seen.append(await original(user_id, name))
            return seen[-1]

        async def pasted(prompt):
            return await approve(seen[-1])

        monkeypatch.setattr(engine, "mcp_authorize", recording)
        monkeypatch.setattr(cli, "ask", pasted)
        await authorize(engine, "alice", "demo")
        assert [s.status for s in await engine.mcp_status("alice")] == ["connected"]
    out = capsys.readouterr().out
    assert seen[0] in out and out.rstrip().endswith("authorized")


async def test_auth_names_a_server_it_does_not_know(tmp_path, capsys):
    async with Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), root=tmp_path) as engine:
        await authorize(engine, "alice", "nope")
    assert "! no OAuth server named 'nope'" in capsys.readouterr().out


async def test_auth_reports_a_pasted_address_that_does_not_work(tmp_path, oauth_url, monkeypatch, capsys):
    async with engine_with_an_oauth_server(tmp_path, oauth_url) as engine:

        async def pasted(prompt):
            return "http://127.0.0.1:8765/callback?error=access_denied"

        monkeypatch.setattr(cli, "ask", pasted)
        await authorize(engine, "alice", "demo")
    assert "! AuthFailed: the server refused: access_denied" in capsys.readouterr().out


async def test_auth_survives_an_unexpected_failure_and_names_only_its_type(tmp_path, monkeypatch, capsys):
    async with Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), root=tmp_path) as engine:

        async def boom(user_id, name):
            raise ValueError("https://x.example/?token=TOPSECRET")

        monkeypatch.setattr(engine, "mcp_authorize", boom)
        await authorize(engine, "alice", "demo")
    out = capsys.readouterr().out
    assert "! ValueError" in out and "TOPSECRET" not in out
