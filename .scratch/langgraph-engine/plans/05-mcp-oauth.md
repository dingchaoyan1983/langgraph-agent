# 05: MCP OAuth 授权

**Goal:** 让需要 OAuth 的 MCP 服务可用：用户在 Run 之外授权，凭据按用户保存，Run 里没有凭据的服务不连接并提示用户，过期的凭据自动刷新，重启后仍有效。

**Architecture:** 服务配置里的 `oauth` 字段让 `McpServer` 带上 OAuth 设置。`CredentialStore` 在引擎的 SQLite 里按（用户，服务名，URL 哈希）存 token 和注册的客户端，并以 MCP SDK 的 `TokenStorage` 形式提供给 `OAuthClientProvider`。`mcp_oauth.py` 构造 provider（覆盖 `_initialize` 恢复 token 的绝对过期时间），Run 里用"拒绝重定向"的处理器，授权时用"等回调"的处理器。`McpPool` 新增 `authorize` / `complete` / `cancel` / `state`：授权尝试是后台里一条会卡在"等回调"上的连接，用户把回调地址交回来后，同一条连接继续并被收进连接池。`Catalog` 在 Run 开始时先查凭据，没有凭据的服务不尝试连接，而是产出 `mcp.needs_auth` 通知，由 `Engine._drive` 作为 `custom` 事件发布；`Engine` 对外新增 `mcp_status` / `mcp_authorize` / `mcp_complete` / `mcp_cancel`，CLI 新增 `/auth` 和 `/mcp`。个人服务改用带请求检查的 HTTP 客户端，授权服务器的每个地址都要满足"https 且公网"。

**Tech Stack:** Python 3.12、`mcp` 1.30（固定为 `>=1.30,<2`）、`langchain-mcp-adapters` 0.3.2、`aiosqlite`（随 LangGraph 的 SQLite checkpointer 一起安装）、pytest + pytest-asyncio。测试用 `tests/oauth_server.py` 这个本地的"自带授权服务器的 MCP 服务"，不依赖外网。

**Spec:** 无独立 spec 文件，以本次对话里 grilling 得到并经你确认的结论为准（下面的 Global Constraints 是逐条抄录），加上已保存的 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md` 和 `CONTEXT.md` 里的术语**授权**、**凭据**。

**Ticket:** 无。

**Global Constraints:**

- 授权放在 Run 之外（ADR 0001）：Run 里的 MCP 连接一律不交互；没有凭据的服务不尝试连接，该用户的 Run 里看不到它的工具，并收到一条 `mcp.needs_auth` 事件；不告诉模型。不用 `interrupt()`。
- 凭据按（用户，服务名，服务 URL 的哈希）保存，全局服务也是每个用户各一份；URL 变了旧凭据就失效；其他用户读不到。存在引擎已有的 SQLite 里，新表 `mcp_credentials`。`shortcut:` 明文存放，部署前要加密。
- 配置：`streamable_http` 服务可写 `"oauth": true`，或 `{"scope": ..., "client_id": ..., "client_secret": ...}`（均为字符串、均可省略；`client_secret` 必须有 `client_id`）；`stdio` 不能写 `oauth`；`oauth` 可与 `headers` 同时存在。只写 `true` 走动态客户端注册；写了 `client_id` 就把预注册的客户端存进凭据表，不再注册。回调地址默认 `http://127.0.0.1:8765/callback`，用 `Engine.open(oauth_redirect_uri=...)`（CLI 用 `LG_OAUTH_REDIRECT_URI`）覆盖。
- 引擎接口（都带 `user_id`，格式不对抛 `InvalidUserId`）：`mcp_status(user_id) -> list[McpStatus]`、`mcp_authorize(user_id, name) -> str | None`（返回授权 URL；已经授权则返回 `None`）、`mcp_complete(user_id, name, callback_url)`（失败抛 `AuthFailed`）、`mcp_cancel(user_id, name)`。`mcp_authorize` 只接受该用户可见且带 `oauth` 的服务，否则抛 `UnknownServer`（别的用户的个人服务也是 `UnknownServer`）。`McpStatus(name, personal, oauth, status)`，`status` 是 `connected`、`idle`（凭据在、还没连）、`needs_auth`、`failed`；已被停用的服务不列出。不做"撤销授权"，重新授权覆盖旧凭据。
- 授权尝试：每个（用户，服务名）同时只有一个，再次 `authorize` 取消旧的；10 分钟没完成就作废；`authorize` 最长等 30 秒拿授权 URL；`complete` 等工具加载完才返回；`state` 由 SDK 校验；回调里带 `error` 就结束这次尝试；缺 `code` 或 `state` 时保留这次尝试，用户可以重新粘贴；引擎关闭时丢弃所有未完成的尝试。
- 刷新：会话期间由 SDK 自动刷新；重启后要靠覆盖 `OAuthClientProvider._initialize` 恢复 token 的绝对过期时间，否则会要求重新授权。依赖固定为 `mcp>=1.30,<2`，并有测试在这个覆盖失效时失败。
- 失效凭据：Run 里连接时服务拒绝了凭据（需要重新授权），清掉 token（保留已注册的客户端），当次 Run 就发出 `mcp.needs_auth`；之后不再联网尝试。
- 个人服务的每个 HTTP 请求（含授权服务器的发现、注册、换 token 和重定向）都要满足"https 且解析到公网地址"；`allow_private_urls=True` 时不检查；全局服务不检查。
- CLI：`/auth <服务名>`（打印授权地址，再提示粘贴回调地址）、`/mcp`（列状态）；`mcp.needs_auth` 事件无论是否开启 `/watch` 都显示一行提示。
- 日志不含凭据；错误消息只用我们自己的固定文字或类型名。
- 注释和标识符用英文，说明文字用中文；`shortcut:` 注释标明已知限制。

**已验证的事实（写计划前在工作区做了原型，已还原）：**

- 已安装的 `mcp` 1.30.0 里，`OAuthClientProvider` 是 `httpx.Auth` 的子类，放进连接配置的 `auth` 字段，`langchain-mcp-adapters` 直接接受；它的 `callback_handler` 返回 `(code, state)`。上次读到的 `httpx2` 只出现在 SDK 的 main 分支源码里。
- 完整流程（发现、动态注册、PKCE、换 token、带 token 调用）跑通；已存的 token 下次直接复用。
- 没有 token 时让 `redirect_handler` 抛异常，连接立刻失败而不阻塞；但失败之前 SDK 已经在授权服务器上注册了一个新客户端，所以 Run 里必须先查凭据，没有就不连。
- 会话还在时 token 过期会自动刷新；**进程重启后**，SDK 从存储加载 token 时不恢复过期时间，把过期的 token 当成有效的，被拒后走完整的重新授权而不是刷新。覆盖 `_initialize` 恢复绝对过期时间后，重启后能静默刷新（用 2 秒有效期的 token 实测）。
- 真实模型回归（DMX，通过 CLI，对接本地 OAuth 服务）：alice 没有凭据时 `/mcp` 显示 `needs_auth` 并提示 `/auth demo`；`/auth demo` 打印授权地址，模拟浏览器取回回调地址粘贴后显示 `authorized`，`/mcp` 变成 `connected`，模型调用 `demo_whoami` 得到 `authorized`；bob 仍是 `needs_auth`；重启 CLI 后 alice 是 `idle`，直接调用工具成功，无需再授权。

**已知限制（有意不做）：**

- token 明文存放在 SQLite 里。
- 没有撤销授权；已授权时再 `authorize` 只返回 `None`。要换账号需要删库里那一行。
- 回调靠用户粘贴地址，要能用浏览器打开授权地址；使用预注册客户端时，必须在授权服务器那边登记回调地址（默认 `http://127.0.0.1:8765/callback`）。
- 依赖 SDK 的私有方法 `_initialize`，SDK 升级到 2.x 前要重新评估。
- 凭据被服务拒绝时，SDK 自己会用它的日志记录器打一条带堆栈的 `OAuth flow error`，不含凭据，但比较吵。
- 授权尝试只在内存里，进程重启就丢，要重新 `/auth`。
- 个人服务的请求检查会在每个请求前做一次 DNS 解析，且与连接实际使用的解析之间有时间差，不防 DNS 重绑定。
- `mcp_complete` 不核对服务现在是否还在配置里：授权进行到一半时配置被改掉，仍会完成。

**Checks:** 项目没有类型检查，只跑测试：`uv run pytest -q`（全量，约 1 分钟）以及每个任务列出的聚焦文件。`tests/test_mcp_oauth.py`、`tests/test_mcp_pool_oauth.py`、`tests/test_mcp_auth.py` 会启动本地 OAuth 服务的子进程。

**浏览器验证：** 授权需要浏览器，但测试里用一个 HTTP 客户端模拟"浏览器打开授权地址并取回重定向地址"，真实回归里也这样做，所以不需要 Playwright。

**怎么读下面的步骤：** 新文件给出完整内容；已有文件给出 `diff`：`-` 开头的是要删除的原文，`+` 开头的是新增，行首的空格是上下文。每个任务都先写测试并看它失败，再写实现，再跑通。

---

## Task 1: 配置：`oauth` 字段

**Files:**

- Modify: `src/lgagent/mcp_config.py`、`tests/test_mcp_config.py`

**Interfaces:**

- Produces: `McpServer.oauth: dict | None`（`None` 表示不用 OAuth，`{}` 表示用默认设置，否则含可选的 `scope`、`client_id`、`client_secret`）；`McpServer.digest` 现在也包含 `oauth`。

**Checks:**

- `uv run pytest -q tests/test_mcp_config.py`
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

