from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.agents.dates import overlaps, parse_iso_prefix, partial_range, resolve_time_range, years_between
from api.agents.evidence import EvidenceStore
from api.agents.limits import estimate_tokens
from api.agents.state import AgentState
from api.agents.types import Challenge, Claim, Finding, Review, Task, Verification
from api.db import initialize_database, read_connection, write_transaction
from api.tools.common import ToolContext, load_chunks, to_source
from api.tools.types import (
    CommunitySearchResult,
    EdgeRef,
    EntityRef,
    EventRef,
    GraphSearchResult,
    HybridSearchResult,
    PathResult,
    PathSearchResult,
    Source,
    TimelineSearchResult,
)


class DateHelperTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 28)

    def test_parse_iso_prefix_requires_valid_iso_date(self):
        self.assertEqual(parse_iso_prefix("2025-05-28T10:00:00Z"), date(2025, 5, 28))
        self.assertIsNone(parse_iso_prefix("May 2025"))
        self.assertIsNone(parse_iso_prefix("2025-02-30"))
        self.assertIsNone(parse_iso_prefix(None))

    def test_partial_range_supports_year_month_and_day(self):
        self.assertEqual(partial_range("2024"), (date(2024, 1, 1), date(2024, 12, 31)))
        self.assertEqual(partial_range("2024-02"), (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(partial_range("2025-02"), (date(2025, 2, 1), date(2025, 2, 28)))
        self.assertEqual(partial_range("2025-05-28"), (date(2025, 5, 28), date(2025, 5, 28)))
        self.assertIsNone(partial_range("2025-13"))
        self.assertIsNone(partial_range("May 2025"))

    def test_overlaps_supports_open_bounds(self):
        interval = partial_range("2025-05")
        self.assertTrue(overlaps(interval, None, date(2025, 5, 1)))
        self.assertTrue(overlaps(interval, date(2025, 5, 31), None))
        self.assertFalse(overlaps(interval, date(2025, 6, 1), None))
        self.assertFalse(overlaps(None, None, None))

    def test_resolve_time_range_table(self):
        cases = [
            ("between 2023 and 2025", date(2023, 1, 1), date(2025, 12, 31), None),
            ("from 2023 to 2025", date(2023, 1, 1), date(2025, 12, 31), None),
            ("2023-2025", date(2023, 1, 1), date(2025, 12, 31), None),
            ("since 2024", date(2024, 1, 1), self.today, None),
            ("after 2024", date(2024, 1, 1), self.today, None),
            ("in 2024", date(2024, 1, 1), date(2024, 12, 31), None),
            ("during 2024", date(2024, 1, 1), date(2024, 12, 31), None),
            ("past 5 years", date(2021, 12, 28), self.today, None),
            ("last 5 years", date(2021, 12, 28), self.today, None),
            ("over the last 5 years", date(2021, 12, 28), self.today, None),
            ("past 2 months", date(2026, 10, 28), self.today, None),
            ("last 2 months", date(2026, 10, 28), self.today, None),
            ("last year", date(2025, 1, 1), date(2025, 12, 31), None),
            ("this year", date(2026, 1, 1), self.today, None),
        ]
        for expression, expected_from, expected_to, expected_note in cases:
            with self.subTest(expression=expression):
                self.assertEqual(resolve_time_range(expression, self.today),
                                 (expected_from, expected_to, expected_note))

    def test_resolve_time_range_clamps_future_year_and_reports_unknown_or_invalid(self):
        self.assertEqual(resolve_time_range("in 2027", self.today),
                         (None, None, "No date filter applied for 'in 2027'."))
        self.assertEqual(resolve_time_range("between 2025 and 2023", self.today),
                         (None, None, "No date filter applied for 'between 2025 and 2023'."))
        self.assertEqual(resolve_time_range("recently", self.today),
                         (None, None, "No date filter applied for 'recently'."))
        self.assertEqual(resolve_time_range(None, self.today), (None, None, None))

    def test_year_subtraction_clamps_leap_day_and_year_boundary(self):
        self.assertEqual(resolve_time_range("past 1 year", date(2024, 2, 29)),
                         (date(2023, 2, 28), date(2024, 2, 29), None))
        self.assertEqual(resolve_time_range("past 2 months", date(2025, 3, 31)),
                         (date(2025, 1, 31), date(2025, 3, 31), None))

    def test_years_between_is_inclusive_and_handles_missing_range(self):
        self.assertEqual(years_between(date(2023, 12, 1), date(2025, 1, 1)), [2023, 2024, 2025])
        self.assertEqual(years_between(None, date(2025, 1, 1)), [])
        self.assertEqual(years_between(date(2025, 1, 1), date(2024, 1, 1)), [])


class EvidenceStoreTests(unittest.TestCase):
    @staticmethod
    def source(key="chunk-1", *, article_id="article-1", scores=None, text="evidence text"):
        return Source(key=key, type="archive", chunk_id=key, article_id=article_id,
                      title="Title", text=text, scores=scores or {})

    def test_handles_are_stable_and_duplicate_sources_merge_max_scores(self):
        store = EvidenceStore()
        first = store.add(self.source(scores={"rrf": 0.1, "graph": 0.2}))
        duplicate = store.add(self.source(scores={"rrf": 0.05, "rerank": 1.3}))
        second = store.add(self.source("chunk-2", article_id="article-2"))
        self.assertEqual((first, duplicate, second), ("E1", "E1", "E2"))
        self.assertEqual(store.by_key("chunk-1").scores, {"rrf": 0.1, "graph": 0.2, "rerank": 1.3})
        self.assertEqual(store.keys_for(["E2", "invalid", "E1", "E2"]), ["chunk-2", "chunk-1"])
        self.assertEqual(store.distinct_articles(["chunk-1", "chunk-2", "missing"]), 2)

    def test_views_and_add_many(self):
        store = EvidenceStore()
        handles = store.add_many([self.source(text="  one\n two  "), self.source("chunk-2")])
        self.assertEqual(handles, ["E1", "E2"])
        self.assertEqual(store.view_line("E1"), "[E1] undated | Title | one two")
        self.assertEqual([item.key for item in store.all()], ["chunk-1", "chunk-2"])
        self.assertIsNone(store.get("E9"))
        self.assertIsNone(store.handle_of("missing"))
        with self.assertRaises(KeyError):
            store.view_line("E9")

    def test_concurrent_adds_produce_unique_handles(self):
        store = EvidenceStore()
        sources = [self.source(f"chunk-{index}", article_id=f"article-{index}") for index in range(100)]
        with ThreadPoolExecutor(max_workers=16) as executor:
            handles = list(executor.map(store.add, sources))
        self.assertEqual(len(set(handles)), 100)
        self.assertEqual(len(store.all()), 100)


class SchemaAndToolContextTests(unittest.TestCase):
    def test_llm_output_schemas_carry_no_reasoning_fields(self):
        from api.agents.types import (ClaimFlag, FinalizeOutput, IntentOutput, Plan, ResearchStep,
                                      ReviewJudgement, SkepticPlan, SkepticVerdicts)
        for model in (IntentOutput, Plan, ResearchStep, FinalizeOutput, SkepticPlan, SkepticVerdicts, ReviewJudgement):
            self.assertNotIn("reasoning", model.model_json_schema()["properties"], model.__name__)
        self.assertNotIn("note", ClaimFlag.model_json_schema()["properties"])
        self.assertIn("review_notes", ReviewJudgement.model_json_schema()["properties"])
    def test_pydantic_types_accept_example_data(self):
        source = Source(key="c40", type="archive", chunk_id="c40", article_id="a1", title="Title", text="text")
        entity = EntityRef(id="e1", name="Nvidia", type="COMPANY")
        edge = EdgeRef(source_id="e1", target_id="e2", source_name="Nvidia", target_name="YTL", type="PARTNERED_WITH",
                       confidence=0.9, weight=2, article_count=1)
        path = PathResult(nodes=[entity], edges=[edge], hops=1, score=0.4)
        event = EventRef(id="ev1", date="2025-04", precision="month", what="Rule", who=["Nvidia"], importance=90,
                         source_count=2, article_count=2, source_keys=["c40"], score=1.2)
        self.assertEqual(HybridSearchResult(tool="hybrid_search", items=[source]).items[0].key, "c40")
        self.assertEqual(GraphSearchResult(tool="graph_search", entity=entity, edges=[edge]).edges[0].type,
                         "PARTNERED_WITH")
        self.assertEqual(PathSearchResult(tool="path_search", source=entity, paths=[path]).paths[0].hops, 1)
        self.assertEqual(CommunitySearchResult(tool="community_search").items, [])
        self.assertEqual(TimelineSearchResult(tool="timeline_search", events=[event]).events[0].date, "2025-04")
        task = Task(id="t1", question="What is Nvidia?", kind="entity_profile", agent="graph", entities=["Nvidia"],
                    checklist=[])
        claim = Claim(id="k1", text="Nvidia is a company", claim_type="fact", task_id="t1", found_by="document",
                      source_keys=["c40"])
        finding = Finding(task_id="t1", agent="graph", claims=[claim], checklist=[], gaps=[], tool_calls=[])
        challenge = Challenge(claim_id="k1", verdict="none_found", evidence_keys=[], note="None found.", searches_run=1)
        review = Review(ready=True, unmet=[], claim_flags={"k1": "ok"})
        verification = Verification(faithfulness=1.0, invalid_citations=[], unsupported_claims=[], checked_claims=1)
        self.assertEqual(finding.claims[0].id, "k1")
        self.assertEqual(challenge.verdict, "none_found")
        self.assertTrue(review.ready)
        self.assertEqual(verification.faithfulness, 1.0)
        self.assertIsNotNone(AgentState)

    def test_limits_and_tool_context_defaults(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("12345"), 2)
        context = ToolContext(database_path=Path("app.db"), worker=None, settings={}, today=date(2026, 12, 28))
        self.assertIsNotNone(context.models)
        self.assertIsNone(context.models._reranker)
        self.assertIsNone(context.models._embedder)

    def test_load_chunks_excludes_deleted_and_non_completed_articles(self):
        with tempfile.TemporaryDirectory() as temporary:
            database_path = Path(temporary) / "app.db"
            initialize_database(database_path)
            with write_transaction(database_path) as connection:
                articles = [
                    ("a1", "Completed", "1" * 64, "completed", 0),
                    ("a2", "Deleted", "2" * 64, "completed", 1),
                    ("a3", "Pending", "3" * 64, "pending", 0),
                ]
                connection.executemany(
                    "INSERT INTO articles (id,title,media_type,file_path,content_hash,status,deletion_requested) "
                    "VALUES (?,?,'text/plain','x',?,?,?)",
                    articles,
                )
                connection.executemany(
                    "INSERT INTO chunks (id,article_id,position,text,token_count) VALUES (?,?,0,?,1)",
                    [("c1", "a1", "visible"), ("c2", "a2", "deleted"), ("c3", "a3", "pending")],
                )
            with read_connection(database_path) as connection:
                connection.execute("BEGIN")
                chunks = load_chunks(connection, ["c1", "c2", "c3", "missing"])
            self.assertEqual(list(chunks), ["c1"])
            self.assertEqual(chunks["c1"]["text"], "visible")
            source = to_source(chunks["c1"], {"rrf": 0.03})
            self.assertEqual(source.key, "c1")
            self.assertEqual(source.scores, {"rrf": 0.03})


if __name__ == "__main__":
    unittest.main()