from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from api.ingest.batch import prepare_documents


class BatchPreparationTests(unittest.TestCase):
    def test_bounded_parallelism_and_failure_isolation(self) -> None:
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        active = 0
        peak = 0

        def prepare(path: Path, media_type: str):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if path.name in ("0", "1"):
                    barrier.wait(timeout=5)
                if path.name == "2":
                    raise ValueError("bad document")
                return path
            finally:
                with lock:
                    active -= 1

        with patch("api.ingest.batch.prepare_document", side_effect=prepare):
            results = list(prepare_documents(((Path(str(index)), "text/plain") for index in range(5)), max_workers=2))
        self.assertEqual(peak, 2)
        self.assertEqual(len(results), 5)
        self.assertEqual([result.path.name for result in results if result.error], ["2"])

    def test_worker_limit_is_validated(self) -> None:
        for limit in (0, -1, True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                list(prepare_documents([], max_workers=limit))

    def test_submissions_are_bounded_and_lazy(self) -> None:
        consumed = []

        def documents():
            for index in range(10):
                consumed.append(index)
                yield Path(str(index)), "text/plain"

        with patch("api.ingest.batch.prepare_document", return_value=None):
            results = prepare_documents(documents(), max_workers=2)
            next(results)
            self.assertEqual(len(consumed), 2)
            results.close()

    def test_real_text_documents_and_quality_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            good = root / "good.txt"
            bad = root / "bad.txt"
            good.write_text("A semiconductor supply chain produces many advanced chips. " * 20, encoding="utf-8")
            bad.write_text("Too short", encoding="utf-8")
            results = list(prepare_documents([(good, "text/plain"), (bad, "text/plain")], max_workers=2))
        by_name = {result.path.name: result for result in results}
        self.assertIsNotNone(by_name["good.txt"].document)
        self.assertIsNone(by_name["good.txt"].error)
        self.assertIsNotNone(by_name["bad.txt"].error)