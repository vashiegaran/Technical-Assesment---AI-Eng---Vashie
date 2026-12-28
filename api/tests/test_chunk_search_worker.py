from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from api.db import initialize_database, write_transaction
from api.ingest.vector_index import VectorIndex
from api.ingest.worker import IngestionWorker
from api.main import create_app
from api.tests.test_derived_vector_index import DenseModel, SparseModel


class ChunkSearchWorkerTests(unittest.TestCase):
    def setUp(self):
        guard = patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access'))
        guard.start()
        self.addCleanup(guard.stop)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.database = self.folder / "test.db"
        initialize_database(self.database, environment={})
        self.live, self.failed, self.orphan = (str(uuid4()) for _ in range(3))
        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO articles (id, title, media_type, file_path, status, content_hash) "
                               "VALUES ('live', 'live', 'text/plain', 'live', 'completed', ?)", ('a' * 64,))
            connection.execute("INSERT INTO articles (id, title, media_type, file_path, status) "
                               "VALUES ('failed', 'failed', 'text/plain', 'failed', 'failed')")
            connection.execute("INSERT INTO chunks VALUES (?, 'live', 0, 'red source', 1)", (self.live,))
            connection.execute("INSERT INTO chunks VALUES (?, 'failed', 0, 'red failed', 1)", (self.failed,))
        self.entered, self.release = threading.Event(), threading.Event()
        self.block = False
        owner = self

        class TestIndex(VectorIndex):
            def __init__(self, path):
                super().__init__(path, dense_model=DenseModel(), sparse_model=SparseModel())
                self.upsert_chunks('live', [(owner.live, 'blue stale', 0)])
                self.upsert_chunks('failed', [(owner.failed, 'red failed', 0)])
                self.upsert_chunks('orphan', [(owner.orphan, 'red orphan', 0)])

            def query_chunks(self, *args, **kwargs):
                if owner.block:
                    owner.entered.set()
                    if not owner.release.wait(5):
                        raise TimeoutError('Query did not unblock')
                return super().query_chunks(*args, **kwargs)

        self.worker = IngestionWorker(self.database, self.folder / 'index', index_factory=TestIndex,
                                      poll_interval=0.01)
        self.addCleanup(self.worker.stop)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.01)
        self.fail('Timed out waiting for worker')

    def start_worker(self):
        self.worker.start()
        self.wait_for(lambda: self.worker.status()['ready'] or not self.worker.status()['running'])
        self.assertTrue(self.worker.status()['ready'], self.worker.status())

    def test_reconciles_old_vectors_and_only_returns_current_completed_rows(self):
        with self.assertRaises(RuntimeError):
            self.worker.search_chunks('red')
        self.start_worker()
        results = self.worker.search_chunks('red', mode='sparse', limit=1)
        self.assertEqual(len(results), 1)
        self.assertEqual({key: results[0][key] for key in ('article_id', 'chunk_id', 'position', 'text')},
                         {'article_id': 'live', 'chunk_id': self.live, 'position': 0, 'text': 'red source'})
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE chunks SET text = 'blue updated', position = 2 WHERE id = ?", (self.live,))
        self.assertEqual(self.worker.search_chunks('red', mode='sparse'), [])
        result = self.worker.search_chunks('blue', mode='sparse')[0]
        self.assertEqual((result['text'], result['position']), ('blue updated', 2))
        for options in ({'limit': 0}, {'limit': True}, {'mode': 'wrong'}):
            with self.assertRaises(ValueError):
                self.worker.search_chunks('red', **options)
        self.assertTrue(self.worker.status()['ready'])
        self.worker.stop()
        with self.assertRaises(RuntimeError):
            self.worker.search_chunks('red')

    def test_deletion_during_query_discards_results(self):
        self.start_worker()
        self.block = True
        results, errors = [], []

        def search():
            try:
                results.extend(self.worker.search_chunks('red'))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=search)
        thread.start()
        try:
            self.assertTrue(self.entered.wait(5))
            with write_transaction(self.database) as connection:
                connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = 'live'")
        finally:
            self.release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)
        self.wait_for(lambda: self.worker.status()['ready'] or not self.worker.status()['running'])
        self.assertTrue(self.worker.status()['ready'], self.worker.status())
        self.block = False
        self.assertEqual(self.worker.search_chunks('red'), [])

    def test_query_failure_stops_worker(self):
        self.start_worker()
        with patch.object(self.worker._index, 'query_chunks', side_effect=OSError('private')):
            with self.assertRaises(OSError):
                self.worker.search_chunks('red')
        self.wait_for(lambda: not self.worker.status()['running'])
        self.assertEqual(self.worker.status()['error'], 'Chunk search failed.')

    def test_completed_chunk_missing_from_index_is_searchable(self):
        missing = str(uuid4())
        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO chunks VALUES (?, 'live', 1, 'blue missing', 1)", (missing,))
        self.start_worker()
        result = self.worker.search_chunks('blue', mode='sparse', limit=1)[0]
        self.assertEqual((result['chunk_id'], result['text']), (missing, 'blue missing'))

    def test_http_uses_real_worker_and_index(self):
        self.start_worker()
        app = create_app(database_path=self.database, enable_ingestion=False)
        with TestClient(app) as client:
            app.state.ingestion_worker = self.worker
            response = client.get('/api/search/chunks', params={'q': 'red', 'mode': 'sparse'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['items'][0]['chunk_id'], self.live)
            self.assertEqual(response.json()['items'][0]['text'], 'red source')

    def test_source_change_during_query_discards_results(self):
        self.start_worker()
        self.block = True
        results, errors = [], []

        def search():
            try:
                results.extend(self.worker.search_chunks('red'))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=search)
        thread.start()
        try:
            self.assertTrue(self.entered.wait(5))
            with write_transaction(self.database) as connection:
                connection.execute("UPDATE chunks SET text = 'blue changed' WHERE id = ?", (self.live,))
        finally:
            self.release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)
        self.wait_for(lambda: self.worker.status()['ready'] or not self.worker.status()['running'])
        self.assertTrue(self.worker.status()['ready'], self.worker.status())
        self.block = False
        self.assertEqual(self.worker.search_chunks('blue', mode='sparse')[0]['text'], 'blue changed')

    def test_stop_waits_for_query_and_discards_results(self):
        self.start_worker()
        self.block = True
        results, errors = [], []

        def search():
            try:
                results.extend(self.worker.search_chunks('red'))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=search)
        thread.start()
        self.assertTrue(self.entered.wait(5))
        stopping = threading.Thread(target=self.worker.stop)
        stopping.start()
        try:
            self.wait_for(lambda: not self.worker.status()['ready'])
            self.assertTrue(stopping.is_alive())
        finally:
            self.release.set()
            thread.join(10)
            stopping.join(10)
        self.assertFalse(thread.is_alive())
        self.assertFalse(stopping.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)