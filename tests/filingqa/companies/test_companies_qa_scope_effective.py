"""CO7. Resolve the page selection against the companies named in the question."""
import unittest

from filingqa import companies


def resolution(*tickers):
    # resolve separates found companies from recognized companies absent from the store.
    return {"companies": [{"ticker": ticker} for ticker in tickers],
            "not_in_corpus": [{"ticker": "IBM"}]}


class EffectiveScopeTests(unittest.TestCase):
    def expect(self, resolved, given, tickers, how, set_aside=()):
        self.assertTrue(hasattr(companies, "effective_scope"), "missing companies.effective_scope")
        result = companies.effective_scope(resolution=resolved, given_tickers=given)
        self.assertEqual(result, {"tickers": list(tickers), "how": how, "set_aside": list(set_aside)})

    def test_all_forms(self):
        self.assertEqual(getattr(companies, "ALL_FORMS", None), ("10-K", "10-Q"))

    def test_named_only_keeps_first_mentions(self):
        self.expect(resolution("TSLA", "JPM", "TSLA", "AAPL"), (),
                    ["TSLA", "JPM", "AAPL"], "named")

    def test_overlap_adds_only_new_given_companies_in_order(self):
        self.expect(resolution("TSLA", "AAPL"), ["MSFT", "AAPL", "IBM", "MSFT"],
                    ["TSLA", "AAPL", "MSFT", "IBM"], "named_and_given")

    def test_exact_overlap_still_records_named_and_given(self):
        self.expect(resolution("TSLA", "AAPL"), ["AAPL", "TSLA"], ["TSLA", "AAPL"], "named_and_given")

    def test_disjoint_preserves_the_order_of_both_lists(self):
        self.expect(resolution("AAPL", "TSLA", "JPM"), ["MSFT", "NVDA", "MSFT"],
                    ["AAPL", "TSLA", "JPM"], "named", ["MSFT", "NVDA"])

    def test_given_only_removes_duplicates(self):
        self.expect(resolution(), ["TSLA", "MSFT", "TSLA"], ["TSLA", "MSFT"], "given")

    def test_no_named_or_given_is_open(self):
        self.expect(resolution(), [], [], "open")

    def test_absent_resolution(self):
        self.expect(None, (), [], "open")
        self.expect(None, ("JPM",), ["JPM"], "given")

    def test_resolution_with_error_ignores_even_partial_companies(self):
        incomplete = dict(resolution("TSLA"), error="resolution failed")
        self.expect(incomplete, ["MSFT"], ["MSFT"], "given")
        self.expect(incomplete, [], [], "open")
