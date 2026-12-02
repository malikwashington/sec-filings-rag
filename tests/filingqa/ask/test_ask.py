import copy
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa import search, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing, serve_asgi  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
MCP_URL = "http://127.0.0.1:8765/mcp"
TOKEN = "ask-test-token"
QUESTION = "What was NVIDIA revenue?"
SCOPE = Scope(("NVDA",), ("10-K",))
SETTINGS = {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60}
REPLY = {
    "sections": [],
    "not_found": [{"reason": "no evidence served", "subject": "NVDA"}],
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


class AskTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
        corpus = make_corpus(root, [make_filing(ACC1, extraction=extraction, page=page)])
        self.store_path = root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [ACC1])
        self.records = root / "records"
        self.records.mkdir()
        self.ledger_path = root / "ledger.sqlite"
        self.ledger = Ledger(self.ledger_path)

    def run_ask(self, provider, *, submission_id="submission-1", question=QUESTION, scope=SCOPE, settings=None):
        return ask_module.ask(
            question, scope, submission_id, provider, self.store_path, self.ledger, self.records,
            MCP_URL, TOKEN, SETTINGS if settings is None else settings, now=lambda: NOW,
        )

    def request_key(self, provider, index=0):
        return provider.requests[index]["tools"][0]["headers"]["X-Request-Key"]

    def assert_key_closed(self, key):
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.admit(key, "get_facts", {
                "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
            }, NOW + timedelta(seconds=1))
        self.assertEqual(caught.exception.reason, "closed")

    def assert_failed_record(self, result, failure):
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failure"], failure)
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["not_found"], [])
        self.assertIsNone(result["outcome"])
        self.assertTrue((self.records / f"{result['question_id']}.json").is_file())


class AskTests(AskTestCase):
    def test_one_provider_call_exact_request_shape_and_closed_key_on_success(self):
        provider = CountingProvider()
        result = self.run_ask(provider)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(len(provider.requests), 1)
        request = provider.requests[0]
        self.assertEqual(set(request), {"instructions", "input", "store", "tools", "text"})
        self.assertIsInstance(request["instructions"], str)
        self.assertNotEqual(request["instructions"], "")
        self.assertEqual(request["input"], QUESTION)
        self.assertIs(request["store"], False)
        self.assertEqual(len(request["tools"]), 1)
        tool = request["tools"][0]
        self.assertEqual(set(tool), {
            "type", "server_label", "server_url", "headers", "allowed_tools", "require_approval",
        })
        self.assertEqual(tool["type"], "mcp")
        self.assertIsInstance(tool["server_label"], str)
        self.assertNotEqual(tool["server_label"], "")
        self.assertEqual(tool["server_url"], MCP_URL)
        self.assertEqual(set(tool["headers"]), {"Authorization", "X-Request-Key"})
        self.assertEqual(tool["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertNotEqual(tool["headers"]["X-Request-Key"], "")
        self.assertEqual(tool["allowed_tools"], ["get_facts", "search_text"])
        self.assertEqual(tool["require_approval"], "never")
        self.assertEqual(request["text"]["format"]["type"], "json_schema")
        self.assertIs(request["text"]["format"]["strict"], True)
        self.assertIsInstance(request["text"]["format"]["schema"], dict)
        self.assertNotIn(self.request_key(provider), json.dumps(result))
        self.assert_key_closed(self.request_key(provider))

    def test_submission_is_reserved_before_the_provider_and_pending_repeat_sends_nothing(self):
        nested = CountingProvider()
        observed = {}

        def reenter(request):
            observed["pending"] = self.run_ask(nested, submission_id="submission-reentrant")
            return successful_response()

        outer = CountingProvider(response=reenter)
        result = self.run_ask(outer, submission_id="submission-reentrant")
        self.assertEqual(observed["pending"], {"status": "pending"})
        self.assertEqual(outer.calls, 1)
        self.assertEqual(nested.calls, 0)
        self.assertEqual(result["status"], "ok")
        self.assert_key_closed(self.request_key(outer))

    def test_final_repeat_returns_the_stored_record_without_a_provider_call(self):
        first_provider = CountingProvider()
        first = self.run_ask(first_provider, submission_id="submission-final")
        self.ledger = Ledger(self.ledger_path)
        second_provider = CountingProvider()
        second = self.run_ask(
            second_provider, submission_id="submission-final", question=QUESTION,
        )
        self.assertEqual(first_provider.calls, 1)
        self.assertEqual(second_provider.calls, 0)
        self.assertEqual(second, first)
        self.assertEqual(second["question"], QUESTION)
        stored = json.loads((self.records / f"{first['question_id']}.json").read_bytes())
        self.assertEqual(second, stored)

    def test_provider_exception_is_provider_error_and_still_closes_the_key(self):
        provider = CountingProvider(error=RuntimeError("provider unavailable"))
        result = self.run_ask(provider, submission_id="submission-provider-error")
        self.assertEqual(provider.calls, 1)
        self.assert_failed_record(result, "provider_error")
        self.assert_key_closed(self.request_key(provider))

    def test_non_json_and_schema_invalid_replies_are_schema_mismatch_and_close_keys(self):
        cases = [
            ("not JSON", response_with_text("this is not JSON")),
            ("valid JSON wrong schema", successful_response({"sections": []})),
            ("JSON scalar", response_with_text("null")),
        ]
        for index, (name, response) in enumerate(cases):
            with self.subTest(case=name):
                provider = CountingProvider(response=response)
                result = self.run_ask(provider, submission_id=f"submission-schema-{index}")
                self.assertEqual(provider.calls, 1)
                self.assert_failed_record(result, "schema_mismatch")
                self.assert_key_closed(self.request_key(provider))

    def test_spent_budget_outranks_the_provider_reply_and_closes_the_key(self):
        ledger = self.ledger
        observed = {}

        def spend(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            arguments = {
                "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
            }
            ledger.admit(key, "get_facts", arguments, NOW)
            with self.assertRaises(ledger_module.Refused) as caught:
                ledger.admit(key, "get_facts", arguments, NOW)
            observed["reason"] = caught.exception.reason
            return successful_response({
                "sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [{"text": "This must not survive."}]},
                ]}],
                "not_found": [],
            })

        provider = CountingProvider(response=spend)
        settings = dict(SETTINGS, max_tool_calls=1)
        result = self.run_ask(provider, submission_id="submission-budget", settings=settings)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(observed["reason"], "budget_spent")
        self.assert_failed_record(result, "budget_spent")
        self.assert_key_closed(self.request_key(provider))
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["disposition"], "cancelled")


