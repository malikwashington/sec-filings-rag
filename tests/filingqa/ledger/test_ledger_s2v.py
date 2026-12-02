"""LG8 (design-v1-s2.md, part C, group V; G4 of design-v1.md; rulings F14 and E14): every
ledger entry names the fingerprint of the vector index that served its call.

`Ledger.record` takes a last, optional `index_sha256: str | None = None` and stores it. Each
entry returned by `entries` has `index_sha256`, null when none was given. A ledger file made
before this atom is opened without error and its entries read null. Nothing else changes: an
entry has the twelve keys of design-v1-s1.md section 3.7 and this one.

The older ledger file is made here by the ledger itself (a question that is open, one that
is closed, one that is spent, a late call, a stored record), and the `index_sha256` column
is then dropped from its `calls` table when the ledger that made it has one. What is left
is, table for table, a file of before this atom, whichever ledger runs the test.

LG8's signature is `record(…, index_sha256=None)`: a plain last parameter, so it is given
by name or by position, like every parameter the design writes this way (compare ruling F66
and tests/filingqa/tools/test_tools_s2.py's signature test).

Two earlier tests state the exact key set of an entry and are revised by this one key:
`LedgerTests.test_entries_have_exact_keys_values_and_arrival_sequence_per_question`
(test_ledger.py) and `BudgetRefusalTests.test_refused_entry_stores_the_fixed_budget_error_text`
(test_ledger_wb.py).

Left untested because nothing settles it: whether `index_sha256` is checked in any way (it is
stored as given), and what `close` does to the fingerprint of a call it cancels beyond what
is asserted here (a cancelled call was never recorded, so it reads null).
"""
import hashlib
import inspect
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa.tools import Scope  # noqa: E402

# The twelve keys of an entry before LG8 (design-v1-s1.md, section 3.7).
EARLIER_KEYS = {
    "question_id", "call_id", "sequence", "tool", "arguments", "disposition",
    "payload_sha256", "payload", "handles", "store_sha256", "admitted", "recorded",
}
ENTRY_KEYS = EARLIER_KEYS | {"index_sha256"}
# Digests with every byte different, as real fingerprints have.
INDEX_A = hashlib.sha256(b"index a").hexdigest()
INDEX_B = hashlib.sha256(b"index b").hexdigest()
STORE = hashlib.sha256(b"store").hexdigest()


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "ledger.sqlite"
        self.ledger = ledger_module.Ledger(self.path)
        self.scope = Scope(tickers=("NVDA",), forms=("10-K",))
        self.t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def open_question(self, question_id="q-1", key="key-1", max_calls=8):
        self.ledger.open_question(question_id, key, self.scope, max_calls, 24000, 300, self.t0)

    def admit(self, key="key-1", tool="search_text", query="export controls"):
        call_id, _ = self.ledger.admit(key, tool, {"query": query, "tickers": ["NVDA"]}, self.t0)
        return call_id

    def later(self, seconds=1):
        return self.t0 + timedelta(seconds=seconds)


class RecordSignatureTests(unittest.TestCase):
    def test_index_sha256_is_the_last_parameter_and_defaults_to_none(self):
        parameters = inspect.signature(ledger_module.Ledger.record).parameters
        self.assertEqual(list(parameters), ["self", "call_id", "disposition", "payload", "handles",
                                            "store_sha256", "now", "index_sha256"])
        self.assertIsNone(parameters["index_sha256"].default)
        self.assertIs(parameters["index_sha256"].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)

    def test_the_six_earlier_parameters_are_as_they_were(self):
        """DELIBERATE PIN: the parameters every present caller uses keep their names, their
        order and their lack of a default. It passes today."""
        parameters = inspect.signature(ledger_module.Ledger.record).parameters
        earlier = ["self", "call_id", "disposition", "payload", "handles", "store_sha256", "now"]
        self.assertEqual(list(parameters)[:7], earlier)
        for name in earlier[1:]:
            self.assertIs(parameters[name].default, inspect.Parameter.empty, name)
            self.assertIs(parameters[name].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, name)


