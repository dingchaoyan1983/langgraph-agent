"""A scripted backend for the playground: the real engine and HTTP app, with a model that does what the message says.

    uv run python tests/playground_demo.py [--port 8000]

No model key is needed. Type one of these in the playground:
    tools     calls a built-in tool, a Skill, an MCP tool and a tool that does not exist, all at once
    subagent  delegates a task; the Subagent calls a built-in tool and an MCP tool
    form      asks a question the page has to answer
    whoami    calls the tool of the OAuth MCP server `demo` (after you have authorized it)
    knowledge searches the knowledge base for the message (upload a document in the page first; the demo embeds by counting the words apple, banana and cat)
    slow      takes 30 seconds, so there is time to press Stop
    weather   is outside the demo's topics: it is blocked (the page shows the 已拦截 badge); so is 天气
anything else is echoed, with a note on the files that came along. The MCP server `demo` needs authorization.
"""

import argparse
import asyncio
import itertools
import json
import tempfile
from pathlib import Path

import uvicorn
from langchain_core.messages import HumanMessage, ToolMessage

from fakes import FakeModel, KeywordEmbedding, ai, calls, is_subagent
from lgagent.engine import Engine
from lgagent.server import create_app
from mcp_helpers import stdio_connection
from oauth_helpers import run_oauth_server

FORM = {
    "fields": [
        {"key": "city", "type": "string", "label": "City", "options": [{"value": "Paris"}, {"value": "Rome"}], "custom": True},
        {"key": "guests", "type": "integer", "label": "Guests", "options": [], "custom": False},
        {"key": "vegan", "type": "boolean", "label": "Vegan?", "options": [], "custom": False},
        {"key": "days", "type": "multiselect", "label": "Days", "options": [{"value": "Sat"}, {"value": "Sun"}], "custom": False},
    ]
}


def last_text(messages) -> str:
    return next((m.text for m in reversed(messages) if isinstance(m, HumanMessage)), "").lower()


def make_model() -> FakeModel:
    ids = itertools.count(1)  # call ids are unique within a Session, as a real model's are

    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            tail = []
            for m in reversed(messages):
                if not isinstance(m, ToolMessage):
                    break
                tail.append(f"{m.name} -> {m.content[:60]}")
            return ai(("Subagent: " if is_subagent(messages) else "The tools returned: ") + "; ".join(reversed(tail)))
        n = next(ids)
        if is_subagent(messages):
            return calls((f"s{n}", "list_dir", {}), (f"s{n}b", "my_web_echo", {"text": "from the subagent"}))
        text = last_text(messages)
        if "knowledge" in text:
            return calls((f"k{n}", "KnowledgeSearch", {"query": text}))
        if "tools" in text:
            return calls(
                (f"c{n}", "list_dir", {}),
                (f"c{n}b", "Skill", {"name": "antd"}),
                (f"c{n}c", "my_web_echo", {"text": "hello"}),
                (f"c{n}d", "made_up_tool", {}),
            )
        if "subagent" in text:
            return calls((f"t{n}", "Task", {"description": "list workspace files", "prompt": "List the workspace files and say hello through my_web."}))
        if "form" in text:
            return calls((f"f{n}", "AskForm", FORM))
        if "whoami" in text:
            return calls((f"w{n}", "demo_whoami", {}))
        if "slow" in text:
            return ai("That took a while.")
        blocks = [b for m in messages if isinstance(m, HumanMessage) and isinstance(m.content, list) for b in m.content]
        return ai(f"You said: {text!r}." + (f" {len(blocks)} content blocks came with it." if blocks else ""))

    class DemoModel(FakeModel):
        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            if "slow" in last_text(messages) and not is_subagent(messages) and not isinstance(messages[-1], ToolMessage):
                await asyncio.sleep(30)
            return self._generate(messages, stop, run_manager, **kwargs)

    return DemoModel(respond=respond)


def make_guard() -> FakeModel:
    """Judges by keyword: a message that mentions the weather is outside the demo's topics."""

    def respond(messages):
        asked = "".join(b["text"] for b in messages[1].content if b["type"] == "text").split("<message>")[-1].lower()
        return ai(json.dumps({"allowed": not any(word in asked for word in ("weather", "天气")), "reason": "the weather is not a demo topic"}))

    return FakeModel(respond=respond)


def make_root(folder: Path, oauth_url: str | None = None) -> Path:
    """Skills and MCP servers for everybody: a Skill, a stdio MCP server, and (given its address) one that needs OAuth."""
    skill = folder / "global" / "skills" / "antd"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: antd\ndescription: Notes about the Ant Design library.\n---\nUse Ant Design components.", encoding="utf-8")
    servers = {"my_web": stdio_connection("my_web")}
    if oauth_url:
        servers["demo"] = {"transport": "streamable_http", "url": oauth_url, "oauth": True}
    (folder / "global" / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    return folder


async def serve(port: int) -> None:
    with tempfile.TemporaryDirectory() as tmp, run_oauth_server() as oauth_url:
        root = make_root(Path(tmp) / "agent-data", oauth_url)
        (root / "global" / "topics.md").write_text("Anything except the weather.", encoding="utf-8")
        redirect = f"http://127.0.0.1:{port}/oauth/callback"
        def engine_factory():
            return Engine.open(str(Path(tmp) / "demo.db"), make_model(), guard_model=make_guard(), embed_model=KeywordEmbedding(delay=3), root=root, allow_private_urls=True, oauth_redirect_uri=redirect)

        config = uvicorn.Config(create_app(engine_factory), host="127.0.0.1", port=port, log_level="warning")
        print(f"demo engine on http://127.0.0.1:{port}  (point the playground at it: LGAGENT_URL=http://127.0.0.1:{port})", flush=True)
        await uvicorn.Server(config).serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    asyncio.run(serve(parser.parse_args().port))
