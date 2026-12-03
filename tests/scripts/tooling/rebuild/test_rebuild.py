"""Rebuild audit item 6: scripts/rebuild.py, the one rebuild command.

No step is really run: subprocess.run is replaced by a recorder that answers each step
with an exit code. The roots are temporary folders holding a small catalog made with
build_catalog's and fetch_filings' own schemas, so nothing touches the network."""
import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
import build_catalog  # noqa: E402
import check_extraction  # noqa: E402
import fetch_filings  # noqa: E402
import rebuild  # noqa: E402

AAPL, MCD, GOOGL = 320193, 63908, 1652044
STEP_OF = {"build_catalog.py": "catalog", "fetch_filings.py": "fetch", "extract_filing.py": "extract",
           "check_extraction.py": "check", "load": "load", "index": "index", "source_digests.py": "digests",
           "build_companies.py": "companies", "metric_check.py": "labels"}


def step_of(command):
    for part in command:
        name = Path(part).name
        if name in STEP_OF:
            return STEP_OF[name]
    raise AssertionError(f"not a step: {command}")


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "root"
        self.ran = []
        self.codes = {}
        state = mock.patch.multiple(check_extraction, **{name: getattr(check_extraction, name)
                                                         for name in ("ROOT", "CATALOG", "AUDIT", "PINS", "PIN_LOG")})
        state.start()
        self.addCleanup(state.stop)

    def fake_run(self, command, cwd=None):
        self.assertEqual(cwd, rebuild.REPO)
        step = step_of(command)
        self.ran.append(step)
        return subprocess.CompletedProcess(command, self.codes.get(step, 0))

    def main(self, *argv, tickers=("AAPL", "MCD")):
        out, err = io.StringIO(), io.StringIO()
        arguments = ["--root", str(self.root), *(["--tickers", *tickers] if tickers else []), *argv]
        with mock.patch.object(rebuild.subprocess, "run", self.fake_run), \
                mock.patch.object(rebuild.sys.stdin, "isatty", return_value=False), \
                redirect_stdout(out), redirect_stderr(err):
            code = rebuild.main(arguments)
        return code, out.getvalue(), err.getvalue()

    def catalog(self, ciks=(AAPL, MCD), pages=()):
        """A catalog listing these companies, with one fetched 10-K main page per accession in pages."""
        path = self.root / "data" / "catalog.sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(build_catalog.SCHEMA)
            db.executescript(fetch_filings.SCHEMA)
            if "index_status" not in [row[1] for row in db.execute("PRAGMA table_info(filings)")]:
                db.execute("ALTER TABLE filings ADD COLUMN index_status TEXT NOT NULL DEFAULT 'pending'")
            for cik in ciks:
                db.execute("INSERT INTO companies (cik, name, tickers) VALUES (?, ?, ?)", (cik, f"C{cik}", f"T{cik}"))
            for accession in pages:
                db.execute("INSERT INTO filings (accession, cik, form, is_amendment, filing_date, period_of_report, "
                           "primary_document, source_url, index_status) VALUES (?, ?, '10-K', 0, '2024-01-01', "
                           "'2023-12-31', 'p.htm', 'u', 'fetched')", (accession, ciks[0]))
                db.execute("INSERT INTO documents (accession, filename, doc_type, is_main, wanted, status, raw_path) "
                           "VALUES (?, 'p.htm', '10-K', 1, 1, 'fetched', ?)", (accession, f"data/raw/{accession}.htm.gz"))
        return path

    def extractions(self, pages):
        folder = self.root / "data" / "extractions"
        folder.mkdir(parents=True, exist_ok=True)
        for accession in pages:
            (folder / f"{accession}.json").write_text(json.dumps({"blocks": [], "figures": [], "a": accession}))
        return folder


