"""Check an extraction of a filing against the filing's own page.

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

A table is kept exactly as the page has it: one row per <tr>, one cell per
<td> or <th>, each with its own spans. Nothing is folded, dropped or redrawn.
"figures" in a block or cell are ordinals: positions among the page's
ix:nonFraction elements. The "figures" list has one entry for every such
element, readable or not; "value" is a decimal string, or null with the
reason in "skip".

How an extraction is judged. Both sides are put into one canonical form
(page_truth.canonical for the page, canonical_extraction here for the
extraction) and their SHA-256 digests are compared. Equal digests pass.
Nothing is compared field by field, so no field can be forgotten. Putting an
extraction into canonical form forgives only what cannot matter: where prose
is broken into blocks, the order of members, the order of the figures list,
and how a number is spelled ("1.8120E+10" and "18120000000" are one value).
Types are held strictly: a value is a string, an ordinal an integer, visible
a boolean.

The page side is not read again on every run. audit/page_readings.jsonl pins,
for each filing, the digest of its page and the digest of its reading. The
page digest is the SHA-256 of the page in canonical form
(filingqa.source_digest.canonical): the SEC adds a script tag before </body>
that changes from one download to the next, so that tag is left out. A page
downloaded again therefore matches its pin unless its content changed. A check
hashes the page, confirms it is the page that was pinned, and compares the
extraction's digest with the pinned one. Only on a mismatch is
the page read again, to confirm the reader still gives the pinned digest and
to say where the two forms first differ.

Pinning is a deliberate act. `--pin --reason TEXT` writes the table and adds a
line to audit/pins.jsonl; it refuses to change a digest that is already
pinned, or to drop a filing that is pinned, unless `--repin` is given too. The table is the answer key, so a check
first confirms it is the table the last logged pin wrote (its SHA-256 equals
that line's table_sha256) and that no filing is listed twice. If not, nothing
is checked and the run is logged as refused. A row pinned by another version
of the page reader fails its filing as reader_changed.

What a run covers is the catalog: every fetched main page of a 10-K or 10-Q
it lists. A catalog that holds part of the pinned corpus (some companies, some
filings) is checked as that part. Pinned filings outside it are not checked;
the run counts them as pinned_outside_scope, so a run over the whole corpus is
one where that count is 0. A catalogued filing with no pin fails as
not_pinned.

Every block and cell carries a "figures" list, empty when it holds none.

Pass mark (owner, 2026-11-27): every filing's digest equals its pin, in a run
that covered every filing in its scope.

Usage:
    check_extraction.py --extractions DIR [--limit N] [--root DIR]     DIR/<accession>.json
    check_extraction.py --pin --reason TEXT [--repin] [--root DIR]

--root (default: the repository) is the folder that holds data/ and audit/:
the catalog is <root>/data/catalog.sqlite, page paths in it are relative to
<root>, the pin table and its log are <root>/audit/page_readings.jsonl and
<root>/audit/pins.jsonl, and the run log is <root>/data/check_extraction/.
Exit 0 only when every filing was checked and passed; 1 when any failed, was
not pinned, or the run was partial; 2 when nothing was checked.

Run log, under <root>/data/check_extraction/ (data/ is not in git, so a check
never changes a tracked file; only --pin writes under audit/): every run
appends one line to runs.jsonl, including a run that crashed, and writes
<run>/failures.jsonl, one line per difference found (at most
MAX_DIFFERENCES per filing for its blocks and again for its figures, with a
line saying so when there were more).
"""
import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import page_truth

if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from filingqa import source_digest  # noqa: E402

# The repository this script runs from. The commit a run logs is this code's,
# whatever --root points at.
CODE = Path(__file__).resolve().parent.parent
ROOT = CODE
CATALOG = ROOT / "data" / "catalog.sqlite"
AUDIT = ROOT / "data" / "check_extraction"     # run log; data/ is not in git
PINS = ROOT / "audit" / "page_readings.jsonl"
PIN_LOG = ROOT / "audit" / "pins.jsonl"
MAX_DIFFERENCES = 20     # listed per filing for the blocks, and again for the figures
MAX_LOGGED_CHARS = 400
SHOWN = 12   # list items shown either side of a difference
# A value is a plain decimal number in ASCII: no spaces, no digit grouping,
# no digits of other scripts, and an exponent of at most three digits, so a
# value cannot expand into a million zeros. Longer than MAX_VALUE_CHARS is not
# a figure.
PLAIN_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]{1,3})?", re.ASCII)
MAX_VALUE_CHARS = 60
# What a broken extraction can raise while being put into canonical form or
# hashed: a number out of range, text that cannot be encoded, nesting too deep.
BAD_INPUT = (ValueError, ArithmeticError, RecursionError)
FIGURE_KEYS = ("ordinal", "name", "unit", "visible", "value", "skip", "period_start", "period_end", "members")


