# 14: 个人 MCP Server 的添加与删除

**Goal:** 用户可以在 playground 里添加、删除自己的个人 MCP Server，而不用手写 `agent-data/users/<user>/mcp.json`。

**Architecture:** 配置仍然只是 `mcp.json` 文件，没有新存储。后端在 `mcp_config.py` 加三个函数（校验一条个人配置、加入文件、从文件删除），`Catalog` 把它们和 URL 检查、连接池清理、凭据清理串起来，`Engine` 暴露 `mcp_add` / `mcp_remove`，HTTP 层加 `POST /mcp` 和 `DELETE /mcp/{name}`。前端在 `Api`、`Chat` 各加两个方法，`McpPanel` 加“添加 MCP”按钮和一个 `McpForm`，个人服务行上加“删除”。

```
McpForm ──onSubmit──> Chat.addMcp ──> Api.mcpAdd ──POST /mcp──> engine.mcp_add
                                                                   │ Catalog.add
                                                                   │  personal_server()   格式校验
                                                                   │  McpPool.check()     https + 公网地址
                                                                   │  add_server()        重名检查，原子写 users/<id>/mcp.json
McpPanel 删除 ─> Chat.removeMcp ─> Api.mcpRemove ─DELETE /mcp/{name}─> engine.mcp_remove
                                                                   │ Catalog.remove
                                                                   │  remove_server()     改文件
                                                                   │  McpPool.forget()    关连接、清失败记录、结束待完成的授权
                                                                   │  CredentialStore.delete()  删该用户对它的所有凭据
```

**Tech Stack:** Python（Starlette、pytest + pytest-asyncio）；React 19、Vite、TypeScript、Vitest。

**Spec:** 本轮讨论（grill 已确认，七条全部按推荐）；术语见 `CONTEXT.md` 的 **MCP Server** 条目。

**Ticket:** 无。

**Global Constraints:**

- 只加、删**个人** MCP Server，只能是远程 `streamable_http`，不接受 stdio，不改全局配置。
- 表单字段：名称、URL、请求头（可选）、OAuth（关 / 开；开时可选 scope、client_id、client_secret）。后端沿用 `mcp_config._connection` / `_oauth` 的校验，不另写一套。
- 名称与已有的全局或个人 MCP Server 重名：拒绝，409。判断依据是两份 `mcp.json` 里的键，包括用户自己写的 `{"disabled": true}`。
- 添加时只做格式校验和 `check_url`（个人服务必须 https 且为公网地址；`LG_ALLOW_PRIVATE_URLS=1` 时放行），**不连接**服务器。校验失败返回 400 和固定文案，不回显 URL 或请求头。
- 删除个人服务做三件事：改 `mcp.json`、关闭并忘掉连接池里该用户对它的连接与待完成的授权、删除该用户对它的全部 OAuth 凭据。
- 请求头可能含 Bearer token：沿用明文存放在 `mcp.json`，但 `GET /mcp` 和 `POST /mcp` 的响应永远不含请求头；前端不回显。带 `shortcut:` 注释。
- 不能改写一个读不出来的 `mcp.json`（会丢掉里面的内容）：拒绝，400。
- 写文件用“写临时文件再 `os.replace`”。同一进程里读—改—写之间没有 `await`，所以不会交错；多个进程共用一个目录会丢更新，带 `shortcut:` 注释。
- 不新增编辑表单（修改 = 删除再添加）、不做全局服务的管理、不做连接测试。
- 仓库约定：工作区文件是 CRLF（用 edit 工具改现有文件会保留）、不要 BOM、代码注释用英文、界面文字用中文。

**Checks:**

- 后端：`uv run pytest -q tests/test_mcp_manage.py tests/test_server_mcp.py`；最后一个任务跑全量 `uv run pytest -q`（约 2 分钟）。项目没有 Python 类型检查或 lint 配置。
- 前端（在 `playground/` 里）：`pnpm typecheck`、`pnpm test`、`pnpm build`。

**注意：** 工作区里 `src/lgagent/catalog.py`、`tests/test_users.py`、`CONTEXT.md`、`README.md` 在本计划开始前就有未提交的改动（`workspace` 相关）。本计划的改动叠在它们上面；提交时 `catalog.py` 要按 hunk 拆开，别把不相干的改动带进本次提交。`CONTEXT.md` 里本次只改了 **MCP Server** 条目一句话。

---

## Task 1: 后端：配置、Catalog、连接池、凭据、Engine

**Files:**

- Modify: `src/lgagent/mcp_config.py`（`_add` 拆出 `_server`，加 `ServerExists`、`personal_server`、`add_server`、`remove_server`）
- Modify: `src/lgagent/mcp_credentials.py`（`CredentialStore.delete`）
- Modify: `src/lgagent/mcp_pool.py`（`McpPool.check`、`McpPool.forget`）
- Modify: `src/lgagent/catalog.py`（`InvalidServer`、`NoPersonalServer`、`Catalog.add`、`Catalog.remove`）
- Modify: `src/lgagent/engine.py:370-391`（`mcp_add`、`mcp_remove`）
- Create: `tests/test_mcp_manage.py`

