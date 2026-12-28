# Tech News GraphRAG

An Agentic GraphRAG application covering the global AI chip supply chain and
Malaysia's semiconductor and AI ecosystem. The repository includes document
ingestion, dense+sparse retrieval, a local knowledge graph, and a streaming chat
workflow with specialist research agents for complex questions.

## Current Implementation

The API starts an in-process ingestion worker and a separate Wikidata enrichment
worker. The ingestion worker processes uploaded TXT, PDF, HTML, DOCX, and XLSX files serially,
preparing and deduplicating text, creating chunks,
indexing dense and sparse chunk vectors in local Qdrant, and persisting article
summaries, extracted entities, relationships, and eligible events in SQLite. A
graph rebuild updates PageRank and seeded Leiden community assignments after each
completed article. The dashboard can upload and inspect documents, display the
stored graph and event timeline, and search derived records. Chat uses a simple
retrieval path for focused questions and a LangGraph multi-agent path for complex
questions, with graph/document/timeline research, a Skeptic, Reviewer, citations,
and persisted conversation history.

This remains an assessment prototype. Derived search indexes article summaries and
extractive entity, event, and community records. No licensed 20–30 document seed
dataset or seed workflow is supplied, MCP is not implemented, settings management
is not implemented, and there is no replace-document endpoint.

- [api/schema.sql](api/schema.sql)
- [api/config.py](api/config.py)
- [api/db.py](api/db.py)
- [api/llm/client.py](api/llm/client.py)
- [api/ingest/prepare.py](api/ingest/prepare.py)
- [api/ingest/pipeline.py](api/ingest/pipeline.py)
- [api/ingest/batch.py](api/ingest/batch.py)
- [api/ingest/entities.py](api/ingest/entities.py)
- [api/requirements.txt](api/requirements.txt)
- [docs/ingestion-schema.md](docs/ingestion-schema.md)
- [api/tests/test_schema.py](api/tests/test_schema.py)
- [api/tests/test_db.py](api/tests/test_db.py)
- [graphrag/README.md](graphrag/README.md)

SQLite stores articles, chunks, graph evidence, communities, events, chat history,
and settings. An article's status is the processing queue. There are no article
versions, job tables, embedding-tracking tables, or triggers. Qdrant local mode
stores chunk vectors under the corresponding chunk IDs and a derived-record
snapshot; NetworkX rebuilds graph metrics from SQLite.

`content_hash` starts as `NULL`, must be unique when populated, and is required
before an article can be marked `completed`. Replacing content and rebuilding its
derived data are not currently exposed as an endpoint.

No application database or seed data is created by importing the modules or running tests.

Database initialization is explicit. It creates the database and missing settings,
enables WAL, and migrates recognized version 1, 2 and 3 schema variants to version 4
without resetting data. Other catalogs are rejected; even extra schema objects require
an explicit migration. Back up the database and uploaded files before upgrading.
The provider defaults use the first nonempty key in OpenAI, Anthropic, Gemini order,
or `mock` when no key is set. Model identifiers are configured defaults, not
verified provider availability. Keys are never saved in settings.

```python
from api.db import initialize_database, read_connection, write_transaction

initialize_database()
with read_connection() as connection:
	settings = connection.execute("SELECT key, value FROM settings").fetchall()
with write_transaction() as connection:
	connection.execute("UPDATE settings SET value = ? WHERE key = ?", ("10", "top_k"))
```

Initialize once during application startup before opening operational connections.
Write transactions share a process-wide lock; do not nest them or hold them during
network/model operations. This is a single-process coordination mechanism.

## Project Status

| Milestone | Status |
| --- | --- |
| Ingestion | Single background worker, text preparation, deduplication, chunking, article summaries, indexing and graph persistence implemented |
| Wikidata enrichment | Independent background worker; queued entity lookups do not block document ingestion |
| Graph | SQLite evidence, conservative event persistence, PageRank, Leiden communities and extractive graph summaries implemented |
| Dashboard and local API | Health, upload, document details, timeline, graph reads/search, streaming chat and conversation history implemented; settings backend unavailable |
| Conversational retrieval and agent | Implemented: simple path plus LangGraph specialist research for complex questions, citations, Skeptic/Reviewer, mock mode |
| MCP | Planned, not implemented |
| Dataset and seed workflow | Not assembled or implemented |
| Packaging | Docker Compose and Windows launcher implemented; root-level `npm install` / `npm run dev` assessment flow remains planned |

