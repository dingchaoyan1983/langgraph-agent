import asyncio
import logging

import pytest

from lgagent import mcp_pool
from lgagent.mcp_config import McpServer, RejectedUrl
from lgagent.mcp_pool import McpPool
from lgagent.tools import Toolset, call_tool
from mcp_helpers import stdio_connection


def server(name, personal=False, connection=None):
    return McpServer(name, connection or stdio_connection(name), personal)


def tool_names(tools):
    return sorted(t.name for t in tools)


@pytest.fixture
async def pool():
    pool = McpPool(allow_private_urls=True)
    yield pool
    await pool.close()


async def call(tools, name, **args):
    return (await call_tool(Toolset(tools), {"id": "c1", "name": name, "args": args})).content


async def test_loads_a_servers_tools_with_the_server_name_as_prefix_and_calls_them(pool):
    tools = await pool.tools("alice", [server("a")], reserved=set())
    assert {"a_echo", "a_whoami", "a_picture"} <= set(tool_names(tools))
    assert await call(tools, "a_echo", text="hi") == "a:hi"


async def test_a_tool_that_returns_an_image_reaches_the_model_as_a_placeholder(pool):
    tools = await pool.tools("alice", [server("a")], reserved=set())
    assert await call(tools, "a_picture") == "[image omitted]"


async def test_tools_with_an_unusable_or_clashing_name_are_skipped_with_a_warning(pool, caplog):
    tools = await pool.tools("alice", [server("a"), server("a_b")], reserved={"a_whoami"})
    names = tool_names(tools)
    assert "a_bad.name" not in names and not any(n.startswith("a_long_") for n in names)
    assert "a_whoami" not in names
    assert names.count("a_b_c") == 1
    assert "a_b_echo" in names and "a_b_whoami" in names
    assert sum("skipped" in r.getMessage() for r in caplog.records) >= 4


async def test_a_users_connection_is_reused_and_other_users_get_their_own(pool):
    first = await pool.tools("alice", [server("a")], reserved=set())
    again = await pool.tools("alice", [server("a")], reserved=set())
    other = await pool.tools("bob", [server("a")], reserved=set())
    assert first[0] is again[0] and first[0] is not other[0]


async def test_a_changed_config_replaces_the_connection(pool):
    old = await pool.tools("alice", [server("a")], reserved=set())
    changed = server("a", connection={**stdio_connection("a"), "env": {"X": "1"}})
    new = await pool.tools("alice", [changed], reserved=set())
    assert old[0] is not new[0]
    assert len(pool._connections) == 1
    assert "a_echo" in tool_names(new)


async def test_a_server_that_cannot_start_is_skipped_and_the_others_still_load(pool, caplog):
    broken = server("broken", connection={"transport": "stdio", "command": "no-such-command-xyz", "args": []})
    tools = await pool.tools("alice", [broken, server("a")], reserved=set())
    assert "a_echo" in tool_names(tools) and not any(n.startswith("broken") for n in tool_names(tools))
    assert any("mcp server broken failed" in r.getMessage() for r in caplog.records)


async def test_a_failed_server_is_not_retried_until_the_cooldown_has_passed(caplog):
    broken = server("broken", connection={"transport": "stdio", "command": "no-such-command-xyz", "args": []})
    for retry_after, attempts in ((60, 1), (0, 2)):
        caplog.clear()
        pool = McpPool(allow_private_urls=True, retry_after=retry_after)
        for _ in range(2):
            assert await pool.tools("alice", [broken], reserved=set()) == []
        await pool.close()
        assert sum("failed" in r.getMessage() for r in caplog.records) == attempts


async def test_a_server_that_never_answers_times_out(caplog):
    async def silent(reader, writer):
        await asyncio.sleep(30)

    listener = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    hung = server("hung", personal=True, connection={"transport": "streamable_http", "url": f"http://127.0.0.1:{port}/mcp"})
    pool = McpPool(allow_private_urls=True, connect_timeout=0.5)
    try:
        assert await pool.tools("alice", [hung], reserved=set()) == []
    finally:
        await pool.close()
        listener.close()
    assert any("mcp server hung failed" in r.getMessage() for r in caplog.records)


async def test_close_stops_every_connection(pool):
    await pool.tools("alice", [server("a")], reserved=set())
    connections = list(pool._connections.values())
    await pool.close()
    assert pool._connections == {} and all(c.task.done() for c in connections)


async def test_a_personal_server_must_pass_the_url_check_and_never_logs_its_headers(caplog):
    mine = server("mine", personal=True, connection={"transport": "streamable_http", "url": "https://127.0.0.1/mcp", "headers": {"Authorization": "TOPSECRET"}})
    pool = McpPool(allow_private_urls=False)
    assert await pool.tools("alice", [mine], reserved=set()) == []
    await pool.close()
    assert any("mcp server mine failed" in r.getMessage() for r in caplog.records)
    assert "TOPSECRET" not in caplog.text


