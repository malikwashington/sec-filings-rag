import copy
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa import store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402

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


class AskTests(unittest.TestCase):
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
            second_provider, submission_id="submission-final", question="A changed question must not be sent.",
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


if __name__ == "__main__":
    unittest.main()
