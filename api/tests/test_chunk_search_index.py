from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from api.ingest.vector_index import VectorIndex
from api.tests.test_derived_vector_index import DenseModel, SparseModel


class ChunkSearchIndexTests(unittest.TestCase):
    def test_local_queries_validation_and_close(self):
        with TemporaryDirectory() as directory:
            dense, sparse = DenseModel(), SparseModel()
            index = VectorIndex(Path(directory) / "qdrant", dense_model=dense, sparse_model=sparse)
            try:
                red, blue = str(uuid4()), str(uuid4())
                index.upsert_chunks("article", [(red, "red text", 2), (blue, "blue text", 3)])
                results = index.query_chunks("red", limit=1)
                self.assertEqual(str(results[0].id), red)
                self.assertEqual(results[0].payload, {"article_id": "article", "position": 2})
                self.assertIsNone(results[0].vector)
                self.assertEqual([str(point.id) for point in index.query_chunks("red", mode="sparse")], [red])
                self.assertEqual([str(point.id) for point in index.query_chunks("red", chunk_ids=[blue])], [blue])
                self.assertEqual(index.query_chunks("red", chunk_ids=[]), [])
                self.assertEqual(dense.queries, ["red", "red"])
                self.assertEqual(sparse.queries, ["red"])
                for query, options in [(" ", {}), ("x" * 10001, {}), ("red", {"mode": "bad"}),
                                       ("red", {"limit": True}), ("red", {"limit": 0}),
                                       ("red", {"limit": 101})]:
                    with self.subTest(query=query[:10], options=options), self.assertRaises(ValueError):
                        index.query_chunks(query, **options)
                with patch.object(dense, "query_embed", return_value=iter([])):
                    with self.assertRaises(ValueError):
                        index.query_chunks("red")
                with patch.object(dense, "query_embed", return_value=iter([[1.0] * 384] * 2)):
                    with self.assertRaises(ValueError):
                        index.query_chunks("red")
                with patch.object(sparse, "query_embed", return_value=iter([SparseModel.vector("red")] * 2)):
                    with self.assertRaises(ValueError):
                        index.query_chunks("red", mode="sparse")
            finally:
                index.close()
            with self.assertRaises(RuntimeError):
                index.query_chunks("red")