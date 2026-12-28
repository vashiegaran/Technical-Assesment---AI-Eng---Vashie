# 11 — Implementation Prompts (copy-paste, one unit at a time)

> Companion to `10_MULTI_AGENT_SPEC.md` (the **spec**). The implementation described by these units is now
> present in the workspace. Use the prompts to audit a unit, reproduce focused changes, or extend the system;
> do not rerun them wholesale over the implemented code. The spec remains the source of truth.

## How to use

1. Give the model **two things** per unit: (a) the **Common preamble** below, (b) the unit prompt. Also give it
   the spec sections listed under `READ` (paste the text; do not paraphrase).
2. Run units **in order** (U00 → U30). Do not start a unit until the previous unit's tests pass.
3. After each unit run the **Review prompt**. If tests fail, use the **Fix prompt**.
4. Test command (PowerShell, from the repository root):
   `api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "<pattern>"`
5. Small-model tips: one unit per conversation; paste only the listed spec sections; ask for the whole file in
   one answer; never ask for two units at once.

**Runtime prompts vs these prompts:** the system prompts the agents send to the LLM at runtime (intent, planner,
research step, …) are **already written in the spec §8.x** and are copied into `api/agents/prompts.py` by unit
U11. This file contains only the *coding* prompts.

---

## Common preamble (paste at the top of every unit)

```text
You are implementing one unit of a Python 3.12 / FastAPI / pydantic v2 project. Follow the SPEC sections I paste
exactly. Rules:
- Use the exact names, signatures, field names, constants and file paths from the spec. Do not rename anything.
- Implement ONLY this unit. Do not create or edit files that are not listed in FILES.
- Never change api/schema.sql, api/db.py, api/ingest/*, api/graph/*, api/llm/*, api/dashboard.py.
- Parameterized SQL only (?). Open the database only with api.db.read_connection. No string-built SQL.
- Tools and agents never raise for expected failures: return a result with `error` or `note` set.
- No network calls, no real LLM calls, no real model loading in tests. Use the fakes from api/tests/agent_fixtures.py.
- Use logging, never print. Type-hint everything. No new dependencies unless the unit says so.
- Never put `reasoning` text in any output, event, log or saved data.
- Write unittest tests (same style as api/tests/test_derived_search_api.py: tempfile, DNS guard patch).
- When finished, run the test command given in the unit and show the result. If anything in the spec is
  ambiguous, choose the simplest option and list it under "AMBIGUITIES" in your final message.
Final message format: FILES CREATED/EDITED, TEST RESULT, AMBIGUITIES, DEVIATIONS (should be "none").
```

---

# Phase 0 — Foundations

## U00 — constants, types, state, evidence store, dates, tool context

```text
UNIT U00 — Foundations.
READ: spec §0, §2 (data facts), §4, §5.1–§5.4, §7.0, §7.1.3 (date helpers) and §8.1.2 (date table).
FILES (create): api/agents/__init__.py, api/agents/limits.py, api/agents/types.py, api/agents/state.py,
  api/agents/evidence.py, api/agents/dates.py, api/tools/__init__.py (empty for now), api/tools/types.py,
  api/tools/common.py, api/tests/test_agents_foundations.py
DO:
1. limits.py: every constant in spec §4 with the exact value, plus estimate_tokens(text) = ceil(len(text)/4).
2. api/tools/types.py: Source, EntityRef, EdgeRef, PathResult, EventRef, ToolResultBase and the five result
   models exactly as in §5.1.
3. api/agents/types.py: TaskKind, AgentName, ChecklistItem, Task, Claim, ToolCallLog, Finding, Challenge,
   Review, Verification exactly as in §5.3. state.py: AgentState exactly as in §5.4 (use typing.Annotated and
   operator.add for `findings`).
4. evidence.py: EvidenceStore per §5.2 (thread-safe with a Lock): add, add_many, get, by_key, handle_of,
   keys_for (drops unknown handles), all, view_line, distinct_articles. Handles are "E1","E2",... in insertion order.
   Re-adding the same key returns the same handle and merges `scores` keeping the max per score name.
5. dates.py: parse_iso_prefix, partial_range, overlaps, resolve_time_range (every row of the table in §8.1.2,
   `today` is a parameter), years_between.
6. tools/common.py: ToolContext (frozen dataclass: database_path, worker, settings, today, models), ERROR_CODES,
   load_chunks(connection, chunk_ids) per §7.0 (batches of 500, excludes non-completed or deletion-requested
   articles), to_source(row, scores). For `models` use a forward reference to ModelProvider (defined in U02);
   give it a default of None for now and note that U02 will set the default.
TESTS (test_agents_foundations.py): every row of the §8.1.2 table with today=2026-12-28; partial_range,
  overlaps (open bounds), parse_iso_prefix("2025-05-28T10:00:00Z") and ("May 2025" -> None); EvidenceStore handle
  stability, duplicate key, keys_for dropping unknown handles, 100 threads adding distinct keys -> 100 handles;
  pydantic models accept the spec's example values and reject bad enums.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_foundations.py"
```

