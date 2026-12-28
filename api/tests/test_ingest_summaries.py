from types import SimpleNamespace
import unittest

from api.ingest.summaries import summarize_article
from api.llm.mock import MockClient


class ArticleSummaryTests(unittest.TestCase):
    def test_mock_summary_uses_article_text(self):
        chunks = [SimpleNamespace(text="One. Two. Three. Four.")]
        self.assertEqual(summarize_article(title="Example", chunks=chunks, client=MockClient()), "One. Two. Three.")

    def test_provider_summarizes_all_chunks_and_merges(self):
        class Client:
            is_mock = False

            def __init__(self):
                self.calls = []

            def text(self, **kwargs):
                self.calls.append(kwargs)
                return f"Summary {len(self.calls)}"

        client = Client()
        chunks = [SimpleNamespace(text=f"Excerpt {index}") for index in range(5)]
        self.assertEqual(summarize_article(title="Example", chunks=chunks, client=client), "Summary 8")
        self.assertEqual(len(client.calls), 8)
        self.assertTrue(all(f"Excerpt {index}" in client.calls[index]["user"] for index in range(5)))

    def test_empty_article_is_rejected(self):
        with self.assertRaises(ValueError):
            summarize_article(title="Example", chunks=[], client=MockClient())