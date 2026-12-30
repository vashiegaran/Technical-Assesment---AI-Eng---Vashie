from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.skeptic import skeptic_node
from api.agents.types import Claim, SkepticPlan, SkepticQuery, SkepticVerdict, SkepticVerdicts, Task
from api.db import initialize_database
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.types import Source


class MockClient:
    is_mock = True


class SkepticTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []
        self.context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(database_path, FakeWorker(), {"use_reranker": "false"}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), MockClient(), UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_skips_in_the_gap_retry_round(self):
        claim = Claim(id="k1", text="Nvidia GPU claim", claim_type="causal", task_id="t1", found_by="document",
                      source_keys=["c41"])
        self.context.client = FakeLLM()
        result = skeptic_node({"needs_skeptic": True, "skeptic_targets": ["k1"], "claims": [claim],
                               "plan": [], "challenges": [], "gap_round": 1}, self.config)
        self.assertEqual(result, {})
        self.assertEqual(self.context.client.calls, [])

    def test_skips_when_not_needed(self):
        result = skeptic_node({"needs_skeptic": False, "claims": [], "skeptic_targets": []}, self.config)
        self.assertEqual(result, {})

    def test_searches_for_new_counterevidence_and_returns_cited_challenge(self):
        claim = Claim(id="k1", text="Nvidia paused a Johor deployment after export controls.", claim_type="causal",
                      task_id="t1", found_by="document", source_keys=["c41"])
        self.context.evidence.add(Source(key="c41", type="archive", chunk_id="c41", article_id="a2", title="Claim",
                                         text="Nvidia paused a Johor GPU deployment after the April licence requirement."))
        task = Task(id="t1", question="Did controls cause the pause?", kind="causal", agent="document",
                entities=["Nvidia", "YTL"], checklist=[])
        self.context.client = FakeLLM(json_scripts={
            "agent_skeptic_plan": [SkepticPlan(queries=[SkepticQuery(claim_id="k1", purpose="alternative_cause",
                                                                       query="Nvidia Johor delay power constraint")])],
            "agent_skeptic_verdict": [SkepticVerdicts(challenges=[SkepticVerdict(
                claim_id="k1", verdict="alternative_explanation", evidence_handles=["E2"],
                note="Power capacity was also reported.")])],
        })
        worker = self.context.tool_ctx.worker
        worker.chunk_results = {
            "dense": [{"chunk_id": "c77", "article_id": "a4", "position": 1,
                       "text": "Johor grid capacity limited YTL's GPU cluster ramp-up.", "score": 0.9}],
            "sparse": [],
        }
        state = {"needs_skeptic": True, "skeptic_targets": ["k1"], "claims": [claim],
                 "plan": [task], "challenges": []}
        result = skeptic_node(state, self.config)
        self.assertEqual(result["challenges"][0].verdict, "alternative_explanation")
        self.assertEqual(result["challenges"][0].evidence_keys, ["c77"])
        self.assertLessEqual(len(self.context.tool_calls), 4)
        self.assertTrue(any(event == "challenge" for event, _ in self.events))

    def test_invalid_non_none_verdict_without_new_handle_becomes_none_found(self):
        claim = Claim(id="k1", text="Nvidia GPU claim", claim_type="causal", task_id="t1", found_by="document",
                      source_keys=["c41"])
        self.context.client = FakeLLM(json_scripts={
            "agent_skeptic_plan": [SkepticPlan(queries=[SkepticQuery(claim_id="k1", purpose="contradiction", query="Nvidia claim")])],
            "agent_skeptic_verdict": [SkepticVerdicts(challenges=[SkepticVerdict(
                claim_id="k1", verdict="contradicts", evidence_handles=["E999"], note="unsupported")])],
        })
        worker = self.context.tool_ctx.worker
        worker.chunk_results = {"dense": [], "sparse": []}
        result = skeptic_node({"needs_skeptic": True, "skeptic_targets": ["k1"], "claims": [claim],
                               "plan": [Task(id="t1", question="q", kind="causal", agent="document",
                                             entities=["Nvidia"], checklist=[])], "challenges": []}, self.config)
        self.assertEqual(result["challenges"][0].verdict, "none_found")

    def test_graph_entity_outside_task_is_ignored(self):
        claim = Claim(id="k1", text="Nvidia claim", claim_type="causal", task_id="t1", found_by="document",
                      source_keys=["c41"])
        self.context.client = FakeLLM(json_scripts={
            "agent_skeptic_plan": [SkepticPlan(graph_entity="Malaysia", queries=[])],
            "agent_skeptic_verdict": [SkepticVerdicts(challenges=[SkepticVerdict(
                claim_id="k1", verdict="none_found", evidence_handles=[], note="No evidence found.")])],
        })
        result = skeptic_node({"needs_skeptic": True, "skeptic_targets": ["k1"], "claims": [claim],
                               "plan": [Task(id="t1", question="q", kind="causal", agent="document",
                                             entities=["Nvidia"], checklist=[])], "challenges": []}, self.config)
        self.assertEqual(self.context.tool_calls, [])
        self.assertEqual(result["challenges"][0].verdict, "none_found")


if __name__ == "__main__":
    unittest.main()