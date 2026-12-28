# 07 — Run, Packaging, Security, Testing, Evaluation, Delivery

## 1. Functional validation target

```
git clone <repo> && cd <repo>
npm install        # installs web deps + creates api/.venv + pip install
npm run dev        # starts FastAPI :8000 and Next.js :3000
open http://localhost:3000
```
This must work with **no API keys**, using the committed `data/app.db`, `data/qdrant/` and
`data/graph.json`, and mock LLM mode. Prerequisites: **Node 20+**, **Python 3.11–3.12**. The first
run downloads the fastembed models (~200 MB: dense, BM25, reranker) into the cache. Say this in
the README.

## 2. Repository layout

This is the **target layout**, not a statement that every file exists. The root README
tracks implemented milestones. Create each module with its feature, not as an empty placeholder.

```
/
├─ package.json
├─ docker-compose.yml
├─ README.md
├─ .env.example
├─ .gitignore
├─ scripts/
│  └─ setup-python.mjs
├─ data/
│  ├─ raw/                 # dataset + sources.csv (committed)
│  ├─ app.db               # committed (built with a real LLM)
│  ├─ qdrant/              # committed
│  ├─ graph.json           # committed
│  ├─ index_meta.json      # committed
│  ├─ uploads/             # gitignored (keep .gitkeep)
│  └─ logs/                # gitignored
├─ api/
│  ├─ main.py              # app factory, startup: db, models, graph, worker; routers
│  ├─ config.py            # constants (04 §13), model defaults, price table, paths
│  ├─ db.py
│  ├─ mcp_server.py        # in-process MCP wrappers over shared retrieval functions
│  ├─ schema.sql
│  ├─ seed.py
│  ├─ requirements.txt
│  ├─ llm/                 # client.py, providers/{openai,anthropic,gemini}.py, mock.py, usage.py
│  ├─ ingest/              # extract.py, clean.py, quality.py, chunk.py, embed.py, pipeline.py, worker.py
│  ├─ graph/               # extract.py, resolve.py, wikidata.py, gazetteer.json, store.py, rebuild.py, communities.py
│  ├─ retrieval/           # models.py, types.py, entity_link.py, graph_search.py, path_search.py,
│  │                       # hybrid.py, fusion.py, rerank.py, context.py, community.py, wikipedia.py
│  ├─ agent/               # state.py, prompts.py, graph.py, nodes/{rewrite,classify,chitchat,simple,
│  │                       # planner,research,review,entity,timeline,report,verifier,save}.py, mocks.py, streaming.py
│  ├─ routers/             # documents.py, query.py, graph.py, conversations.py, settings.py, health.py
│  ├─ eval/                # questions.json, run_eval.py, compare_communities.py
│  └─ tests/               # test_schema.py exists; add focused tests with each module
└─ web/                    # Next.js app (06 §3.1)
```

### 2.1 Module responsibilities and debugging

Keep logic in the feature that owns it. Do not introduce generic `utils.py` files,
repository/service class hierarchies, or a second implementation behind MCP without a concrete need.

| Location | Owns | Does not own |
|---|---|---|
| `api/main.py` | Application assembly, startup/shutdown, shared resources | Extraction, retrieval algorithms, prompts |
| `api/config.py` | Paths, constants, model defaults, non-secret configuration | Database writes or network calls on import |
| `api/db.py` | Connections, schema initialization, transaction/write-lock helpers, initial settings | Article processing or graph algorithms |
| `api/schema.sql` | Tables, constraints, indexes | Python business logic or background work |
| `api/routers/` | Request/response validation, status codes, calling feature entry points | Chunking, event merge, graph traversal, agent reasoning |
| `api/ingest/` | File extraction, cleaning, quality/dedup, chunking, embedding; pipeline coordination and worker | Chat orchestration or HTTP response formatting |
| `api/graph/` | Entity/relationship/event extraction and resolution, graph evidence, event merge, graph rebuild and communities | HTTP routing or final answer generation |
| `api/retrieval/` | Evidence lookup, graph paths, ranking, context selection, bounded tool results | Answer generation or duplicated MCP-specific search logic |
| `api/llm/` | Provider adapters, structured output validation, retries, usage/cost/logging | Deciding the document or research workflow |
| `api/agent/` | State, prompts, named workflow nodes, research/review, answer generation and verification | Reimplementing retrieval algorithms or provider SDK plumbing |
| `api/mcp_server.py` | MCP transport, tool registration/validation, delegation to shared tools | Another database/index client or separate tool algorithms |
| `api/tests/` | Focused regression tests and fixtures | Runtime business logic imported by the application |
| `web/` | Presentation, user interaction, API calls | Backend ingestion or retrieval logic |

