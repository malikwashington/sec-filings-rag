"""RD11/PV6 at the producer boundary, using a loaded five-filing store."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from filingqa import canonical, check, facts, receipt, record, search, store
from filingqa.tools import Scope
from tests.filingqa.record.test_record_s4 import ledger_entry, provider_response
from tests.support.s1b import G_K, N_K, N_OLD, N_Q, seam_store

FETCH_REASON = "fetch time was not recorded when this corpus was fetched"
DEFAULT_SETUP = {"fingerprint": None, "parts": {}, "errors": {"setup": "not given to build_record"}}
STORE_FIELDS = ("sec_url", "document_sha256", "extraction_sha256")
NOW = datetime(2026, 12, 1, tzinfo=UTC)
END = "2026-01-25"


def complete_setup(store_hash):
    parts = {
        "ask_mode": "script", "instructions_version": "s4-1", "instructions_sha256": "1" * 64,
        "reply_schema_sha256": "2" * 64, "model": "stand-in", "provider_extra": None,
        "max_tool_calls": 8, "max_result_chars": 24000, "scope_in_input": False, "retrieve": None,
        "store_sha256": store_hash, "code_sha256": "3" * 64, "server_code_sha256": "3" * 64,
        "metrics_sha256": "4" * 64, "embedder": None, "index_sha256": None,
        "search": {"mode": "all", "collapse": "none", "keep": "latest", "drop_names": False,
                   "read_period": False, "depth": 100, "period_window": 50, "near_share": 0.6, "rrf_k": 10},
    }
    digest = hashlib.sha256(canonical({"v": 1, "parts": parts})).hexdigest()
    return {"fingerprint": digest, "parts": parts, "errors": {}}


def record_inputs(db, store_hash, *, cross_filing_input=False):
    from filingqa import calc

    fact, = facts.get_facts(db, ["GOOGL"], "revenue", "year", END, ["10-K"])
    passage, = search.search_text(db, "delays", ["NVDA"], ["10-Q"], k=1)
    uncited, = search.search_text(db, "controls", ["NVDA"], ["10-K"], k=1)
    definitions = {
        "revenue": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": ["us-gaap:Revenues"]},
        "revenue_growth": {"kind": "calculated", "unit": "ratio", "rule": "growth", "of": "revenue", "places": 4},
    }
    growth, = calc.calculate(db, definitions, "revenue_growth", ["NVDA"], "year", END, ["10-K"])
    if cross_filing_input:
        # Model the C4 boundary explicitly. Today's calculator selects both inputs from one filing.
        # An unresolved current input leaves the parent as the only citation of its own filing.
        prior, = db.execute("SELECT fact_id FROM fact WHERE accession = ? AND name = ? AND period_end = ?",
                            (N_K, "us-gaap:Revenues", "2025-01-26")).fetchone()
        for item in growth["inputs"]:
            item["handle"] = prior if item["role"] == "prior" else "F-0000000000000000"
        growth["handle"] = calc.calc_id(growth)

    def claim(*items):
        return {"type": "claim", "parts": [{"ref": item["handle"]} for item in items]}

    # Citation order differs from source order, and the fact occurs in two sections.
    reply = {"sections": [
        {"kind": "summary", "blocks": [claim(fact, passage)]},
        {"kind": "figures", "blocks": [claim(growth), claim(fact)]},
    ], "not_found": []}
    entries = [
        ledger_entry([fact], sequence=1, arguments={"tickers": ["GOOGL"], "metric": "revenue",
                                                    "span": "year", "period_end": END}),
        ledger_entry([passage], sequence=2, tool="search_text",
                     arguments={"tickers": ["NVDA"], "query": "delays", "k": 1}),
        ledger_entry([growth], sequence=3),
        ledger_entry([uncited], sequence=4, tool="search_text",
                     arguments={"tickers": ["NVDA"], "query": "controls", "k": 1}),
    ]
    for entry in entries:
        entry.update(question_id="q-s6", store_sha256=store_hash)
    response = provider_response(reply, entries)
    evidence = receipt.served_evidence(response, entries)
    request = {"model": "stand-in", "instructions_version": "s4-1", "store_sha256": store_hash,
               "settings": {"max_tool_calls": 8, "max_result_chars": 24000}}
    return dict(question="What do the filings show?", question_id="q-s6",
                scope=Scope(("NVDA", "GOOGL"), ("10-K", "10-Q")), provider_request=request,
                provider_response=response, status="ok", failure=None, entries=entries, evidence=evidence,
                checked=check.check(reply, evidence), db=db, now=NOW)


def cited_record(db, store_hash, **keywords):
    return record.build_record(**record_inputs(db, store_hash), **keywords)


def store_sources(db):
    rows = db.execute("SELECT accession, sec_url, page_sha256, extraction_sha256 FROM filing")
    return {acc: {"accession": acc, "sec_url": url, "document_sha256": served,
                  "document_canonical_sha256": None, "extraction_sha256": extraction,
                  "fetched_at": None, "fetched_at_basis": None,
                  "errors": {"fetched_at": FETCH_REASON, "document_canonical_sha256": "no source digests given"}}
            for acc, url, served, extraction in rows}


def expected_without_provenance(args, filings):
    """The five-filing fixture's expected record apart from provenance."""
    reply = json.loads(args["provider_response"]["output"][-1]["content"][0]["text"])
    sections = deepcopy(reply["sections"])
    fact = {"kind": "fact", "metric": "revenue", "label": "Revenue", "display_source": "cell",
            "unit": "USD", "scale": "units", "company": "GOOGL", "value": "120", "display": "120",
            "accession": G_K, "sec_url": filings[G_K]["sec_url"], "filed": "2026-02-05",
            "period_start": "2025-01-27", "period_end": END, "location": {"block": 1, "row": 2, "position": 1}}
    prior = {**fact, "company": "NVDA", "value": "100", "display": "100", "accession": N_K,
             "sec_url": filings[N_K]["sec_url"], "filed": "2026-02-25", "period_start": "2024-01-29",
             "period_end": "2025-01-26", "location": {"block": 1, "row": 2, "position": 2}}
    passage_url = filings[N_Q]["sec_url"]
    passage = {"kind": "text", "company": "NVDA", "quote": "delays eased somewhat", "context": "supply delays eased somewhat",
               "block": 0, "start": 7, "end": 28, "accession": N_Q, "filed": "2026-05-20",
               "sec_url": passage_url, "link": passage_url + "#:~:text=eased%20somewhat"}
    growth = {"kind": "calc", "metric": "revenue_growth", "company": "NVDA", "rule": "growth", "places": 4,
              "value": "0.2000", "display": "20.0%", "unit": "ratio", "period_start": "2025-01-27",
              "period_end": END, "accession": N_OLD, "filed": "2025-02-26", "sec_url": filings[N_OLD]["sec_url"],
              "inputs": [{"role": "current", "metric": "revenue", "rendered": None},
                         {"role": "prior", "metric": "revenue", "rendered": prior}]}
    summary, figures = sections
    summary["blocks"][0]["parts"][0]["rendered"] = fact
    summary["blocks"][0]["parts"][1]["rendered"] = passage
    figures["blocks"][0]["parts"][0]["rendered"] = growth
    figures["blocks"][1]["parts"][0]["rendered"] = fact
    fields = ("call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256",
              "handles", "admitted", "recorded")
    ledger = [{**{key: e[key] for key in fields}, "matched": True, "index_sha256": None} for e in args["entries"]]
    return deepcopy({
        "record_version": 1, "question_id": "q-s6", "submission_id": None, "question": args["question"],
        "created": "2026-12-01T00:00:00Z", "status": "ok", "failure": None, "outcome": "answered",
        "scope": {"tickers": ["NVDA", "GOOGL"], "forms": ["10-K", "10-Q"]}, "scope_requested": None,
        "scope_note": None, "key_figures": None, "resolution": None, "workflow": None, **args["provider_request"],
        "key_sha256": None, "provider_calls": 1, "seconds": 0.4, "tokens": None,
        "cost": {
            "answer": {"provider": "openai", "model": "stand-in", "calls": 1, "cost_usd": None},
            "helpers": {"provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {}},
            "embeddings": {"provider": "voyage", "model": "voyage-4-large", "calls": 0, "tokens": 0,
                           "cost_usd": "0"},
            "total_usd": None, "total_excludes": [], "mismatch": None,
        },
        "ledger": ledger, "reply": reply, "sections": sections, "rejected": [], "not_found": [], "unavailable": [], "not_searched": [],
    })


class RecordReportFrontS6Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = seam_store(Path(folder.name))
        self.db = store.open_store(self.path)
        self.addCleanup(self.db.close)
        self.store_hash = store.fingerprint(self.path)

    def test_cited_sources(self):
        filings = store_sources(self.db)
        for cross_filing in (False, True):
            with self.subTest(cross_filing=cross_filing):
                args = record_inputs(self.db, self.store_hash, cross_filing_input=cross_filing)
                uncited_handle, = args["entries"][-1]["handles"]
                self.assertEqual(args["evidence"][uncited_handle]["accession"], N_K)
                # The last call was served. Only a cited calculation input can bring N_K into sources.
                accessions = [N_OLD, N_Q, G_K] if not cross_filing else [N_OLD, N_K, N_Q, G_K]
                built = record.build_record(**args)
                self.assertEqual(built["provenance"], {
                    "v": 1, "setup": DEFAULT_SETUP, "sources": [filings[acc] for acc in sorted(accessions)],
                })
                self.assertIs(type(built["provenance"]["v"]), int)

    def test_only_provenance_changes(self):
        args = record_inputs(self.db, self.store_hash, cross_filing_input=True)
        expected = expected_without_provenance(args, store_sources(self.db))
        built = record.build_record(**args)
        self.assertEqual(set(built), set(expected) | {"provenance"})
        self.assertEqual({key: built[key] for key in expected}, expected)

    def test_cited_filing_missing_from_store(self):
        from filingqa import provenance

        sections = cited_record(self.db, self.store_hash)["sections"]
        filings = store_sources(self.db)
        # Keep the rendered citations while removing one filing from the PV6 lookup store.
        with closing(sqlite3.connect(":memory:")) as lookup:
            self.db.backup(lookup)
            lookup.execute("DELETE FROM filing WHERE accession=?", (G_K,))
            sources = provenance.sources(lookup, sections, None)
        missing = {**filings[G_K], **dict.fromkeys(STORE_FIELDS),
                   "errors": {**filings[G_K]["errors"], **dict.fromkeys(STORE_FIELDS, "not in the store")}}
        self.assertEqual(sources, [filings[N_OLD], filings[N_Q], missing])

    def test_missing_field_preserves_other_source_values(self):
        filings = store_sources(self.db)
        with closing(sqlite3.connect(self.path)) as writer, writer:
            writer.execute("UPDATE filing SET page_sha256=NULL WHERE accession=?", (N_OLD,))
            writer.execute("UPDATE filing SET extraction_sha256=NULL WHERE accession=?", (N_Q,))
            writer.execute("UPDATE filing SET sec_url=? WHERE accession=?", ("https://example.test/filing", G_K))
        built = cited_record(self.db, store.fingerprint(self.path))
        sources = built["provenance"]["sources"]
        for accession, field in ((N_OLD, "document_sha256"), (N_Q, "extraction_sha256"), (G_K, "sec_url")):
            reason = "not in the store"
            if field == "sec_url":
                # H6 requires the field's own reason. C4 specifies its wording only for an absent row.
                source = next(s for s in sources if s["accession"] == accession)
                reason = source["errors"][field]
                self.assertIsInstance(reason, str)
                self.assertTrue(reason.strip())
            filings[accession][field] = None
            filings[accession]["errors"][field] = reason
        self.assertEqual(sources, [filings[N_OLD], filings[N_Q], filings[G_K]])

    def test_default_provenance_without_store(self):
        built = record.build_record("Question", "q-failed", Scope((), ()), {}, None, "failed",
                                    "store_mismatch", [], {}, None, None, NOW)
        self.assertEqual(built["provenance"], {"v": 1, "setup": DEFAULT_SETUP, "sources": []})
