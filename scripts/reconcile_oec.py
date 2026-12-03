"""Check each supplied filing (the OEC) against the original SEC page held on disk,
and record which filings in the catalog are OEC filings.

An OEC file names its source in its header (`URL:`). The page at that address is
held gzip-compressed, either by the downloader (`documents.raw_path`) or under
data/raw/eliza_originals/. A filing is confirmed when the page's bytes match a
recorded hash and the whole OEC text, from the cover page on, is contained in
the page's text with little of the page left over.

The comparison is on letters and digits only. It does not prove punctuation
(decimal points, minus signs, brackets), the part of an OEC body before the
cover page, or that the header describes the filing.

The OEC folder is not in git. Unzip edgar_corpus.zip (untracked too) and pass the
folder with --oec DIR; the default is <repo>/edgar_corpus. The store does not use
this step's output.

Without --write nothing in the catalog changes. The report is written before any
catalog write. Exit codes: 0 every filing confirmed; 1 at least one was not; 2
the OEC folder, its manifest or one of its headers could not be read; 3 the
catalog write failed (the report says so and the table is unchanged).
"""
import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

from filing_text import UnclosedElement, decode, html_to_text

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "catalog.sqlite"
OEC = ROOT / "edgar_corpus"
ORIGINALS = ROOT / "data" / "raw" / "eliza_originals"
REPORTS = ROOT / "data" / "reports"

SEPARATOR = "=" * 60
# Text before the cover page in an OEC body is the filing's hidden machine data,
# which the converter drops from the original, so comparison starts here.
COVER = re.compile(r"UNITED\s*STATES\s*SECURITIES\s*AND\s*EXCHANGE\s*COMMISSION", re.I)
# Comparison is on letters and digits only: the two texts were made by different
# converters and differ in spacing, line breaks and cell separators.
WINDOW_CHARS = 120
WINDOWS = 300
# The verdict is exact: the whole normalised OEC text must be one unbroken part
# of the normalised page. The sampled shares are kept as diagnostics, to show how
# far apart two texts are when they are not the same filing (the same company's
# next quarter scores about 0.8).
# Below this length a match would mean little.
MIN_COMPARED_CHARS = 1000
# Share of the page's text allowed beyond the OEC text. Measured on the supplied
# corpus: at most 61 characters, 0.00015 of the page. The bound is about six times
# that, which still refuses an OEC text missing a paragraph.
MAX_PAGE_EXTRA_SHARE = 0.001

TABLE_SQL = """
CREATE TABLE oec_filings (
  accession TEXT PRIMARY KEY,
  oec_file TEXT NOT NULL,
  ticker TEXT NOT NULL,
  form TEXT NOT NULL,
  filing_date TEXT NOT NULL,
  url TEXT NOT NULL,
  original_path TEXT,
  original_sha256 TEXT,
  -- confirmed | differs | too_short | hash_not_recorded | original_absent | original_corrupt | unreadable
  status TEXT NOT NULL,
  oec_in_original REAL,              -- diagnostic: share of sampled OEC windows found in the page text
  original_in_oec REAL,              -- diagnostic: share of sampled page windows found in the OEC text
  contained INTEGER,                 -- 1 when the whole OEC text is one unbroken part of the page text
  page_extra_share REAL,             -- share of the page text that is not the OEC text
  -- 1 when the header's company name occurs in the first 6,000 characters of the
  -- page text. Not the registrant: a name can appear there for another reason.
  company_name_near_top INTEGER,
  in_catalog INTEGER NOT NULL,       -- 1 when `filings` has this accession
  header_disagreements TEXT,         -- JSON list; empty when the header agrees with the catalog
  checked_at TEXT NOT NULL
)"""
# One row, written in the same transaction as oec_filings. Its absence means no
# reconciliation has been stored, which is not the same as "nothing is OEC".
MARKER_SQL = """
CREATE TABLE IF NOT EXISTS oec_reconciliation (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  checked_at TEXT NOT NULL,
  oec_files INTEGER NOT NULL,
  confirmed INTEGER NOT NULL
)"""
# Where a filing came from, for everything downstream that reports provenance.
# It covers filings in the catalog only; an OEC filing whose company is not
# catalogued is in oec_filings with in_catalog = 0 and has no row here.
VIEW_SQL = """
CREATE VIEW filing_origin AS
SELECT f.accession,
       CASE WHEN (SELECT COUNT(*) FROM oec_reconciliation) = 0 THEN 'not reconciled'
            WHEN o.status = 'confirmed' THEN 'OEC'
            WHEN o.accession IS NOT NULL THEN 'OEC (unconfirmed)'
            ELSE 'added' END AS origin
FROM filings f LEFT JOIN oec_filings o USING (accession)"""


