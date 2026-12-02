"""CN1 and CN2, the S6b byte rule and the source digest side file."""

import hashlib
import inspect
import itertools
import json
import subprocess
import sys
import unittest
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from filingqa.store import fingerprint
from tests.support.s1b import build_store, filing


# The two observed tags from design A2 and A3.
DISK_TAG = (b'<script type="text/javascript"  src="/BD89aLWcBtkEBCtVU1HN0koA/'
            b'w3EDchJVm0rfck9k5Q/WHQ5MQ/NGUpFQN/6cxs"></script>')
LIVE_TAG = (b'<script type="text/javascript"  src="/pX5e6GFhZ/GvPF9r/yp1TG/'
            b'mqt662E/Vup9zLLpXrXbz2V9VY/RAJUAVAj/Gx5/Fd1AGVSI"></script>')
BODY = b"</body>"
ACC = "0000950170-24-087843"
OTHER = "0000950170-24-087844"
UNREADABLE = "the source digests file could not be read"
ABSENT = "no source digests file beside the store"
ANOTHER_STORE = "the source digests file was built for another store"


def tag(address):
    return b'<script type="text/javascript"  src="/' + address + b'"></script>'


class InterfaceTests(unittest.TestCase):
    def test_public_signatures(self):
        module = import_module("filingqa.source_digest")
        for func, names in ((module.canonical, ["data"]),
                            (module.read_digests, ["store_path", "store_sha256"])):
            with self.subTest(function=func.__name__):
                params = inspect.signature(func).parameters
                self.assertEqual(list(params), names)
                for param in params.values():
                    self.assertEqual(param.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                    self.assertIs(param.default, inspect.Parameter.empty)


class CanonicalTests(unittest.TestCase):
    def setUp(self):
        self.canonical = import_module("filingqa.source_digest").canonical

    def assert_canonical(self, data, expected, removed):
        result = self.canonical(data=data)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)
        self.assertIsInstance(result[0], bytes)
        self.assertEqual(result[0], expected)
        self.assertIs(result[1], removed)

    def test_real_tags(self):
        before = b"<html>\n<body>Filing text.\n "
        after = b"</body>\n</html>\n"
        for observed in (DISK_TAG, LIVE_TAG):
            with self.subTest(tag=observed):
                self.assert_canonical(before + observed + after, before + after, True)

    def test_body_case(self):
        for letters in itertools.product("bB", "oO", "dD", "yY"):
            closing = ("</" + "".join(letters) + ">").encode("ascii")
            with self.subTest(closing=closing):
                self.assert_canonical(DISK_TAG + closing, closing, True)

    def test_whitespace(self):
        for gap in (b" ", b"\t", b"\n", b"\r", b"\f", b" \r\n\t\f  "):
            with self.subTest(gap=gap):
                self.assert_canonical(LIVE_TAG + gap + BODY, gap + BODY, True)

    def test_last_match_only(self):
        first = DISK_TAG + b"\t</Body>\n"
        # A later script without its body lookahead is not the last match.
        tail = b"\n</BODY>\n" + LIVE_TAG
        self.assert_canonical(first + LIVE_TAG + tail, first + tail, True)

    def test_repeated_identical_tag(self):
        first = b"first" + DISK_TAG + BODY + b"second"
        self.assert_canonical(first + DISK_TAG + BODY, first + BODY, True)

    def test_match_before_a_later_unrelated_body(self):
        tail = BODY + b"x" * (64 * 1024) + b"<p>exhibit</p></BODY>"
        self.assert_canonical(DISK_TAG + tail, tail, True)

    def test_requires_adjacent_body(self):
        for tail in (b"", b"</html>", b"text</body>", b"\v</body>", b"</body >"):
            with self.subTest(tail=tail):
                self.assert_canonical(DISK_TAG + tail, DISK_TAG + tail, False)

    def test_script_literal(self):
        for old, new in ((b"<script", b"<Script"), (b"type=", b"TYPE="),
                         (b"javascript", b"JavaScript"), (b"  src", b" src"),
                         (b"src=", b"SRC="), (b'="/', b'="'), (b"</script>", b"</SCRIPT>"),
                         (b"></script>", b">alert(1)</script>")):
            data = DISK_TAG.replace(old, new) + BODY
            with self.subTest(change=new):
                self.assert_canonical(data, data, False)

    def test_address_boundaries(self):
        for address in (b"Z", b"Az09/_-", b"a" * 512):
            with self.subTest(address=address):
                self.assert_canonical(tag(address) + BODY, BODY, True)
        for address in (b"", b"a" * 513, b"a.b", b"a?b", b'a"b', b"a[b", b"a\xffb"):
            data = tag(address) + BODY
            with self.subTest(address=address):
                self.assert_canonical(data, data, False)

    def test_plain_text_and_xml(self):
        for data in (b"Unmodified filing text.\r\n", b'<?xml version="1.0"?><filing/>\n'):
            with self.subTest(data=data):
                self.assert_canonical(data, data, False)

    def test_non_utf8(self):
        prefix, suffix = b"\xff\x80\x00\n ", b"\t</BoDy>\xfe\xc0"
        self.assert_canonical(prefix + DISK_TAG + suffix, prefix + suffix, True)


