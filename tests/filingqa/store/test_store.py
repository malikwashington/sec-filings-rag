import copy
import gzip
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
import page_truth as pt  # noqa: E402
from filingqa import store  # noqa: E402
from tests.support.s1 import (  # noqa: E402
    ACC1, ACC2, ISO4217, LONG_PROSE, UNIT_DECLARATIONS,
    make_corpus, make_extraction, make_filing,
)

REQUIRED_COLUMNS = {
    "filing": {"accession", "ticker", "form", "filed", "period_end", "is_amendment", "sec_url",
               "page_sha256", "extraction_sha256"},
    "block": {"accession", "ordinal", "kind", "text"},
    "row": {"accession", "block", "row"},
    "cell": {"accession", "block", "row", "position", "colspan", "rowspan", "text"},
    # list_position is the column the section 7 ruling names for the order of figure lists.
    "figure": {"accession", "ordinal", "block", "row", "position", "list_position", "name", "unit_id",
               "visible", "value", "skip", "period_start", "period_end", "members"},
    "unit": {"accession", "unit_id", "numerator", "denominator", "label", "conflict"},
    "fact": {"fact_id", "accession", "name", "numerator", "denominator", "unit_label", "period_start",
             "period_end", "span", "members", "value", "conflict"},
    "fact_figure": {"fact_id", "ordinal"},
    "passage": {"passage_id", "accession", "block", "start", "end"},
    "meta": {"key", "value"},
}
CORE_TABLES = tuple(REQUIRED_COLUMNS) + ("passage_fts",)


def one_filing(**options):
    extraction, page = make_extraction(**options)
    return make_filing(ACC1, extraction=extraction, page=page)


class StoreTestCase(unittest.TestCase):
    def make_loaded(self, folder, specs, allow=None):
        corpus = make_corpus(Path(folder), specs)
        out = Path(folder) / "store.sqlite"
        allow = [specs[0]["accession"]] if allow is None else allow
        with corpus.patched():
            report = store.load(corpus.extractions, out, allow)
        db = store.open_store(out)
        self.addCleanup(db.close)
        return corpus, out, report, db

    def assert_refused(self, corpus, out, allow, reason):
        with corpus.patched():
            with self.assertRaises(store.LoadRefused) as caught:
                store.load(corpus.extractions, out, allow)
        self.assertEqual(caught.exception.reason, reason)
        self.assertFalse(out.exists())


