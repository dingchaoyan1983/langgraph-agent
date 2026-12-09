import asyncio

from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from lgagent.tools import TOOLS, Toolset, call_tool


def make(name, result=None, error=None):
    def run():
        if error:
            raise error
        return result

    return StructuredTool.from_function(func=run, name=name, description="test tool")


async def call(toolset, name, args=None) -> ToolMessage:
    return await call_tool(toolset, {"id": "c1", "name": name, "args": args or {}})


async def test_a_plain_tool_result_becomes_text(builtin_add):
    message = await call(Toolset([builtin_add]), "add", {"a": 2, "b": 3})
    assert (message.content, message.status, message.tool_call_id, message.name) == ("5", "success", "c1", "add")


async def test_text_blocks_are_joined_and_other_blocks_become_a_placeholder():
    blocks = [{"type": "text", "text": "one"}, {"type": "image", "data": "xx"}, {"type": "text", "text": "two"}]
    message = await call(Toolset([make("m", blocks)]), "m")
    assert message.content == "one\n[image omitted]\ntwo"


async def test_an_unknown_tool_is_an_error_result():
    message = await call(Toolset(TOOLS), "nope")
    assert (message.content, message.status) == ("Unknown tool: nope", "error")


async def test_a_failing_tool_is_an_error_result():
    message = await call(Toolset([make("m", error=RuntimeError("boom"))]), "m")
    assert (message.content, message.status) == ("Tool failed: boom", "error")


async def test_a_tool_that_hangs_times_out_into_an_error_result():
    async def hang():
        await asyncio.sleep(5)

    tool = StructuredTool.from_function(coroutine=hang, name="hang", description="never returns")
    message = await call_tool(Toolset([tool]), {"id": "c1", "name": "hang", "args": {}}, timeout=0.2)
    assert (message.content, message.status) == ("Tool failed: TimeoutError", "error")
