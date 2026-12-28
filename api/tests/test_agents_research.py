from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.checklists import build_checklist
from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.research import research_node
from api.agents.types import Task
from api.db import initialize_database
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext


class MockClient:
    is_mock = True


class ResearchAgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []

    def make_config(self, worker, client=None):
        context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(self.database_path, worker, {"use_reranker": "false"}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), client or MockClient(), UsageLedger())
        return {"configurable": {"request_context": context}}, context

    def test_graph_researcher_produces_relationship_claims_with_per_hop_sources(self):
        config, context = self.make_config(FakeWorker())
        task = Task(id="t1", question="How are controls linked to Malaysia?", kind="multi_hop", agent="graph",
                    entities=["US Export Controls", "Malaysia"], date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "multi_hop", ["US Export Controls", "Malaysia"]))
        output = research_node({"task": task, "round": 0}, config)
        finding = output["findings"][0]
        self.assertGreaterEqual(len(finding.paths), 1, repr(finding))
        self.assertEqual([claim.claim_type for claim in finding.claims], ["relationship"] * 3)
        self.assertTrue(all(claim.source_keys for claim in finding.claims))
        self.assertTrue(all(item.met for item in finding.checklist))
        self.assertEqual(finding.tool_calls[0].tool, "path_search")

    def test_document_researcher_uses_mock_step_and_cited_finalize_claims(self):
        worker = FakeWorker(chunk_results={
            "dense": [
                {"chunk_id": "c41", "article_id": "a2", "position": 0,
                 "text": "Nvidia paused a Johor GPU deployment after the April licence requirement.", "score": 0.9},
                {"chunk_id": "c52", "article_id": "a3", "position": 0,
                 "text": "YTL said Nvidia GPU deliveries slowed after the April rule.", "score": 0.8},
            ],
            "sparse": [],
        })
        config, context = self.make_config(worker)
        task = Task(id="t3", question="What evidence shows an effect?", kind="causal", agent="document",
                    entities=["Nvidia", "Malaysia"], checklist=build_checklist("t3", "causal", ["Nvidia", "Malaysia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(finding.agent, "document")
        self.assertTrue(finding.claims, repr(finding))
        self.assertTrue(all(claim.source_keys for claim in finding.claims))
        self.assertTrue(any(call.tool == "hybrid_search" for call in finding.tool_calls))
        self.assertTrue(any(event == "finding" for event, _ in self.events))

    def test_timeline_researcher_is_deterministic_and_reports_missing_year(self):
        config, _context = self.make_config(FakeWorker())
        task = Task(id="t2", question="What happened from 2023 to 2025?", kind="temporal", agent="timeline",
                    entities=["Nvidia", "US Export Controls"], date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t2", "temporal", ["Nvidia", "US Export Controls"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(finding.agent, "timeline")
        self.assertEqual(len(finding.claims), 3)
        self.assertIn("No events found for 2024", finding.gaps)
        self.assertEqual([call.tool for call in finding.tool_calls], ["timeline_search"])

    def test_failure_is_returned_as_finding_gap(self):
        worker = FakeWorker()
        worker.raise_error = True
        config, _context = self.make_config(worker)
        task = Task(id="t", question="What caused the change?", kind="causal", agent="document",
                entities=["Nvidia", "Malaysia"], checklist=build_checklist("t", "causal", ["Nvidia", "Malaysia"]))
        finding = research_node({"task": task}, config)["findings"][0]
        self.assertTrue(any("index_not_ready" in gap for gap in finding.gaps))
        self.assertEqual(finding.agent, "document")


if __name__ == "__main__":
    unittest.main()