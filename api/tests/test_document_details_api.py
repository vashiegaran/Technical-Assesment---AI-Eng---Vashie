from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.db import write_transaction
from api.main import create_app


class DocumentDetailsApiTests(unittest.TestCase):
    def setUp(self):
        dns_guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        dns_guard.start()
        self.addCleanup(dns_guard.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / "app.db"
        self.uploads = self.folder / "uploads"
        self.client = TestClient(create_app(database_path=self.database, upload_directory=self.uploads, enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_details_are_loaded_by_id_without_exposing_file_path(self):
        with write_transaction(self.database) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path, summary, clean_text) VALUES (?, ?, ?, ?, ?, ?)",
                ("document-99", "Report", "text/plain", "private/path", "A summary", "Cleaned text"),
            )
        result = self.client.get("/api/documents/document-99")
        self.assertEqual(result.status_code, 200)
        self.assertEqual((result.json()["summary"], result.json()["clean_text"]), ("A summary", "Cleaned text"))
        self.assertEqual(result.json()["status"], "pending")
        self.assertNotIn("file_path", result.json())
        self.assertEqual(self.client.get("/api/documents/missing").status_code, 404)

    def test_original_download_is_attachment_with_inert_content_type(self):
        response = self.client.post("/api/documents", files={"file": ("unsafe.html", b"<html><script>1</script></html>")})
        article_id = response.json()["id"]
        result = self.client.get(f"/api/documents/{article_id}/original", headers={"Origin": "http://localhost:3100"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, b"<html><script>1</script></html>")
        self.assertEqual(result.headers["content-type"], "application/octet-stream")
        self.assertEqual(result.headers["content-disposition"], f'attachment; filename="{article_id}.html"')
        self.assertEqual(result.headers["x-content-type-options"], "nosniff")
        self.assertIn("sandbox", result.headers["content-security-policy"])
        self.assertIn("Content-Disposition", result.headers["access-control-expose-headers"])
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET deletion_requested = 1 WHERE id = ?", (article_id,))
        self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 409)

    def test_original_rejects_unowned_wrong_path_wrong_name_and_missing_file(self):
        response = self.client.post("/api/documents", files={"file": ("report.txt", b"owned")})
        article_id = response.json()["id"]
        original = self.uploads / f"{article_id}.txt"
        outside = self.folder / f"{article_id}.txt"
        outside.write_bytes(b"secret")
        cases = [(str(original), 0, "file"), (str(outside), 1, "file"),
                 (str(self.uploads / "other.txt"), 1, "file"), (str(original), 1, "url"),
                 (str(self.uploads / f"{article_id}.pdf"), 1, "file")]
        for path, owned, kind in cases:
            with self.subTest(path=path, owned=owned, kind=kind):
                with write_transaction(self.database) as connection:
                    connection.execute("UPDATE articles SET file_path = ?, upload_owned = ?, source_kind = ? WHERE id = ?",
                                       (path, owned, kind, article_id))
                self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 404)
        original.unlink()
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE articles SET file_path = ?, source_kind = 'file' WHERE id = ?", (str(original), article_id))
        self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 404)
        self.assertEqual(self.client.get("/api/documents/missing/original").status_code, 404)

    def test_original_rejects_symlink_even_when_target_is_inside_uploads(self):
        response = self.client.post("/api/documents", files={"file": ("report.txt", b"owned")})
        article_id = response.json()["id"]
        original = self.uploads / f"{article_id}.txt"
        original.unlink()
        target = self.uploads / "target.txt"
        target.write_bytes(b"not the upload")
        try:
            original.symlink_to(target)
        except OSError:
            self.skipTest("Creating symlinks is not permitted on this host")
        self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 404)

    def test_original_rejects_opened_reparse_points(self):
        response = self.client.post("/api/documents", files={"file": ("report.txt", b"owned")})
        article_id = response.json()["id"]
        metadata = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400, st_nlink=1)
        with patch("api.main.os.fstat", return_value=metadata):
            self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 404)

    def test_original_rejects_multiply_linked_files(self):
        response = self.client.post("/api/documents", files={"file": ("report.txt", b"owned")})
        article_id = response.json()["id"]
        metadata = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_nlink=2)
        with patch("api.main.os.fstat", return_value=metadata):
            self.assertEqual(self.client.get(f"/api/documents/{article_id}/original").status_code, 404)

    def test_original_rejects_noncanonical_article_id(self):
        with write_transaction(self.database) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path, upload_owned) VALUES (?, ?, ?, ?, 1)",
                ("not-a-uuid", "Report", "text/plain", str(self.uploads / "not-a-uuid.txt")),
            )
        self.assertEqual(self.client.get("/api/documents/not-a-uuid/original").status_code, 404)