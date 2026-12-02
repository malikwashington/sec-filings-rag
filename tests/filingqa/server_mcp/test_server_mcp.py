import hashlib
import json
import logging
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module, server_mcp, tools  # noqa: E402
import httpx2  # noqa: E402
import jsonschema  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402


TOKEN = "static-bearer-token"
KEY = "live-request-key"
FACT_ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
RESULT = {
    "items": [{"kind": "evidence", "handle": "F-0123456789abcdef", "value": "120"}],
    "left_out": None,
}


class ReadyServer(uvicorn.Server):
    def __init__(self, config):
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.ready.set()


class RunningApp:
    def __init__(self, app):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.port = self.socket.getsockname()[1]
        config = uvicorn.Config(app, log_level="critical", access_log=False)
        self.server = ReadyServer(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        if not self.server.ready.wait(10):
            self.server.should_exit = True
            self.thread.join(10)
            self.socket.close()
            raise AssertionError("uvicorn did not start")
        return f"http://127.0.0.1:{self.port}/mcp"

    def __exit__(self, exc_type, exc_value, traceback):
        self.server.should_exit = True
        self.thread.join(10)
        self.socket.close()
        if self.thread.is_alive():
            raise AssertionError("uvicorn did not stop")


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


async def raw_rpc(url, method, *, token=TOKEN, key=KEY, arguments=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        # An empty token is sent as the bare scheme: the HTTP client refuses to send a header
        # value that ends in a space ("Bearer ").
        headers["Authorization"] = f"Bearer {token}" if token else "Bearer"
    if key is not None:
        headers["X-Request-Key"] = key
    params = {} if arguments is None else {"name": "get_facts", "arguments": arguments}
    async with httpx2.AsyncClient() as client:
        return await client.post(
            url,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )


class ServerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = self.root / "store.sqlite"
        sqlite3.connect(self.store_path).close()
        self.ledger = ledger_module.Ledger(self.root / "ledger.sqlite")
        self.scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
        self.now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)

    def build_app(self, *, max_calls=8, max_chars=24000):
        self.ledger.open_question(
            "q-1", KEY, self.scope, max_calls, max_chars, 60, self.now,
        )
        return server_mcp.build_app(
            self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
        )


class AuthenticationTests(ServerTestCase):
    async def test_missing_or_invalid_bearer_token_is_401_for_listing_and_calls(self):
        app = self.build_app()
        with RunningApp(app) as url:
            for method in ("tools/list", "tools/call"):
                for token in (None, "wrong-token", ""):
                    with self.subTest(method=method, token=token):
                        response = await raw_rpc(url, method, token=token, arguments=FACT_ARGUMENTS)
                        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.ledger.entries("q-1"), [])

    async def test_missing_unknown_expired_and_closed_keys_are_403_for_listing_and_calls(self):
        app = self.build_app()
        self.ledger.open_question("q-expired", "expired", self.scope, 2, 100, 5, self.now)
        self.ledger.open_question("q-closed", "closed", self.scope, 2, 100, 60, self.now)
        self.ledger.close("q-closed", self.now)
        with RunningApp(app) as url:
            for key in (None, "unknown"):
                for method in ("tools/list", "tools/call"):
                    with self.subTest(key=key, method=method):
                        response = await raw_rpc(url, method, key=key, arguments=FACT_ARGUMENTS)
                        self.assertEqual(response.status_code, 403)
            self.now = self.now + timedelta(seconds=6)
            for key in ("expired", "closed"):
                for method in ("tools/list", "tools/call"):
                    with self.subTest(key=key, method=method):
                        response = await raw_rpc(url, method, key=key, arguments=FACT_ARGUMENTS)
                        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.ledger.entries("q-1"), [])
        self.assertEqual(self.ledger.entries("q-expired"), [])
        self.assertEqual(self.ledger.entries("q-closed"), [])


