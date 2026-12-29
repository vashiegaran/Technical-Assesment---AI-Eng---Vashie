import json
import logging
import re
from datetime import date

from api.agents.checklists import RunData, apply_rules
from api.agents.context import emit, request_context_from_config
from api.agents.limits import CONTEXT_BUDGET_RESEARCH, MAX_TOOL_CALLS_PER_TASK, PATH_DEFAULT_HOPS, PATH_MAX_HOPS, SELECT_VIEW_K
from api.agents.mocks import mock_research_finalize, mock_research_step
from api.agents.prompts import RESEARCH_FINALIZE_SYSTEM, RESEARCH_STEP_SYSTEM, build_system
from api.agents.types import Claim, Finding, FinalizeOutput, ResearchStep, Task, ToolCallLog
from api.tools import run_tool
from api.tools.ranking import select_evidence
from api.tools.types import CommunitySearchResult, EdgeRef, EventRef, GraphSearchResult, HybridSearchResult, PathResult, PathSearchResult, Source, TimelineSearchResult


GRAPH_TOOLS = {"graph_search", "path_search", "community_search"}
DOCUMENT_TOOLS = {"hybrid_search"}
logger = logging.getLogger(__name__)


def research_node(payload: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    task = payload["task"] if isinstance(payload.get("task"), Task) else Task.model_validate(payload["task"])
    round_number = int(payload.get("round", 0))
    try:
        finding = _run_timeline(task, context, round_number) if task.agent == "timeline" else _run_loop(task, context, round_number)
    except Exception:
        logger.exception("Research branch failed for agent %s and task %s", task.agent, task.id)
        finding = Finding(task_id=task.id, agent=task.agent, claims=[], checklist=task.checklist,
                          gaps=[f"Research failed: {task.agent}"], tool_calls=[], round=round_number)
    emit(context, "finding", {"task_id": finding.task_id, "agent": finding.agent, "round": finding.round,
                              "checklist": [item.model_dump() for item in finding.checklist], "gaps": finding.gaps,
                              "tool_calls": [{"tool": item.tool, "results": item.results, "ms": item.ms,
                                              "error": item.error} for item in finding.tool_calls]})
    return {"findings": [finding]}


def _run_loop(task: Task, context, round_number: int) -> Finding:
    agent = task.agent
    allowed = GRAPH_TOOLS | DOCUMENT_TOOLS if agent == "hybrid" else GRAPH_TOOLS if agent == "graph" else DOCUMENT_TOOLS
    data = RunData(date_from=date.fromisoformat(task.date_from) if task.date_from else None,
                   date_to=date.fromisoformat(task.date_to) if task.date_to else None)
    handles: list[str] = []
    for tool, args in _seed_actions(task, context):
        if len(data.calls) >= MAX_TOOL_CALLS_PER_TASK:
            break
        _execute_tool(context, task, data, handles, tool, args, allowed)
        apply_rules(task, data, context.tool_ctx)

    while len(data.calls) < MAX_TOOL_CALLS_PER_TASK:
        if context.is_cancelled() or context.near_deadline() or _required_met(task):
            break
        if len(data.calls) >= 2 and not any(_recent_new_source_counts(data)):
            break
        if not any(item.rule == "llm" and item.required and not item.met for item in task.checklist):
            followup = _code_followup(task, data)
            if followup is None:
                break
            tool, args = followup
        else:
            step = _research_step(task, data, context, allowed)
            for update in step.checklist_updates:
                item = next((item for item in task.checklist if item.id == update.id), None)
                valid = context.evidence.keys_for(update.evidence_handles)
                if item is not None and item.rule == "llm" and update.met and valid:
                    item.met = True
                    item.evidence_keys = list(dict.fromkeys(item.evidence_keys + valid))
            if _required_met(task) or step.action == "finish":
                break
            tool, args = step.action, dict(step.args)
        if tool not in allowed:
            data.calls.append(ToolCallLog(tool=tool, args=args, results=0, ms=0, error="invalid_arguments"))
            break
        _execute_tool(context, task, data, handles, tool, args, allowed)
        apply_rules(task, data, context.tool_ctx)
        if data.calls and data.calls[-1].error:
            break

    claims = _finalize(task, data, context, agent)
    gaps = list(data.gaps)
    return Finding(task_id=task.id, agent=agent, claims=claims, checklist=task.checklist,
                   gaps=list(dict.fromkeys(gaps)), tool_calls=data.calls, paths=data.paths,
                   events=data.events, counts_by_year=data.counts_by_year, edges=data.edges, round=round_number)


def _seed_actions(task: Task, context) -> list[tuple[str, dict]]:
    entities = task.entities
    dates = {key: value for key, value in (("date_from", task.date_from), ("date_to", task.date_to)) if value}
    if task.agent == "document":
        if task.kind == "comparison":
            batches = [entities[index:index + 5] for index in range(0, len(entities), 5)]
            return [("hybrid_search", {"query": task.hints.get("query", task.question), "entities": batch,
                                        "limit": task.hints.get("limit", 20), **dates})
                    for batch in batches[:MAX_TOOL_CALLS_PER_TASK]]
        return [("hybrid_search", {"query": task.hints.get("query", task.question), "entities": entities[:3],
                                    "limit": task.hints.get("limit", 10), **dates})]
    if task.agent == "hybrid" and task.kind == "comparison":
        batches = [entities[index:index + 5] for index in range(0, len(entities), 5)]
        actions = [("hybrid_search", {"query": task.hints.get("query", task.question), "entities": batch,
                                       "limit": task.hints.get("limit", 20), **dates})
                   for batch in batches[:MAX_TOOL_CALLS_PER_TASK - min(2, len(entities))]]
        actions.extend(("graph_search", {"entity": entity, "query": task.question, **dates})
                       for entity in entities[:2])
        return actions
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


def _execute_tool(context, task, data: RunData, handles: list[str], tool: str, args: dict, allowed: set[str]):
    if tool not in allowed:
        data.calls.append(ToolCallLog(tool=tool, args=args, results=0, ms=0, error="invalid_arguments"))
        return
    if tool == "community_search":
        args = {"query": task.question, "limit": 3, **args}
    args = _inject_task_constraints(task, tool, args)
    result, call_log = run_tool(context.tool_ctx, tool, args)
    data.calls.append(call_log)
    context.tool_calls.append(call_log)
    if result.error:
        data.gaps.append(f"Tool {tool} failed: {result.error}")
        return
    sources, edges, paths, events, community_count = _tool_data(result)
    before = len(handles)
    handles.extend(context.evidence.add_many(sources))
    data.new_sources_last_two_calls.append(len(handles) - before)
    data.new_sources_last_two_calls = data.new_sources_last_two_calls[-2:]
    data.sources.extend(sources)
    data.edges.extend(edges)
    data.paths.extend(paths)
    data.events.extend(events)
    if isinstance(result, TimelineSearchResult):
        data.counts_by_year.update(result.counts_by_year)
    data.community_count += community_count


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


def _research_step(task, data: RunData, context, allowed: set[str]) -> ResearchStep:
    pinned = [key for item in task.checklist if item.met for key in item.evidence_keys]
    if data.paths:
        pinned.extend(key for edge in data.paths[0].edges for key in edge.chunk_ids)
    shown = select_evidence(context.tool_ctx, task.question, data.sources, pinned_keys=pinned,
                            k=SELECT_VIEW_K, token_budget=CONTEXT_BUDGET_RESEARCH)
    evidence = []
    for source in shown:
        handle = context.evidence.handle_of(source.key)
        if handle:
            evidence.append({"handle": handle, "date": source.published_at, "title": source.title,
                             "text": source.text[:150],
                             "mentions_entity": any(name.casefold() in source.text.casefold() for name in task.entities)})
    checklist = [{"id": item.id, "text": item.text, "rule": item.rule, "met": item.met,
                  "needs_judgement": item.rule == "llm" and not item.met} for item in task.checklist]
    tool_names = sorted(allowed)
    if getattr(context.client, "is_mock", False):
        return mock_research_step(task, checklist, evidence, tool_names)
    payload = {"task": task.model_dump(), "checklist": checklist, "evidence": evidence,
               "edges": [f"{edge.source_name} —{edge.type}→ {edge.target_name} (conf {edge.confidence:.2f}, "
                         f"{edge.article_count} articles, {edge.occurred_at or 'undated'})" for edge in data.edges[:15]],
               "calls_made": [{"tool": call.tool, "args": call.args} for call in data.calls],
               "remaining_calls": max(0, MAX_TOOL_CALLS_PER_TASK - len(data.calls)), "tool_names": tool_names}
    try:
        output = context.client.json(role="fast", system=build_system(RESEARCH_STEP_SYSTEM, agent=task.agent),
                                     user=json.dumps(payload, ensure_ascii=False), schema=ResearchStep,
                                     node="agent_research_step")
        return output if isinstance(output, ResearchStep) else ResearchStep.model_validate(output)
    except Exception:
        return ResearchStep(action="finish")


def _finalize(task, data: RunData, context, agent: str) -> list[Claim]:
    claims = []
    path_edges = data.paths[0].edges if data.paths and task.kind in {"multi_hop", "relation"} else []
    if agent in {"graph", "hybrid"}:
        selected_edges = path_edges or (sorted(data.edges, key=lambda edge: -edge.score)[:5]
                                        if task.kind in {"entity_profile", "comparison"} else [])
        for edge in selected_edges:
            if not edge.chunk_ids:
                data.gaps.append(f"No source text found for: {edge.source_name} → {edge.target_name}")
                continue
            claims.append(Claim(
                id=f"{task.id}-edge-{len(claims) + 1}",
                text=edge.description or f"{edge.source_name} {edge.type.lower().replace('_', ' ')} {edge.target_name}",
                claim_type="relationship", task_id=task.id, found_by="graph", source_keys=edge.chunk_ids,
                date=edge.occurred_at,
                edge={"source": edge.source_name, "type": edge.type, "target": edge.target_name},
            ))
    needs_facts = agent in {"document", "hybrid"} or (agent == "graph" and task.kind in {"entity_profile", "comparison", "global"})
    if needs_facts and data.sources:
        pinned = [key for item in task.checklist if item.met for key in item.evidence_keys]
        if data.paths:
            pinned.extend(key for edge in data.paths[0].edges for key in edge.chunk_ids)
        shown = select_evidence(context.tool_ctx, task.question, data.sources, pinned_keys=pinned,
                                k=SELECT_VIEW_K, token_budget=CONTEXT_BUDGET_RESEARCH)
        prompt_sources = [{"handle": context.evidence.handle_of(source.key), "text": source.text,
                           "title": source.title, "date": source.published_at}
                          for source in shown if context.evidence.handle_of(source.key)]
        if getattr(context.client, "is_mock", False):
            output = mock_research_finalize(task.question, prompt_sources, task.entities)
        else:
            try:
                output = context.client.json(
                    role="fast", system=build_system(RESEARCH_FINALIZE_SYSTEM),
                    user=json.dumps({"task": task.model_dump(), "sources": prompt_sources}, ensure_ascii=False),
                    schema=FinalizeOutput, node="agent_research_finalize",
                )
                if not isinstance(output, FinalizeOutput):
                    output = FinalizeOutput.model_validate(output)
            except Exception:
                output = mock_research_finalize(task.question, prompt_sources, task.entities)
        for item in output.claims:
            source_keys = context.evidence.keys_for(item.handles)
            if not source_keys:
                continue
            claim_type = item.claim_type if agent == "document" else "fact"
            claims.append(Claim(id=f"{task.id}-fact-{len(claims) + 1}", text=item.text,
                                claim_type=claim_type, task_id=task.id, found_by=agent,
                                source_keys=source_keys, date=item.date))
        data.gaps.extend(output.gaps)
    elif data.sources and not claims:
        for index, source in enumerate(data.sources[:3], start=1):
            sentence = _fallback_sentence(source.text, task.entities)
            if sentence:
                claims.append(Claim(id=f"{task.id}-fallback-{index}", text=sentence,
                                    claim_type="fact", task_id=task.id, found_by=agent,
                                    source_keys=[source.key]))
    return claims


def _fallback_sentence(text: str, entities: list[str]) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return next((sentence for sentence in sentences if any(name.casefold() in sentence.casefold() for name in entities)),
                sentences[0] if sentences and sentences[0] else "")


def _required_met(task: Task) -> bool:
    return all(item.met for item in task.checklist if item.required)


def _recent_new_source_counts(data: RunData) -> list[int]:
    return list(data.new_sources_last_two_calls)


def _code_followup(task: Task, data: RunData):
    if task.agent == "graph":
        path_item = next((item for item in task.checklist if item.rule == "path_found" and not item.met), None)
        if path_item and len(task.entities) >= 2:
            previous_hops = max((call.args.get("max_hops", 0) for call in data.calls if call.tool == "path_search"),
                                default=PATH_DEFAULT_HOPS)
            if previous_hops < PATH_MAX_HOPS:
                return "path_search", {"source": task.entities[0], "target": task.entities[1],
                                        "max_hops": previous_hops + 1, "k": 3}
        evidence_item = next((item for item in task.checklist if item.rule == "evidence_per_hop" and not item.met), None)
        if evidence_item and data.paths:
            edge = next((edge for edge in data.paths[0].edges if not edge.chunk_ids), None)
            if edge:
                return "graph_search", {"entity": edge.source_name, "query": task.question, "hops": 1}
    if task.agent == "document":
        missing_sources = next((item for item in task.checklist if item.rule.startswith("min_sources:") and not item.met), None)
        if missing_sources:
            return "hybrid_search", {"query": task.hints.get("query", task.question),
                                     "entities": task.entities[:3], "limit": 20}
    return None


def _inject_task_constraints(task: Task, tool: str, args: dict) -> dict:
    args = dict(args)
    if tool in {"hybrid_search", "graph_search", "path_search", "timeline_search"}:
        if task.date_from:
            args["date_from"] = task.date_from
        if task.date_to:
            args["date_to"] = task.date_to
    if tool == "path_search" and "max_hops" in args:
        args["max_hops"] = min(max(int(args["max_hops"]), 1), PATH_MAX_HOPS)
    if tool == "hybrid_search":
        args = {key: value for key, value in args.items()
                if key in {"query", "date_from", "date_to", "entities", "limit"}}
        args.setdefault("query", task.question)
        args["entities"] = [str(name) for name in args.get("entities") or []][:5]
        limit = args.get("limit")
        args["limit"] = limit if isinstance(limit, int) and not isinstance(limit, bool) else 20
    return args


def _run_timeline(task: Task, context, round_number: int) -> Finding:
    batches = [task.entities[index:index + 5] for index in range(0, len(task.entities), 5)]
    sources_by_key = {}
    events_by_id = {}
    call_logs = []
    gaps = []
    total_available = 0
    for entities in batches:
        args = {"entities": entities, "limit": task.hints.get("limit", 25)}
        args.update({key: value for key, value in (("date_from", task.date_from), ("date_to", task.date_to)) if value})
        result, call_log = run_tool(context.tool_ctx, "timeline_search", args)
        call_logs.append(call_log)
        context.tool_calls.append(call_log)
        if result.error:
            gaps.append(f"Tool timeline_search failed: {result.error}")
            continue
        total_available += result.total_available
        sources_by_key.update({source.key: source for source in result.items})
        for event in result.events:
            previous = events_by_id.get(event.id)
            if previous is None:
                events_by_id[event.id] = event
            else:
                events_by_id[event.id] = previous.model_copy(update={
                    "source_keys": list(dict.fromkeys(previous.source_keys + event.source_keys)),
                    "who": list(dict.fromkeys(previous.who + event.who)),
                })
    if not call_logs or not sources_by_key and not events_by_id:
        return Finding(task_id=task.id, agent="timeline", claims=[], checklist=task.checklist,
                       gaps=gaps or ["Timeline search requires at least one indexed entity."],
                       tool_calls=call_logs, round=round_number)
    sources = list(sources_by_key.values())
    events = sorted(events_by_id.values(), key=lambda event: (event.date, event.id))
    context.evidence.add_many(sources)
    counts_by_year = {}
    for event in events:
        year = event.date[:4]
        counts_by_year[year] = counts_by_year.get(year, 0) + 1
    data = RunData(sources=sources, events=events, counts_by_year=counts_by_year,
                   date_from=date.fromisoformat(task.date_from) if task.date_from else None,
                   date_to=date.fromisoformat(task.date_to) if task.date_to else None)
    apply_rules(task, data, context.tool_ctx)
    claims = [Claim(id=f"{task.id}-event-{index}", text=f"{event.date}: {event.what}", claim_type="event",
                    task_id=task.id, found_by="timeline", source_keys=event.source_keys, date=event.date)
              for index, event in enumerate(events, start=1) if event.source_keys]
    if task.date_from and task.date_to:
        start_year, end_year = int(task.date_from[:4]), int(task.date_to[:4])
        gaps.extend(f"No events found for {year}" for year in range(start_year, end_year + 1)
                    if counts_by_year.get(str(year), 0) == 0)
    if total_available > len(events):
        gaps.append(f"{total_available - len(events)} more events not listed")
    return Finding(task_id=task.id, agent="timeline", claims=claims, checklist=task.checklist, gaps=gaps,
                   tool_calls=call_logs, events=events, counts_by_year=counts_by_year,
                   round=round_number)