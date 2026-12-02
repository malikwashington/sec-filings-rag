import hashlib
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import facts, receipt, record, search, store  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, extract, make_corpus, make_extraction, make_filing  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
ADMITTED = NOW - timedelta(milliseconds=400)
RAW_KEY = "test-request-key-that-must-never-be-written"
QUESTION_ID = "q-record"
SCOPE = Scope(("NVDA",), ("10-K",))
WORDING = {
    "no evidence served": "No evidence was found for this.",
    "company not in corpus": "That company is not in the filings available.",
    "period not covered": "The filings in scope do not cover that period.",
    "metric not available": "That measure is not available from these filings.",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def provider_request(question="What was revenue?"):
    """The request as build_record receives it: the caller's copy of the request sent to the
    provider, with the record's metadata added as top-level keys (the provider never sees them)."""
    return {
        "model": "stand-in",
        "instructions_version": "s1-1",
        "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
        "submission_id": "submission-record",
        "key_sha256": hashlib.sha256(RAW_KEY.encode()).hexdigest(),
        "instructions": "Fetch before claiming.",
        "input": question,
        "store": False,
        "tools": [{
            "type": "mcp",
            "server_label": "filingqa",
            "server_url": "http://127.0.0.1:8765/mcp",
            "headers": {"Authorization": "Bearer test-token", "X-Request-Key": RAW_KEY},
            "allowed_tools": ["get_facts", "search_text"],
            "require_approval": "never",
        }],
        "text": {"format": {"type": "json_schema", "strict": True, "schema": {"type": "object"}}},
    }


def ledger_entry(item, *, sequence=1, call_id="call-record", store_sha256="store-fingerprint"):
    payload = canonical({
        "v": 1, "call_id": call_id, "tool": "get_facts", "items": [item], "left_out": None,
    }).decode()
    return {
        "question_id": QUESTION_ID,
        "call_id": call_id,
        "sequence": sequence,
        "tool": "get_facts",
        "arguments": {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"},
        "disposition": "served",
        "payload_sha256": hashlib.sha256(canonical(json.loads(payload))).hexdigest(),
        "payload": payload,
        "handles": [item["handle"]],
        "store_sha256": store_sha256,
        "admitted": ADMITTED.isoformat().replace("+00:00", "Z"),
        "recorded": NOW.isoformat().replace("+00:00", "Z"),
    }


def provider_response(reply, entries):
    calls = [{
        "type": "mcp_call",
        "id": f"provider-call-{entry['sequence']}",
        "server_label": "filingqa",
        "status": "completed",
        "name": entry["tool"],
        "arguments": json.dumps(entry["arguments"]),
        "output": entry["payload"],
        "error": None,
    } for entry in entries]
    return {"output": calls + [{
        "type": "message",
        "content": [{"type": "output_text", "text": json.dumps(reply)}],
    }]}


class RecordTestCase(unittest.TestCase):
    def load_fact(self, folder, *, cell_values=("120",), scales=None, negative=False,
                  stored_values=("120",), extra_body="", case_a_location=False):
        """Load one filing whose current-period cell shows cell_values. The figures' values come
        from the page's own scale and sign attributes; stored_values states what they must be."""
        extraction, page = make_extraction(
            values=cell_values, scales=scales, negative=negative, prior_values=(), hidden=False,
            extra_body=extra_body,
        )
        if case_a_location:
            # Case A's figure sits at block 41, row 3, position 2. Prose blocks are separated
            # by tables, so twenty prose-and-table pairs before the helper's paragraph make
            # blocks 0 to 39; one more row and one more leading cell move the figure's cell.
            padding = "".join(
                f"<p>Padding block {index}.</p><table><tr><td>Padding table {index}</td></tr></table>"
                for index in range(20)
            ).encode()
            before = page
            page = page.replace(b"<p>", padding + b"<p>", 1)
            page = page.replace(b"<tr><td>Revenue</td>", b"<tr></tr><tr><td>Revenue</td><td>Revenue</td>", 1)
            self.assertNotEqual(page, before)
            extraction = extract(page.decode())
            self.assertEqual(extraction["blocks"][41]["rows"][3][2]["figures"], [0])
        self.assertEqual([figure["value"] for figure in extraction["figures"]], list(stored_values))
        spec = make_filing(ACC1, extraction=extraction, page=page)
        corpus = make_corpus(Path(folder), [spec])
        path = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [ACC1])
        db = store.open_store(path)
        self.addCleanup(db.close)
        return db, path

    def fact_item(self, db):
        items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "evidence")
        return items[0]

    def build(self, db, reply, entries, *, response=None, evidence=None, checked=None,
              status="ok", failure=None, question_id=QUESTION_ID):
        if response is None:
            response = provider_response(reply, entries)
        if evidence is None:
            evidence = receipt.served_evidence(response, entries)
        if checked is None:
            checked = check(reply, evidence)
        return record.build_record(
            "What was revenue?", question_id, SCOPE, provider_request(), response,
            status, failure, entries, evidence, checked, db, NOW,
        )

    def build_fact_record(self, db, item):
        reply = {
            "sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": item["handle"]}, {"text": "."}]},
            ]}],
            "not_found": [],
        }
        entry = ledger_entry(item)
        return self.build(db, reply, [entry])

    def rendered_fact(self, db):
        item = self.fact_item(db)
        built = self.build_fact_record(db, item)
        return built, built["sections"][0]["blocks"][0]["parts"][1]["rendered"]


