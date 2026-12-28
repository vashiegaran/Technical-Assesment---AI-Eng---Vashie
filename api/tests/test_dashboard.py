from pathlib import Path
import tempfile
import unittest

from api.dashboard import get_graph, get_health, list_documents
from api.db import initialize_database, write_transaction
from api.graph.store import rebuild_graph


class DashboardServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "app.db"
        initialize_database(self.database_path, environment={})
        with write_transaction(self.database_path) as connection:
            connection.executemany(
                "INSERT INTO articles (id, title, media_type, file_path, status) VALUES (?, ?, 'text/plain', ?, ?)",
                [("article-a", "First report", "a.txt", "pending"), ("article-b", "Second report", "b.txt", "failed")],
            )

    def test_health_and_filtered_documents_reflect_database(self) -> None:
        health = get_health(database_path=self.database_path)
        self.assertEqual(health["counts"]["articles"], 2)
        self.assertEqual(health["queue"]["pending"], 1)
        self.assertEqual(health["queue"]["failed"], 1)
        self.assertEqual(health["queue"]["processing"], 0)
        documents = list_documents(database_path=self.database_path, status="failed")
        self.assertEqual(documents["total"], 1)
        self.assertEqual(documents["items"][0]["id"], "article-b")
        self.assertNotIn("file_path", documents["items"][0])

    def test_pagination_validation_and_distinct_evidence_counts(self) -> None:
        with write_transaction(self.database_path) as connection:
            connection.executemany(
                "INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, 'article-a', ?, 'evidence', 1)",
                [("chunk-1", 0), ("chunk-2", 1)],
            )
            connection.execute(
                "INSERT INTO entities (id, name, normalized_name, type) VALUES ('entity', 'AMD', 'amd', 'COMPANY')"
            )
            connection.executemany(
                "INSERT INTO chunk_entities (chunk_id, entity_id) VALUES (?, 'entity')", [("chunk-1",), ("chunk-2",)]
            )
        first_page = list_documents(database_path=self.database_path, status="pending", limit=1, offset=0)
        self.assertEqual(first_page["total"], 1)
        self.assertEqual(first_page["items"][0]["chunk_count"], 2)
        self.assertEqual(first_page["items"][0]["entity_count"], 1)
        self.assertEqual(list_documents(database_path=self.database_path, limit=1, offset=2)["items"], [])
        for kwargs in ({"status": "unknown"}, {"limit": 0}, {"limit": True}, {"offset": -1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                list_documents(database_path=self.database_path, **kwargs)

    def test_graph_includes_stored_entity_description(self) -> None:
        with write_transaction(self.database_path) as connection:
            connection.execute(
                "INSERT INTO entities (id, name, normalized_name, type, description) VALUES (?, ?, ?, ?, ?)",
                ("entity", "AMD", "amd", "COMPANY", "A semiconductor company."),
            )
        graph = get_graph(database_path=self.database_path)
        self.assertEqual(graph["nodes"][0]["description"], "A semiconductor company.")
        self.assertIsNone(graph["algorithm"])
        rebuild_graph(self.database_path)
        self.assertEqual(get_graph(database_path=self.database_path)["algorithm"], "leiden")

    def test_representative_entities_use_frequency_pagerank_and_id(self) -> None:
        with write_transaction(self.database_path) as connection:
            connection.executemany("INSERT INTO communities (id, title) VALUES (?, ?)", [(1, 'Group'), (2, 'Empty')])
            connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type, pagerank, community_id, wikidata_id) "
                "VALUES (?, ?, ?, 'COMPANY', ?, 1, ?)",
                [('a', 'Alpha', 'alpha', 0.3, 'Q1'), ('b', 'Beta', 'beta', 0.9, 'Q2'),
                 ('c', 'Gamma', 'gamma', 0.9, 'Q3')],
            )
            connection.executemany(
                "INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, 'article-a', ?, 'text', 1)",
                [('one', 0), ('two', 1), ('three', 2)],
            )
            connection.executemany(
                "INSERT INTO chunk_entities (chunk_id, entity_id) VALUES (?, ?)",
                [('one', 'a'), ('two', 'a'), ('one', 'b'), ('two', 'b'), ('one', 'c'), ('two', 'c')],
            )
        documents = {item['id']: item for item in list_documents(database_path=self.database_path)['items']}
        self.assertEqual(documents['article-a']['main_entity']['id'], 'b')
        self.assertEqual(documents['article-a']['main_entity']['wikidata_id'], 'Q2')
        self.assertIsNone(documents['article-b']['main_entity'])
        graph = get_graph(database_path=self.database_path, limit=1)
        self.assertEqual(graph['communities'][0]['main_entity']['id'], 'b')
        self.assertIsNone(graph['communities'][1]['main_entity'])
        with write_transaction(self.database_path) as connection:
            connection.execute("UPDATE entities SET image_url = 'https://example.test/b.jpg' WHERE id = 'b'")
            connection.execute("INSERT INTO chunk_entities (chunk_id, entity_id) VALUES ('three', 'a')")
        self.assertEqual(get_graph(database_path=self.database_path)['communities'][0]['main_entity']['image_url'], 'https://example.test/b.jpg')
        documents = {item['id']: item for item in list_documents(database_path=self.database_path)['items']}
        self.assertEqual(documents['article-a']['main_entity']['id'], 'a')