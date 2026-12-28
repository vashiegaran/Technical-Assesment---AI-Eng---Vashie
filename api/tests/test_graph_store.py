from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from api.db import initialize_database, read_connection, write_transaction
from api.graph.store import rebuild_graph


class GraphRebuildTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "app.db"
        initialize_database(self.database_path, environment={})

    def add_entities(self, *ids: str) -> None:
        with write_transaction(self.database_path) as connection:
            connection.executemany(
                "INSERT INTO entities (id, name, normalized_name, type) VALUES (?, ?, ?, 'COMPANY')",
                ((entity_id, entity_id.upper(), entity_id) for entity_id in ids),
            )

    def add_relationships(self, *edges: tuple[str, str, str]) -> None:
        with write_transaction(self.database_path) as connection:
            connection.executemany(
                "INSERT INTO relationships (id, source_id, target_id, type, confidence, source) "
                "VALUES (?, ?, ?, 'RELATED_TO', 0.5, 'wikidata')",
                edges,
            )

    def snapshot(self) -> tuple[list[tuple], list[tuple]]:
        with read_connection(self.database_path) as connection:
            entities = [tuple(row) for row in connection.execute(
                "SELECT id, pagerank, community_id FROM entities ORDER BY id"
            )]
            communities = [tuple(row) for row in connection.execute(
                "SELECT id, title, summary, size FROM communities ORDER BY id"
            )]
        return entities, communities

    def test_empty_graph_removes_old_communities(self) -> None:
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO communities (id, title, size) VALUES (9, 'old', 0)")
        self.assertEqual(rebuild_graph(self.database_path), {
            "entities": 0, "edges": 0, "relationships": 0, "communities": 0,
        })
        self.assertEqual(self.snapshot(), ([], []))

    def test_edgeless_graph_has_uniform_rank_and_singletons(self) -> None:
        self.add_entities("c", "a", "b")
        self.assertEqual(rebuild_graph(self.database_path), {
            "entities": 3, "edges": 0, "relationships": 0, "communities": 3,
        })
        entities, communities = self.snapshot()
        for index, (_, rank, community_id) in enumerate(entities, start=1):
            self.assertAlmostEqual(rank, 1 / 3)
            self.assertEqual(community_id, index)
        self.assertEqual(communities, [(1, "A", None, 1), (2, "B", None, 1), (3, "C", None, 1)])

    def test_weighted_directed_edges_and_disconnected_communities_are_deterministic(self) -> None:
        self.add_entities("d", "c", "b", "a", "isolated")
        self.add_relationships(
            ("1", "a", "b"), ("2", "a", "b"), ("3", "a", "c"),
            ("4", "b", "a"), ("5", "c", "a"), ("6", "c", "d"),
            ("7", "d", "c"),
        )
        counts = rebuild_graph(self.database_path)
        self.assertEqual(counts, {"entities": 5, "edges": 6, "relationships": 7, "communities": 3})
        first = self.snapshot()
        ranks = {entity_id: rank for entity_id, rank, _ in first[0]}
        self.assertAlmostEqual(sum(ranks.values()), 1.0)
        base = 0.15 / 5 + 0.85 * ranks["isolated"] / 5
        self.assertAlmostEqual(ranks["b"], base + 0.85 * ranks["a"] * 2 / 3)
        self.assertAlmostEqual(ranks["d"], base + 0.85 * ranks["c"] / 2)
        self.assertEqual([row[3] for row in first[1]], [2, 2, 1])
        self.assertEqual({entity_id: community for entity_id, _, community in first[0]}, {
            "a": 1, "b": 1, "c": 2, "d": 2, "isolated": 3,
        })
        self.assertEqual(rebuild_graph(self.database_path), counts)
        self.assertEqual(self.snapshot(), first)

    def test_reciprocal_weights_are_summed_for_leiden(self) -> None:
        self.add_entities("a", "b")
        self.add_relationships(("1", "a", "b"), ("2", "a", "b"), ("3", "b", "a"))
        from api.graph.store import leidenalg
        original = leidenalg.find_partition
        weights = []

        def capture(graph, partition_type, **kwargs):
            weights.append((graph.es["weight"], kwargs["weights"], kwargs["seed"]))
            return original(graph, partition_type, **kwargs)

        with patch("api.graph.store.leidenalg.find_partition", side_effect=capture):
            counts = rebuild_graph(self.database_path)
        self.assertEqual(weights, [([3], "weight", 42)])
        self.assertEqual(counts["edges"], 2)
        self.assertEqual(counts["relationships"], 3)

    def test_concurrent_writer_waits_until_rebuild_commits(self) -> None:
        self.add_entities("a", "b")
        self.add_relationships(("1", "a", "b"))
        rebuild_graph(self.database_path)
        before = self.snapshot()
        computing = threading.Event()
        release = threading.Event()
        writer_started = threading.Event()
        writer_finished = threading.Event()

        def pause(graph):
            computing.set()
            if not release.wait(5):
                raise TimeoutError("Rebuild was not released")
            return original_pagerank(graph)

        def write():
            writer_started.set()
            self.add_entities("c")
            writer_finished.set()

        from api.graph.store import _pagerank as original_pagerank
        with ThreadPoolExecutor(max_workers=2) as executor:
            with patch("api.graph.store._pagerank", side_effect=pause):
                rebuild = executor.submit(rebuild_graph, self.database_path)
                try:
                    self.assertTrue(computing.wait(5))
                    writer = executor.submit(write)
                    self.assertTrue(writer_started.wait(5))
                    self.assertFalse(writer_finished.wait(0.1))
                    self.assertEqual(self.snapshot(), before)
                finally:
                    release.set()
                self.assertEqual(rebuild.result(timeout=5)["entities"], 2)
                writer.result(timeout=5)
        self.assertTrue(writer_finished.is_set())
        self.assertEqual(rebuild_graph(self.database_path)["entities"], 3)

    def test_rebuild_reflects_removed_edges_and_entities(self) -> None:
        self.add_entities("a", "b", "c")
        self.add_relationships(("1", "a", "b"), ("2", "b", "c"))
        rebuild_graph(self.database_path)
        with write_transaction(self.database_path) as connection:
            connection.execute("DELETE FROM entities WHERE id = 'b'")
        self.assertEqual(rebuild_graph(self.database_path), {
            "entities": 2, "edges": 0, "relationships": 0, "communities": 2,
        })
        entities, communities = self.snapshot()
        self.assertEqual([(row[0], row[2]) for row in entities], [("a", 1), ("c", 2)])
        self.assertEqual([row[3] for row in communities], [1, 1])

    def test_failed_replacement_rolls_back_all_metrics_and_communities(self) -> None:
        self.add_entities("a", "b")
        self.add_relationships(("1", "a", "b"))
        rebuild_graph(self.database_path)
        before = self.snapshot()
        with write_transaction(self.database_path) as connection:
            connection.execute("UPDATE settings SET value = 'louvain' WHERE key = 'community_algorithm'")
            connection.execute(
                "CREATE TRIGGER reject_community BEFORE INSERT ON communities "
                "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            rebuild_graph(self.database_path)
        self.assertEqual(self.snapshot(), before)
        with read_connection(self.database_path) as connection:
            self.assertEqual(connection.execute("SELECT value FROM settings WHERE key = 'community_algorithm'").fetchone()[0], 'louvain')

    def test_missing_database_is_not_created(self) -> None:
        missing = self.database_path.parent / "missing.db"
        with self.assertRaises(sqlite3.OperationalError):
            rebuild_graph(missing)
        self.assertFalse(missing.exists())