class FactRenderingTests(RecordTestCase):
    def test_case_a_cell_display_and_every_record_root_key(self):
        with tempfile.TemporaryDirectory() as folder:
            db, path = self.load_fact(
                folder, cell_values=("215,938",), scales=(6,), stored_values=("215938000000",),
                case_a_location=True,
            )
            item = self.fact_item(db)
            reply = {
                "sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [
                        {"text": "Revenue for the fiscal year was "}, {"ref": item["handle"]}, {"text": "."},
                    ]},
                    {"type": "claim", "parts": [{"text": "Revenue was 215.9 billion"}]},
                ]}],
                "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
            }
            # The record's store_sha256 comes from the ledger entries, which carry the
            # fingerprint of the store that served the call.
            entry = ledger_entry(item, store_sha256=store.fingerprint(path))
            built = self.build(db, reply, [entry])
            self.assertEqual(set(built), {
                "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
                "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
                "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
                "unavailable", "provenance", "cost", "scope_requested", "scope_note", "key_figures", "not_searched",
            })
            self.assertEqual(built["record_version"], 1)
            self.assertEqual(built["question_id"], QUESTION_ID)
            self.assertEqual(built["submission_id"], "submission-record")
            self.assertEqual(built["question"], "What was revenue?")
            self.assertEqual(built["created"], "2026-11-30T19:00:00Z")
            self.assertEqual(built["status"], "ok")
            self.assertIsNone(built["failure"])
            self.assertEqual(built["outcome"], "partial")
            self.assertEqual(built["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
            self.assertEqual(built["instructions_version"], "s1-1")
            self.assertEqual(built["model"], "stand-in")
            self.assertEqual(built["settings"], {"max_tool_calls": 8, "max_result_chars": 24000})
            self.assertEqual(built["key_sha256"], hashlib.sha256(RAW_KEY.encode()).hexdigest())
            self.assertEqual(built["store_sha256"], store.fingerprint(path))
            self.assertEqual(built["provider_calls"], 1)
            self.assertIsInstance(built["seconds"], (int, float))
            self.assertGreaterEqual(built["seconds"], 0)
            self.assertIsNone(built["tokens"])
            self.assertEqual(built["reply"], reply)
            self.assertEqual(built["rejected"], [{
                "section": 0, "block": 1, "reason": "no_reference",
                "parts": [{"text": "Revenue was 215.9 billion"}],
            }])
            self.assertEqual(built["not_found"], [{
                "reason": "period not covered", "subject": "NVDA",
                "wording": "The filings in scope do not cover that period.",
            }])
            self.assertEqual(set(built["ledger"][0]), {
                "call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256", "handles",
                "matched", "admitted", "recorded", "index_sha256",
            })
            self.assertEqual(built["ledger"][0]["call_id"], "call-record")
            self.assertEqual(built["ledger"][0]["sequence"], 1)
            self.assertIs(built["ledger"][0]["matched"], True)
            rendered = built["sections"][0]["blocks"][0]["parts"][1]["rendered"]
            self.assertEqual(rendered, {
                "kind": "fact", "value": "215938000000", "unit": "USD", "scale": "millions",
                "display": "215,938", "display_source": "cell", "company": "NVDA", "metric": "revenue",
                "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1,
                "filed": "2026-02-25",
                "sec_url": f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm",
                "location": {"block": 41, "row": 3, "position": 2},
                "label": "Revenue",
            })

    def test_cell_scale_units_thousands_millions_billions_and_parentheses(self):
        cases = [
            ("units", "120", 0, "120", "120"),
            ("thousands", "120", 3, "120000", "120"),
            ("millions", "215,938", 6, "215938000000", "215,938"),
            ("billions", "120", 9, "120000000000", "120"),
            # The page shows "(120)": the digits are the figure, tagged sign="-", scale 3.
            ("parentheses", "120", 3, "-120000", "(120)"),
        ]
        for scale, cell, power, value, display in cases:
            with self.subTest(scale=scale), tempfile.TemporaryDirectory() as folder:
                db, _ = self.load_fact(folder, cell_values=(cell,), scales=(power,),
                                       negative=scale == "parentheses", stored_values=(value,))
                self.assertEqual(db.execute(
                    "SELECT text FROM cell WHERE block=1 AND row=2 AND position=1"
                ).fetchone(), (display,))
                _, rendered = self.rendered_fact(db)
                self.assertEqual(rendered["value"], value)
                self.assertEqual(rendered["unit"], "USD")
                self.assertEqual(rendered["scale"], "thousands" if scale == "parentheses" else scale)
                self.assertEqual(rendered["display"], display)
                self.assertEqual(rendered["display_source"], "cell")
                self.assertEqual(rendered["location"], {"block": 1, "row": 2, "position": 1})

    def test_lowest_contributing_ordinal_owns_the_cell_and_location(self):
        extra = '<ix:nonFraction name="us-gaap:Revenues" contextRef="current" unitRef="usd" scale="0">120,000</ix:nonFraction>'
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(
                folder, cell_values=("120",), scales=(3,), stored_values=("120000", "120000"),
                extra_body=extra,
            )
            self.assertEqual(db.execute(
                "SELECT ordinal FROM fact_figure ORDER BY ordinal"
            ).fetchall(), [(0,), (1,)])
            _, rendered = self.rendered_fact(db)
            self.assertEqual(rendered["display"], "120")
            self.assertEqual(rendered["scale"], "thousands")
            self.assertEqual(rendered["display_source"], "cell")
            self.assertEqual(rendered["location"], {"block": 1, "row": 2, "position": 1})

    def test_cell_with_multiple_figures_falls_back_to_tag_display(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(
                folder, cell_values=("120", "120"), scales=(3, 3), stored_values=("120000", "120000"),
            )
            _, rendered = self.rendered_fact(db)
            self.assertEqual(rendered["display"], "120,000")
            self.assertEqual(rendered["scale"], "units")
            self.assertEqual(rendered["display_source"], "tag")
            self.assertEqual(rendered["location"], {"block": 1, "row": 2, "position": 1})

    def test_non_matching_cell_and_figure_outside_a_cell_use_tag_display(self):
        cases = [
            # The cell reads 1,200 and the figure is in hundreds: no allowed multiplier
            # (1, 1,000, 1,000,000, 1,000,000,000) turns 1,200 into 120,000.
            ("non-matching", ("1,200",), (2,), ("120000",), "", {"block": 1, "row": 2, "position": 1}),
            ("outside cell", (), (), ("120000",),
             '<ix:nonFraction name="us-gaap:Revenues" contextRef="current" unitRef="usd" scale="3">120</ix:nonFraction>',
             None),
        ]
        for name, cells, scales, values, extra, location in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                db, _ = self.load_fact(folder, cell_values=cells, scales=scales, stored_values=values,
                                       extra_body=extra)
                if location is None:
                    # Revised for S4b: a figure printed in no table cell has no printed label, so
                    # once revenue has a label rule it is never served. render_fact is given the
                    # stored fact itself and renders it as before.
                    handle, = db.execute("SELECT fact_id FROM fact").fetchone()
                    rendered = record.render_fact(db, {
                        "kind": "evidence", "handle": handle, "ticker": "NVDA", "metric": "revenue",
                        "span": "year", "period_start": "2025-01-27", "period_end": "2026-01-25",
                        "unit": "USD", "value": "120000", "tag": "us-gaap:Revenues", "rule": "first",
                        "accession": ACC1, "filed": "2026-02-25", "restated_in": [],
                    })
                else:
                    _, rendered = self.rendered_fact(db)
                self.assertEqual(rendered["display"], "120,000")
                self.assertEqual(rendered["scale"], "units")
                self.assertEqual(rendered["display_source"], "tag")
                self.assertEqual(rendered["location"], location)


class TextRenderingTests(RecordTestCase):
    def test_quote_context_location_and_text_fragment_for_bare_and_narrowed_references(self):
        prose = "Export controls affect revenue. Additional context follows."
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction(prose_text=prose, values=("120",), prior_values=(), hidden=False)
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, path, [ACC1])
            writable = sqlite3.connect(path)
            search.build_passages(writable)
            writable.commit()
            writable.close()
            db = store.open_store(path)
            self.addCleanup(db.close)
            item = search.search_text(
                db, "Export", ["NVDA"], ["10-K"], k=1, snippet_chars=len("Export controls affect revenue."),
            )[0]
            handle = item["handle"]
            self.assertTrue(handle.startswith(f"S-{ACC1}/0@0-"))
            reply = {
                "sections": [{"kind": "discussion", "blocks": [
                    {"type": "claim", "parts": [{"text": "Whole: "}, {"ref": handle}]},
                    {"type": "claim", "parts": [{"text": "Narrowed: "}, {"ref": handle, "start": 0, "end": 6}]},
                ]}],
                "not_found": [],
            }
            entry = ledger_entry(item)
            entry["tool"] = "search_text"
            entry["arguments"] = {"query": "Export", "tickers": ["NVDA"], "k": 1}
            payload = canonical({
                "v": 1, "call_id": entry["call_id"], "tool": "search_text", "items": [item], "left_out": None,
            }).decode()
            entry["payload"] = payload
            entry["payload_sha256"] = hashlib.sha256(canonical(json.loads(payload))).hexdigest()
            built = self.build(db, reply, [entry])
            rendered_parts = [built["sections"][0]["blocks"][index]["parts"][1]["rendered"] for index in (0, 1)]
            block_text = db.execute("SELECT text FROM block WHERE ordinal=0").fetchone()[0]
            passage = db.execute("SELECT start, end FROM passage WHERE accession=?", (ACC1,)).fetchone()
            context = block_text[passage[0]:passage[1]]
            for rendered, start, end in zip(rendered_parts, (0, 0), (31, 6)):
                self.assertEqual(set(rendered), {
                    "kind", "company", "quote", "context", "accession", "filed", "sec_url", "block", "start", "end", "link",
                })
                self.assertEqual(rendered["kind"], "text")
                self.assertEqual(rendered["company"], "NVDA")
                self.assertEqual(rendered["quote"], block_text[start:end])
                self.assertEqual(rendered["context"], context)
                self.assertEqual(rendered["accession"], ACC1)
                self.assertEqual(rendered["filed"], "2026-02-25")
                self.assertEqual(rendered["block"], 0)
                self.assertEqual(rendered["start"], start)
                self.assertEqual(rendered["end"], end)
                self.assertTrue(rendered["sec_url"].startswith("https://www.sec.gov/"))
                self.assertTrue(rendered["link"].startswith("https://www.sec.gov/"))
                # The address is the cited filing's own. The fragment leaves out the quote's
                # first word (the window can begin mid-word) and any word with a digit, and
                # a quote with no word left links to the filing without a fragment.
                self.assertEqual(
                    rendered["sec_url"],
                    f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm",
                )
                words = [word for word in rendered["quote"].split()[1:]
                         if not any(char.isdigit() for char in word)][:6]
                if words:
                    self.assertTrue(rendered["link"].startswith(rendered["sec_url"] + "#:~:text="))
                    fragment = unquote(rendered["link"].split("#:~:text=", 1)[1])
                    self.assertEqual(fragment, " ".join(words))
                else:
                    self.assertEqual(rendered["link"], rendered["sec_url"])
            self.assertEqual(rendered_parts[0]["quote"], "Export controls affect revenue.")
            self.assertEqual(rendered_parts[1]["quote"], "Export")


class LedgerWordingAndFailureTests(RecordTestCase):
    def test_fixed_wording_for_every_not_found_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            missing = [{"reason": reason, "subject": "NVDA"} for reason in WORDING]
            built = self.build(db, {"sections": [], "not_found": missing}, [])
            self.assertEqual(built["outcome"], "not_found")
            self.assertEqual(built["not_found"], [
                {"reason": reason, "subject": "NVDA", "wording": WORDING[reason]} for reason in WORDING
            ])

    def test_unmatched_ledger_entry_is_false(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            item = self.fact_item(db)
            entry = ledger_entry(item)
            response = provider_response({"sections": [], "not_found": []}, [])
            built = self.build(
                db, {"sections": [], "not_found": []}, [entry], response=response, evidence={},
            )
            self.assertEqual(len(built["ledger"]), 1)
            self.assertIs(built["ledger"][0]["matched"], False)

    def test_failed_status_discards_all_answer_content_and_outcome(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            item = self.fact_item(db)
            reply = {
                "sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [{"ref": item["handle"]}]},
                ]}],
                "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
            }
            entry = ledger_entry(item)
            evidence = {item["handle"]: item}
            checked = check(reply, evidence)
            built = self.build(
                db, reply, [entry], evidence=evidence, checked=checked,
                status="failed", failure="schema_mismatch",
            )
            self.assertEqual(built["status"], "failed")
            self.assertEqual(built["failure"], "schema_mismatch")
            self.assertEqual(built["sections"], [])
            self.assertEqual(built["rejected"], [])
            self.assertEqual(built["not_found"], [])
            self.assertIsNone(built["outcome"])

    def test_raw_key_is_nowhere_in_the_written_record(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            built = self.build(db, {"sections": [], "not_found": []}, [])
            records = Path(folder) / "records"
            records.mkdir()
            output = record.write_record(built, records)
            raw = output.read_bytes()
            self.assertNotIn(RAW_KEY.encode(), raw)
            self.assertNotIn(b"Bearer test-token", raw)
            self.assertIn(hashlib.sha256(RAW_KEY.encode()).hexdigest().encode(), raw)


class WriteRecordTests(unittest.TestCase):
    def test_path_and_exact_canonical_utf8_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            value = {
                "question_id": "q-write",
                "question": "Café ☃",
                "nested": {"é": "✓", "a": [1, 2]},
            }
            records = Path(folder) / "records"
            records.mkdir()
            output = record.write_record(value, records)
            self.assertEqual(output, Path(folder) / "records" / "q-write.json")
            expected = json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")
            self.assertEqual(output.read_bytes(), expected)
            self.assertNotIn(b"\\u00e9", output.read_bytes())
            self.assertEqual(json.loads(output.read_bytes()), value)


FIGURE = ('<ix:nonFraction name="us-gaap:Revenues" contextRef="current" unitRef="usd" '
          'scale="{scale}">{text}</ix:nonFraction>')


class OwningFigureTests(RecordTestCase):
    """Section 3.11: the rendering is built from the contributing figure with the lowest
    ordinal, whether or not that figure sits in a cell."""

    def test_the_accepted_cell_owns_the_rendering_though_a_sentence_holds_the_lowest_ordinal(self):
        # Revised for RD9 of design-v1-s4b.md: for a metric with a label rule the place the
        # meaning check accepted owns the rendering, not the lowest-numbered figure.
        prose = "Revenue of " + FIGURE.format(scale=3, text="120") + " thousand was reported."
        extraction, page = make_extraction(
            values=("120",), scales=(3,), prior_values=(), hidden=False, prose_text=prose,
        )
        self.assertEqual(extraction["blocks"][0]["figures"], [0])
        self.assertEqual(extraction["blocks"][1]["rows"][2][1], {
            "text": "120", "colspan": 1, "rowspan": 1, "figures": [1],
        })
        self.assertEqual([figure["value"] for figure in extraction["figures"]], ["120000", "120000"])
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, path, [ACC1])
            db = store.open_store(path)
            self.addCleanup(db.close)
            self.assertEqual(db.execute("SELECT ordinal FROM fact_figure ORDER BY ordinal").fetchall(),
                             [(0,), (1,)])
            _, rendered = self.rendered_fact(db)
            self.assertEqual(
                (rendered["display"], rendered["scale"], rendered["display_source"], rendered["location"],
                 rendered["label"]),
                ("120", "thousands", "cell", {"block": 1, "row": 2, "position": 1}, "Revenue"),
            )

    def test_lowest_ordinal_in_a_cell_with_a_later_figure_in_another_cell(self):
        # Two cells hold the same fact in different scales; the first on the page owns the display.
        extra = ('<table><tr><td>Revenue, restated in units</td><td>'
                 + FIGURE.format(scale=0, text="120,000") + '</td></tr></table>')
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder, cell_values=("120",), scales=(3,),
                                   stored_values=("120000", "120000"), extra_body=extra)
            _, rendered = self.rendered_fact(db)
            self.assertEqual(
                (rendered["display"], rendered["scale"], rendered["display_source"], rendered["location"]),
                ("120", "thousands", "cell", {"block": 1, "row": 2, "position": 1}),
            )


