"""RF10–RF20. Repairs to the real in-memory answering workflow."""
import copy
import inspect
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx2
from starlette.testclient import TestClient

from filingqa import ask, canonical, companies, model_steps, retrieve_first as rf, server_mcp, standin, tools
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.filingqa.retrieve_first import test_workflow_s8 as s8


STOP_NOTE = "No more searches: answer now from what you have."
STOP_KEYS = {"step", "cause", "tool", "sequence", "calls", "chars", "limits", "detail", "answer_sent"}
REFETCH_TOPIC = "What changed in office exposure?"
REFETCH_QUERY = "changed office exposure"


def mcp_result(action, items=(), code=None, note=None):
    failed = code is not None
    payload = {"v": 1, "error": {"code": code}} if failed else {
        "v": 1, "call_id": "fixture", "tool": action["tool"],
        "items": list(items), "left_out": None,
    }
    if note is not None:
        payload["note"] = [note]
    return {"type": "mcp_call", "status": "failed" if failed else "completed",
            "name": action["tool"], "arguments": canonical(action["arguments"]).decode(),
            "output": None if failed else json.dumps(payload),
            "error": payload["error"] if failed else None}


def hit(ticker, number):
    return {"kind": "evidence", "ticker": ticker, "handle": f"S-{ticker}-{number}",
            "text": "fixture candidate", "form": "10-K", "filed": "2025-01-01"}


class WorkflowCase(s8.WorkflowCase):
    def setUp(self):
        self.table = companies.load(store_path=self.store_path, companies_path=self.catalog,
                                    aliases_path=self.aliases)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger = Ledger(folder / "ledger.sqlite")
        app = server_mcp.build_app(self.store_path, self.ledger, "fixture", clock=lambda: s8.NOW,
                                   companies=self.table, soft_stop=True, quota=True)
        server = self.enterContext(TestClient(app))

        def send(request):
            response = server.request(request.method, request.url.raw_path.decode(),
                                      headers=dict(request.headers), content=request.content)
            return httpx2.Response(response.status_code, headers=dict(response.headers), content=response.content)

        def client(headers):
            return httpx2.AsyncClient(headers=headers, transport=httpx2.MockTransport(send))

        self.enterContext(patch.object(standin, "create_mcp_http_client", client))
        self.number = 0

    def workflow(self, question="What changed?", given=("ZX",), helpers=None, inner=None,
                 budget=None, bounds=None, provider=None, **models):
        self.number += 1
        qid = f"q-s8c-{self.number}"
        self.qid = qid
        if hasattr(rf, "workflow_budget"):
            budget_bounds = bounds if isinstance(bounds, rf.Bounds) else rf.Bounds(**(bounds or {}))
            derived = rf.workflow_budget(self.table, question, list(given), budget_bounds)
        else:
            n = min(len(given), 8) if given else 8
            c = 0 if given else 3
            calls = c + n * 9
            derived = {"companies": n, "candidate_searches": c,
                       "max_tool_calls": calls, "max_result_chars": calls * 32000}
        effective = {"max_tool_calls": derived["max_tool_calls"],
                     "max_result_chars": derived["max_result_chars"], **(budget or {})}
        self.ledger.open_question(qid, "key-" + qid, Scope(tuple(given), s8.FORMS),
                                  effective["max_tool_calls"], effective["max_result_chars"], 60, s8.NOW,
                                  per_call=32000)
        self.helpers = helpers or s8.Helpers()
        self.inner = inner or s8.Inner()
        settings = {step + "_model": s8.MODEL for step in ("needs", "judge", "enough")}
        settings.update(models)
        if bounds is not None:
            settings["bounds"] = bounds
        settings["budget"] = {**effective, "per_call": 32000, "derived": derived}
        self.provider = provider or rf.WorkflowProvider(self.inner, self.table, self.helpers, settings)
        self.question = question
        line = ", ".join(given) if given else " (chosen by the workflow from the question)"
        self.prefix = f"{question}\n\nCompanies in scope: {line}.\nForms in scope: {', '.join(s8.FORMS)}."
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = ask.build_request(self.prefix, "fixture workflow instructions", "http://testserver/mcp",
                                    "fixture", "key-" + qid, ["get_facts", "search_text"], schema)
        response = self.provider.create_response(request)
        self.trace = response["workflow"]
        self.entries = self.ledger.entries(qid)
        self.sent = self.inner.requests[0]["input"] if self.inner.requests else None
        return response

    def calls(self, name):
        return [entry for entry in self.entries if entry["tool"] == name]

    def passage_unmet(self):
        """Unmet needs other than the key-figure lookups the workflow adds for every
        in-scope company (needs k1...): the fixture store holds revenue and little else, so
        those are unmet in most of these runs."""
        return [item for item in self.trace["unmet"] if not item["need"].startswith("k")]

    def passages_missing(self):
        """The lines of the answer input's missing list that are not key figures."""
        lines = self.sent.split(s8.MISSING)[1].strip().splitlines()
        return [line for line in lines if line.split(": ", 1)[-1] not in rf.KEY_METRICS]

    def force_search(self, query=s8.TOPIC):
        real_call = tools.call

        def forced(db, scope, tool, arguments, call_id, *args, **kwargs):
            if tool == "search_text":
                arguments = {**arguments, "query": query}
            return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)

        return patch.object(tools, "call", forced)


