import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from filingqa.tools import Scope


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                BEGIN;
                CREATE TABLE IF NOT EXISTS questions (
                    question_id TEXT PRIMARY KEY NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    scope TEXT NOT NULL,
                    max_calls INTEGER NOT NULL,
                    max_chars INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    closed_at TEXT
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
                    UNIQUE (question_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS payloads (
                    payload_sha256 TEXT PRIMARY KEY NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS submissions (
                    submission_id TEXT PRIMARY KEY NOT NULL,
                    record TEXT
                );
                COMMIT;
            """)

    def open_question(self, question_id: str, key: str, scope: Scope, max_calls: int,
                      max_chars: int, ttl_seconds: int, now: datetime) -> None:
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
                INSERT INTO questions (question_id, key_hash, scope, max_calls, max_chars, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (question_id, key_hash, scope_json, max_calls, max_chars, expires_at),
            )
            if cursor.rowcount == 0:
                raise ValueError("Question id or key already exists")
