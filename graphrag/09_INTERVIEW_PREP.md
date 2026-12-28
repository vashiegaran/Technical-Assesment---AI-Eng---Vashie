# 09 — Interview Prep: Edge Cases, Current Handling, Improvements

> These tables describe the **target** Tier 1 + Tier 2 behavior (`00` §6), not a claim that
> every feature is already implemented. Check the project README for current implementation
> status. "Improve" = Tier 3 or production roadmap.
> Answer pattern: **what happens → why that's acceptable here → how I'd improve it and the trade-off.**

---

## 1. Ingestion

| Edge case | How the system handles it (built) | How to improve (trade-off) |
|---|---|---|
| Same file uploaded twice | SHA-256 of cleaned text → **409 Duplicate** | — |
| Same story from different outlets (near-duplicate) | Both ingested; their **events merge** into one event with many sources at ingestion; MMR removes repeats at question time | Embedding similarity > 0.95 at ingestion (risk: dropping articles with small but important differences) |
| Very short / empty / junk document | Quality gate: < 200 chars or < 50 words → `failed` with reason | Smarter quality scoring (Atlas `ingest.quality.ts` style) |
| Scanned PDF (image only) | No extractable text → `failed: "No extractable text"` | OCR (Tesseract) — slower, more dependencies |
| Huge document | Chunked normally; ingestion takes longer (one LLM call per chunk) | Batch chunks per LLM call; cap chunks per doc (risk: missing content) |
| Editing a document | Delete-and-reingest: remove chunks, vectors, orphan entities → re-run | Versioning (more tables and complexity; not needed for 30 docs) |
| Server restarts mid-ingestion | Startup recovery: `processing` → `pending`, worker re-runs it | Durable workflow (Inngest/Temporal) to resume per step (another server) |
| Many uploads at once | Bounded parallel document preparation is implemented; the upload queue and concurrent indexing are not yet implemented | Add fenced job ownership and recovery, then move to durable workers and Postgres as load grows |
| LLM extraction fails for one chunk | LLM retries (tenacity); article fails cleanly if it still fails; retry endpoint | Skip the chunk and continue (partial graph vs. clean failure) |
| No API key | Mock extraction: gazetteer + co-occurrence edges (low confidence) | Committed `app.db` is built with a real LLM so the demo is still good |
| Copyrighted news in a public repo | Prefer government docs, press releases, open licences; store excerpts otherwise | Fetch-at-runtime script (breaks offline demo) |

## 2. Knowledge graph

| Edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| "OpenAI" vs "Open AI" vs "OpenAI Inc." | Normalization (lowercase, strip suffixes) + aliases + Wikidata QID match | Embedding-based entity merging (risk: wrong merges) |
| Ambiguous name ("Apple" fruit vs company) | Local matching rejects conflicting types, QIDs or multiple candidates; Wikidata lookup is planned | Human review for ambiguous candidates and conflicting evidence |
| Entity not in Wikidata (new startup, "GPT-5") | Kept as a local entity (`wikidata_id = NULL`) | — |
| Wikidata down / offline | Skipped, ingestion continues; cache makes demo offline-safe | — |
| LLM hallucinates a relationship | Confidence score + evidence chunk per edge; low-confidence edges rank lower; verifier checks answers against chunks | Second-pass validation of edges (cost) or confidence threshold for storage |
| Same fact from 87 chunks | Aggregated into **one edge**: `weight` 87, `article_count`, mean confidence, sample evidence | — |
| Relationship direction wrong | Path search uses an undirected view for reachability; original direction shown | Direction normalisation per relation type |
| Relative dates ("last month") | Resolved against the **article's publish date**, not today | — |
| Disconnected graph (unrelated articles) | Dataset chosen as one connected storyline (AI chips + Malaysia) | — |
| Louvain gives badly connected communities | Leiden used (guarantees connected); benchmark in README | Hierarchical Leiden for very large graphs |
| News never states a background fact ("Xilinx is part of AMD") | Wikidata claim edges (whitelisted, from cached data) connect existing entities; cited as Wikidata, down-weighted in paths | More properties with per-property trust; freshness checks vs recent news |
| Wikidata fact is outdated (recent acquisition) | Wikidata edges are penalised and labelled; news edges rank first | Prefer newer news edge when they conflict; periodic cache refresh |

