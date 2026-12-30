# Agent Workflow Test Results

This file tracks the same end-to-end newsroom-style question across workflow versions. Version 1 is the baseline. Version 2 is the first run on the human-in-the-loop-style routed workflow (document/timeline reviewer routing and timeline gap search).

| Version | What it is | Recorded as |
|---|---|---|
| 1 | Baseline workflow | One run, metrics below; conversation `8eadba4c-…` and its 41 traces are in the app database |
| 2 | Routed Reviewer and timeline gap search | One run, metrics below; conversation `032a8d4d-…` and its 33 traces are in the app database |
| 2b | The Version 2 flow after later fixes (no Reviewer routing, second gap round), re-measured with the current Verify node | 3 runs, `data/eval/baseline-*.json` |
| 3 | Shared Research Engine with Graph, Document and Timeline agents, LLM-first tool choice and a request-wide budget | 3 runs, `data/eval/research-engine-*.json` |

Versions 1 and 2 have no raw eval files: they were run by hand in the app and written up here. Version 2b was added so Version 3 could be compared with the code as it stood before the change, because Version 2's faithfulness was scored by an earlier, more lenient Verify node.

## Test Prompt (Keep Identical)

```text
Compare the announced investments of Google, Microsoft, AWS and ByteDance in Malaysia by amount, location and stated objective. (2) Give a dated timeline of the data-centre developments involving Bridge Data Centres, AirTrunk and YTL. (3) Did the archive show that Google's or AWS's investment led to more data-centre projects being approved by MIDA, or does it only report them side by side? (4) Which government agencies are named and what do they do in these articles? (5) What does the archive say about AMD or Infineon in Malaysia? Cite every claim, and clearly mark anything the archive does not support.
```

## Version 1 — Baseline

- Run date: 2026-12-30 03:29 UTC (11:29 MYT)
- Conversation ID: `8eadba4c-0212-4fbc-8fb2-112b0ac84bc4`
- Request ID: `b02c6cea-f50c-4152-8d99-8444fbce1fb8`
- Model: OpenAI `gpt-4o-mini` for both `fast` and `strong` roles
- Archive/index: ready; 18 articles, 53 chunks, 235 entities, 174 relationships
- Initial plan:
  - Timeline researcher: Bridge Data Centres, AirTrunk and YTL
  - Hybrid comparison researcher: Google, Microsoft, AWS and ByteDance
  - Document researcher: causal relationship between Google/AWS investment and MIDA approvals
- Review retry: two document gap tasks were dispatched; the reviewer could not retry again after that round
- LLM calls: 24
- Sum of node timings: 167.97 seconds (node timings include parallel branch elapsed time; not wall-clock duration)
- Verification faithfulness: 0.70; 15 claims checked; invalid citation numbers: `[16]`, `[17]`
- Answer citations: 14 occurrences; 11 sources supplied to the writer

### Version 1 Findings

- The comparison table contained Google, Microsoft, AWS and ByteDance, but AWS fields were reported unavailable despite AWS articles being in the archive.
- The timeline included Bridge, YTL and AirTrunk. YTL's 2022-08-25 groundbreaking appeared, but the later AirTrunk JHB1 row had no citation.
- The answer correctly said the archive did not establish that Google or AWS investments caused MIDA approvals.
- AMD, Infineon and YTL were identified as unlinked in intent; the answer reported AMD and Infineon as archive gaps, but incorrectly reported YTL as missing from the timeline.
- The initial graph research task called `path_search` with invalid arguments.
- The skeptic ran twice and returned `none_found` for all selected claims.
- The reviewer retried twice-targeted document gaps; it did not send a task back to the timeline agent.
- Verification found four uncited items and two invalid citation numbers.

## Version 2 — Routed Reviewer + Timeline Gap Search

