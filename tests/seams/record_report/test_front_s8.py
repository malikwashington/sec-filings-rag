"""The record side of the S8 company-report seam."""
import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from filingqa import canonical, check, facts, receipt, record, search, store
from filingqa.tools import Scope
from tests.filingqa.record.test_record_s4 import claim, ledger_entry, provider_response
from tests.seams.record_report.test_front_s6 import END, NOW
from tests.support.s1b import seam_store

NAMES = {"NVDA": "Nvidia <West> &copy; Co.", "GOOGL": "Alphabet Inc."}
OUTSIDE = 'Example <East> &copy; "Co."'
TOPIC = "reserves <overseas> &copy; demand"
METRIC = "segment_<east>&copy;west"
MENU = ("capex, cash, depreciation_amortization, ebitda, ebitda_margin, equity, free_cash_flow, "
        "income_tax, interest_expense, net_income, operating_cash_flow, operating_income, "
        "operating_margin, revenue, revenue_growth, stock_compensation, total_assets")
OVERVIEW = "The filings give this context"
PASSAGE = "The filing describes <exposure> &copy; demand"
FIGURE = "Reported sales were"
COMPARE = "The disclosures differ"
WORDING = "No evidence was found for this."
NO_CLAIM = "Nothing in the filings searched answered this."


def resolution():
    return {"v": 1, "companies": [{"ticker": t, "name": NAMES[t], "how": "ticker", "text": t}
                                  for t in ("GOOGL", "NVDA")], "sectors": [],
            "not_in_corpus": [{"ticker": "OUT", "name": OUTSIDE, "text": "Example"}],
            "table_sha256": "ab" * 32}


def expected_rows(missing="GOOGL"):
    def row(ticker, metric, span, end, status, sequence):
        return dict(ticker=ticker, metric=metric, span=span, period_end=end, status=status, sequence=sequence)

    return [
        row("OUT", None, None, None, "company not in the corpus: " + OUTSIDE, None),
        row("NVDA", "desk_sales", "quarter", END, "unknown metric: desk_sales; available: " + MENU, 6),
        row("", METRIC, None, None, "unknown metric: " + METRIC + "; available: " + MENU, None),
        row(missing, "cash", "year", None, "not found in the filings searched", 4),
        row("NVDA", "equity", "year", END, "no tag found", 5),
    ]


def code_gap(ticker):
    return {"reason": "no evidence served", "subject": ticker, "wording": WORDING, "need": TOPIC}


def workflow(actions, batches, selections, active, missing, sale_ticker):
    def need(number, ticker, kind, topic=None, metric=None, period=None):
        return dict(id="n" + str(number), company=ticker, kind=kind, topic=topic, metric=metric, period=period)

    needs = [need(1, active, "passage", "risks"), need(2, missing, "passage", TOPIC),
             need(3, sale_ticker, "fact", metric="revenue", period=END), need(4, missing, "fact", metric="cash")]
    verdicts = [{"id": n["id"], "state": "not_met" if n["id"] in ("n2", "n4") else "met",
                 "next": {"action": "give_up", "value": None} if n["id"] in ("n2", "n4") else None}
                for n in needs]
    return {
        "v": 1, "settings": {"needs_model": "stand-in", "judge_model": "stand-in", "enough_model": "stand-in",
            "rubrics": {"needs": "needs-1", "judge": "judge-1", "enough": "enough-1"}, "candidates": 20,
            "bounds": {"rounds": 2, "companies": 8, "per_company": 6, "cost_usd": "0.75", "seconds": 60}},
        "scope": {"tickers": ["GOOGL", "NVDA"], "how": "resolved", "candidates": []},
        # A repeated request for an unknown metric still makes one D1 row.
        "needs": {"status": "scored", "items": needs, "unknown_metrics": [METRIC, METRIC], "dropped": [],
                  "proposed": {}, "usage": {}},
        "rounds": [{"n": 1, "actions": actions, "judged": batches,
                    "enough": {"status": "scored", "needs": verdicts, "verdict": "cannot_answer",
                               "dropped": [], "usage": {}}}],
        "unmet": [{"need": "n2", "ticker": missing, "topic": TOPIC, "metric": None},
                  {"need": "n4", "ticker": missing, "topic": None, "metric": "cash"}],
        "stopped": "cannot_answer", "selected": selections, "cost_usd": "0.0000", "seconds": 1.0,
    }


