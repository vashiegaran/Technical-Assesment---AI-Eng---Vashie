import json
import logging

from api.agents.limits import MAX_REVIEW_FOLLOWUP_ROUNDS, MAX_REVIEW_FOLLOWUP_TASKS
from api.agents.context import emit, request_context_from_config
from api.agents.mocks import mock_reviewer
from api.agents.nodes.verify import has_content_match
from api.agents.prompts import REVIEWER_SYSTEM, build_system
from api.agents.types import ChecklistItem, Review, ReviewFollowup, ReviewJudgement, Task

logger = logging.getLogger(__name__)


def _restore_mass_rejections(claims, flags: dict, context) -> dict:
    # Claims are built from these same sources, so rejecting most of them is more likely a misjudgement than missing evidence.
    flagged = [claim for claim in claims if flags.get(claim.id) == "unsupported"]
    if len(flagged) * 2 <= len(claims):
        return flags
    kept = dict(flags)
    for claim in flagged:
        sources = [source for source in (context.evidence.by_key(key) for key in claim.source_keys) if source]
        if sources and has_content_match(claim.text, sources):
            del kept[claim.id]
    logger.warning("Reviewer flagged %d of %d claims unsupported; %d restored after a source-text check.",
                   len(flagged), len(claims), len(flagged) - sum(kept.get(c.id) == "unsupported" for c in flagged))
    return kept


def _build_followup_tasks(judgement, plan, checklist_items, review_round, context):
    if (review_round >= MAX_REVIEW_FOLLOWUP_ROUNDS or context.is_cancelled()
            or context.research_near_deadline() or context.over_budget()
            or not context.budget.research_llm_available()):
        return []

    tasks_by_id = {task.id: task for task in plan}
    checklists_by_id = {item.id: item for item in checklist_items}
    followups = []
    seen = set()
    for followup in judgement.followups:
        task = tasks_by_id.get(followup.task_id)
        if task is None or followup.task_id in seen:
            continue
        seen.add(followup.task_id)

        checklist = []
        for item in task.checklist:
            merged = checklists_by_id.get(item.id)
            checklist.append(merged.model_copy(deep=True) if merged else item.model_copy(deep=True))
        followup_id = f"{task.id}.review{review_round + 1}.{len(followups) + 1}"
        reason = followup.reason.strip() or "Collect additional evidence for the review follow-up."
        checklist.append(ChecklistItem(
            id=followup_id, text=f"Follow-up evidence: {reason}", rule="llm", required=True,
        ))
        question = (f"Original task: {task.question} Follow-up request: {followup.question.strip()} "
                    f"Review issue: {reason}")
        followups.append(task.model_copy(deep=True, update={"question": question[:1000], "checklist": checklist}))
        if len(followups) >= MAX_REVIEW_FOLLOWUP_TASKS:
            break
    return followups


def _mock_followups(plan, claims, challenges, unmet_items):
    tasks_by_id = {task.id: task for task in plan}
    proposals = []
    seen = set()
    for item in unmet_items:
        task_id = item.id.split(".", 1)[0]
        task = tasks_by_id.get(task_id)
        if task is None:
            continue
        key = (task_id, item.id)
        if key in seen:
            continue
        seen.add(key)
        proposals.append(ReviewFollowup(
            task_id=task_id,
            question=f"Find additional archive evidence for this task: {task.question}. Specifically address: {item.text}",
            reason=f"Required checklist item is unmet: {item.text}",
        ))
        if len(proposals) >= MAX_REVIEW_FOLLOWUP_TASKS:
            return proposals

    claims_by_id = {claim.id: claim for claim in claims}
    for challenge in challenges:
        if challenge.verdict == "none_found":
            continue
        claim = claims_by_id.get(challenge.claim_id)
        if claim is None or claim.task_id not in tasks_by_id:
            continue
        proposals.append(ReviewFollowup(
            task_id=claim.task_id,
            question=f"Find archive evidence to verify or contextualize this claim: {claim.text}",
            reason=challenge.note or f"Research follow-up for {challenge.verdict} evidence.",
        ))
        if len(proposals) >= MAX_REVIEW_FOLLOWUP_TASKS:
            break
    return proposals


