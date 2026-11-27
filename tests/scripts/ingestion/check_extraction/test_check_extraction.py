import copy
import gzip
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import check_extraction as ce  # noqa: E402
import page_truth as pt  # noqa: E402

CONTEXTS = {"now": ("2023-07-31", "2023-10-29"), "then": ("2022-08-01", "2022-10-30")}
HEADER = "<ix:header>" + "".join(
    f'<xbrli:context id="{k}"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="axis">member</xbrldi:explicitMember>'
    f'</xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>{s}</xbrli:startDate>'
    f'<xbrli:endDate>{e}</xbrli:endDate></xbrli:period></xbrli:context>' for k, (s, e) in CONTEXTS.items()) + "</ix:header>"


def fig(text, context, **attrs):
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<ix:nonFraction name="us-gaap:Revenues" contextRef="{context}" unitRef="usd" scale="6"{extra}>{text}</ix:nonFraction>'


# A table as filings write them: a label column, a spacer, and for each period
# a currency-sign cell and a value cell under a two-column header.
PAGE = (f"<html><body>{HEADER}<p>Results of operations, down {fig('3', 'now', sign='-')} points.</p><table>"
        "<tr><td colspan='2'></td><td colspan='2'>2023</td><td colspan='2'>2022</td></tr>"
        f"<tr><td>Revenue</td><td></td><td>$</td><td>{fig('18,120', 'now')}</td><td>$</td><td>{fig('5,931', 'then')}</td></tr>"
        f"<tr><td>Cost</td><td></td><td>$</td><td>{fig('4,720', 'now')}</td><td>$</td><td>{fig('2,754', 'then')}</td></tr>"
        f"</table><p>Hidden: <span style='display:none'>{fig('n/a', 'now')}</span>none.</p></body></html>")
# Ordinals: 0 in prose; 1, 2 revenue; 3, 4 cost; 5 hidden and unparsable.


def faithful(markup=PAGE):
    """An extraction that repeats the page reader's own reading, to be broken by each test."""
    truth = pt.read_page(markup)
    blocks = []
    for b in truth.blocks:
        if b.kind == "prose":
            blocks.append({"kind": "prose", "text": " ".join(b.words), "figures": list(b.figures)})
        else:
            blocks.append({"kind": "table", "rows": [
                [{"text": " ".join(c.words), "colspan": c.colspan, "rowspan": c.rowspan, "figures": list(c.figures)}
                 for c in row] for row in b.rows]})
    figures = [{"ordinal": f.ordinal, "name": f.name, "unit": f.unit_ref, "visible": f.visible,
                "value": None if f.value is None else str(f.value), "skip": f.skip,
                "period_start": f.context.period_start, "period_end": f.context.period_end,
                "members": [list(m) for m in f.context.members]} for f in truth.figures]
    return {"blocks": blocks, "figures": figures}


def broken(change):
    e = faithful()
    change(e)
    return ce.check(PAGE, e)


def table_of(e):
    return e["blocks"][1]


class Faithful(unittest.TestCase):
    def test_a_faithful_extraction_passes_every_check(self):
        r = ce.check(PAGE, faithful())
        self.assertTrue(r["structure"]["pass"])
        self.assertTrue(r["figures"]["pass"])
        self.assertEqual({k: r["structure"][k] for k in ("page_blocks", "page_tables", "page_rows", "page_cells", "page_words")},
                         {"page_blocks": 3, "page_tables": 1, "page_rows": 3, "page_cells": 15, "page_words": 20})

    def test_the_fixture_has_the_figures_the_tests_assume(self):
        truth = pt.read_page(PAGE)
        self.assertEqual([(f.ordinal, f.visible, f.skip) for f in truth.figures],
                         [(0, True, None), (1, True, None), (2, True, None), (3, True, None), (4, True, None), (5, False, "unparsable")])
        self.assertEqual(truth.figures[0].value, -3000000)

    def test_where_paragraphs_break_does_not_matter(self):
        def split(e):
            e["blocks"][0:1] = [{"kind": "prose", "text": "Results of", "figures": []},
                                {"kind": "prose", "text": "operations, down 3 points.", "figures": [0]}]
        self.assertTrue(broken(split)["structure"]["pass"])