class Malformed(Exception):
    """The extraction is not in the shape the contract states."""


class PinsNotTrusted(Exception):
    """The pin table cannot be used as the answer key."""


def need(condition: bool, message: str) -> None:
    if not condition:
        raise Malformed(message)


def is_text(value: object) -> bool:
    return isinstance(value, str)


def is_ordinals(value: object) -> bool:
    return isinstance(value, list) and all(type(o) is int and o >= 0 for o in value)


def is_span(value: object) -> bool:
    return type(value) is int and value >= 1


def words_of(text: object) -> list[str]:
    need(is_text(text), "text is not a string")
    return text.translate(page_truth.ZERO_WIDTH).split()


def canonical_figure(entry: object) -> dict:
    need(isinstance(entry, dict), "a figure is not an object")
    missing = [k for k in FIGURE_KEYS if k not in entry]
    need(not missing, f"a figure lacks {missing}")
    need(type(entry["ordinal"]) is int and entry["ordinal"] >= 0, "a figure's ordinal is not a whole number")
    need(is_text(entry["name"]), "a figure's name is not a string")
    need(type(entry["visible"]) is bool, "a figure's visible is not true or false")
    for key in ("unit", "skip", "period_start", "period_end"):
        need(entry[key] is None or is_text(entry[key]), f"a figure's {key} is not a string or null")
    members = entry["members"]
    need(isinstance(members, list) and all(isinstance(m, list) and len(m) == 2 and all(map(is_text, m)) for m in members),
         "a figure's members are not a list of [axis, member] pairs")
    value = entry["value"]
    if value is not None:
        need(is_text(value), "a figure's value is not a string or null")
        need(len(value) <= MAX_VALUE_CHARS and PLAIN_NUMBER.fullmatch(value) is not None,
             "a figure's value is not a plain number")
        try:
            value = page_truth.decimal_text(Decimal(value))
        except (InvalidOperation, ValueError, ArithmeticError):
            raise Malformed("a figure's value is not a number in range") from None
    return {**{k: entry[k] for k in FIGURE_KEYS}, "value": value, "members": sorted(list(m) for m in members)}


def canonical_extraction(extraction: object) -> dict:
    """The extraction in the canonical form of page_truth.canonical, or Malformed."""
    need(isinstance(extraction, dict), "the extraction is not an object")
    need(isinstance(extraction.get("blocks"), list), "blocks is not a list")
    need(isinstance(extraction.get("figures"), list), "figures is not a list")
    blocks: list[dict] = []
    for block in extraction["blocks"]:
        need(isinstance(block, dict), "a block is not an object")
        if block.get("kind") == "prose":
            need(is_ordinals(block.get("figures")), "a prose block's figures are not a list of ordinals")
            if not blocks or blocks[-1]["kind"] != "prose":
                blocks.append({"kind": "prose", "words": [], "figures": []})
            blocks[-1]["words"] += words_of(block.get("text"))
            blocks[-1]["figures"] += block["figures"]
        elif block.get("kind") == "table":
            need(isinstance(block.get("rows"), list), "a table's rows are not a list")
            rows = []
            for row in block["rows"]:
                need(isinstance(row, list), "a table row is not a list")
                cells = []
                for cell in row:
                    need(isinstance(cell, dict), "a cell is not an object")
                    need(is_span(cell.get("colspan")) and is_span(cell.get("rowspan")), "a span is not a positive integer")
                    need(is_ordinals(cell.get("figures")), "a cell's figures are not a list of ordinals")
                    cells.append({"colspan": cell["colspan"], "rowspan": cell["rowspan"],
                                  "words": words_of(cell.get("text")), "figures": list(cell["figures"])})
                rows.append(cells)
            blocks.append({"kind": "table", "rows": rows})
        else:
            raise Malformed(f"unknown block kind {block.get('kind')!r}")
    blocks = [b for b in blocks if b["kind"] == "table" or b["words"] or b["figures"]]
    figures = sorted((canonical_figure(entry) for entry in extraction["figures"]), key=lambda f: f["ordinal"])
    need(all(a["ordinal"] != b["ordinal"] for a, b in zip(figures, figures[1:])), "an ordinal is listed twice")
    return {"blocks": blocks, "figures": figures}


