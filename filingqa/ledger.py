import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from filingqa import canonical
from filingqa.tools import Scope


def _submission_digest(question: str, scope: Scope) -> str:
    return hashlib.sha256(canonical([question, scope.tickers, scope.forms])).hexdigest()


def _replace_surrogates(text: str) -> str:
    return re.sub(r"[\ud800-\udfff]", "\ufffd", text)


def _stored_tool_name(tool: str) -> str:
    return _replace_surrogates(tool[:64])


def _bound_argument_scalar(value: object) -> object:
    if isinstance(value, str):
        text = _replace_surrogates(value[:200])
        return text + "…" if len(value) > 200 else text
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        try:
            text = str(value)
        except ValueError:
            return "…"
        return text[:40] + "…" if len(text) > 40 else value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return "…"


class Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS questions (
                    question_id TEXT PRIMARY KEY NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    scope TEXT NOT NULL,
                    max_calls INTEGER NOT NULL,
                    max_chars INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    closed_at TEXT,
                    per_call INTEGER NOT NULL DEFAULT 6000,
                    quota INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS calls (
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
                    index_sha256 TEXT,
                    server_setup TEXT,
                    timings TEXT,
                    UNIQUE (question_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS payloads (
                    payload_sha256 TEXT PRIMARY KEY NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS submissions (
                    submission_id TEXT PRIMARY KEY NOT NULL,
                    record TEXT,
                    binding_sha256 TEXT
                );
                CREATE TABLE IF NOT EXISTS spent_questions (
                    question_id TEXT PRIMARY KEY NOT NULL
                );
                CREATE TABLE IF NOT EXISTS late_call (
                    sequence INTEGER PRIMARY KEY,
                    "when" TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
            """)
            if not any(row[1] == "binding_sha256" for row in db.execute("PRAGMA table_info(submissions)")):
                db.execute("ALTER TABLE submissions ADD COLUMN binding_sha256 TEXT")
            if not any(row[1] == "index_sha256" for row in db.execute("PRAGMA table_info(calls)")):
                db.execute("ALTER TABLE calls ADD COLUMN index_sha256 TEXT")
            if not any(row[1] == "per_call" for row in db.execute("PRAGMA table_info(questions)")):
                db.execute("ALTER TABLE questions ADD COLUMN per_call INTEGER NOT NULL DEFAULT 6000")
            if not any(row[1] == "quota" for row in db.execute("PRAGMA table_info(questions)")):
                db.execute("ALTER TABLE questions ADD COLUMN quota INTEGER NOT NULL DEFAULT 1")
            if not any(row[1] == "server_setup" for row in db.execute("PRAGMA table_info(calls)")):
                db.execute("ALTER TABLE calls ADD COLUMN server_setup TEXT")
            if not any(row[1] == "timings" for row in db.execute("PRAGMA table_info(calls)")):
                db.execute("ALTER TABLE calls ADD COLUMN timings TEXT")
            db.commit()

    def log_late(self, tool: str, reason: str, now: datetime) -> None:
        if reason not in ("closed", "expired", "after_stop"):
            raise ValueError("Late call reason must be closed or expired")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                'INSERT INTO late_call ("when", tool, reason) VALUES (?, ?, ?)',
                (now.isoformat(), _stored_tool_name(tool), reason),
            )

    def late_calls(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute('SELECT "when", tool, reason FROM late_call ORDER BY sequence')
            ]

    def open_question(self, question_id: str, key: str, scope: Scope, max_calls: int,
                      max_chars: int, ttl_seconds: int, now: datetime, per_call: int = 6000,
                      quota: bool = True) -> None:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        scope_json = json.dumps(
            {"tickers": scope.tickers, "forms": scope.forms},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        expires_at = (now + timedelta(seconds=ttl_seconds)).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                """
                INSERT INTO questions (question_id, key_hash, scope, max_calls, max_chars, expires_at, per_call, quota)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (question_id, key_hash, scope_json, max_calls, max_chars, expires_at, per_call, quota),
            )
            if cursor.rowcount == 0:
                raise ValueError("Question id or key already exists")

    def key_state(self, key: str, now: datetime) -> str:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            question = db.execute(
                """
                SELECT q.question_id, q.max_calls, q.max_chars, q.expires_at, q.closed_at,
                       EXISTS (SELECT 1 FROM spent_questions WHERE question_id = q.question_id)
                FROM questions AS q WHERE q.key_hash = ?
                """,
                (key_hash,),
            ).fetchone()
            if question is None:
                return "unknown"
            question_id, max_calls, max_chars, expires_at, closed_at, spent = question
            if closed_at is not None:
                return "closed"
            if now >= datetime.fromisoformat(expires_at):
                return "expired"
            if spent:
                return "spent"

            # SQLite's length() stops at an embedded NUL in text.
            db.create_function("code_points", 1, len)
            slots_used, chars_used = db.execute(
                """
                SELECT COUNT(CASE WHEN c.allowance > 0 AND c.disposition IS NOT 'stopped' THEN 1 END),
                       COALESCE(SUM(
                    CASE WHEN c.recorded IS NULL THEN c.allowance
                         WHEN c.disposition IN ('served', 'error') THEN code_points(p.payload)
                         ELSE 0 END
                ), 0)
                FROM calls AS c
                LEFT JOIN payloads AS p ON p.payload_sha256 = c.payload_sha256
                WHERE c.question_id = ?
                """,
                (question_id,),
            ).fetchone()
        if slots_used >= max_calls or chars_used >= max_chars:
            return "spent"
        return "live"

    def remaining(self, question_id: str) -> dict[str, int]:
        with closing(sqlite3.connect(self.path)) as db:
            # SQLite's length() stops at an embedded NUL in text.
            db.create_function("code_points", 1, len)
            row = db.execute(
                """
                SELECT q.max_calls, q.max_chars,
                       COUNT(CASE WHEN c.allowance > 0 AND c.disposition IS NOT 'stopped' THEN 1 END),
                       COALESCE(SUM(
                           CASE WHEN c.recorded IS NULL THEN c.allowance
                                WHEN c.disposition IN ('served', 'error') THEN code_points(p.payload)
                                ELSE 0 END
                       ), 0),
                       COUNT(CASE WHEN c.disposition = 'error' AND json_valid(p.payload) THEN
                           CASE WHEN json_extract(p.payload, '$.error.code') = 'bad_arguments' THEN 1 END
                       END)
                FROM questions AS q
                LEFT JOIN calls AS c ON c.question_id = q.question_id
                LEFT JOIN payloads AS p ON p.payload_sha256 = c.payload_sha256
                WHERE q.question_id = ?
                GROUP BY q.question_id
                """,
                (question_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown question id")
        max_calls, max_chars, slots_used, chars_used, bad_arguments = row
        return {
            "calls": max(0, max_calls - slots_used),
            "chars": max(0, max_chars - chars_used),
            "bad_arguments": bad_arguments,
        }

    def admit(self, key: str, tool: str, arguments: dict, now: datetime,
              soft: bool = False) -> tuple[str, int]:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            question = db.execute(
                """
                SELECT q.question_id, q.max_calls, q.max_chars, q.expires_at, q.closed_at, q.per_call,
                       EXISTS (SELECT 1 FROM spent_questions WHERE question_id = q.question_id)
                FROM questions AS q WHERE q.key_hash = ?
                """,
                (key_hash,),
            ).fetchone()
            if question is None:
                raise Refused("unknown_key")
            question_id, max_calls, max_chars, expires_at, closed_at, per_call, spent = question
            if closed_at is not None:
                raise Refused("closed")
            if now >= datetime.fromisoformat(expires_at):
                raise Refused("expired")
            if spent:
                raise Refused("budget_spent")

            # SQLite's length() stops at an embedded NUL in text.
            db.create_function("code_points", 1, len)
            slots_used, stop_count, last_sequence, chars_used = db.execute(
                """
                SELECT COUNT(CASE WHEN c.allowance > 0 AND c.disposition IS NOT 'stopped' THEN 1 END),
                       COUNT(CASE WHEN c.allowance = 0 OR c.disposition = 'stopped' THEN 1 END),
                       COALESCE(MAX(c.sequence), 0), COALESCE(SUM(
                    CASE WHEN c.recorded IS NULL THEN c.allowance
                         WHEN c.disposition IN ('served', 'error') THEN code_points(p.payload)
                         ELSE 0 END
                ), 0)
                FROM calls AS c
                LEFT JOIN payloads AS p ON p.payload_sha256 = c.payload_sha256
                WHERE c.question_id = ?
                """,
                (question_id,),
            ).fetchone()
            allowance = min(per_call, max_chars - chars_used)
            if slots_used >= max_calls or allowance <= 0:
                if not soft:
                    self._mark_spent(db, question_id)
                    db.commit()
                    raise Refused("budget_spent")
                if stop_count >= 4:
                    raise Refused("stopped")
                allowance = 0

            call_id = uuid4().hex
            bounded_arguments = {}
            argument_items = arguments.items() if isinstance(arguments, dict) else ()
            sorted_items = sorted(
                ((_replace_surrogates(name), value) for name, value in argument_items),
                key=lambda item: item[0],
            )
            for name, value in sorted_items:
                if len(name) > 64:
                    name = name[:64] + "…"
                if name in bounded_arguments:
                    continue
                if isinstance(value, list):
                    bounded_arguments[name] = [_bound_argument_scalar(item) for item in value[:20]]
                else:
                    bounded_arguments[name] = _bound_argument_scalar(value)
                if len(bounded_arguments) == 20:
                    break
            arguments_json = canonical(bounded_arguments).decode("utf-8")
            arguments_length = len(arguments_json)
            if arguments_length > 6000:
                arguments_json = canonical({"…": arguments_length}).decode("utf-8")
            db.execute(
                """
                INSERT INTO calls (call_id, question_id, sequence, tool, arguments, allowance, admitted)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (call_id, question_id, last_sequence + 1, _stored_tool_name(tool),
                 arguments_json, allowance, now.isoformat()),
            )
        return call_id, allowance

    def note_server_setup(self, call_id: str, setup: dict) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                "UPDATE calls SET server_setup = ? WHERE call_id = ?",
                (canonical(setup).decode("utf-8"), call_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("Unknown call id")

    def note_timings(self, call_id: str, timings: dict) -> None:
        """Store a served search's stage seconds (``embed``, ``index``, ``store``).

        They live in their own column, beside the server setup rather than in it,
        so the setup stays the server's startup snapshot.
        """
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                "UPDATE calls SET timings = ? WHERE call_id = ?",
                (canonical(timings).decode("utf-8"), call_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("Unknown call id")

    def timings(self, question_id: str) -> list:
        """Each call's stage timings in sequence order; None for a call with none."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT timings FROM calls WHERE question_id = ? ORDER BY sequence",
                (question_id,),
            ).fetchall()
        return [None if note is None else json.loads(note) for (note,) in rows]

    def server_setups(self, question_id: str) -> list:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT server_setup FROM calls WHERE question_id = ? ORDER BY sequence",
                (question_id,),
            )
            setups = []
            for (note,) in rows:
                setup = None
                if note is not None:
                    setup = json.loads(note)
                    if not isinstance(setup, dict):
                        raise ValueError("Stored server setup must be a JSON object")
                setups.append(setup)
        return setups

    def record(self, call_id: str, disposition: str, payload: bytes, handles: Sequence[str],
               store_sha256: str, now: datetime, index_sha256: str | None = None) -> None:
        if disposition not in ("served", "error", "refused", "cancelled", "stopped"):
            raise ValueError("Invalid disposition")

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            call = db.execute(
                """
                SELECT c.recorded, q.closed_at, c.question_id, c.allowance
                FROM calls AS c
                JOIN questions AS q ON q.question_id = c.question_id
                WHERE c.call_id = ?
                """,
                (call_id,),
            ).fetchone()
            if call is None:
                raise ValueError("Unknown call id")
            recorded, closed_at, question_id, allowance = call
            if closed_at is not None:
                raise Refused("closed")
            if recorded is not None:
                raise ValueError("Call already recorded")

            if disposition == "stopped" and allowance > 0:
                stop_count, = db.execute(
                    """
                    SELECT COUNT(*) FROM calls
                    WHERE question_id = ? AND (allowance = 0 OR disposition = 'stopped')
                    """,
                    (question_id,),
                ).fetchone()
                if stop_count >= 4:
                    # This call only became a stop after admission.
                    db.execute("DELETE FROM calls WHERE call_id = ?", (call_id,))
                    db.commit()
                    raise Refused("stopped")

            payload_text = payload.decode()
            payload_sha256 = hashlib.sha256(payload).hexdigest()
            handles_json = json.dumps(
                list(handles), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            )
            db.execute(
                """
                INSERT INTO payloads (payload_sha256, payload) VALUES (?, ?)
                ON CONFLICT (payload_sha256) DO NOTHING
                """,
                (payload_sha256, payload_text),
            )
            db.execute(
                """
                UPDATE calls
                SET disposition = ?, payload_sha256 = ?, handles = ?, store_sha256 = ?,
                    recorded = ?, index_sha256 = ?
                WHERE call_id = ?
                """,
                (disposition, payload_sha256, handles_json, store_sha256, now.isoformat(),
                 index_sha256, call_id),
            )

    def scope_of(self, key: str) -> Scope:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT scope FROM questions WHERE key_hash = ?", (key_hash,),
            ).fetchone()
        if row is None:
            raise Refused("unknown_key")
        scope = json.loads(row[0])
        return Scope(tickers=tuple(scope["tickers"]), forms=tuple(scope["forms"]))

    def quota_of(self, key: str) -> bool:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT quota FROM questions WHERE key_hash = ?", (key_hash,),
            ).fetchone()
        if row is None:
            raise Refused("unknown_key")
        return bool(row[0])

    def question_of(self, key: str) -> str:
        key_hash = hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT question_id FROM questions WHERE key_hash = ?", (key_hash,),
            ).fetchone()
        if row is None:
            raise Refused("unknown_key")
        return row[0]

    def close(self, question_id: str, now: datetime) -> None:
        closed_at = now.isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """
                UPDATE calls
                SET disposition = 'cancelled', payload_sha256 = NULL, handles = '[]', recorded = ?
                WHERE question_id = ? AND disposition IS NULL
                """,
                (closed_at, question_id),
            )
            db.execute(
                "UPDATE questions SET closed_at = ? WHERE question_id = ? AND closed_at IS NULL",
                (closed_at, question_id),
            )

    def entries(self, question_id: str) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            entries = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT c.question_id, c.call_id, c.sequence, c.tool, c.arguments,
                           c.disposition, c.payload_sha256, p.payload, c.handles,
                           c.store_sha256, c.admitted, c.recorded, c.index_sha256,
                           CAST(c.server_setup AS BLOB) AS server_setup
                    FROM calls AS c
                    LEFT JOIN payloads AS p ON p.payload_sha256 = c.payload_sha256
                    WHERE c.question_id = ?
                    ORDER BY c.sequence
                    """,
                    (question_id,),
                )
            ]
        for entry in entries:
            entry["arguments"] = json.loads(entry["arguments"])
            if entry["handles"] is not None:
                entry["handles"] = json.loads(entry["handles"])
            if entry["server_setup"] is not None:
                try:
                    entry["server_setup"] = json.loads(entry["server_setup"].decode("utf-8"))
                except (ValueError, RecursionError):
                    entry["server_setup"] = None
        return entries

    def reserve_submission(self, submission_id: str, question: str, scope: Scope,
                           now: datetime) -> bool:
        digest = _submission_digest(question, scope)
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                """
                INSERT INTO submissions (submission_id, binding_sha256) VALUES (?, ?)
                ON CONFLICT (submission_id) DO NOTHING
                """,
                (submission_id, digest),
            )
            return cursor.rowcount == 1

    def is_reserved(self, submission_id: str) -> bool:
        if not isinstance(submission_id, str):
            return False
        try:
            uri = Path(self.path).absolute().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                row = db.execute(
                    "SELECT 1 FROM submissions WHERE submission_id = ?", (submission_id,),
                ).fetchone()
        except (sqlite3.Error, OSError, ValueError):
            return False
        return row is not None

    def submission_matches(self, submission_id: str, question: str, scope: Scope) -> bool:
        digest = _submission_digest(question, scope)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT 1 FROM submissions WHERE submission_id = ? AND binding_sha256 = ?",
                (submission_id, digest),
            ).fetchone()
        return row is not None

    def store_record(self, submission_id: str, record: dict) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE submissions SET record = ? WHERE submission_id = ?",
                (canonical(record).decode(), submission_id),
            )

    def stored_record(self, submission_id: str) -> dict | None:
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT record FROM submissions WHERE submission_id = ?", (submission_id,),
            ).fetchone()
        return json.loads(row[0]) if row is not None and row[0] is not None else None

    def spent(self, question_id: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT 1 FROM spent_questions WHERE question_id = ?", (question_id,),
            ).fetchone()
        return row is not None

    def mark_spent(self, question_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            self._mark_spent(db, question_id)

    @staticmethod
    def _mark_spent(db: sqlite3.Connection, question_id: str) -> None:
        db.execute(
            """
            INSERT INTO spent_questions (question_id) VALUES (?)
            ON CONFLICT (question_id) DO NOTHING
            """,
            (question_id,),
        )
