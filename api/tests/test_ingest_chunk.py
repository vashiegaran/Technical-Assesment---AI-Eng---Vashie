import unittest

from api.ingest.chunk import chunk_text


def word_count(text: str) -> int:
    return len(text.split())


class ChunkTests(unittest.TestCase):
    def test_empty_text_returns_no_chunks(self) -> None:
        self.assertEqual(chunk_text("  ", token_counter=word_count), [])

    def test_sentence_overlap_and_positions(self) -> None:
        chunks = chunk_text(
            "Alpha one two. Beta three four. Gamma five six. Delta seven eight.",
            target_tokens=6, max_tokens=8, overlap_tokens=3, min_tail_tokens=0, token_counter=word_count,
        )
        self.assertEqual([chunk.text for chunk in chunks], [
            "Alpha one two. Beta three four.",
            "Beta three four. Gamma five six.",
            "Gamma five six. Delta seven eight.",
        ])
        self.assertEqual([chunk.position for chunk in chunks], [0, 1, 2])
        self.assertTrue(all(chunk.token_count <= 8 for chunk in chunks))

    def test_long_sentence_is_split_without_losing_words(self) -> None:
        text = " ".join(f"word{number}" for number in range(25))
        chunks = chunk_text(text, target_tokens=8, max_tokens=10, overlap_tokens=2, token_counter=word_count)
        self.assertEqual(" ".join(chunk.text for chunk in chunks).split(), text.split())
        self.assertTrue(all(chunk.token_count <= 10 for chunk in chunks))

    def test_short_tail_is_merged_when_it_fits(self) -> None:
        chunks = chunk_text(
            "Alpha one two. Beta three four. Gamma five.",
            target_tokens=6, max_tokens=8, overlap_tokens=0, min_tail_tokens=3, token_counter=word_count,
        )
        self.assertEqual([chunk.text for chunk in chunks], ["Alpha one two. Beta three four. Gamma five."])

    def test_invalid_limits_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            chunk_text("text", target_tokens=5, max_tokens=4, token_counter=word_count)