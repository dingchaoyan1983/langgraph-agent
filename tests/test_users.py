import json

import pytest
from langchain_core.messages import ToolMessage

from fakes import FakeModel, ai, calls, is_subagent
from lgagent.engine import Engine
from mcp_helpers import stdio_connection


async def drain(stream):
    return [item async for item in stream]


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "sessions.db")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "agent-data"


def write_skill(root, scope, name, body, description="A skill."):
    folder = root / scope / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf-8")


def calling(tool, args):
    """A model that calls `tool` once and then repeats what came back, status included."""

    def respond(messages):
        if isinstance(messages[-1], ToolMessage):
            return ai(f"{messages[-1].status}:{messages[-1].content}")
        return calls(("c1", tool, args))

    return FakeModel(respond=respond)


async def answer(engine, user, session, text="go"):
    await drain(engine.send(session, text, user_id=user))
    return (await engine.messages(session, user_id=user))[-1].text


async def test_without_a_root_the_model_gets_only_the_built_in_tools(db):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert set(model.bound[0]) == {"AskForm", "Task", "ProposeContent", "UpdatePlan"}


async def test_users_see_the_global_skills_plus_only_their_own(db, root):
    write_skill(root, "global", "shared", "shared body")
    write_skill(root, "users/alice", "mine", "alice body")
    async with Engine.open(db, calling("Skill", {"name": "mine"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:alice body"
        assert await answer(engine, "bob", "s2") == "error:Tool failed: Unknown skill: mine. Available: shared"
        assert await answer(engine, "carol", "s3") == "error:Tool failed: Unknown skill: mine. Available: shared"


async def test_a_user_without_any_skill_gets_no_skill_tool(db, root):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert "Skill" not in model.bound[0]


async def test_a_personal_skill_overrides_a_global_one_of_the_same_name(db, root):
    write_skill(root, "global", "antd", "global body")
    write_skill(root, "users/alice", "antd", "alice body")
    async with Engine.open(db, calling("Skill", {"name": "antd"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:alice body"
        assert await answer(engine, "bob", "s2") == "success:global body"


async def test_skills_are_read_again_at_the_start_of_every_run(db, root):
    write_skill(root, "users/alice", "mine", "v1")
    async with Engine.open(db, calling("Skill", {"name": "mine"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:v1"
        write_skill(root, "users/alice", "mine", "v2")
        assert await answer(engine, "alice", "s1") == "success:v2"


async def test_a_skill_can_read_a_file_inside_itself_but_not_a_neighbours(db, root):
    write_skill(root, "users/alice", "mine", "body")
    (root / "users" / "alice" / "skills" / "mine" / "ref.md").write_text("reference", encoding="utf-8")
    (root / "users" / "alice" / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    async with Engine.open(db, calling("Skill", {"name": "mine", "file": "ref.md"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:reference"
    async with Engine.open(db, calling("Skill", {"name": "mine", "file": "../../secret.txt"}), root=root) as engine:
        text = await answer(engine, "alice", "s2")
        assert text.startswith("error:Tool failed: Invalid file path") and "TOPSECRET" not in text


async def test_a_subagent_can_use_the_users_skills(db, root):
    write_skill(root, "users/alice", "mine", "alice body")

    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].content}")
            return calls(("s1", "Skill", {"name": "mine"}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "sub:alice body"


def write_mcp(root, scope, servers):
    folder = root / scope
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")


def web_entry(url):
    return {"transport": "streamable_http", "url": url}


async def test_a_global_mcp_server_is_available_to_every_user(db, root):
    write_mcp(root, "global", {"g": stdio_connection("g")})
    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:g:hi"
        assert await answer(engine, "bob", "s2") == "success:g:hi"


async def test_a_personal_mcp_server_is_available_only_to_its_user(db, root, http_server):
    write_mcp(root, "users/alice", {"web": web_entry(http_server)})
    async with Engine.open(db, calling("web_echo", {"text": "hi"}), root=root, allow_private_urls=True) as engine:
        assert await answer(engine, "alice", "s1") == "success:web:hi"
        assert await answer(engine, "bob", "s2") == "error:Unknown tool: web_echo"


async def test_a_personal_server_must_pass_the_url_check_by_default(db, root, http_server):
    write_mcp(root, "users/alice", {"web": web_entry(http_server)})
    async with Engine.open(db, calling("web_echo", {"text": "hi"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "error:Unknown tool: web_echo"


async def test_a_user_can_switch_a_global_server_off_for_themselves(db, root):
    write_mcp(root, "global", {"g": stdio_connection("g")})
    write_mcp(root, "users/alice", {"g": {"disabled": True}})
    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "error:Unknown tool: g_echo"
        assert await answer(engine, "bob", "s2") == "success:g:hi"


async def test_a_subagent_can_use_the_users_mcp_tools(db, root):
    write_mcp(root, "global", {"g": stdio_connection("g")})

    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].content}")
            return calls(("s1", "g_echo", {"text": "hi"}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "sub:g:hi"


async def test_closing_the_engine_closes_the_mcp_connections(db, root):
    write_mcp(root, "global", {"g": stdio_connection("g")})
    async with Engine.open(db, calling("g_echo", {"text": "hi"}), root=root) as engine:
        await answer(engine, "alice", "s1")
        pool = engine._catalog._pool
        connections = list(pool._connections.values())
        assert connections
    assert pool._connections == {} and all(c.task.done() for c in connections)


async def test_a_user_id_that_differs_only_in_case_does_not_reach_another_users_files(db, root):
    write_skill(root, "users/alice", "mine", "alice body")
    async with Engine.open(db, calling("Skill", {"name": "mine"}), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "success:alice body"
        # On a case-insensitive filesystem users/ALICE is the folder users/alice.
        assert await answer(engine, "ALICE", "s2") == "error:Unknown tool: Skill"


FILE_TOOLS = {"read_file", "write_file", "edit_file", "list_dir", "glob", "grep"}


def write_allowlist(root, names):
    (root / "global").mkdir(parents=True, exist_ok=True)
    (root / "global" / "shell.json").write_text(json.dumps({"allowlist": names}), encoding="utf-8")


async def test_with_a_root_the_model_gets_the_file_tools_and_only_an_allowed_shell(db, root):
    model = FakeModel(respond=lambda m: ai("hi"))
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s1", "hi", user_id="alice"))
    assert FILE_TOOLS <= set(model.bound[0]) and "run_shell" not in model.bound[0]
    assert (root / "users" / "alice" / "workspace").is_dir()

    write_allowlist(root, ["git"])
    async with Engine.open(db, model, root=root) as engine:
        await drain(engine.send("s2", "hi", user_id="alice"))
    assert FILE_TOOLS | {"run_shell"} <= set(model.bound[-1])


async def test_each_user_has_their_own_workspace(db, root):
    async with Engine.open(db, calling("write_file", {"path": "notes.txt", "content": "alice's"}), root=root) as engine:
        assert (await answer(engine, "alice", "s1")).startswith("success:Created notes.txt")
    async with Engine.open(db, calling("read_file", {"path": "notes.txt"}), root=root) as engine:
        assert await answer(engine, "alice", "s2") == "success:     1\talice's"
        assert await answer(engine, "bob", "s3") == "error:Tool failed: No such file: notes.txt"


async def test_a_workspace_outlives_the_session_that_wrote_it(db, root):
    async with Engine.open(db, calling("write_file", {"path": "a.txt", "content": "kept"}), root=root) as engine:
        await answer(engine, "alice", "s1")
        await engine.delete_session("s1", user_id="alice")
    assert (root / "users" / "alice" / "workspace" / "a.txt").read_text(encoding="utf-8") == "kept"


async def test_a_subagent_can_use_the_users_workspace(db, root):
    folder = root / "users" / "alice" / "workspace"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("from disk", encoding="utf-8")

    def respond(messages):
        if is_subagent(messages):
            if isinstance(messages[-1], ToolMessage):
                return ai(f"sub:{messages[-1].content}")
            return calls(("s1", "read_file", {"path": "a.txt"}))
        if isinstance(messages[-1], ToolMessage):
            return ai(messages[-1].content)
        return calls(("t1", "Task", {"description": "x", "prompt": "p"}))

    async with Engine.open(db, FakeModel(respond=respond), root=root) as engine:
        assert await answer(engine, "alice", "s1") == "sub:     1\tfrom disk"


async def test_a_user_id_that_differs_only_in_case_gets_no_workspace(db, root):
    (root / "users" / "alice" / "workspace").mkdir(parents=True)
    if not (root / "users" / "ALICE").exists():
        pytest.skip("the filesystem is case-sensitive")
    async with Engine.open(db, calling("read_file", {"path": "a.txt"}), root=root) as engine:
        # On a case-insensitive filesystem users/ALICE is the folder users/alice.
        assert await answer(engine, "ALICE", "s1") == "error:Unknown tool: read_file"
