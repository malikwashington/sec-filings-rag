"""S8 ledger contract for workflow allowances and the loop's opt-in soft stop."""

import hashlib
import inspect
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa.ledger import Ledger, Refused  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1b import canonical_text  # noqa: E402


NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SCOPE = Scope(("NVDA",), ("10-K",))
TOOL = "search_text"
ARGUMENTS = {"query": "supply"}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "ledger.sqlite"
        self.ledger = Ledger(self.path)

    def question(self, q="q", *, calls=4, chars=24000, **options):
        self.ledger.open_question(q, "key-" + q, SCOPE, calls, chars, 60, NOW, **options)

    def admit(self, q="q", now=NOW, *, tool=TOOL, arguments=ARGUMENTS, **options):
        return self.ledger.admit("key-" + q, tool, arguments, now, **options)

    def record(self, call_id, disposition, payload):
        self.ledger.record(call_id, disposition, payload.encode("utf-8"), [], "store", NOW)

    def stop(self, call_id):
        payload = json.dumps({
            "v": 1, "call_id": call_id, "tool": TOOL, "items": [], "left_out": None,
            "note": ["No more searches: answer now from what you have."],
        }, separators=(",", ":"))
        self.record(call_id, "stopped", payload)
        return payload

    def assert_refused(self, reason, **options):
        with self.assertRaises(Refused) as caught:
            self.admit(**options)
        self.assertEqual(caught.exception.reason, reason)


