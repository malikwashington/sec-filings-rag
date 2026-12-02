"""RD11. Record provenance, with the fetch-time wording settled by S6 part H."""
import copy
import hashlib
import inspect
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tests.filingqa.record import test_record_s4 as s4  # noqa: E402
from filingqa import facts, receipt, record, search  # noqa: E402
from filingqa.check import check  # noqa: E402

ROOT_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status",
    "failure", "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256",
    "store_sha256", "provider_calls", "seconds", "tokens", "ledger", "reply", "sections",
    "rejected", "not_found", "unavailable", "provenance", "cost",
    "scope_requested", "scope_note", "key_figures", "not_searched",
}
STORE_FIELDS = ("sec_url", "document_sha256", "extraction_sha256")
LEDGER_FIELDS = ("call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256",
                 "handles", "admitted", "recorded")
PASSAGE = "The outlook includes a turbine exhibit."
PASSAGE_URL = f"https://www.sec.gov/Archives/edgar/data/1045810/{s4.ACC2.replace('-', '')}/filing.htm"
FETCH_REASON = "fetch time was not recorded when this corpus was fetched"
DEFAULT_SETUP = {"fingerprint": None, "parts": {}, "errors": {"setup": "not given to build_record"}}


def supplied_setup(*, complete=False):
    parts = {
        "ask_mode": "loop", "instructions_version": "s4-1", "instructions_sha256": "1" * 64,
        "reply_schema_sha256": "2" * 64, "model": "stand-in", "provider_extra": None,
        "max_tool_calls": 8, "max_result_chars": 24000, "scope_in_input": False, "retrieve": None,
        "store_sha256": "3" * 64, "code_sha256": "4" * 64, "server_code_sha256": "5" * 64,
        "metrics_sha256": None, "search": {"mode": "all", "collapse": "none", "keep": "latest",
                                         "drop_names": False, "read_period": False, "depth": 100,
                                         "period_window": 50, "near_share": 0.6, "rrf_k": 10},
        "embedder": None, "index_sha256": None,
    }
    if complete:
        parts["metrics_sha256"] = "6" * 64
        fingerprint = hashlib.sha256(s4.canonical({"v": 1, "parts": parts})).hexdigest()
        return {"fingerprint": fingerprint, "parts": parts, "errors": {}}
    return {"fingerprint": None, "parts": parts, "errors": {"metrics_sha256": "metrics unavailable"}}


def failed_record(**keywords):
    return record.build_record("Revenue?", s4.QUESTION_ID, s4.SCOPE, s4.provider_request(),
                               None, "failed", "store_mismatch", [], {}, None, None, s4.NOW, **keywords)


class RecordContractTests(unittest.TestCase):
    def test_keyword_only_defaults(self):
        parameters = inspect.signature(record.build_record).parameters
        for name in ("setup", "fetch_times"):
            with self.subTest(parameter=name):
                self.assertIn(name, parameters)
                self.assertEqual(parameters[name].kind, inspect.Parameter.KEYWORD_ONLY)
                self.assertIsNone(parameters[name].default)

    def test_failed_record_and_default_setup(self):
        for keywords in ({}, {"setup": None, "fetch_times": None}):
            with self.subTest(keywords=keywords):
                built = failed_record(**keywords)
                self.assertEqual(set(built), ROOT_KEYS)
                self.assertEqual(built["provenance"], {"v": 1, "setup": DEFAULT_SETUP, "sources": []})
                self.assertIs(type(built["provenance"]["v"]), int)

    def test_supplied_setup_is_preserved(self):
        for given in (supplied_setup(complete=True), supplied_setup()):
            with self.subTest(fingerprint=given["fingerprint"]):
                expected = copy.deepcopy(given)
                built = failed_record(setup=given)
                self.assertEqual(built["provenance"], {"v": 1, "setup": expected, "sources": []})
                self.assertEqual(given, expected)


