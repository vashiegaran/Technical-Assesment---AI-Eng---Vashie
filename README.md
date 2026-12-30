# Tech News GraphRAG

An agentic GraphRAG assistant for technology-investment news: AI infrastructure, data centres and semiconductors in Malaysia, and the global companies investing there. It ingests documents into a knowledge graph and a hybrid vector index, then answers questions with a multi-agent workflow that cites its sources and checks its own citations.

- **Ingest:** upload PDF, TXT, HTML, DOCX or XLSX. Text is cleaned, deduplicated, chunked and embedded; entities, weighted relationships and dated events are extracted into a graph.
- **Ask:** simple questions take a short retrieval path. Complex questions are planned, researched in parallel by graph, document and timeline agents, challenged by a Skeptic and a Reviewer, written with citations and verified.
- **Inspect:** force-directed graph with communities, event timeline, source citations, conversation history and per-answer evaluation scores.
- **Understand:** the **How it works** page in the dashboard walks through the ingestion and chatbot flows step by step, with clickable diagrams.
- **Runs with no API key.** Retrieval, graph and views are real; only text generation is mocked.

```sh
git clone <repository-url>
cd <repository-folder>
npm install
npm run dev
```

Open http://localhost:3000. Requirements: Node.js 20+ and Python 3.11+. The first start downloads local embedding models; wait until `http://localhost:8000/api/health` reports `ingestion.ready: true`. See [Setup](#7-setup-and-run).

## Contents