class BoundsAndBudgetTests(WorkflowCase):
    def test_new_bounds_and_trace_order(self):
        bounds = rf.Bounds()
        self.assertEqual((bounds.needs_per_company, bounds.candidate_searches), (4, 3))
        state = rf.new_state("What changed?", ["ZX"], list(s8.FORMS))
        self.assertIsNone(state["stop"])
        self.assertEqual(list(state["settings"]["bounds"]), [
            "rounds", "companies", "per_company", "cost_usd", "seconds",
            "needs_per_company", "candidate_searches",
        ])
        self.assertEqual(state["settings"]["bounds"]["needs_per_company"], 4)
        self.assertEqual(state["settings"]["bounds"]["candidate_searches"], 3)

    def test_new_bounds_follow_a_changed_package_resource(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "filingqa"
            shutil.copytree(s8.RESOURCE.parents[1], package,
                            ignore=shutil.ignore_patterns("__pycache__", ".env*", "*.env"))
            (Path(tmp) / "scripts").symlink_to(s8.RESOURCE.parents[2] / "scripts", target_is_directory=True)
            resource = package / "resources" / "workflow.json"
            data = json.loads(resource.read_text())
            data["defaults"]["bounds"].update(needs_per_company=7, candidate_searches=5)
            resource.write_text(json.dumps(data))
            script = ("from filingqa.retrieve_first import new_state; import json; "
                      "b=new_state('question', ['ZX'], ['10-K'])['settings']['bounds']; "
                      "print(json.dumps([b['needs_per_company'], b['candidate_searches']]))")
            proc = subprocess.run([sys.executable, "-B", "-c", script], cwd=tmp,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), [7, 5])

    def test_workflow_budget_for_every_scope_shape(self):
        cases = [
            ("What changed?", ["ZX"], None, 1, 0, 18, 576000),
            ("Compare Yarrow and Willow.", ["ZX"], None, 2, 0, 36, 1152000),
            ("Who discusses tariffs?", s8.TICKERS, None, 8, 0, 144, 4608000),
            ("Compare Zinnia, Yarrow and Willow.", [], None, 3, 0, 54, 1728000),
            ("Compare " + ", ".join(s8.NAMES[t] for t in s8.TICKERS[:8]) + ".", [], None,
             8, 0, 144, 4608000),
            ("What about a small sector?", [], s8.TICKERS[:3], 3, 0, 54, 1728000),
            ("What about Semiconductors?", [], None, 8, 0, 144, 4608000),
            ("What about a large sector?", [], [f"T{i:02}" for i in range(15)], 8, 3, 162, 5184000),
            ("Who discusses tariffs?", [], [], 8, 3, 147, 4704000),
        ]
        for question, given, sector, n, c, calls, chars in cases:
            with self.subTest(question=question, sector=sector):
                if sector is None:
                    result = rf.workflow_budget(self.table, question, given, rf.Bounds())
                else:
                    resolution = {"companies": [], "not_in_corpus": [],
                                  "sectors": [{"tickers": sector}] if sector else []}
                    with patch.object(rf.companies, "resolve", return_value=resolution):
                        result = rf.workflow_budget(self.table, question, given, rf.Bounds())
                self.assertEqual(result, {"companies": n, "candidate_searches": c,
                                          "max_tool_calls": calls, "max_result_chars": chars})

    def test_overlapping_sectors_count_each_member_once(self):
        resolution = {"companies": [], "not_in_corpus": [],
                      "sectors": [{"tickers": s8.TICKERS[:5]}, {"tickers": s8.TICKERS[3:8]}]}
        with patch.object(companies, "resolve", return_value=resolution):
            result = rf.workflow_budget(self.table, "Which sectors discuss tariffs?", [], rf.Bounds())
        self.assertEqual(result, {"companies": 8, "candidate_searches": 0,
                                  "max_tool_calls": 144, "max_result_chars": 4608000})

    def test_budget_is_pure_and_follows_the_configured_bounds(self):
        signature = inspect.signature(rf.workflow_budget)
        self.assertEqual(list(signature.parameters), ["table", "question", "scope_tickers", "bounds", "per_call"])
        self.assertEqual(signature.parameters["per_call"].default, 32000)
        before = copy.deepcopy(self.table)
        bounds = rf.Bounds(companies=100, candidate_searches=20)
        with patch.object(standin, "run_calls", side_effect=AssertionError("tool call")) as run:
            result = rf.workflow_budget(self.table, "Who discusses tariffs?", [], bounds, per_call=100)
        self.assertFalse(run.called)
        self.assertEqual(self.table, before)
        self.assertEqual(result, {"companies": 100, "candidate_searches": 20,
                                  "max_tool_calls": 1820, "max_result_chars": 182000})
        result = rf.workflow_budget(self.table, "What changed at Zinnia?", [],
                                    rf.Bounds(rounds=1, needs_per_company=2))
        self.assertEqual(result, {"companies": 1, "candidate_searches": 0,
                                  "max_tool_calls": 8, "max_result_chars": 256000})


