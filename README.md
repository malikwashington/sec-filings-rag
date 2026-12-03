# SEC filings question answering

This answers a business question about public companies from their SEC annual and quarterly reports (10-K and 10-Q). The answer comes back as a report: every figure and quotation in it is cited, each cited filing links to sec.gov, and a lineage table traces each claim to the tool call that served it.

The model never types a number or a quotation. It writes prose and points at evidence by handle. Code fetches the evidence and records every piece it served in a ledger. It then checks every handle in the reply against that ledger and prints the figures, quotations and labels from the store. If a claim's own words contain a digit, a number word or a quote mark, the claim is rejected and counted in the report.

[docs/architecture.md](docs/architecture.md) shows how the parts fit and what is checked at each boundary.

![Architecture](docs/architecture.svg)

## Run the tests

You need [uv](https://docs.astral.sh/uv/) and Node 26. Python must be exactly 3.14.8, because the pinned page readings depend on that interpreter's HTML parser.

```sh
uv venv --python 3.14.8
uv sync --frozen --no-install-project
.venv/bin/python -m unittest discover -s tests -t .
node --test tests/web/
```

On `main` at `99518af`, 4,453 Python tests pass (2 skipped) in about 4 minutes, and 441 Node tests pass. No test needs the network beyond the loopback address, and none needs the filings or a key.

## Try it without the data

The repository holds two NVIDIA 10-K filings as test fixtures. The commands below build a small store from them and search it. They then ask a question through the real tool server, ledger and checks, with a scripted stand-in in place of the model, and open the report. Nothing is paid for and no key is needed. Run them from the repository root in one shell:

```sh
D=$(mktemp -d)
mkdir -p $D/root/data $D/root/pages $D/root/audit
cp tests/fixtures/s1/catalog.sqlite $D/root/data/
cp tests/fixtures/s1/pages/*.htm.gz $D/root/pages/
cp tests/fixtures/s1/page_readings.jsonl tests/fixtures/s1/pins.jsonl $D/root/audit/
cp -R tests/fixtures/s1/check_extraction $D/root/data/
.venv/bin/python -m filingqa load --root $D/root --extractions tests/fixtures/s1/extractions --all --out $D/nvda.sqlite
.venv/bin/python -m filingqa search --store $D/nvda.sqlite --tickers NVDA --query "data center demand" --k 3 --text
cat > $D/script.json <<'JSON'
{"calls": [
  {"tool": "get_facts", "arguments": {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}},
  {"tool": "search_text", "arguments": {"tickers": ["NVDA"], "query": "data center demand", "k": 3}}],
 "reply": {"not_found": [], "sections": [{"kind": "summary", "blocks": [
  {"type": "claim", "parts": [{"text": "Revenue for the fiscal year was "}, {"ref": "$handle:0:0"}]},
  {"type": "claim", "parts": [{"text": "The company explains its growth: "}, {"ref": "$handle:1:0"}]},
  {"type": "claim", "parts": [{"text": "Revenue rose to 216 billion dollars: "}, {"ref": "$handle:0:0"}]}]}]}}
JSON
export FILINGQA_TOKEN=$(openssl rand -hex 24)
.venv/bin/python -m filingqa serve-mcp --store $D/nvda.sqlite --ledger $D/ledger.sqlite --port 8791 &
sleep 3
.venv/bin/python -m filingqa ask --script $D/script.json --tickers NVDA \
  --question "What was NVIDIA's revenue, and what drove it?" \
  --store $D/nvda.sqlite --ledger $D/ledger.sqlite --records $D/records \
  --mcp-url http://127.0.0.1:8791/mcp
.venv/bin/python -m filingqa serve-page --records $D/records --port 8792 &
```

What you should see:

- `load` prints a JSON report that includes the store's SHA-256: 2 filings, 519 passages, 2,142 facts and no conflicts. It refuses any folder without a passing checker run in `data/check_extraction/` against the pins in `audit/`, so the pins and the run log are copied first.
- `search` prints three passages from the fiscal 2025 10-K, each with its handle (`S-<accession>/<block>@<start>-<end>`).
- `ask` prints `{"outcome":"partial",...,"status":"ok"}`. The third claim typed "216 billion dollars", so the check rejected it. The first claim shows revenue of 215,938 million USD, taken from the store with its printed label and location.
- http://127.0.0.1:8792/ shows the report: the question, the kept claims, "Figures cited", and "Filings cited" with sec.gov links. It also shows the data lineage table and buttons to download the report, the lineage CSV and the lineage graph. On this small store the lineage section says the filings cannot be checked by digest, because the fixture has no source-digest file.

When you are done, stop the two background servers and remove `$D`.

## Rebuild from SEC filings

The whole corpus is 4,507 filings of 228 companies, filed from 2022 on. It takes up an SQLite store of 13 GB and a vector index of 1.9 GB. **Neither file is distributed with this repository.** One command builds both from the SEC's own filings. The company list and filing window are committed in `corpus/companies.json`, and the check compares every extraction with the readings pinned in `audit/page_readings.jsonl`.

Copy `.env.example` to `.env` and fill it in. A rebuild needs `SEC_CONTACT`, the email address every SEC request declares, and `VOYAGE_API_KEY` for the index. `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `FILINGQA_TOKEN` are for asking questions afterwards. Then, from the repository root:

```sh
set -a; . ./.env; set +a
.venv/bin/python scripts/rebuild.py --root DIR
```

`DIR` is a new folder; everything the build makes goes under it. The command runs nine steps in order (catalog, fetch, extract, check, load, index, digests, companies, labels) and prints each step's command before running it. `--dry-run` prints the commands and writes nothing.

To build part of the corpus, name the companies:

```sh
.venv/bin/python scripts/rebuild.py --root DIR --tickers AAPL
```

`--tickers` takes the named companies from `corpus/companies.json`, with every ticker they have, and checks them against the committed pins as a part of the corpus.

The index step is the only paid one. Before it, the command prints an estimate: passages, characters, tokens and dollars at the Voyage price in `filingqa/resources/prices.json`. For the whole corpus the estimate is 919,557 passages, about 243 million tokens and about $29. Treat $29 as an upper estimate: the estimate assumes 4 characters a token (`CHARACTERS_PER_TOKEN` in `filingqa/index.py`), while voyage-4-large measures about 4.7 on this corpus, which puts the real cost nearer $25. It embeds only with `--index`, or when you answer y at the prompt. Otherwise the index step is skipped, the later steps still run, and you can run the same command again with `--index` later.

If a step fails, the command stops, names the step and its command, and exits with that step's code. Fix the cause and run the same command again: steps whose output is already complete are skipped. `--from-step STEP` runs `STEP` and every step after it again, complete or not.

The whole corpus needs about 22 GB of disk: the store 13 GB, the extractions 5.6 GB, the index 1.9 GB, the 4,507 fetched main pages 0.9 GB (gzip-compressed) and the catalog with the SEC submissions files 0.3 GB. These are the sizes of the live build. An earlier estimate of 22.5 GB counted 1.9 GB of raw files that included exhibits, which the fetch no longer takes by default. Once the build is done, `DIR/data/extractions/` can be deleted; running the command again would then extract again. The load took 69 minutes and the embedding about 2.4 hours.

[scripts/README.md](scripts/README.md) has each step's command, its options and its exit codes, and the label check's baseline.

## Run it on the whole corpus

A rebuild leaves the store at `DIR/store.sqlite` and the index at `DIR/index.idx`; use them for `STORE.sqlite` and `INDEX.idx` below. The keys in `.env` are `OPENAI_API_KEY` for the answer, `VOYAGE_API_KEY` for query embeddings and `ANTHROPIC_API_KEY` for the helper model. Then start the tool server:

```sh
set -a; . ./.env; set +a
export FILINGQA_TOKEN=$(openssl rand -hex 24)
.venv/bin/python -m filingqa serve-mcp --store STORE.sqlite --index INDEX.idx --embedder voyage-4-large \
  --mode vector --collapse near --drop-names --read-period --ledger run/ledger.sqlite --port 8765
```

The tool server listens on 127.0.0.1 unless `--host` says otherwise. It prints one JSON line with its search settings and the index fingerprint, and answers 401 to any request without the token. The first start takes about 10 to 20 seconds while it fingerprints the store.

Ask a question from a second shell that has the same keys and token:

```sh
.venv/bin/python -m filingqa ask --mode workflow --mcp-url http://127.0.0.1:8765/mcp \
  --store STORE.sqlite --ledger run/ledger.sqlite --records run/records \
  --question "What does Google say about antitrust risk in its latest annual report?"
```

The command prints one JSON line with the question id, status, outcome and the path of the record. You do not pass a company list: the workflow finds the companies from the question.

In workflow mode the helper steps (needs, relevance, sufficiency) run on the helper model whenever `ANTHROPIC_API_KEY` is set. They run as code fallbacks instead, and the report says why in one line ("helper steps ran in code: ..."), when:

- `--no-helpers` is given;
- `ANTHROPIC_API_KEY` is missing or empty (the command also prints a warning);
- `--helper-daily-limit DOLLARS` is given and the helper spend already recorded today in the `--records` folder has reached it. Without the option there is no daily limit. Today is the machine's local date; the limit is checked before each question, so the question that crosses it still runs with the helpers.

With the fallbacks, each round shows as "not judged". `serve-page` takes the same two options.

To ask from a browser, start the page:

```sh
.venv/bin/python -m filingqa serve-page --mode workflow --records run/records --port 8780 \
  --store STORE.sqlite --ledger run/ledger.sqlite --mcp-url http://127.0.0.1:8765/mcp
```

Give the page the same ledger file as the tool server. When it starts, the page opens a probe key in its ledger and calls the tool server with it; if the tool server does not hold that key, the page stops with a message saying to start both with the same `--ledger`. A question that meets a refused key fails as `ledger_mismatch`, and the report says the page and the tool server are using different ledger files.

There are two other modes. `--mode retrieve` runs a fixed plan of searches in code, then one answering request. `--mode loop` lets the provider call the tool server itself, so the tool server must be reachable from the internet.

### What a run looked like

These six questions ran on 2026-12-02 against `main` at `d2a1ab5`, in workflow mode with the helper model on. That was before the revenue ranking fix under Known limits, so the two sector rows used the old ranking. Each cost is the OpenAI answer plus the helper calls, estimated from logged tokens. Records written now carry a `cost` block (the answer, the helper calls by step, the total), and the report shows it as a Cost table.

| Question | Outcome | Companies | Rounds | Seconds (answer / whole) | Cost |
|---|---|---|---|---|---|
| Which regional banks flag commercial real estate office loans as a risk, and how do they describe it? | answered | HBAN, KEY, RF | 1 | 7.6 / 41 | $0.02 + $0.15 |
| How are semiconductor companies describing export controls to China? | partial | 8 (see Known limits) | 2 | 26 / 75 | $0.04 + $0.45 |
| What are the primary risk factors facing Apple, Tesla, and JPMorgan, and how do they compare? | partial, 1 claim rejected | AAPL, TSLA, JPM | 1 | 8.4 / 51 | $0.03 + $0.13 |
| What regulatory risks do the major pharmaceutical companies face, and how are they addressing them? | answered | 8 (see Known limits) | 2 | 36 / 95 | $0.05 + $0.54 |
| How has NVIDIA's revenue and growth outlook changed over the last two years? | answered | NVDA | 1 | 6.7 / 34 | $0.02 + $0.07 |
| What does Google say about antitrust risk in its latest annual report? | answered | GOOGL | 1 | 5.5 / 28 | $0.01 + $0.03 |

For the Google question, all three passages sent to the answer came from Alphabet's 10-K filed 2026-02-05. That is the latest annual report the store holds for Alphabet.

## How it is checked

Five GitHub Actions workflows run on every push and pull request (`.github/workflows/`):

- `tests`: the interpreter is Python 3.14.8, the Python suite and the Node tests under `tests/web/report/` pass, and the run leaves the repository unchanged.
- `lint`: ruff 0.17.6 with rules `E4`, `E7`, `E9`, `F`.
- `pinned-pages`: on six real filing pages in `tests/fixtures/extract_filing/`, the extractor agrees with the independent page reader, and the reading matches the one pinned in `audit/page_readings.jsonl`.
- `audit-trail`: the pin table is the one its log last recorded (by SHA-256), and every line under `audit/` is a JSON object.
- `one-file-per-commit`: on `build/*` branches, each commit changes at most one file outside `tests/`.

Changes reach `master` only by pull request, and the first four checks must pass. `CONTRIBUTING.md` has the local command for each check.

## Decisions a reader would not guess

The architecture document covers each of these with its alternative. In short:

- The answer is one model request. Before that request, code-run steps may call a model for three jobs: say what the question needs, grade passages for relevance, and judge whether enough was found. Their output steers code only and is never shown or cited. Each call is recorded with its rubric hash, its grades and its cost.
- The loop that gathers evidence runs in code, not inside the provider. Its bounds are fixed: 3 rounds (a question may ask for 1 to 5: `filingqa ask --rounds N`, or `rounds` in the page's `/api/ask` request), 8 companies, $5.00 of helper spend and 90 seconds a question. If gathering made no search and no facts call at all, no answer is asked for and the record says so (stop `no_search`).
- Citations are checked against the ledger of what the tool server served for this question, not against what exists in the store.
- Computed figures (EBITDA, margins, growth, free cash flow) are defined in `filingqa/resources/metrics.json` and calculated by code. The model has no calculator tool.
- If a tagged figure's printed row label does not mean the metric, the figure is withheld, and the report gives the reason under "Not available, and why". Over every annual report in the store, the label check withholds 291 of 12,096 annual figures this way on the 12 metrics first audited, and 299 of 13,139 with `pretax_income` (`scripts/metric_check.py labels`, run on 2026-12-02). That is 10 fewer withheld than in the first audit, from the two label fixes under Known limits, and 16 more annual figures counted, because periods from amended 10-Ks are now included. In the first audit, a sample of 28 withheld figures with a printed label held 13 real catches and 8 false alarms; the other 7 could not be judged from the label alone.
- Extraction was checked before anything was built on it. An independent page reader produced a reading of each filing, its digest is pinned per filing, and 4,507 of 4,507 filings pass.
- Search uses `voyage-4-large` vectors, chosen on a gold set: for 62 of 68 paraphrased questions it ranked the gold passage in the top 5, against 46 for OpenAI `text-embedding-3-small`.

## Known limits

- **The fix for "the largest N companies of a sector" has not been confirmed on a real run.** When a sector has more companies than the bound (8), the workflow now asks `get_facts` for each company's annual revenue in its own call and keeps the 8 with the highest latest value. A company with no revenue served, or whose latest revenue is more than two years older than the newest found, is ranked last and named in the report's company line ("no revenue found for: ..."). The tool-call budget grows by one call per sector member. Before this fix one `get_facts` call served only the first few companies alphabetically, which is why the pharma and semiconductor runs above left out PFE and MRK, and NVDA, QCOM and TXN. The fix is tested on fixtures only; those two questions have not been asked again.
- A misspelled company name in a kept claim gets a note under the claim: `Spelling: "WORD" should read "EXPECTED".` It covers only the companies the question names, and only words of 6 or more letters within two edits of a word in one of their names. The claim is still kept. A misspelled sector company, or a short name, is not flagged.
- The label check raises some false alarms. Two are fixed on `master`: Monster's operating income (a statement caption ending in "for the years ended ..." is now read as the statement title) and "Stock incentive plans" for stock compensation. "Net" capital expenditure lines stay refused on purpose. The check reads labels only, so a correct label on the wrong column passes. The audit left out quarterly figures and the computed metrics.
- Model wording varies between runs. The Apple, Tesla and JPMorgan question has come back both answered and partial, with one claim rejected.
- There is no segment revenue. A question about data center revenue, for example, gets a "Not available, and why" row for that metric.
- There is no answer cache, so asking the same question twice costs twice.
- Keyword and hybrid search take about 15 seconds a query on the whole corpus. Vector search is the default.
- The page works but has had no design pass.
- `verify-source` needs network access and `SEC_CONTACT`. It checks only records that carry the canonical source digests.
- CI runs only the Node tests under `tests/web/report/` (351 of them). The page tests directly under `tests/web/` run locally with the command above.
