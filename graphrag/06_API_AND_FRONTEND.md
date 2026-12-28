# 06 — API and Frontend

> **Status:** This document contains both implemented and planned behavior. The
> chat routes, retrieval, answer citations, and conversation endpoints are
> implemented according to [`10_MULTI_AGENT_SPEC.md`](10_MULTI_AGENT_SPEC.md).
> Settings management and the document replace endpoint remain unimplemented;
> the planned rows below must not be treated as available unless marked implemented.

## 1. API conventions

- FastAPI, base path `/api`, JSON everywhere except upload (multipart) and streaming (SSE).
- OpenAPI docs at `http://localhost:8000/docs`, with every endpoint having typed Pydantic
  request/response models and examples.
- Error shape for every non-2xx:
  ```json
  {"error": {"code": "DUPLICATE_DOCUMENT", "message": "This document already exists", "details": {"existing_id": "…"}}}
  ```
- CORS: allow only `http://localhost:3000` (and the docker web origin). The frontend calls the API
  **directly** at `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`). It does not use
  Next.js rewrites, because dev proxies can buffer SSE.
- Pagination: `?limit=&offset=` (defaults 50/0) on list endpoints.
- Validation errors → 422 with the standard error shape (custom exception handler).

## 2. Endpoints

### 2.1 Documents

The table below is the planned document API, except for file upload and document
listing. Replace, retry, delete and document detail endpoints are not implemented.

| Method | Path | Request | Response | Errors |
|---|---|---|---|---|
| POST | `/api/documents` | multipart `file` (+ optional `title`, `url`, `publisher`, `published_at`) | **202** `{id, status: "pending"}` | 413 too large, 415 bad type, 409 duplicate (when detectable) |
| GET | `/api/documents` | `?status=&limit=&offset=` | `{items: [{id, title, publisher, published_at, media_type, status, error, chunk_count, entity_count, created_at}], total}` | |
| GET | `/api/documents/{id}` | | `{…list fields, url, author, summary, chunks: [{id, position, token_count, text}], entities: [{id, name, type}]}` | 404 |
| PUT | `/api/documents/{id}` | multipart `file` | **202** `{id, status: "pending"}` | 404, 409 (processing in progress), 413, 415 |
| POST | `/api/documents/{id}/retry` | | **202** `{id, status: "pending"}` | 404, 409 (not failed) |
| DELETE | `/api/documents/{id}` | | **204** | 404, 409 (processing in progress) |

A duplicate found during processing marks the article `failed` with
`error = "Duplicate of <existing_id>"`, and the Documents page shows it.

### 2.2 Query

**Implemented:** both query endpoints and retrieval are available. The detailed,
authoritative agent and tool contracts are in `10_MULTI_AGENT_SPEC.md`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/query/stream` | **Main chat endpoint**, SSE (`05` §15) |
| POST | `/api/query` | Same pipeline, non-streaming JSON (eval, scripts, API users) |

Request:
```json
{"question": "What is AMD and how has it shaped AI in Malaysia over the past 5 years?",
 "conversation_id": "optional-uuid",
 "mode": "agentic"}
