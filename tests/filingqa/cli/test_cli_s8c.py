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
# The store has two semiconductor companies. The unscoped theme gets the full plan.
CASES = ((ONE, (), 1, 0, 9), (THREE, (), 3, 0, 27), (SECTOR, (), 2, 0, 18),
         (THEME, (), 8, 3, 75), (THEME, ("AMD",), 1, 0, 9))
OK = {"question_id": "q-0123456789ab", "status": "ok", "outcome": "partial",
      "failure": None, "tokens": None, "workflow": {"stop": None}}
STOP = {"step": "gather", "cause": "max_result_chars", "tool": "search_text", "sequence": 4,
        "calls": 3, "chars": 8901, "limits": {"max_tool_calls": 17, "max_result_chars": 48001},
        "detail": "The character budget (48001) leaves no room for this call and one selection per company.",
        "answer_sent": True}
STOP_LINE = "workflow stopped at gather: max_result_chars (3 of 17 calls, 8901 of 48001 characters)"
NO_COMPANIES = {"step": "candidates", "cause": "no_companies", "tool": "search_text", "sequence": 1,
                "calls": 1, "chars": 43, "limits": {"max_tool_calls": 75, "max_result_chars": 2400000},
                "detail": "No company matched the question.", "answer_sent": False}
EMPTY_LINE = "workflow stopped at candidates: no_companies (1 of 75 calls, 43 of 2400000 characters)"
LIMITS = ("max_tool_calls", "max_result_chars")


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
            filing(f"0000000001-26-00000{i}", ticker, "10-K", "2026-02-10", ["Demand rose."])
            for i, ticker in enumerate(("AAPL", "AMD", "NVDA"), 1)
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
        self.enterContext(patch.object(retrieve_first, "RetrieveFirstProvider", autospec=True))
        self.provider_error = None

        def workflow(inner, table, helpers, settings):
            return SimpleNamespace(settings=settings, last_error=self.provider_error)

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
        self.invoke(["serve-page", *self.live, "--port", "8080", "--mode", mode, *flags])
        return self.page.call_args.kwargs["asker"]

    def submit(self, run, question, tickers=()):
        before = self.ask.call_count
        run(question, self.scope(tickers, ("10-K", "10-Q")), f"submission-{self.ask.call_count}")
        self.assertEqual(self.ask.call_count, before + 1)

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

    def test_ask_budgets_by_question_and_scope(self):
        for question, tickers, companies, candidates, calls in CASES:
            with self.subTest(question=question, tickers=tickers):
                self.question(question, tickers=tickers)
                self.check_budget(companies, candidates, calls)

    def test_page_recomputes_for_each_submission(self):
        run = self.page_run()
        fingerprints = []
        for question, tickers, companies, candidates, calls in CASES:
            with self.subTest(question=question, tickers=tickers):
                self.submit(run, question, tickers)
                fingerprints.append(json.dumps(self.given()["settings"]["retrieve"], sort_keys=True))
                self.check_budget(companies, candidates, calls)
        self.assertEqual(len(set(fingerprints)), 1, "per-question limits leaked into the setup fingerprint")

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

    def test_page_reapplies_original_flags_after_a_smaller_question(self):
        run = self.page_run("--max-tool-calls", "10", "--max-result-chars", "300000")
        self.submit(run, ONE)
        self.check_budget(1, 0, 9)
        self.submit(run, THREE)
        self.check_budget(3, 0, 27, (10, 300000))


class ConfiguredBudgetTests(CommandCase):
    round_limit = 1

    def test_loaded_bounds_determine_the_budget_before_ask(self):
        # M1: three companies, one round of up to four needs, and a selection each.
        self.question(THREE)
        settings = self.given()["settings"]
        self.assertEqual(tuple(settings[key] for key in LIMITS), (15, 480000))
        self.assertTrue(self.derive.called, "the CLI bypassed retrieve_first.workflow_budget")