def brief(value: object) -> object:
    """A value as it is logged: itself when short, else its kind and size, so
    one audit row cannot carry a whole table or page of prose."""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
        if len(text) > MAX_LOGGED_CHARS:
            return f"({type(value).__name__} of {len(value)} items, {len(text)} characters)"
    elif isinstance(value, str) and len(value) > MAX_LOGGED_CHARS:
        return value[:MAX_LOGGED_CHARS] + f"... ({len(value)} characters)"
    return value


def same(a: object, b: object) -> bool:
    """Equal and of the same type: in Python 1 == True, and a form must not."""
    return type(a) is type(b) and a == b


def differences(page: object, got: object, path: str = "", limit: int = MAX_DIFFERENCES + 1) -> list[dict]:
    """Where two canonical forms differ, as paths into them, in order, up to `limit`.

    Knows nothing about filings: it walks objects and lists. A list of plain
    values (the words of a run) is reported once, at its first differing item,
    with the items around it.
    """
    if type(page) is not type(got):
        return [{"path": path, "page": brief(page), "extracted": brief(got)}]
    if isinstance(page, dict):
        found: list[dict] = []
        for key in sorted(page.keys() | got.keys()):
            here = f"{path}.{key}" if path else key
            if key not in page or key not in got:
                found.append({"path": here, "page": brief(page.get(key, "(absent)")), "extracted": brief(got.get(key, "(absent)"))})
            else:
                found += differences(page[key], got[key], here, limit - len(found))
            if len(found) >= limit:
                break
        return found[:limit]
    if isinstance(page, list):
        if all(not isinstance(item, (dict, list)) for item in page + got):
            if len(page) == len(got) and all(map(same, page, got)):
                return []
            at = next((i for i, (a, b) in enumerate(zip(page, got)) if not same(a, b)), min(len(page), len(got)))
            window = slice(max(0, at - SHOWN), at + SHOWN)
            return [{"path": f"{path}[{at}]", "page_length": len(page), "extracted_length": len(got),
                     "page": brief(page[window]), "extracted": brief(got[window])}]
        found = []
        if len(page) != len(got):
            found.append({"path": path, "what": "length", "page": len(page), "extracted": len(got)})
        for index, (a, b) in enumerate(zip(page, got)):
            if len(found) >= limit:
                break
            found += differences(a, b, f"{path}[{index}]", limit - len(found))
        return found[:limit]
    return [] if same(page, got) else [{"path": path, "page": brief(page), "extracted": brief(got)}]


def counts_of(form: dict) -> dict:
    tables = [b for b in form["blocks"] if b["kind"] == "table"]
    cells = [c for t in tables for row in t["rows"] for c in row]
    without_value: dict[str, int] = {}
    for figure in form["figures"]:
        if figure["skip"]:
            without_value[figure["skip"]] = without_value.get(figure["skip"], 0) + 1
    return {"tables": len(tables), "rows": sum(len(t["rows"]) for t in tables), "cells": len(cells),
            "words": sum(len(b["words"]) for b in form["blocks"] if b["kind"] == "prose") + sum(len(c["words"]) for c in cells),
            "figures": len(form["figures"]), "figures_without_value": without_value}


def read_page_bytes(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())


def reading_of(page: bytes) -> dict:
    return page_truth.canonical(page_truth.read_page(page.decode("utf-8", errors="replace")))


def page_digest(page: bytes) -> str:
    """The digest a pin holds for a page: SHA-256 of its canonical form, which
    leaves out the script tag the SEC adds to every download."""
    return hashlib.sha256(source_digest.canonical(page)[0]).hexdigest()


def pin_row(accession: str, page: bytes) -> dict:
    form = reading_of(page)
    return {"accession": accession, "page_sha256": page_digest(page),
            "reading_sha256": page_truth.digest(form), "reader_version": page_truth.READER_VERSION, **counts_of(form)}


PIN_LOG_KEYS = ("when", "reason", "reader_version", "filings", "table_sha256")


def parse_pins(text: str) -> dict[str, dict]:
    try:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        pins = {row["accession"]: row for row in rows}
    except (ValueError, KeyError, TypeError) as error:
        raise PinsNotTrusted(f"the pin table cannot be read: {type(error).__name__}: {str(error)[:120]}") from None
    if len(pins) != len(rows):
        raise PinsNotTrusted("a filing is listed twice in the pin table")
    return pins


