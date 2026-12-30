import json
import logging
import re
from datetime import date, timedelta

from pydantic import ValidationError

from api.agents.budget import BudgetExceeded
from api.agents.checklists import RunData, apply_rules
from api.agents.context import emit, request_context_from_config
from api.agents.dates import partial_range
from api.agents.limits import (
    CONTEXT_BUDGET_RESEARCH, MAX_RESEARCH_STEPS, MAX_TOOL_CALLS_PER_TASK, PATH_DEFAULT_HOPS, PATH_MAX_HOPS,
    SELECT_VIEW_K,
)
from api.agents.mocks import mock_research_finalize, mock_research_step
from api.agents.profiles import ALL_TOOLS, ResearchProfile, profile_for
from api.agents.prompts import RESEARCH_FINALIZE_SYSTEM, TIMELINE_GAP_EXTRACT_SYSTEM, build_system
from api.agents.types import (
    Claim, Finding, FinalizeOutput, ResearchStep, Task, TimelineGapSearch, TimelineGapExtraction, ToolCallLog,
)
from api.db import read_connection
from api.ingest.entities import normalize_name
from api.tools import run_tool
from api.tools.ranking import select_evidence
from api.tools.types import CommunitySearchResult, EdgeRef, EventRef, GraphSearchResult, HybridSearchResult, PathResult, PathSearchResult, Source, TimelineSearchResult


GAP_TOOLS = {"hybrid_search", "graph_search", "path_search"}
TEXT_TOOLS = {"hybrid_search", "community_search", "graph_search"}
logger = logging.getLogger(__name__)


