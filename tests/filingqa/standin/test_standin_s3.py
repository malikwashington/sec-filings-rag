"""S3 additions for the stand-in: atom SI3, the public `run_calls(tool, calls)` (plan-s3.md
group 1; design-v1-s3.md A10 (c) step 2).

`run_calls` is a public, synchronous function. It lists the tools and makes the given calls
over MCP with the address and headers of the `mcp` tool entry it is given, and returns the
`mcp_list_tools` item and the `mcp_call` items as `ScriptedProvider` builds them today.
`ScriptedProvider` uses it and its output does not change.

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until SI3 is built.
"""
import copy
import inspect
import io
import json
import logging
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import canonical, search, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing, serve_asgi  # noqa: E402

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
TOKEN = "standin-s3-bearer-token"
KEY = "standin-s3-request-key"
LABEL = "filings-under-test"
FACTS = {"tool": "get_facts", "arguments": {
    "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
}}
SEARCH = {"tool": "search_text", "arguments": {"query": "operating", "tickers": ["NVDA"], "k": 1}}
NO_MATCH = {"tool": "search_text", "arguments": {"query": "zzqqxxjj", "tickers": ["NVDA"], "k": 3}}
OTHER_KEY = "standin-s3-request-key-of-another-question"
UNKNOWN_METRIC = {"tool": "get_facts", "arguments": {
    "tickers": ["NVDA"], "metric": "no_such_metric_ever", "span": "year",
}}
LIST_KEYS = {"type", "id", "server_label", "tools", "error"}
CALL_KEYS = {"type", "id", "server_label", "status", "name", "arguments", "output", "error"}


class MethodLog:
    """Wraps the tool server. `methods` holds the JSON-RPC method of every request received;
    `events` holds ("in", method) when a request arrives and ("out", method) when its response
    has been sent, in the order these happen."""

    def __init__(self, app):
        self.app = app
        self.methods = []
        self.events = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        mine = []

        async def noted():
            message = await receive()
            if message["type"] == "http.request" and message.get("body"):
                try:
                    body = json.loads(message["body"])
                except ValueError:
                    body = None
                for item in body if isinstance(body, list) else [body]:
                    if isinstance(item, dict) and isinstance(item.get("method"), str):
                        mine.append(item["method"])
                        self.methods.append(item["method"])
                        self.events.append(("in", item["method"]))
            return message

        async def sent(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                for method in mine:
                    self.events.append(("out", method))

        await self.app(scope, noted, sent)


class ToolServerCase(unittest.TestCase):
    """One small store, one ledger with an open question, and the real tool server on a
    loopback port."""

    max_calls = 8

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
        corpus = make_corpus(cls.root, [make_filing(ACC1, extraction=extraction, page=page)])
        cls.store_path = cls.root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls.store_path, [ACC1])
        with sqlite3.connect(cls.store_path) as db:
            search.build_passages(db)
        db.close()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = Ledger(Path(folder.name) / "ledger.sqlite")
        self.ledger.open_question("q-standin-s3", KEY, Scope(("NVDA",), ("10-K",)),
                                  self.max_calls, 24000, 60, NOW)
        self.log = MethodLog(server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: NOW))
        server = serve_asgi(self.log)
        self.mcp_url = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)

    def tool_entry(self):
        return {
            "type": "mcp", "server_label": LABEL, "server_url": self.mcp_url,
            "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY},
            "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
        }

    def entries(self):
        return self.ledger.entries("q-standin-s3")


class SignatureTests(unittest.TestCase):
    def test_run_calls_is_a_plain_function_of_tool_and_calls(self):
        self.assertEqual(list(inspect.signature(standin.run_calls).parameters), ["tool", "calls"])
        self.assertFalse(inspect.iscoroutinefunction(standin.run_calls))
        self.assertFalse(inspect.isasyncgenfunction(standin.run_calls))


