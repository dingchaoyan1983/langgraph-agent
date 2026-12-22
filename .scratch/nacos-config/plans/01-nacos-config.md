# 01: 增加 Nacos 支持（中心配置）

**Goal:** HTTP 服务设置了 `LG_NACOS_ADDR` 后，把 Nacos 里的四份全局配置（`mcp.json`、`shell.json`、`topics.md`、`refusal.md`）镜像成 `LG_ROOT/global/` 下的同名文件，并在 Nacos 里改动时即时更新；不设置时行为与现在完全一样。

**Architecture:**

- 新增一个模块 `src/lgagent/nacos_sync.py`，现有加载器（`load_servers`、`load_allowlist`、`load_topics`、`load_refusal`）一行不改：它们每次调用都现读文件，所以文件一变，下一个 Run 就用上新内容（MCP 连接池按配置摘要分键，新配置会自然换连接）。
- 模块里四个部分：
  - `NacosSettings`：从 `LG_NACOS_*` 环境变量读连接参数，`LG_NACOS_ADDR` 没设就是 `None`，即不启用。
  - `Mirror`：把 Nacos 内容写成本地文件（原子替换），并在 `LG_ROOT/.nacos/managed.json` 里记住自己写过哪些文件；Nacos 里删掉某份时，只删除自己写过的文件。
  - `NacosSync`：编排。启动时连上 Nacos，对四个 Data ID 各拉取一次并写文件，再各挂一个推送监听；连不上时记警告、沿用本地文件，后台每 30 秒重试创建连接；`stop()` 关闭连接并取消重试。
  - `connect_sdk`：接缝（`ConfigStore` 协议）的真实实现，包装官方 `nacos-sdk-python`（gRPC），在函数内才导入 SDK，所以不启用 Nacos 时不会加载 grpcio。
- 接入点：`create_app(..., config_sync=None)` 的 lifespan 里，先 `start()` 同步器、再打开引擎，关闭时反过来；`serve()` 传入 `make_config_sync(ROOT)`。终端模式（`lgagent` 无 `serve`）不连 Nacos。
- 数据流：Nacos → SDK 监听回调 `(tenant, group, data_id, content)` → `Mirror.apply(data_id, content)` → `LG_ROOT/global/<data_id>` → 下一个 Run 的加载器读到。内容为空（包括 Nacos 里不存在或被删）就是“没有这份配置”。

**Tech Stack:** Python 3.12、`nacos-sdk-python` 3.2.0（新增，gRPC，纯 async）、pytest（`asyncio_mode = "auto"`）、FastAPI lifespan。

**Spec:** 无独立 spec，需求与决定来自对话（grilling 的结论在 Global Constraints）；术语见 `CONTEXT.md` 的“中心配置”，取舍见 `docs/adr/0007-nacos-config-mirrored-to-local-files.md`。

**Ticket:** 无。

**Global Constraints:**

- **范围**：Nacos 只作配置中心；只同步四个 Data ID：`mcp.json`、`shell.json`、`topics.md`、`refusal.md`（Data ID 就是文件名）。个人配置、Skill、模型环境变量不进 Nacos；服务注册、MCP/Skill 注册中心不做。
- **版本**：同时支持 Nacos 2.5.5 和 3.3.1，用官方 `nacos-sdk-python`（gRPC 推送监听），不自己轮询。**Task 1 是闸门**：SDK 对 2.5.5 或 3.3.1 任一版本实测不通，就停下，由用户决定（去掉 2.5.5 支持，或为它补 HTTP 轮询），不要自行降级或继续往下做。
- **启用方式**：设置了 `LG_NACOS_ADDR` 才启用；不设置时行为与以前完全一样，也不导入 SDK。环境变量：`LG_NACOS_ADDR`（`host:port`，如 `127.0.0.1:8848`；带 `http://` 前缀或路径时去掉）、`LG_NACOS_NAMESPACE`（默认 `public`）、`LG_NACOS_GROUP`（默认 `DEFAULT_GROUP`）、`LG_NACOS_USERNAME`、`LG_NACOS_PASSWORD`（要么都设，要么都不设）。没有轮询间隔变量；重试间隔 30 秒写死成常量 `RETRY_SECONDS`。
- **Nacos 为准**：启用后，这四个文件以 Nacos 为准，本地同名的手写文件会被覆盖。Nacos 里没有（不存在、被删或内容为空白）时：同步器写过的文件删除，本地手写、同步器没写过的文件保持不动。
- **生效时机**：改动只影响之后开始的 Run；不处理进行中的 Run。
- **连不上**：启动时连不上 Nacos，服务照常启动，沿用本地文件，记警告，后台每 30 秒重试创建连接，连上后由 SDK 自己重连。账号密码被拒（401/403）要在日志里明确说是鉴权问题。日志里不写密码。
- **入口**：只有 HTTP 服务（`lgagent serve`）连 Nacos；终端模式不连。
- **SDK 缓存和日志**放 `LG_ROOT/.nacos/cache` 和 `LG_ROOT/.nacos/logs`；`agent-data` 已在 `.gitignore`。SDK 走 gRPC，端口是 HTTP 端口加 1000（默认 9848），文档里要写明 Docker 和安全组要放行。
- **文件写入**：用 `write_bytes(text.encode("utf-8"))`，不用 `write_text`（Windows 会把 `\n` 改成 `\r\n`）；先写临时文件再 `os.replace`，加载器不会读到写了一半的文件。
- 改带中文的文件只用 edit 或 create 工具，不要用 PowerShell 管道给 Python 传中文。Windows 控制台是 GBK，脚本里打印 SDK 返回的内容用 `ascii(...)`。
- `uv run` 会先同步项目，若有 `lgagent serve` 在运行，会因 `lgagent.exe` 被占用而报错；Task 1 的 `uv add` 之后，下面的命令都用 `uv run --no-sync`。
- 不新增 ADR 和术语（已写好：`docs/adr/0007-nacos-config-mirrored-to-local-files.md`、`CONTEXT.md` 的“中心配置”）。如果 Task 1 的实测结果和 ADR 里的描述不一致，要改 ADR。

