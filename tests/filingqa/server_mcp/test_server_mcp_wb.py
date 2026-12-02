"""Tool server, whole-build additions: design section 9.2 (budgets bound everything that is
sent) and 9.4 (late calls are refused cleanly and logged), on the server side, with the
rulings of 9.6, 9.9, 9.10, 9.12 and 9.13.

The ledger's own tests for log_late / late_calls are in the ledger's folder; here the server's
use of them is tested through the real `mcp` client on 127.0.0.1. Only the ledger interface the
design names is used: section 3.7, `key_state` (section 7), `log_late` and `late_calls` (9.4).
"""
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import canonical, ledger as ledger_module, server_mcp, store, tools  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing, serve_asgi  # noqa: E402
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402


TOKEN = "static-bearer-token"
# Distinctive, so that neither can occur by accident in a tool name, a reason or a timestamp.
KEY = "request-key-5d1e77c2"
QUESTION = "question-7f3a9c"
BUDGET_SPENT = '{"v":1,"error":{"code":"budget_spent"}}'
REFUSED = '{"v":1,"error":{"code":"refused"}}'
FACT_ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
SEARCH_ARGUMENTS = {"query": "export", "tickers": ["NVDA"]}
EVIDENCE_HANDLE = "F-0123456789abcdef"
EVIDENCE_VALUE = "evidence-value-918273"
RESULT = {
    "items": [{"kind": "evidence", "handle": EVIDENCE_HANDLE, "value": EVIDENCE_VALUE}],
    "left_out": None,
}
ELLIPSIS = "…"
# One code point each, and two and four bytes in UTF-8: a server that counts bytes (or UTF-16
# units) instead of code points measures them wrongly.
WIDE = "é\U0001d6d1"


def error_text(call_id, code, message):
    return canonical({
        "v": 1, "call_id": call_id, "error": {"code": code, "message": message},
    }).decode("utf-8")


def message_serialising_to(width):
    """A message of at most 200 code points (so ToolError's own cut of 9.8 leaves it alone)
    whose canonical JSON form is exactly `width` code points wide. Past 200 the width is made
    up with a control character, which JSON writes as six."""
    escaped = max(0, -(-(width - 200) // 5))
    plain = width - 6 * escaped
    if plain < 0 or escaped + plain > 200:
        raise ValueError(f"no message of 200 code points serialises to {width}")
    return "\x01" * escaped + (WIDE * plain)[:plain]


def message_for_payload_of(size, call_id, code):
    """The message that makes the error payload for this call id exactly `size` code points.
    The call id's length is the server's business (3.7), so the message is sized from the id
    the server really gave the call."""
    return message_serialising_to(size - len(error_text(call_id, code, "")))


def past_the_cut(code, message):
    """A ToolError whose message is set after it was built, so that the cut ToolError makes
    itself (9.8) cannot have shortened it."""
    error = tools.ToolError(code, "placeholder")
    error.message = message
    error.args = (message,)
    return error


@asynccontextmanager
async def mcp_session(url, key=KEY):
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": key}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


async def raw_rpc(url, method, *, token=TOKEN, key=KEY, tool="get_facts", arguments=None,
                  verb="POST", message=None):
    """One HTTP request. `message`, when given, is the whole JSON-RPC message to send."""
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if key is not None:
        headers["X-Request-Key"] = key
    async with httpx2.AsyncClient() as client:
        if verb != "POST":
            return await client.request(verb, url, headers=headers)
        if message is None:
            params = {"name": tool,
                      "arguments": FACT_ARGUMENTS if arguments is None else arguments}
            message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return await client.post(url, headers=headers, json=message)


class Wire:
    """Wraps the application and keeps, for every HTTP request, the request body, the status
    and the response body. `at_start`, when given, is called just before the response status
    is passed on, and its result kept: what was true before anything was sent."""

    def __init__(self, app, at_start=None):
        self.app = app
        self.at_start = at_start
        self.exchanges = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        exchange = {"request": bytearray(), "status": None, "body": bytearray(), "before": None}
        self.exchanges.append(exchange)

        async def watched_receive():
            message = await receive()
            if message["type"] == "http.request":
                exchange["request"].extend(message.get("body", b""))
            return message

        async def watched_send(message):
            if message["type"] == "http.response.start":
                exchange["status"] = message["status"]
                if self.at_start is not None:
                    try:
                        exchange["before"] = self.at_start()
                    except Exception as error:  # noqa: BLE001 - reported by the test, not the server
                        exchange["before"] = error
            elif message["type"] == "http.response.body":
                exchange["body"].extend(message.get("body", b""))
            await send(message)

        await self.app(scope, watched_receive, watched_send)

    def calls(self):
        """The exchanges whose request was a tools/call."""
        found = []
        for exchange in self.exchanges:
            try:
                request = json.loads(bytes(exchange["request"]))
            except ValueError:
                continue
            if isinstance(request, dict) and request.get("method") == "tools/call":
                found.append(exchange)
        return found


class WbServerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = self.root / "store.sqlite"
        sqlite3.connect(self.store_path).close()
        self.ledger_path = self.root / "ledger.sqlite"
        self.ledger = ledger_module.Ledger(self.ledger_path)
        self.scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
        self.now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)

    def open_question(self, question_id=QUESTION, key=KEY, *, max_calls=8, max_chars=24000,
                      ttl=60):
        self.ledger.open_question(
            question_id, key, self.scope, max_calls, max_chars, ttl, self.now,
        )

    def app(self):
        return server_mcp.build_app(
            self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
        )

    def remaining(self, key=KEY):
        """The allowance the ledger would grant the next call: min(6000, characters left)."""
        return self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, self.now)[1]

    def spy_on_log_late(self):
        """Record the server's calls to Ledger.log_late and let them through."""
        real = self.ledger.log_late
        seen = []

        def log_late(tool, reason, now):
            seen.append((tool, reason, now))
            return real(tool, reason, now)

        self.ledger.log_late = log_late
        return seen

    def assert_late_calls(self, expected):
        """The late-call log holds exactly these (tool, reason) rows, each written at the time
        the injected clock shows now, in the form of 9.6."""
        rows = self.ledger.late_calls()
        self.assertEqual(len(rows), len(expected), rows)
        for row, (tool, reason) in zip(rows, expected):
            self.assertEqual(set(row), {"when", "tool", "reason"})
            self.assertEqual((row["tool"], row["reason"]), (tool, reason))
            self.assertEqual(row["when"], self.now.isoformat())
            self.assertTrue(row["when"].endswith("+00:00"))
        return rows

    async def assert_one_late_call_is_logged(self, url, key=KEY):
        """The other half of every "is not logged" test: the same server does log a late call,
        so the log is empty because of what was sent and not because nothing is ever logged.
        The key given must be closed or expired by now."""
        self.assertEqual(self.ledger.late_calls(), [])
        response = await raw_rpc(url, "tools/call", key=key, tool="search_text",
                                 arguments=SEARCH_ARGUMENTS)
        self.assertEqual(response.status_code, 403)
        rows = self.ledger.late_calls()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["tool"], "search_text")

    def assert_one_text(self, response, text):
        self.assertTrue(response.is_error)
        self.assertEqual(len(response.content), 1)
        self.assertEqual(response.content[0].type, "text")
        self.assertEqual(response.content[0].text, text)

    def assert_refused_entry(self, entry):
        self.assertEqual(entry["disposition"], "refused")
        self.assertEqual(entry["payload"], BUDGET_SPENT)
        self.assertEqual(
            entry["payload_sha256"], hashlib.sha256(BUDGET_SPENT.encode()).hexdigest(),
        )
        self.assertEqual(entry["handles"], [])

    def assert_spent(self, key=KEY):
        # With one call made of eight and nothing charged for a `refused` entry (9.6), the key
        # reads `spent` only if the server marked the question spent.
        self.assertEqual(self.ledger.key_state(key, self.now), "spent")

    def assert_fixed_budget_error(self, response, question=QUESTION, key=KEY):
        self.assert_one_text(response, BUDGET_SPENT)
        entries = self.ledger.entries(question)
        self.assertEqual(len(entries), 1)
        self.assert_refused_entry(entries[0])
        self.assert_spent(key)

    def assert_error_form(self, response, question, code):
        """The call was answered and recorded in the error form of 3.8; returns the text and
        the message."""
        self.assertTrue(response.is_error)
        self.assertEqual(len(response.content), 1)
        text = response.content[0].text
        entries = self.ledger.entries(question)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["disposition"], "error")
        self.assertEqual(entries[0]["payload"], text)
        self.assertEqual(entries[0]["handles"], [])
        parsed = json.loads(text)
        self.assertEqual(set(parsed), {"v", "call_id", "error"})
        self.assertEqual(set(parsed["error"]), {"code", "message"})
        self.assertEqual(parsed["error"]["code"], code)
        self.assertIsInstance(parsed["error"]["message"], str)
        self.assertEqual(text, error_text(entries[0]["call_id"], code, parsed["error"]["message"]))
        return text, parsed["error"]["message"]

    def load_real_store(self):
        folder = self.root / "corpus"
        folder.mkdir()
        corpus = make_corpus(folder, [make_filing(ACC1, hidden=False)])
        self.store_path.unlink()
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [ACC1])


