from itertools import islice
import math
from pathlib import Path
from threading import RLock
from uuid import UUID

from qdrant_client import QdrantClient, models


class VectorIndex:
    """Local chunk index. Calls are serialized per instance; close owns the client.

    Upserts accept at most 1024 chunks of at most 100,000 characters each.
    They do not remove other chunks belonging to the article.
    """

    COLLECTION = "chunks"
    DIMENSIONS = 384
    BATCH_SIZE = 32
    MAX_CHUNKS = 1024
    MAX_TEXT_LENGTH = 100_000

    def __init__(self, path: Path, *, client=None, dense_model=None, sparse_model=None):
        self._lock = RLock()
        self._closed = False
        self._client = client if client is not None else QdrantClient(path=str(path))
        try:
            if dense_model is None or sparse_model is None:
                from fastembed import SparseTextEmbedding, TextEmbedding

                if dense_model is None:
                    dense_model = TextEmbedding("BAAI/bge-small-en-v1.5")
                if sparse_model is None:
                    sparse_model = SparseTextEmbedding("Qdrant/bm25")
            self._dense_model = dense_model
            self._sparse_model = sparse_model
            if not self._client.collection_exists(self.COLLECTION):
                created = self._client.create_collection(
                    collection_name=self.COLLECTION,
                    vectors_config={"dense": models.VectorParams(size=self.DIMENSIONS, distance=models.Distance.COSINE)},
                    sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
                )
                if not created:
                    raise RuntimeError("Failed to create chunks collection.")
            params = self._client.get_collection(self.COLLECTION).config.params
            vectors = params.vectors
            if (
                not isinstance(vectors, dict)
                or set(vectors) != {"dense"}
                or vectors["dense"].size != self.DIMENSIONS
                or vectors["dense"].distance != models.Distance.COSINE
                or set(params.sparse_vectors or {}) != {"bm25"}
                or params.sparse_vectors["bm25"].modifier != models.Modifier.IDF
            ):
                raise ValueError("Incompatible chunks collection vector configuration.")
        except BaseException:
            self._client.close()
            raise

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError("Vector index is closed.")

    @staticmethod
    def _embeddings(model, texts):
        embeddings = list(islice(iter(model.passage_embed(texts, batch_size=VectorIndex.BATCH_SIZE)), len(texts) + 1))
        if len(embeddings) != len(texts):
            raise ValueError("Embedding count does not match chunk count.")
        return embeddings

    def upsert_chunks(self, article_id: str, chunks: list[tuple[str, str, int]]):
        with self._lock:
            self._ensure_open()
            if not isinstance(article_id, str) or not article_id.strip():
                raise ValueError("article_id must be a non-empty string.")
            if not isinstance(chunks, list) or len(chunks) > self.MAX_CHUNKS:
                raise ValueError("chunks must be a list of at most 1024 items.")
            seen = set()
            for chunk in chunks:
                if not isinstance(chunk, tuple) or len(chunk) != 3:
                    raise ValueError("Each chunk must be an (id, text, position) tuple.")
                chunk_id, text, position = chunk
                try:
                    if not isinstance(chunk_id, str):
                        raise ValueError
                    normalized_id = str(UUID(chunk_id))
                except (ValueError, AttributeError) as error:
                    raise ValueError("Chunk IDs must be UUID strings.") from error
                if normalized_id in seen:
                    raise ValueError("Duplicate chunk ID.")
                seen.add(normalized_id)
                if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT_LENGTH:
                    raise ValueError("Chunk text must be non-empty and at most 100,000 characters.")
                if isinstance(position, bool) or not isinstance(position, int) or position < 0:
                    raise ValueError("Chunk position must be a non-negative integer.")
            if not chunks:
                return

            existing = self._client.retrieve(self.COLLECTION, ids=[chunk[0] for chunk in chunks], with_payload=True)
            if any(point.payload is None or point.payload.get("article_id") != article_id for point in existing):
                raise ValueError("Chunk ID already belongs to another article.")

            points = []
            for offset in range(0, len(chunks), self.BATCH_SIZE):
                batch = chunks[offset:offset + self.BATCH_SIZE]
                texts = [chunk[1] for chunk in batch]
                dense_embeddings = self._embeddings(self._dense_model, texts)
                sparse_embeddings = self._embeddings(self._sparse_model, texts)
                for (chunk_id, _, position), dense, sparse in zip(batch, dense_embeddings, sparse_embeddings):
                    dense_values = [float(value) for value in islice(iter(dense), self.DIMENSIONS + 1)]
                    if len(dense_values) != self.DIMENSIONS or not all(math.isfinite(value) for value in dense_values) or not any(dense_values):
                        raise ValueError("Invalid dense embedding dimensions or values.")
                    indices = list(islice(iter(sparse.indices), self.MAX_TEXT_LENGTH + 1))
                    sparse_values = [float(value) for value in islice(iter(sparse.values), self.MAX_TEXT_LENGTH + 1)]
                    if (
                        len(indices) != len(sparse_values)
                        or len(indices) > self.MAX_TEXT_LENGTH
                        or any(isinstance(index, bool) or int(index) != index or not 0 <= index < 2**32 for index in indices)
                        or len({int(index) for index in indices}) != len(indices)
                        or not all(math.isfinite(value) for value in sparse_values)
                    ):
                        raise ValueError("Invalid sparse embedding indices or values.")
                    points.append(models.PointStruct(
                        id=chunk_id,
                        vector={"dense": dense_values, "bm25": models.SparseVector(indices=[int(index) for index in indices], values=sparse_values)},
                        payload={"article_id": article_id, "position": position},
                    ))
            result = self._client.upsert(self.COLLECTION, points=points, wait=True)
            if result.status != models.UpdateStatus.COMPLETED:
                raise RuntimeError("Chunk upsert was not completed.")

    def delete_article(self, article_id: str):
        with self._lock:
            self._ensure_open()
            if not isinstance(article_id, str) or not article_id.strip():
                raise ValueError("article_id must be a non-empty string.")
            result = self._client.delete(
                self.COLLECTION,
                points_selector=models.FilterSelector(filter=models.Filter(must=[
                    models.FieldCondition(key="article_id", match=models.MatchValue(value=article_id)),
                ])),
                wait=True,
            )
            if result.status != models.UpdateStatus.COMPLETED:
                raise RuntimeError("Article deletion was not completed.")

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._client.close()