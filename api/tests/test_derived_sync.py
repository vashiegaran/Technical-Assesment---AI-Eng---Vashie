from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
import time
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.graph.store import rebuild_graph
from api.ingest.derived import SNAPSHOT_KEY, build_derived_snapshot, graph_identity
from api.ingest.vector_index import VectorIndex
from api.ingest.worker import IngestionWorker
from api.tests.test_derived_vector_index import DenseModel, SparseModel


class DerivedSnapshotTests(unittest.TestCase):
    def test_existing_summaries_and_live_event_evidence(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "test.db"
            initialize_database(database, environment={})
            with write_transaction(database) as connection:
                for identifier, summary, deletion, digest in (("live", "Actual summary", 0, 'a'),
                                                               ("missing", None, 0, 'b'),
                                                               ("deleted", "Old summary", 1, 'c')):
                    connection.execute(
                        "INSERT INTO articles (id, title, media_type, file_path, status, content_hash, summary, deletion_requested) "
                        "VALUES (?, ?, 'text/plain', ?, 'completed', ?, ?, ?)",
                        (identifier, identifier, identifier, digest * 64, summary, deletion),
                    )
                    connection.execute("INSERT INTO chunks VALUES (?, ?, 0, 'evidence', 1)", (identifier + '-chunk', identifier))
                connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('entity', 'Entity', 'entity', 'COMPANY')")
                connection.execute("INSERT INTO chunk_entities VALUES ('live-chunk', 'entity')")
                connection.execute("INSERT INTO events (id, date, precision, what, importance) VALUES ('event', '2024', 'year', 'Old report', 50)")
                connection.execute("INSERT INTO event_entities VALUES ('event', 'entity')")
                connection.executemany(
                    "INSERT INTO event_sources (event_id, chunk_id, reported_date, precision, what, importance) VALUES ('event', ?, '2024', 'year', ?, 50)",
                    [('live-chunk', 'Live report'), ('deleted-chunk', 'Old report')],
                )
            rebuild_graph(database)
            records = build_derived_snapshot(database)
            by_key = {(record.kind, record.id): record for record in records}
            self.assertEqual({key for key in by_key if key[0] == 'article_summary'}, {('article_summary', 'live')})
            self.assertEqual(by_key['event', 'event'].provenance['chunk_ids'], ['live-chunk'])
            self.assertIn('Live report', by_key['event', 'event'].text)
            self.assertIn('Entity', by_key['event', 'event'].text)
            self.assertEqual(by_key['event', 'event'].provenance['entity_ids'], ['entity'])
            self.assertNotIn('Old report', by_key['event', 'event'].text)
            self.assertEqual(by_key['entity', 'entity'].provenance['article_ids'], ['live'])
            with read_connection(database) as connection:
                self.assertEqual(connection.execute('SELECT summary FROM communities').fetchone()[0], by_key['community', '1'].text)

    def test_graph_change_after_rebuild_does_not_persist_summaries(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'test.db'
            initialize_database(database, environment={})
            with write_transaction(database) as connection:
                connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('entity', 'Entity', 'entity', 'COMPANY')")
            identity = graph_identity(database)
            rebuild_graph(database)
            with write_transaction(database) as connection:
                connection.execute("UPDATE entities SET name = 'Changed' WHERE id = 'entity'")
            with self.assertRaisesRegex(RuntimeError, 'Graph changed'):
                build_derived_snapshot(database, expected_graph=identity)
            with read_connection(database) as connection:
                self.assertIsNone(connection.execute('SELECT summary FROM communities').fetchone()[0])


class WorkerDerivedTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.database = self.folder / 'test.db'
        self.path = self.folder / 'index'
        initialize_database(self.database, environment={})
        self.workers = []
        self.addCleanup(self.stop_workers)

    def stop_workers(self):
        for worker in self.workers:
            worker.stop()

    def make_worker(self, factory=None):
        if factory is None:
            factory = lambda path: VectorIndex(path, dense_model=DenseModel(), sparse_model=SparseModel())
        def unexpected_client(settings):
            raise AssertionError('Startup must not call a provider')
        worker = IngestionWorker(self.database, self.path, index_factory=factory,
                                 client_factory=unexpected_client, poll_interval=0.01)
        self.workers.append(worker)
        return worker

    def wait_for(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.01)
        self.fail('Timed out waiting for worker')

    def seed(self):
        with write_transaction(self.database) as connection:
            for identifier, summary, digest in [('live', 'red summary', 'a'), ('missing', None, 'b')]:
                connection.execute(
                    "INSERT INTO articles (id, title, media_type, file_path, status, content_hash, summary) "
                    "VALUES (?, ?, 'text/plain', ?, 'completed', ?, ?)",
                    (identifier, identifier, str(self.folder / identifier), digest * 64, summary),
                )
                connection.execute("INSERT INTO chunks VALUES (?, ?, 0, 'red evidence', 1)", (identifier + '-chunk', identifier))
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('entity', 'red entity', 'red entity', 'COMPANY')")
            connection.execute("INSERT INTO chunk_entities VALUES ('live-chunk', 'entity')")
            connection.execute("INSERT INTO events (id, date, precision, what, importance) VALUES ('event', '2024', 'year', 'red report', 50)")
            connection.execute("INSERT INTO event_sources (event_id, chunk_id, reported_date, precision, what, importance) VALUES ('event', 'live-chunk', '2024', 'year', 'red report', 50)")

    def test_real_index_startup_search_deletion_and_shutdown(self):
        self.seed()
        worker = self.make_worker()
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        records = worker.search_derived('red', limit=10)
        json.dumps(records)
        self.assertEqual({record['kind'] for record in records}, {'article_summary', 'entity', 'event', 'community'})
        self.assertEqual([record['id'] for record in worker.search_derived('red', kind='article_summary')], ['live'])
        self.assertEqual(worker.search_derived('red', kind='event', mode='sparse')[0]['provenance']['chunk_ids'], ['live-chunk'])
        with self.assertRaises(ValueError):
            worker.search_derived('red', limit=0)
        self.assertTrue(worker.status()['ready'])
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = 'live'")
        def deletion_complete():
            with read_connection(self.database) as connection:
                exists = connection.execute("SELECT 1 FROM articles WHERE id = 'live'").fetchone()
            return exists is None and worker.status()['ready']
        self.wait_for(deletion_complete)
        remaining = worker.search_derived('red')
        self.assertFalse(any('live' in record['provenance']['article_ids'] for record in remaining))
        self.assertFalse(any(record['kind'] in ('article_summary', 'event') for record in remaining))
        worker.stop()
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')
        with_index = VectorIndex(self.path, dense_model=DenseModel(), sparse_model=SparseModel())
        try:
            self.assertEqual(with_index.query_derived(SNAPSHOT_KEY, 'red'), [])
        finally:
            with_index.close()

    def test_search_and_close_are_serialized_across_threads(self):
        self.seed()
        entered, release = threading.Event(), threading.Event()
        class BlockingIndex(VectorIndex):
            def query_derived(self, *args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('Search did not unblock')
                return super().query_derived(*args, **kwargs)
        worker = self.make_worker(lambda path: BlockingIndex(path, dense_model=DenseModel(), sparse_model=SparseModel()))
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        results, errors = [], []
        def search():
            try:
                results.extend(worker.search_derived('red'))
            except Exception as error:
                errors.append(error)
        search_thread = threading.Thread(target=search)
        search_thread.start()
        self.assertTrue(entered.wait(5))
        stop_thread = threading.Thread(target=worker.stop)
        stop_thread.start()
        self.wait_for(lambda: not worker.status()['ready'])
        self.assertTrue(stop_thread.is_alive())
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')
        release.set()
        search_thread.join(10)
        stop_thread.join(10)
        self.assertFalse(search_thread.is_alive())
        self.assertFalse(stop_thread.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)

    def test_failed_publication_unpublishes_marker_and_stops(self):
        self.seed()
        class FailingIndex(VectorIndex):
            def replace_derived_snapshot(self, snapshot_key, records):
                super().replace_derived_snapshot(snapshot_key, records)
                raise RuntimeError('uncertain publication')
        worker = self.make_worker(lambda path: FailingIndex(path, dense_model=DenseModel(), sparse_model=SparseModel()))
        worker.start()
        self.wait_for(lambda: not worker.status()['running'])
        self.assertEqual(worker.status()['error'], 'Worker recovery failed.')
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')
        index = VectorIndex(self.path, dense_model=DenseModel(), sparse_model=SparseModel())
        try:
            self.assertEqual(index.query_derived(SNAPSHOT_KEY, 'red'), [])
        finally:
            index.close()

    def test_search_failure_stops_worker(self):
        self.seed()
        worker = self.make_worker()
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        with patch.object(worker._index, 'query_derived', side_effect=OSError('private')):
            with self.assertRaises(OSError):
                worker.search_derived('red')
        self.wait_for(lambda: not worker.status()['running'])
        self.assertEqual(worker.status()['error'], 'Derived search failed.')
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')

    def test_deletion_during_search_discards_result(self):
        self.seed()
        entered, release = threading.Event(), threading.Event()
        class BlockingIndex(VectorIndex):
            def query_derived(self, *args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('Search did not unblock')
                return super().query_derived(*args, **kwargs)
        worker = self.make_worker(lambda path: BlockingIndex(path, dense_model=DenseModel(), sparse_model=SparseModel()))
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        results, errors = [], []
        def search():
            try:
                results.extend(worker.search_derived('red'))
            except Exception as error:
                errors.append(error)
        search_thread = threading.Thread(target=search)
        search_thread.start()
        try:
            self.assertTrue(entered.wait(5))
            with write_transaction(self.database) as connection:
                connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = 'live'")
        finally:
            release.set()
            search_thread.join(10)
        self.assertFalse(search_thread.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        self.assertFalse(any('live' in record['provenance']['article_ids'] for record in worker.search_derived('red')))

    def test_refresh_rejects_search_until_new_snapshot_is_published(self):
        self.seed()
        entered, release = threading.Event(), threading.Event()
        class BlockingRefreshIndex(VectorIndex):
            def __init__(self, path):
                super().__init__(path, dense_model=DenseModel(), sparse_model=SparseModel())
                self.publications = 0
            def replace_derived_snapshot(self, snapshot_key, records):
                self.publications += 1
                if self.publications == 2:
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError('Refresh did not unblock')
                return super().replace_derived_snapshot(snapshot_key, records)
        worker = self.make_worker(BlockingRefreshIndex)
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = 'live'")
        try:
            self.assertTrue(entered.wait(5))
            self.assertFalse(worker.status()['ready'])
            with self.assertRaises(RuntimeError):
                worker.search_derived('red')
        finally:
            release.set()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        self.assertFalse(any(record['kind'] == 'event' for record in worker.search_derived('red')))

    def test_snapshot_capacity_failure_is_not_published(self):
        self.seed()
        class LimitedIndex(VectorIndex):
            MAX_DERIVED_RECORDS = 1
        worker = self.make_worker(lambda path: LimitedIndex(path, dense_model=DenseModel(), sparse_model=SparseModel()))
        worker.start()
        self.wait_for(lambda: not worker.status()['running'])
        self.assertEqual(worker.status()['error'], 'Worker recovery failed.')
        with self.assertRaises(RuntimeError):
            worker.search_derived('red')
        index = VectorIndex(self.path, dense_model=DenseModel(), sparse_model=SparseModel())
        try:
            self.assertEqual(index.query_derived(SNAPSHOT_KEY, 'red'), [])
        finally:
            index.close()

    def test_external_graph_change_invalidates_and_refreshes(self):
        self.seed()
        worker = self.make_worker()
        worker.poll_interval = 1.0
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE entities SET description = 'new description' WHERE id = 'entity'")
        with self.assertRaises(RuntimeError):
            worker.search_derived('red', kind='entity')
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        self.assertIn('new description', worker.search_derived('red', kind='entity')[0]['text'])

    def test_idle_worker_refreshes_external_changes_without_search(self):
        self.seed()
        published = threading.Event()
        class TrackingIndex(VectorIndex):
            def __init__(self, path):
                super().__init__(path, dense_model=DenseModel(), sparse_model=SparseModel())
                self.publications = 0
            def replace_derived_snapshot(self, snapshot_key, records):
                super().replace_derived_snapshot(snapshot_key, records)
                self.publications += 1
                if self.publications == 2:
                    published.set()
        worker = self.make_worker(TrackingIndex)
        worker.start()
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE entities SET description = 'idle update' WHERE id = 'entity'")
        self.assertTrue(published.wait(10))
        self.wait_for(lambda: worker.status()['ready'] or not worker.status()['running'])
        self.assertTrue(worker.status()['ready'], worker.status())
        self.assertIn('idle update', worker.search_derived('red', kind='entity')[0]['text'])