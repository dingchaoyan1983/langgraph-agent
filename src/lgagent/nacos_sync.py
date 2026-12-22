"""Nacos as the source of the administrator's global configuration (the 中心配置).

The four global files under `LG_ROOT/global` are mirrored from Nacos and kept current by the server's push, so the
loaders that read them stay as they are."""

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

DEFAULT_NAMESPACE = "public"
DEFAULT_GROUP = "DEFAULT_GROUP"
CONFIG_ID = "bv_agent_config.json"
ENV_ID = "bv_agent_env.properties"
TEXT_FILES = {"bv_agent_topics.md": "topics.md", "bv_agent_refusal.md": "refusal.md"}
CONFIG_FILES = {"mcp": "mcp.json", "shell": "shell.json"}
DATA_IDS = (CONFIG_ID, *TEXT_FILES, ENV_ID)
ENV_KEYS = frozenset({
    "LG_PROVIDER", "LG_BASE_URL", "LG_MODEL", "LG_GUARD_MODEL", "LG_MODEL_TIMEOUT", "LG_REASONING_EFFORT", "LG_EMBED_MODEL",
    "LG_BEDROCK_KB_ID", "LG_BEDROCK_DATA_SOURCE_ID",
    "LG_STT_PROVIDER", "LG_STT_MODEL", "LG_STT_LANGUAGE", "LG_STT_REGION", "AWS_REGION",
})
SECRET_ENV_KEYS = frozenset({
    "DMXAPI_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
})
RETRY_SECONDS = 30
STATE_DIR = ".nacos"


@dataclass(frozen=True)
class NacosSettings:
    addr: str
    namespace: str = DEFAULT_NAMESPACE
    group: str = DEFAULT_GROUP
    username: str | None = None
    password: str | None = field(default=None, repr=False)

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
            namespace=env.get("LG_NACOS_NAMESPACE") or DEFAULT_NAMESPACE,
            group=env.get("LG_NACOS_GROUP") or DEFAULT_GROUP,
            username=username,
            password=password,
        )


class Mirror:
    """Writes what Nacos holds into `root/global`, and remembers which files are its own: only those are removed when Nacos stops having them."""

    def __init__(self, root: Path):
        self._global = root / "global"
        self._state = root / STATE_DIR / "managed.json"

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

    def _managed(self) -> set[str]:
        try:
            names = json.loads(self._state.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return set()
        return set(names) if isinstance(names, list) and all(isinstance(n, str) for n in names) else set()

    def _remember(self, managed: set[str]) -> None:
        self._state.parent.mkdir(parents=True, exist_ok=True)
        self._replace(self._state, json.dumps(sorted(managed)))

    @staticmethod
    def _replace(path: Path, text: str) -> None:
        """`write_text` would turn `\\n` into `\\r\\n` on Windows; the temporary file keeps a reader from seeing half a file."""
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(text.encode("utf-8"))
        os.replace(temporary, path)


# `(?<!-)` keeps the SDK's "Error [-401]: client not connected" from being blamed on the login.
AUTH_FAILURE = re.compile(r"(?<!-)\b40[13]\b|unauthori[sz]ed|forbidden|user not found|wrong password|access token", re.IGNORECASE)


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

    def __init__(self, root: Path, connect: Callable[[], Awaitable[ConfigStore]], retry_seconds: float = RETRY_SECONDS, environ: MutableMapping[str, str] = os.environ):
        self._mirror = Mirror(root)
        self._connect = connect
        self._retry_seconds = retry_seconds
        self._environ = environ
        self._store: ConfigStore | None = None
        self._retrying: asyncio.Task | None = None

    async def start(self) -> None:
        if not await self._try_attach(at_start=True):
            self._retrying = asyncio.create_task(self._retry())

    async def stop(self) -> None:
        if self._retrying:
            self._retrying.cancel()
            await asyncio.gather(self._retrying, return_exceptions=True)
            self._retrying = None
        if self._store:
            await self._store.close()
            self._store = None

    async def _try_attach(self, at_start: bool) -> bool:
        try:
            await self._attach(at_start)
        except Exception as err:
            logger.warning("Nacos is not usable, the local config files stay in effect: %s", describe_failure(err))
            return False
        return True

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
        elif at_start:
            apply_environment(content, self._environ)
        elif content and content.strip():
            logger.warning("%s is only read when the server starts: restart it to apply the change", ENV_ID)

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

    async def _retry(self) -> None:
        while True:
            await asyncio.sleep(self._retry_seconds)
            if await self._try_attach(at_start=False):
                return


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
    """The SDK is imported here so that it is only loaded when Nacos is on. It does not fail when the server is unreachable: the first `get` does."""
    from v2.nacos import ClientConfigBuilder, NacosConfigService

    base = root / STATE_DIR
    builder = (
        ClientConfigBuilder()
        .server_address(settings.addr)
        # Nacos 2.x does not treat the name "public" as its empty-id public namespace; 3.x takes either.
        .namespace_id("" if settings.namespace == DEFAULT_NAMESPACE else settings.namespace)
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
