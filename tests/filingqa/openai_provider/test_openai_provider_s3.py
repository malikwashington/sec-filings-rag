"""S3 atoms OA1 to OA5: the live provider adapter, filingqa/openai_provider.py.

Written from design-v1-s3.md part A (A2 the adapter, A3 normalise, A4 the kinds,
A6 the strict schema, A7 usage and cost, A9 the key) before the module exists.
No test here reaches the provider: the adapter is given a fake transport, and
post_json is run against a server bound on 127.0.0.1. Every key is made up.
"""
import ast
import contextlib
import copy
import hashlib
import importlib
import inspect
import io
import json
import logging
import os
import socket
import sqlite3
from contextlib import closing
import sys
import tempfile
import threading
import traceback
import unittest
import urllib.error
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical, check, receipt, record, search, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing, serve_asgi  # noqa: E402

KEY = "sk-made-up-0123456789abcdef-not-a-real-key"
ENV_KEY = "sk-made-up-from-the-environment-fedcba9876543210"
MODEL = "gpt-6.2-sol"
URL = "https://api.openai.com/v1/responses"
MCP_URL = "https://made-up-words.trycloudflare.com/mcp"
TOKEN = "made-up-bearer-token"
REQUEST_KEY = "made-up-question-key"
MIB8 = 8 * 1024 * 1024

SOL = {"input": "2.00", "cached_input": "0.10", "output": "10.00"}
PRICES = {
    "gpt-6.2-astra": {"input": "8.00", "cached_input": "0.40", "output": "40.00",
                      "read": "2026-12-01", "source": "https://developers.openai.com/api/docs/pricing"},
    "gpt-6.2-sol": {**SOL, "read": "2026-12-01", "source": "https://developers.openai.com/api/docs/pricing"},
}

# A7's sample, as the provider reports it and as the record holds it.
RAW_USAGE = {
    "input_tokens": 18240, "input_tokens_details": {"cached_tokens": 6000},
    "output_tokens": 2310, "output_tokens_details": {"reasoning_tokens": 1200},
    "total_tokens": 20550,
}
COUNTS = {"input_tokens": 18240, "cached_tokens": 6000, "output_tokens": 2310,
          "reasoning_tokens": 1200, "total_tokens": 20550}
COSTED = {**COUNTS, "price_per_million": dict(SOL), "cost_usd": "0.048180"}

# A6, written out.
STRICT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["sections", "not_found"],
    "properties": {
        "sections": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["kind", "blocks"],
            "properties": {
                "kind": {"type": "string", "enum": ["summary", "figures", "discussion", "comparison"]},
                "blocks": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["type", "parts"],
                    "properties": {
                        "type": {"type": "string", "enum": ["claim"]},
                        "parts": {"type": "array", "items": {"anyOf": [
                            {"type": "object", "additionalProperties": False, "required": ["text"],
                             "properties": {"text": {"type": "string"}}},
                            {"type": "object", "additionalProperties": False, "required": ["ref"],
                             "properties": {"ref": {"type": "string"}}},
                            {"type": "object", "additionalProperties": False, "required": ["ref", "start", "end"],
                             "properties": {"ref": {"type": "string"}, "start": {"type": "integer"},
                                            "end": {"type": "integer"}}}]}}}}}}}},
        "not_found": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["reason", "subject"],
            "properties": {
                "reason": {"type": "string", "enum": ["no evidence served", "company not in corpus",
                                                      "period not covered", "metric not available"]},
                "subject": {"type": "string"}}}}}}

# A2 with rulings I.13.5 and I.15.1: what the adapter adds when the caller gives no extra.
DEFAULT_EXTRA = {"parallel_tool_calls": False, "max_output_tokens": 8000, "reasoning": {"effort": "medium"}}

REPLY = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]}


def module():
    """The module under test, imported when a test runs so that a missing module fails each test by name."""
    return importlib.import_module("filingqa.openai_provider")


def message(reply=REPLY):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": json.dumps(reply), "annotations": []}]}


def payload_text(call_id="call-1", handle="F-0123456789abcdef"):
    return json.dumps({"v": 1, "call_id": call_id, "items": [{"kind": "evidence", "handle": handle, "value": "120"}]})


def guide_call(output=..., **changes):
    """An mcp_call item as the provider's guide shows it: no status (provider-facts-s0.md, "A sample response")."""
    item = {
        "id": "mcp_68a6102d8948819c9b1490d36d5ffa4a0679e572a900e618", "type": "mcp_call",
        "approval_request_id": None, "arguments": "{\"tickers\":[\"NVDA\"],\"metric\":\"revenue\",\"span\":\"year\"}",
        "error": None, "name": "get_facts",
        "output": payload_text() if output is ... else output, "server_label": "filings",
    }
    item.update(changes)
    return item


def list_item(error=None):
    return {"id": "mcpl_1", "type": "mcp_list_tools", "server_label": "filings", "error": error,
            "tools": [{"name": "get_facts", "description": "figures", "input_schema": {"type": "object"}}]}


def live_body(output=..., **changes):
    body = {"id": "resp_1", "object": "response", "status": "completed", "error": None, "model": MODEL,
            # A copy, so that an expected value built from the same items cannot be changed by the code under test.
            "output": [list_item(), guide_call(), message()] if output is ... else copy.deepcopy(output),
            "usage": copy.deepcopy(RAW_USAGE)}
    body.update(changes)
    return body


def as_bytes(body):
    return json.dumps(body).encode("utf-8")


def request_from_ask(schema=None, model=None, instructions="Fetch before you claim."):
    """The request exactly as ask.ask builds it for the provider."""
    return ask_module.build_request(
        "What was NVIDIA revenue?", instructions, MCP_URL, TOKEN, REQUEST_KEY,
        ["get_facts", "search_text"], STRICT_SCHEMA if schema is None else schema, model=model)


class FakeTransport:
    """Stands in for post_json. Answers in turn from `answers`; an exception instance is raised."""

    def __init__(self, *answers):
        self.answers = list(answers) or [(200, as_bytes(live_body()))]
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def provider(transport=None, key=KEY, model=MODEL, **options):
    return module().OpenAIProvider(key, model, transport=FakeTransport() if transport is None else transport, **options)


def kind_of(test, call, *arguments):
    """Run `call`, which must raise ProviderError; return the error."""
    with test.assertRaises(module().ProviderError) as caught:
        call(*arguments)
    return caught.exception


@contextlib.contextmanager
def everything_written():
    """Collect stderr, stdout and every log record made inside the block, as one text."""
    seen = io.StringIO()

    class Collect(logging.Handler):
        def emit(self, entry):
            seen.write(f"{entry.getMessage()} {entry.args!r} {entry.__dict__!r}\n")

    handler = Collect(level=logging.NOTSET)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.NOTSET)
    try:
        with contextlib.redirect_stderr(seen), contextlib.redirect_stdout(seen):
            yield seen
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def error_texts(error):
    """Every text an exception shows: itself, its traceback as printed, and the chain a traceback would print."""
    texts, seen = ["".join(traceback.format_exception(error))], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        texts += [str(error), repr(error), repr(error.args), repr(getattr(error, "__dict__", {}))]
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "\n".join(texts)


# --------------------------------------------------------------------------- OA1


class ProviderErrorTests(unittest.TestCase):
    def test_it_is_an_exception_that_carries_its_kind(self):
        error = module().ProviderError("timeout")
        self.assertIsInstance(error, Exception)
        self.assertEqual(error.kind, "timeout")

    def test_the_message_is_optional_and_empty_by_default(self):
        parameters = inspect.signature(module().ProviderError).parameters
        self.assertEqual(list(parameters), ["kind", "message"])
        self.assertIs(parameters["kind"].default, inspect.Parameter.empty)
        self.assertEqual(parameters["message"].default, "")
        self.assertEqual(module().ProviderError("http_400", "the schema was refused").kind, "http_400")
        self.assertEqual(module().ProviderError(kind="refusal", message="").kind, "refusal")

    def test_ask_would_record_it_as_a_provider_error_and_not_let_it_pass(self):
        # ask maps any Exception from the provider to provider_error (A1); a BaseException would escape it.
        self.assertTrue(issubclass(module().ProviderError, Exception))


class Loopback:
    """A server on 127.0.0.1 that answers each POST from `plan` and keeps what it received."""

    def __init__(self, test, plan):
        self.received = []
        self.streamed = 0
        self.stream_done = threading.Event()
        self.hold = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                owner.received.append({"method": self.command, "path": self.path,
                                       "headers": {name.lower(): value for name, value in self.headers.items()},
                                       "body": self.rfile.read(length)})
                status, headers, body = plan(self.path)
                if status is None:          # no answer: the caller's own timeout must end the call first
                    owner.hold.wait(2)
                    self.close_connection = True
                    return
                if isinstance(body, int):   # a body of that many bytes with no stated length, ended by closing
                    self.protocol_version = "HTTP/1.0"
                    self.send_response(status)
                    self.end_headers()
                    self.close_connection = True
                    chunk = b"x" * 65536
                    try:
                        while owner.streamed < body:
                            piece = chunk[:body - owner.streamed]
                            self.wfile.write(piece)
                            owner.streamed += len(piece)
                    except OSError:
                        pass                # the caller stopped reading and closed
                    owner.stream_done.set()
                    return
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            do_POST = do_GET = do_PUT = answer

            def log_message(self, *arguments):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def stop():
            self.hold.set()
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)

        test.addCleanup(stop)