```diff
# tests/test_mcp_config.py
@@ -135,3 +135,46 @@ async def test_an_unparsable_personal_url_is_rejected_without_echoing_it():
     with pytest.raises(RejectedUrl) as err:
         await check_url("https://TOPSECRET\uff03@x.example/mcp", allow_private=False)
     assert "TOPSECRET" not in str(err.value)
+
+
+@pytest.mark.parametrize(
+    "setting, expected",
+    [
+        (True, {}),
+        ({"scope": "read write"}, {"scope": "read write"}),
+        ({"client_id": "c", "client_secret": "s"}, {"client_id": "c", "client_secret": "s"}),
+        (False, None),
+    ],
+)
+def test_reads_the_oauth_setting_of_an_http_server(paths, setting, expected):
+    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": setting}})
+    assert load_servers(*paths)[0].oauth == expected
+
+
+def test_a_server_without_the_oauth_setting_has_none(paths):
+    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp"}})
+    assert load_servers(*paths)[0].oauth is None
+
+
+@pytest.mark.parametrize(
+    "setting",
+    ["yes", {"scope": 1}, {"client_secret": "s"}, {"unknown": "x"}, ["scope"]],
+)
+def test_an_invalid_oauth_setting_skips_the_server(paths, setting, caplog):
+    write(paths[0], {"a": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": setting}})
+    assert load_servers(*paths) == []
+    assert any("skipped" in r.getMessage() for r in caplog.records)
+
+
+def test_oauth_needs_an_http_server(paths, caplog):
+    write(paths[0], {"a": {"transport": "stdio", "command": "python", "args": [], "oauth": True}})
+    assert load_servers(*paths) == []
+    assert any("skipped" in r.getMessage() for r in caplog.records)
+
+
+def test_the_digest_changes_with_the_oauth_setting(paths):
+    entry = {"transport": "streamable_http", "url": "https://g.example/mcp"}
+    write(paths[0], {"a": entry})
+    plain = load_servers(*paths)[0].digest
+    write(paths[0], {"a": {**entry, "oauth": True}})
+    assert load_servers(*paths)[0].digest != plain
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_config.py
```

Expected: 新增用例失败，`AttributeError: 'McpServer' object has no attribute 'oauth'`。

- [ ] **Step 3: 实现**

```diff
# src/lgagent/mcp_config.py
@@ -19,10 +19,13 @@ class McpServer:
     name: str
     connection: dict
     personal: bool
+    # None: no OAuth. Otherwise the optional scope, client_id and client_secret from the config ({} means defaults).
+    oauth: dict | None = None

     @property
     def digest(self) -> str:
-        return hashlib.sha256(json.dumps(self.connection, sort_keys=True).encode()).hexdigest()
+        content = {"connection": self.connection, "oauth": self.oauth}
+        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


 def _read(path: Path | None) -> dict:
@@ -78,13 +81,29 @@ def _connection(entry, personal: bool) -> dict:
     raise ValueError("transport must be streamable_http or stdio")


+def _oauth(setting) -> dict | None:
+    if setting is None or setting is False:
+        return None
+    if setting is True:
+        return {}
+    if not _strings(setting) or set(setting) - {"scope", "client_id", "client_secret"}:
+        raise ValueError("oauth must be true or an object with scope, client_id and client_secret")
+    if "client_secret" in setting and "client_id" not in setting:
+        raise ValueError("oauth client_secret needs a client_id")
+    return dict(setting)
+
+
 def _add(servers: dict[str, McpServer], name: str, entry, personal: bool) -> None:
     try:
         if not NAME.fullmatch(name):
             raise ValueError("name must match [a-z0-9][a-z0-9_-]*")
         if isinstance(entry, dict) and entry.get("disabled") is True:
             return
-        servers[name] = McpServer(name, _connection(entry, personal), personal)
+        connection = _connection(entry, personal)
+        oauth = _oauth(entry.get("oauth")) if isinstance(entry, dict) else None
+        if oauth is not None and connection["transport"] != "streamable_http":
+            raise ValueError("oauth needs a streamable_http server")
+        servers[name] = McpServer(name, connection, personal, oauth)
     except ValueError as err:
         logger.warning("mcp server %s skipped: %s", name, err)

```

- [ ] **Step 4: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_config.py
uv run pytest -q
```

Expected: `43 passed`；全量 `172 passed, 1 skipped`。

---

## Task 2: 凭据存储

**Files:**

- Create: `src/lgagent/mcp_credentials.py`、`tests/test_mcp_credentials.py`
- Modify: `pyproject.toml`、`uv.lock`

**Interfaces:**

- Produces: `CredentialStore(conn, lock)`，`await setup()`、`storage(user_id, server, url) -> UserTokenStorage`、`await has_tokens(user_id, server, url) -> bool`、`await clear_tokens(user_id, server, url)`（保留已注册的客户端）；`UserTokenStorage` 实现 SDK 的 `TokenStorage`（`get_tokens`、`set_tokens`、`get_client_info`、`set_client_info`），并有属性 `expires_at`（`get_tokens` 之后才有值，`set_tokens` 时按 `time.time() + expires_in` 算出）。

**Checks:**

- `uv run pytest -q tests/test_mcp_credentials.py`
- `uv run pytest -q`

- [ ] **Step 1: 把 `mcp` 固定为直接依赖，`>=1.30,<2`**

```powershell
uv add "mcp>=1.30,<2"
```

```diff
# pyproject.toml
@@ -9,6 +9,7 @@ dependencies = [
     "langchain-openai>=1.8",
     "langchain-mcp-adapters>=0.3.2",
     "pyyaml>=6.0.4",
+    "mcp>=1.30,<2",
 ]

 [project.scripts]
```

Expected: `pyproject.toml` 的 `dependencies` 多出 `"mcp>=1.30,<2"`；`uv.lock` 随之更新，`mcp` 仍是 1.30.0。

- [ ] **Step 2: 写失败的测试**

创建 `tests/test_mcp_credentials.py`：

```python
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
```

- [ ] **Step 3: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_credentials.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.mcp_credentials'`。

- [ ] **Step 4: 实现 `src/lgagent/mcp_credentials.py`**

```python
import asyncio
import hashlib
import time

from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_credentials (
    user_id TEXT NOT NULL,
    server TEXT NOT NULL,
    url_hash TEXT NOT NULL,
    tokens TEXT,
    client_info TEXT,
    expires_at REAL,
    PRIMARY KEY (user_id, server, url_hash)
)
"""


class UserTokenStorage:
    """The MCP SDK's `TokenStorage` for one user's credentials with one server."""

    def __init__(self, store: "CredentialStore", key: tuple[str, str, str]):
        self._store = store
        self._key = key
        # The SDK forgets when stored tokens expire; `get_tokens` fills this so the provider can restore it.
        self.expires_at: float | None = None

    async def get_tokens(self) -> OAuthToken | None:
        row = await self._store.get(self._key)
        self.expires_at = row["expires_at"] if row else None
        return OAuthToken.model_validate_json(row["tokens"]) if row and row["tokens"] else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.expires_at = time.time() + tokens.expires_in if tokens.expires_in else None
        await self._store.put(self._key, tokens=tokens.model_dump_json(), expires_at=self.expires_at)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        row = await self._store.get(self._key)
        return OAuthClientInformationFull.model_validate_json(row["client_info"]) if row and row["client_info"] else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._store.put(self._key, client_info=client_info.model_dump_json())


class CredentialStore:
    """OAuth credentials per (user, MCP server, server URL), in the engine's SQLite database.
    shortcut: tokens are stored as plain text; encrypt them before this holds anything that matters."""

    def __init__(self, conn, lock: asyncio.Lock):
        self._conn = conn
        self._lock = lock

    async def setup(self) -> None:
        async with self._lock:
            await self._conn.execute(SCHEMA)
            await self._conn.commit()

    @staticmethod
    def _key(user_id: str, server: str, url: str) -> tuple[str, str, str]:
        return user_id, server, hashlib.sha256(url.encode()).hexdigest()

    def storage(self, user_id: str, server: str, url: str) -> UserTokenStorage:
        return UserTokenStorage(self, self._key(user_id, server, url))

    async def get(self, key: tuple[str, str, str]) -> dict | None:
        async with self._lock:
            cursor = await self._conn.execute(
                "SELECT tokens, client_info, expires_at FROM mcp_credentials WHERE user_id = ? AND server = ? AND url_hash = ?", key
            )
            row = await cursor.fetchone()
        return {"tokens": row[0], "client_info": row[1], "expires_at": row[2]} if row else None

    async def put(self, key: tuple[str, str, str], **columns) -> None:
        names = ", ".join(columns)
        marks = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns)
        async with self._lock:
            await self._conn.execute(
                f"INSERT INTO mcp_credentials (user_id, server, url_hash, {names}) VALUES (?, ?, ?, {marks}) "
                f"ON CONFLICT (user_id, server, url_hash) DO UPDATE SET {updates}",
                (*key, *columns.values()),
            )
            await self._conn.commit()

    async def has_tokens(self, user_id: str, server: str, url: str) -> bool:
        row = await self.get(self._key(user_id, server, url))
        return bool(row and row["tokens"])

    async def clear_tokens(self, user_id: str, server: str, url: str) -> None:
        await self.put(self._key(user_id, server, url), tokens=None, expires_at=None)
```

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_credentials.py
uv run pytest -q
```

Expected: `7 passed`；全量 `179 passed, 1 skipped`。

---

## Task 3: OAuth provider 与本地测试服务

**Files:**

- Create: `src/lgagent/mcp_oauth.py`、`tests/oauth_server.py`、`tests/oauth_helpers.py`、`tests/test_mcp_oauth.py`
- Modify: `tests/conftest.py`

**Interfaces:**

- Consumes: Task 1 的 `McpServer.oauth`；Task 2 的 `UserTokenStorage`。
- Produces: `build_auth(server, storage, redirect_uri, redirect_handler, callback_handler) -> OAuthClientProvider`；`seed_client(server, storage, redirect_uri)`（把配置里预注册的客户端存进凭据表）；非交互处理器 `refuse_redirect`、`refuse_callback`（抛 `NeedsAuth`）；异常 `NeedsAuth`。测试辅助：`run_oauth_server(exp=3600, dcr=True)`（上下文管理器，返回 MCP 地址）、`approve(authorization_url)`（模拟浏览器，返回回调地址），以及 fixture `oauth_url`、`preset_client_only_url`、`short_lived_oauth_url`。

**Checks:**

- `uv run pytest -q tests/test_mcp_oauth.py`（约 10 秒）
- `uv run pytest -q`

- [ ] **Step 1: 创建本地 OAuth 服务和测试辅助**

`tests/oauth_server.py`（一个 MCP 服务，同时是自动批准的授权服务器；`EXP` 控制 token 有效期，`DCR=0` 关闭动态注册、只留预注册的客户端 `preset`）：

```python
"""An MCP server that is also its own OAuth authorization server, approving every request, for tests.

`python oauth_server.py <port>`; environment: EXP = access token lifetime in seconds (default 3600),
DCR = 0 turns dynamic client registration off, leaving only the pre-registered client `preset`.
"""