class SecLinkTests(RecordTestCase):
    """Section 3.11: sec_url and link must begin https://www.sec.gov/ (U3, U5a). The design does
    not say whether a filing with another address is refused or loses its link, so either is
    accepted here; a record that carries the other address is not."""

    OTHER = [
        "https://example.com/Archives/edgar/data/1045810/filing.htm",
        "http://www.sec.gov/Archives/edgar/data/1045810/filing.htm",
        "https://www.sec.gov.example.com/filing.htm",
        "javascript:alert(document.domain)//https://www.sec.gov/",
        "//www.sec.gov/Archives/filing.htm",
    ]

    def build_with(self, folder, sec_url):
        prose = "Export controls affect revenue. Additional context follows."
        extraction, page = make_extraction(prose_text=prose, values=("120",), prior_values=(), hidden=False)
        corpus = make_corpus(Path(folder), [
            make_filing(ACC1, extraction=extraction, page=page, sec_url=sec_url),
        ])
        path = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [ACC1])
        with closing(sqlite3.connect(path)) as writable, writable:
            search.build_passages(writable)
        db = store.open_store(path)
        self.addCleanup(db.close)
        fact = self.fact_item(db)
        text = search.search_text(db, "Export", ["NVDA"], ["10-K"], k=1)[0]
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": fact["handle"]}]},
            {"type": "claim", "parts": [{"text": "It says "}, {"ref": text["handle"]}]},
        ]}], "not_found": []}
        entries = [ledger_entry(fact, call_id="call-fact")]
        text_entry = ledger_entry(text, sequence=2, call_id="call-text")
        payload = canonical({"v": 1, "call_id": "call-text", "tool": "search_text", "items": [text],
                             "left_out": None}).decode()
        text_entry.update(tool="search_text", payload=payload,
                          payload_sha256=hashlib.sha256(payload.encode()).hexdigest())
        entries.append(text_entry)
        return self.build(db, reply, entries)

    def rendered_parts(self, built):
        return [part["rendered"] for section in built["sections"] for block in section["blocks"]
                for part in block["parts"] if "rendered" in part]

    def test_an_sec_address_is_carried_to_both_kinds_of_reference(self):
        url = f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm"
        with tempfile.TemporaryDirectory() as folder:
            fact, text = self.rendered_parts(self.build_with(folder, url))
            self.assertEqual((fact["sec_url"], text["sec_url"]), (url, url))
            self.assertTrue(text["link"].startswith(url + "#:~:text="))

    def test_no_other_address_reaches_the_record(self):
        for url in self.OTHER:
            with self.subTest(url=url), tempfile.TemporaryDirectory() as folder:
                try:
                    built = self.build_with(folder, url)
                except Exception:  # noqa: BLE001 - refusing the filing is one of the two accepted outcomes
                    continue
                for rendered in self.rendered_parts(built):
                    for key in ("sec_url", "link"):
                        value = rendered.get(key)
                        if value is not None:
                            self.assertTrue(value.startswith("https://www.sec.gov/"), (key, value))
                self.assertNotIn(url, json.dumps(built["sections"]))


