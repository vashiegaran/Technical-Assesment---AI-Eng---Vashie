from __future__ import annotations

from dataclasses import dataclass
import logging
from time import perf_counter
from typing import Callable

from pydantic import BaseModel, ValidationError

from api.tools.common import ToolContext
from api.tools.communities import CommunitySearchArgs, community_search
from api.tools.graph_tool import GraphSearchArgs, graph_search
from api.tools.hybrid import HybridSearchArgs, hybrid_search
from api.tools.path_tool import PathSearchArgs, path_search
from api.tools.timeline import TimelineSearchArgs, timeline_search
from api.tools.types import (
    CommunitySearchResult,
    GraphSearchResult,
    HybridSearchResult,
    PathSearchResult,
    TimelineSearchResult,
    ToolResultBase,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    args_model: type[BaseModel]
    function: Callable
    result_model: type[ToolResultBase]


TOOLS: dict[str, ToolSpec] = {
    "hybrid_search": ToolSpec("hybrid_search", HybridSearchArgs, hybrid_search, HybridSearchResult),
    "graph_search": ToolSpec("graph_search", GraphSearchArgs, graph_search, GraphSearchResult),
    "path_search": ToolSpec("path_search", PathSearchArgs, path_search, PathSearchResult),
    "community_search": ToolSpec("community_search", CommunitySearchArgs, community_search, CommunitySearchResult),
    "timeline_search": ToolSpec("timeline_search", TimelineSearchArgs, timeline_search, TimelineSearchResult),
}


def run_tool(ctx: ToolContext, name: str, raw_args: dict) -> tuple[ToolResultBase, ToolCallLog]:
    from api.agents.types import ToolCallLog

    spec = TOOLS.get(name)
    if spec is None:
        result = ToolResultBase(tool=name, error="invalid_arguments")
        return result, ToolCallLog(tool=name, args={}, results=0, ms=0, error="invalid_arguments")

    try:
        args = spec.args_model.model_validate(raw_args)
    except (ValidationError, TypeError, ValueError):
        result = spec.result_model(tool=name, error="invalid_arguments")
        return result, ToolCallLog(tool=name, args={}, results=0, ms=0, error="invalid_arguments")

    safe_args = args.model_dump()
    started = perf_counter()
    try:
        result = spec.function(ctx, **safe_args)
        elapsed_ms = round((perf_counter() - started) * 1000)
        if not isinstance(result, spec.result_model):
            raise TypeError("Tool returned an unexpected result type.")
        result = result.model_copy(update={"elapsed_ms": elapsed_ms})
        log = ToolCallLog(tool=name, args=safe_args, results=_result_count(result), ms=elapsed_ms, error=result.error)
        return result, log
    except Exception:
        elapsed_ms = round((perf_counter() - started) * 1000)
        logger.exception("Retrieval tool failed: %s", name)
        result = spec.result_model(tool=name, error="internal_error", elapsed_ms=elapsed_ms)
        return result, ToolCallLog(tool=name, args=safe_args, results=0, ms=elapsed_ms, error="internal_error")


def _result_count(result: ToolResultBase) -> int:
    if isinstance(result, (HybridSearchResult, CommunitySearchResult)):
        return len(result.items)
    if isinstance(result, GraphSearchResult):
        return len(result.edges)
    if isinstance(result, PathSearchResult):
        return len(result.paths)
    if isinstance(result, TimelineSearchResult):
        return len(result.events)
    return 0