- Run date: 2026-12-30 05:46 UTC (13:46 MYT), same prompt, same archive (18 articles, 53 chunks, 235 entities, 174 relationships), same model (`gpt-4o-mini` for both roles)
- Conversation ID: `032a8d4d-718e-4df7-b18e-75c70dd0a1c9`
- Request ID: `a05ae0ff-6af0-4955-a123-d96108bc83b5`
- Initial plan: timeline (t1, timeline agent), comparison (t2, hybrid agent), causal (t3, document agent). Intent flags: temporal, comparison, causal all true; AMD and Infineon unlinked.
- Research: t1 ran 3 `timeline_search` calls plus a timeline gap pass (1 LLM gap-plan call, 1 `hybrid_search`, 1 `path_search` that failed `invalid_arguments`). t2 ran 4 `hybrid_search` (one per entity group) plus `graph_search`. t3 ran 2 `hybrid_search`.
- Skeptic: ran once on 3 claims, all `none_found`; skipped in the retry round as designed.
- Reviewer: round 0 `ready=false`, dispatched two **document** gap tasks (g1 YTL facts, g2 remaining checklist items); round 1 `ready=true`. No timeline retry was needed or selected.
- LLM calls: 16 (V1: 24), 2 failed schema validation (both planner). LLM time 77 s (V1 ~121 s), wall clock about 86 s (V1 ~137 s). Tokens: 44,258 in / 4,371 out.
- Verification faithfulness: 0.74 (V1 0.70), 23 claims checked (V1 15), invalid citations: none (V1: `[16]`, `[17]`).
- Answer: 22 `[n]` citations (V1 14), 13 sources (V1 11), Source column on both tables.

### Version 2 Findings

Improvements over Version 1:

- AWS row is now filled (RM29.2 billion / US$6.2 billion to 2038, cited `[1]`); V1 reported AWS as unavailable.
- Every timeline row has a citation, including AirTrunk JHB1 (2024-07-30) and YTL's 2022-08-25 groundbreaking; YTL is no longer reported as missing from the timeline.
- No invalid citation numbers; the Source column prevents uncited table rows.
- Causal question answered correctly as "reported side by side, no causal link", cited.
- AMD and Infineon correctly reported as not covered; this was reached without a separate failing path.
- 33% fewer LLM calls and about 37% lower wall clock.

Remaining defects:

- Planner failed validation twice (model returned 3 `extra_checklist` items, schema allowed 2), costing about 8.8 s. Fixed after this run: extra items are truncated.
- Timeline gap `path_search` failed with `invalid_arguments` because the model supplied `entities` but not `source`/`target`. Fixed after this run: falls back to the first two listed entities.
- Skeptic challenges were empty in saved metadata because the skipped retry-round skeptic returned `challenges: []` and overwrote round 0. Fixed after this run: skipped skeptic returns no state update.
- Every task received all nine entities (forced tasks reuse the full intent entity list), which makes searches and checklists broader than needed.
- Timeline is dominated by Google events (7 of 12 rows); Bridge, AirTrunk and YTL have only 4 rows, and some rows are near-duplicates (2023-11 and 2023-11-14).
- A row dated 2026-09-14 comes from a source whose publish date is 2026-09-14 (MIDA site page); the date is source metadata, not an event date.
- Comparison table lists MIDA as the named agency for Microsoft citing `[3]`, but that article names MITI.
- Government agencies answer lists only MIDA and DIO; PACU and MITI are named in the sources but not included.
- Investment objectives for AWS, AirTrunk and YTL are reported as not found, which is partly an archive limit.
- The 2024-10-17 MIDA approval date could not be matched to archive text; treat as unverified.
- Not confirmed: whether the timeline gap pass added any new cited events (the `path_search` failed; the `hybrid_search` returned 0 results).
- Ingestion extraction error remains (a speech closing line stored as an event); needs a re-ingest.

### Version 1 vs Version 2

| Metric | V1 | V2 |
|---|---|---|
| LLM calls | 24 | 16 |
| LLM time | ~121 s | ~77 s |
| Wall clock | ~137 s | ~86 s |
| Faithfulness | 0.70 | 0.74 |
| Claims checked | 15 | 23 |
| Invalid citations | 2 | 0 |
| Citations in answer | 14 | 22 |
| Sources | 11 | 13 |
| AWS row | Not available | Filled, cited |
| AirTrunk 2024 row | Uncited | Cited |
| YTL in timeline | Reported missing | Present |
| Tool errors | 1 `invalid_arguments` | 1 `invalid_arguments` (fixed) |
| Planner validation failures | 3 of 11 historic | 2 of 2 calls (fixed) |

## Version 2b — Current flow before the shared Research Engine (re-measured)

