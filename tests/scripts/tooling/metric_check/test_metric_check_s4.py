"""scripts/metric_check.py: the checking tool of design-v1-s4.md part B.

Atoms MK1 and MK2 of plan-s4.md and MK5 to MK7 of design-v1-s4b.md part E. Sources:
design-v1-s4.md B3 (the steps and what a pass is), B4 (the fixture files), decision H1
(independent AND adversarial verification) with rulings H9 and H11; design-v1-s4b.md C3 and C5
(the printed label and the three statuses) and part E. The names H9 fixed:

    main(argv) -> int
    select  --store FILE --sample FILE --out DIR     writes DIR/selected.json and
                                                     DIR/facts/<accession>.json
    compare --readings FILE --selected FILE          one JSON line per accession and metric,
                                                     exit 1 on any `fail` or `unverified`
    labels  --store FILE --known FILE [--write-known]
                                                     exit 1 when a label is accepted that the
                                                     known list does not hold

Sample file: a JSON list of {"accession", "metric"}; span is `year` for a 10-K and `quarter`
for a 10-Q, and the period end is the filing's own.
selected.json: a list in sample order of {"accession", "ticker", "metric", "span",
"period_end", "status", "value", "tag", "handle", "label"}; status is `value` with the four
filled (`label` is the label the meaning check accepted), or the status string of
facts.get_facts with the four null.
facts/<accession>.json: {"store_sha256", "filing": the nine filing columns, "facts": the twelve
fact columns of every fact of that filing under a candidate tag of any tagged metric, ordered
by fact_id, "printed": {"fact_figure": [...], "figure": [...], "cell": [...]}, the rows of the
store the label check reads for those facts}.
Readings file (tests/fixtures/s4/checked_values.json has this shape): a JSON list of
{"accession", "ticker", "metric", "span", "period_end", "block", "row", "label", "cell_text",
"scale", "value", "reader": {"model", "date"}, "second_value",
"expected": {"kind": "value" | "status" | "known_wrong", "reason"}, "role": "independent" |
"adversarial"} and, on an adversarial row, optionally "objection". A null value means "not
reported in this statement".
A result line of `compare` has at least {"accession", "metric", "result"}; for a pick refused
for its label it also has "status", the status string of the selected row (MK6).

The two sides never see each other: `select` takes no readings and `compare` opens no store
and runs no rule.
"""
import contextlib
import hashlib
import importlib
import io
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import facts, store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, ISO4217, LONG_PROSE, UNIT_DECLARATIONS, XBRLI,  # noqa: E402
                              make_corpus, make_filing)

G = "us-gaap:"
REVENUES = G + "Revenues"
REVENUES2 = G + "RevenueFromContractWithCustomerExcludingAssessedTax"
REVENUES4 = G + "RevenuesNetOfInterestExpense"
OI = G + "OperatingIncomeLoss"
NI = G + "NetIncomeLoss"
PL = G + "ProfitLoss"
TAX = G + "IncomeTaxExpenseBenefit"
EPS = G + "EarningsPerShareDiluted"
DDA = G + "DepreciationDepletionAndAmortization"
DA = G + "DepreciationAndAmortization"
MSFT_DA = "msft:DepreciationAmortizationAndOther"
IE = G + "InterestExpense"
CAPEX = G + "PaymentsToAcquirePropertyPlantAndEquipment"
CASH = G + "CashAndCashEquivalentsAtCarryingValue"
CASH2 = G + "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
ASSETS = G + "Assets"
EQUITY2 = G + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"

MCD_K = "0000063908-26-000035"
MCD_K2 = "0000063908-26-000041"     # a second annual report for the same year, filed later
MCD_Q = "0000063908-25-000060"
JPM_K = "0000019617-26-000010"
HON_K = "0000773840-26-000013"
DE_K = "0000315189-26-000004"
EBAY_K = "0001065088-26-000006"
CSGP_K = "0001057352-26-000009"
MSFT_K = "0000789019-26-000050"
NEW_K = "0000999999-26-000001"      # in the larger store only (LabelsTests)

SELECTED_KEYS = {"accession", "ticker", "metric", "span", "period_end", "status", "value", "tag",
                 "handle", "label"}
FILING_COLUMNS = ["accession", "ticker", "form", "filed", "period_end", "is_amendment", "sec_url",
                  "page_sha256", "extraction_sha256"]
FACT_COLUMNS = ["fact_id", "accession", "name", "numerator", "denominator", "unit_label",
                "period_start", "period_end", "span", "members", "value", "conflict"]
PRINTED_COLUMNS = {
    "fact_figure": ["fact_id", "ordinal"],
    "figure": ["accession", "ordinal", "block", "row", "position", "list_position", "name", "unit_id",
               "visible", "value", "skip", "period_start", "period_end", "members"],
    "cell": ["accession", "block", "row", "position", "colspan", "rowspan", "text"],
}
OLD_CAUSES = ("no tag found", "conflict", "wrong sign", "wrong unit")
SEGMENT_PROFIT = 'label mismatch: "Total Segment profit"'
OUTSIDE = 'not in statement: "Total operating profit"'
NEW_CAUSES = (SEGMENT_PROFIT, OUTSIDE, "no printed label")
CAMPUS = "Purchases of property, equipment, and other assets for new campuses"

INCOME_TITLE = "CONSOLIDATED STATEMENTS OF INCOME"
BALANCE_TITLE = "CONSOLIDATED BALANCE SHEETS"
CASH_FLOW_TITLE = "CONSOLIDATED STATEMENTS OF CASH FLOWS"
NOTE_TITLE = "The table below gives more detail of the amounts discussed in this note to the financial statements."
MEMBER = ('<xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="test:Axis">test:Member'
          '</xbrldi:explicitMember></xbrli:segment></xbrli:entity>')
EXTRA_UNITS = '<xbrli:unit id="eur"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>'
CONTEXTS = {
    "fy": ("2025-01-01", "2025-12-31", False),
    "py": ("2024-01-01", "2024-12-31", False),
    "fy_member": ("2025-01-01", "2025-12-31", True),
    "end": (None, "2025-12-31", False),
    "pend": (None, "2024-12-31", False),
    "q2": ("2025-04-01", "2025-06-30", False),
    "h1": ("2025-01-01", "2025-06-30", False),
    "q2end": (None, "2025-06-30", False),
}


def fig(tag, context, text, unit="usd", scale=6, negative=False):
    sign = ' sign="-"' if negative else ""
    body = (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="{unit}" '
            f'scale="{scale}"{sign}>{text}</ix:nonFraction>')
    return f"({body})" if negative else body


def table(rows, title):
    """A table of (printed label, cell) rows, and the prose just before it, which ends with
    `title`. A statement's title makes the table that statement."""
    body = "".join(f"<tr><td>{label}</td><td>{cell}</td></tr>" for label, cell in rows)
    return f"<p>{title}</p><table>{body}</table>"


def income_statement(rows, context="fy"):
    """An income statement by its title and by its tags: it holds, with no members, net
    income, income tax and an earnings-per-share figure (design-v1-s4b.md C3 step 5)."""
    return table([*rows,
                  ("Provision for income taxes", fig(TAX, context, "2,100")),
                  ("Net income", fig(NI, context, "8,563")),
                  ("Diluted earnings per share", fig(EPS, context, "11.95", unit="USD_per_share", scale=0))],
                 INCOME_TITLE)


def spec(accession, ticker, tables, *, form="10-K", filed="2026-02-24", period_end="2025-12-31", sentences=()):
    contexts = "".join(
        '<xbrli:context id="{}">{}<xbrli:period>{}</xbrli:period></xbrli:context>'.format(
            name, MEMBER if member else "",
            f"<xbrli:instant>{end}</xbrli:instant>" if start is None
            else f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>")
        for name, (start, end, member) in CONTEXTS.items())
    prose = "".join(f"<p>For the period the amount recognised was {figure} in total.</p>" for figure in sentences)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="{ISO4217}"
 xmlns:currency="{ISO4217}" xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:msft="http://www.microsoft.com/20260630" xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}{EXTRA_UNITS}{contexts}</ix:header>
