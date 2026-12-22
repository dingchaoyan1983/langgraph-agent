# 02: Nacos 的 Data ID 改名合并，并把环境变量和密钥放进 Nacos

**Goal:** Nacos 里只用四个 `bv_agent_` 开头的 Data ID：一份合并的 JSON 配置（MCP 服务和命令白名单）、话题限制、拒绝语，以及一份合并的环境变量 properties（模型等设置和密钥）；同时处理代码审查提出的问题。

**Architecture:**

- 沿用 `01-nacos-config.md` 的结构：`NacosSettings` → `Mirror` → `NacosSync` → `connect_sdk`，SDK 的接缝 `ConfigStore` 不变。
- **文件类配置**仍然镜像成 `LG_ROOT/global/` 下的原有文件名（`mcp.json`、`shell.json`、`topics.md`、`refusal.md`），现有加载器不改。变化只在 Nacos 一侧：
  - `bv_agent_config.json` 是一个 JSON 对象，`mcp` 一节写成 `global/mcp.json`，`shell` 一节写成 `global/shell.json`（重新序列化，不再逐字节相同）。
  - `bv_agent_topics.md` → `global/topics.md`，`bv_agent_refusal.md` → `global/refusal.md`。
- **环境变量**：`bv_agent_env.properties`（`KEY=value`，`#` 注释）里的白名单键，在服务启动时写进进程环境变量，**不写文件**。真实环境变量优先，Nacos 其次，代码默认值最后。启动之后它的变化不生效，只记一条"需重启"的警告。
- **启动顺序**：`serve()` 里 `make_transcriber()` 在创建应用之前就会读 `LG_STT_*`、`DMXAPI_API_KEY`，所以同步器要挪到 `serve()` 最前面，用一个 `synced(config_sync)` 异步上下文包住整个服务；`create_app` 不再接收 `config_sync`（撤销 `01` 的 Task 6 里对 `create_app` 和 `tests/test_serve.py` 的改动）。
- 数据流（环境变量）：`serve()` → `synced()` → `NacosSync.start()` → `store.get("bv_agent_env.properties")` → `apply_environment()` → `os.environ` → 之后 `make_model()`、`make_transcriber()` 等读到。

**Tech Stack:** Python 3.12、`nacos-sdk-python` 3.2.0（已装）、pytest（`asyncio_mode = "auto"`）。

**Spec:** 无独立 spec；需求来自对话（见 Global Constraints）。设计背景见 `.scratch/nacos-config/plans/01-nacos-config.md`、`docs/adr/0007-nacos-config-mirrored-to-local-files.md`。

**Ticket:** 无。

**Global Constraints:**

- **Data ID（用户指定前缀 `bv_agent_`，两两合并）**：`bv_agent_config.json`（合并 mcp 和 shell）、`bv_agent_topics.md`、`bv_agent_refusal.md`、`bv_agent_env.properties`（合并环境变量和密钥）。旧的 `mcp.json`、`shell.json`、`topics.md`、`refusal.md` 四个 Data ID 作废。**待用户确认：** 合并后的两个名字 `bv_agent_config.json`、`bv_agent_env.properties` 是我取的；话题限制和拒绝语不合并、各自一个 Data ID。
- **`bv_agent_config.json` 的形状**：`{"mcp": {<服务名>: <配置>}, "shell": {"allowlist": [...]}}`，`mcp` 一节的内容就是原来 `mcp.json` 的内容。某一节缺失或为 `null` 就等于没配置它；JSON 不合法、或顶层不是对象时，整份忽略、文件保持不动、记警告，警告里不写内容（里面可能有凭证）。
- **环境变量白名单**（只有这些键会被接受，其他键忽略并按名字告警，不记值）：
  - 设置类：`LG_PROVIDER`、`LG_BASE_URL`、`LG_MODEL`、`LG_GUARD_MODEL`、`LG_MODEL_TIMEOUT`、`LG_REASONING_EFFORT`、`LG_EMBED_MODEL`、`LG_STT_PROVIDER`、`LG_STT_MODEL`、`LG_STT_LANGUAGE`、`LG_STT_REGION`、`AWS_REGION`。**`LG_EMBED_MODEL` 是用户明确要求加入的**；已知风险要写进文档：换了 embedding 模型后旧向量不兼容，要在界面里删掉所有文档再重新上传（只改 Nacos 并重启，旧索引会悄悄检索不准）；它只在启动时读一次。
  - 密钥类（用户明确要求放进 Nacos）：`DMXAPI_API_KEY`、`AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`、`AWS_SESSION_TOKEN`、`AWS_BEARER_TOKEN_BEDROCK`。
  - 不放：`LG_NACOS_*` 和 `LG_ROOT`（连 Nacos 之前就要用）、`LG_HOST`、`LG_PORT`、`LG_PUBLIC_URL`、`LG_OAUTH_REDIRECT_URI`、`LG_WEB_PORT`、`LGAGENT_URL`、`LG_ENV_FILE`（实例或脚本相关）、`AWS_PROFILE`、`AWS_CA_BUNDLE`（指向本机的 profile 和文件路径，不是密钥）。