class PostJsonTests(unittest.TestCase):
    HEADERS = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}

    def post(self, server, path="/v1/responses", body=b'{"input":"q"}', timeout=5.0):
        return module().post_json(server.url + path, self.HEADERS, body, timeout)

    def test_the_parameters_are_url_headers_body_timeout(self):
        self.assertEqual(list(inspect.signature(module().post_json).parameters), ["url", "headers", "body", "timeout"])

    def test_one_post_carries_the_body_and_the_headers_and_returns_status_and_bytes(self):
        server = Loopback(self, lambda path: (200, {"Content-Type": "application/json"}, b'{"output":[]}'))
        body = canonical({"input": "é ✓", "store": False})
        with everything_written() as written:
            result = self.post(server, body=body)
        self.assertNotIn(KEY, written.getvalue(), "the transport writes or logs no header")
        self.assertEqual(result, (200, b'{"output":[]}'))
        self.assertIs(type(result), tuple)
        self.assertIs(type(result[0]), int)
        self.assertIs(type(result[1]), bytes)
        self.assertEqual(len(server.received), 1)
        sent = server.received[0]
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(sent["path"], "/v1/responses")
        self.assertEqual(sent["body"], body)
        self.assertEqual(sent["headers"]["authorization"], f"Bearer {KEY}")
        self.assertEqual(sent["headers"]["content-type"], "application/json")

    def test_any_http_status_is_returned_with_its_body_and_not_raised(self):
        for status in (201, 400, 401, 403, 404, 429, 500, 502, 503):
            with self.subTest(status=status):
                text = json.dumps({"error": {"message": f"status {status}"}}).encode()
                server = Loopback(self, lambda path, status=status, text=text: (status, {}, text))
                self.assertEqual(self.post(server), (status, text))
                self.assertEqual(len(server.received), 1, "an error status is not tried again")

    def test_a_redirect_is_returned_as_its_status_and_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                def plan(path, status=status):
                    if path == "/v1/responses":
                        return status, {"Location": "/elsewhere"}, b"moved"
                    return 200, {}, b'{"followed":true}'
                server = Loopback(self, plan)
                self.assertEqual(self.post(server), (status, b"moved"))
                self.assertEqual([item["path"] for item in server.received], ["/v1/responses"])

    def test_a_redirect_to_another_origin_is_not_followed_and_the_key_does_not_travel(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                other = Loopback(self, lambda path: (200, {}, b'{"followed":true}'))
                server = Loopback(self, lambda path, status=status, other=other: (
                    status, {"Location": other.url + "/v1/responses"}, b"moved"))
                self.assertEqual(self.post(server), (status, b"moved"))
                self.assertEqual(len(server.received), 1)
                self.assertEqual(other.received, [], "the request, with its Authorization header, went to another origin")

    def test_no_answer_inside_the_timeout_raises_timeout_error_after_one_request(self):
        server = Loopback(self, lambda path: (None, {}, b""))
        with self.assertRaises(TimeoutError):
            self.post(server, timeout=0.3)
        server.hold.set()
        self.assertEqual(len(server.received), 1)

    def test_a_refused_connection_raises_an_os_error_that_is_not_a_timeout(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(OSError) as caught:
            module().post_json(f"http://127.0.0.1:{port}/v1/responses", self.HEADERS, b"{}", 5.0)
        self.assertNotIsInstance(caught.exception, TimeoutError)

    def test_a_body_of_exactly_eight_mebibytes_is_returned_whole(self):
        big = b"x" * MIB8
        server = Loopback(self, lambda path: (200, {}, big))
        status, body = self.post(server, timeout=30.0)
        self.assertEqual(status, 200)
        self.assertEqual(len(body), MIB8)
        self.assertEqual(hashlib.sha256(body).digest(), hashlib.sha256(big).digest())

    def test_a_body_one_byte_over_eight_mebibytes_is_response_too_large(self):
        for status in (200, 500):
            with self.subTest(status=status):
                server = Loopback(self, lambda path, status=status: (status, {}, b"x" * (MIB8 + 1)))
                with self.assertRaises(OSError) as caught:
                    self.post(server, timeout=30.0)
                self.assertEqual(str(caught.exception), "response too large")
                self.assertNotIsInstance(caught.exception, TimeoutError)

    def test_a_body_of_unknown_length_is_not_read_beyond_the_limit(self):
        # "It reads at most 8 MiB of body": the server offers 256 MiB with no Content-Length.
        offered = 256 * 1024 * 1024
        server = Loopback(self, lambda path: (200, {}, offered))
        with self.assertRaises(OSError) as caught:
            self.post(server, timeout=30.0)
        self.assertEqual(str(caught.exception), "response too large")
        # What the server managed to write is the limit plus what the sockets buffer, not the whole body.
        self.assertLess(server.streamed, MIB8 + 64 * 1024 * 1024)

    def test_a_body_of_unknown_length_that_ends_at_eight_mebibytes_is_returned_whole(self):
        server = Loopback(self, lambda path: (200, {}, MIB8))
        status, body = self.post(server, timeout=30.0)
        self.assertEqual((status, len(body)), (200, MIB8))
        self.assertEqual(body, b"x" * MIB8)
        short = Loopback(self, lambda path: (500, {}, 70000))
        self.assertEqual(self.post(short, timeout=30.0), (500, b"x" * 70000))

    def test_the_module_imports_only_the_standard_library_and_this_package(self):
        # Finding 10: no SDK and no new dependency; post_json "uses urllib.request only".
        path = ROOT / "filingqa" / "openai_provider.py"
        self.assertTrue(path.is_file(), "filingqa/openai_provider.py does not exist")
        names = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names.add("filingqa" if node.level else (node.module or "").split(".")[0])
        self.assertEqual(sorted(names - set(sys.stdlib_module_names) - {"filingqa"}), [])
        self.assertIn("urllib", names)


# --------------------------------------------------------------------------- OA2


class UsageAndCostTests(unittest.TestCase):
    def cost(self, usage, price=SOL):
        return module().usage_and_cost(usage, price)

    def test_the_sample_of_a7_gives_exactly_the_object_of_a7(self):
        self.assertEqual(self.cost(copy.deepcopy(RAW_USAGE)), COSTED)

    def test_without_a_price_only_the_five_counts_are_kept(self):
        self.assertEqual(self.cost(copy.deepcopy(RAW_USAGE), None), COUNTS)

    def test_a_usage_that_is_not_an_object_is_none(self):
        for usage in (None, [], [RAW_USAGE], "usage", 7, 1.5, True, json.dumps(RAW_USAGE)):
            with self.subTest(usage=usage):
                self.assertIsNone(self.cost(usage))
                self.assertIsNone(self.cost(usage, None))

    def test_an_empty_usage_is_an_empty_object_and_not_none(self):
        self.assertEqual(self.cost({}), {})
        self.assertEqual(self.cost({}, None), {})

    def test_every_other_key_of_the_provider_is_dropped(self):
        usage = {**copy.deepcopy(RAW_USAGE), "service_tier": "default", "cost_usd": "9.99",
                 "price_per_million": {"input": "0"}, "cached_tokens": 1, "reasoning_tokens": 2}
        usage["input_tokens_details"]["audio_tokens"] = 4
        self.assertEqual(self.cost(usage, None), COUNTS)
        self.assertEqual(self.cost(usage), COSTED)

    def test_a_count_is_kept_only_when_it_is_an_int_of_zero_or_more(self):
        bad = (True, False, 1.0, 12.5, float("nan"), float("inf"), float("-inf"), "12", "", None, -1,
               -10**9, [1], {"n": 1}, Decimal(3))
        for name in ("input_tokens", "output_tokens", "total_tokens"):
            for value in bad:
                with self.subTest(name=name, value=value):
                    usage = {**copy.deepcopy(RAW_USAGE), name: value}
                    self.assertEqual(self.cost(usage, None), {k: v for k, v in COUNTS.items() if k != name})
        for outer, name in (("input_tokens_details", "cached_tokens"), ("output_tokens_details", "reasoning_tokens")):
            for value in bad:
                with self.subTest(name=name, value=value):
                    usage = {**copy.deepcopy(RAW_USAGE), outer: {name: value}}
                    self.assertEqual(self.cost(usage, None), {k: v for k, v in COUNTS.items() if k != name})

    def test_zero_is_a_count_and_is_kept(self):
        usage = {"input_tokens": 0, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 0,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 0}
        self.assertEqual(self.cost(usage, None), {"input_tokens": 0, "cached_tokens": 0, "output_tokens": 0,
                                                  "reasoning_tokens": 0, "total_tokens": 0})
        self.assertEqual(self.cost(usage)["cost_usd"], "0.000000")

    def test_a_details_value_that_is_not_an_object_drops_its_count_and_raises_nothing(self):
        for details in (None, [], "6000", 6000, [{"cached_tokens": 6000}]):
            with self.subTest(details=details):
                usage = {**copy.deepcopy(RAW_USAGE), "input_tokens_details": details, "output_tokens_details": details}
                self.assertEqual(self.cost(usage, None),
                                 {"input_tokens": 18240, "output_tokens": 2310, "total_tokens": 20550})

    def test_the_two_detail_counts_are_read_from_their_own_objects_only(self):
        usage = {"input_tokens": 10, "output_tokens": 5,
                 "input_tokens_details": {"reasoning_tokens": 3}, "output_tokens_details": {"cached_tokens": 4}}
        self.assertEqual(self.cost(usage, None), {"input_tokens": 10, "output_tokens": 5})

    def test_no_cost_without_a_kept_input_count_or_without_a_kept_output_count(self):
        for name in ("input_tokens", "output_tokens"):
            for value in ("absent", None, -1, 2.0, True, "5"):
                with self.subTest(name=name, value=value):
                    usage = copy.deepcopy(RAW_USAGE)
                    if value == "absent":
                        del usage[name]
                    else:
                        usage[name] = value
                    result = self.cost(usage)
                    self.assertNotIn("cost_usd", result)
                    self.assertNotIn("price_per_million", result)
                    self.assertEqual(result, {k: v for k, v in COUNTS.items() if k != name})

    def test_the_cost_needs_neither_the_total_nor_the_detail_counts(self):
        result = self.cost({"input_tokens": 1000000, "output_tokens": 1000000})
        self.assertEqual(result, {"input_tokens": 1000000, "output_tokens": 1000000,
                                  "price_per_million": dict(SOL), "cost_usd": "12.000000"})

    def test_cached_tokens_are_charged_at_the_cached_price_and_the_rest_at_the_input_price(self):
        def priced(cached):
            return self.cost({"input_tokens": 1000000, "output_tokens": 0,
                              "input_tokens_details": {"cached_tokens": cached}})["cost_usd"]
        self.assertEqual(priced(0), "2.000000")
        self.assertEqual(priced(250000), "1.525000")       # 750,000 at 2.00 and 250,000 at 0.10
        self.assertEqual(priced(1000000), "0.100000")

    def test_cached_is_nought_when_its_count_was_not_kept(self):
        for cached in (-5, 2.5, "6000", True, None):
            with self.subTest(cached=cached):
                result = self.cost({"input_tokens": 1000000, "output_tokens": 0,
                                    "input_tokens_details": {"cached_tokens": cached}})
                self.assertEqual(result["cost_usd"], "2.000000")
                self.assertNotIn("cached_tokens", result)

    def test_cached_is_capped_at_the_input_count_for_the_cost(self):
        at_cap = self.cost({"input_tokens": 1000, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 1000}})
        over = self.cost({"input_tokens": 1000, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 5000}})
        self.assertEqual(at_cap["cost_usd"], "0.000100")
        self.assertEqual(over["cost_usd"], "0.000100")      # not 5,000 cached and minus 4,000 at the input price
        # A7 caps the count for the cost only: the count kept is the count reported.
        self.assertEqual(over["cached_tokens"], 5000)
        self.assertEqual(over["input_tokens"], 1000)

    def test_reasoning_and_total_counts_do_not_enter_the_cost(self):
        plain = self.cost({"input_tokens": 500, "output_tokens": 700})["cost_usd"]
        loaded = self.cost({"input_tokens": 500, "output_tokens": 700, "total_tokens": 999999,
                            "output_tokens_details": {"reasoning_tokens": 600}})["cost_usd"]
        self.assertEqual(plain, "0.008000")
        self.assertEqual(loaded, "0.008000")

    def test_the_cost_is_rounded_half_even_at_the_sixth_place(self):
        half = {"input": "0.5", "cached_input": "0", "output": "0"}     # one token is 0.0000005 dollars
        for tokens, expected in ((1, "0.000000"), (3, "0.000002"), (5, "0.000002"), (7, "0.000004"),
                                 (2, "0.000001"), (0, "0.000000")):
            with self.subTest(tokens=tokens):
                self.assertEqual(self.cost({"input_tokens": tokens, "output_tokens": 0}, half)["cost_usd"], expected)

    def test_the_cost_is_rounded_to_the_nearest_and_not_cut_or_raised(self):
        price = {"input": "0.10", "cached_input": "0.01", "output": "0.50"}      # gpt-6-luna
        self.assertEqual(self.cost({"input_tokens": 4, "output_tokens": 0}, price)["cost_usd"], "0.000000")   # 0.0000004
        self.assertEqual(self.cost({"input_tokens": 6, "output_tokens": 0}, price)["cost_usd"], "0.000001")   # 0.0000006
        self.assertEqual(self.cost({"input_tokens": 0, "output_tokens": 3}, price)["cost_usd"], "0.000002")   # 0.0000015
        self.assertEqual(self.cost({"input_tokens": 0, "output_tokens": 1}, price)["cost_usd"], "0.000000")   # 0.0000005

    def test_the_arithmetic_is_exact_decimal_where_binary_floats_go_wrong(self):
        # 0.07 dollars a million: 15 tokens are exactly 0.00000105 (float product: 1.0500000000000001),
        # and a third price whose float sum drifts over a large count.
        self.assertEqual(self.cost({"input_tokens": 50, "output_tokens": 0},
                                   {"input": "0.07", "cached_input": "0", "output": "0"})["cost_usd"], "0.000004")
        self.assertEqual(self.cost({"input_tokens": 150, "output_tokens": 0},
                                   {"input": "0.07", "cached_input": "0", "output": "0"})["cost_usd"], "0.000010")
        self.assertEqual(self.cost({"input_tokens": 3, "output_tokens": 3, "input_tokens_details": {"cached_tokens": 1}},
                                   {"input": "1.1", "cached_input": "0.1", "output": "2.2"})["cost_usd"], "0.000009")
        self.assertEqual(self.cost({"input_tokens": 123456789012345678, "output_tokens": 987654321098765432},
                                   {"input": "0.10", "cached_input": "0.01", "output": "0.50"})["cost_usd"],
                         "506172839450.617284")

    def test_the_cost_is_a_plain_string_with_six_places_and_no_exponent(self):
        cases = (
            ({"input_tokens": 10**12, "output_tokens": 0}, "2000000.000000"),
            ({"input_tokens": 0, "output_tokens": 10**15}, "10000000000.000000"),
            ({"input_tokens": 1, "output_tokens": 0}, "0.000002"),
            ({"input_tokens": 0, "output_tokens": 1}, "0.000010"),
            ({"input_tokens": 0, "output_tokens": 0}, "0.000000"),
        )
        for usage, expected in cases:
            with self.subTest(usage=usage):
                cost = self.cost(usage)["cost_usd"]
                self.assertIs(type(cost), str)
                self.assertEqual(cost, expected)

    def test_price_per_million_is_the_three_prices_as_given_and_nothing_else(self):
        entry = {"input": "2.00", "cached_input": "0.10", "output": "10.00",
                 "read": "2026-12-01", "source": "https://developers.openai.com/api/docs/pricing"}
        result = self.cost({"input_tokens": 1, "output_tokens": 1}, entry)
        self.assertEqual(result["price_per_million"], {"input": "2.00", "cached_input": "0.10", "output": "10.00"})
        for value in result["price_per_million"].values():
            self.assertIs(type(value), str)
        odd = {"input": "2.5000", "cached_input": "0.250", "output": "10"}
        self.assertEqual(self.cost({"input_tokens": 1, "output_tokens": 1}, odd)["price_per_million"], odd)

    def test_the_result_is_strict_json_and_the_arguments_are_left_as_they_were(self):
        usage, price = copy.deepcopy(RAW_USAGE), dict(PRICES[MODEL])
        result = self.cost(usage, price)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertEqual(usage, RAW_USAGE)
        self.assertEqual(price, PRICES[MODEL])
        result["price_per_million"]["input"] = "0"
        self.assertEqual(price["input"], "2.00")

    def test_the_prices_of_a11_give_these_costs_for_the_usage_of_a7(self):
        # A11's ladder on the same usage: 12,240 input, 6,000 cached, 2,310 output. The prices are given
        # here; what the packaged file holds is tested in tests/filingqa/resources.
        ladder = (
            ({"input": "8.00", "cached_input": "0.40", "output": "40.00"}, "0.192720"),
            ({"input": "2.00", "cached_input": "0.10", "output": "10.00"}, "0.048180"),
            ({"input": "1.00", "cached_input": "0.05", "output": "5.00"}, "0.024090"),
            ({"input": "0.10", "cached_input": "0.01", "output": "0.50"}, "0.002439"),
        )
        for price, expected in ladder:
            with self.subTest(price=price):
                entry = {**price, "read": "2026-12-01", "source": "https://developers.openai.com/api/docs/pricing"}
                self.assertEqual(self.cost(copy.deepcopy(RAW_USAGE), entry),
                                 {**COUNTS, "price_per_million": price, "cost_usd": expected})