class Structure(unittest.TestCase):
    def difference(self, change):
        r = broken(change)["structure"]
        self.assertFalse(r["pass"])
        return r["difference"]

    def test_a_dropped_word_fails_and_shows_where(self):
        d = self.difference(lambda e: e["blocks"][0].update(text="Results operations, down 3 points."))
        self.assertEqual((d["block"], d["what"], d["word"]), (0, "words", 1))

    def test_an_added_word_fails(self):
        self.difference(lambda e: e["blocks"][0].update(text="Results of operations, down 3 points. More"))

    def test_words_run_together_fail(self):
        self.difference(lambda e: e["blocks"][0].update(text="Resultsof operations, down 3 points."))

    def test_a_word_broken_in_two_fails(self):
        self.difference(lambda e: e["blocks"][0].update(text="Res ults of operations, down 3 points."))

    def test_a_changed_letter_case_or_punctuation_mark_fails(self):
        self.difference(lambda e: e["blocks"][0].update(text="results of operations, down 3 points."))
        self.difference(lambda e: e["blocks"][0].update(text="Results of operations down 3 points."))

    def test_two_cells_run_into_one_fail(self):
        def merge(e):
            row = table_of(e)["rows"][1]
            row[2]["text"], row[3]["text"] = "$ 18,120", ""
        d = self.difference(merge)
        self.assertEqual((d["block"], d["row"], d["cell"], d["what"]), (1, 1, 2, "words"))

    def test_a_missing_cell_fails(self):
        self.assertEqual(self.difference(lambda e: table_of(e)["rows"][1].pop(1))["what"], "cell count")

    def test_a_missing_row_fails(self):
        self.assertEqual(self.difference(lambda e: table_of(e)["rows"].pop(0))["what"], "row count")

    def test_a_wrong_span_fails(self):
        self.assertEqual(self.difference(lambda e: table_of(e)["rows"][0][1].update(colspan=1))["what"], "colspan")
        self.assertEqual(self.difference(lambda e: table_of(e)["rows"][0][1].update(rowspan=2))["what"], "rowspan")

    def test_a_figure_ordinal_left_out_of_its_cell_fails(self):
        self.assertEqual(self.difference(lambda e: table_of(e)["rows"][1][3].update(figures=[]))["what"], "figures")

    def test_figure_ordinals_swapped_between_cells_fail(self):
        def swap(e):
            rows = table_of(e)["rows"]
            rows[1][3]["figures"], rows[2][3]["figures"] = [3], [1]
        self.assertEqual(self.difference(swap)["what"], "figures")

    def test_a_figure_ordinal_left_out_of_prose_fails(self):
        self.assertEqual(self.difference(lambda e: e["blocks"][0].update(figures=[]))["what"], "figures in prose")

    def test_a_table_written_as_prose_fails(self):
        def flatten(e):
            e["blocks"][1] = {"kind": "prose", "text": "2023 2022 Revenue $ 18,120 $ 5,931 Cost $ 4,720 $ 2,754", "figures": [1, 2, 3, 4]}
        self.difference(flatten)

    def test_a_block_missing_from_the_end_fails(self):
        self.assertEqual(self.difference(lambda e: e["blocks"].pop())["what"], "block count")

    def test_a_prose_run_cut_short_fails(self):
        d = self.difference(lambda e: e["blocks"][0].update(text="Results of operations,"))
        self.assertEqual((d["what"], d["word"]), ("words", 3))

    def test_an_extra_block_at_the_end_fails(self):
        self.assertEqual(self.difference(lambda e: e["blocks"].append({"kind": "table", "rows": []}))["what"], "block count")
        self.assertEqual(self.difference(lambda e: e["blocks"].append({"kind": "prose", "text": "more", "figures": []}))["what"], "words")

    def test_hidden_text_put_in_a_block_fails(self):
        self.difference(lambda e: e["blocks"][2].update(text="Hidden: n/a none."))


