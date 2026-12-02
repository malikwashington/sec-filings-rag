"""RD10 (design-v1-s2.md, ruling F107.1; G4 of design-v1.md): a record names, for each call,
the vector index that served it.

Each entry of the record's `ledger` list carries `index_sha256`, copied from the ledger
entry of that call: the fingerprint of the index the server had open, or null. A record's
ledger entry therefore has eleven keys: the ten of design-v1-s1.md section 6 and this one.
Nothing else in the record changes: its root keys, its one `store_sha256`, its version.

An entry handed to `build_record` without the key (a hand-made entry, as the earlier record
tests make them) reads null: the earlier tests of this folder build such entries and must
keep passing, which settles it.

Two earlier tests state the exact key set of a record's ledger entry and are revised by
this one key: `FactRenderingTests.test_case_a_cell_display_and_every_record_root_key`
(test_record.py) and the assertion at `set(result["ledger"][0])` in
tests/filingqa/retrieve_first/test_retrieve_first_s3.py.

The records here are built from an empty reply, so no evidence is rendered and the store is
never read; `ChainTests` takes its entries from a real `Ledger` (LG8), so that the value
is followed from `Ledger.record` to the record's file.
"""
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import receipt, record  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
QUESTION_ID = "q-record-s2v"
SCOPE = Scope(("NVDA",), ("10-K",))
INDEX_A = "a1" * 32
INDEX_B = "b2" * 32
STORE = "5e" * 32
# The ten keys of a record's ledger entry before RD10 (design-v1-s1.md, section 6).
EARLIER_KEYS = {"call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256",
                "handles", "matched", "admitted", "recorded"}
LEDGER_KEYS = EARLIER_KEYS | {"index_sha256"}
ROOT_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost", "scope_requested", "scope_note", "key_figures", "not_searched",
}
REPLY = {"sections": [], "not_found": []}
MISSING = object()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def provider_request():
    return {
        "model": "stand-in", "instructions_version": "s1-1",
        "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
        "submission_id": "submission-record-s2v", "key_sha256": "c3" * 32,
        "instructions": "Fetch before claiming.", "input": "What changed?", "store": False,
    }


