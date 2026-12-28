import json
import unittest

from api.observability import MAX_OBSERVATION_CHARS, observation_json


class ObservabilityTests(unittest.TestCase):
    def test_redacts_credentials_and_omits_reasoning(self):
        secret = "fake-test-key-value"
        payload = json.loads(observation_json({
            "input": f"api_key={secret}",
            "authorization": "Bearer private-token",
            "reasoning": "private chain of thought",
            "output": "safe answer",
        }))
        self.assertEqual(payload["input"], "api_key=[REDACTED]")
        self.assertNotIn("authorization", payload)
        self.assertNotIn("reasoning", payload)
        self.assertNotIn(secret, json.dumps(payload))
        self.assertEqual(payload["output"], "safe answer")

    def test_payload_size_is_bounded(self):
        encoded = observation_json({"text": "x" * (MAX_OBSERVATION_CHARS * 3)})
        result = json.loads(encoded)
        self.assertLessEqual(len(encoded), MAX_OBSERVATION_CHARS)
        self.assertTrue(result["text"].endswith("...[TRUNCATED]"))


if __name__ == "__main__":
    unittest.main()
