import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
NAME_RULE = "name must match [a-z0-9][a-z0-9_-]*"


@dataclass(frozen=True)
class McpServer:
    name: str
    connection: dict
    personal: bool
    # None: no OAuth. Otherwise the optional scope, client_id and client_secret from the config ({} means defaults).
    oauth: dict | None = None

    @property
    def digest(self) -> str:
        content = {"connection": self.connection, "oauth": self.oauth}
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()

    @property
    def url(self) -> str:
        return self.connection["url"]


def _read(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("top level must be an object")
    except (OSError, ValueError) as err:
        logger.warning("mcp config %s ignored: %s", path.name, err)
        return {}
    return data


def _strings(value) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def _connection(entry, personal: bool) -> dict:
    """The langchain-mcp-adapters connection for a config entry. Messages are fixed text: an entry may hold credentials."""
    if not isinstance(entry, dict):
        raise ValueError("entry must be an object")
    transport = entry.get("transport")
    if transport == "streamable_http":
        url = entry.get("url")
        try:
            parts = urlsplit(url) if isinstance(url, str) else None
        except ValueError:  # the library's message would echo the URL
            parts = None
        if not parts or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be an http(s) URL")
        connection = {"transport": transport, "url": url}
        if "headers" in entry:
            if not _strings(entry["headers"]):
                raise ValueError("headers must map strings to strings")
            connection["headers"] = entry["headers"]
        return connection
    if transport == "stdio":
        if personal:
            raise ValueError("stdio is only allowed in the global config")
        command, args = entry.get("command"), entry.get("args", [])
        if not isinstance(command, str) or not command:
            raise ValueError("command must be a string")
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ValueError("args must be a list of strings")
        connection = {"transport": transport, "command": command, "args": args}
        if "env" in entry:
            if not _strings(entry["env"]):
                raise ValueError("env must map strings to strings")
            connection["env"] = entry["env"]
        return connection
    raise ValueError("transport must be streamable_http or stdio")


def _oauth(setting) -> dict | None:
    if setting is None or setting is False:
        return None
    if setting is True:
        return {}
    if not _strings(setting) or set(setting) - {"scope", "client_id", "client_secret"}:
        raise ValueError("oauth must be true or an object with scope, client_id and client_secret")
    if not all(setting.values()):
        raise ValueError("oauth values must not be empty")
    if "client_secret" in setting and "client_id" not in setting:
        raise ValueError("oauth client_secret needs a client_id")
    return dict(setting)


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


def load_servers(global_path: Path, personal_path: Path | None) -> list[McpServer]:
    """The servers one user may use: the global ones, with the user's own overriding or, with `disabled`, switching them off."""
    servers: dict[str, McpServer] = {}
    for name, entry in _read(global_path).items():
        _add(servers, name, entry, personal=False)
    for name, entry in _read(personal_path).items():
        if isinstance(entry, dict) and entry.get("disabled") is True:
            servers.pop(name, None)
        else:
            _add(servers, name, entry, personal=True)
    return list(servers.values())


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
    # shortcut: nothing locks the file between reading and writing, so two engine processes on one folder can lose an update; one process cannot, as no await sits between.
    # Header values are stored as plain text; encrypt them before this holds anything that matters.
    temp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise ValueError("your MCP config file cannot be written") from None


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


class RejectedUrl(Exception):
    """A personal server URL that may not be called. Its text is ours, so it is safe to log and to show."""


async def check_url(url: str, *, allow_private: bool) -> None:
    """Refuse a personal server whose URL is not https or resolves to a non-public address (the engine would call it from inside the network)."""
    if allow_private:
        return
    try:
        parts = urlsplit(url)
        port = parts.port or 443
    except ValueError:  # the library's message would echo the URL
        raise RejectedUrl("personal MCP server URL is not valid") from None
    if parts.scheme != "https" or not parts.hostname:
        raise RejectedUrl("personal MCP servers must use https")
    # shortcut: the address is checked here, not at connect time, so DNS rebinding and redirects are not covered; pin the resolved IP if that matters.
    infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    if any(not ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in infos):
        raise RejectedUrl("personal MCP servers must have a public address")
