from lgagent.mapping import MAX_MAPPING_CHARS, SHOWN
from lgagent.tools import TOOLS, Toolset, call_tool


async def propose(**args):
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "ProposeMapping", "args": args})


async def test_a_valid_python_mapping_is_shown_not_applied():
    message = await propose(rule_type="python", content="result = input", summary="copies the input")
    assert (message.status, message.content) == ("success", SHOWN)


async def test_a_valid_jinja_mapping_is_accepted():
    message = await propose(rule_type="jinja", content='{{ input.get("a") }}', summary="reads a")
    assert message.status == "success"


async def test_a_python_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(rule_type="python", content="x = 1\ndef (:", summary="broken")
    assert message.status == "error"
    assert "Python syntax error at line 2" in message.content


async def test_a_jinja_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(rule_type="jinja", content="{{ input.get('a' }}", summary="broken")
    assert message.status == "error"
    assert "Jinja syntax error at line 1" in message.content


async def test_declarative_is_not_a_rule_type_the_tool_takes():
    message = await propose(rule_type="declarative", content="{}", summary="x")
    assert message.status == "error"
    assert "rule_type" in message.content


async def test_an_oversized_mapping_is_refused():
    message = await propose(rule_type="python", content="x" * (MAX_MAPPING_CHARS + 1), summary="big")
    assert message.status == "error"
