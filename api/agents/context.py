from dataclasses import dataclass, field
from threading import Event, Lock
import time
from typing import Callable

from api.llm.usage import UsageLedger
from api.tools.common import ToolContext
from api.tools.models import ModelProvider
from api.observability import observation_json


class CancelledRequest(Exception):
    pass


@dataclass
class RequestContext:
    request_id: str
    conversation_id: str
    deadline: float
    cancelled: Event
    emit: Callable[[str, dict], None]
    tool_ctx: ToolContext
    evidence: object
    client: object
    ledger: UsageLedger
    node_timings: dict[str, int] = field(default_factory=dict)
    tool_calls: list = field(default_factory=list)
    agent_traces: list[dict] = field(default_factory=list)
    trace_lock: Lock = field(default_factory=Lock, repr=False)
    llm_call_cap: int = 30
    input_token_cap: int = 120_000

    def time_left(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def near_deadline(self) -> bool:
        from api.agents.limits import NEAR_DEADLINE_S

        return self.time_left() < NEAR_DEADLINE_S

    def over_budget(self) -> bool:
        records = self.ledger.records
        calls = len(records)
        tokens = sum(record.tokens_in or 0 for record in records)
        return calls >= self.llm_call_cap or tokens >= self.input_token_cap

    def is_cancelled(self) -> bool:
        return self.cancelled.is_set()

    def add_agent_trace(self, *, node: str, status: str, input_value, output_value,
                        elapsed_ms: int, error_code: str | None = None) -> None:
        with self.trace_lock:
            self.agent_traces.append({
                "sequence": len(self.agent_traces), "node": node, "status": status,
                "input_json": observation_json(input_value),
                "output_json": observation_json(output_value) if output_value is not None else None,
                "elapsed_ms": elapsed_ms, "error_code": error_code,
            })


def request_context_from_config(config: dict) -> RequestContext:
    configurable = config.get("configurable", {})
    context = configurable.get("request_context")
    if context is None:
        raise RuntimeError("Missing request context.")
    return context


def emit(context: RequestContext, event: str, data: dict) -> None:
    context.emit(event, data)