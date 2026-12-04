import json

import pytest

from lgagent.mcp_config import McpServer, RejectedUrl, check_url, load_servers


def write(path, data):
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "global.json", tmp_path / "personal.json"


def names(servers):
    return [s.name for s in servers]


def test_reads_http_and_stdio_servers_from_the_global_file(paths):
    write(
        paths[0],
        {
            "weather": {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer t"}},
            "math": {"transport": "stdio", "command": "python", "args": ["m.py"], "env": {"A": "1"}, "disabled": False},
        },
    )
    weather, math = load_servers(*paths)
    assert weather == McpServer(
        "weather",
        {"transport": "streamable_http", "url": "https://w.example/mcp", "headers": {"Authorization": "Bearer t"}},
        personal=False,
    )
    assert math.connection == {"transport": "stdio", "command": "python", "args": ["m.py"], "env": {"A": "1"}}


def test_missing_files_mean_no_servers(paths):
    assert load_servers(*paths) == []


@pytest.mark.parametrize("content", ["{not json", "[]", '"text"'])
def test_an_unreadable_file_is_ignored_with_a_warning(paths, content, caplog):
    write(paths[0], content)
    assert load_servers(*paths) == []
    assert any("ignored" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "name, entry",
    [
        ("Bad Name", {"transport": "streamable_http", "url": "https://x.example/mcp"}),
        ("a", "not an object"),
        ("a", {"transport": "sse", "url": "https://x.example/mcp"}),
        ("a", {"transport": "streamable_http"}),
        ("a", {"transport": "streamable_http", "url": "ftp://x.example/mcp"}),
        ("a", {"transport": "streamable_http", "url": "https://x.example/mcp", "headers": {"A": 1}}),
        ("a", {"transport": "stdio"}),
        ("a", {"transport": "stdio", "command": "python", "args": "m.py"}),
        ("a", {"transport": "stdio", "command": "python", "env": {"A": 1}}),
    ],
)
def test_an_invalid_server_is_skipped_with_a_warning_and_the_rest_load(paths, name, entry, caplog):
    write(paths[0], {name: entry, "ok": {"transport": "streamable_http", "url": "https://x.example/mcp"}})
    assert names(load_servers(*paths)) == ["ok"]
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_warning_never_contains_the_servers_credentials(paths, caplog):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "headers": {"A": 1, "Authorization": "TOPSECRET"}}})
    load_servers(*paths)
    assert "TOPSECRET" not in caplog.text


def test_a_personal_server_may_not_be_stdio(paths, caplog):
    write(paths[1], {"mine": {"transport": "stdio", "command": "python", "args": []}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_a_personal_server_overrides_a_global_one_of_the_same_name(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://global.example/mcp"}})
    write(paths[1], {"a": {"transport": "streamable_http", "url": "https://mine.example/mcp"}, "b": {"transport": "streamable_http", "url": "https://b.example/mcp"}})
    a, b = load_servers(*paths)
    assert (a.connection["url"], a.personal, b.personal) == ("https://mine.example/mcp", True, True)


def test_a_personal_disabled_entry_switches_a_global_server_off_for_that_user(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}, "b": {"transport": "streamable_http", "url": "https://b.example/mcp"}})
    write(paths[1], {"a": {"disabled": True}})
    assert names(load_servers(*paths)) == ["b"]


def test_a_disabled_global_server_is_not_loaded(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp", "disabled": True}})
    assert load_servers(*paths) == []


def test_an_invalid_personal_override_keeps_the_global_server(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}})
    write(paths[1], {"a": {"transport": "streamable_http"}})
    assert [(s.name, s.personal) for s in load_servers(*paths)] == [("a", False)]


def test_the_digest_changes_with_the_connection_only(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp"}})
    first = load_servers(*paths)[0].digest
    assert load_servers(*paths)[0].digest == first
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://g.example/mcp", "headers": {"A": "b"}}})
    assert load_servers(*paths)[0].digest != first


@pytest.mark.parametrize(
    "url",
    ["http://93.184.216.34/mcp", "https://127.0.0.1/mcp", "https://localhost/mcp", "https://10.0.0.5/mcp", "https://169.254.169.254/x", "https://192.168.1.1/mcp", "https://[::1]/mcp"],
)
async def test_a_personal_url_must_be_https_and_public(url):
    with pytest.raises(RejectedUrl):
        await check_url(url, allow_private=False)


async def test_a_public_https_address_passes_and_the_check_can_be_switched_off():
    await check_url("https://93.184.216.34/mcp", allow_private=False)
    await check_url("http://127.0.0.1:9/mcp", allow_private=True)


def test_a_url_that_cannot_be_parsed_is_skipped_without_echoing_it(paths, caplog):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://TOPSECRET\uff03@x.example/mcp"}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)
    assert "TOPSECRET" not in caplog.text


async def test_an_unparsable_personal_url_is_rejected_without_echoing_it():
    with pytest.raises(RejectedUrl) as err:
        await check_url("https://TOPSECRET\uff03@x.example/mcp", allow_private=False)
    assert "TOPSECRET" not in str(err.value)


@pytest.mark.parametrize(
    "setting, expected",
    [
        (True, {}),
        ({"scope": "read write"}, {"scope": "read write"}),
        ({"client_id": "c", "client_secret": "s"}, {"client_id": "c", "client_secret": "s"}),
        (False, None),
    ],
)
def test_reads_the_oauth_setting_of_an_http_server(paths, setting, expected):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": setting}})
    assert load_servers(*paths)[0].oauth == expected


def test_a_server_without_the_oauth_setting_has_none(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp"}})
    assert load_servers(*paths)[0].oauth is None


@pytest.mark.parametrize(
    "setting",
    ["yes", {"scope": 1}, {"client_secret": "s"}, {"unknown": "x"}, ["scope"]],
)
def test_an_invalid_oauth_setting_skips_the_server(paths, setting, caplog):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": setting}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_oauth_needs_an_http_server(paths, caplog):
    write(paths[0], {"a": {"transport": "stdio", "command": "python", "args": [], "oauth": True}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_the_digest_changes_with_the_oauth_setting(paths):
    entry = {"transport": "streamable_http", "url": "https://g.example/mcp"}
    write(paths[0], {"a": entry})
    plain = load_servers(*paths)[0].digest
    write(paths[0], {"a": {**entry, "oauth": True}})
    assert load_servers(*paths)[0].digest != plain


@pytest.mark.parametrize("setting", [{"client_id": ""}, {"scope": ""}, {"client_id": "c", "client_secret": ""}])
def test_an_empty_oauth_value_skips_the_server(paths, setting, caplog):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": setting}})
    assert load_servers(*paths) == []
    assert any("skipped" in r.getMessage() for r in caplog.records)


def test_an_http_server_knows_its_url(paths):
    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp"}})
    assert load_servers(*paths)[0].url == "https://x.example/mcp"
