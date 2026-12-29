import unittest

from api.answer_evaluation import evaluate_answer


class Models:
    def embed(self, texts):
        return [[1.0, 0.0], [0.6, 0.8]]

    def rerank(self, query, texts):
        return [0.75] * len(texts)


class Client:
    is_mock = False
    models = {"fast": "test-model"}

    def json(self, **kwargs):
        self.payload = kwargs
        return {"relevance": {"score": 4, "reason": "Relevant"},
                "completeness": {"score": 3, "reason": "Partly covered"}}


class AnswerEvaluationTests(unittest.TestCase):
    def test_judge_and_local_signals_are_separate(self):
        client = Client()
        result = evaluate_answer("Question?", "Answer.", [{"snippet": "Evidence."}], client=client, models=Models())
        self.assertEqual(result["answer_similarity"], 0.6)
        self.assertEqual(result["context_relevance_scores"], [0.75])
        self.assertEqual(result["judge"]["relevance"]["score"], 4)
        self.assertEqual(client.payload["role"], "fast")

    def test_mock_does_not_invent_judge_scores(self):
        client = Client()
        client.is_mock = True
        result = evaluate_answer("Question?", "Answer.", [], client=client, models=Models())
        self.assertIsNone(result["judge"])
        self.assertEqual(result["judge_status"], "unavailable")
        self.assertIsNone(result["context_relevance_scores"])


if __name__ == "__main__":
    unittest.main()