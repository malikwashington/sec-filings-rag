"""The W9 response, with real MCP traffic routed through an in-process ASGI app."""
import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import httpx2
from starlette.testclient import TestClient

from filingqa import ask, canonical, retrieve_first, search, server_mcp, standin, store
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.support.s1 import make_corpus, make_filing


NOW = datetime(2026, 12, 1, tzinfo=UTC)
QUESTION = "How do chipmakers describe wafer demand and annual revenue?"
SCOPE = Scope((), ("10-K",))
NAMES = {"ALP": "Alpine", "BIR": "Birch"}
SECTOR = "Semiconductors"
TOPIC = "wafer demand"
MODEL = "claude-opus-5-5"
TOKEN = "workflow-fixture"
URL = "http://testserver/mcp"
MISSING = "Not found in the filings searched (say so; do not fill these):"
RETRY = "order backlog"
# Deliberately interleave grades and reverse some equal-grade passages.
RATINGS = (("unit prices", "related"), ("shipment delays", "part"), ("lead times", "related"),
           ("capacity planning", "answers"), ("inventories", "related"),
           ("new orders", "part"), ("utilization", "answers"))
FORWARDED = ("capacity planning", "utilization", "shipment delays", "new orders",
             "unit prices", "lead times")
RETRY_MARKERS = ("contract renewals", "factory schedules", "supplier orders", "customer deposits")


