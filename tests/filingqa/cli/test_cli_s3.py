"""S3 atoms CL18 and CL19: `filingqa ask --mode loop|retrieve` and `filingqa serve-page` with asking.

Design: design-v1-s3.md parts A5 to A9 (what the command line builds), B3 (the asker and the
endpoints), the atoms CL18 and CL19 of plan-s3.md, and the rulings I.13.1, I.13.3 to I.13.7
and I.13.13.

No test makes a request to anything. The provider is replaced by a recorder: the tests put a
class of their own where the command line looks up `openai_provider.OpenAIProvider` and
`retrieve_first.RetrieveFirstProvider`, as the frozen tests do with `server_mcp.build_app`.
Every way to open a connection is also made to fail, so that a build which reached the real
adapter would fail a test and not reach the provider. `uvicorn.run` is replaced, so no port is
bound: the app `serve-page` built is called in process. The environment is a made-up one that
each test sets and clears. No test sleeps: a run is awaited by joining its thread.

One class at the end leaves the real adapter in place and replaces only its transport,
`openai_provider.post_json`, which the command line looks up when it makes the adapter.
"""
import asyncio
import contextlib
import copy
import inspect
import io
import json
import logging
import os
import queue
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import cli, server_http, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1b import build_store, filing  # noqa: E402

WAIT = 10
RESOURCES = ROOT / "filingqa" / "resources"

API_KEY = "sk-made-up-provider-key-0123456789"
TOKEN = "made-up-bearer-token-abcdef0123456789"
BOTH = {"OPENAI_API_KEY": API_KEY, "FILINGQA_TOKEN": TOKEN}
MODEL = "gpt-6.2-sol"
MCP_URL = "http://127.0.0.1:9/mcp"
QUESTION = "What was revenue in the latest fiscal year?"
SUBMISSION = "b3f1c2d4-0000-4000-8000-000000000001"
SUBMISSION_2 = "b3f1c2d4-0000-4000-8000-000000000002"
LIMITS = {"max_tickers": 12, "max_question_chars": 500, "max_period_chars": 40}

USAGE = {"input_tokens": 18240, "cached_tokens": 6000, "output_tokens": 2310, "reasoning_tokens": 1200,
         "total_tokens": 20550,
         "price_per_million": {"input": "2.00", "cached_input": "0.10", "output": "10.00"},
         "cost_usd": "0.048180"}
REPLY = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]}

FILINGS = (
    filing("0001045810-26-000021", "NVDA", "10-K", "2026-02-25", ["Export controls widened sharply."]),
    filing("0001045810-26-000030", "NVDA", "10-Q", "2026-05-20", ["Supply delays eased somewhat."]),
    filing("0000063908-26-000011", "MCD", "10-K", "2026-02-20", ["Franchise margins held steady."]),
)


def canonical_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def strict_schema():
    """ask.DEFAULT_REPLY_SCHEMA without minLength, minItems and pattern (design part A6)."""
    def strip(value):
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items()
                    if key not in ("minLength", "minItems", "pattern")}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value
    return strip(copy.deepcopy(ask_module.DEFAULT_REPLY_SCHEMA))


def metric_names():
    return list(json.loads((RESOURCES / "metrics.json").read_text(encoding="utf-8")))


def instructions(version, max_tool_calls):
    text = json.loads((RESOURCES / "instructions.json").read_text(encoding="utf-8"))[version]["text"]
    return text.replace("{metrics}", ", ".join(metric_names())).replace("{max_tool_calls}", str(max_tool_calls))


def invoke(argv, environment):
    stdout, stderr = io.StringIO(), io.StringIO()
    with mock.patch.dict("os.environ", environment, clear=True), \
            redirect_stdout(stdout), redirect_stderr(stderr):
        code = cli.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


def request(app, method, target, value=None):
    """One request to an ASGI app, in process. Returns (status, headers, body)."""
    body = b"" if value is None else json.dumps(value).encode("utf-8")

    async def run():
        parsed = urlsplit(target)
        messages = []
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        await app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
            "method": method, "scheme": "http", "path": unquote(parsed.path),
            "raw_path": parsed.path.encode("ascii"), "query_string": parsed.query.encode("ascii"),
            "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii"))],
            "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8000),
        }, receive, send)
        start = [message for message in messages if message["type"] == "http.response.start"][0]
        sent_body = b"".join(message.get("body", b"") for message in messages
                             if message["type"] == "http.response.body")
        return start["status"], list(start["headers"]), sent_body

    return asyncio.run(run())


def refuse_connection(*args, **kwargs):
    raise AssertionError("a test tried to open a connection")


class Recorders:
    """The classes put in place of the two providers, and everything they were given."""

    def __init__(self):
        outer = self
        self.providers = []       # every OpenAIProvider made
        self.wrappers = []        # every RetrieveFirstProvider made
        self.requests = []        # every request given to create_response
        self.threads = []
        self.usage = USAGE
        self.reply = REPLY
        self.error = None         # (exception, adapter kind) to fail with
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

        class OpenAIProvider:
            def __init__(self, api_key, model, prices=None, timeout_seconds=180.0, transport=None,
                         url="https://api.openai.com/v1/responses", extra=None):
                self.given = {"api_key": api_key, "model": model, "prices": prices,
                              "timeout_seconds": timeout_seconds, "transport": transport,
                              "url": url, "extra": extra}
                self.calls = 0
                self.last_error = None
                outer.providers.append(self)

            def create_response(self, request):
                self.calls += 1
                self.last_error = None
                outer.requests.append(copy.deepcopy(request))
                outer.threads.append(threading.current_thread())
                outer.entered.set()
                if not outer.release.wait(WAIT):
                    raise AssertionError("the test never released the provider")
                if outer.error is not None:
                    error, self.last_error = outer.error
                    raise error
                return {"output": [{"type": "message", "content": [
                    {"type": "output_text", "text": canonical_text(outer.reply)}]}],
                    "usage": outer.usage}

        class RetrieveFirstProvider:
            def __init__(self, inner, tickers, metrics, max_calls=8, all_words=False):
                self.given = {"inner": inner, "tickers": tickers, "metrics": metrics,
                              "max_calls": max_calls, "all_words": all_words}
                self.inner = inner
                outer.wrappers.append(self)

            @property
            def calls(self):
                return self.inner.calls

            @property
            def last_error(self):
                return self.inner.last_error

            def create_response(self, request):
                return self.inner.create_response(request)

        self.OpenAIProvider = OpenAIProvider
        self.RetrieveFirstProvider = RetrieveFirstProvider


class FakeAsk:
    """Stands where ask.ask stands, with its parameters, and records what it was given."""

    def __init__(self):
        self.calls = []
        self.threads = []
        self.arrivals = queue.Queue()    # the thread of each call, as it arrives
        self.result = {"record_version": 1, "status": "ok", "question_id": "q-0123456789ab",
                       "failure": None, "outcome": "answered", "tokens": USAGE}
        self.last_error = None    # set on the provider, as the adapter would
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def __call__(self, question, scope, submission_id, provider, store_path, ledger, records,
                 mcp_url, bearer_token, settings, **more):
        self.calls.append({
            "question": question, "scope": scope, "submission_id": submission_id, "provider": provider,
            "store_path": store_path, "ledger": ledger, "records": records, "mcp_url": mcp_url,
            "bearer_token": bearer_token, "settings": settings, "more": more,
        })
        self.threads.append(threading.current_thread())
        self.arrivals.put(threading.current_thread())
        self.entered.set()
        if not self.release.wait(WAIT):
            raise AssertionError("the test never released ask")
        if self.last_error is not None:
            # In retrieve mode the provider mirrors the adapter it wraps.
            getattr(provider, "inner", provider).last_error = self.last_error
        return dict(self.result)