class ListingTests(ServerTestCase):
    async def test_exactly_two_tools_with_the_section_3_6_schemas_and_no_call_charge(self):
        app = self.build_app()
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                listed = await session.list_tools()
        self.assertEqual(len(listed.tools), 2)
        by_name = {tool.name: tool for tool in listed.tools}
        self.assertEqual(set(by_name), {"get_facts", "search_text"})
        facts = by_name["get_facts"].input_schema
        search = by_name["search_text"].input_schema

        self.assertEqual(facts["type"], "object")
        self.assertEqual(set(facts["properties"]), {"tickers", "metric", "span", "period_end"})
        self.assertEqual(set(facts["required"]), {"tickers", "metric", "span"})
        self.assertIs(facts["additionalProperties"], False)
        self.assertIsNone(facts["properties"]["period_end"]["default"])
        self.assertEqual(facts["properties"]["span"].get("enum"), ["year", "quarter"])
        self.assertEqual(search["type"], "object")
        self.assertEqual(set(search["properties"]), {"query", "tickers", "k"})
        self.assertEqual(set(search["required"]), {"query", "tickers"})
        self.assertIs(search["additionalProperties"], False)
        self.assertEqual(search["properties"]["k"]["default"], 5)

        for schema in (facts, search):
            ticker_schema = schema["properties"]["tickers"]
            self.assertEqual(ticker_schema["type"], "array")
            self.assertEqual(ticker_schema["items"], {"type": "string"})
            self.assertEqual((ticker_schema["minItems"], ticker_schema["maxItems"]), (1, 20))
        self.assertEqual(facts["properties"]["metric"]["type"], "string")
        self.assertEqual(search["properties"]["query"]["type"], "string")
        self.assertEqual(search["properties"]["query"]["minLength"], 1)
        self.assertEqual(search["properties"]["query"]["maxLength"], 200)
        self.assertEqual(search["properties"]["k"]["type"], "integer")
        self.assertEqual(search["properties"]["k"]["minimum"], 1)
        self.assertEqual(search["properties"]["k"]["maximum"], 10)

        checker = jsonschema.FormatChecker()
        valid = {
            "get_facts": [
                FACT_ARGUMENTS,
                dict(FACT_ARGUMENTS, period_end=None),
                dict(FACT_ARGUMENTS, period_end="2026-01-25"),
            ],
            "search_text": [
                {"query": "export", "tickers": ["NVDA"]},
                {"query": "x" * 200, "tickers": ["NVDA"], "k": 10},
            ],
        }
        invalid = {
            "get_facts": [
                {}, {"tickers": ["NVDA"]}, dict(FACT_ARGUMENTS, extra=True),
                dict(FACT_ARGUMENTS, tickers=[]),
                dict(FACT_ARGUMENTS, tickers=["NVDA"] * 21),
                dict(FACT_ARGUMENTS, tickers="NVDA"),
                dict(FACT_ARGUMENTS, tickers=[1]),
                dict(FACT_ARGUMENTS, metric=1),
                dict(FACT_ARGUMENTS, span="month"),
                dict(FACT_ARGUMENTS, period_end=1),
                dict(FACT_ARGUMENTS, period_end="2026-1-25"),
                dict(FACT_ARGUMENTS, period_end="2026-01-25T00:00:00Z"),
            ],
            "search_text": [
                {}, {"query": "export"}, {"query": "export", "tickers": ["NVDA"], "extra": 1},
                {"query": "", "tickers": ["NVDA"]},
                {"query": "x" * 201, "tickers": ["NVDA"]},
                {"query": 1, "tickers": ["NVDA"]},
                {"query": "export", "tickers": ["NVDA"], "k": 0},
                {"query": "export", "tickers": ["NVDA"], "k": 11},
                # k = 1.0 is not listed: JSON Schema counts it as an integer, so no published
                # schema can refuse it. tools.call refuses a float k (tests/filingqa/tools).
                {"query": "export", "tickers": ["NVDA"], "k": True},
            ],
        }
        for name, schema in (("get_facts", facts), ("search_text", search)):
            validator = jsonschema.Draft202012Validator(schema, format_checker=checker)
            for arguments in valid[name]:
                with self.subTest(tool=name, valid=arguments):
                    self.assertEqual(list(validator.iter_errors(arguments)), [])
            for arguments in invalid[name]:
                with self.subTest(tool=name, invalid=arguments):
                    self.assertTrue(list(validator.iter_errors(arguments)))
        self.assertEqual(self.ledger.entries("q-1"), [])


