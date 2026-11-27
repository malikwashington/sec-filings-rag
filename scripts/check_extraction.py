"""Check an extraction of a filing against the filing's own page.

Every count this checker gates on is taken from the page as page_truth reads
it, never from what the extraction says about itself. An extraction cannot
shrink a denominator by leaving something out or labelling it differently.

An extraction is a JSON object that repeats the page as page_truth.py defines it:

    {"blocks": [
        {"kind": "prose", "text": "Revenue was strong.", "figures": []},
        {"kind": "table",
         "rows": [[{"text": "Revenue", "colspan": 3, "rowspan": 1, "figures": []},
                   {"text": "$", "colspan": 1, "rowspan": 1, "figures": []},
                   {"text": "18,120", "colspan": 1, "rowspan": 1, "figures": [30]}]]}],
     "figures": [{"ordinal": 30, "name": "us-gaap:Revenues", "unit": "usd", "visible": true,
                  "value": "18120000000", "skip": null,
                  "period_start": "2023-07-31", "period_end": "2023-10-29", "members": []}]}

Consecutive prose blocks are read as one run, so where an extractor breaks
paragraphs does not matter; the words and their order do. "figures" in a block
or cell are ordinals: positions among the page's ix:nonFraction elements. The
"figures" list has one entry for every such element, readable or not.

A table is kept exactly as the page has it: one row per <tr>, one cell per
<td> or <th>, each with its own spans. Nothing is folded, dropped or redrawn.
Tables go into database tables in this form (owner, 2026-11-27); which grid
column a cell starts in follows from the spans and is computed by the loader,
so it is not part of the extraction and there is nothing here to get wrong.

Checks per filing, both required of every filing:

  structure  the blocks equal the page: same runs of words, same tables, same
             rows, same cells with the same spans, words and figure ordinals
  figures    the same figures with the same values, periods and breakdowns,
             and the same reason for each figure that has no value

Figure entries: "members" is compared without regard to order. "value" is the
number as page_truth.figure_value reads it, as a string; it is null exactly
when page_truth gives a reason in "skip" (no_context, nil, format_unsupported,
unparsable). A number written as a word is format_unsupported: it is listed,
with no value.

The run also counts the page's tables, rows, cells and tagged figures, so a
corpus with none of them cannot pass unnoticed.

Usage:
    check_extraction.py --extractions DIR [--limit N]     DIR/<accession>.json
Exit 0 only when every filing was checked and the pass marks are met; 1 when
they are not met or the run was partial; 2 when nothing was checked.

Every run leaves an audit trail under audit/check_extraction/, which is kept
in git: one line in runs.jsonl (when, at which commit, on what, the counts and
the verdict) and <run>/failures.jsonl with one line for every failure, naming
the filing, the check and the place. The full per-filing results go to
data/reports/, which is not in git.
"""
import argparse
import gzip
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import page_truth

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "data" / "catalog.sqlite"
REPORTS = ROOT / "data" / "reports"
AUDIT = ROOT / "audit" / "check_extraction"
SHOWN = 12   # words shown either side of a difference


class Malformed(Exception):
    """The extraction is not in the shape the contract states."""


def words_of(text: object) -> list[str]:
    if not isinstance(text, str):
        raise Malformed(f"text is {type(text).__name__}, not a string")
    return text.translate(page_truth.ZERO_WIDTH).split()


def ordinals_of(value: object) -> list[int]:
    if not isinstance(value, list) or not all(type(o) is int for o in value):
        raise Malformed("figures is not a list of integers")
    return value


def extracted_blocks(extraction: dict) -> list[page_truth.Block]:
    """The faithful layer as page_truth blocks, consecutive prose merged."""
    blocks: list[page_truth.Block] = []
    for block in extraction["blocks"]:
        if block["kind"] == "prose":
            if not blocks or blocks[-1].kind != "prose":
                blocks.append(page_truth.Block("prose"))
            blocks[-1].words.extend(words_of(block["text"]))
            blocks[-1].figures.extend(ordinals_of(block.get("figures", [])))
        elif block["kind"] == "table":
            rows = [[page_truth.Cell(c["colspan"], c["rowspan"], words_of(c["text"]), ordinals_of(c["figures"]))
                     for c in row] for row in block["rows"]]
            for cell in (c for row in rows for c in row):
                if type(cell.colspan) is not int or type(cell.rowspan) is not int or cell.colspan < 1 or cell.rowspan < 1:
                    raise Malformed("a span is not a positive integer")
            blocks.append(page_truth.Block("table", rows=rows))
        else:
            raise Malformed(f"unknown block kind {block['kind']!r}")
    return [b for b in blocks if b.kind == "table" or b.words or b.figures]


