from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from collections.abc import Iterator
from threading import Lock

from api.config import MODEL_PRICES_USD_PER_MILLION


@dataclass(frozen=True)
class UsageRecord:
    node: str
    model: str
    tokens_in: int | None
    tokens_out: int | None
    ms: int
    cost_usd: float | None
    input_json: str | None = None
    output_json: str | None = None
    status: str = "ok"
    error: str | None = None


@dataclass
class UsageLedger:
    request_id: str | None = None
    conversation_id: str | None = None
    task_id: str | None = None
    step: int | None = None
    prompt_version: str | None = None
    records: list[UsageRecord] = field(default_factory=list)
    lock: Lock = field(default_factory=Lock, repr=False)

    def add(self, record: UsageRecord) -> None:
        with self.lock:
            self.records.append(record)


_CURRENT: ContextVar[UsageLedger | None] = ContextVar("llm_usage", default=None)


def current_ledger() -> UsageLedger | None:
    return _CURRENT.get()


@contextmanager
def usage_scope(ledger: UsageLedger) -> Iterator[UsageLedger]:
    token = _CURRENT.set(ledger)
    try:
        yield ledger
    finally:
        _CURRENT.reset(token)


def calculate_cost(model: str, tokens_in: int | None, tokens_out: int | None) -> float | None:
    prices = MODEL_PRICES_USD_PER_MILLION.get(model)
    if prices is None or tokens_in is None or tokens_out is None:
        return None
    return (tokens_in * prices[0] + tokens_out * prices[1]) / 1_000_000