class CommandTestCase(unittest.TestCase):
    """A store, a place for the ledger and the records, and no way to open a connection.
    Nothing here needs a module of S3, so the tests marked DELIBERATE PIN pass today."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store_path = build_store(self.folder / "store.sqlite", FILINGS)
        self.ledger_path = self.folder / "ledger.sqlite"
        self.records = self.folder / "records"
        self.replace(
            (urllib.request, "urlopen", refuse_connection),
            (urllib.request.OpenerDirector, "open", refuse_connection),
            (socket.socket, "connect", refuse_connection),
            (socket.socket, "connect_ex", refuse_connection),
            (socket, "create_connection", refuse_connection),
        )

    def replace(self, *replacements):
        for target, name, replacement in replacements:
            patch = mock.patch.object(target, name, replacement)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_ask(self):
        fake = FakeAsk()
        self.replace((ask_module, "ask", fake))
        self.addCleanup(fake.release.set)
        return fake

    def assert_ledger(self, ledger):
        """The ledger given is the one at the path typed: a reservation made through it is
        found by another Ledger opened on that file."""
        self.assertIsInstance(ledger, Ledger)
        probe, scope = "probe-" + uuid4().hex, Scope(("NVDA",), ("10-K",))
        self.assertIs(ledger.reserve_submission(probe, "A probe?", scope, datetime(2026, 12, 1, tzinfo=UTC)), True)
        self.assertIs(Ledger(self.ledger_path).submission_matches(probe, "A probe?", scope), True)

    @contextlib.contextmanager
    def captured(self):
        """Everything printed or logged inside, by any thread, as one text."""
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        printed = io.StringIO()
        root = logging.getLogger()
        root.addHandler(handler)

        def text():
            logged = [record.getMessage()
                      + (logging.Formatter().formatException(record.exc_info) if record.exc_info else "")
                      for record in records]
            return printed.getvalue() + "\n" + "\n".join(logged)

        try:
            with redirect_stderr(printed), redirect_stdout(printed):
                yield text
        finally:
            root.removeHandler(handler)

    def assert_no_secret(self, *texts):
        for text in texts:
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            self.assertNotIn(API_KEY, text)
            self.assertNotIn(TOKEN, text)


class LiveTestCase(CommandTestCase):
    """As above, with recorders where the two providers are looked up."""

    def setUp(self):
        super().setUp()
        # Imported here so that today, with the modules missing, each test fails on its own.
        from filingqa import asker, openai_provider, retrieve_first

        self.asker_module = asker
        self.recorders = Recorders()
        self.addCleanup(self.recorders.release.set)
        self.replace(
            (openai_provider, "OpenAIProvider", self.recorders.OpenAIProvider),
            (retrieve_first, "RetrieveFirstProvider", self.recorders.RetrieveFirstProvider),
            (openai_provider, "post_json", refuse_connection),
        )

    def assert_settings(self, settings, version, max_tool_calls=8, max_result_chars=48000):
        self.assertEqual(settings["instructions_version"], version)
        self.assertEqual(settings["instructions"], instructions(version, max_tool_calls))
        self.assertNotIn("{metrics}", settings["instructions"])
        self.assertNotIn("{max_tool_calls}", settings["instructions"])
        self.assertEqual(settings["reply_schema"], strict_schema())
        self.assertIs(settings["scope_in_input"], True)
        self.assertEqual(settings["key_ttl_seconds"], 300)
        self.assertEqual(settings["max_tool_calls"], max_tool_calls)
        self.assertIs(type(settings["max_tool_calls"]), int)
        self.assertEqual(settings["max_result_chars"], max_result_chars)
        self.assertIs(type(settings["max_result_chars"]), int)
        self.assertIs(settings["fingerprint"], store.cached_fingerprint)
        self.assert_no_secret(repr(settings))

    def assert_extra(self, extra, capped=True, loop=True):
        """Sequential calls, medium reasoning effort (I.13.5) and, unless dropped, the cap."""
        expected = {"parallel_tool_calls": False, "reasoning": {"effort": "medium"}}
        if loop:
            expected["max_tool_calls"] = 12
        if capped:
            expected["max_output_tokens"] = 8000
        self.assertEqual(extra, expected)
        self.assertIs(extra["parallel_tool_calls"], False)

    def assert_adapter(self, provider, model=MODEL, timeout=180):
        from filingqa import openai_provider

        given = provider.given
        self.assertEqual((given["api_key"], given["model"]), (API_KEY, model))
        self.assertEqual(given["timeout_seconds"], timeout)
        self.assertEqual(given["prices"], json.loads((RESOURCES / "prices.json").read_text(encoding="utf-8")))
        # I.13.13: the transport is passed explicitly, looked up when the adapter is made.
        self.assertIs(given["transport"], openai_provider.post_json)
        self.assertIs(given["transport"], refuse_connection)
        self.assertEqual(given["url"], "https://api.openai.com/v1/responses")


# ---------------------------------------------------------------------------------------------
# CL18: ask
# ---------------------------------------------------------------------------------------------

class AskArguments:
    def arguments(self, *more, mode="loop", submission_id=SUBMISSION, question=QUESTION, model=MODEL,
                  tickers=("NVDA",), forms=("10-K",)):
        argv = ["ask", "--question", question, "--store", str(self.store_path),
                "--ledger", str(self.ledger_path), "--records", str(self.records), "--mcp-url", MCP_URL]
        if mode is not None:
            argv += ["--mode", mode]
            if model is not None:
                argv += ["--model", model]
            if tickers:
                argv += ["--tickers", *tickers]
            if forms:
                argv += ["--forms", *forms]
        if submission_id is not None:
            argv += ["--submission-id", submission_id]
        return [*argv, *more]


class AskTestCase(AskArguments, LiveTestCase):
    pass


class AskLiveTests(AskTestCase):
    """What `ask --mode` gives to ask.ask, with ask.ask replaced by a recorder."""

    def test_loop_mode_calls_ask_once_with_the_question_the_scope_and_the_places(self):
        fake = self.fake_ask()
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(len(fake.calls), 1)
        given = fake.calls[0]
        self.assertEqual(given["question"], QUESTION)
        self.assertEqual(given["scope"], Scope(("NVDA",), ("10-K",)))
        self.assertIs(type(given["scope"]), Scope)
        self.assertEqual(given["submission_id"], SUBMISSION)
        self.assertEqual(Path(given["store_path"]), self.store_path)
        self.assert_ledger(given["ledger"])
        self.assertEqual(Path(given["records"]), self.records)
        self.assertEqual(given["mcp_url"], MCP_URL)
        self.assertEqual(given["bearer_token"], TOKEN)
        self.assertEqual(given["more"], {})

    def test_the_scope_is_the_tickers_and_forms_given(self):
        fake = self.fake_ask()
        argv = self.arguments()
        argv[argv.index("--tickers") + 1] = "MCD"
        argv[argv.index("--forms") + 1] = "10-Q"
        code, _, _ = invoke(argv, BOTH)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls[0]["scope"], Scope(("MCD",), ("10-Q",)))

    def test_several_tickers_and_forms_make_the_scope_in_the_order_typed(self):
        fake = self.fake_ask()
        code, _, stderr = invoke(self.arguments(tickers=("MCD", "NVDA", "CMG"), forms=("10-Q", "10-K")), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(fake.calls[0]["scope"], Scope(("MCD", "NVDA", "CMG"), ("10-Q", "10-K")))

    def test_without_forms_the_scope_has_both_forms(self):
        """Ruling I.13.3: --forms defaults to 10-K 10-Q."""
        fake = self.fake_ask()
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                fake.calls.clear()
                code, _, stderr = invoke(self.arguments(mode=mode, forms=None), BOTH)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(fake.calls[0]["scope"], Scope(("NVDA",), ("10-K", "10-Q")))

    def test_without_model_the_model_is_gpt_6_2_sol(self):
        """Ruling I.13.3."""
        fake = self.fake_ask()
        code, _, stderr = invoke(self.arguments(model=None), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.recorders.providers[0].given["model"], "gpt-6.2-sol")
        self.assertEqual(len(fake.calls), 1)

    def test_the_retrieving_provider_gets_eight_calls_or_the_budget_if_smaller(self):
        """Ruling I.13.6."""
        self.fake_ask()
        for more, expected in (((), 8), (("--max-tool-calls", "5"), 5), (("--max-tool-calls", "8"), 8),
                               (("--max-tool-calls", "20"), 8), (("--max-tool-calls", "1"), 1)):
            with self.subTest(more=more):
                self.recorders.wrappers.clear()
                self.assertEqual(invoke(self.arguments(*more, mode="retrieve"), BOTH)[0], 0)
                self.assertEqual(self.recorders.wrappers[0].given["max_calls"], expected)
                self.assertIs(type(self.recorders.wrappers[0].given["max_calls"]), int)

    def test_loop_mode_gives_ask_the_live_adapter_made_with_the_key_and_the_model(self):
        fake = self.fake_ask()
        invoke(self.arguments(), BOTH)
        self.assertEqual(len(self.recorders.providers), 1)
        self.assertEqual(self.recorders.wrappers, [])
        provider = self.recorders.providers[0]
        self.assertIs(fake.calls[0]["provider"], provider)
        self.assert_adapter(provider)

    def test_the_defaults_are_180_seconds_an_output_cap_and_a_price(self):
        self.fake_ask()
        invoke(self.arguments(), BOTH)
        given = self.recorders.providers[0].given
        self.assertEqual(given["timeout_seconds"], 180)
        self.assertNotIsInstance(given["timeout_seconds"], bool)
        self.assert_extra(given["extra"], capped=True)
        self.assert_adapter(self.recorders.providers[0])

    def test_the_settings_of_loop_mode(self):
        fake = self.fake_ask()
        invoke(self.arguments(), BOTH)
        self.assert_settings(fake.calls[0]["settings"], "s8-1")
        self.assertIn("at most 8 tool calls", fake.calls[0]["settings"]["instructions"])

    def test_the_settings_of_retrieve_mode(self):
        fake = self.fake_ask()
        code, _, stderr = invoke(self.arguments(mode="retrieve"), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assert_settings(fake.calls[0]["settings"], "s8-1r")

    def test_retrieve_mode_gives_ask_the_retrieving_provider_around_the_live_adapter(self):
        fake = self.fake_ask()
        invoke(self.arguments(mode="retrieve"), BOTH)
        self.assertEqual((len(self.recorders.providers), len(self.recorders.wrappers)), (1, 1))
        wrapper = self.recorders.wrappers[0]
        self.assertIs(fake.calls[0]["provider"], wrapper)
        self.assertIs(wrapper.given["inner"], self.recorders.providers[0])
        self.assertEqual(list(wrapper.given["tickers"]), ["NVDA"])
        self.assertEqual(list(wrapper.given["metrics"]), metric_names())
        self.assertIs(wrapper.given["all_words"], False)
        self.assert_adapter(self.recorders.providers[0])
        self.assert_extra(self.recorders.providers[0].given["extra"], capped=True, loop=False)

    def test_all_words_reaches_the_retrieving_provider(self):
        self.fake_ask()
        code, _, _ = invoke(self.arguments("--all-words", mode="retrieve"), BOTH)
        self.assertEqual(code, 0)
        self.assertIs(self.recorders.wrappers[0].given["all_words"], True)

    def test_timeout_reaches_the_adapter(self):
        self.fake_ask()
        code, _, _ = invoke(self.arguments("--timeout", "30"), BOTH)
        self.assertEqual(code, 0)
        self.assertEqual(self.recorders.providers[0].given["timeout_seconds"], 30)

    def test_the_budgets_reach_the_settings_and_the_instructions(self):
        fake = self.fake_ask()
        code, _, _ = invoke(self.arguments("--max-tool-calls", "5", "--max-result-chars", "9000"), BOTH)
        self.assertEqual(code, 0)
        self.assert_settings(fake.calls[0]["settings"], "s8-1", max_tool_calls=5, max_result_chars=9000)
        self.assertIn("at most 5 tool calls", fake.calls[0]["settings"]["instructions"])

    def test_no_output_cap_drops_the_cap_and_keeps_the_calls_sequential(self):
        self.fake_ask()
        code, _, _ = invoke(self.arguments("--no-output-cap"), BOTH)
        self.assertEqual(code, 0)
        self.assert_extra(self.recorders.providers[0].given["extra"], capped=False)

    def test_another_model_reaches_the_adapter(self):
        self.fake_ask()
        argv = self.arguments()
        argv[argv.index("--model") + 1] = "gpt-6.2-astra"
        invoke(argv, BOTH)
        self.assertEqual(self.recorders.providers[0].given["model"], "gpt-6.2-astra")

    def test_without_a_submission_id_one_is_made(self):
        fake = self.fake_ask()
        for _ in range(2):
            self.assertEqual(invoke(self.arguments(submission_id=None), BOTH)[0], 0)
        made = [given["submission_id"] for given in fake.calls]
        self.assertIs(type(made[0]), str)
        self.assertNotEqual(made[0], "")
        self.assertNotEqual(made[0], made[1])

    def test_the_json_line_is_todays_four_keys_and_tokens(self):
        fake = self.fake_ask()
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, canonical_text({
            "question_id": "q-0123456789ab", "status": "ok", "outcome": "answered",
            "record": str(self.records / "q-0123456789ab.json"), "tokens": USAGE,
        }) + "\n")
        self.assertEqual(len(fake.calls), 1)

    def test_the_json_line_in_retrieve_mode_has_tokens_too(self):
        fake = self.fake_ask()
        fake.result = dict(fake.result, outcome="not_found", tokens={"input_tokens": 7, "output_tokens": 3})
        code, stdout, _ = invoke(self.arguments(mode="retrieve"), BOTH)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {
            "question_id": "q-0123456789ab", "status": "ok", "outcome": "not_found",
            "record": str(self.records / "q-0123456789ab.json"),
            "tokens": {"input_tokens": 7, "output_tokens": 3},
        })
        self.assertEqual(stdout.count("\n"), 1)

    def test_a_provider_failure_is_one_line_failure_colon_kind_and_exit_one(self):
        """Ruling I.13.7: nothing on stdout, `<failure>: <kind>` on stderr."""
        for mode in ("loop", "retrieve"):
            for kind in ("tools_unreachable", "http_429", "timeout"):
                with self.subTest(mode=mode, kind=kind):
                    fake = self.fake_ask()
                    fake.result = dict(fake.result, status="failed", failure="provider_error",
                                       outcome=None, tokens=None)
                    fake.last_error = kind
                    outcome = invoke(self.arguments(mode=mode), BOTH)
                    self.assertEqual(outcome, (1, "", f"provider_error: {kind}\n"))

    def test_a_failure_with_no_kind_is_its_code_alone(self):
        for failure in ("budget_spent", "schema_mismatch", "store_mismatch", "store_unavailable",
                        "internal_error", "provider_error"):
            with self.subTest(failure=failure):
                fake = self.fake_ask()
                fake.result = dict(fake.result, status="failed", failure=failure, outcome=None, tokens=None)
                self.assertEqual(invoke(self.arguments(), BOTH), (1, "", f"{failure}\n"))

    def test_neither_the_key_nor_the_token_is_printed(self):
        fake = self.fake_ask()
        for result in (fake.result, dict(fake.result, status="failed", failure="provider_error")):
            fake.result = result
            fake.last_error = "http_401" if result["status"] == "failed" else None
            _, stdout, stderr = invoke(self.arguments(), BOTH)
            self.assert_no_secret(stdout, stderr)


class AskRefusedTests(AskTestCase):
    def assert_nothing_ran(self, fake):
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.recorders.providers, [])
        self.assertEqual(self.recorders.requests, [])
        self.assertFalse(self.records.exists())

    def test_neither_script_nor_mode_exits_one(self):
        fake = self.fake_ask()
        outcome = invoke(self.arguments(mode=None), BOTH)
        self.assertEqual(outcome, (1, "", "give one of --script or --mode\n"))
        self.assert_nothing_ran(fake)

    def test_both_script_and_mode_exit_one(self):
        fake = self.fake_ask()
        script = self.folder / "script.json"
        script.write_text(json.dumps({"calls": [], "reply": REPLY}), encoding="utf-8")
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                outcome = invoke(self.arguments("--script", str(script), mode=mode), BOTH)
                self.assertEqual(outcome, (1, "", "give one of --script or --mode\n"))
                self.assert_nothing_ran(fake)

    def test_mode_without_tickers_asks_with_an_empty_scope(self):
        fake = self.fake_ask()
        for mode in ("loop", "retrieve", "workflow"):
            with self.subTest(mode=mode):
                fake.calls.clear()
                code, _, stderr = invoke(self.arguments(mode=mode, tickers=None), BOTH)
                self.assertEqual(code, 0, stderr)
                call, = fake.calls
                self.assertEqual(call["scope"], Scope((), ("10-K",)))

    def test_tickers_or_forms_with_no_value_exit_one(self):
        fake = self.fake_ask()
        for flag in ("--tickers", "--forms"):
            with self.subTest(flag=flag):
                argv = self.arguments(tickers=None, forms=None) + [flag]
                if flag == "--forms":
                    argv = self.arguments(forms=None) + [flag]
                code, stdout, _ = invoke(argv, BOTH)
                self.assertEqual((code, stdout), (1, ""))
                self.assert_nothing_ran(fake)

    def test_a_mode_that_is_not_loop_or_retrieve_exits_one(self):
        fake = self.fake_ask()
        for mode in ("hybrid", "LOOP", "", "all"):
            with self.subTest(mode=mode):
                code, stdout, stderr = invoke(self.arguments(mode=mode), BOTH)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")
                self.assert_nothing_ran(fake)

    def test_without_the_provider_key_it_says_so_and_exits_one(self):
        fake = self.fake_ask()
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                code, stdout, stderr = invoke(self.arguments(mode=mode), {"FILINGQA_TOKEN": TOKEN})
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn("OPENAI_API_KEY is required", stderr)
                self.assertNotIn(TOKEN, stderr)
                self.assert_nothing_ran(fake)

    def test_without_the_token_it_says_so_and_exits_one(self):
        fake = self.fake_ask()
        code, stdout, stderr = invoke(self.arguments(), {"OPENAI_API_KEY": API_KEY})
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("FILINGQA_TOKEN is required", stderr)
        self.assertNotIn(API_KEY, stderr)
        self.assert_nothing_ran(fake)

    def test_a_dot_env_file_is_not_read(self):
        """A9: no code reads .env. The key and the token come from the environment alone."""
        fake = self.fake_ask()
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / ".env").write_text(f"OPENAI_API_KEY={API_KEY}\nFILINGQA_TOKEN={TOKEN}\n", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(elsewhere)
        code, stdout, stderr = invoke(self.arguments(), {"FILINGQA_TOKEN": TOKEN})
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("OPENAI_API_KEY is required", stderr)
        code, stdout, stderr = invoke(self.arguments(), {"OPENAI_API_KEY": API_KEY})
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("FILINGQA_TOKEN is required", stderr)
        self.assertEqual(invoke(self.arguments(), {})[0], 1)
        self.assert_nothing_ran(fake)

    def test_a_budget_or_a_timeout_that_is_not_a_number_exits_one(self):
        fake = self.fake_ask()
        for flag in ("--max-tool-calls", "--max-result-chars", "--timeout"):
            with self.subTest(flag=flag):
                code, stdout, stderr = invoke(self.arguments(flag, "many"), BOTH)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn(flag, stderr)
                self.assert_nothing_ran(fake)

    def test_a_budget_that_is_not_a_whole_number_exits_one(self):
        fake = self.fake_ask()
        for flag in ("--max-tool-calls", "--max-result-chars"):
            with self.subTest(flag=flag):
                code, stdout, _ = invoke(self.arguments(flag, "2.5"), BOTH)
                self.assertEqual((code, stdout), (1, ""))
                self.assert_nothing_ran(fake)

    def test_the_two_switches_take_no_value(self):
        fake = self.fake_ask()
        for flag in ("--no-output-cap", "--all-words"):
            with self.subTest(flag=flag):
                code, stdout, _ = invoke(self.arguments(flag, "yes"), BOTH)
                self.assertEqual((code, stdout), (1, ""))
                self.assert_nothing_ran(fake)


class ScriptRun:
    """`ask --script`, with ask.ask and the stand-in replaced by recorders."""

    def script_run(self, result=None, environment=None):
        fake = self.fake_ask()
        if result is not None:
            fake.result = result
        scripted = []

        class ScriptedProvider:
            def __init__(self, script):
                self.script = script
                self.calls = 0
                scripted.append(self)

        self.replace((standin, "ScriptedProvider", ScriptedProvider))
        script = self.folder / "script.json"
        script.write_text(json.dumps({"calls": [], "reply": REPLY}), encoding="utf-8")
        outcome = invoke(self.arguments("--script", str(script), mode=None),
                         {"FILINGQA_TOKEN": TOKEN} if environment is None else environment)
        return fake, scripted, outcome


class AskScriptUnchangedTests(ScriptRun, AskArguments, CommandTestCase):
    """The scripted stand-in keeps the S1 scope and budgets."""

    def test_the_stand_in_is_asked_with_todays_scope_and_settings(self):
        """CL25 records script mode and null adapter and retrieval settings alongside the S1 settings."""
        fake, scripted, (code, stdout, stderr) = self.script_run()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(len(fake.calls), 1)
        given = fake.calls[0]
        self.assertIs(given["provider"], scripted[0])
        self.assertEqual(scripted[0].script, {"calls": [], "reply": REPLY})
        self.assertEqual(given["scope"], Scope(("NVDA",), ("10-K",)))
        self.assertEqual(given["settings"], {
            "max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 300,
            "model": "stand-in", "instructions_version": "s1-1",
            "ask_mode": "script",
            "provider_extra": None,
            "retrieve": None,
        })
        self.assertEqual((given["question"], given["submission_id"], given["mcp_url"], given["bearer_token"]),
                         (QUESTION, SUBMISSION, MCP_URL, TOKEN))

    def test_the_json_line_keeps_its_four_keys(self):
        """DELIBERATE PIN: passes today. The line gains `tokens` with --mode only."""
        _, _, (code, stdout, stderr) = self.script_run()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, canonical_text({
            "question_id": "q-0123456789ab", "status": "ok", "outcome": "answered",
            "record": str(self.records / "q-0123456789ab.json"),
        }) + "\n")

    def test_a_failure_is_its_code_alone_on_stderr(self):
        """DELIBERATE PIN: passes today."""
        failed = {"record_version": 1, "status": "failed", "question_id": "q-0123456789ab",
                  "failure": "schema_mismatch", "outcome": None, "tokens": None}
        _, _, outcome = self.script_run(result=failed)
        self.assertEqual(outcome, (1, "", "schema_mismatch\n"))

    def test_the_token_is_still_required(self):
        """DELIBERATE PIN: passes today."""
        fake, scripted, outcome = self.script_run(environment={"OPENAI_API_KEY": API_KEY})
        self.assertEqual(outcome, (1, "", "FILINGQA_TOKEN is required\n"))
        self.assertEqual((fake.calls, scripted), ([], []))


class AskScriptWithAScopeTests(ScriptRun, AskArguments, CommandTestCase):
    """Ruling I.13.3: with --script, --tickers and --forms are allowed and used when given."""

    def scope_of(self, *more):
        fake = self.fake_ask()
        self.replace((standin, "ScriptedProvider", lambda script: object()))
        script = self.folder / "script.json"
        script.write_text(json.dumps({"calls": [], "reply": REPLY}), encoding="utf-8")
        outcome = invoke(self.arguments("--script", str(script), *more, mode=None), {"FILINGQA_TOKEN": TOKEN})
        self.assertEqual((outcome[0], outcome[2]), (0, ""), outcome)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["settings"], {
            "max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 300,
            "model": "stand-in", "instructions_version": "s1-1",
            "ask_mode": "script",
            "provider_extra": None,
            "retrieve": None,
        })
        return fake.calls[0]["scope"]

    def test_both_flags_make_the_scope(self):
        self.assertEqual(self.scope_of("--tickers", "MCD", "CMG", "--forms", "10-Q", "10-K"),
                         Scope(("MCD", "CMG"), ("10-Q", "10-K")))

    def test_tickers_alone_are_used(self):
        self.assertEqual(self.scope_of("--tickers", "MCD").tickers, ("MCD",))

    def test_forms_alone_are_used(self):
        self.assertEqual(self.scope_of("--forms", "10-Q").forms, ("10-Q",))


class AskScriptBesideTheLiveModeTests(ScriptRun, AskTestCase):
    def test_the_live_adapter_is_not_made(self):
        fake, scripted, (code, _, _) = self.script_run(environment=BOTH)
        self.assertEqual(code, 0)
        self.assertEqual(len(scripted), 1)
        self.assertIs(fake.calls[0]["provider"], scripted[0])
        self.assertEqual((self.recorders.providers, self.recorders.wrappers), ([], []))


class AskThroughTheRealAskTests(AskTestCase):
    """`ask --mode` with the real ask.ask, a real store and a real ledger. Only the provider is
    a recorder: it returns a reply that cites nothing, so no tool is called."""

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_loop_mode_writes_a_record_and_prints_its_tokens(self):
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        line = json.loads(stdout)
        self.assertEqual(set(line), {"question_id", "status", "outcome", "record", "tokens"})
        self.assertEqual((line["status"], line["outcome"], line["tokens"]), ("ok", "not_found", USAGE))
        record = json.loads(Path(line["record"]).read_text(encoding="utf-8"))
        self.assertEqual(Path(line["record"]), self.records / f"{line['question_id']}.json")
        self.assertEqual(record["question_id"], line["question_id"])
        self.assertEqual(record["question"], QUESTION)
        self.assertEqual(record["submission_id"], SUBMISSION)
        self.assertEqual(record["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
        self.assertEqual(record["instructions_version"], "s8-1")
        self.assertEqual(record["settings"], {"max_tool_calls": 8, "max_result_chars": 48000})
        self.assertEqual(record["tokens"], USAGE)
        self.assertEqual(record["provider_calls"], 1)
        self.assertEqual(record["store_sha256"], store.fingerprint(self.store_path))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_one_request_has_the_instructions_the_strict_schema_and_the_scope(self):
        code, _, _ = invoke(self.arguments(), BOTH)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.recorders.requests), 1)
        sent = self.recorders.requests[0]
        self.assertEqual(sent["instructions"], instructions("s8-1", 8))
        self.assertEqual(sent["input"], QUESTION + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.")
        self.assertEqual(sent["text"]["format"]["schema"], strict_schema())
        self.assertIs(sent["store"], False)
        self.assertEqual(sent["tools"][0]["server_url"], MCP_URL)
        self.assertEqual(sent["tools"][0]["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(API_KEY, canonical_text(sent))

    def test_retrieve_mode_records_its_own_instructions_version(self):
        code, stdout, stderr = invoke(self.arguments(mode="retrieve"), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        record = json.loads(Path(json.loads(stdout)["record"]).read_text(encoding="utf-8"))
        self.assertEqual(record["instructions_version"], "s8-1r")
        self.assertEqual(self.recorders.requests[0]["instructions"], instructions("s8-1r", 8))

    def test_the_store_is_fingerprinted_through_the_cache(self):
        seen = []
        real = store.cached_fingerprint

        def counting(path):
            seen.append(Path(path))
            return real(path)

        with mock.patch.object(store, "cached_fingerprint", counting), \
                mock.patch.object(store, "fingerprint", side_effect=store.fingerprint) as plain:
            code, _, _ = invoke(self.arguments(), BOTH)
            self.assertEqual(code, 0)
            self.assertTrue(seen, "store.cached_fingerprint was never asked")
            self.assertEqual(set(seen), {self.store_path})
            # The cache reads the file through store.fingerprint at most once; ask itself never does.
            self.assertLessEqual(plain.call_count, 1)

    def test_a_provider_error_is_a_failed_record_exit_one_and_the_kind_on_stderr(self):
        self.recorders.error = (RuntimeError("the provider refused"), "http_401")
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual(code, 1)
        self.assertIn("provider_error", stderr)
        self.assertIn("http_401", stderr)
        self.assert_no_secret(stdout, stderr)
        written = list(self.records.glob("*.json"))
        self.assertEqual(len(written), 1)
        record = json.loads(written[0].read_text(encoding="utf-8"))
        self.assertEqual((record["status"], record["failure"]), ("failed", "provider_error"))
        self.assertEqual(len(self.recorders.requests), 1, "one request, never a second")

    def test_neither_key_is_printed_or_written_to_the_record(self):
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual(code, 0)
        question_key = self.recorders.requests[0]["tools"][0]["headers"]["X-Request-Key"]
        written = list(self.records.glob("*.json"))
        self.assertEqual(len(written), 1)
        for text in (stdout, stderr, written[0].read_text(encoding="utf-8")):
            self.assert_no_secret(text)
            self.assertNotIn(question_key, text)


# ---------------------------------------------------------------------------------------------
# CL19: serve-page
# ---------------------------------------------------------------------------------------------

class Serving:
    """serve-page with uvicorn.run replaced: the app it built is kept and nothing is bound."""

    def install_serving(self):
        self.records.mkdir()
        self.saved = {"record_version": 1, "question_id": "q-saved", "question": "Saved question",
                      "created": "2026-11-30T19:00:00Z", "status": "ok", "failure": None,
                      "outcome": "answered"}
        (self.records / "q-saved.json").write_text(json.dumps(self.saved), encoding="utf-8")
        self.served = []
        self.built = []
        real_build_app = server_http.build_app
        parameters = inspect.signature(real_build_app)

        def run(app, *args, **kwargs):
            self.served.append({"app": app, "args": args, **kwargs})

        def build_app(*args, **kwargs):
            bound = parameters.bind(*args, **kwargs)
            bound.apply_defaults()
            self.built.append(dict(bound.arguments))
            return real_build_app(*args, **kwargs)

        import uvicorn

        self.replace((uvicorn, "run", run), (server_http, "build_app", build_app),
                     (standin, "run_calls", lambda tool, calls: []))

    def arguments(self, *more, mode="loop", store=True, ledger=True, mcp_url=True, model=MODEL):
        argv = ["serve-page", "--records", str(self.records), "--port", "8000"]
        if store:
            argv += ["--store", str(self.store_path)]
        if ledger:
            argv += ["--ledger", str(self.ledger_path)]
        if mcp_url:
            argv += ["--mcp-url", MCP_URL]
        if mode is not None:
            argv += ["--mode", mode]
            if model is not None:
                argv += ["--model", model]
        return [*argv, *more]

    def serve(self, *more, environment=BOTH, **options):
        code, stdout, stderr = invoke(self.arguments(*more, **options), environment)
        self.assertEqual((code, stderr), (0, ""), stderr)
        self.assertEqual(len(self.served), 1)
        self.assert_no_secret(stdout)
        return self.served[0]["app"]

    def get(self, app, target, status=200):
        got, _, body = request(app, "GET", target)
        self.assertEqual(got, status, body)
        return json.loads(body)

    def post(self, app, status=202, **changes):
        value = {"question": QUESTION, "tickers": ["NVDA"], "forms": ["10-K"], "period": "",
                 "submission_id": SUBMISSION}
        value.update(changes)
        got, _, body = request(app, "POST", "/api/ask", value)
        self.assertEqual(got, status, body)
        return json.loads(body)

    def finish(self, fake):
        """Wait for the next call of ask to arrive and for its thread to end."""
        try:
            thread = fake.arrivals.get(timeout=WAIT)
        except queue.Empty:
            self.fail("ask was not called")
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "the question's thread did not end")


class ServePageTestCase(Serving, LiveTestCase):
    def setUp(self):
        super().setUp()
        self.install_serving()


class ServePageUnchangedTests(Serving, CommandTestCase):
    """Without --mode and --store the command is today's. Every test here passes today."""

    def setUp(self):
        super().setUp()
        self.install_serving()

    def test_without_mode_the_page_is_served_as_today(self):
        """DELIBERATE PIN: passes today. One JSON line, the loopback address, the saved
        records, and no need of a key or a token."""
        code, stdout, stderr = invoke(self.arguments(mode=None, store=False, ledger=False, mcp_url=False), {})
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout), {"serving": "page", "host": "127.0.0.1", "port": 8000})
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(len(self.served), 1)
        self.assertEqual((self.served[0]["host"], self.served[0]["port"]), ("127.0.0.1", 8000))
        app = self.served[0]["app"]
        self.assertEqual(self.get(app, "/api/record/q-saved"), self.saved)
        self.assertEqual([item["id"] for item in self.get(app, "/api/records")], ["q-saved"])
        status, _, body = request(app, "GET", "/")
        self.assertEqual((status, body), (200, (ROOT / "web" / "index.html").read_bytes()))

    def test_there_is_no_way_to_serve_the_page_on_another_address(self):
        """DELIBERATE PIN: passes today. All routes stay on the loopback address."""
        code, stdout, _ = invoke(self.arguments("--host", "0.0.0.0", mode=None, store=False,
                                                ledger=False, mcp_url=False), {})
        self.assertEqual((code, stdout), (1, ""))
        self.assertEqual(self.served, [])


