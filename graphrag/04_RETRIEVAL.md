# 04 — RAG Retrieval (Query Engine Tools)

> These are **deterministic Python functions** (no LLM inside). The agent (`05`) decides which to
> call. Every tool returns typed results with sources so answers can be cited and verified.

## 1. Principles

- Retrieval is always **real** (local embeddings + local reranker), even in mock mode.
- Graph-first: find entities → walk graph → pull evidence chunks; hybrid text search fills gaps.
- Every piece of evidence carries a `Source` (what document, where, which scores).
- Tools are pure functions over SQLite / Qdrant / NetworkX; thread-safe via shared locks (`02` §4).

## 2. Shared types (`api/retrieval/types.py`)

```python
class Source(BaseModel):
    n: int | None = None                      # citation number, assigned in context selection
    type: Literal["archive", "wikipedia", "wikidata", "community"]
    chunk_id: str | None = None
    article_id: str | None = None
    community_id: int | None = None
    title: str
    url: str | None = None
    publisher: str | None = None
    published_at: str | None = None
    text: str                                 # full text server-side; API sends `snippet` (≤ 300 chars)
    scores: dict[str, float] = {}             # dense, bm25, rrf, graph, rerank

    @property
    def key(self) -> str:                     # stable id used by facts, checklists, verifier
        if self.type == "archive":
            return self.chunk_id
        if self.type == "community":
            return f"community:{self.community_id}"
        if self.type == "wikidata":           # one claim edge: title holds "Q1 P749 Q2"
            return f"wd:{self.title}"
        return f"wp:{self.title}"

class EntityRef(BaseModel):
    id: str
    name: str
    type: str
    description: str | None
    wikidata_id: str | None
    image_url: str | None
    pagerank: float
    community_id: int | None
    community_title: str | None
    match: Literal["exact", "alias", "vector"]
    match_score: float

class EdgeRef(BaseModel):
    source_id: str
    target_id: str
    source_name: str
    target_name: str
    types: list[str]
    description: str | None
    confidence: float
    weight: int                   # supporting relationship rows (chunks)
    article_count: int            # distinct articles among those chunks
    occurred_at: str | None
    chunk_ids: list[str]
    score: float

class PathResult(BaseModel):
    nodes: list[EntityRef]
    edges: list[EdgeRef]
    hops: int
    score: float

class EventRef(BaseModel):                # [Tier 2] from the event store
    id: str | None                        # None for Wikidata-date events
    date: str
    precision: Literal["day", "month", "year"]
    what: str
    who: list[str]
    importance: int
    source_count: int
    article_count: int
    conflicts: list[dict] | None
    source_keys: list[str]                # top 2 reporting chunks (or "wd:…" for Wikidata dates)

class Subgraph(BaseModel):
    nodes: list[EntityRef]
    edges: list[EdgeRef]
```

### 2.1 Example tool outputs (illustrative)

**`hybrid_search("What happened to Nvidia after April 2025?", date_from="2025-04")`** — text chunks:
```
[ {key: "c41", title: "Nvidia takes $5.5B H20 charge", publisher: "Reuters", published_at: "2025-05-28",
   text: "Nvidia said it will record a $5.5 billion charge after the US required licences...",
   scores: {rrf: 0.031}},
  {key: "c52", title: "Data centre revenue rises", publisher: "FT", published_at: "2025-08-27",
   text: "Despite China curbs, Nvidia's data centre revenue grew...", scores: {rrf: 0.029}},
  ... up to 30 ]
```

**`graph_search("Nvidia")`** — entity card + edges + the text behind the edges:
```
entity: {name: "Nvidia", type: COMPANY, wikidata_id: "Q182477", pagerank: 0.21, community_title: "AI chip supply chain"}
edges (by graph score):
  Nvidia —MANUFACTURED_BY→ TSMC           conf 0.95, weight 87, chunk_ids [c12, c19]
  US Export Controls —RESTRICTS→ Nvidia   conf 0.92, weight 42, chunk_ids [c40, c41]
  Nvidia —PARTNERED_WITH→ YTL             conf 0.90, weight 12, chunk_ids [c60]
  ... up to 15
evidence: c12 "TSMC manufactures Nvidia's H100 and Blackwell GPUs...", c40 "...", ...
```

**`path_search("US Export Controls", "Johor")`** — paths + evidence per hop:
```
path (score 0.42, 3 hops): US Export Controls —RESTRICTS→ Nvidia —PARTNERED_WITH→ YTL —OPERATES_IN→ Johor
evidence: c40 (hop 1), c60 (hop 2), c71 (hop 3)
```