class SchemaAndRebuildTests(StoreTestCase):
    def test_required_schema_columns_and_fts5(self):
        with tempfile.TemporaryDirectory() as folder:
            _, _, _, db = self.make_loaded(folder, [one_filing()])
            for table, required in REQUIRED_COLUMNS.items():
                with self.subTest(table=table):
                    actual = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    self.assertTrue(required <= actual, required - actual)
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name='passage_fts'").fetchone()[0]
            self.assertIn("using fts5", sql.lower())
            self.assertIn("text", {row[1] for row in db.execute("PRAGMA table_info(passage_fts)")})

    def test_filing_metadata_and_both_pinned_digests(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing()
            corpus, _, _, db = self.make_loaded(folder, [spec])
            row = db.execute("""SELECT accession, ticker, form, filed, period_end, is_amendment,
                                sec_url, page_sha256, extraction_sha256 FROM filing""").fetchone()
            self.assertEqual(row, (
                ACC1, "NVDA", "10-K", "2026-02-25", "2026-01-25", 0, spec["sec_url"],
                hashlib.sha256(spec["page"]).hexdigest(),
                hashlib.sha256((corpus.extractions / f"{ACC1}.json").read_bytes()).hexdigest(),
            ))

    def test_rebuild_is_the_exact_parsed_input_and_has_the_pinned_reading_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing()
            corpus, _, _, db = self.make_loaded(folder, [spec])
            rebuilt = store.rebuild(db, ACC1)
            parsed = json.loads((corpus.extractions / f"{ACC1}.json").read_text())
            self.assertEqual(rebuilt, spec["extraction"])
            self.assertEqual(rebuilt, parsed)
            pin = ce.parse_pins(corpus.pins.read_text())[ACC1]
            self.assertEqual(pt.digest(ce.canonical_extraction(rebuilt)), pin["reading_sha256"])

    def test_block_boundaries_empty_row_cell_order_and_every_figure_occurrence_survive(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing()
            _, _, _, db = self.make_loaded(folder, [spec])
            self.assertEqual(db.execute("SELECT ordinal, kind, text FROM block ORDER BY ordinal").fetchall(), [
                (0, "prose", LONG_PROSE),
                (1, "table", None),
                (2, "prose", "End of the exhibit."),
            ])
            self.assertEqual(db.execute("SELECT block, row FROM row ORDER BY block, row").fetchall(),
                             [(1, 0), (1, 1), (1, 2)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cell WHERE block=1 AND row=0").fetchone()[0], 0)
            self.assertEqual(db.execute("""SELECT block, row, position, colspan, rowspan, text
                                           FROM cell ORDER BY block, row, position""").fetchall(), [
                (1, 1, 0, 1, 1, "Metric"), (1, 1, 1, 1, 1, "Current"), (1, 1, 2, 1, 1, "Prior"),
                (1, 2, 0, 1, 1, "Revenue"), (1, 2, 1, 1, 1, "120"), (1, 2, 2, 1, 1, "100"),
            ])
            self.assertEqual(db.execute("""SELECT ordinal, block, row, position, name, unit_id, visible,
                                           value, skip, period_start, period_end, members
                                           FROM figure ORDER BY ordinal""").fetchall(), [
                (0, 1, 2, 1, "us-gaap:Revenues", "usd", 1, "120", None, "2025-01-27", "2026-01-25", "[]"),
                (1, 1, 2, 2, "us-gaap:Revenues", "usd", 1, "100", None, "2024-01-29", "2025-01-26", "[]"),
                (2, None, None, None, "us-gaap:HiddenFigure", "usd", 0, "7", None,
                 "2025-01-27", "2026-01-25", "[]"),
            ])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fact").fetchone()[0], 3)

    def test_canonical_equivalence_does_not_lose_original_prose_or_figure_order(self):
        def split_prose(extraction):
            text = extraction["blocks"][0]["text"]
            cut = text.index(" ", 100)
            extraction["blocks"][0:1] = [
                {"kind": "prose", "text": text[:cut], "figures": []},
                {"kind": "prose", "text": text[cut + 1:], "figures": []},
            ]

        for name, change in (("split prose", split_prose),
                             ("reversed figure list", lambda extraction: extraction["figures"].reverse())):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                extraction, page = make_extraction()
                change(extraction)
                corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
                out = Path(folder) / "store.sqlite"
                with corpus.patched():
                    store.load(corpus.extractions, out, [ACC1])
                db = store.open_store(out)
                self.addCleanup(db.close)
                self.assertEqual(store.rebuild(db, ACC1), extraction)

    def test_open_store_is_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            _, _, _, db = self.make_loaded(folder, [one_filing()])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM filing").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO meta VALUES ('write_probe', 'refused')")

    def test_allowlist_loads_only_named_accessions_from_the_whole_checked_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            first = make_filing(ACC1, values=("120",), filed="2025-02-26", period_end="2025-01-26")
            second = make_filing(ACC2, values=("220",), filed="2026-02-25", period_end="2026-01-25")
            _, _, report, db = self.make_loaded(folder, [first, second], [ACC2])
            self.assertEqual(db.execute("SELECT accession FROM filing").fetchall(), [(ACC2,)])
            for table in ("block", "row", "cell", "figure", "unit", "fact"):
                with self.subTest(table=table):
                    self.assertEqual({row[0] for row in db.execute(f"SELECT accession FROM {table}")}, {ACC2})
            self.assertEqual(store.rebuild(db, ACC2), second["extraction"])
            self.assertEqual(report["filings"], 1)


class LoadGateTests(StoreTestCase):
    def test_no_passing_run_refusals(self):
        changes = {
            "not completed": lambda run: run.update(status="crashed"),
            "not met": lambda run: run["summary"].update(met=False),
            "limited": lambda run: run.update(limit=1),
            "unchecked filing": lambda run: run["summary"].update(unchecked=1),
            "wrong extraction digest": lambda run: run.update(extractions_sha256="0" * 64),
            "no run log": None,
        }
        for name, change in changes.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                corpus = make_corpus(Path(folder), [one_filing()])
                if change is None:
                    (corpus.audit / "runs.jsonl").unlink()
                else:
                    run = copy.deepcopy(corpus.run)
                    change(run)
                    (corpus.audit / "runs.jsonl").write_text(json.dumps(run) + "\n")
                self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC1], "no_passing_run")

    def test_pins_changed_since_the_passing_run(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            corpus.pins.write_bytes(corpus.pins.read_bytes() + b"\n")
            entries = [json.loads(line) for line in corpus.pin_log.read_text().splitlines()]
            entries[-1]["table_sha256"] = hashlib.sha256(corpus.pins.read_bytes()).hexdigest()
            corpus.pin_log.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
            self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC1], "pins_changed")

    def test_allowlist_accession_outside_the_listing(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC2], "not_in_listing")

    def test_empty_allowlist(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            self.assert_refused(corpus, Path(folder) / "store.sqlite", [], "empty_allowlist")

    def test_page_changed_after_pinning(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing()
            corpus = make_corpus(Path(folder), [spec])
            (corpus.pages / f"{ACC1}.htm.gz").write_bytes(gzip.compress(spec["page"] + b" ", mtime=0))
            self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC1], "page_changed")

    def test_canonical_digest_mismatch_is_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            read_back = store.rebuild

            def tamper_value(db, accession):
                extraction = read_back(db, accession)
                extraction["figures"][0]["value"] = "999"
                return extraction

            with mock.patch.object(store, "rebuild", side_effect=tamper_value):
                self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC1], "digest_mismatch")

    def test_canonical_equivalence_does_not_hide_ordered_input_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            read_back = store.rebuild

            def tamper_boundaries(db, accession):
                extraction = read_back(db, accession)
                text = extraction["blocks"][0]["text"]
                cut = text.index(" ", 100)
                extraction["blocks"][0:1] = [
                    {"kind": "prose", "text": text[:cut], "figures": []},
                    {"kind": "prose", "text": text[cut + 1:], "figures": []},
                ]
                pin = ce.parse_pins(corpus.pins.read_text())[ACC1]
                if pt.digest(ce.canonical_extraction(extraction)) != pin["reading_sha256"]:
                    raise AssertionError("the injected boundary change must be canonically invisible")
                return extraction

            with mock.patch.object(store, "rebuild", side_effect=tamper_boundaries):
                self.assert_refused(corpus, Path(folder) / "store.sqlite", [ACC1], "order_mismatch")

    def test_refusal_does_not_replace_an_existing_store(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            out = Path(folder) / "store.sqlite"
            out.write_bytes(b"previous store bytes")
            with corpus.patched():
                with self.assertRaises(store.LoadRefused) as caught:
                    store.load(corpus.extractions, out, [])
            self.assertEqual(caught.exception.reason, "empty_allowlist")
            self.assertEqual(out.read_bytes(), b"previous store bytes")


class FactTests(StoreTestCase):
    def test_equal_figures_with_alias_unit_ids_group_and_fact_id_uses_resolved_unit(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing(values=("120", "120"), unit_ids=("usd", "same_usd"),
                              prior_values=(), hidden=False)
            _, _, _, db = self.make_loaded(folder, [spec])
            row = db.execute("""SELECT fact_id, accession, name, numerator, denominator, unit_label,
                                period_start, period_end, span, members, value, conflict FROM fact""").fetchone()
            numerator = [[ISO4217, "USD"]]
            identity = [ACC1, "us-gaap:Revenues", [], [numerator, []], "2025-01-27", "2026-01-25"]
            canonical = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            fact_id = "F-" + hashlib.sha256(canonical).hexdigest()[:16]
            self.assertEqual(row, (
                fact_id, ACC1, "us-gaap:Revenues", json.dumps(numerator, separators=(",", ":")), "[]", "USD",
                "2025-01-27", "2026-01-25", "year", "[]", "120", 0,
            ))
            self.assertEqual(db.execute("SELECT ordinal FROM fact_figure ORDER BY ordinal").fetchall(), [(0,), (1,)])
            self.assertEqual(db.execute("SELECT unit_id FROM figure ORDER BY ordinal").fetchall(),
                             [("usd",), ("same_usd",)])
            self.assertEqual(fact_id[:2], "F-")
            self.assertEqual(fact_id[2:], fact_id[2:].lower())
            self.assertEqual(len(fact_id), 18)

    def test_different_values_in_one_group_make_one_conflicting_fact(self):
        with tempfile.TemporaryDirectory() as folder:
            _, _, report, db = self.make_loaded(folder, [one_filing(
                values=("120", "121"), prior_values=(), hidden=False,
            )])
            self.assertEqual(db.execute("SELECT COUNT(*), MIN(conflict), MAX(conflict) FROM fact").fetchone(), (1, 1, 1))
            self.assertEqual(db.execute("SELECT ordinal FROM fact_figure ORDER BY ordinal").fetchall(), [(0,), (1,)])
            self.assertEqual(report["conflicts"], 1)

    def test_skip_no_context_missing_unit_and_conflicting_unit_make_no_fact(self):
        declarations = UNIT_DECLARATIONS + '''
<xbrli:unit id="clash"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="clash"><xbrli:measure>custom:USD</xbrli:measure></xbrli:unit>
'''
        body = '''
<ix:nonFraction name="test:ConflictUnit" contextRef="current" unitRef="clash">2</ix:nonFraction>
<ix:nonFraction name="test:Skipped" contextRef="current" unitRef="usd" x:nil="true">3</ix:nonFraction>
<ix:nonFraction name="test:NoContext" contextRef="unknown" unitRef="usd">4</ix:nonFraction>
<ix:nonFraction name="test:CustomUnit" contextRef="current" unitRef="customUSD">5</ix:nonFraction>
'''
        with tempfile.TemporaryDirectory() as folder:
            _, _, _, db = self.make_loaded(folder, [one_filing(
                values=("1",), unit_id="missing", name="test:MissingUnit", prior_values=(), hidden=False,
                declarations=declarations, extra_body=body,
            )])
            self.assertEqual(db.execute("SELECT name FROM fact ORDER BY name").fetchall(), [("test:CustomUnit",)])
            self.assertEqual(db.execute("SELECT name, value, skip FROM figure ORDER BY ordinal").fetchall(), [
                ("test:MissingUnit", "1", None), ("test:ConflictUnit", "2", None),
                ("test:Skipped", None, "nil"), ("test:NoContext", None, "no_context"),
                ("test:CustomUnit", "5", None),
            ])
            self.assertEqual(db.execute("SELECT conflict FROM unit WHERE unit_id='clash'").fetchone()[0], 1)

    def test_members_are_part_of_fact_identity_and_kept_as_canonical_json(self):
        context = '''<xbrli:context id="member"><xbrli:period><xbrli:startDate>2025-01-27</xbrli:startDate>
<xbrli:endDate>2026-01-25</xbrli:endDate></xbrli:period><xbrli:entity><xbrli:segment>
<xbrldi:explicitMember dimension="test:Axis">test:Member</xbrldi:explicitMember>
</xbrli:segment></xbrli:entity></xbrli:context>'''
        body = '''<ix:nonFraction name="us-gaap:Revenues" contextRef="member" unitRef="usd">120</ix:nonFraction>'''
        with tempfile.TemporaryDirectory() as folder:
            _, _, _, db = self.make_loaded(folder, [one_filing(
                prior_values=(), hidden=False, extra_header=context, extra_body=body,
            )])
            # SQLite orders text by code point, and '"' sorts before ']'.
            self.assertEqual(db.execute("SELECT members FROM fact ORDER BY members").fetchall(),
                             [('[["test:Axis","test:Member"]]',), ("[]",)])

    def test_span_rules_include_every_stated_boundary_and_instants(self):
        end = date(2026, 1, 25)
        cases = [("instant", None, "instant")] + [
            (days, days, expected) for days, expected in [
                (79, "other"), (80, "quarter"), (100, "quarter"), (101, "other"),
                (349, "other"), (350, "year"), (380, "year"), (381, "other"),
            ]
        ]
        headers, figures, expected = [], [], {}
        for label, days, span in cases:
            start = None if days is None else (end - timedelta(days=days)).isoformat()
            period = (f"<xbrli:instant>{end}</xbrli:instant>" if start is None else
                      f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>")
            headers.append(f'<xbrli:context id="c_{label}"><xbrli:period>{period}</xbrli:period></xbrli:context>')
            figures.append(f'<ix:nonFraction name="test:Span{label}" contextRef="c_{label}" unitRef="usd">1</ix:nonFraction>')
            expected[f"test:Span{label}"] = (start, end.isoformat(), span)
        with tempfile.TemporaryDirectory() as folder:
            _, _, _, db = self.make_loaded(folder, [one_filing(
                values=(), prior_values=(), hidden=False,
                extra_header="".join(headers), extra_body="".join(figures),
            )])
            actual = {name: (start, finish, span) for name, start, finish, span in db.execute(
                "SELECT name, period_start, period_end, span FROM fact")}
            self.assertEqual(actual, expected)


class LoadReportTests(StoreTestCase):
    def test_report_keys_counts_size_units_and_store_fingerprint(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus, out, report, db = self.make_loaded(folder, [one_filing()])
            self.assertEqual(set(report), {
                "filings", "rows", "seconds", "bytes", "filings_without_figures", "units", "conflicts", "store_sha256",
            })
            self.assertEqual(report["filings"], 1)
            self.assertEqual(report["bytes"], out.stat().st_size)
            self.assertIsInstance(report["seconds"], (int, float))
            self.assertGreaterEqual(report["seconds"], 0)
            self.assertEqual(report["conflicts"], 0)
            self.assertEqual(report["units"], {ACC1: {
                "usd": "USD", "same_usd": "USD", "U_MS_USD": "USD",
                "USD_per_share": "USD/shares", "customUSD": "USD",
            }})
            for table in CORE_TABLES:
                with self.subTest(table=table):
                    self.assertEqual(report["rows"][table],
                                     db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            expected = hashlib.sha256(out.read_bytes()).hexdigest()
            self.assertEqual(store.fingerprint(out), expected)
            self.assertEqual(report["store_sha256"], expected)


class LateRefusalTests(StoreTestCase):
    """L8: the store is built as a new file and renamed into place, so a refusal that comes
    after file work has begun leaves an existing store exactly as it was."""

    PREVIOUS = b"previous store bytes \x00\x01 kept byte for byte"

    def refuse_with_existing_store(self, corpus, out, reason):
        out.write_bytes(self.PREVIOUS)
        with corpus.patched():
            with self.assertRaises(store.LoadRefused) as caught:
                store.load(corpus.extractions, out, [ACC1])
        self.assertEqual(caught.exception.reason, reason)
        self.assertTrue(out.is_file())
        self.assertEqual(out.read_bytes(), self.PREVIOUS)

    def test_existing_store_survives_page_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing()
            corpus = make_corpus(Path(folder), [spec])
            (corpus.pages / f"{ACC1}.htm.gz").write_bytes(gzip.compress(spec["page"] + b" ", mtime=0))
            self.refuse_with_existing_store(corpus, Path(folder) / "store.sqlite", "page_changed")

    def test_existing_store_survives_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            read_back = store.rebuild

            def tamper_value(db, accession):
                extraction = read_back(db, accession)
                extraction["figures"][0]["value"] = "999"
                return extraction

            with mock.patch.object(store, "rebuild", side_effect=tamper_value):
                self.refuse_with_existing_store(corpus, Path(folder) / "store.sqlite", "digest_mismatch")

    def test_existing_store_survives_order_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            read_back = store.rebuild

            def tamper_boundaries(db, accession):
                extraction = read_back(db, accession)
                text = extraction["blocks"][0]["text"]
                cut = text.index(" ", 100)
                extraction["blocks"][0:1] = [
                    {"kind": "prose", "text": text[:cut], "figures": []},
                    {"kind": "prose", "text": text[cut + 1:], "figures": []},
                ]
                return extraction

            with mock.patch.object(store, "rebuild", side_effect=tamper_boundaries):
                self.refuse_with_existing_store(corpus, Path(folder) / "store.sqlite", "order_mismatch")

    def test_a_successful_load_replaces_an_existing_store(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [one_filing()])
            out = Path(folder) / "store.sqlite"
            out.write_bytes(self.PREVIOUS)
            with corpus.patched():
                report = store.load(corpus.extractions, out, [ACC1])
            self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), report["store_sha256"])
            db = store.open_store(out)
            self.addCleanup(db.close)
            self.assertEqual(db.execute("SELECT accession FROM filing").fetchall(), [(ACC1,)])


class TrustedBytesTests(StoreTestCase):
    """L1 and section 3.3: every file the listing selects is read exactly once, those bytes go
    to the shared Listing, and the allowlisted ones are the bytes that are parsed."""

    def two_filings(self):
        first = make_filing(ACC1, values=("120",), filed="2025-02-26")
        second = make_filing(ACC2, values=("220",), filed="2026-02-25")
        return [first, second]

    def test_each_extraction_file_is_opened_exactly_once(self):
        import builtins
        import io

        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), self.two_filings())
            out = Path(folder) / "store.sqlite"
            real_open = io.open
            opened = []

            def counting_open(file, *args, **kwargs):
                try:
                    path = Path(file).resolve()
                except TypeError:
                    path = None
                if path is not None and path.parent == corpus.extractions.resolve():
                    opened.append(path.name)
                return real_open(file, *args, **kwargs)

            with corpus.patched(), mock.patch.object(io, "open", counting_open), \
                    mock.patch.object(builtins, "open", counting_open):
                store.load(corpus.extractions, out, [ACC2])
            self.assertEqual(sorted(opened), [f"{ACC1}.json", f"{ACC2}.json"])

    def test_the_loader_parses_the_bytes_it_gave_to_the_shared_listing(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = self.two_filings()
            corpus = make_corpus(Path(folder), specs)
            out = Path(folder) / "store.sqlite"
            real_add = ce.Listing.add
            added = []

            def recording_add(listing, accession, raw):
                added.append((accession, bytes(raw)))
                return real_add(listing, accession, raw)

            on_disk = {spec["accession"]: (corpus.extractions / f"{spec['accession']}.json").read_bytes()
                       for spec in specs}
            # The file changes as soon as the listing has its bytes: a loader that opens it a
            # second time to parse it would load figures the checker never saw.
            other_extraction, _ = make_extraction(values=("999",))

            def add_then_change(listing, accession, raw):
                recording_add(listing, accession, raw)
                if accession == ACC2:
                    (corpus.extractions / f"{ACC2}.json").write_bytes(
                        json.dumps(other_extraction, sort_keys=True, ensure_ascii=False,
                                   separators=(",", ":")).encode() + b"\n")

            with corpus.patched(), mock.patch.object(ce.Listing, "add", add_then_change):
                store.load(corpus.extractions, out, [ACC2])
            # The listing covers the whole checked folder, in the checker's order, not the allowlist.
            self.assertEqual(added, [(ACC1, on_disk[ACC1]), (ACC2, on_disk[ACC2])])
            db = store.open_store(out)
            self.addCleanup(db.close)
            self.assertEqual(db.execute("SELECT extraction_sha256 FROM filing").fetchall(),
                             [(hashlib.sha256(on_disk[ACC2]).hexdigest(),)])
            self.assertEqual(store.rebuild(db, ACC2), json.loads(on_disk[ACC2]))
            self.assertEqual(db.execute("SELECT value FROM figure WHERE ordinal=0").fetchone(), ("220",))

    def test_the_listing_digest_is_the_one_the_passing_run_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), self.two_filings())
            with corpus.patched():
                accessions, pages = ce.expected_accessions()
                listing = ce.Listing()
                for accession in accessions:
                    listing.add(accession, (corpus.extractions / f"{accession}.json").read_bytes())
            self.assertEqual(accessions, [ACC1, ACC2])
            self.assertEqual(set(pages), {ACC1, ACC2})
            self.assertEqual(listing.hexdigest(), corpus.run["extractions_sha256"])

    def test_a_passing_run_followed_by_other_runs_still_admits_the_load(self):
        later = {
            "a limited run": lambda run: run.update(limit=1),
            "a failed run": lambda run: run["summary"].update(met=False),
            "a crashed run": lambda run: run.update(status="crashed"),
            "a run over another folder": lambda run: run.update(extractions_sha256="0" * 64),
        }
        for name, change in later.items():
            with self.subTest(later=name), tempfile.TemporaryDirectory() as folder:
                corpus = make_corpus(Path(folder), [one_filing()])
                other = copy.deepcopy(corpus.run)
                change(other)
                with (corpus.audit / "runs.jsonl").open("a") as log:
                    log.write(json.dumps(other) + "\n")
                out = Path(folder) / "store.sqlite"
                with corpus.patched():
                    report = store.load(corpus.extractions, out, [ACC1])
                self.assertEqual(report["filings"], 1)