**Interfaces:**

- Produces:
  - `mcp_config.ServerExists(Exception)`
  - `mcp_config.personal_server(name: str, entry: dict) -> McpServer`（`ValueError` 的文案是固定文本）
  - `mcp_config.add_server(global_path: Path, personal_path: Path, name: str, entry: dict) -> None`（重名抛 `ServerExists`，读不出现有文件抛 `ValueError`）
  - `mcp_config.remove_server(personal_path: Path, name: str) -> None`
  - `McpPool.check(url: str) -> None`（抛 `RejectedUrl`）、`McpPool.forget(user_id: str, name: str) -> None`
  - `CredentialStore.delete(user_id: str, server: str) -> None`
  - `catalog.InvalidServer`、`catalog.NoPersonalServer`
  - `Engine.mcp_add(user_id: str, name: str, *, url, headers=None, oauth=None) -> McpStatus`
  - `Engine.mcp_remove(user_id: str, name: str) -> None`

**Checks:**

- `uv run pytest -q tests/test_mcp_manage.py tests/test_mcp_auth.py tests/test_users.py`

- [ ] **Step 1: 写第一个失败的行为测试（添加）**

Create `tests/test_mcp_manage.py`：

```python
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
```

Expected: 收集阶段就失败，`mcp_add` 不存在（`AttributeError`）。

- [ ] **Step 2: 跑这个测试，确认是红的**

```bash
uv run pytest -q tests/test_mcp_manage.py
```

Expected: `test_a_user_can_add_a_personal_server` 因 `AttributeError: 'Engine' object has no attribute 'mcp_add'`（或导入 `InvalidServer` 失败）而失败。

- [ ] **Step 3: 配置层**

Modify `src/lgagent/mcp_config.py`。顶部 import 加 `os`：

```python
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
```

把 `NAME = ...` 下面补一行常量：

```python
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
NAME_RULE = "name must match [a-z0-9][a-z0-9_-]*"
```

把 `_add`（现 `mcp_config.py:102-114`）整段替换为：

```python
def _server(name: str, entry, personal: bool) -> McpServer:
    connection = _connection(entry, personal)
    oauth = _oauth(entry.get("oauth"))
    if oauth is not None and connection["transport"] != "streamable_http":
        raise ValueError("oauth needs a streamable_http server")
    return McpServer(name, connection, personal, oauth)


def _add(servers: dict[str, McpServer], name: str, entry, personal: bool) -> None:
    try:
        if not NAME.fullmatch(name):
            raise ValueError(NAME_RULE)
        if isinstance(entry, dict) and entry.get("disabled") is True:
            return
        servers[name] = _server(name, entry, personal)
    except ValueError as err:
        logger.warning("mcp server %s skipped: %s", name, err)
```

在 `load_servers` 之后、`class RejectedUrl` 之前加：

```python
class ServerExists(Exception):
    """A global or personal server of that name is in the config already."""


def personal_server(name: str, entry: dict) -> McpServer:
    """Checks an entry a user is adding. The messages of the ValueError are fixed text, so they are safe to show."""
    if not NAME.fullmatch(name):
        raise ValueError(NAME_RULE)
    return _server(name, entry, personal=True)


def _load_strict(path: Path) -> dict:
    """Like `_read`, but a file that cannot be read is an error: it is about to be rewritten, and a rewrite would lose what it holds."""
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("your MCP config file cannot be read")
    return data


def _save(path: Path, data: dict) -> None:
    # shortcut: nothing locks the file between reading and writing, so two engine processes on one folder can lose an update; one process cannot, as no await sits between. Header values are stored as plain text.
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, path)


def add_server(global_path: Path, personal_path: Path, name: str, entry: dict) -> None:
    """Adds a personal entry. The name must be new in both files, `disabled` entries included."""
    mine = _load_strict(personal_path)
    if name in _read(global_path) or name in mine:
        raise ServerExists(name)
    _save(personal_path, {**mine, name: entry})


def remove_server(personal_path: Path, name: str) -> None:
    mine = _load_strict(personal_path)
    mine.pop(name, None)
    _save(personal_path, mine)
```

- [ ] **Step 4: 凭据、连接池**

Modify `src/lgagent/mcp_credentials.py`，在 `clear_tokens` 之后加：

```python
    async def delete(self, user_id: str, server: str) -> None:
        """Forget everything the user has with a server, whatever URL it had."""
        async with self._lock:
            await self._conn.execute("DELETE FROM mcp_credentials WHERE user_id = ? AND server = ?", (user_id, server))
            await self._conn.commit()
```

Modify `src/lgagent/mcp_pool.py`，在 `cancel` 之后、`close` 之前加：

