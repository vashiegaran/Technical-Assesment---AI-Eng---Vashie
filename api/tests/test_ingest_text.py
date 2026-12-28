import hashlib
import unittest

from api.ingest.clean import clean_text
from api.ingest.quality import DocumentQualityError, validate_and_hash


class CleaningTests(unittest.TestCase):
    def test_normalizes_text_and_removes_boilerplate(self) -> None:
        result = clean_text("\uff21\u00a0 chip\t  story\x00\r\nSubscribe now\r\n\r\n\r\nMore text")
        self.assertEqual(result, "A chip story\n\nMore text")

    def test_pdf_removes_page_numbers_and_joins_hyphenated_words(self) -> None:
        self.assertEqual(clean_text("semi-\nconductor\n12\nGrowth", is_pdf=True), "semiconductor\nGrowth")

    def test_text_page_numbers_are_preserved(self) -> None:
        self.assertEqual(clean_text("2025\nNews"), "2025\nNews")

    def test_preserves_unicode_format_characters(self) -> None:
        self.assertEqual(clean_text("a\u200db"), "a\u200db")


class QualityTests(unittest.TestCase):
    def test_rejects_empty_and_too_short_text(self) -> None:
        with self.assertRaisesRegex(DocumentQualityError, "No extractable text"):
            validate_and_hash("  ")
        with self.assertRaisesRegex(DocumentQualityError, "Content too short"):
            validate_and_hash("short text")

    def test_requires_both_minimum_words_and_characters(self) -> None:
        for text in ("a " * 50, "longword " * 49):
            with self.subTest(length=len(text)), self.assertRaisesRegex(DocumentQualityError, "Content too short"):
                validate_and_hash(text)

    def test_returns_sha256_of_cleaned_text(self) -> None:
        text = "semiconductor news " * 30
        self.assertEqual(validate_and_hash(text), hashlib.sha256(text.encode("utf-8")).hexdigest())