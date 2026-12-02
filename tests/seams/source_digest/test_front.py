"""The builder writes the reader's file beside the store."""
import gzip
import hashlib
import io
import json
import runpy
import socket
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from filingqa import canonical
from tests.support.s1b import A_K1, B_K1, build_store, filing


ROOT = Path(__file__).resolve().parents[3]
A2 = b'<script type="text/javascript"  src="/BD89aLWcBtkEBCtVU1HN0koA/w3EDchJVm0rfck9k5Q/WHQ5MQ/NGUpFQN/6cxs"></script>'
A3 = b'<script type="text/javascript"  src="/pX5e6GFhZ/GvPF9r/yp1TG/mqt662E/Vup9zLLpXrXbz2V9VY/RAJUAVAj/Gx5/Fd1AGVSI"></script>'
CLAIMS = {A_K1: "Sales rose.", B_K1: "Costs fell."}
EARLIER_TAG = b'<script type="text/javascript"  src="/earlier"></script>'
FILER_TAG = b'<script type="text/javascript"  src="/filer"></script>'
# A has two qualifying tags. The invalid UTF-8 byte before the last tag belongs to the filer.
PREFIX = b"<html><body>" + EARLIER_TAG + b"</body><body>Sales rose.\xff\n "
SUFFIX = b"\t</BoDy>\n</html>\n"
# B has no qualifying tag. The lowercase script is followed by prose, the other is uppercase.
SECOND = b"<html><body>" + FILER_TAG + b"Costs fell." + A2.replace(b"<script", b"<SCRIPT") + b"</body></html>"
SERVED = {A_K1: PREFIX + A2 + SUFFIX, B_K1: SECOND}
STRIPPED = {A_K1: PREFIX + SUFFIX, B_K1: SECOND}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def raw_file(root, accession):
    return root / "data/raw/filings/1" / accession / "f.htm.gz"


def tiny_store(root):
    path = build_store(root / "two.sqlite", [
        filing(acc, ticker, "10-K", "2025-02-10", [CLAIMS[acc]])
        for acc, ticker in ((B_K1, "BBB"), (A_K1, "AAA"))
    ])
    with closing(sqlite3.connect(path)) as db, db:
        for accession, body in SERVED.items():
            db.execute("UPDATE filing SET page_sha256 = ? WHERE accession = ?", (sha(body), accession))
    catalog = root / "catalog.sqlite"
    with closing(sqlite3.connect(catalog)) as db, db:
        db.execute("CREATE TABLE documents (accession TEXT, filename TEXT, raw_path TEXT, "
                   "size_bytes INTEGER, is_main INTEGER, status TEXT, sha256 TEXT)")
        for accession, body in SERVED.items():
            path_to_raw = raw_file(root, accession)
            path_to_raw.parent.mkdir(parents=True)
            path_to_raw.write_bytes(gzip.compress(body, mtime=0))
            # Same accession, different document. Only the filename in sec_url selects the main page.
            db.execute("INSERT INTO documents VALUES (?, 'exhibit.htm', 'unused.gz', 5, 0, 'fetched', ?)",
                       (accession, sha(b"other")))
            size = len(STRIPPED[accession]) + (1 if accession == B_K1 else 0)
            db.execute("INSERT INTO documents VALUES (?, 'f.htm', ?, ?, 1, 'fetched', ?)",
                       (accession, str(path_to_raw.relative_to(root)), size, sha(body)))
    return path, catalog


