from collections.abc import Sequence
import logging
import math
import os
from threading import Lock
from typing import Protocol

from api.agents.limits import EMBED_MODEL, RERANK_MODEL


logger = logging.getLogger(__name__)


class ModelProvider(Protocol):
    def rerank(self, query: str, texts: list[str]) -> list[float] | None: ...

    def embed(self, texts: list[str]) -> list[list[float]] | None: ...


class FastEmbedModels:
    """Lazy local reranker and embedder; model failures disable only that capability."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._reranker = None
        self._embedder = None
        self._rerank_failed = False
        self._embed_failed = False
        self._warned_rerank = False
        self._warned_embed = False

    @staticmethod
    def _cache_dir() -> str | None:
        return os.environ.get("FASTEMBED_CACHE_PATH")

    def _load_reranker(self):
        if self._reranker is None and not self._rerank_failed:
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._reranker = TextCrossEncoder(RERANK_MODEL, cache_dir=self._cache_dir())
            except Exception:
                self._rerank_failed = True
                if not self._warned_rerank:
                    logger.warning("Local reranker could not be loaded; falling back to retrieval order.")
                    self._warned_rerank = True
        return self._reranker

    def _load_embedder(self):
        if self._embedder is None and not self._embed_failed:
            try:
                from fastembed import TextEmbedding

                self._embedder = TextEmbedding(EMBED_MODEL, cache_dir=self._cache_dir())
            except Exception:
                self._embed_failed = True
                if not self._warned_embed:
                    logger.warning("Local embedding model could not be loaded; falling back to relevance order.")
                    self._warned_embed = True
        return self._embedder

    def rerank(self, query: str, texts: list[str]) -> list[float] | None:
        with self._lock:
            model = self._load_reranker()
            if model is None:
                return None
            try:
                scores = [float(score) for score in model.rerank(query, texts, batch_size=32)]
                if len(scores) != len(texts) or any(not math.isfinite(score) for score in scores):
                    raise ValueError("Unexpected reranker output.")
                return scores
            except Exception:
                self._rerank_failed = True
                if not self._warned_rerank:
                    logger.warning("Local reranker inference failed; falling back to retrieval order.")
                    self._warned_rerank = True
                return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        with self._lock:
            model = self._load_embedder()
            if model is None:
                return None
            try:
                raw_vectors = list(model.passage_embed(texts))
                if len(raw_vectors) != len(texts):
                    raise ValueError("Unexpected embedding output.")
                vectors = []
                dimensions = None
                for raw_vector in raw_vectors:
                    vector = [float(value) for value in raw_vector]
                    if dimensions is None:
                        dimensions = len(vector)
                    if len(vector) != dimensions or any(not math.isfinite(value) for value in vector):
                        raise ValueError("Invalid embedding vector.")
                    norm = math.sqrt(sum(value * value for value in vector))
                    vectors.append([value / norm for value in vector] if norm else vector)
                return vectors
            except Exception:
                self._embed_failed = True
                if not self._warned_embed:
                    logger.warning("Local embedding inference failed; falling back to relevance order.")
                    self._warned_embed = True
                return None

    def warm_up(self) -> None:
        with self._lock:
            self._load_reranker()
            self._load_embedder()


_DEFAULT_MODELS: FastEmbedModels | None = None
_DEFAULT_MODELS_LOCK = Lock()


def default_models() -> FastEmbedModels:
    global _DEFAULT_MODELS
    with _DEFAULT_MODELS_LOCK:
        if _DEFAULT_MODELS is None:
            _DEFAULT_MODELS = FastEmbedModels()
        return _DEFAULT_MODELS