## Docker On Windows

Install and start [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/)
with Linux containers enabled, then clone or download this repository. Open
PowerShell in the repository folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\docker.ps1
```

Open http://localhost:3000. The API is available at http://localhost:8000/api/health.
The first build downloads container images and dependencies, and the ingestion
worker downloads embedding models on first startup. This requires internet access,
several GB of free disk space, and may take a while. The dashboard can be available
before `ingestion.ready` becomes `true`; check the health endpoint and container
logs if it does not become ready. Ports 3000 and 8000 must be available.

The script creates `.env` from `.env.example` only when it does not already
exist. With no provider keys, a new database uses mock mode; mock extraction is
limited and does not provide real LLM analysis. To use a provider, edit `.env`
locally before the first start. Never commit or share the keys. Existing databases
retain their chosen provider, so adding a key later does not switch mock mode.
LLM processing can send document contents to the provider and incur charges.
Wikidata enrichment also makes external requests when entities are queued.

For subsequent operations, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\docker.ps1 -Action status
powershell -ExecutionPolicy Bypass -File .\docker.ps1 -Action logs
powershell -ExecutionPolicy Bypass -File .\docker.ps1 -Action stop
```

Run the first command again to rebuild and start after code changes. Stopping
preserves the Docker volumes containing the database, uploads, vector index,
logs, and downloaded models. Do not remove the volumes if you need that data;
back them up before upgrading or moving to another laptop. Docker data is
separate from the local `data/` directory, and existing local data is not
automatically imported. Run only one API process against a given data volume.
This remains a local prototype without authentication; do not expose its ports
to a public network.

## Dashboard

The dashboard has overview, document, entity, force-directed graph, timeline, chat,
history, and settings views. Document details, graph, and timeline views read
stored data; the graph view can also search derived records. Chat, history and
settings show unavailable until their APIs are implemented. The graph renders
nodes and relationships produced by ingestion.

Entities are linked to Wikidata automatically by a worker separate from ingestion
(disable with the `use_wikidata` setting). It checks one entity at a time, so new
entities wait in SQLite while document ingestion continues. An
entity is linked only when a Wikidata result's label or alias exactly matches its
name; disambiguation pages are skipped. Linked entities get the English Wikipedia
summary and the item's Commons image, or its logo when there is no image. Entities
without a match show a "No Wikidata" warning; exact-name matching can still pick
the wrong item for ambiguous names. The document-derived description is kept
separately. Results, including misses, are cached in SQLite. Requests are paced at
least two seconds apart; queued entities are retried independently of ingestion.
`GET /api/health` reports the enrichment worker's `running`, `queued`, `linked`,
and `error` fields under `wikidata`.
Images remain hosted by Wikimedia and are subject
to their source licenses.

The upload control stores PDF, TXT, HTML, DOCX and XLSX files up to 10 MiB and creates pending
articles. The worker processes pending uploads one at a time; uploads can remain
pending while the worker starts, is busy, or has stopped. File checks are
preliminary and do not scan for malware.

Word paragraphs and tables and visible spreadsheet sheets are extracted as text.
Spreadsheet formulas are included as formulas, not calculated values; hidden
sheets are skipped. Legacy DOC and XLS files are not supported. The same text
quality checks apply to every format.

Document and community images can be loaded on demand from Wikimedia Commons
using the main entity associated with the document or community. The browser
sends the entity name or Wikidata ID to Commons when you select the image search control.
Name-based results are unverified and may not depict the intended entity; image
credits and license links are shown with results. Images are not stored locally.

