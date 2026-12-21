import asyncio
import json
import logging
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send, interrupt

from .attachments import with_attachments
from .compaction import window
from .events import (
    TASK_DELTA,
    TASK_FAILED,
    TASK_FINISHED,
    TASK_STARTED,
    TASK_TOOL_CALL,
    TASK_TOOL_RESULT,
    TOPIC_BLOCKED,
    task_event,
)
from .subagent import build_subagent, subagent_thread
from .tools import FORM, SUBAGENT, AskForm, Task, ToolKind, call_tool, kind_of_call, kind_of_result, with_kinds
from .topics import classify, load_refusal, load_topics

logger = logging.getLogger(__name__)


class State(MessagesState):
    user_id: str


AGENT_PROMPT = (
    "You are a helpful assistant. Reply in the language the user writes in.\n"
    "Use AskForm to ask the user for information only they can provide. "
    "If an answer needs typed input (e.g. a keyword), set custom=true on that field or add a separate field with no options; "
    "never tell the user to type in an option label.\n"
    "For any task with more than one step, call UpdatePlan before you start, even if it looks easy. "
    "Skip it only for a plain question you can answer directly. "
    "Write the plan in your first reply, in the same step as your first tool call, before the work starts. "
    "Update it as you work: mark each step completed as soon as it is done, and leave no step pending or in_progress when you finish. "
    "If the task changes, write a new plan; otherwise keep updating the same one.\n"
    "Use Task to delegate self-contained work to a subagent; call Task several times in one step to run subagents in parallel. "
    "A subagent cannot see this conversation, so put everything it needs in its prompt.\n"
    "In one step, either ask the user or delegate tasks, never both."
)
SEND_NODES = ["tools", "task", "ask_form"]
NODE_OF_TOOL = {"Task": "task", "AskForm": "ask_form"}


def _tool_message(call: dict, content: str, kind: ToolKind, *, error: bool = False) -> dict:
    return {
        "messages": [
            ToolMessage(
                content,
                tool_call_id=call["id"],
                name=call["name"],
                status="error" if error else "success",
                additional_kwargs={"tool_kind": kind.as_dict()},
            )
        ]
    }


def build_graph(model: BaseChatModel, checkpointer, *, guard_model: BaseChatModel, root: Path | None, max_steps: int, subagent_timeout: float, tool_timeout: float):
    subagent = build_subagent(model, checkpointer, tool_timeout=tool_timeout)

    async def guard(state: State, config: RunnableConfig):
        message = state["messages"][-1]
        # Marked either way: a message that never got this far is how `Engine.send` tells a failed check from a failed answer.
        checked = message.model_copy(update={"additional_kwargs": {**message.additional_kwargs, "checked": True}})
        topics = load_topics(root)
        if topics is not None:
            verdict = await classify(guard_model, topics, state["messages"], config["configurable"]["attachments"])
            if not verdict.allowed:
                refusal = load_refusal(root)
                logger.info("topic blocked: session=%s user=%s reason=%s", config["configurable"]["thread_id"], state["user_id"], verdict.reason)
                get_stream_writer()({"event": TOPIC_BLOCKED, "text": refusal})
                return {"messages": [checked, AIMessage(refusal, additional_kwargs={"blocked": True})]}
        return {"messages": [checked]}

    def after_guard(state: State):
        # Also asked by `Engine._drop_unchecked` after it removes the only message, when there is no last one.
        last = state["messages"][-1] if state["messages"] else None
        return END if last is not None and last.additional_kwargs.get("blocked") else "agent"

    async def agent(state: MessagesState, config: RunnableConfig):
        bound = model.bind_tools([AskForm, Task, *config["configurable"]["toolset"].tools])
        summary, recent = window(state["messages"])
        history = await with_attachments(recent, config["configurable"]["attachments"])
        system = AGENT_PROMPT if summary is None else f"{AGENT_PROMPT}\n\nSummary of the conversation so far; the messages below continue from it:\n{summary.text}"
        reply = await bound.ainvoke([SystemMessage(system), *history])
        return {"messages": [with_kinds(reply, config["configurable"]["toolset"])]}

    def route(state: MessagesState):
        calls = state["messages"][-1].tool_calls
        if not calls:
            return END
        return [Send(NODE_OF_TOOL.get(c["name"], "tools"), {"call": c}) for c in calls]

    async def tools(payload: dict, config: RunnableConfig):
        return {"messages": [await call_tool(config["configurable"]["toolset"], payload["call"], tool_timeout)]}

    async def task(payload: dict, config: RunnableConfig):
        call = payload["call"]
        write = get_stream_writer()
        try:
            spec = Task.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid task: {err}", SUBAGENT, error=True)
        write(task_event(TASK_STARTED, call["id"], description=spec.description))
        # shortcut: a task node re-run after a crash appends to the same transcript; check the thread state first if that ever matters.
        thread = subagent_thread(config["configurable"]["thread_id"], call["id"])
        result = None
        try:
            async with asyncio.timeout(subagent_timeout):
                async for mode, chunk in subagent.astream(
                    {"messages": [HumanMessage(spec.prompt)]},
                    {
                        "configurable": {"thread_id": thread, "toolset": config["configurable"]["toolset"]},
                        "recursion_limit": max_steps,
                    },
                    stream_mode=["messages", "updates"],
                ):
                    if mode == "messages":
                        message, meta = chunk
                        if meta.get("langgraph_node") == "subagent" and message.text:
                            write(task_event(TASK_DELTA, call["id"], text=message.text))
                    elif "subagent" in chunk:
                        result = chunk["subagent"]["messages"][-1]
                        for tool_call in result.tool_calls:
                            write(task_event(TASK_TOOL_CALL, call["id"], call_id=tool_call["id"], name=tool_call["name"], args=tool_call["args"], **kind_of_call(result, tool_call)))
                    elif "tools" in chunk:
                        for message in chunk["tools"]["messages"]:
                            write(task_event(TASK_TOOL_RESULT, call["id"], call_id=message.tool_call_id, name=message.name, content=message.content, status=message.status, **kind_of_result(message)))
            if result is None:
                raise RuntimeError("Subagent produced no answer")
        except Exception as err:
            logger.warning("subagent %s failed", call["id"], exc_info=err)
            write(task_event(TASK_FAILED, call["id"]))
            return _tool_message(call, f"Subagent failed: {str(err) or type(err).__name__}", SUBAGENT, error=True)
        write(task_event(TASK_FINISHED, call["id"]))
        return _tool_message(call, result.text, SUBAGENT)

    def ask_form(payload: dict):
        call = payload["call"]
        try:
            form = AskForm.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid form: {err}", FORM, error=True)
        # On resume this node re-runs from the top, so nothing before interrupt() may have side effects.
        reply = interrupt({"form_id": call["id"], "fields": [f.model_dump() for f in form.fields]})
        if "cancelled" in reply:
            return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", FORM, error=True)
        return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False), FORM)

    graph = StateGraph(State)
    graph.add_node("guard", guard)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("task", task)
    graph.add_node("ask_form", ask_form)
    graph.add_edge(START, "guard")
    graph.add_conditional_edges("guard", after_guard, ["agent", END])
    graph.add_conditional_edges("agent", route, [*SEND_NODES, END])
    for node in SEND_NODES:
        graph.add_edge(node, "agent")
    return graph.compile(checkpointer=checkpointer)
