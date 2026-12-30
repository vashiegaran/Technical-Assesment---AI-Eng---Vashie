"""Single-process ingestion coordination across SQLite and a non-transactional index.

Run recovery only after ingestion workers have stopped. The in-memory guard does not
coordinate other processes or arbitrary lifecycle mutations, and SQLite and the index
cannot commit atomically. A crash can leave processing rows and orphaned vectors.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
from pathlib import Path
import json
import threading
from uuid import uuid4

from pydantic import ValidationError

from api.db import read_connection, write_transaction
from api.ingest.chunk import chunk_text
from api.ingest.entities import normalize_name
from api.ingest.extract import DocumentExtractionError, MissingParserError
from api.ingest.graph_extract import ExtractedEntity, extract_graph
from api.ingest.persist import persist_graph
from api.ingest.pipeline import ArticleStateError
from api.ingest.prepare import prepare_document
from api.ingest.quality import DocumentQualityError
from api.ingest.summaries import summarize_article
from api.llm.usage import UsageLedger, usage_scope


@dataclass(frozen=True)
class IngestionOutcome:
    article_id: str
    status: str
    chunk_count: int = 0
    duplicate_of: str | None = None


_active_lock = threading.Lock()
_active = set()
_builtin_entities = (
    ("AMD", "COMPANY"), ("NVIDIA", "COMPANY"), ("Intel", "COMPANY"),
    ("TSMC", "COMPANY"), ("Malaysia", "LOCATION"), ("Microsoft", "COMPANY"),
    ("OpenAI", "COMPANY"),
)


@contextmanager
def _article_guard(database_path, article_id):
    key = (str(Path(database_path).resolve()), article_id)
    with _active_lock:
        if key in _active:
            raise ArticleStateError("Article is already being processed in this process.")
        _active.add(key)
    try:
        yield
    finally:
        with _active_lock:
            _active.remove(key)


def _snapshot(connection, article_id):
    return connection.execute(
        "SELECT id, created_at, title, file_path, media_type, status, content_hash, clean_text, ingestion_stage, deletion_requested "
        "FROM articles WHERE id = ?", (article_id,),
    ).fetchone()


def _fence(connection, expected):
    current = _snapshot(connection, expected["id"])
    if current is None or tuple(current) != tuple(expected) or current["status"] != "processing":
        raise ArticleStateError("Article changed while ingestion was in progress.")
    if connection.execute("SELECT 1 FROM chunks WHERE article_id = ? LIMIT 1", (expected["id"],)).fetchone():
        raise ArticleStateError("Article has committed chunks; manual recovery is required.")


def _checkpoint(database_path, expected, stage):
    with write_transaction(database_path) as connection:
        _fence(connection, expected)
        connection.execute("UPDATE articles SET ingestion_stage = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                           (stage, expected["id"]))
        return _snapshot(connection, expected["id"])


def _gazetteer(database_path):
    with read_connection(database_path) as connection:
        rows = connection.execute("SELECT name, type, description, aliases FROM entities ORDER BY name").fetchall()
    names = {}
    for row in rows:
        aliases = json.loads(row["aliases"]) if row["aliases"] else []
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            raise ValueError("Invalid stored entity aliases.")
        for name in (row["name"], *aliases):
            if normalize_name(name):
                names.setdefault(normalize_name(name), ExtractedEntity(
                    name=name, type=row["type"], description=row["description"] or "", importance=80,
                ))
    for name, entity_type in _builtin_entities:
        names.setdefault(normalize_name(name), ExtractedEntity(
            name=name, type=entity_type, description="", importance=80,
        ))
    return tuple(names.values())


def _cleanup_and_fail(database_path, index, expected, message):
    with read_connection(database_path) as connection:
        current = _snapshot(connection, expected["id"])
        if (current is None or current["status"] != "processing"
                or current["created_at"] != expected["created_at"]):
            raise ArticleStateError("Article changed while ingestion was in progress.")
        if connection.execute("SELECT 1 FROM chunks WHERE article_id = ? LIMIT 1", (expected["id"],)).fetchone():
            raise ArticleStateError("Article has committed chunks; manual recovery is required.")
    index.delete_article(expected["id"])
    with write_transaction(database_path) as connection:
        _fence(connection, expected)
        connection.execute(
            "UPDATE articles SET status = 'failed', error = ?, content_hash = NULL, clean_text = NULL, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
            (message, expected["id"]),
        )


def _failure_message(stage, error):
    if isinstance(error, DocumentQualityError):
        reasons = {"No extractable text": "No readable text was found.",
                   "Content too short": "At least 200 characters and 50 words are required."}
        return f"Document quality validation: {reasons.get(str(error), 'The document did not pass quality checks.')}"
    if stage == "Document preparation":
        if isinstance(error, MissingParserError):
            return f"{stage}: A required document parser is not installed. Check the API dependencies."
        if isinstance(error, FileNotFoundError):
            return f"{stage}: The uploaded file could not be found. Upload it again."
        if isinstance(error, DocumentExtractionError):
            return f"{stage}: The file could not be read. Check that it is valid and not encrypted."
    if stage == "Entity and relationship extraction":
        if isinstance(error, ValidationError):
            return f"{stage}: The AI response did not match the required format after retrying."
        status = getattr(error, "status_code", None)
        if status in (401, 403):
            return f"{stage}: The AI provider rejected authentication or access. Check the API key and permissions."
        if status == 429:
            return f"{stage}: The AI provider reported a rate or quota limit. Check usage and billing."
        if status == 404:
            return f"{stage}: The configured AI model was not found or is unavailable."
        if isinstance(error, (TimeoutError, ConnectionError)) or error.__class__.__name__ in (
            "APITimeoutError", "APIConnectionError", "ConnectTimeout", "ReadTimeout", "ConnectError",
        ):
            return f"{stage}: Could not connect to the AI provider. Check the network and try again."
    return f"{stage} failed. Check the service and try again."


def ingest_article(article_id, *, database_path: Path, index, client) -> IngestionOutcome:
    """Claim and ingest one pending article; raise on failures, return duplicates explicitly."""
    with _article_guard(database_path, article_id):
        with write_transaction(database_path) as connection:
            article = _snapshot(connection, article_id)
            if article is None or article["status"] != "pending" or article["deletion_requested"]:
                raise ArticleStateError("Only an existing pending article can be ingested.")
            if connection.execute("SELECT 1 FROM chunks WHERE article_id = ? LIMIT 1", (article_id,)).fetchone():
                raise ArticleStateError("Article has committed chunks; manual recovery is required.")
            connection.execute(
                "UPDATE articles SET status = 'processing', error = NULL, ingestion_stage = 'preparing', "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ? AND status = 'pending'",
                (article_id,),
            )
            expected = _snapshot(connection, article_id)

        cleanup_started = False
        stage = "Document preparation"
        try:
            document = prepare_document(Path(expected["file_path"]), expected["media_type"])
            duplicate_id = None
            stage = "Duplicate checking"
            expected = _checkpoint(database_path, expected, "deduplicating")
            with write_transaction(database_path) as connection:
                _fence(connection, expected)
                if expected["content_hash"] is not None and expected["content_hash"] != document.content_hash:
                    raise ArticleStateError("Article content changed after its hash was reserved.")
                duplicate = connection.execute(
                    "SELECT id FROM articles WHERE content_hash = ? AND id <> ?",
                    (document.content_hash, article_id),
                ).fetchone()
                if duplicate:
                    duplicate_id = duplicate["id"]
                else:
                    metadata = document.metadata
                    connection.execute(
                        "UPDATE articles SET content_hash = ?, clean_text = ?, "
                        "author = COALESCE(author, ?), publisher = COALESCE(publisher, ?), "
                        "published_at = COALESCE(published_at, ?), "
                        "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                        (document.content_hash, document.clean_text, metadata.author, metadata.publisher,
                         metadata.published_at, article_id),
                    )
                    expected = _snapshot(connection, article_id)
            if duplicate_id is not None:
                cleanup_started = True
                _cleanup_and_fail(database_path, index, expected, "Duplicate content")
                return IngestionOutcome(article_id, "duplicate", duplicate_of=duplicate_id)

            stage = "Text chunking"
            expected = _checkpoint(database_path, expected, "chunking")
            chunks = chunk_text(document.clean_text)
            if not chunks:
                raise ValueError("No chunks produced.")
            with read_connection(database_path) as connection:
                _fence(connection, expected)
                published_at = connection.execute("SELECT published_at FROM articles WHERE id = ?", (article_id,)).fetchone()[0]
            stage = "Entity and relationship extraction"
            expected = _checkpoint(database_path, expected, "extracting")
            known_entities = _gazetteer(database_path) if client.is_mock else ()
            title = expected["title"]

            def summarize():
                with usage_scope(UsageLedger(task_id=article_id)):
                    return summarize_article(title=title, chunks=chunks, client=client)

            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="article-summary") as pool:
                summary_context = contextvars.copy_context()
                summary_future = pool.submit(summary_context.run, summarize)
                extracted = []
                for chunk in chunks:
                    with usage_scope(UsageLedger(task_id=article_id, step=chunk.position)):
                        result = extract_graph(chunk.text, title=title,
                                               published_at=published_at, client=client, known_entities=known_entities)
                    extracted.append((str(uuid4()), chunk, result))
                stage = "Article summarization"
                summary = summary_future.result()
            with read_connection(database_path) as connection:
                _fence(connection, expected)
            stage = "Vector indexing"
            expected = _checkpoint(database_path, expected, "indexing")
            index.upsert_chunks(article_id, [(chunk_id, chunk.text, chunk.position) for chunk_id, chunk, _ in extracted])
            stage = "Saving graph data"
            expected = _checkpoint(database_path, expected, "saving")
            with write_transaction(database_path) as connection:
                _fence(connection, expected)
                connection.executemany(
                    "INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, ?, ?, ?, ?)",
                    ((chunk_id, article_id, chunk.position, chunk.text, chunk.token_count)
                     for chunk_id, chunk, _ in extracted),
                )
                persist_graph(connection, article_id, extracted, published_at)
                connection.execute(
                    "UPDATE articles SET status = 'completed', error = NULL, summary = ?, "
                    "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?", (summary, article_id),
                )
            return IngestionOutcome(article_id, "completed", len(extracted))
        except Exception as error:
            if cleanup_started:
                raise
            message = _failure_message(stage, error)
            _cleanup_and_fail(database_path, index, expected, message)
            raise


def recover_interrupted(*, database_path: Path, index) -> list[str]:
    """Reset successfully cleaned processing rows; stop on unsafe state or cleanup failure."""
    with read_connection(database_path) as connection:
        article_ids = [row[0] for row in connection.execute("SELECT id FROM articles WHERE status = 'processing' ORDER BY id")]
    recovered = []
    for article_id in article_ids:
        with _article_guard(database_path, article_id):
            with read_connection(database_path) as connection:
                expected = _snapshot(connection, article_id)
                if expected is None or expected["status"] != "processing":
                    continue
                _fence(connection, expected)
            index.delete_article(article_id)
            with write_transaction(database_path) as connection:
                _fence(connection, expected)
                connection.execute(
                    "UPDATE articles SET status = 'pending', error = NULL, content_hash = NULL, clean_text = NULL, ingestion_stage = NULL, "
                    "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?", (article_id,),
                )
            recovered.append(article_id)
    return recovered