- **优先级**：真实环境变量 > Nacos > 代码默认值。值为空的键忽略（空值不会把环境变量设成空串）。
- **生效时机**：只在启动时读一次，改了要重启。启动时没连上 Nacos、之后才连上（后台重试）时，环境变量不再应用，只记警告说要重启。文件类配置照旧：下一个 Run 生效。
- **密钥处理**：只写进 `os.environ`，不镜像成文件、不写日志、不进异常消息。**已知限制，要写进文档**：Nacos 里是明文；SDK 的缓存目录 `LG_ROOT/.nacos/cache` 会明文保存这份配置，只有服务器上有权限的人能看到。
- 其余约束沿用 `01-nacos-config.md`：只在 `lgagent serve` 连 Nacos；`LG_NACOS_*` 变量不变；SDK 缓存和日志在 `LG_ROOT/.nacos/`；写文件用 `write_bytes` 加 `os.replace`；改带中文的文件只用 edit 或 create 工具；命令用 `uv run --no-sync`；不要停用户正在运行的 `lgagent serve`。
- **一并处理代码审查的意见**（用户未单独回复，按我的建议做；不想做就在批准时说）：ADR 过时的一条；`Mirror` 先记录后写文件；`managed.json` 内容异常时容错；单个文件写失败不拖垮整次连接，日志措辞改准；`NacosSettings.password` 不进 `repr`；默认值提成常量；给 `AUTH_FAILURE` 补注释。**不做：** 取消时可能泄露 SDK 连接（场景很窄）、`verify_live.py` 只覆盖一个 Data ID 的问题以新脚本替代。
- 本机 Nacos 里已按旧名字发布了四个配置，Task 6 会按新名字重新发布，并用 SDK 删掉旧的（Nacos MCP 没有删除工具）。

**Checks:**

- 项目没有 Python 类型检查命令，没有 typecheck 一项。
- 聚焦测试：`uv run --no-sync pytest tests/test_nacos_sync.py -q`；Task 5 另加 `tests/test_serve.py`。
- 最后一个 Task：`uv run --no-sync pytest -q`。基线：改动前 823 passed、2 skipped。