## U01 — test fixtures and fakes

```text
UNIT U01 — Shared test fixtures.
READ: spec §2, §13.1 (including the fixture data table and the FakeModels definition), §7.7.1 (ModelProvider).
FILES (create): api/tests/agent_fixtures.py, api/tests/test_agent_fixtures.py
DO:
1. build_fixture_db(folder) -> Path: call api.db.initialize_database(folder / "app.db"), then insert EXACTLY the
   rows of the fixture table in §13.1 using api.db.write_transaction (settings keep their defaults). Use the
   readable ids from the spec ("c40", "e-nv", "ev1", ...). Fill articles.media_type='text/plain', file_path='x',
   content_hash = 64 hex chars unique per article, status='completed', deletion_requested as in the table,
   clean_text and summary can be short strings. relationships need confidence, type, source ('llm' or 'wikidata'),
   chunk_id as in the table. Entities need normalized_name = api.ingest.entities.normalize_name(name) and
   aliases JSON ('["NVIDIA","Nvidia Corp"]' for Nvidia).
2. FakeWorker: status() -> {"ready": True, "running": True, "starting": False, "error": None}; search_chunks and
   search_derived return scripted lists set by the test (dict keyed by ("chunks", mode) and ("derived", kind));
   record calls in a list; `raise_error` attribute makes both raise RuntimeError("Chunk index is not ready.").
3. FakeLLM: is_mock = False; .json(role, system, user, schema, node) pops the next scripted object for that node
   (scripts are dicts node -> list of pydantic objects or exceptions); .text(...); .stream(...) yields scripted
   chunks; records (node, role, user) per call; raises AssertionError if a node has no scripted response.
4. FakeModels implementing ModelProvider exactly as defined in §13.1 (rerank = overlap-1.0, embed = hashed
   bag-of-words 64 dims via zlib.crc32, L2-normalised, fail_rerank / fail_embed flags, call recording).
TESTS: fixture DB builds in a temp dir and row counts match the table; deleted-article chunk exists but its
  article is deletion_requested; FakeWorker error flag; FakeLLM scripted order and the missing-script assertion;
  FakeModels determinism and failure flags.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agent_fixtures.py"
```

---

# Phase 1 — Tools

## U02 — local models, reranker and MMR

```text
UNIT U02 — Ranking.
READ: spec §0 rule 4, §2 (cross-encoder, embedder, model cache rows), §4 (ranking constants), §7.7 (all).
FILES (create): api/tools/models.py, api/tools/ranking.py, api/tests/test_tools_ranking.py
FILES (edit): api/tools/common.py (ToolContext.models default = default_models())
DO:
1. models.py: ModelProvider Protocol, FastEmbedModels (lazy, locked, never raises, failures remembered per
   capability, L2-normalised embeddings, cache_dir from FASTEMBED_CACHE_PATH), default_models() singleton,
   warm_up(). Import fastembed lazily inside methods so importing the module never loads a model.
2. ranking.py: rerank_sources, mmr_select, select_evidence, order_for_context, count_good_sources exactly as in
   §7.7.2 (copy the numbered steps; implement them in that order). Inputs are never mutated.
TESTS: every case listed under "ranking (test_tools_ranking.py, with FakeModels)" in spec §13.2, plus
  FastEmbedModels with fastembed classes patched to raise.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_ranking.py"
```

## U03 — `link_entities`

```text
UNIT U03 — link_entities and resolve_entity_name.
READ: spec §2 (normalize_name, derived search), §5.1 (EntityRef), §7.1, §7.1.1, §4 (ENTITY_MIN_SCORE, LINK_MAX_NGRAM).
FILES (create): api/tools/entities.py, api/tests/test_tools_entities.py
DO: implement exactly the steps of §7.1: index from SQL (names + aliases normalized with
  api.ingest.entities.normalize_name), n-gram longest-match pass with position consumption, vector fallback via
  ctx.worker.search_derived(kind="entity") only when fewer than `limit` found, ordering, community_title.
  Worker errors (RuntimeError/ValueError) are swallowed. resolve_entity_name returns the first or None.
TESTS: the `link_entities` cases in §13.2 (alias match, longest match, unknown text, vector fallback threshold,
  worker error).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_entities.py"
```

## U04 — edge helpers (date rule, aggregation, scoring)

```text
UNIT U04 — Edge helpers.
READ: spec §7.1.2, §7.1.3, §4 (EDGE_EVIDENCE_CHUNKS), §5.1 (EdgeRef).
FILES (create): api/tools/edges.py, api/tests/test_tools_edges.py
DO: fetch_edge_rows (the exact SQL in §7.1.2; entity filter via placeholders), row_in_range (4-rule date logic),
  aggregate_edges (group by source_id,target_id,type; mean confidence; weight; distinct articles; origin;
  chunk_ids = top EDGE_EVIDENCE_CHUNKS distinct chunks by confidence; undated = all rows undated),
  load_pagerank(connection) -> dict, edge_score (formula and multipliers in §7.1.2).
TESTS using the fixture DB: 2025 range excludes the 2023-10 RESTRICTS row, keeps the 2025-04 row, keeps rows
  with NULL occurred_at whose article published in range, keeps fully undated rows flagged undated=True;
  wikidata rows flagged origin="wikidata" and halved score; deleted-article rows excluded; aggregation maths on a
  hand-built list of rows.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_edges.py"
```