The API has no authentication
and is intended only for a trusted local machine. CORS and browser-origin checks are
restricted to localhost ports 3000 and 3100; these are not authentication. The
application-level size check runs after multipart parsing and is not a request-body
limit suitable for public deployment. This prototype is not production-ready or
safe to expose publicly. Detailed job logs and full entity details are not implemented.

## Document Operations

`GET /api/documents/{id}` returns document metadata, stored `summary` and
`clean_text`; either may be unavailable. The dashboard displays summary and
extracted-text tabs. `GET /api/documents/{id}/original` downloads an owned upload
as an attachment, not an inline preview. It returns 404 if the original is missing,
unowned, or fails the upload path and file safety checks, and 409 while deletion
is pending. Migrated unowned files are not offered for download.

`GET /api/documents` includes `ingestion_stage` and the boolean
`deletion_requested`. Stages are `preparing`, `deduplicating`, `chunking`,
`extracting`, `indexing`, and `saving`, in that order. A failed document retains
its last stage; pending and completed documents report `null` (completion is
indicated by `status`). Error messages are sanitized.

`POST /api/documents/{id}/retry` returns 202 and queues a failed document, clearing
its error and stage. **Retry can send the document to the configured AI provider
again and incur paid LLM charges.** The dashboard asks for confirmation before retrying.

`DELETE /api/documents/{id}` returns 202 with `deletion_requested: true` for a
pending, failed, or completed document. It records a durable intent; poll the list
until the document disappears. The worker removes vectors, document evidence,
and the owned upload, reconciles affected events, and rebuilds graph metrics before
removing the row. Shared event evidence is retained. Entities without remaining
evidence are retained because their independent provenance is not tracked. Files
not explicitly marked as uniquely owned uploads are never removed. Migrated files
are conservatively treated as unowned and are retained. Failures leave the
intent visible and stop the worker with a sanitized health error; restart the API
after resolving the issue to resume cleanup. SQLite, files and Qdrant cannot be
committed atomically, so intermediate cleanup states can be visible until recovery.

Both operations return 404 for an unknown ID, 409 for processing or conflicting
operations (retry also requires a failed document with no committed chunks), and
503 when the worker is unavailable. Deletion and retry are coordinated only within
the supported single API process; do not run another worker or mutate its database,
uploads, or local Qdrant index concurrently.

## Summaries, Timeline And Search

New articles are summarized during ingestion. Mock mode uses up to the first
three sentences, capped at 1,000 characters, without an LLM call. With a real
provider, the worker summarizes chunks and combines their summaries; document
content is sent to the provider and processing can incur API charges. Summaries
are generated text, not independently verified facts or per-sentence citations.

At startup and derived-snapshot refresh, completed articles with missing or
blank summaries and nonblank stored clean text receive a deterministic local
backfill. It keeps existing summaries, skips deletion-requested articles, and
uses up to three sentences and 1,000 characters including the `Extractive summary:`
prefix. Backfill itself makes no LLM or network call, even when a real provider
is configured; embedding model downloads and other workers may still use the
network. Restart the API after updating the code to run startup backfill and
rebuild the derived index for existing data.

Entity and community summaries are deterministic extractive records built from
stored names, descriptions, mentions and relationships, not LLM analysis. The
entity summary endpoint is `GET /api/graph/entities/{id}/summary`; community
summaries are persisted during derived refresh and exposed by `GET /api/graph`.
Entity summaries select at most five mentions and five relationships; community
summaries select at most ten member mentions and ten internal relationships.
Descriptions are limited to 500 characters and have unknown provenance. Source
article and chunk IDs on individual mentions and relationships identify their
evidence; aggregate IDs are navigation aids, not citations for descriptions or
every claim or member. Relationships without a source chunk have no article
citation. Graph data and summaries may be incomplete, stale, or incorrect.

