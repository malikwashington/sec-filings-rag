"""MC18 and MC17 at the HTTP gate and tools.call boundary."""
import inspect
import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.testclient import TestClient

from filingqa import server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import build_store, filing


NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
SCOPE = tools.Scope(("AAA",), ("10-K",))
SEARCH = {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["AAA"]}}
FACTS = {"name": "get_facts", "arguments": {"metric": "revenue", "span": "year", "tickers": ["AAA"]}}
STOP = "No more searches: answer now from what you have."
BUDGET = '{"v":1,"error":{"code":"budget_spent"}}'


class ServerCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = build_store(root / "store.sqlite", [
            filing("0000000001-25-000001", "AAA", "10-K", "2025-02-10", ["The tariff raised costs."]),
        ])
        self.ledger = Ledger(root / "ledger.sqlite")

    def question(self, name, calls=8, chars=24000, *, opened=NOW, **options):
        self.ledger.open_question(name, "key-" + name, SCOPE, calls, chars, 60, opened, **options)

    def client(self, **options):
        return TestClient(server_mcp.build_app(self.store, self.ledger, "fixture", clock=lambda: NOW,
                                               **options))

    def post(self, client, name, method, params=None):
        return client.post("/mcp", headers={
            "Authorization": "Bearer fixture", "X-Request-Key": "key-" + name,
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    def result(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def call(self, client, name, params=SEARCH, *, error=False):
        result = self.result(self.post(client, name, "tools/call", params))
        self.assertIs(result["isError"], error, result)
        content, = result["content"]
        self.assertEqual(content["type"], "text")
        return content["text"]


class KeyGateTests(ServerCase):
    def assert_list_then_stop(self, client, name, live_listing):
        self.assertEqual(self.ledger.key_state("key-" + name, NOW), "spent")
        self.assertFalse(self.ledger.spent(name))
        self.assertEqual(self.result(self.post(client, name, "tools/list")), live_listing)
        text = self.call(client, name, FACTS)
        served, stopped = self.ledger.entries(name)
        self.assertEqual(served["disposition"], "served")
        self.assertEqual((stopped["disposition"], stopped["tool"], stopped["payload"], stopped["handles"]),
                         ("stopped", "get_facts", text, []))
        self.assertEqual(json.loads(text), {
            "v": 1, "call_id": stopped["call_id"], "tool": "get_facts",
            "items": [], "left_out": None, "note": [STOP],
        })
        self.assertFalse(self.ledger.spent(name))

    def test_last_slot(self):
        self.question("slots", calls=1)
        with self.client(soft_stop=True) as client:
            listing = self.result(self.post(client, "slots", "tools/list"))
            self.assertTrue(json.loads(self.call(client, "slots"))["items"])
            remaining = self.ledger.remaining("slots")
            self.assertEqual(remaining["calls"], 0)
            self.assertGreater(remaining["chars"], 0)
            self.assert_list_then_stop(client, "slots", listing)

    def test_last_character(self):
        self.question("control")
        with self.client(soft_stop=True) as client:
            listing = self.result(self.post(client, "control", "tools/list"))
            # Measure the real result so the next question consumes its exact character budget.
            size = len(self.call(client, "control"))
            self.question("chars", chars=size)
            self.assertTrue(json.loads(self.call(client, "chars"))["items"])
            remaining = self.ledger.remaining("chars")
            self.assertEqual(remaining["chars"], 0)
            self.assertGreater(remaining["calls"], 0)
            self.assert_list_then_stop(client, "chars", listing)

    def test_other_methods_reach_the_live_transport(self):
        """DELIBERATE PIN. Session setup, ping and non-POST verbs still reach MCP."""
        self.question("live")
        self.question("used", calls=1)
        initialize = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "clientInfo": {"name": "fixture", "version": "1"}}
        with self.client(soft_stop=True) as client:
            self.call(client, "used")
            for method, params in (("initialize", initialize), ("ping", {})):
                with self.subTest(method=method):
                    live = self.result(self.post(client, "live", method, params))
                    self.assertEqual(self.result(self.post(client, "used", method, params)), live)
            for verb in ("GET", "DELETE"):
                with self.subTest(verb=verb):
                    # A JSON-only Accept header avoids opening an event stream on GET.
                    headers = {"Authorization": "Bearer fixture", "Accept": "application/json"}
                    live = client.request(verb, "/mcp", headers={**headers, "X-Request-Key": "key-live"})
                    used = client.request(verb, "/mcp", headers={**headers, "X-Request-Key": "key-used"})
                    self.assertNotIn(live.status_code, (401, 403))
                    self.assertEqual(used.status_code, live.status_code)

    def test_marked_spent(self):
        """DELIBERATE PIN. The explicit mark wins even when the last slot has been used."""
        for soft in (False, True):
            with self.client(soft_stop=soft) as client:
                for slots in (1, 8):
                    with self.subTest(soft_stop=soft, slots=slots):
                        name = f"marked-{soft}-{slots}"
                        self.question(name, calls=slots)
                        self.call(client, name)
                        self.ledger.mark_spent(name)
                        before = self.ledger.entries(name)
                        self.assertEqual(self.post(client, name, "tools/list").status_code, 403)
                        self.assertEqual(self.call(client, name, error=True), BUDGET)
                        self.assertEqual(self.ledger.entries(name), before)

    def test_closed_expired_unknown(self):
        """DELIBERATE PIN. These keys receive 403 on listing and calling in either mode."""
        self.question("expired", opened=NOW - timedelta(minutes=1))
        self.question("closed")
        self.ledger.close("closed", NOW)
        for soft in (False, True):
            with self.client(soft_stop=soft) as client:
                for name in ("closed", "expired", "unknown"):
                    for method, params in (("tools/list", {}), ("tools/call", SEARCH)):
                        with self.subTest(soft_stop=soft, name=name, method=method):
                            self.assertEqual(self.post(client, name, method, params).status_code, 403)

    def test_hard_budget(self):
        """DELIBERATE PIN. The hard gate denies listing and returns the fixed call error."""
        self.question("control")
        with self.client(soft_stop=False) as client:
            size = len(self.call(client, "control"))
            for name, calls, chars in (("slots", 1, 24000), ("chars", 8, size)):
                with self.subTest(name=name):
                    self.question(name, calls=calls, chars=chars)
                    listed = self.result(self.post(client, name, "tools/list"))
                    self.assertIn("search_text", [tool["name"] for tool in listed["tools"]])
                    self.assertTrue(json.loads(self.call(client, name))["items"])
                    self.assertFalse(self.ledger.spent(name))
                    self.assertEqual(self.ledger.key_state("key-" + name, NOW), "spent")
                    self.assertEqual(self.post(client, name, "tools/list").status_code, 403)
                    self.assertEqual(self.call(client, name, error=True), BUDGET)
                    self.assertTrue(self.ledger.spent(name))
                    self.assertEqual([row["disposition"] for row in self.ledger.entries(name)], ["served"])


class QuotaDispatchTests(ServerCase):
    def check_dispatch(self, app_quota):
        self.question("loop", quota=True)
        self.question("workflow", quota=False)
        signature = inspect.signature(tools.call)
        empty = {"items": [], "left_out": None}
        with patch.object(tools, "call", autospec=True, return_value=empty) as call, \
                self.client(quota=app_quota) as client:
            for params in (SEARCH, FACTS):
                for name, question_quota in (("loop", True), ("workflow", False), ("loop", True)):
                    with self.subTest(question=name, tool=params["name"]):
                        call.reset_mock()
                        self.call(client, name, params)
                        call.assert_called_once()
                        bound = signature.bind(*call.call_args.args, **call.call_args.kwargs)
                        self.assertEqual(bound.arguments["tool"], params["name"])
                        if app_quota:
                            bound.apply_defaults()
                            self.assertIs(bound.arguments["quota"], question_quota)
                        else:
                            self.assertNotIn("quota", bound.arguments)

    def test_interleaved_question_quotas(self):
        self.check_dispatch(True)

    def test_disabled_app_omits_quota(self):
        self.check_dispatch(False)
