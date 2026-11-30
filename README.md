# SEC filings question answering

A tool that answers a business question about public companies from their SEC annual and quarterly reports (10-K and 10-Q), using one request to a language model, and shows where every figure and quotation came from.

It is built so that the model never types a number or a quote. The model chooses what to fetch; code fetches it from data that has been checked against the filing, and code checks every citation against a record of what was actually served.

## Status

Work in progress. This page is a placeholder and will be replaced when the first end-to-end slice merges.

| Part | State |
|---|---|
| Extraction of filings into text, tables and tagged figures, with an independent checker | On `main`. The checker's page readings are pinned for 4,507 filings of 230 companies; the pin table and its log are under `audit/` |
| Thin end-to-end slice: store, facts, search, tool server, ledger, answer checks, report | Built on the branch `build/s1`, not yet merged |
| Store for the whole corpus, a search command, a retrieval scorer | In progress |
| A request to a real model | Not started; everything so far runs against a scripted stand-in |

## Run the tests

You need [uv](https://docs.astral.sh/uv/). Python must be exactly 3.14.8: the page readings depend on that interpreter's HTML parser.

```sh
uv venv --python 3.14.8
.venv/bin/python -m unittest discover -s tests -t .
```

The filings themselves are not in the repository; no test needs them.

## How it is checked

Every push runs four checks: the test suite; a lint pass; a comparison of the extractor against an independent reader on six real filing pages; and a check that the pinned page readings have not been edited by hand. The workflows are under `.github/workflows/`.