async def test_a_failed_connection_never_logs_the_headers(caplog):
    caplog.set_level(logging.DEBUG)
    dead = server("dead", personal=True, connection={"transport": "streamable_http", "url": "http://127.0.0.1:1/mcp", "headers": {"Authorization": "TOPSECRET"}})
    pool = McpPool(allow_private_urls=True)
    assert await pool.tools("alice", [dead], reserved=set()) == []
    await pool.close()
    assert "TOPSECRET" not in caplog.text


async def test_a_personal_http_server_works(http_server, pool):
    web = server("web", personal=True, connection={"transport": "streamable_http", "url": http_server})
    tools = await pool.tools("alice", [web], reserved=set())
    assert await call(tools, "web_echo", text="hi") == "web:hi"


async def test_concurrent_loads_of_one_server_share_one_connection(http_server, monkeypatch):
    async def slow_check(url, *, allow_private):
        await asyncio.sleep(0.2)

    monkeypatch.setattr(mcp_pool, "check_url", slow_check)
    pool = McpPool(allow_private_urls=False)
    web = server("web", personal=True, connection={"transport": "streamable_http", "url": http_server})
    try:
        first, second = await asyncio.gather(
            pool.tools("alice", [web], reserved=set()), pool.tools("alice", [web], reserved=set())
        )
        assert first[0] is second[0] and len(pool._connections) == 1
    finally:
        await pool.close()


async def test_only_our_own_url_rejections_are_logged_with_their_text(monkeypatch, caplog):
    async def library_failure(url, *, allow_private):
        raise ValueError("https://x.example/mcp?token=TOPSECRET")

    monkeypatch.setattr(mcp_pool, "check_url", library_failure)
    pool = McpPool(allow_private_urls=False)
    mine = server("mine", personal=True, connection={"transport": "streamable_http", "url": "https://x.example/mcp"})
    assert await pool.tools("alice", [mine], reserved=set()) == []
    await pool.close()
    assert "TOPSECRET" not in caplog.text and "ValueError" in caplog.text


async def test_closing_gives_up_on_a_connection_that_ignores_the_stop_signal(monkeypatch):
    class Stuck(mcp_pool._Connection):
        async def _own(self, server):
            self._ready.set_result([])
            await asyncio.sleep(3600)

    monkeypatch.setattr(mcp_pool, "_Connection", Stuck)
    monkeypatch.setattr(mcp_pool, "CLOSE_TIMEOUT", 0.2)
    pool = McpPool(allow_private_urls=True)
    await pool.tools("alice", [server("a")], reserved=set())
    await asyncio.wait_for(pool.close(), 3)


@pytest.mark.parametrize("url", ["https://10.0.0.1/x", "https://127.0.0.1/x", "https://localhost/x", "http://93.184.216.34/x"])
async def test_the_guarded_client_refuses_urls_a_personal_server_may_not_reach(url):
    client = mcp_pool.guarded_client(headers=None, timeout=None, auth=None)
    try:
        with pytest.raises(RejectedUrl):
            await client.get(url)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "personal, allow_private, guarded",
    [(True, False, True), (True, True, False), (False, False, False)],
)
async def test_only_personal_servers_are_guarded_unless_private_urls_are_allowed(personal, allow_private, guarded, monkeypatch):
    created = []

    class Recorder(mcp_pool._Connection):
        def __init__(self, server, auth=None, guarded=False):
            created.append(guarded)
            super().__init__(server, auth, guarded)

    async def allow(url, *, allow_private):
        return None

    monkeypatch.setattr(mcp_pool, "_Connection", Recorder)
    monkeypatch.setattr(mcp_pool, "check_url", allow)
    pool = McpPool(allow_private_urls=allow_private, connect_timeout=0.5)
    try:
        await pool.tools("alice", [server("a", personal=personal, connection={"transport": "streamable_http", "url": "https://127.0.0.1:1/mcp"})], reserved=set())
    finally:
        await pool.close()
    assert created == [guarded]


async def test_a_failing_connection_does_not_remove_a_newer_one_for_the_same_key(monkeypatch):
    class Slow(mcp_pool._Connection):
        async def tools(self, timeout):
            await asyncio.sleep(0.2)
            raise RuntimeError("down")

    monkeypatch.setattr(mcp_pool, "_Connection", Slow)
    pool = McpPool(allow_private_urls=True)
    web = server("a")
    key = ("alice", "a", web.digest)
    newer = object()
    task = asyncio.create_task(pool.tools("alice", [web], reserved=set()))
    await asyncio.sleep(0.05)
    pool._connections[key] = newer  # what a concurrent authorization would have installed
    assert await task == []
    assert pool._connections.get(key) is newer
    pool._connections.clear()
    await pool.close()
