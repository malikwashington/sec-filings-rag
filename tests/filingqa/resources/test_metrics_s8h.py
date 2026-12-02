"""Net capital spending stays refused under G3. Stock incentive plans qualify under MJ15."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from filingqa import facts, meaning, store
from tests.support.s1 import make_corpus, make_extraction, make_filing

METRICS_FILE = Path(__file__).resolve().parents[3] / "filingqa/resources/metrics.json"
ADI_LABEL = "Additions to property, plant and equipment, net"
WRB_LABEL = "Stock incentive plans"


class LabelRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.metrics = facts.load_metrics(METRICS_FILE)

    def assert_labels(self, metric, expected, labels):
        for label in labels:
            with self.subTest(metric=metric, label=label):
                self.assertIs(meaning.passes(self.metrics[metric]["label"], meaning.normalise(label)),
                              expected)

    def test_net_capex_labels(self):
        """DELIBERATE PIN. G3 refuses the net spending lines from ADI, HPQ, STT, TSLA and HIG."""
        self.assert_labels("capex", False, [
            ADI_LABEL,
            "Investment in property, plant and equipment, net",
            "Purchases of premises and equipment, net",
            "Purchases of property and equipment excluding finance leases, net of sales",
            "Net additions to property and equipment",
        ])

    def test_other_capex_lines(self):
        """DELIBERATE PIN. Net alone cannot establish capital spending; other vetoes still apply."""
        self.assert_labels("capex", False, [
            "Total Assets",
            "Purchase of Richmond assets and other intangibles",
            "Proceeds from sale of property and equipment, net",
            "Property, plant and equipment, net",
            "Net cash used in investing activities",
            # Each of these also matches an existing accept pattern.
            "Proceeds from purchases of property and equipment, net",
            "Capital expenditures excluding equipment leased to others, net",
            "Segment capital expenditures, net",
        ])

    def test_incentive_plan_labels(self):
        self.assert_labels("stock_compensation", True, [
            WRB_LABEL, "Stock incentive plan", "Share incentive plan", "Share incentive plans",
            "Equity incentive plan", "Equity incentive plans", "Expense for equity incentive plans",
        ])

    def test_other_compensation_lines(self):
        """DELIBERATE PIN. Both the kind of plan and the existing expense qualifiers matter."""
        self.assert_labels("stock_compensation", False, [
            "Total", "Compensation expense (after-tax)(a)(b)",
            "Tax benefit from stock compensation", "Unrecognized stock compensation",
            "Cash incentive plans", "Stock incentive awards", "Incentive plans",
            "Livestock incentive plans", "Stock incentive planning",
            "Tax benefit from stock incentive plans", "Unrecognized equity incentive plan",
        ])

    def test_net_interest(self):
        """DELIBERATE PIN. HWM's footnoted line and FSLR/RTX's plain line stay undecidable."""
        self.assert_labels("interest_expense", False, ["Interest expense, net (F)", "Interest expense, net"])

    def test_existing_capex_and_compensation_labels(self):
        """DELIBERATE PIN. Established capex and compensation labels still qualify."""
        self.assert_labels("capex", True, ["Capital spending", "Payments to acquire property and equipment"])
        self.assert_labels("stock_compensation", True, ["Share-based compensation", "Noncash compensation"])

    def test_other_metric_definitions(self):
        """DELIBERATE PIN. Canonical JSON of all other definitions at d937987, including candidates."""
        # EBITDA and its margin gained a pre-tax fallback and pretax_income was added (D119); the rest is as at d937987.
        changed = ("capex", "stock_compensation", "ebitda", "ebitda_margin", "pretax_income")
        other = {k: v for k, v in self.metrics.items() if k not in changed}
        # Depreciation gained `parts` (2026-12-02), pinned in tests/filingqa/calc/test_calc_da_parts.py;
        # the rest of its definition is as at d937987.
        other["depreciation_amortization"] = {
            k: v for k, v in other["depreciation_amortization"].items() if k != "parts"}
        canonical = json.dumps(other, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(hashlib.sha256(canonical).hexdigest(),
                         "44c2c28a8bbde42b72ceef7a35a54415511cb1b29a54c629aadbfd2e5140ffea")


class CashFlowFigureTests(unittest.TestCase):
    def assert_figure(self, metric, accession, ticker, start, end, filed, caption, heading, label,
                      tag, printed, *, outflow=False, cause=None):
        # Keep one real period, its printed sign, and the section that contains the selected row.
        number = f'<ix:nonFraction name="{tag}" contextRef="current" unitRef="usd" scale="3">{printed}</ix:nonFraction>'
        if outflow:
            number = f"({number})"
        body = (f"<p>{caption}</p><table><tr><td>{heading}</td></tr>"
                f"<tr><td>{label}</td><td>{number}</td></tr></table>")
        extraction, page = make_extraction(extra_body=body, hidden=False, period_start=start, period_end=end)
        spec = make_filing(accession, ticker=ticker, registrant=ticker, filed=filed, period_end=end,
                           page=page, extraction=extraction)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        corpus = make_corpus(folder, [spec])
        path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [accession])
        db = store.open_store(path)
        self.addCleanup(db.close)
        (fact_id, ordinal), = db.execute(
            "SELECT fact_id, ordinal FROM fact JOIN fact_figure USING (fact_id) WHERE name = ?", (tag,)
        )
        self.assertEqual(meaning.check(db, facts.load_metrics(METRICS_FILE)[metric], fact_id),
                         {"ok": cause is None, "cause": cause, "label": label,
                          "ordinal": ordinal if cause is None else None})

    def test_adi_capex(self):
        """DELIBERATE PIN. ADI's tagged investing outflow is refused on its printed net label."""
        self.assert_figure(
            "capex", "0000006281-26-000089", "ADI", "2025-11-02", "2026-10-31", "2026-11-24",
            "ANALOG DEVICES, INC. CONSOLIDATED STATEMENTS OF CASH FLOWS",
            "Cash flows from investing activities:", ADI_LABEL,
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment", "732,910", outflow=True, cause="label mismatch",
        )

    def test_wrb_stock_compensation(self):
        self.assert_figure(
            "stock_compensation", "0000011544-26-000005", "WRB", "2025-01-01", "2025-12-31", "2026-02-27",
            "W. R. BERKLEY CORPORATION AND SUBSIDIARIES CONSOLIDATED STATEMENTS OF CASH FLOWS",
            "Adjustments to reconcile net income to net cash from operating activities:", WRB_LABEL,
            "us-gaap:ShareBasedCompensation", "54,524",
        )