class ErrorPayloadBudgetTests(WbServerTestCase):
    """9.2 and 9.9: an error payload is bounded by 600 code points and by the allowance; what
    does not fit is answered with the fixed budget error, marks the question spent and is
    recorded as `refused`."""

    async def test_too_small_from_tools_is_the_fixed_budget_error_recorded_as_refused(self):
        def too_small(*args, **kwargs):
            raise tools.ToolError("too_small", "The empty payload exceeds max_chars")

        self.open_question()
        wire = Wire(self.app())
        with mock.patch.object(tools, "call", side_effect=too_small) as called:
            with serve_asgi(wire) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    first = await session.call_tool("get_facts", FACT_ARGUMENTS)
                    listing = await raw_rpc(url, "tools/list")
                    second = await session.call_tool("get_facts", FACT_ARGUMENTS)

        self.assert_fixed_budget_error(first)
        self.assertNotIn(b"too_small", bytes(wire.calls()[0]["body"]))
        self.assertEqual(listing.status_code, 403)
        # The question is spent: the second call is refused before any tool runs.
        self.assert_one_text(second, BUDGET_SPENT)
        self.assertEqual(called.call_count, 1)
        self.assertEqual(len(self.ledger.entries(QUESTION)), 1)

    async def test_error_payload_one_code_point_over_the_allowance_is_the_fixed_budget_error(self):
        granted = []
        messages = []

        def fail(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            granted.append(max_chars)
            messages.append(message_for_payload_of(max_chars + 1, call_id, "unknown_metric"))
            raise tools.ToolError("unknown_metric", messages[-1])

        self.open_question(max_chars=250)
        wire = Wire(self.app())
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(wire) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)
                    listing = await raw_rpc(url, "tools/list")

        self.assertEqual(granted, [250])
        self.assert_fixed_budget_error(response)
        self.assertNotIn(messages[0][:20].encode(), bytes(wire.calls()[0]["body"]))
        self.assertNotIn(b"unknown_metric", bytes(wire.calls()[0]["body"]))
        self.assertEqual(listing.status_code, 403)

    async def test_error_payload_that_exactly_fits_the_allowance_is_sent_in_the_error_form(self):
        # DELIBERATE PIN: an error payload that fits is answered and recorded as before. It is
        # the boundary of the test above: "larger than the allowance" must not become "as large
        # as", and a small allowance alone must not turn an error into budget_spent. The
        # message is not ASCII: the payload fits in code points and would not fit in bytes.
        messages = []

        def fail(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            messages.append(message_for_payload_of(max_chars, call_id, "unknown_metric"))
            raise tools.ToolError("unknown_metric", messages[-1])

        self.open_question(max_chars=250)
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        expected = error_text(entries[0]["call_id"], "unknown_metric", messages[0])
        self.assertEqual(len(expected), 250)
        self.assertGreater(len(expected.encode("utf-8")), 250)
        self.assertGreater(len(expected.encode("utf-16-le")) // 2, 250)
        self.assert_one_text(response, expected)
        self.assertEqual(entries[0]["disposition"], "error")
        self.assertEqual(entries[0]["payload"], expected)

    async def test_error_payload_is_charged_against_the_character_budget(self):
        # DELIBERATE PIN: the ledger already charges an `error` entry its payload's length in
        # code points; 9.2 says it must stay so ("charged like any payload").
        message = f"Unknown metric: {WIDE * 5}"

        def fail(*args, **kwargs):
            raise tools.ToolError("unknown_metric", message)

        self.open_question(max_chars=1000)
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        text = response.content[0].text
        self.assertEqual(text, error_text(
            self.ledger.entries(QUESTION)[0]["call_id"], "unknown_metric", message,
        ))
        self.assertNotEqual(len(text.encode("utf-8")), len(text))
        self.assertEqual(self.remaining(), 1000 - len(text))

    async def test_error_payload_over_600_is_the_fixed_budget_error_whatever_the_allowance(self):
        # 9.9 as corrected by 9.13: over 600 is answered with the fixed budget error, and a
        # message of 200 code points can get there. Every allowance here (5,000)
        # is far larger than the payload, so only the bound of 600 can refuse it. The first
        # two cases go through ToolError's own cut untouched (200 code points or fewer, made
        # wide by JSON escapes); the third is a message that got past that cut.
        def over_by_one(call_id):
            return tools.ToolError(
                "unknown_metric", message_for_payload_of(601, call_id, "unknown_metric"),
            )

        cases = {
            "601 code points": over_by_one,
            "200 control characters": lambda call_id: tools.ToolError(
                "unknown_metric", "\x01" * 200),
            "1,000 past the cut": lambda call_id: past_the_cut(
                "unknown_metric", "Unknown metric: " + "Z" * 1_000),
        }
        raised = {}

        def fail(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            name = arguments["metric"]
            raised[name] = (cases[name](call_id), call_id, max_chars)
            raise raised[name][0]

        for number, name in enumerate(cases):
            self.open_question(f"{QUESTION}-{number}", f"{KEY}-{number}", max_chars=5000)
        wire = Wire(self.app())
        responses = {}
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(wire) as url:
                for number, name in enumerate(cases):
                    async with mcp_session(url, key=f"{KEY}-{number}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool(
                            "get_facts", dict(FACT_ARGUMENTS, metric=name),
                        )

        sent = wire.calls()
        self.assertEqual(len(sent), len(cases))
        for number, (exchange, name) in enumerate(zip(sent, cases)):
            with self.subTest(case=name):
                error, call_id, allowance = raised[name]
                size = len(error_text(call_id, error.code, error.message))
                self.assertGreater(size, 600)
                self.assertLess(size, allowance)
                if name == "601 code points":
                    self.assertEqual(size, 601)
                self.assert_fixed_budget_error(
                    responses[name], f"{QUESTION}-{number}", f"{KEY}-{number}",
                )
                self.assertNotIn(b"unknown_metric", bytes(exchange["body"]))

    async def test_error_payload_of_exactly_600_is_sent_in_the_error_form(self):
        # DELIBERATE PIN: the boundary of the test above. "At most 600" (9.2) allows 600, so a
        # payload of exactly 600 code points with room in the allowance is an ordinary error.
        messages = []

        def fail(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            messages.append(message_for_payload_of(600, call_id, "unknown_metric"))
            raise tools.ToolError("unknown_metric", messages[-1])

        self.open_question(max_chars=5000)
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        text, message = self.assert_error_form(response, QUESTION, "unknown_metric")
        self.assertEqual(len(text), 600)
        self.assertEqual(message, messages[0])
        self.assertLessEqual(len(message), 200)
        self.assertEqual(self.ledger.key_state(KEY, self.now), "live")
        self.assertEqual(self.remaining(), 5000 - 600)

    async def test_huge_message_built_by_tools_is_cut_and_sent_in_the_error_form(self):
        # 9.8, 9.9 and 9.12, end to end: ToolError cuts a message of 100,000 to its first 199
        # code points and an ellipsis, so the payload is under 600 and fits an allowance of 5,000. It is an ordinary error and
        # the question stays live; answering it as budget_spent would be wrong. (The cut is
        # ToolError's; its own tests are with tools. Here the server must not undo or replace
        # it.) With an allowance no error payload can fit (60), only the fixed error is right.
        full = "Unknown metric: " + "Z" * 100_000

        def fail(*args, **kwargs):
            raise tools.ToolError("unknown_metric", full)

        cases = (5000, 60)
        for max_chars in cases:
            self.open_question(f"{QUESTION}-{max_chars}", f"{KEY}-{max_chars}",
                               max_chars=max_chars)
        wire = Wire(self.app())
        responses = {}
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(wire) as url:
                for max_chars in cases:
                    async with mcp_session(url, key=f"{KEY}-{max_chars}") as session:
                        await session.list_tools()
                        responses[max_chars] = await session.call_tool(
                            "get_facts", FACT_ARGUMENTS,
                        )

        sent = wire.calls()
        self.assertEqual(len(sent), len(cases))
        for exchange in sent:
            self.assertNotIn(b"Z" * 601, bytes(exchange["body"]))
        with self.subTest(max_chars=5000):
            text, message = self.assert_error_form(
                responses[5000], f"{QUESTION}-5000", "unknown_metric",
            )
            self.assertEqual(message, full[:199] + ELLIPSIS)
            self.assertLessEqual(len(text), 600)
            self.assertEqual(self.ledger.key_state(f"{KEY}-5000", self.now), "live")
            self.assertEqual(self.remaining(f"{KEY}-5000"), 5000 - len(text))
        with self.subTest(max_chars=60):
            self.assert_fixed_budget_error(responses[60], f"{QUESTION}-60", f"{KEY}-60")

    async def test_huge_real_arguments_are_answered_with_a_bounded_bad_arguments_error(self):
        # The real tools.call on a real store: review finding 2, trigger (a).
        self.load_real_store()
        cases = {
            "metric": dict(FACT_ARGUMENTS, metric="M" * 100_000),
            "ticker": dict(FACT_ARGUMENTS, tickers=["T" * 100_000]),
        }
        self.open_question(f"{QUESTION}-sane", f"{KEY}-sane")
        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}", max_chars=5000)
        wire = Wire(self.app())
        responses = {}
        with serve_asgi(wire) as url:
            async with mcp_session(url, key=f"{KEY}-sane") as session:
                await session.list_tools()
                sane = await session.call_tool("get_facts", FACT_ARGUMENTS)
            for name, arguments in cases.items():
                async with mcp_session(url, key=f"{KEY}-{name}") as session:
                    await session.list_tools()
                    responses[name] = await session.call_tool("get_facts", arguments)

        # The store is sound: the same call with a real metric serves evidence.
        self.assertFalse(sane.is_error)
        self.assertTrue(self.ledger.entries(f"{QUESTION}-sane")[0]["handles"])

        sent = wire.calls()[1:]
        self.assertEqual(len(sent), len(cases))
        for exchange, name in zip(sent, cases):
            with self.subTest(argument=name):
                question, key = f"{QUESTION}-{name}", f"{KEY}-{name}"
                text, message = self.assert_error_form(responses[name], question, "bad_arguments")
                self.assertLessEqual(len(text), 600)
                self.assertLessEqual(len(message), 200)
                for letter in (b"M", b"T"):
                    self.assertNotIn(letter * 601, bytes(exchange["body"]))
                self.assertEqual(self.remaining(key), 5000 - len(text))
        # 9.9 and 9.10: the ledger keeps each bounded, not all 100,000 code points of it.
        stored = self.ledger.entries(f"{QUESTION}-metric")[0]["arguments"]
        self.assertEqual(stored, dict(FACT_ARGUMENTS, metric="M" * 200 + ELLIPSIS))
        stored = self.ledger.entries(f"{QUESTION}-ticker")[0]["arguments"]
        self.assertEqual(stored, dict(FACT_ARGUMENTS, tickers=["T" * 200 + ELLIPSIS]))

    async def test_real_call_with_ten_characters_left_is_the_fixed_budget_error(self):
        # The real tools.call on a real store: review finding 2, trigger (b). With an allowance
        # of 10 the real call raises too_small. The fixed text is longer than the allowance and
        # is sent whole all the same (9.9).
        self.load_real_store()
        self.open_question(max_chars=10)
        wire = Wire(self.app())
        with serve_asgi(wire) as url:
            async with mcp_session(url) as session:
                await session.list_tools()
                response = await session.call_tool("get_facts", FACT_ARGUMENTS)
                listing = await raw_rpc(url, "tools/list")

        self.assert_fixed_budget_error(response)
        self.assertNotIn(b"too_small", bytes(wire.calls()[0]["body"]))
        self.assertEqual(listing.status_code, 403)

    async def test_timeout_from_tools_is_an_error_entry_in_the_normal_error_form(self):
        # DELIBERATE PIN: `timeout` is a new code from tools.call (9.2), and the server must
        # treat it as any ToolError, which it does today. It must not be answered as
        # budget_spent or mark the question spent the way `too_small` does.
        message = "The query ran longer than 5.0 seconds"

        def time_out(*args, **kwargs):
            raise tools.ToolError("timeout", message)

        self.open_question()
        with mock.patch.object(tools, "call", side_effect=time_out):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("search_text", SEARCH_ARGUMENTS)

        text, sent_message = self.assert_error_form(response, QUESTION, "timeout")
        self.assertEqual(sent_message, message)
        self.assertEqual(self.ledger.key_state(KEY, self.now), "live")


class StoredArgumentsTests(WbServerTestCase):
    """9.9 and 9.10: the arguments stored in a ledger entry are bounded (top-level strings,
    top-level lists, and strings inside top-level lists); the tool receives them whole.

    The bound is the ledger's (9.10; its own tests are in the ledger's folder and call `admit`
    directly). These tests go through the server to the stored entry and to what the tool
    received: the server must hand the tool the arguments as sent, not as stored.
    `tools.call` is replaced, so the arguments reach "the tool" without its validation."""

    async def call_each(self, cases):
        received = {}

        def serve(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            received[call_id] = json.loads(json.dumps(arguments))
            return json.loads(json.dumps(RESULT))

        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}")
        responses = {}
        with mock.patch.object(tools, "call", side_effect=serve):
            with serve_asgi(self.app()) as url:
                for name, (tool, arguments) in cases.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool(tool, arguments)
        found = {}
        for name, (tool, arguments) in cases.items():
            with self.subTest(case=name, part="served and received whole"):
                self.assertFalse(responses[name].is_error)
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["disposition"], "served")
                self.assertEqual(received[entries[0]["call_id"]], arguments)
                found[name] = entries[0]["arguments"]
        return found

    async def test_long_string_and_long_list_are_stored_cut_and_reach_the_tool_whole(self):
        wide = (WIDE * 300)[:201]
        tickers = [f"T{number:02d}" for number in range(25)]
        cases = {
            "string-of-201": (
                "get_facts", dict(FACT_ARGUMENTS, metric="m" * 201)),
            "string-of-100000": (
                "get_facts", dict(FACT_ARGUMENTS, metric="A" * 200 + "B" * 99_800)),
            "string-of-201-code-points": (
                "search_text", dict(SEARCH_ARGUMENTS, query=wide)),
            "list-of-21": (
                "get_facts", dict(FACT_ARGUMENTS, tickers=tickers[:21])),
            "list-of-25": (
                "search_text", dict(SEARCH_ARGUMENTS, tickers=tickers)),
            "both": (
                "get_facts", dict(FACT_ARGUMENTS, metric="m" * 5_000, tickers=tickers)),
            "string-in-a-list": (
                "get_facts", dict(FACT_ARGUMENTS, tickers=["NVDA", "t" * 201, wide, "AMD"])),
            "long-strings-in-a-long-list": (
                "search_text", dict(SEARCH_ARGUMENTS, tickers=["s" * 300] * 19 + tickers)),
        }
        expected = {
            "string-of-201": dict(FACT_ARGUMENTS, metric="m" * 200 + ELLIPSIS),
            "string-of-100000": dict(FACT_ARGUMENTS, metric="A" * 200 + ELLIPSIS),
            "string-of-201-code-points": dict(SEARCH_ARGUMENTS, query=wide[:200] + ELLIPSIS),
            "list-of-21": dict(FACT_ARGUMENTS, tickers=tickers[:20]),
            "list-of-25": dict(SEARCH_ARGUMENTS, tickers=tickers[:20]),
            "both": dict(FACT_ARGUMENTS, metric="m" * 200 + ELLIPSIS, tickers=tickers[:20]),
            "string-in-a-list": dict(FACT_ARGUMENTS, tickers=[
                "NVDA", "t" * 200 + ELLIPSIS, wide[:200] + ELLIPSIS, "AMD"]),
            "long-strings-in-a-long-list": dict(
                SEARCH_ARGUMENTS, tickers=["s" * 200 + ELLIPSIS] * 19 + tickers[:1]),
        }
        stored = await self.call_each(cases)
        for name in cases:
            with self.subTest(case=name, part="stored bounded"):
                self.assertEqual(stored.get(name), expected[name])

    async def test_arguments_at_the_bounds_are_stored_as_sent(self):
        # DELIBERATE PIN: the boundary of the test above. A string of exactly 200 code points
        # and a list of exactly 20 items are "not longer than" the bounds and are stored whole,
        # with no ellipsis, as every argument is today.
        wide = (WIDE * 300)[:200]
        tickers = [f"T{number:02d}" for number in range(20)]
        cases = {
            "string-of-200": ("get_facts", dict(FACT_ARGUMENTS, metric="m" * 200)),
            "string-of-200-code-points": ("search_text", dict(SEARCH_ARGUMENTS, query=wide)),
            "list-of-20": ("get_facts", dict(FACT_ARGUMENTS, tickers=tickers)),
            "strings-of-200-in-a-list": (
                "search_text", dict(SEARCH_ARGUMENTS, tickers=["t" * 200, wide] * 10)),
            "ordinary": ("get_facts", dict(FACT_ARGUMENTS, period_end=None)),
        }
        stored = await self.call_each(cases)
        for name, (tool, arguments) in cases.items():
            with self.subTest(case=name, part="stored as sent"):
                self.assertEqual(stored.get(name), arguments)


class LateCallGateTests(WbServerTestCase):
    """9.4: a tools/call refused at the gate for a closed or expired key is written to the
    late-call log before the 403; nothing else is."""

    def assert_late_call_table_holds_no_secret(self, rows):
        with closing(sqlite3.connect(self.ledger_path)) as db:
            columns = [column[1] for column in db.execute("PRAGMA table_info(late_call)")]
            stored = db.execute("SELECT * FROM late_call").fetchall()
        self.assertEqual(len(stored), rows)
        contents = repr(columns) + repr(stored)
        for secret in (KEY, hashlib.sha256(KEY.encode()).hexdigest(), QUESTION):
            self.assertNotIn(secret, contents)
        self.assertNotIn(hashlib.sha256(KEY.encode()).digest(), [v for row in stored for v in row])

    async def refused_at_the_gate(self, tool, arguments, reason):
        seen = self.spy_on_log_late()
        wire = Wire(self.app(), at_start=self.ledger.late_calls)
        with serve_asgi(wire) as url:
            response = await raw_rpc(url, "tools/call", tool=tool, arguments=arguments)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(seen, [(tool, reason, self.now)])
        rows = self.assert_late_calls([(tool, reason)])
        # The row was there before the status line of the 403 was sent.
        self.assertEqual(len(wire.exchanges), 1)
        self.assertEqual(wire.exchanges[0]["status"], 403)
        self.assertEqual(wire.exchanges[0]["before"], rows)
        self.assertEqual(self.ledger.entries(QUESTION), [])
        self.assert_late_call_table_holds_no_secret(1)

    async def test_call_with_a_closed_key_is_logged_with_tool_and_reason_before_the_403(self):
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        await self.refused_at_the_gate("search_text", SEARCH_ARGUMENTS, "closed")

    async def test_call_with_an_expired_key_is_logged_with_tool_and_reason_before_the_403(self):
        self.open_question(ttl=60)
        self.now = self.now + timedelta(seconds=61)
        await self.refused_at_the_gate("get_facts", FACT_ARGUMENTS, "expired")

    async def test_call_on_a_question_both_spent_and_closed_is_logged_as_closed(self):
        # 9.10: closing is final. A spent key alone is let through to the fixed budget error
        # and is not a late call; once the question is also closed the gate answers 403 and
        # logs `closed`.
        self.open_question()
        self.ledger.mark_spent(QUESTION)
        seen = self.spy_on_log_late()
        with serve_asgi(self.app()) as url:
            async with mcp_session(url) as session:
                spent = await session.call_tool("get_facts", FACT_ARGUMENTS)
            self.assert_one_text(spent, BUDGET_SPENT)
            self.assertEqual(seen, [])
            self.ledger.close(QUESTION, self.now)
            response = await raw_rpc(url, "tools/call", tool="get_facts")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(seen, [("get_facts", "closed", self.now)])
        self.assert_late_calls([("get_facts", "closed")])
        self.assertEqual(self.ledger.entries(QUESTION), [])

    async def test_late_call_with_no_readable_tool_name_is_logged_as_unknown(self):
        # 9.9 and 9.13. Each message is a tools/call (its method says so) whose tool name is absent, is
        # not a string, or is empty (9.10: the gate never passes an empty name to the log).
        def call(**more):
            return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", **more}

        messages = {
            "no params": call(),
            "params null": call(params=None),
            "params without a name": call(params={"arguments": FACT_ARGUMENTS}),
            "params a list": call(params=["get_facts"]),
            "name null": call(params={"name": None, "arguments": FACT_ARGUMENTS}),
            "name a number": call(params={"name": 7, "arguments": FACT_ARGUMENTS}),
            "name a list": call(params={"name": ["get_facts"], "arguments": FACT_ARGUMENTS}),
            "name an object": call(params={"name": {"name": "get_facts"}}),
            "name empty": call(params={"name": "", "arguments": FACT_ARGUMENTS}),
        }
        reasons = {KEY: "closed", f"{KEY}-old": "expired"}
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        self.open_question(f"{QUESTION}-old", f"{KEY}-old", ttl=5)
        self.now = self.now + timedelta(seconds=6)
        seen = self.spy_on_log_late()
        wire = Wire(self.app(), at_start=self.ledger.late_calls)
        expected = []
        with serve_asgi(wire) as url:
            for key, reason in reasons.items():
                for name, message in messages.items():
                    with self.subTest(key=reason, message=name):
                        response = await raw_rpc(url, "tools/call", key=key, message=message)
                        self.assertEqual(response.status_code, 403)
                    expected.append(("unknown", reason))

        self.assertEqual(seen, [(tool, reason, self.now) for tool, reason in expected])
        self.assert_late_calls(expected)
        # Each row was there before its own 403 was sent.
        self.assertEqual(len(wire.exchanges), len(expected))
        for number, exchange in enumerate(wire.exchanges, start=1):
            self.assertEqual(exchange["status"], 403)
            self.assertIsInstance(exchange["before"], list)
            self.assertEqual(len(exchange["before"]), number)
        self.assertEqual(self.ledger.entries(QUESTION), [])

    async def test_late_call_tool_name_is_stored_cut_to_64_code_points(self):
        # 9.6 and 9.13: the name comes from the client and is logged as given, whether or not
        # it names a real tool, so the log bounds it. The cut is the ledger's; this is the same thing seen
        # through the server.
        names = {
            "x" * 64: "x" * 64,
            "y" * 65: "y" * 64,
            "z" * 100_000: "z" * 64,
            (WIDE * 50)[:100]: (WIDE * 50)[:64],
            "no_such_tool": "no_such_tool",
            "unknown": "unknown",
            " get_facts ": " get_facts ",
        }
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        with serve_asgi(self.app()) as url:
            for name in names:
                response = await raw_rpc(url, "tools/call", tool=name)
                self.assertEqual(response.status_code, 403)
        self.assert_late_calls([(stored, "closed") for stored in names.values()])
        self.assert_late_call_table_holds_no_secret(len(names))

    async def test_call_with_an_unknown_or_missing_key_is_not_logged(self):
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        seen = self.spy_on_log_late()
        with serve_asgi(self.app()) as url:
            unknown = await raw_rpc(url, "tools/call", key="no-such-key")
            missing = await raw_rpc(url, "tools/call", key=None)
            empty = await raw_rpc(url, "tools/call", key="")
            self.assertEqual(
                (unknown.status_code, missing.status_code, empty.status_code), (403, 403, 403),
            )
            self.assertEqual(seen, [])
            await self.assert_one_late_call_is_logged(url)

    async def test_wrong_or_missing_token_is_401_and_never_logged_whatever_the_key(self):
        # 9.9: the token is checked before the key. A gate that looked the key up first would
        # answer 403 for the unknown and missing keys and would log the closed and expired
        # ones; a live key must not be let in either.
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        self.open_question(f"{QUESTION}-old", f"{KEY}-old", ttl=5)
        self.open_question(f"{QUESTION}-live", f"{KEY}-live", ttl=600)
        self.now = self.now + timedelta(seconds=6)
        states = {
            KEY: "closed", f"{KEY}-old": "expired", f"{KEY}-live": "live",
            "no-such-key": "unknown",
        }
        for key, state in states.items():
            self.assertEqual(self.ledger.key_state(key, self.now), state)
        seen = self.spy_on_log_late()
        with mock.patch.object(tools, "call", return_value=json.loads(json.dumps(RESULT))) as ran:
            with serve_asgi(self.app()) as url:
                for key in (*states, None):
                    for token in ("wrong-token", None, TOKEN + "x", TOKEN[:-1]):
                        for method in ("tools/call", "tools/list"):
                            with self.subTest(key=key, token=token, method=method):
                                response = await raw_rpc(url, method, key=key, token=token)
                                self.assertEqual(response.status_code, 401)
                self.assertEqual(seen, [])
                self.assertEqual(ran.call_count, 0)
                for question in (QUESTION, f"{QUESTION}-old", f"{QUESTION}-live"):
                    self.assertEqual(self.ledger.entries(question), [])
                await self.assert_one_late_call_is_logged(url)

    async def test_listing_and_other_messages_with_a_closed_or_expired_key_are_not_logged(self):
        self.open_question()
        self.ledger.close(QUESTION, self.now)
        self.open_question(f"{QUESTION}-old", f"{KEY}-old", ttl=5)
        self.now = self.now + timedelta(seconds=6)
        seen = self.spy_on_log_late()
        with serve_asgi(self.app()) as url:
            for key in (KEY, f"{KEY}-old"):
                for method in ("tools/list", "initialize", "ping"):
                    with self.subTest(key=key, method=method):
                        response = await raw_rpc(url, method, key=key)
                        self.assertEqual(response.status_code, 403)
                with self.subTest(key=key, verb="GET"):
                    response = await raw_rpc(url, None, key=key, verb="GET")
                    self.assertEqual(response.status_code, 403)
            self.assertEqual(seen, [])
            await self.assert_one_late_call_is_logged(url, key=f"{KEY}-old")

    async def test_served_error_and_budget_refused_calls_are_not_late_calls(self):
        outcomes = iter([json.loads(json.dumps(RESULT)), tools.ToolError("unknown_metric", "no")])

        def run(*args, **kwargs):
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        self.open_question(max_calls=2)
        seen = self.spy_on_log_late()
        with mock.patch.object(tools, "call", side_effect=run):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    served = await session.call_tool("get_facts", FACT_ARGUMENTS)
                    failed = await session.call_tool("get_facts", FACT_ARGUMENTS)
                    spent = await session.call_tool("get_facts", FACT_ARGUMENTS)
                self.assertFalse(served.is_error)
                self.assertTrue(failed.is_error)
                self.assert_one_text(spent, BUDGET_SPENT)
                self.assertEqual(seen, [])
                # The same question, once closed, is logged.
                self.ledger.close(QUESTION, self.now)
                await self.assert_one_late_call_is_logged(url)


class LateCallRaceTests(WbServerTestCase):
    """9.4: the question closes or expires after the gate let the call in. The client gets the
    fixed `refused` tool error, nothing escapes the server, the late call is logged and no
    evidence is sent."""

    async def call_once(self, tool, arguments, fake_call):
        """One call through the real client; returns (response, the call's response body).
        A `Refused` that escaped the handler reaches the client as a protocol error, not as a
        tool error, and fails here or at the caller's check of the response."""
        wire = Wire(self.app())
        with mock.patch.object(tools, "call", side_effect=fake_call) as called:
            with serve_asgi(wire) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    self.armed = True
                    try:
                        response = await session.call_tool(tool, arguments)
                    except Exception as error:  # noqa: BLE001
                        self.fail(f"the call was not answered as a tool error: {error!r}")
        self.tool_runs = called.call_count
        sent = wire.calls()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status"], 200)
        return response, bytes(sent[0]["body"])

    def assert_refused_cleanly(self, response, body, seen, tool, reason):
        self.assert_one_text(response, REFUSED)
        # Logged once, at the time the injected clock shows.
        self.assertEqual(seen, [(tool, reason, self.now)])
        self.assert_late_calls([(tool, reason)])
        for evidence in (EVIDENCE_HANDLE, EVIDENCE_VALUE):
            self.assertNotIn(evidence.encode(), body)
        for entry in self.ledger.entries(QUESTION):
            self.assertNotEqual(entry["disposition"], "served")
            self.assertNotIn(EVIDENCE_HANDLE, entry["handles"] or [])
            self.assertNotIn(EVIDENCE_VALUE, entry["payload"] or "")

    def serve_evidence(self, *args, **kwargs):
        return json.loads(json.dumps(RESULT))

    def before_admit(self, change):
        """Make `change` happen after the gate has passed the call and before the ledger
        admits it: the ledger's admit is entered, the change is made, and the real admit then
        decides at the time the clock shows."""
        real = self.ledger.admit
        self.armed = False

        def admit(key, tool, arguments, now):
            if self.armed:
                self.armed = False
                change()
                now = self.now
            return real(key, tool, arguments, now)

        self.ledger.admit = admit

    async def test_question_closed_between_the_gate_and_admit(self):
        self.open_question()
        seen = self.spy_on_log_late()
        self.before_admit(lambda: self.ledger.close(QUESTION, self.now))
        response, body = await self.call_once("get_facts", FACT_ARGUMENTS, self.serve_evidence)
        self.assert_refused_cleanly(response, body, seen, "get_facts", "closed")
        self.assertEqual(self.tool_runs, 0)
        self.assertEqual(self.ledger.entries(QUESTION), [])

    async def test_question_expired_between_the_gate_and_admit(self):
        self.open_question(ttl=60)
        seen = self.spy_on_log_late()

        def jump():
            self.now = self.now + timedelta(seconds=61)

        self.before_admit(jump)
        response, body = await self.call_once("search_text", SEARCH_ARGUMENTS, self.serve_evidence)
        self.assert_refused_cleanly(response, body, seen, "search_text", "expired")
        self.assertEqual(self.tool_runs, 0)
        self.assertEqual(self.ledger.entries(QUESTION), [])

    async def test_fixed_refusal_is_sent_whole_when_it_is_longer_than_what_is_left(self):
        # 9.9: the fixed refusal is exempt from "never larger than the allowance". Twenty
        # characters are left, fewer than the refusal's own length.
        self.assertGreater(len(REFUSED), 20)
        self.open_question(max_chars=20)
        seen = self.spy_on_log_late()
        self.before_admit(lambda: self.ledger.close(QUESTION, self.now))
        response, body = await self.call_once("get_facts", FACT_ARGUMENTS, self.serve_evidence)
        self.assert_refused_cleanly(response, body, seen, "get_facts", "closed")
        self.assertEqual(self.ledger.entries(QUESTION), [])

    async def test_question_closed_between_admit_and_record(self):
        self.open_question()
        seen = self.spy_on_log_late()

        def close_then_serve(*args, **kwargs):
            self.ledger.close(QUESTION, self.now)
            return json.loads(json.dumps(RESULT))

        response, body = await self.call_once("search_text", SEARCH_ARGUMENTS, close_then_serve)
        self.assert_refused_cleanly(response, body, seen, "search_text", "closed")
        self.assertEqual(self.tool_runs, 1)
        # The close cancelled the admitted call (3.7); the late result did not overwrite that.
        self.assertEqual(
            [entry["disposition"] for entry in self.ledger.entries(QUESTION)], ["cancelled"],
        )

    async def test_question_closed_between_admit_and_record_of_a_tool_error(self):
        self.open_question()
        seen = self.spy_on_log_late()
        detail = "error-detail-564738"

        def close_then_fail(*args, **kwargs):
            self.ledger.close(QUESTION, self.now)
            raise tools.ToolError("unknown_metric", detail)

        response, body = await self.call_once("get_facts", FACT_ARGUMENTS, close_then_fail)
        self.assert_refused_cleanly(response, body, seen, "get_facts", "closed")
        self.assertNotIn(detail.encode(), body)
        self.assertEqual(
            [entry["disposition"] for entry in self.ledger.entries(QUESTION)], ["cancelled"],
        )

    async def test_question_closed_between_admit_and_record_of_the_fixed_budget_error(self):
        # The third thing the server records is the `refused` entry of 9.2. When the question
        # closes while the tool is failing in a way that leads there, that record is refused
        # too, and 9.4 applies: the fixed refusal, a `closed` late call, no budget error. The
        # allowances of 10 and 250 are smaller than the fixed refusal or than the error, and
        # the refusal is sent whole (9.9).
        def too_small(call_id, max_chars):
            return tools.ToolError("too_small", "The empty payload exceeds max_chars")

        def over_the_allowance(call_id, max_chars):
            return tools.ToolError(
                "unknown_metric", message_for_payload_of(max_chars + 1, call_id, "unknown_metric"),
            )

        def over_600(call_id, max_chars):
            return past_the_cut("unknown_metric", "Unknown metric: " + "Z" * 1_000)

        cases = {
            "too_small": (too_small, 10), "over the allowance": (over_the_allowance, 250),
            "over 600": (over_600, 5000),
        }
        for name, (make_error, max_chars) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.open_question(max_chars=max_chars)
                seen = self.spy_on_log_late()

                def close_then_fail(db, scope, tool, arguments, call_id, max_items=10,
                                    max_chars=6000, **more):
                    self.ledger.close(QUESTION, self.now)
                    raise make_error(call_id, max_chars)

                response, body = await self.call_once(
                    "get_facts", FACT_ARGUMENTS, close_then_fail,
                )
                self.assert_refused_cleanly(response, body, seen, "get_facts", "closed")
                self.assertEqual(self.tool_runs, 1)
                for leaked in (b"budget_spent", b"too_small", b"unknown_metric"):
                    self.assertNotIn(leaked, body)
                self.assertEqual(
                    [entry["disposition"] for entry in self.ledger.entries(QUESTION)],
                    ["cancelled"],
                )
                self.temporary.cleanup()

    async def test_record_refused_as_expired_after_admit(self):
        # 9.9: the real `record` refuses only a closed question, so the real ledger cannot be
        # made to raise this by moving the clock; and the server must handle any `Refused` from
        # `record` all the same. The ledger's record is made to refuse as `expired` and the
        # server's handling of that refusal is what is tested.
        self.open_question()
        seen = self.spy_on_log_late()

        def refuse(*args, **kwargs):
            raise ledger_module.Refused("expired")

        self.ledger.record = refuse
        response, body = await self.call_once("get_facts", FACT_ARGUMENTS, self.serve_evidence)
        self.assert_refused_cleanly(response, body, seen, "get_facts", "expired")
        self.assertEqual(self.tool_runs, 1)
        self.assertEqual(len(self.ledger.entries(QUESTION)), 1)

    async def test_call_admitted_before_its_key_expired_is_still_recorded_and_served(self):
        # DELIBERATE PIN: 9.9. The clock passes the key's expiry while the tool runs, with the
        # real ledger. The call was admitted in time, so it is recorded and its evidence is
        # served, as today; the server must not look at the key's state again and refuse. The
        # next request with that key is stopped at the gate.
        self.open_question(ttl=60)

        def run_past_the_expiry(*args, **kwargs):
            self.now = self.now + timedelta(seconds=61)
            return json.loads(json.dumps(RESULT))

        with mock.patch.object(tools, "call", side_effect=run_past_the_expiry) as called:
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)
                listing = await raw_rpc(url, "tools/list")

        self.assertEqual(called.call_count, 1)
        self.assertEqual(self.ledger.key_state(KEY, self.now), "expired")
        self.assertFalse(response.is_error)
        self.assertEqual(len(response.content), 1)
        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        self.assertEqual(
            response.content[0].text,
            tools.payload(entries[0]["call_id"], "get_facts", RESULT).decode(),
        )
        self.assertEqual(entries[0]["disposition"], "served")
        self.assertEqual(entries[0]["payload"], response.content[0].text)
        self.assertEqual(entries[0]["handles"], [EVIDENCE_HANDLE])
        self.assertEqual(listing.status_code, 403)


class UnchangedCallTests(WbServerTestCase):
    async def test_served_call_is_answered_and_recorded_as_before(self):
        # DELIBERATE PIN: section 9 changes refusals and oversized errors only; a served call
        # keeps its exact payload text, its entry and its allowance.
        seen = {}

        def serve(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            seen.update(scope=scope, tool=tool, arguments=arguments, call_id=call_id,
                        max_chars=max_chars)
            return json.loads(json.dumps(RESULT))

        self.open_question(max_chars=5000)
        with mock.patch.object(tools, "call", side_effect=serve):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        self.assertFalse(response.is_error)
        self.assertEqual(len(response.content), 1)
        expected = tools.payload(seen["call_id"], "get_facts", RESULT).decode()
        self.assertEqual(response.content[0].text, expected)
        self.assertEqual(seen, {
            "scope": self.scope, "tool": "get_facts", "arguments": FACT_ARGUMENTS,
            "call_id": seen["call_id"], "max_chars": 5000,
        })
        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["call_id"], seen["call_id"])
        self.assertEqual(entries[0]["arguments"], FACT_ARGUMENTS)
        self.assertEqual(entries[0]["disposition"], "served")
        self.assertEqual(entries[0]["payload"], expected)
        self.assertEqual(entries[0]["handles"], [EVIDENCE_HANDLE])
        self.assertEqual(
            entries[0]["store_sha256"], hashlib.sha256(self.store_path.read_bytes()).hexdigest(),
        )
        self.assertEqual(self.ledger.key_state(KEY, self.now), "live")
        self.assertEqual(self.remaining(), 5000 - len(expected))

    async def test_tool_error_is_answered_and_recorded_as_before(self):
        # DELIBERATE PIN: an ordinary ToolError that fits its allowance keeps the error form
        # of 3.8 and its `error` entry, and does not spend the question.
        def fail(*args, **kwargs):
            raise tools.ToolError("out_of_scope", "Ticker 'AAPL' is outside the scope")

        self.open_question()
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("search_text", SEARCH_ARGUMENTS)

        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        expected = error_text(
            entries[0]["call_id"], "out_of_scope", "Ticker 'AAPL' is outside the scope",
        )
        self.assert_one_text(response, expected)
        self.assertEqual(entries[0]["disposition"], "error")
        self.assertEqual(entries[0]["payload"], expected)
        self.assertEqual(
            entries[0]["payload_sha256"], hashlib.sha256(expected.encode()).hexdigest(),
        )
        self.assertEqual(entries[0]["handles"], [])
        self.assertEqual(self.ledger.key_state(KEY, self.now), "live")


if __name__ == "__main__":
    unittest.main()
