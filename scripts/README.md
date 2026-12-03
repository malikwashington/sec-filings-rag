# scripts

These scripts build the corpus before anything is served. They write under the git-ignored `data/` folder at the repository root. `fetch_filings.py` reads `SEC_CONTACT` from `.env`, because the SEC refuses requests from undeclared clients. None of them runs during a question.

## Rebuilding in one command

`scripts/rebuild.py --root DIR [--tickers T ...] [--from-step STEP] [--dry-run] [--index] [--embedder NAME]` runs the steps below in order (catalog, fetch, extract, check, load, index, digests, companies, labels), each as the command it prints, and stops at the first that fails. Run it again to carry on: a step whose output is complete is skipped. `--dry-run` prints the commands and writes nothing. The index step is paid: it prints an estimate of the tokens and cost and runs only with `--index` or a yes at the prompt. `--tickers` builds part of the corpus, checked against the committed pins (copied to `DIR/audit`). The module docstring has the details.

## The steps that built the store, in order

| Step | Script | Reads | Writes |
|---|---|---|---|
| 1 | `build_catalog.py` | The S&P 500 list (Wikipedia) and the SEC's submissions feed | `data/catalog.sqlite`: companies, classifications, filings |
| 2 | `fetch_filings.py` | The catalog | Raw documents under `data/raw/filings/`, gzip-compressed, with a SHA-256 per file |
| 3 | `extract_filing.py` | Raw main documents | One extraction JSON per filing: prose blocks, tables with every cell, tagged figures |
| 4 | `check_extraction.py` | Extractions and raw pages | One line per run in `audit/check_extraction/runs.jsonl`, plus the failures. With `--pin --reason "..."` it writes the pin table `audit/page_readings.jsonl` and logs to `audit/pins.jsonl` |
| 5 | `filingqa load` | Extractions and the catalog | The store. It refuses a folder without a passing run from step 4 |
| 6 | `filingqa index --embedder voyage-4-large` | The store | The vector index. Paid: every passage is sent to Voyage |
| 7 | `source_digests.py` | The store, the catalog and raw pages | `<store>.source-digests.json`: the canonical digest of each filing that `verify-source` compares against |
| 8 | `python -m scripts.build_companies` | The catalog and the SEC submissions files | `filingqa/resources/companies.json` |

`page_truth.py` is the independent page reader that step 4 compares against. It must not import the extractor's code.

## Other scripts

- `metric_check.py`: reads a metric's selections out of the store and compares them with readings taken independently from the filings' own statements. This is how a metric earns its place in `metrics.json`.
- `run_tests.py`: runs the suite and writes nothing. With `--record` it appends a line to `audit/tests/runs.jsonl`, which changes the repository; use that only for a run that should be recorded.
- `make_s1_fixtures.py`: builds the two NVIDIA filings under `tests/fixtures/s1/`.
- `reconcile_oec.py`: checks each supplied filing against the original SEC page and marks those filings in the catalog.
- `extract_text.py`, `filing_text.py`, `section_filings.py`: the earlier plain-text pipeline. The store does not use them.
- `ci/`: the checks the GitHub workflows run.
