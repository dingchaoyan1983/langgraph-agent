import asyncio
import gc

import aiosqlite
import pytest
from mcp.shared.auth import OAuthToken

from lgagent import mcp_pool
from lgagent.mcp_config import McpServer
from lgagent.mcp_credentials import CredentialStore
from lgagent.mcp_oauth import AuthFailed
from lgagent.mcp_pool import McpPool
from lgagent.tools import Toolset, call_tool
from oauth_helpers import approve


def demo(url, oauth=None) -> McpServer:
    return McpServer("demo", {"transport": "streamable_http", "url": url}, personal=False, oauth={} if oauth is None else oauth)


async def whoami(tools) -> str:
    return (await call_tool(Toolset(tools), {"id": "c1", "name": "demo_whoami", "args": {}})).content


@pytest.fixture
async def store(tmp_path):
    async with aiosqlite.connect(tmp_path / "c.db") as conn:
        store = CredentialStore(conn, asyncio.Lock())
        await store.setup()
        yield store


@pytest.fixture
async def pool(store):
    pool = McpPool(allow_private_urls=True, credentials=store)
    yield pool
    await pool.close()


async def authorized(pool, server, user="alice"):
    url = await pool.authorize(user, server)
    await pool.complete(user, server.name, await approve(url))


async def test_authorizing_connects_the_server_for_that_user(pool, oauth_url):
    server = demo(oauth_url)
    url = await pool.authorize("alice", server)
    assert url.startswith(oauth_url.removesuffix("/mcp") + "/authorize")
    assert pool.state("alice", server) == "idle"
    await pool.complete("alice", "demo", await approve(url))
    assert pool.state("alice", server) == "connected"
    assert await whoami(await pool.tools("alice", [server], reserved=set())) == "authorized"


async def test_other_users_are_not_authorized_by_it(pool, oauth_url):
    server = demo(oauth_url)
    await authorized(pool, server)
    assert await pool.tools("bob", [server], reserved=set()) == []
    assert pool.state("bob", server) == "failed"
    assert await whoami(await pool.tools("alice", [server], reserved=set())) == "authorized"


async def test_authorized_credentials_are_used_by_a_new_pool_without_asking_again(store, pool, oauth_url):
    server = demo(oauth_url)
    await authorized(pool, server)
    fresh = McpPool(allow_private_urls=True, credentials=store)
    try:
        assert await whoami(await fresh.tools("alice", [server], reserved=set())) == "authorized"
    finally:
        await fresh.close()


async def test_authorizing_an_already_authorized_server_returns_none(store, pool, oauth_url):
    server = demo(oauth_url)
    await authorized(pool, server)
    fresh = McpPool(allow_private_urls=True, credentials=store)
    try:
        assert await fresh.authorize("alice", server) is None
        assert fresh.state("alice", server) == "connected"
    finally:
        await fresh.close()


async def test_dead_credentials_are_cleared_so_the_next_run_asks_the_user(store, pool, oauth_url):
    server = demo(oauth_url)
    await store.storage("alice", "demo", oauth_url).set_tokens(OAuthToken(access_token="garbage", token_type="Bearer"))
    assert await pool.tools("alice", [server], reserved=set()) == []
    assert not await store.has_tokens("alice", "demo", oauth_url)


async def test_completing_without_an_attempt_fails(pool):
    with pytest.raises(AuthFailed):
        await pool.complete("alice", "demo", "http://127.0.0.1:8765/callback?code=x&state=y")


async def test_a_refusal_in_the_callback_ends_the_attempt(pool, oauth_url):
    await pool.authorize("alice", demo(oauth_url))
    with pytest.raises(AuthFailed, match="access_denied"):
        await pool.complete("alice", "demo", "http://127.0.0.1:8765/callback?error=access_denied")
    assert pool._attempts == {}


async def test_a_callback_without_code_and_state_can_be_pasted_again(pool, oauth_url):
    server = demo(oauth_url)
    url = await pool.authorize("alice", server)
    with pytest.raises(AuthFailed):
        await pool.complete("alice", "demo", "http://127.0.0.1:8765/callback")
    await pool.complete("alice", "demo", await approve(url))
    assert pool.state("alice", server) == "connected"


async def test_a_forged_state_fails_and_stores_nothing(store, pool, oauth_url):
    url = await pool.authorize("alice", demo(oauth_url))
    forged = (await approve(url)).replace("state=", "state=forged")
    with pytest.raises(AuthFailed):
        await pool.complete("alice", "demo", forged)
    assert not await store.has_tokens("alice", "demo", oauth_url)
    assert pool._attempts == {}


