"""Single-process background ingestion; callers must stop before recovery elsewhere."""

import math
from pathlib import Path
import threading
from uuid import UUID

from api.db import read_connection, write_transaction
from api.graph.store import rebuild_graph
from api.ingest.derived import SNAPSHOT_KEY, build_derived_snapshot, graph_identity, source_identity
from api.ingest.pipeline import ArticleStateError
from api.ingest.runner import ingest_article, recover_interrupted
from api.ingest.vector_index import VectorIndex
from api.llm.client import create_client


_owners_lock = threading.Lock()
_owned_databases = set()
_owned_indexes = set()


class IngestionWorker:
    def __init__(self, database_path: Path, index_path: Path, *, index_factory=VectorIndex,
                 client_factory=create_client, poll_interval=1.0):
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive.")
        self.database_path = Path(database_path).resolve()
        self.index_path = Path(index_path).resolve()
        self.index_factory = index_factory
        self.client_factory = client_factory
        self.poll_interval = poll_interval
        self._lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._index = None
        self._chunk_snapshot = {}
        self._source_identity = None
        self._refresh_requested = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._running = False
        self._starting = False
        self._ready = False
        self._error = None
        self._close_failed = False
        self.upload_directory = None

    def _delete_requested(self, article_id, index):
        with read_connection(self.database_path) as connection:
            article = connection.execute("SELECT id, status, file_path, source_kind, deletion_requested, upload_owned FROM articles WHERE id = ?", (article_id,)).fetchone()
            if article is None or not article["deletion_requested"] or article["status"] == "processing":
                raise RuntimeError("Invalid deletion state.")
            paths = [row[0] for row in connection.execute("SELECT file_path FROM articles WHERE id <> ?", (article_id,))]
        index.delete_article(article_id)
        path = Path(article["file_path"])
        try:
            owned_id = str(UUID(article_id)) == article_id
        except ValueError:
            owned_id = False
        if (self.upload_directory is not None and article["upload_owned"] and article["source_kind"] == "file" and owned_id
                and path.name in {article_id + suffix for suffix in (".txt", ".pdf", ".html", ".htm", ".docx", ".xlsx")}
                and not path.is_symlink() and path.resolve().parent == Path(self.upload_directory).resolve()
                and all(Path(other).resolve() != path.resolve() for other in paths)):
            path.unlink(missing_ok=True)
        with write_transaction(self.database_path) as connection:
            current = connection.execute("SELECT id, status, file_path, source_kind, deletion_requested, upload_owned FROM articles WHERE id = ?", (article_id,)).fetchone()
            if current is None or tuple(current) != tuple(article):
                raise RuntimeError("Document changed during deletion.")
            event_ids = [row[0] for row in connection.execute(
                "SELECT DISTINCT event_sources.event_id FROM event_sources JOIN chunks ON chunks.id = event_sources.chunk_id WHERE chunks.article_id = ?", (article_id,))]
            connection.execute("DELETE FROM chunks WHERE article_id = ?", (article_id,))
            for event_id in event_ids:
                connection.execute("DELETE FROM events WHERE id = ? AND NOT EXISTS (SELECT 1 FROM event_sources WHERE event_id = ?)", (event_id, event_id))
                connection.execute("""UPDATE events SET source_count = (SELECT COUNT(*) FROM event_sources WHERE event_id = ?),
                    article_count = (SELECT COUNT(DISTINCT chunks.article_id) FROM event_sources JOIN chunks ON chunks.id = event_sources.chunk_id WHERE event_sources.event_id = ?),
                    importance = (SELECT MAX(importance) FROM event_sources WHERE event_id = ?),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?""", (event_id, event_id, event_id, event_id))
        identity = self._rebuild_graph()
        with write_transaction(self.database_path) as connection:
            current = connection.execute("SELECT id, status, file_path, source_kind, deletion_requested, upload_owned FROM articles WHERE id = ?", (article_id,)).fetchone()
            if current is None or tuple(current) != tuple(article):
                raise RuntimeError("Document changed during deletion.")
            connection.execute("DELETE FROM articles WHERE id = ?", (article_id,))
        return identity

    def start(self):
        with self._lifecycle_lock, self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._close_failed:
                raise RuntimeError("Worker index closure failed; restart the process.")
            with _owners_lock:
                if self.database_path in _owned_databases or self.index_path in _owned_indexes:
                    raise RuntimeError("Database or index already owned by an ingestion worker.")
                _owned_databases.add(self.database_path)
                _owned_indexes.add(self.index_path)
            self._stop.clear()
            self._refresh_requested.clear()
            self._running = self._starting = True
            self._ready = False
            self._chunk_snapshot = {}
            self._error = None
            self._thread = threading.Thread(target=self._run, name="ingestion-worker", daemon=True)
            try:
                self._thread.start()
            except BaseException:
                self._running = self._starting = False
                self._error = "Worker could not start."
                with _owners_lock:
                    _owned_databases.discard(self.database_path)
                    _owned_indexes.discard(self.index_path)
                raise

    def stop(self):
        if self._thread is threading.current_thread():
            raise RuntimeError("Worker cannot join itself.")
        with self._lifecycle_lock:
            with self._lock:
                thread = self._thread
                self._stop.set()
                self._ready = False
            if thread is not None:
                thread.join()

    def status(self):
        with self._lock:
            return {"running": self._running, "starting": self._starting,
                    "ready": self._ready, "error": self._error}

    def search_chunks(self, query, mode="dense", limit=10):
        """Reconcile completed chunks, then return fresh SQLite-backed search results.

        The first query embeds completed chunks, including legacy points. Every
        query scans their current SQLite state and holds the worker index lock.
        SQLite and Qdrant cannot provide a cross-process transaction.
        """
        if not isinstance(query, str) or not query.strip() or len(query) > VectorIndex.MAX_QUERY_LENGTH:
            raise ValueError("Invalid query.")
        if mode not in ("dense", "sparse"):
            raise ValueError("Invalid search mode.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= VectorIndex.MAX_RESULTS:
            raise ValueError("Invalid result limit.")
        with self._lock:
            if not self._ready or self._index is None or self._stop.is_set():
                raise RuntimeError("Chunk index is not ready.")
        with self._index_lock:
            with self._lock:
                if not self._ready or self._index is None or self._stop.is_set():
                    raise RuntimeError("Chunk index is not ready.")
                index = self._index
                expected_source = self._source_identity
            stale = False
            unavailable = False
            try:
                def snapshot():
                    with read_connection(self.database_path) as connection:
                        connection.execute("BEGIN")
                        pending = connection.execute(
                            "SELECT 1 FROM articles WHERE deletion_requested = 1 LIMIT 1"
                        ).fetchone()
                        rows = connection.execute(
                            "SELECT c.id, c.article_id, c.position, c.text FROM chunks c "
                            "JOIN articles a ON a.id = c.article_id "
                            "WHERE a.status = 'completed' AND a.deletion_requested = 0 ORDER BY c.id"
                        ).fetchall()
                        return bool(pending), {row["id"]: (row["article_id"], row["position"], row["text"]) for row in rows}

                pending, current = snapshot()
                stale = pending or source_identity(self.database_path) != expected_source
                if stale:
                    raise RuntimeError("Chunk index is not ready.")
                changed = {}
                for chunk_id, (article_id, position, text) in current.items():
                    if self._chunk_snapshot.get(chunk_id) != (article_id, position, text):
                        changed.setdefault(article_id, []).append((chunk_id, text, position))
                for article_id, chunks in changed.items():
                    for offset in range(0, len(chunks), VectorIndex.MAX_CHUNKS):
                        index.upsert_chunks(article_id, chunks[offset:offset + VectorIndex.MAX_CHUNKS])
                points = index.query_chunks(query, mode=mode, limit=limit, chunk_ids=list(current))
                results = []
                with read_connection(self.database_path) as connection:
                    connection.execute("BEGIN")
                    for point in points:
                        chunk_id = str(point.id)
                        row = connection.execute(
                            "SELECT c.article_id, c.position, c.text FROM chunks c "
                            "JOIN articles a ON a.id = c.article_id WHERE c.id = ? "
                            "AND a.status = 'completed' AND a.deletion_requested = 0", (chunk_id,)
                        ).fetchone()
                        if row is None or tuple(row) != current.get(chunk_id):
                            stale = True
                            break
                        payload = point.payload or {}
                        if payload.get("article_id") != row["article_id"] or payload.get("position") != row["position"]:
                            stale = True
                            break
                        results.append({"article_id": row["article_id"], "chunk_id": chunk_id,
                                        "position": row["position"], "text": row["text"], "score": point.score})
                pending, after = snapshot()
                stale = stale or pending or after != current or source_identity(self.database_path) != expected_source
                if stale:
                    raise RuntimeError("Chunk index is not ready.")
                with self._lock:
                    unavailable = not self._ready or self._index is not index or self._stop.is_set()
                if unavailable:
                    raise RuntimeError("Chunk index is not ready.")
                self._chunk_snapshot = current
                return results
            except Exception:
                with self._lock:
                    if stale:
                        self._ready = False
                        if not pending:
                            self._refresh_requested.set()
                    elif not unavailable:
                        self._ready = False
                        self._error = "Chunk search failed."
                        self._stop.set()
                raise

    def search_derived(self, query, kind=None, mode='dense', limit=10):
        """Return serializable active records or reject an unavailable snapshot.

        This must be the only search entry point for the worker-owned snapshot.
        Freshness checks scan relevant SQLite rows before and after each search.
        """
        with self._lock:
            if not self._ready or self._index is None:
                raise RuntimeError("Derived index is not ready.")
        with self._index_lock:
            with self._lock:
                if not self._ready or self._index is None or self._stop.is_set():
                    raise RuntimeError("Derived index is not ready.")
                index = self._index
                expected_source = self._source_identity
            if not isinstance(query, str) or not query.strip() or len(query) > VectorIndex.MAX_QUERY_LENGTH:
                raise ValueError("Invalid query.")
            if kind is not None and (not isinstance(kind, str) or kind not in VectorIndex.DERIVED_KINDS):
                raise ValueError("Unsupported derived kind.")
            if mode not in ("dense", "sparse"):
                raise ValueError("Invalid search mode.")
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= VectorIndex.MAX_RESULTS:
                raise ValueError("Invalid result limit.")
            pending = False
            changed = False
            unavailable = False
            try:
                with read_connection(self.database_path) as connection:
                    pending = bool(connection.execute(
                        "SELECT 1 FROM articles WHERE deletion_requested = 1 LIMIT 1"
                    ).fetchone())
                if pending:
                    with self._lock:
                        self._ready = False
                    raise RuntimeError("Derived index is not ready.")
                changed = source_identity(self.database_path) != expected_source
                if changed:
                    with self._lock:
                        self._ready = False
                        self._refresh_requested.set()
                    raise RuntimeError("Derived index is not ready.")
                points = index.query_derived(SNAPSHOT_KEY, query, kind=kind, mode=mode, limit=limit)
                results = [{"kind": point.payload["kind"], "id": point.payload["id"],
                            "text": point.payload["text"], "provenance": point.payload["provenance"],
                            "score": point.score} for point in points]
                with read_connection(self.database_path) as connection:
                    pending = connection.execute(
                        "SELECT 1 FROM articles WHERE deletion_requested = 1 LIMIT 1"
                    ).fetchone()
                if pending:
                    with self._lock:
                        self._ready = False
                    raise RuntimeError("Derived index is not ready.")
                changed = source_identity(self.database_path) != expected_source
                if changed:
                    with self._lock:
                        self._ready = False
                        self._refresh_requested.set()
                    raise RuntimeError("Derived index is not ready.")
                with self._lock:
                    unavailable = not self._ready or self._index is not index or self._stop.is_set()
                if unavailable:
                    raise RuntimeError("Derived index is not ready.")
                return results
            except Exception:
                if not pending and not changed and not unavailable:
                    with self._lock:
                        self._ready = False
                        self._error = "Derived search failed."
                        self._stop.set()
                raise

    def _rebuild_graph(self):
        identity = graph_identity(self.database_path)
        rebuild_graph(self.database_path)
        return identity

    def _invalidate_derived(self, index):
        with self._lock:
            self._ready = False
        with self._index_lock:
            index.delete_derived_snapshot(SNAPSHOT_KEY)

    def _refresh_derived(self, index, identity):
        snapshot = build_derived_snapshot(self.database_path, expected_graph=identity, include_identity=True)
        if snapshot is None:
            with self._lock:
                self._starting = False
            return
        records, expected_source = snapshot
        with self._index_lock:
            index.replace_derived_snapshot(SNAPSHOT_KEY, records)
            with read_connection(self.database_path) as connection:
                pending = connection.execute(
                    "SELECT 1 FROM articles WHERE deletion_requested = 1 LIMIT 1"
                ).fetchone()
            changed = source_identity(self.database_path) != expected_source
            with self._lock:
                self._starting = False
                self._source_identity = expected_source
                self._ready = not self._stop.is_set() and pending is None and not changed
                if changed and not pending:
                    self._refresh_requested.set()
            if pending or changed or self._stop.is_set():
                index.delete_derived_snapshot(SNAPSHOT_KEY)

    def _run(self):
        index = None
        error = None
        close_failed = False
        try:
            try:
                index = self.index_factory(self.index_path)
                with self._lock:
                    self._index = index
            except BaseException:
                error = "Index initialization failed."
                return
            if self._stop.is_set():
                return
            try:
                self._invalidate_derived(index)
                recover_interrupted(database_path=self.database_path, index=index)
                with read_connection(self.database_path) as connection:
                    deletions = [row[0] for row in connection.execute("SELECT id FROM articles WHERE deletion_requested = 1 ORDER BY id")]
                for article_id in deletions:
                    self._delete_requested(article_id, index)
                identity = self._rebuild_graph()
                self._refresh_derived(index, identity)
            except BaseException:
                error = "Worker recovery failed."
                return
            while not self._stop.is_set():
                if self._refresh_requested.is_set():
                    self._refresh_requested.clear()
                    self._invalidate_derived(index)
                    identity = self._rebuild_graph()
                    self._refresh_derived(index, identity)
                    continue
                with read_connection(self.database_path) as connection:
                    deletion = connection.execute("SELECT id FROM articles WHERE deletion_requested = 1 ORDER BY created_at, id LIMIT 1").fetchone()
                    article = connection.execute(
                        "SELECT id FROM articles WHERE status = 'pending' AND deletion_requested = 0 ORDER BY created_at, id LIMIT 1"
                    ).fetchone() if deletion is None else None
                    settings = dict(connection.execute("SELECT key, value FROM settings")) if article else None
                if deletion is not None:
                    self._invalidate_derived(index)
                    identity = self._delete_requested(deletion["id"], index)
                    self._refresh_derived(index, identity)
                    continue
                if article is None:
                    with self._lock:
                        expected_source = self._source_identity if self._ready else None
                    if expected_source is not None and source_identity(self.database_path) != expected_source:
                        with self._lock:
                            self._ready = False
                            self._refresh_requested.set()
                        continue
                    self._stop.wait(self.poll_interval)
                    continue
                if self._stop.is_set():
                    break
                client, warning = self.client_factory(settings)
                if warning or self._stop.is_set():
                    close = getattr(client, "close", None)
                    if close is not None:
                        close()
                    if warning:
                        error = "Configured LLM provider is unavailable."
                    return
                try:
                    self._invalidate_derived(index)
                    try:
                        outcome = ingest_article(article["id"], database_path=self.database_path,
                                                 index=index, client=client)
                    except Exception as exception:
                        with read_connection(self.database_path) as connection:
                            state = connection.execute("SELECT status, deletion_requested FROM articles WHERE id = ?", (article["id"],)).fetchone()
                        if (isinstance(exception, ArticleStateError) and state is not None
                                and state["deletion_requested"] and state["status"] == "pending"):
                            identity = self._rebuild_graph()
                            self._refresh_derived(index, identity)
                            continue
                        if state is None or state["status"] != "failed":
                            error = "Ingestion stopped with an uncertain article state."
                            return
                        identity = self._rebuild_graph()
                        self._refresh_derived(index, identity)
                        continue
                finally:
                    close = getattr(client, "close", None)
                    if close is not None:
                        close()
                if outcome.status == "completed":
                    identity = self._rebuild_graph()
                    self._refresh_derived(index, identity)
                else:
                    with read_connection(self.database_path) as connection:
                        state = connection.execute("SELECT status FROM articles WHERE id = ?", (article["id"],)).fetchone()
                    if outcome.status != "duplicate" or state is None or state["status"] != "failed":
                        error = "Ingestion stopped with an uncertain article state."
                        return
                    identity = self._rebuild_graph()
                    self._refresh_derived(index, identity)
        except BaseException:
            error = "Worker processing failed."
        finally:
            with self._lock:
                self._ready = False
                self._starting = False
                error = error or self._error
                self._error = error
            if index is not None:
                with self._index_lock:
                    try:
                        index.delete_derived_snapshot(SNAPSHOT_KEY)
                    except BaseException:
                        error = "Derived snapshot cleanup failed."
                    try:
                        index.close()
                    except BaseException:
                        close_failed = True
                        error = "Index closure failed."
            with self._lock:
                self._index = None
                self._source_identity = None
                self._error = error
                self._close_failed = close_failed
                self._running = False
                if not close_failed:
                    with _owners_lock:
                        _owned_databases.discard(self.database_path)
                        _owned_indexes.discard(self.index_path)