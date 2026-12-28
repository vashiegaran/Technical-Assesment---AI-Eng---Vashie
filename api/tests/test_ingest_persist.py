from pathlib import Path
import sqlite3
import tempfile
import unittest

from api.ingest.chunk import TextChunk
from api.ingest.entities import EntityConflictError
from api.ingest.graph_extract import ChunkExtraction, ExtractedEntity, ExtractedEvent, ExtractedRelationship
from api.ingest.persist import persist_graph


class PersistGraphTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.connection = sqlite3.connect(Path(self.temporary.name) / "test.db")
        self.addCleanup(self.connection.close)
        schema = Path(__file__).resolve().parents[1] / "schema.sql"
        self.connection.executescript(schema.read_text(encoding="utf-8"))
        self.connection.executemany(
            "INSERT INTO articles (id, title, media_type, file_path) VALUES (?, ?, 'text/plain', 'test')",
            [("article-1", "First"), ("article-2", "Second")],
        )
        self.connection.executemany(
            "INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, ?, ?, ?, ?)",
            [("chunk-1", "article-1", 0, "First text", 2),
             ("chunk-2", "article-1", 1, "Second text", 2),
             ("chunk-3", "article-2", 0, "Third text", 2)],
        )
        self.connection.commit()
        self.chunks = {
            "chunk-1": TextChunk(0, "First text", 2),
            "chunk-2": TextChunk(1, "Second text", 2),
            "chunk-3": TextChunk(0, "Third text", 2),
        }

    def extraction(self, *, name="AMD", entity_type="COMPANY", events=(), relationships=()):
        return ChunkExtraction(
            entities=[ExtractedEntity(name=name, type=entity_type, description="Chip company", importance=80),
                      ExtractedEntity(name="Intel", type="COMPANY", description="Company", importance=80)],
            events=list(events), relationships=list(relationships),
        )

    def event(self, date_text, what="AMD announced a deal", who=None):
        return ExtractedEvent(date_text=date_text, what=what, who=who or ["AMD"], importance=75)

    def persist(self, article_id, chunk_id, extraction, published_at=None):
        return persist_graph(self.connection, article_id, [(chunk_id, self.chunks[chunk_id], extraction)], published_at)

    def test_provenance_aliases_confidence_and_self_loops(self):
        with self.connection:
            self.connection.execute(
                "INSERT INTO entities (id, name, normalized_name, type, aliases) VALUES ('amd', 'Advanced Micro Devices', 'advanced micro devices', 'COMPANY', '[\"AMD\"]')"
            )
            relation = ExtractedRelationship(source="AMD", target="Intel", type="PARTNERS_WITH", description="Evidence", confidence=0.73, date_text="yesterday")
            loop = relation.model_copy(update={"target": "AMD"})
            result = self.persist("article-1", "chunk-1", self.extraction(relationships=[relation, loop]), "2024-06-10")
        self.assertEqual(result, {"chunk_entities": 2, "relationships": 1, "events": 0, "event_sources": 0})
        self.assertEqual(self.connection.execute("SELECT source_id, confidence, occurred_at, chunk_id FROM relationships").fetchone(), ("amd", 0.73, "2024-06-09", "chunk-1"))
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM chunk_entities WHERE chunk_id = 'chunk-1'").fetchone()[0], 2)

    def test_type_conflict_reuses_existing_entity_and_type(self):
        with self.connection:
            self.connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('amd', 'AMD', 'amd', 'COMPANY')")
        with self.connection:
            self.connection.execute("BEGIN")
            self.persist("article-1", "chunk-1", self.extraction(entity_type="PERSON"))
        self.assertEqual(self.connection.execute("SELECT id, type FROM entities WHERE normalized_name = 'amd'").fetchone(), ("amd", "COMPANY"))
        self.assertEqual(self.connection.execute("SELECT entity_id FROM chunk_entities WHERE chunk_id = 'chunk-1' AND entity_id = 'amd'").fetchone(), ("amd",))

    def test_event_counts_and_conservative_merging(self):
        with self.connection:
            self.connection.execute("BEGIN")
            first = self.extraction(events=[self.event("2024-05-01")])
            self.persist("article-1", "chunk-1", first)
            self.persist("article-1", "chunk-2", self.extraction(events=[self.event("May 1, 2024", " amd   ANNOUNCED a deal ")]))
            self.persist("article-2", "chunk-3", first)
        self.assertEqual(self.connection.execute("SELECT date, precision, source_count, article_count FROM events").fetchall(), [("2024-05-01", "day", 3, 2)])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM event_sources").fetchone()[0], 3)
        with self.connection:
            self.connection.execute("BEGIN")
            self.persist("article-1", "chunk-1", self.extraction(events=[self.event("2024-05-01", who=["Intel"]), self.event("2024-05", "AMD announced a deal")]))
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)

    def test_undated_relative_and_invalid_dates(self):
        events = [self.event(""), self.event("not a date"), self.event("yesterday"), self.event("last month"), self.event("2024")]
        with self.connection:
            self.connection.execute("BEGIN")
            self.persist("article-1", "chunk-1", self.extraction(events=events))
            self.persist("article-1", "chunk-2", self.extraction(events=events), "2024-06-10")
        self.assertEqual(self.connection.execute("SELECT date, precision FROM events ORDER BY date").fetchall(), [("2024", "year"), ("2024-05", "month"), ("2024-06-09", "day")])
        self.assertEqual(self.connection.execute("SELECT source_count, article_count FROM events WHERE date = '2024'").fetchone(), (2, 1))

    def test_relative_dates_never_merge_with_other_reports(self):
        with self.connection:
            self.connection.execute("BEGIN")
            self.persist("article-1", "chunk-1", self.extraction(events=[self.event("yesterday")]), "2024-06-10")
            self.persist("article-1", "chunk-2", self.extraction(events=[self.event("2024-06-09")]))
            self.persist("article-2", "chunk-3", self.extraction(events=[self.event("yesterday")]), "2024-06-10")
        self.assertEqual(self.connection.execute("SELECT source_count, article_count FROM events ORDER BY id").fetchall(), [(1, 1), (1, 1), (1, 1)])

    def test_repeated_explicit_source_and_unresolved_participants(self):
        with self.connection:
            self.connection.execute("BEGIN")
            extraction = self.extraction(events=[self.event("2024-05-01"), self.event("2024-05-01", who=["AMD", "Unknown"])])
            self.persist("article-1", "chunk-1", extraction)
            result = self.persist("article-1", "chunk-1", extraction)
        self.assertEqual(result["event_sources"], 0)
        self.assertEqual(result["events"], 0)
        self.assertEqual(self.connection.execute("SELECT source_count, article_count FROM events").fetchall(), [(1, 1)])

    def test_ambiguous_match_after_earlier_chunk_writes_rolls_back(self):
        with self.connection:
            self.connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type, aliases) VALUES (?, ?, ?, 'COMPANY', '[\"Conflict\"]')",
                [("first", "First", "first"), ("second", "Second", "second")],
            )
        conflicting = self.extraction(name="Conflict")
        with self.assertRaises(EntityConflictError):
            with self.connection:
                self.connection.execute("BEGIN")
                persist_graph(self.connection, "article-1", [
                    ("chunk-1", self.chunks["chunk-1"], self.extraction()),
                    ("chunk-2", self.chunks["chunk-2"], conflicting),
                ])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 2)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM chunk_entities").fetchone()[0], 0)

    def test_requires_existing_transaction(self):
        with self.assertRaisesRegex(ValueError, "caller-owned transaction"):
            self.persist("article-1", "chunk-1", self.extraction())

    def test_chunk_ownership_and_content_checked_before_writes(self):
        with self.connection:
            self.connection.execute("BEGIN")
            for article_id, chunk_id, chunk in [("article-1", "chunk-3", self.chunks["chunk-3"]), ("article-1", "chunk-1", TextChunk(0, "wrong", 2))]:
                with self.subTest(chunk_id=chunk_id), self.assertRaises(ValueError):
                    persist_graph(self.connection, article_id, [(chunk_id, chunk, self.extraction())])
            self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 0)

    def test_ambiguous_aliases_fail_closed(self):
        with self.connection:
            self.connection.executemany("INSERT INTO entities (id, name, normalized_name, type, aliases) VALUES (?, ?, ?, 'COMPANY', '[\"AMD\"]')", [("one", "First", "first"), ("two", "Second", "second")])
        with self.assertRaises(EntityConflictError):
            with self.connection:
                self.connection.execute("BEGIN")
                self.persist("article-1", "chunk-1", self.extraction())


if __name__ == "__main__":
    unittest.main()