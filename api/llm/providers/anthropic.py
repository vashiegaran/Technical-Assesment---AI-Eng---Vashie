from collections.abc import Generator
from typing import Any

from api.llm.providers.base import ProviderChunk, ProviderResult


class AnthropicProvider:
    def __init__(self, *, api_key: str, client: Any = None) -> None:
        if client is None:
            from anthropic import Anthropic
            client = Anthropic(api_key=api_key, timeout=30.0, max_retries=0)
        self.client = client

    def generate(self, *, model: str, system: str, user: str, schema: dict | None) -> ProviderResult:
        arguments: dict[str, Any] = {
            "model": model, "system": system, "messages": [{"role": "user", "content": user}],
            "max_tokens": 4096,
        }
        if schema is not None:
            arguments["tools"] = [{"name": "structured_response", "description": "Return the response", "input_schema": schema}]
            arguments["tool_choice"] = {"type": "tool", "name": "structured_response"}
        response = self.client.messages.create(**arguments)
        if schema is not None:
            blocks = [block for block in response.content if block.type == "tool_use" and block.name == "structured_response"]
            if not blocks:
                raise ValueError("Anthropic returned no structured response.")
            content = blocks[0].input
        else:
            content = "".join(block.text for block in response.content if block.type == "text")
        return ProviderResult(content, response.usage.input_tokens, response.usage.output_tokens)

    def stream(self, *, model: str, system: str, user: str) -> Generator[ProviderChunk, None, None]:
        with self.client.messages.stream(
            model=model, system=system, messages=[{"role": "user", "content": user}], max_tokens=4096,
        ) as stream:
            for text in stream.text_stream:
                yield ProviderChunk(text)
            message = stream.get_final_message()
            yield ProviderChunk(tokens_in=message.usage.input_tokens, tokens_out=message.usage.output_tokens)