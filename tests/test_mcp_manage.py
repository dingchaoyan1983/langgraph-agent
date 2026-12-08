import json

import pytest

from fakes import FakeModel, ai
from lgagent.catalog import InvalidServer, McpStatus, NoPersonalServer
from lgagent.engine import Engine, InvalidUserId
from lgagent.mcp_config import ServerExists
from oauth_helpers import approve

PUBLIC = "https://93.184.216.34/mcp"  # an address literal, so the URL check needs no DNS


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def model():
    return FakeModel(respond=lambda messages: ai("x"))


def write_global(root, servers):
    (root / "global").mkdir(parents=True, exist_ok=True)
    (root / "global" / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")


def personal_file(root, user="alice"):
    return root / "users" / user / "mcp.json"


def statuses(items):
    return {s.name: s.status for s in items}


async def test_a_user_can_add_a_personal_server(db, root):
    async with Engine.open(db, model(), root=root) as engine:
        added = await engine.mcp_add("alice", "web", url=PUBLIC, headers={"Authorization": "Bearer x"})
        assert added == McpStatus("web", True, False, "idle")
        assert statuses(await engine.mcp_status("alice")) == {"web": "idle"}
        assert await engine.mcp_status("bob") == []
        stored = json.loads(personal_file(root).read_text(encoding="utf-8"))
        assert stored == {"web": {"transport": "streamable_http", "url": PUBLIC, "headers": {"Authorization": "Bearer x"}}}


@pytest.mark.parametrize(
    "name, args",
    [
        ("Bad Name", {"url": PUBLIC}),
        ("web", {"url": "http://93.184.216.34/mcp"}),
        ("web", {"url": "https://127.0.0.1/mcp"}),
        ("web", {"url": "not a url"}),
        ("web", {"url": PUBLIC, "headers": {"a": 1}}),
        ("web", {"url": PUBLIC, "oauth": {"client_secret": "s"}}),
    ],
)
async def test_an_invalid_server_is_refused_and_nothing_is_written(db, root, name, args):
    async with Engine.open(db, model(), root=root) as engine:
        with pytest.raises(InvalidServer):
            await engine.mcp_add("alice", name, **args)
    assert not personal_file(root).exists()


async def test_private_addresses_are_allowed_when_the_engine_allows_them(db, root):
    async with Engine.open(db, model(), root=root, allow_private_urls=True) as engine:
        added = await engine.mcp_add("alice", "local", url="http://127.0.0.1:9/mcp")
        assert added.name == "local"


async def test_oauth_can_be_switched_on_with_or_without_settings(db, root):
    async with Engine.open(db, model(), root=root) as engine:
        assert (await engine.mcp_add("alice", "a", url=PUBLIC, oauth=True)).oauth is True
        assert (await engine.mcp_add("alice", "b", url=PUBLIC, oauth={"scope": "read"})).status == "needs_auth"
        assert (await engine.mcp_add("alice", "c", url=PUBLIC, oauth=False)).oauth is False


async def test_a_name_that_is_taken_is_refused(db, root):
    write_global(root, {"g": {"transport": "stdio", "command": "x"}})
    async with Engine.open(db, model(), root=root) as engine:
        await engine.mcp_add("alice", "web", url=PUBLIC)
        for name in ("g", "web"):
            with pytest.raises(ServerExists):
                await engine.mcp_add("alice", name, url=PUBLIC)
        await engine.mcp_add("bob", "web", url=PUBLIC)  # the name is free for somebody else


async def test_a_config_file_that_cannot_be_read_is_not_overwritten(db, root):
    path = personal_file(root)
    path.parent.mkdir(parents=True)
    path.write_text("{oops", encoding="utf-8")
    async with Engine.open(db, model(), root=root) as engine:
        with pytest.raises(InvalidServer):
            await engine.mcp_add("alice", "web", url=PUBLIC)
    assert path.read_text(encoding="utf-8") == "{oops"


async def test_a_user_can_remove_a_personal_server_but_nothing_else(db, root):
    write_global(root, {"g": {"transport": "stdio", "command": "x"}})
    async with Engine.open(db, model(), root=root) as engine:
        await engine.mcp_add("alice", "web", url=PUBLIC)
        await engine.mcp_add("alice", "keep", url=PUBLIC)
        await engine.mcp_remove("alice", "web")
        assert statuses(await engine.mcp_status("alice")) == {"g": "idle", "keep": "idle"}
        assert list(json.loads(personal_file(root).read_text(encoding="utf-8"))) == ["keep"]
        for name in ("g", "web", "nope"):
            with pytest.raises(NoPersonalServer):
                await engine.mcp_remove("alice", name)
        assert statuses(await engine.mcp_status("bob")) == {"g": "idle"}


async def test_removing_a_server_forgets_its_authorization(db, root, oauth_url):
    async with Engine.open(db, model(), root=root, allow_private_urls=True) as engine:
        await engine.mcp_add("alice", "demo", url=oauth_url, oauth=True)
        await engine.mcp_complete("alice", "demo", await approve(await engine.mcp_authorize("alice", "demo")))
        assert statuses(await engine.mcp_status("alice")) == {"demo": "connected"}
        await engine.mcp_remove("alice", "demo")
        await engine.mcp_add("alice", "demo", url=oauth_url, oauth=True)
        assert statuses(await engine.mcp_status("alice")) == {"demo": "needs_auth"}


async def test_managing_servers_needs_a_valid_user(db, root):
    async with Engine.open(db, model(), root=root) as engine:
        with pytest.raises(InvalidUserId):
            await engine.mcp_add("../x", "web", url=PUBLIC)
        with pytest.raises(InvalidUserId):
            await engine.mcp_remove("../x", "web")


async def test_without_a_config_folder_nothing_can_be_added(db):
    async with Engine.open(db, model()) as engine:
        with pytest.raises(InvalidServer):
            await engine.mcp_add("alice", "web", url=PUBLIC)