def research_node(payload: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    task = payload["task"] if isinstance(payload.get("task"), Task) else Task.model_validate(payload["task"])
    round_number = int(payload.get("round", 0))
    try:
        finding = _run_engine(task, context, round_number)
    except Exception:
        logger.exception("Research branch failed for agent %s and task %s", task.agent, task.id)
        finding = Finding(task_id=task.id, agent=task.agent, claims=[], checklist=task.checklist,
                          gaps=[f"Research failed: {task.agent}"], tool_calls=[], round=round_number)
    emit(context, "finding", {"task_id": finding.task_id, "agent": finding.agent, "round": finding.round,
                              "checklist": [item.model_dump() for item in finding.checklist], "gaps": finding.gaps,
                              "tool_calls": [{"tool": item.tool, "results": item.results, "ms": item.ms,
                                              "error": item.error} for item in finding.tool_calls],
                              "decisions": finding.decisions, "retrieved_keys": finding.retrieved_keys})
    return {"findings": [finding]}


def _run_engine(task: Task, context, round_number: int) -> Finding:
    """One bounded research loop shared by every profile: decide, act, evaluate, repeat."""
    profile = profile_for(task.agent)
    branch = f"{task.id}:{round_number}"
    data = RunData(date_from=date.fromisoformat(task.date_from) if task.date_from else None,
                   date_to=date.fromisoformat(task.date_to) if task.date_to else None)
    names = _expand_entity_family(context, task.entities) if profile.name == "timeline" else list(task.entities)
    attempted_gaps: set[str] = set()
    note = None
    for step_index in range(MAX_RESEARCH_STEPS):
        candidates = _open_gap_candidates(task, data, names, attempted_gaps) if profile.name == "timeline" else []
        if _hard_stop(task, data, context, branch, explore_gaps=bool(candidates)):
            break
        step, origin = _decide(task, profile, data, context, branch, step_index, candidates, note)
        if step is None:
            data.gaps.append("Research LLM budget reached before the objective was fully checked.")
            break
        _apply_updates(task, step.checklist_updates, context)
        entry = {"step": step_index + 1, "origin": origin, "action": step.action, "args": _brief_args(step.args),
                 "reason": step.reason[:200], "gap_id": step.gap_id}
        if step.action == "finish":
            if _required_met(task) or note is not None:
                data.decisions.append({**entry, "outcome": "finish"})
                break
            followup = _code_followup(task, data)
            if followup is None:
                unmet = [item.text for item in task.checklist if item.required and not item.met]
                note = f"finish was rejected because required items are unmet: {unmet}. Choose a tool call or finish again."
                data.decisions.append({**entry, "outcome": "finish_rejected"})
                continue
            tool, args, gap_id = followup[0], followup[1], None
            entry["overridden_by_code"] = True
        else:
            tool, args, gap_id = step.action, dict(step.args), step.gap_id
        note = None
        before = len(data.sources)
        outcome = _run_action(task, profile, data, context, branch, tool, args, gap_id, names, attempted_gaps, candidates)
        data.decisions.append({**entry, "tool": tool, "outcome": outcome, "new_sources": len(data.sources) - before})
        if outcome != "ok":
            break
    _enforce_required(task, profile, data, context, branch, names, attempted_gaps)
    data.events = _merge_duplicate_events(list(data.events))
    apply_rules(task, data, context.tool_ctx)
    claims = _finalize(task, data, context)
    counts_by_year = dict(data.counts_by_year)
    if data.events:
        counts_by_year = {}
        for event in data.events:
            counts_by_year[event.date[:4]] = counts_by_year.get(event.date[:4], 0) + 1
    return Finding(task_id=task.id, agent=task.agent, claims=claims, checklist=task.checklist,
                   gaps=list(dict.fromkeys(data.gaps)), tool_calls=data.calls, paths=data.paths, events=data.events,
                   counts_by_year=counts_by_year, edges=data.edges, round=round_number, decisions=data.decisions,
                   retrieved_keys=list(dict.fromkeys(source.key for source in data.sources)))


def _hard_stop(task: Task, data: RunData, context, branch: str, explore_gaps: bool = False) -> bool:
    if context.is_cancelled() or context.research_near_deadline():
        return True
    if data.actions and not explore_gaps and _required_met(task):
        return True
    if context.budget.tool_calls_left(branch) <= 0:
        return True
    recent = data.new_sources_last_two_calls
    return len(recent) >= 2 and not any(recent)


def _enforce_required(task, profile, data: RunData, context, branch, names, attempted_gaps) -> None:
    """Rule-checked requirements stay mandatory: run deterministic follow-ups until met or a hard stop fires."""
    while not _hard_stop(task, data, context, branch):
        followup = _code_followup(task, data)
        if followup is None:
            return
        tool, args = followup
        before = len(data.sources)
        outcome = _run_action(task, profile, data, context, branch, tool, args, None, names, attempted_gaps, [])
        data.decisions.append({"origin": "code", "action": tool, "args": _brief_args(args), "tool": tool,
                               "outcome": outcome, "new_sources": len(data.sources) - before})
        if outcome != "ok":
            return


def _decide(task, profile: ResearchProfile, data: RunData, context, branch, step_index, candidates, note):
    """Return (ResearchStep, origin), or (None, 'budget') when the request cannot afford another decision."""
    payload = _decision_payload(task, data, context, branch, step_index, candidates, note)
    if getattr(context.client, "is_mock", False):
        step = mock_research_step(task, payload["checklist"], payload["evidence"], _seed_actions(task, context), step_index)
        return step, "mock"
    system = profile.system_prompt()
    user = json.dumps(payload, ensure_ascii=False)
    if not context.budget.research_llm_available(estimated_tokens=(len(system) + len(user)) // 4):
        return None, "budget"
    try:
        output = context.client.json(role="fast", system=system, user=user, schema=ResearchStep,
                                     node="agent_research_step")
        return (output if isinstance(output, ResearchStep) else ResearchStep.model_validate(output)), "llm"
    except BudgetExceeded:
        return None, "budget"
    except Exception:
        logger.warning("Research decision failed for task %s; using the default.", task.id, exc_info=True)
        return _fallback_step(task, data, context), "fallback"


def _fallback_step(task: Task, data: RunData, context) -> ResearchStep:
    if data.actions == 0:
        planned = _seed_actions(task, context)
        if planned:
            tool, args = planned[0]
            return ResearchStep(action=tool, args=args, reason="default first search after the decision call failed")
    return ResearchStep(action="finish")


def _decision_payload(task: Task, data: RunData, context, branch: str, step_index: int, candidates: list[dict],
                      note: str | None) -> dict:
    pinned = [key for item in task.checklist if item.met for key in item.evidence_keys]
    if data.paths:
        pinned.extend(key for edge in data.paths[0].edges for key in edge.chunk_ids)
    shown = select_evidence(context.tool_ctx, task.question, data.sources, pinned_keys=pinned,
                            k=SELECT_VIEW_K, token_budget=CONTEXT_BUDGET_RESEARCH) if data.sources else []
    evidence = []
    for source in shown:
        handle = context.evidence.handle_of(source.key)
        if handle:
            evidence.append({"handle": handle, "date": source.published_at, "title": source.title,
                             "text": source.text[:150], "via": sorted(data.source_tools.get(source.key, ())),
                             "mentions_entity": any(name.casefold() in source.text.casefold() for name in task.entities)})
    payload = {
        "task": {"id": task.id, "question": task.question, "kind": task.kind, "entities": task.entities,
                 "date_from": task.date_from, "date_to": task.date_to},
        "checklist": [{"id": item.id, "text": item.text, "required": item.required, "met": item.met,
                       "checked_by": "judgement" if item.rule == "llm" else "code", "rule": item.rule,
                       "needs_judgement": item.rule == "llm" and not item.met} for item in task.checklist],
        "evidence": evidence,
        "edges": [f"{edge.source_name} —{edge.type}→ {edge.target_name} (conf {edge.confidence:.2f}, "
                  f"{edge.article_count} articles, {edge.occurred_at or 'undated'})" for edge in data.edges[:15]],
        "calls_made": [{"tool": call.tool, "args": {key: value for key, value in call.args.items() if value is not None},
                        "results": call.results, "error": call.error} for call in data.calls],
        "remaining_tool_calls": context.budget.tool_calls_left(branch),
        "remaining_decision_steps": MAX_RESEARCH_STEPS - step_index,
    }
    if data.events:
        payload["events"] = {"count": len(data.events),
                             "sample": [{"date": event.date, "what": event.what[:90]}
                                        for event in sorted(data.events, key=lambda item: item.date)[:10]]}
    if candidates:
        payload["candidate_gaps"] = [{"gap_id": item["id"], "date_from": item["date_from"], "date_to": item["date_to"],
                                      "entities": item["entities"], "before": item["before"], "after": item["after"]}
                                     for item in candidates]
    if note:
        payload["note"] = note
    return payload


def _apply_updates(task: Task, updates, context) -> None:
    for update in updates:
        item = next((item for item in task.checklist if item.id == update.id), None)
        valid = context.evidence.keys_for(update.evidence_handles)
        if item is not None and item.rule == "llm" and update.met and valid:
            item.met = True
            item.evidence_keys = list(dict.fromkeys(item.evidence_keys + valid))


def _brief_args(args: dict) -> dict:
    return {key: (value if len(str(value)) <= 80 else str(value)[:80]) for key, value in args.items()}


def _open_gap_candidates(task: Task, data: RunData, names: list[str], attempted: set[str]) -> list[dict]:
    if not any(call.tool == "timeline_search" and not call.error for call in data.calls):
        return []
    candidates = _timeline_gap_candidates(task, _merge_duplicate_events(list(data.events)), names, max_candidates=20)
    return [item for item in candidates if item["id"] not in attempted][:4]


def _run_action(task, profile, data: RunData, context, branch, tool, args, gap_id, names, attempted_gaps,
                candidates) -> str:
    """Run one agent action. Returns 'ok', 'error' or 'no_tool_budget'."""
    if not context.budget.reserve_tool_call(branch):
        return "no_tool_budget"
    data.actions += 1
    candidate = next((item for item in candidates if item["id"] == gap_id), None) if gap_id else None
    if candidate is not None and tool in GAP_TOOLS and profile.name == "timeline":
        succeeded = _run_gap_action(task, context, data, tool, args, candidate, names, attempted_gaps)
    else:
        succeeded = _execute_tool(context, task, data, tool, args)
    apply_rules(task, data, context.tool_ctx)
    return "ok" if succeeded else "error"


def _run_gap_action(task, context, data: RunData, tool, args, candidate, names, attempted_gaps) -> bool:
    attempted_gaps.add(candidate["id"])
    try:
        action = TimelineGapSearch(
            gap_id=candidate["id"], tool=tool, query=str(args.get("query") or task.question)[:500],
            entities=[str(name) for name in (args.get("entities") or [])][:5],
            source=args.get("source"), target=args.get("target"))
    except ValidationError:
        data.calls.append(ToolCallLog(tool=tool, args={}, results=0, ms=0, error="invalid_arguments"))
        return False
    result, call_log = _search_timeline_gap(task, context, action, candidate)
    data.calls.append(call_log)
    context.tool_calls.append(call_log)
    if result is None or result.error:
        data.gaps.append(f"Timeline gap search failed: {(result.error if result is not None else call_log.error) or 'no result'}")
        return False
    sources, _edges, _paths, _events, _count = _tool_data(result)
    _record_sources(context, data, sources, tool)
    extracted = _extract_timeline_gap_events(task, sources, context, names, round_number=len(attempted_gaps))
    known = {event.id for event in data.events}
    data.events.extend(event for event in extracted if event.id not in known)
    data.consumed_keys.update(source.key for source in sources)
    if not extracted:
        data.gaps.append(f"No additional dated archive event found between {candidate['date_from']} and {candidate['date_to']}.")
    return True


def _seed_actions(task: Task, context) -> list[tuple[str, dict]]:
    """Default first searches by task type. Used when no LLM decision is available (demo mode, failed decision call)."""
    entities = task.entities
    dates = {key: value for key, value in (("date_from", task.date_from), ("date_to", task.date_to)) if value}
    if task.agent == "timeline" or task.kind == "temporal":
        return [("timeline_search", {"entities": list(entities), "limit": task.hints.get("limit", 25),
                                     "query": task.hints.get("query", task.question)})]
    if task.kind == "comparison" and task.agent in {"document", "hybrid"}:
        if not entities:
            return [("hybrid_search", {"query": task.hints.get("query", task.question), "limit": 20, **dates})]
        actions = [("hybrid_search", {"query": f"{entity}: investment amount, location, technology and objective",
                                      "entities": [entity], "limit": 8, **dates})
                   for entity in entities[:MAX_TOOL_CALLS_PER_TASK - 1]]
        actions.append(("graph_search", {"entity": entities[0], "query": task.question, **dates}))
        return actions
    if task.kind == "lookup":
        return [("hybrid_search", {"query": task.hints.get("query", task.question), "entities": entities[:3],
                                    "limit": task.hints.get("limit", 20), **dates})]
    if task.agent == "document":
        return [("hybrid_search", {"query": task.hints.get("query", task.question), "entities": entities[:3],
                                    "limit": task.hints.get("limit", 10), **dates})]
    first = entities[0] if entities else None
    second = entities[1] if len(entities) > 1 else None
    if task.kind == "entity_profile" and first:
        return [("graph_search", {"entity": first, "hops": 2, "query": task.question, **dates})]
    if task.kind == "relation" and first and second:
        return [("path_search", {"source": first, "target": second, "max_hops": 2, "k": 3, **dates})]
    if task.kind == "multi_hop" and first and second:
        return [("path_search", {"source": first, "target": second,
                                  "max_hops": task.hints.get("hops", PATH_DEFAULT_HOPS), "k": 3, **dates})]
    if task.kind == "comparison" and entities:
        return [("graph_search", {"entity": entity, "query": task.question, **dates}) for entity in entities[:2]]
    if task.kind == "global":
        return [("community_search", {"query": task.question})]
    if first:
        return [("graph_search", {"entity": first, "query": task.question, **dates})]
    return [("community_search", {"query": task.question})]


def _record_sources(context, data: RunData, sources: list[Source], tool: str, track: bool = True) -> int:
    """Register sources with the evidence store and the run; returns how many were new to this run."""
    context.evidence.add_many(sources)
    known = {source.key for source in data.sources}
    new = [source for source in dict((item.key, item) for item in sources).values() if source.key not in known]
    data.sources.extend(new)
    for source in sources:
        data.source_tools.setdefault(source.key, set()).add(tool)
    if track:
        data.new_sources_last_two_calls = (data.new_sources_last_two_calls + [len(new)])[-2:]
    return len(new)


def _execute_tool(context, task, data: RunData, tool: str, args: dict) -> bool:
    """Validate and run one tool call. Returns False when the call failed."""
    if tool not in ALL_TOOLS:
        data.calls.append(ToolCallLog(tool=tool, args=args, results=0, ms=0, error="invalid_arguments"))
        return False
    if tool == "timeline_search":
        return _execute_timeline_search(context, task, data, _inject_task_constraints(task, tool, args))
    args = _inject_task_constraints(task, tool, args)
    result, call_log = run_tool(context.tool_ctx, tool, args)
    data.calls.append(call_log)
    context.tool_calls.append(call_log)
    if result.error:
        data.gaps.append(f"Tool {tool} failed: {result.error}")
        return False
    sources, edges, paths, events, community_count = _tool_data(result)
    _record_sources(context, data, sources, tool)
    data.edges.extend(edges)
    data.paths.extend(paths)
    data.events.extend(events)
    data.community_count += community_count
    return True


def _execute_timeline_search(context, task, data: RunData, args: dict) -> bool:
    """One agent action: expand company names, search in batches the tool accepts, merge events by id."""
    names = _expand_entity_family(context, args.get("entities") or task.entities)
    merged = {event.id: event for event in data.events}
    succeeded = False
    new_total = 0
    for index in range(0, len(names), 5):
        result, call_log = run_tool(context.tool_ctx, "timeline_search", {**args, "entities": names[index:index + 5]})
        data.calls.append(call_log)
        context.tool_calls.append(call_log)
        if result.error:
            data.gaps.append(f"Tool timeline_search failed: {result.error}")
            continue
        succeeded = True
        data.timeline_total += result.total_available
        sources, _edges, _paths, events, _count = _tool_data(result)
        new_total += _record_sources(context, data, sources, "timeline_search", track=False)
        for event in events:
            previous = merged.get(event.id)
            merged[event.id] = event if previous is None else previous.model_copy(update={
                "source_keys": list(dict.fromkeys(previous.source_keys + event.source_keys)),
                "who": list(dict.fromkeys(previous.who + event.who)),
            })
    data.events = list(merged.values())
    if succeeded:
        data.new_sources_last_two_calls = (data.new_sources_last_two_calls + [new_total])[-2:]
    return succeeded


def _tool_data(result):
    if isinstance(result, HybridSearchResult):
        return result.items, [], [], [], 0
    if isinstance(result, GraphSearchResult):
        return result.evidence, result.edges, [], [], 0
    if isinstance(result, PathSearchResult):
        return result.evidence, [edge for path in result.paths for edge in path.edges], result.paths, [], 0
    if isinstance(result, CommunitySearchResult):
        return result.items, [], [], [], sum(source.type == "community" for source in result.items)
    if isinstance(result, TimelineSearchResult):
        return result.items, [], [], result.events, 0
    return [], [], [], [], 0


def _finalize(task, data: RunData, context) -> list[Claim]:
    """Claims follow the evidence actually retrieved: graph edges, dated events and article text."""
    claims: list[Claim] = []

    def tools_for(keys) -> list[str]:
        return sorted({tool for key in keys for tool in data.source_tools.get(key, ())})

    edges = data.paths[0].edges if data.paths else sorted(data.edges, key=lambda edge: -edge.score)[:5]
    for edge in edges:
        if not edge.chunk_ids:
            data.gaps.append(f"No source text found for: {edge.source_name} → {edge.target_name}")
            continue
        claims.append(Claim(
            id=f"{task.id}-edge-{len(claims) + 1}",
            text=edge.description or f"{edge.source_name} {edge.type.lower().replace('_', ' ')} {edge.target_name}",
            claim_type="relationship", task_id=task.id, found_by="graph", source_keys=edge.chunk_ids,
            date=edge.occurred_at, evidence_tools=tools_for(edge.chunk_ids),
            edge={"source": edge.source_name, "type": edge.type, "target": edge.target_name},
        ))

    claims.extend(Claim(id=f"{task.id}-event-{index}", text=f"{event.date}: {event.what}", claim_type="event",
                        task_id=task.id, found_by="timeline", source_keys=event.source_keys, date=event.date,
                        evidence_tools=tools_for(event.source_keys))
                  for index, event in enumerate(data.events, start=1) if event.source_keys)
    if any(call.tool == "timeline_search" and not call.error for call in data.calls):
        if task.date_from and task.date_to:
            counts = {}
            for event in data.events:
                counts[event.date[:4]] = counts.get(event.date[:4], 0) + 1
            data.gaps.extend(f"No events found for {year}"
                             for year in range(int(task.date_from[:4]), int(task.date_to[:4]) + 1)
                             if counts.get(str(year), 0) == 0)
        if data.timeline_total > len(data.events):
            data.gaps.append(f"{data.timeline_total - len(data.events)} more events not listed")

    fact_sources = [source for source in data.sources if source.key not in data.consumed_keys
                    and data.source_tools.get(source.key, set()) & TEXT_TOOLS]
    if fact_sources:
        claims.extend(_text_claims(task, data, context, fact_sources, len(claims)))
    if not claims and data.sources:
        for index, source in enumerate(data.sources[:3], start=1):
            sentence = _fallback_sentence(source.text, task.entities)
            if sentence:
                claims.append(Claim(id=f"{task.id}-fallback-{index}", text=sentence, claim_type="fact",
                                    task_id=task.id, found_by="document", source_keys=[source.key],
                                    evidence_tools=tools_for([source.key])))
    return claims


def _text_claims(task, data: RunData, context, fact_sources: list[Source], offset: int) -> list[Claim]:
    pinned = [key for item in task.checklist if item.met for key in item.evidence_keys]
    if data.paths:
        pinned.extend(key for edge in data.paths[0].edges for key in edge.chunk_ids)
    shown = select_evidence(context.tool_ctx, task.question, fact_sources, pinned_keys=pinned,
                            k=SELECT_VIEW_K, token_budget=CONTEXT_BUDGET_RESEARCH)
    prompt_sources = [{"handle": context.evidence.handle_of(source.key), "text": source.text,
                       "title": source.title, "date": source.published_at}
                      for source in shown if context.evidence.handle_of(source.key)]
    judged = [{"id": item.id, "text": item.text, "needs_judgement": True}
              for item in task.checklist if item.rule == "llm" and not item.met]
    if getattr(context.client, "is_mock", False):
        output = mock_research_finalize(task.question, prompt_sources, task.entities)
    else:
        payload = {"task": task.model_dump(), "sources": prompt_sources}
        if judged:
            payload["checklist"] = judged
        try:
            output = context.client.json(role="fast", system=build_system(RESEARCH_FINALIZE_SYSTEM),
                                         user=json.dumps(payload, ensure_ascii=False), schema=FinalizeOutput,
                                         node="agent_research_finalize")
            if not isinstance(output, FinalizeOutput):
                output = FinalizeOutput.model_validate(output)
        except Exception:
            output = mock_research_finalize(task.question, prompt_sources, task.entities)
    _apply_updates(task, output.checklist_updates, context)
    claims = []
    for item in output.claims:
        source_keys = context.evidence.keys_for(item.handles)
        if not source_keys:
            continue
        tools = sorted({tool for key in source_keys for tool in data.source_tools.get(key, ())})
        claims.append(Claim(id=f"{task.id}-fact-{offset + len(claims) + 1}", text=item.text,
                            claim_type=item.claim_type, task_id=task.id, found_by="document",
                            source_keys=source_keys, date=item.date, evidence_tools=tools))
    data.gaps.extend(output.gaps)
    return claims


def _fallback_sentence(text: str, entities: list[str]) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return next((sentence for sentence in sentences if any(name.casefold() in sentence.casefold() for name in entities)),
                sentences[0] if sentences and sentences[0] else "")


def _required_met(task: Task) -> bool:
    return all(item.met for item in task.checklist if item.required)


def _code_followup(task: Task, data: RunData):
    """Next deterministic search for a required, code-checked item that is still unmet; None when there is none."""
    for item in task.checklist:
        if not item.required or item.met or item.rule == "llm":
            continue
        rule = item.rule
        action = None
        if rule == "path_found" and len(task.entities) >= 2:
            previous_hops = max((call.args.get("max_hops", 0) for call in data.calls if call.tool == "path_search"),
                                default=1)
            if previous_hops < PATH_MAX_HOPS:
                action = ("path_search", {"source": task.entities[0], "target": task.entities[1],
                                          "max_hops": previous_hops + 1, "k": 3})
        elif rule == "evidence_per_hop" and data.paths:
            edge = next((edge for edge in data.paths[0].edges if not edge.chunk_ids), None)
            if edge:
                action = ("graph_search", {"entity": edge.source_name, "query": task.question, "hops": 1})
        elif rule.startswith("entity_covered:"):
            name = rule.split(":", 1)[1]
            action = ("hybrid_search", {"query": f"{name}: investment amount, location, technology and objective",
                                        "entities": [name], "limit": 8})
        elif rule == "entity_covered_any" or rule.startswith("min_sources:"):
            action = ("hybrid_search", {"query": task.hints.get("query", task.question),
                                        "entities": task.entities[:3], "limit": 20})
        elif rule in {"has_event", "has_date", "has_who"} and not any(call.tool == "timeline_search" for call in data.calls):
            action = ("timeline_search", {"entities": list(task.entities), "query": task.question, "limit": 25})
        elif rule.startswith("communities:") and not any(call.tool == "community_search" for call in data.calls):
            action = ("community_search", {"query": task.question})
        if action is None:
            continue
        signature = json.dumps(action, sort_keys=True, default=str)
        if signature in data.followups:
            continue
        data.followups.add(signature)
        return action
    return None


def _inject_task_constraints(task: Task, tool: str, args: dict) -> dict:
    args = dict(args)
    if tool in {"hybrid_search", "graph_search", "path_search", "timeline_search"}:
        if task.date_from:
            args["date_from"] = task.date_from
        if task.date_to:
            args["date_to"] = task.date_to
    if tool == "community_search":
        limit = args.get("limit")
        limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 3
        args = {"query": str(args.get("query") or task.question)[:2000], "limit": min(max(limit, 1), 5)}
    if tool == "timeline_search":
        names = [str(name) for name in args.get("entities") or [] if str(name).strip()]
        limit = args.get("limit")
        limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 25
        query = str(args.get("query") or task.question)[:500]
        args = {key: value for key, value in args.items() if key in {"date_from", "date_to"}}
        args.update({"entities": names or list(task.entities), "limit": min(max(limit, 1), 50), "query": query})
    if tool == "path_search" and "max_hops" in args:
        args["max_hops"] = min(max(int(args["max_hops"]), 1), PATH_MAX_HOPS)
    if tool == "path_search":
        names = [str(name) for name in args.get("entities") or []]
        source = args.get("source") or (names[0] if names else None) or (task.entities[0] if task.entities else None)
        target = args.get("target") or (names[1] if len(names) > 1 else None) or (task.entities[1] if len(task.entities) > 1 else None)
        if not source or not target:
            return {}
        args = {**{key: value for key, value in args.items() if key in {"max_hops", "k", "date_from", "date_to"}},
                "source": str(source), "target": str(target)}
    if tool == "graph_search":
        names = [str(name) for name in args.get("entities") or []]
        entity = args.get("entity") or (names[0] if names else None) or (task.entities[0] if task.entities else None)
        hops = args.get("hops")
        args = {key: value for key, value in args.items() if key in {"query", "date_from", "date_to"}}
        if entity:
            args["entity"] = str(entity)
        if isinstance(hops, int) and not isinstance(hops, bool):
            args["hops"] = hops
    if tool == "hybrid_search":
        args = {key: value for key, value in args.items()
                if key in {"query", "date_from", "date_to", "entities", "limit"}}
        args.setdefault("query", task.question)
        args["entities"] = [str(name) for name in args.get("entities") or []][:5]
        limit = args.get("limit")
        args["limit"] = limit if isinstance(limit, int) and not isinstance(limit, bool) else 20
    return args


_EVENT_STOPWORDS = {"the", "and", "for", "with", "its"}


def _expand_entity_family(context, names: list[str], per_name: int = 8, total: int = 15) -> list[str]:
    expanded = list(dict.fromkeys(names))
    try:
        with read_connection(context.tool_ctx.database_path) as connection:
            connection.execute("BEGIN")
            for name in names:
                normalized = normalize_name(name)
                first = normalized.split()[0] if normalized else ""
                row = connection.execute("SELECT type FROM entities WHERE normalized_name = ?", (normalized,)).fetchone()
                if len(first) < 3 or row is None or row["type"] != "COMPANY":
                    continue
                related = connection.execute(
                    "SELECT name FROM entities WHERE type = 'COMPANY' AND (normalized_name = ? OR normalized_name LIKE ?) "
                    "ORDER BY pagerank DESC LIMIT ?", (first, f"{first} %", per_name)).fetchall()
                expanded.extend(item["name"] for item in related)
    except Exception:
        return list(dict.fromkeys(names))
    return list(dict.fromkeys(expanded))[:total]


def _event_tokens(text: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9]{3,}", text.casefold()) if token not in _EVENT_STOPWORDS}


def _merge_duplicate_events(events: list, threshold: float = 0.45) -> list:
    merged: list[list] = []
    for event in sorted(events, key=lambda item: (item.date, item.id)):
        tokens = _event_tokens(event.what)
        target = next((item for item in merged if item[0].date[:7] == event.date[:7] and any(
            tokens and other and len(tokens & other) / len(tokens | other) >= threshold for other in item[1])), None)
        if target is None:
            merged.append([event, [tokens]])
            continue
        keep = target[0]
        best = keep if keep.importance >= event.importance else event
        target[0] = best.model_copy(update={
            "date": keep.date,
            "source_keys": list(dict.fromkeys(keep.source_keys + event.source_keys)),
            "who": list(dict.fromkeys(keep.who + event.who)),
            "article_count": max(keep.article_count, event.article_count),
        })
        target[1].append(tokens)
    return [item[0] for item in merged]


def _timeline_gap_candidates(task: Task, events: list[EventRef], entity_names: list[str], max_candidates: int = 4):
    dated = []
    for event in events:
        event_range = partial_range(event.date)
        if event_range is None:
            continue
        dated.append((event_range[0], event_range[1], event))
    dated.sort(key=lambda item: (item[0], item[2].id))
    candidates = []
    for (left_start, left_end, left), (right_start, right_end, right) in zip(dated, dated[1:]):
        if (right_start - left_end).days <= 45:
            continue
        matched = list(dict.fromkeys(name for name in left.who + right.who if name in entity_names))
        candidates.append({
            "id": f"between:{left.date}:{right.date}",
            "date_from": (left_end + timedelta(days=1)).isoformat(),
            "date_to": (right_start - timedelta(days=1)).isoformat(),
            "entities": matched or entity_names[:5],
            "before": {"date": left.date, "what": left.what, "who": left.who},
            "after": {"date": right.date, "what": right.what, "who": right.who},
        })
    if not dated and task.date_from and task.date_to:
        candidates.append({"id": f"range:{task.date_from}:{task.date_to}", "date_from": task.date_from,
                           "date_to": task.date_to, "entities": entity_names[:5], "before": None, "after": None})
    if task.date_from and dated:
        start = date.fromisoformat(task.date_from)
        first_start, first_end, first_event = dated[0]
        if (first_start - start).days > 45:
            candidates.append({"id": f"before:{first_event.date}", "date_from": start.isoformat(),
                               "date_to": (first_start - timedelta(days=1)).isoformat(), "entities": entity_names[:5],
                               "before": None, "after": {"date": first_event.date, "what": first_event.what,
                                                            "who": first_event.who}})
    if task.date_to and dated:
        end = date.fromisoformat(task.date_to)
        last_start, last_end, last_event = dated[-1]
        if (end - last_end).days > 45:
            candidates.append({"id": f"after:{last_event.date}", "date_from": (last_end + timedelta(days=1)).isoformat(),
                               "date_to": end.isoformat(), "entities": entity_names[:5],
                               "before": {"date": last_event.date, "what": last_event.what, "who": last_event.who},
                               "after": None})
    return candidates[:max_candidates]


def _search_timeline_gap(task: Task, context, action: TimelineGapSearch, candidate: dict):
    allowed_entities = set(candidate["entities"])
    entities = [name for name in action.entities if name in allowed_entities][:5] or candidate["entities"][:5]
    dates = {"date_from": candidate["date_from"], "date_to": candidate["date_to"]}
    if action.tool == "hybrid_search":
        args = {"query": action.query, "entities": entities, "limit": 12, **dates}
    elif action.tool == "graph_search":
        args = {"entity": entities[0], "query": action.query, "hops": 1, **dates}
    else:
        pair = [name for name in action.entities if name in allowed_entities]
        source = action.source if action.source in allowed_entities else (pair[0] if pair else None)
        target = action.target if action.target in allowed_entities else (pair[1] if len(pair) > 1 else None)
        if not source or not target or source == target:
            return None, ToolCallLog(tool="path_search", args={}, results=0, ms=0, error="invalid_arguments")
        args = {"source": source, "target": target, "max_hops": 2, "k": 3, **dates}
    return run_tool(context.tool_ctx, action.tool, args)


def _extract_timeline_gap_events(task: Task, sources: list[Source], context,
                                 known_entities: list[str], round_number: int = 1) -> list[EventRef]:
    if not sources:
        return []
    shown = select_evidence(context.tool_ctx, task.question, sources, k=8, token_budget=CONTEXT_BUDGET_RESEARCH)
    payload_sources = [{"handle": context.evidence.handle_of(source.key), "date": source.published_at,
                        "title": source.title, "text": source.text} for source in shown
                       if context.evidence.handle_of(source.key)]
    if not payload_sources or getattr(context.client, "is_mock", False):
        return []
    try:
        result = context.client.json(
            role="fast", system=build_system(TIMELINE_GAP_EXTRACT_SYSTEM),
            user=json.dumps({"question": task.question, "entities": task.entities,
                             "sources": payload_sources}, ensure_ascii=False),
            schema=TimelineGapExtraction, node="agent_timeline_gap_extract",
        )
        extracted = result if isinstance(result, TimelineGapExtraction) else TimelineGapExtraction.model_validate(result)
    except Exception:
        return []
    events = []
    for index, item in enumerate(extracted.events, start=1):
        try:
            event_date = date.fromisoformat(item.date)
        except ValueError:
            continue
        if ((task.date_from and event_date < date.fromisoformat(task.date_from))
                or (task.date_to and event_date > date.fromisoformat(task.date_to))):
            continue
        source_keys = context.evidence.keys_for(item.handles)
        if not source_keys:
            continue
        who = list(dict.fromkeys(name for name in item.who if name in known_entities))
        events.append(EventRef(id=f"gap:{task.id}:{round_number}:{item.date}:{index}", date=item.date,
                               precision="day", what=item.what, who=who, importance=50,
                               source_count=len(source_keys), article_count=context.evidence.distinct_articles(source_keys),
                               source_keys=source_keys, score=0.0))
    return events