"""Single-process background ingestion; callers must stop before recovery elsewhere."""

import math
from pathlib import Path
import threading
from uuid import UUID

from api.db import read_connection, write_transaction
from api.graph.store import rebuild_graph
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
        rebuild_graph(self.database_path)
        with write_transaction(self.database_path) as connection:
            current = connection.execute("SELECT id, status, file_path, source_kind, deletion_requested, upload_owned FROM articles WHERE id = ?", (article_id,)).fetchone()
            if current is None or tuple(current) != tuple(article):
                raise RuntimeError("Document changed during deletion.")
            connection.execute("DELETE FROM articles WHERE id = ?", (article_id,))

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
            self._running = self._starting = True
            self._ready = False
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

    def _run(self):
        index = None
        error = None
        close_failed = False
        try:
            try:
                index = self.index_factory(self.index_path)
            except BaseException:
                error = "Index initialization failed."
                return
            if self._stop.is_set():
                return
            try:
                recover_interrupted(database_path=self.database_path, index=index)
                with read_connection(self.database_path) as connection:
                    deletions = [row[0] for row in connection.execute("SELECT id FROM articles WHERE deletion_requested = 1 ORDER BY id")]
                for article_id in deletions:
                    self._delete_requested(article_id, index)
                rebuild_graph(self.database_path)
            except BaseException:
                error = "Worker recovery failed."
                return
            with self._lock:
                self._starting = False
                self._ready = not self._stop.is_set()
            while not self._stop.is_set():
                with read_connection(self.database_path) as connection:
                    deletion = connection.execute("SELECT id FROM articles WHERE deletion_requested = 1 ORDER BY created_at, id LIMIT 1").fetchone()
                    article = connection.execute(
                        "SELECT id FROM articles WHERE status = 'pending' AND deletion_requested = 0 ORDER BY created_at, id LIMIT 1"
                    ).fetchone() if deletion is None else None
                    settings = dict(connection.execute("SELECT key, value FROM settings")) if article else None
                if deletion is not None:
                    self._delete_requested(deletion["id"], index)
                    continue
                if article is None:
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
                    try:
                        outcome = ingest_article(article["id"], database_path=self.database_path,
                                                 index=index, client=client)
                    except Exception as exception:
                        with read_connection(self.database_path) as connection:
                            state = connection.execute("SELECT status, deletion_requested FROM articles WHERE id = ?", (article["id"],)).fetchone()
                        if (isinstance(exception, ArticleStateError) and state is not None
                                and state["deletion_requested"] and state["status"] == "pending"):
                            continue
                        if state is None or state["status"] != "failed":
                            error = "Ingestion stopped with an uncertain article state."
                            return
                        continue
                finally:
                    close = getattr(client, "close", None)
                    if close is not None:
                        close()
                if outcome.status == "completed":
                    rebuild_graph(self.database_path)
                else:
                    with read_connection(self.database_path) as connection:
                        state = connection.execute("SELECT status FROM articles WHERE id = ?", (article["id"],)).fetchone()
                    if outcome.status != "duplicate" or state is None or state["status"] != "failed":
                        error = "Ingestion stopped with an uncertain article state."
                        return
        except BaseException:
            error = "Worker processing failed."
        finally:
            with self._lock:
                self._ready = False
                self._starting = False
                self._error = error
            if index is not None:
                try:
                    index.close()
                except BaseException:
                    close_failed = True
                    error = "Index closure failed."
            with self._lock:
                self._error = error
                self._close_failed = close_failed
                self._running = False
                if not close_failed:
                    with _owners_lock:
                        _owned_databases.discard(self.database_path)
                        _owned_indexes.discard(self.index_path)