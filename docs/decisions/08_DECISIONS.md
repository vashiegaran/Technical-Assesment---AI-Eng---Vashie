# 08 — Architecture Decision Records

Each record gives the decision, the alternatives considered, the reasoning, the trade-off, and a
one-line interview answer. Use these in the README "Challenges & learnings" section and in
interviews.

> **Status:** These records include target designs and proposed interview answers.
> Retrieval, chat, citations, agents, reranking and community summaries are implemented.
> MCP and `/api/metrics` (ADR-30, ADR-37) were dropped because the assessment brief does not
> ask for them.

---

### ADR-01 Python backend + Next.js frontend
- **Decision:** FastAPI (Python) for ingestion/graph/agent; Next.js for the UI; root npm scripts run both.
- **Alternatives:** All-TypeScript (LangGraph.js + graphology); Streamlit only.
- **Why:** The graph, agent and vector libraries are Python-first (NetworkX, leidenalg, fastembed,
  Qdrant local mode). The brief's validation uses `npm`. The UI needs chat, upload, history,
  settings and a graph, which is beyond Streamlit.
- **Trade-off:** Two runtimes. Mitigated by `postinstall` creating the venv automatically.
- **Interview:** "Python where the AI ecosystem is strongest, Next.js where the UX is, and one `npm run dev` to start both."

### ADR-02 Own GraphRAG pipeline instead of LlamaIndex GraphRAG
- **Alternatives:** LlamaIndex PropertyGraphIndex / Microsoft GraphRAG package.
- **Why:** The assessment scores my graph design and retrieval. A framework would hide exactly
  that. Building it myself makes every step visible, testable and explainable.
- **Trade-off:** More code.
- **Interview:** "I wanted every step, from extraction to resolution to retrieval, to be mine to explain and tune."

### ADR-03 SQLite as source of truth
- **Alternatives:** Postgres (+pgvector, like Atlas), MySQL.
- **Why:** Zero setup and a single committed file, so the evaluator runs it immediately. Enough for
  ~30 documents and one user.
- **Trade-off:** Single writer, so writes are serialized with a lock. Bounded parallel
  preparation is implemented; concurrent ingestion still needs ownership and recovery safeguards.
- **Interview:** "For production I'd move to Postgres + pgvector, as Atlas does. For a cloneable demo, SQLite removes the setup risk."

### ADR-04 NetworkX instead of Neo4j
- **Alternatives:** Neo4j Community + GDS, Memgraph, ArangoDB.
- **Why:** Listed in the brief, in-process, with PageRank and paths built in, and no server.
- **Trade-off:** In-memory only, no Cypher, rebuilt from SQLite after changes.
- **Interview:** "NetworkX for zero-setup; Neo4j once the graph outgrows memory or needs concurrent writers. The store layer is isolated so it's a contained swap."

### ADR-05 Qdrant local mode for vectors
- **Alternatives:** Chroma, pgvector, FAISS.
- **Why:** Native dense + sparse (BM25) hybrid with server-side RRF, payload filters (date,
  article, ids), and an embedded local mode with no server.
- **Trade-off:** Local mode allows a single process, so access is locked and seeding needs the API stopped.
- **Interview:** "Qdrant gave me hybrid search natively, so the keyword + vector bonus wasn't glued together by hand."

### ADR-06 Local embeddings (fastembed) instead of API embeddings
- **Alternatives:** OpenAI `text-embedding-3-small`, Gemini embeddings.
- **Why:** Local embeddings avoid a provider key for chunk indexing and are intended to support
  future local retrieval. Query embeddings, retrieval and a committed index are not implemented.
- **Trade-off:** Slightly lower quality than the best API models; ~200 MB model download.
- **Interview:** "Chunk indexing runs locally; retrieval and reranking remain planned."

### ADR-07 `bge-small-en-v1.5` model choice
- **Alternatives:** `bge-base-en-v1.5` (better, slower), `bge-m3` (Atlas; multilingual, 8K context, heavier).
- **Why:** Strong quality for its size, fast on CPU, English corpus.
- **Trade-off:** 512-token limit, so chunks are capped at 350 tiktoken tokens.

