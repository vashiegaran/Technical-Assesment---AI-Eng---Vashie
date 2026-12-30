from datetime import date
import re
import time
from typing import Iterator

from api.agents.dates import resolve_time_range
from api.agents.limits import DOMAIN_DESCRIPTION, SUMMARY_MARKER
from api.agents.types import (
	ClaimFlag,
	FinalClaim,
	FinalizeOutput,
	IntentOutput,
	Plan,
	PlannedTask,
	ResearchStep,
	ReviewJudgement,
	SkepticPlan,
	SkepticQuery,
	SkepticVerdict,
	SkepticVerdicts,
	SummarizeClaim,
	SummarizeOutput,
)


MOCK_STREAM_DELAY_S = 0.015
_DOMAIN_WORDS = re.compile(
	r"\b(chip|gpu|semiconductor|ai|nvidia|amd|intel|malaysia|export|data cent(?:re|er)|fab|wafer)\b", re.I
)
_QUESTION_START = re.compile(r"^(what|who|when|where|why|how|which|is|are|can|does|do|did)\b", re.I)
_CAUSAL = re.compile(
	r"\b(affect(?:ed|s)?|impact(?:ed|s)?|caus(?:e|ed|es)|because|led to|lead to|result(?:ed)? in|why|effect|"
	r"influenc(?:e|ed)|shap(?:e|ed)|drove|due to)\b", re.I,
)
_TIME_PATTERNS = (
	re.compile(r"\bbetween\s+\d{4}\s+and\s+\d{4}\b", re.I),
	re.compile(r"\bfrom\s+\d{4}\s+to\s+\d{4}\b", re.I),
	re.compile(r"\b\d{4}-\d{4}\b"),
	re.compile(r"\b(?:since|after|in|during)\s+\d{4}\b", re.I),
	re.compile(r"\b(?:past|last|over the last)\s+\d+\s+years?\b", re.I),
	re.compile(r"\b(?:past|last)\s+\d+\s+months?\b", re.I),
	re.compile(r"\blast year\b|\bthis year\b", re.I),
	re.compile(r"\b(?:recently|long time ago|over time|history|timeline)\b", re.I),
)


def mock_intent(question: str, *, linked_entities: list[str] | None = None,
				history: list[dict] | None = None, today: date | None = None) -> IntentOutput:
	linked_entities = linked_entities or []
	history = history or []
	today = today or date.today()
	standalone = question.strip()
	assumptions = []
	words = standalone.split()
	if history and (len(words) < 8 or re.search(r"\b(it|they|that|this|them)\b|what about|how about", standalone, re.I)):
		previous_entities = history[-1].get("entities", [])
		previous = previous_entities[0] if previous_entities else None
		if previous:
			standalone = re.sub(r"\b(it|they|that|this|them)\b", previous, standalone, flags=re.I)
			standalone = re.sub(r"\b(what about|how about)\b", f"what about {previous}", standalone, flags=re.I)

	lower = standalone.casefold()
	time_expression = next((match.group(0) for pattern in _TIME_PATTERNS if (match := pattern.search(standalone))), None)
	temporal = time_expression is not None
	causal = bool(_CAUSAL.search(standalone))
	comparison = bool(re.search(r"\b(compare|versus|vs\.?|compared with)\b", standalone, re.I))
	clauses = re.split(r"[;?]|\band\b", standalone, flags=re.I)
	multiple_questions = sum(bool(re.search(r"\b(what|how|why|who|when|which)\b", clause, re.I))
							for clause in clauses) >= 2
	route = "complex" if (multiple_questions or comparison or temporal and _spans_multiple_years(time_expression, today)
						   or causal and len(linked_entities) > 1) else "simple"
	if re.match(r"^(hi|hello|hey|thanks|thank you|what can you do)\b", lower, re.I):
		route = "chitchat"
	elif not linked_entities and not _DOMAIN_WORDS.search(standalone):
		route = "chitchat"

	if route == "chitchat":
		simple_kind = None
	elif len(linked_entities) == 0:
		simple_kind = "global"
	elif len(linked_entities) == 1:
		simple_kind = "entity"
	elif causal:
		simple_kind = "path"
	else:
		simple_kind = "relation"

	if not standalone.endswith("?") and not _QUESTION_START.search(standalone):
		if linked_entities:
			standalone = f"What does the archive say about: {standalone}?"
			assumptions.append("Treated statement as a question to check against sources")

	requested_format = "default"
	for keyword, value in (("table", "table"), ("bullet", "bullets"), ("brief", "brief"), ("detail", "detailed")):
		if keyword in lower:
			requested_format = value
			break
	return IntentOutput(
		standalone_question=standalone, assumptions=assumptions, route=route,
		simple_kind=simple_kind if route == "simple" else None, entities=linked_entities,
		temporal=temporal, time_expression=time_expression, requested_format=requested_format,
		is_claim=not standalone.endswith("?") and not bool(_QUESTION_START.search(standalone)),
		causal=causal, comparison=comparison,
	)


