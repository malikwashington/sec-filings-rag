# scripts

These scripts build the corpus before anything is served. They write under `data/` in the build folder given with `--root`; without `--root` that is the git-ignored `data/` folder at the repository root. `build_catalog.py` and `fetch_filings.py` read `SEC_CONTACT` from the environment or from the repository's `.env`, because the SEC refuses requests from undeclared clients. None of them runs during a question.

Run every command from the repository root.

## Rebuilding in one command

`scripts/rebuild.py --root DIR [--tickers T ...] [--from-step STEP] [--dry-run] [--index] [--embedder NAME]` runs the steps below in order (catalog, fetch, extract, check, load, index, digests, companies, labels), each as the command it prints, and stops at the first that fails. Run it again to carry on: a step whose output is complete is skipped. `--dry-run` prints the commands and writes nothing. The index step is paid: it prints an estimate of the tokens and cost and runs only with `--index` or a yes at the prompt. `--tickers` builds part of the corpus, checked against the committed pins (copied to `DIR/audit`). The module docstring has the details.

```sh
.venv/bin/python scripts/rebuild.py --root DIR --dry-run
.venv/bin/python scripts/rebuild.py --root DIR --tickers AAPL --dry-run
```

More on each option:

- `--root DIR` is required. Use a new folder. When `DIR` is not the repository, the committed `audit/page_readings.jsonl` and `audit/pins.jsonl` are copied to `DIR/audit`.
- `--tickers` takes tickers separated by spaces or commas. It builds the companies in `corpus/companies.json` that have one of those tickers, with every ticker they have. The part of the corpus file it builds from is written to `DIR/data/rebuild/corpus.json`.
- `--from-step STEP` leaves the steps before `STEP` alone and runs `STEP` and every step after it, complete or not.
- When the index step is skipped, the steps after it still run. Run the same command again with `--index` to embed; the steps already complete are skipped.
- `--embedder` is `voyage-4-large` by default. `fake` builds an index with no network call, for tests.
- It exits 0 when every step ran or was complete, otherwise with the code of the step that failed. It exits 2 before any step for an unknown ticker, a `DIR/data/catalog.sqlite` that already holds other companies, or a `DIR/audit` that holds pin files other than the committed ones.

What a build leaves under `DIR`:

| Path | Step |
|---|---|
| `data/catalog.sqlite`, `data/raw/sec_submissions/`, `data/reports/` | catalog |
| `data/raw/filings/<cik>/<accession>/*.gz` | fetch |
| `data/extractions/<accession>.json` | extract |
| `data/check_extraction/runs.jsonl` and `data/check_extraction/<run>/failures.jsonl` | check |
| `store.sqlite` | load |
| `index.idx` | index |
| `store.sqlite.source-digests.json` | digests |
| `data/companies.json` | companies |
| `audit/page_readings.jsonl`, `audit/pins.jsonl` | copied before the first step |

## The steps that built the store, in order

These are the commands `rebuild.py` runs, with `DIR` for the build folder.

| Step | Script | Reads | Writes |
|---|---|---|---|
| 1 | `build_catalog.py` | `corpus/companies.json` and the SEC's submissions feed | `DIR/data/catalog.sqlite`: companies, classifications, filings |
| 2 | `fetch_filings.py` | The catalog | Raw documents under `DIR/data/raw/filings/`, gzip-compressed, with a SHA-256 per file |
| 3 | `extract_filing.py` | Raw main documents | One extraction JSON per filing: prose blocks, tables with every cell, tagged figures |
| 4 | `check_extraction.py` | Extractions, raw pages and the pin table in `DIR/audit/` | One line per run in `DIR/data/check_extraction/runs.jsonl`, plus the failures |
| 5 | `filingqa load` | Extractions and the catalog | The store. It refuses a folder without a passing run from step 4 |
| 6 | `filingqa index` | The store | The vector index. Paid: every passage is sent to Voyage |
| 7 | `source_digests.py` | The store, the catalog and raw pages | `<store>.source-digests.json`: the canonical digest of each filing that `verify-source` compares against |
| 8 | `build_companies.py` | The catalog and the SEC submissions files | A company table |
| 9 | `metric_check.py labels` | The store and `filingqa/resources/known_labels.json` | Nothing; it prints one line per tagged metric and a total |

### 1. Catalog

```sh
.venv/bin/python scripts/build_catalog.py --root DIR
```

The company list is the committed `corpus/companies.json`: 228 companies with their CIK, tickers and GICS sector, and the filing window 2022-01-01 to 2026-11-26. Wikipedia is not read. ExxonMobil and BlackRock re-registered under new CIKs, and the code adds their predecessor registrants (CIK 34088 and 1364742), so the catalog holds 230 CIKs. It writes `DIR/data/catalog.sqlite`, the SEC submissions files under `DIR/data/raw/sec_submissions/` and a report `DIR/data/reports/build_catalog-<time>.json`.