## 3. Retrieval

| Edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| Synonyms ("chip ban" vs "export controls") | Dense embeddings match meaning | — |
| Exact codes ("H20", "NSS", "Kulim") | BM25 sparse search inside hybrid | — |
| Question needs facts from 3 different articles | `path_search` connects them through the graph (multi-hop) | — |
| Reranker scores the middle hop of a path low | Path evidence is **pinned** in context selection | — |
| Same story repeated by many outlets | MMR picks varied chunks; max 3 per article | — |
| 1,000 relevant chunks | Each search keeps top 30 → ~12 to the LLM. Edge weights + community summaries summarise many articles. **Temporal questions read the event store, which covers every chunk** | More candidates, per-entity profiles, hierarchical summaries (cost/latency) |
| Relevant info ranked 31+ in a search | **Known limitation** — may be missed unless another task/path finds it | Query expansion, larger candidate pool, recall@k measurement |
| "Main themes?" (global question) | `community_search` over LLM-written community summaries | Hierarchical communities |
| Entity in question not found in graph | Vector entity linking fallback; else hybrid text only; simple path escalates to complex | — |
| Reranker fails | Falls back to RRF order | — |

## 4. Agent workflow

| Edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| "hi" / "thanks" | `chitchat` route, no retrieval | — |
| Simple question misclassified as simple but evidence weak | **Escalation**: too few good chunks → switch to complex path | — |
| Complex question | Planner → 1–4 tasks → parallel research → review → timeline → report → verify | — |
| Research finds too little | Checklist shows unmet items → review re-dispatches (≤ 2 rounds) → remaining gaps reported | More rounds (latency/cost) |
| Research loops forever | Hard budgets: 5 tool calls/task, 2 review rounds, request deadline (30 s / 90 s) | — |
| One research branch crashes | Other branches continue; finding marked "research failed" | — |
| Broad question ("Nvidia over 5 years") | Planner LLM splits into year-range tasks (≤ 4) | Density-aware slicing by news volume (Tier 3) |
| Not in knowledge base ("iPhone 18 price") | Answer says it's not covered; no fabrication | Web search with source policy (needs keys, breaks offline) |
| User makes a claim ("Nvidia was doing good…") | Rewrite turns it into a question with assumptions; report must evaluate claims, not agree | Dedicated claim detection + "evidence for/against" checklist (Tier 3) |
| Vague time ("long time ago", "recently") | No date filter; report states its assumption | Resolve to archive span / last 12 months of archive (Tier 3) |
| Conflicting dates across sources | Detected **at ingestion** when merging event reports; timeline shows both dates, majority chosen | — |
| Years with no events | Timeline reports the gap | One extra research round per gap year (Tier 3) |
| Answer contains unsupported claim | Verifier scores faithfulness, lists unsupported claims, UI badge | Auto-rewrite once (`answer_replace`) (Tier 3) |
| Prompt injection inside an article | Sources wrapped as untrusted data; prompts say never follow them; tools are read-only | Injection classifier on retrieved text |

## 5. Memory & follow-ups

| Edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| "What about AMD?" | Rewrite uses last 10 turns' **summaries** → standalone question; UI shows "Interpreted as" | — |
| "this", "it", "they" | Resolved by rewrite from history | — |
| Previous answer was wrong | Only summaries are passed; facts are always re-retrieved | — |
| 50+ turn conversation | Window of last 10 turns | Rolling conversation summary |
| Same question, different entity | Planner plans again | Plan reuse with entity swap (Tier 3) |
| Server restart mid-answer | Request fails; UI Retry button | LangGraph checkpointer (Redis/Postgres) to resume |

## 6. Scale, cost, latency

| Edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| Cost of multi-agent | Agents never read raw output; code filters to ~12 items; fast model for small steps; simple path first. ~$0.01 simple / ~$0.05 complex (measured in `metrics.cost_usd`) | Per-request tool cache, LLM-call/token caps (Tier 3) |
| Latency of complex questions (15–30 s) | Parallel research, streaming progress + tokens, first event < 1 s | Fewer sequential LLM calls; smaller models |
| Archive grows to 100k docs | Search stays ms; SQLite/NetworkX/Qdrant-local become limits | Postgres + pgvector or Qdrant server, Neo4j, Inngest workers |
| Many concurrent users | Single process, single writer | Multiple API instances, external DBs, queue workers |
| Huge tool results | Hard caps (30 candidates, 15 edges, snippets) | Paging + extractive compression (Tier 3) |

