# 02 — Data Model

> SQLite = source of truth. Qdrant = vectors with the **same ids** as SQLite rows. NetworkX =
> in-memory copy of the graph rebuilt from SQLite. Do not add tables or columns without asking.

## 1. How the tables relate

```
articles  →  chunks  →  entities + relationships  →  communities
(upload)     (cut up)    (LLM reads each chunk)        (Leiden groups the entities)
                     ↘  events [T2]  (dated happenings, merged across outlets)
```

Three structures bridged by chunks and entities:
- **Documents:** `articles` → `chunks`
- **Knowledge graph (structure):** `communities` → `entities` ↔ `relationships`
- **Timeline (story) [T2]:** `events` ↔ `event_entities` (who) and `event_sources` (which chunks reported it)

```mermaid
erDiagram
    articles ||--o{ chunks : "split into"
    chunks ||--o{ chunk_entities : "mentions"
    entities ||--o{ chunk_entities : "mentioned in"
    entities ||--o{ relationships : "source"
    entities ||--o{ relationships : "target"
    chunks |o--o{ relationships : "evidence for"
    communities |o--o{ entities : "groups"
    events ||--o{ event_entities : "involves"
    entities ||--o{ event_entities : "takes part in"
    events ||--o{ event_sources : "reported by"
    chunks ||--o{ event_sources : "reports"
    conversations ||--o{ messages : "contains"
```

`wikidata_cache` and `settings` are standalone.

| Table | One row is | Example | Used for |
|---|---|---|---|
| `articles` | An uploaded/seeded file + its processing status | "Penang semiconductor cluster…" (MIDA) | Citations, dedup (`content_hash`), **job queue** (`status`) |
| `chunks` | ~300-token piece of an article | "AMD has operated in Penang since…" | Search unit (same id in Qdrant), evidence |
| `entities` | Named thing (graph **node**) | AMD (COMPANY, Wikidata QID) | Nodes, entity linking, PageRank, community |
| `relationships` | Fact between two entities (graph **edge**) | AMD → `OPERATES_IN` → Penang, conf 0.9, chunk C3 | Graph walks, paths, timeline (`occurred_at`), evidence |
| `chunk_entities` | "This chunk mentions this entity" | (C3, AMD) | Graph → text bridge; orphan cleanup |
| `communities` | Group of densely connected entities + label/summary | "Malaysia chip manufacturing" | Graph colors/filters; global questions |
| `events` **[T2]** | One dated happening, merged across all outlets that reported it | 2025-04 "US requires licences for H20 exports" (12 sources, 9 articles) | Timeline answers (`timeline_search`), what-happened-when |
| `event_entities` **[T2]** | "This event involves this entity" | (H20 rule, Nvidia) | Filter events by entity |
| `event_sources` **[T2]** | "This chunk reported this event, with this date" | (H20 rule, c40, "April 2025" → 2025-04) | Citations, source counts, date-conflict detection, cleanup |
| `wikidata_cache` | One Wikidata/Wikipedia lookup | "amd" → QID + description + Wikipedia summary | No repeat calls; offline demo |
| `conversations` | A chat session | "What is AMD and how…" | History page |
| `messages` | One user or assistant message | content + `summary` + metadata JSON | History, memory, per-answer metrics |
| `settings` | One config key | `llm_provider = mock` | Settings page |

### End-to-end example
*"How do US export controls affect data centres in Johor?"*
1. Entity linking (Qdrant `entities`) → *US Export Controls*, *Johor*.
2. NetworkX path over `relationships`: Export Controls → `RESTRICTS` → Nvidia → `SUPPLIES_TO` → YTL → `OPERATES_DATA_CENTRE_IN` → Johor.
3. Each edge's `chunk_id` → `chunks.text` = evidence.
4. `chunks.article_id` → `articles` title/url = citations.
5. Answer + metadata + summary saved to `messages`.

### Outside SQLite
| Where | What |
|---|---|
| Qdrant `chunks`, `entities`, `events` [T2] | Vectors, same ids as SQLite |
| NetworkX | In-memory graph from `entities` + `relationships` |
| `data/uploads/` | Original uploaded files (`articles.file_path`) |
| `data/raw/` | Seed dataset |
| `data/graph.json` | Exported node-link graph |
| `data/index_meta.json` | Embedding model names/dims used to build the index |