def page_counts(truth: page_truth.PageTruth) -> dict:
    tables = [b for b in truth.blocks if b.kind == "table"]
    cells = [c for t in tables for row in t.rows for c in row]
    return {"page_blocks": len(truth.blocks), "page_tables": len(tables),
            "page_rows": sum(len(t.rows) for t in tables), "page_cells": len(cells),
            "page_words": sum(len(b.words) for b in truth.blocks) + sum(len(c.words) for c in cells)}


def first_word_difference(page: list[str], got: list[str]) -> dict:
    at = next((i for i, (a, b) in enumerate(zip(page, got)) if a != b), min(len(page), len(got)))
    return {"word": at, "page": " ".join(page[max(0, at - SHOWN):at + SHOWN]),
            "extracted": " ".join(got[max(0, at - SHOWN):at + SHOWN])}


def check_structure(truth: page_truth.PageTruth, extraction: dict) -> dict:
    counts = page_counts(truth)
    fail = lambda **difference: {"pass": False, **counts, "difference": difference}
    got = extracted_blocks(extraction)
    for index, (want, have) in enumerate(zip(truth.blocks, got)):
        if want.kind != have.kind:
            return fail(block=index, what=f"page has {want.kind}, extraction has {have.kind}")
        if want.kind == "prose":
            if want.words != have.words:
                return fail(block=index, what="words", **first_word_difference(want.words, have.words))
            if want.figures != have.figures:
                return fail(block=index, what="figures in prose", page=want.figures, extracted=have.figures)
            continue
        if len(want.rows) != len(have.rows):
            return fail(block=index, what="row count", page=len(want.rows), extracted=len(have.rows))
        for r, (want_row, have_row) in enumerate(zip(want.rows, have.rows)):
            if len(want_row) != len(have_row):
                return fail(block=index, row=r, what="cell count", page=len(want_row), extracted=len(have_row))
            for c, (w, h) in enumerate(zip(want_row, have_row)):
                for what, a, b in (("words", w.words, h.words), ("figures", w.figures, h.figures),
                                   ("colspan", w.colspan, h.colspan), ("rowspan", w.rowspan, h.rowspan)):
                    if a != b:
                        return fail(block=index, row=r, cell=c, what=what, page=a, extracted=b)
    if len(truth.blocks) != len(got):
        return fail(what="block count", page=len(truth.blocks), extracted=len(got))
    return {"pass": True, **counts}


FIGURE_KEYS = ("ordinal", "name", "unit", "visible", "value", "skip", "period_start", "period_end", "members")


def check_figures(truth: page_truth.PageTruth, extraction: dict) -> dict:
    listed = extraction["figures"]
    for entry in listed:
        missing_keys = [k for k in FIGURE_KEYS if k not in entry]
        if missing_keys:
            raise Malformed(f"a figure lacks {missing_keys}")
    got = {f["ordinal"]: f for f in listed}
    if len(got) != len(listed):
        raise Malformed("an ordinal is listed twice")
    different = []
    for figure in truth.figures:
        have = got.get(figure.ordinal)
        if have is None:
            continue
        context = figure.context
        want = {"name": figure.name, "unit": figure.unit_ref, "visible": figure.visible, "skip": figure.skip,
                "period_start": context.period_start if context else None,
                "period_end": context.period_end if context else None,
                "members": [list(m) for m in context.members] if context else []}
        same = all(have[k] == v for k, v in want.items() if k != "members")
        same = same and isinstance(have["members"], list) and sorted(map(list, have["members"])) == want["members"]
        if figure.value is None:
            same = same and have["value"] is None
        else:
            try:
                same = same and have["value"] is not None and Decimal(str(have["value"])) == figure.value
            except (InvalidOperation, ValueError):
                same = False
        if not same:
            different.append(figure.ordinal)
    expected = {f.ordinal for f in truth.figures}
    missing, extra = sorted(expected - got.keys()), sorted(got.keys() - expected)
    skipped: dict[str, int] = {}
    for figure in truth.figures:
        if figure.skip:
            skipped[figure.skip] = skipped.get(figure.skip, 0) + 1
    return {"pass": not (missing or extra or different), "page": len(expected), "extracted": len(got),
            "page_without_value": skipped, "missing": missing, "extra": extra, "different": different}


def check(markup: str, extraction: dict) -> dict:
    """Every check for one filing. An extraction that is not in the contract's
    shape fails every check with the reason; it never raises."""
    truth = page_truth.read_page(markup)
    notes = {"nested_tables": truth.nested_tables, "words_outside_cells": truth.words_outside_cells}
    try:
        structure = check_structure(truth, extraction)
        figures = check_figures(truth, extraction)
    except (Malformed, KeyError, TypeError, AttributeError, ValueError, IndexError) as error:
        reason = f"malformed extraction: {type(error).__name__}: {str(error)[:200]}"
        return {"structure": {"pass": False, **page_counts(truth), "difference": {"what": reason}},
                "figures": {"pass": False, "page": len(truth.figures), "malformed": reason}, "page": notes}
    return {"structure": structure, "figures": figures, "page": notes}


