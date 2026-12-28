from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from api.agents.dates import parse_iso_prefix
from api.agents.limits import (
    HYBRID_DEFAULT_LIMIT,
    HYBRID_FETCH,
    HYBRID_MAX_LIMIT,
    MAX_CHUNKS_PER_ARTICLE,
    RERANK_CANDIDATES,
    RRF_K,
    RRF_W_TEXT,
    UNDATED_PENALTY,
)
from api.db import read_connection
from api.tools.common import ToolContext, load_chunks, to_source
from api.tools.entities import resolve_entity_name
from api.tools.ranking import mmr_select, rerank_sources
from api.tools.types import HybridSearchResult


class HybridSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    date_from: str | None = None
    date_to: str | None = None
    entities: list[str] = Field(default_factory=list, max_length=5)
    limit: int = Field(default=HYBRID_DEFAULT_LIMIT, strict=True)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 2000:
            raise ValueError("query must be 1 to 2000 characters")
        return value

    @field_validator("entities")
    @classmethod
    def validate_entities(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value or len(value) > 200 for value in cleaned):
            raise ValueError("entity names must be 1 to 200 characters")
        return cleaned

    @field_validator("date_from", "date_to")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("dates must use YYYY-MM-DD") from error
        if parsed.isoformat() != value:
            raise ValueError("dates must use YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def validate_date_order(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


def hybrid_search(ctx: ToolContext, **raw_args: Any) -> HybridSearchResult:
    try:
        args = HybridSearchArgs.model_validate(raw_args)
    except ValidationError:
        return HybridSearchResult(tool="hybrid_search", error="invalid_arguments")

    limit = min(max(args.limit, 1), HYBRID_MAX_LIMIT)
    worker = ctx.worker
    try:
        if worker is None or not worker.status().get("ready"):
            return HybridSearchResult(tool="hybrid_search", error="index_not_ready")
    except Exception:
        return HybridSearchResult(tool="hybrid_search", error="index_not_ready")

    notes = []
    entity_ids: set[str] = set()
    if args.entities:
        resolved = []
        unresolved = []
        for name in args.entities:
            entity = resolve_entity_name(ctx, name)
            if entity is None:
                unresolved.append(name)
            else:
                resolved.append(entity)
                entity_ids.add(entity.id)
        if unresolved:
            notes.append("Unresolved entities: " + ", ".join(unresolved))
        if not resolved:
            entity_ids.clear()

    try:
        dense = worker.search_chunks(args.query, mode="dense", limit=HYBRID_FETCH)
        sparse = worker.search_chunks(args.query, mode="sparse", limit=HYBRID_FETCH)
    except (RuntimeError, ValueError, AttributeError):
        return HybridSearchResult(tool="hybrid_search", error="index_not_ready", note="Chunk search is unavailable.")

    dense_ids = list(dict.fromkeys(str(item["chunk_id"]) for item in dense))
    sparse_ids = list(dict.fromkeys(str(item["chunk_id"]) for item in sparse))
    all_ids = list(dict.fromkeys(dense_ids + sparse_ids))
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        rows = load_chunks(connection, all_ids)
        entity_matches: set[str] | None = None
        if entity_ids:
            placeholders = ",".join("?" for _ in entity_ids)
            entity_matches = {
                row["chunk_id"] for row in connection.execute(
                    f"SELECT DISTINCT chunk_id FROM chunk_entities WHERE entity_id IN ({placeholders})",
                    sorted(entity_ids),
                ).fetchall()
            }

    filtered_rows = {}
    for chunk_id, row in rows.items():
        if entity_matches is not None and chunk_id not in entity_matches:
            continue
        published = parse_iso_prefix(row["published_at"])
        undated = False
        if args.date_from or args.date_to:
            start = date.fromisoformat(args.date_from) if args.date_from else None
            end = date.fromisoformat(args.date_to) if args.date_to else None
            if published is None:
                undated = True
            elif (start is not None and published < start) or (end is not None and published > end):
                continue
        filtered_rows[chunk_id] = (row, undated)

    if entity_matches is not None and not any(chunk_id in filtered_rows for chunk_id in entity_matches):
        notes.append("No passages mention the requested entities.")

    dense_filtered = [item for item in dense if str(item["chunk_id"]) in filtered_rows]
    sparse_filtered = [item for item in sparse if str(item["chunk_id"]) in filtered_rows]
    ranks: dict[str, dict[str, float]] = {}
    for score_name, results in (("dense_rank", dense_filtered), ("sparse_rank", sparse_filtered)):
        for rank, item in enumerate(results, start=1):
            chunk_id = str(item["chunk_id"])
            current = ranks.setdefault(chunk_id, {})
            current[score_name] = float(rank)
            current["rrf"] = current.get("rrf", 0.0) + RRF_W_TEXT / (RRF_K + rank)

    ordered_ids = sorted(ranks, key=lambda chunk_id: (-ranks[chunk_id]["rrf"], chunk_id))
    sources = []
    for chunk_id in ordered_ids:
        row, undated = filtered_rows[chunk_id]
        scores = dict(ranks[chunk_id])
        if undated and (args.date_from or args.date_to):
            scores["rrf"] *= UNDATED_PENALTY
        sources.append(to_source(row, scores).model_copy(update={"undated": undated}))
    sources.sort(key=lambda source: (-source.scores["rrf"], source.key))

    total_available = len(sources)
    article_counts: dict[str, int] = {}
    capped_sources = []
    for source in sources:
        count = article_counts.get(source.article_id, 0)
        if count >= MAX_CHUNKS_PER_ARTICLE:
            continue
        capped_sources.append(source)
        article_counts[source.article_id] = count + 1
    truncated = total_available > limit

    candidates = capped_sources[:RERANK_CANDIDATES]
    reranked, reranker_applied = rerank_sources(ctx, args.query, candidates)
    if not reranker_applied and ctx.settings.get("use_reranker", "true").strip().lower() == "true":
        notes.append("Reranker unavailable; ordered by keyword+meaning fusion.")
    items = mmr_select(ctx, args.query, reranked, k=limit)
    if (args.date_from or args.date_to) and len(items) < limit:
        notes.append("Filtered from the top 100 matches per mode.")

    return HybridSearchResult(
        tool="hybrid_search",
        items=items[:limit],
        note=" ".join(dict.fromkeys(notes)) or None,
        total_available=total_available,
        truncated=truncated,
    )