def normalise(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def coverage(needle_text: str, haystack: str) -> float | None:
    """Share of evenly spaced windows of needle_text that occur in haystack.

    Both arguments are already normalised. None when needle_text is too short to
    sample, which is a different result from 0.0.
    """
    span = len(needle_text) - WINDOW_CHARS
    if span <= 0:
        return None
    count = min(WINDOWS, span)
    starts = [span * i // count for i in range(count)]
    found = sum(needle_text[s:s + WINDOW_CHARS] in haystack for s in starts)
    return found / count


def compare(oec_body: str, page_text: str) -> dict:
    """Verdict and measurements for one OEC body (from the cover page on) against
    the text of its page."""
    supplied, page = normalise(oec_body), normalise(page_text)
    out = {"oec_in_original": coverage(supplied, page), "original_in_oec": coverage(page, supplied),
           "contained": None, "page_extra_share": None}
    if len(supplied) < MIN_COMPARED_CHARS or len(page) < MIN_COMPARED_CHARS:
        out["status"] = "too_short"
        return out
    out["contained"] = int(supplied in page)
    out["page_extra_share"] = (len(page) - len(supplied)) / len(page) if out["contained"] else None
    ok = out["contained"] and out["page_extra_share"] <= MAX_PAGE_EXTRA_SHARE
    out["status"] = "confirmed" if ok else "differs"
    return out


def read_oec(path: Path) -> dict:
    """Header fields and body of one OEC file. Raises ValueError on a file that
    has no separator, no URL or no accession number in the URL."""
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition(SEPARATOR)
    if not sep:
        raise ValueError("no separator line")
    fields = dict(line.split(": ", 1) for line in head.strip().splitlines() if ": " in line)
    url = fields.get("URL", "")
    digits = re.search(r"/(\d{18})/", url)
    if not digits:
        raise ValueError("no accession number in URL")
    a = digits.group(1)
    cover = COVER.search(body)
    return {
        "accession": f"{a[:10]}-{a[10:12]}-{a[12:]}",
        "url": url,
        "document": url.rsplit("/", 1)[1],
        "url_cik": int(re.search(r"/data/(\d+)/", url).group(1)),
        "fields": fields,
        "body": body[cover.start():] if cover else body,
    }


def find_original(db: sqlite3.Connection, accession: str, document: str) -> tuple[Path | None, str | None]:
    """Path and recorded SHA-256 of the held page, from the downloader's record
    first and the separately fetched set second."""
    row = db.execute(
        "SELECT raw_path, sha256 FROM documents WHERE accession=? AND filename=? AND status='fetched'",
        (accession, document)).fetchone()
    if row and row[0]:
        p = Path(row[0])
        return (p if p.is_absolute() else ROOT / p), row[1]
    p = ORIGINALS / f"{accession}__{document}.gz"
    recorded = None
    manifest = ORIGINALS / "manifest.json"
    if manifest.exists():
        for m in json.loads(manifest.read_text())["rows"]:
            if m["accession"] == accession:
                recorded = m.get("sha256")
    return (p if p.exists() else None), recorded


def check_one(db: sqlite3.Connection, path: Path, now: str) -> dict:
    oec = read_oec(path)
    f = oec["fields"]
    row = {
        "accession": oec["accession"], "oec_file": path.name, "ticker": f.get("Ticker", ""),
        "form": f.get("Filing Type", "").split(" ")[0], "filing_date": f.get("Filing Date", ""),
        "url": oec["url"], "original_path": None, "original_sha256": None, "status": "",
        "oec_in_original": None, "original_in_oec": None, "contained": None,
        "page_extra_share": None, "company_name_near_top": None,
        "in_catalog": 0, "header_disagreements": [], "checked_at": now,
    }
    cat = db.execute("SELECT form, filing_date, period_of_report, cik FROM filings WHERE accession=?",
                     (oec["accession"],)).fetchone()
    if cat:
        row["in_catalog"] = 1
        pairs = [("form", row["form"], cat[0]), ("filing_date", row["filing_date"], cat[1]),
                 ("cik", oec["url_cik"], cat[3])]
        if f.get("Report Period"):
            pairs.append(("period", f["Report Period"], cat[2]))
        row["header_disagreements"] = [
            {"field": k, "oec": a, "catalog": b} for k, a, b in pairs if str(a) != str(b)]
    if f.get("CIK") and int(f["CIK"]) != oec["url_cik"]:
        row["header_disagreements"].append({"field": "header_cik_vs_url", "oec": f["CIK"], "catalog": oec["url_cik"]})

    original, recorded = find_original(db, oec["accession"], oec["document"])
    if original is None or not original.exists():
        row["status"] = "original_absent"
        return row
    row["original_path"] = str(original.relative_to(ROOT))
    try:
        raw = gzip.decompress(original.read_bytes())
    except (OSError, EOFError, zlib.error):
        row["status"] = "original_corrupt"
        return row
    row["original_sha256"] = hashlib.sha256(raw).hexdigest()
    if not recorded:
        # Without a hash taken at download there is nothing to check the bytes against.
        row["status"] = "hash_not_recorded"
        return row
    if recorded != row["original_sha256"]:
        row["status"] = "original_corrupt"
        return row
    try:
        page_text = html_to_text(decode(raw)[0])
    except UnclosedElement:
        row["status"] = "unreadable"
        return row

    row.update(compare(oec["body"], page_text))
    company = normalise(f.get("Company", ""))
    row["company_name_near_top"] = int(bool(company) and company in normalise(page_text[:6000]))
    return row


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog="The OEC folder is the client-supplied corpus. It is not in git: unzip "
               "edgar_corpus.zip (also untracked) so that the folder holds manifest.json and "
               "the *.txt filings, and pass it with --oec. The store does not need this step; "
               "only the catalog's oec_* tables and the filing_origin view do.")
    ap.add_argument("--write", action="store_true", help="replace the oec_filings table with this run's result")
    ap.add_argument("--oec", type=Path, default=None, metavar="DIR",
                    help="the unzipped OEC folder (default: <repo>/edgar_corpus)")
    args = ap.parse_args(argv)
    oec = OEC if args.oec is None else args.oec

    if not oec.is_dir():
        print(f"OEC folder {str(oec)!r} not found. It is not in git: unzip edgar_corpus.zip "
              "and pass the folder with --oec DIR.", file=sys.stderr)
        return 2
    try:
        listed = json.loads((oec / "manifest.json").read_text())["files"]
    except (OSError, ValueError, KeyError) as e:
        print(f"cannot read the OEC manifest: {e}", file=sys.stderr)
        return 2
    present = sorted(p.name for p in oec.glob("*.txt"))
    if sorted(listed) != present:
        print(f"manifest and folder differ: {sorted(set(listed) ^ set(present))[:10]}", file=sys.stderr)
        return 2
    if not present:
        # Nothing to check is not "everything confirmed", and writing it would
        # replace a good table with an empty one.
        print("the OEC folder holds no filings", file=sys.stderr)
        return 2

    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=120)
    now = datetime.now(timezone.utc).isoformat()
    rows, unreadable_headers = [], []
    for name in present:
        try:
            rows.append(check_one(db, oec / name, now))
        except ValueError as e:  # a header this script cannot read; not a filing-level result
            unreadable_headers.append({"oec_file": name, "error": str(e)})
    db.close()

    by_status: dict[str, int] = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    confirmed = by_status.get("confirmed", 0)
    summary = {
        "checked_at": now, "oec_files": len(present), "rows": len(rows),
        "unreadable_headers": unreadable_headers, "by_status": by_status,
        "in_catalog": sum(r["in_catalog"] for r in rows),
        "company_name_not_near_top": [r["oec_file"] for r in rows if r["company_name_near_top"] == 0],
        "oec_not_in_catalog": [r["oec_file"] for r in rows if not r["in_catalog"]],
        "not_contained": [r["oec_file"] for r in rows if r["contained"] == 0],
        "highest_page_extra_share": max((r["page_extra_share"] for r in rows if r["page_extra_share"] is not None), default=None),
        "header_disagreements": [{"oec_file": r["oec_file"], "fields": r["header_disagreements"]}
                                 for r in rows if r["header_disagreements"]],
        "not_confirmed": [{k: r[k] for k in ("oec_file", "status", "oec_in_original", "original_in_oec")}
                          for r in rows if r["status"] != "confirmed"],
        "thresholds": {"min_compared_chars": MIN_COMPARED_CHARS, "max_page_extra_share": MAX_PAGE_EXTRA_SHARE,
                       "window_chars": WINDOW_CHARS, "windows": WINDOWS},
        "lowest_oec_in_original": min((r["oec_in_original"] for r in rows if r["oec_in_original"] is not None), default=None),
        "lowest_original_in_oec": min((r["original_in_oec"] for r in rows if r["original_in_oec"] is not None), default=None),
        "written_to_catalog": False,
    }

    REPORTS.mkdir(parents=True, exist_ok=True)
    report = REPORTS / f"reconcile_oec-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"

    def save() -> None:
        report.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))

    save()
    code = 0 if confirmed == len(present) else 1
    if unreadable_headers:
        # An unread file has no row, and a table without it would label its filing
        # 'added'. Nothing is written until every file can be read.
        print(f"{len(unreadable_headers)} OEC file(s) could not be read; catalog not written", file=sys.stderr)
        code = 2
    elif args.write:
        try:
            write_rows(DB, rows, summary)
        except sqlite3.Error as e:
            summary["write_error"] = f"{type(e).__name__}: {e}"
            save()
            print(f"catalog write failed, table unchanged: {e}", file=sys.stderr)
            code = 3
        else:
            summary["written_to_catalog"] = True
            save()
    print(json.dumps({k: summary[k] for k in ("oec_files", "rows", "by_status", "in_catalog", "oec_not_in_catalog",
                                              "not_contained", "highest_page_extra_share",
                                              "written_to_catalog")}))
    print("report:", report)
    return code