### ADR-08 Cross-encoder reranker
- **Alternatives:** No reranking (RRF only), LLM reranking, Cohere rerank (API).
- **Why:** Bi-encoders compare independent vectors. A cross-encoder reads the question and the
  chunk together, which is more precise. Applied to the top 30 only, so it stays fast. Local, so
  it works in mock mode.
- **Trade-off:** Adds ~100–300 ms per retrieval on CPU.
- **Interview:** "Retrieve wide with hybrid + graph, then rerank narrow with a cross-encoder."

### ADR-09 Hybrid search = vector + keyword + graph, fused with RRF
- **Why:** Dense finds meaning ("chip ban" ≈ "export controls"). BM25 finds exact tokens ("H20",
  "NSS"). The graph finds connected evidence across documents. RRF merges ranked lists without
  calibrating scores.
- **Interview:** "RRF lets me combine three retrievers whose raw scores aren't comparable."

### ADR-10 Leiden for communities, Louvain fallback, benchmarked
- **Alternatives:** Louvain only, label propagation, hierarchical Leiden.
- **Why:** Leiden guarantees connected communities, which matters because each community gets an
  LLM summary. It's the same family Microsoft GraphRAG uses. Chosen based on the measured
  benchmark (modularity, disconnected groups, seed stability).
- **Trade-off:** Compiled dependency, which is why there's a fallback.
- **Interview:** "I benchmarked both on my graph across 5 seeds and chose based on the numbers."

### ADR-11 PageRank in retrieval, not just visualization
- **Why:** Among equally confident edges, those touching central entities are more informative.
  PageRank weights the edge and path scores, sizes nodes, and picks community representatives.

### ADR-12 Communities replace Atlas topics; no topics or topic summaries
- **Why:** The brief asks for clusters, not article topics. Graph communities provide clusters
  and global summaries for one `rebuild` step. Growing topic summaries were rejected (see ADR-39);
  time is handled by the ingestion-time event store.
- **Interview:** "Local questions walk the graph; global questions read community summaries, the local/global split from Microsoft GraphRAG."

### ADR-13 Wikidata linking with top-5 candidates + disambiguation
- **Why:** Canonical QIDs merge "OpenAI" / "Open AI" / "OpenAI Inc." into one node. Atlas took the
  first search result (`limit=1`), which mis-links ambiguous names such as "Apple". We pick from 5
  candidates using type and context. Results are cached (including "no match") for offline runs.
- **Trade-off:** Network dependency during ingestion, which degrades gracefully.

### ADR-14 Adaptive routing (chitchat / simple / complex) with escalation
- **Why:** "What is AMD?" doesn't need planning. One-shot GraphRAG is 5–10× cheaper and faster.
  If the classifier is wrong, low evidence on the simple path **escalates** to the complex path.
- **Interview:** "Routing with a safety net: cheap by default, deep when needed."

### ADR-15 Many specialised nodes instead of one large prompt
- **Why:** Each node has one job, so it is easier to debug, test alone, give its own model, retry
  alone, and trace. Prompt changes don't cause regressions in unrelated behaviour.
- **Trade-off:** More latency and tokens. Mitigated by the simple path, parallel research and fast
  models for small nodes.

### ADR-16 Only the research agent is agentic; JSON actions instead of native tool calling
- **Why:** Autonomy is only valuable where the next step depends on what was found. Other steps are
  deterministic or a single structured call. Tool choice through a Pydantic `ResearchStep` (which
  also judges undecided checklist items in the same call) works the same across OpenAI, Anthropic,
  Gemini and mock, which native tool-calling formats don't.
- **Interview:** "Agentic where it adds value, deterministic everywhere else."

### ADR-17 Checklist as the research stopping condition
- **Why:** "Do I have enough?" is vague for an LLM. A per-task checklist (what / when / who /
  ≥ 2 sources) makes sufficiency explicit, visible in the UI, testable, and gives the review node
  concrete gaps to re-dispatch.

### ADR-18 No web search
- **Why:** It needs API keys, breaks mock/offline mode, and would hide the GraphRAG that is being
  scored. Instead the system admits gaps honestly. Wikipedia summaries (cached) cover background
  only, labelled as external.