**Checks:**

- 项目没有 Python 类型检查命令（`pyproject.toml` 的开发依赖只有 pytest、pytest-asyncio），所以没有 typecheck 这一项。
- 聚焦测试：`uv run --no-sync pytest tests/test_nacos_sync.py -q`；Task 6 另加 `tests/test_serve.py`。
- 最后一个 Task：`uv run --no-sync pytest -q`。基线（改动前）由 Task 1 记录；改动前就失败的测试不属于本次，新增失败才算问题。

## Task 1: 闸门：用 SDK 对 2.5.5 和 3.3.1 实测，并加依赖

**Files:**

- Modify: `pyproject.toml`、`uv.lock`（`uv add` 生成）
- Create: `.scratch/nacos-config/spike.py`

**Interfaces:**

- Consumes: `v2.nacos` 的 `ClientConfigBuilder`、`ConfigParam`、`NacosConfigService`（`nacos-sdk-python` 3.2.0，顶层包名是 `v2`）；`~/scripts/start-local-services.ps1 -NacosVersion 2.5.5|3.3.1`。
- Produces: 对四个问题的实测结论（下面 Step 5 的表），供 Task 5 的适配器使用；不产生被其他 Task 引用的代码。

**Checks:**

- `uv run --no-sync pytest -q`（只记录基线，不要求全绿）

- [ ] **Step 1: 记录改动前的测试基线**

```powershell
uv run pytest -q 2>&1 | Select-Object -Last 8
```

Expected: 得到 `N passed, M skipped`，以及可能的失败项；把失败的测试名记下来，后面都算“改动前就失败”。

- [ ] **Step 2: 加依赖**

```powershell
uv add "nacos-sdk-python>=3.2,<4"
git --no-pager diff --stat
```

Expected: `pyproject.toml` 多一行 `"nacos-sdk-python>=3.2,<4"`，`uv.lock` 新增约 28 个包；没有其他文件变化。

- [ ] **Step 3: 写验证脚本**

创建 `.scratch/nacos-config/spike.py`：

```python
"""Can nacos-sdk-python 3.2.0 read, listen to and delete configs on this Nacos server?

Run from the repository root, once per server:
    $env:SPIKE_ADDR='127.0.0.1:8848'; uv run --no-sync python .scratch/nacos-config/spike.py
Optional: SPIKE_USER and SPIKE_PASSWORD (Nacos 3.x asks for them), SPIKE_NAMESPACE (default: the public namespace, "").
It only touches the data id spike.txt in the group LGAGENT_SPIKE, and removes it at the end.
"""

import asyncio
import os
import shutil
import tempfile
import time

from v2.nacos import ClientConfigBuilder, ConfigParam, NacosConfigService

GROUP = "LGAGENT_SPIKE"
DATA_ID = "spike.txt"


async def main() -> None:
    addr = os.environ.get("SPIKE_ADDR", "127.0.0.1:8848")
    namespace = os.environ.get("SPIKE_NAMESPACE", "")
    base = tempfile.mkdtemp()
    builder = ClientConfigBuilder().server_address(addr).namespace_id(namespace).cache_dir(f"{base}/cache").log_dir(f"{base}/logs")
    user = os.environ.get("SPIKE_USER")
    if user:
        builder = builder.username(user).password(os.environ["SPIKE_PASSWORD"])
    param = ConfigParam(data_id=DATA_ID, group=GROUP)
    started = time.monotonic()
    service = None
    try:
        service = await NacosConfigService.create_config_service(builder.build())
        print(f"connected in {time.monotonic() - started:.1f}s")
        print("missing config ->", ascii(await service.get_config(param)))
        seen: asyncio.Queue = asyncio.Queue()

        async def listener(tenant, group, data_id, content):
            await seen.put(content)

        await service.add_listener(DATA_ID, GROUP, listener)
        await service.publish_config(ConfigParam(data_id=DATA_ID, group=GROUP, content="one\ntwo"))
        print("pushed on publish ->", ascii(await asyncio.wait_for(seen.get(), 10)))
        await service.remove_config(param)
        print("pushed on delete ->", ascii(await asyncio.wait_for(seen.get(), 10)))
    except Exception as err:
        print(f"FAILED after {time.monotonic() - started:.1f}s: {type(err).__name__}: {ascii(str(err))}")
    finally:
        if service is not None:
            await service.shutdown()
        shutil.rmtree(base, ignore_errors=True)


asyncio.run(main())
```

Expected: 文件保存，语法正确（`uv run --no-sync python -m py_compile .scratch/nacos-config/spike.py` 无输出）。

- [ ] **Step 4: 对 2.5.5 运行**

```powershell
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 2.5.5
$env:SPIKE_ADDR = '127.0.0.1:8848'
uv run --no-sync python .scratch/nacos-config/spike.py
$env:SPIKE_NAMESPACE = 'public'; uv run --no-sync python .scratch/nacos-config/spike.py; Remove-Item Env:SPIKE_NAMESPACE
$env:SPIKE_ADDR = '127.0.0.1:9'; uv run --no-sync python .scratch/nacos-config/spike.py
```

