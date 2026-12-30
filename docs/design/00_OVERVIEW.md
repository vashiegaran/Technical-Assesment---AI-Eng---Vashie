# 00 — Overview: Idea, Scope, Stack, Architecture

> **Implementation status:** The core ingestion, local retrieval, multi-agent chat, conversation history, SSE
> progress, citations, and graph/timeline answer views are implemented. For the current chat contract and
> remaining exclusions, use [`10_MULTI_AGENT_SPEC.md`](10_MULTI_AGENT_SPEC.md); it supersedes older chat
> descriptions in `04`–`06` until those pages are fully reconciled. This file began as a build specification.
> MCP (`/mcp`) and `/api/metrics` were dropped because the assessment brief does not ask for them;
> structural graph embeddings and the seed dataset are not built;
> see the status table in the [documentation index](../README.md#implementation-status).

## 1. The idea

A **chat assistant for technology news** that answers questions using a **knowledge graph** built
from news articles and reports — not just text similarity. Focus: the **global AI chip supply
chain and Malaysia's semiconductor / AI ecosystem**.

```
INGEST   article → chunks → embeddings → entities + relationships (+ [T2] dated events) → graph → communities
ANSWER   question → (memory) rewrite → route
           simple  → one-shot GraphRAG retrieval → summarize → answer → verify
           complex → planner → parallel research agents → review → subgraph → timeline → report → verify
         → streamed to UI with sources, path/subgraph, timeline, metrics
```

Why a graph: questions like *"How do US export controls affect data centres in Johor?"* need
**multi-hop** reasoning (Export Controls → Nvidia → YTL/Johor data centres). Vector search alone
returns similar paragraphs but cannot connect facts across documents.

### What this is NOT
- Not an Atlas clone (no publishing, canvas, books, tags, voices, RSS, topic pipelines or topic summaries).
- Not a web-search chatbot. Chat answers use the local ingested corpus. Wikidata is used only during
  ingestion enrichment; there is no Wikipedia/web query tool in the v1 chat workflow.

---

## 2. Assessment mapping (brief → where it is built)

| Brief requirement | Implemented in |
|---|---|
| 20–30 documents (PDF/text/HTML) | `01_DATASET.md` |
| Text cleaning, metadata extraction, chunking, embeddings, dedup | `03_INGESTION.md` §4 |
| Knowledge graph with nodes, edges, weights/confidence | `02_DATA_MODEL.md`, `03_INGESTION.md` §4.9–§7 |
| Community detection / clusters | `03_INGESTION.md` §8 |
| Agent: understand intent | `10` Agent 0 (Intent & Rewrite) |
| Agent: search knowledge graph | `10` tools `graph_search`, `path_search`, `community_search` |
| Agent: retrieve relevant chunks | `10` `hybrid_search` (dense + sparse + local rerank/MMR) |
| Agent: multi-hop reasoning | `10` `path_search` + per-hop evidence check |
| Agent: private internal analysis | Structured agent outputs; never expose hidden reasoning |
| Agent: grounded final answer | `10` Writer + citation verifier |
| Pipeline step 1: intent classifier | `10` Agent 0 |
| Pipeline step 2: graph-aware retrieval | `10` retrieval tools |
| Pipeline step 3: context selection | `10` local reranker + MMR + evidence budget |
| Pipeline step 4: RAG summarization | `10` simple summarizer / researcher finalization |
| Pipeline step 5: final synthesis | `10` Writer |
| Optional: tool calling | Research agent tools (`05` §8) |
| Optional: multi-agent | `10` Planner, parallel Graph/Document/Timeline researchers, Skeptic, Reviewer, Writer |
| Optional: memory | Conversation `messages.summary` + intent rewrite in `10` |
| Query engine: direct QA (node similarity → graph walk → context → synthesis) | simple path |
| Query engine: multi-hop | `path_search` |
| Graph visualization: force-directed, communities, edges | `06` `/graph` page |
| Streamlit UI (optional) | Replaced by Next.js (`06`) |
| API layer | `06` |
| Docker setup | `07` |
| README with 9 sections | `07` §11 |
| Functional validation (npm install / npm run dev / mock) | `07` §1 |
| Bonus: memory, multi-agent, hybrid search, graph UI, PageRank/communities, eval metrics | Implemented |
| Bonus: graph embeddings | Not implemented. Entity text embeddings (`name (type): description`) support entity linking; there are no structural embeddings such as Node2Vec |

### Scoring weights
| Weight | Category | Main files |
|---|---|---|
| 25% | Architecture & graph design | 00, 02, 03, 08 |
| 25% | Agent workflow quality | 05 |
| 20% | GraphRAG retrieval & reasoning | 04 |
| 15% | Code quality & documentation | 07 |
| 15% | API implementation | 06 |

### Functional validation (evaluator does exactly this)
1. `git clone` 2. `npm install` 3. `npm run dev` 4. enter prompt → **mock** AI response, view
visualization, upload files, see history, use settings. **Must work with zero API keys.**

---

## 3. Stack (final)

| Concern | Choice | Version guidance |
|---|---|---|
| Backend language | Python **3.12** (3.11 allowed) | Compiled wheels lag on newer Python |
| API | FastAPI + Pydantic v2 + Uvicorn (single process) | |
| Storage | SQLite (`data/app.db`, WAL) | stdlib `sqlite3` |
| Graph | NetworkX | ≥ 3.2 |
| Communities | `leidenalg` + `python-igraph`; fallback NetworkX Louvain | |
| Vector DB | `qdrant-client` **local mode** (`QdrantClient(path="data/qdrant")`) | ≥ 1.10 (Query API, IDF modifier) |
| Embeddings | `fastembed`: dense `BAAI/bge-small-en-v1.5` (384d), sparse `Qdrant/bm25` | |
| Reranker | `fastembed` `TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2")` | |
| Agent | `langgraph` (no checkpointer) | |
| LLM SDKs | `openai`, `anthropic`, `google-genai` behind one wrapper; `tenacity` for retries | |
| Token counting | `tiktoken` (`cl100k_base`) | |
| HTML extraction | `trafilatura` | |
| PDF extraction | `pypdf` | |
| Dates | `dateparser` | |
| HTTP | `httpx` | Wikidata/Wikipedia |
| Eval | `scikit-learn` (NMI) | |
| Frontend | Next.js (App Router) + TypeScript + Tailwind + `react-force-graph-2d` | Node 20+ |
| Orchestration of dev | root `package.json` (`npm run dev` runs `scripts/dev.mjs`, which starts the API and web) | |
| Container | `compose.yaml` (api + web) | |

### What answers what
| Question | Component |
|---|---|
| What do we know permanently? | SQLite |
| How are things connected? | NetworkX |
| Which text matches the question? | Qdrant (dense + BM25) → reranker |
| Which real-world entity is this? | Wikidata (cached) |
| Background facts not in corpus? | Wikipedia summary (cached, labelled external) |
| Which steps, in what order? | LangGraph agent |
| Who writes the text? | LLM wrapper (or Mock) |
| How does the UI get live progress? | SSE stream |

**Key principle:** embeddings and reranking are **local**, so retrieval is always real. Only text
generation is mocked when no key exists. The evaluator sees real sources, paths, and scores.

---

## 4. Architecture

```mermaid
flowchart LR
  subgraph Web[Next.js :3000]
    UI[Chat · Graph · Documents · History · Settings]
  end
  subgraph API[FastAPI :8000 — single process]
    R[Routers REST + SSE]
    W[Ingestion worker thread]
    ING[Ingestion pipeline]
    AG[LangGraph agent]
    RT[Retrieval tools]
    LLM[LLM wrapper / Mock]
    EMB[fastembed models: dense · bm25 · reranker]
  end
  DB[(SQLite app.db)]
  QD[(Qdrant local)]
  NX[NetworkX graph cache]
  WD[Wikidata / Wikipedia APIs]

  UI -- fetch + SSE --> R
  R -- enqueue: status=pending --> DB
  W -- poll pending --> DB
  W --> ING
  ING --> EMB
  ING --> LLM
  ING --> DB
  ING --> QD
  ING --> WD
  R --> AG
  AG --> RT
  AG --> LLM
  RT --> EMB
  RT --> QD
  RT --> NX
  RT --> DB
  RT --> WD
  DB -- rebuild --> NX
```

---

## 5. Out of scope (do NOT build)

- Web search (any provider), calculator, other external tools
- MCP server or endpoint (dropped: the assessment brief does not mention MCP)
- LLM summarization inside retrieval tools (only extractive; LLM compression lives in the agent)
- LangGraph checkpointer (Redis/SQLite/Postgres savers)
- Inngest, Celery, RQ, Redis, any queue server
- Postgres, MySQL, Neo4j, Chroma, LlamaIndex, LangChain retrievers
- Article versioning, ingestion-job tables, embedding-tracking tables, DB triggers
- Auth/users/login
- Multiple embedding models, model revision/config hashing
- Hierarchical Leiden; topic tables; topic / rolling summaries
- Near-duplicate detection (only exact hash dedup)
- Streamlit
- Atlas features: Canvas, Books, Voices, Tags, Reactions, RSS, CMS sync, S3/B2, usage table
- Rolling conversation summary (mention in README as production improvement only)
- Everything marked **Tier 3** in §6

---

## 6. Build tiers (READ FIRST — this decides what gets built)

**Build Tier 1 and Tier 2 together**, one tested feature at a time, in dependency order.
The tier labels distinguish core requirements from enhancements; they are not separate releases.

1. Include each Tier 2 feature when building its owning Tier 1 component: ingestion includes
  events and Wikidata linking; graph rebuild includes summaries and claim edges; retrieval
  includes MMR, community and timeline search; research includes checklists and review.
2. **MCP is dropped.** The assessment brief does not ask for it, so no `/mcp` endpoint is built.
  The tools are called directly by the agents.
3. Follow the combined build order and satisfy **both** acceptance checklists in `07` §12–§13.
  Explain each implementation step with references to these docs, then implement and test it
  before moving on. Do not build a separate fixed-step Tier 1 research implementation first.
4. **Tier 3 is NOT built.** It stays in the docs and README as deliberately deferred design.
  `[Tier 2]` / `[T2]` means included in this build; `[Tier 3 — do not build]` remains excluded.
  Untagged sections are Tier 1. Mock/offline fallbacks remain required regardless of tier.

### Tier 1 — must build (covers 100% of the brief)
| Area | Scope |
|---|---|
| Ingestion | Extract, clean, quality gate, hash dedup, chunk, embed, Qdrant, DB-as-queue worker, delete/replace/retry |
| Graph | LLM entity + relationship extraction, name normalization + aliases, NetworkX, PageRank, Leiden (Louvain fallback); build with Tier 2 summaries and linking below, retaining top-entity mock titles |
| Retrieval | `link_entities`, `hybrid_search`, `graph_search`, `path_search`, RRF merge, cross-encoder rerank, context selection (pin path evidence, ≤ 3 per article, budget, best-first/last ordering), hard result bounds |
| Agent | Rewrite with memory (summaries; statements → questions + assumptions), classify (route, simple_kind, temporal, format), simple path + escalation, planner (1–4 tasks; explicit/relative date ranges in code), parallel research with the Tier 2 checklist/ReAct and review loop below, subgraph builder, report (streamed, citations, assumptions line, claim rule in prompt, 20-source cap), verifier **basic** (one batched LLM call, ≤ 25 claims, faithfulness badge + unsupported list, no auto-rewrite) |
| Ops | Streaming SSE (progress + tokens), LLM wrapper (mock/OpenAI/Anthropic/Gemini, tenacity retries, usage/cost), deadlines, task/tool-call budgets, hidden reasoning |
| App | REST API, 5 pages incl. force-directed graph, Docker, npm scripts, tests, README, small eval (`vector_only` vs `graphrag` vs `agentic`) |

### Tier 2 — committed, built alongside Tier 1
| Feature | Where | Why |
|---|---|---|
| Community summaries (LLM) + `community_search` + `global` route | `03` §8 step 4–5, `04` §10 | "Main themes" questions; global GraphRAG |
| MMR in context selection | `04` §9.3 | ~10 lines; removes repeated stories |
| Checklist + review loop (research becomes a ReAct loop with `ResearchStep`, rule-first checklist, gap re-dispatch ≤ 2 rounds) | `05` §7.1, §8.2–§8.3, §9 | Makes research genuinely agentic |
| Ingestion-time timeline: event extraction in the same per-chunk LLM call, event merge across outlets, `events`/`event_entities`/`event_sources` tables, `timeline_search` tool, timeline node assembles from the store (conflicts precomputed, gaps **reported**) | `03` §4.9, §4.11, `02`, `04` §17, `05` §11 | Complete what-happened-when coverage (not limited to top-30 chunks); strong temporal demo; scales to millions of events |
| Wikidata linking (cached) + `wikipedia_lookup` tool (shares the same cache) | `03` §5, `04` §11 | Better entity dedup; labelled background facts |
| Wikidata claim edges (whitelisted properties, from the same cached response) | `03` §5.1 | Fills background links news never states (e.g. subsidiary) so multi-hop paths connect |
| Louvain vs Leiden benchmark | `03` §8.4 | Cheap, measured README table |
| Observability: JSONL call log (built); `GET /api/metrics` and metrics panel (dropped) | `05` §17.1 | Per-call tokens/latency/cost/errors |

### Tier 3 — deferred (do NOT build; document in README as design/roadmap)
| Feature | Where | Reason deferred |
|---|---|---|
| Density-aware slicing for broad questions (`graph_skeleton`, `evidence_density`) | `05` §7.4, `04` §14 | Planner LLM can slice by year directly at this dataset size |
| Plan reuse for follow-ups | `05` §4.3 | Nice-to-have; rewrite already handles follow-ups |
| Vague-time archive span, `vague_measure`, `is_claim` machinery | `05` §7.5 | Covered by prompt rules (state assumptions, evaluate claims) |
| Tool paging (`cursor`), extractive compression in tools, `compress_evidence` | `04` §15 layers 3–4, `05` §8.5 | 30 docs never hit these limits |
| Small-to-big neighbour expansion | `04` §9.2 step 6 | Marginal at this scale |
| Per-request tool cache, request LLM-call/token caps | `05` §8.2, §16 | Over-optimization for 30 docs |
| Verifier rule pass + parallel batches + auto-rewrite (`answer_replace`), node `RetryPolicy` with `answer_reset` | `05` §13.5, §15.2, §16 | Basic verifier is enough; LLM-call retries cover failures |
| Timeline gap re-research loop | `05` §11 | Gaps are reported instead |
| `edge_evidence` tool, multi-entity `shared_neighbors` | (design only) | Not required by the brief |
| LangSmith / Langfuse / OpenTelemetry tracing | `05` §17.1 | External service or container; JSONL + metrics are enough here |
| Budget sweep, recall@k sweep, semantic-chunking experiment | `07` §10.6–§10.8 | One eval table is enough |

**Interview line:** "I designed for scale — slicing, paging, compression, cost caps — but built
only what 30 documents need, and documented the rest with trade-offs."
