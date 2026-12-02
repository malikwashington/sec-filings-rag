"""RF42, including the risk-only question from needs through served facts to the saved record."""
import json
import tempfile
from contextlib import closing
from pathlib import Path

from filingqa import ask, retrieve_first as rf, search, store
from filingqa.tools import Scope
from tests.filingqa.record import test_record_s4 as s4
from tests.filingqa.retrieve_first import test_workflow_s8 as s8
from tests.filingqa.retrieve_first import test_workflow_s8c as s8c
from tests.seams.workflow_record.test_front_s8 import Answer
from tests.support.s1 import make_corpus, make_extraction, make_filing
from tests.whole.workflow.test_workflow_whole_s8c import write_table


METRICS = ("revenue", "net_income", "ebitda", "ebitda_margin", "operating_margin")
QUESTION = "What supply risks does Apple describe?"


class KeyMetricNeedsTests(s8c.WorkflowCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        tickers = ("AAPL", "MSFT", "TSLA")
        cls.catalog, cls.aliases = write_table(root, tickers)
        rows = [("Revenue", s4.REV, "120", "100"),
                ("Net income", "us-gaap:NetIncomeLoss", "24", "14"),
                ("Operating income", s4.OI, "30", "20"),
                ("Depreciation and amortization", s4.DA, "6", "5")]
        statement = "<p>Consolidated Statements of Income</p>" + s4.table(
            ["", "2026", "2025"],
            *[[label, s4.fig(current, tag, scale=0), s4.fig(prior, tag, "prior", scale=0)]
              for label, tag, current, prior in rows])
        filings = [make_filing(f"{i:010d}-26-000001", ticker=ticker, registrant=name,
                               values=(), prior_values=(), extra_body=statement,
                               prose_text=f"{name} faces supply risks from factory shutdowns.")
                   for i, (ticker, name) in enumerate(zip(tickers, ("Apple", "Microsoft", "Tesla")), 1)]
        extraction, page = make_extraction(period_start="2026-01-26", period_end="2026-04-26",
                                           prior_values=(), prose_text="Apple reports supply risks in this quarter.")
        filings.append(make_filing("0000000001-26-000002", ticker="AAPL", registrant="Apple", form="10-Q",
                                   period_end="2026-04-26", filed="2026-05-20", extraction=extraction, page=page))
        corpus = make_corpus(root, filings)
        cls.store_path = root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls.store_path, corpus.accessions)

    def test_catalog_of_five_report_metrics(self):
        self.assertEqual(getattr(rf, "KEY_METRICS", None), METRICS)
        catalog = json.loads((Path(rf.__file__).with_name("resources") / "metrics.json").read_text())
        self.assertTrue(set(METRICS) <= catalog.keys())

    def test_risk_only_proposal_reaches_apple_record_without_figure_citations(self):
        helpers = s8.Helpers(needs=[s8.need(topic="supply risks")])
        answer = Answer()  # Cites only selected passages.
        settings = dict(ask_mode="workflow", companies=self.table, scope_in_input=True,
                        needs_model=s8.MODEL, judge_model="none", enough_model="none",
                        max_tool_calls=18, max_result_chars=576000, per_call=32000)
        provider = rf.WorkflowProvider(answer, self.table, helpers, settings)
        records = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result = ask.ask(QUESTION, Scope((), ("10-K",)), "risk-only", provider, self.store_path,
                         self.ledger, records, "http://testserver/mcp", "fixture", settings, now=lambda: s8.NOW)
        self.assertEqual(result["status"], "ok", result.get("failure"))
        saved = json.loads((records / (result["question_id"] + ".json")).read_text())
        trace = saved["workflow"]
        self.assertEqual(trace["scope"]["tickers"], ["AAPL"])
        self.assertEqual(trace["needs"]["status"], "scored")
        standard = [n for n in trace["needs"]["items"] if n.get("standard")]
        self.assertCountEqual([n["metric"] for n in standard], METRICS)
        ids = [n["id"] for n in trace["needs"]["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        for n in standard:
            self.assertRegex(n["id"], r"^k[0-9]+$")
            kind = "fact" if n["metric"] in ("revenue", "net_income") else "calculated"
            self.assertEqual(n, dict(id=n["id"], kind=kind, company="each", topic=None,
                                     metric=n["metric"], period=None, standard=True))
        first = trace["rounds"][0]["actions"]
        self.assertCountEqual([(a["need"], a["arguments"]) for a in first if a["tool"] == "get_facts"],
                              [(n["id"], dict(tickers=["AAPL"], metric=n["metric"], span="year"))
                               for n in standard])
        self.assertCountEqual([e["arguments"]["metric"] for e in saved["ledger"]
                               if e["tool"] == "get_facts" and e["matched"]], METRICS)
        refs = [p["ref"] for s in saved["sections"] for b in s["blocks"] for p in b["parts"] if "ref" in p]
        self.assertTrue(refs)
        self.assertTrue(all(ref.startswith("S-") for ref in refs))
        self.assertIn("key_figures", saved)
        self.assertCountEqual([(r["ticker"], r["metric"]) for r in saved["key_figures"]],
                              [("AAPL", metric) for metric in METRICS])
        displays = {"revenue": ["120", "100"], "net_income": ["24", "14"], "ebitda": ["36", "25"],
                    "ebitda_margin": ["30.0%", "25.0%"], "operating_margin": ["25.0%", "20.0%"]}
        for row in saved["key_figures"]:
            self.assertIsNone(row["missing"])
            self.assertEqual([v["period_end"] for v in row["values"]], [s4.CURRENT[1], s4.PRIOR[1]])
            self.assertEqual([v["display"] for v in row["values"]], displays[row["metric"]])

    def test_code_needs_reach_each_kept_company_without_a_helper(self):
        self.workflow("Which supply risks apply?", given=["AAPL", "TSLA", "MSFT"],
                      needs_model="none", judge_model="none", enough_model="none",
                      bounds=dict(companies=2, needs_per_company=8))
        tickers = self.trace["scope"]["tickers"]
        self.assertEqual(len(tickers), 2)
        self.assertFalse(self.helpers.calls["needs"])
        self.assertCountEqual([n["metric"] for n in self.trace["needs"]["items"] if n.get("standard")], METRICS)
        self.assertCountEqual([e["arguments"] for e in self.calls("get_facts")],
                              [dict(tickers=[t], metric=m, span="year") for t in tickers for m in METRICS])

    def test_no_candidate_companies_make_no_standard_needs_or_fact_calls(self):
        """DELIBERATE PIN. An empty candidate search has no company to gather figures for."""
        self.workflow("Who mentions zygomorphic orchids?", given=[], needs_model="none",
                      judge_model="none", enough_model="none")
        self.assertEqual(self.trace["scope"]["tickers"], [])
        self.assertFalse(any(n.get("standard") for n in self.trace["needs"]["items"]))
        self.assertEqual(self.calls("get_facts"), [])

    def test_skip_fully_covered_metrics_and_fill_partial_coverage(self):
        ordinary = [s8.need(i, company=c, topic=None, kind="fact", metric=m)
                    for i, (c, m) in enumerate([("each", "revenue"),
                                                 ("AAPL", "net_income"), ("MSFT", "net_income"),
                                                 ("MSFT", "ebitda")], 1)]
        self.workflow("Which supply risks apply?", ["AAPL", "MSFT", "TSLA"], s8.Helpers(ordinary),
                      bounds=dict(companies=2, needs_per_company=10), judge_model="none", enough_model="none")
        items = self.trace["needs"]["items"]
        self.assertCountEqual([(n["company"], n["metric"]) for n in items if n.get("standard")],
                              [("each", m) for m in ("ebitda", "ebitda_margin", "operating_margin")])
        self.assertCountEqual([(n["company"], n["metric"]) for n in items if not n.get("standard")],
                              [(n["company"], n["metric"]) for n in ordinary])

    def test_question_period_is_preserved_on_standard_needs(self):
        self.workflow("What supply risks did Apple face in fiscal 2025?", ["AAPL"],
                      needs_model="none", judge_model="none", enough_model="none")
        self.assertCountEqual([(n["metric"], n["period"]) for n in self.trace["needs"]["items"]
                               if n.get("standard")], [(m, "FY2025") for m in METRICS])

    def test_latest_report_restricts_standard_fact_calls(self):
        with closing(store.open_store(self.store_path)) as db:
            self.workflow("What supply risks does Apple describe in its latest annual report?", ["AAPL"],
                          s8.Helpers([s8.need(topic="supply risks")]), judge_model="none", enough_model="none",
                          filings={"latest": lambda tickers, form: search.latest_filing(db, tickers, form)})
        self.assertCountEqual([e["arguments"] for e in self.calls("get_facts")],
                              [dict(tickers=["AAPL"], metric=m, span="year", period_end=s4.CURRENT[1])
                               for m in METRICS])

    def test_latest_quarter_keeps_the_quarterly_filing_restriction(self):
        with closing(store.open_store(self.store_path)) as db:
            self.workflow("What supply risks does Apple describe in its latest quarterly report?", ["AAPL"],
                          needs_model="none", judge_model="none", enough_model="none",
                          filings={"latest": lambda tickers, form: search.latest_filing(db, tickers, form)})
        self.assertCountEqual([e["arguments"] for e in self.calls("get_facts")],
                              [dict(tickers=["AAPL"], metric=m, span="quarter", period_end="2026-04-26")
                               for m in METRICS])
