from typing import Literal

from pydantic import BaseModel, Field, field_validator

from api.tools.types import EventRef, PathResult


TaskKind = Literal["entity_profile", "relation", "multi_hop", "comparison", "temporal", "causal", "global", "lookup"]
AgentName = Literal["graph", "document", "hybrid", "timeline"]


class ChecklistItem(BaseModel):
    id: str
    text: str
    rule: str
    required: bool = True
    met: bool = False
    evidence_keys: list[str] = Field(default_factory=list)


class Task(BaseModel):
    id: str
    question: str
    kind: TaskKind
    agent: AgentName
    entities: list[str]
    date_from: str | None = None
    date_to: str | None = None
    checklist: list[ChecklistItem]
    hints: dict = Field(default_factory=dict)


class Claim(BaseModel):
    id: str
    text: str
    claim_type: Literal["fact", "relationship", "event", "causal"]
    task_id: str
    found_by: AgentName
    source_keys: list[str]
    date: str | None = None
    strength: Literal["multi_source", "single_source"] = "single_source"
    edge: dict | None = None
    flag: Literal["ok", "hedge", "unsupported"] = "ok"
    evidence_tools: list[str] = Field(default_factory=list)


class ToolCallLog(BaseModel):
    tool: str
    args: dict
    results: int
    ms: int
    error: str | None = None


class Finding(BaseModel):
    task_id: str
    agent: AgentName
    claims: list[Claim]
    checklist: list[ChecklistItem]
    gaps: list[str]
    tool_calls: list[ToolCallLog]
    paths: list[PathResult] = Field(default_factory=list)
    events: list[EventRef] = Field(default_factory=list)
    counts_by_year: dict[str, int] = Field(default_factory=dict)
    edges: list = Field(default_factory=list)
    round: int = 0
    decisions: list[dict] = Field(default_factory=list)
    retrieved_keys: list[str] = Field(default_factory=list)


class Challenge(BaseModel):
    claim_id: str
    verdict: Literal["contradicts", "alternative_explanation", "weakens", "none_found"]
    evidence_keys: list[str]
    note: str
    searches_run: int


class Review(BaseModel):
    ready: bool
    unmet: list[str]
    claim_flags: dict[str, str]
    notes: list[str] = Field(default_factory=list)


class Verification(BaseModel):
    faithfulness: float
    invalid_citations: list[int]
    unsupported_claims: list[str]
    checked_claims: int


class IntentOutput(BaseModel):
    standalone_question: str
    assumptions: list[str] = Field(default_factory=list)
    route: Literal["chitchat", "simple", "complex"]
    simple_kind: Literal["entity", "relation", "path", "global"] | None = None
    entities: list[str] = Field(default_factory=list)
    temporal: bool = False
    time_expression: str | None = None
    requested_format: Literal["default", "table", "bullets", "brief", "detailed"] = "default"
    is_claim: bool = False
    causal: bool = False
    comparison: bool = False


class PlannedTask(BaseModel):
    question: str
    kind: TaskKind
    entities: list[str] = Field(default_factory=list)
    date_from: str | None = None
    date_to: str | None = None
    extra_checklist: list[str] = Field(default_factory=list, max_length=2)

    @field_validator("extra_checklist", mode="before")
    @classmethod
    def _truncate_extra_checklist(cls, value):
        return value[:2] if isinstance(value, list) else value


class Plan(BaseModel):
    tasks: list[PlannedTask]


class SummarizeClaim(BaseModel):
    text: str
    handles: list[str]


class SummarizeOutput(BaseModel):
    claims: list[SummarizeClaim] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ChecklistUpdate(BaseModel):
    id: str
    met: bool
    evidence_handles: list[str] = Field(default_factory=list)


class ResearchStep(BaseModel):
    checklist_updates: list[ChecklistUpdate] = Field(default_factory=list)
    action: Literal["graph_search", "path_search", "hybrid_search", "community_search", "timeline_search", "finish"]
    args: dict = Field(default_factory=dict)
    gap_id: str | None = None
    reason: str = ""


class FinalClaim(BaseModel):
    text: str
    claim_type: Literal["fact", "causal"]
    handles: list[str]
    date: str | None = None


class FinalizeOutput(BaseModel):
    claims: list[FinalClaim] = Field(default_factory=list, max_length=12)
    gaps: list[str] = Field(default_factory=list)
    checklist_updates: list[ChecklistUpdate] = Field(default_factory=list)


class TimelineGapSearch(BaseModel):
    gap_id: str
    tool: Literal["hybrid_search", "graph_search", "path_search"]
    query: str
    entities: list[str] = Field(default_factory=list, max_length=5)
    source: str | None = None
    target: str | None = None


class TimelineGapPlan(BaseModel):
    searches: list[TimelineGapSearch] = Field(default_factory=list, max_length=2)


class TimelineGapEvent(BaseModel):
    date: str
    what: str
    who: list[str] = Field(default_factory=list)
    handles: list[str] = Field(default_factory=list)


class TimelineGapExtraction(BaseModel):
    events: list[TimelineGapEvent] = Field(default_factory=list, max_length=8)


class SkepticQuery(BaseModel):
    claim_id: str
    purpose: Literal["contradiction", "alternative_cause", "qualification"]
    query: str


class SkepticPlan(BaseModel):
    queries: list[SkepticQuery] = Field(default_factory=list)
    graph_entity: str | None = None
    alt_path: dict | None = None


class SkepticVerdict(BaseModel):
    claim_id: str
    verdict: Literal["contradicts", "alternative_explanation", "weakens", "none_found"]
    evidence_handles: list[str] = Field(default_factory=list)
    note: str = ""


class SkepticVerdicts(BaseModel):
    challenges: list[SkepticVerdict] = Field(default_factory=list)


class ClaimFlag(BaseModel):
    claim_id: str
    flag: Literal["ok", "hedge", "unsupported"]


class ReviewFollowup(BaseModel):
    task_id: str = Field(min_length=2, max_length=32)
    question: str = Field(min_length=8, max_length=500)
    reason: str = Field(default="", max_length=200)


class ReviewJudgement(BaseModel):
    claim_flags: list[ClaimFlag] = Field(default_factory=list)
    review_notes: list[str] = Field(default_factory=list, max_length=8)
    followups: list[ReviewFollowup] = Field(default_factory=list, max_length=2)