def _spans_multiple_years(expression: str | None, today: date) -> bool:
	if not expression:
		return False
	start, end, _ = resolve_time_range(expression, today)
	return bool(start and end and end.year - start.year >= 1)


def mock_planner(question: str, *, entities: list[str], date_from: str | None = None,
				 date_to: str | None = None) -> Plan:
	clauses = [part.strip(" ,.;") for part in re.split(r";|\band\b|\?", question, flags=re.I) if len(part.split()) >= 3]
	if not clauses:
		clauses = [question]
	tasks = []
	for clause in clauses[:3]:
		lowered = clause.casefold()
		if re.search(r"\b(between|since|over time|timeline|history|changed?|when)\b", lowered):
			kind = "temporal"
		elif re.search(r"\b(compare|versus|vs)\b", lowered):
			kind = "comparison"
		elif re.search(r"\b(affect|impact|cause|led to|because|why|effect)\b", lowered):
			kind = "causal"
		elif len(entities) >= 2:
			kind = "multi_hop"
		elif re.search(r"\b(what is|who is)\b", lowered):
			kind = "entity_profile"
		else:
			kind = "relation"
		tasks.append(PlannedTask(question=clause, kind=kind, entities=entities,
								 date_from=date_from, date_to=date_to))
	if not tasks:
		tasks = [PlannedTask(question=question, kind="global", entities=entities,
							 date_from=date_from, date_to=date_to)]
	return Plan(tasks=tasks[:3])


def mock_research_step(task, checklist, evidence, planned_actions, step_index) -> ResearchStep:
	updates = []
	handles = [item["handle"] for item in evidence if item.get("mentions_entity")]
	for item in checklist:
		if item.get("rule") == "llm" and handles:
			updates.append({"id": item["id"], "met": True, "evidence_handles": handles[:2]})
	if step_index < len(planned_actions):
		tool, args = planned_actions[step_index]
		return ResearchStep.model_validate({"checklist_updates": updates, "action": tool, "args": args,
											"reason": "deterministic demo plan"})
	return ResearchStep.model_validate({"checklist_updates": updates, "action": "finish"})


def mock_research_finalize(question: str, sources: list[dict], entity_names: list[str]) -> FinalizeOutput:
	claims = []
	for source in sources:
		text = source.get("text", "")
		sentences = re.split(r"(?<=[.!?])\s+", text.strip())
		sentence = next((part for part in sentences if any(name.casefold() in part.casefold() for name in entity_names)),
						sentences[0] if sentences else "")
		if sentence:
			year = re.search(r"\b(?:19|20)\d{2}\b", sentence)
			claims.append(FinalClaim(text=sentence, claim_type="fact", handles=[source["handle"]],
									 date=year.group(0) if year else None))
		if len(claims) == 3:
			break
	return FinalizeOutput(claims=claims)


def mock_simple_summarize(question: str, sources: list[dict], entity_names: list[str]) -> SummarizeOutput:
	finalized = mock_research_finalize(question, sources[:5], entity_names)
	return SummarizeOutput(claims=[SummarizeClaim(text=claim.text, handles=claim.handles)
								   for claim in finalized.claims])