Expected（第一次，命名空间用默认的 `""`）：

```
connected in ...s
missing config -> ''
pushed on publish -> 'one\ntwo'
pushed on delete -> ''
```

第二次（命名空间写 `public`）记下是否同样通过；第三次（连一个没人监听的端口）记下它是抛异常还是一直挂着，以及用了多久。

- [ ] **Step 5: 对 3.3.1 运行**

先在 2.5.5 的 `bin` 目录运行 `shutdown.cmd`，再启动 3.3.1（Nacos 3.x 默认开启鉴权，要用控制台初始化过的管理员账号）：

```powershell
& "$HOME\Documents\software\nacos-2.5.5\bin\shutdown.cmd"
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 3.3.1
$env:SPIKE_ADDR = '127.0.0.1:8848'; $env:SPIKE_USER = 'nacos'; $env:SPIKE_PASSWORD = '<你的密码>'
uv run --no-sync python .scratch/nacos-config/spike.py
$env:SPIKE_PASSWORD = 'wrong-password'; uv run --no-sync python .scratch/nacos-config/spike.py
```

Expected：第一次输出和 2.5.5 相同；第二次（错误密码）打印 `FAILED ...`，把异常类型和消息记下来，并确认消息里没有出现密码。

把结果整理成下表，写进本文件的“Task 1 实测结果”一节（执行时补上，作为 Task 5 的输入）：

| 问题 | 2.5.5 | 3.3.1 |
|---|---|---|
| 命名空间 `""` 和 `public` 是否都能用 | | |
| 配置不存在时 `get_config` 返回什么 | | |
| 发布、删除时监听回调收到的内容 | | |
| 连不上时的行为和耗时 | | |
| 密码错误时的异常类型和消息 | | |

**停止条件（用户已选“停下来让我决定”）：** 任一版本的“监听回调”或“`get_config`”不通，就停止执行，向用户报告并等待计划修订。

- [ ] **Step 6: 提交**

```powershell
git add pyproject.toml uv.lock .scratch/nacos-config
git commit -m "Add nacos-sdk-python and a live spike against Nacos 2.5.5 and 3.3.1" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

Expected: 提交成功（实际提交时机以 `executing-plans` 的批量提交为准）。

## Task 2: `NacosSettings`：读环境变量

**Files:**

- Create: `src/lgagent/nacos_sync.py`
- Create: `tests/test_nacos_sync.py`

**Interfaces:**

- Produces: `NacosSettings(addr: str, namespace: str = "public", group: str = "DEFAULT_GROUP", username: str | None = None, password: str | None = None)`（`frozen` dataclass），`NacosSettings.from_env(env: Mapping[str, str] = os.environ) -> NacosSettings | None`。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_nacos_sync.py`：

```python
import pytest

from lgagent.nacos_sync import NacosSettings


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
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ModuleNotFoundError: No module named 'lgagent.nacos_sync'`。

- [ ] **Step 3: 写最小实现**

创建 `src/lgagent/nacos_sync.py`：

```python
"""Nacos as the source of the administrator's global configuration (the 中心配置).

The four global files under `LG_ROOT/global` are mirrored from Nacos and kept current by the server's push, so the
loaders that read them stay as they are."""

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DATA_IDS = ("mcp.json", "shell.json", "topics.md", "refusal.md")
RETRY_SECONDS = 30
STATE_DIR = ".nacos"


@dataclass(frozen=True)
class NacosSettings:
    addr: str
    namespace: str = "public"
    group: str = "DEFAULT_GROUP"
    username: str | None = None
    password: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "NacosSettings | None":
        """None when `LG_NACOS_ADDR` is not set: Nacos is off."""
        addr = (env.get("LG_NACOS_ADDR") or "").strip()
        if not addr:
            return None
        username = env.get("LG_NACOS_USERNAME") or None
        password = env.get("LG_NACOS_PASSWORD") or None
        if (username is None) != (password is None):
            raise ValueError("LG_NACOS_USERNAME and LG_NACOS_PASSWORD must be set together")
        return cls(
            addr=re.sub(r"^https?://", "", addr).split("/", 1)[0],
            namespace=env.get("LG_NACOS_NAMESPACE") or "public",
            group=env.get("LG_NACOS_GROUP") or "DEFAULT_GROUP",
            username=username,
            password=password,
        )
```

Expected: 实现只含设置读取，不含其他行为。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: `4 passed`。