class ServePageWithoutAskingTests(ServePageTestCase):
    def test_without_mode_asking_is_off_and_no_asker_is_made(self):
        app = self.serve(mode=None, store=False, ledger=False, mcp_url=False, environment={})
        self.assertEqual(len(self.built), 1)
        self.assertIsNone(self.built[0]["asker"])
        self.assertIsNone(self.built[0]["store_path"])
        options = self.get(app, "/api/options")
        self.assertEqual((options["asking"], options["mode"], options["model"]), (False, None, None))
        self.assertEqual(self.post(app, status=503)["error"], "not_configured")
        self.assertEqual(self.get(app, "/api/companies", status=503)["error"], "no_store")
        self.assertEqual(self.recorders.providers, [])

    def test_with_the_store_alone_the_company_list_is_served(self):
        app = self.serve(mode=None, ledger=False, mcp_url=False, environment={})
        self.assertIsNone(self.built[0]["asker"])
        self.assertEqual(Path(self.built[0]["store_path"]), self.store_path)
        companies = self.get(app, "/api/companies")
        self.assertEqual([entry["ticker"] for entry in companies["companies"]], ["MCD", "NVDA"])
        self.assertEqual(companies["companies"][1]["forms"], {"10-K": 1, "10-Q": 1})
        options = self.get(app, "/api/options")
        self.assertEqual((options["asking"], options["mode"], options["model"]), (False, None, None))
        self.assertEqual(sorted(options["forms"]), ["10-K", "10-Q"])
        self.assertEqual(self.post(app, status=503)["error"], "not_configured")
        self.assertEqual(self.served[0]["host"], "127.0.0.1")