- **Production:** Add web search with a source policy and separate labelling.

### ADR-19 No LangGraph checkpointer
- **Alternatives:** RedisSaver, SqliteSaver, PostgresSaver.
- **Why:** Chat memory is already in the `messages` table. A checkpointer stores mid-run state for
  resume and human-in-the-loop, which this app doesn't need. Redis would add a server and break
  `npm run dev`.
- **Production:** RedisSaver/PostgresSaver for resumable runs and human approval steps. It's a
  one-line change at compile time.

### ADR-20 Memory = per-message summaries + query rewrite + plan reuse
- **Why:** The user message summary is the rewritten standalone question, and the assistant
  summary is produced in the same report call (`<<<SUMMARY>>>` marker). Neither needs an extra LLM
  call. Ten turns fit in ~400 tokens. Full answers are never replayed, so earlier mistakes don't
  carry forward. A follow-up of the same pattern reuses the previous plan with an entity swap, for
  consistent comparisons.
- **Production:** A rolling conversation summary for very long chats.

### ADR-21 DB-as-queue worker instead of Inngest/Celery
- **Background worker vs durable workflow:** a worker runs a whole job and restarts it from the
  beginning on failure. A durable workflow engine (Inngest, Temporal) checkpoints each step and
  resumes from the failed step.
- **Why:** Ingestion is the only background job, and one article is cheap to rerun. Using
  `articles.status` as the queue with one in-process worker thread gives durability across
  restarts (`processing` → `pending` recovery), serial execution (which suits SQLite and Qdrant
  local) and batched graph rebuilds, all with no extra server.
- **Chat** is not a background job: it runs live in the request with streaming, and retries happen
  per LLM call, per node and through logic loops.
- **Production:** Inngest/Temporal (Atlas uses Inngest) when jobs are long, numerous or must scale
  across instances.
- **Interview:** "Atlas needs Inngest for millions of archives; 30 articles need a status column and one thread."

### ADR-22 Streaming over SSE; verify after streaming
- **Alternatives:** WebSockets; no streaming.
- **Why:** SSE is one-way, plain HTTP and simple. Multi-agent runs take 10–30 s, and live progress
  makes the agent's work visible, which demonstrates the workflow to the evaluator.
- **Trade-off:** Tokens are shown before verification. If the verifier fails the answer, the
  revised answer replaces it (`answer_replace`) with a visible note. That's rare, and honest.

### ADR-23 Mock mode design
- **Why:** The brief requires a mock AI response with no keys. Current ingestion has limited
  deterministic mock extraction and persists a real graph; mock chat, retrieval, reranking,
  timeline queries and answer verification remain planned.

### ADR-24 Sentence-window chunking (300/350 tokens, 50 overlap)
- **Alternatives:** Fixed window, semantic chunking.
- **Why:** News is well structured into paragraphs, and sentence boundaries keep chunks readable
  as citations. The cap respects the embedding limit. Semantic chunking is left as an eval
  experiment.

### ADR-25 Delete-and-reingest instead of versioning
- **Why:** Editing an article removes its chunks, vectors and orphan entities, then ingests it
  again. No version tables, job tables or triggers. Shared entities survive because only mentions
  are removed.
- **Interview:** "The original schema had versioning, job tables and embedding tracking. I cut it to what a 30-document system needs."

### ADR-26 Dedup at three levels
- **Document:** exact SHA-256 of the cleaned text (409 on duplicates).
- **Entity:** normalization → Wikidata QID → aliases. This matters most for graph quality.
- **Near-duplicate documents:** not built (would use embedding similarity > 0.95). Mentioned as an improvement.

### ADR-27 Edge weight computed, not stored
- **Why:** Each relationship row is one piece of evidence from one chunk. The weight (count) and
  confidence (mean) are aggregated when loading NetworkX, so they never drift from the evidence.

### ADR-28 Direct API calls with CORS instead of Next.js rewrites
- **Why:** Dev proxies can buffer SSE, which breaks streaming. Direct calls with a strict CORS
  allow-list are simpler and reliable.