def trusted_pins() -> tuple[dict[str, dict], str | None]:
    """The pin table and its SHA-256, after confirming it is the table the
    last logged pin wrote. A table edited by any other means is refused."""
    if not PINS.exists():
        return {}, None
    raw = PINS.read_bytes()
    table = hashlib.sha256(raw).hexdigest()
    try:
        lines = [line for line in PIN_LOG.read_text(encoding="utf-8").splitlines() if line.strip()] if PIN_LOG.exists() else []
        last = json.loads(lines[-1]) if lines else None
    except ValueError:
        raise PinsNotTrusted("the last line of the pin log cannot be read") from None
    if not isinstance(last, dict) or any(key not in last for key in PIN_LOG_KEYS):
        raise PinsNotTrusted("the pin table has no complete log line for its pinning")
    if last["table_sha256"] != table:
        raise PinsNotTrusted("the pin table is not the one the last logged pin wrote; it was changed without --pin")
    pins = parse_pins(raw.decode("utf-8", errors="replace"))
    if last["filings"] != len(pins):
        raise PinsNotTrusted("the pin log's count of filings does not match the pin table")
    return pins, table


def failed(failure: str, what: str, **extra: object) -> dict:
    return {"pass": False, "failure": failure, "differences": [{"path": "", "what": what}], **extra}


def check_filing(pin: dict | None, page: bytes, extraction: object) -> dict:
    """Verdict for one filing. `extraction` is the parsed JSON, or a Malformed
    saying why it could not be parsed. Never raises for a bad extraction."""
    if pin is None:
        return failed("not_pinned", "this filing has no pinned reading")
    pinned = {"pinned": pin["reading_sha256"]}
    if pin.get("reader_version") != page_truth.READER_VERSION:
        return failed("reader_changed", f"pinned by reader version {pin.get('reader_version')}, "
                      f"this is version {page_truth.READER_VERSION}; pin again deliberately", **pinned)
    if page_digest(page) != pin["page_sha256"]:
        return failed("page_changed", "the page's content is not the content that was pinned", **pinned)
    try:
        if isinstance(extraction, Malformed):
            raise extraction
        form = canonical_extraction(extraction)
        extracted = page_truth.digest(form)
    except (Malformed, *BAD_INPUT) as error:
        return failed("malformed", f"malformed extraction: {type(error).__name__}: {str(error)[:200]}", **pinned)
    if extracted == pin["reading_sha256"]:
        return {"pass": True, "differences": [], "extracted": extracted, **pinned}
    # Read the page again only now, to say where the two differ, and first
    # confirm the reader still gives what was pinned.
    reading = reading_of(page)
    if page_truth.digest(reading) != pin["reading_sha256"]:
        return failed("reader_changed", "the page reader no longer gives the pinned reading; pin again deliberately",
                      extracted=extracted, **pinned)
    # Blocks and figures are listed under separate caps, so a page of table
    # differences cannot crowd out the figure differences or the reverse.
    parts = [differences(reading[key], form[key], key) for key in ("blocks", "figures")]
    return {"pass": False, "failure": "differs", "differences": [d for part in parts for d in part[:MAX_DIFFERENCES]],
            "more_differences": any(len(part) > MAX_DIFFERENCES for part in parts), "extracted": extracted, **pinned}


def summarise(results: dict[str, dict], pins: dict[str, dict], unchecked: int, outside: int = 0) -> dict:
    """Counts across filings and the verdict. Page counts are summed from the
    pinned rows of the filings checked. `unchecked` is how many filings the run
    should have covered and did not; any at all means the run did not pass.
    `outside` is how many pinned filings the catalog does not list: they are
    outside the run's scope and are counted, not failed."""
    checked = [pins[a] for a in results if a in pins]

    def total(key):
        return sum(row[key] for row in checked)

    without_value: dict[str, int] = {}
    for row in checked:
        for reason, n in row["figures_without_value"].items():
            without_value[reason] = without_value.get(reason, 0) + n
    by_failure: dict[str, int] = {}
    for r in results.values():
        if not r["pass"]:
            by_failure[r["failure"]] = by_failure.get(r["failure"], 0) + 1
    summary = {"filings": len(results), "unchecked": unchecked, "pinned_outside_scope": outside,
               "passed": sum(r["pass"] for r in results.values()),
               "failed": by_failure, "page_tables": total("tables"), "page_rows": total("rows"), "page_cells": total("cells"),
               "page_words": total("words"), "page_figures": total("figures"), "figures_without_value": without_value}
    # Pages with no words or no tagged figure have shown nothing about
    # extraction: that is not a pass.
    summary["met"] = bool(results and unchecked == 0 and summary["passed"] == len(results)
                          and summary["page_words"] > 0 and summary["page_figures"] > 0)
    return summary


