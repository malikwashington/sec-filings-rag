"""A computed figure in the record: `filingqa/record.py`, atom RD7 of plan-s4.md, its `render_calc`
half (the `unavailable` half is in test_record_s4b.py).

design-v1-s4.md C2 and the RD7 row. A reply cites a computed figure as `{"ref": "C-..."}`.
`build_record` resolves that reference to `rendered` of kind `calc`, with exactly
`kind`, `value`, `unit`, `display`, `company`, `metric`, `rule`, `places`, `period_start`,
`period_end`, `accession`, `filed`, `sec_url` and `inputs`. `display` is the value with thousands
separators for USD and a percentage to one decimal place for a ratio, made in decimal. Each input
is `{"role", "metric", "rendered"}`, `rendered` being `render_fact` over the stored fact, or null
when the fact is not in the store or its stored value differs. `F-` and `S-` references are
rendered as before.

design-v1-s4b.md C7 and ruling G9 (b): each input's `rendered` is a fact `rendered`, so it carries
the input's printed `label` (atom RD9, which comes after RD7). The label rules come from
`facts.load_metrics`, read at call time; the tests replace it with the definitions of C2 for the five
input metrics, so the tests do not move as the shipped metrics file grows.

The served items are written here in the shape of design-v1-s4.md C2 (15 keys, ruling H12) with
their handle computed as C2 says, so these tests do not need `calc.calculate`. Their values are
those `calc.recompute` gives, so the claims survive atom CK6 of `check`.

Readings where the design is not explicit, each tested:
- A ratio's percentage is written as design-v1-s4.md F1 writes it: `54.3%`, `125.9%`, no space.
- `company` is the source filing's ticker, which is also the item's `ticker`.
- An address that is not `https://www.sec.gov/` is never emitted (design-v1-s1.md, section 9),
  for a computed figure as for a fact.
- The value and display come from the served item: `render_calc` does not recompute.
- Inputs stay in the served item's order.

Tests that pass today are marked DELIBERATE PIN.
"""
import copy
import hashlib
import inspect
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import facts, receipt, record, search, store  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (ACC1, ACC2, CUSTOM, ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus,  # noqa: E402
                              make_filing)

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
ADMITTED = NOW - timedelta(milliseconds=400)
QUESTION_ID = "q-record-s4"
SCOPE = Scope(("NVDA",), ("10-K",))
FILED = "2026-02-25"
SEC_URL = f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm"
CURRENT = ("2025-01-27", "2026-01-25")
PRIOR = ("2024-01-29", "2025-01-26")

REV = "us-gaap:Revenues"
OI = "us-gaap:OperatingIncomeLoss"
DA = "us-gaap:DepreciationDepletionAndAmortization"
OCF = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
CAPEX = "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"

CALC_KEYS = {"kind", "value", "unit", "display", "company", "metric", "rule", "places", "period_start",
             "period_end", "accession", "filed", "sec_url", "inputs"}
INPUT_KEYS = {"role", "metric", "rendered"}
FACT_KEYS = {"kind", "value", "unit", "scale", "display", "display_source", "company", "metric",
             "period_start", "period_end", "accession", "filed", "sec_url", "location", "label"}
ITEM_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit", "value",
             "rule", "version", "places", "accession", "filed", "inputs"}
ROOT_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost", "scope_requested", "scope_note", "key_figures", "not_searched",
}

INCOME_TITLE = "NVIDIA Corporation Consolidated Statements of Income"
CASH_TITLE = "NVIDIA Corporation Consolidated Statements of Cash Flows"
QUOTE = "Computed figures are discussed in the exhibit."

# design-v1-s4b.md C2, the label rules of the five input metrics, with design-v1-s4.md A2's
# candidates (first one each, enough here), and C2's calculated definitions.
METRICS = {
    "revenue": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [REV],
                "statements": ["income"], "label": {
                    "accept": ["\\b(revenues?|sales)\\b"],
                    "reject": ["\\bcosts?\\b", "\\bsegments?\\b", "\\b(deferred|unearned|intersegment)\\b",
                               "\\bfrom related part", "\\bpre tax\\b", "\\b(percent|growth|change)\\b",
                               "\\bby (product|geograph|timing|segment)", "\\bcontracts? with customers\\b"]}},
    "operating_income": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI],
                         "statements": ["income"], "statement_required": True, "label": {
                             "accept": ["\\b(operating (income|profit|earnings|loss)|(income|earnings|profit|loss)"
                                        "( loss| income| earnings)? from operations)\\b"],
                             "reject": ["\\bsegments?\\b",
                                        "\\b(before|excluding|adjusted|margin|other operating income|non gaap)\\b"]}},
    "depreciation_amortization": {
        "kind": "duration", "unit": "USD", "rule": "largest", "positive": True, "annual_only": True,
        "candidates": [DA], "statements": ["cash_flow", "income"], "label_strict": True, "label": {
            "accept": ["depreciation.*amortization", "amortization.*depreciation", "\\bdd&a\\b",
                       "depreciation( and)? depletion"],
            "reject": ["\\b(excluding|accumulated|impairments?|write offs?)\\b", "\\bsegments?\\b",
                       "amortization of (property|premises)(?!.*(intangib|other|content))"]}},
    "operating_cash_flow": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True,
                            "candidates": [OCF], "statements": ["cash_flow"], "label": {
                                "accept": ["\\b(operating activities|operations)\\b"],
                                "reject": ["\\b(before|adjustments?|changes in|discontinued)\\b", "\\bincome\\b"]}},
    "capex": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True, "candidates": [CAPEX],
              "statements": ["cash_flow"], "label": {
                  "accept": ["\\b(purchases?|additions?|acquisitions?|expenditures?|payments?|investments?|paid"
                             "|spending|outflow)\\b.*\\b(property|plant|equipment|premises|fixed assets|buildings"
                             "|capital|long lived)\\b", "\\bcapital (expenditures?|spending|additions)\\b"],
                  "reject": ["\\bproceeds\\b", "\\bexcluding equipment\\b", "\\bsegments?\\b"]}},
    "ebitda": {"kind": "calculated", "unit": "USD", "rule": "sum",
               "plus": ["operating_income", "depreciation_amortization"]},
    "free_cash_flow": {"kind": "calculated", "unit": "USD", "rule": "sum",
                       "plus": ["operating_cash_flow"], "minus": ["capex"]},
    "ebitda_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                      "plus": ["operating_income", "depreciation_amortization"], "over": ["revenue"], "places": 4},
    "operating_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                         "plus": ["operating_income"], "over": ["revenue"], "places": 4},
    "revenue_growth": {"kind": "calculated", "unit": "ratio", "rule": "growth", "of": "revenue", "places": 4},
}
LABEL_KEYS = ("label", "statements", "statement_required", "label_strict")