## U05 — `hybrid_search`

```text
UNIT U05 — hybrid_search.
READ: spec §7.0, §7.2 (all 11 steps), §7.7.2 (rerank_sources, mmr_select), §5.1.
FILES (create): api/tools/hybrid.py, api/tests/test_tools_hybrid.py
DO: HybridSearchArgs (pydantic, with the validation in §7.0: query 1..2000 after strip, dates must be real and
  ordered, entities <=5, limit clamped 1..30) and hybrid_search(ctx, **args) -> HybridSearchResult. Follow steps
  1–11 literally: two worker calls (dense then sparse, limit=HYBRID_FETCH), load_chunks, entity filter, date
  filter with undated flagging and UNDATED_PENALTY, RRF, build Sources, rerank_sources on the first
  RERANK_CANDIDATES, mmr_select(k=limit), notes. Worker errors -> error="index_not_ready" with no message leak.
  Use the ranking helpers from api/tools/ranking.py; do not re-implement them.
TESTS: all `hybrid_search` cases in §13.2 including the rerank/MMR additions (FakeModels, fail_rerank,
  use_reranker="false").
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_hybrid.py"
```

## U06 — `graph_search`

```text
UNIT U06 — graph_search.
READ: spec §7.0, §7.3, §7.1.2, §5.1 (GraphSearchResult), §4 (GRAPH_* constants).
FILES (create): api/tools/graph_tool.py, api/tests/test_tools_graph.py
DO: GraphSearchArgs and graph_search per §7.3: resolve focus entity; hop-by-hop expansion using fetch_edge_rows
  with the date rule; cap neighbourhood at GRAPH_MAX_NEIGHBORHOOD_NODES by pagerank; aggregate; score with the
  x1.5 focus boost; keep GRAPH_TOP_EDGES; evidence from edge chunk_ids via load_chunks; optional hybrid_search
  call (limit=3) when `query` is given (errors ignored); note about dates.
TESTS: the `graph_search` cases in §13.2.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_graph.py"
```

## U07 — `path_search`

```text
UNIT U07 — path_search.
READ: spec §7.0, §7.4 (all 10 steps), §7.1.2, §5.1 (PathSearchResult).
FILES (create): api/tools/path_tool.py, api/tests/test_tools_path.py
DO: PathSearchArgs (max_hops default 3 clamped 1..4, k default 3 clamped 1..5) and path_search: resolve both
  entities; build the date-filtered aggregated edge list; undirected nx.Graph keeping the cheapest directed edge
  per pair (cost = 1.1 - confidence, wikidata fixed 0.6); nx.shortest_simple_paths limited to PATH_CANDIDATES with
  NetworkXNoPath/NodeNotFound handled; filter by hops; path_score = mean(edge_score)/sqrt(hops); build PathResult
  with ORIGINAL edge direction and on_path=True; evidence from edge chunk_ids; notes for each failure case.
TESTS: the `path_search` cases in §13.2 (3-hop YTL route first, max_hops=2 gives none, 2025 range gives none,
  unknown/same entity notes, clamping).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_path.py"
```

## U08 — `community_search`

```text
UNIT U08 — community_search.
READ: spec §7.0, §7.5, §5.1 (CommunitySearchResult).
FILES (create): api/tools/communities.py, api/tests/test_tools_communities.py
DO: CommunitySearchArgs and community_search per §7.5: worker.search_derived(kind="community"), join the
  `communities` table for title/summary/size, Source(type="community", key=f"community:{id}"), one grounding
  archive chunk per community from provenance.chunk_ids, the constant note, index_not_ready on worker errors.
TESTS: the `community_search` cases in §13.2.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_communities.py"
```

## U09 — `timeline_search`

```text
UNIT U09 — timeline_search.
READ: spec §7.0, §7.6 (all 11 steps), §7.1.3, §5.1 (EventRef, TimelineSearchResult).
FILES (create): api/tools/timeline.py, api/tests/test_tools_timeline.py
DO: TimelineSearchArgs (entities 1..5, limit default 25 clamped 1..50, optional query) and timeline_search:
  resolve entities; the SQL of step 2; Python date overlap filter; drop events with no live source; score;
  counts_by_year over ALL in-range matches; top `limit` then sort ascending by date; who list; source_keys (<=2);
  items via load_chunks; truncated/total_available; constant note.
TESTS: the `timeline_search` cases in §13.2 (ev1..ev3 ascending, counts {"2023":1,"2025":2}, scoring order,
  empty range, deleted source dropped, limit clamp).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_timeline.py"
```

## U10 — tool registry and `run_tool`

