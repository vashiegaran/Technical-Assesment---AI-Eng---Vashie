from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event
from unittest.mock import patch

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.simple import simple_retrieve_node, simple_summarize_node
from api.db import initialize_database
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext


class MockClient:
    is_mock = True


class SimpleAgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    def make_context(self, worker, *, top_k="5"):
        events = []
        tool_context = ToolContext(self.database_path, worker, {"use_reranker": "false", "top_k": top_k},
                                   date(2026, 12, 28), FakeModels())
        context = RequestContext("r1", "c1", 9999999999, Event(), lambda event, data: events.append((event, data)),
                                 tool_context, EvidenceStore(), MockClient(), UsageLedger())
        return context, {"configurable": {"request_context": context}}, events

    @staticmethod
    def chunk(chunk_id, article_id, text):
        return {"chunk_id": chunk_id, "article_id": article_id, "position": 0, "text": text, "score": 0.9}

    def test_entity_route_retrieves_graph_and_hybrid_then_selects_sources(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.chunk("c41", "a2", "Nvidia paused a Johor GPU deployment."),
                      self.chunk("c52", "a3", "YTL deliveries slowed.")],
            "sparse": [self.chunk("c52", "a3", "YTL deliveries slowed."),
                       self.chunk("c41", "a2", "Nvidia paused a Johor GPU deployment.")],
        })
        context, config, _events = self.make_context(worker)
        state = {"standalone_question": "What happened to Nvidia?", "simple_kind": "entity",
                 "entities": ["Nvidia"], "route": "simple", "unlinked_entities": []}
        result = simple_retrieve_node(state, config)
        self.assertGreaterEqual(len(result["context"]), 2)
        self.assertFalse(result["escalated"])
        self.assertTrue(any(call[0] == "chunks" for call in worker.calls))
        self.assertTrue(context.evidence.all())

    def test_path_route_pins_path_evidence_and_escalates_when_unsupported(self):
        worker = FakeWorker(chunk_results={"dense": [], "sparse": []})
        context, config, events = self.make_context(worker)
        state = {"standalone_question": "How do export controls relate to Nvidia?", "simple_kind": "relation",
                 "entities": ["US Export Controls", "Nvidia"], "route": "simple",
                 "unlinked_entities": ["Malaysia"]}
        result = simple_retrieve_node(state, config)
        self.assertTrue(result["escalated"])
        self.assertEqual(result["route"], "complex")
        self.assertTrue(result["simple_paths"])
        self.assertTrue(any(item[0] == "progress" for item in events))
        selected_keys = {source.key for source in result["context"]}
        path_keys = {key for edge in result["simple_paths"][0].edges for key in edge.chunk_ids}
        self.assertTrue(path_keys <= selected_keys)

    def test_global_route_skips_escalation_and_summarize_drops_unknown_handles(self):
        worker = FakeWorker(chunk_results={"dense": [self.chunk("c41", "a2", "Nvidia paused deployment.")],
                                           "sparse": []},
                            derived_results={"community": []})
        _context, config, _events = self.make_context(worker)
        result = simple_retrieve_node({"standalone_question": "What are the main themes?", "simple_kind": "global",
                                       "entities": [], "route": "simple", "unlinked_entities": []}, config)
        self.assertFalse(result["escalated"])
        summary_context = config["configurable"]["request_context"]
        summary_context.client = FakeLLM(json_scripts={"agent_simple_summarize": [{
            "claims": [{"text": "A grounded claim.", "handles": ["E1"]},
                       {"text": "A claim with an unknown handle.", "handles": ["E999"]}], "gaps": [],
        }]})
        summary = simple_summarize_node({**result, "standalone_question": "What are the main themes?", "entities": []}, config)
        self.assertEqual(len(summary["claims"]), 1)
        self.assertEqual(summary["claims"][0].source_keys, [result["context"][0].key])

    def test_one_good_archive_source_does_not_force_deep_research(self):
        worker = FakeWorker(chunk_results={
            "dense": [self.chunk("c41", "a2", "Nvidia paused a Johor GPU deployment.")],
            "sparse": [],
        })
        _context, config, _events = self.make_context(worker)
        with patch("api.agents.nodes.simple.count_good_sources", return_value=1):
            result = simple_retrieve_node({"standalone_question": "What happened to Nvidia?", "simple_kind": "entity",
                                           "entities": ["Nvidia"], "route": "simple", "unlinked_entities": []}, config)
        self.assertFalse(result["escalated"])


if __name__ == "__main__":
    unittest.main()