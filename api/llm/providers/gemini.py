from collections.abc import Generator
from typing import Any

from api.llm.providers.base import ProviderChunk, ProviderResult


class GeminiProvider:
    def __init__(self, *, api_key: str, client: Any = None) -> None:
        if client is None:
            from google import genai
            client = genai.Client(api_key=api_key, http_options={"timeout": 30000})
        self.client = client

    def generate(self, *, model: str, system: str, user: str, schema: dict | None) -> ProviderResult:
        config: dict[str, Any] = {"system_instruction": system}
        if schema is not None:
            config.update(response_mime_type="application/json", response_json_schema=schema)
        response = self.client.models.generate_content(model=model, contents=user, config=config)
        if response.text is None:
            raise ValueError("Gemini returned no response content.")
        usage = response.usage_metadata
        return ProviderResult(response.text, getattr(usage, "prompt_token_count", None), getattr(usage, "candidates_token_count", None))

    def stream(self, *, model: str, system: str, user: str) -> Generator[ProviderChunk, None, None]:
        stream = self.client.models.generate_content_stream(
            model=model, contents=user, config={"system_instruction": system},
        )
        try:
            for event in stream:
                usage = getattr(event, "usage_metadata", None)
                yield ProviderChunk(event.text or "", getattr(usage, "prompt_token_count", None), getattr(usage, "candidates_token_count", None))
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()