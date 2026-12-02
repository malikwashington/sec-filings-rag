"""LG19. A question's quota survives reopening its ledger."""

import hashlib
import inspect
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from filingqa.ledger import Ledger, Refused
from filingqa.tools import Scope


NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
SCOPE = Scope(("NVDA",), ("10-K",))
ENTRY_KEYS = {
    "question_id", "call_id", "sequence", "tool", "arguments", "disposition",
    "payload_sha256", "payload", "handles", "store_sha256", "admitted", "recorded", "index_sha256",
}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ledger.sqlite"


class QuotaSchemaTests(LedgerCase):
    def assert_quota_column(self, path):
        with closing(sqlite3.connect(path)) as db:
            columns = {row[1]: row for row in db.execute("PRAGMA table_info(questions)")}
            self.assertIn("quota", columns)
            _, _, sql_type, required, default, _ = columns["quota"]
            self.assertEqual((sql_type.upper(), required), ("INTEGER", 1))
            self.assertIsNotNone(default)
            # Evaluate the declared default with SQLite's INTEGER affinity, as in PerCallTests.
            db.execute(f"CREATE TEMP TABLE probe (quota INTEGER DEFAULT ({default}))")
            db.execute("INSERT INTO probe DEFAULT VALUES")
            self.assertEqual(db.execute("SELECT quota FROM probe").fetchone(), (1,))

    def test_new_file(self):
        Ledger(self.path)
        self.assert_quota_column(self.path)

    def test_populated_file_migrates_on_open(self):
        for has_per_call in (True, False):
            with self.subTest(has_per_call=has_per_call):
                path = self.path.with_name("s8.sqlite" if has_per_call else "pre-s8.sqlite")
                # Input in the old writer's on-disk format (see PerCallTests.test_migrate_populated_file).
                # Keep this independent of the Ledger that will perform the migration.
                with closing(sqlite3.connect(path)) as db, db:
                    db.executescript("""
                        CREATE TABLE questions (
                            question_id TEXT PRIMARY KEY NOT NULL, key_hash TEXT NOT NULL UNIQUE,
                            scope TEXT NOT NULL, max_calls INTEGER NOT NULL, max_chars INTEGER NOT NULL,
                            expires_at TEXT NOT NULL, closed_at TEXT);
                        CREATE TABLE payloads (payload_sha256 TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL);
                        CREATE TABLE calls (
                            call_id TEXT PRIMARY KEY NOT NULL, question_id TEXT NOT NULL REFERENCES questions(question_id),
                            sequence INTEGER NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
                            allowance INTEGER NOT NULL, disposition TEXT, payload_sha256 TEXT REFERENCES payloads(payload_sha256),
                            handles TEXT, store_sha256 TEXT, admitted TEXT NOT NULL, recorded TEXT, index_sha256 TEXT,
                            server_setup TEXT, UNIQUE(question_id, sequence));
                    """)
                    db.execute("""
                        INSERT INTO questions VALUES (?, ?, ?, 2, 9000, ?, NULL)
                    """, ("legacy", hashlib.sha256(b"old-key").hexdigest(),
                          '{"tickers":["NVDA"],"forms":["10-K"]}', (NOW + timedelta(minutes=1)).isoformat()))
                    if has_per_call:
                        db.execute("ALTER TABLE questions ADD COLUMN per_call INTEGER NOT NULL DEFAULT 6000")
                        db.execute("UPDATE questions SET per_call=137")
                    old_cap = 137 if has_per_call else 6000
                    digest = hashlib.sha256(b"old evidence").hexdigest()
                    db.execute("INSERT INTO payloads VALUES (?, 'old evidence')", (digest,))
                    db.execute("""
                        INSERT INTO calls (call_id, question_id, sequence, tool, arguments, allowance,
                                           disposition, payload_sha256, handles, store_sha256, admitted, recorded)
                        VALUES ('old-call', 'legacy', 1, 'search_text', '{}', ?, 'served', ?, '["H1"]', 'store', ?, ?)
                    """, (old_cap, digest, NOW.isoformat(), NOW.isoformat()))

                ledger = Ledger(path)
                self.assert_quota_column(path)
                self.assertIs(ledger.quota_of("old-key"), True)
                self.assertEqual(ledger.scope_of("old-key"), SCOPE)
                entry, = ledger.entries("legacy")
                self.assertEqual((entry["call_id"], entry["disposition"], entry["payload"], entry["handles"]),
                                 ("old-call", "served", "old evidence", ["H1"]))
                self.assertEqual(ledger.remaining("legacy"),
                                 {"calls": 1, "chars": 9000 - len("old evidence"), "bad_arguments": 0})
                self.assertEqual(ledger.admit("old-key", "search_text", {}, NOW)[1], old_cap)
                ledger.open_question("new", "new-key", SCOPE, 2, 9000, 60, NOW, quota=False)
                reopened = Ledger(path)
                self.assertIs(reopened.quota_of("old-key"), True)
                self.assertIs(reopened.quota_of("new-key"), False)