class PerCallTests(LedgerCase):
    def assert_column(self):
        with closing(sqlite3.connect(self.path)) as db:
            columns = {row[1]: row for row in db.execute("PRAGMA table_info(questions)")}
            self.assertIn("per_call", columns)
            _, _, sql_type, required, default, _ = columns["per_call"]
            self.assertEqual((sql_type.upper(), required), ("INTEGER", 1))
            self.assertIsNotNone(default)
            db.execute(f"CREATE TEMP TABLE probe (cap INTEGER DEFAULT ({default}))")
            db.execute("INSERT INTO probe DEFAULT VALUES")
            self.assertEqual(db.execute("SELECT cap FROM probe").fetchone(), (6000,))

    def test_open_question_default(self):
        self.assertEqual(inspect.signature(Ledger.open_question).parameters["per_call"].default, 6000)

    def test_cap_is_per_question_after_reopen(self):
        self.question("workflow", calls=60, chars=40000, per_call=32000)
        self.question("small", chars=315, per_call=157)
        self.question("loop")
        self.ledger = Ledger(self.path)
        self.assert_column()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(dict(db.execute("SELECT question_id, per_call FROM questions")),
                             {"workflow": 32000, "small": 157, "loop": 6000})
        self.assertEqual(self.admit("workflow")[1], 32000)
        self.assertEqual(self.ledger.remaining("workflow"),
                         {"calls": 59, "chars": 8000, "bad_arguments": 0})
        self.assertEqual(self.admit("workflow")[1], 8000)
        self.assertEqual(self.admit("loop")[1], 6000)
        self.assertEqual([self.admit("small")[1] for _ in range(3)], [157, 157, 1])

    def test_default_cap_and_hard_refusal(self):
        """DELIBERATE PIN. Existing callers reserve 6,000 then the balance."""
        self.question(chars=6001)
        self.assertEqual([self.admit()[1] for _ in range(2)], [6000, 1])
        self.assert_refused("budget_spent")
        self.assertTrue(self.ledger.spent("q"))
        self.assertEqual(len(self.ledger.entries("q")), 2)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_migrate_populated_file(self):
        # Construct the input in the historical writer's format, independently of Ledger.
        self.path = self.path.with_name("pre-s8.sqlite")
        stamp = NOW.isoformat()
        digest = hashlib.sha256("é".encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE questions (
                    question_id TEXT PRIMARY KEY NOT NULL, key_hash TEXT NOT NULL UNIQUE,
                    scope TEXT NOT NULL, max_calls INTEGER NOT NULL, max_chars INTEGER NOT NULL,
                    expires_at TEXT NOT NULL, closed_at TEXT);
                CREATE TABLE calls (
                    call_id TEXT PRIMARY KEY NOT NULL, question_id TEXT NOT NULL REFERENCES questions(question_id),
                    sequence INTEGER NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
                    allowance INTEGER NOT NULL, disposition TEXT, payload_sha256 TEXT REFERENCES payloads(payload_sha256),
                    handles TEXT, store_sha256 TEXT, admitted TEXT NOT NULL, recorded TEXT, index_sha256 TEXT,
                    server_setup TEXT, UNIQUE(question_id, sequence));
                CREATE TABLE payloads (payload_sha256 TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE spent_questions (question_id TEXT PRIMARY KEY NOT NULL);
                CREATE TABLE submissions (submission_id TEXT PRIMARY KEY NOT NULL, record TEXT, binding_sha256 TEXT);
                CREATE TABLE late_call (sequence INTEGER PRIMARY KEY, "when" TEXT NOT NULL,
                                        tool TEXT NOT NULL, reason TEXT NOT NULL);
            """)
            for q in ("live", "closed"):
                db.execute("INSERT INTO questions VALUES (?, ?, ?, 4, 15000, ?, ?)", (
                    q, hashlib.sha256(("key-" + q).encode()).hexdigest(),
                    canonical_text({"tickers": SCOPE.tickers, "forms": SCOPE.forms}),
                    (NOW + timedelta(minutes=1)).isoformat(), stamp if q == "closed" else None))
            db.execute("INSERT INTO payloads VALUES (?, 'é')", (digest,))
            db.execute("""INSERT INTO calls VALUES ('served', 'live', 1, 'search_text', ?, 6000,
                       'served', ?, '["H1"]', 'store', ?, ?, 'idx', '{"search":"old"}')""",
                       (canonical_text(ARGUMENTS), digest, stamp, stamp))
            db.execute("""INSERT INTO calls (call_id, question_id, sequence, tool, arguments, allowance, admitted)
                       VALUES ('pending', 'live', 2, 'search_text', '{}', 6000, ?)""", (stamp,))
            db.execute("INSERT INTO spent_questions VALUES ('closed')")
            db.execute("INSERT INTO late_call VALUES (1, ?, 'search_text', 'closed')", (stamp,))
            binding = canonical_text(["Why?", SCOPE.tickers, SCOPE.forms])
            db.execute("""INSERT INTO submissions VALUES ('sub', '{"status":"ok"}', ?)""",
                       (hashlib.sha256(binding.encode()).hexdigest(),))

        self.ledger = Ledger(self.path)
        self.assert_column()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(dict(db.execute("SELECT question_id, per_call FROM questions")),
                             {"live": 6000, "closed": 6000})
        served, pending = self.ledger.entries("live")
        self.assertEqual(served, {
            "question_id": "live", "call_id": "served", "sequence": 1, "tool": TOOL, "arguments": ARGUMENTS,
            "disposition": "served", "payload_sha256": digest, "payload": "é", "handles": ["H1"],
            "store_sha256": "store", "admitted": stamp, "recorded": stamp, "index_sha256": "idx",
        })
        self.assertEqual((pending["call_id"], pending["disposition"]), ("pending", None))
        self.assertEqual(self.ledger.server_setups("live"), [{"search": "old"}, None])
        self.assertEqual(self.ledger.scope_of("key-live"), SCOPE)
        self.assertTrue(self.ledger.spent("closed"))
        self.assert_refused("closed", q="closed")
        self.assertEqual(self.ledger.late_calls(), [{"when": stamp, "tool": TOOL, "reason": "closed"}])
        self.assertTrue(self.ledger.submission_matches("sub", "Why?", SCOPE))
        self.assertEqual(self.ledger.stored_record("sub"), {"status": "ok"})
        self.assertEqual(self.admit("live")[1], 6000)
        self.assertEqual(self.admit("live")[1], 2999)


class SoftAdmissionTests(LedgerCase):
    def test_admit_default(self):
        self.assertIs(inspect.signature(Ledger.admit).parameters["soft"].default, False)

    def test_slot_or_characters_exhausted(self):
        for q, calls, chars in (("slots", 1, 9000), ("chars", 6, 6000)):
            with self.subTest(q=q):
                self.question(q, calls=calls, chars=chars)
                first, allowance = self.admit(q, soft=True)
                self.assertEqual(allowance, 6000)
                stopped, zero = self.admit(q, soft=True)
                self.assertIsInstance(stopped, str)
                self.assertNotEqual(first, stopped)
                self.assertEqual(zero, 0)
                self.assertEqual([(e["call_id"], e["disposition"]) for e in self.ledger.entries(q)],
                                 [(first, None), (stopped, None)])
                self.assertFalse(self.ledger.spent(q))

    def test_exhausted_by_served_calls(self):
        for q, calls, chars, payload in (("slots", 1, 9000, "x"), ("chars", 2, 300, "x" * 300)):
            with self.subTest(q=q):
                self.question(q, calls=calls, chars=chars)
                served, _ = self.admit(q, soft=True)
                self.record(served, "served", payload)
                stop, allowance = self.admit(q, soft=True)
                self.assertEqual(allowance, 0)
                self.stop(stop)
                self.assertEqual([(e["call_id"], e["disposition"]) for e in self.ledger.entries(q)],
                                 [(served, "served"), (stop, "stopped")])
                self.assertFalse(self.ledger.spent(q))

    def test_four_zero_rows_then_no_insert(self):
        for q, calls, chars in (("slots", 1, 9000), ("chars", 6, 6000)):
            self.question(q, calls=calls, chars=chars)
            pending, _ = self.admit(q)
            ids = []
            for i in range(4):
                call_id, allowance = self.admit(q, soft=True)
                self.assertEqual(allowance, 0)
                ids.append(call_id)
                if i < 2:
                    self.stop(call_id)
            self.assertEqual(len(set(ids)), 4)
            self.ledger = Ledger(self.path)
            before = self.ledger.entries(q)
            self.assertEqual([row["call_id"] for row in before[1:]], ids)
            self.assert_refused("stopped", q=q, soft=True, tool="get_facts",
                                arguments={"tickers": ["NVDA"], "metric": "revenue", "span": "year"})
            self.assertEqual(self.ledger.entries(q), before)
            self.assertFalse(self.ledger.spent(q))
            if q == "chars":
                self.record(pending, "served", "x")
                self.assertEqual(self.admit(q, soft=True)[1], 5999)
            else:
                self.assert_refused("budget_spent", q=q, soft=False)
                self.assertTrue(self.ledger.spent(q))
                self.assertEqual(self.ledger.entries(q), before)

    def test_last_stop_is_atomic(self):
        self.question(calls=1)
        self.admit()
        for _ in range(3):
            call_id, allowance = self.admit(soft=True)
            self.assertEqual(allowance, 0)
            self.stop(call_id)
        before = self.ledger.entries("q")
        gate = Barrier(2)

        def contend(ledger):
            gate.wait(timeout=10)
            try:
                return ledger.admit("key-q", TOOL, ARGUMENTS, NOW, soft=True)
            except Refused as refusal:
                return refusal.reason

        readers = [Ledger(self.path), Ledger(self.path)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(contend, readers))
        self.assertEqual(results.count("stopped"), 1, results)
        (winner, allowance), = [result for result in results if result != "stopped"]
        self.assertEqual(allowance, 0)
        after = self.ledger.entries("q")
        self.assertEqual(after[:-1], before)
        self.assertEqual(after[-1]["call_id"], winner)
        self.assertFalse(self.ledger.spent("q"))

    def test_server_can_log_after_stop(self):
        # L3 gives the server this separate write after admit raises Refused("stopped").
        self.ledger.log_late(TOOL, "after_stop", NOW)
        self.assertEqual(Ledger(self.path).late_calls(), [
            {"when": NOW.isoformat(), "tool": TOOL, "reason": "after_stop"},
        ])

    def test_explicit_hard_refusal(self):
        for q, calls, chars in (("slots", 1, 9000), ("chars", 6, 6000)):
            with self.subTest(q=q):
                self.question(q, calls=calls, chars=chars)
                pending, _ = self.admit(q, soft=False)
                self.assert_refused("budget_spent", q=q, soft=False)
                self.record(pending, "served", "a")
                self.assertTrue(self.ledger.spent(q))
                self.assert_refused("budget_spent", q=q, soft=False)
                before = self.ledger.entries(q)
                self.assertEqual(len(before), 1)
                self.assert_refused("budget_spent", q=q, soft=True)
                self.assertEqual(self.ledger.entries(q), before)

    def test_closed_expired_and_unknown(self):
        for q in ("closed", "expired"):
            self.question(q, calls=1)
            self.admit(q)
        self.ledger.close("closed", NOW)
        for q, reason, when in (("closed", "closed", NOW),
                                ("expired", "expired", NOW + timedelta(seconds=60)),
                                ("missing", "unknown_key", NOW)):
            with self.subTest(reason=reason):
                before = self.ledger.entries(q)
                self.assert_refused(reason, q=q, now=when, soft=True)
                self.assertEqual(self.ledger.entries(q), before)


class DispositionTests(LedgerCase):
    def test_positive_allowance_stops_share_the_four_row_limit(self):
        # Twelve characters cannot hold even the empty tool response.
        self.question(calls=1, chars=12)
        for _ in range(4):
            call_id, allowance = self.admit(soft=True)
            self.assertEqual(allowance, 12)
            self.stop(call_id)
        before = self.ledger.entries("q")
        self.assertEqual([e["disposition"] for e in before], ["stopped"] * 4)
        # The contract is observable after the fifth call has been handled.
        # A ledger can know it is a stop at admission or learn that from the server.
        try:
            call_id, _ = self.admit(soft=True)
            self.stop(call_id)
        except Refused as refusal:
            self.assertEqual(refusal.reason, "stopped")
        self.assertEqual(self.ledger.entries("q"), before)
        self.assertFalse(self.ledger.spent("q"))

    def test_positive_and_zero_allowance_stops_share_limit(self):
        self.question(calls=1, chars=12)
        first, allowance = self.admit(soft=True)
        self.assertEqual(allowance, 12)
        self.stop(first)
        self.admit(soft=True)  # Hold the ordinary reservation while further calls arrive.
        for _ in range(3):
            call_id, allowance = self.admit(soft=True)
            self.assertEqual(allowance, 0)
            self.stop(call_id)
        before = self.ledger.entries("q")
        self.assert_refused("stopped", soft=True)
        self.assertEqual(self.ledger.entries("q"), before)
        self.assertFalse(self.ledger.spent("q"))

    def test_close_cancels_pending_stop(self):
        self.question(calls=1)
        self.admit()
        stop, allowance = self.admit(soft=True)
        self.assertEqual(allowance, 0)
        self.ledger.close("q", NOW)
        before = self.ledger.entries("q")
        self.assertEqual((before[-1]["call_id"], before[-1]["disposition"]), (stop, "cancelled"))
        with self.assertRaises(Refused) as caught:
            self.stop(stop)
        self.assertEqual(caught.exception.reason, "closed")
        self.assertEqual(self.ledger.entries("q"), before)

    def test_stopped_releases_slot_and_characters(self):
        # A positive reservation can also become a stop when the empty payload won't fit.
        self.question(calls=1, chars=12)
        first, allowance = self.admit()
        self.assertEqual(allowance, 12)
        payload = self.stop(first)
        self.ledger = Ledger(self.path)
        entry, = self.ledger.entries("q")
        self.assertEqual((entry["call_id"], entry["disposition"]), (first, "stopped"))
        self.assertEqual(entry["payload"], payload)
        self.assertFalse(self.ledger.spent("q"))
        self.assertEqual(self.admit()[1], 12)

    def test_invalid_disposition(self):
        """DELIBERATE PIN. A misspelling is still an invalid disposition."""
        self.question()
        call_id, _ = self.admit()
        with self.assertRaises(ValueError):
            self.record(call_id, "stop", "{}")
        self.assertIsNone(self.ledger.entries("q")[0]["disposition"])


class RemainingTests(LedgerCase):
    def balance(self, calls, chars, bad_arguments=0, q="q"):
        state = self.ledger.remaining(question_id=q)
        self.assertEqual(state, {"calls": calls, "chars": chars, "bad_arguments": bad_arguments})
        for value in state.values():
            self.assertIs(type(value), int)

    def test_reservations_and_settlement(self):
        self.question(calls=5, chars=8500)
        self.balance(5, 8500)
        first, _ = self.admit()
        self.balance(4, 2500)
        second, _ = self.admit()
        self.balance(3, 0)
        self.record(first, "served", "é\0🙂")
        self.balance(3, 5997)
        self.record(second, "refused", '{"v":1,"error":{"code":"budget_spent"}}')
        self.balance(3, 8497)
        self.admit()
        self.balance(2, 2497)
        self.ledger.close("q", NOW)
        # Reading under review: remaining() still reports accounting balances after close.
        self.balance(2, 8497)

    def test_stopped_rows_leave_balance_available(self):
        self.question(calls=2, chars=30)
        pending, _ = self.admit(soft=True)
        stopped, allowance = self.admit(soft=True)
        self.assertEqual(allowance, 0)
        self.balance(1, 0)
        self.stop(stopped)
        self.balance(1, 0)
        self.record(pending, "served", "é")
        self.balance(1, 29)
        self.assertEqual(self.admit(soft=True)[1], 29)
        self.balance(0, 0)

    def test_bad_argument_codes_per_question(self):
        self.question(calls=8)
        self.question("other")
        chars = 24000
        cases = [
            ("error", "bad_arguments", "invalid query", canonical_text, 1),
            ("error", "unknown_metric", "bad_arguments", canonical_text, 1),
            ("served", "bad_arguments", "disposition matters", canonical_text, 1),
            ("error", "bad_arguments", "invalid metric", canonical_text, 2),
            ("error", "bad_arguments", "invalid query", json.dumps, 3),
        ]
        for used, (disposition, code, message, serialize, count) in enumerate(cases, 1):
            call_id, _ = self.admit()
            payload = serialize({"v": 1, "call_id": call_id, "error": {"code": code, "message": message}})
            self.record(call_id, disposition, payload)
            chars -= len(payload)
            self.balance(8 - used, chars, count)
        self.balance(4, 24000, 0, q="other")

    def test_excess_usage_floors_at_zero(self):
        self.question(calls=3, chars=40)
        for _ in range(2):
            call_id, _ = self.admit()
            self.record(call_id, "served", "abc")
        # Model an existing ledger whose limits are below the usage already recorded.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE questions SET max_calls=1, max_chars=5 WHERE question_id='q'")
        self.balance(0, 0)

    def test_unknown_question(self):
        with self.assertRaises(ValueError) as caught:
            self.ledger.remaining("missing")
        self.assertEqual(str(caught.exception), "Unknown question id")


if __name__ == "__main__":
    unittest.main()
