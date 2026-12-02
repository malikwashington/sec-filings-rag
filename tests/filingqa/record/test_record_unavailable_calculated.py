"""record["unavailable"] lists an unmet calculated measure the same way as an unmet reported fact.

Before this, only needs of kind "fact" made rows, so a company missing net_income
was listed while its missing ebitda, ebitda_margin and operating_margin were not.
"""
import unittest

from tests.filingqa.record import test_record_s4 as s4
from tests.filingqa.record import test_record_s8 as s8

NOT_FOUND = "not found in the filings searched"


def need(need_id, kind, metric, company="AMD"):
    return {"id": need_id, "kind": kind, "company": company, "topic": None, "metric": metric, "period": None}


def call(sequence, need_row):
    arguments = {"tickers": [need_row["company"]], "metric": need_row["metric"], "span": "year"}
    entry = s4.ledger_entry([], sequence=sequence, arguments=arguments)
    action = {"need": need_row["id"], "tool": "get_facts", "sequence": sequence, "arguments": arguments}
    return entry, action


def built_with(needs, unmet):
    entries, actions = zip(*(call(number, row) for number, row in enumerate(needs, 1)))
    trace = s8.workflow(items=needs, actions=actions, unmet=[s8.gap(row) for row in unmet])
    return s8.with_trace(trace, list(entries), returned=list(entries))


class CalculatedUnavailableTests(unittest.TestCase):
    def test_missing_key_figures_are_all_listed_whatever_their_kind(self):
        needs = [need("k2", "fact", "net_income"), need("k3", "calculated", "ebitda"),
                 need("k4", "calculated", "ebitda_margin"), need("k5", "calculated", "operating_margin")]
        built = built_with(needs, needs)
        self.assertEqual(built["unavailable"], [
            s8.row("AMD", "net_income", "year", None, NOT_FOUND, 1),
            s8.row("AMD", "ebitda", "year", None, NOT_FOUND, 2),
            s8.row("AMD", "ebitda_margin", "year", None, NOT_FOUND, 3),
            s8.row("AMD", "operating_margin", "year", None, NOT_FOUND, 4),
        ])

    def test_a_met_calculated_need_makes_no_row(self):
        needs = [need("k2", "fact", "net_income"), need("k3", "calculated", "ebitda")]
        built = built_with(needs, needs[:1])
        self.assertEqual([row["metric"] for row in built["unavailable"]], ["net_income"])

    def test_listing_a_calculated_measure_does_not_change_outcome_or_not_found(self):
        fact_only = built_with([need("k2", "fact", "net_income")], [need("k2", "fact", "net_income")])
        both = [need("k2", "fact", "net_income"), need("k3", "calculated", "ebitda")]
        with_calc = built_with(both, both)
        self.assertEqual(with_calc["outcome"], fact_only["outcome"])
        self.assertEqual(with_calc["not_found"], fact_only["not_found"])


if __name__ == "__main__":
    unittest.main()
