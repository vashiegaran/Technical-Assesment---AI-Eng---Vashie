from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import tempfile
import time
import unittest
from threading import Event

from api.agents.budget import BudgetedClient, BudgetExceeded, RequestBudget
from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.types import Plan
from api.llm.usage import UsageLedger, UsageRecord
from api.tests.agent_fixtures import FakeLLM, FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext


def record(tokens_in=100, node="agent_intent"):
    return UsageRecord(node, "m", tokens_in, 10, 1, None)


class RequestBudgetTests(unittest.TestCase):
    def test_research_nodes_cannot_use_the_capacity_reserved_downstream(self):
        budget = RequestBudget(UsageLedger(), llm_call_cap=10, reserve_calls=4)
        for _ in range(6):
            budget.reserve_llm_call("agent_research_step")
        with self.assertRaises(BudgetExceeded):
            budget.reserve_llm_call("agent_research_step")
        for _ in range(4):
            budget.reserve_llm_call("agent_writer")
        with self.assertRaises(BudgetExceeded):
            budget.reserve_llm_call("agent_writer")

    def test_completed_calls_count_against_the_budget(self):
        ledger = UsageLedger()
        budget = RequestBudget(ledger, llm_call_cap=5, reserve_calls=2)
        for _ in range(3):
            ledger.add(record())
        self.assertFalse(budget.research_llm_available())
        self.assertTrue(budget.research_llm_available(calls=0))
        budget.reserve_llm_call("agent_reviewer")
        self.assertFalse(budget.over_budget())
        ledger.add(record())
        budget.release_llm_call(0)
        ledger.add(record())
        self.assertTrue(budget.over_budget())

    def test_input_tokens_are_reserved_for_downstream_stages(self):
        ledger = UsageLedger()
        budget = RequestBudget(ledger, input_token_cap=1000, reserve_input_tokens=400)
        ledger.add(record(tokens_in=300))
        with self.assertRaises(BudgetExceeded):
            budget.reserve_llm_call("agent_research_step", estimated_tokens=400)
        budget.reserve_llm_call("agent_research_step", estimated_tokens=250)
        budget.reserve_llm_call("agent_writer", estimated_tokens=400)
        with self.assertRaises(BudgetExceeded):
            budget.reserve_llm_call("agent_writer", estimated_tokens=100)

    def test_parallel_reservations_cannot_exceed_the_cap(self):
        budget = RequestBudget(UsageLedger(), llm_call_cap=12, reserve_calls=2)

        def attempt(_index):
            try:
                budget.reserve_llm_call("agent_research_step")
                return True
            except BudgetExceeded:
                return False

        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(attempt, range(60)))
        self.assertEqual(sum(results), 10)

    def test_tool_calls_are_capped_per_branch(self):
        budget = RequestBudget(tool_call_cap=2)
        self.assertTrue(budget.reserve_tool_call("t1:0"))
        self.assertTrue(budget.reserve_tool_call("t1:0"))
        self.assertFalse(budget.reserve_tool_call("t1:0"))
        self.assertTrue(budget.reserve_tool_call("t2:0"))
        self.assertEqual(budget.tool_calls_left("t1:0"), 0)
        self.assertEqual(budget.tool_calls_left("t2:0"), 1)
        self.assertEqual(budget.snapshot()["tool_calls_by_branch"], {"t1:0": 2, "t2:0": 1})

    def test_snapshot_reports_usage_and_reserve(self):
        ledger = UsageLedger()
        budget = RequestBudget(ledger)
        ledger.add(record(tokens_in=120, node="agent_research_step"))
        ledger.add(record(tokens_in=80, node="agent_intent"))
        snapshot = budget.snapshot()
        self.assertEqual((snapshot["llm_calls_used"], snapshot["research_llm_calls"]), (2, 1))
        self.assertEqual(snapshot["input_tokens"], 200)
        self.assertEqual(snapshot["llm_call_cap"], 30)
        self.assertGreater(snapshot["llm_calls_reserved_downstream"], 0)


class BudgetedClientTests(unittest.TestCase):
    def test_four_research_branches_fit_inside_the_research_share_of_the_call_budget(self):
        from api.agents.limits import MAX_RESEARCH_STEPS, MAX_TASKS, MAX_LLM_CALLS, DOWNSTREAM_RESERVE_CALLS
        per_branch = MAX_RESEARCH_STEPS + 1  # decision steps plus the text-claim call
        intent_and_planner, timeline_extractions = 2, 2
        research_pool = MAX_LLM_CALLS - DOWNSTREAM_RESERVE_CALLS - intent_and_planner
        self.assertLessEqual(MAX_TASKS * per_branch + timeline_extractions, research_pool)
    def test_calls_pass_through_and_release_their_reservation(self):
        budget = RequestBudget(UsageLedger(), llm_call_cap=2)
        inner = FakeLLM(json_scripts={"agent_planner": [{"tasks": []}]}, text_scripts={"x": ["hi"]})
        client = BudgetedClient(inner, budget)
        self.assertFalse(client.is_mock)
        self.assertEqual(client.json(role="strong", system="s", user="u", schema=Plan, node="agent_planner"), Plan(tasks=[]))
        self.assertEqual(client.text(role="fast", system="s", user="u", node="x"), "hi")
        self.assertFalse(budget.over_budget())

    def test_call_over_the_cap_is_refused_before_reaching_the_model(self):
        budget = RequestBudget(UsageLedger(), llm_call_cap=1)
        inner = FakeLLM(text_scripts={"x": ["one", "two"]})
        client = BudgetedClient(inner, budget)
        budget.reserve_llm_call("x")
        with self.assertRaises(BudgetExceeded):
            client.text(role="fast", system="s", user="u", node="x")
        self.assertEqual(inner.calls, [])

    def test_stream_reserves_eagerly_and_releases_when_exhausted(self):
        budget = RequestBudget(UsageLedger(), llm_call_cap=1)
        inner = FakeLLM(stream_scripts={"agent_writer": [["a", "b"]]})
        client = BudgetedClient(inner, budget)
        chunks = client.stream(role="strong", system="s", user="u", node="agent_writer")
        with self.assertRaises(BudgetExceeded):
            client.stream(role="strong", system="s", user="u", node="agent_writer")
        self.assertEqual(list(chunks), ["a", "b"])
        client.stream(role="strong", system="s", user="u", node="agent_writer")


class RequestContextBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))

    def context(self, deadline):
        return RequestContext("r", "c", deadline, Event(), lambda *_: None,
                              ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), FakeModels()),
                              EvidenceStore(), FakeLLM(), UsageLedger())

    def test_budget_is_attached_to_the_request_ledger(self):
        context = self.context(time.monotonic() + 100)
        context.ledger.add(record())
        self.assertIs(context.budget.ledger, context.ledger)
        self.assertEqual(context.budget.snapshot()["llm_calls_used"], 1)
        self.assertFalse(context.over_budget())

    def test_research_stops_earlier_than_other_stages_to_leave_time_downstream(self):
        context = self.context(time.monotonic() + 40)
        self.assertFalse(context.near_deadline())
        self.assertTrue(context.research_near_deadline())
        self.assertFalse(self.context(time.monotonic() + 100).research_near_deadline())


if __name__ == "__main__":
    unittest.main()
