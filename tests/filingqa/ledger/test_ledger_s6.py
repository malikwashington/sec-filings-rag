"""S6 C3, LG12 and LG13. The tool server and asker share a SQLite ledger file."""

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
from tests.support.s1b import canonical_text  # noqa: E402


NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
SCOPE = Scope(("AMD",), ("10-K",))
ENTRY_KEYS = {
    "question_id", "call_id", "sequence", "tool", "arguments", "disposition",
    "payload_sha256", "payload", "handles", "store_sha256", "admitted", "recorded",
    "index_sha256", "server_setup",
}


def setup_with(code):
    # Unsorted nested keys and non-ASCII text distinguish canonical JSON on disk.
    return {
        "search": {
            "rrf_k": 10, "near_share": 0.6, "depth": 100, "period_window": 50,
            "read_period": False, "drop_names": True, "keep": "latest",
            "mode": "all", "collapse": "none",
        },
        "metrics_sha256": None,
        "index_sha256": None,
        "errors": {"metrics_sha256": "could not read métriques.json"},
        "embedder": None,
        "code_sha256": code * 64,
    }


def indexed_setup():
    return dict(setup_with("a"), metrics_sha256="d" * 64, index_sha256="e" * 64,
                embedder="test-embedder", errors={})


def stored_note(path, call):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT typeof(server_setup), server_setup FROM calls WHERE call_id = ?",
                          (call,)).fetchone()


class LedgerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.sqlite"
        self.ledger = Ledger(self.path)
        self.open_question("q1")

    def open_question(self, question):
        self.ledger.open_question(question, "key-" + question, SCOPE, 8, 48000, 300, NOW)

    def admit(self, question="q1"):
        call_id, _ = self.ledger.admit("key-" + question, "search_text", {"query": "revenue"}, NOW)
        return call_id


class LedgerCompatibilityTests(LedgerCase):
    def test_record_parameters(self):
        """DELIBERATE PIN. G5 keeps the positional and keyword API used by the tool server."""
        parameters = inspect.signature(Ledger.record).parameters
        self.assertEqual(list(parameters), [
            "self", "call_id", "disposition", "payload", "handles", "store_sha256", "now", "index_sha256",
        ])
        for p in parameters.values():
            self.assertIs(p.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, p.name)
            self.assertIs(p.default, None if p.name == "index_sha256" else inspect.Parameter.empty, p.name)

    def test_entry_keys(self):
        """DELIBERATE PIN. G5 keeps the thirteen keys, plus the server_setup note, exposed to record builders."""
        call = self.admit()
        self.ledger.record(call, "served", b"{}", [], "s", NOW, index_sha256="i")
        entry, = self.ledger.entries("q1")
        self.assertEqual(set(entry), ENTRY_KEYS)


class SetupStorageTests(LedgerCase):
    def test_setup_method_parameters(self):
        for method, names in ((Ledger.note_server_setup, ["self", "call_id", "setup"]),
                              (Ledger.server_setups, ["self", "question_id"])):
            with self.subTest(method=method.__name__):
                parameters = inspect.signature(method).parameters
                self.assertEqual(list(parameters), names)
                for p in parameters.values():
                    self.assertIs(p.default, inspect.Parameter.empty, p.name)
                    self.assertIs(p.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, p.name)

    def test_new_column(self):
        with closing(sqlite3.connect(self.path)) as db:
            types = {row[1]: row[2].upper() for row in db.execute("PRAGMA table_info(calls)")}
        self.assertEqual(types.get("server_setup"), "TEXT")

    def test_canonical_text(self):
        call = self.admit()
        setup = setup_with("a")
        before = self.ledger.entries("q1")
        self.assertIsNone(self.ledger.note_server_setup(call_id=call, setup=setup))
        self.assertEqual(stored_note(self.path, call), ("text", canonical_text(setup)))
        # The note now shows in the entry as the parsed setup; nothing else about it changes.
        after = self.ledger.entries("q1")
        self.assertEqual(after[0]["server_setup"], setup)
        self.assertEqual([{**e, "server_setup": None} for e in after], before)

    def test_unknown_call(self):
        issued_call = self.admit()
        other = Ledger(self.path.with_name("other.sqlite"))
        for ledger, unknown in ((self.ledger, "absent-call"), (other, issued_call)):
            with self.subTest(call_id=unknown):
                with self.assertRaises(ValueError) as caught:
                    ledger.note_server_setup(unknown, setup_with("a"))
                self.assertEqual(caught.exception.args, ("Unknown call id",))

    def test_last_note_wins(self):
        call = self.admit()
        sibling = self.admit()
        self.ledger.note_server_setup(call, indexed_setup())
        self.ledger.note_server_setup(sibling, indexed_setup())
        replacement = setup_with("b")
        self.assertIsNone(self.ledger.note_server_setup(call, replacement))
        self.assertEqual(stored_note(self.path, call), ("text", canonical_text(replacement)))
        self.assertEqual(Ledger(self.path).server_setups("q1"), [replacement, indexed_setup()])