# Where each figure stands on the page below: (tag, period) -> (stored value, cell text, label,
# location). Block 1 is the income statement, block 3 the cash flow statement.
PRINTED = {
    (REV, CURRENT): ("215938000000", "215,938", "Revenue", {"block": 1, "row": 1, "position": 2}),
    (REV, PRIOR): ("130497000000", "130,497", "Revenue", {"block": 1, "row": 1, "position": 1}),
    (OI, CURRENT): ("130387000000", "130,387", "Operating income", {"block": 1, "row": 2, "position": 2}),
    (DA, CURRENT): ("2199000000", "2,199", "Depreciation and amortization", {"block": 1, "row": 3, "position": 2}),
    (OCF, CURRENT): ("102718000000", "102,718", "Net cash provided by operating activities",
                     {"block": 3, "row": 1, "position": 1}),
    (CAPEX, CURRENT): ("6042000000", "6,042", "Purchases of property and equipment",
                       {"block": 3, "row": 2, "position": 1}),
}
TAG_OF = {"revenue": REV, "operating_income": OI, "depreciation_amortization": DA,
          "operating_cash_flow": OCF, "capex": CAPEX}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def calc_handle(item):
    """C2: C- and the first 16 hexadecimal digits of the SHA-256 of the canonical JSON of the
    item without handle, kind and filed."""
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canonical(body)).hexdigest()[:16]


def fig(text, tag, context="current", scale=6):
    return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="usd" '
            f'scale="{scale}">{text}</ix:nonFraction>')


def table(*rows):
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows) + "</table>"


def page_parts(oi_text="130,387", *, oi_scale=6, oi_label="Operating income", prior_oi=""):
    """An NVIDIA annual report: the income statement, then the cash flow statement."""
    return [
        INCOME_TITLE,
        table(["", "2025", "2026"],
              ["Revenue", fig("130,497", REV, "prior"), fig("215,938", REV)],
              [oi_label, prior_oi, fig(oi_text, OI, scale=oi_scale)],
              ["Depreciation and amortization", "", fig("2,199", DA)]),
        CASH_TITLE,
        table(["", "2026"],
              ["Net cash provided by operating activities", fig("102,718", OCF)],
              ["Purchases of property and equipment", fig("6,042", CAPEX)]),
        QUOTE,
    ]


def nvidia(parts, sec_url=None, *, accession=ACC1, filed=FILED):
    body = "".join(part if part.startswith("<table>") else f"<p>{part}</p>" for part in parts)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="{ISO4217}"
 xmlns:currency="{ISO4217}" xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}<xbrli:context id="current"><xbrli:period>
<xbrli:startDate>{CURRENT[0]}</xbrli:startDate><xbrli:endDate>{CURRENT[1]}</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="prior"><xbrli:period>
<xbrli:startDate>{PRIOR[0]}</xbrli:startDate><xbrli:endDate>{PRIOR[1]}</xbrli:endDate>
</xbrli:period></xbrli:context></ix:header>
{body}
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, sec_url=sec_url, filed=filed)


def ledger_entry(items, *, sequence=1, call_id=None, tool="get_facts", arguments=None, disposition="served"):
    call_id = call_id or f"call-{sequence}"
    payload = canonical({"v": 1, "call_id": call_id, "tool": tool, "items": items, "left_out": None}).decode()
    return {
        "question_id": QUESTION_ID, "call_id": call_id, "sequence": sequence, "tool": tool,
        "arguments": arguments or {"tickers": ["NVDA"], "metric": items[0].get("metric") if items else "ebitda",
                                   "span": "year", "period_end": CURRENT[1]},
        "disposition": disposition,
        "payload_sha256": hashlib.sha256(canonical(json.loads(payload))).hexdigest(),
        "payload": payload,
        "handles": [item["handle"] for item in items if "handle" in item],
        "store_sha256": "store-fingerprint",
        "admitted": ADMITTED.isoformat().replace("+00:00", "Z"),
        "recorded": NOW.isoformat().replace("+00:00", "Z"),
    }


