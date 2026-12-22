"""Live check of the Nacos config sync against a real server, through the same path `lgagent serve` uses.

Run from the repository root, once per server (2.5.5, then 3.3.1):
    $env:LG_NACOS_ADDR='127.0.0.1:8848'; uv run --no-sync python .scratch/nacos-config/verify_live.py
Nacos 3.x may ask for a login: also set LG_NACOS_USERNAME and LG_NACOS_PASSWORD.
It only uses the group LGAGENT_VERIFY, and removes what it publishes.
"""

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from v2.nacos import ClientConfigBuilder, ConfigParam, NacosConfigService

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
