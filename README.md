# Tech News GraphRAG

A local research assistant for news about Malaysia's AI infrastructure, data centres and semiconductor industry. Upload documents, ask questions, inspect the knowledge graph and timeline, and review answers with citations.

## Run with Docker

Install and start Docker first:

- **Windows and macOS:** Docker Desktop
- **Linux:** Docker Engine and the Docker Compose plugin

From the repository folder, on any of these platforms:

```sh
docker compose up --build -d
```

Open [http://localhost:3000](http://localhost:3000). Stop the app with `docker compose down`. Follow startup logs with `docker compose logs -f`.

The first build and launch downloads packages and local embedding models and may take several minutes. Wait for [API health](http://localhost:8000/api/health) to report `ingestion.ready: true` before searching. The database, uploaded files, vector index and model cache persist in Docker volumes when you stop the app.

No API key is needed: without one, the app uses mock text generation while retrieval and graph processing run locally. To enable a real provider, create a root `.env` file with `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` before starting Compose. Provider calls can incur charges and send document and question text to that provider. Do not commit `.env`.

To switch from mock to OpenAI once Docker is running and the key is in `.env`:

1. If you added the key after starting Docker, recreate the API container with `docker compose up -d --force-recreate api`.
2. Open [http://localhost:3000](http://localhost:3000) and go to **Settings**.
3. Set **Provider** to `openai`.
4. Set **Primary model** and **Fast model** to `gpt-4o-mini` (with the hyphen).
5. Click **Save settings**.

The assessment dataset should be committed separately under `dataset/`:

```text
dataset/
	article-01.html
	article-02.html
	report-03.docx
	...
```

The assessment does not require a pre-built seed snapshot. After startup, open **Documents**, select the files from `dataset/`, and upload them. Wait until every document shows `completed` before asking questions. The upload control accepts PDF, TXT, HTML, DOCX and XLSX files up to **10 MiB per file**.

A dataset of about **200 MB total is acceptable**, but keep each file below 10 MiB for this application. GitHub also rejects normal Git files larger than 100 MB, so split oversized documents or use Git LFS. The dataset is separate from `data/`, which contains local runtime files and should not be committed.

## Assessment Overview

1. **Architecture:** The app has a Next.js dashboard, FastAPI API, SQLite, local Qdrant index, NetworkX graph and background ingestion worker. See the in-app [ingestion flow](http://localhost:3000/how-it-works?flow=ingestion) and [chat flow](http://localhost:3000/how-it-works?flow=chat) after starting it.
2. **Domain and sources:** Malaysia's semiconductor, AI and data-centre investment ecosystem; the intended corpus uses public company and Malaysian Investment Development Authority (MIDA) articles. The final dataset is not included yet.
3. **Knowledge graph:** Entities are nodes; sourced, confidence-scored relationships are edges. The graph uses PageRank and Leiden communities. Details are in [docs/design/02_DATA_MODEL.md](docs/design/02_DATA_MODEL.md).
4. **RAG design:** Dense and BM25 search are combined with graph and path retrieval, reranking and citation evidence. See [docs/design/04_RETRIEVAL.md](docs/design/04_RETRIEVAL.md).
5. **Agent workflow:** Intent routing and planning lead to parallel graph/document/timeline research. The Reviewer checks merged evidence and can delegate up to two focused follow-ups to the existing research agents in one bounded round; it then reviews the returned evidence before answer writing and citation verification. The step-by-step diagram is in the dashboard's **How it works** view.
6. **API:** FastAPI routes are listed at [http://localhost:8000/docs](http://localhost:8000/docs) when running.
7. **Setup:** The Docker Compose quickstart above runs on Windows, macOS and Linux. After starting, upload the committed `dataset/` files through **Documents**.
8. **Sample query:** "Did Google's or AWS's investment lead to more data-centre projects being approved by MIDA?" A sample run answered that the archive reports the investments and approvals but does not establish a causal link. Generated answers can be incomplete; check their citations.
9. **Challenges, learnings and design choices:**

	**Challenges**
	- **Quality versus speed:** More research and review can improve evidence coverage, but also increase LLM calls, cost and response time.
	- **Relationship extraction consistency:** The model can produce similar labels such as `INVEST`, `INVESTS_IN` and `INVESTMENT`, which makes graph analysis less consistent.

	**Learnings**
	- **Use budgets and stop rules:** Agentic workflows need limits for time, tokens, tool calls and research steps. More research does not automatically mean a better answer, so quality must be evaluated together with cost and latency.
	- **Keep graph signals separate:** PageRank measures the importance of individual entities, while Leiden groups densely connected entities. They answer different questions and should not be treated as the same signal.

	**Reasoning versus non-reasoning models**
	- Use reasoning for ambiguous questions, planning, comparisons, causal questions and multi-hop research where the next step depends on previous evidence.
	- Use a fast non-reasoning model, rules or ordinary code for intent labels, simple extraction, formatting, validation and deterministic checks. This reduces cost and latency.
	- Do not use a reasoning model when the task is a simple lookup, a fixed transformation or a check that code can perform reliably.

	**Where agentic behavior is useful**
	- Use agents when the system must choose tools, inspect results and adapt its next action, such as multi-hop research or filling an evidence gap.
	- Do not use an agent for every request. Fixed pipelines are better for ingestion, simple questions, validation, citation numbering and final safety checks because they are predictable and testable.
	- In this system, Research is the main tool-using agentic loop. The Reviewer is an agentic coordinator: it can delegate one bounded round of focused follow-up research, but the Research agents execute the searches.

	More details and measured results are in [evaluation results](docs/evaluation/12_TEST_RESULTS.md).

The app is intended for local assessment use; it has no authentication. Do not expose its ports publicly.