# --------------------------------------------------------------------------- OA3


class NormaliseTests(unittest.TestCase):
    def kind(self, body):
        return kind_of(self, module().normalise, body).kind

    def test_a_completed_body_gives_exactly_output_and_usage(self):
        result = module().normalise(live_body())
        self.assertEqual(set(result), {"output", "usage"})
        self.assertIsInstance(result["output"], list)
        self.assertEqual(result["usage"], COUNTS)
        self.assertEqual(result["usage"], module().usage_and_cost(copy.deepcopy(RAW_USAGE), None))

    def test_the_parameters_are_body_and_an_optional_price(self):
        # Ruling I.15.2.
        parameters = inspect.signature(module().normalise).parameters
        self.assertEqual(list(parameters), ["body", "price"])
        self.assertIs(parameters["body"].default, inspect.Parameter.empty)
        self.assertIsNone(parameters["price"].default)

    def test_with_a_price_the_usage_carries_the_cost(self):
        self.assertEqual(module().normalise(live_body(), SOL)["usage"], COSTED)
        self.assertEqual(module().normalise(live_body(), price=PRICES[MODEL])["usage"], COSTED)
        self.assertEqual(module().normalise(live_body(), None)["usage"], COUNTS)
        self.assertEqual(set(module().normalise(live_body(), SOL)), {"output", "usage"})
        self.assertIsNone(module().normalise(live_body(usage=None), SOL)["usage"])

    def test_rule_1_a_body_that_is_not_an_object_is_not_json(self):
        for body in (None, [], [live_body()], "text", 5, 1.5, True):
            with self.subTest(body=body):
                self.assertEqual(self.kind(body), "not_json")

    def test_rule_2_an_error_that_is_present_and_not_null_is_error(self):
        for error in ({"message": "server_error", "code": "server_error"}, "boom", {}, 0, False, []):
            with self.subTest(error=error):
                self.assertEqual(self.kind(live_body(error=error)), "error")

    def test_rule_2_a_null_or_absent_error_passes(self):
        body = live_body()
        del body["error"]
        self.assertEqual(set(module().normalise(body)), {"output", "usage"})
        self.assertEqual(set(module().normalise(live_body(error=None))), {"output", "usage"})

    def test_rule_3_a_status_that_is_not_completed_is_incomplete(self):
        for status in ("incomplete", "failed", "in_progress", "queued", "cancelled", "Completed", ""):
            with self.subTest(status=status):
                self.assertEqual(self.kind(live_body(status=status)), "incomplete")

    def test_rule_3_an_absent_or_null_status_passes(self):
        # Ruling I.15.6: null passes rule 3, as it does in rule 2.
        body = live_body()
        del body["status"]
        self.assertEqual(len(module().normalise(body)["output"]), 3)
        self.assertEqual(module().normalise(live_body(status=None)), module().normalise(live_body()))

    def test_rule_4_an_output_that_is_not_a_list_is_no_output(self):
        for output in ("absent", None, {}, {"0": message()}, "text", 3):
            with self.subTest(output=output):
                body = live_body()
                if output == "absent":
                    del body["output"]
                else:
                    body["output"] = output
                self.assertEqual(self.kind(body), "no_output")

    def test_rule_4_an_empty_list_is_an_output(self):
        self.assertEqual(module().normalise(live_body(output=[])), {"output": [], "usage": COUNTS})

    def test_rule_5_a_tool_listing_with_an_error_is_tools_unreachable(self):
        for error in ("401 Unauthorized", "", {"code": 401}):
            for output in ([list_item(error)], [list_item(error), message()], [message(), list_item(error)],
                           [list_item(), guide_call(), list_item(error), message()]):
                with self.subTest(error=error, items=len(output)):
                    self.assertEqual(self.kind(live_body(output=output)), "tools_unreachable")

    def test_rule_5_a_tool_listing_with_a_null_error_passes(self):
        result = module().normalise(live_body(output=[list_item(None), message()]))
        self.assertEqual(result["output"], [list_item(None), message()])

    def test_rule_6_an_approval_request_is_approval_requested(self):
        request = {"id": "mcpr_1", "type": "mcp_approval_request", "arguments": "{}", "name": "get_facts",
                   "server_label": "filings"}
        for output in ([request], [list_item(), request], [list_item(), guide_call(), request, message()]):
            with self.subTest(items=len(output)):
                self.assertEqual(self.kind(live_body(output=output)), "approval_requested")

    def test_rule_7_a_last_message_with_a_refusal_and_no_output_text_is_refusal(self):
        refusal = {"type": "message", "content": [{"type": "refusal", "refusal": "I cannot help with that."}]}
        both = {"type": "message", "content": [{"type": "refusal", "refusal": "no"},
                                               {"type": "output_text", "text": json.dumps(REPLY)}]}
        self.assertEqual(self.kind(live_body(output=[list_item(), refusal])), "refusal")
        self.assertEqual(self.kind(live_body(output=[message(), refusal])), "refusal")
        self.assertEqual(self.kind(live_body(output=[message(), refusal, guide_call()])), "refusal")
        # Not a refusal: the last message also holds text, or the refusal is in an earlier message.
        self.assertEqual(module().normalise(live_body(output=[both]))["output"], [both])
        self.assertEqual(module().normalise(live_body(output=[refusal, message()]))["output"], [refusal, message()])

    def test_the_rules_are_checked_in_their_order(self):
        refusal = {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}
        approval = {"id": "mcpr_1", "type": "mcp_approval_request", "arguments": "{}", "name": "get_facts",
                    "server_label": "filings"}
        everything = [approval, refusal, list_item("unreachable")]
        self.assertEqual(self.kind(live_body(output=everything, error={"message": "x"}, status="incomplete")), "error")
        self.assertEqual(self.kind(live_body(output=everything, status="incomplete")), "incomplete")
        self.assertEqual(self.kind(live_body(output=None, error={"message": "x"})), "error")
        self.assertEqual(self.kind(live_body(output=None, status="failed")), "incomplete")
        self.assertEqual(self.kind(live_body(output=everything)), "tools_unreachable")
        self.assertEqual(self.kind(live_body(output=[refusal, approval])), "approval_requested")
        self.assertEqual(self.kind(live_body(output=[approval, refusal])), "approval_requested")

    def test_rule_8_a_call_with_no_status_is_completed_when_its_error_is_null_and_its_output_a_string(self):
        for changes in ({}, {"status": None}, {"output": ""}):
            with self.subTest(changes=changes):
                item = guide_call(**changes)
                self.assertTrue("status" not in item or item["status"] is None)
                result = module().normalise(live_body(output=[list_item(), item, message()]))
                self.assertEqual(result["output"][1], {**item, "status": "completed"})

    def test_rule_8_a_call_with_no_status_is_failed_otherwise(self):
        error = {"type": "mcp_tool_execution_error", "content": [{"type": "text", "text": "refused"}]}
        cases = (
            {"error": error, "output": None},
            {"error": error},                              # an error beside an output string
            {"error": {"type": "http_error", "code": 401, "message": "Unauthorized"}, "output": None},
            {"output": None},
            {"output": {"v": 1}},
            {"output": 5},
            {"error": "", "output": None},
            {"error": ""},                                 # not null, though falsy, beside an output string
            {"error": {}},
            {"error": 0},
            {"error": False},
            {"status": None, "output": None},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                item = guide_call(**changes)
                result = module().normalise(live_body(output=[item, message()]))
                self.assertEqual(result["output"][0], {**item, "status": "failed"})
        absent = guide_call()
        del absent["output"]
        self.assertEqual(module().normalise(live_body(output=[absent]))["output"], [{**absent, "status": "failed"}])

    def test_a_call_with_no_error_key_is_given_the_key_with_null_before_rule_8(self):
        # Ruling I.15.7.
        def bare(**changes):
            item = guide_call(**changes)
            del item["error"]
            return item
        served, empty, running = bare(), bare(output=None), bare(status="in_progress")
        done, null_status = bare(status="completed"), bare(status=None)
        output = [list_item(), served, empty, running, done, null_status, message()]
        before = copy.deepcopy(output)
        result = module().normalise(live_body(output=output))["output"]
        self.assertEqual(result, [
            list_item(),
            {**served, "error": None, "status": "completed"},
            {**empty, "error": None, "status": "failed"},
            {**running, "error": None},                       # its status is not touched
            {**done, "error": None},
            {**null_status, "error": None, "status": "completed"},
            message(),
        ])
        self.assertEqual(output, before, "the items given are copied, not changed")
        self.assertNotIn("error", output[1])

    def test_only_a_call_is_given_an_error_key(self):
        listing = list_item()
        del listing["error"]
        other = {"id": "fc_1", "type": "function_call", "name": "get_facts", "arguments": "{}"}
        result = module().normalise(live_body(output=[listing, other, message()]))["output"]
        self.assertEqual(result, [listing, other, message()])
        for item in result:
            self.assertNotIn("error", item)

    def test_an_item_that_is_not_an_object_passes_through_unchanged(self):
        # Ruling I.15.8.
        for junk in ("text", 5, None, True, 1.5, ["mcp_call"], [guide_call()]):
            with self.subTest(junk=junk):
                output = [junk, list_item(), guide_call(), junk, message()]
                result = module().normalise(live_body(output=copy.deepcopy(output)))["output"]
                self.assertEqual(result, [junk, list_item(), {**guide_call(), "status": "completed"}, junk, message()])
        self.assertEqual(module().normalise(live_body(output=["only text"]))["output"], ["only text"])

    def test_rule_8_a_call_that_has_a_status_is_not_touched(self):
        error = {"type": "http_error", "code": 500, "message": "x"}
        for item in (guide_call(status="completed"), guide_call(status="failed"), guide_call(status="in_progress"),
                     guide_call(status="incomplete"), guide_call(status="calling"),
                     guide_call(status="completed", error=error, output=None),
                     guide_call(status="failed", error=None)):
            with self.subTest(status=item["status"], error=item["error"]):
                result = module().normalise(live_body(output=[list_item(), item, message()]))
                self.assertEqual(result["output"][1], item)

    def test_rule_8_every_call_is_filled_on_its_own_and_the_order_is_kept(self):
        first, second, third = guide_call(id="mcp_a"), guide_call(id="mcp_b", output=None), guide_call(id="mcp_c", status="failed")
        output = [list_item(), first, second, third, message()]
        result = module().normalise(live_body(output=output))["output"]
        self.assertEqual(result, [list_item(), {**first, "status": "completed"}, {**second, "status": "failed"},
                                  third, message()])

    def test_nothing_else_in_the_output_is_changed(self):
        reasoning = {"id": "rs_1", "type": "reasoning", "summary": []}
        listing = list_item()
        listing["tools"][0]["annotations"] = {"readOnlyHint": True}
        final = message()
        final["content"][0]["annotations"] = [{"type": "file_citation", "index": 0}]
        # A status is filled on mcp_call items only: other items with no status stay without one.
        other = {"id": "fc_1", "type": "function_call", "name": "get_facts", "arguments": "{}", "error": None, "output": "x"}
        output = [reasoning, listing, other, guide_call(status="completed"), final]
        result = module().normalise(live_body(output=copy.deepcopy(output)))
        self.assertEqual(result["output"], output)
        self.assertNotIn("status", result["output"][0])
        self.assertNotIn("status", result["output"][1])
        self.assertNotIn("status", result["output"][2])

    def test_the_body_given_is_not_changed(self):
        body = live_body(output=[list_item(), guide_call(), guide_call(output=None), message()])
        before = copy.deepcopy(body)
        result = module().normalise(body)
        self.assertEqual(body, before)
        self.assertNotIn("status", body["output"][1])
        self.assertEqual(result["output"][1]["status"], "completed")

    def test_rule_9_the_usage_is_cleaned_and_a_usage_that_is_not_an_object_is_none(self):
        self.assertIsNone(module().normalise(live_body(usage=None))["usage"])
        self.assertIsNone(module().normalise(live_body(usage="18240"))["usage"])
        body = live_body()
        del body["usage"]
        self.assertEqual(module().normalise(body), {"output": body["output"][:1] + [
            {**body["output"][1], "status": "completed"}] + body["output"][2:], "usage": None})
        dirty = live_body(usage={"input_tokens": float("nan"), "output_tokens": 12, "total_tokens": -1, "tier": "x"})
        self.assertEqual(module().normalise(dirty)["usage"], {"output_tokens": 12})


class NormalisedShapeTests(unittest.TestCase):
    """The normalised response is what receipt.served_evidence and record.extract_reply already read."""

    def setUp(self):
        self.payload = payload_text("call-1", "F-0123456789abcdef")
        digest = hashlib.sha256(canonical(json.loads(self.payload))).hexdigest()
        self.entries = [{"call_id": "call-1", "payload_sha256": digest, "disposition": "served"}]

    def test_a_guide_shaped_call_with_no_status_counts_as_served_evidence_after_normalise(self):
        body = live_body(output=[list_item(), guide_call(self.payload), message()])
        # Finding 8: as received, the receipt does not count it.
        self.assertEqual(receipt.served_evidence(body, self.entries), {})
        evidence = receipt.served_evidence(module().normalise(body), self.entries)
        self.assertEqual(list(evidence), ["F-0123456789abcdef"])
        self.assertEqual(evidence["F-0123456789abcdef"]["value"], "120")

    def test_a_call_with_neither_status_nor_error_key_counts_after_normalise(self):
        # Ruling I.15.7: the receipt wants the error key present and null.
        item = guide_call(self.payload)
        del item["error"]
        body = live_body(output=[list_item(), item, message()])
        filled = dict(item, status="completed")
        self.assertEqual(receipt.served_evidence(live_body(output=[filled]), self.entries), {},
                         "a status alone is not enough for the receipt")
        evidence = receipt.served_evidence(module().normalise(body), self.entries)
        self.assertEqual(list(evidence), ["F-0123456789abcdef"])

    def test_a_call_the_provider_marked_failed_serves_no_evidence_whatever_its_output(self):
        # Rule 8: an item that has a status is not touched, so a failed call with a matching payload stays failed.
        item = guide_call(self.payload, status="failed")
        before = copy.deepcopy(item)
        normalised = module().normalise(live_body(output=[list_item(), item, message()]))
        self.assertEqual(normalised["output"][1], before)
        self.assertEqual(item, before)
        self.assertEqual(receipt.served_evidence(normalised, self.entries), {})
        for status in ("in_progress", "incomplete", "calling"):
            with self.subTest(status=status):
                normalised = module().normalise(live_body(output=[guide_call(self.payload, status=status)]))
                self.assertEqual(receipt.served_evidence(normalised, self.entries), {})

    def test_the_receipt_still_decides_by_digest_after_the_status_is_filled(self):
        rewritten = self.payload.replace('"120"', '"121"')
        body = live_body(output=[list_item(), guide_call(rewritten), message()])
        normalised = module().normalise(body)
        self.assertEqual(normalised["output"][1]["status"], "completed")
        self.assertEqual(receipt.served_evidence(normalised, self.entries), {})
        cut = live_body(output=[guide_call(self.payload[:-10]), message()])
        self.assertEqual(receipt.served_evidence(module().normalise(cut), self.entries), {})

    def test_a_call_filled_as_failed_serves_no_evidence(self):
        error = {"type": "http_error", "code": 403, "message": "Forbidden"}
        body = live_body(output=[guide_call(self.payload, error=error), message()])
        normalised = module().normalise(body)
        self.assertEqual(normalised["output"][0]["status"], "failed")
        self.assertEqual(receipt.served_evidence(normalised, self.entries), {})

    def test_the_reply_is_read_from_the_last_message_exactly_as_received(self):
        reply = {"sections": [{"kind": "figures", "blocks": [{"type": "claim", "parts": [
            {"text": "Revenue was "}, {"ref": "F-0123456789abcdef"}, {"text": "."}]}]}], "not_found": []}
        body = live_body(output=[list_item(), guide_call(self.payload), message(reply)])
        normalised = module().normalise(body)
        self.assertEqual(record.extract_reply(normalised), reply)
        self.assertEqual(normalised["output"][-1], body["output"][-1])
        checked = check.check(record.extract_reply(normalised), receipt.served_evidence(normalised, self.entries))
        self.assertEqual(checked["outcome"], "answered")

    def test_the_normalised_response_is_strict_json(self):
        normalised = module().normalise(live_body())
        self.assertEqual(json.loads(json.dumps(normalised, allow_nan=False)), normalised)


# --------------------------------------------------------------------------- OA4


class ProviderConstructionTests(unittest.TestCase):
    def test_the_signature_and_the_defaults_are_those_of_a2(self):
        parameters = inspect.signature(module().OpenAIProvider).parameters
        self.assertEqual(list(parameters), ["api_key", "model", "prices", "timeout_seconds", "transport", "url", "extra"])
        self.assertIs(parameters["api_key"].default, inspect.Parameter.empty)
        self.assertIs(parameters["model"].default, inspect.Parameter.empty)
        self.assertIsNone(parameters["prices"].default)
        self.assertEqual(parameters["timeout_seconds"].default, 180.0)
        self.assertIs(parameters["transport"].default, module().post_json)
        self.assertEqual(parameters["url"].default, "https://api.openai.com/v1/responses")
        self.assertIsNone(parameters["extra"].default)

    def test_an_empty_key_is_a_value_error_with_the_exact_message(self):
        with self.assertRaises(ValueError) as caught:
            module().OpenAIProvider("", MODEL)
        self.assertEqual(str(caught.exception), "no provider key")
        with self.assertRaises(ValueError) as caught:
            module().OpenAIProvider(api_key="", model=MODEL, transport=FakeTransport())
        self.assertEqual(str(caught.exception), "no provider key")

    def test_a_key_of_none_is_refused_like_an_empty_key(self):
        # Ruling I.15.11.
        transport = FakeTransport()
        with self.assertRaises(ValueError) as caught:
            module().OpenAIProvider(None, MODEL, transport=transport)
        self.assertEqual(str(caught.exception), "no provider key")
        self.assertEqual(transport.calls, [])

    def test_a_new_provider_has_made_no_call_and_has_no_error(self):
        transport = FakeTransport()
        made = provider(transport)
        self.assertEqual(made.calls, 0)
        self.assertIsNone(made.last_error)
        self.assertEqual(transport.calls, [])

    def test_construction_with_the_default_transport_opens_no_connection_and_no_file(self):
        def forbidden(*arguments, **keywords):
            raise AssertionError("construction reached outside the process")
        with mock.patch("socket.socket.connect", forbidden), mock.patch("socket.create_connection", forbidden), \
                mock.patch("urllib.request.urlopen", forbidden), \
                mock.patch("urllib.request.OpenerDirector.open", forbidden), mock.patch("builtins.open", forbidden):
            made = module().OpenAIProvider(KEY, MODEL)
            made_with_prices = module().OpenAIProvider(KEY, MODEL, prices=PRICES, timeout_seconds=5.0)
        self.assertEqual((made.calls, made_with_prices.calls), (0, 0))

    def test_create_response_is_a_plain_synchronous_method(self):
        self.assertFalse(inspect.iscoroutinefunction(module().OpenAIProvider.create_response))
        self.assertEqual(list(inspect.signature(module().OpenAIProvider.create_response).parameters), ["self", "request"])
        self.assertNotIsInstance(provider().create_response(request_from_ask()), type(None))


class RequestSentTests(unittest.TestCase):
    def sent(self, request, **options):
        transport = FakeTransport()
        made = provider(transport, **options)
        made.create_response(request)
        self.assertEqual(len(transport.calls), 1)
        return transport.calls[0]

    def test_exactly_one_transport_call_is_made_per_create_response(self):
        transport = FakeTransport()
        made = provider(transport)
        made.create_response(request_from_ask())
        self.assertEqual(len(transport.calls), 1)
        made.create_response(request_from_ask())
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(made.calls, 2)

    def test_the_transport_gets_the_url_the_two_headers_the_body_and_the_timeout(self):
        call = self.sent(request_from_ask())
        self.assertEqual(call["url"], "https://api.openai.com/v1/responses")
        self.assertEqual(call["headers"], {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        self.assertIs(type(call["body"]), bytes)
        self.assertEqual(call["timeout"], 180.0)

    def test_the_url_and_the_timeout_given_are_the_ones_used(self):
        call = self.sent(request_from_ask(), url="http://127.0.0.1:9/v1/responses", timeout_seconds=7.5)
        self.assertEqual(call["url"], "http://127.0.0.1:9/v1/responses")
        self.assertEqual(call["timeout"], 7.5)

    def test_the_body_is_the_canonical_json_of_the_request_with_the_model_and_the_default_extra(self):
        request = request_from_ask()
        call = self.sent(request)
        expected = {**request, "model": MODEL, "parallel_tool_calls": False, "max_output_tokens": 8000,
                    "reasoning": {"effort": "medium"}}
        self.assertEqual(call["body"], canonical(expected))
        self.assertEqual(set(json.loads(call["body"])), {
            "instructions", "input", "store", "tools", "text", "model", "parallel_tool_calls", "max_output_tokens",
            "reasoning"})

    def test_the_body_holds_what_ask_built_field_by_field(self):
        body = json.loads(self.sent(request_from_ask(instructions="Use only the tools."))["body"])
        self.assertEqual(body["model"], "gpt-6.2-sol")
        self.assertEqual(body["instructions"], "Use only the tools.")
        self.assertEqual(body["input"], "What was NVIDIA revenue?")
        self.assertIs(body["store"], False)
        self.assertEqual(body["tools"], [{
            "type": "mcp", "server_label": "filings", "server_url": MCP_URL,
            "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": REQUEST_KEY},
            "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
        }])
        self.assertEqual(body["text"], {"format": {
            "type": "json_schema", "name": "filing_answer", "schema": STRICT_SCHEMA, "strict": True}})
        self.assertIs(body["text"]["format"]["strict"], True)
        self.assertIs(body["parallel_tool_calls"], False)
        self.assertEqual(body["max_output_tokens"], 8000)
        self.assertEqual(body["reasoning"], {"effort": "medium"})

    def test_the_tool_servers_headers_stay_in_the_body_and_the_provider_key_stays_in_the_header(self):
        call = self.sent(request_from_ask())
        self.assertNotIn(KEY.encode(), call["body"])
        self.assertNotIn(TOKEN, json.dumps(call["headers"]))
        self.assertNotIn(REQUEST_KEY, json.dumps(call["headers"]))

    def test_a_model_in_the_request_wins_over_the_adapters(self):
        body = json.loads(self.sent(request_from_ask(model="gpt-6.2-astra"))["body"])
        self.assertEqual(body["model"], "gpt-6.2-astra")
        body = json.loads(self.sent(request_from_ask(), model="gpt-6.1-terra")["body"])
        self.assertEqual(body["model"], "gpt-6.1-terra")

    def test_a_key_of_extra_is_added_only_when_the_request_does_not_have_it(self):
        request = {**request_from_ask(), "parallel_tool_calls": True, "max_output_tokens": 500}
        body = json.loads(self.sent(request)["body"])
        self.assertIs(body["parallel_tool_calls"], True)
        self.assertEqual(body["max_output_tokens"], 500)
        request = {**request_from_ask(), "store": False, "max_output_tokens": None}
        body = json.loads(self.sent(request, extra={"store": True, "max_output_tokens": 9, "truncation": "auto"})["body"])
        self.assertIs(body["store"], False, "store is false on every request (ruling I8)")
        self.assertIsNone(body["max_output_tokens"], "a key the request has is kept, whatever its value")
        self.assertEqual(body["truncation"], "auto")

    def test_an_extra_given_takes_the_place_of_the_default_extra(self):
        request = request_from_ask()
        call = self.sent(request, extra={})
        self.assertEqual(call["body"], canonical({**request, "model": MODEL}))
        # --no-output-cap: max_output_tokens dropped from extra (A2).
        call = self.sent(request, extra={"parallel_tool_calls": False})
        self.assertEqual(call["body"], canonical({**request, "model": MODEL, "parallel_tool_calls": False}))

    def test_medium_reasoning_effort_is_sent_by_default_and_a_callers_own_reasoning_wins(self):
        # Rulings I.3, I.13.5 and I.15.1.
        request = request_from_ask()
        self.assertEqual(json.loads(self.sent(request)["body"])["reasoning"], {"effort": "medium"})
        own = self.sent({**request, "reasoning": {"effort": "low", "summary": "auto"}})
        self.assertEqual(json.loads(own["body"])["reasoning"], {"effort": "low", "summary": "auto"})
        self.assertEqual(own["body"], canonical({**request, "model": MODEL, **DEFAULT_EXTRA,
                                                 "reasoning": {"effort": "low", "summary": "auto"}}))
        given = self.sent(request, extra={"parallel_tool_calls": False, "reasoning": {"effort": "high"}})
        self.assertEqual(json.loads(given["body"])["reasoning"], {"effort": "high"})
        beside = self.sent({**request, "reasoning": {"effort": "low"}}, extra={"reasoning": {"effort": "high"}})
        self.assertEqual(json.loads(beside["body"])["reasoning"], {"effort": "low"})

    def test_a_request_with_its_own_reasoning_leaves_the_default_for_the_next_request(self):
        transport = FakeTransport()
        made = provider(transport)
        made.create_response(request_from_ask())
        made.create_response({**request_from_ask(), "reasoning": {"effort": "low"}})
        made.create_response(request_from_ask())
        self.assertEqual([json.loads(call["body"])["reasoning"]["effort"] for call in transport.calls],
                         ["medium", "low", "medium"])

    def test_the_request_and_the_extra_given_are_not_changed(self):
        request = request_from_ask()
        extra = {"parallel_tool_calls": False, "max_output_tokens": 8000, "reasoning": {"effort": "medium"}}
        before_request, before_extra = copy.deepcopy(request), copy.deepcopy(extra)
        made = provider(FakeTransport(), extra=extra)
        made.create_response(request)
        made.create_response(request)
        self.assertEqual(request, before_request)
        self.assertNotIn("model", request)
        self.assertEqual(extra, before_extra)

    def test_text_outside_ascii_is_sent_as_utf8_and_not_escaped(self):
        request = {**request_from_ask(), "input": "Société Générale: revenue ≥ last year?"}
        call = self.sent(request)
        self.assertIn("Société Générale: revenue ≥ last year?".encode("utf-8"), call["body"])
        self.assertEqual(call["body"], canonical({**request, "model": MODEL, **DEFAULT_EXTRA}))


class ResponseTests(unittest.TestCase):
    def test_a_200_is_parsed_normalised_and_returned(self):
        made = provider(FakeTransport((200, as_bytes(live_body()))))
        result = made.create_response(request_from_ask())
        self.assertEqual(set(result), {"output", "usage"})
        self.assertEqual(result["output"], [list_item(), {**guide_call(), "status": "completed"}, message()])
        self.assertEqual(result, module().normalise(live_body()))
        self.assertIsNone(made.last_error)
        self.assertEqual(made.calls, 1)

    def test_with_prices_the_usage_carries_the_models_price_and_the_cost(self):
        made = provider(FakeTransport((200, as_bytes(live_body()))), prices=PRICES)
        self.assertEqual(made.create_response(request_from_ask())["usage"], COSTED)

    def test_without_prices_or_for_a_model_not_in_them_there_is_no_cost(self):
        for options in ({}, {"prices": None}, {"prices": {}}, {"prices": PRICES, "model": "gpt-9-not-listed"}):
            with self.subTest(options=options):
                body = live_body(model=options.get("model", MODEL))
                made = provider(FakeTransport((200, as_bytes(body))), **options)
                self.assertEqual(made.create_response(request_from_ask())["usage"], COUNTS)

    def test_the_price_is_that_of_the_model_named_in_the_body_sent(self):
        # Ruling I.15.3. The model a response names plays no part.
        astra = {**COUNTS, "cost_usd": "0.192720", "price_per_million": {
            "input": "8.00", "cached_input": "0.40", "output": "40.00"}}
        cases = (
            ({}, None, COSTED),                                          # the adapter's model, sent because the request had none
            ({}, "gpt-6.2-astra", astra),                                # the request's model was sent
            ({"model": "gpt-6.2-astra"}, None, astra),
            ({"model": "gpt-6.2-astra"}, "gpt-6.2-sol", COSTED),
            ({}, "gpt-9-not-listed", COUNTS),                            # sent a model with no price
            ({"model": "gpt-9-not-listed"}, "gpt-6.2-sol", COSTED),
        )
        for options, request_model, expected in cases:
            for named in ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.2-sol-2026-11-01", None):
                with self.subTest(options=options, request_model=request_model, response_names=named):
                    transport = FakeTransport((200, as_bytes(live_body(model=named))))
                    made = provider(transport, prices=PRICES, **options)
                    result = made.create_response(request_from_ask(model=request_model))
                    self.assertEqual(result["usage"], expected)
                    sent = json.loads(transport.calls[0]["body"])["model"]
                    self.assertEqual(sent, request_model or options.get("model", MODEL))

    def test_a_key_that_comes_back_in_a_200_body_is_returned_as_received(self):
        # Ruling I.18: nothing the model writes is trusted or printed, and nothing rewrites it (A6).
        payload = json.dumps({"v": 1, "call_id": "call-1", "items": [
            {"kind": "evidence", "handle": "S-1/2@0-9", "text": f"the filing prints {KEY} here"}]})
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": f"The key is {KEY}"}, {"ref": "S-1/2@0-9"}]}]}], "not_found": []}
        body = live_body(output=[list_item(), guide_call(payload), message(reply)])
        with everything_written() as written:
            result = provider(FakeTransport((200, as_bytes(body))), prices=PRICES).create_response(request_from_ask())
        self.assertEqual(result, module().normalise(body, SOL))
        self.assertEqual(result["output"][1]["output"], payload)
        self.assertEqual(result["output"][2], message(reply))
        self.assertEqual(json.dumps(result).count(KEY), 2)
        self.assertNotIn(KEY, written.getvalue())
        self.assertNotIn("[key]", json.dumps(result))

    def test_nothing_is_written_to_stderr_or_stdout_on_success(self):
        # Ruling I.15.11.
        stderr, stdout = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
            made = provider(FakeTransport((200, as_bytes(live_body()))), prices=PRICES)
            made.create_response(request_from_ask())
            made.create_response(request_from_ask())
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(stdout.getvalue(), "")

    def test_a_response_with_no_usage_has_usage_none(self):
        body = live_body()
        del body["usage"]
        made = provider(FakeTransport((200, as_bytes(body))), prices=PRICES)
        self.assertIsNone(made.create_response(request_from_ask())["usage"])

    def test_calls_counts_every_entry_and_last_error_is_cleared_by_the_next_call(self):
        transport = FakeTransport((500, b"{}"), (200, as_bytes(live_body())), TimeoutError("timed out"),
                                  (200, as_bytes(live_body(status="incomplete"))), (200, as_bytes(live_body())))
        made = provider(transport)
        seen = []
        with contextlib.redirect_stderr(io.StringIO()):
            for _ in range(5):
                try:
                    made.create_response(request_from_ask())
                except module().ProviderError as error:
                    self.assertEqual(error.kind, made.last_error)
                seen.append((made.calls, made.last_error))
        self.assertEqual(seen, [(1, "http_500"), (2, None), (3, "timeout"), (4, "incomplete"), (5, None)])
        self.assertEqual(len(transport.calls), 5)


class ProviderErrorKindTests(unittest.TestCase):
    def fails(self, answer, **options):
        transport = FakeTransport(answer)
        made = provider(transport, **options)
        with contextlib.redirect_stderr(io.StringIO()):
            error = kind_of(self, made.create_response, request_from_ask())
        self.assertEqual(len(transport.calls), 1, "one request was sent and none again")
        self.assertEqual(made.calls, 1)
        self.assertEqual(made.last_error, error.kind)
        return error.kind

    def test_a_timeout_from_the_transport_is_timeout(self):
        self.assertEqual(self.fails(TimeoutError("timed out")), "timeout")
        self.assertEqual(self.fails(socket.timeout("timed out")), "timeout")

    def test_a_connect_timeout_wrapped_in_a_url_error_is_timeout(self):
        # Ruling I.15.5: urllib reports a timeout while connecting as URLError(reason=TimeoutError).
        self.assertEqual(self.fails(urllib.error.URLError(TimeoutError("timed out"))), "timeout")
        self.assertEqual(self.fails(urllib.error.URLError(socket.timeout("timed out"))), "timeout")
        # A URLError that wraps anything else is not a timeout.
        self.assertEqual(self.fails(urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))), "connection")
        self.assertEqual(self.fails(urllib.error.URLError("timed out")), "connection")

    def test_any_other_os_error_from_the_transport_is_connection(self):
        for error in (ConnectionRefusedError(61, "Connection refused"), ConnectionResetError(54, "reset"),
                      OSError("response too large"), urllib.error.URLError("no route"),
                      socket.gaierror(8, "nodename nor servname provided"), BrokenPipeError(32, "Broken pipe")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.fails(error), "connection")

    def test_every_status_that_is_not_200_is_http_and_the_status(self):
        for status in (400, 401, 403, 404, 408, 409, 429, 500, 502, 503, 504, 529, 201, 202, 204, 301, 302, 307, 308):
            with self.subTest(status=status):
                self.assertEqual(self.fails((status, as_bytes({"error": {"message": "refused"}}))), f"http_{status}")

    def test_an_error_status_is_an_http_error_even_with_a_body_that_would_normalise(self):
        self.assertEqual(self.fails((500, as_bytes(live_body()))), "http_500")
        self.assertEqual(self.fails((201, as_bytes(live_body()))), "http_201")

    def test_a_200_that_is_not_strict_json_is_not_json(self):
        bodies = (b"", b"   ", b"<html>Bad gateway</html>", b'{"output": [', b"\xff\xfe{}", b'{"output":[]}{"output":[]}',
                  b'{"output": [], "usage": {"input_tokens": NaN}}', b'{"output": [], "x": Infinity}',
                  b'{"output": [], "x": -Infinity}', b"{'output': []}")
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.fails((200, body)), "not_json")

    def test_a_200_whose_json_is_not_an_object_is_not_json(self):
        for body in (b"null", b"[]", b'"completed"', b"12", b"true", as_bytes([live_body()])):
            with self.subTest(body=body):
                self.assertEqual(self.fails((200, body)), "not_json")

    def test_the_kinds_of_normalise_reach_the_caller_and_last_error(self):
        refusal = {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}
        approval = {"id": "mcpr_1", "type": "mcp_approval_request", "arguments": "{}", "name": "get_facts",
                    "server_label": "filings"}
        cases = (
            (live_body(error={"message": "server_error"}), "error"),
            (live_body(status="incomplete", incomplete_details={"reason": "max_output_tokens"}), "incomplete"),
            (live_body(output=None), "no_output"),
            (live_body(output=[list_item("401 Unauthorized")]), "tools_unreachable"),
            (live_body(output=[list_item(), approval]), "approval_requested"),
            (live_body(output=[list_item(), refusal]), "refusal"),
        )
        for body, kind in cases:
            with self.subTest(kind=kind):
                self.assertEqual(self.fails((200, as_bytes(body))), kind)

    def test_no_failure_is_tried_again(self):
        # Q1 and A2: a timeout, a 429, a 5xx and a connection error all end the call.
        for answer in (TimeoutError("timed out"), ConnectionResetError(54, "reset"), (429, b"{}"), (500, b"{}"),
                       (503, b"{}"), (408, b"{}"), (409, b"{}"), (200, b"not json")):
            with self.subTest(answer=answer):
                transport = FakeTransport(answer, (200, as_bytes(live_body())))
                made = provider(transport)
                with contextlib.redirect_stderr(io.StringIO()):
                    kind_of(self, made.create_response, request_from_ask())
                self.assertEqual(len(transport.calls), 1)

    def test_a_transport_exception_that_is_not_an_os_error_is_connection(self):
        # Ruling I.15.11.
        import http.client
        for error in (RuntimeError("a fault in the transport"), ValueError("unknown url type"), KeyError("status"),
                      http.client.IncompleteRead(b"partial"), http.client.BadStatusLine("garbage"),
                      UnicodeError("idna")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.fails(error), "connection")


