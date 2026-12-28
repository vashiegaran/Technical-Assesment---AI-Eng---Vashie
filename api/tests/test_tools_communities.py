from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.communities import community_search


class CommunitySearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    def test_community_search_returns_summary_then_grounding_chunk(self):
        worker = FakeWorker(derived_results={"community": [
            {"kind": "community", "id": "2", "text": "fallback", "score": 0.9,
             "provenance": {"chunk_ids": ["c71"]}},
        ]})
        ctx = ToolContext(self.database_path, worker, {}, date(2026, 12, 28), FakeModels())
        result = community_search(ctx, query="Malaysia data centres")
        self.assertIsNone(result.error)
        self.assertEqual([source.key for source in result.items], ["community:2", "c71"])
        self.assertEqual(result.items[0].title, "Malaysia data centres")
        self.assertIn("not date-filtered", result.note)

    def test_community_unavailable_and_missing_worker(self):
        ctx = ToolContext(self.database_path, None, {}, date(2026, 12, 28), FakeModels())
        self.assertEqual(community_search(ctx, query="themes").error, "index_not_ready")
        worker = FakeWorker()
        worker.raise_error = True
        ctx = ToolContext(self.database_path, worker, {}, date(2026, 12, 28), FakeModels())
        self.assertEqual(community_search(ctx, query="themes").error, "index_not_ready")


if __name__ == "__main__":
    unittest.main()