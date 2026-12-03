# Contributing

## Set up and run the tests

You need [uv](https://docs.astral.sh/uv/). The project depends on `mcp` and `numpy`, pinned in `uv.lock`. From the repository root:

```sh
uv venv --python 3.14.8
uv sync --frozen --no-install-project
.venv/bin/python --version                              # must print: Python 3.14.8
.venv/bin/python -m unittest discover -s tests -t .
git status --porcelain                                  # must print nothing
```

The other checks CI runs can be run the same way:

```sh
.venv/bin/python scripts/ci/pinned_pages.py
.venv/bin/python scripts/ci/audit_trail.py
uvx ruff@0.17.6 check --isolated --no-cache --select E4,E7,E9,F --ignore E731,E741,F401,F541 .
sh scripts/ci/one_file_per_commit.sh origin/master..HEAD    # build branches only
```

Python is exactly 3.14.8 (`.python-version`, `pyproject.toml`). The test results depend on that interpreter's HTML parser, so no other version may stand in.

`scripts/run_tests.py` runs the same suite and writes nothing. `scripts/run_tests.py --record` also appends a line to `audit/tests/runs.jsonl`, so it changes the repository. Use `--record` only when the run is meant to be recorded.

## Branches and pull requests

`master` is protected: no direct pushes and no force pushes. Every change arrives by pull request.

A pull request merges only when the checks `tests`, `lint`, `pinned-pages` and `audit-trail` pass. Merges are merge commits, not squashes or rebases, so each commit stays visible on `master`. The branch is deleted after the merge.

Branch names:

- `build/<milestone>` for product code built in atoms, for example `build/s1`.
- `ci/<topic>`, `docs/<topic>`, `chore/<topic>`, `fix/<topic>` for everything else.

## Commits on build branches

On a `build/*` branch each commit changes exactly one file outside `tests/`. A commit that changes only files under `tests/` may change several.

The subject line of a one-file commit is `<ATOM-ID>: <the one task>`, for example `RN6: Render the tool calls in order`.

## Tests

- Tests are written before the code they test, by a different author from the code's.
- Once a milestone's suite is reviewed and accepted, its test files are not edited.
- No test may need the network (beyond the loopback address), the git-ignored `data/` folder, or a secret.
- A test run must leave the repository unchanged: no file created, none modified. The `tests` check fails otherwise.

## What each CI check guards

- `tests`: the interpreter is Python 3.14.8, the whole suite under `tests/` passes, and the run leaves the repository unchanged.
- `lint`: ruff 0.17.6 finds no syntax error, import-placement error, undefined name or other pyflakes fault (rules `E4`, `E7`, `E9`, `F`, less the four ignored in `lint.yml`). Formatting is not checked.
- `pinned-pages`: on the six filing pages in `tests/fixtures/extract_filing/`, the extractor's output agrees with the page reader's reading, and that reading is still the one pinned in `audit/page_readings.jsonl`.
- `audit-trail`: the pin table is the one the last line of its log recorded (by SHA-256), and every line of the logs under `audit/` is a JSON object.
- `one-file-per-commit`: on pushes to `build/*` and pull requests from `build/*`, no commit except a merge changes more than one file outside `tests/`. A rename counts as two files.

Planned and not yet in place: a local pre-commit hook and a CI step that refuse unformatted or lint-failing code, to be added together with a one-time reformat.

## The audit trail

The files under `audit/` are a record, kept in git, of what was pinned and what was run. `audit/page_readings.jsonl` is the pin table: for each filing, the SHA-256 of its page in canonical form (without the script tag the SEC adds to each download) and of the reading of that page. It is the answer key extractions are checked against. `audit/pins.jsonl` is its log.

Neither file is edited by hand. They are changed only through the checker, with a reason:

```sh
.venv/bin/python scripts/check_extraction.py --pin --reason "why the readings are being pinned"
```

The checker refuses to change or drop a reading that is already pinned unless `--repin` is given too. Pinning reads every page, so it needs the fetched corpus under `data/` of the folder given with `--root` (the repository by default). A check never writes under `audit/`; its run log goes to `data/check_extraction/`. A table changed any other way no longer matches its log, and the `audit-trail` check fails.