<p>{LONG_PROSE}</p>
{''.join(tables)}
{prose}<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, ticker=ticker,
                       registrant=f"{ticker} Corporation", form=form, filed=filed, period_end=period_end)


def sample_specs():
    """Nine filings, each row labelled as a filing would label it."""
    mcd = spec(MCD_K, "MCD", [
        income_statement([
            ("Total revenues", fig(REVENUES, "fy", "26,885")),
            ("Operating income", fig(OI, "fy", "12,393")),
            ("Depreciation and amortization", fig(DDA, "fy", "457")),          # the partial line
            ("Interest expense", fig(IE, "fy", "1,906", negative=True)),
        ]),
        # Other facts under the picked tag, printed BEFORE the pick: a member, the prior
        # year, another unit and span. Their labels are not the pick's label.
        table([
            ("Depreciation and amortization of franchised restaurants", fig(DA, "fy_member", "900")),
            ("Depreciation and amortization in 2024", fig(DA, "py", "2,097")),
            ("Depreciation and amortization of the European business", fig(DA, "h1", "5", unit="customUSD")),
            ("Depreciation", fig(G + "Depreciation", "fy", "1,600")),              # a part tag
            ("Cost of sales", fig(G + "CostOfRevenue", "fy", "11,000")),
        ], NOTE_TITLE),
        table([("Total depreciation and amortization", fig(DA, "fy", "2,199"))], CASH_FLOW_TITLE),
        table([
            ("Cash and equivalents", fig(CASH, "end", "774")),
            ("Total assets", fig(ASSETS, "end", "59,555") + fig(ASSETS, "end", "59,556")),
        ], BALANCE_TITLE),
    ])
    mcd_again = spec(MCD_K2, "MCD", [income_statement([("Operating income", fig(OI, "fy", "12,400"))])],
                     filed="2026-03-30")
    quarter = spec(MCD_Q, "MCD", [
        income_statement([("Total revenues", fig(REVENUES, "q2", "6,843", unit="eur")),
                          ("Operating income", fig(OI, "q2", "3,000"))], context="q2"),
        table([("Cash and equivalents", fig(CASH, "q2end", "1,877"))], BALANCE_TITLE),
    ], form="10-Q", filed="2025-08-05", period_end="2025-06-30")
    jpm = spec(JPM_K, "JPM", [
        table([("Total net revenue", fig(REVENUES4, "fy", "182,447", unit="customUSD")
                + fig(REVENUES4, "fy", "182,448", unit="customUSD")),
               ("Net income", fig(NI, "fy", "57,048"))], INCOME_TITLE),
        table([("Depreciation", fig(G + "Depreciation", "fy", "1,600"))], NOTE_TITLE),   # a part and no total
    ], filed="2026-02-13")
    # Honeywell: no operating income line in the statement; the tag sits on the segment total.
    hon = spec(HON_K, "HON", [
        table([("Net sales", fig(REVENUES2, "fy", "37,442")), ("Tax expense", fig(TAX, "fy", "1,008")),
               ("Net income attributable to Honeywell", fig(NI, "fy", "4,729")),
               ("Diluted earnings per share", fig(EPS, "fy", "7.40", unit="USD_per_share", scale=0))],
              "HONEYWELL INTERNATIONAL INC. CONSOLIDATED STATEMENT OF OPERATIONS"),
        table([("Total Segment profit", fig(OI, "fy", "8,127"))],
              "HONEYWELL INTERNATIONAL INC. NOTES TO CONSOLIDATED FINANCIAL STATEMENTS—(Continued)"),
    ], filed="2026-02-17")
    # Deere: the label reads like the metric and the figure is printed only in a note.
    # Its revenue is printed twice: first in a note, on a row whose label does not pass, then
    # in the statement.
    de = spec(DE_K, "DE", [table([("External customers", fig(REVENUES, "fy", "51,716"))], NOTE_TITLE),
                           income_statement([("Total net sales and revenues", fig(REVENUES, "fy", "51,716"))]),
                           table([("Total operating profit", fig(OI, "fy", "9,039"))], NOTE_TITLE)],
              filed="2026-02-11")
    # eBay: depreciation tagged only in a sentence.
    ebay = spec(EBAY_K, "EBAY", [income_statement([("Net revenues", fig(REVENUES, "fy", "10,283"))])],
                sentences=[fig(DDA, "fy", "421")], filed="2026-02-12")
    # CoStar (design-v1-s4b.md D4): the tag sits on the new-campus line; a label rule cannot tell.
    csgp = spec(CSGP_K, "CSGP", [table([(CAMPUS, fig(CAPEX, "fy", "307"))], CASH_FLOW_TITLE)], filed="2026-02-18")
    msft = spec(MSFT_K, "MSFT", [
        table([("Total revenue", fig(REVENUES, "fy", "281,724", unit="U_MS_USD")),
               ("Net income", fig(PL, "fy", "101,832", unit="U_MS_USD"))], INCOME_TITLE),
        table([("Depreciation, amortization, and other", fig(MSFT_DA, "fy", "38,534", unit="U_MS_USD"))],
              CASH_FLOW_TITLE),
        table([("Cash, cash equivalents and restricted cash", fig(CASH2, "end", "30,242", unit="U_MS_USD")),
               # A generic row label, read with its section heading.
               ("Stockholders' equity:", ""),
               ("Total", fig(EQUITY2, "end", "343,479", unit="U_MS_USD"))], BALANCE_TITLE),
    ], filed="2026-07-30")
    return [mcd, mcd_again, quarter, jpm, hon, de, ebay, csgp, msft]


def new_company():
    """One more annual report, whose operating income is printed under a label none of the
    nine uses."""
    return spec(NEW_K, "NEW", [income_statement([("Income from operations", fig(OI, "fy", "640"))])],
                filed="2026-02-20")


STORES = {}


def setUpModule():
    """The stores are built once: `store` holds the nine filings, `larger` holds one more."""
    folder = tempfile.TemporaryDirectory()
    STORES["folder"] = folder
    for name, specs in (("store", sample_specs()), ("larger", [*sample_specs(), new_company()])):
        root = Path(folder.name) / name
        root.mkdir()
        corpus = make_corpus(root / "corpus", specs)
        path = root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [item["accession"] for item in specs])
        STORES[name] = path
        STORES[name + "_bytes"] = path.read_bytes()     # the store as the loader left it


def tearDownModule():
    STORES.pop("folder").cleanup()


