"""S8 MCP contracts on the JSON-RPC wire and in the question's SQLite ledger."""
import hashlib
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.testclient import TestClient

from filingqa import canonical, server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import build_store, filing


NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SCOPE = tools.Scope(("GOOGL",), ("10-K",))
SEARCH = {"tickers": ["GOOGL"], "query": "tariff"}
FACTS = {"tickers": ["GOOGL"], "metric": "revenue", "span": "year"}
EMPTY = {"items": [], "left_out": None}
BUDGET = '{"v":1,"error":{"code":"budget_spent"}}'
STOP = "No more searches: answer now from what you have."


def passage(block):
    return {
        "kind": "evidence", "handle": f"S-0000000001-25-000001/{block}@0-6",
        "text": "tariff", "ticker": "GOOGL", "accession": "0000000001-25-000001",
        "filed": "2025-02-10", "form": "10-K", "passage_id": f"P-{block:016x}",
    }


def input_schemas(names):
    ticker_item = {"type": "string"}
    if names:
        ticker_item.update(minLength=1, maxLength=100)
    tickers = {"type": "array", "items": ticker_item, "minItems": 1, "maxItems": 20}
    facts = {
        "tickers": tickers, "metric": {"type": "string"},
        "span": {"type": "string", "enum": ["year", "quarter"]},
        "period_end": {"type": ["string", "null"], "format": "date",
                       "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "default": None},
    }
    search = {
        "query": {"type": "string", "minLength": 1, "maxLength": 200}, "tickers": tickers,
        "k": {"type": "integer", "minimum": 1, "maximum": 20 if names else 10, "default": 5},
    }

    def schema(properties, required):
        return {"type": "object", "properties": properties, "required": required,
                "additionalProperties": False}

    result = {"get_facts": schema(facts, ["tickers", "metric", "span"]),
              "search_text": schema(search, ["query"] if names else ["query", "tickers"])}
    if names:
        search["chars"] = {"type": "integer", "minimum": 300, "maximum": 1200, "default": 300}
        handles = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6}
        result["select_evidence"] = schema({"handles": handles}, ["handles"])
    return result


class ServerCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = build_store(self.root / "store.sqlite", [
            filing("0000000001-25-000001", "GOOGL", "10-K", "2025-02-10",
                   [f"tariff {i} " + "equipment " * 130 for i in range(20)]),
        ])
        self.ledger = Ledger(self.root / "ledger.sqlite")

    def question(self, q="main", calls=12, chars=48000, scope=SCOPE, **options):
        self.ledger.open_question(q, "key-" + q, scope, calls, chars, 60, NOW, **options)

    def table(self):
        from filingqa import companies
        aliases = self.root / "aliases.json"
        aliases.write_text(json.dumps({"v": 1, "names": {"google": "GOOGL"}, "common_words": [],
                                       "ticker_words": [], "sectors": {}}), encoding="utf-8")
        return companies.load(store_path=self.store, aliases_path=aliases)

    def client(self, **options):
        return TestClient(server_mcp.build_app(self.store, self.ledger, "token",
                                               clock=lambda: NOW, **options))

    def rpc(self, client, q, method, params):
        response = client.post("/mcp", headers={
            "Authorization": "Bearer token", "X-Request-Key": "key-" + q,
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        self.assertEqual(response.status_code, 200, response.text)
        reply = response.json()
        self.assertIn("result", reply, reply)
        return reply["result"]

    def call(self, client, tool="search_text", arguments=SEARCH, *, q="main", error=False):
        result = self.rpc(client, q, "tools/call", {"name": tool, "arguments": arguments})
        self.assertIs(result["isError"], error, result)
        content, = result["content"]
        self.assertEqual(content["type"], "text")
        return content["text"]

    def recorded(self, q, sequence, tool, arguments, disposition, text, handles):
        row = self.ledger.entries(q)[sequence - 1]
        payload = json.loads(text)
        self.assertEqual(
            (row["sequence"], row["call_id"], row["tool"], row["arguments"], row["disposition"],
             row["payload"], row["payload_sha256"], row["handles"]),
            (sequence, payload["call_id"], tool, arguments, disposition,
             text, hashlib.sha256(text.encode()).hexdigest(), handles),
        )
        return payload

    def assert_stop(self, text, tool):
        payload = json.loads(text)
        self.assertEqual(payload, {"v": 1, "call_id": payload["call_id"], "tool": tool,
                                   "items": [], "left_out": None, "note": [STOP]})


class ListingTests(ServerCase):
    def check_listing(self, names, **options):
        self.question()
        with self.client(**options) as client:
            listed = self.rpc(client, "main", "tools/list", {})["tools"]
        if names:
            with self.client() as client:
                legacy = {tool["name"]: tool["description"]
                          for tool in self.rpc(client, "main", "tools/list", {})["tools"]}
        expected = input_schemas(names)
        self.assertCountEqual([tool["name"] for tool in listed], expected.keys())
        for tool in listed:
            with self.subTest(tool=tool["name"]):
                actual = tool["inputSchema"]
                if names and tool["name"] in ("search_text", "get_facts"):
                    description = " ".join(tool["description"].casefold().replace("`", "").split())
                    self.assertNotEqual(tool["description"], legacy[tool["name"]])
                    self.assertRegex(description, r"\b(tickers?|symbols?)\b")
                    self.assertRegex(description, r"\b(company names?|"
                                                 r"(?:tickers?|symbols?)\s*(?:/|or|and)\s*names?)\b")
                    if tool["name"] == "search_text":
                        tickers = r"(?:tickers?|symbols?|them|they)"
                        absent = r"(?:omit(?:s|ted|ting)?|without|no|optional|unspecified|left out|not (?:given|provided|specified))"
                        self.assertRegex(description, rf"\b(?:{absent} (?:the )?{tickers}|"
                                                     rf"{tickers} (?:(?:is|are|were) )?{absent}|"
                                                     rf"leav(?:e|ing) (?:out (?:the )?{tickers}|(?:the )?{tickers} out)|"
                                                     r"(?:if|when) (?:omitted|left out|unspecified)|by default)\b")
                        self.assertRegex(description, r"\b(all (?:the )?companies|every company|"
                                                     r"(?:whole|entire) corpus|corpus-wide)\b")
                if names:
                    # L1 specifies the constraints, without prescribing annotation wording
                    # or the order of a JSON Schema's required properties.
                    def constraints(value):
                        if isinstance(value, dict):
                            return {k: constraints(v) for k, v in value.items()
                                    if k not in ("title", "description")}
                        return value
                    actual = constraints(actual)
                    actual["required"] = sorted(actual["required"])
                    expected[tool["name"]]["required"].sort()
                self.assertEqual(actual, expected[tool["name"]])
        self.assertEqual(self.ledger.entries("main"), [])

    def test_no_table_preserves_both_published_schemas(self):
        """DELIBERATE PIN. Both legacy schemas are unchanged with the default app."""
        self.check_listing(False)

    def test_table_lists_named_schemas_and_selection(self):
        self.check_listing(True, companies=self.table())

    def test_no_table_rejects_extended_search_arguments(self):
        """DELIBERATE PIN. The legacy server rejects chars and k above ten."""
        self.question()
        with self.client() as client:
            for sequence, (extra, message) in enumerate([
                ({"chars": 300}, "Missing or unexpected arguments for search_text"),
                ({"k": 11}, "k must be an integer from 1 to 10"),
            ], 1):
                with self.subTest(extra=extra):
                    arguments = {**SEARCH, **extra}
                    text = self.call(client, arguments=arguments, error=True)
                    data = self.recorded("main", sequence, "search_text", arguments, "error", text, [])
                    self.assertEqual(data["error"], {"code": "bad_arguments", "message": message})

    def test_dispatch_forwards_table_and_quota_to_both_tools(self):
        self.question()
        table = self.table()
        observed = []

        def dispatch(db, scope, tool, arguments, call_id, *, companies=None, quota=False, **kw):
            observed.append((tool, companies, quota))
            return EMPTY

        with patch.object(tools, "call", side_effect=dispatch):
            for quota in (True, False):
                with self.client(companies=table, quota=quota) as client:
                    self.call(client)
                    self.call(client, "get_facts", FACTS)
            with self.client(quota=True) as client:
                self.call(client)
                self.call(client, "get_facts", FACTS)
        self.assertEqual(observed, [(name, companies, quota)
                                    for companies, quota in ((table, True), (table, False), (None, True))
                                    for name in ("search_text", "get_facts")])

    def test_query_only_search_reaches_dispatch_with_empty_ticker_scope(self):
        scope = tools.Scope((), ("10-K",))
        self.question(scope=scope)
        table = self.table()
        observed = []

        def dispatch(db, scope, tool, arguments, call_id, *, companies=None, **kwargs):
            observed.append((scope, tool, arguments, companies))
            return {"items": [passage(1)], "left_out": None}

        arguments = {"query": "tariff"}
        with self.client(companies=table) as client, patch.object(tools, "call", side_effect=dispatch):
            text = self.call(client, arguments=arguments)
        self.assertEqual(observed, [(scope, "search_text", arguments, table)])
        self.assertEqual(json.loads(text)["items"], [passage(1)])


class SelectionTests(ServerCase):
    def test_selection_without_table_is_unknown(self):
        """DELIBERATE PIN. A direct call cannot use selection in the legacy profile."""
        self.question()
        with self.client() as client:
            text = self.call(client, "select_evidence", {"handles": [passage(1)["handle"]]}, error=True)
        self.assertEqual(json.loads(text)["error"]["code"], "unknown_tool")

    def test_handles_schema_is_enforced_and_six_handles_are_servable(self):
        self.question()
        with self.client(companies=self.table()) as client:
            items = [passage(i) for i in range(6)]
            with patch.object(tools, "call", return_value={"items": items, "left_out": None}):
                self.call(client, arguments=dict(SEARCH, k=6))
            handles = [item["handle"] for item in items]
            text = self.call(client, "select_evidence", {"handles": handles})
            self.assertEqual(json.loads(text)["items"], items)
            for bad in ({}, {"handles": []}, {"handles": handles + [handles[0]]},
                        {"handles": [7]}, {"handles": handles[0]}, {"handles": handles, "extra": 1}):
                with self.subTest(bad=bad):
                    text = self.call(client, "select_evidence", bad, error=True)
                    self.assertEqual(json.loads(text)["error"]["code"], "bad_arguments")

    def test_selection_needs_a_remaining_call_slot(self):
        self.question(calls=1)
        with self.client(companies=self.table()) as client:
            item = passage(1)
            with patch.object(tools, "call", return_value={"items": [item], "left_out": None}):
                self.call(client)
            text = self.call(client, "select_evidence", {"handles": [item["handle"]]}, error=True)
        self.assertEqual(text, BUDGET)
        self.assertEqual([row["tool"] for row in self.ledger.entries("main")], ["search_text"])
        self.assertTrue(self.ledger.spent("main"))

    def test_selection_over_remaining_characters_is_refused_as_a_whole(self):
        self.question(calls=2, chars=2100)
        items = [passage(i) for i in range(6)]
        handles = [item["handle"] for item in items]
        with self.client(companies=self.table()) as client:
            with patch.object(tools, "call", return_value={"items": items, "left_out": None}):
                search = self.call(client, arguments=dict(SEARCH, k=6))
            balance = self.ledger.remaining("main")
            self.assertEqual(balance, {"calls": 1, "chars": 2100 - len(search), "bad_arguments": 0})
            envelope = {**json.loads(search), "tool": "select_evidence"}
            self.assertLess(len(canonical({**envelope, "items": items[:1]}).decode()), balance["chars"])
            self.assertGreater(len(canonical(envelope).decode()), balance["chars"])
            arguments = {"handles": handles}
            text = self.call(client, "select_evidence", arguments, error=True)
        self.assertEqual(text, BUDGET)
        self.assertLessEqual(len(text), balance["chars"])
        search_row, refusal = self.ledger.entries("main")
        self.assertEqual(search_row["handles"], handles)
        self.assertEqual((refusal["sequence"], refusal["tool"], refusal["arguments"], refusal["disposition"],
                          refusal["payload"], refusal["handles"]),
                         (2, "select_evidence", arguments, "refused", text, []))
        self.assertTrue(self.ledger.spent("main"))
        self.assertEqual(self.ledger.remaining("main")["chars"], balance["chars"])

    def test_exhausted_selection_soft_stops_and_records_no_evidence(self):
        self.question(calls=1)
        with self.client(companies=self.table(), soft_stop=True) as client:
            search = self.call(client)
            arguments = {"handles": [json.loads(search)["items"][0]["handle"]]}
            balance = self.ledger.remaining("main")
            text = self.call(client, "select_evidence", arguments)
        self.assert_stop(text, "select_evidence")
        self.recorded("main", 2, "select_evidence", arguments, "stopped", text, [])
        self.assertEqual(self.ledger.remaining("main")["chars"], balance["chars"])
        self.assertFalse(self.ledger.spent("main"))

    def test_first_served_copies_in_requested_order_are_recorded_and_charged(self):
        self.question(chars=5500)
        first, second, omitted = map(passage, (1, 2, 3))
        first.update(repeats={"filings": 2, "first_filed": "2024-02-10",
                              "last_filed": "2025-02-10", "same_as_previous": True},
                     similar={"filings": 1, "first_filed": "2023-02-10", "last_filed": "2023-02-10"})
        later = dict(first, repeats={**first["repeats"], "filings": 3, "first_filed": "2023-02-10"},
                     similar={"filings": 2, "first_filed": "2021-02-10", "last_filed": "2022-02-10"})
        with self.client(companies=self.table()) as client:
            with patch.object(tools, "call", side_effect=[
                {"items": [first, omitted], "left_out": None},
                {"items": [later, second], "left_out": None},
            ]):
                one = self.call(client)
                two = self.call(client)
            a = json.loads(one)["items"][0]
            changed, b = json.loads(two)["items"]
            self.assertEqual(a, first)
            self.assertNotEqual(a, changed)
            arguments = {"handles": [b["handle"], a["handle"]]}
            text = self.call(client, "select_evidence", arguments)
        selected = self.recorded("main", 3, "select_evidence", arguments, "served",
                                 text, arguments["handles"])
        self.assertEqual(selected, {"v": 1, "call_id": selected["call_id"], "tool": "select_evidence",
                                    "items": [b, a], "left_out": None})
        self.assertEqual(text.encode(), canonical(selected))
        _, allowance = self.ledger.admit("key-main", "search_text", SEARCH, NOW)
        self.assertEqual(allowance, 5500 - sum(map(len, (one, two, text))))

    def test_other_question_fact_and_invented_handles_each_reject_whole_selection(self):
        self.question(chars=5500)
        self.question("other")
        own, foreign = passage(1), passage(2)
        fact = {"kind": "evidence", "handle": "F-0123456789abcdef", "value": "120"}
        invented = "S-" + "𐐀" * 58 + "past-the-cut"
        with self.client(companies=self.table()) as client:
            with patch.object(tools, "call", side_effect=[
                {"items": [own], "left_out": None}, {"items": [foreign], "left_out": None},
                {"items": [fact], "left_out": None},
            ]):
                charged = len(self.call(client))
                self.call(client, q="other")
                charged += len(self.call(client, "get_facts", FACTS))
            longer_span = own["handle"].replace("@0-6", "@0-7")
            for sequence, handle in enumerate([foreign["handle"], fact["handle"], invented, longer_span], 3):
                with self.subTest(handle=handle):
                    arguments = {"handles": [own["handle"], handle]}
                    text = self.call(client, "select_evidence", arguments, error=True)
                    data = self.recorded("main", sequence, "select_evidence", arguments, "error", text, [])
                    self.assertEqual(data, {"v": 1, "call_id": data["call_id"], "error": {
                        "code": "unknown_handle",
                        "message": f"Handle {handle[:60]} was not served to this question.",
                    }})
                    charged += len(text)
        _, allowance = self.ledger.admit("key-main", "search_text", SEARCH, NOW)
        self.assertEqual(allowance, 5500 - charged)

    def test_workflow_per_call_serves_twenty_full_snippets(self):
        self.question(per_call=32000)
        arguments = dict(SEARCH, k=20, chars=1200)
        with self.client(companies=self.table()) as client:
            text = self.call(client, arguments=arguments)
        items = json.loads(text)["items"]
        self.assertEqual([len(item["text"]) for item in items], [1200] * 20)
        self.assertEqual(len({item["handle"] for item in items}), 20)
        self.assertLessEqual(len(text), 32000)
        self.assertIsNone(json.loads(text)["left_out"])
        self.recorded("main", 1, "search_text", arguments, "served", text, [i["handle"] for i in items])


class ErrorPayloadTests(ServerCase):
    def test_error_without_details_keeps_its_bytes(self):
        """DELIBERATE PIN. No-details errors retain their canonical UTF-8 payload."""
        self.question()
        message = "Unknown metric déficit"
        with self.client() as client, patch.object(tools, "call", side_effect=tools.ToolError(
                "unknown_metric", message)):
            text = self.call(client, "get_facts", FACTS, error=True)
        data = self.recorded("main", 1, "get_facts", FACTS, "error", text, [])
        self.assertEqual(text.encode(), canonical({"v": 1, "call_id": data["call_id"],
                                                  "error": {"code": "unknown_metric", "message": message}}))

    def test_details_follow_code_and_message_inside_recorded_error(self):
        self.question()
        names = list(json.loads((Path(tools.__file__).parent / "resources" / "metrics.json").read_text()))
        arguments = dict(FACTS, metric="data_center_revenue")
        message = "Unknown metric data_center_revenue"
        details = {"available": names, "context": ["é"]}
        # Inject the TL14 error at the server boundary to test arbitrary details keys.
        cases = [
            ("unknown_metric", message, details),
            ("unknown_ticker", "No filing for ticker ZZZ", {"attempted": ["ZZZ"]}),
        ]
        with self.client() as client:
            for sequence, (code, message, details) in enumerate(cases, 1):
                with self.subTest(code=code):
                    error = tools.ToolError(code, message, details=details)
                    with patch.object(tools, "call", side_effect=error):
                        text = self.call(client, "get_facts", arguments, error=True)
                    data = self.recorded("main", sequence, "get_facts", arguments, "error", text, [])
                    self.assertEqual(data, {"v": 1, "call_id": data["call_id"], "error": {
                        "code": code, "message": message, **details,
                    }})
                    self.assertEqual(list(data["error"])[:2], ["code", "message"])

    def test_details_count_toward_600_code_points_inclusive(self):
        for size in (600, 601):
            q = str(size)
            self.question(q)
            error = tools.ToolError("unknown_metric", "Unknown metric x", details={"available": [""]})

            def fail(db, scope, tool, arguments, call_id, **kwargs):
                base = {"v": 1, "call_id": call_id, "error": {
                    "code": error.code, "message": error.message, **error.details,
                }}
                error.details["available"] = ["𐐀" * (size - len(canonical(base).decode()))]
                raise error

            with self.subTest(size=size), self.client() as client, patch.object(tools, "call", side_effect=fail):
                text = self.call(client, "get_facts", FACTS, q=q, error=True)
                row, = self.ledger.entries(q)
                self.assertEqual(row["payload"], text)
                if size == 600:
                    self.assertEqual(len(text), 600)
                    self.assertEqual(row["disposition"], "error")
                    self.assertFalse(self.ledger.spent(q))
                else:
                    self.assertEqual(text, BUDGET)
                    self.assertEqual(row["disposition"], "refused")
                    self.assertTrue(self.ledger.spent(q))


class SoftStopTests(ServerCase):
    def test_notes_only_at_two_one_and_zero_slots(self):
        self.question(calls=4)
        with self.client(soft_stop=True) as client:
            for sequence, note in enumerate([None, "2 tool calls left for this question.",
                                             "1 tool call left for this question.",
                                             "That was the last tool call: answer now from what you have."], 1):
                with self.subTest(sequence=sequence):
                    text = self.call(client)
                    data = json.loads(text)
                    self.assertTrue(data["items"])
                    if note is None:
                        self.assertNotIn("note", data)
                    else:
                        self.assertEqual(data["note"], [note])
                    self.recorded("main", sequence, "search_text", SEARCH, "served", text,
                                  [i["handle"] for i in data["items"]])

    def test_warning_keeps_existing_notes_and_counts_an_error_slot(self):
        self.question(calls=3)
        alias = "Google was read as GOOGL (Alphabet Inc.)."
        facts_by_name = dict(FACTS, tickers=["Google"])
        error = tools.ToolError("unknown_metric", "Unknown metric x")
        bad_metric = dict(FACTS, metric="x")
        with self.client(companies=self.table(), soft_stop=True) as client:
            with patch.object(tools, "call", side_effect=[error, {**EMPTY, "note": [alias]}]):
                failure = self.call(client, "get_facts", bad_metric, error=True)
                text = self.call(client, "get_facts", facts_by_name)
        data = self.recorded("main", 1, "get_facts", bad_metric, "error", failure, [])
        self.assertEqual(data, {"v": 1, "call_id": data["call_id"],
                                "error": {"code": "unknown_metric", "message": "Unknown metric x"}})
        data = self.recorded("main", 2, "get_facts", facts_by_name, "served", text, [])
        self.assertCountEqual(data["note"], [alias, "1 tool call left for this question."])

    def test_warning_and_retained_search_items_fit_the_same_allowance(self):
        arguments = dict(SEARCH, k=2)
        self.question("control")
        with self.client(soft_stop=True) as client:
            control = self.call(client, arguments=arguments, q="control")
            original = json.loads(control)
            self.assertEqual(len(original["items"]), 2)
            self.assertNotIn("note", original)
            note = ["2 tool calls left for this question."]
            budget = len(control)
            self.assertGreater(len(canonical({**original, "note": note}).decode()), budget)
            self.question(calls=3, chars=budget)
            text = self.call(client, arguments=arguments)
        data = json.loads(text)
        self.assertEqual(data["note"], note)
        self.assertEqual(data["items"], original["items"][:1])
        self.assertEqual(data["left_out"]["items"], 1)
        self.assertLessEqual(len(text), budget)
        self.recorded("main", 1, "search_text", arguments, "served", text, [data["items"][0]["handle"]])
        self.assertEqual(self.ledger.remaining("main")["chars"], budget - len(text))

    def test_four_free_stops_then_only_after_stop_log(self):
        self.question(calls=1)
        with self.client(soft_stop=True) as client:
            self.call(client)
            balance = self.ledger.remaining("main")
            for i in range(4):
                text = self.call(client, "get_facts", FACTS)
                self.assert_stop(text, "get_facts")
                self.recorded("main", i + 2, "get_facts", FACTS, "stopped", text, [])
                self.assertEqual(self.ledger.remaining("main")["chars"], balance["chars"])
            before = self.ledger.entries("main")
            self.assertEqual(len(before), 5)
            self.assertEqual(self.ledger.late_calls(), [])
            for tool, arguments in (("search_text", SEARCH), ("get_facts", FACTS)):
                self.assert_stop(self.call(client, tool, arguments), tool)
        self.assertEqual(self.ledger.entries("main"), before)
        self.assertEqual(self.ledger.late_calls(), [
            {"tool": "search_text", "reason": "after_stop", "when": NOW.isoformat()},
            {"tool": "get_facts", "reason": "after_stop", "when": NOW.isoformat()},
        ])
        self.assertFalse(self.ledger.spent("main"))

    def test_no_characters_too_small_and_oversized_errors_are_free_stops(self):
        for q, chars, failure in [
            ("empty", 0, None),
            ("too-small", 1, None),  # the real tool cannot fit even its empty envelope
            ("over-allowance", 55, tools.ToolError("bad_arguments", "not enough space")),
            ("over-600", 6000, tools.ToolError("bad_arguments", "\x01" * 150)),
        ]:
            self.question(q, chars=chars)
            with self.subTest(q=q), self.client(soft_stop=True) as client:
                if failure is None:
                    text = self.call(client, q=q)
                else:
                    with patch.object(tools, "call", side_effect=failure):
                        text = self.call(client, q=q)
                self.assert_stop(text, "search_text")
                self.recorded(q, 1, "search_text", SEARCH, "stopped", text, [])
                self.assertEqual(self.ledger.remaining(q)["chars"], chars)
                self.assertFalse(self.ledger.spent(q))

    def test_two_bad_arguments_stop_later_calls_only_for_that_question(self):
        self.question()
        self.question("other")
        with self.client(soft_stop=True) as client:
            first = self.call(client, arguments={}, error=True)
            self.assertEqual(json.loads(first)["error"]["code"], "bad_arguments")
            other_error = self.call(client, "get_facts", dict(FACTS, tickers=["ZZZ"]), error=True)
            self.assertEqual(json.loads(other_error)["error"]["code"], "unknown_ticker")
            self.assertTrue(json.loads(self.call(client))["items"])
            second = self.call(client, "get_facts", {}, error=True)
            self.assertEqual(json.loads(second)["error"]["code"], "bad_arguments")
            for i in range(4):
                text = self.call(client)
                self.assert_stop(text, "search_text")
                self.recorded("main", 5 + i, "search_text", SEARCH, "stopped", text, [])
            self.assert_stop(self.call(client), "search_text")
            self.assertEqual(len(self.ledger.entries("main")), 8)
            self.assertEqual([row["reason"] for row in self.ledger.late_calls()], ["after_stop"])
            self.assertTrue(json.loads(self.call(client, q="other"))["items"])
        self.assertFalse(self.ledger.spent("main"))

    def test_soft_stop_false_keeps_hard_budget_replies(self):
        self.question("slots", calls=1)
        self.question("small", chars=1)
        self.question("oversized")
        with self.client(soft_stop=False) as client:
            self.assertNotIn("note", json.loads(self.call(client, q="slots")))
            self.assertEqual(self.call(client, q="slots", error=True), BUDGET)
            self.assertEqual(self.call(client, q="small", error=True), BUDGET)
            with patch.object(tools, "call", side_effect=tools.ToolError("bad_arguments", "\x01" * 150)):
                self.assertEqual(self.call(client, q="oversized", error=True), BUDGET)
        for q, disposition in (("slots", "served"), ("small", "refused"), ("oversized", "refused")):
            self.assertTrue(self.ledger.spent(q))
            row, = self.ledger.entries(q)
            self.assertEqual(row["disposition"], disposition)
        self.assertEqual(self.ledger.late_calls(), [])

    def test_soft_stop_counts_only_bad_arguments(self):
        self.question()
        self.question("unknowns")
        with self.client(soft_stop=True) as client:
            for _ in range(2):
                error = self.call(client, arguments={}, error=True)
                self.assertEqual(json.loads(error)["error"]["code"], "bad_arguments")
            text = self.call(client)
            self.assert_stop(text, "search_text")
            self.recorded("main", 3, "search_text", SEARCH, "stopped", text, [])
            for _ in range(3):
                text = self.call(client, "get_facts", dict(FACTS, tickers=["ZZZ"]), q="unknowns", error=True)
                self.assertEqual(json.loads(text)["error"]["code"], "unknown_ticker")
            self.assertTrue(json.loads(self.call(client, q="unknowns"))["items"])

    def test_soft_stop_false_serves_after_two_bad_arguments_without_warnings(self):
        self.question(calls=5)
        with self.client(soft_stop=False) as client:
            for _ in range(2):
                error = json.loads(self.call(client, arguments={}, error=True))
                self.assertEqual(error["error"]["code"], "bad_arguments")
                self.assertNotIn("note", error)
            for sequence in (3, 4, 5):
                text = self.call(client)
                data = json.loads(text)
                self.assertTrue(data["items"])
                self.assertNotIn("note", data)
                self.recorded("main", sequence, "search_text", SEARCH, "served", text,
                              [item["handle"] for item in data["items"]])
