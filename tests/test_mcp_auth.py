import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from langchain_core.messages import ToolMessage
from mcp.shared.auth import OAuthToken

from fakes import FakeModel, ai, calls
from lgagent.catalog import UnknownServer
from lgagent.engine import Engine, InvalidUserId
from lgagent.mcp_oauth import AuthFailed
from oauth_helpers import approve


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def write_mcp(root, scope, servers):
    folder = root / scope
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")


def oauth_entry(url, **oauth):
    return {"transport": "streamable_http", "url": url, "oauth": oauth or True}


def calling_whoami():
    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("c1", "demo_whoami", {}))

    return FakeModel(respond=respond)


async def run(engine, user, session="s1"):
    """The events of one Run and the model's last words."""
    items = [item async for item in engine.send(session, "go", user_id=user)]
    events = [c["server"] for mode, c in items if mode == "custom" and c.get("event") == "mcp.needs_auth"]
    return events, (await engine.messages(session, user_id=user))[-1].text


async def authorize(engine, user, name="demo"):
    url = await engine.mcp_authorize(user, name)
    await engine.mcp_complete(user, name, await approve(url))


def statuses(items):
    return {s.name: s.status for s in items}


async def test_without_a_credential_the_tool_is_missing_and_the_user_is_told(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        assert await run(engine, "alice") == (["demo"], "error:Unknown tool: demo_whoami")
        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}


async def test_after_authorizing_the_tool_works_and_the_notice_stops(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await authorize(engine, "alice")
        assert statuses(await engine.mcp_status("alice")) == {"demo": "connected"}
        assert await run(engine, "alice") == ([], "success:authorized")


async def test_authorizing_one_user_leaves_the_others_unauthorized(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await authorize(engine, "alice")
        assert await run(engine, "bob", "s2") == (["demo"], "error:Unknown tool: demo_whoami")
        assert statuses(await engine.mcp_status("bob")) == {"demo": "needs_auth"}


async def test_the_credential_survives_a_restart(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await authorize(engine, "alice")
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        assert statuses(await engine.mcp_status("alice")) == {"demo": "idle"}
        assert await run(engine, "alice") == ([], "success:authorized")


async def test_a_dead_credential_is_noticed_in_the_same_run_and_forgotten(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await engine._catalog._credentials.storage("alice", "demo", oauth_url).set_tokens(OAuthToken(access_token="garbage", token_type="Bearer"))
        assert await run(engine, "alice") == (["demo"], "error:Unknown tool: demo_whoami")
        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}


async def test_a_personal_oauth_server_can_only_be_authorized_by_its_user(db, root, oauth_url):
    write_mcp(root, "users/alice", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root, allow_private_urls=True) as engine:
        with pytest.raises(UnknownServer):
            await engine.mcp_authorize("bob", "demo")
        await authorize(engine, "alice")
        assert await run(engine, "alice") == ([], "success:authorized")


async def test_only_oauth_servers_of_the_user_can_be_authorized(db, root, oauth_url):
    write_mcp(root, "global", {"plain": {"transport": "streamable_http", "url": oauth_url}})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        for name in ("plain", "nope"):
            with pytest.raises(UnknownServer):
                await engine.mcp_authorize("alice", name)


async def test_the_status_lists_the_servers_the_user_can_use(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url), "plain": {"transport": "streamable_http", "url": oauth_url}})
    write_mcp(root, "users/alice", {"plain": {"disabled": True}})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}
        assert statuses(await engine.mcp_status("bob")) == {"demo": "needs_auth", "plain": "idle"}


async def test_a_failed_completion_is_reported(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        with pytest.raises(AuthFailed):
            await engine.mcp_complete("alice", "demo", "http://127.0.0.1:8765/callback?code=x&state=y")
        await engine.mcp_authorize("alice", "demo")
        await engine.mcp_cancel("alice", "demo")
        with pytest.raises(AuthFailed):
            await engine.mcp_complete("alice", "demo", "http://127.0.0.1:8765/callback?code=x&state=y")


async def test_a_malformed_user_id_is_rejected_by_every_authorization_method(db, root):
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        for attempt in (
            engine.mcp_status("../x"),
            engine.mcp_authorize("../x", "demo"),
            engine.mcp_complete("../x", "demo", "http://x/?code=a&state=b"),
            engine.mcp_cancel("../x", "demo"),
        ):
            with pytest.raises(InvalidUserId):
                await attempt


async def test_pending_authorizations_end_with_the_engine(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await engine.mcp_authorize("alice", "demo")
        pool = engine._catalog._pool
        connection = pool._attempts[("alice", "demo")][1]
    assert pool._attempts == {} and connection.task.done()


async def test_a_callback_without_a_user_completes_the_authorization_its_state_belongs_to(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        alice_url, bob_url = await asyncio.gather(engine.mcp_authorize("alice", "demo"), engine.mcp_authorize("bob", "demo"))
        assert alice_url != bob_url
        await engine.mcp_complete_callback(await approve(bob_url))
        assert statuses(await engine.mcp_status("bob")) == {"demo": "connected"}
        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}


@pytest.mark.parametrize("query", ["code=x&state=nope", "code=x", "state=nope", ""])
async def test_a_callback_nobody_is_waiting_for_is_refused(db, root, oauth_url, query):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        await engine.mcp_authorize("alice", "demo")
        with pytest.raises(AuthFailed, match="no authorization in progress"):
            await engine.mcp_complete_callback(f"http://127.0.0.1:8765/callback?{query}")
        assert ("alice", "demo") in engine._catalog._pool._attempts


async def test_a_refusal_from_the_server_arrives_through_the_state(db, root, oauth_url):
    write_mcp(root, "global", {"demo": oauth_entry(oauth_url)})
    async with Engine.open(db, calling_whoami(), root=root) as engine:
        state = parse_qs(urlsplit(await engine.mcp_authorize("alice", "demo")).query)["state"][0]
        with pytest.raises(AuthFailed, match="the server refused: access_denied"):
            await engine.mcp_complete_callback(f"http://127.0.0.1:8765/callback?error=access_denied&state={state}")
        assert engine._catalog._pool._attempts == {}