**`community_search("What are the main themes?")`** — pre-written topic summaries:
```
[ {community_id: 1, title: "US–China chip restrictions", size: 14,
   text: "US export controls restrict Nvidia and AMD sales to China; ...", example_chunk: c40},
  {community_id: 2, title: "Malaysia data-centre build-out", size: 11, text: "...", example_chunk: c60} ]
```

**`wikipedia_lookup("Nvidia")`** — one external summary:
```
{type: "wikipedia", title: "Nvidia (Wikipedia)", url: "https://en.wikipedia.org/wiki/Nvidia",
 text: "Nvidia Corporation is an American technology company ... founded on April 5, 1993 ...",
 dates: {inception: "1993-04-05"}}
```

| Tool | Returns | Best for |
|---|---|---|
| `hybrid_search` | Text chunks | Specific facts in text, dated events |
| `graph_search` | Entity card + top edges + evidence chunks | Who is connected to whom, profiles |
| `path_search` | Paths + evidence per hop | Multi-hop "how does A affect B" |
| `community_search` | Topic summaries (+1 example chunk each) | Main themes / big picture |
| `wikipedia_lookup` | One external summary + Wikidata dates | Background missing from the archive |
| `timeline_search` **[T2]** | Dated events (merged across outlets) + counts per year + conflicts | What happened, when, in what order |

## 3. Embeddings

| Type | Model | Dims / limit | Used for |
|---|---|---|---|
| Dense | `BAAI/bge-small-en-v1.5` (fastembed) | 384, 512 tokens | Meaning: chunks, entities, community summaries, questions |
| Sparse | `Qdrant/bm25` (fastembed) | sparse | Exact keywords: "H20", "NSS", "Kulim" |
| Reranker | `Xenova/ms-marco-MiniLM-L-6-v2` (fastembed `TextCrossEncoder`) | pairwise | Precise relevance of top candidates |

- Chunks/entities: `passage_embed`. Questions/queries: `query_embed` (applies the model's query
  instruction where defined).
- All three models load once at startup (singleton `api/retrieval/models.py`) and are warmed up.
- **Why bge-small:** strong for size, fast on CPU, no API key → mock mode can embed questions
  against the committed index. Alternatives (documented in `08`): `bge-base` (better, slower),
  OpenAI `text-embedding-3-small` (needs key, breaks mock), `bge-m3` (Atlas; multilingual, heavier).
- **Graph embeddings (bonus):** entity vectors (`"{name} ({type}): {description}"`) power node
  similarity search in entity linking.

## 4. Entity linking: `link_entities(text, limit=5) -> list[EntityRef]`

1. **Exact/alias pass:** generate n-grams (1–5 words) from `text`, `normalize()` each (same function
   as ingestion), look up an in-memory dict `{normalized_name|alias: entity_id}` (refreshed after
   each graph rebuild). Longest match wins; overlapping shorter matches dropped.
2. **Vector pass:** `query_embed(text)` → Qdrant `entities` top 10; keep `score ≥ ENTITY_MIN_SCORE (0.65)`.
3. Merge (exact/alias first), dedupe by id, sort by `(match priority, match_score, pagerank)`, cap `limit`.

Used by: simple path, planner context, research tools that receive names.

## 5. `graph_search(entity: str, hops: int = graph_hops, query: str | None = None)`

Purpose: "Tell me about X" — node similarity → graph walk → evidence.

1. Resolve `entity` via `link_entities(entity, limit=1)`; none → return empty result + note.
2. Neighborhood: BFS on undirected view up to `hops` (cap 60 nodes, keep highest PageRank).
3. Score each edge in the neighborhood:
   ```
   edge_score = confidence × log(1 + weight) × (norm_pr[u] + norm_pr[v]) / 2
   (×0.5 if the edge's only source is Wikidata — background fact, not news evidence) [T2]
   norm_pr = pagerank / max_pagerank
   ```
   Keep top 15 edges (edges touching the focus entity get ×1.5 boost).
4. Evidence chunks: for each kept edge, up to 2 `chunk_ids` (highest confidence rows); plus chunks
   mentioning the focus entity (`chunk_entities`), ranked by dense similarity to `query or entity`,
   top 5.
5. Return:
   ```python
   class GraphSearchResult(BaseModel):
       entity: EntityRef | None
       edges: list[EdgeRef]
       evidence: list[Source]          # type="archive", scores.graph = edge_score or similarity
       subgraph: Subgraph
       note: str | None
   ```

