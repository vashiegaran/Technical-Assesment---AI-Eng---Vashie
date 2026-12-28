from datetime import date
import unittest

from api.agents.mocks import (
    mock_intent,
    mock_planner,
    mock_research_finalize,
    mock_simple_summarize,
    mock_skeptic_plan,
    mock_skeptic_verdicts,
    mock_writer_text,
    stream_words,
)
from api.agents.types import Claim, Challenge


class MockAgentTests(unittest.TestCase):
    def test_mock_intent_routes_and_extracts_time_deterministically(self):
        self.assertEqual(mock_intent("What is Nvidia?", linked_entities=["Nvidia"]).route, "simple")
        self.assertEqual(mock_intent("What is the weather in Penang?", linked_entities=[]).route, "chitchat")
        complex_result = mock_intent("How did export controls affect Nvidia in Malaysia between 2023 and 2025?",
                                     linked_entities=["Nvidia", "Malaysia"], today=date(2026, 12, 28))
        self.assertEqual(complex_result.route, "complex")
        self.assertEqual(complex_result.time_expression, "between 2023 and 2025")
        self.assertTrue(complex_result.causal)

    def test_mock_intent_rewrites_followup_using_history(self):
        result = mock_intent("What about them?", linked_entities=["AMD"], history=[{"entities": ["Nvidia"]}])
        self.assertIn("Nvidia", result.standalone_question)

    def test_planner_mock_deterministic_and_bounded(self):
        first = mock_planner("What is Nvidia and what changed between 2023 and 2025?",
                             entities=["Nvidia"], date_from="2023-01-01", date_to="2025-12-31")
        second = mock_planner("What is Nvidia and what changed between 2023 and 2025?",
                              entities=["Nvidia"], date_from="2023-01-01", date_to="2025-12-31")
        self.assertEqual(first, second)
        self.assertLessEqual(len(first.tasks), 3)
        self.assertIn(first.tasks[0].kind, {"entity_profile", "temporal", "relation"})

    def test_finalize_summarize_skeptic_and_writer_mocks_validate(self):
        sources = [{"handle": "E1", "text": "Nvidia paused a Johor GPU deployment in 2025.", "title": "A"}]
        finalized = mock_research_finalize("What happened to Nvidia?", sources, ["Nvidia"])
        summarized = mock_simple_summarize("What happened to Nvidia?", sources, ["Nvidia"])
        self.assertEqual(finalized.claims[0].handles, ["E1"])
        self.assertEqual(summarized.claims[0].handles, ["E1"])
        claim = Claim(id="k1", text="Nvidia deployment", claim_type="causal", task_id="t1", found_by="document",
                      source_keys=["c41"])
        plan = mock_skeptic_plan([claim], ["Nvidia"])
        self.assertEqual(len(plan.queries), 2)
        verdict = mock_skeptic_verdicts([claim], {"k1": [{"handle": "E2", "text": "However, power limits slowed the project."}]})
        self.assertEqual(verdict.challenges[0].verdict, "alternative_explanation")
        challenge = Challenge(claim_id="k1", verdict="alternative_explanation", evidence_keys=["c77"],
                              note="Another cause was reported.", searches_run=1)
        output = mock_writer_text([claim], [challenge], {"k1": [1], "challenge:k1": [2]}, ["No 2024 events"])
        self.assertTrue(output.startswith("## Summary"))
        self.assertNotIn("[Mock]", output)
        self.assertEqual(output.count("Nvidia deployment [1]"), 1)
        self.assertIn("<<<SUMMARY>>>", output)
        self.assertIn("[2]", output)
        self.assertEqual("".join(stream_words("one two", delay=0)), "one two")


if __name__ == "__main__":
    unittest.main()