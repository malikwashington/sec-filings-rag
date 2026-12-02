"""AK17. Script the comparison reply against a search receipt from the in-process app."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from filingqa import ask, check, companies, server_mcp
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.filingqa.ask import test_ask as fixtures
from tests.support.s1b import build_store, filing


TICKERS = ("AAPL", "TSLA", "JPM")
COMPARE = "What are the primary risk factors facing Apple, Tesla, and JPMorgan, and how do they compare?"
PAIR = "Compare Apple and Tesla."
UNNAMED = "Compare regulatory risks."
CLAIM = "Regulation matters to all three."


class AskCompanyCountTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = build_store(self.root / "store.sqlite", [
            filing(f"0000000001-25-{i:06}", ticker, "10-K", "2025-02-10",
                   ["Regulation affects the business."])
            for i, ticker in enumerate(TICKERS, 1)
        ])
        self.ledger = Ledger(self.root / "ledger.sqlite")
        self.comparison = CLAIM
        self.table = companies.load(self.store)
        app = server_mcp.build_app(self.store, self.ledger, fixtures.TOKEN,
                                   companies=self.table, clock=lambda: fixtures.NOW)
        self.client = self.enterContext(TestClient(app))

    def respond(self, request):
        headers = request["tools"][0]["headers"]
        response = self.client.post("/mcp", headers={**headers, "Accept": "application/json, text/event-stream"},
                                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                                        "name": "search_text", "arguments": {
                                            "tickers": ["AAPL"], "query": "regulation", "k": 1,
                                        },
                                    }})
        response.raise_for_status()
        result = response.json()["result"]
        self.assertFalse(result["isError"], result)
        payload = result["content"][0]["text"]
        ref = {"ref": json.loads(payload)["items"][0]["handle"]}
        blocks = [{"type": "claim", "parts": [{"text": text}, ref]}
                  for text in ("Regulation affects Apple.", self.comparison)]
        reply = {"sections": [{"kind": "comparison", "blocks": blocks}], "not_found": []}
        response = fixtures.successful_response(reply)
        response["output"].insert(0, {"type": "mcp_call", "status": "completed", "error": None,
                                      "output": payload})
        return response

    def compare(self, question, tickers=(), *, use_table=True, resolved=(), keep):
        settings = {"companies": self.table} if use_table else {}
        result = ask.ask(question, Scope(tickers, ("10-K",)), self.id(),
                         fixtures.CountingProvider(response=self.respond), self.store, self.ledger,
                         self.root / "records", fixtures.MCP_URL, fixtures.TOKEN, settings,
                         now=lambda: fixtures.NOW)
        self.assertEqual(result["status"], "ok", result["failure"])
        if use_table:
            self.assertCountEqual([c["ticker"] for c in result["resolution"]["companies"]], resolved)
        self.assertEqual(result["outcome"], "answered" if keep else "partial")
        self.assertEqual([r["reason"] for r in result["rejected"]], [] if keep else ["literal_number"])
        blocks = result["sections"][0]["blocks"]
        self.assertEqual([b["parts"][0]["text"] for b in blocks],
                         ["Regulation affects Apple.", self.comparison] if keep else ["Regulation affects Apple."])
        if not keep:
            self.assertEqual(result["rejected"][0]["parts"][0]["text"], self.comparison)

    def test_three_resolved(self):
        self.compare(COMPARE, resolved=TICKERS, keep=True)

    def test_two_resolved(self):
        """DELIBERATE PIN. One supported claim survives and the mismatched count is rejected."""
        self.compare(PAIR, resolved=TICKERS[:2], keep=False)

    def test_matching_pair_count(self):
        self.comparison = "Regulation affects the two differently."
        self.compare(PAIR, resolved=TICKERS[:2], keep=True)

    def test_three_scoped_without_resolution(self):
        self.compare(UNNAMED, TICKERS, use_table=False, keep=True)

    def test_three_scoped_override_two_resolved(self):
        self.compare(PAIR, TICKERS, resolved=TICKERS[:2], keep=True)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_two_scoped_override_three_resolved(self):
        """DELIBERATE PIN. The smaller explicit scope keeps the comparison partial."""
        self.compare(COMPARE, TICKERS[:2], resolved=TICKERS, keep=False)

    def test_no_companies(self):
        """DELIBERATE PIN. An unnamed comparison rejects the number and keeps its neighbour."""
        self.compare(UNNAMED, keep=False)

    def test_no_table_or_scope_supplies_none(self):
        with patch.object(check, "check", wraps=check.check) as checked:
            self.compare(UNNAMED, use_table=False, keep=False)
        self.assertIsNone(checked.call_args.kwargs["company_count"])
