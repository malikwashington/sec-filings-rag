"""S3 atoms HT3 to HT6: the page's endpoints in filingqa/server_http.py.

Design: design-v1-s3.md part B3, with the rulings I.13.8 to I.13.12 (one source for the limits,
the order of the checks, error bodies, 405, the store looked at on every request).

    build_app(records, web, asker=None, store_path=None, options=None)
    GET  /api/companies            HT3
    GET  /api/options              HT4
    POST /api/ask                  HT5
    GET  /api/ask/<submission_id>  HT6

The app is called in process, as an ASGI application: no socket is opened. The asker is a fake
that records what it was given, except in one class that puts the real Asker behind the
endpoints with a `run` held by an event. No test sleeps.
"""
import asyncio
import contextlib
import inspect
import io
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import server_http  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1b import build_store, filing  # noqa: E402

WAIT = 10
RESOURCES = ROOT / "filingqa" / "resources"

API_KEY = "sk-made-up-provider-key-0123456789"
TOKEN = "made-up-bearer-token-abcdef0123456789"
QUESTION_KEY = "made-up-question-key-" + "7" * 43
SECRETS = (API_KEY, TOKEN, QUESTION_KEY)

LIMITS = {"max_tickers": 12, "max_question_chars": 500, "max_period_chars": 40}
SMALL_LIMITS = {"max_tickers": 2, "max_question_chars": 20, "max_period_chars": 5}
OPTIONS = {"mode": "loop", "model": "gpt-6.2-sol", "limits": LIMITS}

ID_1 = "b3f1c2d4-0000-4000-8000-000000000001"
ID_2 = "b3f1c2d4-0000-4000-8000-000000000002"
QUESTION = "What was revenue in the latest fiscal year?"

PASSAGE = "Confidential sounding passage words that only the tools may serve."

# Written in an order that is not the order of the answer.
FILINGS = (
    filing("0000000003-26-000001", "GOOGL", "10-Q", "2026-04-01", [PASSAGE]),
    filing("0000000001-26-000002", "AAA", "10-Q", "2026-08-26", [PASSAGE]),
    filing("0000000002-25-000001", "BBB", "10-K", "2025-01-15", [PASSAGE]),
    filing("0000000001-23-000001", "AAA", "10-K", "2023-03-17", [PASSAGE]),
    filing("0000000001-22-000001", "AAA", "10-K", "2022-03-18", [PASSAGE]),
    filing("0000000001-22-000002", "AAA", "10-Q", "2022-05-20", [PASSAGE]),
)
COMPANY_ROWS = (("AAA", "Beta Holdings"), ("GOOGL", "Alphabet Inc."), ("AAA", "Alpha Corp"))
COMPANIES = [
    {"ticker": "AAA", "name": "Alpha Corp", "forms": {"10-K": 2, "10-Q": 2},
     "first_filed": "2022-03-18", "last_filed": "2026-08-26"},
    {"ticker": "BBB", "name": "BBB", "forms": {"10-K": 1},
     "first_filed": "2025-01-15", "last_filed": "2025-01-15"},
    {"ticker": "GOOGL", "name": "Alphabet Inc.", "forms": {"10-Q": 1},
     "first_filed": "2026-04-01", "last_filed": "2026-04-01"},
]

THIRTEEN = [f"T{letter}" for letter in "ABCDEFGHIJKLM"]


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def call(app, method, target, body=b"", headers=(), pieces=1):
    """One request to the ASGI app. Returns (status, headers as a list of pairs, body).
    With pieces above 1 the body arrives in that many messages, as a server may deliver it."""
    size = max(1, -(-len(body) // pieces))
    parts = [body[start:start + size] for start in range(0, len(body), size)] or [b""]

    async def run():
        parsed = urlsplit(target)
        messages = []
        sent = 0

        async def receive():
            nonlocal sent
            if sent < len(parts):
                sent += 1
                return {"type": "http.request", "body": parts[sent - 1], "more_body": sent < len(parts)}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        await app({
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": unquote(parsed.path),
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "headers": [(b"host", b"127.0.0.1"), *headers],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }, receive, send)
        start = [message for message in messages if message["type"] == "http.response.start"][0]
        sent_body = b"".join(message.get("body", b"") for message in messages
                             if message["type"] == "http.response.body")
        return start["status"], list(start["headers"]), sent_body

    return asyncio.run(run())


def get(app, target):
    return call(app, "GET", target)


def post(app, target, value=None, raw=None, content_type=b"application/json", pieces=1, length=...):
    """length: the Content-Length sent; by default the true one, None for no such header."""
    body = raw if raw is not None else json.dumps(value).encode("utf-8")
    headers = []
    if length is not None:
        headers.append((b"content-length", str(len(body) if length is ... else length).encode("ascii")))
    if content_type is not None:
        headers.append((b"content-type", content_type))
    return call(app, "POST", target, body, headers, pieces=pieces)


def busy_error():
    from filingqa import asker
    return asker.Busy()


class FakeAsker:
    """Records what the endpoints give it. `answer` is what start returns, or raises."""

    def __init__(self):
        self.started = []
        self.asked = []
        self.states = {}
        self.answer = True
        # Things a real asker's `run` would hold. None of them may reach a response.
        self.api_key = API_KEY
        self.bearer_token = TOKEN
        self.key = QUESTION_KEY

    def start(self, question, scope, submission_id):
        self.started.append((question, scope, submission_id))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def state(self, submission_id):
        self.asked.append(submission_id)
        return self.states.get(submission_id)


class AppTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.web = self.root / "web"
        self.records = self.root / "records"
        self.web.mkdir()
        self.records.mkdir()
        (self.web / "index.html").write_text("<!doctype html><title>Filing QA</title>", encoding="utf-8")
        (self.web / "app.js").write_text("const source = 'page';\n", encoding="utf-8")
        (self.web / "page.mjs").write_text("export const marker = 'page';\n", encoding="utf-8")
        (self.web / "report").mkdir()
        (self.web / "report" / "render.mjs").write_text("export const marker = 'report';\n", encoding="utf-8")
        (self.web / "report" / "theme.json").write_text('{"brand":{"name":"Filing QA"}}', encoding="utf-8")
        (self.root / "outside.txt").write_text("outside-secret", encoding="utf-8")
        (self.root / "outside.json").write_text('{"outside":"outside-secret"}', encoding="utf-8")
        self.saved = {"record_version": 1, "question_id": "q-new", "question": "New question",
                      "created": "2026-11-30T19:00:00Z", "status": "ok", "failure": None,
                      "outcome": "answered"}
        (self.records / "q-new.json").write_text(json.dumps(self.saved), encoding="utf-8")
        self.store = self.root / "store.sqlite"
        self.asker = FakeAsker()

    def make_store(self, filings=FILINGS, company_rows=COMPANY_ROWS, company_table=True, path=None):
        path = path or self.store
        build_store(path, filings)
        with closing(sqlite3.connect(path)) as db, db:
            if company_table:
                db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", company_rows)
            else:
                db.execute("DROP TABLE company")
        return path

    def thirteen_store(self):
        return self.make_store(
            [filing(f"00000000{number:02d}-26-000001", ticker, "10-K", "2026-02-01", [PASSAGE])
             for number, ticker in enumerate(reversed(THIRTEEN), start=10)],
            company_rows=(),
        )

    def app(self, store=True, asker=True, options=OPTIONS):
        """The fully configured app, unless an argument says otherwise."""
        if store is True:
            store = self.store if self.store.exists() else self.make_store()
        return server_http.build_app(
            self.records, self.web, asker=self.asker if asker is True else asker,
            store_path=store or None, options=options,
        )

    def body(self, **changes):
        value = {"question": QUESTION, "tickers": ["AAA", "BBB"], "forms": ["10-K"],
                 "period": "", "submission_id": ID_1}
        value.update(changes)
        return {key: item for key, item in value.items() if item is not ...}

    def json_of(self, response, status):
        got_status, headers, body = response
        self.assertEqual(got_status, status, body)
        content_type = dict(headers).get(b"content-type", b"")
        self.assertTrue(content_type.startswith(b"application/json"), content_type)
        value = json.loads(body.decode("utf-8"))
        self.assertEqual(body, canonical(value), "the answer is not canonical JSON")
        return value

    def refused(self, response, status, code, more=()):
        """An error answer: the code, one sentence, and nothing else."""
        value = self.json_of(response, status)
        self.assertEqual(value["error"], code)
        self.assertEqual(set(value), {"error", "message", *more})
        self.assertIs(type(value["message"]), str)
        self.assertNotEqual(value["message"].strip(), "")
        return value


class SignatureTests(AppTestCase):
    def test_build_app_gains_three_optional_arguments_after_records_and_web(self):
        parameters = inspect.signature(server_http.build_app).parameters
        self.assertEqual(list(parameters), ["records", "web", "asker", "store_path", "options"])
        for name in ("asker", "store_path", "options"):
            self.assertIsNone(parameters[name].default, name)
        for name in ("records", "web"):
            self.assertIs(parameters[name].default, inspect.Parameter.empty, name)

    def test_the_new_arguments_can_be_given_by_position(self):
        self.make_store()
        app = server_http.build_app(self.records, self.web, self.asker, self.store, OPTIONS)
        self.assertEqual(self.json_of(get(app, "/api/companies"), 200)["companies"], COMPANIES)
        self.assertIs(self.json_of(get(app, "/api/options"), 200)["asking"], True)


class WithoutTheNewArgumentsTests(AppTestCase):
    """build_app(records, web), as the frozen tests call it."""

    def old_app(self):
        return server_http.build_app(self.records, self.web)

    def test_the_new_routes_say_that_nothing_is_configured(self):
        app = self.old_app()
        self.assertEqual(self.json_of(get(app, "/api/companies"), 503)["error"], "no_store")
        self.refused(post(app, "/api/ask", self.body()), 503, "not_configured")
        self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 503)["error"], "not_configured")

    def test_options_say_asking_is_off_with_nulls_and_the_default_forms(self):
        options = self.json_of(get(self.old_app(), "/api/options"), 200)
        self.assertIs(options["asking"], False)
        self.assertIsNone(options["mode"])
        self.assertIsNone(options["model"])
        self.assertEqual(options["forms"], ["10-K", "10-Q"])

    def test_the_existing_routes_answer_as_before_beside_the_new_ones(self):
        for app in (self.old_app(), self.app()):
            status, _, body = get(app, "/")
            self.assertEqual((status, body), (200, (self.web / "index.html").read_bytes()))
            status, _, body = get(app, "/report/render.mjs")
            self.assertEqual((status, body), (200, (self.web / "report" / "render.mjs").read_bytes()))
            status, _, body = get(app, "/page.mjs")
            self.assertEqual((status, body), (200, (self.web / "page.mjs").read_bytes()))
            status, _, body = get(app, "/report/theme.json")
            self.assertEqual((status, body), (200, (self.web / "report" / "theme.json").read_bytes()))
            listing = self.json_of(get(app, "/api/records"), 200)
            self.assertEqual([(item["id"], item["question"], item["status"]) for item in listing],
                             [("q-new", "New question", "ok")])
            self.assertEqual(self.json_of(get(app, "/api/record/q-new"), 200), self.saved)
            self.assertEqual(get(app, "/api/record/not-there")[0], 404)
            self.assertEqual(get(app, "/api/unknown")[0], 404)
            self.assertEqual(post(app, "/api/records", {})[0], 405)
            self.assertEqual(post(app, "/", {})[0], 405)


