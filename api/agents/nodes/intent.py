import json
import re
from datetime import date

from pydantic import ValidationError

from api.agents.context import emit, request_context_from_config
from api.agents.dates import resolve_time_range
from api.agents.limits import DOMAIN_DESCRIPTION, HISTORY_MESSAGES
from api.agents.mocks import mock_intent, stream_words
from api.agents.prompts import INTENT_SYSTEM, build_system
from api.agents.types import IntentOutput
from api.db import read_connection, write_transaction
from api.tools.entities import link_entities, resolve_entity_family


_CAUSAL = re.compile(
    r"\b(affect(?:ed|s)?|impact(?:ed|s)?|caus(?:e|ed|es)|because|led to|lead to|result(?:ed)? in|why|effect|"
    r"influenc(?:e|ed)|shap(?:e|ed)|drove|due to)\b", re.I,
)
_QUESTION_WORD = re.compile(r"\b(what|how|why|who|when|which)\b", re.I)


def intent_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    question = state["question"].strip()
    conversation_id = state.get("conversation_id")
    history = _load_history(context.tool_ctx.database_path, conversation_id, state.get("user_message_id"))
    hint_entities = link_entities(context.tool_ctx, question)
    hint_names = list(dict.fromkeys(entity.name for entity in hint_entities))
    payload = {"question": question, "history": history, "linked_entity_hints": hint_names}
    warning = None
    try:
        if getattr(context.client, "is_mock", False):
            output = mock_intent(question, linked_entities=hint_names, history=history, today=context.tool_ctx.today)
        else:
            output = context.client.json(
                role="fast", system=build_system(INTENT_SYSTEM), user=json.dumps(payload, ensure_ascii=False),
                schema=IntentOutput, node="agent_intent",
            )
    except Exception:
        warning = "Intent model unavailable; using deterministic routing."
        output = IntentOutput(
            standalone_question=question, assumptions=[], route="simple",
            simple_kind=_infer_simple_kind(hint_names, question), entities=hint_names,
        )

    if not isinstance(output, IntentOutput):
        try:
            output = IntentOutput.model_validate(output)
        except (ValidationError, TypeError, ValueError):
            output = IntentOutput(standalone_question=question, route="simple",
                                  simple_kind=_infer_simple_kind(hint_names, question), entities=hint_names)
            warning = "Intent output was invalid; using deterministic routing."

    if output.route == "chitchat":
        result = {
            "history": history, "standalone_question": output.standalone_question or question,
            "assumptions": output.assumptions, "route": "chitchat", "simple_kind": None,
            "entities": [], "unlinked_entities": [], "temporal": False, "date_from": None, "date_to": None,
            "requested_format": output.requested_format, "is_claim": output.is_claim,
            "needs_skeptic": False, "escalated": False,
        }
        _persist_user_summary(context.tool_ctx.database_path, state.get("user_message_id"), result["standalone_question"])
        emit(context, "meta", _meta(state, result))
        if warning:
            emit(context, "progress", {"node": "intent", "status": "completed", "detail": warning})
        return result

    linked = []
    unresolved = []
    rewritten_hints = [entity.name for entity in link_entities(context.tool_ctx, output.standalone_question)]
    for name in list(dict.fromkeys(output.entities + hint_names + rewritten_hints)):
        entity = (next((item for item in link_entities(context.tool_ctx, name, limit=1)), None)
                  or resolve_entity_family(context.tool_ctx, name))
        if entity is None:
            unresolved.append(name)
        elif entity.name not in linked:
            linked.append(entity.name)

    assumptions = list(output.assumptions)
    date_from = date_to = None
    if output.time_expression:
        start, end, note = resolve_time_range(output.time_expression, context.tool_ctx.today)
        date_from = start.isoformat() if start else None
        date_to = end.isoformat() if end else None
        if note:
            assumptions.append(note)
    route = output.route
    comparison = output.comparison or bool(re.search(r"\b(compare|comparison|versus|vs\.?)\b", question, re.I))
    temporal = output.temporal or bool(re.search(r"\b(timeline|chronolog(?:y|ical)|over time|history)\b", question, re.I))
    causal = output.causal or bool(_CAUSAL.search(question))
    clauses = re.split(r"[;?]|\band\b", output.standalone_question, flags=re.I)
    question_clauses = sum(bool(_QUESTION_WORD.search(clause)) for clause in clauses)
    spans_years = bool(date_from and date_to and int(date_to[:4]) - int(date_from[:4]) >= 1)
    if route == "simple" and (question_clauses >= 2 or spans_years or output.comparison
                              or comparison):
        route = "complex"
    simple_kind = output.simple_kind if route == "simple" else None
    if route == "simple" and simple_kind is None:
        simple_kind = _infer_simple_kind(linked, output.standalone_question)
    needs_skeptic = route == "complex" and (
        causal or output.is_claim or comparison or bool(_CAUSAL.search(output.standalone_question))
    )
    result = {
        "history": history,
        "original_question": question,
        "standalone_question": output.standalone_question or question,
        "assumptions": assumptions,
        "route": route,
        "simple_kind": simple_kind,
        "entities": linked,
        "unlinked_entities": list(dict.fromkeys(unresolved)),
        "temporal": temporal,
        "comparison": comparison,
        "causal": causal,
        "date_from": date_from,
        "date_to": date_to,
        "requested_format": output.requested_format,
        "is_claim": output.is_claim,
        "needs_skeptic": needs_skeptic,
        "escalated": state.get("escalated", False),
    }
    _persist_user_summary(context.tool_ctx.database_path, state.get("user_message_id"), result["standalone_question"])
    emit(context, "meta", _meta(state, result))
    if warning:
        emit(context, "progress", {"node": "intent", "status": "completed", "detail": warning})
    return result