class CitedSourceTests(s4.ComputedCase):
    def setUp(self):
        super().setUp()
        later = s4.nvidia([s4.INCOME_TITLE, s4.table(["Operating income", s4.fig("21", s4.OI, "prior")]),
                           PASSAGE], accession=s4.ACC2)
        self.db = self.load(passages=True, later_filing=later)
        rows = self.db.execute("SELECT accession, sec_url, page_sha256, extraction_sha256 FROM filing")
        self.filings = {acc: dict(zip(STORE_FIELDS, values)) for acc, *values in rows}
        digests = [row[key] for row in self.filings.values() for key in ("document_sha256", "extraction_sha256")]
        self.assertEqual(len(set(digests)), 4, "the fixture must distinguish both hashes of both filings")
        for digest in digests:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.fact, = facts.get_facts(self.db, ["NVDA"], "revenue", "year", s4.CURRENT[1], ["10-K"])
        self.calc = self.ebitda(self.db)
        self.passage, = search.search_text(self.db, "turbine", ["NVDA"], ["10-K"], k=1)
        self.entries = [
            s4.ledger_entry([self.fact], sequence=1),
            s4.ledger_entry([self.calc], sequence=2),
            s4.ledger_entry([self.passage], sequence=3, tool="search_text",
                            arguments={"query": "turbine", "tickers": ["NVDA"], "k": 1}),
        ]

    def build_reply(self, reply, **keywords):
        response = s4.provider_response(reply, self.entries)
        evidence = receipt.served_evidence(response, self.entries)
        checked = check(reply, evidence)
        return record.build_record("What do the filings show?", s4.QUESTION_ID, s4.SCOPE,
                                   s4.provider_request(), response, "ok", None, self.entries,
                                   evidence, checked, self.db, s4.NOW, **keywords)

    def cited_record(self, *groups, **keywords):
        sections = []
        for group in groups:
            blocks = [s4.claim({"text": "See "}, {"ref": item["handle"]}) for item in group]
            sections.append({"kind": "figures", "blocks": blocks})
        built = self.build_reply({"sections": sections, "not_found": []}, **keywords)
        self.assertEqual(built["rejected"], [])
        return built

    def expected_source(self, accession):
        row = self.filings[accession]
        return {"accession": accession, "sec_url": row["sec_url"], "document_sha256": row["document_sha256"],
                "document_canonical_sha256": None, "extraction_sha256": row["extraction_sha256"],
                "fetched_at": None, "fetched_at_basis": None,
                "errors": {"fetched_at": FETCH_REASON, "document_canonical_sha256": "no source digests given"}}

    def assert_sources(self, built, accessions):
        self.assertEqual(built["provenance"]["sources"], [self.expected_source(acc) for acc in accessions])

    def test_only_cited_filings(self):
        for item, accession in ((self.fact, s4.ACC1), (self.passage, s4.ACC2), (self.calc, s4.ACC1)):
            with self.subTest(handle=item["handle"]):
                self.assert_sources(self.cited_record([item], fetch_times=None), [accession])

    def test_distinct_sorted_sources_across_sections(self):
        built = self.cited_record([self.passage], [self.calc, self.fact, self.passage])
        self.assert_sources(built, [s4.ACC1, s4.ACC2])

    def test_later_blocks_and_references(self):
        fact = {"ref": self.fact["handle"]}
        passage = {"ref": self.passage["handle"]}
        for claims in ([s4.claim(fact), s4.claim(passage)], [s4.claim(fact, passage)]):
            with self.subTest(claims=claims):
                built = self.build_reply(s4.reply_of(*claims))
                self.assert_sources(built, [s4.ACC1, s4.ACC2])

    def test_rejected_claim_is_not_a_source(self):
        kept = s4.claim({"ref": self.fact["handle"]})
        rejected = s4.claim({"text": "See 42 "}, {"ref": self.passage["handle"]})
        built = self.build_reply(s4.reply_of(kept, rejected))
        self.assertEqual(built["rejected"], [{"section": 0, "block": 1, "reason": "literal_number",
                                              "parts": rejected["parts"], "matched": ["42"]}])
        self.assert_sources(built, [s4.ACC1])

    def test_computed_source_and_input_only_filing(self):
        # The input keeps its original URL. Only its rendered accession identifies its source.
        rendered = record.render_calc(self.db, self.calc)
        rendered["inputs"][0]["rendered"] = None
        rendered["inputs"][1]["rendered"]["accession"] = s4.ACC2
        with patch.object(record, "render_calc", return_value=rendered):
            self.assert_sources(self.cited_record([self.calc]), [s4.ACC1, s4.ACC2])

    def test_null_rendered_input_does_not_cite_its_served_filing(self):
        # This handle exists in both the store and served evidence. Its stored value
        # differs from the value in the calculation, so RD7 renders the input as null.
        other, = facts.get_facts(self.db, ["NVDA"], "operating_income", "year", s4.PRIOR[1], ["10-K"])
        self.assertEqual(other["accession"], s4.ACC2)
        self.calc["inputs"][0]["handle"] = other["handle"]
        self.calc["handle"] = s4.calc_handle(self.calc)
        self.entries[1] = s4.ledger_entry([self.calc], sequence=2)
        self.entries.append(s4.ledger_entry([other], sequence=4,
                            arguments={"tickers": ["NVDA"], "metric": "operating_income",
                                       "span": "year", "period_end": s4.PRIOR[1]}))
        built = self.cited_record([self.calc])
        rendered = built["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertIsNone(rendered["inputs"][0]["rendered"])
        self.assert_sources(built, [s4.ACC1])

    def test_cited_input_without_a_filing_row(self):
        missing = "0001045810-26-999999"
        rendered = record.render_calc(self.db, self.calc)
        rendered["inputs"][1]["rendered"]["accession"] = missing
        with patch.object(record, "render_calc", return_value=rendered):
            built = self.cited_record([self.calc])
        self.assertEqual(built["provenance"]["sources"], [
            self.expected_source(s4.ACC1),
            {"accession": missing, "sec_url": None, "document_sha256": None, "document_canonical_sha256": None,
             "extraction_sha256": None, "fetched_at": None, "fetched_at_basis": None,
             "errors": {"fetched_at": FETCH_REASON, "document_canonical_sha256": "no source digests given",
                        **dict.fromkeys(STORE_FIELDS, "not in the store")}},
        ])

    def test_one_unavailable_source_field_keeps_the_others(self):
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        original = self.filings[s4.ACC1]
        cases = [("sec_url", None), ("sec_url", "https://www.sec.gov.example.test/filing.htm"),
                 ("document_sha256", None), ("extraction_sha256", None)]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                row = {**original, field: value}
                with closing(sqlite3.connect(path)) as writer, writer:
                    writer.execute("UPDATE filing SET sec_url=?, page_sha256=?, extraction_sha256=? WHERE accession=?",
                                   (row["sec_url"], row["document_sha256"], row["extraction_sha256"], s4.ACC1))
                built = self.cited_record([self.fact, self.passage])
                source, other = built["provenance"]["sources"]
                expected = self.expected_source(s4.ACC1)
                expected[field] = None
                # C4 gives exact text for a missing hash. H6 requires a reason for
                # an unavailable URL in an existing row without prescribing its wording.
                if field == "sec_url":
                    reason = source["errors"].get(field)
                    self.assertIsInstance(reason, str)
                    self.assertTrue(reason.strip())
                else:
                    reason = "not in the store"
                expected["errors"][field] = reason
                self.assertEqual(source, expected)
                self.assertEqual(other, self.expected_source(s4.ACC2))

    def expected_without_provenance(self):
        def printed(metric, tag):
            return {**self.fact_rendered(metric, tag), "label": s4.PRINTED[tag, s4.CURRENT][2]}

        text = {"kind": "text", "company": "NVDA", "quote": "turbine exhibit.", "context": PASSAGE, "accession": s4.ACC2,
                "filed": s4.FILED, "sec_url": PASSAGE_URL, "block": 2, "start": PASSAGE.index("turbine"),
                "end": len(PASSAGE), "link": PASSAGE_URL + "#:~:text=exhibit."}  # RD22: the first word is not quoted in the fragment
        calc = {"kind": "calc", "value": "132586000000", "unit": "USD", "display": "132,586,000,000",
                "company": "NVDA", "metric": "ebitda", "rule": "sum", "places": None,
                "period_start": s4.CURRENT[0], "period_end": s4.CURRENT[1], "accession": s4.ACC1,
                "filed": s4.FILED, "sec_url": s4.SEC_URL, "inputs": [
                    {"role": "plus", "metric": metric, "rendered": printed(metric, tag)}
                    for metric, tag in (("operating_income", s4.OI), ("depreciation_amortization", s4.DA))]}
        sections = []
        reply_sections = []
        for group in ([(self.passage, text)], [(self.fact, printed("revenue", s4.REV)), (self.calc, calc)]):
            claims = [s4.claim({"text": "See "}, {"ref": item["handle"]}) for item, _ in group]
            reply_sections.append({"kind": "figures", "blocks": claims})
            blocks = [s4.claim({"text": "See "}, {"ref": item["handle"], "rendered": rendered})
                      for item, rendered in group]
            sections.append({"kind": "figures", "blocks": blocks})
        ledger = [{**{key: entry[key] for key in LEDGER_FIELDS}, "index_sha256": None, "matched": True}
                  for entry in self.entries]
        return {
            "record_version": 1, "question_id": s4.QUESTION_ID, "question": "What do the filings show?",
            "created": "2026-11-30T19:00:00Z", "status": "ok", "failure": None, "outcome": "answered",
            "scope": {"tickers": ["NVDA"], "forms": ["10-K"]}, "scope_requested": None, "scope_note": None,
            "resolution": None, "workflow": None, **s4.provider_request(),
            "store_sha256": "store-fingerprint", "provider_calls": 1, "seconds": 0.4, "tokens": None,
            "cost": {
                "answer": {"provider": "openai", "model": "stand-in", "calls": 1, "cost_usd": None},
                "helpers": {"provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {}},
                "embeddings": {"provider": "voyage", "model": "voyage-4-large", "calls": 0, "tokens": 0, "cost_usd": "0"},
                "total_usd": None, "mismatch": None,
                "total_excludes": [],
            },
            "ledger": ledger, "reply": {"sections": reply_sections, "not_found": []}, "sections": sections,
            "rejected": [], "not_found": [], "unavailable": [],
            "key_figures": None,
            "not_searched": [],
        }

    def test_only_provenance_changes(self):
        groups = ([self.passage], [self.fact, self.calc])
        # One supplied digest disagrees with the store, the other agrees. Neither
        # contributes a source hash, timestamp or error to the record under H2/H3.
        times = {"times": {acc: {"document_sha256": self.filings[s4.ACC2]["document_sha256"],
                                 "fetched_at": "2026-11-22T12:30:58Z"} for acc in (s4.ACC1, s4.ACC2)},
                 "error": None}
        legacy = copy.deepcopy(self.expected_without_provenance())
        ordinary = self.cited_record(*groups)
        self.assertEqual(set(ordinary), ROOT_KEYS)
        self.assertEqual(ordinary["provenance"]["setup"], DEFAULT_SETUP)
        self.assertEqual({k: v for k, v in ordinary.items() if k != "provenance"}, legacy)
        self.assert_sources(ordinary, [s4.ACC1, s4.ACC2])
        for setup in (supplied_setup(complete=True), supplied_setup()):
            with self.subTest(fingerprint=setup["fingerprint"]):
                expected = copy.deepcopy(setup)
                supplied = self.cited_record(*groups, setup=setup, fetch_times=times)
                self.assert_sources(supplied, [s4.ACC1, s4.ACC2])
                self.assertEqual(supplied, {**ordinary, "provenance": {
                    "v": 1, "setup": expected, "sources": ordinary["provenance"]["sources"]}})
                self.assertIs(type(supplied["provenance"]["v"]), int)
                self.assertEqual(setup, expected)


if __name__ == "__main__":
    unittest.main()
