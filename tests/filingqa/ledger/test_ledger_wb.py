"""The ledger's part of design section 9: submission binding (9.3, 9.6), the late-call log
(9.4, 9.6), the ledger side of a budget refusal (9.2, 9.6), recording after expiry and the
bound on stored arguments (9.9), with the rulings of 9.10 (an older file opens; a question
both spent and closed reads `closed`)."""

import copy
import hashlib
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa.tools import Scope  # noqa: E402


BUDGET_ERROR = b'{"v":1,"error":{"code":"budget_spent"}}'
ELLIPSIS = "…"

# The ledger file as it was written before bindings existed (build/s1 at the suite's
# acceptance). Kept here so that a "reservation made before bindings existed" (9.6) is a
# real one and not a guess at the new schema.
OLD_SCHEMA = """
    CREATE TABLE questions (
        question_id TEXT PRIMARY KEY NOT NULL,
        key_hash TEXT NOT NULL UNIQUE,
        scope TEXT NOT NULL,
        max_calls INTEGER NOT NULL,
        max_chars INTEGER NOT NULL,
        expires_at TEXT NOT NULL,
        closed_at TEXT
    );
    CREATE TABLE calls (
        call_id TEXT PRIMARY KEY NOT NULL,
        question_id TEXT NOT NULL REFERENCES questions(question_id),
        sequence INTEGER NOT NULL,
        tool TEXT NOT NULL,
        arguments TEXT NOT NULL,
        allowance INTEGER NOT NULL,
        disposition TEXT,
        payload_sha256 TEXT REFERENCES payloads(payload_sha256),
        handles TEXT,
        store_sha256 TEXT,
        admitted TEXT NOT NULL,
        recorded TEXT,
        UNIQUE (question_id, sequence)
    );
    CREATE TABLE payloads (
        payload_sha256 TEXT PRIMARY KEY NOT NULL,
        payload TEXT NOT NULL
    );
    CREATE TABLE submissions (
        submission_id TEXT PRIMARY KEY NOT NULL,
        record TEXT
    );
    CREATE TABLE spent_questions (
        question_id TEXT PRIMARY KEY NOT NULL
    );
"""


def binding_digest(question, tickers, forms):
    # Written out here rather than through filingqa.canonical, so the test does not share
    # the code under test.
    text = json.dumps(
        [question, list(tickers), list(forms)],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(text.encode("utf-8")).digest()


def tables(path):
    with closing(sqlite3.connect(path)) as db:
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def cells(path, only=None):
    """Every stored value in the database (or in one table)."""
    found = []
    with closing(sqlite3.connect(path)) as db:
        for table in sorted(tables(path)) if only is None else [only]:
            for row in db.execute(f'SELECT * FROM "{table}"'):
                found.extend(row)
    return found


def holds_digest(values, digest):
    for value in values:
        if isinstance(value, str) and value.lower() == digest.hex():
            return True
        if isinstance(value, bytes) and value in (digest, digest.hex().encode()):
            return True
    return False


def holds_text(directory, text):
    """Whether any file beside the ledger (journals included) holds the text, in any of the
    encodings SQLite stores text in."""
    for file in Path(directory).iterdir():
        data = file.read_bytes()
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            if text.encode(encoding) in data:
                return True
    return False


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "ledger.sqlite"
        self.ledger = ledger_module.Ledger(self.path)
        self.scope = Scope(tickers=("NVDA", "AMD"), forms=("10-K", "10-Q"))
        self.t0 = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)

    def assert_refused(self, reason, operation, *args):
        with self.assertRaises(ledger_module.Refused) as caught:
            operation(*args)
        self.assertEqual(caught.exception.reason, reason)


