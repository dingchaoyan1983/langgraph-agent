import asyncio
import signal
import sys

import httpx
import pytest
import uvicorn
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from http_helpers import user_message
from lgagent import cli
from lgagent.engine import Engine
from lgagent.server import Server, create_app, parse_args


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


def test_serve_listens_on_loopback_by_default_and_derives_its_public_url(monkeypatch):
    monkeypatch.delenv("LG_PUBLIC_URL", raising=False)
    args = parse_args([])
    assert (args.host, args.port, args.public_url) == ("127.0.0.1", 8000, "http://127.0.0.1:8000")
    assert parse_args(["--port", "9000"]).public_url == "http://127.0.0.1:9000"


def test_the_public_url_comes_from_the_flag_then_the_environment(monkeypatch):
    monkeypatch.setenv("LG_PUBLIC_URL", "https://env.example/")
    assert parse_args([]).public_url == "https://env.example"
    assert parse_args(["--public-url", "https://flag.example//"]).public_url == "https://flag.example"


def test_the_serve_subcommand_is_dispatched(monkeypatch):
    seen = []
    monkeypatch.setattr("lgagent.server.run", seen.append)
    monkeypatch.setattr(sys, "argv", ["lgagent", "serve", "--port", "9"])
    cli.run()
    assert seen == [["--port", "9"]]


def test_a_stop_signal_stops_the_server_and_a_second_one_forces_it():
    server = Server(uvicorn.Config(lambda *a: None))
    server.handle_exit(signal.SIGINT, None)
    assert server.should_exit and not server.force_exit
    server.handle_exit(signal.SIGINT, None)
    assert server.force_exit


async def test_a_client_leaving_does_not_stop_the_run(db):
    """Over a real socket, so the stream is incremental and the client can really disconnect."""

    def respond(messages):
        if is_subagent(messages):
            return ai("sub done")
        if isinstance(messages[-1], ToolMessage):
            return ai("all done")
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond, subagent_delay=1.0)) as engine:
        server = uvicorn.Server(uvicorn.Config(create_app(engine), host="127.0.0.1", port=0, log_level="warning"))
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"X-User-Id": "alice"}) as http:
                async with http.stream("POST", "/sessions/s1/messages", json=user_message("go")) as response:
                    assert response.headers["content-type"].startswith("text/event-stream")
                    lines = []
                    async for line in response.aiter_lines():
                        lines.append(line)
                        if '"type":"data-subagent"' in line:
                            break  # leaving while the Subagent is still working
                async with asyncio.timeout(10):
                    while "all done" not in str((await http.get("/sessions/s1/messages")).json()["messages"][-1]):
                        await asyncio.sleep(0.1)
        finally:
            server.should_exit = True
            await serving
        assert any('"type":"data-subagent"' in line for line in lines)
