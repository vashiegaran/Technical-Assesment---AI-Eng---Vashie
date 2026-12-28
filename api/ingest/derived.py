"""Build a complete derived snapshot after rebuilding the graph.

Snapshot replacement is limited by VectorIndex to 1024 records and additional
text, provenance, and embedding budgets. Exceeding a limit fails the refresh;
records are never silently truncated to fit.

Source identities scan and retain relevant SQLite rows to detect other writers.
This favors correctness over throughput and does not provide a cross-process
transaction spanning SQLite, the vector index, and a caller receiving results.
"""

import json

from api.db import read_connection, write_transaction
from api.graph.summaries import generate_graph_summaries
from api.ingest.summaries import backfill_article_summaries
from api.ingest.vector_index import DerivedRecord


SNAPSHOT_KEY = "graph"


def _graph_identity(connection):
    entities = tuple(tuple(row) for row in connection.execute("SELECT id, name FROM entities ORDER BY id"))
    edges = tuple(tuple(row) for row in connection.execute(
        "SELECT source_id, target_id, COUNT(*) FROM relationships GROUP BY source_id, target_id "
        "ORDER BY source_id, target_id"
    ))
    return entities, edges


def graph_identity(database_path):
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        return _graph_identity(connection)


def _source_identity(connection):
    queries = (
        "SELECT id, status, summary, deletion_requested FROM articles ORDER BY id",
        "SELECT id, article_id FROM chunks ORDER BY id",
        "SELECT id FROM communities ORDER BY id",
        "SELECT id, name, type, description, community_id FROM entities ORDER BY id",
        "SELECT chunk_id, entity_id FROM chunk_entities ORDER BY chunk_id, entity_id",
        "SELECT id, source_id, target_id, type, source, chunk_id FROM relationships ORDER BY id",
        "SELECT id, date, precision, what, importance FROM events ORDER BY id",
        "SELECT event_id, entity_id FROM event_entities ORDER BY event_id, entity_id",
        "SELECT event_id, chunk_id, date_text, reported_date, precision, what FROM event_sources ORDER BY event_id, chunk_id",
    )
    return tuple(tuple(tuple(row) for row in connection.execute(query)) for query in queries)


def source_identity(database_path):
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        return _source_identity(connection)


def build_derived_snapshot(database_path, expected_graph=None, *, include_identity=False):
    """Persist current community summaries and return their derived records.

    The caller must rebuild the graph immediately before this operation and
    exclude other graph rebuilds. SQLite's write lock fences database writers
    while the graph summaries and article/event evidence are collected.
    With expected_graph, pending deletions defer the snapshot and return None.
    """
    with write_transaction(database_path) as connection:
        if expected_graph is not None and connection.execute(
            "SELECT 1 FROM articles WHERE deletion_requested = 1 LIMIT 1"
        ).fetchone():
            return None
        if expected_graph is not None and _graph_identity(connection) != expected_graph:
            raise RuntimeError("Graph changed during rebuild.")
        backfill_article_summaries(connection)
        graph = generate_graph_summaries(database_path)
        connection.executemany(
            "UPDATE communities SET summary = ? WHERE id = ?",
            ((item["summary"], item["community_id"]) for item in graph["communities"]),
        )
        records = []
        articles = connection.execute(
            "SELECT id, summary FROM articles WHERE status = 'completed' "
            "AND deletion_requested = 0 AND summary IS NOT NULL AND length(trim(summary)) > 0 ORDER BY id"
        ).fetchall()
        for article in articles:
            if not article["summary"].strip():
                continue
            chunks = [row[0] for row in connection.execute(
                "SELECT id FROM chunks WHERE article_id = ? ORDER BY id", (article["id"],)
            )]
            records.append(DerivedRecord("article_summary", article["id"], article["summary"],
                                         {"article_ids": [article["id"]], "chunk_ids": chunks}))
        for kind, key in (("entity", "entities"), ("community", "communities")):
            for item in graph[key]:
                provenance = {"article_ids": item["article_ids"], "chunk_ids": item["chunk_ids"],
                              "mentions": item["mentions"], "relationships": item["relationships"]}
                if kind == "entity":
                    provenance["description_source"] = item["description_source"]
                else:
                    provenance["member_ids"] = item["member_ids"]
                records.append(DerivedRecord(kind, str(item[f"{kind}_id"]), item["summary"], provenance))
        events = connection.execute("SELECT id FROM events ORDER BY id").fetchall()
        for event in events:
            evidence = [dict(row) for row in connection.execute(
                "SELECT es.chunk_id, c.article_id, es.reported_date, es.precision, es.what, es.date_text "
                "FROM event_sources es JOIN chunks c ON c.id = es.chunk_id "
                "JOIN articles a ON a.id = c.article_id WHERE es.event_id = ? "
                "AND a.deletion_requested = 0 ORDER BY c.article_id, es.chunk_id", (event["id"],)
            )]
            if not evidence:
                continue
            statements = [{"date": item["reported_date"], "precision": item["precision"],
                           "what": item["what"]} for item in evidence]
            participants = [dict(row) for row in connection.execute(
                "SELECT e.id, e.name FROM event_entities ee JOIN entities e ON e.id = ee.entity_id "
                "WHERE ee.event_id = ? ORDER BY e.id", (event["id"],)
            )]
            records.append(DerivedRecord(
                "event", event["id"], "Participants: " + json.dumps([item["name"] for item in participants], ensure_ascii=False)
                + ". Recorded event reports: " + json.dumps(statements, ensure_ascii=False),
                {"article_ids": sorted({item["article_id"] for item in evidence}),
                 "chunk_ids": sorted({item["chunk_id"] for item in evidence}), "evidence": evidence,
                 "entity_ids": [item["id"] for item in participants]},
            ))
        return (records, _source_identity(connection)) if include_identity else records