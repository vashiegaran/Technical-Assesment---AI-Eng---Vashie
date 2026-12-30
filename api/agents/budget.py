"""Request-wide budget for LLM calls, input tokens, elapsed time and per-branch tool calls.

Every LLM call passes through BudgetedClient, so parallel research branches share one atomic gate.
Research-stage nodes may not use the capacity held back for the stages that run after them.
"""
from threading import Lock
import time

from api.agents.limits import (
    DOWNSTREAM_RESERVE_CALLS,
    DOWNSTREAM_RESERVE_INPUT_TOKENS,
    MAX_INPUT_TOKENS,
    MAX_LLM_CALLS,
    MAX_TOOL_CALLS_PER_TASK,
    estimate_tokens,
)

RESEARCH_NODES = frozenset({
    "agent_research_step", "agent_research_finalize", "agent_timeline_gap_extract",
})


class BudgetExceeded(RuntimeError):
    """Raised before an LLM call that the request budget cannot cover."""


class RequestBudget:
    def __init__(self, ledger=None, *, llm_call_cap: int = MAX_LLM_CALLS, input_token_cap: int = MAX_INPUT_TOKENS,
                 reserve_calls: int = DOWNSTREAM_RESERVE_CALLS,
                 reserve_input_tokens: int = DOWNSTREAM_RESERVE_INPUT_TOKENS,
                 tool_call_cap: int = MAX_TOOL_CALLS_PER_TASK):
        self.ledger = ledger
        self.llm_call_cap = llm_call_cap
        self.input_token_cap = input_token_cap
        self.reserve_calls = reserve_calls
        self.reserve_input_tokens = reserve_input_tokens
        self.tool_call_cap = tool_call_cap
        self.started = time.monotonic()
        self._lock = Lock()
        self._inflight_calls = 0
        self._inflight_tokens = 0
        self._tool_calls: dict[str, int] = {}

    def attach_ledger(self, ledger) -> None:
        if self.ledger is None:
            self.ledger = ledger

    def _records(self) -> list:
        return list(self.ledger.records) if self.ledger is not None else []

    def _calls_used(self) -> int:
        return len(self._records()) + self._inflight_calls

    def _tokens_in_used(self) -> int:
        return sum(record.tokens_in or 0 for record in self._records()) + self._inflight_tokens

    def _limits_for(self, node: str) -> tuple[int, int]:
        if node in RESEARCH_NODES:
            return self.llm_call_cap - self.reserve_calls, self.input_token_cap - self.reserve_input_tokens
        return self.llm_call_cap, self.input_token_cap

    def reserve_llm_call(self, node: str, estimated_tokens: int = 0) -> int:
        """Atomically claim one LLM call; raises BudgetExceeded when the request cannot afford it."""
        call_limit, token_limit = self._limits_for(node)
        with self._lock:
            if self._calls_used() + 1 > call_limit:
                raise BudgetExceeded(f"LLM call budget reached before {node}.")
            if self._tokens_in_used() + estimated_tokens > token_limit:
                raise BudgetExceeded(f"Input token budget reached before {node}.")
            self._inflight_calls += 1
            self._inflight_tokens += estimated_tokens
        return estimated_tokens

    def release_llm_call(self, estimated_tokens: int) -> None:
        with self._lock:
            self._inflight_calls = max(0, self._inflight_calls - 1)
            self._inflight_tokens = max(0, self._inflight_tokens - estimated_tokens)

    def research_llm_available(self, calls: int = 1, estimated_tokens: int = 0) -> bool:
        call_limit, token_limit = self._limits_for("agent_research_step")
        with self._lock:
            return (self._calls_used() + calls <= call_limit
                    and self._tokens_in_used() + estimated_tokens <= token_limit)

    def over_budget(self) -> bool:
        with self._lock:
            return self._calls_used() >= self.llm_call_cap or self._tokens_in_used() >= self.input_token_cap

    def tool_calls_left(self, branch: str) -> int:
        with self._lock:
            return max(0, self.tool_call_cap - self._tool_calls.get(branch, 0))

    def reserve_tool_call(self, branch: str) -> bool:
        with self._lock:
            used = self._tool_calls.get(branch, 0)
            if used >= self.tool_call_cap:
                return False
            self._tool_calls[branch] = used + 1
            return True

    def elapsed_s(self) -> float:
        return time.monotonic() - self.started

    def snapshot(self) -> dict:
        records = self._records()
        with self._lock:
            return {
                "llm_calls_used": len(records), "llm_call_cap": self.llm_call_cap,
                "llm_calls_reserved_downstream": self.reserve_calls,
                "research_llm_calls": sum(record.node in RESEARCH_NODES for record in records),
                "input_tokens": sum(record.tokens_in or 0 for record in records),
                "output_tokens": sum(record.tokens_out or 0 for record in records),
                "input_token_cap": self.input_token_cap,
                "elapsed_s": round(self.elapsed_s(), 1),
                "tool_calls_by_branch": dict(self._tool_calls), "tool_call_cap": self.tool_call_cap,
            }


class BudgetedClient:
    """Wraps an LLM client so each call is reserved against the request budget first."""

    def __init__(self, inner, budget: RequestBudget):
        self._inner = inner
        self._budget = budget

    @property
    def is_mock(self) -> bool:
        return bool(getattr(self._inner, "is_mock", False))

    def _reserve(self, node: str, system: str, user: str) -> int:
        return self._budget.reserve_llm_call(node, estimate_tokens(system) + estimate_tokens(user))

    def json(self, *, role, system, user, schema, node):
        reserved = self._reserve(node, system, user)
        try:
            return self._inner.json(role=role, system=system, user=user, schema=schema, node=node)
        finally:
            self._budget.release_llm_call(reserved)

    def text(self, *, role, system, user, node):
        reserved = self._reserve(node, system, user)
        try:
            return self._inner.text(role=role, system=system, user=user, node=node)
        finally:
            self._budget.release_llm_call(reserved)

    def stream(self, *, role, system, user, node):
        reserved = self._reserve(node, system, user)
        try:
            chunks = self._inner.stream(role=role, system=system, user=user, node=node)
        except BaseException:
            self._budget.release_llm_call(reserved)
            raise
        return self._guard(chunks, reserved)

    def _guard(self, chunks, reserved: int):
        try:
            yield from chunks
        finally:
            self._budget.release_llm_call(reserved)

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if close is not None:
            close()

    def __getattr__(self, name):
        return getattr(self._inner, name)