class MetricCheckCase(unittest.TestCase):
    """Every test runs the tool the way a shell would, through main."""

    def setUp(self):
        # Imported here, so that a missing module fails each test and not the whole file.
        self.tool = importlib.import_module("metric_check")
        self.store_path = STORES["store"]
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def run_tool(self, *argv):
        """(exit code, stdout). A usage error (argparse's SystemExit) is returned as its code."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.tool.main([str(item) for item in argv])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def write(self, name, document):
        path = self.work / name
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def select(self, sample, out="out"):
        code, _ = self.run_tool("select", "--store", self.store_path, "--sample",
                                self.write("sample.json", sample), "--out", self.work / out)
        self.assertEqual(code, 0)
        self.assertIs(type(code), int)
        return json.loads((self.work / out / "selected.json").read_text(encoding="utf-8"))

    def store_rows(self, sql, parameters=()):
        with contextlib.closing(store.open_store(self.store_path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(sql, parameters)]


def value_row(accession, ticker, metric, span, period_end, value, tag, handle, label):
    return {"accession": accession, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end, "status": "value", "value": value, "tag": tag,
            "handle": handle, "label": label}


def status_row(accession, ticker, metric, span, period_end, cause):
    return {"accession": accession, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end, "status": cause, "value": None, "tag": None,
            "handle": None, "label": None}


def fact_id(accession, name, start, end):
    identity = [accession, name, [], [[[ISO4217, "USD"]], []], start, end]
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "F-" + hashlib.sha256(raw).hexdigest()[:16]


YEAR = ("2025-01-01", "2025-12-31")
# Each sample row beside the row `select` must write for it.
EXPECTED = [
    ({"accession": MCD_K, "metric": "operating_income"},
     value_row(MCD_K, "MCD", "operating_income", "year", "2025-12-31", "12393000000", OI,
               fact_id(MCD_K, OI, *YEAR), "Operating income")),
    # The rule's pick is the total on the cash-flow statement, and the label is that row's:
    # not the income statement's partial line, and not the rows printed before it under the
    # same tag.
    ({"accession": MCD_K, "metric": "depreciation_amortization"},
     value_row(MCD_K, "MCD", "depreciation_amortization", "year", "2025-12-31", "2199000000", DA,
               fact_id(MCD_K, DA, *YEAR), "Total depreciation and amortization")),
    ({"accession": JPM_K, "metric": "operating_income"},
     status_row(JPM_K, "JPM", "operating_income", "year", "2025-12-31", "no tag found")),
    ({"accession": MCD_K, "metric": "interest_expense"},
     status_row(MCD_K, "MCD", "interest_expense", "year", "2025-12-31", "wrong sign")),
    ({"accession": MCD_K, "metric": "total_assets"},
     status_row(MCD_K, "MCD", "total_assets", "year", "2025-12-31", "conflict")),
    ({"accession": MCD_K, "metric": "cash"},
     value_row(MCD_K, "MCD", "cash", "year", "2025-12-31", "774000000", CASH,
               fact_id(MCD_K, CASH, None, "2025-12-31"), "Cash and equivalents")),
    ({"accession": MCD_Q, "metric": "operating_income"},
     value_row(MCD_Q, "MCD", "operating_income", "quarter", "2025-06-30", "3000000000", OI,
               fact_id(MCD_Q, OI, "2025-04-01", "2025-06-30"), "Operating income")),
    ({"accession": MCD_Q, "metric": "cash"},
     value_row(MCD_Q, "MCD", "cash", "quarter", "2025-06-30", "1877000000", CASH,
               fact_id(MCD_Q, CASH, None, "2025-06-30"), "Cash and equivalents")),
    ({"accession": JPM_K, "metric": "net_income"},
     value_row(JPM_K, "JPM", "net_income", "year", "2025-12-31", "57048000000", NI,
               fact_id(JPM_K, NI, *YEAR), "Net income")),
    # H7, H8, H11: the cause is named; a fact in another unit that is also in conflict is a conflict.
    ({"accession": MCD_Q, "metric": "revenue"},
     status_row(MCD_Q, "MCD", "revenue", "quarter", "2025-06-30", "wrong unit")),
    ({"accession": JPM_K, "metric": "revenue"},
     status_row(JPM_K, "JPM", "revenue", "year", "2025-12-31", "conflict")),
    # A5: a part is not the total. A filing with the part alone has no depreciation and amortisation.
    ({"accession": JPM_K, "metric": "depreciation_amortization"},
     status_row(JPM_K, "JPM", "depreciation_amortization", "year", "2025-12-31", "no tag found")),
    # H13.
    ({"accession": MCD_Q, "metric": "depreciation_amortization"},
     status_row(MCD_Q, "MCD", "depreciation_amortization", "quarter", "2025-06-30", "not available by quarter")),
    # MK5: a pick refused for its label is a status row.
    ({"accession": HON_K, "metric": "operating_income"},
     status_row(HON_K, "HON", "operating_income", "year", "2025-12-31", SEGMENT_PROFIT)),
    ({"accession": DE_K, "metric": "operating_income"},
     status_row(DE_K, "DE", "operating_income", "year", "2025-12-31", OUTSIDE)),
    ({"accession": EBAY_K, "metric": "depreciation_amortization"},
     status_row(EBAY_K, "EBAY", "depreciation_amortization", "year", "2025-12-31", "no printed label")),
    ({"accession": HON_K, "metric": "revenue"},
     value_row(HON_K, "HON", "revenue", "year", "2025-12-31", "37442000000", REVENUES2,
               fact_id(HON_K, REVENUES2, *YEAR), "Net sales")),
    ({"accession": CSGP_K, "metric": "capex"},
     value_row(CSGP_K, "CSGP", "capex", "year", "2025-12-31", "307000000", CAPEX,
               fact_id(CSGP_K, CAPEX, *YEAR), CAMPUS)),
    ({"accession": MSFT_K, "metric": "depreciation_amortization"},
     value_row(MSFT_K, "MSFT", "depreciation_amortization", "year", "2025-12-31", "38534000000", MSFT_DA,
               fact_id(MSFT_K, MSFT_DA, *YEAR), "Depreciation, amortization, and other")),
    # MK5 and C3 step 6: the label is that of the place the check accepted, which is not always
    # the first place the figure is printed; for a generic row label it is "heading: row label".
    ({"accession": DE_K, "metric": "revenue"},
     value_row(DE_K, "DE", "revenue", "year", "2025-12-31", "51716000000", REVENUES,
               fact_id(DE_K, REVENUES, *YEAR), "Total net sales and revenues")),
    ({"accession": MSFT_K, "metric": "equity"},
     value_row(MSFT_K, "MSFT", "equity", "year", "2025-12-31", "343479000000", EQUITY2,
               fact_id(MSFT_K, EQUITY2, None, "2025-12-31"), "Stockholders' equity: Total")),
    # MK1: "what facts.get_facts selects". The year's operating income as first reported is
    # the first report's, so the row for the second report carries the first report's fact.
    ({"accession": MCD_K2, "metric": "operating_income"},
     value_row(MCD_K2, "MCD", "operating_income", "year", "2025-12-31", "12393000000", OI,
               fact_id(MCD_K, OI, *YEAR), "Operating income")),
]
SAMPLE = [sample for sample, _ in EXPECTED]
SAMPLED = sorted({sample["accession"] for sample in SAMPLE})


# --------------------------------------------------------------------------------------------
# MK1 and MK5: select
# --------------------------------------------------------------------------------------------

class SelectTests(MetricCheckCase):
    def test_selected_json_is_one_exact_row_per_sample_row_in_sample_order(self):
        selected = self.select(SAMPLE)
        self.assertEqual(len(selected), len(EXPECTED))
        for row, (sample, expected) in zip(selected, EXPECTED):
            with self.subTest(**sample):
                self.assertEqual(row, expected)

    def test_every_row_has_exactly_the_ten_keys_and_nothing_of_a_reader(self):
        for row in self.select(SAMPLE):
            with self.subTest(accession=row["accession"], metric=row["metric"]):
                self.assertEqual(set(row), SELECTED_KEYS)
                if row["status"] == "value":
                    for key in ("value", "tag", "handle", "label"):
                        self.assertIsInstance(row[key], str)
                else:
                    self.assertEqual([row[key] for key in ("value", "tag", "handle", "label")], [None] * 4)

    def test_each_row_is_what_get_facts_selects_for_the_filings_own_period(self):
        selected = self.select(SAMPLE)
        with contextlib.closing(store.open_store(self.store_path)) as db:
            for row in selected:
                with self.subTest(accession=row["accession"], metric=row["metric"]):
                    form, period_end = db.execute("SELECT form, period_end FROM filing WHERE accession = ?",
                                                  (row["accession"],)).fetchone()
                    span = {"10-K": "year", "10-Q": "quarter"}[form]
                    self.assertEqual((row["span"], row["period_end"]), (span, period_end))
                    item = facts.get_facts(db, [row["ticker"]], row["metric"], span, period_end, [form])[0]
                    if item["kind"] == "evidence":
                        self.assertEqual((row["status"], row["value"], row["tag"], row["handle"]),
                                         ("value", item["value"], item["tag"], item["handle"]))
                    else:
                        self.assertEqual(row["status"], item["status"])

    def test_a_pick_refused_for_its_label_is_a_status_row_that_quotes_the_label(self):
        """MK5. Honeywell's 8,127 million is not selected: the row says why."""
        selected = self.select([{"accession": HON_K, "metric": "operating_income"},
                                {"accession": DE_K, "metric": "operating_income"},
                                {"accession": EBAY_K, "metric": "depreciation_amortization"}])
        self.assertEqual([row["status"] for row in selected], list(NEW_CAUSES))
        for row in selected:
            self.assertEqual([row[key] for key in ("value", "tag", "handle", "label")], [None] * 4)
            self.assertNotIn("8127", json.dumps(row))

    def test_the_label_of_a_value_row_is_the_label_the_check_accepted(self):
        """MK5: the label of the pick's own row. For depreciation it is neither the row of the
        smaller candidate nor a row printed earlier under the picked tag with a member, for
        another year or in another unit."""
        selected = self.select([{"accession": MCD_K, "metric": "depreciation_amortization"},
                                {"accession": CSGP_K, "metric": "capex"},
                                {"accession": MSFT_K, "metric": "depreciation_amortization"}])
        self.assertEqual([row["label"] for row in selected],
                         ["Total depreciation and amortization", CAMPUS, "Depreciation, amortization, and other"])

    def test_the_row_for_a_later_report_of_the_same_year_is_the_figure_as_first_reported(self):
        selected = self.select([{"accession": MCD_K2, "metric": "operating_income"}])
        self.assertEqual((selected[0]["accession"], selected[0]["value"]), (MCD_K2, "12393000000"))
        self.assertEqual(selected[0]["handle"], fact_id(MCD_K, OI, *YEAR))
        self.assertNotEqual(selected[0]["handle"], fact_id(MCD_K2, OI, *YEAR))

    def test_sample_order_and_repeats_are_kept(self):
        sample = [SAMPLE[5], SAMPLE[0], SAMPLE[5]]
        selected = self.select(sample)
        self.assertEqual([(row["accession"], row["metric"]) for row in selected],
                         [(row["accession"], row["metric"]) for row in sample])
        self.assertEqual(selected[0], selected[2])

    def test_the_store_is_only_read(self):
        # On a copy of the store as loaded, so that nothing an earlier run did can hide a write.
        folder = self.work / "fresh"
        folder.mkdir()
        fresh = folder / "store.sqlite"
        fresh.write_bytes(STORES["store_bytes"])
        before = hashlib.sha256(fresh.read_bytes()).hexdigest()
        code, _ = self.run_tool("select", "--store", fresh, "--sample", self.write("sample.json", SAMPLE),
                                "--out", self.work / "out")
        self.assertEqual(code, 0)
        self.assertEqual(hashlib.sha256(fresh.read_bytes()).hexdigest(), before)
        self.assertEqual([path.name for path in folder.iterdir()], ["store.sqlite"])
        exported = json.loads((self.work / "out" / "facts" / f"{MCD_K}.json").read_text(encoding="utf-8"))
        self.assertEqual(exported["store_sha256"], before)

    def test_select_writes_only_selected_json_and_the_facts_folder(self):
        self.select(SAMPLE)
        out = self.work / "out"
        self.assertEqual(sorted(path.name for path in out.iterdir()), ["facts", "selected.json"])
        self.assertEqual(sorted(path.name for path in (out / "facts").iterdir()),
                         [f"{accession}.json" for accession in SAMPLED])
        self.assertEqual(len(SAMPLED), 9)

    def test_select_creates_the_output_folder(self):
        self.select(SAMPLE[:1], out="deep/er/out")
        self.assertTrue((self.work / "deep" / "er" / "out" / "selected.json").is_file())


