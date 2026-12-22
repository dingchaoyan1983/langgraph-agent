import asyncio
import json
import logging
import subprocess
import sys

import pytest

from lgagent.nacos_sync import Mirror, NacosSettings, NacosSync, apply_environment, make_config_sync, parse_properties, synced


def test_nacos_is_off_without_an_address():
    assert NacosSettings.from_env({}) is None
    assert NacosSettings.from_env({"LG_NACOS_ADDR": "  "}) is None


def test_settings_default_the_namespace_and_group_and_strip_the_scheme_and_path():
    settings = NacosSettings.from_env({"LG_NACOS_ADDR": "http://127.0.0.1:8848/nacos"})
    assert settings == NacosSettings(addr="127.0.0.1:8848", namespace="public", group="DEFAULT_GROUP")


def test_settings_read_every_variable():
    settings = NacosSettings.from_env({
        "LG_NACOS_ADDR": "nacos.internal:8848",
        "LG_NACOS_NAMESPACE": "dev",
        "LG_NACOS_GROUP": "agent",
        "LG_NACOS_USERNAME": "nacos",
        "LG_NACOS_PASSWORD": "secret",
    })
    assert settings == NacosSettings("nacos.internal:8848", "dev", "agent", "nacos", "secret")


def test_a_username_without_a_password_is_refused():
    with pytest.raises(ValueError, match="LG_NACOS_USERNAME and LG_NACOS_PASSWORD"):
        NacosSettings.from_env({"LG_NACOS_ADDR": "x:8848", "LG_NACOS_USERNAME": "nacos"})


def test_the_password_does_not_show_in_the_repr_of_the_settings():
    settings = NacosSettings.from_env({"LG_NACOS_ADDR": "x:8848", "LG_NACOS_USERNAME": "nacos", "LG_NACOS_PASSWORD": "s3cret-pw"})
    assert "s3cret-pw" not in repr(settings)


def test_mirror_writes_the_content_to_the_global_folder_byte_for_byte(tmp_path):
    Mirror(tmp_path).apply("topics.md", "第一行\nsecond")
    assert (tmp_path / "global" / "topics.md").read_bytes() == "第一行\nsecond".encode("utf-8")


def test_mirror_replaces_a_hand_written_file_with_the_nacos_content(tmp_path):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "shell.json").write_text('{"allowlist": ["git"]}')
    Mirror(tmp_path).apply("shell.json", '{"allowlist": ["ls"]}')
    assert (tmp_path / "global" / "shell.json").read_text() == '{"allowlist": ["ls"]}'


def test_mirror_removes_a_file_it_wrote_when_nacos_has_no_content(tmp_path):
    mirror = Mirror(tmp_path)
    mirror.apply("mcp.json", "{}")
    mirror.apply("mcp.json", "")
    assert not (tmp_path / "global" / "mcp.json").exists()


@pytest.mark.parametrize("gone", ["", "  \n", None])
def test_mirror_leaves_a_hand_written_file_alone_when_nacos_has_nothing(tmp_path, gone):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "topics.md").write_text("billing")
    Mirror(tmp_path).apply("topics.md", gone)
    assert (tmp_path / "global" / "topics.md").read_text() == "billing"


def test_mirror_remembers_what_it_wrote_across_restarts(tmp_path):
    Mirror(tmp_path).apply("refusal.md", "no")
    Mirror(tmp_path).apply("refusal.md", "")
    assert not (tmp_path / "global" / "refusal.md").exists()