Without `SEC_CONTACT` it exits 1 before any request. Other options:

- `--corpus FILE`: another company list in the same format.
- `--sp500`: today's S&P 500 list from Wikipedia instead of the committed list, with the window ending today. That is a different company set from the corpus. It cannot be combined with `--corpus`.
- `--until YYYY-MM-DD`: the last filing date to include.
- `--limit N`: only the first N companies.

### 2. Fetch

```sh
.venv/bin/python scripts/fetch_filings.py --root DIR
```

It reads `DIR/data/catalog.sqlite` and stops if there is none. By default it downloads the 10-K and 10-Q filings, amendments included, and of each only the HTML main document, which is the page steps 3 and 4 read. Over the corpus catalog that is 4,507 main documents. Each filing's index page is kept too. Options:

- `--tickers AAPL,NVDA`: only these companies.
- `--forms 10-K,10-Q` is the default; `--forms all` takes every catalogued form.
- `--all-documents`: also the exhibits and non-HTML main documents. The original download was `--forms all --all-documents`.
- `--limit N`: the N newest filings still to do. With `--catalog-order` it takes them in the original order instead (priority companies, then oldest first).

`SEC_CONTACT` is read from the environment or the repository's `.env`, not from `DIR`.

### 3. Extract

```sh
.venv/bin/python scripts/extract_filing.py --catalog DIR/data/catalog.sqlite --root DIR --out DIR/data/extractions
```

It refuses a non-empty `--out` unless `--reuse` is given, in which case it carries on in that folder. `--workers N` sets the number of processes (default: the number of CPUs).

### 4. Check

```sh
.venv/bin/python scripts/check_extraction.py --extractions DIR/data/extractions --root DIR
```

It compares each extraction with the reading pinned for its page in `DIR/audit/page_readings.jsonl`. The run log goes to `DIR/data/check_extraction/`: one line per run in `runs.jsonl`, and the differences found in `<run>/failures.jsonl`. Both are git-ignored, so a check changes no tracked file.

Exit codes: 0 when every filing in scope was checked and passed; 1 when any failed or was not pinned, when the run was partial (`--limit N`), or when the pin table is not the one its log last recorded; 2 when nothing was checked or `--root` holds no catalog.

The scope is the catalog: every fetched 10-K and 10-Q main page it lists. A catalog that holds part of the pinned corpus, as with `rebuild.py --tickers`, is checked as that part and can pass. Pinned filings outside it are not checked; the summary counts them as `pinned_outside_scope`, so a run over the whole corpus has that count at 0. A catalogued filing with no pin fails as `not_pinned`.

The pins hold the digest of each page in canonical form, without the script tag the SEC adds to every download. A page downloaded again therefore matches its pin unless its content changed, so a rebuild does not re-pin.

Pin mode writes the pin table. It is not part of a rebuild:

```sh
.venv/bin/python scripts/check_extraction.py --pin --reason TEXT [--repin] [--root DIR]
```

It is the only mode that writes under `DIR/audit/`. It reads every page, writes `page_readings.jsonl` and adds a line to `pins.jsonl`. It refuses to change or drop a reading that is already pinned unless `--repin` is given, because the pin table is the answer key. `CONTRIBUTING.md` says more.

### 5. Load

```sh
.venv/bin/python -m filingqa load --extractions DIR/data/extractions --all --out DIR/store.sqlite --root DIR --progress
```

It refuses unless `DIR/data/check_extraction/runs.jsonl` holds a completed, passing run over exactly these extractions and the current pin table. The whole corpus took 69 minutes to load.

### 6. Index (paid)

```sh
.venv/bin/python -m filingqa index --store DIR/store.sqlite --out DIR/index.idx --embedder voyage-4-large --progress
```

It needs `VOYAGE_API_KEY`. Its JSON report has an `embedding` entry with the model, calls, tokens and `cost_usd`, priced from `filingqa/resources/prices.json`. `rebuild.py` prints an estimate before this step: passages, characters, tokens at 4 characters a token, and dollars. The 4 is `CHARACTERS_PER_TOKEN` in `filingqa/index.py`. For the live whole-corpus store that estimate is 919,557 passages, about 243 million tokens and about $29, an upper estimate: voyage-4-large measures about 4.7 characters a token on this corpus, so the real cost is nearer $25. The whole-corpus embedding took about 2.4 hours.

### 7. Source digests

```sh
.venv/bin/python scripts/source_digests.py --store DIR/store.sqlite --catalog DIR/data/catalog.sqlite --root DIR
```

