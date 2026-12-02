"""MS1–MS3, the W4/W6/W7 model boundaries. Only the injected AN1 callable is used."""
import importlib
import inspect
import json
import re
import tempfile
import unittest
from pathlib import Path

from filingqa.search import read_period

ROOT = Path(__file__).resolve().parents[3]
METRICS = json.loads((ROOT / "filingqa/resources/metrics.json").read_text())
CALCULATED = {"ebitda", "ebitda_margin", "free_cash_flow", "operating_margin", "revenue_growth"}
MODEL = "claude-opus-5-5"
QUESTION = "What reserve did the company report?"
FORMS = ["10-K", "10-Q"]
LABEL = "Regional Banks"
COMPANY = {"ticker": "KEY", "name": "KeyCorp", "how": "name", "text": "KeyCorp"}
RESOLUTION = {"v": 1, "companies": [COMPANY], "sectors": [], "not_in_corpus": [],
              "table_sha256": "e" * 64}
USAGE = {"input_tokens": 1234, "output_tokens": 29}


def steps():
    return importlib.import_module("filingqa.model_steps")


def rubric(step):
    def obj(**properties):
        return {"type": "object", "additionalProperties": False,
                "required": list(properties), "properties": properties}

    def array(item):
        return {"type": "array", "items": item}

    def choices(*values):
        return {"type": "string", "enum": list(values)}

    string = {"type": "string"}
    nullable = {"type": ["string", "null"]}
    if step == "judge":
        schema = obj(items=array(obj(n={"type": "integer"}, grade=choices("answers", "part", "related"))),
                     none_answer={"type": "boolean"})
    elif step == "needs":
        item = obj(id=string, kind=choices("passage", "fact", "calculated"), company=string,
                   topic=nullable, metric=nullable, period=nullable)
        schema = obj(companies=array(string), sectors=array(string), phrases=array(string), period=nullable,
                     needs=array(item), unknown_metrics=array(string))
    else:
        suggestion = obj(action=choices("search", "other_period", "other_form", "give_up"), value=nullable)
        row = obj(id=string, state=choices("met", "partly", "not_met"),
                  next={"anyOf": [suggestion, {"type": "null"}]})
        schema = obj(needs=array(row), verdict=choices("enough", "gather_more", "cannot_answer"))
    return {"text": f"Fixture rubric for {step}.", "schema": schema}


class Client:
    def __init__(self, value=None, status="ok", reason=None):
        self.result = {"status": status, "value": value, "reason": reason, "usage": USAGE.copy(),
                       "cost_usd": "0.0055", "seconds": 1.25}
        self.calls = []

    def __call__(self, model, system, user, schema, **options):
        self.calls.append((model, system, user, schema, options))
        return self.result.copy()


def passage(n, text=None):
    form, filed = ("10-Q", "2025-08-01") if n % 2 else ("10-K", "2025-02-15")
    accession = f"0000000001-25-{n:06d}"
    text = f"Reserve detail {n}." if text is None else text
    return {"kind": "evidence", "handle": f"S-{accession}/0@0-{len(text)}", "text": text,
            "ticker": "KEY", "form": form, "filed": filed, "accession": accession,
            "passage_id": f"P-{n:016x}"}


def ranking(*pairs, none=False):
    return {"items": [{"n": n, "grade": grade} for n, grade in pairs], "none_answer": none}


def need(id="n1", kind="passage", company="each", topic="reserve changes", metric=None, period=None):
    return dict(id=id, kind=kind, company=company, topic=topic, metric=metric, period=period)


def proposal(**changes):
    return {"companies": [], "sectors": [], "phrases": ["reserve changes"], "period": None,
            "needs": [need()], "unknown_metrics": [], **changes}


def action(name, value=None):
    return {"action": name, "value": value}


def verdict_row(id, state, next_action=None):
    return {"id": id, "state": state, "next": next_action}