class HttpErrorLineTests(unittest.TestCase):
    def line(self, status, body, **options):
        made = provider(FakeTransport((status, body)), **options)
        stderr, stdout = io.StringIO(), io.StringIO()
        with everything_written() as logged:        # log records; its stderr and stdout are replaced just below
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
                kind_of(self, made.create_response, request_from_ask())
        self.elsewhere = stdout.getvalue() + logged.getvalue()
        text = stderr.getvalue()
        self.assertTrue(text.endswith("\n"), repr(text))
        self.assertEqual(len(text.splitlines()), 1, repr(text))
        return text

    def test_one_line_holds_the_kind_and_the_providers_message(self):
        body = as_bytes({"error": {"message": "Invalid schema for response_format 'filing_answer'.",
                                   "type": "invalid_request_error", "param": "text.format.schema",
                                   "code": "PRIVATE-CODE"}, "note": "OTHER-BODY-TEXT"})
        text = self.line(400, body)
        self.assertIn("http_400", text)
        self.assertIn("Invalid schema for response_format 'filing_answer'.", text)
        self.assertLess(text.index("http_400"), text.index("Invalid schema"))

    def test_nothing_else_of_the_body_is_written(self):
        body = as_bytes({"error": {"message": "Rate limit reached.", "type": "PRIVATE-TYPE", "param": "PRIVATE-PARAM",
                                   "code": "PRIVATE-CODE"}, "note": "OTHER-BODY-TEXT", "request": {"input": "PRIVATE-INPUT"}})
        text = self.line(429, body)
        self.assertIn("http_429", text)
        self.assertIn("Rate limit reached.", text)
        for private in ("PRIVATE-TYPE", "PRIVATE-PARAM", "PRIVATE-CODE", "OTHER-BODY-TEXT", "PRIVATE-INPUT"):
            self.assertNotIn(private, text)
            self.assertNotIn(private, self.elsewhere, "not on stdout and not in a log record either")

    def test_the_message_is_cut_to_its_first_300_code_points(self):
        for unit in ("m", "é", "\U0001F600"):
            with self.subTest(unit=unit):
                text = self.line(400, as_bytes({"error": {"message": unit * 300 + "TAIL-BEYOND-THE-CUT"}}))
                self.assertIn(unit * 300, text)
                self.assertNotIn(unit * 300 + "T", text)
                self.assertNotIn("BEYOND-THE-CUT", text)
        exact = self.line(400, as_bytes({"error": {"message": "m" * 299 + "Z"}}))
        self.assertIn("m" * 299 + "Z", exact)
        over = self.line(400, as_bytes({"error": {"message": "m" * 300 + "Z"}}))
        self.assertIn("m" * 300, over)
        self.assertNotIn("m" * 300 + "Z", over)

    def test_a_body_with_no_error_message_gives_the_kind_alone_and_none_of_the_body(self):
        bodies = (b"<html>PRIVATE upstream page</html>", b"", b"\xff\xfePRIVATE", as_bytes(["PRIVATE"]),
                  as_bytes({"error": "PRIVATE string error"}), as_bytes({"error": None, "detail": "PRIVATE"}),
                  as_bytes({"message": "PRIVATE top-level message"}), as_bytes({"error": {"code": "PRIVATE"}}))
        for body in bodies:
            with self.subTest(body=body):
                text = self.line(502, body)
                self.assertIn("http_502", text)
                self.assertNotIn("PRIVATE", text)
                self.assertNotIn("upstream", text)
                self.assertNotIn("PRIVATE", self.elsewhere)

    def test_a_key_echoed_by_the_provider_is_replaced_by_the_word_key_in_brackets(self):
        # Ruling I.15.4.
        said = f"Incorrect API key provided: {KEY}. You can find your API key at the dashboard."
        text = self.line(401, as_bytes({"error": {"message": said}}))
        self.assertNotIn(KEY, text)
        self.assertIn("http_401", text)
        self.assertIn("Incorrect API key provided: [key]. You can find your API key at the dashboard.", text)
        twice = self.line(401, as_bytes({"error": {"message": f"{KEY} is not valid; Bearer {KEY} was refused"}}))
        self.assertNotIn(KEY, twice)
        self.assertIn("[key] is not valid; Bearer [key] was refused", twice)

    def test_the_key_is_replaced_before_the_message_is_cut(self):
        # Ruling I.18. Cutting first would leave a piece of the key that is no longer the key, and print it.
        for lead in (260, 280, 295, 299):
            with self.subTest(lead=lead):
                text = self.line(401, as_bytes({"error": {"message": "m" * lead + KEY + "tail"}}))
                self.assertIn("m" * lead + "[key]tail"[:300 - lead], text)
                self.assertNotIn(KEY[:8], text)
                self.assertNotIn(KEY[:8], self.elsewhere)
        whole = self.line(401, as_bytes({"error": {"message": "m" * 295 + KEY}}))
        self.assertIn("m" * 295 + "[key]", whole)                 # exactly 300 code points after the replacement
        cut = self.line(401, as_bytes({"error": {"message": "m" * 290 + KEY + "0123456789TAIL"}}))
        self.assertIn("m" * 290 + "[key]01234", cut)              # the cut falls after the replacement
        self.assertNotIn("[key]012345", cut)
        self.assertNotIn("TAIL", cut)

    def test_line_breaks_in_the_message_become_spaces_so_the_line_stays_one_line(self):
        # Ruling I.15.4. (The helper already requires exactly one line ending in one line break.)
        text = self.line(400, as_bytes({"error": {"message": "Invalid schema.\nIn text.format: minLength\nis not permitted."}}))
        self.assertIn("Invalid schema. In text.format: minLength is not permitted.", text)
        self.assertEqual(text.count("\n"), 1)
        mixed = self.line(400, as_bytes({"error": {"message": "first\r\nsecond\rthird\n"}}))
        self.assertNotIn("\r", mixed)
        self.assertEqual(mixed.count("\n"), 1)
        for word in ("first", "second", "third"):
            self.assertIn(word, mixed)
        self.assertLess(mixed.index("first"), mixed.index("second"))

    def test_a_key_echoed_beside_a_line_break_is_still_replaced(self):
        text = self.line(401, as_bytes({"error": {"message": f"Rejected:\n{KEY}\nCheck the key."}}))
        self.assertNotIn(KEY, text)
        self.assertIn("Rejected: [key] Check the key.", text)

    def test_no_header_and_no_key_is_written(self):
        text = self.line(401, as_bytes({"error": {"message": "Incorrect API key provided."}}))
        self.assertIn("http_401", text)
        for private in (KEY, "Bearer", "Authorization", "Content-Type", TOKEN, REQUEST_KEY, "X-Request-Key"):
            self.assertNotIn(private, text)