## 7. Reliability & ops

| Edge case | Handling (built) | Improve |
|---|---|---|
| LLM rate limit / timeout | Tenacity: 3 attempts, exponential backoff | Provider fallback chain |
| Invalid JSON from LLM | Pydantic validation → 1 repair call | — |
| Missing API key | Mock mode automatically; providers without keys disabled in Settings | — |
| Embedding model changed | `index_meta.json` mismatch → warning "run `npm run seed`" | Dual-index migration |
| Evaluator's machine | `npm install` builds venv; committed data; Docker alternative | Prebuilt Docker images |

### 7.1 Observability

| Question / edge case | Handling (built) | Improve (trade-off) |
|---|---|---|
| "Why was this answer slow?" | `metadata.metrics.node_timings` per answer; JSONL log shows each LLM/tool call with ms | Trace-tree UI (Langfuse/LangSmith) |
| "How much does a question cost?" | Per-answer `cost_usd`; `/api/metrics` avg cost per route | Budget alerts |
| "Why is this answer wrong?" | `request_id` links the answer to every LLM/tool call; sources + scores + faithfulness stored; prompts/responses with `DEBUG_TRACE=1` | Always-on prompt capture in a secured trace store |
| LLM failures / retries | JSONL `status` + `attempts`; `/api/metrics` error counts | Alerting on error rate |
| Quality drift over time | Avg faithfulness and escalation rate in `/api/metrics`; eval script re-runnable | Scheduled eval runs, regression dashboards |
| Sensitive text in logs | Prompts not logged by default; keys never logged; logs gitignored | Redaction, retention policies |

## 8. Security

| Edge case | Planned assessment handling |
|---|---|
| Malicious upload / path traversal | Extension + content sniff, 10 MB cap, uuid filenames |
| SQL injection | Parameterized SQL only |
| API key leakage | Env only; never stored or returned |
| XSS via article text | Markdown without raw HTML; no `dangerouslySetInnerHTML` |
| Prompt injection | Untrusted-source wrapping; read-only tools; validated tool args |

### 8.1 Document parsers and ingestion security

A document parser reads a file's format and extracts information the application can use. The
planned ingestion pipeline uses `pypdf` to extract text from PDF pages, `trafilatura` to extract
article text from HTML, and text decoding for TXT files. For example:

```text
PDF upload -> PDF parser -> extracted text -> chunks -> graph and search index
```

Extracting text instead of opening the file in a viewer or rendering it in a browser avoids
deliberately executing embedded PDF or HTML scripts. This reduces exposure to some active content,
but a parser is **not** a malware scanner or a security guarantee:

- A specially crafted document could exploit a parser or one of its dependencies.
- Parsing a small file can still require excessive CPU time or memory.
- Malware can be present without the parser detecting it.
- The extracted text can contain prompt-injection instructions. A parser extracts text; it does
	not reliably decide whether that text is an instruction attempting to manipulate the agent.
- A cleaned-text hash helps detect duplicates; it does not determine whether content is safe.

**Interview answer:**

> "For this assessment, I plan to extract document text without deliberately running embedded
> scripts. The planned upload checks include file type, content sniffing, a size limit, and
> generated filenames. I also plan to treat retrieved source text as untrusted and restrict tool
> behavior. These measures reduce some risk, but they do not detect malware or guarantee that a
> document is safe. For production, I would quarantine and scan uploads before parsing, keep
> parsers updated, run them with restricted permissions and resource limits, avoid automatically
> fetching document links, and test with malicious and malformed inputs. I would stop processing
> when a required scanner is unavailable rather than silently bypassing it."

**Current status:** Text preparation and PDF/HTML parser adapters have been implemented, but the
real PDF/HTML libraries have not yet been installed or integration-tested. Upload checks, ingestion
orchestration, and the agent's prompt-injection controls have not yet been implemented. Antivirus
scanning, quarantine, and parser isolation are
production recommendations, not features required for this assessment. Antivirus detection is
not complete protection and requires maintained signatures. An image-only PDF additionally needs
OCR to extract text; OCR is outside the current assessment scope.