class RebuildFromRowsTests(StoreTestCase):
    """Section 3.3: rebuild returns the extraction "from rows alone"."""

    def writable(self, out):
        db = sqlite3.connect(out)
        self.addCleanup(db.close)
        return db

    def test_rebuild_follows_a_changed_row(self):
        changes = [
            ("prose text", "UPDATE block SET text='changed prose' WHERE ordinal=0",
             lambda extraction: extraction["blocks"][0].update(text="changed prose")),
            ("cell text", "UPDATE cell SET text='changed cell' WHERE block=1 AND row=2 AND position=0",
             lambda extraction: extraction["blocks"][1]["rows"][2][0].update(text="changed cell")),
            ("cell span", "UPDATE cell SET colspan=3 WHERE block=1 AND row=1 AND position=2",
             lambda extraction: extraction["blocks"][1]["rows"][1][2].update(colspan=3)),
            ("figure value", "UPDATE figure SET value='999' WHERE ordinal=1",
             lambda extraction: extraction["figures"][1].update(value="999")),
            ("figure name", "UPDATE figure SET name='test:Renamed' WHERE ordinal=0",
             lambda extraction: extraction["figures"][0].update(name="test:Renamed")),
            ("figure moved out of its cell",
             "UPDATE figure SET block=NULL, row=NULL, position=NULL WHERE ordinal=1",
             lambda extraction: extraction["blocks"][1]["rows"][2][2].update(figures=[])),
        ]
        for name, statement, expected_change in changes:
            with self.subTest(change=name), tempfile.TemporaryDirectory() as folder:
                spec = one_filing()
                _, out, _, _ = self.make_loaded(folder, [spec])
                db = self.writable(out)
                self.assertEqual(db.execute(statement).rowcount, 1)
                db.commit()
                expected = copy.deepcopy(spec["extraction"])
                expected_change(expected)
                self.assertEqual(store.rebuild(db, ACC1), expected)

    def test_the_order_of_a_cells_figure_list_is_kept_in_list_position(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing(values=("120", "121"), prior_values=(), hidden=False)
            self.assertEqual(spec["extraction"]["blocks"][1]["rows"][2][1]["figures"], [0, 1])
            _, out, _, _ = self.make_loaded(folder, [spec])
            db = self.writable(out)
            self.assertEqual(db.execute(
                "SELECT ordinal, list_position FROM figure ORDER BY ordinal").fetchall(), [(0, 0), (1, 1)])
            db.execute("UPDATE figure SET list_position = 1 - list_position")
            db.commit()
            rebuilt = store.rebuild(db, ACC1)
            self.assertEqual(rebuilt["blocks"][1]["rows"][2][1]["figures"], [1, 0])
            # The extraction's own figure array keeps its order.
            self.assertEqual([figure["ordinal"] for figure in rebuilt["figures"]], [0, 1])


class ContributorAndReportTests(StoreTestCase):
    def test_fact_figure_ties_each_ordinal_to_its_own_fact(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = one_filing(values=("120", "120"), prior_values=("100",), hidden=False)
            _, _, _, db = self.make_loaded(folder, [spec])

            def fact_id(start, end):
                identity = [ACC1, "us-gaap:Revenues", [], [[[ISO4217, "USD"]], []], start, end]
                raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
                return "F-" + hashlib.sha256(raw).hexdigest()[:16]

            current, prior = fact_id("2025-01-27", "2026-01-25"), fact_id("2024-01-29", "2025-01-26")
            self.assertEqual(db.execute("SELECT fact_id, ordinal FROM fact_figure ORDER BY ordinal").fetchall(),
                             [(current, 0), (current, 1), (prior, 2)])
            self.assertEqual(db.execute("SELECT fact_id, value FROM fact ORDER BY period_end").fetchall(),
                             [(prior, "100"), (current, "120")])

    def test_report_names_the_filing_that_has_no_figures(self):
        with tempfile.TemporaryDirectory() as folder:
            without = make_filing(ACC1, values=(), prior_values=(), hidden=False, filed="2025-02-26")
            with_figures = make_filing(ACC2, values=("220",))
            self.assertEqual(without["extraction"]["figures"], [])
            _, _, report, _ = self.make_loaded(folder, [without, with_figures], [ACC1, ACC2])
            # The design names the field, not its form: the accessions, or their number.
            self.assertIn(report["filings_without_figures"], ([ACC1], 1))
        with tempfile.TemporaryDirectory() as folder:
            _, _, report, _ = self.make_loaded(folder, [one_filing()])
            self.assertIn(report["filings_without_figures"], ([], 0))
            self.assertIsNot(report["filings_without_figures"], False)

    def test_meta_holds_the_digests_the_load_was_proved_against(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus, _, _, db = self.make_loaded(folder, [one_filing()])
            meta = dict(db.execute("SELECT key, value FROM meta"))
            # Store version, extraction folder digest, pins digest, created (section 3.3).
            self.assertGreaterEqual(len(meta), 4)
            self.assertIn(corpus.run["extractions_sha256"], meta.values())
            self.assertIn(corpus.pins_sha256, meta.values())
            self.assertTrue(all(isinstance(value, str) and value for value in meta.values()), meta)


if __name__ == "__main__":
    unittest.main()