## Task 3: `Mirror`：把 Nacos 内容写成本地文件

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（导入加 `json`、`Path`；在 `NacosSettings` 之后加 `Mirror`）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `STATE_DIR`、`DATA_IDS`（Task 2）。
- Produces: `Mirror(root: Path)`；`Mirror.apply(data_id: str, content: str | None) -> None`。有内容就原子写入 `root/global/<data_id>` 并记入 `root/.nacos/managed.json`；内容为 `None` 或空白时，只删除记录里的文件。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_nacos_sync.py` 的导入改成 `from lgagent.nacos_sync import Mirror, NacosSettings`，文件末尾追加：

```python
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
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ImportError: cannot import name 'Mirror'`。

- [ ] **Step 3: 写最小实现**

`nacos_sync.py` 的导入加 `import json` 和 `from pathlib import Path`，在 `NacosSettings` 之后追加：

```python
class Mirror:
    """Writes what Nacos holds into `root/global`, and remembers which files are its own: only those are removed when Nacos stops having them."""

    def __init__(self, root: Path):
        self._global = root / "global"
        self._state = root / STATE_DIR / "managed.json"

    def apply(self, data_id: str, content: str | None) -> None:
        path = self._global / data_id
        managed = self._managed()
        if content and content.strip():
            path.parent.mkdir(parents=True, exist_ok=True)
            self._replace(path, content)
            if data_id not in managed:
                self._remember(managed | {data_id})
        elif data_id in managed:
            path.unlink(missing_ok=True)
            self._remember(managed - {data_id})

    def _managed(self) -> set[str]:
        try:
            return set(json.loads(self._state.read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError):
            return set()

    def _remember(self, managed: set[str]) -> None:
        self._state.parent.mkdir(parents=True, exist_ok=True)
        self._replace(self._state, json.dumps(sorted(managed)))

    @staticmethod
    def _replace(path: Path, text: str) -> None:
        """`write_text` would turn `\\n` into `\\r\\n` on Windows; the temporary file keeps a reader from seeing half a file."""
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(text.encode("utf-8"))
        os.replace(temporary, path)
```

Expected: 实现只含镜像逻辑。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: `11 passed`（Task 2 的 4 个，加本 Task 的 7 个：5 个函数，其中参数化的一个展开成 3 个）。

## Task 4: `NacosSync`：启动、监听、重试、停止

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（导入加 `asyncio`、`Awaitable`、`Callable`、`Protocol`；在 `Mirror` 之后加 `ConfigStore`、`describe_failure`、`NacosSync`）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `Mirror`、`DATA_IDS`、`RETRY_SECONDS`（Task 2、3）。
- Produces:
  - `ConfigStore`（`Protocol`）：`async get(data_id: str) -> str`、`async watch(data_id: str, on_change: Callable[[str], Awaitable[None]]) -> None`、`async close() -> None`。
  - `describe_failure(err: Exception) -> str`。
  - `NacosSync(root: Path, connect: Callable[[], Awaitable[ConfigStore]], retry_seconds: float = RETRY_SECONDS)`，`async start() -> None`、`async stop() -> None`。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

`tests/test_nacos_sync.py` 的导入改成下面这样，并在文件末尾追加：

```python
import asyncio
import logging

import pytest

from lgagent.nacos_sync import Mirror, NacosSettings, NacosSync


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
    store = FakeStore({"mcp.json": '{"servers": {}}', "topics.md": "billing"})
    sync = NacosSync(tmp_path, connecting(store))
    await sync.start()
    assert global_file(tmp_path, "mcp.json") == '{"servers": {}}'
    assert global_file(tmp_path, "topics.md") == "billing"
    assert global_file(tmp_path, "shell.json") is None
    assert set(store.listeners) == {"mcp.json", "shell.json", "topics.md", "refusal.md"}
    await sync.stop()


async def test_a_pushed_change_rewrites_the_file_and_an_emptied_config_removes_it(tmp_path):
    store = FakeStore({"topics.md": "billing"})
    sync = NacosSync(tmp_path, connecting(store))
    await sync.start()
    await store.push("topics.md", "billing and refunds")
    assert global_file(tmp_path, "topics.md") == "billing and refunds"
    await store.push("topics.md", "")
    assert global_file(tmp_path, "topics.md") is None
    await sync.stop()


async def test_an_unreachable_nacos_leaves_the_local_files_and_is_retried(tmp_path, caplog):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / "topics.md").write_text("local")
    store = FakeStore({"topics.md": "from nacos"})
    connect = connecting(ConnectionError("down"), store)
    sync = NacosSync(tmp_path, connect, retry_seconds=0.01)
    with caplog.at_level(logging.WARNING):
        await sync.start()
    assert global_file(tmp_path, "topics.md") == "local"
    assert "ConnectionError" in caplog.text
    await eventually(lambda: global_file(tmp_path, "topics.md") == "from nacos")
    await sync.stop()
    assert store.closed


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

    broken, good = Broken(), FakeStore({"refusal.md": "no"})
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
```

（第一行的 `from lgagent.nacos_sync import Mirror, NacosSettings` 要换成 `... Mirror, NacosSettings, NacosSync`，其他导入合并到文件顶部，不要重复。）

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ImportError: cannot import name 'NacosSync'`。

- [ ] **Step 3: 写最小实现**

`nacos_sync.py` 的导入加 `import asyncio`、`from collections.abc import Awaitable, Callable, Mapping`、`from typing import Protocol`，在 `Mirror` 之后追加：

