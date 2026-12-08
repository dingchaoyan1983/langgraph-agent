import argparse
import asyncio
import logging
import os
import sys

from langgraph.errors import GraphRecursionError

from . import events
from .catalog import McpStatus, UnknownServer
from .engine import Engine, InvalidSessionId, InvalidUserId, NothingToResume, WrongUser
from .events import MCP_NEEDS_AUTH, TASK_LIFECYCLE, TOPIC_BLOCKED
from .forms import FormField, InvalidAnswer
from .mcp_oauth import AuthFailed
from .mcp_pool import DEFAULT_REDIRECT_URI
from .models import make_guard_model, make_model
from .topics import TopicCheckFailed

DB_PATH = "sessions.db"
ROOT = os.environ.get("LG_ROOT", "agent-data")


def allow_private_urls() -> bool:
    """`LG_ALLOW_PRIVATE_URLS=1` lets personal MCP servers sit on private or shared (VPN, CGNAT) addresses and use plain http."""
    return os.environ.get("LG_ALLOW_PRIVATE_URLS") == "1"
REDIRECT_URI = os.environ.get("LG_OAUTH_REDIRECT_URI", DEFAULT_REDIRECT_URI)


def parse_value(field: FormField, raw: str):
    match field.type:
        case "integer":
            return int(raw)
        case "number":
            return float(raw)
        case "boolean":
            return raw.strip().lower() in ("y", "yes", "true", "1")
        case "multiselect":
            return [part.strip() for part in raw.split(",") if part.strip()]
        case _:
            return raw


def describe(chunk: dict) -> str:
    match chunk["event"]:
        case events.TASK_TOOL_CALL:
            detail = f"{chunk['name']} {chunk['args']}"
        case events.TASK_TOOL_RESULT:
            detail = f"{chunk['name']}: {chunk['content']}"
        case _:
            detail = chunk.get("description") or chunk.get("text") or ""
    return f"[{chunk['event']} {chunk['id']}] {detail}".rstrip()


async def ask(prompt: str) -> str:
    return await asyncio.to_thread(input, prompt)


async def prompt_form(fields: list[FormField]) -> dict | None:
    """Collect an answer from the terminal; None means the user cancelled."""
    answer = {}
    for field in fields:
        hint = f" ({'/'.join(o.value for o in field.options)})" if field.options else ""
        while True:
            raw = await ask(f"? {field.label or field.key} [{field.type}]{hint} (/cancel to abort): ")
            if raw.strip() == "/cancel":
                return None
            try:
                answer[field.key] = parse_value(field, raw)
                break
            except ValueError:
                print(f"! cannot read {raw!r} as {field.type}")
    return answer


def render(mode: str, chunk, watch: bool = False) -> None:
    if mode == "messages":
        message, meta = chunk
        if meta.get("langgraph_node") == "agent" and message.text:
            print(message.text, end="", flush=True)
    elif mode == "custom":
        if chunk["event"] == MCP_NEEDS_AUTH:
            print(f"\n! {chunk['server']} needs authorization: /auth {chunk['server']}")
        elif chunk["event"] == TOPIC_BLOCKED:
            print(f"\n{chunk['text']}")
        elif watch or chunk["event"] in TASK_LIFECYCLE:
            print(f"\n{describe(chunk)}")
    elif mode == "updates" and "agent" in chunk:
        for call in chunk["agent"]["messages"][-1].tool_calls:
            print(f"\n[tool] {call['name']} {call['args']}")


async def show(stream, watch: bool) -> None:
    try:
        async for mode, chunk in stream:
            render(mode, chunk, watch)
    except (TimeoutError, GraphRecursionError) as err:
        print(f"\n! run stopped: {type(err).__name__}")
    except TopicCheckFailed:
        print("\n! the topic check failed; send the message again")
    print()


def format_status(items: list[McpStatus]) -> str:
    if not items:
        return "no MCP servers"
    name_width = max(len(s.name) for s in items)
    status_width = max(len(s.status) for s in items)
    return "\n".join(
        f"{s.name:<{name_width}}  {s.status:<{status_width}}  {'oauth' if s.oauth else 'personal' if s.personal else ''}".rstrip()
        for s in items
    )