```
`mode` is currently only `agentic`. Question length is 1–1000 characters.

**Response contract** (`/api/query` body and the SSE `done` event data):
```json
{
  "conversation_id": "…",
  "message_id": "…",
  "question": "…",
  "standalone_question": "…",
  "assumptions": ["'doing good' measured by revenue, market position, setbacks"],
  "route": "complex",
  "simple_kind": null,
  "escalated": false,
  "answer": "**Summary** — … [1][3]",
  "sources": [{"n": 1, "type": "archive", "title": "…", "url": "…", "publisher": "…",
               "published_at": "…", "snippet": "…", "scores": {"rerank": 4.1, "rrf": 0.03}}],
  "plan": [{"id": "t1", "question": "…", "kind": "entity_profile", "checklist": [...]}],
  "plan_reused": false,
  "paths": [{"nodes": [{"id": "…", "name": "…"}], "edges": [{"source_name": "…", "target_name": "…", "types": ["RESTRICTS"], "confidence": 0.9}], "score": 0.4}],
  "subgraph": {"nodes": [...], "edges": [...]},
  "timeline": {"date_from": "…", "date_to": "…", "events": [...], "conflicts": [...], "gaps": [...]},
  "gaps": ["…"],
  "verification": {"faithfulness": 0.92, "unsupported_claims": [], "retried": false},
  "metrics": {"latency_ms": 18450, "llm_calls": 14, "tokens_in": 21000, "tokens_out": 2600,
              "cost_usd": 0.0123, "tool_calls": 11, "gap_rounds": 1}
}
```
Never includes `reasoning`, full chunk text (snippets only) or API keys.

### 2.3 Graph

| Method | Path | Request | Response |
|---|---|---|---|
| GET | `/api/graph` | `?community=&entity=&depth=1..3&min_confidence=0..1&limit=300` | `{nodes: [{id, name, type, pagerank, community_id, wikidata_id}], links: [{source, target, types, weight, confidence}], communities: [{id, title, size}], algorithm}`. Default: top `limit` nodes by PageRank. With `entity`: that entity's neighbourhood to `depth` |
| GET | `/api/graph/entities/{id}` | | `{entity: EntityRef + aliases + image_url, neighbors: [{entity, edge}], chunks: [{id, article_title, snippet}], wikidata_url}` |
| GET | `/api/graph/path` | `?from=<name or id>&to=<name or id>&max_hops=4` | `PathSearchResult` (`04` §6.2) with snippets |
| GET | `/api/graph/communities` | | `[{id, title, summary, size, top_entities: [...]}]` |
| GET | `/api/timeline` **[T2]** | `?entity=<name or id>&from=&to=&limit=25` | `timeline_search` result (`04` §17): events, counts_by_year, conflicts |
| GET | `/api/graph/export` | | `data/graph.json` download |

### 2.4 Conversations

| Method | Path | Response |
|---|---|---|
| GET | `/api/conversations` | `{items: [{id, title, created_at, last_message_at, message_count, last_summary}], total}` |
| GET | `/api/conversations/{id}` | `{id, title, messages: [{id, role, content, summary, metadata, created_at}]}` (metadata without reasoning) |
| DELETE | `/api/conversations/{id}` | 204 |

### 2.5 Settings

| Method | Path | Notes |
|---|---|---|
| GET | `/api/settings` | `{values: {llm_provider, llm_model, llm_model_fast, top_k, graph_hops, use_wikidata, use_reranker}, available_providers: {mock: true, openai: bool, anthropic: bool, gemini: bool}, defaults: {...}}`. Never returns keys |
| PUT | `/api/settings` | Partial update of known keys only. Validated (`02` §3). Provider without a key → 400 `PROVIDER_UNAVAILABLE` |

### 2.6 Health

`GET /api/health` → `{status, provider, models: {dense, sparse, reranker, loaded: bool}, counts:
{articles, chunks, entities, relationships, communities}, queue: {pending, processing, failed},
community_algorithm, index_meta_ok}`.

### 2.7 Required: MCP endpoint (same process)
> **[Tier 1 — required]** Build alongside the retrieval/API layer in the combined Tier 1 + Tier 2 scope.

Mount an MCP server at `/mcp` inside FastAPI using the official Python `mcp` SDK's FastMCP
and Streamable HTTP transport. Expose read-only tools wrapping the **same** functions as the agent:
`graph_search`, `path_search`, `hybrid_search`, `community_search`, `wikipedia_lookup`,
and `timeline_search`. Each returns the bounded `ToolResult` (`04` §15).

- The LangGraph agent continues to call the functions directly; it does not make HTTP requests
  to its own MCP endpoint. MCP lets external clients use those same retrieval capabilities.
- Reuse the existing SQLite access layer, graph cache, models, and shared Qdrant client/lock.
  Never create a separate process or open a second Qdrant client for MCP.
- Manage the MCP transport lifespan within FastAPI startup/shutdown. Verify clients can connect
  at the documented `/mcp` URL without an accidental nested mount path.
- Apply the same validated arguments, result caps, source labels, and secret/reasoning exclusions
  as direct tool calls. No upload, delete, settings mutation, arbitrary SQL, or arbitrary URL tools.
  Wikipedia lookup may populate its documented cache; read-only refers to exposed capabilities.
- Keep the no-auth assessment endpoint local/private; preserve SDK host/origin protections.
  Public unauthenticated exposure is not part of this scope.
- Tests cover MCP initialization, tool discovery, a successful tool call with fixture evidence,
  invalid arguments, bounded results, and parity with the direct function. External HTTP is mocked.
- Document client connection details and tool schemas separately from REST OpenAPI (`/docs`).

### 2.8 Metrics **[Tier 2]**
`GET /api/metrics?since=<ISO date>` → aggregates computed from assistant `messages.metadata`
(no new table):
```json
{
  "answers": 42,
  "by_route": {"chitchat": 3, "simple": 27, "complex": 12},
  "escalation_rate": 0.07,
  "latency_ms": {"simple": {"avg": 5200, "p95": 7900}, "complex": {"avg": 18400, "p95": 27100}},
  "cost_usd": {"total": 0.86, "avg_simple": 0.009, "avg_complex": 0.047},
  "tokens": {"in": 812000, "out": 96000},
  "llm_calls": {"total": 410, "avg_per_answer": 9.8},
  "faithfulness": {"avg": 0.91, "below_0_8": 3},
  "errors": {"timeout_partial": 1, "cancelled": 0, "other": 0},
  "slowest_nodes": [{"node": "research", "avg_ms": 8100}, {"node": "report", "avg_ms": 5200}]
}
```
Retry/failure counts per model come from `data/logs/llm_calls.jsonl` (`05` §17.1) and are included
as `llm_errors: {retried, failed, validation_repaired}` when the log exists.

## 3. Frontend (Next.js App Router + TypeScript + Tailwind)

### 3.1 Structure
```
web/
├─ app/
│  ├─ layout.tsx            # sidebar nav: Chat · Graph · Documents · History · Settings
│  ├─ page.tsx              # Chat
│  ├─ graph/page.tsx
│  ├─ documents/page.tsx
│  ├─ history/page.tsx
│  └─ settings/page.tsx
├─ components/
│  ├─ chat/ (MessageList, Composer, AnswerView, ProgressPanel, PlanView, SourcesPanel, TimelineView, Badges)
│  ├─ graph/ (ForceGraph, NodeDrawer, Legend, Filters, MiniGraph)
│  └─ ui/ (Button, Card, Badge, Spinner, EmptyState)
└─ lib/
   ├─ api.ts                # typed fetch helpers, error shape handling
   ├─ sse.ts                # POST + ReadableStream SSE parser (EventSource can't POST)
   └─ types.ts              # mirrors API contracts