def market_inputs(db, store_hash, *, active="NVDA", comparison=True, both_passages=False,
                  model_gaps=(), cite_unselected=False, mode="workflow"):
    missing = "GOOGL" if active == "NVDA" else "NVDA"
    entries, actions, batches, selections = [], [], [], []

    def call(tool, args, items, need=None, disposition="served"):
        sequence = len(entries) + 1
        entry = ledger_entry(items, sequence=sequence, tool=tool, arguments=args, disposition=disposition)
        entry.update(question_id="q-market", store_sha256=store_hash)
        entries.append(entry)
        if need:
            actions.append(dict(need=need, tool=tool, arguments=args, sequence=sequence))
        return entry

    chosen = {}
    for n, ticker in enumerate((active, missing), 1):
        # Two stored NVDA passages match export; one Alphabet passage matches risks.
        query = "export" if ticker == "NVDA" else "risks"
        candidates = search.search_text(db, query, [ticker], ["10-K"], k=2)
        entry = call("search_text", dict(tickers=[ticker], query=query, k=20, chars=1200), candidates, f"n{n}")
        chosen[ticker] = candidates[:1] if ticker == active or both_passages else []
        batches.append({"ticker": ticker, "sequence": entry["sequence"], "batch": 1, "model": "stand-in",
                        "rubric": "judge-1", "status": "scored", "none_answer": not chosen[ticker],
                        "grades": [{"handle": c["handle"], "grade": "part" if c in chosen[ticker] else "not relevant"}
                                   for c in candidates], "usage": {}})

    sale_ticker = missing if comparison else active
    sale, = facts.get_facts(db, [sale_ticker], "revenue", "year", END, ["10-K"])
    sale_call = call("get_facts", dict(tickers=[sale_ticker], metric="revenue", span="year", period_end=END),
                     [sale], "n3")
    empty_call = call("get_facts", dict(tickers=[missing], metric="cash", span="year"), [], "n4")
    status = dict(kind="status", ticker="NVDA", metric="equity", span="year", period_end=END, status="no tag found")
    status_call = call("get_facts", dict(tickers=["NVDA"], metric="equity", span="year", period_end=END), [status])
    error = call("get_facts", dict(tickers=["NVDA"], metric="desk_sales", span="quarter", period_end=END),
                 [], disposition="error")
    payload = canonical({"v": 1, "call_id": error["call_id"], "error": {
        "code": "unknown_metric", "message": "Unknown metric desk_sales", "available": MENU.split(", ")}})
    error.update(payload=payload.decode(), payload_sha256=hashlib.sha256(payload).hexdigest())

    returned = [sale_call, empty_call, status_call]
    for ticker, items in chosen.items():
        if not items or mode != "workflow":
            continue
        handles = [item["handle"] for item in items]
        selected = call("select_evidence", {"handles": handles}, items)
        returned.append(selected)
        selections.append(dict(ticker=ticker, sequence=selected["sequence"], handles=handles))

    quote = {"ref": chosen[active][0]["handle"]}
    figure = {"ref": sale["handle"]}
    blocks = [claim({"text": PASSAGE}, quote)]
    if comparison:
        other = {"ref": chosen[missing][0]["handle"]} if both_passages else figure
        blocks.extend([claim({"text": COMPARE}, quote, other), claim({"text": FIGURE}, figure)])
    else:
        blocks[0]["parts"].append(figure)
    if cite_unselected:
        blocks.append(claim({"ref": entries[0]["handles"][1]}))
    reply = {"sections": [{"kind": "discussion", "blocks": blocks},
                          {"kind": "summary", "blocks": [claim({"text": OVERVIEW}, quote)]}], "not_found": list(model_gaps)}
    if mode == "loop":
        returned.extend(entry for entry in entries if entry["tool"] == "search_text")
    response = provider_response(reply, returned)
    if mode == "workflow":
        trace = workflow(actions, batches, selections, active, missing, sale_ticker)
        if both_passages:
            trace["unmet"] = [gap for gap in trace["unmet"] if gap["need"] != "n2"]
            trace["rounds"][0]["enough"]["needs"][1].update(state="met", next=None)
        response["workflow"] = trace
    evidence = receipt.served_evidence(response, entries)
    return dict(question="Compare GOOGL, NVDA and Example.", question_id="q-market", scope=Scope((), ("10-K",)),
                provider_request={"model": "stand-in", "instructions_version": "s8-1w" if mode == "workflow" else "s4-1",
                                  "store_sha256": store_hash, "settings": {"ask_mode": mode}},
                provider_response=response, status="ok",
                failure=None, entries=entries, evidence=evidence, checked=check.check(reply, evidence), db=db,
                now=NOW, resolution=resolution())