async def authorize(engine: Engine, user_id: str, name: str) -> None:
    try:
        url = await engine.mcp_authorize(user_id, name)
        if url is None:
            print("already authorized")
            return
        print(f"Open this address, approve, then paste the address the browser ends up on:\n{url}")
        await engine.mcp_complete(user_id, name, (await ask("callback URL: ")).strip())
        print("authorized")
    except UnknownServer:
        print(f"! no OAuth server named {name!r}")
    except AuthFailed as err:
        print(f"! AuthFailed: {err}")
    except Exception as err:  # a command must not end the session; library messages can echo URLs, so only the type
        print(f"! {type(err).__name__}")


async def topics(engine: Engine, user_id: str, text: str) -> None:
    """What the topic restriction says about one sentence; nothing is written to any Session."""
    if not text:
        print("usage: /topics <a sentence to check>")
        return
    try:
        verdict = await engine.check_topic(text, user_id=user_id)
    except TopicCheckFailed as err:
        print(f"! the topic check failed: {err}")
        return
    print("no topic restriction is configured" if verdict is None else f"{'allowed' if verdict.allowed else 'blocked'}: {verdict.reason}")


async def trace(engine: Engine, session_id: str, user_id: str, subagent_id: str) -> None:
    messages = await engine.subagent_messages(session_id, subagent_id, user_id=user_id)
    if not messages:
        print(f"! no subagent {subagent_id!r} in this session")
    for message in messages:
        print(f"{type(message).__name__}: {message.text or message.tool_calls}")


async def main(session_id: str, user_id: str) -> None:
    watch = False
    async with Engine.open(DB_PATH, make_model(), guard_model=make_guard_model(), root=ROOT, allow_private_urls=allow_private_urls(), oauth_redirect_uri=REDIRECT_URI) as engine:
        try:
            if await engine.interrupted(session_id, user_id=user_id):
                print("! The last run was interrupted. /resume continues it; sending a message abandons it.")
        except (WrongUser, InvalidUserId, InvalidSessionId) as err:
            print(f"! {type(err).__name__}: {err}")
            return
        while True:
            form = await engine.pending_form(session_id, user_id=user_id)
            if form is None:
                text = await ask("> ")
                command, _, arg = text.strip().partition(" ")
                if command in ("/exit", "/quit"):
                    return
                if command == "/watch":
                    watch = not watch
                    print(f"watch {'on' if watch else 'off'}")
                elif command == "/auth":
                    await authorize(engine, user_id, arg.strip())
                elif command == "/mcp":
                    print(format_status(await engine.mcp_status(user_id)))
                elif command == "/trace":
                    await trace(engine, session_id, user_id, arg.strip())
                elif command == "/topics":
                    await topics(engine, user_id, arg.strip())
                elif command == "/resume":
                    try:
                        await show(engine.resume(session_id, user_id=user_id), watch)
                    except NothingToResume:
                        print("! nothing to resume")
                else:
                    await show(engine.send(session_id, text, user_id=user_id), watch)
                continue
            answer = await prompt_form([FormField.model_validate(f) for f in form["fields"]])
            if answer is None:
                await show(engine.cancel(session_id, user_id=user_id), watch)
                continue
            try:
                await show(engine.reply(session_id, answer, user_id=user_id), watch)
            except InvalidAnswer as err:
                print(f"! {err}")


def parse_args(argv: list[str]) -> tuple[str, str]:
    parser = argparse.ArgumentParser(prog="lgagent")
    parser.add_argument("session", nargs="?", default="default")
    parser.add_argument("--user", default="default")
    args = parser.parse_args(argv)
    return args.session, args.user


def run() -> None:
    if sys.argv[1:2] == ["serve"]:  # shortcut: a Session cannot be named "serve" on the command line; give it another name
        from .server import run as serve

        return serve(sys.argv[2:])
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(*parse_args(sys.argv[1:])))