class RunCallsTests(ToolServerCase):
    def test_it_returns_the_list_item_and_then_one_call_item_per_call_in_order(self):
        output = standin.run_calls(self.tool_entry(), [FACTS, SEARCH])
        self.assertIsInstance(output, list)
        self.assertEqual([item["type"] for item in output], ["mcp_list_tools", "mcp_call", "mcp_call"])
        self.assertEqual([item["name"] for item in output[1:]], ["get_facts", "search_text"])
        entries = self.entries()
        self.assertEqual([(entry["sequence"], entry["tool"], entry["disposition"]) for entry in entries],
                         [(1, "get_facts", "served"), (2, "search_text", "served")])
        self.assertEqual([entry["arguments"] for entry in entries],
                         [FACTS["arguments"], SEARCH["arguments"]])

    def test_the_list_item_is_as_the_stand_in_builds_it(self):
        listing = standin.run_calls(self.tool_entry(), [])[0]
        self.assertEqual(set(listing), LIST_KEYS)
        self.assertEqual(listing["type"], "mcp_list_tools")
        self.assertIsInstance(listing["id"], str)
        self.assertNotEqual(listing["id"], "")
        self.assertEqual(listing["server_label"], LABEL)
        self.assertIsNone(listing["error"])
        self.assertEqual([tool["name"] for tool in listing["tools"]], ["get_facts", "search_text"])
        expected = {"get_facts": ({"tickers", "metric", "span", "period_end"}, ["tickers", "metric", "span"]),
                    "search_text": ({"query", "tickers", "k"}, ["query", "tickers"])}
        for tool in listing["tools"]:
            with self.subTest(tool=tool["name"]):
                # The keys the stand-in gives a listed tool today (pinned below for today's code).
                self.assertEqual(set(tool), {"name", "description", "input_schema"})
                self.assertIsInstance(tool["description"], str)
                self.assertNotEqual(tool["description"], "")
                # The schema is the one the server published, not a made-up one.
                properties, required = expected[tool["name"]]
                self.assertEqual(tool["input_schema"]["type"], "object")
                self.assertEqual(set(tool["input_schema"]["properties"]), properties)
                self.assertEqual(tool["input_schema"]["required"], required)
                self.assertIs(tool["input_schema"]["additionalProperties"], False)
        self.assertNotEqual(listing["tools"][0]["description"], listing["tools"][1]["description"])

    def test_a_completed_call_item_carries_the_payload_exactly_as_the_ledger_holds_it(self):
        output = standin.run_calls(self.tool_entry(), [FACTS, SEARCH])
        for item, scripted, entry in zip(output[1:], (FACTS, SEARCH), self.entries(), strict=True):
            with self.subTest(tool=scripted["tool"]):
                self.assertEqual(set(item), CALL_KEYS)
                self.assertEqual(item["type"], "mcp_call")
                self.assertIsInstance(item["id"], str)
                self.assertNotEqual(item["id"], "")
                self.assertEqual(item["server_label"], LABEL)
                self.assertEqual(item["status"], "completed")
                self.assertEqual(item["name"], scripted["tool"])
                self.assertEqual(item["arguments"], canonical(scripted["arguments"]).decode("utf-8"))
                self.assertIsNone(item["error"])
                self.assertEqual(item["output"], entry["payload"])
                payload = json.loads(item["output"])
                self.assertEqual((payload["v"], payload["call_id"], payload["tool"]),
                                 (1, entry["call_id"], scripted["tool"]))
                self.assertEqual(payload["items"][0]["kind"], "evidence")
        self.assertEqual(len({item["id"] for item in output}), 3)

    def test_a_call_the_tool_answers_with_an_error_is_a_failed_item(self):
        output = standin.run_calls(self.tool_entry(), [UNKNOWN_METRIC, FACTS])
        failed, completed = output[1:]
        self.assertEqual(set(failed), CALL_KEYS)
        self.assertEqual((failed["type"], failed["status"], failed["name"]),
                         ("mcp_call", "failed", "get_facts"))
        self.assertIsNone(failed["output"])
        self.assertEqual(failed["arguments"], canonical(UNKNOWN_METRIC["arguments"]).decode("utf-8"))
        entries = self.entries()
        self.assertEqual([entry["disposition"] for entry in entries], ["error", "served"])
        self.assertEqual(failed["error"], json.loads(entries[0]["payload"])["error"])
        self.assertEqual(failed["error"]["code"], "unknown_metric")
        # The call after a failed one is still made.
        self.assertEqual((completed["status"], completed["output"]), ("completed", entries[1]["payload"]))

    def test_with_no_calls_the_tools_are_still_listed_and_nothing_is_called(self):
        output = standin.run_calls(self.tool_entry(), [])
        self.assertEqual([item["type"] for item in output], ["mcp_list_tools"])
        self.assertEqual(self.log.methods.count("tools/list"), 1)
        self.assertEqual(self.log.methods.count("tools/call"), 0)
        self.assertEqual(self.entries(), [])

    def test_the_tools_are_listed_once_and_before_the_first_call(self):
        standin.run_calls(self.tool_entry(), [FACTS, SEARCH, FACTS])
        methods = self.log.methods
        self.assertEqual(methods.count("tools/list"), 1)
        self.assertEqual(methods.count("tools/call"), 3)
        self.assertLess(methods.index("tools/list"), methods.index("tools/call"))

    def test_each_call_is_answered_before_the_next_is_sent(self):
        # S1 3.12: the calls are made one after another, in order.
        standin.run_calls(self.tool_entry(), [FACTS, SEARCH, FACTS, UNKNOWN_METRIC, SEARCH])
        calls = [event for event in self.log.events if event[1] == "tools/call"]
        self.assertEqual(calls, [("in", "tools/call"), ("out", "tools/call")] * 5)
        listed = self.log.events.index(("out", "tools/list"))
        self.assertLess(listed, self.log.events.index(("in", "tools/call")))
        self.assertEqual([entry["tool"] for entry in self.entries()],
                         ["get_facts", "search_text", "get_facts", "get_facts", "search_text"])

    def test_a_search_that_finds_nothing_is_a_completed_call_with_its_own_payload(self):
        output = standin.run_calls(self.tool_entry(), [SEARCH, NO_MATCH])
        found, nothing = output[1:]
        entries = self.entries()
        self.assertEqual([entry["disposition"] for entry in entries], ["served", "served"])
        self.assertEqual(set(nothing), CALL_KEYS)
        self.assertEqual((nothing["status"], nothing["error"], nothing["output"]),
                         ("completed", None, entries[1]["payload"]))
        payload = json.loads(nothing["output"])
        self.assertEqual(payload["call_id"], entries[1]["call_id"])
        self.assertEqual([item for item in payload["items"] if item.get("kind") == "evidence"], [])
        self.assertEqual(entries[1]["handles"], [])
        self.assertNotEqual(nothing["output"], found["output"])

    def test_the_key_of_each_tool_entry_is_the_key_its_calls_are_made_under(self):
        # Two questions open on one server, with different keys and scopes. Nothing of the
        # first entry is remembered for the second.
        self.ledger.open_question("q-other", OTHER_KEY, Scope(("NVDA",), ("10-Q",)), 8, 24000, 60, NOW)
        other_entry = self.tool_entry()
        other_entry["headers"] = dict(other_entry["headers"], **{"X-Request-Key": OTHER_KEY})
        first = standin.run_calls(self.tool_entry(), [FACTS])
        second = standin.run_calls(other_entry, [FACTS, SEARCH])
        third = standin.run_calls(self.tool_entry(), [SEARCH])
        mine, others = self.entries(), self.ledger.entries("q-other")
        self.assertEqual([entry["tool"] for entry in mine], ["get_facts", "search_text"])
        self.assertEqual([entry["tool"] for entry in others], ["get_facts", "search_text"])
        self.assertEqual([first[1]["output"], third[1]["output"]], [entry["payload"] for entry in mine])
        self.assertEqual([item["output"] for item in second[1:]], [entry["payload"] for entry in others])
        # The 10-K figure is evidence under the first question's scope and not under the other's.
        self.assertEqual(len(mine[0]["handles"]), 1)
        self.assertEqual(others[0]["handles"], [])

    def test_neither_the_token_nor_the_key_is_logged_or_printed(self):
        # G2: the request key appears in no log line.
        stream, out, err = io.StringIO(), io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                standin.run_calls(self.tool_entry(), [FACTS, UNKNOWN_METRIC])
        finally:
            root.setLevel(level)
            root.removeHandler(handler)
        written = stream.getvalue() + out.getvalue() + err.getvalue()
        self.assertNotIn(KEY, written)
        self.assertNotIn(TOKEN, written)

    def test_the_same_call_given_twice_is_made_twice(self):
        output = standin.run_calls(self.tool_entry(), [FACTS, FACTS])
        entries = self.entries()
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0]["call_id"], entries[1]["call_id"])
        self.assertEqual([item["output"] for item in output[1:]], [entry["payload"] for entry in entries])

    def test_it_is_synchronous_and_can_be_called_again_and_from_another_thread(self):
        first = standin.run_calls(self.tool_entry(), [FACTS])
        self.assertIsInstance(first, list)
        seen = {}

        def work():
            try:
                seen["output"] = standin.run_calls(self.tool_entry(), [SEARCH])
            except BaseException as error:  # noqa: BLE001 - reported below
                seen["error"] = error

        thread = threading.Thread(target=work)
        thread.start()
        thread.join(60)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", seen)
        self.assertEqual([item["type"] for item in seen["output"]], ["mcp_list_tools", "mcp_call"])
        self.assertEqual(len(self.entries()), 2)


