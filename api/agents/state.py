from operator import add
from typing import Annotated, Literal, TypedDict

from api.agents.types import Challenge, ChecklistItem, Claim, Finding, Review, Task, Verification
from api.tools.types import PathResult, Source


class AgentState(TypedDict, total=False):
    request_id: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    question: str
    history: list[dict]
    original_question: str
    standalone_question: str
    assumptions: list[str]
    route: Literal["chitchat", "simple", "complex"]
    simple_kind: Literal["entity", "relation", "path", "global"] | None
    entities: list[str]
    unlinked_entities: list[str]
    temporal: bool
    comparison: bool
    causal: bool
    date_from: str | None
    date_to: str | None
    requested_format: Literal["default", "table", "bullets", "brief", "detailed"]
    is_claim: bool
    needs_skeptic: bool
    escalated: bool
    context: list[Source]
    simple_paths: list[PathResult]
    simple_graph_edges: list
    simple_evidence_handles: list[str]
    plan: list[Task]
    gap_round: int
    merged_checklists: list[ChecklistItem]
    skeptic_targets: list[str]
    findings: Annotated[list[Finding], add]
    claims: list[Claim]
    challenges: list[Challenge]
    review: Review | None
    review_round: int
    review_followup_tasks: list[Task]
    sources: list[Source]
    answer: str
    answer_summary: str
    answer_mode: Literal["llm", "demo", "fallback"]
    gaps: list[str]
    verification: Verification | None
    subgraph: dict | None
    timeline: dict | None
    error: str | None