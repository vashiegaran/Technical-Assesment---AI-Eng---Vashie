from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schema.sql"


class SchemaTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.add_article()

    def add_article(
        self, article_id: str = "article_a", content_hash: str | None = None,
        status: str = "pending",
    ) -> None:
        self.connection.execute(
            """INSERT INTO articles (id, title, media_type, file_path, content_hash, status)
            VALUES (?, ?, 'text/plain', ?, ?, ?)""",
            (article_id, "Chip supply chain", f"data/uploads/{article_id}.txt", content_hash, status),
        )

    def add_chunk(
        self, chunk_id: str = "chunk_1", article_id: str = "article_a",
        position: int = 0, token_count: int = 9,
    ) -> None:
        self.connection.execute(
            """INSERT INTO chunks (id, article_id, position, text, token_count)
            VALUES (?, ?, ?, ?, ?)""",
            (chunk_id, article_id, position, "A chip company operates in Penang.", token_count),
        )

    def add_entity(
        self, entity_id: str = "company", name: str = "Chip Company",
        entity_type: str = "COMPANY", wikidata_id: str | None = None,
    ) -> None:
        self.connection.execute(
            """INSERT INTO entities (id, name, normalized_name, type, wikidata_id)
            VALUES (?, ?, ?, ?, ?)""",
            (entity_id, name, name.casefold(), entity_type, wikidata_id),
        )

    def add_relationship(
        self, relationship_id: str = "relationship_1", chunk_id: str | None = "chunk_1",
        source: str = "llm", confidence: float = 0.9, target_id: str = "penang",
    ) -> None:
        self.connection.execute(
            """INSERT INTO relationships
            (id, source_id, target_id, type, confidence, source, chunk_id)
            VALUES (?, 'company', ?, 'OPERATES_IN', ?, ?, ?)""",
            (relationship_id, target_id, confidence, source, chunk_id),
        )

    def add_graph_evidence(self) -> None:
        self.add_chunk()
        self.add_entity()
        self.add_entity("penang", "Penang", "LOCATION")
        self.connection.executemany(
            "INSERT INTO chunk_entities (chunk_id, entity_id) VALUES (?, ?)",
            [("chunk_1", "company"), ("chunk_1", "penang")],
        )
        self.add_relationship()


class SchemaStructureTests(SchemaTestCase):
    def test_only_documented_tables_and_no_triggers_exist(self) -> None:
        tables = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        self.assertEqual({row[0] for row in tables}, {
            "articles", "chunks", "communities", "entities", "chunk_entities",
            "relationships", "events", "event_entities", "event_sources",
            "wikidata_cache", "conversations", "messages", "agent_traces", "settings",
        })
        self.assertEqual(
            self.connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall(),
            [],
        )

    def test_schema_is_idempotent(self) -> None:
        self.connection.commit()
        self.connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(self.connection.execute("PRAGMA user_version").fetchone(), (5,))
        self.assertEqual(self.connection.execute("PRAGMA foreign_keys").fetchone(), (1,))
        self.assertEqual(self.connection.execute("SELECT count(*) FROM articles").fetchone(), (1,))

    def test_documented_lookup_indexes_exist(self) -> None:
        indexes = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        ).fetchall()
        self.assertEqual({row[0] for row in indexes}, {
            "idx_articles_status", "idx_chunks_article", "idx_chunk_entities_entity",
            "idx_rel_source", "idx_rel_target", "idx_rel_chunk", "idx_entities_community",
            "idx_messages_conversation", "idx_agent_traces_request", "idx_events_date", "idx_event_entities_entity",
            "idx_event_sources_chunk", "idx_articles_normalized_url",
        })

    def test_text_primary_keys_are_not_nullable(self) -> None:
        columns = self.connection.execute(
            """SELECT schema.name, info.name, info.[notnull]
            FROM sqlite_master AS schema, pragma_table_info(schema.name) AS info
            WHERE schema.type = 'table' AND info.pk > 0 AND info.type = 'TEXT'"""
        ).fetchall()
        self.assertTrue(columns)
        for table_name, column_name, not_null in columns:
            with self.subTest(table=table_name, column=column_name):
                self.assertEqual(not_null, 1)

    def test_records_survive_database_reopen(self) -> None:
        self.add_graph_evidence()
        self.connection.execute(
            "UPDATE articles SET content_hash = ?, status = 'completed'", ("a" * 64,)
        )
        self.connection.commit()
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "app.db"
            with closing(sqlite3.connect(database_path)) as persisted:
                self.connection.backup(persisted)
            with closing(sqlite3.connect(database_path)) as reopened:
                reopened.execute("PRAGMA foreign_keys = ON")
                self.assertEqual(
                    reopened.execute("SELECT status FROM articles WHERE id = 'article_a'").fetchone(),
                    ("completed",),
                )
                self.assertEqual(reopened.execute("SELECT count(*) FROM relationships").fetchone(), (1,))
                self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(reopened.execute("PRAGMA integrity_check").fetchone(), ("ok",))


