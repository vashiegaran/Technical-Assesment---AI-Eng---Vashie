from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event
from unittest.mock import patch

from api.agents.checklists import build_checklist
from api.agents.budget import BudgetedClient, RequestBudget
from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.research import (
    _expand_entity_family, _extract_timeline_gap_events, _inject_task_constraints, _merge_duplicate_events,
    _seed_actions, _timeline_gap_candidates, research_node,
)
import api.agents.nodes.research as research_module
from api.tools.types import EventRef, HybridSearchResult, Source, TimelineSearchResult
from api.agents.types import Task, ToolCallLog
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

    def make_config(self, worker, client=None, budget=None):
        context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(self.database_path, worker, {"use_reranker": "false"}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), client or MockClient(), UsageLedger(), budget=budget or RequestBudget())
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

    def test_comparison_research_combines_article_and_graph_search(self):
        worker = FakeWorker(chunk_results={
            "dense": [
                {"chunk_id": "c41", "article_id": "a2", "position": 0,
                 "text": "Nvidia and Malaysia announced a data centre project.", "score": 0.9},
                {"chunk_id": "c52", "article_id": "a3", "position": 0,
                 "text": "Malaysia's semiconductor ecosystem includes Nvidia.", "score": 0.8},
            ],
            "sparse": [],
        })
        config, _context = self.make_config(worker)
        task = Task(id="t4", question="Compare Nvidia and Malaysia investments.", kind="comparison", agent="hybrid",
                    entities=["Nvidia", "Malaysia"], checklist=build_checklist(
                        "t4", "comparison", ["Nvidia", "Malaysia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertIn("hybrid_search", [call.tool for call in finding.tool_calls])
        self.assertIn("graph_search", [call.tool for call in finding.tool_calls])
        self.assertTrue(finding.claims)

    def test_near_duplicate_events_in_same_month_are_merged_with_sources(self):
        def event(identifier, day, what, importance, key):
            return EventRef(id=identifier, date=day, precision="day", what=what, who=["Bridge"], importance=importance,
                            source_count=1, article_count=1, source_keys=[key], score=1.0)
        events = [
            event("e2", "2021-12-04", "Construction of its fourth hyperscale data centre campus", 90, "c2"),
            event("e1", "2021-12-02", "Construction of the fourth hyperscale data centre campus", 90, "c1"),
            event("e3", "2022-10-20", "Grand opening of the first phase data centre", 90, "c3"),
            event("e4", "2021-12-20", "AirTrunk opens a Johor data centre", 80, "c4"),
        ]
        merged = _merge_duplicate_events(events)
        self.assertEqual([item.id for item in merged], ["e1", "e4", "e3"])
        self.assertEqual(merged[0].date, "2021-12-02")
        self.assertEqual(merged[0].source_keys, ["c1", "c2"])

    def test_timeline_gap_candidates_support_month_precision_and_empty_ranges(self):
        task = Task(id="t11", question="timeline", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t11", "temporal", ["Nvidia"]))
        before = EventRef(id="e1", date="2023-10", precision="month", what="Nvidia restriction", who=["Nvidia"],
                          importance=80, source_count=1, article_count=1, source_keys=["c1"], score=1)
        after = EventRef(id="e2", date="2025-04", precision="month", what="Nvidia licence", who=["Nvidia"],
                         importance=80, source_count=1, article_count=1, source_keys=["c2"], score=1)
        gaps = _timeline_gap_candidates(task, [before, after], ["Nvidia"])
        self.assertEqual(gaps[0]["date_from"], "2023-11-01")
        self.assertEqual(gaps[0]["date_to"], "2025-03-31")
        self.assertEqual(_timeline_gap_candidates(task, [], ["Nvidia"])[0]["id"],
                         "range:2023-01-01:2025-12-31")

    def test_timeline_gap_extraction_keeps_only_cited_events_inside_the_range(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c41", "article_id": "a2", "position": 0,
             "text": "On 2025-05-12, Nvidia announced a Johor deployment.", "score": 0.9}], "sparse": []})
        client = FakeLLM(json_scripts={
            "agent_timeline_gap_extract": [{"events": [
                {"date": "2025-05-12", "what": "Nvidia announced a Johor deployment", "who": ["Nvidia"],
                 "handles": ["E1"]},
                {"date": "2030-01-01", "what": "Outside the requested range", "who": [], "handles": ["E1"]},
                {"date": "2025-06-01", "what": "No valid handle", "who": [], "handles": ["E9"]}]}],
        })
        config, context = self.make_config(worker, client)
        task = Task(id="t12", question="Timeline for Nvidia", kind="temporal", agent="timeline",
                    entities=["Nvidia"], date_from="2025-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t12", "temporal", ["Nvidia"]))
        source = Source(key="c41", type="archive", chunk_id="c41", article_id="a2", title="Deployment",
                        published_at="2025-05-28", text="On 2025-05-12, Nvidia announced a Johor deployment.")
        context.evidence.add(source)
        found = _extract_timeline_gap_events(task, [source], context, ["Nvidia"])
        self.assertEqual([(event.date, event.source_keys) for event in found], [("2025-05-12", ["c41"])])

    def test_timeline_agent_fills_gaps_it_chooses_and_does_not_reoffer_attempted_ones(self):
        initial_sources = [
            Source(key="c41", type="archive", chunk_id="c41", article_id="a1", title="Before",
                   text="Nvidia event in 2023."),
            Source(key="c42", type="archive", chunk_id="c42", article_id="a2", title="After",
                   text="Nvidia event in 2025."),
        ]
        initial_events = [
            EventRef(id="e1", date="2023-01-01", precision="day", what="Nvidia event one", who=["Nvidia"],
                     importance=80, source_count=1, article_count=1, source_keys=["c41"], score=1.0),
            EventRef(id="e2", date="2025-12-01", precision="day", what="Nvidia event two", who=["Nvidia"],
                     importance=80, source_count=1, article_count=1, source_keys=["c42"], score=1.0),
        ]
        timeline_result = TimelineSearchResult(tool="timeline_search", events=initial_events,
                                               items=initial_sources, total_available=2)
        offered, gap_queries, extraction_rounds = [], [], []

        def candidate_pass(_task, _events, _names, max_candidates=4):
            return [{"id": f"gap{index}", "date_from": "2024-01-01", "date_to": "2024-12-31",
                     "entities": ["Nvidia"], "before": None, "after": None} for index in (1, 2)]

        def search_pass(_task, _context, action, _candidate):
            gap_queries.append(action.query)
            index = len(gap_queries)
            source = Source(key=f"gap{index}", type="archive", chunk_id=f"gap{index}", article_id=f"a{index + 2}",
                            title="Gap result", text="Nvidia event.")
            return HybridSearchResult(tool="hybrid_search", items=[source]), ToolCallLog(
                tool="hybrid_search", args={}, results=1, ms=1)

        def extract_pass(_task, _sources, _context, _names, round_number=1):
            extraction_rounds.append(round_number)
            return [EventRef(id=f"gap-event-{round_number}", date=f"2024-0{round_number}-01", precision="day",
                             what=f"Nvidia gap event {round_number}", who=["Nvidia"], importance=60,
                             source_count=1, article_count=1, source_keys=[f"gap{round_number}"], score=1.0)]

        steps = [
            {"action": "timeline_search", "args": {"entities": ["Nvidia"]}, "reason": "primary tool"},
            {"action": "hybrid_search", "gap_id": "gap1", "args": {"query": "gap1", "entities": ["Nvidia"]},
             "reason": "article evidence for the 2024 gap"},
            {"action": "hybrid_search", "gap_id": "gap2", "args": {"query": "gap2", "entities": ["Nvidia"]},
             "reason": "second gap"},
        ]
        client = FakeLLM(json_scripts={"agent_research_step": steps})
        original_payload = research_module._decision_payload

        def spy_payload(*args, **kwargs):
            payload = original_payload(*args, **kwargs)
            offered.append([item["gap_id"] for item in payload.get("candidate_gaps", [])])
            return payload

        config, context = self.make_config(FakeWorker(), client)
        task = Task(id="t13", question="Nvidia timeline", kind="temporal", agent="timeline", entities=["Nvidia"],
                    checklist=build_checklist("t13", "temporal", ["Nvidia"]))
        with patch.object(research_module, "_expand_entity_family", return_value=["Nvidia"]), \
             patch.object(research_module, "run_tool", return_value=(timeline_result, ToolCallLog(
                 tool="timeline_search", args={}, results=2, ms=1))), \
             patch.object(research_module, "_timeline_gap_candidates", side_effect=candidate_pass), \
             patch.object(research_module, "_search_timeline_gap", side_effect=search_pass), \
             patch.object(research_module, "_extract_timeline_gap_events", side_effect=extract_pass), \
             patch.object(research_module, "_decision_payload", side_effect=spy_payload):
            finding = research_node({"task": task, "round": 0}, config)["findings"][0]

        self.assertEqual(gap_queries, ["gap1", "gap2"])
        self.assertEqual(extraction_rounds, [1, 2])
        self.assertEqual(offered, [[], ["gap1", "gap2"], ["gap2"]])
        self.assertEqual(sum(event.id.startswith("gap-event-") for event in finding.events), 2)
        self.assertEqual([claim.claim_type for claim in finding.claims], ["event"] * 4)
        self.assertEqual([item["origin"] for item in finding.decisions], ["llm"] * 3)

    def test_llm_chooses_the_first_tool_and_claims_keep_graph_and_document_evidence(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c40", "article_id": "a1", "position": 0,
             "text": "US restricts Nvidia A800 and H800 exports to China.", "score": 0.9}], "sparse": []})
        steps = [
            {"action": "hybrid_search", "args": {"query": "US export controls Nvidia", "entities": ["Nvidia"]},
             "reason": "need article evidence first"},
            {"action": "path_search", "args": {"source": "US Export Controls", "target": "Nvidia"},
             "reason": "confirm the graph link"},
        ]
        client = FakeLLM(json_scripts={
            "agent_research_step": steps,
            "agent_research_finalize": [{"claims": [{"text": "The US restricted Nvidia exports to China.",
                                                    "claim_type": "fact", "handles": ["E1"]}], "gaps": []}],
        })
        config, _context = self.make_config(worker, client)
        task = Task(id="t20", question="How are US export controls linked to Nvidia?", kind="relation", agent="graph",
                    entities=["US Export Controls", "Nvidia"],
                    checklist=build_checklist("t20", "relation", ["US Export Controls", "Nvidia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual([call.tool for call in finding.tool_calls], ["hybrid_search", "path_search"])
        self.assertEqual(finding.decisions[0]["origin"], "llm")
        self.assertEqual(finding.decisions[0]["reason"], "need article evidence first")
        relationship = [claim for claim in finding.claims if claim.claim_type == "relationship"]
        facts = [claim for claim in finding.claims if claim.claim_type == "fact"]
        self.assertTrue(relationship and all(claim.found_by == "graph" and claim.source_keys for claim in relationship))
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].found_by, "document")
        self.assertIn("hybrid_search", facts[0].evidence_tools)
        self.assertTrue(all(item.met for item in finding.checklist if item.required))

    def test_finish_is_rejected_while_required_items_are_unmet(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c41", "article_id": "a2", "position": 0,
             "text": "Nvidia paused a Johor GPU deployment after the April licence requirement.", "score": 0.9}],
            "sparse": []})
        finish = {"action": "finish", "reason": "looks done"}
        client = FakeLLM(json_scripts={"agent_research_step": [finish, finish, finish],
                                       "agent_research_finalize": [{"claims": [], "gaps": []}]})
        config, _context = self.make_config(worker, client)
        task = Task(id="t21", question="What is the mechanism?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t21", "causal", ["Nvidia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertTrue(finding.tool_calls)
        self.assertTrue(finding.decisions[0]["overridden_by_code"])
        self.assertEqual(finding.decisions[0]["tool"], "hybrid_search")
        self.assertIn("finish_rejected", [item["outcome"] for item in finding.decisions])

    def test_llm_decision_steps_are_capped_at_three(self):
        worker = FakeWorker(chunk_results={"dense": [{"chunk_id": "c41", "article_id": "a2", "position": 0,
                                                      "text": "Nvidia GPU news.", "score": 0.9}], "sparse": []})
        step = {"checklist_updates": [], "action": "hybrid_search", "args": {"query": "more"}}
        client = FakeLLM(json_scripts={"agent_research_step": [step] * 5,
                                       "agent_research_finalize": [{"claims": [], "gaps": []}]})
        config, _context = self.make_config(worker, client)
        task = Task(id="t10", question="What is the mechanism?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t10", "causal", ["Nvidia"]))
        research_node({"task": task, "round": 0}, config)
        self.assertEqual(sum(call[0] == "agent_research_step" for call in client.calls), 3)

    def test_tool_calls_per_branch_are_capped_by_the_budget(self):
        worker = FakeWorker(chunk_results={"dense": [{"chunk_id": "c41", "article_id": "a2", "position": 0,
                                                      "text": "Nvidia GPU news.", "score": 0.9}], "sparse": []})
        step = {"action": "hybrid_search", "args": {"query": "more"}}
        client = FakeLLM(json_scripts={"agent_research_step": [step] * 3,
                                       "agent_research_finalize": [{"claims": [], "gaps": []}]})
        budget = RequestBudget(tool_call_cap=1)
        config, _context = self.make_config(worker, client, budget)
        task = Task(id="t22", question="What is the mechanism?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t22", "causal", ["Nvidia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(len(finding.tool_calls), 1)
        self.assertEqual(budget.tool_calls_left("t22:0"), 0)

    def test_exhausted_llm_budget_stops_decisions_and_finalizes_without_an_llm_call(self):
        worker = FakeWorker(chunk_results={"dense": [{"chunk_id": "c41", "article_id": "a2", "position": 0,
                                                      "text": "Nvidia GPU news.", "score": 0.9}], "sparse": []})
        inner = FakeLLM(json_scripts={"agent_research_step": [{"action": "finish"}]})
        budget = RequestBudget(llm_call_cap=3, reserve_calls=3)
        config, _context = self.make_config(worker, BudgetedClient(inner, budget), budget)
        task = Task(id="t23", question="What is the mechanism?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t23", "causal", ["Nvidia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(inner.calls, [])
        self.assertTrue(any("budget" in gap for gap in finding.gaps))
        self.assertTrue(finding.tool_calls)

    def test_failed_decision_call_falls_back_to_the_default_first_search(self):
        worker = FakeWorker(chunk_results={"dense": [{"chunk_id": "c41", "article_id": "a2", "position": 0,
                                                      "text": "Nvidia GPU news.", "score": 0.9}], "sparse": []})
        client = FakeLLM(json_scripts={"agent_research_finalize": [{"claims": [], "gaps": []}]})
        config, _context = self.make_config(worker, client)
        task = Task(id="t24", question="What is the mechanism?", kind="causal", agent="document",
                    entities=["Nvidia"], checklist=build_checklist("t24", "causal", ["Nvidia"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(finding.tool_calls[0].tool, "hybrid_search")
        self.assertEqual(finding.decisions[0]["origin"], "fallback")

    def test_comparison_on_the_document_agent_keeps_per_entity_query_decomposition(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c40", "article_id": "a1", "position": 0,
             "text": "US restricts Nvidia A800 and H800 exports to China.", "score": 0.9}], "sparse": []})
        client = FakeLLM(json_scripts={
            "agent_research_step": [{"action": "hybrid_search", "args": {"query": "Nvidia", "entities": ["Nvidia"]}},
                                    {"action": "finish"}, {"action": "finish"}],
            "agent_research_finalize": [{"claims": [], "gaps": []}],
        })
        config, _context = self.make_config(worker, client)
        task = Task(id="t25", question="Compare Nvidia and YTL.", kind="comparison", agent="document",
                    entities=["Nvidia", "YTL"], checklist=build_checklist("t25", "comparison", ["Nvidia", "YTL"]))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        followup = next(call for call in finding.tool_calls if call.args.get("entities") == ["YTL"])
        self.assertTrue(followup.args["query"].startswith("YTL: investment amount, location"))

    def test_lookup_default_first_search_is_wide_and_entity_optional(self):
        task = Task(id="t28", question="Which agencies are named?", kind="lookup", agent="document", entities=[],
                    checklist=build_checklist("t28", "lookup", []))
        tool, args = _seed_actions(task, None)[0]
        self.assertEqual((tool, args["entities"], args["limit"]), ("hybrid_search", [], 20))

    def test_lookup_task_keeps_searching_until_a_judged_item_is_met(self):
        worker = FakeWorker(chunk_results={"dense": [
            {"chunk_id": "c41", "article_id": "a2", "position": 0,
             "text": "Nvidia paused a Johor GPU deployment after the April licence requirement.", "score": 0.9},
            {"chunk_id": "c52", "article_id": "a3", "position": 0,
             "text": "YTL said GPU deliveries to its Johor site slowed after the April rule.", "score": 0.8}],
            "sparse": []})
        steps = [{"action": "hybrid_search", "args": {"query": "agencies named", "entities": []}},
                 {"action": "hybrid_search", "args": {"query": "ministry authority role", "entities": []},
                  "checklist_updates": [{"id": "t29.1", "met": True, "evidence_handles": ["E1"]}]}]
        client = FakeLLM(json_scripts={"agent_research_step": steps,
                                       "agent_research_finalize": [{"claims": [], "gaps": []}]})
        config, _context = self.make_config(worker, client)
        task = Task(id="t29", question="Which agencies are named?", kind="lookup", agent="document", entities=[],
                    checklist=build_checklist("t29", "lookup", []))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual([call.tool for call in finding.tool_calls], ["hybrid_search", "hybrid_search"])
        self.assertTrue(all(item.met for item in finding.checklist if item.required))

    def test_comparison_default_actions_decompose_per_entity_for_the_document_agent(self):
        entities = ["ASE", "Google", "AWS", "ByteDance", "Bridge"]
        task = Task(id="t26", question="Compare these investments.", kind="comparison", agent="document",
                    entities=entities, checklist=build_checklist("t26", "comparison", entities))
        actions = _seed_actions(task, None)
        self.assertEqual([args["entities"] for tool, args in actions if tool == "hybrid_search"],
                         [[name] for name in entities[:4]])
        self.assertEqual(actions[-1][0], "graph_search")

    def test_timeline_search_arguments_are_normalised_and_dates_forced(self):
        task = Task(id="t27", question="Timeline.", kind="temporal", agent="timeline", entities=["Nvidia"],
                    date_from="2023-01-01", date_to="2025-12-31", checklist=build_checklist("t27", "temporal", ["Nvidia"]))
        args = _inject_task_constraints(task, "timeline_search", {"limit": 500, "x": 1, "date_from": "1999-01-01"})
        self.assertEqual(args, {"date_from": "2023-01-01", "date_to": "2025-12-31", "entities": ["Nvidia"],
                                "limit": 50, "query": "Timeline."})
        community = _inject_task_constraints(task, "community_search", {"limit": 99, "junk": True})
        self.assertEqual(community, {"query": "Timeline.", "limit": 5})

    def test_company_names_expand_to_related_company_entities(self):
        config, context = self.make_config(FakeWorker())
        expanded = _expand_entity_family(context, ["Nvidia", "Malaysia"])
        self.assertEqual(expanded[:2], ["Nvidia", "Malaysia"])
        self.assertEqual(len(expanded), len(set(expanded)))
        self.assertLessEqual(len(expanded), 15)

    def test_graph_search_arguments_accept_model_entity_lists(self):
        task = Task(id="t8", question="Compare.", kind="comparison", agent="hybrid", entities=["Google", "AWS"],
                    checklist=build_checklist("t8", "comparison", ["Google", "AWS"]))
        args = _inject_task_constraints(task, "graph_search", {"entities": ["AWS", "Google"], "query": "q", "x": 1})
        self.assertEqual(args, {"query": "q", "entity": "AWS"})
        self.assertEqual(_inject_task_constraints(task, "graph_search", {})["entity"], "Google")

    def test_hybrid_search_arguments_are_clamped_to_the_tool_schema(self):
        entities = ["ASE", "Google", "AWS", "ByteDance", "Bridge", "AirTrunk", "YTL"]
        task = Task(id="t7", question="Compare these.", kind="comparison", agent="hybrid", entities=entities,
                    checklist=build_checklist("t7", "comparison", entities))
        args = _inject_task_constraints(task, "hybrid_search", {"entities": entities, "limit": "many", "extra": 1})
        self.assertEqual(args["entities"], entities[:5])
        self.assertEqual(args["query"], "Compare these.")
        self.assertEqual(args["limit"], 20)
        self.assertNotIn("extra", args)

    def test_comparison_seed_retrieves_per_entity_within_tool_limit(self):
        entities = ["ASE", "Google", "AWS", "ByteDance", "Bridge", "AirTrunk", "YTL"]
        task = Task(id="t6", question="Compare these investments.", kind="comparison", agent="hybrid",
                    entities=entities, checklist=build_checklist("t6", "comparison", entities))
        actions = _seed_actions(task, None)
        document_actions = [args for tool, args in actions if tool == "hybrid_search"]
        self.assertLessEqual(len(actions), 5)
        self.assertEqual([args["entities"] for args in document_actions], [[name] for name in entities[:4]])
        self.assertEqual(actions[-1][0], "graph_search")

    def test_path_search_arguments_accept_model_entity_lists(self):
        task = Task(id="t9", question="Link.", kind="multi_hop", agent="graph", entities=["Google", "MIDA"],
                    checklist=build_checklist("t9", "multi_hop", ["Google", "MIDA"]))
        args = _inject_task_constraints(task, "path_search", {"entities": ["AWS", "MIDA"], "x": 1})
        self.assertEqual((args["source"], args["target"]), ("AWS", "MIDA"))
        self.assertNotIn("x", args)

    def test_timeline_researcher_is_deterministic_and_reports_missing_year(self):
        config, _context = self.make_config(FakeWorker())
        task = Task(id="t2", question="What happened from 2023 to 2025?", kind="temporal", agent="timeline",
                    entities=["Nvidia", "US Export Controls"], date_from="2023-01-01", date_to="2025-12-31",
                    checklist=build_checklist("t2", "temporal", ["Nvidia", "US Export Controls"]),
                    hints={"query": "Nvidia and export controls dated events"})
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(finding.agent, "timeline")
        self.assertEqual(len(finding.claims), 3)
        self.assertIn("No events found for 2024", finding.gaps)
        self.assertEqual([call.tool for call in finding.tool_calls], ["timeline_search"])
        self.assertEqual(finding.tool_calls[0].args["query"], "Nvidia and export controls dated events")

    def test_timeline_research_batches_more_than_five_entities(self):
        config, _context = self.make_config(FakeWorker())
        entities = ["Nvidia", "Malaysia", "ASE", "Google", "AWS", "ByteDance"]
        task = Task(id="t5", question="Build timeline", kind="temporal", agent="timeline", entities=entities,
                    checklist=build_checklist("t5", "temporal", entities))
        finding = research_node({"task": task, "round": 0}, config)["findings"][0]
        self.assertEqual(len(finding.tool_calls), 2)
        self.assertEqual(finding.tool_calls[0].args["entities"], entities[:5])
        self.assertEqual(finding.tool_calls[1].args["entities"], entities[5:])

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