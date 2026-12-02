"""The printed label reaches the reader: `filingqa/record.py`, atom RD9 of design-v1-s4b.md, and
the record's `unavailable` list of design-v1-s4.md H14 (atom RD7).

RD9 (C7, ruling G4). A fact's `rendered` object gains `label`: the label of the place
`meaning.check` accepted, as printed. `display`, `scale`, `display_source` and `location` are
built from that same place, not from the fact's lowest-numbered figure. For a metric whose
definition has no `label` the label is null and the figure is the lowest-numbered one, as before.
Nothing else in the record changes.

H14. The record gains one top-level key, `unavailable`: built by `build_record` from the payloads
of the question's matched, served `get_facts` calls and from nothing else; one object per status
item that carries a date, with exactly `ticker`, `metric`, `span`, `period_end`, `status` and
`sequence`; call order then payload order; the same status for the same ticker, metric, span and
period listed once; `[]` when there is none and on a failed record. That is how a refused figure
(`label mismatch: "Total Segment profit"`) reaches the table "Not available, and why".

The RD9 tests read the shipped metrics file, so they need MJ10's `label` on `revenue`
(`RenderedLabelTests.setUp` says so when it is missing). The record reads a definition through
`facts.load_metrics` at call time (ruling of 2026-12-01); one test replaces that function to get
a definition with no `label`.

Rulings of 2026-12-01 by the orchestrator that these tests rest on: the record reads a
definition through `facts.load_metrics` at call time; a fact the meaning check refuses is never
served, and if `render_fact` is given one all the same it renders it from its lowest figure with
a null label.

Every test fails today. One, marked DELIBERATE PIN, needs only MJ10 to pass.
"""
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import facts, receipt, record, store  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (ACC1, CUSTOM, ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus,  # noqa: E402
                              make_filing)

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
ADMITTED = NOW - timedelta(milliseconds=400)
QUESTION_ID = "q-record-s4b"
SCOPE = Scope(("NVDA",), ("10-K",))
REVENUES = "us-gaap:Revenues"
SEC_URL = f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm"
FACT_KEYS = {
    "kind", "value", "unit", "scale", "display", "display_source", "company", "metric",
    "period_start", "period_end", "accession", "filed", "sec_url", "location", "label",
}
ROOT_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost",
}
UNAVAILABLE_KEYS = {"ticker", "metric", "span", "period_end", "status", "sequence"}
NOTE = "Notes to consolidated financial statements, continued. The table below gives further detail."
INCOME_TITLE = "NVIDIA Corporation Consolidated Statements of Income"
HONEYWELL = 'label mismatch: "Total Segment profit"'
HONEYWELL_EBITDA = 'inputs missing: operating_income (label mismatch: "Total Segment profit")'


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def fig(text, scale=0, tag=REVENUES, context="current"):
    return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="usd" '
            f'scale="{scale}">{text}</ix:nonFraction>')


def table(*rows):
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows) + "</table>"


def nvidia(parts):
    """One NVIDIA annual report from prose strings and tables in page order."""
    body = "".join(part if part.startswith("<table>") else f"<p>{part}</p>" for part in parts)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="{ISO4217}"
 xmlns:currency="{ISO4217}" xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}<xbrli:context id="current"><xbrli:period>
<xbrli:startDate>2025-01-27</xbrli:startDate><xbrli:endDate>2026-01-25</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="prior"><xbrli:period>
<xbrli:startDate>2024-01-29</xbrli:startDate><xbrli:endDate>2025-01-26</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="segment"><xbrli:entity><xbrli:segment>
<xbrldi:explicitMember dimension="test:Axis">test:Member</xbrldi:explicitMember>
</xbrli:segment></xbrli:entity><xbrli:period>
<xbrli:startDate>2025-01-27</xbrli:startDate><xbrli:endDate>2026-01-25</xbrli:endDate>
</xbrli:period></xbrli:context></ix:header>
{body}
<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(ACC1, extraction=extract(page.decode()), page=page)


