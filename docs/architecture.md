# Architecture

This describes `main` as of commit `99518af`. The same picture as a slide-sized graphic is [`architecture.svg`](architecture.svg).

One rule decides most of the layout: the model never types a figure, a quotation or a label that reaches the reader. Code fetches every piece of evidence, keeps a ledger of what it served, and checks the model's reply against that ledger before anything is shown. The model chooses what to look at and writes the connecting prose. Code does everything else.

![Architecture](architecture.svg)

## The parts

| Part | Where | What it does |
|---|---|---|
| Fetch | `scripts/fetch_filings.py` | Downloads each filing's documents from sec.gov and keeps the raw bytes gzip-compressed, with a SHA-256 per file. Needs `SEC_CONTACT` in `.env`; the SEC refuses undeclared clients |
| Extract | `scripts/extract_filing.py` | Turns a filing's main page into prose blocks, tables (every row and cell in page order, with spans) and tagged XBRL figures with their contexts and units |
| Check | `scripts/check_extraction.py`, `scripts/page_truth.py` | Reads each page again with an independent reader that shares no code with the extractor, and compares the two by the digest of one canonical form. The accepted readings are pinned in `audit/page_readings.jsonl` |
| Store | `filingqa load` (`filingqa/store.py`) | One SQLite file: filings, prose blocks, rows, cells, figures, units, facts and search passages. 4,507 filings of 228 companies, 13 GB |
| Vector index | `filingqa index` (`filingqa/index.py`, `embed.py`) | `voyage-4-large` vectors (1,024 dimensions) for 919,557 passages, 1.9 GB. The index records the fingerprint of the store it was built from |
| Company table | `filingqa/resources/companies.json` (built by `scripts/build_companies.py`), `company_aliases.json` (kept by hand) | Names, former names, share classes, ticker forms and sector labels, so a question can name "Google" or "major pharmaceutical companies" and get tickers |
| Metrics layer | `filingqa/resources/metrics.json`, `facts.py`, `calc.py`, `meaning.py` | 12 metrics read from tagged figures and 5 computed by code from them (EBITDA, EBITDA margin, operating margin, free cash flow, revenue growth). Each tagged metric is a list of candidate tags with a choosing rule, plus a label rule the printed row label must pass |
| Tool server | `filingqa serve-mcp` (`server_mcp.py`, `tools.py`) | MCP over HTTP. Three tools: `search_text`, `get_facts`, `select_evidence`. Every call needs the bearer token and a per-question key |
| Ledger | `filingqa/ledger.py`, one SQLite file | One row per tool call: validated arguments, disposition, the payload's SHA-256, the handles in it, store and index fingerprints, times |
| Workflow | `filingqa/retrieve_first.py`, `model_steps.py` | The answering loop, run by code as eight named steps (`retrieve_first.STEPS`) |
| Answer checks | `filingqa/receipt.py`, `check.py` | Match what the provider reports it was given against the ledger, then check every reference and every word of the reply |
| Record | `filingqa/record.py`, `provenance.py` | One JSON file per question holding everything needed to render the report with no store and no network |
| Page and report | `web/`, `filingqa serve-page` (`server_http.py`) | A local page with a question box. The report is rendered in the browser by `web/report/render.mjs` from the record alone |

## Data flow

```mermaid
flowchart TB
  subgraph build["1. Build the store, once"]
    sec[(sec.gov)] -->|raw bytes + SHA-256| fetch[fetch_filings.py]
    fetch --> extract[extract_filing.py]
    extract -->|extraction JSON| check[check_extraction.py<br/>independent page reader]
    check -->|a passed run only| store[(store.sqlite<br/>passages, cells, facts)]
    store -->|passage text| index[(vector index<br/>voyage-4-large)]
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
    q[question] --> wf[workflow, run by code<br/>resolve, needs, gather, judge,<br/>enough, loop, select]
    companies[company table] -->|tickers| wf
    wf <-->|candidates / grades, verdicts| helper{{helper model<br/>Claude Opus 5.5}}
    wf -->|question + selected evidence| model{{answering model<br/>one request, gpt-6.2-sol}}
    model -->|reply: prose + handles| checks[answer checks]
    checks -->|claims kept and rejected| record[(record JSON)]
    record --> page[report page<br/>citations, sec.gov links, lineage]
  end

  wf <-->|calls with the question key / payloads with handles| tools
  ledger -->|what was served| checks
```

