"""RF4–RF9. Real MCP, store, ledger and receipt, with in-memory HTTP and scripted models."""
import copy
import dataclasses
import datetime as datetime_module
import inspect
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import defaultdict
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
from starlette.testclient import TestClient

from filingqa import ask, canonical, companies, receipt, retrieve_first as rf, search, server_mcp, standin, store
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.support.s1 import make_corpus, make_filing

MODEL = "claude-opus-5-5"
FORMS = ("10-K", "10-Q")
NAMES = dict(zip(("ZX", "YX", "WX", "VX", "UX", "TX", "SX", "RX", "QX", "PX"),
                 ("Zinnia", "Yarrow", "Willow", "Violet", "Ulmus", "Tilia", "Sorrel", "Rose", "Quince", "Pine")))
TICKERS = list(NAMES)
LABEL = "Semiconductors"
TOPIC = "office exposure"
RETRY = "reserve changes"
MISSING = "Not found in the filings searched (say so; do not fill these):"
# DELIBERATE PIN on builds with RF15. Checked on initial and completed traces.
ROOT_KEYS = set("v settings needs scope rounds stopped stop selected unmet cost_usd seconds".split())
RESOURCE = Path(rf.__file__).with_name("resources") / "workflow.json"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
USAGE = {"input_tokens": 17, "output_tokens": 3, "total_tokens": 20}
MESSAGE = {"type": "message", "content": [{"type": "output_text", "text": "fixture answer"}]}


def need(n=1, company="each", topic=TOPIC, kind="passage", metric=None, period=None):
    return dict(id=f"n{n}", kind=kind, company=company, topic=topic, metric=metric, period=period)


def row(n, state="met", action=None, value=None):
    return {"id": f"n{n}", "state": state, "next": {"action": action, "value": value} if action else None}


def verdict(reason, *rows):
    return {"verdict": reason, "needs": list(rows)}


class Helpers:
    """AN1 replies. The schema identifies the step, including when all three model IDs coincide."""
    def __init__(self, needs=None, verdicts=None, rank=None, needs_cost="0.0010", judge_cost="0.0010", **proposal):
        self.proposal = dict(companies=[], sectors=[], phrases=["market theme"], period=None,
                             needs=[need()] if needs is None else needs, unknown_metrics=[])
        self.proposal.update(proposal)
        self.verdicts = list(verdicts if verdicts is not None else [
            verdict("enough", *(row(i) for i in range(1, len(self.proposal["needs"]) + 1)))])
        self.rank = rank
        self.calls = defaultdict(list)
        self.needs_cost = needs_cost
        self.judge_cost = judge_cost

    def __call__(self, model, system, user, schema, **options):
        if options.get("effort", "low") != "low":
            raise AssertionError("the workflow requests low effort for helper calls")
        fields = schema["properties"]
        step = "needs" if "companies" in fields else "judge" if "none_answer" in fields else "enough"
        self.calls[step].append((model, user))
        if step == "needs":
            value = self.proposal
        elif step == "enough":
            if not self.verdicts:
                raise AssertionError("ENOUGH called again after the last scripted round")
            value = self.verdicts.pop(0)
        else:
            if len(re.findall(r"^\[\d+\] ", user, re.M)) > 20:
                raise AssertionError("JUDGE received more than 20 passages in one batch")
            value = self.rank(user) if self.rank else {"items": [{"n": 1, "grade": "answers"}], "none_answer": False}
        return dict(status="ok" if value is not None else "unscored", value=copy.deepcopy(value),
                    reason=None if value is not None else "stop_reason: max_tokens",
                    cost_usd={"needs": self.needs_cost, "judge": self.judge_cost, "enough": "0.0010"}[step],
                    seconds=0.01, usage={"input_tokens": 10, "output_tokens": 2})