async def test_a_new_attempt_replaces_the_old_one(pool, oauth_url):
    server = demo(oauth_url)
    await pool.authorize("alice", server)
    first = pool._attempts[("alice", "demo")][1]
    await pool.authorize("alice", server)
    assert len(pool._attempts) == 1 and first.task.done()


async def test_an_attempt_that_waits_too_long_expires(store, oauth_url):
    pool = McpPool(allow_private_urls=True, credentials=store, attempt_ttl=0.3)
    try:
        url = await pool.authorize("alice", demo(oauth_url))
        await asyncio.sleep(0.8)
        with pytest.raises(AuthFailed, match="expired"):
            await pool.complete("alice", "demo", await approve(url))
        assert pool._attempts == {}
    finally:
        await pool.close()


async def test_cancelling_drops_the_attempt(pool, oauth_url):
    await pool.authorize("alice", demo(oauth_url))
    attempt_connection = pool._attempts[("alice", "demo")][1]
    await pool.cancel("alice", "demo")
    assert pool._attempts == {} and attempt_connection.task.done()


async def test_closing_the_pool_drops_pending_attempts(store, oauth_url):
    pool = McpPool(allow_private_urls=True, credentials=store)
    await pool.authorize("alice", demo(oauth_url))
    connection = pool._attempts[("alice", "demo")][1]
    await pool.close()
    assert pool._attempts == {} and connection.task.done()


async def test_a_preregistered_client_is_used_where_registration_is_off(pool, preset_client_only_url):
    server = demo(preset_client_only_url, oauth={"client_id": "preset"})
    await authorized(pool, server)
    assert await whoami(await pool.tools("alice", [server], reserved=set())) == "authorized"


async def test_an_oauth_server_cannot_be_used_without_a_credential_store(oauth_url):
    pool = McpPool(allow_private_urls=True)
    try:
        assert await pool.tools("alice", [demo(oauth_url)], reserved=set()) == []
    finally:
        await pool.close()


async def test_concurrent_authorizations_of_one_server_leave_one_attempt(pool, oauth_url, monkeypatch):
    created = []

    class Recorder(mcp_pool._Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(mcp_pool, "_Connection", Recorder)
    server = demo(oauth_url)
    results = await asyncio.gather(pool.authorize("alice", server), pool.authorize("alice", server), return_exceptions=True)
    # the call that was replaced ends with an error, the later one has the URL
    assert sorted(type(r).__name__ for r in results) == ["AuthFailed", "str"]
    assert len(pool._attempts) == 1
    assert [c.alive for c in created].count(True) == 1


async def test_a_second_completion_does_not_kill_the_first(pool, oauth_url):
    server = demo(oauth_url)
    callback = await approve(await pool.authorize("alice", server))
    results = await asyncio.gather(
        pool.complete("alice", "demo", callback), pool.complete("alice", "demo", callback), return_exceptions=True
    )
    assert sorted(type(r).__name__ for r in results) == ["AuthFailed", "NoneType"]
    assert pool.state("alice", server) == "connected"


async def test_cancelling_during_a_completion_ends_it_at_once(pool, oauth_url):
    callback = await approve(await pool.authorize("alice", demo(oauth_url)))
    results = await asyncio.wait_for(
        asyncio.gather(pool.complete("alice", "demo", callback), pool.cancel("alice", "demo"), return_exceptions=True), 10
    )
    assert isinstance(results[0], AuthFailed)


async def test_an_expired_attempt_leaves_no_unretrieved_exception(store, oauth_url, caplog):
    pool = McpPool(allow_private_urls=True, credentials=store, attempt_ttl=0.2)
    try:
        await pool.authorize("alice", demo(oauth_url))
        await asyncio.sleep(0.6)
        await pool.cancel("alice", "demo")
    finally:
        await pool.close()
    gc.collect()
    assert "never retrieved" not in caplog.text


@pytest.mark.parametrize(
    "error, shown",
    [("access_denied", "access_denied"), ("TOPSECRET%20text", "the server refused the authorization")],
)
async def test_only_standard_error_codes_from_the_callback_are_repeated(pool, oauth_url, error, shown):
    await pool.authorize("alice", demo(oauth_url))
    with pytest.raises(AuthFailed) as err:
        await pool.complete("alice", "demo", f"http://127.0.0.1:8765/callback?error={error}")
    assert shown in str(err.value) and "TOPSECRET" not in str(err.value)
