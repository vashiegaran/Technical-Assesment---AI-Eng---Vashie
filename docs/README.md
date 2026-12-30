# Tech News GraphRAG — Build Spec (Index)

> **For the coding AI:** this folder is the complete specification. Read **every file in order**
> before writing code. Build exactly what is written. Do not add tables, services, frameworks,
> tools, or features that are not listed. If something is ambiguous, ask — do not invent.
>
> This supersedes `docs/GRAPHRAG_BUILD_SPEC.md` (older draft — ignore it).

## Reading order

> **Build scope:** start with [00_OVERVIEW.md](00_OVERVIEW.md) §6. Build **Tier 1 and Tier 2
> together**, one tested feature at a time in dependency order. `[Tier 2]` / `[T2]` labels mean
> included enhancements, not a later release. The in-process **MCP endpoint is required in Tier 1**.
> Other sections tagged **[Tier 3 — do not build]** remain design only.

| # | File | What it defines |
|---|---|---|
| 0 | [00_OVERVIEW.md](00_OVERVIEW.md) | Idea, scope, final decisions, assessment mapping, stack, architecture, out-of-scope |
| 1 | [01_DATASET.md](01_DATASET.md) | Domain (global AI chips + Malaysia), sourcing rules, `sources.csv`, demo questions |
| 2 | [02_DATA_MODEL.md](02_DATA_MODEL.md) | SQLite schema, Qdrant collections, data rules, settings |
| 3 | [03_INGESTION.md](03_INGESTION.md) | Background worker, document pipeline, entity resolution, Wikidata, graph build, communities |
| 4 | [04_RETRIEVAL.md](04_RETRIEVAL.md) | RAG tools: embeddings, entity linking, graph search, paths, hybrid, rerank, context, communities, Wikipedia |
| 5 | [05_AGENT_WORKFLOW.md](05_AGENT_WORKFLOW.md) | LangGraph agent: memory, routing, simple path, planner, research agents, review, subgraph builder, timeline, report, verifier, streaming, retries, latency, mock |
| 6 | [06_API_AND_FRONTEND.md](06_API_AND_FRONTEND.md) | REST + SSE + required MCP contracts, Next.js pages and streaming UI |
| 7 | [07_RUN_SECURITY_TESTING.md](07_RUN_SECURITY_TESTING.md) | Packaging, npm scripts, Docker, security, tests, evaluation, README, build order, definition of done |
| 8 | [08_DECISIONS.md](08_DECISIONS.md) | Architecture decision records: choice, alternatives, why, interview line |
| 9 | [09_INTERVIEW_PREP.md](09_INTERVIEW_PREP.md) | Edge cases: how the built system handles them vs how to improve; likely interview Q&A |

## Final decisions (locked)

| Topic | Decision |
|---|---|
| Domain | Technology news: **global AI chip supply chain + Malaysia's semiconductor/AI ecosystem** |
| Storage | SQLite (source of truth) |
| Graph | NetworkX in memory, rebuilt from SQLite |
| Communities | Leiden (`leidenalg`); summaries and benchmark planned |
| Vectors | Qdrant local mode (dense + BM25 sparse, RRF) |
| Embeddings | fastembed local: `BAAI/bge-small-en-v1.5` + `Qdrant/bm25` |
| Reranker | fastembed local cross-encoder `Xenova/ms-marco-MiniLM-L-6-v2` |
| Agent | LangGraph, adaptive routing (chitchat / simple / complex), multi-agent for complex |
| Web search | **NO** — not built |
| External knowledge | Wikidata enrichment during ingestion; chat retrieval stays in the local archive |
| LangGraph checkpointer | **NO** — chat memory lives in `messages` table |
| Chat memory | Per-message `summary` column, last 10 turns, query rewrite |
| Background jobs | DB-as-queue (`articles.status`) + one in-process worker thread; no Inngest/Redis/Celery |
| Timeline [T2] | **Ingestion-time event store** (events extracted in the same LLM call, merged across outlets); no topics, no topic summaries |
| Streaming | **YES, required** — SSE progress events + answer tokens |
| MCP | **Required Tier 1** `/mcp` Streamable HTTP endpoint inside FastAPI, wrapping shared read-only retrieval functions |
| LLM providers | mock / openai / anthropic / gemini; **mock works with no keys** |
| Frontend | Next.js + Tailwind + `react-force-graph-2d` |
| Run | Docker/Windows launchers start API + web; root-level npm assessment entry points remain planned |