class OtherModeBudgetTests(CommandCase):
    def check_limits(self, expected):
        settings = self.given()["settings"]
        self.assertEqual(tuple(settings[key] for key in LIMITS), expected)
        self.assertEqual(settings["instructions"], f"Call limit = {expected[0]}.")

    def test_no_flag_defaults_and_typed_limits(self):
        """DELIBERATE PIN. Read each mode without flags so CL32 can change its defaults."""
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                parsed = self.parsed_limits(lambda: self.question(ONE, mode=mode))
                effective = tuple(self.given()["settings"][key] for key in LIMITS)
                for raw, value in zip(parsed, effective, strict=True):
                    self.assertIs(type(value), int)
                    self.assertGreater(value, 0)
                    if raw is not None:
                        self.assertEqual(value, raw)
                self.question(THEME, mode=mode)
                self.check_limits(effective)
                self.submit(self.page_run(mode=mode), THREE)
                self.check_limits(effective)
                # These explicit values exceed the workflow ceiling for ONE.
                flags = ["--max-tool-calls", "31", "--max-result-chars", "987654"]
                self.question(ONE, *flags, mode=mode)
                self.check_limits((31, 987654))
                self.submit(self.page_run(*flags, mode=mode), ONE)
                self.check_limits((31, 987654))


class WorkflowDiagnosticTests(CommandCase):
    def test_failure_prints_workflow_provider_detail(self):
        self.provider_error = "workflow gather: RuntimeError: missing batch"
        self.adapter.last_error = "adapter-only"
        self.ask.return_value = dict(OK, status="failed", failure="provider_error", outcome=None)
        _, err = self.question(ONE, status=1)
        self.assertEqual(err, f"provider_error: {self.provider_error}\n")

    def test_ok_stop_prints_once_on_stderr(self):
        for question, outcome, stop, expected in ((THREE, "partial", STOP, STOP_LINE),
                                                   (THEME, "not_found", NO_COMPANIES, EMPTY_LINE)):
            with self.subTest(outcome=outcome):
                self.ask.return_value = dict(OK, outcome=outcome, workflow={"stop": stop})
                out, err = self.question(question)
                self.assertEqual(err, expected + "\n")
                self.assertNotIn(expected, out)

    def test_ok_null_stop_is_quiet(self):
        """DELIBERATE PIN. A completed workflow with a null stop prints no diagnostic."""
        out, err = self.question(ONE)
        self.assertEqual(err, "")
        self.assertNotIn("workflow stopped", out)

    def test_page_logs_the_stop_for_its_question(self):
        run = self.page_run("--max-tool-calls", "17", "--max-result-chars", "48001")
        # Accept either the server process's console or a Python log record.
        root = logging.getLogger()
        old_level = root.level
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, old_level)
        for question, stop, expected in ((THREE, STOP, [STOP_LINE]), (ONE, None, []),
                                         (THEME, NO_COMPANIES, [EMPTY_LINE])):
            with self.subTest(question=question):
                outcome = "not_found" if stop is NO_COMPANIES else "partial"
                self.ask.return_value = dict(OK, outcome=outcome, workflow={"stop": stop})
                events = []
                handler = logging.Handler()
                handler.emit = lambda record: events.append(record.getMessage())
                console = io.StringIO()
                with patch.object(root, "handlers", [handler]), \
                        redirect_stderr(console), redirect_stdout(console):
                    self.submit(run, question)
                lines = events + console.getvalue().splitlines()
                self.assertEqual([line for line in lines if "workflow stopped" in line], expected)


class QuotaTests(CommandCase):
    def test_workflow_opts_out_for_ask_and_page(self):
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                if command == "ask":
                    self.question(ONE)
                else:
                    self.submit(self.page_run(), ONE)
                self.assertIs(self.given()["settings"].get("quota"), False)

    def test_loop_and_retrieve_omit_quota(self):
        """DELIBERATE PIN. Both entry points leave the ledger's quota default in force."""
        for mode in ("loop", "retrieve"):
            with self.subTest(mode=mode):
                self.question(ONE, mode=mode)
                self.assertNotIn("quota", self.given()["settings"])
                self.submit(self.page_run(mode=mode), ONE)
                self.assertNotIn("quota", self.given()["settings"])
