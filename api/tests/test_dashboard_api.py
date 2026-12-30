from pathlib import Path
import importlib.util
import io
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.db import write_transaction
from api.main import create_app


class DashboardApiTests(unittest.TestCase):
    def setUp(self) -> None:
        dns_guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        dns_guard.start()
        self.addCleanup(dns_guard.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.client = TestClient(create_app(database_path=self.folder / "app.db", upload_directory=self.folder / "uploads", enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_upload_and_list_with_real_database(self) -> None:
        response = self.client.post("/api/documents", files={"file": ("report.txt", b"Chip industry news", "text/plain")})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "pending")
        documents = self.client.get("/api/documents").json()
        self.assertEqual(documents["total"], 1)
        self.assertEqual(documents["items"][0]["title"], "report.txt")
        self.assertNotIn("file_path", documents["items"][0])
        self.assertEqual(self.client.get("/api/health").json()["queue"]["pending"], 1)
        self.assertEqual(len(list((self.folder / "uploads").iterdir())), 1)
        self.assertIsNone(documents["items"][0]["ingestion_stage"])
        self.assertFalse(documents["items"][0]["deletion_requested"])

    def test_wikidata_status_and_retry_legacy_miss(self) -> None:
        with write_transaction(self.folder / "app.db") as connection:
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('penang', 'Penang', 'penang', 'LOCATION')")
            connection.execute("INSERT INTO wikidata_cache (query) VALUES ('entity:penang')")
        url = "/api/graph/entities/penang/wikidata-status"
        self.assertEqual(self.client.get(url).json()["state"], "unmatched")
        self.assertIsNone(self.client.get(url).json()["outcome"])
        self.assertEqual(self.client.post("/api/graph/entities/penang/wikidata-retry").status_code, 202)
        self.assertEqual(self.client.get(url).json()["state"], "queued")
        self.assertTrue(self.client.post("/api/graph/entities/penang/wikidata-retry").json()["already_queued"])
        self.assertEqual(self.client.get("/api/graph/entities/missing/wikidata-status").status_code, 404)
        with write_transaction(self.folder / "app.db") as connection:
            connection.execute("UPDATE entities SET wikidata_id = 'Q188096' WHERE id = 'penang'")
        self.assertEqual(self.client.post("/api/graph/entities/penang/wikidata-retry").status_code, 409)
        self.assertEqual(self.client.get(url).json()["state"], "linked")

    def test_retry_delete_conflicts_availability_and_cors(self) -> None:
        class ReadyWorker:
            def status(self):
                return {"ready": True}

        response = self.client.post("/api/documents", files={"file": ("report.txt", b"test", "text/plain")})
        article_id = response.json()["id"]
        self.assertEqual(self.client.delete("/api/documents/missing").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/documents/{article_id}").status_code, 503)
        self.client.app.state.ingestion_worker = ReadyWorker()
        self.assertEqual(self.client.post(f"/api/documents/{article_id}/retry").status_code, 409)
        with write_transaction(self.folder / "app.db") as connection:
            connection.execute("UPDATE articles SET status = 'processing', ingestion_stage = 'extracting' WHERE id = ?", (article_id,))
        self.assertEqual(self.client.delete(f"/api/documents/{article_id}").status_code, 409)
        self.assertEqual(self.client.post(f"/api/documents/{article_id}/retry").status_code, 409)
        with write_transaction(self.folder / "app.db") as connection:
            connection.execute("UPDATE articles SET status = 'failed', error = 'safe error' WHERE id = ?", (article_id,))
        self.assertEqual(self.client.get("/api/documents").json()["items"][0]["ingestion_stage"], "extracting")
        self.assertEqual(self.client.post(f"/api/documents/{article_id}/retry").status_code, 202)
        item = self.client.get("/api/documents").json()["items"][0]
        self.assertEqual((item["status"], item["ingestion_stage"], item["error"]), ("pending", None, None))
        preflight = self.client.options(f"/api/documents/{article_id}", headers={"Origin": "http://localhost:3100", "Access-Control-Request-Method": "DELETE"})
        self.assertEqual(preflight.status_code, 200)
        self.assertIn("DELETE", preflight.headers["access-control-allow-methods"])
        self.assertEqual(self.client.delete(f"/api/documents/{article_id}").status_code, 202)
        self.assertTrue(self.client.get("/api/documents").json()["items"][0]["deletion_requested"])
        self.assertEqual(self.client.delete(f"/api/documents/{article_id}").status_code, 409)
        self.assertEqual(self.client.post(f"/api/documents/{article_id}/retry").status_code, 409)

    def test_url_import_endpoint_is_unavailable(self) -> None:
        response = self.client.post("/api/documents/url", json={"url": "https://example.com/article"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/documents").json()["total"], 0)

    def test_list_documents_includes_source_url(self) -> None:
        with write_transaction(self.folder / "app.db") as connection:
            connection.execute(
                "INSERT INTO articles (id, title, url, media_type, file_path) VALUES (?, ?, ?, ?, ?)",
                ("source", "Source", "https://example.com/article", "text/html", "source.html"),
            )
        documents = self.client.get("/api/documents").json()
        self.assertEqual(documents["items"][0]["url"], "https://example.com/article")

    def test_unsupported_and_invalid_files_are_rejected(self) -> None:
        for filename, content in (("report.docx", b"abc"), ("report.pdf", b"not a PDF"), ("report.html", b"not HTML")):
            with self.subTest(filename=filename):
                response = self.client.post("/api/documents", files={"file": (filename, content)})
                self.assertEqual(response.status_code, 415)
        self.assertEqual(self.client.get("/api/documents").json()["total"], 0)

    def test_cors_is_restricted_to_local_dashboard(self) -> None:
        allowed = self.client.get("/api/health", headers={"Origin": "http://localhost:3100"})
        denied = self.client.get("/api/health", headers={"Origin": "https://example.com"})
        self.assertEqual(allowed.headers["access-control-allow-origin"], "http://localhost:3100")
        self.assertNotIn("access-control-allow-origin", denied.headers)
        blocked = self.client.post(
            "/api/documents", files={"file": ("report.txt", b"abc")}, headers={"Origin": "https://example.com"}
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(self.client.get("/api/documents").json()["total"], 0)

    def test_oversized_upload_cleans_up_and_does_not_create_article(self) -> None:
        response = self.client.post("/api/documents", files={"file": ("large.txt", b"a" * (10 * 1024 * 1024 + 1))})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(list((self.folder / "uploads").iterdir()), [])
        self.assertEqual(self.client.get("/api/documents").json()["total"], 0)

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('docx', 'openpyxl', 'defusedxml')), 'Office parsers are not installed')
    def test_office_uploads_validate_before_creating_records(self) -> None:
        from docx import Document
        from openpyxl import Workbook

        document = Document()
        document.add_paragraph('Office document')
        docx = io.BytesIO()
        document.save(docx)
        workbook = Workbook()
        workbook.active.append(['Office spreadsheet'])
        xlsx = io.BytesIO()
        workbook.save(xlsx)
        workbook.close()
        for filename, content in (('test.docx', docx.getvalue()), ('test.xlsx', xlsx.getvalue())):
            with self.subTest(filename=filename):
                self.assertEqual(self.client.post('/api/documents', files={'file': (filename, content)}).status_code, 202)
        for filename, content in (('wrong.docx', xlsx.getvalue()), ('wrong.xlsx', docx.getvalue()),
                                  ('truncated.docx', docx.getvalue()[:100])):
            with self.subTest(filename=filename):
                self.assertEqual(self.client.post('/api/documents', files={'file': (filename, content)}).status_code, 415)
        with patch('api.ingest.extract.MAX_OOXML_EXPANDED_SIZE', 1024):
            self.assertEqual(self.client.post('/api/documents', files={'file': ('bomb.xlsx', xlsx.getvalue())}).status_code, 415)
        self.assertEqual(self.client.get('/api/documents').json()['total'], 2)
        self.assertEqual(len(list((self.folder / 'uploads').iterdir())), 2)

    def test_capabilities_and_invalid_queries(self) -> None:
        capabilities = self.client.get("/api/health").json()["capabilities"]
        self.assertTrue(capabilities["upload"])
        self.assertTrue(capabilities["query"])
        self.assertTrue(capabilities["history"])
        self.assertTrue(capabilities["settings"])
        for query in ("?status=unknown", "?limit=0", "?offset=-1"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/documents{query}").status_code, 422)

    def test_settings_read_and_update(self) -> None:
        with patch.dict("os.environ", {"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "key", "GEMINI_API_KEY": ""}):
            result = self.client.get("/api/settings").json()
            self.assertEqual(result["available_providers"], {"mock": True, "openai": False, "anthropic": True, "gemini": False})
            self.assertEqual(set(result["values"]), {"llm_provider", "llm_model", "llm_model_fast", "top_k", "graph_hops", "use_wikidata", "use_reranker"})
            saved = self.client.put("/api/settings", json={"top_k": 12, "use_reranker": False, "graph_hops": "3"})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((saved.json()["values"]["top_k"], saved.json()["values"]["use_reranker"], saved.json()["values"]["graph_hops"]),
                             ("12", "false", "3"))
            switched = self.client.put("/api/settings", json={"llm_provider": "anthropic"}).json()["values"]
            self.assertEqual((switched["llm_provider"], switched["llm_model"], switched["llm_model_fast"]),
                             ("anthropic", "claude-sonnet-4-5", "claude-haiku-4-5"))
            self.assertEqual(self.client.get("/api/health").json()["provider"], "anthropic")

    def test_settings_reject_invalid_updates(self) -> None:
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            before = self.client.get("/api/settings").json()["values"]
            for payload in ({}, [], {"unknown": "x"}, {"top_k": 0}, {"top_k": True}, {"graph_hops": 9}, {"use_wikidata": "maybe"},
                            {"llm_model": " "}, {"llm_provider": "openai"}, {"llm_provider": "nope"}):
                with self.subTest(payload=payload):
                    self.assertEqual(self.client.put("/api/settings", json=payload).status_code, 422)
            self.assertEqual(self.client.get("/api/settings").json()["values"], before)
            blocked = self.client.put("/api/settings", json={"top_k": 5}, headers={"Origin": "https://example.com"})
            self.assertEqual(blocked.status_code, 403)

    def test_worker_lifecycle_and_degraded_health(self) -> None:
        class FakeWorker:
            def __init__(self, database_path, index_path):
                self.started = False
                self.stopped = False

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

            def status(self):
                return {"running": False, "starting": False, "ready": False, "error": "Index initialization failed."}

        app = create_app(database_path=self.folder / "app.db", index_directory=self.folder / "index", worker_factory=FakeWorker)
        with TestClient(app) as client:
            worker = app.state.ingestion_worker
            self.assertTrue(worker.started)
            self.assertEqual(client.get("/api/health").json()["status"], "degraded")
            self.assertEqual(client.get("/api/health").json()["ingestion"]["error"], "Index initialization failed.")
        self.assertTrue(worker.stopped)

    def test_wikidata_worker_has_independent_lifecycle(self) -> None:
        class FakeWorker:
            def __init__(self, *args):
                self.started = False
                self.stopped = False

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

            def status(self):
                return {"running": True, "enabled": True, "queued": 3, "linked": 1, "error": None}

        ingestion = FakeWorker
        enrichment = FakeWorker
        app = create_app(database_path=self.folder / "app.db", worker_factory=ingestion,
                         enable_enrichment=True, enrichment_worker_factory=enrichment)
        with TestClient(app) as client:
            self.assertTrue(app.state.ingestion_worker.started)
            self.assertTrue(app.state.wikidata_worker.started)
            self.assertEqual(client.get("/api/health").json()["wikidata"]["queued"], 3)
        self.assertTrue(app.state.ingestion_worker.stopped)
        self.assertTrue(app.state.wikidata_worker.stopped)

    def test_graph_returns_stored_entities_and_relationships(self) -> None:
        with write_transaction(self.folder / "app.db") as connection:
            connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type) VALUES (?, ?, ?, ?)",
                [("amd", "AMD", "amd", "COMPANY"), ("malaysia", "Malaysia", "malaysia", "LOCATION")],
            )
            connection.executemany(
                "INSERT INTO relationships (id, source_id, target_id, type, confidence, source) VALUES (?, ?, ?, ?, ?, ?)",
                [("edge", "amd", "malaysia", "OPERATES_IN", 0.8, "wikidata"),
                 ("bad-edge", "amd", "malaysia", "LOCATION", 0.7, "wikidata")],
            )
        response = self.client.get("/api/graph")
        self.assertEqual(response.status_code, 200)
        graph = response.json()
        self.assertEqual({node["id"] for node in graph["nodes"]}, {"amd", "malaysia"})
        self.assertEqual([link["types"] for link in graph["links"]], [["OPERATES_IN"]])
        self.assertEqual(graph["links"][0]["confidence"], 0.8)