class StepCase(unittest.TestCase):
    def check_call(self, client, step):
        self.assertEqual(len(client.calls), 1)
        model, system, user, schema, options = client.calls[0]
        self.assertEqual((model, system, schema), (MODEL, rubric(step)["text"], rubric(step)["schema"]))
        self.assertEqual(options.get("effort", "low"), "low")
        self.assertIsInstance(user, str)
        return user

    def check_result(self, result, keys, status):
        self.assertEqual(set(result), set(keys.split()) | {"status", "usage", "cost_usd", "reason"})
        self.assertEqual((result["status"], result["usage"], result["cost_usd"]),
                         (status, USAGE, "0.0055"))


class SignatureTests(StepCase):
    def test_public_entry_points(self):
        api = steps()
        defaults = {("code_needs", "resolution"): None, ("code_enough", "rounds_left"): 0}
        for name, params in {
            "judge": "client_call model question company topic passages rubric",
            "needs": "client_call model question resolution metrics labels forms rubric table",
            "code_needs": "question scope_tickers metrics resolution",
            "enough": "client_call model question needs evidence_by_need round_no rounds_left rubric",
            "code_enough": "needs evidence_by_need rounds_left",
        }.items():
            with self.subTest(name=name):
                parameters = inspect.signature(getattr(api, name)).parameters
                self.assertEqual(list(parameters), params.split())
                for parameter in parameters.values():
                    self.assertEqual(parameter.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                    if (name, parameter.name) in defaults:
                        self.assertEqual(parameter.default, defaults[name, parameter.name])
                    else:
                        self.assertIs(parameter.default, inspect.Parameter.empty)


class JudgeTests(StepCase):
    def judge(self, client, passages, topic=QUESTION):
        result = steps().judge(client, MODEL, QUESTION, COMPANY, topic, passages, rubric("judge"))
        message = self.check_call(client, "judge")
        return result, message

    def test_measured_user_message(self):
        # The topic is the question itself, so both W6 inputs are present in the
        # experiment's verbatim message without inventing a separate Topic: line.
        boundary = "α" * 1199 + "🦦"
        passages = [passage(1, boundary + "X"), passage(2, "Second paragraph.\nNext line.")]
        _, message = self.judge(Client(ranking(none=True)), passages)
        self.assertEqual(message, "Question: What reserve did the company report?\n\nCandidates:\n"
                         "[1] KeyCorp (KEY), form 10-Q, filed 2025-08-01\n" + boundary +
                         "\n\n[2] KeyCorp (KEY), form 10-K, filed 2025-02-15\nSecond paragraph.\nNext line.")

    def test_distinct_need_topic_reaches_judge(self):
        _, message = self.judge(Client(ranking(none=True)), [passage(1)], topic="office loan exposure")
        self.assertIn(QUESTION, message)
        self.assertIn("office loan exposure", message)

    def test_twenty_passages_ten_listed_six_forwarded(self):
        passages = [passage(i) for i in (*range(2, 21, 2), *range(1, 20, 2))]
        pairs = [(12, "related"), (7, "part"), (20, "answers"), (2, "related"), (1, "answers"),
                 (11, "part"), (3, "related"), (18, "related"), (4, "related"), (5, "related")]
        result, message = self.judge(Client(ranking(*pairs)), passages)
        blocks = [f"[{i}] KeyCorp (KEY), form {p['form']}, filed {p['filed']}\n{p['text']}"
                  for i, p in enumerate(passages, 1)]
        self.assertEqual(message.split("Candidates:\n", 1)[1], "\n\n".join(blocks))
        self.check_result(result, "grades none_answer forward", "scored")
        self.assertIs(result["none_answer"], False)
        self.assertEqual(result["grades"], [
            {"handle": p["handle"], "grade": dict(pairs).get(i, "not relevant")}
            for i, p in enumerate(passages, 1)])
        self.assertEqual(result["forward"], [passages[i - 1]["handle"] for i in (20, 1, 7, 11, 12, 2)])

    def test_none_answer_preserved_independently_of_grades(self):
        passages = [passage(1), passage(2)]
        for grade, flag in ((None, True), ("related", True), ("related", False), ("answers", True)):
            with self.subTest(grade=grade, flag=flag):
                pairs = [(2, grade)] if grade else []
                result, _ = self.judge(Client(ranking(*pairs, none=flag)), passages)
                self.assertIs(result["none_answer"], flag)
                self.assertEqual(result["status"], "scored")
                self.assertEqual(result["forward"], [passages[1]["handle"]] if pairs else [])
                self.assertEqual(result["grades"], [
                    {"handle": passages[0]["handle"], "grade": "not relevant"},
                    {"handle": passages[1]["handle"], "grade": grade or "not relevant"}])

    def check_fallback(self, client, status):
        passages = [passage(i) for i in (8, 1, 12, 5, 2, 7, 6, 4, 10, 3, 11, 9)]
        result, _ = self.judge(client, passages)
        self.check_result(result, "grades none_answer forward", status)
        self.assertTrue(result["reason"])
        self.assertEqual(result["grades"], [{"handle": p["handle"], "grade": "unscored"} for p in passages])
        self.assertEqual(result["forward"], [p["handle"] for p in passages[:6]])

    def test_bad_shape_is_unscored_without_repair(self):
        for value in (None, [], {}, {"items": []}, {"items": {}, "none_answer": False},
                      {"items": [], "none_answer": 0}, {**ranking(), "extra": False},
                      ranking((1, "good")), ranking((True, "part")), ranking(("1", "part")),
                      {"items": [{"n": 1}], "none_answer": False},
                      {"items": [{"n": 1, "grade": "part", "score": 1}], "none_answer": False}):
            with self.subTest(value=value):
                self.check_fallback(Client(value), "unscored")

    def test_invalid_numbers_and_eleventh_item_discard_entire_ranking(self):
        for numbers in ([8, 0], [8, 13], [8, 1, 8], range(1, 12)):
            with self.subTest(numbers=numbers):
                self.check_fallback(Client(ranking(*[(n, "answers") for n in numbers])), "unscored")

    def test_an1_non_end_turn_and_transport_failure(self):
        for status, reason in (("unscored", "stop_reason: max_tokens"), ("failed", "HTTP 503")):
            with self.subTest(status=status):
                self.check_fallback(Client(status=status, reason=reason), status)


def company_table(folder):
    """Load a tiny table through B5. Only KEY and RF have filings in this fixture."""
    from filingqa import companies

    rows = []
    for cik, (ticker, name) in enumerate((("KEY", "KeyCorp"), ("RF", "Regions"), ("NP", "North Pine")), 1):
        rows.append({"cik": cik, "name": name, "tickers": [ticker], "ticker_aliases": [ticker],
                     "names": [name.lower()], "former_names": [], "sic": "6020", "sic_label": "Banks",
                     "sector": "Financials", "sub_industry": LABEL})
    catalog, aliases = folder / "companies.json", folder / "aliases.json"
    catalog.write_text(json.dumps({"v": 1, "source": {"catalog_sha256": "0" * 64, "submissions": 3},
                                   "companies": rows}))
    aliases.write_text(json.dumps({"v": 1, "names": {}, "ticker_words": [], "common_words": [], "sectors": {}}))
    # Supply stored membership through load, so any indexes it builds use the same store.
    from tests.support.s1b import build_store, filing
    store = build_store(folder / "store.sqlite", [
        filing(f"0000000001-25-{i:06d}", ticker, "10-K", "2025-02-01", [])
        for i, ticker in enumerate(("KEY", "RF"), 1)])
    return companies.load(store_path=store, companies_path=catalog, aliases_path=aliases)


class NeedsTests(StepCase):
    def setUp(self):
        self.api = steps()
        self.table = company_table(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.resolution = {**RESOLUTION, "table_sha256": self.table.sha256}

    def run_needs(self, client, resolution=None):
        result = self.api.needs(client, MODEL, QUESTION,
                                self.resolution if resolution is None else resolution,
                                METRICS, [LABEL], FORMS, rubric("needs"), self.table)
        message = self.check_call(client, "needs")
        status = "scored" if client.result["status"] == "ok" else client.result["status"]
        self.check_result(result, "items dropped proposed unknown_metrics scope_hint", status)
        return result, message

    def test_single_call_contains_lookup_and_planning_inputs(self):
        _, message = self.run_needs(Client(proposal()))
        for word in (QUESTION, "KeyCorp", "KEY", LABEL, *FORMS):
            with self.subTest(word=word):
                self.assertIn(word, message)
        # Read either "tagged: cash, ..." or "cash (tagged)", including JSON
        # equivalents. Every metric must have the right mark in one reading.
        expected = {m: "calculated" if m in CALCULATED else "tagged" for m in METRICS}
        kinds = {"tagged", "calculated"}
        tokens = [w for w in re.findall(r"\w+", message.casefold()) if w in expected or w in kinds]

        def classifications(words):
            marked = {}
            kind = None
            for word in words:
                if word in kinds:
                    kind = word
                else:
                    marked[word] = kind
            return marked

        self.assertIn(expected, (classifications(tokens), classifications(reversed(tokens))))

    def check_scope(self, result, tickers):
        hint = result["scope_hint"]
        members = hint.get("tickers") if isinstance(hint, dict) else hint
        self.assertIsInstance(members, (list, tuple))
        self.assertCountEqual(members, tickers)

    def test_proposed_companies_and_sector_validation(self):
        empty = {**self.resolution, "companies": []}
        value = proposal(companies=["KeyCorp", "QZXQ"], sectors=[LABEL, "All Banks"])
        result, _ = self.run_needs(Client(value), empty)
        accepted = json.dumps([result["proposed"], result["scope_hint"]])
        for token in ("QZXQ", "All Banks"):
            self.assertNotIn(token, accepted)
            self.assertIn(token, json.dumps(result["dropped"]))
        self.check_scope(result, ["KEY"])
        self.assertIn(LABEL, json.dumps(result["proposed"]))

    def test_resolution_beats_conflicting_proposal(self):
        value = proposal(companies=["Regions"], sectors=[LABEL],
                         needs=[need(company="Regions"), need("n2", company="KeyCorp")])
        result, _ = self.run_needs(Client(value))
        self.check_scope(result, ["KEY"])
        self.assertEqual([row["company"] for row in result["items"]], ["KEY"])

    def test_named_need_for_proposed_company_or_stored_sector_member(self):
        empty = {**self.resolution, "companies": []}
        sector = {"label": LABEL, "text": LABEL, "tickers": ["KEY", "RF"]}
        for resolution, proposed, scope in (
            (empty, {"companies": ["Regions"]}, ["RF"]),
            (empty, {"sectors": [LABEL]}, ["KEY", "RF"]),
            ({**empty, "sectors": [sector]}, {}, ["KEY", "RF"]),
        ):
            with self.subTest(resolution=resolution, proposed=proposed):
                value = proposal(**proposed, needs=[need(company="Regions")])
                result, _ = self.run_needs(Client(value), resolution)
                self.check_scope(result, scope)
                self.assertEqual([row["company"] for row in result["items"]], ["RF"])

    def test_catalog_company_without_filings_survives_for_unavailable(self):
        value = proposal(companies=["NP", "KeyCorp", "QZXQ"], needs=[need(company="NP"), need("n2")])
        result, _ = self.run_needs(Client(value), {**self.resolution, "companies": []})
        # D1 needs the canonical ticker and legal name even though it cannot search NP.
        absent = result["proposed"]["not_in_corpus"]
        self.assertEqual([(row["ticker"], row["name"]) for row in absent], [("NP", "North Pine")])
        self.check_scope(result, ["KEY"])
        self.assertIn("QZXQ", json.dumps(result["dropped"]))
        self.assertFalse(any(row["company"] == "NP" for row in result["items"]))

    def test_phrases_length_count_and_bad_period(self):
        phrases = ["αβ", "🦦" * 80, "loan reserve", "reserve exposure", "extra wording"]
        result, _ = self.run_needs(Client(proposal(phrases=phrases, period="after the merger")))
        self.assertEqual(result["proposed"]["phrases"], phrases[:4])
        self.assertIsNone(result["proposed"]["period"])
        for token in ("extra wording", "after the merger"):
            self.assertIn(token, json.dumps(result["dropped"]))
        for bad in ("x", "🦦" * 81):
            with self.subTest(length=len(bad)):
                result, _ = self.run_needs(Client(proposal(phrases=["loan losses", bad], period="2024")))
                kept = result["proposed"]["phrases"]
                self.assertIn("loan losses", kept)
                self.assertTrue(all(2 <= len(p) <= 80 for p in kept))
                self.assertEqual(result["proposed"]["period"], read_period("2024"))

        period = "first quarter of fiscal 2025"
        result, _ = self.run_needs(Client(proposal(period=period)))
        self.assertIn(result["proposed"]["period"], (period, read_period(period)))

    def test_need_company_is_each_or_resolves_in_scope(self):
        companies = ["KeyCorp", "each", "Regions", "North Pine", "QZXQ"]
        value = proposal(needs=[need(f"n{i}", company=name, topic=f"topic {i}")
                                for i, name in enumerate(companies, 1)])
        result, _ = self.run_needs(Client(value))
        self.assertCountEqual([(r["topic"], r["company"]) for r in result["items"]],
                              [("topic 1", "KEY"), ("topic 2", "each")])
        self.assertTrue(result["dropped"])

    def test_unknown_metrics_from_both_sources_never_become_needs(self):
        value = proposal(companies=["KeyCorp", "Regions"],
                         needs=[need(), need("n2", "fact", "KeyCorp", None, "office_rent"),
                                need("n3", "fact", "Regions", None, "loan_fees")],
                         unknown_metrics=["branch_visits"])
        result, _ = self.run_needs(Client(value), {**self.resolution, "companies": []})
        self.assertEqual(result["items"], [need()])
        # A directly named metric may be bare. D1 needs a ticker for each
        # rejected company-specific need, even after removing it from items.
        pairs = [(row.get("company", row.get("ticker", "")), row["metric"])
                 if isinstance(row, dict) else ("", row) for row in result["unknown_metrics"]]
        self.assertCountEqual(pairs, [("KEY", "office_rent"), ("RF", "loan_fees"), ("", "branch_visits")])

    def test_wrong_metric_kinds_corrected_for_all_seventeen(self):
        for metric in METRICS:
            with self.subTest(metric=metric):
                expected = "calculated" if metric in CALCULATED else "fact"
                wrong = "fact" if expected == "calculated" else "calculated"
                result, _ = self.run_needs(Client(proposal(needs=[need(kind=wrong, topic=None, metric=metric)])))
                self.assertEqual([(r["metric"], r["kind"]) for r in result["items"]], [(metric, expected)])
                self.assertFalse(result["unknown_metrics"])

    def test_twelve_needs_unique_ids_and_tail_cut(self):
        for size in (12, 13):
            with self.subTest(size=size):
                rows = [need(id="n1", topic=f"topic {i}") for i in range(size)]
                result, _ = self.run_needs(Client(proposal(needs=rows)))
                self.assertEqual([(r["id"], r["topic"]) for r in result["items"]],
                                 [(f"n{i + 1}", f"topic {i}") for i in range(12)])
                if size == 13:
                    self.assertTrue(result["dropped"])

    def test_unscored_and_failed_use_code_items(self):
        expected = self.api.code_needs(QUESTION, ["KEY"], METRICS)
        self.assertTrue(expected)
        for status, reason in (("unscored", "invalid JSON"), ("failed", "HTTP 503")):
            with self.subTest(status=status):
                result, _ = self.run_needs(Client(status=status, reason=reason))
                self.assertEqual(result["items"], expected)
                self.assertIn(reason, result["reason"])

    def test_wrong_shaped_json_uses_code_items(self):
        client = Client({"companies": ["KeyCorp"]})
        result = self.api.needs(client, MODEL, QUESTION, self.resolution, METRICS, [LABEL], FORMS,
                                rubric("needs"), self.table)
        self.check_call(client, "needs")
        self.check_result(result, "items dropped proposed unknown_metrics scope_hint", "unscored")
        self.assertEqual(result["items"], self.api.code_needs(QUESTION, ["KEY"], METRICS))
        self.assertTrue(result["reason"])


class CodeNeedsTests(StepCase):
    def test_passage_per_company_facts_per_metric_and_period(self):
        question = "KEY sales and capex in Q1 2024"
        rows = steps().code_needs(question, ["KEY", "RF"], METRICS)
        self.assertEqual(len(rows), 6)
        self.assertCountEqual([(r["company"], r["metric"]) for r in rows if r["kind"] == "fact"],
                              [(t, m) for t in ("KEY", "RF") for m in ("revenue", "capex")])
        passages = {r["company"]: r["topic"] for r in rows if r["kind"] == "passage"}
        self.assertEqual(set(passages), {"KEY", "RF"})
        self.assertEqual(passages["KEY"].casefold().split(), "sales and capex in q1 2024".split())
        self.assertEqual([r["period"] for r in rows], [read_period(question)] * len(rows))
        self.assertEqual(len({r["id"] for r in rows}), len(rows))

    def test_no_metric_or_period_and_empty_scope(self):
        rows = steps().code_needs("credit losses", ["RF"], METRICS)
        self.assertEqual([(r["kind"], r["company"], r["topic"], r["period"]) for r in rows],
                         [("passage", "RF", "credit losses", None)])
        self.assertEqual(steps().code_needs("sales in 2024", [], METRICS), [])


def graded(n, grade, text=None):
    return {**passage(n, text), "grade": grade}


def fact():
    return {"kind": "evidence", "handle": "F-0123456789abcdef", "ticker": "KEY", "metric": "cash",
            "value": "0", "unit": "USD", "span": "year", "period_end": "2024-12-31"}


def unavailable():
    return {"kind": "status", "ticker": "KEY", "metric": "cash", "span": "year",
            "period_end": "2024-12-31", "status": "no tag found"}


class EnoughTests(StepCase):
    def run_enough(self, client, needs, evidence, round_no=1, rounds_left=1):
        result = steps().enough(client, MODEL, QUESTION, needs, evidence, round_no, rounds_left, rubric("enough"))
        message = self.check_call(client, "enough")
        status = "scored" if client.result["status"] == "ok" else client.result["status"]
        self.check_result(result, "needs verdict model_verdict overridden dropped", status)
        return result, message

    def test_independent_sufficiency_call_uses_short_evidence(self):
        snippet = "R" * 299 + "!"
        noise = graded(9, "not relevant", "Annual meeting parking instructions.")
        evidence = {"n3": [unavailable()],
                    "n1": [graded(1, "part", snippet + "WITHHELD_END"), noise],
                    "n2": [{**fact(), "ticker": "RF", "value": "7123456"}]}
        needs = [need(company="KEY"), need("n2", "fact", "RF", None, "cash", period="2024"),
                 need("n3", "fact", "KEY", None, "cash", period="2024")]
        rows = [verdict_row("n1", "partly", action("give_up")), verdict_row("n2", "met"),
                verdict_row("n3", "not_met", action("give_up"))]
        result, message = self.run_enough(Client({"needs": rows, "verdict": "cannot_answer"}), needs, evidence, 2, 0)
        self.assertEqual(result["verdict"], "cannot_answer")
        self.assertCountEqual(result["needs"], rows)
        self.assertIn(QUESTION, message)
        self.assertIn("reserve changes", message)
        # A need may be introduced once in a needs list and again with its
        # evidence. Use the ID boundaries, independent of order or punctuation.
        sections = re.split(r"\b(n[123])\b", message)
        blocks = list(zip(sections[1::2], sections[2::2]))
        expected = {"n1": ("KEY", evidence["n1"][0]["handle"], snippet),
                    "n2": ("RF", fact()["handle"], "7123456"),
                    "n3": ("KEY", unavailable()["status"])}
        for id, (ticker, *tokens) in expected.items():
            with self.subTest(need=id):
                for token in tokens:
                    matches = [(owner, block) for owner, block in blocks if token in block]
                    self.assertEqual({owner for owner, _ in matches}, {id}, token)
                    self.assertTrue(any(ticker in block for _, block in matches), (ticker, token))
        for token in ("WITHHELD_END", snippet + "W", noise["text"], noise["handle"]):
            self.assertNotIn(token, message)

    def check_action(self, proposed, permitted, forms=FORMS, empty_search=False):
        # W5 searches the first phrase when a passage need has no topic.
        topic = None if empty_search else "old reserve query"
        query = "prior empty search" if empty_search else topic
        needs = [need(company="KEY", topic=topic), need("n2", company="KEY", topic="other query")]
        # Proposed MS3 input convention. Scope and executed queries come from
        # the run, including searches that returned zero items.
        evidence = {"n1": [] if empty_search else [graded(1, "related")], "n2": [graded(3, "answers")],
                    "scope": {"forms": forms},
                    "actions": [{"need": id, "tool": "search_text", "sequence": i,
                                 "arguments": {"tickers": ["KEY"], "query": phrase, "k": 20, "chars": 1200}}
                                for i, (id, phrase) in enumerate([("n1", query), ("n2", "other query")], 1)]}
        rows = [verdict_row("n1", "not_met", proposed), verdict_row("n2", "met")]
        result, _ = self.run_enough(Client({"needs": rows, "verdict": "gather_more"}), needs, evidence)
        self.assertEqual(result["verdict"], "gather_more")
        self.assertIn(verdict_row("n2", "met"), result["needs"])
        n1 = [row for row in result["needs"] if row["id"] == "n1"]
        self.assertEqual(len(n1), 1)
        self.assertEqual(n1[0]["state"], "not_met")
        suggestion = n1[0]["next"]
        if permitted:
            self.assertIsNotNone(suggestion)
            self.assertEqual(suggestion["action"], proposed["action"])
            if proposed["action"] == "other_period":
                parsed = read_period(proposed["value"])
                self.assertIn(suggestion["value"], (proposed["value"], parsed))
            else:
                self.assertEqual(suggestion, proposed)
        else:
            self.assertIsNone(suggestion)
            dropped = json.dumps(result["dropped"], ensure_ascii=False)
            for token in ("n1", proposed["action"], proposed["value"]):
                self.assertIn(token, dropped)

    def test_search_must_be_new_for_this_need_and_two_to_eighty_codepoints(self):
        for value, valid in (("a", False), ("αβ", True), ("🦦" * 80, True), ("🦦" * 81, False),
                             ("old reserve query", False), ("other query", True)):
            with self.subTest(value=value):
                self.check_action(action("search", value), valid)
        self.check_action(action("search", "prior empty search"), False, empty_search=True)

    def test_alternative_period_must_parse(self):
        for value in ("first quarter of fiscal 2025", "early 2040", "first quarter"):
            with self.subTest(value=value):
                self.check_action(action("other_period", value), read_period(value) is not None)

    def test_alternative_form_is_in_scope_and_new_for_need(self):
        for forms, value, valid in ((FORMS, "10-K", True), (["10-Q"], "10-K", False),
                                    (FORMS, "10-Q", False), (FORMS, "8-K", False)):
            with self.subTest(forms=forms, value=value):
                self.check_action(action("other_form", value), valid, forms=forms)

    def test_give_up_preserved_and_unknown_id_dropped(self):
        rows = [verdict_row("n1", "not_met", action("give_up")),
                verdict_row("n404", "not_met", action("search", "another phrase"))]
        result, _ = self.run_enough(Client({"needs": rows, "verdict": "cannot_answer"}),
                                    [need()], {"n1": []})
        self.assertEqual(result["needs"], rows[:1])
        self.assertTrue(result["dropped"])
        self.assertEqual(result["verdict"], "cannot_answer")

    def test_scored_enough_and_null_next_for_met_need(self):
        row = verdict_row("n1", "met")
        messages = []
        for round_no, rounds_left in ((2, 0), (1, 0), (1, 1)):
            client = Client({"needs": [row], "verdict": "enough"})
            result, message = self.run_enough(client, [need()], {"n1": [graded(1, "answers")]},
                                              round_no, rounds_left)
            self.assertEqual((result["needs"], result["verdict"]), ([row], "enough"))
            messages.append(message)
        # Each number contributes to the user input. Its label and layout are unspecified.
        self.assertNotEqual(messages[0], messages[1])
        self.assertNotEqual(messages[1], messages[2])

    def test_unscored_and_failed_reported(self):
        for status, reason in (("unscored", "stop_reason: max_tokens"), ("failed", "HTTP 503")):
            with self.subTest(status=status):
                result, _ = self.run_enough(Client(status=status, reason=reason), [need()], {"n1": []})
                self.assertIn(reason, result["reason"])
                self.check_no_verdict(result)

    def test_met_need_cannot_schedule_a_valid_search(self):
        row = verdict_row("n1", "met", action("search", "another reserve query"))
        result, _ = self.run_enough(Client({"needs": [row], "verdict": "enough"}),
                                    [need()], {"n1": [graded(1, "answers")]})
        self.assertEqual(result["needs"], [verdict_row("n1", "met")])
        self.assertEqual(result["verdict"], "enough")

    def check_no_verdict(self, result):
        self.assertNotIn(result["verdict"], ("enough", "gather_more", "cannot_answer"))
        self.assertEqual(result["needs"], [])

    def test_wrong_shaped_json_does_not_become_a_verdict(self):
        # Both fields look usable in isolation. The extra key invalidates the
        # closed reply as a whole, including the tempting verdict and row.
        for value in ({"verdict": "enough"},
                      {"verdict": "enough", "needs": [verdict_row("n1", "met")], "extra": True}):
            with self.subTest(value=value):
                client = Client(value)
                result = steps().enough(client, MODEL, QUESTION, [need()], {"n1": []}, 1, 1, rubric("enough"))
                self.check_call(client, "enough")
                self.check_result(result, "needs verdict model_verdict overridden dropped", "unscored")
                self.assertTrue(result["reason"])
                self.check_no_verdict(result)


class CodeEnoughTests(StepCase):
    def check_code(self, needs, evidence, states, verdict):
        result = steps().code_enough(needs, evidence)
        self.assertEqual(result["status"], "code")
        self.assertEqual(result["verdict"], verdict)
        self.assertCountEqual([(row["id"], row["state"]) for row in result["needs"]], list(states.items()))

    def test_passage_grades_and_mixed_all_met_or_partly(self):
        needs = [need(f"n{i}", company="KEY") for i in range(1, 5)]
        evidence = {"n1": [graded(1, "answers")], "n2": [graded(2, "part")],
                    "n3": [graded(3, "related")], "n4": [graded(4, "related"), graded(5, "part")]}
        self.check_code(needs, evidence, {"n1": "met", "n2": "met", "n3": "partly", "n4": "met"}, "enough")

    def test_empty_irrelevant_and_unscored_passages(self):
        """DELIBERATE PIN on builds with MS4. Only the unscored case changed."""
        for items, state, verdict in (([], "not_met", "gather_more"),
                                      ([graded(1, "not relevant")], "not_met", "gather_more"),
                                      ([graded(1, "unscored")], "not_judged", "enough")):
            with self.subTest(items=items):
                self.check_code([need(), need("n2")], {"n1": items, "n2": [graded(2, "answers")]},
                                {"n1": state, "n2": "met"}, verdict)

    def test_fact_requires_served_value_including_zero(self):
        row = need(kind="fact", company="KEY", topic=None, metric="cash")
        for items, state, verdict in (([], "not_met", "gather_more"), ([unavailable()], "not_met", "gather_more"),
                                      ([fact()], "met", "enough"), ([unavailable(), fact()], "met", "enough")):
            with self.subTest(items=items):
                self.check_code([row], {"n1": items}, {"n1": state}, verdict)
