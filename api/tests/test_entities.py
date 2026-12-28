from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest

from api.db import initialize_database, read_connection
from api.ingest.entities import EntityConflictError, resolve_entity


class EntityResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "app.db"
        initialize_database(self.database_path, environment={})

    def test_concurrent_qid_resolves_to_one_entity(self) -> None:
        barrier = threading.Barrier(3)

        def resolve() -> str:
            barrier.wait(timeout=5)
            return resolve_entity("Nvidia", "COMPANY", wikidata_id="Q182477", database_path=self.database_path)

        with ThreadPoolExecutor(max_workers=3) as executor:
            ids = list(executor.map(lambda _: resolve(), range(3)))
        self.assertEqual(len(set(ids)), 1)
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM entities").fetchone()[0], 1)

    def test_concurrent_name_only_resolves_to_one_entity(self) -> None:
        barrier = threading.Barrier(3)

        def resolve() -> str:
            barrier.wait(timeout=5)
            return resolve_entity("Málaga Chips", "COMPANY", database_path=self.database_path)

        with ThreadPoolExecutor(max_workers=3) as executor:
            ids = list(executor.map(lambda _: resolve(), range(3)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(ids[0], resolve_entity("malaga chips", "COMPANY", database_path=self.database_path))

    def test_alias_and_qid_matches(self) -> None:
        entity_id = resolve_entity("Advanced Micro Devices", "COMPANY", wikidata_id="Q128896", aliases=("AMD",), database_path=self.database_path)
        self.assertEqual(entity_id, resolve_entity("amd", "COMPANY", database_path=self.database_path))
        self.assertEqual(entity_id, resolve_entity("Different name", "ORGANIZATION", wikidata_id="Q128896", database_path=self.database_path))

    def test_conflicting_qid_or_type_is_not_merged(self) -> None:
        resolve_entity("Acme", "COMPANY", wikidata_id="Q1", database_path=self.database_path)
        for entity_type, qid in (("COMPANY", "Q2"), ("PERSON", None)):
            with self.subTest(entity_type=entity_type, qid=qid):
                with self.assertRaises(EntityConflictError):
                    resolve_entity("Acme", entity_type, wikidata_id=qid, database_path=self.database_path)
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT wikidata_id FROM entities").fetchone()[0], "Q1")

    def test_incoming_qid_does_not_claim_unidentified_name(self) -> None:
        resolve_entity("Acme", "COMPANY", database_path=self.database_path)
        with self.assertRaises(EntityConflictError):
            resolve_entity("Acme", "COMPANY", wikidata_id="Q1", database_path=self.database_path)

    def test_multiple_candidates_are_ambiguous(self) -> None:
        resolve_entity("First", "COMPANY", database_path=self.database_path)
        resolve_entity("Second", "COMPANY", database_path=self.database_path)
        with self.assertRaises(EntityConflictError):
            resolve_entity("First", "COMPANY", aliases=("Second",), database_path=self.database_path)

    def test_invalid_inputs_are_rejected(self) -> None:
        for name, entity_type, qid in (("!!!", "COMPANY", None), ("Acme", "INVALID", None), ("Acme", "COMPANY", "Q01")):
            with self.subTest(name=name, entity_type=entity_type, qid=qid):
                with self.assertRaises(ValueError):
                    resolve_entity(name, entity_type, wikidata_id=qid, database_path=self.database_path)