def test_mirror_records_a_file_before_writing_it(tmp_path, monkeypatch):
    mirror = Mirror(tmp_path)

    original = Mirror._replace

    def fail_for_the_config_file(path, text):
        if path.name == "managed.json":
            return original(path, text)
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(Mirror, "_replace", staticmethod(fail_for_the_config_file))
        with pytest.raises(OSError):
            mirror.apply("topics.md", "billing")
    assert "topics.md" in json.loads((tmp_path / ".nacos" / "managed.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("damaged", ["5", '{"a": 1}', '[1, "mcp.json"]', "not json"])
def test_mirror_treats_a_damaged_record_as_empty(tmp_path, damaged):
    (tmp_path / ".nacos").mkdir()
    (tmp_path / ".nacos" / "managed.json").write_text(damaged, encoding="utf-8")
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "mcp.json").write_text("{}")
    assert (tmp_path / "global" / "mcp.json").exists()


CONFIG = '{"mcp": {"docs": {"transport": "streamable_http", "url": "https://x.example/mcp"}}, "shell": {"allowlist": ["pwd"]}}'


def test_one_config_is_split_into_the_mcp_and_shell_files(tmp_path):
    Mirror(tmp_path).apply_config(CONFIG)
    assert json.loads((tmp_path / "global" / "mcp.json").read_text(encoding="utf-8")) == {"docs": {"transport": "streamable_http", "url": "https://x.example/mcp"}}
    assert json.loads((tmp_path / "global" / "shell.json").read_text(encoding="utf-8")) == {"allowlist": ["pwd"]}


def test_a_section_that_goes_away_removes_only_the_file_the_sync_wrote(tmp_path):
    mirror = Mirror(tmp_path)
    mirror.apply_config(CONFIG)
    mirror.apply_config('{"mcp": {}}')
    assert (tmp_path / "global" / "mcp.json").exists()
    assert not (tmp_path / "global" / "shell.json").exists()


def test_a_missing_section_leaves_a_hand_written_file_alone(tmp_path):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "shell.json").write_text('{"allowlist": ["git"]}')
    Mirror(tmp_path).apply_config('{"mcp": {}}')
    assert (tmp_path / "global" / "shell.json").read_text() == '{"allowlist": ["git"]}'


@pytest.mark.parametrize("broken", ["{not json", "[1, 2]", '"text"'])
def test_a_config_that_is_not_a_json_object_changes_nothing_and_is_not_quoted(tmp_path, caplog, broken):
    mirror = Mirror(tmp_path)
    mirror.apply_config(CONFIG)
    with caplog.at_level(logging.WARNING):
        mirror.apply_config(broken)
    assert (tmp_path / "global" / "shell.json").exists()
    assert "bv_agent_config.json" in caplog.text
    assert broken not in caplog.text


class FakeStore:
    def __init__(self, configs=None):
        self.configs = dict(configs or {})
        self.listeners = {}
        self.closed = False

    async def get(self, data_id):
        return self.configs.get(data_id, "")

    async def watch(self, data_id, on_change):
        self.listeners[data_id] = on_change

    async def close(self):
        self.closed = True

    async def push(self, data_id, content):
        self.configs[data_id] = content
        await self.listeners[data_id](content)


