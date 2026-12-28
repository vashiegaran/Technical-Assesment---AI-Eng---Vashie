from datetime import date, datetime, timedelta
import json
import re
import sqlite3
import unicodedata
from uuid import uuid4

from api.ingest.chunk import TextChunk
from api.ingest.entities import EntityConflictError, normalize_name
from api.ingest.graph_extract import ChunkExtraction


def _date_value(value: str | None, published_at: str | None) -> tuple[str, str, bool] | None:
    text = " ".join((value or "").strip().split())
    if not text:
        return None

    if re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", text):
        precision = {4: "year", 7: "month", 10: "day"}[len(text)]
        try:
            date.fromisoformat(text + {"year": "-01-01", "month": "-01", "day": ""}[precision])
        except ValueError:
            return None
        return text, precision, True

    for pattern, format_string, precision in (
        (r"[A-Za-z]+ \d{1,2},? \d{4}", "%B %d %Y", "day"),
        (r"\d{1,2} [A-Za-z]+ \d{4}", "%d %B %Y", "day"),
        (r"[A-Za-z]+ \d{4}", "%B %Y", "month"),
    ):
        if re.fullmatch(pattern, text):
            for candidate in (format_string, format_string.replace("%B", "%b")):
                try:
                    parsed = datetime.strptime(text.replace(",", ""), candidate)
                    return parsed.strftime("%Y-%m-%d" if precision == "day" else "%Y-%m"), precision, True
                except ValueError:
                    continue
            return None

    if not published_at or not re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])", published_at):
        return None
    try:
        base = date.fromisoformat(published_at[:10])
    except ValueError:
        return None
    relative = text.casefold()
    if relative in {"today", "yesterday"}:
        try:
            result = base - timedelta(days=relative == "yesterday")
        except OverflowError:
            return None
        return result.isoformat(), "day", False
    match = re.fullmatch(r"(\d+) (day|days|week|weeks) ago", relative)
    if match:
        days = int(match.group(1)) * (7 if match.group(2).startswith("week") else 1)
        try:
            return (base - timedelta(days=days)).isoformat(), "day", False
        except OverflowError:
            return None
    if relative == "last month":
        year, month = divmod(base.year * 12 + base.month - 2, 12)
        return (f"{year:04d}-{month + 1:02d}", "month", False) if year >= 1 else None
    if relative == "last year" and base.year > 1:
        return f"{base.year - 1:04d}", "year", False
    return None


def _text_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _resolve(connection: sqlite3.Connection, entity) -> str:
    key = normalize_name(entity.name)
    if not key:
        raise ValueError("Entity name must not be empty after normalization.")
    matches = []
    for entity_id, normalized_name, entity_type, aliases in connection.execute(
        "SELECT id, normalized_name, type, aliases FROM entities"
    ):
        stored_aliases = json.loads(aliases) if aliases else []
        if not isinstance(stored_aliases, list) or not all(isinstance(alias, str) for alias in stored_aliases):
            raise ValueError("Stored entity aliases must be a JSON array of strings.")
        if key in {normalized_name, *(normalize_name(alias) for alias in stored_aliases)}:
            matches.append((entity_id, entity_type))
    if len(matches) > 1:
        raise EntityConflictError("Multiple entities match the supplied name.")
    if matches:
        if matches[0][1] != entity.type:
            raise EntityConflictError("Matching entity has an incompatible type.")
        return matches[0][0]
    entity_id = str(uuid4())
    connection.execute(
        "INSERT INTO entities (id, name, normalized_name, type, description, aliases) VALUES (?, ?, ?, ?, ?, ?)",
        (entity_id, entity.name.strip(), key, entity.type, entity.description, "[]"),
    )
    return entity_id


def _matching_event(connection: sqlite3.Connection, date_value: str, precision: str, what: str, participants: set[str]) -> str | None:
    for event_id, existing_what in connection.execute(
        "SELECT id, what FROM events WHERE date = ? AND precision = ?", (date_value, precision)
    ):
        if _text_key(existing_what) != _text_key(what):
            continue
        existing_participants = {row[0] for row in connection.execute(
            "SELECT entity_id FROM event_entities WHERE event_id = ?", (event_id,)
        )}
        if existing_participants != participants:
            continue
        sources = list(connection.execute("SELECT date_text FROM event_sources WHERE event_id = ?", (event_id,)))
        if sources and all(_date_value(source[0], None) is not None for source in sources):
            return event_id
    return None