class ArticleSchemaTests(SchemaTestCase):
    def test_url_identity_is_unique_and_source_kind_is_valid(self) -> None:
        self.connection.execute("UPDATE articles SET source_kind = 'url', normalized_url = 'https://example.com/'")
        self.add_article('other')
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("UPDATE articles SET normalized_url = 'https://example.com/' WHERE id = 'other'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("UPDATE articles SET source_kind = 'unknown' WHERE id = 'other'")

    def test_multiple_pending_articles_allow_null_hashes(self) -> None:
        self.add_article("article_b")
        self.assertEqual(
            self.connection.execute("SELECT status, content_hash FROM articles").fetchall(),
            [("pending", None), ("pending", None)],
        )

    def test_completed_article_requires_hash_on_insert_and_update(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_article("article_b", status="completed")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("UPDATE articles SET status = 'completed'")

    def test_article_can_complete_after_hash_is_calculated(self) -> None:
        self.connection.execute("UPDATE articles SET status = 'processing'")
        self.connection.execute("UPDATE articles SET content_hash = ?", ("a" * 64,))
        self.connection.execute("UPDATE articles SET status = 'completed'")
        self.assertEqual(
            self.connection.execute("SELECT status, content_hash FROM articles").fetchone(),
            ("completed", "a" * 64),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("UPDATE articles SET content_hash = NULL")

    def test_duplicate_hash_is_rejected_on_insert_and_background_update(self) -> None:
        self.connection.execute("UPDATE articles SET content_hash = ?", ("a" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_article("duplicate", "a" * 64)
        self.add_article("article_b")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute(
                "UPDATE articles SET content_hash = ? WHERE id = 'article_b'", ("a" * 64,)
            )
        self.connection.execute(
            "UPDATE articles SET status = 'failed', error = ? WHERE id = 'article_b'",
            ("Duplicate of article_a",),
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT status, content_hash, error FROM articles WHERE id = 'article_b'"
            ).fetchone(),
            ("failed", None, "Duplicate of article_a"),
        )

    def test_hash_must_be_lowercase_sha256_hex_when_present(self) -> None:
        for invalid_hash in ("", "invalid", "a" * 63, "a" * 65, "g" * 64, "A" * 64):
            with self.subTest(content_hash=invalid_hash):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.connection.execute("UPDATE articles SET content_hash = ?", (invalid_hash,))

    def test_failure_before_extraction_can_retain_null_hash(self) -> None:
        self.connection.execute("UPDATE articles SET status = 'failed', error = 'No extractable text'")
        self.assertEqual(
            self.connection.execute("SELECT status, content_hash FROM articles").fetchone(),
            ("failed", None),
        )

    def test_replace_can_reset_hash_and_chunks_without_new_article_id(self) -> None:
        self.add_chunk()
        self.connection.execute(
            "UPDATE articles SET content_hash = ?, status = 'completed', clean_text = ?",
            ("a" * 64, "Investment: 10 million"),
        )
        self.connection.commit()
        with self.connection:
            self.connection.execute("DELETE FROM chunks WHERE article_id = 'article_a'")
            self.connection.execute(
                """UPDATE articles SET status = 'pending', content_hash = NULL,
                clean_text = NULL, summary = NULL, error = NULL,
                file_path = 'data/uploads/replacement.txt' WHERE id = 'article_a'"""
            )
        self.assertEqual(
            self.connection.execute("SELECT id, status, content_hash, clean_text FROM articles").fetchall(),
            [("article_a", "pending", None, None)],
        )
        self.assertEqual(self.connection.execute("SELECT count(*) FROM chunks").fetchone(), (0,))
        self.connection.execute(
            "UPDATE articles SET content_hash = ?, clean_text = ?, status = 'completed'",
            ("b" * 64, "Investment: 20 million"),
        )
        self.assertEqual(
            self.connection.execute("SELECT clean_text FROM articles").fetchone(),
            ("Investment: 20 million",),
        )

    def test_article_validation(self) -> None:
        for statement in (
            "UPDATE articles SET title = ' '",
            "UPDATE articles SET media_type = 'application/exe'",
            "UPDATE articles SET status = 'queued'",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.connection.execute(statement)


class ChunkSchemaTests(SchemaTestCase):
    def test_duplicate_chunk_position_is_rejected(self) -> None:
        self.add_chunk()
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_chunk(chunk_id="duplicate_chunk")
        self.add_article("article_b")
        self.add_chunk("chunk_b", "article_b")

    def test_invalid_chunk_bounds_and_missing_article_are_rejected(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_chunk(position=-1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_chunk(token_count=0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_chunk(article_id="missing_article")


class GraphSchemaTests(SchemaTestCase):
    def test_entities_have_unique_names_and_optional_unique_qids(self) -> None:
        self.add_entity()
        self.add_entity("penang", "Penang", "LOCATION")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_entity("duplicate_name")
        self.add_entity("linked", "Linked Company", wikidata_id="Q123")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_entity("duplicate_qid", "Another Company", wikidata_id="Q123")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_entity("invalid_type", "Other", "UNKNOWN")

    def test_relationships_require_evidence_except_wikidata(self) -> None:
        self.add_graph_evidence()
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_relationship("no_evidence", chunk_id=None)
        self.add_relationship("external", chunk_id=None, source="wikidata")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_relationship("missing_chunk", chunk_id="missing")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_relationship("missing_target", target_id="missing")

    def test_relationship_validation_and_distinct_evidence(self) -> None:
        self.add_graph_evidence()
        self.add_relationship("second_evidence", confidence=1)
        self.add_relationship("zero_confidence", confidence=0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_relationship("self_loop", target_id="company")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_relationship("invalid_source", source="unknown")
        for confidence in (-0.1, 1.1):
            with self.subTest(confidence=confidence):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.add_relationship("invalid_confidence", confidence=confidence)

    def test_deleting_article_removes_its_evidence_but_keeps_shared_entities(self) -> None:
        self.add_graph_evidence()
        self.add_article("article_b")
        self.add_chunk("chunk_b", "article_b")
        self.connection.execute("INSERT INTO chunk_entities VALUES ('chunk_b', 'company')")
        self.add_relationship("relationship_b", "chunk_b")
        self.connection.execute("DELETE FROM articles WHERE id = 'article_a'")
        self.assertEqual(self.connection.execute("SELECT id FROM chunks").fetchall(), [("chunk_b",)])
        self.assertEqual(
            self.connection.execute("SELECT id FROM relationships").fetchall(), [("relationship_b",)]
        )
        self.assertEqual(
            self.connection.execute("SELECT * FROM chunk_entities").fetchall(), [("chunk_b", "company")]
        )
        self.assertEqual(self.connection.execute("SELECT count(*) FROM entities").fetchone(), (2,))

    def test_deleting_community_keeps_entities_and_clears_membership(self) -> None:
        self.connection.execute("INSERT INTO communities (id, title) VALUES (1, 'Malaysia')")
        self.add_entity()
        self.connection.execute("UPDATE entities SET community_id = 1")
        self.connection.execute("DELETE FROM communities WHERE id = 1")
        self.assertEqual(
            self.connection.execute("SELECT id, community_id FROM entities").fetchall(), [("company", None)]
        )

    def test_deleting_entity_removes_mentions_and_relationships_not_chunks(self) -> None:
        self.add_graph_evidence()
        self.connection.execute("DELETE FROM entities WHERE id = 'company'")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM relationships").fetchone(), (0,))
        self.assertEqual(
            self.connection.execute("SELECT * FROM chunk_entities").fetchall(), [("chunk_1", "penang")]
        )
        self.assertEqual(self.connection.execute("SELECT count(*) FROM chunks").fetchone(), (1,))


class EventSchemaTests(SchemaTestCase):
    def test_event_sources_cascade_but_event_cleanup_is_explicit(self) -> None:
        self.add_graph_evidence()
        self.connection.execute(
            """INSERT INTO events (id, date, precision, what, importance)
            VALUES ('event_1', '2025-04', 'month', 'New export controls announced', 80)"""
        )
        self.connection.execute("INSERT INTO event_entities VALUES ('event_1', 'company')")
        self.connection.execute(
            """INSERT INTO event_sources (event_id, chunk_id, reported_date, precision, what, importance)
            VALUES ('event_1', 'chunk_1', '2025-04', 'month', 'New export controls announced', 80)"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("INSERT INTO event_entities VALUES ('event_1', 'company')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute(
                "INSERT INTO event_sources SELECT * FROM event_sources WHERE event_id = 'event_1'"
            )
        self.connection.execute("DELETE FROM articles WHERE id = 'article_a'")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM event_sources").fetchone(), (0,))
        self.assertEqual(self.connection.execute("SELECT count(*) FROM events").fetchone(), (1,))
        self.connection.execute("DELETE FROM events WHERE id = 'event_1'")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM event_entities").fetchone(), (0,))

    def test_event_precision_and_importance_are_validated(self) -> None:
        for precision, importance in (("week", 50), ("day", -1), ("year", 101)):
            with self.subTest(precision=precision, importance=importance):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.connection.execute(
                        "INSERT INTO events (id, date, precision, what, importance) VALUES (?, ?, ?, ?, ?)",
                        ("invalid_event", "2025", precision, "Test event", importance),
                    )


class ConversationSchemaTests(SchemaTestCase):
    def test_conversation_deletion_cascades_messages(self) -> None:
        self.connection.execute("INSERT INTO conversations (id) VALUES ('conversation_1')")
        self.connection.execute(
            """INSERT INTO messages (id, conversation_id, role, content, summary, metadata)
            VALUES ('message_1', 'conversation_1', 'assistant', 'Answer [1]', 'Summary', ?)""",
            ('{"citations": ["article_a"]}',),
        )
        for role in ("user", "assistant"):
            self.connection.execute(
                "INSERT INTO messages (id, conversation_id, role, content) VALUES (?, ?, ?, ?)",
                (role, "conversation_1", role, "Message"),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("UPDATE messages SET role = 'system' WHERE id = 'message_1'")
        self.assertEqual(
            self.connection.execute(
                "SELECT summary, metadata FROM messages WHERE id = 'message_1'"
            ).fetchone(),
            ("Summary", '{"citations": ["article_a"]}'),
        )
        self.connection.execute("DELETE FROM conversations WHERE id = 'conversation_1'")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM messages").fetchone(), (0,))


class SettingsAndCacheSchemaTests(SchemaTestCase):
    def test_cache_allows_negative_lookup_and_settings_keys_are_unique(self) -> None:
        self.connection.execute("INSERT INTO wikidata_cache (query) VALUES ('unmatched company')")
        self.assertEqual(
            self.connection.execute("SELECT wikidata_id FROM wikidata_cache").fetchone(), (None,)
        )
        self.connection.execute("INSERT INTO settings (key, value) VALUES ('llm_provider', 'mock')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("INSERT INTO settings (key, value) VALUES ('llm_provider', 'openai')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.connection.execute("INSERT INTO settings (key, value) VALUES ('top_k', NULL)")


if __name__ == "__main__":
    unittest.main()