import argparse
from contextlib import asynccontextmanager
import asyncio
import html
from typing import Any
import logging
import os
import uuid
from dataclasses import asdict
from urllib.parse import quote

import uvicorn
from fastapi.exceptions import RequestValidationError
from fastapi import FastAPI
from pydantic import BaseModel, Field, PrivateAttr, StrictBool, ValidationError, model_validator
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from .attachments import Attachment, AttachmentNotFound, InvalidAttachment
from .bedrock_knowledge import bedrock_target_from_env
from .catalog import InvalidServer, NoPersonalServer, UnknownServer
from .cli import DB_PATH, ROOT
from .documents import DocumentExists
from .engine import (
    CannotCompact,
    CompactionFailed,
    Engine,
    FormPending,
    InvalidSessionId,
    InvalidUserId,
    NoPendingForm,
    NothingToResume,
    SessionBusy,
    SessionNotFound,
    WrongUser,
)
from .forms import InvalidAnswer
from .knowledge import DocumentNotFound, InvalidDocument, KnowledgeDisabled, NotRetryable
from .mcp_config import ServerExists
from .mcp_oauth import AuthFailed
from .models import make_embed_model, make_guard_model, make_model
from .nacos_sync import make_config_sync, synced
from .sessions import InvalidCursor
from .stt import InvalidAudio, TranscriptionFailed, make_transcriber
from .ui_stream import BadMessage, encode, history, session_json, user_message


class BadRequest(Exception):
    pass


class BodyTooLarge(Exception):
    pass


class ChatBody(BaseModel):
    messages: list[dict[str, Any]] = Field(min_length=1)
    _parsed_message: tuple[str, list[Attachment]] = PrivateAttr()

    @model_validator(mode="after")
    def validate_wire_message(self):
        try:
            self._parsed_message = user_message(self.model_dump())
        except BadMessage as error:
            raise ValueError(str(error)) from error
        return self

    def parsed_message(self) -> tuple[str, list[Attachment]]:
        return self._parsed_message


class ReplyBody(BaseModel):
    answer: dict[str, Any]


class CancelBody(BaseModel):
    message: str | None = None


class McpAddBody(BaseModel):
    name: str
    url: str | None = None
    headers: dict[str, str] | None = None
    oauth: StrictBool | None = None


class CompleteBody(BaseModel):
    callback_url: str = Field(min_length=1)


_VALIDATION_ERROR_SCHEMA = {
    "type": "object",
    "properties": {
        "detail": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "loc": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
                    "msg": {"type": "string"},
                },
                "required": ["type", "loc", "msg"],
            },
        }
    },
    "required": ["detail"],
}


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
    CannotCompact: (409, None),  # its text is ours
    CompactionFailed: (502, "could not compress the conversation"),
    InvalidAnswer: (400, None),
    BadRequest: (400, None),
    BadMessage: (400, None),  # its text is ours
    BodyTooLarge: (413, "the body is too large"),
    InvalidAttachment: (400, None),  # its text is ours
    AttachmentNotFound: (404, "not found"),
    SessionNotFound: (404, "not found"),
    InvalidCursor: (400, "invalid cursor"),
    UnknownServer: (404, "no such OAuth server"),
    InvalidServer: (400, None),  # its text is ours
    ServerExists: (409, "a server of that name exists already"),
    NoPersonalServer: (404, "no such personal server"),
    AuthFailed: (400, None),  # its text is ours, never the server's
    KnowledgeDisabled: (503, "the knowledge base is not configured"),
    InvalidDocument: (400, None),  # its text is ours
    DocumentNotFound: (404, "not found"),
    DocumentExists: (409, "a document of that name is being replaced; try again"),
    NotRetryable: (409, "only a failed document can be retried"),
    InvalidAudio: (400, None),  # its text is ours
    TranscriptionFailed: (502, "could not transcribe the audio"),
}