```python
    async def check(self, url: str) -> None:
        """Raises `RejectedUrl` when a personal server may not be called at this URL."""
        await check_url(url, allow_private=self._allow_private_urls)

    async def forget(self, user_id: str, name: str) -> None:
        """For a server that is gone: ends its pending authorization, closes the user's connections to it and drops what is remembered about their failures."""
        await self.cancel(user_id, name)
        keys = [k for k in [*self._connections, *self._failed] if k[:2] == (user_id, name)]
        stale = [c for k in keys if (c := self._connections.pop(k, None))]
        for key in keys:
            self._failed.pop(key, None)
        await asyncio.gather(*(c.close() for c in stale))
```

- [ ] **Step 5: Catalog 与 Engine**

Modify `src/lgagent/catalog.py`。import 行改为：

```python
from .mcp_config import McpServer, RejectedUrl, add_server, load_servers, personal_server, remove_server
```

在 `UnknownServer` 之后加：

```python
class InvalidServer(Exception):
    """A personal MCP server that cannot be added. Its text is ours, so it is safe to show."""


class NoPersonalServer(Exception):
    """The user has no personal MCP server of that name."""
```

在 `Catalog.authorizable` 之前加：

```python
    def _personal_file(self, user_id: str) -> Path:
        mine = self._personal_dir(user_id) if self._root else None
        if mine is None:
            raise InvalidServer("this user cannot have personal MCP servers")
        return mine / "mcp.json"

    async def add(self, user_id: str, name: str, *, url, headers=None, oauth=None) -> McpStatus:
        path = self._personal_file(user_id)
        entry = {k: v for k, v in {"transport": "streamable_http", "url": url, "headers": headers, "oauth": oauth}.items() if v is not None and v is not False}
        try:
            server = personal_server(name, entry)
            await self._pool.check(server.url)
        except (ValueError, RejectedUrl) as err:
            raise InvalidServer(str(err)) from None
        except OSError:  # the address did not resolve
            raise InvalidServer("the server address could not be resolved") from None
        try:
            add_server(self._root / "global" / "mcp.json", path, name, entry)
        except ValueError as err:
            raise InvalidServer(str(err)) from None
        return next(s for s in await self.status(user_id) if s.name == name)

    async def remove(self, user_id: str, name: str) -> None:
        if not any(s.name == name and s.personal for s in self._servers(user_id)):
            raise NoPersonalServer(name)
        try:
            remove_server(self._personal_file(user_id), name)
        except ValueError as err:
            raise InvalidServer(str(err)) from None
        await self._pool.forget(user_id, name)
        await self._credentials.delete(user_id, name)
```

Modify `src/lgagent/engine.py`，在 `mcp_cancel` 之后加：

```python
    async def mcp_add(self, user_id: str, name: str, *, url, headers=None, oauth=None) -> McpStatus:
        """Adds a personal MCP server for the user; raises `InvalidServer` for one that may not be added and `ServerExists` for a taken name."""
        self._require_valid_id(user_id)
        return await self._catalog.add(user_id, name, url=url, headers=headers, oauth=oauth)

    async def mcp_remove(self, user_id: str, name: str) -> None:
        """Removes one of the user's personal MCP servers, with the connection and the credentials the user has for it."""
        self._require_valid_id(user_id)
        await self._catalog.remove(user_id, name)
```

- [ ] **Step 6: 跑第一个测试，确认变绿**

```bash
uv run pytest -q tests/test_mcp_manage.py
```

Expected: `1 passed`。

- [ ] **Step 7: 补其余行为测试**

在 `tests/test_mcp_manage.py` 末尾追加：

```python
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
```

Expected: 追加的测试第一次运行就应该全绿，因为 Step 3–5 已经实现了它们；任何一个红的都说明实现与计划不符，先改实现。

- [ ] **Step 8: 跑相关测试，确认没有破坏 `_add` 的拆分**

```bash
uv run pytest -q tests/test_mcp_manage.py tests/test_mcp_auth.py tests/test_users.py
```

Expected: 全部通过（`test_mcp_auth.py`、`test_users.py` 覆盖了 `load_servers` 的既有行为：同名覆盖、`disabled`、非法条目被跳过）。

---

## Task 2: HTTP 层：`POST /mcp` 与 `DELETE /mcp/{name}`

**Files:**

- Modify: `src/lgagent/server.py:19-20,35,66-68,295-314,339-342`
- Test: `tests/test_server_mcp.py`

**Interfaces:**

- Consumes: `Engine.mcp_add`、`Engine.mcp_remove`、`InvalidServer`、`NoPersonalServer`、`ServerExists`（Task 1）
- Produces:
  - `POST /mcp`，body `{name: string, url: string, headers?: {string: string}, oauth?: true | {scope?, client_id?, client_secret?}}` → `201` + `{name, personal: true, oauth, status}`；错误 `400`（格式、地址、读不出的配置、非法用户）、`409`（重名）
  - `DELETE /mcp/{name}` → `204`；不是该用户的个人服务 → `404 {"error": "no such personal server"}`

