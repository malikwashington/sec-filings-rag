"""RD21. Render the served annual evidence into the record's company-by-metric table."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from filingqa import facts, record, store
from tests.filingqa.record import test_record_s4 as s4
from tests.filingqa.record import test_record_s8 as s8
from tests.support.s1 import make_corpus, make_extraction, make_filing


METRICS = ("revenue", "net_income", "ebitda", "ebitda_margin", "operating_margin")
OLDER = "2024-01-28"
QUARTER = "2026-04-26"


class KeyFigureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        filings = [s4.nvidia(s4.page_parts()),
                   make_filing("0000002488-26-000001", ticker="AMD", registrant="AMD", values=("321",))]
        for accession, form, start, end, filed in [
            ("0001045810-24-000011", "10-K", "2023-01-30", OLDER, "2024-02-21"),
            ("0001045810-26-000030", "10-Q", "2026-01-26", QUARTER, "2026-05-20"),
        ]:
            extraction, page = make_extraction(values=("77",), prior_values=(), period_start=start, period_end=end)
            filings.append(make_filing(accession, extraction=extraction, page=page, form=form,
                                       period_end=end, filed=filed))
        corpus = make_corpus(folder, filings)
        path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, corpus.accessions)
        cls.db = cls.enterClassContext(closing(store.open_store(path)))

    def call(self, sequence, ticker, metric, end=None, span="year"):
        items = facts.get_facts(self.db, [ticker], metric, span, end, ("10-K", "10-Q"))
        args = dict(tickers=[ticker], metric=metric, span=span)
        if end is not None:
            args["period_end"] = end
        return s4.ledger_entry(items, sequence=sequence, arguments=args)

    def evidence(self, entry):
        return [i for i in json.loads(entry["payload"])["items"] if i["kind"] == "evidence"]

    def report(self, entries, *, tickers=("NVDA", "AMD"), returned=None, reply=s8.EMPTY_REPLY):
        needs, actions = [], []
        for entry in entries:
            args = entry["arguments"]
            need_id = f"n{entry['sequence']}"
            kind = "calculated" if args["metric"] in ("ebitda", "operating_margin", "ebitda_margin") else "fact"
            needs.append(dict(id=need_id, company=args["tickers"][0], kind=kind, metric=args["metric"],
                              topic=None, period=args.get("period_end")))
            actions.append(dict(need=need_id, tool="get_facts", sequence=entry["sequence"], arguments=args))
        trace = s8.workflow(items=needs, actions=actions)
        trace["scope"]["tickers"] = list(tickers)
        built = s8.with_trace(trace, entries, returned=entries if returned is None else returned,
                              reply=reply, db=self.db)
        self.assertIn("key_figures", built)
        rows = built["key_figures"]
        self.assertIsInstance(rows, list)
        self.assertCountEqual([(r["ticker"], r["metric"]) for r in rows], [(t, m) for t in tickers for m in METRICS])
        for row in rows:
            self.assertEqual(set(row), {"ticker", "metric", "values", "missing"})
            self.assertIsInstance(row["values"], list)
            if row["values"]:
                self.assertIsNone(row["missing"])
            else:
                self.assertIn(row["missing"], ("not reported", "not served"))
        return built, {(r["ticker"], r["metric"]): r["values"] for r in rows}

    def test_two_newest_annual_periods_across_calls_even_without_citations(self):
        oldest_call = self.call(1, "NVDA", "revenue", OLDER)
        current_call = self.call(2, "NVDA", "revenue", s4.CURRENT[1])
        prior_call = self.call(3, "NVDA", "revenue", s4.PRIOR[1])
        oldest, = self.evidence(oldest_call)
        current, = self.evidence(current_call)
        prior, = self.evidence(prior_call)
        self.assertEqual(oldest["period_end"], OLDER)
        # Repeat the newest year in a later call. The quarter is newer than every annual fact.
        repeated = self.call(4, "NVDA", "revenue", s4.CURRENT[1])
        quarter = self.call(5, "NVDA", "revenue", QUARTER, span="quarter")
        quarter_item, = self.evidence(quarter)
        self.assertEqual(quarter_item["period_end"], QUARTER)
        amd = self.call(6, "AMD", "revenue", s4.CURRENT[1])
        other_metric = self.call(7, "NVDA", "operating_income", s4.CURRENT[1])
        amd_item, = self.evidence(amd)
        built, values = self.report([oldest_call, current_call, prior_call, repeated, quarter, amd, other_metric])
        self.assertEqual(built["sections"], [])
        self.assertEqual(values["NVDA", "revenue"], [record.render_fact(self.db, i) for i in (current, prior)])
        self.assertEqual(values["AMD", "revenue"], [record.render_fact(self.db, amd_item)])

    def test_unrestricted_annual_series_is_trimmed_to_two_fiscal_years(self):
        series = self.call(1, "NVDA", "revenue")
        by_end = {i["period_end"]: i for i in self.evidence(series)}
        self.assertCountEqual(by_end, [OLDER, s4.PRIOR[1], s4.CURRENT[1]])
        _, values = self.report([series], tickers=["NVDA"])
        self.assertEqual(values["NVDA", "revenue"],
                         [record.render_fact(self.db, by_end[d]) for d in (s4.CURRENT[1], s4.PRIOR[1])])

    def test_calculated_and_tagged_values_match_the_rendered_citations(self):
        tagged = self.call(1, "NVDA", "revenue", s4.CURRENT[1])
        calc = self.call(2, "NVDA", "ebitda_margin", s4.CURRENT[1])
        fact_item, = self.evidence(tagged)
        calc_item, = self.evidence(calc)
        reply = s4.reply_of(s4.claim({"ref": fact_item["handle"]}), s4.claim({"ref": calc_item["handle"]}))
        built, values = self.report([tagged, calc], tickers=["NVDA"], reply=reply)
        blocks = built["sections"][0]["blocks"]
        for block, metric, expected in zip(blocks, ("revenue", "ebitda_margin"),
                                            (record.render_fact(self.db, fact_item),
                                             record.render_calc(self.db, calc_item)), strict=True):
            self.assertEqual(values["NVDA", metric], [expected])
            self.assertEqual(values["NVDA", metric], [block["parts"][0]["rendered"]])

    def test_unmatched_newer_fact_and_unserved_company_stay_out(self):
        older = self.call(1, "NVDA", "revenue", s4.PRIOR[1])
        newer = self.call(2, "NVDA", "revenue", s4.CURRENT[1])
        present, = self.evidence(older)
        self.assertEqual(len(self.evidence(newer)), 1)
        _, values = self.report([older, newer], returned=[older])
        self.assertEqual(values["NVDA", "revenue"], [record.render_fact(self.db, present)])
        self.assertEqual(values["AMD", "revenue"], [])

    def test_missing_values_still_get_rows_for_the_workflow_scope(self):
        # The requested scope in s8.build contains two companies. Only AMD is in the final workflow scope.
        no_tag = self.call(1, "AMD", "net_income", s4.CURRENT[1])
        self.assertEqual([item["kind"] for item in json.loads(no_tag["payload"])["items"]], ["status"])
        _, values = self.report([no_tag], tickers=["AMD"])
        self.assertEqual(values, {("AMD", m): [] for m in METRICS})

    def test_workflow_with_empty_company_scope_has_an_empty_list(self):
        built, _ = self.report([], tickers=[])
        self.assertEqual(built["key_figures"], [])

    def test_no_workflow_has_an_explicit_null_even_with_served_facts(self):
        entry = self.call(1, "NVDA", "revenue", s4.CURRENT[1])
        self.assertEqual(len(self.evidence(entry)), 1)
        built = s8.build(s4.provider_response(s8.EMPTY_REPLY, [entry]), entries=[entry], db=self.db)
        self.assertIn("key_figures", built)
        self.assertIsNone(built["key_figures"])
