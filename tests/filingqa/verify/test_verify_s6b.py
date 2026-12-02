"""CN8. Verify the filer's bytes across SEC tag rotations and legacy records."""
import gzip
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from filingqa import verify


ACCESSION = "0000950170-24-087843"
OTHER = "0000950170-23-012345"
FILENAME = "msft-20240630.htm"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/789019/"
PREFIX = b"<html><body>Revenue 42\r\n\xff\n "
ENDING = b"</body>\n</html>\n"
PAGE = PREFIX + ENDING
A2 = b'<script type="text/javascript"  src="/BD89aLWcBtkEBCtVU1HN0koA/w3EDchJVm0rfck9k5Q/WHQ5MQ/NGUpFQN/6cxs"></script>'
A3 = b'<script type="text/javascript"  src="/pX5e6GFhZ/GvPF9r/yp1TG/mqt662E/Vup9zLLpXrXbz2V9VY/RAJUAVAj/Gx5/Fd1AGVSI"></script>'
DISK_PAGE = PREFIX + A2 + ENDING
LIVE_PAGE = PREFIX + A3 + ENDING
MISSING = "no canonical digest recorded"


def setUpModule():
    for owner, name in ((socket.socket, "__init__"), (socket, "getaddrinfo")):
        unittest.enterModuleContext(patch.object(owner, name, side_effect=AssertionError("unexpected network access")))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def legacy_source(accession=ACCESSION, served=DISK_PAGE):
    return {"accession": accession, "sec_url": ARCHIVE + accession.replace("-", "") + "/" + FILENAME,
            "document_sha256": digest(served), "extraction_sha256": "a" * 64,
            "fetched_at": None, "fetched_at_basis": None,
            "errors": {"fetched_at": "fetch time was not recorded when this corpus was fetched"}}


def source(served=DISK_PAGE, canonical=PAGE, *, accession=ACCESSION):
    return {**legacy_source(accession, served), "document_canonical_sha256": digest(canonical)}


def source_with_null_digest():
    item = legacy_source()
    item["document_canonical_sha256"] = None
    item["errors"]["document_canonical_sha256"] = "no source digests given"
    return item


def record(*sources):
    setup = {"fingerprint": None, "parts": {}, "errors": {"setup": "not given to build_record"}}
    return {"provenance": {"v": 1, "setup": setup, "sources": list(sources)}}


