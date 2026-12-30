from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.graph import build_graph, traced_node
from api.agents.types import (
    ClaimFlag,
    FinalClaim,
    FinalizeOutput,
    IntentOutput,
    Plan,
    PlannedTask,
    ReviewJudgement,
    ReviewFollowup,
    SkepticPlan,
    SkepticQuery,
    SkepticVerdict,
    SkepticVerdicts,
)
import json
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext


class MockClient:
    is_mock = True


class ScriptedComplexClient:
    is_mock = False

    def __init__(self):
        self.calls = []
        self.review_count = 0

    def json(self, *, role, system, user, schema, node):
        self.calls.append(node)
        if node == "agent_intent":
            return IntentOutput(
                standalone_question="How did US export controls affect Nvidia and Malaysia between 2023 and 2025?",
                route="complex", entities=["US Export Controls", "Nvidia", "Malaysia", "YTL"],
                temporal=True, time_expression="between 2023 and 2025", causal=True,
            )
        if node == "agent_planner":
            return Plan(tasks=[
                PlannedTask(question="How are export controls connected to Malaysia through Nvidia?", kind="multi_hop",
                            entities=["US Export Controls", "Malaysia"]),
                PlannedTask(question="What happened from 2023 to 2025?", kind="temporal",
                            entities=["Nvidia", "US Export Controls"]),
                PlannedTask(question="What evidence shows an effect on YTL?", kind="causal",
                            entities=["Nvidia", "YTL"]),
            ])
        payload = json.loads(user)
        if node == "agent_research_step":
            handles = [item["handle"] for item in payload.get("evidence", [])]
            updates = [{"id": item["id"], "met": True, "evidence_handles": handles[:2]}
                       for item in payload.get("checklist", []) if item.get("needs_judgement") and handles]
            return schema.model_validate({"checklist_updates": updates, "action": "finish", "args": {}})
        if node == "agent_research_finalize":
            sources = payload.get("sources", [])
            handle = next(item["handle"] for item in sources if item.get("handle"))
            return FinalizeOutput(claims=[FinalClaim(text="Reports link Nvidia delivery delays to the April rule.",
                                                     claim_type="causal", handles=[handle])])
        if node == "agent_skeptic_plan":
            claim = payload["claims"][0]
            return SkepticPlan(queries=[SkepticQuery(claim_id=claim["id"], purpose="alternative_cause",
                                                     query="Nvidia YTL Johor power grid other causes")],
                               graph_entity="Nvidia")
        if node == "agent_skeptic_verdict":
            challenges = []
            for item in payload:
                claim_id = item["claim"]["id"]
                sources = item.get("new_sources", [])
                if sources:
                    challenges.append({"claim_id": claim_id, "verdict": "alternative_explanation",
                                       "evidence_handles": [sources[0]["handle"]],
                                       "note": "A source reports grid capacity as another factor."})
                else:
                    challenges.append({"claim_id": claim_id, "verdict": "none_found", "evidence_handles": [],
                                       "note": "No counterevidence found in the searches run."})
            return SkepticVerdicts.model_validate({"challenges": challenges})
        if node == "agent_reviewer":
            self.review_count += 1
            followups = ([ReviewFollowup(task_id="t3",
                                         question="Find a separate archive source that tests the causal claim.",
                                         reason="The causal evidence may be incomplete.")]
                         if self.review_count == 1 else [])
            return ReviewJudgement(claim_flags=[ClaimFlag(claim_id=item["id"], flag="ok")
                                                for item in payload.get("claims", [])],
                                   review_notes=["Distinguish reported association from causation."],
                                   followups=followups)
        raise AssertionError(f"Unexpected LLM node: {node}")

    def stream(self, *, role, system, user, node):
        self.calls.append(node)
        payload = json.loads(user)
        self.writer_payload = payload
        claim = payload["claims"][0]
        citation = claim["cites"][0]
        text = f"**Summary** — {claim['text']} [{citation}]\n\n**Key findings**\n- {claim['text']} [{citation}]"
        yield text + "<<<SUMMARY>>>" + claim["text"]

    def close(self):
        pass


class GraphWiringTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []
        self.cancelled = Event()
        self.context = RequestContext("r1", "c1", 9999999999, self.cancelled,
            lambda event, data: self.events.append((event, data)),
            ToolContext(self.database_path, FakeWorker(), {"use_reranker": "false"}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), MockClient(), UsageLedger())
        self.app_graph = build_graph()

    def test_chitchat_bypasses_retrieval_and_saves_answer(self):
        self.context.conversation_id = self._conversation()
        result = self.app_graph.invoke({"question": "Hello", "conversation_id": self.context.conversation_id},
                                       {"configurable": {"request_context": self.context}})
        self.assertEqual(result["route"], "chitchat")
        self.assertEqual(result["sources"], [])
        self.assertEqual(self.context.tool_calls, [])
        self.assertTrue(any(name == "token" for name, _ in self.events))

    def test_simple_path_avoids_planner_and_streams_cited_answer(self):
        self.context.conversation_id = self._conversation()
        result = self.app_graph.invoke({"question": "What is Nvidia?", "conversation_id": self.context.conversation_id},
                                       {"configurable": {"request_context": self.context}})
        self.assertEqual(result["route"], "simple")
        self.assertNotIn("planner", self.context.node_timings)
        self.assertTrue(result["answer"])

    def test_complex_question_runs_planner_specialist_research_review_and_writer(self):
        self.context.conversation_id = self._conversation()
        result = self.app_graph.invoke({
            "question": "How did US export controls affect Nvidia in Malaysia between 2023 and 2025?",
            "conversation_id": self.context.conversation_id,
        }, {"configurable": {"request_context": self.context}})
        self.assertEqual(result["route"], "complex")
        self.assertTrue(result["plan"])
        self.assertTrue(result["findings"])
        self.assertIn("reviewer", self.context.node_timings)
        self.assertEqual(result["answer_mode"], "demo")
        self.assertIsNotNone(result["verification"])

    def test_simple_retrieval_escalation_renews_complex_deadline(self):
        self.context.deadline = 1
        previous = self.context.deadline
        wrapped = traced_node("simple_retrieve")(lambda _state, _config: {"escalated": True})
        wrapped({}, {"configurable": {"request_context": self.context}})
        self.assertGreater(self.context.deadline, previous)

    def test_three_specialists_fan_out_and_complete_complex_answer(self):
        self.context.conversation_id = self._conversation()
        client = ScriptedComplexClient()
        self.context.client = client
        result = self.app_graph.invoke({
            "question": "How did US export controls affect Nvidia and Malaysia between 2023 and 2025?",
            "conversation_id": self.context.conversation_id,
        }, {"configurable": {"request_context": self.context}})
        self.assertEqual({finding.agent for finding in result["findings"]}, {"graph", "timeline", "document"})
        self.assertEqual(sum(task.id.startswith("t") for task in result["plan"]), 3)
        self.assertEqual(client.review_count, 2)
        self.assertTrue(any(finding.round == 1 and finding.task_id == "t3" for finding in result["findings"]))
        self.assertIn("agent_skeptic_plan", client.calls)
        self.assertIn("agent_reviewer", client.calls)
        self.assertIn("agent_writer", client.calls)
        self.assertEqual(client.writer_payload["review"]["notes"],
                 ["Distinguish reported association from causation."])
        self.assertTrue(client.writer_payload["challenges"])
        self.assertRegex(result["answer"], r"\[\d+\]")
        self.assertTrue(result["sources"])
        self.assertTrue(all(isinstance(source.n, int) for source in result["sources"]))
        self.assertIsNotNone(result["verification"])

    def _conversation(self):
        from api.agents.nodes.persist import create_conversation_and_user_message
        conversation, _message = create_conversation_and_user_message(self.database_path, "fixture")
        return conversation


if __name__ == "__main__":
    unittest.main()