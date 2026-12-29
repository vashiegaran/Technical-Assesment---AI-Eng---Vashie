from typing import Literal

from pydantic import BaseModel, Field

from api.tools.types import EventRef, PathResult


TaskKind = Literal["entity_profile", "relation", "multi_hop", "comparison", "temporal", "causal", "global"]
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


class Challenge(BaseModel):
    claim_id: str
    verdict: Literal["contradicts", "alternative_explanation", "weakens", "none_found"]
    evidence_keys: list[str]
    note: str
    searches_run: int


class Review(BaseModel):
    ready: bool
    unmet: list[str]
    gap_tasks: list[Task]
    claim_flags: dict[str, str]


class Verification(BaseModel):
    faithfulness: float
    invalid_citations: list[int]
    unsupported_claims: list[str]
    checked_claims: int


class IntentOutput(BaseModel):
    reasoning: str = ""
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


class Plan(BaseModel):
    reasoning: str = ""
    tasks: list[PlannedTask]


class SummarizeClaim(BaseModel):
    text: str
    handles: list[str]


class SummarizeOutput(BaseModel):
    reasoning: str = ""
    claims: list[SummarizeClaim] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ChecklistUpdate(BaseModel):
    id: str
    met: bool
    evidence_handles: list[str] = Field(default_factory=list)


class ResearchStep(BaseModel):
    reasoning: str = ""
    checklist_updates: list[ChecklistUpdate] = Field(default_factory=list)
    action: Literal["graph_search", "path_search", "hybrid_search", "community_search", "finish"]
    args: dict = Field(default_factory=dict)


class FinalClaim(BaseModel):
    text: str
    claim_type: Literal["fact", "causal"]
    handles: list[str]
    date: str | None = None


class FinalizeOutput(BaseModel):
    reasoning: str = ""
    claims: list[FinalClaim] = Field(default_factory=list, max_length=8)
    gaps: list[str] = Field(default_factory=list)


class SkepticQuery(BaseModel):
    claim_id: str
    purpose: Literal["contradiction", "alternative_cause", "qualification"]
    query: str


class SkepticPlan(BaseModel):
    reasoning: str = ""
    queries: list[SkepticQuery] = Field(default_factory=list)
    graph_entity: str | None = None
    alt_path: dict | None = None


class SkepticVerdict(BaseModel):
    claim_id: str
    verdict: Literal["contradicts", "alternative_explanation", "weakens", "none_found"]
    evidence_handles: list[str] = Field(default_factory=list)
    note: str


class SkepticVerdicts(BaseModel):
    reasoning: str = ""
    challenges: list[SkepticVerdict] = Field(default_factory=list)


class ClaimFlag(BaseModel):
    claim_id: str
    flag: Literal["ok", "hedge", "unsupported"]
    note: str


class GapQuery(BaseModel):
    task_id: str
    query: str


class ReviewJudgement(BaseModel):
    reasoning: str = ""
    claim_flags: list[ClaimFlag] = Field(default_factory=list)
    gap_queries: list[GapQuery] = Field(default_factory=list)