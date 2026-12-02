"""RD19, consumer side. Read a hand-built ask request on the provider-error path."""
import unittest

from filingqa import record
from filingqa.tools import Scope
from tests.filingqa.ask.test_ask import NOW


class RecordScopeHandoffTests(unittest.TestCase):
    def test_failed_record_retains_the_page_selection_and_explanation(self):
        page = {"tickers": ["MSFT"], "forms": ["10-K"]}
        note = "The companies chosen (MSFT) were set aside: the question names AAPL, TSLA, JPM."
        request = {"submission_id": "page-submit", "scope_requested": page, "scope_note": note}
        effective = Scope(("AAPL", "TSLA", "JPM"), ("10-K", "10-Q"))
        built = record.build_record("Compare risks at Apple, Tesla and JPMorgan.", "q-back", effective,
                                    request, None, "failed", "provider_error", [], {}, None, None, NOW)
        self.assertEqual(built.get("scope_requested"), page)
        self.assertEqual(built.get("scope_note"), note)
        self.assertEqual(built["scope"], {"tickers": ["AAPL", "TSLA", "JPM"], "forms": ["10-K", "10-Q"]})