class Commands(Case):
    def test_a_dry_run_prints_every_step_in_order_and_writes_nothing(self):
        code, out, _ = self.main("--dry-run")
        self.assertEqual((code, self.ran), (0, []))
        self.assertFalse(self.root.exists())
        lines = [line for line in out.splitlines() if "would run: " in line]
        self.assertEqual([step_of(line.split("would run: ")[1].split()) for line in lines], list(rebuild.STEPS))

    def test_the_commands_carry_every_argument_their_scripts_need(self):
        build = rebuild.Build(self.root, ["AAPL"], "voyage-4-large")
        root = str(self.root)
        self.assertEqual(build.command("catalog")[1:], ["scripts/build_catalog.py", "--root", root, "--corpus",
                                                        str(self.root / "data" / "rebuild" / "corpus.json")])
        self.assertEqual(build.command("fetch")[1:], ["scripts/fetch_filings.py", "--root", root])
        self.assertEqual(build.command("extract")[1:], ["scripts/extract_filing.py", "--catalog",
                                                        str(self.root / "data" / "catalog.sqlite"), "--root", root,
                                                        "--out", str(self.root / "data" / "extractions")])
        self.assertEqual(build.command("check")[1:], ["scripts/check_extraction.py", "--extractions",
                                                      str(self.root / "data" / "extractions"), "--root", root])
        self.assertEqual(build.command("load")[1:], ["-m", "filingqa", "load", "--extractions",
                                                     str(self.root / "data" / "extractions"), "--all", "--out",
                                                     str(self.root / "store.sqlite"), "--root", root, "--progress"])
        self.assertEqual(build.command("index")[1:], ["-m", "filingqa", "index", "--store", str(self.root / "store.sqlite"),
                                                      "--out", str(self.root / "index.idx"), "--embedder",
                                                      "voyage-4-large", "--progress"])
        self.assertEqual(build.command("companies")[-2:], ["--out", str(self.root / "data" / "companies.json")])
        self.assertEqual(build.command("labels")[1:], ["scripts/metric_check.py", "labels", "--store",
                                                       str(self.root / "store.sqlite")])
        for step in rebuild.STEPS:
            self.assertEqual(build.command(step)[0], sys.executable)

    def test_a_whole_corpus_build_uses_the_committed_corpus_file(self):
        self.assertNotIn("--corpus", rebuild.Build(self.root, None, "voyage-4-large").command("catalog"))

    def test_extract_reuses_a_folder_that_already_has_files(self):
        build = rebuild.Build(self.root, ["AAPL"], "voyage-4-large")
        self.assertNotIn("--reuse", build.command("extract"))
        self.extractions(["0000320193-24-000001"])
        self.assertEqual(build.command("extract")[-1], "--reuse")


class Scope(Case):
    def test_the_corpus_part_holds_the_companies_with_those_tickers_and_all_their_tickers(self):
        self.assertEqual(self.main("--dry-run", tickers=("goog,AAPL",))[0], 0)
        self.main(tickers=("GOOG", "AAPL"))
        part = json.loads((self.root / "data" / "rebuild" / "corpus.json").read_text())
        committed = json.loads((ROOT / "corpus" / "companies.json").read_text())
        self.assertEqual(part["window"], committed["window"])
        self.assertEqual(sorted((c["cik"], tuple(c["tickers"])) for c in part["companies"]),
                         [(AAPL, ("AAPL",)), (GOOGL, ("GOOGL", "GOOG"))])

    def test_an_unknown_ticker_is_refused(self):
        code, _, err = self.main(tickers=("AAPL", "NOPE"))
        self.assertEqual((code, self.ran), (2, []))
        self.assertIn("NOPE", err)

    def test_a_catalog_holding_other_companies_is_refused(self):
        self.catalog(ciks=(AAPL, MCD, GOOGL))
        code, _, err = self.main()
        self.assertEqual((code, self.ran), (2, []))
        self.assertIn("use a new --root", err)


