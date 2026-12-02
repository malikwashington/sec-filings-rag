"""RF23–RF26. Filing restrictions at the workflow's tool and evidence boundaries."""
import copy
import json
import re
import unittest
from dataclasses import replace
from unittest.mock import patch

from filingqa import canonical, companies, model_steps, retrieve_first as rf, standin


QUESTION = "What does Google say about antitrust risk in its latest annual report?"
TOPIC = "antitrust risk"
FORMS = ["10-K", "10-Q"]
MODEL = "claude-opus-5-5"
ANNUAL = {"form": "10-K", "which": "latest"}
QUARTERLY = {"form": "10-Q", "which": "latest"}
DATES = {"A1": "2026-02-04", "A2": "2025-02-05", "A3": "2026-04-25", "A4": "2024-02-06"}


def need(id_="n1", kind="passage", company="each", period=None, restriction=None, topic=TOPIC):
    metric = {"fact": "revenue", "calculated": "free_cash_flow"}.get(kind)
    row = dict(id=id_, company=company, kind=kind, metric=metric,
               topic=topic if kind == "passage" else None, period=period)
    if restriction:
        row["restriction"] = restriction.copy()
    return row


def hit(accession, number=1, ticker="GOOGL"):
    handle = f"S-{ticker}-{accession}/{number}"
    return dict(kind="evidence", accession=accession, ticker=ticker, handle=handle,
                text=f"Fixture quotation {handle}.", form="10-Q" if accession == "A3" else "10-K",
                filed=DATES.get(accession, "2025-03-01"))


def filings(latest=None, periods=None):
    if latest is None:
        latest = {("GOOGL", "10-K"): dict(accession="A1", filed=DATES["A1"], period_end="2025-12-31")}
    periods = periods or {}
    return {
        "latest": lambda tickers, form: {t: latest[t, form] for t in tickers if (t, form) in latest},
        "period": lambda tickers, period: {t: periods.get((t, period), []) for t in tickers},
    }


def trace_row(need_id, ticker, accessions, kept, left_out, refetched, form=None,
              filed=None, period=None):
    return dict(need=need_id, ticker=ticker, accessions=accessions, form=form,
                filed=filed, which="latest" if form else None, period=period,
                kept=kept, left_out=left_out, refetched=refetched)


def mcp_result(action, items, server_stop=False):
    payload = dict(v=1, call_id="fixture", tool=action["tool"], items=items, left_out=None)
    if server_stop:
        payload["note"] = ["No more searches: answer now from what you have."]
    return {"type": "mcp_call", "status": "completed", "name": action["tool"],
            "arguments": canonical(action["arguments"]).decode(), "output": json.dumps(payload),
            "error": None}


class Tools:
    def __init__(self, search):
        self.search = search
        self.calls = []
        self.returned = {}

    def run(self, tool, actions):
        action, = actions
        self.calls.append(copy.deepcopy(action))
        if action["tool"] == "search_text":
            items = self.search(action)
            if items is None:  # A completed server stop on this search.
                return [{"type": "mcp_list_tools"}, mcp_result(action, [], server_stop=True)]
            self.returned.update((item["handle"], item) for item in items)
        elif action["tool"] == "select_evidence":
            items = [self.returned[h] for h in action["arguments"]["handles"]]
        elif action["tool"] == "get_facts":
            items = []
        else:
            raise AssertionError(f"Unexpected tool {action}")
        return [{"type": "mcp_list_tools"}, mcp_result(action, items)]


class Helpers:
    def __init__(self):
        self.needs_calls = 0
        self.judge_prompts = []
        self.enough_inputs = []
        self.verdicts = []

    def __call__(self, model, system, user, schema, **options):
        fields = schema["properties"]
        if "companies" in fields:
            self.needs_calls += 1
            value = dict(companies=[], sectors=[], phrases=[TOPIC], period=None,
                         needs=[need(company="GOOGL")], unknown_metrics=[])
        elif "none_answer" in fields:
            self.judge_prompts.append(user)
            numbers = re.findall(r"^\[(\d+)\] ", user, re.M)
            value = dict(items=[dict(n=int(n), grade="answers") for n in numbers], none_answer=False)
        else:
            received = json.loads(user)["needs"]
            self.enough_inputs.append(received)
            value = (self.verdicts.pop(0) if self.verdicts else
                     dict(verdict="enough", needs=[dict(id=n, state="met", next=None) for n in received]))
        return dict(status="ok", value=value, reason=None, cost_usd="0", seconds=0,
                    usage={"input_tokens": 10, "output_tokens": 2})


