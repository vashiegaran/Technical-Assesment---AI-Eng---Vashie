import asyncio
import json
import logging
from queue import Empty, Queue
import re
from threading import Event, Thread
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from api.agents.runner import QueryResponse, run_query
from api.agents.context import CancelledRequest
from api.db import read_connection, write_transaction
from api.llm.usage import usage_scope
from api.agents.limits import MAX_QUESTION_CHARS
from api.agents.nodes.persist import create_conversation_and_user_message
from api.answer_evaluation import evaluate_answer
from api.llm.client import create_client
from api.observability import load_agent_traces
from api.tools.models import default_models


logger = logging.getLogger(__name__)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    conversation_id: str | None = None
    mode: str = "agentic"

    @field_validator("question")
    @classmethod
    def clean_question(cls, value):
        value = value.strip()
        if not value or len(value) > MAX_QUESTION_CHARS:
            raise ValueError("Question must be 1 to 1000 characters.")
        return value

    @field_validator("conversation_id")
    @classmethod
    def validate_conversation_id(cls, value):
        if value is not None:
            try:
                UUID(value)
            except ValueError as error:
                raise ValueError("conversation_id must be a UUID.") from error
        return value

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, value):
        if value != "agentic":
            raise ValueError("Only agentic mode is supported.")
        return value


