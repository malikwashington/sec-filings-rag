"""Design S8c part H: the real workflow path, with scripted models and no network."""
import gc
import io
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, cli, openai_provider, receipt, retrieve_first, search, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from tests.support.s1 import make_corpus, make_filing  # noqa: E402

TOKEN = "offline-whole-bearer"
OPENAI_KEY = "sk-offline-whole-answer"
ANTHROPIC_KEY = "sk-ant-offline-whole-helper"
MISSING = "Not found in the filings searched (say so; do not fill these):"
TICKERS = ("GOOGL", "AAPL", "TSLA", "MSFT", "AMZN", "META", "NVDA", "AMD", "INTC", "JPM", "ZZZ")
NAMES = {
    "GOOGL": "Alphabet", "AAPL": "Apple", "TSLA": "Tesla", "MSFT": "Microsoft",
    "AMZN": "Amazon", "META": "Meta", "NVDA": "NVIDIA", "AMD": "AMD",
    "INTC": "Intel", "JPM": "JPMorgan", "ZZZ": "Blank",
}
SECTOR = "Regional Banks"
REGIONAL_QUESTION = "Which regional banks flag commercial real estate office loans as a risk?"
SMALL_SECTOR_QUESTION = "What do regional banks say about nonperforming commercial real estate office loans?"
COMPARISON_QUESTION = (
    "What are the primary risk factors facing Apple, Tesla, and Microsoft, and how do they compare?"
)
REVENUE_QUESTION = (
    "What material risk and revenue did Apple, Tesla, Microsoft, Amazon, Meta, NVIDIA, AMD, "
    "and Alphabet discuss?"
)
BASE_WORDS = (
    "Apple Tesla Microsoft Amazon Meta NVIDIA AMD Alphabet Intel JPMorgan Google. "
    "What material risk does describe? What material risk do describe? "
    "What material risk and revenue did discuss? "
    + REGIONAL_QUESTION + " "
    "What does Google say about antitrust risk in its latest annual report?"
)
FILLER = (
    " The fixture filing gives detailed operating context and explains management discussion "
    "with direct prose rather than a table or a heading fragment."
)


def prose(prefix):
    return (prefix + FILLER * 20)[:1400]


def company_rows(tickers=TICKERS):
    rows = []
    for index, ticker in enumerate(tickers, 1):
        name = NAMES[ticker]
        rows.append({
            "cik": index, "name": name, "tickers": [ticker], "ticker_aliases": [ticker],
            "names": [name.casefold()], "former_names": [], "sic": "1234", "sic_label": "Other",
            "sector": "Financials", "sub_industry": SECTOR if ticker != "ZZZ" else "Other",
        })
    return rows


def write_table(folder, tickers=TICKERS):
    suffix = "small" if len(tickers) == 3 else "main"
    companies = folder / f"companies-{suffix}.json"
    aliases = folder / f"aliases-{suffix}.json"
    companies.write_text(json.dumps({
        "v": 1,
        "source": {"catalog_sha256": "a" * 64, "submissions": len(tickers)},
        "companies": company_rows(tickers),
    }), encoding="utf-8")
    aliases.write_text(json.dumps({
        "v": 1, "common_words": [], "ticker_words": [],
        "names": {"google": "GOOGL"} if "GOOGL" in tickers else {},
        "sectors": {"regional banks": [SECTOR]},
    }), encoding="utf-8")
    return companies, aliases


class ScriptedAnswer:
    def __init__(self, extra_not_found=False, echo_gaps=True):
        self.extra_not_found = extra_not_found
        self.echo_gaps = echo_gaps
        self.bodies = []
        self.cited = {}

    def __call__(self, url, headers, body, timeout):
        request = json.loads(body)
        self.bodies.append(request)
        text = request["input"]
        pattern = re.compile(
            r"^Evidence for ([^\n]+) \(([A-Z][A-Z0-9.-]{0,9})\):\n(.*?)(?=^Evidence for |^"
            + re.escape(MISSING) + r")",
            re.M | re.S,
        )
        claims = []
        for match in pattern.finditer(text):
            ticker, block = match.group(2), match.group(3)
            handle = None
            for line in block.splitlines():
                if not line.startswith("{"):
                    continue
                payload = json.loads(line)
                handle = next((item["handle"] for item in payload.get("items", []) if item.get("handle")), None)
                if handle:
                    break
            if handle:
                self.cited[ticker] = handle
                claims.append({"type": "claim", "parts": [
                    {"text": "The served filing supports this subject. "}, {"ref": handle},
                ]})
        not_found = []
        missing = text.split(MISSING, 1)[1].strip() if MISSING in text else "(none)"
        for line in missing.splitlines():
            # The key figures the fixture store lacks (all but revenue) are listed for every
            # company; this scripted model reports only the other gaps.
            if line.split(": ", 1)[-1] in retrieve_first.KEY_METRICS[1:]:
                continue
            if self.echo_gaps and line.strip() and line.strip() != "(none)":
                not_found.append({"reason": "no evidence served", "subject": line.split(":", 1)[0]})
        if self.extra_not_found and self.cited:
            not_found.append({"reason": "no evidence served", "subject": next(iter(self.cited))})
        reply = {
            "sections": [{"kind": "summary", "blocks": claims}] if claims else [],
            "not_found": not_found,
        }
        message = {"type": "message", "id": "msg_whole", "role": "assistant", "status": "completed",
                   "content": [{"type": "output_text", "text": json.dumps(reply), "annotations": []}]}
        return 200, json.dumps({
            "id": "resp_whole", "object": "response", "status": "completed", "error": None,
            "model": request.get("model"), "output": [message],
            "usage": {"input_tokens": 17, "output_tokens": 3, "total_tokens": 20},
        }).encode()