**Checks:**

- `uv run pytest -q tests/test_server_mcp.py`

- [ ] **Step 1: 写失败的测试**

在 `tests/test_server_mcp.py` 末尾追加：

```python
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
        ({"url": PUBLIC}, 400),
        ({"name": 5, "url": PUBLIC}, 400),
        ({"name": "web"}, 400),
        ({"name": "web", "url": "http://93.184.216.34/mcp"}, 400),
        ({"name": "web", "url": PUBLIC, "oauth": "yes"}, 400),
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
```

Expected: 新测试失败，`POST /mcp` 返回 405，`DELETE /mcp/web` 返回 404/405。

- [ ] **Step 2: 跑测试，确认是红的**

```bash
uv run pytest -q tests/test_server_mcp.py
```

Expected: 新增的 4 组测试失败（状态码不符），原有测试仍通过。

- [ ] **Step 3: 加路由和错误映射**

Modify `src/lgagent/server.py`。

import：

```python
from .catalog import InvalidServer, NoPersonalServer, UnknownServer
```

```python
from .mcp_config import ServerExists
from .mcp_oauth import AuthFailed
```

`_REFUSALS` 里，在 `UnknownServer` 一行之后加：

```python
    InvalidServer: (400, None),  # its text is ours
    ServerExists: (409, "a server of that name exists already"),
    NoPersonalServer: (404, "no such personal server"),
```

在 `mcp_list` 之后加两个处理函数：

```python
    @_guarded
    async def mcp_add(request: Request, user_id: str) -> Response:
        body = await _json_body(request, SMALL_BODY)
        name = body.get("name")
        if not isinstance(name, str):
            raise BadRequest("name must be a string")
        added = await engine.mcp_add(user_id, name, url=body.get("url"), headers=body.get("headers"), oauth=body.get("oauth"))
        return JSONResponse(asdict(added), status_code=201)

    @_guarded
    async def mcp_remove(request: Request, user_id: str) -> Response:
        await engine.mcp_remove(user_id, request.path_params["name"])
        return Response(status_code=204)
```

路由表里，`Route("/mcp", mcp_list, ...)` 之后加：

```python
            Route("/mcp", mcp_add, methods=["POST"]),
            Route("/mcp/{name}", mcp_remove, methods=["DELETE"]),
```

- [ ] **Step 4: 跑测试，确认变绿**

```bash
uv run pytest -q tests/test_server_mcp.py tests/test_mcp_manage.py
```

Expected: 全部通过。

---

## Task 3: 前端核心：`Api`、`Chat`、表单数据转换

**Files:**

- Modify: `playground/src/core/types.ts:30`（加 `NewMcpServer`）
- Modify: `playground/src/core/api.ts:113-128`
- Modify: `playground/src/core/chat.ts:6-22,340-396`
- Create: `playground/src/core/mcp.ts`
- Test: `playground/src/core/api.test.ts`、`playground/src/core/chat.test.ts`、Create `playground/src/core/mcp.test.ts`

**Interfaces:**

- Consumes: Task 2 的 `POST /mcp`、`DELETE /mcp/{name}`
- Produces:
  - `NewMcpServer = { name: string; url: string; headers?: Record<string, string>; oauth?: true | { scope?: string; client_id?: string; client_secret?: string } }`
  - `Api.mcpAdd(server: NewMcpServer): Promise<void>`、`Api.mcpRemove(name: string): Promise<void>`
  - `Chat.addMcp(server: NewMcpServer): Promise<boolean>`（成功 `true`；失败把原因放进 `error` 并返回 `false`）、`Chat.removeMcp(name: string): Promise<void>`
  - `core/mcp.ts`：`McpDraft`、`emptyDraft`、`parseHeaders(text): Record<string, string>`、`newServer(draft: McpDraft): NewMcpServer`（输入不合法时抛带中文说明的 `Error`）

**Checks:**

- `pnpm typecheck`
- `pnpm vitest run src/core/mcp.test.ts src/core/api.test.ts src/core/chat.test.ts`

- [ ] **Step 1: 写表单转换的失败测试**

