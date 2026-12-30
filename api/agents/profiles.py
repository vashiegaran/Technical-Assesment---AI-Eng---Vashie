"""Research agent profiles. All profiles run the same engine and may use every tool.

A profile only sets the agent's responsibility, its preferred tools and its prompt notes.
"""
from dataclasses import dataclass

from api.agents.prompts import RESEARCH_STEP_SYSTEM, RESEARCH_TOOL_GUIDE, build_system

ALL_TOOLS = ("hybrid_search", "graph_search", "path_search", "community_search", "timeline_search")


@dataclass(frozen=True)
class ResearchProfile:
    name: str
    responsibility: str
    preferred_tools: tuple[str, ...]
    notes: str = ""

    def system_prompt(self) -> str:
        return build_system(
            RESEARCH_STEP_SYSTEM, profile_name=self.name, responsibility=self.responsibility,
            preferred_tools=", ".join(self.preferred_tools), tool_guide=RESEARCH_TOOL_GUIDE, notes=self.notes,
        )


GRAPH = ResearchProfile(
    name="graph",
    responsibility=(
        "Investigate entities and their relationships: connections, multi-hop paths, communities and graph structure. "
        "Judge whether the graph evidence answers the task, and find the missing entity or link when it does not."
    ),
    preferred_tools=("graph_search", "path_search", "community_search"),
    notes=(
        "A relationship that has no supporting article text is weak. When you need article-level evidence to support or "
        "explain a relationship, use hybrid_search."
    ),
)

DOCUMENT = ResearchProfile(
    name="document",
    responsibility=(
        "Answer the task from article content: find the relevant statements, supporting and contradictory evidence and "
        "context, and refine the query when results are thin."
    ),
    preferred_tools=("hybrid_search",),
    notes=(
        "Use graph_search or path_search only when the articles leave a gap about how entities are related, and "
        "timeline_search only when they leave a gap about dates. For a comparison task every requested entity needs its own "
        "evidence: search one entity or a small group per call, with a query such as "
        "'<entity>: investment amount, location, technology and objective'. For a lookup task search for the thing asked "
        "about, and if the first results name only some of it, search again with differently worded queries."
    ),
)

TIMELINE = ResearchProfile(
    name="timeline",
    responsibility=(
        "Establish what happened and when: find dated events, check that they are chronologically consistent, find "
        "supporting article evidence for event dates, and fill missing periods."
    ),
    preferred_tools=("timeline_search",),
    notes=(
        "The input may list candidate_gaps (periods with no event). To fill one, choose hybrid_search, graph_search or "
        "path_search and set gap_id to that candidate's id; the search is limited to that date window. Only explicit event "
        "dates count: an article's publication date is not an event date."
    ),
)

_PROFILES = {"graph": GRAPH, "document": DOCUMENT, "timeline": TIMELINE, "hybrid": DOCUMENT}


def profile_for(agent: str) -> ResearchProfile:
    return _PROFILES.get(agent, DOCUMENT)
