"""S8 record contracts RD12, RD14, RD16, RD13 and RD15."""
import copy
import hashlib
import inspect
import json
import sys
import unittest
from collections import UserDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import receipt, record, search  # noqa: E402
from filingqa.check import check  # noqa: E402
from tests.filingqa.record import test_record_s4 as s4  # noqa: E402

EMPTY_REPLY = {"sections": [], "not_found": []}
METRIC_NAMES = list(json.loads((ROOT / "filingqa/resources/metrics.json").read_text(encoding="utf-8")))
AVAILABLE = ", ".join(METRIC_NAMES)
NO_EVIDENCE = "No evidence was found for this."


def resolution():
    return {"v": 1, "companies": [{"ticker": "NVDA", "name": "NVIDIA Corporation",
                                   "how": "alias", "text": "Nvidia"}], "sectors": [],
            "not_in_corpus": [{"ticker": "ALL", "name": "The Allstate Corporation", "text": "Allstate"}],
            "table_sha256": "b1" * 32}


def workflow(*, unknown=(), unmet=(), actions=(), items=()):
    return {
        "v": 1, "settings": {"needs_model": "claude-opus-5-5", "judge_model": "claude-opus-5-5",
                             "enough_model": "claude-opus-5-5", "candidates": 20,
                             "rubrics": {"needs": "needs-1", "judge": "judge-1", "enough": "enough-1"},
                             "bounds": {"rounds": 2, "companies": 8, "per_company": 6,
                                        "cost_usd": "0.75", "seconds": 60}},
        "needs": {"status": "scored", "items": list(items), "proposed": {}, "dropped": [],
                  "unknown_metrics": list(unknown), "usage": {}},
        "scope": {"tickers": ["NVDA", "AMD"], "how": "given", "candidates": []},
        "rounds": [{"n": 1, "actions": list(actions), "judged": [],
                    "enough": {"status": "code", "needs": [], "verdict": "cannot_answer",
                               "dropped": [], "usage": {}}}],
        "stopped": "cannot_answer", "selected": [], "unmet": list(unmet),
        "cost_usd": "0.0214", "seconds": 3.25,
    }


def build(response, *, entries=(), reply=EMPTY_REPLY, failed=False, db=None, **keywords):
    evidence = receipt.served_evidence(response, entries)
    return record.build_record(
        "What did the companies report?", s4.QUESTION_ID, s4.Scope(("NVDA", "AMD"), ("10-K",)),
        s4.provider_request(), response, "failed" if failed else "ok",
        "schema_mismatch" if failed else None, entries, evidence, None if failed else check(reply, evidence),
        db, s4.NOW, **keywords,
    )


def with_trace(trace, entries=(), *, returned=(), reply=EMPTY_REPLY, **keywords):
    response = s4.provider_response(reply, returned)
    response["workflow"] = trace
    return build(response, entries=entries, reply=reply, **keywords)


def row(ticker, metric, span, period_end, status, sequence):
    return {"ticker": ticker, "metric": metric, "span": span, "period_end": period_end,
            "status": status, "sequence": sequence}


def passage_need(need_id, company, topic):
    return {"id": need_id, "kind": "passage", "company": company, "topic": topic, "metric": None, "period": None}


def gap(need):
    return {"need": need["id"], "ticker": need["company"], "topic": need["topic"], "metric": need["metric"]}


def error_entry(sequence, tool, arguments, code, message, **details):
    # The live data_center_revenue call was an unmatched error at sequence 8.
    entry = s4.ledger_entry([], sequence=sequence, tool=tool, arguments=arguments, disposition="error")
    payload = s4.canonical({"v": 1, "call_id": entry["call_id"],
                            "error": {"code": code, "message": message, **details}})
    entry.update(payload=payload.decode(), payload_sha256=hashlib.sha256(payload).hexdigest())
    return entry


def fact_call(sequence, ticker, metric, span, period_end, *statuses):
    arguments = {"tickers": [ticker], "metric": metric, "span": span}
    if period_end is not None:
        arguments["period_end"] = period_end
    items = [{"kind": "status", "ticker": ticker, "metric": metric, "span": span,
              "period_end": period_end, "status": status} for status in statuses]
    return s4.ledger_entry(items, sequence=sequence, arguments=arguments)


