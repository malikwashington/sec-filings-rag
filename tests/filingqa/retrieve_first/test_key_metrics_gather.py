"""RF43. Standard facts have their own round-one allowance."""
import json
import unittest

from filingqa import retrieve_first as rf
from tests.filingqa.retrieve_first import test_workflow_s8 as s8
from tests.filingqa.retrieve_first import test_workflow_s8c as s8c


METRICS = ("revenue", "net_income", "ebitda", "ebitda_margin", "operating_margin")


class GatherAllowanceTests(unittest.TestCase):
    def test_standard_needs_preserve_each_companys_ordinary_allowance(self):
        tickers = ["ZX", "YX"]
        state = rf.new_state("What risks apply?", tickers, s8.FORMS)
        standard = []
        for index, metric in enumerate(METRICS, 1):
            kind = "fact" if metric in ("revenue", "net_income") else "calculated"
            standard.append(dict(id=f"k{index}", company="each", kind=kind, metric=metric,
                                 topic=None, period=None, standard=True))
        # ZX exhausts its four ordinary slots. YX still has room for the shared fifth passage.
        ordinary = [s8.need(i, company="ZX", topic=f"risk {i}") for i in range(1, 5)]
        shared = s8.need(5, topic="shared risk")
        needs = {"status": "code", "items": [standard[0], *ordinary, *standard[1:], shared]}
        actions = rf.gather_actions(state, needs, {"question": "What risks apply?"}, None,
                                    rf.Bounds(needs_per_company=4))
        self.assertCountEqual([(a["need"], a["tool"], a["arguments"]["tickers"]) for a in actions],
                              [(n["id"], "get_facts", [t]) for n in standard for t in tickers]
                              + [(n["id"], "search_text", ["ZX"]) for n in ordinary]
                              + [(shared["id"], "search_text", ["YX"])])
        self.assertCountEqual([n["id"] for n in needs["items"]], [n["id"] for n in standard + ordinary + [shared]])
        self.assertCountEqual([(d["need"], d["company"]) for d in needs["dropped"]],
                              [(shared["id"], "ZX")])


class RetryEveryFact(s8.Helpers):
    """Suggest another date for every fact the enough model can see, including the ordinary one."""
    def __call__(self, model, system, user, schema, **options):
        if "verdict" in schema["properties"]:
            prompt = json.loads(user)
            first = prompt["round_no"] == 1
            rows = []
            for need_id, need in prompt["needs"].items():
                retry = first and need["kind"] in ("fact", "calculated")
                rows.append(dict(id=need_id, state="not_met" if retry else "met",
                                 next=dict(action="other_period", value="2025-01-26") if retry else None))
            self.verdicts = [s8.verdict("gather_more" if first else "enough", *rows)]
        return super().__call__(model, system, user, schema, **options)


class GatherRoundTests(s8c.WorkflowCase):
    def test_enough_can_retry_an_ordinary_fact_but_never_a_standard_fact(self):
        helpers = RetryEveryFact(needs=[s8.need(), s8.need(2, kind="fact", topic=None, metric="capex")])
        self.workflow(helpers=helpers, judge_model="none")
        first, second = self.trace["rounds"]
        first_facts = [a["arguments"]["metric"] for a in first["actions"] if a["tool"] == "get_facts"]
        self.assertCountEqual(first_facts, ["capex", *METRICS])
        self.assertCountEqual([a["arguments"] for a in second["actions"] if a["tool"] == "get_facts"],
                              [dict(metric="capex", tickers=["ZX"], span="year", period_end="2025-01-26")])
        standard_ids = {n["id"] for n in self.trace["needs"]["items"] if n.get("standard")}
        self.assertFalse(any(a["need"] in standard_ids for a in second["actions"]))
