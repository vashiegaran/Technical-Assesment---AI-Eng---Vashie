"""Deterministic, extractive graph summaries from a consistent SQLite snapshot.

Descriptions and relationship types are stored data, not verified claims. Source
excerpts are opt-in and bounded. Summaries are not persisted.
"""

from collections import defaultdict
from pathlib import Path
import json

from api.db import read_connection


MAX_ENTITY_EVIDENCE = 5
MAX_ENTITY_RELATIONSHIPS = 5
MAX_COMMUNITY_EVIDENCE = 10
MAX_COMMUNITY_RELATIONSHIPS = 10
MAX_DESCRIPTION_LENGTH = 500


def _select_evidence(items: list[dict], limit: int) -> list[dict]:
    unique = {(item["article_id"], item["chunk_id"], item.get("entity_id", "")): item for item in items}
    ordered = [unique[key] for key in sorted(unique)]
    first, rest, seen = [], [], set()
    for item in ordered:
        target = rest if item["article_id"] in seen else first
        target.append(item)
        seen.add(item["article_id"])
    return (first + rest)[:limit]


def _ids(evidence: list[dict]) -> tuple[list[str], list[str]]:
    return (sorted({item["chunk_id"] for item in evidence}),
            sorted({item["article_id"] for item in evidence}))


def _select_relationships(items: list[dict], limit: int) -> list[dict]:
    first, rest, seen = [], [], set()
    for item in items:
        target = rest if item["article_id"] in seen else first
        target.append(item)
        seen.add(item["article_id"])
    return (first + rest)[:limit]


def _sources(mentions: list[dict], relationships: list[dict]) -> list[dict]:
    return mentions + [
        {"chunk_id": item["chunk_id"], "article_id": item["article_id"]}
        for item in relationships if item["chunk_id"] is not None
    ]


def _relationship_text(relationships: list[dict], entities: dict) -> str:
    records = [{"source": entities[item["source_id"]]["name"], "type": item["type"],
                "target": entities[item["target_id"]]["name"]} for item in relationships]
    return json.dumps(records, ensure_ascii=False)


