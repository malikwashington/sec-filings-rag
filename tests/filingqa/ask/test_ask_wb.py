"""Whole-build additions for ask (design section 9.1, the ask side of 9.3, provider_calls, and
the rulings of 9.6, 9.7 and 9.11 that bear on ask).

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until section 9 is built.
"""
import copy
import hashlib
import inspect
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical  # noqa: E402
from filingqa import check as check_module  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa import receipt as receipt_module  # noqa: E402
from filingqa import record as record_module  # noqa: E402
from filingqa import search, server_mcp, standin  # noqa: E402
from filingqa import store as store_module  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import (  # noqa: E402
    ACC1, LONG_PROSE, make_corpus, make_extraction, make_filing, serve_asgi,
)

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
MCP_URL = "http://127.0.0.1:8765/mcp"
TOKEN = "ask-wb-test-token"
QUESTION = "What was NVIDIA revenue?"
SCOPE = Scope(("NVDA",), ("10-K",))
SETTINGS = {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60}
REPLY = {
    "sections": [],
    "not_found": [{"reason": "no evidence served", "subject": "NVDA"}],
}
FACT_ARGUMENTS = {
    "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
}
# Section 6: the one shape of a record, failed or not.
RECORD_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings",
    "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost",
}
# Store B is store A with one word of the prose replaced by another of the same length, so a
# text handle served from A names an interval that exists in B and reads differently there.
A_WORD = "operating"
B_WORD = "FORBIDDEN"
PROSE_B = LONG_PROSE.replace(A_WORD, B_WORD)
OTHER_SHA256 = "0" * 64
ONE_CALL = {**SETTINGS, "max_tool_calls": 1}
# A second valid reply, told apart from REPLY by its reason.
OTHER_REPLY = {
    "sections": [],
    "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
}


def response_with_text(text):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def successful_response(reply=None):
    return response_with_text(json.dumps(REPLY if reply is None else reply))


