"""AK19. Ask opens, prompts, checks and records the question using its effective scope."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filingqa import ask, check, companies, record
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.filingqa.ask import test_ask as scripted
from tests.support.s1b import build_store, filing


QUESTION = "Compare the risks at Apple, Tesla and JPMorgan."
NAMED = ("AAPL", "TSLA", "JPM")
BOTH = ("10-K", "10-Q")
PAGE = Scope(("MSFT",), ("10-K",))


class AskEffectiveScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = build_store(self.root / "store.sqlite", [
            filing(f"{i:010}-25-000001", ticker, "10-K", "2025-02-10", ["Market risk."])
            for i, ticker in enumerate((*NAMED, "MSFT"), 1)
        ])
        self.ledger = Ledger(self.root / "ledger.sqlite")
        self.settings = {"scope_in_input": True, "companies": companies.load(self.store)}
        self.provider = scripted.CountingProvider(scripted.successful_response({"sections": [], "not_found": []}))

    def ask(self, scope=PAGE):
        return ask.ask(QUESTION, scope, "page-request", self.provider, self.store, self.ledger,
                       self.root / "records", scripted.MCP_URL, scripted.TOKEN, self.settings,
                       now=lambda: scripted.NOW)

    def test_ledger_and_provider_input_use_all_named_companies_and_both_forms(self):
        result = self.ask()
        self.assertEqual(result["status"], "ok", result["failure"])
        request, = self.provider.requests
        key = request["tools"][0]["headers"]["X-Request-Key"]
        self.assertEqual(self.ledger.scope_of(key), Scope(NAMED, BOTH))
        self.assertEqual(request["input"].splitlines()[-2:], [
            "Companies in scope: AAPL, TSLA, JPM.", "Forms in scope: 10-K, 10-Q.",
        ])

    def test_check_counts_the_union_including_the_additional_page_company(self):
        # Four differs both from the page's two and from the three in the question.
        with patch.object(check, "check", wraps=check.check) as checker:
            built = self.ask(Scope(("JPM", "MSFT"), ("10-Q",)))
        self.assertEqual(built["status"], "ok", built["failure"])
        self.assertEqual(checker.call_args.kwargs["company_count"], 4)

    def test_no_company_table_keeps_page_tickers_and_expands_forms(self):
        del self.settings["companies"]
        built = self.ask()
        self.assertEqual(built["status"], "ok", built["failure"])
        self.assertEqual(built["scope"], {"tickers": ["MSFT"], "forms": list(BOTH)})
        self.assertEqual(self.provider.requests[0]["input"].splitlines()[-2:], [
            "Companies in scope: MSFT.", "Forms in scope: 10-K, 10-Q.",
        ])

    def test_minimal_record_keeps_effective_scope_when_record_build_fails(self):
        with patch.object(record, "build_record", side_effect=RuntimeError("record builder unavailable")):
            result = self.ask()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["scope"], {"tickers": list(NAMED), "forms": list(BOTH)})
        self.assertEqual(self.ledger.stored_record("page-request"), result)

    def test_replay_uses_the_original_requested_tickers_and_forms(self):
        """DELIBERATE PIN. Distinct page selections stay distinct even if they resolve identically."""
        first = self.ask()
        self.assertEqual(first["status"], "ok", first["failure"])
        self.assertTrue(self.ledger.submission_matches("page-request", QUESTION, PAGE))
        self.assertEqual(self.ask(), first)
        for different in (Scope(("MSFT",), BOTH), Scope(NAMED, ("10-K",))):
            with self.subTest(scope=different), self.assertRaisesRegex(ValueError, "submission id reused"):
                self.ask(different)
        self.assertEqual(self.provider.calls, 1)