```python
AUTH_FAILURE = re.compile(r"(?<!-)\b40[13]\b|unauthori[sz]ed|forbidden|user not found|wrong password|access token", re.IGNORECASE)


class ConfigStore(Protocol):
    """One Nacos namespace and group: what `NacosSync` needs from the client library."""

    async def get(self, data_id: str) -> str: ...

    async def watch(self, data_id: str, on_change: Callable[[str], Awaitable[None]]) -> None: ...

    async def close(self) -> None: ...


def describe_failure(err: Exception) -> str:
    text = f"{type(err).__name__}: {err}"
    if AUTH_FAILURE.search(str(err)):
        return f"authentication was rejected, check LG_NACOS_USERNAME and LG_NACOS_PASSWORD ({text})"
    return text


class NacosSync:
    """Keeps the files `Mirror` writes current. A Nacos that cannot be reached is not fatal: the local files stay in effect and the connection is retried."""

    def __init__(self, root: Path, connect: Callable[[], Awaitable[ConfigStore]], retry_seconds: float = RETRY_SECONDS):
        self._mirror = Mirror(root)
        self._connect = connect
        self._retry_seconds = retry_seconds
        self._store: ConfigStore | None = None
        self._retrying: asyncio.Task | None = None

    async def start(self) -> None:
        if not await self._try_attach():
            self._retrying = asyncio.create_task(self._retry())

    async def stop(self) -> None:
        if self._retrying:
            self._retrying.cancel()
            await asyncio.gather(self._retrying, return_exceptions=True)
            self._retrying = None
        if self._store:
            await self._store.close()
            self._store = None

    async def _try_attach(self) -> bool:
        try:
            await self._attach()
        except Exception as err:
            logger.warning("Nacos is not usable, the local config files stay in effect: %s", describe_failure(err))
            return False
        return True

    async def _attach(self) -> None:
        store = await self._connect()
        try:
            for data_id in DATA_IDS:
                self._mirror.apply(data_id, await store.get(data_id))
                await store.watch(data_id, self._changed(data_id))
        except BaseException:
            await store.close()
            raise
        self._store = store

    def _changed(self, data_id: str) -> Callable[[str], Awaitable[None]]:
        async def on_change(content: str) -> None:
            try:
                self._mirror.apply(data_id, content)
            except OSError:
                logger.exception("cannot write %s from Nacos", data_id)

        return on_change

    async def _retry(self) -> None:
        while True:
            await asyncio.sleep(self._retry_seconds)
            if await self._try_attach():
                return
```

Expected: 实现覆盖启动、推送、重试、停止。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: `17 passed`（前面的 11 个，加本 Task 的 6 个）。

## Task 5: SDK 适配器和 `make_config_sync`

**Files:**

- Modify: `src/lgagent/nacos_sync.py`（在 `NacosSync` 之后追加 `_SdkStore`、`connect_sdk`、`make_config_sync`）
- Test: `tests/test_nacos_sync.py`

**Interfaces:**

- Consumes: `NacosSettings`、`ConfigStore`、`NacosSync`、`STATE_DIR`；SDK：`v2.nacos.ClientConfigBuilder`、`ConfigParam`、`NacosConfigService`（`create_config_service(client_config)`、`get_config(ConfigParam) -> str`、`add_listener(data_id, group, listener)`、`shutdown()`）；监听回调签名是 `async (tenant, group, data_id, content)`。
- Produces: `async connect_sdk(settings: NacosSettings, root: Path) -> ConfigStore`；`make_config_sync(root: str | Path, env: Mapping[str, str] = os.environ) -> NacosSync | None`。

**Checks:**

- `uv run --no-sync pytest tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_nacos_sync.py` 的导入里加 `import subprocess`、`import sys`、`from lgagent.nacos_sync import make_config_sync`，末尾追加：

```python
def test_nacos_stays_off_and_unimported_without_an_address(tmp_path):
    assert make_config_sync(tmp_path, {}) is None
    out = subprocess.run(
        [sys.executable, "-c", "import sys, lgagent.nacos_sync; print('v2' in sys.modules)"],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "False"


def test_an_address_turns_the_sync_on(tmp_path):
    assert isinstance(make_config_sync(tmp_path, {"LG_NACOS_ADDR": "127.0.0.1:8848"}), NacosSync)
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: 收集阶段 `ImportError: cannot import name 'make_config_sync'`。

- [ ] **Step 3: 写实现**

`nacos_sync.py` 末尾追加。**命名空间一行和日志、鉴权消息的细节，以 Task 1 的实测表为准**：如果 `public` 不被接受，下面 `namespace_id` 的映射保留；如果两种写法都行，可以去掉映射。

```python
class _SdkStore:
    def __init__(self, service, group: str):
        self._service = service
        self._group = group

    async def get(self, data_id: str) -> str:
        from v2.nacos import ConfigParam

        return await self._service.get_config(ConfigParam(data_id=data_id, group=self._group)) or ""

    async def watch(self, data_id: str, on_change: Callable[[str], Awaitable[None]]) -> None:
        async def listener(tenant: str, group: str, changed_id: str, content: str) -> None:
            await on_change(content)

        await self._service.add_listener(data_id, self._group, listener)

    async def close(self) -> None:
        await self._service.shutdown()


async def connect_sdk(settings: NacosSettings, root: Path) -> ConfigStore:
    """The SDK is imported here so that it is only loaded when Nacos is on."""
    from v2.nacos import ClientConfigBuilder, NacosConfigService

    base = root / STATE_DIR
    builder = (
        ClientConfigBuilder()
        .server_address(settings.addr)
        .namespace_id("" if settings.namespace == "public" else settings.namespace)
        .cache_dir(str(base / "cache"))
        .log_dir(str(base / "logs"))
    )
    if settings.username:
        builder = builder.username(settings.username).password(settings.password)
    service = await NacosConfigService.create_config_service(builder.build())
    return _SdkStore(service, settings.group)


def make_config_sync(root: str | Path, env: Mapping[str, str] = os.environ) -> NacosSync | None:
    """None when Nacos is off. A bad combination of variables raises ValueError, so the server does not start with half a setup."""
    settings = NacosSettings.from_env(env)
    if settings is None:
        return None
    root = Path(root)
    return NacosSync(root, lambda: connect_sdk(settings, root))
```

Expected: 适配器只做 SDK 到 `ConfigStore` 的转换。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_nacos_sync.py -q
```

Expected: `19 passed`（前面的 17 个，加本 Task 的 2 个）。适配器本身需要真实 Nacos，由 Task 7 的实机脚本验证。