class Inner:
    def create_response(self, request):
        self.input = request["input"]
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "answer"}]}],
                "usage": None}


class WorkflowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = replace(companies.load(), stored=frozenset({"GOOGL", "MSFT", "IBM", "AMD"}))

    def workflow(self, *, question=TOPIC, tickers=("GOOGL",), needs=None, search=lambda a: (),
                 lookup=None, helpers_on=False, per_company=3, candidates=10, budget=None,
                 rounds=1, verdicts=()):
        self.tools = Tools(search)
        self.helpers = Helpers()
        self.helpers.verdicts.extend(verdicts)
        self.inner = Inner()
        model = MODEL if helpers_on else "none"
        settings = dict(needs_model=model if needs is None else "none", judge_model=model, enough_model=model,
                        bounds=rf.Bounds(rounds=rounds, per_company=per_company, candidates=candidates))
        if lookup is not None:
            settings["filings"] = lookup
        if budget is not None:
            settings["budget"] = budget
        provider = rf.WorkflowProvider(self.inner, self.table, self.helpers, settings)
        request = {"input": question + "\n\nCompanies in scope: " + ", ".join(tickers)
                   + ".\nForms in scope: 10-K, 10-Q.", "tools": [{"type": "mcp"}]}
        with patch.object(standin, "run_calls", self.tools.run):
            if needs is None:
                response = provider.create_response(request)
            else:
                # Supply the upstream MS10 contract when isolating an individual gather rule.
                with patch.object(model_steps, "code_needs", return_value=copy.deepcopy(needs)):
                    response = provider.create_response(request)
        self.state = response["workflow"]
        self.round = self.state["rounds"][-1]
        self.selected_payload = [p for r in response["output"] if r.get("name") == "select_evidence"
                                 for p in json.loads(r["output"])["items"]]

    def actions(self, name):
        return [a for a in self.tools.calls if a["tool"] == name]

    def planned_actions(self, name):
        """Calls for the needs the test supplied: not the key-figure lookups (`standard`
        needs, ids k1...) that the workflow adds for every in-scope company."""
        return [a for a in self.actions(name) if not a["need"].startswith("k")]

    def planned_needs(self):
        return [n for n in self.state["needs"]["items"] if not n.get("standard")]

    def judged_handles(self):
        return [g["handle"] for batch in self.round["judged"] for g in batch["grades"]]


