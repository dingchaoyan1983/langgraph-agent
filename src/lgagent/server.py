import argparse
import asyncio
import html
import json
import logging
import os
from contextlib import aclosing
from dataclasses import asdict

import uvicorn
from sse_starlette import EventSourceResponse
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .catalog import UnknownServer
from .cli import DB_PATH, ROOT
from .engine import Engine, FormPending, InvalidSessionId, InvalidUserId, NoPendingForm, NothingToResume, SessionBusy, WrongUser
from .forms import InvalidAnswer
from .mcp_oauth import AuthFailed
from .models import make_model
from .wire import done, failed, message_json, to_events


class BadRequest(Exception):
    pass


# What a caller is told about a mistake of theirs; `None` means the exception's own text is safe to show.
# A WrongUser looks like a missing Session, so a stranger learns nothing about it.
_REFUSALS: dict[type[Exception], tuple[int, str | None]] = {
    InvalidUserId: (400, "invalid user id"),
    InvalidSessionId: (400, "invalid session id"),
    WrongUser: (404, "not found"),
    SessionBusy: (409, "the session is busy"),
    FormPending: (409, "a form is waiting for an answer"),
    NoPendingForm: (409, "no form is waiting for an answer"),
    NothingToResume: (409, "nothing to resume"),
    InvalidAnswer: (400, None),
    BadRequest: (400, None),
    UnknownServer: (404, "no such OAuth server"),
    AuthFailed: (400, None),  # its text is ours, never the server's
}


