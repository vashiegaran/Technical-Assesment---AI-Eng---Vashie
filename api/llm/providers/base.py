from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderResult:
    content: str | dict[str, Any]
    tokens_in: int | None = None
    tokens_out: int | None = None


@dataclass(frozen=True)
class ProviderChunk:
    text: str = ""
    tokens_in: int | None = None
    tokens_out: int | None = None


class Provider(Protocol):
    def generate(self, *, model: str, system: str, user: str, schema: dict | None) -> ProviderResult: ...

    def stream(self, *, model: str, system: str, user: str) -> Generator[ProviderChunk, None, None]: ...