```text
UNIT U10 — Registry.
READ: spec §7.0 (registry and runner, error codes), §5.3 (ToolCallLog).
FILES (edit): api/tools/__init__.py ; (create) api/tests/test_tools_registry.py
DO: TOOLS dict with exactly hybrid_search, graph_search, path_search, community_search, timeline_search
  (ToolSpec: name, args_model, function, result_model; link_entities is NOT registered). run_tool(ctx, name,
  raw_args) -> (result, ToolCallLog) with the 4 steps in §7.0; unknown tool and invalid args return a result of
  the right model type with error="invalid_arguments"; exceptions become error="internal_error" and are logged
  with logging.exception without returning the message.
TESTS: unknown tool; invalid args; exception inside a tool does not leak its message; ToolCallLog.results equals
  the main list length; every registered tool is callable on the fixture DB through run_tool.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_tools_*.py"
```

---

# Phase 2 — Simple chat (milestone M1)

## U11 — all runtime prompts (`prompts.py`)

```text
UNIT U11 — Runtime prompts.
READ: spec §8.0 (injection clause, node names), and the "System prompt" blocks in §8.1, §8.2 (Step D), §8.4,
  §8.5.3 (RESEARCH_STEP_SYSTEM, RESEARCH_FINALIZE_SYSTEM), §8.7 (SKEPTIC_PLAN_SYSTEM, SKEPTIC_VERDICT_SYSTEM),
  §8.8 (REVIEWER_SYSTEM), §8.9.3 (WRITER_SYSTEM), §8.10 (verifier).
FILES (create): api/agents/prompts.py, api/tests/test_agents_prompts.py
DO: define these module-level constants, copying the spec text verbatim (replace the {placeholders} with
  str.format-compatible fields and document them in a comment): INJECTION_CLAUSE, INTENT_SYSTEM, PLANNER_SYSTEM,
  RESEARCH_STEP_SYSTEM, RESEARCH_FINALIZE_SYSTEM, SIMPLE_SUMMARIZE_SYSTEM, SKEPTIC_PLAN_SYSTEM,
  SKEPTIC_VERDICT_SYSTEM, REVIEWER_SYSTEM, WRITER_SYSTEM, VERIFIER_SYSTEM. Add build_system(template, **fields)
  that formats and appends INJECTION_CLAUSE to every prompt that shows source text (research step/finalize,
  simple summarize, skeptic verdict, reviewer, writer, verifier). VERIFIER_SYSTEM (spec §8.10 step 6): "Decide
  for each numbered sentence whether the cited source text supports it: supported, partial or unsupported."
TESTS: every constant is non-empty; every prompt that shows source text contains the injection clause after
  build_system; placeholders all resolve without KeyError for the documented fields; no prompt tells the model to
  output its reasoning to the user.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_prompts.py"
```

## U12 — checklists and rule engine

```text
UNIT U12 — Checklists.
READ: spec §8.3 (rule codes table, templates table), §5.3 (ChecklistItem, Task), §5.1 (Source), §2 (entity types).
FILES (create): api/agents/checklists.py, api/tests/test_agents_checklists.py
DO: RunData dataclass (evidence sources, paths, edges, events, counts_by_year, calls, community_count, task dates);
  build_checklist(task_id, kind, entities, extras=()) with the exact templates and ids "<task_id>.<n>";
  apply_rules(task, run_data, ctx) marking items met (never un-meets) and filling evidence_keys for every rule
  code in the table: has_date, has_who (SQL on chunk_entities joined to entities types PERSON/COMPANY/
  ORGANIZATION via ctx.database_path), has_event, min_sources:N, path_found, evidence_per_hop,
  entity_covered:NAME, entity_covered_any, communities:N, period_covered, llm (left untouched here).
TESTS: each rule with a hand-built RunData (met and unmet cases); templates and ids per kind; extras appended as
  rule "llm"; apply_rules idempotent and never un-meets.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_checklists.py"
```

## U13 — deterministic mocks for every LLM node (`mocks.py`)

```text
UNIT U13 — Mocks.
READ: spec §10 (whole table + mock writer template), §8.1 (IntentOutput), §8.2 D (SummarizeOutput), §8.4
  (Plan, fallback plan rules), §8.5.3 (ResearchStep, FinalizeOutput), §8.7 (SkepticPlan, SkepticVerdicts),
  §8.8 (ReviewJudgement).
FILES (create): api/agents/mocks.py, api/tests/test_agents_mocks.py
DO: one pure, deterministic function per node returning the SAME pydantic output type the real LLM node returns:
  mock_intent, mock_planner (also used as the planner fallback), mock_research_step, mock_research_finalize,
  mock_simple_summarize, mock_skeptic_plan, mock_skeptic_verdicts, mock_reviewer, and mock_writer_text(...)
  returning the template of §10 plus MOCK_STREAM_DELAY_S = 0.015 and a helper stream_words(text, delay) generator.
  Where a mock needs entities or sources it receives them as plain arguments (no DB access inside mocks except
  through the arguments).
TESTS: same input -> same output (call twice); each mock output validates against its schema; mock_intent cases
  (chitchat for weather, simple for "What is Nvidia?", complex for the worked-example question and for
  "compare ... and ...", pronoun rewrite with history, time_expression extraction); mock_planner kinds by regex;
  mock_writer_text starts with "[Mock] ", contains <<<SUMMARY>>> and numbered citations.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_mocks.py"
```

