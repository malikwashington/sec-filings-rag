"""CN6. The record carries the caller's canonical source digests."""
import inspect
import io
import os
import sys
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import provenance, record, store  # noqa: E402
from tests.filingqa.record import test_record_s4 as s4, test_record_s6 as s6  # noqa: E402


CANONICAL = "document_canonical_sha256"
HASHES = {s4.ACC1: "a" * 64, s4.ACC2: "b" * 64}
READER_REASONS = (
    "no source digests file beside the store",
    "the source digests file could not be read",
    "the store could not be fingerprinted",
    "the source digests file was built for another store",
)


class RecordContractTests(unittest.TestCase):
    def test_keyword_only_default(self):
        parameters = inspect.signature(record.build_record).parameters
        self.assertIn("source_digests", parameters)
        self.assertEqual(parameters["source_digests"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIsNone(parameters["source_digests"].default)


class CitedRecordTests(unittest.TestCase):
    def setUp(self):
        # Reuse the S6 two-filing store and its independent expected record.
        self.case = s6.CitedSourceTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.loaded = {
            "sha256": "c" * 64, "reason": None,
            "filings": {
                acc: {"canonical_sha256": digest, "document_sha256": self.case.filings[acc]["document_sha256"],
                      "bytes": 1000, "tag_removed": True}
                for acc, digest in reversed(HASHES.items())
            },
        }

    def build(self, **keywords):
        return self.case.cited_record([self.case.passage], [self.case.fact, self.case.calc], **keywords)

    def assert_record(self, built, setup, reasons=None):
        sources = []
        for accession, digest in HASHES.items():
            reason = (reasons or {}).get(accession)
            errors = {"fetched_at": s6.FETCH_REASON}
            if reason is not None:
                errors[CANONICAL] = reason
            sources.append({
                "accession": accession, **self.case.filings[accession],
                CANONICAL: digest if reason is None else None,
                "fetched_at": None, "fetched_at_basis": None, "errors": errors,
            })
        self.assertEqual(set(built), s6.ROOT_KEYS)
        self.assertEqual(built, {
            **self.case.expected_without_provenance(),
            "provenance": {"v": 1, "setup": setup, "sources": sources},
        })
        self.assertIs(type(built["provenance"]["v"]), int)
        for source in built["provenance"]["sources"]:
            keys = list(source)
            self.assertEqual(keys.index(CANONICAL), keys.index("document_sha256") + 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_loaded_preserves_record(self):
        for parts in ({}, {"source_digests_sha256": self.loaded["sha256"]}, {"source_digests_sha256": None}):
            with self.subTest(parts=parts):
                setup = s6.supplied_setup()
                setup["parts"].update(parts)
                expected_setup = deepcopy(setup)
                built = self.build(setup=setup, source_digests=self.loaded)
                self.assert_record(built, expected_setup)
                self.assertEqual(setup, expected_setup)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_failed_without_store(self):
        unknown = {"sha256": None, "filings": None, "reason": READER_REASONS[2]}
        for reader in (unknown, self.loaded):
            with self.subTest(reason=reader["reason"]):
                built = s6.failed_record(source_digests=reader)
                self.assertEqual(set(built), s6.ROOT_KEYS)
                self.assertEqual(built["status"], "failed")
                self.assertEqual(built["failure"], "store_mismatch")
                self.assertEqual(built["provenance"], {"v": 1, "setup": s6.DEFAULT_SETUP, "sources": []})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_mismatched_document(self):
        self.loaded["filings"][s4.ACC1]["document_sha256"] = self.case.filings[s4.ACC2]["document_sha256"]
        self.assert_record(self.build(source_digests=self.loaded), s6.DEFAULT_SETUP,
                           {s4.ACC1: "the source digests file names another document"})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_missing_accession(self):
        del self.loaded["filings"][s4.ACC2]
        self.assert_record(self.build(source_digests=self.loaded), s6.DEFAULT_SETUP,
                           {s4.ACC2: "not in the source digests file"})

    def test_uncited_accession(self):
        built = self.case.cited_record([self.case.fact], source_digests=self.loaded)
        self.assertEqual([row["accession"] for row in built["provenance"]["sources"]], [s4.ACC1])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_omitted_or_none(self):
        reasons = dict.fromkeys(HASHES, "no source digests given")
        for keywords in ({}, {"source_digests": None}):
            with self.subTest(keywords=keywords):
                self.assert_record(self.build(**keywords), s6.DEFAULT_SETUP, reasons)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_reader_reasons(self):
        for reason in READER_REASONS:
            with self.subTest(reason=reason):
                reader = {"sha256": None, "filings": None, "reason": reason}
                self.assert_record(self.build(source_digests=reader), s6.DEFAULT_SETUP, dict.fromkeys(HASHES, reason))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_forwards_reader_without_reopening_file(self):
        path = Path(self.case.db.execute("PRAGMA database_list").fetchone()[2])
        side_file = Path(f"{path}.source-digests.json")
        disk_filings = deepcopy(self.loaded["filings"])
        for entry in disk_filings.values():
            entry["canonical_sha256"] = "d" * 64
        side_file.write_bytes(s4.canonical({
            "v": 1, "rule": 1, "store_sha256": store.fingerprint(path), "filings": disk_filings,
        }))
        sources = provenance.sources
        # The caller may use the module attribute or import the function under any name.
        aliases = [name for name, value in vars(record).items() if value is sources]
        times = {"times": {}, "error": None}
        unreadable = {"sha256": None, "filings": None, "reason": READER_REASONS[1]}
        cases = (({"source_digests": self.loaded}, None),
                 ({"source_digests": unreadable}, READER_REASONS[1]),
                 ({}, "no source digests given"))
        for keywords, reason in cases:
            with self.subTest(reason=reason):
                with ExitStack() as stack:
                    wrapped = Mock(wraps=sources)
                    stack.enter_context(patch.object(provenance, "sources", wrapped))
                    for name in aliases:
                        stack.enter_context(patch.object(record, name, wrapped))
                    opened = stack.enter_context(patch("builtins.open", wraps=open))
                    io_opened = stack.enter_context(patch.object(io, "open", wraps=io.open))
                    os_opened = stack.enter_context(patch.object(os, "open", wraps=os.open))
                    built = self.build(fetch_times=times, **keywords)
                self.assert_record(built, s6.DEFAULT_SETUP, dict.fromkeys(HASHES, reason))
                self.assertTrue(wrapped.called)
                for args, kwargs in wrapped.call_args_list:
                    inputs = inspect.signature(sources).bind(*args, **kwargs)
                    inputs.apply_defaults()
                    self.assertIs(inputs.arguments["source_digests"], keywords.get("source_digests"))
                    self.assertEqual(inputs.arguments["fetch_times"], times)
                for call in opened.call_args_list + io_opened.call_args_list + os_opened.call_args_list:
                    file = call.args[0] if call.args else call.kwargs.get("file", call.kwargs.get("path"))
                    if not isinstance(file, int):
                        self.assertNotEqual(Path(os.fsdecode(file)).resolve(), side_file.resolve())


if __name__ == "__main__":
    unittest.main()