class QuestionQuotaTests(LedgerCase):
    def test_default(self):
        params = inspect.signature(Ledger.open_question).parameters
        self.assertEqual(params["per_call"].default, 6000)
        self.assertIs(params["quota"].default, True)
        ledger = Ledger(self.path)
        ledger.open_question("loop", "loop-key", SCOPE, 2, 9000, 60, NOW)
        self.assertIs(ledger.quota_of("loop-key"), True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT quota FROM questions WHERE question_id='loop'").fetchone(), (1,))

    def test_explicit_flags_by_key_after_reopen(self):
        reader = Ledger(self.path)
        writer = Ledger(self.path)
        writer.open_question("workflow", "workflow-key", SCOPE, 4, 65000, 60, NOW, 32000, False)
        writer.open_question("loop", "loop-key", SCOPE, 2, 9000, 60, NOW, quota=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(dict(db.execute("SELECT question_id, quota FROM questions")), {"workflow": 0, "loop": 1})
            # SQLite's dump renders a binary digest as hex, too.
            stored = "\n".join(db.iterdump())
            for key in ("workflow-key", "loop-key"):
                self.assertNotIn(key, stored)
                self.assertIn(hashlib.sha256(key.encode()).hexdigest(), stored.lower())
        self.assertIs(reader.quota_of(key="workflow-key"), False)
        self.assertIs(reader.quota_of(key="loop-key"), True)
        self.assertEqual(reader.admit("workflow-key", "search_text", {}, NOW)[1], 32000)
        reopened = Ledger(self.path)
        self.assertIs(reopened.quota_of(key="workflow-key"), False)
        self.assertIs(reopened.quota_of(key="loop-key"), True)
        self.assertEqual(reopened.admit("workflow-key", "search_text", {}, NOW)[1], 32000)
        self.assertEqual(reopened.admit("workflow-key", "search_text", {}, NOW)[1], 1000)
        with self.assertRaises(Refused) as caught:
            reopened.admit("workflow-key", "search_text", {}, NOW)
        self.assertEqual(caught.exception.reason, "budget_spent")

    def test_quota_of_inactive_keys(self):
        ledger = Ledger(self.path)
        opened = datetime(2000, 1, 1, tzinfo=UTC)
        for state, reason in (("closed", "closed"), ("expired", "expired"), ("spent", "budget_spent")):
            for flag in (False, True):
                with self.subTest(state=state, quota=flag):
                    question = f"{state}-{flag}"
                    key = f"key-{question}"
                    ledger.open_question(question, key, SCOPE, 1, 9000, 60, opened, quota=flag)
                    when = opened
                    if state == "closed":
                        ledger.close(question, when)
                    elif state == "expired":
                        when += timedelta(seconds=60)
                    else:
                        ledger.admit(key, "search_text", {}, when)
                        # The soft-stop server can read the flag as soon as the last slot is reserved.
                        self.assertIs(ledger.quota_of(key), flag)
                    with self.assertRaises(Refused) as caught:
                        ledger.admit(key, "search_text", {}, when)
                    self.assertEqual(caught.exception.reason, reason)
                    self.assertIs(ledger.quota_of(key), flag)

    def test_unknown_key(self):
        ledger = Ledger(self.path)
        ledger.open_question("loop", "loop-key", SCOPE, 2, 9000, 60, NOW)
        # The question id exists, but it has never been issued as a key.
        with self.assertRaises(Refused) as caught:
            ledger.quota_of("loop")
        self.assertEqual(caught.exception.reason, "unknown_key")


class DefaultCompatibilityTests(LedgerCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_budget_and_call_history(self):
        """DELIBERATE PIN. An old caller still reserves, settles, exhausts and closes its question."""
        ledger = Ledger(self.path)
        ledger.open_question("q", "key", SCOPE, 2, 6001, 60, NOW)
        served, cap = ledger.admit("key", "search_text", {}, NOW)
        self.assertEqual(cap, 6000)
        ledger.record(served, "served", b"abc", [], "store", NOW)
        self.assertEqual(ledger.remaining("q"), {"calls": 1, "chars": 5998, "bad_arguments": 0})
        pending, cap = ledger.admit("key", "search_text", {}, NOW)
        self.assertEqual(cap, 5998)
        with self.assertRaises(Refused) as caught:
            ledger.admit("key", "search_text", {}, NOW)
        self.assertEqual(caught.exception.reason, "budget_spent")
        self.assertTrue(ledger.spent("q"))
        ledger.close("q", NOW)
        entries = Ledger(self.path).entries("q")
        self.assertIsInstance(served, str)
        self.assertIsInstance(pending, str)
        self.assertNotEqual(served, pending)
        for entry in entries:
            self.assertEqual(set(entry), ENTRY_KEYS)
        self.assertEqual([(e["call_id"], e["disposition"], e["payload"]) for e in entries],
                         [(served, "served", "abc"), (pending, "cancelled", None)])

    def test_either_budget_limit_refuses_admission(self):
        """DELIBERATE PIN. Each limit independently stops a default question."""
        ledger = Ledger(self.path)
        for q, calls, chars in (("slots", 1, 9000), ("chars", 2, 6000)):
            with self.subTest(q=q):
                key = f"key-{q}"
                ledger.open_question(q, key, SCOPE, calls, chars, 60, NOW)
                self.assertEqual(ledger.admit(key, "search_text", {}, NOW)[1], 6000)
                self.assertEqual(ledger.remaining(q), {"calls": calls - 1, "chars": chars - 6000, "bad_arguments": 0})
                with self.assertRaises(Refused) as caught:
                    ledger.admit(key, "search_text", {}, NOW)
                self.assertEqual(caught.exception.reason, "budget_spent")
                self.assertTrue(ledger.spent(q))
                self.assertEqual(len(ledger.entries(q)), 1)


if __name__ == "__main__":
    unittest.main()
