"""Live check of the Bedrock embedding model, alone and through the knowledge base.

Needs AWS credentials. Run from the repository root:
    LG_PROVIDER=bedrock LG_EMBED_MODEL=amazon.titan-embed-text-v2:0 uv run --no-sync python .scratch/bedrock-embedding/verify_live.py
"""

import asyncio
import tempfile
from pathlib import Path

import aiosqlite

from lgagent.documents import DocumentStore
from lgagent.knowledge import Knowledge
from lgagent.models import make_embed_model

USER = "alice"
FILES = {
    "apple.txt": "苹果是一种常见的水果，红色或绿色，味道酸甜。",
    "cat.txt": "猫是一种小型哺乳动物，喜欢睡觉和抓老鼠。",
    "banana.txt": "香蕉是黄色的热带水果，含有丰富的钾。",
}


async def main():
    embed = make_embed_model()
    if embed is None:
        raise SystemExit("LG_EMBED_MODEL is not set")
    print("model:", embed.model_name)
    print("dimension:", len(await embed.aget_query_embedding("你好")))
    with tempfile.TemporaryDirectory() as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = Knowledge(store, embed, lambda user: Path(tmp) / "users" / user, max_documents=3, max_document_bytes=100_000)
            for name, text in FILES.items():
                await kb.add(USER, name, text.encode())
            async with asyncio.timeout(120):
                while any(doc.status not in ("ready", "failed") for doc in await kb.documents(USER)):
                    await asyncio.sleep(0.2)
            print("statuses:", {doc.name: (doc.status, doc.error) for doc in await kb.documents(USER)})
            found = await kb.search(USER, "苹果是什么")
            print("search:", ascii(found))
            await kb.close()
    assert found.startswith("[1] apple.txt"), "the apple document should rank first"
    print("OK")


asyncio.run(main())