class ScriptedHelpers:
    def __init__(self, topic_phrase="material risk", needs=False, enough=False, answer_limit=10):
        self.topic_phrase = topic_phrase
        self.allow_needs = needs
        self.allow_enough = enough
        self.answer_limit = answer_limit
        self.calls = {"needs": [], "judge": [], "enough": []}
        self.ballots = defaultdict(list)

    def __call__(self, model, system, user, schema, **options):
        fields = schema["properties"]
        step = "needs" if "companies" in fields else "judge" if "none_answer" in fields else "enough"
        self.calls[step].append(user)
        if step == "needs":
            if not self.allow_needs:
                raise AssertionError("NEEDS was not enabled for this case")
            value = {
                "companies": [], "sectors": [], "phrases": ["material risk"], "period": None,
                "needs": [{"id": "model-need", "kind": "passage", "company": "each",
                           "topic": "material risk", "metric": None, "period": None}],
                "unknown_metrics": ["data_center_revenue"],
            }
        elif step == "enough":
            if not self.allow_enough:
                raise AssertionError("ENOUGH must run on code in this case")
            prompt = json.loads(user)
            value = {"verdict": "enough", "needs": [
                {"id": need_id, "state": "met", "next": None} for need_id in prompt["needs"]
            ]}
        else:
            candidates = re.findall(
                r"^\[(\d+)\] [^\n]+ \(([^)]+)\), form [^\n]+\n(.*?)(?=\n\n\[\d+\] |\Z)",
                user, re.M | re.S,
            )
            graded = [
                {"n": int(number), "grade": "answers"}
                for number, ticker, passage in reversed(candidates)
                if self.topic_phrase.casefold() in passage.casefold()
            ][:self.answer_limit]
            value = {"items": graded, "none_answer": not graded}
            self.ballots[candidates[0][1]].append((candidates, graded))
        return {
            "status": "ok", "value": value, "reason": None, "cost_usd": "0.0010", "seconds": 0.01,
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }


class WholeWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.fixture.cleanup)
        folder = Path(cls.fixture.name)
        specs = []
        for index, ticker in enumerate(TICKERS, 1):
            specs.append(make_filing(
                f"{index:010}-25-000001", ticker=ticker, registrant=NAMES[ticker],
                values=(str(731904 + index),), prior_values=("90",),
            ))
        corpus = make_corpus(folder, specs)
        cls.store_path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls.store_path, [spec["accession"] for spec in specs])
        with closing(sqlite3.connect(cls.store_path)) as db, db:
            for index, ticker in enumerate(TICKERS[:-1], 1):
                accession = f"{index:010}-25-000001"
                texts = []
                if ticker == "TSLA":
                    # The long query requires "facing". Only the short retry can
                    # match the answer passages in the real keyword index.
                    for number in range(22):
                        texts.append(prose(
                            f"Primary risk factors answer passage {number} for Tesla. "
                            "The exact subject is primary risk factors and this is direct supporting evidence."
                        ))
                    for number in range(22):
                        # One highly ranked non-answer occurs in both searches.
                        boost = "Primary conditions and risk oversight factors. " * (9 if number == 0 else 0)
                        texts.append(prose(
                            boost + f"Primary conditions influence risk oversight and factors facing Tesla passage {number}. "
                            "Apple Tesla Microsoft describe what these are and how they compare."
                        ))
                comparison = "" if ticker == "TSLA" else " " + COMPARISON_QUESTION
                standard = [prose(BASE_WORDS + comparison + f" Passage {number} for {NAMES[ticker]}.")
                            for number in range(22)]
                # Concentrate the first sector pass on four members. Excluding
                # them on pass two exposes the next four, in filing rank order.
                repetitions = 9 if index <= 4 else 4
                prominent_count = (3, 7, 4, 6, 4, 6, 8, 2, 0, 0)[index - 1]
                prominent = [prose(f"Regional banks filing {number}. " + (REGIONAL_QUESTION + " ") * repetitions
                                   + BASE_WORDS + comparison)
                             for number in range(prominent_count)]
                if ticker in ("GOOGL", "AAPL", "MSFT"):
                    # Late keyword hits keep the three-company judge guard
                    # within the legacy budget even though the filings are long.
                    for number in range(22):
                        texts.append(prose("Management provided detailed commentary. " * 26
                                           + SMALL_SECTOR_QUESTION + f" Passage {number} for {ticker}."))
                db.executemany(
                    "INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                    [(accession, ordinal, text) for ordinal, text in enumerate(texts + standard + prominent, 100)],
                )
            search.build_passages(db)
        cls.company_files = write_table(folder)
        cls.small_company_files = write_table(folder, ("GOOGL", "AAPL", "MSFT"))

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger_path = self.folder / "ledger.sqlite"
        self.records_path = self.folder / "records"
        self.http = []
        self.build_calls = []
        environment = {"OPENAI_API_KEY": OPENAI_KEY, "FILINGQA_TOKEN": TOKEN}
        self.enterContext(patch.dict(os.environ, environment, clear=True))
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo")):
            self.enterContext(patch.object(owner, name, side_effect=AssertionError("unexpected network")))
        real_build = server_mcp.build_app

        def record_build(*args, **kwargs):
            self.build_calls.append((args, kwargs))
            return real_build(*args, **kwargs)

        captured = []
        self.enterContext(patch.object(server_mcp, "build_app", record_build))
        self.enterContext(patch("uvicorn.run", side_effect=lambda app, **kwargs: captured.append(app)))
        gc.collect()  # earlier tests' unclosed objects warn now, not into the captured stderr
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main([
                "serve-mcp", "--store", str(self.store_path), "--ledger", str(self.ledger_path),
                "--port", "8765", "--companies", str(self.company_files[0]),
                "--company-aliases", str(self.company_files[1]),
            ])
        self.assertEqual((status, stderr.getvalue()), (0, ""))
        self.assertEqual(len(captured), 1)
        _, options = self.build_calls[0]
        self.assertIsNotNone(options["companies"])
        self.assertEqual((options["soft_stop"], options["quota"]), (True, True))
        server = self.enterContext(TestClient(captured[0]))

        def send(request):
            response = server.request(
                request.method, request.url.raw_path.decode(), headers=dict(request.headers),
                content=request.content,
            )
            try:
                method = json.loads(request.content).get("method")
            except (ValueError, AttributeError):
                method = None
            self.http.append({"status": response.status_code, "method": method})
            return httpx2.Response(response.status_code, headers=dict(response.headers), content=response.content)

        def client(headers):
            return httpx2.AsyncClient(headers=headers, transport=httpx2.MockTransport(send))

        self.enterContext(patch.object(standin, "create_mcp_http_client", client))

    @property
    def forbidden(self):
        return [row for row in self.http if row["status"] == 403]

    def run_question(self, question, *flags, helpers=None, small=False, extra_not_found=False, echo_gaps=True):
        answer = ScriptedAnswer(extra_not_found, echo_gaps)
        receipt_calls = []
        real_receipt = receipt.served_evidence

        def capture_receipt(response, entries):
            evidence = real_receipt(response, entries)
            receipt_calls.append(SimpleNamespace(response=response, entries=entries, evidence=evidence))
            return evidence

        companies, aliases = self.small_company_files if small else self.company_files
        records = self.records_path if echo_gaps else self.folder / "silent-model-records"
        argv = [
            "ask", "--mode", "workflow", "--question", question,
            "--store", str(self.store_path), "--ledger", str(self.ledger_path),
            "--records", str(records), "--mcp-url", "http://testserver/mcp",
            "--companies", str(companies), "--company-aliases", str(aliases),
            "--submission-id", self.id() if echo_gaps else self.id() + "-silent", *flags,
        ]
        environment = {"OPENAI_API_KEY": OPENAI_KEY, "FILINGQA_TOKEN": TOKEN}
        if helpers is not None:
            environment["ANTHROPIC_API_KEY"] = ANTHROPIC_KEY
        gc.collect()  # earlier tests' unclosed objects warn now, not into the captured stderr
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, environment, clear=True), \
                patch.object(openai_provider, "post_json", answer), \
                patch.object(receipt, "served_evidence", capture_receipt), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(argv, helper_call=helpers)
        paths = list(records.glob("q-*.json"))
        self.assertEqual(len(paths), 1, (status, stdout.getvalue(), stderr.getvalue()))
        record = json.loads(paths[0].read_text(encoding="utf-8"))
        entries = Ledger(self.ledger_path).entries(record["question_id"])
        return SimpleNamespace(
            status=status, stdout=stdout.getvalue(), stderr=stderr.getvalue(), record=record,
            entries=entries, answer=answer, receipts=receipt_calls, helpers=helpers,
        )

    def assert_whole_path(self, run, *, sizing_sequences=()):
        record = run.record
        detail = {"stderr": run.stderr, "forbidden": self.forbidden, "failure": record.get("failure")}
        self.assertEqual(run.status, 0, detail)
        self.assertEqual(record["status"], "ok", detail)
        self.assertIsNone(record["failure"])
        self.assertTrue(check.validate_reply(record["reply"]))
        self.assertEqual(record["rejected"], [])
        self.assertEqual(len(run.answer.bodies), 1)
        self.assertFalse(run.answer.bodies[0].get("tools"))
        self.assertEqual(len(run.receipts), 1)
        received = run.receipts[0]
        checked = check.check(record["reply"], received.evidence)
        self.assertTrue(checked["schema_ok"])
        self.assertEqual(checked["rejected"], [])
        expected_handles = {
            handle for entry in run.entries
            if entry["disposition"] == "served" and entry["tool"] in ("select_evidence", "get_facts")
            if entry["sequence"] not in sizing_sequences
            for handle in entry["handles"]
        }
        self.assertEqual(set(received.evidence), expected_handles)
        history = defaultdict(list)
        selections = []
        for entry in run.entries:  # Ledger.entries returns this question's calls in sequence order.
            if entry["disposition"] != "served":
                continue
            items = json.loads(entry["payload"])["items"]
            if entry["tool"] == "search_text":
                for item in items:
                    if item["kind"] == "evidence":
                        history[item["handle"]].append(item)
            elif entry["tool"] == "select_evidence":
                handles = [item["handle"] for item in items]
                self.assertEqual(handles, entry["arguments"]["handles"])
                self.assertTrue(items)
                ticker = items[0]["ticker"]
                for item in items:
                    self.assertEqual(item["ticker"], ticker)
                    self.assertIn(item, history[item["handle"]], item["handle"])
                selections.append({"sequence": entry["sequence"], "ticker": ticker, "handles": handles})
        self.assertCountEqual(record["workflow"]["selected"], selections)
        self.assertEqual(self.forbidden, [])

    def assert_budget(self, run, calls, chars):
        self.assertEqual(
            (run.record["settings"]["max_tool_calls"], run.record["settings"]["max_result_chars"]),
            (calls, chars),
        )

    def calls(self, run, tool, disposition=None):
        return [entry for entry in run.entries if entry["tool"] == tool
                and (disposition is None or entry["disposition"] == disposition)]

    def missing_text(self, run):
        return run.answer.bodies[0]["input"].split(MISSING, 1)[1].strip()

    def passages_missing(self, run):
        """The missing-list lines that are not key figures, as one text."""
        return "\n".join(line for line in self.missing_text(run).splitlines()
                         if line.split(": ", 1)[-1] not in retrieve_first.KEY_METRICS) or "(none)"

    def passage_unmet(self, run):
        return [row for row in run.record["workflow"]["unmet"] if not row["need"].startswith("k")]

    def key_figure_gaps(self, run):
        """Missing-list lines for the key figures: all but revenue, for each company in scope."""
        return [line for line in self.missing_text(run).splitlines()
                if line.split(": ", 1)[-1] in retrieve_first.KEY_METRICS]

    def assert_citations(self, run, tickers):
        selections = run.record["workflow"]["selected"]
        expected = {row["ticker"]: row["handles"][0] for row in selections}
        self.assertEqual(set(expected), set(tickers))
        self.assertEqual(run.answer.cited, expected)
        cited = [(part["ref"], part["rendered"]["company"], part["rendered"]["accession"])
                 for section in run.record["sections"] for block in section["blocks"]
                 for part in block["parts"] if "ref" in part]
        self.assertCountEqual(cited, [(expected[ticker], ticker, f"{TICKERS.index(ticker) + 1:010}-25-000001")
                                      for ticker in tickers])

    def assert_judged_selections(self, run):
        # W6 numbers passages in the helper prompt. Recover handles from the
        # actual search payload, independently of the workflow's grade trace.
        ballots = run.helpers.ballots
        seen = defaultdict(set)
        forwards = defaultdict(list)
        calls = Counter()
        entries = {entry["sequence"]: entry for entry in self.calls(run, "search_text", "served")}
        for round_ in run.record["workflow"]["rounds"]:
            for batch in round_["judged"]:
                ticker = batch["ticker"]
                self.assertLess(calls[ticker], len(ballots[ticker]))
                candidates, graded = ballots[ticker][calls[ticker]]
                calls[ticker] += 1
                items = json.loads(entries[batch["sequence"]]["payload"])["items"]
                fresh = {item["text"]: item["handle"] for item in items if item["handle"] not in seen[ticker]}
                self.assertCountEqual([(company, text) for _, company, text in candidates],
                                      [(ticker, text) for text in fresh])
                by_number = {int(n): fresh[text] for n, _, text in candidates}
                seen[ticker].update(by_number.values())
                answers = [by_number[vote["n"]] for vote in graded]
                self.assertEqual(batch["status"], "scored")
                self.assertCountEqual(batch["grades"], [
                    {"handle": handle, "grade": "answers" if handle in answers else "not relevant"}
                    for handle in by_number.values()
                ])
                self.assertEqual(batch["forward"], answers[:6])
                forwards[ticker].extend(answers[:6])
        self.assertEqual(dict(calls), {ticker: len(rows) for ticker, rows in ballots.items()})
        self.assertCountEqual(
            [(row["ticker"], row["handles"]) for row in run.record["workflow"]["selected"]],
            [(ticker, handles[:6]) for ticker, handles in forwards.items() if handles],
        )

    def assert_topic_refetch(self, run):
        workflow = run.record["workflow"]
        needs = [need for need in workflow["needs"]["items"] if need["kind"] == "passage"]
        self.assertEqual({need["topic"] for need in needs}, {"What are the primary risk factors facing?"})
        for need in needs:
            folded = need["topic"].casefold()
            for name in ("apple", "tesla", "microsoft", "aapl", "tsla", "msft", "compare"):
                self.assertNotIn(name, folded)
        self.assertEqual(len(workflow["rounds"]), 2)
        first, second = workflow["rounds"]
        self.assertEqual({action["arguments"]["query"] for action in first["actions"]
                          if action["tool"] == "search_text"},
                         {"What are the primary risk factors facing?"})
        first_tesla = [batch for batch in first["judged"] if batch["ticker"] == "TSLA"]
        self.assertEqual(len(first_tesla), 1)
        self.assertTrue(first_tesla[0]["grades"])
        self.assertFalse(any(row["grade"] == "answers" for row in first_tesla[0]["grades"]))
        retries = [action for action in second["actions"] if action["tool"] == "search_text"]
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]["arguments"]["tickers"], ["TSLA"])
        self.assertEqual(retries[0]["arguments"]["query"], "primary risk factors")
        batches = [batch for batch in second["judged"] if batch["sequence"] == retries[0]["sequence"]]
        self.assertEqual(len(batches), 1)
        batch = batches[0]
        searches = self.calls(run, "search_text", "served")
        self.assertCountEqual([(entry["arguments"]["tickers"], entry["arguments"]["query"]) for entry in searches],
                              [([ticker], "What are the primary risk factors facing?")
                               for ticker in ("AAPL", "MSFT", "TSLA")] + [(["TSLA"], "primary risk factors")])
        retry = next(entry for entry in searches if entry["sequence"] == batch["sequence"])
        self.assertTrue(set(retry["handles"]) & {row["handle"] for row in first_tesla[0]["grades"]})
        self.assertGreaterEqual(len(batch["forward"]), 2)
        self.assert_judged_selections(run)
        # The passage needs are met, but the key figures the fixture store lacks stay unmet and
        # nothing new turns up, so the run ends there and not as "enough".
        self.assertEqual(workflow["stopped"], "nothing_new")

    def test_01_one_named_company(self):
        """C, A and I: defaults are 18/576,000, unscored is unmet, and quota returns eight."""
        run = self.run_question("What material risk does Apple describe?")
        self.assert_whole_path(run)
        self.assert_budget(run, 18, 576000)
        searches = self.calls(run, "search_text", "served")
        selections = self.calls(run, "select_evidence", "served")
        self.assertEqual((len(searches), len(selections)), (1, 1))
        self.assertEqual(len(json.loads(searches[0]["payload"])["items"]), 20)
        self.assertFalse([entry for entry in run.entries if entry["disposition"] == "stopped"])
        enough = run.record["workflow"]["rounds"][0]["enough"]
        self.assertEqual(enough["needs"][0]["state"], "not_judged")
        self.assertEqual(self.passage_unmet(run), [])
        self.assertEqual(self.passages_missing(run), "(none)")
        # The fixture store holds revenue and none of the other key figures.
        self.assertCountEqual(self.key_figure_gaps(run), ["AAPL: " + m for m in retrieve_first.KEY_METRICS[1:]])
        self.assertEqual(run.record["not_found"], [])

    def test_02_three_named_companies(self):
        """C and A: three long searches exhaust characters and unscored evidence is called missing."""
        run = self.run_question("What material risk do Apple, Tesla, and Microsoft describe?")
        self.assert_budget(run, 54, 1728000)
        self.assert_whole_path(run)
        self.assertEqual(len(self.calls(run, "search_text", "served")), 3)
        self.assertEqual(len(self.calls(run, "select_evidence", "served")), 3)
        self.assertFalse([entry for entry in run.entries if entry["disposition"] == "stopped"])
        self.assertEqual(run.record["not_found"], [])

    def test_03_ten_member_sector(self):
        """Each member's sizing call is logged and excluded from citable answer evidence."""
        run = self.run_question(REGIONAL_QUESTION)
        workflow = run.record["workflow"]
        sizing_sequences = {a["sequence"] for r in workflow["rounds"] for a in r["actions"] if a["need"] is None}
        sizing = [entry for entry in self.calls(run, "get_facts") if entry["sequence"] in sizing_sequences]
        self.assert_whole_path(run, sizing_sequences=sizing_sequences)
        members = sorted(TICKERS[:-1])
        arguments = [{"tickers": [t], "metric": "revenue", "span": "year"} for t in members]
        self.assertEqual([entry["arguments"] for entry in sizing], arguments)
        self.assertEqual([entry["disposition"] for entry in sizing], ["served"] * len(members))
        self.assertEqual([a for a in workflow["rounds"][0]["actions"] if a["need"] is None], [
            {"need": None, "tool": "get_facts", "sequence": entry["sequence"], "arguments": args}
            for entry, args in zip(sizing, arguments, strict=True)
        ])
        # The fixture's current revenues increase by one in filing order.
        ranked = list(reversed(TICKERS[:-1]))
        rows = [{"ticker": t, "revenue": str(731905 + TICKERS.index(t)), "period_end": "2026-01-25"}
                for t in ranked]
        scope = workflow["scope"]
        self.assertEqual((scope["how"], scope["tickers"], scope["candidates"]), ("sector_largest", ranked[:8], []))
        self.assertEqual(scope["largest"], {"measure": "revenue", "of": 10, "kept": rows[:8], "dropped": rows[8:], "missing": []})
        self.assertFalse([e for e in run.entries if e["disposition"] == "error"])
        self.assert_budget(run, 157, 5024000)

    def test_04_eight_companies_and_revenue(self):
        """C: eight searches, facts and selections need 24 calls, beyond today's twelve."""
        run = self.run_question(REVENUE_QUESTION)
        self.assert_budget(run, 144, 4608000)
        self.assert_whole_path(run)
        # Each company also gets the four key figures that revenue does not cover.
        self.assertEqual(Counter((e["tool"], e["disposition"]) for e in run.entries),
                         {("search_text", "served"): 8, ("select_evidence", "served"): 8,
                          ("get_facts", "served"): 8 * len(retrieve_first.KEY_METRICS)})
        self.assertCountEqual([e["arguments"]["tickers"] for e in self.calls(run, "search_text")],
                              [[ticker] for ticker in TICKERS[:8]])
        self.assertCountEqual([e["arguments"]["tickers"] for e in self.calls(run, "get_facts")],
                              [[ticker] for ticker in TICKERS[:8] for _ in retrieve_first.KEY_METRICS])
        self.assertCountEqual([row["ticker"] for row in run.record["workflow"]["selected"]], TICKERS[:8])

    def test_05_typed_call_bound_stops_cleanly(self):
        """D: today's spent key gets a 403 on tools/list instead of a recorded gather stop."""
        run = self.run_question(REVENUE_QUESTION, "--max-tool-calls", "10")
        self.assert_whole_path(run)
        self.assert_budget(run, 10, 4608000)
        workflow = run.record["workflow"]
        self.assertEqual(workflow["stopped"], "bounds")
        gathers = [e for e in run.entries if e["tool"] in ("search_text", "get_facts")]
        self.assertEqual(len(gathers), 2)
        self.assertLessEqual(len(run.entries), 10)
        self.assertTrue(all(e["disposition"] == "served" for e in run.entries))
        chars = sum(len(e["payload"]) for e in gathers)
        stop = workflow["stop"]
        self.assertEqual(set(stop), {"step", "cause", "tool", "sequence", "calls", "chars", "limits",
                                     "detail", "answer_sent"})
        self.assertEqual((stop["step"], stop["cause"], stop["calls"], stop["chars"]),
                         ("gather", "max_tool_calls", 2, chars))
        self.assertIs(stop["answer_sent"], True)
        self.assertEqual(stop["limits"], {"max_tool_calls": 10, "max_result_chars": 4608000})
        self.assertEqual(stop["detail"], "The tool-call budget (10) leaves no slot for this call "
                                         "and one selection per company.")
        self.assertEqual([line for line in run.stderr.splitlines() if line.startswith("workflow stopped")],
                         [f"workflow stopped at gather: max_tool_calls (2 of 10 calls, {chars} of 4608000 characters)"])
        scope = workflow["scope"]["tickers"]
        self.assertCountEqual(scope, TICKERS[:8])
        needs = workflow["needs"]["items"]
        planned = [(need, ticker) for need in needs
                   for ticker in (scope if need["company"] == "each" else [need["company"]])]
        self.assertEqual(stop["tool"], "search_text" if planned[2][0]["kind"] == "passage" else "get_facts")
        searched = {e["arguments"]["tickers"][0] for e in gathers if e["tool"] == "search_text"}
        with_facts = {item["ticker"] for entry in self.calls(run, "get_facts")
                      for item in json.loads(entry["payload"])["items"] if item["kind"] == "evidence"}
        self.assertTrue(searched)
        self.assertCountEqual([row["ticker"] for row in workflow["selected"]], searched)
        passages = {ticker: need["topic"] for need, ticker in planned if need["kind"] == "passage"
                    and ticker not in searched}
        self.assertEqual(set(passages), set(scope) - searched)
        fact_gaps = set(scope) - with_facts
        missing_lines = [f"{ticker}: {topic}" for ticker, topic in passages.items()]
        missing_lines.extend(f"{ticker}: revenue" for ticker in fact_gaps)
        # Under this bound no key-figure lookup ran either: the four beyond revenue are missing
        # for each company.
        missing_lines.extend(f"{ticker}: {metric}" for ticker in scope for metric in retrieve_first.KEY_METRICS[1:])
        self.assertCountEqual(self.missing_text(run).splitlines(), missing_lines)
        self.assertCountEqual([r["subject"] for r in run.record["not_found"]], [*passages, *fact_gaps])
        self.assertCountEqual([(r["ticker"], r["metric"], r["status"]) for r in run.record["unavailable"]],
                              [(ticker, "revenue", "not found in the filings searched") for ticker in fact_gaps]
                              # net_income is the one plain-fact key figure beside revenue; the
                              # calculated ones are not listed as unavailable.
                              + [(ticker, "net_income", "not found in the filings searched") for ticker in scope])
        silent = self.run_question(REVENUE_QUESTION, "--max-tool-calls", "10", echo_gaps=False)
        silent_searches = {e["arguments"]["tickers"][0] for e in self.calls(silent, "search_text", "served")}
        self.assert_code_gaps(silent, set(scope) - silent_searches)

    def assert_code_gaps(self, run, missing):
        # RD15 adds the need to a code-made row when the model omitted that gap.
        self.assert_whole_path(run)
        self.assertEqual(run.record["reply"]["not_found"], [])
        workflow = run.record["workflow"]
        topics = {ticker: need["topic"] for need in workflow["needs"]["items"] if need["kind"] == "passage"
                  for ticker in missing if need["company"] in (ticker, "each")}
        self.assertEqual(set(topics), missing)
        self.assertCountEqual(run.record["not_found"], [
            {"reason": "no evidence served", "subject": ticker, "wording": "No evidence was found for this.",
             "need": topic} for ticker, topic in topics.items()
        ])

    def test_06_unknown_metric_from_needs(self):
        """DELIBERATE PIN on RF8 builds; otherwise waits for RF8 to run NEEDS and record the gap."""
        helpers = ScriptedHelpers(needs=True, enough=True)
        run = self.run_question("What material risk does Apple describe?", helpers=helpers)
        self.assert_whole_path(run)
        self.assertTrue(helpers.calls["needs"])
        self.assertTrue(helpers.calls["enough"])
        rows = [row for row in run.record["unavailable"] if row["metric"] == "data_center_revenue"]
        self.assertEqual(len(rows), 1)
        self.assertRegex(rows[0]["status"], r"^unknown metric: data_center_revenue; available: .+")
        self.assertFalse([entry for entry in self.calls(run, "get_facts")
                          if entry["arguments"].get("metric") == "data_center_revenue"])

    def test_07_only_the_empty_company_is_not_found(self):
        """A: unscored passages make both companies unmet instead of only the empty company."""
        run = self.run_question("What material risk do Apple and Blank describe?")
        self.assert_whole_path(run)
        self.assertEqual(len(run.record["not_found"]), 1)
        row = run.record["not_found"][0]
        self.assertEqual(row["subject"], "ZZZ")
        workflow = run.record["workflow"]
        expected_need = next(need for need in workflow["needs"]["items"]
                             if need["kind"] == "passage" and need["company"] == "ZZZ")
        gap = self.passage_unmet(run)
        self.assertEqual([(row["ticker"], row["need"], row["topic"]) for row in gap],
                         [("ZZZ", expected_need["id"], expected_need["topic"])])
        self.assertEqual(self.passages_missing(run), "ZZZ: " + expected_need["topic"])
        silent = self.run_question("What material risk do Apple and Blank describe?", echo_gaps=False)
        self.assert_code_gaps(silent, {"ZZZ"})

    def test_08_google_alias_and_judge_acceptance(self):
        """E: Google remains in the search topic; A with judged evidence is the run-three guard."""
        helpers = ScriptedHelpers("antitrust risk")
        run = self.run_question(
            "What does Google say about antitrust risk in its latest annual report?",
            "--needs-model", "none", "--judge-model", "fixture-judge", "--enough-model", "none",
            helpers=helpers,
        )
        self.assert_whole_path(run)
        search_call, = self.calls(run, "search_text", "served")
        self.assertEqual(search_call["arguments"]["tickers"], ["GOOGL"])
        query = search_call["arguments"]["query"]
        for phrase in ("google", "alphabet", "googl"):
            self.assertNotIn(phrase, query.casefold())
        workflow = run.record["workflow"]
        self.assertEqual(workflow["scope"]["tickers"], ["GOOGL"])
        self.assert_judged_selections(run)
        self.assert_citations(run, ["GOOGL"])
        self.assertEqual(run.record["outcome"], "answered")
        self.assertEqual(run.record["not_found"], [])

    def test_09_regional_banks_judge_acceptance(self):
        """DELIBERATE PIN for A with the judge on: the run-three regional-banks acceptance guard."""
        helpers = ScriptedHelpers("commercial real estate office loans", answer_limit=2)
        run = self.run_question(
            SMALL_SECTOR_QUESTION, "--needs-model", "none", "--judge-model", "fixture-judge",
            "--enough-model", "none", helpers=helpers, small=True,
        )
        self.assert_whole_path(run)
        self.assertCountEqual(re.findall(r"^Evidence for [^\n]+ \(([^)]+)\):$", run.answer.bodies[0]["input"], re.M),
                              ["GOOGL", "AAPL", "MSFT"])
        self.assert_citations(run, ["GOOGL", "AAPL", "MSFT"])
        self.assertEqual(run.record["not_found"], [])
        self.assertEqual(self.passages_missing(run), "(none)")

    def test_10_topic_cleanup_and_code_refetch(self):
        """E and R: names remain in topics and code ENOUGH never requests Tesla's second search."""
        helpers = ScriptedHelpers("primary risk factors")
        run = self.run_question(
            COMPARISON_QUESTION, "--needs-model", "none", "--judge-model", "fixture-judge",
            "--enough-model", "none", helpers=helpers,
        )
        self.assert_whole_path(run)
        self.assert_topic_refetch(run)

    def test_11_not_found_beside_a_cited_claim(self):
        """N: today's record gives the generic missing-evidence wording beside a kept citation."""
        helpers = ScriptedHelpers("primary risk factors")
        run = self.run_question(
            COMPARISON_QUESTION, "--needs-model", "none", "--judge-model", "fixture-judge",
            "--enough-model", "none", helpers=helpers, extra_not_found=True,
        )
        self.assert_whole_path(run)
        cited = next(iter(run.answer.cited))
        row, = [row for row in run.record["not_found"] if row["subject"] == cited]
        self.assertEqual(row["reason"], "no evidence served")
        self.assertEqual(row["wording"], "Part of the question was not answered for this company from the filings searched.")
        self.assertIs(row["cited"], True)
        self.assertEqual(run.record["not_found"], [row])
        self.assertEqual(run.record["outcome"], "partial")
        self.assert_citations(run, ["AAPL", "TSLA", "MSFT"])
        self.assert_topic_refetch(run)


if __name__ == "__main__":
    unittest.main()