## Task 6: 接入 `create_app` 和 `serve`

**Files:**

- Modify: `src/lgagent/server.py:233-241`（`create_app` 签名、文档字符串、lifespan）、`src/lgagent/server.py:512-518`（`serve`）、`src/lgagent/server.py:33`（导入）
- Test: `tests/test_serve.py`

**Interfaces:**

- Consumes: `NacosSync.start()/stop()`、`make_config_sync(root) -> NacosSync | None`（Task 4、5）。
- Produces: `create_app(engine_factory, transcribe=None, config_sync=None) -> FastAPI`：lifespan 里先 `config_sync.start()`、再打开引擎，关闭时先关引擎、再 `config_sync.stop()`；出错时也会 `stop()`。

**Checks:**

- `uv run --no-sync pytest tests/test_serve.py tests/test_nacos_sync.py -q`

- [ ] **Step 1: 写失败测试**

在 `tests/test_serve.py` 里，紧接 `test_fastapi_lifespan_owns_the_engine` 之后加：

```python
async def test_lifespan_starts_the_config_sync_before_the_engine_and_stops_it_after():
    events = []

    class FakeSync:
        async def start(self):
            events.append("sync start")

        async def stop(self):
            events.append("sync stop")

    @asynccontextmanager
    async def engine_factory():
        events.append("open")
        yield object()
        events.append("close")

    app = create_app(engine_factory, config_sync=FakeSync())
    async with app.router.lifespan_context(app):
        assert events == ["sync start", "open"]
    assert events == ["sync start", "open", "close", "sync stop"]


async def test_lifespan_stops_the_config_sync_when_the_engine_cannot_open():
    events = []

    class FakeSync:
        async def start(self):
            events.append("sync start")

        async def stop(self):
            events.append("sync stop")

    @asynccontextmanager
    async def engine_factory():
        raise RuntimeError("no database")
        yield

    app = create_app(engine_factory, config_sync=FakeSync())
    with pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            pass
    assert events == ["sync start", "sync stop"]
```

Expected: 文件保存。

- [ ] **Step 2: 运行测试，确认红**

```powershell
uv run --no-sync pytest tests/test_serve.py -q -k config_sync
```

Expected: 两个新测试因 `TypeError: create_app() got an unexpected keyword argument 'config_sync'` 失败。

- [ ] **Step 3: 写最小实现**

`src/lgagent/server.py`：导入区在 `from .models import ...` 之后加一行：

```python
from .nacos_sync import make_config_sync
```

`create_app` 改成：

```python
def create_app(engine_factory, transcribe=None, config_sync=None) -> FastAPI:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does. `transcribe` turns a WAV recording into text; without it there is no voice input. `config_sync` keeps the global config files current from Nacos for as long as the app lives; without it they are only what is on disk."""
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if config_sync:
            await config_sync.start()
        try:
            async with engine_factory() as engine:
                app.state.engine = engine
                yield
        finally:
            if config_sync:
                await config_sync.stop()
```

`serve` 里的 `uvicorn.Config(create_app(...))` 一行改成：

```python
    config = uvicorn.Config(create_app(engine_factory, transcribe=make_transcriber(), config_sync=make_config_sync(ROOT)), host=args.host, port=args.port, timeout_graceful_shutdown=5)
```

Expected: 只改了这三处。

- [ ] **Step 4: 运行测试，确认绿**

```powershell
uv run --no-sync pytest tests/test_serve.py tests/test_nacos_sync.py -q
```

Expected: 全部通过（`test_serve.py` 原有用例不变，加本 Task 的 2 个）。

## Task 7: 实机验证脚本（2.5.5 和 3.3.1 各跑一遍）

**Files:**

- Create: `.scratch/nacos-config/verify_live.py`

**Interfaces:**

- Consumes: `make_config_sync(root, env)`（Task 5）；SDK 的 `ConfigParam`、`NacosConfigService`（只用来往 Nacos 发布测试配置）。
- Produces: 无（一次性验证脚本）。

**Checks:**

- `uv run --no-sync python .scratch/nacos-config/verify_live.py`（对 2.5.5 和 3.3.1 各一次）

- [ ] **Step 1: 写脚本**

创建 `.scratch/nacos-config/verify_live.py`，用专用的分组 `LGAGENT_VERIFY`，不会碰到你真正的配置：

