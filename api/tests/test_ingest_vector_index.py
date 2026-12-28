from concurrent.futures import ThreadPoolExecutor
from itertools import repeat
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from qdrant_client import QdrantClient, models

from api.ingest.vector_index import VectorIndex


class DenseModel:
    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield [1.0] + [0.0] * 383


class SparseModel:
    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield SimpleNamespace(indices=[2, 7], values=[1.0, 0.5])


class VectorIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "qdrant"
        self.index = VectorIndex(self.path, dense_model=DenseModel(), sparse_model=SparseModel())
        self.addCleanup(self.index.close)

    def test_upsert_persist_reopen_and_delete_by_article(self):
        first, second, other = (str(uuid4()) for _ in range(3))
        self.index.upsert_chunks("article-1", [(first, "first", 0), (second, "second", 1)])
        self.index.upsert_chunks("article-2", [(other, "other", 0)])
        self.index.upsert_chunks("article-1", [(first, "updated", 4)])
        self.index.close()
        reopened = VectorIndex(self.path, dense_model=DenseModel(), sparse_model=SparseModel())
        self.addCleanup(reopened.close)
        params = reopened._client.get_collection("chunks").config.params
        self.assertEqual(params.sparse_vectors["bm25"].modifier, models.Modifier.IDF)
        points = reopened._client.retrieve("chunks", [first, second, other], with_vectors=True)
        self.assertEqual(len(points), 3)
        by_id = {point.id: point for point in points}
        self.assertEqual(by_id[first].payload, {"article_id": "article-1", "position": 4})
        self.assertEqual(set(by_id[first].vector), {"dense", "bm25"})
        self.assertEqual(len(by_id[first].vector["dense"]), 384)
        self.assertEqual(by_id[first].vector["bm25"].indices, [2, 7])
        sparse_results = reopened._client.query_points(
            "chunks", query=models.SparseVector(indices=[2], values=[1.0]), using="bm25",
        ).points
        self.assertEqual(len(sparse_results), 3)
        reopened.delete_article("article-1")
        self.assertEqual([point.id for point in reopened._client.retrieve("chunks", [first, second, other])], [other])
        reopened.delete_article("article-1")

    def test_empty_and_closed(self):
        with patch.object(self.index._dense_model, "passage_embed", side_effect=AssertionError):
            self.index.upsert_chunks("article", [])
        self.index.close()
        self.index.close()
        with self.assertRaises(RuntimeError):
            self.index.upsert_chunks("article", [])
        with self.assertRaises(RuntimeError):
            self.index.delete_article("article")

    def test_invalid_input_and_cross_article_collision(self):
        chunk_id = str(uuid4())
        self.index.upsert_chunks("original", [(chunk_id, "text", 0)])
        for article_id, chunks in [
            ("", []), ("article", [("bad", "text", 0)]),
            ("article", [(chunk_id, "text", -1)]), ("article", [(chunk_id, "", 0)]),
            ("article", [(chunk_id, "x" * 100001, 0)]),
            ("article", [(chunk_id, "text", 0)] * 1025),
            ("article", [(chunk_id, "text", 0), (chunk_id.upper(), "text", 1)]),
            ("other", [(chunk_id, "text", 0)]),
        ]:
            with self.subTest(article_id=article_id, count=len(chunks)):
                with self.assertRaises(ValueError):
                    self.index.upsert_chunks(article_id, chunks)
        self.assertEqual(self.index._client.retrieve("chunks", [chunk_id])[0].payload["article_id"], "original")

    def test_embedding_failures_do_not_write_any_batch(self):
        chunks = [(str(uuid4()), "text", position) for position in range(33)]
        def faulty_dense(texts, batch_size):
            for text in texts:
                yield [1.0] * (383 if len(texts) == 1 else 384)
        with patch.object(self.index._dense_model, "passage_embed", side_effect=faulty_dense):
            with self.assertRaises(ValueError):
                self.index.upsert_chunks("article", chunks)
        self.assertEqual(self.index._client.count("chunks").count, 0)
        for embeddings in [[], [[float("nan")] * 384], [[0.0] * 384], [[1.0] * 384] * 2]:
            with self.subTest(count=len(embeddings)):
                with patch.object(self.index._dense_model, "passage_embed", return_value=iter(embeddings)):
                    with self.assertRaises(ValueError):
                        self.index.upsert_chunks("article", chunks[:1])
        with patch.object(self.index._dense_model, "passage_embed", return_value=iter([repeat(1.0)])):
            with self.assertRaises(ValueError):
                self.index.upsert_chunks("article", chunks[:1])
        with patch.object(self.index._sparse_model, "passage_embed", return_value=iter([
            SimpleNamespace(indices=[2, 2], values=[1.0, 2.0])
        ])):
            with self.assertRaises(ValueError):
                self.index.upsert_chunks("article", chunks[:1])
        self.assertEqual(self.index._client.count("chunks").count, 0)

    def test_upsert_and_delete_are_serialized(self):
        embedding_started = Event()
        release_embedding = Event()
        delete_started = Event()
        chunk_id = str(uuid4())

        def delayed_embedding(texts, batch_size):
            embedding_started.set()
            if not release_embedding.wait(5):
                raise TimeoutError("Embedding was not released.")
            yield [1.0] * 384

        def delete_article():
            delete_started.set()
            self.index.delete_article("article")

        with patch.object(self.index._dense_model, "passage_embed", side_effect=delayed_embedding):
            with ThreadPoolExecutor(max_workers=2) as executor:
                upsert = executor.submit(self.index.upsert_chunks, "article", [(chunk_id, "text", 0)])
                try:
                    self.assertTrue(embedding_started.wait(5))
                    deletion = executor.submit(delete_article)
                    self.assertTrue(delete_started.wait(5))
                    self.assertFalse(deletion.done())
                finally:
                    release_embedding.set()
                upsert.result(timeout=5)
                deletion.result(timeout=5)
        self.assertEqual(self.index._client.count("chunks").count, 0)

    def test_client_failures_and_uncompleted_results_propagate(self):
        chunk = (str(uuid4()), "text", 0)
        with patch.object(self.index._client, "upsert", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                self.index.upsert_chunks("article", [chunk])
        with patch.object(self.index._client, "upsert", return_value=SimpleNamespace(status=models.UpdateStatus.ACKNOWLEDGED)):
            with self.assertRaises(RuntimeError):
                self.index.upsert_chunks("article", [chunk])
        with patch.object(self.index._client, "delete", return_value=SimpleNamespace(status=models.UpdateStatus.ACKNOWLEDGED)):
            with self.assertRaises(RuntimeError):
                self.index.delete_article("article")

    def test_incompatible_collection_is_rejected_and_client_closed(self):
        client = QdrantClient(":memory:")
        client.create_collection(
            "chunks", vectors_config={"dense": models.VectorParams(size=3, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams()},
        )
        with patch.object(client, "close", wraps=client.close) as close:
            with self.assertRaisesRegex(ValueError, "Incompatible"):
                VectorIndex(self.path, client=client, dense_model=DenseModel(), sparse_model=SparseModel())
            close.assert_called_once()


if __name__ == "__main__":
    unittest.main()