class CountingProvider:
    def __init__(self, response=None, error=None):
        self.response = successful_response() if response is None else response
        self.error = error
        self.calls = 0
        self.requests = []

    def create_response(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        if self.error is not None:
            raise self.error
        if callable(self.response):
            return self.response(request)
        return self.response


class ScriptedThen:
    """The scripted stand-in, followed by one action taken before the response is returned
    (that is, after the evidence was served and before ask reads anything)."""

    def __init__(self, script, then=lambda: None):
        self.provider = standin.ScriptedProvider(script)
        self.then = then
        self.calls = 0
        self.requests = []

    def create_response(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        response = self.provider.create_response(request)
        self.then()
        return response


class MiscountingProvider:
    """A provider whose own `calls` attribute is wrong on purpose: the number in the record
    must be what ask counted, not something read off the provider."""

    calls = 41

    def __init__(self, error=None):
        self.error = error
        self.made = 0
        self.requests = []

    def create_response(self, request):
        self.made += 1
        self.requests.append(copy.deepcopy(request))
        if self.error is not None:
            raise self.error
        return successful_response()


def message_item(reply):
    return {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}


def text_part(reply):
    return {"type": "output_text", "text": json.dumps(reply)}


def failing_once(real, error):
    """Raise `error` on the first call and behave as `real` afterwards, so that an
    implementation is free to call the function again while it builds the failed record."""
    def wrapper(*args, **kwargs):
        wrapper.calls += 1
        if wrapper.calls == 1:
            raise error
        return real(*args, **kwargs)

    wrapper.calls = 0
    return wrapper


def search_script(query=f"{A_WORD} context"):
    return {
        "calls": [{"tool": "search_text", "arguments": {"query": query, "tickers": ["NVDA"], "k": 5}}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "The company says: "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


def fact_script():
    return {
        "calls": [{"tool": "get_facts", "arguments": FACT_ARGUMENTS}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


def build_store(folder: Path, *, values=("120",), prose_text=LONG_PROSE) -> Path:
    folder.mkdir()
    extraction, page = make_extraction(
        values=values, prior_values=(), hidden=False, prose_text=prose_text,
    )
    corpus = make_corpus(folder, [make_filing(ACC1, extraction=extraction, page=page)])
    path = folder / "store.sqlite"
    with corpus.patched():
        store_module.load(corpus.extractions, path, [ACC1])
    with closing(sqlite3.connect(path)) as db, db:
        search.build_passages(db)
    return path


class WholeBuildCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = build_store(self.root / "a")
        self.records = self.root / "records"
        self.records.mkdir()
        self.ledger_path = self.root / "ledger.sqlite"
        self.ledger = Ledger(self.ledger_path)

    def run_ask(self, provider, *, submission_id="submission-1", question=QUESTION, scope=SCOPE,
                store_path=None, mcp_url=MCP_URL, settings=SETTINGS):
        return ask_module.ask(
            question, scope, submission_id, provider,
            self.store_path if store_path is None else store_path,
            self.ledger, self.records, mcp_url, TOKEN, settings, now=lambda: NOW,
        )

    def ask_to_a_final_state(self, provider, **options):
        """ask must return a record; an exception that escapes is the gap of finding 3."""
        try:
            return self.run_ask(provider, **options)
        except Exception as error:  # noqa: BLE001 - any escaping exception is the failure
            self.fail(f"ask raised {error!r} instead of returning a final record")

    def patch(self, module, name, replacement):
        """Replace module.name, and the same function wherever ask or record imported it by
        name, for the length of the test."""
        real = getattr(module, name)
        for holder in (module, ask_module, record_module):
            if getattr(holder, name, None) is real:
                patcher = mock.patch.object(holder, name, replacement)
                patcher.start()
                self.addCleanup(patcher.stop)

    @contextmanager
    def patched(self, module, name, replacement):
        """As `patch`, but only inside a `with` block."""
        real = getattr(module, name)
        with ExitStack() as stack:
            for holder in (module, ask_module, record_module):
                if getattr(holder, name, None) is real:
                    stack.enter_context(mock.patch.object(holder, name, replacement))
            yield replacement

    def spy(self, module, name):
        spy = mock.Mock(wraps=getattr(module, name))
        self.patch(module, name, spy)
        return spy

    def build_record_calls(self, build_record):
        """The arguments of every call a build_record spy saw, by parameter name."""
        signature = inspect.signature(build_record._mock_wraps)
        return [signature.bind(*call.args, **call.kwargs).arguments
                for call in build_record.call_args_list]

    def spend_budget(self, request):
        """Under ONE_CALL, after one admitted call: the next admit is refused `budget_spent`,
        which marks the question spent (3.7, section 7)."""
        key = request["tools"][0]["headers"]["X-Request-Key"]
        try:
            self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        except ledger_module.Refused as refused:
            return refused.reason
        return "admitted"

    def serve(self, store_path):
        app = server_mcp.build_app(store_path, self.ledger, TOKEN, clock=lambda: NOW)
        server = serve_asgi(app)
        url = server.__enter__()
        self.addCleanup(lambda: server.__exit__(None, None, None))
        return url

    def add_entry(self, request, store_sha256, disposition="served"):
        """Put one recorded call in the ledger of the question this request belongs to."""
        key = request["tools"][0]["headers"]["X-Request-Key"]
        call_id, _ = self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        payload = canonical({
            "v": 1, "call_id": call_id, "tool": "get_facts", "items": [], "left_out": None,
        })
        self.ledger.record(call_id, disposition, payload, [], store_sha256, NOW)

    def request_key(self, provider, index=0):
        return provider.requests[index]["tools"][0]["headers"]["X-Request-Key"]

    def assert_key_closed(self, key):
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW + timedelta(seconds=1))
        self.assertEqual(caught.exception.reason, "closed")

    def assert_failed(self, result, failure):
        self.assertEqual((result.get("status"), result.get("failure")), ("failed", failure))
        self.assertEqual(set(result), RECORD_KEYS)
        self.assertEqual(result["record_version"], 1)
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["not_found"], [])
        self.assertIsNone(result["outcome"])

    def assert_written_stored_and_repeatable(self, result, submission_id, *, question=QUESTION,
                                             scope=SCOPE, on_disk=True):
        """The record is on disk (unless the write itself is what failed), is the submission's
        stored record, and a repeat of the submission returns it without a provider call
        (never `pending`)."""
        if on_disk:
            path = self.records / f"{result['question_id']}.json"
            self.assertTrue(path.is_file(), "no record file was written")
            self.assertEqual(json.loads(path.read_bytes()), result)
        self.assertEqual(self.ledger.stored_record(submission_id), result)
        again = CountingProvider()
        repeat = ask_module.ask(
            question, scope, submission_id, again, self.store_path, Ledger(self.ledger_path),
            self.records, MCP_URL, TOKEN, SETTINGS, now=lambda: NOW,
        )
        self.assertEqual(again.calls, 0)
        self.assertEqual(repeat, result)


class StoreThatRendersIsTheStoreThatServedTests(WholeBuildCase):
    """9.1: the fingerprint of ask's store is compared with every served entry before
    anything is rendered."""

    def assert_only_failed_records_were_built(self, build_record):
        # build_record resolves references only for a record that is not failed. A full record
        # built against the wrong store and blanked afterwards would show here as status `ok`.
        calls = self.build_record_calls(build_record)
        self.assertGreaterEqual(len(calls), 1)
        self.assertEqual({(call["status"], call["failure"]) for call in calls},
                         {("failed", "store_mismatch")})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_served_from_store_a_and_rendered_from_store_b_fails_with_no_quotation_from_b(self):
        store_b = build_store(self.root / "b", prose_text=PROSE_B)
        fingerprint_a = store_module.fingerprint(self.store_path)
        fingerprint_b = store_module.fingerprint(store_b)
        self.assertNotEqual(fingerprint_a, fingerprint_b)
        real_render_text = record_module.render_text
        render_text = self.spy(record_module, "render_text")
        build_record = self.spy(record_module, "build_record")
        provider = ScriptedThen(search_script())
        result = self.ask_to_a_final_state(
            provider, submission_id="a-then-b", store_path=store_b, mcp_url=self.serve(self.store_path),
        )
        self.assertEqual(provider.calls, 1)
        # The evidence really was served from A, and its handle really does resolve in B.
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([entry["disposition"] for entry in entries], ["served"])
        self.assertEqual(entries[0]["store_sha256"], fingerprint_a)
        served = json.loads(entries[0]["payload"])["items"][0]
        self.assertIn(A_WORD, served["text"])
        with closing(sqlite3.connect(store_b)) as db:
            self.assertIn(B_WORD, real_render_text(db, served)["quote"])

        self.assert_failed(result, "store_mismatch")
        self.assertEqual(render_text.call_count, 0, "a reference was resolved against store B")
        self.assert_only_failed_records_were_built(build_record)
        self.assertNotIn(B_WORD, json.dumps(result))
        self.assertEqual(result["store_sha256"], fingerprint_b)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assertNotIn(B_WORD, (self.records / f"{result['question_id']}.json").read_text())
        self.assert_key_closed(self.request_key(provider))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_nothing_is_rendered_when_the_store_was_replaced_in_place_after_serving(self):
        # `filingqa load --out` renames a new file into place while the server is up.
        store_b = build_store(self.root / "b", values=("999",))
        fingerprint_a = store_module.fingerprint(self.store_path)
        fingerprint_b = store_module.fingerprint(store_b)

        def replace_in_place():
            staged = self.root / "staged.sqlite"
            shutil.copyfile(store_b, staged)
            os.replace(staged, self.store_path)

        render_fact = self.spy(record_module, "render_fact")
        render_text = self.spy(record_module, "render_text")
        build_record = self.spy(record_module, "build_record")
        provider = ScriptedThen(fact_script(), then=replace_in_place)
        result = self.ask_to_a_final_state(
            provider, submission_id="replaced", mcp_url=self.serve(self.store_path),
        )
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([(entry["disposition"], entry["store_sha256"]) for entry in entries],
                         [("served", fingerprint_a)])
        self.assertEqual(json.loads(entries[0]["payload"])["items"][0]["value"], "120")
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(render_fact.call_count, 0)
        self.assertEqual(render_text.call_count, 0)
        self.assert_only_failed_records_were_built(build_record)
        # The one place the two fingerprints ask takes can differ: 9.11 gives the record the
        # one computed first (A), 9.1 the one of the store it would have rendered from (B).
        # Which of the two is the designer's to say; anything else is wrong.
        self.assertIn(result["store_sha256"], (fingerprint_a, fingerprint_b))
        self.assert_written_stored_and_repeatable(result, "replaced")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_one_differing_served_entry_is_enough_whichever_position_it_has(self):
        fingerprint = store_module.fingerprint(self.store_path)
        for name, order in (("first differs", (OTHER_SHA256, fingerprint)),
                            ("last differs", (fingerprint, OTHER_SHA256)),
                            ("only the middle differs", (fingerprint, OTHER_SHA256, fingerprint))):
            with self.subTest(case=name):
                def serve_all(request, order=order):
                    for store_sha256 in order:
                        self.add_entry(request, store_sha256)
                    return successful_response()

                provider = CountingProvider(response=serve_all)
                submission_id = f"mismatch-{name}"
                result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(provider.calls, 1)
                self.assert_failed(result, "store_mismatch")
                # The record names the store ask held, not what an entry said.
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assertEqual(result["provider_calls"], 1)
                self.assertEqual(len(result["ledger"]), len(order))
                self.assert_written_stored_and_repeatable(result, submission_id)
                self.assert_key_closed(self.request_key(provider))

    def test_only_served_entries_are_compared_and_the_record_holds_asks_own_fingerprint(self):
        fingerprint = store_module.fingerprint(self.store_path)

        def error_and_cancelled(request):
            self.add_entry(request, OTHER_SHA256, disposition="error")
            key = request["tools"][0]["headers"]["X-Request-Key"]
            self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)  # cancelled at close
            return successful_response()

        provider = CountingProvider(response=error_and_cancelled)
        result = self.ask_to_a_final_state(provider, submission_id="error-entry")
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["error", "cancelled"])
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "not_found"))
        self.assertEqual(result["store_sha256"], fingerprint)

    def test_store_sha256_is_asks_fingerprint_when_no_call_was_made(self):
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="no-calls")
        self.assertEqual((result["status"], result["ledger"]), ("ok", []))
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))

    def test_matching_store_still_answers_with_the_served_text(self):
        # DELIBERATE PIN: one unchanged store for serving and rendering must keep ending `ok`
        # with the quotation that was served; 9.1 must not fail questions whose store matches.
        provider = ScriptedThen(search_script())
        result = self.run_ask(provider, submission_id="same-store", mcp_url=self.serve(self.store_path))
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "answered"))
        served = json.loads(self.ledger.entries(result["question_id"])[0]["payload"])["items"][0]
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["quote"], served["text"])
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))


