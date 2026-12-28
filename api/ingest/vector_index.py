from dataclasses import dataclass
from itertools import islice
import json
import math
from pathlib import Path
from threading import RLock
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from qdrant_client import QdrantClient, models


@dataclass(frozen=True)
class DerivedRecord:
    kind: str
    id: str
    text: str
    provenance: dict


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
    DERIVED_COLLECTION = "derived_snapshots"
    DERIVED_KINDS = frozenset({"article_summary", "entity", "event", "community"})
    MAX_DERIVED_RECORDS = 1024
    MAX_DERIVED_BYTES = 2_000_000
    MAX_PROVENANCE_BYTES = 16_384
    MAX_DERIVED_SPARSE_VALUES = 4096
    MAX_SNAPSHOT_SPARSE_VALUES = 131_072
    MAX_QUERY_LENGTH = 10_000
    MAX_RESULTS = 100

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

    @classmethod
    def _dense_vector(cls, embedding):
        values = [float(value) for value in islice(iter(embedding), cls.DIMENSIONS + 1)]
        if len(values) != cls.DIMENSIONS or not all(math.isfinite(value) for value in values) or not any(values):
            raise ValueError("Invalid dense embedding dimensions or values.")
        return values

    @classmethod
    def _sparse_vector(cls, embedding, max_values=None):
        maximum = cls.MAX_TEXT_LENGTH if max_values is None else max_values
        indices = list(islice(iter(embedding.indices), maximum + 1))
        values = [float(value) for value in islice(iter(embedding.values), maximum + 1)]
        if (
            len(indices) != len(values)
            or len(indices) > maximum
            or any(isinstance(index, bool) or int(index) != index or not 0 <= index < 2**32 for index in indices)
            or len({int(index) for index in indices}) != len(indices)
            or not all(math.isfinite(value) for value in values)
        ):
            raise ValueError("Invalid sparse embedding indices or values.")
        return models.SparseVector(indices=[int(index) for index in indices], values=values)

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
                    points.append(models.PointStruct(
                        id=chunk_id,
                        vector={"dense": self._dense_vector(dense), "bm25": self._sparse_vector(sparse)},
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

    def query_chunks(self, query: str, *, mode: str = "dense", limit: int = 10,
                     chunk_ids: list[str] | None = None) -> list[models.ScoredPoint]:
        with self._lock:
            self._ensure_open()
            if not isinstance(query, str) or not query.strip() or len(query) > self.MAX_QUERY_LENGTH:
                raise ValueError("query must be non-empty and at most 10,000 characters.")
            if mode not in ("dense", "sparse"):
                raise ValueError("mode must be dense or sparse.")
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= self.MAX_RESULTS:
                raise ValueError("limit must be an integer between 1 and 100.")
            if chunk_ids is not None and not chunk_ids:
                return []
            model = self._dense_model if mode == "dense" else self._sparse_model
            embeddings = list(islice(iter(model.query_embed(query)), 2))
            if len(embeddings) != 1:
                raise ValueError("Query embedding count must be one.")
            vector = (self._dense_vector(embeddings[0]) if mode == "dense"
                      else self._sparse_vector(embeddings[0], self.MAX_DERIVED_SPARSE_VALUES))
            return self._client.query_points(
                self.COLLECTION, query=vector, using="dense" if mode == "dense" else "bm25",
                query_filter=models.Filter(must=[models.HasIdCondition(has_id=chunk_ids)]) if chunk_ids is not None else None,
                limit=limit, with_payload=True, with_vectors=False,
            ).points

    @staticmethod
    def _derived_key(value, name):
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(f"{name} must be a non-empty string of at most 256 characters.")
        return value

    def _derived_collection(self, *, create):
        if not self._client.collection_exists(self.DERIVED_COLLECTION):
            if not create:
                return False
            created = self._client.create_collection(
                collection_name=self.DERIVED_COLLECTION,
                vectors_config={"dense": models.VectorParams(size=self.DIMENSIONS, distance=models.Distance.COSINE)},
                sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
            )
            if not created:
                raise RuntimeError("Failed to create derived collection.")
        params = self._client.get_collection(self.DERIVED_COLLECTION).config.params
        vectors = params.vectors
        if (
            not isinstance(vectors, dict)
            or set(vectors) != {"dense"}
            or vectors["dense"].size != self.DIMENSIONS
            or vectors["dense"].distance != models.Distance.COSINE
            or set(params.sparse_vectors or {}) != {"bm25"}
            or params.sparse_vectors["bm25"].modifier != models.Modifier.IDF
        ):
            raise ValueError("Incompatible derived collection vector configuration.")
        return True

    @staticmethod
    def _derived_marker_id(snapshot_key):
        return str(uuid5(NAMESPACE_URL, json.dumps(["derived-marker", snapshot_key], ensure_ascii=True)))

    @staticmethod
    def _derived_filter(snapshot_key, *, generation=None, exclude_generation=None):
        must = [
            models.FieldCondition(key="snapshot_key", match=models.MatchValue(value=snapshot_key)),
            models.FieldCondition(key="record_type", match=models.MatchValue(value="record")),
        ]
        if generation is not None:
            must.append(models.FieldCondition(key="generation", match=models.MatchValue(value=generation)))
        must_not = []
        if exclude_generation is not None:
            must_not.append(models.FieldCondition(key="generation", match=models.MatchValue(value=exclude_generation)))
        return models.Filter(must=must, must_not=must_not)

    @staticmethod
    def _completed(result, operation):
        if result.status != models.UpdateStatus.COMPLETED:
            raise RuntimeError(f"{operation} was not completed.")

    @classmethod
    def _derived_provenance(cls, provenance):
        if not isinstance(provenance, dict) or not provenance:
            raise ValueError("Record provenance must be a non-empty JSON object.")
        remaining = cls.MAX_PROVENANCE_BYTES
        pending = [(provenance, 0)]
        while pending:
            value, depth = pending.pop()
            remaining -= 1
            if remaining < 0 or depth > 16:
                raise ValueError("Record provenance exceeds the size or depth limit.")
            if isinstance(value, str):
                remaining -= len(value)
            elif value is None or isinstance(value, (bool, float)):
                pass
            elif isinstance(value, int):
                remaining -= value.bit_length() // 3
            elif isinstance(value, list):
                if len(value) > remaining:
                    raise ValueError("Record provenance exceeds the size limit.")
                pending.extend((item, depth + 1) for item in value)
            elif isinstance(value, dict):
                if len(value) * 2 > remaining or any(not isinstance(key, str) for key in value):
                    raise ValueError("Record provenance must be bounded and have string keys.")
                pending.extend((key, depth + 1) for key in value)
                pending.extend((item, depth + 1) for item in value.values())
            else:
                raise ValueError("Record provenance must contain JSON values.")
        if remaining < 0:
            raise ValueError("Record provenance exceeds the size limit.")
        try:
            serialized = json.dumps(provenance, ensure_ascii=True, allow_nan=False)
            if len(serialized) > cls.MAX_PROVENANCE_BYTES:
                raise ValueError("Record provenance exceeds the size limit.")
            return json.loads(serialized), len(serialized)
        except (TypeError, ValueError, RecursionError, OverflowError) as error:
            raise ValueError("Record provenance must be a bounded JSON object.") from error

    def replace_derived_snapshot(self, snapshot_key: str, records: list[DerivedRecord]) -> None:
        """Publish a complete snapshot, then remove inactive generations.

        Calls on this instance are serialized, but this is not a transaction with
        SQLite or with other VectorIndex instances. Retry after any write failure.
        """
        with self._lock:
            self._ensure_open()
            self._derived_key(snapshot_key, "snapshot_key")
            if not isinstance(records, list) or len(records) > self.MAX_DERIVED_RECORDS:
                raise ValueError("records must be a list of at most 1024 items.")
            seen = set()
            validated = []
            total_bytes = 0
            for record in records:
                if not isinstance(record, DerivedRecord) or not isinstance(record.kind, str) or record.kind not in self.DERIVED_KINDS:
                    raise ValueError("Each record must have a supported derived kind.")
                self._derived_key(record.id, "record id")
                key = (record.kind, record.id)
                if key in seen:
                    raise ValueError("Duplicate derived record kind and id.")
                seen.add(key)
                if not isinstance(record.text, str) or not record.text.strip() or len(record.text) > self.MAX_TEXT_LENGTH:
                    raise ValueError("Record text must be non-empty and at most 100,000 characters.")
                try:
                    text_bytes = len(record.text.encode("utf-8"))
                except UnicodeEncodeError as error:
                    raise ValueError("Record text must be valid UTF-8.") from error
                provenance, provenance_bytes = self._derived_provenance(record.provenance)
                total_bytes += text_bytes + provenance_bytes
                if total_bytes > self.MAX_DERIVED_BYTES:
                    raise ValueError("Derived snapshot exceeds the size limit.")
                validated.append((record, provenance))

            generation = str(uuid4())
            points = []
            sparse_count = 0
            for offset in range(0, len(validated), self.BATCH_SIZE):
                batch = validated[offset:offset + self.BATCH_SIZE]
                texts = [record.text for record, _ in batch]
                dense_embeddings = self._embeddings(self._dense_model, texts)
                sparse_embeddings = self._embeddings(self._sparse_model, texts)
                for (record, provenance), dense, sparse in zip(batch, dense_embeddings, sparse_embeddings):
                    sparse_vector = self._sparse_vector(sparse, self.MAX_DERIVED_SPARSE_VALUES)
                    sparse_count += len(sparse_vector.indices)
                    if sparse_count > self.MAX_SNAPSHOT_SPARSE_VALUES:
                        raise ValueError("Derived snapshot exceeds the sparse embedding limit.")
                    point_id = str(uuid5(NAMESPACE_URL, json.dumps(
                        ["derived-record", snapshot_key, generation, record.kind, record.id], ensure_ascii=True,
                    )))
                    points.append(models.PointStruct(
                        id=point_id,
                        vector={"dense": self._dense_vector(dense), "bm25": sparse_vector},
                        payload={"record_type": "record", "snapshot_key": snapshot_key, "generation": generation,
                                 "kind": record.kind, "id": record.id, "text": record.text, "provenance": provenance},
                    ))

            self._derived_collection(create=True)
            if points:
                result = self._client.upsert(self.DERIVED_COLLECTION, points=points, wait=True)
                self._completed(result, "Derived staging")
            marker = models.PointStruct(
                id=self._derived_marker_id(snapshot_key),
                vector={"dense": [1.0] + [0.0] * (self.DIMENSIONS - 1)},
                payload={"record_type": "marker", "snapshot_key": snapshot_key, "generation": generation},
            )
            result = self._client.upsert(self.DERIVED_COLLECTION, points=[marker], wait=True)
            self._completed(result, "Derived publication")
            result = self._client.delete(
                self.DERIVED_COLLECTION,
                points_selector=models.FilterSelector(filter=self._derived_filter(snapshot_key, exclude_generation=generation)),
                wait=True,
            )
            self._completed(result, "Derived cleanup")

    def delete_derived_snapshot(self, snapshot_key: str) -> None:
        """Hide a snapshot and delete its records; retry after a write failure."""
        with self._lock:
            self._ensure_open()
            self._derived_key(snapshot_key, "snapshot_key")
            if not self._derived_collection(create=False):
                return
            result = self._client.delete(
                self.DERIVED_COLLECTION,
                points_selector=models.PointIdsList(points=[self._derived_marker_id(snapshot_key)]), wait=True,
            )
            self._completed(result, "Derived unpublication")
            result = self._client.delete(
                self.DERIVED_COLLECTION,
                points_selector=models.FilterSelector(filter=self._derived_filter(snapshot_key)), wait=True,
            )
            self._completed(result, "Derived deletion")

    def query_derived(
        self, snapshot_key: str, query: str, *, kind: str | None = None, mode: str = "dense", limit: int = 10,
    ) -> list[models.ScoredPoint]:
        """Search the active snapshot using FastEmbed query embeddings."""
        with self._lock:
            self._ensure_open()
            self._derived_key(snapshot_key, "snapshot_key")
            if not isinstance(query, str) or not query.strip() or len(query) > self.MAX_QUERY_LENGTH:
                raise ValueError("query must be non-empty and at most 10,000 characters.")
            if kind is not None and (not isinstance(kind, str) or kind not in self.DERIVED_KINDS):
                raise ValueError("Unsupported derived kind.")
            if mode not in ("dense", "sparse"):
                raise ValueError("mode must be dense or sparse.")
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= self.MAX_RESULTS:
                raise ValueError("limit must be an integer between 1 and 100.")
            if not self._derived_collection(create=False):
                return []
            markers = self._client.retrieve(self.DERIVED_COLLECTION, ids=[self._derived_marker_id(snapshot_key)], with_payload=True)
            if not markers:
                return []
            payload = markers[0].payload or {}
            generation = payload.get("generation")
            if payload.get("record_type") != "marker" or payload.get("snapshot_key") != snapshot_key or not isinstance(generation, str):
                raise ValueError("Invalid derived snapshot marker.")
            model = self._dense_model if mode == "dense" else self._sparse_model
            embeddings = list(islice(iter(model.query_embed(query)), 2))
            if len(embeddings) != 1:
                raise ValueError("Query embedding count must be one.")
            vector = (self._dense_vector(embeddings[0]) if mode == "dense"
                      else self._sparse_vector(embeddings[0], self.MAX_DERIVED_SPARSE_VALUES))
            query_filter = self._derived_filter(snapshot_key, generation=generation)
            if kind is not None:
                query_filter.must.append(models.FieldCondition(key="kind", match=models.MatchValue(value=kind)))
            return self._client.query_points(
                self.DERIVED_COLLECTION, query=vector, using="dense" if mode == "dense" else "bm25",
                query_filter=query_filter, limit=limit, with_payload=True, with_vectors=False,
            ).points

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._client.close()