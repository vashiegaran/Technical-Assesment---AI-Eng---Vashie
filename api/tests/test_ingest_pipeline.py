from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.ingest.pipeline import ArticleStateError, prepare_article
from api.ingest.prepare import prepare_document
from api.ingest.quality import DocumentQualityError


class ArticlePreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database_path = self.folder / "app.db"
        initialize_database(self.database_path, environment={})

    def add_article(self, article_id: str, text: str) -> None:
        path = self.folder / f"{article_id}.txt"
        path.write_text(text, encoding="utf-8")
        with write_transaction(self.database_path) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path) VALUES (?, ?, ?, ?)",
                (article_id, article_id, "text/plain", str(path)),
            )

    def test_concurrent_duplicate_preparation_reserves_only_one_hash(self) -> None:
        text = "Semiconductor supply chain research and industry news. " * 20
        for article_id in ("first", "second"):
            self.add_article(article_id, text)
        barrier = threading.Barrier(2)

        def synchronized_prepare(path: Path, media_type: str):
            result = prepare_document(path, media_type)
            barrier.wait(timeout=5)
            return result

        with patch("api.ingest.pipeline.prepare_document", side_effect=synchronized_prepare):
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(lambda value: prepare_article(value, database_path=self.database_path), ("first", "second")))
        self.assertEqual(sum(outcome.duplicate_of is not None for outcome in outcomes), 1)
        with read_connection(self.database_path) as connection:
            rows = connection.execute("SELECT id, status, content_hash, error FROM articles").fetchall()
        self.assertEqual(sum(row["content_hash"] is not None for row in rows), 1)
        self.assertEqual(sorted(row["status"] for row in rows), ["failed", "pending"])
        duplicate = next(row for row in rows if row["status"] == "failed")
        self.assertTrue(duplicate["error"].startswith("Duplicate of "))

    def test_quality_failure_is_recorded_without_a_hash(self) -> None:
        self.add_article("short", "Too short")
        with self.assertRaises(DocumentQualityError):
            prepare_article("short", database_path=self.database_path)
        with read_connection(self.database_path) as connection:
            row = connection.execute("SELECT status, error, content_hash FROM articles WHERE id = 'short'").fetchone()
        self.assertEqual(tuple(row), ("failed", "Content too short", None))

    def test_success_can_be_repeated_without_completing_article(self) -> None:
        self.add_article("article", "Semiconductor supply chain research and industry news. " * 20)
        first = prepare_article("article", database_path=self.database_path)
        second = prepare_article("article", database_path=self.database_path)
        self.assertIsNone(first.duplicate_of)
        self.assertIsNone(second.duplicate_of)
        with read_connection(self.database_path) as connection:
            row = connection.execute("SELECT status, content_hash, clean_text FROM articles").fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(len(row["content_hash"]), 64)
        self.assertIn("supply chain", row["clean_text"])

    def test_article_changed_during_preparation_is_not_overwritten(self) -> None:
        self.add_article("article", "Semiconductor supply chain research and industry news. " * 20)

        def mutate_article(path: Path, media_type: str):
            document = prepare_document(path, media_type)
            with write_transaction(self.database_path) as connection:
                connection.execute("UPDATE articles SET file_path = 'replacement.txt' WHERE id = 'article'")
            return document

        with patch("api.ingest.pipeline.prepare_document", side_effect=mutate_article):
            with self.assertRaises(ArticleStateError):
                prepare_article("article", database_path=self.database_path)
        with read_connection(self.database_path) as connection:
            row = connection.execute("SELECT file_path, content_hash, clean_text FROM articles").fetchone()
        self.assertEqual(tuple(row), ("replacement.txt", None, None))

    def test_missing_and_non_pending_articles_are_rejected(self) -> None:
        with self.assertRaises(ArticleStateError):
            prepare_article("missing", database_path=self.database_path)
        self.add_article("failed", "Too short")
        with write_transaction(self.database_path) as connection:
            connection.execute("UPDATE articles SET status = 'failed' WHERE id = 'failed'")
        with self.assertRaises(ArticleStateError):
            prepare_article("failed", database_path=self.database_path)

    def test_changed_content_cannot_replace_reserved_hash(self) -> None:
        self.add_article("article", "Semiconductor supply chain research and industry news. " * 20)
        prepare_article("article", database_path=self.database_path)
        (self.folder / "article.txt").write_text("Different technology and market developments today. " * 20, encoding="utf-8")
        with self.assertRaises(ArticleStateError):
            prepare_article("article", database_path=self.database_path)

    def test_unexpected_error_does_not_change_article(self) -> None:
        self.add_article("article", "Semiconductor supply chain research and industry news. " * 20)
        with patch("api.ingest.pipeline.prepare_document", side_effect=OSError("file unavailable")):
            with self.assertRaises(OSError):
                prepare_article("article", database_path=self.database_path)
        with read_connection(self.database_path) as connection:
            row = connection.execute("SELECT status, error, content_hash FROM articles").fetchone()
        self.assertEqual(tuple(row), ("pending", None, None))