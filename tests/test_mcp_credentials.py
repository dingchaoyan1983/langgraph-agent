import asyncio

import aiosqlite
import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from lgagent.mcp_credentials import CredentialStore

URL = "https://w.example/mcp"


def token(access="at-1", expires_in=3600):
    return OAuthToken(access_token=access, token_type="Bearer", expires_in=expires_in, refresh_token="rt-1")


def client_info(client_id="c1"):
    return OAuthClientInformationFull(client_id=client_id, redirect_uris=["http://127.0.0.1:8765/callback"])


@pytest.fixture
async def store(tmp_path):
    async with aiosqlite.connect(tmp_path / "c.db") as conn:
        store = CredentialStore(conn, asyncio.Lock())
        await store.setup()
        yield store


async def test_nothing_is_stored_at_first(store):
    storage = store.storage("alice", "w", URL)
    assert not await store.has_tokens("alice", "w", URL)
    assert await storage.get_tokens() is None and await storage.get_client_info() is None


async def test_tokens_and_client_info_round_trip(store):
    storage = store.storage("alice", "w", URL)
    await storage.set_tokens(token())
    await storage.set_client_info(client_info())
    again = store.storage("alice", "w", URL)
    assert (await again.get_tokens()).access_token == "at-1"
    assert (await again.get_client_info()).client_id == "c1"
    assert await store.has_tokens("alice", "w", URL)


async def test_the_absolute_expiry_is_kept_for_the_sdk(store, monkeypatch):
    monkeypatch.setattr("lgagent.mcp_credentials.time.time", lambda: 1000.0)
    storage = store.storage("alice", "w", URL)
    await storage.set_tokens(token(expires_in=60))
    again = store.storage("alice", "w", URL)
    await again.get_tokens()
    assert again.expires_at == 1060.0


async def test_a_token_without_an_expiry_never_expires(store):
    storage = store.storage("alice", "w", URL)
    await storage.set_tokens(token(expires_in=None))
    again = store.storage("alice", "w", URL)
    await again.get_tokens()
    assert again.expires_at is None


async def test_credentials_belong_to_one_user_one_server_and_one_url(store):
    await store.storage("alice", "w", URL).set_tokens(token())
    assert await store.has_tokens("alice", "w", URL)
    assert not await store.has_tokens("bob", "w", URL)
    assert not await store.has_tokens("alice", "other", URL)
    assert not await store.has_tokens("alice", "w", "https://moved.example/mcp")


async def test_clearing_the_tokens_keeps_the_registered_client(store):
    storage = store.storage("alice", "w", URL)
    await storage.set_tokens(token())
    await storage.set_client_info(client_info())
    await store.clear_tokens("alice", "w", URL)
    assert not await store.has_tokens("alice", "w", URL)
    assert (await store.storage("alice", "w", URL).get_client_info()).client_id == "c1"


async def test_credentials_survive_reopening_the_database(tmp_path):
    path = tmp_path / "c.db"
    async with aiosqlite.connect(path) as conn:
        first = CredentialStore(conn, asyncio.Lock())
        await first.setup()
        await first.storage("alice", "w", URL).set_tokens(token())
    async with aiosqlite.connect(path) as conn:
        second = CredentialStore(conn, asyncio.Lock())
        await second.setup()
        assert await second.has_tokens("alice", "w", URL)