## 6. `path_search(source: str, target: str, max_hops: int = 4, k: int = 3)`

Purpose: multi-hop — "How does A affect B (through C)?"

### 6.1 Steps
1. Resolve both names via `link_entities(name, limit=1)`; missing → empty + note naming the missing entity.
2. Undirected view `P` (§6.3). Candidate paths:
   `itertools.islice(nx.shortest_simple_paths(P, a, b, weight="cost"), 20)`; keep those with
   `hops ≤ max_hops`; take best `k` by path score.
3. Path score:
   ```
   path_score = mean(edge_score over path) / sqrt(hops)
   ```
4. Evidence: best 1–2 chunks per edge (highest confidence). **[T2]** A Wikidata-only edge has no chunk;
   its evidence is a `Source(type="wikidata", title="Q1 P749 Q2", url="https://www.wikidata.org/wiki/Q1",
   text="Xilinx — subsidiary of — AMD (Wikidata)")`. Each edge keeps its **original
   direction and types** for display ("Export Controls —RESTRICTS→ Nvidia").
5. If no path within `max_hops`: return the two neighborhoods' strongest shared community (if any)
   and `note="no path found"` (the agent may broaden or report the gap).

### 6.2 Return
```python
class PathSearchResult(BaseModel):
    source: EntityRef | None
    target: EntityRef | None
    paths: list[PathResult]
    evidence: list[Source]
    subgraph: Subgraph
    note: str | None
```

### 6.3 Undirected view for paths
Relationship direction from LLM extraction is not always meaningful for reachability. Build
`P = nx.Graph()` where for each pair (u, v) `cost = min(cost(u→v), cost(v→u))` and
`cost = 1.1 − confidence` (always positive; confident edges are cheaper). **[T2]** Wikidata-only edges use
a fixed `cost = 0.6` so they bridge gaps without becoming the cheapest route. Cache `P` with the graph.

## 7. `hybrid_search(query, limit=30, date_from=None, date_to=None, entity_ids=None, article_ids=None)`

Purpose: text retrieval (dense meaning + BM25 keywords), fused inside Qdrant.

```python
dense = dense_model.query_embed(query)
sparse = bm25_model.query_embed(query)

flt = build_filter(date_from, date_to, entity_ids, article_ids)
#  date range → FieldCondition("published_at", DatetimeRange(gte=..., lte=...))
#  article_ids → FieldCondition("article_id", MatchAny(any=[...]))
#  entity_ids → chunk ids from chunk_entities → HasIdCondition(has_id=[...])

res = client.query_points(
    collection_name="chunks",
    prefetch=[
        models.Prefetch(query=dense, using="dense", limit=limit, filter=flt),
        models.Prefetch(query=models.SparseVector(indices=sparse.indices, values=sparse.values),
                        using="bm25", limit=limit, filter=flt),
    ],
    query=models.FusionQuery(fusion=models.Fusion.RRF),
    limit=limit,
    with_payload=True,
)
```
Load chunk text from SQLite by id. Return `list[Source]` with `scores.rrf` and rank.

## 8. Fusion across retrievers (RRF)

Lists to fuse (each already ranked):
- `L_text`: `hybrid_search` result (dense + BM25 already fused by Qdrant)
- `L_graph`: evidence chunks from `graph_search` / `path_search`, ranked by edge score

```
RRF(chunk) = Σ_lists  w_list / (k + rank_in_list),   k = 60
w_text = 1.0, w_graph = 1.2   (graph evidence slightly preferred; tunable in config)
```
Dedupe by `chunk_id` (keep max individual scores in `scores`). Output top `RERANK_CANDIDATES = 30`.

Together this is **hybrid search = vector + keyword + graph** (bonus item).

### 8.1 How graph results go through reranking
The reranker (cross-encoder) only scores **text**. Graph output has two parts, handled differently:
```
GRAPH SEARCH / PATH SEARCH output
 ├─ EDGES (structure)      → ranked by graph score (confidence × log(1+weight) × PageRank, §5)
 │                           → top 15 go to the LLM as one-line text. NOT reranked.
 └─ EVIDENCE CHUNKS (text)  → L_graph → merged with hybrid chunks (RRF) → reranked like any chunk
                              → path evidence is PINNED in selection (§9.2) so the chain survives
HYBRID SEARCH output (text) → L_text ─┘
```
Why pin: the middle hop of a path (e.g. Nvidia → YTL for "export controls → Johor") may not mention
the question's words, so the reranker can score it low; without pinning the reasoning chain breaks.

