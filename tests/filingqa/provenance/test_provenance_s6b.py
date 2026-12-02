"""CN4 and CN5 consume the result of read_digests in sources and the setup."""

import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from filingqa import canonical, provenance, store
from tests.support.s1b import build_store, filing


NO_FILE = "no source digests file beside the store"
UNREADABLE = "the source digests file could not be read"
NO_STORE_HASH = "the store could not be fingerprinted"
WRONG_STORE = "the source digests file was built for another store"
OTHER_DOCUMENT = "the source digests file names another document"
FETCH_REASON = "fetch time was not recorded when this corpus was fetched"

FIRST = "0000000001-25-000001"
SECOND = "0000000001-25-000002"
UNCITED = "0000000001-25-000003"
STORE_HASH = "9" * 64
FILE_HASH = "f" * 64


def digest(data):
    return sha256(data).hexdigest()


def loaded(filings):
    return {"sha256": FILE_HASH, "filings": filings, "reason": None}


def unavailable(reason):
    return {"sha256": None, "filings": None, "reason": reason}


class CanonicalSourceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = build_store(Path(temp.name) / "store.sqlite", [
            filing(acc, "AAA", "10-K", "2025-02-10", []) for acc in (FIRST, SECOND, UNCITED)
        ])
        self.filings = {}
        self.rows = {}
        with closing(sqlite3.connect(self.path)) as db, db:
            for acc in (FIRST, SECOND, UNCITED):
                url = f"https://www.sec.gov/Archives/edgar/data/1/{acc.replace('-', '')}/filing.htm"
                body = f"{acc}</body>".encode()
                tag = b'<script type="text/javascript"  src="/fixture"></script>'
                served = body.replace(b"</body>", tag + b"</body>") if acc == FIRST else body
                page = digest(served)
                extraction = digest(b"extracted " + body) if acc == FIRST else None
                db.execute("UPDATE filing SET sec_url=?, page_sha256=?, extraction_sha256=? WHERE accession=?",
                           (url, page, extraction, acc))
                self.filings[acc] = {"document_sha256": page, "canonical_sha256": digest(body),
                                     "bytes": len(body), "tag_removed": acc == FIRST}
                errors = {"fetched_at": FETCH_REASON}
                if extraction is None:
                    errors["extraction_sha256"] = "not in the store"
                self.rows[acc] = {"accession": acc, "sec_url": url, "document_sha256": page,
                                  "document_canonical_sha256": None, "extraction_sha256": extraction,
                                  "fetched_at": None, "fetched_at_basis": None, "errors": errors}

        self.db = store.open_store(self.path)
        self.addCleanup(self.db.close)

        def fact(acc):
            return {"kind": "fact", "accession": acc, "sec_url": None}

        # FIRST is cited only through the computation. SECOND also has a direct citation.
        parts = [{"ref": "F-" + digest(SECOND.encode())[:16], "rendered": fact(SECOND)},
                 {"ref": "C-" + digest(b"change")[:16],
                  "rendered": {"kind": "calc", "accession": SECOND, "sec_url": None, "inputs": [
                      {"role": "current", "metric": "revenue", "rendered": fact(SECOND)},
                      {"role": "prior", "metric": "revenue", "rendered": fact(FIRST)},
                  ]}}]
        self.sections = [{"kind": "figures", "blocks": [{"type": "claim", "parts": parts}]}]

    def check_sources(self, expected_digests, reasons, *args, **kwargs):
        actual = provenance.sources(self.db, self.sections, None, *args, **kwargs)
        self.assertIsInstance(actual, list)
        self.assertEqual([row["accession"] for row in actual], [FIRST, SECOND])
        for row in actual:
            acc = row["accession"]
            with self.subTest(accession=acc):
                expected = self.rows[acc].copy()
                expected["document_canonical_sha256"] = expected_digests.get(acc)
                if acc in reasons:
                    expected["errors"] = expected["errors"] | {"document_canonical_sha256": reasons[acc]}
                self.assertEqual(row, expected)
                self.assertEqual(list(row), list(expected))

    def test_loaded_by_accession(self):
        values = {acc: entry["canonical_sha256"] for acc, entry in self.filings.items()}
        self.check_sources(values, {}, loaded(self.filings))

    def test_untagged_entry_uses_the_readers_canonical_digest(self):
        # A structurally valid side file can carry a changed canonical hash (design C).
        changed = digest(b"edited canonical digest")
        entries = self.filings | {SECOND: self.filings[SECOND] | {"canonical_sha256": changed}}
        self.check_sources({FIRST: self.filings[FIRST]["canonical_sha256"], SECOND: changed},
                           {}, source_digests=loaded(entries))

    def test_omitted_or_none(self):
        for kwargs in ({}, {"source_digests": None}):
            with self.subTest(kwargs=kwargs):
                self.check_sources({}, dict.fromkeys(self.rows, "no source digests given"), **kwargs)

    def test_reader_reasons(self):
        for reason in (NO_FILE, UNREADABLE, NO_STORE_HASH, WRONG_STORE):
            with self.subTest(reason=reason):
                self.check_sources({}, dict.fromkeys(self.rows, reason),
                                   source_digests=unavailable(reason))

    def test_absent_accession_and_mismatched_document(self):
        values = {SECOND: self.filings[SECOND]["canonical_sha256"]}
        entries = {SECOND: self.filings[SECOND], UNCITED: self.filings[FIRST]}
        self.check_sources(values, {FIRST: "not in the source digests file"}, source_digests=loaded(entries))
        entries[FIRST] = self.filings[FIRST] | {"document_sha256": self.filings[SECOND]["document_sha256"]}
        self.check_sources(values, {FIRST: OTHER_DOCUMENT}, source_digests=loaded(entries))

    def test_untagged_entry_requires_the_entire_stored_digest(self):
        page = self.filings[SECOND]["document_sha256"]
        for index in (0, 63):
            with self.subTest(changed_hex_digit=index):
                digit = "1" if page[index] == "0" else "0"
                changed = page[:index] + digit + page[index + 1:]
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("UPDATE filing SET page_sha256=? WHERE accession=?", (changed, SECOND))
                self.rows[SECOND]["document_sha256"] = changed
                self.check_sources({FIRST: self.filings[FIRST]["canonical_sha256"]},
                                   {SECOND: OTHER_DOCUMENT}, source_digests=loaded(self.filings))

    def test_null_or_empty_stored_page_digest(self):
        values = {SECOND: self.filings[SECOND]["canonical_sha256"]}
        without_first = {SECOND: self.filings[SECOND]}
        self.rows[FIRST]["document_sha256"] = None
        self.rows[FIRST]["errors"]["document_sha256"] = "not in the store"
        for missing in (None, ""):
            with self.subTest(page_sha256=missing):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("UPDATE filing SET page_sha256=? WHERE accession=?", (missing, FIRST))
                self.check_sources(values, {FIRST: OTHER_DOCUMENT}, source_digests=loaded(self.filings))
                self.check_sources(values, {FIRST: "not in the source digests file"},
                                   source_digests=loaded(without_first))

    def test_cited_accession_missing_from_store(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM filing WHERE accession=?", (FIRST,))
        fields = ("sec_url", "document_sha256", "extraction_sha256")
        self.rows[FIRST].update(dict.fromkeys(fields))
        self.rows[FIRST]["errors"].update(dict.fromkeys(fields, "not in the store"))
        values = {SECOND: self.filings[SECOND]["canonical_sha256"]}
        for entries, reason in ((self.filings, OTHER_DOCUMENT),
                                ({SECOND: self.filings[SECOND]}, "not in the source digests file")):
            with self.subTest(side_entry_present=FIRST in entries):
                self.check_sources(values, {FIRST: reason}, source_digests=loaded(entries))

    def test_no_database(self):
        self.assertEqual(provenance.sources(None, self.sections, None, source_digests=loaded(self.filings)), [])


class SourceDigestSetupTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"ask_mode": "retrieve", "instructions_version": "test-v1",
                         "provider_extra": {"max_output_tokens": 321}, "retrieve": {"max_calls": 2},
                         "max_tool_calls": 5, "max_result_chars": 128, "scope_in_input": True}
        schema = {"type": "object", "properties": {"résumé": {"type": "string"}}}
        self.request = {"instructions": "Cite the filing.", "model": "fixture-model",
                        "text": {"format": {"schema": schema}}}
        self.parts = {**self.settings, "instructions_sha256": digest(b"Cite the filing."),
                      "reply_schema_sha256": digest(canonical(schema)), "model": "fixture-model",
                      "store_sha256": STORE_HASH, "code_sha256": provenance.code_digest()}
        server = provenance.server_setup(None, None)
        self.server = server
        self.server_parts = {"server_code_sha256": server["code_sha256"],
                             **{key: server[key] for key in ("metrics_sha256", "search", "embedder", "index_sha256")}}

    def check_setup(self, kwargs, file_hash, reason=None, *, missing_model=False, store_hash=STORE_HASH):
        request = self.request.copy()
        parts = self.parts | {"source_digests_sha256": file_hash, "store_sha256": store_hash}
        errors = {}
        if missing_model:
            del request["model"]
            parts["model"] = None
            errors["model"] = "no model in the request"
        if reason is not None:
            errors["source_digests_sha256"] = reason
        if store_hash is None:
            errors["store_sha256"] = NO_STORE_HASH
        asker = provenance.asker_parts(self.settings, request, store_hash, **kwargs)
        self.assertEqual(asker, {"parts": parts, "errors": errors})
        merged = provenance.setup(asker, [self.server])
        all_parts = parts | self.server_parts
        fingerprint = None if errors else digest(canonical({"v": 1, "parts": all_parts}))
        self.assertEqual(merged, {"parts": all_parts, "errors": errors, "fingerprint": fingerprint})
        return merged["fingerprint"]

    def test_loaded_changes_fingerprint(self):
        absent = self.check_setup({}, None)
        empty = self.check_setup({"source_digests": loaded({})}, FILE_HASH)

        page = digest(b"filing")
        entries = {FIRST: {"document_sha256": page, "canonical_sha256": page,
                           "bytes": 6, "tag_removed": False}}
        data = canonical({"v": 1, "rule": 1, "store_sha256": STORE_HASH, "filings": entries})
        fingerprints = [absent, empty]
        for file_bytes in (data, data + b"\n"):
            file_hash = digest(file_bytes)
            reader = {"sha256": file_hash, "filings": entries, "reason": None}
            fingerprints.append(self.check_setup({"source_digests": reader}, file_hash))
        self.assertEqual(len(set(fingerprints)), 4)

    def test_optional_absence_still_fingerprints(self):
        for kwargs in ({}, {"source_digests": None}, {"source_digests": unavailable(NO_FILE)}):
            with self.subTest(kwargs=kwargs):
                self.check_setup(kwargs, None)

    def test_reader_errors_invalidate_setup(self):
        for reason in (UNREADABLE, NO_STORE_HASH, WRONG_STORE):
            with self.subTest(reason=reason):
                self.check_setup({"source_digests": unavailable(reason)}, None, reason)

    def test_store_fingerprint_failure_preserves_both_errors(self):
        self.check_setup({"source_digests": unavailable(NO_STORE_HASH)}, None, NO_STORE_HASH,
                         store_hash=None)

    def test_no_tool_calls_preserves_loaded_file_hash(self):
        asker = provenance.asker_parts(self.settings, self.request, STORE_HASH, loaded({}))
        parts = self.parts | {"source_digests_sha256": FILE_HASH} | dict.fromkeys(self.server_parts)
        self.assertEqual(provenance.setup(asker, []), {
            "parts": parts, "errors": dict.fromkeys(self.server_parts, "no tool call was made"),
            "fingerprint": None,
        })

    def test_existing_asker_error_survives(self):
        cases = [({}, None, None), ({"source_digests": None}, None, None),
                 ({"source_digests": loaded({})}, FILE_HASH, None),
                 ({"source_digests": unavailable(NO_FILE)}, None, None)]
        cases.extend(({"source_digests": unavailable(reason)}, None, reason)
                     for reason in (UNREADABLE, NO_STORE_HASH, WRONG_STORE))
        for kwargs, file_hash, reason in cases:
            with self.subTest(kwargs=kwargs):
                self.check_setup(kwargs, file_hash, reason, missing_model=True)
