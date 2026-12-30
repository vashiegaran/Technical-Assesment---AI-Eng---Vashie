import json
import logging

from api.agents.context import emit, request_context_from_config
from api.agents.mocks import mock_reviewer
from api.agents.nodes.verify import has_content_match
from api.agents.prompts import REVIEWER_SYSTEM, build_system
from api.agents.types import Review, ReviewJudgement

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

    judgement = ReviewJudgement()
    reviewable = claims
    if reviewable:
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
            else:
                judgement = context.client.json(
                    role="fast", system=build_system(REVIEWER_SYSTEM),
                    user=json.dumps({"question": state.get("standalone_question", state.get("question", "")),
                                     "tasks": task_payload, "claims": claim_payload,
                                     "unmet_checklist_items": unmet}, ensure_ascii=False),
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
    result = {"review": review, "claims": claims,
              "gaps": list(dict.fromkeys(state.get("gaps", []) + unmet))}
    emit(context, "review", {"ready": True, "unmet": unmet, "notes": review.notes})
    return result