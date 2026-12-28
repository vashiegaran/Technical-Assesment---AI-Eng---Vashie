from collections import Counter

from api.agents.context import emit, request_context_from_config
from api.db import read_connection
from api.tools.edges import aggregate_edges, fetch_edge_rows


def views_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    graph = _build_subgraph(state, context.tool_ctx.database_path)
    timeline = _build_timeline(state)
    emit(context, "subgraph", graph)
    if timeline is not None:
        emit(context, "timeline", timeline)
    return {"subgraph": graph, "timeline": timeline}


def _build_subgraph(state: dict, database_path) -> dict:
    findings = state.get("findings", [])
    paths = list(state.get("simple_paths", []))
    for finding in findings:
        paths.extend(finding.paths)
    path_edges = []
    path_node_ids = set()
    for path in paths:
        for node in path.nodes:
            path_node_ids.add(node.id)
        if paths:
            path_edges.extend(edge.model_copy(update={"on_path": True}) for edge in path.edges)
    source_keys = [source.key for source in state.get("sources", []) if source.type == "archive"]
    cited_chunk_ids = [source.chunk_id or source.key for source in state.get("sources", []) if source.type == "archive"]
    mentions = Counter()
    with read_connection(database_path) as connection:
        connection.execute("BEGIN")
        if cited_chunk_ids:
            for offset in range(0, len(cited_chunk_ids), 500):
                batch = cited_chunk_ids[offset:offset + 500]
                placeholders = ",".join("?" for _ in batch)
                for row in connection.execute(
                    f"SELECT entity_id,COUNT(*) AS mentions FROM chunk_entities WHERE chunk_id IN ({placeholders}) GROUP BY entity_id",
                    batch,
                ):
                    mentions[row["entity_id"]] += row["mentions"]
        entity_rows = connection.execute("SELECT id,name,type,community_id,pagerank FROM entities").fetchall()
        entity_by_id = {row["id"]: dict(row) for row in entity_rows}
        max_nodes = 40
        ranked = sorted(mentions, key=lambda entity_id: (-mentions[entity_id],
                                                           -entity_by_id.get(entity_id, {}).get("pagerank", 0),
                                                           entity_id))
        node_ids = set(path_node_ids)
        node_ids.update(ranked[:max(0, max_nodes - len(node_ids))])
        node_ids = set(list(node_ids)[:max_nodes])
        raw_edges = fetch_edge_rows(connection, entity_ids=node_ids)
        edges = [edge for edge in aggregate_edges(raw_edges)
             if edge.type not in {entity_by_id.get(edge.source_id, {}).get("type"),
                          entity_by_id.get(edge.target_id, {}).get("type")}]
    edge_map = {(edge.source_id, edge.target_id, edge.type): edge for edge in edges
                if edge.source_id in node_ids and edge.target_id in node_ids}
    for edge in path_edges:
        edge_map[(edge.source_id, edge.target_id, edge.type)] = edge
    nodes = [{"id": entity_id, **{key: entity_by_id[entity_id][key]
                                  for key in ("name", "type", "community_id", "pagerank")}}
             for entity_id in node_ids if entity_id in entity_by_id]
    links = [{"source": edge.source_id, "target": edge.target_id,
              "source_name": edge.source_name, "target_name": edge.target_name,
              "type": edge.type, "confidence": edge.confidence, "weight": edge.weight,
              "on_path": edge.on_path, "undated": edge.undated}
             for edge in edge_map.values()]
    return {"nodes": nodes, "edges": links}


def _build_timeline(state: dict) -> dict | None:
    findings = state.get("findings", [])
    events_by_id = {}
    counts_by_year = {}
    gaps = []
    for finding in findings:
        counts_by_year.update(finding.counts_by_year)
        gaps.extend(finding.gaps)
        for event in finding.events:
            events_by_id.setdefault(event.id, event)
    if not events_by_id:
        return None
    key_to_number = {source.key: source.n for source in state.get("sources", []) if source.n is not None}
    events = []
    for event in events_by_id.values():
        citations = sorted({key_to_number[key] for key in event.source_keys if key in key_to_number})
        events.append({"date": event.date, "precision": event.precision, "what": event.what, "who": event.who,
                       "article_count": event.article_count, "citations": citations})
    events.sort(key=lambda item: item["date"])
    return {"date_from": state.get("date_from"), "date_to": state.get("date_to"), "events": events,
            "counts_by_year": counts_by_year, "gaps": list(dict.fromkeys(gaps))}