class BudgetTests(ToolServerCase):
    max_calls = 1

    def test_a_call_over_the_budget_is_a_failed_item_with_the_servers_error(self):
        output = standin.run_calls(self.tool_entry(), [FACTS, SEARCH])
        self.assertEqual([item["status"] for item in output[1:]], ["completed", "failed"])
        over = output[2]
        self.assertEqual(set(over), CALL_KEYS)
        self.assertIsNone(over["output"])
        self.assertEqual(over["error"], {"code": "budget_spent"})
        self.assertEqual([entry["disposition"] for entry in self.entries()], ["served"])
        # The refused call was sent once: no second try.
        self.assertEqual(self.log.methods.count("tools/call"), 2)

    def test_the_stand_in_writes_a_call_over_the_budget_the_same_way(self):
        """DELIBERATE PIN: how today's `ScriptedProvider` writes a call refused for the budget."""
        provider = standin.ScriptedProvider({"calls": [FACTS, SEARCH], "reply": {"sections": [], "not_found": []}})
        output = provider.create_response({"tools": [self.tool_entry()]})["output"]
        self.assertEqual([item["type"] for item in output], ["mcp_list_tools", "mcp_call", "mcp_call", "message"])
        served, over = output[1:3]
        self.assertEqual((served["status"], served["error"]), ("completed", None))
        self.assertEqual(set(over), CALL_KEYS)
        self.assertEqual((over["status"], over["output"], over["error"]),
                         ("failed", None, {"code": "budget_spent"}))
        self.assertEqual(over["arguments"], canonical(SEARCH["arguments"]).decode("utf-8"))
        self.assertEqual(self.log.methods.count("tools/call"), 2)


