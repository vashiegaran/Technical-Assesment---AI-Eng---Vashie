from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.db import read_connection
from api.tests.agent_fixtures import build_fixture_db
from api.tools.edges import aggregate_edges, edge_score, fetch_edge_rows, row_in_range
from api.tools.types import EdgeRef


class EdgeToolTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    def test_fetch_filters_deleted_data_and_applies_date_fallback(self):
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            rows = fetch_edge_rows(connection, date_from=date(2025, 1, 1), date_to=date(2025, 12, 31))
            all_rows = fetch_edge_rows(connection)
        self.assertNotIn("r1", {row["id"] for row in rows})
        self.assertIn("r2", {row["id"] for row in rows})
        self.assertIn("r3", {row["id"] for row in rows})
        self.assertIn("r6", {row["id"] for row in rows})
        self.assertIn("r5", {row["id"] for row in rows})
        self.assertTrue(next(row for row in rows if row["id"] == "r5")["undated"])
        self.assertTrue(next(row for row in all_rows if row["id"] == "r5")["undated"] is False)
        self.assertEqual(row_in_range({"occurred_at": None, "published_at": None}, date(2025, 1, 1), None),
                         (True, True))

    def test_aggregate_confidence_weight_origin_and_evidence(self):
        rows = [
            {"source_id": "a", "target_id": "b", "type": "LINKS", "source_name": "A", "target_name": "B",
             "confidence": 0.8, "description": "lower", "article_id": "d1", "chunk_id": "c2", "source": "llm",
             "occurred_at": None, "undated": False},
            {"source_id": "a", "target_id": "b", "type": "LINKS", "source_name": "A", "target_name": "B",
             "confidence": 0.9, "description": "higher", "article_id": "d2", "chunk_id": "c1", "source": "llm",
             "occurred_at": "2025-01", "undated": False},
            {"source_id": "a", "target_id": "b", "type": "LINKS", "source_name": "A", "target_name": "B",
             "confidence": 0.7, "description": "lower", "article_id": "d2", "chunk_id": "c3", "source": "llm",
             "occurred_at": "2024", "undated": True},
        ]
        edge = aggregate_edges(rows)[0]
        self.assertAlmostEqual(edge.confidence, 0.8)
        self.assertEqual(edge.weight, 3)
        self.assertEqual(edge.article_count, 2)
        self.assertEqual(edge.description, "higher")
        self.assertEqual(edge.occurred_at, "2024")
        self.assertEqual(edge.chunk_ids, ["c1", "c2"])
        self.assertFalse(edge.undated)
        self.assertEqual(edge.origin, "archive")

    def test_edge_scoring_applies_wikidata_and_focus_factors(self):
        edge = EdgeRef(source_id="a", target_id="b", source_name="A", target_name="B", type="LINKS",
                       confidence=0.8, weight=3, article_count=2)
        scores = {"a": 1.0, "b": 0.5}
        base = edge_score(edge, scores)
        self.assertAlmostEqual(edge_score(edge, scores, focus_entity_id="a"), base * 1.5)
        wikidata = edge.model_copy(update={"origin": "wikidata"})
        self.assertAlmostEqual(edge_score(wikidata, scores), base * 0.5)
        self.assertEqual(edge_score(edge, {"a": 0.0, "b": 0.0}), 0.0)


if __name__ == "__main__":
    unittest.main()