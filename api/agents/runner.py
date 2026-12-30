from datetime import date
import json
import logging
import queue
import time
from threading import Event, Thread
from uuid import uuid4

from pydantic import BaseModel, Field

from api.agents.context import RequestContext
from api.agents.budget import BudgetedClient, RequestBudget
from api.agents.context import CancelledRequest
from api.agents.evidence import EvidenceStore
from api.agents.graph import build_graph
from api.agents.limits import DEADLINE_COMPLEX_S, DEADLINE_SIMPLE_S, SNIPPET_CHARS
from api.agents.nodes.persist import create_conversation_and_user_message, save_error_message
from api.agents.state import AgentState
from api.config import DATABASE_PATH
from api.db import read_connection
from api.llm.client import create_client
from api.llm.usage import UsageLedger, usage_scope
from api.observability import persist_agent_traces
from api.tools.common import ToolContext
from api.tools.models import default_models


_COMPILED_GRAPH = None
logger = logging.getLogger(__name__)


class QueryResponse(BaseModel):
    conversation_id: str
    message_id: str | None = None
    question: str
    standalone_question: str
    assumptions: list[str]
    route: str
    simple_kind: str | None = None
    escalated: bool = False
    answer: str
    answer_mode: str = "llm"
    sources: list[dict]
    plan: list[dict]
    claims: list[dict]
    challenges: list[dict]
    paths: list[dict]
    subgraph: dict
    timeline: dict | None = None
    gaps: list[str]
    verification: dict | None = None
    metrics: dict
    agent_traces: list[dict] = Field(default_factory=list)


def compiled_graph():
    global _COMPILED_GRAPH
    if _COMPILED_GRAPH is None:
        _COMPILED_GRAPH = build_graph()
    return _COMPILED_GRAPH


