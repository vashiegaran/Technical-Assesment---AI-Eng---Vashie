from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.ingest.chunk import chunk_text
from api.ingest.extract import DocumentExtractionError, ExtractedDocument, MissingParserError
from api.ingest.graph_extract import ChunkExtraction, ExtractedEntity, ExtractedEvent, ExtractedRelationship
from api.ingest.persist import persist_graph
from api.ingest.pipeline import ArticleStateError
from api.ingest.prepare import PreparedDocument, prepare_document
from api.ingest.quality import DocumentQualityError
from api.ingest.runner import _failure_message, ingest_article, recover_interrupted
from api.llm.mock import MockClient
from api.llm.usage import current_ledger


TEXT = "AMD and Intel expanded semiconductor research in Malaysia. " * 30


class FakeIndex:
    def __init__(self):
        self.points = {}
        self.fail_upsert = False
        self.fail_delete = False

    def upsert_chunks(self, article_id, chunks):
        self.points[article_id] = list(chunks)
        if self.fail_upsert:
            raise RuntimeError("secret index error")

    def delete_article(self, article_id):
        if self.fail_delete:
            raise RuntimeError("cleanup failed")
        self.points.pop(article_id, None)


class IngestionRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database_path = self.folder / "app.db"
        initialize_database(self.database_path, environment={})
        self.index = FakeIndex()
        self.client = MockClient()
        token_patch = patch("api.ingest.runner.chunk_text", side_effect=lambda text: chunk_text(text, token_counter=lambda value: len(value.split())))
        token_patch.start()
        self.addCleanup(token_patch.stop)

    def add_article(self, article_id, text=TEXT):
        path = self.folder / f"{article_id}.txt"
        path.write_text(text, encoding="utf-8")
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES (?, ?, 'text/plain', ?)",
                               (article_id, "Original title", str(path)))

    def ingest(self, article_id):
        return ingest_article(article_id, database_path=self.database_path, index=self.index, client=self.client)

    def row(self, article_id):
        with read_connection(self.database_path) as connection:
            return connection.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()

    def test_happy_path_and_provenance(self):
        self.add_article("first")
        outcome = self.ingest("first")
        self.assertEqual(outcome.status, "completed")
        self.assertGreater(outcome.chunk_count, 0)
        self.assertEqual(self.row("first")["title"], "Original title")
        self.assertIn("AMD and Intel", self.row("first")["summary"])
        with read_connection(self.database_path) as connection:
            chunks = connection.execute("SELECT id, text, position FROM chunks WHERE article_id = 'first' ORDER BY position").fetchall()
            names = connection.execute("SELECT name, type FROM entities ORDER BY name").fetchall()
            relations = connection.execute("SELECT chunk_id, confidence FROM relationships").fetchall()
            mentions = connection.execute("SELECT COUNT(*) FROM chunk_entities").fetchone()[0]
        self.assertEqual([tuple(row) for row in chunks], self.index.points["first"])
        self.assertIn(("Malaysia", "LOCATION"), [tuple(row) for row in names])
        self.assertGreater(mentions, 0)
        self.assertTrue(relations)
        self.assertTrue(all(row["chunk_id"] in {chunk["id"] for chunk in chunks} and row["confidence"] == 0.4 for row in relations))

    def test_failure_after_partial_upsert_cleans_and_sanitizes(self):
        self.add_article("first")
        self.index.fail_upsert = True
        with self.assertRaises(RuntimeError):
            self.ingest("first")
        row = self.row("first")
        self.assertEqual((row["status"], row["error"], row["content_hash"]), ("failed", "Vector indexing failed. Check the service and try again.", None))
        self.assertNotIn("first", self.index.points)
        self.assertEqual(row["ingestion_stage"], "indexing")
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)

    def test_cleanup_failure_leaves_processing(self):
        self.add_article("first")
        self.index.fail_upsert = self.index.fail_delete = True
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            self.ingest("first")
        self.assertEqual(self.row("first")["status"], "processing")
        self.assertIn("first", self.index.points)

    def test_duplicate_and_quality(self):
        self.add_article("first")
        self.add_article("second")
        self.add_article("short", "short")
        self.ingest("first")
        duplicate = self.ingest("second")
        self.assertEqual((duplicate.status, duplicate.duplicate_of), ("duplicate", "first"))
        self.assertEqual(self.row("second")["status"], "failed")
        with self.assertRaises(DocumentQualityError):
            self.ingest("short")
        self.assertEqual(self.row("short")["status"], "failed")
        self.assertEqual(self.row("short")["ingestion_stage"], "preparing")
        self.assertIn("200 characters and 50 words", self.row("short")["error"])

    def test_graph_validation_failure_reports_stage_without_document_content(self):
        self.add_article("first")
        def invalid_response(*args, **kwargs):
            return ChunkExtraction.model_validate({"entities": [{"name": "private document text"}]})
        with patch("api.ingest.runner.extract_graph", side_effect=invalid_response):
            with self.assertRaises(ValueError):
                self.ingest("first")
        message = self.row("first")["error"]
        self.assertIn("Entity and relationship extraction", message)
        self.assertIn("required format after retrying", message)
        self.assertNotIn("private document text", message)

    def test_summary_failure_fails_document_and_cleans_up(self):
        self.add_article("first")
        with patch("api.ingest.runner.summarize_article", side_effect=RuntimeError("private summary detail")):
            with self.assertRaisesRegex(RuntimeError, "private summary detail"):
                self.ingest("first")
        row = self.row("first")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["ingestion_stage"], "extracting")
        self.assertIn("Article summarization", row["error"])
        self.assertNotIn("private summary detail", row["error"])
        self.assertIsNone(row["summary"])
        self.assertNotIn("first", self.index.points)
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)

    def test_summary_and_extraction_run_concurrently(self):
        self.add_article("first")
        rendezvous = threading.Barrier(2, timeout=5)
        threads = set()
        summary_ledgers = []

        def summarize(**kwargs):
            threads.add(threading.get_ident())
            ledger = current_ledger()
            summary_ledgers.append((ledger.task_id, ledger.step))
            rendezvous.wait()
            return "Summary"

        first_chunk = True

        def extract(*args, **kwargs):
            nonlocal first_chunk
            threads.add(threading.get_ident())
            if first_chunk:
                first_chunk = False
                rendezvous.wait()
            return ChunkExtraction()

        with patch("api.ingest.runner.summarize_article", side_effect=summarize), \
                patch("api.ingest.runner.extract_graph", side_effect=extract):
            outcome = self.ingest("first")
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(self.row("first")["summary"], "Summary")
        self.assertEqual(len(threads), 2)
        self.assertEqual(summary_ledgers, [("first", None)])

    def test_extraction_has_document_and_chunk_logging_context(self):
        self.add_article("first")
        contexts = []
        def capture_context(*args, **kwargs):
            ledger = current_ledger()
            contexts.append((ledger.task_id, ledger.step))
            return ChunkExtraction()
        with patch("api.ingest.runner.extract_graph", side_effect=capture_context):
            self.ingest("first")
        self.assertTrue(contexts)
        self.assertEqual(contexts, [("first", position) for position in range(len(contexts))])
        self.assertIsNone(current_ledger())

    def test_provider_failure_messages_do_not_include_error_details(self):
        error = RuntimeError("secret provider detail")
        error.status_code = 429
        message = _failure_message("Entity and relationship extraction", error)
        self.assertIn("rate or quota limit", message)
        self.assertNotIn("secret", message)

    def test_document_preparation_messages_are_specific_and_sanitized(self):
        for error, expected in ((MissingParserError("secret parser"), "not installed"),
                                (FileNotFoundError("secret path"), "could not be found"),
                                (DocumentExtractionError("secret content"), "could not be read")):
            with self.subTest(error=type(error).__name__):
                message = _failure_message("Document preparation", error)
                self.assertIn(expected, message)
                self.assertNotIn("secret", message)

    def test_recovery_and_committed_data(self):
        self.add_article("first")
        self.index.fail_upsert = self.index.fail_delete = True
        with self.assertRaises(RuntimeError):
            self.ingest("first")
        self.index.fail_delete = False
        self.assertEqual(recover_interrupted(database_path=self.database_path, index=self.index), ["first"])
        self.assertEqual((self.row("first")["status"], self.row("first")["content_hash"], self.row("first")["clean_text"]), ("pending", None, None))
        self.assertIsNone(self.row("first")["ingestion_stage"])
        self.index.fail_upsert = False
        self.ingest("first")
        self.assertEqual(recover_interrupted(database_path=self.database_path, index=self.index), [])
        self.assertIn("first", self.index.points)

    def test_checkpoints_are_ordered_and_visible_before_each_stage(self):
        from api.ingest.runner import _checkpoint

        self.add_article("first")
        seen = []
        def capture(database_path, expected, stage):
            self.assertEqual(self.row("first")["ingestion_stage"], expected["ingestion_stage"])
            result = _checkpoint(database_path, expected, stage)
            seen.append((stage, self.row("first")["ingestion_stage"]))
            return result
        with patch("api.ingest.runner._checkpoint", side_effect=capture):
            self.ingest("first")
        self.assertEqual(seen, [(stage, stage) for stage in ("deduplicating", "chunking", "extracting", "indexing", "saving")])
        self.assertEqual(self.row("first")["ingestion_stage"], "saving")

    def test_concurrent_claim_is_refused(self):
        self.add_article("first")
        entered, release = threading.Event(), threading.Event()
        original = self.index.upsert_chunks
        def wait_upsert(article_id, chunks):
            entered.set()
            self.assertTrue(release.wait(5))
            original(article_id, chunks)
        self.index.upsert_chunks = wait_upsert
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.ingest, "first")
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(ArticleStateError):
                    self.ingest("first")
            finally:
                release.set()
            self.assertEqual(future.result().status, "completed")

    def test_concurrent_duplicate_reservations(self):
        self.add_article("first")
        self.add_article("second")
        barrier = threading.Barrier(2)
        def prepare_together(path, media_type):
            document = prepare_document(path, media_type)
            barrier.wait(timeout=5)
            return document
        with patch("api.ingest.runner.prepare_document", side_effect=prepare_together):
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(self.ingest, ("first", "second")))
        self.assertEqual(sorted(outcome.status for outcome in outcomes), ["completed", "duplicate"])
        self.assertEqual(sorted(self.row(article_id)["status"] for article_id in ("first", "second")),
                         ["completed", "failed"])

    def test_reserved_hash_change_fails_without_overwriting_row(self):
        self.add_article("first")
        original = self.index.upsert_chunks
        def mutate(article_id, chunks):
            original(article_id, chunks)
            with write_transaction(self.database_path) as connection:
                connection.execute("UPDATE articles SET content_hash = ? WHERE id = ?", ("a" * 64, article_id))
        self.index.upsert_chunks = mutate
        with self.assertRaises(ArticleStateError):
            self.ingest("first")
        self.assertEqual(self.row("first")["content_hash"], "a" * 64)
        self.assertEqual(self.row("first")["status"], "processing")
        self.assertNotIn("first", self.index.points)

    def test_external_checkpoint_change_fences_ingestion(self):
        self.add_article("first")
        original = self.index.upsert_chunks
        def mutate(article_id, chunks):
            original(article_id, chunks)
            with write_transaction(self.database_path) as connection:
                connection.execute("UPDATE articles SET ingestion_stage = 'preparing' WHERE id = ?", (article_id,))
        self.index.upsert_chunks = mutate
        with self.assertRaises(ArticleStateError):
            self.ingest("first")
        self.assertEqual((self.row("first")["status"], self.row("first")["ingestion_stage"]), ("processing", "preparing"))
        self.assertNotIn("first", self.index.points)

    def test_stale_path_does_not_overwrite_state(self):
        self.add_article("first")
        original = self.index.upsert_chunks
        def mutate(article_id, chunks):
            original(article_id, chunks)
            with write_transaction(self.database_path) as connection:
                connection.execute("UPDATE articles SET file_path = 'new-path' WHERE id = ?", (article_id,))
        self.index.upsert_chunks = mutate
        with self.assertRaises(ArticleStateError):
            self.ingest("first")
        self.assertEqual((self.row("first")["status"], self.row("first")["file_path"]), ("processing", "new-path"))
        self.assertNotIn("first", self.index.points)
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 0)

    def test_existing_chunks_fail_closed(self):
        self.add_article("first")
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO chunks VALUES ('old', 'first', 0, 'old', 1)")
        with self.assertRaises(ArticleStateError):
            self.ingest("first")
        with write_transaction(self.database_path) as connection:
            connection.execute("UPDATE articles SET status = 'processing' WHERE id = 'first'")
        with self.assertRaises(ArticleStateError):
            recover_interrupted(database_path=self.database_path, index=self.index)
        self.assertEqual(self.row("first")["status"], "processing")

    def test_graph_rollback_after_persist(self):
        self.add_article("first")
        def persist_then_fail(connection, article_id, chunks, published_at):
            persist_graph(connection, article_id, chunks, published_at)
            raise RuntimeError("private detail")
        with patch("api.ingest.runner.persist_graph", side_effect=persist_then_fail):
            with self.assertRaises(RuntimeError):
                self.ingest("first")
        with read_connection(self.database_path) as connection:
            for table in ("chunks", "entities", "chunk_entities", "relationships", "events", "event_sources"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertNotIn("first", self.index.points)
        self.assertEqual(self.row("first")["error"], "Saving graph data failed. Check the service and try again.")

    def test_nonmock_extraction_event_provenance(self):
        self.add_article("first")
        class FakeClient:
            is_mock = False
            def text(self, **kwargs):
                return "AMD announced a deal."

            def json(self, **kwargs):
                return ChunkExtraction(
                    entities=[ExtractedEntity(name="AMD", type="COMPANY", description="Company", importance=80),
                              ExtractedEntity(name="Intel", type="COMPANY", description="Company", importance=80)],
                    relationships=[ExtractedRelationship(source="AMD", target="Intel", type="PARTNERS_WITH",
                                   description="Reported", confidence=0.8)],
                    events=[ExtractedEvent(date_text="2024-01-03", what="AMD announced a deal", who=["AMD"], importance=80)],
                )
        self.client = FakeClient()
        self.ingest("first")
        self.assertEqual(self.row("first")["summary"], "AMD announced a deal.")
        with read_connection(self.database_path) as connection:
            row = connection.execute("SELECT event_sources.chunk_id, chunks.article_id, events.date FROM event_sources "
                                     "JOIN chunks ON chunks.id = event_sources.chunk_id "
                                     "JOIN events ON events.id = event_sources.event_id").fetchone()
            self.assertEqual((row["article_id"], row["date"]), ("first", "2024-01-03"))
            self.assertIn(row["chunk_id"], {point[0] for point in self.index.points["first"]})

    def test_metadata_preserves_existing_values(self):
        self.add_article("first")
        with write_transaction(self.database_path) as connection:
            connection.execute("UPDATE articles SET author = 'Existing' WHERE id = 'first'")
        def prepare(path, media_type):
            document = prepare_document(path, media_type)
            return PreparedDocument(ExtractedDocument(text=document.metadata.text, title="Other", author="New",
                                    publisher="Publisher", published_at="2024-01-03"),
                                    document.clean_text, document.content_hash)
        with patch("api.ingest.runner.prepare_document", side_effect=prepare):
            self.ingest("first")
        row = self.row("first")
        self.assertEqual((row["title"], row["author"], row["publisher"], row["published_at"]),
                         ("Original title", "Existing", "Publisher", "2024-01-03"))

    def test_recovery_cleanup_failure_and_duplicate_cleanup_failure(self):
        self.add_article("first")
        self.add_article("second")
        self.ingest("first")
        self.index.fail_delete = True
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            self.ingest("second")
        self.assertEqual(self.row("second")["status"], "processing")
        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            recover_interrupted(database_path=self.database_path, index=self.index)
        self.assertEqual(self.row("second")["status"], "processing")
        self.index.fail_delete = False
        self.assertEqual(recover_interrupted(database_path=self.database_path, index=self.index), ["second"])
        self.assertIn("first", self.index.points)

    def test_completed_state_is_never_cleaned_by_stale_worker(self):
        self.add_article("first")
        original = self.index.upsert_chunks
        def mutate(article_id, chunks):
            original(article_id, chunks)
            with write_transaction(self.database_path) as connection:
                connection.execute("UPDATE articles SET status = 'completed' WHERE id = ?", (article_id,))
        self.index.upsert_chunks = mutate
        with self.assertRaises(ArticleStateError):
            self.ingest("first")
        self.assertEqual(self.row("first")["status"], "completed")
        self.assertIn("first", self.index.points)

    def test_mock_gazetteer_uses_stored_alias_type(self):
        self.add_article("first", "Acme and AMD expanded semiconductor research in Malaysia. " * 30)
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO entities (id, name, normalized_name, type, aliases) "
                               "VALUES ('acme', 'Acme Holdings', 'acme holdings', 'ORGANIZATION', '[\"Acme\"]')")
        self.ingest("first")
        with read_connection(self.database_path) as connection:
            self.assertGreater(connection.execute("SELECT COUNT(*) FROM chunk_entities WHERE entity_id = 'acme'").fetchone()[0], 0)