class FixtureExportTests(MetricCheckCase):
    """B4: per sampled filing, its `filing` row and the `fact` rows for every candidate tag of
    every metric (all members, all units, conflicts included), with the store's SHA-256. MK5:
    and the rows of the store the label check reads for those facts, under `printed`."""

    MCD_TAGS = {REVENUES, OI, DDA, DA, IE, TAX, NI, CASH, ASSETS}

    def exported(self, accession, sample=SAMPLE):
        self.select(sample)
        return json.loads((self.work / "out" / "facts" / f"{accession}.json").read_text(encoding="utf-8"))

    def test_the_file_has_exactly_four_keys_and_the_stores_sha256(self):
        for accession in (MCD_K, MCD_Q, JPM_K):
            with self.subTest(accession=accession):
                document = self.exported(accession)
                self.assertEqual(set(document), {"store_sha256", "filing", "facts", "printed"})
                self.assertEqual(document["store_sha256"],
                                 hashlib.sha256(self.store_path.read_bytes()).hexdigest())
                self.assertEqual(document["store_sha256"], store.fingerprint(self.store_path))

    def test_filing_is_the_stores_row_with_its_nine_columns(self):
        for accession in (MCD_K, MCD_Q, JPM_K):
            with self.subTest(accession=accession):
                filing = self.exported(accession)["filing"]
                self.assertEqual(sorted(filing), sorted(FILING_COLUMNS))
                self.assertEqual([filing], self.store_rows(
                    f"SELECT {', '.join(FILING_COLUMNS)} FROM filing WHERE accession = ?", (accession,)))
        filing = self.exported(MCD_Q)["filing"]
        self.assertEqual((filing["ticker"], filing["form"], filing["filed"], filing["period_end"],
                          filing["is_amendment"]), ("MCD", "10-Q", "2025-08-05", "2025-06-30", 0))

    def test_facts_are_the_stores_rows_with_twelve_columns_ordered_by_fact_id(self):
        exported = self.exported(MCD_K)["facts"]
        for row in exported:
            self.assertEqual(sorted(row), sorted(FACT_COLUMNS))
        self.assertEqual([row["fact_id"] for row in exported], sorted(row["fact_id"] for row in exported))
        names = sorted(self.MCD_TAGS)
        expected = self.store_rows(
            f"SELECT {', '.join(FACT_COLUMNS)} FROM fact WHERE accession = ? "
            f"AND name IN ({', '.join('?' for _ in names)}) ORDER BY fact_id", (MCD_K, *names))
        self.assertEqual(exported, expected)
        self.assertEqual(len(exported), 12)

    def test_members_other_units_other_periods_and_conflicts_are_all_exported(self):
        exported = self.exported(MCD_K)["facts"]
        by = {(row["name"], row["period_start"], row["period_end"], row["members"] != "[]",
               row["unit_label"]): row for row in exported}
        self.assertEqual(len(by), len(exported))
        usd = by[(DA, "2025-01-01", "2025-12-31", False, "USD")]
        self.assertEqual((usd["value"], usd["conflict"], usd["span"]), ("2199000000", 0, "year"))
        self.assertIn((DA, "2025-01-01", "2025-12-31", True, "USD"), by)        # a member
        self.assertIn((DA, "2024-01-01", "2024-12-31", False, "USD"), by)       # a comparative
        other_unit = [row for row in exported if row["name"] == DA and row["period_end"] == "2025-06-30"]
        self.assertEqual(len(other_unit), 1)                                     # another unit and span
        self.assertEqual((other_unit[0]["span"], other_unit[0]["value"]), ("other", "5000000"))
        self.assertNotEqual(other_unit[0]["numerator"], usd["numerator"])
        self.assertEqual(by[(ASSETS, None, "2025-12-31", False, "USD")]["conflict"], 1)
        negative = by[(IE, "2025-01-01", "2025-12-31", False, "USD")]
        self.assertEqual(negative["value"], "-1906000000")
        self.assertIn((DDA, "2025-01-01", "2025-12-31", False, "USD"), by)      # the partial line

    def test_facts_under_tags_that_are_no_metrics_candidate_are_left_out(self):
        names = {row["name"] for row in self.exported(MCD_K)["facts"]}
        self.assertEqual(names, self.MCD_TAGS)
        self.assertNotIn(G + "Depreciation", names)
        self.assertNotIn(G + "CostOfRevenue", names)
        self.assertNotIn(EPS, names)
        self.assertEqual({row["name"] for row in self.exported(JPM_K)["facts"]}, {REVENUES4, NI})

    def test_the_export_holds_every_metrics_candidates_not_only_the_sampled_metrics(self):
        # Sampled for one metric; the filing's file still carries the rows of all of them.
        exported = self.exported(MCD_K, sample=[{"accession": MCD_K, "metric": "cash"}])["facts"]
        self.assertEqual({row["name"] for row in exported}, self.MCD_TAGS)
        self.assertEqual(sorted(path.name for path in (self.work / "out" / "facts").iterdir()),
                         [f"{MCD_K}.json"])

    def test_lower_candidates_revenue_and_a_companys_own_tag_are_exported(self):
        # Read from the metrics file, whatever the prefix and whatever the rank: Microsoft's
        # own depreciation tag, a revenue tag, the second net income, cash and equity tags.
        exported = self.exported(MSFT_K, sample=[{"accession": MSFT_K, "metric": "cash"}])["facts"]
        self.assertEqual({row["name"] for row in exported}, {REVENUES, PL, MSFT_DA, CASH2, EQUITY2})
        self.assertEqual({row["name"]: row["value"] for row in exported}[MSFT_DA], "38534000000")

    def test_a_filing_has_only_its_own_facts(self):
        for accession in (MCD_K, MCD_K2, MCD_Q, JPM_K):
            with self.subTest(accession=accession):
                document = self.exported(accession)
                self.assertEqual({row["accession"] for row in document["facts"]}, {accession})
                self.assertEqual({row["accession"] for row in document["printed"]["figure"]}, {accession})
                self.assertEqual({row["accession"] for row in document["printed"]["cell"]}, {accession})
        self.assertEqual(sorted((row["name"], row["value"]) for row in self.exported(MCD_K2)["facts"]),
                         [(TAX, "2100000000"), (NI, "8563000000"), (OI, "12400000000")])

    def test_printed_holds_store_rows_of_three_tables_with_their_columns(self):
        for accession in (MCD_K, HON_K, EBAY_K):
            with self.subTest(accession=accession):
                printed = self.exported(accession)["printed"]
                self.assertEqual(set(printed), set(PRINTED_COLUMNS))
                for name, columns in PRINTED_COLUMNS.items():
                    self.assertIsInstance(printed[name], list)
                    key = "fact_id" if name == "fact_figure" else "accession"
                    stored = self.store_rows(f"SELECT {', '.join(columns)} FROM {name}")
                    for row in printed[name]:
                        self.assertEqual(sorted(row), sorted(columns))
                        self.assertIn(row, stored, (name, row.get(key)))

    def test_printed_links_every_exported_fact_to_its_figures_and_their_rows(self):
        for accession in (MCD_K, HON_K, EBAY_K, MSFT_K):
            with self.subTest(accession=accession):
                document = self.exported(accession)
                printed = document["printed"]
                fact_ids = [row["fact_id"] for row in document["facts"]]
                links = self.store_rows(
                    f"SELECT fact_id, ordinal FROM fact_figure WHERE fact_id IN ({', '.join('?' for _ in fact_ids)})",
                    fact_ids)
                key = lambda row: (row["fact_id"], row["ordinal"])  # noqa: E731
                self.assertEqual(sorted(printed["fact_figure"], key=key), sorted(links, key=key))
                self.assertGreaterEqual(len(links), len(fact_ids))
                figures = {row["ordinal"]: row for row in printed["figure"]}
                cells = {(row["block"], row["row"], row["position"]) for row in printed["cell"]}
                for link in links:
                    self.assertIn(link["ordinal"], figures)
                    figure = figures[link["ordinal"]]
                    if figure["position"] is not None:
                        # The figure's own cell and the label cell of its row.
                        self.assertIn((figure["block"], figure["row"], figure["position"]), cells)
                        self.assertIn((figure["block"], figure["row"], 0), cells)

    def test_a_figure_in_a_sentence_is_exported_with_no_cell(self):
        document = self.exported(EBAY_K)
        fact = next(row for row in document["facts"] if row["name"] == DDA)
        ordinals = [row["ordinal"] for row in document["printed"]["fact_figure"] if row["fact_id"] == fact["fact_id"]]
        self.assertEqual(len(ordinals), 1)
        figure = next(row for row in document["printed"]["figure"] if row["ordinal"] == ordinals[0])
        self.assertEqual((figure["row"], figure["position"], figure["name"]), (None, None, DDA))

    def test_a_store_rebuilt_from_the_exported_rows_gives_the_same_selection(self):
        # B4 and MK5: tests build a small SQLite store from these rows, "so a fixture store
        # can be checked": values, statuses and the three label statuses come out the same.
        selected = self.select(SAMPLE)
        rebuilt = self.work / "rebuilt.sqlite"
        with contextlib.closing(sqlite3.connect(rebuilt)) as db, db:
            store.create_schema(db)
            for accession in SAMPLED:
                document = json.loads((self.work / "out" / "facts" / f"{accession}.json").read_text())
                db.execute(f"INSERT INTO filing ({', '.join(FILING_COLUMNS)}) VALUES (?,?,?,?,?,?,?,?,?)",
                           [document["filing"][column] for column in FILING_COLUMNS])
                for row in document["facts"]:
                    db.execute(f"INSERT INTO fact ({', '.join(FACT_COLUMNS)}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               [row[column] for column in FACT_COLUMNS])
                for name, columns in PRINTED_COLUMNS.items():
                    for row in document["printed"][name]:
                        db.execute(f"INSERT INTO {name} ({', '.join(columns)}) "
                                   f"VALUES ({', '.join('?' for _ in columns)})", [row[column] for column in columns])
        with contextlib.closing(store.open_store(rebuilt)) as db:
            for row in selected:
                with self.subTest(accession=row["accession"], metric=row["metric"]):
                    form = {"year": "10-K", "quarter": "10-Q"}[row["span"]]
                    item = facts.get_facts(db, [row["ticker"]], row["metric"], row["span"],
                                           row["period_end"], [form])[0]
                    self.assertEqual((item.get("value"), item.get("tag"), item.get("handle"),
                                      item.get("status", "value")),
                                     (row["value"], row["tag"], row["handle"], row["status"]))
        # And the tool, run on the rebuilt store, writes the same rows, labels included.
        code, _ = self.run_tool("select", "--store", rebuilt, "--sample", self.work / "sample.json",
                                "--out", self.work / "again")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.work / "again" / "selected.json").read_text(encoding="utf-8")), selected)