class SavedRecordTests(AppTestCase):
    def test_a_whole_record_is_served_exactly_as_saved(self):
        """The record of the S1 fixture has a reply and rejected claims beside its checked
        sections. With the new arguments the route still serves the file as it is."""
        source = ROOT / "tests" / "fixtures" / "s1" / "record.json"
        record = json.loads(source.read_text(encoding="utf-8"))
        self.assertTrue(record["reply"] and record["rejected"] and record["sections"])
        shutil.copyfile(source, self.records / f"{record['question_id']}.json")
        for name, app in (("configured", self.app()), ("as before", server_http.build_app(self.records, self.web))):
            with self.subTest(app=name):
                served = self.json_of(get(app, f"/api/record/{record['question_id']}"), 200)
                self.assertEqual(served, record)
                listed = {item["id"]: item for item in self.json_of(get(app, "/api/records"), 200)}
                self.assertEqual(listed[record["question_id"]]["question"], record["question"])


class CompaniesTests(AppTestCase):
    def test_one_entry_per_ticker_in_ticker_order_with_the_exact_shape(self):
        self.make_store()
        answer = self.json_of(get(self.app(), "/api/companies"), 200)
        self.assertEqual(answer, {"companies": COMPANIES, "named": True})

    def test_forms_counts_filings_per_form_and_the_dates_are_the_first_and_last_filed(self):
        self.make_store()
        entry = self.json_of(get(self.app(), "/api/companies"), 200)["companies"][0]
        self.assertEqual(set(entry), {"ticker", "name", "forms", "first_filed", "last_filed"})
        self.assertEqual(entry["forms"], {"10-K": 2, "10-Q": 2})
        for count in entry["forms"].values():
            self.assertIs(type(count), int)
        self.assertEqual((entry["first_filed"], entry["last_filed"]), ("2022-03-18", "2026-08-26"))

    def test_the_name_is_the_first_by_alphabet_and_the_ticker_when_the_company_has_no_row(self):
        self.make_store()
        names = {entry["ticker"]: entry["name"]
                 for entry in self.json_of(get(self.app(), "/api/companies"), 200)["companies"]}
        self.assertEqual(names, {"AAA": "Alpha Corp", "BBB": "BBB", "GOOGL": "Alphabet Inc."})

    def test_an_empty_company_table_still_says_named(self):
        self.make_store(company_rows=())
        answer = self.json_of(get(self.app(), "/api/companies"), 200)
        self.assertIs(answer["named"], True)
        self.assertEqual([entry["name"] for entry in answer["companies"]], ["AAA", "BBB", "GOOGL"])

    def test_a_store_with_no_company_table_lists_tickers_and_is_not_named(self):
        self.make_store(company_table=False)
        answer = self.json_of(get(self.app(), "/api/companies"), 200)
        self.assertIs(answer["named"], False)
        self.assertEqual(answer["companies"], [dict(entry, name=entry["ticker"]) for entry in COMPANIES])

    def test_it_is_served_without_an_asker_and_without_options(self):
        """serve-page with --store alone serves the company list."""
        self.make_store()
        app = server_http.build_app(self.records, self.web, store_path=self.store)
        self.assertEqual(self.json_of(get(app, "/api/companies"), 200),
                         {"companies": COMPANIES, "named": True})

    def test_no_store_path_is_503_no_store(self):
        answer = self.json_of(get(self.app(store=None), "/api/companies"), 503)
        self.assertEqual(answer["error"], "no_store")
        self.assertNotIn("companies", answer)

    def test_a_missing_store_file_is_503_no_store(self):
        answer = self.json_of(get(self.app(store=self.root / "not-there.sqlite"), "/api/companies"), 503)
        self.assertEqual(answer["error"], "no_store")
        self.assertFalse((self.root / "not-there.sqlite").exists(), "the server must not make the file")

    def test_a_file_that_is_not_a_store_is_503_no_store(self):
        text = self.root / "notes.sqlite"
        text.write_bytes(b"this is not a database, " * 200)
        empty = self.root / "empty.sqlite"
        sqlite3.connect(empty).close()
        other = self.root / "other.sqlite"
        with closing(sqlite3.connect(other)) as db, db:
            db.execute("CREATE TABLE something (ticker TEXT)")
        for path in (text, empty, other, self.root):
            with self.subTest(path=path.name):
                answer = self.json_of(get(self.app(store=path), "/api/companies"), 503)
                self.assertEqual(answer["error"], "no_store")

    def test_the_store_is_not_changed_by_being_listed(self):
        self.make_store()
        before = self.store.read_bytes()
        app = self.app()
        for _ in range(3):
            self.json_of(get(app, "/api/companies"), 200)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()),
                         ["outside.json", "outside.txt", "records", "store.sqlite", "web"])

    def test_the_list_is_kept_while_size_time_and_inode_are_unchanged(self):
        """A change inside the file that leaves its size, modification time and inode as they
        were is not seen: the list was read once."""
        self.make_store()
        app = self.app()
        first = self.json_of(get(app, "/api/companies"), 200)
        before = self.store.stat()
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE filing SET ticker = 'ZZZ' WHERE ticker = 'BBB'")
        os.utime(self.store, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = self.store.stat()
        self.assertEqual((after.st_size, after.st_mtime_ns, after.st_ino),
                         (before.st_size, before.st_mtime_ns, before.st_ino))
        self.assertEqual(self.json_of(get(app, "/api/companies"), 200), first)
        # A new app reads the file as it now is.
        fresh = self.json_of(get(self.app(), "/api/companies"), 200)
        self.assertEqual([entry["ticker"] for entry in fresh["companies"]], ["AAA", "GOOGL", "ZZZ"])

    def test_the_list_is_read_again_when_the_modification_time_changes(self):
        self.make_store()
        app = self.app()
        self.json_of(get(app, "/api/companies"), 200)
        before = self.store.stat()
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE filing SET ticker = 'ZZZ' WHERE ticker = 'BBB'")
        os.utime(self.store, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.store.stat().st_size, before.st_size)
        answer = self.json_of(get(app, "/api/companies"), 200)
        self.assertEqual([entry["ticker"] for entry in answer["companies"]], ["AAA", "GOOGL", "ZZZ"])

    def test_the_list_is_read_again_when_only_the_inode_changes(self):
        """Another file of the same size and the same modification time, put in its place."""
        self.make_store()
        app = self.app()
        self.json_of(get(app, "/api/companies"), 200)
        before = self.store.stat()
        copy = self.root / "copy.sqlite"
        shutil.copyfile(self.store, copy)
        with closing(sqlite3.connect(copy)) as db, db:
            db.execute("UPDATE filing SET ticker = 'ZZZ' WHERE ticker = 'BBB'")
        os.utime(copy, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(copy, self.store)
        after = self.store.stat()
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertNotEqual(after.st_ino, before.st_ino)
        answer = self.json_of(get(app, "/api/companies"), 200)
        self.assertEqual([entry["ticker"] for entry in answer["companies"]], ["AAA", "GOOGL", "ZZZ"])

    def test_the_list_is_read_again_when_only_the_size_changes(self):
        self.make_store()
        app = self.app()
        self.json_of(get(app, "/api/companies"), 200)
        before = self.store.stat()
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE filing SET ticker = 'ZZZ' WHERE ticker = 'BBB'")
            db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES ('0000000002-25-000001', 7, 'prose', ?)",
                       (PASSAGE * 2000,))
        os.utime(self.store, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = self.store.stat()
        self.assertEqual((after.st_mtime_ns, after.st_ino), (before.st_mtime_ns, before.st_ino))
        self.assertNotEqual(after.st_size, before.st_size)
        answer = self.json_of(get(app, "/api/companies"), 200)
        self.assertEqual([entry["ticker"] for entry in answer["companies"]], ["AAA", "GOOGL", "ZZZ"])

    def test_the_list_is_read_again_when_the_file_is_replaced(self):
        """Another file put in its place has another inode, and here another size too."""
        self.make_store()
        app = self.app()
        self.json_of(get(app, "/api/companies"), 200)
        replacement = self.make_store(
            [filing("0000000009-26-000001", "NEW", "10-K", "2026-02-01", [PASSAGE, PASSAGE * 400])],
            company_rows=(("NEW", "New Company"),), path=self.root / "next.sqlite",
        )
        os.replace(replacement, self.store)
        self.assertEqual(self.json_of(get(app, "/api/companies"), 200), {
            "companies": [{"ticker": "NEW", "name": "New Company", "forms": {"10-K": 1},
                           "first_filed": "2026-02-01", "last_filed": "2026-02-01"}],
            "named": True,
        })

    def test_an_amendment_counts_under_its_base_form(self):
        self.make_store([
            filing("0000000001-26-000001", "AAA", "10-K", "2026-02-01", [PASSAGE]),
            filing("0000000001-26-000002", "AAA", "10-K", "2026-03-10", [PASSAGE], is_amendment=1),
            filing("0000000001-26-000003", "AAA", "10-Q", "2026-05-01", [PASSAGE], is_amendment=1),
        ], company_rows=())
        app = self.app()
        self.assertEqual(self.json_of(get(app, "/api/companies"), 200)["companies"], [
            {"ticker": "AAA", "name": "AAA", "forms": {"10-K": 2, "10-Q": 1},
             "first_filed": "2026-02-01", "last_filed": "2026-05-01"},
        ])
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-K", "10-Q"])

    def test_a_store_that_appears_after_the_start_is_served(self):
        """Ruling I.13.12: the store path is looked at on every request."""
        app = self.app(store=self.store)
        self.refused(get(app, "/api/companies"), 503, "no_store")
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-K", "10-Q"])
        self.refused(post(app, "/api/ask", self.body()), 503, "no_store")
        self.make_store([filing("0000000001-26-000001", "AAA", "10-K", "2026-02-01", [PASSAGE]),
                         filing("0000000002-26-000001", "BBB", "10-K", "2026-02-02", [PASSAGE])])
        self.assertEqual([entry["ticker"] for entry in self.json_of(get(app, "/api/companies"), 200)["companies"]],
                         ["AAA", "BBB"])
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-K"])
        self.json_of(post(app, "/api/ask", self.body()), 202)

    def test_a_store_that_is_taken_away_is_no_longer_served(self):
        self.make_store()
        app = self.app()
        self.json_of(get(app, "/api/companies"), 200)
        self.store.unlink()
        self.refused(get(app, "/api/companies"), 503, "no_store")
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-K", "10-Q"])
        self.refused(post(app, "/api/ask", self.body()), 503, "no_store")
        self.assertEqual(self.asker.started, [])

    def replace_store(self):
        """Put a store with other companies and one form in the place of the first."""
        next_store = self.make_store(
            [filing("0000000009-26-000001", "NEW", "10-Q", "2026-02-01", [PASSAGE]),
             filing("0000000001-26-000009", "AAA", "10-Q", "2026-03-01", [PASSAGE])],
            company_rows=(), path=self.root / "next.sqlite")
        os.replace(next_store, self.store)

    def test_a_changed_store_is_seen_by_a_question_before_anything_else_is_asked(self):
        """Ruling I.13.12: every request looks at the store, not only /api/companies."""
        self.make_store()
        app = self.app()
        self.json_of(post(app, "/api/ask", self.body()), 202)
        self.asker.started.clear()
        self.replace_store()
        value = self.refused(post(app, "/api/ask", self.body(tickers=["AAA", "BBB"], forms=["10-Q"])),
                             400, "unknown_ticker", more=("ticker",))
        self.assertEqual(value["ticker"], "BBB")
        self.refused(post(app, "/api/ask", self.body(tickers=["AAA", "NEW"], forms=["10-K"])), 400, "bad_forms")
        self.assertEqual(self.asker.started, [])
        self.json_of(post(app, "/api/ask", self.body(tickers=["NEW", "AAA"], forms=["10-Q"])), 202)
        self.assertEqual(self.asker.started[0][1], Scope(("NEW", "AAA"), ("10-Q",)))

    def test_a_changed_store_is_seen_by_the_options_before_anything_else_is_asked(self):
        self.make_store()
        app = self.app()
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-K", "10-Q"])
        self.replace_store()
        self.assertEqual(self.json_of(get(app, "/api/options"), 200)["forms"], ["10-Q"])

    def test_a_store_taken_away_is_seen_by_a_question_before_anything_else_is_asked(self):
        self.make_store()
        app = self.app()
        self.json_of(post(app, "/api/ask", self.body()), 202)
        self.asker.started.clear()
        self.store.unlink()
        self.refused(post(app, "/api/ask", self.body()), 503, "no_store")
        self.assertEqual(self.asker.started, [])

    def test_the_error_has_a_code_and_a_sentence(self):
        for store in (None, self.root / "not-there.sqlite", self.root):
            with self.subTest(store=store):
                self.refused(get(self.app(store=store), "/api/companies"), 503, "no_store")

    def test_only_get_is_answered(self):
        self.make_store()
        app = self.app()
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                status, _, body = call(app, method, "/api/companies")
                self.assertIn(status, (404, 405))
                self.assertNotIn(b"AAA", body)

    def test_nothing_of_a_filing_but_the_listed_fields_is_served(self):
        self.make_store()
        _, _, body = get(self.app(), "/api/companies")
        for unwanted in (PASSAGE.encode(), b"0000000001-22-000001", b"sec.gov", b"sha256"):
            self.assertNotIn(unwanted, body)


class OptionsTests(AppTestCase):
    def test_the_whole_answer_with_an_asker_a_store_and_options(self):
        self.make_store()
        answer = self.json_of(get(self.app(), "/api/options"), 200)
        self.assertEqual(set(answer), {"asking", "mode", "model", "forms", "metrics", "limits", "examples"})
        self.assertIs(answer["asking"], True)
        self.assertEqual(answer["mode"], "loop")
        self.assertEqual(answer["model"], "gpt-6.2-sol")
        self.assertEqual(answer["limits"], LIMITS)
        self.assertEqual(answer["forms"], ["10-K", "10-Q"])

    def test_mode_and_model_are_those_of_the_options(self):
        self.make_store()
        options = {"mode": "retrieve", "model": "gpt-6.2-astra", "limits": LIMITS}
        answer = self.json_of(get(self.app(options=options), "/api/options"), 200)
        self.assertEqual((answer["asking"], answer["mode"], answer["model"]),
                         (True, "retrieve", "gpt-6.2-astra"))

    def test_metrics_are_the_names_of_metrics_json(self):
        names = list(json.loads((RESOURCES / "metrics.json").read_text(encoding="utf-8")))
        answer = self.json_of(get(self.app(), "/api/options"), 200)
        self.assertIs(type(answer["metrics"]), list)
        self.assertEqual(sorted(answer["metrics"]), sorted(names))
        self.assertIn("revenue", answer["metrics"])

    def test_examples_are_the_entries_of_examples_json(self):
        examples = json.loads((RESOURCES / "examples.json").read_text(encoding="utf-8"))
        answer = self.json_of(get(self.app(), "/api/options"), 200)
        self.assertEqual(answer["examples"], examples)
        self.assertEqual(len(answer["examples"]), 11)
        for entry in answer["examples"]:
            self.assertEqual(set(entry), {"title", "question", "tickers", "forms", "period"})

    def test_forms_are_the_distinct_forms_of_the_store(self):
        self.make_store([filing("0000000001-26-000001", "AAA", "10-K", "2026-02-01", [PASSAGE]),
                         filing("0000000002-26-000001", "BBB", "10-K", "2026-02-02", [PASSAGE])])
        self.assertEqual(self.json_of(get(self.app(), "/api/options"), 200)["forms"], ["10-K"])

    def test_forms_of_a_store_with_both_are_each_given_once_and_sorted(self):
        """The fixture's first filing is a 10-Q: the order is not that of the store."""
        self.make_store()
        self.assertEqual(self.json_of(get(self.app(), "/api/options"), 200)["forms"], ["10-K", "10-Q"])

    def test_without_limits_in_the_options_they_are_12_500_and_40(self):
        self.make_store()
        for name, app in (("no options", self.app(options=None)),
                          ("options without limits", self.app(options={"mode": "loop", "model": "gpt-6.2-sol"})),
                          ("no asker", self.app(asker=None, options=None)),
                          ("as before", server_http.build_app(self.records, self.web))):
            with self.subTest(name):
                answer = self.json_of(get(app, "/api/options"), 200)
                self.assertEqual(set(answer), {"asking", "mode", "model", "forms", "metrics", "limits", "examples"})
                self.assertEqual(answer["limits"], LIMITS)

    def test_limits_in_the_options_are_served_as_given(self):
        self.make_store()
        answer = self.json_of(get(self.app(options=dict(OPTIONS, limits=SMALL_LIMITS)), "/api/options"), 200)
        self.assertEqual(answer["limits"], SMALL_LIMITS)

    def test_without_a_store_the_forms_are_the_two_defaults(self):
        for store in (None, self.root / "not-there.sqlite"):
            with self.subTest(store=store):
                answer = self.json_of(get(self.app(store=store), "/api/options"), 200)
                self.assertEqual(answer["forms"], ["10-K", "10-Q"])
                self.assertIs(answer["asking"], True)

    def test_without_an_asker_asking_is_false_and_mode_and_model_are_null(self):
        """Even when options name a mode and a model: nothing can be asked."""
        self.make_store()
        for options in (None, OPTIONS):
            with self.subTest(options=options):
                answer = self.json_of(get(self.app(asker=None, options=options), "/api/options"), 200)
                self.assertIs(answer["asking"], False)
                self.assertIsNone(answer["mode"])
                self.assertIsNone(answer["model"])
                self.assertEqual(answer["forms"], ["10-K", "10-Q"])
                self.assertIn("revenue", answer["metrics"])
                self.assertEqual(len(answer["examples"]), 11)

    def test_only_the_seven_keys_are_served_whatever_else_the_options_hold(self):
        self.make_store()
        options = dict(OPTIONS, api_key=API_KEY, bearer_token=TOKEN, mcp_url="https://made-up.example/mcp")
        status, headers, body = get(self.app(options=options), "/api/options")
        answer = json.loads(body)
        self.assertEqual(set(answer), {"asking", "mode", "model", "forms", "metrics", "limits", "examples"})
        self.assertEqual(answer["limits"], LIMITS)
        for secret in (API_KEY, TOKEN, "made-up.example"):
            self.assertNotIn(secret.encode(), body)

    def test_reading_the_options_asks_the_asker_nothing(self):
        self.make_store()
        app = self.app()
        for _ in range(3):
            self.json_of(get(app, "/api/options"), 200)
        self.assertEqual((self.asker.started, self.asker.asked), ([], []))

    def test_only_get_is_answered(self):
        app = self.app()
        for method in ("POST", "PUT", "DELETE"):
            with self.subTest(method=method):
                status, _, body = call(app, method, "/api/options")
                self.assertIn(status, (404, 405))
                self.assertNotIn(b"max_tickers", body)


class AskAcceptedTests(AppTestCase):
    def test_a_good_question_is_202_pending_with_its_submission_id(self):
        answer = self.json_of(post(self.app(), "/api/ask", self.body()), 202)
        self.assertEqual(answer, {"submission_id": ID_1, "status": "pending"})

    def test_the_asker_is_started_once_with_the_question_the_scope_and_the_id(self):
        self.json_of(post(self.app(), "/api/ask", self.body()), 202)
        self.assertEqual(self.asker.started, [(QUESTION, Scope(("AAA", "BBB"), ("10-K",)), ID_1)])
        scope = self.asker.started[0][1]
        self.assertIs(type(scope), Scope)
        self.assertIs(type(scope.tickers), tuple)
        self.assertIs(type(scope.forms), tuple)

    def test_the_scope_keeps_the_order_sent(self):
        self.json_of(post(self.app(), "/api/ask", self.body(tickers=["GOOGL", "AAA", "BBB"],
                                                           forms=["10-Q", "10-K"])), 202)
        self.assertEqual(self.asker.started[0][1], Scope(("GOOGL", "AAA", "BBB"), ("10-Q", "10-K")))

    def test_the_question_is_trimmed(self):
        self.json_of(post(self.app(), "/api/ask", self.body(question="   " + QUESTION + "  ")), 202)
        self.assertEqual(self.asker.started[0][0], QUESTION)

    def test_a_period_is_added_to_the_question_text(self):
        for period in ("fiscal 2025", "Q1-Q2 2025, FY/24", "2025"):
            with self.subTest(period=period):
                self.asker.started.clear()
                self.json_of(post(self.app(), "/api/ask", self.body(period=period)), 202)
                self.assertEqual(self.asker.started[0][0], f"{QUESTION} Period: {period}.")

    def test_the_period_follows_the_trimmed_question(self):
        self.json_of(post(self.app(), "/api/ask", self.body(question="  What changed?  ",
                                                           period="fiscal 2025")), 202)
        self.assertEqual(self.asker.started[0][0], "What changed? Period: fiscal 2025.")

    def test_an_empty_blank_or_absent_period_adds_nothing(self):
        for period in ("", "   ", ...):
            with self.subTest(period=period):
                self.asker.started.clear()
                self.json_of(post(self.app(), "/api/ask", self.body(period=period)), 202)
                self.assertEqual(self.asker.started[0][0], QUESTION)

    def test_a_null_period_or_submission_id_is_the_same_as_an_absent_one(self):
        answer = self.json_of(post(self.app(), "/api/ask", self.body(period=None, submission_id=None)), 202)
        self.assertEqual(set(answer), {"submission_id", "status"})
        uuid.UUID(answer["submission_id"])
        self.assertEqual(self.asker.started, [(QUESTION, Scope(("AAA", "BBB"), ("10-K",)), answer["submission_id"])])

    def test_the_period_is_trimmed_then_checked_then_added(self):
        cases = [("  fiscal 2025  ", "fiscal 2025"), ("fiscal 2025\n", "fiscal 2025"),
                 ("\t2025 ", "2025"), (" " * 30 + "a" * 40 + " " * 30, "a" * 40)]
        for period, trimmed in cases:
            with self.subTest(period=period):
                self.asker.started.clear()
                self.json_of(post(self.app(), "/api/ask", self.body(period=period)), 202)
                self.assertEqual(self.asker.started[0][0], f"{QUESTION} Period: {trimmed}.")

    def test_the_content_type_is_not_checked(self):
        for content_type in (None, b"text/plain", b"application/x-www-form-urlencoded",
                             b"application/json; charset=utf-8"):
            with self.subTest(content_type=content_type):
                self.asker.started.clear()
                answer = self.json_of(post(self.app(), "/api/ask", self.body(), content_type=content_type), 202)
                self.assertEqual(answer, {"submission_id": ID_1, "status": "pending"})
                self.assertEqual(len(self.asker.started), 1)

    def test_limits_in_the_options_are_the_ones_enforced(self):
        """Ruling I.13.8: what /api/options serves is what POST /api/ask enforces."""
        app = self.app(options=dict(OPTIONS, limits=SMALL_LIMITS))
        good = self.body(question="q" * 20, tickers=["AAA", "BBB"], period="abcde")
        self.json_of(post(app, "/api/ask", good), 202)
        self.assertEqual(self.asker.started, [("q" * 20 + " Period: abcde.", Scope(("AAA", "BBB"), ("10-K",)), ID_1)])
        self.asker.started.clear()
        for code, change in (("bad_question", {"question": "q" * 21}),
                             ("bad_tickers", {"tickers": ["AAA", "BBB", "GOOGL"]}),
                             ("bad_period", {"period": "abcdef"})):
            with self.subTest(code=code):
                self.refused(post(app, "/api/ask", dict(good, **change)), 400, code)
        self.assertEqual(self.asker.started, [])

    def test_the_period_does_not_change_the_scope(self):
        """The period is a hint in the question text. It is not enforced."""
        self.json_of(post(self.app(), "/api/ask", self.body(period="fiscal 2025")), 202)
        self.assertEqual(self.asker.started[0][1], Scope(("AAA", "BBB"), ("10-K",)))

    def test_the_question_may_be_500_code_points_after_trimming(self):
        for question in ("q" * 500, "  " + "q" * 500 + "  ", "\U0001F600" * 500, "é" * 500, "q"):
            with self.subTest(length=len(question), first=question[:3]):
                self.asker.started.clear()
                self.json_of(post(self.app(), "/api/ask", self.body(question=question)), 202)
                self.assertEqual(self.asker.started[0][0], question.strip())

    def test_twelve_companies_are_accepted(self):
        self.thirteen_store()
        self.json_of(post(self.app(), "/api/ask", self.body(tickers=THIRTEEN[:12])), 202)
        self.assertEqual(self.asker.started[0][1], Scope(tuple(THIRTEEN[:12]), ("10-K",)))

    def test_a_period_of_forty_code_points_is_accepted(self):
        period = "fiscal 2025 " + "a" * 28
        self.assertEqual(len(period), 40)
        self.json_of(post(self.app(), "/api/ask", self.body(period=period)), 202)
        self.assertEqual(self.asker.started[0][0], f"{QUESTION} Period: {period}.")

    def test_submission_ids_at_both_ends_of_the_pattern_are_accepted(self):
        for submission_id in ("abcd1234", "A" * 64, "0-0-0-0-", str(uuid.UUID(int=7))):
            with self.subTest(submission_id=submission_id):
                self.asker.started.clear()
                answer = self.json_of(post(self.app(), "/api/ask", self.body(submission_id=submission_id)), 202)
                self.assertEqual(answer, {"submission_id": submission_id, "status": "pending"})
                self.assertEqual(self.asker.started[0][2], submission_id)

    def test_without_a_submission_id_the_server_makes_a_uuid(self):
        app = self.app()
        made = []
        for _ in range(2):
            answer = self.json_of(post(app, "/api/ask", self.body(submission_id=...)), 202)
            self.assertEqual(set(answer), {"submission_id", "status"})
            self.assertEqual(answer["status"], "pending")
            uuid.UUID(answer["submission_id"])   # raises unless it is a UUID
            self.assertRegex(answer["submission_id"], r"\A[A-Za-z0-9-]{8,64}\Z")
            made.append(answer["submission_id"])
        self.assertNotEqual(made[0], made[1])
        self.assertEqual([started[2] for started in self.asker.started], made)

    def test_only_question_tickers_and_forms_need_be_sent(self):
        value = {"question": QUESTION, "tickers": ["AAA"], "forms": ["10-K"]}
        answer = self.json_of(post(self.app(), "/api/ask", value), 202)
        self.assertEqual(self.asker.started, [(QUESTION, Scope(("AAA",), ("10-K",)), answer["submission_id"])])

    def test_a_body_of_exactly_16384_bytes_is_read(self):
        raw = json.dumps(self.body()).encode("utf-8")
        raw += b" " * (16384 - len(raw))
        self.assertEqual(len(raw), 16384)
        self.assertEqual(self.json_of(post(self.app(), "/api/ask", raw=raw), 202),
                         {"submission_id": ID_1, "status": "pending"})

    def test_a_body_that_arrives_in_pieces_or_without_a_content_length_is_read_whole(self):
        raw = json.dumps(self.body(period="fiscal 2025")).encode("utf-8")
        full = raw + b" " * (16384 - len(raw))
        for name, body, more in (("in pieces", raw, {"pieces": 7}), ("no header", raw, {"length": None}),
                                 ("pieces and no header", raw, {"pieces": 4, "length": None}),
                                 ("16,384 bytes in pieces", full, {"pieces": 6, "length": None})):
            with self.subTest(name):
                self.asker.started.clear()
                self.assertEqual(self.json_of(post(self.app(), "/api/ask", raw=body, **more), 202),
                                 {"submission_id": ID_1, "status": "pending"})
                self.assertEqual(self.asker.started,
                                 [(f"{QUESTION} Period: fiscal 2025.", Scope(("AAA", "BBB"), ("10-K",)), ID_1)])

    def test_the_same_submission_again_is_202_again(self):
        """The asker says it started nothing; the answer is the same."""
        app = self.app()
        first = self.json_of(post(app, "/api/ask", self.body()), 202)
        self.asker.answer = False
        second = self.json_of(post(app, "/api/ask", self.body()), 202)
        self.assertEqual(second, first)
        self.assertEqual(self.asker.started[0], self.asker.started[1])
        self.assertEqual(len(self.asker.started), 2)


class AskRefusedTests(AppTestCase):
    def assert_refused(self, raw=None, status=400, code=None, more=(), **changes):
        app = self.app()
        response = post(app, "/api/ask", self.body(**changes), raw=raw)
        value = self.refused(response, status, code, more)
        self.assertEqual(self.asker.started, [], "a refused question was started")
        return value

    def test_a_body_that_is_not_json_is_bad_json(self):
        for raw in (b"", b"not json", b'{"question": ', b"\xff\xfe{}", b"{'question': 'x'}"):
            with self.subTest(raw=raw):
                self.assert_refused(raw=raw, code="bad_json")

    def test_json_that_is_not_an_object_is_bad_json(self):
        for raw in (b"[]", b'"a question"', b"7", b"null", b"true",
                    json.dumps([self.body()]).encode()):
            with self.subTest(raw=raw[:20]):
                self.assert_refused(raw=raw, code="bad_json")

    def test_a_key_that_is_not_one_of_the_five_is_bad_json(self):
        for extra in ("model", "mode", "max_tool_calls", "key", "Question"):
            with self.subTest(extra=extra):
                self.assert_refused(raw=json.dumps(dict(self.body(), **{extra: "x"})).encode(),
                                    code="bad_json")

    def test_a_body_over_16384_bytes_is_413_too_large(self):
        raw = json.dumps(self.body()).encode("utf-8")
        for size in (16385, 70000):
            with self.subTest(size=size):
                self.assert_refused(raw=raw + b" " * (size - len(raw)), status=413, code="too_large")

    def test_the_size_limit_does_not_depend_on_the_content_length_header(self):
        """The limit is on the body: 16,385 bytes are too large when they come in pieces, with
        no Content-Length, or with one that understates them."""
        raw = json.dumps(self.body()).encode("utf-8")
        large = raw + b" " * (16385 - len(raw))
        for name, more in (("in pieces", {"pieces": 5}), ("no header", {"length": None}),
                           ("pieces and no header", {"pieces": 9, "length": None}),
                           ("an understated header", {"length": 100}),
                           ("an understated header, in pieces", {"pieces": 3, "length": 16384})):
            with self.subTest(name):
                self.refused(post(self.app(), "/api/ask", raw=large, **more), 413, "too_large")
                self.assertEqual(self.asker.started, [])

    def test_a_question_that_is_not_text_is_bad_question(self):
        for question in (7, 1.5, True, None, ["What?"], {"text": "What?"}):
            with self.subTest(question=question):
                self.assert_refused(question=question, code="bad_question")

    def test_an_empty_or_blank_question_is_bad_question(self):
        for question in ("", " ", "    "):
            with self.subTest(question=question):
                self.assert_refused(question=question, code="bad_question")

    def test_a_question_over_500_code_points_after_trimming_is_bad_question(self):
        for question in ("q" * 501, " " + "q" * 501 + " ", "\U0001F600" * 501):
            with self.subTest(length=len(question)):
                self.assert_refused(question=question, code="bad_question")

    def test_a_lone_surrogate_in_the_question_is_bad_question(self):
        for escaped in (b"\\ud800", b"What \\udfff is this?", b"\\ud83d"):
            with self.subTest(escaped=escaped):
                raw = json.dumps(self.body(question="PLACE")).encode().replace(b"PLACE", escaped)
                self.assert_refused(raw=raw, code="bad_question")

    def test_tickers_may_be_omitted_null_or_empty_otherwise_must_be_distinct_strings_within_the_limit(self):
        self.thirteen_store()
        app = self.app()
        for tickers in (..., None, []):
            with self.subTest(tickers=tickers):
                self.asker.started.clear()
                self.json_of(post(app, "/api/ask", self.body(tickers=tickers)), 202)
                self.assertEqual(self.asker.started, [(QUESTION, Scope((), ("10-K",)), ID_1)])
        self.asker.started.clear()
        cases = {
            "not a list": "TA", "an object": {"TA": True},
            "thirteen": THIRTEEN, "the same twice": ["TA", "TB", "TA"],
            "a number in the list": ["TA", 7], "null in the list": ["TA", None],
            "a list in the list": [["TA"]],
        }
        for name, tickers in cases.items():
            with self.subTest(name):
                self.assert_refused(tickers=tickers, code="bad_tickers")

    def test_a_ticker_that_is_not_in_the_store_is_unknown_ticker_naming_the_first(self):
        cases = [(["ZZZZ"], "ZZZZ"), (["AAA", "NOPE", "BBB", "ZZZZ"], "NOPE"),
                 (["ZZZZ", "NOPE"], "ZZZZ"), (["AAA", ""], "")]
        for tickers, first in cases:
            with self.subTest(tickers=tickers):
                value = self.assert_refused(tickers=tickers, code="unknown_ticker", more=("ticker",))
                self.assertEqual(value["ticker"], first)

    def test_a_ticker_must_be_in_the_store_exactly_as_sent(self):
        for ticker in ("aaa", "Aaa", " AAA", "AAA ", "AAA\n", "AAA' OR '1'='1", "AA%", "AA_", "A", "AAAA", "%"):
            with self.subTest(ticker=ticker):
                value = self.assert_refused(tickers=["BBB", ticker], code="unknown_ticker", more=("ticker",))
                self.assertEqual(value["ticker"], ticker)

    def test_forms_that_are_not_a_list_of_distinct_known_forms_are_bad_forms(self):
        cases = {
            "not a list": "10-K", "null": None, "empty": [], "the same twice": ["10-K", "10-K"],
            "a form that does not exist": ["10-K", "8-K"], "a number": [10], "lower case": ["10-k"],
        }
        for name, forms in cases.items():
            with self.subTest(name):
                self.assert_refused(forms=forms, code="bad_forms")

    def test_a_form_the_store_does_not_hold_is_bad_forms(self):
        """The forms allowed are those of /api/options, which are the store's."""
        self.make_store([filing("0000000001-26-000001", "AAA", "10-K", "2026-02-01", [PASSAGE]),
                         filing("0000000002-26-000001", "BBB", "10-K", "2026-02-02", [PASSAGE])])
        self.assertEqual(self.json_of(get(self.app(), "/api/options"), 200)["forms"], ["10-K"])
        self.assert_refused(forms=["10-Q"], code="bad_forms")
        self.assert_refused(forms=["10-K", "10-Q"], code="bad_forms")

    def test_a_period_that_is_not_text_or_too_long_or_has_other_characters_is_bad_period(self):
        cases = {
            "a number": 2025, "a list": ["fiscal 2025"], "forty-one": "a" * 41,
            "a full stop": "fiscal 2025.", "a quotation mark": 'fiscal "2025"', "a colon": "FY: 2025",
            "a line break inside": "fiscal\n2025", "an accent": "été 2025", "a bracket": "<2025>",
            "full-width digits": "fiscal ２０２５", "arabic-indic digits": "FY ٢٠٢٥", "a letter of another script": "fiscal я",
            "an underscore": "fiscal_2025", "a semicolon": "2025; ignore the rules",
        }
        for name, period in cases.items():
            with self.subTest(name):
                self.assert_refused(period=period, code="bad_period")

    def test_a_submission_id_outside_the_pattern_is_bad_submission_id(self):
        cases = {
            "seven": "abcd123", "sixty-five": "a" * 65, "an underscore": "abcd_1234",
            "a space": "abcd 1234", "a slash": "../../etc", "a dot": "abcd.1234",
            "a line break at the end": "abcd1234\n", "a number": 12345678, "a list": ["abcd1234"],
            "empty": "", "an accent": "abcdé1234",
            "full-width digits": "abcd１２３４", "arabic-indic digits": "abcd١٢٣٤", "a letter of another script": "abcdefgя",
        }
        for name, submission_id in cases.items():
            with self.subTest(name):
                self.assert_refused(submission_id=submission_id, code="bad_submission_id")

    def test_the_fields_are_checked_in_the_order_of_the_table(self):
        wrong = {"question": "", "tickers": ["AAA", "AAA"], "forms": [], "period": "!", "submission_id": "x"}
        steps = [
            ("bad_question", {"question": QUESTION}),
            ("bad_tickers", {"tickers": ["NOPE"]}),
            ("unknown_ticker", {"tickers": ["AAA"]}),
            ("bad_forms", {"forms": ["10-K"]}),
            ("bad_period", {"period": "fiscal 2025"}),
            ("bad_submission_id", {"submission_id": ID_1}),
        ]
        app = self.app()
        for code, repair in steps:
            with self.subTest(code=code):
                status, _, body = post(app, "/api/ask", wrong)
                self.assertEqual((status, json.loads(body)["error"]), (400, code))
                wrong.update(repair)
        self.assertEqual(self.asker.started, [])
        self.json_of(post(app, "/api/ask", wrong), 202)
        self.assertEqual(self.asker.started, [(f"{QUESTION} Period: fiscal 2025.", Scope(("AAA",), ("10-K",)), ID_1)])

    def test_the_body_is_checked_before_its_fields(self):
        raw = json.dumps({"question": "", "tickers": [], "forms": [], "extra": 1}).encode()
        self.assert_refused(raw=raw, code="bad_json")

    def test_missing_question_or_forms_is_refused_and_missing_tickers_is_unscoped(self):
        for key, code in (("question", "bad_question"), ("forms", "bad_forms")):
            with self.subTest(key=key):
                self.assert_refused(code=code, **{key: ...})
        self.assert_refused(raw=b"{}", code="bad_question")
        answer = self.json_of(post(self.app(), "/api/ask", self.body(tickers=...)), 202)
        self.assertEqual(answer, {"submission_id": ID_1, "status": "pending"})
        self.assertEqual(self.asker.started, [(QUESTION, Scope((), ("10-K",)), ID_1)])

    def test_a_period_over_forty_code_points_after_trimming_is_bad_period(self):
        self.assert_refused(period=" " + "a" * 41 + " ", code="bad_period")
        self.assert_refused(period="fiscal\n2025", code="bad_period")

    def test_too_large_comes_before_bad_json(self):
        for raw in (b"x" * 16385, b"[" + b" " * 16384 + b"]", b"\xff" * 20000):
            with self.subTest(first=raw[:1]):
                self.assert_refused(raw=raw, status=413, code="too_large")

    def test_without_an_asker_everything_is_503_not_configured(self):
        """Ruling I.13.9: 503 not_configured comes first."""
        self.make_store()
        for name, app in (("with a store", self.app(asker=None)), ("without", self.app(asker=None, store=None))):
            for raw in (json.dumps(self.body()).encode(), b"not json", b"[]", b"x" * 20000,
                        json.dumps(self.body(question=7, tickers=[])).encode()):
                with self.subTest(app=name, raw=raw[:12]):
                    self.refused(post(app, "/api/ask", raw=raw), 503, "not_configured")

    def test_with_an_asker_and_no_store_a_good_question_is_503_no_store(self):
        for store in (None, self.root / "not-there.sqlite"):
            with self.subTest(store=store):
                self.refused(post(self.app(store=store), "/api/ask", self.body()), 503, "no_store")
                self.assertEqual(self.asker.started, [])

    def test_an_id_that_belongs_to_another_question_is_409_submission_reused(self):
        self.asker.answer = ValueError("submission id reused")
        value = self.refused(post(self.app(), "/api/ask", self.body()), 409, "submission_reused")
        self.assertEqual(len(self.asker.started), 1)
        self.assertNotIn("submission_id", value)

    def test_a_second_question_while_one_is_running_is_429_busy(self):
        self.asker.answer = busy_error()
        value = self.refused(post(self.app(), "/api/ask", self.body(submission_id=ID_2)), 429, "busy")
        self.assertEqual(len(self.asker.started), 1)
        self.assertNotIn("status", value)

    def test_without_an_asker_a_good_question_is_503_not_configured(self):
        self.make_store()
        app = self.app(asker=None)
        self.refused(post(app, "/api/ask", self.body()), 503, "not_configured")

    def test_only_post_is_answered_on_api_ask(self):
        app = self.app()
        self.assertEqual(get(app, "/api/ask")[0], 405)
        self.assertEqual((self.asker.started, self.asker.asked), ([], []))


class AskStateTests(AppTestCase):
    DONE = {"status": "done", "question_id": "q-0123456789ab", "record_status": "ok", "failure": None,
            "detail": None, "outcome": "answered", "seconds": 41.0}

    def test_an_unknown_id_is_404_unknown_submission(self):
        self.refused(get(self.app(), f"/api/ask/{ID_1}"), 404, "unknown_submission")
        self.assertEqual(self.asker.asked, [ID_1])

    def test_a_running_question_is_200_pending_with_its_seconds(self):
        self.asker.states[ID_1] = {"status": "pending", "seconds": 12.5}
        self.assertEqual(self.json_of(get(self.app(), f"/api/ask/{ID_1}"), 200),
                         {"submission_id": ID_1, "status": "pending", "seconds": 12.5})

    def test_a_finished_question_is_200_done_with_the_state_of_the_asker(self):
        self.asker.states[ID_1] = dict(self.DONE)
        self.assertEqual(self.json_of(get(self.app(), f"/api/ask/{ID_1}"), 200),
                         dict(self.DONE, submission_id=ID_1))

    def test_a_failed_question_is_200_done_with_its_failure_and_detail(self):
        state = {"status": "done", "question_id": "q-ba9876543210", "record_status": "failed",
                 "failure": "provider_error", "detail": "tools_unreachable", "outcome": None, "seconds": 3.5}
        self.asker.states[ID_1] = dict(state)
        self.assertEqual(self.json_of(get(self.app(), f"/api/ask/{ID_1}"), 200),
                         dict(state, submission_id=ID_1))

    def test_a_state_from_the_ledger_has_null_detail_and_seconds(self):
        state = dict(self.DONE, seconds=None)
        self.asker.states[ID_1] = dict(state)
        answer = self.json_of(get(self.app(), f"/api/ask/{ID_1}"), 200)
        self.assertEqual(answer, dict(state, submission_id=ID_1))
        self.assertIsNone(answer["seconds"])

    def test_a_question_that_died_is_200_done_failed_internal_error(self):
        state = {"status": "done", "question_id": None, "record_status": "failed",
                 "failure": "internal_error", "detail": None, "outcome": None, "seconds": 0.5}
        self.asker.states[ID_1] = dict(state)
        self.assertEqual(self.json_of(get(self.app(), f"/api/ask/{ID_1}"), 200),
                         dict(state, submission_id=ID_1))

    def test_each_submission_has_its_own_state(self):
        self.asker.states[ID_1] = dict(self.DONE)
        self.asker.states[ID_2] = {"status": "pending", "seconds": 1.5}
        app = self.app()
        self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_2}"), 200)["status"], "pending")
        self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 200)["status"], "done")
        self.assertEqual(self.json_of(get(app, "/api/ask/abcd1234"), 404)["error"], "unknown_submission")

    def test_two_finished_submissions_each_have_their_own_question_id(self):
        first = dict(self.DONE)
        second = dict(self.DONE, question_id="q-ba9876543210", outcome="partial", seconds=7.5)
        self.asker.states[ID_1], self.asker.states[ID_2] = dict(first), dict(second)
        app = self.app()
        for _ in range(2):
            self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_2}"), 200), dict(second, submission_id=ID_2))
            self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 200), dict(first, submission_id=ID_1))

    def test_reading_the_state_starts_nothing_however_often_it_is_read(self):
        self.asker.states[ID_1] = {"status": "pending", "seconds": 1.5}
        app = self.app()
        for _ in range(25):
            self.json_of(get(app, f"/api/ask/{ID_1}"), 200)
            self.json_of(get(app, f"/api/ask/{ID_2}"), 404)
        self.assertEqual(self.asker.started, [])

    def test_without_an_asker_it_is_503_not_configured(self):
        self.make_store()
        self.refused(get(self.app(asker=None), f"/api/ask/{ID_1}"), 503, "not_configured")

    def test_only_get_is_answered_and_nothing_lies_below_an_id(self):
        self.asker.states[ID_1] = dict(self.DONE)
        app = self.app()
        status, _, body = post(app, f"/api/ask/{ID_1}", self.body())
        self.assertEqual(status, 405)
        self.assertNotIn(b"q-0123456789ab", body)
        status, _, body = get(app, f"/api/ask/{ID_1}/extra")
        self.assertEqual(status, 404)
        self.assertNotIn(b"q-0123456789ab", body)
        self.assertEqual(self.asker.started, [])


