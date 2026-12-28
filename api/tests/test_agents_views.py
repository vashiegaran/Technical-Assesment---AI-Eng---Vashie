from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.views import views_node
from api.agents.types import Finding
from api.agents.checklists import build_checklist
from api.agents.types import Task
from api.db import initialize_database, write_transaction
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeModels, build_fixture_db
from api.tools.common import ToolContext
from api.tools.path_tool import path_search
from api.tools.types import Source


class ViewsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.events = []
        self.context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(self.database_path, None, {}, date(2026, 12, 28), FakeModels()), EvidenceStore(), object(), UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_subgraph_highlights_best_path_and_limits_to_cited_entities(self):
        path = path_search(self.context.tool_ctx, source="US Export Controls", target="Malaysia", max_hops=3).paths[0]
        self.context.evidence.add(Source(key="c77", type="archive", chunk_id="c77", article_id="a4", title="Grid",
                                         text="Johor grid capacity limited YTL's GPU cluster ramp-up.", n=4))
        state = {"simple_paths": [path], "findings": [], "sources": [
            Source(key="c40", type="archive", chunk_id="c40", article_id="a1", title="Controls", text="text", n=1),
            Source(key="c77", type="archive", chunk_id="c77", article_id="a4", title="Grid", text="text", n=4),
        ]}
        result = views_node(state, self.config)
        self.assertTrue(any(edge["on_path"] for edge in result["subgraph"]["edges"]))
        self.assertTrue({"US Export Controls", "Nvidia", "YTL", "Malaysia"} <=
                        {node["name"] for node in result["subgraph"]["nodes"]})

    def test_timeline_view_is_sorted_and_maps_source_citations(self):
        task = Task(id="t1", question="timeline", kind="temporal", agent="timeline", entities=["Nvidia"], checklist=[])
        timeline_finding = Finding(task_id="t1", agent="timeline", claims=[], checklist=[], gaps=["No events found for 2024"],
            tool_calls=[], events=[
                __import__("api.tools.types", fromlist=["EventRef"]).EventRef(
                    id="ev2", date="2025-04", precision="month", what="Licence", who=["Nvidia"], importance=90,
                    source_count=1, article_count=1, source_keys=["c41"], score=90),
                __import__("api.tools.types", fromlist=["EventRef"]).EventRef(
                    id="ev1", date="2023-10", precision="month", what="Restriction", who=["Nvidia"], importance=80,
                    source_count=1, article_count=1, source_keys=["c40"], score=80),
            ], counts_by_year={"2023": 1, "2025": 1})
        state = {"findings": [timeline_finding], "sources": [
            Source(key="c40", type="archive", chunk_id="c40", article_id="a1", title="A", text="", n=2),
            Source(key="c41", type="archive", chunk_id="c41", article_id="a2", title="B", text="", n=1),
        ], "date_from": "2023-01-01", "date_to": "2025-12-31"}
        result = views_node(state, self.config)
        self.assertEqual([item["date"] for item in result["timeline"]["events"]], ["2023-10", "2025-04"])
        self.assertEqual([item["citations"] for item in result["timeline"]["events"]], [[2], [1]])
        self.assertIn("No events found for 2024", result["timeline"]["gaps"])


if __name__ == "__main__":
    unittest.main()