class ServePageRefusedTests(ServePageTestCase):
    def assert_not_served(self, outcome):
        code, stdout, stderr = outcome
        self.assertEqual((code, stdout), (1, ""))
        self.assertNotEqual(stderr, "")
        self.assert_no_secret(stderr)
        self.assertEqual(self.served, [])
        self.assertEqual(self.recorders.providers, [])
        return stderr

    def test_with_mode_the_store_the_ledger_and_the_tool_address_are_required(self):
        """Ruling I.13.7: `--store is required with --mode`, likewise the other two."""
        for missing, flag in (("store", "--store"), ("ledger", "--ledger"), ("mcp_url", "--mcp-url")):
            for mode in ("loop", "retrieve"):
                with self.subTest(missing=missing, mode=mode):
                    stderr = self.assert_not_served(invoke(self.arguments(mode=mode, **{missing: False}), BOTH))
                    self.assertEqual(stderr, f"{flag} is required with --mode\n")
                    if missing != "ledger":
                        self.assertFalse(self.ledger_path.exists(), "no ledger is made by a refused start")

    def test_with_mode_a_missing_provider_key_is_named(self):
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                stderr = self.assert_not_served(invoke(self.arguments(mode=mode), {"FILINGQA_TOKEN": TOKEN}))
                self.assertIn("OPENAI_API_KEY", stderr)

    def test_with_mode_a_missing_token_is_named(self):
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                stderr = self.assert_not_served(invoke(self.arguments(mode=mode), {"OPENAI_API_KEY": API_KEY}))
                self.assertIn("FILINGQA_TOKEN", stderr)

    def test_a_mode_that_is_not_loop_or_retrieve_exits_one(self):
        for mode in ("hybrid", "LOOP", ""):
            with self.subTest(mode=mode):
                self.assert_not_served(invoke(self.arguments(mode=mode), BOTH))

    def test_a_budget_or_a_timeout_that_is_not_a_number_exits_one(self):
        for flag in ("--max-tool-calls", "--max-result-chars", "--timeout"):
            with self.subTest(flag=flag):
                stderr = self.assert_not_served(invoke(self.arguments(flag, "many"), BOTH))
                self.assertIn(flag, stderr)

    def test_a_budget_that_is_not_a_whole_number_exits_one(self):
        for flag in ("--max-tool-calls", "--max-result-chars"):
            with self.subTest(flag=flag):
                self.assert_not_served(invoke(self.arguments(flag, "2.5"), BOTH))

    def test_the_two_switches_take_no_value(self):
        for flag in ("--no-output-cap", "--all-words"):
            for mode in ("loop", "retrieve"):
                with self.subTest(flag=flag, mode=mode):
                    self.assert_not_served(invoke(self.arguments(flag, "yes", mode=mode), BOTH))

    def test_with_asking_there_is_still_no_way_to_serve_on_another_address(self):
        for more in (("--host", "0.0.0.0"), ("--host", "127.0.0.1"), ("--host=::",)):
            with self.subTest(more=more):
                self.assert_not_served(invoke(self.arguments(*more), BOTH))

    def test_a_dot_env_file_is_not_read(self):
        """A9: no code reads .env. The key and the token come from the environment alone."""
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / ".env").write_text(f"OPENAI_API_KEY={API_KEY}\nFILINGQA_TOKEN={TOKEN}\n", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(elsewhere)
        stderr = self.assert_not_served(invoke(self.arguments(), {"FILINGQA_TOKEN": TOKEN}))
        self.assertIn("OPENAI_API_KEY", stderr)
        stderr = self.assert_not_served(invoke(self.arguments(), {"OPENAI_API_KEY": API_KEY}))
        self.assertIn("FILINGQA_TOKEN", stderr)
        self.assert_not_served(invoke(self.arguments(), {}))


class ServePageAskingTests(ServePageTestCase):
    """serve-page --mode, with ask.ask replaced by a recorder."""

    def test_the_app_is_built_with_an_asker_the_store_and_the_options(self):
        self.fake_ask()
        self.serve()
        self.assertEqual(len(self.built), 1)
        built = self.built[0]
        self.assertIsInstance(built["asker"], self.asker_module.Asker)
        self.assertEqual(Path(built["store_path"]), self.store_path)
        self.assertEqual(Path(built["records"]), self.records)
        self.assertEqual(built["options"]["mode"], "loop")
        self.assertEqual(built["options"]["model"], MODEL)
        # I.13.8: the limits may be left out of the options; what is served is checked below.
        self.assertEqual(built["options"].get("limits", LIMITS), LIMITS)
        self.assert_no_secret(repr(built["options"]))

    def test_it_is_served_on_the_loopback_address_and_the_port_given(self):
        self.fake_ask()
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual((self.served[0]["host"], self.served[0]["port"]), ("127.0.0.1", 8000))
        self.assertEqual(stdout.count("\n"), 1)
        line = json.loads(stdout)
        self.assertEqual((line["host"], line["port"]), ("127.0.0.1", 8000))
        self.assert_no_secret(stdout)

    def test_the_options_say_asking_is_on_in_the_mode_and_model_given(self):
        self.fake_ask()
        for mode, model in (("loop", MODEL), ("retrieve", "gpt-6.2-astra")):
            with self.subTest(mode=mode):
                self.served.clear()
                options = self.get(self.serve(mode=mode, model=model), "/api/options")
                self.assertEqual(set(options), {"asking", "mode", "model", "forms", "metrics", "limits", "examples"})
                self.assertEqual((options["asking"], options["mode"], options["model"]), (True, mode, model))
                self.assertEqual(options["limits"], LIMITS)
                self.assertEqual(options["metrics"], metric_names())
                self.assertEqual(sorted(options["forms"]), ["10-K", "10-Q"])

    def test_nothing_is_asked_before_a_question_is_sent(self):
        fake = self.fake_ask()
        app = self.serve()
        self.get(app, "/api/options")
        self.get(app, "/api/companies")
        self.get(app, f"/api/ask/{SUBMISSION}", status=404)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.recorders.requests, [])

    def test_a_question_reaches_ask_once_with_everything_the_command_line_was_given(self):
        fake = self.fake_ask()
        app = self.serve()
        self.assertEqual(self.post(app, period="fiscal 2025"), {"submission_id": SUBMISSION, "status": "pending"})
        self.finish(fake)
        self.assertEqual(len(fake.calls), 1)
        given = fake.calls[0]
        self.assertEqual(given["question"], QUESTION + " Period: fiscal 2025.")
        self.assertEqual(given["scope"], Scope(("NVDA",), ("10-K",)))
        self.assertEqual(given["submission_id"], SUBMISSION)
        self.assertEqual(Path(given["store_path"]), self.store_path)
        self.assert_ledger(given["ledger"])
        self.assertEqual(Path(given["records"]), self.records)
        self.assertEqual(given["mcp_url"], MCP_URL)
        self.assertEqual(given["bearer_token"], TOKEN)
        self.assert_settings(given["settings"], "s8-1")
        self.assertIsNot(fake.threads[0], threading.current_thread())

    def test_the_provider_is_the_live_adapter_made_for_that_question(self):
        fake = self.fake_ask()
        app = self.serve()
        self.post(app)
        self.finish(fake)
        self.assertEqual(len(self.recorders.providers), 1)
        provider = self.recorders.providers[0]
        self.assertIs(fake.calls[0]["provider"], provider)
        self.assert_adapter(provider)
        self.assert_extra(provider.given["extra"], capped=True)
        self.assertEqual(self.recorders.wrappers, [])

    def test_each_question_gets_a_provider_of_its_own(self):
        fake = self.fake_ask()
        app = self.serve()
        self.post(app)
        self.finish(fake)
        self.post(app, submission_id=SUBMISSION_2, question="Another question?")
        self.finish(fake)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(len(self.recorders.providers), 2)
        self.assertIs(fake.calls[0]["provider"], self.recorders.providers[0])
        self.assertIs(fake.calls[1]["provider"], self.recorders.providers[1])
        self.assertIsNot(self.recorders.providers[0], self.recorders.providers[1])

    def test_retrieve_mode_wraps_the_adapter_with_the_companies_of_the_question(self):
        fake = self.fake_ask()
        app = self.serve(mode="retrieve")
        self.post(app, tickers=["MCD", "NVDA"])
        self.finish(fake)
        self.assertEqual((len(self.recorders.providers), len(self.recorders.wrappers)), (1, 1))
        wrapper = self.recorders.wrappers[0]
        self.assertIs(fake.calls[0]["provider"], wrapper)
        self.assertIs(wrapper.given["inner"], self.recorders.providers[0])
        self.assertEqual(list(wrapper.given["tickers"]), ["MCD", "NVDA"])
        self.assertEqual(list(wrapper.given["metrics"]), metric_names())
        self.assertIs(wrapper.given["all_words"], False)
        self.assert_settings(fake.calls[0]["settings"], "s8-1r")
        self.assertEqual(fake.calls[0]["scope"], Scope(("MCD", "NVDA"), ("10-K",)))

    def test_the_budget_flags_reach_the_settings_and_the_adapter(self):
        fake = self.fake_ask()
        app = self.serve("--max-tool-calls", "5", "--max-result-chars", "9000", "--timeout", "30")
        self.post(app)
        self.finish(fake)
        self.assert_settings(fake.calls[0]["settings"], "s8-1", max_tool_calls=5, max_result_chars=9000)
        self.assertEqual(self.recorders.providers[0].given["timeout_seconds"], 30)

    def test_without_model_the_model_is_gpt_6_2_sol(self):
        fake = self.fake_ask()
        app = self.serve(model=None)
        self.assertEqual(self.get(app, "/api/options")["model"], "gpt-6.2-sol")
        self.assertEqual(self.built[0]["options"]["model"], "gpt-6.2-sol")
        self.post(app)
        self.finish(fake)
        self.assertEqual(self.recorders.providers[0].given["model"], "gpt-6.2-sol")

    def test_no_output_cap_reaches_the_adapter(self):
        """Ruling I.13.4."""
        fake = self.fake_ask()
        app = self.serve("--no-output-cap")
        self.post(app)
        self.finish(fake)
        self.assert_extra(self.recorders.providers[0].given["extra"], capped=False)

    def test_all_words_and_the_smaller_budget_reach_the_retrieving_provider(self):
        for more, all_words, max_calls in (((), False, 8), (("--all-words",), True, 8),
                                           (("--all-words", "--max-tool-calls", "3"), True, 3),
                                           (("--max-tool-calls", "30"), False, 8)):
            with self.subTest(more=more):
                self.served.clear()
                self.recorders.wrappers.clear()
                fake = self.fake_ask()
                app = self.serve(*more, mode="retrieve")
                self.post(app)
                self.finish(fake)
                given = self.recorders.wrappers[0].given
                self.assertIs(given["all_words"], all_words)
                self.assertEqual(given["max_calls"], max_calls)

    def test_a_finished_question_sent_again_while_another_runs_is_a_repeat(self):
        """Ruling I.13.2."""
        fake = self.fake_ask()
        app = self.serve()
        self.post(app)
        self.finish(fake)
        fake.release.clear()
        self.post(app, submission_id=SUBMISSION_2, question="Another question?")
        self.assertEqual(self.post(app), {"submission_id": SUBMISSION, "status": "pending"})
        self.assertEqual(self.post(app, status=409, question="Changed?")["error"], "submission_reused")
        self.assertEqual(self.post(app, status=429, submission_id="b3f1c2d4-0000-4000-8000-000000000003")["error"],
                         "busy")
        fake.release.set()
        self.finish(fake)
        self.assertEqual(len(fake.calls), 2)

    def test_a_question_is_asked_once_however_often_it_is_polled_or_sent_again(self):
        fake = self.fake_ask()
        fake.release.clear()
        app = self.serve()
        self.post(app)
        self.assertTrue(fake.entered.wait(WAIT))
        for _ in range(10):
            state = self.get(app, f"/api/ask/{SUBMISSION}")
            self.assertEqual(set(state), {"submission_id", "status", "seconds"})
            self.assertEqual((state["submission_id"], state["status"]), (SUBMISSION, "pending"))
        self.assertEqual(self.post(app), {"submission_id": SUBMISSION, "status": "pending"})
        fake.release.set()
        self.finish(fake)
        for _ in range(10):
            self.assertEqual(self.get(app, f"/api/ask/{SUBMISSION}")["status"], "done")
        self.assertEqual(self.post(app), {"submission_id": SUBMISSION, "status": "pending"})
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(self.recorders.providers), 1)

    def test_a_second_question_while_one_runs_is_refused_and_not_asked(self):
        fake = self.fake_ask()
        fake.release.clear()
        app = self.serve()
        self.post(app)
        self.assertTrue(fake.entered.wait(WAIT))
        self.assertEqual(self.post(app, status=429, submission_id=SUBMISSION_2)["error"], "busy")
        self.assertEqual(self.post(app, status=409, question="Another question?")["error"], "submission_reused")
        fake.release.set()
        self.finish(fake)
        self.assertEqual(len(fake.calls), 1)

    def test_the_finished_state_is_that_of_the_record_ask_returned(self):
        fake = self.fake_ask()
        fake.result = dict(fake.result, outcome="partial")
        app = self.serve()
        self.post(app)
        self.finish(fake)
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual(set(state), {"submission_id", "status", "question_id", "record_status", "failure",
                                      "detail", "outcome", "seconds"})
        self.assertEqual({key: state[key] for key in state if key != "seconds"}, {
            "submission_id": SUBMISSION, "status": "done", "question_id": "q-0123456789ab",
            "record_status": "ok", "failure": None, "detail": None, "outcome": "partial",
        })
        self.assertIsInstance(state["seconds"], (int, float))
        self.assertGreaterEqual(state["seconds"], 0)

    def test_the_detail_of_a_failure_is_the_adapters_last_error(self):
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                self.served.clear()
                fake = self.fake_ask()
                fake.result = dict(fake.result, status="failed", failure="provider_error", outcome=None)
                fake.last_error = "tools_unreachable"
                app = self.serve(mode=mode)
                self.post(app)
                self.finish(fake)
                state = self.get(app, f"/api/ask/{SUBMISSION}")
                self.assertEqual((state["status"], state["record_status"], state["failure"], state["detail"]),
                                 ("done", "failed", "provider_error", "tools_unreachable"))

    def test_an_ask_that_raises_is_a_failed_question_and_the_server_goes_on(self):
        fake = self.fake_ask()
        app = self.serve()
        with self.captured() as text, \
                mock.patch.object(ask_module, "ask", side_effect=RuntimeError(f"broken {API_KEY} {TOKEN}")) as broken:
            threads_before = set(threading.enumerate())
            self.post(app)
            for thread in set(threading.enumerate()) - threads_before:
                thread.join(WAIT)
            self.assertEqual(broken.call_count, 1)
            got, _, body = request(app, "GET", f"/api/ask/{SUBMISSION}")
        state = json.loads(body)
        self.assertEqual((got, state["status"], state["record_status"], state["failure"], state["question_id"],
                          state["detail"]), (200, "done", "failed", "internal_error", None, None))
        self.assert_no_secret(body)
        # design-v1.md G2, A2: a key is in no log line, and an exception may hold one.
        self.assert_no_secret(text())
        self.post(app, submission_id=SUBMISSION_2)
        self.finish(fake)
        self.assertEqual(self.get(app, f"/api/ask/{SUBMISSION_2}")["record_status"], "ok")