def reviewer_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    plan = state.get("plan", [])
    claims = state.get("claims", [])
    challenges = state.get("challenges", [])
    checklist_items = state.get("merged_checklists") or [item for finding in state.get("findings", [])
                                                          for item in finding.checklist]
    unmet_items = [item for item in checklist_items if item.required and not item.met]
    unmet = list(dict.fromkeys(item.text for item in unmet_items))
    unsupported = {claim.id for claim in claims if not claim.source_keys}
    review_round = int(state.get("review_round", 0))
    followup_allowed = (review_round < MAX_REVIEW_FOLLOWUP_ROUNDS and not context.is_cancelled()
                        and not context.research_near_deadline() and not context.over_budget()
                        and context.budget.research_llm_available())

    judgement = ReviewJudgement()
    reviewable = claims
    if reviewable or unmet_items:
        claim_payload = []
        for claim in reviewable:
            sources = [context.evidence.by_key(key) for key in claim.source_keys]
            claim_payload.append({"id": claim.id, "text": claim.text, "claim_type": claim.claim_type,
                                  "sources": [source.text[:1500] for source in sources if source],
                                  "challenges": [challenge.model_dump() for challenge in challenges
                                                 if challenge.claim_id == claim.id]})
        task_payload = [{"task_id": task.id, "question": task.question, "kind": task.kind,
                 "entities": task.entities,
                 "checklist": [{"text": item.text, "met": item.met} for item in task.checklist]}
                for task in plan]
        try:
            if getattr(context.client, "is_mock", False):
                judgement = mock_reviewer(claims, challenges, unmet)
                if followup_allowed:
                    judgement.followups = _mock_followups(plan, claims, challenges, unmet_items)
            else:
                judgement = context.client.json(
                    role="fast", system=build_system(REVIEWER_SYSTEM),
                    user=json.dumps({"question": state.get("standalone_question", state.get("question", "")),
                                     "tasks": task_payload, "claims": claim_payload,
                                     "unmet_checklist_items": unmet,
                                     "followup_allowed": followup_allowed}, ensure_ascii=False),
                    schema=ReviewJudgement, node="agent_reviewer",
                )
                if not isinstance(judgement, ReviewJudgement):
                    judgement = ReviewJudgement.model_validate(judgement)
        except Exception:
            judgement = mock_reviewer(claims, challenges, unmet)

    flags = _restore_mass_rejections(claims, {item.claim_id: item.flag for item in judgement.claim_flags}, context)
    challenge_by_claim = {item.claim_id: item for item in challenges}
    for claim in claims:
        flag = "unsupported" if claim.id in unsupported else flags.get(claim.id, "ok")
        challenge = challenge_by_claim.get(claim.id)
        if challenge and challenge.verdict in {"contradicts", "alternative_explanation", "weakens"}:
            if flag == "ok":
                flag = "hedge"
        claim.flag = flag

    review = Review(ready=True, unmet=unmet, claim_flags=flags, notes=judgement.review_notes)
    followup_tasks = _build_followup_tasks(judgement, plan, checklist_items, review_round, context)
    result = {"review": review, "claims": claims,
              "gaps": list(dict.fromkeys(state.get("gaps", []) + unmet)),
              "review_followup_tasks": followup_tasks,
              "review_round": review_round + 1 if followup_tasks else review_round}
    if followup_tasks:
        result["challenges"] = []
    emit(context, "review", {"ready": True, "unmet": unmet, "notes": review.notes,
                              "followups": [{"task_id": task.id, "question": task.question}
                                            for task in followup_tasks]})
    return result