```python
"""Live check of the Nacos config sync against a real server, through the same path `lgagent serve` uses.

Run from the repository root, once per server (2.5.5, then 3.3.1):
    $env:LG_NACOS_ADDR='127.0.0.1:8848'; uv run --no-sync python .scratch/nacos-config/verify_live.py
Nacos 3.x asks for a login: also set LG_NACOS_USERNAME and LG_NACOS_PASSWORD.
It only uses the group LGAGENT_VERIFY, and removes what it publishes.
"""

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from v2.nacos import ClientConfigBuilder, ConfigParam, NacosConfigService

from lgagent.nacos_sync import make_config_sync

GROUP = "LGAGENT_VERIFY"
DATA_ID = "topics.md"


async def until(check, what: str, seconds: float = 10.0) -> None:
    for _ in range(int(seconds / 0.1)):
        if check():
            print("ok:", what)
            return
        await asyncio.sleep(0.1)
    raise SystemExit(f"FAILED: {what}")


async def main() -> None:
    env = {**os.environ, "LG_NACOS_GROUP": GROUP}
    root = Path(tempfile.mkdtemp())
    builder = ClientConfigBuilder().server_address(env["LG_NACOS_ADDR"]).namespace_id("").cache_dir(str(root / "admin-cache")).log_dir(str(root / "admin-logs"))
    if env.get("LG_NACOS_USERNAME"):
        builder = builder.username(env["LG_NACOS_USERNAME"]).password(env["LG_NACOS_PASSWORD"])
    admin = await NacosConfigService.create_config_service(builder.build())
    param = ConfigParam(data_id=DATA_ID, group=GROUP)
    target = root / "global" / DATA_ID
    sync = make_config_sync(root, env)
    try:
        (root / "global").mkdir()
        target.write_text("hand-written")
        await admin.remove_config(param)
        await sync.start()
        await asyncio.sleep(1)
        print("nothing in Nacos leaves the hand-written file:", target.read_text() == "hand-written")

        await admin.publish_config(ConfigParam(data_id=DATA_ID, group=GROUP, content="from nacos\nline two"))
        await until(lambda: target.exists() and target.read_bytes() == b"from nacos\nline two", "a publish becomes the local file")

        await admin.publish_config(ConfigParam(data_id=DATA_ID, group=GROUP, content="changed"))
        await until(lambda: target.read_text() == "changed", "a change is pushed")

        await admin.remove_config(param)
        await until(lambda: not target.exists(), "a delete removes the file the sync wrote")
    finally:
        await sync.stop()
        await admin.remove_config(param)
        await admin.shutdown()
        shutil.rmtree(root, ignore_errors=True)


asyncio.run(main())
```

Expected: 保存；`uv run --no-sync python -m py_compile .scratch/nacos-config/verify_live.py` 无输出。

- [ ] **Step 2: 对 2.5.5 运行**

```powershell
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 2.5.5
$env:LG_NACOS_ADDR = '127.0.0.1:8848'
uv run --no-sync python .scratch/nacos-config/verify_live.py
```

Expected:

```
nothing in Nacos leaves the hand-written file: True
ok: a publish becomes the local file
ok: a change is pushed
ok: a delete removes the file the sync wrote
```

- [ ] **Step 3: 对 3.3.1 运行**

```powershell
& "$HOME\Documents\software\nacos-2.5.5\bin\shutdown.cmd"
& "$HOME\scripts\start-local-services.ps1" -NacosVersion 3.3.1
$env:LG_NACOS_ADDR = '127.0.0.1:8848'; $env:LG_NACOS_USERNAME = 'nacos'; $env:LG_NACOS_PASSWORD = '<你的密码>'
uv run --no-sync python .scratch/nacos-config/verify_live.py
```

Expected: 输出与 2.5.5 相同。

- [ ] **Step 4: 验证“连不上”和“密码错”的真实表现**

```powershell
$env:LG_NACOS_PASSWORD = 'wrong-password'
uv run --no-sync python -c "import asyncio, logging, tempfile; logging.basicConfig(level=logging.WARNING); from lgagent.nacos_sync import make_config_sync; s = make_config_sync(tempfile.mkdtemp()); asyncio.run(s.start()); asyncio.run(s.stop())"
```

Expected: 一行警告，包含 `authentication was rejected, check LG_NACOS_USERNAME and LG_NACOS_PASSWORD`，且不含 `wrong-password`。如果没有命中（SDK 的错误消息和 `AUTH_FAILURE` 不匹配），按 Task 1 记录的真实消息修正 `AUTH_FAILURE` 这一个正则，并在 `tests/test_nacos_sync.py` 里把 `test_a_rejected_login_is_reported_as_an_authentication_problem` 的消息改成真实消息。

## Task 8: 文档，并跑完整测试

**Files:**

- Modify: `README.md`（环境变量表、`配置文件` 一节、新增 `## Nacos 中心配置`、`## 用 Docker 运行` 的要点）
- Modify: `.env.example`（`# ---- Data ----` 之后加 Nacos 一节）

**Interfaces:**

- Consumes: 前面各 Task 的行为和实测结论（Task 1 的表、Task 7 的结果）。
- Produces: 无。

**Checks:**

- `uv run --no-sync pytest -q`

- [ ] **Step 1: 更新 README 的环境变量表**

在 `LG_ROOT` 那一行之后插入：

```markdown
| `LG_NACOS_ADDR` | 无 | Nacos 服务地址，如 `127.0.0.1:8848`；不设则不启用 Nacos，见[Nacos 中心配置](#nacos-中心配置)。 |
| `LG_NACOS_NAMESPACE` | `public` | Nacos 命名空间。 |
| `LG_NACOS_GROUP` | `DEFAULT_GROUP` | Nacos 分组。 |
| `LG_NACOS_USERNAME`、`LG_NACOS_PASSWORD` | 无 | Nacos 账号密码；要么都设，要么都不设。Nacos 3.x 默认开启鉴权。 |
```

Expected: 表格格式不变，四行都在 `LG_ROOT` 和 `LG_OAUTH_REDIRECT_URI` 之间。

- [ ] **Step 2: 在 README 的“配置文件”一节之后、`## 引擎事件流（约定）` 之前加新的一节**

