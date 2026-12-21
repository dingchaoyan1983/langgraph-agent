import asyncio

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import tools_condition

from .plan import PLAN_TOOL
from .tools import call_tool, with_kinds

SUBAGENT_PROMPT = (
    "You are a subagent. Complete the task you are given using your tools if needed. "
    "Finish with a concise final answer that contains everything the requester needs."
)


def subagent_thread(session_id: str, subagent_id: str) -> str:
    return f"{session_id}:{subagent_id}"


def build_subagent(model: BaseChatModel, checkpointer, *, tool_timeout: float):
    async def subagent(state: MessagesState, config: RunnableConfig):
        bound = model.bind_tools([t for t in config["configurable"]["toolset"].tools if t.name != PLAN_TOOL])
        reply = await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])
        return {"messages": [with_kinds(reply, config["configurable"]["toolset"], subagent=True)]}

    async def tools(state: MessagesState, config: RunnableConfig):
        toolset = config["configurable"]["toolset"]
        results = await asyncio.gather(*(call_tool(toolset, c, tool_timeout) for c in state["messages"][-1].tool_calls))
        return {"messages": list(results)}

    graph = StateGraph(MessagesState)
    graph.add_node("subagent", subagent)
    graph.add_node("tools", tools)
    graph.add_edge(START, "subagent")
    graph.add_conditional_edges("subagent", tools_condition)
    graph.add_edge("tools", "subagent")
    return graph.compile(checkpointer=checkpointer)