class SetupReadTests(LedgerCase):
    def test_no_calls(self):
        self.open_question("other")
        self.admit("other")
        self.assertEqual(self.ledger.server_setups(question_id="q1"), [])
        self.assertEqual(self.ledger.server_setups("never-opened"), [])

    def test_unreadable_stored_json_raises(self):
        call = self.admit()
        self.ledger.note_server_setup(call, setup_with("a"))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA ignore_check_constraints = ON")
            db.execute("UPDATE calls SET server_setup = ? WHERE call_id = ?", ('{"search":', call))
        # C8 and H6 use a raised read error to distinguish corruption from a missing note.
        read = self.ledger.server_setups
        with self.assertRaises(Exception):
            read("q1")

    def test_question_sequence(self):
        self.open_question("q2")
        first = self.admit()
        other = self.admit("q2")
        second = self.admit()
        third = self.admit()
        reader = Ledger(self.path)
        self.ledger.note_server_setup(third, setup_with("c"))
        self.ledger.note_server_setup(other, setup_with("b"))
        self.ledger.note_server_setup(first, indexed_setup())
        self.ledger.record(first, "served", b"{}", [], "s", NOW)
        self.assertEqual(set(self.ledger.entries("q1")[0]), ENTRY_KEYS)
        self.ledger.record(second, "served", b"{}", [], "s", NOW)
        self.assertEqual(stored_note(self.path, second), ("null", None))
        self.ledger.close("q1", NOW)
        # Give SQLite an index that can deliver the same rows in reverse sequence.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE INDEX reverse_calls ON calls(question_id, sequence DESC, server_setup)")
        self.assertEqual(reader.server_setups("q1"), [indexed_setup(), None, setup_with("c")])
        self.assertEqual(reader.server_setups("q2"), [setup_with("b")])

    def test_repeated_values_keep_one_slot_per_call(self):
        for _ in range(2):
            self.ledger.note_server_setup(self.admit(), setup_with("a"))
        self.assertEqual(self.ledger.server_setups("q1"), [setup_with("a"), setup_with("a")])


class SetupMigrationTests(LedgerCase):
    # The on-disk schema just before LG12, including the earlier ledger migrations.
    OLD_SCHEMA = """
        CREATE TABLE questions (
            question_id TEXT PRIMARY KEY NOT NULL, key_hash TEXT NOT NULL UNIQUE,
            scope TEXT NOT NULL, max_calls INTEGER NOT NULL, max_chars INTEGER NOT NULL,
            expires_at TEXT NOT NULL, closed_at TEXT
        );
        CREATE TABLE calls (
            call_id TEXT PRIMARY KEY NOT NULL, question_id TEXT NOT NULL REFERENCES questions(question_id),
            sequence INTEGER NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
            allowance INTEGER NOT NULL, disposition TEXT, payload_sha256 TEXT REFERENCES payloads(payload_sha256),
            handles TEXT, store_sha256 TEXT, admitted TEXT NOT NULL, recorded TEXT, index_sha256 TEXT,
            UNIQUE (question_id, sequence)
        );
        CREATE TABLE payloads (payload_sha256 TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE submissions (submission_id TEXT PRIMARY KEY NOT NULL, record TEXT, binding_sha256 TEXT);
        CREATE TABLE spent_questions (question_id TEXT PRIMARY KEY NOT NULL);
        CREATE TABLE late_call (sequence INTEGER PRIMARY KEY, "when" TEXT NOT NULL,
                                tool TEXT NOT NULL, reason TEXT NOT NULL);
    """

    def test_old_rows_and_entries_survive_open(self):
        served = self.admit()
        self.ledger.record(served, "served", b'{"n":1}', ["F1"], "s", NOW, index_sha256="i")
        pending = self.admit()
        self.open_question("q2")
        self.admit("q2")
        self.ledger.close("q2", NOW)
        self.ledger.mark_spent("q1")
        self.ledger.log_late("search_text", "closed", NOW)
        self.ledger.reserve_submission("sub", "What changed?", SCOPE, NOW)
        self.ledger.store_record("sub", {"status": "ok"})
        entries = {q: self.ledger.entries(q) for q in ("q1", "q2")}

        # Copy the populated rows into a separate pre-S6 file using only its columns.
        old_path = self.path.with_name("pre-s6.sqlite")
        with closing(sqlite3.connect(old_path)) as db, db:
            db.executescript(self.OLD_SCHEMA)
            db.execute("ATTACH DATABASE ? AS populated", (str(self.path),))
            tables = [row[0] for row in db.execute("SELECT name FROM main.sqlite_schema WHERE type = 'table'")]
            snapshots = {}
            for table in tables:
                columns = ", ".join(f'"{c[1]}"' for c in db.execute(f'PRAGMA main.table_info("{table}")'))
                db.execute(f'INSERT INTO main."{table}" SELECT {columns} FROM populated."{table}"')
                snapshots[table] = (columns, db.execute(f'SELECT * FROM main."{table}" ORDER BY 1').fetchall())

        reopened = Ledger(old_path)
        with closing(sqlite3.connect(old_path)) as db:
            types = {row[1]: row[2].upper() for row in db.execute("PRAGMA table_info(calls)")}
            self.assertEqual(types.get("server_setup"), "TEXT")
            for table, (columns, expected) in snapshots.items():
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f'SELECT {columns} FROM "{table}" ORDER BY 1').fetchall(),
                                     expected)
        for q, old_entries in entries.items():
            self.assertEqual(reopened.entries(q), old_entries)
            self.assertEqual(reopened.server_setups(q), [None] * len(old_entries))
        reopened.note_server_setup(pending, setup_with("c"))
        self.assertEqual(Ledger(old_path).server_setups("q1"), [None, setup_with("c")])


if __name__ == "__main__":
    unittest.main()