import os
import secrets
import sys
import time

from mcp.server.auth.provider import AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.fastmcp import FastMCP
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

port = int(sys.argv[1])
base = f"http://127.0.0.1:{port}"
EXP = int(os.environ.get("EXP", "3600"))
DCR = os.environ.get("DCR", "1") != "0"
REDIRECT = "http://127.0.0.1:8765/callback"


class Provider:
    def __init__(self):
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes, self.access, self.refresh = {}, {}, {}
        self.clients["preset"] = OAuthClientInformationFull(
            client_id="preset",
            redirect_uris=[REDIRECT],
            token_endpoint_auth_method="none",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope="user",
        )

    async def get_client(self, client_id):
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull):
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client, params: AuthorizationParams) -> str:
        code = secrets.token_hex(8)
        self.codes[code] = AuthorizationCode(
            code=code,
            client_id=client.client_id,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            expires_at=time.time() + 300,
            scopes=params.scopes or ["user"],
            code_challenge=params.code_challenge,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    def _issue(self, client_id, scopes) -> OAuthToken:
        access, refresh = "at-" + secrets.token_hex(8), "rt-" + secrets.token_hex(8)
        self.access[access] = AccessToken(token=access, client_id=client_id, scopes=scopes, expires_at=int(time.time()) + EXP)
        self.refresh[refresh] = RefreshToken(token=refresh, client_id=client_id, scopes=scopes)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=EXP, scope=" ".join(scopes), refresh_token=refresh)

    async def exchange_authorization_code(self, client, authorization_code):
        del self.codes[authorization_code.code]
        return self._issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client, refresh_token):
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        del self.refresh[refresh_token.token]
        return self._issue(client.client_id, scopes or refresh_token.scopes)

    async def load_access_token(self, token):
        return self.access.get(token)

    async def revoke_token(self, token):
        pass


mcp = FastMCP(
    "demo",
    port=port,
    auth_server_provider=Provider(),
    auth=AuthSettings(
        issuer_url=base,
        resource_server_url=f"{base}/mcp",
        client_registration_options=ClientRegistrationOptions(enabled=DCR, valid_scopes=["user"], default_scopes=["user"]),
        required_scopes=["user"],
    ),
)


@mcp.tool()
def whoami() -> str:
    """Only reachable with a valid token."""
    return "authorized"


mcp.run(transport="streamable-http")
```

`tests/oauth_helpers.py`：

```python
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

SERVER = str(Path(__file__).parent / "oauth_server.py")


@contextmanager
def run_oauth_server(exp: int = 3600, dcr: bool = True):
    """URL of the MCP endpoint of a local OAuth-protected server (tool `demo_whoami` once prefixed), running in a subprocess."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "EXP": str(exp), "DCR": "1" if dcr else "0"}
    process = subprocess.Popen([sys.executable, SERVER, str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        process.kill()
        raise RuntimeError("test OAuth server did not start")
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait()


async def approve(authorization_url: str) -> str:
    """What the user's browser does: open the authorization URL, get redirected to the callback URL, which nothing listens on."""
    async with httpx.AsyncClient() as http:
        response = await http.get(authorization_url, follow_redirects=False)
    return response.headers["location"]
```

`tests/conftest.py`：

```diff
# tests/conftest.py
@@ -6,6 +6,27 @@ import time
 import pytest

 from mcp_helpers import SERVER
+from oauth_helpers import run_oauth_server
+
+
+@pytest.fixture(scope="session")
+def oauth_url():
+    with run_oauth_server() as url:
+        yield url
+
+
+@pytest.fixture(scope="session")
+def preset_client_only_url():
+    """An OAuth server that does not allow dynamic client registration."""
+    with run_oauth_server(dcr=False) as url:
+        yield url
+
+
+@pytest.fixture
+def short_lived_oauth_url():
+    """An OAuth server whose access tokens expire after 2 seconds."""
+    with run_oauth_server(exp=2) as url:
+        yield url


 @pytest.fixture(scope="session")
```

- [ ] **Step 2: 写失败的测试**

创建 `tests/test_mcp_oauth.py`：

```python
import asyncio
from urllib.parse import parse_qs, urlsplit

import aiosqlite
import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.client.auth import OAuthFlowError

from lgagent.mcp_config import McpServer
from lgagent.mcp_credentials import CredentialStore
from lgagent.mcp_oauth import NeedsAuth, build_auth, refuse_callback, refuse_redirect, seed_client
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
```

- [ ] **Step 3: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_oauth.py
```

Expected: `ModuleNotFoundError: No module named 'lgagent.mcp_oauth'`。

- [ ] **Step 4: 实现 `src/lgagent/mcp_oauth.py`**

```python
from collections.abc import Awaitable, Callable

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata

from .mcp_config import McpServer
from .mcp_credentials import UserTokenStorage

GRANT_TYPES = ["authorization_code", "refresh_token"]


class NeedsAuth(Exception):
    """The server wants an authorization the user has not given (or no longer has)."""


async def refuse_redirect(url: str) -> None:
    raise NeedsAuth()


async def refuse_callback() -> tuple[str, str | None]:
    raise NeedsAuth()


class _Provider(OAuthClientProvider):
    async def _initialize(self) -> None:
        await super()._initialize()
        # The SDK forgets when stored tokens expire and would send an expired one, then ask for a new authorization
        # instead of refreshing. Pinned to mcp 1.x; test_expired_tokens_are_refreshed_after_a_restart fails if this stops working.
        self.context.token_expiry_time = self.context.storage.expires_at


def _auth_method(server: McpServer) -> str:
    return "client_secret_post" if server.oauth.get("client_secret") else "none"


def build_auth(
    server: McpServer,
    storage: UserTokenStorage,
    redirect_uri: str,
    redirect_handler: Callable[[str], Awaitable[None]],
    callback_handler: Callable[[], Awaitable[tuple[str, str | None]]],
) -> OAuthClientProvider:
    """The `auth` for a connection to an OAuth server; the two handlers decide whether it may ask the user."""
    metadata = OAuthClientMetadata(
        client_name="lgagent",
        redirect_uris=[redirect_uri],
        grant_types=GRANT_TYPES,
        response_types=["code"],
        scope=server.oauth.get("scope"),
        token_endpoint_auth_method=_auth_method(server),
    )
    return _Provider(server.connection["url"], metadata, storage, redirect_handler, callback_handler)


async def seed_client(server: McpServer, storage: UserTokenStorage, redirect_uri: str) -> None:
    """Store the pre-registered client from the config, for servers that do not allow dynamic registration."""
    if "client_id" not in server.oauth:
        return
    await storage.set_client_info(
        OAuthClientInformationFull(
            client_id=server.oauth["client_id"],
            client_secret=server.oauth.get("client_secret"),
            redirect_uris=[redirect_uri],
            token_endpoint_auth_method=_auth_method(server),
            grant_types=GRANT_TYPES,
            response_types=["code"],
            scope=server.oauth.get("scope"),
        )
    )
```

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_oauth.py
uv run pytest -q
```

Expected: `7 passed`；全量 `186 passed, 1 skipped`。

---

## Task 4: 连接池：授权、完成、取消、状态，失效凭据

**Files:**

- Modify: `src/lgagent/mcp_pool.py`（整文件替换）、`src/lgagent/mcp_oauth.py`
- Create: `tests/test_mcp_pool_oauth.py`

**Interfaces:**

- Consumes: Task 2 的 `CredentialStore`；Task 3 的 `build_auth`、`seed_client`、`refuse_*`。
- Produces: `McpPool(*, allow_private_urls, credentials=None, redirect_uri=DEFAULT_REDIRECT_URI, connect_timeout, retry_after, attempt_ttl)`；`await pool.authorize(user_id, server) -> str | None`、`await pool.complete(user_id, name, callback_url)`、`await pool.cancel(user_id, name)`、`pool.state(user_id, server) -> "connected" | "failed" | "idle"`；`AuthFailed`、`Attempt`（在 `mcp_oauth.py`）；常量 `DEFAULT_REDIRECT_URI`、`ATTEMPT_TTL`、`AUTHORIZE_TIMEOUT`。`pool.tools` 对带 `oauth` 的服务用非交互的 provider 连接，被服务拒绝凭据（`NeedsAuth`）时清掉 token。

**Checks:**

- `uv run pytest -q tests/test_mcp_pool_oauth.py tests/test_mcp_pool.py`（约 30 秒）
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_mcp_pool_oauth.py`：

```python
import asyncio

import aiosqlite
import pytest
from mcp.shared.auth import OAuthToken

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
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_pool_oauth.py
```

Expected: 收集阶段失败，`ImportError: cannot import name 'AuthFailed' from 'lgagent.mcp_oauth'`。

- [ ] **Step 3: `mcp_oauth.py` 增加 `AuthFailed` 和 `Attempt`**

