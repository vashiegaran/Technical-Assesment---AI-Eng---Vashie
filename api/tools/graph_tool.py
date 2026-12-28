from datetime import date
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from api.agents.dates import parse_iso_prefix
from api.agents.limits import GRAPH_MAX_HOPS, GRAPH_MAX_NEIGHBORHOOD_NODES, GRAPH_TOP_EDGES
from api.db import read_connection
from api.tools.common import ToolContext, load_chunks, to_source
from api.tools.edges import aggregate_edges, edge_score, fetch_edge_rows, load_pagerank
from api.tools.entities import resolve_entity_name
from api.tools.hybrid import hybrid_search
from api.tools.types import EdgeRef, EntityRef, GraphSearchResult, Source


class GraphSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str = Field(min_length=1, max_length=200)
    hops: int | None = Field(default=None, strict=True)
    query: str | None = Field(default=None, max_length=2000)
    date_from: str | None = None
    date_to: str | None = None

    @field_validator("entity", "query")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if value is not None else None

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


def graph_search(ctx: ToolContext, **raw_args: Any) -> GraphSearchResult:
    try:
        args = GraphSearchArgs.model_validate(raw_args)
    except ValidationError:
        return GraphSearchResult(tool="graph_search", error="invalid_arguments")
    focus = resolve_entity_name(ctx, args.entity)
    if focus is None:
        return GraphSearchResult(tool="graph_search", error="entity_not_found")

    try:
        configured_hops = int(ctx.settings.get("graph_hops", "2"))
    except (TypeError, ValueError):
        configured_hops = 2
    hops = min(max(args.hops if args.hops is not None else configured_hops, 1), GRAPH_MAX_HOPS)
    date_from = date.fromisoformat(args.date_from) if args.date_from else None
    date_to = date.fromisoformat(args.date_to) if args.date_to else None

    frontier = {focus.id}
    nodes = {focus.id}
    row_by_id = {}
    pagerank = {}
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        pagerank = load_pagerank(connection)
        for _ in range(hops):
            if not frontier:
                break
            rows = fetch_edge_rows(connection, entity_ids=frontier, date_from=date_from, date_to=date_to)
            next_frontier = set()
            for row in rows:
                row_by_id[row["id"]] = row
                if row["source_id"] in frontier:
                    neighbor = row["target_id"]
                elif row["target_id"] in frontier:
                    neighbor = row["source_id"]
                else:
                    continue
                if neighbor not in nodes:
                    nodes.add(neighbor)
                    next_frontier.add(neighbor)
            frontier = next_frontier

        if len(nodes) > GRAPH_MAX_NEIGHBORHOOD_NODES:
            others = sorted((node for node in nodes if node != focus.id),
                            key=lambda node: (-pagerank.get(node, 0.0), node))
            nodes = {focus.id, *others[:GRAPH_MAX_NEIGHBORHOOD_NODES - 1]}
        rows = [row for row in row_by_id.values()
                if row["source_id"] in nodes and row["target_id"] in nodes]
        entity_ids = {node for row in rows for node in (row["source_id"], row["target_id"])} | {focus.id}
        entity_rows = connection.execute(
            "SELECT id,name,type,description,aliases,pagerank,community_id,wikidata_id FROM entities WHERE id IN ("
            + ",".join("?" for _ in entity_ids) + ")",
            sorted(entity_ids),
        ).fetchall() if entity_ids else []
        community_rows = connection.execute("SELECT id,title FROM communities").fetchall()
    community_titles = {row["id"]: row["title"] for row in community_rows}
    entity_refs = {row["id"]: _entity_ref(row, community_titles) for row in entity_rows}

    edges = aggregate_edges(rows)
    scored_edges = [edge.model_copy(update={"score": edge_score(edge, pagerank, focus_entity_id=focus.id)})
                    for edge in edges]
    scored_edges.sort(key=lambda edge: (-edge.score, edge.source_id, edge.target_id, edge.type))
    total_edges = len(scored_edges)
    selected_edges = scored_edges[:GRAPH_TOP_EDGES]
    evidence = _edge_sources(ctx, selected_edges)
    notes = []
    if args.date_from or args.date_to:
        notes.append("Date filter applied to edges.")
    if args.query and ctx.worker is not None:
        search = hybrid_search(ctx, query=args.query, entities=[focus.name],
                               date_from=args.date_from, date_to=args.date_to, limit=3)
        if search.error is None:
            existing = {source.key for source in evidence}
            evidence.extend(source for source in search.items if source.key not in existing)
        elif search.error != "index_not_ready":
            notes.append("Text evidence search was unavailable.")
    return GraphSearchResult(
        tool="graph_search",
        entity=focus,
        edges=selected_edges,
        evidence=evidence,
        truncated=total_edges > len(selected_edges),
        total_available=total_edges,
        note=" ".join(notes) or None,
    )


def _entity_ref(row, community_titles: dict[int, str | None]) -> EntityRef:
    try:
        aliases = json.loads(row["aliases"]) if row["aliases"] else []
    except (TypeError, ValueError):
        aliases = []
    if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
        aliases = []
    return EntityRef(
        id=row["id"], name=row["name"], type=row["type"], description=row["description"], aliases=aliases,
        pagerank=row["pagerank"], community_id=row["community_id"],
        community_title=community_titles.get(row["community_id"]), wikidata_id=row["wikidata_id"],
    )


def _edge_sources(ctx: ToolContext, edges: list[EdgeRef]) -> list[Source]:
    chunk_ids = list(dict.fromkeys(chunk_id for edge in edges for chunk_id in edge.chunk_ids))
    if not chunk_ids:
        return []
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        rows = load_chunks(connection, chunk_ids)
    score_by_chunk = {chunk_id: edge.score for edge in edges for chunk_id in edge.chunk_ids}
    return [to_source(rows[chunk_id], {"graph": score_by_chunk[chunk_id]})
            for chunk_id in chunk_ids if chunk_id in rows]