- Run date: 2026-12-30, same prompt, same archive (53 chunks, 235 entities, 174 relationships; 16 completed and 2 failed articles), `gpt-4o-mini` for both roles.
- Code state: Research -> Merge -> Skeptic -> Reviewer -> Writer -> Verify, one LLM decision step per research task, code-selected seed searches, `hybrid` mode for comparison tasks.
- Method: `python scripts/agent_eval.py run --label baseline --runs 3` against `/api/query/stream`. Raw per-run records are in `data/eval/baseline-*.json`. The three runs are one sample each, not a statistical test.

| Metric | Run 1 | Run 2 | Run 3 | Mean |
|---|---|---|---|---|
| Wall clock (s) | 69.3 | 54.6 | 50.5 | 58.1 |
| LLM calls | 12 | 12 | 11 | 11.7 |
| Tokens in / out | 25,495 / 2,534 | 25,989 / 2,745 | 23,657 / 2,716 | 25,047 / 2,665 |
| Tool calls | 16 | 17 | 17 | 16.7 |
| Faithfulness | 0.34 | 0.21 | 0.06 | 0.21 |
| Claims checked / uncited | 16 / 7 | 21 / 11 | 16 / 9 | 17.7 / 9.0 |
| Invalid citations | 0 | 0 | 0 | 0 |
| `[n]` citations in answer | 11 | 10 | 8 | 9.7 |
| Sources / claims | 8 / 14 | 9 / 16 | 5 / 13 | 7.3 / 14.3 |
| Name coverage (of 15 checks) | 11 | 12 | 12 | 11.7 |

Tool use per branch (identical in all three runs apart from one `graph_search` substitution):

- t1 timeline: 2 `timeline_search` (6 and 2 events), then 4 gap searches (`hybrid_search` / `graph_search`) that each returned 0 results. Required checklist items met: 4 of 5 or 6.
- t2 comparison (`hybrid` mode, 5 entities): 4 per-entity `hybrid_search` (2 to 3 results each) and 1 `graph_search` (15 edges). All 5 tool calls used by the seed. Required items met: 6 of 7 or 8.
- t3 causal (`document` mode): 1 to 2 `hybrid_search`. Required items met: only 2 of 4 or 5.
- LLM calls by node: Intent 1, Planner 1, timeline gap plan 2, research step 1, research finalize 2, Skeptic 2, Reviewer 1, Writer 1, Verify 0 or 1.

### Version 2b Findings

- **Faithfulness is not comparable to Version 2.** The Verify node now also reports any known entity named in a sentence but absent from its cited source. The low scores come mostly from the investment table: the "Named Agencies" column puts MIDA on rows whose cited source never mentions MIDA, and the AWS row and several timeline rows are uncited. Version 2b and Version 3 are comparable to each other, not to Version 2's 0.74.
- AWS investment amounts were unavailable in all three runs (Version 2 had them). AMD and Infineon were correctly reported as not covered.
- MITI appeared in 2 of 3 runs; DIO and PACU appeared in none. In run 2 the agencies list also included MDEC, with the note that its function was not detailed in the sources.
- The causal question was answered correctly in all runs ("side by side, no causal link").
- All four timeline gap searches per run returned nothing, so they cost calls without adding events. A 2026-09-14 row (a page publication date) appears as an event in at least one run.
- Source overlap proxy: sources cited by claims from different tasks overlapped by at most 2 keys (t1 and t2) and by 0 for the other pairs. Overlap among retrieved but uncited sources was not recorded in this baseline.
- Wall clock (51 to 69 s) and LLM calls (11 to 12) are lower than the Version 2 figures (86 s, 16), but Version 2 ran on an earlier flow, so this is not an improvement claim.

## Version 3 — Shared Research Engine with Graph, Document and Timeline profiles

- Run date: 2026-12-30, same prompt, archive, model and method as Version 2b (`--label research-engine`, 3 runs, raw records in `data/eval/research-engine-*.json`).
- Code state: one research engine for all profiles; every profile may use all five tools; the LLM chooses the first tool; up to 3 LLM decision steps per branch; at most 5 tool actions per branch; comparison tasks are assigned to the Document agent (kind stays `comparison`); claims are built from the evidence retrieved; one request-wide budget (30 LLM calls, 120k input tokens, 150 s) with capacity reserved for the stages after Research.