## Task 1: `Mirror` 加固：先记录后写文件，容忍坏的 `managed.json`

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（`Mirror.apply`、`Mirror._managed`）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `Mirror`（01 的 Task 3）。
- Produces: `Mirror.apply(name: str, content: str | None) -> None` 行为不变；`name` 现在明确是本地文件名；写文件之前先把 `name` 记入 `managed.json`；`managed.json` 里不是字符串列表的内容当作空。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_nacos_sync.py` 里 `test_mirror_remembers_what_it_wrote_across_restarts` 之后加：

```python
def test_mirror_records_a_file_before_writing_it(tmp_path, monkeypatch):
    mirror = Mirror(tmp_path)

    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(Mirror, "_replace", staticmethod(fail))
    with pytest.raises(OSError):
        mirror.apply("topics.md", "billing")
    monkeypatch.undo()
    assert "topics.md" in json.loads((tmp_path / ".nacos" / "managed.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("damaged", ["5", '{"a": 1}', '[1, "mcp.json"]', "not json"])
def test_mirror_treats_a_damaged_record_as_empty(tmp_path, damaged):
    (tmp_path / ".nacos").mkdir()
    (tmp_path / ".nacos" / "managed.json").write_text(damaged, encoding="utf-8")
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "mcp.json").write_text("{}")
    Mirror(tmp_path).apply("mcp.json", "")
    assert (tmp_path / "global" / "mcp.json").exists()
```

并在文件顶部导入加 `import json`。

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q -k "records_a_file or damaged"
```

Expected: `records_a_file` 因记录里没有 `topics.md` 失败；`damaged` 里的 `5`、`{"a": 1}` 两个因 `TypeError` 或错误地把键当作文件名失败（`[1, "mcp.json"]` 会把 `mcp.json` 当成已管理而删掉文件）。

- [ ] **Step 3: 最小实现**

把 `Mirror.apply` 和 `Mirror._managed` 换成：

```python
    def apply(self, name: str, content: str | None) -> None:
        """`name` is the file under `root/global`. It is recorded before it is written: a file that is on disk but not recorded could never be removed again."""
        path = self._global / name
        managed = self._managed()
        if content and content.strip():
            if name not in managed:
                self._remember(managed | {name})
            path.parent.mkdir(parents=True, exist_ok=True)
            self._replace(path, content)
        elif name in managed:
            path.unlink(missing_ok=True)
            self._remember(managed - {name})

    def _managed(self) -> set[str]:
        try:
            names = json.loads(self._state.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return set()
        return set(names) if isinstance(names, list) and all(isinstance(n, str) for n in names) else set()
```

Expected: 只改这两个方法。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 全部通过（原有 20 个加新增 5 个，共 25 个）。

## Task 2: 新的 Data ID 和合并的 `bv_agent_config.json`

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（常量、`Mirror.apply_config`、`NacosSync` 的分发和错误隔离）
- Test: `tests/test_nacos_sync.py`（新增 `apply_config` 的测试；改写 `NacosSync` 那一组测试里用到的 Data ID）

**Interfaces:**

- Consumes: `Mirror.apply(name, content)`（Task 1）。
- Produces:
  - 常量：`CONFIG_ID = "bv_agent_config.json"`、`ENV_ID = "bv_agent_env.properties"`、`TEXT_FILES = {"bv_agent_topics.md": "topics.md", "bv_agent_refusal.md": "refusal.md"}`、`CONFIG_FILES = {"mcp": "mcp.json", "shell": "shell.json"}`、`DATA_IDS = (CONFIG_ID, *TEXT_FILES, ENV_ID)`。
  - `Mirror.apply_config(content: str | None) -> None`。
  - `NacosSync._apply(data_id: str, content: str | None, at_start: bool) -> None`（环境变量那一支在 Task 3 实现，这里先留给 Task 3 补）、`NacosSync._apply_safely(...)`。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写 `apply_config` 的失败测试**

在 `tests/test_nacos_sync.py` 的 `Mirror` 测试之后加：

```python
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
```

Expected: 文件保存。

- [ ] **Step 2: 改写 `NacosSync` 那一组测试的 Data ID，并加新的分发测试**

把下面这些测试里的 Data ID 换成新名字（逻辑不变，只改键和断言的文件名）：

```python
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
```

其余用到 `FakeStore()` 空配置的测试（`rejected_login`、`not_up`、`stop`）不用改。并新增：

```python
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
```

Expected: 文件保存。

- [ ] **Step 3: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: `Mirror` 没有 `apply_config`，`NacosSync` 仍按旧 Data ID 拉取，多个测试失败。

- [ ] **Step 4: 最小实现**

`nacos_sync.py` 里，把 `DATA_IDS = (...)` 那一行换成常量组：

```python
CONFIG_ID = "bv_agent_config.json"
ENV_ID = "bv_agent_env.properties"
TEXT_FILES = {"bv_agent_topics.md": "topics.md", "bv_agent_refusal.md": "refusal.md"}
CONFIG_FILES = {"mcp": "mcp.json", "shell": "shell.json"}
DATA_IDS = (CONFIG_ID, *TEXT_FILES, ENV_ID)
```

在 `Mirror` 里 `apply` 之后加：

```python
    def apply_config(self, content: str | None) -> None:
        """One JSON object holds several of the files, one section each. What cannot be read changes nothing: the files stay as they are, and the text is not quoted because it may hold credentials."""
        try:
            sections = json.loads(content) if content and content.strip() else {}
            if not isinstance(sections, dict):
                raise ValueError("the top level must be an object")
        except ValueError as err:
            logger.warning("%s ignored, the files stay as they are: %s", CONFIG_ID, err)
            return
        for key, name in CONFIG_FILES.items():
            section = sections.get(key)
            self.apply(name, None if section is None else json.dumps(section, ensure_ascii=False, indent=2))
```

`NacosSync` 里，把 `_attach`、`_changed` 换成下面的版本，并加 `_apply`、`_apply_safely`（环境变量那一支先留空实现，Task 3 补）：

```python
    async def _attach(self, at_start: bool) -> None:
        store = await self._connect()
        try:
            for data_id in DATA_IDS:
                self._apply_safely(data_id, await store.get(data_id), at_start)
                await store.watch(data_id, self._changed(data_id))
        except BaseException:
            await store.close()
            raise
        self._store = store

    def _apply(self, data_id: str, content: str | None, at_start: bool) -> None:
        if data_id == CONFIG_ID:
            self._mirror.apply_config(content)
        elif data_id in TEXT_FILES:
            self._mirror.apply(TEXT_FILES[data_id], content)

    def _apply_safely(self, data_id: str, content: str | None, at_start: bool) -> None:
        """One file that cannot be written must not keep the others, or the connection, from working."""
        try:
            self._apply(data_id, content, at_start)
        except OSError as err:
            logger.warning("cannot write the files of %s from Nacos: %s", data_id, err)

    def _changed(self, data_id: str) -> Callable[[str], Awaitable[None]]:
        async def on_change(content: str) -> None:
            self._apply_safely(data_id, content, False)

        return on_change
```

`start()` 里 `self._try_attach()` 改成 `self._try_attach(at_start=True)`；`_retry()` 里改成 `self._try_attach(at_start=False)`；`_try_attach` 签名改成 `async def _try_attach(self, at_start: bool) -> bool:`，里面 `await self._attach(at_start)`。

Expected: 其他方法不变。

- [ ] **Step 5: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 全部通过。

## Task 3: `bv_agent_env.properties`：环境变量和密钥，只在启动时应用

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（常量 `ENV_KEYS`、`SECRET_ENV_KEYS`；`parse_properties`、`apply_environment`；`NacosSync.__init__` 加 `environ`，`_apply` 补环境变量分支；`make_config_sync` 不变）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `ENV_ID`、`NacosSync._apply`（Task 2）。
- Produces:
  - `ENV_KEYS: frozenset[str]`、`SECRET_ENV_KEYS: frozenset[str]`。
  - `parse_properties(text: str) -> dict[str, str]`：按行 `KEY=value`，忽略空行、以 `#` 或 `!` 开头的行和没有 `=` 的行，键和值都去掉首尾空白，重复的键取后一个。
  - `apply_environment(content: str | None, environ: MutableMapping[str, str] = os.environ) -> None`。
  - `NacosSync(root, connect, retry_seconds=RETRY_SECONDS, environ=os.environ)`。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_nacos_sync.py` 里，导入补上 `apply_environment`、`parse_properties`，文件末尾追加：

```python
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
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ImportError: cannot import name 'apply_environment'`。

- [ ] **Step 3: 最小实现**

`nacos_sync.py` 导入里 `from collections.abc import Awaitable, Callable, Mapping` 改成 `from collections.abc import Awaitable, Callable, Mapping, MutableMapping`。在 `DATA_IDS` 之后加：

```python
ENV_KEYS = frozenset({
    "LG_PROVIDER", "LG_BASE_URL", "LG_MODEL", "LG_GUARD_MODEL", "LG_MODEL_TIMEOUT", "LG_REASONING_EFFORT", "LG_EMBED_MODEL",
    "LG_STT_PROVIDER", "LG_STT_MODEL", "LG_STT_LANGUAGE", "LG_STT_REGION", "AWS_REGION",
})
SECRET_ENV_KEYS = frozenset({
    "DMXAPI_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
})
```

在 `ConfigStore` 之前（`AUTH_FAILURE` 之后）加：

```python
def parse_properties(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()
    return values


def apply_environment(content: str | None, environ: MutableMapping[str, str] = os.environ) -> None:
    """Puts the allowed keys into the environment unless it already has them: a real environment variable wins. The log names an ignored key and never shows a value."""
    for key, value in parse_properties(content or "").items():
        if key not in ENV_KEYS | SECRET_ENV_KEYS:
            logger.warning("%s: %s is not a setting Nacos may provide, ignored", ENV_ID, key)
        elif value and key not in environ:
            environ[key] = value
```

`NacosSync.__init__` 改成：

```python
    def __init__(self, root: Path, connect: Callable[[], Awaitable[ConfigStore]], retry_seconds: float = RETRY_SECONDS, environ: MutableMapping[str, str] = os.environ):
        self._mirror = Mirror(root)
        self._connect = connect
        self._retry_seconds = retry_seconds
        self._environ = environ
        self._store: ConfigStore | None = None
        self._retrying: asyncio.Task | None = None
```

`_apply` 补上环境变量分支（放在最后）：

```python
        elif at_start:
            apply_environment(content, self._environ)
        elif content and content.strip():
            logger.warning("%s is only read when the server starts: restart it to apply the change", ENV_ID)
```

Expected: 环境变量只在 `at_start=True` 时进环境；之后的变化（监听回调、后台重试）只记警告，且警告里没有任何值。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 全部通过。

## Task 4: `NacosSettings` 的审查意见：密码不进 `repr`，默认值提成常量

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（导入 `field`；`NacosSettings`；`AUTH_FAILURE` 上方加一行注释）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `NacosSettings`（01 的 Task 2）。
- Produces: 常量 `DEFAULT_NAMESPACE = "public"`、`DEFAULT_GROUP = "DEFAULT_GROUP"`；`NacosSettings.password` 不出现在 `repr` 里。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

```python
def test_the_password_does_not_show_in_the_repr_of_the_settings():
    settings = NacosSettings.from_env({"LG_NACOS_ADDR": "x:8848", "LG_NACOS_USERNAME": "nacos", "LG_NACOS_PASSWORD": "s3cret-pw"})
    assert "s3cret-pw" not in repr(settings)
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q -k repr_of_the_settings
```

Expected: 失败，`repr` 里含密码。

- [ ] **Step 3: 最小实现**

`from dataclasses import dataclass` 改成 `from dataclasses import dataclass, field`。在 `DATA_IDS` 之前加两个常量，并改 `NacosSettings`：

```python
DEFAULT_NAMESPACE = "public"
DEFAULT_GROUP = "DEFAULT_GROUP"
```

```python
@dataclass(frozen=True)
class NacosSettings:
    addr: str
    namespace: str = DEFAULT_NAMESPACE
    group: str = DEFAULT_GROUP
    username: str | None = None
    password: str | None = field(default=None, repr=False)
```

`from_env` 里的两处 `or "public"`、`or "DEFAULT_GROUP"` 换成 `or DEFAULT_NAMESPACE`、`or DEFAULT_GROUP`；`connect_sdk` 里的 `settings.namespace == "public"` 换成 `settings.namespace == DEFAULT_NAMESPACE`。`AUTH_FAILURE` 上方加注释：

```python
# `(?<!-)` keeps the SDK's "Error [-401]: client not connected" from being blamed on the login.
```

Expected: 行为不变，只有 `repr` 和常量。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 全部通过。

## Task 5: `synced()` 包住整个服务，撤销 `create_app` 的 `config_sync`

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（导入 `asynccontextmanager`；加 `synced`）
- Modify: `src/lgagent/server.py`（导入；`create_app` 签名、文档字符串、lifespan 恢复原样；`serve`）
- Modify: `tests/test_serve.py`（删掉 01 的 Task 6 加的两个 `config_sync` 测试）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `NacosSync.start()/stop()`（Task 2）、`make_config_sync`。
- Produces: `synced(config_sync: NacosSync | None)`：异步上下文管理器，进入时 `start()`，退出（包括异常）时 `stop()`；传 `None` 什么也不做。`create_app(engine_factory, transcribe=None)` 恢复成改动前的签名。

**Checks:**

- `uv run --no-sync pytest tests/test_serve.py tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_nacos_sync.py` 里导入补上 `synced`，末尾追加：

```python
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
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ImportError: cannot import name 'synced'`。

- [ ] **Step 3: 实现 `synced`**

`nacos_sync.py` 导入加 `from contextlib import asynccontextmanager`，在 `make_config_sync` 之后加：

```python
@asynccontextmanager
async def synced(config_sync: NacosSync | None):
    """Runs the sync around a block. Its settings are in the environment before the block starts, which is why the server's startup goes inside it."""
    if config_sync:
        await config_sync.start()
    try:
        yield
    finally:
        if config_sync:
            await config_sync.stop()
```

Expected: 其他代码不变。

- [ ] **Step 4: 改 `server.py` 和 `tests/test_serve.py`**

`server.py`：`from .nacos_sync import make_config_sync` 改成 `from .nacos_sync import make_config_sync, synced`。`create_app` 恢复成：

```python
def create_app(engine_factory, transcribe=None) -> FastAPI:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does. `transcribe` turns a WAV recording into text; without it there is no voice input."""
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with engine_factory() as engine:
            app.state.engine = engine
            yield
```

`serve` 改成：

```python
async def serve(args: argparse.Namespace) -> None:
    # The Nacos settings go into the environment first: the models and the transcriber read it when they are made.
    async with synced(make_config_sync(ROOT)):
        def engine_factory():
            return Engine.open(DB_PATH, make_model(), guard_model=make_guard_model(), embed_model=make_embed_model(), root=ROOT, allow_private_urls=True, oauth_redirect_uri=f"{args.public_url}/oauth/callback")

        # Open streams must not hold the shutdown: the Runs behind them go on without a subscriber anyway.
        config = uvicorn.Config(create_app(engine_factory, transcribe=make_transcriber()), host=args.host, port=args.port, timeout_graceful_shutdown=5)
        await Server(config).serve()
```

`tests/test_serve.py`：删除 `test_lifespan_starts_the_config_sync_before_the_engine_and_stops_it_after` 和 `test_lifespan_stops_the_config_sync_when_the_engine_cannot_open` 两个测试，文件里不再有 `config_sync`。

Expected: `git diff 2c315a9 -- tests/test_serve.py` 为空；`server.py` 相对基线只多一处导入和 `serve` 里的 `async with`。

- [ ] **Step 5: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_serve.py tests/test_nacos_sync.py -q
```

Expected: 全部通过。

## Task 6: 实机验证、重新发布并清理旧的 Data ID

**Files:**

- Modify: `.scratch/nacos-config/verify_live.py`

**Interfaces:**

- Consumes: `make_config_sync(root, env)`、`CONFIG_ID`、`ENV_ID`、`TEXT_FILES`（Task 2、3）；SDK 的 `ConfigParam`、`NacosConfigService`；Nacos MCP 的 `nacos-publish_config`。

**Checks:**

- `uv run --no-sync python .scratch/nacos-config/verify_live.py`（2.5.5 和 3.3.1 各一次）

- [ ] **Step 1: 改写验证脚本**

用专用分组 `LGAGENT_VERIFY`，四个新 Data ID 都覆盖，并验证环境变量只在启动时进入进程环境。把 `main()` 之前的常量和 `main()` 换成：

```python
from lgagent.nacos_sync import CONFIG_ID, ENV_ID, make_config_sync

GROUP = "LGAGENT_VERIFY"
TOPICS_ID = "bv_agent_topics.md"
REFUSAL_ID = "bv_agent_refusal.md"
WATCHED = {"LG_STT_LANGUAGE": "en", "AWS_SESSION_TOKEN": "verify-token"}


async def until(check, what: str, seconds: float = 10.0) -> None:
    for _ in range(int(seconds / 0.1)):
        if check():
            print("ok:", what)
            return
        await asyncio.sleep(0.1)
    raise SystemExit(f"FAILED: {what}")


async def main() -> None:
    env = {**os.environ, "LG_NACOS_GROUP": GROUP}
    saved = {key: os.environ.pop(key, None) for key in WATCHED}
    root = Path(tempfile.mkdtemp())
    builder = ClientConfigBuilder().server_address(env["LG_NACOS_ADDR"]).namespace_id("").cache_dir(str(root / "admin-cache")).log_dir(str(root / "admin-logs"))
    if env.get("LG_NACOS_USERNAME"):
        builder = builder.username(env["LG_NACOS_USERNAME"]).password(env["LG_NACOS_PASSWORD"])
    admin = await NacosConfigService.create_config_service(builder.build())

    async def publish(data_id: str, content: str) -> None:
        await admin.publish_config(ConfigParam(data_id=data_id, group=GROUP, content=content))

    async def remove(data_id: str) -> None:
        await admin.remove_config(ConfigParam(data_id=data_id, group=GROUP))

    glob = root / "global"
    sync = make_config_sync(root, env)
    try:
        glob.mkdir()
        (glob / "topics.md").write_text("hand-written")
        for data_id in (CONFIG_ID, TOPICS_ID, REFUSAL_ID, ENV_ID):
            await remove(data_id)
        await publish(ENV_ID, "\n".join(f"{key}={value}" for key, value in WATCHED.items()))
        await sync.start()
        print("nothing in Nacos leaves the hand-written file:", (glob / "topics.md").read_text() == "hand-written")
        print("environment applied at start:", all(os.environ.get(key) == value for key, value in WATCHED.items()))

        await publish(CONFIG_ID, '{"mcp": {"docs": {"transport": "streamable_http", "url": "https://x.example/mcp"}}, "shell": {"allowlist": ["pwd"]}}')
        await until(lambda: (glob / "mcp.json").exists() and (glob / "shell.json").exists(), "one config becomes the mcp and shell files")
        await publish(CONFIG_ID, '{"mcp": {}}')
        await until(lambda: not (glob / "shell.json").exists(), "a removed section removes its file")

        await publish(TOPICS_ID, "from nacos\nline two")
        await until(lambda: (glob / "topics.md").read_bytes() == b"from nacos\nline two", "topics are mirrored")
        await publish(REFUSAL_ID, "no")
        await until(lambda: (glob / "refusal.md").exists(), "the refusal is mirrored")
        await remove(TOPICS_ID)
        await until(lambda: not (glob / "topics.md").exists(), "a delete removes the file the sync wrote")

        await publish(ENV_ID, "LG_STT_LANGUAGE=zh-CN")
        await asyncio.sleep(2)
        print("an environment change after the start is not applied:", os.environ.get("LG_STT_LANGUAGE") == "en")
    finally:
        await sync.stop()
        for data_id in (CONFIG_ID, TOPICS_ID, REFUSAL_ID, ENV_ID):
            await remove(data_id)
        await admin.shutdown()
        shutil.rmtree(root, ignore_errors=True)
        for key, value in saved.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value


asyncio.run(main())
```

Expected: 保存；`uv run --no-sync python -m py_compile .scratch/nacos-config/verify_live.py` 无输出。

- [ ] **Step 2: 对 2.5.5 和 3.3.1 各运行一次**

```powershell
$env:LG_NACOS_ADDR = '127.0.0.1:8848'
uv run --no-sync python .scratch/nacos-config/verify_live.py
& "$HOME\Documents\software\nacos-2.5.5\bin\shutdown.cmd"
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 3.3.1
uv run --no-sync python .scratch/nacos-config/verify_live.py
& "$HOME\Documents\software\nacos-3.3.1\bin\shutdown.cmd"
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 2.5.5
```

Expected（每个版本）：

```
nothing in Nacos leaves the hand-written file: True
environment applied at start: True
ok: one config becomes the mcp and shell files
ok: a removed section removes its file
ok: topics are mirrored
ok: the refusal is mirrored
ok: a delete removes the file the sync wrote
an environment change after the start is not applied: True
```

最后一条命令把本机 Nacos 恢复成 2.5.5 在运行。

- [ ] **Step 3: 在本机 Nacos 里按新名字发布，并删掉旧的四个**

用 Nacos MCP 的 `nacos-publish_config`（`group: DEFAULT_GROUP`）发布四个配置：

- `bv_agent_config.json`（`configType: json`）：

```json
{
  "mcp": {
    "docs": {
      "transport": "streamable_http",
      "url": "https://mcp.example.com/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    },
    "files": {
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]
    }
  },
  "shell": { "allowlist": ["pwd", "ls"] }
}
```

- `bv_agent_topics.md`（`configType: text`）：`只回答与公司订单、物流和售后相关的问题。` 换行 `不放行:闲聊、编程题、其他公司的产品咨询。`
- `bv_agent_refusal.md`（`configType: text`）：`抱歉,这个问题不在我能帮助的范围内。订单、物流和售后方面的问题可以继续问我。`
- `bv_agent_env.properties`（`configType: properties`），平铺的一份，只用注释按类别分组（用户选定，没有按 provider 切换的能力）；密钥一律留空，由用户在 Nacos 控制台自己填，我不接触真实密钥：

```
# Read once when the server starts; a real environment variable wins over these. A blank value is ignored.
# The file is flat: LG_MODEL and LG_GUARD_MODEL are one value each, so they must suit the LG_PROVIDER below.

# ---- Common ----
LG_PROVIDER=openai
LG_MODEL_TIMEOUT=60

# ---- Models (openai: a model of LG_BASE_URL; bedrock: a Bedrock model or inference profile ID) ----
LG_MODEL=deepseek-v4.1-flash-1017
LG_GUARD_MODEL=

# ---- Knowledge base (changing it: delete every document in the UI and upload them again, old vectors do not fit) ----
# openai: a model of LG_BASE_URL; bedrock: a Bedrock embedding model ID, e.g. amazon.titan-embed-text-v2:0. Blank means no knowledge base.
LG_EMBED_MODEL=

# ---- LG_PROVIDER=openai ----
LG_BASE_URL=https://www.dmxapi.cn/v1

# ---- LG_PROVIDER=bedrock ----
LG_REASONING_EFFORT=
AWS_REGION=

# ---- Voice input ----
LG_STT_PROVIDER=
# model way (openai only):
LG_STT_MODEL=qwen3.8-omni-flash
# transcribe way (Amazon Transcribe):
LG_STT_LANGUAGE=zh-CN
LG_STT_REGION=

# ---- Secrets: plain text in Nacos and in LG_ROOT/.nacos/cache ----
# openai
DMXAPI_API_KEY=
# bedrock
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_SESSION_TOKEN=
AWS_BEARER_TOKEN_BEDROCK=
```

然后用 SDK 删掉旧的四个 Data ID（Nacos MCP 没有删除工具）：

```powershell
$env:LG_NACOS_ADDR = '127.0.0.1:8848'
uv run --no-sync python -c "import asyncio; from v2.nacos import ClientConfigBuilder, ConfigParam, NacosConfigService
async def main():
    s = await NacosConfigService.create_config_service(ClientConfigBuilder().server_address('127.0.0.1:8848').namespace_id('').build())
    for d in ('mcp.json', 'shell.json', 'topics.md', 'refusal.md'):
        await s.remove_config(ConfigParam(data_id=d, group='DEFAULT_GROUP'))
    await s.shutdown()
asyncio.run(main())"
```

Expected: 四个新配置发布成功；旧的四个被删除；再用 `make_config_sync` 镜像到一个临时目录，`mcp.json`、`shell.json`、`topics.md`、`refusal.md` 四个文件都在，进程环境里有 `LG_MODEL` 等，临时目录用完删除。

## Task 7: 文档，并跑完整测试

**Files:**

- Modify: `docs/adr/0007-nacos-config-mirrored-to-local-files.md`、`CONTEXT.md`（"中心配置"）、`README.md`（环境变量表之后的 Nacos 一节、"配置文件"一节的那句话、Docker 一条）、`.env.example`（Nacos 一节）

**Interfaces:**

- Consumes: 前面各 Task 的行为和实测结论。

**Checks:**

- `uv run --no-sync pytest -q`

- [ ] **Step 1: 改 ADR 0007**

- 第一段：把"把 Nacos 里同名的 Data ID 写成这些文件"改成：四个 `bv_agent_` Data ID 里，三个镜像成 `global/` 下的文件（`bv_agent_config.json` 拆成 `mcp.json` 和 `shell.json`），一个（`bv_agent_env.properties`）在启动时写进进程环境变量。
- Considered Options 里补一条：**环境变量放进 Nacos、启动时读一次（采用）**与**按需重建模型实现热更新（不做，改动大得多）**。
- Consequences 里：删掉"未经证实"那条，换成"已在 2.5.5 和 3.3.1 上实测：读取、推送、删除都可用；SDK 在 2.x 上不把名字 `public` 当作公共命名空间，所以 `connect_sdk` 把它映射成空 ID；创建连接在服务不可达时不会抛异常，第一次 `get` 才失败，启动最多多等约 9 秒"。
- 补一条：环境变量白名单、真实环境变量优先、启动后变化只告警；密钥在 Nacos 和 `LG_ROOT/.nacos/cache` 里是明文，这是用户明确接受的取舍。
- 再补一条：`LG_EMBED_MODEL` 也在白名单里（用户要求）。换了 embedding 模型后旧向量不兼容，要在界面里删掉所有文档再重传；只在 Nacos 里改并重启，旧索引会悄悄检索不准。

Expected: ADR 与实现一致，没有"未经证实"字样。

- [ ] **Step 2: 改 `CONTEXT.md`**

把"中心配置"的定义换成：

```markdown
**中心配置**：
管理员放在 Nacos 里、以 `bv_agent_` 开头的四份配置：MCP 服务与命令白名单（合在一份 JSON 里）、话题限制、拒绝语，以及一份环境变量（模型等设置和密钥）。前三份启用后取代 `agent-data/global` 下的同名文件，改动只影响之后开始的 Run；环境变量只在服务启动时读一次，真实的环境变量优先。在 Nacos 里删掉某份，等于没配置它。用户的个人配置、Skill 不在其中。
_避免_：远程配置、动态配置
```

Expected: 一两句话的定义，没有端口、SDK 等实现细节以外的内容（Data ID 前缀是对管理员可见的约定，保留）。

- [ ] **Step 3: 改 README 和 `.env.example`**

`README.md`：

- "Nacos 中心配置"一节里的 Data ID 表换成四个新名字：`bv_agent_config.json` → `global/mcp.json` 和 `global/shell.json`（JSON 对象，`mcp` 和 `shell` 两节，示例见上）；`bv_agent_topics.md` → `global/topics.md`；`bv_agent_refusal.md` → `global/refusal.md`；`bv_agent_env.properties` → 不写文件，启动时进进程环境变量。
- 加一小节"环境变量和密钥"：`KEY=value`、`#` 注释；白名单（上面 Global Constraints 里两组），并按"通用 / 模型 / 知识库 / openai / bedrock / 语音输入 / 密钥"分类列出每个键属于哪一类、只对哪个 provider 有用；单独提醒 `LG_EMBED_MODEL`：换了之后要在界面里删光文档再重传，不能只改 Nacos 就重启；说明文件是平铺的，`LG_MODEL`、`LG_GUARD_MODEL`、`LG_EMBED_MODEL` 各只有一个值，要和 `LG_PROVIDER` 匹配（openai 填网关上的模型名，bedrock 填 Bedrock 模型或推理配置文件 ID）；真实环境变量优先、空值忽略、不在白名单的键忽略并告警；只在启动时读，改了重启；密钥在 Nacos 和 `LG_ROOT/.nacos/cache` 里是明文，建议用 Nacos 的权限控制，或在云上改用实例角色。
- "配置文件"一节那句话里的文件名保持不变，补一句"由 `bv_agent_config.json` 等 Data ID 写入"。
- 删掉"已在 Nacos 2.5.5 和 3.3.1 上验证；命名空间用默认的 `public` 即可……"之前写过的旧 Data ID 表述。

`.env.example`：Nacos 一节的注释里把 `mcp.json, shell.json, topics.md and refusal.md` 换成四个 `bv_agent_` Data ID，并加一行 `The settings and secrets in bv_agent_env.properties are applied once at start; a real environment variable wins.`。

Expected: README 里不再出现旧的四个 Data ID 作为 Nacos 的 Data ID。

- [ ] **Step 4: 跑完整测试并检查差异**

```powershell
uv run --no-sync pytest -q 2>&1 | Select-Object -Last 6
git --no-pager diff --check
git --no-pager status --short
```

Expected: 全部通过，没有新增失败；`git status` 只含本批次涉及的文件。**浏览器验证：跳过**，改动没有前端界面。