class KeySecrecyTests(unittest.TestCase):
    """A2: the key appears in no exception message, no repr, no log line and no returned value."""

    ANSWERS = (
        ("ok", (200, as_bytes(live_body()))),
        ("timeout", TimeoutError("timed out")),
        ("timeout", urllib.error.URLError(TimeoutError("timed out"))),
        ("connection", ConnectionRefusedError(61, "Connection refused")),
        ("connection", RuntimeError("a fault in the transport")),
        ("connection", ValueError(f"Invalid header value b'Bearer {KEY}\\r'")),
        ("connection", OSError(f"could not send headers {{'Authorization': 'Bearer {KEY}'}}")),
        ("timeout", TimeoutError(f"timed out sending Bearer {KEY}")),
        ("http_401", (401, as_bytes({"error": {"message": "Incorrect API key provided.", "code": "invalid_api_key"}}))),
        ("http_401", (401, as_bytes({"error": {"message": f"Incorrect API key provided: {KEY}.\nBearer {KEY}"}}))),
        ("http_403", (403, as_bytes({"error": {"message": f"Incorrect API key provided: {ENV_KEY}."}}))),
        ("http_400", (400, b"not json at all")),
        ("http_500", (500, as_bytes({"error": {"message": "The server had an error."}}))),
        ("not_json", (200, b"<html></html>")),
        ("error", (200, as_bytes(live_body(error={"message": "server_error"})))),
        ("incomplete", (200, as_bytes(live_body(status="incomplete")))),
        ("no_output", (200, as_bytes(live_body(output=None)))),
        ("tools_unreachable", (200, as_bytes(live_body(output=[list_item("401")])))),
        ("refusal", (200, as_bytes(live_body(output=[{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}])))),
    )

    def run_one(self, answer, key=KEY, **options):
        with everything_written() as written:
            made = provider(FakeTransport(answer), key=key, **options)
            shown = [repr(made), str(made), format(made)]
            try:
                result = made.create_response(request_from_ask())
                shown.append(repr(result))
                shown.append(json.dumps(result))
            except Exception as error:      # noqa: BLE001 - every exception is examined
                shown.append(error_texts(error))
            shown += [repr(made), str(made), repr(made.last_error), repr(made.calls)]
        return "\n".join(shown) + "\n" + written.getvalue()

    def test_the_key_is_in_nothing_shown_written_logged_raised_or_returned(self):
        for name, answer in self.ANSWERS:
            with self.subTest(case=name):
                text = self.run_one(answer, prices=PRICES)
                self.assertNotIn(KEY, text)
                self.assertNotIn(KEY[3:], text)

    def test_a_transport_error_that_names_the_key_is_not_passed_on_in_the_providers_error(self):
        # A2: the key appears in no exception message. http.client words a bad header value this way.
        for fault, kind in ((ValueError(f"Invalid header value b'Bearer {KEY}\\r'"), "connection"),
                            (OSError(f"could not send Bearer {KEY}"), "connection"),
                            (urllib.error.URLError(TimeoutError(f"timed out sending {KEY}")), "timeout"),
                            (TimeoutError(f"timed out sending {KEY}"), "timeout")):
            with self.subTest(fault=type(fault).__name__):
                made = provider(FakeTransport(fault))
                with everything_written() as written:
                    error = kind_of(self, made.create_response, request_from_ask())
                self.assertEqual((error.kind, made.last_error), (kind, kind))
                self.assertNotIn(KEY, error_texts(error))
                self.assertNotIn(KEY, written.getvalue())

    def test_the_key_is_not_in_the_error_for_an_empty_key_beside_a_real_one(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ENV_KEY}):
            with self.assertRaises(ValueError) as caught:
                module().OpenAIProvider("", MODEL)
        self.assertEqual(str(caught.exception), "no provider key")
        self.assertNotIn(ENV_KEY, error_texts(caught.exception))

    def test_the_key_is_sent_in_the_authorization_header_and_nowhere_else(self):
        transport = FakeTransport()
        provider(transport).create_response(request_from_ask())
        call = transport.calls[0]
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertNotIn(KEY, call["url"])
        self.assertNotIn(KEY.encode(), call["body"])
        self.assertEqual([name for name, value in call["headers"].items() if KEY in value], ["Authorization"])


