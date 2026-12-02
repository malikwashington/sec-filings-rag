# The scripted s8f tool returned every item and hid production truncation. Replace only
# standin.run_calls' network transport: dispatch to tools.call with the company table and
# default item/character limits for get_facts, then wrap tools.payload as standin does.
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filingqa import canonical, companies, retrieve_first as rf, standin, store, tools
from tests.support.s1 import make_corpus, make_extraction, make_filing


# Run 6 membership, with synthetic latest revenues in descending order.
PHARMA = "MRK JNJ PFE ABBV AMGN BMY LLY GILD VRTX REGN ZTS VTRS BIIB INCY MRNA".split()
SEMIS = "NVDA INTC AVGO QCOM MU TXN ADI NXPI MCHP MRVL ON MPWR SWKS FSLR AMD".split()
NUMBERED = [f"C{i:02}" for i in range(1, 61)]
LATEST = "2025-12-31"


def annual_history(value):
    return [("2021-12-31", "100000"), ("2024-12-31", "1"), (LATEST, str(value))]


def row(ticker, revenue=None, end=None):
    return {"ticker": ticker, "revenue": revenue, "period_end": end}


def sizing_action(tickers):
    return {"need": None, "tool": "get_facts",
            "arguments": {"tickers": tickers, "metric": "revenue", "span": "year"}}


class SectorRevenueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        histories = {t: annual_history(i) for i, t in enumerate(NUMBERED, 1)}
        for sector in (PHARMA, SEMIS):
            for i, ticker in enumerate(reversed(sector), 1):
                histories[ticker] = annual_history(i)
        histories.update({
            # Float rounds these to a tie and would put JNJ first alphabetically.
            "MRK": annual_history("9007199254740992.01"),
            "JNJ": annual_history("9007199254740992.00"),
            "AMD": [("2021-12-31", "999999")],
            "OLD": [("2022-12-31", "80000")],
            "EDGE": [("2023-12-31", "70000")],
            "DAY": [("2023-12-30", "90000")],
            "PAST": [("2015-12-31", "12")],
            "LONG": [(f"{year}-12-31", str(year)) for year in range(2010, 2026)],
            "EMPTY": [(LATEST, None)],
        })
        filings = []
        for cik, (ticker, history) in enumerate(histories.items(), 1):
            for end, value in history:
                year = end[:4]
                extraction, page = make_extraction(
                    values=(value or "1",), prior_values=(), period_start=year + "-01-01",
                    period_end=end, name="us-gaap:Assets" if value is None else "us-gaap:Revenues",
                    hidden=False, prose_text="Annual results.",
                )
                filings.append(make_filing(
                    f"{cik:010d}-{year[-2:]}-000001", ticker=ticker, registrant=ticker,
                    period_end=end, filed=f"{int(year) + 1}-02-01", extraction=extraction, page=page,
                ))
        corpus = make_corpus(folder, filings)
        path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, corpus.accessions)
        cls.db = store.open_store(path)
        cls.addClassCleanup(cls.db.close)
        cls.table = companies.Table(tuple({"tickers": [t], "name": t} for t in histories),
                                    {"names": {}}, frozenset(histories), "fixture")

    def setUp(self):
        self.actions = []
        self.outputs = []
        self.state = rf.new_state("Which companies are largest?", [], ["10-K"])

    def rank(self, members, limit=8, refused=None):
        # Restrict just one ticker to obtain a real out_of_scope tool error mid-run.
        scope = tools.Scope(tuple(t for t in members if t != refused), ("10-K",))

        def run_calls(tool, actions):
            label = tool["server_label"]
            results = [{"type": "mcp_list_tools", "id": "list", "server_label": label,
                        "tools": [{"name": "get_facts", "description": "Annual financial facts",
                                   "input_schema": {"type": "object"}}], "error": None}]
            for action in actions:
                self.actions.append(action.copy())
                name, args = action["tool"], action["arguments"]
                call_id = f"call-{len(self.actions)}"
                try:
                    result = tools.call(self.db, scope, name, args, call_id, companies=self.table)
                    output = tools.payload(call_id, name, result).decode()
                    error = None
                except tools.ToolError as exc:
                    output, error = None, {"code": exc.code, "message": exc.message}
                self.outputs.append(output)
                results.append({"type": "mcp_call", "id": call_id, "server_label": label,
                                "status": "failed" if error else "completed", "name": name,
                                "arguments": canonical(args).decode(), "output": output, "error": error})
            return results

        with patch.object(standin, "run_calls", run_calls):
            return rf.largest_by_revenue(self.state, {"server_label": "filings"}, members, limit)

    def check_member_calls(self, n):
        # Interleave tickers to distinguish member order from either sorting order.
        members = NUMBERED[1:n:2] + NUMBERED[:n:2]
        largest = self.rank(members)
        self.assertEqual(len(self.actions), n)
        self.assertEqual(self.actions, [sizing_action([t]) for t in members])
        self.assertEqual(self.state["rounds"][0]["actions"],
                         [dict(a, sequence=i) for i, a in enumerate(self.actions, 1)])
        self.assertEqual(self.state["_tool_usage"], {"calls": n, "chars": sum(map(len, self.outputs))})
        ranked = [row(NUMBERED[i - 1], str(i), LATEST) for i in range(n, 0, -1)]
        self.assertEqual(largest, {"measure": "revenue", "of": n, "kept": ranked[:8],
                                   "dropped": ranked[8:], "missing": []})

    def test_eight_members_eight_calls(self):
        self.check_member_calls(8)

    def test_twenty_members_twenty_calls(self):
        self.check_member_calls(20)

    def test_sixty_members_sixty_calls(self):
        self.check_member_calls(60)

    def test_highest_revenues_are_beyond_the_batched_payload(self):
        members = NUMBERED[:15]
        batch = tools.call(self.db, tools.Scope(tuple(members), ("10-K",)), "get_facts",
                           sizing_action(members)["arguments"], "old-batch", companies=self.table)
        # Reproduce the old request on this very store: only C01..C04 fit, C15 is invisible.
        self.assertEqual(len(batch["items"]), 10)
        self.assertEqual(batch["left_out"]["items"], 35)
        self.assertEqual({i["ticker"] for i in batch["items"]}, set(members[:4]))
        self.assertEqual([r["ticker"] for r in self.rank(members)["kept"]], members[::-1][:8])

    def test_pharma_keeps_pfe_and_mrk_ahead_of_incy_and_biib(self):
        largest = self.rank(sorted(PHARMA))
        self.assertEqual([r["ticker"] for r in largest["kept"]], PHARMA[:8])
        self.assertEqual([r["ticker"] for r in largest["dropped"]], PHARMA[8:])

    def test_semis_keep_nvda_qcom_and_txn_ahead_of_fslr(self):
        largest = self.rank(sorted(SEMIS))
        self.assertEqual([r["ticker"] for r in largest["kept"]], SEMIS[:8])
        self.assertEqual([r["ticker"] for r in largest["dropped"]], SEMIS[8:])
        self.assertEqual(largest.get("missing"), [{"ticker": "AMD", "why": "stale"}])

    def test_two_year_anniversary_is_measured_and_one_day_earlier_is_stale(self):
        largest = self.rank(["OLD", "EMPTY", "EDGE", "DAY", "C01"], limit=3)
        self.assertEqual(largest, {
            "measure": "revenue", "of": 5,
            "kept": [row("EDGE", "70000", "2023-12-31"), row("C01", "1", LATEST), row("DAY")],
            "dropped": [row("EMPTY"), row("OLD")],
            "missing": [{"ticker": "DAY", "why": "stale"}, {"ticker": "EMPTY", "why": "no_value"},
                        {"ticker": "OLD", "why": "stale"}],
        })

    def test_truncated_history_is_missing_even_when_ten_values_are_returned(self):
        largest = self.rank(["LONG"], limit=1)
        payload = json.loads(self.outputs[0])
        self.assertEqual([i["period_end"] for i in payload["items"]],
                         [f"{year}-12-31" for year in range(2010, 2020)])
        self.assertEqual(payload["left_out"]["items"], 6)
        self.assertEqual(largest, {"measure": "revenue", "of": 1, "kept": [row("LONG")],
                                   "dropped": [], "missing": [{"ticker": "LONG", "why": "truncated"}]})

    def test_only_measured_members_set_the_stale_cutoff(self):
        largest = self.rank(["LONG", "PAST"], limit=1)
        self.assertEqual(largest, {
            "measure": "revenue", "of": 2, "kept": [row("PAST", "12", "2015-12-31")],
            "dropped": [row("LONG")], "missing": [{"ticker": "LONG", "why": "truncated"}],
        })

    def test_one_tool_error_preserves_stop_and_later_measurements(self):
        largest = self.rank(["C02", "C01", "C03"], limit=2, refused="C01")
        self.assertEqual(largest, {"measure": "revenue", "of": 3,
                                   "kept": [row("C03", "3", LATEST), row("C02", "2", LATEST)],
                                   "dropped": [row("C01")], "missing": [{"ticker": "C01", "why": "tool_error"}]})
        self.assertEqual(self.state["stop"], {
            "step": "candidates", "cause": "tool_error", "tool": "get_facts", "sequence": 2,
            "calls": 1, "chars": 0, "limits": {},
            "detail": "The candidate search failed: out_of_scope.", "answer_sent": False,
        })
        self.assertEqual(self.state["_tool_usage"], {"calls": 3, "chars": sum(len(s or "") for s in self.outputs)})