class RecordKeysTests(unittest.TestCase):
    def test_resolution_keyword_defaults_to_none(self):
        param = inspect.signature(record.build_record).parameters["resolution"]
        self.assertIn(param.kind, (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY))
        self.assertIsNone(param.default)

    def test_31_keys_and_previous_values(self):
        response = s4.provider_response(EMPTY_REPLY, [])
        response["usage"] = {"input_tokens": 41, "output_tokens": 7}
        built = build(response)
        self.assertEqual(len(built), 31)
        keys = list(built)
        self.assertEqual(keys[keys.index("scope") + 1:keys.index("scope") + 5],
                         ["scope_requested", "scope_note", "resolution", "workflow"])
        self.assertEqual(built, {
            "record_version": 1, "question_id": s4.QUESTION_ID, "submission_id": "submission-s4",
            "question": "What did the companies report?", "created": "2026-11-30T19:00:00Z",
            "status": "ok", "failure": None, "outcome": "not_found",
            "scope": {"tickers": ["NVDA", "AMD"], "forms": ["10-K"]}, "scope_requested": None,
            "scope_note": None, "resolution": None, "workflow": None,
            "instructions_version": "s4-1", "model": "stand-in",
            "settings": {"max_tool_calls": 8, "max_result_chars": 24000}, "key_sha256": "0" * 64,
            "store_sha256": None, "provider_calls": 1, "seconds": 0.0, "tokens": response["usage"],
            "cost": {
                "answer": {"provider": "openai", "model": "stand-in", "calls": 1, "cost_usd": None},
                "helpers": {"provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {}},
                "embeddings": {"provider": "voyage", "model": "voyage-4-large", "calls": 0, "tokens": 0, "cost_usd": "0"},
                "total_usd": None, "mismatch": None,
                "total_excludes": [],
            },
            "scope_requested": None, "scope_note": None, "key_figures": None, "not_searched": [],
            "ledger": [], "reply": EMPTY_REPLY, "sections": [], "rejected": [], "not_found": [],
            "unavailable": [], "provenance": {"v": 1, "setup": {"fingerprint": None, "parts": {},
                "errors": {"setup": "not given to build_record"}}, "sources": []}, "key_figures": None,
        })

    def test_resolution_and_workflow_are_preserved(self):
        topic = "license requirements"
        need = passage_need("n1", "AMD", topic)
        trace = workflow(items=[need])
        trace["rounds"] = []
        selected = "S-0000002488-26-000001/4@0-32"
        for n, query, grade, handle in ((1, topic, "related", "S-0000002488-26-000001/2@0-21"),
                                       (2, "export restrictions", "answers", selected)):
            trace["rounds"].append({
                "n": n, "actions": [{"need": "n1", "tool": "search_text", "sequence": n,
                                      "arguments": {"tickers": ["AMD"], "query": query, "k": 20, "chars": 1200}}],
                "judged": [{"ticker": "AMD", "sequence": n, "batch": 1, "model": "claude-opus-5-5",
                            "rubric": "judge-1", "status": "scored", "none_answer": False,
                            "grades": [{"handle": handle, "grade": grade}], "usage": {"input_tokens": 40}}],
                "enough": {"status": "scored", "needs": [{"id": "n1", "state": "partly" if n == 1 else "met",
                          "next": {"action": "search", "value": "export restrictions"} if n == 1 else None}],
                           "verdict": "gather_more" if n == 1 else "enough", "dropped": [], "usage": {}},
            })
        trace.update(stopped="enough", selected=[{"ticker": "AMD", "sequence": 3, "handles": [selected]}])
        for resolved, trace in ((resolution(), trace), ({"v": 1, "error":
                "the question could not be resolved"}, {})):
            with self.subTest(resolved=resolved):
                expected = copy.deepcopy((resolved, trace))
                built = with_trace(trace, resolution=resolved)
                self.assertEqual((built["resolution"], built["workflow"]), expected)

    def test_only_an_object_on_a_dict_response_supplies_workflow(self):
        for response in (None, [], UserDict({"workflow": {"v": 1}}), {}, {"workflow": []}, {"workflow": "{}"},
                         {"workflow": None}, {"workflow": 1}, {"workflow": True},
                         s4.provider_response({"workflow": {"v": 1}}, [])):
            with self.subTest(response=response):
                self.assertIsNone(build(response, failed=not isinstance(response, dict))["workflow"])


class QuotationTests(s4.ComputedCase):
    def test_cited_quote_carries_company_in_the_checked_section(self):
        filing = s4.nvidia(["A turbine exhibit is attached."], accession="0000002488-26-000001")
        filing.update(ticker="AMD", registrant="Advanced Micro Devices, Inc.")
        db = self.load(passages=True, later_filing=filing)
        passage, = search.search_text(db, "turbine", ["AMD"], ["10-K"], k=1)
        entry = s4.ledger_entry([passage], tool="search_text", arguments={"tickers": ["AMD"], "query": "turbine"})
        reply = s4.reply_of(s4.claim({"ref": passage["handle"]}))
        built = build(s4.provider_response(reply, [entry]), entries=[entry], reply=reply, db=db)
        self.assertEqual(built["scope"]["tickers"], ["NVDA", "AMD"])
        part, = built["sections"][0]["blocks"][0]["parts"]
        self.assertEqual(part["rendered"]["company"], "AMD")
        self.assertEqual(built["reply"], reply)

    def test_only_selection_matches_when_gather_served_two_passages(self):
        """DELIBERATE PIN. W9 keeps the gather receipt unmatched and records both sets of handles."""
        later = s4.nvidia(["This exhibit lists export licenses."], accession=s4.ACC2)
        db = self.load(passages=True, later_filing=later)
        first, second = search.search_text(db, "exhibit", ["NVDA"], ["10-K"], k=2)
        gather = s4.ledger_entry([first, second], tool="search_text", sequence=1,
                                 arguments={"tickers": ["NVDA"], "query": "exhibit"})
        handles = [second["handle"]]
        selection = s4.ledger_entry([second], tool="select_evidence", sequence=2, arguments={"handles": handles})
        trace = workflow()
        trace["selected"] = [{"ticker": "NVDA", "sequence": 2, "handles": handles}]
        built = with_trace(trace, [gather, selection], returned=[selection], db=db)
        self.assertEqual([(e["tool"], e["handles"], e["matched"]) for e in built["ledger"]], [
            ("search_text", [first["handle"], second["handle"]], False),
            ("select_evidence", handles, True),
        ])

    def test_filing_supplies_company_and_the_quote_keeps_all_other_fields(self):
        accession = "0000002488-26-000001"
        later = s4.nvidia(["A turbine exhibit is attached."], accession=accession)
        later.update(ticker="AMD", registrant="Advanced Micro Devices, Inc.")
        db = self.load(passages=True, later_filing=later)
        for ticker, quote, source, context, block, url in (
            ("AMD", "turbine", accession, "A turbine exhibit is attached.", 0, later["sec_url"]),
            ("NVDA", "exhibit", s4.ACC1, s4.QUOTE, 4, s4.SEC_URL),
        ):
            with self.subTest(ticker=ticker):
                item, = search.search_text(db, quote, [ticker], ["10-K"], k=1)
                start = context.index(quote)
                end = start + len(quote)
                statements = []
                db.set_trace_callback(statements.append)
                rendered = record.render_text(db, {**item, "ticker": "RF"}, start=start, end=end)
                db.set_trace_callback(None)
                self.assertEqual(rendered, {"kind": "text", "company": ticker, "quote": quote,
                                           "context": context, "accession": source, "filed": s4.FILED,
                                           "sec_url": url, "block": block, "start": start, "end": end,
                                           "link": url})  # RD22: the first word is dropped (it may be cut mid-word), so a one-word quote gets no fragment
                self.assertEqual(len(statements), 1, "RD16 reads the ticker in the quotation query")


class UnavailableTests(unittest.TestCase):
    def test_resolution_lists_each_missing_company_without_a_workflow(self):
        resolved = resolution()
        resolved["not_in_corpus"].append({"ticker": "AON", "name": "Aon plc", "text": "Aon"})
        built = build(s4.provider_response(EMPTY_REPLY, []), resolution=resolved)
        self.assertEqual(built["unavailable"], [
            row("ALL", None, None, None, "company not in the corpus: The Allstate Corporation", None),
            row("AON", None, None, None, "company not in the corpus: Aon plc", None),
        ])

    def five_sources(self):
        day = "2025-12-31"
        older = fact_call(5, "AMD", "net_income", "year", day, "wrong unit")
        served = fact_call(3, "NVDA", "revenue", "quarter", day, 'label mismatch: "Segment sales"')
        duplicate = fact_call(1, "NVDA", "revenue", "quarter", day, 'label mismatch: "Segment sales"')
        empty = fact_call(4, "AMD", "cash", "year", None)
        errors = [error_entry(seq, "get_facts", {"tickers": ["NVDA"], "metric": "data_center_revenue",
                                                 "span": "year"}, "unknown_metric", "Unknown metric data_center_revenue",
                              available=METRIC_NAMES) for seq in (8, 2)]
        actions = [{"need": need, "tool": "get_facts", "arguments": entry["arguments"],
                    "sequence": entry["sequence"]} for need, entry in (("n1", served), ("n2", empty))]
        unmet = [{"need": "n1", "ticker": "NVDA", "topic": None, "metric": "revenue"},
                 {"need": "n2", "ticker": "AMD", "topic": None, "metric": "cash"}]
        items = [{"id": need["need"], "kind": "fact", "company": need["ticker"], "metric": need["metric"],
                  "topic": None, "period": period} for need, period in zip(unmet, ("2025-Q4", None))]
        trace = workflow(unknown=["china_revenue"], unmet=unmet, actions=actions, items=items)
        return trace, [*errors, empty, served, duplicate, older], [older, duplicate, empty]

    def test_five_sources_in_d1_order_with_first_row_kept(self):
        trace, entries, returned = self.five_sources()
        built = with_trace(trace, entries, returned=returned, resolution=resolution())
        self.assertEqual(built["unavailable"], [
            row("ALL", None, None, None, "company not in the corpus: The Allstate Corporation", None),
            row("NVDA", "data_center_revenue", "year", None,
                "unknown metric: data_center_revenue; available: " + AVAILABLE, 2),
            row("", "china_revenue", None, None, "unknown metric: china_revenue; available: " + AVAILABLE, None),
            row("NVDA", "revenue", "quarter", "2025-12-31", 'label mismatch: "Segment sales"', 3),
            row("AMD", "cash", "year", None, "not found in the filings searched", 4),
            row("AMD", "net_income", "year", "2025-12-31", "wrong unit", 5),
        ])
        self.assertEqual(built["not_found"], [])

    def test_failed_record_suppresses_all_five_sources(self):
        trace, entries, returned = self.five_sources()
        passage = passage_need("n3", "AMD", "export licenses")
        trace["needs"]["items"].append(passage)
        trace["unmet"].append(gap(passage))
        trace["stopped"] = "bounds"
        resolved = resolution()
        expected = copy.deepcopy((resolved, trace))
        built = with_trace(trace, entries, returned=returned, resolution=resolved, failed=True)
        self.assertEqual(built["unavailable"], [])
        self.assertEqual(built["not_found"], [])
        self.assertEqual((built["resolution"], built["workflow"]), expected)

    def test_unknown_metric_uses_stored_tickers_date_and_payload_list(self):
        args = {"tickers": ["NVDA", "AMD"], "metric": "desk_sales", "span": "quarter", "period_end": "2025-09-30"}
        error = error_entry(8, "get_facts", args, "unknown_metric", "Unknown metric desk_sales",
                            available=["revenue", "cash"])
        # Neither echoing the server's payload nor omitting the call may change the rows.
        for returned in ([], [error]):
            with self.subTest(echo=bool(returned)):
                built = build(s4.provider_response(EMPTY_REPLY, returned), entries=[error])
                self.assertEqual(built["unavailable"], [
                    row(ticker, "desk_sales", "quarter", "2025-09-30",
                        "unknown metric: desk_sales; available: revenue, cash", 8)
                    for ticker in ["NVDA", "AMD"]])
                self.assertFalse(built["ledger"][0]["matched"])

    def test_company_errors_on_either_tool_keep_asked_text_and_message(self):
        for tool in ("get_facts", "search_text"):
            for code, asked, message in (
                ("not_in_corpus", "Allstate", "The Allstate Corporation (ALL) is not in the corpus."),
                ("unknown_company", "Unlisted Co", 'No company in the corpus matches "Unlisted Co". Nearest: none.'),
            ):
                with self.subTest(tool=tool, code=code):
                    args = {"tickers": [asked]}
                    if tool == "get_facts":
                        args.update(metric="ebitda", span="year", period_end="2025-12-31")
                    else:
                        args.update(query="losses")
                    entry = error_entry(7, tool, args, code, message)
                    built = build(s4.provider_response(EMPTY_REPLY, []), entries=[entry])
                    self.assertEqual(built["unavailable"],
                                     [row(asked, args.get("metric"), args.get("span"), None, message, 7)])

    def test_workflow_unknown_metric_names_use_the_catalog_in_file_order(self):
        name = "overseas_chip_sales"
        # W4 directly names one unscoped metric. Two company-specific needs for
        # that same metric were rejected during validation (D1 source 3).
        unknown = [name, name, {"company": "AMD", "metric": name}, {"company": "NVDA", "metric": name}]
        built = with_trace(workflow(unknown=unknown))
        self.assertCountEqual(built["unavailable"], [
            row(ticker, name, None, None, f"unknown metric: {name}; available: " + AVAILABLE, None)
            for ticker in ("", "AMD", "NVDA")])

    def test_unmet_fact_without_a_call_has_no_sequence(self):
        need = {"id": "n1", "kind": "fact", "company": "AMD", "topic": None, "metric": "cash", "period": None}
        for period, span, end in ((None, "year", None), ("2025-Q4", "quarter", "2025-12-31")):
            with self.subTest(period=period):
                trace = workflow(items=[dict(need, period=period)], unmet=[gap(need)])
                trace["stopped"] = "bounds"
                self.assertEqual(with_trace(trace)["unavailable"], [
                    row("AMD", "cash", span, end, "not found in the filings searched", None)])

    def test_unmet_fact_uses_its_own_served_status_even_without_a_receipt_match(self):
        day = "2025-12-31"
        # The unrelated calls bracket the need's calls in the ledger. Both
        # companies share one validated "each" need for the same quarter.
        calls = [fact_call(i, ticker, "revenue", "quarter", end, status) for i, ticker, end, status in (
            (1, "NVDA", "2025-09-30", "conflict"), (2, "AMD", day, "no tag found"),
            (3, "NVDA", day, "wrong unit"), (4, "NVDA", "2025-06-30", "wrong sign"))]
        need = {"id": "n1", "kind": "fact", "company": "each", "topic": None, "metric": "revenue", "period": "2025-Q4"}
        actions = [{"tool": "get_facts", "need": need_id, "arguments": c["arguments"], "sequence": c["sequence"]}
                   for need_id, c in zip(("n2", "n1", "n1", "n3"), calls)]
        items = [need, dict(need, id="n2", company="NVDA", period="2025-Q3"),
                 dict(need, id="n3", company="NVDA", period="2025-Q2")]
        trace = workflow(items=items, actions=actions, unmet=[dict(gap(need), ticker=t) for t in ("NVDA", "AMD")])
        self.assertEqual(with_trace(trace, calls)["unavailable"], [
            row("NVDA", "revenue", "quarter", day, "wrong unit", 3),
            row("AMD", "revenue", "quarter", day, "no tag found", 2),
        ])

    def test_h14_five_fields_first_sequence_and_receipt_filters(self):
        """DELIBERATE PIN. D1 retains dated, matched, served get_facts status items."""
        base = row("NVDA", "revenue", "year", "2025-12-31", "no tag found", 2)
        expected = [base, *(dict(base, **diff) for diff in (
            {"ticker": "AMD"}, {"metric": "cash"}, {"span": "quarter"},
            {"period_end": "2024-12-31"}, {"status": "wrong unit"}))]
        items = [{k: v for k, v in r.items() if k != "sequence"} | {"kind": "status"} for r in expected]
        early = s4.ledger_entry([*items, items[0], dict(items[0], period_end=None)], sequence=2)
        repeat = s4.ledger_entry([items[0]], sequence=9)
        unmatched = s4.ledger_entry([dict(items[0], status="conflict")], sequence=1)
        other_tool = s4.ledger_entry([dict(items[0], status="wrong sign")], sequence=3, tool="search_text")
        response = s4.provider_response(EMPTY_REPLY, [other_tool, repeat, early])
        built = build(response, entries=[repeat, other_tool, early, unmatched])
        self.assertEqual(built["unavailable"], expected)

    def test_other_errors_and_provider_only_errors_do_not_make_rows(self):
        """DELIBERATE PIN. D1 draws error rows only from the named server ledger errors."""
        args = {"tickers": ["NVDA"], "metric": "desk_sales", "span": "year"}
        other = error_entry(1, "get_facts", args, "bad_arguments", "Bad arguments")
        forged = error_entry(2, "get_facts", args, "unknown_metric", "Unknown metric desk_sales",
                             available=["cash"])
        self.assertEqual(build(s4.provider_response(EMPTY_REPLY, [other, forged]),
                               entries=[other])["unavailable"], [])


class NotFoundTests(s4.ComputedCase):
    def test_model_can_leave_not_found_empty(self):
        need = {"id": "n1", "kind": "passage", "company": "AMD", "topic": "export licenses",
                "metric": None, "period": None}
        unmet = {"need": "n1", "ticker": "AMD", "topic": "export licenses", "metric": None}
        built = with_trace(workflow(items=[need], unmet=[unmet]))
        self.assertEqual(built["not_found"], [
            {"reason": "no evidence served", "subject": "AMD", "wording": NO_EVIDENCE, "need": "export licenses"}])
        self.assertEqual(built["reply"], EMPTY_REPLY)

    def test_only_model_reason_and_subject_suppress_a_passage_need(self):
        model = [{"reason": "no evidence served", "subject": "NVDA"},
                 {"reason": "period not covered", "subject": "AMD"}]
        reply = {"sections": [], "not_found": model}
        unmet = [{"need": "n1", "ticker": "NVDA", "topic": "licensing", "metric": None},
                 {"need": "n2", "ticker": "AMD", "topic": "office loans", "metric": None},
                 {"need": "n3", "ticker": "AMD", "topic": "loan reserves", "metric": None}]
        items = [{"id": u["need"], "company": u["ticker"], "kind": "passage", "metric": None,
                  "period": None, "topic": u["topic"]} for u in unmet]
        built = with_trace(workflow(unmet=unmet, items=items), reply=reply)
        self.assertEqual(built["not_found"][:2], [
            {"reason": "no evidence served", "subject": "NVDA", "wording": NO_EVIDENCE},
            {"reason": "period not covered", "subject": "AMD", "wording": "The filings in scope do not cover that period."}])
        self.assertEqual(built["not_found"][2:], [
            {"reason": "no evidence served", "subject": "AMD", "wording": NO_EVIDENCE, "need": topic}
            for topic in ("office loans", "loan reserves")])
        self.assertEqual(built["unavailable"], [])
        self.assertEqual(built["reply"], reply)

    def test_only_unmet_passage_and_fact_needs_make_gap_rows(self):
        passage = passage_need("n1", "AMD", "export licenses")
        fact = {"id": "n2", "kind": "fact", "company": "AMD", "topic": None, "metric": "cash", "period": None}
        met = [dict(passage, id="n3", company="NVDA"), dict(fact, id="n4", company="NVDA")]
        trace = workflow(items=[*met, fact, passage], unmet=[gap(fact), gap(passage)])
        trace["rounds"][0]["enough"]["needs"] = [
            {"id": n["id"], "state": "met", "next": None} for n in met
        ] + [{"id": n["id"], "state": "not_met", "next": {"action": "give_up", "value": None}}
             for n in (fact, passage)]
        built = with_trace(trace)
        self.assertEqual(built["not_found"], [
            {"reason": "no evidence served", "subject": "AMD", "wording": NO_EVIDENCE, "need": "export licenses"}])
        self.assertEqual(built["unavailable"], [row("AMD", "cash", "year", None, "not found in the filings searched", None)])

    def test_kept_claim_with_only_a_code_made_not_found_item_is_partial(self):
        db = self.load(passages=True)
        passage, = search.search_text(db, "exhibit", ["NVDA"], ["10-K"], k=1)
        entry = s4.ledger_entry([passage], tool="select_evidence", arguments={"handles": [passage["handle"]]})
        need = passage_need("n2", "AMD", "export licenses")
        trace = workflow(items=[passage_need("n1", "NVDA", "exhibit"), need], unmet=[gap(need)])
        trace["selected"] = [{"ticker": "NVDA", "sequence": entry["sequence"], "handles": entry["handles"]}]
        reply = s4.reply_of(s4.claim({"ref": passage["handle"]}))
        built = with_trace(trace, [entry], returned=[entry], reply=reply, db=db)
        self.assertEqual(built["sections"][0]["blocks"][0]["parts"][0]["ref"], passage["handle"])
        self.assertEqual(built["reply"]["not_found"], [])
        self.assertEqual(built["not_found"], [
            {"reason": "no evidence served", "subject": "AMD", "wording": NO_EVIDENCE, "need": "export licenses"}])
        self.assertEqual(built["outcome"], "partial")


if __name__ == "__main__":
    unittest.main()