Create `playground/src/core/mcp.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import { emptyDraft, newServer, parseHeaders } from "./mcp.ts";

const draft = (over = {}) => ({ ...emptyDraft, name: "web", url: " https://example.com/mcp ", ...over });

describe("parseHeaders", () => {
  it("reads one `Name: value` per line and skips blank lines", () => {
    expect(parseHeaders("Authorization: Bearer a:b\n\n  X-Team : core  \n")).toEqual({ Authorization: "Bearer a:b", "X-Team": "core" });
  });

  it("refuses a line without a name or a colon, without repeating it", () => {
    for (const text of ["no colon", ": value"]) expect(() => parseHeaders(text)).toThrow("请求头");
    expect(() => parseHeaders("secret-without-colon")).not.toThrow(/secret/);
  });
});

describe("newServer", () => {
  it("trims, and leaves out what was not filled in", () => {
    expect(newServer(draft())).toEqual({ name: "web", url: "https://example.com/mcp" });
  });

  it("carries the headers", () => {
    expect(newServer(draft({ headers: "Authorization: Bearer t" }))).toEqual({ name: "web", url: "https://example.com/mcp", headers: { Authorization: "Bearer t" } });
  });

  it("asks for OAuth with defaults, or with the settings that were filled in", () => {
    expect(newServer(draft({ oauth: true })).oauth).toBe(true);
    expect(newServer(draft({ oauth: true, scope: "read", clientId: "id", clientSecret: "s" })).oauth).toEqual({ scope: "read", client_id: "id", client_secret: "s" });
  });

  it("ignores the OAuth settings while OAuth is off", () => {
    expect(newServer(draft({ oauth: false, scope: "read" })).oauth).toBeUndefined();
  });

  it("refuses a name the engine would", () => {
    for (const name of ["", "Web", "my web", "-x"]) expect(() => newServer(draft({ name }))).toThrow("名称");
  });
});
```

Expected: 失败，`./mcp.ts` 不存在。

- [ ] **Step 2: 跑测试，确认是红的**

```bash
pnpm vitest run src/core/mcp.test.ts
```

Expected: `Failed to resolve import "./mcp.ts"`。

- [ ] **Step 3: 类型与转换函数**

Modify `playground/src/core/types.ts`，在 `McpServer` 那行之后加：

```ts
/** What the engine needs to add a personal MCP server. */
export type NewMcpServer = {
  name: string;
  url: string;
  headers?: Record<string, string>;
  oauth?: true | { scope?: string; client_id?: string; client_secret?: string };
};
```

Create `playground/src/core/mcp.ts`：

```ts
import type { NewMcpServer } from "./types.ts";

// shortcut: the same rule as the engine's, only to answer before a round trip; the engine decides.
const NAME = /^[a-z0-9][a-z0-9_-]*$/;

export type McpDraft = { name: string; url: string; headers: string; oauth: boolean; scope: string; clientId: string; clientSecret: string };

export const emptyDraft: McpDraft = { name: "", url: "", headers: "", oauth: false, scope: "", clientId: "", clientSecret: "" };

/** One `Name: value` per line. A bad line is not quoted back: it may hold a secret. */
export function parseHeaders(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const at = line.indexOf(":");
    const name = line.slice(0, at).trim();
    if (at < 0 || !name) throw new Error("请求头每行写成「名称: 值」。");
    headers[name] = line.slice(at + 1).trim();
  }
  return headers;
}

export function newServer(draft: McpDraft): NewMcpServer {
  const name = draft.name.trim();
  if (!NAME.test(name)) throw new Error("名称只能用小写字母、数字、_ 和 -，并以字母或数字开头。");
  const headers = parseHeaders(draft.headers);
  const settings = Object.fromEntries(
    Object.entries({ scope: draft.scope, client_id: draft.clientId, client_secret: draft.clientSecret })
      .map(([key, value]) => [key, value.trim()])
      .filter(([, value]) => value),
  );
  return {
    name,
    url: draft.url.trim(),
    ...(Object.keys(headers).length ? { headers } : {}),
    ...(draft.oauth ? { oauth: Object.keys(settings).length ? settings : (true as const) } : {}),
  };
}
```

- [ ] **Step 4: 跑测试，确认变绿**

```bash
pnpm vitest run src/core/mcp.test.ts
```

Expected: 全部通过。

- [ ] **Step 5: 写 `Api` 与 `Chat` 的失败测试**

Modify `playground/src/core/api.test.ts`，在 `drives MCP authorization` 之后加：

```ts
  it("adds and removes a personal MCP server", async () => {
    const { api, calls } = fakeFetch((call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : json({ name: "my web" }, 201)));
    await api.mcpAdd({ name: "my-web", url: "https://example.com/mcp", oauth: true });
    await api.mcpRemove("my web");
    expect(calls.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/mcp"],
      ["DELETE", "/mcp/my%20web"],
    ]);
    expect(JSON.parse(calls[0].body!)).toEqual({ name: "my-web", url: "https://example.com/mcp", oauth: true });
  });
```

Modify `playground/src/core/chat.test.ts`：`fakeApi` 的 `base` 里 `mcpCancel` 之后加两行：

```ts
    mcpAdd: vi.fn(async (_server: NewMcpServer) => {}),
    mcpRemove: vi.fn(async (_name: string) => {}),
```

import 行改为：

```ts
import type { History, McpServer, NewMcpServer, SessionInfo, WireEvent } from "./types.ts";
```

在 `describe("Chat MCP authorization", ...)` 之后加：