1. [System architecture](#1-system-architecture)
2. [Domain and dataset](#2-domain-and-dataset)
3. [Knowledge graph structure](#3-knowledge-graph-structure)
4. [RAG and GraphRAG design](#4-rag-and-graphrag-design)
5. [Agent workflow](#5-agent-workflow)
6. [API endpoints](#6-api-endpoints)
7. [Setup and run](#7-setup-and-run)
8. [Sample queries and responses](#8-sample-queries-and-responses)
9. [Challenges and learnings](#9-challenges-and-learnings)
10. [Status and limitations](#10-status-and-limitations)

Detailed documentation is in [docs/](docs/README.md).

## 1. System architecture

```mermaid
flowchart LR
  subgraph Web["Next.js dashboard :3000"]
    UI["Chat, Graph, Timeline, Documents, History, Evaluation, Settings"]
  end
  subgraph API["FastAPI :8000 (single process)"]
    R["REST and SSE routes"]
    W["Ingestion worker"]
    E["Wikidata worker"]
    A["LangGraph agent"]
    T["Retrieval tools"]
    L["LLM wrapper (OpenAI, Anthropic, Gemini, mock)"]
    M["fastembed: dense, BM25, reranker"]
  end
  DB[("SQLite: source of truth")]
  Q[("Qdrant, local mode")]
  G["NetworkX graph: PageRank, Leiden"]
  UI -- "fetch and SSE" --> R
  R -- "enqueue upload" --> DB
  W -- "poll pending" --> DB
  W --> M
  W --> L
  W --> Q
  W --> DB
  E --> DB
  R --> A
  A --> T
  A --> L
  T --> M
  T --> Q
  T --> G
  T --> DB
  DB -- "rebuild" --> G
```

| Layer | Choice |
|---|---|
| Frontend | Next.js 16, React 19, Tailwind, `react-force-graph-2d` |
| API | FastAPI, Pydantic v2, Server-Sent Events for streaming |
| Agents | LangGraph (no checkpointer; memory is in the `messages` table) |
| Storage | SQLite (WAL) is the source of truth; Qdrant local mode holds vectors under the same ids |
| Graph | NetworkX rebuilt from SQLite; PageRank and Leiden communities (`leidenalg`) |
| Embeddings | Local `fastembed`: `BAAI/bge-small-en-v1.5` (384-d dense), `Qdrant/bm25` (sparse), `Xenova/ms-marco-MiniLM-L-6-v2` (reranker) |
| LLMs | OpenAI, Anthropic or Gemini behind one wrapper; `gpt-4o-mini` by default; deterministic mock with no key |
| Jobs | The `articles.status` column is the queue; one in-process worker thread processes it serially |

Embeddings and reranking are local, so retrieval is always real, including in mock mode.

## 2. Domain and dataset

**Domain:** technology-investment news, centred on Malaysia's data-centre, AI and semiconductor build-out and the global companies involved (hyperscalers, chip packaging and testing firms, data-centre operators, government agencies).

**Sources:** public web pages and press releases saved as HTML files, mainly from the Malaysian Investment Development Authority (MIDA) news archive, plus company pages such as ASE Holdings. Examples: *Google to invest RM9.4 bln in Malaysia*, *Amazon launches AWS Asia Pacific (Malaysia) region*, *ByteDance plans RM10 bln investment in AI*, *MIDA approves 12 data centre projects worth RM90.2b*, *YTL Data Centers and Sea Break Ground...*. These are third-party pages kept for assessment use; check each publisher's terms before redistributing them.

**Adding documents:** open the Documents page and upload files, or `POST /api/documents`. A dataset snapshot in `seed/` (database, vector index and original files) is restored automatically by `npm install` when present and `data/` is empty, so a fresh clone starts with the graph already built and needs no API key; see the [developer guide](docs/operations/developer-guide.md#13-seed-dataset). Dataset sizing and sourcing rules are in [docs/design/01_DATASET.md](docs/design/01_DATASET.md).

**Preprocessing:** text extraction per format, cleaning and quality checks, metadata extraction (title, publisher, date), exact-hash deduplication, token-based chunking (about 300 tokens). After chunking, article summarisation and entity/relationship/event extraction run concurrently over the same chunks; dense and sparse vector indexing follows once both succeed.

## 3. Knowledge graph structure

```mermaid
erDiagram
  ARTICLE ||--o{ CHUNK : "split into"
  CHUNK ||--o{ CHUNK_ENTITY : mentions
  ENTITY ||--o{ CHUNK_ENTITY : "mentioned in"
  ENTITY ||--o{ RELATIONSHIP : "source"
  ENTITY ||--o{ RELATIONSHIP : "target"
  CHUNK ||--o{ RELATIONSHIP : "evidence for"
  COMMUNITY ||--o{ ENTITY : groups
  EVENT ||--o{ EVENT_ENTITY : involves
  ENTITY ||--o{ EVENT_ENTITY : "takes part in"
  EVENT ||--o{ EVENT_SOURCE : "reported by"
  CHUNK ||--o{ EVENT_SOURCE : "evidence for"
  ENTITY {
    text name
    text type
    text description
    text wikidata_id
    real pagerank
  }
  RELATIONSHIP {
    text type
    real confidence
    text occurred_at
    text chunk_id
  }
  EVENT {
    text date
    text precision
    text what
  }
```

- **Nodes (entities):** `COMPANY`, `PERSON`, `PRODUCT`, `TECHNOLOGY`, `ORGANIZATION`, `LOCATION`, `EVENT`, `POLICY`. Names are normalised and aliases merged; entities can be linked to Wikidata.
- **Edges (relationships):** typed (open vocabulary, for example `INVESTS_IN`, `SUBSIDIARY`, `PARTNERSHIP`, `OPERATES`), each with a **confidence score** and the **evidence chunk** it came from.
- **Weights and importance:** PageRank over the relationship graph.
- **Communities:** Leiden clustering with seeded, reproducible assignments, each with a title and an extractive summary.
- **Events:** dated happenings merged across articles, with their participants and every chunk that reported them; they power the timeline.

The executable schema is [api/schema.sql](api/schema.sql) (explained in [docs/design/ingestion-schema.md](docs/design/ingestion-schema.md)).

## 4. RAG and GraphRAG design

**Indexing.** Each chunk is stored in Qdrant with a dense and a sparse (BM25) vector. Entities are embedded from `name (type): description` for entity linking.

**Retrieval tools** (deterministic Python, no LLM inside; every result carries its sources):

| Tool | What it does |
|---|---|
| `hybrid_search` | Dense and BM25 search fused with reciprocal rank fusion, then cross-encoder reranking and MMR |
| `graph_search` | Entity neighbourhood up to a configurable number of hops, ranked by relationship confidence and PageRank |
| `path_search` | Multi-hop paths between two entities, with evidence for each hop |
| `community_search` | Community summaries for "global" questions about main themes |
| `timeline_search` | Dated events from the event store, filtered by entity and date range |

**Entity linking.** Names in a question are matched against stored names and aliases (n-grams of 1 to 5 words, longest first), then against the entity vector index (minimum score 0.65).

**Context selection.** Text and graph results are fused (RRF, `k = 60`, graph weight 1.2), the best evidence is selected under a token budget with at most a few chunks per article, and path evidence is pinned so multi-hop answers keep each hop's source.

**Why a graph.** A question such as "how do these investments relate to MIDA approvals?" needs facts connected across documents. Vector search returns similar paragraphs; the graph supplies the entities, relationships and dates that link them.

Details: [docs/design/04_RETRIEVAL.md](docs/design/04_RETRIEVAL.md), [docs/design/03_INGESTION.md](docs/design/03_INGESTION.md).

## 5. Agent workflow

```mermaid
flowchart TD
  Q[Question] --> I["Intent: classify, rewrite with history, link entities"]
  I -->|chitchat| C[Canned reply]
  I -->|simple| S[Simple retrieve]
  I -->|complex| P["Planner: up to 4 research tasks"]
  S -->|enough evidence| SS[Simple summarize]
  S -->|not enough evidence| P
  P --> R1["Research: graph agent"]
  P --> R2["Research: document agent"]
  P --> R3["Research: timeline agent"]
  R1 --> M[Merge]
  R2 --> M
  R3 --> M
  M --> K["Skeptic: look for counter-evidence"]
  K --> V["Reviewer: flag weak claims and gaps"]
  V --> W["Writer: cited answer, streamed"]
  SS --> W
  W --> F["Verify: check claims against cited sources"]
  F --> G["Views: subgraph and timeline"]
  G --> D[Save and respond]
  C --> D
```

| Stage | Role |
|---|---|
| Intent | LLM classifier: route (`chitchat`, `simple`, `complex`), standalone question, entities, time range, question flags |
| Planner | LLM proposes tasks; code adds required ones (comparison, timeline, causal), assigns the agent and checklist |
| Research | One shared engine; graph, document and timeline profiles. The LLM picks tools in a bounded loop (3 decision steps, 5 tool actions) and claims are built from the evidence retrieved |
| Skeptic and Reviewer | Counter-search for causal and comparison questions; the Reviewer rejects unsupported claims and records gaps |
| Writer | Streams a cited answer, with a Source column for every table row |
| Verify | Checks claims against their cited sources and reports faithfulness and unsupported claims |

One request-wide budget (30 LLM calls, 120k input tokens, 150 s) is enforced centrally, with part of it reserved for the stages after Research. Hidden reasoning is never exposed; the UI streams progress events, the plan, findings and citations instead. Conversation memory is a per-message summary plus the last turns, used to rewrite follow-up questions.

Stage-by-stage detail: [docs/design/13_END_TO_END_FLOW.md](docs/design/13_END_TO_END_FLOW.md).

## 6. API endpoints

Interactive docs are at http://localhost:8000/docs. The API has no authentication and is for a trusted local machine.

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Status, counts, queue, worker readiness, capabilities |
| `GET /api/settings`, `PUT /api/settings` | Read and update provider, models, `top_k`, `graph_hops`, Wikidata and reranker flags |
| `GET /api/documents` | List documents (status, search, paging) |
| `POST /api/documents` | Upload a PDF, TXT, HTML, DOCX or XLSX file (up to 10 MiB) |
| `GET /api/documents/{id}` | Metadata, summary and cleaned text |
| `GET /api/documents/{id}/original` | Download the uploaded file |
| `POST /api/documents/{id}/retry` | Re-queue a failed document |
| `DELETE /api/documents/{id}` | Delete a document and its derived data |
| `GET /api/graph` | Nodes, edges and communities for the force-directed view |
| `GET /api/graph/entities/{id}/summary` | Extractive entity summary with mentions and relationships |
| `GET /api/graph/entities/{id}/wikidata-status`, `POST .../wikidata-retry` | Wikidata linking state and retry |
| `GET /api/events` | Timeline with date, text, entity and article filters |
| `GET /api/search/chunks`, `GET /api/search/derived` | Dense or sparse search over chunks and derived records |
| `POST /api/query` | Run the agent and return one JSON response |
| `POST /api/query/stream` | Run the agent and stream Server-Sent Events (`progress`, `plan`, `finding`, `token`, `sources`, `verification`, `subgraph`, `timeline`, `done`, `error`) |
| `GET /api/conversations`, `GET /api/conversations/{id}`, `DELETE /api/conversations/{id}` | Conversation history |
| `POST /api/messages/{id}/evaluation`, `GET /api/evaluations` | Score an answer and list scores |

Example:

```sh
curl -X POST http://localhost:8000/api/query \
  -H "Content-Type: application/json" \
  -d '{"question": "Who invested in data centres in Johor?"}'
```

The response contains the answer, the route taken, claims with citations, sources, the plan, gaps, verification results and a `conversation_id` for follow-up questions.

## 7. Setup and run

Requirements: Node.js 20+, Python 3.11+ (3.12 recommended), several GB of disk space and internet access for the first run (models, packages).

```sh
npm install     # web deps, api/.venv, Python deps, and .env from .env.example
npm run dev     # API on :8000 and dashboard on :3000
```

- **No key needed.** With an empty `.env` the app runs in mock mode. To use a provider, put `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` in `.env` before the first start, or change the provider on the Settings page afterwards. Real providers send document and question text to the provider and can incur charges.
- **Wait for readiness.** The first start downloads models. Check `GET /api/health` for `ingestion.ready: true`.
- **Use the app:** upload documents on the Documents page, then ask questions on Chat; explore Graph, Timeline, History, Evaluation and Settings. The How it works page explains each pipeline.
- **Docker (Windows):** `powershell -ExecutionPolicy Bypass -File .\docker.ps1`, then open http://localhost:3000.
- **Tests:** `api\.venv\Scripts\python.exe -m unittest discover -s api/tests` (offline).

Full instructions, configuration and recovery notes: [docs/operations/developer-guide.md](docs/operations/developer-guide.md).

## 8. Sample queries and responses

The responses below are excerpts of real answers produced by the system with `gpt-4o-mini` as both model roles, from a run over 18 ingested articles. They are included to show behaviour, not to claim the answers are perfect.

### Complex, five-part question

> Compare the announced investments of Google, Microsoft, AWS and ByteDance in Malaysia by amount, location and stated objective. (2) Give a dated timeline of the data-centre developments involving Bridge Data Centres, AirTrunk and YTL. (3) Did the archive show that Google's or AWS's investment led to more data-centre projects being approved by MIDA, or does it only report them side by side? (4) Which government agencies are named and what do they do in these articles? (5) What does the archive say about AMD or Infineon in Malaysia? Cite every claim, and clearly mark anything the archive does not support.

Route: `complex`. 10 sources cited. Excerpts:

> | Company | Location | Investment/Capacity | Technology/Infrastructure | Strategic Objective | Source |
> |---|---|---|---|---|---|
> | Google | Elmina Business Park, Selangor | RM9.4 billion (US$2 billion) | Data Centre and Cloud Region | Support digital transformation and AI education | [8][9] |
> | ByteDance | Sedenak Tech Park, Johor | RM10 billion in AI and development at data centre | Artificial intelligence infrastructure | Transform Malaysia into a regional AI hub | [7][3] |

> **Causal links to MIDA approvals.** The archive indicates that MIDA approved 12 data centre projects worth RM90.2 billion from 2021 until June 2024, but it does not establish that Google's or AWS's investment specifically led to these approvals; rather, it reports the investment figures and approvals side by side without a direct causal link [10].

> **Coverage on AMD and Infineon in Malaysia.** The archive does not contain supportive claims relating to AMD or Infineon in Malaysia; therefore, no information is available regarding these entities.

What this run shows, and where it falls short: the answer separates "reported side by side" from "caused", and says plainly when the archive has nothing on AMD or Infineon. The verifier scored the full answer at **0.36 faithfulness**, mainly because the "Named Agencies" column attached MIDA and MITI to rows whose cited source never mentions them, and some timeline rows were uncited. The question's agency sub-part is the weakest part of the system (see [Challenges](#9-challenges-and-learnings)).

### More questions to try

- *How does Google's investment in Selangor relate to MIDA?* (relationship and multi-hop)
- *What are the main themes in the archive?* (global, community summaries)
- *Give a timeline of YTL's data-centre developments in Johor.* (timeline)
- *What about its capacity?* asked as a follow-up (conversation memory)

Measured results for each agent version, with their caveats, are in [docs/evaluation/12_TEST_RESULTS.md](docs/evaluation/12_TEST_RESULTS.md).

## 9. Challenges and learnings

- **Measuring before claiming.** Three agent versions were compared on a fixed five-part question, three runs each. The shared research engine cost about 68% more LLM calls and 48% more wall-clock time (about 12 to 20 calls, 58 to 86 s) and showed fewer uncited sentences (9 to 3) and higher faithfulness (0.21 to 0.39). The faithfulness ranges overlap, so this is evidence that the differences point the same way, not proof of causation. Earlier "improvements" had also been measured against a more lenient verifier and were not comparable.
- **A reviewer that rejects everything.** One live run had the Reviewer reject every claim, because its prompt mixed "unsupported by the source" with "does not fully answer the question". A guard now stops mass rejection; the prompt still deserves a split.
- **Sub-questions need their own research.** With a three-task cap, the agency and AMD/Infineon parts of the five-part question were never researched. Adding a `lookup` task kind and raising the cap to four helped, but agencies are still the weakest part (typically two of five named).
- **Index readiness.** Asking a question while the search index is still starting produced a confident "unavailable" answer. The health endpoint exposes `ingestion.ready`, but the query path does not yet refuse or warn.
- **Open relationship vocabulary.** The model invents relationship types, so `INVEST`, `INVESTS_IN` and `INVESTMENT` coexist. Normalising a controlled vocabulary would make path search cleaner.
- **Local, single-process trade-offs.** SQLite, uploaded files and local Qdrant cannot be committed atomically, so cleanup and recovery logic is explicit, and the worker must run as a single process.
- **Mock mode as a design constraint.** Keeping retrieval real and only generation mocked means an evaluator sees real sources, paths and scores with no keys.

## 10. Status and limitations

| Area | Status |
|---|---|
| Ingestion, hybrid retrieval, knowledge graph, communities, timeline | Implemented |
| Multi-agent chat with budget, citations, verification, memory and history | Implemented |
| Dashboard views and settings | Implemented |
| Answer evaluation metrics and an agent evaluation script | Implemented |
| Structural graph embeddings (Node2Vec and similar) | Not implemented. Entity text embeddings are used for entity linking |
| MCP endpoint, `/api/metrics` | Dropped (not in the assessment brief) |
| Replace-document endpoint | Not implemented |
| Seed snapshot export and restore (`scripts/seed.py`) | Implemented. The snapshot itself is not committed yet; it needs the final documents |
| Authentication | None. Local use only; do not expose ports publicly |

Answers are generated text and can be incomplete or wrong; check the cited sources. Documents sent to a real provider leave your machine.
