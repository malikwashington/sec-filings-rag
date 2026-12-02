"""Consumers get hand-written files, independent of the side-file builder."""
import gzip
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from filingqa import cli
from tests.seams.source_digest.test_front import A2, no_network
from tests.support.s1b import A_K1, B_K1


UNREADABLE = "the source digests file could not be read"
STORE_SHA = hashlib.sha256(b"fixture store").hexdigest()
ENTRY = {"canonical_sha256": "ab" * 32, "document_sha256": "cd" * 32, "bytes": 0, "tag_removed": False}


class SideFileReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Path(self.temp.name) / "one.sqlite"
        self.store.write_bytes(b"fixture store")
        self.side = Path(f"{self.store}.source-digests.json")
        self.file = {"v": 1, "rule": 1, "store_sha256": STORE_SHA, "filings": {A_K1: ENTRY, B_K1: ENTRY}}

    def read(self, fingerprint=STORE_SHA):
        from filingqa.source_digest import read_digests

        return read_digests(self.store, fingerprint)

    def write(self, value):
        self.side.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    def refused(self, reason, fingerprint=STORE_SHA):
        self.assertEqual(self.read(fingerprint), {"sha256": None, "filings": None, "reason": reason})

    def test_loaded_hash_covers_exact_file_bytes(self):
        self.write(self.file)
        self.assertEqual(self.read(), {"sha256": hashlib.sha256(self.side.read_bytes()).hexdigest(),
                                       "filings": self.file["filings"], "reason": None})

    def test_absent_file(self):
        self.refused("no source digests file beside the store")

    def test_unavailable_fingerprint_and_another_store(self):
        self.write(self.file)
        self.refused("the store could not be fingerprinted", None)
        self.refused("the source digests file was built for another store", "ef" * 32)

    def test_unreadable_or_invalid_json(self):
        self.side.mkdir()
        self.refused(UNREADABLE)
        self.side.rmdir()
        self.side.write_bytes(b'{"filings":')
        self.refused(UNREADABLE)

    def test_malformed_envelope(self):
        for value in ([], None, "x", 1):
            with self.subTest(top_level=value):
                self.write(value)
                self.refused(UNREADABLE)
        for key, bad in (("v", 2), ("v", True), ("v", 1.0), ("rule", 2), ("rule", True),
                         ("rule", 1.0), ("filings", []), ("filings", None)):
            with self.subTest(key=key, value=bad):
                self.write({**self.file, key: bad})
                self.refused(UNREADABLE)
        for key in ("v", "rule", "filings"):
            with self.subTest(missing=key):
                self.write({k: v for k, v in self.file.items() if k != key})
                self.refused(UNREADABLE)

    def test_one_malformed_entry_refuses_whole_file(self):
        defects = {
            "canonical_sha256": [None, "ab" * 31, "ab" * 32 + "a", "AB" * 32, "g" * 64],
            "document_sha256": [None, "cd" * 31, "cd" * 32 + "c", "CD" * 32, "z" * 64],
            "bytes": [None, -1, 0.5, "0", True],
            "tag_removed": [None, 0, 1, "false"],
        }
        bad_rows = [("entry", None), ("entry", [])]
        for key, values in defects.items():
            bad_rows.append((f"absent {key}", {k: v for k, v in ENTRY.items() if k != key}))
            bad_rows.extend((f"{key}={bad!r}", {**ENTRY, key: bad}) for bad in values)
        for defect, row in bad_rows:
            with self.subTest(defect=defect):
                self.write({**self.file, "filings": {A_K1: ENTRY, B_K1: row}})
                self.refused(UNREADABLE)


def offline(record_path, raw_folder):
    output = io.StringIO()
    with redirect_stdout(output), no_network():
        code = cli.main(["verify-source", "--record", str(record_path), "--offline", str(raw_folder)])
    return code, output.getvalue().splitlines()


class OfflineRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.record = root / "answer.json"
        self.folder = root / "raw"
        page = self.folder / "1" / A_K1 / "report.htm.gz"
        page.parent.mkdir(parents=True)
        before, after = b"<html><body>Revenue\n ", b"</body>\n</html>\n"
        body = before + A2 + after
        page.write_bytes(gzip.compress(body, mtime=0))
        self.digest = hashlib.sha256(before + after).hexdigest()
        self.source = {"accession": A_K1, "sec_url": "https://www.sec.gov/Archives/edgar/data/1/"
                       + A_K1.replace("-", "") + "/report.htm", "document_sha256": hashlib.sha256(body).hexdigest()}

    def check_record(self, source, code, lines):
        self.record.write_text(json.dumps({"provenance": {"sources": [source]}}), encoding="utf-8")
        self.assertEqual(offline(self.record, self.folder), (code, lines))

    def test_handwritten_record_matches_a2_file(self):
        self.check_record({**self.source, "document_canonical_sha256": self.digest}, 0,
                          [f"match {A_K1} {self.digest}", "1 filings: 1 match, 0 mismatch, 0 not checked"])

    def test_legacy_or_null_canonical_digest_skips_served_digest(self):
        for extra in ({}, {"document_canonical_sha256": None}):
            with self.subTest(extra=extra):
                self.check_record({**self.source, **extra}, 2, [
                    f"not checked {A_K1} no canonical digest recorded", "1 filings: 0 match, 0 mismatch, 1 not checked",
                ])