class RequestKeyTests(AskTestCase):
    """G2: the key is 256 random bits, minted for one question, valid for its time to live
    and bound to that question's scope."""

    def test_key_is_64_hex_characters_and_fresh_for_every_question(self):
        keys = []
        for index in range(4):
            provider = CountingProvider()
            self.run_ask(provider, submission_id=f"submission-key-{index}")
            keys.append(self.request_key(provider))
        for key in keys:
            with self.subTest(key=key):
                self.assertRegex(key, r"\A(?:[0-9a-f]{64}|[0-9A-F]{64})\Z")
                self.assertNotIn("submission-key", key)
        self.assertEqual(len(set(keys)), 4)
        # Independent draws do not share long runs: a counter behind a fixed prefix would.
        for first, second in zip(keys, keys[1:]):
            self.assertLess(sum(a == b for a, b in zip(first, second)), 32)

    def test_key_is_bound_to_the_scope_of_its_own_question(self):
        seen = {}

        def look(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            seen[request["input"]] = self.ledger.scope_of(key)
            return successful_response()

        narrow = Scope(("NVDA",), ("10-K",))
        wide = Scope(("NVDA", "AAPL"), ("10-K", "10-Q"))
        self.run_ask(CountingProvider(response=look), submission_id="scope-narrow",
                     question="narrow", scope=narrow)
        self.run_ask(CountingProvider(response=look), submission_id="scope-wide",
                     question="wide", scope=wide)
        # Every question's scope covers both forms, whatever the caller passed.
        self.assertEqual(seen, {"narrow": Scope(("NVDA",), ("10-K", "10-Q")), "wide": wide})

    def test_key_expires_after_its_time_to_live(self):
        observed = {}
        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}

        def use_late(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            call_id, _ = self.ledger.admit(key, "get_facts", arguments, NOW + timedelta(seconds=59))
            observed["inside"] = call_id
            with self.assertRaises(ledger_module.Refused) as caught:
                self.ledger.admit(key, "get_facts", arguments, NOW + timedelta(seconds=61))
            observed["after"] = caught.exception.reason
            return successful_response()

        provider = CountingProvider(response=use_late)
        self.run_ask(provider, submission_id="submission-ttl", settings=dict(SETTINGS, key_ttl_seconds=60))
        self.assertIsInstance(observed["inside"], str)
        self.assertEqual(observed["after"], "expired")

    def test_the_record_holds_the_hash_of_the_key_it_sent(self):
        import hashlib

        provider = CountingProvider()
        result = self.run_ask(provider, submission_id="submission-hash")
        key = self.request_key(provider)
        self.assertEqual(result["key_sha256"], hashlib.sha256(key.encode()).hexdigest())
        written = (self.records / f"{result['question_id']}.json").read_text()
        self.assertNotIn(key, written)
        self.assertNotIn(key.encode(), self.ledger_path.read_bytes())


class DurableSubmissionTests(AskTestCase):
    """Q1: the submission id is reserved durably before anything is sent."""

    def test_pending_submission_is_seen_by_a_new_ledger_object_on_the_same_file(self):
        nested = CountingProvider()
        observed = {}

        def restart_during_the_provider_call(request):
            reopened = Ledger(self.ledger_path)
            observed["pending"] = ask_module.ask(
                QUESTION, SCOPE, "submission-durable", nested, self.store_path, reopened,
                self.records, MCP_URL, TOKEN, SETTINGS, now=lambda: NOW,
            )
            observed["records"] = sorted(path.name for path in self.records.iterdir())
            return successful_response()

        outer = CountingProvider(response=restart_during_the_provider_call)
        result = self.run_ask(outer, submission_id="submission-durable")
        self.assertEqual(observed["pending"], {"status": "pending"})
        self.assertEqual(observed["records"], [])
        self.assertEqual((outer.calls, nested.calls), (1, 0))
        self.assertEqual(result["status"], "ok")

    def test_a_submission_left_pending_by_a_crash_is_not_sent_again(self):
        class Crash(BaseException):
            pass

        provider = CountingProvider(error=Crash())
        try:
            self.run_ask(provider, submission_id="submission-crash")
        except Crash:
            pass
        self.ledger = Ledger(self.ledger_path)
        again = CountingProvider()
        result = self.run_ask(again, submission_id="submission-crash")
        self.assertEqual(again.calls, 0)
        self.assertIn(result["status"], ("pending", "failed"))


class EveryExitPathClosesTests(AskTestCase):
    """G5 and section 3.12: the question is closed on every path, cancellation included."""

    def test_cancellation_and_interrupt_close_the_key_and_cancel_admitted_calls(self):
        import asyncio

        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
        for index, error in enumerate((KeyboardInterrupt(), asyncio.CancelledError(), SystemExit(1))):
            with self.subTest(error=type(error).__name__):
                seen = {}

                def admit_then_stop(request, error=error):
                    seen["key"] = request["tools"][0]["headers"]["X-Request-Key"]
                    seen["call_id"], _ = self.ledger.admit(seen["key"], "get_facts", arguments, NOW)
                    raise error

                provider = CountingProvider(response=admit_then_stop)
                try:
                    self.run_ask(provider, submission_id=f"submission-cancel-{index}")
                except BaseException as raised:  # noqa: BLE001 - the propagation is not what is tested
                    self.assertIs(raised, error)
                self.assertEqual(provider.calls, 1)
                self.assert_key_closed(seen["key"])
                with self.assertRaises(ledger_module.Refused) as caught:
                    self.ledger.record(seen["call_id"], "served", b"late", [], "store", NOW)
                self.assertEqual(caught.exception.reason, "closed")


class AdvertisedReplySchemaTests(AskTestCase):
    """Section 3.12: text.format is a strict json_schema; it is the reply's schema (R1)."""

    def advertised(self):
        provider = CountingProvider()
        self.run_ask(provider, submission_id="submission-schema-shape")
        return provider.requests[0]["text"]["format"]["schema"]

    def test_the_advertised_schema_accepts_replies_and_refuses_what_is_not_a_reply(self):
        import jsonschema

        fact, text = "F-0123456789abcdef", "S-0001045810-26-000021/12@100-200"
        valid = [
            {"sections": [], "not_found": []},
            {"sections": [{"kind": kind, "blocks": [
                {"type": "claim", "parts": [{"text": "See "}, {"ref": fact},
                                            {"ref": text, "start": 100, "end": 150}]},
            ]} for kind in ("summary", "figures", "discussion", "comparison")],
             "not_found": [{"reason": reason, "subject": "NVDA"} for reason in (
                 "no evidence served", "company not in corpus", "period not covered", "metric not available")]},
        ]
        claim = {"type": "claim", "parts": [{"ref": fact}]}
        invalid = {
            "empty object": {},
            "missing not_found": {"sections": []},
            "extra root key": {"sections": [], "not_found": [], "title": "x"},
            "section kind outside the list": {"sections": [{"kind": "risks", "blocks": [claim]}], "not_found": []},
            "section with a title": {"sections": [{"kind": "summary", "blocks": [claim], "title": "x"}],
                                     "not_found": []},
            "block that is not a claim": {"sections": [{"kind": "summary", "blocks": [
                {"type": "table", "parts": [{"ref": fact}]}]}], "not_found": []},
            "claim with no parts": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": []}]}], "not_found": []},
            "part with neither text nor ref": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"value": "215.9"}]}]}], "not_found": []},
            "reason outside the list": {"sections": [], "not_found": [{"reason": "unknown", "subject": "NVDA"}]},
            "not_found without a subject": {"sections": [], "not_found": [{"reason": "period not covered"}]},
        }
        schema = self.advertised()
        self.assertNotEqual(schema, {})
        validator = jsonschema.Draft202012Validator(schema)
        for reply in valid:
            with self.subTest(valid=json.dumps(reply)[:60]):
                self.assertEqual(list(validator.iter_errors(reply)), [])
        for name, reply in invalid.items():
            with self.subTest(invalid=name):
                self.assertTrue(list(validator.iter_errors(reply)))