# --------------------------------------------------------------------------------------------
# MK2 and MK6: compare
# --------------------------------------------------------------------------------------------

def pick(metric="operating_income", value="12393000000", accession=MCD_K, ticker="MCD",
         period_end="2025-12-31", span="year", cause=None):
    if cause is not None:
        return status_row(accession, ticker, metric, span, period_end, cause)
    return value_row(accession, ticker, metric, span, period_end, value, OI, "F-0123456789abcdef",
                     "Operating income")


def reading(role, value="12393000000", metric="operating_income", accession=MCD_K, ticker="MCD",
            period_end="2025-12-31", span="year", second_value=None, expected="value", reason=None,
            **extra):
    row = {"accession": accession, "ticker": ticker, "metric": metric, "span": span,
           "period_end": period_end, "block": 2, "row": 1, "label": "Operating income",
           "cell_text": "12,393", "scale": "millions", "value": value,
           "reader": {"model": "reader-a", "date": "2026-12-01"}, "second_value": second_value,
           "expected": {"kind": expected, "reason": reason}, "role": role}
    row.update(extra)
    return row


def both(value="12393000000", adversarial_value=None, **options):
    return [reading("independent", value, **options),
            reading("adversarial", value if adversarial_value is None else adversarial_value, **options)]


class CompareCase(MetricCheckCase):
    def compare_lines(self, readings, selected):
        """(exit code, {(accession, metric): the line printed for it}). One JSON line per
        accession and metric, each with at least the three keys."""
        code, output = self.run_tool("compare", "--readings", self.write("readings.json", readings),
                                     "--selected", self.write("selected.json", selected))
        lines = {}
        for text in output.splitlines():
            if not text.strip():
                continue
            row = json.loads(text)
            self.assertGreaterEqual(set(row), {"accession", "metric", "result"})
            key = (row["accession"], row["metric"])
            self.assertNotIn(key, lines, "two lines for one accession and metric")
            lines[key] = row
        self.assertIs(type(code), int)
        return code, lines

    def compare(self, readings, selected):
        code, lines = self.compare_lines(readings, selected)
        return code, {key: row["result"] for key, row in lines.items()}

    def result(self, readings, selected=None):
        code, results = self.compare(readings, [selected or pick()])
        self.assertEqual(list(results), [(MCD_K, "operating_income")])
        return code, results[(MCD_K, "operating_income")]