---

## 2. DDL (`api/schema.sql`)

```sql
PRAGMA foreign_keys = ON;

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS articles (
    id            TEXT PRIMARY KEY NOT NULL,       -- uuid4
    title         TEXT NOT NULL CHECK (length(trim(title)) > 0),
    url           TEXT,
    publisher     TEXT,
    author        TEXT,
    published_at  TEXT,                            -- ISO date if known
    media_type    TEXT NOT NULL CHECK (media_type IN ('application/pdf','text/plain','text/html')),
    file_path     TEXT NOT NULL,
    content_hash  TEXT UNIQUE CHECK (
        content_hash IS NULL OR (
            length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
        )
    ),
    clean_text    TEXT,
    summary       TEXT,                            -- 2–3 sentence article summary
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','processing','completed','failed')),
    error         TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (status <> 'completed' OR content_hash IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS chunks (
    id           TEXT PRIMARY KEY NOT NULL,        -- uuid4 = Qdrant point id
    article_id   TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL CHECK (position >= 0),
    text         TEXT NOT NULL,
    token_count  INTEGER NOT NULL CHECK (token_count > 0),
    UNIQUE (article_id, position)
);

CREATE TABLE IF NOT EXISTS communities (
    id       INTEGER PRIMARY KEY,
    title    TEXT,
    summary  TEXT,
    size     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS entities (
    id               TEXT PRIMARY KEY NOT NULL,    -- uuid4 = Qdrant point id
    name             TEXT NOT NULL,
    normalized_name  TEXT NOT NULL UNIQUE,
    type             TEXT NOT NULL CHECK (type IN
                     ('COMPANY','PERSON','PRODUCT','TECHNOLOGY','ORGANIZATION','LOCATION','EVENT','POLICY')),
    description      TEXT,
    wikidata_id      TEXT UNIQUE,                  -- NULL when no match
    aliases          TEXT,                         -- JSON array of strings
    image_url        TEXT,
    pagerank         REAL NOT NULL DEFAULT 0,
    community_id     INTEGER REFERENCES communities(id) ON DELETE SET NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS chunk_entities (
    chunk_id   TEXT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    entity_id  TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (chunk_id, entity_id)
);

CREATE TABLE IF NOT EXISTS relationships (
    id           TEXT PRIMARY KEY NOT NULL,
    source_id    TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    target_id    TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    type         TEXT NOT NULL,                    -- UPPER_SNAKE verb
    description  TEXT,                             -- one sentence
    confidence   REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    occurred_at  TEXT,                             -- ISO date of the event if stated (resolved vs article date)
    source       TEXT NOT NULL DEFAULT 'llm' CHECK (source IN ('llm','wikidata')),
    chunk_id     TEXT REFERENCES chunks(id) ON DELETE CASCADE,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (source_id <> target_id),
    CHECK (source = 'wikidata' OR chunk_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS events (                -- [Tier 2] ingestion-time timeline
    id             TEXT PRIMARY KEY NOT NULL,      -- uuid4 = Qdrant point id
    date           TEXT NOT NULL,                  -- ISO: YYYY, YYYY-MM or YYYY-MM-DD (most-supported date)
    precision      TEXT NOT NULL CHECK (precision IN ('day','month','year')),
    what           TEXT NOT NULL,                  -- ≤ 25 words, from the highest-importance report
    importance     INTEGER NOT NULL CHECK (importance BETWEEN 0 AND 100),  -- max over reports
    source_count   INTEGER NOT NULL DEFAULT 0,     -- reporting chunks
    article_count  INTEGER NOT NULL DEFAULT 0,     -- distinct reporting articles
    conflicts      TEXT,                           -- JSON [{date, precision, chunk_ids}] when reports disagree; NULL otherwise
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS event_entities (        -- [Tier 2]
    event_id   TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    entity_id  TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, entity_id)
);

CREATE TABLE IF NOT EXISTS event_sources (         -- [Tier 2]
    event_id       TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    chunk_id       TEXT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    date_text      TEXT,                           -- as written ("last March")
    reported_date  TEXT NOT NULL,                  -- normalized ISO date this source claims
    precision      TEXT NOT NULL CHECK (precision IN ('day','month','year')),
    what           TEXT NOT NULL,                  -- this source's wording
    importance     INTEGER NOT NULL,
    PRIMARY KEY (event_id, chunk_id)
);

CREATE TABLE IF NOT EXISTS wikidata_cache (
    query        TEXT PRIMARY KEY NOT NULL,        -- normalized search string
    wikidata_id  TEXT,                             -- NULL = searched, no match
    payload      TEXT,                             -- JSON: label, description, aliases, image_url, enwiki_title, wikipedia_summary, dates, claims
    fetched_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY NOT NULL,
    title       TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id               TEXT PRIMARY KEY NOT NULL,
    conversation_id  TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content          TEXT NOT NULL,                -- full text shown in UI
    summary          TEXT,                         -- user: standalone question; assistant: 1–2 sentence answer summary
    metadata         TEXT,                         -- JSON, see 05_AGENT_WORKFLOW §14
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY NOT NULL,
    value  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_articles_status        ON articles(status, created_at);
CREATE INDEX IF NOT EXISTS idx_chunks_article         ON chunks(article_id);
CREATE INDEX IF NOT EXISTS idx_chunk_entities_entity  ON chunk_entities(entity_id);
CREATE INDEX IF NOT EXISTS idx_rel_source             ON relationships(source_id);
CREATE INDEX IF NOT EXISTS idx_rel_target             ON relationships(target_id);
CREATE INDEX IF NOT EXISTS idx_rel_chunk              ON relationships(chunk_id);
CREATE INDEX IF NOT EXISTS idx_entities_community     ON entities(community_id);
CREATE INDEX IF NOT EXISTS idx_messages_conversation  ON messages(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_date            ON events(date);
CREATE INDEX IF NOT EXISTS idx_event_entities_entity  ON event_entities(entity_id, event_id);
CREATE INDEX IF NOT EXISTS idx_event_sources_chunk    ON event_sources(chunk_id);

PRAGMA user_version = 1;

COMMIT;
```

