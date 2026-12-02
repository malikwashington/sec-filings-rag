"""Run the complete workflow → ask → receipt/check → persisted record path."""
import unittest
import json
import sqlite3
from contextlib import closing

from filingqa import ask, retrieve_first
from tests.seams.workflow_record.test_front_s8 import (
    MarketCase, NAMES, NOW, QUESTION, RATINGS, RETRY, RETRY_MARKERS, SCOPE, SECTOR, TOKEN, URL, need, state,
)


def refs_in(record):
    return [p["ref"] for section in record["sections"] for block in section["blocks"]
            for p in block["parts"] if "ref" in p]


class WorkflowRecordTests(MarketCase):
    def assert_answer_blocks(self, entries, missing):
        # Both forms are always in scope now, whatever the page asked for. The shared check
        # still expects the old one-form line, so state the new line and hand it the old one.
        sent = self.answer.inputs[0]
        self.assertIn("\nForms in scope: 10-K, 10-Q.", sent["input"])
        sent["input"] = sent["input"].replace("Forms in scope: 10-K, 10-Q.", "Forms in scope: 10-K.", 1)
        # The fixture store has revenue and no other key figure, and each company is asked for all five.
        key_gaps = [f"{t}: {m}" for t in NAMES for m in retrieve_first.KEY_METRICS[1:]]
        super().assert_answer_blocks(entries, [*missing, *key_gaps])

    def ask_market(self):
        records = self.root / "records"
        result = ask.ask(QUESTION, SCOPE, "market", self.provider, self.path, self.ledger, records,
                         URL, TOKEN, self.settings, now=lambda: NOW)
        self.assertEqual(result["status"], "ok", result.get("failure"))
        self.assertEqual(result, json.loads((records / (result["question_id"] + ".json")).read_text()))
        return result

    def test_selected_claims_resolution_and_one_answer_survive_ask(self):
        result = self.ask_market()
        self.assertEqual((result["provider_calls"], self.answer.calls), (1, 1))
        self.assertEqual(result["outcome"], "answered")
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["tokens"], self.answer.usage)
        with closing(sqlite3.connect(self.ledger.path)) as db:
            cap, = db.execute("SELECT per_call FROM questions WHERE question_id=?", (result["question_id"],)).fetchone()
        self.assertEqual(cap, 32000)
        resolution = result["resolution"]
        self.assertIsInstance(resolution, dict)
        self.assertEqual(len(resolution["sectors"]), 1)
        sector, = resolution["sectors"]
        self.assertEqual((sector["label"], sector["text"]), (SECTOR, "chipmakers"))
        self.assertCountEqual(sector["tickers"], NAMES)
        self.assertEqual(resolution["table_sha256"], self.table.sha256)
        trace = result["workflow"]
        self.assertCountEqual(trace["scope"]["tickers"], NAMES)
        self.assertEqual(trace["stopped"], "enough")
        self.assertCountEqual([(r["ticker"], r["handles"]) for r in trace["selected"]], self.forward.items())
        self.assertCountEqual([(p["ref"], p["rendered"]["company"]) for s in result["sections"]
                               for b in s["blocks"] for p in b["parts"]],
                              [(h, ticker) for ticker, handles in self.forward.items() for h in handles])
        for e in result["ledger"]:
            self.assertIs(e["matched"], e["tool"] in ("select_evidence", "get_facts"))

    def test_gathered_but_unselected_claim_is_rejected(self):
        bad = self.withheld["BIR"]
        self.answer.extra_ref = bad
        result = self.ask_market()
        gathers = [e for e in result["ledger"] if e["tool"] == "search_text" and bad in e["handles"]]
        self.assertTrue(gathers)
        self.assertTrue(all(e["disposition"] == "served" and e["matched"] is False for e in gathers))
        self.assertTrue(all(bad not in row["handles"] for row in result["workflow"]["selected"]))
        self.assertEqual(result["outcome"], "partial")
        rejected, = result["rejected"]
        self.assertEqual((rejected["reason"], rejected["parts"]), ("unknown_reference", [{"ref": bad}]))
        self.assertEqual(result["reply"]["sections"][0]["blocks"][rejected["block"]]["parts"], [{"ref": bad}])
        self.assertCountEqual(refs_in(result), [h for handles in self.forward.values() for h in handles])
        self.assertEqual((result["provider_calls"], self.answer.calls), (1, 1))

    def test_cannot_answer_carries_both_unmet_needs_to_the_saved_record(self):
        topic = "lithography shortages"
        self.helpers.needs = [need("n1", "ALP"), need("n2", "BIR", topic), need("n3", "BIR", metric="capex")]
        self.helpers.verdicts = [dict(verdict="cannot_answer",
                                      needs=[state("n1"), state("n2", False), state("n3", False)])]
        result = self.ask_market()
        trace = result["workflow"]
        only_round, = trace["rounds"]
        self.assertEqual((only_round["enough"]["verdict"], trace["stopped"]), ("cannot_answer", "cannot_answer"))
        self.assertCountEqual([u for u in trace["unmet"] if not u["need"].startswith("k")],
                              [dict(need="n2", ticker="BIR", topic=topic, metric=None),
                               dict(need="n3", ticker="BIR", topic=None, metric="capex")])
        entries = self.ledger.entries(result["question_id"])
        self.assert_answer_blocks(entries, ["BIR: " + topic, "BIR: capex"])
        self.assertEqual(result["reply"]["not_found"], [])
        self.assertEqual(result["not_found"], [dict(reason="no evidence served", subject="BIR", need=topic,
                                                    wording="No evidence was found for this.")])
        fact, = [e for e in entries if e["tool"] == "get_facts" and e["arguments"]["metric"] == "capex"]
        self.assertEqual(json.loads(fact["payload"])["items"], [])
        self.assertEqual([u for u in result["unavailable"] if u["metric"] == "capex"], [dict(ticker="BIR", metric="capex", span="year", period_end=None,
                                                      status="not found in the filings searched", sequence=fact["sequence"])])

    def test_two_rounds_share_one_six_passage_selection(self):
        self.helpers.needs = [need("n1", "ALP"), need("n2", "BIR", metric="revenue")]
        self.helpers.ratings = tuple((m, "related") for m, _ in RATINGS[:4]) + tuple(
            (m, "answers") for m in RETRY_MARKERS)
        self.helpers.verdicts = [dict(verdict="gather_more", needs=[state("n1", False, RETRY), state("n2")]),
                                 dict(verdict="enough", needs=[state("n1"), state("n2")])]
        result = self.ask_market()
        trace = result["workflow"]
        first, second = trace["rounds"]
        relevant = []
        for rnd in (first, second):
            batch, = rnd["judged"]
            relevant.append({g["handle"] for g in batch["grades"] if g["grade"] in ("related", "answers")})
        self.assertEqual([len(h) for h in relevant], [4, 4])
        self.assertTrue(relevant[0].isdisjoint(relevant[1]))
        row, = trace["selected"]
        handles = row["handles"]
        self.assertEqual((row["ticker"], len(handles), len(set(handles))), ("ALP", 6, 6))
        self.assertEqual(set(handles[:4]), relevant[1])  # Four new answers outrank first-round related items.
        self.assertLessEqual(set(handles[4:]), relevant[0])
        entries = self.ledger.entries(result["question_id"])
        selection, = [e for e in entries if e["tool"] == "select_evidence"]
        self.assertEqual((selection["sequence"], selection["arguments"], selection["handles"]),
                         (row["sequence"], {"handles": handles}, handles))
        self.assertEqual([p["handle"] for p in json.loads(selection["payload"])["items"]], handles)
        self.assert_answer_blocks(entries, [])
        self.assertCountEqual(refs_in(result), handles)
