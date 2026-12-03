"""Build data/catalog.sqlite: one row per company, classification and filing.

The catalog is the source of truth for document metadata. Retrieval filters
(company, sector, period) and the eval harness both query it, so a filing's
text never has to be opened to find out what it is.

Sources:
  - corpus/companies.json (the default): the corpus's companies with their
    tickers, CIK, GICS sector and sub-industry, and the filing window. GICS
    assignments are MSCI/S&P property; the copy was read from Wikipedia and is
    unlicensed, for illustration only.
  - With --sp500, Wikipedia "List of S&P 500 companies" as of today instead.
    That is a different company set from the committed corpus.
  - data.sec.gov/submissions: SIC code, SEC review office, fiscal year end and
    the filing list. Filing text is fetched by a separate script
    (fetch_filings.py) and tracked here in filings.text_status.

Every request declares SEC_CONTACT in its User-Agent, as fetch_filings.py does.
Set it in the environment or in the repository's .env.

Usage: python3 scripts/build_catalog.py [--root DIR] [--corpus FILE | --sp500]
                                        [--until YYYY-MM-DD] [--limit N]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CORPUS = REPO / "corpus" / "companies.json"
# Set by main() from --root; data/ is read and written under it.
ROOT = REPO
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "catalog.sqlite"
REPORTS = ROOT / "data" / "reports"
# Set by main() from SEC_CONTACT before the first request.
USER_AGENT = ""

# The brief says 2023-2025, but the supplied files were filed from 2022 to early
# 2026, so the window is by filing date. It starts in 2022 and ends on the date
# in the corpus file (the day the live catalog was built), or on --until.
WINDOW = ("2022-01-01", date.today().isoformat())
# A cached SEC filing list older than this is fetched again, since SEC moves
# filings between its pages over time.
SUBMISSIONS_MAX_AGE_HOURS = 24
# A company that re-registers gets a new SEC number, and the submissions feed for
# the new number does not carry the old one's filings. Current number -> the
# number it filed under before. Found by comparing the supplied files' CIKs with
# the catalog (ExxonMobil, BlackRock); SEC publishes no list of these.
PREDECESSORS = {2115436: 34088, 2012383: 1364742}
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
-- One row reads: cik is the <relation> related_cik. The only relation written
-- is 'predecessor_of' (cik filed under that number before related_cik existed).
CREATE TABLE IF NOT EXISTS company_relations (
  cik INTEGER NOT NULL REFERENCES companies(cik),
  related_cik INTEGER NOT NULL REFERENCES companies(cik),
  relation TEXT NOT NULL,
  PRIMARY KEY (cik, related_cik, relation)
);
CREATE VIEW IF NOT EXISTS company_classes AS
SELECT c.cik, c.name, c.tickers,
       MAX(CASE WHEN k.scheme='SIC' THEN k.code END) AS sic,
       MAX(CASE WHEN k.scheme='SIC' THEN k.label END) AS sic_label,
       MAX(CASE WHEN k.scheme='SEC_OFFICE' THEN k.label END) AS sec_office,
       MAX(CASE WHEN k.scheme='GICS' AND k.level='sector' THEN k.label END) AS gics_sector,
       MAX(CASE WHEN k.scheme='GICS' AND k.level='sub_industry' THEN k.label END) AS gics_sub_industry
FROM companies c LEFT JOIN classifications k USING (cik) GROUP BY c.cik;
"""


# Cached files that were past their maximum age and could not be refreshed.
STALE_USED: list[str] = []