@contextmanager
def no_network():
    with (patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")),
          patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected connection"))):
        yield


def build(path, catalog, root):
    script = str(ROOT / "scripts/source_digests.py")
    argv = [script, "--store", str(path), "--catalog", str(catalog), "--root", str(root)]
    stdout, stderr = io.StringIO(), io.StringIO()
    code = 0
    with (no_network(), patch.object(sys, "argv", argv), patch.object(sys, "path", sys.path.copy()),
          redirect_stdout(stdout), redirect_stderr(stderr)):
        try:
            runpy.run_path(script, run_name="__main__")
        except SystemExit as exc:
            code = 0 if exc.code is None else exc.code
    return code, stdout.getvalue(), stderr.getvalue()


class BuilderFileTests(unittest.TestCase):
    def assert_refusal(self, result, accession):
        code, _, stderr = result
        self.assertEqual(code, 1, stderr)
        line, = stderr.splitlines()
        reported, reason = line.split(" ", 1)
        self.assertEqual(reported, accession)
        self.assertTrue(reason.strip())

    def test_file_binds_each_digest_to_its_served_page_and_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, catalog = tiny_store(root)
            fingerprint = sha(path.read_bytes())
            filings = {
                acc: {"bytes": len(STRIPPED[acc]), "canonical_sha256": sha(STRIPPED[acc]),
                      "document_sha256": sha(body), "tag_removed": acc == A_K1}
                for acc, body in SERVED.items()
            }
            expected = canonical({"v": 1, "rule": 1, "store_sha256": fingerprint, "filings": filings})
            for attempt in (1, 2):
                with self.subTest(build=attempt):
                    code, stdout, stderr = build(path, catalog, root)
                    self.assertEqual(code, 0, stderr)
                    self.assertEqual(Path(f"{path}.source-digests.json").read_bytes(), expected)
                    self.assertEqual(sha(path.read_bytes()), fingerprint)
                    summary_line, = stdout.splitlines()
                    summary = json.loads(summary_line)
                    self.assertGreaterEqual(summary.pop("seconds"), 0)
                    self.assertEqual(summary, {"filings": 2, "tag_removed": 1,
                                               "size_matches_index": 1, "size_differs": [B_K1]})

    def test_wrong_served_page_prevents_publication_for_both_filings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, catalog = tiny_store(root)
            replacement = b"unrelated page"
            raw_file(root, B_K1).write_bytes(gzip.compress(replacement, mtime=0))
            with closing(sqlite3.connect(catalog)) as db, db:
                db.execute("UPDATE documents SET sha256=? WHERE accession=? AND filename='f.htm'",
                           (sha(replacement), B_K1))
            self.assert_refusal(build(path, catalog, root), B_K1)
            self.assertFalse(Path(f"{path}.source-digests.json").exists())

    def test_missing_catalog_row_missing_file_and_invalid_gzip_prevent_publication(self):
        for defect in ("missing row", "missing file", "invalid gzip"):
            with self.subTest(defect=defect), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                path, catalog = tiny_store(root)
                if defect == "missing row":
                    with closing(sqlite3.connect(catalog)) as db, db:
                        db.execute("DELETE FROM documents WHERE accession=? AND filename='f.htm'", (B_K1,))
                elif defect == "missing file":
                    raw_file(root, B_K1).unlink()
                else:
                    raw_file(root, B_K1).write_bytes(b"not gzip")
                self.assert_refusal(build(path, catalog, root), B_K1)
                self.assertFalse(Path(f"{path}.source-digests.json").exists())

    def test_failed_rebuild_preserves_published_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, catalog = tiny_store(root)
            code, _, stderr = build(path, catalog, root)
            self.assertEqual(code, 0, stderr)
            side = Path(f"{path}.source-digests.json")
            published = side.read_bytes()
            raw_file(root, B_K1).write_bytes(gzip.compress(b"bad revision", mtime=0))
            self.assert_refusal(build(path, catalog, root), B_K1)
            self.assertTrue(side.is_file())
            self.assertEqual(side.read_bytes(), published)

    def test_missing_index_size_is_listed_and_the_filing_is_published(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, catalog = tiny_store(root)
            with closing(sqlite3.connect(catalog)) as db, db:
                db.execute("UPDATE documents SET size_bytes=NULL WHERE accession=? AND filename='f.htm'", (B_K1,))
            code, stdout, stderr = build(path, catalog, root)
            self.assertEqual(code, 0, stderr)
            summary = json.loads(stdout)
            self.assertEqual(summary["size_matches_index"], 1)
            self.assertEqual(summary["size_differs"], [B_K1])
            entries = json.loads(Path(f"{path}.source-digests.json").read_bytes())["filings"]
            self.assertEqual(entries[B_K1]["bytes"], len(STRIPPED[B_K1]))
