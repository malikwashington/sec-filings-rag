"""S3 atom LG10: `Ledger.is_reserved(submission_id) -> bool`.

Design: design-v1-s3.md ruling I.16: True when a reservation exists for the id, whatever its
question; it never raises and changes nothing. The command line builds the asker's `reserved`
from it (I.13.1). An older ledger file is that of design-v1-s1.md 9.10: the accepted build's
schema, whose `submissions` table has no binding column.
"""
import hashlib
import inspect
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope(("NVDA", "AMD"), ("10-K", "10-Q"))
QUESTION = "What was revenue in the latest fiscal year?"
RECORD = {"record_version": 1, "question_id": "q-0123456789ab", "status": "ok", "failure": None}

# The schema of the accepted build, as tests/filingqa/ledger/test_ledger_wb.py has it.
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

ODD_IDS = [
    "", " ", "sub-1 ", "SUB-1", "sub-1\n", "sub-1\x00", "\x00", "%", "_ub-1", "sub-1' OR '1'='1",
    "sub-1; DROP TABLE submissions", "é" * 10, "\U0001F600", "x" * 100_000, "\ud800", "sub-\udfff",
]


def rows(path):
    """Every row of every table, to compare the ledger before and after."""
    with closing(sqlite3.connect(path)) as db:
        names = [name for (name,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name")]
        return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall() for name in names}


class IsReservedTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "ledger.sqlite"
        self.ledger = Ledger(self.path)

    def reserve(self, submission_id, question=QUESTION, scope=SCOPE, ledger=None):
        self.assertIs((ledger or self.ledger).reserve_submission(submission_id, question, scope, T0), True)


class IsReservedTests(IsReservedTestCase):
    def test_it_takes_the_submission_id_alone(self):
        self.assertEqual(list(inspect.signature(Ledger.is_reserved).parameters), ["self", "submission_id"])

    def test_an_unknown_id_is_not_reserved(self):
        self.assertIs(self.ledger.is_reserved("sub-1"), False)
        self.reserve("sub-1")
        self.assertIs(self.ledger.is_reserved("sub-2"), False)

    def test_a_reserved_id_is_reserved(self):
        self.reserve("sub-1")
        self.assertIs(self.ledger.is_reserved("sub-1"), True)
        self.assertIs(self.ledger.is_reserved(submission_id="sub-1"), True)

    def test_it_is_reserved_whatever_the_question_or_the_scope(self):
        """The id alone is asked: no question and no scope is given, and none is compared."""
        cases = {"sub-1": (QUESTION, SCOPE), "sub-2": ("", Scope((), ())),
                 "sub-3": ("Another question?", Scope(("MCD",), ("10-K",)))}
        for submission_id, (question, scope) in cases.items():
            self.reserve(submission_id, question, scope)
        for submission_id in cases:
            with self.subTest(submission_id=submission_id):
                self.assertIs(self.ledger.is_reserved(submission_id), True)
        self.assertIs(self.ledger.is_reserved("sub-4"), False)

    def test_it_agrees_with_reserve_submission_before_and_after(self):
        """Not reserved exactly when a reservation would succeed."""
        self.assertIs(self.ledger.is_reserved("sub-1"), False)
        self.assertIs(self.ledger.reserve_submission("sub-1", QUESTION, SCOPE, T0), True)
        self.assertIs(self.ledger.is_reserved("sub-1"), True)
        self.assertIs(self.ledger.reserve_submission("sub-1", QUESTION, SCOPE, T0), False)
        self.assertIs(self.ledger.reserve_submission("sub-1", "Another question?", SCOPE, T0), False)
        self.assertIs(self.ledger.is_reserved("sub-1"), True)

    def test_it_stays_reserved_after_its_record_is_stored(self):
        self.reserve("sub-1")
        self.assertIsNone(self.ledger.stored_record("sub-1"))
        self.assertIs(self.ledger.is_reserved("sub-1"), True)
        self.ledger.store_record("sub-1", RECORD)
        self.assertEqual(self.ledger.stored_record("sub-1"), RECORD)
        self.assertIs(self.ledger.is_reserved("sub-1"), True)
        self.assertIs(self.ledger.is_reserved("sub-2"), False)

    def test_storing_a_record_for_an_unknown_id_reserves_nothing(self):
        self.ledger.store_record("sub-9", RECORD)
        self.assertIs(self.ledger.is_reserved("sub-9"), False)

    def test_a_question_id_or_a_key_is_not_a_submission(self):
        self.ledger.open_question("q-1", "key-1", SCOPE, 4, 24000, 300, T0)
        self.reserve("sub-1")
        for other in ("q-1", "key-1", hashlib.sha256(b"key-1").hexdigest()):
            with self.subTest(other=other):
                self.assertIs(self.ledger.is_reserved(other), False)

    def test_the_id_is_matched_whole_and_exactly(self):
        self.reserve("sub-1")
        for other in ("sub-", "sub-10", "SUB-1", " sub-1", "sub-1 ", "sub-1\n", "sub-_", "sub-%", "%"):
            with self.subTest(other=other):
                self.assertIs(self.ledger.is_reserved(other), False)

    def test_an_odd_id_is_false_and_never_raises(self):
        self.reserve("sub-1")
        for submission_id in ODD_IDS:
            with self.subTest(submission_id=submission_id[:20]):
                self.assertIs(self.ledger.is_reserved(submission_id), False)
        self.assertIs(self.ledger.is_reserved("sub-1"), True)

    def test_an_odd_id_that_was_reserved_is_reserved(self):
        for submission_id in ("", "é" * 10, "\U0001F600", "sub-1' OR '1'='1", "x" * 1000):
            with self.subTest(submission_id=submission_id[:20]):
                self.reserve(submission_id)
                self.assertIs(self.ledger.is_reserved(submission_id), True)


class ChangesNothingTests(IsReservedTestCase):
    def test_the_file_and_its_rows_are_the_same_before_and_after(self):
        self.ledger.open_question("q-1", "key-1", SCOPE, 4, 24000, 300, T0)
        self.reserve("sub-1")
        self.reserve("sub-2")
        self.ledger.store_record("sub-2", RECORD)
        bytes_before, rows_before = self.path.read_bytes(), rows(self.path)
        for _ in range(3):
            for submission_id in ("sub-1", "sub-2", "sub-3", *ODD_IDS):
                self.ledger.is_reserved(submission_id)
        self.assertEqual(rows(self.path), rows_before)
        self.assertEqual(self.path.read_bytes(), bytes_before)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["ledger.sqlite"])

    def test_asking_about_an_unknown_id_does_not_reserve_it(self):
        for _ in range(3):
            self.assertIs(self.ledger.is_reserved("sub-1"), False)
        self.assertEqual(rows(self.path)["submissions"], [])
        self.assertIs(self.ledger.reserve_submission("sub-1", QUESTION, SCOPE, T0), True)
        self.assertIs(self.ledger.submission_matches("sub-1", QUESTION, SCOPE), True)

    def test_asking_does_not_change_the_binding_or_the_record(self):
        self.reserve("sub-1")
        self.ledger.store_record("sub-1", RECORD)
        for _ in range(3):
            self.ledger.is_reserved("sub-1")
        self.assertIs(self.ledger.submission_matches("sub-1", QUESTION, SCOPE), True)
        self.assertIs(self.ledger.submission_matches("sub-1", "Another question?", SCOPE), False)
        self.assertEqual(self.ledger.stored_record("sub-1"), RECORD)

    def test_asking_does_not_disturb_an_open_question(self):
        self.ledger.open_question("q-1", "key-1", SCOPE, 4, 24000, 300, T0)
        self.ledger.is_reserved("sub-1")
        self.ledger.is_reserved("q-1")
        self.assertEqual(self.ledger.key_state("key-1", T0), "live")
        self.assertIs(self.ledger.spent("q-1"), False)
        self.assertEqual(self.ledger.entries("q-1"), [])


