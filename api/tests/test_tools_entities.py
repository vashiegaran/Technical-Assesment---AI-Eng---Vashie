from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.db import read_connection, write_transaction
from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.entities import link_entities, resolve_entity_family, resolve_entity_name


class LinkEntitiesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.models = FakeModels()

    def test_exact_and_alias_names_resolve_and_longest_match_consumes_tokens(self):
        context = ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), self.models)
        exact = link_entities(context, "US export controls restrict Nvidia", limit=5)
        self.assertEqual([item.name for item in exact], ["US Export Controls", "Nvidia"])
        alias = link_entities(context, "NVIDIA", limit=5)
        self.assertEqual([(item.name, item.match) for item in alias], [("Nvidia", "alias")])
        alias_long = link_entities(context, "Nvidia Corp", limit=5)
        self.assertEqual([item.name for item in alias_long], ["Nvidia"])

    def test_unknown_text_and_worker_failure_are_safe(self):
        worker = FakeWorker()
        context = ToolContext(self.database_path, worker, {}, date(2026, 12, 28), self.models)
        self.assertEqual(link_entities(context, "weather in Timbuktu"), [])
        worker.raise_error = True
        self.assertEqual(link_entities(context, "unknown but queryable", limit=3), [])

    def test_vector_fallback_adds_only_known_above_threshold_hits(self):
        worker = FakeWorker(derived_results={"entity": [
            {"kind": "entity", "id": "e-my", "text": "Malaysia", "score": 0.8},
            {"kind": "entity", "id": "e-old", "text": "Old Corp", "score": 0.64},
            {"kind": "entity", "id": "missing", "text": "Unknown", "score": 0.99},
        ]})
        context = ToolContext(self.database_path, worker, {}, date(2026, 12, 28), self.models)
        result = link_entities(context, "semiconductor ecosystem", limit=2)
        self.assertEqual([(item.name, item.match, item.match_score) for item in result], [("Malaysia", "vector", 0.8)])
        self.assertEqual(worker.calls[0][2], "entity")

    def test_company_prefix_resolves_to_highest_ranked_related_company(self):
        with write_transaction(self.database_path) as connection:
            connection.executemany(
                "INSERT INTO entities (id,name,normalized_name,type,pagerank,community_id,aliases) VALUES (?,?,?,?,?,?,?)",
                [("y1", "Zeta Data Centers", "zeta data centers", "COMPANY", 0.9, None, "[]"),
                 ("y2", "Zeta Power", "zeta power", "COMPANY", 0.2, None, "[]"),
                 ("y3", "Zeta Park", "zeta park", "PRODUCT", 1.0, None, "[]")])
        context = ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), self.models)
        self.assertEqual(resolve_entity_family(context, "Zeta").name, "Zeta Data Centers")
        self.assertIsNone(resolve_entity_family(context, "Missing"))
        self.assertIsNone(resolve_entity_family(context, "ze"))

    def test_vector_pass_is_skipped_when_exact_matches_fill_limit(self):
        worker = FakeWorker(derived_results={"entity": [{"id": "e-my", "score": 0.99}]})
        context = ToolContext(self.database_path, worker, {}, date(2026, 12, 28), self.models)
        self.assertEqual(len(link_entities(context, "Nvidia", limit=1)), 1)
        self.assertEqual(worker.calls, [])
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            self.assertIsNotNone(resolve_entity_name(context, "Nvidia"))


if __name__ == "__main__":
    unittest.main()