## U14 — Agent 0: Intent & Rewrite (+ chitchat reply)

```text
UNIT U14 — Agent 0.
READ: spec §8.0, §8.1 (all sub-steps incl. 8.1.1 and 8.1.2), §5.4 (state fields it sets), §9.3 (traced_node).
FILES (create): api/agents/context.py (RequestContext, CancelledRequest, time_left, near_deadline, over_budget,
  is_cancelled, emit helper — per §9.2), api/agents/nodes/__init__.py, api/agents/nodes/intent.py,
  api/tests/test_agents_intent.py
DO: node function intent_node(state, config) -> partial state, following steps 1–4 of §8.1: load history from
  messages (last HISTORY_MESSAGES, use `summary`, assistant entities from metadata), link_entities hints, one
  LLM call (client.json role="fast", node="agent_intent", schema IntentOutput) or mock_intent when
  client.is_mock, post-processing rules 1–6 (entity linking, dates via resolve_time_range, complexity override,
  needs_skeptic with the exact causal regex, simple_kind inference), fallback on LLM failure, emit `meta`.
  chitchat_node(state, config) streams the fixed replies of §8.1.1 as `token` events (no LLM, no retrieval).
TESTS: the Intent tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_intent.py"
```

## U15 — Simple path (retrieve → select → summarize)

```text
UNIT U15 — Simple path.
READ: spec §8.2 (A, B, C, D), §7.7.2 (select_evidence, order_for_context, count_good_sources), §5.2, §8.5.3 only
  for the relationship-claim construction rule ("Graph agent — claims by code").
FILES (create): api/agents/nodes/simple.py, api/tests/test_agents_simple.py
DO: simple_retrieve_node: run the tool calls of the table in step A through run_tool with the question's dates,
  put all sources in the EvidenceStore, fuse by RRF (RRF_W_TEXT / RRF_W_GRAPH), call select_evidence with
  pinned best-path chunk keys, order_for_context, escalation rule (step C) setting escalated/route and emitting
  the progress detail; simple_summarize_node: one fast LLM call (node="agent_simple_summarize", schema
  SummarizeOutput) or mock_simple_summarize; convert handles to keys, drop unknown handles/claims without keys,
  add relationship claims built by code from edges, fallback summary per spec.
TESTS: each simple_kind calls exactly the tools in the table (FakeWorker call recording); path evidence is
  pinned into context; escalation triggers when count_good_sources < 2 and not when simple_kind == "global";
  unknown handles dropped; relationship claims have chunk keys; fallback on LLM failure.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_simple.py"
```

## U16 — Agent 7: Writer

```text
UNIT U16 — Agent 7 (Writer).
READ: spec §8.9 (8.9.1–8.9.5), §5.3 (Claim.flag), §4 (MAX_ANSWER_SOURCES, REPORT_BUDGET, SUMMARY_MARKER), §10 (mock writer).
FILES (create): api/agents/nodes/writer.py, api/tests/test_agents_writer.py
DO: number_sources(claims, challenges, evidence) per 8.9.1 (usable claims, first-use order, MAX_ANSWER_SOURCES
  cap, drop whole claims whose sources are all dropped, assign Source.n); build_writer_payload per 8.9.2 with the
  REPORT_BUDGET drop order; writer_node: emit `sources` BEFORE any token, stream with client.stream(role="strong",
  node="agent_writer") holding back the trailing 20 characters so SUMMARY_MARKER is never emitted, split answer
  and summary (fallback summary = first sentence), mock path streams mock_writer_text word by word, template
  fallback + state["error"]="writer_fallback" on failure or passed deadline.
TESTS: the Writer tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_writer.py"
```

## U17 — Citation check (`verify.py`)

```text
UNIT U17 — Citation check.
READ: spec §8.10 (all 8 steps), §5.3 (Verification).
FILES (create): api/agents/nodes/verify.py, api/tests/test_agents_verify.py
DO: verify_node: sentence splitting and skip rules, claim-sentence selection (cap MAX_VERIFY_CLAIMS, numbers first),
  [n] parsing, invalid_citations, uncited -> unsupported, rule pass (numbers and entity/content-word match),
  optional single LLM call (node="agent_verifier") ONLY in real mode and ONLY for `partial` sentences, faithfulness
  formula, emit `verification`. Never rewrites the answer.
TESTS: the Verify tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_verify.py"
```

## U18 — persistence

```text
UNIT U18 — Persistence.
READ: spec §11.3, §2 (chat tables), §5.4.
FILES (create): api/agents/nodes/persist.py, api/tests/test_agents_persist.py
DO: create_conversation_and_user_message(database_path, question, conversation_id) (title = first 60 chars;
  unknown conversation_id raises LookupError), update_user_summary(...), save_node (insert assistant message with
  the metadata JSON of §11.3), save_error_message(...). Each write is ONE api.db.write_transaction and never
  wraps a tool or LLM call. A recursive strip_reasoning(obj) guard removes any key named "reasoning" before
  json.dumps.
TESTS: persistence tests in §13.3 (order of messages, summary update, metadata has no "reasoning" key at any depth,
  error metadata, unknown conversation).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_persist.py"
```

