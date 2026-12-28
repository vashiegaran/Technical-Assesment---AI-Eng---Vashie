from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools import TOOLS, ToolSpec, run_tool
from api.tools.common import ToolContext
from api.tools.types import HybridSearchResult


class ToolRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.context = ToolContext(self.database_path, FakeWorker(), {"use_reranker": "false"},
                                   date(2026, 12, 28), FakeModels())

    def test_registry_has_only_the_stable_public_tool_names(self):
        self.assertEqual(set(TOOLS), {"hybrid_search", "graph_search", "path_search", "community_search", "timeline_search"})

    def test_unknown_and_invalid_arguments_are_sanitized(self):
        unknown, unknown_log = run_tool(self.context, "run_sql", {})
        self.assertEqual(unknown.error, "invalid_arguments")
        self.assertEqual(unknown_log.results, 0)
        invalid, invalid_log = run_tool(self.context, "hybrid_search", {"query": " "})
        self.assertEqual(invalid.error, "invalid_arguments")
        self.assertEqual(invalid_log.error, "invalid_arguments")

    def test_unexpected_exception_does_not_leak_message(self):
        original = TOOLS["hybrid_search"]
        def explode(*_args, **_kwargs):
            raise RuntimeError("secret")
        TOOLS["hybrid_search"] = ToolSpec("hybrid_search", original.args_model, explode, original.result_model)
        try:
            result, log = run_tool(self.context, "hybrid_search", {"query": "Nvidia"})
        finally:
            TOOLS["hybrid_search"] = original
        self.assertEqual(result.error, "internal_error")
        self.assertNotIn("secret", str(result.model_dump()))
        self.assertEqual(log.error, "internal_error")

    def test_dispatches_all_registered_tools_and_counts_main_results(self):
        calls = [
            ("hybrid_search", {"query": "Nvidia"}),
            ("graph_search", {"entity": "Nvidia", "hops": 1}),
            ("path_search", {"source": "US Export Controls", "target": "Malaysia", "max_hops": 3}),
            ("community_search", {"query": "Malaysia"}),
            ("timeline_search", {"entities": ["Nvidia"], "date_from": "2023-01-01", "date_to": "2025-12-31"}),
        ]
        for name, args in calls:
            with self.subTest(tool=name):
                result, log = run_tool(self.context, name, args)
                self.assertIsNone(result.error)
                if name == "hybrid_search":
                    expected = len(result.items)
                elif name == "graph_search":
                    expected = len(result.edges)
                elif name == "path_search":
                    expected = len(result.paths)
                elif name == "community_search":
                    expected = len(result.items)
                else:
                    expected = len(result.events)
                self.assertEqual(log.results, expected)
                self.assertGreaterEqual(log.ms, 0)


if __name__ == "__main__":
    unittest.main()