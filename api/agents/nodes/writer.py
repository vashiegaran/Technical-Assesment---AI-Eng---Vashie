import json
import re

from api.agents.context import emit, request_context_from_config
from api.agents.limits import MAX_ANSWER_SOURCES, REPORT_BUDGET, SUMMARY_MARKER, estimate_tokens
from api.agents.mocks import mock_writer_text, stream_words
from api.agents.prompts import WRITER_SYSTEM, build_system
from api.agents.types import Claim
from api.tools.types import Source


def number_sources(state: dict, evidence_store) -> tuple[list[Source], dict[str, list[int]], list[Claim]]:
    claims = [claim for claim in state.get("claims", []) if claim.flag != "unsupported"]
    claims.sort(key=lambda claim: (claim.task_id, claim.id))
    claim_keys = []
    for claim in claims:
        for key in claim.source_keys:
            if key not in claim_keys:
                claim_keys.append(key)
    challenge_keys = []
    for challenge in state.get("challenges", []):
        for key in challenge.evidence_keys:
            if key not in challenge_keys:
                challenge_keys.append(key)
    ordered = claim_keys + [key for key in challenge_keys if key not in claim_keys]
    source_by_key = {key: evidence_store.by_key(key) for key in ordered}
    article_by_key = {
        key: ("article", source.article_id) if source and source.article_id else ("key", key)
        for key, source in source_by_key.items()
    }
    ordered_articles = list(dict.fromkeys(article_by_key.values()))
    if len(ordered_articles) > MAX_ANSWER_SOURCES:
        frequency = {}
        for claim in claims:
            for key in set(claim.source_keys):
                article = article_by_key.get(key)
                if article:
                    frequency[article] = frequency.get(article, 0) + 1
        original_order = {article: index for index, article in enumerate(ordered_articles)}
        kept_articles = set(sorted(ordered_articles, key=lambda article: (-frequency.get(article, 0),
                                                                           original_order[article]))[:MAX_ANSWER_SOURCES])
        claims = [claim for claim in claims if any(article_by_key.get(key) in kept_articles
                                                   for key in claim.source_keys)]
        challenge_keys = [key for key in challenge_keys if article_by_key.get(key) in kept_articles]
        ordered_articles = [article for article in ordered_articles if article in kept_articles]

    numbered_sources = []
    number_by_article = {}
    for article in ordered_articles:
        source = next((source_by_key[key] for key in ordered if article_by_key.get(key) == article
                       and source_by_key.get(key)), None)
        if source is None:
            continue
        number = len(numbered_sources) + 1
        numbered_sources.append(source.model_copy(update={"n": number}))
        number_by_article[article] = number

    number_by_key = {key: number_by_article[article] for key, article in article_by_key.items()
                     if article in number_by_article}

    citations = {claim.id: list(dict.fromkeys(number_by_key[key] for key in claim.source_keys
                                               if key in number_by_key))
                 for claim in claims}
    for challenge in state.get("challenges", []):
        citations[f"challenge:{challenge.claim_id}"] = [number_by_key[key] for key in challenge.evidence_keys
                                                        if key in number_by_key]
    for key, number in number_by_key.items():
        citations[f"source:{key}"] = [number]
    claims = [claim for claim in claims if citations.get(claim.id)]
    return numbered_sources, citations, claims


def build_writer_payload(state: dict, sources: list[Source], citations: dict[str, list[int]], claims: list[Claim]) -> dict:
    source_by_number = {source.n: source for source in sources}
    challenges = state.get("challenges", [])
    payload = {
        "question": state.get("standalone_question", state.get("question", "")),
        "assumptions": state.get("assumptions", []),
        "requested_format": state.get("requested_format", "default"),
        "unlinked_entities": state.get("unlinked_entities", []),
        "date_from": state.get("date_from"),
        "date_to": state.get("date_to"),
        "claims": [{"id": claim.id, "text": claim.text, "type": claim.claim_type,
                    "cites": citations.get(claim.id, []), "flag": claim.flag, "date": claim.date,
                    "strength": claim.strength} for claim in claims],
        "challenges": [{"claim_id": challenge.claim_id, "verdict": challenge.verdict, "note": challenge.note,
                        "cites": citations.get(f"challenge:{challenge.claim_id}", [])} for challenge in challenges],
        "review": {"claim_flags": state.get("review").claim_flags,
               "unmet_checklist_items": state.get("review").unmet,
               "notes": state.get("review").notes} if state.get("review") else None,
        "timeline_lines": _timeline_lines(state.get("findings", []), citations),
        "gaps": _user_gaps(state.get("gaps", [])),
        "sources": [{"n": source.n, "title": source.title, "publisher": source.publisher,
                     "date": source.published_at, "text": source.text[:400]} for source in sources],
    }
    while estimate_tokens(json.dumps(payload, ensure_ascii=False)) > REPORT_BUDGET and payload["claims"]:
        claim_candidates = sorted(
            payload["claims"],
            key=lambda item: (item["flag"] == "hedge", item["strength"] != "single_source",
                              item.get("date") or ""),
        )
        drop = claim_candidates[0]
        payload["claims"].remove(drop)
    return payload


