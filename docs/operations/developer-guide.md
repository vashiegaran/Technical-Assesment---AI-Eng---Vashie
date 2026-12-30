# Developer guide

Operational detail for running, configuring and extending the system. For the overview, see the [project README](../../README.md).

## 1. Setup

Requirements: Node.js 20 or newer, and Python 3.11 or newer (3.12 recommended).

### Option A: npm (recommended)

```sh
npm install
npm run dev
```

`npm install` runs [scripts/setup.mjs](../../scripts/setup.mjs), which:

1. copies `.env.example` to `.env` if `.env` does not exist;
2. installs the web dependencies (`npm install --prefix web`);
3. creates `api/.venv` and installs [api/requirements.txt](../../api/requirements.txt). The first run downloads several hundred MB;
4. restores the committed dataset snapshot from `seed/` if one exists and `data/app.db` does not (section 13).

`npm run dev` runs [scripts/dev.mjs](../../scripts/dev.mjs), which starts the API on port 8000 and the dashboard on port 3000. Ctrl+C stops both. Set `FRONTEND_PORT=3100` to use port 3100; the API only accepts browser origins on ports 3000 and 3100.

Set `SKIP_API_SETUP=1` to skip the Python step during `npm install`.

### Option B: Windows launcher

After a manual setup (below), `.\start-dev.ps1` starts both services. Use `-FrontendPort 3100` for port 3100. It refuses to start if a port is busy.

### Option C: manual

```powershell
py -3.12 -m venv api\.venv
.\api\.venv\Scripts\Activate.ps1
python -m pip install -r api/requirements.txt
npm install --prefix web
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --env-file .env
npm run dev --prefix web
```

Use exactly one API process, with no extra Uvicorn workers: coordination is process-local and the local Qdrant index allows one client.

### Readiness

Open `http://localhost:3000`. The first start downloads the embedding and reranker models. Check `GET /api/health` and wait for `ingestion.ready: true` before asking questions or searching; until then, search endpoints return 503. `ingestion.error` reports a failed worker and degrades the top-level status. `queue` reports article counts and `wikidata` reports the enrichment queue.

Before it is ready, the worker opens the index, recovers interrupted work and pending deletions, rebuilds the graph, backfills eligible summaries and refreshes the derived search snapshot.

## 2. Configuration

### Providers and keys

Put keys in the root `.env` (ignored by Git):

```
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GEMINI_API_KEY=
```

With no key, the app runs in **mock mode**: retrieval, graph and views are real; only text generation is replaced by deterministic output. On first database initialisation the first non-empty key in the order OpenAI, Anthropic, Gemini selects the provider; OpenAI defaults to `gpt-4o-mini` for both model roles.

Keys are read from the environment only and never stored in SQLite. Restart the API after changing `.env`. Never put a real key in `.env.example`, source files, commits or screenshots. If a key has been exposed, revoke it with the provider.

### Settings

The Settings page and `GET`/`PUT /api/settings` change these stored values:

| Key | Meaning | Allowed |
|---|---|---|
| `llm_provider` | Active provider | `mock`, or a provider whose key is in the environment |
| `llm_model` | Strong model (planner, writer) | 1 to 100 characters |
| `llm_model_fast` | Fast model (intent, research steps, reviewer) | 1 to 100 characters |
| `top_k` | Sources selected for simple answers | 1 to 20 |
| `graph_hops` | Maximum hops for graph search | 1 to 3 |
| `use_wikidata` | Wikidata enrichment worker | `true` / `false` |
| `use_reranker` | Cross-encoder reranking | `true` / `false` |

Switching provider resets any model you did not also change to that provider's defaults. Unknown keys and out-of-range values return 422. LLM calls can send document and question text to the provider and incur charges.

## 3. Docker (Windows, macOS and Linux)

Install Docker Desktop on Windows or macOS, or Docker Engine plus the Compose v2 plugin on Linux. Start Docker, open a terminal in the repository root, then run the same commands on all three platforms:

```sh
docker compose up --build -d
docker compose logs -f
docker compose down
```

Open `http://localhost:3000`; the API health check is `http://localhost:8000/api/health`. The provider keys are optional; with none configured, the API uses mock mode. To use a real provider, set `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` in the shell before `docker compose up`, or define it in a root `.env` file. Do not commit `.env`.

The first build installs the application dependencies; first API startup also downloads local embedding models and may take several minutes. Ports 3000 and 8000 must be available. `docker compose down` preserves the volumes containing the database, uploads, vector index, logs and model cache. Docker data is separate from the local `data/` folder. No seed snapshot is included, so upload documents after startup. Do not add `-v` to `docker compose down` unless you intend to delete the persisted volumes.