def provider_response(reply, entries):
    calls = [{
        "type": "mcp_call", "id": f"provider-call-{entry['sequence']}", "server_label": "filingqa",
        "status": "completed", "name": entry["tool"], "arguments": json.dumps(entry["arguments"]),
        "output": entry["payload"], "error": None,
    } for entry in entries]
    return {"output": calls + [{"type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(reply)}]}]}


def provider_request():
    return {"model": "stand-in", "instructions_version": "s4-1",
            "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
            "submission_id": "submission-s4", "key_sha256": "0" * 64}


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


def reply_of(*claims):
    return {"sections": [{"kind": "figures", "blocks": list(claims)}], "not_found": []}


class ComputedCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(facts, "load_metrics", lambda path: copy.deepcopy(METRICS))
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, parts=None, *, sec_url=None, passages=False, later_filing=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        filings = [nvidia(parts or page_parts(), sec_url)]
        if later_filing is not None:
            filings.append(later_filing)
        corpus = make_corpus(Path(folder.name), filings)
        path = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, corpus.accessions)
        if passages:
            with closing(sqlite3.connect(path)) as writable, writable:
                search.build_passages(writable)
        db = store.open_store(path)
        self.addCleanup(db.close)
        return db

    def stored(self, db, tag, period):
        """The id and stored value of the fact of `tag` for `period`, with no members."""
        rows = db.execute("SELECT fact_id, value FROM fact WHERE accession = ? AND name = ? AND period_start = ?"
                          " AND period_end = ? AND members = '[]'", (ACC1, tag, *period)).fetchall()
        self.assertEqual(len(rows), 1, (tag, period, rows))
        return rows[0]

    def used(self, db, role, metric, period=CURRENT, value=None, handle=None):
        """One input of a served item: the stored fact's handle and value unless given."""
        fact_id, stored_value = self.stored(db, TAG_OF[metric], period)
        return {"role": role, "metric": metric, "handle": handle or fact_id,
                "value": stored_value if value is None else value}

    def served(self, metric, value, inputs, *, period=CURRENT):
        """A calculation item as get_facts serves it (design-v1-s4.md C2, ruling H12)."""
        definition = METRICS[metric]
        item = {"kind": "evidence", "ticker": "NVDA", "metric": metric, "span": "year",
                "period_start": period[0], "period_end": period[1], "unit": definition["unit"],
                "value": value, "rule": definition["rule"], "version": 1, "places": definition.get("places"),
                "accession": ACC1, "filed": FILED, "inputs": inputs}
        item["handle"] = calc_handle(item)
        self.assertEqual(set(item), ITEM_KEYS)
        return item

    def ebitda(self, db):
        return self.served("ebitda", "132586000000", [self.used(db, "plus", "operating_income"),
                                                      self.used(db, "plus", "depreciation_amortization")])

    def build(self, db, reply, entries, *, response=None, status="ok", failure=None):
        if response is None:
            response = provider_response(reply, entries)
        evidence = receipt.served_evidence(response, entries)
        checked = check(reply, evidence) if status != "failed" else None
        return record.build_record("What was NVIDIA's EBITDA?", QUESTION_ID, SCOPE, provider_request(), response,
                                   status, failure, entries, evidence, checked, db, NOW)

    def cited(self, db, item):
        """The record of a reply citing `item` alone, and the cited part."""
        reply = reply_of(claim({"text": "Computed by us: "}, {"ref": item["handle"]}))
        built = self.build(db, reply, [ledger_entry([item])])
        self.assertEqual(built["rejected"], [], built["rejected"])
        return built, built["sections"][0]["blocks"][0]["parts"][1]

    def fact_rendered(self, metric, tag, period=CURRENT, *, sec_url=SEC_URL):
        """The fact `rendered` of a figure of the page, without `label` (RD9 adds it)."""
        value, text, _, location = PRINTED[(tag, period)]
        return {"kind": "fact", "value": value, "unit": "USD", "scale": "millions", "display": text,
                "display_source": "cell", "company": "NVDA", "metric": metric, "period_start": period[0],
                "period_end": period[1], "accession": ACC1, "filed": FILED, "sec_url": sec_url,
                "location": location}

    def render_stored(self, db, entry, period):
        """`render_fact` over the stored fact that an input names."""
        _, value = self.stored(db, TAG_OF[entry["metric"]], period)
        return record.render_fact(db, {
            "kind": "evidence", "handle": entry["handle"], "ticker": "NVDA", "metric": entry["metric"],
            "span": "year", "period_start": period[0], "period_end": period[1], "unit": "USD", "value": value,
            "tag": TAG_OF[entry["metric"]], "rule": METRICS[entry["metric"]]["rule"], "accession": ACC1,
            "filed": FILED, "restated_in": []})

    def assert_inputs(self, db, rendered, wanted):
        """`wanted` is a list of (role, metric, tag, period). Each input is role, metric and the
        stored fact's `rendered`, exactly as `render_fact` gives it, in the item's order."""
        self.assertEqual(len(rendered["inputs"]), len(wanted))
        for entry, (role, metric, tag, period) in zip(rendered["inputs"], wanted):
            self.assertEqual(set(entry), INPUT_KEYS)
            self.assertEqual((entry["role"], entry["metric"]), (role, metric))
            fact = entry["rendered"]
            self.assertIsNotNone(fact, (role, metric))
            self.assertEqual({key: value for key, value in fact.items() if key != "label"},
                             self.fact_rendered(metric, tag, period))
            handle = self.stored(db, tag, period)[0]
            self.assertEqual(fact, self.render_stored(db, {"metric": metric, "handle": handle}, period))

    def without_inputs(self, rendered):
        self.assertEqual(set(rendered), CALC_KEYS)
        return {key: value for key, value in rendered.items() if key != "inputs"}


# --------------------------------------------------------------------------------------------

class InterfaceTests(unittest.TestCase):
    def test_render_calc_takes_the_store_and_the_served_item(self):
        self.assertTrue(hasattr(record, "render_calc"), "record.render_calc does not exist")
        self.assertEqual(list(inspect.signature(record.render_calc).parameters), ["db", "item"])


class ComputedEntryTests(ComputedCase):
    """Every key and value of the computed entry, for each rule of today."""

    def test_ebitda_a_sum(self):
        db = self.load()
        item = self.ebitda(db)
        built, part = self.cited(db, item)
        self.assertEqual(set(part), {"ref", "rendered"})
        self.assertEqual(part["ref"], item["handle"])
        rendered = part["rendered"]
        self.assertEqual(self.without_inputs(rendered), {
            "kind": "calc", "value": "132586000000", "unit": "USD", "display": "132,586,000,000",
            "company": "NVDA", "metric": "ebitda", "rule": "sum", "places": None,
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL})
        self.assert_inputs(db, rendered, [("plus", "operating_income", OI, CURRENT),
                                          ("plus", "depreciation_amortization", DA, CURRENT)])
        self.assertEqual(built["outcome"], "answered")

    def test_free_cash_flow_a_sum_with_a_minus_input(self):
        db = self.load()
        item = self.served("free_cash_flow", "96676000000", [self.used(db, "plus", "operating_cash_flow"),
                                                             self.used(db, "minus", "capex")])
        _, part = self.cited(db, item)
        self.assertEqual(self.without_inputs(part["rendered"]), {
            "kind": "calc", "value": "96676000000", "unit": "USD", "display": "96,676,000,000",
            "company": "NVDA", "metric": "free_cash_flow", "rule": "sum", "places": None,
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL})
        self.assert_inputs(db, part["rendered"], [("plus", "operating_cash_flow", OCF, CURRENT),
                                                  ("minus", "capex", CAPEX, CURRENT)])

    def test_operating_margin_a_ratio(self):
        db = self.load()
        item = self.served("operating_margin", "0.6038", [self.used(db, "plus", "operating_income"),
                                                          self.used(db, "over", "revenue")])
        _, part = self.cited(db, item)
        self.assertEqual(self.without_inputs(part["rendered"]), {
            "kind": "calc", "value": "0.6038", "unit": "ratio", "display": "60.4%",
            "company": "NVDA", "metric": "operating_margin", "rule": "ratio", "places": 4,
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL})
        self.assert_inputs(db, part["rendered"], [("plus", "operating_income", OI, CURRENT),
                                                  ("over", "revenue", REV, CURRENT)])

    def test_ebitda_margin_a_ratio_of_three_inputs(self):
        db = self.load()
        item = self.served("ebitda_margin", "0.6140", [self.used(db, "plus", "operating_income"),
                                                       self.used(db, "plus", "depreciation_amortization"),
                                                       self.used(db, "over", "revenue")])
        _, part = self.cited(db, item)
        self.assertEqual(self.without_inputs(part["rendered"]), {
            "kind": "calc", "value": "0.6140", "unit": "ratio", "display": "61.4%",
            "company": "NVDA", "metric": "ebitda_margin", "rule": "ratio", "places": 4,
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL})
        self.assert_inputs(db, part["rendered"], [("plus", "operating_income", OI, CURRENT),
                                                  ("plus", "depreciation_amortization", DA, CURRENT),
                                                  ("over", "revenue", REV, CURRENT)])

    def test_revenue_growth_current_over_prior(self):
        """The prior year's input is rendered with its own period and cell."""
        db = self.load()
        item = self.served("revenue_growth", "0.6547", [self.used(db, "current", "revenue"),
                                                        self.used(db, "prior", "revenue", PRIOR)])
        _, part = self.cited(db, item)
        self.assertEqual(self.without_inputs(part["rendered"]), {
            "kind": "calc", "value": "0.6547", "unit": "ratio", "display": "65.5%",
            "company": "NVDA", "metric": "revenue_growth", "rule": "growth", "places": 4,
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL})
        self.assert_inputs(db, part["rendered"], [("current", "revenue", REV, CURRENT),
                                                  ("prior", "revenue", REV, PRIOR)])

    def test_the_record_holds_what_render_calc_returns(self):
        db = self.load()
        item = self.ebitda(db)
        _, part = self.cited(db, item)
        self.assertEqual(part["rendered"], record.render_calc(db, item))

    def test_a_later_filing_does_not_replace_the_cited_source_or_its_input(self):
        later = nvidia(["Restated amounts", *page_parts(oi_text="150,000")],
                       accession=ACC2, filed="2026-03-25")
        db = self.load(later_filing=later)
        _, part = self.cited(db, self.ebitda(db))
        rendered = part["rendered"]
        self.assertEqual((rendered["accession"], rendered["filed"], rendered["sec_url"]),
                         (ACC1, FILED, SEC_URL))
        income = rendered["inputs"][0]["rendered"]
        self.assertEqual(income, {**self.fact_rendered("operating_income", OI), "label": "Operating income"})

    def test_the_served_calculation_keeps_its_definition_at_the_time_of_the_call(self):
        db = self.load()
        for metric, rule, places, value, display, inputs in (
            ("operating_margin", "ratio", 2, "0.60", "60.0%",
             [self.used(db, "plus", "operating_income"), self.used(db, "over", "revenue")]),
            ("revenue_growth", "growth", 3, "0.655", "65.5%",
             [self.used(db, "current", "revenue"), self.used(db, "prior", "revenue", PRIOR)]),
        ):
            with self.subTest(metric=metric):
                with mock.patch.dict(METRICS, {metric: dict(METRICS[metric], places=places)}):
                    item = self.served(metric, value, inputs)
                    entry = ledger_entry([item])
                # After the receipt is recorded the live definition changes to a USD sum.
                with mock.patch.dict(METRICS, {metric: METRICS["ebitda"]}):
                    built = self.build(db, reply_of(claim({"ref": item["handle"]})), [entry])
                self.assertEqual(built["rejected"], [])
                rendered = built["sections"][0]["blocks"][0]["parts"][0]["rendered"]
                self.assertEqual((rendered["rule"], rendered["places"], rendered["unit"],
                                  rendered["value"], rendered["display"]), (rule, places, "ratio", value, display))

    def test_no_address_but_sec_gov_reaches_a_computed_entry(self):
        """design-v1-s1.md: an address that does not begin https://www.sec.gov/ is never
        emitted; the computed entry's and its inputs' `sec_url` are null."""
        for url in ("https://example.com/Archives/edgar/data/1045810/filing.htm",
                    "http://www.sec.gov/Archives/edgar/data/1045810/filing.htm",
                    "https://www.sec.gov.example.com/filing.htm"):
            with self.subTest(url=url):
                db = self.load(sec_url=url)
                _, part = self.cited(db, self.ebitda(db))
                rendered = part["rendered"]
                self.assertIsNone(rendered["sec_url"])
                self.assertEqual([entry["rendered"]["sec_url"] for entry in rendered["inputs"]], [None, None])
                self.assertNotIn(url, json.dumps(rendered))


class DisplayTests(ComputedCase):
    """`display`: thousands separators for USD, a percentage to one decimal place for a ratio,
    made in decimal. The examples of design-v1-s4.md F1 are written `54.3%`, `125.9%`."""

    def display(self, db, unit, value):
        if unit == "USD":
            item = self.served("free_cash_flow", value, [self.used(db, "plus", "operating_cash_flow", value=value),
                                                         self.used(db, "minus", "capex", value="0")])
        else:
            # All these ratios have four places. Use whole-dollar operands that give the
            # served ratio exactly so CK6 checks the same evidence as in a real reply.
            numerator = str(int(value.replace(".", "")))
            item = self.served("operating_margin", value, [self.used(db, "plus", "operating_income", value=numerator),
                                                           self.used(db, "over", "revenue", value="10000")])
        _, part = self.cited(db, item)
        rendered = part["rendered"]
        self.assertEqual(rendered["value"], value)
        return rendered["display"]

    def test_usd_is_written_with_thousands_separators(self):
        db = self.load()
        for value, display in (("0", "0"), ("999", "999"), ("1000", "1,000"), ("14592000000", "14,592,000,000"),
                               ("96676000000", "96,676,000,000"), ("-6042000000", "-6,042,000,000"),
                               ("-123456", "-123,456"), ("-1234.56", "-1,234.56")):
            with self.subTest(value=value):
                self.assertEqual(self.display(db, "USD", value), display)

    def test_usd_is_written_exactly_however_long(self):
        """Made in decimal: a binary float would lose these digits."""
        db = self.load()
        self.assertEqual(self.display(db, "USD", "12345678901234567891"), "12,345,678,901,234,567,891")
        self.assertEqual(self.display(db, "USD", "9007199254740993"), "9,007,199,254,740,993")

    def test_a_ratio_is_a_percentage_to_one_decimal_place(self):
        db = self.load()
        for value, display in (("0.5428", "54.3%"), ("0.6038", "60.4%"), ("0.6547", "65.5%"),
                               ("1.2590", "125.9%"), ("1.1420", "114.2%"), ("0.1234", "12.3%"),
                               ("0.0000", "0.0%"), ("0.0100", "1.0%"), ("0.3380", "33.8%"),
                               ("-0.0523", "-5.2%"), ("9007199254740993.1234", "900719925474099312.3%")):
            with self.subTest(value=value):
                self.assertEqual(self.display(db, "ratio", value), display)

    def test_a_percentage_display_tie_rounds_half_even(self):
        """Design question: use the calculation's decimal tie rule for the one-decimal display."""
        db = self.load()
        self.assertEqual(self.display(db, "ratio", "0.0015"), "0.2%")
        self.assertEqual(self.display(db, "ratio", "0.0025"), "0.2%")


class InputTests(ComputedCase):
    def test_inputs_keep_the_served_items_order(self):
        db = self.load()
        item = self.served("ebitda", "132586000000", [self.used(db, "plus", "depreciation_amortization"),
                                                      self.used(db, "plus", "operating_income")])
        _, part = self.cited(db, item)
        self.assert_inputs(db, part["rendered"], [("plus", "depreciation_amortization", DA, CURRENT),
                                                  ("plus", "operating_income", OI, CURRENT)])

    def test_an_input_whose_fact_is_not_in_the_store_is_rendered_null(self):
        db = self.load()
        missing = self.used(db, "plus", "operating_income", handle="F-00000000000000ff")
        item = self.served("ebitda", "132586000000", [missing, self.used(db, "plus", "depreciation_amortization")])
        _, part = self.cited(db, item)
        rendered = part["rendered"]
        self.assertEqual(rendered["inputs"][0], {"role": "plus", "metric": "operating_income", "rendered": None})
        self.assertEqual(rendered["inputs"][1]["rendered"]["value"], "2199000000")
        self.assertEqual((rendered["value"], rendered["display"]), ("132586000000", "132,586,000,000"))

    def test_an_input_whose_stored_value_differs_is_rendered_null(self):
        """The input names the stored fact but serves another value; the other inputs and the
        computed entry itself are rendered as usual."""
        db = self.load()
        differing = self.used(db, "plus", "operating_income", value="130387000001")
        item = self.served("ebitda", "132586000001", [differing, self.used(db, "plus", "depreciation_amortization")])
        _, part = self.cited(db, item)
        rendered = part["rendered"]
        self.assertEqual(rendered["inputs"][0], {"role": "plus", "metric": "operating_income", "rendered": None})
        self.assertEqual(rendered["inputs"][1]["rendered"]["display"], "2,199")
        self.assertEqual((rendered["value"], rendered["display"]), ("132586000001", "132,586,000,001"))

    def test_every_input_may_be_null_and_the_entry_still_stands(self):
        db = self.load()
        item = self.served("operating_margin", "0.5000", [
            {"role": "plus", "metric": "operating_income", "handle": "F-00000000000000aa", "value": "1"},
            {"role": "over", "metric": "revenue", "handle": "F-00000000000000bb", "value": "2"}])
        _, part = self.cited(db, item)
        rendered = part["rendered"]
        self.assertEqual(rendered["inputs"], [{"role": "plus", "metric": "operating_income", "rendered": None},
                                              {"role": "over", "metric": "revenue", "rendered": None}])
        self.assertEqual((rendered["display"], rendered["sec_url"]), ("50.0%", SEC_URL))

    def test_later_inputs_are_value_checked_for_minus_over_and_prior(self):
        db = self.load()
        for metric, total, first_role, first_metric, role, input_metric, period, served_value in (
            ("free_cash_flow", "96675999999", "plus", "operating_cash_flow", "minus", "capex", CURRENT, "6042000001"),
            ("operating_margin", "0.5000", "plus", "operating_income", "over", "revenue", CURRENT, "260774000000"),
            ("revenue_growth", "1.0000", "current", "revenue", "prior", "revenue", PRIOR, "107969000000"),
        ):
            with self.subTest(role=role):
                item = self.served(metric, total, [self.used(db, first_role, first_metric),
                                                   self.used(db, role, input_metric, period, value=served_value)])
                _, part = self.cited(db, item)
                first, differing = part["rendered"]["inputs"]
                self.assertEqual(first["rendered"]["value"], PRINTED[TAG_OF[first_metric], CURRENT][0])
                self.assertEqual(differing, {"role": role, "metric": input_metric, "rendered": None})

    def test_input_comparison_distinguishes_adjacent_dollars_above_binary_float_precision(self):
        db = self.load(page_parts(oi_text="9,007,199,254,740,992", oi_scale=0))
        self.assertEqual(self.stored(db, OI, CURRENT)[1], "9007199254740992")
        item = self.served("ebitda", "9007201453740993", [
            self.used(db, "plus", "operating_income", value="9007199254740993"),
            self.used(db, "plus", "depreciation_amortization")])
        _, part = self.cited(db, item)
        self.assertEqual(part["rendered"]["inputs"][0], {"role": "plus", "metric": "operating_income", "rendered": None})

    def test_the_stored_value_decides_not_the_cell_text(self):
        """The page prints operating income as 130,387 millions; the stored fact is that value.
        An input serving the cell's digits unscaled is not the stored value."""
        db = self.load()
        unscaled = self.used(db, "plus", "operating_income", value="130387")
        item = self.served("ebitda", "2199130387", [unscaled, self.used(db, "plus", "depreciation_amortization")])
        _, part = self.cited(db, item)
        self.assertIsNone(part["rendered"]["inputs"][0]["rendered"])


class InputLabelTests(ComputedCase):
    """design-v1-s4b.md C7 and ruling G9: each input is a fact `rendered`, with its printed
    label. These need RD9 as well as RD7."""

    def test_each_input_carries_its_printed_label(self):
        db = self.load()
        cases = [
            (self.served("ebitda_margin", "0.6140", [self.used(db, "plus", "operating_income"),
                                                     self.used(db, "plus", "depreciation_amortization"),
                                                     self.used(db, "over", "revenue")]),
             ["Operating income", "Depreciation and amortization", "Revenue"]),
            (self.served("free_cash_flow", "96676000000", [self.used(db, "plus", "operating_cash_flow"),
                                                           self.used(db, "minus", "capex")]),
             ["Net cash provided by operating activities", "Purchases of property and equipment"]),
            (self.served("revenue_growth", "0.6547", [self.used(db, "current", "revenue"),
                                                      self.used(db, "prior", "revenue", PRIOR)]),
             ["Revenue", "Revenue"]),
        ]
        for item, labels in cases:
            with self.subTest(metric=item["metric"]):
                _, part = self.cited(db, item)
                inputs = part["rendered"]["inputs"]
                for entry in inputs:
                    self.assertEqual(set(entry["rendered"]), FACT_KEYS)
                self.assertEqual([entry["rendered"]["label"] for entry in inputs], labels)

    def test_an_input_is_rendered_exactly_as_a_cited_fact(self):
        """All fifteen keys of operating income, the input of EBITDA."""
        db = self.load()
        _, part = self.cited(db, self.ebitda(db))
        self.assertEqual(part["rendered"]["inputs"][0]["rendered"], {
            "kind": "fact", "value": "130387000000", "unit": "USD", "scale": "millions", "display": "130,387",
            "display_source": "cell", "company": "NVDA", "metric": "operating_income",
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL, "location": {"block": 1, "row": 2, "position": 2},
            "label": "Operating income"})

    def test_an_input_metric_with_no_label_rule_has_a_null_label(self):
        db = self.load()
        item = self.ebitda(db)
        plain = {name: {key: value for key, value in definition.items() if key not in LABEL_KEYS}
                 for name, definition in METRICS.items()}
        with mock.patch.object(facts, "load_metrics", lambda path: copy.deepcopy(plain)):
            _, part = self.cited(db, item)
        for entry in part["rendered"]["inputs"]:
            self.assertEqual(set(entry["rendered"]), FACT_KEYS)
            self.assertIsNone(entry["rendered"]["label"])

    def test_operating_income_uses_its_accepted_statement_occurrence(self):
        note = table(["Line", "Amount"], ["Operating profit", fig("130,387,000", OI, scale=3)])
        db = self.load(["Discussion of results", note, *page_parts()])
        _, part = self.cited(db, self.ebitda(db))
        income = part["rendered"]["inputs"][0]["rendered"]
        self.assertEqual((income["label"], income["display"], income["scale"], income["display_source"],
                          income["location"]), ("Operating income", "130,387", "millions", "cell",
                                                {"block": 3, "row": 2, "position": 2}))

    def test_a_historical_input_refused_by_the_label_rule_uses_its_first_occurrence(self):
        note = table(["Line", "Amount"], ["Segment profit", fig("130,387,000", OI, scale=3)])
        db = self.load(["Discussion of results", note, *page_parts(oi_label="Adjusted operating income")])
        rendered = record.render_calc(db, self.ebitda(db))
        income = rendered["inputs"][0]["rendered"]
        self.assertEqual((income["value"], income["label"], income["display"], income["scale"],
                          income["display_source"], income["location"]),
                         ("130387000000", None, "130,387,000", "thousands", "cell", {"block": 1, "row": 1, "position": 1}))


class ServedValueTests(ComputedCase):
    """The figure shown is the served item's, never the model's words and never a sum made
    again from the store."""

    def test_the_value_is_the_served_items_whatever_the_store_now_holds(self):
        """The store prints operating income as 130,000; the served item's input says
        130,387 millions. The entry shows the served value; only that input is null."""
        db = self.load(page_parts(oi_text="130,000"))
        served_oi = self.used(db, "plus", "operating_income", value="130387000000")
        item = self.served("ebitda", "132586000000", [served_oi, self.used(db, "plus", "depreciation_amortization")])
        _, part = self.cited(db, item)
        rendered = part["rendered"]
        self.assertEqual((rendered["value"], rendered["display"]), ("132586000000", "132,586,000,000"))
        self.assertIsNone(rendered["inputs"][0]["rendered"])

    def test_two_calculations_of_one_metric_follow_the_refs_in_reverse_serving_order(self):
        db = self.load(page_parts(prior_oi=fig("43,499", OI, "prior")))
        prior = self.served("operating_margin", "0.3333", [self.used(db, "plus", "operating_income", PRIOR),
                                                           self.used(db, "over", "revenue", PRIOR)], period=PRIOR)
        current = self.served("operating_margin", "0.6038", [self.used(db, "plus", "operating_income"),
                                                             self.used(db, "over", "revenue")])
        entry = ledger_entry([prior, current], arguments={"tickers": ["NVDA"], "metric": "operating_margin",
                                                         "span": "year", "period_end": None})
        reply = reply_of(claim({"ref": current["handle"]}), claim({"ref": prior["handle"]}))
        built = self.build(db, reply, [entry])
        self.assertEqual(built["rejected"], [])
        current_block, prior_block = built["sections"][0]["blocks"]
        for block, item, period in ((current_block, current, CURRENT), (prior_block, prior, PRIOR)):
            with self.subTest(period=period):
                part, = block["parts"]
                rendered = part["rendered"]
                self.assertEqual((part["ref"], rendered["value"], rendered["period_start"], rendered["period_end"]),
                                 (item["handle"], item["value"], *period))
                self.assertEqual([(i["metric"], i["rendered"]["value"], i["rendered"]["period_end"])
                                  for i in rendered["inputs"]],
                                 [(i["metric"], i["value"], period[1]) for i in item["inputs"]])

    def test_the_models_words_stay_words(self):
        """The text around the reference is kept as the model wrote it; the figure is the item's."""
        db = self.load()
        item = self.ebitda(db)
        reply = reply_of(claim({"text": "NVIDIA's EBITDA, computed by us, was "}, {"ref": item["handle"]},
                               {"text": " for the latest fiscal year."}),
                         claim({"text": "EBITDA was 140,000 million "}, {"ref": item["handle"]}))
        built = self.build(db, reply, [ledger_entry([item])])
        parts = built["sections"][0]["blocks"][0]["parts"]
        self.assertEqual(parts[0], {"text": "NVIDIA's EBITDA, computed by us, was "})
        self.assertEqual(parts[2], {"text": " for the latest fiscal year."})
        self.assertEqual(parts[1]["rendered"]["display"], "132,586,000,000")
        self.assertEqual([entry["reason"] for entry in built["rejected"]], ["literal_number"])
        self.assertEqual(len(built["sections"][0]["blocks"]), 1)
        self.assertNotIn("140,000", json.dumps(built["sections"]))

    def test_the_served_item_is_not_changed_by_rendering(self):
        db = self.load()
        item = self.ebitda(db)
        before = copy.deepcopy(item)
        record.render_calc(db, item)
        self.assertEqual(item, before)

    def test_the_same_handle_cited_twice_is_rendered_twice_alike(self):
        db = self.load()
        item = self.ebitda(db)
        reply = reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]}),
                         claim({"text": "Again "}, {"ref": item["handle"]}))
        built = self.build(db, reply, [ledger_entry([item])])
        first, second = (block["parts"][1]["rendered"] for block in built["sections"][0]["blocks"])
        self.assertEqual(first, second)
        self.assertEqual(first["kind"], "calc")