class Figures(unittest.TestCase):
    def figures(self, change):
        r = broken(lambda e: change(e["figures"]))["figures"]
        self.assertFalse(r["pass"])
        return r

    def test_a_missing_figure_fails(self):
        self.assertEqual(self.figures(lambda f: f.pop(1))["missing"], [1])

    def test_an_invented_figure_fails(self):
        self.assertEqual(self.figures(lambda f: f.append(dict(f[0], ordinal=99)))["extra"], [99])

    def test_each_wrong_field_fails(self):
        for field, value in (("value", "18120000"), ("value", "3000000"), ("value", "lots"), ("value", None),
                             ("name", "us-gaap:Cost"), ("unit", "shares"), ("visible", False), ("skip", "nil"),
                             ("period_start", "2023-01-30"), ("period_end", "2023-10-30"), ("members", [])):
            with self.subTest(field=field, value=value):
                self.assertEqual(self.figures(lambda f: f[0].update({field: value}))["different"], [0])

    def test_a_value_given_for_a_figure_the_page_cannot_read_fails(self):
        self.assertEqual(self.figures(lambda f: f[5].update(value="0"))["different"], [5])

    def test_the_order_of_members_does_not_matter_but_their_content_does(self):
        truth_like = faithful()
        truth_like["figures"][0]["members"] = [["z", "last"], ["a", "first"]]
        page = PAGE.replace('<xbrldi:explicitMember dimension="axis">member</xbrldi:explicitMember>',
                            '<xbrldi:explicitMember dimension="a">first</xbrldi:explicitMember>'
                            '<xbrldi:explicitMember dimension="z">last</xbrldi:explicitMember>')
        e = faithful(page)
        for f in e["figures"]:
            f["members"].reverse()
        self.assertTrue(ce.check(page, e)["figures"]["pass"])
        e["figures"][0]["members"][0][1] = "other"
        self.assertEqual(ce.check(page, e)["figures"]["different"], [0])

    def test_a_number_too_long_to_read_fails_and_does_not_raise(self):
        self.assertEqual(self.figures(lambda f: f[0].update(value="9" * 6000))["different"], [0])
        self.assertEqual(self.figures(lambda f: f[0].update(value=10 ** 5000))["different"], [0])

    def test_a_different_reason_for_no_value_fails(self):
        self.assertEqual(self.figures(lambda f: f[5].update(skip="nil"))["different"], [5])

    def test_figures_without_a_value_are_reported_by_reason(self):
        self.assertEqual(ce.check(PAGE, faithful())["figures"]["page_without_value"], {"unparsable": 1})


class PlainTable(unittest.TestCase):
    """A table with no tagged figure is held to the same structure check."""
    PAGE = ("<html><body><table><tr><th>Location</th><td></td><td>Square feet</td></tr>"
            "<tr><td rowspan='2'>Santa Clara</td><td></td><td>1,000</td></tr><tr><td></td><td>2,000</td></tr>"
            "<tr><td colspan='3'>All properties are owned.</td></tr></table></body></html>")

    def test_a_faithful_copy_passes(self):
        self.assertTrue(ce.check(self.PAGE, faithful(self.PAGE))["structure"]["pass"])

    def test_a_value_moved_to_another_cell_fails(self):
        e = faithful(self.PAGE)
        row = e["blocks"][0]["rows"][1]
        row[1]["text"], row[2]["text"] = row[2]["text"], row[1]["text"]
        d = ce.check(self.PAGE, e)["structure"]["difference"]
        self.assertEqual((d["row"], d["cell"], d["what"]), (1, 1, "words"))

    def test_a_dropped_empty_cell_fails(self):
        e = faithful(self.PAGE)
        del e["blocks"][0]["rows"][2][0]
        self.assertEqual(ce.check(self.PAGE, e)["structure"]["difference"]["what"], "cell count")

    def test_a_lost_row_span_fails(self):
        e = faithful(self.PAGE)
        e["blocks"][0]["rows"][1][0]["rowspan"] = 1
        self.assertEqual(ce.check(self.PAGE, e)["structure"]["difference"]["what"], "rowspan")


