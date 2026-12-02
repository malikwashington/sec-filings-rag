"""Build the file, cite both filings through the store, then verify the saved record."""
import gzip
import io
import json
import os
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from filingqa import check, cli, provenance, record, search, store
from filingqa.tools import Scope
from tests.seams.source_digest.test_back import offline
from tests.seams.source_digest.test_front import (
    A2, A3, SERVED, STRIPPED, build, no_network, raw_file, sha, tiny_store,
)
from tests.support.s1b import A_K1, B_K1


class SourceDigestSeamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path, catalog = tiny_store(self.root)
        self.fingerprint = store.fingerprint(self.path)
        code, _, stderr = build(self.path, catalog, self.root)
        self.assertEqual(code, 0, stderr)
        self.side = Path(f"{self.path}.source-digests.json")
        self.raw = self.root / "data/raw/filings"

    def make_record(self, refusal=None):
        from filingqa.source_digest import read_digests

        digests = read_digests(self.path, self.fingerprint)
        if refusal is None:
            side_bytes = self.side.read_bytes()
            self.assertEqual(digests, {"sha256": sha(side_bytes), "reason": None,
                                       "filings": json.loads(side_bytes)["filings"]})
        else:
            self.assertEqual(digests, {"sha256": None, "filings": None, "reason": refusal})
        with closing(store.open_store(self.path)) as db:
            evidence = {}
            for word, ticker in (("costs", "BBB"), ("sales", "AAA")):
                item, = search.search_text(db, word, [ticker], ["10-K"], k=1)
                evidence[item["handle"]] = item
            reply = {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"ref": handle}]} for handle in evidence
            ]}], "not_found": []}
            answer = record.build_record(
                question="What changed?", question_id="both", scope=Scope(("AAA", "BBB"), ("10-K",)),
                provider_request={"store_sha256": self.fingerprint}, provider_response=None, status="ok",
                failure=None, entries=[], evidence=evidence, checked=check.check(reply, evidence), db=db,
                now=datetime(2026, 12, 1, tzinfo=UTC), source_digests=digests,
            )
            sources = provenance.sources(db, answer["sections"], None, source_digests=digests)
        saved = record.write_record(answer, self.root / "records")
        self.assertEqual(json.loads(saved.read_bytes())["provenance"]["sources"], sources)
        self.assertEqual([s["accession"] for s in sources], [A_K1, B_K1])
        return saved, sources

    def test_rotating_tag_matches_but_one_changed_filer_byte_mismatches(self):
        saved, sources = self.make_record()
        for source in sources:
            acc = source["accession"]
            self.assertEqual(source["document_sha256"], sha(SERVED[acc]))
            self.assertEqual(source["document_canonical_sha256"], sha(STRIPPED[acc]))
            self.assertNotIn("document_canonical_sha256", source["errors"])
        first = f"match {A_K1} {sha(STRIPPED[A_K1])}"
        second = f"match {B_K1} {sha(STRIPPED[B_K1])}"
        matches = (0, [first, second, "2 filings: 2 match, 0 mismatch, 0 not checked"])
        self.assertEqual(offline(saved, self.raw), matches)

        page = raw_file(self.root, A_K1)
        rotated = SERVED[A_K1].replace(A2, A3)
        page.write_bytes(gzip.compress(rotated, mtime=0))
        self.assertEqual(offline(saved, self.raw), matches)

        page.write_bytes(gzip.compress(rotated.replace(b"rose", b"Rose"), mtime=0))
        actual = sha(STRIPPED[A_K1].replace(b"rose", b"Rose"))
        self.assertEqual(offline(saved, self.raw), (1, [
            f"mismatch {A_K1} expected {sha(STRIPPED[A_K1])} got {actual}",
            second, "2 filings: 1 match, 1 mismatch, 0 not checked",
        ]))

    def test_filer_script_paths_and_non_utf8_bytes_affect_verification(self):
        saved, _ = self.make_record()
        for accession, old, new in ((A_K1, b"/earlier", b"/changed"), (B_K1, b"/filer", b"/other"),
                                    (A_K1, b"\xff", b"\xfe")):
            with self.subTest(accession=accession, changed=old):
                page = raw_file(self.root, accession)
                page.write_bytes(gzip.compress(SERVED[accession].replace(old, new), mtime=0))
                expected = sha(STRIPPED[accession])
                actual = sha(STRIPPED[accession].replace(old, new))
                lines = [f"mismatch {acc} expected {expected} got {actual}" if acc == accession
                         else f"match {acc} {sha(STRIPPED[acc])}" for acc in (A_K1, B_K1)]
                try:
                    self.assertEqual(offline(saved, self.raw),
                                     (1, lines + ["2 filings: 1 match, 1 mismatch, 0 not checked"]))
                finally:
                    page.write_bytes(gzip.compress(SERVED[accession], mtime=0))

    def test_planted_canonical_digest_mismatches_even_on_original_served_page(self):
        data = json.loads(self.side.read_bytes())
        planted = sha(b"wrong canonical digest")
        data["filings"][A_K1]["canonical_sha256"] = planted
        self.side.write_text(json.dumps(data), encoding="utf-8")
        saved, sources = self.make_record()
        self.assertEqual(sources[0]["document_sha256"], sha(SERVED[A_K1]))
        self.assertEqual(sources[0]["document_canonical_sha256"], planted)
        self.assertEqual(offline(saved, self.raw), (1, [
            f"mismatch {A_K1} expected {planted} got {sha(STRIPPED[A_K1])}",
            f"match {B_K1} {sha(STRIPPED[B_K1])}", "2 filings: 1 match, 1 mismatch, 0 not checked",
        ]))

    def assert_only_first_skipped(self, saved, sources, reason):
        first, second = sources
        self.assertEqual(first["document_sha256"], sha(SERVED[A_K1]))
        self.assertIsNone(first["document_canonical_sha256"])
        self.assertEqual(first["errors"]["document_canonical_sha256"], reason)
        self.assertEqual(second["document_canonical_sha256"], sha(STRIPPED[B_K1]))
        self.assertEqual(offline(saved, self.raw), (2, [
            f"not checked {A_K1} no canonical digest recorded", f"match {B_K1} {sha(STRIPPED[B_K1])}",
            "2 filings: 1 match, 0 mismatch, 1 not checked",
        ]))

    def test_side_file_naming_another_document_skips_only_that_filing(self):
        data = json.loads(self.side.read_bytes())
        data["filings"][A_K1]["document_sha256"] = sha(SERVED[B_K1])
        self.side.write_text(json.dumps(data), encoding="utf-8")
        self.assert_only_first_skipped(*self.make_record(), "the source digests file names another document")

    def test_missing_side_file_entry_skips_only_that_filing(self):
        data = json.loads(self.side.read_bytes())
        del data["filings"][A_K1]
        self.side.write_text(json.dumps(data), encoding="utf-8")
        self.assert_only_first_skipped(*self.make_record(), "not in the source digests file")

    def test_reader_refusal_reaches_both_saved_sources(self):
        data = json.loads(self.side.read_bytes())
        data["store_sha256"] = sha(b"another store")
        self.side.write_text(json.dumps(data), encoding="utf-8")
        reason = "the source digests file was built for another store"
        saved, sources = self.make_record(refusal=reason)
        for source in sources:
            self.assertEqual(source["document_sha256"], sha(SERVED[source["accession"]]))
            self.assertIsNone(source["document_canonical_sha256"])
            self.assertEqual(source["errors"]["document_canonical_sha256"], reason)
        self.assertEqual(offline(saved, self.raw), (2, [
            f"not checked {A_K1} no canonical digest recorded", f"not checked {B_K1} no canonical digest recorded",
            "2 filings: 0 match, 0 mismatch, 2 not checked",
        ]))

    def test_scripted_ask_records_the_builder_file_hash_and_cited_digests(self):
        from filingqa import server_mcp, standin
        from filingqa.ledger import Ledger
        from tests.filingqa.cases.test_cases_s4 import in_process_client

        ledger = self.root / "ledger.sqlite"
        records = self.root / "records"
        script = self.root / "script.json"
        script.write_text(json.dumps({
            "calls": [{"tool": "search_text", "arguments": {"query": word, "tickers": [ticker], "k": 1}}
                      for word, ticker in (("sales", "AAA"), ("costs", "BBB"))],
            "reply": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"ref": ref}]} for ref in ("$handle:0:0", "$handle:1:0")
            ]}], "not_found": []},
        }), encoding="utf-8")
        token = "seam-test-token"
        app = server_mcp.build_app(self.path, Ledger(ledger), token)
        output, errors = io.StringIO(), io.StringIO()
        with (no_network(), patch.dict(os.environ, {"FILINGQA_TOKEN": token}),
              patch.object(standin, "create_mcp_http_client", side_effect=lambda headers: in_process_client(app, headers)),
              redirect_stdout(output), redirect_stderr(errors)):
            code = cli.main(["ask", "--script", str(script), "--question", "What changed?", "--tickers", "AAA", "BBB",
                             "--mcp-url", "http://127.0.0.1/mcp", "--store", str(self.path),
                             "--ledger", str(ledger), "--records", str(records)])
        self.assertEqual(code, 0, errors.getvalue())
        saved = Path(json.loads(output.getvalue())["record"])
        lineage = json.loads(saved.read_bytes())["provenance"]
        self.assertEqual(lineage["setup"]["parts"]["source_digests_sha256"], sha(self.side.read_bytes()))
        self.assertEqual([(s["accession"], s["document_canonical_sha256"]) for s in lineage["sources"]],
                         [(acc, sha(STRIPPED[acc])) for acc in (A_K1, B_K1)])
