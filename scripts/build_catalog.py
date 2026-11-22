"""Build data/catalog.sqlite: one row per company, classification and filing.

The catalog is the source of truth for document metadata. Retrieval filters
(company, sector, period) and the eval harness both query it, so a filing's
text never has to be opened to find out what it is.

Sources:
  - Wikipedia "List of S&P 500 companies": ticker, CIK, GICS sector and
    sub-industry. GICS assignments are MSCI/S&P property; this copy is
    unlicensed and for illustration only.
  - data.sec.gov/submissions: SIC code, SEC review office, fiscal year end and
    the filing list. This host accepts a generic User-Agent. Filing text lives
    on www.sec.gov, which requires a declared contact, so text is fetched by a
    separate script and tracked here in filings.text_status.

Usage: python3 scripts/build_catalog.py [--limit N]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "catalog.sqlite"
UA = "filings-research-client/1.0"

# The brief says the corpus spans 2023-2025. Read here as filing date.
WINDOW = ("2023-01-01", "2025-12-31")
# UPLOAD is a letter from SEC staff reviewing a company's filings; CORRESP is
# the company's reply. 8-K reports a material event, coded by item number.
FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A", "8-K", "8-K/A", "UPLOAD", "CORRESP"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    cik INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tickers TEXT NOT NULL,            -- comma-separated; share classes share a CIK
    fiscal_year_end TEXT,             -- MMDD as SEC reports it
    filer_category TEXT,
    state_of_incorporation TEXT
);
-- One row per (company, scheme, level) so a new scheme is new rows, not a new column.
CREATE TABLE IF NOT EXISTS classifications (
    cik INTEGER NOT NULL REFERENCES companies(cik),
    scheme TEXT NOT NULL,             -- SIC | SEC_OFFICE | GICS
    level TEXT NOT NULL,              -- e.g. industry, office, sector, sub_industry
    code TEXT,
    label TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (cik, scheme, level)
);
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    cik INTEGER NOT NULL REFERENCES companies(cik),
    form TEXT NOT NULL,               -- amendments keep the base form
    is_amendment INTEGER NOT NULL,
    filing_date TEXT NOT NULL,
    period_of_report TEXT NOT NULL,   -- event date for 8-K; empty for letters
    primary_document TEXT NOT NULL,
    source_url TEXT NOT NULL,
    size_bytes INTEGER,
    text_path TEXT,
    text_status TEXT NOT NULL DEFAULT 'pending',  -- pending | fetched | failed
    items TEXT                        -- 8-K only, e.g. "2.02,9.01"
);
CREATE TABLE IF NOT EXISTS filing_relations (
    from_accession TEXT NOT NULL REFERENCES filings(accession),
    to_accession TEXT NOT NULL REFERENCES filings(accession),
    relation TEXT NOT NULL,           -- amends | previous_period | prior_year_same_period
    PRIMARY KEY (from_accession, to_accession, relation)
);
CREATE INDEX IF NOT EXISTS filings_by_company ON filings (cik, form, period_of_report);
CREATE INDEX IF NOT EXISTS class_by_label ON classifications (scheme, level, label);
CREATE VIEW IF NOT EXISTS company_classes AS
SELECT c.cik, c.name, c.tickers,
       MAX(CASE WHEN k.scheme='SIC' THEN k.code END) AS sic,
       MAX(CASE WHEN k.scheme='SIC' THEN k.label END) AS sic_label,
       MAX(CASE WHEN k.scheme='SEC_OFFICE' THEN k.label END) AS sec_office,
       MAX(CASE WHEN k.scheme='GICS' AND k.level='sector' THEN k.label END) AS gics_sector,
       MAX(CASE WHEN k.scheme='GICS' AND k.level='sub_industry' THEN k.label END) AS gics_sub_industry
FROM companies c LEFT JOIN classifications k USING (cik) GROUP BY c.cik;
"""


def fetch(url: str, cache: Path) -> bytes:
    if cache.exists():
        return cache.read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {url}: {e}", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    time.sleep(0.15)  # SEC allows 10 requests/second; stay under it
    return data


def sp500_rows() -> list[dict]:
    page = fetch("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                 RAW / "wikipedia" / "sp500.html").decode("utf-8")
    table = re.search(r'<table[^>]*id="constituents".*?</table>', page, re.S).group(0)
    rows = []
    for tr in re.findall(r"<tr.*?</tr>", table, re.S)[1:]:
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
        rows.append({"ticker": cells[0], "gics_sector": cells[2],
                     "gics_sub_industry": cells[3], "cik": int(cells[6])})
    return rows


def filing_rows(cik: int, sub: dict):
    """Yield filings of the forms in FORMS filed in WINDOW.

    `recent` holds only the newest ~1000 filings. Heavy filers (JPMorgan files
    thousands of prospectus supplements a month) need the older pages too.
    """
    pages = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):
        if f["filingTo"] >= WINDOW[0] and f["filingFrom"] <= WINDOW[1]:
            url = f"https://data.sec.gov/submissions/{f['name']}"
            pages.append(json.loads(fetch(url, RAW / "sec_submissions" / f["name"])))
    for p in pages:
        cols = zip(p["form"], p["filingDate"], p["reportDate"], p["accessionNumber"],
                   p["primaryDocument"], p["size"], p["items"])
        for form, filed, period, acc, doc, size, items in cols:
            if form in FORMS and WINDOW[0] <= filed <= WINDOW[1] and doc:
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
                yield (acc, cik, form.removesuffix("/A"), int(form.endswith("/A")),
                       filed, period, doc, url, size, items or None)