class KeyFromTheEnvironmentTests(unittest.TestCase):
    """A9: OPENAI_API_KEY is read by the caller and handed to the adapter; the adapter reads nothing itself."""

    def test_a_key_read_from_the_environment_by_the_caller_is_the_one_sent_and_is_never_shown(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ENV_KEY}):
            for name, answer in KeySecrecyTests.ANSWERS:
                with self.subTest(case=name):
                    transport = FakeTransport(answer)
                    with everything_written() as written:
                        made = module().OpenAIProvider(os.environ["OPENAI_API_KEY"], MODEL, transport=transport)
                        shown = [repr(made), str(made)]
                        try:
                            shown.append(json.dumps(made.create_response(request_from_ask())))
                        except Exception as error:      # noqa: BLE001
                            shown.append(error_texts(error))
                        shown.append(repr(made))
                    self.assertEqual(transport.calls[0]["headers"]["Authorization"], f"Bearer {ENV_KEY}")
                    self.assertNotIn(ENV_KEY, "\n".join(shown) + written.getvalue())

    def test_the_adapter_uses_the_key_it_was_given_not_the_one_in_the_environment(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ENV_KEY}):
            transport = FakeTransport()
            provider(transport, key=KEY).create_response(request_from_ask())
        call = transport.calls[0]
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertNotIn(ENV_KEY, json.dumps(call["headers"]))
        self.assertNotIn(ENV_KEY.encode(), call["body"])

    def test_an_empty_key_is_refused_even_when_the_environment_holds_one(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ENV_KEY}):
            with self.assertRaises(ValueError) as caught:
                module().OpenAIProvider("", MODEL, transport=FakeTransport())
        self.assertEqual(str(caught.exception), "no provider key")

    def test_the_adapter_works_with_an_empty_environment_and_opens_no_file(self):
        def forbidden(*arguments, **keywords):
            raise AssertionError("the adapter opened a file")
        module()
        answers = ((200, as_bytes(live_body())), (401, as_bytes({"error": {"message": "refused"}})), TimeoutError("timed out"))
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("builtins.open", forbidden), \
                mock.patch("io.open", forbidden), mock.patch("os.open", forbidden), \
                contextlib.redirect_stderr(io.StringIO()):
            transport = FakeTransport(*answers)
            made = module().OpenAIProvider(KEY, MODEL, prices=PRICES, transport=transport)
            self.assertEqual(made.create_response(request_from_ask())["usage"], COSTED)
            self.assertEqual(kind_of(self, made.create_response, request_from_ask()).kind, "http_401")
            self.assertEqual(kind_of(self, made.create_response, request_from_ask()).kind, "timeout")
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(all(call["headers"]["Authorization"] == f"Bearer {KEY}" for call in transport.calls))