class Pins(Case):
    def test_the_committed_pins_are_copied_to_the_root(self):
        self.main()
        for name in rebuild.PIN_FILES:
            self.assertEqual((self.root / "audit" / name).read_bytes(), (ROOT / "audit" / name).read_bytes())

    def test_a_root_holding_other_pins_is_refused(self):
        (self.root / "audit").mkdir(parents=True)
        (self.root / "audit" / "page_readings.jsonl").write_text("{}\n")
        code, _, err = self.main()
        self.assertEqual((code, self.ran), (2, []))
        self.assertIn("not the committed audit/page_readings.jsonl", err)

    def test_a_dry_run_copies_nothing(self):
        self.main("--dry-run")
        self.assertFalse((self.root / "audit").exists())


class Running(Case):
    def test_every_step_but_the_paid_index_runs_in_order(self):
        code, out, _ = self.main()
        self.assertEqual(code, 0)
        self.assertEqual(self.ran, [s for s in rebuild.STEPS if s != "index"])
        self.assertIn("skipped; give --index to embed", out)

    def test_index_runs_with_the_flag(self):
        self.assertEqual(self.main("--index")[0], 0)
        self.assertEqual(self.ran, list(rebuild.STEPS))

    def test_index_runs_when_the_prompt_is_answered_yes(self):
        with mock.patch.object(rebuild, "confirm", return_value=True):
            self.main()
        self.assertIn("index", self.ran)

    def test_the_first_failure_stops_the_build_with_its_code(self):
        self.codes["check"] = 3
        code, _, err = self.main("--index")
        self.assertEqual((code, self.ran), (3, ["catalog", "fetch", "extract", "check"]))
        self.assertIn("step check failed with exit code 3", err)
        self.assertIn("check_extraction.py", err)

    def test_new_labels_stop_the_build_and_say_so(self):
        self.codes["labels"] = 1
        code, _, err = self.main()
        self.assertEqual(code, 1)
        self.assertIn("known_labels.json", err)

    def test_from_step_runs_that_step_and_every_later_one(self):
        code, out, _ = self.main("--from-step", "load", "--index")
        self.assertEqual((code, self.ran), (0, ["load", "index", "digests", "companies", "labels"]))
        self.assertIn("catalog: not run (--from-step load)", out)