class CallTests(ServerTestCase):
    async def test_call_uses_scope_and_allowance_commits_then_returns_exactly_one_payload_text(self):
        seen = {}

        def fake_call(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000):
            seen.update(
                scope=scope, tool=tool, arguments=arguments, call_id=call_id,
                max_items=max_items, max_chars=max_chars,
            )
            return json.loads(json.dumps(RESULT))

        with mock.patch.object(tools, "call", side_effect=fake_call):
            app = self.build_app(max_chars=5000)
            # What the ledger held when the first body bytes of each tools/call response were
            # sent. It is gathered in the server and asserted in the test below: an assertion
            # raised inside the server would only be logged there.
            ledger_when_sent = []

            async def audited_app(scope, receive, send):
                methods = []
                answered = False

                async def audited_receive():
                    message = await receive()
                    if message["type"] == "http.request":
                        try:
                            methods.append(json.loads(message.get("body", b"")).get("method"))
                        except (ValueError, AttributeError):
                            pass
                    return message

                async def audited_send(message):
                    nonlocal answered
                    if message["type"] == "http.response.body" and "tools/call" in methods and not answered:
                        answered = True
                        ledger_when_sent.append(
                            [entry["disposition"] for entry in self.ledger.entries("q-1")]
                        )
                    await send(message)

                await app(scope, audited_receive, audited_send)

            with RunningApp(audited_app) as url:
                async with mcp_session(url) as session:
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        self.assertEqual(ledger_when_sent, [["served"]])

        self.assertFalse(response.is_error)
        self.assertEqual(len(response.content), 1)
        self.assertEqual(response.content[0].type, "text")
        call_id = seen["call_id"]
        expected = tools.payload(call_id, "get_facts", RESULT).decode()
        self.assertEqual(response.content[0].text, expected)
        self.assertEqual(seen, {
            "scope": self.scope, "tool": "get_facts", "arguments": FACT_ARGUMENTS,
            "call_id": call_id, "max_items": 10, "max_chars": 5000,
        })
        entries = self.ledger.entries("q-1")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["call_id"], call_id)
        self.assertEqual(entries[0]["disposition"], "served")
        self.assertEqual(entries[0]["payload"], expected)
        self.assertEqual(entries[0]["payload_sha256"], hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(entries[0]["handles"], [RESULT["items"][0]["handle"]])
        self.assertEqual(
            entries[0]["store_sha256"], hashlib.sha256(self.store_path.read_bytes()).hexdigest(),
        )

    async def test_tool_error_has_exact_canonical_shape_and_is_recorded_as_error(self):
        def fail(*args, **kwargs):
            raise tools.ToolError("unknown_metric", "Unknown metric: nope")

        with mock.patch.object(tools, "call", side_effect=fail):
            app = self.build_app()
            with RunningApp(app) as url:
                async with mcp_session(url) as session:
                    response = await session.call_tool(
                        "get_facts", dict(FACT_ARGUMENTS, metric="nope"),
                    )

        self.assertTrue(response.is_error)
        self.assertEqual(len(response.content), 1)
        self.assertEqual(response.content[0].type, "text")
        entry = self.ledger.entries("q-1")[0]
        expected = json.dumps({
            "v": 1, "call_id": entry["call_id"],
            "error": {"code": "unknown_metric", "message": "Unknown metric: nope"},
        }, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(response.content[0].text, expected)
        self.assertEqual(entry["disposition"], "error")
        self.assertEqual(entry["payload"], expected)
        self.assertEqual(entry["payload_sha256"], hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(entry["handles"], [])

    async def test_spent_budget_gives_403_for_listing_and_fixed_tool_error_without_a_new_entry(self):
        with mock.patch.object(tools, "call", return_value={"items": [], "left_out": None}):
            app = self.build_app(max_calls=1, max_chars=6000)
            with RunningApp(app) as url:
                async with mcp_session(url) as session:
                    # List while the key is live: the mcp client otherwise lists the tools by
                    # itself after the first successful call, when listing is already 403.
                    await session.list_tools()
                    first = await session.call_tool("get_facts", FACT_ARGUMENTS)
                    self.assertFalse(first.is_error)
                    listing = await raw_rpc(url, "tools/list")
                    self.assertEqual(listing.status_code, 403)
                    second = await session.call_tool("get_facts", FACT_ARGUMENTS)

        self.assertTrue(second.is_error)
        self.assertEqual(len(second.content), 1)
        self.assertEqual(second.content[0].type, "text")
        self.assertEqual(second.content[0].text, '{"v":1,"error":{"code":"budget_spent"}}')
        self.assertEqual(len(self.ledger.entries("q-1")), 1)
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.admit(KEY, "get_facts", FACT_ARGUMENTS, self.now)
        self.assertEqual(caught.exception.reason, "budget_spent")


class EveryMessageTests(ServerTestCase):
    """G2: the token and the key are required on every message, not only on the two tool methods."""

    METHODS = ("initialize", "ping", "notifications/initialized", "resources/list", "tools/list", "tools/call")

    async def send(self, url, method, *, verb="POST", token=TOKEN, key=KEY):
        headers = {"Accept": "application/json, text/event-stream"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if key is not None:
            headers["X-Request-Key"] = key
        async with httpx2.AsyncClient() as client:
            if verb != "POST":
                return await client.request(verb, url, headers=headers)
            return await client.post(url, headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": method,
                "params": {"name": "get_facts", "arguments": FACT_ARGUMENTS},
            })

    async def test_any_message_without_a_valid_token_is_401(self):
        app = self.build_app()
        with RunningApp(app) as url:
            for token in (None, "wrong-token", TOKEN + "x", TOKEN[:-1]):
                for method in self.METHODS:
                    with self.subTest(method=method, token=token):
                        response = await self.send(url, method, token=token)
                        self.assertEqual(response.status_code, 401)
                for verb in ("GET", "DELETE"):
                    with self.subTest(verb=verb, token=token):
                        response = await self.send(url, None, verb=verb, token=token)
                        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.ledger.entries("q-1"), [])

    async def test_any_message_without_a_live_key_is_403(self):
        app = self.build_app()
        self.ledger.open_question("q-closed", "closed", self.scope, 2, 100, 60, self.now)
        self.ledger.close("q-closed", self.now)
        with RunningApp(app) as url:
            for key in (None, "unknown", "closed", KEY + "x"):
                for method in self.METHODS:
                    with self.subTest(method=method, key=key):
                        response = await self.send(url, method, key=key)
                        self.assertEqual(response.status_code, 403)
                for verb in ("GET", "DELETE"):
                    with self.subTest(verb=verb, key=key):
                        response = await self.send(url, None, verb=verb, key=key)
                        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.ledger.entries("q-1"), [])
        self.assertEqual(self.ledger.entries("q-closed"), [])

    async def test_a_key_is_refused_once_it_has_expired(self):
        app = self.build_app()
        with RunningApp(app) as url:
            self.assertNotIn((await self.send(url, "tools/list")).status_code, (401, 403))
            self.now = self.now + timedelta(seconds=61)
            for method in self.METHODS:
                with self.subTest(method=method):
                    self.assertEqual((await self.send(url, method)).status_code, 403)


class CommitBeforeSendTests(ServerTestCase):
    """G4: the entry is committed before the result is sent; if it cannot be written the call fails."""

    async def call_with_failing_record(self, error):
        sent = []

        def fail(*args, **kwargs):
            raise error

        with mock.patch.object(tools, "call", return_value=json.loads(json.dumps(RESULT))):
            app = self.build_app()

            async def watching_app(scope, receive, send):
                async def watching_send(message):
                    if message["type"] == "http.response.body":
                        sent.append(bytes(message.get("body", b"")))
                    await send(message)

                await app(scope, receive, watching_send)

            with RunningApp(watching_app) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    with mock.patch.object(self.ledger, "record", side_effect=fail), \
                            mock.patch.object(ledger_module.Ledger, "record", side_effect=fail):
                        try:
                            result = await session.call_tool("get_facts", FACT_ARGUMENTS)
                        except Exception as raised:  # noqa: BLE001 - a protocol error is a failed call
                            result = raised
        return result, b"".join(sent)

    async def test_a_result_is_not_returned_when_its_entry_cannot_be_written(self):
        handle = RESULT["items"][0]["handle"]
        for error in (sqlite3.OperationalError("database is locked"), OSError("disk full"),
                      RuntimeError("ledger unavailable")):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                logging.disable(logging.CRITICAL)  # the server logs the failure it is made to have
                try:
                    result, wire = await self.call_with_failing_record(error)
                finally:
                    logging.disable(logging.NOTSET)
                if not isinstance(result, Exception):
                    self.assertTrue(result.is_error)
                    self.assertNotIn(handle, "".join(getattr(item, "text", "") for item in result.content))
                self.assertNotIn(handle.encode(), wire)
                entries = self.ledger.entries("q-1")
                self.assertEqual([entry["disposition"] for entry in entries if entry["disposition"] == "served"], [])


if __name__ == "__main__":
    unittest.main()
