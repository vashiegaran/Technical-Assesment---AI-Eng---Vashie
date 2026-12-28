from collections.abc import Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from api.ingest.prepare import PreparedDocument, prepare_document


@dataclass(frozen=True)
class PreparationResult:
    path: Path
    media_type: str
    document: PreparedDocument | None = None
    error: Exception | None = None


def prepare_documents(
    documents: Iterable[tuple[Path, str]], *, max_workers: int = 3
) -> Iterator[PreparationResult]:
    if not isinstance(max_workers, int) or isinstance(max_workers, bool) or max_workers < 1:
        raise ValueError("max_workers must be a positive integer.")
    source = iter(documents)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        pending: dict[Future[PreparedDocument], tuple[Path, str]] = {}

        def submit_one() -> bool:
            try:
                path, media_type = next(source)
            except StopIteration:
                return False
            pending[executor.submit(prepare_document, path, media_type)] = (path, media_type)
            return True

        for _ in range(max_workers):
            if not submit_one():
                break
        while pending:
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in finished:
                path, media_type = pending.pop(future)
                try:
                    result = PreparationResult(path, media_type, document=future.result())
                except Exception as error:
                    result = PreparationResult(path, media_type, error=error)
                yield result
                submit_one()