class ComparePassTests(CompareCase):
    """B3 step 3 and H9: a pass needs an independent AND an adversarial reading, both equal to
    the rule's pick exactly as decimals, for the same period."""

    def test_both_readings_equal_to_the_pick_pass_and_exit_0(self):
        self.assertEqual(self.result(both()), (0, "pass"))

    def test_the_order_of_the_two_readings_does_not_matter(self):
        self.assertEqual(self.result(both()[::-1]), (0, "pass"))

    def test_values_are_compared_as_decimals_exactly_with_no_tolerance(self):
        cases = [
            ("12393000000.00", "pass"), ("12393000000", "pass"), ("1.2393E+10", "pass"),
            ("12393000001", "fail"), ("12392999999", "fail"), ("12393000000.01", "fail"),
            ("12393", "fail"),                      # the scale was not applied
            ("-12393000000", "fail"),               # the sign
            ("12400000000", "fail"),                # rounded
        ]
        for value, expected in cases:
            for role in ("independent", "adversarial"):
                with self.subTest(value=value, differing=role):
                    readings = both()
                    readings[0 if role == "independent" else 1]["value"] = value
                    self.assertEqual(self.result(readings), (0 if expected == "pass" else 1, expected))

    def test_a_negative_pick_is_compared_with_its_sign(self):
        # Boeing's operating loss: the readers must have read a loss.
        loss = pick(value="-773000000")
        self.assertEqual(self.result(both("-773000000"), loss), (0, "pass"))
        self.assertEqual(self.result(both("-773000000.0"), loss), (0, "pass"))
        self.assertEqual(self.result(both("773000000"), loss), (1, "fail"))
        self.assertEqual(self.result(both("-773000000", adversarial_value="773000000"), loss), (1, "fail"))
        self.assertEqual(self.result(both("773000000", adversarial_value="-773000000"), loss), (1, "fail"))

    def test_large_and_small_values_are_not_compared_as_floats(self):
        for mine, theirs in (("9007199254740993", "9007199254740992"),
                             ("0.1", "0.1000000000000000000001")):
            with self.subTest(pick=mine):
                self.assertEqual(self.result(both(theirs), pick(value=mine)), (1, "fail"))
                self.assertEqual(self.result(both(mine), pick(value=mine)), (0, "pass"))

    def test_the_period_must_match_its_end_and_its_span(self):
        for role in (0, 1):
            with self.subTest(differing=role, what="period_end"):
                readings = both()
                readings[role]["period_end"] = "2024-12-31"
                self.assertEqual(self.result(readings), (1, "fail"))
            with self.subTest(differing=role, what="span"):
                # A year-to-date column read for a quarter: the 10-Q cash-flow trap.
                quarter = pick(period_end="2025-06-30", span="quarter", value="3000000000")
                readings = both("3000000000", period_end="2025-06-30", span="quarter")
                self.assertEqual(self.result(readings, quarter), (0, "pass"))
                readings[role]["span"] = "year"
                self.assertEqual(self.result(readings, quarter), (1, "fail"))

    def test_not_reported_and_a_status_pass(self):
        for cause in OLD_CAUSES + NEW_CAUSES + ("not available by quarter",):
            with self.subTest(status=cause):
                self.assertEqual(self.result(both(None, expected="status"), pick(cause=cause)), (0, "pass"))

    def test_a_value_where_the_reader_found_none_fails(self):
        for role in (0, 1):
            with self.subTest(not_reported_by=role):
                readings = both()
                readings[role]["value"] = None
                self.assertEqual(self.result(readings), (1, "fail"))
        self.assertEqual(self.result(both(None)), (1, "fail"))

    def test_a_status_where_the_reader_found_a_value_fails(self):
        for cause in OLD_CAUSES + NEW_CAUSES:
            with self.subTest(status=cause):
                self.assertEqual(self.result(both(), pick(cause=cause)), (1, "fail"))
                mixed = both()
                mixed[1]["value"] = None
                self.assertEqual(self.result(mixed, pick(cause=cause)), (1, "fail"))

    def test_the_readings_that_count_are_those_of_the_same_accession_and_metric(self):
        selected = [pick(), pick(metric="net_income", value="8563000000"),
                    pick(accession=JPM_K, ticker="JPM", metric="net_income", value="57048000000")]
        readings = (both() + both("8563000000", metric="net_income")
                    + both("57048000000", metric="net_income", accession=JPM_K, ticker="JPM"))
        for order in (1, -1):
            with self.subTest(reading_order=order):
                code, results = self.compare(readings[::order], selected)
                self.assertEqual(results, {(MCD_K, "operating_income"): "pass", (MCD_K, "net_income"): "pass",
                                           (JPM_K, "net_income"): "pass"})
                self.assertEqual(code, 0)
        # McDonald's net income read for JPMorgan's row, and the reverse: both rows fail.
        crossed = (both() + both("57048000000", metric="net_income")
                   + both("8563000000", metric="net_income", accession=JPM_K, ticker="JPM"))
        code, results = self.compare(crossed, selected)
        self.assertEqual(results, {(MCD_K, "operating_income"): "pass", (MCD_K, "net_income"): "fail",
                                   (JPM_K, "net_income"): "fail"})
        self.assertEqual(code, 1)


class CompareRefusedPickTests(CompareCase):
    """MK6: a reading of "not reported in this statement" against a status row that begins
    `label mismatch`, `not in statement` or `no printed label` is a pass, and the result line
    carries the status."""

    def test_the_pass_line_carries_the_status_as_selected(self):
        for cause in NEW_CAUSES:
            with self.subTest(status=cause):
                code, lines = self.compare_lines(both(None, expected="status"), [pick(cause=cause)])
                line = lines[(MCD_K, "operating_income")]
                self.assertEqual((code, line["result"], line["status"]), (0, "pass", cause))

    def test_a_reader_who_found_the_line_in_the_statement_fails_the_row(self):
        # The rule refused a figure the readers say IS the measure: the rule or a reader is wrong.
        for cause in NEW_CAUSES:
            with self.subTest(status=cause):
                self.assertEqual(self.result(both("8127000000"), pick(cause=cause)), (1, "fail"))
                self.assertEqual(self.result([reading("independent", None), reading("adversarial", "8127000000")],
                                             pick(cause=cause)), (1, "fail"))

    def test_one_role_alone_is_still_unverified(self):
        for cause in NEW_CAUSES:
            with self.subTest(status=cause):
                self.assertEqual(self.result([reading("independent", None, expected="status")], pick(cause=cause)),
                                 (1, "unverified"))

    def test_an_objection_still_fails_the_row(self):
        readings = both(None, expected="status")
        readings[1]["objection"] = "The income statement prints Operating income on the row below."
        self.assertEqual(self.result(readings, pick(cause=SEGMENT_PROFIT)), (1, "fail"))


