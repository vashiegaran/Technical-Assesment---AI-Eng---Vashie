from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Callable


@dataclass(frozen=True)
class TextChunk:
    position: int
    text: str
    token_count: int


@lru_cache(maxsize=1)
def _encoding():
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def _count_tokens(text: str) -> int:
    return len(_encoding().encode_ordinary(text))


def _split_long_sentence(text: str, limit: int, count: Callable[[str], int]) -> list[str]:
    parts = []
    while text:
        if count(text) <= limit:
            parts.append(text)
            break
        low, high = 1, len(text)
        best = 0
        while low <= high:
            middle = (low + high) // 2
            if count(text[:middle]) <= limit:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        if not best:
            raise ValueError("A character exceeds the chunk token limit.")
        boundary = text.rfind(" ", 0, best + 1)
        if boundary > 0:
            best = boundary
        part = text[:best].strip()
        if part:
            parts.append(part)
        text = text[best:].strip()
    return parts


def chunk_text(
    text: str,
    *,
    target_tokens: int = 300,
    max_tokens: int = 350,
    overlap_tokens: int = 50,
    min_tail_tokens: int = 40,
    token_counter: Callable[[str], int] | None = None,
) -> list[TextChunk]:
    if not 0 < target_tokens <= max_tokens or not 0 <= overlap_tokens < target_tokens or min_tail_tokens < 0:
        raise ValueError("Invalid chunk token limits.")
    count = token_counter or _count_tokens
    sentences = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        for sentence in re.split(r'(?<=[.!?])\s+(?=[A-Z0-9"\u201c])', paragraph.strip()):
            sentence = " ".join(sentence.split())
            if sentence:
                sentences.extend(_split_long_sentence(sentence, max_tokens, count))

    groups: list[list[str]] = []
    current: list[str] = []
    for sentence in sentences:
        candidate = " ".join([*current, sentence])
        if current and count(candidate) > target_tokens:
            groups.append(current)
            overlap: list[str] = []
            for previous in reversed(current):
                proposed = [previous, *overlap]
                if count(" ".join(proposed)) > overlap_tokens:
                    break
                overlap = proposed
            current = overlap if count(" ".join([*overlap, sentence])) <= max_tokens else []
        current.append(sentence)
    if current:
        groups.append(current)

    if len(groups) > 1 and count(" ".join(groups[-1])) < min_tail_tokens:
        previous = groups[-2]
        tail = groups[-1]
        overlap = 0
        for size in range(min(len(previous), len(tail)), 0, -1):
            if previous[-size:] == tail[:size]:
                overlap = size
                break
        merged = [*previous, *tail[overlap:]]
        if count(" ".join(merged)) <= max_tokens:
            groups[-2:] = [merged]

    return [TextChunk(position, chunk, count(chunk)) for position, group in enumerate(groups) if (chunk := " ".join(group))]