def ledger_entry(sequence, *, index_sha256=MISSING, disposition="served", tool="search_text"):
    """A ledger entry as `Ledger.entries` gives it; without `index_sha256` when none is given,
    as an entry of before LG8 or a hand-made one is."""
    call_id = f"call-{sequence}"
    payload = canonical({"v": 1, "call_id": call_id, "tool": tool, "items": [], "left_out": None}).decode()
    entry = {
        "question_id": QUESTION_ID, "call_id": call_id, "sequence": sequence, "tool": tool,
        "arguments": {"query": f"query {sequence}", "tickers": ["NVDA"]}, "disposition": disposition,
        "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(), "payload": payload,
        "handles": [], "store_sha256": STORE,
        "admitted": (NOW - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "recorded": (NOW - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
    }
    if index_sha256 is not MISSING:
        entry["index_sha256"] = index_sha256
    return entry


def provider_response(entries):
    calls = [{"type": "mcp_call", "id": f"provider-call-{entry['sequence']}", "server_label": "filingqa",
              "status": "completed", "name": entry["tool"], "arguments": json.dumps(entry["arguments"]),
              "output": entry["payload"], "error": None}
             for entry in entries if entry["disposition"] == "served"]
    return {"output": calls + [{"type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(REPLY)}]}]}


class RecordCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")   # never read: nothing is rendered
        self.addCleanup(self.db.close)

    def build(self, entries, *, status="ok", failure=None):
        response = provider_response(entries)
        evidence = receipt.served_evidence(response, entries)
        return record.build_record(
            "What changed?", QUESTION_ID, SCOPE, provider_request(), response, status, failure,
            entries, evidence, check(REPLY, evidence), self.db, NOW,
        )


class LedgerEntryTests(RecordCase):
    def test_a_record_s_ledger_entry_has_the_ten_earlier_keys_and_index_sha256(self):
        built = self.build([ledger_entry(1, index_sha256=INDEX_A), ledger_entry(2, index_sha256=None),
                            ledger_entry(3)])
        self.assertEqual(len(built["ledger"]), 3)
        for row in built["ledger"]:
            self.assertEqual(set(row), LEDGER_KEYS)

    def test_the_fingerprint_is_copied_from_the_ledger_entry(self):
        built = self.build([ledger_entry(1, index_sha256=INDEX_A)])
        row, = built["ledger"]
        self.assertEqual(row["index_sha256"], INDEX_A)
        self.assertIs(type(row["index_sha256"]), str)

    def test_null_in_the_ledger_is_null_in_the_record(self):
        row, = self.build([ledger_entry(1, index_sha256=None)])["ledger"]
        self.assertIn("index_sha256", row)
        self.assertIsNone(row["index_sha256"])

    def test_an_entry_without_the_key_reads_null(self):
        row, = self.build([ledger_entry(1)])["ledger"]
        self.assertIn("index_sha256", row)
        self.assertIsNone(row["index_sha256"])

    def test_each_call_keeps_its_own_fingerprint_in_sequence_order(self):
        """The entries are given out of order; the record sorts them by sequence and each
        row still names the index of its own call."""
        entries = [ledger_entry(3, index_sha256=INDEX_B), ledger_entry(1, index_sha256=INDEX_A),
                   ledger_entry(4), ledger_entry(2, index_sha256=None)]
        built = self.build(entries)
        self.assertEqual([(row["sequence"], row["call_id"], row["index_sha256"]) for row in built["ledger"]],
                         [(1, "call-1", INDEX_A), (2, "call-2", None), (3, "call-3", INDEX_B),
                          (4, "call-4", None)])

    def test_every_disposition_carries_it(self):
        dispositions = ("served", "error", "refused", "cancelled")
        entries = [ledger_entry(number, index_sha256=f"{number}d" * 32, disposition=disposition)
                   for number, disposition in enumerate(dispositions, start=1)]
        built = self.build(entries)
        self.assertEqual([(row["disposition"], row["index_sha256"]) for row in built["ledger"]],
                         [(disposition, f"{number}d" * 32)
                          for number, disposition in enumerate(dispositions, start=1)])

    def test_a_failed_record_carries_it_too(self):
        built = self.build([ledger_entry(1, index_sha256=INDEX_A)], status="failed", failure="provider_error")
        self.assertEqual((built["status"], built["failure"]), ("failed", "provider_error"))
        self.assertEqual([row["index_sha256"] for row in built["ledger"]], [INDEX_A])

    def test_the_fingerprint_is_the_index_s_and_not_the_store_s(self):
        built = self.build([ledger_entry(1, index_sha256=INDEX_A)])
        self.assertEqual(built["store_sha256"], STORE)
        self.assertEqual(built["ledger"][0]["index_sha256"], INDEX_A)
        self.assertNotIn("store_sha256", built["ledger"][0])


class NothingElseChangesTests(RecordCase):
    def test_the_ten_earlier_values_do_not_depend_on_the_fingerprint(self):
        with_index, = self.build([ledger_entry(1, index_sha256=INDEX_A)])["ledger"]
        without, = self.build([ledger_entry(1)])["ledger"]
        self.assertEqual({key: with_index[key] for key in EARLIER_KEYS},
                         {key: without[key] for key in EARLIER_KEYS})
        self.assertIs(with_index["matched"], True)
        self.assertEqual((with_index["index_sha256"], without["index_sha256"]), (INDEX_A, None))

    def test_the_rest_of_the_record_does_not_depend_on_the_fingerprint(self):
        with_index = self.build([ledger_entry(1, index_sha256=INDEX_A)])
        without = self.build([ledger_entry(1)])
        self.assertEqual({key: value for key, value in with_index.items() if key not in ("ledger", "seconds")},
                         {key: value for key, value in without.items() if key not in ("ledger", "seconds")})
        self.assertEqual(with_index["ledger"][0]["index_sha256"], INDEX_A)

    def test_the_record_s_root_keys_and_version_are_as_they_were(self):
        """The record has 30 root keys and version 1.
        The index fingerprint belongs to the ledger entry."""
        built = self.build([ledger_entry(1)])
        self.assertEqual(set(built), ROOT_KEYS)
        keys = list(built)
        after_scope = keys.index("scope") + 1
        self.assertEqual(keys[after_scope:after_scope + 4],
                         ["scope_requested", "scope_note", "resolution", "workflow"])
        self.assertEqual(built["record_version"], 1)
        self.assertEqual(built["store_sha256"], STORE)

    def test_the_ten_earlier_keys_keep_their_values(self):
        """DELIBERATE PIN. It passes today."""
        entry = ledger_entry(1)
        row, = self.build([entry])["ledger"]
        self.assertEqual({key: row[key] for key in EARLIER_KEYS}, {
            "call_id": "call-1", "sequence": 1, "tool": "search_text", "arguments": entry["arguments"],
            "disposition": "served", "payload_sha256": entry["payload_sha256"], "handles": [],
            "matched": True, "admitted": entry["admitted"], "recorded": entry["recorded"]})


class ChainTests(RecordCase):
    """From `Ledger.record` (LG8) through `Ledger.entries` and `build_record` to the file."""

    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.ledger = Ledger(self.folder / "ledger.sqlite")
        self.ledger.open_question(QUESTION_ID, "key-1", SCOPE, 8, 24000, 300, NOW - timedelta(seconds=10))

    def recorded(self, **fingerprint):
        call_id, _ = self.ledger.admit("key-1", "search_text", {"query": "export", "tickers": ["NVDA"]},
                                       NOW - timedelta(seconds=5))
        payload = canonical({"v": 1, "call_id": call_id, "tool": "search_text", "items": [], "left_out": None})
        self.ledger.record(call_id, "served", payload, [], STORE, NOW - timedelta(seconds=4), **fingerprint)
        return call_id

    def test_what_the_server_recorded_is_what_the_record_names(self):
        first = self.recorded(index_sha256=INDEX_A)
        second = self.recorded()
        third = self.recorded(index_sha256=INDEX_B)
        built = self.build(self.ledger.entries(QUESTION_ID))
        self.assertEqual([(row["call_id"], row["index_sha256"]) for row in built["ledger"]],
                         [(first, INDEX_A), (second, None), (third, INDEX_B)])
        self.assertEqual([row["matched"] for row in built["ledger"]], [True, True, True])
        for row in built["ledger"]:
            self.assertEqual(set(row), LEDGER_KEYS)

    def test_the_written_and_the_stored_record_hold_it(self):
        self.recorded(index_sha256=INDEX_A)
        built = self.build(self.ledger.entries(QUESTION_ID))
        path = record.write_record(built, self.folder / "records")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["ledger"][0]["index_sha256"], INDEX_A)
        self.ledger.reserve_submission("submission-record-s2v", "What changed?", SCOPE, NOW)
        self.ledger.store_record("submission-record-s2v", built)
        self.assertEqual(self.ledger.stored_record("submission-record-s2v")["ledger"][0]["index_sha256"], INDEX_A)


if __name__ == "__main__":
    unittest.main()
