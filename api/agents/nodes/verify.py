import json
import re

from pydantic import BaseModel, Field

from api.agents.context import emit, request_context_from_config
from api.agents.limits import MAX_VERIFY_CLAIMS
from api.agents.prompts import VERIFIER_SYSTEM, build_system
from api.agents.types import Verification


class _Verdict(BaseModel):
    idx: int
    verdict: str


class _VerifierOutput(BaseModel):
    reasoning: str = ""
    claims: list[_Verdict] = Field(default_factory=list)


_CITATION = re.compile(r"\[(\d+)\]")
_NUMBER = re.compile(r"\d[\d,.]*")
_WORD = re.compile(r"\b[a-zA-Z]{5,}\b")
_STOP = {"about", "after", "before", "between", "could", "does", "from", "have", "other", "their", "there", "these", "those", "which", "while", "with", "would"}


def verify_node(state: dict, config: dict) -> dict:
    context = request_context_from_config(config)
    answer = state.get("answer", "")
    sources = state.get("sources", [])
    by_number = {source.n: source for source in sources if source.n is not None}
    entity_names = list(state.get("entities", []))
    for claim in state.get("claims", []):
        if claim.edge:
            entity_names.extend(str(value) for value in claim.edge.values() if isinstance(value, str))
    entity_names = list(dict.fromkeys(name for name in entity_names if name))
    sentences = _claim_sentences(answer, entity_names, state.get("claims", []))[:MAX_VERIFY_CLAIMS]
    supported = partial = checked = 0
    invalid = []
    unsupported = []
    uncertain = []
    for sentence in sentences:
        numbers = [int(number) for number in _CITATION.findall(sentence)]
        unknown = [number for number in numbers if number not in by_number]
        invalid.extend(unknown)
        if not numbers:
            unsupported.append(f"uncited: {sentence[:80]}")
            checked += 1
            continue
        cited_sources = [by_number[number] for number in numbers if number in by_number]
        missing_entities = _missing_cited_entities(sentence, cited_sources, entity_names)
        if missing_entities:
            unsupported.append(f"cited source does not mention {', '.join(missing_entities)}: {sentence[:120]}")
            checked += 1
            continue
        verdict = _rule_verdict(sentence, cited_sources)
        checked += 1
        if verdict == "supported":
            supported += 1
        elif verdict == "partial":
            uncertain.append((sentence, cited_sources))
        else:
            unsupported.append(sentence[:160])

    if uncertain and not getattr(context.client, "is_mock", False):
        try:
            payload = [{"idx": index, "claim": sentence,
                        "sources": [source.text[:800] for source in source_list]}
                       for index, (sentence, source_list) in enumerate(uncertain)]
            result = context.client.json(
                role="fast", system=build_system(VERIFIER_SYSTEM), user=json.dumps(payload, ensure_ascii=False),
                schema=_VerifierOutput, node="agent_verifier",
            )
            verdict_by_idx = {item.idx: item.verdict for item in result.claims}
            for index, (sentence, _source_list) in enumerate(uncertain):
                verdict = verdict_by_idx.get(index, "partial")
                if verdict == "supported":
                    supported += 1
                elif verdict == "partial":
                    partial += 1
                else:
                    unsupported.append(sentence[:160])
        except Exception:
            partial += len(uncertain)
    else:
        partial += len(uncertain)

    total = checked
    faithfulness = (supported + 0.5 * partial) / total if total else 1.0
    verification = Verification(faithfulness=faithfulness, invalid_citations=sorted(set(invalid)),
                                unsupported_claims=unsupported, checked_claims=checked)
    emit(context, "verification", verification.model_dump())
    return {"verification": verification}


def _claim_sentences(answer: str, entities: list[str], claims: list) -> list[str]:
    known = {name.casefold() for name in entities}
    for claim in claims:
        if claim.edge:
            known.update(str(value).casefold() for value in claim.edge.values())
    result = []
    for line in answer.splitlines():
        stripped = line.strip()
        stripped = re.sub(r"^(?:[-*+]\s+|\d+[.)]\s+)", "", stripped)
        if not stripped or stripped.startswith("#") or stripped.startswith("|---"):
            continue
        if stripped.startswith("|") and ("Date" in stripped or "Source" in stripped):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+(?!\[\d+\])", stripped):
            if sentence.startswith("Interpreting ") or "What the knowledge base does not cover" in sentence:
                continue
            plain = _CITATION.sub("", sentence)
            if any(char.isdigit() for char in plain) or _CITATION.search(sentence) or any(name in plain.casefold() for name in known):
                result.append(sentence)
    return sorted(result, key=lambda sentence: (not any(char.isdigit() for char in sentence),))


def has_content_match(sentence: str, sources: list) -> bool:
    text = " ".join(source.text.casefold() for source in sources)
    words = [word.casefold() for word in _WORD.findall(_CITATION.sub("", sentence)) if word.casefold() not in _STOP]
    matches = sum(word in text for word in set(words))
    return matches >= 2 or bool(words and matches == len(set(words)))


def _rule_verdict(sentence: str, sources: list) -> str:
    text = " ".join(source.text.casefold() for source in sources)
    numbers = _NUMBER.findall(_CITATION.sub("", sentence))
    all_numbers = all(number.casefold() in text for number in numbers)
    content_match = has_content_match(sentence, sources)
    if all_numbers and content_match:
        return "supported"
    if content_match or all_numbers:
        return "partial"
    return "unsupported"


def _missing_cited_entities(sentence: str, sources: list, entities: list[str]) -> list[str]:
    plain = _CITATION.sub("", sentence).casefold()
    source_text = " ".join(source.text.casefold() for source in sources)
    mentioned = []
    for entity in sorted(set(entities), key=len, reverse=True):
        pattern = r"(?<!\w)" + re.escape(entity.casefold()).replace(r"\ ", r"\s+") + r"(?!\w)"
        if re.search(pattern, plain):
            mentioned.append(entity)
    return [entity for entity in mentioned if not re.search(
        r"(?<!\w)" + re.escape(entity.casefold()).replace(r"\ ", r"\s+") + r"(?!\w)", source_text)]