```diff
# src/lgagent/mcp_oauth.py
@@ -1,3 +1,4 @@
+import asyncio
 from collections.abc import Awaitable, Callable

 from mcp.client.auth import OAuthClientProvider
@@ -13,6 +14,27 @@ class NeedsAuth(Exception):
     """The server wants an authorization the user has not given (or no longer has)."""


+class AuthFailed(Exception):
+    """An authorization the user started did not come through. The text is ours, so it is safe to show."""
+
+
+class Attempt:
+    """One interactive authorization: the SDK flow runs in a connection of its own, offers the URL, then waits for the callback."""
+
+    def __init__(self, ttl: float):
+        loop = asyncio.get_running_loop()
+        self.url: asyncio.Future[str] = loop.create_future()
+        self.callback: asyncio.Future[tuple[str, str]] = loop.create_future()
+        self._ttl = ttl
+
+    async def redirect(self, url: str) -> None:
+        if not self.url.done():
+            self.url.set_result(url)
+
+    async def wait_callback(self) -> tuple[str, str]:
+        return await asyncio.wait_for(self.callback, self._ttl)
+
+
 async def refuse_redirect(url: str) -> None:
     raise NeedsAuth()

```

- [ ] **Step 4: 替换 `src/lgagent/mcp_pool.py`（整文件）**

```python
import asyncio
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from .mcp_config import McpServer, RejectedUrl, check_url
from .mcp_credentials import CredentialStore, UserTokenStorage
from .mcp_oauth import (
    Attempt,
    AuthFailed,
    NeedsAuth,
    build_auth,
    refuse_callback,
    refuse_redirect,
    seed_client,
)

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 15.0
CLOSE_TIMEOUT = 5.0
RETRY_AFTER = 60.0
ATTEMPT_TTL = 600.0
AUTHORIZE_TIMEOUT = 30.0
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/callback"
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

Key = tuple[str, str, str]


def _leaf(err: BaseException) -> BaseException:
    while isinstance(err, BaseExceptionGroup):
        err = err.exceptions[0]
    return err


def _reason(err: BaseException) -> str:
    """What may be logged about a failure: our own URL rejections, else only the type, since library messages can echo URLs."""
    err = _leaf(err)
    return str(err) if isinstance(err, RejectedUrl) else type(err).__name__


class _Connection:
    """One MCP session. A task of its own opens and closes it, because the session's cancel scopes must be left by the task that entered them, and Runs come and go on theirs."""

    def __init__(self, server: McpServer, auth=None):
        self._stop = asyncio.Event()
        self._ready: asyncio.Future[list[BaseTool]] = asyncio.get_running_loop().create_future()
        self._connection = {**server.connection, **({"auth": auth} if auth else {})}
        self.task = asyncio.create_task(self._own(server))

    @property
    def ready(self) -> asyncio.Future:
        return self._ready

    async def _own(self, server: McpServer) -> None:
        client = MultiServerMCPClient({server.name: self._connection}, tool_name_prefix=True)
        try:
            async with client.session(server.name) as session:
                tools = await load_mcp_tools(session, server_name=server.name, tool_name_prefix=True)
                self._ready.set_result(tools)
                await self._stop.wait()
        except Exception as err:
            if self._ready.done():
                logger.warning("mcp server %s disconnected: %s", server.name, _reason(err))
            else:
                self._ready.set_exception(err)

    @property
    def alive(self) -> bool:
        return not self.task.done()

    async def tools(self, timeout: float) -> list[BaseTool]:
        return await asyncio.wait_for(asyncio.shield(self._ready), timeout)

    async def close(self) -> None:
        if self._ready.done():
            self._stop.set()
        else:
            self.task.cancel()
        done, _ = await asyncio.wait({self.task}, timeout=CLOSE_TIMEOUT)
        if not done:  # a server that does not answer the disconnect must not hold the engine's shutdown
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


class McpPool:
    """MCP connections kept open for the life of the engine, one per user, server and config. shortcut: nothing is closed before the engine is, so a long-lived engine with many users needs idle eviction."""

    def __init__(
        self,
        *,
        allow_private_urls: bool,
        credentials: CredentialStore | None = None,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
        connect_timeout: float = CONNECT_TIMEOUT,
        retry_after: float = RETRY_AFTER,
        attempt_ttl: float = ATTEMPT_TTL,
    ):
        self._allow_private_urls = allow_private_urls
        self._credentials = credentials
        self._redirect_uri = redirect_uri
        self._connect_timeout = connect_timeout
        self._retry_after = retry_after
        self._attempt_ttl = attempt_ttl
        self._connections: dict[Key, _Connection] = {}
        self._failed: dict[Key, float] = {}
        # One pending authorization per (user, server name): its state, the connection waiting on the callback, and the pool key.
        self._attempts: dict[tuple[str, str], tuple[Attempt, _Connection, Key]] = {}

    async def tools(self, user_id: str, servers: list[McpServer], reserved: set[str]) -> list[BaseTool]:
        """The user's MCP tools, skipping servers that fail and tools whose name the model API would refuse or that clash with `reserved` or an earlier tool."""
        loaded = await asyncio.gather(*(self._load(user_id, s) for s in servers))
        names, tools = set(reserved), []
        for server_tools in loaded:
            for tool in server_tools:
                if not TOOL_NAME.fullmatch(tool.name) or tool.name in names:
                    logger.warning("mcp tool %s skipped: unusable or duplicate name", tool.name)
                    continue
                names.add(tool.name)
                tools.append(tool)
        return tools

    def state(self, user_id: str, server: McpServer) -> str:
        key = (user_id, server.name, server.digest)
        connection = self._connections.get(key)
        if connection and connection.alive:
            return "connected"
        failed_at = self._failed.get(key)
        return "failed" if failed_at is not None and time.monotonic() - failed_at < self._retry_after else "idle"

    def _storage(self, user_id: str, server: McpServer) -> UserTokenStorage:
        if self._credentials is None:
            raise RuntimeError("OAuth needs a credential store")
        return self._credentials.storage(user_id, server.name, server.connection["url"])

    async def _load(self, user_id: str, server: McpServer) -> list[BaseTool]:
        key = (user_id, server.name, server.digest)
        failed_at = self._failed.get(key)
        if failed_at is not None and time.monotonic() - failed_at < self._retry_after:
            return []
        connection = self._connections.get(key)
        if connection is None or not connection.alive:
            try:
                auth = None
                if server.personal:
                    await check_url(server.connection["url"], allow_private=self._allow_private_urls)
                if server.oauth is not None:
                    storage = self._storage(user_id, server)
                    await seed_client(server, storage, self._redirect_uri)
                    auth = build_auth(server, storage, self._redirect_uri, refuse_redirect, refuse_callback)
            except Exception as err:
                return self._fail(key, server, err)
            # Another Run may have connected while the URL was being checked.
            connection = self._connections.get(key)
            if connection is None or not connection.alive:
                connection = _Connection(server, auth)
                await self._install(key, connection)
        try:
            tools = await connection.tools(self._connect_timeout)
        except Exception as err:
            self._connections.pop(key, None)
            await connection.close()
            if server.oauth is not None and isinstance(_leaf(err), NeedsAuth):
                # The credential is dead: forget it, so the next Run asks the user instead of trying again.
                await self._credentials.clear_tokens(user_id, server.name, server.connection["url"])
            return self._fail(key, server, err)
        self._failed.pop(key, None)
        return tools

    async def _install(self, key: Key, connection: _Connection) -> None:
        """Make `connection` the one for `key`, closing whatever it replaces, including connections made for an older config of the same server."""
        previous = self._connections.get(key)
        self._connections[key] = connection
        self._failed.pop(key, None)
        stale = [self._connections.pop(k) for k in [k for k in self._connections if k[:2] == key[:2] and k != key]]
        await asyncio.gather(*(c.close() for c in [*stale, *([previous] if previous and previous is not connection else [])]))

    def _fail(self, key: Key, server: McpServer, err: BaseException) -> list[BaseTool]:
        self._failed[key] = time.monotonic()
        logger.warning("mcp server %s failed: %s", server.name, _reason(err))
        return []

    async def authorize(self, user_id: str, server: McpServer) -> str | None:
        """Start an authorization and return the URL the user must open; None when the server is already authorized."""
        await self.cancel(user_id, server.name)
        key = (user_id, server.name, server.digest)
        attempt = Attempt(self._attempt_ttl)
        storage = self._storage(user_id, server)
        await seed_client(server, storage, self._redirect_uri)
        auth = build_auth(server, storage, self._redirect_uri, attempt.redirect, attempt.wait_callback)
        connection = _Connection(server, auth)
        self._attempts[(user_id, server.name)] = (attempt, connection, key)
        done, _ = await asyncio.wait({attempt.url, connection.ready}, timeout=AUTHORIZE_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        if attempt.url in done:
            return attempt.url.result()
        self._attempts.pop((user_id, server.name), None)
        if connection.ready in done and connection.ready.exception() is None:
            await self._install(key, connection)
            return None
        reason = _reason(connection.ready.exception()) if connection.ready in done else "the server did not answer in time"
        await connection.close()
        raise AuthFailed(f"could not start the authorization: {reason}")

    async def complete(self, user_id: str, name: str, callback_url: str) -> None:
        """Hand the callback URL the browser ended up on to the pending authorization and wait until the server is connected."""
        entry = self._attempts.get((user_id, name))
        if entry is None:
            raise AuthFailed("no authorization in progress")
        attempt, connection, key = entry
        query = parse_qs(urlsplit(callback_url).query)
        if "error" in query:
            await self.cancel(user_id, name)
            raise AuthFailed(f"the server refused: {query['error'][0]}")
        code, state = (query.get(k, [None])[0] for k in ("code", "state"))
        if not code or not state:
            raise AuthFailed("the callback URL has no code and state")
        if not connection.alive or attempt.callback.done():
            await self.cancel(user_id, name)
            raise AuthFailed("the authorization expired, start it again")
        attempt.callback.set_result((code, state))
        try:
            await connection.tools(AUTHORIZE_TIMEOUT)
        except Exception as err:
            self._attempts.pop((user_id, name), None)
            await connection.close()
            raise AuthFailed(f"authorization failed: {_reason(err)}") from None
        self._attempts.pop((user_id, name), None)
        await self._install(key, connection)

    async def cancel(self, user_id: str, name: str) -> None:
        entry = self._attempts.pop((user_id, name), None)
        if entry:
            await entry[1].close()

    async def close(self) -> None:
        connections = [*self._connections.values(), *(entry[1] for entry in self._attempts.values())]
        self._connections.clear()
        self._attempts.clear()
        self._failed.clear()
        await asyncio.gather(*(c.close() for c in connections))
```

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_pool_oauth.py tests/test_mcp_pool.py
uv run pytest -q
```

Expected: `30 passed`（OAuth 15 个，原有 15 个）；全量 `201 passed, 1 skipped`。

---

## Task 5: 个人服务的请求检查

**Files:**

- Modify: `src/lgagent/mcp_pool.py`、`tests/test_mcp_pool.py`

**Interfaces:**

- Produces: `mcp_pool.guarded_client(headers=None, timeout=None, auth=None) -> httpx.AsyncClient`（每个请求前做"https 且公网"检查，失败抛 `RejectedUrl`）；`_Connection(server, auth=None, guarded=False)`；池里个人服务且 `allow_private_urls` 为假时 `guarded=True`。

**Checks:**

- `uv run pytest -q tests/test_mcp_pool.py tests/test_mcp_pool_oauth.py`
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

```diff
# tests/test_mcp_pool.py
@@ -4,7 +4,7 @@ import logging
 import pytest

 from lgagent import mcp_pool
