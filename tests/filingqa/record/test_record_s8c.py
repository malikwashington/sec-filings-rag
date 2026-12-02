"""RD17 (N2, M4): reword a model gap beside a kept citation for the same company."""
import unittest
from copy import deepcopy

from filingqa import facts, search
from tests.filingqa.record import test_record_s4 as s4
from tests.filingqa.record import test_record_s8 as s8


NO_EVIDENCE = "no evidence served"
PARTIAL_WORDING = "Part of the question was not answered for this company from the filings searched."


def model_item(subject, reason=NO_EVIDENCE):
    return {"reason": reason, "subject": subject}


def selection(quote, sequence=1):
    return s4.ledger_entry([quote], sequence=sequence, tool="select_evidence",
                           arguments={"handles": [quote["handle"]]})


class RecordCase(s4.ComputedCase):
    def setUp(self):
        super().setUp()
        amd = s4.nvidia(["A turbine exhibit is attached."], accession="0000002488-26-000001")
        amd.update(ticker="AMD", registrant="Advanced Micro Devices, Inc.")
        self.db = self.load(passages=True, later_filing=amd)

    def quote(self):
        item, = search.search_text(self.db, "turbine", ["AMD"], ["10-K"], k=1)
        return item

    def fact(self):
        item, = facts.get_facts(self.db, ["NVDA"], "revenue", "year", s4.CURRENT[1], ["10-K"])
        return item

    def record_for(self, reply, *entries, trace=None, failed=False):
        response = s4.provider_response(reply, entries)
        if trace is not None:
            response["workflow"] = trace
        return s8.build(response, entries=entries, reply=reply, db=self.db, failed=failed)


