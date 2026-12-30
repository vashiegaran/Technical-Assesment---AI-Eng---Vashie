from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest

from api.db import initialize_database

SPEC = importlib.util.spec_from_file_location("seed_script", Path(__file__).resolve().parents[2] / "scripts" / "seed.py")
seed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seed)


class SeedTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        (self.data / "uploads").mkdir(parents=True)
        (self.data / "qdrant").mkdir()
        (self.data / "qdrant" / "meta.json").write_text("{}")
        (self.data / "qdrant" / ".lock").write_text("")
        (self.data / "uploads" / "a.html").write_text("<html><body>Article</body></html>")
        initialize_database(self.data / "app.db")
        with closing(sqlite3.connect(self.data / "app.db")) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(
                "INSERT INTO articles (id, title, media_type, file_path, content_hash, status, upload_owned) "
                "VALUES ('a', 'Article', 'text/html', ?, ?, 'completed', 1)",
                (str(self.data / "uploads" / "a.html"), "0" * 64))
            connection.execute("INSERT INTO conversations (id) VALUES ('c')")
            connection.execute("INSERT INTO messages (id, conversation_id, role, content) VALUES ('m', 'c', 'user', 'hi')")
            connection.commit()

    def count(self, database: Path, table: str) -> int:
        with closing(sqlite3.connect(database)) as connection:
            return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_export_strips_machine_state_and_restore_rewrites_paths(self) -> None:
        manifest = seed.export_seed(self.data, self.root / "seed")
        self.assertEqual((manifest["counts"]["articles"], manifest["uploads"]), (1, 1))
        exported = self.root / "seed" / "app.db"
        self.assertEqual([self.count(exported, table) for table in ("conversations", "messages", "settings")], [0, 0, 0])
        self.assertFalse((self.root / "seed" / "qdrant" / ".lock").exists())
        with closing(sqlite3.connect(exported)) as connection:
            self.assertEqual(connection.execute("SELECT file_path FROM articles").fetchone()[0], "uploads/a.html")

        target = self.root / "fresh"
        seed.restore_seed(self.root / "seed", target)
        with closing(sqlite3.connect(target / "app.db")) as connection:
            path = Path(connection.execute("SELECT file_path FROM articles").fetchone()[0])
        self.assertEqual(path, (target / "uploads" / "a.html").resolve())
        self.assertTrue(path.is_file())
        self.assertTrue((target / "qdrant" / "meta.json").is_file())
        initialize_database(target / "app.db")
        self.assertEqual(self.count(target / "app.db", "settings"), 7)

    def test_restore_refuses_existing_data(self) -> None:
        seed.export_seed(self.data, self.root / "seed")
        with self.assertRaises(seed.SeedError):
            seed.restore_seed(self.root / "seed", self.data)

    def test_export_refuses_unfinished_articles(self) -> None:
        with closing(sqlite3.connect(self.data / "app.db")) as connection:
            connection.execute("UPDATE articles SET status = 'failed'")
            connection.commit()
        with self.assertRaises(seed.SeedError):
            seed.export_seed(self.data, self.root / "seed")
        self.assertFalse((self.root / "seed").exists())


if __name__ == "__main__":
    unittest.main()
