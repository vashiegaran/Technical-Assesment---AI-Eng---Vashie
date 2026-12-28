from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.path_tool import path_search


class PathSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.context = ToolContext(self.database_path, FakeWorker(), {"use_reranker": "false"},
                                   date(2026, 12, 28), FakeModels())

    def test_finds_multi_hop_path_with_evidence_per_archive_hop(self):
        result = path_search(self.context, source="US Export Controls", target="Malaysia", max_hops=3, k=3)
        self.assertIsNone(result.error)
        self.assertGreaterEqual(len(result.paths), 1)
        best = result.paths[0]
        self.assertEqual(best.hops, 3)
        self.assertEqual([edge.type for edge in best.edges], ["RESTRICTS", "PARTNERED_WITH", "OPERATES_IN"])
        self.assertTrue(all(edge.on_path for edge in best.edges))
        self.assertEqual([node.name for node in best.nodes], ["US Export Controls", "Nvidia", "YTL", "Malaysia"])
        self.assertTrue({"c40", "c60", "c71"} <= {source.key for source in result.evidence})

    def test_hop_and_date_limits_exclude_ineligible_paths(self):
        too_short = path_search(self.context, source="US Export Controls", target="Malaysia", max_hops=2)
        self.assertEqual(too_short.paths, [])
        dated = path_search(self.context, source="US Export Controls", target="Malaysia", max_hops=4,
                            date_from="2025-01-01", date_to="2025-12-31")
        self.assertEqual(dated.paths, [])
        self.assertIn("date range applied", dated.note)

    def test_entity_errors_and_hop_clamping(self):
        missing = path_search(self.context, source="missing source", target="Malaysia")
        self.assertIn("missing source", missing.note)
        unknown = path_search(self.context, source="missing source", target="missing target")
        self.assertEqual(unknown.error, "entity_not_found")
        same = path_search(self.context, source="Nvidia", target="NVIDIA")
        self.assertIn("same entity", same.note)
        clamped = path_search(self.context, source="US Export Controls", target="Malaysia", max_hops=99, k=99)
        self.assertLessEqual(clamped.paths[0].hops, 4)
        invalid = path_search(self.context, source="Nvidia", target="Malaysia", date_to="bad")
        self.assertEqual(invalid.error, "invalid_arguments")


if __name__ == "__main__":
    unittest.main()