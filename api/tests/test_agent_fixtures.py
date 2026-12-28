from pathlib import Path
import tempfile
import unittest

from api.db import read_connection
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db


class AgentFixtureTests(unittest.TestCase):
    def test_fixture_database_has_expected_rows_and_deleted_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            database_path = build_fixture_db(Path(temporary))
            with read_connection(database_path) as connection:
                counts = {
                    table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("entities", "communities", "articles", "chunks", "relationships", "events")
                }
                deleted = connection.execute(
                    "SELECT a.deletion_requested FROM chunks c JOIN articles a ON a.id=c.article_id WHERE c.id='c99'"
                ).fetchone()[0]
            self.assertEqual(counts, {
                "entities": 6, "communities": 3, "articles": 7, "chunks": 8,
                "relationships": 6, "events": 3,
            })
            self.assertEqual(deleted, 1)

    def test_fake_worker_records_calls_and_can_fail(self):
        worker = FakeWorker(chunk_results={"dense": [{"chunk_id": "c40"}]})
        self.assertEqual(worker.search_chunks("Nvidia", mode="dense"), [{"chunk_id": "c40"}])
        self.assertEqual(worker.calls, [("chunks", "Nvidia", "dense", 10)])
        worker.raise_error = True
        with self.assertRaises(RuntimeError):
            worker.search_chunks("Nvidia")

    def test_fake_llm_validates_dict_responses_and_rejects_unscripted_nodes(self):
        from pydantic import BaseModel

        class Result(BaseModel):
            value: int

        llm = FakeLLM(json_scripts={"unit": [{"value": 3}]})
        self.assertEqual(llm.json(role="fast", system="", user="{}", schema=Result, node="unit").value, 3)
        self.assertEqual(llm.calls[0][:2], ("unit", "fast"))
        with self.assertRaises(AssertionError):
            llm.json(role="fast", system="", user="{}", schema=Result, node="missing")

    def test_fake_models_are_stable_normalized_and_can_fail(self):
        models = FakeModels()
        self.assertEqual(models.rerank("Nvidia AI", ["Nvidia AI chips", "unrelated text"]), [0.0, -1.0])
        vectors = models.embed(["Nvidia AI", "Nvidia AI"])
        self.assertEqual(vectors[0], vectors[1])
        self.assertAlmostEqual(sum(value * value for value in vectors[0]), 1.0)
        models.fail_rerank = True
        models.fail_embed = True
        self.assertIsNone(models.rerank("query", ["text"]))
        self.assertIsNone(models.embed(["text"]))


if __name__ == "__main__":
    unittest.main()