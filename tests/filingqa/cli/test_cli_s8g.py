"""CL37 supplies filing lookups to the workflow provider."""

import inspect
import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from filingqa import ask, asker, cli, openai_provider, retrieve_first, search, server_http
from filingqa.tools import Scope
from tests.support.s1b import build_store, filing


QUESTION = "What does Google say about antitrust risk in its latest annual report?"
OK = {"question_id": "q-0123456789ab", "status": "ok", "outcome": "partial"}


class WorkflowFilingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(os, "environ", {
            "OPENAI_API_KEY": "offline-answer", "FILINGQA_TOKEN": "offline-token",
            "ANTHROPIC_API_KEY": "offline-helper",
        }))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = build_store(self.folder / "fixture.sqlite", [
            filing("g-old", "GOOGL", "10-K", "2023-02-03", []),
            filing("g-k", "GOOGL", "10-K", "2025-02-04", []),
            filing("g-q", "GOOGL", "10-Q", "2025-07-24", []),
            filing("a-k", "AAPL", "10-K", "2024-11-01", []),
            filing("a-q", "AAPL", "10-Q", "2025-08-01", []),
            filing("n-k", "NVDA", "10-K", "2022-02-01", []),
        ])
        # The support helper uses filed for period_end. Make conflation observable.
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany("UPDATE filing SET period_end = ? WHERE accession = ?",
                           [("2024-12-31", "g-k"), (None, "a-q")])
        self.live = ["--store", str(path), "--ledger", str(self.folder / "ledger.sqlite"),
                     "--records", str(self.folder / "records"), "--mcp-url", "http://127.0.0.1:9/mcp"]
        self.workflow = self.enterContext(patch.object(retrieve_first, "WorkflowProvider", autospec=True))
        self.workflow.return_value.last_error = None
        self.adapter = self.enterContext(patch.object(openai_provider, "OpenAIProvider", autospec=True))
        self.retrieve = self.enterContext(patch.object(retrieve_first, "RetrieveFirstProvider", autospec=True))
        self.ask = self.enterContext(patch.object(ask, "ask", autospec=True, return_value=OK))

    def invoke(self, argv):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cli.main(argv)
        self.assertEqual(code, 0, err.getvalue())

    def question(self, *flags, question=QUESTION):
        self.invoke(["ask", *self.live, "--question", question, *flags])

    def passed_settings(self, mock):
        call = mock.call_args
        return inspect.signature(mock).bind(*call.args, **call.kwargs).arguments["settings"]

    def intercept_search(self, name, replacement):
        original = getattr(search, name)
        for alias, value in vars(cli).items():
            if value is original:
                self.enterContext(patch.object(cli, alias, replacement))
        self.enterContext(patch.object(search, name, replacement))

    def look_up(self, name, tickers, value, *, page=False, twice=False):
        # Exercise the callback inside ask, while the CLI still owns the store.
        results = []

        def during_ask(*args, **kwargs):
            settings = self.passed_settings(self.workflow)
            self.assertIn("filings", settings)
            lookup = settings["filings"][name]
            results.append(lookup(tickers, value))
            if twice:
                self.assertEqual(lookup(tickers, value), results[0])
            return OK

        self.ask.side_effect = during_ask
        if page:
            with patch.object(asker, "Asker", side_effect=lambda run, **kwargs: run), \
                 patch.object(server_http, "build_app", autospec=True) as app, \
                 patch("filingqa.standin.run_calls", return_value=[]), patch("uvicorn.run"):
                self.invoke(["serve-page", *self.live, "--port", "8080", "--mode", "workflow"])
                app.call_args.kwargs["asker"](QUESTION, Scope((), ("10-K", "10-Q")), "submission")
        else:
            self.question("--mode", "workflow")
        self.assertEqual(len(results), 1)
        return results[0]

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_workflow_provider_adds_only_the_two_lookups(self):
        self.question("--mode", "workflow", "--tickers", "GOOGL", "--judge-candidates", "7",
                      "--max-tool-calls", "4", "--max-result-chars", "12345",
                      question="What risks does Google describe?")
        self.workflow.assert_called_once()
        settings = self.passed_settings(self.workflow)
        self.assertIn("filings", settings)
        self.assertEqual(set(settings["filings"]), {"latest", "period"})
        self.assertTrue(all(callable(fn) for fn in settings["filings"].values()))
        ask_settings = self.passed_settings(self.ask)
        self.assertNotIn("filings", ask_settings)
        self.assertNotIn("filings", ask_settings["retrieve"])
        self.assertEqual({k: v for k, v in settings.items() if k != "filings"}, {
            "needs_model": "claude-opus-5-5", "judge_model": "claude-opus-5-5",
            "enough_model": "claude-opus-5-5", "candidates": 7,
            "helpers": {"on": True, "reason": "key", "daily_limit_usd": None, "note": None},
            "bounds": {"candidate_searches": 3, "companies": 8, "cost_usd": "0.75",
                       "needs_per_company": 4, "per_company": 6, "rounds": 2, "seconds": 60},
            "budget": {"max_tool_calls": 4, "max_result_chars": 12345, "per_call": 32000,
                       "derived": {"companies": 1, "candidate_searches": 0,
                                   "max_tool_calls": 9, "max_result_chars": 288000}},
        })

    def test_latest_returns_each_requested_tickers_latest_exact_form(self):
        for form, expected in (
            ("10-K", {"GOOGL": {"accession": "g-k", "filed": "2025-02-04", "period_end": "2024-12-31"},
                      "AAPL": {"accession": "a-k", "filed": "2024-11-01", "period_end": "2024-11-01"}}),
            ("10-Q", {"GOOGL": {"accession": "g-q", "filed": "2025-07-24", "period_end": "2025-07-24"},
                      "AAPL": {"accession": "a-q", "filed": "2025-08-01", "period_end": None}}),
        ):
            with self.subTest(form=form):
                self.assertEqual(self.look_up("latest", ("AAPL", "GOOGL"), form), expected)

    def test_period_preserves_each_tickers_accession_list(self):
        self.assertEqual(self.look_up("period", ("AAPL", "NVDA", "GOOGL"), "2025"),
                         {"AAPL": ["a-q"], "NVDA": [], "GOOGL": ["g-k", "g-q"]})

    def test_callbacks_reopen_the_store_read_only_per_call(self):
        """DELIBERATE PIN. Each installed callback opens a fresh read-only connection."""
        for name, function, value in (("latest", "latest_filing", "10-K"),
                                      ("period", "period_filings", "2025")):
            with self.subTest(name=name):
                connections = []
                original = getattr(search, function)

                def observe(db, *args, **kwargs):
                    connections.append(db)
                    with self.assertRaises(sqlite3.DatabaseError):
                        db.execute("UPDATE filing SET filed = filed WHERE 0")
                    return original(db, *args, **kwargs)

                self.intercept_search(function, observe)
                self.look_up(name, ("GOOGL",), value, twice=True)
                first, second = connections
                self.assertIsNot(first, second)

    def test_bad_period_returns_an_empty_list_for_every_ticker(self):
        self.assertEqual(self.look_up("period", ("GOOGL", "AAPL"), "not-a-period"),
                         {"GOOGL": [], "AAPL": []})

    def test_period_error_is_local_to_the_ticker(self):
        """DELIBERATE PIN. A failed middle lookup preserves both neighbors."""
        original = search.period_filings

        def lookup(db, ticker, period):
            if ticker == "NVDA":
                raise ValueError("unavailable for this ticker")
            return original(db, ticker, period)

        self.intercept_search("period_filings", lookup)
        self.assertEqual(self.look_up("period", ("AAPL", "NVDA", "GOOGL"), "2025"),
                         {"AAPL": ["a-q"], "NVDA": [], "GOOGL": ["g-k", "g-q"]})

    def test_page_submission_uses_the_configured_store(self):
        self.assertEqual(self.look_up("period", ("NVDA", "GOOGL"), "2022-02", page=True),
                         {"NVDA": ["n-k"], "GOOGL": []})

    def test_non_workflow_modes_have_no_filing_lookups(self):
        """DELIBERATE PIN. Filing lookups are private to the workflow provider."""
        script = self.folder / "script.json"
        script.write_text("{}", encoding="utf-8")
        for flags in (("--mode", "loop"), ("--mode", "retrieve"), ("--script", str(script))):
            with self.subTest(flags=flags):
                self.question(*flags)
                self.workflow.assert_not_called()
                ask_settings = self.passed_settings(self.ask)
                self.assertNotIn("filings", ask_settings)
                if flags[0] == "--mode":
                    self.assertNotIn("filings", self.adapter.call_args.kwargs["extra"])
                if flags[-1] == "retrieve":
                    self.assertNotIn("filings", self.retrieve.call_args.kwargs)
                    self.assertNotIn("filings", ask_settings["retrieve"])
