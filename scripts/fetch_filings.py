"""Download catalogued filings from the SEC and keep the raw bytes.

For each filing: read its index page, record one `documents` row per file,
then save each wanted file gzip-compressed under data/raw/filings/ with its
SHA-256. Extraction is a separate step, so a parser change never needs
another download.

By default only what the store is built from is downloaded: 10-K and 10-Q
filings (amendments keep their base form in the catalog, so they are
included) and, of each, the HTML main document. That is the page
extract_filing.py and check_extraction.py read. The index page is always
kept, and every file it lists is recorded, so a later run with wider options
fetches the rest without reading the index again.

--forms all --all-documents restores the original download: every
catalogued form, and the main document plus every exhibit numbered EX-1 to
EX-99. Images and the XBRL data files (EX-101, EX-104, XML, Excel, zip) are
never fetched; they repeat the figures tagged inside the main document.

--limit N takes the N newest filings still to do (by filing date); with
--catalog-order it takes them in the original order instead.

SEC's archive host refuses requests without a declared contact. Set
SEC_CONTACT (an email address) in the environment or in the repository's .env.

Usage: python3 scripts/fetch_filings.py [--root DIR] [--tickers AAPL,NVDA]
           [--forms 10-K,10-Q | --forms all] [--all-documents] [--limit N] [--catalog-order]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    accession TEXT NOT NULL REFERENCES filings(accession),
    filename TEXT NOT NULL,
    sequence INTEGER,
    doc_type TEXT NOT NULL,       -- as SEC labels it: 10-K, EX-13.1, EX-99.1, GRAPHIC ...
    description TEXT,
    size_bytes INTEGER,
    is_main INTEGER NOT NULL,
    wanted INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | fetched | failed | skipped
    raw_path TEXT,                -- gzip of the bytes SEC served
    sha256 TEXT,                  -- of the uncompressed bytes
    text_path TEXT,
    PRIMARY KEY (accession, filename)
);
"""

SKIPPED_TYPES = ("EX-101", "EX-104", "GRAPHIC", "XML", "EXCEL", "ZIP", "JSON")
DEFAULT_FORMS = "10-K,10-Q"
# The documents a run fetches. MAIN_PAGE is the rule extract_filing.py and
# check_extraction.py select pages by; a main document filed as PDF is not
# read by them, so it is not fetched by default.
WANTED = "d.wanted = 1"
MAIN_PAGE = "d.wanted = 1 AND d.is_main = 1 AND lower(d.filename) LIKE '%.htm%'"
REQUESTS_PER_SECOND = 7   # SEC's stated limit is 10
WORKERS = 6
BATCH = 150

# Companies named in the brief's sample questions go first, then pharma.
PRIORITY_TICKERS = ("AAPL", "TSLA", "JPM", "NVDA")
ORDER = f"""
ORDER BY
  CASE WHEN c.tickers IN ({','.join(repr(t) for t in PRIORITY_TICKERS)}) THEN 0
       WHEN c.gics_sub_industry IN ('Pharmaceuticals','Biotechnology') OR c.sic IN ('2834','2836') THEN 0
       ELSE 1 END,
  CASE f.form WHEN '10-K' THEN 0 WHEN '10-Q' THEN 0 WHEN '8-K' THEN 2 ELSE 1 END,
  c.tickers, f.period_of_report
"""
NEWEST = "ORDER BY f.filing_date DESC, f.accession DESC"


class RateLimiter:
    def __init__(self, per_second: float) -> None:
        self.interval = 1.0 / per_second
        self.lock = threading.Lock()
        self.next_slot = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot)
            self.next_slot = slot + self.interval
        time.sleep(max(0.0, slot - now))


LIMIT = RateLimiter(REQUESTS_PER_SECOND)
USER_AGENT = ""


def contact() -> str:
    value = os.environ.get("SEC_CONTACT", "")
    env = ROOT / ".env"
    if not value and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("SEC_CONTACT="):
                value = line.split("=", 1)[1].strip()
    if not value:
        sys.exit("Set SEC_CONTACT to a contact email; SEC rejects undeclared clients.")
    return value


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        LIMIT.wait()
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


def parse_index(page: str, form: str) -> list[tuple]:
    """Rows of a filing index page as (filename, sequence, type, description, size, is_main, wanted)."""
    docs = []
    for row in re.findall(r"<tr.*?</tr>", page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 5:
            continue
        link = re.search(r'href="([^"]+)"', cells[2])
        doc_type = html.unescape(re.sub(r"<[^>]+>", "", cells[3])).strip()
        if not link or not doc_type:
            continue  # the "complete submission text file" row has no type
        # Inline-XBRL documents link through the viewer: /ix?doc=/Archives/...
        filename = link.group(1).split("/")[-1]
        text = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cells]
        is_main = doc_type.removesuffix("/A") == form or doc_type in ("LETTER", "TEXT-EXTRACT")
        wanted = not doc_type.startswith(SKIPPED_TYPES)
        docs.append((filename, int(text[0]) if text[0].isdigit() else None, doc_type,
                     text[1][:200], int(text[4]) if text[4].isdigit() else None,
                     int(is_main), int(wanted)))
    return docs


def fetch_index(raw: Path, row: tuple) -> tuple:
    accession, cik, form = row
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    try:
        page = get(f"{base}/{accession}-index.htm")
        folder = raw / str(cik) / accession
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.htm.gz").write_bytes(gzip.compress(page))
        return accession, parse_index(page.decode("utf-8", "replace"), form), None
    except Exception as e:  # noqa: BLE001
        return accession, [], str(e)


