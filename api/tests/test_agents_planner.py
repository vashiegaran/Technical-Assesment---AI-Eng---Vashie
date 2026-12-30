from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.planner import fan_out, planner_node
from api.agents.types import Plan
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext


class MockClient:
    is_mock = True


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []
        self.context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), MockClient(), UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_mock_plan_maps_task_kind_and_inherits_dates(self):
        state = {"standalone_question": "How did export controls affect Nvidia and what changed between 2023 and 2025?",
                 "entities": ["US Export Controls", "Nvidia", "Malaysia"], "date_from": "2023-01-01",
                 "date_to": "2025-12-31", "assumptions": []}
        result = planner_node(state, self.config)
        self.assertGreaterEqual(len(result["plan"]), 1)
        self.assertLessEqual(len(result["plan"]), 3)
        self.assertTrue(all(task.date_from == "2023-01-01" and task.date_to == "2025-12-31" for task in result["plan"]))
        self.assertTrue(all(task.agent in {"graph", "document", "timeline"} for task in result["plan"]))
        self.assertTrue(any(name == "plan" for name, _ in self.events))

    def test_real_plan_drops_unknown_entities_downgrades_and_rejects_wider_dates(self):
        self.context.client = FakeLLM(json_scripts={"agent_planner": [{
            "tasks": [
                {"question": "Compare Nvidia and ghost", "kind": "multi_hop", "entities": ["Nvidia", "ghost"],
                 "date_from": "2020-01-01", "date_to": "2026-01-01"},
                {"question": "Nvidia again", "kind": "entity_profile", "entities": ["Nvidia"]},
            ]
        }]})
        result = planner_node({"standalone_question": "Compare Nvidia in 2023-2025", "entities": ["Nvidia"],
                               "date_from": "2023-01-01", "date_to": "2025-12-31"}, self.config)
        self.assertEqual(len(result["plan"]), 1)
        task = result["plan"][0]
        self.assertEqual(task.kind, "entity_profile")
        self.assertEqual(task.agent, "graph")
        self.assertEqual((task.date_from, task.date_to), ("2023-01-01", "2025-12-31"))

    def test_comparison_and_timeline_requirements_create_document_and_temporal_tasks(self):
        self.context.client = FakeLLM(json_scripts={"agent_planner": [{
            "tasks": [{"question": "What is Malaysia's semiconductor ecosystem?", "kind": "entity_profile",
                       "entities": ["Malaysia"]}]
        }]})
        state = {"original_question": "Compare ASE and Google and build a chronological timeline.",
                 "standalone_question": "How is Malaysia developing its AI infrastructure?",
                 "entities": ["Malaysia", "ASE", "Google"], "comparison": True, "temporal": True}
        result = planner_node(state, self.config)
        self.assertEqual([task.kind for task in result["plan"]], ["temporal", "comparison", "entity_profile"])
        self.assertEqual(result["plan"][0].agent, "timeline")
        self.assertEqual(result["plan"][1].kind, "comparison")
        self.assertEqual(result["plan"][1].agent, "document")
        self.assertEqual([item.rule for item in result["plan"][1].checklist[:3]],
                         ["entity_covered:Malaysia", "entity_covered:ASE", "entity_covered:Google"])
        self.assertEqual(result["plan"][1].question, state["original_question"])

    def test_causal_signal_forces_a_document_causal_task(self):
        self.context.client = FakeLLM(json_scripts={"agent_planner": [{
            "tasks": [{"question": "Who is MIDA?", "kind": "global", "entities": ["Malaysia"]}]}]})
        state = {"original_question": "Did Nvidia lead to more projects in Malaysia?",
                 "standalone_question": "Did Nvidia lead to more projects in Malaysia?",
                 "entities": ["Nvidia", "Malaysia"], "causal": True}
        result = planner_node(state, self.config)
        causal = [task for task in result["plan"] if task.kind == "causal"]
        self.assertEqual(len(causal), 1)
        self.assertEqual(causal[0].agent, "document")

    def test_lookup_task_keeps_no_entities_and_runs_on_the_document_agent(self):
        self.context.client = FakeLLM(json_scripts={"agent_planner": [{"tasks": [
            {"question": "Compare the investments.", "kind": "comparison", "entities": ["Nvidia", "Malaysia"]},
            {"question": "Which government agencies are named and what do they do?", "kind": "lookup",
             "entities": []},
        ]}]})
        state = {"original_question": "Compare the investments and name the agencies.",
                 "standalone_question": "Compare the investments and name the agencies.",
                 "entities": ["Nvidia", "Malaysia"], "comparison": True, "temporal": True, "causal": True}
        result = planner_node(state, self.config)
        self.assertEqual([task.kind for task in result["plan"]], ["temporal", "comparison", "causal", "lookup"])
        lookup = result["plan"][3]
        self.assertEqual((lookup.agent, lookup.entities), ("document", []))
        self.assertEqual([item.rule for item in lookup.checklist], ["llm", "min_sources:2"])

    def test_plan_is_capped_at_four_tasks_and_distinct_lookups_are_both_kept(self):
        lookups = [{"question": f"Which {topic} are named?", "kind": "lookup", "entities": []}
                   for topic in ("agencies", "people", "companies", "places", "products")]
        self.context.client = FakeLLM(json_scripts={"agent_planner": [{"tasks": lookups}]})
        result = planner_node({"standalone_question": "Name things.", "entities": ["Nvidia"]}, self.config)
        self.assertEqual(len(result["plan"]), 4)
        self.assertEqual(len({task.question for task in result["plan"]}), 4)

    def test_comparison_checklist_covers_every_requested_entity(self):
        from api.agents.checklists import build_checklist

        checklist = build_checklist("t1", "comparison", ["ASE", "Google", "AWS"])
        self.assertEqual([item.rule for item in checklist[:3]],
                         ["entity_covered:ASE", "entity_covered:Google", "entity_covered:AWS"])

    def test_fan_out_returns_one_send_per_task(self):
        result = planner_node({"standalone_question": "What is Nvidia and what happened in 2025?",
                               "entities": ["Nvidia"], "date_from": "2025-01-01", "date_to": "2025-12-31"},
                              self.config)
        sends = fan_out({"plan": result["plan"], "gap_round": 1})
        self.assertEqual(len(sends), len(result["plan"]))


if __name__ == "__main__":
    unittest.main()
class PlannedTaskTruncationTests(unittest.TestCase):
    def test_extra_checklist_over_limit_is_truncated_not_rejected(self):
        from api.agents.types import Plan
        plan = Plan.model_validate({"tasks": [{"question": "q", "kind": "comparison",
                                               "extra_checklist": ["a", "b", "c"]}]})
        self.assertEqual(plan.tasks[0].extra_checklist, ["a", "b"])