def write_rows(db_path: Path, rows: list[dict], summary: dict) -> None:
    """Replace oec_filings, the reconciliation marker and the origin view.

    The table is derived whole from the OEC folder, so it is dropped and rebuilt
    with the current columns. Everything, including the drop, is one transaction:
    a failure leaves the previous table, marker and view as they were. The
    transaction is opened by hand because sqlite3 does not open one for CREATE or
    DROP on its own.
    """
    wdb = sqlite3.connect(db_path, timeout=120)
    try:
        with wdb:
            wdb.execute("BEGIN IMMEDIATE")
            wdb.execute("DROP VIEW IF EXISTS filing_origin")
            wdb.execute("DROP TABLE IF EXISTS oec_filings")
            wdb.execute(TABLE_SQL)
            wdb.execute(MARKER_SQL)
            wdb.execute(VIEW_SQL)
            wdb.executemany(
                "INSERT INTO oec_filings VALUES (:accession,:oec_file,:ticker,:form,:filing_date,:url,"
                ":original_path,:original_sha256,:status,:oec_in_original,:original_in_oec,:contained,"
                ":page_extra_share,:company_name_near_top,:in_catalog,:header_disagreements,:checked_at)",
                [{**r, "header_disagreements": json.dumps(r["header_disagreements"])} for r in rows])
            wdb.execute("INSERT OR REPLACE INTO oec_reconciliation VALUES (1,?,?,?)",
                        (summary["checked_at"], summary["oec_files"], summary["by_status"].get("confirmed", 0)))
    finally:
        wdb.close()

if __name__ == "__main__":
    sys.exit(main())