def write_raw(folder, accession, body):
    path = folder / "789019" / accession / (FILENAME + ".gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(body))


class TargetTests(unittest.TestCase):
    def test_expected_is_canonical(self):
        item = source()
        self.assertEqual(verify.targets(record(item)), [
            {"accession": ACCESSION, "sec_url": item["sec_url"], "expected": digest(PAGE), "reason": None}
        ])

    def test_absent_and_null_skip_even_with_served_digest(self):
        for case, item in (("absent", legacy_source()), ("null", source_with_null_digest()),
                           ("served digest also null", {**legacy_source(), "document_sha256": None})):
            with self.subTest(case=case):
                self.assertEqual(verify.targets(record(item)), [
                    {"accession": ACCESSION, "sec_url": item["sec_url"], "expected": None, "reason": MISSING}
                ])

    def test_non_sec_address_reason(self):
        """DELIBERATE PIN. A digest does not authorize an address outside the SEC archive."""
        for url in ("https://example.invalid/Archives/edgar/data/789019/1/filing.htm",
                    "https://www.sec.gov/Archives/edgar/filing.htm"):
            with self.subTest(url=url):
                item = {**source(), "sec_url": url}
                read = Mock(return_value=DISK_PAGE)
                self.assertEqual(verify.targets(record(item))[0]["reason"], "not an SEC archive address")
                row, = verify.verify(record(item), read)
                self.assertEqual((row["status"], row["reason"]), ("not checked", "not an SEC archive address"))
                read.assert_not_called()


class CanonicalVerificationTests(unittest.TestCase):
    def assert_checked(self, value, read, status, expected, actual):
        self.assertEqual(verify.verify(value, read), [
            {"accession": ACCESSION, "status": status, "expected": digest(expected),
             "actual": digest(actual), "reason": None}
        ])

    def test_rotating_tag_matches_same_record_twice(self):
        value = record(source())
        read = Mock(side_effect=[DISK_PAGE, LIVE_PAGE])
        for tag in ("A2", "A3"):
            with self.subTest(tag=tag):
                self.assert_checked(value, read, "match", PAGE, PAGE)
        self.assertEqual(read.call_count, 2)

    def test_changed_filing_reports_digest_of_bytes_read(self):
        changed = LIVE_PAGE.replace(b"42", b"43")
        self.assert_checked(record(source()), lambda _: changed, "mismatch", PAGE, PAGE.replace(b"42", b"43"))

    def test_exact_download_with_wrong_canonical_digest(self):
        actual = digest(PAGE)
        wrong_last_digit = "1" if actual.endswith("0") else "0"
        for expected in (digest(DISK_PAGE), actual[:-1] + wrong_last_digit):
            with self.subTest(expected=expected):
                item = {**source(), "document_canonical_sha256": expected}
                self.assertEqual(verify.verify(record(item), lambda _: DISK_PAGE), [
                    {"accession": ACCESSION, "status": "mismatch", "expected": expected,
                     "actual": actual, "reason": None}
                ])

    def test_non_string_recorded_digest_mismatches(self):
        # Design question 1. Preserve the recorded value when reporting a mismatch.
        item = {**source(), "document_canonical_sha256": 42}
        self.assertEqual(verify.verify(record(item), lambda _: DISK_PAGE), [
            {"accession": ACCESSION, "status": "mismatch", "expected": 42,
             "actual": digest(PAGE), "reason": None}
        ])

    def test_two_filings_use_their_own_url_and_digest_in_order(self):
        second_body = DISK_PAGE.replace(b"42", b"17")
        second_page = PAGE.replace(b"42", b"17")
        first = source()
        second = source(second_body, second_page, accession=OTHER)
        bodies = {first["sec_url"]: LIVE_PAGE, second["sec_url"]: second_body}
        read = Mock(side_effect=lambda target: bodies[target["sec_url"]])
        rows = verify.verify(record(first, second), read)
        self.assertEqual([call.args[0]["sec_url"] for call in read.call_args_list],
                         [first["sec_url"], second["sec_url"]])
        self.assertEqual(rows, [
            {"accession": ACCESSION, "status": "match", "expected": digest(PAGE),
             "actual": digest(PAGE), "reason": None},
            {"accession": OTHER, "status": "match", "expected": digest(second_page),
             "actual": digest(second_page), "reason": None},
        ])

    def test_tag_free_matches_plain_sha256(self):
        """DELIBERATE PIN. Without a tag the plain SHA-256 still matches."""
        self.assert_checked(record(source(served=PAGE)), lambda _: PAGE, "match", PAGE, PAGE)

    def test_tag_separated_from_body_by_markup_is_kept(self):
        """DELIBERATE PIN. Intervening markup keeps the entire filing in the hash."""
        page = PREFIX + A2 + b"<p>x</p>" + ENDING
        self.assert_checked(record(source(page, page)), lambda _: page, "match", page, page)

    def test_tag_literal_case_and_body_case(self):
        # J6. The first tag belongs to the filing. Only the second fits rule 1.
        prefix = PREFIX + A2.replace(b"<script", b"<SCRIPT") + b"</body>\n"
        ending = b"\t\r\n</BoDy>\n</html>\n"
        served = prefix + A3 + ending
        kept = prefix + ending
        self.assert_checked(record(source(served, kept)), lambda _: served, "match", kept, kept)
        near_miss = PREFIX + A2.replace(b"<script", b"<SCRIPT") + ENDING
        self.assert_checked(record(source(near_miss, near_miss)), lambda _: near_miss,
                            "match", near_miss, near_miss)

    def test_old_record_skips_each_filing_without_reading(self):
        for case, first in (("absent", legacy_source()), ("null", source_with_null_digest())):
            with self.subTest(case=case):
                read = Mock(return_value=LIVE_PAGE)
                rows = verify.verify(record(first, legacy_source(OTHER, PAGE)), read)
                read.assert_not_called()
                self.assertEqual(rows, [
                    {"accession": accession, "status": "not checked", "expected": None,
                     "actual": None, "reason": MISSING} for accession in (ACCESSION, OTHER)
                ])
                self.assertEqual(verify.lines(rows), [f"not checked {ACCESSION} {MISSING}",
                                                       f"not checked {OTHER} {MISSING}",
                                                       "2 filings: 0 match, 0 mismatch, 2 not checked"])
                self.assertEqual(verify.exit_code(rows), 2)

    def test_local_reader_with_a2_gzip_matches(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            write_raw(folder, ACCESSION, DISK_PAGE)
            self.assert_checked(record(source()), verify.local_reader(folder), "match", PAGE, PAGE)

    def test_local_gzip_removes_only_the_last_tag_once(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            # Separate body tags make both scripts eligible. Adjacent scripts
            # expose a second pass because removing A3 makes A2 eligible.
            for separator in (b"</body>\n", b""):
                with self.subTest(separator=separator):
                    prefix = PREFIX + A2 + separator
                    served = prefix + A3 + ENDING
                    kept = prefix + ENDING
                    write_raw(folder, ACCESSION, served)
                    self.assert_checked(record(source(served, kept)), verify.local_reader(folder),
                                        "match", kept, kept)


class SecReaderCommandTests(unittest.TestCase):
    def test_rotated_tag_from_injected_sec_opener_matches(self):
        from filingqa import cli

        item = source()
        opener = Mock(return_value=io.BytesIO(LIVE_PAGE))
        reader_factory = partial(verify.sec_reader, open_url=opener)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "record.json"
            path.write_text(json.dumps(record(item)), encoding="utf-8")
            output = io.StringIO()
            with (patch.object(os, "environ", {"SEC_CONTACT": "tester@example.invalid"}),
                  patch.object(verify, "sec_reader", reader_factory), redirect_stdout(output)):
                code = cli.main(["verify-source", "--record", str(path)])
        opener.assert_called_once()
        self.assertEqual(opener.call_args.args[0].full_url, item["sec_url"])
        self.assertEqual((code, output.getvalue()), (0, f"match {ACCESSION} {digest(PAGE)}\n"
                                                     "1 filings: 1 match, 0 mismatch, 0 not checked\n"))


class OfflineCommandTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.archive = self.folder / "raw"
        self.archive.mkdir()
        # The guard must run in the child interpreter, before the real -m entry point.
        (self.folder / "sitecustomize.py").write_text(
            "import socket, sys\n"
            "def denied(*args, **kwargs):\n"
            "    print('offline verify attempted network access', file=sys.stderr)\n"
            "    raise AssertionError('offline verify attempted network access')\n"
            "socket.socket.__init__ = denied\n"
            "socket.getaddrinfo = denied\n", encoding="utf-8")

    def assert_command(self, value, code, stdout):
        path = self.folder / "record.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "filingqa", "verify-source", "--record", str(path),
             "--offline", str(self.archive)],
            cwd=Path(__file__).resolve().parents[3],
            env={"PYTHONPATH": str(self.folder), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (code, stdout, ""))

    def test_match_exits_zero(self):
        write_raw(self.archive, ACCESSION, LIVE_PAGE)
        self.assert_command(record(source()), 0, f"match {ACCESSION} {digest(PAGE)}\n"
                            "1 filings: 1 match, 0 mismatch, 0 not checked\n")

    def test_no_cited_filings_exits_two(self):
        """DELIBERATE PIN. An empty source list has its own exit-2 summary."""
        self.assert_command(record(), 2, "0 filings: 0 match, 0 mismatch, 0 not checked\n")

    def test_mismatch_wins_over_uncheckable(self):
        write_raw(self.archive, ACCESSION, LIVE_PAGE.replace(b"42", b"43"))
        actual = digest(PAGE.replace(b"42", b"43"))
        self.assert_command(record(source(), legacy_source(OTHER)), 1,
                            f"mismatch {ACCESSION} expected {digest(PAGE)} got {actual}\n"
                            f"not checked {OTHER} {MISSING}\n"
                            "2 filings: 0 match, 1 mismatch, 1 not checked\n")

    def test_old_record_exits_two(self):
        # Present both a served-hash match and a served-hash mismatch on disk.
        write_raw(self.archive, ACCESSION, DISK_PAGE)
        write_raw(self.archive, OTHER, LIVE_PAGE)
        self.assert_command(record(legacy_source(), legacy_source(OTHER)), 2,
                            f"not checked {ACCESSION} {MISSING}\nnot checked {OTHER} {MISSING}\n"
                            "2 filings: 0 match, 0 mismatch, 2 not checked\n")
