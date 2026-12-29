from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.mocks import mock_intent
from api.agents.nodes import intent as intent_module
from api.agents.nodes.intent import chitchat_node, intent_node
from api.agents.state import AgentState
from api.db import write_transaction
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels, build_fixture_db
from api.tools.common import ToolContext


class IntentNodeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []
        self.client = FakeLLM()
        self.tool_context = ToolContext(self.database_path, None, {"graph_hops": "2"}, date(2026, 12, 28), FakeModels())
        self.request_context = RequestContext(
            request_id="request-1", conversation_id="conversation-1", deadline=9999999999,
            cancelled=__import__("threading").Event(), emit=lambda name, data: self.events.append((name, data)),
            tool_ctx=self.tool_context, evidence=EvidenceStore(), client=self.client, ledger=UsageLedger(),
        )
        self.config = {"configurable": {"request_context": self.request_context}}

    def use_mock_client(self):
        self.client.is_mock = True

    def add_history(self):
        with write_transaction(self.database_path) as connection:
            connection.execute("INSERT INTO conversations (id,title) VALUES ('conversation-1','topic')")
            connection.execute(
                "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES "
                "('m1','conversation-1','user','What is Nvidia?','What is Nvidia?',NULL)"
            )
            connection.execute(
                "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES "
                "('m2','conversation-1','assistant','Nvidia is a company.','Nvidia is a company.',"
                "'{\"entities\":[{\"name\":\"Nvidia\"}] }')"
            )
            connection.execute(
                "INSERT INTO messages (id,conversation_id,role,content,summary,metadata) VALUES "
                "('m3','conversation-1','user','What about it?','What about it?',NULL)"
            )

    def test_mock_intent_simple_chitchat_and_complex_routing(self):
        self.use_mock_client()
        simple = intent_node({"question": "What is Nvidia?", "conversation_id": "conversation-1"}, self.config)
        self.assertEqual(simple["route"], "simple")
        self.assertEqual(simple["simple_kind"], "entity")
        self.assertIn("Nvidia", simple["entities"])

        chitchat = intent_node({"question": "What is the weather in Penang?", "conversation_id": "conversation-1"},
                               self.config)
        self.assertEqual(chitchat["route"], "chitchat")

        complex_result = intent_node({"question": "How did export controls affect Nvidia in Malaysia between 2023 and 2025?",
                                      "conversation_id": "conversation-1"}, self.config)
        self.assertEqual(complex_result["route"], "complex")
        self.assertEqual((complex_result["date_from"], complex_result["date_to"]),
                         ("2023-01-01", "2025-12-31"))
        self.assertTrue(complex_result["needs_skeptic"])

    def test_intent_loads_history_and_rewrites_followup(self):
        self.use_mock_client()
        self.add_history()
        state = {"question": "What about it?", "conversation_id": "conversation-1", "user_message_id": "m3"}
        result = intent_node(state, self.config)
        self.assertIn("Nvidia", result["standalone_question"])
        self.assertEqual(len(result["history"]), 2)
        self.assertEqual(result["history"][-1]["entities"], ["Nvidia"])
        with __import__("contextlib").closing(__import__("sqlite3").connect(self.database_path)) as connection:
            summary = connection.execute("SELECT summary FROM messages WHERE id='m3'").fetchone()[0]
        self.assertEqual(summary, result["standalone_question"])

    def test_real_llm_output_gets_dates_and_complexity_post_processing(self):
        self.client.json_scripts["agent_intent"] = [{
            "standalone_question": "Compare Nvidia and AMD from 2023 to 2025.", "assumptions": [], "route": "simple",
            "simple_kind": "relation", "entities": ["Nvidia", "AMD"], "temporal": True,
            "time_expression": "between 2023 and 2025", "requested_format": "table", "is_claim": False,
            "causal": False, "comparison": True,
        }]
        result = intent_node({"question": "Compare Nvidia and AMD from 2023 to 2025."}, self.config)
        self.assertEqual(result["route"], "complex")
        self.assertEqual(result["requested_format"], "table")
        self.assertEqual(result["date_from"], "2023-01-01")

    def test_every_intent_result_key_is_declared_in_graph_state(self):
        self.use_mock_client()
        result = intent_node({"question": "Compare Nvidia and AMD between 2023 and 2025?"}, self.config)
        self.assertEqual(set(result) - set(AgentState.__annotations__), set())

    def test_original_question_and_comparison_requirements_reach_planner_state(self):
        question = "Compare ASE and Google by location, then build a chronological timeline."
        self.client.json_scripts["agent_intent"] = [{
            "standalone_question": "How is Malaysia developing its semiconductor ecosystem?",
            "assumptions": [], "route": "complex", "entities": ["ASE", "Google"],
            "temporal": False, "comparison": False,
        }]
        result = intent_node({"question": question}, self.config)
        self.assertEqual(result["original_question"], question)
        self.assertTrue(result["comparison"])
        self.assertTrue(result["temporal"])

    def test_fallback_on_llm_failure_and_chitchat_emits_only_tokens(self):
        self.client.json_scripts["agent_intent"] = [RuntimeError("provider secret")]
        result = intent_node({"question": "Nvidia?"}, self.config)
        self.assertEqual(result["route"], "simple")
        self.assertTrue(any(name == "meta" for name, _ in self.events))

        tokens = []
        self.use_mock_client()
        old_stream = intent_module.stream_words
        intent_module.stream_words = lambda text: iter([text])
        try:
            output = chitchat_node({"question": "hello"}, self.config)
        finally:
            intent_module.stream_words = old_stream
        self.assertEqual(output["sources"], [])
        self.assertTrue(any(name == "token" for name, _ in self.events))


if __name__ == "__main__":
    unittest.main()