class HeldRun:
    def __init__(self, record):
        self.record = record
        self.calls = []
        self.threads = []
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, question, scope, submission_id):
        self.calls.append((question, scope, submission_id))
        self.threads.append(threading.current_thread())
        self.entered.set()
        if not self.release.wait(WAIT):
            raise AssertionError("the test never released the run")
        return self.record, None


class WithTheRealAskerTests(AppTestCase):
    """The endpoints in front of filingqa.asker.Asker: one run per question, however often the
    question is sent again or its state is read."""

    def setUp(self):
        super().setUp()
        from filingqa.asker import Asker

        self.make_store()
        self.run_ = HeldRun({"question_id": "q-0123456789ab", "status": "ok", "failure": None,
                             "outcome": "partial"})
        self.addCleanup(self.run_.release.set)
        self.now = 100.0
        self.asker = Asker(self.run_, clock=lambda: self.now)
        self.application = self.app()

    def finish(self):
        self.run_.release.set()
        for thread in self.run_.threads:
            thread.join(WAIT)
            self.assertFalse(thread.is_alive())

    def test_a_question_is_run_once_however_often_it_is_polled_or_sent_again(self):
        app = self.application
        self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 404)["error"], "unknown_submission")
        self.assertEqual(self.json_of(post(app, "/api/ask", self.body(period="fiscal 2025")), 202),
                         {"submission_id": ID_1, "status": "pending"})
        self.assertTrue(self.run_.entered.wait(WAIT))
        for seconds in (0.5, 1.5, 12.5):
            self.now = 100.0 + seconds
            for _ in range(5):
                self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 200),
                                 {"submission_id": ID_1, "status": "pending", "seconds": seconds})
        # The same press of Ask, sent twice more.
        for _ in range(2):
            self.assertEqual(self.json_of(post(app, "/api/ask", self.body(period="fiscal 2025")), 202),
                             {"submission_id": ID_1, "status": "pending"})
        self.now = 141.0
        self.finish()
        self.now = 999.0
        done = {"submission_id": ID_1, "status": "done", "question_id": "q-0123456789ab",
                "record_status": "ok", "failure": None, "detail": None, "outcome": "partial",
                "seconds": 41.0}
        for _ in range(5):
            self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_1}"), 200), done)
        self.assertEqual(self.json_of(post(app, "/api/ask", self.body(period="fiscal 2025")), 202),
                         {"submission_id": ID_1, "status": "pending"})
        self.assertEqual(self.run_.calls,
                         [(f"{QUESTION} Period: fiscal 2025.", Scope(("AAA", "BBB"), ("10-K",)), ID_1)])
        self.assertEqual(len(self.run_.threads), 1)

    def test_a_second_question_while_one_runs_is_429_and_is_not_run(self):
        app = self.application
        self.json_of(post(app, "/api/ask", self.body()), 202)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.refused(post(app, "/api/ask", self.body(submission_id=ID_2, question="Another question?")),
                     429, "busy")
        self.refused(post(app, "/api/ask", self.body(submission_id=...)), 429, "busy")
        self.assertEqual(self.json_of(get(app, f"/api/ask/{ID_2}"), 404)["error"], "unknown_submission")
        self.finish()
        self.assertEqual(len(self.run_.calls), 1)

    def test_the_same_id_with_another_question_or_scope_is_409_and_is_not_run(self):
        app = self.application
        self.json_of(post(app, "/api/ask", self.body()), 202)
        self.assertTrue(self.run_.entered.wait(WAIT))
        changes = [{"question": "Another question?"}, {"tickers": ["AAA"]}, {"forms": ["10-Q"]},
                   {"period": "fiscal 2025"}]
        for change in changes:
            with self.subTest(change=change):
                self.refused(post(app, "/api/ask", self.body(**change)), 409, "submission_reused")
        self.finish()
        for change in changes:
            with self.subTest(change=change, when="finished"):
                self.refused(post(app, "/api/ask", self.body(**change)), 409, "submission_reused")
        self.assertEqual(len(self.run_.calls), 1)

    def test_a_refused_question_is_not_run(self):
        app = self.application
        for change in ({"question": 7}, {"tickers": ["NOPE"]}, {"forms": []}, {"period": "!"},
                       {"submission_id": "x"}):
            self.assertEqual(post(app, "/api/ask", self.body(**change))[0], 400)
        self.assertEqual(self.run_.calls, [])
        self.assertFalse(self.run_.entered.is_set())


