"""Rebuild SQLite graph metrics without external services.

The caller must not already hold api.db.write_transaction's process-wide lock.
"""

from pathlib import Path

import igraph as ig
import leidenalg
import networkx as nx

from api.db import write_transaction


def _pagerank(graph: nx.DiGraph) -> dict[str, float]:
    if not graph:
        return {}

    count = len(graph)
    rank = dict.fromkeys(graph, 1.0 / count)
    outgoing = dict(graph.out_degree(weight="weight"))
    for _ in range(1000):
        dangling = sum(rank[node] for node in graph if outgoing[node] == 0)
        base = (1.0 - 0.85 + 0.85 * dangling) / count
        updated = dict.fromkeys(graph, base)
        for source, target, weight in graph.edges(data="weight"):
            updated[target] += 0.85 * rank[source] * weight / outgoing[source]
        if sum(abs(updated[node] - rank[node]) for node in graph) < count * 1e-12:
            return updated
        rank = updated
    raise nx.PowerIterationFailedConvergence(1000)


def rebuild_graph(database_path: Path) -> dict[str, int]:
    """Replace graph metrics and communities for an existing SQLite database.

    Counts are entities, directed edges, relationship evidence rows, and communities.
    Community IDs are assigned by descending size, then sorted member IDs. Titles
    contain up to three highest-ranked entity names; summaries are left NULL.
    """
    with write_transaction(database_path) as connection:
        graph = nx.DiGraph()
        rows = connection.execute("SELECT id, name FROM entities ORDER BY id").fetchall()
        graph.add_nodes_from((row["id"], {"name": row["name"]}) for row in rows)
        evidence = connection.execute(
            "SELECT source_id, target_id, COUNT(*) AS weight FROM relationships "
            "GROUP BY source_id, target_id ORDER BY source_id, target_id"
        ).fetchall()
        graph.add_weighted_edges_from(
            (row["source_id"], row["target_id"], row["weight"]) for row in evidence
        )

        ranks = _pagerank(graph)
        undirected = nx.Graph()
        undirected.add_nodes_from(graph.nodes)
        for source, target, weight in graph.edges(data="weight"):
            if undirected.has_edge(source, target):
                undirected[source][target]["weight"] += weight
            else:
                undirected.add_edge(source, target, weight=weight)
        if not graph:
            communities = []
        elif not undirected.edges:
            communities = [{node} for node in graph]
        else:
            leiden_graph = ig.Graph.from_networkx(undirected)
            partition = leidenalg.find_partition(
                leiden_graph, leidenalg.ModularityVertexPartition, weights="weight", seed=42
            )
            names = leiden_graph.vs["_nx_name"]
            communities = [{names[index] for index in members} for members in partition]
        communities.sort(key=lambda members: (-len(members), tuple(sorted(members))))

        connection.execute("UPDATE entities SET community_id = NULL")
        connection.execute("DELETE FROM communities")
        for community_id, members in enumerate(communities, start=1):
            top = sorted(members, key=lambda node: (-ranks[node], node))[:3]
            title = " / ".join(graph.nodes[node]["name"] for node in top)
            connection.execute(
                "INSERT INTO communities (id, title, size) VALUES (?, ?, ?)",
                (community_id, title, len(members)),
            )
            connection.executemany(
                "UPDATE entities SET pagerank = ?, community_id = ? WHERE id = ?",
                ((ranks[node], community_id, node) for node in sorted(members)),
            )

        connection.execute(
            "INSERT INTO settings (key, value) VALUES ('community_algorithm', 'leiden') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        return {
            "entities": len(graph),
            "edges": graph.number_of_edges(),
            "relationships": sum(row["weight"] for row in evidence),
            "communities": len(communities),
        }