### 8.2 What if 1,000 chunks all matter?
The reranker scores (question, chunk) pairs one by one: 30 pairs ≈ 0.1–0.3 s on CPU, 1,000 ≈
several seconds — and no LLM call could read 1,000 chunks well anyway. So candidates stay capped at
30 per search. Questions that depend on many documents are **broad** and use coverage tools instead:
graph edge weights (one edge = many articles), community summaries (written once at ingestion),
slicing by time/aspect (`05` §7.4), and MMR (one chunk per repeated story). The "reading of all
1,000" happens once during ingestion; question time reads summaries + a small, varied sample of
original text as proof.

## 9. Reranking + context selection: `select_context(query, candidates, pinned_chunk_ids, top_k, token_budget)`

### 9.1 Rerank
- If `use_reranker`: `scores = reranker.rerank(query, [c.text for c in candidates])` → set
  `scores.rerank`, sort descending.
- Drop candidates with `rerank < RERANK_MIN_SCORE (0.0, raw logit)` unless that leaves fewer than 3
  (then keep best 3).
- Reranker error or disabled → keep RRF order (log once).

### 9.2 Select
1. **Pin path evidence:** best evidence chunk of each edge on the top path(s) (`pinned_chunk_ids`)
   — guarantees the multi-hop chain is supported.
2. **Pin checklist coverage** **[Tier 2]**: research passes one evidence key per met checklist item in
   `pinned_chunk_ids` too, so coverage survives selection.
3. **Fill with MMR** (§9.3) from the remaining reranked candidates.
4. **Diversity cap:** max 3 chunks per article.
5. **Budget = ceiling, not target:** stop at `top_k` chunks or `token_budget` (per-step, §13).
   Drop **whole** low-ranked items; **never truncate a chunk mid-text** (breaks meaning and citations).
6. **Small-to-big expansion** **[Tier 3 — do not build]**: for the top 3 selected chunks, append neighbouring chunks
   (`position ± 1`, same article) to the same `Source.text` if budget remains (same citation `n`).
   Search stays precise on small chunks; the model gets surrounding context.
7. **Order ("lost in the middle" fix):** rank 1 first, rank 2 last, the rest in between.
8. Assign citation numbers `n = 1..N` in final order.

### 9.3 MMR (Maximal Marginal Relevance)
> **[Tier 2 — included in the combined build]** Implement with context selection, not as a later retrofit.
Picks results that are relevant **and** different from each other (many outlets repeat the same story).
```
relevance(c)  = rerank score min-max normalized to 0..1 (RRF score if reranker off)
next = argmax_c [ λ · relevance(c) − (1 − λ) · max_{s ∈ selected} cos(vec(c), vec(s)) ],  λ = 0.7
```
- Dense vectors: request `with_vectors=["dense"]` from Qdrant for candidates (or re-embed with
  `passage_embed`; candidates ≤ 30, cheap).
- Pinned items count as already selected.
- `MMR_LAMBDA` in config; `use_mmr` toggle only for eval (always on in app).

Returns `ContextPack(sources: list[Source], good_chunks: int, tokens: int)` where `good_chunks` =
count with `rerank ≥ GOOD_CHUNK_SCORE (2.0)` (or RRF top-5 if reranker off). Used for escalation
(`05` §6).

## 10. `community_search(query, limit=3)`
> **[Tier 2]** Requires LLM community summaries (`03` §8 step 4).

Purpose: global questions ("main themes", "overall trends").
1. `query_embed(query)` → cosine vs cached community summary embeddings (`03` §8 step 5).
2. Return top `limit` communities: `Source(type="community", community_id, title, text=summary)`
   plus, per community, 1 representative archive chunk (top chunk of its highest-PageRank entity)
   for grounding.

## 11. `wikipedia_lookup(name)` (external background)
> **[Tier 2]** Built together with Wikidata linking (shares `wikidata_cache`).

1. Resolve via `wikidata_cache` (same lookup as `03` §5; at query time mock/fast pick = first
   candidate whose description matches; real = fast LLM pick).
2. Need `payload.enwiki_title`; if `payload.wikipedia_summary` missing → `GET
   https://en.wikipedia.org/api/rest_v1/page/summary/{title}` (httpx, 10 s, same User-Agent) →
   store `extract` in payload.
3. Return `Source(type="wikipedia", title=f"{title} (Wikipedia)", url=page_url, text=extract)` with
   `dates` from `payload.dates` (structured Wikidata dates, used by the timeline without parsing).