- Name modules/functions after the operation they perform. Keep pipeline functions readable as
   a sequence of named stages; keep each stage independently testable with explicit inputs/outputs.
- Pass shared dependencies into feature entry points. Avoid import-time file creation, model
   downloads, or hidden global database connections; lifecycle setup belongs to the application.
- Keep domain SQL with its owning operation and use the database transaction helpers. Do not
   grow `db.py` into a catch-all for ingestion, graph, retrieval, and conversation behavior.
- API document entry points and the worker lead to the ingestion pipeline; the pipeline calls
   extraction/cleaning/chunking/embedding and graph operations. Seed reuses that pipeline.
   Query entry points lead to agent nodes, then shared retrieval tools. MCP leads to those tools directly.
- Preserve exception context in logs with operation/stage and article or request ID; return
   bounded public errors without secrets or raw reasoning. Do not silently swallow failures.
- Tests follow `test_<subject>.py`: `test_schema.py` for SQL invariants, then `test_db.py`,
   `test_clean.py`, `test_chunk.py`, etc. as those features are built. Reuse local fixtures and
   split files when a distinct behavior needs a home, not one file per trivial function.
- Before implementing a feature, explain its spec reference, files, call flow, and acceptance
   checks. Afterward, update README status and report actual checks; planned is not implemented.

Current schema-only test command (standard library; no dependency installation needed):

```sh
python -m unittest discover -s api/tests -p "test_schema.py" -v
```

For a focused debugging run, add `-k ArticleSchemaTests` or `-k GraphSchemaTests` before `-v`.
The future `npm test` command below uses pytest, which also discovers these unittest classes.

## 3. Root `package.json`

```json
{
  "name": "tech-news-graphrag",
  "private": true,
  "scripts": {
    "postinstall": "npm --prefix web install && node scripts/setup-python.mjs",
    "dev": "concurrently -k -n api,web -c blue,green \"npm:dev:api\" \"npm:dev:web\"",
    "dev:api": "node scripts/run-api.mjs",
    "dev:web": "npm --prefix web run dev",
    "seed": "node scripts/run-python.mjs api/seed.py",
    "test": "node scripts/run-python.mjs -m pytest api/tests -q",
    "eval": "node scripts/run-python.mjs api/eval/run_eval.py",
    "eval:communities": "node scripts/run-python.mjs api/eval/compare_communities.py data/graph.json"
  },
  "devDependencies": { "concurrently": "^9" }
}
```
- `scripts/run-python.mjs`: resolves `api/.venv/Scripts/python.exe` (Windows) or
  `api/.venv/bin/python`, forwards arguments, cwd = repo root.
- `scripts/run-api.mjs`: runs `python -m uvicorn main:app --port 8000 --reload --app-dir api`
  (single process; **never** `--workers`).

## 4. `scripts/setup-python.mjs`

1. Find Python: Windows `py -3.12`, `py -3.11`, then `python`. Others: `python3.12`, `python3.11`,
   `python3`, `python`.
2. Check the version is between 3.11 and 3.12. If it isn't, print a clear message with install
   links and exit 1.
3. Create `api/.venv` if missing. Upgrade pip. `pip install -r api/requirements.txt`.
4. Idempotent: skip the install when `requirements.txt` hash equals `api/.venv/.req-hash`.

## 5. `api/requirements.txt` (pin exact versions when implementing)

```
fastapi
uvicorn[standard]
pydantic>=2
python-multipart
httpx
tenacity
langgraph
mcp
openai
anthropic
google-genai
qdrant-client>=1.10
fastembed
networkx>=3.2
python-igraph
leidenalg
scikit-learn
tiktoken
trafilatura
pypdf
dateparser
pytest
```

