from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

from api.agents.limits import MAX_CHUNKS_PER_ARTICLE
from api.tests.agent_fixtures import FakeModels
from api.tools.common import ToolContext
from api.tools.models import FastEmbedModels
from api.tools.ranking import (
    count_good_sources,
    mmr_select,
    order_for_context,
    rerank_sources,
    select_evidence,
)
from api.tools.types import Source


def source(key, text, *, article=None, scores=None, kind="archive"):
    return Source(key=key, type=kind, chunk_id=key if kind == "archive" else None,
                  article_id=article, community_id=1 if kind == "community" else None,
                  title=key, text=text, scores=scores or {})


def context(models=None, settings=None):
    return ToolContext(Path("app.db"), None, settings or {}, date(2026, 12, 28), models or FakeModels())


class RankingTests(unittest.TestCase):
    def test_rerank_orders_scores_and_preserves_community_first(self):
        models = FakeModels()
        items = [source("a", "irrelevant passage", article="a"),
                 source("b", "Nvidia chip controls", article="b"),
                 source("community:1", "summary", kind="community")]
        result, applied = rerank_sources(context(models), "Nvidia chip controls", items)
        self.assertTrue(applied)
        self.assertEqual([item.key for item in result], ["community:1", "b", "a"])
        self.assertIn("rerank", result[1].scores)
        self.assertNotIn("rerank", items[1].scores)

    def test_rerank_keeps_minimum_three_and_only_scores_first_thirty(self):
        models = FakeModels()
        items = [source(f"c{i}", "unrelated text", article=f"a{i}") for i in range(35)]
        result, applied = rerank_sources(context(models), "Nvidia", items)
        self.assertTrue(applied)
        self.assertEqual(len(models.calls[0][2]), 30)
        self.assertEqual(len([item for item in result if "rerank" in item.scores]), 3)
        self.assertEqual(len(result), 8)
        self.assertEqual(len([item for item in result if item.scores.get("rerank", 0) < 0]), 3)
        self.assertTrue(all("rerank" not in item.scores for item in result[-5:]))

    def test_rerank_disabled_or_failed_returns_previous_order(self):
        items = [source("a", "Nvidia", article="a"), source("b", "other", article="b")]
        models = FakeModels()
        result, applied = rerank_sources(context(models, {"use_reranker": "false"}), "Nvidia", items)
        self.assertFalse(applied)
        self.assertEqual(result, items)
        self.assertEqual(models.calls, [])
        models.fail_rerank = True
        result, applied = rerank_sources(context(models), "Nvidia", items)
        self.assertFalse(applied)
        self.assertEqual(result, items)

    def test_mmr_selects_diverse_results_and_respects_article_cap(self):
        models = FakeModels()
        items = [
            source("a1", "alpha beta gamma", article="a1", scores={"rrf": 0.10}),
            source("a2", "alpha beta gamma story", article="a2", scores={"rrf": 0.10}),
            source("a3", "alpha beta gamma report", article="a3", scores={"rrf": 0.10}),
            source("a4", "alpha beta delta", article="a4", scores={"rrf": 0.10}),
            source("a5", "alpha beta epsilon", article="a5", scores={"rrf": 0.10}),
            source("b1", "quantum lattice photon", article="b1", scores={"rrf": 0.10}),
            source("c1", "ocean current coral", article="c1", scores={"rrf": 0.10}),
        ]
        selected = mmr_select(context(models), "alpha beta", items, k=3)
        selected_keys = {item.key for item in selected}
        self.assertEqual(len(selected), 3)
        self.assertTrue({"b1", "c1"} <= selected_keys)
        self.assertTrue(all("mmr" in item.scores for item in selected[1:]))

        repeated_article = [source(f"r{i}", f"passage {i}", article="same", scores={"rrf": 1 - i / 10})
                           for i in range(MAX_CHUNKS_PER_ARTICLE + 2)]
        capped = mmr_select(context(FakeModels()), "passage", repeated_article, k=5)
        self.assertEqual(len(capped), MAX_CHUNKS_PER_ARTICLE)

    def test_mmr_pins_even_over_k_and_does_not_embed_when_all_fit(self):
        models = FakeModels()
        items = [source("a", "first", article="a", scores={"rrf": 1.0}),
                 source("b", "second", article="b", scores={"rrf": 0.5})]
        selected = mmr_select(context(models), "query", items, k=1, pinned_keys=["b", "a"])
        self.assertEqual([item.key for item in selected], ["b", "a"])
        self.assertEqual(models.calls, [])

        models = FakeModels()
        selected = mmr_select(context(models), "query", items, k=2)
        self.assertEqual([item.key for item in selected], ["a", "b"])
        self.assertFalse(any(call[0] == "embed" for call in models.calls))

    def test_mmr_falls_back_to_relevance_when_embedding_fails_and_drops_empty_text(self):
        models = FakeModels()
        models.fail_embed = True
        items = [source("empty", "", article="e", scores={"rrf": 1.0}),
                 source("low", "lower", article="l", scores={"rrf": 0.2}),
                 source("high", "higher", article="h", scores={"rrf": 0.8})]
        selected = mmr_select(context(models), "query", items, k=1)
        self.assertEqual([item.key for item in selected], ["high"])

    def test_mmr_relevance_falls_back_from_rerank_to_rrf_to_position(self):
        items = [source("one", "1", article="1", scores={"rrf": 0.1}),
                 source("two", "2", article="2", scores={"rrf": 0.9})]
        models = FakeModels()
        models.fail_embed = True
        selected = mmr_select(context(models), "query", items, k=1)
        self.assertEqual(selected[0].key, "two")
        positional = [source("first", "first", article="1"), source("second", "second", article="2")]
        selected = mmr_select(context(models), "query", positional, k=1)
        self.assertEqual(selected[0].key, "first")

    def test_select_evidence_restores_pinned_and_respects_whole_source_budget(self):
        models = FakeModels()
        items = [source("pin", "pinned evidence", article="p", scores={"rrf": 0.1}),
                 source("other", "extra words " * 100, article="o", scores={"rrf": 0.9}),
                 source("community:1", "community summary", kind="community")]
        selected = select_evidence(context(models), "not matching", items, pinned_keys=["pin"], k=2, token_budget=5)
        self.assertEqual([item.key for item in selected], ["community:1", "pin"])
        self.assertEqual(selected[1].text, "pinned evidence")

    def test_order_for_context_and_good_source_count(self):
        items = [source(f"c{i}", str(i), article=str(i), scores={"rrf": 1}) for i in range(1, 6)]
        self.assertEqual([item.key for item in order_for_context(items)], ["c1", "c3", "c4", "c5", "c2"])
        self.assertEqual([item.key for item in order_for_context(items[:2])], ["c1", "c2"])
        scored = [source("x", "x", article="a", scores={"rerank": 2.0}),
                  source("y", "y", article="b", scores={"rerank": 1.9}),
                  source("z", "z", article="a", scores={"rerank": 2.2})]
        self.assertEqual(count_good_sources(scored), 1)
        self.assertEqual(count_good_sources(items), 5)

    def test_fastembed_models_are_lazy_fail_independently_and_normalize_vectors(self):
        models = FastEmbedModels()
        with patch("fastembed.rerank.cross_encoder.TextCrossEncoder", side_effect=RuntimeError("offline")) as reranker:
            self.assertIsNone(models.rerank("query", ["text"]))
            self.assertIsNone(models.rerank("query", ["text"]))
            reranker.assert_called_once()

        class Embedding:
            def __init__(self, *args, **kwargs):
                pass

            def passage_embed(self, texts):
                return [[3.0, 4.0] for _ in texts]

        with patch("fastembed.TextEmbedding", Embedding):
            vectors = models.embed(["one", "two"])
        self.assertEqual(vectors, [[0.6, 0.8], [0.6, 0.8]])


if __name__ == "__main__":
    unittest.main()