-from lgagent.mcp_config import McpServer
+from lgagent.mcp_config import McpServer, RejectedUrl
 from lgagent.mcp_pool import McpPool
 from lgagent.tools import Toolset, call_tool
 from mcp_helpers import stdio_connection
@@ -170,3 +170,38 @@ async def test_closing_gives_up_on_a_connection_that_ignores_the_stop_signal(mon
     pool = McpPool(allow_private_urls=True)
     await pool.tools("alice", [server("a")], reserved=set())
     await asyncio.wait_for(pool.close(), 3)
+
+
+@pytest.mark.parametrize("url", ["https://10.0.0.1/x", "https://127.0.0.1/x", "https://localhost/x", "http://93.184.216.34/x"])
+async def test_the_guarded_client_refuses_urls_a_personal_server_may_not_reach(url):
+    client = mcp_pool.guarded_client(headers=None, timeout=None, auth=None)
+    try:
+        with pytest.raises(RejectedUrl):
+            await client.get(url)
+    finally:
+        await client.aclose()
+
+
+@pytest.mark.parametrize(
+    "personal, allow_private, guarded",
+    [(True, False, True), (True, True, False), (False, False, False)],
+)
+async def test_only_personal_servers_are_guarded_unless_private_urls_are_allowed(personal, allow_private, guarded, monkeypatch):
+    created = []
+
+    class Recorder(mcp_pool._Connection):
+        def __init__(self, server, auth=None, guarded=False):
+            created.append(guarded)
+            super().__init__(server, auth, guarded)
+
+    async def allow(url, *, allow_private):
+        return None
+
+    monkeypatch.setattr(mcp_pool, "_Connection", Recorder)
+    monkeypatch.setattr(mcp_pool, "check_url", allow)
+    pool = McpPool(allow_private_urls=allow_private, connect_timeout=0.5)
+    try:
+        await pool.tools("alice", [server("a", personal=personal, connection={"transport": "streamable_http", "url": "https://127.0.0.1:1/mcp"})], reserved=set())
+    finally:
+        await pool.close()
+    assert created == [guarded]
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_pool.py -k guarded
```

Expected: 7 个用例失败，`AttributeError: module 'lgagent.mcp_pool' has no attribute 'guarded_client'`。

- [ ] **Step 3: 实现**

```diff
# src/lgagent/mcp_pool.py
@@ -7,6 +7,7 @@ from urllib.parse import parse_qs, urlsplit
 from langchain_core.tools import BaseTool
 from langchain_mcp_adapters.client import MultiServerMCPClient
 from langchain_mcp_adapters.tools import load_mcp_tools
+from mcp.client.streamable_http import create_mcp_http_client

 from .mcp_config import McpServer, RejectedUrl, check_url
 from .mcp_credentials import CredentialStore, UserTokenStorage
@@ -45,13 +46,29 @@ def _reason(err: BaseException) -> str:
     return str(err) if isinstance(err, RejectedUrl) else type(err).__name__


+def guarded_client(headers=None, timeout=None, auth=None):
+    """An HTTP client that checks every request, redirects and OAuth discovery included, against the rules for personal servers.
+    shortcut: the address is resolved at each check and again by the connection, so DNS rebinding is still possible."""
+    client = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)
+
+    async def check(request) -> None:
+        await check_url(str(request.url), allow_private=False)
+
+    client.event_hooks["request"].append(check)
+    return client
+
+
 class _Connection:
     """One MCP session. A task of its own opens and closes it, because the session's cancel scopes must be left by the task that entered them, and Runs come and go on theirs."""

-    def __init__(self, server: McpServer, auth=None):
+    def __init__(self, server: McpServer, auth=None, guarded: bool = False):
         self._stop = asyncio.Event()
         self._ready: asyncio.Future[list[BaseTool]] = asyncio.get_running_loop().create_future()
-        self._connection = {**server.connection, **({"auth": auth} if auth else {})}
+        self._connection = {
+            **server.connection,
+            **({"auth": auth} if auth else {}),
+            **({"httpx_client_factory": guarded_client} if guarded else {}),
+        }
         self.task = asyncio.create_task(self._own(server))

     @property
@@ -159,7 +176,7 @@ class McpPool:
             # Another Run may have connected while the URL was being checked.
             connection = self._connections.get(key)
             if connection is None or not connection.alive:
-                connection = _Connection(server, auth)
+                connection = _Connection(server, auth, guarded=server.personal and not self._allow_private_urls)
                 await self._install(key, connection)
         try:
             tools = await connection.tools(self._connect_timeout)
@@ -194,7 +211,7 @@ class McpPool:
         storage = self._storage(user_id, server)
         await seed_client(server, storage, self._redirect_uri)
         auth = build_auth(server, storage, self._redirect_uri, attempt.redirect, attempt.wait_callback)