## U19 — LangGraph wiring (simple + chitchat branches) and runner

```text
UNIT U19 — graph.py (part 1) and runner.py.
READ: spec §9 (all), §11.4, §5.4. Add `langgraph` to api/requirements.txt (pin the version you install).
FILES (create): api/agents/graph.py, api/agents/runner.py, api/tests/test_agents_graph.py
DO: traced_node decorator (§9.3); build_graph() returning a compiled StateGraph (no checkpointer) with nodes
  intent, chitchat, simple_retrieve, simple_summarize, writer, verify, views (placeholder returning {}), save and
  the conditional routing of §9.1 for the chitchat/simple branches; planner is an unconnected placeholder that
  returns {"gap_round": 0} for now (escalation target). runner.run_query(app_state, request, emit): settings
  snapshot, create_client, ToolContext (+default_models()), EvidenceStore, UsageLedger, RequestContext,
  usage_scope, graph.invoke, build QueryResponse (§11.1 shape) from final state + ledger. Every parallel branch
  body must run inside contextvars.copy_context().run(...).
TESTS: with scripted nodes/FakeLLM: chitchat bypasses retrieval; simple path never reaches planner; cancel flag
  stops before writer; QueryResponse has no "reasoning" and no raw handles ("E1") in `answer`.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_graph.py"
```

## U20 — Chat API and SSE

```text
UNIT U20 — api/chat.py and main.py wiring. (Milestone M1)
READ: spec §11.1, §11.2, §6.2, §13.4, plus api/main.py (existing routes and middleware).
FILES (create): api/chat.py, api/tests/test_chat_api.py ; (edit) api/main.py (ONLY: new parameter
  agent_runner_factory=None on create_app and app.include_router(build_chat_router(...)))
DO: QueryRequest (question stripped 1..1000, conversation_id optional UUID string, mode Literal["agentic"]);
  POST /api/query, POST /api/query/stream (SSE format, thread -> queue bridge, heartbeat every 15 s, disconnect
  sets the cancel event), GET /api/conversations, GET /api/conversations/{id}, DELETE /api/conversations/{id}
  (204). Error handling per §11.1 (404, 422, 500 "Query failed." with details only logged) and SSE error codes
  of §11.2. Runner is injectable for tests.
TESTS: the API tests in §13.4 (shape, 422/404, event order with `sources` before the first `token`, error then
  `done`, conversation endpoints, history passed to intent on a follow-up, chitchat works with worker=None).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_chat_api.py"
ACCEPTANCE: spec §13.5 scenario 1 passes in mock mode. Then run the whole suite:
  api\.venv\Scripts\python.exe -m unittest discover -s api/tests
```

---

# Phase 3 — Complex path (milestone M2)

## U21 — Agent 1: Planner

```text
UNIT U21 — Agent 1 (Planner).
READ: spec §3.3 (kinds table), §8.4 (all post-processing steps), §8.3 (templates), §5.3 (Task).
FILES (create): api/agents/nodes/planner.py, api/tests/test_agents_planner.py
DO: planner_node: one strong LLM call (node="agent_planner", schema Plan with PlannedTask) or mock_planner; the
  post-processing pipeline 1–7 in order (fallback plan for invalid/empty output, truncate to MAX_TASKS, de-dup,
  entity name validation and kind downgrades, date inheritance/narrowing, kind->agent mapping, ids t1..tN +
  build_checklist with extras); emit `plan`; return the tasks. It also exports `fan_out(state)` returning the
  list of Send objects for research branches (used by graph.py in U28).
TESTS: the Planner tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_planner.py"
```

## U22 — shared research loop + Agent 2: Graph Researcher

```text
UNIT U22 — Research loop and Agent 2 (Graph Researcher).
READ: spec §8.5.1, §8.5.2 (seed table), §8.5.3 (entire: loop, whitelist, code follow-ups, ResearchStep,
  evidence the LLM sees, finalize), §7.7.2 (select_evidence), §8.3, §5.3 (Finding, Claim).
FILES (create): api/agents/nodes/research.py, api/tests/test_agents_research_graph.py
DO: research_node(payload, config) dispatching by task.agent; the shared loop function run_research_loop(task,
  agent, ctx) implementing the pseudo-code literally (calls budget, cancel/deadline checks, whitelist enforcement,
  dates injected by CODE into every LLM-chosen action, max_hops clamp, two-calls-without-new-sources stop,
  code-chosen follow-ups before any LLM call); ResearchStep call (node="agent_research_step", fast) or
  mock_research_step; graph-agent finalize: relationship claims by code, LLM facts only for kinds entity_profile/
  comparison/global (node="agent_research_finalize"), gaps for unmet required items and tool errors; return
  {"findings": [Finding]}; emit `finding` and progress. Any exception inside a branch becomes a Finding with
  gaps=["Research failed: graph"].
TESTS: the Graph researcher tests in §13.3 (seed per kind, one-call stop when rules are met, hops+1 follow-up
  capped at 4, whitelist, dates injected, relationship claims by code, edge without chunks -> gap, 5-call cap,
  no-new-sources stop).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_research_graph.py"
```

