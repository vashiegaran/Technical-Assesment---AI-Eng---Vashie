# 13. End-to-end flow: from a question to a cited answer

This document follows one request through the system, stage by stage, in the order it runs. It is based on the code, not on the earlier design notes. Every number quoted (limits, caps, thresholds) comes from `api/agents/limits.py` or the code that uses it.

**How to read it.** Each step says who makes the decision:

| Label | Meaning |
|---|---|
| **LLM** | A language model call. `fast` and `strong` are two model roles chosen in settings (`llm_model_fast`, `llm_model`). |
| **Code** | Ordinary Python: rules, filters, limits, SQL. Same input always gives the same output. |
| **Tool** | A retrieval function over the archive (search, graph, timeline). Tools are code, not LLM. |

---

## 1. The big picture

```mermaid
flowchart TD
    A[POST /api/query or /api/query/stream] --> B[run_query: set up request]
    B --> C[Intent]
    C -->|chitchat| D[Chitchat reply]
    C -->|simple| E[Simple retrieve]
    C -->|complex| F[Planner]
    E -->|enough evidence| G[Simple summarize]
    E -->|not enough evidence| F
    F --> H1[Research task t1]
    F --> H2[Research task t2]
    F --> H3[Research task t3]
    H1 --> I[Merge]
    H2 --> I
    H3 --> I
    I --> J[Skeptic]
    J --> K[Reviewer]
    K --> L[Writer]
   K -->|up to 2 focused follow-ups, one round| H1
    G --> L
    L --> M[Verify]
    M --> N[Views]
    N --> O[Save]
    D --> O
    O --> P[done event with full response]
```

| Stage | LLM calls | Purpose |
|---|---|---|
| Intent | 1 (`fast`) | Understand the question, pick a route |
| Planner | 1 (`strong`) | Split a complex question into up to 4 research tasks |
| Research (per task) | up to 3 decision calls (`fast`), 1 finalize, 1 per timeline extraction | Search the archive and collect evidence |
| Merge | 0 | Combine findings and de-duplicate claims |
| Skeptic | 2 (`fast`), often skipped | Look for counter-evidence |
| Reviewer | 1 or 2 (`fast`) | Flag weak claims, note gaps, optionally delegate focused follow-up research once |
| Writer | 1 (`strong`, streamed) | Write the cited answer |
| Verify | 0 or 1 (`fast`) | Check the answer against its citations (report only) |
| Views | 0 | Build the graph and timeline panels |
| Save | 0 | Store the answer and metadata |

---

## 2. Stage 0: the request arrives

Code: `api/chat.py`, `api/agents/runner.py`.

### 2.1 Endpoints

| Endpoint | Behaviour |
|---|---|
| `POST /api/query` | Runs the whole workflow, returns one JSON response |
| `POST /api/query/stream` | Runs the workflow in a background thread and streams events to the browser as Server-Sent Events |

### 2.2 Request validation (Code)

`QueryRequest` accepts:

| Field | Rule |
|---|---|
| `question` | Trimmed, 1 to 1000 characters |
| `conversation_id` | Optional, must be a UUID. If given and not found in the database, the API returns 404 |
| `mode` | Only `"agentic"` is accepted |

### 2.3 Streaming mechanics (Code)

- The workflow thread pushes events into a queue. The HTTP response reads the queue and sends each as an SSE message.
- A `: ping` is sent every 15 seconds if nothing else is ready.
- If the browser disconnects, a `cancelled` flag is set. Every node checks it and stops.
- Event names sent to the browser: `progress`, `meta`, `token`, `sources`, `plan`, `finding`, `challenge`, `review`, `verification`, `subgraph`, `timeline`, `done`, `error`.

---

## 3. Stage 0b: setting up the run

Code: `run_query` in `api/agents/runner.py`.

1. **Save the user message.** A new conversation is created if there is no `conversation_id` (title is the first 60 characters of the question). The question is inserted as a `user` message.
2. **Load settings** from the database and **create the LLM client**. If no real provider is configured, a mock client is used and a warning is emitted.
3. **Create per-request objects:**
   - `UsageLedger`: records every LLM call (tokens, cost, time).
   - `ToolContext`: database path, ingestion worker (for the vector index), settings, today's date, ranking models.
   - `EvidenceStore`: a registry that gives every retrieved source a short handle (`E1`, `E2`, ...). LLMs cite handles, and code turns handles back into real sources.
   - `RequestContext`: bundles the above, plus the deadline and the cancel flag.
4. **Initial state:** `question`, research `gap_round = 0`, Reviewer `review_round = 0`, empty `findings`, `challenges`, `gaps`.
5. **Run the LangGraph workflow** (`build_graph` in `api/agents/graph.py`).
6. **After the run:** write all traces to the database, compute metrics, build `QueryResponse`, emit `done`.

On cancellation or an unexpected error, an error message row is saved for the assistant and the error is raised.

### 3.1 The wrapper around every node (Code)

Each node is wrapped by `traced_node`. It:

- stops if the request is cancelled;
- emits `progress` events (`started`, `completed`, `failed`) with timings;
- records an input/output trace for observability;
- adjusts the deadline:
  - the deadline starts at **150 s**;
  - after Intent, a `complex` route keeps 150 s; any other route is cut to **30 s**;
  - if the simple path later escalates to complex, the deadline is reset to 150 s.