def fetch(url: str, cache: Path, max_age_hours: float | None = None) -> bytes:
    """Return the cached copy, or fetch and cache.

    With max_age_hours, a cache older than that is fetched again; if that fetch
    fails, the old copy is used and its name is added to STALE_USED so the run
    report can say the catalog may be missing recent filings. With no cache and
    no network the error propagates.
    """
    if cache.exists():
        age_hours = (time.time() - cache.stat().st_mtime) / 3600
        if max_age_hours is None or age_hours <= max_age_hours:
            return cache.read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            break
        except OSError as e:  # urllib's errors and timeouts are all OSError
            if attempt == 3:
                if cache.exists():
                    print(f"  using out-of-date copy of {cache.name}: {e}", file=sys.stderr)
                    STALE_USED.append(cache.name)
                    return cache.read_bytes()
                raise
            print(f"  retry {url}: {e}", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    time.sleep(0.15)  # SEC allows 10 requests/second; stay under it
    return data


def contact() -> str:
    """SEC_CONTACT from the environment, else from the repository's .env.

    The same lookup as fetch_filings.contact(). Stops the run when unset: the
    SEC's fair-access policy asks every client to declare who it is.
    """
    value = os.environ.get("SEC_CONTACT", "").strip()
    env = REPO / ".env"
    if not value and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("SEC_CONTACT="):
                value = line.split("=", 1)[1].strip()
    if not value:
        sys.exit("Set SEC_CONTACT to a contact email; SEC rejects undeclared clients.")
    return value


def corpus_rows(path: Path) -> tuple[list[dict], str]:
    """The allow-list's companies as sp500_rows() shapes them, and its end date.

    A company with two share classes gives one row per ticker, as the
    Wikipedia table does, so the ticker order is kept.
    """
    corpus = json.loads(path.read_text())
    rows = [{"ticker": t, "cik": int(c["cik"]), "gics_sector": c["gics_sector"],
             "gics_sub_industry": c["gics_sub_industry"]}
            for c in corpus["companies"] for t in c["tickers"]]
    return rows, corpus["window"]["end"]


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
            # SEC moves filings from `recent` into these pages, so they are
            # refreshed on the same schedule as the main file.
            pages.append(json.loads(fetch(url, RAW / "sec_submissions" / f["name"],
                                          SUBMISSIONS_MAX_AGE_HOURS)))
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


def coverage_gaps(db: sqlite3.Connection, years: range) -> dict[str, dict]:
    """Per year, the index members with no original 10-K filed that year.

    A member is covered by its own filings or by those of a predecessor linked
    in company_relations, so a re-registration that has been handled does not
    show up again. Predecessor rows are not members and are not tested.
    """
    members = db.execute(
        "SELECT cik, tickers FROM companies WHERE cik NOT IN "
        "(SELECT cik FROM company_relations WHERE relation='predecessor_of') ORDER BY tickers").fetchall()
    out = {}
    for year in years:
        covered = {r[0] for r in db.execute(
            "SELECT f.cik FROM filings f WHERE f.form='10-K' AND f.is_amendment=0 "
            "AND substr(f.filing_date,1,4)=? "
            "UNION SELECT r.related_cik FROM filings f JOIN company_relations r "
            "ON r.cik=f.cik AND r.relation='predecessor_of' "
            "WHERE f.form='10-K' AND f.is_amendment=0 AND substr(f.filing_date,1,4)=?",
            (str(year), str(year)))}
        out[str(year)] = {"considered": len(members),
                          "missing": [{"cik": c, "tickers": t} for c, t in members if c not in covered]}
    return out


def main(argv: list[str] | None = None) -> int:
    global ROOT, RAW, DB, REPORTS, USER_AGENT, WINDOW
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=REPO,
                    help="folder that holds data/ (default: the repository)")
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--corpus", type=Path, default=CORPUS,
                        help="company allow-list (default: corpus/companies.json)")
    source.add_argument("--sp500", action="store_true",
                        help="use today's S&P 500 list from Wikipedia instead of the allow-list")
    ap.add_argument("--until", type=date.fromisoformat, default=None,
                    help="last filing date to include (default: the allow-list's end date; "
                         "with --sp500, today)")
    ap.add_argument("--limit", type=int, default=0, help="only the first N companies")
    args = ap.parse_args(argv)

    ROOT = args.root.resolve()
    RAW = ROOT / "data" / "raw"
    DB = ROOT / "data" / "catalog.sqlite"
    REPORTS = ROOT / "data" / "reports"
    USER_AGENT = f"eliza-corpus-research {contact()}"
    if args.sp500:
        members, end = sp500_rows(), date.today().isoformat()
    else:
        members, end = corpus_rows(args.corpus)
    WINDOW = (WINDOW[0], args.until.isoformat() if args.until else end)

    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=60)
    db.executescript(SCHEMA)
    if "items" not in [r[1] for r in db.execute("PRAGMA table_info(filings)")]:
        db.execute("ALTER TABLE filings ADD COLUMN items TEXT")

    by_cik: dict[int, dict] = {}
    for row in members:
        entry = by_cik.setdefault(row["cik"], {**row, "tickers": []})
        entry["tickers"].append(row["ticker"])
    ciks = list(by_cik)[: args.limit or None]
    # A predecessor is catalogued as its own company, under the number it filed
    # with, so that download addresses stay correct. It inherits the successor's
    # tickers and index classification.
    inherited_from: dict[int, int] = {}
    for current, old in PREDECESSORS.items():
        if current in ciks and old not in by_cik:
            by_cik[old] = {**by_cik[current], "cik": old}
            inherited_from[old] = current
            ciks.append(old)

    failed = []
    for n, cik in enumerate(ciks, 1):
        wiki = by_cik[cik]
        name = f"CIK{cik:010d}.json"
        try:
            sub = json.loads(fetch(f"https://data.sec.gov/submissions/{name}",
                                   RAW / "sec_submissions" / name, SUBMISSIONS_MAX_AGE_HOURS))
            filings = list(filing_rows(cik, sub))
        except (OSError, ValueError) as e:  # network or malformed JSON; a bug stops the run
            failed.append((cik, wiki["tickers"], str(e)))
            continue
        db.execute("INSERT OR REPLACE INTO companies VALUES (?,?,?,?,?,?)",
                   (cik, sub["name"], ",".join(wiki["tickers"]), sub.get("fiscalYearEnd"),
                    sub.get("category"), sub.get("stateOfIncorporation")))
        gics_source = (f"inherited from CIK {inherited_from[cik]}" if cik in inherited_from
                       else "wikipedia (unlicensed)")
        classes = [
            ("SIC", "industry", sub.get("sic"), sub.get("sicDescription"), "data.sec.gov"),
            # ownerOrg looks like "03 Life Sciences".
            ("SEC_OFFICE", "office", (sub.get("ownerOrg") or "")[:2].strip(),
             (sub.get("ownerOrg") or "")[3:], "data.sec.gov"),
            ("GICS", "sector", None, wiki["gics_sector"], gics_source),
            ("GICS", "sub_industry", None, wiki["gics_sub_industry"], gics_source),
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

    pairs = []
    for old, current in inherited_from.items():
        rows = {c: db.execute(
            "SELECT co.name, (SELECT code FROM classifications k WHERE k.cik=co.cik AND k.scheme='SIC') "
            "FROM companies co WHERE co.cik=?", (c,)).fetchone() for c in (old, current)}
        if rows[old] and rows[current]:
            db.execute("INSERT OR IGNORE INTO company_relations VALUES (?,?,?)",
                       (old, current, "predecessor_of"))
        # Both names and SIC codes are printed and reported: the pairing is typed
        # by hand, and this is the evidence a reader can check it against.
        pairs.append({"predecessor_cik": old, "current_cik": current,
                      "predecessor": rows[old], "current": rows[current],
                      "linked": bool(rows[old] and rows[current])})
        print(f"predecessor {old} {rows[old]} -> {current} {rows[current]}")
    link_filings(db)
    db.commit()
    counts = {}
    for label, sql in [
            ("index members", "SELECT COUNT(*) FROM companies WHERE cik NOT IN "
                              "(SELECT cik FROM company_relations WHERE relation='predecessor_of')"),
            ("predecessor registrants", "SELECT COUNT(*) FROM company_relations WHERE relation='predecessor_of'"),
            ("filings", "SELECT COUNT(*) FROM filings"),
            ("filing relations", "SELECT COUNT(*) FROM filing_relations")]:
        counts[label] = db.execute(sql).fetchone()[0]
        print(label, counts[label])
    # Full years only: the current year's annual reports are still arriving.
    gaps = coverage_gaps(db, range(int(WINDOW[0][:4]), int(WINDOW[1][:4])))
    for year, g in gaps.items():
        print(f"no 10-K filed in {year}: {len(g['missing'])} of {g['considered']} members "
              f"{[(m['cik'], m['tickers']) for m in g['missing']]}")
    cached = sorted((RAW / "sec_submissions").glob("CIK*.json"), key=lambda f: f.stat().st_mtime)
    oldest = datetime.fromtimestamp(cached[0].stat().st_mtime, timezone.utc).isoformat() if cached else None
    print("oldest SEC filing list used:", oldest)
    for cik, t, err in failed:
        print("FAILED", cik, t, err, file=sys.stderr)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    REPORTS.mkdir(parents=True, exist_ok=True)
    report = REPORTS / f"build_catalog-{stamp}.json"
    report.write_text(json.dumps({
        "source": "wikipedia" if args.sp500 else str(args.corpus),
        "window": WINDOW, "counts": counts, "oldest_filing_list": oldest,
        "out_of_date_copies_used": STALE_USED, "predecessors": pairs,
        "no_10k_by_year": gaps,
        "failed": [{"cik": c, "tickers": t, "error": e} for c, t, e in failed]}, indent=1))
    print("report:", report)
    db.close()
    # A coverage gap warns and does not block: a recent listing has no earlier
    # annual reports, and that is not an error. A failed company or an
    # out-of-date filing list does block.
    return 1 if failed or STALE_USED else 0


if __name__ == "__main__":
    sys.exit(main())