def build_chat_router(database_path, runner_factory=None):
    router = APIRouter()
    runner = runner_factory or run_query

    @router.post("/api/query", response_model=QueryResponse)
    def query(body: QueryRequest, request: Request):
        conversation_id = body.conversation_id
        if conversation_id:
            with read_connection(database_path) as connection:
                connection.execute("BEGIN")
                exists = connection.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="Conversation not found.")
        events = []
        try:
            response = runner({"database_path": database_path,
                               "ingestion_worker": request.app.state.ingestion_worker,
                               "ranking_models": getattr(request.app.state, "ranking_models", None)}, body,
                              lambda name, data: events.append((name, data)))
            return response
        except LookupError:
            raise HTTPException(status_code=404, detail="Conversation not found.") from None
        except Exception:
            logger.exception("Chat query failed.")
            raise HTTPException(status_code=500, detail="Query failed.") from None

    @router.post("/api/query/stream")
    async def query_stream(body: QueryRequest, request: Request):
        if body.conversation_id:
            with read_connection(database_path) as connection:
                connection.execute("BEGIN")
                exists = connection.execute("SELECT 1 FROM conversations WHERE id=?", (body.conversation_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="Conversation not found.")
        messages: Queue = Queue()
        cancelled = Event()

        def emit(name, data):
            messages.put((name, data))

        def work():
            try:
                runner({"database_path": database_path,
                    "ingestion_worker": request.app.state.ingestion_worker,
                    "ranking_models": getattr(request.app.state, "ranking_models", None)}, body, emit, cancelled)
            except CancelledRequest:
                emit("error", {"code": "CANCELLED", "message": "Request cancelled.", "partial": False})
            except Exception:
                logger.exception("Streaming chat query failed.")
                emit("error", {"code": "INTERNAL", "message": "Query failed.", "partial": False})
            finally:
                messages.put(None)

        thread = Thread(target=work, daemon=True)
        thread.start()

        async def events():
            try:
                while True:
                    if await request.is_disconnected():
                        cancelled.set()
                    try:
                        item = await asyncio.to_thread(messages.get, True, 15)
                    except Empty:
                        yield ": ping\n\n"
                        continue
                    if item is None:
                        break
                    name, data = item
                    yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
            finally:
                cancelled.set()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.post("/api/messages/{message_id}/evaluation")
    def evaluate_message(message_id: str, request: Request):
        with read_connection(database_path) as connection:
            row = connection.execute(
                "SELECT content, metadata FROM messages WHERE id=? AND role='assistant'", (message_id,)
            ).fetchone()
            settings = dict(connection.execute("SELECT key, value FROM settings"))
        if row is None:
            raise HTTPException(status_code=404, detail="Assistant message not found.")
        try:
            metadata = json.loads(row["metadata"] or "{}")
            question = metadata.get("original_question") or metadata.get("standalone_question")
            sources = metadata.get("sources") or []
            if not isinstance(question, str) or not question.strip() or not isinstance(sources, list):
                raise HTTPException(status_code=422, detail="This message does not have evaluation inputs.")
            client, warning = create_client(settings)
            try:
                models = getattr(request.app.state, "ranking_models", None) or default_models()
                evaluation = evaluate_answer(question, row["content"], sources, client=client, models=models)
                if warning:
                    evaluation["judge_status"] = "unavailable"
            finally:
                close = getattr(client, "close", None)
                if close:
                    close()
        except HTTPException:
            raise
        except Exception:
            logger.exception("Answer evaluation failed.")
            raise HTTPException(status_code=503, detail="Evaluation is unavailable. Try again.") from None
        with write_transaction(database_path) as connection:
            current = connection.execute(
                "SELECT content, metadata FROM messages WHERE id=? AND role='assistant'", (message_id,)
            ).fetchone()
            if current is None:
                raise HTTPException(status_code=404, detail="Assistant message not found.")
            if current["content"] != row["content"]:
                raise HTTPException(status_code=409, detail="Message changed during evaluation.")
            current_metadata = json.loads(current["metadata"] or "{}")
            current_metadata["evaluation"] = evaluation
            connection.execute("UPDATE messages SET metadata=? WHERE id=?", (json.dumps(current_metadata, ensure_ascii=False), message_id))
        return evaluation

    @router.get("/api/evaluations")
    def evaluations(database_limit: int = Query(100, ge=1, le=500)):
        with read_connection(database_path) as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                "SELECT id,conversation_id,content,metadata,created_at FROM messages "
                "WHERE role='assistant' AND metadata IS NOT NULL ORDER BY rowid DESC"
            ).fetchall()
        items = []
        totals = {"relevance": 0, "completeness": 0, "answer_similarity": 0, "context_relevance": 0}
        counts = {key: 0 for key in totals}
        for row in rows:
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except (TypeError, ValueError):
                continue
            evaluation = metadata.get("evaluation")
            if not isinstance(evaluation, dict):
                continue
            judge = evaluation.get("judge") if isinstance(evaluation.get("judge"), dict) else {}
            scores = {}
            for key in ("relevance", "completeness"):
                score = judge.get(key, {}).get("score") if isinstance(judge.get(key), dict) else None
                if isinstance(score, (int, float)) and not isinstance(score, bool):
                    scores[key] = score
                    totals[key] += score
                    counts[key] += 1
            similarity = evaluation.get("answer_similarity")
            if isinstance(similarity, (int, float)) and not isinstance(similarity, bool):
                totals["answer_similarity"] += similarity
                counts["answer_similarity"] += 1
            context_scores = evaluation.get("context_relevance_scores")
            context_average = None
            if isinstance(context_scores, list):
                valid_scores = [score for score in context_scores if isinstance(score, (int, float)) and not isinstance(score, bool)]
                if valid_scores:
                    context_average = sum(valid_scores) / len(valid_scores)
                    totals["context_relevance"] += context_average
                    counts["context_relevance"] += 1
            items.append({
                "message_id": row["id"],
                "conversation_id": row["conversation_id"],
                "question": metadata.get("original_question") or metadata.get("standalone_question") or "",
                "answer": (row["content"] or "")[:500],
                "created_at": row["created_at"],
                "evaluated_at": evaluation.get("evaluated_at"),
                "judge_model": evaluation.get("judge_model"),
                "judge_status": evaluation.get("judge_status"),
                "relevance": scores.get("relevance"),
                "completeness": scores.get("completeness"),
                "answer_similarity": similarity,
                "context_relevance": context_average,
                "source_count": evaluation.get("source_count", 0),
            })
        averages = {key: round(totals[key] / counts[key], 4) if counts[key] else None for key in totals}
        return {"total": len(items), "averages": averages, "items": items[:database_limit]}

    @router.get("/api/conversations")
    def conversations(database_limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                      request: Request = None):
        with read_connection(database_path) as connection:
            connection.execute("BEGIN")
            total = connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            rows = connection.execute(
                "SELECT c.id,c.title,c.created_at,MAX(m.created_at) AS last_message_at,COUNT(m.id) AS message_count "
                "FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id "
                "GROUP BY c.id ORDER BY COALESCE(last_message_at,c.created_at) DESC LIMIT ? OFFSET ?",
                (database_limit, offset),
            ).fetchall()
            items = []
            for row in rows:
                last = connection.execute("SELECT summary FROM messages WHERE conversation_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
                                          (row["id"],)).fetchone()
                items.append({**dict(row), "last_summary": last["summary"] if last else None})
        return {"items": items, "total": total}

    @router.get("/api/conversations/{conversation_id}")
    def get_conversation(conversation_id: str):
        try:
            UUID(conversation_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Conversation not found.") from None
        with read_connection(database_path) as connection:
            connection.execute("BEGIN")
            conversation = connection.execute("SELECT id,title FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if conversation is None:
                raise HTTPException(status_code=404, detail="Conversation not found.")
            rows = connection.execute(
                "SELECT id,role,content,summary,metadata,created_at FROM messages WHERE conversation_id=? ORDER BY created_at,rowid",
                (conversation_id,),
            ).fetchall()
            traces = []
            for message in rows:
                if message["role"] != "assistant" or not message["metadata"]:
                    continue
                try:
                    request_id = json.loads(message["metadata"]).get("request_id")
                except (TypeError, ValueError):
                    request_id = None
                if request_id:
                    traces.extend({"request_id": request_id, **trace}
                                  for trace in load_agent_traces(connection, request_id))
        messages = []
        for row in rows:
            item = dict(row)
            try:
                item["metadata"] = json.loads(item["metadata"]) if item["metadata"] else None
            except (TypeError, ValueError):
                item["metadata"] = None
            messages.append(item)
        return {"id": conversation["id"], "title": conversation["title"], "messages": messages,
            "agent_traces": traces}

    @router.delete("/api/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str):
        with write_transaction(database_path) as connection:
            cursor = connection.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            if cursor.rowcount == 0:
                raise HTTPException(status_code=404, detail="Conversation not found.")
        return Response(status_code=204)

    return router