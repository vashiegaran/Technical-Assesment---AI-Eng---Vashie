from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import importlib.util
import io
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.db import read_connection
from api.ingest.vector_index import VectorIndex
from api.ingest.worker import IngestionWorker
from api.llm.mock import MockClient
from api.main import create_app


class DenseModel:
    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield [1.0] + [0.0] * (VectorIndex.DIMENSIONS - 1)


class SparseModel:
    def passage_embed(self, texts, batch_size):
        for text in texts:
            yield SimpleNamespace(indices=[2, 7], values=[1.0, 0.5])


class IngestionApiIntegrationTests(unittest.TestCase):
    def wait_for_worker_ready(self, app):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            status = app.state.ingestion_worker.status()
            self.assertIsNone(status['error'], status)
            if status['ready']:
                return
            sleep(0.02)
        self.fail(f'Ingestion worker did not become ready: {status}')

    def test_failed_document_retries_through_worker(self):
        from api.ingest.prepare import prepare_document
        from api.tests.test_ingest_worker import FakeIndex

        attempts = []
        def prepare(path, media_type):
            attempts.append(path)
            if len(attempts) == 1:
                raise FileNotFoundError('private path')
            return prepare_document(path, media_type)
        with TemporaryDirectory() as temporary, patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access')):
            folder = Path(temporary)
            def worker_factory(database, index):
                return IngestionWorker(database, index, index_factory=FakeIndex,
                                       client_factory=lambda settings: (MockClient(), None), poll_interval=0.01)
            app = create_app(database_path=folder / 'app.db', upload_directory=folder / 'uploads',
                             index_directory=folder / 'index', worker_factory=worker_factory)
            with patch('api.ingest.runner.prepare_document', side_effect=prepare), patch('api.ingest.chunk._count_tokens', side_effect=lambda value: len(value.split())), TestClient(app) as client:
                article_id = client.post('/api/documents', files={'file': ('report.txt', ('AMD and Intel expanded research in Malaysia. ' * 30).encode())}).json()['id']
                def wait_for_status(status):
                    deadline = monotonic() + 15
                    while monotonic() < deadline:
                        items = client.get('/api/documents').json()['items']
                        if items and items[0]['status'] == status:
                            return items[0]
                        self.assertIsNone(app.state.ingestion_worker.status()['error'])
                        sleep(0.02)
                    self.fail(f'Document did not reach {status}')
                failed = wait_for_status('failed')
                self.assertEqual(failed['ingestion_stage'], 'preparing')
                self.assertNotIn('private path', failed['error'])
                self.wait_for_worker_ready(app)
                self.assertEqual(client.post(f'/api/documents/{article_id}/retry').status_code, 202)
                completed = wait_for_status('completed')
                self.assertIsNone(completed['ingestion_stage'])
                self.assertEqual(len(attempts), 2)

    def test_delete_completed_removes_local_vectors_and_upload(self):
        text = ("AMD and Intel expanded semiconductor research in Malaysia. " * 30).encode()
        with TemporaryDirectory() as temporary, patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access')):
            folder = Path(temporary)
            def index_factory(path):
                return VectorIndex(path, dense_model=DenseModel(), sparse_model=SparseModel())
            def worker_factory(database, index):
                return IngestionWorker(database, index, index_factory=index_factory,
                                       client_factory=lambda settings: (MockClient(), None), poll_interval=0.01)
            app = create_app(database_path=folder / 'app.db', upload_directory=folder / 'uploads',
                             index_directory=folder / 'index', worker_factory=worker_factory)
            with patch('api.ingest.chunk._count_tokens', side_effect=lambda value: len(value.split())), TestClient(app) as client:
                article_id = client.post('/api/documents', files={'file': ('report.txt', text)}).json()['id']
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    items = client.get('/api/documents').json()['items']
                    if items and items[0]['status'] == 'completed':
                        break
                    self.assertIsNone(app.state.ingestion_worker.status()['error'])
                    sleep(0.02)
                else:
                    self.fail('Document did not complete')
                self.wait_for_worker_ready(app)
                self.assertEqual(client.delete(f'/api/documents/{article_id}').status_code, 202)
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    if not client.get('/api/documents').json()['items']:
                        break
                    self.assertIsNone(app.state.ingestion_worker.status()['error'])
                    sleep(0.02)
                else:
                    self.fail('Document was not deleted')
                self.assertEqual(list((folder / 'uploads').iterdir()), [])
            index = index_factory(folder / 'index')
            try:
                self.assertEqual(index._client.count(VectorIndex.COLLECTION, exact=True).count, 0)
            finally:
                index.close()

    def test_delete_wins_after_pending_selection_before_claim(self):
        from api.tests.test_ingest_worker import FakeIndex

        entered, release = threading.Event(), threading.Event()
        with TemporaryDirectory() as temporary, patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access')):
            folder = Path(temporary)
            indexes = []
            def index_factory(path):
                index = FakeIndex(path)
                indexes.append(index)
                return index
            def client_factory(settings):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('Test release timed out')
                return MockClient(), None
            def worker_factory(database, index):
                return IngestionWorker(database, index, index_factory=index_factory,
                                       client_factory=client_factory, poll_interval=0.01)
            app = create_app(database_path=folder / 'app.db', upload_directory=folder / 'uploads',
                             index_directory=folder / 'index', worker_factory=worker_factory)
            with TestClient(app) as client:
                try:
                    deadline = monotonic() + 10
                    while monotonic() < deadline and not app.state.ingestion_worker.status()['ready']:
                        sleep(0.01)
                    self.assertTrue(app.state.ingestion_worker.status()['ready'])
                    article_id = client.post('/api/documents', files={'file': ('report.txt', b'pending')}).json()['id']
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(client.delete(f'/api/documents/{article_id}').status_code, 202)
                finally:
                    release.set()
                deadline = monotonic() + 10
                while monotonic() < deadline and client.get('/api/documents').json()['items']:
                    sleep(0.02)
                self.assertEqual(client.get('/api/documents').json()['items'], [])
                self.assertIsNone(app.state.ingestion_worker.status()['error'])
            self.assertNotIn(('upsert', article_id), indexes[0].operations)
            self.assertIn(('delete', article_id), indexes[0].operations)

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('docx', 'openpyxl', 'defusedxml')), 'Office parsers are not installed')
    def test_office_uploads_reach_worker_without_network(self):
        from docx import Document
        from openpyxl import Workbook

        content = 'AMD and Intel expanded semiconductor research and manufacturing in Malaysia. ' * 35
        document = Document()
        document.add_paragraph(content)
        docx = io.BytesIO()
        document.save(docx)
        workbook = Workbook()
        workbook.active.title = 'Report'
        workbook.active.append([content + 'Spreadsheet results.'])
        xlsx = io.BytesIO()
        workbook.save(xlsx)
        workbook.close()
        with TemporaryDirectory() as temporary, patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access')):
            folder = Path(temporary)
            def worker_factory(database, index):
                return IngestionWorker(
                    database, index,
                    index_factory=lambda path: VectorIndex(path, dense_model=DenseModel(), sparse_model=SparseModel()),
                    client_factory=lambda settings: (MockClient(), None), poll_interval=0.01,
                )
            app = create_app(database_path=folder / 'app.db', upload_directory=folder / 'uploads',
                             index_directory=folder / 'index', worker_factory=worker_factory)
            with patch('api.ingest.chunk._count_tokens', side_effect=lambda value: len(value.split())), TestClient(app) as client:
                ids = []
                for filename, payload in (('report.docx', docx.getvalue()), ('report.xlsx', xlsx.getvalue())):
                    response = client.post('/api/documents', files={'file': (filename, payload)})
                    self.assertEqual(response.status_code, 202, response.text)
                    ids.append(response.json()['id'])
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    with read_connection(folder / 'app.db') as connection:
                        states = {row['id']: (row['status'], row['error'], row['clean_text']) for row in
                                  connection.execute('SELECT id, status, error, clean_text FROM articles')}
                    if all(states.get(article_id, (None,))[0] in ('completed', 'failed') for article_id in ids):
                        break
                    sleep(0.02)
                for article_id in ids:
                    self.assertEqual(states[article_id][0], 'completed', states[article_id])
                    self.assertIn('semiconductor', states[article_id][2])

    def test_upload_through_worker_persists_graph_and_vectors(self):
        text = (
            "AMD and Intel expanded semiconductor research in Malaysia. "
            "Engineers discussed manufacturing capacity, supply chains, and technical training. "
            "The report describes local investment and collaboration across the technology industry. "
        ) * 20
        self.assertGreaterEqual(len(text.split()), 50)

        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            database_path = folder / "app.db"
            index_path = folder / "qdrant"

            def index_factory(path):
                return VectorIndex(path, dense_model=DenseModel(), sparse_model=SparseModel())

            def worker_factory(database, index):
                return IngestionWorker(
                    database, index, index_factory=index_factory,
                    client_factory=lambda settings: (MockClient(), None), poll_interval=0.01,
                )

            app = create_app(
                database_path=database_path, upload_directory=folder / "uploads",
                index_directory=index_path, worker_factory=worker_factory,
            )

            with patch("api.ingest.chunk._count_tokens", side_effect=lambda value: len(value.split())):
                with TestClient(app) as client:
                    def wait_for(predicate, description):
                        deadline = monotonic() + 15
                        while monotonic() < deadline:
                            health_response = client.get("/api/health")
                            self.assertEqual(health_response.status_code, 200)
                            health = health_response.json()
                            self.assertIsNone(health["ingestion"]["error"], health)
                            result = predicate()
                            if result:
                                return result
                            sleep(0.02)
                        self.fail(f"Timed out waiting for {description}; health: {health}")

                    response = client.post(
                        "/api/documents", files={"file": ("report.txt", text.encode(), "text/plain")},
                    )
                    self.assertEqual(response.status_code, 202)
                    self.assertEqual(response.json()["status"], "pending")
                    article_id = response.json()["id"]

                    def document_state(document_id):
                        response = client.get("/api/documents")
                        self.assertEqual(response.status_code, 200)
                        return next(item for item in response.json()["items"] if item["id"] == document_id)

                    def completed_document():
                        document = document_state(article_id)
                        self.assertNotEqual(document["status"], "failed", document)
                        return document if document["status"] == "completed" else None

                    document = wait_for(completed_document, "article completion")
                    self.assertGreater(document["chunk_count"], 0)
                    self.assertGreaterEqual(document["entity_count"], 3)

                    def rebuilt_graph():
                        response = client.get("/api/graph")
                        self.assertEqual(response.status_code, 200)
                        graph = response.json()
                        return graph if graph["links"] and graph["communities"] else None

                    graph = wait_for(rebuilt_graph, "graph rebuild")
                    nodes = {node["name"]: node for node in graph["nodes"]}
                    self.assertTrue({"AMD", "Intel", "Malaysia"}.issubset(nodes))
                    self.assertTrue(all(nodes[name]["community_id"] is not None for name in ("AMD", "Intel", "Malaysia")))
                    self.assertTrue(all(nodes[name]["pagerank"] > 0 for name in ("AMD", "Intel", "Malaysia")))
                    node_ids = {nodes[name]["id"] for name in ("AMD", "Intel", "Malaysia")}
                    self.assertTrue(any(link["source"] in node_ids and link["target"] in node_ids for link in graph["links"]))

                    with read_connection(database_path) as connection:
                        chunks = connection.execute(
                            "SELECT id, position FROM chunks WHERE article_id = ? ORDER BY position", (article_id,),
                        ).fetchall()
                        relationships = connection.execute("SELECT source, chunk_id FROM relationships").fetchall()
                        mentions = connection.execute(
                            "SELECT COUNT(*) FROM chunk_entities JOIN chunks ON chunks.id = chunk_entities.chunk_id "
                            "WHERE chunks.article_id = ?", (article_id,),
                        ).fetchone()[0]
                    chunk_positions = {chunk["id"]: chunk["position"] for chunk in chunks}
                    self.assertEqual(len(chunk_positions), document["chunk_count"])
                    self.assertGreater(mentions, 0)
                    self.assertTrue(relationships)
                    self.assertTrue(all(row["source"] == "llm" and row["chunk_id"] in chunk_positions for row in relationships))

                    duplicate = client.post(
                        "/api/documents", files={"file": ("duplicate.txt", text.encode(), "text/plain")},
                    )
                    self.assertEqual(duplicate.status_code, 202)
                    duplicate_id = duplicate.json()["id"]

                    def failed_duplicate():
                        item = document_state(duplicate_id)
                        return item if item["status"] == "failed" else None

                    duplicate_document = wait_for(failed_duplicate, "duplicate rejection")
                    self.assertEqual(duplicate_document["error"], "Duplicate content")
                    self.assertEqual(duplicate_document["chunk_count"], 0)
                    worker = app.state.ingestion_worker
                    self.assertTrue(worker.status()["running"])

            self.assertFalse(worker.status()["running"])
            self.assertIsNone(worker.status()["error"])
            reopened = index_factory(index_path)
            try:
                points = reopened._client.retrieve(
                    VectorIndex.COLLECTION, list(chunk_positions), with_payload=True, with_vectors=True,
                )
                self.assertEqual({point.id for point in points}, set(chunk_positions))
                self.assertEqual(reopened._client.count(VectorIndex.COLLECTION, exact=True).count, len(chunks))
                for point in points:
                    self.assertEqual(point.payload, {"article_id": article_id, "position": chunk_positions[point.id]})
                    self.assertEqual(set(point.vector), {"dense", "bm25"})
                    self.assertEqual(len(point.vector["dense"]), VectorIndex.DIMENSIONS)
                    self.assertEqual(point.vector["bm25"].indices, [2, 7])
            finally:
                reopened.close()


if __name__ == "__main__":
    unittest.main()