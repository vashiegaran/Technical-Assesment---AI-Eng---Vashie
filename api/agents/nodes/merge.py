from api.agents.types import Claim
from api.ingest.entities import normalize_name


_SPECIFICITY = {"fact": 0, "relationship": 1, "event": 2, "causal": 3}


def merge_node(state: dict, config: dict) -> dict:
    context = config.get("configurable", {}).get("request_context")
    findings = list(state.get("findings", []))
    task_order = {task.id: index for index, task in enumerate(state.get("plan", []))}
    raw_claims = [claim for finding in findings for claim in finding.claims]
    raw_claims.sort(key=lambda claim: (task_order.get(claim.task_id, len(task_order)), claim.task_id,
                                       claim.found_by, normalize_name(claim.text)))
    grouped: dict[str, Claim] = {}
    for claim in raw_claims:
        key = normalize_name(claim.text)
        if not key:
            continue
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = claim.model_copy(deep=True)
            continue
        merged_keys = list(dict.fromkeys(previous.source_keys + claim.source_keys))
        chosen_type = max((previous.claim_type, claim.claim_type), key=lambda value: _SPECIFICITY[value])
        grouped[key] = previous.model_copy(update={
            "source_keys": merged_keys,
            "claim_type": chosen_type,
            "date": previous.date or claim.date,
            "edge": previous.edge or claim.edge,
        })

    claims = []
    for index, claim in enumerate(grouped.values(), start=1):
        if not claim.source_keys:
            continue
        source_count = context.evidence.distinct_articles(claim.source_keys) if context else 0
        claims.append(claim.model_copy(update={
            "id": f"k{len(claims) + 1}",
            "strength": "multi_source" if source_count >= 2 else "single_source",
        }))

    merged_checklists: dict[tuple[str, str], object] = {}
    for finding in findings:
        for item in finding.checklist:
            checklist_task_id = item.id.split(".", 1)[0]
            key = (checklist_task_id, item.id)
            previous = merged_checklists.get(key)
            if previous is None:
                merged_checklists[key] = item.model_copy(deep=True)
            elif item.met:
                previous.met = True
                previous.evidence_keys = list(dict.fromkeys(previous.evidence_keys + item.evidence_keys))

    gaps = list(dict.fromkeys(gap for finding in findings for gap in finding.gaps))
    already_challenged = {challenge.claim_id for challenge in state.get("challenges", [])}
    causal_tasks = {task.id for task in state.get("plan", []) if task.kind == "causal"}
    checkable = [claim for claim in claims if claim.claim_type != "event"]
    prioritized = [claim for claim in checkable if claim.claim_type == "causal"]
    prioritized += [claim for claim in checkable if claim.task_id in causal_tasks]
    prioritized += [claim for claim in checkable if claim.claim_type != "causal" and claim.strength == "single_source"]
    prioritized += [claim for claim in checkable if claim.claim_type == "relationship" and claim.strength == "single_source"]
    skeptic_targets = []
    for claim in prioritized:
        if claim.id not in already_challenged and claim.id not in skeptic_targets:
            skeptic_targets.append(claim.id)
        if len(skeptic_targets) >= 3:
            break
    return {"claims": claims, "merged_checklists": list(merged_checklists.values()),
            "gaps": gaps, "skeptic_targets": skeptic_targets}