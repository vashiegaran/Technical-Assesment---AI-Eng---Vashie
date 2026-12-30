import json

from api.agents.context import emit, request_context_from_config
from api.agents.limits import SKEPTIC_MAX_CALLS, SKEPTIC_MAX_CLAIMS, SKEPTIC_QUERIES_PER_CLAIM, SKEPTIC_VIEW_BUDGET, SKEPTIC_VIEW_K
from api.agents.mocks import mock_skeptic_plan, mock_skeptic_verdicts
from api.agents.prompts import SKEPTIC_PLAN_SYSTEM, SKEPTIC_VERDICT_SYSTEM, build_system
from api.agents.types import Challenge, SkepticPlan, SkepticVerdicts
from api.tools import run_tool
from api.tools.ranking import select_evidence
from api.tools.types import GraphSearchResult, HybridSearchResult, PathSearchResult


def skeptic_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    targets = [claim for claim in state.get("claims", [])
               if claim.id in state.get("skeptic_targets", [])]
    already = {challenge.claim_id for challenge in state.get("challenges", [])}
    targets = [claim for claim in targets if claim.id not in already][:SKEPTIC_MAX_CLAIMS]
    if (not state.get("needs_skeptic") or not targets or state.get("gap_round", 0) >= 1
            or context.near_deadline() or context.over_budget()):
        emit(context, "progress", {"node": "skeptic", "status": "skipped", "detail": "No eligible claims or budget."})
        return {}

    tasks_by_id = {task.id: task for task in state.get("plan", [])}
    claims_payload = [{"id": claim.id, "text": claim.text, "claim_type": claim.claim_type,
                       "task_id": claim.task_id, "source_keys": claim.source_keys}
                      for claim in targets]
    entity_names = list(dict.fromkeys(name for task in state.get("plan", []) for name in task.entities))
    try:
        if getattr(context.client, "is_mock", False):
            plan = mock_skeptic_plan(targets, entity_names, SKEPTIC_QUERIES_PER_CLAIM)
        else:
            plan = context.client.json(
                role="fast", system=build_system(SKEPTIC_PLAN_SYSTEM,
                                                 queries_per_claim=SKEPTIC_QUERIES_PER_CLAIM),
                user=json.dumps({"claims": claims_payload, "entities": entity_names}, ensure_ascii=False),
                schema=SkepticPlan, node="agent_skeptic_plan",
            )
            if not isinstance(plan, SkepticPlan):
                plan = SkepticPlan.model_validate(plan)
    except Exception:
        plan = mock_skeptic_plan(targets, entity_names, SKEPTIC_QUERIES_PER_CLAIM)

    new_sources_by_claim = {claim.id: [] for claim in targets}
    calls_by_claim = {claim.id: 0 for claim in targets}
    total_calls = 0
    for query in plan.queries:
        if total_calls >= SKEPTIC_MAX_CALLS or context.is_cancelled() or context.near_deadline():
            break
        claim = next((item for item in targets if item.id == query.claim_id), None)
        if claim is None:
            continue
        task = tasks_by_id.get(claim.task_id)
        if task is None:
            continue
        result = _call(context, claim, task, "hybrid_search", {
            "query": query.query, "entities": task.entities[:3], "limit": 6,
        })
        total_calls += 1
        calls_by_claim[claim.id] += 1
        if isinstance(result, HybridSearchResult):
            _collect_new(context, claim, result.items, new_sources_by_claim[claim.id])

    graph_entity = plan.graph_entity
    if graph_entity and total_calls < SKEPTIC_MAX_CALLS:
        claim = next((item for item in targets if graph_entity in tasks_by_id.get(item.task_id, type("T", (), {"entities": []})()).entities), None)
        if claim:
            task = tasks_by_id[claim.task_id]
            result = _call(context, claim, task, "graph_search", {
                "entity": graph_entity, "hops": 1, "query": claim.text,
            })
            total_calls += 1
            calls_by_claim[claim.id] += 1
            if isinstance(result, GraphSearchResult):
                _collect_new(context, claim, result.evidence, new_sources_by_claim[claim.id])

    if plan.alt_path and total_calls < SKEPTIC_MAX_CALLS:
        source_name = plan.alt_path.get("source")
        target_name = plan.alt_path.get("target")
        claim = next((item for item in targets if (task := tasks_by_id.get(item.task_id))
                      and source_name in task.entities and target_name in task.entities), None)
        if claim:
            task = tasks_by_id[claim.task_id]
            result = _call(context, claim, task, "path_search", {
                "source": source_name, "target": target_name, "max_hops": 4, "k": 3,
            })
            total_calls += 1
            calls_by_claim[claim.id] += 1
            if isinstance(result, PathSearchResult):
                _collect_new(context, claim, result.evidence, new_sources_by_claim[claim.id])

    verdict_payload = []
    for claim in targets:
        task_sources = new_sources_by_claim[claim.id]
        selected = select_evidence(context.tool_ctx, claim.text, task_sources,
                                   k=SKEPTIC_VIEW_K, token_budget=SKEPTIC_VIEW_BUDGET)
        verdict_payload.append({"claim": {"id": claim.id, "text": claim.text},
                                "new_sources": [{"handle": context.evidence.handle_of(source.key),
                                                 "title": source.title, "text": source.text[:600]}
                                                for source in selected]})
    try:
        if getattr(context.client, "is_mock", False):
            source_map = {claim.id: [{"handle": context.evidence.handle_of(source.key), "text": source.text}
                                     for source in new_sources_by_claim[claim.id]] for claim in targets}
            verdicts = mock_skeptic_verdicts(targets, source_map)
        else:
            verdicts = context.client.json(
                role="fast", system=build_system(SKEPTIC_VERDICT_SYSTEM),
                user=json.dumps(verdict_payload, ensure_ascii=False), schema=SkepticVerdicts,
                node="agent_skeptic_verdict",
            )
            if not isinstance(verdicts, SkepticVerdicts):
                verdicts = SkepticVerdicts.model_validate(verdicts)
    except Exception:
        verdicts = mock_skeptic_verdicts(targets, {
            claim.id: [] for claim in targets
        })

    challenges = []
    for verdict in verdicts.challenges:
        claim = next((item for item in targets if item.id == verdict.claim_id), None)
        if claim is None:
            continue
        keys = context.evidence.keys_for(verdict.evidence_handles)
        if verdict.verdict != "none_found" and not any(key in {source.key for source in new_sources_by_claim[claim.id]}
                                                       for key in keys):
            challenge = Challenge(claim_id=claim.id, verdict="none_found", evidence_keys=[],
                                  note="No counter-evidence found in the searches run.",
                                  searches_run=calls_by_claim[claim.id])
        else:
            challenge = Challenge(claim_id=claim.id, verdict=verdict.verdict, evidence_keys=keys,
                                  note=verdict.note, searches_run=calls_by_claim[claim.id])
        challenges.append(challenge)
        emit(context, "challenge", {"claim_id": challenge.claim_id, "verdict": challenge.verdict,
                                     "note": challenge.note})
    return {"challenges": challenges}


def _call(context, claim, task, tool, args):
    args = dict(args)
    if task.date_from:
        args["date_from"] = task.date_from
    if task.date_to:
        args["date_to"] = task.date_to
    if tool not in {"hybrid_search", "graph_search", "path_search"}:
        return None
    result, log = run_tool(context.tool_ctx, tool, args)
    context.tool_calls.append(log)
    return result


def _collect_new(context, claim, sources, target):
    existing = set(claim.source_keys)
    for source in sources:
        context.evidence.add(source)
        if source.key not in existing and all(item.key != source.key for item in target):
            target.append(source)