import contextlib
import gzip
import hashlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import build_catalog as bc  # noqa: E402
import fetch_filings as ff  # noqa: E402

ARCHIVE = "https://www.sec.gov/Archives/edgar/data"

# (accession, cik, form, is_amendment, filing_date, period, [(filename, doc_type)])
FILINGS = [
    ("0000000100-23-000001", 100, "10-K", 0, "2023-02-01", "2022-12-31",
     [("a10k.htm", "10-K"), ("a10k.pdf", "10-K"), ("ex21.htm", "EX-21"),
      ("logo.jpg", "GRAPHIC"), ("a-20221231.xml", "EX-101.INS")]),
    ("0000000100-23-000002", 100, "10-Q", 1, "2023-05-01", "2023-03-31",
     [("bq.htm", "10-Q/A"), ("ex31.htm", "EX-31.1")]),
    ("0000000100-23-000003", 100, "8-K", 0, "2023-06-01", "2023-06-01",
     [("c8k.htm", "8-K"), ("ex99.htm", "EX-99.1")]),
    ("0000000100-22-000004", 100, "10-Q", 0, "2022-11-01", "2022-09-30",
     [("d.htm", "10-Q")]),
    ("0000000200-24-000001", 200, "10-K", 0, "2024-02-01", "2023-12-31",
     [("e.htm", "10-K"), ("ex23.htm", "EX-23.1")]),
]
MAIN_PAGES = {("0000000100-23-000001", "a10k.htm"), ("0000000100-23-000002", "bq.htm"),
              ("0000000100-22-000004", "d.htm"), ("0000000200-24-000001", "e.htm")}


def index_page(accession, cik, documents):
    folder = f"/Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    rows = "".join(
        f'<tr><td>{n}</td><td>Document {n}</td><td><a href="{folder}/{name}">{name}</a></td>'
        f"<td>{doc_type}</td><td>{100 + n}</td></tr>"
        for n, (name, doc_type) in enumerate(documents, 1))
    complete = f'<tr><td></td><td>Complete submission</td><td><a href="{folder}/{accession}.txt">x</a></td><td></td><td>9</td></tr>'
    return f"<table><tr><th>Seq</th></tr>{rows}{complete}</table>".encode()


def sec_responses():
    pages = {}
    for accession, cik, _, _, _, _, documents in FILINGS:
        base = f"{ARCHIVE}/{cik}/{accession.replace('-', '')}"
        pages[f"{base}/{accession}-index.htm"] = index_page(accession, cik, documents)
        for name, _ in documents:
            pages[f"{base}/{name}"] = f"<html>{accession} {name}</html>".encode()
    return pages


class FakeSec:
    def __init__(self):
        self.pages = sec_responses()
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        return self.pages[url]

    def documents(self):
        return {tuple(u.split("/")[-2:]) for u in self.requests if not u.endswith("-index.htm")}

    def indexes(self):
        return {u.split("/")[-1].removesuffix("-index.htm") for u in self.requests if u.endswith("-index.htm")}


def make_root(tmp):
    root = Path(tmp)
    (root / "data").mkdir()
    db = sqlite3.connect(root / "data" / "catalog.sqlite")
    db.executescript(bc.SCHEMA)
    db.execute("INSERT INTO companies VALUES (100, 'Alpha', 'AAA', '1231', NULL, NULL)")
    db.execute("INSERT INTO companies VALUES (200, 'Beta', 'BBB', '1231', NULL, NULL)")
    for accession, cik, form, amendment, filed, period, documents in FILINGS:
        db.execute(
            "INSERT INTO filings (accession, cik, form, is_amendment, filing_date, period_of_report, "
            "primary_document, source_url) VALUES (?,?,?,?,?,?,?,?)",
            (accession, cik, form, amendment, filed, period, documents[0][0], "u"))
    db.commit()
    db.close()
    return root


class FetchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_root(tmp.name)
        self.sec = FakeSec()
        for patch in (mock.patch.object(ff, "get", self.sec.get),
                      mock.patch.object(ff.LIMIT, "wait", lambda: None),
                      mock.patch.dict(os.environ, {"SEC_CONTACT": "someone@example.com"})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_fetch(self, *flags):
        self.sec.requests.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            return ff.main(["--root", str(self.root), *flags])

    def catalog(self):
        db = sqlite3.connect(self.root / "data" / "catalog.sqlite")
        self.addCleanup(db.close)
        return db

    def statuses(self):
        return {(a, f): s for a, f, s in self.catalog().execute("SELECT accession, filename, status FROM documents")}


class Defaults(FetchTest):
    def test_fetches_only_the_html_main_document_of_each_10k_and_10q(self):
        self.assertEqual(self.run_fetch(), 0)
        self.assertEqual(self.sec.documents(), {(a.replace("-", ""), f) for a, f in MAIN_PAGES})
        fetched = {k for k, s in self.statuses().items() if s == "fetched"}
        self.assertEqual(fetched, MAIN_PAGES)

    def test_reads_no_index_of_another_form(self):
        self.run_fetch()
        self.assertEqual(self.sec.indexes(), {a for a, _ in MAIN_PAGES})

    def test_amendments_are_included_because_they_keep_the_base_form(self):
        self.run_fetch()
        self.assertEqual(self.statuses()[("0000000100-23-000002", "bq.htm")], "fetched")

    def test_every_listed_file_is_recorded_and_the_rest_wait_for_a_wider_run(self):
        self.run_fetch()
        statuses = self.statuses()
        self.assertEqual(statuses[("0000000100-23-000001", "ex21.htm")], "pending")
        self.assertEqual(statuses[("0000000100-23-000001", "a10k.pdf")], "pending")
        self.assertEqual(statuses[("0000000100-23-000001", "logo.jpg")], "skipped")
        self.assertEqual(statuses[("0000000100-23-000001", "a-20221231.xml")], "skipped")

    def test_raw_files_and_digests_are_written_under_the_root(self):
        self.run_fetch()
        raw_path, digest = self.catalog().execute(
            "SELECT raw_path, sha256 FROM documents WHERE filename = 'e.htm'").fetchone()
        self.assertEqual(raw_path, "data/raw/filings/200/0000000200-24-000001/e.htm.gz")
        body = gzip.decompress((self.root / raw_path).read_bytes())
        self.assertEqual(body, b"<html>0000000200-24-000001 e.htm</html>")
        self.assertEqual(digest, hashlib.sha256(body).hexdigest())
        self.assertTrue((self.root / "data/raw/filings/200/0000000200-24-000001/index.htm.gz").is_file())

    def test_a_second_run_has_nothing_to_do(self):
        self.run_fetch()
        self.run_fetch()
        self.assertEqual(self.sec.requests, [])


class WiderRuns(FetchTest):
    def test_all_forms_and_documents_fetch_the_rest_without_reading_indexes_again(self):
        self.run_fetch()
        self.assertEqual(self.run_fetch("--forms", "all", "--all-documents"), 0)
        self.assertEqual(self.sec.indexes(), {"0000000100-23-000003"})
        self.assertEqual(self.sec.documents(), {
            ("000000010023000001", "a10k.pdf"), ("000000010023000001", "ex21.htm"),
            ("000000010023000002", "ex31.htm"), ("000000010023000003", "c8k.htm"),
            ("000000010023000003", "ex99.htm"), ("000000020024000001", "ex23.htm")})

    def test_images_and_xbrl_files_are_never_fetched(self):
        self.run_fetch("--forms", "all", "--all-documents")
        names = {name for _, name in self.sec.documents()}
        self.assertNotIn("logo.jpg", names)
        self.assertNotIn("a-20221231.xml", names)

    def test_forms_option_selects_by_catalog_form(self):
        self.run_fetch("--forms", "8-K")
        self.assertEqual(self.sec.indexes(), {"0000000100-23-000003"})
        self.assertEqual(self.sec.documents(), {("000000010023000003", "c8k.htm")})


class Ordering(FetchTest):
    def test_limit_takes_the_newest_filings(self):
        self.run_fetch("--limit", "2")
        self.assertEqual(self.sec.indexes(), {"0000000200-24-000001", "0000000100-23-000002"})

    def test_catalog_order_takes_the_original_order(self):
        self.run_fetch("--limit", "1", "--catalog-order")
        self.assertEqual(self.sec.indexes(), {"0000000100-22-000004"})

    def test_tickers_still_narrow_the_run(self):
        self.run_fetch("--tickers", "bbb")
        self.assertEqual(self.sec.indexes(), {"0000000200-24-000001"})


class Arguments(unittest.TestCase):
    def test_forms_all_must_stand_alone(self):
        for value in ("all,10-K", ""):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                ff.selection(ff.parse_args(["--forms", value]))

    def test_defaults(self):
        args = ff.parse_args([])
        self.assertEqual((args.root, args.forms, args.main_only, args.newest_first, args.limit),
                         (ff.ROOT, "10-K,10-Q", True, True, 0))

    def test_root_without_a_catalog_stops_before_creating_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"SEC_CONTACT": "someone@example.com"}), \
                    self.assertRaises(SystemExit) as stop:
                ff.main(["--root", tmp])
            self.assertFalse((Path(tmp) / "data" / "catalog.sqlite").exists())
        self.assertIn("no catalog", str(stop.exception))


class Contact(unittest.TestCase):
    def test_user_agent_declares_the_contact(self):
        seen = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout):
            seen.append(request.get_header("User-agent"))
            return Response(b"ok")

        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            with mock.patch.dict(os.environ, {"SEC_CONTACT": "someone@example.com"}), \
                    mock.patch.object(ff.urllib.request, "urlopen", urlopen), \
                    mock.patch.object(ff.LIMIT, "wait", lambda: None), \
                    mock.patch.object(ff, "USER_AGENT", ""), \
                    contextlib.redirect_stdout(io.StringIO()):
                ff.main(["--root", str(root), "--limit", "1"])
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"eliza-corpus-research someone@example.com"})

    def test_no_contact_stops_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if k != "SEC_CONTACT"}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(ff, "ROOT", Path(tmp)), \
                    self.assertRaises(SystemExit) as stop:
                ff.contact()
        self.assertIn("SEC_CONTACT", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