class NeedBoundTests(WorkflowCase):
    def test_each_need_still_runs_for_a_company_with_room(self):
        needs = [s8.need(i, "ZX", f"topic {i}") for i in range(1, 5)] + [s8.need(5, "each", "topic 5")]
        self.workflow(given=["ZX", "YX"], helpers=s8.Helpers(needs), judge_model="none", enough_model="none")
        self.assertCountEqual([(entry["arguments"]["tickers"], entry["arguments"]["query"])
                               for entry in self.calls("search_text")],
                              [(["ZX"], f"topic {i}") for i in range(1, 5)] + [(["YX"], "topic 5")])
        self.assertEqual(self.trace["needs"]["dropped"], [
            {"need": "n5", "company": "ZX", "reason": "bound: 4 needs per company"},
        ])

    def test_fifth_need_is_dropped_with_the_exact_item(self):
        needs = [s8.need(i, "ZX", f"topic {i}") for i in range(1, 6)]
        with self.force_search():
            self.workflow(helpers=s8.Helpers(needs), judge_model="none", enough_model="none")
        self.assertEqual([need["id"] for need in self.trace["needs"]["items"] if not need.get("standard")],
                         ["n1", "n2", "n3", "n4"])
        self.assertEqual(self.trace["needs"]["dropped"], [
            {"need": "n5", "company": "ZX", "reason": "bound: 4 needs per company"},
        ])
        self.assertEqual(len(self.calls("search_text")), 4)

    def test_each_needs_count_against_every_company(self):
        needs = [s8.need(i, "each", f"topic {i}") for i in range(1, 5)] + [s8.need(5, "ZX", "topic 5")]
        self.workflow(given=["ZX", "YX"], helpers=s8.Helpers(needs), judge_model="none", enough_model="none")
        searches = self.calls("search_text")
        self.assertEqual({ticker: sum(entry["arguments"]["tickers"] == [ticker] for entry in searches)
                          for ticker in ("ZX", "YX")}, {"ZX": 4, "YX": 4})
        self.assertIn({"need": "n5", "company": "ZX", "reason": "bound: 4 needs per company"},
                      self.trace["needs"]["dropped"])


class FallbackTests(WorkflowCase):
    def test_unjudged_evidence_is_enough_and_not_found_is_none(self):
        """Tests recommendation M2: no extra not-judged line in the answering input."""
        self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        only_round, = self.trace["rounds"]
        rows = only_round["enough"]["needs"]
        self.assertEqual([row["state"] for row in rows if row["id"] == "n1"], ["not_judged"])
        # The passage need is not unmet. The round is "gather_more" only because the fixture
        # store lacks four of the five key figures, which are always asked for.
        self.assertEqual(only_round["enough"]["verdict"], "gather_more")
        self.assertEqual({row["id"] for row in rows if row["state"] == "not_met"}, {"k2", "k3", "k4", "k5"})
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual(self.passages_missing(), [])
        self.assertNotIn("not judged", self.sent.casefold())
        self.assertNotIn("not_judged", self.sent.casefold())

    def test_company_with_nothing_gathered_is_the_only_unmet_company(self):
        real_call = tools.call

        def empty_yarrow(db, scope, tool, arguments, call_id, *args, **kwargs):
            if tool == "search_text" and arguments.get("tickers") == ["YX"]:
                return {"items": [], "left_out": None}
            return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)

        with patch.object(tools, "call", empty_yarrow):
            self.workflow(s8.TOPIC, ["ZX", "YX"], needs_model="none", judge_model="none", enough_model="none")
        rows = self.trace["rounds"][0]["enough"]["needs"]
        self.assertEqual([row["state"] for row in rows[:2]], ["not_judged", "not_met"])
        self.assertEqual(self.passage_unmet(), [
            {"need": "n2", "ticker": "YX", "topic": s8.TOPIC, "metric": None},
        ])
        self.assertEqual(self.passages_missing(), ["YX: " + s8.TOPIC])
        self.assertNotIn("ZX: " + s8.TOPIC, self.sent.split(s8.MISSING)[1])


