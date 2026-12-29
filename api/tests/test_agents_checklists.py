from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.agents.checklists import RunData, apply_rules, build_checklist
from api.agents.types import Task
from api.db import read_connection
from api.tests.agent_fixtures import FakeModels, build_fixture_db
from api.tools.common import ToolContext
from api.tools.types import EdgeRef, EventRef, PathResult, Source


class ChecklistTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.context = ToolContext(self.database_path, None, {}, date(2026, 12, 28), FakeModels())

    def task(self, kind="multi_hop", entities=None, start="2023-01-01", end="2025-12-31"):
        checklist = build_checklist("t1", kind, entities or ["Nvidia", "Malaysia"])
        return Task(id="t1", question="question", kind=kind, agent="graph", entities=entities or ["Nvidia", "Malaysia"],
                    date_from=start, date_to=end, checklist=checklist)

    def test_checklist_templates_and_extra_ids(self):
        self.assertEqual([item.rule for item in build_checklist("t1", "multi_hop", ["A", "B"])],
                         ["path_found", "evidence_per_hop", "min_sources:2"])
        comparison = build_checklist("t2", "comparison", ["A", "B", "C"], extras=["extra", "other", "ignored"])
        self.assertEqual([item.id for item in comparison], ["t2.1", "t2.2", "t2.3", "t2.4", "t2.5", "t2.6"])
        self.assertEqual([item.rule for item in comparison[-2:]], ["llm", "llm"])
        temporal = build_checklist("t3", "temporal", ["Nvidia"])
        self.assertFalse(temporal[-1].required)

    def test_path_source_community_and_date_rules(self):
        task = self.task()
        path_edges = [
            EdgeRef(source_id="e-nv", target_id="e-ytl", source_name="Nvidia", target_name="YTL", type="PARTNERED_WITH",
                    confidence=0.9, weight=1, article_count=1, chunk_ids=["c60"]),
            EdgeRef(source_id="e-ytl", target_id="e-my", source_name="YTL", target_name="Malaysia", type="OPERATES_IN",
                    confidence=0.8, weight=1, article_count=1, chunk_ids=["c71"]),
        ]
        path = PathResult(nodes=[], edges=path_edges, hops=2, score=0.5)
        sources = [
            Source(key="c40", type="archive", chunk_id="c40", article_id="a1", title="Controls",
                   published_at="2023-10-20", text="US restricts Nvidia exports in 2023."),
            Source(key="c60", type="archive", chunk_id="c60", article_id="a5", title="Partner",
                   published_at="2025-04-10", text="Nvidia partnered with YTL."),
            Source(key="c71", type="archive", chunk_id="c71", article_id="a4", title="Malaysia",
                   published_at="2025-07-02", text="YTL operates in Malaysia."),
            Source(key="community:1", type="community", community_id=1, title="Theme", text="Theme summary."),
        ]
        run_data = RunData(sources=sources, paths=[path], events=[EventRef(
            id="ev1", date="2023-10", precision="month", what="Rule event", who=["Nvidia"], importance=90,
            source_count=1, article_count=1, source_keys=["c40"], score=1.0)], community_count=1)
        apply_rules(task, run_data, self.context)
        self.assertTrue(all(item.met for item in task.checklist))
        self.assertEqual(task.checklist[0].evidence_keys, ["c60", "c71"])
        self.assertTrue(all(item.met for item in task.checklist))

    def test_has_who_uses_entity_types_and_llm_items_remain_unset(self):
        task = self.task("temporal", ["Nvidia"])
        event = EventRef(id="ev", date="2025-04", precision="month", what="Licence", who=[], importance=1,
                         source_count=1, article_count=1, source_keys=[], score=0.1)
        source = Source(key="c41", type="archive", article_id="a2", title="Nvidia", text="No date here")
        run_data = RunData(sources=[source], events=[event])
        apply_rules(task, run_data, self.context)
        self.assertTrue(task.checklist[0].met)
        self.assertTrue(task.checklist[1].met)
        self.assertFalse(task.checklist[2].met)
        causal = self.task("causal", ["Nvidia", "Malaysia"])
        apply_rules(causal, RunData(sources=[source]), self.context)
        self.assertFalse(causal.checklist[0].met)

    def test_apply_rules_never_unmeets_and_min_sources_counts_distinct_articles(self):
        task = self.task("comparison", ["Nvidia", "Malaysia"])
        task.checklist[0].met = True
        task.checklist[0].evidence_keys = ["already-met"]
        duplicate_article_sources = [
            Source(key="c41", type="archive", chunk_id="c41", article_id="a2", title="A", text="Nvidia GPU."),
            Source(key="c41b", type="archive", chunk_id="c41b", article_id="a2", title="B", text="Nvidia AI."),
        ]
        apply_rules(task, RunData(sources=duplicate_article_sources), self.context)
        self.assertTrue(task.checklist[0].met)
        self.assertEqual(task.checklist[0].evidence_keys, ["already-met"])
        self.assertFalse(task.checklist[2].met)


if __name__ == "__main__":
    unittest.main()