import json
import math
import os
import re
import ssl
import threading
import time
import unicodedata
from urllib.parse import urlparse

import httpx
import truststore

from api.agents.limits import EMBED_MODEL
from api.db import read_connection, write_transaction
from api.tools.models import default_models


WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
QID_PATTERN = re.compile(r"Q[1-9][0-9]{0,11}\Z")
# Wikimedia's API policy asks clients to identify themselves with contact details.
USER_AGENT = "SignalKnowledgeWorkspace/1.0 (local entity linking" + (
    f"; {os.environ['WIKIMEDIA_CONTACT']})" if os.environ.get("WIKIMEDIA_CONTACT") else ")")
MIN_INTERVAL = 2.0
MIN_ENTITY_MATCH_SCORE = 0.70
MIN_ENTITY_MATCH_MARGIN = 0.05
MIN_RERANK_EMBEDDING_SCORE = 0.60
MIN_RERANK_MARGIN = 1.0
MAX_ENTITY_CONTEXT_CHARS = 3000
MAX_ENTITY_CONTEXT_CHUNKS = 3
HUMAN_QID = "Q5"
PERSON_INCOMPATIBLE_TYPES = frozenset({"Q571", "Q178561", "Q43229", "Q6256", "Q515", "Q4167836"})
_throttle_lock = threading.Lock()
_last_request = 0.0
_embedding_lock = threading.Lock()
_embedding_model = None


class WikimediaError(RuntimeError):
    pass


def _wait_turn(sleep):
    global _last_request
    with _throttle_lock:
        remaining = _last_request + MIN_INTERVAL - time.monotonic()
        if remaining > 0:
            sleep(remaining)
        _last_request = time.monotonic()


def _request(client, url, params, *, sleep=time.sleep):
    try:
        for attempt in range(4):
            _wait_turn(sleep)
            response = client.get(url, params={"format": "json", "formatversion": "2", "maxlag": "5", **params})
            if response.status_code != 429 or attempt == 3:
                break
            retry_after = response.headers.get("Retry-After", "")
            sleep(min(int(retry_after) if retry_after.isdigit() else 10, 60))
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or "error" in data:
            raise WikimediaError("Wikimedia returned an invalid response.")
        return data
    except httpx.HTTPStatusError as error:
        raise WikimediaError(f"Wikimedia returned HTTP {error.response.status_code}.") from error
    except (httpx.HTTPError, ValueError) as error:
        raise WikimediaError("Wikimedia is unavailable.") from error


def _safe_url(value, hostname):
    if not isinstance(value, str):
        return None
    hostnames = {hostname} if isinstance(hostname, str) else set(hostname)
    try:
        parsed = urlparse(value)
        if parsed.scheme == "https" and parsed.hostname in hostnames and not parsed.username and not parsed.password and parsed.port in (None, 443):
            return value
    except ValueError:
        pass
    return None


def search_entities(name, *, client):
    data = _request(client, WIKIDATA_API, {"action": "wbsearchentities", "search": name, "language": "en", "limit": 8})
    candidates = []
    for entry in data.get("search", []):
        if not isinstance(entry, dict) or not QID_PATTERN.fullmatch(str(entry.get("id", ""))):
            continue
        match = entry.get("match")
        candidates.append({"id": entry["id"], "label": str(entry.get("label") or entry["id"])[:200],
                           "description": str(entry.get("description") or "")[:500],
                           "match": str(match.get("text") or "")[:200] if isinstance(match, dict) else ""})
    return candidates


def candidate_instance_types(candidates, *, client):
    ids = list(dict.fromkeys(candidate["id"] for candidate in candidates
                             if QID_PATTERN.fullmatch(candidate.get("id", ""))))
    if not ids:
        return {}
    data = _request(client, WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(ids),
                                           "props": "claims"})
    entities = data.get("entities")
    if not isinstance(entities, dict):
        raise WikimediaError("Wikimedia returned an invalid response.")
    result = {}
    for qid in ids:
        item = entities.get(qid)
        claims = item.get("claims") if isinstance(item, dict) else None
        statements = claims.get("P31") if isinstance(claims, dict) else None
        types = []
        if isinstance(statements, list):
            for statement in statements:
                try:
                    qtype = statement["mainsnak"]["datavalue"]["value"]["id"]
                    if isinstance(qtype, str) and QID_PATTERN.fullmatch(qtype):
                        types.append(qtype)
                except (KeyError, TypeError):
                    continue
        result[qid] = list(dict.fromkeys(types))
    return result


