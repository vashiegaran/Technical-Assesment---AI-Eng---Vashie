from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from api.agents.limits import COMMUNITY_DEFAULT_LIMIT, COMMUNITY_MAX_LIMIT
from api.db import read_connection
from api.tools.common import ToolContext, load_chunks, to_source
from api.tools.types import CommunitySearchResult, Source


class CommunitySearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=COMMUNITY_DEFAULT_LIMIT, strict=True)

    @field_validator("query")
    @classmethod
    def trim_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value


def community_search(ctx: ToolContext, **raw_args: Any) -> CommunitySearchResult:
    try:
        args = CommunitySearchArgs.model_validate(raw_args)
    except ValidationError:
        return CommunitySearchResult(tool="community_search", error="invalid_arguments")
    limit = min(max(args.limit, 1), COMMUNITY_MAX_LIMIT)
    worker = ctx.worker
    try:
        if worker is None or not worker.status().get("ready"):
            return CommunitySearchResult(tool="community_search", error="index_not_ready")
        hits = worker.search_derived(args.query, kind="community", mode="dense", limit=limit)
    except Exception:
        return CommunitySearchResult(tool="community_search", error="index_not_ready")

    community_sources = []
    grounding_ids = []
    total = len(hits)
    for hit in hits:
        try:
            community_id = int(hit["id"])
        except (KeyError, TypeError, ValueError):
            continue
        provenance = hit.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        chunk_ids = provenance.get("chunk_ids", [])
        if not isinstance(chunk_ids, list):
            chunk_ids = []
        if chunk_ids:
            grounding_ids.append(str(chunk_ids[0]))
        with read_connection(ctx.database_path) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT id,title,summary,size FROM communities WHERE id=?", (community_id,)
            ).fetchone()
        if row is None:
            continue
        summary = row["summary"] or hit.get("text", "")
        community_sources.append(Source(
            key=f"community:{community_id}", type="community", community_id=community_id,
            title=row["title"] or f"Community {community_id}", text=summary,
            scores={"dense": float(hit.get("score", 0.0))},
        ))

    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        chunks = load_chunks(connection, list(dict.fromkeys(grounding_ids)))
    grounding_sources = [to_source(chunks[chunk_id], {}) for chunk_id in dict.fromkeys(grounding_ids)
                         if chunk_id in chunks]
    return CommunitySearchResult(
        tool="community_search", items=community_sources + grounding_sources,
        note="Community summaries are not date-filtered.", total_available=total,
        truncated=total > limit,
    )