class NotServedTests(ComputedCase):
    """A `C-` handle the question was not served is never resolved: the claim is rejected as
    `unknown_reference` and no computed entry is in the record. DELIBERATE PIN, every test of
    this class: `receipt` and `check` already refuse such a handle today."""

    def assert_not_rendered(self, built, handle):
        self.assertEqual([(entry["reason"], entry["parts"][1]["ref"]) for entry in built["rejected"]],
                         [("unknown_reference", handle)])
        self.assertEqual(built["sections"], [])
        self.assertEqual(built["outcome"], "not_found")
        self.assertNotIn('"calc"', json.dumps(built["sections"]))

    def test_a_handle_no_call_served(self):
        """DELIBERATE PIN."""
        db = self.load()
        item = self.ebitda(db)
        revenue_fact = facts.get_facts(db, ["NVDA"], "revenue", "year", CURRENT[1], ["10-K"])
        entry = ledger_entry(revenue_fact)
        built = self.build(db, reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]})), [entry])
        self.assert_not_rendered(built, item["handle"])

    def test_an_item_returned_under_a_call_the_ledger_does_not_hold(self):
        """DELIBERATE PIN. The provider shows the item in a call of its own; the ledger has
        no such call."""
        db = self.load()
        item = self.ebitda(db)
        reply = reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]}))
        foreign = ledger_entry([item], sequence=4, call_id="call-elsewhere")
        built = self.build(db, reply, [], response=provider_response(reply, [foreign]))
        self.assert_not_rendered(built, item["handle"])

    def test_an_item_served_in_another_payload_than_the_ledgers(self):
        """DELIBERATE PIN. The ledger's call served another figure; the provider's output
        under that call id carries this item."""
        db = self.load()
        item = self.ebitda(db)
        other = self.served("free_cash_flow", "96676000000", [self.used(db, "plus", "operating_cash_flow"),
                                                             self.used(db, "minus", "capex")])
        reply = reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]}))
        held = ledger_entry([other])
        built = self.build(db, reply, [held], response=provider_response(reply, [ledger_entry([item])]))
        self.assertIs(built["ledger"][0]["matched"], False)
        self.assert_not_rendered(built, item["handle"])

    def test_an_item_of_a_call_that_was_not_served(self):
        """DELIBERATE PIN."""
        db = self.load()
        item = self.ebitda(db)
        reply = reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]}))
        for disposition in ("error", "refused"):
            with self.subTest(disposition=disposition):
                built = self.build(db, reply, [ledger_entry([item], disposition=disposition)])
                self.assert_not_rendered(built, item["handle"])