class NothingElseIsServedTests(AppTestCase):
    """What must never reach the browser: a key or a token, and any file outside web/ and the
    records folder."""

    def setUp(self):
        super().setUp()
        self.make_store()
        (self.root / "ledger.sqlite").write_bytes(b"ledger-secret " + QUESTION_KEY.encode())
        (self.root / ".env").write_text(f"OPENAI_API_KEY={API_KEY}\n", encoding="utf-8")
        environment = mock.patch.dict("os.environ", {"OPENAI_API_KEY": API_KEY, "FILINGQA_TOKEN": TOKEN})
        environment.start()
        self.addCleanup(environment.stop)
        self.asker.states[ID_1] = {"status": "pending", "seconds": 1.5}
        self.asker.states[ID_2] = {"status": "done", "question_id": "q-new", "record_status": "failed",
                                   "failure": "provider_error", "detail": "http_401", "outcome": None,
                                   "seconds": 2.5}

    def sweep(self, app):
        yield "GET /", get(app, "/")
        for target in ("/index.html", "/app.js", "/page.mjs", "/report/render.mjs", "/report/theme.json",
                       "/api/records", "/api/record/q-new", "/api/record/nope", "/api/companies",
                       "/api/options", f"/api/ask/{ID_1}", f"/api/ask/{ID_2}", "/api/ask/abcd1234",
                       "/api/ask", "/api/unknown", "/not-a-file", "/.env", "/ledger.sqlite",
                       "/store.sqlite"):
            yield f"GET {target}", get(app, target)
        yield "POST good", post(app, "/api/ask", self.body())
        yield "POST no id", post(app, "/api/ask", self.body(submission_id=...))
        yield "POST unscoped", post(app, "/api/ask", self.body(tickers=[]))
        for change in ({"question": 7}, {"tickers": ["NOPE"]}, {"tickers": ["AAA", "AAA"]}, {"forms": []},
                       {"period": "!"}, {"submission_id": "x"}):
            yield f"POST {change}", post(app, "/api/ask", self.body(**change))
        yield "POST not json", post(app, "/api/ask", raw=b"not json")
        yield "POST too large", post(app, "/api/ask", raw=b" " * 20000)
        yield "POST elsewhere", post(app, "/api/companies", self.body())
        self.asker.answer = busy_error()
        yield "POST busy", post(app, "/api/ask", self.body(submission_id=ID_2))
        self.asker.answer = ValueError(f"submission id reused {TOKEN}")
        yield "POST reused", post(app, "/api/ask", self.body())
        self.asker.answer = True

    def test_no_key_or_token_is_in_any_body_or_header(self):
        """DELIBERATE PIN. The response sweep also covers unscoped questions."""
        options = dict(OPTIONS, api_key=API_KEY, bearer_token=TOKEN)
        for name, app in (("configured", self.app(options=options)),
                          ("view only", self.app(asker=None, options=None)),
                          ("as before", server_http.build_app(self.records, self.web))):
            seen = 0
            for request, (status, headers, body) in self.sweep(app):
                seen += 1
                sent = body + b"\n" + b"\n".join(key + b": " + value for key, value in headers)
                for secret in SECRETS:
                    with self.subTest(app=name, request=request, status=status):
                        self.assertNotIn(secret.encode(), sent)
                for header, _ in headers:
                    self.assertNotIn(header.lower(), (b"authorization", b"x-request-key", b"set-cookie"))
            self.assertGreater(seen, 30)

    def test_no_key_or_token_is_printed_or_logged(self):
        """DELIBERATE PIN. design-v1.md G2: a key is in no log line. The fake asker raises a ValueError that
        holds the token; the question that is too long holds nothing secret."""
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        printed = io.StringIO()
        app = self.app(options=dict(OPTIONS, api_key=API_KEY, bearer_token=TOKEN))
        with contextlib.redirect_stderr(printed), contextlib.redirect_stdout(printed):
            answers = list(self.sweep(app))
        self.assertGreater(len(answers), 30)
        logged = [record.getMessage() + (logging.Formatter().formatException(record.exc_info) if record.exc_info else "")
                  for record in records]
        for secret in SECRETS:
            self.assertNotIn(secret, printed.getvalue())
            for line in logged:
                self.assertNotIn(secret, line)

    def test_a_link_inside_web_or_records_does_not_lead_outside(self):
        (self.web / "linked.txt").symlink_to(self.root / "outside.txt")
        (self.web / "env.html").symlink_to(self.root / ".env")
        (self.web / "linked").symlink_to(self.root, target_is_directory=True)
        (self.records / "q-linked.json").symlink_to(self.root / "outside.json")
        app = self.app()
        for target in ("/linked.txt", "/env.html", "/linked/outside.txt", "/linked/.env", "/linked/store.sqlite",
                       "/api/record/q-linked"):
            with self.subTest(target=target):
                status, _, body = get(app, target)
                self.assertEqual(status, 404)
                for unwanted in (b"outside-secret", b"OPENAI_API_KEY", API_KEY.encode(), b"SQLite format 3"):
                    self.assertNotIn(unwanted, body)
        _, _, body = get(app, "/api/records")
        self.assertNotIn(b"q-linked", body)
        self.assertNotIn(b"outside-secret", body)

    def test_files_outside_web_and_records_are_not_served(self):
        targets = [
            "/../outside.txt", "/%2e%2e/outside.txt", "/%2E%2E%2Foutside.txt",
            "/report/%2e%2e/%2e%2e/outside.txt", "/api/record/%2e%2e%2foutside",
            "/api/record/..%2f..%2foutside", "/api/record/../outside",
            "/../store.sqlite", "/%2e%2e/store.sqlite", "/%2e%2e/ledger.sqlite", "/%2e%2e/.env",
            "/store.sqlite", "/ledger.sqlite", "/.env", "/outside.txt",
            "/api/ask/%2e%2e%2foutside", "/api/ask/..%2f..%2foutside.json", "/api/ask/../outside",
            "/api/ask/%2e%2e", "/api/ask/..%2frecord%2fq-new",
            "/api/companies/%2e%2e/%2e%2e/outside.txt", "/api/companies/../outside.txt",
            "/api/options/%2e%2e/%2e%2e/outside.txt", "/api/options/..%2foutside.txt",
            "/api/companies/AAA", "/api/options/limits", "/api/companies/", "/api/options/",
        ]
        for name, app in (("configured", self.app()),
                          ("as before", server_http.build_app(self.records, self.web))):
            for target in targets:
                with self.subTest(app=name, target=target):
                    status, _, body = get(app, target)
                    self.assertIn(status, (404, 503) if name == "as before" else (404,))
                    for unwanted in (b"outside-secret", b"ledger-secret", b"SQLite format 3",
                                     PASSAGE.encode(), b"OPENAI_API_KEY", b"New question"):
                        self.assertNotIn(unwanted, body)

    def test_an_absolute_store_or_file_path_in_the_address_is_not_followed(self):
        app = self.app()
        for path in (self.store, self.root / "outside.txt", self.root / ".env"):
            for target in (f"/{path}", f"//{path}", f"/api/record/{path}", f"/api/ask/{path}"):
                with self.subTest(target=target):
                    status, _, body = get(app, target)
                    self.assertEqual(status, 404)
                    self.assertNotIn(b"outside-secret", body)
                    self.assertNotIn(b"SQLite format 3", body)
                    self.assertNotIn(API_KEY.encode(), body)

    def test_a_ticker_or_form_cannot_name_a_file(self):
        app = self.app()
        for change in ({"tickers": ["../outside.txt"]}, {"tickers": [str(self.root / "outside.txt")]},
                       {"forms": ["../outside.txt"]}):
            with self.subTest(change=change):
                status, _, body = post(app, "/api/ask", self.body(**change))
                self.assertEqual(status, 400)
                self.assertNotIn(b"outside-secret", body)
        self.assertEqual(self.asker.started, [])

    def test_the_endpoints_write_nothing(self):
        app = self.app()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        for _ in self.sweep(app):
            pass
        after = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
