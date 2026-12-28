from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
import json
import os
import time
from typing import Literal, Protocol, TypeVar, cast

import httpx
from pydantic import BaseModel, ValidationError
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from api.config import LLM_LOG_PATH, PROVIDER_KEYS
from api.llm.call_log import CallLog
from api.llm.mock import MockClient
from api.llm.providers.base import Provider, ProviderResult
from api.llm.usage import UsageRecord, calculate_cost, current_ledger
from api.observability import MAX_OBSERVATION_CHARS, observation_json

Model = TypeVar("Model", bound=BaseModel)
Role = Literal["fast", "strong"]


class LLMClient(Protocol):
    is_mock: bool

    def json(self, *, role: Role, system: str, user: str, schema: type[Model], node: str) -> Model: ...

    def text(self, *, role: Role, system: str, user: str, node: str) -> str: ...

    def stream(self, *, role: Role, system: str, user: str, node: str) -> Iterator[str]: ...


def select_provider(
    provider: str, environment: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    environment = os.environ if environment is None else environment
    if provider == "mock":
        return "mock", None
    if provider not in PROVIDER_KEYS:
        raise ValueError(f"Unknown LLM provider: {provider!r}")
    if not environment.get(PROVIDER_KEYS[provider], "").strip():
        return "mock", f"{provider} API key is missing; using mock mode."
    return provider, None


def _transient(error: BaseException) -> bool:
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    return (
        isinstance(error, (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.NetworkError))
        or error.__class__.__name__ in {"APITimeoutError", "APIConnectionError", "ConnectTimeout", "ReadTimeout", "ConnectError"}
        or isinstance(status, int) and (status == 429 or 500 <= status < 600)
    )


class ProviderClient:
    is_mock = False

    def __init__(
        self, provider_name: str, provider: Provider, *, model: str, model_fast: str,
        call_log: CallLog | None = None, error_log: CallLog | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider_name = provider_name
        self.provider = provider
        self.models = {"strong": model, "fast": model_fast}
        self.call_log = call_log if call_log is not None else CallLog()
        self.error_log = error_log if error_log is not None else CallLog(LLM_LOG_PATH.with_name("llm_errors.jsonl"))
        self.sleep = sleep

    def close(self) -> None:
        close = getattr(self.provider, "close", None)
        if close is not None:
            close()

    def _model(self, role: Role) -> str:
        if role not in self.models:
            raise ValueError(f"Unknown model role: {role!r}")
        return self.models[role]

    def _record(
        self, *, node: str, model: str, role: Role, start: float, attempts: int,
        tokens_in: int | None, tokens_out: int | None, status: str, error: str | None,
        input_payload: dict | None = None, output_payload=None,
    ) -> None:
        elapsed = round((time.monotonic() - start) * 1000)
        cost = calculate_cost(model, tokens_in, tokens_out)
        ledger = current_ledger()
        if ledger is not None:
            input_json = observation_json({"system": input_payload.get("system"), "user": input_payload.get("user")}) if input_payload else None
            output_json = observation_json(output_payload) if output_payload is not None else None
            ledger.add(UsageRecord(node, model, tokens_in, tokens_out, elapsed, cost,
                                   input_json, output_json, status, error))
        entry = {
            "request_id": ledger.request_id if ledger else None,
            "conversation_id": ledger.conversation_id if ledger else None,
            "task_id": ledger.task_id if ledger else None,
            "step": ledger.step if ledger else None,
            "prompt_version": ledger.prompt_version if ledger else None,
            "kind": "llm", "node": node, "provider": self.provider_name, "model": model,
            "role": role, "tokens_in": tokens_in, "tokens_out": tokens_out, "ms": elapsed,
            "cost_usd": cost, "status": status, "attempts": attempts, "error": error,
        }
        if input_payload is not None:
            entry["input"] = json.loads(observation_json(input_payload))
        if output_payload is not None:
            entry["output"] = json.loads(observation_json(output_payload))
        self.call_log.write(entry)

    def _generate(
        self, *, role: Role, system: str, user: str, node: str,
        schema: type[Model] | None = None, repaired: bool = False,
    ) -> str | Model:
        model = self._model(role)
        start = time.monotonic()
        attempts = 0
        result: ProviderResult | None = None
        status = "failed"
        error_code: str | None = "provider_error"
        try:
            retrying = Retrying(
                stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8),
                retry=retry_if_exception(_transient), reraise=True, sleep=self.sleep,
            )
            for attempt in retrying:
                with attempt:
                    attempts += 1
                    result = self.provider.generate(
                        model=model, system=system, user=user,
                        schema=schema.model_json_schema() if schema else None,
                    )
            if result is None:
                raise RuntimeError("Provider returned no result.")
            if schema is not None:
                try:
                    value = schema.model_validate_json(result.content) if isinstance(result.content, str) else schema.model_validate(result.content)
                except ValidationError as error:
                    error_code = "validation_error"
                    if node == "ingest_graph_extract":
                        response = result.content if isinstance(result.content, str) else json.dumps(result.content, ensure_ascii=False, default=str)
                        ledger = current_ledger()
                        self.error_log.write({
                            "node": node, "provider": self.provider_name, "model": model,
                            "task_id": ledger.task_id if ledger else None,
                            "chunk_position": ledger.step if ledger else None,
                            "repair_attempt": repaired, "error": "validation_error",
                            "validation_errors": json.loads(error.json(include_url=False, include_context=False, include_input=False)),
                            "response": response[:65536], "response_truncated": len(response) > 65536,
                        })
                    raise
            else:
                if not isinstance(result.content, str):
                    raise ValueError("Provider returned non-text content for a text request.")
                value = result.content
            status = "validation_repaired" if repaired else "retried" if attempts > 1 else "ok"
            error_code = None
            return value
        finally:
            self._record(
                node=node, model=model, role=role, start=start, attempts=attempts,
                tokens_in=result.tokens_in if result else None, tokens_out=result.tokens_out if result else None,
                status=status, error=error_code, input_payload={"system": system, "user": user},
                output_payload=result.content if result else None,
            )

    def json(self, *, role: Role, system: str, user: str, schema: type[Model], node: str) -> Model:
        try:
            return cast(Model, self._generate(role=role, system=system, user=user, schema=schema, node=node))
        except ValidationError as error:
            repair = f"{user}\n\nThe previous response failed schema validation: {error}\nReturn a corrected response matching the schema."
            return cast(Model, self._generate(role=role, system=system, user=repair, schema=schema, node=node, repaired=True))

    def text(self, *, role: Role, system: str, user: str, node: str) -> str:
        return cast(str, self._generate(role=role, system=system, user=user, node=node))

    def stream(self, *, role: Role, system: str, user: str, node: str) -> Iterator[str]:
        model = self._model(role)
        start = time.monotonic()
        attempts = 0
        tokens_in = tokens_out = None
        status, error_code = "failed", "provider_error"
        delivered = False
        observed_output = ""
        try:
            retrying = Retrying(
                stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8),
                retry=retry_if_exception(lambda error: not delivered and _transient(error)),
                reraise=True, sleep=self.sleep,
            )
            for attempt in retrying:
                with attempt:
                    attempts += 1
                    tokens_in = tokens_out = None
                    with closing(self.provider.stream(model=model, system=system, user=user)) as chunks:
                        for chunk in chunks:
                            if chunk.tokens_in is not None:
                                tokens_in = chunk.tokens_in
                            if chunk.tokens_out is not None:
                                tokens_out = chunk.tokens_out
                            if chunk.text:
                                if len(observed_output) < MAX_OBSERVATION_CHARS:
                                    observed_output += chunk.text[:MAX_OBSERVATION_CHARS - len(observed_output)]
                                delivered = True
                                yield chunk.text
            status, error_code = ("retried" if attempts > 1 else "ok"), None
        except GeneratorExit:
            error_code = "stream_cancelled"
            raise
        finally:
            self._record(
                node=node, model=model, role=role, start=start, attempts=attempts,
                tokens_in=tokens_in, tokens_out=tokens_out, status=status, error=error_code,
                input_payload={"system": system, "user": user}, output_payload=observed_output,
            )


def create_client(
    settings: Mapping[str, str], *, environment: Mapping[str, str] | None = None,
    call_log: CallLog | None = None,
) -> tuple[LLMClient, str | None]:
    environment = os.environ if environment is None else environment
    selected, warning = select_provider(settings["llm_provider"], environment)
    if selected == "mock":
        return MockClient(), warning
    if selected == "openai":
        from api.llm.providers.openai import OpenAIProvider as Adapter
    elif selected == "anthropic":
        from api.llm.providers.anthropic import AnthropicProvider as Adapter
    else:
        from api.llm.providers.gemini import GeminiProvider as Adapter
    adapter = Adapter(api_key=environment[PROVIDER_KEYS[selected]].strip())
    return ProviderClient(selected, adapter, model=settings["llm_model"], model_fast=settings["llm_model_fast"], call_log=call_log), warning