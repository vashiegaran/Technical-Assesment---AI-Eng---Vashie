from collections.abc import Mapping
from pathlib import Path
import json
import os

from api.config import DATABASE_PATH, PROVIDER_KEYS, PROVIDER_MODELS
from api.db import read_connection, write_transaction
from api.graph.summaries import generate_entity_summaries


ARTICLE_STATUSES = frozenset({"pending", "processing", "completed", "failed"})
EDITABLE_SETTINGS = ("llm_provider", "llm_model", "llm_model_fast", "top_k", "graph_hops", "use_wikidata", "use_reranker")
SETTING_RANGES = {"top_k": (1, 20), "graph_hops": (1, 3)}
BOOLEAN_SETTINGS = ("use_wikidata", "use_reranker")


def provider_availability(environment: Mapping[str, str] | None = None) -> dict[str, bool]:
    environment = os.environ if environment is None else environment
    return {provider: provider == "mock" or bool(environment.get(PROVIDER_KEYS[provider], "").strip())
            for provider in PROVIDER_MODELS}


def get_settings(*, database_path: Path = DATABASE_PATH, environment: Mapping[str, str] | None = None) -> dict:
    with read_connection(database_path) as connection:
        stored = dict(connection.execute("SELECT key, value FROM settings").fetchall())
    return {"values": {key: stored[key] for key in EDITABLE_SETTINGS if key in stored},
            "available_providers": provider_availability(environment)}


def update_settings(updates: object, *, database_path: Path = DATABASE_PATH,
                    environment: Mapping[str, str] | None = None) -> dict:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("Settings must be a non-empty object.")
    unknown = sorted(str(key) for key in updates if key not in EDITABLE_SETTINGS)
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(unknown)}.")
    current = get_settings(database_path=database_path, environment=environment)
    previous = current["values"]
    cleaned: dict[str, str] = {}
    for key, value in updates.items():
        if key == "llm_provider":
            if value not in PROVIDER_MODELS:
                raise ValueError("Unknown provider.")
            if not current["available_providers"][value]:
                raise ValueError("Provider has no API key configured.")
            cleaned[key] = value
        elif key in ("llm_model", "llm_model_fast"):
            if not isinstance(value, str) or not value.strip() or len(value) > 100:
                raise ValueError(f"{key} must be 1 to 100 characters.")
            cleaned[key] = value.strip()
        elif key in SETTING_RANGES:
            low, high = SETTING_RANGES[key]
            try:
                number = int(value) if not isinstance(value, bool) else None
            except (TypeError, ValueError):
                number = None
            if number is None or not low <= number <= high:
                raise ValueError(f"{key} must be an integer from {low} to {high}.")
            cleaned[key] = str(number)
        else:
            text = str(value).lower() if isinstance(value, (bool, str)) else ""
            if text not in ("true", "false"):
                raise ValueError(f"{key} must be true or false.")
            cleaned[key] = text
    provider = cleaned.get("llm_provider", previous.get("llm_provider"))
    if provider != previous.get("llm_provider"):
        # Models belong to a provider; keep any the caller changed, otherwise reset to the new provider's defaults.
        strong, fast = PROVIDER_MODELS[provider]
        if cleaned.get("llm_model", previous.get("llm_model")) == previous.get("llm_model"):
            cleaned["llm_model"] = strong
        if cleaned.get("llm_model_fast", previous.get("llm_model_fast")) == previous.get("llm_model_fast"):
            cleaned["llm_model_fast"] = fast
    with write_transaction(database_path) as connection:
        connection.executemany("INSERT INTO settings (key, value) VALUES (?, ?) "
                               "ON CONFLICT(key) DO UPDATE SET value = excluded.value", cleaned.items())
    return get_settings(database_path=database_path, environment=environment)


