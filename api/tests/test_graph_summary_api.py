from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.db import write_transaction
from api.graph.summaries import generate_graph_summaries
from api.main import create_app


class GraphSummaryApiTests(unittest.TestCase):
    def setUp(self):
        dns_guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        dns_guard.start()
        self.addCleanup(dns_guard.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "app.db"
        self.client = TestClient(create_app(database_path=self.path, enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_graph_uses_persisted_summary_and_bounded_members_independent_of_node_limit(self):
        with write_transaction(self.path) as connection:
            connection.executemany("INSERT INTO communities (id, title, summary, size) VALUES (?, ?, ?, ?)",
                                   [(1, "Group", "Stored summary", 53), (2, "Empty", None, 0)])
            connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type, community_id) VALUES (?, ?, ?, 'COMPANY', 1)",
                [(f"e{number:02}", f"Name {number:02}", f"name {number:02}") for number in range(53)],
            )
        graph = self.client.get("/api/graph", params={"limit": 1}).json()
        self.assertEqual(len(graph["nodes"]), 1)
        group, empty = graph["communities"]
        self.assertEqual(group["summary"], "Stored summary")
        self.assertEqual(group["member_count"], 53)
        self.assertEqual(group["member_names"], [f"Name {number:02}" for number in range(50)])
        self.assertEqual((empty["summary"], empty["member_names"], empty["member_count"]), (None, [], 0))

    def test_entity_summary_matches_generator_and_excludes_deletion_requested_evidence(self):
        with write_transaction(self.path) as connection:
            connection.execute("INSERT INTO communities (id) VALUES (1)")
            connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type, description, community_id) VALUES (?, ?, ?, 'COMPANY', ?, 1)",
                [("a", "Alpha", "alpha", "  Unattributed  description  "), ("b", "Beta", "beta", None)],
            )
            connection.executemany(
                "INSERT INTO articles (id, title, media_type, file_path, deletion_requested) VALUES (?, ?, 'text/plain', 'unused', ?)",
                [("active", "Active", 0), ("deleting", "Deleting", 1)],
            )
            connection.executemany(
                "INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, ?, 0, 'Alpha expanded its plant.', 1)",
                [("c1", "active"), ("c2", "deleting")],
            )
            connection.executemany("INSERT INTO chunk_entities (chunk_id, entity_id) VALUES (?, 'a')", [("c1",), ("c2",)])
            connection.executemany(
                "INSERT INTO relationships (id, source_id, target_id, type, confidence, source, chunk_id) VALUES (?, 'a', 'b', 'RELATED_TO', 0.8, 'llm', ?)",
                [("r1", "c1"), ("r2", "c2")],
            )
        response = self.client.get("/api/graph/entities/a/summary")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), generate_graph_summaries(self.path, include_excerpts=True)["entities"][0])
        self.assertEqual(response.json()["article_ids"], ["active"])
        self.assertEqual(response.json()["description_source"], "unknown")
        self.assertEqual(response.json()["mentions"][0]["article_title"], "Active")
        self.assertEqual(response.json()["mentions"][0]["excerpt"], "Alpha expanded its plant.")
        self.assertEqual(response.json()["relationships"][0]["source_name"], "Alpha")
        self.assertEqual(response.json()["relationships"][0]["target_name"], "Beta")
        self.assertNotIn("deleting", response.text)
        self.assertEqual(self.client.get("/api/graph/entities/missing/summary").status_code, 404)