```markdown
## Nacos 中心配置

设置了 `LG_NACOS_ADDR`，`lgagent serve` 会把 Nacos 里的四份全局配置同步成 `LG_ROOT/global/` 下的同名文件，Nacos 里一改就即时更新：

| Data ID | 对应的文件 |
|---|---|
| `mcp.json` | `global/mcp.json` |
| `shell.json` | `global/shell.json` |
| `topics.md` | `global/topics.md` |
| `refusal.md` | `global/refusal.md` |

- **Nacos 为准**：启用后这四个文件以 Nacos 为准，本地同名的手写文件会被覆盖。Nacos 里没有某份（不存在、被删或内容为空）时：之前由同步写入的文件会被删掉，本地手写、同步没写过的文件保持不动。
- **何时生效**：改动只影响之后开始的 Run，进行中的 Run 不受影响。
- **连不上 Nacos**：服务照常启动，沿用本地文件，日志里有警告，每 30 秒重试一次；连上之后断线由 SDK 自己重连。账号密码被拒时，警告里会指明是鉴权问题。
- **端口**：同步走 gRPC，端口是 HTTP 端口加 1000（默认 `8848` 对应 `9848`），Docker 和安全组都要放行。Nacos 2.5.5 和 3.3.1 都用 `8848` 作为 `LG_NACOS_ADDR` 的端口。
- **不在其中**：用户个人的 `mcp.json`、Skill 和模型相关的环境变量不走 Nacos；终端模式（不带 `serve` 的 `lgagent`）也不连 Nacos，只读本地文件。
- SDK 的缓存和日志在 `LG_ROOT/.nacos/` 下，`managed.json` 记录哪些文件是同步写入的，不要手改。
```

Expected: 渲染后表格和列表正常。

- [ ] **Step 3: 补充“配置文件”一节和 Docker 一节**

在“配置文件”一节的表格之后加一句：

```markdown
设置了 `LG_NACOS_ADDR` 时，`global/shell.json`、`global/topics.md`、`global/refusal.md` 和 `global/mcp.json` 由 Nacos 写入，见[Nacos 中心配置](#nacos-中心配置)。
```

在“用 Docker 运行”一节的要点列表末尾加一条：

```markdown
- 用 Nacos 时，容器里的 `LG_NACOS_ADDR` 不能写 `127.0.0.1`：Nacos 在宿主机上就写 `host.docker.internal:8848`，并放行 `9848`。
```

Expected: 两处新增都在原有内容之后，不改动已有行。

- [ ] **Step 4: 更新 `.env.example`**

在 `# ---- Data ----` 一节之后插入：

```bash
# ---- Nacos (global config center) ----
# Set LG_NACOS_ADDR to mirror mcp.json, shell.json, topics.md and refusal.md from Nacos into LG_ROOT/global.
# It also needs the gRPC port (HTTP port + 1000, usually 9848). Nacos 3.x needs a login.
# LG_NACOS_ADDR=127.0.0.1:8848
# LG_NACOS_NAMESPACE=public
# LG_NACOS_GROUP=DEFAULT_GROUP
# LG_NACOS_USERNAME=
# LG_NACOS_PASSWORD=
```

Expected: 与文件里其他节同风格，每个变量默认注释掉。

- [ ] **Step 5: 跑完整测试**

```powershell
uv run --no-sync pytest -q 2>&1 | Select-Object -Last 8
git --no-pager status --short
```

Expected: 失败项与 Task 1 记录的基线相同（没有新增失败），新增的 `tests/test_nacos_sync.py` 全部通过；`git status` 只含本计划涉及的文件（`pyproject.toml`、`uv.lock`、`src/lgagent/nacos_sync.py`、`src/lgagent/server.py`、`tests/test_nacos_sync.py`、`tests/test_serve.py`、`README.md`、`.env.example`、`.scratch/nacos-config/`，以及已有的 `CONTEXT.md`、`docs/adr/0007-...`）。

**浏览器验证：跳过。** 这次改动没有前端界面，行为都能用单元测试和对真实 Nacos 的脚本证明。

## Task 1 实测结果

2026-12-21，SDK `nacos-sdk-python` 3.2.0，本机 Nacos 2.5.5 和 3.3.1（本机两个版本都没开鉴权，无账号也能读写）。**闸门通过。**

| 问题 | 2.5.5 | 3.3.1 |
|---|---|---|
| 命名空间 `""` 和 `public` 是否都能用 | 只有 `""` 能用；写 `public` 时监听 10 秒内没有收到推送 | 两种都能用 |
| 配置不存在时 `get_config` 返回什么 | `''` | `''` |
| 发布、删除时监听回调收到的内容 | 发布收到 `'one\ntwo'`，删除收到 `''` | 同左 |
| 连不上时的行为和耗时 | `create_config_service` 不抛异常，约 9 秒后返回；之后 `get_config` 抛 `NacosException: Error [-401]: client not connected,status:RpcClientStatus.UNHEALTHY` | 未测（行为由同一个 SDK 决定） |
| 密码错误时的异常类型和消息 | 未测（本机未开鉴权） | `NacosException: Error [500]: get access token failed`，消息里没有密码；SDK 还会往 stderr 打一条 `Task exception was never retrieved` |

对后面任务的影响：

- `connect_sdk` 里 `public` 映射成 `""` 是必须的（2.5.5 上 `public` 不工作）。
- 连不上时 `create_config_service` 本身不会失败，是第一次 `get` 才失败；`NacosSync._attach` 在 `get` 失败时关闭连接并重试，所以设计成立。启动最多多等约 9 秒。
- `AUTH_FAILURE` 要认得 `access token`：真实的登录失败消息是 `Error [500]: get access token failed`，不含 401/403。`describe_failure` 对 `-401`（连接未建立）不能误判成鉴权问题，所以正则里的 `40[13]` 要避开 `-401`。
- `test_a_rejected_login_is_reported_as_an_authentication_problem` 用真实消息 `Error [500]: get access token failed`。
