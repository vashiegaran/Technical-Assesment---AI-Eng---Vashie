from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from api.main import create_app


class ChunkSearchApiTests(unittest.TestCase):
    def setUp(self):
        guard = patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access'))
        guard.start()
        self.addCleanup(guard.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.client = TestClient(create_app(database_path=Path(directory.name) / 'app.db', enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_contract_validation_and_sanitized_errors(self):
        for params in ({}, {'q': ' '}, {'q': 'x' * 2001}, {'q': 'x', 'mode': 'bad'},
                       {'q': 'x', 'limit': 0}, {'q': 'x', 'limit': 101}, {'q': 'x', 'limit': 'true'}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get('/api/search/chunks', params=params).status_code, 422)
        self.assertEqual(self.client.get('/api/search/chunks', params={'q': 'red'}).status_code, 503)
        worker = Mock()
        worker.status.return_value = {'ready': False}
        self.client.app.state.ingestion_worker = worker
        self.assertEqual(self.client.get('/api/search/chunks', params={'q': 'red'}).status_code, 503)
        worker.search_chunks.assert_not_called()
        worker.status.return_value = {'ready': True}
        worker.search_chunks.return_value = [{'article_id': 'a', 'chunk_id': 'c', 'position': 0,
                                              'text': 'source', 'score': 0.9}]
        response = self.client.get('/api/search/chunks', params={'q': 'red', 'mode': 'sparse', 'limit': 4})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'items': worker.search_chunks.return_value})
        worker.search_chunks.assert_called_once_with('red', mode='sparse', limit=4)
        worker.search_chunks.side_effect = RuntimeError('secret index path')
        response = self.client.get('/api/search/chunks', params={'q': 'red'})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secret', response.text)