---

## 9. Likely interview questions — short answers

**Why an ingestion-time event store instead of building timelines per question or topic summaries?**
A per-question timeline only sees the ~12 chunks retrieved, so it misses events. Topic summaries grow
without bound and lose detail on every rewrite. Events are small, append-only, dated facts extracted
in the same LLM call as entities, merged across outlets, and queried by entity + date with an index —
complete coverage, conflicts precomputed, milliseconds at question time, and it scales to 20 GB on
Postgres. Graph edges answer *who is connected*; events answer *what happened when*.

**Why GraphRAG instead of plain RAG?**
Vector search finds similar paragraphs; it can't connect facts across documents. The graph links
"export controls → Nvidia → YTL → Johor" from three different articles. My eval compares
vector-only vs GraphRAG vs agentic on the same questions.

**Why NetworkX, not Neo4j?**
Zero setup for a cloneable demo; PageRank, paths, communities built in. Neo4j when the graph
outgrows memory or needs concurrent writes.

**Why SQLite + Qdrant?**
SQLite = one committed file, source of truth. Qdrant local mode = native dense + BM25 hybrid with
RRF, no server. Production: Postgres + pgvector or Qdrant server.

**Why is only the research agent "agentic"?**
Autonomy only where the next step depends on what was found. Everything else is a structured LLM
call or code — cheaper, testable, predictable.

**How do you stop the agent looping or overspending?**
Checklist as stop rule, 5 tool calls per task, 2 review rounds, request deadline, fast models for
small steps.

**How do you prevent hallucination?**
Every claim must cite a source; the verifier checks claims against cited chunks and shows a
faithfulness score; the report says when the knowledge base doesn't cover something.

**What's the biggest limitation?**
Recall vs. context: each search keeps the top 30 candidates, so a detail ranked lower can be missed.
Mitigated by multiple focused searches, graph edge weights, and community summaries; I'd add
query expansion and precomputed entity profiles at larger scale.

**How does memory work?**
Each message stores a short summary (the rewritten question / a 1–2 sentence answer summary,
produced with no extra LLM call). Rewrite reads the last 10 turns' summaries to make follow-ups
standalone.

**Why no Inngest/Redis like Atlas?**
Ingestion is the only background job and one article is cheap to re-run. `articles.status` as a
queue and bounded workers are planned without an extra server, but safe claims, ownership,
restart recovery, and cross-store cleanup still need implementation. A durable workflow system
becomes more useful as volume and operational requirements grow.

**How would human review work for entity resolution in production?**
Use vector search to generate candidates, then route a calibrated middle band of similarity
scores to reviewers. Similarity is not a probability or proof of identity. Evaluate thresholds
against labelled examples and the cost of false merges versus missed matches; check types,
QIDs, names and context too. Conflicting evidence can require review regardless of score,
and low-confidence or no-candidate cases need an explicit separate policy. Neither vector
matching nor a review queue is implemented in this assessment component.

**What did you deliberately not build?**
Density-aware slicing, plan reuse, paging/compression, request-wide cost caps, verifier auto-rewrite. I
designed them, but 30 documents don't need them — documented with trade-offs.

**Why include MCP?**
It exposes the same bounded retrieval functions to compatible clients at `/mcp` inside FastAPI.
The agent calls those functions directly. Both paths share one Qdrant client and graph cache;
MCP is required scope, not an extra server. Demonstrate this only after its acceptance tests pass.

**Do you have LLM observability?**
Yes, lightweight. Every answer stores its route, per-node timings, tokens, cost, tools used, sources
and a faithfulness score, plus a `request_id`. A JSONL log records each LLM and tool call (model,
tokens, latency, status, retries). `/api/metrics` aggregates latency (avg/p95), cost per route,
faithfulness and errors, shown in Settings. In production I'd add self-hosted Langfuse or LangSmith
for trace trees and prompt versioning.

**What would you do with one more week?**
Measure recall@k and context budgets, add verifier auto-rewrite, per-entity profiles at ingestion,
and Postgres + Inngest for multi-user scale.
