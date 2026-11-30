import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts, store  # noqa: E402
from tests.support.s1 import ACC1, ACC2, ISO4217, make_corpus, make_extraction, make_filing  # noqa: E402

REVENUE = {
    "kind": "duration",
    "unit": "USD",
    "rule": "first",
    "candidates": [
        "us-gaap:Revenues",
        "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
        "us-gaap:RevenuesNetOfInterestExpense",
    ],
}
EVIDENCE_KEYS = {
    "kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
    "unit", "value", "tag", "rule", "accession", "filed", "restated_in",
}
STATUS_KEYS = {"kind", "status", "ticker", "metric", "span", "period_end"}


def tagged(value, name, context="current", unit="usd"):
    return (f'<ix:nonFraction name="{name}" contextRef="{context}" unitRef="{unit}" '
            f'scale="0">{value}</ix:nonFraction>')


def expected_fact_id(accession, name, start, end):
    identity = [accession, name, [], [[[ISO4217, "USD"]], []], start, end]
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "F-" + hashlib.sha256(raw).hexdigest()[:16]


class FactsTestCase(unittest.TestCase):
    def loaded(self, folder, specs):
        corpus = make_corpus(Path(folder), specs)
        output = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [spec["accession"] for spec in specs])
        db = store.open_store(output)
        self.addCleanup(db.close)
        return db

    def one(self, **options):
        return make_filing(ACC1, **options)