def generate_graph_summaries(database_path: Path, *, include_excerpts: bool = False) -> dict:
    """Return entity and community extractive summaries from one read snapshot.

    Entity mentions and relationship rows carry their own source IDs; aggregate
    IDs are only a navigation union, not citations for descriptions or every
    member. Descriptions have unknown provenance. Article evidence is bounded,
    prioritizes distinct articles, and excludes deletion-requested articles.
    Excerpts are included only for an entity details request. Results can become
    stale as soon as the read transaction ends.
    """
    with read_connection(Path(database_path)) as connection:
        connection.execute("BEGIN")
        entities = connection.execute(
            "SELECT id, name, type, description, community_id FROM entities ORDER BY id"
        ).fetchall()
        communities = connection.execute("SELECT id FROM communities ORDER BY id").fetchall()
        excerpt_columns = ("substr(c.text, 1, 1200) AS excerpt, length(c.text) > 1200 AS excerpt_truncated "
                           if include_excerpts else "NULL AS excerpt, 0 AS excerpt_truncated ")
        mentions = connection.execute(
            "SELECT ce.entity_id, c.id AS chunk_id, c.article_id, c.position AS chunk_position, "
            "a.title AS article_title, a.url AS article_url, a.publisher, a.published_at, "
            + excerpt_columns +
            "FROM chunk_entities ce "
            "JOIN chunks c ON c.id = ce.chunk_id JOIN articles a ON a.id = c.article_id "
            "WHERE a.deletion_requested = 0 ORDER BY ce.entity_id, c.article_id, c.id"
        ).fetchall()
        relationships = connection.execute(
            "SELECT r.id, r.source_id, r.target_id, r.type, r.confidence, r.source, r.chunk_id, c.article_id, "
            "c.position AS chunk_position, a.title AS article_title, a.url AS article_url, "
            "a.publisher, a.published_at, source.type AS source_type, target.type AS target_type, "
            + excerpt_columns +
            "FROM relationships r JOIN entities source ON source.id = r.source_id "
            "JOIN entities target ON target.id = r.target_id LEFT JOIN chunks c ON c.id = r.chunk_id "
            "LEFT JOIN articles a ON a.id = c.article_id "
            "WHERE r.chunk_id IS NULL OR (c.id IS NOT NULL AND a.deletion_requested = 0) "
            "ORDER BY r.id"
        ).fetchall()

    by_id = {row["id"]: row for row in entities}
    mentions_by_entity = defaultdict(list)
    for row in mentions:
        mentions_by_entity[row["entity_id"]].append({
            key: row[key] for key in ("chunk_id", "article_id", "chunk_position", "article_title", "article_url",
                                       "publisher", "published_at", "excerpt", "excerpt_truncated")
        })
    relations_by_entity = defaultdict(list)
    relations_by_community = defaultdict(list)
    for row in relationships:
        if row["source_id"] not in by_id or row["target_id"] not in by_id:
            continue
        relation = dict(row)
        relation["source_name"] = by_id[row["source_id"]]["name"]
        relation["target_name"] = by_id[row["target_id"]]["name"]
        relations_by_entity[row["source_id"]].append(relation)
        relations_by_entity[row["target_id"]].append(relation)
        source_community = by_id[row["source_id"]]["community_id"]
        if source_community is not None and source_community == by_id[row["target_id"]]["community_id"]:
            relations_by_community[source_community].append(relation)

    entity_results = []
    members_by_community = defaultdict(list)
    for row in entities:
        evidence = _select_evidence(mentions_by_entity[row["id"]], MAX_ENTITY_EVIDENCE)
        relations = _select_relationships(relations_by_entity[row["id"]], MAX_ENTITY_RELATIONSHIPS)
        chunk_ids, article_ids = _ids(_sources(evidence, relations))
        description = row["description"]
        if description:
            description = " ".join(description.split())[:MAX_DESCRIPTION_LENGTH] or None
        summary = f"Extractive entity record: {json.dumps(row['name'], ensure_ascii=False)} ({row['type']})."
        if description:
            summary += f" Stored description (unattributed): {json.dumps(description, ensure_ascii=False)}."
        summary += f" {len(evidence)} selected mention(s); {len(relations)} recorded relationship(s)."
        if relations:
            summary += f" Recorded relationships: {_relationship_text(relations, by_id)}."
        item = {
            "entity_id": row["id"], "name": row["name"], "type": row["type"],
            "description": description, "description_source": "unknown",
            "community_id": row["community_id"], "summary": summary,
            "mentions": evidence, "relationships": relations,
            "chunk_ids": chunk_ids, "article_ids": article_ids,
        }
        entity_results.append(item)
        if row["community_id"] is not None:
            members_by_community[row["community_id"]].append(item)

    community_results = []
    for row in communities:
        members = members_by_community[row["id"]]
        evidence = _select_evidence(
            [dict(mention, entity_id=member["entity_id"]) for member in members
             for mention in member["mentions"]], MAX_COMMUNITY_EVIDENCE,
        )
        relations = _select_relationships(relations_by_community[row["id"]], MAX_COMMUNITY_RELATIONSHIPS)
        chunk_ids, article_ids = _ids(_sources(evidence, relations))
        names = [member["name"] for member in members]
        summary = (f"Extractive community record. Members: {json.dumps(names, ensure_ascii=False)}. "
                   f"{len(evidence)} selected member mention(s); "
                   f"{len(relations)} recorded internal relationship(s).")
        if relations:
            summary += f" Recorded internal relationships: {_relationship_text(relations, by_id)}."
        community_results.append({
            "community_id": row["id"], "member_ids": [member["entity_id"] for member in members],
            "member_names": names, "summary": summary, "mentions": evidence,
            "relationships": relations, "chunk_ids": chunk_ids, "article_ids": article_ids,
        })
    return {"entities": entity_results, "communities": community_results}


def generate_entity_summaries(database_path: Path, *, include_excerpts: bool = False) -> list[dict]:
    """Return entity summaries from a read-only snapshot."""
    return generate_graph_summaries(database_path, include_excerpts=include_excerpts)["entities"]


def generate_community_summaries(database_path: Path) -> list[dict]:
    """Return community summaries from a read-only snapshot."""
    return generate_graph_summaries(database_path)["communities"]