def fetch_document(root: Path, row: tuple) -> tuple:
    accession, cik, filename = row
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{filename}"
    try:
        data = get(url)
        path = root / "data" / "raw" / "filings" / str(cik) / accession / (filename + ".gz")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(data))
        return accession, filename, str(path.relative_to(root)), hashlib.sha256(data).hexdigest(), None
    except Exception as e:  # noqa: BLE001
        return accession, filename, None, None, str(e)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Download catalogued SEC filings.")
    ap.add_argument("--root", type=Path, default=ROOT,
                    help="folder holding data/catalog.sqlite; raw files go to its data/raw/filings (default: the repository)")
    ap.add_argument("--tickers", default="", help="comma-separated")
    ap.add_argument("--forms", default=DEFAULT_FORMS,
                    help=f"comma-separated catalog forms, or 'all' (default: {DEFAULT_FORMS}; amendments are included)")
    ap.add_argument("--all-documents", dest="main_only", action="store_false",
                    help="also fetch the exhibits and non-HTML main documents (default: the HTML main document only)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N filings, newest first")
    ap.add_argument("--catalog-order", dest="newest_first", action="store_false",
                    help="with --limit, take filings in the original order (priority companies, then oldest first)")
    return ap.parse_args(argv)


def selection(args: argparse.Namespace) -> tuple[str, str, list]:
    """The document rule, and the filing conditions and their parameters, for a run."""
    where, params = "", []
    if args.tickers:
        wanted = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        where += " AND (" + " OR ".join("',' || c.tickers || ',' LIKE ?" for _ in wanted) + ")"
        params += [f"%,{t},%" for t in wanted]
    forms = [f.strip().upper() for f in args.forms.split(",") if f.strip()]
    if forms != ["ALL"]:
        if not forms or "ALL" in forms:
            raise SystemExit("--forms takes a comma-separated list of forms, or 'all' alone")
        where += f" AND f.form IN ({','.join('?' * len(forms))})"
        params += forms
    return (MAIN_PAGE if args.main_only else WANTED), where, params


def filings_to_do(db: sqlite3.Connection, args: argparse.Namespace) -> list[tuple]:
    """(accession, cik, form) of each selected filing still to do, in the order a run takes them.

    A filing is done when its index is read and none of the documents this
    run fetches is still pending.
    """
    documents, where, params = selection(args)
    order = NEWEST if args.newest_first else ORDER
    todo = db.execute(
        "SELECT f.accession, f.cik, f.form FROM filings f JOIN company_classes c USING (cik) "
        "WHERE (f.index_status != 'fetched' OR EXISTS (SELECT 1 FROM documents d WHERE "
        f"d.accession = f.accession AND {documents} AND d.status = 'pending')) {where} {order}",
        params).fetchall()
    return todo[: args.limit] if args.limit else todo


def main(argv: list[str] | None = None) -> int:
    global USER_AGENT
    args = parse_args(argv)
    root = args.root.resolve()
    catalog = root / "data" / "catalog.sqlite"
    if not catalog.is_file():
        sys.exit(f"no catalog at {catalog}; run build_catalog.py first")
    USER_AGENT = f"eliza-corpus-research {contact()}"
    documents, _, _ = selection(args)

    db = sqlite3.connect(catalog, timeout=60)
    db.executescript(SCHEMA)
    if "index_status" not in [r[1] for r in db.execute("PRAGMA table_info(filings)")]:
        db.execute("ALTER TABLE filings ADD COLUMN index_status TEXT NOT NULL DEFAULT 'pending'")

    todo = filings_to_do(db, args)
    print(f"{len(todo)} filings to process", flush=True)

    done = failed = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(todo), BATCH):
            batch = todo[start:start + BATCH]
            cik_of = {acc: cik for acc, cik, _ in batch}
            need_index = [r for r in batch if db.execute(
                "SELECT index_status FROM filings WHERE accession=?", (r[0],)).fetchone()[0] != "fetched"]
            for accession, docs, error in pool.map(partial(fetch_index, root / "data" / "raw" / "filings"), need_index):
                if error:
                    failed += 1
                    print(f"INDEX FAILED {accession}: {error}", file=sys.stderr, flush=True)
                    db.execute("UPDATE filings SET index_status='failed' WHERE accession=?", (accession,))
                    continue
                db.executemany(
                    "INSERT OR IGNORE INTO documents (accession, filename, sequence, doc_type, "
                    "description, size_bytes, is_main, wanted, status) VALUES (?,?,?,?,?,?,?,?,?)",
                    [(accession, *d, "pending" if d[-1] else "skipped") for d in docs])
                db.execute("UPDATE filings SET index_status='fetched' WHERE accession=?", (accession,))
            db.commit()

            marks = ",".join("?" * len(batch))
            pending = db.execute(
                f"SELECT accession, filename FROM documents d WHERE {documents} AND status='pending' "
                f"AND accession IN ({marks})", [r[0] for r in batch]).fetchall()
            jobs = [(acc, cik_of[acc], name) for acc, name in pending]
            for accession, filename, raw_path, digest, error in pool.map(partial(fetch_document, root), jobs):
                if error:
                    failed += 1
                    print(f"FAILED {accession} {filename}: {error}", file=sys.stderr, flush=True)
                db.execute("UPDATE documents SET status=?, raw_path=?, sha256=? "
                           "WHERE accession=? AND filename=?",
                           ("failed" if error else "fetched", raw_path, digest, accession, filename))
            db.commit()
            done += len(batch)
            print(f"{done}/{len(todo)} filings, {failed} failures", flush=True)

    db.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