class CandidateSearchTests(WorkflowCase):
    def run_candidates(self, members, phrases, scripts, bounds=None):
        state = rf.new_state("Who discusses the theme?", [], list(s8.FORMS))
        state["scope"]["how"] = "candidate_search"
        calls = []

        def run(tool, actions):
            action, = actions
            self.assertLess(len(calls), len(scripts), f"Unplanned candidate call: {action['arguments']}")
            items = scripts[len(calls)]
            calls.append(action)
            return [{"type": "mcp_list_tools"}, mcp_result(action, items)]

        with patch.object(standin, "run_calls", run):
            chosen = rf.candidate_search(state, {"type": "mcp"}, members, phrases, "fallback", bounds or rf.Bounds())
        return state, calls, chosen

    def test_twenty_two_member_sector_searches_only_unhit_members(self):
        members = [f"C{i:02}" for i in range(1, 23)]
        first = [hit(t, i) for i, t in enumerate(
            ["C04", "C02", "C04", "C01", "C02", "C03", "C04"], 1)]
        second = [hit(t, i) for i, t in enumerate(["C22", "C21", "C20", "C19"], 21)]
        state, calls, chosen = self.run_candidates(members, ["market theme"], [first, second])
        self.assertEqual([call["arguments"] for call in calls], [
            {"query": "market theme", "tickers": members[:20], "k": 20, "chars": 300},
            {"query": "market theme", "tickers": members[4:], "k": 20, "chars": 300},
        ])
        expected = ["C04", "C02", "C01", "C03", "C22", "C21", "C20", "C19"]
        self.assertEqual(chosen, expected)
        self.assertEqual([row["ticker"] for row in state["scope"]["candidates"]], expected + members[4:18])
        self.assertEqual([row["hits"] for row in state["scope"]["candidates"][:4]], [3, 2, 1, 1])
        for row in state["scope"]["candidates"][:4]:
            self.assertEqual(row["pass"], 1)
        self.assertEqual([row["best_rank"] for row in state["scope"]["candidates"][4:8]], [21, 22, 23, 24])
        self.assertTrue(all(row["pass"] == 2 for row in state["scope"]["candidates"][4:8]))
        for row in state["scope"]["candidates"][8:]:
            self.assertEqual(row, {"ticker": row["ticker"], "hits": 0, "best_rank": None, "pass": None})
        actions = state["rounds"][0]["actions"]
        self.assertEqual([action["need"] for action in actions], [None, None])
        self.assertEqual([action["sequence"] for action in actions], [1, 2])

    def test_theme_with_one_and_three_phrases_and_global_ranking(self):
        for phrases in (["alpha"], ["alpha", "beta", "gamma"]):
            with self.subTest(phrases=phrases):
                scripts = [
                    [hit("ZX", 1), hit("YX", 2), hit("ZX", 3)],
                    [hit("WX", 21), hit("YX", 22)],
                    [hit("YX", 41), hit("WX", 42), hit("VX", 43)],
                ][:len(phrases)]
                state, calls, chosen = self.run_candidates([], phrases, scripts)
                self.assertEqual([call["arguments"] for call in calls], [
                    {"query": phrase, "k": 20, "chars": 300} for phrase in phrases
                ])
                self.assertTrue(all("tickers" not in call["arguments"] for call in calls))
                expected = ["ZX", "YX"] if len(phrases) == 1 else ["YX", "ZX", "WX", "VX"]
                self.assertEqual(chosen, expected)
                if len(phrases) == 3:
                    rows = {row["ticker"]: row for row in state["scope"]["candidates"]}
                    self.assertEqual({ticker: (row["hits"], row["best_rank"]) for ticker, row in rows.items()}, {
                        "YX": (3, 2), "ZX": (2, 1), "WX": (2, 21), "VX": (1, 43),
                    })
                    self.assertEqual(rows["ZX"]["pass"], 1)
                    self.assertEqual(rows["VX"]["pass"], 3)

    def test_candidate_choices_are_capped_at_eight(self):
        items = [hit(f"C{i:02}", i) for i in range(1, 12)]
        state, _, chosen = self.run_candidates([], ["alpha"], [items])
        self.assertEqual(len(chosen), 8)
        self.assertEqual(len(state["scope"]["candidates"]), 8)

    def test_sector_stops_at_pass_limit_or_first_pass_with_no_new_hit(self):
        members = sorted(s8.TICKERS)
        first_three = [[hit(ticker, 1)] for ticker in members[:3]]
        for replies, expected in ((first_three, members[:3]), ([first_three[0], []], members[:1])):
            with self.subTest(expected=expected):
                _, calls, chosen = self.run_candidates(members, [], replies + [[hit("VX", 4)]])
                self.assertEqual(chosen, expected)
                self.assertEqual([action["arguments"]["query"] for action in calls], ["fallback"] * len(replies))
                self.assertEqual([action["arguments"]["tickers"] for action in calls],
                                 [members[i:] for i in range(len(replies))])

    def test_theme_uses_only_the_first_configured_number_of_phrases(self):
        phrases = ["alpha", "beta", "gamma", "delta"]
        replies = [[hit(ticker, 1)] for ticker in s8.TICKERS[:4]]
        for limit in (3, 1):
            with self.subTest(limit=limit):
                _, calls, chosen = self.run_candidates([], phrases, replies, rf.Bounds(candidate_searches=limit))
                self.assertEqual([action["arguments"]["query"] for action in calls], phrases[:limit])
                self.assertEqual(chosen, s8.TICKERS[:limit])

    def test_code_theme_searches_once_with_the_question_without_stop_words(self):
        self.workflow("What is office exposure?", [], needs_model="none", judge_model="none", enough_model="none")
        candidates = [entry["arguments"] for entry in self.calls("search_text") if "tickers" not in entry["arguments"]]
        self.assertEqual(candidates, [{"query": "office exposure", "k": 20, "chars": 300}])
        self.assertTrue(self.trace["scope"]["tickers"])
        self.assertEqual(self.inner.calls, 1)

    def test_later_candidate_failure_or_stop_answers_for_the_earlier_hit(self):
        real_call = tools.call
        for failed in (True, False):
            with self.subTest(failed=failed):
                queries = []

                def candidate(db, scope, tool, arguments, call_id, *args, **kwargs):
                    if tool == "search_text" and "tickers" not in arguments:
                        queries.append(arguments["query"])
                        if len(queries) == 1:
                            return {"items": [hit("ZX", 1)], "left_out": None}
                        if failed:
                            raise tools.ToolError("search_error", "fixture failure")
                        return {"items": [], "left_out": None, "note": [STOP_NOTE]}
                    return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)

                with patch.object(tools, "call", candidate):
                    self.workflow("Who discusses tariffs?", [], s8.Helpers(phrases=["alpha", "beta", "gamma"]))
                self.assertEqual(queries, ["alpha", "beta"])
                self.assertEqual(self.trace["scope"]["tickers"], ["ZX"])
                self.assertEqual(self.inner.calls, 1)
                self.assertIn("Evidence for Zinnia (ZX):", self.sent)
                selection, = self.calls("select_evidence")
                self.assertIn(selection["payload"], self.sent)
                stop = self.trace["stop"]
                self.assertEqual((stop["step"], stop["tool"], stop["answer_sent"]), ("candidates", "search_text", True))
                expected = (("tool_error", "The candidate search failed: search_error.") if failed else
                            ("server_stop", "The tool server stopped serving this question."))
                self.assertEqual((stop["cause"], stop["detail"]), expected)

    def test_gather_actions_never_plans_a_candidate_action(self):
        self.assertEqual(list(inspect.signature(rf.gather_actions).parameters),
                         ["state", "needs", "resolution", "table", "bounds"])
        state = rf.new_state("Who discusses tariffs?", [], list(s8.FORMS))
        needs = {"items": [s8.need()], "proposed": {"phrases": ["tariffs"], "companies": [], "sectors": []}}
        resolution = {"question": "Who discusses tariffs?", "companies": [], "sectors": []}
        actions = rf.gather_actions(state, needs, resolution, self.table, rf.Bounds())
        self.assertTrue(all(action["need"] is not None for action in actions))
        self.assertFalse(any(action["arguments"].get("k") in (40, 50) for action in actions))

    def assert_no_answer(self, response, cause, detail):
        self.assertEqual(self.inner.calls, 0)
        self.assertIsNone(response["usage"])
        message, = response["output"]
        self.assertEqual(message["type"], "message")
        self.assertEqual(message["content"], [{"type": "output_text", "text": '{"not_found":[],"sections":[]}'}])
        self.assertEqual(self.trace["stopped"], "no_companies")
        stop = self.trace["stop"]
        self.assertEqual(set(stop), STOP_KEYS)
        self.assertEqual((stop["step"], stop["cause"], stop["answer_sent"]),
                         ("candidates", cause, False))
        self.assertEqual(stop["detail"], detail)

    def test_failed_candidate_call_makes_canonical_empty_reply(self):
        """Tests recommendation M3: no answering request; answer_sent records that choice."""
        def fail(tool, actions):
            return [{"type": "mcp_list_tools"}, mcp_result(actions[0], code="search_error")]

        with patch.object(standin, "run_calls", fail):
            response = self.workflow("Who discusses tariffs?", [], s8.Helpers(phrases=["market theme"]))
        self.assert_no_answer(response, "tool_error", "The candidate search failed: search_error.")

    def test_candidate_search_with_no_hits_makes_canonical_empty_reply(self):
        response = self.workflow("Who discusses nonexistentzephyr?", [],
                                 s8.Helpers(phrases=["nonexistentzephyr"]))
        self.assert_no_answer(response, "no_companies", "No company matched the question.")


