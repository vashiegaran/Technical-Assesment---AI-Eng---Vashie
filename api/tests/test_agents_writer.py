from datetime import date
from pathlib import Path
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.limits import MAX_ANSWER_SOURCES, SUMMARY_MARKER
from api.agents.nodes.writer import build_writer_payload, number_sources, writer_node
from api.agents.types import Challenge, Claim, Review
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels
from api.tools.common import ToolContext
from api.tools.types import Source


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.evidence = EvidenceStore()
        self.client = FakeLLM()
        self.context = RequestContext(
            "r1", "c1", 9999999999, Event(), lambda event, data: self.events.append((event, data)),
            ToolContext(Path("app.db"), None, {}, date(2026, 12, 28), FakeModels()), self.evidence,
            self.client, UsageLedger(),
        )
        self.config = {"configurable": {"request_context": self.context}}

    def claim(self, identifier, keys, flag="ok", text=None):
        return Claim(id=identifier, text=text or f"claim {identifier}", claim_type="fact", task_id="t1",
                     found_by="document", source_keys=keys, flag=flag)

    def add_source(self, key, article_id=None, text="evidence"):
        return self.evidence.add(Source(key=key, type="archive", chunk_id=key, article_id=article_id,
                                        title=key, text=text))

    def test_number_sources_follows_claim_order_and_excludes_unsupported(self):
        self.add_source("c1", "a1")
        self.add_source("c2", "a2")
        self.add_source("c3", "a3")
        claims = [self.claim("k1", ["c2", "c1"]), self.claim("k2", ["c3"], flag="unsupported")]
        sources, citations, usable = number_sources({"claims": claims, "challenges": []}, self.evidence)
        self.assertEqual([source.key for source in sources], ["c2", "c1"])
        self.assertEqual(citations["k1"], [1, 2])
        self.assertEqual([claim.id for claim in usable], ["k1"])

    def test_challenge_sources_are_citable_after_claim_evidence(self):
        self.add_source("claim", "a1")
        self.add_source("counter", "a2")
        claim = self.claim("k1", ["claim"])
        challenge = Challenge(claim_id="k1", verdict="alternative_explanation", evidence_keys=["counter"],
                              note="Another cause was reported.", searches_run=1)
        sources, citations, _ = number_sources({"claims": [claim], "challenges": [challenge]}, self.evidence)
        self.assertEqual([source.key for source in sources], ["claim", "counter"])
        self.assertEqual(citations["challenge:k1"], [2])

    def test_citations_outside_the_numbered_sources_are_removed(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"], text="Nvidia makes GPUs.")
        self.client.stream_scripts["agent_writer"] = [["Nvidia makes GPUs [1][16]. Also true [17].\n<<<SUMMARY>>>Short summary that is long enough."]]
        result = writer_node({"standalone_question": "q", "claims": [claim], "challenges": [], "gaps": [],
                              "findings": []}, self.config)
        self.assertEqual(result["answer"], "Nvidia makes GPUs [1]. Also true .")

    def test_sources_from_same_article_share_one_citation_number(self):
        self.add_source("article-part-1", "article-1", "First excerpt")
        self.add_source("article-part-2", "article-1", "Second excerpt")
        claim = self.claim("k1", ["article-part-1", "article-part-2"])
        sources, citations, _ = number_sources({"claims": [claim], "challenges": []}, self.evidence)
        self.assertEqual(len(sources), 1)
        self.assertEqual(citations["k1"], [1])

    def test_writer_payload_reports_unlinked_entities(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"])
        sources, citations, retained = number_sources({"claims": [claim], "challenges": []}, self.evidence)
        payload = build_writer_payload({"standalone_question": "q", "claims": retained, "gaps": [],
                                        "unlinked_entities": ["AMD", "Infineon"]}, sources, citations, retained)
        self.assertEqual(payload["unlinked_entities"], ["AMD", "Infineon"])

    def test_writer_payload_includes_reviewer_notes_and_checklist_gaps(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"])
        sources, citations, retained = number_sources({"claims": [claim], "challenges": []}, self.evidence)
        review = Review(ready=True, claim_flags={"k1": "hedge"},
                unmet=["stated objective missing"], notes=["Do not imply a causal link."])
        payload = build_writer_payload({"standalone_question": "q", "claims": retained, "gaps": [],
                                        "review": review}, sources, citations, retained)
        self.assertEqual(payload["review"], {"claim_flags": {"k1": "hedge"},
                                             "unmet_checklist_items": ["stated objective missing"],
                                             "notes": ["Do not imply a causal link."]})

    def test_writer_hides_internal_coverage_and_tool_errors(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"])
        sources, citations, retained = number_sources({"claims": [claim], "challenges": []}, self.evidence)
        payload = build_writer_payload({"standalone_question": "question", "claims": retained,
                                        "gaps": ["Coverage gap: at least 2 sources",
                                                 "Tool community_search failed: invalid_arguments"]},
                                       sources, citations, retained)
        self.assertEqual(payload["gaps"], ["at least 2 sources"])

    def test_source_event_precedes_tokens_and_summary_marker_is_never_streamed(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"], text="Nvidia manufactures GPUs.")
        self.client.stream_scripts["agent_writer"] = [["Answer cites [1]. <<<SUM", "MARY>>>private summary that is longer than twenty chars"]]
        result = writer_node({"standalone_question": "What does Nvidia make?", "claims": [claim], "challenges": [],
                              "gaps": [], "findings": []}, self.config)
        names = [name for name, _ in self.events]
        self.assertLess(names.index("sources"), names.index("token"))
        streamed = "".join(data["text"] for name, data in self.events if name == "token")
        self.assertNotIn(SUMMARY_MARKER, streamed)
        self.assertNotIn("private summary", streamed)
        self.assertIn("Answer cites [1].", streamed)
        self.assertEqual(result["answer_summary"], "private summary that is longer than twenty chars")

    def test_mock_writer_returns_demo_mode_without_mock_prefix_or_summary_marker(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"], text="Nvidia makes GPUs.")
        self.client.is_mock = True
        result = writer_node({"standalone_question": "What does Nvidia make?", "claims": [claim], "challenges": [],
                              "gaps": [], "findings": []}, self.config)
        streamed = "".join(data["text"] for name, data in self.events if name == "token")
        self.assertEqual(result["answer_mode"], "demo")
        self.assertFalse(result["answer"].startswith("[Mock]"))
        self.assertNotIn(SUMMARY_MARKER, streamed)
        self.assertTrue(result["answer_summary"])

    def test_deadline_fallback_is_marked_separately_from_demo_mode(self):
        self.add_source("c1", "a1")
        claim = self.claim("k1", ["c1"], text="Nvidia makes GPUs.")
        self.context.deadline = 0
        self.client.is_mock = False
        result = writer_node({"standalone_question": "What does Nvidia make?", "claims": [claim], "challenges": [],
                              "gaps": [], "findings": []}, self.config)
        self.assertEqual(result["answer_mode"], "fallback")
        self.assertEqual(result["error"], "timeout_partial")

    def test_source_cap_and_payload_budget(self):
        claims = []
        for index in range(MAX_ANSWER_SOURCES + 2):
            key = f"c{index}"
            self.add_source(key, f"a{index}")
            claims.append(self.claim(f"k{index}", [key], text="claim " + "evidence " * 1000))
        sources, citations, retained = number_sources({"claims": claims, "challenges": []}, self.evidence)
        self.assertLessEqual(len(sources), MAX_ANSWER_SOURCES)
        payload = build_writer_payload({"standalone_question": "answer", "claims": retained, "gaps": []},
                                       sources, citations, retained)
        self.assertLessEqual(len(str(payload)) / 4, 10_000)


if __name__ == "__main__":
    unittest.main()