def market_store(case):
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    root = Path(folder.name)
    path = seam_store(root)
    db = store.open_store(path)
    case.addCleanup(db.close)
    return root, db, store.fingerprint(path)


class MarketRecordTests(unittest.TestCase):
    def setUp(self):
        _, self.db, self.digest = market_store(self)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_trace_and_resolution(self):
        args = market_inputs(self.db, self.digest)
        trace = args["provider_response"]["workflow"]
        enough = trace["rounds"][0]["enough"]
        enough["verdict"] = "gather_more"
        enough["needs"][1]["next"] = {"action": "search", "value": "reserve demand"}
        trace.update(stopped="bounds", seconds=60.0)
        expected = deepcopy((args["resolution"], args["provider_response"]["workflow"]))
        built = record.build_record(**args)
        keys = list(built)
        self.assertEqual(len(keys), 27)
        self.assertEqual(keys[keys.index("scope") + 1:keys.index("scope") + 3], ["resolution", "workflow"])
        self.assertEqual((built["resolution"], built["workflow"]), expected)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_five_unavailable_sources(self):
        built = record.build_record(**market_inputs(self.db, self.digest))
        self.assertEqual(built["unavailable"], expected_rows())

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_unmet_fact_uses_its_served_status_once(self):
        args = market_inputs(self.db, self.digest)
        trace = args["provider_response"]["workflow"]
        trace["needs"]["items"].append(dict(id="n5", company="NVDA", kind="fact", metric="equity",
                                           topic=None, period=END))
        first = trace["rounds"][0]
        first["actions"].append(dict(need="n5", tool="get_facts", arguments=args["entries"][4]["arguments"], sequence=5))
        first["enough"]["needs"].append(dict(id="n5", state="not_met", next={"action": "give_up", "value": None}))
        trace["unmet"].append(dict(need="n5", ticker="NVDA", topic=None, metric="equity"))
        response = args["provider_response"]
        for matched in (True, False):
            with self.subTest(matched=matched):
                if not matched:
                    # D1 source 4 can still read the server's served status.
                    response["output"] = [item for item in response["output"] if item.get("id") != "provider-call-5"]
                self.assertEqual(record.build_record(**args)["unavailable"], expected_rows())

    def test_silent_model_passage_gap(self):
        built = record.build_record(**market_inputs(self.db, self.digest))
        self.assertEqual(built["reply"]["not_found"], [])
        self.assertEqual(built["not_found"], [code_gap("GOOGL")])

    def test_model_gaps_precede_distinct_code_gaps(self):
        model = [dict(subject="NVDA", reason="no evidence served"), dict(subject="GOOGL", reason="period not covered")]
        cited_wording = "Part of the question was not answered for this company from the filings searched."
        expected = [dict(model[0], wording=cited_wording, cited=True),
                    dict(model[1], wording="The filings in scope do not cover that period.")]
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                same = dict(subject="GOOGL", reason="no evidence served")
                items = model + ([same] if duplicate else [])
                built = record.build_record(**market_inputs(self.db, self.digest, model_gaps=items))
                self.assertEqual(built["reply"]["not_found"], items)
                self.assertEqual(built["not_found"], expected + [
                    dict(same, wording=cited_wording, cited=True) if duplicate else code_gap("GOOGL")])

    def test_company_on_every_quotation(self):
        args = market_inputs(self.db, self.digest, both_passages=True)
        built = record.build_record(**args)
        quotes = [(p["ref"], p["rendered"]["company"]) for section in built["sections"] for block in section["blocks"]
                  for p in block["parts"] if p.get("ref", "").startswith("S-")]
        nv, goog = [e["handles"][0] for e in args["entries"][:2]]
        self.assertEqual(quotes, [(nv, "NVDA"), (nv, "NVDA"), (goog, "GOOGL"), (nv, "NVDA")])