def link_filings(db: sqlite3.Connection) -> None:
    """Rebuild filing_relations for 10-K and 10-Q filings.

    Letters and 8-Ks are not linked: which filing a letter reviews is stated
    only in its text.
    """
    db.execute("DELETE FROM filing_relations")
    originals: dict[tuple, list] = {}
    for acc, cik, form, period in db.execute(
            "SELECT accession, cik, form, period_of_report FROM filings "
            "WHERE is_amendment=0 AND form IN ('10-K','10-Q') ORDER BY cik, period_of_report"):
        originals.setdefault((cik, form), []).append((period, acc))

    rel = []
    for (cik, form), seq in originals.items():
        for i, (period, acc) in enumerate(seq):
            if i:
                rel.append((acc, seq[i - 1][1], "previous_period"))
            # Fiscal periods end on slightly different days each year (52/53-week
            # calendars), so match the prior year within three weeks.
            d = date.fromisoformat(period)
            for other_period, other_acc in seq[:i]:
                gap = (d - date.fromisoformat(other_period)).days
                if abs(gap - 365) <= 21:
                    rel.append((acc, other_acc, "prior_year_same_period"))
    for acc, cik, form, period in db.execute(
            "SELECT accession, cik, form, period_of_report FROM filings "
            "WHERE is_amendment=1 AND form IN ('10-K','10-Q')"):
        for other_period, other_acc in originals.get((cik, form), []):
            if other_period == period:
                rel.append((acc, other_acc, "amends"))
    db.executemany("INSERT OR IGNORE INTO filing_relations VALUES (?,?,?)", rel)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="only the first N companies")
    args = ap.parse_args()

    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=60)
    db.executescript(SCHEMA)
    if "items" not in [r[1] for r in db.execute("PRAGMA table_info(filings)")]:
        db.execute("ALTER TABLE filings ADD COLUMN items TEXT")

    by_cik: dict[int, dict] = {}
    for row in sp500_rows():
        entry = by_cik.setdefault(row["cik"], {**row, "tickers": []})
        entry["tickers"].append(row["ticker"])
    ciks = list(by_cik)[: args.limit or None]

    failed = []
    for n, cik in enumerate(ciks, 1):
        wiki = by_cik[cik]
        name = f"CIK{cik:010d}.json"
        try:
            sub = json.loads(fetch(f"https://data.sec.gov/submissions/{name}",
                                   RAW / "sec_submissions" / name))
            filings = list(filing_rows(cik, sub))
        except Exception as e:  # noqa: BLE001
            failed.append((wiki["tickers"], str(e)))
            continue
        db.execute("INSERT OR REPLACE INTO companies VALUES (?,?,?,?,?,?)",
                   (cik, sub["name"], ",".join(wiki["tickers"]), sub.get("fiscalYearEnd"),
                    sub.get("category"), sub.get("stateOfIncorporation")))
        classes = [
            ("SIC", "industry", sub.get("sic"), sub.get("sicDescription"), "data.sec.gov"),
            # ownerOrg looks like "03 Life Sciences".
            ("SEC_OFFICE", "office", (sub.get("ownerOrg") or "")[:2].strip(),
             (sub.get("ownerOrg") or "")[3:], "data.sec.gov"),
            ("GICS", "sector", None, wiki["gics_sector"], "wikipedia (unlicensed)"),
            ("GICS", "sub_industry", None, wiki["gics_sub_industry"], "wikipedia (unlicensed)"),
        ]
        db.executemany("INSERT OR REPLACE INTO classifications VALUES (?,?,?,?,?,?)",
                       [(cik, *c) for c in classes if c[3]])
        db.executemany(
            "INSERT INTO filings (accession, cik, form, is_amendment, filing_date, "
            "period_of_report, primary_document, source_url, size_bytes, items) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(accession) DO NOTHING", filings)
        db.commit()
        if n % 50 == 0:
            print(f"{n}/{len(ciks)} companies")

    link_filings(db)
    db.commit()
    for label, sql in [("companies", "SELECT COUNT(*) FROM companies"),
                       ("filings", "SELECT COUNT(*) FROM filings"),
                       ("relations", "SELECT COUNT(*) FROM filing_relations")]:
        print(label, db.execute(sql).fetchone()[0])
    for t, err in failed:
        print("FAILED", t, err, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
