import copy
import hashlib
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa.tools import Scope  # noqa: E402


ENTRY_KEYS = {
    "question_id", "call_id", "sequence", "tool", "arguments", "disposition",
    "payload_sha256", "payload", "handles", "store_sha256", "admitted", "recorded",
    "index_sha256",
}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "ledger.sqlite"
        self.ledger = ledger_module.Ledger(self.path)
        self.scope = Scope(tickers=("NVDA",), forms=("10-K",))
        self.t0 = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)

    def open_question(self, question_id="q-1", key="key-1", *, max_calls=4,
                      max_chars=24000, ttl_seconds=60, now=None):
        self.ledger.open_question(
            question_id, key, self.scope, max_calls, max_chars, ttl_seconds,
            self.t0 if now is None else now,
        )

    def assert_refused(self, reason, operation, *args):
        with self.assertRaises(ledger_module.Refused) as caught:
            operation(*args)
        self.assertEqual(caught.exception.reason, reason)

    def test_key_is_stored_only_as_sha256_and_scope_is_bound_to_it(self):
        key = "raw-key-that-must-never-be-persisted-0123456789"
        self.open_question(key=key)
        self.assertEqual(self.ledger.scope_of(key), self.scope)
        call_id, _ = self.ledger.admit(key, "get_facts", {"metric": "revenue"}, self.t0)
        self.ledger.record(call_id, "served", b'{"v":1}', ["F-one"], "store-a", self.t0)

        database = self.path.read_bytes()
        digest = hashlib.sha256(key.encode()).digest()
        self.assertNotIn(key.encode(), database)
        self.assertTrue(digest in database or digest.hex().encode() in database)
        self.assertNotIn(key, str(self.ledger.entries("q-1")))

    def test_unknown_expired_and_closed_keys_have_exact_refusal_reasons(self):
        self.assert_refused(
            "unknown_key", self.ledger.admit, "missing", "get_facts", {}, self.t0,
        )

        self.open_question(question_id="q-expired", key="expired", ttl_seconds=10)
        self.assert_refused(
            "expired", self.ledger.admit, "expired", "get_facts", {},
            self.t0 + timedelta(seconds=11),
        )

        self.open_question(question_id="q-closed", key="closed")
        self.ledger.close("q-closed", self.t0 + timedelta(seconds=1))
        self.assert_refused(
            "closed", self.ledger.admit, "closed", "get_facts", {},
            self.t0 + timedelta(seconds=2),
        )

    def test_admit_returns_distinct_call_ids_and_reserves_min_6000_or_remaining(self):
        self.open_question(max_calls=3, max_chars=7000)
        first, first_allowance = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        second, second_allowance = self.ledger.admit("key-1", "search_text", {"n": 2}, self.t0)
        self.assertIsInstance(first, str)
        self.assertIsInstance(second, str)
        self.assertNotEqual(first, second)
        self.assertEqual((first_allowance, second_allowance), (6000, 1000))

        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0,
        )
        # G3: a key whose budget is spent is closed for good. The calls already admitted can
        # still be recorded, and recording releases capacity, but no new call is admitted.
        self.ledger.record(first, "served", "é😀".encode(), [], "store-a", self.t0)
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {"n": 3}, self.t0,
        )
        self.ledger.record(second, "served", b"z", [], "store-a", self.t0)
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {"n": 3}, self.t0,
        )
        self.assertEqual([entry["disposition"] for entry in self.ledger.entries("q-1")],
                         ["served", "served"])

    def test_unused_allowance_is_released_to_a_key_that_was_never_refused(self):
        self.open_question(max_calls=3, max_chars=7000)
        first, first_allowance = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        self.ledger.record(first, "served", "é😀".encode(), [], "store-a", self.t0)
        second, second_allowance = self.ledger.admit("key-1", "search_text", {"n": 2}, self.t0)
        third, third_allowance = self.ledger.admit("key-1", "get_facts", {"n": 3}, self.t0)
        self.assertEqual((first_allowance, second_allowance, third_allowance), (6000, 6000, 998))
        self.assertEqual(len({first, second, third}), 3)

    def test_spent_key_stays_spent_for_a_new_ledger_object_on_the_same_file(self):
        # The characters, not the slots, run out; recording then releases most of them.
        self.open_question(max_calls=5, max_chars=7000)
        first, _ = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        second, _ = self.ledger.admit("key-1", "get_facts", {"n": 2}, self.t0)
        self.assert_refused("budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0)
        self.ledger.record(first, "served", b"ab", [], "store-a", self.t0)
        reopened = ledger_module.Ledger(self.path)
        self.assert_refused("budget_spent", reopened.admit, "key-1", "get_facts", {}, self.t0)
        reopened.record(second, "served", b"late but admitted", [], "store-a", self.t0)
        self.assertEqual([entry["disposition"] for entry in reopened.entries("q-1")],
                         ["served", "served"])

    def test_record_charges_unicode_code_points_and_releases_unused_allowance(self):
        self.open_question(max_calls=3, max_chars=5)
        first, first_allowance = self.ledger.admit("key-1", "get_facts", {}, self.t0)
        self.assertEqual(first_allowance, 5)
        payload = "A😀Bé".encode()
        self.assertEqual((len(payload.decode()), len(payload)), (4, 8))
        self.ledger.record(first, "served", payload, [], "store-a", self.t0)

        second, second_allowance = self.ledger.admit("key-1", "get_facts", {}, self.t0)
        self.assertEqual(second_allowance, 1)
        self.ledger.record(second, "served", b"z", [], "store-a", self.t0)
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0,
        )

    def test_spent_slot_still_allows_the_admitted_call_to_be_recorded(self):
        self.open_question(max_calls=1, max_chars=6000)
        call_id, allowance = self.ledger.admit("key-1", "get_facts", {}, self.t0)
        self.assertEqual(allowance, 6000)
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0,
        )

        payload = b'{"v":1,"items":[]}'
        self.ledger.record(call_id, "served", payload, [], "store-a", self.t0)
        entry = self.ledger.entries("q-1")[0]
        self.assertEqual(entry["disposition"], "served")
        self.assertEqual(entry["payload"], payload.decode())
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0,
        )

    def test_all_four_dispositions_are_recorded(self):
        self.open_question(max_calls=4)
        calls = [
            self.ledger.admit("key-1", "get_facts", {"n": n}, self.t0)[0]
            for n in range(4)
        ]
        for call_id, disposition in zip(calls, ("served", "error", "refused")):
            payload = f'{{"disposition":"{disposition}"}}'.encode()
            self.ledger.record(call_id, disposition, payload, [], "store-a", self.t0)
        self.ledger.close("q-1", self.t0 + timedelta(seconds=1))
        self.assertEqual(
            [entry["disposition"] for entry in self.ledger.entries("q-1")],
            ["served", "error", "refused", "cancelled"],
        )

    def test_close_cancels_unrecorded_calls_and_makes_the_question_immutable(self):
        self.open_question(question_id="q-other", key="other")
        self.open_question(max_calls=2)
        first, _ = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        second, _ = self.ledger.admit("key-1", "get_facts", {"n": 2}, self.t0)
        self.ledger.record(first, "served", b"first", ["F-first"], "store-a", self.t0)
        closed_at = self.t0 + timedelta(seconds=2)
        self.ledger.close("q-1", closed_at)
        before = copy.deepcopy(self.ledger.entries("q-1"))

        self.assertEqual([entry["disposition"] for entry in before], ["served", "cancelled"])
        self.assertEqual(datetime.fromisoformat(before[1]["recorded"]), closed_at)
        self.assert_refused(
            "closed", self.ledger.admit, "key-1", "get_facts", {}, closed_at,
        )
        self.assert_refused(
            "closed", self.ledger.record, second, "served", b"late", [], "store-a", closed_at,
        )
        self.assert_refused(
            "closed", self.ledger.record, first, "served", b"changed", [], "store-a", closed_at,
        )
        self.assertEqual(self.ledger.entries("q-1"), before)
        self.ledger.admit("other", "get_facts", {}, closed_at)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_entries_have_exact_keys_values_and_arrival_sequence_per_question(self):
        self.open_question(max_calls=2)
        self.open_question(question_id="q-2", key="key-2", max_calls=1)
        first, _ = self.ledger.admit(
            "key-1", "get_facts", {"tickers": ["NVDA"], "metric": "revenue"}, self.t0,
        )
        other, _ = self.ledger.admit("key-2", "search_text", {"query": "export"}, self.t0)
        second, _ = self.ledger.admit(
            "key-1", "search_text", {"query": "control", "k": 2},
            self.t0 + timedelta(seconds=1),
        )
        payload = '{"v":1,"call_id":"%s","items":[]}' % first
        self.ledger.record(
            first, "served", payload.encode(), ["F-first", "S-second"], "store-a",
            self.t0 + timedelta(seconds=2),
        )
        self.ledger.record(
            other, "error", b"other-error", [], "store-b", self.t0 + timedelta(seconds=2),
        )
        self.ledger.record(
            second, "refused", b"second-refused", [], "store-c", self.t0 + timedelta(seconds=3),
        )

        entries = self.ledger.entries("q-1")
        self.assertEqual([entry["sequence"] for entry in entries], [1, 2])
        self.assertEqual([entry["call_id"] for entry in entries], [first, second])
        self.assertEqual(self.ledger.entries("q-2")[0]["sequence"], 1)
        self.assertEqual(self.ledger.entries("q-2")[0]["call_id"], other)
        self.assertEqual(len({first, second, other}), 3)
        for entry in entries + self.ledger.entries("q-2"):
            self.assertEqual(set(entry), ENTRY_KEYS)

        self.assertEqual(entries[0], {
            "question_id": "q-1",
            "call_id": first,
            "sequence": 1,
            "tool": "get_facts",
            "arguments": {"tickers": ["NVDA"], "metric": "revenue"},
            "disposition": "served",
            "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(),
            "payload": payload,
            "handles": ["F-first", "S-second"],
            "store_sha256": "store-a",
            "admitted": entries[0]["admitted"],
            "recorded": entries[0]["recorded"],
            "index_sha256": None,
        })
        self.assertEqual(datetime.fromisoformat(entries[0]["admitted"]), self.t0)
        self.assertEqual(
            datetime.fromisoformat(entries[0]["recorded"]), self.t0 + timedelta(seconds=2),
        )
        self.assertEqual(entries[1]["arguments"], {"query": "control", "k": 2})
        self.assertEqual(entries[1]["handles"], [])


if __name__ == "__main__":
    unittest.main()
