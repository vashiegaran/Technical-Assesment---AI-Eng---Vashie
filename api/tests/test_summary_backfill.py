from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.ingest.derived import SNAPSHOT_KEY, build_derived_snapshot, graph_identity, source_identity
from api.ingest.summaries import EXTRACTIVE_MAX_LENGTH, extractive_summary
from api.ingest.vector_index import VectorIndex
from api.tests.test_derived_vector_index import DenseModel, SparseModel


class SummaryBackfillTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.database = self.folder / "test.db"
        initialize_database(self.database, environment={})
        guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected network access"))
        guard.start()
        self.addCleanup(guard.stop)

    def add_article(self, identifier, *, text="red first sentence. Second sentence.", summary=None,
                    status="completed", deletion=0):
        with write_transaction(self.database) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path, status, content_hash, "
                "clean_text, summary, deletion_requested) VALUES (?, ?, 'text/plain', ?, ?, ?, ?, ?, ?)",
                (identifier, identifier, identifier, status, identifier.encode().hex().ljust(64, "0")[:64],
                 text, summary, deletion),
            )
            connection.execute("INSERT INTO chunks VALUES (?, ?, 0, 'red evidence', 1)",
                               (identifier + "-chunk", identifier))

    def summaries(self):
        with read_connection(self.database) as connection:
            return {row["id"]: row["summary"] for row in connection.execute("SELECT id, summary FROM articles")}

    def test_backfills_only_eligible_articles_and_indexes_idempotently(self):
        self.add_article("eligible")
        self.add_article("blank", summary=" \t\n")
        self.add_article("existing", summary="Existing provider summary")
        self.add_article("pending", status="pending")
        self.add_article("processing", status="processing")
        self.add_article("failed", status="failed")
        self.add_article("deleted", deletion=1)
        self.add_article("null-text", text=None)
        self.add_article("blank-null-text", text=None, summary=" \t")
        self.add_article("blank-text", text=" \t\n")
        unchanged = ("existing", "pending", "processing", "failed", "deleted", "null-text",
                     "blank-null-text", "blank-text")
        with read_connection(self.database) as connection:
            before_rows = {row["id"]: tuple(row) for row in connection.execute("SELECT * FROM articles")
                           if row["id"] in unchanged}

        with patch("api.ingest.summaries.summarize_article", side_effect=AssertionError("Unexpected provider summary")):
            records, identity = build_derived_snapshot(self.database, include_identity=True)
        after = self.summaries()
        expected = "Extractive summary: red first sentence. Second sentence."
        self.assertEqual(after["eligible"], expected)
        self.assertEqual(after["blank"], expected)
        self.assertEqual(after["existing"], "Existing provider summary")
        for identifier in ("pending", "processing", "failed", "deleted", "null-text", "blank-text"):
            self.assertIsNone(after[identifier], identifier)
        self.assertEqual(after["blank-null-text"], " \t")
        with read_connection(self.database) as connection:
            after_rows = {row["id"]: tuple(row) for row in connection.execute("SELECT * FROM articles")
                          if row["id"] in unchanged}
        self.assertEqual(after_rows, before_rows)
        self.assertEqual(identity, source_identity(self.database))
        article_records = {record.id: record for record in records if record.kind == "article_summary"}
        self.assertEqual(set(article_records), {"eligible", "blank", "existing"})
        self.assertEqual(article_records["eligible"].text, expected)
        self.assertEqual(article_records["eligible"].provenance["chunk_ids"], ["eligible-chunk"])

        second_records, second_identity = build_derived_snapshot(self.database, include_identity=True)
        self.assertEqual(self.summaries(), after)
        self.assertEqual(second_identity, identity)
        self.assertEqual(second_records, records)

        index = VectorIndex(self.folder / "index", dense_model=DenseModel(), sparse_model=SparseModel())
        try:
            index.replace_derived_snapshot(SNAPSHOT_KEY, records)
            results = index.query_derived(SNAPSHOT_KEY, "red", kind="article_summary", mode="sparse")
            indexed = {result.payload["id"]: result.payload for result in results}
            self.assertEqual(indexed["eligible"]["text"], expected)
            self.assertEqual(indexed["eligible"]["provenance"]["article_ids"], ["eligible"])
        finally:
            index.close()

    def test_extraction_is_bounded_and_deterministic(self):
        text = " First sentence.\nSecond sentence! Third sentence? Fourth sentence. "
        expected = "Extractive summary: First sentence. Second sentence! Third sentence?"
        self.assertEqual(extractive_summary(text), expected)
        self.assertEqual(extractive_summary(text), expected)
        self.assertIsNone(extractive_summary(None))
        self.assertIsNone(extractive_summary(" \t\n"))
        long_summary = extractive_summary("x" * 2000)
        self.assertEqual(len(long_summary), EXTRACTIVE_MAX_LENGTH)
        self.assertTrue(long_summary.endswith("..."))
        self.assertEqual(extractive_summary("Short. " + "x" * 2000), "Extractive summary: Short.")

    def test_backfill_rolls_back_on_snapshot_failure(self):
        self.add_article("eligible")
        with patch("api.ingest.derived.generate_graph_summaries", side_effect=RuntimeError("failure")):
            with self.assertRaisesRegex(RuntimeError, "failure"):
                build_derived_snapshot(self.database)
        self.assertIsNone(self.summaries()["eligible"])

    def test_pending_deletion_defers_without_backfill(self):
        self.add_article("eligible")
        self.add_article("deleted", deletion=1)
        identity = graph_identity(self.database)
        self.assertIsNone(build_derived_snapshot(self.database, expected_graph=identity))
        self.assertIsNone(self.summaries()["eligible"])


if __name__ == "__main__":
    unittest.main()