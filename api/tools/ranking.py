from collections import Counter
from api.agents.limits import (
    GOOD_SOURCE_SCORE,
    MAX_CHUNKS_PER_ARTICLE,
    MMR_LAMBDA,
    RERANK_CANDIDATES,
    RERANK_MAX_CHARS,
    RERANK_MIN_KEEP,
    RERANK_MIN_SCORE,
    estimate_tokens,
)
from api.tools.common import ToolContext
from api.tools.types import Source


def _copy_scores(source: Source, **scores: float) -> Source:
    merged = dict(source.scores)
    merged.update(scores)
    return source.model_copy(update={"scores": merged})


def rerank_sources(ctx: ToolContext, query: str, sources: list[Source]) -> tuple[list[Source], bool]:
    if ctx.settings.get("use_reranker", "true").strip().lower() != "true":
        return list(sources), False

    communities = [source for source in sources if source.type == "community"]
    archives = [source for source in sources if source.type == "archive"]
    candidates = archives[:RERANK_CANDIDATES]
    remaining = archives[RERANK_CANDIDATES:]
    if not candidates:
        return list(sources), False

    scores = ctx.models.rerank(query, [source.text[:RERANK_MAX_CHARS] for source in candidates])
    if scores is None or len(scores) != len(candidates):
        return list(sources), False

    ranked = [_copy_scores(source, rerank=float(score)) for source, score in zip(candidates, scores)]
    ranked.sort(key=lambda source: source.scores["rerank"], reverse=True)
    eligible = [source for source in ranked if source.scores["rerank"] >= RERANK_MIN_SCORE]
    if len(eligible) < min(RERANK_MIN_KEEP, len(ranked)):
        eligible = ranked[:min(RERANK_MIN_KEEP, len(ranked))]
    return communities + eligible + remaining, True


def _article_counts(sources: list[Source]) -> Counter:
    return Counter(source.article_id for source in sources if source.article_id is not None)


def _relevance_scores(candidates: list[Source]) -> list[float]:
    if not candidates:
        return []
    if all("rerank" in source.scores for source in candidates):
        scores = [source.scores["rerank"] for source in candidates]
    elif all("rrf" in source.scores for source in candidates):
        scores = [source.scores["rrf"] for source in candidates]
    else:
        return [1.0 - index / len(candidates) for index in range(len(candidates))]
    minimum, maximum = min(scores), max(scores)
    if maximum == minimum:
        return [1.0] * len(scores)
    return [(score - minimum) / (maximum - minimum) for score in scores]


def _fallback_select(
    selected: list[Source],
    candidates: list[Source],
    relevance: list[float],
    k: int,
    max_per_article: int,
) -> list[Source]:
    result = list(selected)
    counts = _article_counts(result)
    order = sorted(range(len(candidates)), key=lambda index: (-relevance[index], index))
    for index in order:
        if len(result) >= k:
            break
        candidate = candidates[index]
        if candidate.article_id is not None and counts[candidate.article_id] >= max_per_article:
            continue
        result.append(_copy_scores(candidate, mmr=relevance[index]))
        if candidate.article_id is not None:
            counts[candidate.article_id] += 1
    return result


def mmr_select(
    ctx: ToolContext,
    query: str,
    sources: list[Source],
    k: int,
    *,
    pinned_keys=(),
    max_per_article: int = MAX_CHUNKS_PER_ARTICLE,
) -> list[Source]:
    candidates_all = [source for source in sources if source.text]
    by_key = {source.key: source for source in candidates_all}
    pinned = []
    pinned_seen = set()
    for key in pinned_keys:
        if key in by_key and key not in pinned_seen:
            pinned.append(by_key[key])
            pinned_seen.add(key)
    pinned_key_set = {source.key for source in pinned}
    candidates = [source for source in candidates_all if source.key not in pinned_key_set]
    selected = list(pinned)
    if not candidates or len(selected) >= k:
        return selected

    relevance = _relevance_scores(candidates)
    result_if_all_fit = list(selected)
    counts_if_all_fit = _article_counts(result_if_all_fit)
    all_fit = len(result_if_all_fit) + len(candidates) <= k
    if all_fit:
        for candidate in candidates:
            if (candidate.article_id is not None
                    and counts_if_all_fit[candidate.article_id] >= max_per_article):
                all_fit = False
                break
            result_if_all_fit.append(candidate)
            if candidate.article_id is not None:
                counts_if_all_fit[candidate.article_id] += 1
    if all_fit:
        return result_if_all_fit

    vectors = ctx.models.embed([source.text[:RERANK_MAX_CHARS] for source in selected + candidates])
    if vectors is None or len(vectors) != len(selected) + len(candidates):
        return _fallback_select(selected, candidates, relevance, k, max_per_article)

    vector_by_key = {source.key: vector for source, vector in zip(selected + candidates, vectors)}
    remaining_positions = set(range(len(candidates)))
    counts = _article_counts(selected)
    candidate_scores: dict[int, float] = {}
    while len(selected) < k and remaining_positions:
        scored = []
        for index in remaining_positions:
            candidate = candidates[index]
            if (candidate.article_id is not None
                    and counts[candidate.article_id] >= max_per_article):
                continue
            similarities = [
                sum(left * right for left, right in zip(vector_by_key[candidate.key], vector_by_key[item.key]))
                for item in selected
            ]
            diversity = max(similarities, default=0.0)
            score = MMR_LAMBDA * relevance[index] - (1.0 - MMR_LAMBDA) * diversity
            scored.append((score, index))
        if not scored:
            break
        score, index = max(scored, key=lambda item: (item[0], -item[1]))
        candidate = _copy_scores(candidates[index], mmr=score)
        selected.append(candidate)
        candidate_scores[index] = score
        if candidate.article_id is not None:
            counts[candidate.article_id] += 1
        remaining_positions.remove(index)
    return selected


def select_evidence(
    ctx: ToolContext,
    query: str,
    sources: list[Source],
    *,
    pinned_keys=(),
    k: int,
    token_budget: int,
) -> list[Source]:
    deduplicated = []
    seen = set()
    for source in sources:
        if source.key not in seen:
            seen.add(source.key)
            deduplicated.append(source)

    communities = [source for source in deduplicated if source.type == "community"]
    archives = [source for source in deduplicated if source.type == "archive"]
    reranked, _applied = rerank_sources(ctx, query, archives)
    pinned_set = set(pinned_keys)
    available_keys = {source.key for source in reranked}
    restored = [source for source in archives if source.key in pinned_set and source.key not in available_keys]
    reranked.extend(restored)
    chosen = mmr_select(ctx, query, reranked, k=k, pinned_keys=pinned_keys)

    def total_tokens(items: list[Source]) -> int:
        return sum(estimate_tokens(source.text) for source in items)

    while total_tokens(chosen) > token_budget:
        removable = next((index for index in range(len(chosen) - 1, -1, -1)
                          if chosen[index].key not in pinned_set), None)
        if removable is None:
            break
        chosen.pop(removable)
    return communities + chosen


def order_for_context(sources: list[Source]) -> list[Source]:
    communities = [source for source in sources if source.type == "community"]
    rest = [source for source in sources if source.type != "community"]
    if len(rest) <= 2:
        return communities + rest
    return communities + [rest[0], *rest[2:], rest[1]]


def count_good_sources(sources: list[Source]) -> int:
    archives = [source for source in sources if source.type == "archive"]
    has_rerank_score = any("rerank" in source.scores for source in archives)
    return len({source.article_id for source in archives
                if source.article_id is not None
                and (not has_rerank_score or source.scores.get("rerank", float("-inf")) >= GOOD_SOURCE_SCORE)})