import unittest

from api.agents.prompts import (
    INJECTION_CLAUSE,
    INTENT_SYSTEM,
    PLANNER_SYSTEM,
    RESEARCH_STEP_SYSTEM,
    RESEARCH_FINALIZE_SYSTEM,
    SIMPLE_SUMMARIZE_SYSTEM,
    SKEPTIC_PLAN_SYSTEM,
    SKEPTIC_VERDICT_SYSTEM,
    REVIEWER_SYSTEM,
    WRITER_SYSTEM,
    VERIFIER_SYSTEM,
    build_system,
)


class PromptTests(unittest.TestCase):
    def test_source_prompts_append_injection_clause(self):
        templates = [RESEARCH_FINALIZE_SYSTEM, SIMPLE_SUMMARIZE_SYSTEM, SKEPTIC_VERDICT_SYSTEM,
                     REVIEWER_SYSTEM, WRITER_SYSTEM, VERIFIER_SYSTEM]
        for template in templates:
            with self.subTest(template=template[:20]):
                self.assertTrue(build_system(template).endswith(INJECTION_CLAUSE))

    def test_templates_are_non_empty_and_placeholders_resolve(self):
        values = [INTENT_SYSTEM, PLANNER_SYSTEM, RESEARCH_STEP_SYSTEM, RESEARCH_FINALIZE_SYSTEM,
                  SIMPLE_SUMMARIZE_SYSTEM, SKEPTIC_PLAN_SYSTEM, SKEPTIC_VERDICT_SYSTEM,
                  REVIEWER_SYSTEM, WRITER_SYSTEM, VERIFIER_SYSTEM]
        for prompt in values:
            self.assertTrue(prompt.strip())
        self.assertIn("uploaded news archive", build_system(INTENT_SYSTEM))
        self.assertIn("graph", build_system(RESEARCH_STEP_SYSTEM, agent="graph"))
        self.assertIn("2", build_system(SKEPTIC_PLAN_SYSTEM, queries_per_claim=2))


if __name__ == "__main__":
    unittest.main()