class LoadMetricsTests(unittest.TestCase):
    def test_valid_definitions_are_returned_exactly_and_candidate_order_is_kept(self):
        document = {
            "revenue": REVENUE,
            "cash": {"kind": "instant", "unit": "USD", "rule": "largest",
                     "candidates": ["us-gaap:Cash", "us-gaap:CashAndCashEquivalents"]},
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(facts.load_metrics(path), document)
            self.assertEqual(facts.load_metrics(path)["revenue"]["candidates"], REVENUE["candidates"])

    def test_each_invalid_definition_raises_value_error_naming_the_fault(self):
        cases = []
        for key in ("kind", "unit", "rule", "candidates"):
            changed = copy.deepcopy(REVENUE)
            del changed[key]
            cases.append((f"missing {key}", changed, key))
        cases.extend([
            ("kind type", dict(REVENUE, kind=1), "kind"),
            ("kind value", dict(REVENUE, kind="other"), "kind"),
            ("unit type", dict(REVENUE, unit=None), "unit"),
            ("rule type", dict(REVENUE, rule=1), "rule"),
            ("rule value", dict(REVENUE, rule="smallest"), "rule"),
            ("candidates type", dict(REVENUE, candidates="us-gaap:Revenues"), "candidates"),
            ("candidate item type", dict(REVENUE, candidates=[1]), "candidates"),
        ])
        for name, definition, fault in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "metrics.json"
                path.write_text(json.dumps({"revenue": definition}), encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    facts.load_metrics(path)
                self.assertIn(fault, str(caught.exception))

    def test_invalid_json_and_wrong_container_types_raise_value_error(self):
        cases = [
            ("invalid JSON", "{"),
            ("top-level array", json.dumps([REVENUE])),
            ("metric is not an object", json.dumps({"revenue": []})),
            ("candidates are empty", json.dumps({"revenue": dict(REVENUE, candidates=[])})),
        ]
        for name, raw in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "metrics.json"
                path.write_text(raw, encoding="utf-8")
                with self.assertRaises(ValueError):
                    facts.load_metrics(path)


class ChoosingTests(FactsTestCase):
    def test_candidate_order_within_a_filing(self):
        candidates = REVENUE["candidates"]
        for index in range(3):
            first, second = candidates[index:index + 2]
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as folder:
                spec = self.one(name=second, values=("200",), prior_values=(), hidden=False,
                                extra_body=tagged("999", first))
                db = self.loaded(folder, [spec])
                items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])
                self.assertEqual(len(items), 1)
                self.assertEqual((items[0]["tag"], items[0]["value"]), (first, "999"))

    def test_earliest_filing_wins_even_when_a_later_filing_has_a_higher_priority_tag(self):
        with tempfile.TemporaryDirectory() as folder:
            early = make_filing(
                ACC1, name="us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
                values=("111",), prior_values=(), hidden=False, filed="2025-02-26",
            )
            late = make_filing(ACC2, values=("222",), prior_values=(), hidden=False, filed="2026-02-25")
            db = self.loaded(folder, [early, late])
            item = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])[0]
            self.assertEqual((item["accession"], item["tag"], item["value"]),
                             (ACC1, "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax", "111"))
            self.assertEqual(item["restated_in"], [{"accession": ACC2, "filed": "2026-02-25", "value": "222"}])

    def test_accession_breaks_a_filing_date_tie(self):
        with tempfile.TemporaryDirectory() as folder:
            first = make_filing(ACC1, values=("101",), prior_values=(), hidden=False, filed="2026-02-25")
            second = make_filing(ACC2, values=("202",), prior_values=(), hidden=False, filed="2026-02-25")
            db = self.loaded(folder, [first, second])
            item = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])[0]
            self.assertEqual((item["accession"], item["value"]), (ACC1, "101"))

    def test_comparatives_are_eligible_and_the_complete_item_is_exact(self):
        with tempfile.TemporaryDirectory() as folder:
            # make_filing's period_end is the catalog's period of report only; the figures'
            # own period is set on the extraction.
            first_extraction, first_page = make_extraction(
                values=("130497000000",), prior_values=(), hidden=False,
                period_start="2024-01-29", period_end="2025-01-26",
                prior_period_start="2023-01-30", prior_period_end="2024-01-28",
            )
            first = make_filing(ACC1, extraction=first_extraction, page=first_page,
                                filed="2025-02-26", period_end="2025-01-26")
            second = make_filing(ACC2, values=("215938000000",), prior_values=("130500000000",), hidden=False)
            db = self.loaded(folder, [first, second])
            items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2025-01-26", ["10-K"])
            self.assertEqual(items, [{
                "kind": "evidence",
                "handle": expected_fact_id(ACC1, "us-gaap:Revenues", "2024-01-29", "2025-01-26"),
                "ticker": "NVDA", "metric": "revenue", "span": "year",
                "period_start": "2024-01-29", "period_end": "2025-01-26",
                "unit": "USD", "value": "130497000000", "tag": "us-gaap:Revenues", "rule": "first",
                "accession": ACC1, "filed": "2025-02-26",
                "restated_in": [{"accession": ACC2, "filed": "2026-02-25", "value": "130500000000"}],
            }])

    def test_restated_in_uses_decimal_difference_and_later_filing_order(self):
        accessions = [ACC1, ACC2, "0001045810-27-000099", "0001045810-28-000100"]
        values = ["100", "100.0", "101", "99"]
        dates = ["2025-02-26", "2026-02-25", "2027-02-24", "2028-02-23"]
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(accession, values=(value,), prior_values=(), hidden=False, filed=filed)
                     for accession, value, filed in zip(accessions, values, dates)]
            db = self.loaded(folder, specs)
            item = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])[0]
            self.assertEqual(item["value"], "100")
            self.assertEqual(item["restated_in"], [
                {"accession": accessions[2], "filed": dates[2], "value": "101"},
                {"accession": accessions[3], "filed": dates[3], "value": "99"},
            ])