`GET /api/events` supplies the timeline with optional `start_date`, `end_date`,
`search`, `entity_id`, and `article_id` filters. Date filters include year- or
month-precision events whose date range overlaps the requested range. Results
are ordered by date descending; `limit` defaults to 20 and is capped at 100,
and `offset` is capped at 1,000,000. Each event includes at most 20 participants
and 20 sources with truncation flags; source excerpts are capped at 2,000
characters. The dashboard supports date and text filters and links source
evidence to document details. Extracted events and their sources are not
independent verification of a claim.

`GET /api/search/chunks?q=...` searches completed, non-deleted article chunks
and returns article and chunk IDs, position, text and score.
`GET /api/search/derived?q=...` returns kind, ID, text, provenance and score for
article summaries, entities, events and communities; optional `kind` selects
`article_summary`, `entity`, `event`, or `community`. Both accept `mode=dense`
(default) or `mode=sparse`, and `limit` defaults to 10 and is capped at 100.
Queries must be nonblank and at most 2,000 characters. These are separate search
modes, not a hybrid or conversational answer endpoint. Derived article-summary
provenance lists the article's chunks, not claim-level citations. Use the actual
source evidence to assess results; rankings and summaries are not guarantees.

The derived snapshot is capped at 1,024 records, 2,000,000 bytes of text and
serialized provenance combined, 100,000 characters per record, and 16,384
serialized characters of provenance per record. Sparse embeddings are capped at
4,096 values per record and 131,072 across a snapshot. Exceeding a budget fails
the refresh rather than silently dropping records and can make search unavailable.
These bounds and SQLite scans on search limit scalability.

With Node.js and Python 3.12 installed, create an isolated Python environment and
install the backend dependencies from the repository root:

```powershell
py -3.12 -m venv api\.venv
.\api\.venv\Scripts\Activate.ps1
python -m pip install -r api/requirements.txt
```

Create a root `.env` as described below, then start the backend in that environment:

On Windows, after installing the frontend dependencies once with
`npm install --prefix web`, start both services from the repository root:

```powershell
.\start-dev.ps1
```

The dashboard uses port 3000 by default; use `.\start-dev.ps1 -FrontendPort 3100`
to use port 3100. The script refuses to start if the selected dashboard port or
API port 8000 is occupied. Press Ctrl+C to stop the processes it started. If
PowerShell blocks local scripts, run `powershell -ExecutionPolicy Bypass -File .\start-dev.ps1`
for this invocation.

Alternatively, start the services in separate terminals:

```sh
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

In a separate terminal, install and start the dashboard:

```sh
npm install --prefix web
npm run dev --prefix web
```

Open `http://localhost:3000`. Use exactly one API process, without multiple Uvicorn
workers or another process accessing the local index: coordination is process-local.
Startup initializes or validates `data/app.db`, then starts the worker. Check
`GET /api/health`: `ingestion.running`, `starting`, `ready`, and `error` report
ingestion-worker state, `queue` reports article counts, and `wikidata` reports
the independent enrichment queue. An ingestion error degrades health; an
initializing worker is not yet ready even if the top-level status is `ok`.
Before readiness, the worker opens the index, recovers interrupted work and
pending deletions, rebuilds the graph, backfills eligible summaries and refreshes
the derived snapshot. Search can return 503 while the worker is starting,
refreshing, stopping, or has failed. The first chunk search reconciles completed
chunks, including older index entries, and can be slower. Resolve any reported
worker error and restart the API for recovery; do not assume top-level `ok`
alone means search is ready.

## OpenAI Key

To configure a key locally, create a root `.env` file containing
`OPENAI_API_KEY=your-key-here`, replacing the placeholder with your own key in
the editor. For mock mode, use an empty `.env` and no provider keys in the
environment on first initialization. Do not put a real key in `.env.example`, source files, commits, chat,
or screenshots. `.env` is ignored by Git, but ignore rules do not protect files
already tracked or explicitly force-added. Check `git status` before committing.
Treat `.env` as a plaintext secret: restrict access to your user account and do
not share or upload it. An operating-system secret manager is preferable for
shared machines and production deployments.

Any API key that has been shared or exposed must be revoked or rotated with its
provider. Removing it from a file or conversation is not sufficient.