## 6. Environment

`.env.example` (copied to `.env` by the user, loaded by the API):
```
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GEMINI_API_KEY=
WIKIDATA_CONTACT_EMAIL=you@example.com
DEBUG_TRACE=0
NEXT_PUBLIC_API_URL=http://localhost:8000
```
`web/.env.local` gets `NEXT_PUBLIC_API_URL`. No keys means mock mode.

`.gitignore`: `.env`, `api/.venv/`, `web/node_modules/`, `web/.next/`, `data/uploads/*`
(keep `.gitkeep`), `data/logs/`, `__pycache__/`, `.pytest_cache/`.

## 7. Docker

`docker-compose.yml`:
- `api`: `python:3.12-slim`, installs requirements, copies `api/` and mounts `data/`, exposes
  8000, env from `.env`, command `uvicorn main:app --host 0.0.0.0 --port 8000 --app-dir api`.
  Includes a volume for the fastembed cache so models download only once.
- `web`: `node:20`, `npm ci && npm run build && npm start`, exposes 3000,
  `NEXT_PUBLIC_API_URL=http://localhost:8000`.
- **No** Qdrant, Redis or other server containers.
- README: `docker compose up --build` → `http://localhost:3000`.

## 8. Security checklist

| Area | Rule |
|---|---|
| Uploads | Extension + content sniff, ≤ 10 MB, uuid filenames, stored outside web root, never served raw |
| SQL | Parameterized only |
| Settings | Allow-list of keys + validated values. Keys never stored or returned |
| Secrets | Env only. `.env` gitignored. `.env.example` has no values |
| CORS | Only the web origin(s) |
| Output | Markdown rendered without raw HTML. No `dangerouslySetInnerHTML`. External links `rel="noopener noreferrer"` |
| Prompt injection | Sources wrapped as untrusted data. Instruction in every prompt. Tools only read data (nothing executes or writes based on LLM output except whitelisted tool args) |
| Tool args | Validated by Pydantic. Unknown tool → `finish`. Numeric args clamped (hops ≤ 3, limit ≤ 60) |
| External HTTP | Only Wikidata/Wikipedia, fixed hosts, 10 s timeout, User-Agent. No user-supplied URLs fetched |
| MCP | Local/private in-process endpoint; preserve SDK host/origin protections; validated read-only tools, shared limits; no mutation, arbitrary SQL/URL, secrets, or reasoning exposure |
| Errors | Stack traces only in logs. API returns the error shape |
| Limits | Question ≤ 1000 chars. One active stream per conversation (409 otherwise) |
| Dependencies | Pinned versions |

## 9. Testing (`pytest`, all offline, mock mode)

Fixtures: a tiny dataset of 3 short docs in `api/tests/fixtures/` and a temporary data dir per test
session (SQLite file + Qdrant path in tmp). Wikidata/Wikipedia HTTP is mocked with `httpx`
`MockTransport`.

| Area | Tests |
|---|---|
| Ingestion | `03` §10 list |
| Retrieval | `04` §16 list |
| Agent | `05` §21 list |
| API | Upload → 202 → poll → completed; duplicate → 409/failed; bad type → 415; settings validation; provider without key → 400; `/api/query` contract fields present; SSE event order |
| MCP | Protocol initialization → tool discovery → fixture-backed call; parity with direct retrieval, argument validation, result caps, no mutation tools or secret/reasoning leakage; external HTTP mocked |
| Security | Path traversal filename stored as uuid; markdown HTML not rendered (frontend unit test optional) |

`npm test` runs them.

## 10. Evaluation (`api/eval/`)

### 10.1 Questions (`questions.json`)
12–15 questions covering every route and kind, built from the final dataset:
```json
[
  {"id": "q1", "question": "What is AMD?", "expected_route": "simple",
   "expected_entities": ["AMD"], "expected_articles": ["001", "007"], "type": "entity"},
  {"id": "q5", "question": "What is AMD and how has it helped shape AI in Malaysia over the past 5 years?",
   "expected_route": "complex", "expected_entities": ["AMD", "Malaysia", "Penang"],
   "expected_articles": ["001", "004", "009"], "type": "temporal"}
]
```
`expected_articles` = file number prefixes from `sources.csv`.

