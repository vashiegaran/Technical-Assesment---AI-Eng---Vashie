import json
from typing import Any

from pydantic import BaseModel, Field

from api.agents.context import emit, request_context_from_config
from api.agents.limits import CONTEXT_BUDGET_SIMPLE, PATH_MAX_HOPS, RRF_K, RRF_W_GRAPH, RRF_W_TEXT
from api.agents.mocks import mock_simple_summarize
from api.agents.prompts import SIMPLE_SUMMARIZE_SYSTEM, build_system
from api.agents.types import Claim, SummarizeClaim
from api.tools import run_tool
from api.tools.ranking import count_good_sources, order_for_context, select_evidence
from api.tools.types import (
    CommunitySearchResult,
    GraphSearchResult,
    HybridSearchResult,
    PathSearchResult,
    Source,
    TimelineSearchResult,
)


class _SummarizeResponse(BaseModel):
    reasoning: str = ""
    claims: list[SummarizeClaim] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


_ENTITY_TYPE_RELATIONS = frozenset({"COMPANY", "PERSON", "PRODUCT", "TECHNOLOGY", "ORGANIZATION",
                                    "LOCATION", "EVENT", "POLICY"})


def simple_retrieve_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    question = state["standalone_question"]
    entities = state.get("entities", [])
    dates = {key: state[key] for key in ("date_from", "date_to") if state.get(key)}
    kind = state.get("simple_kind") or "global"
    text_sources: list[Source] = []
    graph_sources: list[Source] = []
    community_sources: list[Source] = []
    paths = []
    gaps = []
    graph_edges = []

    def call(tool: str, args: dict[str, Any]):
        result, log = run_tool(context.tool_ctx, tool, args)
        context.tool_calls.append(log)
        if result.error:
            gaps.append(f"Tool {tool} failed: {result.error}")
            return result
        context.evidence.add_many(_result_sources(result))
        return result

    first = entities[0] if entities else None
    second = entities[1] if len(entities) > 1 else None
    if kind == "entity" and first:
        graph = call("graph_search", {"entity": first, "query": question, **dates})
        if isinstance(graph, GraphSearchResult):
            graph_sources.extend(graph.evidence)
            graph_edges.extend(graph.edges)
        text = call("hybrid_search", {"query": question, "entities": [first], "limit": 10, **dates})
        if isinstance(text, HybridSearchResult):
            text_sources.extend(text.items)
    elif kind == "relation" and first and second:
        path = call("path_search", {"source": first, "target": second, "max_hops": 2, **dates})
        if isinstance(path, PathSearchResult):
            paths.extend(path.paths)
            graph_sources.extend(path.evidence)
        graph = call("graph_search", {"entity": first, **dates})
        if isinstance(graph, GraphSearchResult):
            graph_sources.extend(graph.evidence)
            graph_edges.extend(graph.edges)
        text = call("hybrid_search", {"query": question, "entities": [first, second], "limit": 10, **dates})
        if isinstance(text, HybridSearchResult):
            text_sources.extend(text.items)
    elif kind == "path" and first and second:
        path = call("path_search", {"source": first, "target": second, "max_hops": PATH_MAX_HOPS, **dates})
        if isinstance(path, PathSearchResult):
            paths.extend(path.paths)
            graph_sources.extend(path.evidence)
        text = call("hybrid_search", {"query": question, "entities": [first, second], "limit": 10, **dates})
        if isinstance(text, HybridSearchResult):
            text_sources.extend(text.items)
    else:
        community = call("community_search", {"query": question})
        if isinstance(community, CommunitySearchResult):
            community_sources.extend(source for source in community.items if source.type == "community")
            text_sources.extend(source for source in community.items if source.type == "archive")
        text = call("hybrid_search", {"query": question, "limit": 10, **dates})
        if isinstance(text, HybridSearchResult):
            text_sources.extend(text.items)

    fused = _fuse_sources(text_sources, graph_sources, community_sources)
    pinned_keys = [chunk_id for edge in paths[0].edges for chunk_id in edge.chunk_ids] if paths else []
    selected = select_evidence(context.tool_ctx, question, fused, pinned_keys=pinned_keys,
                               k=_setting_int(context.tool_ctx.settings, "top_k", 8),
                               token_budget=CONTEXT_BUDGET_SIMPLE)
    selected = order_for_context(selected)
    evidence_handles = [context.evidence.add(source) for source in selected]
    escalated = bool(
        not state.get("escalated") and kind != "global"
        and (count_good_sources(selected) == 0 or state.get("unlinked_entities"))
    )
    result = {
        "context": selected,
        "simple_paths": paths,
        "sources": selected,
        "gaps": list(dict.fromkeys(gaps)),
        "simple_evidence_handles": evidence_handles,
        "simple_graph_edges": graph_edges,
        "escalated": escalated,
        "route": "complex" if escalated else state.get("route", "simple"),
    }
    if escalated:
        emit(context, "progress", {"node": "simple_retrieve", "status": "completed",
                                    "detail": "Not enough evidence, switching to deep research"})
        emit(context, "meta", {"route": "complex", "escalated": True})
    emit(context, "subgraph", _simple_subgraph(paths, graph_edges))
    return result