class MatchedFlagTests(RecordTestCase):
    """Section 6: `matched` on a ledger entry says whether the receipt check matched it (Q2):
    whether the provider's response lists that call, completed, with the entry's payload."""

    STATUS = {"kind": "status", "status": "no tag found", "ticker": "NVDA", "metric": "revenue",
              "span": "year", "period_end": "2015-01-25"}

    def status_entry(self, *, sequence=1, call_id="call-status"):
        payload = canonical({"v": 1, "call_id": call_id, "tool": "get_facts", "items": [self.STATUS],
                             "left_out": None}).decode()
        entry = ledger_entry({"handle": "unused"}, sequence=sequence, call_id=call_id)
        entry.update(payload=payload, payload_sha256=hashlib.sha256(payload.encode()).hexdigest(), handles=[])
        return entry

    def matched(self, db, entries, received):
        reply = {"sections": [], "not_found": [{"reason": "period not covered", "subject": "NVDA"}]}
        response = provider_response(reply, received)
        built = self.build(db, reply, entries, response=response)
        return [entry["matched"] for entry in built["ledger"]]

    def test_a_received_call_that_served_no_handle_is_matched(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            entry = self.status_entry()
            self.assertEqual(self.matched(db, [entry], [entry]), [True])

    def test_a_call_the_response_does_not_list_is_not_matched_even_with_no_handles(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            entry = self.status_entry()
            self.assertEqual(self.matched(db, [entry], []), [False])

    def test_two_calls_serving_the_same_handle_are_matched_one_by_one(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            item = self.fact_item(db)
            first = ledger_entry(item, sequence=1, call_id="call-first")
            second = ledger_entry(item, sequence=2, call_id="call-second")
            self.assertEqual(self.matched(db, [first, second], [first, second]), [True, True])
            self.assertEqual(self.matched(db, [first, second], [first]), [True, False])
            self.assertEqual(self.matched(db, [first, second], [second]), [False, True])

    def test_a_received_call_recorded_as_an_error_is_not_matched(self):
        with tempfile.TemporaryDirectory() as folder:
            db, _ = self.load_fact(folder)
            item = self.fact_item(db)
            entry = dict(ledger_entry(item), disposition="error")
            self.assertEqual(self.matched(db, [entry], [entry]), [False])


if __name__ == "__main__":
    unittest.main()
