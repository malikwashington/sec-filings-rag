"""build_catalog builds from the committed allow-list and its end date, under --root.

No network: urlopen is replaced by a fake that serves submissions fixtures and
records every URL asked for.
"""
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "scripts"))
import build_catalog as bc  # noqa: E402

GOOGLE, MAKER, LATE = 1652044, 1000001, 1000002


def submissions(name, filings):
    """A data.sec.gov submissions file holding `filings` as (form, filed, accession)."""
    cols = {k: [] for k in ("form", "filingDate", "reportDate", "accessionNumber",
                            "primaryDocument", "size", "items")}
    for form, filed, acc in filings:
        for key, value in zip(cols, (form, filed, filed, acc, "main.htm", 10, "")):
            cols[key].append(value)
    return {"name": name, "fiscalYearEnd": "1231", "category": "Large accelerated filer",
            "stateOfIncorporation": "DE", "sic": "7370", "sicDescription": "Services",
            "ownerOrg": "06 Technology", "filings": {"recent": cols, "files": []}}


FEED = {
    GOOGLE: submissions("Alphabet Inc.", [("10-K", "2026-02-01", "g-1"), ("10-Q", "2026-11-25", "g-2"),
                                          ("10-Q", "2026-11-27", "g-late"), ("S-8", "2026-03-01", "g-s8"),
                                          ("10-K", "2021-12-30", "g-early")]),
    MAKER: submissions("Maker Co", [("10-K/A", "2024-05-01", "m-1"), ("8-K", "2023-01-02", "m-2")]),
    LATE: submissions("Late Co", [("10-K", "2026-01-01", "l-1")]),
}

CORPUS = {
    "window": {"start": "2022-01-01", "end": "2026-11-26"},
    "companies": [
        {"cik": GOOGLE, "tickers": ["GOOGL", "GOOG"], "gics_sector": "Communication Services",
         "gics_sub_industry": "Interactive Media & Services"},
        {"cik": MAKER, "tickers": ["MAKR"], "gics_sector": "Industrials",
         "gics_sub_industry": "Machinery"},
    ],
}

WIKI = """<table class="wikitable" id="constituents"><tr><th>Symbol</th></tr>
<tr><td>LATE</td><td>Late Co</td><td>Energy</td><td>Oil</td><td>x</td><td>x</td><td>1000002</td></tr>
</table>"""


