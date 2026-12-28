from datetime import date
from pathlib import Path
import tempfile
import unittest

from api.tests.agent_fixtures import FakeModels, FakeWorker, build_fixture_db
from api.tools.common import ToolContext
from api.tools.timeline import TimelineSearchArgs, timeline_search


class TimelineSearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = build_fixture_db(Path(self.temporary.name))
        self.context = ToolContext(self.database_path, FakeWorker(), {}, date(2026, 12, 28), FakeModels())

    def test_timeline_returns_scored_events_ascending_with_year_counts(self):
        result = timeline_search(self.context, entities=["Nvidia", "US Export Controls"],
                                 date_from="2023-01-01", date_to="2025-12-31")
        self.assertEqual([event.id for event in result.events], ["ev1", "ev2", "ev3"])
        self.assertEqual(result.counts_by_year, {"2023": 1, "2025": 2})
        self.assertEqual(result.events[0].who, ["Nvidia", "US Export Controls"])
        self.assertIn("c40", {source.key for source in result.items})

    def test_timeline_filters_dates_and_drops_events_without_live_evidence(self):
        result = timeline_search(self.context, entities=["Nvidia"], date_from="2024-01-01", date_to="2025-12-31")
        self.assertEqual([event.id for event in result.events], ["ev2", "ev3"])
        empty = timeline_search(self.context, entities=["Nvidia"], date_from="2010-01-01", date_to="2011-12-31")
        self.assertEqual(empty.events, [])
        self.assertEqual(empty.counts_by_year, {})

    def test_query_boosts_matching_event_and_entity_errors_are_safe(self):
        result = timeline_search(self.context, entities=["Nvidia"], query="H20 licence exports")
        scores = {event.id: event.score for event in result.events}
        self.assertGreater(scores["ev2"], scores["ev1"])
        self.assertEqual(timeline_search(self.context, entities=["unknown"]).error, "entity_not_found")
        partial = timeline_search(self.context, entities=["Nvidia", "unknown"])
        self.assertIn("Unresolved entities", partial.note)

    def test_arguments_validate_date_order_and_entity_count(self):
        with self.assertRaises(ValueError):
            TimelineSearchArgs.model_validate({"entities": ["Nvidia"], "date_from": "2025-12-31", "date_to": "2025-01-01"})
        with self.assertRaises(ValueError):
            TimelineSearchArgs.model_validate({"entities": []})
        self.assertEqual(timeline_search(self.context, entities=["Nvidia"], limit=500).events.__len__(), 3)


if __name__ == "__main__":
    unittest.main()