## Implemented chat workflow

`POST /api/query` and `POST /api/query/stream` are implemented. Focused questions take a short path:
intent/rewrite → graph-aware and hybrid retrieval → local rerank/MMR context selection → grounded summary →
streamed answer → citation verification. Complex questions use a LangGraph workflow: Planner → parallel graph,
document, and (when temporal) event-store research → merge → Skeptic counter-search → Reviewer checklist and
one bounded gap round → Writer → citation verification → answer graph/timeline views. Conversation summaries
and messages are stored in the existing SQLite tables. The mock provider works end-to-end without an LLM key.

The retrieval tools are local read-only functions: `hybrid_search`, `graph_search`, `path_search`,
`community_search`, and `timeline_search`. The local cross-encoder and MMR embeddings may download their
model files on first use to `FASTEMBED_CACHE_PATH`; no web/Wikipedia query tool is used for answers.

## Glossary

| Term | Meaning in this project |
|---|---|
| Article | One uploaded/seeded document |
| Chunk | ~300-token piece of an article; the unit of search and evidence |
| Entity | Named thing (company, person, product, policy…) = graph **node** |
| Relationship | Fact linking two entities, with confidence and evidence chunk = graph **edge** |
| Event [T2] | A dated happening ("2025-04: US requires licences for H20 exports") with participants and all chunks that reported it; graph = who is connected, events = what happened when |
| Community | Group of densely connected entities found by Leiden; has title + summary |
| Dense embedding | Vector capturing meaning (`bge-small`, 384 dims) |
| Sparse / BM25 | Keyword-weight vector; exact term matching |
| Hybrid search | Dense + BM25 searched together, fused |
| RRF | Reciprocal Rank Fusion: `score = Σ 1/(k + rank)`, k = 60; merges ranked lists |
| Reranker / cross-encoder | Model reading question + chunk together to score relevance precisely |
| MMR | Maximal Marginal Relevance: pick results that are relevant **and** different from those already picked (λ = 0.7) |
| Small-to-big | Search small chunks; when one is selected, add its neighbouring chunks for context |
| Breadth (narrow/broad) | Broad = answer spread across many documents; handled by slicing by time or aspect |
| Graph skeleton | An entity's top relationships by weight — a summary of all articles about it |
| Evidence density | Chunk counts per year for an entity; guides time slicing |
| PageRank | Node importance: important if important nodes link to it (damping 0.85) |
| Modularity | Score of how well a graph is split into communities |
| Leiden / Louvain | Community detection algorithms maximizing modularity; Leiden guarantees connected communities |
| NMI | Normalized Mutual Information: agreement between two clusterings (0–1) |
| Entity resolution | Deciding two mentions are the same entity (normalize, Wikidata QID, aliases) |
| Wikidata QID | Global entity id, e.g. Nvidia = `Q182477` |
| Local vs global GraphRAG | Local: entity/path-centric retrieval; global: community-summary retrieval |
| ReAct | Agent loop: reason → choose tool → observe → repeat |
| `Send` (LangGraph) | Fan-out: run a node once per item in parallel |
| Reducer | Rule for merging parallel state writes (e.g. append lists) |
| SSE | Server-Sent Events: one-way HTTP stream server → browser |
| Checkpointer | LangGraph persistence of mid-run state (NOT used here) |
| Background worker vs durable workflow | Worker runs whole jobs; workflow engine checkpoints per step (see `08_DECISIONS.md`) |