class Complete(Case):
    PAGES = ("0000320193-24-000001", "0000320193-24-000002")

    def complete(self, step, build=None):
        return (build or rebuild.Build(self.root, ["AAPL", "MCD"], "voyage-4-large")).complete(step)

    def test_the_catalog_is_complete_when_it_lists_every_company(self):
        self.catalog(ciks=(AAPL,))
        self.assertIsNone(self.complete("catalog"))
        self.catalog(ciks=(MCD,))
        self.assertIsNotNone(self.complete("catalog"))

    def test_fetch_is_complete_when_no_page_is_pending_or_failed(self):
        self.catalog(pages=self.PAGES)
        self.assertIsNotNone(self.complete("fetch"))
        with closing(sqlite3.connect(self.root / "data" / "catalog.sqlite")) as db, db:
            db.execute("UPDATE documents SET status = 'failed' WHERE accession = ?", (self.PAGES[0],))
        self.assertIsNone(self.complete("fetch"))

    def test_a_failed_main_page_is_set_back_to_pending_before_fetch_runs(self):
        self.catalog(pages=self.PAGES)
        with closing(sqlite3.connect(self.root / "data" / "catalog.sqlite")) as db, db:
            db.execute("UPDATE documents SET status = 'failed' WHERE accession = ?", (self.PAGES[0],))
        self.main("--from-step", "fetch")
        with closing(sqlite3.connect(self.root / "data" / "catalog.sqlite")) as db:
            self.assertEqual(db.execute("SELECT status FROM documents WHERE accession = ?", (self.PAGES[0],)).fetchone(),
                             ("pending",))

    def test_extract_is_complete_when_every_page_has_its_extraction(self):
        self.catalog(pages=self.PAGES)
        self.extractions(self.PAGES[:1])
        self.assertIsNone(self.complete("extract"))
        self.extractions(self.PAGES)
        self.assertIsNotNone(self.complete("extract"))

    def passing_run(self, extractions_sha256, pins_sha256, **changes):
        run = {"run": "r1", "status": "completed", "limit": None, "extractions_sha256": extractions_sha256,
               "pins_sha256": pins_sha256, "summary": {"met": True, "unchecked": 0}, **changes}
        runs = self.root / "data" / "check_extraction" / "runs.jsonl"
        runs.parent.mkdir(parents=True, exist_ok=True)
        with runs.open("a") as out:
            out.write(json.dumps(run) + "\n")

    def built(self):
        self.catalog(pages=self.PAGES)
        self.extractions(self.PAGES)
        (self.root / "audit").mkdir(exist_ok=True)
        for name in rebuild.PIN_FILES:
            (self.root / "audit" / name).write_bytes((ROOT / "audit" / name).read_bytes())
        build = rebuild.Build(self.root, ["AAPL", "MCD"], "voyage-4-large")
        return build, *build.fingerprints()

    def test_the_fingerprint_is_the_listing_the_check_and_the_loader_use(self):
        build, extractions, pins = self.built()
        listing = check_extraction.Listing()
        for accession in sorted(self.PAGES):
            listing.add(accession, (self.root / "data" / "extractions" / f"{accession}.json").read_bytes())
        self.assertEqual(extractions, listing.hexdigest())
        self.assertEqual(pins, hashlib.sha256((ROOT / "audit" / "page_readings.jsonl").read_bytes()).hexdigest())

    def test_check_is_complete_only_after_a_passing_whole_run_on_these_extractions_and_pins(self):
        build, extractions, pins = self.built()
        self.assertIsNone(self.complete("check", build))
        self.passing_run("other", pins)
        self.passing_run(extractions, "other")
        self.passing_run(extractions, pins, limit=5)
        self.passing_run(extractions, pins, summary={"met": False, "unchecked": 0})
        self.assertIsNone(self.complete("check", build))
        self.passing_run(extractions, pins)
        self.assertIsNotNone(self.complete("check", build))

    def test_load_is_complete_when_the_store_was_loaded_from_these_extractions_and_pins(self):
        build, extractions, pins = self.built()
        with closing(sqlite3.connect(self.root / "store.sqlite")) as db, db:
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.executemany("INSERT INTO meta VALUES (?, ?)", [("extractions_sha256", "other"), ("pins_sha256", pins)])
        self.assertIsNone(self.complete("load", build))
        with closing(sqlite3.connect(self.root / "store.sqlite")) as db, db:
            db.execute("UPDATE meta SET value = ? WHERE key = 'extractions_sha256'", (extractions,))
        self.assertIsNotNone(self.complete("load", build))

    def test_digests_are_complete_when_made_from_this_store(self):
        from filingqa import store
        build = rebuild.Build(self.root, ["AAPL"], "voyage-4-large")
        self.root.mkdir(parents=True)
        (self.root / "store.sqlite").write_bytes(b"a store")
        build.digests.write_text(json.dumps({"store_sha256": "other"}))
        self.assertIsNone(build.complete("digests"))
        build.digests.write_text(json.dumps({"store_sha256": store.fingerprint(self.root / "store.sqlite")}))
        self.assertIsNotNone(build.complete("digests"))

    def test_the_companies_and_labels_steps_always_run(self):
        build = rebuild.Build(self.root, ["AAPL"], "voyage-4-large")
        self.assertEqual((build.complete("companies"), build.complete("labels")), (None, None))

    def test_a_complete_step_is_skipped(self):
        self.catalog()
        code, out, _ = self.main()
        self.assertEqual(code, 0)
        self.assertNotIn("catalog", self.ran)
        self.assertIn("catalog: complete, skipped", out)


if __name__ == "__main__":
    unittest.main()