class Malformed(unittest.TestCase):
    def test_a_malformed_extraction_fails_every_check_and_does_not_raise(self):
        changes = [lambda e: e.pop("blocks"), lambda e: e.pop("figures"), lambda e: e["figures"][0].pop("value"),
                   lambda e: e["figures"][0].pop("members"), lambda e: e["figures"].append(dict(e["figures"][0])),
                   lambda e: e["blocks"][0].update(text=None), lambda e: e["blocks"][0].update(kind="note"),
                   lambda e: table_of(e)["rows"][0][0].update(colspan="2"), lambda e: table_of(e)["rows"][1][3].update(figures=["1"]),
                   lambda e: e.update(blocks="none")]
        for i, change in enumerate(changes):
            with self.subTest(change=i):
                r = broken(change)
                self.assertFalse(r["structure"]["pass"])
                self.assertFalse(r["figures"]["pass"])
                self.assertEqual(r["structure"]["page_tables"], 1)
                self.assertIn("malformed", r["structure"]["difference"]["what"])


class Summary(unittest.TestCase):
    good = staticmethod(lambda: ce.check(PAGE, faithful()))

    def test_all_filings_passing_meets_the_marks(self):
        s = ce.summarise({"a": self.good(), "b": self.good()}, unchecked=0)
        self.assertTrue(s["met"])
        self.assertEqual((s["structure_pass"], s["figures_pass"], s["page_tables"], s["page_rows"], s["page_cells"], s["page_words"]),
                         (2, 2, 2, 6, 30, 40))
        self.assertEqual((s["figures_on_pages"], s["figures_without_value"]), (12, {"unparsable": 2}))

    def test_one_failing_filing_among_many_misses_the_marks(self):
        failures = {"structure": lambda e: e["blocks"][0].update(text="wrong"),
                    "figures": lambda e: e["figures"][0].update(value="1"),
                    "table": lambda e: table_of(e)["rows"][1][3].update(text="18,121")}
        for name, change in failures.items():
            with self.subTest(failure=name):
                results = {str(i): self.good() for i in range(1000)} | {"bad": broken(change)}
                self.assertFalse(ce.summarise(results, unchecked=0)["met"])

    def test_a_partial_run_never_meets_the_marks(self):
        self.assertFalse(ce.summarise({"a": self.good()}, unchecked=1)["met"])

    def test_no_filings_is_not_a_pass(self):
        self.assertFalse(ce.summarise({}, unchecked=0)["met"])

    def test_pages_with_no_tagged_figure_are_not_a_pass(self):
        page = "<html><body><p>Only prose.</p></body></html>"
        r = ce.check(page, {"blocks": [{"kind": "prose", "text": "Only prose.", "figures": []}], "figures": []})
        self.assertTrue(r["structure"]["pass"] and r["figures"]["pass"])
        self.assertFalse(ce.summarise({"a": r}, unchecked=0)["met"])

    def test_empty_pages_are_not_a_pass(self):
        r = ce.check("<html><body></body></html>", {"blocks": [], "figures": []})
        self.assertTrue(r["structure"]["pass"])
        self.assertFalse(ce.summarise({"a": r}, unchecked=0)["met"])