4. Network failure and not cached → return `None` with note "Wikipedia unavailable".

Rules: Wikipedia is **background only**; reports must label it as external; never written into the
knowledge graph. No web search exists.

## 12. Retrieval modes (for eval and debugging)

| Mode | Steps |
|---|---|
| `vector_only` | dense Qdrant search only, no BM25, no graph, no rerank |
| `hybrid` | dense + BM25 (RRF) + rerank, no graph |
| `graphrag` | full simple path: entity linking + graph/path + hybrid + RRF + rerank |
| `agentic` | full agent (`05`) |

Expose via `POST /api/query` field `mode` (default `agentic`; others for eval only, documented).

## 13. Config constants (`api/config.py`)

| Name | Default |
|---|---|
| `CHUNK_TARGET_TOKENS` / `CHUNK_MAX_TOKENS` / `CHUNK_OVERLAP_TOKENS` / `CHUNK_MIN_TOKENS` | 300 / 350 / 50 / 40 |
| `ENTITY_MIN_SCORE` | 0.65 |
| `GRAPH_MAX_NEIGHBORHOOD_NODES` | 60 |
| `GRAPH_TOP_EDGES` | 15 |
| `PATH_MAX_HOPS` / `PATH_K` | 4 / 3 |
| `HYBRID_LIMIT` | 30 |
| `RRF_K` / `RRF_W_TEXT` / `RRF_W_GRAPH` | 60 / 1.0 / 1.2 |
| `RERANK_CANDIDATES` | 30 |
| `RERANK_MIN_SCORE` / `GOOD_CHUNK_SCORE` | 0.0 / 2.0 |
| `MAX_CHUNKS_PER_ARTICLE` | 3 |
| `MMR_LAMBDA` | 0.7 |
| `NEIGHBOR_EXPANSION_TOP` | 3 (selected chunks that get ±1 neighbours) |
| `CONTEXT_BUDGET_SIMPLE` | 4000 tokens (simple path answer input) |
| `CONTEXT_BUDGET_RESEARCH` | 3000 tokens (research finalize input, per task) |
| `REPORT_BUDGET` | 6000 tokens (facts + timeline into report) |
| `TOOL_MAX_TOKENS` | 1500 tokens (per tool result, §15) |
| `EVIDENCE_MAX_TOKENS` | 3000 tokens (research pool before compression, `05` §8.5) |
| `COMMUNITY_TOP` | 3 |
| `MAX_ANSWER_SOURCES` | 20 (`05` §13.1) |
| `MAX_VERIFY_CLAIMS` / verifier batch size | 25 / 8 (`05` §13.5) |

Thresholds are starting points; tune with eval (`07` §10) and record final values in README.

## 14. Evidence density: `evidence_density(entity_ids, date_from, date_to, bucket="year")`
> **[Tier 3 — do not build]** (also `graph_skeleton`).

Cheap signal for planning broad questions (`05` §7.4). For each bucket in the range, Qdrant
`count("chunks", filter=published_at in bucket AND id in chunks mentioning the entities, exact=True)`.
Returns `[{bucket: "2023", chunks: 210, articles: 48}]`. No LLM.

Also `graph_skeleton(entity, limit=10)`: top edges of the entity by `weight × confidence` with
article counts — a summary of everything the archive says about it, without reading chunks.

## 15. Tool output contract (size control)
> **Tier 1:** layers 1–2 (hard limits, rerank/cut) and the `ToolResult` shape with
> `truncated`/`total_available`. **[Tier 3 — do not build]:** layer 3 paging (`next_cursor`) and
> layer 4 extractive compression.

Every tool returns a bounded result:
```python
class ToolResult(BaseModel):
    items: list[Source]
    edges: list[EdgeRef] = []
    paths: list[PathResult] = []
    truncated: bool               # more results exist than returned
    total_available: int
    next_cursor: str | None       # opaque offset; agent may call again with cursor=
    tokens: int
    note: str | None = None
```
Layers, cheapest first (no LLM inside tools):
1. **Bound at source:** hard limits (candidates 30, edges 15, nodes 60, snippets 300 chars in API).
2. **Rank and cut:** rerank + MMR + per-article cap.
3. **Token budget + paging:** result ≤ `TOOL_MAX_TOKENS`; overflow → `truncated=true`, `next_cursor`.
4. **Extractive compression of a single long item:** if one `Source.text` > 600 tokens (e.g. long
   PDF section or neighbour-expanded text), keep only sentences with highest cosine similarity to
   the query (local dense model) until 600 tokens, original order preserved, `scores.compressed=1`.
   Original sentences → citations stay verifiable.

