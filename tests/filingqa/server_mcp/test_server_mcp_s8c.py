"""MC18 and MC17 at the HTTP gate and tools.call boundary."""
import inspect
import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.testclient import TestClient

from filingqa import companies, server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import build_store, filing


NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
SCOPE = tools.Scope(("GOOGL",), ("10-K",))
SEARCH = {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["GOOGL"]}}
FACTS = {"name": "get_facts", "arguments": {"metric": "revenue", "span": "year", "tickers": ["GOOGL"]}}
STOP = "No more searches: answer now from what you have."
BUDGET = '{"v":1,"error":{"code":"budget_spent"}}'


class ServerCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = build_store(root / "store.sqlite", [
            filing("0000000001-25-000001", "GOOGL", "10-K", "2025-02-10",
                   [f"The tariff raised costs for product {i}." for i in range(20)]),
        ])
        self.ledger = Ledger(root / "ledger.sqlite")
        self.now = NOW

    def question(self, name, calls=8, chars=24000, **options):
        self.ledger.open_question(name, "key-" + name, SCOPE, calls, chars, 60, self.now, **options)

    def client(self, **options):
        return TestClient(server_mcp.build_app(self.store, self.ledger, "fixture", clock=lambda: self.now,
                                               **options))

    def post(self, client, name, method, params=None, *, token="fixture"):
        headers = {"X-Request-Key": "key-" + name, "Accept": "application/json, text/event-stream"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        return client.post("/mcp", headers=headers,
                           json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    def result(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        reply = response.json()
        self.assertIn("result", reply, reply)
        return reply["result"]

    def call(self, client, name, params=SEARCH, *, error=False):
        result = self.result(self.post(client, name, "tools/call", params))
        self.assertIs(result["isError"], error, result)
        content, = result["content"]
        self.assertEqual(content["type"], "text")
        return content["text"]


class KeyGateTests(ServerCase):
    def listing(self, client, name, *, named=False):
        listed = self.result(self.post(client, name, "tools/list"))["tools"]
        expected = ["search_text", "get_facts"]
        if named:
            expected.append("select_evidence")
        self.assertCountEqual([tool["name"] for tool in listed], expected)
        return listed

    def stopped_call(self, client, name, params):
        text = self.call(client, name, params)
        payload = json.loads(text)
        self.assertTrue(payload["call_id"])
        self.assertEqual(payload, {
            "v": 1, "call_id": payload["call_id"], "tool": params["name"],
            "items": [], "left_out": None, "note": [STOP],
        })
        return text

    def assert_free_stops(self, client, name, live_listing, requests):
        balance = self.ledger.remaining(name)
        rows = self.ledger.entries(name)
        self.assertEqual([row["disposition"] for row in rows], ["served"])
        self.assertEqual(self.ledger.key_state("key-" + name, self.now), "spent")
        self.assertFalse(self.ledger.spent(name))
        late = self.ledger.late_calls()
        for count, params in enumerate(requests, 1):
            with self.subTest(question=name, stop=count, tool=params["name"]):
                self.assertCountEqual(self.result(self.post(client, name, "tools/list"))["tools"], live_listing)
                text = self.stopped_call(client, name, params)
                if count <= 4:
                    new_rows = self.ledger.entries(name)
                    self.assertEqual(new_rows[:-1], rows)
                    row = new_rows[-1]
                    self.assertEqual((row["disposition"], row["tool"], row["payload"],
                                      row["call_id"], row["handles"]),
                                     ("stopped", params["name"], text, json.loads(text)["call_id"], []))
                    rows = new_rows
                else:
                    self.assertEqual(self.ledger.entries(name), rows)
                    late.append({"tool": params["name"], "reason": "after_stop", "when": self.now.isoformat()})
                self.assertEqual(self.ledger.late_calls(), late)
                self.assertEqual(self.ledger.remaining(name), balance)
                self.assertFalse(self.ledger.spent(name))

    def test_last_slot(self):
        """DELIBERATE PIN. An exhausted slot still permits discovery before every free stop."""
        self.question("slots", calls=1)
        with self.client(soft_stop=True) as client:
            listing = self.listing(client, "slots")
            self.assertTrue(json.loads(self.call(client, "slots"))["items"])
            remaining = self.ledger.remaining("slots")
            self.assertEqual(remaining["calls"], 0)
            self.assertGreater(remaining["chars"], 0)
            self.assert_free_stops(client, "slots", listing, [FACTS, SEARCH, FACTS, SEARCH, FACTS])

    def test_selection_after_last_slot(self):
        """DELIBERATE PIN. Selection of a previously served handle also stops after exhaustion."""
        self.question("slots", calls=1)
        with self.client(soft_stop=True, companies=companies.load(self.store)) as client:
            listing = self.listing(client, "slots", named=True)
            handle = json.loads(self.call(client, "slots"))["items"][0]["handle"]
            select = {"name": "select_evidence", "arguments": {"handles": [handle]}}
            self.assert_free_stops(client, "slots", listing, [select, SEARCH, FACTS, select, select])

    def test_last_character(self):
        """DELIBERATE PIN. Character exhaustion allows listing and free stops while slots remain."""
        self.question("control")
        with self.client(soft_stop=True) as client:
            listing = self.listing(client, "control")
            # Measure the real result so the next question consumes its exact character budget.
            size = len(self.call(client, "control"))
            self.question("chars", chars=size)
            self.assertTrue(json.loads(self.call(client, "chars"))["items"])
            remaining = self.ledger.remaining("chars")
            self.assertEqual(remaining["chars"], 0)
            self.assertGreater(remaining["calls"], 0)
            self.assert_free_stops(client, "chars", listing, [SEARCH, FACTS, SEARCH, FACTS, SEARCH])

    def test_other_methods_reach_the_live_transport(self):
        """DELIBERATE PIN. Session setup, ping and non-POST verbs still reach MCP."""
        self.question("live")
        initialize = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "clientInfo": {"name": "fixture", "version": "1"}}
        for soft in (False, True):
            with self.client(soft_stop=soft) as client:
                for marked in (False, True):
                    name = f"used-{soft}-{marked}"
                    self.question(name, calls=1)
                    self.call(client, name)
                    if marked:
                        self.ledger.mark_spent(name)
                    for method, params in (("initialize", initialize), ("ping", {})):
                        with self.subTest(soft=soft, marked=marked, method=method):
                            live = self.result(self.post(client, "live", method, params))
                            self.assertEqual(self.result(self.post(client, name, method, params)), live)
                    for verb in ("GET", "DELETE"):
                        with self.subTest(soft=soft, marked=marked, verb=verb):
                            # JSON-only Accept avoids opening an event stream on GET.
                            headers = {"Authorization": "Bearer fixture", "Accept": "application/json"}
                            live = client.request(verb, "/mcp", headers={**headers, "X-Request-Key": "key-live"})
                            used = client.request(verb, "/mcp", headers={**headers, "X-Request-Key": "key-" + name})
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

    def test_spent_mark_is_per_question(self):
        """DELIBERATE PIN. One explicit mark leaves another exhausted key on the soft path."""
        with self.client(soft_stop=True) as client:
            for name in ("marked", "unmarked"):
                self.question(name, calls=1)
                listing = self.listing(client, name)
                self.call(client, name)
            self.ledger.mark_spent("marked")
            self.assertEqual(self.post(client, "marked", "tools/list").status_code, 403)
            self.assert_free_stops(client, "unmarked", listing, [FACTS])
            self.assertEqual(self.post(client, "marked", "tools/list").status_code, 403)
            self.assertEqual(self.call(client, "marked", error=True), BUDGET)

    def test_exhausted_key_requires_bearer(self):
        """DELIBERATE PIN. Authentication precedes the soft gate on listing and calling."""
        self.question("used", calls=1)
        with self.client(soft_stop=True) as client:
            self.call(client, "used")
            before = self.ledger.entries("used")
            for token in (None, "wrong"):
                for method, params in (("tools/list", {}), ("tools/call", SEARCH)):
                    with self.subTest(token=token, method=method):
                        reply = self.post(client, "used", method, params, token=token)
                        self.assertEqual(reply.status_code, 401)
            self.assertEqual(self.ledger.entries("used"), before)
            self.assertEqual(self.ledger.late_calls(), [])

    def test_closed_expired_unknown(self):
        """DELIBERATE PIN. Closing or expiring takes precedence even with zero slots."""
        for soft in (False, True):
            with self.client(soft_stop=soft) as client:
                keys = []
                for state in ("expired", "closed"):
                    if state == "closed":
                        # Expire the first pair, then open and close the second pair within its TTL.
                        self.now += timedelta(minutes=10)
                    for calls in (1, 8):
                        name = f"{state}-{soft}-{calls}"
                        self.question(name, calls=calls)
                        self.call(client, name)
                        if state == "closed":
                            self.ledger.close(name, self.now)
                        keys.append((name, state))
                for name, state in [*keys, ("unknown", "unknown")]:
                    with self.subTest(soft_stop=soft, name=name):
                        late = self.ledger.late_calls()
                        self.assertEqual(self.post(client, name, "tools/list").status_code, 403)
                        self.assertEqual(self.post(client, name, "tools/call", SEARCH).status_code, 403)
                        if state != "unknown":
                            late.append({"tool": "search_text", "reason": state, "when": self.now.isoformat()})
                        self.assertEqual(self.ledger.late_calls(), late)

    def test_hard_budget(self):
        """DELIBERATE PIN. An omitted or false soft_stop preserves both hard limits."""
        for label, options in (("off", {"soft_stop": False}), ("default", {})):
            control = "control-" + label
            self.question(control)
            with self.client(**options) as client:
                size = len(self.call(client, control))
                for kind, calls, chars in (("slots", 1, 24000), ("chars", 8, size)):
                    name = f"{kind}-{label}"
                    with self.subTest(question=name):
                        self.question(name, calls=calls, chars=chars)
                        self.listing(client, name)
                        self.assertTrue(json.loads(self.call(client, name))["items"])
                        self.assertFalse(self.ledger.spent(name))
                        self.assertEqual(self.ledger.key_state("key-" + name, self.now), "spent")
                        self.assertEqual(self.post(client, name, "tools/list").status_code, 403)
                        self.assertEqual(self.call(client, name, error=True), BUDGET)
                        self.assertTrue(self.ledger.spent(name))
                        self.assertEqual([row["disposition"] for row in self.ledger.entries(name)], ["served"])


class QuotaDispatchTests(ServerCase):
    def check_dispatch(self, client, questions):
        signature = inspect.signature(tools.call)
        empty = {"items": [], "left_out": None}
        with patch.object(tools, "call", autospec=True, return_value=empty) as call:
            for params in (SEARCH, FACTS):
                for name, expected in questions:
                    with self.subTest(question=name, tool=params["name"]):
                        call.reset_mock()
                        self.call(client, name, params)
                        call.assert_called_once()
                        bound = signature.bind(*call.call_args.args, **call.call_args.kwargs)
                        bound.apply_defaults()
                        self.assertEqual(bound.arguments["tool"], params["name"])
                        self.assertIs(bound.arguments["quota"], expected)

    def test_interleaved_question_quotas(self):
        self.question("loop", quota=True)
        self.question("workflow", quota=False)
        with self.client(quota=True) as client:
            self.check_dispatch(client, [("loop", True), ("workflow", False), ("loop", True)])

    def test_disabled_app_quota(self):
        self.question("loop", quota=True)
        self.question("workflow", quota=False)
        with self.client(quota=False) as client:
            self.check_dispatch(client, [("loop", False), ("workflow", False)])

    def test_default_app_quota(self):
        """DELIBERATE PIN. Even a default (opted-in) question needs an enabled app."""
        self.question("loop")
        with self.client() as client:
            self.check_dispatch(client, [("loop", False)])

    def test_one_company_search_returns_twenty_or_eight(self):
        self.question("loop", quota=True, per_call=32000)
        self.question("workflow", quota=False, per_call=32000)
        search = {"name": "search_text", "arguments": {**SEARCH["arguments"], "k": 20, "chars": 1200}}
        with self.client(companies=companies.load(self.store), soft_stop=True, quota=True) as client:
            for name, count in (("loop", 8), ("workflow", 20), ("loop", 8)):
                with self.subTest(question=name):
                    items = json.loads(self.call(client, name, search))["items"]
                    self.assertEqual(len(items), count)
                    self.assertEqual(len({item["handle"] for item in items}), count)