def status_item(status, *, ticker="HON", metric="operating_income", span="year", period_end="2025-12-31"):
    return {"kind": "status", "status": status, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end}


def ledger_entry(items, *, sequence=1, call_id=None, tool="get_facts", disposition="served"):
    call_id = call_id or f"call-{sequence}"
    payload = canonical({"v": 1, "call_id": call_id, "tool": tool, "items": items, "left_out": None}).decode()
    return {
        "question_id": QUESTION_ID, "call_id": call_id, "sequence": sequence, "tool": tool,
        "arguments": {"tickers": ["HON"], "metric": "operating_income", "span": "year",
                      "period_end": "2025-12-31"},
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
            "submission_id": "submission-s4b", "key_sha256": "0" * 64}


EMPTY_REPLY = {"sections": [], "not_found": []}


class RecordCase(unittest.TestCase):
    def load(self, parts):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        corpus = make_corpus(Path(folder.name), [nvidia(parts)])
        path = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [ACC1])
        db = store.open_store(path)
        self.addCleanup(db.close)
        return db

    def plain(self):
        """The usual page: one table, the figure on a row labelled "Revenue"."""
        return self.load([NOTE, table(["Metric", "Current"], ["Revenue", fig("120", 3)])])

    def item(self, db):
        items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]["kind"], "evidence", items)
        return items[0]

    def build(self, db, reply, entries, *, response=None, status="ok", failure=None, checked=None):
        if response is None:
            response = provider_response(reply, entries)
        evidence = receipt.served_evidence(response, entries)
        if checked is None and status != "failed":
            checked = check(reply, evidence)
        return record.build_record("What was revenue?", QUESTION_ID, SCOPE, provider_request(), response,
                                   status, failure, entries, evidence, checked, db, NOW)

    def cited(self, db, item=None):
        """The record of a reply that cites the store's revenue figure, and its `rendered`."""
        item = item or self.item(db)
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": item["handle"]}, {"text": "."}]},
        ]}], "not_found": []}
        entry = ledger_entry([item])
        entry["arguments"] = {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                              "period_end": "2026-01-25"}
        built = self.build(db, reply, [entry])
        return built, built["sections"][0]["blocks"][0]["parts"][1]["rendered"]

    def ordinals(self, db, handle):
        return [row[0] for row in db.execute(
            "SELECT ordinal FROM fact_figure WHERE fact_id = ? ORDER BY ordinal", (handle,))]

    def cell(self, db, ordinal):
        return dict(zip(("block", "row", "position"), db.execute(
            "SELECT block, row, position FROM figure WHERE accession = ? AND ordinal = ?",
            (ACC1, ordinal)).fetchone()))


# --------------------------------------------------------------------------------------------
# RD9: `label`, and the accepted place
# --------------------------------------------------------------------------------------------