class StopTests(WorkflowCase):
    def check_gather_budget_stop(self, budget, cause, detail):
        run = standin.run_calls

        def check_reservation(tool, actions):
            for action in actions:
                if action["tool"] == "search_text" and action["arguments"]["tickers"] == ["YX"]:
                    self.fail(f"{cause} requires reserving both selections before the YX search")
            return run(tool, actions)

        with patch.object(standin, "run_calls", check_reservation):
            self.workflow(s8.TOPIC, ["ZX", "YX"], budget=budget,
                          needs_model="none", judge_model="none", enough_model="none")
        self.assertEqual(len(self.calls("search_text")), 1)
        self.assertEqual(len(self.calls("select_evidence")), 1)
        self.assertTrue(all(entry["disposition"] == "served" for entry in self.calls("select_evidence")))
        self.assertFalse(any(entry["disposition"] == "stopped" for entry in self.entries))
        stop = self.trace["stop"]
        self.assertEqual(set(stop), STOP_KEYS)
        self.assertEqual((stop["step"], stop["cause"], stop["tool"], stop["answer_sent"]),
                         ("gather", cause, "search_text", True))
        self.assertEqual(stop["detail"], detail)
        self.assertEqual(stop["limits"], {"max_tool_calls": budget["max_tool_calls"],
                                          "max_result_chars": budget["max_result_chars"]})
        self.assertEqual(stop["calls"], 1)
        self.assertEqual(stop["chars"], len(self.calls("search_text")[0]["payload"]))
        self.assertEqual(self.inner.calls, 1)
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertEqual(self.passage_unmet(), [
            {"need": "n2", "ticker": "YX", "topic": s8.TOPIC, "metric": None},
        ])
        self.assertEqual(self.passages_missing(), ["YX: " + s8.TOPIC])
        zinnia = self.sent.split("Evidence for Zinnia (ZX):")[1].split("Evidence for Yarrow (YX):")[0]
        selected, = self.calls("select_evidence")
        self.assertTrue(selected["handles"])
        self.assertIn(selected["payload"], zinnia)

    def test_tool_call_budget_stops_before_unreserved_gather_call(self):
        self.check_gather_budget_stop(
            {"max_tool_calls": 3, "max_result_chars": 576000}, "max_tool_calls",
            "The tool-call budget (3) leaves no slot for this call and one selection per company.",
        )

    def test_character_budget_stops_before_unreserved_gather_call(self):
        self.check_gather_budget_stop(
            {"max_tool_calls": 18, "max_result_chars": 52000}, "max_result_chars",
            "The character budget (52000) leaves no room for this call and one selection per company.",
        )

    def test_gather_stop_skips_the_pending_company_and_still_answers(self):
        real_call = tools.call
        for code in (None, "budget_spent", "refused", "search_error"):
            with self.subTest(code=code):
                def stop_yarrow(db, scope, tool, arguments, call_id, *args, **kwargs):
                    if tool == "search_text" and arguments.get("tickers") == ["YX"]:
                        if code:
                            raise tools.ToolError(code, "fixture failure")
                        return {"items": [], "left_out": None, "note": [STOP_NOTE]}
                    return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)

                with patch.object(tools, "call", stop_yarrow):
                    self.workflow(s8.TOPIC, ["ZX", "YX", "WX"], needs_model="none",
                                  judge_model="none", enough_model="none")
                self.assertEqual([entry["arguments"]["tickers"] for entry in self.calls("search_text")],
                                 [["ZX"], ["YX"]])
                self.assertEqual(len(self.calls("select_evidence")), 1)
                stop = self.trace["stop"]
                self.assertEqual((stop["step"], stop["tool"], stop["answer_sent"]), ("gather", "search_text", True))
                expected = (("tool_error", "search_text failed: search_error.") if code == "search_error" else
                            ("server_stop", "The tool server stopped serving this question."))
                self.assertEqual((stop["cause"], stop["detail"]), expected)
                self.assertEqual(self.inner.calls, 1)

    def test_judge_deadline_and_first_stop_at_the_deadline(self):
        real_call = tools.call
        for gather_stop in (False, True):
            with self.subTest(gather_stop=gather_stop):
                now = 0

                def advance_clock(db, scope, tool, arguments, call_id, *args, **kwargs):
                    nonlocal now
                    if gather_stop and arguments.get("tickers") == ["YX"]:
                        now = 7
                        return {"items": [], "left_out": None, "note": [STOP_NOTE]}
                    result = real_call(db, scope, tool, arguments, call_id, *args, **kwargs)
                    if tool == "search_text" and not gather_stop:
                        now = 7
                    return result

                with patch.object(tools, "call", advance_clock):
                    self.workflow(s8.TOPIC, ["ZX", "YX"] if gather_stop else ["ZX"],
                                  needs_model="none", enough_model="none", bounds={"seconds": 7}, clock=lambda: now)
                self.assertFalse(self.helpers.calls["judge"])
                batch, = self.trace["rounds"][0]["judged"]
                self.assertEqual(batch["reason"], "bounds")
                stop = self.trace["stop"]
                expected = (("gather", "server_stop", "search_text", "The tool server stopped serving this question.")
                            if gather_stop else ("judge", "seconds", None, "The 7-second bound was reached."))
                self.assertEqual((stop["step"], stop["cause"], stop["tool"], stop["detail"]), expected)
                self.assertTrue(stop["answer_sent"])
                self.assertEqual(self.inner.calls, 1)
                if not gather_stop:
                    self.assertEqual(self.trace["stopped"], "bounds")

    def test_judge_cost_bound_fills_stop(self):
        self.workflow(helpers=s8.Helpers(needs_cost="4.9999"))
        self.assertFalse(self.helpers.calls["judge"])
        stop = self.trace["stop"]
        self.assertEqual(set(stop), STOP_KEYS)
        self.assertEqual((stop["step"], stop["cause"], stop["tool"], stop["answer_sent"]),
                         ("judge", "cost_usd", None, True))
        self.assertEqual(stop["detail"], "The judge's cost bound ($5.00) was reached.")
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertEqual(len(self.calls("select_evidence")), 1)

    def test_step_exception_is_named_reraised_and_cleared_by_next_request(self):
        error = ValueError("bad gather")
        with patch.object(standin, "run_calls", side_effect=error):
            with self.assertRaises(ValueError) as caught:
                self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        provider = self.provider
        self.assertIs(caught.exception, error)
        self.assertEqual(provider.last_error, "workflow gather: ValueError: bad gather")
        self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none",
                      provider=provider)
        self.assertIsNone(provider.last_error)
        self.assertEqual(provider.calls, 1)

    def test_step_error_is_cut_to_three_hundred_code_points(self):
        run = standin.run_calls
        error = ValueError("🙂" * 350)

        def fail_selection(tool, actions):
            if actions[0]["tool"] == "select_evidence":
                raise error
            return run(tool, actions)

        with patch.object(standin, "run_calls", fail_selection):
            with self.assertRaises(ValueError) as caught:
                self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        self.assertIs(caught.exception, error)
        expected = f"workflow select: ValueError: {error}"[:300]
        self.assertEqual(self.provider.last_error, expected)
        self.assertEqual(len(self.provider.last_error), 300)