class FakeSec:
    def __init__(self):
        self.urls, self.agents = [], []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        self.agents.append(req.get_header("User-agent"))
        if "wikipedia" in req.full_url:
            return io.BytesIO(WIKI.encode())
        cik = int(req.full_url.rsplit("CIK", 1)[1].removesuffix(".json"))
        return io.BytesIO(json.dumps(FEED[cik]).encode())


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "elsewhere"
        self.corpus = Path(tmp.name) / "corpus.json"
        self.corpus.write_text(json.dumps(CORPUS))
        self.sec = FakeSec()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        # main() sets these module globals; put them back after each test.
        stack.enter_context(mock.patch.multiple(
            bc, ROOT=bc.ROOT, RAW=bc.RAW, DB=bc.DB, REPORTS=bc.REPORTS,
            USER_AGENT=bc.USER_AGENT, WINDOW=bc.WINDOW, STALE_USED=[]))
        stack.enter_context(mock.patch.dict(os.environ, {"SEC_CONTACT": "ops@example.com"}))
        stack.enter_context(mock.patch.object(bc.urllib.request, "urlopen", self.sec))
        stack.enter_context(mock.patch.object(bc.time, "sleep"))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def run_main(self, *argv):
        code = bc.main(["--root", str(self.root), *argv])
        db = sqlite3.connect(self.root / "data" / "catalog.sqlite")
        self.addCleanup(db.close)
        return code, db

    def test_allow_list_companies_only_and_no_wikipedia_request(self):
        code, db = self.run_main("--corpus", str(self.corpus))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(r[0] for r in db.execute("SELECT cik FROM companies")), [MAKER, GOOGLE])
        self.assertFalse([u for u in self.sec.urls if "wikipedia" in u])
        self.assertNotIn(f"CIK{LATE:010d}", " ".join(self.sec.urls))

    def test_share_classes_keep_their_order_and_gics_comes_from_the_allow_list(self):
        _, db = self.run_main("--corpus", str(self.corpus))
        self.assertEqual(db.execute("SELECT tickers FROM companies WHERE cik=?", (GOOGLE,)).fetchone()[0],
                         "GOOGL,GOOG")
        self.assertEqual(
            db.execute("SELECT label FROM classifications WHERE cik=? AND scheme='GICS' AND level='sub_industry'",
                       (MAKER,)).fetchone()[0], "Machinery")

    def test_window_ends_on_the_allow_list_end_date(self):
        _, db = self.run_main("--corpus", str(self.corpus))
        self.assertEqual(sorted(r[0] for r in db.execute("SELECT accession FROM filings")),
                         ["g-1", "g-2", "m-1", "m-2"])

    def test_until_overrides_the_end_date(self):
        _, db = self.run_main("--corpus", str(self.corpus), "--until", "2026-11-24")
        self.assertNotIn("g-2", [r[0] for r in db.execute("SELECT accession FROM filings")])

    def test_report_records_source_and_window(self):
        self.run_main("--corpus", str(self.corpus))
        report, = (self.root / "data" / "reports").glob("build_catalog-*.json")
        body = json.loads(report.read_text())
        self.assertEqual(body["window"], ["2022-01-01", "2026-11-26"])
        self.assertEqual(body["source"], str(self.corpus))

    def test_root_holds_catalog_cache_and_report(self):
        self.run_main("--corpus", str(self.corpus))
        data = self.root / "data"
        self.assertTrue((data / "catalog.sqlite").exists())
        self.assertTrue((data / "raw" / "sec_submissions" / f"CIK{GOOGLE:010d}.json").exists())
        self.assertEqual(len(list((data / "reports").glob("build_catalog-*.json"))), 1)

    def test_sp500_is_an_explicit_opt_in(self):
        code, db = self.run_main("--sp500", "--until", "2026-11-26")
        self.assertEqual(code, 0)
        self.assertEqual([r[0] for r in db.execute("SELECT cik FROM companies")], [LATE])
        self.assertTrue([u for u in self.sec.urls if "wikipedia" in u])

    def test_corpus_and_sp500_together_are_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bc.main(["--root", str(self.root), "--sp500", "--corpus", str(self.corpus)])


class CommittedCorpus(unittest.TestCase):
    """corpus/companies.json is the corpus the live store was built from."""

    def setUp(self):
        self.corpus = json.loads((REPO / "corpus" / "companies.json").read_text())

    def test_is_the_default(self):
        self.assertEqual(bc.CORPUS, REPO / "corpus" / "companies.json")

    def test_window_is_fixed(self):
        self.assertEqual(self.corpus["window"], {"start": "2022-01-01", "end": "2026-11-26"})

    def test_228_companies_with_distinct_ciks_and_tickers(self):
        companies = self.corpus["companies"]
        self.assertEqual(len(companies), 228)
        self.assertEqual(len({c["cik"] for c in companies}), 228)
        tickers = [t for c in companies for t in c["tickers"]]
        self.assertEqual(len(tickers), len(set(tickers)))

    def test_every_company_has_gics(self):
        for c in self.corpus["companies"]:
            self.assertTrue(c["gics_sector"] and c["gics_sub_industry"], c)

    def test_predecessors_are_added_by_code_not_listed(self):
        ciks = {c["cik"] for c in self.corpus["companies"]}
        for current, old in bc.PREDECESSORS.items():
            self.assertIn(current, ciks)
            self.assertNotIn(old, ciks)


if __name__ == "__main__":
    unittest.main()
