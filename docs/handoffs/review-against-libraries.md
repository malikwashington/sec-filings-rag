---
id: handoff-review-against-libraries
title: Review uncommitted code against the pattern and anti-pattern libraries
status: locked
date: 2026-11-22
depends_on:
  - ../decision-log.md
---

# Review against the libraries

No code in this repository is committed until its diff has been reviewed against both libraries (decision D26 in `docs/decision-log.md`). You are the reviewer. You did not write the code, and you do not fix it.

## What to review

The uncommitted changes: `git status --short` and `git diff HEAD`, plus every untracked file under `scripts/` and `tests/`. Read each changed file in full. The handoff the code was written to is named in the prompt that sent you here; read it too, and check the code against its "Build" and "Done means" sections.

## What to review it against

Malik's library at `~/Documents/Projects/pattern library/`, folders `patterns/` and `anti-patterns/`. It is read-only for you: do not write, edit or create anything there.

1. Start with the entries already tied to this project: the tables under "Library findings" and "Design rules adopted from the harness" in `docs/decision-log.md`. Open each linked entry that could bear on this diff and read it, not only its title.
2. Then search both folders for entries that fit what this code does, using `INDEX.md` and the `category` field. Read the candidates.
3. An entry tagged `languages: [go]` is cited only if the idea holds outside Go, and you say so.

## What to produce

Write one file, `docs/reviews/<same number and name as the handoff>.md`, and change nothing else. In it:

1. **Verdict**: `accept`, `accept with advisories`, or `changes required`.
2. **Checks you ran**, with the exact command and result. At least `python3 -m unittest discover -s tests -v`. Say what you did not run and why.
3. **Findings table**: file and line, library entry id, pattern or anti-pattern, `blocking` or `advisory`, what the code does, and the smallest change that would clear it. A finding with no library entry behind it goes in a separate short list marked "no entry".
4. **Patterns the code applies correctly**, by entry id and file and line, so the record shows what was checked and passed, not only what failed.
5. **Handoff conformance**: each numbered requirement, met or not met, with the line that shows it.
6. **Library entries that came up and are not in the decision log's tables**, by id, so they can be tagged.

## Rules

- Blocking means: an anti-pattern from the library is present, a handoff requirement is not met, or a test fails. Everything else is advisory.
- Quote the line you are judging. Do not report a finding you have not seen in the code.
- A background download is writing to `data/catalog.sqlite`. Do not run anything that writes to `data/`.
- Do not commit. Do not edit code. When the file is written, say so in one line and stop.
