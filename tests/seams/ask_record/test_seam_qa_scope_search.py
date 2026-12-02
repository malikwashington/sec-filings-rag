"""AK19 → RD19. Follow a disjoint page request through the workflow and both saved records."""
import json
import tempfile
from pathlib import Path

from filingqa import ask, record, retrieve_first
from filingqa.tools import Scope
from tests.filingqa.ask.test_ask import successful_response
from tests.filingqa.retrieve_first import test_workflow_s8 as scripted
from tests.seams.workflow_record.test_front_s8 import Answer
from tests.support.s1b import build_store, filing


COMPARISON = "All three discuss supply risk."


class ComparisonAnswer(Answer):
    def create_response(self, request):
        response = super().create_response(request)
        selected = record.extract_reply(response)["sections"][0]["blocks"]
        refs = [part for block in selected for part in block["parts"]]
        claim = {"type": "claim", "parts": [{"text": COMPARISON}, *refs]}
        reply = {"sections": [{"kind": "comparison", "blocks": [claim]}], "not_found": []}
        return {**successful_response(reply), "usage": response["usage"]}


class AskRecordScopeSeamTests(scripted.WorkflowCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.catalog = cls.aliases = None
        cls.store_path = build_store(root / "store.sqlite", [
            filing(f"{i:010}-25-{n:06}", ticker, form, date, [f"Supply risk affects {ticker}."])
            for i, ticker in enumerate(("AAPL", "TSLA", "JPM", "MSFT"), 1)
            for n, (form, date) in enumerate((("10-K", "2025-02-10"), ("10-Q", "2025-05-10")), 1)
        ])

    def test_page_request_searches_six_company_form_pairs_and_saves_both_scopes(self):
        tickers = ["AAPL", "TSLA", "JPM"]
        forms = ["10-K", "10-Q"]
        question = "What are the primary risk factors facing Apple, Tesla, and JPMorgan, and how do they compare?"
        page = Scope(("MSFT",), ("10-K",))
        records = Path(self.enterContext(tempfile.TemporaryDirectory()))
        helpers = scripted.Helpers([scripted.need(i, t, "supply risk") for i, t in enumerate(tickers, 1)])
        answer = ComparisonAnswer()
        provider = retrieve_first.WorkflowProvider(answer, self.table, helpers, {
            "needs_model": scripted.MODEL, "judge_model": "none", "enough_model": "none",
        })
        built = ask.ask(question, page, "scope-seam", provider, self.store_path, self.ledger, records,
                        "http://testserver/mcp", "fixture", {"ask_mode": "workflow", "scope_in_input": True,
                        "companies": self.table, "max_tool_calls": 27, "max_result_chars": 864000,
                        "per_call": 32000}, now=lambda: scripted.NOW)
        self.assertEqual(built["status"], "ok", built["failure"])
        searches = [entry for entry in self.ledger.entries(built["question_id"]) if entry["tool"] == "search_text"]
        self.assertEqual({t for e in searches for t in e["arguments"]["tickers"]}, set(tickers))
        hits = {(item["ticker"], item["form"]) for e in searches for item in json.loads(e["payload"])["items"]
                if item["kind"] == "evidence"}
        self.assertEqual(hits, {(ticker, form) for ticker in tickers for form in forms})
        self.assertEqual(answer.calls, 1)
        self.assertIn(COMPARISON, [p["text"] for s in built["sections"] for b in s["blocks"]
                                   for p in b["parts"] if "text" in p])
        self.assertEqual(built["scope"], {"tickers": tickers, "forms": forms})
        self.assertEqual(built.get("scope_requested"), {"tickers": ["MSFT"], "forms": ["10-K"]})
        self.assertEqual(built.get("scope_note"),
                         "The companies chosen (MSFT) were set aside: the question names AAPL, TSLA, JPM.")
        self.assertEqual(self.ledger.stored_record("scope-seam"), built)
        saved = records / (built["question_id"] + ".json")
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), built)