## U23 — Agent 3: Document Researcher

```text
UNIT U23 — Agent 3 (Document Researcher).
READ: spec §8.5.2 (document seed), §8.5.3 (loop, ResearchStep, FinalizeOutput, finalize validation rules and
  fallback), §8.3 (causal template), §7.2 (hybrid_search behaviour).
FILES (edit) api/agents/nodes/research.py ; (create) api/tests/test_agents_research_document.py
DO: add the document-agent branch to the shared loop: seed hybrid_search with task dates, entities[:3], hints
  (limit/query); whitelist = hybrid_search only; `llm` checklist items decided by ResearchStep; FinalizeOutput
  always; handles -> keys via EvidenceStore.keys_for; drop claims without keys; "causal" allowed for this agent;
  claims with one distinct article get strength single_source (set later by merge); finalize fallback per spec.
TESTS: the Document researcher tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_research_document.py"
```

## U24 — Agent 4: Timeline Researcher (deterministic)

```text
UNIT U24 — Agent 4 (Timeline Researcher).
READ: spec §8.5.4, §7.6 (timeline_search output), §5.3 (Finding.events/counts_by_year).
FILES (edit) api/agents/nodes/research.py ; (create) api/tests/test_agents_research_timeline.py
DO: timeline branch: one timeline_search call (seed row), apply_rules, one event Claim per returned event (skip
  events without source_keys), gaps for years with zero events (only when both dates are set) and the "N more
  events not listed" gap, store events and counts_by_year in the Finding, tool error -> gap. NO LLM CALLS.
TESTS: the Timeline researcher tests in §13.3 (asserts FakeLLM recorded zero calls).
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_research_timeline.py"
```

## U25 — Merge

```text
UNIT U25 — Merge.
READ: spec §8.6 (all 7 steps), §5.3 (Claim.strength, claim_type order).
FILES (create): api/agents/nodes/merge.py, api/tests/test_agents_merge.py
DO: merge_node: stable ordering and ids k1..kN, de-duplicate by normalize_name(text) merging source_keys and
  keeping the most specific claim_type (causal > event > relationship > fact), strength from distinct articles,
  drop claims without keys, merge checklists per task (met in any finding), union of gaps, skeptic target
  selection (causal first, then single_source, then single-source relationship; skip already challenged;
  SKEPTIC_MAX_CLAIMS). Idempotent: running it again on the same findings gives the same output.
TESTS: the Merge tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_merge.py"
```

## U26 — Agent 6: Reviewer

```text
UNIT U26 — Agent 6 (Reviewer).
READ: spec §8.8 (steps 1–3, retry table, fallback), §5.3 (Review), §9.4 (budget rules).
FILES (create): api/agents/nodes/reviewer.py, api/tests/test_agents_reviewer.py
DO: reviewer_node: code analysis (unmet required items, retryable vs not-retryable table, unsupported claims),
  one fast LLM call (node="agent_reviewer", schema ReviewJudgement) or mock_reviewer (skipped when there are no
  claims), decision logic (contradicts -> at least hedge, gap tasks with agent/hints per the table, g1..g2,
  gap_round increment, MAX_GAP_ROUNDS, near-deadline/over-budget -> ready), fallback on LLM failure, emit `review`.
  Export `route_after_review(state)` returning "writer" or the list of Send objects for gap tasks.
TESTS: the Reviewer tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_reviewer.py"
```

## U27 — views (answer subgraph + timeline)

```text
UNIT U27 — Views.
READ: spec §8.11, §7.1.2 (fetch_edge_rows, aggregate_edges), §11.1 (subgraph/timeline shapes).
FILES (create): api/agents/nodes/views.py, api/tests/test_agents_views.py
DO: views_node: build the answer subgraph (best path only per finding, cited-chunk entities by mention count,
  <=40 nodes, on_path flags, names in addition to ids) and the timeline view (only when events exist, ascending,
  citations = Writer n values, gaps) and emit `subgraph` / `timeline`.
TESTS: the Views tests in §13.3.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests -p "test_agents_views.py"
```

## U28 — LangGraph wiring (complex path)

```text
UNIT U28 — graph.py (part 2). (Milestone M2)
READ: spec §9.1 (full table), §9.4, §9.5, §3.2 (flow), §15 (worked example), §13.5.
FILES (edit): api/agents/graph.py, api/agents/nodes/views.py (hook), api/tests/test_agents_graph.py
DO: connect planner -> Send fan-out (planner.fan_out), research -> merge -> skeptic (placeholder pass-through
  returning {"challenges": []} for now) -> reviewer -> (writer | Send gap tasks round 1), writer -> verify ->
  views -> save; escalation edge simple_retrieve -> planner; findings use the `add` reducer; after the gap round
  go research -> merge -> skeptic -> reviewer and force ready (gap_round == MAX_GAP_ROUNDS); research branch
  exceptions never fail the request; timeouts per §9.4.
TESTS: graph wiring tests in §13.3 (fan-out of three tasks, gap round at most once, escalation reaches planner,
  skeptic placeholder skipped when not needed) + acceptance scenarios 2 (without skeptic), 4 and 5 of §13.5.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests
```