## Boundaries: what crosses, and what is checked there

| Boundary | What crosses | What is checked |
|---|---|---|
| sec.gov to fetch | The filing's documents, as bytes | SHA-256 recorded per file. Text extraction is a separate step, so a parser change never needs another download |
| Page to extraction | Blocks, rows, cells, spans, figures with contexts and units | The extraction's canonical digest must equal the digest of the independent reader's reading, pinned per filing in `audit/page_readings.jsonl`. Pinning needs a stated reason and is logged in `audit/pins.jsonl`; an already pinned reading cannot change without `--repin`. All 4,507 filings pass |
| Extraction to store | The extraction folder | `filingqa load` refuses unless `audit/check_extraction/runs.jsonl` holds a completed, passing run over exactly this folder (same manifest digest) against the current pin table. After loading, each filing is rebuilt from its rows and must give the pinned digest again. Figures that disagree for the same fact are kept but marked `conflict` and never served |
| Store to index | Passage text with a context line, sent to Voyage | The index carries the store's fingerprint; the tool server refuses to start on an index built from another store |
| Workflow or model to tool server | Tool calls; payloads back | Bearer token on every message and a 256-bit key minted for one question, bound to its scope and valid for 300 seconds. Arguments validated by schema; an unknown ticker, metric or handle is an error naming it. Queries are composed in code: no tool takes SQL, a path or a URL. Calls and characters are budgeted per question. Results are capped, and handles are minted after the cap, so nothing cut has a handle |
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
| loop | code | Runs only valid next actions, within bounds: 2 rounds, 8 companies, 20 candidates a company, $0.75 of helper spend, 60 seconds |
| select | code | Calls `select_evidence` with the best-graded handles, up to 6 per company |
| answer | model | The one answering request |

The helper steps (needs, judge, enough) run on the helper model when `ANTHROPIC_API_KEY` is set. Code stands in for them when the key is missing, when `--no-helpers` is given, or when the helper spend recorded today in the records folder has reached `--helper-daily-limit` (default $20); the report states which in one line. In code: needs are read from the question's words and the metrics file, passages go ungraded, and a passage need is marked "not judged" (a fact need is met when a value was served). The record and the report say which ran, and a "not judged" need is never told to the answering model as "not found".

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
| What happens to a figure whose label does not match? (D90) | It is withheld, with the reason shown | Honeywell's operating income was first served from a row labelled "Total Segment profit". An audit over every annual report in the store (2026-12-02) found the label check withholds 301 of 12,080 annual figures that had a candidate, each with its reason. In a sample of 28 withheld figures with a printed label, 13 were real catches, 8 false alarms and 7 could not be judged from the label | Serving with a flag; or a list of excluded companies |
| How are companies named? (D110, D111) | A company table built by code from the catalog and the SEC's submissions files, plus a short hand-kept alias file. No company picker is required | A question said GOOG and the store holds GOOGL; sector and market questions name no company | A required ticker list puts the lookup on the user |
| Which search is served? (D95) | Vector search with `voyage-4-large`, with near-duplicate collapsing, company-name words dropped and the period read from the question | On the gold set, 62 of 68 paraphrased questions found the gold passage in the top 5, against 46 for OpenAI `text-embedding-3-small` and 55 for `voyage-finance-2`. Fusing with keyword search lowered the score | Keyword and hybrid modes remain as options and are slower on the whole corpus (about 15 seconds a query) |
| Where does the data live? | One read-only SQLite file and one index file beside it | 4,507 filings fit in 13 GB; full-text search is built in; the store is rebuilt, never edited | A database server, which nothing here needs yet |

## Tests

Tests sit in one folder per module under `tests/filingqa/`, one per script under `tests/scripts/`, and one per seam under `tests/seams/<seam>/`, each seam with a test of the data before it, after it, and the crossing. `tests/whole/workflow/` runs the real command line, tool server, ledger and tools together. Tests were written before the code they test, by a different author. No test needs the network beyond the loopback address, the corpus, or a key.
