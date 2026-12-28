from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from api.db import initialize_database, read_connection, write_transaction
from api.graph.store import rebuild_graph
from api.ingest.chunk import chunk_text
from api.ingest.worker import IngestionWorker
from api.llm.mock import MockClient


TEXT = "AMD and Intel expanded semiconductor research in Malaysia. " * 30


class FakeIndex:
    def __init__(self, path):
        self.path = path
        self.owner = threading.get_ident()
        self.operations = []
        self.snapshot = []
        self.closed = False
        self.fail_upsert = set()
        self.fail_delete = set()
        self.entered = None
        self.release = None

    def record(self, operation, article_id=None):
        if self.closed or threading.get_ident() != self.owner:
            raise AssertionError("Index used after close or outside its owner thread")
        self.operations.append((operation, article_id))

    def upsert_chunks(self, article_id, chunks):
        self.record("upsert", article_id)
        if self.entered is not None:
            self.entered.set()
            if not self.release.wait(5):
                raise TimeoutError("Test release timed out")
        if article_id in self.fail_upsert:
            raise RuntimeError("secret upsert detail")

    def delete_article(self, article_id):
        self.record("delete", article_id)
        if article_id in self.fail_delete:
            raise RuntimeError("secret cleanup detail")

    def replace_derived_snapshot(self, snapshot_key, records):
        if self.closed or threading.get_ident() != self.owner:
            raise AssertionError("Index used after close or outside its owner thread")
        self.snapshot = list(records)

    def delete_derived_snapshot(self, snapshot_key):
        if self.closed or threading.get_ident() != self.owner:
            raise AssertionError("Index used after close or outside its owner thread")
        self.snapshot = []

    def query_derived(self, snapshot_key, query, *, kind=None, mode='dense', limit=10):
        if self.closed:
            raise AssertionError("Index used after close")
        return [SimpleNamespace(payload={"kind": item.kind, "id": item.id, "text": item.text,
                                         "provenance": item.provenance}, score=1.0)
                for item in self.snapshot if kind is None or item.kind == kind][:limit]

    def close(self):
        self.record("close")
        self.closed = True


class IngestionWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.database = self.folder / "test.db"
        initialize_database(self.database, environment={})
        self.indexes = []
        self.workers = []
        token_patch = patch("api.ingest.runner.chunk_text", side_effect=lambda text: chunk_text(
            text, token_counter=lambda value: len(value.split())))
        token_patch.start()
        self.addCleanup(token_patch.stop)
        self.addCleanup(self.stop_workers)

    def stop_workers(self):
        for worker in self.workers:
            worker.stop()

    def index_factory(self, path):
        index = FakeIndex(path)
        self.indexes.append(index)
        return index

    def make_worker(self, **kwargs):
        kwargs.setdefault("index_factory", self.index_factory)
        kwargs.setdefault("client_factory", lambda settings: (MockClient(), None))
        worker = IngestionWorker(self.database, self.folder / "index", poll_interval=0.01, **kwargs)
        self.workers.append(worker)
        return worker

    def add_article(self, article_id, *, status="pending", order=0):
        path = self.folder / f"{article_id}.txt"
        path.write_text(TEXT + article_id, encoding="utf-8")
        with write_transaction(self.database) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path, status, created_at) "
                "VALUES (?, ?, 'text/plain', ?, ?, ?)",
                (article_id, article_id, str(path), status, f"2024-01-01T00:00:{order:02d}Z"),
            )

    def article_status(self, article_id):
        with read_connection(self.database) as connection:
            return connection.execute("SELECT status FROM articles WHERE id = ?", (article_id,)).fetchone()[0]

    def wait_for(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.01)
        self.fail("Timed out waiting for worker state")

    def test_order_settings_graph_and_thread_ownership(self):
        self.add_article("second", order=2)
        self.add_article("first", order=1)
        settings_seen = []
        rebuilds = []

        def client_factory(settings):
            settings_seen.append(settings["llm_model"])
            if len(settings_seen) == 1:
                with write_transaction(self.database) as connection:
                    connection.execute("UPDATE settings SET value = 'changed-model' WHERE key = 'llm_model'")
            return MockClient(), None

        def track_rebuild(path):
            rebuilds.append(threading.get_ident())
            return rebuild_graph(path)

        worker = self.make_worker(client_factory=client_factory)
        with patch("api.ingest.worker.rebuild_graph", side_effect=track_rebuild):
            worker.start()
            self.wait_for(lambda: len(rebuilds) == 3 and self.article_status("second") == "completed"
                          and worker.status()["ready"])
            self.assertEqual(worker.status(), {"running": True, "starting": False, "ready": True, "error": None})
            self.assertEqual({record.id for record in self.indexes[0].snapshot if record.kind == 'article_summary'},
                             {'first', 'second'})
            self.assertEqual({record['id'] for record in worker.search_derived('summary', kind='article_summary')},
                             {'first', 'second'})
            worker.stop()
        index = self.indexes[0]
        self.assertEqual([article for op, article in index.operations if op == "upsert"], ["first", "second"])
        self.assertEqual(settings_seen[-1], "changed-model")
        self.assertNotEqual(settings_seen[0], settings_seen[1])
        self.assertEqual(rebuilds, [index.owner] * 3)
        self.assertEqual(index.operations[-1], ("close", None))
        self.assertEqual(worker.status(), {"running": False, "starting": False, "ready": False, "error": None})

    def test_recovery_before_processing(self):
        self.add_article("interrupted", status="processing")
        worker = self.make_worker()
        worker.start()
        self.wait_for(lambda: self.article_status("interrupted") == "completed")
        worker.stop()
        self.assertEqual(self.indexes[0].operations[:2], [("delete", "interrupted"), ("upsert", "interrupted")])

    def test_completed_deletion_preserves_shared_evidence_and_unowned_files(self):
        first = str(uuid4())
        self.add_article(first)
        self.add_article("other")
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET status = 'completed', content_hash = ? WHERE id = ?", ('a' * 64, first))
            connection.execute("UPDATE articles SET status = 'completed', content_hash = ? WHERE id = 'other'", ('b' * 64,))
            connection.execute("UPDATE articles SET deletion_requested = 1, upload_owned = 1 WHERE id = ?", (first,))
            connection.executemany("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, ?, 0, 'evidence', 1)", [("c1", first), ("c2", "other")])
            connection.execute("INSERT INTO events (id, date, precision, what, importance, source_count, article_count) VALUES ('event', '2024', 'year', 'News', 90, 2, 2)")
            connection.executemany("INSERT INTO event_sources (event_id, chunk_id, reported_date, precision, what, importance) VALUES ('event', ?, '2024', 'year', 'News', ?)", [("c1", 90), ("c2", 40)])
        worker = self.make_worker()
        worker.upload_directory = self.folder
        worker.start()
        def deleted(article_id):
            with read_connection(self.database) as connection:
                return connection.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone() is None
        self.wait_for(lambda: deleted(first))
        self.assertFalse((self.folder / f"{first}.txt").exists())
        with read_connection(self.database) as connection:
            self.assertEqual(tuple(connection.execute("SELECT source_count, article_count, importance FROM events").fetchone()), (1, 1, 40))
            self.assertEqual(connection.execute("SELECT chunk_id FROM event_sources").fetchone()[0], "c2")
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = 'other'")
        self.wait_for(lambda: deleted("other"))
        worker.stop()
        self.assertTrue((self.folder / "other.txt").exists())
        with read_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        self.assertEqual([operation for operation in self.indexes[0].operations if operation[0] == "delete"], [("delete", first), ("delete", "other")])

    def test_deletion_restarts_after_graph_failure(self):
        self.add_article("interrupted")
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET status = 'failed', deletion_requested = 1 WHERE id = 'interrupted'")
            connection.execute("INSERT INTO chunks VALUES ('old', 'interrupted', 0, 'evidence', 1)")
        worker = self.make_worker()
        with patch("api.ingest.worker.rebuild_graph", side_effect=RuntimeError("private detail")):
            worker.start()
            self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(worker.status()["error"], "Worker recovery failed.")
        with read_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT deletion_requested FROM articles WHERE id = 'interrupted'").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)
        worker.start()
        def deleted():
            with read_connection(self.database) as connection:
                return connection.execute("SELECT 1 FROM articles WHERE id = 'interrupted'").fetchone() is None
        self.wait_for(deleted)
        worker.stop()
        self.assertEqual([index.operations[0] for index in self.indexes], [("delete", "interrupted"), ("delete", "interrupted")])

    def test_vector_deletion_failure_keeps_intent_and_file(self):
        article_id = str(uuid4())
        self.add_article(article_id)
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1, upload_owned = 1 WHERE id = ?", (article_id,))
        def factory(path):
            index = self.index_factory(path)
            index.fail_delete.add(article_id)
            return index
        worker = self.make_worker(index_factory=factory)
        worker.upload_directory = self.folder
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(worker.status()["error"], "Worker recovery failed.")
        self.assertTrue((self.folder / f"{article_id}.txt").exists())
        with read_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT deletion_requested FROM articles WHERE id = ?", (article_id,)).fetchone()[0], 1)

    def test_file_referenced_by_another_article_is_preserved(self):
        article_id = str(uuid4())
        self.add_article(article_id)
        self.add_article("other", status="failed")
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET file_path = ? WHERE id = 'other'", (str(self.folder / f"{article_id}.txt"),))
            connection.execute("UPDATE articles SET deletion_requested = 1, upload_owned = 1 WHERE id = ?", (article_id,))
        worker = self.make_worker()
        worker.upload_directory = self.folder
        worker.start()
        def deleted():
            with read_connection(self.database) as connection:
                return connection.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone() is None
        self.wait_for(deleted)
        worker.stop()
        self.assertTrue((self.folder / f"{article_id}.txt").exists())

    def test_uuid_shaped_unowned_file_is_preserved(self):
        article_id = str(uuid4())
        self.add_article(article_id)
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = ?", (article_id,))
        worker = self.make_worker()
        worker.upload_directory = self.folder
        worker.start()
        def deleted():
            with read_connection(self.database) as connection:
                return connection.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone() is None
        self.wait_for(deleted)
        worker.stop()
        self.assertTrue((self.folder / f"{article_id}.txt").exists())

    def test_client_close_failure_is_reported_after_ingestion_failure(self):
        self.add_article("bad")
        class BadClient(MockClient):
            def close(self):
                raise RuntimeError("private close detail")
        def factory(path):
            index = self.index_factory(path)
            index.fail_upsert.add("bad")
            return index
        worker = self.make_worker(index_factory=factory, client_factory=lambda settings: (BadClient(), None))
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(self.article_status("bad"), "failed")
        self.assertEqual(worker.status()["error"], "Worker processing failed.")

    def test_initialization_is_background_and_failure_is_sanitized(self):
        entered, release = threading.Event(), threading.Event()

        def fail_index(path):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test release timed out")
            raise RuntimeError("secret initialization detail")

        worker = self.make_worker(index_factory=fail_index)
        try:
            worker.start()
            self.assertTrue(entered.wait(5))
            self.assertEqual(worker.status(), {"running": True, "starting": True, "ready": False, "error": None})
        finally:
            release.set()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(worker.status(), {"running": False, "starting": False, "ready": False,
                                           "error": "Index initialization failed."})

    def test_recovery_failure_stops_and_closes(self):
        self.add_article("interrupted", status="processing")
        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO chunks VALUES ('old', 'interrupted', 0, 'old', 1)")
        worker = self.make_worker()
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(worker.status()["error"], "Worker recovery failed.")
        self.assertFalse(worker.status()["ready"])
        self.assertEqual(self.article_status("interrupted"), "processing")
        self.assertEqual(self.indexes[0].operations, [("close", None)])

    def test_safe_failure_continues_to_next_article(self):
        self.add_article("bad", order=1)
        self.add_article("good", order=2)

        def factory(path):
            index = self.index_factory(path)
            index.fail_upsert.add("bad")
            return index

        worker = self.make_worker(index_factory=factory)
        worker.start()
        self.wait_for(lambda: self.article_status("good") == "completed" and worker.status()["ready"])
        self.assertEqual(self.article_status("bad"), "failed")
        self.assertTrue(worker.status()["ready"])
        worker.stop()
        self.assertEqual([item for item in self.indexes[0].operations if item[0] == "delete"], [("delete", "bad")])

    def test_duplicate_is_cleaned_and_does_not_block_later_articles(self):
        self.add_article("first", order=1)
        self.add_article("duplicate", order=2)
        self.add_article("last", order=3)
        (self.folder / "duplicate.txt").write_text(TEXT + "first", encoding="utf-8")
        worker = self.make_worker()
        worker.start()
        self.wait_for(lambda: self.article_status("last") == "completed")
        worker.stop()
        self.assertEqual(self.article_status("duplicate"), "failed")
        self.assertIn(("delete", "duplicate"), self.indexes[0].operations)
        self.assertIsNone(worker.status()["error"])

    def test_client_failure_stops_without_claiming_article(self):
        self.add_article("first")

        def fail_client(settings):
            raise RuntimeError("secret provider detail")

        worker = self.make_worker(client_factory=fail_client)
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(self.article_status("first"), "pending")
        self.assertEqual(worker.status()["error"], "Worker processing failed.")
        self.assertTrue(self.indexes[0].closed)

    def test_missing_provider_key_stops_without_mock_ingestion(self):
        self.add_article("first")
        worker = self.make_worker(client_factory=lambda settings: (MockClient(), "missing key"))
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(self.article_status("first"), "pending")
        self.assertEqual(worker.status()["error"], "Configured LLM provider is unavailable.")
        self.assertTrue(self.indexes[0].closed)

    def test_uncertain_cleanup_stops_before_next_article(self):
        self.add_article("bad", order=1)
        self.add_article("good", order=2)

        def factory(path):
            index = self.index_factory(path)
            index.fail_upsert.add("bad")
            index.fail_delete.add("bad")
            return index

        worker = self.make_worker(index_factory=factory)
        worker.start()
        self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(self.article_status("bad"), "processing")
        self.assertEqual(self.article_status("good"), "pending")
        self.assertEqual(worker.status()["error"], "Ingestion stopped with an uncertain article state.")
        self.assertTrue(self.indexes[0].closed)

    def test_graph_rebuild_failure_stops_processing(self):
        self.add_article("first", order=1)
        self.add_article("second", order=2)
        calls = []

        def fail_after_recovery(path):
            calls.append(path)
            if len(calls) > 1:
                raise RuntimeError("secret graph detail")
            return rebuild_graph(path)

        worker = self.make_worker()
        with patch("api.ingest.worker.rebuild_graph", side_effect=fail_after_recovery):
            worker.start()
            self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(self.article_status("first"), "completed")
        self.assertEqual(self.article_status("second"), "pending")
        self.assertEqual(worker.status()["error"], "Worker processing failed.")
        self.assertTrue(self.indexes[0].closed)

    def test_startup_graph_rebuild_failure_never_reports_ready(self):
        worker = self.make_worker()
        with patch("api.ingest.worker.rebuild_graph", side_effect=RuntimeError("secret graph detail")):
            worker.start()
            self.wait_for(lambda: not worker.status()["running"])
        self.assertEqual(worker.status(), {"running": False, "starting": False, "ready": False,
                                           "error": "Worker recovery failed."})
        self.assertTrue(self.indexes[0].closed)

    def test_stop_during_initialization_waits_then_closes(self):
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

        def factory(path):
            index = self.index_factory(path)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test release timed out")
            return index

        worker = self.make_worker(index_factory=factory)
        worker.start()
        stopper = None
        try:
            self.assertTrue(entered.wait(5))
            stopper = threading.Thread(target=lambda: (worker.stop(), stopped.set()))
            stopper.start()
            self.assertFalse(stopped.wait(0.05))
        finally:
            release.set()
            if stopper is not None:
                stopper.join(5)
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.indexes[0].operations, [("close", None)])
        self.assertFalse(worker.status()["running"])

    def test_stop_waits_for_inflight_work_and_closes_on_owner_thread(self):
        self.add_article("first", order=1)
        self.add_article("second", order=2)
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

        def factory(path):
            index = self.index_factory(path)
            index.entered, index.release = entered, release
            return index

        worker = self.make_worker(index_factory=factory)
        worker.start()
        stopper = None
        try:
            self.assertTrue(entered.wait(5))
            stopper = threading.Thread(target=lambda: (worker.stop(), stopped.set()))
            stopper.start()
            self.wait_for(lambda: not worker.status()["ready"])
            self.assertFalse(stopped.is_set())
            self.assertFalse(self.indexes[0].closed)
        finally:
            release.set()
            if stopper is not None:
                stopper.join(5)
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.article_status("first"), "completed")
        self.assertEqual(self.article_status("second"), "pending")
        self.assertEqual(self.indexes[0].operations[-1], ("close", None))
        self.assertFalse(worker.status()["running"])

    def test_only_one_worker_can_own_database_or_index(self):
        worker = self.make_worker()
        other = self.make_worker()
        worker.start()
        self.wait_for(lambda: worker.status()["ready"])
        with self.assertRaises(RuntimeError):
            other.start()
        worker.stop()
        other.start()
        self.wait_for(lambda: other.status()["ready"])
        other.stop()


if __name__ == "__main__":
    unittest.main()