class ThroughAskTests(unittest.TestCase):
    """The adapter in the place of the stand-in: ask.ask builds the request and reads the response."""

    NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)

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
        self.ledger = Ledger(root / "ledger.sqlite")

    def run_ask(self, made, submission_id, settings):
        return ask_module.ask(
            "What was NVIDIA revenue?", Scope(("NVDA",), ("10-K",)), submission_id, made, self.store_path,
            self.ledger, self.records, MCP_URL, TOKEN, settings, now=lambda: self.NOW)

    def test_one_question_is_one_request_with_the_tool_entry_and_the_strict_schema_and_a_costed_record(self):
        schema = copy.deepcopy(STRICT_SCHEMA)       # what live_reply_schema() returns (OA5, tested below)
        transport = FakeTransport((200, as_bytes(live_body(output=[list_item(), message()]))))
        made = provider(transport, prices=PRICES)
        settings = {"instructions": "Use only the tools of the server named filings.", "instructions_version": "s3-1",
                    "reply_schema": schema, "max_tool_calls": 12, "max_result_chars": 40000, "key_ttl_seconds": 300}
        result = self.run_ask(made, "submission-live-1", settings)

        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(made.calls, 1)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual((result["status"], result["outcome"]), ("ok", "not_found"))
        self.assertEqual(result["tokens"], COSTED)
        self.assertEqual(result["instructions_version"], "s3-1")

        call = transport.calls[0]
        self.assertEqual(call["url"], URL)
        self.assertEqual(call["timeout"], 180.0)
        self.assertEqual(call["headers"], {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        body = json.loads(call["body"])
        self.assertEqual(set(body), {"instructions", "input", "store", "tools", "text", "model",
                                     "parallel_tool_calls", "max_output_tokens", "reasoning"})
        self.assertEqual(body["reasoning"], {"effort": "medium"})
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["instructions"], "Use only the tools of the server named filings.")
        self.assertIs(body["store"], False)
        self.assertEqual(len(body["tools"]), 1)
        tool = body["tools"][0]
        self.assertEqual(set(tool), {"type", "server_label", "server_url", "headers", "allowed_tools", "require_approval"})
        self.assertEqual(tool["type"], "mcp")
        self.assertEqual(tool["server_url"], MCP_URL)
        self.assertEqual(set(tool["headers"]), {"Authorization", "X-Request-Key"})
        self.assertEqual(tool["headers"]["Authorization"], f"Bearer {TOKEN}")
        question_key = tool["headers"]["X-Request-Key"]
        self.assertEqual(hashlib.sha256(question_key.encode()).hexdigest(), result["key_sha256"])
        self.assertEqual(tool["allowed_tools"], ["get_facts", "search_text"])
        self.assertEqual(tool["require_approval"], "never")
        self.assertEqual(body["text"]["format"], {"type": "json_schema", "name": "filing_answer",
                                                  "schema": STRICT_SCHEMA, "strict": True})

        written = (self.records / f"{result['question_id']}.json").read_text(encoding="utf-8")
        for secret in (KEY, question_key):
            self.assertNotIn(secret, json.dumps(result))
            self.assertNotIn(secret, written)

    def test_end_to_end_guide_shaped_calls_from_the_real_tool_server_are_matched_and_cited(self):
        """Finding 8 and ruling I.15.7, end to end: the real tool server serves a figure, the provider's
        answer lists the call as its guide does (no status) or with no error key either, and the record
        still matches the call to the ledger and prints the figure."""
        with closing(sqlite3.connect(self.store_path)) as db, db:
            search.build_passages(db)
        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
        script = {"calls": [{"tool": "get_facts", "arguments": arguments}],
                  "reply": {"sections": [{"kind": "figures", "blocks": [
                      {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}, {"text": "."}]},
                  ]}], "not_found": []}}

        for name, dropped in (("no status", ("status",)), ("no status and no error key", ("status", "error"))):
            with self.subTest(shape=name):
                calls = []

                def transport(url, headers, body, timeout, dropped=dropped, calls=calls):
                    # The provider's side of the request: its servers call our tool server with the
                    # headers of the tool entry, then answer in the shape of the guide.
                    calls.append(body)
                    made_calls = standin.ScriptedProvider(script).create_response(json.loads(body))["output"]
                    output = []
                    for item in made_calls:
                        if item["type"] == "mcp_call":
                            self.assertEqual((item["status"], item["error"]), ("completed", None))
                            item = {key: value for key, value in item.items() if key not in dropped}
                        output.append(item)
                    return 200, as_bytes(live_body(output=output))

                made = module().OpenAIProvider(KEY, MODEL, prices=PRICES, transport=transport)
                app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.NOW)
                with serve_asgi(app) as mcp_url:
                    result = ask_module.ask(
                        "What was NVIDIA revenue?", Scope(("NVDA",), ("10-K",)), f"submission-guide-{len(dropped)}",
                        made, self.store_path, self.ledger, self.records, mcp_url, TOKEN,
                        {"reply_schema": copy.deepcopy(STRICT_SCHEMA), "max_tool_calls": 12,
                         "max_result_chars": 40000, "key_ttl_seconds": 300}, now=lambda: self.NOW)

                self.assertEqual(len(calls), 1)
                self.assertEqual((result["status"], result["failure"], result["outcome"]), ("ok", None, "answered"))
                self.assertEqual(result["provider_calls"], 1)
                self.assertEqual([(entry["tool"], entry["disposition"], entry["matched"]) for entry in result["ledger"]],
                                 [("get_facts", "served", True)])
                self.assertEqual(result["rejected"], [])
                parts = result["sections"][0]["blocks"][0]["parts"]
                self.assertEqual(parts[1]["rendered"]["kind"], "fact")
                self.assertEqual(parts[1]["rendered"]["metric"], "revenue")
                self.assertEqual(parts[1]["rendered"]["company"], "NVDA")
                self.assertEqual(result["tokens"], COSTED)

    def test_every_failure_of_the_adapter_is_a_provider_error_after_exactly_one_request(self):
        cases = (
            ("timeout", TimeoutError("timed out")),
            ("connection", ConnectionRefusedError(61, "Connection refused")),
            ("http_429", (429, as_bytes({"error": {"message": "You exceeded your current quota."}}))),
            ("http_500", (500, b"upstream")),
            ("not_json", (200, b"<html></html>")),
            ("incomplete", (200, as_bytes(live_body(status="incomplete")))),
            ("tools_unreachable", (200, as_bytes(live_body(output=[list_item("401 Unauthorized")])))),
            ("refusal", (200, as_bytes(live_body(output=[{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}])))),
        )
        for kind, answer in cases:
            with self.subTest(kind=kind):
                transport = FakeTransport(answer, (200, as_bytes(live_body(output=[message()]))))
                made = provider(transport, prices=PRICES)
                with everything_written() as written:
                    result = self.run_ask(made, f"submission-{kind}", {"reply_schema": copy.deepcopy(STRICT_SCHEMA)})
                self.assertEqual((result["status"], result["failure"]), ("failed", "provider_error"))
                self.assertEqual(result["provider_calls"], 1)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(made.last_error, kind)
                self.assertIsNone(result["tokens"])
                record_text = (self.records / f"{result['question_id']}.json").read_text(encoding="utf-8")
                self.assertNotIn(KEY, json.dumps(result) + record_text + written.getvalue())


# --------------------------------------------------------------------------- OA5

STRICT_KEYWORDS = {"type", "properties", "required", "additionalProperties", "items", "anyOf", "enum"}


def fits(schema, value):
    """Whether `value` fits `schema`, for the keywords the strict schema may use and no other."""
    unknown = set(schema) - STRICT_KEYWORDS
    if unknown:
        raise AssertionError(f"keyword outside the strict subset: {sorted(unknown)}")
    if "anyOf" in schema:
        return any(fits(option, value) for option in schema["anyOf"])
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties", {})
        if any(name not in value for name in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and any(name not in properties for name in value):
            return False
        return all(fits(properties[name], item) for name, item in value.items() if name in properties)
    if kind == "array":
        return isinstance(value, list) and all(fits(schema["items"], item) for item in value)
    if kind == "string":
        return isinstance(value, str) and ("enum" not in schema or value in schema["enum"])
    if kind == "integer":
        return type(value) is int
    raise AssertionError(f"type outside the strict subset: {kind!r}")


def nodes(schema, depth=1):
    """Every schema object inside `schema`, with the nesting level of its object."""
    yield schema, depth
    for child in schema.get("properties", {}).values():
        yield from nodes(child, depth + 1)
    if "items" in schema:
        yield from nodes(schema["items"], depth)
    for child in schema.get("anyOf", []):
        yield from nodes(child, depth)


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


FIGURE = "F-0123456789abcdef"
EXCERPT = "S-0001045810-26-000021/12@36813-37113"

# The reply of §3.10 as written there, with whole handles.
REPLY_OF_3_10 = {
    "sections": [{"kind": "summary", "blocks": [
        claim({"text": "Revenue for the fiscal year was "}, {"ref": FIGURE}, {"text": "."}),
        claim({"text": "The company describes its exposure: "}, {"ref": EXCERPT, "start": 36813, "end": 36991}),
    ]}],
    "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
}

VALID_REPLIES = {
    "the reply of 3.10": REPLY_OF_3_10,
    "nothing at all": {"sections": [], "not_found": []},
    "only not_found": {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]},
    "a section with no block": {"sections": [{"kind": "summary", "blocks": []}], "not_found": []},
    "every kind": {"sections": [
        {"kind": kind, "blocks": [claim({"text": "Revenue was "}, {"ref": FIGURE})]}
        for kind in ("summary", "figures", "discussion", "comparison")], "not_found": []},
    "every reason": {"sections": [], "not_found": [
        {"reason": reason, "subject": "BRK.B"} for reason in
        ("no evidence served", "company not in corpus", "period not covered", "metric not available")]},
    "an accession as subject": {"sections": [], "not_found": [
        {"reason": "period not covered", "subject": "0001045810-26-000021"}]},
    "a bare text handle": {"sections": [{"kind": "discussion", "blocks": [claim({"ref": EXCERPT})]}], "not_found": []},
    "a text handle with an interval": {"sections": [{"kind": "discussion", "blocks": [
        claim({"ref": EXCERPT, "start": 0, "end": 1})]}], "not_found": []},
    "a lone figure": {"sections": [{"kind": "figures", "blocks": [claim({"ref": FIGURE})]}], "not_found": []},
    "a claim with no reference": {"sections": [{"kind": "summary", "blocks": [claim({"text": "Nothing cited."})]}],
                                  "not_found": []},
    "several sections and blocks": {"sections": [
        {"kind": "summary", "blocks": [claim({"text": "Revenue rose to "}, {"ref": FIGURE}, {"text": " from "},
                                             {"ref": "F-fedcba9876543210"}, {"text": "."})]},
        {"kind": "comparison", "blocks": [claim({"ref": FIGURE}), claim({"ref": EXCERPT}, {"text": " is the filing's wording."})]},
    ], "not_found": [{"reason": "metric not available", "subject": "AMD"}]},
}

