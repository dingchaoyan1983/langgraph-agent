import json
from contextlib import asynccontextmanager

import httpx

from lgagent.engine import Engine
from lgagent.server import create_app


@asynccontextmanager
async def serving(db, model, user="alice", **engine_args):
    """An HTTP client for an app over a real Engine, and that Engine; requests carry `user` unless a test says otherwise."""
    async with Engine.open(db, model, **engine_args) as engine:
        app = create_app(engine)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-User-Id": user}) as http:
            yield http, engine


def frames(response) -> list[dict]:
    """The events of a finished SSE response."""
    return [json.loads(line.removeprefix("data:")) for line in response.text.splitlines() if line.startswith("data:")]