class Main(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        db = sqlite3.connect(self.root / "catalog.sqlite")
        db.execute("CREATE TABLE filings (accession TEXT, form TEXT)")
        db.execute("CREATE TABLE documents (accession TEXT, filename TEXT, is_main INT, status TEXT, raw_path TEXT)")
        (self.root / "out").mkdir()
        for name in ("a", "b"):
            (self.root / f"{name}.htm.gz").write_bytes(gzip.compress(PAGE.encode()))
            db.execute("INSERT INTO filings VALUES (?, '10-Q')", (name,))
            db.execute("INSERT INTO documents VALUES (?, 'x.htm', 1, 'fetched', ?)", (name, f"{name}.htm.gz"))
        db.commit()
        db.close()

    def write(self, name, extraction):
        (self.root / "out" / f"{name}.json").write_text(json.dumps(extraction) if isinstance(extraction, dict) else extraction)

    def run_main(self, *extra):
        argv = ["check_extraction.py", "--extractions", str(self.root / "out"), *extra]
        with mock.patch.multiple(ce, ROOT=self.root, CATALOG=self.root / "catalog.sqlite", REPORTS=self.root / "reports",
                                 AUDIT=self.root / "audit"), \
                mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            code = ce.main()
        reports = sorted((self.root / "reports").glob("*.json"))
        return code, json.loads(reports[-1].read_text()) if reports else None

    def test_every_filing_passing_exits_zero(self):
        self.write("a", faithful())
        self.write("b", faithful())
        code, report = self.run_main()
        self.assertEqual((code, report["summary"]["met"], report["summary"]["filings"]), (0, True, 2))

    def test_a_failing_filing_exits_one(self):
        self.write("a", faithful())
        bad = faithful()
        bad["figures"][0]["value"] = "1"
        self.write("b", bad)
        self.assertEqual(self.run_main()[0], 1)

    def test_an_absent_extraction_exits_one_and_the_report_says_not_met(self):
        self.write("a", faithful())
        code, report = self.run_main()
        self.assertEqual((code, report["summary"]["met"], report["summary"]["unchecked"], report["absent"]), (1, False, 1, ["b"]))

    def test_a_limited_run_exits_one_and_records_the_limit(self):
        self.write("a", faithful())
        self.write("b", faithful())
        code, report = self.run_main("--limit", "1")
        self.assertEqual((code, report["summary"]["met"], report["summary"]["limit"], report["summary"]["unchecked"]), (1, False, 1, 1))

    def test_a_file_that_is_not_json_fails_that_filing(self):
        self.write("a", faithful())
        self.write("b", "{not json")
        code, report = self.run_main()
        self.assertEqual((code, report["summary"]["structure_pass"]), (1, 1))

    def audit(self):
        runs = [json.loads(line) for line in (self.root / "audit" / "runs.jsonl").read_text().splitlines()]
        failures = [json.loads(line) for line in (self.root / "audit" / runs[-1]["run"] / "failures.jsonl").read_text().splitlines()]
        return runs, failures

    def test_every_failure_is_logged_with_its_filing_check_and_place(self):
        bad = faithful()
        bad["figures"][0]["value"] = "1"
        bad["blocks"][1]["rows"][1][0]["text"] = "Sales"
        self.write("a", bad)
        self.run_main()
        runs, failures = self.audit()
        self.assertEqual((runs[-1]["failures_logged"], runs[-1]["summary"]["met"]), (3, False))
        self.assertEqual({(f["accession"], f["check"], f.get("what")) for f in failures},
                         {("a", "structure", "words"), ("a", "figures", "different"), ("b", "absent", "no extraction file")})
        structure = next(f for f in failures if f["check"] == "structure")
        self.assertEqual((structure["block"], structure["row"], structure["cell"], structure["page"], structure["extracted"]),
                         (1, 1, 0, ["Revenue"], ["Sales"]))
        self.assertEqual(next(f for f in failures if f["what"] == "different")["ordinal"], 0)

    def test_a_clean_run_logs_the_run_and_no_failures(self):
        self.write("a", faithful())
        self.write("b", faithful())
        self.run_main()
        runs, failures = self.audit()
        self.assertEqual((len(runs), runs[0]["failures_logged"], runs[0]["summary"]["met"], failures), (1, 0, True, []))

    def test_each_run_adds_a_line_to_the_run_log(self):
        self.write("a", faithful())
        self.run_main()
        later = ce.datetime(2030, 1, 1, tzinfo=ce.UTC)
        with mock.patch.object(ce, "datetime") as clock:      # a later run must not overwrite the first
            clock.now.return_value = later
            self.run_main()
        self.assertEqual(len(self.audit()[0]), 2)

    def test_nothing_to_check_exits_two(self):
        self.assertEqual(self.run_main()[0], 2)


if __name__ == "__main__":
    unittest.main()