class CompareRolesTests(CompareCase):
    """H1 and H9: independent verification AND adversarial verification."""

    def test_one_role_alone_is_unverified_and_exits_1(self):
        for role in ("independent", "adversarial"):
            with self.subTest(only=role):
                self.assertEqual(self.result([reading(role)]), (1, "unverified"))

    def test_two_readings_of_one_role_are_still_unverified(self):
        for role in ("independent", "adversarial"):
            with self.subTest(only=role):
                self.assertEqual(self.result([reading(role), reading(role)]), (1, "unverified"))

    def test_a_pick_nobody_read_is_never_a_pass_and_exits_1(self):
        """H1: a metric ships only when both agree with the rule on every checked filing. What
        the result is called is the builder's (H11); that it is not a pass is not."""
        for readings in ([], both(metric="net_income"), both(accession=JPM_K, ticker="JPM")):
            with self.subTest(readings=len(readings)):
                code, results = self.compare(readings, [pick()])
                self.assertEqual(code, 1)
                self.assertNotIn(results.get((MCD_K, "operating_income")), ("pass", "known_wrong"))
        # Beside a row that passes, the unread row still fails the run.
        code, results = self.compare(both(), [pick(), pick(metric="net_income", value="8563000000")])
        self.assertEqual((code, results[(MCD_K, "operating_income")]), (1, "pass"))
        self.assertNotIn(results.get((MCD_K, "net_income")), ("pass", "known_wrong"))

    def test_the_other_role_on_another_accession_or_metric_does_not_verify_this_one(self):
        selected = [pick(), pick(metric="net_income")]
        readings = [reading("independent"), reading("adversarial", metric="net_income")]
        code, results = self.compare(readings, selected)
        self.assertEqual(results, {(MCD_K, "operating_income"): "unverified",
                                   (MCD_K, "net_income"): "unverified"})
        self.assertEqual(code, 1)
        readings = [reading("independent"), reading("adversarial", accession=JPM_K, ticker="JPM")]
        code, results = self.compare(readings, [pick(), pick(accession=JPM_K, ticker="JPM")])
        self.assertEqual(results, {(MCD_K, "operating_income"): "unverified",
                                   (JPM_K, "operating_income"): "unverified"})
        self.assertEqual(code, 1)

    def test_agreement_of_only_one_of_the_two_roles_fails(self):
        self.assertEqual(self.result(both("12393000000", adversarial_value="457000000")), (1, "fail"))
        self.assertEqual(self.result(both("457000000", adversarial_value="12393000000")), (1, "fail"))

    def test_an_objection_fails_the_row_whatever_the_values(self):
        readings = both()
        readings[1]["objection"] = "The line is labelled Total Segment profit, not operating income."
        self.assertEqual(self.result(readings), (1, "fail"))
        # Also when the rule returned a status and both readers found nothing.
        readings = both(None, expected="status")
        readings[1]["objection"] = "The statement has the line; the tag carries a member."
        self.assertEqual(self.result(readings, pick(cause="no tag found")), (1, "fail"))

    def test_an_adversarial_row_without_an_objection_passes(self):
        """The other side of the boundary: the key is optional."""
        readings = both()
        self.assertNotIn("objection", readings[1])
        self.assertEqual(self.result(readings), (0, "pass"))

    def test_one_failing_or_unverified_row_among_passes_exits_1(self):
        selected = [pick(), pick(metric="net_income", value="8563000000"),
                    pick(metric="income_tax", value="2100000000")]
        passing = both() + both("8563000000", metric="net_income") + both("2100000000", metric="income_tax")
        self.assertEqual(self.compare(passing, selected)[0], 0)
        failing = both() + both("8563000001", metric="net_income") + both("2100000000", metric="income_tax")
        code, results = self.compare(failing, selected)
        self.assertEqual((code, results[(MCD_K, "net_income")], results[(MCD_K, "operating_income")],
                          results[(MCD_K, "income_tax")]), (1, "fail", "pass", "pass"))
        unverified = both() + both("8563000000", metric="net_income") + [reading("independent", "2100000000",
                                                                                 metric="income_tax")]
        code, results = self.compare(unverified, selected)
        self.assertEqual((code, results[(MCD_K, "income_tax")], results[(MCD_K, "net_income")]),
                         (1, "unverified", "pass"))

    def test_there_is_one_line_for_each_selected_accession_and_metric_that_was_read(self):
        selected = [pick(), pick(metric="net_income", value="8563000000")]
        readings = both() + both("8563000000", metric="net_income")
        code, lines = self.compare_lines(readings, selected)       # the helper refuses a second line
        self.assertEqual(sorted(lines), [(MCD_K, "net_income"), (MCD_K, "operating_income")])
        self.assertEqual(code, 0)


class CompareSecondReaderTests(CompareCase):
    """B3 step 4: two readers who disagree make the row unread; an unread row is a failure."""

    def test_a_second_value_that_differs_fails_even_when_the_first_equals_the_pick(self):
        for role in (0, 1):
            with self.subTest(role=role):
                readings = both()
                readings[role]["second_value"] = "457000000"
                self.assertEqual(self.result(readings), (1, "fail"))

    def test_a_second_value_equal_as_a_decimal_passes(self):
        readings = both()
        readings[0]["second_value"] = "12393000000.0"
        readings[1]["second_value"] = "12393000000"
        self.assertEqual(self.result(readings), (0, "pass"))

    def test_a_second_reader_who_found_the_line_where_the_first_found_none_fails_a_status(self):
        for cause in ("no tag found", SEGMENT_PROFIT):
            for role in (0, 1):
                with self.subTest(status=cause, role=role):
                    readings = both(None, expected="status")
                    self.assertEqual(self.result(readings, pick(cause=cause)), (0, "pass"))
                    readings[role]["second_value"] = "2199000000"
                    self.assertEqual(self.result(readings, pick(cause=cause)), (1, "fail"))


class CompareKnownWrongTests(CompareCase):
    """B3 step 5 and MK2: a pick the rule is known to get wrong and cannot exclude is an
    expected failure with its reason, and does not fail the run. The example is CoStar's
    capital expenditure (design-v1-s4b.md D4 and ruling G6): the tag sits on the line for the
    new campus, whose label reads like the metric; the other purchases are on another line."""

    REASON = "The tag sits on the new-campus line only; other purchases are on another line (s4b D4)."

    def costar(self, expected="known_wrong", value="412000000", reason="given"):
        selected = pick(metric="capex", accession=CSGP_K, ticker="CSGP", value="307000000")
        if reason == "given":
            reason = self.REASON if expected == "known_wrong" else None
        readings = both(value, metric="capex", accession=CSGP_K, ticker="CSGP", expected=expected, reason=reason)
        code, results = self.compare(readings, [selected])
        return code, results[(CSGP_K, "capex")]

    def test_a_failure_marked_known_wrong_is_reported_as_such_and_exits_0(self):
        self.assertEqual(self.costar(), (0, "known_wrong"))

    def test_the_same_failure_not_marked_exits_1(self):
        self.assertEqual(self.costar(expected="value"), (1, "fail"))
        self.assertEqual(self.costar(expected="status"), (1, "fail"))

    def test_known_wrong_without_its_reason_is_a_failure(self):
        for reason in (None, ""):
            with self.subTest(reason=reason):
                self.assertEqual(self.costar(reason=reason), (1, "fail"))

    def test_a_known_wrong_row_does_not_hide_another_rows_failure(self):
        selected = [pick(metric="capex", accession=CSGP_K, ticker="CSGP", value="307000000"), pick()]
        known = both("412000000", metric="capex", accession=CSGP_K, ticker="CSGP", expected="known_wrong",
                     reason=self.REASON)
        code, results = self.compare(known + both("457000000"), selected)
        self.assertEqual(results, {(CSGP_K, "capex"): "known_wrong", (MCD_K, "operating_income"): "fail"})
        self.assertEqual(code, 1)
        code, results = self.compare(known + both(), selected)
        self.assertEqual(results, {(CSGP_K, "capex"): "known_wrong", (MCD_K, "operating_income"): "pass"})
        self.assertEqual(code, 0)


# --------------------------------------------------------------------------------------------
# Neither side sees the other
# --------------------------------------------------------------------------------------------

