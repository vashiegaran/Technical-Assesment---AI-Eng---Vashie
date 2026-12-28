from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from api.config import DATABASE_PATH, REPOSITORY_ROOT, SCHEMA_PATH, default_provider, default_settings
from api.db import IncompatibleDatabaseError, _legacy_schema, _migrate_v1, _migrate_v2, _v2_schema, initialize_database, read_connection, write_transaction


class DatabaseInitializationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "data" / "app.db"

    def test_initialization_creates_schema_wal_and_mock_defaults(self) -> None:
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
            settings = dict(connection.execute("SELECT key, value FROM settings").fetchall())
            self.assertEqual(settings, default_settings("mock"))

    def test_reinitialization_preserves_data_and_saved_settings(self) -> None:
        initialize_database(self.database_path, environment={})
        with write_transaction(self.database_path) as connection:
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path) VALUES (?, ?, ?, ?)",
                ("article_1", "Chip news", "text/plain", "article.txt"),
            )
            connection.execute("UPDATE settings SET value = '12' WHERE key = 'top_k'")
        initialize_database(self.database_path, environment={"OPENAI_API_KEY": "test-key"})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT title FROM articles").fetchone()["title"], "Chip news")
            self.assertEqual(connection.execute("SELECT value FROM settings WHERE key = 'top_k'").fetchone()[0], "12")
            self.assertEqual(connection.execute("SELECT value FROM settings WHERE key = 'llm_provider'").fetchone()[0], "mock")

    def test_v3_migration_preserves_articles_and_children(self) -> None:
        from api.db import _v3_schema

        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_v3_schema(SCHEMA_PATH.read_text(encoding="utf-8")))
            connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES ('a', 'Title', 'text/plain', 'a.txt')")
            connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('c', 'a', 0, 'evidence', 1)")
            connection.commit()
        initialize_database(self.database_path, environment={})
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(tuple(connection.execute("SELECT id, ingestion_stage, deletion_requested, upload_owned FROM articles").fetchone()), ('a', None, 0, 0))
            self.assertEqual(connection.execute("SELECT article_id FROM chunks").fetchone()[0], 'a')
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v4_migration_adds_agent_trace_store(self) -> None:
        from api.db import _v4_schema

        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_v4_schema(SCHEMA_PATH.read_text(encoding="utf-8")))
            connection.execute("INSERT INTO conversations (id, title) VALUES ('conversation', 'Trace test')")
            connection.commit()
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertIsNotNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_traces'"
            ).fetchone())
            self.assertEqual(connection.execute("SELECT title FROM conversations").fetchone()[0], "Trace test")

    def test_rebuilt_v3_catalog_migrates_and_v4_failure_rolls_back(self) -> None:
        from api.db import _migrate_v3, _v3_schema

        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_v2_schema(schema))
            _migrate_v2(connection, _v3_schema(schema))
            connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES ('a', 'Title', 'text/plain', 'keep.txt')")
            connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('c', 'a', 0, 'evidence', 1)")
            connection.commit()
            before = connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        def fail(connection):
            _migrate_v3(connection)
            if connection.execute('PRAGMA database_list').fetchone()[2]:
                raise RuntimeError('migration interrupted')
        with patch('api.db._migrate_v3', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'migration interrupted'):
                initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall(), before)
            self.assertEqual(connection.execute('SELECT article_id FROM chunks').fetchone()[0], 'a')
        initialize_database(self.database_path, environment={})
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 5)
            self.assertEqual(connection.execute('SELECT article_id FROM chunks').fetchone()[0], 'a')

    def create_v1(self, urls) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_legacy_schema(SCHEMA_PATH.read_text(encoding="utf-8")))
            for article_id, url in urls:
                connection.execute("INSERT INTO articles (id, title, url, media_type, file_path) VALUES (?, ?, ?, 'text/html', ?)",
                                   (article_id, article_id, url, article_id + '.html'))
                connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, ?, 0, 'evidence', 1)",
                                   (article_id + '-chunk', article_id))
            connection.execute("INSERT INTO settings (key, value) VALUES ('top_k', '37')")
            connection.commit()

    def test_v1_migration_preserves_rows_and_is_idempotent(self) -> None:
        self.create_v1([('first', 'https://www.example.com/report?utm_source=x'), ('file', None),
                        ('invalid', 'not a URL')])
        initialize_database(self.database_path, environment={})
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            rows = {row['id']: (row['url'], row['source_kind'], row['normalized_url'])
                    for row in connection.execute('SELECT * FROM articles')}
            self.assertEqual(rows['first'], ('https://www.example.com/report?utm_source=x', 'file', None))
            self.assertEqual(rows['file'], (None, 'file', None))
            self.assertEqual(rows['invalid'], ('not a URL', 'file', None))
            self.assertEqual(connection.execute('SELECT count(*) FROM chunks').fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT value FROM settings WHERE key = 'top_k'").fetchone()[0], '37')
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 5)

    def test_both_v2_catalogs_migrate_with_children_and_settings(self) -> None:
        schema = SCHEMA_PATH.read_text(encoding='utf-8')
        for migrated_v1 in (False, True):
            with self.subTest(migrated_v1=migrated_v1):
                path = self.database_path.parent / f'v2-{migrated_v1}.db'
                path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(path)) as connection:
                    connection.executescript(_legacy_schema(schema) if migrated_v1 else _v2_schema(schema))
                    if migrated_v1:
                        _migrate_v1(connection)
                    connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES ('a', 'Title', 'text/plain', 'a.txt')")
                    connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('c', 'a', 0, 'evidence', 1)")
                    connection.execute("INSERT INTO settings (key, value) VALUES ('top_k', '37')")
                    connection.commit()
                initialize_database(path, environment={})
                initialize_database(path, environment={})
                with read_connection(path) as connection:
                    self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 5)
                    self.assertEqual(tuple(connection.execute('SELECT id, title FROM articles').fetchone()), ('a', 'Title'))
                    self.assertEqual(connection.execute('SELECT article_id FROM chunks').fetchone()[0], 'a')
                    self.assertEqual(connection.execute("SELECT value FROM settings WHERE key = 'top_k'").fetchone()[0], '37')
                    self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
                    connection.execute('SELECT 1')

    def test_failed_v2_rebuild_rolls_back_catalog_and_children(self) -> None:
        schema = SCHEMA_PATH.read_text(encoding='utf-8')
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_v2_schema(schema))
            connection.execute("INSERT INTO articles (id, title, media_type, file_path) VALUES ('a', 'Title', 'text/plain', 'a.txt')")
            connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('c', 'a', 0, 'evidence', 1)")
            connection.commit()
            before = connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        def fail_after_rebuild(connection, current_schema):
            _migrate_v2(connection, current_schema)
            if connection.execute('PRAGMA database_list').fetchone()[2]:
                raise RuntimeError('simulated rebuild failure')
        with patch('api.db._migrate_v2', side_effect=fail_after_rebuild):
            with self.assertRaisesRegex(RuntimeError, 'simulated rebuild failure'):
                initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall(), before)
            self.assertEqual(connection.execute('SELECT article_id FROM chunks').fetchone()[0], 'a')
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_existing_foreign_key_violation_rolls_back_upgrade(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_v2_schema(SCHEMA_PATH.read_text(encoding='utf-8')))
            connection.execute('PRAGMA foreign_keys = OFF')
            connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('c', 'missing', 0, 'evidence', 1)")
            connection.commit()
        with self.assertRaisesRegex(IncompatibleDatabaseError, 'foreign key'):
            initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(connection.execute('SELECT article_id FROM chunks').fetchone()[0], 'missing')
            self.assertEqual(len(connection.execute('PRAGMA foreign_key_check').fetchall()), 1)

    def test_v1_normalization_collision_preserves_all_rows(self) -> None:
        self.create_v1([('first', 'https://www.example.com/report?utm_source=x'),
                        ('second', 'https://example.com/report')])
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 5)
            self.assertEqual(
                [tuple(row) for row in connection.execute(
                    'SELECT id, url, source_kind, normalized_url FROM articles ORDER BY id'
                )],
                [('first', 'https://www.example.com/report?utm_source=x', 'file', None),
                 ('second', 'https://example.com/report', 'file', None)],
            )
            self.assertEqual(connection.execute('SELECT count(*) FROM chunks').fetchone()[0], 2)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_modified_v1_schema_is_rejected_without_migration(self) -> None:
        self.create_v1([('first', 'https://example.com/')])
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute('CREATE INDEX unexpected_index ON articles(title)')
        with self.assertRaises(IncompatibleDatabaseError):
            initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT id FROM articles').fetchone()[0], 'first')

    def test_failed_migration_rolls_back_schema_and_data(self) -> None:
        self.create_v1([('first', 'https://example.com/')])
        def fail_after_migration(connection):
            _migrate_v1(connection)
            if connection.execute('PRAGMA database_list').fetchone()[2]:
                raise RuntimeError('simulated migration failure')
        with patch('api.db._migrate_v1', side_effect=fail_after_migration):
            with self.assertRaisesRegex(RuntimeError, 'simulated migration failure'):
                initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT id, url FROM articles').fetchall(), [('first', 'https://example.com/')])
            self.assertEqual(connection.execute('SELECT count(*) FROM chunks').fetchone()[0], 1)
            self.assertNotIn('normalized_url', [row[1] for row in connection.execute('PRAGMA table_info(articles)')])

    def test_incompatible_database_is_rejected_without_schema_mutation(self) -> None:
        self.database_path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("CREATE TABLE articles (id TEXT PRIMARY KEY, source_key TEXT)")
            connection.execute("INSERT INTO articles VALUES ('old', 'keep')")
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        with self.assertRaises(IncompatibleDatabaseError):
            initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM articles").fetchall(), [("old", "keep")])
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(connection.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0], 1)

    def test_partial_schema_is_rejected(self) -> None:
        initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("DROP TABLE messages")
        with self.assertRaises(IncompatibleDatabaseError):
            initialize_database(self.database_path, environment={})
        with closing(sqlite3.connect(self.database_path)) as connection:
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'messages'"
            ).fetchone())

    def test_provider_selection_and_missing_defaults_use_saved_provider(self) -> None:
        self.assertEqual(default_provider({"GEMINI_API_KEY": "key", "ANTHROPIC_API_KEY": "key"}), "anthropic")
        self.assertEqual(default_provider({"OPENAI_API_KEY": "  "}), "mock")
        self.assertEqual(default_settings("openai")["llm_model"], "gpt-4o-mini")
        self.assertEqual(default_settings("openai")["llm_model_fast"], "gpt-4o-mini")
        initialize_database(self.database_path, environment={"OPENAI_API_KEY": "secret"})
        with write_transaction(self.database_path) as connection:
            connection.execute("DELETE FROM settings WHERE key = 'llm_model_fast'")
        initialize_database(self.database_path, environment={})
        with read_connection(self.database_path) as connection:
            settings = dict(connection.execute("SELECT key, value FROM settings").fetchall())
        self.assertEqual(settings, default_settings("openai"))
        self.assertNotIn("secret", settings.values())

    def test_default_path_is_anchored_to_repository(self) -> None:
        self.assertEqual(DATABASE_PATH, REPOSITORY_ROOT / "data" / "app.db")

    def test_helpers_do_not_create_database(self) -> None:
        self.database_path.parent.mkdir(parents=True)
        with self.assertRaises(sqlite3.OperationalError):
            with read_connection(self.database_path):
                self.fail("A missing database must not open")
        with self.assertRaises(sqlite3.OperationalError):
            with write_transaction(self.database_path):
                self.fail("A missing database must not open")
        self.assertFalse(self.database_path.exists())


class DatabaseTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "app.db"
        initialize_database(self.database_path, environment={})

    def test_commit_and_read_rows_by_name(self) -> None:
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO conversations (id, title) VALUES (?, ?)", ("chat_1", "Research"))
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT title FROM conversations").fetchone()["title"], "Research")

    def test_failed_write_rolls_back_all_statements(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            with write_transaction(self.database_path) as connection:
                connection.execute("INSERT INTO conversations (id) VALUES ('chat_1')")
                connection.execute("INSERT INTO messages (id, conversation_id, role, content) VALUES ('message_1', 'missing', 'user', 'hello')")
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM conversations").fetchone()[0], 0)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_failed_transaction_closes_connection(self) -> None:
        with self.assertRaisesRegex(ValueError, "failure"):
            with write_transaction(self.database_path) as connection:
                raise ValueError("failure")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_write_transactions_are_serialized(self) -> None:
        entered = threading.Event()
        started = threading.Event()
        failures = []

        def second_writer() -> None:
            started.set()
            try:
                with write_transaction(self.database_path) as connection:
                    entered.set()
                    connection.execute("INSERT INTO conversations (id) VALUES ('second')")
            except Exception as error:
                failures.append(error)

        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO conversations (id) VALUES ('first')")
            worker = threading.Thread(target=second_writer)
            worker.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(entered.wait(0.1))
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(entered.is_set())
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM conversations").fetchone()[0], 2)

    def test_read_connection_rejects_writes_and_closes(self) -> None:
        with read_connection(self.database_path) as connection:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("DELETE FROM settings")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()