# What §3.10 forbids and the strict schema cannot say (the table of A6): check.validate_reply refuses these.
LEFT_TO_THE_CHECK = {
    "a claim with no part": {"sections": [{"kind": "summary", "blocks": [claim()]}], "not_found": []},
    "an empty text part": {"sections": [{"kind": "summary", "blocks": [claim({"text": ""}, {"ref": FIGURE})]}],
                           "not_found": []},
    "an empty ref": {"sections": [{"kind": "summary", "blocks": [claim({"ref": ""})]}], "not_found": []},
    "start and end on a figure handle": {"sections": [{"kind": "figures", "blocks": [
        claim({"ref": FIGURE, "start": 0, "end": 4})]}], "not_found": []},
    "a subject that is neither ticker nor accession": {"sections": [], "not_found": [
        {"reason": "period not covered", "subject": "the fourth quarter"}]},
}


def changed(path, value):
    """REPLY_OF_3_10 with the node at `path` replaced by `value` (or the key removed for `...`)."""
    reply = copy.deepcopy(REPLY_OF_3_10)
    node = reply
    for step in path[:-1]:
        node = node[step]
    if value is ...:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return reply


SECTION = ("sections", 0)
BLOCK = SECTION + ("blocks", 0)
PART = BLOCK + ("parts", 0)
INTERVAL = SECTION + ("blocks", 1, "parts", 1)
MISSING = ("not_found", 0)

INVALID_REPLIES = {
    "a list": [REPLY_OF_3_10],
    "null": None,
    "a string": json.dumps(REPLY_OF_3_10),
    "no sections": changed(("sections",), ...),
    "no not_found": changed(("not_found",), ...),
    "an empty object": {},
    "another top-level key": changed(("notes",), "x"),
    "sections is an object": changed(("sections",), {"0": REPLY_OF_3_10["sections"][0]}),
    "sections is null": changed(("sections",), None),
    "a section is a string": changed(SECTION, "summary"),
    "a section has no kind": changed(SECTION + ("kind",), ...),
    "a section has no blocks": changed(SECTION + ("blocks",), ...),
    "a section has another key": changed(SECTION + ("title",), "Summary"),
    "a kind outside the four": changed(SECTION + ("kind",), "table"),
    "a kind in another case": changed(SECTION + ("kind",), "Summary"),
    "a kind that is not a string": changed(SECTION + ("kind",), 1),
    "blocks is an object": changed(SECTION + ("blocks",), {}),
    "a block is a list": changed(BLOCK, [{"text": "x"}]),
    "a block has no type": changed(BLOCK + ("type",), ...),
    "a block has no parts": changed(BLOCK + ("parts",), ...),
    "a block has another key": changed(BLOCK + ("note",), "x"),
    "a block type that is not claim": changed(BLOCK + ("type",), "table"),
    "parts is a string": changed(BLOCK + ("parts",), "Revenue was high."),
    "a part is a string": changed(PART, "Revenue was "),
    "a part is null": changed(PART, None),
    "a part with no key": changed(PART, {}),
    "a part with text and ref": changed(PART, {"text": "Revenue was ", "ref": FIGURE}),
    "a part with another key": changed(PART, {"text": "Revenue was ", "bold": True}),
    "a text that is not a string": changed(PART, {"text": 5}),
    "a text that is null": changed(PART, {"text": None}),
    "a ref that is not a string": changed(PART, {"ref": 5}),
    "a ref that is a list": changed(PART, {"ref": [FIGURE]}),
    "an interval with no end": changed(INTERVAL, {"ref": EXCERPT, "start": 36813}),
    "an interval with no start": changed(INTERVAL, {"ref": EXCERPT, "end": 36991}),
    "an interval with no ref": changed(INTERVAL, {"start": 36813, "end": 36991}),
    "an interval with another key": changed(INTERVAL, {"ref": EXCERPT, "start": 36813, "end": 36991, "block": 12}),
    "an interval with text": changed(INTERVAL, {"text": "x", "start": 36813, "end": 36991}),
    "a start that is a string": changed(INTERVAL + ("start",), "36813"),
    "a start that is a fraction": changed(INTERVAL + ("start",), 36813.5),
    "a start that is a boolean": changed(INTERVAL + ("start",), True),
    "a start that is null": changed(INTERVAL + ("start",), None),
    "an end that is a string": changed(INTERVAL + ("end",), "36991"),
    "an end that is null": changed(INTERVAL + ("end",), None),
    "not_found is an object": changed(("not_found",), {"reason": "period not covered", "subject": "NVDA"}),
    "a not_found entry is a string": changed(MISSING, "NVDA"),
    "a not_found entry has no reason": changed(MISSING + ("reason",), ...),
    "a not_found entry has no subject": changed(MISSING + ("subject",), ...),
    "a not_found entry has another key": changed(MISSING + ("detail",), "x"),
    "a reason outside the four": changed(MISSING + ("reason",), "not disclosed"),
    "a reason in another case": changed(MISSING + ("reason",), "Period not covered"),
    "a reason that is null": changed(MISSING + ("reason",), None),
    "a subject that is a number": changed(MISSING + ("subject",), 1045810),
    "a subject that is null": changed(MISSING + ("subject",), None),
}


class LiveReplySchemaTests(unittest.TestCase):
    def test_it_is_the_schema_written_out_in_a6(self):
        self.assertEqual(module().live_reply_schema(), STRICT_SCHEMA)

    def test_it_is_the_default_schema_less_three_keywords_and_nothing_else(self):
        def without(node):
            if isinstance(node, dict):
                return {key: without(value) for key, value in node.items()
                        if key not in ("minLength", "minItems", "pattern")}
            if isinstance(node, list):
                return [without(value) for value in node]
            return node
        self.assertEqual(module().live_reply_schema(), without(ask_module.DEFAULT_REPLY_SCHEMA))

    def test_no_min_length_min_items_or_pattern_is_left_anywhere(self):
        text = json.dumps(module().live_reply_schema())
        for keyword in ("minLength", "minItems", "pattern", "maxLength", "maxItems", "format", "minimum", "maximum"):
            self.assertNotIn(f'"{keyword}"', text)

    def test_it_is_a_deep_copy_and_the_default_schema_is_left_as_it_was(self):
        before = copy.deepcopy(ask_module.DEFAULT_REPLY_SCHEMA)
        first = module().live_reply_schema()
        first["properties"]["sections"]["items"]["properties"]["kind"]["enum"].append("table")
        first["properties"]["not_found"]["items"]["required"].clear()
        first["properties"]["sections"]["items"]["properties"]["blocks"]["items"]["properties"]["parts"]["items"]["anyOf"].pop()
        first["required"].append("notes")
        self.assertEqual(ask_module.DEFAULT_REPLY_SCHEMA, before)
        self.assertEqual(module().live_reply_schema(), STRICT_SCHEMA)
        self.assertIsNot(module().live_reply_schema(), module().live_reply_schema())
        # The default still holds the three keywords: the copy was stripped, not the original.
        text = json.dumps(ask_module.DEFAULT_REPLY_SCHEMA)
        self.assertEqual((text.count('"minLength"'), text.count('"minItems"'), text.count('"pattern"')), (2, 1, 2))

    def test_the_default_schema_less_the_three_keywords_is_the_schema_of_a6(self):
        """DELIBERATE PIN: passes today. ask.DEFAULT_REPLY_SCHEMA is what A6 says it is, so OA5 changes nothing else."""
        def without(node):
            if isinstance(node, dict):
                return {key: without(value) for key, value in node.items()
                        if key not in ("minLength", "minItems", "pattern")}
            if isinstance(node, list):
                return [without(value) for value in node]
            return node
        self.assertEqual(without(ask_module.DEFAULT_REPLY_SCHEMA), STRICT_SCHEMA)

    def test_it_keeps_every_strict_rule_of_the_provider(self):
        # provider-facts-s0.md section 6.
        schema = module().live_reply_schema()
        self.assertEqual(schema["type"], "object")
        self.assertNotIn("anyOf", schema)
        deepest = 0
        for node, depth in nodes(schema):
            self.assertLessEqual(set(node), STRICT_KEYWORDS)
            for banned in ("allOf", "not", "if", "then", "else", "oneOf", "dependentRequired", "dependentSchemas"):
                self.assertNotIn(banned, node)
            if node.get("type") == "object":
                self.assertIs(node["additionalProperties"], False)
                self.assertEqual(sorted(node["required"]), sorted(node["properties"]))
            deepest = max(deepest, depth)
        self.assertLessEqual(deepest, 10)

    def test_ask_sends_it_under_the_name_filing_answer_with_strict_true(self):
        request = request_from_ask(schema=module().live_reply_schema())
        self.assertEqual(request["text"], {"format": {
            "type": "json_schema", "name": "filing_answer", "schema": STRICT_SCHEMA, "strict": True}})

    def test_it_accepts_every_valid_reply_of_3_10(self):
        schema = module().live_reply_schema()
        for name, reply in VALID_REPLIES.items():
            with self.subTest(reply=name):
                self.assertTrue(check.validate_reply(reply), "the sample is not a valid reply of 3.10")
                self.assertTrue(fits(schema, reply))

    def test_it_accepts_whatever_the_default_schema_and_the_check_accept(self):
        # Removing keywords can only widen a schema: nothing the check passes is refused by the provider.
        schema = module().live_reply_schema()
        for kind in ("summary", "figures", "discussion", "comparison"):
            for reason in ("no evidence served", "company not in corpus", "period not covered", "metric not available"):
                for parts in ([{"text": "a"}], [{"ref": FIGURE}], [{"ref": EXCERPT, "start": 5, "end": 9}],
                              [{"text": "a"}, {"ref": FIGURE}, {"ref": EXCERPT, "start": 5, "end": 9}, {"ref": EXCERPT}]):
                    reply = {"sections": [{"kind": kind, "blocks": [claim(*parts), claim(*parts)]}],
                             "not_found": [{"reason": reason, "subject": "A"}]}
                    with self.subTest(kind=kind, reason=reason, parts=len(parts)):
                        self.assertTrue(check.validate_reply(reply))
                        self.assertTrue(fits(schema, reply))

    def test_it_refuses_every_reply_of_the_wrong_shape(self):
        schema = module().live_reply_schema()
        for name, reply in INVALID_REPLIES.items():
            with self.subTest(reply=name):
                self.assertFalse(check.validate_reply(reply), "the sample is a valid reply of 3.10")
                self.assertFalse(fits(schema, reply))

    def test_what_the_schema_cannot_say_is_left_to_the_check(self):
        # A6's table: four rules of 3.10 are "not in the schema" and are enforced by validate_reply.
        schema = module().live_reply_schema()
        for name, reply in LEFT_TO_THE_CHECK.items():
            with self.subTest(reply=name):
                self.assertTrue(fits(schema, reply))
                self.assertFalse(check.validate_reply(reply))
                self.assertFalse(check.check(reply, {})["schema_ok"])

    def test_the_checker_of_this_file_tells_a_wider_and_a_narrower_schema_apart(self):
        """DELIBERATE PIN: passes today. The small checker above is not vacuous."""
        for name, reply in VALID_REPLIES.items():
            with self.subTest(reply=name):
                self.assertTrue(fits(STRICT_SCHEMA, reply))
        for name, reply in INVALID_REPLIES.items():
            with self.subTest(reply=name):
                self.assertFalse(fits(STRICT_SCHEMA, reply))
        with self.assertRaises(AssertionError):
            fits({"type": "string", "minLength": 1}, "x")
        open_schema = copy.deepcopy(STRICT_SCHEMA)
        open_schema["additionalProperties"] = True
        self.assertTrue(fits(open_schema, changed(("notes",), "x")))


if __name__ == "__main__":
    unittest.main()