def entity_details(qid, *, client):
    if not QID_PATTERN.fullmatch(qid):
        raise ValueError("Invalid Wikidata ID.")
    data = _request(client, WIKIDATA_API, {"action": "wbgetentities", "ids": qid, "props": "labels|descriptions|claims|sitelinks", "languages": "en"})
    entity = data.get("entities", {}).get(qid)
    if not isinstance(entity, dict) or "missing" in entity:
        raise ValueError("Wikidata item not found.")
    result = {"wikidata_id": qid, "wikidata_url": f"https://www.wikidata.org/wiki/{qid}",
              "wikidata_description": entity.get("descriptions", {}).get("en", {}).get("value", ""),
              "wikipedia_url": None, "wikipedia_summary": None,
              "image_url": None, "image_source": None, "image_artist": None, "image_license": None}
    title = entity.get("sitelinks", {}).get("enwiki", {}).get("title")
    if isinstance(title, str) and title:
        pages = _request(client, WIKIPEDIA_API, {"action": "query", "prop": "extracts|info", "inprop": "url", "exintro": "1", "explaintext": "1", "redirects": "1", "titles": title}).get("query", {}).get("pages", [])
        if pages and isinstance(pages[0], dict) and "missing" not in pages[0]:
            result["wikipedia_url"] = _safe_url(pages[0].get("fullurl"), "en.wikipedia.org")
            summary = pages[0].get("extract")
            result["wikipedia_summary"] = summary[:12000] if isinstance(summary, str) else None
    # P18 image, then P154 logo (companies/products), then P41 flag (countries/states).
    claims = [claim for prop in ("P18", "P154", "P41") for claim in entity.get("claims", {}).get(prop, [])]
    filename = next((claim.get("mainsnak", {}).get("datavalue", {}).get("value") for claim in claims if isinstance(claim, dict) and isinstance(claim.get("mainsnak", {}).get("datavalue", {}).get("value"), str)), None)
    if filename:
        pages = _request(client, COMMONS_API, {"action": "query", "prop": "imageinfo", "iiprop": "url|mime|extmetadata", "iiurlwidth": 400, "iiextmetadatafilter": "Artist|LicenseShortName", "titles": f"File:{filename}"}).get("query", {}).get("pages", [])
        info = pages[0].get("imageinfo", [{}])[0] if pages and isinstance(pages[0], dict) and pages[0].get("imageinfo") else {}
        metadata = info.get("extmetadata", {})
        image = _safe_url(info.get("thumburl"), ("upload.wikimedia.org", "thumb.wikimedia.org"))
        source = _safe_url(info.get("descriptionurl"), "commons.wikimedia.org")
        artist = metadata.get("Artist", {}).get("value")
        license_name = metadata.get("LicenseShortName", {}).get("value")
        raster = info.get("mime") in {"image/jpeg", "image/png", "image/webp"} or (
            info.get("mime") == "image/svg+xml" and bool(image) and urlparse(image).path.endswith(".png"))
        if image and source and urlparse(source).path.startswith("/wiki/File:") and raster and isinstance(license_name, str) and license_name:
            result.update(image_url=image, image_source=source, image_artist=(artist if isinstance(artist, str) else "")[:1000], image_license=license_name[:200])
    return result