After installing the requirements (including `python-dotenv`), start the API with:

```sh
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

Restart the API after changing `.env`. On first database initialization, a
nonempty `OPENAI_API_KEY` selects OpenAI and uses `gpt-4o-mini` for both model
roles by default. An existing database retains its saved provider and model settings;
adding a key does not switch an existing `mock` configuration. The query API is
implemented; settings management is not, so provider/model changes require a fresh
database initialization or a direct local settings update. The key is not stored in
SQLite. LLM calls can incur charges and send request content to the provider during
document processing and chat answers. Starting the API alone does not make an OpenAI
call unless documents are pending or a user submits a question.

The default API address is `http://localhost:8000`; set `NEXT_PUBLIC_API_URL` before
starting the frontend to use a different local API. The root `npm install` and
`npm run dev` assessment workflow remains to be implemented.

## Ingestion Details And Limits

The worker claims `pending` rows, prepares text and reserves its cleaned-text hash;
duplicate and invalid documents become `failed`. It chunks the text, summarizes the
article and extracts graph data using the configured client, upserts chunk vectors,
and commits the chunks, summary, graph evidence, and `completed` status to SQLite. Extracted metadata may fill
missing author, publisher and publication date. Completed articles trigger a graph
metrics rebuild; community titles are generated from entity names, not summaries.
Leiden clusters are also rebuilt when the ingestion worker starts and after deletion.

Mock mode matches only existing entity names and aliases plus a small built-in list.
Same-sentence matches yield low-confidence `RELATED_TO` co-occurrence edges, not
verified relationships; mock mode does not extract events or discover arbitrary names.
Real-model events require supported dates and resolved participants. Date parsing is
limited to specific ISO and English dates and a few relative expressions anchored to
the publication date. Events merge only for explicit dates with the same precision,
normalized wording and exact participant set; relative-date events are not merged.
Different reports of the same event can therefore remain separate.

Files, SQLite, the local Qdrant index and graph processing remain local. With a real
provider, article chunks and context are sent to that provider for extraction. The
first use may download FastEmbed dense and sparse models and the `tiktoken`
`cl100k_base` encoding; downloads and provider calls require network access.
Entity names are sent to Wikidata, Wikipedia and Commons by the background worker
for automatic entity linking.

SQLite and Qdrant do not share an atomic transaction. On ordinary failure the
worker attempts to delete that article's vectors and mark it failed. On startup it
attempts to clean vectors and reset interrupted `processing` rows to `pending`, but
cleanup can fail, crashes can leave orphaned vectors, and committed chunks or an
uncertain row state can require manual recovery and stop the worker. Graph rebuilds
occur after the article commit and can also fail. Process-local guards are not
cross-process locks or complete fencing against external file or database changes.

The synthetic runner and worker suites passed 30 tests in the current local run.
They cover successful articles, graph evidence and simulated failure/recovery using
a fake index, mock extraction and an injected token counter. This is a result for
that setup, not evidence of production reliability, retrieval quality, or a guarantee
for real documents, embedding models, or provider responses.

Current implementation files (not the future application layout):

```text
api/
	config.py              Database paths and provider/settings defaults
	db.py                  Initialization, connections, and write transactions
	llm/                   Shared LLM client, usage/logging, and provider adapters
	ingest/                Serial worker, preparation, chunk indexing and graph ingestion
	requirements.txt       Current API, ingestion, index and LLM dependencies
	schema.sql              Table definitions and database constraints
	tests/
		test_schema.py        Tests of those definitions, not ingestion runtime code
		test_db.py            Database runtime tests using temporary files
		test_llm*.py          LLM wrapper and adapter tests, all offline
		test_ingest*.py       Text preparation and parser adapter tests
```

Read [graphrag/README.md](graphrag/README.md) for the specification index and
[graphrag/07_RUN_SECURITY_TESTING.md](graphrag/07_RUN_SECURITY_TESTING.md) section 2
for the target file layout and module responsibilities. Create modules as they
are implemented; do not treat the documented tree as existing code.

## Run Database Tests

