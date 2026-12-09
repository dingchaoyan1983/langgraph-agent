import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from fakes import FakeModel, ai
from lgagent.compaction import SUMMARY_PROMPT, TOOL_RESULT_CHARS, is_summary, summarize, summary_message, window


def asked(reply="summary"):
    """A model that records what it is asked and answers `reply`; the second item is the list of prompts."""
    prompts = []

    def respond(messages):
        prompts.append(messages)
        return ai(reply)

    return FakeModel(respond=respond), prompts


def words(prompt):
    return "\n".join(b["text"] for b in prompt[1].content if b["type"] == "text")


def test_a_summary_is_told_from_other_messages_by_its_mark():
    assert is_summary(summary_message("S"))
    assert not is_summary(HumanMessage("S"))


def test_without_a_summary_the_window_is_everything():
    messages = [HumanMessage("a"), AIMessage("b")]
    assert window(messages) == (None, messages)


def test_the_window_is_the_last_summary_and_what_follows_it():
    first, second, after = summary_message("S1"), summary_message("S2"), HumanMessage("c")
    assert window([HumanMessage("a"), first, HumanMessage("b"), second, after]) == (second, [after])


async def test_the_summary_is_written_from_the_earlier_summary_and_the_messages_after_it():
    model, prompts = asked("  new summary \n")
    messages = [HumanMessage("old"), summary_message("S1"), HumanMessage("question"), AIMessage("answer")]
    assert await summarize(model, messages, None) == "new summary"
    assert prompts[0][0].content == SUMMARY_PROMPT
    text = words(prompts[0])
    assert "S1" in text and "[user]\nquestion" in text and "[assistant]\nanswer" in text
    assert "old" not in text


async def test_a_long_tool_result_is_cut_in_what_the_model_is_asked_to_summarize():
    model, prompts = asked()
    call = {"id": "c1", "name": "grep", "args": {"q": "x"}, "type": "tool_call"}
    messages = [HumanMessage("q"), AIMessage("", tool_calls=[call]), ToolMessage("y" * 10_000, tool_call_id="c1", name="grep")]
    await summarize(model, messages, None)
    text = words(prompts[0])
    assert '[call grep] {"q": "x"}' in text
    assert "y" * TOOL_RESULT_CHARS in text and "y" * (TOOL_RESULT_CHARS + 1) not in text


async def test_an_empty_summary_is_an_error_not_a_summary():
    model, _ = asked("  ")
    with pytest.raises(ValueError):
        await summarize(model, [HumanMessage("q")], None)