-        connection = _Connection(server, auth)
+        connection = _Connection(server, auth, guarded=server.personal and not self._allow_private_urls)
         self._attempts[(user_id, server.name)] = (attempt, connection, key)
         done, _ = await asyncio.wait({attempt.url, connection.ready}, timeout=AUTHORIZE_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
         if attempt.url in done:
```

- [ ] **Step 4: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_pool.py tests/test_mcp_pool_oauth.py
uv run pytest -q
```

Expected: `37 passed`；全量 `208 passed, 1 skipped`。

---

## Task 6: 目录与引擎：通知、状态和授权接口

**Files:**

- Modify: `src/lgagent/catalog.py`（整文件替换）、`src/lgagent/engine.py`、`src/lgagent/events.py`、`src/lgagent/tools.py`
- Create: `tests/test_mcp_auth.py`

**Interfaces:**

- Consumes: Task 4 的 `McpPool` 方法；Task 2 的 `CredentialStore`。
- Produces: `Catalog(root, pool, credentials)`，新增 `status(user_id)`、`authorizable(user_id, name) -> McpServer`、`authorize`、`complete`、`cancel`；`McpStatus`、`UnknownServer`（在 `catalog.py`）；`Toolset(tools, notices=None)` 多一个 `notices` 属性；`events.MCP_NEEDS_AUTH = "mcp.needs_auth"`；`Engine.open(..., oauth_redirect_uri=DEFAULT_REDIRECT_URI)`；`Engine.mcp_status / mcp_authorize / mcp_complete / mcp_cancel`；`Engine._drive` 把 `toolset.notices` 作为 `("custom", notice)` 发布。

**Checks:**

- `uv run pytest -q tests/test_mcp_auth.py`
- `uv run pytest -q`

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_mcp_auth.py`：

```python
import json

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
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_mcp_auth.py
```

Expected: 收集阶段失败，`ImportError: cannot import name 'UnknownServer' from 'lgagent.catalog'`。

- [ ] **Step 3: 事件常量和 `Toolset.notices`**

```diff
# src/lgagent/events.py
@@ -1,4 +1,4 @@
-"""Custom events a Run publishes while a Subagent works. Every one carries the Subagent id."""
+"""Custom events a Run publishes. The task events come while a Subagent works and carry its id; `mcp.needs_auth` carries a server name."""

 from typing import TypedDict

@@ -11,6 +11,9 @@ TASK_FAILED = "task.failed"

 TASK_LIFECYCLE = {TASK_STARTED, TASK_FINISHED, TASK_FAILED}

+# An MCP server the user must authorize before the Run can use its tools: {"event": MCP_NEEDS_AUTH, "server": name}.
+MCP_NEEDS_AUTH = "mcp.needs_auth"
+

 class TaskEvent(TypedDict, total=False):
     event: str
```

```diff
# src/lgagent/tools.py
@@ -17,9 +17,11 @@ TOOLS = [add]
 class Toolset:
     """The tools one Run may call: the built-ins plus whatever the user's Skills and MCP servers add."""

-    def __init__(self, tools: list[BaseTool]):
+    def __init__(self, tools: list[BaseTool], notices: list[dict] | None = None):
         self.tools = list(tools)
         self.by_name = {t.name: t for t in self.tools}
+        # Events for the user that belong to this Run's start, e.g. an MCP server that needs authorization.
+        self.notices = list(notices or [])


 def _block_text(block) -> str:
```

- [ ] **Step 4: 替换 `src/lgagent/catalog.py`（整文件）**

```python
from dataclasses import dataclass
from pathlib import Path

from .events import MCP_NEEDS_AUTH
from .mcp_config import McpServer, load_servers
from .mcp_credentials import CredentialStore
from .mcp_pool import McpPool
from .skills import load_skills, skill_tool
from .tools import TOOLS, AskForm, Task, Toolset


class UnknownServer(Exception):
    """No MCP server of that name that the user can authorize."""


@dataclass(frozen=True)
class McpStatus:
    name: str
    personal: bool
    oauth: bool
    # connected, idle (nothing wrong, not connected yet), needs_auth, or failed (a recent connection attempt did not work).
    status: str


class Catalog:
    """What each user may use. `root/global` is for everyone, `root/users/<user_id>` for that user only; a personal entry wins over a global one of the same name."""

    def __init__(self, root: Path | None, pool: McpPool, credentials: CredentialStore):
        self._root = root
        self._pool = pool
        self._credentials = credentials

    def _personal_dir(self, user_id: str) -> Path | None:
        folder = self._root / "users" / user_id
        # A case-insensitive filesystem would map `ALICE` onto the folder of `alice`, so only the exact name may use it.
        return None if folder.exists() and folder.resolve().name != user_id else folder

    def _servers(self, user_id: str) -> list[McpServer]:
        if not self._root:
            return []
        mine = self._personal_dir(user_id)
        return load_servers(self._root / "global" / "mcp.json", mine / "mcp.json" if mine else None)

    async def _lacks_credential(self, user_id: str, server: McpServer) -> bool:
        return server.oauth is not None and not await self._credentials.has_tokens(user_id, server.name, server.connection["url"])

    async def toolset(self, user_id: str) -> Toolset:
        tools = list(TOOLS)
        notices = []
        if self._root:
            everyone, mine = self._root / "global", self._personal_dir(user_id)
            skills = load_skills(everyone / "skills", *([mine / "skills"] if mine else []))
            if skills:
                tools.append(skill_tool(skills))
            servers = self._servers(user_id)
            # A server that needs authorization is not even tried: connecting would register a new client with it every time.
            ready = [s for s in servers if not await self._lacks_credential(user_id, s)]
            reserved = {t.name for t in tools} | {Task.__name__, AskForm.__name__}
            tools += await self._pool.tools(user_id, ready, reserved)
            # Checked after connecting, because a credential the server rejected is forgotten by then.
            notices = [{"event": MCP_NEEDS_AUTH, "server": s.name} for s in servers if await self._lacks_credential(user_id, s)]
        return Toolset(tools, notices)

    async def status(self, user_id: str) -> list[McpStatus]:
        return [
            McpStatus(
                s.name,
                s.personal,
                s.oauth is not None,
                "needs_auth" if await self._lacks_credential(user_id, s) else self._pool.state(user_id, s),
            )
            for s in self._servers(user_id)
        ]

    def authorizable(self, user_id: str, name: str) -> McpServer:
        server = next((s for s in self._servers(user_id) if s.name == name and s.oauth is not None), None)
        if server is None:
            raise UnknownServer(name)
        return server

    async def close(self) -> None:
        await self._pool.close()

    async def authorize(self, user_id: str, name: str) -> str | None:
        return await self._pool.authorize(user_id, self.authorizable(user_id, name))

    async def complete(self, user_id: str, name: str, callback_url: str) -> None:
        await self._pool.complete(user_id, name, callback_url)

    async def cancel(self, user_id: str, name: str) -> None:
        await self._pool.cancel(user_id, name)
```

- [ ] **Step 5: 引擎：凭据存储、四个授权方法、发布通知**

```diff
# src/lgagent/engine.py
@@ -10,10 +10,11 @@ from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMe
 from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
 from langgraph.types import Command

-from .catalog import Catalog
+from .catalog import Catalog, McpStatus
 from .forms import FormField, InvalidAnswer, validate_answer
 from .graph import build_graph
-from .mcp_pool import McpPool
+from .mcp_credentials import CredentialStore
+from .mcp_pool import DEFAULT_REDIRECT_URI, McpPool
 from .subagent import subagent_thread

 logger = logging.getLogger(__name__)
@@ -106,14 +107,17 @@ class Engine:
         *,
         root: str | Path | None = None,
         allow_private_urls: bool = False,
+        oauth_redirect_uri: str = DEFAULT_REDIRECT_URI,
         max_steps: int = 50,
         run_timeout: float = 600.0,
         subagent_timeout: float = 120.0,
     ) -> AsyncIterator["Engine"]:
         async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
             graph = build_graph(model, saver, max_steps=max_steps, subagent_timeout=subagent_timeout)
-            catalog = Catalog(Path(root) if root else None, McpPool(allow_private_urls=allow_private_urls))
-            engine = cls(graph, saver, catalog, max_steps, run_timeout)
+            credentials = CredentialStore(saver.conn, saver.lock)
+            await credentials.setup()
+            pool = McpPool(allow_private_urls=allow_private_urls, credentials=credentials, redirect_uri=oauth_redirect_uri)
+            engine = cls(graph, saver, Catalog(Path(root) if root else None, pool, credentials), max_steps, run_timeout)
             try:
                 yield engine
             finally:
@@ -133,9 +137,13 @@ class Engine:
     def _config(self, session_id: str) -> dict:
         return {"configurable": {"thread_id": session_id}, "recursion_limit": self._max_steps}

-    async def _check_user(self, session_id: str, user_id: str) -> None:
+    @staticmethod
+    def _valid(user_id: str) -> None:
         if not _USER_ID.fullmatch(user_id):
             raise InvalidUserId(user_id)
+
+    async def _check_user(self, session_id: str, user_id: str) -> None:
+        self._valid(user_id)
         # A starting Run has no checkpoint yet (its tools are still loading), so its owner is only known here.
         run = self._runs.get(session_id)
         if run and run.user_id != user_id:
@@ -176,6 +184,25 @@ class Engine:
         await self._check_user(session_id, user_id)
         return session_id not in self._runs and bool(await self._unanswered_calls(session_id))

+    async def mcp_status(self, user_id: str) -> list[McpStatus]:
+        """The MCP servers the user can use and how each stands."""
+        self._valid(user_id)
+        return await self._catalog.status(user_id)
+
+    async def mcp_authorize(self, user_id: str, name: str) -> str | None:
+        """Start authorizing one of the user's OAuth servers; returns the URL to open, or None when it is already authorized."""
+        self._valid(user_id)
+        return await self._catalog.authorize(user_id, name)
+
+    async def mcp_complete(self, user_id: str, name: str, callback_url: str) -> None:
+        """Finish an authorization with the URL the browser ended up on; raises `AuthFailed` when it did not work."""
+        self._valid(user_id)
+        await self._catalog.complete(user_id, name, callback_url)
+
+    async def mcp_cancel(self, user_id: str, name: str) -> None:
+        self._valid(user_id)
+        await self._catalog.cancel(user_id, name)
+
     async def _abandon(self, session_id: str) -> None:
         calls = await self._unanswered_calls(session_id)
         if calls:
@@ -257,7 +284,9 @@ class Engine:
             async with asyncio.timeout(self._run_timeout):
                 graph_input = await build()
                 config = self._config(session_id)
