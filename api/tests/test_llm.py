import unittest

from pydantic import BaseModel

from api.llm.client import select_provider
from api.llm.mock import MockClient


class ProviderSelectionTests(unittest.TestCase):
    def test_explicit_mock_needs_no_key(self) -> None:
        self.assertEqual(select_provider("mock", {}), ("mock", None))

    def test_missing_key_selects_mock_with_warning(self) -> None:
        provider, warning = select_provider("openai", {})
        self.assertEqual(provider, "mock")
        self.assertIn("missing", warning)

    def test_key_selects_requested_provider(self) -> None:
        self.assertEqual(select_provider("gemini", {"GEMINI_API_KEY": "secret"}), ("gemini", None))

    def test_unknown_provider_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            select_provider("unknown", {})

    def test_mock_methods_fail_fast(self) -> None:
        mock = MockClient()
        self.assertTrue(mock.is_mock)
        arguments = {"role": "fast", "system": "system", "user": "user", "node": "test"}
        for name in ("json", "text", "stream"):
            with self.subTest(method=name), self.assertRaisesRegex(RuntimeError, "node-specific"):
                if name == "json":
                    mock.json(**arguments, schema=BaseModel)
                else:
                    getattr(mock, name)(**arguments)