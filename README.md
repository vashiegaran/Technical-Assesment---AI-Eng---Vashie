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

The assessment does not require a pre-built seed snapshot. After startup, open **Documents**, select the files from `dataset/`, and upload them. Wait until every document shows `completed` before asking questions. The upload control accepts PDF, TXT, HTML, DOCX and XLSX files up to **10 MiB per file**.

## Assessment Overview

1. **Architecture:** The app has a Next.js dashboard, FastAPI API, SQLite, local Qdrant index, NetworkX graph and background ingestion worker. See the in-app [ingestion flow](http://localhost:3000/how-it-works?flow=ingestion) and [chat flow](http://localhost:3000/how-it-works?flow=chat) after starting it.
2. **Domain and sources:** Malaysia's semiconductor, AI and data-centre investment ecosystem; the corpus in `dataset/` is 31 saved public company and Malaysian Investment Development Authority (MIDA) web pages.
3. **Knowledge graph:** Entities are nodes; sourced, confidence-scored relationships are edges. The graph uses PageRank and Leiden communities. The schema diagram is in [docs/design/02_DATA_MODEL.md](docs/design/02_DATA_MODEL.md). The interactive force-directed graph with community colours and edge relationships is in the app's **Graph** view after startup, with mini-graphs in chat answers and entity cards.
4. **RAG design:** Dense and BM25 search are combined with graph and path retrieval, reranking and citation evidence. See [docs/design/04_RETRIEVAL.md](docs/design/04_RETRIEVAL.md).
5. **Agent workflow:** Intent routing and planning lead to parallel graph/document/timeline research. The Reviewer checks merged evidence and can delegate up to two focused follow-ups to the existing research agents in one bounded round; it then reviews the returned evidence before answer writing and citation verification. The step-by-step diagram is in the dashboard's **How it works** view.
6. **API:** FastAPI routes; interactive docs are at [http://localhost:8000/docs](http://localhost:8000/docs) when running.

	| Method | Endpoint | Purpose |
	|---|---|---|
	| `POST` | `/api/query` | Ask a question and get the full answer with citations |
	| `POST` | `/api/query/stream` | Same, streamed as server-sent events with agent progress |
	| `GET` | `/api/conversations`, `/api/conversations/{id}` | Chat history |
	| `DELETE` | `/api/conversations/{id}` | Delete a conversation |
	| `POST` | `/api/messages/{id}/evaluation` | Score an answer (relevance and grounding) |
	| `GET` | `/api/evaluations` | List answer evaluations |
	| `POST` | `/api/documents` | Upload a document for ingestion |
	| `GET` | `/api/documents`, `/api/documents/{id}`, `/api/documents/{id}/original` | List, inspect and download documents |
	| `POST` | `/api/documents/{id}/retry` | Retry a failed ingestion |
	| `DELETE` | `/api/documents/{id}` | Delete a document and its derived data |
	| `GET` | `/api/graph` | Knowledge graph nodes, edges and communities |
	| `GET` | `/api/graph/entities/{id}/summary` | Entity neighbourhood and evidence |
	| `GET`, `POST` | `/api/graph/entities/{id}/wikidata-status`, `/wikidata-retry` | Wikidata link status and retry |
	| `GET` | `/api/search/chunks`, `/api/search/derived` | Hybrid search over chunks and derived items |
	| `GET` | `/api/events` | Dated events for the timeline |
	| `GET`, `PUT` | `/api/settings` | Read and update provider and model settings |
	| `GET` | `/api/health` | Status, counts, queue and readiness |
7. **Setup:** The Docker Compose quickstart above runs on Windows, macOS and Linux. After starting, upload the committed `dataset/` files through **Documents**.
8. **Sample queries and responses:** Two real responses from the full `dataset/` are shown in [Sample queries and responses](#sample-queries-and-responses) below.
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

## Sample queries and responses

Both responses were generated by the app after uploading the `dataset/` files, with `gpt-4o-mini` as the provider model. In the app, each `[n]` is a link to the matching source in the chat's **Sources** panel. Generated answers can be incomplete and wording varies between runs, so check the citations.

### 1. Single-entity question

**Question:** How is Infineon strengthening Malaysia's semiconductor industry through its investments? Explain the technology involved, facility location, investment objectives and expected economic impact.

**Response:**

Infineon is significantly enhancing Malaysia's semiconductor industry through a substantial investment that supports both job creation and technological advancement.

#### Investment and Economic Impact

Infineon has committed RM24.5 billion to expand its manufacturing capabilities in Malaysia, with expectations that this investment will create a total of **4,000 jobs**. This includes **900 jobs** from Phase 1 and **600 jobs** from Phase 2 of the project, designed to bolster high-value employment opportunities [1]. Overall, **1,500 of these jobs** will be classified as high-skilled [1].

#### Facility Location and Technology

The primary facility is located in **Kulim**, Malaysia, where Infineon is constructing the **world's largest 200-mm silicon carbide (SiC) power semiconductor fab**. This advanced manufacturing facility aims to incorporate cutting-edge technology, emphasizing energy efficiency and sustainability practices, aligning with Infineon's strategy of promoting decarbonization and digitalization [1].

#### Strategic Objectives

Infineon's investment aligns with Malaysia's **National Semiconductor Strategy (NSS)**, which aims to attract RM500 billion in investments during its first phase to support the semiconductor sector's growth [3]. By introducing state-of-the-art technologies and enhancing Malaysia's role in the global semiconductor supply chain, Infineon hopes to not only contribute to local job creation but also drive innovation within the industry, contributing to Malaysia's industrial reform agenda [1].

#### Expected Economic Impact

- **Employment creation:** The investment is projected to create **4,000 jobs**, providing significant employment opportunities in the region [1].
- **Industrial growth:** Infineon's commitment aligns with Malaysia's strong position as the **sixth largest semiconductor exporter globally** and is expected to enhance the country's share of the global semiconductor market, which currently stands at **7%** [2].

#### Investment Comparison Table

| Company | Location | Investment/Capacity | Technology or Infrastructure | Strategic Objective | Named Agencies |
|---|---|---|---|---|---|
| Infineon | Kulim | RM24.5 billion | World's largest 200-mm SiC power fab | Drive decarbonization and innovation in the semiconductor industry | Malaysian Investment Development Authority [1] |

The detailed claims regarding operational features, specific strategic metrics, or potential industry impacts lack further elaboration, indicating areas for deeper investigation.

#### Coverage Gaps

1. Specific causal mechanisms linking Infineon's investments with expected job creation and industrial impacts require clarification.
2. Detailed strategic benchmarks or actionable objectives proposed by Infineon beyond generic terms are not fully articulated.
3. Supplementary data on the direct economic impacts of the investment on Malaysia's industrial complexity is not present.

### 2. Multi-entity comparison

**Question:** How are Google, Microsoft, AWS and ByteDance contributing to Malaysia's development as an AI and cloud infrastructure hub? Compare their investments, locations, infrastructure and strategic objectives.

**Response:**

#### Contribution of Tech Giants to Malaysia's AI and Cloud Infrastructure Development

This document compares the contributions of Google, Microsoft, AWS and ByteDance towards establishing Malaysia as a hub for AI and cloud infrastructure, focusing on their investments, infrastructure and strategic objectives.

#### Investment Comparison Table

| Company | Location | Investment/Capacity | Technology/Infrastructure | Strategic Objective | Source |
|---|---|---|---|---|---|
| AWS | Asia Pacific, Malaysia | Over RM29 billion | Three availability zones | Help Malaysia remain competitive and support New Industrial Master Plan 2030 | [2] |
| Google | Selangor, Malaysia | RM9.4 billion | First data centre and cloud region | Support the Malaysian government's 'Cloud First Policy' | [4][5] |
| Microsoft | Malaysia | RM10.5 billion (US$2.2 billion) | Cloud and AI infrastructure | Embrace new technologies including AI, enhancing productivity | [7] |
| ByteDance | Malaysia | RM10 billion | AI infrastructure | Establish Malaysia as a regional AI hub | [3] |

#### Key Findings

- **AWS** is making the largest investment at over RM29 billion to establish its infrastructure region consisting of three availability zones designed to enhance business continuity and reduce latency [2]. This investment is viewed as critical for Malaysia's competitiveness in the global digital landscape and supports the New Industrial Master Plan 2030 [2].
- **Google** is investing RM9.4 billion to develop its first data centre and cloud region, aiming to facilitate Malaysia's digital ambitions and promote innovation in alignment with government policies [4]. This investment indicates significant confidence in the region's growth potential [5].
- **Microsoft** is committing RM10.5 billion to cloud and AI infrastructure, aligning with national initiatives to adopt new technologies and improve productivity [7]. This positions Malaysia favorably for future technological investments.
- **ByteDance** is investing RM10 billion to support the establishment of Malaysia as a regional hub for AI, indicating a strong focus on enhancing the country's capabilities in artificial intelligence [3].

#### Coverage Gaps

1. **Specific investment types for AWS and Microsoft:** Although total investment amounts are mentioned, detailed descriptions of the infrastructure capabilities or types of technology supporting these investments were not provided.
2. **Date range for investment activities and future projections:** While investment figures are current, context regarding their timeline and expected impact on Malaysia's development is lacking.
3. **Detailed strategic initiatives from Google, AWS and Microsoft:** Specific long-term strategies that these companies plan to implement beyond the stated investments are unavailable.

The app is intended for local assessment use; it has no authentication. Do not expose its ports publicly.