It writes `DIR/store.sqlite.source-digests.json`.

### 8. Company table

```sh
.venv/bin/python scripts/build_companies.py --catalog DIR/data/catalog.sqlite --submissions DIR/data/raw/sec_submissions --out DIR/data/companies.json
```

This is a partial build, and it is what `rebuild.py` always runs. Without `--full` the output goes to `data/companies.json`, or to `--out FILE`, and never to the tracked table. `--catalog` and `--submissions` go together, and both are required without `--full`. Give the output file to `serve-mcp`, `ask` and `serve-page` with `--companies FILE`.

The tracked table `filingqa/resources/companies.json` holds 502 companies: the whole S&P 500 as catalogued on 2026-11-26, not only the 228 companies of the corpus. It exists so that a named S&P company outside the corpus gets "not in the corpus" instead of a wrong nearest-name match (D54, D65, D110). Three ways to run the script write or use it:

```sh
.venv/bin/python scripts/build_companies.py --full
.venv/bin/python scripts/build_companies.py --full --catalog C --submissions S
.venv/bin/python scripts/build_companies.py --catalog C --submissions S --save-inputs FILE
```

- `--full` alone needs no catalog. It builds the tracked table byte for byte from the committed `corpus/sp500-companies.json`.
- `--full --catalog C --submissions S` builds it from your own inputs. `C` must list the whole S&P 500.
- `--save-inputs FILE` writes the inputs read from `--catalog` and `--submissions` to `FILE` (as `corpus/sp500-companies.json` was made) and builds nothing.

A partial build may lack an alias target of `company_aliases.json` that the tracked table holds; the loader then drops that alias. A target in neither table is an error.

Exit codes: 1 for a missing input or a bad alias target, 2 for a refused output path. The script runs by path or as `python -m scripts.build_companies`.

### 9. Label check

```sh
.venv/bin/python scripts/metric_check.py labels --store DIR/store.sqlite
```

For each of the 13 tagged metrics it reads the annual figure of every 10-K in the store and prints one JSON line: figures served, figures refused by cause, the tickers behind each withheld label, and any accepted label that is not in the committed list `filingqa/resources/known_labels.json`. The last line is the total: served, withheld, the two together (`of`), withheld by cause, and new labels. It exits 1 only when a label outside the list was accepted.

To update the list after reviewing the new labels:

```sh
.venv/bin/python scripts/metric_check.py labels --store STORE --known filingqa/resources/known_labels.json --write-known
```

`--write-known` needs `--known` given by name, because the default list is tracked. It writes the store's accepted labels to that file and exits 0.

`page_truth.py` is the independent page reader that step 4 compares against. It must not import the extractor's code.

## Other scripts

- `metric_check.py select` and `compare` check a metric's selections against readings taken from the filings' own statements. This is how a metric earns its place in `metrics.json`.
  - `metric_check.py select --store STORE --out DIR [--sample FILE]` writes `DIR/selected.json` and the candidate facts of each filing under `DIR/facts/`. The sample defaults to `filingqa/resources/metric_sample.json` (248 rows).
  - `metric_check.py compare --readings FILE --selected DIR/selected.json` prints a verdict per sample row and exits 1 when any fails or is unverified. The readings file has to be made by hand: for each row, the value read from the filing's own statement by an independent reader and by an adversarial one. No readings file has ever existed, so `compare` has not been run on this sample.
- `run_tests.py`: runs the suite and writes nothing. With `--record` it appends a line to `audit/tests/runs.jsonl`, which changes the repository; use that only for a run that should be recorded.
- `make_s1_fixtures.py`: builds the two NVIDIA filings under `tests/fixtures/s1/`.
- `reconcile_oec.py`: optional. It checks each supplied filing against the original SEC page and marks those filings in the catalog. It needs the unzipped `edgar_corpus.zip`, which is not in git: `.venv/bin/python scripts/reconcile_oec.py --oec PATH/edgar_corpus [--write]`. It works on the repository's `data/catalog.sqlite` and takes no `--root`. The store does not need it; only the catalog's `oec_*` tables and the `filing_origin` view do. Without `--write` it changes nothing in the catalog.
- `rekey_pins.py`: a one-off migration, already applied. It moved the pin table's page digests from the SHA-256 of the raw file to the canonical digest, so all 4,507 pins are now canonical. A rebuild does not run it. Its usage is `rekey_pins.py --audit DIR --catalog FILE --pages-root DIR --reason TEXT [--dry-run]`.
- `extract_text.py`, `filing_text.py`, `section_filings.py`: the earlier plain-text pipeline. The store does not use them.
- `ci/`: the checks the GitHub workflows run.