class EligibilityAndOutputTests(FactsTestCase):
    def test_custom_usd_and_per_share_units_are_never_picked_but_an_iso_alias_is(self):
        for unit, expected in (("customUSD", None), ("USD_per_share", None), ("same_usd", "120")):
            with self.subTest(unit=unit), tempfile.TemporaryDirectory() as folder:
                db = self.loaded(folder, [self.one(unit_id=unit, prior_values=(), hidden=False)])
                items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])
                if expected is None:
                    self.assertEqual(items, [{"kind": "status", "status": "no tag found", "ticker": "NVDA",
                                              "metric": "revenue", "span": "year", "period_end": "2026-01-25"}])
                else:
                    self.assertEqual((items[0]["unit"], items[0]["value"]), ("USD", expected))

    def test_member_and_conflicting_facts_are_excluded(self):
        member_context = '''<xbrli:context id="member"><xbrli:period><xbrli:startDate>2025-01-27</xbrli:startDate>
<xbrli:endDate>2026-01-25</xbrli:endDate></xbrli:period><xbrli:entity><xbrli:segment>
<xbrldi:explicitMember dimension="test:Axis">test:Member</xbrldi:explicitMember>
</xbrli:segment></xbrli:entity></xbrli:context>'''
        cases = [
            ("members", dict(values=(), prior_values=(), hidden=False, extra_header=member_context,
                             extra_body=tagged("120", "us-gaap:Revenues", context="member"))),
            ("conflict", dict(values=("120", "121"), prior_values=(), hidden=False)),
        ]
        for name, options in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                db = self.loaded(folder, [self.one(**options)])
                self.assertEqual(facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"]),
                                 [{"kind": "status", "status": "no tag found", "ticker": "NVDA",
                                   "metric": "revenue", "span": "year", "period_end": "2026-01-25"}])

    def test_forms_filter_applies_before_within_and_across_filing_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            annual = make_filing(ACC1, values=("100",), prior_values=(), hidden=False,
                                 form="10-K", filed="2025-02-26")
            quarterly = make_filing(ACC2, values=("200",), prior_values=(), hidden=False,
                                    form="10-Q", filed="2026-02-25")
            db = self.loaded(folder, [annual, quarterly])
            for forms, accession, value in (("10-K", ACC1, "100"), ("10-Q", ACC2, "200")):
                with self.subTest(form=forms):
                    items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", [forms])
                    self.assertEqual([(item["accession"], item["value"], item["restated_in"]) for item in items],
                                     [(accession, value, [])])

    def test_status_items_require_an_explicit_period_and_have_exact_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [self.one(unit_id="customUSD")])
            expected = [{"kind": "status", "status": "no tag found", "ticker": "NVDA",
                         "metric": "revenue", "span": "year", "period_end": "2015-01-25"}]
            self.assertEqual(facts.get_facts(db, ["NVDA"], "revenue", "year", "2015-01-25", ["10-K"]), expected)
            self.assertEqual(set(expected[0]), STATUS_KEYS)
            self.assertEqual(facts.get_facts(db, ["NVDA"], "revenue", "year", None, ["10-K"]), [])

    def test_items_are_ordered_by_ticker_then_period_and_evidence_keys_are_exact(self):
        aapl = "0000000001-26-000001"
        with tempfile.TemporaryDirectory() as folder:
            specs = [
                make_filing(ACC1, ticker="NVDA", values=("220",), prior_values=("120",), hidden=False),
                make_filing(aapl, ticker="AAPL", registrant="Apple Inc.", values=("210",),
                            prior_values=("110",), hidden=False),
            ]
            db = self.loaded(folder, specs)
            items = facts.get_facts(db, ["NVDA", "AAPL"], "revenue", "year", None, ["10-K"])
            self.assertEqual([(item["ticker"], item["period_end"], item["value"]) for item in items], [
                ("AAPL", "2025-01-26", "110"), ("AAPL", "2026-01-25", "210"),
                ("NVDA", "2025-01-26", "120"), ("NVDA", "2026-01-25", "220"),
            ])
            for item in items:
                self.assertEqual(set(item), EVIDENCE_KEYS)
                self.assertEqual((item["kind"], item["metric"], item["span"], item["unit"], item["rule"]),
                                 ("evidence", "revenue", "year", "USD", "first"))


if __name__ == "__main__":
    unittest.main()