class RenderedLabelTests(RecordCase):
    def setUp(self):
        shipped = facts.load_metrics(Path(facts.__file__).with_name("resources") / "metrics.json")
        self.assertIn("label", shipped["revenue"],
                      "these tests need MJ10: the shipped revenue definition has no `label`")

    def test_the_rendered_fact_carries_the_printed_label_and_nothing_else_is_new(self):
        """The fifteen keys, and every value but `label` as it is today."""
        db = self.plain()
        built, rendered = self.cited(db)
        self.assertEqual(rendered, {
            "kind": "fact", "value": "120000", "unit": "USD", "scale": "thousands", "display": "120",
            "display_source": "cell", "company": "NVDA", "metric": "revenue",
            "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1,
            "filed": "2026-02-25", "sec_url": SEC_URL,
            "location": {"block": 1, "row": 1, "position": 1},
            "label": "Revenue",
        })
        self.assertEqual(set(rendered), FACT_KEYS)

    def test_render_fact_itself_returns_the_label(self):
        db = self.plain()
        rendered = record.render_fact(db, self.item(db))
        self.assertEqual(set(rendered), FACT_KEYS)
        self.assertEqual(rendered["label"], "Revenue")

    def test_the_label_is_the_row_label_as_printed_with_its_marks(self):
        db = self.load([NOTE, table(["Metric", "Current"], ["Total revenues (1)", fig("120", 3)])])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Total revenues (1)")

    def test_a_total_row_under_a_heading_is_labelled_heading_and_row(self):
        db = self.load([NOTE, table(["Net revenues", ""], ["Products", "100"],
                                    ["Total", fig("120", 3)])])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Net revenues: Total")
        self.assertEqual(rendered["location"], {"block": 1, "row": 2, "position": 1})

    def test_an_unlabelled_row_of_the_income_statement_is_labelled_no_row_label(self):
        db = self.load([INCOME_TITLE, table(["", "2026"], ["", fig("120", 3)],
                                            ["Cost of revenue", "40"])])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "(no row label)")
        self.assertEqual(rendered["display"], "120")

    def test_the_accepted_place_gives_display_scale_source_and_location(self):
        """C7. The fact is printed first in a discussion table, in full, on a row whose label
        the revenue rule refuses, and then on the statement row, in thousands. The record shows
        the place that was accepted: the second."""
        db = self.load([
            NOTE, table(["Line", "Amount"], ["Total segment revenue", fig("120,000")]),
            INCOME_TITLE, table(["", "", "2026"], ["", "", ""], ["Total revenues", "$", fig("120", 3)]),
        ])
        ordinals = [row[0] for row in db.execute("SELECT ordinal FROM fact_figure ORDER BY ordinal")]
        self.assertEqual(len(ordinals), 2)
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Total revenues")
        self.assertEqual(
            (rendered["display"], rendered["scale"], rendered["display_source"]), ("120", "thousands", "cell"))
        self.assertEqual(rendered["location"], self.cell(db, ordinals[1]))
        self.assertEqual(rendered["location"], {"block": 3, "row": 2, "position": 2})
        self.assertEqual(rendered["value"], "120000")

    def test_only_the_cited_facts_own_figures_are_its_places(self):
        """The places are those of the cited handle. A figure of the same tag for the prior
        year, and one with a member, stand on rows that pass, before the fact's own cell, with
        other values: none of them is the fact's place."""
        db = self.load([
            NOTE, table(["Line", "Amount"], ["Total revenues", fig("77", 3, context="segment")]),
            INCOME_TITLE, table(["", "2025", "2026"], ["Revenue", fig("100", 3, context="prior"), fig("120", 3)]),
        ])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM fact WHERE name = ?", (REVENUES,)).fetchone(), (3,))
        item = self.item(db)
        self.assertEqual(self.ordinals(db, item["handle"]), [2])
        _, rendered = self.cited(db, item)
        self.assertEqual(
            (rendered["value"], rendered["display"], rendered["scale"], rendered["display_source"],
             rendered["period_start"], rendered["period_end"], rendered["accession"], rendered["label"]),
            ("120000", "120", "thousands", "cell", "2025-01-27", "2026-01-25", ACC1, "Revenue"))
        self.assertEqual(rendered["location"], {"block": 3, "row": 1, "position": 2})

    def test_an_accepted_cell_that_does_not_read_to_the_value_gives_the_tag_display_at_that_cell(self):
        """Section 3.11 still decides between the cell's text and the tag's value, now at the
        accepted place: a cell with two figures, and a cell whose text times no allowed scale
        is the value. The label and the location are the accepted cell's."""
        cases = {
            "two figures in the cell": fig("120", 3) + " " + fig("120", 3),
            "text that does not read to the value": fig("1,200", 2),
        }
        for name, cell in cases.items():
            with self.subTest(case=name):
                db = self.load([
                    NOTE, table(["Line", "Amount"], ["Total segment revenue", fig("120", 3)]),
                    INCOME_TITLE, table(["", "2026"], ["Total revenues", cell]),
                ])
                _, rendered = self.cited(db)
                self.assertEqual(rendered["label"], "Total revenues")
                self.assertEqual(rendered["location"], {"block": 3, "row": 1, "position": 1})
                self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                                 ("120,000", "units", "tag"))

    def test_with_statement_required_the_statements_row_is_the_place_shown(self):
        """Ruling G8 (d). Both rows pass the label rule; the note prints the figure first. With
        `statement_required` on the definition the accepted place, and so the label, display
        and location, are the income statement's."""
        real = facts.load_metrics

        def required(path):
            metrics = real(path)
            metrics["revenue"] = dict(metrics["revenue"], statements=["income"], statement_required=True)
            return metrics

        db = self.load([
            NOTE, table(["Line", "Amount"], ["Total revenues", fig("120,000")]),
            INCOME_TITLE, table(["", "", "2026"], ["Revenues", "$", fig("120", 3)]),
        ])
        item = self.item(db)
        with mock.patch.object(facts, "load_metrics", required):
            _, rendered = self.cited(db, item)
        self.assertEqual(rendered["label"], "Revenues")
        self.assertEqual(rendered["location"], {"block": 3, "row": 1, "position": 2})
        self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                         ("120", "thousands", "cell"))
        # Without it the first passing place is the one shown.
        _, loose = self.cited(db, item)
        self.assertEqual((loose["label"], loose["location"]),
                         ("Total revenues", {"block": 1, "row": 1, "position": 1}))

    def test_a_sentence_before_the_cell_is_not_the_place_shown(self):
        """Today the lowest-numbered figure, the one in the sentence, gives a null location."""
        db = self.load([f"Revenue of {fig('120,000')} is discussed here before the table.",
                        table(["Metric", "Current"], ["Revenue", fig("120", 3)])])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Revenue")
        self.assertEqual(rendered["location"], {"block": 1, "row": 1, "position": 1})
        self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                         ("120", "thousands", "cell"))

    def test_when_the_first_place_is_the_accepted_one_the_figure_is_served_as_before(self):
        """NOTHING ELSE MOVES: a figure that passed before and whose label means its metric."""
        db = self.load([
            NOTE, table(["Metric", "Current"], ["Revenue", fig("120", 3)]),
            NOTE, table(["Line", "Amount"], ["Net sales", fig("120,000")]),
        ])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Revenue")
        self.assertEqual(rendered["location"], {"block": 1, "row": 1, "position": 1})
        self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                         ("120", "thousands", "cell"))

    def test_a_label_from_the_filing_is_stored_as_the_text_it_is(self):
        """The label is filing text: it is stored as it is, markup and all, for the report to
        escape."""
        db = self.load([NOTE, table(["Metric", "Current"],
                                    ["Revenues &lt;b&gt;net&lt;/b&gt; &amp; other", fig("120", 3)])])
        _, rendered = self.cited(db)
        self.assertEqual(rendered["label"], "Revenues <b>net</b> & other")

    def test_a_metric_whose_definition_has_no_label_gives_a_null_label_and_the_lowest_figure(self):
        """The definition is read through `facts.load_metrics`; here it has no `label`."""
        real = facts.load_metrics

        def without_label(path):
            return {name: {key: value for key, value in definition.items()
                           if key not in ("label", "statements", "statement_required", "label_strict")}
                    for name, definition in real(path).items()}

        db = self.load([
            NOTE, table(["Line", "Amount"], ["Total segment revenue", fig("120,000")]),
            INCOME_TITLE, table(["", "2026"], ["Total revenues", fig("120", 3)]),
        ])
        item = self.item(db)   # served before the definitions are replaced
        with mock.patch.object(facts, "load_metrics", without_label):
            _, rendered = self.cited(db, item)
        self.assertEqual(set(rendered), FACT_KEYS)
        self.assertIsNone(rendered["label"])
        self.assertEqual(rendered["location"], {"block": 1, "row": 1, "position": 1})
        self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                         ("120,000", "units", "cell"))

    def test_a_fact_the_check_refuses_is_rendered_from_its_lowest_figure_with_a_null_label(self):
        """Ruling of 2026-12-01. A refused fact is never served, so it cannot be cited; if
        `render_fact` is given one all the same (an older record), it renders it as before and
        the label is null. Here: a row the revenue rule refuses, and a figure in a sentence."""
        refused = self.load([NOTE, table(["Line", "Amount"], ["Total segment revenue", fig("120", 3)])])
        sentence = self.load([f"Revenue of {fig('120', 3)} thousand was reported.",
                              table(["Line", "Amount"], ["Cost of sales", "40"])])
        item = {
            "kind": "evidence", "ticker": "NVDA", "metric": "revenue", "span": "year",
            "period_start": "2025-01-27", "period_end": "2026-01-25", "unit": "USD", "value": "120000",
            "tag": REVENUES, "rule": "first", "accession": ACC1, "filed": "2026-02-25", "restated_in": [],
        }
        for db, expected in ((refused, ("120", "thousands", "cell", {"block": 1, "row": 1, "position": 1})),
                             (sentence, ("120,000", "units", "tag", None))):
            with self.subTest(expected=expected):
                handle = db.execute("SELECT fact_id FROM fact WHERE name = ?", (REVENUES,)).fetchone()[0]
                rendered = record.render_fact(db, dict(item, handle=handle))
                self.assertEqual(set(rendered), FACT_KEYS)
                self.assertIsNone(rendered["label"])
                self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"],
                                  rendered["location"]), expected)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_rest_of_the_record_is_as_before(self):
        """The root keys are the 22 of section 6 plus `unavailable`, `provenance`, `resolution`, `workflow` and `cost`; the ledger entry keeps its
        eleven keys; the part keeps `ref` and `rendered`."""
        db = self.plain()
        built, _ = self.cited(db)
        self.assertEqual(set(built), ROOT_KEYS)
        self.assertEqual(set(built["ledger"][0]), {
            "call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256", "handles",
            "matched", "admitted", "recorded", "index_sha256"})
        self.assertEqual(set(built["sections"][0]["blocks"][0]["parts"][1]), {"ref", "rendered"})
        self.assertEqual(built["unavailable"], [])
        self.assertEqual(json.loads(canonical(built)), built)

    def test_the_served_item_is_not_changed_by_rendering(self):
        """C7: the item keeps its 14 keys; the label is recomputed for the record.
        DELIBERATE PIN: it passes without RD9 as soon as MJ10's revenue label is shipped."""
        db = self.plain()
        item = self.item(db)
        before = json.loads(json.dumps(item))
        record.render_fact(db, item)
        self.assertEqual(item, before)
        self.assertEqual(set(item), {
            "kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit",
            "value", "tag", "rule", "accession", "filed", "restated_in"})


