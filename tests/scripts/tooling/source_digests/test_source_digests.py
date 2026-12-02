"""CN3, design-v1-s6b C. Exercise the script through its documented command line."""
import gzip
import hashlib
import io
import json
import math
import os
import runpy
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from filingqa import canonical, store

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "source_digests.py"
TAG = (b'<script type="text/javascript"  src="/BD89aLWcBtkEBCtVU1HN0koA/'
       b'w3EDchJVm0rfck9k5Q/WHQ5MQ/NGUpFQN/6cxs"></script>')
PREFIX = b"<html><body>Sales &amp; costs\r\n "
LOWER_END = b"</body>\n</html>\n"
UPPER_END = b"\t\r\n</BODY></html>"
NO_TAG = PREFIX + LOWER_END


def accession(number):
    return f"0000950170-24-{number:06d}"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def expected_entry(served, stripped, removed):
    return {"canonical_sha256": digest(stripped), "bytes": len(stripped),
            "tag_removed": removed, "document_sha256": digest(served)}


def run_cli(argv):
    with (patch.object(sys, "argv", argv),
          patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]),
          patch.object(socket.socket, "__init__", side_effect=AssertionError("socket opened")) as sock,
          patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS lookup")) as dns):
        try:
            runpy.run_path(argv[0], run_name="__main__")
        except SystemExit as stop:
            code = 0 if stop.code is None else stop.code
        else:
            code = 0
        sock.assert_not_called()
        dns.assert_not_called()
    return code


def trace_cli():
    # Audit hooks cannot be removed. Install this one only in the CLI child.
    trace_path, *argv = sys.argv[1:]
    events = []

    def observe(event, args):
        if event in ("open", "sqlite3.connect") and not isinstance(args[0], int):
            events.append((event, os.fsdecode(args[0])))

    sys.addaudithook(observe)
    code = run_cli(argv)
    Path(trace_path).write_text(json.dumps(events))
    raise SystemExit(code)


class BuilderCase(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), f"missing CN3 script: {SCRIPT}")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.root = base / "corpus"
        self.store = base / "stores" / "tiny.sqlite"
        self.catalog = base / "catalog.sqlite"
        self.output = Path(str(self.store) + ".source-digests.json")
        self.store.parent.mkdir()
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            store.create_schema(db)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("""CREATE TABLE documents (
                accession TEXT, filename TEXT, is_main INTEGER, status TEXT,
                raw_path TEXT, sha256 TEXT, size_bytes INTEGER,
                PRIMARY KEY (accession, filename))""")

    def add_document(self, number, filename, page, size, is_main, relative=None):
        if relative is None:
            relative = Path("objects") / accession(number) / (filename + ".gz")
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(page, mtime=0))
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("INSERT INTO documents VALUES (?, ?, ?, 'fetched', ?, ?, ?)",
                       (accession(number), filename, is_main, str(relative), digest(page), size))
        return path

    def add_filing(self, number, page=NO_TAG, size=None, is_main=1, *, filename="report.htm", relative=None):
        acc = accession(number)
        url = f"https://www.sec.gov/Archives/edgar/data/789019/{acc.replace('-', '')}/{filename}"
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("INSERT INTO filing (accession, sec_url, page_sha256) VALUES (?, ?, ?)",
                       (acc, url, digest(page)))
        return self.add_document(number, filename, page, size, is_main, relative)

    def three_filings(self):
        lower = PREFIX + TAG + LOWER_END
        upper = PREFIX + TAG + UPPER_END
        self.add_filing(3, NO_TAG, size=None)
        self.add_filing(2, upper, size=len(upper), filename="annual-2024.htm", relative="blobs/df/78.gz")
        self.add_document(1, "exhibit.htm", b"other document", 14, is_main=1)
        self.add_filing(1, lower, size=len(PREFIX + LOWER_END), is_main=0)
        return {accession(1): expected_entry(lower, PREFIX + LOWER_END, True),
                accession(2): expected_entry(upper, PREFIX + UPPER_END, True),
                accession(3): expected_entry(NO_TAG, NO_TAG, False)}

    def invoke(self, *, trace=None):
        before = (self.store.read_bytes(), self.store.stat().st_mtime_ns)
        out, err = io.StringIO(), io.StringIO()
        argv = [str(SCRIPT), "--store", str(self.store), "--catalog", str(self.catalog),
                "--root", str(self.root)]
        if trace is None:
            with redirect_stdout(out), redirect_stderr(err):
                code = run_cli(argv)
            result = (code, out.getvalue(), err.getvalue())
        else:
            runner = "from tests.scripts.tooling.source_digests.test_source_digests import trace_cli; trace_cli()"
            child = subprocess.run(
                [sys.executable, "-B", "-c", runner, str(trace), *argv],
                cwd=ROOT, capture_output=True, text=True, check=False)
            result = (child.returncode, child.stdout, child.stderr)
        self.assertEqual((self.store.read_bytes(), self.store.stat().st_mtime_ns), before)
        self.assertEqual(set(self.store.parent.iterdir()) - {self.output}, {self.store})
        return result

    def traced_opens(self, event):
        trace = self.catalog.parent / "opens.json"
        code, _, err = self.invoke(trace=trace)
        self.assertEqual(code, 0, err)
        return [path for kind, path in json.loads(trace.read_text()) if kind == event]

    def success(self):
        code, out, err = self.invoke()
        self.assertEqual(code, 0, err)
        return out