```
`react-force-graph-2d` must be loaded with `next/dynamic` and `ssr: false`.

### 3.2 Chat page (`/`)
- **Composer:** textarea, send on Enter (Shift+Enter for a newline), disabled while streaming,
  **Stop** button (aborts the fetch, which makes the server cancel).
- **Interpreted as:** shown when the standalone question differs from the original (from `meta`),
  plus the `assumptions` list in small text so the user can rephrase if the interpretation is wrong.
- **Badges:** route (`simple` / `complex` / `escalated`), faithfulness (colour by threshold),
  latency, `[Mock]` when the provider is mock.
- **Progress panel** (collapsible, live from `progress` events): a step list (Rewrite → Classify →
  Plan → Research t1/t2/t3 → Review → Subgraph → Timeline → Report → Verify) with spinner / check /
  skipped / retry icons and timings. Research rows show checklist ticks from `finding` events.
- **Plan view:** tasks with kind and checklist status.
- **Answer:** markdown rendering (no raw HTML), tokens appended live. `answer_reset` clears it.
  `answer_replace` swaps the text with a small "revised after verification" note. Citations `[n]`
  are clickable and highlight the source card.
- **Sources panel:** cards (n, title, publisher, date, type badge "Archive" / "Wikipedia" /
  "Community", snippet, rerank score). Expand to show the snippet. Link opens `url` in a new tab
  (`rel="noopener noreferrer"`).
- **Mini graph:** the answer subgraph or path (path edges highlighted, external nodes dashed).
- **Timeline view:** table of events, a conflicts box, a gaps box.
- **Error:** message + **Retry** button (resends the same question in the same conversation).
- Conversation id is kept in the URL (`/?c=<id>`) so a refresh reloads the history.

### 3.3 Graph page (`/graph`)
- Force-directed graph from `GET /api/graph`. Node colour = community, node size = PageRank, edge
  label = relation type (shown on hover), edge width = weight.
- Legend: communities (title, size), click one to filter.
- Filters: community, min confidence slider, entity search box (focus + depth 1–3), node limit.
- Click a node → drawer with description, type, Wikidata link, image, neighbours, source chunks,
  **[T2] the entity's event timeline** (from `/api/timeline?entity=`),
  and an "Ask about this" button that pre-fills the chat with "What is {name}?".
- A footer shows the algorithm (Leiden or Louvain) and node/edge counts.

### 3.4 Documents page (`/documents`)
- The current page accepts file uploads. The remaining items in this section
  describe planned behavior.
- Drag-and-drop or picker upload (multiple files sent one per request). Client-side checks for
  type and size, mirroring the server.
- Table: title, publisher, date, type, status badge (pending / processing / completed / failed),
  chunks, entities, actions (replace, retry if failed, delete with confirm).
- Polls `GET /api/documents` every 2 s while any item is pending or processing.
- Row expands to show the summary, entities and the error message.

### 3.5 History page (`/history`)
- List of conversations (title, last summary, date, message count) → open in the chat page.
  Delete with confirm.

### 3.6 Settings page (`/settings`)
- Provider select (providers without a key are disabled with "API key not set"), strong model,
  fast model, top_k, graph_hops, use_wikidata, use_reranker toggles. Save → PUT with success/error
  toast.
- Read-only info from `/api/health`: models loaded, counts, queue, community algorithm.
- **[Tier 2] Metrics panel** from `/api/metrics`: answers by route, avg/p95 latency, avg cost per
  route, avg faithfulness, escalation rate, slowest nodes, LLM error counts.

### 3.7 Frontend rules
- Never use `dangerouslySetInnerHTML`. The markdown renderer must have raw HTML disabled.
- All API types live in `lib/types.ts`.
- Loading, empty and error states on every page.
- No auth, no design system beyond Tailwind.