### 3.2 Request-wide limits

| Limit | Value | Used by |
|---|---|---|
| Deadline, simple / complex | 30 s / 150 s | Whole request |
| "Near deadline" | less than 15 s left | Timeline, Skeptic and every other stage stop starting new work |
| Research time reserve | 30 s | Research stops starting new steps when less than 45 s remain, so the later stages can finish |
| LLM call cap | 30 per request | One shared budget in `api/agents/budget.py`; every LLM call passes through it. Research may not use the last 8 calls |
| Input token cap | 120,000 per request | Same budget. Research may not use the last 30,000 tokens |
| Tool actions per research branch | 5 | One research branch (a timeline search over many names counts as one action) |

---

## 4. Stage 1: Intent

Code: `api/agents/nodes/intent.py`. Output type: `IntentOutput` in `api/agents/types.py`.

### 4.1 What goes in

| Input | Where it comes from |
|---|---|
| `question` | The user |
| `history` | The last 20 messages of this conversation, excluding the current one. Each has a role, a short summary (or the first 200 characters of the text) and, for assistant messages, the entity names used |
| `linked_entity_hints` | Code scans the question for names that exist in the archive (see 4.2) |

### 4.2 Entity linking (Code, `api/tools/entities.py`)

1. Load the archive's entity names and aliases, normalised.
2. Scan the question for word groups of up to 5 words, longest first, and match them to entities.
3. If the local vector index is ready and fewer matches were found than requested, add matches from a dense entity search (minimum score 0.65).
4. Return the matched names as hints.

The hints are sent to the Intent LLM along with the question. Their usefulness has not been measured. The retrieval tools resolve names themselves, so they are optional.

### 4.3 The LLM call (`fast`, node `agent_intent`)

The prompt asks for JSON with:

| Field | Meaning |
|---|---|
| `standalone_question` | The question rewritten so it makes sense without the history |
| `assumptions` | Interpretations it made |
| `route` | `chitchat`, `simple` or `complex` |
| `simple_kind` | `entity`, `relation`, `path` or `global` (simple route only) |
| `entities` | Names as written in the question |
| `temporal`, `time_expression` | Whether a timeline or period is asked for, and the time words copied verbatim (no date arithmetic by the LLM) |
| `causal`, `comparison` | Question-type flags |
| `requested_format` | `default`, `table`, `bullets`, `brief`, `detailed` |
| `is_claim` | The user stated a claim instead of asking a question |

If the call fails or returns invalid data, code falls back to a simple route with entities taken from the hints.

### 4.4 What code does after the LLM

| Step | Logic |
|---|---|
| Chitchat | If the route is `chitchat`, stop here with an empty state apart from the standalone question. The user message summary is saved |
| Entity resolution | Union of the LLM's entities, the question hints, and entities found in the rewritten question. Each name is resolved to a stored entity by `link_entities(limit=1)` or by company-prefix matching (`resolve_entity_family`, for example "YTL"). Resolved names go in `entities`; names with no confident match go in `unlinked_entities` |
| Dates | `resolve_time_range(time_expression, today)` turns words like "between 2023 and 2025" into `date_from` and `date_to`. A note about the interpretation may be added to `assumptions` |
| Flags | `comparison`, `temporal` and `causal` are true if the LLM said so **or** a keyword pattern matches (compare/versus; timeline/chronological/over time/history; affect/impact/cause/why/led to...) |
| Route upgrade | A `simple` route becomes `complex` if the rewritten question has 2 or more question clauses, the date range spans at least one calendar year boundary, or the question is a comparison |
| `needs_skeptic` | True only for complex routes that are causal, a claim, or a comparison |
| Persist | The standalone question is saved as the user message's summary (used as history next time) |

"Unlinked" means no confident entity match. It does not prove the archive has nothing on that name.

### 4.5 Output to the next stage

`original_question`, `standalone_question`, `assumptions`, `route`, `simple_kind`, `entities`, `unlinked_entities`, `temporal`, `comparison`, `causal`, `date_from`, `date_to`, `requested_format`, `is_claim`, `needs_skeptic`, `escalated` (false at this point).

### 4.6 Routing (Code)

| Route | Next node |
|---|---|
| `chitchat` | Chitchat |
| `simple` | Simple retrieve |
| `complex` | Planner |

---

## 5. The chitchat path

A canned reply, streamed word by word. A greeting (hi, hello, thanks, "what can you do") gets a welcome message; anything else gets "I can only answer questions about ...". Then Save. No tools, no LLM.

---

## 6. The simple path

Code: `api/agents/nodes/simple.py`. Used for one focused question.

### 6.1 Simple retrieve (Code and Tools, no LLM)

The `simple_kind` decides which tools run:

| `simple_kind` | Tools, in order |
|---|---|
| `entity` | `graph_search` on the entity, then `hybrid_search` |
| `relation` | `path_search` (max 2 hops), `graph_search` on the first entity, then `hybrid_search` on both entities |
| `path` | `path_search` (max 4 hops), then `hybrid_search` on both entities |
| `global` (and anything else) | `community_search`, then `hybrid_search` |

Then:

1. **Fuse** the text and graph results with reciprocal rank fusion (`k = 60`, text weight 1.0, graph weight 1.2). Community summaries go first.
2. **Select** the best evidence (default `top_k` 8, 4000-token budget) and order it for the prompt.
3. **Decide whether to escalate.** The question is escalated to the complex route if it is not `global`, has not already escalated, **and** either no selected source is good enough (`count_good_sources == 0`) or `unlinked_entities` is not empty.
4. If escalated: a progress message "Not enough evidence, switching to deep research" is sent, the deadline is reset to 150 s, and the flow continues to the Planner.
5. In both cases a small graph view (path or edges found) is sent to the browser.

### 6.2 Simple summarize (LLM `fast`, then Code)

The LLM sees the question and the selected sources (with handles) and returns claims, each citing handles, plus gaps. Code keeps only claims whose handles resolve to real sources, and adds relationship claims from graph edges that have source text. If the LLM fails, the first sentence mentioning an entity in each source is used.

The result goes straight to the Writer. The simple path has no Skeptic or Reviewer.

---

## 7. Stage 2: Planner (complex route)

Code: `api/agents/nodes/planner.py`, `api/agents/checklists.py`.

### 7.1 What goes in

The original and standalone question, the entities (with the stored type and description when found), the `comparison`, `temporal` and `causal` flags, the date range, the assumptions, today's date, and whether the question was escalated.

### 7.2 The LLM call (`strong`, node `agent_planner`)

The prompt asks for 1 to 4 non-duplicative research tasks. The `comparison`, `temporal` and `causal` flags are treated as hard requirements: each true flag needs a task of the matching kind. Every separate sub-question that the other tasks do not cover must get its own `lookup` task.

Each proposed task (`PlannedTask`) has a question, a `kind` (`entity_profile`, `relation`, `multi_hop`, `comparison`, `temporal`, `causal`, `global`, `lookup`), entity names, optional dates, and up to 2 extra checklist lines. A `lookup` task is a factual sub-question answered from article text that no other kind covers, such as which agencies are named and what they do; it may list no entities. If the LLM fails, a rule-based planner is used instead.

### 7.3 What code does to the proposals

In this order:

1. **Add missing required tasks.** If `comparison`, `temporal` or `causal` is true and no proposed task has that kind, code adds one:
   - comparison: the original question;
   - temporal: "Build a chronological timeline of: " plus the original question;
   - causal: "Does the archive show a causal effect or only parallel reporting? " plus the original question.
2. **Sort** by kind: `temporal`, then `comparison`, then `causal`, then everything else.
3. **For each task, up to 4 total:**
   - keep only entity names that Intent supplied (case-insensitive); if none remain, use all of Intent's names (a `lookup` task keeps an empty list);
   - a `relation` or `multi_hop` task with fewer than 2 entities becomes `entity_profile`;
   - skip duplicates with the same kind and entity set;
   - set dates: inherit the question's range unless the task narrows it inside that range;
   - assign the **research agent** from the kind (table below);
   - number it `t1`, `t2`, `t3`, `t4`;
   - build its checklist from the kind (section 8.4).
4. If no task survives, use the rule-based fallback.
5. Emit the `plan` event.

| Task kind | Research agent (`agent`) |
|---|---|
| `temporal` | `timeline` |
| `causal`, `comparison`, `lookup` | `document` |
| `entity_profile`, `relation`, `multi_hop`, `global` | `graph` |

The agent is set by code. The LLM does not choose it. A comparison task keeps `kind = "comparison"`, so it keeps its per-entity checklist and per-entity queries (section 8). The `hybrid` agent name is no longer produced but is still accepted for messages saved earlier.

### 7.4 Fan-out (Code)

LangGraph sends each task to its own Research branch. The branches run in parallel. If the plan is empty, the flow goes straight to the Writer.

---

## 8. Stage 3: Research

Code: `api/agents/nodes/research.py` (the engine), `api/agents/profiles.py` (the three agents), `api/agents/budget.py` (the budget). One branch per task, all running at the same time. Each returns a `Finding`.

All three agents run the **same engine**. They differ in their prompt, responsibility and preferred tools, not in what they are allowed to use.

### 8.1 Research agents

| Agent | Runs tasks of kind | Responsibility | Preferred tools |
|---|---|---|---|
| `graph` | entity_profile, relation, multi_hop, global | Entities, relationships, paths, communities; judge whether graph evidence answers the task | `graph_search`, `path_search`, `community_search` |
| `document` | causal, comparison, lookup | Article content: statements, supporting and contradicting evidence, refined queries | `hybrid_search` |
| `timeline` | temporal | Dated events, chronological consistency, supporting evidence for dates, missing periods | `timeline_search` |

**All five tools are available to every agent.** A preferred tool is a preference, not a restriction: the prompt tells the agent to stay with its preferred tools unless the evidence shows a specific gap another tool fills, and to give that reason in the `reason` field.

### 8.2 The tools (Code, over the archive)

| Tool | What it does |
|---|---|
| `hybrid_search` | Article text search. Runs dense (meaning) and sparse (keyword) search, fuses them, optionally keeps only chunks that mention the requested entities, filters by date (undated chunks kept with a 0.5 score penalty), allows at most 3 chunks per article, re-ranks the top 30, and picks the final list with MMR. Default 10 results, maximum 30. Returns `index_not_ready` if the vector index is unavailable |
| `graph_search` | The neighbourhood of one entity in the knowledge graph, with its strongest edges and evidence chunks (limits: 2 hops, 60 nodes, top 15 edges, 2 evidence chunks per edge) |
| `path_search` | Up to 3 paths between two entities, maximum 4 hops, with evidence chunks per edge |
| `community_search` | Summaries of graph communities for broad themes (default 3, maximum 5) |
| `timeline_search` | Dated events for entities (section 9.2) |