### 10.2 Modes compared
`vector_only` · `hybrid` · `graphrag` (simple path forced) · `agentic` (`04` §12).

### 10.3 Metrics
| Metric | How | Works in mock? |
|---|---|---|
| Retrieval recall@k | expected articles found in the final sources | Yes |
| Entity recall | expected entities appear in sources or subgraph | Yes |
| Route accuracy | `route == expected_route` | Yes (rules) |
| Faithfulness | Verifier score | Real LLM only (mock gives citation-check score) |
| Answer relevance | LLM judge 1–5 with a fixed rubric (strong model) | Real LLM only |
| Citation coverage | Share of factual sentences with valid citations | Yes |
| Latency, tokens, cost | From metrics | Yes |

### 10.4 Output
`run_eval.py` prints and writes `api/eval/results.md`: a per-mode average table plus a per-question
table. Paste it into the README. This table is the evidence that the graph and agent improve
answers over plain vector RAG.

### 10.5 Communities benchmark
> **[Tier 2]**
`npm run eval:communities` → Louvain vs Leiden table (`03` §8.4) → README.

### 10.6 Optional experiment
> **[Tier 3 — do not build]**
Semantic chunking vs sentence-window chunking on retrieval recall@k (only if time allows; report
the result either way).

### 10.7 Context budget sweep + MMR ablation
> **[Tier 3 — do not build]**
Run the question set with `CONTEXT_BUDGET_SIMPLE` / `CONTEXT_BUDGET_RESEARCH` at 2k / 4k / 8k and
with MMR on/off. Report faithfulness, relevance, entity recall, citation coverage, latency, cost.
Pick the budget where quality plateaus; record it in README and `config.py`.

### 10.8 Candidate-count (recall@k) sweep
> **[Tier 3 — do not build]** Describe the trade-off qualitatively in README instead.
Run retrieval only (no LLM needed, works in mock) with `RERANK_CANDIDATES` = 10 / 30 / 60 / 100.
Report recall@k of `expected_articles`, entity recall, and retrieval latency per setting. This
measures how much the 30-candidate cap actually loses and justifies the chosen value in "Known
limitations".

## 11. README (required sections)

1. **System architecture overview:** mermaid diagram (`00` §4) + component table.
2. **Domain + dataset:** why this domain, the cluster table, a sources table from `sources.csv`,
   and the licensing note.
3. **Knowledge graph structure:** ER diagram, node/edge types, relation vocabulary, stats (nodes,
   edges, communities, algorithm), a screenshot of `/graph`.
4. **RAG/GraphRAG design:** embeddings, entity linking, graph search, paths, hybrid (dense + BM25
   + graph) with RRF, reranker, context selection, community (global) retrieval.
5. **Agent workflow:** the graph diagram (`05` §2), node table, memory, streaming, retries, and the
   brief-step mapping (`05` §20).
6. **API endpoints:** REST table + link to `/docs` + SSE event list; MCP `/mcp` connection example,
   Streamable HTTP transport, and exposed tool schemas (MCP discovery, not REST OpenAPI).
7. **Setup & run:** prerequisites, `npm install`, `npm run dev`, Docker, `.env`, `npm run seed`,
   `npm test`, `npm run eval`, model download note, Windows notes.
8. **Sample queries + responses:** real outputs for the 8 demo questions (`01` §6), including the
   multi-hop path, the complex plan + timeline, the follow-up rewrite, and the honest gap.
   Screenshots.
9. **Challenges & learnings:** entity resolution and Wikidata disambiguation (Atlas `limit=1`
   issue), relative date resolution, chunk size vs the embedding limit, mock-mode design (local
   embeddings), NetworkX vs Neo4j, Louvain vs Leiden results, the DB-as-queue worker vs Inngest,
   no checkpointer vs Redis, streaming + verification trade-off, cost/latency of multi-agent.
10. **Evaluation results:** `results.md` tables + community benchmark + an **observability** snapshot
    from `/api/metrics` (avg/p95 latency and cost per route, avg faithfulness, escalation rate).
