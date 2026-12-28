from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, TypedDict

from api.tools.models import ModelProvider, default_models
from api.tools.types import Source


ERROR_CODES = frozenset({"invalid_arguments", "index_not_ready", "entity_not_found", "internal_error"})


@dataclass(frozen=True)
class ToolContext:
    database_path: Path
    worker: object | None
    settings: dict[str, str]
    today: date
    models: ModelProvider = field(default_factory=default_models)


class ChunkRow(TypedDict):
    chunk_id: str
    article_id: str
    position: int
    text: str
    title: str
    publisher: str | None
    url: str | None
    published_at: str | None


def load_chunks(connection: sqlite3.Connection, chunk_ids: list[str]) -> dict[str, ChunkRow]:
    chunks: dict[str, ChunkRow] = {}
    unique_ids = list(dict.fromkeys(chunk_ids))
    for offset in range(0, len(unique_ids), 500):
        batch = unique_ids[offset:offset + 500]
        if not batch:
            continue
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            "SELECT c.id AS chunk_id, c.article_id, c.position, c.text, a.title, a.publisher, a.url, a.published_at "
            "FROM chunks c JOIN articles a ON a.id = c.article_id "
            f"WHERE c.id IN ({placeholders}) AND a.status = 'completed' AND a.deletion_requested = 0",
            batch,
        ).fetchall()
        chunks.update({row["chunk_id"]: dict(row) for row in rows})
    return chunks


def to_source(row: ChunkRow, scores: dict[str, float]) -> Source:
    return Source(
        key=row["chunk_id"],
        type="archive",
        chunk_id=row["chunk_id"],
        article_id=row["article_id"],
        title=row["title"],
        url=row["url"],
        publisher=row["publisher"],
        published_at=row["published_at"],
        text=row["text"],
        scores=scores,
    )