---

# Phase 4 — Skeptic (milestone M3)

## U29 — Agent 5: Skeptic

```text
UNIT U29 — Agent 5 (Skeptic).
READ: spec §8.7 (steps 1–3, validation, fallback), §7.7.2 (select_evidence for the verdict view), §4 (SKEPTIC_*),
  §5.3 (Challenge), §8.8 (how the Reviewer uses challenges), §8.9.2 (how the Writer uses them).
FILES (create): api/agents/nodes/skeptic.py, api/tests/test_agents_skeptic.py ;
  (edit) api/agents/graph.py (replace the placeholder skeptic node)
DO: skeptic_node: skip when needs_skeptic is false, no targets, near deadline or over budget (emit progress
  "skipped"); plan call (node="agent_skeptic_plan", schema SkepticPlan) or mock_skeptic_plan; search with the
  tool whitelist hybrid_search/graph_search/path_search and the SKEPTIC_MAX_CALLS total budget (graph_entity must
  be one of the claim task's entities, alt_path names validated, dates injected from the claim's task); new
  sources = keys not already supporting any target claim; verdict call (node="agent_skeptic_verdict", schema
  SkepticVerdicts) over select_evidence(query=claim.text, k=SKEPTIC_VIEW_K, budget=SKEPTIC_VIEW_BUDGET) or
  mock_skeptic_verdicts; validation (non-none_found needs >=1 valid new handle else none_found; evidence_keys via
  keys_for; searches_run); fallback none_found with the fixed note; emit one `challenge` event per item.
  After a gap round only claims without a challenge are processed.
TESTS: the Skeptic tests in §13.3 + acceptance scenarios 2 (full) and 3 of §13.5.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests
```

---

# Phase 5 — Hardening

## U30 — budgets, cancellation, warm-up, metrics

```text
UNIT U30 — Hardening.
READ: spec §9.2–§9.4, §11.1 (metrics), §12, §13.5 (scenario 6), §7.7.1 (warm_up), §14 (Phase 5).
FILES (edit): api/agents/context.py, api/agents/graph.py, api/agents/runner.py, api/main.py (ONLY a background
  warm_up() call in the lifespan, guarded so a failure never blocks startup), tests.
DO: enforce deadlines (30 s simple / 90 s complex), near-deadline and MAX_LLM_CALLS / MAX_INPUT_TOKENS skipping of
  skeptic and gap rounds, cancellation at every node entry and between research tool calls (message saved with
  metadata.error="cancelled"), timeout_partial template answer, metrics block (latency_ms, node_timings,
  llm_calls, tokens, cost_usd, tool_calls, gap_rounds) from the ledger and tool logs, model warm-up in a
  background thread.
TESTS: budget/deadline tests, scenario 6 (cancel after planner), metrics shape, warm-up failure does not block startup.
RUN: api\.venv\Scripts\python.exe -m unittest discover -s api/tests
ACCEPTANCE: all six scenarios of §13.5 pass, and the §17 checklist is fully ticked.
```

---

## Review prompt (run after every unit)

```text
Review the unit you just implemented against the spec sections I pasted. Check, and fix anything that fails:
1. Every name, field, constant and file path matches the spec exactly (list any difference).
2. No file outside FILES was changed; no forbidden file (schema.sql, db.py, ingest/*, graph/*, llm/*, dashboard.py) touched.
3. Tools/agents return error/note on expected failures and never raise; exceptions are logged, not returned.
4. SQL is parameterized everywhere; no f-string SQL built from user, LLM or document text (placeholder lists made
   only from "?" are fine).
5. No "reasoning" text reaches an output, event, log or saved metadata.
6. Task date ranges are injected by code into every date-capable tool call (where applicable).
7. Tests cover every bullet under TESTS and run without network, real LLM or real models.
Reply with: PASS or a numbered list of defects with the fix applied, then the test output.
```

## Fix prompt (when tests fail)

```text
The test command failed. Here is the output: <paste>. Fix the SOURCE code to satisfy the spec; do not weaken or
delete tests unless a test contradicts the spec (then quote the spec line and fix the test). Change only the
files listed in FILES for this unit. Re-run the same command and show the result.
```

## Integration prompt (after U20, U28, U29)

```text
Run the full suite: api\.venv\Scripts\python.exe -m unittest discover -s api/tests
Then run these acceptance scenarios from spec §13.5 and report PASS/FAIL for each with evidence (test names):
<list the scenarios available at this milestone: M1 -> 1; M2 -> 1,2 (no skeptic),4,5; M3 -> 1-6>.
Do not change code unless a scenario fails; if one fails, fix the minimal code and re-run the full suite.
```
