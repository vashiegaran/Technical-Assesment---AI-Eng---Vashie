from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.graph_tool import graph_search


class GraphSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    def test_graph_neighborhood_returns_edges_and_source_chunks(self):
        context = ToolContext(self.database_path, FakeWorker(), {"graph_hops": "1", "use_reranker": "false"},
                              date(2026, 12, 28), FakeModels())
        result = graph_search(context, entity="Nvidia", hops=1)
        self.assertIsNone(result.error)
        self.assertEqual(result.entity.name, "Nvidia")
        self.assertEqual({edge.type for edge in result.edges}, {"RESTRICTS", "PARTNERED_WITH"})
        self.assertIn("c40", {source.key for source in result.evidence})
        self.assertIn("c60", {source.key for source in result.evidence})

    def test_graph_search_applies_date_range_and_flags_undated_edges(self):
        context = ToolContext(self.database_path, FakeWorker(), {"graph_hops": "2", "use_reranker": "false"},
                              date(2026, 12, 28), FakeModels())
        result = graph_search(context, entity="Nvidia", hops=1,
                              date_from="2025-01-01", date_to="2025-12-31")
        self.assertNotIn("RESTRICTS", {edge.type for edge in result.edges})
        ytl = next(edge for edge in result.edges if edge.target_name == "YTL")
        self.assertEqual(ytl.type, "PARTNERED_WITH")
        old = next(edge for edge in result.edges if edge.target_name == "Old Corp")
        self.assertTrue(old.undated)
        self.assertIn("Date filter applied", result.note)

    def test_graph_search_validates_unknown_entity_and_adds_hybrid_evidence(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c41", "article_id": "a2", "position": 0, "text": "deployment", "score": 0.9}],
            "sparse": []})
        context = ToolContext(self.database_path, worker, {"graph_hops": "2", "use_reranker": "false"},
                              date(2026, 12, 28), FakeModels())
        missing = graph_search(context, entity="Unknown company")
        self.assertEqual(missing.error, "entity_not_found")
        result = graph_search(context, entity="Nvidia", hops=1, query="deployment")
        self.assertIn("c41", {source.key for source in result.evidence})

    def test_graph_search_clamps_hops_and_rejects_invalid_dates(self):
        context = ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), FakeModels())
        self.assertEqual(graph_search(context, entity="Nvidia", hops=99).total_available > 0, True)
        invalid = graph_search(context, entity="Nvidia", date_from="not-a-date")
        self.assertEqual(invalid.error, "invalid_arguments")


if __name__ == "__main__":
    unittest.main()