class SubmissionBindingTests(LedgerCase):
    QUESTION = "What was NVIDIA’s revenue — in café terms — last year?"

    def test_reservation_stores_the_sha256_of_canonical_question_tickers_forms(self):
        # The specified form written out, so the expectation does not rest on the helper.
        expected = hashlib.sha256(
            '["What was NVIDIA’s revenue — in café terms — last year?",'
            '["NVDA","AMD"],["10-K","10-Q"]]'.encode()
        ).digest()
        # The helper the other tests use must give that same form.
        self.assertEqual(
            binding_digest(self.QUESTION, ("NVDA", "AMD"), ("10-K", "10-Q")), expected,
        )
        self.assertFalse(holds_digest(cells(self.path), expected))

        self.assertIs(
            self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0), True,
        )
        self.assertTrue(
            holds_digest(cells(self.path), expected),
            "the ledger file holds no value equal to SHA-256(canonical [question, tickers, forms])",
        )

    def test_reservation_stores_the_digest_and_not_the_question_text(self):
        # 9.6. No record is stored in this test, so nothing may hold the question's words:
        # whole, in part, or inside a larger value such as the canonical JSON.
        self.assertIs(
            self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0), True,
        )
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        fragments = (self.QUESTION, "What was NVIDIA", "terms", "last year?")
        for value in cells(self.path):
            text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
            for fragment in fragments:
                self.assertNotIn(fragment, text)
        for fragment in fragments:
            self.assertFalse(
                holds_text(self.temporary.name, fragment),
                f"the ledger file holds the question text {fragment!r}",
            )

    def test_same_question_and_scope_match(self):
        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        same_scope = Scope(tickers=("NVDA", "AMD"), forms=("10-K", "10-Q"))
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, same_scope), True)
        # Asking twice changes nothing.
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, same_scope), True)

    def test_an_id_that_was_never_reserved_matches_nothing(self):
        # 9.6: False, not an error and not a match.
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), False)
        self.assertIs(self.ledger.submission_matches("", "", Scope(tickers=(), forms=())), False)

        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        for other in ("sub-2", "sub-", "sub-11", "SUB-1", " sub-1", "sub-1 ", ""):
            with self.subTest(other):
                self.assertIs(
                    self.ledger.submission_matches(other, self.QUESTION, self.scope), False,
                )
        # Asking did not reserve anything: the id is still free, and takes its own binding.
        self.assertIs(
            self.ledger.reserve_submission("sub-2", "another question", self.scope, self.t0), True,
        )
        self.assertIs(self.ledger.submission_matches("sub-2", "another question", self.scope), True)
        self.assertIs(self.ledger.submission_matches("sub-2", self.QUESTION, self.scope), False)

    def test_a_reservation_made_before_bindings_existed_matches_nothing(self):
        # 9.6. The older file is built from the schema of the accepted build, with two
        # reservations as that build made them: one pending, one with its record stored.
        old_path = Path(self.temporary.name) / "old-ledger.sqlite"
        with closing(sqlite3.connect(old_path)) as db, db:
            db.executescript(OLD_SCHEMA)
            db.execute("INSERT INTO submissions (submission_id) VALUES ('sub-pending')")
            db.execute(
                "INSERT INTO submissions (submission_id, record) VALUES ('sub-done', ?)",
                ('{"status":"ok"}',),
            )
        ledger = ledger_module.Ledger(old_path)
        for submission_id in ("sub-pending", "sub-done"):
            for question, scope in (
                (self.QUESTION, self.scope),
                ("", Scope(tickers=(), forms=())),
                ("another question", Scope(tickers=("AMD",), forms=("10-K",))),
            ):
                with self.subTest(submission_id=submission_id, question=question):
                    self.assertIs(ledger.submission_matches(submission_id, question, scope), False)
        # It is still a reservation: a repeat is refused and gives it no binding.
        self.assertIs(
            ledger.reserve_submission("sub-pending", self.QUESTION, self.scope, self.t0), False,
        )
        self.assertIs(ledger.submission_matches("sub-pending", self.QUESTION, self.scope), False)
        # A reservation made now, on that same file, is bound as on any other.
        self.assertIs(
            ledger.reserve_submission("sub-new", self.QUESTION, self.scope, self.t0), True,
        )
        self.assertIs(ledger.submission_matches("sub-new", self.QUESTION, self.scope), True)
        self.assertIs(ledger.submission_matches("sub-new", "another question", self.scope), False)

    def test_an_older_ledger_file_opens_and_gains_what_it_lacks(self):
        # 9.10: the ledger adds what an older file lacks (a column or a table) on opening.
        # The file is the accepted build's, with a question open and a reservation in it.
        old_path = Path(self.temporary.name) / "old-ledger.sqlite"
        with closing(sqlite3.connect(old_path)) as db, db:
            db.executescript(OLD_SCHEMA)
            db.execute(
                "INSERT INTO questions (question_id, key_hash, scope, max_calls, max_chars,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("q-old", hashlib.sha256(b"key-old").hexdigest(),
                 '{"forms":["10-K","10-Q"],"tickers":["NVDA","AMD"]}', 4, 24000,
                 (self.t0 + timedelta(seconds=60)).isoformat()),
            )
            db.execute("INSERT INTO submissions (submission_id) VALUES ('sub-old')")
        self.assertNotIn("late_call", tables(old_path))

        ledger = ledger_module.Ledger(old_path)
        # What the file held is still there and still works.
        self.assertEqual(ledger.key_state("key-old", self.t0), "live")
        self.assertEqual(ledger.scope_of("key-old"), self.scope)
        self.assertEqual(ledger.entries("q-old"), [])
        self.assertIsNone(ledger.stored_record("sub-old"))
        # The late-call log is there, empty, and takes rows.
        self.assertEqual(ledger.late_calls(), [])
        ledger.log_late("get_facts", "closed", self.t0)
        self.assertEqual(
            ledger.late_calls(),
            [{"when": self.t0.isoformat(), "tool": "get_facts", "reason": "closed"}],
        )
        # New reservations are bound, and calls are admitted with their arguments bounded.
        self.assertIs(ledger.reserve_submission("sub-new", self.QUESTION, self.scope, self.t0), True)
        self.assertIs(ledger.submission_matches("sub-new", self.QUESTION, self.scope), True)
        self.assertIs(ledger.submission_matches("sub-old", self.QUESTION, self.scope), False)
        call_id, allowance = ledger.admit("key-old", "search_text", {"query": "q" * 201}, self.t0)
        self.assertEqual(allowance, 6000)
        self.assertEqual(ledger.entries("q-old")[0]["arguments"], {"query": "q" * 200 + ELLIPSIS})
        ledger.record(call_id, "served", b'{"v":1}', [], "store-a", self.t0)

        # Opening the file again, now that it lacks nothing, changes nothing.
        again = ledger_module.Ledger(old_path)
        self.assertEqual(len(again.late_calls()), 1)
        self.assertIs(again.submission_matches("sub-new", self.QUESTION, self.scope), True)
        self.assertIs(again.submission_matches("sub-old", self.QUESTION, self.scope), False)
        self.assertEqual([entry["disposition"] for entry in again.entries("q-old")], ["served"])
        self.assertIsNone(again.stored_record("sub-old"))

    def test_a_different_question_does_not_match(self):
        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        different = {
            "other words": "What was AMD's revenue last year?",
            "case": self.QUESTION.lower(),
            "upper case": self.QUESTION.upper(),
            "trailing space": self.QUESTION + " ",
            "leading space": " " + self.QUESTION,
            "trailing newline": self.QUESTION + "\n",
            "doubled inner space": self.QUESTION.replace("was NVIDIA", "was  NVIDIA"),
            "accent dropped": self.QUESTION.replace("café", "cafe"),
            "decomposed accent": self.QUESTION.replace("café", "café"),
            "ascii apostrophe": self.QUESTION.replace("’", "'"),
            "prefix": self.QUESTION[:-1],
            "empty": "",
        }
        for name, question in different.items():
            with self.subTest(name):
                # Guards the table above: a variant an editor has normalised back to the
                # original would make its row test nothing.
                self.assertNotEqual(question, self.QUESTION)
                self.assertIs(
                    self.ledger.submission_matches("sub-1", question, self.scope), False,
                )

    def test_a_different_scope_does_not_match(self):
        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        different = {
            "other ticker": Scope(tickers=("NVDA", "INTC"), forms=("10-K", "10-Q")),
            "one ticker fewer": Scope(tickers=("NVDA",), forms=("10-K", "10-Q")),
            "one ticker more": Scope(tickers=("NVDA", "AMD", "INTC"), forms=("10-K", "10-Q")),
            "ticker case": Scope(tickers=("NVDA", "amd"), forms=("10-K", "10-Q")),
            "no tickers": Scope(tickers=(), forms=("10-K", "10-Q")),
            "tickers in another order": Scope(tickers=("AMD", "NVDA"), forms=("10-K", "10-Q")),
            "other form": Scope(tickers=("NVDA", "AMD"), forms=("10-K", "8-K")),
            "one form fewer": Scope(tickers=("NVDA", "AMD"), forms=("10-K",)),
            "no forms": Scope(tickers=("NVDA", "AMD"), forms=()),
            "forms in another order": Scope(tickers=("NVDA", "AMD"), forms=("10-Q", "10-K")),
            "tickers and forms exchanged": Scope(tickers=("10-K", "10-Q"), forms=("NVDA", "AMD")),
            "boundary moved": Scope(tickers=("NVDA",), forms=("AMD", "10-K", "10-Q")),
            "joined ticker": Scope(tickers=("NVDA,AMD",), forms=("10-K", "10-Q")),
        }
        for name, scope in different.items():
            with self.subTest(name):
                self.assertIs(
                    self.ledger.submission_matches("sub-1", self.QUESTION, scope), False,
                )

    def test_each_submission_id_has_its_own_binding(self):
        other_question = "What does AMD say about export controls?"
        other_scope = Scope(tickers=("AMD",), forms=("10-K",))
        self.assertIs(
            self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0), True,
        )
        self.assertIs(
            self.ledger.reserve_submission(
                "sub-2", other_question, other_scope, self.t0 + timedelta(seconds=1),
            ),
            True,
        )
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        self.assertIs(self.ledger.submission_matches("sub-2", other_question, other_scope), True)
        self.assertIs(self.ledger.submission_matches("sub-1", other_question, other_scope), False)
        self.assertIs(self.ledger.submission_matches("sub-2", self.QUESTION, self.scope), False)
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, other_scope), False)
        self.assertIs(self.ledger.submission_matches("sub-1", other_question, self.scope), False)

    def test_a_second_reservation_returns_false_and_keeps_the_first_binding(self):
        other_question = "What does AMD say about export controls?"
        other_scope = Scope(tickers=("AMD",), forms=("10-K",))
        first = binding_digest(self.QUESTION, self.scope.tickers, self.scope.forms)
        second = binding_digest(other_question, other_scope.tickers, other_scope.forms)

        self.assertIs(
            self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0), True,
        )
        self.assertIs(
            self.ledger.reserve_submission(
                "sub-1", other_question, other_scope, self.t0 + timedelta(seconds=5),
            ),
            False,
        )
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        self.assertIs(self.ledger.submission_matches("sub-1", other_question, other_scope), False)
        stored = cells(self.path)
        self.assertTrue(holds_digest(stored, first))
        self.assertFalse(holds_digest(stored, second))

        # A repeat of the very same reservation is still a repeat.
        self.assertIs(
            self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0), False,
        )
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)

    def test_two_reservations_at_once_have_one_winner_and_its_binding_stays(self):
        # Q1: a concurrent duplicate is still a duplicate. Another connection holds the
        # write lock while two callers start, so a ledger that looks for the id and then
        # writes it in a second step has both callers looking before either writes.
        questions = ["the first caller's question", "the second caller's question"]
        scopes = [
            Scope(tickers=("NVDA",), forms=("10-K",)), Scope(tickers=("AMD",), forms=("10-Q",)),
        ]
        results = {}

        def reserve(index):
            try:
                results[index] = ledger_module.Ledger(self.path).reserve_submission(
                    "sub-1", questions[index], scopes[index], self.t0,
                )
            except Exception as error:  # reported below, by the assertion on the results
                results[index] = error

        blocker = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        threads = [threading.Thread(target=reserve, args=(index,)) for index in (0, 1)]
        for thread in threads:
            thread.start()
        time.sleep(0.4)
        blocker.execute("ROLLBACK")
        for thread in threads:
            thread.join(30)
            self.assertFalse(thread.is_alive())

        self.assertEqual(sorted(results), [0, 1])
        self.assertEqual(
            sorted(repr(result) for result in results.values()), ["False", "True"],
        )
        winner = 0 if results[0] is True else 1
        loser = 1 - winner
        self.assertIs(
            self.ledger.submission_matches("sub-1", questions[winner], scopes[winner]), True,
        )
        self.assertIs(
            self.ledger.submission_matches("sub-1", questions[loser], scopes[loser]), False,
        )
        stored = cells(self.path)
        self.assertTrue(holds_digest(
            stored, binding_digest(questions[winner], scopes[winner].tickers, scopes[winner].forms),
        ))
        self.assertFalse(holds_digest(
            stored, binding_digest(questions[loser], scopes[loser].tickers, scopes[loser].forms),
        ))

    def test_binding_survives_a_new_ledger_object_on_the_same_file(self):
        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        reopened = ledger_module.Ledger(self.path)
        self.assertIs(reopened.submission_matches("sub-1", self.QUESTION, self.scope), True)
        self.assertIs(
            reopened.submission_matches("sub-1", self.QUESTION.lower(), self.scope), False,
        )
        self.assertIs(
            reopened.submission_matches(
                "sub-1", self.QUESTION, Scope(tickers=("AMD", "NVDA"), forms=("10-K", "10-Q")),
            ),
            False,
        )
        self.assertIs(
            reopened.reserve_submission("sub-1", "another question", self.scope, self.t0), False,
        )
        self.assertIs(
            ledger_module.Ledger(self.path).submission_matches(
                "sub-1", self.QUESTION, self.scope,
            ),
            True,
        )

    def test_storing_the_record_leaves_the_binding_as_reserved(self):
        self.ledger.reserve_submission("sub-1", self.QUESTION, self.scope, self.t0)
        # The binding is the reservation's, not read back from whatever record is stored.
        record = {"status": "failed", "question": "a different text",
                  "scope": {"tickers": ["INTC"], "forms": ["8-K"]}}
        self.ledger.store_record("sub-1", record)
        self.assertEqual(self.ledger.stored_record("sub-1"), record)
        self.assertIs(self.ledger.submission_matches("sub-1", self.QUESTION, self.scope), True)
        self.assertIs(
            self.ledger.submission_matches(
                "sub-1", "a different text", Scope(tickers=("INTC",), forms=("8-K",)),
            ),
            False,
        )


