"""CL34–CL36 at the ask.ask, WorkflowProvider and serve-page callback boundaries."""

import argparse
import inspect
import io
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import filingqa
from tests.support.s1b import build_store, filing


ONE = "How did Apple describe demand?"
THREE = "Compare demand at AAPL, AMD and NVDA."
SECTOR = "What changed for semiconductor companies?"
THEME = "Which companies discussed freight costs?"
BANKS = ("JPM", "FITB", "USB", "MTB", "HBAN", "BAC", "WFC", "TFC", "PNC")
EIGHT_NAMED = "Compare demand at " + ", ".join(BANKS[:8]) + "."
# Two semiconductor companies fit directly. Nine banks need nine sizing calls.
CASES = ((ONE, (), 1, 0, 9), (THREE, (), 3, 0, 27), (SECTOR, (), 2, 0, 18),
         (EIGHT_NAMED, (), 8, 0, 72), ("What changed for banks?", (), 8, 3, 84),
         (THEME, (), 8, 3, 75), (THEME, ("AMD",), 1, 0, 9))
OK = {"question_id": "q-0123456789ab", "status": "ok", "outcome": "partial",
      "failure": None, "tokens": None, "workflow": {"stop": None}}
STOP = {"step": "gather", "cause": "max_result_chars", "tool": "search_text", "sequence": 4,
        "calls": 3, "chars": 8901, "limits": {"max_tool_calls": 17, "max_result_chars": 48001},
        "detail": "The character budget (48001) leaves no room for this call and one selection per company.",
        "answer_sent": True}
STOP_LINE = "workflow stopped at gather: max_result_chars (3 of 17 calls, 8901 of 48001 characters)"
CALL_STOP = {**STOP, "cause": "max_tool_calls", "sequence": 5, "calls": 4,
             "limits": {"max_tool_calls": 7, "max_result_chars": 864000},
             "detail": "The tool-call budget (7) leaves no slot for this call and one selection per company."}
CALL_LINE = "workflow stopped at gather: max_tool_calls (4 of 7 calls, 8901 of 864000 characters)"
NO_COMPANIES = {"step": "candidates", "cause": "no_companies", "tool": "search_text", "sequence": 1,
                "calls": 1, "chars": 43, "limits": {"max_tool_calls": 75, "max_result_chars": 2400000},
                "detail": "No company matched the question.", "answer_sent": False}
EMPTY_LINE = "workflow stopped at candidates: no_companies (1 of 75 calls, 43 of 2400000 characters)"
LIMITS = ("max_tool_calls", "max_result_chars")
STOPS = ((THREE, "partial", STOP, STOP_LINE), (THEME, "not_found", NO_COMPANIES, EMPTY_LINE),
         (THREE, "partial", CALL_STOP, CALL_LINE))


def unload_package():
    return {key: sys.modules.pop(key) for key in tuple(sys.modules)
            if key == "filingqa" or key.startswith("filingqa.")}


