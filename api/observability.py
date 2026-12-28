from dataclasses import asdict, is_dataclass
import json
import re
from typing import Any
from uuid import uuid4


MAX_OBSERVATION_CHARS = 12_000
MAX_OBSERVATION_STRING = 3_000
_SECRET_TOKEN = re.compile(r"\b(?:sk-(?:proj-)?|ghp_|github_pat_)[A-Za-z0-9_-]{16,}\b")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:api[_ -]?key|access[_ -]?token|password|secret)\b\s*[:=]\s*)([^\s,;]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_REASONING_KEYS = {"reasoning", "chain_of_thought", "hidden_reasoning", "internal_reasoning"}
_SECRET_KEYS = {"api_key", "access_token", "password", "secret", "authorization"}


def _redact_text(value: str) -> str:
    value = _SECRET_TOKEN.sub("[REDACTED]", value)
    value = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", value)
    return _BEARER.sub("Bearer [REDACTED]", value)


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "[DEPTH LIMITED]"
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    elif is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        cleaned = {}
        for key, item in list(value.items())[:50]:
            normalized = str(key).casefold().replace("-", "_")
            if (normalized in _REASONING_KEYS or normalized in _SECRET_KEYS
                    or normalized.endswith(("_api_key", "_access_token", "_password", "_secret"))):
                continue
            cleaned[str(key)[:100]] = _clean(item, depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        items = [_clean(item, depth + 1) for item in value[:30]]
        if len(value) > 30:
            items.append("[ITEMS LIMITED]")
        return items
    if isinstance(value, str):
        cleaned = _redact_text(value)
        return cleaned if len(cleaned) <= MAX_OBSERVATION_STRING else cleaned[:MAX_OBSERVATION_STRING] + "...[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean(str(value), depth + 1)


def observation_json(value: Any, *, max_chars: int = MAX_OBSERVATION_CHARS) -> str:
    cleaned = _clean(value)
    serialized = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(serialized) <= max_chars:
        return serialized
    return json.dumps({"truncated": True, "preview": serialized[:max_chars - 80]}, ensure_ascii=False)


def trace_state(state: dict) -> dict:
    visible = {
        "question", "history", "standalone_question", "assumptions", "route", "simple_kind",
        "entities", "unlinked_entities", "date_from", "date_to", "requested_format", "is_claim",
        "needs_skeptic", "escalated", "plan", "findings", "claims", "challenges", "sources",
        "gaps", "verification", "answer", "answer_summary", "error",
    }
    return {key: value for key, value in state.items() if key in visible}


def persist_agent_traces(database_path, conversation_id: str, request_id: str, traces: list[dict]) -> None:
    if not traces:
        return
    from api.db import write_transaction

    with write_transaction(database_path) as connection:
        connection.executemany(
            "INSERT INTO agent_traces (id, conversation_id, request_id, sequence, node, status, "
            "input_json, output_json, elapsed_ms, error_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ((str(uuid4()), conversation_id, request_id, trace["sequence"], trace["node"], trace["status"],
              trace["input_json"], trace["output_json"], trace["elapsed_ms"], trace["error_code"])
             for trace in traces),
        )


def load_agent_traces(connection, request_id: str) -> list[dict]:
    rows = connection.execute(
        "SELECT sequence, node, status, input_json, output_json, elapsed_ms, error_code, created_at "
        "FROM agent_traces WHERE request_id = ? ORDER BY sequence", (request_id,),
    ).fetchall()
    traces = []
    for row in rows:
        trace = dict(row)
        for key in ("input_json", "output_json"):
            value = trace.pop(key)
            try:
                trace[key.removesuffix("_json")] = json.loads(value) if value else None
            except (TypeError, ValueError):
                trace[key.removesuffix("_json")] = None
        traces.append(trace)
    return traces
