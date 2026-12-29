import tempfile
import json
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
    model_patcher = patch.object(wikimedia, "default_models")
    model_patcher.start().return_value.rerank.return_value = None
    unittest.addModuleCleanup(model_patcher.stop)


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
        with patch.object(wikimedia, "_embedding_scores", side_effect=lambda query, candidates: [0.1 if "Unknown Startup" in query else 0.9 for candidate in candidates]):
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
            with self.assertRaisesRegex(WikimediaError, "HTTP 503"):
                enrich_entities(self.database, client=client)
        with read_connection(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wikidata_cache").fetchone()[0], 0)

    def test_unmatched_candidate_records_reason_and_score(self):
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.61]):
            with httpx.Client(transport=httpx.MockTransport(wikimedia_transport)) as client:
                enrich_entities(self.database, client=client, limit=1)
        with read_connection(self.database) as connection:
            payload = connection.execute("SELECT payload FROM wikidata_cache WHERE query = 'entity:amd'").fetchone()[0]
        outcome = json.loads(payload)["match_outcome"]
        self.assertEqual(outcome["reason"], "low_score")
        self.assertEqual(outcome["candidates"][0]["score"], 0.61)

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
            selected, outcome = wikimedia._match_outcome(entity, "The company expanded semiconductor operations.", candidates)
        self.assertIsNone(selected)
        self.assertEqual(outcome["reason"], "ambiguous")
        self.assertEqual([item["score"] for item in outcome["candidates"]], [0.82, 0.79])

    def test_match_outcome_distinguishes_empty_and_disambiguation_results(self):
        entity = {"name": "Penang", "type": "LOCATION", "description": ""}
        self.assertEqual(wikimedia._match_outcome(entity, "", [])[1]["reason"], "no_candidates")
        candidates = [{"id": "Q1", "label": "Penang", "description": "disambiguation page"}]
        self.assertEqual(wikimedia._match_outcome(entity, "", candidates)[1]["reason"], "disambiguation_only")

    def test_rerank_resolves_uncertain_exact_match_only_when_models_agree(self):
        entity = {"name": "Penang", "type": "LOCATION", "description": "Malaysian state"}
        candidates = [{"id": "Q188096", "label": "Penang", "description": "Malaysian state"},
                      {"id": "Q1150673", "label": "Penang Island", "description": "island"}]
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.6803, 0.6442]), \
             patch.object(wikimedia, "default_models") as models:
            models.return_value.rerank.return_value = [-0.6372, -4.1571]
            selected, outcome = wikimedia._match_outcome(entity, "long source context", candidates)
            self.assertEqual(selected["id"], "Q188096")
            self.assertEqual(outcome["reason"], "matched_rerank")
            self.assertEqual(outcome["candidates"][0]["rerank_score"], -0.6372)
            self.assertNotIn("long source context", models.return_value.rerank.call_args.args[0])
            models.return_value.rerank.return_value = [-4.0, -0.6]
            selected, outcome = wikimedia._match_outcome(entity, "", candidates)
            self.assertIsNone(selected)
            self.assertEqual(outcome["reason"], "low_score")

    def test_rerank_abstains_for_unrelated_or_close_results(self):
        entity = {"name": "MIDA", "type": "ORGANIZATION", "description": "Investment agency"}
        candidates = [{"id": "Q1", "label": "Mida", "description": "given name"},
                      {"id": "Q2", "label": "Mida", "description": "family name"}]
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.66, 0.65]), \
             patch.object(wikimedia, "default_models") as models:
            models.return_value.rerank.return_value = [0.48, 0.39]
            selected, outcome = wikimedia._match_outcome(entity, "", candidates)
        self.assertIsNone(selected)
        self.assertEqual(outcome["reason"], "low_score")

    def test_rerank_failure_does_not_change_original_decision(self):
        entity = {"name": "Penang", "type": "LOCATION", "description": "Malaysian state"}
        candidates = [{"id": "Q188096", "label": "Penang", "description": "Malaysian state"},
                      {"id": "Q1150673", "label": "Penang Island", "description": "island"}]
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.68, 0.64]), \
             patch.object(wikimedia, "default_models", side_effect=RuntimeError("model unavailable")):
            selected, outcome = wikimedia._match_outcome(entity, "", candidates)
        self.assertIsNone(selected)
        self.assertEqual(outcome["reason"], "low_score")

    def test_person_type_filter_keeps_unknown_and_excludes_explicit_book(self):
        entity = {"name": "Anwar Ibrahim", "type": "PERSON", "description": "Prime minister"}
        human = {"id": "Q299574", "label": "Anwar Ibrahim", "description": "Prime Minister", "instance_of": ["Q5"]}
        book = {"id": "Q12702402", "label": "Anwar Ibrahim : saman-menyaman", "description": "book", "instance_of": ["Q571"]}
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.7416, 0.718]):
            selected, outcome = wikimedia._match_outcome(entity, "", [human, book])
        self.assertEqual(selected["id"], "Q299574")
        self.assertEqual([item["type_status"] for item in outcome["candidates"]], ["compatible", "incompatible"])
        unknown = {**book, "instance_of": ["Q999999"]}
        with patch.object(wikimedia, "_embedding_scores", return_value=[0.7416, 0.718]):
            selected, outcome = wikimedia._match_outcome(entity, "", [human, unknown])
        self.assertIsNone(selected)
        self.assertEqual(outcome["reason"], "ambiguous")

    def test_person_enrichment_fetches_types_in_one_batch(self):
        with write_transaction(self.database) as connection:
            connection.execute("DELETE FROM entities")
            connection.execute("INSERT INTO entities (id, name, normalized_name, type) VALUES ('anwar', 'Anwar Ibrahim', 'anwar ibrahim', 'PERSON')")
        requests = []

        def claim(qid):
            return {"mainsnak": {"datavalue": {"value": {"id": qid}}}}

        def respond(request):
            params = request.url.params
            requests.append((params.get("action"), params.get("props"), params.get("ids")))
            if params.get("action") == "wbsearchentities":
                return httpx.Response(200, json={"search": [
                    {"id": "Q299574", "label": "Anwar Ibrahim", "description": "Prime Minister"},
                    {"id": "Q12702402", "label": "Anwar Ibrahim : saman-menyaman", "description": "book"}]})
            if params.get("props") == "claims":
                return httpx.Response(200, json={"entities": {
                    "Q299574": {"claims": {"P31": [claim("Q5")]}},
                    "Q12702402": {"claims": {"P31": [claim("Q571")]}}}})
            return httpx.Response(200, json={"entities": {"Q299574": {"claims": {}}}})

        with patch.object(wikimedia, "_embedding_scores", return_value=[0.7416, 0.718]):
            with httpx.Client(transport=httpx.MockTransport(respond)) as client:
                self.assertEqual(enrich_entities(self.database, client=client), 1)
        self.assertIn(("wbgetentities", "claims", "Q299574|Q12702402"), requests)
        with read_connection(self.database) as connection:
            row = connection.execute("SELECT wikidata_id, payload FROM wikidata_cache WHERE query='entity:anwar'").fetchone()
        self.assertEqual(row["wikidata_id"], "Q299574")
        self.assertEqual(json.loads(row["payload"])["match_outcome"]["candidates"][1]["type_status"], "incompatible")

    def test_candidate_type_lookup_treats_missing_claims_as_unknown(self):
        candidates = [{"id": "Q1"}, {"id": "Q2"}]
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"entities": {
                "Q1": {"claims": {"P31": [{"mainsnak": {"snaktype": "novalue"}}]}}, "Q2": {}}}))) as client:
            self.assertEqual(wikimedia.candidate_instance_types(candidates, client=client), {"Q1": [], "Q2": []})

    def test_person_type_lookup_failure_remains_retryable(self):
        with write_transaction(self.database) as connection:
            connection.execute("UPDATE entities SET type='PERSON' WHERE id='amd'")
        def respond(request):
            if request.url.params.get("action") == "wbsearchentities":
                return httpx.Response(200, json={"search": [{"id": "Q5", "label": "AMD"}]})
            return httpx.Response(503)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaisesRegex(WikimediaError, "HTTP 503"):
                enrich_entities(self.database, client=client, limit=1)
        with read_connection(self.database) as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM wikidata_cache WHERE query='entity:amd'").fetchone())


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