class ScriptedProviderUsesRunCallsTests(unittest.TestCase):
    """SI3: `ScriptedProvider` uses `run_calls`."""

    def test_create_response_is_run_calls_output_followed_by_the_reply_message(self):
        handle = "F-0123456789abcdef"
        listing = {"type": "mcp_list_tools", "id": "mcpl_fixed", "server_label": LABEL, "tools": [],
                   "error": None}
        call = {"type": "mcp_call", "id": "mcp_fixed", "server_label": LABEL, "status": "completed",
                "name": "get_facts", "arguments": canonical(FACTS["arguments"]).decode("utf-8"),
                "output": canonical({"v": 1, "call_id": "c-1", "tool": "get_facts",
                                     "items": [{"kind": "evidence", "handle": handle}],
                                     "left_out": None}).decode("utf-8"),
                "error": None}
        seen = []

        def run_calls(tool, calls):
            seen.append((copy.deepcopy(tool), copy.deepcopy(calls)))
            return [copy.deepcopy(listing), copy.deepcopy(call)]

        script = {"calls": [FACTS], "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []}}
        mcp_tool = {"type": "mcp", "server_label": LABEL, "server_url": "http://127.0.0.1:9/mcp",
                    "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY}}
        request = {"input": "Question", "tools": [mcp_tool]}
        provider = standin.ScriptedProvider(script)
        with mock.patch.object(standin, "run_calls", run_calls, create=True):
            response = provider.create_response(request)
        self.assertEqual(seen, [(mcp_tool, [FACTS])])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(set(response), {"output"})
        self.assertEqual(response["output"][:2], [listing, call])
        self.assertEqual(len(response["output"]), 3)
        message = response["output"][2]
        self.assertEqual(set(message), {"type", "content"})
        self.assertEqual(message["type"], "message")
        self.assertEqual([set(part) for part in message["content"]], [{"type", "text"}])
        self.assertEqual(message["content"][0]["type"], "output_text")
        self.assertEqual(json.loads(message["content"][0]["text"]), {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": handle}]},
        ]}], "not_found": []})