def get_document(article_id: str, *, database_path: Path = DATABASE_PATH) -> dict | None:
    with read_connection(database_path) as connection:
        row = connection.execute(
            "SELECT id, title, url, source_kind, publisher, published_at, media_type, status, "
            "ingestion_stage, deletion_requested, created_at, summary, clean_text "
            "FROM articles WHERE id = ?", (article_id,),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["deletion_requested"] = bool(result["deletion_requested"])
    if result["status"] == "completed":
        result["ingestion_stage"] = None
    return result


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
        "capabilities": {"upload": True, "graph": True, "query": True, "history": True, "settings": True},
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
        connection.execute("BEGIN")
        rows = connection.execute(
            "SELECT id, name, type, description, pagerank, community_id, wikidata_id, image_url FROM entities ORDER BY pagerank DESC, id LIMIT ?",
            (limit,),
        ).fetchall()
        nodes = [dict(row) for row in rows]
        entity_types = {node["id"]: node["type"] for node in nodes}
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
                if row["type"] in {entity_types[row["source_id"]], entity_types[row["target_id"]]}:
                    continue
                links.append({"source": row["source_id"], "target": row["target_id"], "types": [row["type"]],
                              "weight": row["weight"], "confidence": row["confidence"]})
        communities = []
        for row in connection.execute(
            """SELECT c.id, c.title, c.size, c.summary, e.id AS entity_id, e.name AS entity_name,
                      e.type AS entity_type, e.wikidata_id AS entity_wikidata_id, e.image_url AS entity_image_url
               FROM communities c LEFT JOIN entities e ON e.id = (
                   SELECT id FROM entities WHERE community_id = c.id ORDER BY pagerank DESC, id ASC LIMIT 1
               ) ORDER BY c.id"""
        ):
            community = {key: row[key] for key in ("id", "title", "size", "summary")}
            community["member_names"] = []
            community["member_count"] = 0
            community["main_entity"] = ({key: row[f"entity_{key}"] for key in
                                          ("id", "name", "type", "wikidata_id", "image_url")}
                                         if row["entity_id"] is not None else None)
            communities.append(community)
        communities_by_id = {community["id"]: community for community in communities}
        for row in connection.execute(
            """SELECT community_id, name, member_count FROM (
                   SELECT community_id, name, COUNT(*) OVER (PARTITION BY community_id) AS member_count,
                          ROW_NUMBER() OVER (PARTITION BY community_id ORDER BY id) AS position
                   FROM entities WHERE community_id IS NOT NULL
               ) WHERE position <= 50 ORDER BY community_id, position"""
        ):
            community = communities_by_id.get(row["community_id"])
            if community is not None:
                community["member_names"].append(row["name"])
                community["member_count"] = row["member_count"]
        algorithm = connection.execute("SELECT value FROM settings WHERE key = 'community_algorithm'").fetchone()
        return {"nodes": nodes, "links": links, "communities": communities, "algorithm": algorithm[0] if algorithm else None}


def get_entity_summary(entity_id: str, *, database_path: Path = DATABASE_PATH) -> dict | None:
    return next((item for item in generate_entity_summaries(database_path, include_excerpts=True)
                 if item["entity_id"] == entity_id), None)


def list_events(*, database_path: Path = DATABASE_PATH, start_date=None, end_date=None,
                search: str | None = None, entity_id: str | None = None, article_id: str | None = None,
                limit: int = 20, offset: int = 0) -> dict:
    if start_date and end_date and start_date > end_date:
        raise ValueError("Start date must not be after end date.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100.")
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 1000000:
        raise ValueError("Offset must be between 0 and 1000000.")
    for value in (search, entity_id, article_id):
        if value is not None and (not isinstance(value, str) or len(value) > 200):
            raise ValueError("Filters must be 200 characters or fewer.")
    clauses, parameters = [], []
    if start_date:
        clauses.append("(CASE e.precision WHEN 'year' THEN e.date || '-12-31' WHEN 'month' THEN e.date || '-31' ELSE e.date END) >= ?")
        parameters.append(start_date.isoformat())
    if end_date:
        clauses.append("(CASE e.precision WHEN 'year' THEN e.date || '-01-01' WHEN 'month' THEN e.date || '-01' ELSE e.date END) <= ?")
        parameters.append(end_date.isoformat())
    if search:
        clauses.append("instr(lower(e.what), lower(?)) > 0")
        parameters.append(search)
    if entity_id:
        clauses.append("EXISTS (SELECT 1 FROM event_entities ee WHERE ee.event_id = e.id AND ee.entity_id = ?)")
        parameters.append(entity_id)
    if article_id:
        clauses.append("EXISTS (SELECT 1 FROM event_sources es JOIN chunks c ON c.id = es.chunk_id WHERE es.event_id = e.id AND c.article_id = ?)")
        parameters.append(article_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        total = connection.execute(f"SELECT COUNT(*) FROM events e {where}", parameters).fetchone()[0]
        rows = connection.execute(
            f"SELECT e.id, e.date, e.precision, e.what, e.importance, e.source_count, e.article_count "
            f"FROM events e {where} ORDER BY e.date DESC, e.id ASC LIMIT ? OFFSET ?",
            (*parameters, limit, offset),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            participants = connection.execute(
                "SELECT en.id, en.name, en.type FROM event_entities ee JOIN entities en ON en.id = ee.entity_id "
                "WHERE ee.event_id = ? ORDER BY en.name COLLATE NOCASE, en.id LIMIT 21", (item["id"],)
            ).fetchall()
            sources = connection.execute(
                "SELECT a.id AS article_id, a.title AS article_title, a.url AS article_url, "
                "c.id AS chunk_id, c.position AS chunk_position, substr(c.text, 1, 2000) AS excerpt, "
                "length(c.text) > 2000 AS excerpt_truncated, es.date_text, es.reported_date, "
                "es.precision, es.what FROM event_sources es JOIN chunks c ON c.id = es.chunk_id "
                "JOIN articles a ON a.id = c.article_id WHERE es.event_id = ? "
                "ORDER BY a.title COLLATE NOCASE, a.id, c.position, c.id LIMIT 21", (item["id"],)
            ).fetchall()
            item["participants"] = [dict(participant) for participant in participants[:20]]
            item["participants_truncated"] = len(participants) > 20
            item["sources"] = [dict(source) for source in sources[:20]]
            item["sources_truncated"] = len(sources) > 20
            items.append(item)
    return {"items": items, "total": total, "limit": limit, "offset": offset}