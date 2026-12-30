from dataclasses import dataclass, field
from datetime import date
import re

from api.agents.dates import parse_iso_prefix, years_between
from api.agents.types import ChecklistItem, Task, TaskKind
from api.db import read_connection
from api.ingest.entities import normalize_name
from api.tools.common import ToolContext
from api.tools.types import EdgeRef, EventRef, PathResult, Source


@dataclass
class RunData:
    sources: list[Source] = field(default_factory=list)
    paths: list[PathResult] = field(default_factory=list)
    edges: list[EdgeRef] = field(default_factory=list)
    events: list[EventRef] = field(default_factory=list)
    counts_by_year: dict[str, int] = field(default_factory=dict)
    calls: list = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    new_sources_last_two_calls: list[int] = field(default_factory=list)
    community_count: int = 0
    date_from: date | None = None
    date_to: date | None = None
    source_tools: dict[str, set[str]] = field(default_factory=dict)
    consumed_keys: set[str] = field(default_factory=set)
    timeline_total: int = 0
    decisions: list[dict] = field(default_factory=list)
    followups: set[str] = field(default_factory=set)
    actions: int = 0


def build_checklist(task_id: str, kind: TaskKind, entities: list[str], extras=()) -> list[ChecklistItem]:
    items: list[tuple[str, str, bool]]
    if kind == "entity_profile":
        items = [("what it is", "llm", True), ("main activities or products", "llm", True),
                 ("at least 1 archive source", "min_sources:1", True)]
    elif kind == "relation":
        items = [("relationship between the entities", "path_found", True),
                 ("supporting evidence", "evidence_per_hop", True), ("at least 1 archive source", "min_sources:1", True)]
    elif kind == "multi_hop":
        items = [("connecting path found", "path_found", True), ("evidence for each hop", "evidence_per_hop", True),
                 ("at least 2 sources", "min_sources:2", True)]
    elif kind == "comparison":
        items = [(f"facts for {name}", f"entity_covered:{name}", True) for name in entities]
        items.append(("at least 2 sources", "min_sources:2", True))
    elif kind == "temporal":
        items = [("what happened", "has_event", True), ("when (dated)", "has_date", True),
                 ("who was involved", "has_who", True), ("at least 2 sources", "min_sources:2", True),
                 ("covers the requested period", "period_covered", False)]
    elif kind == "causal":
        items = [("mechanism or link", "llm", True), ("supporting evidence", "entity_covered_any", True),
                 ("at least 2 sources", "min_sources:2", True)]
    elif kind == "lookup":
        items = [("relevant statements found", "llm", True), ("at least 2 sources", "min_sources:2", True)]
    else:
        items = [("main themes identified", "communities:2", True),
                 ("at least 1 archive source", "min_sources:1", True)]

    result = [ChecklistItem(id=f"{task_id}.{index}", text=text, rule=rule, required=required)
              for index, (text, rule, required) in enumerate(items, start=1)]
    for extra in list(extras)[:2]:
        result.append(ChecklistItem(id=f"{task_id}.{len(result) + 1}", text=str(extra), rule="llm", required=True))
    return result