LLM summarization is **never** done inside tools — only in the agent (`05` §8.5), where the task
and checklist are known.

## 16. Retrieval tests

- Entity linking: "NVIDIA" and "Nvidia Corp" link to the same entity; vector pass finds
  "chip ban" → US export controls entity (fixture).
- `path_search` on a tiny fixture graph returns the expected path and respects `max_hops`.
- `hybrid_search` date filter excludes out-of-range chunks.
- RRF: chunk present in both lists outranks single-list chunks.
- Reranker disabled → order equals RRF order.
- Context selection: pinned path evidence always included; ≤ 3 chunks per article; budget respected.
- MMR: 5 near-duplicate chunks + 2 distinct chunks → top 3 contains both distinct chunks.
- Budget never truncates a chunk mid-text; order puts rank 1 first and rank 2 last.
- Tool result over `TOOL_MAX_TOKENS` → `truncated=true`, cursor returns the next page.
- Extractive compression keeps original sentences in original order.
- **[T2]** `timeline_search` returns all matching events (not limited by chunk search), ordered by
  importance, with correct per-year counts and stored conflicts.

## 17. `timeline_search(entities, date_from=None, date_to=None, query=None, limit=25)` **[Tier 2]**

Purpose: "what happened, when, in what order". Reads the **ingestion-time event store** (`03` §4.11),
so coverage is complete regardless of how many chunks exist — the top-30 chunk limit doesn't apply.

**Graph vs events:** graph edges answer *who is connected to whom* and merge time away
(`US Export Controls —RESTRICTS→ Nvidia`, 42 articles). Events keep time and order
(2022-10 A100 ban → 2023-10 H800 ban → 2025-04 H20 licence rule). Both link to the same entities.

Steps (code, no LLM):
1. Resolve `entities` with `link_entities` (names → ids).
2. SQL (indexed `event_entities(entity_id, event_id)` + `events(date)`):
   ```sql
   SELECT e.* FROM events e
   JOIN event_entities ee ON ee.event_id = e.id
   WHERE ee.entity_id IN (:ids)
     AND (:from IS NULL OR e.date >= :from) AND (:to IS NULL OR e.date <= :to)
   GROUP BY e.id
   ```
   Multiple entities: events involving **any** of them; events involving **all** rank higher.
3. Score: `importance × log(1 + article_count) × (1.5 if all query entities involved else 1)`.
   If `query` is given, multiply by `(0.5 + cosine(query, event))` using Qdrant `events` vectors.
4. Take top `limit`; then **sort the selection by date** for display.
5. Counts per year over **all** matches (not just the top `limit`) → coverage and gaps.
6. **[T2 with Wikidata]** Add Wikidata date events for the entities from `wikidata_cache.payload.dates`
   (e.g. "AMD founded" 1969-05-01) when inside the range, `source_keys = ["wd:…"]`.
7. Evidence: for each returned event, its top 2 `event_sources` chunks as archive `Source`s (for
   citations and the verifier).

Returns (bounded `ToolResult`):
```json
{
  "events": [
    {"date": "2023-10", "precision": "month", "what": "US bans exports of Nvidia A800/H800 to China",
     "who": ["US Commerce Department", "Nvidia", "China"], "importance": 90,
     "source_count": 14, "article_count": 11, "conflicts": null, "source_keys": ["c210", "c233"]},
    {"date": "2025-04", "precision": "month", "what": "US requires licences for Nvidia H20 exports to China",
     "who": ["US Commerce Department", "Nvidia"], "importance": 95,
     "source_count": 12, "article_count": 9,
     "conflicts": [{"date": "2025-03", "chunk_ids": ["c77"]}], "source_keys": ["c40", "c41"]}
  ],
  "counts_by_year": {"2022": 6, "2023": 11, "2024": 4, "2025": 15},
  "items": [ /* Sources for the source_keys */ ],
  "truncated": true, "total_available": 36, "tokens": 1200
}
```
The LLM sees events as one-line text: `2025-04 | US requires licences for Nvidia H20 exports to China | US Commerce, Nvidia | 9 articles | ⚠ one source says 2025-03`.

At scale (20 GB, millions of events) the same query runs on Postgres with the same indexes
(partition `events` by year); latency stays in the millisecond range.
- `wikipedia_lookup` offline with cache → returns cached; offline without cache → `None`.