def run_query(app_state, request, emit, cancelled: Event | None = None) -> QueryResponse:
    started = time.monotonic()
    cancelled = cancelled or Event()
    database_path = app_state.get("database_path", DATABASE_PATH) if isinstance(app_state, dict) else getattr(app_state, "database_path", DATABASE_PATH)
    worker = app_state.get("ingestion_worker") if isinstance(app_state, dict) else getattr(app_state, "ingestion_worker", None)
    question = request.question if hasattr(request, "question") else request["question"]
    conversation_id = request.conversation_id if hasattr(request, "conversation_id") else request.get("conversation_id")
    conversation_id, user_message_id = create_conversation_and_user_message(database_path, question, conversation_id)
    settings = _load_settings(database_path)
    client, warning = create_client(settings)
    request_id = str(uuid4())
    ledger = UsageLedger(request_id=request_id, conversation_id=conversation_id)
    budget = RequestBudget(ledger)
    client = BudgetedClient(client, budget)
    models = app_state.get("ranking_models") if isinstance(app_state, dict) else getattr(app_state, "ranking_models", None)
    tool_context = ToolContext(database_path, worker, settings, date.today(), models or default_models())
    deadline_seconds = DEADLINE_SIMPLE_S
    request_context = RequestContext(
        request_id=request_id,
        conversation_id=conversation_id,
        deadline=time.monotonic() + DEADLINE_COMPLEX_S,
        cancelled=cancelled,
        emit=emit,
        tool_ctx=tool_context,
        evidence=EvidenceStore(),
        client=client,
        ledger=ledger,
        budget=budget,
    )
    if warning:
        emit("progress", {"node": "intent", "status": "started", "detail": warning})
    initial: AgentState = {"request_id": request_id, "conversation_id": conversation_id,
                           "user_message_id": user_message_id, "question": question,
                           "gap_round": 0, "review_round": 0, "findings": [], "challenges": [], "gaps": []}
    try:
        with usage_scope(ledger):
            final_state = compiled_graph().invoke(initial, {"configurable": {"request_context": request_context}})
    except CancelledRequest:
        save_error_message(database_path, conversation_id, None, "cancelled", request_id)
        raise
    except Exception:
        save_error_message(database_path, conversation_id, None, "internal", request_id)
        raise
    finally:
        try:
            with request_context.trace_lock:
                for record in ledger.records:
                    sequence = len(request_context.agent_traces)
                    request_context.agent_traces.append({
                        "sequence": sequence, "node": f"llm_{record.node}",
                        "status": "cancelled" if record.error == "stream_cancelled" else "failed" if record.error else "completed",
                        "input_json": record.input_json or "{}", "output_json": record.output_json,
                        "elapsed_ms": record.ms, "error_code": record.error,
                    })
            persist_agent_traces(database_path, conversation_id, request_id, request_context.agent_traces)
        except Exception:
            logger.exception("Could not persist agent observability traces.")
        finally:
            if client and hasattr(client, "close"):
                client.close()
    elapsed = round((time.monotonic() - started) * 1000)
    records = ledger.records
    token_inputs = sum(record.tokens_in or 0 for record in records)
    token_outputs = sum(record.tokens_out or 0 for record in records)
    costs = [record.cost_usd for record in records]
    cost = sum(costs) if costs and all(value is not None for value in costs) else None
    source_data = [_public_source(source) for source in final_state.get("sources", [])]
    response = QueryResponse(
        conversation_id=conversation_id,
        message_id=final_state.get("assistant_message_id"),
        question=question,
        standalone_question=final_state.get("standalone_question", question),
        assumptions=final_state.get("assumptions", []),
        route=final_state.get("route", "simple"),
        simple_kind=final_state.get("simple_kind"),
        escalated=final_state.get("escalated", False),
        answer=final_state.get("answer", ""),
        answer_mode=final_state.get("answer_mode", "demo" if getattr(client, "is_mock", False) else "llm"),
        sources=source_data,
        plan=[item.model_dump() if hasattr(item, "model_dump") else item for item in final_state.get("plan", [])],
        claims=[_claim_public(item, final_state.get("sources", [])) for item in final_state.get("claims", [])],
        challenges=[item.model_dump() if hasattr(item, "model_dump") else item for item in final_state.get("challenges", [])],
        paths=[path.model_dump() for finding in final_state.get("findings", []) for path in finding.paths]
             + [path.model_dump() for path in final_state.get("simple_paths", [])],
        subgraph=final_state.get("subgraph") or {"nodes": [], "edges": []},
        timeline=final_state.get("timeline"),
        gaps=final_state.get("gaps", []),
        verification=final_state["verification"].model_dump() if hasattr(final_state.get("verification"), "model_dump")
                     else final_state.get("verification"),
        metrics={"latency_ms": elapsed, "node_timings": request_context.node_timings,
                 "llm_calls": len(records), "tokens_in": token_inputs, "tokens_out": token_outputs,
                 "cost_usd": cost, "tool_calls": len(request_context.tool_calls),
                 "gap_rounds": final_state.get("gap_round", 0), "budget": budget.snapshot()},
        agent_traces=[{"sequence": trace["sequence"], "node": trace["node"], "status": trace["status"],
                   "input": json.loads(trace["input_json"]),
                   "output": json.loads(trace["output_json"]) if trace["output_json"] else None,
                   "elapsed_ms": trace["elapsed_ms"], "error_code": trace["error_code"]}
                  for trace in request_context.agent_traces],
    )
    emit("done", response.model_dump())
    return response


def _load_settings(database_path):
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        return {row["key"]: row["value"] for row in connection.execute("SELECT key,value FROM settings")}


def _public_source(source):
    return {"n": source.n, "type": source.type, "key": source.key, "title": source.title,
            "url": source.url, "publisher": source.publisher, "published_at": source.published_at,
            "snippet": source.text[:SNIPPET_CHARS], "scores": source.scores, "undated": source.undated}


def _claim_public(claim, sources):
    number_by_key = {source.key: source.n for source in sources if source.n is not None}
    return {"id": claim.id, "text": claim.text, "claim_type": claim.claim_type,
            "cites": [number_by_key[key] for key in claim.source_keys if key in number_by_key], "flag": claim.flag}