class OtherLedgerFilesTests(IsReservedTestCase):
    def test_a_reopened_ledger_knows_the_reservations_of_the_first(self):
        self.reserve("sub-1")
        self.reserve("sub-2")
        self.ledger.store_record("sub-2", RECORD)
        reopened = Ledger(self.path)
        self.assertIs(reopened.is_reserved("sub-1"), True)
        self.assertIs(reopened.is_reserved("sub-2"), True)
        self.assertIs(reopened.is_reserved("sub-3"), False)

    def test_two_ledgers_on_one_file_see_each_others_reservations_at_once(self):
        other = Ledger(self.path)
        self.assertIs(other.is_reserved("sub-1"), False)
        self.reserve("sub-1")
        self.assertIs(other.is_reserved("sub-1"), True)
        self.reserve("sub-2", ledger=other)
        self.assertIs(self.ledger.is_reserved("sub-2"), True)

    def test_two_ledger_files_do_not_share_reservations(self):
        other = Ledger(self.folder / "other.sqlite")
        self.reserve("sub-1")
        self.assertIs(other.is_reserved("sub-1"), False)

    def test_an_older_ledger_file_keeps_its_reservations(self):
        """9.10: a reservation made before bindings existed is still a reservation, pending
        or with its record stored, although it matches no question."""
        old_path = self.folder / "old-ledger.sqlite"
        with closing(sqlite3.connect(old_path)) as db, db:
            db.executescript(OLD_SCHEMA)
            db.execute("INSERT INTO submissions (submission_id) VALUES ('sub-pending')")
            db.execute("INSERT INTO submissions (submission_id, record) VALUES ('sub-done', ?)",
                       ('{"status":"ok"}',))
        ledger = Ledger(old_path)
        self.assertIs(ledger.is_reserved("sub-pending"), True)
        self.assertIs(ledger.is_reserved("sub-done"), True)
        self.assertIs(ledger.is_reserved("sub-new"), False)
        self.assertIs(ledger.submission_matches("sub-pending", QUESTION, SCOPE), False)
        before = rows(old_path)
        ledger.is_reserved("sub-pending")
        ledger.is_reserved("sub-new")
        self.assertEqual(rows(old_path), before)
        self.reserve("sub-new", ledger=ledger)
        self.assertIs(ledger.is_reserved("sub-new"), True)
        self.assertIs(ledger.is_reserved("sub-pending"), True)

    def test_a_ledger_whose_file_was_taken_away_is_false_and_does_not_raise(self):
        self.reserve("sub-1")
        self.path.unlink()
        self.assertIs(self.ledger.is_reserved("sub-1"), False)
        self.assertFalse(self.path.exists(), "asking must not make the file")

    def test_a_ledger_whose_file_is_no_longer_a_database_is_false_and_does_not_raise(self):
        self.reserve("sub-1")
        self.path.write_bytes(b"this is not a database, " * 200)
        before = self.path.read_bytes()
        self.assertIs(self.ledger.is_reserved("sub-1"), False)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
