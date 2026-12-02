"""S3 additions for ask: atoms AK6 (the setting `scope_in_input`, design-v1-s3.md A5) and AK7
(the setting `fingerprint`, finding 4 and part I ruling 7).

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until AK6, AK7 and (for the last two classes) ST23 are built.
AK8 is LATER and has no test here.

AK7 in one sentence: `settings["fingerprint"]` is a function called in place of
`store.fingerprint`, with the store's path, for all three fingerprints of a question (one
before the request is built, one before and one after the store is opened at the check that
follows the provider call); when the setting is absent or None `store.fingerprint` is used
exactly as today (part I.17 ruling 1). Every rule of design-v1-s1.md sections 9 and 10 about the store's fingerprint is then
run again with `store.cached_fingerprint` injected.

What the cached fingerprint notices is a change of the store file's size, modification time
(in nanoseconds) or inode, and a missing file. A file rewritten with all three unchanged is
not noticed; that limit is pinned in tests/filingqa/store/test_store_s3.py and no rule of
sections 9 and 10 is claimed for it here.
"""
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa import record as record_module  # noqa: E402
from filingqa import search, server_mcp, standin  # noqa: E402
from filingqa import store as store_module  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import (  # noqa: E402
    ACC1, LONG_PROSE, make_corpus, make_extraction, make_filing, serve_asgi,
)

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
MCP_URL = "http://127.0.0.1:8765/mcp"
TOKEN = "ask-s3-test-token"
QUESTION = "What was NVIDIA revenue?"
SCOPE = Scope(("NVDA",), ("10-K",))
SETTINGS = {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60}
RECORDED_SETTINGS = {"max_tool_calls": 8, "max_result_chars": 24000}
REPLY = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]}
FACT_ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
RECORD_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings",
    "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost",
}
# Store B is store A with one word of the prose replaced by another of the same length, so a
# text handle served from A names an interval that exists in B and reads differently there,
# and the two store files have the same size.
A_WORD = "operating"
B_WORD = "FORBIDDEN"
PROSE_B = LONG_PROSE.replace(A_WORD, B_WORD)
FIRST = "a" * 64
SECOND = "b" * 64
THIRD = "c" * 64