def _user_gaps(gaps: list[str]) -> list[str]:
    cleaned = []
    for gap in gaps:
        value = gap.removeprefix("Coverage gap: ").removeprefix("Not found: ").strip()
        if value and not value.startswith("Tool ") and value not in cleaned:
            cleaned.append(value)
    return cleaned


def writer_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    sources, citations, claims = number_sources(state, context.evidence)
    state = {**state, "claims": claims, "sources": sources}
    emit(context, "sources", [_source_api(source) for source in sources])
    payload = build_writer_payload(state, sources, citations, claims)
    if context.is_cancelled() or context.time_left() <= 0:
        raw = mock_writer_text(claims, state.get("challenges", []), citations, state.get("gaps", []),
                               payload["timeline_lines"])
        return {**_stream_and_split(raw, context, fallback=True), "answer_mode": "fallback",
                "sources": sources, "claims": claims}
    try:
        if getattr(context.client, "is_mock", False):
            raw = mock_writer_text(claims, state.get("challenges", []), citations, state.get("gaps", []),
                                   payload["timeline_lines"])
            return {**_stream_and_split(raw, context), "answer_mode": "demo",
                    "sources": sources, "claims": claims}
        raw = _consume_stream(context.client.stream(
            role="strong", system=build_system(WRITER_SYSTEM), user=json.dumps(payload, ensure_ascii=False),
            node="agent_writer",
        ), context)
        return {**_split_answer(_strip_invalid_citations(raw, len(sources))), "answer_mode": "llm",
                "sources": sources, "claims": claims}
    except Exception:
        raw = mock_writer_text(claims, state.get("challenges", []), citations, state.get("gaps", []),
                               payload["timeline_lines"])
        result = _stream_and_split(raw, context, fallback=True)
        result["error"] = "writer_fallback"
        return {**result, "answer_mode": "fallback", "sources": sources, "claims": claims}


def _strip_invalid_citations(raw: str, source_count: int) -> str:
    def keep(match):
        return match.group(0) if 1 <= int(match.group(1)) <= source_count else ""
    answer, marker, summary = raw.partition(SUMMARY_MARKER)
    return re.sub(r"\[(\d+)\]", keep, answer) + marker + summary


def _consume_stream(chunks, context) -> str:
    full = ""
    pending = ""
    marker_seen = False
    for chunk in chunks:
        full += chunk
        if marker_seen or context.is_cancelled():
            continue
        pending += chunk
        marker_index = pending.find(SUMMARY_MARKER)
        if marker_index >= 0:
            if marker_index:
                emit(context, "token", {"text": pending[:marker_index]})
            pending = ""
            marker_seen = True
            continue
        keep = _possible_marker_prefix_length(pending)
        release_length = len(pending) - keep
        if release_length:
            emit(context, "token", {"text": pending[:release_length]})
            pending = pending[release_length:]
    if pending and not marker_seen and not context.is_cancelled():
        emit(context, "token", {"text": pending})
    return full


def _possible_marker_prefix_length(text: str) -> int:
    maximum = min(len(text), len(SUMMARY_MARKER) - 1)
    for length in range(maximum, 0, -1):
        if text.endswith(SUMMARY_MARKER[:length]):
            return length
    return 0


def _stream_and_split(raw: str, context, fallback: bool = False) -> dict:
    answer_only = raw.split(SUMMARY_MARKER, 1)[0]
    for token in stream_words(answer_only, delay=0.0):
        emit(context, "token", {"text": token})
    result = _split_answer(raw)
    if fallback:
        result["error"] = "timeout_partial"
    return result


def _split_answer(raw: str) -> dict:
    if SUMMARY_MARKER in raw:
        answer, summary = raw.split(SUMMARY_MARKER, 1)
        return {"answer": answer.strip(), "answer_summary": summary.strip() or _first_sentence(answer)}
    return {"answer": raw.strip(), "answer_summary": _first_sentence(raw)}


def _first_sentence(text: str) -> str:
    match = re.search(r".+?[.!?](?:\s|$)", text.strip(), re.S)
    return match.group(0).strip() if match else text.strip()[:240]


def _source_api(source: Source) -> dict:
    return {"n": source.n, "type": source.type, "key": source.key, "title": source.title,
            "url": source.url, "publisher": source.publisher, "published_at": source.published_at,
            "snippet": source.text[:300], "scores": source.scores, "undated": source.undated}


def _timeline_lines(findings, citations):
    lines = []
    for finding in findings:
        for event in finding.events:
            numbers = []
            for key in event.source_keys:
                numbers.extend(citations.get(f"source:{key}", []))
            lines.append({"date": event.date, "what": event.what, "who": event.who,
                          "citations": sorted(set(numbers)), "article_count": event.article_count})
    return sorted(lines, key=lambda item: item["date"])