This is an idempotent fresh-database schema, not a migration from the earlier
version/job model. Text primary keys explicitly use `NOT NULL` because SQLite
does not imply it for ordinary `TEXT PRIMARY KEY` columns.

### Connection rules (`api/db.py`)
- `PRAGMA foreign_keys = ON` on **every** connection (SQLite default is OFF → cascades silently fail).
- `PRAGMA journal_mode = WAL` once at startup.
- `sqlite3.connect(..., check_same_thread=False)`, `row_factory = sqlite3.Row`.
- One process-wide `threading.Lock` for **writes** (worker + API share the DB).
- Every multi-statement write in a transaction (`with conn:`).
- Parameterized SQL only.

---

## 3. Data rules

- **Content hash lifecycle:** `content_hash` starts as `NULL` while text has not
    been extracted and cleaned. SQLite permits multiple `NULL` values under `UNIQUE`.
    Once calculated, it must be a unique 64-character lowercase SHA-256 hex digest.
    `completed` requires a non-null hash, enforced by a `CHECK`; failures before
    hashing may retain `NULL`. This constraint does not prove indexing has completed.
    Replacement resets the hash and derived text while setting the article to `pending`.
    Retrieval must use only completed articles and their evidence.
- **Edge weight is not stored.** Loading NetworkX aggregates `relationships` per
  `(source_id, target_id)`:
  `weight = count`, `confidence = mean`, `types = sorted set`, `chunk_ids = list`,
  `occurred_at = min non-null`, `sources = set('llm'|'wikidata')`,
  `article_count = distinct articles among chunk_ids`,
  `description = description of the highest-confidence row` (no LLM; edges are counted, not summarised).
- **Wikidata edges only connect entities that already exist** (Wikidata never creates nodes). They are
  rebuilt from cached claims on every graph rebuild (`03` §5.1) **[Tier 2]**.
