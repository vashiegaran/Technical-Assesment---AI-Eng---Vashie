from collections import defaultdict
from datetime import date
import math
import sqlite3
from typing import TypedDict

from api.agents.dates import overlaps, parse_iso_prefix, partial_range
from api.agents.limits import EDGE_EVIDENCE_CHUNKS
from api.tools.types import EdgeRef


class EdgeRow(TypedDict):
    id: str
    source_id: str
    target_id: str
    type: str
    description: str | None
    confidence: float
    occurred_at: str | None
    source: str
    chunk_id: str | None
    article_id: str | None
    published_at: str | None
    source_name: str
    target_name: str


def fetch_edge_rows(
    connection: sqlite3.Connection,
    *,
    entity_ids: set[str] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[EdgeRow]:
    query = (
        "SELECT r.id, r.source_id, r.target_id, r.type, r.description, r.confidence, r.occurred_at, r.source, "
        "r.chunk_id, c.article_id, a.published_at, s.name AS source_name, t.name AS target_name "
        "FROM relationships r JOIN entities s ON s.id = r.source_id JOIN entities t ON t.id = r.target_id "
        "LEFT JOIN chunks c ON c.id = r.chunk_id LEFT JOIN articles a ON a.id = c.article_id "
        "WHERE (r.chunk_id IS NULL OR (a.status = 'completed' AND a.deletion_requested = 0))"
    )
    parameters: list[str] = []
    if entity_ids:
        ids = sorted(entity_ids)
        placeholders = ",".join("?" for _ in ids)
        query += f" AND (r.source_id IN ({placeholders}) OR r.target_id IN ({placeholders}))"
        parameters.extend(ids)
        parameters.extend(ids)
    rows = [dict(row) for row in connection.execute(query, parameters).fetchall()]
    filtered = []
    for row in rows:
        keep, undated = row_in_range(row, date_from, date_to)
        if keep:
            row["undated"] = undated
            filtered.append(row)
    return filtered


def row_in_range(
    row: dict,
    date_from: date | None,
    date_to: date | None,
) -> tuple[bool, bool]:
    if date_from is None and date_to is None:
        return True, False
    occurred_at = row.get("occurred_at")
    if occurred_at is not None:
        return overlaps(partial_range(occurred_at), date_from, date_to), False
    published = parse_iso_prefix(row.get("published_at"))
    if published is not None:
        return (date_from is None or published >= date_from) and (date_to is None or published <= date_to), False
    return True, True


def aggregate_edges(rows: list[dict]) -> list[EdgeRef]:
    grouped: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        grouped[(row["source_id"], row["target_id"], row["type"])].append(row)

    edges = []
    for (source_id, target_id, relation_type), group in grouped.items():
        ordered = sorted(group, key=lambda row: (-row["confidence"], row.get("chunk_id") or ""))
        best = ordered[0]
        chunk_ids = list(dict.fromkeys(row["chunk_id"] for row in ordered if row.get("chunk_id")))
        occurred = sorted(row["occurred_at"] for row in group if row.get("occurred_at"))
        edges.append(EdgeRef(
            source_id=source_id,
            target_id=target_id,
            source_name=best["source_name"],
            target_name=best["target_name"],
            type=relation_type,
            description=best.get("description"),
            confidence=sum(float(row["confidence"]) for row in group) / len(group),
            weight=len(group),
            article_count=len({row["article_id"] for row in group if row.get("article_id")}),
            occurred_at=occurred[0] if occurred else None,
            undated=all(bool(row.get("undated", False)) for row in group),
            origin="wikidata" if all(row["source"] == "wikidata" for row in group) else "archive",
            chunk_ids=chunk_ids[:EDGE_EVIDENCE_CHUNKS],
        ))
    return edges


def load_pagerank(connection: sqlite3.Connection) -> dict[str, float]:
    return {row["id"]: float(row["pagerank"]) for row in connection.execute("SELECT id, pagerank FROM entities")}


def edge_score(edge: EdgeRef, pagerank: dict[str, float], *, focus_entity_id: str | None = None) -> float:
    maximum = max(pagerank.values(), default=0.0)
    if maximum <= 0:
        normalized_source = normalized_target = 0.0
    else:
        normalized_source = pagerank.get(edge.source_id, 0.0) / maximum
        normalized_target = pagerank.get(edge.target_id, 0.0) / maximum
    score = edge.confidence * math.log1p(edge.weight) * (normalized_source + normalized_target) / 2
    if edge.origin == "wikidata":
        score *= 0.5
    if focus_entity_id and focus_entity_id in {edge.source_id, edge.target_id}:
        score *= 1.5
    return score