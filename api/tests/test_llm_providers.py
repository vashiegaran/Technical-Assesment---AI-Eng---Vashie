from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx
from openai import OpenAI

from api.llm.providers.anthropic import AnthropicProvider
from api.llm.providers.gemini import GeminiProvider
from api.llm.providers.openai import OpenAIProvider


class ProviderAdapterTests(unittest.TestCase):
    def test_openai_default_client_uses_system_trust_and_closes(self):
        with patch("openai.OpenAI") as sdk:
            provider = OpenAIProvider(api_key="test-key")
            transport = sdk.call_args.kwargs["http_client"]
            self.assertTrue(transport.follow_redirects)
            provider.close()
            sdk.return_value.close.assert_called_once()
            transport.close()

    def test_openai_sdk_with_mock_http_transport(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={
                "id": "chatcmpl-test", "object": "chat.completion", "created": 1,
                "model": "model", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{\"value\":1}"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            })

        with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
            sdk = OpenAI(api_key="test-key", http_client=transport, max_retries=0)
            result = OpenAIProvider(api_key="test-key", client=sdk).generate(
                model="model", system="system", user="user", schema={"type": "object"},
            )
        self.assertEqual(result.content, '{"value":1}')
        self.assertEqual(result.tokens_in, 5)
        self.assertEqual(len(requests), 1)

    def test_openai_structured_request_and_usage(self):
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"value":1}'))], usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2))
        create = Mock(return_value=response)
        provider = OpenAIProvider(api_key="secret", client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
        result = provider.generate(model="model", system="system", user="user", schema={"type": "object"})
        self.assertEqual((result.content, result.tokens_in, result.tokens_out), ('{"value":1}', 5, 2))
        self.assertEqual(create.call_args.kwargs["response_format"]["type"], "json_schema")

    def test_anthropic_forces_structured_tool(self):
        block = SimpleNamespace(type="tool_use", name="structured_response", input={"value": 2})
        response = SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=6, output_tokens=3))
        create = Mock(return_value=response)
        provider = AnthropicProvider(api_key="secret", client=SimpleNamespace(messages=SimpleNamespace(create=create)))
        result = provider.generate(model="model", system="system", user="user", schema={"type": "object"})
        self.assertEqual((result.content, result.tokens_in), ({"value": 2}, 6))
        self.assertEqual(create.call_args.kwargs["tool_choice"]["name"], "structured_response")

    def test_gemini_requests_json_schema_and_usage(self):
        usage = SimpleNamespace(prompt_token_count=7, candidates_token_count=4)
        generate = Mock(return_value=SimpleNamespace(text='{"value":3}', usage_metadata=usage))
        provider = GeminiProvider(api_key="secret", client=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
        result = provider.generate(model="model", system="system", user="user", schema={"type": "object"})
        self.assertEqual((result.content, result.tokens_out), ('{"value":3}', 4))
        self.assertEqual(generate.call_args.kwargs["config"]["response_mime_type"], "application/json")
        self.assertIn("response_json_schema", generate.call_args.kwargs["config"])

    def test_openai_stream_emits_usage_and_closes(self):
        events = iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="hello"))], usage=None),
            SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1)),
        ])
        stream = Mock()
        stream.__iter__ = Mock(return_value=events)
        provider = OpenAIProvider(api_key="secret", client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=stream)))))
        chunks = list(provider.stream(model="model", system="system", user="user"))
        self.assertEqual((chunks[0].text, chunks[1].tokens_in), ("hello", 5))
        stream.close.assert_called_once()

    def test_anthropic_stream_emits_usage(self):
        stream = SimpleNamespace(text_stream=iter(["hello"]), get_final_message=lambda: SimpleNamespace(usage=SimpleNamespace(input_tokens=6, output_tokens=1)))
        context = Mock()
        context.__enter__ = Mock(return_value=stream)
        context.__exit__ = Mock(return_value=False)
        provider = AnthropicProvider(api_key="secret", client=SimpleNamespace(messages=SimpleNamespace(stream=Mock(return_value=context))))
        chunks = list(provider.stream(model="model", system="system", user="user"))
        self.assertEqual((chunks[0].text, chunks[1].tokens_out), ("hello", 1))
        context.__exit__.assert_called_once()

    def test_gemini_stream_emits_usage_and_closes(self):
        class FakeStream:
            def __init__(self):
                self.closed = False

            def __iter__(self):
                return iter([SimpleNamespace(text="hello", usage_metadata=SimpleNamespace(prompt_token_count=7, candidates_token_count=1))])

            def close(self):
                self.closed = True

        stream = FakeStream()
        provider = GeminiProvider(api_key="secret", client=SimpleNamespace(models=SimpleNamespace(generate_content_stream=Mock(return_value=stream))))
        chunks = list(provider.stream(model="model", system="system", user="user"))
        self.assertEqual((chunks[0].text, chunks[0].tokens_in), ("hello", 7))
        self.assertTrue(stream.closed)