-                config["configurable"]["toolset"] = await self._catalog.toolset(user_id)
+                toolset = config["configurable"]["toolset"] = await self._catalog.toolset(user_id)
+                for notice in toolset.notices:
+                    await run.publish(("custom", notice))
                 # durability="sync" persists each step before the next starts, so a killed process leaves a clean checkpoint.
                 async for mode, chunk in self._graph.astream(
                     graph_input,
```

- [ ] **Step 6: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_mcp_auth.py
uv run pytest -q
```

Expected: `11 passed`；全量 `219 passed, 1 skipped`。

---

## Task 7: CLI、文档、真实回归与全量验证

**Files:**

- Modify: `src/lgagent/cli.py`、`tests/test_cli.py`、`README.md`、`.scratch/langgraph-engine/TODO.md`

**Interfaces:**

- Consumes: Task 6 的 `Engine.mcp_*`、`McpStatus`、`UnknownServer`、`MCP_NEEDS_AUTH`。
- Produces: CLI 命令 `/auth <服务名>`、`/mcp`；`cli.authorize(engine, user_id, name)`、`cli.format_status(items)`；环境变量 `LG_OAUTH_REDIRECT_URI`。

**Checks:**

- `uv run pytest -q tests/test_cli.py`
- `uv run pytest -q`（全量）

- [ ] **Step 1: 写失败的测试**

```diff
# tests/test_cli.py
@@ -1,8 +1,15 @@
+import json
+
 import pytest
 from langgraph.errors import GraphRecursionError

-from lgagent.cli import describe, parse_args, parse_value, show
+from fakes import FakeModel, ai
+from lgagent import cli
+from lgagent.catalog import McpStatus
+from lgagent.cli import authorize, describe, format_status, parse_args, parse_value, render, show
+from lgagent.engine import Engine
 from lgagent.forms import FormField
+from oauth_helpers import approve


 @pytest.mark.parametrize(
@@ -55,3 +62,63 @@ async def test_show_reports_a_run_that_hit_a_limit_instead_of_crashing(error, ca
 )
 def test_parses_the_session_and_the_user(argv, expected):
     assert parse_args(argv) == expected
+
+
+def test_the_needs_auth_event_is_always_shown(capsys):
+    render("custom", {"event": "mcp.needs_auth", "server": "demo"}, watch=False)
+    assert "! demo needs authorization: /auth demo" in capsys.readouterr().out
+
+
+def test_formats_the_status_of_each_server():
+    items = [McpStatus("weather", False, True, "needs_auth"), McpStatus("mine", True, False, "connected")]
+    assert format_status(items).splitlines() == [
+        "weather  needs_auth  oauth",
+        "mine     connected   personal",
+    ]
+
+
+def test_formats_an_empty_status():
+    assert format_status([]) == "no MCP servers"
+
+
+def engine_with_an_oauth_server(tmp_path, url):
+    (tmp_path / "global").mkdir()
+    (tmp_path / "global" / "mcp.json").write_text(json.dumps({"demo": {"transport": "streamable_http", "url": url, "oauth": True}}), encoding="utf-8")
+    return Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), root=tmp_path)
+
+
+async def test_auth_authorizes_with_the_pasted_callback(tmp_path, oauth_url, monkeypatch, capsys):
+    async with engine_with_an_oauth_server(tmp_path, oauth_url) as engine:
+        seen = []
+        original = engine.mcp_authorize
+
+        async def recording(user_id, name):
+            seen.append(await original(user_id, name))
+            return seen[-1]
+
+        async def pasted(prompt):
+            return await approve(seen[-1])
+
+        monkeypatch.setattr(engine, "mcp_authorize", recording)
+        monkeypatch.setattr(cli, "ask", pasted)
+        await authorize(engine, "alice", "demo")
+        assert [s.status for s in await engine.mcp_status("alice")] == ["connected"]
+    out = capsys.readouterr().out
+    assert seen[0] in out and out.rstrip().endswith("authorized")
+
+
+async def test_auth_names_a_server_it_does_not_know(tmp_path, capsys):
+    async with Engine.open(str(tmp_path / "s.db"), FakeModel(respond=lambda m: ai("x")), root=tmp_path) as engine:
+        await authorize(engine, "alice", "nope")
+    assert "! no OAuth server named 'nope'" in capsys.readouterr().out
+
+
+async def test_auth_reports_a_pasted_address_that_does_not_work(tmp_path, oauth_url, monkeypatch, capsys):
+    async with engine_with_an_oauth_server(tmp_path, oauth_url) as engine:
+
+        async def pasted(prompt):
+            return "http://127.0.0.1:8765/callback?error=access_denied"
+
+        monkeypatch.setattr(cli, "ask", pasted)
+        await authorize(engine, "alice", "demo")
+    assert "! AuthFailed: the server refused: access_denied" in capsys.readouterr().out
```

- [ ] **Step 2: 跑测试，确认红**

```powershell
uv run pytest -q tests/test_cli.py
```

Expected: 收集阶段失败，`ImportError: cannot import name 'authorize' from 'lgagent.cli'`。

- [ ] **Step 3: 实现 CLI**

```diff
# src/lgagent/cli.py
@@ -7,13 +7,17 @@ import sys
 from langgraph.errors import GraphRecursionError

 from . import events
+from .catalog import McpStatus, UnknownServer
 from .engine import Engine, InvalidUserId, NothingToResume, WrongUser
-from .events import TASK_LIFECYCLE
+from .events import MCP_NEEDS_AUTH, TASK_LIFECYCLE
 from .forms import FormField, InvalidAnswer
+from .mcp_oauth import AuthFailed
+from .mcp_pool import DEFAULT_REDIRECT_URI
 from .models import make_model

 DB_PATH = "sessions.db"
 ROOT = os.environ.get("LG_ROOT", "agent-data")
+REDIRECT_URI = os.environ.get("LG_OAUTH_REDIRECT_URI", DEFAULT_REDIRECT_URI)


 def parse_value(field: FormField, raw: str):
@@ -68,7 +72,9 @@ def render(mode: str, chunk, watch: bool = False) -> None:
         if meta.get("langgraph_node") == "agent" and message.text:
             print(message.text, end="", flush=True)
     elif mode == "custom":
-        if watch or chunk["event"] in TASK_LIFECYCLE:
+        if chunk["event"] == MCP_NEEDS_AUTH:
+            print(f"\n! {chunk['server']} needs authorization: /auth {chunk['server']}")
+        elif watch or chunk["event"] in TASK_LIFECYCLE:
             print(f"\n{describe(chunk)}")
     elif mode == "updates" and "agent" in chunk:
         for call in chunk["agent"]["messages"][-1].tool_calls:
@@ -84,6 +90,32 @@ async def show(stream, watch: bool) -> None:
     print()


+def format_status(items: list[McpStatus]) -> str:
+    if not items:
+        return "no MCP servers"
+    name_width = max(len(s.name) for s in items)
+    status_width = max(len(s.status) for s in items)
+    return "\n".join(
+        f"{s.name:<{name_width}}  {s.status:<{status_width}}  {'oauth' if s.oauth else 'personal' if s.personal else ''}".rstrip()
+        for s in items
+    )
+
+
+async def authorize(engine: Engine, user_id: str, name: str) -> None:
+    try:
+        url = await engine.mcp_authorize(user_id, name)
+        if url is None:
+            print("already authorized")
+            return
+        print(f"Open this address, approve, then paste the address the browser ends up on:\n{url}")
+        await engine.mcp_complete(user_id, name, (await ask("callback URL: ")).strip())
+        print("authorized")
+    except UnknownServer:
+        print(f"! no OAuth server named {name!r}")
+    except AuthFailed as err:
+        print(f"! AuthFailed: {err}")
+
+
 async def trace(engine: Engine, session_id: str, user_id: str, subagent_id: str) -> None:
     messages = await engine.subagent_messages(session_id, subagent_id, user_id=user_id)
     if not messages:
@@ -94,7 +126,7 @@ async def trace(engine: Engine, session_id: str, user_id: str, subagent_id: str)

 async def main(session_id: str, user_id: str) -> None:
     watch = False
-    async with Engine.open(DB_PATH, make_model(), root=ROOT) as engine:
+    async with Engine.open(DB_PATH, make_model(), root=ROOT, oauth_redirect_uri=REDIRECT_URI) as engine:
         try:
             if await engine.interrupted(session_id, user_id=user_id):
                 print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
@@ -111,6 +143,10 @@ async def main(session_id: str, user_id: str) -> None:
                 if command == "/watch":
                     watch = not watch
                     print(f"watch {'on' if watch else 'off'}")
+                elif command == "/auth":
+                    await authorize(engine, user_id, arg.strip())
+                elif command == "/mcp":
+                    print(format_status(await engine.mcp_status(user_id)))
                 elif command == "/trace":
                     await trace(engine, session_id, user_id, arg.strip())
                 elif command == "/resume":
```

- [ ] **Step 4: README 与 TODO**

```diff
# README.md
@@ -19,7 +19,7 @@ uv run pytest                 # 测试使用 FakeModel，不需要 key 和网络

 - `("messages", (消息块, meta))`：只有 Agent 的回复 token，`meta["langgraph_node"] == "agent"`。
 - `("updates", {节点名: 更新})`：节点完成时的状态更新，工具调用和工具结果在这里；Form 暂停时是 `{"__interrupt__": (...)}`。
-- `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。
+- `("custom", {...})`：Subagent 的过程，事件名和字段见 `src/lgagent/events.py`，每条都带 `id`（Subagent id）。另有 `mcp.needs_auth`（带 `server` 名）：某个 MCP 服务需要用户授权，这个 Run 用不上它的工具。

 护栏（`Engine.open` 的参数）：`max_steps`（默认 50）、`run_timeout`（默认 600 秒）、`subagent_timeout`（默认 120 秒）。主 Run 达到上限时订阅者收到 `GraphRecursionError` 或 `TimeoutError`；Subagent 达到上限或超时时，父 Agent 收到一条 `Subagent failed: ...` 的错误工具结果并继续。

@@ -53,4 +53,13 @@ agent-data/
 - 连接在用户第一次有 Run 时建立并保持到引擎关闭；连不上的服务跳过并记 warning，60 秒内不重试。名字不合法（模型 API 要求 `[A-Za-z0-9_-]{1,64}`）或重名的工具被跳过，内置工具优先。
 - 工具返回的非文本内容（图片等）只给模型一个 `[image omitted]` 占位。日志不含请求头。
 - 升级前创建、没有归属的旧 Session，由第一个向它发消息的用户绑定。
-- 不支持 OAuth 授权的服务（见 `.scratch/langgraph-engine/TODO.md`）。
+**OAuth**：服务配置里写 `"oauth": true`（只能用于 `streamable_http`），可选 `"scope"`；服务不支持动态注册客户端时，写 `"oauth": {"client_id": "...", "client_secret": "..."}`（`client_secret` 可省略）。授权由用户在 Run 之外完成，见 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md`：
+
+1. `/auth <服务名>`（引擎里是 `mcp_authorize`）打印一个授权地址；用户在浏览器里打开并同意。
+2. 浏览器会被重定向到 `LG_OAUTH_REDIRECT_URI`（默认 `http://127.0.0.1:8765/callback`），那里没有服务在监听，页面打不开是正常的。把此时地址栏里的**完整地址**粘贴回来（引擎里是 `mcp_complete`）。
+3. 凭据（token 和注册的客户端）按（用户，服务名，服务 URL）存进引擎的 SQLite，其他用户读不到，重启后仍有效，过期会自动刷新。
+4. 没有凭据的服务，Run 里不会去连接，也看不到它的工具；每个这样的 Run 开头会发一条 `mcp.needs_auth` 事件（CLI 会提示 `/auth <服务名>`）。Run 中途凭据失效时该次工具调用返回错误，凭据被清掉，当次 Run 就会发出 `mcp.needs_auth`。
+5. `/mcp` 列出你能用的服务和状态：`connected`、`idle`（凭据在，还没连接）、`needs_auth`、`failed`。
+6. 个人服务的每个 HTTP 请求（包括授权服务器的发现、注册、换 token 和重定向）都要满足"https 且公网地址"。
+
+限制：token 以明文存放在 SQLite 里；没有"撤销授权"，重新授权会覆盖旧凭据；必须能用本地浏览器打开授权地址。
```

```diff
# .scratch/langgraph-engine/TODO.md
@@ -6,9 +6,6 @@ Not started, no plan yet.
 - OpenCode event mapping
 - Idempotency keys for resume
 - Session list and metadata
-
-
-- MCP OAuth（计划 05）：授权在 Run 外进行（`engine.mcp_authorize` / `mcp_complete`），回调 URL 粘贴给 CLI（`/auth <server>`），token 按 (用户, 服务, URL 哈希) 存进 SQLite，Run 里没有 token 的服务跳过并发 `mcp.needs_auth` 事件。写计划前要先验证 `OAuthClientProvider` 能否接进 langchain-mcp-adapters。
 - 沙箱执行 Skill 里的脚本
 - 空闲回收 MCP 连接（用户很多时）
 - Skill 与 MCP 的上传管理接口
```

`CONTEXT.md` 的两个新术语（授权、凭据）和 `docs/adr/0001-mcp-oauth-authorization-outside-the-run.md` 在 grilling 阶段已经保存，随这一批一起提交。

- [ ] **Step 5: 跑聚焦测试和全量**

```powershell
uv run pytest -q tests/test_cli.py
uv run pytest -q
git add -N .; git diff --check
```

Expected: `23 passed`；全量 `225 passed, 1 skipped`；`git diff --check` 没有输出。再确认没有 BOM：

```powershell
uv run python -c "import pathlib; print([str(p) for p in list(pathlib.Path('src').rglob('*.py'))+list(pathlib.Path('tests').rglob('*.py'))+[pathlib.Path('README.md'),pathlib.Path('CONTEXT.md')] if p.read_bytes().startswith(b'\xef\xbb\xbf')])"
```

Expected: 打印 `[]`。

- [ ] **Step 6: 真实回归：用真实的 CLI 加真实模型走完整个授权流程（全部在仓库外的临时目录里做）**

创建 `C:\Users\daneding\AppData\Local\Temp\opencode\drive_cli.py`。它启动本地 OAuth 服务，驱动真实的 `lgagent` 子进程：读出 `/auth` 打印的授权地址，模拟浏览器取回回调地址再粘贴回去：

```python
"""Drive the real CLI through the whole OAuth flow against a local OAuth server, with the real model on top.

Run from an empty folder: python drive_cli.py <repo>. Needs DMXAPI_API_KEY.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler

watchdog = threading.Timer(240, lambda: os._exit(2))  # never hang the session
watchdog.daemon = True
watchdog.start()
repo = Path(sys.argv[1])
sys.path.insert(0, str(repo / "tests"))
from oauth_helpers import run_oauth_server  # noqa: E402


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def browser(url: str) -> str:
    try:
        build_opener(NoRedirect).open(Request(url))
    except Exception as err:  # the 302 surfaces as an HTTPError carrying the Location header
        return err.headers["Location"]
    raise RuntimeError("no redirect")


def cli(*args, stdin_lines):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "LG_ROOT": str(Path.cwd() / "agent-data")}
    return subprocess.Popen(
        ["uv", "run", "--project", str(repo), "lgagent", *args],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env,
    )


with run_oauth_server() as url:
    root = Path.cwd() / "agent-data" / "global"
    root.mkdir(parents=True, exist_ok=True)
    (root / "mcp.json").write_text(json.dumps({"demo": {"transport": "streamable_http", "url": url, "oauth": True}}), encoding="utf-8")

    # 1. a user without credentials: /mcp shows needs_auth, and a message prints the hint
    p = cli("auth1", "--user", "alice", stdin_lines=None)
    out, _ = p.communicate("/mcp\nhello\n/exit\n", timeout=120)
    print("1.", [l for l in out.splitlines() if "demo" in l])

    # 2. /auth: read the URL the CLI prints, play the browser, paste the callback back
    p = cli("auth1", "--user", "alice", stdin_lines=None)
    p.stdin.write("/auth demo\n")
    p.stdin.flush()
    seen = []
    for line in p.stdout:
        seen.append(line.rstrip())
        if line.startswith("http"):
            p.stdin.write(browser(line.strip()) + "\n")
            p.stdin.flush()
        if line.strip().endswith("authorized"):
            break
    print("2.", seen[-1])
    p.stdin.write("/mcp\nUse the demo_whoami tool and tell me exactly what it returns.\n/exit\n")
    p.stdin.flush()
    rest, _ = p.communicate(timeout=180)
    print("   ", [l for l in rest.splitlines() if "demo" in l or "authorized" in l][:6])

    # 3. bob has nothing
    p = cli("auth2", "--user", "bob", stdin_lines=None)
    out, _ = p.communicate("/mcp\n/exit\n", timeout=120)
    print("3.", [l for l in out.splitlines() if "demo" in l])

    # 4. a new process: the credential is still there, and the tool works without asking again
    p = cli("auth3", "--user", "alice", stdin_lines=None)
    out, _ = p.communicate("/mcp\nUse the demo_whoami tool and tell me exactly what it returns.\n/mcp\n/exit\n", timeout=180)
    print("4.", [l for l in out.splitlines() if "demo" in l or "authorized" in l][:6])
```

```powershell
$d = "C:\Users\daneding\AppData\Local\Temp\opencode\real5"
Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $d | Out-Null
Set-Location $d
$env:PYTHONUNBUFFERED = "1"
uv run --project C:\Users\daneding\projects\langgraph-poc python -u C:\Users\daneding\AppData\Local\Temp\opencode\drive_cli.py C:\Users\daneding\projects\langgraph-poc
```

Expected（模型的措辞会不同，关键点是这几行）：

```
1. ['> demo  needs_auth  oauth', '! demo needs authorization: /auth demo']
2. callback URL: authorized
    ['> demo  connected  oauth', '[tool] demo_whoami {}', ..., 'authorized']
3. ['> demo  needs_auth  oauth']
4. ['> demo  idle  oauth', '[tool] demo_whoami {}', ..., 'authorized', '> demo  connected  oauth']
```

即：1 没有凭据时提示授权；2 授权后状态变 `connected`，模型调用工具得到 `authorized`；3 别的用户仍是 `needs_auth`；4 重启后凭据还在，状态 `idle`，直接调用成功。进程退出码为 0（脚本里有 240 秒的看门狗，超时会以退出码 2 结束）。

清理：

```powershell
Set-Location C:\Users\daneding\projects\langgraph-poc
Remove-Item -Recurse -Force C:\Users\daneding\AppData\Local\Temp\opencode\real5, C:\Users\daneding\AppData\Local\Temp\opencode\drive_cli.py -ErrorAction SilentlyContinue
git status --short
```

Expected: `git status` 只列出本计划涉及的文件（`pyproject.toml`、`uv.lock`、`src/`、`tests/`、`README.md`、`CONTEXT.md`、`docs/`、`.scratch/langgraph-engine/` 下的文件），没有 `sessions.db`、`agent-data` 之类的残留。

- [ ] **Step 7: 全量测试，然后等待你确认再提交**

```powershell
uv run pytest -q
```

Expected: `225 passed, 1 skipped`。这是最后一个任务，批次评审（Standards 与 Spec 两个轴）和提交由 executing-plans 流程完成。


---

## 修订记录（评审后）

执行完成后做了代码评审（Standards 与 Spec 两个轴），按评审意见做了下面的修改。计划正文里相应的代码以实际仓库为准。

1. **工具调用有超时**（`tools.py`、`graph.py`、`subagent.py`、`engine.py`）：`call_tool(toolset, call, timeout=TOOL_TIMEOUT)`，`Engine.open(tool_timeout=120.0)`，主图和 Subagent 图都用它，超时得到 `Tool failed: TimeoutError`。起因是评审里"会话中途凭据被撤销"这个问题，我用 2 秒有效期、刷新一律失败的本地服务实测：令牌过期后那次工具调用会一直卡住（原来没有任何工具超时，会卡到 Run 的 600 秒上限），连接随后断开、凭据还在，下一个 Run 开头重连被拒后才清掉凭据并发出 `mcp.needs_auth`。加了超时后，那次调用在 `tool_timeout` 之后返回错误。`Tool failed:` 的文字对空消息的异常也回落到类型名。
2. **`authorize` 的"取消旧的、登记新的"没有 `await` 隔开**（`mcp_pool.py`）：先 `seed_client`，再同步换掉条目，最后才关旧连接。被取代的那次 `authorize` 调用以 `AuthFailed` 结束。新增 `_drop`，只在条目仍是这个连接时才忘掉它，`complete`、`authorize` 的失败分支都用它。
3. **`_own` 被取消或提前结束时，`_ready` 以 `ConnectionError("closed before it was ready")` 结束**，并加了读异常的回调，消除 "exception never retrieved" 警告；原先 `complete` 与 `cancel` 并发时会白等 30 秒。
4. **并发 `complete`**：第二次调用只返回"正在完成"的错误，不取消第一次的授权；授权已过期（连接已死或回调已被超时取消）则返回"已过期"。
5. **`_load` 失败时只在条目仍是这个连接时才弹掉**。
6. **回调里的 `error` 值只在属于 RFC 6749 标准错误码时才回显**（`OAUTH_ERRORS`），其他一律显示 "the server refused the authorization"。
7. **CLI `/auth` 捕获其余异常，只打印类型名**；`oauth` 配置里的 `scope`、`client_id`、`client_secret` 不允许空字符串。
8. **`McpServer.url` 属性**替代到处重复的 `server.connection["url"]`；`Engine._valid` 改名为 `_require_valid_id`。
9. 文档：README 的 `**OAuth**` 段前补空行；中途失效的措辞改成上面验证过的行为；"token" 改成"令牌"；补充 `tool_timeout`。

新增的测试：tools 1 个（工具超时）、engine 2 个（主图与 Subagent 的挂起工具）、mcp_config 4 个（空字符串三个、`url` 属性）、mcp_pool 1 个（不弹掉更新的连接）、mcp_pool_oauth 6 个（并发 `authorize`、并发 `complete`、`complete` 与 `cancel` 并发、过期的尝试没有未读取的异常、错误码两个）、cli 1 个。

**补充的已知限制（有意不修）：**

- 刷新令牌时遇到服务端 5xx，SDK 会回落到完整授权流程，我们会清掉令牌，用户要重新授权。
- `LG_OAUTH_REDIRECT_URI` 改了之后，已动态注册的旧客户端不会自动重新注册，需要手工清理凭据表里的 `client_info`。
- `Catalog` 两次查凭据之间恰好有授权完成时，当次 Run 既没有工具也没有提示（极窄）。
- 引擎关闭后仍在进行的 `authorize` 会把连接装进已关闭的池（影响很小）。
- 评审里剩下的判断性意见：`McpStatus.status` 是裸字符串、`_attempts` 的值是三元组、`authorize` 与 `complete` 失败分支有重复。
