from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.ingest.chunk import chunk_text
from api.ingest.worker import IngestionWorker
from api.llm.mock import MockClient
from api.wikidata_worker import WikidataWorker
from api.wikimedia import WikimediaError


TEXT = "AMD and Intel expanded semiconductor research in Malaysia. " * 30


class FakeIndex:
    def __init__(self, path):
        self.owner = threading.get_ident()

    def upsert_chunks(self, article_id, chunks):
        if threading.get_ident() != self.owner:
            raise AssertionError("Index used outside ingestion worker thread")

    def delete_article(self, article_id):
        pass

    def replace_derived_snapshot(self, snapshot_key, records):
        if threading.get_ident() != self.owner:
            raise AssertionError("Index used outside ingestion worker thread")
        self.snapshot = list(records)

    def delete_derived_snapshot(self, snapshot_key):
        if threading.get_ident() != self.owner:
            raise AssertionError("Index used outside ingestion worker thread")
        self.snapshot = []

    def close(self):
        pass


class WikidataWorkerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / "test.db"
        initialize_database(self.database, environment={})
        self.workers = []
        token_patch = patch("api.ingest.runner.chunk_text", side_effect=lambda text: chunk_text(
            text, token_counter=lambda value: len(value.split())))
        token_patch.start()
        self.addCleanup(token_patch.stop)
        self.addCleanup(self.stop_workers)

    def stop_workers(self):
        for worker in self.workers:
            worker.stop()

    def test_transient_http_error_is_visible_and_entity_remains_queued(self):
        attempted = threading.Event()

        def failing_enrich(database_path, *, should_stop, limit):
            attempted.set()
            raise WikimediaError("Wikimedia returned HTTP 429.")

        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('queued', 'Queued', 'queued', 'COMPANY')")
        worker = WikidataWorker(self.database, enrich=failing_enrich, poll_interval=60)
        self.workers.append(worker)
        worker.start()
        self.assertTrue(attempted.wait(3))
        worker.stop()
        self.assertEqual(worker.status()["queued"], 1)
        self.assertIn("HTTP 429", worker.status()["error"])

    def test_slow_wikidata_queue_does_not_block_document_ingestion(self):
        entered = threading.Event()
        release = threading.Event()

        def slow_enrich(database_path, *, should_stop, limit):
            self.assertEqual(limit, 1)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test release timed out")
            return 0

        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('queued', 'Queued entity', 'queued entity', 'COMPANY')")
            article = self.folder / "article.txt"
            article.write_text(TEXT, encoding="utf-8")
            connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES ('article', 'Article', 'text/plain', ?)", (str(article),))

        wikidata = WikidataWorker(self.database, enrich=slow_enrich, poll_interval=0.01)
        self.workers.append(wikidata)
        ingestion = IngestionWorker(self.database, self.folder / "index", index_factory=FakeIndex,
                                    client_factory=lambda settings: (MockClient(), None), poll_interval=0.01)
        self.workers.append(ingestion)
        try:
            wikidata.start()
            self.assertTrue(entered.wait(3))
            ingestion.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with read_connection(self.database) as connection:
                    status = connection.execute("SELECT status FROM articles WHERE id = 'article'").fetchone()[0]
                if status == "completed":
                    break
                self.assertIsNone(ingestion.status()["error"], ingestion.status())
                self.assertNotEqual(status, "failed")
                time.sleep(0.01)
            with read_connection(self.database) as connection:
                error = connection.execute("SELECT error FROM articles WHERE id = 'article'").fetchone()[0]
            self.assertEqual(status, "completed", error)
            self.assertGreaterEqual(wikidata.status()["queued"], 1)
        finally:
            release.set()
