from pathlib import Path
import json

from api.config import DATABASE_PATH
from api.db import read_connection


ARTICLE_STATUSES = frozenset({"pending", "processing", "completed", "failed"})


def get_health(*, database_path: Path = DATABASE_PATH) -> dict:
    with read_connection(database_path) as connection:
        counts = {
            name: connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("articles", "chunks", "entities", "relationships", "communities")
        }
        queue = {status: 0 for status in ARTICLE_STATUSES}
        for row in connection.execute("SELECT status, COUNT(*) AS count FROM articles GROUP BY status"):
            queue[row["status"]] = row["count"]
        provider = connection.execute("SELECT value FROM settings WHERE key = ?", ("llm_provider",)).fetchone()
    return {
        "status": "ok", "provider": provider["value"] if provider else None,
        "counts": counts, "queue": queue,
        "capabilities": {"upload": True, "graph": True, "query": False, "history": False, "settings": False},
    }


def list_documents(
    *, database_path: Path = DATABASE_PATH, status: str | None = None, search: str | None = None,
    limit: int = 50, offset: int = 0
) -> dict:
    if status is not None and status not in ARTICLE_STATUSES:
        raise ValueError("Invalid article status.")
    if search is not None and (not isinstance(search, str) or len(search) > 200):
        raise ValueError("Search must be 200 characters or fewer.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("Offset must be a non-negative integer.")
    clauses = []
    parameters = []
    if status:
        clauses.append("a.status = ?")
        parameters.append(status)
    if search:
        clauses.append("(a.title LIKE ? OR COALESCE(a.publisher, '') LIKE ?)")
        pattern = f"%{search}%"
        parameters.extend((pattern, pattern))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with read_connection(database_path) as connection:
        total = connection.execute(f"SELECT COUNT(*) FROM articles a {where}", tuple(parameters)).fetchone()[0]
        rows = connection.execute(
            f"""SELECT a.id, a.title, a.url, a.source_kind, a.publisher, a.published_at, a.media_type, a.status,
                       a.error, a.ingestion_stage, a.deletion_requested, a.created_at,
                       (SELECT COUNT(*) FROM chunks c WHERE c.article_id = a.id) AS chunk_count,
                       (SELECT COUNT(DISTINCT ce.entity_id) FROM chunks c
                        JOIN chunk_entities ce ON ce.chunk_id = c.id WHERE c.article_id = a.id) AS entity_count
                FROM articles a {where} ORDER BY a.created_at DESC, a.id ASC LIMIT ? OFFSET ?""",
            (*parameters, limit, offset),
        ).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            item["deletion_requested"] = bool(item["deletion_requested"])
            if item["status"] == "completed":
                item["ingestion_stage"] = None
        if items:
            placeholders = ",".join("?" for _ in items)
            representatives = connection.execute(
                f"""SELECT article_id, id, name, type, wikidata_id, image_url FROM (
                    SELECT c.article_id, e.id, e.name, e.type, e.wikidata_id, e.image_url,
                           ROW_NUMBER() OVER (
                               PARTITION BY c.article_id
                               ORDER BY COUNT(*) DESC, e.pagerank DESC, e.id ASC
                           ) AS rank
                    FROM chunks c JOIN chunk_entities ce ON ce.chunk_id = c.id
                    JOIN entities e ON e.id = ce.entity_id
                    WHERE c.article_id IN ({placeholders})
                    GROUP BY c.article_id, e.id
                ) WHERE rank = 1""",
                tuple(item["id"] for item in items),
            ).fetchall()
            by_article = {row["article_id"]: {key: row[key] for key in row.keys() if key != "article_id"}
                          for row in representatives}
            for item in items:
                item["main_entity"] = by_article.get(item["id"])
    return {"items": items, "total": total}


def get_graph(*, database_path: Path = DATABASE_PATH, limit: int = 300) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 300:
        raise ValueError("Limit must be between 1 and 300.")
    with read_connection(database_path) as connection:
        rows = connection.execute(
            "SELECT id, name, type, description, pagerank, community_id, wikidata_id, image_url FROM entities ORDER BY pagerank DESC, id LIMIT ?",
            (limit,),
        ).fetchall()
        nodes = [dict(row) for row in rows]
        for node in nodes:
            cached = connection.execute("SELECT payload FROM wikidata_cache WHERE query = ? AND wikidata_id = ?", (f"entity:{node['id']}", node["wikidata_id"])).fetchone()
            if cached and cached["payload"]:
                try:
                    node["wikimedia"] = json.loads(cached["payload"])
                except (TypeError, ValueError):
                    node["wikimedia"] = None
        ids = {node["id"] for node in nodes}
        links = []
        for row in connection.execute(
            "SELECT source_id, target_id, type, COUNT(*) AS weight, AVG(confidence) AS confidence "
            "FROM relationships GROUP BY source_id, target_id, type"
        ):
            if row["source_id"] in ids and row["target_id"] in ids:
                links.append({"source": row["source_id"], "target": row["target_id"], "types": [row["type"]],
                              "weight": row["weight"], "confidence": row["confidence"]})
        communities = []
        for row in connection.execute(
            """SELECT c.id, c.title, c.size, e.id AS entity_id, e.name AS entity_name,
                      e.type AS entity_type, e.wikidata_id AS entity_wikidata_id, e.image_url AS entity_image_url
               FROM communities c LEFT JOIN entities e ON e.id = (
                   SELECT id FROM entities WHERE community_id = c.id ORDER BY pagerank DESC, id ASC LIMIT 1
               ) ORDER BY c.id"""
        ):
            community = {key: row[key] for key in ("id", "title", "size")}
            community["main_entity"] = ({key: row[f"entity_{key}"] for key in
                                          ("id", "name", "type", "wikidata_id", "image_url")}
                                         if row["entity_id"] is not None else None)
            communities.append(community)
    return {"nodes": nodes, "links": links, "communities": communities, "algorithm": None}