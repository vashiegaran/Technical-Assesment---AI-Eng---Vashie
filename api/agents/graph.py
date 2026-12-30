import time

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from api.agents.context import CancelledRequest, request_context_from_config
from api.agents.limits import DEADLINE_COMPLEX_S, DEADLINE_SIMPLE_S
from api.agents.nodes.intent import chitchat_node, intent_node
from api.agents.nodes.merge import merge_node
from api.agents.nodes.persist import save_node
from api.agents.nodes.planner import fan_out, planner_node
from api.agents.nodes.research import research_node
from api.agents.nodes.reviewer import reviewer_node
from api.agents.nodes.simple import simple_retrieve_node, simple_summarize_node
from api.agents.nodes.skeptic import skeptic_node
from api.agents.nodes.verify import verify_node
from api.agents.nodes.views import views_node
from api.agents.nodes.writer import writer_node
from api.agents.state import AgentState
from api.llm.usage import usage_scope
from api.observability import trace_state


def traced_node(name):
    def decorate(function):
        def wrapped(state, config: RunnableConfig | None = None):
            config = config or {}
            context = request_context_from_config(config)
            if context.is_cancelled():
                raise CancelledRequest()
            started = time.monotonic()
            input_value = trace_state(state)
            status = "completed"
            output_value = None
            error_code = None
            context.emit("progress", {"node": name, "status": "started"})
            try:
                with usage_scope(context.ledger):
                    result = function(state, config)
                output_value = result
                if name == "intent":
                    budget = DEADLINE_COMPLEX_S if result.get("route") == "complex" else DEADLINE_SIMPLE_S
                    context.deadline = min(context.deadline, time.monotonic() + budget)
                elif name == "simple_retrieve" and result.get("escalated"):
                    context.deadline = time.monotonic() + DEADLINE_COMPLEX_S
            except CancelledRequest:
                status = "cancelled"
                error_code = "CancelledRequest"
                context.emit("progress", {"node": name, "status": "skipped", "detail": "Request cancelled."})
                raise
            except Exception as error:
                status = "failed"
                error_code = type(error).__name__
                elapsed = round((time.monotonic() - started) * 1000)
                context.node_timings[name] = elapsed
                context.emit("progress", {"node": name, "status": "failed", "elapsed_ms": elapsed})
                raise
            finally:
                elapsed = round((time.monotonic() - started) * 1000)
                context.add_agent_trace(node=name, status=status, input_value=input_value,
                                        output_value=output_value, elapsed_ms=elapsed, error_code=error_code)
            elapsed = round((time.monotonic() - started) * 1000)
            context.node_timings[name] = elapsed
            context.emit("progress", {"node": name, "status": "completed", "elapsed_ms": elapsed})
            return result
        return wrapped
    return decorate


def build_graph():
    graph = StateGraph(AgentState)
    nodes = {
        "intent": intent_node,
        "chitchat": chitchat_node,
        "simple_retrieve": simple_retrieve_node,
        "simple_summarize": simple_summarize_node,
        "planner": planner_node,
        "research": research_node,
        "merge": merge_node,
        "skeptic": skeptic_node,
        "reviewer": reviewer_node,
        "writer": writer_node,
        "verify": verify_node,
        "views": views_node,
        "save": save_node,
    }
    for name, function in nodes.items():
        graph.add_node(name, traced_node(name)(function))
    graph.add_edge(START, "intent")
    graph.add_conditional_edges("intent", _route_after_intent, {
        "chitchat": "chitchat", "simple": "simple_retrieve", "complex": "planner",
    })
    graph.add_edge("chitchat", "save")
    graph.add_conditional_edges("simple_retrieve", _route_after_simple, ["planner", "simple_summarize"])
    graph.add_edge("simple_summarize", "writer")
    graph.add_conditional_edges("planner", _fanout_research)
    graph.add_edge("research", "merge")
    graph.add_edge("merge", "skeptic")
    graph.add_edge("skeptic", "reviewer")
    graph.add_conditional_edges("reviewer", _route_after_review, ["research", "writer"])
    graph.add_edge("writer", "verify")
    graph.add_edge("verify", "views")
    graph.add_edge("views", "save")
    graph.add_edge("save", END)
    return graph.compile()


def _route_after_intent(state):
    if state.get("route") == "chitchat":
        return "chitchat"
    if state.get("route") == "complex":
        return "complex"
    return "simple"


def _route_after_simple(state):
    return "planner" if state.get("escalated") else "simple_summarize"


def _route_after_review(state):
    tasks = state.get("review_followup_tasks", [])
    if not tasks:
        return "writer"
    round_number = state.get("review_round", 1)
    return [Send("research", {"task": task, "round": round_number}) for task in tasks]


def _fanout_research(state):
    sends = fan_out(state)
    return sends if sends else "writer"