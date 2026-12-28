from dataclasses import dataclass, field
from threading import Event
import time
from typing import Callable

from api.llm.usage import UsageLedger
from api.tools.common import ToolContext
from api.tools.models import ModelProvider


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


def request_context_from_config(config: dict) -> RequestContext:
    configurable = config.get("configurable", {})
    context = configurable.get("request_context")
    if context is None:
        raise RuntimeError("Missing request context.")
    return context


def emit(context: RequestContext, event: str, data: dict) -> None:
    context.emit(event, data)