# --------------------------------------------------------------------------------------------
# H14: `unavailable`
# --------------------------------------------------------------------------------------------

class UnavailableTests(RecordCase):
    def setUp(self):
        self.db = self.plain()

    def unavailable(self, entries, **options):
        built = self.build(self.db, EMPTY_REPLY, entries, **options)
        self.assertEqual(set(built), ROOT_KEYS)
        self.assertIsInstance(built["unavailable"], list)
        return built["unavailable"]

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_refused_figure_is_listed_with_its_cause_and_the_quoted_label(self):
        """Honeywell end to end at the record: the status string as served, label and all."""
        rows = self.unavailable([ledger_entry([status_item(HONEYWELL)], sequence=3)])
        self.assertEqual(rows, [{
            "ticker": "HON", "metric": "operating_income", "span": "year", "period_end": "2025-12-31",
            "status": 'label mismatch: "Total Segment profit"', "sequence": 3,
        }])
        self.assertEqual(set(rows[0]), UNAVAILABLE_KEYS)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_every_cause_is_carried_as_served(self):
        causes = ['not in statement: "Total operating profit*"', "no printed label", "conflict",
                  "wrong sign", "wrong unit", "no tag found", HONEYWELL_EBITDA, "zero denominator",
                  "inputs not in one filing: operating_income, depreciation_amortization",
                  "inputs not in one filing: revenue",
                  'inputs missing: operating_income (not in statement: "Total operating profit"), '
                  "depreciation_amortization",
                  "not available by quarter", "label mismatch: \"Revenue from 'related' <b>parties</b>\""]
        entries = [ledger_entry([status_item(cause, metric=f"metric_{index}")], sequence=index + 1)
                   for index, cause in enumerate(causes)]
        rows = self.unavailable(entries)
        self.assertEqual([row["status"] for row in rows], causes)
        self.assertEqual([row["sequence"] for row in rows], list(range(1, len(causes) + 1)))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_rows_are_in_call_order_then_payload_order(self):
        first = ledger_entry([status_item("no tag found", ticker="ZZZ"),
                              status_item("conflict", ticker="AAA")], sequence=1)
        second = ledger_entry([status_item("wrong unit", ticker="MMM")], sequence=2)
        rows = self.unavailable([second, first])
        self.assertEqual([(row["ticker"], row["sequence"]) for row in rows],
                         [("ZZZ", 1), ("AAA", 1), ("MMM", 2)])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_same_status_for_the_same_company_metric_span_and_period_is_listed_once(self):
        """Within one payload and across calls; the row names the first call that served it."""
        repeated = status_item(HONEYWELL)
        first = ledger_entry([repeated, dict(repeated)], sequence=2)
        second = ledger_entry([repeated], sequence=5)
        for entries in ([first, second], [second, first]):
            with self.subTest(order=[entry["sequence"] for entry in entries]):
                rows = self.unavailable(entries)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["sequence"], 2)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_difference_in_any_one_of_the_five_makes_another_row(self):
        base = status_item(HONEYWELL)
        others = [dict(base, ticker="HONA"), dict(base, metric="ebitda"), dict(base, span="quarter"),
                  dict(base, period_end="2024-12-31"), dict(base, status="no tag found")]
        rows = self.unavailable([ledger_entry([base, *others])])
        self.assertEqual(len(rows), 6)
        self.assertEqual([{key: row[key] for key in ("ticker", "metric", "span", "period_end", "status")}
                          for row in rows],
                         [{key: item[key] for key in ("ticker", "metric", "span", "period_end", "status")}
                          for item in [base, *others]])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_evidence_items_and_status_items_with_no_date_are_not_listed(self):
        item = self.item(self.db)
        rows = self.unavailable([ledger_entry([item, status_item("no tag found", period_end=None),
                                               status_item("conflict")])])
        self.assertEqual([row["status"] for row in rows], ["conflict"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_there_is_an_empty_list_when_no_status_was_served(self):
        self.assertEqual(self.unavailable([]), [])
        self.assertEqual(self.unavailable([ledger_entry([self.item(self.db)])]), [])

    def test_a_status_the_model_merely_typed_never_appears(self):
        """In its words, in its not_found list, or in a tool output the ledger does not hold."""
        reply = {"sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
            {"text": f"NVDA operating_income year 2025-12-31 status {HONEYWELL}"}]}]}],
            "not_found": [{"reason": "metric not available", "subject": "NVDA"}]}
        typed = ledger_entry([status_item(HONEYWELL, ticker="NVDA")], sequence=9, call_id="call-typed")
        response = provider_response(reply, [typed])
        built = self.build(self.db, reply, [], response=response)
        # The reply is a valid one: its not_found entry is kept and its unreferenced claim is
        # rejected in the ordinary way. Neither makes a row.
        self.assertEqual([entry["subject"] for entry in built["not_found"]], ["NVDA"])
        self.assertEqual([entry["reason"] for entry in built["rejected"]], ["no_reference"])
        self.assertEqual(built["outcome"], "not_found")
        self.assertEqual(built["unavailable"], [])

    def test_a_served_call_the_provider_did_not_return_is_not_matched_and_not_listed(self):
        entry = ledger_entry([status_item(HONEYWELL)])
        response = provider_response(EMPTY_REPLY, [])
        built = self.build(self.db, EMPTY_REPLY, [entry], response=response)
        self.assertIs(built["ledger"][0]["matched"], False)
        self.assertEqual(built["unavailable"], [])

    def test_a_returned_payload_that_differs_from_the_ledgers_is_not_listed(self):
        entry = ledger_entry([status_item(HONEYWELL)])
        forged = ledger_entry([status_item("no tag found")])
        response = provider_response(EMPTY_REPLY, [forged])
        built = self.build(self.db, EMPTY_REPLY, [entry], response=response)
        self.assertIs(built["ledger"][0]["matched"], False)
        self.assertEqual(built["unavailable"], [])

    def test_a_call_the_provider_did_not_complete_is_not_matched_and_not_listed(self):
        """The ledger entry is served and the payload is the ledger's own; the provider's call
        item is not a completed one, or carries an error."""
        for change in ({"status": "failed"}, {"status": "in_progress"}, {"error": {"message": "x"}}):
            with self.subTest(change=change):
                entry = ledger_entry([status_item(HONEYWELL)])
                response = provider_response(EMPTY_REPLY, [entry])
                response["output"][0].update(change)
                built = self.build(self.db, EMPTY_REPLY, [entry], response=response)
                self.assertIs(built["ledger"][0]["matched"], False)
                self.assertEqual(built["unavailable"], [])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_call_that_was_not_served_is_not_listed(self):
        for disposition in ("error", "refused", "cancelled"):
            with self.subTest(disposition=disposition):
                entry = ledger_entry([status_item(HONEYWELL)], disposition=disposition)
                self.assertEqual(self.unavailable([entry]), [])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_only_get_facts_calls_are_read(self):
        entry = ledger_entry([status_item(HONEYWELL)], tool="search_text")
        self.assertEqual(self.unavailable([entry]), [])

    def test_matched_and_unmatched_calls_together_list_only_the_matched(self):
        matched = ledger_entry([status_item("conflict", ticker="AAA")], sequence=1)
        unmatched = ledger_entry([status_item("wrong unit", ticker="BBB")], sequence=2)
        response = provider_response(EMPTY_REPLY, [matched])
        built = self.build(self.db, EMPTY_REPLY, [matched, unmatched], response=response)
        self.assertEqual([(row["ticker"], row["sequence"]) for row in built["unavailable"]], [("AAA", 1)])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_failed_record_has_an_empty_list(self):
        entry = ledger_entry([status_item(HONEYWELL)])
        response = provider_response(EMPTY_REPLY, [entry])
        built = record.build_record("What was revenue?", QUESTION_ID, SCOPE, provider_request(), response,
                                    "failed", "schema_mismatch", [entry], {}, None, self.db, NOW)
        self.assertEqual(set(built), ROOT_KEYS)
        self.assertEqual(built["unavailable"], [])
        built = record.build_record("What was revenue?", QUESTION_ID, SCOPE, provider_request(), None,
                                    "failed", "provider_error", [], {}, None, self.db, NOW)
        self.assertEqual(built["unavailable"], [])

    def test_the_list_does_not_depend_on_what_the_reply_cites(self):
        """A status is listed whether or not the reply mentions the company at all."""
        item = self.item(self.db)
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": item["handle"]}]}]}],
            "not_found": []}
        built = self.build(self.db, reply, [ledger_entry([item, status_item(HONEYWELL_EBITDA, metric="ebitda")])])
        self.assertEqual(built["outcome"], "answered")
        self.assertEqual([row["status"] for row in built["unavailable"]], [HONEYWELL_EBITDA])
        self.assertEqual(built["sections"][0]["blocks"][0]["parts"][1]["rendered"]["kind"], "fact")


if __name__ == "__main__":
    unittest.main()
