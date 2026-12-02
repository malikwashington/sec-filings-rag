"""An independently assembled W9 response crosses the real receipt, check and record."""
import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from filingqa import canonical, check, facts, receipt, record, search, store
from filingqa.ledger import Ledger
from tests.seams.workflow_record.test_front_s8 import MODEL, NOW, SCOPE, TOPIC, make_market, message


class WorkflowBackTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path, _, _ = make_market(root)
        self.db = self.enterContext(closing(store.open_store(path)))
        ledger = Ledger(root / "ledger.sqlite")
        ledger.open_question("q-back", "fixture", SCOPE, 8, 24000, 60, NOW)
        digest = store.fingerprint(path)

        def served(tool, args, items):
            call_id, _ = ledger.admit("fixture", tool, args, NOW)
            payload = canonical(dict(v=1, call_id=call_id, tool=tool, items=items, left_out=None))
            ledger.record(call_id, "served", payload, [i["handle"] for i in items], digest, NOW)
            return dict(type="mcp_call", name=tool, arguments=canonical(args).decode(), status="completed",
                        server_label="filings", id=f"mcp_{call_id}", output=payload.decode(), error=None)

        passages = search.search_text(self.db, TOPIC, ["ALP"], SCOPE.forms, k=20, snippet_chars=1200)
        self.selected, self.unselected = passages[1:3]
        self.fact = facts.get_facts(self.db, ["ALP"], "revenue", "year", "2026-01-25", SCOPE.forms)[0]
        search_args = dict(query=TOPIC, tickers=["ALP"], k=20, chars=1200)
        served("search_text", search_args, passages)
        fact_args = dict(tickers=["ALP"], metric="revenue", span="year", period_end="2026-01-25")
        fact = served("get_facts", fact_args, [self.fact])
        selection = [self.selected["handle"]]
        select = served("select_evidence", {"handles": selection}, [self.selected])
        ledger.close("q-back", NOW)
        self.entries = ledger.entries("q-back")
        needs = [dict(id="n1", company="ALP", kind="passage", topic=TOPIC, metric=None, period=None),
                 dict(id="n2", company="ALP", kind="fact", topic=None, metric="revenue", period="2026-01-25")]
        grades = [dict(handle=p["handle"], grade="answers" if p == self.selected else "not relevant")
                  for p in passages]
        usage = {"input_tokens": 12, "output_tokens": 3}
        judged = dict(ticker="ALP", sequence=1, batch=1, model=MODEL, rubric="judge-1",
                      status="scored", none_answer=False, grades=grades, forward=selection, usage=usage)
        enough = dict(status="scored", needs=[dict(id=n["id"], state="met", next=None) for n in needs],
                      verdict="enough", dropped=[], usage=usage)
        self.trace = dict(v=1, scope=dict(tickers=["ALP"], how="resolved", candidates=[]),
                          settings=dict(needs_model=MODEL, judge_model=MODEL, enough_model=MODEL,
                                        rubrics={s: s + "-1" for s in ("needs", "judge", "enough")},
                                        candidates=20, bounds=dict(rounds=2, companies=8, per_company=6,
                                                                   cost_usd="0.75", seconds=60)),
                          needs=dict(status="scored", items=needs, dropped=[], proposed={}, usage=usage),
                          rounds=[dict(n=1, actions=[dict(sequence=1, need="n1", tool="search_text",
                                                         arguments=search_args),
                                                    dict(sequence=2, need="n2", tool="get_facts",
                                                         arguments=fact_args)], judged=[judged], enough=enough)],
                          selected=[dict(ticker="ALP", sequence=3, handles=selection)],
                          stopped="enough", unmet=[], cost_usd="0.0003", seconds=0.12)
        self.response = dict(output=[fact, select, message([*selection, self.fact["handle"]])],
                             usage={"input_tokens": 29, "output_tokens": 8}, workflow=copy.deepcopy(self.trace))

    def build(self, **options):
        evidence = receipt.served_evidence(self.response, self.entries)
        checked = check.check(record.extract_reply(self.response), evidence)
        built = record.build_record("What drove wafer demand and revenue at Alpine?", "q-back",
                                    SCOPE, {}, self.response, "ok", None,
                                    self.entries, evidence, checked, self.db, NOW, **options)
        return evidence, built

    def test_only_returned_selection_and_facts_match(self):
        """DELIBERATE PIN. The shared passage handle does not match the original gather call."""
        evidence, built = self.build()
        self.assertEqual(evidence, {item["handle"]: item for item in (self.selected, self.fact)})
        self.assertEqual([e["tool"] for e in built["ledger"]], ["search_text", "get_facts", "select_evidence"])
        for entry in built["ledger"]:
            self.assertIs(entry["matched"], entry["tool"] in ("get_facts", "select_evidence"))
        self.assertEqual(built["outcome"], "answered")
        refs = [p["ref"] for b in built["sections"][0]["blocks"] for p in b["parts"]]
        self.assertEqual(refs, [self.selected["handle"], self.fact["handle"]])

    def test_selection_requires_a_completed_call_and_matching_served_receipt(self):
        """DELIBERATE PIN. Trace selection cannot vouch for a missing or altered receipt."""
        original_response, original_entries = self.response, self.entries
        payload = json.loads(original_response["output"][1]["output"])
        rewritten = copy.deepcopy(payload)
        rewritten["items"][0]["text"] = "The filing says something else."
        payload["items"] = [self.unselected]
        for label, output_patch, entry_patch in [
            ("substituted passage", {"output": canonical(payload).decode()}, {}),
            ("same handle, changed text", {"output": canonical(rewritten).decode()}, {}),
            ("different call", {}, {"call_id": "different"}),
            ("not served", {}, {"disposition": "refused"}),
            ("incomplete", {"status": "in_progress"}, {}),
            ("error", {"error": {"code": "refused"}}, {}),
        ]:
            with self.subTest(label=label):
                self.response, self.entries = copy.deepcopy(original_response), copy.deepcopy(original_entries)
                self.response["output"][1].update(output_patch)
                self.entries[2].update(entry_patch)
                evidence, built = self.build()
                self.assertEqual(evidence, {self.fact["handle"]: self.fact})
                self.assertEqual([e["matched"] for e in built["ledger"]], [False, True, False])
                self.assertEqual(built["outcome"], "partial")
                self.assertEqual(len(built["rejected"]), 1)
                rejected = built["rejected"][0]
                self.assertEqual((rejected["reason"], rejected["parts"]),
                                 ("unknown_reference", [{"ref": self.selected["handle"]}]))
                kept = [part["ref"] for s in built["sections"] for b in s["blocks"] for part in b["parts"]]
                self.assertEqual(kept, [self.fact["handle"]])

    def test_workflow_is_copied_and_tokens_belong_to_the_answer(self):
        _, built = self.build()
        self.assertEqual(built["workflow"], self.trace)
        self.assertEqual(built["tokens"], self.response["usage"])
        self.assertIsNone(built["resolution"])

    def test_plain_response_has_null_workflow_with_resolution(self):
        fact_call = self.response["output"][0]
        self.response = dict(output=[fact_call, message([self.fact["handle"]])])
        self.entries = self.entries[:2]
        resolution = dict(v=1, companies=[], sectors=[], not_in_corpus=[], table_sha256="a" * 64)
        for fields in ({}, {"workflow": []}, {"workflow": "enough"}):
            with self.subTest(fields=fields):
                self.response.update(fields)
                _, built = self.build(resolution=resolution)
                self.assertIsNone(built["workflow"])