Every tool call is validated against a schema. Bad arguments, unknown entities or index problems come back as an error and become a gap, never an exception.

### 8.3 The first action: chosen by the LLM

There is **no mandatory code-selected seed search**. On the first decision step the agent receives the task, its checklist and the tool guide, with no evidence yet, and chooses the first tool call itself.

Code keeps a default first action per task type for two cases only: demo mode (no real LLM) and a failed decision call.

| Task type | Default first action |
|---|---|
| temporal | `timeline_search` over the task's entities |
| comparison | `hybrid_search` per entity (up to 4), query "`<entity>`: investment amount, location, technology and objective", limit 8; then one `graph_search` |
| causal | `hybrid_search`: task question, first 3 entities, limit 10 |
| lookup | `hybrid_search`: task question, first 3 entities if any, limit 20 |
| entity_profile | `graph_search` on the first entity, 2 hops |
| relation | `path_search` first to second entity, 2 hops, 3 paths |
| multi_hop | `path_search`, hops from hints or 3 |
| global | `community_search` |

Whatever the LLM or the default chooses, code then validates the call: task dates are always forced into the arguments, `path_search` hops are clamped to 1 to 4, `hybrid_search` entities are cut to 5, `community_search` limit to 5 and `timeline_search` limit to 50. After each tool call, code re-checks the checklist and records the sources.

### 8.4 Checklists

A checklist is a to-do list for the task. Each item has a **rule**. Rules marked `llm` are judged by the LLM; all others are checked by code after each search.

| Task kind | Checklist items (rule) |
|---|---|
| entity_profile | what it is (`llm`); main activities or products (`llm`); at least 1 archive source |
| relation | relationship between the entities (path found, or a direct edge between exactly those two); supporting evidence (every hop edge has source text); at least 1 archive source |
| multi_hop | connecting path found; evidence for each hop; at least 2 sources |
| comparison | facts for each entity (that entity covered by the evidence); at least 2 sources |
| temporal | what happened (an event exists); when (dated); who was involved; at least 2 sources; covers the requested period (optional) |
| causal | mechanism or link (`llm`); supporting evidence (an entity covered); at least 2 sources |
| global | main themes identified (at least 2 community summaries); at least 1 archive source |
| lookup | relevant statements found (`llm`); at least 2 sources |

Any `extra_checklist` lines from the Planner are added as `llm` items. "At least N sources" counts distinct articles.

### 8.5 The loop

Each branch runs up to **3 decision steps** (`MAX_RESEARCH_STEPS`). One step is one LLM decision followed by at most one tool action.

1. **Stop check (code).** The loop ends before a step if any of these hold:
   - the request is cancelled, or less than 45 s remain (15 s near-deadline plus the 30 s reserve for later stages);
   - every required checklist item is met (a timeline branch keeps going while open date gaps remain, so it can decide whether to fill them);
   - the branch has used its 5 tool actions;
   - the last two actions both found no source new to this branch;
   - the request cannot afford another research LLM call (section 3.2).
2. **Decide (LLM).** The agent returns checklist updates, then one tool call or `finish` (section 8.6).
3. **Finish is a request, not a command.** If the agent says `finish` while a required item is unmet, code runs the next rule-based follow-up instead (below). If there is none, the agent is asked once more with a note that its finish was rejected; a second `finish` is accepted.
4. **Act (code).** The call is validated and run (section 8.3), one tool action is counted against the branch, and the checklist is re-checked. A tool error ends the LLM steps.
5. **Mandatory items stay mandatory (code).** After the steps, while a required item that code can check is still unmet and no stop rule has fired, code runs deterministic follow-ups:
   - path not found: `path_search` with one more hop (up to 4);
   - a path edge with no source text: `graph_search` on that edge's source entity;
   - a comparison entity not covered: `hybrid_search` for that entity alone with the investment-style query, limit 8;
   - too few sources, or no evidence for any task entity: `hybrid_search`, limit 20;
   - no events, dates or people on a timeline task: `timeline_search`;
   - too few community summaries: `community_search`.

   Each follow-up runs at most once. Items judged by the LLM (such as "mechanism or link") have no follow-up; they are judged from the evidence, or reported as gaps.

So `finish` is only accepted when every required item is met or no further productive action exists. Hard stops (cancel, deadline, budget, tool cap, no new sources) always end the branch.

### 8.6 The decision step (`fast`, node `agent_research_step`)

The prompt is built per agent from `RESEARCH_STEP_SYSTEM` plus the agent's responsibility, preferred tools and notes (`api/agents/profiles.py`), plus a guide to the five tools and their arguments.

**Input:** the task (id, question, kind, entities, dates); the checklist, where each item shows whether code or judgement checks it, whether it is met, and whether it needs judgement; up to 12 evidence snippets (handle, date, title, first 150 characters, which tools returned it); up to 15 graph edges as one-line text; the calls already made with their arguments and result counts; remaining tool actions and decision steps; for a timeline task, a short list of events and up to 4 open date gaps; and a note if the previous finish was rejected.