def summarise(results: dict[str, dict], unchecked: int) -> dict:
    """Counts across filings and whether the pass marks are met. Every number
    is summed from the per-filing results. `unchecked` is how many filings the
    run should have covered and did not; any at all means the marks are not met.
    """
    total = lambda key: sum(r["structure"].get(key, 0) for r in results.values())
    without_value: dict[str, int] = {}
    for r in results.values():
        for reason, n in r["figures"].get("page_without_value", {}).items():
            without_value[reason] = without_value.get(reason, 0) + n
    every = len(results)
    summary = {
        "filings": every,
        "unchecked": unchecked,
        "structure_pass": sum(r["structure"]["pass"] for r in results.values()),
        "figures_pass": sum(r["figures"]["pass"] for r in results.values()),
        "page_tables": total("page_tables"), "page_rows": total("page_rows"), "page_cells": total("page_cells"),
        "page_words": total("page_words"),
        "figures_on_pages": sum(r["figures"]["page"] for r in results.values()),
        "figures_without_value": without_value,
    }
    # Pages with no words, or no tagged figure anywhere, have shown nothing
    # about extraction: that is not a pass.
    summary["met"] = bool(
        results and unchecked == 0
        and summary["structure_pass"] == every and summary["figures_pass"] == every
        and summary["page_words"] > 0 and summary["figures_on_pages"] > 0)
    return summary


def failure_rows(accession: str, result: dict) -> list[dict]:
    """One row for each failure in a filing's result, for the audit trail."""
    rows = []
    structure = result["structure"]
    if not structure["pass"]:
        rows.append({"accession": accession, "check": "structure", **structure["difference"]})
    figures = result["figures"]
    if "malformed" in figures:
        rows.append({"accession": accession, "check": "figures", "what": figures["malformed"]})
    for kind in ("missing", "extra", "different"):
        rows += [{"accession": accession, "check": "figures", "what": kind, "ordinal": o} for o in figures.get(kind, [])]
    return rows


def commit_state() -> dict:
    """The commit the run was made at, and whether the working tree differed from it."""
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": git("rev-parse", "--short", "HEAD"), "uncommitted_changes": None if status is None else bool(status)}


def write_audit(run: str, started: str, args: argparse.Namespace, summary: dict, results: dict[str, dict], absent: list[str]) -> Path:
    folder = AUDIT / run
    folder.mkdir(parents=True, exist_ok=True)
    rows = [row for accession in sorted(results) for row in failure_rows(accession, results[accession])]
    rows += [{"accession": accession, "check": "absent", "what": "no extraction file"} for accession in absent]
    with (folder / "failures.jsonl").open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps({"run": run, **row}, ensure_ascii=False) + "\n")
    entry = {"run": run, "started": started, **commit_state(), "extractions": str(args.extractions),
             "limit": args.limit, "failures_logged": len(rows), "summary": summary}
    with (AUDIT / "runs.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return folder


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--extractions", type=Path, required=True, help="directory of <accession>.json extractions")
    parser.add_argument("--limit", type=int, help="check only the first N filings; the run is then partial and cannot pass")
    args = parser.parse_args()
    now = datetime.now(UTC)
    run, started = f"{now:%Y%m%dT%H%M%SZ}", now.isoformat(timespec="seconds")

    db = sqlite3.connect(CATALOG)
    rows = db.execute(
        "SELECT d.accession, d.raw_path FROM documents d JOIN filings f USING (accession) "
        "WHERE d.is_main = 1 AND d.status = 'fetched' AND f.form IN ('10-K', '10-Q') "
        "AND lower(d.filename) LIKE '%.htm%' ORDER BY d.accession").fetchall()
    db.close()
    results: dict[str, dict] = {}
    absent: list[str] = []
    for accession, raw_path in rows[:args.limit]:
        path = args.extractions / f"{accession}.json"
        if not path.exists():
            absent.append(accession)
            continue
        markup = gzip.decompress((ROOT / raw_path).read_bytes()).decode("utf-8", errors="replace")
        try:
            extraction = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:                     # not JSON, not UTF-8, or a number too long to read
            extraction = {"unreadable": str(error)[:200]}   # fails every check as malformed
        results[accession] = check(markup, extraction)

    summary = summarise(results, unchecked=len(rows) - len(results))
    summary["limit"] = args.limit
    REPORTS.mkdir(parents=True, exist_ok=True)
    report = REPORTS / f"check_extraction-{run}.json"
    report.write_text(json.dumps({"summary": summary, "absent": absent, "filings": results}, indent=1))
    audit = write_audit(run, started, args, summary, results, absent)
    print(json.dumps(summary, indent=1))
    print(f"report: {report.relative_to(ROOT)}")
    print(f"audit trail: {audit.relative_to(ROOT)}/failures.jsonl and {AUDIT.relative_to(ROOT)}/runs.jsonl")
    if not results:
        return 2
    return 0 if summary["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