| Metric (mean, [range]) | Version 2b | Version 3 |
|---|---|---|
| Wall clock (s) | 58.1 [50.5 to 69.3] | 85.8 [70.0 to 103.0] |
| LLM calls | 11.7 [11 to 12] | 19.7 [19 to 20] |
| LLM calls that failed validation | 0 | 0.7 (one call in each of 2 runs, both recovered by the client retry) |
| Tokens in / out | 25,047 / 2,665 | 44,332 / 3,714 |
| Tool calls | 16.7 | 14.7 |
| Faithfulness | 0.21 [0.06 to 0.34] | 0.39 [0.29 to 0.53] |
| Claims checked / uncited sentences | 17.7 / 9.0 [7 to 11] | 15.3 / 3.0 [3 to 3] |
| Invalid citations | 0 | 0 |
| `[n]` citations / distinct sources in answer | 9.7 / 7.3 | 14.7 / 10.3 |
| Name coverage (of 15 checks) | 11.7 | 12.3 |
| AWS amount filled in the comparison table | 0 of 3 runs | 2 of 3 runs ("over RM29 billion") |
| Timeline rows with a citation | 6, 6 and 1 of 6 | 6 of 6 in all runs |
| Sentences whose cited source never mentions a named entity | 2, 3, 6 | 4, 4, 4 |

### Version 3 Branch Behaviour

- **LLM-first tool choice worked as intended.** The timeline agent chose `timeline_search` first in 3 of 3 runs. The comparison task (Document agent) searched one entity or pair per step (Google, then Microsoft or AWS, and so on) and code follow-ups covered ByteDance in 2 of 3 runs. The causal task used `hybrid_search` for all 3 steps.
- **Every branch used all 3 decision steps in every run** (9 of 9). No branch chose `finish` early, and no branch reached the 5-tool-call cap (maximum 4).
- **Later steps often added little.** On the causal task, steps 2 and 3 added 2 and 1, 2 and 0, and 3 and 1 new sources. The timeline agent's second gap search added 0 new sources in all 3 runs; its first added 1 source and fed one extraction call.
- **Required checklist items met:** timeline 4 of 4 or 4 of 6, comparison 6 of 6 or 6 of 8, causal 2 of 3 or 2 of 5. The LLM-judged "mechanism or link" item was never marked met, as in Version 2b.
- **Budget:** 19 to 20 of 30 LLM calls used (12 to 13 by Research, 7 to 8 by Intent, the Planner and the later stages). The reserve was never needed in these runs, so this evaluation does not show it working under pressure; that is covered only by the unit tests.
- **Source overlap between branches:** each branch retrieved 8 to 14 distinct sources; between any two branches 1 to 4 were shared (out of 17 to 23 distinct). No coordination mechanism is justified by this measurement.

### Version 3 Assessment

- **Observed:** more sources retrieved and cited (10.3 against 7.3), fewer uncited sentences (3 in every Version 3 run against 7 to 11 in Version 2b), a citation on every timeline row, and the AWS amount filled in 2 of 3 runs against 0 of 3.
- **Cost:** about 68% more LLM calls, 77% more input tokens and 48% more wall-clock time. Both versions finished well inside the 150 s deadline.
- **Not established:** that the quality differences are caused by the new architecture. There were 3 runs per version, the faithfulness ranges overlap (0.29 to 0.53 against 0.06 to 0.34), the verifier is a rule-and-LLM check that is itself noisy, and coverage here is regex presence plus a table-cell check, not human grading. The accurate statement is that the run-to-run differences point the same way, at a clearly higher cost.
- **Unchanged defects:** DIO and PACU were missing from all 6 runs, MITI from one run of each version, and 4 sentences per run still cite a source that does not mention the entity named (for example "Named Agencies: MIDA" in the investment table). These come from the Writer and Verify stages, which this change did not touch.
- **Open points:** the failed validations were in the Skeptic verdict (untouched code) and in the research finalizer (which gained an optional `checklist_updates` field); the stored trace has no output for either, so the cause is unconfirmed. Whether 2 decision steps would give most of the benefit at lower cost has not been measured.
