"""MS12: a "largest" question keeps the sector's members when the model also proposes companies."""
import unittest
from types import SimpleNamespace

from filingqa import model_steps


PHARMA = "MRK JNJ PFE ABBV AMGN BMY LLY GILD VRTX REGN ZTS VTRS BIIB INCY MRNA".split()
# Run 7, Q7: the model's eight, in the model's order.
PROPOSED = "LLY JNJ MRK PFE ABBV BMY AMGN GILD".split()


def resolution(sector=PHARMA, named=(), largest=None):
    value = {
        "companies": [{"ticker": ticker} for ticker in named],
        "sectors": [{"label": "Pharmaceuticals", "tickers": list(sector)}] if sector else [],
    }
    if largest is not None:
        value["largest"] = largest
    return value


def proposal(companies=PROPOSED, sectors=()):
    return {"companies": list(companies), "sectors": list(sectors)}


TABLE = SimpleNamespace(companies=[], stored=frozenset(PHARMA))


class NeedsScopeLargestTests(unittest.TestCase):
    def test_sector_and_proposal_with_largest_gives_the_fifteen_members(self):
        scope = model_steps._needs_scope(resolution(largest=True), proposal(), TABLE)
        self.assertEqual(scope, PHARMA)

    def test_proposal_outside_the_sector_is_added(self):
        scope = model_steps._needs_scope(resolution(largest=3), proposal(PROPOSED + ["ORCL"]), TABLE)
        self.assertEqual(scope, PHARMA + ["ORCL"])

    def test_proposal_without_a_sector_gives_the_proposal(self):
        scope = model_steps._needs_scope(resolution(sector=(), largest=True), proposal(), TABLE)
        self.assertEqual(scope, PROPOSED)

    def test_sector_from_proposed_labels_is_kept_with_largest(self):
        table = SimpleNamespace(
            companies=[{"sub_industry": "Semiconductors", "tickers": [ticker]} for ticker in ("NVDA", "AMD", "MU")]
            + [{"sub_industry": "Banks", "tickers": ["JPM"]}],
            stored=frozenset({"NVDA", "AMD", "MU", "JPM"}),
        )
        scope = model_steps._needs_scope(
            resolution(sector=(), largest=True), proposal(["INTC", "NVDA"], ["Semiconductors"]), table,
        )
        self.assertEqual(scope, ["AMD", "MU", "NVDA", "INTC"])

    def test_named_companies_still_win(self):
        scope = model_steps._needs_scope(resolution(named=("AAPL",), largest=True), proposal(), TABLE)
        self.assertEqual(scope, ["AAPL"])

    def test_without_largest_the_proposal_is_used_as_before(self):
        """DELIBERATE PIN (atom note MS12): outside "largest" questions the proposal is unchanged."""
        scope = model_steps._needs_scope(resolution(), proposal(), TABLE)
        self.assertEqual(scope, PROPOSED)


if __name__ == "__main__":
    unittest.main()