- **Orphan rule:** entity with zero `chunk_entities` rows is deleted (cascades its Wikidata edges).
- **Event rules [T2]:** an event exists only while it has ≥ 1 `event_sources` row; deleting chunks
  cascades their `event_sources`, then affected events are recomputed (date, counts, conflicts, `what`)
  or deleted (and removed from Qdrant `events`). No topic tables and **no topic/rolling summaries** —
  events are append-only facts, never rewritten into growing summaries.
- **IDs:** `uuid4()` strings for articles, chunks, entities, relationships, conversations, messages
  (Qdrant requires UUID or unsigned int point ids).
- **Timestamps:** UTC ISO-8601 strings.
- **JSON columns** (`aliases`, `payload`, `metadata`): always valid JSON, written with `json.dumps`.
- **API keys never stored** in SQLite.

### Message `summary` rules
| Role | `content` | `summary` | Produced by |
|---|---|---|---|
| user | Original text typed | Standalone (rewritten) question | `rewrite` node (no extra call) |
| assistant | Full answer (markdown with `[n]` citations) | 1–2 sentence answer summary | `report` / `simple_answer` (same LLM call, `<<<SUMMARY>>>` marker) |

### Settings keys (validated by `/api/settings`)

| Key | Values | Default |
|---|---|---|
| `llm_provider` | `mock` `openai` `anthropic` `gemini` | first provider with env key, else `mock` |
| `llm_model` | string (strong model: planner, report) | provider default in `config.py` |
| `llm_model_fast` | string (rewrite, classify, extraction, checklist, verifier) | provider default in `config.py` |
| `top_k` | int 3–15 | 8 |
| `graph_hops` | int 1–3 | 2 |
| `use_wikidata` | `true` / `false` | `true` |
| `use_reranker` | `true` / `false` | `true` |

Provider choice is rejected (400) if its API key env var is missing.

---

## 4. Qdrant (local mode, `data/qdrant/`)

| Collection | Point id | Vectors | Payload | Payload indexes |
|---|---|---|---|---|
| `chunks` | `chunks.id` | `dense` 384 cosine; `bm25` sparse (IDF modifier) | `article_id`, `title`, `publisher`, `published_at` (RFC 3339), `position` | `article_id` keyword, `published_at` datetime |
| `entities` | `entities.id` | `dense` 384 cosine of `"{name} ({type}): {description}"` | `name`, `type`, `community_id` | `type` keyword |
| `events` **[T2]** | `events.id` | `dense` 384 cosine of `what` | `date` (RFC 3339, start of period), `entity_ids` | `date` datetime, `entity_ids` keyword |

```python
from qdrant_client import QdrantClient, models

client = QdrantClient(path="data/qdrant")

client.create_collection(
    "chunks",
    vectors_config={"dense": models.VectorParams(size=384, distance=models.Distance.COSINE)},
    sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
)
client.create_payload_index("chunks", "article_id", models.PayloadSchemaType.KEYWORD)
client.create_payload_index("chunks", "published_at", models.PayloadSchemaType.DATETIME)

client.create_collection(
    "entities",
    vectors_config={"dense": models.VectorParams(size=384, distance=models.Distance.COSINE)},
)
client.create_payload_index("entities", "type", models.PayloadSchemaType.KEYWORD)

# [Tier 2] events: used for duplicate-event matching at ingestion and semantic re-ranking at query time
client.create_collection(
    "events",
    vectors_config={"dense": models.VectorParams(size=384, distance=models.Distance.COSINE)},
)
client.create_payload_index("events", "date", models.PayloadSchemaType.DATETIME)
client.create_payload_index("events", "entity_ids", models.PayloadSchemaType.KEYWORD)
```

Rules:
- Local mode supports **one process**. Only the API process opens it. `npm run seed` must run
  with the API stopped (script checks and exits with a clear message if the lock is held).
- One shared `QdrantClient` instance; guard **all** calls with a `threading.Lock` (worker thread,
  request threads, and parallel research agents share it).
- `data/index_meta.json` = `{dense_model, sparse_model, reranker_model, dimensions, built_at}`.
  On startup compare with `config.py`; mismatch → log warning "run `npm run seed`".
- Communities are **not** a Qdrant collection; community summary embeddings are computed after
  each graph rebuild and cached in memory (≤ ~20 vectors).
