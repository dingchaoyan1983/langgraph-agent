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