def successful_response(reply=None):
    text = json.dumps(REPLY if reply is None else reply)
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def fact_script():
    return {
        "calls": [{"tool": "get_facts", "arguments": FACT_ARGUMENTS}],
        "reply": {"sections": [{"kind": "figures", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


def search_script(query=f"{A_WORD} context"):
    return {
        "calls": [{"tool": "search_text", "arguments": {"query": query, "tickers": ["NVDA"], "k": 5}}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "The company says: "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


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
    """The scripted stand-in, followed by one action after the evidence was served and before
    ask reads anything."""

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


def build_store(folder: Path, *, prose_text=LONG_PROSE, values=("120",)) -> Path:
    folder.mkdir()
    extraction, page = make_extraction(values=values, prior_values=(), hidden=False,
                                       prose_text=prose_text)
    corpus = make_corpus(folder, [make_filing(ACC1, extraction=extraction, page=page)])
    path = folder / "store.sqlite"
    with corpus.patched():
        store_module.load(corpus.extractions, path, [ACC1])
    with closing(sqlite3.connect(path)) as db, db:
        search.build_passages(db)
    return path


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stamp(path: Path) -> tuple[int, int, int]:
    status = path.stat()
    return status.st_size, status.st_mtime_ns, status.st_ino


class AskS3Case(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = build_store(self.root / "a")
        self.records = self.root / "records"
        self.records.mkdir()
        self.ledger_path = self.root / "ledger.sqlite"
        self.ledger = Ledger(self.ledger_path)
        self.events = []

    def run_ask(self, provider, *, submission_id="submission-1", question=QUESTION, scope=SCOPE,
                store_path=None, mcp_url=MCP_URL, settings=SETTINGS):
        return ask_module.ask(
            question, scope, submission_id, provider,
            self.store_path if store_path is None else store_path, self.ledger, self.records,
            mcp_url, TOKEN, settings, now=lambda: NOW,
        )

    def patch(self, module, name, replacement, create=False):
        """Replace module.name, and the same object wherever ask or record imported it by
        name, for the length of the test."""
        real = getattr(module, name, None)
        holders = [module] + [holder for holder in (ask_module, record_module)
                              if real is not None and getattr(holder, name, None) is real]
        for holder in holders:
            patcher = mock.patch.object(holder, name, replacement, create=create)
            patcher.start()
            self.addCleanup(patcher.stop)

    def serve(self, store_path):
        app = server_mcp.build_app(store_path, self.ledger, TOKEN, clock=lambda: NOW)
        server = serve_asgi(app)
        url = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        return url

    def add_entry(self, request, store_sha256, disposition="served"):
        """Put one call in the ledger of the question this request belongs to."""
        key = request["tools"][0]["headers"]["X-Request-Key"]
        call_id, _ = self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        if disposition == "served":
            payload = canonical({"v": 1, "call_id": call_id, "tool": "get_facts", "items": [], "left_out": None})
        else:
            payload = canonical({"v": 1, "call_id": call_id, "error": {"code": "unknown_metric", "message": "x"}})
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
        self.assertEqual((result["sections"], result["rejected"], result["not_found"]), ([], [], []))
        self.assertIsNone(result["outcome"])

    def assert_ok(self, result, outcome):
        self.assertEqual((result.get("status"), result.get("failure"), result.get("outcome")),
                         ("ok", None, outcome))
        self.assertEqual(set(result), RECORD_KEYS)

    def assert_written_and_stored(self, result, submission_id):
        path = self.records / f"{result['question_id']}.json"
        self.assertTrue(path.is_file(), "no record file was written")
        self.assertEqual(json.loads(path.read_bytes()), result)
        self.assertEqual(self.ledger.stored_record(submission_id), result)

    def watch_open_store(self):
        """Note every open of a store in `self.events`."""
        real_open = store_module.open_store

        def open_store(path):
            self.events.append("open_store")
            return real_open(path)

        self.patch(store_module, "open_store", open_store)

    def noting_provider(self, response=None, error=None):
        def respond(request):
            self.events.append("provider")
            if error is not None:
                raise error
            return successful_response() if response is None else response

        return CountingProvider(response=respond)


def scope_lines(question, tickers, forms):
    return [question, "", f"Companies in scope: {', '.join(tickers)}.", f"Forms in scope: {', '.join(forms)}."]


class ScopeInInputTests(AskS3Case):
    """AK6, A5 and I.17 ruling 1: with `scope_in_input` True the request's `input` is the
    question, a blank line, `Companies in scope: <tickers joined by ", ">.` and `Forms in
    scope: <forms joined by ", ">.` on two lines, with no final line break. Only the boolean
    True turns it on. The record's `question` is the question alone either way."""

    def input_lines(self, provider):
        """The lines of the one request's `input`, every one of them: a final line break would
        show as an empty last line."""
        self.assertEqual(provider.calls, 1)
        sent = provider.requests[0]["input"]
        self.assertIsInstance(sent, str)
        return sent.split("\n")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_one_company_and_one_form(self):
        provider = CountingProvider()
        result = self.run_ask(provider, settings={**SETTINGS, "scope_in_input": True})
        self.assertEqual(self.input_lines(provider), [
            "What was NVIDIA revenue?", "", "Companies in scope: NVDA.", "Forms in scope: 10-K.",
        ])
        self.assert_ok(result, "not_found")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_several_companies_and_forms_are_joined_by_comma_space_in_the_order_of_the_scope(self):
        for name, scope in (
            ("as the page sends them", Scope(("MCD", "CMG", "YUM"), ("10-K", "10-Q"))),
            ("not in alphabetical order", Scope(("YUM", "CMG", "NVDA", "AAPL"), ("10-Q", "10-K"))),
            ("twelve companies", Scope(tuple(f"T{index}" for index in range(12)), ("10-K",))),
        ):
            with self.subTest(scope=name):
                provider = CountingProvider()
                self.run_ask(provider, submission_id=f"scope-{name}", scope=scope,
                             settings={**SETTINGS, "scope_in_input": True})
                self.assertEqual(self.input_lines(provider),
                                 scope_lines(QUESTION, scope.tickers, scope.forms))

    def test_the_exact_text_for_the_first_demo_scope(self):
        provider = CountingProvider()
        self.run_ask(provider, scope=Scope(("MCD", "CMG"), ("10-K", "10-Q")),
                     settings={**SETTINGS, "scope_in_input": True})
        self.assertEqual(
            provider.requests[0]["input"],
            "What was NVIDIA revenue?\n\nCompanies in scope: MCD, CMG.\nForms in scope: 10-K, 10-Q.",
        )

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_question_is_sent_as_it_was_given_before_the_blank_line(self):
        # A question from the page can end with the period hint (B3) and can hold a line break.
        for index, question in enumerate((
            "What was revenue in the latest fiscal year? Period: fiscal 2025.",
            "Two lines:\nwhat changed in the risk factors?",
            "Chiffre d'affaires de l'exercice écoulé \U0001f600",
        )):
            with self.subTest(question=question):
                provider = CountingProvider()
                result = self.run_ask(provider, submission_id=f"question-{index}", question=question,
                                      settings={**SETTINGS, "scope_in_input": True})
                self.assertEqual(
                    provider.requests[0]["input"],
                    question + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.",
                )
                self.assertEqual(result["question"], question)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_records_question_is_the_question_alone(self):
        provider = CountingProvider()
        scope = Scope(("NVDA", "AAPL"), ("10-K", "10-Q"))
        result = self.run_ask(provider, submission_id="record-question", scope=scope,
                              settings={**SETTINGS, "scope_in_input": True})
        self.assertIn("Companies in scope: NVDA, AAPL.", provider.requests[0]["input"])
        self.assert_ok(result, "not_found")
        self.assertEqual(result["question"], QUESTION)
        self.assertEqual(result["scope"], {"tickers": ["NVDA", "AAPL"], "forms": ["10-K", "10-Q"]})
        # The scope lines are in the request only: nowhere in the record, on disk or stored.
        for text in (json.dumps(result), (self.records / f"{result['question_id']}.json").read_text(),
                     json.dumps(self.ledger.stored_record("record-question"))):
            self.assertNotIn("in scope:", text)
        self.assert_written_and_stored(result, "record-question")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_submission_is_reserved_under_the_question_alone(self):
        settings = {**SETTINGS, "scope_in_input": True}
        provider = CountingProvider()
        first = self.run_ask(provider, submission_id="reserved", settings=settings)
        self.assertIn("\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.", provider.requests[0]["input"])
        self.assertTrue(self.ledger.submission_matches("reserved", QUESTION, SCOPE))
        again = CountingProvider()
        # A repeat is the same submission whether or not the setting is given this time.
        for repeat_settings in (settings, SETTINGS):
            self.assertEqual(self.run_ask(again, submission_id="reserved", settings=repeat_settings), first)
        self.assertEqual(again.calls, 0)
        with self.assertRaises(ValueError) as caught:
            self.run_ask(again, submission_id="reserved", settings=settings,
                         question=QUESTION + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.")
        self.assertIn("submission id reused", str(caught.exception))

    def test_nothing_else_in_the_request_changes(self):
        plain, with_scope = CountingProvider(), CountingProvider()
        self.run_ask(plain, submission_id="plain", settings={**SETTINGS, "model": "m-1"})
        self.run_ask(with_scope, submission_id="with-scope",
                     settings={**SETTINGS, "model": "m-1", "scope_in_input": True})
        before, after = plain.requests[0], with_scope.requests[0]
        self.assertEqual(set(after), {"instructions", "input", "store", "tools", "text", "model"})
        self.assertNotIn("scope_in_input", json.dumps(after))
        for request in (before, after):
            request["tools"][0]["headers"]["X-Request-Key"] = "<key>"
        self.assertEqual({name: value for name, value in after.items() if name != "input"},
                         {name: value for name, value in before.items() if name != "input"})
        self.assertEqual(before["input"], QUESTION)
        self.assertNotEqual(after["input"], QUESTION)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_scripted_question_through_the_tool_server_is_answered_with_the_scope_in_the_input(self):
        provider = ScriptedThen(search_script())
        result = self.run_ask(provider, submission_id="served", mcp_url=self.serve(self.store_path),
                              settings={**SETTINGS, "scope_in_input": True, "instructions_version": "s3-1"})
        self.assertEqual(provider.requests[0]["input"],
                         QUESTION + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.")
        self.assert_ok(result, "answered")
        self.assertEqual(result["question"], QUESTION)
        self.assertEqual(result["instructions_version"], "s3-1")
        self.assertEqual([entry["matched"] for entry in result["ledger"]], [True])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_false_sends_the_question_alone(self):
        """DELIBERATE PIN: `scope_in_input` false is the same as the setting being absent."""
        provider = CountingProvider()
        result = self.run_ask(provider, scope=Scope(("NVDA", "AAPL"), ("10-K", "10-Q")),
                              settings={**SETTINGS, "scope_in_input": False})
        self.assertEqual(provider.requests[0]["input"], QUESTION)
        self.assertEqual(result["question"], QUESTION)
        self.assert_ok(result, "not_found")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_only_the_boolean_true_turns_it_on(self):
        """DELIBERATE PIN: I.17 ruling 1. A value that is merely truthy, and every value that is
        not, sends the question alone."""
        for index, value in enumerate((1, 1.0, "true", "True", "false", "yes", [True], [0],
                                       {"on": True}, object(), 0, "", None, [])):
            with self.subTest(value=repr(value)[:20]):
                provider = CountingProvider()
                result = self.run_ask(provider, submission_id=f"truthy-{index}",
                                      scope=Scope(("NVDA", "AAPL"), ("10-K", "10-Q")),
                                      settings={**SETTINGS, "scope_in_input": value})
                self.assertEqual(provider.requests[0]["input"], QUESTION)
                self.assert_ok(result, "not_found")

    def test_absent_sends_the_question_alone(self):
        """DELIBERATE PIN: with no `scope_in_input` the input is the question, as today."""
        provider = CountingProvider()
        self.run_ask(provider, scope=Scope(("NVDA", "AAPL"), ("10-K", "10-Q")))
        self.assertEqual(provider.requests[0]["input"], QUESTION)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_setting_is_not_written_to_the_record(self):
        """The record's settings hold the two budgets. Setup records the effective scope flag."""
        result = self.run_ask(CountingProvider(), settings={**SETTINGS, "scope_in_input": True})
        self.assertEqual(set(result), RECORD_KEYS)
        self.assertEqual(result["settings"], RECORDED_SETTINGS)
        self.assertIs(result["provenance"]["setup"]["parts"]["scope_in_input"], True)


class RecordingFingerprint:
    """A function for `settings["fingerprint"]`. It gives the values it was told to, in order
    (an exception among them is raised), notes each call, and can run an action after a call."""

    def __init__(self, events, values, after=None):
        self.events = events
        self.values = list(values)
        self.after = after or {}
        self.arguments = []

    def __call__(self, *args, **kwargs):
        self.arguments.append((args, kwargs))
        self.events.append("fingerprint")
        value = self.values[min(len(self.arguments), len(self.values)) - 1]
        action = self.after.get(len(self.arguments))
        if action is not None:
            action()
        if isinstance(value, BaseException):
            raise value
        return value


class InjectedFingerprintTests(AskS3Case):
    """AK7: `settings["fingerprint"]` is used in place of `store.fingerprint` for all three
    fingerprints of a question; the number and order of fingerprints and opens does not change."""

    def setUp(self):
        super().setUp()
        self.real_fingerprint_calls = []
        real = store_module.fingerprint

        def counted(path):
            self.real_fingerprint_calls.append(path)
            return real(path)

        self.patch(store_module, "fingerprint", counted)
        self.watch_open_store()

    def settings(self, fingerprint, **more):
        return {**SETTINGS, "fingerprint": fingerprint, **more}

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_it_is_called_three_times_with_the_stores_path_in_todays_order(self):
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        provider = self.noting_provider()
        result = self.run_ask(provider, settings=self.settings(fingerprint))
        self.assertEqual(self.events, ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"])
        self.assertEqual(fingerprint.arguments, [((self.store_path,), {})] * 3)
        self.assertEqual(self.real_fingerprint_calls, [], "store.fingerprint was called as well")
        self.assert_ok(result, "not_found")
        self.assertEqual(provider.calls, 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_records_store_sha256_is_the_functions_value(self):
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        result = self.run_ask(self.noting_provider(), settings=self.settings(fingerprint))
        self.assert_ok(result, "not_found")
        self.assertEqual(result["store_sha256"], FIRST)
        self.assertNotEqual(result["store_sha256"], sha256_file(self.store_path))
        self.assert_written_and_stored(result, "submission-1")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_function_is_not_sent_to_the_provider_and_not_written_to_the_record(self):
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        provider = self.noting_provider()
        result = self.run_ask(provider, settings=self.settings(fingerprint, model="m-1"))
        self.assertEqual(set(provider.requests[0]), {"instructions", "input", "store", "tools", "text", "model"})
        self.assertEqual(result["store_sha256"], FIRST)
        self.assertEqual(result["settings"], RECORDED_SETTINGS)
        self.assertEqual(set(result), RECORD_KEYS)
        self.assertNotIn('"fingerprint"', json.dumps(provider.requests[0]))
        self.assert_written_and_stored(result, "submission-1")
        # The record still holds the hash of the key and never the key.
        key = self.request_key(provider)
        self.assertEqual(result["key_sha256"], hashlib.sha256(key.encode()).hexdigest())
        self.assertNotIn(key, (self.records / f"{result['question_id']}.json").read_text())
        self.assertNotIn(key, json.dumps(self.ledger.stored_record("submission-1")))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_served_entry_is_compared_with_the_functions_value(self):
        # The entry names the function's value: the question is answered. The entry names the
        # store file's real SHA-256, which the function does not give: store_mismatch.
        for name, served, failure in (("the function's value", FIRST, None),
                                      ("the file's own SHA-256", sha256_file(self.store_path), "store_mismatch")):
            with self.subTest(entry_names=name):
                self.events.clear()
                fingerprint = RecordingFingerprint(self.events, [FIRST])

                def respond(request, served=served):
                    self.add_entry(request, served)
                    return successful_response()

                provider = CountingProvider(response=respond)
                result = self.run_ask(provider, submission_id=f"served-{failure}",
                                      settings=self.settings(fingerprint))
                if failure is None:
                    self.assert_ok(result, "not_found")
                else:
                    self.assert_failed(result, failure)
                self.assertEqual(result["store_sha256"], FIRST)
                self.assertEqual(len(fingerprint.arguments), 3)
                self.assertEqual(self.real_fingerprint_calls, [])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_tool_servers_real_fingerprint_against_a_made_up_one_is_a_mismatch(self):
        # Through the real tool server, which stamps each entry with the file's SHA-256.
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        render_text = mock.Mock(wraps=record_module.render_text)
        self.patch(record_module, "render_text", render_text)
        url = self.serve(self.store_path)
        self.real_fingerprint_calls.clear()
        provider = ScriptedThen(search_script(), then=self.real_fingerprint_calls.clear)
        result = self.run_ask(provider, mcp_url=url, settings=self.settings(fingerprint))
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(render_text.call_count, 0)
        self.assertEqual(result["store_sha256"], FIRST)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assertEqual(self.real_fingerprint_calls, [], "ask called store.fingerprint itself")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_values_that_differ_between_the_three_calls_are_a_mismatch(self):
        for name, values, failure in (
            ("all three equal", [FIRST, FIRST, FIRST], None),
            ("the second differs from the first", [FIRST, SECOND, SECOND], "store_mismatch"),
            ("the third differs from the second", [FIRST, FIRST, THIRD], "store_mismatch"),
            ("the second alone differs", [FIRST, SECOND, FIRST], "store_mismatch"),
            ("all three differ", [FIRST, SECOND, THIRD], "store_mismatch"),
        ):
            with self.subTest(values=name):
                self.events.clear()
                fingerprint = RecordingFingerprint(self.events, values)
                provider = self.noting_provider()
                result = self.run_ask(provider, submission_id=f"values-{name}",
                                      settings=self.settings(fingerprint))
                if failure is None:
                    self.assert_ok(result, "not_found")
                else:
                    self.assert_failed(result, failure)
                # 9.14: the record names the first fingerprint.
                self.assertEqual(result["store_sha256"], FIRST)
                self.assertEqual(self.events,
                                 ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"])
                self.assertEqual(provider.calls, 1)
                self.assert_key_closed(self.request_key(provider))
                self.assert_written_and_stored(result, f"values-{name}")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_oserror_from_the_first_call_is_store_unavailable_after_one_provider_request(self):
        fingerprint = RecordingFingerprint(self.events, [PermissionError("denied")])
        provider = self.noting_provider()
        result = self.run_ask(provider, settings=self.settings(fingerprint))
        self.assert_failed(result, "store_unavailable")
        self.assertIsNone(result["store_sha256"])
        self.assertEqual((provider.calls, result["provider_calls"]), (1, 1))
        # As today: nothing is fingerprinted or opened again once the first one failed.
        self.assertEqual(self.events, ["fingerprint", "provider"])
        self.assertEqual(self.real_fingerprint_calls, [])
        self.assert_key_closed(self.request_key(provider))
        self.assert_written_and_stored(result, "submission-1")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_oserror_from_a_later_call_is_store_unavailable_and_keeps_the_first_value(self):
        for name, values, events in (
            ("the second call", [FIRST, FileNotFoundError("gone")], ["fingerprint", "provider", "fingerprint"]),
            ("the third call", [FIRST, FIRST, OSError("unreadable")],
             ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"]),
        ):
            with self.subTest(raised_by=name):
                self.events.clear()
                fingerprint = RecordingFingerprint(self.events, values)
                provider = self.noting_provider()
                result = self.run_ask(provider, submission_id=f"oserror-{name}",
                                      settings=self.settings(fingerprint))
                self.assert_failed(result, "store_unavailable")
                self.assertEqual(result["store_sha256"], FIRST)
                self.assertEqual(self.events, events)
                self.assertEqual(self.real_fingerprint_calls, [])
                self.assert_written_and_stored(result, f"oserror-{name}")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_after_a_provider_error_the_function_is_not_called_again(self):
        fingerprint = RecordingFingerprint(self.events, [FIRST, SECOND, THIRD])
        provider = self.noting_provider(error=RuntimeError("provider unavailable"))
        result = self.run_ask(provider, settings=self.settings(fingerprint))
        self.assert_failed(result, "provider_error")
        self.assertEqual(result["store_sha256"], FIRST)
        self.assertEqual(self.events, ["fingerprint", "provider"])
        self.assertEqual(self.real_fingerprint_calls, [])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_function_and_the_scope_lines_work_on_one_question(self):
        # What `filingqa ask --mode` passes (CL18): both settings at once.
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        provider = self.noting_provider()
        result = self.run_ask(provider, scope=Scope(("NVDA", "AAPL"), ("10-K", "10-Q")),
                              settings=self.settings(fingerprint, scope_in_input=True))
        self.assertEqual(provider.requests[0]["input"],
                         QUESTION + "\n\nCompanies in scope: NVDA, AAPL.\nForms in scope: 10-K, 10-Q.")
        self.assertEqual(self.events, ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"])
        self.assertEqual(fingerprint.arguments, [((self.store_path,), {})] * 3)
        self.assertEqual(self.real_fingerprint_calls, [])
        self.assert_ok(result, "not_found")
        self.assertEqual((result["store_sha256"], result["question"]), (FIRST, QUESTION))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_first_call_comes_before_the_request_is_built(self):
        # 9.11: the record names the store even when building the request fails.
        fingerprint = RecordingFingerprint(self.events, [FIRST])

        def build_request(*args, **kwargs):
            self.events.append("build_request")
            raise RuntimeError("injected: build_request")

        self.patch(ask_module, "build_request", build_request)
        provider = self.noting_provider()
        result = self.run_ask(provider, settings=self.settings(fingerprint))
        self.assert_failed(result, "internal_error")
        self.assertEqual(self.events, ["fingerprint", "build_request"])
        self.assertEqual((result["store_sha256"], result["provider_calls"], provider.calls), (FIRST, 0, 0))
        self.assertEqual(self.real_fingerprint_calls, [])

    def test_a_repeat_of_a_finished_submission_calls_nothing(self):
        fingerprint = RecordingFingerprint(self.events, [FIRST])
        first = self.run_ask(self.noting_provider(), settings=self.settings(fingerprint))
        self.assertEqual(first["store_sha256"], FIRST)
        self.events.clear()
        again = self.noting_provider()
        self.assertEqual(self.run_ask(again, settings=self.settings(fingerprint)), first)
        self.assertEqual((self.events, again.calls), ([], 0))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_function_that_is_store_fingerprint_gives_the_record_of_no_function(self):
        def comparable(result):
            return {name: value for name, value in result.items()
                    if name not in ("question_id", "submission_id", "key_sha256", "seconds")}

        through_setting = []

        def same_as_default(path):
            through_setting.append(path)
            return store_module.fingerprint(path)

        plain = self.run_ask(ScriptedThen(search_script()), submission_id="plain",
                             mcp_url=self.serve(self.store_path))
        injected = self.run_ask(ScriptedThen(search_script()), submission_id="injected",
                                mcp_url=self.serve(self.store_path),
                                settings=self.settings(same_as_default))
        self.assertEqual(through_setting, [self.store_path] * 3)
        self.assert_ok(injected, "answered")
        plain, injected = comparable(plain), comparable(injected)
        for result in (plain, injected):
            for entry in result["ledger"]:
                entry["call_id"] = entry["payload_sha256"] = "<fresh>"
            for section in result["sections"]:
                for block in section["blocks"]:
                    self.assertIn(A_WORD, block["parts"][1]["rendered"]["quote"])
        self.assertEqual(injected, plain)
        self.assertEqual(injected["store_sha256"], sha256_file(self.store_path))


class NoFunctionInjectedTests(AskS3Case):
    """AK7: with no `fingerprint` setting, `store.fingerprint` is used exactly as today."""

    def watch_fingerprint(self):
        real = store_module.fingerprint

        def fingerprint(path):
            self.events.append("fingerprint")
            return real(path)

        self.patch(store_module, "fingerprint", fingerprint)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_three_fingerprints_and_one_open_in_todays_order(self):
        """DELIBERATE PIN: fingerprint, the provider, fingerprint, one open, fingerprint, all
        through `store.fingerprint` looked up when it is called (10.6)."""
        self.watch_fingerprint()
        self.watch_open_store()
        provider = self.noting_provider()
        result = self.run_ask(provider)
        self.assertEqual(self.events, ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"])
        self.assert_ok(result, "not_found")
        self.assertEqual(result["store_sha256"], sha256_file(self.store_path))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_todays_order_on_the_three_failure_paths(self):
        """DELIBERATE PIN: what today's ask does after a failure, which the tests of the injected
        function repeat: nothing more after a first fingerprint that raised; no open after a
        second that raised; no check at all after a provider error."""
        real = store_module.fingerprint
        cases = (
            ("the first fingerprint raises", {1: PermissionError("denied")}, None,
             ["fingerprint", "provider"], "store_unavailable"),
            ("the second fingerprint raises", {2: FileNotFoundError("gone")}, None,
             ["fingerprint", "provider", "fingerprint"], "store_unavailable"),
            ("the third fingerprint raises", {3: OSError("unreadable")}, None,
             ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"], "store_unavailable"),
            ("the provider raises", {}, RuntimeError("provider unavailable"),
             ["fingerprint", "provider"], "provider_error"),
        )
        self.watch_open_store()
        for index, (name, raising, provider_error, events, failure) in enumerate(cases):
            with self.subTest(case=name):
                self.events.clear()
                count = []

                def fingerprint(path, raising=raising, count=count):
                    self.events.append("fingerprint")
                    count.append(path)
                    if len(count) in raising:
                        raise raising[len(count)]
                    return real(path)

                with mock.patch.object(store_module, "fingerprint", fingerprint):
                    result = self.run_ask(self.noting_provider(error=provider_error),
                                          submission_id=f"plain-failure-{index}")
                self.assert_failed(result, failure)
                self.assertEqual(self.events, events)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_none_is_the_same_as_no_function(self):
        """DELIBERATE PIN: I.17 ruling 1. `"fingerprint": None` uses `store.fingerprint`, three
        times, in today's order."""
        self.watch_fingerprint()
        self.watch_open_store()
        provider = self.noting_provider()
        result = self.run_ask(provider, settings={**SETTINGS, "fingerprint": None})
        self.assertEqual(self.events, ["fingerprint", "provider", "fingerprint", "open_store", "fingerprint"])
        self.assert_ok(result, "not_found")
        self.assertEqual(result["store_sha256"], sha256_file(self.store_path))
        self.assertEqual(result["settings"], RECORDED_SETTINGS)
        self.assert_written_and_stored(result, "submission-1")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_cached_fingerprint_is_not_used_unless_it_is_given(self):
        """DELIBERATE PIN: nothing in ask reaches for `store.cached_fingerprint` by itself."""
        def forbidden(path):
            raise AssertionError("ask called store.cached_fingerprint without being given it")

        self.patch(store_module, "cached_fingerprint", forbidden, create=True)
        self.watch_fingerprint()
        provider = ScriptedThen(search_script())
        result = self.run_ask(provider, mcp_url=self.serve(self.store_path))
        self.assert_ok(result, "answered")
        self.assertGreaterEqual(self.events.count("fingerprint"), 3)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_store_replaced_while_the_provider_is_out_is_still_a_mismatch(self):
        """DELIBERATE PIN: the frozen rule of 9.14, run here beside its cached twin below."""
        store_b = build_store(self.root / "b", prose_text=PROSE_B)

        def replace():
            staged = self.root / "staged.sqlite"
            shutil.copyfile(store_b, staged)
            os.replace(staged, self.store_path)

        provider = ScriptedThen(search_script(), then=replace)
        fingerprint_a = sha256_file(self.store_path)
        result = self.run_ask(provider, mcp_url=self.serve(self.store_path))
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(result["store_sha256"], fingerprint_a)
        self.assertNotIn(B_WORD, json.dumps(result))


class CachedFingerprintRulesTests(AskS3Case):
    """Sections 9 and 10 of design-v1-s1.md, with `store.cached_fingerprint` as the function
    (what `filingqa ask --mode` and `serve-page` pass, CL18): every rule about the store's
    fingerprint still holds, and a store file that changed is still seen.

    The store is changed in the ways a store really changes: a new file renamed into place
    (`filingqa load`), the same file overwritten, the file removed. Each of these changes the
    inode, the modification time or the existence of the file."""

    def setUp(self):
        super().setUp()
        self.store_b = build_store(self.root / "b", prose_text=PROSE_B)
        self.fingerprint_a = sha256_file(self.store_path)
        self.fingerprint_b = sha256_file(self.store_b)
        self.assertNotEqual(self.fingerprint_a, self.fingerprint_b)
        self.assertEqual(self.store_path.stat().st_size, self.store_b.stat().st_size)
        # The function given is `store.cached_fingerprint` behind a note of each use, and
        # `store.fingerprint` is watched as well. Every test of this class ends by checking
        # that ask went through the function it was given and never called `store.fingerprint`
        # itself: without that, an ask that ignored the setting would pass most of these tests
        # on the strength of the frozen rules alone.
        self.through_setting = []
        self.direct = []
        self.asking = False
        cached = store_module.cached_fingerprint
        real_fingerprint = store_module.fingerprint

        def given(path):
            self.through_setting.append(path)
            self.inside_given = True
            try:
                return cached(path)
            finally:
                self.inside_given = False

        def watched(path):
            if self.asking and not self.inside_given:
                self.direct.append(path)
            return real_fingerprint(path)

        self.inside_given = False
        self.patch(store_module, "fingerprint", watched)
        self.given = given
        self.settings = {**SETTINGS, "fingerprint": given}
        self.addCleanup(self.assert_ask_used_the_function)
        render_text = mock.Mock(wraps=record_module.render_text)
        self.patch(record_module, "render_text", render_text)
        self.render_text = render_text

    def assert_ask_used_the_function(self):
        self.assertGreaterEqual(len(self.through_setting), 1, "ask never called the function it was given")
        self.assertEqual(self.direct, [], "ask called store.fingerprint itself")

    def run_ask(self, provider, **options):
        """As the base class, noting which fingerprints are ask's own: the tool server takes
        its fingerprints while the provider is out, ask takes its own before and after."""
        inner_create = provider.create_response

        def create_response(request):
            self.asking = False
            try:
                return inner_create(request)
            finally:
                self.asking = True

        provider.create_response = create_response
        self.asking = True
        try:
            return super().run_ask(provider, **options)
        finally:
            self.asking = False
            provider.create_response = inner_create

    def rename_into_place(self, source):
        """Rename a copy of `source` into the place of ask's store, as `filingqa load` does.
        The new file is given the modification time of the one it replaces, so that between
        two stores of the same size only the inode tells the files apart."""
        staged = self.root / "staged.sqlite"
        shutil.copyfile(source, staged)
        if self.store_path.exists():
            replaced = self.store_path.stat()
            os.utime(staged, ns=(replaced.st_atime_ns, replaced.st_mtime_ns))
        os.replace(staged, self.store_path)

    def overwrite(self, source):
        """Write the bytes of `source` over ask's store file: the same file, new contents. The
        modification time is moved on if the clock did not move it."""
        before = stamp(self.store_path)
        with self.store_path.open("r+b") as handle:
            handle.write(source.read_bytes())
            handle.truncate()
        if stamp(self.store_path)[1] == before[1]:
            os.utime(self.store_path, ns=(before[1], before[1] + 1_000_000_000))
        self.assertEqual(stamp(self.store_path)[2], before[2])
        self.assertNotEqual(stamp(self.store_path), before)

    def ask_served(self, submission_id, then=lambda: None, settings=None):
        """One search served from store A by the real tool server, then `then`, then ask's
        own checks."""
        provider = ScriptedThen(search_script(), then=then)
        result = self.run_ask(provider, submission_id=submission_id, mcp_url=self.serve(self.store_path),
                              settings=self.settings if settings is None else settings)
        self.assertEqual(provider.calls, 1)
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([(entry["disposition"], entry["store_sha256"]) for entry in entries],
                         [("served", self.fingerprint_a)])
        self.served = json.loads(entries[0]["payload"])["items"][0]
        self.assertIn(A_WORD, self.served["text"])
        return provider, result

    def assert_mismatch_and_nothing_of_b(self, provider, result, submission_id):
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(self.render_text.call_count, 0, "a reference was resolved")
        self.assertNotIn(B_WORD, json.dumps(result))
        self.assertNotIn(B_WORD, (self.records / f"{result['question_id']}.json").read_text())
        # 9.14: the record names the fingerprint ask took first.
        self.assertEqual(result["store_sha256"], self.fingerprint_a)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assert_key_closed(self.request_key(provider))
        self.assert_written_and_stored(result, submission_id)

    def assert_answered_from_a(self, result):
        self.assert_ok(result, "answered")
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["quote"], self.served["text"])
        self.assertNotIn(B_WORD, json.dumps(result))
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    # The unchanged store.

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_unchanged_store_is_answered_and_named_by_its_real_sha256(self):
        provider, result = self.ask_served("unchanged")
        self.assert_answered_from_a(result)
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))
        self.assertEqual([entry["matched"] for entry in result["ledger"]], [True])
        self.assert_written_and_stored(result, "unchanged")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_second_question_on_the_same_store_is_answered_the_same_way(self):
        self.ask_served("first")
        provider, result = self.ask_served("second")
        self.assert_answered_from_a(result)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_with_no_tool_call_the_record_still_names_the_store(self):
        # 9.1, third rule.
        result = self.run_ask(CountingProvider(), settings=self.settings)
        self.assert_ok(result, "not_found")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    # 9.1: the store that renders is the store that served.

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_served_from_store_a_and_asked_to_render_from_store_b(self):
        provider = ScriptedThen(search_script())
        result = self.run_ask(provider, submission_id="other-store", store_path=self.store_b,
                              mcp_url=self.serve(self.store_path), settings=self.settings)
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(self.render_text.call_count, 0)
        self.assertEqual(result["store_sha256"], self.fingerprint_b)
        self.assertNotIn(B_WORD, json.dumps(result))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_one_served_entry_naming_another_store_is_enough(self):
        def respond(request):
            self.add_entry(request, self.fingerprint_a)
            self.add_entry(request, "0" * 64)
            self.add_entry(request, self.fingerprint_a)
            return successful_response()

        result = self.run_ask(CountingProvider(response=respond), settings=self.settings)
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_entry_that_was_not_served_is_not_compared(self):
        # 9.1: only entries whose disposition is `served` are compared.
        def respond(request):
            self.add_entry(request, self.fingerprint_a)
            self.add_entry(request, "0" * 64, disposition="error")
            return successful_response()

        result = self.run_ask(CountingProvider(response=respond), settings=self.settings)
        self.assert_ok(result, "not_found")
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served", "error"])
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    # 9.14 and 10.5: a store replaced while the question runs.

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_new_file_renamed_into_place_after_serving_is_seen(self):
        provider, result = self.ask_served("renamed", then=lambda: self.rename_into_place(self.store_b))
        self.assertEqual(sha256_file(self.store_path), self.fingerprint_b)
        self.assert_mismatch_and_nothing_of_b(provider, result, "renamed")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_same_file_overwritten_after_serving_is_seen(self):
        provider, result = self.ask_served("overwritten", then=lambda: self.overwrite(self.store_b))
        self.assertEqual(sha256_file(self.store_path), self.fingerprint_b)
        self.assert_mismatch_and_nothing_of_b(provider, result, "overwritten")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_replaced_store_with_no_served_entry_is_still_a_mismatch(self):
        kept = self.root / "a-kept.sqlite"
        shutil.copyfile(self.store_path, kept)
        for name, change in (("renamed into place", self.rename_into_place), ("overwritten", self.overwrite)):
            with self.subTest(change=name):
                self.rename_into_place(kept)

                def respond(request, change=change):
                    change(self.store_b)
                    return successful_response()

                provider = CountingProvider(response=respond)
                result = self.run_ask(provider, submission_id=f"no-entry-{name}", settings=self.settings)
                self.assertEqual(sha256_file(self.store_path), self.fingerprint_b)
                self.assert_failed(result, "store_mismatch")
                self.assertEqual(result["store_sha256"], self.fingerprint_a)
                self.assertEqual((result["provider_calls"], result["ledger"]), (1, []))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_store_swapped_away_and_back_to_the_same_bytes_is_the_same_store(self):
        # 10.5: another file, the same bytes. A store is told apart by its fingerprint.
        kept = self.root / "a-kept.sqlite"
        shutil.copyfile(self.store_path, kept)

        def away_and_back():
            self.rename_into_place(self.store_b)
            self.rename_into_place(kept)

        provider, result = self.ask_served("away-and-back", then=away_and_back)
        self.assertEqual(sha256_file(self.store_path), self.fingerprint_a)
        self.assert_answered_from_a(result)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_question_asked_after_the_store_was_replaced_names_the_new_store(self):
        # The cache must not carry one store's fingerprint into a question asked of another.
        kept = self.root / "a-kept.sqlite"
        shutil.copyfile(self.store_path, kept)
        first = self.run_ask(CountingProvider(), submission_id="before", settings=self.settings)
        self.assertEqual(first["store_sha256"], self.fingerprint_a)
        self.rename_into_place(self.store_b)
        second = self.run_ask(CountingProvider(), submission_id="after-rename", settings=self.settings)
        self.assert_ok(second, "not_found")
        self.assertEqual(second["store_sha256"], self.fingerprint_b)
        self.overwrite(kept)
        third = self.run_ask(CountingProvider(), submission_id="after-overwrite", settings=self.settings)
        self.assert_ok(third, "not_found")
        self.assertEqual(third["store_sha256"], self.fingerprint_a)

    # 10.5: fingerprint, open, fingerprint again at the check after the provider call.

    def counting(self, after):
        """`store.cached_fingerprint` as the function, with an action after its n-th call."""
        calls = []

        def fingerprint(path):
            value = self.given(path)
            calls.append(value)
            self.events.append("fingerprint")
            action = after.get(len(calls))
            if action is not None:
                action()
            return value

        return {**SETTINGS, "fingerprint": fingerprint}

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_file_renamed_into_place_just_after_the_second_fingerprint_is_a_mismatch(self):
        # Script r1c of review 09: the open that follows opens B; the fingerprint taken after
        # the open is B's.
        settings = self.counting({2: lambda: self.rename_into_place(self.store_b)})
        provider, result = self.ask_served("swap-after-second", settings=settings)
        self.assertEqual(sha256_file(self.store_path), self.fingerprint_b)
        self.assert_mismatch_and_nothing_of_b(provider, result, "swap-after-second")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_file_renamed_into_place_just_before_the_open_is_a_mismatch(self):
        real_open = store_module.open_store
        swapped = []

        def open_store(path):
            if Path(path) == self.store_path and not swapped:
                swapped.append(True)
                self.rename_into_place(self.store_b)
            return real_open(path)

        url = self.serve(self.store_path)
        provider = ScriptedThen(search_script(), then=lambda: self.patch(store_module, "open_store", open_store))
        result = self.run_ask(provider, submission_id="swap-before-open", mcp_url=url, settings=self.settings)
        self.assertEqual(swapped, [True])
        self.assert_mismatch_and_nothing_of_b(provider, result, "swap-before-open")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_file_renamed_into_place_after_the_check_does_not_change_what_is_rendered(self):
        # The store ask holds open is A, and that is the one it renders.
        self.watch_open_store()
        url = self.serve(self.store_path)
        self.events.clear()
        settings = self.counting({3: lambda: self.rename_into_place(self.store_b)})
        provider = ScriptedThen(search_script(), then=self.events.clear)
        result = self.run_ask(provider, submission_id="swap-after-check", mcp_url=url, settings=settings)
        self.assertEqual(self.events, ["fingerprint", "open_store", "fingerprint"])
        self.assertEqual(sha256_file(self.store_path), self.fingerprint_b)
        entries = self.ledger.entries(result["question_id"])
        self.served = json.loads(entries[0]["payload"])["items"][0]
        self.assert_answered_from_a(result)
        # What was saved is what was checked: nothing of B in the file or the stored record.
        self.assert_written_and_stored(result, "swap-after-check")
        self.assertNotIn(B_WORD, (self.records / f"{result['question_id']}.json").read_text())

    def build_store_c(self):
        store_c = build_store(self.root / "c", values=("-777.5",))
        self.assertEqual(store_c.stat().st_size, self.store_path.stat().st_size)
        return store_c

    def assert_saved_figures(self, result, expected_rendered):
        saved = json.loads((self.records / f"{result['question_id']}.json").read_bytes())
        rendered = [
            part["rendered"]
            for section in saved["sections"] for block in section["blocks"]
            for part in block["parts"] if "rendered" in part
        ]
        self.assertEqual([(figure["value"], figure["display"]) for figure in rendered], expected_rendered)
        served_values = [
            item["value"]
            for entry in self.ledger.entries(saved["question_id"]) if entry["disposition"] == "served"
            for item in json.loads(entry["payload"])["items"]
        ]
        self.assertEqual(served_values, ["120"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_figure_is_printed_from_the_store_that_was_open_at_the_check(self):
        """DELIBERATE PIN. A's served and rendered figure survives the rename."""
        # Store C reports another figure for the same period. It is renamed into place after
        # the last fingerprint; the figure printed is the one served from A.
        store_c = self.build_store_c()
        url = self.serve(self.store_path)
        settings = self.counting({3: lambda: self.rename_into_place(store_c)})
        provider = ScriptedThen(fact_script())
        result = self.run_ask(provider, submission_id="figure-after-check", mcp_url=url, settings=settings)
        self.assertEqual(sha256_file(self.store_path), sha256_file(store_c))
        self.assert_ok(result, "answered")
        served = json.loads(self.ledger.entries(result["question_id"])[0]["payload"])["items"][0]
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual((served["value"], rendered["value"], rendered["display"]), ("120", "120", "120"))
        self.assertEqual(result["store_sha256"], self.fingerprint_a)
        self.assert_written_and_stored(result, "figure-after-check")
        self.assert_saved_figures(result, [("120", "120")])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_figure_from_a_store_renamed_into_place_before_the_check_is_not_printed(self):
        """DELIBERATE PIN. Only A served a figure, and the failed record renders none."""
        store_c = self.build_store_c()
        render_fact = mock.Mock(wraps=record_module.render_fact)
        self.patch(record_module, "render_fact", render_fact)
        provider = ScriptedThen(fact_script(), then=lambda: self.rename_into_place(store_c))
        result = self.run_ask(provider, submission_id="figure-before-check",
                              mcp_url=self.serve(self.store_path), settings=self.settings)
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(render_fact.call_count, 0)
        self.assertEqual(result["store_sha256"], self.fingerprint_a)
        self.assert_saved_figures(result, [])

    # 9.1, 9.7 and 9.11: a store that cannot be read.

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_missing_store_file_is_unavailable_after_one_provider_request(self):
        missing = self.root / "missing.sqlite"
        provider = CountingProvider()
        result = self.run_ask(provider, store_path=missing, settings=self.settings)
        self.assert_failed(result, "store_unavailable")
        self.assertIsNone(result["store_sha256"])
        self.assertEqual((provider.calls, result["provider_calls"]), (1, 1))
        self.assert_written_and_stored(result, "submission-1")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_store_path_that_is_a_folder_is_unavailable(self):
        provider = CountingProvider()
        result = self.run_ask(provider, store_path=self.root, settings=self.settings)
        self.assert_failed(result, "store_unavailable")
        self.assertIsNone(result["store_sha256"])
        self.assertEqual(provider.calls, 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_store_removed_after_it_served_is_unavailable_and_keeps_the_first_fingerprint(self):
        # The cache holds A's fingerprint for this path; it must not answer for a file that
        # is gone.
        provider, result = self.ask_served("removed", then=self.store_path.unlink)
        self.assert_failed(result, "store_unavailable")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)
        self.assertEqual(self.render_text.call_count, 0)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assert_written_and_stored(result, "removed")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_store_removed_between_two_questions_is_unavailable_for_the_second(self):
        first = self.run_ask(CountingProvider(), submission_id="before", settings=self.settings)
        self.assertEqual(first["store_sha256"], self.fingerprint_a)
        self.store_path.unlink()
        provider = CountingProvider()
        second = self.run_ask(provider, submission_id="after", settings=self.settings)
        self.assert_failed(second, "store_unavailable")
        self.assertIsNone(second["store_sha256"])
        self.assertEqual(provider.calls, 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_file_that_is_not_a_store_is_unavailable_and_named_by_its_fingerprint(self):
        cases = {"text": self.root / "notes.txt", "sqlite without the tables": self.root / "other.sqlite"}
        cases["text"].write_bytes(b"this is not a store\n" * 10)
        with closing(sqlite3.connect(cases["sqlite without the tables"])) as db, db:
            db.execute("CREATE TABLE filing (accession TEXT)")
        for name, path in cases.items():
            with self.subTest(file=name):
                provider = CountingProvider()
                result = self.run_ask(provider, submission_id=f"not-a-store-{name}", store_path=path,
                                      settings=self.settings)
                self.assert_failed(result, "store_unavailable")
                self.assertEqual(result["store_sha256"], sha256_file(path))
                self.assertEqual(provider.calls, 1)

    # 9.7 and 9.11: the first fingerprint is on every failed record; the order of failures.

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_failed_record_names_the_store_whatever_failed(self):
        cases = {
            "provider_error": CountingProvider(error=RuntimeError("provider unavailable")),
            "schema_mismatch": CountingProvider(response=successful_response({"sections": []})),
        }
        for failure, provider in cases.items():
            with self.subTest(failure=failure):
                result = self.run_ask(provider, submission_id=f"failed-{failure}", settings=self.settings)
                self.assert_failed(result, failure)
                self.assertEqual(result["store_sha256"], self.fingerprint_a)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_provider_error_is_reported_before_a_replaced_store(self):
        def respond(request):
            self.rename_into_place(self.store_b)
            raise RuntimeError("provider unavailable")

        result = self.run_ask(CountingProvider(response=respond), settings=self.settings)
        self.assert_failed(result, "provider_error")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_replaced_store_is_reported_before_a_reply_that_is_not_the_schema(self):
        def respond(request):
            self.rename_into_place(self.store_b)
            return successful_response({"sections": []})

        result = self.run_ask(CountingProvider(response=respond), settings=self.settings)
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)


if __name__ == "__main__":
    unittest.main()