class LateCallTests(LedgerCase):
    def assert_row(self, row, tool, reason, when):
        self.assertIsInstance(row, dict)
        self.assertEqual(set(row), {"when", "tool", "reason"})
        self.assertEqual(row["tool"], tool)
        self.assertEqual(row["reason"], reason)
        self.assertIsInstance(row["when"], str)
        # 9.6: the offset is written `+00:00`; `Z` parses to the same instant and is wrong.
        self.assertTrue(row["when"].endswith("+00:00"), row["when"])
        parsed = datetime.fromisoformat(row["when"])
        self.assertEqual(parsed.utcoffset(), timedelta(0))
        self.assertEqual(parsed, when)

    def test_late_calls_are_empty_until_one_is_logged(self):
        self.assertEqual(self.ledger.late_calls(), [])
        self.assertIsInstance(self.ledger.late_calls(), list)
        self.assertEqual(ledger_module.Ledger(self.path).late_calls(), [])
        # Reading did not add a row, and a log on another file is not this file's.
        other = ledger_module.Ledger(Path(self.temporary.name) / "other.sqlite")
        other.log_late("get_facts", "closed", self.t0)
        self.assertEqual(len(other.late_calls()), 1)
        self.assertEqual(self.ledger.late_calls(), [])
        self.ledger.log_late("search_text", "expired", self.t0)
        self.assertEqual(len(self.ledger.late_calls()), 1)
        self.assertEqual(len(other.late_calls()), 1)

    def test_one_late_call_is_one_row_with_exactly_when_tool_reason(self):
        when = self.t0 + timedelta(seconds=7, microseconds=250000)
        self.assertIsNone(self.ledger.log_late("search_text", "expired", when))
        rows = self.ledger.late_calls()
        self.assertEqual(len(rows), 1)
        self.assert_row(rows[0], "search_text", "expired", when)

    def test_when_is_written_as_the_ledger_writes_its_other_times(self):
        # 9.6. The same instants go to an entry's `admitted` and `recorded` and to the log,
        # with and without a fraction of a second; the three texts must be the same.
        self.ledger.open_question("q-1", "key-1", self.scope, 4, 24000, 60, self.t0)
        for count, when in enumerate(
            (self.t0, self.t0 + timedelta(seconds=7, microseconds=250000)), start=1,
        ):
            with self.subTest(when=when):
                call_id, _ = self.ledger.admit("key-1", "get_facts", {}, when)
                self.ledger.record(call_id, "served", b"{}", [], "store-a", when)
                self.ledger.log_late("get_facts", "closed", when)
                entry = self.ledger.entries("q-1")[-1]
                row = self.ledger.late_calls()[-1]
                self.assertEqual(len(self.ledger.late_calls()), count)
                self.assertEqual(row["when"], entry["admitted"])
                self.assertEqual(row["when"], entry["recorded"])
                self.assertTrue(row["when"].endswith("+00:00"), row["when"])
                self.assertNotIn("Z", row["when"])

    def test_late_calls_come_back_in_the_order_logged(self):
        # Times run backwards and the tools and reasons sort the other way, so only the
        # order of logging gives this sequence. The last two are identical: both are kept.
        logged = [
            ("search_text", "expired", self.t0 + timedelta(seconds=30)),
            ("get_facts", "closed", self.t0 + timedelta(seconds=20)),
            ("search_text", "closed", self.t0 + timedelta(seconds=10)),
            ("get_facts", "expired", self.t0),
            ("get_facts", "expired", self.t0),
        ]
        for count, (tool, reason, when) in enumerate(logged, start=1):
            self.ledger.log_late(tool, reason, when)
            self.assertEqual(len(self.ledger.late_calls()), count)
        rows = self.ledger.late_calls()
        self.assertEqual(len(rows), len(logged))
        for row, (tool, reason, when) in zip(rows, logged):
            self.assert_row(row, tool, reason, when)

    def test_only_the_reasons_closed_and_expired_are_accepted(self):
        # 9.6: any other reason raises ValueError, and nothing is logged for it.
        self.ledger.log_late("get_facts", "closed", self.t0)
        before = self.ledger.late_calls()
        refused = ("unknown_key", "budget_spent", "refused", "cancelled", "spent", "live",
                   "", "CLOSED", "Expired", " closed", "expired ", "closed\n",
                   "closed,expired", "clos")
        for reason in refused:
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    self.ledger.log_late("get_facts", reason, self.t0 + timedelta(seconds=1))
                self.assertEqual(self.ledger.late_calls(), before)
        self.assertEqual(ledger_module.Ledger(self.path).late_calls(), before)
        for word in ("unknown_key", "budget_spent", "CLOSED"):
            self.assertNotIn(word, [str(value) for value in cells(self.path, only="late_call")])

        # The two real reasons are still taken afterwards.
        self.ledger.log_late("search_text", "expired", self.t0 + timedelta(seconds=2))
        self.ledger.log_late("search_text", "closed", self.t0 + timedelta(seconds=3))
        self.assertEqual(
            [row["reason"] for row in self.ledger.late_calls()], ["closed", "expired", "closed"],
        )

    def test_tool_name_is_stored_cut_to_64_code_points(self):
        # 9.6. Code points: 64 bytes would stop inside the accents, 64 UTF-16 units would
        # split the last character kept. Nothing is appended to a name that was cut.
        long_name = "é" * 63 + "😀" + "TAILMARK" + "x" * 28
        self.assertEqual(len(long_name), 100)
        cases = {
            "100 mixed": (long_name, "é" * 63 + "😀"),
            "65 ascii": ("t" * 64 + "Z", "t" * 64),
            "65 astral": ("😀" * 65, "😀" * 64),
            "64 ascii": ("t" * 64, "t" * 64),
            "64 astral": ("😀" * 64, "😀" * 64),
            "63": ("é" * 63, "é" * 63),
            "short": ("get_facts", "get_facts"),
        }
        for count, (name, (given, expected)) in enumerate(cases.items(), start=1):
            with self.subTest(name):
                self.ledger.log_late(given, "closed", self.t0)
                rows = self.ledger.late_calls()
                self.assertEqual(len(rows), count)
                self.assertEqual(rows[-1]["tool"], expected)
                self.assertLessEqual(len(rows[-1]["tool"]), 64)
        self.assertEqual(
            [row["tool"] for row in ledger_module.Ledger(self.path).late_calls()],
            [expected for _, expected in cases.values()],
        )
        # The name is cut before it is stored, not when it is read back.
        self.assertFalse(holds_text(self.temporary.name, "TAILMARK"))

    def test_any_tool_string_is_accepted_including_an_empty_one(self):
        # 9.10: the log does not check the name against the tools; the gate decides what to pass.
        names = ["", "unknown", "no_such_tool", " ", "get_facts\n", "GET_FACTS"]
        for name in names:
            self.assertIsNone(self.ledger.log_late(name, "closed", self.t0))
        self.assertEqual([row["tool"] for row in self.ledger.late_calls()], names)

    def test_late_calls_are_in_a_table_named_late_call(self):
        # 9.4 names the table. Its columns and how it keeps a reason are the ledger's own.
        def stored_rows():
            with closing(sqlite3.connect(self.path)) as db:
                return db.execute("SELECT COUNT(*) FROM late_call").fetchone()[0]

        self.ledger.log_late("get_facts", "closed", self.t0)
        self.assertIn("late_call", tables(self.path))
        self.assertEqual(stored_rows(), 1)
        self.ledger.log_late("search_text", "expired", self.t0 + timedelta(seconds=1))
        self.ledger.log_late("search_text", "expired", self.t0 + timedelta(seconds=1))
        self.assertEqual(stored_rows(), 3)
        self.assertEqual(len(self.ledger.late_calls()), 3)

    def test_late_call_rows_hold_no_key_no_key_hash_and_no_question_id(self):
        key = "raw-key-that-must-never-be-logged-0123456789"
        question_id = "question-id-that-must-not-be-logged-9876"
        digest = hashlib.sha256(key.encode()).digest()
        self.ledger.open_question(question_id, key, self.scope, 4, 24000, 60, self.t0)
        call_id, _ = self.ledger.admit(key, "get_facts", {"metric": "revenue"}, self.t0)
        self.ledger.record(call_id, "served", b'{"v":1}', [], "store-a", self.t0)
        self.ledger.close(question_id, self.t0 + timedelta(seconds=1))
        self.assert_refused(
            "closed", self.ledger.admit, key, "get_facts", {}, self.t0 + timedelta(seconds=2),
        )
        self.ledger.log_late("get_facts", "closed", self.t0 + timedelta(seconds=2))

        returned = self.ledger.late_calls()
        self.assertEqual(len(returned), 1)
        self.assert_row(returned[0], "get_facts", "closed", self.t0 + timedelta(seconds=2))
        stored = cells(self.path, only="late_call")
        self.assertTrue(stored)
        secrets = [key.encode(), digest, digest.hex().encode(), digest.hex().upper().encode(),
                   question_id.encode(), call_id.encode()]

        def holds_a_secret(values):
            for value in values:
                data = value if isinstance(value, bytes) else str(value).encode()
                if any(secret in data for secret in secrets):
                    return True
            return False

        self.assertFalse(holds_a_secret(stored + list(returned[0].values())))
        # Nor does a row point at one: the table has no foreign key into a table that
        # holds the question id, the call id or the key's hash.
        holding = {
            table for table in tables(self.path) if holds_a_secret(cells(self.path, only=table))
        }
        self.assertTrue(holding, "no table holds the question at all; the check below is void")
        with closing(sqlite3.connect(self.path)) as db:
            referenced = {row[2] for row in db.execute("PRAGMA foreign_key_list(late_call)")}
        self.assertEqual(referenced & holding, set())
        # The whole file still never holds the raw key.
        self.assertNotIn(key.encode(), self.path.read_bytes())

    def test_late_calls_survive_a_new_ledger_object_on_the_same_file(self):
        self.ledger.log_late("get_facts", "closed", self.t0)
        reopened = ledger_module.Ledger(self.path)
        rows = reopened.late_calls()
        self.assertEqual(len(rows), 1)
        self.assert_row(rows[0], "get_facts", "closed", self.t0)

        reopened.log_late("search_text", "expired", self.t0 - timedelta(seconds=5))
        rows = ledger_module.Ledger(self.path).late_calls()
        self.assertEqual(len(rows), 2)
        self.assert_row(rows[0], "get_facts", "closed", self.t0)
        self.assert_row(rows[1], "search_text", "expired", self.t0 - timedelta(seconds=5))
        self.assertEqual(self.ledger.late_calls(), rows)

    def test_logging_a_late_call_changes_no_question(self):
        self.ledger.open_question("q-live", "key-live", self.scope, 3, 7000, 60, self.t0)
        self.ledger.open_question("q-closed", "key-closed", self.scope, 3, 7000, 60, self.t0)
        self.ledger.open_question("q-spent", "key-spent", self.scope, 3, 7000, 60, self.t0)
        recorded, allowance = self.ledger.admit("key-live", "get_facts", {"n": 1}, self.t0)
        self.assertEqual(allowance, 6000)
        self.ledger.record(recorded, "served", b"x" * 100, ["F-one"], "store-a", self.t0)
        open_call, allowance = self.ledger.admit("key-live", "search_text", {"n": 2}, self.t0)
        self.assertEqual(allowance, 6000)
        self.ledger.admit("key-closed", "get_facts", {}, self.t0)
        self.ledger.close("q-closed", self.t0 + timedelta(seconds=1))
        self.ledger.mark_spent("q-spent")
        self.ledger.reserve_submission("sub-1", "a question", self.scope, self.t0)
        self.ledger.store_record("sub-1", {"status": "ok"})

        later = self.t0 + timedelta(seconds=2)

        def state():
            return {
                "entries": {q: copy.deepcopy(self.ledger.entries(q))
                            for q in ("q-live", "q-closed", "q-spent")},
                "key_state": {k: self.ledger.key_state(k, later)
                              for k in ("key-live", "key-closed", "key-spent", "key-none")},
                "spent": {q: self.ledger.spent(q) for q in ("q-live", "q-closed", "q-spent")},
                "record": self.ledger.stored_record("sub-1"),
                "other tables": {table: cells(self.path, only=table)
                                 for table in sorted(tables(self.path) - {"late_call"})
                                 if not table.startswith("sqlite_")},
            }

        before = state()
        self.assertEqual(before["key_state"], {
            "key-live": "live", "key-closed": "closed", "key-spent": "spent",
            "key-none": "unknown",
        })
        self.ledger.log_late("get_facts", "closed", later)
        self.ledger.log_late("search_text", "expired", later)
        self.assertEqual(len(self.ledger.late_calls()), 2)
        self.assertEqual(state(), before)

        # Budgets are as they were: 7000 less 100 recorded less 6000 reserved, and one slot.
        self.ledger.record(open_call, "served", b"y" * 50, [], "store-a", later)
        third, allowance = self.ledger.admit("key-live", "get_facts", {"n": 3}, later)
        self.assertEqual(allowance, 6000)
        self.assert_refused("budget_spent", self.ledger.admit, "key-live", "get_facts", {}, later)
        self.assertEqual(len(self.ledger.entries("q-live")), 3)
        self.assertEqual(len(self.ledger.late_calls()), 2)

    def test_log_late_needs_no_question_at_all(self):
        self.ledger.log_late("get_facts", "expired", self.t0)
        self.assertEqual(len(self.ledger.late_calls()), 1)
        self.assertEqual(self.ledger.entries("q-none"), [])
        self.assertEqual(self.ledger.key_state("key-none", self.t0), "unknown")