11. **Known limitations & trade-offs** (write honestly; include the measured numbers from §10.7–§10.8):

    > The system makes a deliberate **recall vs. context** trade-off. Each search keeps only the top
    > 30 candidates and passes ~12 to the LLM, because larger contexts raise cost and latency and
    > lower answer quality ("lost in the middle"). Relevant information ranked lower **in that
    > search** can be missed. Complex questions run several focused searches (per task / time slice /
    > aspect), graph edges summarise many articles in one relationship, and community summaries
    > written at ingestion give a corpus-wide view. These summaries are lossy, so a specific detail
    > that appears only in one low-ranked chunk may still be missed. Checklists and the verifier make
    > such gaps visible instead of hiding them.

    | Limitation | Why it exists | Mitigation already built |
    |---|---|---|
    | Per-search recall capped (30 candidates → ~12 to LLM) | Context, cost, latency, quality | Multiple searches per question, slicing, MMR, gap re-search |
    | Summaries are lossy (graph edges, community summaries) | Compress many articles into a few lines | Original chunks kept as citable evidence; verifier checks claims |
    | Extraction errors carry forward | LLM may miss/misread relationships at ingestion | Confidence scores, evidence per edge, Wikidata linking |
    | Knowledge limited to the archive | No web search (by design) | Honest "not in knowledge base" + labelled Wikipedia background |
    | Per-question budgets (tasks, tool calls, rounds, caps) | Cost and latency control | Scope line + gaps section tell the user what was covered |

    **Improvements and their trade-offs:**

    | Improvement | Gain | Cost / trade-off |
    |---|---|---|
    | Raise candidates per search (30 → 60–100) for broad slices | Higher recall | Reranker time grows linearly (~0.1–0.3 s per 30 on CPU); more noise for MMR to filter |
    | Raise context budgets (4k → 8k+) | More evidence per answer | Higher cost/latency; quality can **drop** past the plateau (measure, §10.7) |
    | More tasks / tool calls / review rounds | Better coverage of broad questions | Linear increase in LLM calls, cost, latency |
    | Precomputed per-entity profiles / monthly digests at ingestion | Corpus-wide coverage at question time | Longer ingestion, more LLM cost up front, must be rebuilt on changes, still lossy |
    | Hierarchical communities (summaries of summaries) | Scales global questions to very large archives | More complex rebuild; more summarisation loss per level |
    | Larger embedding model (bge-base / bge-m3) | Better first-stage ranking | Slower ingestion and queries, bigger download |
    | LLM-based reranking instead of cross-encoder | Better precision on nuanced questions | Token cost per candidate, much slower, needs API key (breaks mock) |
    | Query expansion (multiple rephrasings per search) | Finds chunks phrased differently | More searches and rerank calls per question |
    | Web search (production only) | Knowledge beyond the archive | API keys, source-quality policy, breaks offline mode |

12. **Production roadmap:** Neo4j/Postgres + pgvector, Inngest/Temporal workers, Redis/Postgres
    checkpointer, rolling conversation summaries, hierarchical Leiden, auth, web search with
    source policy, per-entity profiles.

## 12. Build order (verify each step before moving on)

Tiers are defined in `00` §6. Build **Tier 1 + Tier 2 together**, one tested feature at a time.
There is no Tier 1-only release gate. Include enhancements when their owning component is built;
the dependency order below does not authorize skipping tests or implementing everything at once.

**Combined implementation order**
1. Dataset + `sources.csv` (`01`)
2. Schema, `db.py`, settings defaults (`02`)
3. LLM wrapper + provider adapters + mock, usage/cost tracking and JSONL call logging
   (`05` §17–§18). Build before the extraction and summaries that depend on it.
4. Ingestion up to Qdrant: extract, clean, quality, dedup, chunk, embed (`03` §4.1–§4.8).
5. Entity/relationship/event extraction in one per-chunk call; resolution by normalized name,
   aliases and cached Wikidata; event merge, counts/conflicts, entity/event vectors (`03` §4.9–§5).
6. Graph store and rebuild: Wikidata claim edges, PageRank, Leiden/Louvain, community titles and
   LLM summaries with mock fallback, summary embeddings and export; community benchmark (`03` §5.1–§8).