class TopicTests(WorkflowCase):
    def assert_topic_reaches_judge(self, ticker, topic, *retry_queries):
        needs = [need for need in self.trace["needs"]["items"] if need["kind"] == "passage"]
        self.assertEqual([(need["company"], need["topic"]) for need in needs], [(ticker, topic)])
        self.assertEqual([(entry["arguments"]["tickers"], entry["arguments"]["query"])
                          for entry in self.calls("search_text")], [([ticker], q) for q in (topic, *retry_queries)])
        (_, prompt), = self.helpers.calls["judge"]
        self.assertIn("Topic: " + topic, prompt.splitlines())
        self.assertIn(f"({ticker}), form", prompt)

    def test_code_topic_uses_the_resolved_alias_at_every_step(self):
        with patch.dict(self.table.aliases["names"], {"bluebell": "YX"}), self.force_search():
            reply = s8.verdict("enough", s8.row(1))
            self.workflow("What does Bluebell say about office exposure?", [],
                          s8.Helpers(verdicts=[reply, reply]), needs_model="none")
        self.assert_topic_reaches_judge("YX", "What does say about office exposure?", "about office exposure")

    def test_code_topics_remove_all_fixture_names_and_comparison_tail(self):
        question = ("What are the primary risk factors facing Zinnia, Yarrow, and Willow, "
                    "and how do they compare?")
        with self.force_search():
            self.workflow(question, ["ZX", "YX", "WX"], needs_model="none", judge_model="none", enough_model="none")
        searches = self.calls("search_text")
        self.assertEqual(len(searches), 3)
        self.assertEqual({entry["arguments"]["query"] for entry in searches},
                         {"What are the primary risk factors facing?"})
        for entry in searches:
            query = entry["arguments"]["query"].casefold()
            self.assertFalse(any(name.casefold() in query for name in ("Zinnia", "Yarrow", "Willow")))
            self.assertNotIn("compare", query)

    def test_code_topic_removes_possessive(self):
        question = "How has Zinnia's revenue and growth outlook changed over the last two years?"
        with self.force_search():
            self.workflow(question, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        passages = self.calls("search_text")
        self.assertEqual([entry["arguments"]["query"] for entry in passages],
                         ["How has revenue and growth outlook changed over the last two years?"])

    def test_model_topic_removes_another_scope_company_matched_by_alias(self):
        helpers = s8.Helpers([s8.need(1, "ZX", "Bluebell office exposure")])
        with patch.dict(self.table.aliases["names"], {"bluebell": "YX"}), self.force_search():
            self.workflow("Compare Zinnia and Bluebell office exposure.", ["ZX", "YX"], helpers)
        self.assert_topic_reaches_judge("ZX", "office exposure")


class RefetchTests(WorkflowCase):
    def weak_zinnia(self, user):
        if "(ZX), form" in user:
            return {"items": [{"n": 1, "grade": "part"}], "none_answer": False}
        return {"items": [{"n": 1, "grade": "answers"}, {"n": 2, "grade": "answers"}],
                "none_answer": False}

    def test_code_rule_refetches_only_a_company_below_two_graded_answers(self):
        """Tests recommendation M7: N=2. This case does not wait for RF8 or RF9."""
        needs = [s8.need(1, "ZX", REFETCH_TOPIC), s8.need(2, "YX", REFETCH_TOPIC)]
        helpers = s8.Helpers(needs, rank=self.weak_zinnia)
        with self.force_search():
            self.workflow("Compare Zinnia and Yarrow.", ["ZX", "YX"], helpers, enough_model="none")
        searches = self.calls("search_text")
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(len(searches), 3)
        retry, = [entry for entry in searches if entry["arguments"]["query"] == REFETCH_QUERY]
        self.assertEqual(retry["arguments"]["tickers"], ["ZX"])
        self.assertEqual(sum(entry["arguments"]["tickers"] == ["YX"] for entry in searches), 1)
        self.assertEqual(self.trace["settings"]["budget"]["derived"], {
            "companies": 2, "candidate_searches": 0, "max_tool_calls": 36, "max_result_chars": 1152000,
        })
        self.assertLessEqual(len(self.entries), 36)

    def test_fallback_not_judged_never_refetches(self):
        self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        self.assertEqual(len(self.calls("search_text")), 1)
        self.assertEqual(len(self.trace["rounds"]), 1)
        self.assertEqual(self.trace["rounds"][0]["enough"]["needs"][0]["state"], "not_judged")

    def test_single_allowed_round_finishes_met_with_one_part(self):
        """DELIBERATE PIN. At the configured last round one part is enough."""
        helpers = s8.Helpers([s8.need(1, "ZX", REFETCH_TOPIC)], rank=self.weak_zinnia)
        with self.force_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, enough_model="none", bounds={"rounds": 1})
        only_round, = self.trace["rounds"]
        row, = [row for row in only_round["enough"]["needs"] if row["id"] == "n1"]
        self.assertEqual((row["state"], row["next"]), ("met", None))
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual(len(self.calls("search_text")), 1)

    def test_never_a_third_round_even_with_more_configured_rounds(self):
        helpers = s8.Helpers([s8.need(1, "ZX", REFETCH_TOPIC)],
                             rank=lambda _: {"items": [], "none_answer": True})
        with self.force_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, enough_model="none",
                          bounds={"rounds": 4})
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(len(self.calls("search_text")), 2)

    def test_repeated_round_two_passages_keep_grades_without_a_judge_call(self):
        helpers = s8.Helpers([s8.need(1, "ZX", REFETCH_TOPIC)], rank=self.weak_zinnia)
        with self.force_search():
            # Two rounds: with the default three, round two still has a round left and one
            # graded part keeps asking for a refetch.
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, enough_model="none",
                          bounds={"rounds": 2})
        self.assertEqual(len(self.trace["rounds"]), 2)
        first, second = self.trace["rounds"]
        self.assertEqual(len(self.helpers.calls["judge"]), 1)
        self.assertEqual(second["judged"], [])
        first_grades = first["judged"][0]["grades"]
        self.assertEqual(first_grades[0]["grade"], "part")
        selected, = self.trace["selected"]
        self.assertIn(first_grades[0]["handle"], selected["handles"])
        row, = [row for row in second["enough"]["needs"] if row["id"] == "n1"]
        self.assertEqual((row["state"], row["next"]), ("met", None))
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual(self.passages_missing(), [])

    def test_round_two_judges_only_new_passages(self):
        real_call = tools.call
        new_items = []

        def mixed_retry(db, scope, tool, arguments, call_id, *args, **kwargs):
            if tool != "search_text":
                return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)
            old = real_call(db, scope, tool, {**arguments, "query": s8.TOPIC}, call_id, *args, **kwargs)
            if arguments["query"] != REFETCH_QUERY:
                return old
            new = real_call(db, scope, tool, {**arguments, "query": s8.RETRY}, call_id, *args, **kwargs)
            new_items.extend(new["items"][:2])
            return {"items": [old["items"][0], *new_items], "left_out": None}

        def rank(user):
            if len(self.helpers.calls["judge"]) == 1:
                return {"items": [{"n": 1, "grade": "part"}], "none_answer": False}
            return {"items": [{"n": 2, "grade": "answers"}, {"n": 1, "grade": "related"}],
                    "none_answer": False}

        helpers = s8.Helpers([s8.need(1, "ZX", REFETCH_TOPIC)], rank=rank)
        with patch.object(tools, "call", mixed_retry):
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, enough_model="none")
        self.assertEqual(len(self.trace["rounds"]), 2)
        first, second = self.trace["rounds"]
        repeated = first["actions"][0]
        self.assertEqual(repeated["need"], "n1")
        self.assertEqual(len(self.helpers.calls["judge"]), 2)
        second_prompt = self.helpers.calls["judge"][1][1]
        self.assertEqual(len(new_items), 2)
        self.assertEqual(second_prompt.split("\n\nCandidates:\n")[1], "\n\n".join(
            f"[{i}] Zinnia (ZX), form {item['form']}, filed {item['filed']}\n{item['text'][:1200]}"
            for i, item in enumerate(new_items, 1)
        ))
        old_handle = first["judged"][0]["grades"][0]["handle"]
        self.assertEqual(first["judged"][0]["grades"][0]["grade"], "part")
        batch, = second["judged"]
        related, answers = [item["handle"] for item in new_items]
        self.assertEqual([(row["handle"], row["grade"]) for row in batch["grades"]],
                         [(related, "related"), (answers, "answers")])
        selection, = self.calls("select_evidence")
        self.assertEqual(selection["arguments"]["handles"], [answers, old_handle, related])


if __name__ == "__main__":
    unittest.main()