class FactActionTests(WorkflowCase):
    def test_each_ticker_uses_its_latest_period_end(self):
        latest = {
            ("GOOGL", "10-K"): dict(accession="A1", filed=DATES["A1"], period_end="2025-12-31"),
            ("MSFT", "10-K"): dict(accession="M1", filed="2025-07-30", period_end="2025-06-30"),
            ("IBM", "10-K"): dict(accession="I1", filed="2026-02-01", period_end=None),
        }
        self.workflow(question="How did quarterly revenue change?", tickers=("GOOGL", "MSFT", "IBM", "AMD"),
                      needs=[need(kind="fact", restriction=ANNUAL)], lookup=filings(latest))
        for_ticker = {a["arguments"]["tickers"][0]: a["arguments"] for a in self.planned_actions("get_facts")}
        self.assertEqual(set(for_ticker), {"GOOGL", "MSFT", "IBM", "AMD"})
        for ticker, args in for_ticker.items():
            expected = dict(metric="revenue", span="year", tickers=[ticker])
            if ticker in ("GOOGL", "MSFT"):
                expected["period_end"] = latest[ticker, "10-K"]["period_end"]
            self.assertEqual(args, expected)

    def test_span_uses_form_even_without_store_lookups(self):
        for rule, question, kind, span in [
            (ANNUAL, "What was the quarterly revenue?", "fact", "year"),
            (QUARTERLY, "What was the annual free cash flow?", "calculated", "quarter"),
        ]:
            with self.subTest(form=rule["form"]):
                self.workflow(question=question, needs=[need(kind=kind, restriction=rule)])
                action, = self.planned_actions("get_facts")
                self.assertEqual(action["arguments"]["span"], span)
                self.assertNotIn("period_end", action["arguments"])

    def test_calculated_uses_quarterly_filing_and_explicit_date_wins(self):
        """DELIBERATE PIN. Each need makes one fact call with its own period."""
        latest = {("GOOGL", "10-Q"): dict(accession="A3", filed=DATES["A3"], period_end="2026-03-31")}
        self.workflow(needs=[need("n1", "calculated", restriction=QUARTERLY),
                             need("n2", "fact", restriction=QUARTERLY, period="2024-09-30")],
                      lookup=filings(latest))
        actual = [(a["need"], a["arguments"]) for a in self.planned_actions("get_facts")]
        self.assertCountEqual(actual, [
            ("n1", dict(tickers=["GOOGL"], metric="free_cash_flow", span="quarter", period_end="2026-03-31")),
            ("n2", dict(tickers=["GOOGL"], metric="revenue", span="quarter", period_end="2024-09-30")),
        ])

    def test_store_lookups_do_not_change_an_unrestricted_fact(self):
        """DELIBERATE PIN. Merely installing store lookups leaves the ordinary fact undated."""
        self.workflow(question="What was quarterly revenue?", needs=[need(kind="fact")], lookup=filings())
        action, = self.planned_actions("get_facts")
        self.assertEqual(action["arguments"], dict(metric="revenue", span="quarter", tickers=["GOOGL"]))
        self.assertNotIn("restricted", self.round)

    def test_unrestricted_facts_and_first_passage_query(self):
        """DELIBERATE PIN. Ordinary fact arguments and the first passage topic stay intact."""
        question = "What changed this quarter?"
        state = rf.new_state(question, ["GOOGL"], FORMS)
        items = [need(kind="fact"), need("n2", restriction=ANNUAL),
                 need("n3", "calculated", period="2024-06-30")]
        state["needs"]["items"] = items
        actions = rf.gather_actions(state, state["needs"], dict(question=question, companies=[], sectors=[]),
                                    self.table, rf.Bounds(candidates=8))
        self.assertEqual(actions, [
            dict(need="n1", tool="get_facts", arguments=dict(tickers=["GOOGL"], metric="revenue", span="quarter")),
            dict(need="n2", tool="search_text", arguments=dict(tickers=["GOOGL"], query=TOPIC, k=8, chars=1200)),
            dict(need="n3", tool="get_facts", arguments=dict(tickers=["GOOGL"], metric="free_cash_flow",
                                                            span="quarter", period_end="2024-06-30")),
        ])


class QueryTests(unittest.TestCase):
    def test_exact_suffixes_and_plain_query(self):
        for restriction, period, suffix in [(ANNUAL, None, " annual report 10-K"),
                                            (QUARTERLY, None, " quarterly report 10-Q"),
                                            (None, "FY2025-Q3", " FY2025-Q3"), (None, None, "")]:
            with self.subTest(suffix=suffix):
                self.assertEqual(rf.restriction_query(query=TOPIC, restriction=restriction, period=period),
                                 TOPIC + suffix)

    def test_200_character_boundary_preserves_the_suffix(self):
        for rule, period, suffix in [(ANNUAL, None, " annual report 10-K"),
                                     (QUARTERLY, None, " quarterly report 10-Q"),
                                     (None, "from-2025-03", " from-2025-03"), (None, None, "")]:
            for total in (199, 200, 201, 350):
                with self.subTest(suffix=suffix, total=total):
                    query = ("résumé0123456789" * 25)[:total - len(suffix)]
                    self.assertEqual(rf.restriction_query(query, rule, period), query[:200 - len(suffix)] + suffix)

    def test_truncating_a_plain_query_does_not_leave_a_trailing_space(self):
        self.assertEqual(rf.restriction_query("x" * 199 + " abc", None, None), "x" * 199)