def mock_skeptic_plan(claims, entity_names: list[str], queries_per_claim: int = 2) -> SkepticPlan:
	queries = []
	for claim in claims:
		first_entity = next((name for name in entity_names if name.casefold() in claim.text.casefold()),
							entity_names[0] if entity_names else "")
		words = sorted(set(re.findall(r"\b\w{4,}\b", claim.text.casefold())), key=lambda word: (-len(word), word))[:3]
		candidates = [f"despite {first_entity}", "other reasons " + " ".join(words)]
		for query in candidates[:queries_per_claim]:
			queries.append(SkepticQuery(claim_id=claim.id, purpose="alternative_cause", query=query.strip()))
	return SkepticPlan(queries=queries, graph_entity=entity_names[0] if entity_names else None)


def mock_skeptic_verdicts(claims, new_sources: dict[str, list[dict]]) -> SkepticVerdicts:
	verdicts = []
	cues = re.compile(r"\b(despite|however|but|unaffected|denied|instead|other reasons|due to|because of|constraint|shortage)\b", re.I)
	for claim in claims:
		evidence = new_sources.get(claim.id, [])
		match = next((source for source in evidence if cues.search(source.get("text", ""))), None)
		if match:
			verdicts.append(SkepticVerdict(claim_id=claim.id, verdict="alternative_explanation",
										   evidence_handles=[match["handle"]],
										   note="A source mentions another possible factor."))
		else:
			verdicts.append(SkepticVerdict(claim_id=claim.id, verdict="none_found", evidence_handles=[],
										   note="No counter-evidence found in the searches run."))
	return SkepticVerdicts(challenges=verdicts)


def mock_reviewer(claims, challenges, gaps) -> ReviewJudgement:
	challenged = {challenge.claim_id for challenge in challenges if challenge.verdict != "none_found"}
	flags = []
	for claim in claims:
		flag = "unsupported" if not claim.source_keys else "hedge" if claim.id in challenged else "ok"
		flags.append(ClaimFlag(claim_id=claim.id, flag=flag))
	return ReviewJudgement(claim_flags=flags)


def mock_writer_text(claims, challenges, citations: dict[str, list[int]], gaps: list[str], timeline_lines=None) -> str:
	usable = [claim for claim in claims if claim.flag != "unsupported"]
	first = usable[0] if usable else None
	first_cite = citations.get(first.id, [None])[0] if first else None
	summary = f"{first.text} [{first_cite}]" if first and first_cite is not None else "The archive did not return supported claims."
	lines = ["## Summary\n" + summary, "", "## Key findings"]
	challenge_by_claim = {item.claim_id: item for item in challenges}
	for claim in usable[:8]:
		is_summary_claim = first is not None and claim.id == first.id
		if is_summary_claim and claim.id not in challenge_by_claim:
			continue
		nums = citations.get(claim.id, [])
		cite_text = "".join(f"[{number}]" for number in nums)
		detail = f"- {claim.text} {cite_text}".rstrip()
		challenge = challenge_by_claim.get(claim.id)
		if challenge and challenge.verdict != "none_found":
			challenge_nums = citations.get(f"challenge:{claim.id}", [])
			detail = f"- Review: {challenge.note} {''.join(f'[{n}]' for n in challenge_nums)}".rstrip() if is_summary_claim else (
				detail + f" (other explanation: {challenge.note} {''.join(f'[{n}]' for n in challenge_nums)})")
		lines.append(detail)
	if timeline_lines:
		lines.extend(["", "## Timeline", "| Date | What | Who | Source |", "| --- | --- | --- | --- |"])
		lines.extend(f"| {line['date']} | {line['what']} | {', '.join(line['who'])} | {''.join(f'[{n}]' for n in line['citations'])} |"
					 for line in timeline_lines)
	if gaps:
		lines.extend(["", "## Coverage gaps"])
		lines.extend(f"- {gap.removeprefix('Coverage gap: ').removeprefix('Not found: ')}" for gap in dict.fromkeys(gaps))
	answer = "\n".join(lines)
	return answer + "\n" + SUMMARY_MARKER + (first.text if first else "No supported answer was found.")


def stream_words(text: str, delay: float = MOCK_STREAM_DELAY_S) -> Iterator[str]:
	words = re.findall(r"\S+\s*", text)
	for word in words:
		if delay:
			time.sleep(delay)
		yield word
