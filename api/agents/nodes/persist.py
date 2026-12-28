import json
from uuid import uuid4

from api.db import read_connection, write_transaction


def create_conversation_and_user_message(database_path, question: str, conversation_id: str | None = None):
    user_message_id = str(uuid4())
    if conversation_id is None:
        conversation_id = str(uuid4())
        with write_transaction(database_path) as connection:
            connection.execute("INSERT INTO conversations (id,title) VALUES (?,?)", (conversation_id, question[:60]))
            connection.execute(
                "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES (?,?,'user',?,NULL,NULL)",
                (user_message_id, conversation_id, question),
            )
    else:
        with write_transaction(database_path) as connection:
            found = connection.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if found is None:
                raise LookupError("Conversation not found.")
            connection.execute(
                "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES (?,?,'user',?,NULL,NULL)",
                (user_message_id, conversation_id, question),
            )
    return conversation_id, user_message_id


def update_user_summary(database_path, user_message_id: str, summary: str) -> None:
    with write_transaction(database_path) as connection:
        connection.execute("UPDATE messages SET summary=? WHERE id=? AND role='user'", (summary, user_message_id))


def save_node(state: dict, config: dict) -> dict:
    context = config.get("configurable", {}).get("request_context")
    if context is None:
        raise RuntimeError("Missing request context.")
    answer = state.get("answer") or "Sorry, I could not complete this request."
    metadata = strip_reasoning({
        "original_question": state.get("question"), "standalone_question": state.get("standalone_question"),
        "assumptions": state.get("assumptions", []), "route": state.get("route"),
        "simple_kind": state.get("simple_kind"), "escalated": state.get("escalated", False),
        "answer_mode": state.get("answer_mode", "llm"),
        "requested_format": state.get("requested_format", "default"),
        "entities": [{"name": name} for name in state.get("entities", [])],
        "plan": [item.model_dump() if hasattr(item, "model_dump") else item for item in state.get("plan", [])],
        "claims": [item.model_dump() if hasattr(item, "model_dump") else item for item in state.get("claims", [])],
        "challenges": [item.model_dump() if hasattr(item, "model_dump") else item for item in state.get("challenges", [])],
        "sources": [_source_metadata(item) for item in state.get("sources", [])],
        "gaps": state.get("gaps", []),
        "verification": state["verification"].model_dump() if hasattr(state.get("verification"), "model_dump") else state.get("verification"),
        "error": state.get("error"), "request_id": context.request_id,
    })
    message_id = str(uuid4())
    with write_transaction(context.tool_ctx.database_path) as connection:
        connection.execute(
            "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES (?,?, 'assistant',?,?,?)",
            (message_id, context.conversation_id, answer, state.get("answer_summary"),
             json.dumps(metadata, ensure_ascii=False)),
        )
    return {"assistant_message_id": message_id}


def save_error_message(database_path, conversation_id: str, partial_answer: str | None, error: str,
                       request_id: str | None = None) -> str:
    message_id = str(uuid4())
    content = partial_answer or "Sorry, I could not complete this request."
    metadata = json.dumps({"error": error, "request_id": request_id}, ensure_ascii=False)
    with write_transaction(database_path) as connection:
        connection.execute(
            "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES (?,?,'assistant',?,?,?)",
            (message_id, conversation_id, content, None, metadata),
        )
    return message_id


def strip_reasoning(value):
    if isinstance(value, dict):
        return {key: strip_reasoning(item) for key, item in value.items() if key != "reasoning"}
    if isinstance(value, list):
        return [strip_reasoning(item) for item in value]
    return value


def _source_metadata(source):
    return {"n": source.n, "type": source.type, "key": source.key, "title": source.title,
            "url": source.url, "publisher": source.publisher, "published_at": source.published_at,
            "snippet": source.text[:300], "scores": source.scores, "undated": source.undated}