from datetime import date
import json
import re

from pydantic import BaseModel, Field, ValidationError

from api.agents.checklists import build_checklist
from api.agents.context import emit, request_context_from_config
from api.agents.limits import MAX_TASKS
from api.agents.mocks import mock_planner
from api.agents.prompts import PLANNER_SYSTEM, build_system
from api.agents.types import Plan, PlannedTask, Task
from api.tools.entities import link_entities


_GRAPH_KINDS = {"entity_profile", "relation", "multi_hop", "global"}


def planner_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    names = state.get("entities", [])
    entity_refs = []
    for name in names:
        match = next(iter(link_entities(context.tool_ctx, name, limit=1)), None)
        if match:
            entity_refs.append({"name": match.name, "type": match.type, "description": match.description})
    original_question = state.get("original_question") or state["standalone_question"]
    payload = {"question": original_question, "standalone_question": state["standalone_question"],
               "comparison": state.get("comparison", False), "temporal": state.get("temporal", False),
               "causal": state.get("causal", False), "entities": entity_refs or names,
               "date_from": state.get("date_from"), "date_to": state.get("date_to"),
               "assumptions": state.get("assumptions", []), "today": context.tool_ctx.today.isoformat(),
               "escalated": state.get("escalated", False)}
    try:
        if getattr(context.client, "is_mock", False):
            output = mock_planner(state["standalone_question"], entities=names,
                                  date_from=state.get("date_from"), date_to=state.get("date_to"))
        else:
            output = context.client.json(role="strong", system=build_system(PLANNER_SYSTEM),
                                         user=json.dumps(payload, ensure_ascii=False), schema=Plan,
                                         node="agent_planner")
        if not isinstance(output, Plan):
            output = Plan.model_validate(output)
    except Exception:
        output = mock_planner(state["standalone_question"], entities=names,
                              date_from=state.get("date_from"), date_to=state.get("date_to"))

    planned = list(output.tasks)
    if state.get("comparison") and not any(item.kind == "comparison" for item in planned):
        planned.append(PlannedTask(question=original_question, kind="comparison", entities=names))
    if state.get("temporal") and not any(item.kind == "temporal" for item in planned):
        planned.append(PlannedTask(question=f"Build a chronological timeline of: {original_question}",
                                   kind="temporal", entities=names))
    if state.get("causal") and not any(item.kind == "causal" for item in planned):
        planned.append(PlannedTask(question=f"Does the archive show a causal effect or only parallel reporting? {original_question}",
                                   kind="causal", entities=names))
    priority = {"temporal": 0, "comparison": 1, "causal": 2}
    planned.sort(key=lambda item: priority.get(item.kind, 3))
    canonical_names = {name.casefold(): name for name in names}
    tasks = []
    seen = set()
    for candidate in planned:
        if len(tasks) >= MAX_TASKS:
            break
        filtered_entities = [canonical_names[name.casefold()] for name in candidate.entities
                             if name.casefold() in canonical_names]
        if not filtered_entities and candidate.kind != "lookup":
            filtered_entities = list(names)
        kind = candidate.kind
        if kind in {"relation", "multi_hop"} and len(filtered_entities) < 2:
            kind = "entity_profile"
        if kind == "causal" and not filtered_entities:
            filtered_entities = list(names)
        key = (kind, tuple(sorted(name.casefold() for name in filtered_entities)),
               candidate.question.casefold() if kind == "lookup" else "")
        if key in seen:
            continue
        seen.add(key)

        inherited_from = state.get("date_from")
        inherited_to = state.get("date_to")
        task_start, task_end = _task_dates(candidate, inherited_from, inherited_to)
        agent = _agent_for(kind)
        task_id = f"t{len(tasks) + 1}"
        tasks.append(Task(
            id=task_id, question=candidate.question, kind=kind, agent=agent, entities=filtered_entities,
            date_from=task_start, date_to=task_end,
            checklist=build_checklist(task_id, kind, filtered_entities, candidate.extra_checklist),
        ))
    if not tasks:
        fallback = mock_planner(state["standalone_question"], entities=names,
                                date_from=state.get("date_from"), date_to=state.get("date_to"))
        for candidate in fallback.tasks[:MAX_TASKS]:
            kind = candidate.kind
            if kind in {"relation", "multi_hop"} and len(names) < 2:
                kind = "entity_profile"
            task_id = f"t{len(tasks) + 1}"
            agent = _agent_for(kind)
            tasks.append(Task(id=task_id, question=candidate.question, kind=kind, agent=agent,
                              entities=list(names), date_from=state.get("date_from"), date_to=state.get("date_to"),
                              checklist=build_checklist(task_id, kind, list(names))))
    emit(context, "plan", {"tasks": [task.model_dump() for task in tasks], "reused": False})
    return {"plan": tasks, "gap_round": state.get("gap_round", 0)}


def _agent_for(kind: str) -> str:
    # comparison stays a task kind (checklist, per-entity queries); the Document agent runs it.
    return "timeline" if kind == "temporal" else "graph" if kind in _GRAPH_KINDS else "document"


def fan_out(state: dict):
    from langgraph.types import Send

    return [Send("research", {"task": task, "round": state.get("gap_round", 0)}) for task in state.get("plan", [])]


def _task_dates(candidate: PlannedTask, inherited_from: str | None, inherited_to: str | None):
    if candidate.date_from is None and candidate.date_to is None:
        return inherited_from, inherited_to
    try:
        start = date.fromisoformat(candidate.date_from) if candidate.date_from else None
        end = date.fromisoformat(candidate.date_to) if candidate.date_to else None
        question_start = date.fromisoformat(inherited_from) if inherited_from else None
        question_end = date.fromisoformat(inherited_to) if inherited_to else None
        if start and question_start and start < question_start:
            return inherited_from, inherited_to
        if end and question_end and end > question_end:
            return inherited_from, inherited_to
        if start and end and start > end:
            return inherited_from, inherited_to
        return start.isoformat() if start else inherited_from, end.isoformat() if end else inherited_to
    except ValueError:
        return inherited_from, inherited_to