7. Worker + document routers, including event recomputation and vector cleanup on delete/replace/retry
   (`03` §2, §6, `06` §2.1).
8. `seed.py` with a real LLM; validate and commit the dataset/indexes including events and summaries.
9. Retrieval: entity linking, hybrid/graph/path search, RRF, rerank, MMR and context selection,
   community search, Wikipedia lookup, timeline search, bounded results and tool logging; CLI smoke (`04`).
10. Required in-process MCP endpoint wrapping these retrieval functions; protocol/client tests
    (`06` §2.7). Reuse the API lifecycle and shared stores, never a second server process.
11. Agent: rewrite/classify (including global route), simple path + escalation, planner with
    checklists, parallel `ResearchStep` ReAct loops, bounded review/re-dispatch, subgraph, timeline,
    report, basic verifier and save (`05`). Do not add Tier 3 retry or timeline gap-research loops.
12. Streaming + non-streaming query endpoints; graph/timeline, conversations, settings, health and
    metrics routers (`05` §15, `06` §2).
13. Frontend pages including checklist progress, timelines/conflicts, Wikidata links/claim edges,
    and the Settings metrics panel (`06` §3).
14. Root npm scripts, setup script, Docker, MCP client connection instructions; **fresh-clone test
    in a new folder with no `.env`**, covering the combined scope.
15. All tests green, small eval (§10.1–§10.4), community benchmark table, README and screenshots.

**Tier 3:** not built; described in README "Known limitations" / "Production roadmap".

## 13. Definition of done

Both lists below are required for the combined build. Their labels group requirements; they
do not impose a Tier 1-before-Tier 2 implementation order. All items remain unchecked until verified.

**Tier 1 requirements (including MCP)**
- [ ] Fresh clone → `npm install` → `npm run dev` works on Windows and macOS/Linux with **no** keys
- [ ] Chat streams progress + answer tokens. Mock answers show real sources, scores and paths
- [ ] "What is AMD?" → simple path, cited answer, entity in the mini graph
- [ ] Multi-hop question → path shown with evidence for each hop
- [ ] Complex Malaysia question → plan, parallel research, report, faithfulness score
- [ ] Follow-up "What about Intel?" → "Interpreted as …" (rewrite with memory)
- [ ] Out-of-knowledge-base question → honest gap statement, no fabrication
- [ ] `/graph`: force-directed, colour = community, size = PageRank, edge labels, filters, node drawer
- [ ] Upload → pending → processing → completed → appears in the graph. Duplicate rejected. Failed → retry works
- [ ] History lists conversations and reopens them
- [ ] Settings switch provider/models/toggles. A real provider works when its key is present
- [ ] Reasoning never leaves the server
- [ ] `/docs` documents REST endpoints; MCP connection instructions and tool schemas are documented separately
- [ ] An MCP client connects to `/mcp`, initializes, lists the documented read-only tools, and retrieves fixture-backed evidence with the same limits as direct calls
- [ ] MCP shares the API's Qdrant client, lock and graph cache; mock/no-key mode works without a second process
- [ ] `npm test` passes
- [ ] Eval table (vector_only vs graphrag vs agentic) in the README
- [ ] Docker `compose up --build` works

**Tier 2 requirements (built alongside Tier 1)**
- [ ] Research shows live checklist ticks; review re-dispatches unmet items (≤ 2 rounds)
- [ ] Temporal question shows an ordered timeline from the event store, with article counts, conflicts and gaps
- [ ] Same event reported by several articles appears once with multiple sources; deleting articles updates it
- [ ] "What are the main themes?" answered from community summaries
- [ ] Entities carry Wikidata IDs/links; Wikipedia sources labelled external
- [ ] Wikidata claim edges (whitelisted) appear dashed in the graph, never create new nodes, and are
      cited as "Wikidata" when used in a path
- [ ] Repeated stories don't fill the sources list (MMR)
- [ ] Louvain vs Leiden table in the README
- [ ] Every LLM/tool call appears in `data/logs/llm_calls.jsonl` with request_id; `/api/metrics` returns
      latency, cost, faithfulness aggregates; Settings shows the metrics panel
