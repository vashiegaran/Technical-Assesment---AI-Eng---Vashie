from datetime import date
import math
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from api.agents.dates import overlaps, partial_range
from api.agents.limits import TIMELINE_DEFAULT_LIMIT, TIMELINE_MAX_LIMIT
from api.db import read_connection
from api.ingest.entities import normalize_name
from api.tools.common import ToolContext, load_chunks, to_source
from api.tools.entities import resolve_entity_name
from api.tools.types import EventRef, TimelineSearchResult


class TimelineSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entities: list[str] = Field(min_length=1, max_length=5)
    date_from: str | None = None
    date_to: str | None = None
    query: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=TIMELINE_DEFAULT_LIMIT, strict=True)

    @field_validator("entities")
    @classmethod
    def trim_entities(cls, values: list[str]) -> list[str]:
        values = [value.strip() for value in values]
        if any(not value or len(value) > 200 for value in values):
            raise ValueError("entity names must be 1 to 200 characters")
        return list(dict.fromkeys(values))

    @field_validator("date_from", "date_to")
    @classmethod
    def validate_date(cls, value):
        if value is None:
            return None
        try:
            parsed = date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("dates must use YYYY-MM-DD") from error
        if parsed.isoformat() != value:
            raise ValueError("dates must use YYYY-MM-DD")
        return value

    @field_validator("query")
    @classmethod
    def trim_query(cls, value):
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def validate_date_order(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


def timeline_search(ctx: ToolContext, **raw_args: Any) -> TimelineSearchResult:
    try:
        args = TimelineSearchArgs.model_validate(raw_args)
    except ValidationError:
        return TimelineSearchResult(tool="timeline_search", error="invalid_arguments")
    limit = min(max(args.limit, 1), TIMELINE_MAX_LIMIT)
    resolved = []
    unresolved = []
    for name in args.entities:
        entity = resolve_entity_name(ctx, name)
        if entity is None:
            unresolved.append(name)
        else:
            resolved.append(entity)
    if not resolved:
        return TimelineSearchResult(tool="timeline_search", error="entity_not_found")

    entity_ids = list(dict.fromkeys(entity.id for entity in resolved))
    placeholders = ",".join("?" for _ in entity_ids)
    date_from = date.fromisoformat(args.date_from) if args.date_from else None
    date_to = date.fromisoformat(args.date_to) if args.date_to else None
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            "SELECT e.id,e.date,e.precision,e.what,e.importance,e.source_count,e.article_count, "
            "COUNT(DISTINCT ee.entity_id) AS matched "
            "FROM events e JOIN event_entities ee ON ee.event_id=e.id "
            f"WHERE ee.entity_id IN ({placeholders}) GROUP BY e.id",
            entity_ids,
        ).fetchall()
        candidates = []
        for row in rows:
            if not overlaps(partial_range(row["date"]), date_from, date_to):
                continue
            sources = connection.execute(
                "SELECT es.chunk_id,es.importance FROM event_sources es "
                "JOIN chunks c ON c.id=es.chunk_id JOIN articles a ON a.id=c.article_id "
                "WHERE es.event_id=? AND a.status='completed' AND a.deletion_requested=0 "
                "ORDER BY es.importance DESC,es.chunk_id LIMIT 2",
                (row["id"],),
            ).fetchall()
            if not sources:
                continue
            candidate = dict(row)
            candidate["source_keys"] = [source["chunk_id"] for source in sources]
            candidates.append(candidate)
        matched_total = len(candidates)
        counts_by_year: dict[str, int] = {}
        for candidate in candidates:
            year = candidate["date"][:4]
            counts_by_year[year] = counts_by_year.get(year, 0) + 1

        query_tokens = {token for token in normalize_name(args.query or "").split() if len(token) >= 3}
        for candidate in candidates:
            score = candidate["importance"] * math.log1p(candidate["article_count"])
            if candidate["matched"] == len(entity_ids):
                score *= 1.5
            if query_tokens:
                event_tokens = set(normalize_name(candidate["what"]).split())
                overlap = len(query_tokens & event_tokens) / len(query_tokens)
                score *= 1 + 0.5 * overlap
            candidate["score"] = score
            who_rows = connection.execute(
                "SELECT en.name FROM event_entities ee JOIN entities en ON en.id=ee.entity_id "
                f"WHERE ee.event_id=? AND ee.entity_id IN ({placeholders}) "
                "ORDER BY en.name COLLATE NOCASE LIMIT 8",
                [candidate["id"], *entity_ids],
            ).fetchall()
            candidate["who"] = [item["name"] for item in who_rows]

    candidates.sort(key=lambda item: (-item["score"], item["date"], item["id"]))
    selected = candidates[:limit]
    selected.sort(key=lambda item: (item["date"], item["id"]))
    source_keys = list(dict.fromkeys(key for item in selected for key in item["source_keys"]))
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        chunk_rows = load_chunks(connection, source_keys)
    events = [EventRef(
        id=item["id"], date=item["date"], precision=item["precision"], what=item["what"], who=item["who"],
        importance=item["importance"], source_count=item["source_count"], article_count=item["article_count"],
        source_keys=item["source_keys"], score=item["score"],
    ) for item in selected]
    evidence = [to_source(chunk_rows[key], {}) for key in source_keys if key in chunk_rows]
    notes = ["Event conflicts are not tracked."]
    if unresolved:
        notes.append("Unresolved entities: " + ", ".join(unresolved))
    return TimelineSearchResult(
        tool="timeline_search", events=events, counts_by_year=counts_by_year, items=evidence,
        total_available=matched_total, truncated=matched_total > limit, note=" ".join(notes),
    )