"""No producer objects cross the seam. Node reads the bytes of the saved record."""
import json
import unittest

from filingqa import record
from tests.seams.record_report.test_back_s6 import render as render_lineage
from tests.seams.record_report.test_back_s8 import (
    NODE, answer_digest, assert_groups, assert_passage_item, assert_unavailable_table, render,
)
from tests.seams.record_report.test_front_s8 import market_inputs, market_store


@unittest.skipUnless(NODE, "record/report crossing needs Node.js")
class SavedMarketReportTests(unittest.TestCase):
    @unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")
    def test_saved_record_groups_each_claim_and_gap_once(self):
        root, db, digest = market_store(self)
        for active, missing, comparison in (("NVDA", "GOOGL", True), ("GOOGL", "NVDA", True),
                                            ("NVDA", "GOOGL", False)):
            with self.subTest(quotation_company=active, comparison=comparison):
                built = record.build_record(**market_inputs(db, digest, active=active, comparison=comparison))
                saved = record.write_record(built, root / "records")
                serialized = saved.read_bytes()
                html = render(serialized)
                assert_groups(self, html, json.loads(serialized), comparison, active)
                assert_unavailable_table(self, html, missing)
                assert_passage_item(self, html, missing)

    @unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")
    def test_only_selected_passages_reach_lineage(self):
        root, db, digest = market_store(self)
        args = market_inputs(db, digest, both_passages=True, cite_unselected=True)
        gather_nv, gather_goog = args["entries"][:2]
        nv, unselected = gather_nv["handles"]
        goog, = gather_goog["handles"]
        saved = record.write_record(record.build_record(**args), root / "records").read_bytes()
        data = json.loads(saved)
        gathers = [e for e in data["ledger"] if e["tool"] == "search_text"]
        self.assertEqual([(e["sequence"], e["matched"]) for e in gathers], [(1, False), (2, False)])
        selections = [e for e in data["ledger"] if e["tool"] == "select_evidence"]
        self.assertEqual([(e["handles"], e["matched"]) for e in selections], [([nv], True), ([goog], True)])
        rejected, = data["rejected"]
        self.assertEqual((rejected["reason"], rejected["parts"]), ("unknown_reference", [{"ref": unselected}]))
        rows = [r for r in render_lineage(saved)["rows"] if r["kind"] == "text"]
        self.assertEqual([(r["handle"], r["call_tool"], r["call_sequence"]) for r in rows],
                         [(nv, "select_evidence", 7), (nv, "select_evidence", 7),
                          (goog, "select_evidence", 8), (nv, "select_evidence", 7)])
        assert_groups(self, render(saved), data, other_relevant=1)

    @unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")
    def test_saved_loop_answer_uses_cited_company_count(self):
        root, db, digest = market_store(self)
        for comparison in (True, False):
            with self.subTest(comparison=comparison):
                args = market_inputs(db, digest, comparison=comparison, mode="loop")
                saved = record.write_record(record.build_record(**args), root / "records").read_bytes()
                data = json.loads(saved)
                self.assertIsNone(data["workflow"])
                html = render(saved)
                if comparison:
                    assert_groups(self, html, data)
                else:
                    self.assertEqual(answer_digest(html),
                                     "da865b2a8324e6c7a99a4be3776d1773d6c4ab033a85e1ad04b9a92eef87e766")