```ts
describe("Chat MCP management", () => {
  const web = { name: "web", url: "https://example.com/mcp" };

  it("adds a server and shows the new list", async () => {
    const lists: McpServer[][] = [[], [{ name: "web", personal: true, oauth: false, status: "idle" }]];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api);
    await chat.refreshMcp();
    expect(await chat.addMcp(web)).toBe(true);
    expect(api.mcpAdd).toHaveBeenCalledWith(web);
    expect(chat.getState().mcp.map((m) => m.name)).toEqual(["web"]);
  });

  it("reports why a server was refused and says it was not added", async () => {
    const api = fakeApi({ mcpAdd: vi.fn(async () => { throw new HttpError(409, "a server of that name exists already"); }) });
    const chat = chatOf(api);
    expect(await chat.addMcp(web)).toBe(false);
    expect(chat.getState().error).toBe("a server of that name exists already");
    expect(api.mcpList).not.toHaveBeenCalled();
  });

  it("removes a server and shows the new list", async () => {
    const lists: McpServer[][] = [[{ name: "web", personal: true, oauth: false, status: "idle" }], []];
    const api = fakeApi({ mcpList: vi.fn(async () => lists.shift() ?? []) });
    const chat = chatOf(api);
    await chat.refreshMcp();
    await chat.removeMcp("web");
    expect(api.mcpRemove).toHaveBeenCalledWith("web");
    expect(chat.getState().mcp).toEqual([]);
  });

  it("reports a failed removal", async () => {
    const api = fakeApi({ mcpRemove: vi.fn(async () => { throw new HttpError(404, "no such personal server"); }) });
    const chat = chatOf(api);
    await chat.removeMcp("web");
    expect(chat.getState().error).toBe("no such personal server");
  });
});
```

Expected: 新增的 5 个用例失败（`api.mcpAdd is not a function`、`chat.addMcp is not a function`），类型检查也报错。

- [ ] **Step 6: 跑测试，确认是红的**

```bash
pnpm vitest run src/core/api.test.ts src/core/chat.test.ts
```

Expected: 上述用例失败，其余通过。

- [ ] **Step 7: 实现 `Api` 与 `Chat`**

Modify `playground/src/core/api.ts`：import 行加 `NewMcpServer`：

```ts
import type { History, McpServer, NewMcpServer, OutgoingAttachment, SessionPage, WireEvent } from "./types.ts";
```

在 `mcpCancel` 之后加：

```ts
  async mcpAdd(server: NewMcpServer): Promise<void> {
    await this.request("/mcp", { method: "POST", body: server });
  }

  async mcpRemove(name: string): Promise<void> {
    await this.request(`/mcp/${encodeURIComponent(name)}`, { method: "DELETE" });
  }
```

Modify `playground/src/core/chat.ts`：import 行加 `NewMcpServer`；`ApiLike` 的 `"mcpCancel"` 之后加 `| "mcpAdd"` 和 `| "mcpRemove"`：

```ts
import type { History, McpServer, NewMcpServer, OutgoingAttachment, SessionInfo, WireEvent } from "./types.ts";
```

```ts
  | "mcpCancel"
  | "mcpAdd"
  | "mcpRemove"
>;
```

在 `cancelAuth` 之后（类的最后）加：

```ts
  /** True when the engine took the server; otherwise the reason is in `error`. */
  async addMcp(server: NewMcpServer): Promise<boolean> {
    try {
      await this.api.mcpAdd(server);
    } catch (err) {
      this.fail(err);
      return false;
    }
    await this.refreshMcp();
    return true;
  }

  async removeMcp(name: string): Promise<void> {
    try {
      await this.api.mcpRemove(name);
    } catch (err) {
      this.fail(err);
    }
    await this.refreshMcp();
  }
```

- [ ] **Step 8: 跑测试和类型检查**

```bash
pnpm typecheck
pnpm vitest run src/core/mcp.test.ts src/core/api.test.ts src/core/chat.test.ts
```

Expected: 都通过。（`McpPanel` 还没改，`tsc` 不会因它报错，因为新增的是可选能力，`App.tsx` 还没传新 props。）

---

## Task 4: 界面：添加按钮、表单、删除按钮

**Files:**

- Create: `playground/src/components/McpForm.tsx`
- Modify: `playground/src/components/McpPanel.tsx`（整文件替换）
- Modify: `playground/src/App.tsx:83-90`
- Modify: `playground/src/styles.css`（`.paste` 规则之后）

**Interfaces:**

- Consumes: `Chat.addMcp`、`Chat.removeMcp`、`newServer`、`emptyDraft`、`McpDraft`（Task 3）
- Produces: `McpPanel` 新增 props `onAdd: (server: NewMcpServer) => Promise<boolean>`、`onRemove: (name: string) => void`

**Checks:**

- `pnpm typecheck`
- `pnpm build`
- 浏览器验证（下面 Step 5）。这个任务的行为是真实渲染、表单交互和前后端联调，单元测试证明不了，所以用 Playwright 工具验证；`newServer` 的转换逻辑已在 Task 3 单测里覆盖。

- [ ] **Step 1: 表单组件**