The Windows-only `docker.ps1` helper is optional; it creates `.env` from `.env.example` when missing and accepts `start`, `stop`, `status` and `logs` actions. The Compose commands above are the cross-platform path.

## 4. Security notes

The API has no authentication and is meant for a trusted local machine. CORS and an origin check on write requests restrict browsers to `localhost:3000` and `localhost:3100`; this is not authentication. The upload size check runs after multipart parsing and is not a request-body limit suitable for public deployment. Do not expose the ports to a network. File checks on uploads are preliminary and do not scan for malware.

## 5. Dashboard and uploads

Views: overview, documents, entities, force-directed graph, timeline, chat, history, evaluation, how it works and settings. The how-it-works view is static content in `web/app/views/flow-data.js`, rendered by `how-it-works.jsx`; update the data file when a pipeline stage changes (`web/tests/how-it-works.test.cjs` checks it for consistency and that every referenced source file exists). Open `/how-it-works?flow=chat` to link straight to the chatbot flow.

Uploads accept PDF, TXT, HTML, DOCX and XLSX up to 10 MiB and create `pending` articles that the worker processes one at a time. Word paragraphs and tables and visible spreadsheet sheets are extracted as text; spreadsheet formulas appear as formulas, not values; hidden sheets are skipped. Legacy DOC and XLS are not supported. There is no OCR for image-only PDFs.

Entities are linked to Wikidata by a separate worker (one entity at a time, at least two seconds apart). An entity is linked only when a Wikidata label or alias matches its name exactly; exact-name matching can still pick the wrong item for ambiguous names. Linked entities get the English Wikipedia summary and a Commons image or logo, which stays hosted by Wikimedia under its own licence. Results, including misses, are cached in SQLite. Entity names are sent to Wikidata, Wikipedia and Commons for this.

## 6. Document operations

- `GET /api/documents/{id}` returns metadata, the stored `summary` and `clean_text`.
- `GET /api/documents/{id}/original` downloads an owned upload as an attachment. It returns 404 when the file is missing, unowned or fails the path checks, and 409 while deletion is pending.
- `GET /api/documents` includes `ingestion_stage` (`preparing`, `deduplicating`, `chunking`, `extracting`, `indexing`, `saving`) and `deletion_requested`. A failed document keeps its last stage; error messages are sanitised.
- `POST /api/documents/{id}/retry` returns 202 and queues a failed document with no committed chunks. **Retry can call the configured provider again and incur charges.**
- `DELETE /api/documents/{id}` returns 202 and records a durable intent. The worker removes vectors, document evidence and the owned upload, reconciles events and rebuilds graph metrics, then removes the row. Entities with no remaining evidence are retained. Migrated files are treated as unowned and kept.

Both operations return 404 for an unknown id, 409 for a conflicting operation and 503 when the worker is unavailable. They are coordinated within a single API process only. SQLite, files and Qdrant cannot be committed atomically, so intermediate cleanup states can be visible; if the worker stops on a cleanup error, fix the cause and restart the API.

## 7. Summaries, timeline and search

- Article summaries are generated during ingestion. In mock mode they are the first three sentences (up to 1,000 characters). With a provider, the worker summarises chunks and combines them. Summaries are generated text, not verified facts.
- At startup, completed articles with no summary get a local extractive backfill (no LLM or network call).
- Entity and community summaries are deterministic extractive records (at most five mentions and five relationships per entity; ten and ten per community; descriptions capped at 500 characters). `GET /api/graph/entities/{id}/summary` returns an entity summary; community summaries are in `GET /api/graph`.
- `GET /api/events` supplies the timeline with `start_date`, `end_date`, `search`, `entity_id` and `article_id` filters. Results are newest first; `limit` defaults to 20 (maximum 100).
- `GET /api/search/chunks?q=` and `GET /api/search/derived?q=` search chunks and derived records (`kind`: `article_summary`, `entity`, `event`, `community`). `mode` is `dense` (default) or `sparse`; `limit` defaults to 10 (maximum 100); queries must be non-blank and at most 2,000 characters.
- The derived snapshot is capped at 1,024 records and 2,000,000 bytes of text and provenance. Exceeding a cap fails the refresh and can make derived search unavailable. These limits bound scalability.

## 8. Ingestion details and limits

The worker claims `pending` rows, prepares text and reserves the cleaned-text hash (duplicates and invalid documents become `failed`), then chunks it. **Article summarisation and per-chunk graph extraction run concurrently** because both read the same chunks and neither depends on the other's output. The worker waits for both to succeed before it upserts vectors and commits chunks, summary, graph evidence and `completed` to SQLite. A failure in either branch fails the article and triggers vector cleanup. A graph metrics rebuild follows each completed article; Leiden communities are also rebuilt at worker start and after deletion.

