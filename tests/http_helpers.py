import asyncio
import json
from contextlib import asynccontextmanager

import httpx

from lgagent.engine import Engine
from lgagent.server import create_app


@asynccontextmanager
async def serving(db, model, user="alice", transcribe=None, **engine_args):
    """An HTTP client for an app over a real Engine, and that Engine; requests carry `user` unless a test says otherwise."""
    app = create_app(lambda: Engine.open(db, model, **engine_args), transcribe=transcribe)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-User-Id": user}) as http:
            yield http, app.state.engine


def frames(response) -> list[dict]:
    """The frames of a finished stream; the closing `[DONE]` is not one."""
    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ") and "[DONE]" not in line]


def types(response) -> list[str]:
    """What the frames say, leaving out the ones that only open and close parts and steps."""
    return [f["type"] for f in frames(response) if f["type"] not in ("start-step", "finish-step", "text-start", "text-end")]


def user_message(text: str = "", *files: dict) -> dict:
    """The body of a message as `useChat` sends it: the last user message, whose parts are its text and its files ({"name", "data": base64})."""
    parts = [{"type": "text", "text": text}] if text else []
    parts += [{"type": "file", "url": f"data:{f.get('mime', 'text/plain')};base64,{f['data']}", "filename": f["name"]} for f in files]
    return {"messages": [{"id": "u1", "role": "user", "parts": parts}]}


async def indexed(http, timeout: float = 5.0) -> list[dict]:
    """The documents of the knowledge base once none of them is waiting or being indexed."""
    async with asyncio.timeout(timeout):
        while True:
            documents = (await http.get("/knowledge/documents")).json()["documents"]
            if all(d["status"] in ("ready", "failed") for d in documents):
                return documents
            await asyncio.sleep(0.01)