class SpentBudgetThroughTheServerTests(AskTestCase):
    """Sections 3.8 and 3.12: the server marks the question when a call finds the budget spent,
    and ask reports failed: budget_spent whatever the provider then replied."""

    def test_a_scripted_second_call_over_a_budget_of_one_ends_failed_budget_spent(self):
        with closing(sqlite3.connect(self.store_path)) as db, db:
            search.build_passages(db)
        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
        script = {
            "calls": [{"tool": "get_facts", "arguments": arguments}] * 2,
            "reply": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
            ]}], "not_found": []},
        }
        provider = standin.ScriptedProvider(script)
        app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: NOW)
        with serve_asgi(app) as mcp_url:
            result = ask_module.ask(
                QUESTION, SCOPE, "submission-server-budget", provider, self.store_path, self.ledger,
                self.records, mcp_url, TOKEN, dict(SETTINGS, max_tool_calls=1), now=lambda: NOW,
            )
        self.assertEqual(provider.calls, 1)
        self.assert_failed_record(result, "budget_spent")
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([entry["disposition"] for entry in entries], ["served"])
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])

    def test_the_same_script_within_budget_is_ok(self):
        with closing(sqlite3.connect(self.store_path)) as db, db:
            search.build_passages(db)
        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
        script = {
            "calls": [{"tool": "get_facts", "arguments": arguments}] * 2,
            "reply": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:1:0"}]},
            ]}], "not_found": []},
        }
        provider = standin.ScriptedProvider(script)
        app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: NOW)
        with serve_asgi(app) as mcp_url:
            result = ask_module.ask(
                QUESTION, SCOPE, "submission-server-in-budget", provider, self.store_path, self.ledger,
                self.records, mcp_url, TOKEN, dict(SETTINGS, max_tool_calls=2), now=lambda: NOW,
            )
        self.assertEqual((result["status"], result["failure"], result["outcome"]), ("ok", None, "answered"))
        self.assertEqual([entry["matched"] for entry in result["ledger"]], [True, True])


if __name__ == "__main__":
    unittest.main()
