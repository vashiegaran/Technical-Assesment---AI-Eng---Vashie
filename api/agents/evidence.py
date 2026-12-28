from threading import Lock

from api.agents.limits import VIEW_CHARS
from api.tools.types import Source


class EvidenceStore:
    """Thread-safe per-request evidence registry with stable, non-UUID handles."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._sources: dict[str, Source] = {}
        self._handles_by_key: dict[str, str] = {}

    def add(self, source: Source) -> str:
        with self._lock:
            existing = self._handles_by_key.get(source.key)
            if existing is not None:
                stored = self._sources[source.key]
                scores = dict(stored.scores)
                for name, score in source.scores.items():
                    scores[name] = max(scores.get(name, score), score)
                self._sources[source.key] = stored.model_copy(update={"scores": scores})
                return existing

            handle = f"E{len(self._handles_by_key) + 1}"
            self._handles_by_key[source.key] = handle
            self._sources[source.key] = source
            return handle

    def add_many(self, sources: list[Source]) -> list[str]:
        return [self.add(source) for source in sources]

    def get(self, handle: str) -> Source | None:
        with self._lock:
            key = next((key for key, value in self._handles_by_key.items() if value == handle), None)
            return self._sources.get(key) if key is not None else None

    def by_key(self, key: str) -> Source | None:
        with self._lock:
            return self._sources.get(key)

    def handle_of(self, key: str) -> str | None:
        with self._lock:
            return self._handles_by_key.get(key)

    def keys_for(self, handles: list[str]) -> list[str]:
        with self._lock:
            keys_by_handle = {handle: key for key, handle in self._handles_by_key.items()}
            return list(dict.fromkeys(keys_by_handle[handle] for handle in handles if handle in keys_by_handle))

    def all(self) -> list[Source]:
        with self._lock:
            return list(self._sources.values())

    def view_line(self, handle: str) -> str:
        source = self.get(handle)
        if source is None:
            raise KeyError(handle)
        date = source.published_at or "undated"
        publisher = f" ({source.publisher})" if source.publisher else ""
        text = " ".join(source.text[:VIEW_CHARS].split())
        return f"[{handle}] {date} | {source.title}{publisher} | {text}"

    def distinct_articles(self, keys: list[str]) -> int:
        with self._lock:
            return len({self._sources[key].article_id for key in keys
                        if key in self._sources and self._sources[key].article_id is not None})