def make_market(root):
    filings = []
    catalog = []
    for cik, (ticker, name) in enumerate(NAMES.items(), 1):
        filings.append(make_filing(
            f"{cik:010d}-26-000001", ticker=ticker, registrant=name, prior_values=(),
            prose_text=f"Wafer demand appears in the archived glossary for {name}.",
        ))
        catalog.append(dict(cik=cik, name=name, tickers=[ticker], ticker_aliases=[ticker],
                            names=[name.lower()], former_names=[], sic="3674",
                            sic_label="Semiconductors", sector="Information Technology", sub_industry=SECTOR))
    corpus = make_corpus(root, filings)
    path = root / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, path, corpus.accessions)
    with closing(sqlite3.connect(path)) as db, db:
        for filing in filings:
            name = filing["registrant"]
            texts = [f"Wafer demand affected {marker} at {name}."
                     for marker, _ in sorted(RATINGS)]
            texts.append(f"Wafer demand appears in the index of the exhibit for {name}.")
            texts += [f"Order backlog affected {marker} at {name}." for marker in RETRY_MARKERS]
            db.executemany("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                           [(filing["accession"], n, text) for n, text in enumerate(texts, 100)])
        search.build_passages(db)
    catalog_path, aliases_path = root / "companies.json", root / "aliases.json"
    catalog_path.write_bytes(canonical(dict(v=1, source=dict(catalog_sha256="a" * 64, submissions=2),
                                            companies=catalog)))
    aliases_path.write_bytes(canonical(dict(v=1, common_words=[], ticker_words=[], names={},
                                            sectors={"chipmakers": [SECTOR]})))
    return path, catalog_path, aliases_path


def message(refs):
    reply = {"sections": [{"kind": "discussion", "blocks": [
        {"type": "claim", "parts": [{"ref": ref}]} for ref in refs
    ]}], "not_found": []}
    return {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}


def need(id_, company="each", topic=TOPIC, metric=None):
    return dict(id=id_, kind="fact" if metric else "passage", company=company,
                topic=None if metric else topic, metric=metric, period=None)


def state(id_, met=True, search_for=None):
    action = dict(action="search", value=search_for) if search_for else dict(action="give_up", value=None)
    return dict(id=id_, state="met" if met else "not_met", next=None if met else action)


class Helpers:
    def __init__(self):
        self.calls = []
        self.needs = [need("n1"), need("n2", metric="revenue")]
        self.ratings = RATINGS
        self.verdicts = [dict(verdict="enough", needs=[state("n1"), state("n2")])]

    def __call__(self, model, system, user, schema, **options):
        fields = schema["properties"]
        if "unknown_metrics" in fields:
            step = "needs"
            value = dict(companies=[], sectors=[], phrases=[TOPIC], period=None, needs=self.needs, unknown_metrics=[])
        elif "none_answer" in fields:
            step = "judge"
            numbers = {}
            for number, passage in re.findall(r"^\[(\d+)\] (.*?)(?=^\[\d+\] |\Z)", user, re.M | re.S):
                for marker, _ in self.ratings:
                    if marker in passage:
                        numbers[marker] = int(number)
            items = [dict(n=numbers[m], grade=g) for m, g in self.ratings if m in numbers]
            value = dict(items=items, none_answer=not any(r["grade"] in ("part", "answers") for r in items))
        elif "verdict" in fields:
            step = "enough"
            value = self.verdicts.pop(0)
        else:
            raise AssertionError("Unexpected helper schema")
        self.calls.append((step, model, options.get("effort", "low"), user))
        return dict(status="ok", value=value, reason=None, usage={"input_tokens": 9, "output_tokens": 5},
                    cost_usd="0.0001", seconds=0.01)


class Answer:
    usage = {"input_tokens": 71, "output_tokens": 11, "total_tokens": 82}
    last_error = None

    def __init__(self):
        self.calls = 0
        self.inputs = []
        self.extra_ref = None

    def create_response(self, request):
        self.calls += 1
        self.inputs.append(request)
        refs = []
        for line in request["input"].splitlines():
            if line.startswith("{"):
                payload = json.loads(line)
                if payload.get("tool") == "select_evidence":
                    refs.extend(item["handle"] for item in payload["items"])
        if self.extra_ref:
            refs.append(self.extra_ref)
        self.message = message(refs)
        return {"output": [{"type": "reasoning"}, self.message], "usage": self.usage}


class MarketCase(unittest.TestCase):
    def setUp(self):
        from filingqa import companies

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path, catalog, aliases = make_market(self.root)
        self.table = companies.load(store_path=self.path, companies_path=catalog, aliases_path=aliases)
        self.ledger = Ledger(self.root / "ledger.sqlite")
        app = server_mcp.build_app(self.path, self.ledger, TOKEN, companies=self.table, clock=lambda: NOW)
        server = self.enterContext(TestClient(app))

        def send(request):
            response = server.request(request.method, request.url.raw_path.decode(),
                                      headers=dict(request.headers), content=request.content)
            return httpx2.Response(response.status_code, headers=response.headers, content=response.content)

        def client(headers):
            return httpx2.AsyncClient(headers=headers, transport=httpx2.MockTransport(send))

        self.enterContext(patch.object(standin, "create_mcp_http_client", client))
        self.settings = dict(ask_mode="workflow", companies=self.table, scope_in_input=True,
                             max_tool_calls=60, max_result_chars=600000, per_call=32000,
                             needs_model=MODEL, judge_model=MODEL, enough_model=MODEL)
        self.answer, self.helpers = Answer(), Helpers()
        self.provider = retrieve_first.WorkflowProvider(self.answer, self.table, self.helpers, self.settings)
        # Derive the witnesses independently of the workflow, including the handle withheld by JUDGE.
        self.forward, self.withheld = {}, {}
        with closing(store.open_store(self.path)) as db:
            for ticker in NAMES:
                items = search.search_text(db, TOPIC, [ticker], SCOPE.forms, k=20, snippet_chars=1200)
                handles = {}
                for marker in FORWARDED + ("archived glossary",):
                    handles[marker], = [item["handle"] for item in items if marker in item["text"]]
                self.forward[ticker] = [handles[m] for m in FORWARDED]
                self.withheld[ticker] = handles["archived glossary"]

    def front_response(self):
        self.ledger.open_question("q-front", "front-key", SCOPE, 60, 600000, 60, NOW, per_call=32000)
        prompt = (QUESTION + "\n\nCompanies in scope: ALP (Alpine), BIR (Birch) "
                  "(chosen by the workflow from the question).\nForms in scope: 10-K, 10-Q.")
        request = ask.build_request(prompt, "Fixture instructions", URL, TOKEN, "front-key",
                                    ["get_facts", "search_text"], ask.DEFAULT_REPLY_SCHEMA)
        return self.provider.create_response(request)

    def assert_answer_blocks(self, entries, missing):
        """Compare each W9 company block with the calls actually served for that company."""
        lines = [line for line in self.answer.inputs[0]["input"].splitlines() if line.strip()]
        self.assertEqual(lines[0], QUESTION)
        scope = re.fullmatch(r"Companies in scope: (.+) \(chosen by the workflow from the question\)\.", lines[1])
        self.assertIsNotNone(scope, lines[1])
        self.assertCountEqual(scope[1].split(", "), [f"{t} ({name})" for t, name in NAMES.items()])
        self.assertEqual(lines[2], "Forms in scope: 10-K, 10-Q.")
        boundary = lines.index(MISSING)
        self.assertCountEqual(lines[boundary + 1:], missing or ["(none)"])
        headings = {f"Evidence for {name} ({t}):": t for t, name in NAMES.items()}
        blocks = {}
        ticker = None
        body = iter(lines[3:boundary])
        for line in body:
            if line in headings:
                ticker = headings[line]
                self.assertNotIn(ticker, blocks)
                blocks[ticker] = []
                continue
            header = re.fullmatch(r"call \d+: (select_evidence|get_facts) (.+)", line)
            self.assertIsNotNone(header, line)
            blocks[ticker].append((header[1], json.loads(header[2]), json.loads(next(body))))
        self.assertEqual(set(blocks), set(NAMES))
        for ticker in NAMES:
            expected = []
            for entry in entries:
                payload = json.loads(entry["payload"])
                if entry["tool"] == "select_evidence":
                    companies = {i["ticker"] for i in payload["items"]}
                    self.assertEqual(len(companies), 1)
                elif entry["tool"] == "get_facts":
                    companies = entry["arguments"]["tickers"]
                else:
                    continue
                if ticker in companies:
                    expected.append((entry["tool"], entry["arguments"], payload))
            self.assertCountEqual(blocks[ticker], expected)


class WorkflowFrontTests(MarketCase):
    def test_output_matches_the_selected_and_fact_payloads_then_the_message(self):
        response = self.front_response()
        self.assertEqual(set(response), {"output", "usage", "workflow"})
        calls, last = response["output"][:-1], response["output"][-1]
        self.assertEqual(last, self.answer.message)
        self.assertEqual(response["usage"], self.answer.usage)
        self.assertEqual([call["type"] for call in calls], ["mcp_call"] * 12)
        # Two selections, the revenue fact and the four key-figure facts for each company.
        self.assertCountEqual([call["name"] for call in calls], ["select_evidence"] * 2 + ["get_facts"] * 10)
        ledger = self.ledger.entries("q-front")
        entries = [e for e in ledger if e["tool"] in ("select_evidence", "get_facts")]
        self.assertCountEqual([(c["name"], json.loads(c["arguments"]), c["output"]) for c in calls],
                              [(e["tool"], e["arguments"], e["payload"]) for e in entries])
        for call in calls:
            self.assertEqual((call["status"], call["error"]), ("completed", None))
        facts = [item for c in calls if c["name"] == "get_facts" for item in json.loads(c["output"])["items"]]
        self.assertEqual({i["ticker"] for i in facts if i["kind"] == "evidence"}, set(NAMES))
        self.assertEqual(self.answer.calls, 1)
        self.assertNotIn("tools", self.answer.inputs[0])
        gathered = {p["handle"]: p for e in ledger if e["tool"] == "search_text"
                    for p in json.loads(e["payload"])["items"]}
        for call in calls:
            if call["name"] == "select_evidence":
                handles = json.loads(call["arguments"])["handles"]
                self.assertEqual(json.loads(call["output"])["items"], [gathered[h] for h in handles])
        self.assert_answer_blocks(ledger, [f"{t}: {m}" for m in ("net_income", "ebitda", "ebitda_margin", "operating_margin")
                                           for t in NAMES])

    def test_trace_and_selection_calls_follow_each_companys_judge(self):
        trace = self.front_response()["workflow"]
        self.assertEqual([c[:3] for c in self.helpers.calls],
                         [(s, MODEL, "low") for s in ("needs", "judge", "judge", "enough")])
        for handles in self.forward.values():
            for handle in handles:
                self.assertIn(handle, self.helpers.calls[-1][3])
        # The fixture holds only revenue, so the four key-figure needs stay unmet for each company.
        self.assertEqual(trace["unmet"], [
            dict(need=need, ticker=ticker, topic=None, metric=metric)
            for need, metric in (("k1", "net_income"), ("k2", "ebitda"), ("k3", "ebitda_margin"),
                                 ("k4", "operating_margin")) for ticker in NAMES])
        self.assertEqual(Decimal(trace["cost_usd"]), Decimal("0.0004"))
        self.assertEqual(trace["needs"]["status"], "scored")
        self.assertEqual(trace["scope"]["how"], "sector")
        self.assertCountEqual(trace["scope"]["tickers"], NAMES)
        self.assertCountEqual([row["ticker"] for row in trace["selected"]], NAMES)
        self.assertEqual(len(trace["rounds"]), 1)
        only_round = trace["rounds"][0]
        self.assertEqual((only_round["n"], only_round["enough"]["verdict"]), (1, "enough"))
        batches = only_round["judged"]
        self.assertCountEqual([batch["ticker"] for batch in batches], NAMES)
        entries = {e["sequence"]: e for e in self.ledger.entries("q-front")}
        gather = [e for e in entries.values() if e["tool"] != "select_evidence"]
        self.assertCountEqual([e["tool"] for e in gather], ["search_text"] * 2 + ["get_facts"] * 10)
        self.assertCountEqual([e["arguments"] for e in gather if e["tool"] == "search_text"],
                              [dict(query=TOPIC, tickers=[t], k=20, chars=1200) for t in NAMES])
        facts = [e["arguments"] for e in gather if e["tool"] == "get_facts"]
        self.assertCountEqual([(a["tickers"], a["metric"], a["span"], a.get("period_end")) for a in facts],
                              [([t], metric, "year", None) for t in NAMES for metric in
                               ("revenue", "net_income", "ebitda", "ebitda_margin", "operating_margin")])
        # The standard key-figure needs are k1..k4, in the order of the key metrics after revenue.
        need_of = {"revenue": "n2", "net_income": "k1", "ebitda": "k2", "ebitda_margin": "k3",
                   "operating_margin": "k4"}
        self.assertCountEqual(only_round["actions"],
                              [dict(need="n1" if e["tool"] == "search_text" else need_of[e["arguments"]["metric"]],
                                    tool=e["tool"], arguments=e["arguments"], sequence=e["sequence"])
                               for e in gather])
        for batch in batches:
            ticker = batch["ticker"]
            entry = entries[batch["sequence"]]
            self.assertEqual((entry["tool"], entry["arguments"]["tickers"]), ("search_text", [ticker]))
            items = json.loads(entry["payload"])["items"]
            grades = [(p["handle"], next((g for m, g in RATINGS if m in p["text"]), "not relevant"))
                      for p in items]
            self.assertCountEqual([(g["handle"], g["grade"]) for g in batch["grades"]],
                                  grades)
        for row in trace["selected"]:
            expected = self.forward[row["ticker"]]
            self.assertEqual(row["handles"], expected)
            entry = entries[row["sequence"]]
            self.assertEqual((entry["tool"], entry["arguments"], entry["handles"]),
                             ("select_evidence", {"handles": expected}, expected))