class MixedRecordTests(ComputedCase):
    def test_a_fact_a_computed_figure_and_a_quote_in_one_record(self):
        """Each reference is resolved by its own kind; the fact and the quote exactly as before."""
        db = self.load(passages=True)
        revenue_item, = facts.get_facts(db, ["NVDA"], "revenue", "year", CURRENT[1], ["10-K"])
        margin = self.served("ebitda_margin", "0.6140", [self.used(db, "plus", "operating_income"),
                                                         self.used(db, "plus", "depreciation_amortization"),
                                                         self.used(db, "over", "revenue")])
        text_item = search.search_text(db, "exhibit", ["NVDA"], ["10-K"], k=1)[0]
        self.assertTrue(text_item["handle"].startswith("S-"))
        entries = [
            ledger_entry([revenue_item], sequence=1),
            ledger_entry([margin], sequence=2),
            ledger_entry([text_item], sequence=3, tool="search_text",
                         arguments={"query": "exhibit", "tickers": ["NVDA"], "k": 1}),
        ]
        reply = reply_of(claim({"text": "Revenue was "}, {"ref": revenue_item["handle"]}),
                         claim({"text": "The EBITDA margin, computed by us, was "}, {"ref": margin["handle"]}),
                         claim({"text": "The filing says "}, {"ref": text_item["handle"]}))
        built = self.build(db, reply, entries)
        self.assertEqual((built["outcome"], built["rejected"]), ("answered", []))
        self.assertEqual(set(built), ROOT_KEYS)
        self.assertEqual([entry["matched"] for entry in built["ledger"]], [True, True, True])
        fact_part, calc_part, text_part = (block["parts"][1] for block in built["sections"][0]["blocks"])
        self.assertEqual(fact_part, {"ref": revenue_item["handle"], "rendered": {
            **self.fact_rendered("revenue", REV), "label": "Revenue"}})
        self.assertEqual(text_part, {"ref": text_item["handle"], "rendered": {
            "kind": "text", "company": "NVDA", "quote": "exhibit.", "context": QUOTE, "accession": ACC1, "filed": FILED,
            "sec_url": SEC_URL, "block": 4, "start": QUOTE.index("exhibit"), "end": len(QUOTE),
            "link": SEC_URL}})   # a one-word quote has no fragment (RD22)
        self.assertEqual((calc_part["ref"], calc_part["rendered"]["kind"], calc_part["rendered"]["display"]),
                         (margin["handle"], "calc", "61.4%"))
        # The revenue that is the margin's denominator is the cited revenue figure, rendered alike.
        self.assertEqual(calc_part["rendered"]["inputs"][2]["rendered"], fact_part["rendered"])

    def test_the_rest_of_the_record_is_as_before(self):
        """31 root keys, the usual receipt fields, and the canonical record round-trip."""
        db = self.load()
        item = self.ebitda(db)
        built, part = self.cited(db, item)
        self.assertEqual(set(built), ROOT_KEYS)
        keys = list(built)
        after_scope = keys.index("scope") + 1
        self.assertEqual(keys[after_scope:after_scope + 4],
                         ["scope_requested", "scope_note", "resolution", "workflow"])
        revenue, = facts.get_facts(db, ["NVDA"], "revenue", "year", CURRENT[1], ["10-K"])
        fact_record, _ = self.cited(db, revenue)
        self.assertEqual(set(built["ledger"][0]), set(fact_record["ledger"][0]))
        self.assertEqual(built["ledger"][0]["handles"], [item["handle"]])
        self.assertEqual(set(part), {"ref", "rendered"})
        self.assertEqual(built["sections"][0]["blocks"][0]["parts"][0], {"text": "Computed by us: "})
        self.assertEqual(built["unavailable"], [])
        self.assertEqual((built["rejected"], built["not_found"]), ([], []))
        with tempfile.TemporaryDirectory() as folder:
            path = record.write_record(built, Path(folder))
            self.assertEqual(json.loads(path.read_bytes()), built)


class FailedRecordTests(ComputedCase):
    def test_a_failed_record_renders_no_computed_figure(self):
        """DELIBERATE PIN. A failed record carries no answer, whatever the reply cited."""
        db = self.load()
        item = self.ebitda(db)
        reply = reply_of(claim({"text": "EBITDA "}, {"ref": item["handle"]}))
        entry = ledger_entry([item])
        for failure, response in (("schema_mismatch", provider_response(reply, [entry])), ("provider_error", None)):
            with self.subTest(failure=failure):
                evidence = receipt.served_evidence(response, [entry]) if response else {}
                built = record.build_record("What was NVIDIA's EBITDA?", QUESTION_ID, SCOPE, provider_request(),
                                            response, "failed", failure, [entry], evidence, None, db, NOW)
                self.assertEqual((built["sections"], built["rejected"], built["not_found"], built["outcome"]),
                                 ([], [], [], None))
                self.assertNotIn('"calc"', json.dumps(built))


if __name__ == "__main__":
    unittest.main()
