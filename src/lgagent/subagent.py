from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from .tools import TOOLS

SUBAGENT_PROMPT = (
    "You are a subagent. Complete the task you are given using your tools if needed. "
    "Finish with a concise final answer that contains everything the requester needs."
)


def subagent_thread(session_id: str, subagent_id: str) -> str:
    return f"{session_id}:{subagent_id}"


def build_subagent(model: BaseChatModel, checkpointer):
    bound = model.bind_tools(TOOLS)

    async def subagent(state: MessagesState):
        return {"messages": [await bound.ainvoke([SystemMessage(SUBAGENT_PROMPT), *state["messages"]])]}

    graph = StateGraph(MessagesState)
    graph.add_node("subagent", subagent)
    graph.add_node("tools", ToolNode(TOOLS))
    graph.add_edge(START, "subagent")
    graph.add_conditional_edges("subagent", tools_condition)
    graph.add_edge("tools", "subagent")
    return graph.compile(checkpointer=checkpointer)
