from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from api.main import create_app


class DerivedSearchApiTests(unittest.TestCase):
    def setUp(self):
        dns_guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        dns_guard.start()
        self.addCleanup(dns_guard.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.client = TestClient(create_app(database_path=folder / "app.db", enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_search_delegates_parameters_and_results(self):
        worker = Mock()
        worker.search_derived.return_value = [{"kind": "entity", "id": "one", "text": "record", "score": 0.9}]
        self.client.app.state.ingestion_worker = worker
        response = self.client.get("/api/search/derived", params={"q": "chips", "kind": "entity", "mode": "sparse", "limit": 4})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": worker.search_derived.return_value})
        worker.search_derived.assert_called_once_with("chips", kind="entity", mode="sparse", limit=4)

    def test_invalid_queries_and_unavailable_worker(self):
        for params in ({}, {"q": " "}, {"q": "x" * 2001}, {"q": "x", "kind": "other"},
                       {"q": "x", "mode": "other"}, {"q": "x", "limit": 0}, {"q": "x", "limit": 101}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get("/api/search/derived", params=params).status_code, 422)
        self.assertEqual(self.client.get("/api/search/derived", params={"q": "x"}).status_code, 503)
        worker = Mock()
        worker.search_derived.side_effect = RuntimeError("secret index path")
        self.client.app.state.ingestion_worker = worker
        response = self.client.get("/api/search/derived", params={"q": "x"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret", response.text)