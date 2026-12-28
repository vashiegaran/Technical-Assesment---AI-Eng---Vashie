from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.checklists import build_checklist
from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.reviewer import reviewer_node, route_after_review
from api.agents.types import Challenge, Claim, Finding, Task, ToolCallLog
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels
from api.tools.common import ToolContext
from api.tools.types import Source


class MockClient:
    is_mock = True


class ReviewerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.evidence = EvidenceStore()
        self.evidence.add(Source(key="c1", type="archive", chunk_id="c1", article_id="a1", title="A", text="Nvidia facts"))
        self.context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(Path("app.db"), None, {}, date(2026, 12, 28), FakeModels()),
            self.evidence, MockClient(), UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_contradiction_forces_hedge_and_no_retryable_gap_is_ready(self):
        task = Task(id="t1", question="What happened?", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2025-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        checklist = task.checklist
        checklist[0].met = True
        claim = Claim(id="k1", text="Nvidia changed plans", claim_type="causal", task_id="t1", found_by="document",
                      source_keys=["c1"])
        challenge = Challenge(claim_id="k1", verdict="contradicts", evidence_keys=["c1"], note="Conflict", searches_run=1)
        result = reviewer_node({"plan": [task], "claims": [claim], "challenges": [challenge],
                                "merged_checklists": checklist, "findings": [], "gap_round": 1,
                                "gaps": []}, self.config)
        self.assertTrue(result["review"].ready)
        self.assertEqual(claim.flag, "hedge")
        self.assertEqual(route_after_review(result), "writer")

    def test_retryable_gap_creates_one_document_gap_task(self):
        task = Task(id="t1", question="Find two sources for Nvidia", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t1", "causal", ["Nvidia"]))
        task.checklist[2].met = False
        claim = Claim(id="k1", text="Nvidia GPU news", claim_type="fact", task_id="t1", found_by="document",
                      source_keys=["c1"])
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": "k1", "flag": "ok", "note": "supported"}],
            "gap_queries": [{"task_id": "t1", "query": "Nvidia second independent source"}],
        }]})
        result = reviewer_node({"plan": [task], "claims": [claim], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "gap_round": 0, "gaps": []},
                               self.config)
        self.assertFalse(result["review"].ready)
        gap = result["review"].gap_tasks[0]
        self.assertEqual(gap.id, "g1")
        self.assertEqual(gap.agent, "document")
        self.assertEqual(gap.hints["query"], "Nvidia second independent source")
        self.assertEqual(len(route_after_review(result)), 1)

    def test_non_retryable_timeline_gap_is_reported_without_task(self):
        task = Task(id="t1", question="Timeline", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        for item in task.checklist:
            item.met = item.rule != "has_event"
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [], "merged_checklists": task.checklist,
                                "findings": [], "gap_round": 0, "gaps": []}, self.config)
        self.assertTrue(result["review"].ready)
        self.assertEqual(result["review"].gap_tasks, [])
        self.assertEqual(result["gaps"], ["Coverage gap: what happened"])


if __name__ == "__main__":
    unittest.main()