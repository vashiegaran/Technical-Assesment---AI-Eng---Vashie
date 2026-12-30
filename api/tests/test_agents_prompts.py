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
from api.agents.profiles import ALL_TOOLS, DOCUMENT, GRAPH, TIMELINE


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
        planner_prompt = build_system(PLANNER_SYSTEM)
        self.assertIn("temporal=true", planner_prompt)
        self.assertIn("hard requirements", planner_prompt)
        for profile in (GRAPH, DOCUMENT, TIMELINE):
            prompt = profile.system_prompt()
            self.assertIn(profile.name, prompt)
            for tool in ALL_TOOLS:
                self.assertIn(tool, prompt)
            self.assertIn("finish", prompt)
        self.assertIn("2", build_system(SKEPTIC_PLAN_SYSTEM, queries_per_claim=2))


if __name__ == "__main__":
    unittest.main()