class BuildTests(BuilderCase):
    def test_exact_repeatable_file_for_three_filings(self):
        entries = self.three_filings()
        expected = canonical({"v": 1, "rule": 1, "store_sha256": store.fingerprint(self.store),
                              "filings": entries})
        for run in (1, 2):
            with self.subTest(run=run):
                self.success()
                self.assertEqual(self.output.read_bytes(), expected)

    def test_one_summary_counts_canonical_sizes_including_null(self):
        self.three_filings()
        lines = self.success().splitlines()
        self.assertEqual(len(lines), 1)
        summary = json.loads(lines[0])
        self.assertEqual(set(summary), {"filings", "tag_removed", "size_matches_index",
                                        "size_differs", "seconds"})
        seconds = summary.pop("seconds")
        self.assertIn(type(seconds), (float, int))
        self.assertTrue(math.isfinite(seconds))
        self.assertGreaterEqual(seconds, 0)
        differs = summary.pop("size_differs")
        self.assertIsInstance(differs, list)
        self.assertEqual(differs, [accession(2), accession(3)])
        self.assertEqual(canonical(summary), canonical({"filings": 3, "tag_removed": 2,
                                                       "size_matches_index": 1}))

    def test_script_literal_remains_case_sensitive(self):
        page = PREFIX + TAG.replace(b"<script", b"<SCRIPT") + LOWER_END
        self.add_filing(1, page, len(page))
        self.success()
        entry = json.loads(self.output.read_bytes())["filings"][accession(1)]
        self.assertEqual(canonical(entry), canonical(expected_entry(page, page, False)))

    def test_last_qualifying_tag_only_and_other_bytes_preserved(self):
        rotated = b'<script type="text/javascript"  src="/new_7/A-b"></script>'
        earlier = PREFIX + rotated + b" ordinary content\xff\n" + TAG + LOWER_END
        tail = b"\f</bOdY>\r\n"
        multiple = earlier + rotated + tail
        near_miss = PREFIX + rotated + b" still filing text " + LOWER_END
        self.add_filing(1, multiple)
        self.add_filing(2, near_miss)
        self.success()
        entries = json.loads(self.output.read_bytes())["filings"]
        self.assertEqual(canonical(entries), canonical({
            accession(1): expected_entry(multiple, earlier + tail, True),
            accession(2): expected_entry(near_miss, near_miss, False),
        }))

    def test_raw_files_opened_once_each_in_accession_order(self):
        names = {3: "second.gz", 1: "third.gz", 2: "first.gz"}
        for number, name in names.items():
            self.add_filing(number, relative=f"blobs/{name}")
        opened = [Path(path).name for path in self.traced_opens("open")]
        self.assertEqual([name for name in opened if name in names.values()],
                         [names[n] for n in (1, 2, 3)])

    def test_size_differs_caps_the_list_and_keeps_counting(self):
        for number in range(23, 0, -1):
            self.add_filing(number, size=len(NO_TAG) if number == 23 else 0)
        summary = json.loads(self.success())
        self.assertEqual(summary["filings"], 23)
        self.assertEqual(summary["size_matches_index"], 1)
        listed = summary["size_differs"]
        self.assertIsInstance(listed, list)
        self.assertEqual(listed, [accession(i) for i in range(1, 21)])
        self.assertEqual(len(json.loads(self.output.read_bytes())["filings"]), 23)

    def test_replaces_previous_file_from_same_directory(self):
        self.add_filing(1)
        previous = b'{"v":0}'
        self.output.write_bytes(previous)
        publications = []

        def observe(rename):
            def publish(src, dst, *args, **kwargs):
                # Both path-based and directory-fd-based renames publish the same way.
                if Path(dst).name == self.output.name:
                    src_dir = os.stat(Path(src).parent, dir_fd=kwargs.get("src_dir_fd"))
                    if os.path.samestat(src_dir, self.store.parent.stat()):
                        publications.append(((self.store.parent / Path(src).name).read_bytes(),
                                             self.output.read_bytes()))
                return rename(src, dst, *args, **kwargs)
            return publish

        with patch.object(os, "replace", observe(os.replace)), patch.object(os, "rename", observe(os.rename)):
            self.success()
        self.assertIn((self.output.read_bytes(), previous), publications)

    def test_read_only_inputs_and_immutable_store(self):
        self.add_filing(1)
        # SQLite reports the database argument even for dbapi2.connect or
        # previously imported aliases. Replay it on our writable fixtures.
        checked = set()
        for database in self.traced_opens("sqlite3.connect"):
            uri = urlsplit(database)
            path = Path(unquote(uri.path) if uri.scheme == "file" else database).resolve()
            if path not in (self.store.resolve(), self.catalog.resolve()):
                continue
            checked.add(path)
            if path == self.store.resolve():
                options = parse_qs(uri.query)
                self.assertEqual(options.get("mode"), ["ro"])
                self.assertEqual(options.get("immutable"), ["1"])
            table = "filing" if path == self.store.resolve() else "documents"
            with closing(sqlite3.connect(database, uri=True)) as db:
                with self.assertRaises(sqlite3.OperationalError) as denied:
                    db.execute(f"UPDATE {table} SET accession = accession WHERE 0")
                self.assertEqual(denied.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY)
        self.assertEqual(checked, {self.store.resolve(), self.catalog.resolve()})