def _error(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


def _refuse(err: Exception) -> Response:
    status, message = next(v for k, v in _REFUSALS.items() if isinstance(err, k))
    return _error(status, message or str(err))


async def _json_body(request: Request, *, optional: bool = False) -> dict:
    # shortcut: the whole body is read with no size limit, so the gateway in front must cap it; cap it here if the server is ever exposed directly.
    raw = await request.body()
    if optional and not raw:
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # a deeply nested body overflows the parser's stack
        body = None
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    return body


async def _events(source):
    started = False
    try:
        async with aclosing(source):
            async for mode, chunk in source:
                for event in to_events(mode, chunk):
                    started = True
                    yield event
    except Exception as err:
        # A refusal can only come before the first event; it must reach _sse as an exception then, and be an ordinary failure after.
        if not started and isinstance(err, tuple(_REFUSALS)):
            raise
        yield failed(err)
        return
    yield done()


async def _sse(source) -> Response:
    """Streams a Run. A refusal ends it as an ordinary error response, because it comes before the first event; any other failure comes as the last event."""
    events = _events(source)
    first = await anext(events)

    async def frames():
        try:
            yield {"data": json.dumps(first)}
            async for event in events:
                yield {"data": json.dumps(event)}
        finally:
            await events.aclose()  # the client may leave at any point

    return EventSourceResponse(frames())


def _page(status: int, text: str) -> Response:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>lgagent</title><p>{html.escape(text)}</p>", status_code=status)


def _guarded(handler):
    """Gives `handler` the caller's user id, and turns the caller's mistakes into error responses."""

    async def wrapper(request: Request) -> Response:
        user_id = request.headers.get("x-user-id")
        if not user_id:
            return _error(401, "X-User-Id is required")
        try:
            return await handler(request, user_id)
        except tuple(_REFUSALS) as err:
            return _refuse(err)

    return wrapper


def create_app(engine: Engine) -> Starlette:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does."""

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @_guarded
    async def history(request: Request, user_id: str) -> Response:
        session_id = request.path_params["session_id"]
        messages = await engine.messages(session_id, user_id=user_id)
        return JSONResponse(
            {
                "messages": [message_json(m) for m in messages],
                "form": await engine.pending_form(session_id, user_id=user_id),
                "interrupted": await engine.interrupted(session_id, user_id=user_id),
            }
        )

    @_guarded
    async def subagent_history(request: Request, user_id: str) -> Response:
        params = request.path_params
        messages = await engine.subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
        return JSONResponse({"messages": [message_json(m) for m in messages]})

    @_guarded
    async def send(request: Request, user_id: str) -> Response:
        text = (await _json_body(request)).get("text")
        if not isinstance(text, str) or not text.strip():
            raise BadRequest("text must be a non-empty string")
        return await _sse(engine.send(request.path_params["session_id"], text, user_id=user_id))

    @_guarded
    async def resume(request: Request, user_id: str) -> Response:
        return await _sse(engine.resume(request.path_params["session_id"], user_id=user_id))

    @_guarded
    async def reply(request: Request, user_id: str) -> Response:
        answer = (await _json_body(request)).get("answer")
        if not isinstance(answer, dict):
            raise BadRequest("answer must be a JSON object")
        return await _sse(engine.reply(request.path_params["session_id"], answer, user_id=user_id))

    @_guarded
    async def cancel_form(request: Request, user_id: str) -> Response:
        message = (await _json_body(request, optional=True)).get("message")
        if message is not None and not isinstance(message, str):
            raise BadRequest("message must be a string")
        return await _sse(engine.cancel(request.path_params["session_id"], message, user_id=user_id))

    @_guarded
    async def follow(request: Request, user_id: str) -> Response:
        return await _sse(engine.subscribe(request.path_params["session_id"], user_id=user_id))

    @_guarded
    async def mcp_list(request: Request, user_id: str) -> Response:
        return JSONResponse({"servers": [asdict(s) for s in await engine.mcp_status(user_id)]})

    @_guarded
    async def authorize(request: Request, user_id: str) -> Response:
        return JSONResponse({"url": await engine.mcp_authorize(user_id, request.path_params["name"])})

    @_guarded
    async def complete(request: Request, user_id: str) -> Response:
        callback_url = (await _json_body(request)).get("callback_url")
        if not isinstance(callback_url, str) or not callback_url:
            raise BadRequest("callback_url must be a non-empty string")
        await engine.mcp_complete(user_id, request.path_params["name"], callback_url)
        return Response(status_code=204)

    @_guarded
    async def cancel_authorization(request: Request, user_id: str) -> Response:
        await engine.mcp_cancel(user_id, request.path_params["name"])
        return Response(status_code=204)

    async def oauth_callback(request: Request) -> Response:
        # The browser comes back here with no user header; the one-time `state` in the URL says whose authorization this is.
        try:
            await engine.mcp_complete_callback(str(request.url))
        except AuthFailed as err:
            return _page(400, f"Authorization failed: {err}")
        return _page(200, "Authorization complete. You can close this page.")

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/sessions/{session_id}/messages", history, methods=["GET"]),
            Route("/sessions/{session_id}/messages", send, methods=["POST"]),
            Route("/sessions/{session_id}/resume", resume, methods=["POST"]),
            Route("/sessions/{session_id}/form/reply", reply, methods=["POST"]),
            Route("/sessions/{session_id}/form/cancel", cancel_form, methods=["POST"]),
            Route("/sessions/{session_id}/events", follow, methods=["GET"]),
            Route("/mcp", mcp_list, methods=["GET"]),
            Route("/mcp/{name}/authorize", authorize, methods=["POST"]),
            Route("/mcp/{name}/authorize", cancel_authorization, methods=["DELETE"]),
            Route("/mcp/{name}/authorize/complete", complete, methods=["POST"]),
            Route("/oauth/callback", oauth_callback, methods=["GET"]),
            Route("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, methods=["GET"]),
        ]
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="lgagent serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--public-url", help="where browsers reach this server, for the OAuth redirect; default $LG_PUBLIC_URL or http://127.0.0.1:<port>")
    args = parser.parse_args(argv)
    args.public_url = (args.public_url or os.environ.get("LG_PUBLIC_URL") or f"http://127.0.0.1:{args.port}").rstrip("/")
    return args


class Server(uvicorn.Server):
    def handle_exit(self, sig, frame) -> None:
        # uvicorn's own version remembers the signal and raises it again once it is done, which ends the process
        # before the Engine has closed its connections and its database, and with a failing exit code.
        self.force_exit = self.should_exit
        self.should_exit = True


async def serve(args: argparse.Namespace) -> None:
    async with Engine.open(DB_PATH, make_model(), root=ROOT, oauth_redirect_uri=f"{args.public_url}/oauth/callback") as engine:
        # Open streams must not hold the shutdown: the Runs behind them go on without a subscriber anyway.
        config = uvicorn.Config(create_app(engine), host=args.host, port=args.port, timeout_graceful_shutdown=5)
        await Server(config).serve()


def run(argv: list[str]) -> None:
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(serve(parse_args(argv)))
