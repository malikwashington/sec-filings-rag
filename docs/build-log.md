# Build log: Design 1, the answer path

Kept under `multi-model-build-instructions.md`. Appended as each step runs; this is the only record that a step ran.

| When (AST) | Step | What | Result |
|---|---|---|---|
| 2026-11-25 18:36 | 1 | Owner asked for work to start on the supplied corpus and re-issued brief | — |
| 2026-11-25 | 1 | Corpus surveyed read-only (246 files; facts in design §2). Two throwaway measurement scripts run from the session scratchpad; neither is build code and neither is in the repo | section-heading trial rule: risk factors found in 70 of 89 10-Ks, MD&A in 141 of 157 10-Qs |
| 2026-11-25 | 1 | Package builds checked for Python 3.14 on arm64: numpy 2.5.5, fastembed 0.9.1, onnxruntime 1.32.0, tiktoken 0.14.0, openai 3.59.0, pydantic 2.14.4. SQLite full-text search (FTS5) present in `python3` | all available |
| 2026-11-25 | 1 | Librarian, read-only (find and cite), for entries that bear on the design | 58 entries returned (43 patterns, 15 anti-patterns); nothing written to the library. Design changed: tie-break by passage id (R29), no labels inside the fence (R32), guards proven through the entry point (R55), seven more entries cited, one limit added |
| 2026-11-25 | 1 | `docs/design.md` drafted by Claude (session model: claude-fable-5-2) | draft; assumptions A1–A10 not yet confirmed by the owner |
| 2026-11-25 | 1 | `tests/fixtures/section_calibration.json` written: 11 cases (AAPL, JNJ, JPM, MSFT, NVDA, TSLA), each phrase checked against the corpus by script | no case for Amazon or Pfizer, whose headings the trial rule did not find |
| 2026-11-25 18:59 | 1 | Owner confirmed Python for the back end (design A1; decision D39) | A2 to A10 still unconfirmed |
| 2026-11-25 | — | Project entry written at `~/Documents/Projects/project-docs/sec-filings-rag/docs/` (README and pattern map). Outside the loop; nothing written to the pattern library | every link target checked to exist |

## Not yet done

- No base commit exists: the accepted extraction code is uncommitted. Step 2 needs an export of the base commit.
- Step 2 (design review by fresh Claude, Codex, Kimi) has not run.