class RoundTests(WorkflowCase):
    def test_period_allowlists_are_ticker_specific_and_keep_the_canonical_period(self):
        """DELIBERATE PIN. An empty period lookup admits no hits for its ticker."""
        # read_period("FY2025-Q2") can lose Q2. The lookup accepts this whole string.
        period = "FY2025-Q2"
        allowed = {"GOOGL": ["A1", "A2"], "MSFT": ["M1"], "IBM": []}
        sources = {"GOOGL": ["A2", "A3", "A1"], "MSFT": ["M2", "M1"], "IBM": ["I1"]}
        def search(action):
            args = action["arguments"]
            ticker, = args["tickers"]
            if args["query"] == TOPIC:
                return [hit(acc, ticker=ticker) for acc in sources[ticker]]
            self.assertIn(ticker, ("MSFT", "IBM"))
            self.assertEqual(args["query"], TOPIC + " " + period)
            if ticker == "IBM":
                return [hit("I2", ticker=ticker)]
            return [hit("M1", 2, ticker)]

        self.workflow(tickers=("GOOGL", "MSFT", "IBM"), needs=[need(period=period)], per_company=2,
                      lookup=filings(periods={(t, period): a for t, a in allowed.items()}), search=search)
        self.assertCountEqual(self.round["restricted"], [
            trace_row("n1", "GOOGL", allowed["GOOGL"], 2, 1, False, period=period),
            trace_row("n1", "MSFT", allowed["MSFT"], 2, 1, True, period=period),
            trace_row("n1", "IBM", [], 0, 2, True, period=period),
        ])
        self.assertCountEqual(self.judged_handles(), [hit("A2")["handle"], hit("A1")["handle"],
                              hit("M1", ticker="MSFT")["handle"], hit("M1", 2, "MSFT")["handle"]])

    def test_readable_period_phrase_uses_the_parsed_period(self):
        self.workflow(needs=[need(period="second quarter of 2025")],
                      lookup=filings(periods={("GOOGL", "2025-Q2"): ["A2"]}), per_company=1,
                      search=lambda _: [hit("A1"), hit("A2")])
        self.assertEqual(self.round["restricted"], [
            trace_row("n1", "GOOGL", ["A2"], 1, 1, False, period="2025-Q2")])
        self.assertEqual(self.judged_handles(), [hit("A2")["handle"]])

    def test_no_matching_latest_refetches_once_and_forwards_nothing(self):
        for first in ([], [hit("A2")]):
            with self.subTest(initial_hits=len(first)):
                self.workflow(needs=[need(restriction=QUARTERLY)], lookup=filings(latest={}),
                              search=lambda a: [hit("A3")] if "10-Q" in a["arguments"]["query"] else first)
                self.assertEqual([a["arguments"]["query"] for a in self.actions("search_text")],
                                 [TOPIC, TOPIC + " quarterly report 10-Q"])
                self.assertEqual(self.round["restricted"], [
                    trace_row("n1", "GOOGL", [], 0, len(first) + 1, True, form="10-Q")])
                self.assertEqual(self.judged_handles(), [])
                self.assertEqual(self.state["selected"], [])

    def test_quarterly_refetch_reuses_the_admitted_search_limits(self):
        # Give run_round a valid search with nondefault k and chars. Both calls
        # must use those limits even if gather_actions' defaults ever change.
        plan = rf.gather_actions
        def small_search(*args, **kwargs):
            actions = plan(*args, **kwargs)
            action, = [a for a in actions if a["tool"] == "search_text"]
            action["arguments"].update(k=4, chars=350)
            return actions

        latest = {("GOOGL", "10-K"): dict(accession="A1", filed=DATES["A1"], period_end=None),
                  ("GOOGL", "10-Q"): dict(accession="A3", filed=DATES["A3"], period_end=None)}
        def search(action):
            if action["arguments"]["query"] == TOPIC:
                return [hit("A1"), hit("A2"), hit("A3")]
            return [hit("A3", 2), hit("A4")]

        with patch.object(rf, "gather_actions", small_search):
            self.workflow(needs=[need(restriction=QUARTERLY)], lookup=filings(latest),
                          search=search, per_company=2)
        first, retry = self.actions("search_text")
        self.assertEqual(retry, {**first, "arguments": dict(query=TOPIC + " quarterly report 10-Q",
                                                           tickers=["GOOGL"], k=4, chars=350)})
        self.assertEqual(self.round["restricted"], [
            trace_row("n1", "GOOGL", ["A3"], 2, 3, True, form="10-Q", filed=DATES["A3"])])
        self.assertEqual(self.selected_payload, [hit("A3"), hit("A3", 2)])

    def test_second_search_merges_after_the_first_without_duplicate_handles(self):
        def search(action):
            if action["arguments"]["query"] == TOPIC:
                return [hit("A2"), hit("A1", 8), hit("A4"), hit("A1", 3)]
            return [hit("A1", 3), hit("A1", 1), hit("A3"), hit("A1", 5)]

        self.workflow(needs=[need(restriction=ANNUAL)], lookup=filings(), search=search,
                      candidates=4, per_company=3)
        expected = [hit("A1", n)["handle"] for n in (8, 3, 1, 5)]
        self.assertEqual(self.judged_handles(), expected)
        self.assertEqual(self.state["selected"][0]["handles"], expected[:3])
        row, = self.round["restricted"]
        self.assertIs(row["refetched"], True)
        self.assertEqual(row["left_out"], 3)

    def test_duplicate_initial_handle_does_not_fill_the_quota(self):
        """DELIBERATE PIN. The initial quota counts distinct allowed handles."""
        def search(action):
            return [hit("A1"), hit("A1")] if action["arguments"]["query"] == TOPIC else [hit("A1", 2)]

        self.workflow(needs=[need(restriction=ANNUAL)], lookup=filings(), search=search, per_company=2)
        self.assertEqual([a["arguments"]["query"] for a in self.actions("search_text")],
                         [TOPIC, TOPIC + " annual report 10-K"])
        self.assertEqual(self.judged_handles(), [hit("A1")["handle"], hit("A1", 2)["handle"]])

    def test_refetch_is_independent_for_each_need_and_ticker(self):
        items = [need("n1", restriction=ANNUAL), need("n2", topic="patents", restriction=ANNUAL)]
        latest = {(t, "10-K"): dict(accession=a, filed=DATES["A1"], period_end=None)
                  for t, a in [("GOOGL", "A1"), ("MSFT", "M1")]}
        def search(action):
            ticker, = action["arguments"]["tickers"]
            accession = latest[ticker, "10-K"]["accession"]
            full = action["need"] == "n1" and ticker == "GOOGL"
            if "10-K" in action["arguments"]["query"]:
                return []  # Still short. No third attempt within this round.
            return [hit(accession, n, ticker) for n in range(2 if full else 1)]

        self.workflow(needs=items, tickers=("GOOGL", "MSFT"), per_company=2,
                      lookup=filings(latest), search=search)
        expected = []
        for item in items:
            for t in ("GOOGL", "MSFT"):
                full = (item["id"], t) == ("n1", "GOOGL")
                expected.append(trace_row(item["id"], t, [latest[t, "10-K"]["accession"]],
                                          2 if full else 1, 0, not full, form="10-K", filed=DATES["A1"]))
        self.assertCountEqual(self.round["restricted"], expected)
        self.assertCountEqual([(a["need"], a["arguments"]["tickers"], a["arguments"]["query"])
                               for a in self.actions("search_text") if "10-K" in a["arguments"]["query"]],
                              [("n1", ["MSFT"], TOPIC + " annual report 10-K"),
                               ("n2", ["GOOGL"], "patents annual report 10-K"),
                               ("n2", ["MSFT"], "patents annual report 10-K")])

    def test_second_round_can_refetch_again_for_just_the_short_ticker(self):
        retry = "competition inquiry"
        tickers = ("GOOGL", "MSFT")
        latest = {(t, "10-K"): dict(accession=a, filed=DATES["A1"], period_end=None)
                  for t, a in zip(tickers, ("A1", "M1"))}
        def search(action):
            args = action["arguments"]
            items = []
            for ticker in args["tickers"]:
                accession = latest[ticker, "10-K"]["accession"]
                second_round = args["query"].startswith(retry)
                if args["query"].endswith("10-K"):
                    numbers = [4 if second_round else 2]
                elif second_round:
                    numbers = [3] if ticker == "GOOGL" else [3, 4]
                else:
                    numbers = [1]
                items.extend(hit(accession, n, ticker) for n in numbers)
                items.append(hit("OLD", ticker=ticker))
            return items

        more = dict(verdict="gather_more", needs=[dict(id="n1", state="not_met",
                                                      next=dict(action="search", value=retry))])
        self.workflow(tickers=tickers, needs=[need(restriction=ANNUAL)], search=search,
                      lookup=filings(latest), helpers_on=True, rounds=2, per_company=2, verdicts=[more])
        first, second = self.state["rounds"]
        self.assertCountEqual(first["restricted"], [
            trace_row("n1", t, [latest[t, "10-K"]["accession"]], 2, 2, True, form="10-K", filed=DATES["A1"])
            for t in tickers])
        self.assertCountEqual(second["restricted"], [
            trace_row("n1", "GOOGL", ["A1"], 2, 2, True, form="10-K", filed=DATES["A1"]),
            trace_row("n1", "MSFT", ["M1"], 2, 1, False, form="10-K", filed=DATES["A1"]),
        ])
        retries = [a for a in second["actions"] if a["arguments"]["query"] == retry + " annual report 10-K"]
        extra, = retries
        self.assertEqual((extra["need"], extra["arguments"]["tickers"]), ("n1", ["GOOGL"]))

    def test_refetch_obeys_call_and_character_reservations(self):
        """DELIBERATE PIN. The trace counts only a retry that reached the tool."""
        for slots, chars, cause in [(2, 100_000, "max_tool_calls"), (8, 42_000, "max_result_chars")]:
            with self.subTest(cause=cause):
                self.workflow(needs=[need(restriction=ANNUAL)], lookup=filings(),
                              search=lambda _: [hit("A2"), hit("A1")],
                              budget=dict(max_tool_calls=slots, max_result_chars=chars, per_call=32_000))
                self.assertEqual([a["tool"] for a in self.tools.calls], ["search_text", "select_evidence"])
                stop = self.state["stop"]
                self.assertIsNotNone(stop)
                self.assertEqual((stop["step"], stop["cause"], stop["sequence"], stop["calls"]),
                                 ("gather", cause, 2, 1))
                self.assertEqual([p["accession"] for p in self.selected_payload], ["A1"])
                row, = self.round["restricted"]
                self.assertIs(row["refetched"], False)

    def test_admitted_refetch_server_stop_preserves_first_search_evidence(self):
        """DELIBERATE PIN. A server stop ends gathering before the next need."""
        def search(action):
            return [hit("A2"), hit("A1")] if action["arguments"]["query"] == TOPIC else None

        self.workflow(needs=[need(restriction=ANNUAL), need("n2", topic="patents")],
                      lookup=filings(), search=search)
        self.assertEqual([a["arguments"]["query"] for a in self.actions("search_text")],
                         [TOPIC, TOPIC + " annual report 10-K"])
        stop = self.state["stop"]
        self.assertIsNotNone(stop)
        self.assertEqual((stop["step"], stop["cause"], stop["tool"], stop["sequence"]),
                         ("gather", "server_stop", "search_text", 2))
        row, = self.round["restricted"]
        self.assertIs(row["refetched"], True)
        self.assertEqual(self.selected_payload, [hit("A1")])

    def test_no_filter_or_trace_without_applicable_lookup(self):
        """DELIBERATE PIN. Both a filing constraint and the store hooks are required."""
        for item, lookup in [(need(restriction=ANNUAL), None), (need(period="2025"), None),
                             (need(), filings()), (need(period="undated"), filings())]:
            with self.subTest(item=item, has_lookup=lookup is not None):
                offered = [hit("A2"), hit("A3")]
                self.workflow(needs=[item], lookup=lookup, search=lambda _: offered)
                self.assertEqual(len(self.actions("search_text")), 1)
                self.assertEqual(self.selected_payload, offered)
                self.assertNotIn("restricted", self.round)

    def test_run_round_without_filings_gives_the_judge_all_accessions(self):
        """DELIBERATE PIN. Installing a restriction alone leaves ordinary judging active."""
        state = rf.new_state(QUESTION, ["GOOGL"], FORMS)
        state["settings"]["judge_model"] = MODEL
        state["needs"]["items"] = [need(restriction=ANNUAL)]
        offered = [hit("A2"), hit("A3"), hit("A1")]
        tools = Tools(lambda _: offered)
        observed = []
        def judge(ticker, topic, passages):
            observed.extend(passages)
            return dict(status="scored", grades=[dict(handle=p["handle"], grade="answers") for p in passages],
                        none_answer=False, forward=[p["handle"] for p in passages],
                        usage=None, cost_usd="0", reason=None)

        action = dict(need="n1", tool="search_text", arguments=dict(query=TOPIC, tickers=["GOOGL"], k=4, chars=350))
        with patch.object(standin, "run_calls", tools.run):
            rf.run_round(state, [action], {"type": "mcp"}, judge, rf.Bounds(per_company=4))
        self.assertEqual(observed, offered)
        self.assertEqual(tools.calls, [action])
        self.assertNotIn("restricted", state["rounds"][0])

    def test_enough_on_the_first_call_needs_only_one_search(self):
        """DELIBERATE PIN. Exactly per_company and one above both use one search."""
        for kept in (3, 4):
            with self.subTest(kept=kept):
                self.workflow(needs=[need(restriction=ANNUAL)], lookup=filings(), per_company=3,
                              search=lambda _: [hit("A1", n) for n in range(kept)] + [hit("A2")])
                self.assertEqual(len(self.actions("search_text")), 1)


