# 01 — Dataset

## 1. Domain

**Technology news: the global AI chip supply chain and Malaysia's semiconductor / AI ecosystem.**

Why this domain:
- One **connected storyline** → entities repeat across documents → the graph is connected →
  multi-hop questions work. (Random unrelated tech articles produce disconnected islands.)
- Malaysia angle makes demo questions like *"How has AMD shaped AI in Malaysia over the past
  5 years?"* answerable from the knowledge base, and is relevant to a Malaysian interviewer.

## 2. Composition (target 28–30 documents)

| Cluster | Count | Candidate subjects (search leads — **verify every fact from the source**) |
|---|---|---|
| Malaysia semiconductor base | 6–7 | Penang semiconductor cluster; AMD, Intel, Micron, Infineon (Kulim), Lam Research operations; advanced packaging/back-end (OSAT) |
| Malaysia policy & strategy | 4–5 | National Semiconductor Strategy (NSS); MIDA investment announcements; National AI Office (NAIO); Malaysia rules on exports of US-origin AI chips; chip design initiatives (e.g. Arm partnership) |
| Malaysia data centres / AI compute | 4–5 | Johor data centre growth; YTL + Nvidia AI cloud; hyperscaler investments (Microsoft, Google, others); power/water constraints |
| Global AI chips | 5–6 | Nvidia, AMD, Intel AI accelerators; TSMC manufacturing; ASML lithography |
| Export controls & geopolitics | 4–5 | US export controls on AI chips to China; AI diffusion rules and their effect on countries like Malaysia; China's response |
| AI labs & cloud demand | 3–4 | OpenAI / Microsoft / Google compute demand; GPU supply constraints |

The dates and claims above are **leads to search for**, not facts. The dataset author must read
each source and record correct metadata.

## 3. Formats (brief requires mix)

| Format | Target count | Typical source |
|---|---|---|
| HTML | ~18 | News pages, company newsrooms, government press pages |
| PDF | ~5 | Government strategy documents, industry/think-tank reports, investor presentations |
| TXT | ~5 | Clean text exports of press releases or transcripts |

## 4. Sourcing and licensing rules

The repository is **public**. Full copies of copyrighted news articles may not be redistributable.

Priority of sources:
1. **Government / agency publications** (MIDA, MITI, NAIO, US Commerce/BIS) — usually reusable.
2. **Company press releases / newsroom posts** — intended for redistribution.
3. **Openly licensed content** (e.g. Wikipedia CC BY-SA, CC-licensed reports) — keep attribution.
4. **News articles** — only if their terms allow; otherwise store a short excerpt plus your own
   summary as `.txt`, and keep the URL.

Record licence/terms in `sources.csv` (`license_note`). README must credit all sources.

## 5. Files

```
data/raw/
├─ sources.csv
├─ 001_penang-semiconductor-cluster.html
├─ 002_national-semiconductor-strategy.pdf
├─ ...
```

File naming: `NNN_short-slug.ext`. `NNN` is stable and used in tests/eval.

### `sources.csv` columns

| Column | Required | Example |
|---|---|---|
| `file` | yes | `002_national-semiconductor-strategy.pdf` |
| `title` | yes | National Semiconductor Strategy |
| `url` | yes | https://… |
| `publisher` | yes | MITI Malaysia |
| `author` | no | |
| `published_at` | yes (ISO date) | 2024-05-28 |
| `media_type` | yes | `application/pdf` / `text/html` / `text/plain` |
| `cluster` | yes | `malaysia_policy` |
| `license_note` | yes | "Government publication" |

`seed.py` uses `sources.csv` metadata to **override** extracted metadata (more reliable).

## 6. Demo questions (must work; used in README + eval)

| # | Question | Expected route | Shows |
|---|---|---|---|
| 1 | What is AMD? | simple (entity) | Entity card, Wikidata link, neighborhood |
| 2 | Who manufactures chips for Nvidia? | simple (relation) | Direct edges with evidence |
| 3 | How do US export controls affect data centres in Johor? | simple (path) | Multi-hop path in mini graph |
| 4 | What are the main themes in this news collection? | simple (global) | Community summaries |
| 5 | What is AMD and how has it helped shape AI in Malaysia over the past 5 years? | complex | Planner tasks, parallel research, timeline, report |
| 6 | Compare Penang and Johor's roles in Malaysia's AI ecosystem. | complex | Comparison table format |
| 7 | (after #5) What about Intel? | complex | Query rewrite with memory (plan reuse is Tier 3) |
| 8 | What is the price of the iPhone 18? | simple → gap | Honest "not in knowledge base" |

Adjust wording after the dataset is final so each question is truly answerable (except #8).