class RefusalTests(BuilderCase):
    # Reject recognizable diagnoses used for the wrong fault. C does not
    # require a particular vocabulary for a correctly diagnosed fault.
    known_diagnoses = {
        "no catalog document": "missing row", "missing catalog row": "missing row",
        "missing file": "missing file", "missing raw file": "missing file",
        "not gzip": "not gzip", "could not decompress": "not gzip",
        "hash mismatch": "wrong hash", "checksum mismatch": "wrong hash",
    }

    def break_document(self, number, path, fault):
        if fault == "missing row":
            with closing(sqlite3.connect(self.catalog)) as db, db:
                db.execute("DELETE FROM documents WHERE accession = ?", (accession(number),))
        elif fault == "missing file":
            path.unlink()
        elif fault == "not gzip":
            # The plain bytes have exactly the expected digest.
            path.write_bytes(NO_TAG)
        elif fault == "truncated gzip":
            path.write_bytes(path.read_bytes()[:-4])
        elif fault == "raw alone changed":
            path.write_bytes(gzip.compress(NO_TAG.replace(b"Sales", b"Gross"), mtime=0))
        elif fault == "wrong hash":
            # Canonicalizing first would hide this change to the served bytes.
            changed = NO_TAG.replace(LOWER_END, TAG + LOWER_END)
            path.write_bytes(gzip.compress(changed, mtime=0))
            with closing(sqlite3.connect(self.catalog)) as db, db:
                db.execute("UPDATE documents SET sha256 = ? WHERE accession = ? AND filename = ?",
                           (digest(changed), accession(number), "report.htm"))
        elif fault in ("null store hash", "empty store hash"):
            with closing(sqlite3.connect(self.store)) as db, db:
                db.execute("UPDATE filing SET page_sha256 = ? WHERE accession = ?",
                           (None if fault == "null store hash" else "", accession(number)))
        else:
            self.fail(f"unknown fixture fault: {fault}")

    def assert_refused(self, faults, *, good=()):
        paths = {n: self.add_filing(n) for n in (*faults, *good)}
        # A legitimate side file for this exact store can predate damage to its inputs.
        earlier = canonical({"v": 1, "rule": 1, "store_sha256": store.fingerprint(self.store),
                             "filings": {accession(n): expected_entry(NO_TAG, NO_TAG, False) for n in paths}})
        for number, fault in faults.items():
            self.break_document(number, paths[number], fault)
        self.check_refusals(faults, earlier)

    def check_refusals(self, faults, earlier):
        categories = {"truncated gzip": "not gzip", "raw alone changed": "wrong hash",
                      "null store hash": "wrong hash", "empty store hash": "wrong hash"}
        for prior in (False, True):
            with self.subTest(prior=prior):
                if prior:
                    self.output.write_bytes(earlier)
                    before = self.output.stat()
                code, out, err = self.invoke()
                self.assertEqual(code, 1, err)
                self.assertEqual(out, "")
                lines = err.splitlines()
                self.assertEqual(len(lines), len(faults), err)
                reasons = {}
                for line, number in zip(lines, sorted(faults), strict=True):
                    acc, sep, reason = line.partition(" ")
                    self.assertEqual(acc, accession(number))
                    self.assertEqual(sep, " ")
                    cause = categories.get(faults[number], faults[number])
                    wording = reason.casefold().replace(acc, "<accession>").strip().rstrip(".")
                    self.assertNotIn(wording, ("", "refused", "error", "failed"), line)
                    if wording in self.known_diagnoses:
                        self.assertEqual(self.known_diagnoses[wording], cause, line)
                    self.assertEqual(reasons.setdefault(wording, cause), cause, line)
                if prior:
                    self.assertEqual(self.output.read_bytes(), earlier)
                    after = self.output.stat()
                    self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                else:
                    self.assertFalse(self.output.exists())

    def test_missing_catalog_document(self):
        self.assert_refused({1: "missing row"})

    def test_missing_raw_file(self):
        self.assert_refused({1: "missing file"})

    def test_not_gzip(self):
        self.assert_refused({1: "not gzip"})

    def test_truncated_gzip(self):
        self.assert_refused({1: "truncated gzip"})

    def test_decompressed_hash_differs_from_store(self):
        self.assert_refused({1: "wrong hash"})

    def test_changed_gzip_with_both_database_hashes_intact(self):
        self.assert_refused({1: "raw alone changed"})

    def test_null_and_empty_store_hashes(self):
        self.assert_refused({1: "null store hash", 2: "empty store hash"})

    def test_swapped_gzip_bodies_refuse_both_filings(self):
        first = self.add_filing(1, b"first filing")
        second = self.add_filing(2, b"second filing")
        self.success()
        earlier = self.output.read_bytes()
        self.output.unlink()
        first_bytes = first.read_bytes()
        first.write_bytes(second.read_bytes())
        second.write_bytes(first_bytes)
        self.check_refusals({1: "wrong hash", 2: "wrong hash"}, earlier)

    def test_all_refused_accessions_reported_in_order(self):
        self.assert_refused({5: "missing row", 4: "missing file", 2: "not gzip", 1: "wrong hash"}, good=[3])
