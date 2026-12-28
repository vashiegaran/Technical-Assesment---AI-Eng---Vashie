from collections.abc import Generator
from typing import Any

from api.llm.providers.base import ProviderChunk, ProviderResult


class OpenAIProvider:
    def __init__(self, *, api_key: str, client: Any = None) -> None:
        if client is None:
            import ssl
            import httpx
            import truststore
            from openai import OpenAI
            transport = httpx.Client(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), follow_redirects=True)
            try:
                client = OpenAI(api_key=api_key, timeout=30.0, max_retries=0, http_client=transport)
            except BaseException:
                transport.close()
                raise
        self.client = client

    def close(self) -> None:
        self.client.close()

    def generate(self, *, model: str, system: str, user: str, schema: dict | None) -> ProviderResult:
        arguments: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if schema is not None:
            arguments["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "response", "schema": schema}
            }
        response = self.client.chat.completions.create(**arguments)
        content = response.choices[0].message.content
        if content is None:
            raise ValueError("OpenAI returned no response content.")
        usage = response.usage
        return ProviderResult(content, getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None))

    def stream(self, *, model: str, system: str, user: str) -> Generator[ProviderChunk, None, None]:
        stream = self.client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=True, stream_options={"include_usage": True},
        )
        try:
            for event in stream:
                usage = getattr(event, "usage", None)
                text = event.choices[0].delta.content or "" if event.choices else ""
                yield ProviderChunk(text, getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None))
        finally:
            stream.close()