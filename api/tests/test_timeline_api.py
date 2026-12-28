from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.db import write_transaction
from api.main import create_app


class TimelineApiTests(unittest.TestCase):
    def setUp(self):
        guard = patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS access"))
        guard.start()
        self.addCleanup(guard.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "app.db"
        self.client = TestClient(create_app(database_path=self.database, enable_ingestion=False))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        with write_transaction(self.database) as connection:
            connection.execute("INSERT INTO articles (id, title, url, media_type, file_path) VALUES ('doc', 'Report', 'https://example.test', 'text/plain', 'private.txt')")
            connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES ('chunk', 'doc', 0, ?, 1)", ('x' * 2100,))
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('amd', 'AMD', 'amd', 'COMPANY')")
            connection.executemany("INSERT INTO events (id, date, precision, what, importance, source_count, article_count) VALUES (?, ?, ?, ?, 80, 1, 1)",
                                   [('day', '2024-05-10', 'day', 'Day event'), ('month', '2024-05', 'month', 'Month event'), ('year', '2024', 'year', 'Year event'), ('old', '2023', 'year', 'Old event')])
            connection.execute("INSERT INTO event_entities VALUES ('month', 'amd')")
            connection.execute("INSERT INTO event_sources VALUES ('month', 'chunk', 'May 2024', '2024-05', 'month', 'Reported event', 80)")

    def test_pagination_evidence_and_filters(self):
        result = self.client.get('/api/events', params={'limit': 1, 'offset': 1}).json()
        self.assertEqual((result['total'], result['limit'], result['offset']), (4, 1, 1))
        event = result['items'][0]
        self.assertEqual((event['id'], event['date'], event['precision']), ('month', '2024-05', 'month'))
        self.assertEqual(event['participants'][0]['name'], 'AMD')
        source = event['sources'][0]
        self.assertEqual((source['article_id'], source['chunk_id'], source['date_text']), ('doc', 'chunk', 'May 2024'))
        self.assertEqual(len(source['excerpt']), 2000)
        self.assertTrue(source['excerpt_truncated'])
        self.assertNotIn('file_path', source)
        for params in ({'entity_id': 'amd'}, {'article_id': 'doc'}, {'search': 'MONTH'},
                       {'search': "month' OR 1=1 --"}):
            result = self.client.get('/api/events', params=params).json()
            self.assertEqual(result['total'], 0 if ' OR ' in params.get('search', '') else 1)
        self.assertEqual(self.client.get('/api/events', params={'offset': 20}).json()['items'], [])

    def test_partial_date_overlap_and_validation(self):
        result = self.client.get('/api/events', params={'start_date': '2024-05-15', 'end_date': '2024-05-16'}).json()
        self.assertEqual({event['id'] for event in result['items']}, {'month', 'year'})
        for params in ({'start_date': '2024-02-30'}, {'start_date': '2025-01-01', 'end_date': '2024-01-01'},
                       {'limit': 0}, {'limit': 101}, {'offset': -1}, {'offset': 1000001}, {'search': 'x' * 201}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get('/api/events', params=params).status_code, 422)

    def test_participants_and_sources_are_bounded(self):
        with write_transaction(self.database) as connection:
            for index in range(21):
                entity_id, chunk_id = f'entity-{index}', f'chunk-{index}'
                connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES (?, ?, ?, 'COMPANY')",
                                   (entity_id, entity_id, entity_id))
                connection.execute("INSERT INTO event_entities VALUES ('month', ?)", (entity_id,))
                connection.execute("INSERT INTO chunks (id, article_id, position, text, token_count) VALUES (?, 'doc', ?, 'text', 1)",
                                   (chunk_id, index + 1))
                connection.execute("INSERT INTO event_sources VALUES ('month', ?, 'May 2024', '2024-05', 'month', 'Reported', 80)",
                                   (chunk_id,))
        event = self.client.get('/api/events', params={'entity_id': 'amd'}).json()['items'][0]
        self.assertEqual(len(event['participants']), 20)
        self.assertEqual(len(event['sources']), 20)
        self.assertTrue(event['participants_truncated'])
        self.assertTrue(event['sources_truncated'])