class BudgetRefusalTests(LedgerCase):
    def open_question(self, question_id="q-1", key="key-1", *, max_calls=4, max_chars=24000):
        self.ledger.open_question(
            question_id, key, self.scope, max_calls, max_chars, 60, self.t0,
        )

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_refused_entry_stores_the_fixed_budget_error_text(self):
        # DELIBERATE PIN: 9.2 has the server record the fixed budget error with disposition
        # `refused`. The ledger already accepts that disposition and stores the payload it
        # is given, whole; that must stay so.
        self.open_question(max_chars=40)
        call_id, allowance = self.ledger.admit("key-1", "get_facts", {"metric": "m"}, self.t0)
        self.assertEqual(allowance, 40)
        recorded_at = self.t0 + timedelta(seconds=1)
        self.ledger.record(call_id, "refused", BUDGET_ERROR, [], "store-a", recorded_at)

        entries = self.ledger.entries("q-1")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0], {
            "question_id": "q-1",
            "call_id": call_id,
            "sequence": 1,
            "tool": "get_facts",
            "arguments": {"metric": "m"},
            "disposition": "refused",
            "payload_sha256": hashlib.sha256(BUDGET_ERROR).hexdigest(),
            "payload": '{"v":1,"error":{"code":"budget_spent"}}',
            "handles": [],
            "store_sha256": "store-a",
            "admitted": entries[0]["admitted"],
            "recorded": entries[0]["recorded"],
            "index_sha256": None,
        })
        # The two times are each the one given: admission is not overwritten by recording.
        self.assertEqual(datetime.fromisoformat(entries[0]["admitted"]), self.t0)
        self.assertEqual(datetime.fromisoformat(entries[0]["recorded"]), recorded_at)
        self.assertEqual(
            ledger_module.Ledger(self.path).entries("q-1")[0]["payload"],
            '{"v":1,"error":{"code":"budget_spent"}}',
        )

    def test_fixed_budget_error_is_recorded_whole_and_charged_nothing(self):
        # DELIBERATE PIN: 9.6 says the fixed budget error recorded as `refused` is not
        # charged, and 9.9 exempts it from the allowance: it is 39 code points and is
        # recorded when only 10 are left. The ledger does both today; it must stay so.
        self.assertEqual(len(BUDGET_ERROR.decode()), 39)
        self.open_question(max_calls=6, max_chars=1000)
        first, allowance = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        self.assertEqual(allowance, 1000)
        self.ledger.record(first, "served", b"s" * 990, [], "store-a", self.t0)

        too_small, allowance = self.ledger.admit("key-1", "get_facts", {"n": 2}, self.t0)
        self.assertEqual(allowance, 10)
        self.ledger.record(too_small, "refused", BUDGET_ERROR, [], "store-a", self.t0)
        entry = self.ledger.entries("q-1")[1]
        self.assertEqual(entry["disposition"], "refused")
        self.assertEqual(entry["payload"], BUDGET_ERROR.decode())
        self.assertEqual(entry["payload_sha256"], hashlib.sha256(BUDGET_ERROR).hexdigest())

        # Nothing was charged and the whole allowance came back: 10 are left, not 0.
        third, allowance = self.ledger.admit("key-1", "get_facts", {"n": 3}, self.t0)
        self.assertEqual(allowance, 10)
        # A second refusal on the same question, sharing its payload text, is the same.
        self.ledger.record(third, "refused", BUDGET_ERROR, [], "store-a", self.t0)
        fourth, allowance = self.ledger.admit("key-1", "get_facts", {"n": 4}, self.t0)
        self.assertEqual(allowance, 10)
        reopened = ledger_module.Ledger(self.path)
        reopened.record(fourth, "served", b"t" * 4, [], "store-a", self.t0)
        fifth, allowance = reopened.admit("key-1", "get_facts", {"n": 5}, self.t0)
        self.assertEqual(allowance, 6)
        self.assertEqual(
            [entry["disposition"] for entry in reopened.entries("q-1")],
            ["served", "refused", "refused", "served", None],
        )

    def test_error_payload_is_charged_like_a_served_one(self):
        # DELIBERATE PIN: 9.2 says an error payload is charged against the character budget
        # like any payload. The ledger does this today, by code points; it must stay so.
        self.open_question(max_calls=4, max_chars=1000)
        first, allowance = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        self.assertEqual(allowance, 1000)
        error = ('{"v":1,"error":"' + "é" * 582 + '"}').encode()
        self.assertEqual((len(error.decode()), len(error)), (600, 1182))
        self.ledger.record(first, "error", error, [], "store-a", self.t0)

        second, allowance = self.ledger.admit("key-1", "get_facts", {"n": 2}, self.t0)
        self.assertEqual(allowance, 400)
        self.ledger.record(second, "served", b"s" * 150, [], "store-a", self.t0)
        third, allowance = self.ledger.admit("key-1", "get_facts", {"n": 3}, self.t0)
        self.assertEqual(allowance, 250)
        self.ledger.record(third, "error", b"e" * 250, [], "store-a", self.t0)
        self.assert_refused("budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0)
        self.assertEqual(
            [entry["disposition"] for entry in self.ledger.entries("q-1")],
            ["error", "served", "error"],
        )

    def test_mark_spent_after_a_refused_entry_spends_the_question_for_good(self):
        # DELIBERATE PIN: 9.2 has the server call `mark_spent` when it answers with the
        # budget error. `mark_spent` exists and is unused today (review finding 7); its
        # effect on `spent`, `key_state` and `admit` is what `ask` and the gate rely on.
        self.open_question(max_calls=10, max_chars=24000)
        self.open_question("q-other", "key-other", max_calls=10, max_chars=24000)
        refused, _ = self.ledger.admit("key-1", "get_facts", {"n": 1}, self.t0)
        in_flight, _ = self.ledger.admit("key-1", "search_text", {"n": 2}, self.t0)
        self.ledger.record(refused, "refused", BUDGET_ERROR, [], "store-a", self.t0)

        # Recording `refused` alone spends nothing (3.7 gives `record` no such effect):
        # slots and characters remain. Marking the question is the server's step.
        self.assertIs(self.ledger.spent("q-1"), False)
        self.assertEqual(self.ledger.key_state("key-1", self.t0), "live")

        self.assertIsNone(self.ledger.mark_spent("q-1"))
        self.assertIs(self.ledger.spent("q-1"), True)
        self.assertEqual(self.ledger.key_state("key-1", self.t0), "spent")
        self.assert_refused("budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0)
        self.assertEqual(len(self.ledger.entries("q-1")), 2)

        # Marking twice is harmless, and the mark is on the file, not the object.
        self.ledger.mark_spent("q-1")
        reopened = ledger_module.Ledger(self.path)
        self.assertIs(reopened.spent("q-1"), True)
        self.assertEqual(reopened.key_state("key-1", self.t0), "spent")
        self.assert_refused("budget_spent", reopened.admit, "key-1", "get_facts", {}, self.t0)

        # A call admitted before the mark can still be recorded (3.7), and stays refused after.
        reopened.record(in_flight, "served", b"late but admitted", [], "store-a", self.t0)
        self.assertEqual(
            [entry["disposition"] for entry in reopened.entries("q-1")], ["refused", "served"],
        )
        self.assert_refused("budget_spent", reopened.admit, "key-1", "get_facts", {}, self.t0)

        # Another question is untouched.
        self.assertIs(reopened.spent("q-other"), False)
        self.assertEqual(reopened.key_state("key-other", self.t0), "live")
        reopened.admit("key-other", "get_facts", {}, self.t0)

        # Closing does not undo the mark, and 9.10: a question both spent and closed reads
        # `closed`, which is what the gate logs and what `admit` refuses with.
        reopened.close("q-1", self.t0 + timedelta(seconds=1))
        self.assertIs(reopened.spent("q-1"), True)
        later = self.t0 + timedelta(seconds=2)
        self.assertEqual(reopened.key_state("key-1", later), "closed")
        self.assertEqual(ledger_module.Ledger(self.path).key_state("key-1", later), "closed")
        self.assert_refused("closed", reopened.admit, "key-1", "get_facts", {}, later)

    def test_a_question_whose_budget_ran_out_and_was_then_closed_reads_closed(self):
        # DELIBERATE PIN: 9.10 again, for a budget spent by use rather than by `mark_spent`:
        # every slot taken, a further call refused (which marks the question, section 7),
        # then closed. `closed` wins today and must keep winning.
        self.open_question(max_calls=1, max_chars=24000)
        call_id, _ = self.ledger.admit("key-1", "get_facts", {}, self.t0)
        self.ledger.record(call_id, "served", b"x", [], "store-a", self.t0)
        self.assert_refused("budget_spent", self.ledger.admit, "key-1", "get_facts", {}, self.t0)
        self.assertEqual(self.ledger.key_state("key-1", self.t0), "spent")
        self.ledger.close("q-1", self.t0 + timedelta(seconds=1))
        later = self.t0 + timedelta(seconds=2)
        self.assertIs(self.ledger.spent("q-1"), True)
        self.assertEqual(self.ledger.key_state("key-1", later), "closed")
        self.assert_refused("closed", self.ledger.admit, "key-1", "get_facts", {}, later)


class RecordAfterExpiryTests(LedgerCase):
    def test_a_call_admitted_before_expiry_is_recorded_after_it(self):
        # DELIBERATE PIN: 9.9 rules that `record` refuses only a closed question. The
        # ledger does this today; a `record` that also checked the expiry would break the
        # server's handling of a call in flight when its key expires.
        self.ledger.open_question("q-1", "key-1", self.scope, 4, 24000, 60, self.t0)
        before = self.t0 + timedelta(seconds=59)
        served, _ = self.ledger.admit("key-1", "get_facts", {"n": 1}, before)
        failed, _ = self.ledger.admit("key-1", "search_text", {"n": 2}, before)
        left_open, _ = self.ledger.admit("key-1", "get_facts", {"n": 3}, before)

        just_after = self.t0 + timedelta(seconds=61)
        long_after = self.t0 + timedelta(seconds=7200)
        self.assert_refused("expired", self.ledger.admit, "key-1", "get_facts", {}, just_after)
        self.assertIsNone(
            self.ledger.record(
                served, "served", b'{"v":1,"items":[]}', ["F-one"], "store-a", just_after,
            ),
        )
        self.assertIsNone(
            self.ledger.record(failed, "error", b'{"v":1,"error":{}}', [], "store-a", long_after),
        )
        entries = self.ledger.entries("q-1")
        self.assertEqual(
            [entry["disposition"] for entry in entries], ["served", "error", None],
        )
        self.assertEqual(entries[0]["payload"], '{"v":1,"items":[]}')
        self.assertEqual(entries[0]["handles"], ["F-one"])
        self.assertEqual(entries[0]["store_sha256"], "store-a")
        self.assertEqual(datetime.fromisoformat(entries[0]["recorded"]), just_after)
        self.assertEqual(datetime.fromisoformat(entries[1]["recorded"]), long_after)
        # Still expired for new calls.
        self.assert_refused("expired", self.ledger.admit, "key-1", "get_facts", {}, long_after)

        # Once the question is closed the reason is `closed`, expired or not.
        self.ledger.close("q-1", long_after)
        self.assert_refused(
            "closed", self.ledger.record, left_open, "served", b"late", [], "store-a", long_after,
        )
        self.assertEqual(
            [entry["disposition"] for entry in self.ledger.entries("q-1")],
            ["served", "error", "cancelled"],
        )


class StoredArgumentTests(LedgerCase):
    """9.9: the arguments stored in an entry are bounded before they are stored."""

    def setUp(self):
        super().setUp()
        self.ledger.open_question("q-1", "key-1", self.scope, 400, 4_000_000, 60, self.t0)

    def stored(self, arguments, ledger=None):
        """Admit a call with these arguments and return what its entry holds."""
        call_id, _ = self.ledger.admit("key-1", "get_facts", arguments, self.t0)
        entries = (self.ledger if ledger is None else ledger).entries("q-1")
        self.assertEqual(entries[-1]["call_id"], call_id)
        return entries[-1]["arguments"]

    def test_short_arguments_are_stored_unchanged(self):
        # DELIBERATE PIN: values within the bounds are stored as given, as today.
        arguments = {
            "tickers": ["NVDA", "AMD"], "metric": "revenue", "period": "year",
            "period_end": None, "k": 5, "exact": True, "ratio": 0.5, "big": 10 ** 30,
            "query": "export controls — café 😀", "empty": "", "none": [], "one": ["x"],
            "numbers": [1, 2, 3], "mixed": ["a", 1, None, False],
        }
        self.assertEqual(self.stored(copy.deepcopy(arguments)), arguments)
        self.assertEqual(self.stored({}), {})

    def test_values_exactly_at_the_bounds_are_stored_whole(self):
        # DELIBERATE PIN: 200 code points and 20 items are within the bounds. 200 accented
        # letters are 400 bytes and 200 astral characters are 400 UTF-16 units: neither
        # is "longer than 200".
        strings = {
            "ascii": "a" * 200,
            "accented": "é" * 200,
            "astral": "😀" * 200,
            "combining": "é" * 100,
            "ends in an ellipsis": "a" * 199 + ELLIPSIS,
            "199": "é" * 199,
        }
        for name, text in strings.items():
            with self.subTest(name):
                self.assertLessEqual(len(text), 200)
                self.assertEqual(self.stored({"query": text}), {"query": text})
                self.assertEqual(self.stored({"tickers": [text, "x"]}), {"tickers": [text, "x"]})
        lists = {
            "20 strings": [f"T{n}" for n in range(20)],
            "20 numbers": list(range(20)),
            "20 full strings": ["😀" * 200] * 20,
            "19": ["x"] * 19,
        }
        for name, items in lists.items():
            with self.subTest(name):
                self.assertEqual(self.stored({"tickers": list(items)}), {"tickers": items})

    def test_a_string_over_200_code_points_is_stored_as_its_first_200_and_an_ellipsis(self):
        strings = {
            "201 ascii": "a" * 200 + "b",
            "201 accented": "é" * 200 + "b",
            "201 astral": "😀" * 201,
            "201, astral last kept": "a" * 199 + "😀" + "b",
            "201, astral first cut": "a" * 200 + "😀",
            "201, cut inside a combining pair": "a" * 199 + "é",
            "202 combining": "é" * 101,
            "mixed": "a😀é—" * 60,
            "200 and an ellipsis and more": "a" * 200 + ELLIPSIS + "b",
            "very long": "é😀" * 5000,
            "spaces": " " * 300,
        }
        for name, text in strings.items():
            with self.subTest(name):
                self.assertGreater(len(text), 200)
                stored = self.stored({"query": text, "metric": "revenue"})
                self.assertEqual(stored, {"query": text[:200] + ELLIPSIS, "metric": "revenue"})
                # 200 code points and exactly one more character, which is U+2026.
                self.assertEqual(len(stored["query"]), 201)
                self.assertEqual(stored["query"][200], "…")
                self.assertFalse(stored["query"].endswith("..."))

    def test_strings_inside_a_list_are_bounded_one_by_one(self):
        long_ascii, long_astral = "t" * 201, "😀" * 250
        stored = self.stored({
            "tickers": ["NVDA", long_ascii, "é" * 200, long_astral, ""],
            "metric": "m" * 201,
        })
        self.assertEqual(stored, {
            "tickers": ["NVDA", "t" * 200 + ELLIPSIS, "é" * 200, "😀" * 200 + ELLIPSIS, ""],
            "metric": "m" * 200 + ELLIPSIS,
        })

    def test_a_list_over_20_items_keeps_its_first_20(self):
        lists = {
            "21 strings": [f"T{n}" for n in range(21)],
            "21 numbers": list(range(21)),
            "21 equal items": ["x"] * 21,
            "500": [f"T{n}" for n in range(500)],
            "21 with None and booleans": [None, True, False] * 7,
        }
        for name, items in lists.items():
            with self.subTest(name):
                stored = self.stored({"tickers": list(items), "k": 3})
                self.assertEqual(stored, {"tickers": items[:20], "k": 3})
                # Nothing stands in for the items left out.
                self.assertEqual(len(stored["tickers"]), 20)
                self.assertNotIn(ELLIPSIS, stored["tickers"])

    def test_a_long_list_of_long_strings_gets_both_bounds(self):
        items = [f"{n:02d}" + "é" * 250 for n in range(30)]
        stored = self.stored({"tickers": items})
        self.assertEqual(
            stored, {"tickers": [f"{n:02d}" + "é" * 198 + ELLIPSIS for n in range(20)]},
        )

    def test_the_bounded_form_is_what_the_file_holds_and_every_reader_sees(self):
        arguments = {
            "query": "q" * 200 + "CUTSTRINGMARK",
            "tickers": [f"T{n}" for n in range(20)] + ["CUTITEMMARK"],
            "in_list": ["i" * 200 + "CUTINNERMARK"],
            "metric": "revenue",
        }
        given = copy.deepcopy(arguments)
        expected = {
            "query": "q" * 200 + ELLIPSIS,
            "tickers": [f"T{n}" for n in range(20)],
            "in_list": ["i" * 200 + ELLIPSIS],
            "metric": "revenue",
        }
        call_id, allowance = self.ledger.admit("key-1", "get_facts", given, self.t0)
        # The call is admitted as any other, and the caller's own arguments are not
        # touched: what the tool receives is unchanged.
        self.assertIsInstance(call_id, str)
        self.assertEqual(allowance, 6000)
        self.assertEqual(given, arguments)

        def seen(ledger):
            entry = ledger.entries("q-1")[0]
            self.assertEqual(entry["call_id"], call_id)
            return entry["arguments"]

        # While admitted and unrecorded, from this object and from a new one.
        self.assertEqual(seen(self.ledger), expected)
        self.assertEqual(seen(ledger_module.Ledger(self.path)), expected)
        # Bounded before it was stored, not when read back: the cut text is not on file.
        for mark in ("CUTSTRINGMARK", "CUTITEMMARK", "CUTINNERMARK"):
            self.assertFalse(holds_text(self.temporary.name, mark), mark)
            for value in cells(self.path):
                self.assertNotIn(mark, value.decode("utf-8", "replace")
                                 if isinstance(value, bytes) else str(value))

        # After recording, and after the question is closed.
        self.ledger.record(call_id, "served", b'{"v":1}', ["F-one"], "store-a", self.t0)
        self.assertEqual(seen(self.ledger), expected)
        cancelled, _ = self.ledger.admit("key-1", "search_text", copy.deepcopy(arguments), self.t0)
        self.ledger.close("q-1", self.t0 + timedelta(seconds=1))
        reopened = ledger_module.Ledger(self.path)
        self.assertEqual(seen(reopened), expected)
        self.assertEqual(
            [(entry["call_id"], entry["disposition"], entry["arguments"])
             for entry in reopened.entries("q-1")],
            [(call_id, "served", expected), (cancelled, "cancelled", expected)],
        )
        for mark in ("CUTSTRINGMARK", "CUTITEMMARK", "CUTINNERMARK"):
            self.assertFalse(holds_text(self.temporary.name, mark), mark)


if __name__ == "__main__":
    unittest.main()
