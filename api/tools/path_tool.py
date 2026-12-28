from datetime import date
from itertools import islice
import math
from typing import Any

import networkx as nx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from api.agents.dates import parse_iso_prefix
from api.agents.limits import PATH_CANDIDATES, PATH_DEFAULT_HOPS, PATH_K, PATH_MAX_HOPS
from api.db import read_connection
from api.tools.common import ToolContext
from api.tools.edges import aggregate_edges, edge_score, fetch_edge_rows, load_pagerank
from api.tools.entities import resolve_entity_name
from api.tools.graph_tool import _edge_sources, _entity_ref
from api.tools.types import EntityRef, PathResult, PathSearchResult


class PathSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)
    max_hops: int = Field(default=PATH_DEFAULT_HOPS, strict=True)
    k: int = Field(default=PATH_K, strict=True)
    date_from: str | None = None
    date_to: str | None = None

    @field_validator("source", "target")
    @classmethod
    def trim_names(cls, value: str) -> str:
        return value.strip()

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

    @model_validator(mode="after")
    def validate_date_order(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


def path_search(ctx: ToolContext, **raw_args: Any) -> PathSearchResult:
    try:
        args = PathSearchArgs.model_validate(raw_args)
    except ValidationError:
        return PathSearchResult(tool="path_search", error="invalid_arguments")
    source_entity = resolve_entity_name(ctx, args.source)
    target_entity = resolve_entity_name(ctx, args.target)
    if source_entity is None and target_entity is None:
        return PathSearchResult(tool="path_search", error="entity_not_found")
    if source_entity is None:
        return PathSearchResult(tool="path_search", note=f"Could not find entity: {args.source}")
    if target_entity is None:
        return PathSearchResult(tool="path_search", note=f"Could not find entity: {args.target}")
    if source_entity.id == target_entity.id:
        return PathSearchResult(tool="path_search", source=source_entity, target=target_entity,
                                note="Source and target are the same entity.")

    max_hops = min(max(args.max_hops, 1), PATH_MAX_HOPS)
    k = min(max(args.k, 1), 5)
    date_from = date.fromisoformat(args.date_from) if args.date_from else None
    date_to = date.fromisoformat(args.date_to) if args.date_to else None
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        rows = fetch_edge_rows(connection, date_from=date_from, date_to=date_to)
        pagerank = load_pagerank(connection)
        community_rows = connection.execute("SELECT id,title FROM communities").fetchall()
        community_titles = {row["id"]: row["title"] for row in community_rows}

    edges = aggregate_edges(rows)
    edges = [edge.model_copy(update={"score": edge_score(edge, pagerank)}) for edge in edges]
    graph = nx.Graph()
    graph.add_nodes_from(pagerank)
    for edge in edges:
        cost = 0.6 if edge.origin == "wikidata" else 1.1 - edge.confidence
        pair = graph.get_edge_data(edge.source_id, edge.target_id)
        if pair is None:
            graph.add_edge(edge.source_id, edge.target_id, cost=cost, edges=[edge])
        else:
            pair["edges"].append(edge)
            pair["cost"] = min(pair["cost"], cost)

    note = f"No path found within {max_hops} hops (date range applied)."
    if source_entity.id not in graph or target_entity.id not in graph:
        return PathSearchResult(tool="path_search", source=source_entity, target=target_entity, note=note)
    try:
        raw_paths = list(islice(nx.shortest_simple_paths(
            graph, source_entity.id, target_entity.id, weight="cost"), PATH_CANDIDATES))
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return PathSearchResult(tool="path_search", source=source_entity, target=target_entity, note=note)

    entity_refs = {source_entity.id: source_entity, target_entity.id: target_entity}
    for edge in edges:
        if edge.source_id not in entity_refs:
            entity_refs[edge.source_id] = _lookup_entity(ctx, edge.source_id, community_titles)
        if edge.target_id not in entity_refs:
            entity_refs[edge.target_id] = _lookup_entity(ctx, edge.target_id, community_titles)

    path_results = []
    for node_ids in raw_paths:
        hops = len(node_ids) - 1
        if hops < 1 or hops > max_hops:
            continue
        path_edges = []
        for left, right in zip(node_ids, node_ids[1:]):
            pair_edges = graph[left][right]["edges"]
            chosen = max(pair_edges, key=lambda edge: (edge.score, edge.confidence, edge.type))
            path_edges.append(chosen.model_copy(update={"on_path": True}))
        score = sum(edge.score for edge in path_edges) / len(path_edges) / math.sqrt(hops)
        path_results.append(PathResult(nodes=[entity_refs[node_id] for node_id in node_ids], edges=path_edges,
                                       hops=hops, score=score))
    path_results.sort(key=lambda path: (-path.score, path.hops))
    selected_paths = path_results[:k]
    evidence = _edge_sources(ctx, [edge for path in selected_paths for edge in path.edges])
    return PathSearchResult(
        tool="path_search", source=source_entity, target=target_entity, paths=selected_paths, evidence=evidence,
        truncated=len(path_results) > k, total_available=len(path_results),
        note=None if selected_paths else note,
    )


def _lookup_entity(ctx: ToolContext, entity_id: str, community_titles: dict[int, str | None]) -> EntityRef:
    with read_connection(ctx.database_path) as connection:
        row = connection.execute(
            "SELECT id,name,type,description,aliases,pagerank,community_id,wikidata_id FROM entities WHERE id=?",
            (entity_id,),
        ).fetchone()
    return _entity_ref(row, community_titles)