"""AN1, design W3. Every request uses a made-up key and an offline transport."""
import contextlib
import copy
import http.client
import importlib
import inspect
import io
import json
import time
import unittest
from unittest.mock import Mock, patch


URL = "https://api.anthropic.com/v1/messages"
KEY = "made-up-anthropic-key-an1"
MODEL = "claude-opus-5-5"
SYSTEM = "Use only the passages supplied."
USER = "Question: What changed?\n\nCandidates:\n[1] Société (SOC), form 10-K"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"ranking": {"type": "array", "items": {"type": "integer"}}},
    "required": ["ranking"],
}
VALUE = {"ranking": [3, 1]}
USAGE = {"input_tokens": 8340, "output_tokens": 32, "service_tier": "standard"}
FIELDS = {"status", "value", "reason", "usage", "cost_usd", "seconds"}


def reply(text=json.dumps(VALUE), stop="end_turn", usage=USAGE):
    return 200, json.dumps({
        "stop_reason": stop,
        "content": [{"type": "text", "text": text}],
        "usage": usage,
    }).encode("utf-8")


class FakeTransport:
    def __init__(self, response, elapsed=2.5):
        self.response = response
        self.elapsed = elapsed
        self.calls = []
        self.now = 811.5

    def clock(self):
        return self.now

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body, timeout))
        self.now += self.elapsed
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class AdapterCase(unittest.TestCase):
    def setUp(self):
        # Catch a transport that bypasses the fake before it resolves or connects.
        for target in ("socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("unexpected network access")))
        self.call = importlib.import_module("filingqa.anthropic_client").call

    def send(self, response, *, model=MODEL, system=SYSTEM, user=USER, schema=SCHEMA,
             elapsed=2.5, **options):
        fake = FakeTransport(response, elapsed)
        seen = io.StringIO()
        with contextlib.redirect_stdout(seen), contextlib.redirect_stderr(seen):
            result = self.call(model, system, user, copy.deepcopy(schema), api_key=KEY,
                               transport=fake, clock=fake.clock, **options)
        self.assertNotIn(KEY, seen.getvalue())
        self.assertEqual(len(fake.calls), 1)
        self.assertIsInstance(result, dict)
        self.assertEqual(set(result), FIELDS)
        self.assertEqual(result["seconds"], elapsed)
        if result["status"] != "ok":
            self.assertIsNone(result["value"])
        if result["status"] != "ok" or result["reason"]:
            reason = result["reason"]
            self.assertIsInstance(reason, str)
            self.assertEqual(reason.splitlines(), [reason])
            self.assertNotIn(KEY, reason)
        return result, fake.calls[0]


class RequestTests(AdapterCase):
    def test_signature(self):
        params = inspect.signature(self.call).parameters
        required = ["model", "system", "user", "schema"]
        keywords = ["api_key", "effort", "max_tokens", "timeout", "price", "transport", "clock"]
        self.assertEqual(list(params), required + keywords)
        for name in required:
            self.assertEqual(params[name].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        for name in keywords:
            self.assertEqual(params[name].kind, inspect.Parameter.KEYWORD_ONLY)
        for name in required + ["api_key"]:
            self.assertIs(params[name].default, inspect.Parameter.empty)
        self.assertEqual(params["effort"].default, "low")
        self.assertEqual(params["max_tokens"].default, 2000)
        self.assertEqual(params["timeout"].default, 60.0)
        self.assertIsNone(params["price"].default)
        self.assertEqual(params["transport"].default.__name__, "post_json")
        self.assertIs(params["clock"].default, time.monotonic)

    def assert_messages_request(self, headers, body, system, user, schema):
        headers = {name.lower(): value for name, value in headers.items()}
        self.assertEqual(headers.get("x-api-key"), KEY)
        self.assertEqual(headers.get("anthropic-version"), "2023-06-01")
        self.assertEqual(headers.get("content-type", "").split(";")[0].strip().lower(), "application/json")
        self.assertIsInstance(body, bytes)
        self.assertEqual(json.loads(body.decode("utf-8")), {
            "model": MODEL, "system": system, "messages": [{"role": "user", "content": user}],
            "max_tokens": 2000,
            "output_config": {"format": {"type": "json_schema", "schema": schema}, "effort": "low"},
        })

    def test_messages_request(self):
        verdict_schema = {"type": "object", "properties": {"enough": {"type": "boolean"}},
                          "required": ["enough"], "additionalProperties": False}
        cases = ((SYSTEM, USER, SCHEMA, VALUE),
                 ("Judge sufficiency.", "Does ACME have evidence?", verdict_schema, {"enough": True}))
        for system, user, schema, value in cases:
            with self.subTest(user=user):
                _, (url, headers, body, timeout) = self.send(
                    reply(text=json.dumps(value)), system=system, user=user, schema=schema)
                self.assertEqual(url, URL)
                self.assertEqual(timeout, 60.0)
                self.assert_messages_request(headers, body, system, user, schema)

    def default_exchange(self, *, redirect=False):
        # Only the TLS socket is simulated. The HTTP client writes its request
        # and reads a status line, headers and body through its normal machinery.
        requests = []

        def connect(connection):
            sent = io.BytesIO()
            if redirect and not requests:
                response = (b"HTTP/1.1 302 Found\r\nLocation: https://redirect.invalid/next\r\n"
                            b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            else:
                data = reply()[1]
                response = (f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\n"
                            "Connection: close\r\n\r\n").encode("ascii") + data
            sock = Mock()
            sock.sendall.side_effect = sent.write
            sock.makefile.return_value = io.BytesIO(response)
            connection.sock = sock
            requests.append((connection.host, connection.timeout, sent))

        with patch("http.client.HTTPSConnection.connect", connect), \
                patch("urllib.request.proxy_bypass", return_value=True):
            result = self.call(MODEL, SYSTEM, USER, copy.deepcopy(SCHEMA), api_key=KEY, timeout=1.5)
        self.assertEqual(len(requests), 1)
        host, timeout, sent = requests[0]
        self.assertEqual(host, "api.anthropic.com")
        self.assertEqual(timeout, 1.5)
        sent.seek(0)
        method, path, _ = sent.readline().split()
        self.assertEqual((method, path), (b"POST", b"/v1/messages"))
        headers = http.client.parse_headers(sent)
        self.assert_messages_request(headers, sent.read(), SYSTEM, USER, SCHEMA)
        return result

    def test_default_transport_posts(self):
        result = self.default_exchange()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["value"], VALUE)

    def test_default_transport_stops_at_redirect(self):
        result = self.default_exchange(redirect=True)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["value"])

    def test_caller_options(self):
        _, (_, _, data, timeout) = self.send(reply(), model="claude-fable-5-2",
                                             effort="medium", max_tokens=451, timeout=1.5)
        body = json.loads(data)
        self.assertEqual(body["model"], "claude-fable-5-2")
        self.assertEqual(body["output_config"]["effort"], "medium")
        self.assertEqual(body["max_tokens"], 451)
        self.assertEqual(timeout, 1.5)

    def test_missing_key_precedes_transport(self):
        for key in ("", None):
            with self.subTest(key=key):
                fake = FakeTransport(reply())
                with self.assertRaises(ValueError):
                    self.call(MODEL, SYSTEM, USER, copy.deepcopy(SCHEMA), api_key=key, transport=fake)
                self.assertEqual(fake.calls, [])


class ReplyTests(AdapterCase):
    def test_end_turn_json(self):
        for value, elapsed in ((VALUE, 2.5), ({"ranking": [2]}, 4.0)):
            with self.subTest(value=value):
                result, _ = self.send(reply(text=json.dumps(value)), elapsed=elapsed)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["value"], value)

    def test_unreadable_messages_reply(self):
        envelopes = (None, [], {"stop_reason": "end_turn"},
                     {"stop_reason": "end_turn", "content": []},
                     {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": "{}"}]},
                     {"content": [{"type": "text", "text": "{}"}]})
        for body in (b"<html>", *(json.dumps(item).encode() for item in envelopes)):
            with self.subTest(body=body):
                result, _ = self.send((200, body))
                self.assertEqual(result["status"], "unscored")

    def test_other_stop(self):
        for stop in ("max_tokens", "refusal", "reason\r\n" + KEY):
            with self.subTest(stop=stop):
                result, _ = self.send(reply(stop=stop))
                self.assertEqual(result["status"], "unscored")

    def test_invalid_json_is_never_repaired(self):
        for text in ('```json\n{"ranking":[3,1]}\n```', '{"ranking":[3,1,]}',
                     '{"ranking":[NaN]}', json.dumps(VALUE) + " trailing\n" + KEY):
            with self.subTest(text=text):
                result, _ = self.send(reply(text=text))
                self.assertEqual(result["status"], "unscored")

    def test_transport_failures(self):
        for kind in (OSError, TimeoutError):
            with self.subTest(kind=kind):
                result, _ = self.send(kind("upstream\r\n" + KEY))
                self.assertEqual(result["status"], "failed")

    def test_non_200(self):
        error = json.dumps({"error": {"message": "try again\r\n" + KEY}}).encode()
        for code, body in ((199, reply()[1]), (201, reply()[1]), (302, b""), (429, error), (503, error)):
            with self.subTest(code=code):
                result, _ = self.send((code, body))
                self.assertEqual(result["status"], "failed")


class AccountingTests(AdapterCase):
    def test_usage_and_caller_price(self):
        rates = {"input": "4.00", "output": "20.00"}
        other_usage = {"input_tokens": 1000, "output_tokens": 180}
        for usage, price, expected in ((USAGE, rates, "0.0340"), (other_usage, rates, "0.0076"),
                                       (USAGE, {"input": "2.75", "output": "13.50"}, "0.0234")):
            with self.subTest(usage=usage, price=price):
                result, _ = self.send(reply(usage=usage), price=price)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["value"], VALUE)
                self.assertEqual(result["usage"], usage)
                self.assertEqual(result["cost_usd"], expected)

    def test_unscored_reply_keeps_usage_and_cost(self):
        for response in (reply(stop="max_tokens"), reply(text="incomplete {")):
            with self.subTest(response=response):
                result, _ = self.send(response, price={"input": "4.00", "output": "20.00"})
                self.assertEqual(result["status"], "unscored")
                self.assertEqual(result["usage"], USAGE)
                self.assertEqual(result["cost_usd"], "0.0340")

    def test_no_price(self):
        result, _ = self.send(reply())
        self.assertEqual(result["usage"], USAGE)
        self.assertIsNone(result["cost_usd"])