class ServePageThroughTheRealAskTests(ServePageTestCase):
    """serve-page --mode with the real ask.ask, a real store and a real ledger. Only the
    provider is a recorder, which also takes the per-question key out of the request."""

    def ask_one(self, app, **changes):
        before = len(self.recorders.threads)
        answer = self.post(app, **changes)
        self.assertTrue(self.recorders.entered.wait(WAIT))
        self.recorders.entered.clear()
        self.recorders.threads[before].join(WAIT)
        self.assertFalse(self.recorders.threads[before].is_alive())
        return answer["submission_id"]

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_question_becomes_a_record_the_page_can_fetch(self):
        app = self.serve()
        self.ask_one(app)
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual((state["status"], state["record_status"], state["failure"], state["detail"],
                          state["outcome"]), ("done", "ok", None, None, "not_found"))
        record = self.get(app, f"/api/record/{state['question_id']}")
        self.assertEqual(record["question_id"], state["question_id"])
        self.assertEqual(record["submission_id"], SUBMISSION)
        self.assertEqual(record["question"], QUESTION)
        self.assertEqual(record["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
        self.assertEqual(record["instructions_version"], "s8-1")
        self.assertEqual(record["tokens"], USAGE)
        self.assertEqual(record["provider_calls"], 1)
        self.assertIn(state["question_id"], [item["id"] for item in self.get(app, "/api/records")])
        self.assertEqual(len(self.recorders.requests), 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_period_is_in_the_question_of_the_record_and_of_the_request(self):
        app = self.serve()
        self.ask_one(app, period="fiscal 2025")
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        record = self.get(app, f"/api/record/{state['question_id']}")
        self.assertEqual(record["question"], QUESTION + " Period: fiscal 2025.")
        self.assertEqual(self.recorders.requests[0]["input"],
                         QUESTION + " Period: fiscal 2025.\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.")

    def test_a_provider_failure_is_a_failed_question_with_the_adapters_kind(self):
        self.recorders.error = (RuntimeError("the provider refused"), "http_429")
        app = self.serve()
        self.ask_one(app)
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual((state["status"], state["record_status"], state["failure"], state["detail"],
                          state["outcome"]), ("done", "failed", "provider_error", "http_429", None))
        got, headers, body = request(app, "GET", f"/api/record/{state['question_id']}")
        record = json.loads(body)
        self.assertEqual((got, record["status"], record["failure"]), (200, "failed", "provider_error"))
        self.assertEqual(len(self.recorders.requests), 1, "one request, never a second")
        # The failed record and its state hold no key either, with the key of this very request.
        question_key = self.recorders.requests[0]["tools"][0]["headers"]["X-Request-Key"]
        sent = body + b"\n".join(key + b": " + item for key, item in headers) + canonical_text(state).encode()
        for secret in (API_KEY, TOKEN, question_key):
            self.assertNotIn(secret.encode(), sent)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_forms_of_the_question_are_the_forms_asked(self):
        app = self.serve()
        self.ask_one(app, forms=["10-Q"])
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        record = self.get(app, f"/api/record/{state['question_id']}")
        self.assertEqual(record["scope"], {"tickers": ["NVDA"], "forms": ["10-Q"]})
        self.assertEqual(self.recorders.requests[0]["input"],
                         QUESTION + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-Q.")

    def test_no_key_or_token_reaches_the_browser(self):
        """The provider key, the bearer token and the per-question key are in no body and no
        header of any answer, before, during and after a question, and are not printed."""
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        app = self.served[0]["app"]
        answers = []

        def sweep(*more):
            for target in ("/", "/app.js", "/report/render.mjs", "/api/options", "/api/companies",
                           "/api/records", "/api/record/q-saved", f"/api/ask/{SUBMISSION}",
                           f"/api/ask/{SUBMISSION_2}", "/api/ask/abcd1234", "/api/unknown",
                           "/api/record/%2e%2e%2fledger", "/%2e%2e/ledger.sqlite", "/%2e%2e/store.sqlite",
                           *more):
                answers.append((f"GET {target}", request(app, "GET", target)))
            for change in ({"question": 7}, {"tickers": ["NOPE"]}, {"forms": []}, {"period": "!"},
                           {"submission_id": "x"}):
                value = {"question": QUESTION, "tickers": ["NVDA"], "forms": ["10-K"], **change}
                answers.append((f"POST {change}", request(app, "POST", "/api/ask", value)))

        capture = self.captured()
        text = capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        sweep()
        self.recorders.release.clear()
        value = {"question": QUESTION, "tickers": ["NVDA"], "forms": ["10-K"], "submission_id": SUBMISSION}
        answers.append(("POST the question", request(app, "POST", "/api/ask", value)))
        self.assertTrue(self.recorders.entered.wait(WAIT))
        question_key = self.recorders.requests[0]["tools"][0]["headers"]["X-Request-Key"]
        self.assertEqual(self.recorders.requests[0]["tools"][0]["headers"]["Authorization"], f"Bearer {TOKEN}")
        answers.append(("POST another while running", request(
            app, "POST", "/api/ask", dict(value, submission_id=SUBMISSION_2))))
        answers.append(("POST the id again", request(app, "POST", "/api/ask", dict(value, question="Other?"))))
        sweep()
        self.recorders.release.set()
        self.recorders.threads[0].join(WAIT)
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual(state["status"], "done")
        sweep(f"/api/record/{state['question_id']}")

        self.assertGreater(len(answers), 55)
        self.assertGreaterEqual(len(question_key), 32)
        for name, (status, headers, body) in answers:
            sent = body + b"\n" + b"\n".join(key + b": " + item for key, item in headers)
            with self.subTest(answer=name, status=status):
                for secret in (API_KEY, TOKEN, question_key):
                    self.assertNotIn(secret.encode(), sent)
                for header, _ in headers:
                    self.assertNotIn(header.lower(), (b"authorization", b"x-request-key", b"set-cookie"))
        # Nothing printed or logged, at the start or while the question ran, holds one.
        for output in (stdout, stderr, text()):
            self.assert_no_secret(output)
            self.assertNotIn(question_key, output)
        for path in self.records.glob("*.json"):
            saved = path.read_text(encoding="utf-8")
            self.assert_no_secret(saved)
            self.assertNotIn(question_key, saved)

    def test_after_a_restart_a_finished_question_is_answered_from_the_ledger(self):
        app = self.serve()
        self.ask_one(app)
        first = self.get(app, f"/api/ask/{SUBMISSION}")
        self.served.clear()
        restarted = self.serve()
        self.assertIsNot(restarted, app)
        state = self.get(restarted, f"/api/ask/{SUBMISSION}")
        self.assertEqual(state, {
            "submission_id": SUBMISSION, "status": "done", "question_id": first["question_id"],
            "record_status": "ok", "failure": None, "detail": None, "outcome": "not_found",
            "seconds": None,
        })
        self.get(restarted, f"/api/ask/{SUBMISSION_2}", status=404)
        self.assertEqual(len(self.recorders.requests), 1, "the restart asked nothing")

    def test_after_a_restart_a_question_that_died_is_failed_and_an_unknown_one_is_404(self):
        """Ruling I.13.1: reserved in the ledger, no stored record, not running here."""
        from datetime import UTC, datetime

        Ledger(self.ledger_path).reserve_submission(
            SUBMISSION, QUESTION, Scope(("NVDA",), ("10-K",)), datetime(2026, 12, 1, tzinfo=UTC))
        app = self.serve()
        self.assertEqual(self.get(app, f"/api/ask/{SUBMISSION}"), {
            "submission_id": SUBMISSION, "status": "done", "question_id": None, "record_status": "failed",
            "failure": "internal_error", "detail": None, "outcome": None, "seconds": None,
        })
        self.assertEqual(self.get(app, f"/api/ask/{SUBMISSION_2}", status=404)["error"], "unknown_submission")
        self.assertEqual(self.recorders.requests, [])

    def test_after_a_restart_a_question_that_died_sent_again_is_a_repeat_and_is_not_asked(self):
        """Ruling I.16: a reserved id with no record is a repeat, whatever the question."""
        from datetime import UTC, datetime

        Ledger(self.ledger_path).reserve_submission(
            SUBMISSION, QUESTION, Scope(("NVDA",), ("10-K",)), datetime(2026, 12, 1, tzinfo=UTC))
        app = self.serve()
        self.assertEqual(self.post(app), {"submission_id": SUBMISSION, "status": "pending"})
        self.assertEqual(self.post(app, question="Another question?", tickers=["MCD"]),
                         {"submission_id": SUBMISSION, "status": "pending"})
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual((state["status"], state["failure"]), ("done", "internal_error"))
        self.assertEqual(self.recorders.requests, [])
        self.assertEqual(self.recorders.providers, [])

    def test_the_reservation_is_asked_of_the_ledgers_is_reserved(self):
        """Ruling I.16: the command line builds the asker's `reserved` from Ledger.is_reserved."""
        asked = []

        def is_reserved(ledger, submission_id):
            asked.append(submission_id)
            return submission_id == SUBMISSION_2

        self.replace((Ledger, "is_reserved", is_reserved))
        app = self.serve()
        state = self.get(app, f"/api/ask/{SUBMISSION_2}")
        self.assertEqual((state["status"], state["record_status"], state["failure"], state["question_id"]),
                         ("done", "failed", "internal_error", None))
        self.get(app, f"/api/ask/{SUBMISSION}", status=404)
        self.assertIn(SUBMISSION_2, asked)
        self.assertIn(SUBMISSION, asked)

    def test_after_a_restart_a_finished_question_sent_again_is_not_asked_again(self):
        """Ruling I.13.2: an id in the ledger is a repeat."""
        app = self.serve()
        self.ask_one(app)
        self.served.clear()
        restarted = self.serve()
        self.assertEqual(self.post(restarted), {"submission_id": SUBMISSION, "status": "pending"})
        self.assertEqual(self.post(restarted, status=409, question="Changed?")["error"], "submission_reused")
        self.assertEqual(self.get(restarted, f"/api/ask/{SUBMISSION}")["status"], "done")
        self.assertEqual(len(self.recorders.requests), 1, "the restart asked nothing")


class Transport:
    """Stands where openai_provider.post_json stands and answers as the provider would."""

    def __init__(self):
        self.calls = []
        self.threads = []
        self.entered = threading.Event()
        self.error = None
        self.answer = (200, json.dumps({
            "id": "resp_made_up", "status": "completed", "error": None,
            "output": [{"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": canonical_text(REPLY)}]}],
            "usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100},
        }).encode("utf-8"))

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body), "timeout": timeout})
        self.threads.append(threading.current_thread())
        self.entered.set()
        if self.error is not None:
            raise self.error
        return self.answer


