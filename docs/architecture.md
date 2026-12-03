# Architecture

This describes the `dev` branch as of commit `5a6c84d`. The same picture as a slide-sized graphic is [`architecture.svg`](architecture.svg). Every SQLite table with its columns is drawn in [`data-schemas.svg`](data-schemas.svg), and every JSON shape that crosses a boundary in [`json-schemas.svg`](json-schemas.svg); the sections [Tables](#tables) and [JSON schemas](#json-schemas) below hold the same lists as text.

One rule decides most of the layout: the model never types a figure, a quotation or a label that reaches the reader. Code fetches every piece of evidence, keeps a ledger of what it served, and checks the model's reply against that ledger before anything is shown. The model chooses what to look at and writes the connecting prose. Code does everything else.

![Architecture](architecture.svg)

## The parts

| Part | Where | What it does |
|---|---|---|
| Fetch | `scripts/fetch_filings.py` | Downloads catalogued filings from sec.gov (by default the HTML main document of each 10-K and 10-Q) and keeps the raw bytes gzip-compressed, with a SHA-256 per file. Needs `SEC_CONTACT` in the environment or `.env`; the SEC refuses undeclared clients |
| Catalog | `data/catalog.sqlite` (`scripts/build_catalog.py`, `fetch_filings.py`, `section_filings.py`, `reconcile_oec.py`) | Build time only. What the SEC lists for each company in the committed `corpus/companies.json` and which documents were fetched. Tables `companies`, `classifications`, `filings`, `documents`, `sections`, `filing_relations`, `company_relations`, `oec_filings`, `oec_reconciliation`; views `company_classes`, `filing_origin`. The `oec_*` tables and `filing_origin` are filled only by the optional `reconcile_oec.py`, which needs the unzipped `edgar_corpus.zip` (not in git). `filingqa load` reads company and filing rows from it; no question reads it |
| Extract | `scripts/extract_filing.py` | Turns a filing's main page into prose blocks, tables (every row and cell in page order, with spans) and tagged XBRL figures with their contexts and units |
| Check | `scripts/check_extraction.py`, `scripts/page_truth.py` | Reads each page again with an independent reader that shares no code with the extractor, and compares the two by the digest of one canonical form. The accepted readings are pinned in `audit/page_readings.jsonl` |
| Store | `filingqa load` (`filingqa/store.py`) | One SQLite file, opened read-only: tables `filing`, `block`, `row`, `cell`, `figure`, `unit`, `fact`, `fact_figure`, `passage`, `passage_fts` (FTS5 keyword index), `company`, `meta`. 4,507 filings of 228 companies, 13 GB |
| Vector index | `filingqa index` (`filingqa/index.py`, `embed.py`) | A binary file, not SQLite: Voyage `voyage-4-large` vectors, made through the Voyage API (1,024 dimensions, 16-bit floats) for 919,557 prose passages, 1.9 GB, each stored with its `passage_id` and accession and no text. The header records the fingerprint of the store it was built from |
| Company table | `filingqa/resources/companies.json` (built by `scripts/build_companies.py`), `company_aliases.json` (kept by hand) | Names, former names, share classes, ticker forms and sector labels, so a question can name "Google" or "major pharmaceutical companies" and get tickers |
| Metrics layer | `filingqa/resources/metrics.json`, `facts.py`, `calc.py`, `meaning.py` | 13 metrics read from tagged figures: `revenue`, `net_income`, `operating_income`, `operating_cash_flow`, `capex`, `income_tax`, `pretax_income`, `depreciation_amortization`, `interest_expense`, `stock_compensation`, `cash`, `total_assets`, `equity`. 5 computed by code from them, in exact decimals and from one filing: `ebitda` (operating income + D&A), `ebitda_margin` ((operating income + D&A) / revenue), `operating_margin` (operating income / revenue), `free_cash_flow` (operating cash flow - capex), `revenue_growth` ((this year - prior year) / prior year). Each tagged metric is a list of candidate tags with a choosing rule, plus a label rule the printed row label must pass |
| Tool server | `filingqa serve-mcp` (`server_mcp.py`, `tools.py`) | MCP over HTTP. Every call needs the bearer token and a per-question key. `search_text(query, tickers?, k?, chars?)` returns `S-` passage excerpts; `get_facts(tickers, metric, span, period_end?)` returns `F-` reported or `C-` computed figures, or a status saying why there is none; `select_evidence(handles)` returns exact copies of `S-` items already served to this question, read back from the ledger |
| Ledger | `filingqa/ledger.py`, one SQLite file | Table `calls`, one row per tool call: validated arguments, disposition, the payload's SHA-256, the handles in it, store and index fingerprints, search settings, times. Also `questions` (key hash, scope, budgets, expiry), `payloads` (the JSON sent, by SHA-256), `submissions`, `spent_questions`, `late_call` |
| Workflow | `filingqa/retrieve_first.py`, `model_steps.py` | The answering loop, run by code as eight named steps (`retrieve_first.STEPS`) |
| Answer checks | `filingqa/receipt.py`, `check.py` | Match what the provider reports it was given against the ledger, then check every reference and every word of the reply |
| Record | `filingqa/record.py`, `provenance.py` | One JSON file per question holding everything needed to render the report with no store and no network. It also holds a `cost` block (the answer call, the helper calls by step, and the total, in exact decimals) and `key_figures`: for each company in scope and each key metric, the latest two annual values served, or why there is none |
| Ask page and report page | `web/index.html` and `app.js`, `web/report.html` and `report-page.js`, `filingqa serve-page` (`server_http.py`) | The ask page holds only the question box: it posts to `/api/ask` (which also takes an optional `rounds`, 1 to 5), polls `/api/ask/<id>`, then opens `report.html?id=<question_id>` in the same tab. The report page loads the record from `/api/record/<id>` and renders it in the browser with `web/report/render.mjs`, from the record alone; it posts the lineage rows to `/api/lineage-graph` for the graph. The report shows a Metrics row and a Cost table from the record's `cost` block |

## Data flow

```mermaid
flowchart TB
  subgraph build["1. Build the store, once"]
    sec[(sec.gov)] -->|raw bytes + SHA-256| fetch[fetch_filings.py]
    fetch --> extract[extract_filing.py]
    extract -->|extraction JSON| check[check_extraction.py<br/>independent page reader]
    check -->|a passed run only| store[(store.sqlite<br/>passages, cells, facts)]
    store -->|passage text| index[(vector index<br/>Voyage voyage-4-large)]
  end

  subgraph serve["2. Serve evidence"]
    tools[tool server, MCP<br/>search_text, get_facts, select_evidence]
    metrics[metrics layer<br/>+ label check]
    ledger[(ledger.sqlite)]
    tools <-->|get_facts: value, or a reason| metrics
    tools -->|every call| ledger
  end

  store --> tools
  index -->|nearest passages| tools

  subgraph answer["3. Answer one question"]
    q[question<br/>ask page, index.html] --> wf[workflow, run by code<br/>resolve, needs, gather, judge,<br/>enough, loop, select]
    companies[company table] -->|tickers| wf
    wf <-->|candidates / grades, verdicts| helper{{helper model<br/>Anthropic Claude Opus 5.5}}
    wf -->|question + selected evidence| model{{answering model<br/>OpenAI gpt-6.2-sol, one request}}
    model -->|reply: prose + handles| checks[answer checks]
    checks -->|claims kept and rejected| record[(record JSON)]
    record --> page[report page, report.html<br/>citations, sec.gov links, lineage]
  end

  wf <-->|calls with the question key / payloads with handles| tools
  ledger -->|what was served| checks
```

`scripts/rebuild.py --root DIR` runs the build steps in order, from the catalog to the label check, and skips any step whose output is already complete. [`scripts/README.md`](../scripts/README.md) lists each step's command.

## Boundaries: what crosses, and what is checked there

| Boundary | What crosses | What is checked |
|---|---|---|
| sec.gov to fetch | The filing's documents, as bytes | SHA-256 recorded per file. Text extraction is a separate step, so a parser change never needs another download |
| Page to extraction | Blocks, rows, cells, spans, figures with contexts and units | The extraction's canonical digest must equal the digest of the independent reader's reading, pinned per filing in `audit/page_readings.jsonl`. Pinning needs a stated reason and is logged in `audit/pins.jsonl`; an already pinned reading cannot change without `--repin`. All 4,507 filings pass |
| Extraction to store | The extraction folder | `filingqa load` refuses unless `data/check_extraction/runs.jsonl` holds a completed, passing run over exactly this folder (same manifest digest) against the current pin table. After loading, each filing is rebuilt from its rows and must give the pinned digest again. Figures that disagree for the same fact are kept but marked `conflict` and never served |
| Store to index | Passage text with a context line, sent to Voyage | The index carries the store's fingerprint; the tool server refuses to start on an index built from another store |
| Workflow or model to tool server | Tool calls; payloads back | Bearer token on every message and a 256-bit key minted for one question, bound to its scope and valid for 300 seconds. Arguments validated by schema; an unknown ticker, metric or handle is an error naming it. Queries are composed in code: no tool takes SQL, a path or a URL. Calls and characters are budgeted per question. Results are capped, and handles are minted after the cap, so nothing cut has a handle. A key the ledger does not hold is refused with status 403 and the reason. The page probes this when it starts and will not start against a tool server using another ledger; a question that meets it fails as `ledger_mismatch` |
| Tool server to ledger | One entry per call | The entry, with the payload's SHA-256, is committed before the result is sent. If it cannot be written the call fails |
| Facts to the metrics layer | A candidate fact for a metric, company and period | The printed row label, read with its heading, must pass the metric's label rule; operating income must also sit in an income statement. A figure that fails is withheld with a status: `label mismatch: "<label>"`, `no printed label`, `not in statement: "<label>"`. Other statuses: `no tag found`, `conflict`, `wrong sign`, `wrong unit`, and `inputs missing: ...` for a computed metric. The report lists them under "Not available, and why" |
| Workflow to helper model | The question, candidate passages for one company, or the needs with their evidence | Each reply must fit a closed JSON schema. Needs are validated against the company table and `metrics.json`; an unknown metric becomes an "unavailable" row at once. After the sufficiency step, code derives the round's verdict from the per-need states and keeps the model's own verdict beside it. Output steers code only: it is never shown as fact and never cited. Models, rubric hashes, every grade and the cost are recorded |
| Workflow to answering model | The question, the scope line, the payloads of the `select_evidence` calls (up to 6 passages a company) and the fact calls, and the list of needs not found | One request, with no tools attached, and a fixed reply schema |
| Reply to checks | Sections of claims; each claim is literal text plus evidence handles | Receipt: each tool output the provider lists is decoded and matched to its ledger entry by call id and payload digest; only handles in matched payloads count as served. Reference check: every handle was served, and a narrowed text interval lies inside a served one. Literal check: a claim is rejected if its own text holds a digit, a number word or a quotation mark, so "three risks" is rejected. A claim with any failure is rejected whole, kept in the record, and counted in the report. Spelling: a word in a kept claim within two edits of a name word of a company the question names is recorded as a finding and shown under the claim; the claim stays |
| Checks to record | Kept claims with figures, quotations and labels filled from the store | Outcome (`answered`, `partial`, `not_found`) and status are computed by code. The record carries a setup fingerprint: one SHA-256 over the parts that decide an answer (instructions and reply schema, models and settings, store and index fingerprints, search settings, `metrics.json`, the code of both processes), with the parts beside it |
| Record to page | The record JSON | The renderer escapes every string from a filing or the model. A source link may only point to `https://www.sec.gov/`. The lineage CSV and the lineage graph are built from the same rows as the lineage table |
| Record back to sec.gov | `filingqa verify-source --record FILE` | Re-fetches each cited document and compares it with the canonical digest kept in the record. The SEC injects a script tag before `</body>` that changes over time; the canonical digest is taken with that one tag removed |

## The workflow

The workflow is the main answering path (`--mode workflow`). Its steps are a table in `filingqa/retrieve_first.py`:

| Step | Run by | What it does |
|---|---|---|
| resolve | code | Reads companies, sectors and periods from the question through the company table |
| needs | model | Lists what the answer needs: passages, facts or computed figures, per company, with topic and period |
| gather | code | Searches and fetches per company through the tool server. A sector bigger than the company bound is cut to the largest companies by latest annual revenue, read with one `get_facts` call per member; members with no revenue found are named in the report (see Known limits in the README) |
| judge | model | Grades each company's candidate passages as answering, part, or related; the rest are dropped |
| enough | model | Says per need whether it is met, and proposes one next action from a closed set |
| loop | code | Runs only valid next actions, within bounds: 3 rounds by default (1 to 5 per question), 8 companies, 20 candidates a company, $5.00 of helper spend, 90 seconds |
| select | code | Calls `select_evidence` with the best-graded handles, up to 6 per company |
| answer | model | The one answering request |

The helper steps (needs, judge, enough) run on the helper model when `ANTHROPIC_API_KEY` is set. Code stands in for them when the key is missing, when `--no-helpers` is given, or, only if `--helper-daily-limit` is given, when the helper spend recorded today in the records folder has reached it; there is no daily limit by default. The report states which in one line. In code: needs are read from the question's words and the metrics file, passages go ungraded, and a passage need is marked "not judged" (a fact need is met when a value was served). The record and the report say which ran, and a "not judged" need is never told to the answering model as "not found".

How the helper model takes part in one question (`retrieve_first.py`, `model_steps.py`, rubrics in `resources/workflow.json`):

| Step | When | Goes in | Comes back | What code does with it |
|---|---|---|---|---|
| needs | Once, after resolve | The question, the resolved companies and sectors, the metric names, the forms | Needs: per company a topic, a metric or a computed metric, and a period; plus metrics it does not know | Checks companies against the company table and metrics against `metrics.json`; drops the rest; an unknown metric becomes an "unavailable" row |
| judge | In each gather round, once per company | The question, the topic and up to 20 candidate passages of that company; from round 2 on, passages already graded in an earlier round keep their grade and are not sent again | A grade per passage (answers, part, related) and whether none answers | Drops passages not graded; ranks the rest for select |
| enough | After each gather round | The needs, with the evidence gathered for each so far, and the rounds left | Per need: met, partly or not met, and one next action (search, other period, other form, give up) | Runs only valid next actions; derives the round's verdict from the per-need states and keeps the model's verdict beside it |

The loop is gather, judge, enough, then either another round (at most 3 by default; `filingqa ask --rounds N` or `rounds` in the `/api/ask` request sets 1 to 5 for one question) or select. It stops early on a bound: 8 companies, 20 candidates a company, $5.00 of helper spend or 90 seconds for the question. If gathering made no `search_text` and no `get_facts` call, no answer is asked for (stop `no_search`).

After needs, code adds a standard fact need, for every company in scope, for each key metric the needs do not already cover: `revenue`, `net_income`, `ebitda`, `ebitda_margin`, `operating_margin` (`retrieve_first.KEY_METRICS`). Standard needs do not count against the cap of needs per company, the tool-call budget is sized to include them, and the sufficiency step never sends them back for another search. The record's `key_figures` lists, for each company and key metric, the latest two annual values served, or why there is none. Resolve, gather, loop and select are code only. Each helper reply must fit its closed schema. A reply that does not is recorded as unscored and code takes over that step: needs are read from the question by code, an unscored judge forwards the first 6 candidates ungraded, and an unscored enough ends the loop.

Two other modes remain. `--mode retrieve` runs a fixed plan of up to 8 searches in code, then the one answering request. `--mode loop` lets the provider run the tool calls itself through remote MCP, which needs the tool server reachable from the internet. All three modes reach the store only through the tool server and its ledger, so the same checks apply to each.

## Decisions that shape it

D-numbers refer to the project's decision log, which is kept outside this repository.

| Question | Choice | Why | What the alternative would change |
|---|---|---|---|
| What may the "one model call" cover? (D113) | The answer is one request. Code-run steps before it may call a model to state needs, judge relevance and judge sufficiency, each with a closed schema, recorded as provenance | The owner's ruling: "the answer is one llm call. the code can call models to lookup." A judge model cut irrelevant passages among those served from 37.3% to 13.0% in our ranking measurement, for about $0.03 per 20 candidates | Retrieval by rule alone (kept as `--mode retrieve`) sends more noise to the answer |
| Who runs the loop? (D109) | Code, as a table of named steps, with bounds | In the first live run the provider-run loop used all 12 tool calls on 18 of 31 questions, and two questions ended `budget_spent` with nothing shown | The provider-run loop (`--mode loop`) decides its own searches and needs a public tunnel to the tool server |
| How are figures and quotes kept honest? (design rules 1 and 2) | The model refers to evidence by handle; code prints the figure, the quotation and its labels | A model can cite correctly and still mistype a number, a period or a quote | Checking model-typed numbers after the fact needs a parser for every way a number can be written |
| What is a citation checked against? | The ledger of what was served for this question, matched to the provider's own list of tool outputs | Checking against the store would accept a real handle the model never saw | — |
| How is extraction trusted? (D68, D70, D76) | An independent page reader, written before the extractor, and readings pinned by digest | Extraction was ruled the blocker before any build. Field-by-field comparison leaves unchecked every field nobody listed | Judging the extractor by eye or by row widths |
| Where do computed figures come from? (D78, D88) | A metrics layer: definitions in `metrics.json`, arithmetic in code with exact decimals; no `calculate` tool | A model-driven calculator can give a confident, cited, wrong number, such as fiscal 2024 over fiscal 2023 or a quarter over a year | A calculator answers questions nobody defined in advance, with that risk |
| What happens to a figure whose label does not match? (D90) | It is withheld, with the reason shown | Honeywell's operating income was first served from a row labelled "Total Segment profit". An audit over every annual report in the store (2026-12-02) found the label check withholds 291 of 12,096 annual figures that had a candidate on the 12 metrics it first covered, each with its reason, and 299 of 13,139 with `pretax_income`. In a sample of 28 withheld figures with a printed label, taken in the audit's first run, 13 were real catches, 8 false alarms and 7 could not be judged from the label | Serving with a flag; or a list of excluded companies |
| How are companies named? (D110, D111) | A company table built by code from the catalog and the SEC's submissions files, plus a short hand-kept alias file. No company picker is required | A question said GOOG and the store holds GOOGL; sector and market questions name no company | A required ticker list puts the lookup on the user |
| Which search is served? (D95) | Vector search with `voyage-4-large`, with near-duplicate collapsing, company-name words dropped and the period read from the question | On the gold set, 62 of 68 paraphrased questions found the gold passage in the top 5, against 46 for OpenAI `text-embedding-3-small` and 55 for `voyage-finance-2`. Fusing with keyword search lowered the score | Keyword and hybrid modes remain as options and are slower on the whole corpus (about 15 seconds a query) |
| Where does the data live? | One read-only SQLite file and one index file beside it | 4,507 filings fit in 13 GB; full-text search is built in; the store is rebuilt, never edited | A database server, which nothing here needs yet |

## Why a store and an index (and how it was shown)

The two do different jobs, and neither can do the other's.

The index finds passages by meaning. For each of 919,557 prose passages it holds a `voyage-4-large` vector and the pair `[passage_id, accession]`, nothing else. At search time the query is embedded with Voyage `voyage-4-large` too, and `index.nearest()` takes that vector and the accessions in scope and returns passage ids by dot product. It cannot serve anything: it has no text, no figures and no tables.

The store holds everything that is served, checked or cited. `search_text` reads each hit back from `passage`, `block` and `filing` for its text, ticker, form and filing date; it folds repeats with `passage.text_key`, prefers the period the question names through `filing.period_end`, and drops the company's own name words, read from `company`, from the query. `get_facts` reads only the store (`fact` joined to `filing`); the label check reads the printed row label from `cell` and `block`; the record fills every quotation, figure and label from the store. Tables are not in the index at all: passages are cut from prose blocks only, so a table figure reaches an answer only as a fact.

The served setting is `--mode vector --collapse near --drop-names --read-period` (see the README). In that mode the store's FTS5 table `passage_fts` is not queried; it serves the `all`, `any` and `hybrid` modes, which remain options.

How each part was shown. The evaluation files live in the project's working notes, outside this repository; the paths are given so the numbers can be traced.

| Claim | Method | Sample | Result | Source |
|---|---|---|---|---|
| Search by meaning finds what keyword search misses | Gold set: 68 passages chosen in the filings first, then three questions written for each (in the filing's words, paraphrased, paraphrased without the company name). A hit is a result overlapping a gold interval, searched inside the question's company | 50 companies, 1,006 filings; 198,944 passages embedded; 204 questions | Gold passage in the top 5, of 68, in the filing's words / paraphrased / no company name: keyword search on `passage_fts` (with the same three improvements) 64 / 9 / 9; `voyage-4-large` 65 / 62 / 62; OpenAI `text-embedding-3-small` 61 / 46 / 45; `text-embedding-3-large` 63 / 56 / 56; `voyage-finance-2` 66 / 55 / 53 | `chunking-log.md` E5 to E8; `stores/embed-compare.md`; decision D95 |
| Fusing keyword and vector search does not help | Reciprocal-rank fusion at constants 10 and 60, same questions | As above | Paraphrase hits fell for every model: by 6 to 12 at constant 10, 13 to 25 at 60 | `chunking-log.md` E8 |
| It holds on the whole corpus with the built code | The 68 paraphrased questions through `search_text` on the full store and index | 4,507 filings, 919,557 passages | Top 1 / 3 / 5 / 10: 42 / 55 / 62 / 64 with near-duplicate collapsing, the served setting (57 at top 5 with exact collapsing only) | `build-log.md`, first score of built code on the whole corpus |
| How much of a served list is noise | A model (`gpt-6-luna`) graded every passage against its question, with a stricter second pass on "related" | 204 questions, top 8 each, 6,647 pairs, 50-company store | 37.3% of 8 passages irrelevant for `voyage-4-large`, 67.5% for keyword search; the first result irrelevant on 9.8%. Answers were no worse with more noise | `stores/ranking-quality.md` |
| A helper model as judge cuts the noise | Claude Opus 5.5 ranked the first 20 candidates, same grades | 204 questions | 13.0% noise over 6.5 passages; a gold passage kept on 203 of 204; $0.034 a question | `stores/ranking-llm.md`; decision D113 |
| The store's contents are what the pages say | An independent page reader compares each extraction by canonical digest; a reviewer wrote a second extractor and tried to pass wrong extractions | 4,507 filings: 465,302 tables, 52,327,753 cells, 7,484,869 tagged figures | 4,507 of 4,507 pass; no wrong extraction the reviewer built passed. `filingqa load` refuses without a passing run | Decisions D75, D76; `interview-notes/01-extraction-checker.md` |

What these do not show:

- The gold set was written by one model in one sitting and has not been checked by a person. Each result is one run; differences under about five passages are within noise.
- Every gold question is searched inside one company. Search across companies or a whole sector is not scored.
- On the whole corpus only the 68 paraphrased questions were re-run; the other two styles, the noise grades and the answer comparison are from the 50-company store.
- The vector and fusion steps of E8 were written for that experiment following the design; the built `--mode vector` was scored afterwards (the whole-corpus row).
- The store's part is correctness, not ranking: it is shown by the extraction check, not by a retrieval score. Nothing compares answering with and without it, because the index alone has no text to answer from.

## Tables

Drawn in [`data-schemas.svg`](data-schemas.svg). PK marks primary-key columns. Foreign keys are declared only in the ledger and the catalog; in the store, tables join on `accession` (and `block`, `row`, `position` within a filing) without declared keys, because the store is written once and then only read.

### Store (`filingqa/store.py`)

| Table | Columns (type) | Notes |
|---|---|---|
| `filing` | `accession` TEXT PK, `ticker` TEXT, `form` TEXT, `filed` TEXT, `period_end` TEXT, `is_amendment` INTEGER, `sec_url` TEXT, `page_sha256` TEXT, `extraction_sha256` TEXT | One row per filing |
| `block` | `accession` TEXT PK, `ordinal` INTEGER PK, `kind` TEXT (`prose` or `table`, CHECK), `text` TEXT | Page order |
| `row` | `accession` TEXT PK, `block` INTEGER PK, `row` INTEGER PK | Rows of a table block |
| `cell` | `accession` TEXT PK, `block` INTEGER PK, `row` INTEGER PK, `position` INTEGER PK, `colspan` INTEGER, `rowspan` INTEGER, `text` TEXT | Every cell as printed |
| `figure` | `accession` TEXT PK, `ordinal` INTEGER PK, `block` INTEGER, `row` INTEGER, `position` INTEGER, `list_position` INTEGER, `name` TEXT, `unit_id` TEXT, `visible` INTEGER, `value` TEXT, `skip` TEXT, `period_start` TEXT, `period_end` TEXT, `members` TEXT (JSON) | One tagged XBRL figure where it sits on the page |
| `unit` | `accession` TEXT PK, `unit_id` TEXT PK, `numerator` TEXT, `denominator` TEXT, `label` TEXT, `conflict` INTEGER | |
| `fact` | `fact_id` TEXT PK (`F-` + 16 hex, the handle), `accession` TEXT, `name` TEXT, `numerator` TEXT, `denominator` TEXT, `unit_label` TEXT, `period_start` TEXT, `period_end` TEXT, `span` TEXT (`year`, `quarter`, `instant`, `other`), `members` TEXT, `value` TEXT (NULL when figures disagree), `conflict` INTEGER | Index `fact_by_name(name, span, period_end)` |
| `fact_figure` | `fact_id` TEXT PK, `ordinal` INTEGER PK | The figures a fact was made from |
| `passage` | `passage_id` TEXT PK (`P-` + 16 hex), `accession` TEXT, `block` INTEGER, `start` INTEGER, `end` INTEGER, `text_key` TEXT | Prose cut at sentence ends, at most 1,500 characters. Index `passage_by_key(text_key)` |
| `passage_fts` | FTS5 virtual table: `passage_id` UNINDEXED, `text` | Keyword search, BM25 |
| `company` | `ticker` TEXT PK, `name` TEXT PK | Name words dropped from a scoped search |
| `meta` | `key` TEXT PK, `value` TEXT | `store_version`, `extractions_sha256`, `pins_sha256`, `created` |

### Vector index file (`filingqa/index.py`)

A JSON header line `{"store_sha256", "embedder", "dims"}`, then batches of: a little-endian uint32 row count, a JSON line `[[passage_id, accession], ...]`, and that many vectors of `dims` 16-bit floats. A zero count and a uint64 passage count end the file.

### Ledger (`filingqa/ledger.py`)

| Table | Columns (type) | Notes |
|---|---|---|
| `calls` | `call_id` TEXT PK, `question_id` TEXT FK to `questions`, `sequence` INTEGER, `tool` TEXT, `arguments` TEXT (JSON), `allowance` INTEGER, `disposition` TEXT, `payload_sha256` TEXT FK to `payloads`, `handles` TEXT (JSON), `store_sha256` TEXT, `admitted` TEXT, `recorded` TEXT, `index_sha256` TEXT, `server_setup` TEXT | UNIQUE (`question_id`, `sequence`). Committed before the result is sent |
| `questions` | `question_id` TEXT PK, `key_hash` TEXT UNIQUE, `scope` TEXT (JSON), `max_calls` INTEGER, `max_chars` INTEGER, `expires_at` TEXT, `closed_at` TEXT, `per_call` INTEGER (default 6000), `quota` INTEGER (default 1) | One per question key |
| `payloads` | `payload_sha256` TEXT PK, `payload` TEXT | The canonical JSON sent |
| `submissions` | `submission_id` TEXT PK, `record` TEXT, `binding_sha256` TEXT | One per answer request |
| `spent_questions` | `question_id` TEXT PK | A used key cannot reopen |
| `late_call` | `sequence` INTEGER PK, `when` TEXT, `tool` TEXT, `reason` TEXT (`closed`, `expired`, `after_stop`) | Calls refused after the question ended |

### Catalog (`data/catalog.sqlite`, build time)

| Table | Columns (type) | Notes |
|---|---|---|
| `companies` | `cik` INTEGER PK, `name` TEXT, `tickers` TEXT, `fiscal_year_end` TEXT, `filer_category` TEXT, `state_of_incorporation` TEXT | |
| `classifications` | `cik` INTEGER PK FK, `scheme` TEXT PK (`SIC`, `SEC_OFFICE`, `GICS`), `level` TEXT PK, `code` TEXT, `label` TEXT, `source` TEXT | Index `class_by_label` |
| `filings` | `accession` TEXT PK, `cik` INTEGER FK, `form` TEXT, `is_amendment` INTEGER, `filing_date` TEXT, `period_of_report` TEXT, `primary_document` TEXT, `source_url` TEXT, `size_bytes` INTEGER, `text_path` TEXT, `text_status` TEXT, `items` TEXT | Index `filings_by_company` |
| `documents` | `accession` TEXT PK FK, `filename` TEXT PK, `sequence` INTEGER, `doc_type` TEXT, `description` TEXT, `size_bytes` INTEGER, `is_main` INTEGER, `wanted` INTEGER, `status` TEXT, `raw_path` TEXT, `sha256` TEXT, `text_path` TEXT | `fetch_filings.py` |
| `filing_relations` | `from_accession` TEXT PK FK, `to_accession` TEXT PK FK, `relation` TEXT PK | `amends`, `previous_period`, `prior_year_same_period` |
| `company_relations` | `cik` INTEGER PK FK, `related_cik` INTEGER PK FK, `relation` TEXT PK | `predecessor_of` |
| `sections` | `accession` TEXT PK FK, `part` TEXT PK, `item` TEXT PK, `title` TEXT, `start_line` INTEGER, `end_line` INTEGER, `chars` INTEGER | `section_filings.py` |
| `oec_filings` | `accession` TEXT PK, `oec_file`, `ticker`, `form`, `filing_date`, `url`, `original_path`, `original_sha256`, `status` TEXT, `oec_in_original` REAL, `original_in_oec` REAL, `contained` INTEGER, `page_extra_share` REAL, `company_name_near_top` INTEGER, `in_catalog` INTEGER, `header_disagreements` TEXT, `checked_at` TEXT | The supplied corpus files matched to sec.gov pages |
| `oec_reconciliation` | `id` INTEGER PK (CHECK `id = 1`), `checked_at` TEXT, `oec_files` INTEGER, `confirmed` INTEGER | One row |
| `company_classes` (view) | `cik`, `name`, `tickers`, `sic`, `sic_label`, `sec_office`, `gics_sector`, `gics_sub_industry` | |
| `filing_origin` (view) | `accession`, `origin` (`OEC`, `OEC (unconfirmed)`, `added`, `not reconciled`) | |

The store and ledger lists match `.schema` of the full store and of a live ledger, read on 2026-12-02.

## JSON schemas

Drawn in [`json-schemas.svg`](json-schemas.svg). Every object a model returns, and every tool input, is closed: a field not listed is refused.

| Shape | Fields | Defined in |
|---|---|---|
| `search_text` input | `query` string 1-200 (required), `tickers` list of 1-20 tickers or company names, `k` 1-20 (default 5), `chars` 300-1200 (default 300) | `server_mcp.list_tools`, `tools.validate` |
| `get_facts` input | `tickers` (required), `metric` (required, a name in `metrics.json`), `span` `year` or `quarter` (required), `period_end` `YYYY-MM-DD` or null | same |
| `select_evidence` input | `handles` list of 1-6 strings (required) | same |
| Result envelope | `v` 1, `call_id`, `tool`, `items`, `left_out` (null or `{items, how}`), `note` (optional list) | `tools.payload` |
| Error envelope | `v`, `call_id`, `error {code, message, available?}`; codes `bad_arguments`, `unknown_tool`, `unknown_company`, `not_in_corpus`, `unknown_ticker`, `out_of_scope`, `unknown_metric`, `unknown_handle`, `timeout`, `too_small` | `server_mcp`, `tools` |
| `S-` item | `kind` evidence, `handle` `S-<accession>/<block>@<start>-<end>`, `text`, `ticker`, `accession`, `form`, `filed`, `passage_id`, `repeats`?, `similar`? `{filings, first_filed, last_filed}` | `search.search_text` |
| `F-` item | `kind`, `handle` (= `fact.fact_id`), `ticker`, `metric`, `span`, `unit`, `tag`, `period_start`, `period_end`, `value`, `accession`, `filed`, `rule`, `restated_in [{accession, filed, value}]` | `facts.get_facts` |
| `C-` item | `kind`, `handle` (hash of the item), `ticker`, `metric`, `span`, `unit`, `rule`, `version`, `places`, `period_start`, `period_end`, `accession`, `filed`, `value`, `inputs [{role, metric, handle, value}]` | `calc.calculate` |
| Status item | `kind` status, `ticker`, `metric`, `span`, `period_end`, `status` (the reason) | `facts`, `calc` |
| `needs-1` reply | `companies`, `sectors`, `phrases` (string lists), `period` string or null, `needs [{id, kind (passage, fact, calculated), company, topic, metric, period}]`, `unknown_metrics` | `resources/workflow.json` |
| `judge-1` reply | `items [{n, grade (answers, part, related)}]`, `none_answer` boolean | same |
| `enough-1` reply | `verdict` (enough, gather_more, cannot_answer), `needs [{id, state (met, partly, not_met), next null or {action (search, other_period, other_form, give_up), value}}]` | same |
| Answer reply | `sections [{kind (summary, figures, discussion, comparison), blocks [{type claim, parts [{text} or {ref} or {ref S-, start, end}]}]}]`, `not_found [{reason (no evidence served, company not in corpus, period not covered, metric not available), subject}]` | `ask.DEFAULT_REPLY_SCHEMA` |
| Answer record | `record_version`, `question_id`, `submission_id`, `question`, `created`, `status`, `failure`, `outcome`, `scope`, `resolution`, `workflow`, `instructions_version`, `model`, `settings`, `key_sha256`, `store_sha256`, `provider_calls`, `seconds`, `tokens`, `scope_requested` (the scope the asker sent), `key_figures [{ticker, metric, values (latest two annual figures, rendered), missing (not reported, not served, or null)}] or null`, `cost {answer {provider, model, calls, cost_usd}, helpers {provider, models, calls, cost_usd, by_step}, total_usd, mismatch}`, `ledger`, `reply`, `sections`, `rejected`, `not_found`, `unavailable`, `provenance {v, setup {fingerprint, parts, errors}, sources}` | `record.build_record` |
| `metrics.json` | per metric: `kind` (duration, instant, calculated), `unit`, `rule` (first, largest, sum, ratio, growth); tagged: `candidates`, `statements`, `label {accept, reject}`, optional `label_strict`, `statement_required`, `positive`, `annual_only`; computed: `plus`, `minus`, `over`, `of`, `places` | `facts.load_metrics` |
| `workflow.json` | `v`, `defaults` (helper models, effort, candidates, chars, per_company, bounds), `prices`, `rubrics {needs-1, judge-1, enough-1: {text, schema}}` | `retrieve_first`, `cli` |
| `companies.json` | `v`, `source {catalog_sha256, submissions}`, `companies [{cik, name, names, former_names, tickers, ticker_aliases, sector, sub_industry, sic, sic_label}]` | `scripts/build_companies.py` |

## Tests

Tests sit in one folder per module under `tests/filingqa/`, one per script under `tests/scripts/`, and one per seam under `tests/seams/<seam>/`, each seam with a test of the data before it, after it, and the crossing. `tests/whole/workflow/` runs the real command line, tool server, ledger and tools together. Tests were written before the code they test, by a different author. No test needs the network beyond the loopback address, the corpus, or a key.
