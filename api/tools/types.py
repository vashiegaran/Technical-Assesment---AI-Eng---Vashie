from typing import Literal

from pydantic import BaseModel, Field


class Source(BaseModel):
    key: str
    type: Literal["archive", "community"]
    chunk_id: str | None = None
    article_id: str | None = None
    community_id: int | None = None
    title: str
    url: str | None = None
    publisher: str | None = None
    published_at: str | None = None
    text: str
    scores: dict[str, float] = Field(default_factory=dict)
    undated: bool = False
    n: int | None = None


class EntityRef(BaseModel):
    id: str
    name: str
    type: str
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)
    pagerank: float = 0.0
    community_id: int | None = None
    community_title: str | None = None
    wikidata_id: str | None = None
    match: Literal["exact", "alias", "vector"] = "exact"
    match_score: float = 1.0


class EdgeRef(BaseModel):
    source_id: str
    target_id: str
    source_name: str
    target_name: str
    type: str
    description: str | None = None
    confidence: float
    weight: int
    article_count: int
    occurred_at: str | None = None
    undated: bool = False
    origin: Literal["archive", "wikidata"] = "archive"
    chunk_ids: list[str] = Field(default_factory=list)
    score: float = 0.0
    on_path: bool = False


class PathResult(BaseModel):
    nodes: list[EntityRef]
    edges: list[EdgeRef]
    hops: int
    score: float


class EventRef(BaseModel):
    id: str
    date: str
    precision: Literal["day", "month", "year"]
    what: str
    who: list[str]
    importance: int
    source_count: int
    article_count: int
    source_keys: list[str]
    score: float


class ToolResultBase(BaseModel):
    tool: str
    error: str | None = None
    note: str | None = None
    truncated: bool = False
    total_available: int = 0
    elapsed_ms: int = 0


class HybridSearchResult(ToolResultBase):
    items: list[Source] = Field(default_factory=list)


class GraphSearchResult(ToolResultBase):
    entity: EntityRef | None = None
    edges: list[EdgeRef] = Field(default_factory=list)
    evidence: list[Source] = Field(default_factory=list)


class PathSearchResult(ToolResultBase):
    source: EntityRef | None = None
    target: EntityRef | None = None
    paths: list[PathResult] = Field(default_factory=list)
    evidence: list[Source] = Field(default_factory=list)


class CommunitySearchResult(ToolResultBase):
    items: list[Source] = Field(default_factory=list)


class TimelineSearchResult(ToolResultBase):
    events: list[EventRef] = Field(default_factory=list)
    counts_by_year: dict[str, int] = Field(default_factory=dict)
    items: list[Source] = Field(default_factory=list)