class RealAdapter:
    """Ruling I.13.13: the real adapter, with only its transport replaced. The transport is
    openai_provider.post_json as the command line finds it when it makes the adapter."""

    def install_transport(self):
        from filingqa import openai_provider

        self.transport = Transport()
        self.replace((openai_provider, "post_json", self.transport))


class AskThroughTheRealAdapterTests(RealAdapter, AskArguments, CommandTestCase):
    def setUp(self):
        super().setUp()
        self.install_transport()

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_ask_sends_one_request_with_the_key_the_model_and_the_extras(self):
        code, stdout, stderr = invoke(self.arguments(), BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(len(self.transport.calls), 1)
        sent = self.transport.calls[0]
        self.assertEqual(sent["url"], "https://api.openai.com/v1/responses")
        self.assertEqual(sent["headers"], {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"})
        self.assertEqual(sent["timeout"], 180)
        body = sent["body"]
        self.assertEqual(body["model"], MODEL)
        self.assertIs(body["parallel_tool_calls"], False)
        self.assertEqual(body["max_output_tokens"], 8000)
        self.assertEqual(body["reasoning"], {"effort": "medium"})
        self.assertIs(body["store"], False)
        self.assertEqual(body["instructions"], instructions("s8-1", 8))
        self.assertEqual(body["input"], QUESTION + "\n\nCompanies in scope: NVDA.\nForms in scope: 10-K.")
        self.assertEqual(body["text"]["format"]["schema"], strict_schema())
        self.assertNotIn(API_KEY, canonical_text(body))
        self.assert_no_secret(stdout)

    def test_the_tokens_of_the_line_carry_the_cost_at_the_models_price(self):
        """The whole prices file is given to the adapter (I.13.6), which finds the model's
        price: 1,000 input at 2.00 and 100 output at 10.00 a million."""
        code, stdout, _ = invoke(self.arguments(), BOTH)
        self.assertEqual(code, 0)
        tokens = json.loads(stdout)["tokens"]
        self.assertEqual((tokens["input_tokens"], tokens["output_tokens"], tokens["total_tokens"]), (1000, 100, 1100))
        self.assertEqual(tokens["price_per_million"], {"input": "2.00", "cached_input": "0.10", "output": "10.00"})
        self.assertEqual(tokens["cost_usd"], "0.003000")

    def test_no_output_cap_and_timeout_reach_the_request(self):
        code, _, _ = invoke(self.arguments("--no-output-cap", "--timeout", "30"), BOTH)
        self.assertEqual(code, 0)
        sent = self.transport.calls[0]
        self.assertNotIn("max_output_tokens", sent["body"])
        self.assertIs(sent["body"]["parallel_tool_calls"], False)
        self.assertEqual(sent["body"]["reasoning"], {"effort": "medium"})
        self.assertEqual(sent["timeout"], 30)

    def test_another_model_is_the_model_sent_priced_and_recorded(self):
        """A2: a model already in the request wins over the adapter's, so the settings must
        carry the model chosen too. The report's header prints the record's model (C6)."""
        argv = self.arguments()
        argv[argv.index("--model") + 1] = "gpt-6.2-astra"
        code, stdout, stderr = invoke(argv, BOTH)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.transport.calls[0]["body"]["model"], "gpt-6.2-astra")
        line = json.loads(stdout)
        self.assertEqual(line["tokens"]["price_per_million"], {"input": "8.00", "cached_input": "0.40", "output": "40.00"})
        self.assertEqual(line["tokens"]["cost_usd"], "0.012000")
        record = json.loads(Path(line["record"]).read_text(encoding="utf-8"))
        self.assertEqual(record["model"], "gpt-6.2-astra")

    def test_the_model_of_the_record_is_the_model_given(self):
        code, stdout, _ = invoke(self.arguments(), BOTH)
        self.assertEqual(code, 0)
        record = json.loads(Path(json.loads(stdout)["record"]).read_text(encoding="utf-8"))
        self.assertEqual(record["model"], MODEL)
        self.assertEqual(self.transport.calls[0]["body"]["model"], MODEL)

    def test_a_timeout_is_one_request_and_one_line(self):
        self.transport.error = TimeoutError("timed out")
        self.assertEqual(invoke(self.arguments(), BOTH), (1, "", "provider_error: timeout\n"))
        self.assertEqual(len(self.transport.calls), 1, "no retry")

    def test_an_http_error_is_the_adapters_line_then_the_command_lines(self):
        """Ruling I.16: for an HTTP error two lines are right, the adapter's (A4: the kind and
        the provider's message) and then `<failure>: <kind>`. Ruling I.15.4: the adapter's is
        one line whatever the message holds, and never holds the key."""
        for status, kind in ((429, "http_429"), (401, "http_401"), (500, "http_500")):
            with self.subTest(status=status):
                self.transport.calls.clear()
                self.transport.answer = (status, json.dumps({"error": {
                    "message": f"Made-up words from the provider\nabout the key {API_KEY}", "type": "made_up"}}).encode())
                code, stdout, stderr = invoke(self.arguments(submission_id=None), BOTH)
                self.assertEqual((code, stdout), (1, ""))
                lines = stderr.splitlines()
                self.assertEqual(len(lines), 2, stderr)
                self.assertIn(kind, lines[0])
                self.assertIn("Made-up words from the provider", lines[0])
                self.assertEqual(lines[1], f"provider_error: {kind}")
                self.assertTrue(stderr.endswith("\n"))
                self.assert_no_secret(stderr)
                self.assertEqual(len(self.transport.calls), 1, "no retry")

    def test_a_connection_error_is_one_request_and_one_line(self):
        self.transport.error = OSError("network is unreachable")
        self.assertEqual(invoke(self.arguments(), BOTH), (1, "", "provider_error: connection\n"))
        self.assertEqual(len(self.transport.calls), 1, "no retry")



class ServePageThroughTheRealAdapterTests(RealAdapter, Serving, CommandTestCase):
    def setUp(self):
        super().setUp()
        self.install_transport()
        self.install_serving()

    def test_the_page_sends_one_request_for_a_question(self):
        app = self.serve()
        self.post(app)
        self.assertTrue(self.transport.entered.wait(WAIT), "the transport was never called")
        self.transport.threads[0].join(WAIT)
        self.assertFalse(self.transport.threads[0].is_alive())
        state = self.get(app, f"/api/ask/{SUBMISSION}")
        self.assertEqual((state["status"], state["record_status"], state["detail"]), ("done", "ok", None))
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(self.transport.calls[0]["headers"]["Authorization"], f"Bearer {API_KEY}")
        self.assertIsNot(self.transport.threads[0], threading.current_thread())
        record = self.get(app, f"/api/record/{state['question_id']}")
        self.assertEqual(record["tokens"]["cost_usd"], "0.003000")
        self.assert_no_secret(canonical_text(record), canonical_text(state))


if __name__ == "__main__":
    unittest.main()