**Output** (`ResearchStep`):

```json
{
  "checklist_updates": [{"id": "t2.1", "met": true, "evidence_handles": ["E3", "E7"]}],
  "action": "hybrid_search",
  "args": {"query": "Nvidia Malaysia shipments halted export rules"},
  "gap_id": null,
  "reason": "The graph shows a link but no article states an effect."
}
```

**Code then:**

- accepts an update only if the item is an LLM-judged item, `met` is true, and at least one handle exists in the evidence store;
- applies the stop and finish rules above;
- records the decision (step, origin `llm`, `fallback`, `mock` or `code`, action, arguments, reason, outcome, new sources) in the finding's `decisions` list.

If the decision call fails, code uses the default first action on the first step and stops on later steps.

### 8.7 Finalize: claims follow the evidence

Claims are built from what the branch actually retrieved, not from the task kind.

| Evidence retrieved | Claims | Built by |
|---|---|---|
| A path (`path_search`) | One `relationship` claim per edge of the first path, from the edge description and its source chunks. Edges with no source text become gaps | Code |
| Graph edges without a path (`graph_search`) | Up to 5 `relationship` claims from the highest-scoring edges | Code |
| Dated events (`timeline_search`, validated gap extraction) | One `event` claim per merged event | Code |
| Article text (`hybrid_search`, `community_search`, `graph_search` evidence) not already used for event extraction | Up to 12 `fact` or `causal` claims, each citing handles | LLM (`fast`, node `agent_research_finalize`) |
| Sources but no claims at all | The first matching sentence of up to 3 sources | Code |

The text-claim call also receives the task's LLM-judged checklist items that are still unmet and may mark them met with handles, so semantic items can be judged from the final evidence. Any agent may emit a `causal` claim; the prompt allows it only when a source explicitly states cause, effect or change.

Every claim keeps its `source_keys`, and carries `evidence_tools`: which tools returned those sources. `found_by` now names the kind of evidence (`graph` for relationships, `timeline` for events, `document` for text), not the agent that ran. Code drops any claim whose handles do not resolve to real sources.

### 8.8 What a branch returns

A `Finding`: the task ID and agent, claims (each with source keys and the tools that returned them), the checklist with `met` flags and evidence, gaps, the tool-call log, any paths, events, edges and per-year event counts, the `decisions` list (what the agent chose at each step and why), and `retrieved_keys` (every source the branch retrieved, used to measure overlap between branches). The `finding` event sent to the browser includes `decisions` and `retrieved_keys`.

If a branch throws an error, it returns an empty Finding with the gap "Research failed: `<agent>`", so the other branches continue.

---

## 9. The timeline agent

Code: the engine in `research.py` with the timeline helpers (`_timeline_gap_candidates`, `_search_timeline_gap`, `_extract_timeline_gap_events`, `_merge_duplicate_events`); tool in `api/tools/timeline.py`.

The timeline agent uses the same loop as the other agents (section 8.5). What is specific to it:

### 9.1 Steps

1. **First action (LLM).** Normally `timeline_search` over the task's entities.
2. **Entity expansion and batching (Code, inside that one action).** For each company entity, code adds other companies that share its first word (for example other "YTL ..." entities), up to 8 per name and 15 in total. The tool accepts 5 entities per call, so code searches in batches of 5 (limit 25 each, up to 50), merges events by id, and counts the whole thing as **one** tool action.
3. **Candidate gaps (Code).** After a `timeline_search` has run, code lists open gaps: more than 45 days between two consecutive events; more than 45 days between the start of the range and the first event; more than 45 days between the last event and the end of the range; or the whole range if no event was found. Gaps already tried are not offered again. At most 4 are shown to the agent. While open gaps remain, the loop does not stop just because the required items are met.
4. **Fill a gap (LLM chooses, code runs).** The agent may pick `hybrid_search`, `graph_search` or `path_search` and set `gap_id` to a candidate's id, or may finish. Code limits the search to that gap's date window (`hybrid_search` limit 12; `graph_search` 1 hop; `path_search` max 2 hops) and to the candidate's entities. This replaces the separate gap-planning LLM call that earlier versions made.
5. **Extract events (LLM `fast`, node `agent_timeline_gap_extract`).** From up to 8 of the new sources, return explicit dated events, each citing handles. The prompt forbids using the publication date as an event date and forbids turning forecasts or goals into events. These sources are marked as consumed so they are not also turned into text claims.
6. **Validate (Code).** Keep an event only if its date parses, lies inside the task's range, and cites a real handle. Its `who` list is cut to known entities. If nothing was extracted, record a gap: "No additional dated archive event found between X and Y."
7. **Merge duplicates (Code).** Events in the same year-month with word overlap (Jaccard) of at least 0.45 become one, keeping the higher-importance wording and combining sources and names.
8. **Build claims and gaps (Code).** One `event` claim per event: "`date`: `what`", with its source keys. Add "No events found for `year`" for each year in the range with no events, and "N more events not listed" if the tool had more candidates than it returned.
9. **Check the checklist (Code).** Rules: event exists, dated, has people, at least 2 articles, period covered (optional).

A gap search outside a gap window (no `gap_id`) is an ordinary search: its text sources go through the text-claim step like any other agent's.