def _source_context(database_path, entity_id):
    with read_connection(database_path) as connection:
        rows = connection.execute(
            "SELECT substr(chunks.text, 1, ?) AS text FROM chunk_entities "
            "JOIN chunks ON chunks.id = chunk_entities.chunk_id "
            "JOIN articles ON articles.id = chunks.article_id "
            "WHERE chunk_entities.entity_id = ? "
            "ORDER BY articles.created_at DESC, chunks.position LIMIT ?",
            (MAX_ENTITY_CONTEXT_CHARS // MAX_ENTITY_CONTEXT_CHUNKS, entity_id, MAX_ENTITY_CONTEXT_CHUNKS),
        ).fetchall()
    return "\n".join(row["text"] for row in rows)[:MAX_ENTITY_CONTEXT_CHARS]


def _embedding_scores(query, candidates):
    global _embedding_model
    with _embedding_lock:
        if _embedding_model is None:
            from fastembed import TextEmbedding

            _embedding_model = TextEmbedding(EMBED_MODEL)
        model = _embedding_model
        query_vectors = list(model.query_embed(query))
        candidate_vectors = list(model.passage_embed(candidates))

    if len(query_vectors) != 1 or len(candidate_vectors) != len(candidates):
        raise ValueError("Unexpected Wikidata embedding output.")
    query_vector = [float(value) for value in query_vectors[0]]
    query_norm = sum(value * value for value in query_vector) ** 0.5
    if not query_norm or not math.isfinite(query_norm) or not all(math.isfinite(value) for value in query_vector):
        raise ValueError("Invalid Wikidata query embedding.")

    scores = []
    for raw_vector in candidate_vectors:
        vector = [float(value) for value in raw_vector]
        if len(vector) != len(query_vector) or not all(math.isfinite(value) for value in vector):
            raise ValueError("Wikidata embedding dimensions do not match.")
        norm = sum(value * value for value in vector) ** 0.5
        if not norm or not math.isfinite(norm):
            scores.append(0.0)
        else:
            score = sum(left * right for left, right in zip(query_vector, vector)) / (query_norm * norm)
            if not math.isfinite(score):
                raise ValueError("Invalid Wikidata embedding score.")
            scores.append(score)
    return scores


def _candidate_type_status(entity_type, candidate):
    types = set(candidate.get("instance_of", []))
    if entity_type != "PERSON" or not types:
        return "unknown"
    if HUMAN_QID in types:
        return "compatible"
    if types & PERSON_INCOMPATIBLE_TYPES:
        return "incompatible"
    return "unknown"


def _rerank_uncertain(entity, ranked, outcome):
    if len(ranked) < 2 or not entity['description'] or ranked[0][0] < MIN_RERANK_EMBEDDING_SCORE:
        return None
    name = ' '.join(unicodedata.normalize('NFKC', entity['name']).casefold().split())
    label = ' '.join(unicodedata.normalize('NFKC', ranked[0][1]['label']).casefold().split())
    if not name or name != label or not ranked[0][1]['description']:
        return None
    query = f"Entity: {entity['name']}\nEntity type: {entity['type']}\nEntity description: {entity['description']}"
    texts = [f"Wikidata label: {candidate['label']}\nWikidata description: {candidate['description']}"
             for _, candidate in ranked]
    try:
        scores = default_models().rerank(query, texts)
    except Exception:
        return None
    if scores is None or len(scores) != len(ranked) or any(not math.isfinite(score) for score in scores):
        return None
    for candidate in outcome['candidates']:
        for (_, item), score in zip(ranked, scores):
            if candidate['id'] == item['id']:
                candidate['rerank_score'] = round(score, 4)
                break
    ordered = sorted(zip(scores, ranked), key=lambda item: item[0], reverse=True)
    if ordered[0][1][1]['id'] != ranked[0][1]['id'] or ordered[0][0] - ordered[1][0] < MIN_RERANK_MARGIN:
        return None
    outcome['reason'] = 'matched_rerank'
    return ranked[0][1]


def _match_outcome(entity, context, candidates):
    eligible = [candidate for candidate in candidates
                if "disambiguation" not in candidate["description"].casefold()]
    if not eligible:
        return None, {"reason": "no_candidates" if not candidates else "disambiguation_only", "candidates": []}

    query = "\n".join(part for part in (
        f"Entity: {entity['name']}",
        f"Entity type: {entity['type']}",
        f"Entity description: {entity['description'] or ''}",
        f"Source context: {context}",
    ) if part)
    candidate_texts = ["\n".join(part for part in (
        f"Wikidata label: {candidate['label']}",
        f"Wikidata description: {candidate['description']}",
        f"Wikidata search match: {candidate.get('match', '')}",
    ) if part) for candidate in eligible]
    scores = _embedding_scores(query, candidate_texts)
    ranked = sorted(zip(scores, eligible), key=lambda item: item[0], reverse=True)
    outcome = {"candidates": [{"id": candidate["id"], "label": candidate["label"],
                               "description": candidate["description"], "score": round(score, 4),
                               "instance_of": candidate.get("instance_of", []),
                               "type_status": _candidate_type_status(entity["type"], candidate)}
                              for score, candidate in ranked]}
    ranked = [(score, candidate) for score, candidate in ranked
              if _candidate_type_status(entity["type"], candidate) != "incompatible"]
    if not ranked:
        outcome["reason"] = "incompatible_type"
        return None, outcome
    if ranked[0][0] < MIN_ENTITY_MATCH_SCORE:
        outcome["reason"] = "low_score"
    elif len(ranked) > 1 and ranked[0][0] - ranked[1][0] < MIN_ENTITY_MATCH_MARGIN:
        outcome["reason"] = "ambiguous"
    else:
        outcome["reason"] = "matched"
        return ranked[0][1], outcome
    return _rerank_uncertain(entity, ranked, outcome), outcome


def _best_match(entity, context, candidates):
    return _match_outcome(entity, context, candidates)[0]


def enrich_entities(database_path, *, client=None, should_stop=lambda: False, limit=200):
    """Link unattempted entities to a contextually ranked Wikidata match; uncertain matches are left unlinked."""
    with read_connection(database_path) as connection:
        rows = connection.execute(
            "SELECT id, name, type, description FROM entities WHERE wikidata_id IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM wikidata_cache WHERE query = 'entity:' || entities.id) ORDER BY pagerank DESC, id LIMIT ?",
            (limit,)).fetchall()
    if not rows:
        return 0
    owned = client is None
    client = client or httpx.Client(timeout=10.0, follow_redirects=False, headers={"User-Agent": USER_AGENT},
                                    verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    linked = 0
    try:
        for row in rows:
            if should_stop():
                break
            try:
                candidates = search_entities(row["name"][:200], client=client)
                if row["type"] == "PERSON" and candidates:
                    types = candidate_instance_types(candidates, client=client)
                    candidates = [{**candidate, "instance_of": types.get(candidate["id"], [])}
                                  for candidate in candidates]
                context = _source_context(database_path, row["id"])
                candidate, outcome = _match_outcome(row, context, candidates)
                details = entity_details(candidate["id"], client=client) if candidate else None
            except WikimediaError:
                raise
            except ValueError:
                details = None
                outcome = {"reason": "processing_error", "candidates": []}
            with write_transaction(database_path) as connection:
                if connection.execute("SELECT 1 FROM entities WHERE id = ? AND wikidata_id IS NULL", (row["id"],)).fetchone() is None:
                    continue
                qid = None
                if details and connection.execute("SELECT 1 FROM entities WHERE wikidata_id = ?", (details["wikidata_id"],)).fetchone() is None:
                    qid = details["wikidata_id"]
                    connection.execute("UPDATE entities SET wikidata_id = ?, image_url = ? WHERE id = ?", (qid, details["image_url"], row["id"]))
                    linked += 1
                elif details:
                    outcome["reason"] = "already_linked"
                payload = json.dumps({**(details if qid else {}), "match_outcome": outcome})
                connection.execute("INSERT OR REPLACE INTO wikidata_cache (query, wikidata_id, payload) VALUES (?, ?, ?)",
                                   (f"entity:{row['id']}", qid, payload))
    finally:
        if owned:
            client.close()
    return linked


def entity_wikidata_status(database_path, entity_id):
    with read_connection(database_path) as connection:
        row = connection.execute(
            "SELECT e.wikidata_id, c.query, c.payload, c.fetched_at FROM entities e "
            "LEFT JOIN wikidata_cache c ON c.query = 'entity:' || e.id WHERE e.id = ?", (entity_id,)
        ).fetchone()
    if row is None:
        return None
    outcome = None
    if row["payload"]:
        try:
            payload = json.loads(row["payload"])
            outcome = payload.get("match_outcome") if isinstance(payload, dict) else None
        except (ValueError, TypeError):
            pass
    state = "linked" if row["wikidata_id"] else "unmatched" if row["query"] else "queued"
    return {"state": state, "wikidata_id": row["wikidata_id"], "outcome": outcome,
            "attempted_at": row["fetched_at"]}


def retry_entity_wikidata(database_path, entity_id):
    with write_transaction(database_path) as connection:
        row = connection.execute("SELECT wikidata_id FROM entities WHERE id = ?", (entity_id,)).fetchone()
        if row is None:
            return "missing"
        if row["wikidata_id"]:
            return "linked"
        deleted = connection.execute("DELETE FROM wikidata_cache WHERE query = ? AND wikidata_id IS NULL",
                                     (f"entity:{entity_id}",)).rowcount
        return "queued" if deleted else "already_queued"