Use Python 3.12 (3.11 is also supported by the planned stack). Install the current
dependencies in an isolated virtual environment, then run from the repository root:

```sh
python -m pip install -r api/requirements.txt
python -m unittest discover -s api/tests -v
```

The schema and database tests themselves use only the standard library. To run
only the schema tests:

```sh
python -m unittest discover -s api/tests -p "test_schema.py" -v
```

Run just the graph-related database constraints and cascades:

```sh
python -m unittest discover -s api/tests -p "test_schema.py" -k GraphSchemaTests -v
```

The `test_` prefix enables test discovery. `schema` identifies what is tested:
SQLite rules, not the extraction, worker, or embedding pipeline. The suite is
grouped into structure, articles, chunks, graph, events, conversations, and
settings/cache classes, with shared setup in the same file. Fixtures insert
sample SQL rows; they are not application ingestion functions. These tests
also work with the planned pytest runner once dependencies are installed.

## LLM Wrapper

The client uses the persisted provider and model settings and reads API keys only
from environment variables. `create_client(settings)` returns `(client, warning)`;
when a selected provider has no key, it returns a mock client and a warning.
Mock-mode workflow nodes must provide their own deterministic behavior; calling
the mock client directly raises an error. No API key entry screen exists yet.

`api.llm.client.ProviderClient` provides `json`, `text`, and `stream`. Structured
responses are validated with Pydantic and get one repair call on validation failure.
Transient failures get up to three attempts; a stream is never retried after text
has been delivered. The application will create a client per request and pass its
warning to response metadata when the API and agent are implemented.

Use `UsageLedger` with `usage_scope` from [api/llm/usage.py](api/llm/usage.py)
to collect per-call usage for a request. Propagate the context explicitly when
starting threads. The rotating JSONL call log contains metadata, not prompts,
responses, keys, or provider error messages. It is created only on a real client
call at `data/logs/llm_calls.jsonl` and ignored by Git. Failed ingestion extraction
validation also writes `data/logs/llm_errors.jsonl`, with the document ID, chunk
position, provider, model, field errors, and up to 65,536 characters of the model
response for each original or repair attempt. Prompts are not logged. The error
log can contain sensitive document-derived text; protect it like the source
documents. It is ignored by Git and rotates at 10 MiB with three backups. The
extraction prompt and response schema are in [api/ingest/graph_extract.py](api/ingest/graph_extract.py).
Tool-call logging and metrics endpoints belong to
later components and are not implemented yet.

The price table is intentionally empty until rates are verified; costs are `null`.
The current provider model IDs are unverified defaults. The installed OpenAI SDK
was tested with an in-process mock HTTP transport, not a live API. Anthropic and
Gemini adapters were tested with SDK-shaped doubles; their SDKs were unavailable
in the offline package cache, so SDK integration and all live calls remain unverified.

## Document Preparation

`prepare_document(path, media_type)` in [api/ingest/prepare.py](api/ingest/prepare.py)
extracts local TXT, PDF, HTML, DOCX, or XLSX, cleans the text, rejects empty or short documents,
and calculates a cleaned-text hash. TXT uses UTF-8 with a Windows-1252 fallback;
PDF uses `pypdf` and HTML uses `trafilatura`. Metadata is returned separately.

The preparation component itself does not validate uploads, scan for malware,
isolate parsers, or write to the database. The worker handles deduplication and
subsequent chunk and graph persistence. OCR for image-only PDFs is not included.

## Next Layers

Continue toward the documented target with dataset preparation, expanded entity linking,
conversational retrieval, MMR, adaptive research, and observability. Event persistence is
implemented only with the conservative matching and date limitations above.
The in-process `/mcp` endpoint is required Tier 1 scope and will share retrieval
functions and storage with the API. Other Tier 3 features remain deferred.

Follow the combined build order in
[graphrag/07_RUN_SECURITY_TESTING.md](graphrag/07_RUN_SECURITY_TESTING.md).
MCP and root npm entry points are planned, not implemented yet; Docker Compose
is available as described above.