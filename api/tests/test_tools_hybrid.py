from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.hybrid import HybridSearchArgs, hybrid_search


class HybridSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    @staticmethod
    def result(chunk_id, article_id, position=0, text="index text", score=0.5):
        return {"chunk_id": chunk_id, "article_id": article_id, "position": position, "text": text, "score": score}

    def context(self, worker=None, settings=None, models=None):
        return ToolContext(self.database_path, worker, settings or {"use_reranker": "false"},
                           date(2026, 12, 28), models or FakeModels())

    def test_dense_sparse_fusion_boosts_shared_chunk_and_loads_archive_source(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.result("c40", "a1"), self.result("c60", "a5")],
            "sparse": [self.result("c40", "a1"), self.result("c71", "a4")],
        })
        result = hybrid_search(self.context(worker), query="Nvidia controls", limit=10)
        self.assertIsNone(result.error)
        self.assertEqual(result.items[0].key, "c40")
        self.assertEqual(result.items[0].scores["rrf"], 2 / 61)
        self.assertEqual(result.items[0].title, "Export restrictions")
        self.assertEqual([call[2] for call in worker.calls], ["dense", "sparse"])

    def test_entity_and_date_filters_keep_undated_with_penalty_and_exclude_deleted(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.result("c40", "a1"), self.result("c41", "a2"), self.result("c90", "a6"),
                      self.result("c99", "a7")],
            "sparse": [self.result("c40", "a1"), self.result("c41", "a2"), self.result("c90", "a6"),
                       self.result("c99", "a7")],
        })
        result = hybrid_search(self.context(worker), query="Nvidia", entities=["Nvidia"],
                               date_from="2025-01-01", date_to="2025-12-31", limit=10)
        ids = [item.key for item in result.items]
        self.assertNotIn("c40", ids)
        self.assertNotIn("c99", ids)
        self.assertIn("c41", ids)
        self.assertIn("c90", ids)
        undated = next(item for item in result.items if item.key == "c90")
        self.assertTrue(undated.undated)
        self.assertAlmostEqual(undated.scores["rrf"], 2 / 62 * 0.5)

    def test_unknown_entity_filter_is_ignored_and_notes_unresolved_name(self):
        worker = FakeWorker(chunk_results={"dense": [self.result("c40", "a1")], "sparse": []})
        result = hybrid_search(self.context(worker), query="controls", entities=["Unknown Entity"], limit=3)
        self.assertEqual([item.key for item in result.items], ["c40"])
        self.assertIn("Unresolved entities: Unknown Entity", result.note)

    def test_limit_clamps_and_per_article_cap_applies(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.result("c41", "a2"), self.result("c52", "a3"), self.result("c60", "a5")],
            "sparse": [],
        })
        result = hybrid_search(self.context(worker), query="Nvidia GPU", limit=100)
        self.assertLessEqual(len(result.items), 30)
        self.assertEqual(len(result.items), 3)

    def test_index_unavailable_and_invalid_arguments_return_error_codes(self):
        unavailable = hybrid_search(self.context(None), query="Nvidia")
        self.assertEqual(unavailable.error, "index_not_ready")
        worker = FakeWorker()
        worker.raise_error = True
        failed = hybrid_search(self.context(worker), query="Nvidia")
        self.assertEqual(failed.error, "index_not_ready")
        invalid = hybrid_search(self.context(FakeWorker()), query=" ")
        self.assertEqual(invalid.error, "invalid_arguments")

    def test_reranker_is_used_and_falls_back_without_raising(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.result("c41", "a2"), self.result("c40", "a1")],
            "sparse": [self.result("c40", "a1"), self.result("c41", "a2")],
        })
        models = FakeModels()
        result = hybrid_search(self.context(worker, {"use_reranker": "true"}, models), query="Nvidia paused Johor")
        self.assertIsNone(result.error)
        self.assertTrue(any("rerank" in item.scores for item in result.items))

        failed_models = FakeModels()
        failed_models.fail_rerank = True
        fallback = hybrid_search(self.context(worker, {"use_reranker": "true"}, failed_models), query="Nvidia")
        self.assertIn("Reranker unavailable", fallback.note)
        disabled = hybrid_search(self.context(worker, {"use_reranker": "false"}, FakeModels()), query="Nvidia")
        self.assertNotIn("Reranker unavailable", disabled.note or "")

    def test_args_validate_dates_and_entity_bound(self):
        with self.assertRaises(ValueError):
            HybridSearchArgs.model_validate({"query": "q", "date_from": "2025-02-30"})
        with self.assertRaises(ValueError):
            HybridSearchArgs.model_validate({"query": "q", "date_from": "2025-12-31", "date_to": "2025-01-01"})
        with self.assertRaises(ValueError):
            HybridSearchArgs.model_validate({"query": "q", "entities": ["a", "b", "c", "d", "e", "f"]})


if __name__ == "__main__":
    unittest.main()