class Inner:
    def __init__(self, error=None):
        self.requests = []
        self.calls = 0
        self.last_error = None
        self.error = error

    def create_response(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        if self.error:
            self.last_error = "transport"
            raise self.error
        return {"output": [{"type": "reasoning"}, MESSAGE], "usage": USAGE}


class WorkflowDefinitionTests(unittest.TestCase):
    def test_legacy_plan_and_provider(self):
        """DELIBERATE PIN. The original mode still gathers once and sends its S3 input."""
        question = "What were sales?"
        calls = [{"tool": "get_facts", "arguments": {"tickers": ["ZX"], "metric": "revenue", "span": "year"}},
                 {"tool": "search_text", "arguments": {"query": question, "tickers": ["ZX"], "k": 8}}]
        self.assertEqual(rf.plan(question, ["ZX"], ["revenue"]), calls)
        inner = Inner()
        tool = {"type": "mcp"}
        fact = {"type": "mcp_call", "status": "completed", "name": "get_facts",
                "arguments": canonical(calls[0]["arguments"]).decode(),
                "output": '{"items":[{"handle":"F-legacy","value":"100"}]}'}
        with patch.object(standin, "run_calls", return_value=[fact]) as run:
            response = rf.RetrieveFirstProvider(inner, ["ZX"], ["revenue"]).create_response(
                {"input": question, "tools": [tool]})
        run.assert_called_once_with(tool, calls)
        evidence = f"call 1: get_facts {fact['arguments']}\n{fact['output']}"
        self.assertEqual(inner.requests, [{"input": question + "\n\nEvidence served:\n" + evidence}])
        self.assertEqual(response, {"output": [fact, MESSAGE], "usage": USAGE})

    def test_step_table_and_public_entry_points(self):
        self.assertIsInstance(rf.STEPS, tuple)
        self.assertEqual([(step.name, step.kind) for step in rf.STEPS], [
            ("resolve", "code"), ("needs", "model"), ("gather", "code"), ("judge", "model"),
            ("enough", "model"), ("loop", "code"), ("select", "code"), ("answer", "model")])
        self.assertTrue(rf.Step.__dataclass_params__.frozen)
        for step in rf.STEPS:
            self.assertIsInstance(step, rf.Step)
            setting = {"needs": "needs_model", "judge": "judge_model", "enough": "enough_model",
                       "answer": "model"}.get(step.name)
            self.assertEqual(step.setting, setting)
        for fn, names in [(rf.new_state, "question scope_tickers forms"),
                          (rf.gather_actions, "state needs resolution table bounds"),
                          (rf.candidate_scope, "payload_items limit"),
                          (rf.run_round, "state actions tool judge_call bounds")]:
            self.assertEqual(list(inspect.signature(fn).parameters), names.split())
        self.assertEqual(inspect.signature(rf.candidate_scope).parameters["limit"].default, 8)

    def test_initial_trace_and_resource_defaults(self):
        self.assertTrue(dataclasses.is_dataclass(rf.Bounds) and rf.Bounds.__dataclass_params__.frozen)
        state = rf.new_state("What changed?", ["ZX"], list(FORMS))
        self.assertEqual(set(state), ROOT_KEYS)
        self.assertEqual((state["v"], state["rounds"]), (1, []))
        self.assertEqual(state["scope"]["tickers"], ["ZX"])
        settings = state["settings"]
        defaults = json.loads(RESOURCE.read_text())["defaults"]
        self.assertEqual(settings["rubrics"], {s: s + "-1" for s in ("needs", "judge", "enough")})
        for step in ("needs", "judge", "enough"):
            self.assertEqual(settings[step + "_model"], MODEL)
        self.assertEqual(settings["candidates"], 20)
        for name, expected in dict(rounds=3, companies=8, per_company=6, cost_usd="5.00", seconds=90).items():
            self.assertEqual(settings["bounds"][name], expected)
            # WJ1 specifies values, but does not settle flat versus nested defaults.
            self.assertEqual(defaults.get("bounds", {}).get(name, defaults.get(name)), expected)

    def test_bounds_follow_a_changed_package_resource(self):
        # A fresh interpreter covers import-time caching as well as per-question loading.
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "filingqa"
            shutil.copytree(RESOURCE.parents[1], package, ignore=shutil.ignore_patterns(
                "__pycache__", ".env*", "*.env"))
            (Path(tmp) / "scripts").symlink_to(RESOURCE.parents[2] / "scripts", target_is_directory=True)
            resource = package / "resources" / "workflow.json"
            data = json.loads(resource.read_text())
            defaults = data["defaults"]
            bounds = defaults.get("bounds", defaults)
            bounds["seconds"] = 41
            resource.write_text(json.dumps(data))
            script = ("from filingqa.retrieve_first import new_state; "
                      "print(new_state('question', ['ZX'], ['10-K'])['settings']['bounds']['seconds'])")
            proc = subprocess.run([sys.executable, "-B", "-c", script], cwd=tmp,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "41")

    def test_candidate_frequency_then_first_rank_and_limit(self):
        # Ranks are positions in a single top-k list. Distinct companies cannot share a best position.
        ticks = ["YX", "ZX", "ZX", "WX", "WX", "YX", "ZX", *TICKERS[3:]]
        items = [{"ticker": t, "kind": "evidence", "handle": f"S-{i}"} for i, t in enumerate(ticks)]
        order = ["ZX", "YX", "WX", *TICKERS[3:]]
        for limit in (None, 1, 3, 8):
            result = rf.candidate_scope(items) if limit is None else rf.candidate_scope(items, limit)
            self.assertIsInstance(result, list)
            self.assertEqual([r["ticker"] if isinstance(r, dict) else r for r in result], order[:limit or 8])


class WorkflowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        specs, catalog = [], []
        for i, (ticker, name) in enumerate(NAMES.items(), 1):
            specs.append(make_filing(f"{i:010}-25-000001", ticker=ticker, registrant=name,
                                     values=(str(731904 + i),), prior_values=("90",)))
            label = LABEL if i <= 8 else "Equipment" if i == 9 else "Retail"
            catalog.append(dict(cik=i, name=name, tickers=[ticker], ticker_aliases=[ticker], names=[name.lower()],
                                former_names=[], sic="1234", sic_label="Other", sector="Other", sub_industry=label))
        corpus = make_corpus(folder, specs)
        cls.store_path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls.store_path, [s["accession"] for s in specs])
        with closing(sqlite3.connect(cls.store_path)) as db, db:
            for spec in specs:
                texts = [f"{phrase} filing detail {n} for {spec['registrant']}."
                         for phrase in (TOPIC, RETRY) for n in range(22)]
                for phrase in ("lease renewals", "deposit flows"):
                    for n in range(8):
                        prefix = f"{phrase} detail {n} for {spec['registrant']}. "
                        texts.append(prefix.ljust(300, "x") + "BeyondTheEnoughExcerpt")
                db.executemany("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                               [(spec["accession"], i, text) for i, text in enumerate(texts, 100)])
            search.build_passages(db)
        cls.catalog = folder / "companies.json"
        cls.aliases = folder / "aliases.json"
        cls.catalog.write_text(json.dumps(dict(v=1, source=dict(catalog_sha256="a"*64, submissions=10), companies=catalog)))
        cls.aliases.write_text(json.dumps(dict(v=1, common_words=[], ticker_words=[], names={},
                                               sectors={"fabricators": [LABEL, "Equipment"]})))

    def setUp(self):
        self.provider_type = rf.WorkflowProvider
        self.table = companies.load(store_path=self.store_path, companies_path=self.catalog, aliases_path=self.aliases)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger = Ledger(folder / "ledger.sqlite")
        app = server_mcp.build_app(self.store_path, self.ledger, "fixture", clock=lambda: NOW, companies=self.table)
        server = self.enterContext(TestClient(app))

        def send(request):
            response = server.request(request.method, request.url.raw_path.decode(), headers=dict(request.headers),
                                      content=request.content)
            return httpx2.Response(response.status_code, headers=dict(response.headers), content=response.content)

        def client(headers):
            return httpx2.AsyncClient(headers=headers, transport=httpx2.MockTransport(send))

        self.enterContext(patch.object(standin, "create_mcp_http_client", client))
        self.number = 0

    def workflow(self, question="What changed?", given=("ZX",), helpers=None, inner=None, **models):
        self.number += 1
        qid = f"q-{self.number}"
        self.qid = qid
        # The key-figure lookups made for every in-scope company need room: size the ledger as
        # the workflow does.
        derived = rf.workflow_budget(self.table, question, list(given), rf.Bounds())
        # Named companies are always in scope; the page's selection only adds to them.
        scope_tickers = (companies.effective_scope(companies.resolve(self.table, question), given)["tickers"]
                         if given else tuple(given))
        self.ledger.open_question(qid, "key-" + qid, Scope(tuple(scope_tickers), FORMS), derived["max_tool_calls"],
                                  derived["max_result_chars"], 60, NOW, per_call=32000)
        self.helpers = helpers or Helpers()
        self.inner = inner or Inner()
        settings = {s + "_model": MODEL for s in ("needs", "judge", "enough")}
        settings.update(models)
        self.provider = self.provider_type(self.inner, self.table, self.helpers, settings)
        self.question = question
        line = ", ".join(given) if given else " (chosen by the workflow from the question)"
        self.prefix = f"{question}\n\nCompanies in scope: {line}.\nForms in scope: {', '.join(FORMS)}."
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        request = ask.build_request(self.prefix, "fixture workflow instructions", "http://testserver/mcp",
                                    "fixture", "key-" + qid, ["get_facts", "search_text"], schema)
        instructions, reply_format = request["instructions"], copy.deepcopy(request["text"]["format"])
        response = self.provider.create_response(request)
        self.assertEqual((len(self.inner.requests), self.provider.calls), (1, 1))
        self.assertNotIn("tools", self.inner.requests[0])
        self.assertEqual(self.inner.requests[0]["instructions"], instructions)
        self.assertEqual(self.inner.requests[0]["text"]["format"], reply_format)
        self.assertEqual(set(response), {"output", "usage", "workflow"})
        self.assertEqual(response["usage"], USAGE)
        self.trace = response["workflow"]
        self.assertEqual(set(self.trace), ROOT_KEYS)
        self.sent = self.inner.requests[0]["input"]
        self.entries = self.ledger.entries(qid)
        self.assertEqual([(e["tool"], e["arguments"], e["payload"]) for e in self.entries
                          if e["disposition"] != "served"], [])
        return response

    def calls(self, name):
        return [e for e in self.entries if e["tool"] == name]

    def key_figure_sequences(self):
        """Sequence numbers of the key-figure lookups (needs k1...) that the workflow adds
        for every in-scope company, beside the needs a test supplies."""
        return {a["sequence"] for r in self.trace["rounds"] for a in r["actions"]
                if (a["need"] or "").startswith("k")}

    def model_calls(self, name):
        """Calls to `name` that are not key-figure lookups."""
        standard = self.key_figure_sequences()
        return [e for e in self.calls(name) if e["sequence"] not in standard]

    def key_figure_calls(self):
        standard = self.key_figure_sequences()
        return [e for e in self.calls("get_facts") if e["sequence"] in standard]

    def passage_unmet(self):
        """Unmet needs other than key figures, which the fixture store mostly lacks."""
        return [u for u in self.trace["unmet"] if not u["need"].startswith("k")]

    def passages_missing(self):
        """The lines of the answer input's missing list that are not key figures."""
        lines = self.sent.split(MISSING)[1].strip().splitlines()
        return [line for line in lines if line.split(": ", 1)[-1] not in rf.KEY_METRICS]

    def assert_logged_actions(self):
        actions = [a for r in self.trace["rounds"] for a in r["actions"]]
        entries = [e for e in self.entries if e["tool"] != "select_evidence"]
        self.assertEqual([(a["sequence"], a["tool"], a["arguments"]) for a in actions],
                         [(e["sequence"], e["tool"], e["arguments"]) for e in entries])


class GatheringTests(WorkflowCase):
    def test_given_resolved_proposed_and_sector_precedence(self):
        cases = [
            ("Willow market?", ["ZX"], ["YX"], [], "resolved", ["WX"]),
            ("Willow market?", [], ["YX"], [], "resolved", ["WX"]),
            ("What about fabricators?", [], ["YX"], [], "proposed", ["YX"]),
            ("What about Semiconductors?", [], [], [], "sector", TICKERS[:8]),
            ("What changed?", [], [], [LABEL], "sector", TICKERS[:8]),
        ]
        for question, given, proposed, labels, how, tickers in cases:
            with self.subTest(how=how, question=question):
                self.workflow(question, given, Helpers(companies=proposed, sectors=labels))
                scope = self.trace["scope"]
                self.assertEqual(scope["how"], how)
                self.assertCountEqual(scope["tickers"], tickers)
                expected = [{"tickers": [t], "k": 20, "chars": 1200, "query": TOPIC} for t in tickers]
                self.assertCountEqual([e["arguments"] for e in self.calls("search_text")], expected)

    def test_nine_given_companies_stay_within_eight(self):
        self.workflow(given=TICKERS[:9])
        kept = self.trace["scope"]["tickers"]
        self.assertEqual(len(set(kept)), 8)
        self.assertTrue(set(kept).issubset(TICKERS[:9]))
        self.assertCountEqual([e["arguments"]["tickers"] for e in self.calls("search_text")], [[t] for t in kept])
        self.assertCountEqual([e["ticker"] for e in self.trace["selected"]], kept)

    def test_theme_and_large_sector_candidate_search(self):
        """Themes use search hits and oversized sectors use annual revenue."""
        # Only this test needs discovery passages. Restore the shared class store
        # after the real MCP server has served the three questions.
        backup = Path(self.enterContext(tempfile.TemporaryDirectory())) / "store.sqlite"
        shutil.copyfile(self.store_path, backup)
        self.addCleanup(shutil.copyfile, backup, self.store_path)
        with closing(sqlite3.connect(self.store_path)) as db, db:
            for phrase, counts in [
                ("market theme tariffs", {"ZX": 1, "YX": 3, "WX": 16, "VX": 2, "UX": 1, "TX": 1, "SX": 1, "RX": 5}),
                ("import duties", {"VX": 1, "UX": 1, "TX": 1, "SX": 1, "RX": 5, "QX": 1}),
            ]:
                for ticker, count in counts.items():
                    accession, = db.execute("SELECT accession FROM filing WHERE ticker = ?", (ticker,)).fetchone()
                    first, = db.execute("SELECT MAX(ordinal) + 1 FROM block WHERE accession = ?",
                                        (accession,)).fetchone()
                    db.executemany("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                                   [(accession, first + n, f"{phrase} {n}") for n in range(count)])
            search.build_passages(db)

        first_hits = [("WX", 16, 5, 1), ("YX", 3, 2, 1), ("ZX", 1, 1, 1)]
        for question, members, phrases, query in [
            ("Who discusses tariffs?", [], ["market theme", "import duties"], "market theme"),
            ("What are tariffs?", [], [], "tariffs"),
            ("What about fabricators?", TICKERS[:9], ["market theme"], "market theme"),
        ]:
            with self.subTest(question=question):
                needs = [need(), need(2, kind="fact", metric="revenue", topic=None)]
                response = self.workflow(question, [], Helpers(needs, phrases=phrases))
                searches = self.calls("search_text")
                facts = self.model_calls("get_facts")
                key_facts = self.key_figure_calls()
                if members:
                    sizing, facts = facts[:len(members)], facts[len(members):]
                    self.assertCountEqual([e["arguments"] for e in sizing], [
                        {"tickers": [t], "metric": "revenue", "span": "year"} for t in members
                    ])
                    self.assertEqual(self.trace["rounds"][0]["actions"][:len(members)], [
                        {"need": None, "tool": "get_facts", "arguments": e["arguments"],
                         "sequence": e["sequence"]} for e in sizing
                    ])
                    order = list(reversed(members))[:8]
                    scope = self.trace["scope"]
                    self.assertEqual((scope["how"], scope["tickers"], scope["candidates"]),
                                     ("sector_largest", order, []))
                    self.assertEqual([r["ticker"] for r in scope["largest"]["kept"]], order)
                    self.assertEqual([r["ticker"] for r in scope["largest"]["dropped"]], ["ZX"])
                    rest = searches
                else:
                    passes = [dict(query=query, k=20, chars=300)]
                    rows = first_hits
                    if len(phrases) == 2:
                        passes.append(dict(query="import duties", k=20, chars=300))
                        # Nine companies have hits. QX, at rank 30, misses the eight-company cut.
                        rows = [first_hits[0], ("RX", 5, 25, 2), *first_hits[1:], ("VX", 1, 21, 2),
                                ("UX", 1, 22, 2), ("TX", 1, 23, 2), ("SX", 1, 24, 2)]
                    order = [t for t, _, _, _ in rows]
                    self.assertEqual([e["arguments"] for e in searches[:len(passes)]], passes)
                    actions = self.trace["rounds"][0]["actions"][:len(passes)]
                    self.assertEqual([(a["need"], a["tool"], a["arguments"], a["sequence"]) for a in actions],
                                     [(None, "search_text", args, e["sequence"]) for args, e in zip(passes, searches)])
                    self.assertEqual(self.trace["scope"]["tickers"], order)
                    self.assertEqual(self.trace["scope"]["how"], "candidate_search")
                    candidates = [{"ticker": t, "hits": hits, "best_rank": rank, "pass": p}
                                  for t, hits, rank, p in rows]
                    self.assertEqual(self.trace["scope"]["candidates"], candidates)
                    rest = searches[len(passes):]
                self.assertCountEqual([e["arguments"] for e in rest],
                                      [dict(tickers=[t], k=20, chars=1200, query=TOPIC) for t in order])
                scope_line = ", ".join(f"{t} ({NAMES[t]})" for t in order[:8])
                self.assertIn(f"Companies in scope: {scope_line} (chosen by the workflow from the question).", self.sent)
                selects = self.calls("select_evidence")
                self.assertCountEqual([e["handles"] for e in selects], [e["handles"][:1] for e in rest])
                self.assertCountEqual([e["arguments"]["tickers"] for e in facts], [[t] for t in order[:8]])
                wire = response["output"][:-1]
                self.assertEqual(response["output"][-1], MESSAGE)
                self.assertCountEqual([(i["type"], i["name"], i["output"]) for i in wire],
                                      [("mcp_call", e["tool"], e["payload"]) for e in selects + facts + key_facts])
                citable = {h for e in selects + facts + key_facts for h in e["handles"]}
                self.assertEqual(set(receipt.served_evidence(response, self.entries)), citable)
                # Each company in scope also gets the key figures the needs do not ask for:
                # not revenue, which need n2 covers.
                self.assertCountEqual([e["arguments"]["tickers"] for e in key_facts],
                                      [[t] for t in order[:8] for _ in rf.KEY_METRICS[1:]])
                for e in selects + facts + key_facts:
                    self.assertIn(e["payload"], self.sent)
                for handle in {h for e in searches for h in e["handles"]} - citable:
                    self.assertNotIn(handle, self.sent)

    def test_passages_facts_and_calculations_per_need(self):
        needs = [need(topic=None), need(2, "YX", RETRY), need(3, kind="fact", metric="revenue", topic=None),
                 need(4, "ZX", None, "calculated", "free_cash_flow", "Q1 2025")]
        for question, span in [("Zinnia and Yarrow annual results?", "year"),
                               ("Zinnia and Yarrow quarter results?", "quarter")]:
            with self.subTest(span=span):
                self.workflow(question, ["ZX", "YX"], Helpers(needs, phrases=[TOPIC]))
                actions = [a for a in self.trace["rounds"][0]["actions"] if not a["need"].startswith("k")]
                self.assert_logged_actions()
                self.assertCountEqual([(a["need"], a["arguments"]) for a in actions if a["tool"] == "search_text"],
                    [("n1", dict(tickers=[t], query=TOPIC, k=20, chars=1200)) for t in ("ZX", "YX")] +
                    [("n2", dict(tickers=["YX"], query=RETRY, k=20, chars=1200))])
                self.assertCountEqual([(a["need"], a["arguments"]["tickers"], a["arguments"]["metric"],
                                        a["arguments"]["span"]) for a in actions if a["tool"] == "get_facts"],
                                      [("n3", [t], "revenue", span) for t in ("ZX", "YX")] +
                                      [("n4", ["ZX"], "free_cash_flow", "quarter")])

    def test_facts_for_an_explicit_period_end(self):
        helpers = Helpers([need(kind="fact", topic=None, metric="revenue", period="2026-01-25")])
        self.workflow("What was Zinnia revenue for the year ended January 25, 2026?", ["ZX"], helpers)
        entry, = self.model_calls("get_facts")
        self.assertEqual(entry["arguments"], dict(tickers=["ZX"], metric="revenue", span="year",
                                                  period_end="2026-01-25"))
        self.assertTrue(entry["handles"])

    def test_model_scope_and_unknown_metric_are_applied_once(self):
        helpers = Helpers(companies=["Yarrow"], unknown_metrics=["branch_visits"])
        self.workflow("Who discusses the issue?", [], helpers)
        self.assertEqual([m for m, _ in helpers.calls["needs"]], [MODEL])
        self.assertEqual(self.trace["scope"]["tickers"], ["YX"])
        unknown = self.trace["needs"]["unknown_metrics"]
        self.assertEqual([u["metric"] if isinstance(u, dict) else u for u in unknown], ["branch_visits"])
        self.assertNotIn("branch_visits", json.dumps([e["arguments"] for e in self.entries]))
        self.assertNotIn("branch_visits", self.sent)
        self.assertEqual(self.trace["needs"]["status"], "scored")


class SelectionTests(WorkflowCase):
    def test_graded_batches_selection_answer_and_receipt(self):
        def rank(user):
            # Intentionally interleave grades. The six selected handles have a different
            # order from the search, and 14 genuinely served passages stay uncitable.
            pairs = [(17, "related"), (18, "answers"), (3, "part"), (9, "answers"),
                     (10, "related"), (4, "part"), (1, "related")]
            return {"items": [dict(n=n, grade=g) for n, g in pairs], "none_answer": False}

        needs = [need(), need(2, kind="fact", metric="revenue", topic=None)]
        helpers = Helpers(needs, [verdict("enough", row(1), row(2))], rank)
        response = self.workflow("Compare the filings.", ["ZX", "YX"], helpers)
        rounds = self.trace["rounds"]
        self.assertEqual(len(rounds), 1)
        self.assertEqual(rounds[0]["n"], 1)
        self.assert_logged_actions()
        self.assertEqual(self.trace["stopped"], "enough")
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual({k: len(v) for k, v in helpers.calls.items()}, {"needs": 1, "judge": 2, "enough": 1})
        batches = []
        for m, user in helpers.calls["judge"]:
            self.assertEqual(m, MODEL)
            headers = re.findall(r"^\[(\d+)\] (.*?) \((\w+)\), form (\S+), filed (\S+)$", user, re.M)
            self.assertEqual([int(h[0]) for h in headers], list(range(1, 21)))
            self.assertEqual(len({h[2] for h in headers}), 1)
            ticker = headers[0][2]
            batches.append(ticker)
            gathered, = [e for e in self.calls("search_text") if e["arguments"]["tickers"] == [ticker]]
            chunks = re.split(r"^\[\d+\] [^\n]+\n", user, flags=re.M)
            prompt = user
            for header, chunk, item in zip(headers, chunks[1:], json.loads(gathered["payload"])["items"], strict=True):
                self.assertEqual(header[1:], (NAMES[ticker], ticker, item["form"], item["filed"]))
                self.assertTrue(chunk.lstrip().startswith(item["text"][:1200]), header)
                prompt = prompt.replace(item["text"][:1200], "")
            self.assertIn(TOPIC, prompt)
        self.assertCountEqual(batches, ["ZX", "YX"])
        self.assertEqual(len(rounds[0]["judged"]), 2)
        self.assertEqual(min(b["batch"] for b in rounds[0]["judged"]), 1)
        present = {}
        selected = {}
        for gathered in self.calls("search_text"):
            ticker, = gathered["arguments"]["tickers"]
            handles = gathered["handles"]
            self.assertEqual(len(handles), 20)
            kept = [handles[i-1] for i in (18, 9, 3, 4, 17, 10)]
            grades = {18: "answers", 9: "answers", 3: "part", 4: "part", 17: "related", 10: "related", 1: "related"}
            batch, = [b for b in rounds[0]["judged"] if b["ticker"] == ticker]
            self.assertEqual((batch["sequence"], batch["status"], batch["model"], batch["rubric"], batch["none_answer"]),
                             (gathered["sequence"], "scored", MODEL, "judge-1", False))
            self.assertEqual(batch["usage"], {"input_tokens": 10, "output_tokens": 2})
            self.assertEqual(Decimal(batch["cost_usd"]), Decimal("0.001"))
            self.assertEqual(batch["grades"], [dict(handle=h, grade=grades.get(i, "not relevant"))
                                                for i, h in enumerate(handles, 1)])
            selected[ticker] = kept
            present[ticker] = set(handles)
        self.assertEqual(Decimal(self.trace["cost_usd"]), Decimal("0.004"))
        selects = self.calls("select_evidence")
        self.assertEqual(len(selects), 2)
        self.assertCountEqual(self.trace["selected"], [
            {"ticker": t, "handles": hs, "sequence": next(e["sequence"] for e in selects if e["handles"] == hs)}
            for t, hs in selected.items()])
        for e in selects:
            self.assertEqual(e["arguments"], {"handles": e["handles"]})

        output = response["output"]
        self.assertEqual(output[-1], MESSAGE)
        wire = output[:-1]
        self.assertTrue(all(i["type"] == "mcp_call" and i["status"] == "completed" for i in wire))
        served = selects + self.calls("get_facts")
        self.assertCountEqual([(i["name"], i["arguments"], i["output"]) for i in wire],
                              [(e["tool"], canonical(e["arguments"]).decode(), e["payload"]) for e in served])
        citable = receipt.served_evidence(response, self.entries)
        facts = {h for e in self.calls("get_facts") for h in e["handles"]}
        self.assertTrue(facts)
        self.assertEqual(set(citable), facts | set(selected["ZX"] + selected["YX"]))
        for t, hs in present.items():
            self.assertTrue((hs - set(selected[t])).isdisjoint(citable))

        # W9 fixes the lines and their contents. Blank separators, company order and
        # whether display numbering restarts per company are not specified.
        self.assertTrue(self.sent.startswith(self.prefix + "\n"))
        lines = [s for s in self.sent[len(self.prefix):].splitlines() if s]
        # Nothing is missing but the key figures the fixture store lacks (revenue is need n2).
        at = lines.index(MISSING)
        self.assertCountEqual(lines[at + 1:], [f"{t}: {m}" for t in ("ZX", "YX") for m in rf.KEY_METRICS[1:]])
        blocks = defaultdict(list)
        company = None
        body = iter(lines[:at])
        for line in body:
            if line in [f"Evidence for {NAMES[t]} ({t}):" for t in selected]:
                company = re.fullmatch(r"Evidence for .+ \((\w+)\):", line)[1]
                self.assertNotIn(company, blocks)
                blocks[company] = []
            else:
                self.assertIsNotNone(company)
                header = re.fullmatch(r"call \d+: (get_facts|select_evidence) (.+)", line)
                self.assertIsNotNone(header, line)
                blocks[company].append((header[1], header[2], next(body)))
        self.assertEqual(set(blocks), set(selected))
        for t in selected:
            own = [e for e in served if e["arguments"].get("tickers") == [t] or e["handles"] == selected[t]]
            self.assertCountEqual(blocks[t], [(e["tool"], canonical(e["arguments"]).decode(), e["payload"]) for e in own])

    def test_empty_forward_list_and_unmet_lines(self):
        def rank(user):
            keep = "(ZX), form" in user
            return {"items": [{"n": 2, "grade": "part"}] if keep else [], "none_answer": not keep}
        needs = [need(1, "ZX"), need(2, "YX", RETRY), need(3, "YX", None, "fact", "capex")]
        stop = verdict("cannot_answer", row(1), row(2, "not_met", "give_up"), row(3, "not_met", "give_up"))
        self.workflow("Zinnia and Yarrow results?", ["ZX", "YX"], Helpers(needs, [stop], rank))
        self.assertEqual(len(self.trace["rounds"]), 1)
        self.assertEqual(self.trace["stopped"], "cannot_answer")
        self.assertEqual([e["ticker"] for e in self.trace["selected"]], ["ZX"])
        self.assertEqual(len(self.calls("select_evidence")), 1)
        self.assertCountEqual(self.passage_unmet(), [
            dict(need="n1", ticker="ZX", topic=TOPIC, metric=None),
            dict(need="n2", ticker="YX", topic=RETRY, metric=None),
            dict(need="n3", ticker="YX", topic=None, metric="capex")])
        self.assertEqual(self.sent.count(MISSING), 1)
        self.assertCountEqual(self.passages_missing(), ["ZX: " + TOPIC, "YX: " + RETRY, "YX: capex"])
        self.assertIn("Evidence for Yarrow (YX):", self.sent)

    def test_two_topics_do_not_form_an_oversized_judge_batch(self):
        helpers = Helpers([need(topic=TOPIC), need(2, topic=RETRY)])
        self.workflow(helpers=helpers)
        self.assertCountEqual([len(e["handles"]) for e in self.calls("search_text")], [20, 20])
        sizes = [len(re.findall(r"^\[\d+\] ", user, re.M)) for _, user in helpers.calls["judge"]]
        self.assertTrue(sizes)
        self.assertTrue(all(1 <= size <= 20 for size in sizes), sizes)
        self.assertLessEqual(sum(sizes), 20)
        self.assertCountEqual(sizes, [len(b["grades"]) for b in self.trace["rounds"][0]["judged"]])

    def test_two_topics_within_budget_grade_every_result_and_share_one_selection(self):
        topics = ["lease renewals", "deposit flows"]
        def rank(user):
            count = len(re.findall(r"^\[\d+\] ", user, re.M))
            return {"items": [dict(n=i, grade="part") for i in range(1, min(count, 6) + 1)], "none_answer": False}

        helpers = Helpers([need(i, topic=topic) for i, topic in enumerate(topics, 1)], rank=rank)
        response = self.workflow(helpers=helpers)
        searches = self.calls("search_text")
        self.assertCountEqual([(e["arguments"]["query"], len(e["handles"])) for e in searches],
                              [(topic, 8) for topic in topics])
        items = {p["handle"]: p for e in searches for p in json.loads(e["payload"])["items"]}
        batches = self.trace["rounds"][0]["judged"]
        grades = [g for batch in batches for g in batch["grades"]]
        self.assertCountEqual([g["handle"] for g in grades], list(items))
        for batch in batches:
            self.assertIs(type(batch["batch"]), int)
            self.assertGreaterEqual(batch["batch"], 1)
        for _, message in helpers.calls["judge"]:
            # The topic itself occurs in the filing text. Remove that text before
            # checking which topics the judge was asked to consider.
            prompt = message
            included = set()
            for e in searches:
                for h in e["handles"]:
                    passage = items[h]["text"]
                    if passage in message:
                        included.add(e["arguments"]["query"])
                        prompt = prompt.replace(passage, "")
            self.assertTrue(included)
            for topic in included:
                self.assertIn(topic, prompt)
        selection, = self.calls("select_evidence")
        handles = selection["handles"]
        self.assertEqual(len(set(handles)), 6)
        self.assertTrue(set(handles) <= {g["handle"] for g in grades if g["grade"] == "part"})
        self.assertEqual(self.trace["selected"], [dict(ticker="ZX", handles=handles, sequence=selection["sequence"])])
        key_handles = {h for e in self.key_figure_calls() for h in e["handles"]}
        self.assertEqual(set(receipt.served_evidence(response, self.entries)), set(handles) | key_handles)

    def test_unscored_batch_keeps_first_six_without_changing_other_company(self):
        def rank(user):
            return None if "(ZX), form" in user else {"items": [dict(n=9, grade="part")], "none_answer": False}
        self.workflow(given=["ZX", "YX"], helpers=Helpers(rank=rank))
        self.assertEqual(len(self.helpers.calls["judge"]), 2)
        entries = {e["arguments"]["tickers"][0]: e["handles"] for e in self.calls("search_text")}
        batches = {b["ticker"]: b for b in self.trace["rounds"][0]["judged"]}
        self.assertEqual(batches["ZX"]["status"], "unscored")
        self.assertEqual(batches["YX"]["status"], "scored")
        self.assertEqual(batches["ZX"]["grades"], [dict(handle=h, grade="unscored") for h in entries["ZX"]])
        self.assertEqual({e["ticker"]: e["handles"] for e in self.trace["selected"]},
                         {"ZX": entries["ZX"][:6], "YX": [entries["YX"][8]]})

    def test_configured_helpers_are_routed_to_their_steps(self):
        helpers = Helpers()
        models = {s + "_model": "fixture-" + s for s in ("needs", "judge", "enough")}
        self.workflow(helpers=helpers, **models)
        for step in ("needs", "judge", "enough"):
            expected = models[step + "_model"]
            self.assertEqual([m for m, user in helpers.calls[step]], [expected])
            self.assertEqual(self.trace["settings"][step + "_model"], expected)

    def test_code_needs_and_code_enough(self):
        self.workflow("Zinnia sales?", ["ZX"], needs_model="none", enough_model="none")
        self.assertFalse(self.helpers.calls["needs"])
        self.assertFalse(self.helpers.calls["enough"])
        self.assertEqual(self.trace["needs"]["status"], "code")
        self.assertEqual([e["arguments"]["metric"] for e in self.model_calls("get_facts")], ["revenue"])
        self.assertEqual([e["arguments"]["metric"] for e in self.key_figure_calls()], list(rf.KEY_METRICS[1:]))
        self.assertNotIn("zinnia", self.calls("search_text")[0]["arguments"]["query"].casefold())
        self.assertEqual(self.trace["rounds"][0]["enough"]["status"], "code")

    def test_unscored_needs_preserve_reason_and_use_code_needs(self):
        helpers = Helpers()
        helpers.proposal = None
        self.workflow("What sales did Zinnia report?", ["ZX"], helpers, enough_model="none")
        self.assertEqual(len(helpers.calls["needs"]), 1)
        self.assertEqual(self.trace["needs"]["status"], "unscored")
        self.assertEqual(self.trace["needs"]["reason"], "stop_reason: max_tokens")
        self.assertEqual([e["arguments"]["metric"] for e in self.model_calls("get_facts")], ["revenue"])
        passage, = self.calls("search_text")
        self.assertEqual(passage["arguments"]["tickers"], ["ZX"])
        self.assertNotIn("zinnia", passage["arguments"]["query"].casefold())

    def test_all_helpers_off_still_answers(self):
        """DELIBERATE PIN on builds with RF13. Unjudged evidence still reaches the answer."""
        self.workflow(TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        self.assertFalse(self.helpers.calls)
        self.assertEqual(self.calls("select_evidence")[0]["handles"], self.calls("search_text")[0]["handles"][:6])
        only_round, = self.trace["rounds"]
        rows = only_round["enough"]["needs"]
        self.assertEqual([r["state"] for r in rows if r["id"] == "n1"], ["not_judged"])
        # The passage need is not unmet. The round asks for more only because the fixture
        # store lacks four of the five key figures, which are always asked for.
        self.assertEqual(only_round["enough"]["verdict"], "gather_more")
        self.assertEqual({r["id"] for r in rows if r["state"] == "not_met"}, {"k2", "k3", "k4", "k5"})
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual(self.passages_missing(), [])
        self.assertNotRegex(self.sent.casefold(), r"not[_ ]judged")

    def test_code_enough_counts_a_value_and_a_related_passage(self):
        helpers = Helpers([need(), need(2, kind="fact", topic=None, metric="revenue")],
                          rank=lambda _: {"items": [dict(n=1, grade="related")], "none_answer": True})
        self.workflow(helpers=helpers, enough_model="none")
        self.assertFalse(helpers.calls["enough"])
        enough = self.trace["rounds"][0]["enough"]
        self.assertEqual((enough["status"], enough["verdict"]), ("code", "gather_more"))
        self.assertCountEqual([(r["id"], r["state"]) for r in enough["needs"] if r["id"] in ("n1", "n2")],
                              [("n1", "not_met"), ("n2", "met")])
        # The refetch rule gives "office exposure" again. RF9 requires a different query.
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(self.passage_unmet(), [dict(need="n1", ticker="ZX", topic=TOPIC, metric=None)])
        self.assertEqual(self.passages_missing(), ["ZX: " + TOPIC])

    def test_code_enough_status_without_a_value_leaves_the_fact_unmet(self):
        missing = need(kind="fact", metric="capex", topic=None, period="2026-01-25")
        self.workflow(helpers=Helpers([missing]), enough_model="none")
        self.assertFalse(self.helpers.calls["enough"])
        entry, = self.model_calls("get_facts")
        items = json.loads(entry["payload"])["items"]
        self.assertTrue(items)
        self.assertTrue(all(p["kind"] == "status" and p["status"] for p in items))
        only_round, = self.trace["rounds"]
        enough = only_round["enough"]
        self.assertEqual((enough["status"], enough["verdict"]), ("code", "gather_more"))
        self.assertEqual([(r["id"], r["state"]) for r in enough["needs"] if r["id"] == "n1"], [("n1", "not_met")])
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(self.passage_unmet(), [dict(need="n1", ticker="ZX", topic=None, metric="capex")])
        self.assertEqual(self.passages_missing(), ["ZX: capex"])

    def test_inner_error_and_counters_pass_through(self):
        error = RuntimeError("fixture answer failed")
        inner = Inner(error)
        with self.assertRaises(RuntimeError) as caught:
            self.workflow(inner=inner)
        self.assertIs(caught.exception, error)
        self.assertEqual((self.provider.calls, self.provider.last_error), (inner.calls, "transport"))
        self.assertEqual(len(inner.requests), 1)


class LoopTests(WorkflowCase):
    def workflow_clock(self):
        """Advance workflow time alone, including when RF reads a standard clock directly."""
        elapsed = [0]
        def clock():
            return 1000 + elapsed[0]

        class VirtualDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(clock(), tz)

        # These are module-local replacements. Patching process-wide time would
        # also advance the ledger and the MCP transport's own timeout clocks.
        funcs = (time.monotonic, time.perf_counter, time.time)
        for name, source in list(vars(rf).items()):
            if source is time:
                replacement = SimpleNamespace(**(vars(time) | dict(monotonic=clock, perf_counter=clock, time=clock)))
            elif any(source is func for func in funcs):
                replacement = clock
            elif source is datetime:
                replacement = VirtualDateTime
            elif source is datetime_module:
                replacement = SimpleNamespace(**(vars(datetime_module) | {"datetime": VirtualDateTime}))
            else:
                continue
            self.enterContext(patch.object(rf, name, replacement))
        return elapsed, clock

    def test_terminal_verdict_with_a_valid_retry_preserves_the_missing_company(self):
        def rank(prompt):
            grades = [{"n": 1, "grade": "answers"}]
            if "(ZX), form" in prompt:
                grades.append({"n": 2, "grade": "part"})
            return {"items": grades, "none_answer": False}

        for stop in ("enough", "cannot_answer"):
            with self.subTest(verdict=stop):
                needs = [need(1, "ZX"), need(2, "YX")]
                reply = verdict(stop, row(1), row(2, "not_met", "search", RETRY))
                retries = stop == "enough"
                replies = [reply, reply] if retries else [reply]
                # Two rounds: with the default three, a second reply of "enough" would be followed by a third round.
                self.workflow("Compare Zinnia and Yarrow.", ["ZX", "YX"], Helpers(needs, replies, rank), bounds={"rounds": 2})
                self.assertEqual(self.trace["stopped"], "bounds" if retries else "cannot_answer")
                self.assertEqual(len(self.trace["rounds"]), len(replies))
                self.assertEqual(len(self.helpers.calls["enough"]), len(replies))
                queries = [TOPIC, TOPIC, RETRY] if retries else [TOPIC, TOPIC]
                self.assertCountEqual([e["arguments"]["query"] for e in self.calls("search_text")], queries)
                self.assertEqual(self.passage_unmet(), [dict(need="n2", ticker="YX", topic=TOPIC, metric=None)])
                self.assertEqual(self.passages_missing(), ["YX: " + TOPIC])

    def test_enough_receives_cumulative_evidence_for_its_own_need_and_round(self):
        from filingqa import model_steps
        needs = [need(1, "ZX", "lease renewals"), need(2, "YX", "deposit flows"),
                 need(3, "ZX", None, "fact", "revenue"), need(4, "YX", None, "fact", "capex", "2026-01-25")]
        helpers = Helpers(needs, [verdict("gather_more", row(1, "not_met", "search", RETRY),
                                          row(2), row(3), row(4, "not_met", "give_up")),
                                  verdict("enough", row(1), row(2), row(3), row(4, "not_met", "give_up"))])
        # Capture the public MS3 arguments as well as the actual helper text.
        # W7 specifies the inputs but leaves the prompt's serialization open.
        enough = model_steps.enough
        captured = []
        def capture(*args, **kwargs):
            bound = inspect.signature(enough).bind(*args, **kwargs).arguments
            captured.append((bound["round_no"], bound["rounds_left"], copy.deepcopy(bound["evidence_by_need"])))
            return enough(*args, **kwargs)

        with ExitStack() as patches:
            patches.enter_context(patch.object(model_steps, "enough", capture))
            for name, value in vars(rf).items():
                if value is enough:
                    patches.enter_context(patch.object(rf, name, capture))
            self.workflow("Compare Zinnia and Yarrow.", ["ZX", "YX"], helpers, bounds={"rounds": 2})

        self.assertEqual([(n, left) for n, left, _ in captured], [(1, 1), (2, 0)])
        entries = {e["sequence"]: json.loads(e["payload"])["items"] for e in self.entries}
        expected = defaultdict(list)
        ignored = set()
        def identity(item):
            return item["ticker"], item.get("handle"), item.get("value"), item.get("status")

        for r, (_, _, evidence), (_, message) in zip(self.trace["rounds"], captured, helpers.calls["enough"], strict=True):
            for a in r["actions"]:
                items = entries[a["sequence"]]
                if not a["need"].startswith("k"):  # the fixture store lacks most key figures
                    self.assertTrue(items)
                if a["tool"] == "search_text":
                    for p in items[1:]:
                        ignored.update((p["handle"], p["text"][:300]))
                    expected[a["need"]].append(items[0])
                else:
                    expected[a["need"]].extend(items)
            self.assertIn(self.question, message)
            self.assertNotIn("BeyondTheEnoughExcerpt", message)
            for excluded in ignored:
                self.assertNotIn(excluded, message)
            for id_, items in expected.items():
                self.assertCountEqual([identity(p) for p in evidence[id_]], [identity(p) for p in items])
                for p in items:
                    for token in (id_, p["ticker"], p.get("handle"), p.get("text", "")[:300],
                                  p.get("value"), p.get("status")):
                        if token is not None and token != "":
                            self.assertIn(str(token), message)

    def test_only_valid_next_actions_for_unmet_needs_run(self):
        needs = [need(i, t, TOPIC) for i, t in enumerate(TICKERS[:7], 1)]
        first = verdict("gather_more", row(1, "not_met", "search", RETRY),
                        row(1, "not_met", "search", "changed reserves"), row(2, "met", "search", "skip met need"),
                        row(3, "not_met", "give_up"), row(4, "not_met", "search", TOPIC),
                        row(5, "not_met", "other_form", "8-K"), row(6, "not_met", "other_period", "nonsense"),
                        row(7, "not_met", "search", RETRY), row(99, "not_met", "search", "stray search"))
        # The duplicate suggestions agree on the need, so either valid phrase may win.
        second = verdict("enough", *(row(i) for i in range(1, 8)))
        question = "Compare " + ", ".join(NAMES[t] for t in TICKERS[:7]) + "."
        helpers = Helpers(needs, [first, second])
        self.workflow(question, TICKERS[:7], helpers, bounds={"rounds": 2})
        self.assertEqual(len(helpers.calls["enough"]), 2)
        self.assertEqual(self.trace["stopped"], "enough")
        r1, r2 = self.trace["rounds"]
        self.assertEqual(self.passage_unmet(), [])
        self.assertEqual(self.passages_missing(), [])
        self.assertEqual((r1["n"], r2["n"]), (1, 2))
        self.assertTrue(r1["enough"]["dropped"])
        self.assertCountEqual([a["need"] for a in r2["actions"]], ["n1", "n7"])
        for a in r2["actions"]:
            n = int(a["need"][1:])
            self.assertEqual((a["tool"], a["arguments"]["tickers"]), ("search_text", [TICKERS[n-1]]))
            self.assertIn(a["arguments"]["query"], [RETRY, "changed reserves"] if n == 1 else [RETRY])
        self.assert_logged_actions()

    def test_valid_other_period_retries_the_unmet_fact_only(self):
        needs = [need(), need(2, "ZX", None, "fact", "revenue", "2024-01-25")]
        helpers = Helpers(needs, [verdict("gather_more", row(1), row(2, "not_met", "other_period", "2026-01-25")),
                                  verdict("enough", row(1), row(2))])
        self.workflow("Compare Zinnia filings.", ["ZX"], helpers, bounds={"rounds": 2})
        self.assertEqual((len(helpers.calls["judge"]), len(helpers.calls["enough"])), (1, 2))
        self.assertEqual(self.trace["stopped"], "enough")
        first, second = self.model_calls("get_facts")
        self.assertFalse(first["handles"])
        self.assertTrue(second["handles"])
        self.assertEqual(second["arguments"], dict(tickers=["ZX"], metric="revenue", span="year",
                                                   period_end="2026-01-25"))
        action, = self.trace["rounds"][1]["actions"]
        self.assertEqual((action["need"], action["sequence"]), ("n2", second["sequence"]))
        self.assert_logged_actions()

    def test_no_new_relevant_handle_stops_before_valid_retry(self):
        # The key-figure facts gathered in round 1 are new relevant handles, so round 1 cannot
        # end in "nothing_new": the valid retry runs. In round 2 nothing new is relevant, so
        # the run stops there, before the second retry.
        helpers = Helpers(verdicts=[verdict("gather_more", row(1, "not_met", "search", RETRY)),
                                    verdict("gather_more", row(1, "not_met", "search", "another search"))],
                          rank=lambda _: {"items": [], "none_answer": True})
        self.workflow(helpers=helpers)
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(self.calls("select_evidence"), [])
        self.assertEqual([e["arguments"]["query"] for e in self.calls("search_text")], [TOPIC, RETRY])
        self.assertEqual(self.passages_missing(), ["ZX: " + TOPIC])

    def test_unscored_enough_still_selects_and_answers(self):
        self.workflow(helpers=Helpers(verdicts=[None]))
        self.assertEqual(self.trace["stopped"], "enough_unscored")
        self.assertEqual([r["enough"]["status"] for r in self.trace["rounds"]], ["unscored"])
        self.assertEqual(len(self.calls("select_evidence")), 1)

    def test_two_rounds_eight_companies_sixteen_judges(self):
        ticks = TICKERS[:8]
        needs = [need(i, t) for i, t in enumerate(ticks, 1)]
        more = [verdict("gather_more", *(row(i, "not_met", "search", phrase) for i in range(1, 9)))
                for phrase in (RETRY, "one more search")]
        lock = threading.Lock()
        # Let a fifth simultaneous helper enter if the runner admits it.
        # Bounded or serial runners resume when the first wait times out.
        gates = {phrase: threading.Barrier(5, timeout=1) for phrase in (TOPIC, RETRY)}
        active = peak = 0

        def rank(user):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                phrase = TOPIC if TOPIC + " filing detail" in user else RETRY
                try:
                    gates[phrase].wait()
                except threading.BrokenBarrierError:
                    pass
                grade = "answers" if phrase == TOPIC else "part"
                count = 1 if grade == "answers" else 6
                return {"items": [dict(n=i, grade=grade) for i in range(1, count + 1)], "none_answer": False}
            finally:
                with lock:
                    active -= 1

        helpers = Helpers(needs, more, companies=ticks, rank=rank)
        self.workflow("Compare the market.", [], helpers, bounds={"rounds": 2})
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertLessEqual(peak, 4)
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2])
        self.assertEqual(tuple(len(helpers.calls[s]) for s in ("needs", "judge", "enough")), (1, 16, 2))
        for r in self.trace["rounds"]:
            self.assertCountEqual([b["ticker"] for b in r["judged"]], ticks)
            self.assertEqual([len(b["grades"]) for b in r["judged"]], [20]*8)
        self.assertCountEqual([e["ticker"] for e in self.trace["selected"]], ticks)
        self.assertEqual([len(e["handles"]) for e in self.trace["selected"]], [6] * 8)
        selected = {e["ticker"]: e["handles"] for e in self.trace["selected"]}
        self.assertCountEqual([e["handles"] for e in self.calls("select_evidence")], list(selected.values()))
        for search_entry in self.calls("search_text"):
            if search_entry["arguments"]["query"] == TOPIC:
                ticker, = search_entry["arguments"]["tickers"]
                best = search_entry["handles"][0]
                self.assertIn(best, selected[ticker])
                self.assertIn(best, self.sent)
        self.assertEqual(len(self.passage_unmet()), 8)
        self.assertCountEqual(self.passages_missing(), [t + ": " + TOPIC for t in ticks])

    def check_judge_bound(self, helpers, **settings):
        self.workflow(helpers=helpers, **settings)
        self.assertFalse(self.helpers.calls["judge"])
        self.assertFalse(self.helpers.calls["enough"])
        self.assertEqual(self.trace["stopped"], "bounds")
        search_entry, = self.calls("search_text")
        batch, = self.trace["rounds"][0]["judged"]
        self.assertEqual((batch["status"], batch["reason"]), ("unscored", "bounds"))
        self.assertEqual(batch["grades"], [dict(handle=h, grade="unscored") for h in search_entry["handles"]])
        selection, = self.calls("select_evidence")
        self.assertEqual(selection["handles"], search_entry["handles"][:6])

    def test_estimated_cost_stops_judge_before_charging(self):
        # Still below $5.00. At $4/M even the passage text alone costs more than the balance.
        self.check_judge_bound(Helpers(needs_cost="4.9999"))

    def test_judge_deadline_below_and_at_ninety_seconds(self):
        elapsed, clock = self.workflow_clock()
        real_run = standin.run_calls
        for finish in (89, 90):
            elapsed[0] = 0
            def run(tool, calls):
                result = real_run(tool, calls)
                if any(c["tool"] == "search_text" for c in calls):
                    elapsed[0] = finish
                return result

            with self.subTest(seconds=finish), ExitStack() as stack:
                stack.enter_context(patch.object(standin, "run_calls", run))
                for name, obj in list(vars(rf).items()):
                    if obj is real_run:
                        stack.enter_context(patch.object(rf, name, run))
                if finish == 90:
                    self.check_judge_bound(Helpers(), clock=clock)
                else:
                    self.workflow(clock=clock)
                    self.assertEqual(len(self.helpers.calls["judge"]), 1)

    def test_enough_checks_the_remaining_budget_after_judge(self):
        elapsed, clock = self.workflow_clock()
        for exhausted in ("cost", "seconds"):
            with self.subTest(exhausted=exhausted):
                elapsed[0] = 0
                def rank(user):
                    if exhausted == "seconds":
                        elapsed[0] = 90
                    return {"items": [dict(n=1, grade="answers")], "none_answer": False}

                # The judge is affordable at dispatch. Its reported charge leaves
                # $0.0001, less than the input cost of the next sufficiency check.
                helpers = Helpers(rank=rank, judge_cost="4.9989" if exhausted == "cost" else "0.0010")
                self.workflow(helpers=helpers, clock=clock)
                self.assertEqual(len(helpers.calls["judge"]), 1)
                self.assertFalse(helpers.calls["enough"])
                self.assertEqual(self.trace["stopped"], "bounds")
                self.assertEqual(len(self.calls("select_evidence")), 1)