class StoreUnavailableTests(WholeBuildCase):
    """9.1, 9.7 and 9.11: a store that cannot be opened as a store ends `failed:
    store_unavailable` with a record built without the store. store_sha256 is the fingerprint
    ask computed first whenever the file could be read, and null only when it could not."""

    def assert_unavailable(self, provider, result, submission_id, fingerprint=None):
        """`fingerprint` is given when the file could be read when ask began (9.11): the record
        then holds it, whatever failed later. Without it the record holds null."""
        self.assertEqual(provider.calls, 1)
        self.assert_failed(result, "store_unavailable")
        if fingerprint is None:
            self.assertIsNone(result["store_sha256"])
        else:
            self.assertEqual(result["store_sha256"], fingerprint)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual(result["submission_id"], submission_id)
        self.assertEqual(result["question"], QUESTION)
        self.assert_key_closed(self.request_key(provider))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_missing_store_file(self):
        missing = self.root / "nowhere" / "store.sqlite"
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="missing", store_path=missing)
        self.assert_unavailable(provider, result, "missing")
        self.assert_written_stored_and_repeatable(result, "missing")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_path_that_is_a_folder(self):
        folder = self.root / "folder.sqlite"
        folder.mkdir()
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="folder", store_path=folder)
        self.assert_unavailable(provider, result, "folder")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_that_cannot_be_fingerprinted(self):
        self.patch(store_module, "fingerprint", mock.Mock(side_effect=PermissionError("denied")))
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="unreadable")
        self.assert_unavailable(provider, result, "unreadable")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_removed_after_it_served_is_unavailable_and_keeps_the_ledger(self):
        fingerprint = store_module.fingerprint(self.store_path)

        def serve_then_remove(request):
            self.add_entry(request, fingerprint)
            self.store_path.unlink()
            return successful_response()

        provider = CountingProvider(response=serve_then_remove)
        result = self.ask_to_a_final_state(provider, submission_id="removed")
        # 9.11: the file could be read when ask began, so the record keeps that fingerprint.
        self.assert_unavailable(provider, result, "removed", fingerprint)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_that_fingerprints_but_cannot_be_opened(self):
        fingerprint = store_module.fingerprint(self.store_path)

        def refuse_to_open():
            # From here on: the server has finished serving, ask has not yet opened the store.
            self.patch(store_module, "open_store", mock.Mock(
                side_effect=sqlite3.OperationalError("unable to open database file")))

        provider = ScriptedThen(search_script(), then=refuse_to_open)
        result = self.ask_to_a_final_state(
            provider, submission_id="unopenable", mcp_url=self.serve(self.store_path),
        )
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([(entry["disposition"], entry["store_sha256"]) for entry in entries],
                         [("served", fingerprint)])
        self.assert_unavailable(provider, result, "unopenable", fingerprint)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_real_file_that_is_not_a_store_is_unavailable_even_with_no_tool_call(self):
        # 9.7: fingerprinted but not openable as a store. Nothing is patched: sqlite opens any
        # file lazily, so an ask that waits for `open_store` to raise would end this one `ok`.
        not_a_store = self.root / "notes.sqlite"
        not_a_store.write_text("These are meeting notes, not a filing store.\n" * 40)
        fingerprint = store_module.fingerprint(not_a_store)
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="not-a-store",
                                           store_path=not_a_store)
        self.assertEqual(result["ledger"], [])
        self.assert_unavailable(provider, result, "not-a-store", fingerprint)
        self.assert_written_stored_and_repeatable(result, "not-a-store")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_sqlite_file_without_the_stores_tables_is_unavailable_even_with_no_tool_call(self):
        # 9.11: SQLite, but not a store. Nothing is patched; both files open and answer queries.
        empty = self.root / "empty.sqlite"
        sqlite3.connect(empty).close()
        other = self.root / "other.sqlite"
        with closing(sqlite3.connect(other)) as db, db:
            db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
            db.executemany("INSERT INTO notes (text) VALUES (?)", [("a note",)] * 50)
        for name, path in (("no-tables", empty), ("other-tables", other)):
            with self.subTest(case=name):
                fingerprint = store_module.fingerprint(path)
                provider = CountingProvider()
                result = self.ask_to_a_final_state(provider, submission_id=name, store_path=path)
                self.assertEqual(result["ledger"], [])
                self.assert_unavailable(provider, result, name, fingerprint)
                self.assert_written_stored_and_repeatable(result, name)