def apply_rules(task: Task, run_data: RunData, ctx: ToolContext) -> None:
    archive_sources = [source for source in run_data.sources if source.type == "archive"]
    article_ids = {source.article_id for source in archive_sources if source.article_id is not None}
    for item in task.checklist:
        if item.met or item.rule == "llm":
            continue
        met = False
        evidence_keys: list[str] = []
        if item.rule == "has_date":
            met = any(_TEXT_DATE.search(source.text) for source in run_data.sources) or bool(run_data.events)
            evidence_keys = [source.key for source in run_data.sources if _TEXT_DATE.search(source.text)]
        elif item.rule == "has_who":
            event_keys = [key for event in run_data.events if event.who for key in event.source_keys]
            person_keys = _chunks_with_people(ctx, [source.chunk_id for source in archive_sources if source.chunk_id])
            evidence_keys = list(dict.fromkeys(event_keys + person_keys))
            met = bool(evidence_keys)
        elif item.rule == "has_event":
            met = bool(run_data.events)
            evidence_keys = list(dict.fromkeys(key for event in run_data.events for key in event.source_keys))
        elif item.rule.startswith("min_sources:"):
            count = int(item.rule.split(":", 1)[1])
            met = len(article_ids) >= count
            evidence_keys = [source.key for source in archive_sources
                             if source.article_id in article_ids][:count]
        elif item.rule == "path_found":
            met = bool(run_data.paths)
            if not met and task.kind == "relation" and len(task.entities) >= 2:
                wanted = {normalize_name(name) for name in task.entities[:2]}
                met = any({normalize_name(edge.source_name), normalize_name(edge.target_name)} == wanted
                          for edge in run_data.edges)
            if run_data.paths:
                evidence_keys = list(dict.fromkeys(key for edge in run_data.paths[0].edges for key in edge.chunk_ids))
            elif met:
                evidence_keys = list(dict.fromkeys(key for edge in run_data.edges for key in edge.chunk_ids))
        elif item.rule == "evidence_per_hop":
            if run_data.paths:
                edges = run_data.paths[0].edges
                met = bool(edges) and all(edge.chunk_ids for edge in edges)
                evidence_keys = list(dict.fromkeys(key for edge in edges for key in edge.chunk_ids))
            else:
                met = bool(archive_sources)
                evidence_keys = [source.key for source in archive_sources]
        elif item.rule.startswith("entity_covered:"):
            name = item.rule.split(":", 1)[1]
            evidence_keys = _entity_evidence(task, run_data, name)
            met = bool(evidence_keys)
        elif item.rule == "entity_covered_any":
            for name in task.entities:
                evidence_keys.extend(_entity_evidence(task, run_data, name))
            evidence_keys = list(dict.fromkeys(evidence_keys))
            met = bool(evidence_keys)
        elif item.rule.startswith("communities:"):
            count = int(item.rule.split(":", 1)[1])
            community_sources = [source for source in run_data.sources if source.type == "community"]
            met = len(community_sources) >= count
            evidence_keys = [source.key for source in community_sources[:count]]
        elif item.rule == "period_covered":
            requested_years = years_between(
                date.fromisoformat(task.date_from) if task.date_from else None,
                date.fromisoformat(task.date_to) if task.date_to else None,
            )
            seen_years = set()
            for source in run_data.sources:
                published = parse_iso_prefix(source.published_at)
                if published:
                    seen_years.add(published.year)
            seen_years.update(int(event.date[:4]) for event in run_data.events if event.date[:4].isdigit())
            met = bool(requested_years) and len(set(requested_years) & seen_years) / len(requested_years) >= 0.6
            evidence_keys = [source.key for source in run_data.sources
                             if (published := parse_iso_prefix(source.published_at)) and published.year in seen_years]
            evidence_keys.extend(key for event in run_data.events for key in event.source_keys
                                 if event.date[:4].isdigit() and int(event.date[:4]) in seen_years)
            evidence_keys = list(dict.fromkeys(evidence_keys))

        if met:
            item.met = True
            item.evidence_keys = list(dict.fromkeys(evidence_keys))


def _entity_evidence(task: Task, run_data: RunData, name: str) -> list[str]:
    normalized = normalize_name(name)
    keys = [source.key for source in run_data.sources
            if source.type == "archive" and normalized and normalized in normalize_name(source.text)]
    keys.extend(source.key for source in run_data.sources if source.type == "community"
                and normalized and normalized in normalize_name(source.text))
    keys.extend(edge_chunk for edge in run_data.edges
                if normalized in {normalize_name(edge.source_name), normalize_name(edge.target_name)}
                for edge_chunk in edge.chunk_ids)
    return list(dict.fromkeys(keys))


def _chunks_with_people(ctx: ToolContext, chunk_ids: list[str]) -> list[str]:
    if not chunk_ids:
        return []
    found = []
    unique_ids = list(dict.fromkeys(chunk_ids))
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        for offset in range(0, len(unique_ids), 500):
            batch = unique_ids[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = connection.execute(
                "SELECT DISTINCT ce.chunk_id FROM chunk_entities ce JOIN entities e ON e.id=ce.entity_id "
                f"WHERE ce.chunk_id IN ({placeholders}) AND e.type IN ('PERSON','COMPANY','ORGANIZATION')",
                batch,
            ).fetchall()
            found.extend(row["chunk_id"] for row in rows)
    return found


_TEXT_DATE = re.compile(r"\b(19|20)\d{2}\b|\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b", re.I)