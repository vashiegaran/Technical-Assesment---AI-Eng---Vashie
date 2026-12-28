from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from qdrant_client import QdrantClient, models

from api.ingest.vector_index import DerivedRecord, VectorIndex


class DenseModel:
    def __init__(self):
        self.queries = []

    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield self.vector(text)

    def query_embed(self, query):
        self.queries.append(query)
        yield self.vector(query)

    @staticmethod
    def vector(text):
        return ([1.0, 0.0] if "red" in text else [0.0, 1.0]) + [0.0] * 382


class SparseModel:
    def __init__(self):
        self.queries = []

    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield self.vector(text)

    def query_embed(self, query):
        self.queries.append(query)
        yield self.vector(query)

    @staticmethod
    def vector(text):
        return SimpleNamespace(indices=[1 if "red" in text else 2], values=[1.0])


def record(kind="entity", identifier="one", text="red text"):
    return DerivedRecord(kind, identifier, text, {"article_ids": ["article-1"], "revision": 3})


class DerivedVectorIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "qdrant"
        self.dense = DenseModel()
        self.sparse = SparseModel()
        self.index = VectorIndex(self.path, dense_model=self.dense, sparse_model=self.sparse)
        self.addCleanup(self.index.close)

    def ids(self, snapshot="graph", **kwargs):
        return {point.payload["id"] for point in self.index.query_derived(snapshot, "red", **kwargs)}

    def test_replace_search_all_kinds_provenance_and_reopen(self):
        records = [record(kind, kind) for kind in ("article_summary", "entity", "event", "community")]
        records.append(record("event", "blue", "blue text"))
        self.index.replace_derived_snapshot("graph", records)
        self.index.replace_derived_snapshot("other", [record(identifier="separate")])
        self.assertEqual(self.ids(), {item.id for item in records})
        self.assertEqual(self.ids(kind="entity"), {"entity"})
        self.assertEqual(self.ids(mode="sparse"), {item.id for item in records if item.id != "blue"})
        self.assertEqual(self.dense.queries[-1], "red")
        self.assertEqual(self.sparse.queries[-1], "red")
        results = self.index.query_derived("graph", "red", kind="entity", limit=1)
        self.assertEqual(results[0].payload["provenance"], records[1].provenance)
        self.assertEqual(results[0].payload["text"], "red text")
        self.assertIsNone(results[0].vector)
        self.index.close()
        self.index = VectorIndex(self.path, dense_model=self.dense, sparse_model=self.sparse)
        self.addCleanup(self.index.close)
        self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.ids(), {"new"})
        self.assertEqual(self.ids("other"), {"separate"})
        self.assertEqual(self.index._client.count("derived_snapshots").count, 4)
        self.index.replace_derived_snapshot("graph", [])
        self.assertEqual(self.ids(), set())
        self.index.delete_derived_snapshot("graph")
        self.index.delete_derived_snapshot("graph")
        self.assertEqual(self.ids("other"), {"separate"})

    def test_chunks_are_untouched(self):
        chunk_id = str(uuid4())
        self.index.upsert_chunks("article", [(chunk_id, "red chunk", 0)])
        self.index.replace_derived_snapshot("article", [record()])
        self.index.delete_derived_snapshot("article")
        self.assertEqual(len(self.index._client.retrieve("chunks", [chunk_id])), 1)
        self.index.delete_article("article")
        self.index.replace_derived_snapshot("article", [record()])
        self.index.delete_article("article")
        self.assertEqual(self.ids("article"), {"one"})

    def test_invalid_inputs_do_not_replace_snapshot(self):
        self.index.replace_derived_snapshot("graph", [record()])
        invalid_records = [
            [record("unsupported")], [record(identifier="")], [record(text="")],
            [record(kind=[])], [record(text="\ud800")],
            [record(text="x" * 100001)], [record(), record()], [record()] * 1025,
            [DerivedRecord("event", "id", "text", {})],
            [DerivedRecord("event", "id", "text", {"bad": float("nan")})],
            [DerivedRecord("event", "id", "text", {"bad": object()})],
            [DerivedRecord("event", "id", "text", {"bad": "x" * 16385})],
            [DerivedRecord("event", "id", "text", {1: "bad"})],
            [record(identifier=str(index), text="x" * 100000) for index in range(21)],
        ]
        for invalid in invalid_records:
            with self.subTest(invalid=invalid[0].id):
                with self.assertRaises(ValueError):
                    self.index.replace_derived_snapshot("graph", invalid)
        for snapshot, query, kwargs in [
            ("", "red", {}), ("graph", "", {}), ("graph", "x" * 10001, {}),
            ("graph", "red", {"kind": "bad"}), ("graph", "red", {"mode": "bad"}),
            ("graph", "red", {"limit": 0}), ("graph", "red", {"limit": True}),
            ("graph", "red", {"limit": 101}),
        ]:
            with self.subTest(snapshot=snapshot, kwargs=kwargs):
                with self.assertRaises(ValueError):
                    self.index.query_derived(snapshot, query, **kwargs)
        self.assertEqual(self.ids(), {"one"})

    def test_failed_staging_is_hidden_and_retry_cleans_orphans(self):
        self.index.replace_derived_snapshot("graph", [record(identifier="old")])
        original_upsert = self.index._client.upsert

        def partial_upsert(*args, **kwargs):
            original_upsert(*args, **kwargs)
            raise OSError("uncertain staging")

        with patch.object(self.index._client, "upsert", side_effect=partial_upsert):
            with self.assertRaisesRegex(OSError, "uncertain staging"):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.ids(), {"old"})
        self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.ids(), {"new"})
        self.assertEqual(self.index._client.count("derived_snapshots").count, 2)

    def test_uncertain_publication_and_deletion_are_retryable(self):
        self.index.replace_derived_snapshot("graph", [record(identifier="old")])
        original_upsert = self.index._client.upsert
        calls = []

        def uncertain_publication(*args, **kwargs):
            result = original_upsert(*args, **kwargs)
            calls.append(result)
            if len(calls) == 2:
                raise OSError("uncertain publication")
            return result

        with patch.object(self.index._client, "upsert", side_effect=uncertain_publication):
            with self.assertRaisesRegex(OSError, "uncertain publication"):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.ids(), {"new"})
        self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        original_delete = self.index._client.delete

        def uncertain_unpublication(*args, **kwargs):
            original_delete(*args, **kwargs)
            raise OSError("uncertain deletion")

        with patch.object(self.index._client, "delete", side_effect=uncertain_unpublication):
            with self.assertRaisesRegex(OSError, "uncertain deletion"):
                self.index.delete_derived_snapshot("graph")
        self.assertEqual(self.ids(), set())
        self.index.delete_derived_snapshot("graph")
        self.assertEqual(self.index._client.count("derived_snapshots").count, 0)

    def test_cleanup_failure_leaves_new_snapshot_published_and_retryable(self):
        self.index.replace_derived_snapshot("graph", [record(identifier="old")])
        with patch.object(self.index._client, "delete", return_value=SimpleNamespace(status=models.UpdateStatus.ACKNOWLEDGED)):
            with self.assertRaisesRegex(RuntimeError, "cleanup"):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.ids(), {"new"})
        self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        self.assertEqual(self.index._client.count("derived_snapshots").count, 2)

    def test_embeddings_and_query_count_are_validated(self):
        self.index.replace_derived_snapshot("graph", [record()])
        with patch.object(self.dense, "passage_embed", return_value=iter([[0.0] * 384])):
            with self.assertRaises(ValueError):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        with patch.object(self.sparse, "passage_embed", return_value=iter([SimpleNamespace(indices=[1, 1], values=[1, 1])])):
            with self.assertRaises(ValueError):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        oversized_sparse = SimpleNamespace(indices=range(4097), values=[1.0] * 4097)
        with patch.object(self.sparse, "passage_embed", return_value=iter([oversized_sparse])):
            with self.assertRaises(ValueError):
                self.index.replace_derived_snapshot("graph", [record(identifier="new")])
        with patch.object(self.sparse, "query_embed", return_value=iter([oversized_sparse])):
            with self.assertRaises(ValueError):
                self.index.query_derived("graph", "red", mode="sparse")
        for embeddings in ([], [[1.0] * 384] * 2, [[float("nan")] * 384]):
            with patch.object(self.dense, "query_embed", return_value=iter(embeddings)):
                with self.assertRaises(ValueError):
                    self.index.query_derived("graph", "red")
        self.assertEqual(self.ids(), {"one"})

    def test_late_batch_failure_does_not_publish(self):
        self.index.replace_derived_snapshot("graph", [record(identifier="old")])
        records = [record(identifier=str(index)) for index in range(33)]

        def faulty_embedding(texts, batch_size):
            for text in texts:
                yield [1.0] * (383 if len(texts) == 1 else 384)

        with patch.object(self.dense, "passage_embed", side_effect=faulty_embedding):
            with self.assertRaises(ValueError):
                self.index.replace_derived_snapshot("graph", records)
        self.assertEqual(self.ids(), {"old"})
        self.assertEqual(self.index._client.count("derived_snapshots").count, 2)

    def test_replace_and_delete_are_serialized_per_instance(self):
        started = Event()
        release = Event()
        delete_started = Event()

        def delayed_embedding(texts, batch_size):
            started.set()
            if not release.wait(5):
                raise TimeoutError("Embedding was not released.")
            yield [1.0] + [0.0] * 383

        def delete():
            delete_started.set()
            self.index.delete_derived_snapshot("graph")

        with patch.object(self.dense, "passage_embed", side_effect=delayed_embedding):
            with ThreadPoolExecutor(max_workers=2) as executor:
                replacing = executor.submit(self.index.replace_derived_snapshot, "graph", [record()])
                try:
                    self.assertTrue(started.wait(5))
                    deleting = executor.submit(delete)
                    self.assertTrue(delete_started.wait(5))
                    self.assertFalse(deleting.done())
                finally:
                    release.set()
                replacing.result(timeout=5)
                deleting.result(timeout=5)
        self.assertEqual(self.ids(), set())

    def test_lifecycle_and_incompatible_collection(self):
        self.assertEqual(self.index.query_derived("missing", "red"), [])
        self.index.delete_derived_snapshot("missing")
        self.assertFalse(self.index._client.collection_exists("derived_snapshots"))
        self.index._client.create_collection(
            "derived_snapshots", vectors_config={"dense": models.VectorParams(size=3, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams()},
        )
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            self.index.replace_derived_snapshot("graph", [record()])
        self.assertEqual(self.index._client.get_collection("derived_snapshots").config.params.vectors["dense"].size, 3)
        self.index.close()
        self.index.close()
        for action in (
            lambda: self.index.replace_derived_snapshot("graph", []),
            lambda: self.index.delete_derived_snapshot("graph"),
            lambda: self.index.query_derived("graph", "red"),
        ):
            with self.assertRaises(RuntimeError):
                action()


if __name__ == "__main__":
    unittest.main()