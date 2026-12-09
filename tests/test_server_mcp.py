import json
from urllib.parse import parse_qs, urlsplit

import pytest

from fakes import FakeModel, ai
from http_helpers import serving
from oauth_helpers import approve

BOB = {"X-User-Id": "bob"}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "agent-data" / "global"
    folder.mkdir(parents=True)
    return tmp_path / "agent-data"


def write_servers(root, servers):
    (root / "global" / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")


def demo(url):
    return {"demo": {"transport": "streamable_http", "url": url, "oauth": True}}


def serve(db, root):
    return serving(db, FakeModel(respond=lambda m: ai("x")), root=root)


def callback_path(location):
    return f"/oauth/callback?{urlsplit(location).query}"


async def start(http, headers=None):
    return (await http.post("/mcp/demo/authorize", headers=headers)).json()["url"]


async def statuses(http, headers=None):
    return {s["name"]: s["status"] for s in (await http.get("/mcp", headers=headers)).json()["servers"]}


async def test_the_servers_a_user_can_use_are_listed_with_their_status(db, root, oauth_url):
    write_servers(root, {**demo(oauth_url), "plain": {"transport": "streamable_http", "url": oauth_url}})
    async with serve(db, root) as (http, _):
        assert (await http.get("/mcp")).json() == {
            "servers": [
                {"name": "demo", "personal": False, "oauth": True, "status": "needs_auth"},
                {"name": "plain", "personal": False, "oauth": False, "status": "idle"},
            ]
        }


async def test_the_browser_coming_back_on_its_own_completes_the_authorization(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        # The browser carries no user header: the state in the URL is what ties it to the authorization.
        page = await http.get(callback_path(location), headers={"X-User-Id": ""})
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert await statuses(http) == {"demo": "connected"}
        assert await statuses(http, BOB) == {"demo": "needs_auth"}


async def test_a_pasted_callback_url_completes_it_too(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location})
        assert response.status_code == 204
        assert await statuses(http) == {"demo": "connected"}


async def test_a_callback_nobody_waits_for_gets_a_failure_page(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        page = await http.get("/oauth/callback?code=x&state=nope")
        assert page.status_code == 400 and "no authorization in progress" in page.text


async def test_a_refusal_shows_only_a_standard_error_code_and_never_the_query(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        state = parse_qs(urlsplit(await start(http)).query)["state"][0]
        page = await http.get(f"/oauth/callback?error=access_denied&state={state}")
        assert page.status_code == 400 and "the server refused: access_denied" in page.text
        state = parse_qs(urlsplit(await start(http)).query)["state"][0]
        page = await http.get(f"/oauth/callback?error=%3Cscript%3Ealert(1)%3C/script%3E&state={state}")
        assert "<script>" not in page.text and "the server refused the authorization" in page.text


async def test_a_pasted_callback_cannot_be_used_by_another_user(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location}, headers=BOB)
        assert (response.status_code, response.json()) == (400, {"error": "no authorization in progress"})
        assert await statuses(http) == {"demo": "needs_auth"}


async def test_an_authorization_can_be_cancelled(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        location = await approve(await start(http))
        assert (await http.delete("/mcp/demo/authorize")).status_code == 204
        response = await http.post("/mcp/demo/authorize/complete", json={"callback_url": location})
        assert response.status_code == 400


async def test_a_server_that_cannot_be_authorized_is_not_found(db, root, oauth_url):
    write_servers(root, {"plain": {"transport": "streamable_http", "url": oauth_url}})
    async with serve(db, root) as (http, _):
        for name in ("plain", "nope"):
            response = await http.post(f"/mcp/{name}/authorize")
            assert (response.status_code, response.json()) == (404, {"error": "no such OAuth server"})


@pytest.mark.parametrize("body", [{"content": b"x"}, {"json": {}}, {"json": {"callback_url": 5}}])
async def test_a_bad_complete_body_is_refused(db, root, oauth_url, body):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        response = await http.post("/mcp/demo/authorize/complete", **body)
        assert response.status_code == 422 and "detail" in response.json()


async def test_the_mcp_routes_need_a_valid_user(db, root, oauth_url):
    write_servers(root, demo(oauth_url))
    async with serve(db, root) as (http, _):
        assert (await http.get("/mcp", headers={"X-User-Id": ""})).status_code == 401
        assert (await http.post("/mcp/demo/authorize", headers={"X-User-Id": "a/b"})).status_code == 400


PUBLIC = "https://93.184.216.34/mcp"


async def test_a_user_can_add_and_remove_a_personal_server(db, root):
    async with serve(db, root) as (http, _):
        added = await http.post("/mcp", json={"name": "web", "url": PUBLIC, "headers": {"Authorization": "Bearer secret"}})
        assert (added.status_code, added.json()) == (201, {"name": "web", "personal": True, "oauth": False, "status": "idle"})
        listed = await http.get("/mcp")
        assert [s["name"] for s in listed.json()["servers"]] == ["web"]
        assert "secret" not in added.text + listed.text
        assert (await http.get("/mcp", headers=BOB)).json() == {"servers": []}
        assert (await http.delete("/mcp/web")).status_code == 204
        assert (await http.get("/mcp")).json() == {"servers": []}
        assert (await http.delete("/mcp/web")).status_code == 404


@pytest.mark.parametrize(
    "body, status",
    [
        ({"url": PUBLIC}, 422),
        ({"name": 5, "url": PUBLIC}, 422),
        ({"name": "web"}, 400),
        ({"name": "web", "url": "http://93.184.216.34/mcp"}, 400),
        ({"name": "web", "url": PUBLIC, "oauth": "yes"}, 422),
        ({"name": "g", "url": PUBLIC}, 409),
    ],
)
async def test_a_server_that_cannot_be_added_is_refused(db, root, body, status):
    write_servers(root, {"g": {"transport": "streamable_http", "url": PUBLIC}})
    async with serve(db, root) as (http, _):
        response = await http.post("/mcp", json=body)
        assert response.status_code == status
        assert PUBLIC not in response.text


async def test_a_global_server_cannot_be_removed_by_a_user(db, root):
    write_servers(root, {"g": {"transport": "streamable_http", "url": PUBLIC}})
    async with serve(db, root) as (http, _):
        assert (await http.delete("/mcp/g")).status_code == 404
        assert [s["name"] for s in (await http.get("/mcp")).json()["servers"]] == ["g"]


async def test_adding_and_removing_servers_need_a_valid_user(db, root):
    async with serve(db, root) as (http, _):
        body = {"name": "web", "url": PUBLIC}
        assert (await http.post("/mcp", json=body, headers={"X-User-Id": ""})).status_code == 401
        assert (await http.post("/mcp", json=body, headers={"X-User-Id": "a/b"})).status_code == 400
        assert (await http.delete("/mcp/web", headers={"X-User-Id": "a/b"})).status_code == 400