class ReadDigestsTests(unittest.TestCase):
    def setUp(self):
        self.read = import_module("filingqa.source_digest").read_digests
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.store = build_store(folder / "filings.v2.sqlite", [
            filing(acc, "MSFT", "10-K", "2024-07-30", []) for acc in (ACC, OTHER)
        ])
        self.digest = fingerprint(self.store)
        self.side = Path(f"{self.store}.source-digests.json")
        self.filings = {
            # The store helper uses all-zero page hashes. Part D checks the served
            # hash later, so the reader must return this side-file value verbatim.
            ACC: {"canonical_sha256": "abcdef09" * 8, "bytes": 6860911,
                  "tag_removed": True, "document_sha256": "1234abcd" * 8},
            OTHER: {"canonical_sha256": "0" * 64, "bytes": 0,
                    "tag_removed": False, "document_sha256": "0" * 64},
        }
        self.payload = {"v": 1, "rule": 1, "store_sha256": self.digest, "filings": self.filings}

    def write_payload(self):
        # Deliberately keep CRLF and indentation to distinguish file and reserialized hashes.
        raw = (json.dumps(self.payload, indent=2) + "\n").replace("\n", "\r\n").encode("ascii")
        self.side.write_bytes(raw)
        return raw

    def assert_refused(self, reason):
        self.assertEqual(self.read(self.store, self.digest),
                         {"sha256": None, "filings": None, "reason": reason})

    def test_loaded(self):
        raw = self.write_payload()
        for path in (str(self.store), self.store):
            with self.subTest(path_type=type(path).__name__):
                result = self.read(store_path=path, store_sha256=self.digest)
                self.assertEqual(result, {"sha256": hashlib.sha256(raw).hexdigest(),
                                          "filings": self.filings, "reason": None})
                for acc, expected in self.filings.items():
                    self.assertIs(result["filings"][acc]["tag_removed"], expected["tag_removed"])
                    self.assertIs(type(result["filings"][acc]["bytes"]), int)

    def test_absent(self):
        self.assert_refused(ABSENT)

    def test_partial_filings(self):
        del self.filings[OTHER]
        raw = self.write_payload()
        self.assertEqual(self.read(self.store, self.digest), {
            "sha256": hashlib.sha256(raw).hexdigest(), "filings": self.filings, "reason": None,
        })

    def test_extra_keys(self):
        self.payload["comment"] = "side file"
        self.filings[OTHER]["note"] = "entry"
        raw = self.write_payload()
        self.assertEqual(self.read(self.store, self.digest), {
            "sha256": hashlib.sha256(raw).hexdigest(), "filings": self.filings, "reason": None,
        })

    def test_not_json(self):
        for name, raw in (("truncated", b'{"v": '), ("invalid encoding", b"\xff"),
                          ("deep array", b"[" * 100_000 + b"]" * 100_000)):
            with self.subTest(name=name):
                self.side.write_bytes(raw)
                self.assert_refused(UNREADABLE)

    def test_non_object_root(self):
        for raw in (b"[]", b"null", b"1"):
            with self.subTest(raw=raw):
                self.side.write_bytes(raw)
                self.assert_refused(UNREADABLE)

    def test_versions(self):
        for field in ("v", "rule"):
            for value in (2, True, 1.0, "1"):
                with self.subTest(field=field, value=value):
                    self.payload[field] = value
                    self.write_payload()
                    self.assert_refused(UNREADABLE)
            with self.subTest(missing=field):
                del self.payload[field]
                self.write_payload()
                self.assert_refused(UNREADABLE)
            self.payload[field] = 1

    def test_malformed_store_fingerprint(self):
        for value in (None, 1, {}, "g" * 64, "a" * 63):
            with self.subTest(value=value):
                self.payload["store_sha256"] = value
                self.write_payload()
                self.assert_refused(UNREADABLE)
        del self.payload["store_sha256"]
        self.write_payload()
        self.assert_refused(UNREADABLE)

    def test_filings_must_be_an_object(self):
        for value in ([], "filings", None):
            with self.subTest(value=value):
                self.payload["filings"] = value
                self.write_payload()
                self.assert_refused(UNREADABLE)
        del self.payload["filings"]
        self.write_payload()
        self.assert_refused(UNREADABLE)

    def test_malformed_entry(self):
        # Corrupt only the second entry. No digest or partial filings may escape.
        entry = self.filings[OTHER]
        invalid = {
            "canonical_sha256": ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n", None),
            "document_sha256": ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n", None),
            "bytes": (-1, 3.0, 0.5, True, False, "0", None),
            "tag_removed": (1, 0, "true", None),
        }
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.filings[OTHER] = {**entry, field: value}
                    self.write_payload()
                    self.assert_refused(UNREADABLE)
            with self.subTest(missing=field):
                self.filings[OTHER] = {key: val for key, val in entry.items() if key != field}
                self.write_payload()
                self.assert_refused(UNREADABLE)
        self.filings[OTHER] = []
        self.write_payload()
        self.assert_refused(UNREADABLE)

    def test_malformed_first_entry(self):
        self.filings[ACC]["canonical_sha256"] = "short"
        self.write_payload()
        self.assert_refused(UNREADABLE)

    def test_unknown_store_fingerprint(self):
        self.write_payload()
        self.assertEqual(self.read(self.store, None), {
            "sha256": None, "filings": None, "reason": "the store could not be fingerprinted",
        })

    def test_another_store(self):
        self.payload["store_sha256"] = hashlib.sha256(b"a different store").hexdigest()
        self.write_payload()
        self.assert_refused(ANOTHER_STORE)

    def test_compares_with_supplied_fingerprint(self):
        supplied = hashlib.sha256(b"store at fingerprint time").hexdigest()
        self.write_payload()
        self.assertEqual(self.read(self.store, supplied),
                         {"sha256": None, "filings": None, "reason": ANOTHER_STORE})
        self.payload["store_sha256"] = supplied
        raw = self.write_payload()
        self.assertEqual(self.read(self.store, supplied), {
            "sha256": hashlib.sha256(raw).hexdigest(), "filings": self.filings, "reason": None,
        })

    def test_overlapping_refusals(self):
        # Follow the order of the refusal rows in part C.
        self.assertEqual(self.read(self.store, None),
                         {"sha256": None, "filings": None, "reason": ABSENT})
        self.side.mkdir()
        self.assertEqual(self.read(self.store, None),
                         {"sha256": None, "filings": None, "reason": UNREADABLE})
        self.side.rmdir()
        self.side.write_bytes(b"{")
        self.assertEqual(self.read(self.store, None),
                         {"sha256": None, "filings": None, "reason": UNREADABLE})
        self.payload.update(v=2, store_sha256=hashlib.sha256(b"another store").hexdigest())
        self.write_payload()
        self.assert_refused(UNREADABLE)

    def test_directory(self):
        self.side.mkdir()
        self.assert_refused(UNREADABLE)

    def test_permission_denied(self):
        self.write_payload()
        # The hook raises a real open error even when run as root. Confine it to the child.
        child = """
import json, os, sys
from filingqa.source_digest import read_digests

store, digest, side = sys.argv[1:]
def deny_side_read(event, args):
    if event == "open" and not isinstance(args[0], int) and os.path.realpath(os.fsdecode(args[0])) == side:
        raise PermissionError("unreadable test fixture")
sys.addaudithook(deny_side_read)
print(json.dumps(read_digests(store, digest)))
"""
        run = subprocess.run([sys.executable, "-B", "-c", child, str(self.store),
                              self.digest, str(self.side.resolve())],
                             cwd=Path(__file__).resolve().parents[3], capture_output=True,
                             text=True, check=True)
        self.assertEqual(json.loads(run.stdout), {"sha256": None, "filings": None,
                                                 "reason": UNREADABLE})
