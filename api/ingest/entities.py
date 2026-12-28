import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from api.config import DATABASE_PATH
from api.db import write_transaction


class EntityConflictError(ValueError):
    pass


ENTITY_TYPES = frozenset({
    "COMPANY", "PERSON", "PRODUCT", "TECHNOLOGY", "ORGANIZATION", "LOCATION", "EVENT", "POLICY"
})


def normalize_name(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    unaccented = "".join(character for character in decomposed if not unicodedata.combining(character))
    return " ".join(re.sub(r"[^\w&-]+", " ", unaccented).split())


def resolve_entity(
    name: str,
    entity_type: str,
    *,
    wikidata_id: str | None = None,
    aliases: tuple[str, ...] = (),
    database_path: Path = DATABASE_PATH,
) -> str:
    key = normalize_name(name)
    if not key:
        raise ValueError("Entity name must not be empty after normalization.")
    if entity_type not in ENTITY_TYPES:
        raise ValueError("Entity type is not supported.")
    if wikidata_id is not None and not re.fullmatch(r"Q[1-9][0-9]*", wikidata_id):
        raise ValueError("Wikidata ID must be a canonical QID.")
    alias_names = [alias.strip() for alias in aliases if normalize_name(alias)]
    keys = {key, *(normalize_name(alias) for alias in alias_names)}

    with write_transaction(database_path) as connection:
        if wikidata_id:
            match = connection.execute(
                "SELECT id FROM entities WHERE wikidata_id = ?", (wikidata_id,)
            ).fetchone()
            if match:
                return match["id"]

        candidates = []
        for row in connection.execute("SELECT id, normalized_name, type, wikidata_id, aliases FROM entities"):
            stored_aliases = json.loads(row["aliases"]) if row["aliases"] else []
            if not isinstance(stored_aliases, list) or not all(isinstance(item, str) for item in stored_aliases):
                raise ValueError("Stored entity aliases must be a JSON array of strings.")
            if keys & {row["normalized_name"], *(normalize_name(alias) for alias in stored_aliases)}:
                candidates.append(row)

        if candidates:
            if len(candidates) != 1:
                raise EntityConflictError("Multiple entities match the supplied names.")
            match = candidates[0]
            if match["type"] != entity_type or (wikidata_id and match["wikidata_id"] != wikidata_id):
                raise EntityConflictError("Matching entity has an incompatible type or Wikidata ID.")
            return match["id"]

        entity_id = str(uuid4())
        connection.execute(
            "INSERT INTO entities (id, name, normalized_name, type, wikidata_id, aliases) VALUES (?, ?, ?, ?, ?, ?)",
            (entity_id, name.strip(), key, entity_type, wikidata_id, json.dumps(alias_names)),
        )
        return entity_id