- Mock mode matches only known entity names and aliases plus a small built-in list. Same-sentence matches become low-confidence `RELATED_TO` co-occurrence edges (0.4), not verified relationships. It extracts no events.
- With a real model, events need a supported date and resolved participants. Date parsing handles ISO and English dates and a few relative expressions anchored to the publication date. Events merge only for explicit dates with the same precision, normalised wording and the same participants, so reports of one event can remain separate.
- Relationship types are an open vocabulary chosen by the model (for example `INVEST`, `INVESTS_IN` and `INVESTMENT` all occur).
- On ordinary failure the worker deletes that article's vectors and marks it failed. On startup it cleans vectors and resets interrupted `processing` rows to `pending`. Cleanup can fail and crashes can leave orphaned vectors.
- First use downloads the FastEmbed models and the `tiktoken` `cl100k_base` encoding.

## 9. LLM wrapper and logs

`create_client(settings)` returns `(client, warning)`; a provider without a key yields a mock client and a warning. `ProviderClient` offers `json`, `text` and `stream`. Structured responses are validated with Pydantic and get one repair call; transient failures get up to three attempts; a stream is never retried after text has been delivered. `UsageLedger` and `usage_scope` in [api/llm/usage.py](../../api/llm/usage.py) collect per-call usage.

Logs are under `data/logs/` and ignored by Git:

- `llm_calls.jsonl` has call metadata only (no prompts, responses or keys).
- `llm_errors.jsonl` records failed ingestion extractions, including up to 65,536 characters of the model response. It can contain document text; protect it like the documents. Both rotate at 10 MiB with three backups.

The price table is empty, so costs are `null`. Model identifiers are defaults, not verified availability. The OpenAI adapter was tested with a mock HTTP transport; Anthropic and Gemini adapters were tested with SDK-shaped doubles, and live calls to them are unverified.

## 10. Tests

```powershell
& '.\api\.venv\Scripts\python.exe' -m unittest discover -s api/tests
```

The API suite is offline: the LLM is mocked and temporary databases are used. Frontend tests are in `web/tests`; `tests/start-dev.tests.ps1` covers the Windows launcher.

To run only the schema tests: `python -m unittest discover -s api/tests -p "test_schema.py" -v`.

## 11. Evaluating the agents

`scripts/agent_eval.py` runs the fixed evaluation prompt from [12_TEST_RESULTS.md](../evaluation/12_TEST_RESULTS.md) against a running API and records metrics (live provider calls):

```powershell
python scripts/agent_eval.py run --label my-change --runs 3
python scripts/agent_eval.py compare baseline my-change
```

Each answer can also be scored from the Evaluation page or with `POST /api/messages/{id}/evaluation` (relevance, completeness, answer similarity and context relevance).

## 12. Source layout

```text
api/
  main.py, chat.py, dashboard.py   FastAPI routes
  config.py, db.py, schema.sql     Configuration and SQLite
  ingest/                          Worker, extraction, chunking, graph persistence
  graph/                           Graph store, PageRank, Leiden, summaries
  tools/                           Retrieval tools used by the agents
  agents/                          LangGraph workflow, research engine, budget
  llm/                             Provider clients, mock, usage and call log
  tests/                           Offline unit and integration tests
web/                               Next.js dashboard
scripts/                           setup.mjs, dev.mjs, seed.py, agent_eval.py
docs/                              This documentation
```

## 13. Seed dataset

`data/` is gitignored, so a fresh clone would start empty (and in mock mode an empty database gives an empty graph). The snapshot in `seed/` fixes that: after ingesting your documents, export them once and commit the result.

```powershell
# 1. stop the API, then:
& '.\api\.venv\Scripts\python.exe' scripts/seed.py export
# 2. commit seed/
```

Export copies the database, the vector index and the uploaded originals into `seed/`. It refuses to run while the API is up, and refuses if any article is not `completed` (retry or delete failed ones first). It leaves out chat history and the `settings` table, so a fresh clone picks its provider from its own `.env` (mock with no key), and it makes upload paths relative.

`npm install` runs `scripts/seed.py restore --if-empty`, which copies the snapshot into `data/` and rewrites upload paths, but only when `data/app.db` does not exist. To restore by hand, move your `data/` folder aside and run `python scripts/seed.py restore`.

The snapshot holds vectors made with the embedding models in [api/requirements.txt](../../api/requirements.txt) (`bge-small`, `bm25`). Re-export after changing models or the schema version. Not wired into Docker yet: the API image does not copy `seed/`.