def simple_summarize_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    sources = state.get("context", [])
    payload_sources = []
    for source in sources:
        handle = context.evidence.handle_of(source.key)
        if handle:
            payload_sources.append({"id": handle, "date": source.published_at, "title": source.title,
                                    "text": source.text})
    payload = {"question": state["standalone_question"], "sources": payload_sources}
    try:
        if getattr(context.client, "is_mock", False):
            output = mock_simple_summarize(state["standalone_question"], payload_sources, state.get("entities", []))
        else:
            output = context.client.json(
                role="fast", system=build_system(SIMPLE_SUMMARIZE_SYSTEM),
                user=json.dumps(payload, ensure_ascii=False), schema=_SummarizeResponse,
                node="agent_simple_summarize",
            )
        if not isinstance(output, _SummarizeResponse):
            if hasattr(output, "model_dump"):
                output = output.model_dump()
            output = _SummarizeResponse.model_validate(output)
    except Exception:
        output = _fallback_summary(payload_sources, state.get("entities", []))

    claims = []
    for index, item in enumerate(output.claims, start=1):
        keys = context.evidence.keys_for(item.handles)
        if keys:
            claims.append(Claim(id=f"s{index}", text=item.text, claim_type="fact", task_id="s1",
                                found_by="document", source_keys=keys))
    for edge in state.get("simple_graph_edges", []):
        if edge.chunk_ids:
            claims.append(Claim(
                id=f"s{len(claims) + 1}",
                text=edge.description or f"{edge.source_name} {edge.type.lower().replace('_', ' ')} {edge.target_name}",
                claim_type="relationship", task_id="s1", found_by="graph", source_keys=edge.chunk_ids,
                date=edge.occurred_at, edge={"source": edge.source_name, "type": edge.type, "target": edge.target_name},
            ))
    return {"claims": claims, "gaps": list(dict.fromkeys(state.get("gaps", []) + output.gaps))}


def _result_sources(result) -> list[Source]:
    if isinstance(result, (HybridSearchResult, CommunitySearchResult, TimelineSearchResult)):
        return result.items
    if isinstance(result, (GraphSearchResult, PathSearchResult)):
        return result.evidence
    return []


def _fuse_sources(text_sources, graph_sources, community_sources):
    source_by_key = {}
    fused_scores = {}
    for weight, sources in ((RRF_W_TEXT, text_sources), (RRF_W_GRAPH, graph_sources)):
        for rank, source in enumerate(sources, start=1):
            source_by_key.setdefault(source.key, source)
            fused_scores[source.key] = fused_scores.get(source.key, 0.0) + weight / (RRF_K + rank)
    ordered = [source.model_copy(update={"scores": {**source.scores, "rrf": fused_scores[key]}})
               for key, source in source_by_key.items()]
    ordered.sort(key=lambda source: (-source.scores["rrf"], source.key))
    communities = list({source.key: source for source in community_sources}.values())
    return communities + ordered


def _setting_int(settings, key, default):
    try:
        return max(1, int(settings.get(key, default)))
    except (TypeError, ValueError):
        return default


def _fallback_summary(sources: list[dict], entities: list[str]) -> _SummarizeResponse:
    claims = []
    for source in sources:
        sentences = source.get("text", "").split(".")
        sentence = next((item.strip() for item in sentences if any(name.casefold() in item.casefold()
                                                                      for name in entities)), "")
        if sentence:
            claims.append(SummarizeClaim(text=sentence + ".", handles=[source["id"]]))
    return _SummarizeResponse(claims=claims)


def _simple_subgraph(paths, edges):
    nodes = []
    links = []
    if paths:
        for node in paths[0].nodes:
            nodes.append({"id": node.id, "name": node.name, "type": node.type})
        for edge in paths[0].edges:
            if edge.type.upper() in _ENTITY_TYPE_RELATIONS:
                continue
            links.append({"source": edge.source_id, "target": edge.target_id, "source_name": edge.source_name,
                          "target_name": edge.target_name, "type": edge.type, "confidence": edge.confidence,
                          "on_path": True, "undated": edge.undated})
    else:
        seen = set()
        for edge in edges:
            if edge.type.upper() in _ENTITY_TYPE_RELATIONS:
                continue
            for entity_id, name in ((edge.source_id, edge.source_name), (edge.target_id, edge.target_name)):
                if entity_id not in seen:
                    seen.add(entity_id)
                    nodes.append({"id": entity_id, "name": name})
            links.append({"source": edge.source_id, "target": edge.target_id, "source_name": edge.source_name,
                          "target_name": edge.target_name, "type": edge.type, "confidence": edge.confidence,
                          "on_path": False, "undated": edge.undated})
    return {"nodes": nodes, "edges": links}