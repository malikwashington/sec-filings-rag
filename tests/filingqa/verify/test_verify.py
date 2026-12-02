"""S6 C6 and VS1–VS4. All documents, transports and clocks are local fixtures."""
import gzip
import hashlib
import inspect
import io
import socket
import time
import unittest
import urllib.request
from email.message import Message
from importlib import import_module
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.response import addinfourl

ARCHIVE = "https://www.sec.gov/Archives/edgar/data/"
ACC = "0000950170-24-012345"
OTHER = "0000950170-23-000012"
URL = ARCHIVE + "2488/000095017024012345/annual.htm"
OTHER_URL = ARCHIVE + "7890/000095017023000012/quarter.htm"
CONTACT = "reader@example.invalid"
PAGE = b"<html>\xff\x00\r\n</html>"
DIGEST = hashlib.sha256(PAGE).hexdigest()
OLD = hashlib.sha256(b"earlier filing bytes").hexdigest()
NO_FETCH_TIME = "fetch time was not recorded when this corpus was fetched"


def source(accession=ACC, url=URL, digest=DIGEST):
    return {"accession": accession, "sec_url": url, "document_sha256": digest,
            "document_canonical_sha256": digest,
            "extraction_sha256": "a" * 64, "fetched_at": None, "fetched_at_basis": None,
            "errors": {"fetched_at": NO_FETCH_TIME}}


def record(*sources):
    # An older server can leave the setup incomplete on an otherwise checkable record.
    parts = {"ask_mode": "script", "instructions_version": "s1-1", "instructions_sha256": "1" * 64,
             "reply_schema_sha256": "2" * 64, "model": "stand-in", "provider_extra": None,
             "max_tool_calls": 8, "max_result_chars": 24000, "scope_in_input": False,
             "retrieve": None, "store_sha256": "3" * 64, "code_sha256": "4" * 64}
    server_parts = ("server_code_sha256", "metrics_sha256", "search", "embedder", "index_sha256")
    parts.update(dict.fromkeys(server_parts))
    setup = {"fingerprint": None, "parts": parts,
             "errors": dict.fromkeys(server_parts, "a tool call carried no server setup")}
    return {"provenance": {"v": 1, "setup": setup, "sources": list(sources)}}


def target(accession=ACC, url=URL, expected=DIGEST, reason=None):
    return {"accession": accession, "sec_url": url, "expected": expected, "reason": reason}


def result(accession, status, expected, actual, reason=None):
    return {"accession": accession, "status": status, "expected": expected,
            "actual": actual, "reason": reason}


class VerifyTestCase(unittest.TestCase):
    def setUp(self):
        # Import per test so discovery still reports every contract before verify.py exists.
        self.api = import_module("filingqa.verify")


class TargetsTests(VerifyTestCase):
    def test_order_shape_and_document_digest(self):
        sources = [source(), source(OTHER, OTHER_URL, None)]
        self.assertEqual(self.api.targets(record=record(*sources)), [
            target(), target(OTHER, OTHER_URL, None, "no canonical digest recorded"),
        ])

    def test_archive_prefix(self):
        """DELIBERATE PIN. Both digest fields give the same expected value for each address."""
        cases = [
            (URL, None),
            (ARCHIVE, None),
            (URL.replace("https://", "http://"), "not an SEC archive address"),
            (URL.replace("www.sec.gov", "example.invalid"), "not an SEC archive address"),
            ("https://www.sec.gov/index.htm", "not an SEC archive address"),
            (URL.replace("/data/", "/database/"), "not an SEC archive address"),
            ("https://example.invalid/?next=" + URL, "not an SEC archive address"),
            (" " + URL, "not an SEC archive address"),
            (URL.replace("/Archives/", "/archives/"), "not an SEC archive address"),
            (None, "not an SEC archive address"),
        ]
        for url, reason in cases:
            with self.subTest(url=url):
                self.assertEqual(self.api.targets(record(source(url=url))), [target(url=url, reason=reason)])

    def test_no_provenance(self):
        for value in ({}, {"provenance": None}, None, [], "record", 42, False):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    self.api.targets(value)
                self.assertEqual(str(error.exception), "the record has no provenance")