def failure_rows(accession: str, result: dict) -> list[dict]:
    """One row for each difference found in a filing, for the audit trail."""
    if result["pass"]:
        return []
    rows = [{"accession": accession, "failure": result["failure"], **difference} for difference in result["differences"]]
    if result.get("more_differences"):
        rows.append({"accession": accession, "failure": result["failure"], "path": "",
                     "what": f"more differences than listed; at most {MAX_DIFFERENCES} are listed for blocks and for figures"})
    return rows


def commit_state() -> dict:
    """The commit of the code making the run (the repository this script is
    in, not --root), and whether anything in that checkout differed from it,
    files not yet added to git included. The folders runs write their logs to
    are left out, since that must not read as a change to the code; the pin
    table and the pin log are not left out."""
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", "-C", str(CODE), *args], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    status = git("status", "--porcelain", "--", ".", ":(exclude)audit/check_extraction", ":(exclude)audit/tests")
    return {"commit": git("rev-parse", "--short", "HEAD"), "uncommitted_changes": None if status is None else bool(status)}


def new_run_folder(now: datetime) -> Path:
    """A folder no earlier run has, so two runs in one second cannot share one."""
    AUDIT.mkdir(parents=True, exist_ok=True)
    stamp, n = f"{now:%Y%m%dT%H%M%SZ}", 1
    while True:
        folder = AUDIT / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            n += 1


