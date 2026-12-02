"""RF37. Exercise create_response with page input, scripted needs, and the in-process MCP app."""
import unittest
import json
import tempfile
from contextlib import closing
from pathlib import Path

from filingqa import ask, companies, retrieve_first, search, store
from filingqa.tools import Scope
from tests.filingqa.retrieve_first import test_workflow_s8 as scripted
from tests.support.s1b import build_store, filing


NAMED = ["AAPL", "TSLA", "JPM"]
FORMS = ["10-K", "10-Q"]
QUESTION = "Compare risks at Apple, Tesla, and JPMorgan."


class WorkflowGatherScopeTests(scripted.WorkflowCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.catalog = cls.aliases = None  # Use the packaged catalog with this small store.
        filings = [
            filing(f"{i:010}-25-{n:06}", ticker, form, date, [f"Supply risk for {ticker} in {form}."])
            for i, ticker in enumerate([*NAMED, "MSFT"], 1)
            for n, (form, date) in enumerate((("10-K", "2024-02-10"), ("10-K", "2025-02-10"),
                                              ("10-Q", "2025-05-10")), 1)
        ]
        cls.store_path = build_store(root / "store.sqlite", filings)

    def gather(self, question, given, form, desired, *, suffix=True, needs_model=scripted.MODEL):
        self.number += 1
        qid = f"q-scope-{self.number}"
        # Give the isolated workflow an open tool ledger. The seam test covers ask's own ledger scope.
        self.ledger.open_question(qid, qid, Scope((), tuple(FORMS)), 60, 600000, 60, scripted.NOW,
                                  per_call=32000)
        helpers = scripted.Helpers([scripted.need(i, t, "supply risk") for i, t in enumerate(desired, 1)])
        with closing(store.open_store(self.store_path)) as db:
            settings = {"needs_model": needs_model, "judge_model": "none", "enough_model": "none",
                        "filings": {"latest": lambda tickers, f: search.latest_filing(db, tickers, f)}}
            provider = retrieve_first.WorkflowProvider(scripted.Inner(), self.table, helpers, settings)
            text = question
            if suffix:
                text += f"\n\nCompanies in scope: {', '.join(given)}.\nForms in scope: {form}."
            request = ask.build_request(text, "Gather evidence.", "http://testserver/mcp", "fixture", qid,
                                        ["search_text", "get_facts"], ask.DEFAULT_REPLY_SCHEMA)
            state = provider.create_response(request)["workflow"]
        calls = helpers.calls["needs"]
        self.prompt = json.loads(calls[0][1]) if calls else None
        self.entries = self.ledger.entries(qid)
        return state

    def hits(self, tool):
        return [item for entry in self.entries if entry["tool"] == tool
                for item in json.loads(entry["payload"]).get("items", []) if item["kind"] == "evidence"]

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_disjoint_selection_keeps_all_named_needs_and_searches(self):
        state = self.gather(QUESTION, ["MSFT"], "10-K", NAMED)
        scope = state["scope"]
        self.assertEqual(scope["tickers"], NAMED)
        self.assertEqual(scope["how"], "resolved")
        self.assertEqual(scope.get("set_aside"), ["MSFT"])
        self.assertEqual(scope["forms"], FORMS)
        self.assertEqual(self.prompt["forms"], FORMS)
        self.assertEqual(self.prompt["resolution"]["companies"], [companies.lookup(self.table, t) for t in NAMED])
        self.assertCountEqual([n["company"] for n in state["needs"]["items"]], NAMED)
        self.assertEqual({(r["ticker"], r["form"]) for r in self.hits("search_text")},
                         {(ticker, form) for ticker in NAMED for form in FORMS})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_overlap_includes_additions_in_the_model_resolution(self):
        tickers = [*NAMED, "MSFT"]
        state = self.gather(QUESTION, ["MSFT", "JPM"], "10-Q", tickers)
        self.assertEqual(state["scope"]["tickers"], tickers)
        self.assertEqual(state["scope"]["how"], "given")
        self.assertEqual(state["scope"].get("set_aside"), [])
        self.assertEqual(self.prompt["resolution"]["companies"], [companies.lookup(self.table, t) for t in tickers])
        self.assertCountEqual([n["company"] for n in state["needs"]["items"]], tickers)
        self.assertEqual({r["ticker"] for r in self.hits("search_text")}, set(tickers))

    def test_given_only(self):
        state = self.gather("Which supply risks appear?", ["MSFT"], "10-Q", ["MSFT"])
        self.assertEqual((state["scope"]["tickers"], state["scope"]["how"]), (["MSFT"], "given"))
        self.assertEqual(state["scope"].get("set_aside"), [])
        self.assertEqual(state["scope"]["forms"], FORMS)

    def test_code_needs_also_search_the_named_companies(self):
        question = "How does supply risk affect Apple, Tesla and JPMorgan?"
        state = self.gather(question, ["MSFT"], "10-K", [], needs_model="none")
        self.assertIsNone(self.prompt)
        self.assertEqual(state["scope"]["tickers"], NAMED)
        self.assertEqual(state["scope"].get("set_aside"), ["MSFT"])
        self.assertEqual(state["scope"]["forms"], FORMS)
        targets = {ticker for entry in self.entries if entry["tool"] == "search_text"
                   for ticker in entry["arguments"]["tickers"]}
        self.assertEqual(targets, set(NAMED))

    def test_named_without_page_suffix_uses_both_forms(self):
        state = self.gather(QUESTION, [], "", NAMED, suffix=False)
        self.assertEqual(state["scope"]["forms"], FORMS)
        self.assertEqual(self.prompt["forms"], FORMS)
        self.assertEqual((state["scope"]["tickers"], state["scope"]["how"]), (NAMED, "resolved"))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_bare_form_does_not_restrict_the_need_or_forwarded_evidence(self):
        for form in FORMS:
            with self.subTest(form=form):
                state = self.gather(f"What supply risks does Apple discuss in its {form}?", ["AAPL"], form, ["AAPL"])
                self.assertEqual(state["scope"]["forms"], FORMS)
                need, = state["needs"]["items"]
                self.assertIsNone(need.get("restriction"))
                self.assertEqual({r["form"] for r in self.hits("select_evidence")}, set(FORMS))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_latest_annual_keeps_only_the_latest_annual_evidence(self):
        """DELIBERATE PIN. A latest annual request still filters the evidence for that need."""
        state = self.gather("What supply risks does Apple discuss in its latest annual report?",
                            ["AAPL"], "10-K, 10-Q", ["AAPL"])
        need, = state["needs"]["items"]
        self.assertEqual(need.get("restriction"), {"form": "10-K", "which": "latest"})
        self.assertEqual({r["form"] for r in self.hits("search_text")}, set(FORMS))
        self.assertEqual({(r["form"], r["filed"]) for r in self.hits("select_evidence")},
                         {("10-K", "2025-02-10")})
