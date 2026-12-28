import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from api import wikimedia
from api.dashboard import get_graph
from api.db import initialize_database, read_connection, write_transaction
from api.wikimedia import WikimediaError, _request, enrich_entities, entity_details, search_entities


def setUpModule():
    patcher = patch.object(wikimedia, "MIN_INTERVAL", 0)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class RateLimitTests(unittest.TestCase):
    def test_retries_after_rate_limit(self):
        responses = iter([httpx.Response(429, headers={"Retry-After": "20"}), httpx.Response(200, json={"search": []})])
        waits = []
        with httpx.Client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
            self.assertEqual(_request(client, wikimedia.WIKIDATA_API, {}, sleep=waits.append), {"search": []})
        self.assertIn(20, waits)


def wikimedia_transport(request):
    params = request.url.params
    if params.get("action") == "wbsearchentities":
        name = params["search"]
        results = {
            "AMD": [{"id": "Q1", "label": "Disambiguation", "description": "Wikimedia disambiguation page", "match": {"text": "AMD"}},
                    {"id": "Q128896", "label": "Advanced Micro Devices", "description": "company", "match": {"type": "alias", "text": "AMD"}}],
            "Penang": [{"id": "Q188096", "label": "Penang", "description": "state of Malaysia"}],
            "Unknown Startup": [{"id": "Q9", "label": "Something Else", "description": ""}],
        }
        return httpx.Response(200, json={"search": results.get(name, [])})
    if params.get("action") == "wbgetentities":
        qid = params["ids"]
        claims = {"P154": [{"mainsnak": {"datavalue": {"value": "AMD Logo.svg"}}}]} if qid == "Q128896" else {}
        return httpx.Response(200, json={"entities": {qid: {"descriptions": {"en": {"value": "desc"}}, "claims": claims}}})
    return httpx.Response(200, json={"query": {"pages": [{"imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/thumb/AMD_Logo.svg/400px-AMD_Logo.svg.png",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:AMD_Logo.svg", "mime": "image/svg+xml",
        "extmetadata": {"LicenseShortName": {"value": "Public domain"}}}]}]}})


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "app.db"
        initialize_database(self.database)
        with write_transaction(self.database) as connection:
            connection.executemany("INSERT INTO entities (id, name, normalized_name, type, description) VALUES (?, ?, ?, 'COMPANY', 'From document')",
                                   [("amd", "AMD", "amd"), ("penang", "Penang", "penang"), ("unknown", "Unknown Startup", "unknown startup")])

    def test_links_exact_matches_with_logo_and_records_misses(self):
        with httpx.Client(transport=httpx.MockTransport(wikimedia_transport)) as client:
            self.assertEqual(enrich_entities(self.database, client=client), 2)
            self.assertEqual(enrich_entities(self.database, client=client), 0)
        nodes = {node["id"]: node for node in get_graph(database_path=self.database)["nodes"]}
        self.assertEqual(nodes["amd"]["wikidata_id"], "Q128896")
        self.assertTrue(nodes["amd"]["image_url"].endswith(".png"))
        self.assertEqual(nodes["amd"]["description"], "From document")
        self.assertEqual(nodes["penang"]["wikidata_id"], "Q188096")
        self.assertIsNone(nodes["unknown"]["wikidata_id"])

    def test_network_failure_leaves_entities_for_retry(self):
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
            self.assertEqual(enrich_entities(self.database, client=client), 0)
        with read_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wikidata_cache").fetchone()[0], 0)

    def test_best_match_rejects_alias_with_conflicting_context(self):
        entity = {"name": "SuperSIC", "type": "COMPANY", "description": "Semiconductor company"}
        candidates = [{"id": "Q123", "label": "Marco Simoncelli", "description": "Italian motorcycle racer",
                       "match": "SuperSIC"}]
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.61]) as score:
            self.assertIsNone(wikimedia._best_match(entity, "SuperSIC expanded a technology business in Penang.", candidates))
        self.assertIn("Entity type: COMPANY", score.call_args.args[0])
        self.assertIn("motorcycle racer", score.call_args.args[1][0])

    def test_best_match_accepts_strong_candidate(self):
        entity = {"name": "SuperSIC", "type": "COMPANY", "description": "Semiconductor company"}
        candidate = {"id": "Q456", "label": "SuperSIC", "description": "Malaysian semiconductor company", "match": ""}
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.82]):
            self.assertIs(wikimedia._best_match(entity, "The company expanded semiconductor operations.", [candidate]), candidate)

    def test_best_match_abstains_on_close_candidates(self):
        entity = {"name": "SuperSIC", "type": "COMPANY", "description": "Semiconductor company"}
        candidates = [
            {"id": "Q456", "label": "SuperSIC Ltd", "description": "Semiconductor company", "match": ""},
            {"id": "Q789", "label": "SuperSIC Group", "description": "Technology company", "match": ""},
        ]
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.82, 0.79]):
            self.assertIsNone(wikimedia._best_match(entity, "The company expanded semiconductor operations.", candidates))


class WikimediaTests(unittest.TestCase):
    def test_search_and_enrich_selected_item_without_network(self):
        def respond(request):
            params = request.url.params
            if params.get("action") == "wbsearchentities":
                return httpx.Response(200, json={"search": [{"id": "Q128207", "label": "AMD", "description": "semiconductor company"}, {"id": "invalid"}]})
            if params.get("action") == "wbgetentities":
                return httpx.Response(200, json={"entities": {"Q128207": {"descriptions": {"en": {"value": "company"}}, "sitelinks": {"enwiki": {"title": "Advanced Micro Devices"}}, "claims": {"P18": [{"mainsnak": {"datavalue": {"value": "AMD.jpg"}}}]}}}})
            if request.url.host == "en.wikipedia.org":
                return httpx.Response(200, json={"query": {"pages": [{"fullurl": "https://en.wikipedia.org/wiki/Advanced_Micro_Devices", "extract": "A semiconductor company."}]}})
            return httpx.Response(200, json={"query": {"pages": [{"imageinfo": [{"thumburl": "https://upload.wikimedia.org/example.jpg", "descriptionurl": "https://commons.wikimedia.org/wiki/File:AMD.jpg", "mime": "image/jpeg", "extmetadata": {"Artist": {"value": "Author"}, "LicenseShortName": {"value": "CC BY 4.0"}}}]}]}})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(search_entities("AMD", client=client)[0]["id"], "Q128207")
            details = entity_details("Q128207", client=client)
        self.assertEqual(details["wikipedia_summary"], "A semiconductor company.")
        self.assertEqual(details["image_url"], "https://upload.wikimedia.org/example.jpg")
        self.assertEqual(details["image_license"], "CC BY 4.0")

    def test_rejects_bad_ids_and_external_urls(self):
        def respond(request):
            if request.url.host == "www.wikidata.org":
                return httpx.Response(200, json={"entities": {"Q1": {"sitelinks": {"enwiki": {"title": "Test"}}}}})
            return httpx.Response(200, json={"query": {"pages": [{"fullurl": "https://attacker.example/wiki/Test", "extract": "text"}]}})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ValueError):
                entity_details("Q1/../../", client=client)
            self.assertIsNone(entity_details("Q1", client=client)["wikipedia_url"])

    def test_remote_errors_are_sanitized(self):
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
            with self.assertRaises(WikimediaError):
                search_entities("AMD", client=client)