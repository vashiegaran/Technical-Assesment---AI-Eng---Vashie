import json

from api.agents.limits import ENTITY_MIN_SCORE, LINK_MAX_NGRAM
from api.db import read_connection
from api.ingest.entities import normalize_name
from api.tools.common import ToolContext
from api.tools.types import EntityRef


def link_entities(ctx: ToolContext, text: str, limit: int = 5) -> list[EntityRef]:
    if not isinstance(text, str) or not text.strip() or isinstance(limit, bool) or limit < 1:
        return []

    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            "SELECT id, name, normalized_name, type, description, aliases, pagerank, community_id, wikidata_id "
            "FROM entities"
        ).fetchall()
        communities = {row["id"]: row["title"] for row in connection.execute("SELECT id, title FROM communities")}

    entities = {row["id"]: row for row in rows}
    lookup: dict[str, tuple[str, str]] = {}
    for row in rows:
        try:
            aliases = json.loads(row["aliases"]) if row["aliases"] else []
        except (TypeError, ValueError):
            aliases = []
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            aliases = []
        for value, match in [(row["normalized_name"], "exact"),
                             *((normalize_name(alias), "alias") for alias in aliases)]:
            if not value:
                continue
            previous = lookup.get(value)
            if previous is None:
                lookup[value] = (row["id"], match)
                continue
            if previous[0] == row["id"] and match == "alias":
                lookup[value] = (row["id"], "alias")
                continue
            previous_row = entities[previous[0]]
            previous_rank = (previous[1] == "exact", previous_row["pagerank"])
            candidate_rank = (match == "exact", row["pagerank"])
            if candidate_rank > previous_rank:
                lookup[value] = (row["id"], match)

    tokens = normalize_name(text).split()
    if not tokens:
        return []

    found: list[EntityRef] = []
    used_positions: set[int] = set()
    max_ngram = min(LINK_MAX_NGRAM, len(tokens))
    for length in range(max_ngram, 0, -1):
        for start in range(0, len(tokens) - length + 1):
            positions = set(range(start, start + length))
            if used_positions & positions:
                continue
            key = " ".join(tokens[start:start + length])
            resolved = lookup.get(key)
            if resolved is None:
                continue
            entity_id, match = resolved
            row = entities[entity_id]
            found.append(_to_entity_ref(row, match, communities))
            used_positions.update(positions)

    if len(found) < limit:
        worker = ctx.worker
        try:
            ready = worker is not None and worker.status().get("ready")
            if ready:
                hits = worker.search_derived(text, kind="entity", mode="dense", limit=10)
                linked_ids = {entity.id for entity in found}
                for hit in hits:
                    score = float(hit.get("score", 0.0))
                    entity_id = str(hit.get("id", ""))
                    row = entities.get(entity_id)
                    if row is None or entity_id in linked_ids or score < ENTITY_MIN_SCORE:
                        continue
                    found.append(_to_entity_ref(row, "vector", communities, score))
                    linked_ids.add(entity_id)
                    if len(found) >= limit:
                        break
        except (RuntimeError, ValueError, TypeError, AttributeError):
            pass

    priority = {"exact": 0, "alias": 1, "vector": 2}
    found.sort(key=lambda entity: (priority[entity.match], -entity.match_score, -entity.pagerank))
    return found[:limit]


def resolve_entity_name(ctx: ToolContext, name: str) -> EntityRef | None:
    matches = link_entities(ctx, name, limit=1)
    return matches[0] if matches else None


def resolve_entity_family(ctx: ToolContext, name: str) -> EntityRef | None:
    normalized = normalize_name(name)
    if len(normalized) < 3:
        return None
    with read_connection(ctx.database_path) as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT id, name, normalized_name, type, description, aliases, pagerank, community_id, wikidata_id "
            "FROM entities WHERE type = 'COMPANY' AND normalized_name LIKE ? "
            "ORDER BY pagerank DESC, length(normalized_name) LIMIT 1", (f"{normalized} %",)).fetchone()
    return _to_entity_ref(row, "alias", {}) if row else None


def _to_entity_ref(row, match: str, communities: dict, match_score: float = 1.0) -> EntityRef:
    try:
        aliases = json.loads(row["aliases"]) if row["aliases"] else []
    except (TypeError, ValueError):
        aliases = []
    if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
        aliases = []
    return EntityRef(
        id=row["id"], name=row["name"], type=row["type"], description=row["description"],
        aliases=aliases, pagerank=row["pagerank"], community_id=row["community_id"],
        community_title=communities.get(row["community_id"]), wikidata_id=row["wikidata_id"],
        match=match, match_score=match_score,
    )