class BlindTests(CompareCase):
    def test_select_takes_no_readings(self):
        readings = self.write("readings.json", both())
        code, _ = self.run_tool("select", "--store", self.store_path, "--sample",
                                self.write("sample.json", SAMPLE[:1]), "--out", self.work / "out",
                                "--readings", readings)
        self.assertNotEqual(code, 0)
        self.assertFalse((self.work / "out" / "selected.json").exists())

    def test_selected_is_the_same_whatever_readings_lie_beside_it(self):
        plain = self.select(SAMPLE, out="plain")
        beside = self.work / "beside"
        beside.mkdir()
        wrong = [reading(role, "1", metric=row["metric"], accession=row["accession"])
                 for row in SAMPLE for role in ("independent", "adversarial")]
        for name in ("readings.json", "checked_values.json"):
            (beside / name).write_text(json.dumps(wrong), encoding="utf-8")
            (self.work / name).write_text(json.dumps(wrong), encoding="utf-8")
        self.assertEqual(self.select(SAMPLE, out="beside"), plain)
        for name in ("readings.json", "checked_values.json"):
            self.assertEqual(json.loads((beside / name).read_text(encoding="utf-8")), wrong)

    def test_compare_takes_no_store(self):
        code, _ = self.run_tool("compare", "--readings", self.write("readings.json", both()),
                                "--selected", self.write("selected.json", [pick()]),
                                "--store", self.store_path)
        self.assertNotEqual(code, 0)

    def test_compare_opens_no_store_and_runs_no_rule(self):
        refuse = AssertionError("compare must read its two files only")
        with mock.patch.object(sqlite3, "connect", side_effect=refuse), \
                mock.patch.object(store, "open_store", side_effect=refuse), \
                mock.patch.object(facts, "get_facts", side_effect=refuse), \
                mock.patch.object(facts, "load_metrics", side_effect=refuse):
            self.assertEqual(self.result(both()), (0, "pass"))
            self.assertEqual(self.result(both("457000000")), (1, "fail"))
            self.assertEqual(self.result(both(None, expected="status"), pick(cause=SEGMENT_PROFIT)), (0, "pass"))

    def test_compare_judges_by_the_selected_file_not_by_what_the_store_would_say(self):
        # The store's operating income for this filing is 12,393 million. The selected file
        # says otherwise, and the selected file is what is compared.
        self.assertEqual(self.result(both("111"), pick(value="111")), (0, "pass"))
        self.assertEqual(self.result(both("12393000000"), pick(value="111")), (1, "fail"))

    def test_compare_changes_neither_file(self):
        readings = self.write("readings.json", both())
        selected = self.write("selected.json", [pick()])
        before = (readings.read_bytes(), selected.read_bytes())
        code, _ = self.run_tool("compare", "--readings", readings, "--selected", selected)
        self.assertEqual(code, 0)
        self.assertEqual((readings.read_bytes(), selected.read_bytes()), before)
        self.assertEqual(sorted(path.name for path in self.work.iterdir()), ["readings.json", "selected.json"])


class EndToEndTests(CompareCase):
    def run_compare(self, readings):
        code, output = self.run_tool("compare", "--readings", self.write("readings.json", readings),
                                     "--selected", self.work / "out" / "selected.json")
        rows = [json.loads(line) for line in output.splitlines() if line.strip()]
        return code, {(row["accession"], row["metric"]): row for row in rows}

    def test_what_select_writes_is_what_compare_reads(self):
        selected = self.select(SAMPLE[:3])
        readings = (both("12393000000")
                    + both("2199000000", metric="depreciation_amortization")
                    + both(None, accession=JPM_K, ticker="JPM", expected="status"))
        code, rows = self.run_compare(readings)
        self.assertEqual(code, 0)
        self.assertEqual({key: row["result"] for key, row in rows.items()},
                         {(MCD_K, "operating_income"): "pass", (MCD_K, "depreciation_amortization"): "pass",
                          (JPM_K, "operating_income"): "pass"})
        self.assertEqual(len(selected), 3)

    def test_the_mcdonalds_trap_fails_when_a_reader_takes_the_income_statement_line(self):
        self.select(SAMPLE[1:2])
        # B6: an agent reading the income statement writes 457; the rule picks 2,199.
        readings = both("2199000000", adversarial_value="457000000", metric="depreciation_amortization")
        code, rows = self.run_compare(readings)
        self.assertEqual(code, 1)
        self.assertEqual({row["result"] for row in rows.values()}, {"fail"})

    def test_honeywell_both_readers_find_no_operating_income_and_the_refusal_is_a_pass(self):
        """design-v1-s4b.md A5: the correct answer is no value, with the label named."""
        self.select([{"accession": HON_K, "metric": "operating_income"}])
        readings = both(None, accession=HON_K, ticker="HON", expected="status")
        code, rows = self.run_compare(readings)
        line = rows[(HON_K, "operating_income")]
        self.assertEqual((code, line["result"], line["status"]), (0, "pass", SEGMENT_PROFIT))
        # A reader who took the segment total for operating income fails the row.
        readings[0]["value"] = "8127000000"
        code, rows = self.run_compare(readings)
        self.assertEqual((code, rows[(HON_K, "operating_income")]["result"]), (1, "fail"))


# --------------------------------------------------------------------------------------------
# MK7: labels
# --------------------------------------------------------------------------------------------

class LabelsTests(MetricCheckCase):
    """MK7: `labels --store FILE --known FILE`: per metric over every company and annual
    period, the counts served and refused by cause, every refused label with its companies, and
    every accepted label that is not in the known list; exit 1 when there is one.
    `--write-known` writes the list. The shape of what is printed and of the known file is the
    builder's: these tests read only exit codes, whether a label is named, and the file the
    tool itself wrote."""

    def labels(self, which, known, *more):
        code, output = self.run_tool("labels", "--store", STORES[which], "--known", known, *more)
        self.assertIs(type(code), int)
        return code, re.sub(r"\s+", " ", output).lower()

    def test_write_known_writes_the_file_and_a_second_run_finds_nothing_new(self):
        known = self.work / "known.json"
        code, _ = self.labels("store", known, "--write-known")
        self.assertEqual(code, 0)
        self.assertGreater(known.stat().st_size, 0)
        written = known.read_bytes()
        code, output = self.labels("store", known)
        self.assertEqual(code, 0)
        self.assertEqual(known.read_bytes(), written)          # without --write-known it is only read
        self.assertNotIn("income from operations", output)

    def test_an_accepted_label_that_is_not_known_is_named_and_exits_1(self):
        known = self.work / "known.json"
        self.assertEqual(self.labels("store", known, "--write-known")[0], 0)
        # The larger store holds one more company, whose operating income is printed as
        # "Income from operations": accepted by the rule, and not in the list.
        code, output = self.labels("larger", known)
        self.assertEqual(code, 1)
        self.assertIn("income from operations", output)
        # Once written into the list it is known.
        self.assertEqual(self.labels("larger", known, "--write-known")[0], 0)
        self.assertEqual(self.labels("larger", known)[0], 0)
        # And a list is not a ceiling: the smaller store is fine against the larger list.
        self.assertEqual(self.labels("store", known)[0], 0)

    def test_with_no_known_list_every_accepted_label_is_new(self):
        code, output = self.labels("store", self.work / "absent.json")
        self.assertEqual(code, 1)
        for label in ("operating income", "total depreciation and amortization", "net sales",
                      CAMPUS.lower(), "depreciation, amortization, and other"):
            with self.subTest(label=label):
                self.assertIn(label, output)
        self.assertFalse((self.work / "absent.json").exists())

    def test_every_refused_label_is_named_with_its_cause_and_company(self):
        known = self.work / "known.json"
        code, output = self.labels("store", known, "--write-known")
        self.assertEqual(code, 0)
        for text in ("total segment profit", "label mismatch", "hon", "total operating profit",
                     "not in statement", "no printed label", "ebay"):
            with self.subTest(text=text):
                self.assertIn(text, output)
        # A refused label is not an accepted one: it is not what makes the run exit 1.
        code, output = self.labels("store", known)
        self.assertEqual(code, 0)
        self.assertIn("total segment profit", output)

    def test_labels_only_reads_the_store(self):
        folder = self.work / "fresh"
        folder.mkdir()
        fresh = folder / "store.sqlite"
        fresh.write_bytes(STORES["store_bytes"])
        code, _ = self.run_tool("labels", "--store", fresh, "--known", self.work / "known.json", "--write-known")
        self.assertEqual(code, 0)
        self.assertEqual(fresh.read_bytes(), STORES["store_bytes"])
        self.assertEqual([path.name for path in folder.iterdir()], ["store.sqlite"])


class CommandLineTests(MetricCheckCase):
    def test_main_needs_a_command_and_each_command_needs_its_files(self):
        for argv in ([], ["select"], ["compare"], ["labels"], ["select", "--store", "x"],
                     ["select", "--store", "x", "--sample", "y"], ["compare", "--readings", "x"],
                     ["compare", "--selected", "x"], ["labels", "--known", "x"], ["verify"]):
            with self.subTest(argv=argv):
                code, _ = self.run_tool(*argv)
                self.assertNotEqual(code, 0)
                self.assertIsNotNone(code)


if __name__ == "__main__":
    unittest.main()
