from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.checklists import build_checklist
from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.reviewer import reviewer_node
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

    def test_reviewer_returns_notes_and_unmet_items_without_dispatching_research(self):
        task = Task(id="t1", question="Find two sources for Nvidia", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t1", "causal", ["Nvidia"]))
        task.checklist[2].met = False
        claim = Claim(id="k1", text="Nvidia GPU news", claim_type="fact", task_id="t1", found_by="document",
                      source_keys=["c1"])
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": "k1", "flag": "ok"}],
            "review_notes": ["State that no second source was found."],
        }]})
        result = reviewer_node({"plan": [task], "claims": [claim], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "gap_round": 0, "gaps": []},
                               self.config)
        self.assertTrue(result["review"].ready)
        self.assertIn("at least 2 sources", result["review"].unmet)
        self.assertEqual(result["review"].notes, ["State that no second source was found."])

    def test_reviewer_dispatches_scoped_followup_once(self):
        task = Task(id="t1", question="What happened to Nvidia in 2025?", kind="temporal", agent="timeline",
                    entities=["Nvidia"], date_from="2025-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        task.checklist[0].met = True
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [],
            "review_notes": ["Find a dated report for the missing event."],
            "followups": [{"task_id": "t1", "question": "Find an archive report identifying a dated Nvidia event in 2025.",
                           "reason": "The event checklist is unmet."}],
        }]})
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "review_round": 0,
                                "gaps": []}, self.config)
        self.assertEqual(result["review_round"], 1)
        self.assertEqual(len(result["review_followup_tasks"]), 1)
        followup = result["review_followup_tasks"][0]
        self.assertEqual((followup.id, followup.agent, followup.kind, followup.entities,
                          followup.date_from, followup.date_to),
                         ("t1", "timeline", "temporal", ["Nvidia"], "2025-01-01", "2025-12-31"))
        self.assertIn("Original task: What happened to Nvidia in 2025?", followup.question)
        self.assertIn("Find an archive report", followup.question)
        self.assertTrue(followup.checklist[0].met)
        self.assertEqual(followup.checklist[-1].id, "t1.review1.1")
        self.assertEqual(result["challenges"], [])

    def test_reviewer_does_not_dispatch_a_second_followup_round(self):
        task = Task(id="t1", question="Find Nvidia evidence", kind="entity_profile", agent="graph",
                    entities=["Nvidia"], checklist=build_checklist("t1", "entity_profile", ["Nvidia"]))
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [], "review_notes": [],
            "followups": [{"task_id": "t1", "question": "Find another Nvidia archive source.",
                           "reason": "Check source coverage."}],
        }]})
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "review_round": 1,
                                "gaps": []}, self.config)
        self.assertEqual(result["review_round"], 1)
        self.assertEqual(result["review_followup_tasks"], [])

    def test_reviewer_ignores_unknown_followup_task_ids(self):
        task = Task(id="t1", question="Find Nvidia evidence", kind="entity_profile", agent="graph",
                    entities=["Nvidia"], checklist=build_checklist("t1", "entity_profile", ["Nvidia"]))
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [], "review_notes": [],
            "followups": [{"task_id": "outside-scope", "question": "Find unrelated evidence.",
                           "reason": "Invalid target."}],
        }]})
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "review_round": 0,
                                "gaps": []}, self.config)
        self.assertEqual(result["review_followup_tasks"], [])
        self.assertEqual(result["review_round"], 0)

    def test_reviewer_reports_temporal_gap_without_dispatching_timeline(self):
        task = Task(id="t1", question="What happened to Nvidia in 2025?", kind="temporal", agent="timeline",
                    entities=["Nvidia"], date_from="2025-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        task.checklist[0].met = False
        fact = Claim(id="k1", text="Nvidia is in the archive", claim_type="fact", task_id="t1",
                     found_by="document", source_keys=["c1"])
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": "k1", "flag": "ok"}],
            "review_notes": ["The requested dated event coverage is incomplete."],
        }]})
        result = reviewer_node({"plan": [task], "claims": [fact], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "gap_round": 0, "gaps": []},
                               self.config)
        self.assertTrue(result["review"].ready)
        self.assertTrue(result["review"].notes)

    def test_reviewer_reports_checklist_gaps_even_without_claims(self):
        task = Task(id="t1", question="Timeline", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        task.checklist[0].met = False
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "gap_round": 0, "gaps": []},
                               self.config)
        self.assertTrue(result["review"].unmet)
        self.assertGreaterEqual(len(result["review_followup_tasks"]), 1)
        self.assertLessEqual(len(result["review_followup_tasks"]), 2)
        self.assertTrue(all(task.agent == "timeline" for task in result["review_followup_tasks"]))

    def test_mock_reviewer_requests_followup_for_conflicting_claim(self):
        task = Task(id="t1", question="Did Nvidia plans change?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t1", "causal", ["Nvidia"]))
        for item in task.checklist:
            item.met = True
        claim = Claim(id="k1", text="Nvidia changed plans", claim_type="causal", task_id="t1",
                      found_by="document", source_keys=["c1"])
        challenge = Challenge(claim_id="k1", verdict="alternative_explanation", evidence_keys=["c1"],
                              note="A source reports another possible cause.", searches_run=1)
        result = reviewer_node({"plan": [task], "claims": [claim], "challenges": [challenge],
                                "merged_checklists": task.checklist, "findings": [], "review_round": 0,
                                "gaps": []}, self.config)
        self.assertLessEqual(len(result["review_followup_tasks"]), 2)
        self.assertTrue(any("verify or contextualize" in task.question
                    for task in result["review_followup_tasks"]))

    def test_reviewer_can_note_temporal_evidence_gaps(self):
        task = Task(id="t1", question="What happened to Nvidia in 2025?", kind="temporal", agent="timeline",
                    entities=["Nvidia"], date_from="2025-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        fact = Claim(id="k1", text="Nvidia is in the archive", claim_type="fact", task_id="t1",
                     found_by="document", source_keys=["c1"])
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": "k1", "flag": "ok"}],
            "review_notes": ["Look for a dated source before asserting this event."],
        }]})
        result = reviewer_node({"plan": [task], "claims": [fact], "challenges": [],
                                "merged_checklists": task.checklist, "findings": [], "gap_round": 0, "gaps": []},
                               self.config)
        self.assertEqual(result["review"].notes, ["Look for a dated source before asserting this event."])

    def test_event_claims_are_included_in_the_llm_review(self):
        event = Claim(id="k1", text="2024-07-30: Opening of AirTrunk JHB1", claim_type="event", task_id="t1",
                      found_by="timeline", source_keys=["c1"])
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": "k1", "flag": "ok"}], "review_notes": []}]})
        reviewer_node({"plan": [], "claims": [event], "challenges": [], "merged_checklists": [],
                       "findings": [], "gaps": []}, self.config)
        self.assertEqual(len(self.context.client.calls), 1)
        self.assertEqual(event.flag, "ok")

    def _claims_with_sources(self):
        self.evidence.add(Source(key="c2", type="archive", chunk_id="c2", article_id="a2", title="AWS",
                                 text="AWS will invest RM29.2 billion in a Malaysia cloud region."))
        self.evidence.add(Source(key="c3", type="archive", chunk_id="c3", article_id="a3", title="Google",
                                 text="Google plans a RM9.4 billion data centre in Malaysia."))
        return [
            Claim(id="k1", text="Nvidia facts expanded", claim_type="fact", task_id="t1", found_by="document",
                  source_keys=["c1"]),
            Claim(id="k2", text="AWS will invest RM29.2 billion in a Malaysia cloud region", claim_type="fact",
                  task_id="t1", found_by="document", source_keys=["c2"]),
            Claim(id="k3", text="Google plans a RM9.4 billion data centre in Malaysia", claim_type="fact",
                  task_id="t1", found_by="document", source_keys=["c3"]),
        ]

    def _review(self, claims, flagged):
        self.context.client = FakeLLM(json_scripts={"agent_reviewer": [{
            "claim_flags": [{"claim_id": claim_id, "flag": "unsupported"} for claim_id in flagged],
            "review_notes": []}]})
        reviewer_node({"plan": [], "claims": claims, "challenges": [], "merged_checklists": [],
                       "findings": [], "gaps": []}, self.config)
        return {claim.id: claim.flag for claim in claims}

    def test_rejecting_every_claim_is_overturned_when_sources_match_the_claims(self):
        claims = self._claims_with_sources()
        self.assertEqual(self._review(claims, ["k1", "k2", "k3"]), {"k1": "ok", "k2": "ok", "k3": "ok"})

    def test_majority_rejection_still_drops_a_claim_its_source_does_not_support(self):
        claims = self._claims_with_sources()
        claims[0].text = "Quarterly semiconductor tariffs doubled sharply"
        self.assertEqual(self._review(claims, ["k1", "k2", "k3"]),
                         {"k1": "unsupported", "k2": "ok", "k3": "ok"})

    def test_a_minority_of_unsupported_flags_is_left_alone(self):
        claims = self._claims_with_sources()
        self.assertEqual(self._review(claims, ["k3"]), {"k1": "ok", "k2": "ok", "k3": "unsupported"})

    def test_claims_without_sources_stay_unsupported_even_in_a_mass_rejection(self):
        claims = self._claims_with_sources()
        claims[0].source_keys = []
        self.assertEqual(self._review(claims, ["k1", "k2", "k3"]),
                         {"k1": "unsupported", "k2": "ok", "k3": "ok"})

    def test_timeline_event_gap_is_reported_for_writer(self):
        task = Task(id="t1", question="Timeline", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t1", "temporal", ["Nvidia"]))
        for item in task.checklist:
            item.met = item.rule != "has_event"
        result = reviewer_node({"plan": [task], "claims": [], "challenges": [], "merged_checklists": task.checklist,
                                "findings": [], "gap_round": 0, "gaps": []}, self.config)
        self.assertTrue(result["review"].ready)
        self.assertEqual(result["gaps"], ["what happened"])


if __name__ == "__main__":
    unittest.main()