class ScriptedProviderOutputUnchangedTests(ToolServerCase):
    """SI3: the stand-in's own output does not change."""

    def request(self):
        return {"instructions": "Fetch before claiming.", "input": "Question", "store": False,
                "tools": [self.tool_entry()],
                "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}}}

    def test_a_scripted_response_with_a_failed_call_keeps_its_shape(self):
        """DELIBERATE PIN: a completed call, a failed call and the reply, as built today."""
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Fact: "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": [{"reason": "metric not available", "subject": "NVDA"}]}
        provider = standin.ScriptedProvider({"calls": [FACTS, UNKNOWN_METRIC], "reply": reply})
        response = provider.create_response(self.request())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(set(response), {"output"})
        output = response["output"]
        self.assertEqual([item["type"] for item in output],
                         ["mcp_list_tools", "mcp_call", "mcp_call", "message"])
        self.assertEqual(set(output[0]), LIST_KEYS)
        self.assertEqual((output[0]["server_label"], output[0]["error"]), (LABEL, None))
        self.assertEqual([tool["name"] for tool in output[0]["tools"]], ["get_facts", "search_text"])
        for tool in output[0]["tools"]:
            self.assertEqual(set(tool), {"name", "description", "input_schema"})
            self.assertIsInstance(tool["description"], str)
        entries = self.entries()
        completed, failed = output[1], output[2]
        self.assertEqual(set(completed), CALL_KEYS)
        self.assertEqual(set(failed), CALL_KEYS)
        self.assertEqual((completed["status"], completed["output"], completed["error"]),
                         ("completed", entries[0]["payload"], None))
        self.assertEqual((failed["status"], failed["output"]), ("failed", None))
        self.assertEqual(failed["error"], json.loads(entries[1]["payload"])["error"])
        for item, scripted in ((completed, FACTS), (failed, UNKNOWN_METRIC)):
            self.assertEqual(item["server_label"], LABEL)
            self.assertEqual(item["name"], scripted["tool"])
            self.assertEqual(item["arguments"], canonical(scripted["arguments"]).decode("utf-8"))
        handle = json.loads(completed["output"])["items"][0]["handle"]
        text = output[3]["content"][0]["text"]
        self.assertEqual(text, canonical(json.loads(text)).decode("utf-8"))
        # The whole scripted reply, with the one placeholder resolved and nothing dropped.
        self.assertEqual(json.loads(text), {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Fact: "}, {"ref": handle}]},
        ]}], "not_found": [{"reason": "metric not available", "subject": "NVDA"}]})
        self.assertEqual(self.log.methods.count("tools/list"), 1)

    def test_placeholders_number_every_call_made_failed_ones_included(self):
        """DELIBERATE PIN: `$handle:<i>:<j>` counts calls as scripted. A failed call keeps its
        number, and each placeholder resolves to its own call's handle."""
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Fact: "}, {"ref": "$handle:1:0"}]},
            {"type": "claim", "parts": [{"text": "Text: "}, {"ref": "$handle:2:0"}, {"ref": "$handle:1:0"}]},
        ]}], "not_found": []}
        provider = standin.ScriptedProvider({"calls": [UNKNOWN_METRIC, FACTS, SEARCH], "reply": reply})
        output = provider.create_response(self.request())["output"]
        self.assertEqual([item.get("status") for item in output[1:4]], ["failed", "completed", "completed"])
        fact = json.loads(output[2]["output"])["items"][0]["handle"]
        text = json.loads(output[3]["output"])["items"][0]["handle"]
        self.assertTrue(fact.startswith("F-") and text.startswith("S-"))
        self.assertEqual(json.loads(output[4]["content"][0]["text"]), {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Fact: "}, {"ref": fact}]},
            {"type": "claim", "parts": [{"text": "Text: "}, {"ref": text}, {"ref": fact}]},
        ]}], "not_found": []})

    def test_a_script_with_no_calls_is_the_list_item_and_the_message(self):
        """DELIBERATE PIN: no calls still lists the tools once and returns the reply."""
        reply = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]}
        provider = standin.ScriptedProvider({"calls": [], "reply": reply})
        response = provider.create_response(self.request())
        self.assertEqual(set(response), {"output"})
        self.assertEqual([item["type"] for item in response["output"]], ["mcp_list_tools", "message"])
        self.assertEqual(set(response["output"][0]), LIST_KEYS)
        self.assertEqual(json.loads(response["output"][1]["content"][0]["text"]), reply)
        self.assertEqual((self.log.methods.count("tools/list"), self.log.methods.count("tools/call")), (1, 0))
        self.assertEqual(self.entries(), [])

    def test_the_mcp_entry_is_found_by_its_type_among_other_tools(self):
        """DELIBERATE PIN: today's stand-in takes the entry of type `mcp` wherever it stands."""
        request = self.request()
        request["tools"] = [{"type": "function", "name": "other"}, self.tool_entry()]
        provider = standin.ScriptedProvider({"calls": [FACTS], "reply": {"sections": [], "not_found": []}})
        output = provider.create_response(request)["output"]
        self.assertEqual([item["type"] for item in output], ["mcp_list_tools", "mcp_call", "message"])
        self.assertEqual(output[1]["status"], "completed")

    def test_a_provider_used_twice_makes_its_scripted_calls_both_times(self):
        """DELIBERATE PIN: the script is not used up by a response."""
        script = {"calls": [FACTS, SEARCH], "reply": {"sections": [], "not_found": []}}
        kept = copy.deepcopy(script)
        provider = standin.ScriptedProvider(script)
        first = provider.create_response(self.request())["output"]
        second = provider.create_response(self.request())["output"]
        for output in (first, second):
            self.assertEqual([item.get("name") for item in output[1:3]], ["get_facts", "search_text"])
        self.assertEqual((provider.calls, script, len(self.entries())), (2, kept, 4))

    def test_the_stand_in_and_run_calls_build_the_same_items_for_the_same_calls(self):
        # Ids and call ids are fresh each time; everything else is equal.
        def comparable(items):
            cleaned = []
            for item in items:
                item = dict(item, id="<id>")
                if isinstance(item.get("output"), str):
                    payload = json.loads(item["output"])
                    payload["call_id"] = "<call id>"
                    item["output"] = payload
                if isinstance(item.get("error"), dict):
                    item["error"] = dict(item["error"])
                cleaned.append(item)
            return cleaned

        calls = [FACTS, SEARCH]
        provider = standin.ScriptedProvider({"calls": calls, "reply": {"sections": [], "not_found": []}})
        scripted = provider.create_response(self.request())["output"]
        direct = standin.run_calls(self.tool_entry(), calls)
        self.assertEqual(comparable(scripted[:-1]), comparable(direct))


if __name__ == "__main__":
    unittest.main()
