from lgagent.review import MAX_CONTENT_CHARS, SHOWN
from lgagent.tools import TOOLS, Toolset, call_tool


async def propose(**args):
    return await call_tool(Toolset(TOOLS), {"id": "c1", "name": "ProposeContent", "args": args})


async def test_valid_content_is_shown_not_applied():
    message = await propose(content_type="python", content="output = input")
    assert (message.status, message.content) == ("success", SHOWN)


async def test_valid_jinja_and_json_are_accepted():
    assert (await propose(content_type="jinja", content='{{ input.get("a") }}')).status == "success"
    assert (await propose(content_type="json", content='{"a": [1, 2]}')).status == "success"


async def test_a_python_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="python", content="x = 1\ndef (:")
    assert message.status == "error"
    assert "Python syntax error at line 2" in message.content


async def test_a_jinja_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="jinja", content="{{ input.get('a' }}")
    assert message.status == "error"
    assert "Jinja syntax error at line 1" in message.content


async def test_a_json_syntax_error_is_told_to_the_model_with_its_line():
    message = await propose(content_type="json", content='{"a": }')
    assert message.status == "error"
    assert "JSON syntax error at line 1" in message.content


async def test_a_type_without_a_checker_is_passed_through_unchecked():
    message = await propose(content_type="java", content="class {")
    assert message.status == "success"


async def test_the_content_type_must_be_lowercase():
    message = await propose(content_type="Python", content="x = 1")
    assert message.status == "error"
    assert "content_type" in message.content


async def test_oversized_content_is_refused():
    message = await propose(content_type="python", content="x" * (MAX_CONTENT_CHARS + 1))
    assert message.status == "error"