Create `playground/src/components/McpForm.tsx`：

```tsx
import { useState } from "react";
import { emptyDraft, newServer, type McpDraft } from "../core/mcp.ts";
import type { NewMcpServer } from "../core/types.ts";

/** Asks for a personal MCP server. A refusal from the engine shows in the page's banner and leaves what was typed. */
export function McpForm({ onSubmit, onCancel }: { onSubmit: (server: NewMcpServer) => Promise<boolean>; onCancel: () => void }) {
  const [draft, setDraft] = useState<McpDraft>(emptyDraft);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (patch: Partial<McpDraft>) => setDraft({ ...draft, ...patch });

  const submit = async () => {
    let server: NewMcpServer;
    try {
      server = newServer(draft);
    } catch (err) {
      setError((err as Error).message);
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await onSubmit(server);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="mcp-form"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <input aria-label="名称" placeholder="名称，如 my-web" value={draft.name} onChange={(e) => set({ name: e.target.value })} />
      <input aria-label="URL" placeholder="https://…/mcp" value={draft.url} onChange={(e) => set({ url: e.target.value })} />
      <textarea
        aria-label="请求头"
        rows={2}
        placeholder={"请求头（可选），每行一个：\nAuthorization: Bearer …"}
        value={draft.headers}
        onChange={(e) => set({ headers: e.target.value })}
      />
      <label className="row">
        <input type="checkbox" checked={draft.oauth} onChange={(e) => set({ oauth: e.target.checked })} />
        需要 OAuth 授权
      </label>
      {draft.oauth && (
        <details>
          <summary>高级（可选）</summary>
          <input aria-label="scope" placeholder="scope" value={draft.scope} onChange={(e) => set({ scope: e.target.value })} />
          <input aria-label="client_id" placeholder="client_id" value={draft.clientId} onChange={(e) => set({ clientId: e.target.value })} />
          <input aria-label="client_secret" type="password" placeholder="client_secret" value={draft.clientSecret} onChange={(e) => set({ clientSecret: e.target.value })} />
        </details>
      )}
      {error && <small role="alert">{error}</small>}
      <div className="row">
        <button type="submit" className="primary" disabled={busy || !draft.name || !draft.url}>
          添加
        </button>
        <button type="button" onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  );
}
```

- [ ] **Step 2: 面板**

Replace `playground/src/components/McpPanel.tsx` 的全部内容：

```tsx
import { useState } from "react";
import type { McpServer, NewMcpServer } from "../core/types.ts";
import { McpForm } from "./McpForm.tsx";

const LABEL: Record<McpServer["status"], string> = { connected: "已连接", idle: "未连接", needs_auth: "需授权", failed: "失败" };

export function McpPanel({
  servers,
  authorizing,
  onAuthorize,
  onComplete,
  onCancel,
  onAdd,
  onRemove,
}: {
  servers: McpServer[];
  authorizing: string[];
  onAuthorize: (name: string) => void;
  onComplete: (name: string, callbackUrl: string) => void;
  onCancel: (name: string) => void;
  onAdd: (server: NewMcpServer) => Promise<boolean>;
  onRemove: (name: string) => void;
}) {
  const [pasted, setPasted] = useState<Record<string, string>>({});
  const [adding, setAdding] = useState(false);

  return (
    <>
      {servers.length ? (
        <ul className="mcp">
          {servers.map((s) => (
            <li key={s.name} className={s.status}>
              <div className="row">
                <i className="dot" aria-hidden />
                <strong>{s.name}</strong>
                <small className="muted">{s.personal ? "个人" : "全局"}</small>
                <span className="grow" />
                <small>{LABEL[s.status]}</small>
                {s.personal && (
                  <button type="button" aria-label={`删除 ${s.name}`} onClick={() => onRemove(s.name)}>
                    删除
                  </button>
                )}
              </div>
              {s.oauth && s.status === "needs_auth" && !authorizing.includes(s.name) && (
                <button type="button" onClick={() => onAuthorize(s.name)}>
                  授权
                </button>
              )}
              {authorizing.includes(s.name) && (
                <form
                  className="paste"
                  onSubmit={(e) => {
                    e.preventDefault();
                    onComplete(s.name, pasted[s.name] ?? "");
                  }}
                >
                  <small className="muted">在新窗口里同意授权，页面会自动更新。回不来时，把浏览器最后的地址贴在这里：</small>
                  <input value={pasted[s.name] ?? ""} onChange={(e) => setPasted({ ...pasted, [s.name]: e.target.value })} placeholder="http://…/oauth/callback?code=…" />
                  <div className="row">
                    <button type="submit" disabled={!pasted[s.name]}>
                      完成
                    </button>
                    <button type="button" onClick={() => onCancel(s.name)}>
                      取消
                    </button>
                  </div>
                </form>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">没有可用的 MCP 服务。</p>
      )}
      {adding ? (
        <McpForm
          onSubmit={async (server) => {
            const added = await onAdd(server);
            if (added) setAdding(false);
            return added;
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        <button type="button" onClick={() => setAdding(true)}>
          添加 MCP
        </button>
      )}
    </>
  );
}
```

