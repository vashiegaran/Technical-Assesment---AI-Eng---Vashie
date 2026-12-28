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

    def test_fan_out_returns_one_send_per_task(self):
        result = planner_node({"standalone_question": "What is Nvidia and what happened in 2025?",
                               "entities": ["Nvidia"], "date_from": "2025-01-01", "date_to": "2025-12-31"},
                              self.config)
        sends = fan_out({"plan": result["plan"], "gap_round": 1})
        self.assertEqual(len(sends), len(result["plan"]))


if __name__ == "__main__":
    unittest.main()