def append_line(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")


def use_root(root: Path) -> None:
    """Point the checker at <root>/data and <root>/audit. Sets nothing when
    <root>/data/catalog.sqlite is not a file."""
    catalog = root / "data" / "catalog.sqlite"
    if not catalog.is_file():
        raise ValueError(f"no catalog under {root}")

    global ROOT, CATALOG, AUDIT, PINS, PIN_LOG
    ROOT = root
    CATALOG = catalog
    AUDIT = root / "data" / "check_extraction"
    PINS = root / "audit" / "page_readings.jsonl"
    PIN_LOG = root / "audit" / "pins.jsonl"


def catalog_pages() -> list[tuple[str, str]]:
    db = sqlite3.connect(CATALOG)
    rows = db.execute(
        "SELECT d.accession, d.raw_path FROM documents d JOIN filings f USING (accession) "
        "WHERE d.is_main = 1 AND d.status = 'fetched' AND f.form IN ('10-K', '10-Q') "
        "AND lower(d.filename) LIKE '%.htm%' ORDER BY d.accession").fetchall()
    db.close()
    return rows


_run_pins: ContextVar[dict[str, dict] | None] = ContextVar("_run_pins", default=None)


def expected_accessions() -> tuple[list[str], dict[str, str]]:
    """The accessions in run_check order and the page path for each catalogued accession."""
    pins = _run_pins.get()
    if pins is None:
        pins, _ = trusted_pins()
    catalog = dict(catalog_pages())
    return sorted(catalog.keys() | pins.keys()), catalog


def run_pin(args: argparse.Namespace, now: datetime) -> int:
    if not (args.reason or "").strip():
        print("--pin needs --reason: say why the pinned readings are being written", file=sys.stderr)
        return 1
    try:
        old = parse_pins(PINS.read_text(encoding="utf-8", errors="replace")) if PINS.exists() else {}
    except PinsNotTrusted as broken:
        # A table that cannot be read cannot be compared with, so replacing it
        # is a change to every row and needs the same explicit permission.
        if not args.repin:
            print(f"{broken}; nothing written. Give --repin to replace it on purpose.", file=sys.stderr)
            return 1
        old = {}
    new = {accession: pin_row(accession, read_page_bytes(ROOT / raw_path)) for accession, raw_path in catalog_pages()}
    changed = sorted(a for a in new.keys() & old.keys() if new[a] != old[a])
    removed = sorted(old.keys() - new.keys())
    if (changed or removed) and not args.repin:
        # Dropping a filing from the answer key shrinks what a run must cover,
        # so it needs the same explicit permission as changing one.
        print(f"{len(changed)} pinned readings would change and {len(removed)} would be removed "
              f"(first: {(changed + removed)[0]}); nothing written. Give --repin to do that on purpose.", file=sys.stderr)
        return 1
    PINS.parent.mkdir(parents=True, exist_ok=True)
    PINS.write_text("".join(json.dumps(new[a], ensure_ascii=False, sort_keys=True) + "\n" for a in sorted(new)), encoding="utf-8")
    entry = {"when": now.isoformat(timespec="seconds"), **commit_state(), "reason": args.reason.strip(),
             "reader_version": page_truth.READER_VERSION, "filings": len(new), "added": len(new.keys() - old.keys()),
             "changed": len(changed), "removed": len(removed),
             "table_sha256": hashlib.sha256(PINS.read_bytes()).hexdigest()}
    append_line(PIN_LOG, entry)
    print(json.dumps(entry, indent=1))
    return 0


class Listing:
    def __init__(self) -> None:
        self._digest = hashlib.sha256()

    def add(self, accession: str, raw: bytes) -> None:
        self._digest.update(accession.encode() + b"\0" + hashlib.sha256(raw).digest())

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def run_check(args: argparse.Namespace, now: datetime) -> int:
    folder = new_run_folder(now)
    entry = {"run": folder.name, "started": now.isoformat(timespec="seconds"), **commit_state(),
             "extractions": str(args.extractions), "limit": args.limit, "status": "crashed"}
    results: dict[str, dict] = {}
    logged = 0
    listing = Listing()
    try:
        try:
            pins, entry["pins_sha256"] = trusted_pins()
        except PinsNotTrusted as refusal:
            entry.update(status="refused", error=str(refusal))
            print(f"refused: {refusal}", file=sys.stderr)
            return 1
        # Use the same pin snapshot for visit order, verdicts, and the audit digest.
        with _run_pins.set(pins):
            visited, catalog = expected_accessions()
        # The scope is the catalog; pinned filings it does not list are counted, not checked.
        expected = [accession for accession in visited if accession in catalog]
        outside = len(visited) - len(expected)
        with (folder / "failures.jsonl").open("w", encoding="utf-8") as failures:
            for accession in expected[:args.limit]:
                path = args.extractions / f"{accession}.json"
                if not path.is_file():
                    result = failed("absent", "no extraction file")
                else:
                    raw = path.read_bytes()
                    listing.add(accession, raw)
                    try:
                        extraction: object = json.loads(raw.decode("utf-8"))
                    except BAD_INPUT as error:      # not JSON, not UTF-8, a number too long, nesting too deep
                        extraction = Malformed(f"unreadable JSON: {type(error).__name__}: {str(error)[:120]}")
                    result = check_filing(pins.get(accession), read_page_bytes(ROOT / catalog[accession]), extraction)
                results[accession] = result
                for row in failure_rows(accession, result):
                    failures.write(json.dumps({"run": folder.name, **row}, ensure_ascii=False) + "\n")
                    logged += 1
                failures.flush()
        summary = summarise(results, pins, unchecked=len(expected) - len(results), outside=outside)
        entry.update(status="completed", summary=summary)
    except BaseException as error:
        entry["error"] = f"{type(error).__name__}: {str(error)[:300]}"
        raise
    finally:
        # Written whatever happened, so a run that crashed still leaves its
        # line and the failures it had found.
        entry.update(filings_checked=len(results), failures_logged=logged, extractions_sha256=listing.hexdigest())
        append_line(AUDIT / "runs.jsonl", entry)
    print(json.dumps(summary, indent=1))
    print(f"run log: {folder / 'failures.jsonl'} and {AUDIT / 'runs.jsonl'}")
    if not results:
        return 2
    return 0 if summary["met"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--extractions", type=Path, help="directory of <accession>.json extractions to check")
    what.add_argument("--pin", action="store_true", help="read every page and write the table of pinned readings")
    parser.add_argument("--limit", type=int, help="check only the first N filings; the run is then partial and cannot pass")
    parser.add_argument("--reason", help="with --pin: why the readings are being pinned")
    parser.add_argument("--repin", action="store_true", help="with --pin: allow readings that are already pinned to change")
    parser.add_argument("--root", type=Path,
                        help="folder holding data/ and audit/ (default: the repository); the run log goes to <root>/data/check_extraction")
    args = parser.parse_args()
    if args.root is not None:
        try:
            use_root(args.root.resolve())
        except ValueError as error:
            parser.error(str(error))
    now = datetime.now(UTC)
    return run_pin(args, now) if args.pin else run_check(args, now)


if __name__ == "__main__":
    sys.exit(main())