- [ ] **Step 3: 接到 `App`，加样式**

Modify `playground/src/App.tsx`。`remove` 之后加：

```tsx
  const removeMcp = (name: string) => {
    if (window.confirm(`删除 MCP 服务「${name}」？它的授权也会一起删除。`)) void chat.removeMcp(name);
  };
```

`<McpPanel ... />` 里 `onCancel` 之后加两个 props：

```tsx
          onCancel={(name) => void chat.cancelAuth(name)}
          onAdd={(server) => chat.addMcp(server)}
          onRemove={removeMcp}
        />
```

Modify `playground/src/styles.css`，在 `.paste { ... }` 规则之后加：

```css
.mcp-form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
}

.mcp-form textarea {
  font: inherit;
  resize: vertical;
}

.mcp-form [role="alert"] {
  color: var(--danger);
}
```

- [ ] **Step 4: 类型检查与构建**

```bash
pnpm typecheck
pnpm build
pnpm test
```

Expected: 三条都通过。

- [ ] **Step 5: 浏览器验证**

先起演示后端和页面（两个后台进程）：

```bash
uv run python tests/playground_demo.py --port 8000
pnpm dev   # 在 playground/ 里，默认 http://localhost:5173
```

用 Playwright 工具（headless）依次做并断言（演示后端开了 `allow_private_urls=True`，所以 `http://127.0.0.1:9/mcp` 能通过地址检查）：

1. 打开 `http://localhost:5173`，用户是 `alice`。断言侧栏 MCP 区有按钮「添加 MCP」，且已有的全局服务（演示里的 `demo` 等）行上**没有**「删除」按钮。
2. 点「添加 MCP」，断言出现名称、URL、请求头、OAuth 复选框，「添加」按钮禁用。填名称 `Bad Name`、URL `http://127.0.0.1:9/mcp`，点「添加」，断言表单里出现含「名称」的 `role=alert` 提示，且没有发出 `POST /mcp`。
3. 改名称为 `my-web`，请求头填 `X-Team: core`，点「添加」。断言网络里有一个 `POST /mcp` 返回 201，响应体不含 `X-Team`；表单收起，列表里出现 `my-web`、标签「个人」、状态「未连接」和「删除」按钮。
4. 再点「添加 MCP」，用同样的名称 `my-web` 添加。断言页面出现红色 banner「a server of that name exists already」，表单仍在、输入保留。点取消。
5. 切换用户为 `bob`，断言列表里没有 `my-web`；切回 `alice`，`my-web` 还在。
6. 勾选「需要 OAuth 授权」，断言出现「高级（可选）」折叠区；添加 `oauth-web`（URL 同上），断言其状态为「需授权」且有「授权」按钮。
7. 点 `my-web` 的「删除」，接受确认框。断言发出 `DELETE /mcp/my-web` 返回 204，列表里不再有 `my-web`。刷新页面后仍不在。
8. 检查控制台没有未捕获的错误。

Expected: 上面每条断言都成立。完成后停掉两个后台进程。

---

## Task 5: 文档与收尾

**Files:**

- Modify: `.scratch/langgraph-engine/TODO.md:9`
- Modify: `.scratch/langgraph-engine/plans/10-playground.md`（不改；仅确认它描述的“只消费现有接口”仍是当时的事实，不追改历史计划）

**Checks:**

- `uv run pytest -q`（全量，约 2 分钟）
- 在 `playground/` 里：`pnpm typecheck`、`pnpm test`、`pnpm build`

- [ ] **Step 1: 更新 TODO**

把 `.scratch/langgraph-engine/TODO.md` 第 9 行

```
- Skill 与 MCP 的上传管理接口
```

改为

```
- Skill 的上传管理接口；全局 MCP 的管理接口（个人 MCP 的添加与删除已做，见 plans/14）；个人 MCP 的编辑（现在要先删再加）
```

Expected: 文件只改这一行。

- [ ] **Step 2: 跑全量后端测试**

```bash
uv run pytest -q
```

Expected: 全部通过（含 `tests/test_workspace.py` 等不属于本计划的既有测试；若有与本计划无关的失败，先确认它在 `git stash` 掉本计划改动后是否同样失败，再决定是否汇报）。

- [ ] **Step 3: 跑全量前端检查**

```bash
pnpm typecheck
pnpm test
pnpm build
```

Expected: 全部通过。

- [ ] **Step 4: 自查术语与文档**

```bash
rg -n "MCP Server" CONTEXT.md
```

Expected: **MCP Server** 条目包含“用户可自行添加、删除自己的个人 MCP Server，不能改全局的；个人 MCP Server 不得与现有的全局或个人 MCP Server 同名”。不需要新增 ADR：这些决定都容易回退。
