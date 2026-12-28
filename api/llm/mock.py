from collections.abc import Iterator
from typing import Literal, TypeVar

from pydantic import BaseModel


Model = TypeVar("Model", bound=BaseModel)
Role = Literal["fast", "strong"]


class MockClient:
    is_mock = True

    def json(self, *, role: Role, system: str, user: str, schema: type[Model], node: str) -> Model:
        raise RuntimeError("Mock mode requires a node-specific mock implementation.")

    def text(self, *, role: Role, system: str, user: str, node: str) -> str:
        raise RuntimeError("Mock mode requires a node-specific mock implementation.")

    def stream(self, *, role: Role, system: str, user: str, node: str) -> Iterator[str]:
        raise RuntimeError("Mock mode requires a node-specific mock implementation.")