### ADR-29 Malaysia-focused dataset with licensing care
- **Why:** A connected storyline (global AI chips ↔ Malaysia's semiconductor and data-centre
  ecosystem) makes multi-hop and temporal questions answerable, and is relevant locally. The repo
  is public, so the dataset prefers government documents, press releases and openly licensed
  material, with attribution in `sources.csv`.

### ADR-30 Tools in-process, not a separate MCP server
- **Alternatives:** Separate MCP server process exposing archive/Wikipedia tools.
- **Why:** Qdrant local mode allows one process (a second process can't open the index); in-process
  calls are microseconds vs a transport hop; no extra process for `npm run dev`.
- **Outcome:** The agents call the tool functions directly. An in-process `/mcp` endpoint for external
  clients was considered and dropped: the assessment brief does not mention MCP.
- **Interview:** "The tools are plain functions the agents call directly, so there is no transport hop and no second process fighting over the local index. I left out an MCP endpoint because the brief didn't ask for one; wrapping the same functions would be the way to add it."

### ADR-31 Size control: bounded tools, extractive compression in tools, LLM compression only in the agent
- **Why:** Tools must return evidence, not interpretation. LLM summaries inside tools would merge
  sources (breaking citation verification), may hallucinate, don't know the task/checklist, need LLM
  keys, and cost a call every time. Layers: hard limits → rerank/MMR → token budget + paging →
  extractive sentence selection → (agent only, rarely) query-focused LLM compression that keeps
  per-source keys.

### ADR-32 Broad questions: coverage by decomposition, not bigger context
- **Problem:** 1,000 articles on one entity, one search returns top 10 — fine for specific questions,
  bad for "what has X done in 5 years".
- **Why:** Graph skeleton (edge weights summarise all articles) + evidence density per year guide the
  planner to slice by time or aspect (≤ 4 tasks). Each slice searches with filters, reranks, MMR →
  varied evidence across the whole range. The report states its scope honestly.
- **Scale path:** precomputed per-entity profiles / monthly digests at ingestion (Atlas-topic-like).
- **Interview:** "The agent doesn't search for everything at once; it slices by time or aspect using the graph and data density, then merges."

### ADR-33 Context budget without losing quality
- **Why:** More context isn't better (lost-in-the-middle, distraction, cost). Quality comes from
  selection: retrieve wide → rerank narrow, map-reduce via tasks, facts instead of raw text, pin
  path/checklist evidence, MMR diversity, small-to-big neighbour expansion, best-first-and-last
  ordering, per-step budgets as ceilings, drop whole items never truncate, re-retrieve gaps.
- **Evidence:** budget sweep (2k/4k/8k) in eval picks the plateau point.

### ADR-34 Multi-agent cost and quality control
- **Concern:** 4 parallel agents could each "read 100 chunks" and multiply cost.
- **Reality:** agents never see raw tool output. Code (Qdrant, NetworkX, local reranker, MMR) filters
  to ≤ 12 items; the LLM sees compact lists (key/title/150 chars) and one-line graph edges; finalize
  sees ≤ 3k tokens; the report sees facts only.
- **Controls:** simple path first; ≤ 4 tasks × ≤ 5 tool calls; fast model for small nodes; one
  combined `ResearchStep` call per step; rule-first checklist; per-request tool cache; request caps
  (30 LLM calls / 120k input tokens) that skip optional loops.
- **Result (illustrative):** simple ≈ $0.01, complex ≈ $0.05 per question; real numbers reported
  from `metrics.cost_usd` in the README.
- **Interview:** "Splitting into small focused calls is both cheaper and more accurate than one huge prompt — code does the filtering for free, the LLM only judges."

### ADR-35 Statements, vague time, vague measures, and claims
- **Why:** Real users type "Nvidia was doing good long time ago". The system rewrites statements into
  questions, resolves vague time against the **archive's** span (not today), turns vague measures
  into explicit checklist aspects, states its assumptions up front, and evaluates claims against
  evidence instead of agreeing.
- **Interview:** "The bot shows how it interpreted you and checks your claim rather than flattering it."

### ADR-36 Recall vs. context: accepted limitation
- **Limitation:** each search keeps the top 30 candidates (~12 reach the LLM); information ranked
  lower in that search can be missed. Graph edges and community summaries are lossy.
- **Why accepted:** bigger contexts cost more, are slower, and can lower quality. Coverage comes
  from multiple focused searches, slicing, graph edge weights, community summaries, and gap
  re-search — not from one large context.
- **Measured:** recall@k sweep (`07` §10.8) and context budget sweep (`07` §10.7).
- **Improvements with trade-offs:** listed in `07` §11 "Known limitations" (more candidates,
  bigger budgets, precomputed entity profiles, hierarchical communities, larger embeddings, LLM
  reranking, query expansion).
- **Interview:** "It's a deliberate recall-versus-context trade-off; I measured where recall stops improving and made the gaps visible to the user."

### ADR-37 Lightweight LLM observability (no external tracing service)
- **Decision:** per-answer metrics in `messages.metadata` (route, node timings, tokens, cost, tools,
  sources, faithfulness, `request_id`) + a JSONL log of every LLM and tool call + answer evaluation
  endpoints. `/api/metrics` aggregates and a Settings panel were dropped (not in the brief).
- **Alternatives:** LangSmith, Langfuse, OpenTelemetry.
- **Why:** works offline with no keys or extra containers; enough to answer "which step is slow,
  what does a question cost, how faithful are answers". Prompts are logged only with
  `DEBUG_TRACE=1` to avoid storing sensitive text by default.
- **Production:** self-hosted Langfuse (prompts stay in-house) or LangSmith for trace trees, prompt
  versioning and dashboards.
- **Interview:** "Every answer is traceable to its LLM and tool calls by request id, with cost, latency and faithfulness aggregated; I'd add Langfuse for trace trees in production."

### ADR-38 Wikidata claim edges (whitelisted, penalised)
- **Problem:** news assumes background facts it never states (Xilinx is an AMD subsidiary), so the
  graph misses links and multi-hop paths break.
- **Decision:** during graph rebuild, add edges from cached Wikidata claims — only P749, P355, P127,
  P112, P159 — and only between entities already in the graph. No extra API calls (same
  `EntityData` response).
- **Guards:** P17 country excluded (hub shortcuts); Wikidata-only edges get path cost 0.6 and ×0.5
  edge score so news evidence ranks first; cited as "Wikidata"; drawn dashed; never create nodes.
- **Trade-off:** no article evidence behind these edges, and Wikidata can lag recent news (e.g. a
  fresh acquisition) — hence the penalty and explicit labelling.
- **Interview:** "Wikidata fills the background links journalists assume, but I keep them labelled and down-weighted so news evidence always leads."

### ADR-39 Ingestion-time event store (timeline) instead of query-time timeline or topic summaries
- **Problem:** a query-time timeline only sees the ~12 chunks retrieved per task, so at scale it
  misses most events (100k chunks on one entity → top-30 search sees 0.03%). Atlas-style topics with
  growing summaries rewrite themselves on every article, grow without bound, lose detail, and are hard
  to cite.
- **Decision:** extract dated events **in the same per-chunk LLM call** as entities (no extra calls),
  merge reports of the same happening across outlets at ingestion (entity overlap + date window +
  cosine ≥ 0.85), store `events` / `event_entities` / `event_sources`, precompute date conflicts, and
  query with `timeline_search` (entity + date index, ranked by importance × article count).
  No topics and no summaries — events are append-only.
- **Graph vs events:** edges = timeless structure (who is connected, how strongly); events = story
  (what happened, when, in what order, with many participants). Both share entity nodes — an
  event-centric / temporal knowledge graph.
- **Trade-offs:** 3 tables + merge logic at ingestion; deletes must recompute events; event quality
  depends on extraction. Non-temporal questions (what/why/how-connected) don't benefit.
- **Scale:** same query on Postgres with indexes/partitioning handles millions of events in ms; the real
  cost at 20 GB is LLM extraction itself (use small/local models, batching, incremental ingestion).
- **Interview:** "Graph for structure, events for the story, chunks for proof. Moving event extraction to ingestion makes temporal answers complete instead of limited by search."