def _error(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


def _refuse(err: Exception) -> Response:
    status, message = next(v for k, v in _REFUSALS.items() if isinstance(err, k))
    return _error(status, message or str(err))


async def _read(request: Request, limit: int) -> bytes:
    try:
        if int(request.headers.get("content-length") or 0) > limit:
            raise BodyTooLarge
    except ValueError:
        raise BadRequest("invalid Content-Length") from None
    chunks, size = [], 0
    async for chunk in request.stream():  # a body without a Content-Length is counted as it comes
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


async def _model_body(request: Request, limit: int, model: type[BaseModel], *, optional: bool = False) -> BaseModel:
    raw = await _read(request, limit)
    if optional and not raw:
        return model()
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        details = [
            {
                "type": item["type"],
                "loc": ("body", *item["loc"]),
                "msg": item["msg"],
            }
            for item in error.errors()
        ]
        raise RequestValidationError(details, body=raw) from error


async def _sse(source, message_id: str, *, empty_ok: bool = False) -> Response:
    """Streams a Run. A refusal comes before its first frame, so it ends as an ordinary error response; any other failure is the last frame.
    `empty_ok` says a Run with nothing to say is not a stream but a 204: what following a Session that has no Run is."""
    lines = encode(message_id, source, refusals=tuple(_REFUSALS), empty_ok=empty_ok)
    first = await anext(lines, None)
    if first is None:
        return Response(status_code=204)

    async def body():
        try:
            yield first
            async for line in lines:
                yield line
        finally:
            await lines.aclose()  # the client may leave at any point

    return StreamingResponse(body(), media_type="text/event-stream", headers={"x-vercel-ai-ui-message-stream": "v1", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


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


def _content_disposition(kind: str, name: str) -> str:
    return f"{kind}; filename*=UTF-8''{quote(name)}"


PREVIEW_TEXT_BYTES = 100 * 1024
SMALL_BODY = 64 * 1024  # an answer, a cancel message or a callback URL
MAX_LIMIT_DIGITS = 9


def create_app(engine_factory, transcribe=None) -> FastAPI:
    """The HTTP face of an Engine. It trusts `X-User-Id` and does no authentication: run it behind something that does. `transcribe` turns a WAV recording into text; without it there is no voice input."""
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with engine_factory() as engine:
            app.state.engine = engine
            yield

    app = FastAPI(lifespan=lifespan)

    def engine_for(request: Request) -> Engine:
        return request.app.state.engine

    def own(handler):
        """Like `_guarded`, for a route on an existing Session: one that is not the caller's is not found, whether it is somebody else's or nobody's."""

        @_guarded
        async def wrapper(request: Request, user_id: str) -> Response:
            session_id = request.path_params["session_id"]
            if not await engine_for(request).owns(session_id, user_id=user_id):
                raise SessionNotFound(session_id)
            return await handler(request, user_id)

        return wrapper

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @_guarded
    async def create_session(request: Request, user_id: str) -> Response:
        return JSONResponse({"session_id": await engine_for(request).create_session(user_id=user_id)}, status_code=201)

    @_guarded
    async def list_sessions(request: Request, user_id: str) -> Response:
        limit = request.query_params.get("limit", "20")
        if not (limit.isascii() and limit.isdecimal() and len(limit) <= MAX_LIMIT_DIGITS) or int(limit) < 1:
            raise BadRequest("limit must be a positive integer")
        cursor = request.query_params.get("cursor") or None  # `?cursor=` is the first page
        page = await engine_for(request).list_sessions(user_id=user_id, limit=int(limit), cursor=cursor)
        return JSONResponse({"sessions": [session_json(s) for s in page.sessions], "next_cursor": page.next_cursor})

    @_guarded
    async def delete_session(request: Request, user_id: str) -> Response:
        await engine_for(request).delete_session(request.path_params["session_id"], user_id=user_id)
        return Response(status_code=204)

    @own
    async def interrupt(request: Request, user_id: str) -> Response:
        await engine_for(request).interrupt(request.path_params["session_id"], user_id=user_id)
        return Response(status_code=204)

    @own
    async def compact(request: Request, user_id: str) -> Response:
        await engine_for(request).compact(request.path_params["session_id"], user_id=user_id)
        return Response(status_code=204)

    @own
    async def download(request: Request, user_id: str) -> Response:
        params = request.path_params
        stored = await engine_for(request).attachment(params["session_id"], params["attachment_id"], user_id=user_id)
        headers = {"Content-Disposition": _content_disposition("attachment", stored.name), "X-Content-Type-Options": "nosniff"}
        return Response(stored.data, media_type=stored.mime, headers=headers)

    @own
    async def preview(request: Request, user_id: str) -> Response:
        params = request.path_params
        stored = await engine_for(request).attachment(params["session_id"], params["attachment_id"], user_id=user_id)
        data = stored.data
        cut = stored.mime == "text/plain" and len(data) > PREVIEW_TEXT_BYTES
        if cut:  # dropping a character the cut may have split
            data = data[:PREVIEW_TEXT_BYTES].decode("utf-8", "ignore").encode()
        headers = {"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "X-Preview-Truncated": str(cut).lower()}
        return Response(data, media_type=stored.mime, headers=headers)

    async def run_of(request: Request, session_id: str, user_id: str, source, **options) -> Response:
        """A Run of an existing Session, streamed under the name of the user message it answers."""
        return await _sse(source, f"a-{await engine_for(request).anchor(session_id, user_id=user_id)}", **options)

    @own
    async def conversation(request: Request, user_id: str) -> Response:
        session_id = request.path_params["session_id"]
        messages = await engine_for(request).messages(session_id, user_id=user_id)
        return JSONResponse({"messages": history(messages, session_id=session_id), "interrupted": await engine_for(request).interrupted(session_id, user_id=user_id)})

    @own
    async def subagent_history(request: Request, user_id: str) -> Response:
        params = request.path_params
        messages = await engine_for(request).subagent_messages(params["session_id"], params["subagent_id"], user_id=user_id)
        return JSONResponse({"messages": history(messages, session_id=params["session_id"])})

    @_guarded
    async def send(request: Request, user_id: str) -> Response:
        engine = engine_for(request)
        body_limit = engine.max_attachments * engine.max_attachment_bytes * 4 // 3 + 64 * 1024
        body = await _model_body(request, body_limit, ChatBody)
        text, files = body.parsed_message()
        if not text.strip() and not files:
            raise BadRequest("text or attachments are required")
        user_message_id = uuid.uuid4().hex
        source = engine.send(request.path_params["session_id"], text, user_id=user_id, attachments=files, message_id=user_message_id)
        return await _sse(source, f"a-{user_message_id}")

    @own
    async def resume(request: Request, user_id: str) -> Response:
        session_id = request.path_params["session_id"]
        engine = engine_for(request)
        return await run_of(request, session_id, user_id, engine.resume(session_id, user_id=user_id))

    @own
    async def reply(request: Request, user_id: str) -> Response:
        engine = engine_for(request)
        body = await _model_body(request, SMALL_BODY, ReplyBody)
        session_id = request.path_params["session_id"]
        return await run_of(request, session_id, user_id, engine.reply(session_id, body.answer, user_id=user_id))

    @own
    async def cancel_form(request: Request, user_id: str) -> Response:
        engine = engine_for(request)
        body = await _model_body(request, SMALL_BODY, CancelBody, optional=True)
        session_id = request.path_params["session_id"]
        return await run_of(request, session_id, user_id, engine.cancel(session_id, body.message, user_id=user_id))

    @own
    async def follow(request: Request, user_id: str) -> Response:
        session_id = request.path_params["session_id"]
        return await run_of(request, session_id, user_id, engine_for(request).subscribe(session_id, user_id=user_id), empty_ok=True)

    @_guarded
    async def mcp_list(request: Request, user_id: str) -> Response:
        return JSONResponse({"servers": [asdict(s) for s in await engine_for(request).mcp_status(user_id)]})

    @_guarded
    async def mcp_add(request: Request, user_id: str) -> Response:
        body = await _model_body(request, SMALL_BODY, McpAddBody)
        added = await engine_for(request).mcp_add(user_id, body.name, url=body.url, headers=body.headers, oauth=body.oauth)
        return JSONResponse(asdict(added), status_code=201)

    @_guarded
    async def mcp_remove(request: Request, user_id: str) -> Response:
        await engine_for(request).mcp_remove(user_id, request.path_params["name"])
        return Response(status_code=204)

    @_guarded
    async def authorize(request: Request, user_id: str) -> Response:
        return JSONResponse({"url": await engine_for(request).mcp_authorize(user_id, request.path_params["name"])})

    @_guarded
    async def complete(request: Request, user_id: str) -> Response:
        body = await _model_body(request, SMALL_BODY, CompleteBody)
        await engine_for(request).mcp_complete(user_id, request.path_params["name"], body.callback_url)
        return Response(status_code=204)

    @_guarded
    async def cancel_authorization(request: Request, user_id: str) -> Response:
        await engine_for(request).mcp_cancel(user_id, request.path_params["name"])
        return Response(status_code=204)

    @_guarded
    async def knowledge_list(request: Request, user_id: str) -> Response:
        documents = await engine_for(request).knowledge_list(user_id)
        return JSONResponse({"documents": [d.as_dict() for d in documents]})

    @_guarded
    async def knowledge_put(request: Request, user_id: str) -> Response:
        engine = engine_for(request)
        if not engine.knowledge_enabled:
            raise KnowledgeDisabled  # before the body is read: a refusal that does not depend on how big it is
        data = await _read(request, engine.max_document_bytes)
        doc = await engine.knowledge_add(user_id, request.path_params["name"], data)
        return JSONResponse(doc.as_dict(), status_code=201)

    @_guarded
    async def knowledge_retry(request: Request, user_id: str) -> Response:
        doc = await engine_for(request).knowledge_retry(user_id, request.path_params["document_id"])
        return JSONResponse(doc.as_dict())

    @_guarded
    async def knowledge_delete(request: Request, user_id: str) -> Response:
        await engine_for(request).knowledge_delete(user_id, request.path_params["document_id"])
        return Response(status_code=204)

    @_guarded
    async def transcribe_audio(request: Request, user_id: str) -> Response:
        if transcribe is None:
            return _error(404, "voice input is not configured")
        audio = await _read(request, engine_for(request).max_attachment_bytes)
        return JSONResponse({"text": await transcribe(audio)})

    async def oauth_callback(request: Request) -> Response:
        # The browser comes back here with no user header; the one-time `state` in the URL says whose authorization this is.
        try:
            await engine_for(request).mcp_complete_callback(str(request.url))
        except AuthFailed as err:
            return _page(400, f"Authorization failed: {err}")
        return _page(200, "Authorization complete. You can close this page.")

    routes = [
        ("/health", health, ["GET"], None),
        ("/sessions", create_session, ["POST"], None),
        ("/sessions", list_sessions, ["GET"], None),
        ("/sessions/{session_id}", delete_session, ["DELETE"], None),
        ("/sessions/{session_id}/interrupt", interrupt, ["POST"], None),
        ("/sessions/{session_id}/compact", compact, ["POST"], None),
        ("/sessions/{session_id}/messages", conversation, ["GET"], None),
        ("/sessions/{session_id}/attachments/{attachment_id}", download, ["GET"], None),
        ("/sessions/{session_id}/attachments/{attachment_id}/preview", preview, ["GET"], None),
        ("/sessions/{session_id}/chat", send, ["POST"], ChatBody),
        ("/sessions/{session_id}/resume", resume, ["POST"], None),
        ("/sessions/{session_id}/form/reply", reply, ["POST"], ReplyBody),
        ("/sessions/{session_id}/form/cancel", cancel_form, ["POST"], CancelBody),
        ("/sessions/{session_id}/events", follow, ["GET"], None),
        ("/mcp", mcp_list, ["GET"], None),
        ("/mcp", mcp_add, ["POST"], McpAddBody),
        ("/mcp/{name}", mcp_remove, ["DELETE"], None),
        ("/mcp/{name}/authorize", authorize, ["POST"], None),
        ("/mcp/{name}/authorize", cancel_authorization, ["DELETE"], None),
        ("/mcp/{name}/authorize/complete", complete, ["POST"], CompleteBody),
        ("/knowledge/documents", knowledge_list, ["GET"], None),
        ("/knowledge/documents/{name}", knowledge_put, ["PUT"], None),
        ("/knowledge/documents/{document_id}/retry", knowledge_retry, ["POST"], None),
        ("/knowledge/documents/{document_id}", knowledge_delete, ["DELETE"], None),
        ("/transcribe", transcribe_audio, ["POST"], None),
        ("/oauth/callback", oauth_callback, ["GET"], None),
        ("/sessions/{session_id}/subagents/{subagent_id}/messages", subagent_history, ["GET"], None),
    ]
    for path, endpoint, methods, body_model in routes:
        options = {}
        openapi_extra = {}
        for segment in path.split("/"):
            if segment.startswith("{") and segment.endswith("}"):
                openapi_extra.setdefault("parameters", []).append(
                    {"name": segment[1:-1], "in": "path", "required": True, "schema": {"type": "string"}}
                )
        if path not in ("/health", "/oauth/callback"):
            openapi_extra.setdefault("parameters", []).append(
                {"name": "X-User-Id", "in": "header", "required": True, "schema": {"type": "string"}}
            )
        if path == "/sessions" and "GET" in methods:
            openapi_extra.setdefault("parameters", []).extend(
                [
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "string", "default": "20"}},
                    {"name": "cursor", "in": "query", "required": False, "schema": {"type": "string"}},
                ]
            )
        if body_model is not None:
            openapi_extra["requestBody"] = {
                "required": body_model is not CancelBody,
                "content": {"application/json": {"schema": body_model.model_json_schema()}},
            }
            options["responses"] = {
                422: {
                    "description": "Request validation error",
                    "content": {"application/json": {"schema": _VALIDATION_ERROR_SCHEMA}},
                }
            }
        if openapi_extra:
            options["openapi_extra"] = openapi_extra
        app.add_api_route(path, endpoint, methods=methods, **options)
    return app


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
    # The Nacos settings go into the environment first: the models and the transcriber read it when they are made.
    async with synced(make_config_sync(ROOT)):
        def engine_factory():
            return Engine.open(DB_PATH, make_model(), guard_model=make_guard_model(), embed_model=make_embed_model(), bedrock_kb=bedrock_target_from_env(), root=ROOT, allow_private_urls=True, oauth_redirect_uri=f"{args.public_url}/oauth/callback")

        # Open streams must not hold the shutdown: the Runs behind them go on without a subscriber anyway.
        config = uvicorn.Config(create_app(engine_factory, transcribe=make_transcriber()), host=args.host, port=args.port, timeout_graceful_shutdown=5)
        await Server(config).serve()


def run(argv: list[str]) -> None:
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(serve(parse_args(argv)))