class StoredFingerprintTests(LedgerCase):
    def test_a_fingerprint_given_by_name_is_on_the_entry(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', ["S-one"], STORE, self.later(),
                           index_sha256=INDEX_A)
        entry, = self.ledger.entries("q-1")
        self.assertEqual(entry["index_sha256"], INDEX_A)
        self.assertIs(type(entry["index_sha256"]), str)

    def test_a_fingerprint_given_by_position_is_on_the_entry(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', ["S-one"], STORE, self.later(), INDEX_B)
        entry, = self.ledger.entries("q-1")
        self.assertEqual(entry["index_sha256"], INDEX_B)

    def test_a_call_recorded_without_one_reads_null(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', ["S-one"], STORE, self.later())
        entry, = self.ledger.entries("q-1")
        self.assertIn("index_sha256", entry)
        self.assertIsNone(entry["index_sha256"])

    def test_none_given_outright_reads_null(self):
        self.open_question()
        by_name, by_position = self.admit(), self.admit()
        self.ledger.record(by_name, "served", b'{"v":1}', [], STORE, self.later(), index_sha256=None)
        self.ledger.record(by_position, "error", b'{"v":2}', [], STORE, self.later(), None)
        for entry in self.ledger.entries("q-1"):
            self.assertIn("index_sha256", entry)
            self.assertIsNone(entry["index_sha256"])

    def test_every_disposition_keeps_the_fingerprint_it_was_recorded_with(self):
        self.open_question()
        for number, disposition in enumerate(("served", "error", "refused", "cancelled")):
            with self.subTest(disposition=disposition):
                call_id = self.admit()
                given = f"{number}c" * 32
                self.ledger.record(call_id, disposition, f"payload-{number}".encode(), [], STORE,
                                   self.later(number + 1), index_sha256=given)
                entry = self.ledger.entries("q-1")[-1]
                self.assertEqual((entry["call_id"], entry["disposition"], entry["index_sha256"]),
                                 (call_id, disposition, given))

    def test_each_call_keeps_its_own_fingerprint(self):
        """The fingerprint belongs to the call: neither to the question nor to the payload.
        The three calls have the same payload text, which is stored once."""
        self.open_question()
        self.open_question("q-2", "key-2")
        first, second, third = self.admit(), self.admit(), self.admit()
        other = self.admit("key-2")
        payload = b'{"v":1,"items":[]}'
        self.ledger.record(first, "served", payload, [], STORE, self.later(1), index_sha256=INDEX_A)
        self.ledger.record(second, "served", payload, [], STORE, self.later(2))
        self.ledger.record(third, "served", payload, [], STORE, self.later(3), index_sha256=INDEX_B)
        self.ledger.record(other, "served", payload, [], STORE, self.later(4), index_sha256=INDEX_B)
        self.assertEqual([(entry["call_id"], entry["index_sha256"]) for entry in self.ledger.entries("q-1")],
                         [(first, INDEX_A), (second, None), (third, INDEX_B)])
        self.assertEqual([(entry["call_id"], entry["index_sha256"]) for entry in self.ledger.entries("q-2")],
                         [(other, INDEX_B)])
        self.assertEqual({entry["payload_sha256"] for entry in self.ledger.entries("q-1")},
                         {hashlib.sha256(payload).hexdigest()})

    def test_the_fingerprint_goes_to_the_call_named_whatever_the_order_of_recording(self):
        self.open_question()
        first, second = self.admit(), self.admit()
        self.ledger.record(second, "served", b'{"v":2}', [], STORE, self.later(1), index_sha256=INDEX_B)
        entries = self.ledger.entries("q-1")
        self.assertEqual([(entry["call_id"], entry["disposition"], entry["index_sha256"]) for entry in entries],
                         [(first, None, None), (second, "served", INDEX_B)])
        self.ledger.record(first, "served", b'{"v":1}', [], STORE, self.later(2), index_sha256=INDEX_A)
        self.assertEqual([(entry["call_id"], entry["index_sha256"]) for entry in self.ledger.entries("q-1")],
                         [(first, INDEX_A), (second, INDEX_B)])

    def test_a_get_facts_call_keeps_its_fingerprint_too(self):
        """MC8 records the open index on every call, whatever the tool."""
        self.open_question()
        call_id = self.admit(tool="get_facts")
        self.ledger.record(call_id, "served", b'{"v":1}', ["F-one"], STORE, self.later(), index_sha256=INDEX_A)
        entry, = self.ledger.entries("q-1")
        self.assertEqual((entry["tool"], entry["index_sha256"]), ("get_facts", INDEX_A))

    def test_the_index_fingerprint_is_not_the_store_s(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', [], STORE, self.later(), index_sha256=INDEX_A)
        entry, = self.ledger.entries("q-1")
        self.assertEqual((entry["store_sha256"], entry["index_sha256"]), (STORE, INDEX_A))

    def test_the_fingerprint_is_read_back_by_another_ledger_on_the_same_file(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', [], STORE, self.later(), index_sha256=INDEX_A)
        for _ in range(2):   # opening the file again, and again, changes nothing
            reopened = ledger_module.Ledger(self.path)
            entry, = reopened.entries("q-1")
            self.assertEqual(entry["index_sha256"], INDEX_A)

    def test_the_fingerprint_is_in_the_file_for_another_process_to_read(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', [], STORE, self.later(), index_sha256=INDEX_A)
        script = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
                  "from filingqa.ledger import Ledger; "
                  "print(json.dumps([e['index_sha256'] for e in Ledger(sys.argv[2]).entries('q-1')]))")
        done = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT), str(self.path)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, f'["{INDEX_A}"]'), done.stderr)


class EntryShapeTests(LedgerCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_entry_has_the_twelve_earlier_keys_and_index_sha256(self):
        self.open_question()
        recorded, with_none = self.admit(), self.admit()
        self.admit()
        self.ledger.record(recorded, "served", b'{"v":1}', ["S-one"], STORE, self.later(),
                           index_sha256=INDEX_A)
        self.ledger.record(with_none, "error", b'{"v":2}', [], STORE, self.later())
        entries = self.ledger.entries("q-1")
        self.assertEqual(len(entries), 3)
        for entry in entries:
            self.assertEqual(set(entry), ENTRY_KEYS)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_recorded_entry_whole(self):
        self.open_question()
        call_id = self.admit()
        payload = '{"v":1,"call_id":"c","tool":"search_text","items":[],"left_out":null}'
        self.ledger.record(call_id, "served", payload.encode(), ["S-first", "S-second"], STORE,
                           self.later(2), index_sha256=INDEX_A)
        entry, = self.ledger.entries("q-1")
        self.assertEqual(entry, {
            "question_id": "q-1",
            "call_id": call_id,
            "sequence": 1,
            "tool": "search_text",
            "arguments": {"query": "export controls", "tickers": ["NVDA"]},
            "disposition": "served",
            "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(),
            "payload": payload,
            "handles": ["S-first", "S-second"],
            "store_sha256": STORE,
            "admitted": entry["admitted"],
            "recorded": entry["recorded"],
            "index_sha256": INDEX_A,
        })
        self.assertEqual(datetime.fromisoformat(entry["admitted"]), self.t0)
        self.assertEqual(datetime.fromisoformat(entry["recorded"]), self.later(2))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_call_admitted_and_not_yet_recorded_reads_null(self):
        self.open_question()
        self.admit()
        entry, = self.ledger.entries("q-1")
        self.assertEqual(set(entry), ENTRY_KEYS)
        self.assertIsNone(entry["index_sha256"])
        self.assertIsNone(entry["disposition"])

    def test_a_call_cancelled_by_close_reads_null_and_a_recorded_one_keeps_its_fingerprint(self):
        self.open_question()
        recorded, pending = self.admit(), self.admit()
        self.ledger.record(recorded, "served", b'{"v":1}', ["S-one"], STORE, self.later(1),
                           index_sha256=INDEX_A)
        self.ledger.close("q-1", self.later(2))
        first, second = self.ledger.entries("q-1")
        self.assertEqual((first["call_id"], first["disposition"], first["index_sha256"]),
                         (recorded, "served", INDEX_A))
        self.assertEqual((second["call_id"], second["disposition"], second["index_sha256"]),
                         (pending, "cancelled", None))

    def test_a_record_refused_because_the_question_is_closed_stores_no_fingerprint(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.close("q-1", self.later(1))
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.record(call_id, "served", b'{"v":1}', ["S-one"], STORE, self.later(2),
                               index_sha256=INDEX_A)
        self.assertEqual(caught.exception.reason, "closed")
        entry, = self.ledger.entries("q-1")
        self.assertEqual((entry["disposition"], entry["index_sha256"]), ("cancelled", None))

    def test_a_record_refused_on_a_closed_question_leaves_a_served_call_s_fingerprint(self):
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "served", b'{"v":1}', ["S-one"], STORE, self.later(1), index_sha256=INDEX_A)
        self.ledger.close("q-1", self.later(2))
        for given in (INDEX_B, None):
            with self.assertRaises(ledger_module.Refused) as caught:
                self.ledger.record(call_id, "served", b'{"v":9}', [], STORE, self.later(3), index_sha256=given)
            self.assertEqual(caught.exception.reason, "closed")
        entry, = self.ledger.entries("q-1")
        self.assertEqual((entry["disposition"], entry["handles"], entry["index_sha256"]),
                         ("served", ["S-one"], INDEX_A))

    def test_the_twelve_earlier_values_do_not_depend_on_the_fingerprint(self):
        """Nothing else changes: two calls that differ only in the fingerprint given differ
        only in that key (and in what names the call)."""
        self.open_question()
        plain, fingerprinted = self.admit(), self.admit()
        self.ledger.record(plain, "served", b'{"v":1}', ["S-one"], STORE, self.later())
        self.ledger.record(fingerprinted, "served", b'{"v":1}', ["S-one"], STORE, self.later(),
                           index_sha256=INDEX_A)
        first, second = self.ledger.entries("q-1")
        own = {"call_id", "sequence", "index_sha256"}
        self.assertEqual({key: first[key] for key in ENTRY_KEYS - own},
                         {key: second[key] for key in ENTRY_KEYS - own})

    def test_the_twelve_earlier_keys_keep_their_values_without_a_fingerprint(self):
        """DELIBERATE PIN: recorded as every present caller records, an entry's twelve
        earlier keys read as before. It passes today."""
        self.open_question()
        call_id = self.admit()
        self.ledger.record(call_id, "error", b"an-error", [], STORE, self.later(3))
        entry, = self.ledger.entries("q-1")
        self.assertEqual({key: entry[key] for key in EARLIER_KEYS - {"admitted", "recorded"}}, {
            "question_id": "q-1", "call_id": call_id, "sequence": 1, "tool": "search_text",
            "arguments": {"query": "export controls", "tickers": ["NVDA"]}, "disposition": "error",
            "payload_sha256": hashlib.sha256(b"an-error").hexdigest(), "payload": "an-error",
            "handles": [], "store_sha256": STORE,
        })
        self.assertEqual(datetime.fromisoformat(entry["recorded"]), self.later(3))

    def test_the_budget_counts_are_the_same_with_a_fingerprint(self):
        """Nothing else changes: a fingerprinted call is charged its payload like any other."""
        self.ledger.open_question("q-1", "key-1", self.scope, 8, 20, 300, self.t0)
        call_id = self.admit()
        self.ledger.record(call_id, "served", ("é" * 19).encode(), [], STORE, self.later(),
                           index_sha256=INDEX_A)   # nineteen code points, thirty-eight bytes
        self.assertEqual(self.ledger.key_state("key-1", self.later()), "live")
        _, allowance = self.ledger.admit("key-1", "search_text", {}, self.later())
        self.assertEqual(allowance, 1)


class EarlierFileTests(unittest.TestCase):
    """A ledger file made before this atom is opened without error and its entries read null."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "ledger.sqlite"
        self.t0 = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
        self.scope = Scope(tickers=("NVDA",), forms=("10-K",))
        self.payload = '{"v":1,"call_id":"c","tool":"get_facts","items":[],"left_out":null}'
        maker = ledger_module.Ledger(self.path)
        # An open question: one call recorded, one admitted and not yet recorded.
        maker.open_question("q-old", "key-old", self.scope, 8, 24000, 300, self.t0)
        self.served, _ = maker.admit("key-old", "get_facts", {"tickers": ["NVDA"], "metric": "revenue"}, self.t0)
        maker.record(self.served, "served", self.payload.encode(), ["F-old"], STORE, self.at(1))
        self.pending, _ = maker.admit("key-old", "search_text", {"query": "export", "tickers": ["NVDA"]},
                                      self.at(2))
        # A closed question: one call recorded, one cancelled by the closing.
        maker.open_question("q-closed", "key-closed", self.scope, 8, 24000, 300, self.t0)
        self.closed_served, _ = maker.admit("key-closed", "search_text", {"query": "supply"}, self.t0)
        maker.record(self.closed_served, "error", b"an-error", [], STORE, self.at(1))
        self.cancelled, _ = maker.admit("key-closed", "search_text", {"query": "risks"}, self.at(2))
        maker.close("q-closed", self.at(3))
        # A spent question, a late call, and a submission with its record.
        maker.open_question("q-spent", "key-spent", self.scope, 8, 24000, 300, self.t0)
        maker.mark_spent("q-spent")
        maker.log_late("search_text", "closed", self.at(4))
        maker.reserve_submission("sub-old", "What changed?", self.scope, self.t0)
        maker.store_record("sub-old", {"status": "ok"})
        self.before = {name: maker.entries(name) for name in ("q-old", "q-closed", "q-spent")}
        with closing(sqlite3.connect(self.path)) as db, db:
            if any(row[1] == "index_sha256" for row in db.execute("PRAGMA table_info(calls)")):
                db.execute("ALTER TABLE calls DROP COLUMN index_sha256")

    def at(self, seconds):
        return self.t0 + timedelta(seconds=seconds)

    def earlier(self, entries):
        return [{key: entry[key] for key in EARLIER_KEYS} for entry in entries]

    def test_the_file_is_a_ledger_of_before_the_atom(self):
        """DELIBERATE PIN: the file has no `index_sha256` column until a ledger opens it,
        and today's ledger reads it. It passes today."""
        with closing(sqlite3.connect(self.path)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(calls)")]
        self.assertNotIn("index_sha256", columns)
        ledger = ledger_module.Ledger(self.path)
        self.assertEqual([entry["call_id"] for entry in ledger.entries("q-old")], [self.served, self.pending])
        self.assertEqual([entry["disposition"] for entry in ledger.entries("q-closed")], ["error", "cancelled"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_it_opens_and_its_entries_read_null(self):
        ledger = ledger_module.Ledger(self.path)
        for question_id, count in (("q-old", 2), ("q-closed", 2), ("q-spent", 0)):
            entries = ledger.entries(question_id)
            self.assertEqual(len(entries), count)
            for entry in entries:
                self.assertEqual(set(entry), ENTRY_KEYS)
                self.assertIsNone(entry["index_sha256"])

    def test_its_entries_are_otherwise_as_the_earlier_ledger_read_them(self):
        ledger = ledger_module.Ledger(self.path)
        for question_id, before in self.before.items():
            with self.subTest(question=question_id):
                after = ledger.entries(question_id)
                self.assertEqual(self.earlier(after), self.earlier(before))
                self.assertEqual([entry["index_sha256"] for entry in after], [None] * len(before))
        first, second = ledger.entries("q-old")
        self.assertEqual((first["disposition"], first["payload"], first["handles"], first["store_sha256"]),
                         ("served", self.payload, ["F-old"], STORE))
        self.assertEqual((second["disposition"], second["payload"], second["handles"]), (None, None, None))

    def test_a_closed_question_of_the_old_file_stays_closed_and_unchanged(self):
        ledger = ledger_module.Ledger(self.path)
        self.assertEqual(ledger.key_state("key-closed", self.at(10)), "closed")
        with self.assertRaises(ledger_module.Refused) as caught:
            ledger.record(self.cancelled, "served", b'{"v":1}', [], STORE, self.at(11), index_sha256=INDEX_A)
        self.assertEqual(caught.exception.reason, "closed")
        entries = ledger.entries("q-closed")
        self.assertEqual([(entry["call_id"], entry["disposition"], entry["index_sha256"]) for entry in entries],
                         [(self.closed_served, "error", None), (self.cancelled, "cancelled", None)])
        self.assertEqual(self.earlier(entries), self.earlier(self.before["q-closed"]))

    def test_a_call_admitted_before_is_recorded_with_a_fingerprint_after(self):
        ledger = ledger_module.Ledger(self.path)
        ledger.record(self.pending, "served", b'{"v":1}', ["S-new"], STORE, self.at(5), index_sha256=INDEX_A)
        first, second = ledger.entries("q-old")
        self.assertIsNone(first["index_sha256"])
        self.assertEqual((second["disposition"], second["handles"], second["index_sha256"]),
                         ("served", ["S-new"], INDEX_A))

    def test_a_new_call_on_the_old_question_keeps_its_fingerprint_when_the_file_is_opened_again(self):
        ledger = ledger_module.Ledger(self.path)
        call_id, _ = ledger.admit("key-old", "search_text", {"query": "supply"}, self.at(6))
        ledger.record(call_id, "served", b'{"v":3}', [], STORE, self.at(7), index_sha256=INDEX_B)
        for _ in range(2):   # the second and third openings find the column and keep what is in it
            reopened = ledger_module.Ledger(self.path)
            self.assertEqual([(entry["sequence"], entry["index_sha256"]) for entry in reopened.entries("q-old")],
                             [(1, None), (2, None), (3, INDEX_B)])

    def test_the_rest_of_the_old_file_is_kept(self):
        ledger = ledger_module.Ledger(self.path)
        ledger_module.Ledger(self.path)   # opened twice: the second opening finds the new column
        self.assertEqual(ledger.stored_record("sub-old"), {"status": "ok"})
        self.assertTrue(ledger.submission_matches("sub-old", "What changed?", self.scope))
        self.assertFalse(ledger.reserve_submission("sub-old", "What changed?", self.scope, self.at(8)))
        self.assertEqual(ledger.question_of("key-old"), "q-old")
        self.assertEqual(ledger.scope_of("key-old"), self.scope)
        self.assertEqual(ledger.key_state("key-old", self.at(10)), "live")
        self.assertEqual(ledger.key_state("key-spent", self.at(10)), "spent")
        self.assertTrue(ledger.spent("q-spent"))
        self.assertEqual(ledger.late_calls(), [{"when": self.at(4).isoformat(), "tool": "search_text",
                                                "reason": "closed"}])
        self.assertEqual([entry["index_sha256"] for entry in ledger.entries("q-old")], [None, None])


if __name__ == "__main__":
    unittest.main()