class GoogleAcceptanceTests(WorkflowCase):
    def google(self, *, helpers_on, first_count):
        first = [hit("A1"), hit("A2"), hit("A3"), hit("A4")]
        first += [hit("A1", n) for n in range(2, first_count + 1)]
        more = [hit("A1", 2), hit("A1", 3)]
        def search(action):
            return more if "10-K" in action["arguments"]["query"] else first

        self.workflow(question=QUESTION, lookup=filings(), helpers_on=helpers_on, search=search)
        item, = self.planned_needs()
        self.assertEqual(self.state["needs"]["status"], "scored" if helpers_on else "code")
        self.assertEqual(self.helpers.needs_calls, int(helpers_on))
        kept = [hit("A1", n) for n in (1, 2, 3)]
        handles = [p["handle"] for p in kept]
        self.assertEqual(self.judged_handles(), handles)
        self.assertEqual([p["handle"] for p in self.selected_payload], handles)
        self.assertEqual([p["accession"] for p in self.selected_payload], ["A1"] * 3)
        selected, = self.state["selected"]
        self.assertEqual((selected["ticker"], selected["handles"]), ("GOOGL", handles))
        prompts = "\n".join(self.helpers.judge_prompts)
        if helpers_on:
            for p in kept:
                self.assertIn(p["text"], prompts)
            enough, = self.helpers.enough_inputs
            self.assertEqual([p["handle"] for p in enough[item["id"]]["evidence"]], handles)
        else:
            self.assertEqual((self.helpers.judge_prompts, self.helpers.enough_inputs), ([], []))
        for p in first[1:4]:
            self.assertNotIn(p["text"], prompts)
            self.assertNotIn(p["handle"], self.inner.input)
        for p in kept:
            self.assertIn(p["text"], self.inner.input)

        refetched = first_count < 3
        self.assertEqual(self.round["restricted"], [
            trace_row(item["id"], "GOOGL", ["A1"], 3, 3, refetched, form="10-K", filed=DATES["A1"])])
        searches = self.actions("search_text")
        self.assertEqual(len(searches), 2 if refetched else 1)
        first_args = searches[0]["arguments"]
        self.assertEqual(first_args["query"], item["topic"])
        if refetched:
            self.assertEqual(searches[1], {**searches[0], "arguments": {
                **first_args, "query": first_args["query"] + " annual report 10-K", "tickers": ["GOOGL"]}})
        # The searches come first; the key-figure fact lookups follow, numbered on from them.
        self.assertEqual(self.round["actions"][:len(searches)],
                         [{**a, "sequence": n} for n, a in enumerate(searches, 1)])
        key_figures = self.round["actions"][len(searches):]
        self.assertEqual([(a["need"], a["tool"]) for a in key_figures],
                         [(f"k{n}", "get_facts") for n in range(1, len(rf.KEY_METRICS) + 1)])
        self.assertEqual([a["sequence"] for a in key_figures],
                         list(range(len(searches) + 1, len(searches) + len(key_figures) + 1)))

    def test_code_needs_with_all_model_helpers_off(self):
        self.google(helpers_on=False, first_count=1)

    def test_model_needs_with_null_period_filters_before_the_judge(self):
        self.google(helpers_on=True, first_count=1)

    def test_model_needs_with_enough_latest_hits_skips_refetch(self):
        self.google(helpers_on=True, first_count=3)
