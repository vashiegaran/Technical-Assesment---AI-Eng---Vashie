import json

from api.agents.context import emit, request_context_from_config
from api.agents.limits import MAX_GAP_ROUNDS, MAX_GAP_TASKS
from api.agents.mocks import mock_reviewer
from api.agents.prompts import REVIEWER_SYSTEM, build_system
from api.agents.types import ChecklistItem, Review, ReviewJudgement, Task


_RETRYABLE_PREFIXES = ("min_sources:", "entity_covered:")
_RETRYABLE_RULES = {"path_found", "evidence_per_hop", "entity_covered_any", "llm"}
_NON_RETRYABLE_RULES = {"has_event", "has_date", "has_who", "period_covered"}


def reviewer_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    plan = state.get("plan", [])
    claims = state.get("claims", [])
    challenges = state.get("challenges", [])
    checklist_items = state.get("merged_checklists") or [item for finding in state.get("findings", [])
                                                          for item in finding.checklist]
    tasks_by_id = {task.id: task for task in plan}
    unmet_items = [(tasks_by_id.get(_task_id(item.id)), item) for item in checklist_items
                   if item.required and not item.met]
    unmet = list(dict.fromkeys(f"Coverage gap: {item.text}" for _task, item in unmet_items))
    retryable = [(task, item) for task, item in unmet_items if task and _is_retryable(item.rule)]
    unsupported = {claim.id for claim in claims if not claim.source_keys}

    judgement = ReviewJudgement()
    if claims:
        claim_payload = []
        for claim in claims:
            sources = [context.evidence.by_key(key) for key in claim.source_keys]
            claim_payload.append({"id": claim.id, "text": claim.text, "claim_type": claim.claim_type,
                                  "sources": [source.text[:1500] for source in sources if source],
                                  "challenges": [challenge.model_dump() for challenge in challenges
                                                 if challenge.claim_id == claim.id]})
        gap_payload = [{"task_id": task.id, "question": task.question, "item": item.text, "rule": item.rule}
                       for task, item in retryable]
        try:
            if getattr(context.client, "is_mock", False):
                judgement = mock_reviewer(claims, challenges, unmet)
            else:
                judgement = context.client.json(
                    role="fast", system=build_system(REVIEWER_SYSTEM),
                    user=json.dumps({"claims": claim_payload, "gaps": gap_payload}, ensure_ascii=False),
                    schema=ReviewJudgement, node="agent_reviewer",
                )
                if not isinstance(judgement, ReviewJudgement):
                    judgement = ReviewJudgement.model_validate(judgement)
        except Exception:
            judgement = mock_reviewer(claims, challenges, unmet)

    flags = {item.claim_id: item.flag for item in judgement.claim_flags}
    challenge_by_claim = {item.claim_id: item for item in challenges}
    for claim in claims:
        flag = "unsupported" if claim.id in unsupported else flags.get(claim.id, "ok")
        challenge = challenge_by_claim.get(claim.id)
        if challenge and challenge.verdict in {"contradicts", "alternative_explanation", "weakens"}:
            if flag == "ok":
                flag = "hedge"
        claim.flag = flag

    gap_tasks = []
    can_retry = (state.get("gap_round", 0) < MAX_GAP_ROUNDS and not context.near_deadline()
                 and not context.over_budget())
    if can_retry:
        seen_tasks = set()
        for task, item in retryable:
            if len(gap_tasks) >= MAX_GAP_TASKS or task.id in seen_tasks:
                continue
            seen_tasks.add(task.id)
            if item.rule == "path_found":
                previous_hops = max((call.args.get("max_hops", 0) for finding in state.get("findings", [])
                                     if finding.task_id == task.id for call in finding.tool_calls
                                     if call.tool == "path_search"), default=2)
                if previous_hops >= 4:
                    continue
                gap_tasks.append(task.model_copy(update={
                    "id": f"g{len(gap_tasks) + 1}", "agent": "graph",
                    "hints": {**task.hints, "hops": min(previous_hops + 1, 4)},
                }))
            else:
                query = next((item.query for item in judgement.gap_queries if item.task_id == task.id),
                             f"{task.question} {item.text}")
                gap_tasks.append(task.model_copy(update={
                    "id": f"g{len(gap_tasks) + 1}", "agent": "document",
                    "kind": "causal" if task.kind == "causal" else task.kind,
                    "hints": {**task.hints, "limit": 20, "query": query},
                }))
    ready = not gap_tasks
    review = Review(ready=ready, unmet=unmet, gap_tasks=gap_tasks, claim_flags=flags)
    result = {"review": review, "claims": claims,
              "plan": list(plan) + gap_tasks if gap_tasks else list(plan),
              "gap_round": state.get("gap_round", 0) + (1 if gap_tasks else 0),
              "gaps": list(dict.fromkeys(state.get("gaps", []) + ([] if gap_tasks else unmet)))}
    emit(context, "review", {"ready": ready, "unmet": unmet,
                              "gap_tasks": [{"id": task.id, "agent": task.agent, "question": task.question}
                                            for task in gap_tasks]})
    return result


def route_after_review(state: dict):
    review = state.get("review")
    if review is None or review.ready or not review.gap_tasks:
        return "writer"
    from langgraph.types import Send

    return [Send("research", {"task": task, "round": state.get("gap_round", 1)}) for task in review.gap_tasks]


def _task_id(checklist_id: str) -> str:
    return checklist_id.split(".", 1)[0]


def _is_retryable(rule: str) -> bool:
    return rule in _RETRYABLE_RULES or rule.startswith(_RETRYABLE_PREFIXES)