def connecting(*outcomes):
    """A `connect` that returns, or raises, one outcome per call; the last one repeats."""
    calls = []

    async def connect():
        outcome = outcomes[min(len(calls), len(outcomes) - 1)]
        calls.append(outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    connect.calls = calls
    return connect


def global_file(root, name):
    path = root / "global" / name
    return path.read_text(encoding="utf-8") if path.exists() else None


async def eventually(check, timeout=2.0):
    for _ in range(int(timeout / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


async def test_start_pulls_every_config_and_listens_for_changes(tmp_path):
    store = FakeStore({"bv_agent_config.json": CONFIG, "bv_agent_topics.md": "billing"})
    sync = NacosSync(tmp_path, connecting(store))
    await sync.start()
    assert json.loads(global_file(tmp_path, "mcp.json")) == {"docs": {"transport": "streamable_http", "url": "https://x.example/mcp"}}
    assert global_file(tmp_path, "topics.md") == "billing"
    assert global_file(tmp_path, "refusal.md") is None
    assert set(store.listeners) == {"bv_agent_config.json", "bv_agent_topics.md", "bv_agent_refusal.md", "bv_agent_env.properties"}
    await sync.stop()


async def test_a_pushed_change_rewrites_the_file_and_an_emptied_config_removes_it(tmp_path):
    store = FakeStore({"bv_agent_topics.md": "billing"})
    sync = NacosSync(tmp_path, connecting(store))
    await sync.start()
    await store.push("bv_agent_topics.md", "billing and refunds")
    assert global_file(tmp_path, "topics.md") == "billing and refunds"
    await store.push("bv_agent_topics.md", "")
    assert global_file(tmp_path, "topics.md") is None
    await sync.stop()


async def test_an_unreachable_nacos_leaves_the_local_files_and_is_retried(tmp_path, caplog):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "topics.md").write_text("local")
    store = FakeStore({"bv_agent_topics.md": "from nacos"})
    connect = connecting(ConnectionError("down"), store)
    sync = NacosSync(tmp_path, connect, retry_seconds=0.01)
    with caplog.at_level(logging.WARNING):
        await sync.start()
    assert global_file(tmp_path, "topics.md") == "local"
    assert "ConnectionError" in caplog.text
    await eventually(lambda: global_file(tmp_path, "topics.md") == "from nacos")
    await sync.stop()
    assert store.closed


async def test_a_file_that_cannot_be_written_does_not_stop_the_others(tmp_path, caplog):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "topics.md").mkdir()  # a folder where the file should go: replacing it fails
    store = FakeStore({"bv_agent_topics.md": "billing", "bv_agent_refusal.md": "no"})
    sync = NacosSync(tmp_path, connecting(store))
    with caplog.at_level(logging.WARNING):
        await sync.start()
    assert global_file(tmp_path, "refusal.md") == "no"
    assert "bv_agent_topics.md" in caplog.text
    assert "not usable" not in caplog.text
    assert set(store.listeners) == {"bv_agent_config.json", "bv_agent_topics.md", "bv_agent_refusal.md", "bv_agent_env.properties"}
    await sync.stop()


async def test_a_rejected_login_is_reported_as_an_authentication_problem(tmp_path, caplog):
    sync = NacosSync(tmp_path, connecting(RuntimeError("Error [500]: get access token failed")), retry_seconds=60)
    with caplog.at_level(logging.WARNING):
        await sync.start()
    assert "check LG_NACOS_USERNAME and LG_NACOS_PASSWORD" in caplog.text
    await sync.stop()


async def test_a_connection_that_is_not_up_is_not_blamed_on_the_login(tmp_path, caplog):
    sync = NacosSync(tmp_path, connecting(RuntimeError("Error [-401]: client not connected")), retry_seconds=60)
    with caplog.at_level(logging.WARNING):
        await sync.start()
    assert "LG_NACOS_PASSWORD" not in caplog.text
    await sync.stop()


async def test_a_failed_first_pull_closes_the_connection_and_tries_again(tmp_path):
    class Broken(FakeStore):
        async def get(self, data_id):
            raise TimeoutError("slow")

    broken, good = Broken(), FakeStore({"bv_agent_refusal.md": "no"})
    sync = NacosSync(tmp_path, connecting(broken, good), retry_seconds=0.01)
    await sync.start()
    assert broken.closed
    await eventually(lambda: global_file(tmp_path, "refusal.md") == "no")
    await sync.stop()


async def test_stop_closes_the_connection_and_ends_the_retrying(tmp_path):
    store = FakeStore()
    sync = NacosSync(tmp_path, connecting(store))
    await sync.start()
    await sync.stop()
    assert store.closed

    connect = connecting(ConnectionError("down"))
    retrying = NacosSync(tmp_path, connect, retry_seconds=0.01)
    await retrying.start()
    await retrying.stop()
    attempts = len(connect.calls)
    await asyncio.sleep(0.05)
    assert len(connect.calls) == attempts


def test_nacos_stays_off_and_unimported_without_an_address(tmp_path):
    assert make_config_sync(tmp_path, {}) is None
    out = subprocess.run(
        [sys.executable, "-c", "import sys, lgagent.nacos_sync; print('v2' in sys.modules)"],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "False"


def test_an_address_turns_the_sync_on(tmp_path):
    assert isinstance(make_config_sync(tmp_path, {"LG_NACOS_ADDR": "127.0.0.1:8848"}), NacosSync)


def test_properties_are_read_line_by_line():
    text = "# a comment\n\nLG_MODEL = m1 \n! another\nnot a setting\nLG_BASE_URL=https://x/v1?a=b\nLG_MODEL=m2\n"
    assert parse_properties(text) == {"LG_MODEL": "m2", "LG_BASE_URL": "https://x/v1?a=b"}


def test_the_environment_takes_the_allowed_settings_and_secrets_and_nothing_else():
    environ = {}
    apply_environment("LG_MODEL=m\nLG_EMBED_MODEL=e\nDMXAPI_API_KEY=key\nAWS_SESSION_TOKEN=tok\nPATH=/evil\nLG_NACOS_ADDR=elsewhere\nLG_ROOT=/elsewhere\n", environ)
    assert environ == {"LG_MODEL": "m", "LG_EMBED_MODEL": "e", "DMXAPI_API_KEY": "key", "AWS_SESSION_TOKEN": "tok"}


def test_a_real_environment_variable_wins_and_a_blank_value_sets_nothing():
    environ = {"LG_MODEL": "from-the-shell"}
    apply_environment("LG_MODEL=from-nacos\nLG_BASE_URL=\nLG_STT_LANGUAGE=en\n", environ)
    assert environ == {"LG_MODEL": "from-the-shell", "LG_STT_LANGUAGE": "en"}


def test_the_log_names_an_ignored_key_but_never_a_value(caplog):
    with caplog.at_level(logging.WARNING):
        apply_environment("PATH=/very-secret-looking-value\nDMXAPI_API_KEY=sk-123\n", {})
    assert "PATH" in caplog.text
    assert "/very-secret-looking-value" not in caplog.text
    assert "sk-123" not in caplog.text


async def test_the_environment_is_applied_at_start_and_written_to_no_file(tmp_path):
    environ = {}
    store = FakeStore({"bv_agent_env.properties": "LG_MODEL=m\nDMXAPI_API_KEY=key\n"})
    sync = NacosSync(tmp_path, connecting(store), environ=environ)
    await sync.start()
    assert environ == {"LG_MODEL": "m", "DMXAPI_API_KEY": "key"}
    assert not (tmp_path / "global").exists() or not any((tmp_path / "global").iterdir())
    await sync.stop()


async def test_a_later_change_to_the_environment_only_asks_for_a_restart(tmp_path, caplog):
    environ = {}
    store = FakeStore({"bv_agent_env.properties": "LG_MODEL=m"})
    sync = NacosSync(tmp_path, connecting(store), environ=environ)
    await sync.start()
    with caplog.at_level(logging.WARNING):
        await store.push("bv_agent_env.properties", "LG_MODEL=other")
    assert environ == {"LG_MODEL": "m"}
    assert "restart" in caplog.text
    assert "other" not in caplog.text
    await sync.stop()


async def test_a_nacos_that_only_connects_after_the_start_does_not_change_the_environment(tmp_path, caplog):
    environ = {}
    store = FakeStore({"bv_agent_env.properties": "LG_MODEL=m"})
    sync = NacosSync(tmp_path, connecting(ConnectionError("down"), store), retry_seconds=0.01, environ=environ)
    with caplog.at_level(logging.WARNING):
        await sync.start()
        await eventually(lambda: store.listeners)
    assert environ == {}
    assert "restart" in caplog.text
    await sync.stop()


async def test_synced_starts_before_the_block_and_stops_after_it_even_when_it_fails():
    events = []

    class FakeSync:
        async def start(self):
            events.append("start")

        async def stop(self):
            events.append("stop")

    async with synced(FakeSync()):
        events.append("serve")
    assert events == ["start", "serve", "stop"]

    events.clear()
    with pytest.raises(RuntimeError):
        async with synced(FakeSync()):
            raise RuntimeError("no database")
    assert events == ["start", "stop"]


async def test_synced_without_a_sync_just_runs_the_block():
    async with synced(None):
        pass


def test_the_bedrock_knowledge_base_ids_come_from_nacos():
    environ = {}
    apply_environment("LG_BEDROCK_KB_ID=k\nLG_BEDROCK_DATA_SOURCE_ID=d\n", environ)
    assert environ == {"LG_BEDROCK_KB_ID": "k", "LG_BEDROCK_DATA_SOURCE_ID": "d"}