class CitedModelItemTests(RecordCase):
    def assert_reworded(self, item, entry, ticker, kind, *, uncited=None, trace=None):
        reply = s4.reply_of(s4.claim({"text": "The filing reports "}, {"ref": item["handle"]}))
        expected = deepcopy(self.record_for(reply, entry, trace=trace))
        self.assertEqual(set(expected), s4.ROOT_KEYS)
        rendered = expected["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual((rendered["company"], rendered["kind"]), (ticker, kind))

        reply["not_found"] = [model_item(ticker)]
        expected["not_found"] = [{**model_item(ticker), "wording": PARTIAL_WORDING, "cited": True}]
        if uncited is not None:
            reply["not_found"].append(model_item(uncited))
            expected["not_found"].append({**model_item(uncited), "wording": s8.NO_EVIDENCE})
        expected["reply"] = deepcopy(reply)
        expected["outcome"] = "partial"
        actual = self.record_for(reply, entry, trace=trace)
        self.assertEqual(actual["not_found"], expected["not_found"])
        self.assertEqual(actual, expected)
        self.assertIs(actual["not_found"][0]["cited"], True)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_quotation(self):
        # RD16 takes the quotation's company from its filing, even with a stale served ticker.
        item = {**self.quote(), "ticker": "NVDA"}
        self.assert_reworded(item, selection(item), "AMD", "text", uncited="NVDA",
                             trace=s8.workflow(unmet=[]))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_fact(self):
        item = self.fact()
        self.assert_reworded(item, s4.ledger_entry([item], tool="get_facts"), "NVDA", "fact")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_computed_figure(self):
        item = self.ebitda(self.db)
        self.assert_reworded(item, s4.ledger_entry([item], tool="get_facts"), "NVDA", "calc")

    def test_both_companies_in_one_comparison(self):
        fact, quote = self.fact(), self.quote()
        comparison = s4.claim({"ref": fact["handle"]}, {"text": " compared with "}, {"ref": quote["handle"]})
        reply = {"sections": [{"kind": "comparison", "blocks": [comparison]}],
                 "not_found": [model_item("AMD"), model_item("NVDA")]}
        built = self.record_for(reply, s4.ledger_entry([fact]), selection(quote, sequence=2))
        self.assertEqual(built["not_found"], [
            {**model_item(ticker), "wording": PARTIAL_WORDING, "cited": True}
            for ticker in ("AMD", "NVDA")
        ])
        self.assertEqual(built["outcome"], "partial")

    def test_reworded_model_item_and_distinct_code_gap(self):
        fact, quote = self.fact(), self.quote()
        nvda = s4.claim({"ref": fact["handle"]})
        amd = s4.claim({"ref": quote["handle"]})
        reply = s4.reply_of(nvda)
        reply["sections"].append({"kind": "discussion", "blocks": [nvda, amd]})
        reply["not_found"] = [model_item("AMD")]
        duplicate = s8.passage_need("n1", "AMD", "export licences")
        distinct = s8.passage_need("n2", "NVDA", "product outlook")
        trace = s8.workflow(items=[duplicate, distinct], unmet=[s8.gap(duplicate), s8.gap(distinct)])
        built = self.record_for(reply, s4.ledger_entry([fact]), selection(quote, sequence=2), trace=trace)
        self.assertEqual(built["not_found"], [
            {**model_item("AMD"), "wording": PARTIAL_WORDING, "cited": True},
            {**model_item("NVDA"), "wording": s8.NO_EVIDENCE, "need": "product outlook"},
        ])
        self.assertEqual(built["outcome"], "partial")


class UnchangedItemTests(RecordCase):
    def test_rejected_claim(self):
        """DELIBERATE PIN. Served evidence used only by a rejected claim does not count."""
        item = self.quote()
        parts = [{"text": "There were 7 exceptions. "}, {"ref": item["handle"]}]
        reply = s4.reply_of(s4.claim(*parts))
        reply["not_found"] = [model_item("AMD")]
        built = self.record_for(reply, selection(item))
        self.assertEqual(built["rejected"], [
            {"section": 0, "block": 0, "reason": "literal_number", "parts": parts, "matched": ["7"]}
        ])
        self.assertEqual(built["sections"], [])
        self.assertEqual(built["not_found"], [{**model_item("AMD"), "wording": s8.NO_EVIDENCE}])
        self.assertEqual(built["outcome"], "not_found")

    def test_served_but_uncited_company(self):
        """DELIBERATE PIN. A kept citation to AMD has no effect on NVDA's model item."""
        quote = self.quote()
        reply = s4.reply_of(s4.claim({"ref": quote["handle"]}))
        reply["not_found"] = [model_item("NVDA")]
        built = self.record_for(reply, s4.ledger_entry([self.fact()]), selection(quote, sequence=2))
        self.assertEqual(built["not_found"], [{**model_item("NVDA"), "wording": s8.NO_EVIDENCE}])
        self.assertEqual(built["outcome"], "partial")

    def test_rejected_company_beside_kept_claim(self):
        """DELIBERATE PIN. Keeping the NVDA fact does not make a rejected AMD quotation count."""
        fact, quote = self.fact(), self.quote()
        rejected_parts = [{"text": "There were 7 exceptions. "}, {"ref": quote["handle"]}]
        reply = s4.reply_of(s4.claim({"ref": fact["handle"]}), s4.claim(*rejected_parts))
        reply["not_found"] = [model_item("AMD")]
        built = self.record_for(reply, s4.ledger_entry([fact]), selection(quote, sequence=2))
        kept_block, = built["sections"][0]["blocks"]
        self.assertEqual(kept_block["parts"][0]["rendered"]["company"], "NVDA")
        self.assertEqual(built["rejected"], [
            {"section": 0, "block": 1, "reason": "literal_number", "parts": rejected_parts, "matched": ["7"]}
        ])
        self.assertEqual(built["not_found"], [{**model_item("AMD"), "wording": s8.NO_EVIDENCE}])
        self.assertEqual(built["outcome"], "partial")

    def test_cited_filing_accession(self):
        """DELIBERATE PIN. A cited filing's accession is a valid subject distinct from its company."""
        quote = self.quote()
        reply = s4.reply_of(s4.claim({"ref": quote["handle"]}))
        item = model_item(quote["accession"])
        reply["not_found"] = [item]
        built = self.record_for(reply, selection(quote))
        rendered = built["sections"][0]["blocks"][0]["parts"][0]["rendered"]
        self.assertEqual((rendered["accession"], rendered["company"]), (quote["accession"], "AMD"))
        self.assertEqual(built["not_found"], [{**item, "wording": s8.NO_EVIDENCE}])
        self.assertEqual(built["outcome"], "partial")

    def test_other_reasons(self):
        """DELIBERATE PIN. The other three reasons keep their wording and three keys."""
        reasons = {
            "company not in corpus": "That company is not in the filings available.",
            "period not covered": "The filings in scope do not cover that period.",
            "metric not available": "That measure is not available from these filings.",
        }
        item = self.fact()
        reply = s4.reply_of(s4.claim({"ref": item["handle"]}))
        reply["not_found"] = [model_item("NVDA", reason) for reason in reasons]
        built = self.record_for(reply, s4.ledger_entry([item]))
        self.assertEqual(built["not_found"], [
            {**model_item("NVDA", reason), "wording": wording} for reason, wording in reasons.items()
        ])
        self.assertEqual(built["outcome"], "partial")

    def test_code_made_item(self):
        """DELIBERATE PIN. An unmet need keeps the RD15 row even for a cited company."""
        item = self.quote()
        reply = s4.reply_of(s4.claim({"ref": item["handle"]}))
        need = s8.passage_need("n2", "AMD", "export licences")
        trace = s8.workflow(items=[need], unmet=[s8.gap(need)])
        built = self.record_for(reply, selection(item), trace=trace)
        self.assertEqual(built["not_found"], [
            {**model_item("AMD"), "wording": s8.NO_EVIDENCE, "need": "export licences"}
        ])
        self.assertEqual(built["reply"]["not_found"], [])
        self.assertEqual(built["outcome"], "partial")

    def test_failed_record(self):
        """DELIBERATE PIN. A failed record preserves the raw reply and has no answer rows."""
        item = self.fact()
        entry = s4.ledger_entry([item])
        reply = s4.reply_of(s4.claim({"ref": item["handle"]}))
        expected = self.record_for(reply, entry, failed=True)
        reply["not_found"] = [model_item("NVDA")]
        expected["reply"] = deepcopy(reply)
        built = self.record_for(reply, entry, failed=True)
        self.assertEqual(built, expected)
        self.assertEqual((built["status"], built["failure"]), ("failed", "schema_mismatch"))
        self.assertEqual((built["sections"], built["rejected"], built["not_found"], built["outcome"]),
                         ([], [], [], None))