class CommandCase(unittest.TestCase):
    round_limit = None

    def setUp(self):
        self.enterContext(patch.object(os, "environ", {
            "ANTHROPIC_API_KEY": "offline-helper", "OPENAI_API_KEY": "offline-answer",
            "FILINGQA_TOKEN": "offline-token",
        }))
        for target, name in ((socket, "getaddrinfo"), (socket.socket, "connect"),
                             (socket.socket, "connect_ex")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("network access")))

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(folder))
        store = build_store(folder / "store.sqlite", [
            filing(f"0000000001-26-{i:06d}", ticker, "10-K", "2026-02-10", ["Demand rose."])
            for i, ticker in enumerate(("AAPL", "AMD", "NVDA", *BANKS), 1)
        ])
        self.live = ["--store", str(store), "--ledger", str(folder / "ledger.sqlite"),
                     "--records", str(folder / "records"), "--mcp-url", "http://127.0.0.1:9/mcp"]

        # The shipped workflow prompt may have no placeholder. Install an observable
        # template in a private package before import, including for import-time readers.
        package = shutil.copytree(Path(filingqa.__file__).parent, folder / "filingqa",
                                  ignore=shutil.ignore_patterns("__pycache__", ".env*", "*.env"))
        resources = package / "resources"
        if self.round_limit is not None:
            path = resources / "workflow.json"
            config = json.loads(path.read_text(encoding="utf-8"))
            config["defaults"]["bounds"]["rounds"] = self.round_limit
            path.write_text(json.dumps(config), encoding="utf-8")
        path = resources / "instructions.json"
        entries = json.loads(path.read_text(encoding="utf-8"))
        for entry in entries.values():
            entry["text"] = "Call limit = {max_tool_calls}."
        path.write_text(json.dumps(entries), encoding="utf-8")
        saved = unload_package()

        def restore():
            unload_package()
            sys.modules.update(saved)

        self.addCleanup(restore)
        self.enterContext(patch.object(sys, "path", [str(folder), *sys.path]))
        from filingqa import ask, asker, openai_provider, retrieve_first, server_http
        from filingqa.tools import Scope

        self.scope = Scope
        self.ask = self.enterContext(patch.object(ask, "ask", autospec=True, return_value=OK))
        adapter = self.enterContext(patch.object(openai_provider, "OpenAIProvider", autospec=True))
        self.adapter = adapter.return_value
        self.adapter.last_error = None
        self.retrieve = self.enterContext(patch.object(retrieve_first, "RetrieveFirstProvider", autospec=True))

        def workflow(inner, table, helpers, settings):
            return SimpleNamespace(settings=settings, last_error=None)

        self.enterContext(patch.object(retrieve_first, "WorkflowProvider", workflow))
        if self.round_limit is not None:
            self.derive = self.enterContext(patch.object(
                retrieve_first, "workflow_budget", create=True,
                wraps=getattr(retrieve_first, "workflow_budget", None),
            ))
        self.enterContext(patch.object(asker, "Asker", side_effect=lambda run, **kwargs: run))
        self.page = self.enterContext(patch.object(server_http, "build_app", autospec=True))
        self.enterContext(patch("uvicorn.run", autospec=True))
        from filingqa import cli

        self.cli = cli

    def invoke(self, argv, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli.main(argv)
        self.assertEqual(code, status, err.getvalue())
        return out.getvalue(), err.getvalue()

    def question(self, question, *flags, tickers=(), mode="workflow", status=0):
        narrowing = ["--tickers", *tickers] if tickers else []
        return self.invoke(["ask", *self.live, "--mode", mode, "--question", question,
                            *narrowing, *flags], status)

    def page_run(self, *flags, mode="workflow"):
        with patch("filingqa.standin.run_calls", return_value=[]):
            self.invoke(["serve-page", *self.live, "--port", "8080", "--mode", mode, *flags])
        return self.page.call_args.kwargs["asker"]

    def submit(self, run, question, tickers=()):
        before = self.ask.call_count
        scope = self.scope(tickers, ("10-Q",))
        submission_id = f"submission-{before}"
        result = run(question, scope, submission_id)
        self.assertEqual(self.ask.call_count, before + 1)
        given = self.given()
        self.assertEqual((given["question"], given["scope"], given["submission_id"]),
                         (question, scope, submission_id))
        return result

    def given(self):
        call = self.ask.call_args
        return inspect.signature(self.ask).bind(*call.args, **call.kwargs).arguments

    def parsed_limits(self, invoke):
        parse = argparse.ArgumentParser.parse_args
        seen = []

        def capture(parser, *args, **kwargs):
            namespace = parse(parser, *args, **kwargs)
            seen.append(tuple(getattr(namespace, key) for key in LIMITS))
            return namespace

        with patch.object(argparse.ArgumentParser, "parse_args", capture):
            invoke()
        return seen[-1]


class WorkflowBudgetTests(CommandCase):
    def check_budget(self, companies, candidates, calls, effective=None):
        given = self.given()
        settings = given["settings"]
        chars = calls * 32000
        expected_calls, expected_chars = effective or (calls, chars)
        self.assertEqual(tuple(settings[key] for key in LIMITS), (expected_calls, expected_chars))
        self.assertEqual(settings.get("per_call"), 32000)
        self.assertEqual(given["provider"].settings["budget"], {
            "max_tool_calls": expected_calls, "max_result_chars": expected_chars, "per_call": 32000,
            "derived": {"companies": companies, "candidate_searches": candidates,
                        "max_tool_calls": calls, "max_result_chars": chars},
        })
        self.assertNotIn("budget", settings["retrieve"])
        self.assertEqual(settings["instructions"], f"Call limit = {expected_calls}.")

    def test_omitted_budget_flags_parse_as_none(self):
        for command in (lambda: self.question(ONE), self.page_run):
            with self.subTest(command=command.__name__):
                self.assertEqual(self.parsed_limits(command), (None, None))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_ask_budgets_by_question_and_scope(self):
        for question, tickers, companies, candidates, calls in CASES:
            with self.subTest(question=question, tickers=tickers):
                self.question(question, tickers=tickers)
                self.assertEqual(self.given()["question"], question)
                self.assertEqual(self.given()["scope"], self.scope(tickers, ("10-K", "10-Q")))
                self.check_budget(companies, candidates, calls)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_unscoped_question_after_catalog_load_failure(self):
        # CL28 continues without a table. Our reading of C2 uses the theme ceiling.
        flags = ("--companies", "missing-catalog.json")
        self.question(ONE, *flags)
        self.check_budget(8, 3, 75)
        self.submit(self.page_run(*flags), ONE)
        self.check_budget(8, 3, 75)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_page_recomputes_for_each_submission(self):
        run = self.page_run()
        fingerprints = []
        for question, tickers, companies, candidates, calls in CASES:
            with self.subTest(question=question, tickers=tickers):
                self.submit(run, question, tickers)
                fingerprints.append(json.dumps(self.given()["settings"]["retrieve"], sort_keys=True))
                self.check_budget(companies, candidates, calls)
        self.assertEqual(len(set(fingerprints)), 1, "per-question limits leaked into the setup fingerprint")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_flags_clamp_independently(self):
        for flags, expected in [
            (["--max-tool-calls", "8"], (8, 288000)),
            (["--max-result-chars", "287999"], (9, 287999)),
            (["--max-tool-calls", "10", "--max-result-chars", "287999"], (9, 287999)),
            (["--max-tool-calls", "8", "--max-result-chars", "288001"], (8, 288000)),
        ]:
            for command in ("ask", "serve-page"):
                with self.subTest(command=command, flags=flags):
                    if command == "ask":
                        self.question(ONE, *flags)
                    else:
                        self.submit(self.page_run(*flags), ONE)
                    self.check_budget(1, 0, 9, expected)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_page_reapplies_original_flags_after_a_smaller_question(self):
        run = self.page_run("--max-tool-calls", "10", "--max-result-chars", "300000")
        self.submit(run, ONE)
        self.check_budget(1, 0, 9)
        self.submit(run, THREE)
        self.check_budget(3, 0, 27, (10, 300000))


class ConfiguredBudgetTests(CommandCase):
    round_limit = 1

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_loaded_bounds_determine_the_budget_before_ask(self):
        # M1: three companies, one round of up to four needs, and a selection each.
        run = self.page_run()
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                self.derive.reset_mock()
                if command == "ask":
                    self.question(THREE)
                else:
                    self.submit(run, THREE)
                settings = self.given()["settings"]
                self.assertEqual(tuple(settings[key] for key in LIMITS), (15, 480000))
                self.derive.assert_called()

    def test_each_command_uses_the_helper_result(self):
        # A distinctive RF11 result makes an independent CLI calculation observable.
        inputs = []
        derived = {"companies": 1, "candidate_searches": 0, "max_tool_calls": 3,
                   "max_result_chars": 96000}

        def derive(table, question, scope_tickers, bounds, per_call=32000):
            inputs.append((table, question, tuple(scope_tickers), bounds.rounds, per_call))
            return derived.copy()

        self.derive.side_effect = derive
        run = self.page_run()
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                inputs.clear()
                if command == "ask":
                    self.question(THEME, tickers=("AMD",))
                else:
                    self.submit(run, THEME, ("AMD",))
                given = self.given()
                settings = given["settings"]
                self.assertTrue(inputs, "CLI did not call workflow_budget for this question")
                matched = [(text, tickers, rounds, allowance)
                           for table, text, tickers, rounds, allowance in inputs
                           if table == settings["companies"]]
                self.assertIn((THEME, ("AMD",), 1, 32000), matched)
                self.assertEqual(tuple(settings[key] for key in LIMITS), (3, 96000))
                self.assertEqual(given["provider"].settings["budget"]["derived"], derived)


class OtherModeBudgetTests(CommandCase):
    def check_limits(self, expected):
        settings = self.given()["settings"]
        self.assertEqual(tuple(settings[key] for key in LIMITS), expected)
        self.assertEqual(settings["instructions"], f"Call limit = {expected[0]}.")

    def test_no_flag_defaults_and_typed_limits(self):
        """DELIBERATE PIN. Read each mode without flags so CL32 can change its defaults."""
        self.ask.return_value = dict(OK, workflow=None)
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                parsed = self.parsed_limits(lambda: self.question(ONE, mode=mode))
                effective = tuple(self.given()["settings"][key] for key in LIMITS)
                self.assertIn(effective, ((12, 40000), (8, 48000)))
                for raw, value in zip(parsed, effective, strict=True):
                    self.assertIs(type(value), int)
                    self.assertGreater(value, 0)
                    if raw is not None:
                        self.assertEqual(value, raw)
                _, err = self.question(THEME, mode=mode)
                self.assertEqual(err, "")
                self.check_limits(effective)
                self.submit(self.page_run(mode=mode), THREE)
                self.check_limits(effective)
                # These explicit values exceed the workflow ceiling for ONE.
                flags = ["--max-tool-calls", "31", "--max-result-chars", "987654"]
                self.question(ONE, *flags, mode=mode)
                self.check_limits((31, 987654))
                self.submit(self.page_run(*flags, mode=mode), ONE)
                self.check_limits((31, 987654))

    def test_retrieve_provider_call_cap(self):
        """DELIBERATE PIN. The retrieve wrapper gets at most eight calls on either path."""
        self.ask.return_value = dict(OK, workflow=None)
        run_signature = inspect.signature(self.retrieve)
        for flags, expected in (((), 8), (("--max-tool-calls", "31"), 8), (("--max-tool-calls", "3"), 3)):
            for command in ("ask", "serve-page"):
                with self.subTest(command=command, flags=flags):
                    self.retrieve.reset_mock()
                    if command == "ask":
                        self.question(ONE, *flags, mode="retrieve")
                    else:
                        self.submit(self.page_run(*flags, mode="retrieve"), ONE)
                    self.retrieve.assert_called_once()
                    call = self.retrieve.call_args
                    bound = run_signature.bind(*call.args, **call.kwargs)
                    bound.apply_defaults()
                    self.assertEqual(bound.arguments["max_calls"], expected)


class WorkflowDiagnosticTests(CommandCase):
    def fail_during_ask(self, record, detail):
        def fail(*args, **kwargs):
            given = inspect.signature(self.ask).bind(*args, **kwargs).arguments
            given["provider"].last_error = detail
            return record

        self.adapter.last_error = "adapter-only"
        self.ask.side_effect = fail

    def test_failure_prints_workflow_provider_detail(self):
        detail = "workflow gather: RuntimeError: offline-answer\nmissing batch"
        for trace in (None, {"stop": STOP}):
            for error, line in ((detail, "provider_error: workflow gather: RuntimeError: [key] missing batch"),
                                (None, "provider_error")):
                with self.subTest(trace=trace, error=error):
                    record = dict(OK, workflow=trace, status="failed", failure="provider_error", outcome=None)
                    self.fail_during_ask(record, error)
                    out, err = self.question(ONE, status=1)
                    self.assertEqual(out, "")
                    self.assertEqual(err, line + "\n")

    def test_page_returns_failed_record_and_provider_detail(self):
        run = self.page_run()
        detail = "workflow gather: RuntimeError: missing batch"
        for trace in (None, {"stop": STOP}):
            with self.subTest(trace=trace):
                record = dict(OK, workflow=trace, status="failed", failure="provider_error", outcome=None)
                self.fail_during_ask(record, detail)
                self.check_page_result(run, ONE, record, detail, [])

    def test_ok_stop_prints_once_on_stderr(self):
        for question, outcome, stop, expected in STOPS:
            with self.subTest(cause=stop["cause"]):
                record = dict(OK, outcome=outcome, workflow={"stop": stop})
                self.ask.return_value = record
                out, err = self.question(question)
                self.assertEqual(err, expected + "\n")
                self.assertTrue(out.strip(), "missing success summary on stdout")
                self.assertEqual(json.loads(out), {
                    "question_id": record["question_id"], "outcome": outcome, "status": "ok",
                    "record": str(self.given()["records"] / f"{record['question_id']}.json"),
                    "tokens": record["tokens"],
                })

    def test_ok_null_stop_is_quiet(self):
        """DELIBERATE PIN. A completed workflow with a null stop prints no diagnostic."""
        out, err = self.question(ONE)
        self.assertEqual(err, "")
        self.assertNotIn("workflow stopped", out)

    def check_page_result(self, run, question, record, detail, expected):
        # Accept either the server process's console or a Python log record.
        events = []
        handler = logging.Handler()
        handler.emit = lambda item: events.append(item.getMessage())
        console = io.StringIO()
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.DEBUG)
        with patch.object(root, "handlers", [handler]), \
                redirect_stderr(console), redirect_stdout(console):
            returned = self.submit(run, question)
        lines = events + console.getvalue().splitlines()
        self.assertEqual([line for line in lines if "workflow stopped" in line], expected)
        self.assertEqual(returned, (record, detail))

    def test_page_logs_the_stop_for_its_question(self):
        run = self.page_run()
        for question, outcome, stop, expected in (*STOPS, (ONE, "partial", None, None)):
            with self.subTest(question=question, stop=stop):
                record = dict(OK, outcome=outcome, workflow={"stop": stop})
                self.ask.return_value = record
                self.check_page_result(run, question, record, None, [expected] if expected else [])


class QuotaTests(CommandCase):
    def test_workflow_opts_out_for_ask_and_page(self):
        run = self.page_run()
        for command in ("ask", "serve-page"):
            for question in (ONE, THREE, THEME):
                with self.subTest(command=command, question=question):
                    if command == "ask":
                        self.question(question)
                    else:
                        self.submit(run, question)
                    self.assertIs(self.given()["settings"].get("quota"), False)

    def test_loop_and_retrieve_omit_quota(self):
        """DELIBERATE PIN. Both entry points leave the ledger's quota default in force."""
        self.ask.return_value = dict(OK, workflow=None)
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                self.question(ONE, mode=mode)
                self.assertNotIn("quota", self.given()["settings"])
                self.submit(self.page_run(mode=mode), ONE)
                self.assertNotIn("quota", self.given()["settings"])
