import asyncio
from urllib.parse import parse_qs, urlsplit

import aiosqlite
import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.client.auth import OAuthFlowError

from lgagent.mcp_config import McpServer
from lgagent.mcp_credentials import CredentialStore
from lgagent.mcp_oauth import NeedsAuth, build_auth, refuse_callback, refuse_redirect, seed_client, state_of
from oauth_helpers import approve

REDIRECT = "http://127.0.0.1:8765/callback"


def leaf(err: BaseException) -> BaseException:
    while isinstance(err, BaseExceptionGroup):
        err = err.exceptions[0]
    return err


def demo(url, oauth=None) -> McpServer:
    return McpServer("demo", {"transport": "streamable_http", "url": url}, personal=False, oauth={} if oauth is None else oauth)


@pytest.fixture
async def store(tmp_path):
    async with aiosqlite.connect(tmp_path / "c.db") as conn:
        store = CredentialStore(conn, asyncio.Lock())
        await store.setup()
        yield store


async def connect(server, auth):
    client = MultiServerMCPClient({"demo": {**server.connection, "auth": auth}}, tool_name_prefix=True)
    async with client.session("demo") as session:
        return [t.name for t in await load_mcp_tools(session, server_name="demo", tool_name_prefix=True)]


def interactive(seen: dict, state=None):
    async def redirect(url):
        seen["url"] = url

    async def callback():
        query = parse_qs(urlsplit(await approve(seen["url"])).query)
        return query["code"][0], state or query["state"][0]

    return redirect, callback


def auth_for(store, server, redirect, callback, user="alice"):
    storage = store.storage(user, server.name, server.connection["url"])
    return build_auth(server, storage, REDIRECT, redirect, callback)


async def test_without_credentials_a_non_interactive_connection_fails_with_needs_auth(oauth_url, store):
    server = demo(oauth_url)
    with pytest.raises(BaseException) as err:
        await connect(server, auth_for(store, server, refuse_redirect, refuse_callback))
    assert isinstance(leaf(err.value), NeedsAuth)


async def test_authorizing_stores_credentials_that_later_connections_reuse(oauth_url, store):
    server = demo(oauth_url)
    assert await connect(server, auth_for(store, server, *interactive({}))) == ["demo_whoami"]
    assert await store.has_tokens("alice", "demo", oauth_url)
    assert await connect(server, auth_for(store, server, refuse_redirect, refuse_callback)) == ["demo_whoami"]


async def test_credentials_are_per_user(oauth_url, store):
    server = demo(oauth_url)
    await connect(server, auth_for(store, server, *interactive({})))
    with pytest.raises(BaseException) as err:
        await connect(server, auth_for(store, server, refuse_redirect, refuse_callback, user="bob"))
    assert isinstance(leaf(err.value), NeedsAuth)


async def test_expired_tokens_are_refreshed_after_a_restart(short_lived_oauth_url, store):
    server = demo(short_lived_oauth_url)
    await connect(server, auth_for(store, server, *interactive({})))
    await asyncio.sleep(3)
    # a new provider and storage object, as after a restart: only the database remembers the tokens
    assert await connect(server, auth_for(store, server, refuse_redirect, refuse_callback)) == ["demo_whoami"]


async def test_a_callback_with_the_wrong_state_is_rejected(oauth_url, store):
    server = demo(oauth_url)
    with pytest.raises(BaseException) as err:
        await connect(server, auth_for(store, server, *interactive({}, state="forged")))
    assert isinstance(leaf(err.value), OAuthFlowError)
    assert not await store.has_tokens("alice", "demo", oauth_url)


async def test_a_preregistered_client_works_where_dynamic_registration_is_off(preset_client_only_url, store):
    server = demo(preset_client_only_url, oauth={"client_id": "preset"})
    storage = store.storage("alice", "demo", preset_client_only_url)
    await seed_client(server, storage, REDIRECT)
    assert await connect(server, auth_for(store, server, *interactive({}))) == ["demo_whoami"]


async def test_without_a_client_id_a_server_that_forbids_registration_fails(preset_client_only_url, store):
    server = demo(preset_client_only_url)
    with pytest.raises(BaseException):
        await connect(server, auth_for(store, server, *interactive({})))


@pytest.mark.parametrize(
    "url, state",
    [
        ("http://127.0.0.1:8765/callback?code=a&state=s1", "s1"),
        ("http://127.0.0.1:8765/callback?code=a", None),
        ("http://127.0.0.1:8765/callback?state=", None),
        ("not a url", None),
    ],
)
def test_the_state_of_a_url(url, state):
    assert state_of(url) == state