def chitchat_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    question = state.get("question", "").strip()
    greeting = re.match(r"^(hi|hello|hey|thanks|thank you|what can you do)\b", question, re.I)
    if greeting:
        answer = (f"Hello! I answer questions about {DOMAIN_DESCRIPTION}. Ask about companies, policies, "
                  "relationships between them, or what happened over time.")
    else:
        answer = f"I can only answer questions about {DOMAIN_DESCRIPTION}."
    for token in stream_words(answer):
        emit(context, "token", {"text": token})
    return {"answer": answer, "answer_summary": answer, "sources": [], "gaps": [], "route": "chitchat"}


def _load_history(database_path, conversation_id, current_message_id=None) -> list[dict]:
    if not conversation_id:
        return []
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        messages = connection.execute(
            "SELECT role,content,summary,metadata FROM messages WHERE conversation_id=? AND (? IS NULL OR id != ?) "
            "ORDER BY created_at DESC,rowid DESC LIMIT ?",
            (conversation_id, current_message_id, current_message_id, HISTORY_MESSAGES),
        ).fetchall()
    history = []
    for message in reversed(messages):
        entities = []
        if message["role"] == "assistant" and message["metadata"]:
            try:
                metadata = json.loads(message["metadata"])
                entities = [item["name"] for item in metadata.get("entities", []) if isinstance(item, dict)
                            and isinstance(item.get("name"), str)]
            except (TypeError, ValueError):
                entities = []
        history.append({"role": message["role"], "summary": message["summary"] or message["content"][:200],
                        "entities": entities})
    return history


def _persist_user_summary(database_path, message_id, summary):
    if not message_id:
        return
    with write_transaction(database_path) as connection:
        connection.execute("UPDATE messages SET summary=? WHERE id=? AND role='user'", (summary, message_id))


def _infer_simple_kind(entities: list[str], question: str) -> str:
    if not entities:
        return "global"
    if len(entities) == 1:
        return "entity"
    return "path" if _CAUSAL.search(question) else "relation"


def _meta(state, result):
    return {"conversation_id": state.get("conversation_id"), "user_message_id": state.get("user_message_id"),
            "original": state.get("question"), "standalone": result["standalone_question"],
            "assumptions": result["assumptions"], "route": result["route"],
            "simple_kind": result["simple_kind"], "escalated": result["escalated"],
            "date_from": result["date_from"], "date_to": result["date_to"]}