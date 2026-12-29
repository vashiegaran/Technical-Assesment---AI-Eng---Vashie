from pathlib import Path
import tempfile
import unittest
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.main import create_app
from api.agents.runner import run_query
from api.chat import QueryRequest
from api.db import read_connection
from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db


class ChatApiTests(unittest.TestCase):
    def setUp(self):
        self.dns_guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        self.dns_guard.start()
        self.addCleanup(self.dns_guard.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.ranking_models = FakeModels()
        self.worker = FakeWorker(chunk_results={
            "dense": [
                {"chunk_id": "c41", "article_id": "a2", "position": 0,
                 "text": "Nvidia makes GPUs and paused a Johor deployment.", "score": 0.9},
                {"chunk_id": "c52", "article_id": "a3", "position": 0,
                 "text": "Nvidia GPU deliveries slowed after the April rule.", "score": 0.8},
            ],
            "sparse": [
                {"chunk_id": "c41", "article_id": "a2", "position": 0,
                 "text": "Nvidia makes GPUs and paused a Johor deployment.", "score": 0.9},
            ],
        })
        self.client = TestClient(create_app(database_path=self.database_path, enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.app.state.ingestion_worker = self.worker
        self.client.app.state.ranking_models = self.ranking_models

    def test_post_query_returns_mock_answer_with_sources_and_persists_history(self):
        self.ranking_models.fail_rerank = True
        response = self.client.post("/api/query", json={"question": "What is Nvidia?"})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["route"], "simple", result)
        self.assertEqual(result["answer_mode"], "demo")
        self.assertTrue(result["sources"])
        self.assertTrue(result["message_id"])
        self.assertTrue(result["agent_traces"])
        self.assertIn("question", result["agent_traces"][0]["input"])
        self.assertNotIn("input_json", result["agent_traces"][0])
        conversation_id = result["conversation_id"]
        messages = self.client.get(f"/api/conversations/{conversation_id}").json()["messages"]
        self.assertEqual([item["role"] for item in messages], ["user", "assistant"])
        self.assertNotIn("reasoning", str(messages[1]["metadata"]))
        conversation = self.client.get(f"/api/conversations/{conversation_id}").json()
        self.assertTrue(conversation["agent_traces"])
        self.assertTrue(any(trace["output"] for trace in conversation["agent_traces"]))
        self.assertTrue(all(isinstance(citation, int) for claim in result["claims"] for citation in claim["cites"]))

    def test_complex_query_runs_multi_agent_plan(self):
        response = self.client.post("/api/query", json={
            "question": "How did US export controls affect Nvidia in Malaysia between 2023 and 2025?"
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["route"], "complex")
        self.assertTrue(result["plan"])
        self.assertTrue(result["claims"])
        self.assertEqual(result["answer_mode"], "demo")

    def test_evaluate_answer_persists_result_without_network(self):
        result = self.client.post("/api/query", json={"question": "What is Nvidia?"}).json()
        response = self.client.post(f"/api/messages/{result['message_id']}/evaluation")
        self.assertEqual(response.status_code, 200, response.text)
        evaluation = response.json()
        self.assertEqual(evaluation["judge_status"], "unavailable")
        self.assertIsNone(evaluation["judge"])
        messages = self.client.get(f"/api/conversations/{result['conversation_id']}").json()["messages"]
        self.assertEqual(messages[-1]["metadata"]["evaluation"], evaluation)
        self.assertEqual(self.client.post("/api/messages/missing/evaluation").status_code, 404)

    def test_evaluations_endpoint_summarizes_persisted_metrics(self):
        result = self.client.post("/api/query", json={"question": "What is Nvidia?"}).json()
        self.client.post(f"/api/messages/{result['message_id']}/evaluation")
        response = self.client.get("/api/evaluations")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertIsNone(data["averages"]["relevance"])
        self.assertEqual(data["items"][0]["message_id"], result["message_id"])
        self.assertEqual(data["items"][0]["question"], "What is Nvidia?")

    def test_evaluate_answer_uses_fast_judge_and_handles_failure(self):
        class FakeJudge:
            is_mock = False
            models = {"fast": "fake-judge"}

            def json(self, **kwargs):
                self.request = kwargs
                return {"relevance": {"score": 4, "reason": "Relevant"},
                        "completeness": {"score": 3, "reason": "Partial"}}

        result = self.client.post("/api/query", json={"question": "What is Nvidia?"}).json()
        judge = FakeJudge()
        with patch("api.chat.create_client", return_value=(judge, None)):
            response = self.client.post(f"/api/messages/{result['message_id']}/evaluation")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["judge"]["relevance"]["score"], 4)
        self.assertEqual(judge.request["role"], "fast")
        with patch("api.chat.create_client", side_effect=RuntimeError("private failure")):
            response = self.client.post(f"/api/messages/{result['message_id']}/evaluation")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private failure", response.text)
        messages = self.client.get(f"/api/conversations/{result['conversation_id']}").json()["messages"]
        self.assertEqual(messages[-1]["metadata"]["evaluation"]["judge"]["relevance"]["score"], 4)

    def test_validation_unknown_conversation_and_modes(self):
        for body in ({"question": " "}, {"question": "x" * 1001}, {"question": "valid", "mode": "hybrid"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/api/query", json=body).status_code, 422)
        self.assertEqual(self.client.post("/api/query", json={"question": "hello", "conversation_id": "missing"}).status_code,
                         422)

    def test_conversation_list_delete_and_unknown_id(self):
        result = self.client.post("/api/query", json={"question": "What is Nvidia?"}).json()
        conversation_id = result["conversation_id"]
        self.assertEqual(self.client.get("/api/conversations").json()["total"], 1)
        self.assertEqual(self.client.delete(f"/api/conversations/{conversation_id}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/conversations/{conversation_id}").status_code, 404)

    def test_stream_events_order_sources_before_tokens(self):
        response = self.client.post("/api/query/stream", json={"question": "What is Nvidia?"})
        self.assertEqual(response.status_code, 200)
        body = response.text
        events = [line.removeprefix("event: ") for line in body.splitlines() if line.startswith("event: ")]
        self.assertIn("meta", events)
        self.assertIn("sources", events)
        self.assertIn("token", events)
        self.assertIn("verification", events)
        self.assertEqual(events[-1], "done")
        self.assertLess(events.index("sources"), events.index("token"))

    def test_disallowed_origin_is_rejected(self):
        response = self.client.post("/api/query", json={"question": "hello"}, headers={"origin": "https://example.com"})
        self.assertEqual(response.status_code, 403)

    def test_cancelled_request_is_persisted_as_cancelled(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(Exception):
            run_query({"database_path": self.database_path, "ingestion_worker": self.worker},
                      QueryRequest(question="What is Nvidia?"), lambda *_args: None, cancelled)
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            row = connection.execute("SELECT metadata FROM messages WHERE role='assistant' ORDER BY rowid DESC LIMIT 1").fetchone()
        self.assertIsNotNone(row)
        self.assertIn("cancelled", row["metadata"])


if __name__ == "__main__":
    unittest.main()