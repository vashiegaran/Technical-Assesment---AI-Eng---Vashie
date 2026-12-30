# Documentation

Start with the [project README](../README.md) for the overview, setup and sample queries. This folder holds the detail.

| Folder | Read it for |
|---|---|
| [design/](design/) | How the system is built: data model, ingestion, retrieval, agents, API |
| [operations/](operations/) | Running, configuring, securing and testing it |
| [decisions/](decisions/) | Architecture decision records: choice, alternatives, why |
| [evaluation/](evaluation/) | Measured results for each agent version |
| [interview/](interview/) | Edge cases and likely interview questions |
| [archive/](archive/) | Historical build prompts; not maintained |

## Design

| File | What it defines |
|---|---|
| [00_OVERVIEW.md](design/00_OVERVIEW.md) | Idea, scope, assessment mapping, stack, architecture |
| [01_DATASET.md](design/01_DATASET.md) | Domain, sourcing rules, `sources.csv`, demo questions |
| [02_DATA_MODEL.md](design/02_DATA_MODEL.md) | SQLite schema, Qdrant collections, settings |
| [ingestion-schema.md](design/ingestion-schema.md) | The executable schema as implemented |
| [03_INGESTION.md](design/03_INGESTION.md) | Worker, document pipeline, entity resolution, Wikidata, graph build, communities |
| [04_RETRIEVAL.md](design/04_RETRIEVAL.md) | Embeddings, entity linking, graph search, paths, hybrid search, rerank, context selection |
| [05_AGENT_WORKFLOW.md](design/05_AGENT_WORKFLOW.md) | Original agent workflow design |
| [10_MULTI_AGENT_SPEC.md](design/10_MULTI_AGENT_SPEC.md) | Tool and agent contracts |
| [13_END_TO_END_FLOW.md](design/13_END_TO_END_FLOW.md) | **Current** behaviour of the chat pipeline, stage by stage |
| [06_API_AND_FRONTEND.md](design/06_API_AND_FRONTEND.md) | REST and SSE contracts, dashboard pages |

Where documents disagree, trust them in this order: `13_END_TO_END_FLOW.md`, `10_MULTI_AGENT_SPEC.md`, the rest. The numbered design files began as a build specification and some sections describe planned work.

## Operations, decisions, evaluation

| File | Content |
|---|---|
| [developer-guide.md](operations/developer-guide.md) | Setup, configuration, Docker, ingestion limits, document operations, tests |
| [07_RUN_SECURITY_TESTING.md](operations/07_RUN_SECURITY_TESTING.md) | Packaging, security and test plan |
| [08_DECISIONS.md](decisions/08_DECISIONS.md) | Architecture decision records |
| [12_TEST_RESULTS.md](evaluation/12_TEST_RESULTS.md) | Version 1 to 3 measurements and how they were taken |
| [09_INTERVIEW_PREP.md](interview/09_INTERVIEW_PREP.md) | Edge cases and Q&A |

## Implementation status

| Area | Status |
|---|---|
| Ingestion (TXT, PDF, HTML, DOCX, XLSX), chunking, dedup, embeddings | Implemented |
| Knowledge graph with confidence, PageRank, Leiden communities | Implemented |
| Wikidata enrichment | Implemented (background worker) |
| Hybrid retrieval (dense + BM25 + rerank), graph and path search | Implemented |
| Multi-agent chat with a request-wide budget, citations and verification | Implemented |
| Conversation memory and history | Implemented |
| Answer evaluation metrics | Implemented |
| Dashboard: overview, documents, entities, graph, timeline, chat, history, evaluation, how it works, settings | Implemented |
| Settings API (`GET`/`PUT /api/settings`) | Implemented |
| Docker Compose, root `npm install` and `npm run dev` | Implemented |
| Structural graph embeddings (Node2Vec and similar) | Not implemented. Entity text embeddings are used for entity linking only |
| MCP endpoint, `/api/metrics` | Dropped: the assessment brief does not ask for them. The design files mention them only as dropped |
| Replace-document endpoint | Not implemented |
| Seed snapshot export and restore (`scripts/seed.py`) | Implemented. The snapshot of 20 to 30 documents is not yet committed |

## Glossary

| Term | Meaning in this project |
|---|---|
| Article | One uploaded or seeded document |
| Chunk | About 300 tokens of an article; the unit of search and evidence |
| Entity | Named thing (company, person, product, policy) = graph **node** |
| Relationship | Fact linking two entities, with confidence and an evidence chunk = graph **edge** |
| Event | A dated happening with participants and every chunk that reported it |
| Community | Group of densely connected entities found by Leiden, with a title and summary |
| Dense embedding | Vector capturing meaning (`bge-small`, 384 dimensions) |
| Sparse / BM25 | Keyword-weight vector for exact term matching |
| Hybrid search | Dense and BM25 searched together and fused |
| RRF | Reciprocal Rank Fusion: `score = Σ 1/(k + rank)`, k = 60 |
| Reranker / cross-encoder | Model that reads the question and a chunk together to score relevance |
| MMR | Maximal Marginal Relevance: pick results that are relevant and different from those already picked |
| PageRank | Node importance: important if important nodes link to it (damping 0.85) |
| Modularity | How well a graph is split into communities |
| Leiden / Louvain | Community detection algorithms that maximise modularity |
| Entity resolution | Deciding that two mentions are the same entity |
| Wikidata QID | Global entity id, for example Nvidia = `Q182477` |
| Local vs global GraphRAG | Local: entity and path-centric retrieval. Global: community-summary retrieval |
| ReAct | Agent loop: reason, choose a tool, observe, repeat |
| `Send` (LangGraph) | Fan-out: run a node once per item in parallel |
| SSE | Server-Sent Events: a one-way HTTP stream from server to browser |
| Checkpointer | LangGraph persistence of mid-run state (not used here) |
