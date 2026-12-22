"""Live check against a real Bedrock managed knowledge base: add, search, isolate, update, delete, the size limit.

    AWS_REGION=us-west-2 LG_BEDROCK_KB_ID=... LG_BEDROCK_DATA_SOURCE_ID=... \
        uv run --no-sync python .scratch/bedrock-knowledge-base/verify_live.py [scan.pdf "a question about it"]
"""

import asyncio
import sys
import tempfile
import time
import uuid
from pathlib import Path

import aiosqlite

from lgagent.bedrock_knowledge import INLINE_LIMIT, BedrockKnowledge, bedrock_target_from_env
from lgagent.documents import DocumentStore


async def ready(kb, user, name, data):
    started = time.monotonic()
    doc = await kb.add(user, name, data)
    while (doc := next(d for d in await kb.documents(user) if d.id == doc.id)).status not in ("ready", "failed"):
        await asyncio.sleep(1)
    print(name, len(data), doc.status, doc.error, f"{time.monotonic() - started:.0f}s")
    return doc


async def main():
    target = bedrock_target_from_env()
    if target is None:
        raise SystemExit("LG_BEDROCK_KB_ID and LG_BEDROCK_DATA_SOURCE_ID are not set")
    alice, bob = f"verify-{uuid.uuid4().hex[:8]}", f"verify-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory() as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = BedrockKnowledge(store, target, lambda user: Path(tmp) / user, max_documents=10, max_document_bytes=INLINE_LIMIT)
            try:
                doc = await ready(kb, alice, "recipe.txt", "苹果派要用黄油。暗号是 ZEBRA-ONE。".encode())
                assert doc.status == "ready"
                found = await kb.search(alice, "苹果派的暗号是什么")
                print(found)
                assert "ZEBRA-ONE" in found
                await ready(kb, bob, "other.txt", b"bananas are yellow")
                assert "ZEBRA" not in await kb.search(bob, "ZEBRA-ONE")
                assert (await ready(kb, alice, "recipe.txt", "苹果派要用黄油。暗号是 ZEBRA-TWO。".encode())).status == "ready"
                found = await kb.search(alice, "苹果派的暗号是什么")
                assert "ZEBRA-TWO" in found and "ZEBRA-ONE" not in found
                line = "今年的苹果收成很好。".encode()  # Chinese, the text that grows the most when sent
                assert (await ready(kb, alice, "big.txt", line * (INLINE_LIMIT // len(line)))).status == "ready"
                if len(sys.argv) > 2:
                    path = Path(sys.argv[1])
                    await ready(kb, alice, path.name, path.read_bytes())
                    print(await kb.search(alice, sys.argv[2]))
            finally:
                for user in (alice, bob):
                    for doc in await kb.documents(user):
                        await kb.delete(user, doc.id)
                        print("deleted", doc.name)
                await kb.close()
    print("OK")


asyncio.run(main())