class LocalReaderTests(VerifyTestCase):
    def test_same_reader_resolves_each_filings_path(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            first = root / "2488" / ACC / "annual.htm"
            second = root / "7890" / OTHER / "quarter.htm"
            for path, body in ((first, PAGE), (second, b"quarterly filing")):
                path.parent.mkdir(parents=True)
                path.write_bytes(body)
            read = self.api.local_reader(root)
            self.assertEqual(read(target()), PAGE)
            self.assertEqual(read(target(OTHER, OTHER_URL)), b"quarterly filing")

    def test_plain_then_gzip_at_archive_path(self):
        # The filing CIK is 2488, distinct from the submitter number in the accession.
        with TemporaryDirectory() as folder:
            directory = Path(folder) / "2488" / ACC
            directory.mkdir(parents=True)
            plain = directory / "annual.htm"
            compressed = directory / "annual.htm.gz"
            compressed.write_bytes(gzip.compress(b"other bytes\x00\xff"))
            plain.write_bytes(PAGE)
            read = self.api.local_reader(folder=Path(folder))
            body = read(target())
            self.assertIsInstance(body, bytes)
            self.assertEqual(body, PAGE)
            plain.unlink()
            body = read(target())
            self.assertIsInstance(body, bytes)
            self.assertEqual(body, b"other bytes\x00\xff")

    def test_no_local_copy(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for cik, accession, filename in [
                ("950170", ACC, "annual.htm"), ("2488", ACC.replace("-", ""), "annual.htm"),
                ("2488", ACC, "other.htm.gz"),
            ]:
                decoy = root / cik / accession / filename
                decoy.parent.mkdir(parents=True, exist_ok=True)
                decoy.write_bytes(gzip.compress(PAGE) if filename.endswith(".gz") else PAGE)
            read = self.api.local_reader(root)
            with self.assertRaises(LookupError) as error:
                read(target())
            self.assertEqual(str(error.exception), "no local copy")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        if seconds < 0:
            raise ValueError("negative delay")
        self.now += seconds


class SecReaderTests(VerifyTestCase):
    def setUp(self):
        for owner, name in ((socket, "getaddrinfo"), (socket.socket, "connect")):
            self.enterContext(patch.object(owner, name, side_effect=AssertionError("unexpected network access")))
        super().setUp()

    def test_defaults(self):
        params = inspect.signature(self.api.sec_reader).parameters
        for name, value in (("open_url", urllib.request.urlopen), ("clock", time.monotonic),
                            ("sleep", time.sleep), ("per_second", 4), ("timeout", 60)):
            with self.subTest(name=name):
                self.assertEqual(params[name].default, value)

    def test_get_headers_timeout_and_body_per_read(self):
        clock = FakeClock()
        calls = []
        bodies = [PAGE * 8192 + b"\x01", b"\x02", b"new body for the first URL"]

        def open_url(request, timeout):
            headers = {name.lower(): value for name, value in request.header_items()}
            calls.append((request.get_method(), request.full_url, headers.get("user-agent"),
                          headers.get("accept-encoding"), timeout))
            return io.BytesIO(bodies[len(calls) - 1])

        read = self.api.sec_reader(contact=CONTACT, open_url=open_url, clock=clock, sleep=clock.sleep)
        urls = [URL, OTHER_URL, URL]
        for url, body in zip(urls, bodies):
            accession = OTHER if url == OTHER_URL else ACC
            actual = read(target(accession, url))
            self.assertIsInstance(actual, bytes)
            self.assertEqual(actual, body)
        self.assertEqual(calls, [("GET", url, f"filingqa-verify {CONTACT}", "identity", 60) for url in urls])

    def test_off_archive_redirect_stops_before_second_get(self):
        outside = "https://example.invalid/other.htm"
        calls = []

        def https_open(handler, request):
            calls.append((request.get_method(), request.full_url))
            headers = Message()
            if request.full_url == URL:
                headers["Location"] = outside
                response = addinfourl(io.BytesIO(b""), headers, URL, 302)
                response.msg = "Found"
            else:
                response = addinfourl(io.BytesIO(PAGE), headers, request.full_url, 200)
                response.msg = "OK"
            return response

        # Keep urllib's redirect machinery. Replace only the HTTPS exchange below it.
        clock = FakeClock()
        with patch.object(urllib.request.HTTPSHandler, "https_open", https_open):
            read = self.api.sec_reader(CONTACT, clock=clock, sleep=clock.sleep)
            with self.assertRaises(LookupError) as caught:
                read(target())
        self.assertEqual(calls, [("GET", URL)])
        reason = str(caught.exception)
        self.assertTrue(reason.strip())
        self.assertEqual(reason.splitlines(), [reason])

    def test_empty_contact_before_any_request(self):
        clock = FakeClock()
        open_url = Mock()
        with self.assertRaises(ValueError):
            self.api.sec_reader("", open_url=open_url, clock=clock, sleep=clock.sleep)
        open_url.assert_not_called()

    def test_request_start_spacing(self):
        for options, interval, timeout in [({}, 0.25, 60), ({"per_second": 2, "timeout": 7}, 0.5, 7)]:
            with self.subTest(options=options):
                clock = FakeClock()
                starts = []
                timeouts = []

                def open_url(request, timeout):
                    starts.append(clock())
                    timeouts.append(timeout)
                    return io.BytesIO(PAGE)

                read = self.api.sec_reader(CONTACT, open_url=open_url, clock=clock, sleep=clock.sleep, **options)
                for _ in range(6):
                    read(target())
                self.assertEqual(timeouts, [timeout] * 6)
                for previous, following in zip(starts, starts[1:]):
                    self.assertGreaterEqual(following - previous, interval)

    def test_open_and_body_failures_are_one_line_without_retry(self):
        for stage in ("open", "body"):
            with self.subTest(stage=stage):
                clock = FakeClock()
                failure = RuntimeError("document unavailable\r\nsecond line")

                class BrokenBody(io.BytesIO):
                    def read(self, *args):
                        raise failure

                open_url = Mock(side_effect=failure) if stage == "open" else Mock(return_value=BrokenBody())
                read = self.api.sec_reader(CONTACT, open_url=open_url, clock=clock, sleep=clock.sleep)
                with self.assertRaises(LookupError) as caught:
                    read(target())
                reason = str(caught.exception)
                self.assertTrue(reason.strip())
                self.assertEqual(reason.splitlines(), [reason])
                open_url.assert_called_once()

    def test_failed_get_counts_toward_rate(self):
        clock = FakeClock()
        starts = []

        def open_url(request, timeout):
            starts.append(clock())
            if len(starts) == 1:
                raise OSError("unavailable")
            return io.BytesIO(PAGE)

        read = self.api.sec_reader(CONTACT, open_url=open_url, clock=clock, sleep=clock.sleep)
        with self.assertRaises(LookupError):
            read(target())
        self.assertEqual(read(target(OTHER, OTHER_URL)), PAGE)
        self.assertEqual(len(starts), 2)
        self.assertGreaterEqual(starts[1] - starts[0], 0.25)


class VerificationTests(VerifyTestCase):
    def test_results_read_only_checkable_targets_in_order(self):
        missing = "0000950170-23-000013"
        denied = "0000950170-23-000014"
        changed = "0000950170-23-000015"
        changed_url = ARCHIVE + "2488/000095017023000015/changed.htm"
        outside = "https://www.sec.gov/index.htm"
        sources = [source(), source(missing, URL, None), source(OTHER, OTHER_URL, OLD),
                   source(denied, outside), source(changed, changed_url, DIGEST)]
        calls = []
        changed_body = b"changed quarterly filing"
        changed_digest = hashlib.sha256(changed_body).hexdigest()
        read_error = "SEC returned HTTP 503"

        def read(target):
            calls.append(target.copy())
            if target["accession"] == OTHER:
                raise LookupError(read_error)
            if target["accession"] == changed:
                return changed_body
            return PAGE

        rows = self.api.verify(record=record(*sources), read=read)
        self.assertEqual(calls, [target(), target(OTHER, OTHER_URL, OLD), target(changed, changed_url, DIGEST)])
        self.assertIsInstance(rows, list)
        self.assertEqual(rows, [
            result(ACC, "match", DIGEST, DIGEST),
            result(missing, "not checked", None, None, "no canonical digest recorded"),
            result(OTHER, "not checked", OLD, None, read_error),
            result(denied, "not checked", DIGEST, None, "not an SEC archive address"),
            result(changed, "mismatch", DIGEST, changed_digest),
        ])

    def test_compares_the_entire_recorded_digest(self):
        """DELIBERATE PIN. Both fields carry the same deliberately incorrect digest."""
        last_digit = "1" if DIGEST[-1] == "0" else "0"
        for expected in (DIGEST[:-1] + last_digit, DIGEST + "0"):
            with self.subTest(expected=expected):
                self.assertEqual(self.api.verify(record(source(digest=expected)), lambda _: PAGE),
                                 [result(ACC, "mismatch", expected, DIGEST)])

    def test_missing_provenance_aborts_before_read(self):
        for value in ({}, {"provenance": None}, []):
            with self.subTest(record=value):
                read = Mock()
                with self.assertRaises(ValueError) as caught:
                    self.api.verify(value, read)
                self.assertEqual(str(caught.exception), "the record has no provenance")
                read.assert_not_called()

    def test_no_sources(self):
        read = Mock()
        self.assertEqual(self.api.targets(record()), [])
        self.assertEqual(self.api.verify(record(), read), [])
        read.assert_not_called()

    def test_lines_and_summary(self):
        rows = [result(OTHER, "mismatch", OLD, DIGEST),
                result(ACC, "not checked", OLD, None, "no local copy"),
                result("0000950170-23-000015", "match", DIGEST, DIGEST)]
        self.assertEqual(self.api.lines(results=rows), [
            f"mismatch {OTHER} expected {OLD} got {DIGEST}",
            f"not checked {ACC} no local copy",
            f"match 0000950170-23-000015 {DIGEST}",
            "3 filings: 1 match, 1 mismatch, 1 not checked",
        ])
        self.assertEqual(self.api.lines(rows[:2])[-1], "2 filings: 0 match, 1 mismatch, 1 not checked")
        two_changed = [rows[0], result(ACC, "mismatch", DIGEST, OLD)]
        self.assertEqual(self.api.lines(two_changed)[-1], "2 filings: 0 match, 2 mismatch, 0 not checked")
        self.assertEqual(self.api.lines([]), ["0 filings: 0 match, 0 mismatch, 0 not checked"])

    def test_exit_code_all_status_combinations(self):
        matched = result(ACC, "match", DIGEST, DIGEST)
        changed = result(OTHER, "mismatch", OLD, DIGEST)
        skipped = result("0000950170-23-000015", "not checked", OLD, None, "no local copy")
        for members, code in [
            ([], 2), ([matched], 0), ([changed], 1), ([skipped], 2),
            ([matched, changed], 1), ([matched, skipped], 2), ([changed, skipped], 1),
            ([matched, changed, skipped], 1),
        ]:
            for order in permutations(members):
                with self.subTest(statuses=[row["status"] for row in order]):
                    self.assertEqual(self.api.exit_code(results=list(order)), code)