### 9.2 What `timeline_search` does (Tool)

Reads the stored events for the matched entities, keeps those whose date range overlaps the requested range and that have at least one source from a completed, not-deleted article, scores each as `importance × ln(1 + article_count)` (times 1.5 if it involves all requested entities, times up to 1.5 for word overlap with the query), takes the top `limit` (default 25, maximum 50), then sorts them by date. It also returns the number of matching events per year.

In the timeline agent the LLM judges which gaps are worth a search and with which tool, and later which explicit events the new text contains. Everything else (batching, date windows, validation, merging) is code.

---

## 10. Stage 4: Merge

Code: `api/agents/nodes/merge.py`. No LLM.

LangGraph waits for **all** Research branches to finish. Their findings are collected into one list (findings use an "add to list" reducer, so parallel results combine safely).

1. **De-duplicate claims** by normalised text. When two claims match, their sources are combined and the more specific type wins (`fact` < `relationship` < `event` < `causal`).
2. **Strength.** A claim is `multi_source` if its sources come from at least 2 distinct articles, otherwise `single_source`. Claims with no sources are dropped. Claims are renumbered `k1`, `k2`, ...
3. **Merge checklists** by item ID; an item is met if any branch met it, and its evidence is combined.
4. **Collect gaps** from all findings.
5. **Choose Skeptic targets, at most 3, never `event` claims, never already challenged.** Priority order: claims typed `causal`; claims from causal tasks; non-causal claims with a single source; single-source relationship claims.

---

## 11. Stage 5: Skeptic

Code: `api/agents/nodes/skeptic.py`. Purpose: look for evidence against the most important claims.

**Skipped entirely if any of these hold:** `needs_skeptic` is false; there are no target claims; `gap_round >= 1`; less than 15 s left; or the request has used its last LLM call or input tokens (the shared budget).

Otherwise:

1. **Plan (LLM `fast`, node `agent_skeptic_plan`).** For up to 3 claims, write at most 2 counter-search queries each (opposite wording, other causes). It may also name one entity for a `graph_search` and one entity pair for an alternative `path_search`. It plans searches only.
2. **Search (Tool, Code).** At most 4 calls in total: `hybrid_search` per query (the task's first 3 entities, limit 6, task dates), then the optional `graph_search` (1 hop) and `path_search` (max 4 hops). Only sources **not already cited** by the claim count as new.
3. **Verdict (LLM `fast`, node `agent_skeptic_verdict`).** For each claim, the best 6 new sources (up to 2000 tokens) are shown, and the verdict is one of `contradicts`, `alternative_explanation`, `weakens`, `none_found`.
4. **Guard (Code).** A non-`none_found` verdict is replaced by `none_found` unless it cites at least one of the **new** sources.

Output: a `Challenge` per claim (verdict, note, evidence, number of searches). The wording "none found" means none in these few searches, not that none exist.

---

## 12. Stage 6: Reviewer

Code: `api/agents/nodes/reviewer.py`. The Reviewer is an **agentic coordinator**, not a retrieval-tool caller: it judges the merged findings and may delegate focused follow-up tasks to the existing Research engine.

1. **Code:** collect unmet required checklist items; mark any claim with no sources as `unsupported`.
2. **LLM (`fast`, node `agent_reviewer`):** sees the question, plan and checklists, every claim with up to 1500 characters of each cited source, its Skeptic challenges, and the unmet items. It returns `claim_flags` for claims to hedge or mark unsupported and concise notes about uncovered dimensions, conflicts, and claim-to-source mismatches.
3. **Optional follow-up proposal (LLM):** on the first review round only, it may request up to two focused archive-research follow-ups. Each proposal must target an existing task ID and describe an evidence question that could address an unmet checklist item or a source conflict. The Reviewer cannot call tools itself.
4. **Scope and budget guard (Code):** reject unknown task IDs and duplicate requests; inherit the selected task's agent, entities, and date range; add a required evidence checklist item; and dispatch the copied task through the existing Research engine. At most one follow-up round is allowed. Research retains its own 3-decision-step and 5-tool-action branch caps, and the shared request budget, deadline, and downstream reserve remain in force.
5. **Re-merge and re-review:** follow-up findings are appended, claims and checklists are merged, and the Skeptic/Reviewer stages run once more. Follow-up task IDs remain attached to their original scope so evidence can satisfy that task's checklist. Unresolved gaps or disagreements are left for the Writer to disclose; the system never picks a winner without evidence.
6. **Code:** a claim that has a `contradicts`, `alternative_explanation` or `weakens` challenge and would otherwise be `ok` becomes `hedge`. Unmet checklist texts are added to the gaps.
7. **Mass-rejection guard (Code).** If the LLM flags more than half of all claims as `unsupported`, code re-checks each flagged claim against its own source text (the same word-overlap test Verify uses). A claim whose source text matches its wording is restored to `ok`; claims with no sources, or no match, stay `unsupported`. A warning is logged. This was added after one run in which all 15 claims were rejected and the Writer had nothing to write from.

Output: `review` (notes, unmet items, flags), updated claim flags, updated gaps, and zero to two delegated follow-up tasks. If no follow-up is proposed, the flow continues directly to the Writer. Otherwise, it re-enters Research once, merges and reviews again, then continues to the Writer.

---

## 13. Stage 7: Writer

Code: `api/agents/nodes/writer.py`.

### 13.1 Prepare (Code)

1. Drop `unsupported` claims.
2. **Number the sources.** Collect source keys from claims, then from challenges. Group by article, keep at most 20 articles (the most cited first), and number them `[1]`, `[2]`, ... Drop claims that end up with no citation number.
3. Send the numbered `sources` list to the browser.
4. **Build the Writer payload:** question, assumptions, requested format, `unlinked_entities`, dates, claims (text, type, cited numbers, flag, date, strength), challenges, review (flags, unmet items, notes), timeline lines (date, event, people, citations), cleaned gaps, and sources (title, publisher, date, first 400 characters).
5. If the payload is over about 6000 estimated tokens (characters divided by 4), remove claims one at a time, non-hedged single-source claims first and oldest first.

### 13.2 Write (LLM `strong`, node `agent_writer`, streamed)

The prompt requires: use only the supplied claims and sources; answer every requested dimension; every factual sentence, bullet and table row must carry citation numbers like `[1][2]`; word hedged claims cautiously and include counter-evidence; never treat a graph link as proof of causation; name unlinked requested entities as not found in the archive; state at most 3 concise gaps; use the requested format (tables for investment comparisons, a chronology when asked); end with `<<<SUMMARY>>>` and a 1 to 2 sentence summary.

### 13.3 Post-process (Code)

- Tokens are streamed to the browser as they arrive. Text after the summary marker is held back.
- Citation numbers that do not match a numbered source are removed.
- The text is split into `answer` and `answer_summary`.
- **Fallbacks:** if the request is cancelled or out of time, or the LLM call fails, a template answer is built from the claims (`answer_mode = "fallback"`). With the mock client the mode is `"demo"`.

---

## 14. Stage 8: Verify

Code: `api/agents/nodes/verify.py`. **Report only.** It does not edit the answer.

1. **Pick sentences** from the answer that contain a number, a citation, or a known entity (headings and table headers skipped), numeric ones first, at most 25.
2. For each sentence:
   - no citation: recorded as `uncited`;
   - citation numbers that do not exist: recorded as invalid citations;
   - a known entity named in the sentence but absent from the cited sources' text: recorded as unsupported;
   - otherwise a rule check: every number must appear in the cited text and at least 2 content words must match for `supported`; one of those two for `partial`; neither for `unsupported`.
3. **Ambiguous (`partial`) sentences** go to an LLM (`fast`, node `agent_verifier`) that returns `supported`, `partial` or `unsupported` using only the cited text.
4. **Faithfulness** = (supported + 0.5 × partial) ÷ checked, or 1.0 if nothing was checked.

Output: `verification` (faithfulness, invalid citations, unsupported claims, count) is sent to the browser.

---

## 15. Stage 9: Views

Code: `api/agents/nodes/views.py`. No LLM.

- **Subgraph:** up to 40 entities. Nodes on any research path come first, then entities most mentioned in the cited chunks (ties broken by PageRank). Edges between them are included, and path edges are marked `on_path`.
- **Timeline panel:** if any Finding has events, build the list (date, precision, what, who, article count, citation numbers), the per-year counts, and the gaps.

Both are sent to the browser as events and returned in the response.

---

## 16. Stage 10: Save and the final response

- **Save (Code).** Insert the assistant message with the answer, the short summary and a metadata JSON containing the questions, route, entities, plan, claims, challenges, sources, gaps, verification and request ID. Internal `reasoning` fields are stripped. The new message ID is returned.
- **Traces.** Every node and every LLM call is written to the observability tables.
- **Response.** `QueryResponse` includes the answer, sources, plan, claims, challenges, paths, subgraph, timeline, gaps, verification, metrics (latency, node timings, LLM calls, tokens in and out, cost if known, tool calls) and agent traces. A `done` event carries the same data to the browser.

---

## 17. Worked example (illustrative)

The data is made up to show how information changes between stages. The logic matches the code.

**Question:** "How have US export controls on AI chips affected Nvidia's business in Malaysia, and what is the timeline?"

| Stage | What happens |
|---|---|
| Intent | LLM returns route `complex`, entities Nvidia, Malaysia, US export controls, `temporal` true, `causal` true. Code links all three names, finds no date range, keeps `needs_skeptic = true` |
| Planner | LLM proposes a `relation` task and a `causal` task. If it forgot the timeline, code adds `temporal`. After sorting: `t1` temporal (timeline agent), `t2` causal (document agent), `t3` relation (graph agent) |
| Research `t1` | The LLM chooses `timeline_search` first and gets events across 2023 to 2025. Code lists a gap of over 45 days; on step 2 the LLM picks `hybrid_search` for that window with its `gap_id`; a new dated event is extracted and kept. Event claims are built |
| Research `t2` | The LLM chooses `hybrid_search` first. On step 2 it marks "mechanism or link" as met with handles `E3` and `E7`, sees that the relationship to Malaysia is not explained, and chooses `graph_search` with a reason. A final call writes text claims, one typed `causal`; graph edges become relationship claims |
| Research `t3` | The LLM chooses `path_search` Nvidia to Malaysia and gets one path through a partner company. Code marks the path and evidence items as met. The partner-name item (an extra `llm` item) is judged from the evidence. Claims come from path edges |
| Merge | Duplicate claims are combined; the `causal` claim is chosen as a Skeptic target |
| Skeptic | Plans 2 counter-queries, runs them, finds a source suggesting another cause, returns `alternative_explanation` |
| Reviewer | Flags the causal claim `hedge`; notes that the pre-2024 period has little evidence |
| Writer | Numbers 9 articles, writes the answer with a timeline, wording the causal claim cautiously and citing the counter-evidence |
| Verify | Checks 14 sentences; one cites a source that does not mention a named entity, so it is reported |
| Views, Save | Graph and timeline panels built; message and metadata stored; `done` event sent |

In this example, without Reviewer follow-up, the LLM-call count by code limits is at most about 19 (Intent 1, Planner 1, three research branches with up to 3 decision calls each, up to 2 text-claim calls, 1 timeline extraction, Skeptic 2, Reviewer 1, Writer 1, Verify up to 1). One Reviewer follow-up round can add up to 2 Research branches (up to 3 decision calls and one finalize call each), a second Skeptic and Reviewer call, all subject to the shared 30-call/120k-token/150-second request limits and research reserve. A measured run of the five-part test prompt used 19 to 20 calls before this feature (see `12_TEST_RESULTS.md`, Version 3); these historical measurements do not include Reviewer follow-ups.

---

## 18. What the LLM decides and what code decides

| Decision | Who |
|---|---|
| Route (chitchat, simple, complex) and rewritten question | LLM (Intent), then code can upgrade the route |
| Entity names, flags, dates | LLM proposes; code resolves, checks with keywords and converts dates |
| Which research tasks exist | LLM (Planner) proposes; code adds required ones, sorts, caps at 4 |
| Research agent and its preferred tools | Code (all five tools are always available) |
| First search of each task | LLM (code supplies a default only if the decision call fails or in demo mode) |
| Whether a judged checklist item is met | LLM (decision step or text-claim step), with code checking the cited handles |
| Each follow-up search after the first | LLM; code overrides a premature `finish` with a rule-based follow-up |
| Which timeline gaps to search, and with which tool | LLM proposes; code supplies candidates and runs the search in the date window |
| Wording of text claims | LLM; code removes claims with invalid handles |
| Claims for graph paths and timeline events | Code |
| De-duplication, strength, Skeptic targets | Code |
| Counter-queries and verdicts | LLM; code limits calls and overrides unsupported verdicts |
| Claim flags | LLM (Reviewer), plus code rules |
| Answer text | LLM (Writer); code numbers sources and strips invalid citations |
| Verification | Mostly code rules; an LLM settles ambiguous sentences |
| Stopping and limits | Code (including the request-wide budget) |

---

## 19. Failure and fallback behaviour

| Situation | Behaviour |
|---|---|
| Intent LLM fails or returns invalid JSON | Simple route using entity hints from the question |
| Planner LLM fails | Rule-based planner |
| A Research branch throws | Empty Finding with a "Research failed" gap; other branches continue |
| A tool errors (bad arguments, unknown entity, index not ready) | Recorded as a gap; the LLM steps for that task stop, then rule-based follow-ups may still run |
| Research or Skeptic out of time | No new searches start; what exists is used |
| Research LLM budget exhausted | No more decision calls for that branch; rule-based follow-ups run and the text-claim step falls back to a rule-based claim extractor |
| Any LLM call over the request budget | Refused before it reaches the model; the node uses its normal fallback |
| A decision call fails | The default first action on step 1; the branch stops deciding on later steps |
| Skeptic skipped | No challenges; flow continues to Reviewer |
| Reviewer LLM fails | Rule-based review (mock reviewer) |
| Reviewer flags most claims unsupported | Code restores those whose source text matches the claim (section 12) |
| Writer fails or time is up | Template answer from claims, `answer_mode = "fallback"` |
| Request cancelled | Cancelled error saved as the assistant message; stream sends an `error` event |
| Unexpected error | Internal error saved; stream sends an `error` event |

---

## 20. Open design points

These are facts about the current behaviour, not decisions.

- **Graph, Document and Timeline agents share one engine and all five tools.** A graph task that finds little can now call `hybrid_search` itself, and a document task can call the graph or timeline tools, but only when the model chooses to.
- **Each task gets at most 3 LLM decision steps and 5 tool actions.** A Reviewer follow-up is a new branch for an existing task and gets the same per-branch caps; at most two such branches are dispatched in one review round. In the historical measured runs every initial branch used all 3 steps and none chose `finish` early, so later steps often added few new sources (see `12_TEST_RESULTS.md`, Version 3). Follow-up quality and added cost have not yet been evaluated.
- **LLM-judged checklist items such as "mechanism or link" were never marked met** in the measured runs, so the Reviewer still reports them as unmet.
- **Relation paths and timeline events are still built by code** from edges and events. Text claims are written by an LLM from whatever article text the branch retrieved.
- **The pre-LLM entity hints in Intent have not been measured** against running without them.
- **Reviewer follow-up is bounded to one round and two tasks.** It reuses the target task's agent, entity/date scope and research limits; remaining conflicts are reported rather than retried indefinitely. This feature is implemented after the Version 3 measurements and is not yet covered by a live evaluation.
- **Verification only reports.** It does not change the answer.