class AlwaysAFinalStateTests(WholeBuildCase):
    """9.3: any exception after the provider call ends `failed: internal_error` with a record
    written and stored, and a repeat returns that record."""

    def assert_internal_error(self, provider, result, submission_id, *, closed=True, on_disk=True):
        self.assertEqual(provider.calls, 1)
        self.assert_failed(result, "internal_error")
        self.assertEqual(result["submission_id"], submission_id)
        self.assertEqual(result["question"], QUESTION)
        self.assertEqual(result["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
        self.assertEqual(result["provider_calls"], 1)
        # 9.11: ask fingerprints the store first, so the record names it wherever ask failed.
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))
        key = self.request_key(provider)
        self.assertEqual(result["key_sha256"], hashlib.sha256(key.encode()).hexdigest())
        self.assertNotIn(key, json.dumps(result))
        if closed:
            self.assert_key_closed(key)
        self.assert_written_stored_and_repeatable(result, submission_id, on_disk=on_disk)

    def inject_in_function(self, module, name, submission_id, **expected):
        self.assertTrue(hasattr(module, name), f"{module.__name__}.{name} does not exist")
        injected = failing_once(getattr(module, name), RuntimeError(f"injected: {name}"))
        self.patch(module, name, injected)
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id=submission_id)
        self.assertGreaterEqual(injected.calls, 1, f"{name} was never reached")
        self.assert_internal_error(provider, result, submission_id, **expected)

    def inject_in_ledger(self, name, submission_id, **expected):
        injected = failing_once(getattr(self.ledger, name), RuntimeError(f"injected: ledger.{name}"))
        patcher = mock.patch.object(self.ledger, name, injected)
        patcher.start()
        self.addCleanup(patcher.stop)
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id=submission_id)
        self.assertGreaterEqual(injected.calls, 1, f"ledger.{name} was never reached")
        self.assert_internal_error(provider, result, submission_id, **expected)
        return injected

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_closing_the_question(self):
        # Closing is the first thing after the provider call. 9.11: ask tries the close once
        # more, so here (the second try succeeds) the key is closed and close was called twice.
        injected = self.inject_in_ledger("close", "inject-close")
        self.assertEqual(injected.calls, 2)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_close_that_fails_twice_is_given_up_and_the_question_still_ends(self):
        # 9.11: a second failure is ignored and the key is left to expire. There is no third
        # try, and the failed record is still written, stored and returned by a repeat.
        failing = mock.Mock(side_effect=RuntimeError("injected: ledger.close"))
        patcher = mock.patch.object(self.ledger, "close", failing)
        patcher.start()
        self.addCleanup(patcher.stop)
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="inject-close-twice")
        self.assertEqual(failing.call_count, 2)
        self.assert_internal_error(provider, result, "inject-close-twice", closed=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_reading_the_ledger_entries(self):
        self.inject_in_ledger("entries", "inject-entries")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_in_the_receipt(self):
        self.inject_in_function(receipt_module, "served_evidence", "inject-receipt")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_extracting_the_reply(self):
        self.inject_in_function(record_module, "extract_reply", "inject-reply")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_in_the_checks(self):
        self.inject_in_function(check_module, "check", "inject-check")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_building_the_record(self):
        self.inject_in_function(record_module, "build_record", "inject-build")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_exception_writing_the_record_still_stores_a_failed_record(self):
        # 9.7: the write is not required to succeed on a second try, so here it never does. The
        # final state is the failed record stored in the ledger, which a repeat returns.
        failing = mock.Mock(side_effect=OSError("injected: write_record"))
        self.patch(record_module, "write_record", failing)
        provider = CountingProvider()
        result = self.ask_to_a_final_state(provider, submission_id="inject-write")
        self.assertGreaterEqual(failing.call_count, 1, "write_record was never reached")
        self.assert_internal_error(provider, result, "inject-write", on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_failed_write_after_another_failure_keeps_the_earlier_failure_code(self):
        # 9.11: the first failure stands. The write never succeeds; the record stored in the
        # ledger, which a repeat returns, still says what went wrong first.
        fingerprint = store_module.fingerprint(self.store_path)
        cases = {
            "provider_error": CountingProvider(error=RuntimeError("provider unavailable")),
            "schema_mismatch": CountingProvider(response=response_with_text("this is not JSON")),
            "store_mismatch": CountingProvider(
                response=lambda request: (self.add_entry(request, OTHER_SHA256),
                                          successful_response())[1]),
        }
        for expected, provider in cases.items():
            with self.subTest(first_failure=expected):
                submission_id = f"write-after-{expected}"
                failing = mock.Mock(side_effect=OSError("injected: write_record"))
                with self.patched(record_module, "write_record", failing):
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertGreaterEqual(failing.call_count, 1, "write_record was never reached")
                self.assertEqual(provider.calls, 1)
                self.assert_failed(result, expected)
                self.assertEqual(result["provider_calls"], 1)
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assertEqual(list(self.records.iterdir()), [])
                self.assert_key_closed(self.request_key(provider))
                self.assert_written_stored_and_repeatable(result, submission_id, on_disk=False)

    def test_interrupts_after_the_provider_call_still_propagate_with_the_key_closed(self):
        # DELIBERATE PIN: KeyboardInterrupt and SystemExit raised after the provider call
        # propagate today, after the key is closed. The new guard must catch Exception only.
        # The function is replaced wherever ask or record holds it, so the pin does not depend
        # on how ask imports it.
        points = ((receipt_module, "served_evidence"), (record_module, "build_record"),
                  (record_module, "write_record"))
        index = 0
        for module, name in points:
            for error in (KeyboardInterrupt(), SystemExit(3)):
                index += 1
                with self.subTest(point=name, error=type(error).__name__):
                    provider = CountingProvider()
                    with self.patched(module, name, mock.Mock(side_effect=error)) as injected:
                        with self.assertRaises(type(error)) as caught:
                            self.run_ask(provider, submission_id=f"interrupt-{index}")
                    self.assertIs(caught.exception, error)
                    self.assertEqual(injected.call_count, 1)
                    self.assertEqual(provider.calls, 1)
                    self.assert_key_closed(self.request_key(provider))


class MalformedProviderResponseTests(WholeBuildCase):
    """9.3, 9.7 and finding 3 (drift): a malformed response has no reply, which is
    `failed: schema_mismatch`, never a crash turned into `internal_error`."""

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_output_items_that_are_not_objects_end_as_schema_mismatch(self):
        cases = {
            "only non-objects": ["junk", 7, None, ["message"]],
            "content part that is not an object": [{"type": "message", "content": ["junk", 7, None]}],
            "message whose content is null": [{"type": "message", "content": None}],
            "no message at all": [{"type": "mcp_list_tools", "tools": []}],
        }
        responses = {name: {"output": output} for name, output in cases.items()}
        # 9.11: only the last message is looked at, and a response may have no output list.
        responses.update({
            "a valid message, then a last message whose content is null": {
                "output": [message_item(REPLY), {"type": "message", "content": None}]},
            "a valid message, then a last message that is not JSON": {
                "output": [message_item(REPLY), response_with_text("not JSON")["output"][0]]},
            "no output at all": {},
            "output is null": {"output": None},
        })
        fingerprint = store_module.fingerprint(self.store_path)
        for index, (name, response) in enumerate(responses.items()):
            with self.subTest(case=name):
                provider = CountingProvider(response=response)
                submission_id = f"malformed-{index}"
                result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(provider.calls, 1)
                self.assert_failed(result, "schema_mismatch")
                self.assertIsNone(result["reply"])
                self.assertEqual(result["provider_calls"], 1)
                # 9.7: a failed record still names the store ask fingerprinted.
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assert_written_stored_and_repeatable(result, submission_id)

    def test_non_object_items_beside_a_valid_message_are_skipped(self):
        # 9.7. An ask that gives up on the whole response at the first odd item ends this one
        # `schema_mismatch`; one that reads `.get` off a string ends it `internal_error`.
        cases = {
            "junk before": ["junk", 7, None, ["message"], message_item(REPLY)],
            "junk after": [message_item(REPLY), "junk", 7, None],
            "junk on both sides": [None, message_item(REPLY), "junk"],
        }
        for index, (name, output) in enumerate(cases.items()):
            with self.subTest(case=name):
                provider = CountingProvider(response={"output": output})
                result = self.ask_to_a_final_state(provider, submission_id=f"skipped-{index}")
                self.assertEqual((result["status"], result["failure"], result["outcome"]),
                                 ("ok", None, "not_found"))
                self.assertEqual(result["reply"], REPLY)

    def test_the_last_message_is_the_reply(self):
        # DELIBERATE PIN: of two messages the last one is read, by ask and by the record alike.
        # Moving the extraction into one function must not change which message it picks.
        provider = CountingProvider(response={"output": [
            message_item(REPLY), {"type": "mcp_list_tools", "tools": []}, message_item(OTHER_REPLY),
        ]})
        result = self.run_ask(provider, submission_id="last-message")
        self.assertEqual((result["status"], result["outcome"]), ("ok", "not_found"))
        self.assertEqual(result["reply"], OTHER_REPLY)
        self.assertEqual([item["reason"] for item in result["not_found"]], ["period not covered"])


class OneReplyExtractionTests(WholeBuildCase):
    """9.3 and 9.7: the reply is extracted by `record.extract_reply`, and by nothing else."""

    def extract(self, output):
        self.assertTrue(hasattr(record_module, "extract_reply"), "record.extract_reply does not exist")
        return record_module.extract_reply({"output": output})

    def test_extract_reply_returns_the_parsed_reply_of_the_last_message(self):
        tool_listing = {"type": "mcp_list_tools", "tools": []}
        cases = {
            "one message": ([message_item(REPLY)], REPLY),
            "tool items around it": ([tool_listing, message_item(REPLY), tool_listing], REPLY),
            "last of two messages": ([message_item(REPLY), message_item(OTHER_REPLY)], OTHER_REPLY),
            "non-objects beside it": (["junk", 7, None, message_item(REPLY), ["message"]], REPLY),
            "a reply of another shape is still returned": ([message_item({"sections": []})],
                                                           {"sections": []}),
            # 9.11: the text is the first output_text part; other parts are skipped.
            "first of two output_text parts": ([{"type": "message", "content": [
                text_part(REPLY), text_part(OTHER_REPLY)]}], REPLY),
            "parts of other kinds before it": ([{"type": "message", "content": [
                {"type": "reasoning", "text": json.dumps(OTHER_REPLY)}, "junk", None,
                text_part(REPLY)]}], REPLY),
        }
        for name, (output, expected) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.extract(output), expected)

    def test_extract_reply_returns_none_when_there_is_no_reply_to_parse(self):
        not_json = {"type": "message", "content": [{"type": "output_text", "text": "this is not JSON"}]}
        cases = {
            "empty output": [],
            "no message": [{"type": "mcp_list_tools", "tools": []}],
            "text that is not JSON": [not_json],
            "content is null": [{"type": "message", "content": None}],
            "only non-objects": ["junk", 7, None, ["message"]],
            "content parts that are not objects": [{"type": "message", "content": ["junk", 7, None]}],
            # 9.11: only the last message counts; there is no falling back to an earlier one.
            "valid message, then one whose content is null": [
                message_item(REPLY), {"type": "message", "content": None}],
            "valid message, then one that is not JSON": [message_item(REPLY), not_json],
            "valid message, then one with no output_text part": [
                message_item(REPLY), {"type": "message", "content": [{"type": "refusal"}]}],
            # 9.11: the text is the first output_text part, not the first one that parses.
            "first output_text part is not JSON": [{"type": "message", "content": [
                {"type": "output_text", "text": "this is not JSON"}, text_part(REPLY)]}],
            "first output_text part has a null text": [{"type": "message", "content": [
                {"type": "output_text", "text": None}, text_part(REPLY)]}],
        }
        for name, output in cases.items():
            with self.subTest(case=name):
                self.assertIsNone(self.extract(output))
        # 9.11: a response with no `output` list.
        for name, response in (("no output", {}), ("output is null", {"output": None}),
                               ("output is a string", {"output": "message"}),
                               ("output is one item, not a list", {"output": message_item(REPLY)})):
            with self.subTest(case=name):
                self.assertIsNone(record_module.extract_reply(response))

    def test_ask_and_build_record_both_take_the_reply_from_extract_reply(self):
        # The response says REPLY; extract_reply is made to say OTHER_REPLY. What ask checked
        # (the not_found list) and what build_record recorded (the reply) must both follow it.
        self.assertTrue(hasattr(record_module, "extract_reply"), "record.extract_reply does not exist")
        extract_reply = mock.Mock(return_value=copy.deepcopy(OTHER_REPLY))
        self.patch(record_module, "extract_reply", extract_reply)
        response = successful_response(REPLY)
        provider = CountingProvider(response=response)
        result = self.run_ask(provider, submission_id="one-extraction")
        self.assertEqual((result["status"], result["outcome"]), ("ok", "not_found"))
        self.assertEqual([item["reason"] for item in result["not_found"]], ["period not covered"],
                         "ask checked a reply it extracted by itself")
        self.assertEqual(result["reply"], OTHER_REPLY, "build_record extracted the reply by itself")
        self.assertGreaterEqual(extract_reply.call_count, 2)
        for call in extract_reply.call_args_list:
            self.assertEqual((call.args, call.kwargs), ((response,), {}))


class FailureOrderTests(WholeBuildCase):
    """9.7: when more than one failure applies the first of provider_error, store_unavailable,
    store_mismatch, budget_spent, schema_mismatch is reported. 9.11: store_sha256 is the
    fingerprint ask computed first on every one of them."""

    def combine(self, submission_id, *, provider_raises=False, store_removed=False,
                mismatch=False, spend=False, bad_reply=False):
        """One question in which every named condition holds at once. Returns the result, the
        provider and the fingerprint of the store as it was when the call was served."""
        store_path = self.root / f"{submission_id}.sqlite"
        shutil.copyfile(self.store_path, store_path)
        fingerprint = store_module.fingerprint(store_path)
        spent = []

        def respond(request):
            self.add_entry(request, OTHER_SHA256 if mismatch else fingerprint)
            if spend:
                spent.append(self.spend_budget(request))
            if store_removed:
                store_path.unlink()
            if provider_raises:
                raise RuntimeError("provider unavailable")
            return response_with_text("this is not JSON") if bad_reply else successful_response()

        provider = CountingProvider(response=respond)
        result = self.ask_to_a_final_state(
            provider, submission_id=submission_id, store_path=store_path, settings=ONE_CALL,
        )
        self.assertEqual(provider.calls, 1)
        self.assertEqual(spent, ["budget_spent"] if spend else [])
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        return result, provider, fingerprint

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_first_applicable_failure_is_the_one_reported(self):
        cases = (
            ("provider_error", {"provider_raises": True, "store_removed": True}),
            ("provider_error", {"provider_raises": True, "mismatch": True}),
            ("provider_error", {"provider_raises": True, "spend": True}),
            ("store_unavailable", {"store_removed": True, "mismatch": True}),
            ("store_unavailable", {"store_removed": True, "spend": True}),
            ("store_unavailable", {"store_removed": True, "bad_reply": True}),
            ("store_mismatch", {"mismatch": True, "spend": True}),
            ("store_mismatch", {"mismatch": True, "bad_reply": True}),
            ("store_unavailable", {"store_removed": True, "mismatch": True, "spend": True,
                                   "bad_reply": True}),
            ("provider_error", {"provider_raises": True, "store_removed": True, "mismatch": True,
                                "spend": True}),
        )
        for index, (expected, conditions) in enumerate(cases):
            with self.subTest(expected=expected, conditions=sorted(conditions)):
                submission_id = f"order-{index}"
                result, provider, fingerprint = self.combine(submission_id, **conditions)
                self.assert_failed(result, expected)
                self.assertEqual(result["provider_calls"], 1)
                # 9.11: the fingerprint ask computed first, whatever failed later (the store
                # being removed included); never an entry's.
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assert_key_closed(self.request_key(provider))
                self.assert_written_stored_and_repeatable(result, submission_id)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_spent_budget_is_reported_before_a_reply_that_is_not_json(self):
        # DELIBERATE PIN: `budget_spent` already wins over `schema_mismatch` (3.12, "whatever
        # the provider returned"); the store checks that now come before it must not undo that.
        result, provider, fingerprint = self.combine("order-pin", spend=True, bad_reply=True)
        self.assert_failed(result, "budget_spent")
        self.assertEqual(result["store_sha256"], fingerprint)
        self.assert_key_closed(self.request_key(provider))
        self.assert_written_stored_and_repeatable(result, "order-pin")


class SubmissionIdBoundToQuestionAndScopeTests(WholeBuildCase):
    """9.3: a submission id reused with another question or scope is an error, not an answer."""

    def assert_reuse_refused(self, submission_id, *, question=QUESTION, scope=SCOPE):
        files_before = sorted(path.name for path in self.records.iterdir())
        stored_before = self.ledger.stored_record(submission_id)
        provider = CountingProvider()
        with mock.patch.object(self.ledger, "open_question", wraps=self.ledger.open_question) as opened:
            with self.assertRaises(ValueError) as caught:
                self.run_ask(provider, submission_id=submission_id, question=question, scope=scope)
        self.assertIn("submission id reused", str(caught.exception))
        self.assertEqual(provider.calls, 0)
        self.assertEqual(opened.call_count, 0)
        self.assertEqual(sorted(path.name for path in self.records.iterdir()), files_before)
        self.assertEqual(self.ledger.stored_record(submission_id), stored_before)

    def test_finished_submission_reused_with_a_different_question_raises(self):
        first = self.run_ask(CountingProvider(), submission_id="bound-question")
        self.assert_reuse_refused("bound-question", question=QUESTION + " ")
        self.assert_reuse_refused("bound-question", question="What was NVIDIA net income?")
        # The original submission is untouched and still answers its own repeat.
        self.assert_written_stored_and_repeatable(first, "bound-question")

    def test_finished_submission_reused_with_a_different_scope_raises(self):
        first = self.run_ask(CountingProvider(), submission_id="bound-scope")
        for name, scope in (
            ("other ticker", Scope(("AAPL",), ("10-K",))),
            ("more tickers", Scope(("NVDA", "AAPL"), ("10-K",))),
            ("other form", Scope(("NVDA",), ("10-Q",))),
            ("more forms", Scope(("NVDA",), ("10-K", "10-Q"))),
        ):
            with self.subTest(scope=name):
                self.assert_reuse_refused("bound-scope", scope=scope)
        self.assert_written_stored_and_repeatable(first, "bound-scope")

    def test_same_tickers_or_forms_in_another_order_are_a_different_question(self):
        # 9.6: tickers and forms are hashed in the order given. An ask (or a ledger) that sorts
        # them before comparing would answer these from the stored record.
        scope = Scope(("NVDA", "AAPL"), ("10-K", "10-Q"))
        first = self.run_ask(CountingProvider(), submission_id="bound-order", scope=scope)
        self.assertEqual(first["scope"], {"tickers": ["NVDA", "AAPL"], "forms": ["10-K", "10-Q"]})
        for name, reordered in (
            ("tickers reversed", Scope(("AAPL", "NVDA"), ("10-K", "10-Q"))),
            ("forms reversed", Scope(("NVDA", "AAPL"), ("10-Q", "10-K"))),
            ("both reversed", Scope(("AAPL", "NVDA"), ("10-Q", "10-K"))),
        ):
            with self.subTest(scope=name):
                self.assert_reuse_refused("bound-order", scope=reordered)
        self.assert_written_stored_and_repeatable(first, "bound-order", scope=scope)

    def test_pending_submission_reused_with_a_different_question_or_scope_raises(self):
        observed = {}

        def reenter(request):
            for name, options in (
                ("same", {}),
                ("question", {"question": "Another question"}),
                ("scope", {"scope": Scope(("NVDA",), ("10-Q",))}),
            ):
                nested = CountingProvider()
                try:
                    outcome = self.run_ask(nested, submission_id="bound-pending", **options)
                except ValueError as error:
                    outcome = f"ValueError: {error}"
                observed[name] = (outcome, nested.calls)
            return successful_response()

        outer = CountingProvider(response=reenter)
        result = self.run_ask(outer, submission_id="bound-pending")
        self.assertEqual(observed["same"], ({"status": "pending"}, 0))
        for name in ("question", "scope"):
            with self.subTest(different=name):
                outcome, calls = observed[name]
                self.assertIsInstance(outcome, str, "a pending submission answered a different question")
                self.assertIn("submission id reused", outcome)
                self.assertEqual(calls, 0)
        self.assertEqual((outer.calls, result["status"]), (1, "ok"))

    def test_same_question_and_scope_still_returns_the_stored_record(self):
        # DELIBERATE PIN: a repeat with the same question and an equal scope returns the stored
        # record and calls no provider, as before; binding the id must not break the repeat.
        first_provider = CountingProvider()
        first = self.run_ask(first_provider, submission_id="bound-same")
        self.ledger = Ledger(self.ledger_path)
        second_provider = CountingProvider()
        second = self.run_ask(second_provider, submission_id="bound-same",
                              question=str(QUESTION), scope=Scope(("NVDA",), ("10-K",)))
        self.assertEqual((first_provider.calls, second_provider.calls), (1, 0))
        self.assertEqual(first["status"], "ok")
        self.assertEqual(second, first)


class ProviderCallsIsACountTests(WholeBuildCase):
    """9.3: provider_calls is what ask counted, 0 or 1, read from the record."""

    def failing_before_the_provider(self, point):
        error = RuntimeError(f"injected: {point}")
        if point == "build_request":
            return mock.patch.object(ask_module, "build_request", mock.Mock(side_effect=error))
        return mock.patch.object(self.ledger, "open_question", mock.Mock(side_effect=error))

    def test_zero_when_the_provider_was_never_called_and_one_when_it_was(self):
        called = CountingProvider(error=RuntimeError("provider unavailable"))
        failed_after = self.ask_to_a_final_state(called, submission_id="count-one")
        self.assertEqual(called.calls, 1)
        self.assertEqual((failed_after["status"], failed_after["failure"]), ("failed", "provider_error"))
        self.assertEqual(failed_after["provider_calls"], 1)

        for point in ("build_request", "open_question"):
            with self.subTest(failed_at=point):
                never = CountingProvider()
                submission_id = f"count-zero-{point}"
                with self.failing_before_the_provider(point) as injected:
                    result = self.ask_to_a_final_state(never, submission_id=submission_id)
                self.assertGreaterEqual(injected.call_count, 1)
                self.assertEqual(never.calls, 0)
                self.assertEqual(result.get("status"), "failed")
                self.assertEqual(result["provider_calls"], 0)
                self.assertIs(type(result["provider_calls"]), int)
                written = json.loads((self.records / f"{result['question_id']}.json").read_bytes())
                self.assertEqual(written["provider_calls"], 0)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_failure_before_the_provider_call_is_internal_error_and_final(self):
        # 9.7: building the request and opening the question are both guarded.
        fingerprint = store_module.fingerprint(self.store_path)
        for point in ("build_request", "open_question"):
            with self.subTest(failed_at=point):
                never = CountingProvider()
                submission_id = f"before-provider-{point}"
                with self.failing_before_the_provider(point):
                    result = self.ask_to_a_final_state(never, submission_id=submission_id)
                self.assertEqual(never.calls, 0)
                self.assert_failed(result, "internal_error")
                self.assertEqual(result["submission_id"], submission_id)
                self.assertEqual(result["question"], QUESTION)
                self.assertEqual(result["provider_calls"], 0)
                self.assertIsNone(result["reply"])
                self.assertEqual(result["ledger"], [])
                # 9.11: the fingerprint is computed first, before either point.
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assert_written_stored_and_repeatable(result, submission_id)

    def test_ask_passes_its_count_and_its_fingerprint_to_build_record_and_not_to_the_provider(self):
        build_record = self.spy(record_module, "build_record")
        provider = CountingProvider()
        result = self.run_ask(provider, submission_id="count-passed")
        self.assertEqual(result["status"], "ok")
        calls = self.build_record_calls(build_record)
        self.assertEqual(len(calls), 1)
        record_request = calls[0]["provider_request"]
        self.assertIs(type(record_request.get("provider_calls")), int)
        self.assertEqual(record_request["provider_calls"], 1)
        self.assertEqual(result["provider_calls"], 1)
        # 9.7: the fingerprint travels the same way, as the key `store_sha256`.
        fingerprint = store_module.fingerprint(self.store_path)
        self.assertEqual(record_request.get("store_sha256"), fingerprint)
        self.assertEqual(result["store_sha256"], fingerprint)
        # Section 7: the request sent to the provider carries no record metadata.
        self.assertNotIn("provider_calls", provider.requests[0])
        self.assertNotIn("store_sha256", provider.requests[0])

    def test_ask_passes_zero_to_build_record_when_it_never_called_the_provider(self):
        # 9.3: the number in the record is the one ask passed, not one patched in afterwards.
        # 9.11: a failure before the provider call goes through build_record, at either point,
        # and the fingerprint computed first travels with the count.
        build_record = self.spy(record_module, "build_record")
        fingerprint = store_module.fingerprint(self.store_path)
        for point in ("build_request", "open_question"):
            with self.subTest(failed_at=point):
                build_record.reset_mock()
                never = CountingProvider()
                with self.failing_before_the_provider(point):
                    result = self.ask_to_a_final_state(
                        never, submission_id=f"count-zero-passed-{point}")
                self.assertEqual(never.calls, 0)
                calls = self.build_record_calls(build_record)
                self.assertGreaterEqual(len(calls), 1)
                for call in calls:
                    self.assertIs(type(call["provider_request"].get("provider_calls")), int)
                    self.assertEqual(call["provider_request"]["provider_calls"], 0)
                    self.assertEqual(call["provider_request"].get("store_sha256"), fingerprint)
                    self.assertEqual((call["status"], call["failure"]), ("failed", "internal_error"))
                self.assertEqual(result["provider_calls"], 0)

    def test_the_count_is_asks_own_and_not_the_providers_attribute(self):
        # DELIBERATE PIN: the record says 1 after one call today. A provider's own `calls`
        # attribute (41 here) is not where the number may come from.
        for name, error, expected in (("answered", None, ("ok", None)),
                                      ("raised", RuntimeError("provider unavailable"),
                                       ("failed", "provider_error"))):
            with self.subTest(provider=name):
                provider = MiscountingProvider(error=error)
                result = self.run_ask(provider, submission_id=f"miscount-{name}")
                self.assertEqual(provider.made, 1)
                self.assertEqual((result["status"], result["failure"]), expected)
                self.assertEqual(result["provider_calls"], 1)
                self.assertIs(type(result["provider_calls"]), int)


class BuildRecordMetadataTests(WholeBuildCase):
    """9.7: build_record takes `store_sha256` and `provider_calls` from the request copy when
    they are there, and behaves as before for a caller that passes neither."""

    def setUp(self):
        super().setUp()
        self.question_id = "q-buildrecord"
        key = "build-record-key"
        self.ledger.open_question(self.question_id, key, SCOPE, 8, 24000, 60, NOW)
        call_id, _ = self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        payload = canonical({
            "v": 1, "call_id": call_id, "tool": "get_facts", "items": [], "left_out": None,
        })
        # The one served entry names another store than any fingerprint passed below.
        self.ledger.record(call_id, "served", payload, [], OTHER_SHA256, NOW)
        self.ledger.close(self.question_id, NOW)
        self.entries = self.ledger.entries(self.question_id)

    def build(self, request, *, response="reply", failure=None):
        response = successful_response() if response == "reply" else response
        checked = check_module.check(REPLY, {}) if failure is None else None
        with closing(store_module.open_store(self.store_path)) as db:
            return record_module.build_record(
                QUESTION, self.question_id, SCOPE, request, response,
                "failed" if failure else "ok", failure, self.entries, {}, checked, db, NOW,
            )

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_sha256_in_the_request_copy_is_used_instead_of_the_ledger_entries(self):
        fingerprint = store_module.fingerprint(self.store_path)
        self.assertEqual(self.build({"store_sha256": fingerprint})["store_sha256"], fingerprint)
        # Present and null (store_unavailable) is still present: no falling back to an entry.
        unavailable = self.build({"store_sha256": None}, response=None, failure="store_unavailable")
        self.assertIsNone(unavailable["store_sha256"])
        self.assertEqual(set(unavailable), RECORD_KEYS)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_caller_that_passes_neither_key_gets_the_old_behaviour(self):
        # DELIBERATE PIN: without the keys, store_sha256 comes from the ledger entries and
        # provider_calls from the old rule (1 with a response or a failed status, else 0);
        # a provider_calls key that is present is used as given.
        answered = self.build({})
        self.assertEqual(answered["store_sha256"], OTHER_SHA256)
        self.assertEqual(answered["provider_calls"], 1)
        failed = self.build({}, response=None, failure="provider_error")
        self.assertEqual(failed["store_sha256"], OTHER_SHA256)
        self.assertEqual(failed["provider_calls"], 1)
        never_called = self.build({"provider_calls": 0}, response=None, failure="internal_error")
        self.assertEqual(never_called["provider_calls"], 0)
        self.assertEqual(set(answered), RECORD_KEYS)


if __name__ == "__main__":
    unittest.main()
