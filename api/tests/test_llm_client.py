from contextvars import copy_context
from pathlib import Path
import json
import tempfile
import unittest

from pydantic import BaseModel

from api.llm.call_log import CallLog
from api.llm.client import ProviderClient, create_client
from api.llm.providers.base import ProviderChunk, ProviderResult
from api.llm.usage import UsageLedger, calculate_cost, current_ledger, usage_scope


class Answer(BaseModel):
    value: int


class FakeProvider:
    def __init__(self, responses=(), streams=()):
        self.responses = iter(responses)
        self.streams = iter(streams)
        self.requests = []

    def generate(self, **kwargs):
        self.requests.append(kwargs)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        for item in next(self.streams):
            if isinstance(item, Exception):
                raise item
            yield item


class LLMClientTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.log_path = Path(temporary.name) / "calls.jsonl"
        self.call_log = CallLog(self.log_path)
        self.error_path = Path(temporary.name) / "errors.jsonl"

    def client(self, provider):
        return ProviderClient("openai", provider, model="strong-model", model_fast="fast-model", call_log=self.call_log, error_log=CallLog(self.error_path), sleep=lambda seconds: None)

    def entries(self):
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]

    def test_create_mock_client_and_warning_without_key(self):
        client, warning = create_client({"llm_provider": "openai"}, environment={})
        self.assertTrue(client.is_mock)
        self.assertIn("missing", warning)

    def test_retries_transient_error_and_records_bounded_input_and_output(self):
        provider = FakeProvider([TimeoutError("secret error"), ProviderResult("private answer", 20, 10)])
        ledger = UsageLedger(request_id="request-1", conversation_id="chat-1")
        with usage_scope(ledger):
            result = self.client(provider).text(role="fast", system="private system", user="private question", node="rewrite")
        self.assertEqual(result, "private answer")
        self.assertEqual([request["model"] for request in provider.requests], ["fast-model"] * 2)
        self.assertEqual(len(ledger.records), 1)
        self.assertEqual(ledger.records[0].tokens_in, 20)
        self.assertIsNone(ledger.records[0].cost_usd)
        self.assertEqual(json.loads(ledger.records[0].input_json),
                 {"system": "private system", "user": "private question"})
        self.assertEqual(json.loads(ledger.records[0].output_json), "private answer")
        entry = self.entries()[0]
        self.assertEqual((entry["status"], entry["attempts"], entry["request_id"]), ("retried", 2, "request-1"))
        self.assertEqual(entry["input"], {"system": "private system", "user": "private question"})
        self.assertEqual(entry["output"], "private answer")
        self.assertNotIn("secret error", self.log_path.read_text(encoding="utf-8"))
        self.assertIsNone(current_ledger())

    def test_observability_redacts_credentials_and_reasoning_fields(self):
        secret = "fake-test-key-value"
        provider = FakeProvider([ProviderResult('42', 1, 1)])
        self.client(provider).text(role="strong", system=f"api_key={secret}", user="question", node="extract")
        entry = self.entries()[0]
        self.assertEqual(entry["input"]["system"], "api_key=[REDACTED]")
        self.assertNotIn(secret, self.log_path.read_text(encoding="utf-8"))

    def test_validation_failure_makes_one_repair_call(self):
        provider = FakeProvider([ProviderResult('{"value":"bad"}', 4, 2), ProviderResult('{"value":42}', 7, 3)])
        ledger = UsageLedger()
        with usage_scope(ledger):
            answer = self.client(provider).json(role="strong", system="system", user="question", schema=Answer, node="extract")
        self.assertEqual(answer.value, 42)
        self.assertIn("validation", provider.requests[1]["user"])
        self.assertEqual(len(ledger.records), 2)
        self.assertEqual([entry["status"] for entry in self.entries()], ["failed", "validation_repaired"])
        self.assertEqual(self.entries()[0]["error"], "validation_error")

    def test_repeated_invalid_output_fails_after_one_repair(self):
        provider = FakeProvider([ProviderResult("{}"), ProviderResult("{}")])
        with self.assertRaises(ValueError):
            self.client(provider).json(role="strong", system="system", user="question", schema=Answer, node="extract")
        self.assertEqual(len(provider.requests), 2)

    def test_extraction_validation_errors_log_response_and_field(self):
        provider = FakeProvider([ProviderResult('{"value":"bad"}'), ProviderResult('{}')])
        with usage_scope(UsageLedger(task_id="article-1", step=3)):
            with self.assertRaises(ValueError):
                self.client(provider).json(role="fast", system="private system", user="private document", schema=Answer, node="ingest_graph_extract")
        entries = [json.loads(line) for line in self.error_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([entry["repair_attempt"] for entry in entries], [False, True])
        self.assertEqual(entries[0]["response"], '{"value":"bad"}')
        self.assertEqual(entries[0]["validation_errors"][0]["loc"], ["value"])
        self.assertEqual((entries[0]["task_id"], entries[0]["chunk_position"]), ("article-1", 3))
        self.assertNotIn("private document", self.error_path.read_text(encoding="utf-8"))
        self.assertIn("private document", self.log_path.read_text(encoding="utf-8"))
        self.assertIn('"output":"{\\"value\\":\\"bad\\"}"', self.log_path.read_text(encoding="utf-8"))

    def test_stream_retries_only_before_first_text(self):
        provider = FakeProvider(streams=[[TimeoutError("transient")], [ProviderChunk("hello"), ProviderChunk(tokens_in=3, tokens_out=1)]])
        self.assertEqual(list(self.client(provider).stream(role="strong", system="system", user="question", node="report")), ["hello"])
        self.assertEqual(self.entries()[0]["attempts"], 2)
        self.assertEqual(self.entries()[0]["tokens_out"], 1)

    def test_stream_failure_after_text_is_not_retried(self):
        provider = FakeProvider(streams=[[ProviderChunk("partial"), TimeoutError("offline")]])
        stream = self.client(provider).stream(role="strong", system="system", user="question", node="report")
        self.assertEqual(next(stream), "partial")
        with self.assertRaises(TimeoutError):
            next(stream)
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(self.entries()[0]["status"], "failed")

    def test_stream_close_records_cancellation(self):
        provider = FakeProvider(streams=[[ProviderChunk("partial"), ProviderChunk("more")]])
        stream = self.client(provider).stream(role="strong", system="system", user="question", node="report")
        self.assertEqual(next(stream), "partial")
        stream.close()
        self.assertEqual(self.entries()[0]["error"], "stream_cancelled")

    def test_stream_close_closes_provider_generator(self):
        closed = []

        class CloseAwareProvider:
            def stream(self, **kwargs):
                try:
                    yield ProviderChunk("partial")
                    yield ProviderChunk("more")
                finally:
                    closed.append(True)

        stream = self.client(CloseAwareProvider()).stream(role="strong", system="system", user="question", node="report")
        self.assertEqual(next(stream), "partial")
        stream.close()
        self.assertEqual(closed, [True])

    def test_gemini_style_rate_limit_is_retried(self):
        class RateLimitError(Exception):
            code = 429

        provider = FakeProvider([RateLimitError(), ProviderResult("success")])
        self.assertEqual(self.client(provider).text(role="fast", system="system", user="user", node="node"), "success")
        self.assertEqual(self.entries()[0]["attempts"], 2)

    def test_non_transient_failure_is_not_retried_or_logged_verbatim(self):
        provider = FakeProvider([ValueError("secret provider response")])
        with self.assertRaises(ValueError):
            self.client(provider).text(role="fast", system="system", user="user", node="node")
        self.assertEqual(len(provider.requests), 1)
        self.assertNotIn("secret", self.log_path.read_text(encoding="utf-8"))

    def test_scope_and_cost_behavior(self):
        ledger = UsageLedger()
        with usage_scope(ledger):
            self.assertIs(copy_context().run(current_ledger), ledger)
        self.assertIsNone(current_ledger())
        self.assertIsNone(calculate_cost("unknown", 3, 5))

    def test_call_log_rotation(self):
        log = CallLog(self.log_path, max_bytes=80, backups=2)
        for index in range(4):
            log.write({"index": index, "padding": "x" * 30})
        self.assertTrue(self.log_path.with_name("calls.jsonl.1").exists())
        self.assertTrue(self.log_path.with_name("calls.jsonl.2").exists())
        self.assertEqual(self.entries()[-1]["index"], 3)