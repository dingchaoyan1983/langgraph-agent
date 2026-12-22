"""Live check of the knowledge base on LanceDB with the real embedding model: add, update, delete.

    LG_PROVIDER=bedrock LG_EMBED_MODEL=global.cohere.embed-v4:0 AWS_REGION=ap-southeast-1 uv run --no-sync python .scratch/knowledge-base/verify_live.py

Needs AWS credentials (environment or profile).
"""

import asyncio
import tempfile
from pathlib import Path

import aiosqlite

from lgagent.documents import DocumentStore
from lgagent.knowledge import Knowledge
from lgagent.models import make_embed_model

USER = "alice"
QUESTION = "订单多久发货"


async def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        async with aiosqlite.connect(":memory:") as conn:
            store = DocumentStore(conn, asyncio.Lock())
            await store.setup()
            kb = Knowledge(store, make_embed_model(), lambda user: Path(tmp) / "users" / user, max_documents=3, max_document_bytes=100_000)

            async def put(text: str) -> str:
                added = await kb.add(USER, "notes.txt", text.encode())
                while (doc := (await kb.documents(USER))[0]).status not in ("ready", "failed"):
                    await asyncio.sleep(0.2)
                assert doc.status == "ready", doc.error
                found = await kb.search(USER, QUESTION)
                print(found)
                return found

            assert "48 小时" in await put("订单在付款后 48 小时内发货。")
            updated = await put("订单在付款后 24 小时内发货。")
            assert "24 小时" in updated and "48 小时" not in updated
            [doc] = await kb.documents(USER)
            await kb.delete(USER, doc.id)
            assert await kb.search(USER, QUESTION) == "The knowledge base has no documents."
            await kb.close()
    print("OK")


asyncio.run(main())
