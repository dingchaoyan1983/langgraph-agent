import json

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Send, interrupt

from .subagent import build_subagent, subagent_thread
from .tools import TOOLS, TOOLS_BY_NAME, AskForm, Task

AGENT_PROMPT = (
    "You are a helpful assistant. Reply in the language the user writes in.\n"
    "Use AskForm to ask the user for information only they can provide.\n"
    "Use Task to delegate self-contained work to a subagent; call Task several times in one step to run subagents in parallel. "
    "A subagent cannot see this conversation, so put everything it needs in its prompt.\n"
    "In one step, either ask the user or delegate tasks, never both."
)
SEND_NODES = ["tools", "task", "ask_form"]
NODE_OF_TOOL = {"Task": "task", "AskForm": "ask_form"}


def _tool_message(call: dict, content: str, *, error: bool = False) -> dict:
    return {
        "messages": [
            ToolMessage(content, tool_call_id=call["id"], name=call["name"], status="error" if error else "success")
        ]
    }


def build_graph(model: BaseChatModel, checkpointer):
    bound = model.bind_tools([AskForm, Task, *TOOLS])
    subagent = build_subagent(model, checkpointer)

    async def agent(state: MessagesState):
        return {"messages": [await bound.ainvoke([SystemMessage(AGENT_PROMPT), *state["messages"]])]}

    def route(state: MessagesState):
        calls = state["messages"][-1].tool_calls
        if not calls:
            return END
        return [Send(NODE_OF_TOOL.get(c["name"], "tools"), {"call": c}) for c in calls]

    async def tools(payload: dict):
        call = payload["call"]
        tool = TOOLS_BY_NAME.get(call["name"])
        if tool is None:
            return _tool_message(call, f"Unknown tool: {call['name']}", error=True)
        try:
            return _tool_message(call, str(await tool.ainvoke(call["args"])))
        except Exception as err:
            return _tool_message(call, f"Tool failed: {err}", error=True)

    async def task(payload: dict, config: RunnableConfig):
        call = payload["call"]
        write = get_stream_writer()
        try:
            spec = Task.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid task: {err}", error=True)
        write({"event": "task.started", "id": call["id"], "description": spec.description})
        # shortcut: a task node re-run after a crash appends to the same transcript; check the thread state first if that ever matters.
        thread = subagent_thread(config["configurable"]["thread_id"], call["id"])
        result = None
        try:
            async for mode, chunk in subagent.astream(
                {"messages": [HumanMessage(spec.prompt)]},
                {"configurable": {"thread_id": thread}},
                stream_mode=["messages", "updates"],
            ):
                if mode == "messages":
                    message, meta = chunk
                    if meta.get("langgraph_node") == "subagent" and message.text:
                        write({"event": "task.delta", "id": call["id"], "text": message.text})
                elif "subagent" in chunk:
                    result = chunk["subagent"]["messages"][-1]
                    for tool_call in result.tool_calls:
                        write({"event": "task.tool_call", "id": call["id"], "name": tool_call["name"], "args": tool_call["args"]})
                elif "tools" in chunk:
                    for message in chunk["tools"]["messages"]:
                        write({"event": "task.tool_result", "id": call["id"], "name": message.name, "content": message.content})
            if result is None:
                raise RuntimeError("Subagent produced no answer")
        except Exception as err:
            write({"event": "task.failed", "id": call["id"]})
            return _tool_message(call, f"Subagent failed: {err}", error=True)
        write({"event": "task.finished", "id": call["id"]})
        return _tool_message(call, result.text)

    def ask_form(payload: dict):
        call = payload["call"]
        try:
            form = AskForm.model_validate(call["args"])
        except ValueError as err:
            return _tool_message(call, f"Invalid form: {err}", error=True)
        # On resume this node re-runs from the top, so nothing before interrupt() may have side effects.
        reply = interrupt({"form_id": call["id"], "fields": [f.model_dump() for f in form.fields]})
        if "cancelled" in reply:
            return _tool_message(call, f"User cancelled this question: {reply['cancelled']}", error=True)
        return _tool_message(call, json.dumps(reply["answer"], ensure_ascii=False))

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("task", task)
    graph.add_node("ask_form", ask_form)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, [*SEND_NODES, END])
    for node in SEND_NODES:
        graph.add_edge(node, "agent")
    return graph.compile(checkpointer=checkpointer)