def persist_graph(
    connection: sqlite3.Connection,
    article_id: str,
    chunks: list[tuple[str, TextChunk, ChunkExtraction]],
    published_at: str | None = None,
) -> dict:
    """Write evidence within the caller's active transaction; the caller must roll back on error.

    Returns counts of inserted mentions, relationships, events, and event sources.
    Unsupported or ambiguous date expressions and events with unresolved participants are skipped.
    """
    if not connection.in_transaction:
        raise ValueError("An active caller-owned transaction is required.")
    if not connection.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone():
        raise ValueError("Article does not exist.")
    seen_chunks = set()
    for chunk_id, chunk, _ in chunks:
        if chunk_id in seen_chunks:
            raise ValueError("Duplicate chunk ID.")
        seen_chunks.add(chunk_id)
        row = connection.execute(
            "SELECT article_id, position, text, token_count FROM chunks WHERE id = ?", (chunk_id,)
        ).fetchone()
        if row is None or tuple(row) != (article_id, chunk.position, chunk.text, chunk.token_count):
            raise ValueError("Chunk does not match the stored article and content.")

    counts = {"chunk_entities": 0, "relationships": 0, "events": 0, "event_sources": 0}
    for chunk_id, _, extraction in chunks:
        names = {}
        for entity in extraction.entities:
            entity_id = _resolve(connection, entity)
            names[normalize_name(entity.name)] = entity_id
            cursor = connection.execute(
                "INSERT OR IGNORE INTO chunk_entities (chunk_id, entity_id) VALUES (?, ?)", (chunk_id, entity_id)
            )
            counts["chunk_entities"] += cursor.rowcount
        for relation in extraction.relationships:
            source = names.get(normalize_name(relation.source))
            target = names.get(normalize_name(relation.target))
            if not source or not target or source == target or not relation.type.strip():
                continue
            parsed_date = _date_value(relation.date_text, published_at)
            connection.execute(
                "INSERT INTO relationships (id, source_id, target_id, type, description, confidence, occurred_at, chunk_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(uuid4()), source, target, relation.type, relation.description, relation.confidence,
                 parsed_date[0] if parsed_date else None, chunk_id),
            )
            counts["relationships"] += 1
        for event in extraction.events:
            parsed_date = _date_value(event.date_text, published_at)
            participant_ids = [names.get(normalize_name(name)) for name in event.who]
            if not parsed_date or not event.what.strip() or not participant_ids or any(not item for item in participant_ids):
                continue
            event_date, precision, explicit = parsed_date
            participants = set(participant_ids)
            event_id = _matching_event(connection, event_date, precision, event.what, participants) if explicit else None
            if event_id is None:
                event_id = str(uuid4())
                connection.execute(
                    "INSERT INTO events (id, date, precision, what, importance) VALUES (?, ?, ?, ?, ?)",
                    (event_id, event_date, precision, event.what.strip(), event.importance),
                )
                connection.executemany(
                    "INSERT INTO event_entities (event_id, entity_id) VALUES (?, ?)",
                    ((event_id, entity_id) for entity_id in participants),
                )
                counts["events"] += 1
            cursor = connection.execute(
                "INSERT OR IGNORE INTO event_sources (event_id, chunk_id, date_text, reported_date, precision, what, importance) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_id, chunk_id, event.date_text, event_date, precision, event.what.strip(), event.importance),
            )
            counts["event_sources"] += cursor.rowcount
            connection.execute(
                """UPDATE events SET source_count = (SELECT COUNT(*) FROM event_sources WHERE event_id = ?),
                   article_count = (SELECT COUNT(DISTINCT chunks.article_id) FROM event_sources
                                    JOIN chunks ON chunks.id = event_sources.chunk_id WHERE event_sources.event_id = ?),
                   updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?""",
                (event_id, event_id, event_id),
            )
    return counts