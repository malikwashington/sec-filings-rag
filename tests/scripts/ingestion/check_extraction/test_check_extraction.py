import gzip
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import check_extraction as ce  # noqa: E402
import run_tests  # noqa: E402
import page_truth as pt  # noqa: E402

CONTEXTS = {"now": ("2023-07-31", "2023-10-29"), "then": ("2022-08-01", "2022-10-30")}
HEADER = "<ix:header>" + "".join(
    f'<xbrli:context id="{k}"><xbrli:entity><xbrli:segment>'
    '<xbrldi:explicitMember dimension="a">first</xbrldi:explicitMember>'
    '<xbrldi:explicitMember dimension="z">last</xbrldi:explicitMember>'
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
        f"<tr><td rowspan='1'>Cost</td><td></td><td>$</td><td>{fig('4,720', 'now')}</td><td>$</td><td>{fig('2,754', 'then')}</td></tr>"
        f"</table><p>Hidden: <span style='display:none'>{fig('n/a', 'now')}</span>none.</p></body></html>").encode()
# Ordinals: 0 in prose; 1, 2 revenue; 3, 4 cost; 5 hidden and unparsable.


def faithful(page=PAGE):
    """An extraction that repeats the page reader's own reading, to be broken by each test."""
    form = ce.reading_of(page)
    blocks = []
    for b in form["blocks"]:
        if b["kind"] == "prose":
            blocks.append({"kind": "prose", "text": " ".join(b["words"]), "figures": list(b["figures"])})
        else:
            blocks.append({"kind": "table", "rows": [
                [{"text": " ".join(c["words"]), "colspan": c["colspan"], "rowspan": c["rowspan"], "figures": list(c["figures"])}
                 for c in row] for row in b["rows"]]})
    return {"blocks": blocks, "figures": [dict(f, members=[list(m) for m in f["members"]]) for f in form["figures"]]}


PIN = ce.pin_row("a", PAGE)


def check(change=lambda e: None, page=PAGE, pin=PIN):
    e = faithful()
    change(e)
    return ce.check_filing(pin, page, e)


def table_of(e):
    return e["blocks"][1]


def paths(result):
    return [d["path"] for d in result["differences"]]


class Passing(unittest.TestCase):
    def test_a_faithful_extraction_has_the_pinned_digest(self):
        r = check()
        self.assertEqual((r["pass"], r["differences"]), (True, []))
        self.assertEqual(r["extracted"], PIN["reading_sha256"])

    def test_the_fixture_has_the_figures_the_tests_assume(self):
        figures = ce.reading_of(PAGE)["figures"]
        self.assertEqual([(f["ordinal"], f["visible"], f["value"], f["skip"]) for f in figures],
                         [(0, True, "-3000000", None), (1, True, "18120000000", None), (2, True, "5931000000", None),
                          (3, True, "4720000000", None), (4, True, "2754000000", None), (5, False, None, "unparsable")])
        self.assertEqual(figures[0]["members"], [["a", "first"], ["z", "last"]])

    def test_what_cannot_matter_is_forgiven(self):
        def split_paragraph(e):
            e["blocks"][0:1] = [{"kind": "prose", "text": "Results of", "figures": []},
                                {"kind": "prose", "text": "operations,  down\n3 points.", "figures": [0]}]
        forgiven = {
            "paragraph breaks and spacing": split_paragraph,
            "order of members": lambda e: [f["members"].reverse() for f in e["figures"]],
            "order of the figures list": lambda e: e["figures"].reverse(),
            "spelling of a number": lambda e: e["figures"][1].update(value="1.8120E+10") or e["figures"][0].update(value="-3000000.00"),
            "an extra key": lambda e: e.update(note="x") or e["figures"][0].update(note="x") or table_of(e)["rows"][0][0].update(note="x"),
            "an empty prose block": lambda e: e["blocks"].insert(1, {"kind": "prose", "text": "  ", "figures": []}),
            "a run in three blocks with its figure in the last": lambda e: e["blocks"].__setitem__(slice(0, 1), [
                {"kind": "prose", "text": "Results", "figures": []}, {"kind": "prose", "text": "of operations,", "figures": []},
                {"kind": "prose", "text": "down 3 points.", "figures": [0]}]),
        }
        for name, change in forgiven.items():
            with self.subTest(forgiven=name):
                self.assertTrue(check(change)["pass"])


class EveryFieldCounts(unittest.TestCase):
    """Driven by the canonical form itself: a field added to it later is
    covered here without a new test."""

    def test_changing_any_field_of_any_figure_fails_and_names_it(self):
        reading = ce.reading_of(PAGE)
        self.assertEqual(set(reading["figures"][0]), set(ce.FIGURE_KEYS))
        other = {"ordinal": 99, "name": "us-gaap:Other", "unit": "shares", "visible": None, "value": "7", "skip": "nil",
                 "period_start": "2001-01-01", "period_end": "2001-12-31", "members": [["a", "other"]]}
        for index in range(len(reading["figures"])):
            for key in ce.FIGURE_KEYS:
                with self.subTest(figure=index, field=key):
                    new = (not reading["figures"][index]["visible"]) if key == "visible" else other[key]
                    r = check(lambda e: e["figures"][index].update({key: new}))
                    self.assertEqual((r["pass"], r["failure"]), (False, "differs"))
                    self.assertTrue(paths(r)[0].startswith("figures"), paths(r))
                    if key != "ordinal":
                        self.assertEqual(paths(r)[0].split("[")[1][0], str(index))
                        self.assertIn(f".{key}", paths(r)[0])

    def test_changing_any_field_of_any_cell_fails_and_names_it(self):
        rows = ce.reading_of(PAGE)["blocks"][1]["rows"]
        self.assertEqual(set(rows[0][0]), {"colspan", "rowspan", "words", "figures"})
        for r_index, row in enumerate(rows):
            for c_index in range(len(row)):
                for key, change in (("colspan", lambda c: c.update(colspan=c["colspan"] + 1)),
                                    ("rowspan", lambda c: c.update(rowspan=c["rowspan"] + 1)),
                                    ("words", lambda c: c.update(text=c["text"] + " x")),
                                    ("figures", lambda c: c.update(figures=c["figures"] + [9]))):
                    with self.subTest(row=r_index, cell=c_index, field=key):
                        r = check(lambda e: change(table_of(e)["rows"][r_index][c_index]))
                        self.assertFalse(r["pass"])
                        self.assertTrue(paths(r)[0].startswith(f"blocks[1].rows[{r_index}][{c_index}].{key}"), paths(r))

    def test_a_sign_and_a_scale_each_change_the_value(self):
        for value in ("3000000", "-3000", "-3000001"):
            with self.subTest(value=value):
                self.assertEqual(paths(check(lambda e: e["figures"][0].update(value=value))), ["figures[0].value"])


class WrongStructure(unittest.TestCase):
    def differs(self, change, path):
        r = check(change)
        self.assertEqual((r["pass"], r["failure"]), (False, "differs"))
        self.assertTrue(paths(r)[0].startswith(path), paths(r))
        return r["differences"][0]

    def test_words_dropped_added_joined_split_or_respelled_fail_where_they_start(self):
        for text, at in (("Results operations, down 3 points.", 1), ("Results of operations, down 3 points. More", 6),
                         ("Resultsof operations, down 3 points.", 0), ("Res ults of operations, down 3 points.", 0),
                         ("results of operations, down 3 points.", 0), ("Results of operations down 3 points.", 2),
                         ("Results of operations,", 3)):
            with self.subTest(text=text):
                self.differs(lambda e: e["blocks"][0].update(text=text), f"blocks[0].words[{at}]")

    def test_the_words_around_a_difference_are_shown(self):
        d = self.differs(lambda e: e["blocks"][0].update(text="Results of trading, down 3 points."), "blocks[0].words[2]")
        self.assertEqual((d["page"][2], d["extracted"][2], d["page_length"], d["extracted_length"]), ("operations,", "trading,", 6, 6))

    def test_text_moved_between_cells_fails(self):
        def move(e):
            row = table_of(e)["rows"][1]
            row[2]["text"], row[3]["text"] = "$ 18,120", ""
        self.differs(move, "blocks[1].rows[1][2].words")

    def test_a_missing_cell_row_or_table_fails_on_its_length(self):
        self.assertEqual(self.differs(lambda e: table_of(e)["rows"][1].pop(1), "blocks[1].rows[1]")["what"], "length")
        self.assertEqual(self.differs(lambda e: table_of(e)["rows"].pop(0), "blocks[1].rows")["what"], "length")
        self.assertEqual(self.differs(lambda e: e["blocks"].pop(1), "blocks")["what"], "length")

    def test_an_added_row_or_block_fails(self):
        self.differs(lambda e: table_of(e)["rows"].append([]), "blocks[1].rows")
        self.differs(lambda e: e["blocks"].append({"kind": "table", "rows": []}), "blocks")

    def test_a_table_written_as_prose_fails(self):
        def flatten(e):
            e["blocks"][1] = {"kind": "prose", "text": "2023 2022 Revenue $ 18,120 $ 5,931 Cost $ 4,720 $ 2,754", "figures": [1, 2, 3, 4]}
        self.differs(flatten, "blocks")

    def test_hidden_text_put_in_a_block_fails(self):
        self.differs(lambda e: e["blocks"][2].update(text="Hidden: n/a none."), "blocks[2].words[1]")

    def test_a_figure_moved_to_another_cell_or_into_prose_fails(self):
        def to_next_cell(e):
            row = table_of(e)["rows"][1]
            row[3]["figures"], row[4]["figures"] = [], [1]
        self.differs(to_next_cell, "blocks[1].rows[1][3].figures")
        self.differs(lambda e: e["blocks"][0].update(figures=[]), "blocks[0].figures")
        self.differs(lambda e: e["blocks"][0].update(figures=[0, 1]), "blocks[0].figures")

    def test_two_figures_of_one_cell_in_the_wrong_order_fail(self):
        page = PAGE.replace(b"</table>", f"<tr><td>{fig('1', 'now')} and {fig('2', 'now')}</td></tr></table>".encode())
        e = faithful(page)
        self.assertTrue(ce.check_filing(ce.pin_row("a", page), page, e)["pass"])
        e["blocks"][1]["rows"][3][0]["figures"].reverse()
        r = ce.check_filing(ce.pin_row("a", page), page, e)
        self.assertEqual(paths(r), ["blocks[1].rows[3][0].figures[0]"])

    def test_many_differences_are_capped_and_the_cap_is_stated(self):
        def scramble(e):
            for f in e["figures"]:
                f.update(name="x", unit="x", period_start="x", period_end="x", skip="x")
        r = check(scramble)
        self.assertEqual((len(r["differences"]), r["more_differences"]), (ce.MAX_DIFFERENCES, True))
        rows = ce.failure_rows("a", r)
        self.assertEqual(len(rows), ce.MAX_DIFFERENCES + 1)
        self.assertIn("more differences than listed", rows[-1]["what"])

    def test_figure_differences_are_listed_even_under_a_page_of_block_differences(self):
        def both(e):
            for row in table_of(e)["rows"]:
                for cell in row:
                    cell["text"] += " x"
                    cell["colspan"] += 1
            e["figures"][2]["value"] = "1"
        r = check(both)
        self.assertEqual(sum(p.startswith("blocks") for p in paths(r)), ce.MAX_DIFFERENCES)
        self.assertEqual([p for p in paths(r) if p.startswith("figures")], ["figures[2].value"])

    def test_figures_of_a_later_prose_block_of_the_same_run_are_kept(self):
        def split(e):
            e["blocks"][0:1] = [{"kind": "prose", "text": "Results of", "figures": []},
                                {"kind": "prose", "text": "operations, down 3 points.", "figures": []}]
        self.differs(split, "blocks[0].figures")

    def test_a_run_in_two_blocks_keeps_the_figures_of_both(self):
        page = PAGE.replace(b"points.</p>", f"points, {fig('9', 'now')} in all.</p>".encode())
        e = faithful(page)
        e["blocks"][0:1] = [{"kind": "prose", "text": "Results of operations, down 3", "figures": [0]},
                            {"kind": "prose", "text": "points, 9 in all.", "figures": [1]}]
        self.assertTrue(ce.check_filing(ce.pin_row("a", page), page, e)["pass"])
        for dropped in (0, 1):
            e["blocks"][dropped]["figures"] = []
            self.assertFalse(ce.check_filing(ce.pin_row("a", page), page, e)["pass"])
            e["blocks"][dropped]["figures"] = [dropped]

    def test_the_order_of_figures_within_a_prose_run_counts(self):
        page = PAGE.replace(b"points.</p>", f"points, {fig('9', 'now')} in all.</p>".encode())
        e = faithful(page)
        e["blocks"][0]["figures"].reverse()
        self.assertEqual(paths(ce.check_filing(ce.pin_row("a", page), page, e)), ["blocks[0].figures[0]"])

    def test_a_member_listed_twice_is_not_forgiven(self):
        self.differs(lambda e: e["figures"][0]["members"].append(["a", "first"]), "figures[0].members")


class Malformed(unittest.TestCase):
    def test_a_malformed_extraction_fails_with_the_reason_and_does_not_raise(self):
        changes = {
            "blocks is not a list": lambda e: e.update(blocks="none"),
            "figures is not a list": lambda e: e.pop("figures"),
            "lacks": lambda e: e["figures"][0].pop("members"),
            "listed twice": lambda e: e["figures"].append(dict(e["figures"][0])),
            "text is not a string": lambda e: e["blocks"][0].update(text=None),
            "unknown block kind": lambda e: e["blocks"][0].update(kind="note"),
            "span": lambda e: table_of(e)["rows"][0][0].update(colspan="2"),
            "a span is not": lambda e: table_of(e)["rows"][0][0].update(rowspan=0),
            "ordinals": lambda e: table_of(e)["rows"][1][3].update(figures=["1"]),
            "prose block's figures": lambda e: e["blocks"][0].update(figures=[True]),
            "row is not a list": lambda e: table_of(e)["rows"].__setitem__(0, "row"),
            "cell is not an object": lambda e: table_of(e)["rows"][0].__setitem__(0, "cell"),
            "members": lambda e: e["figures"][0].update(members=[["a"]]),
            "name is not a string": lambda e: e["figures"][0].update(name=None),
            "unit is not": lambda e: e["figures"][0].update(unit=3),
        }
        for word, change in changes.items():
            with self.subTest(expect=word):
                r = check(change)
                self.assertEqual((r["pass"], r["failure"]), (False, "malformed"))
                self.assertIn(word, r["differences"][0]["what"])

    def test_values_and_flags_are_held_to_their_types(self):
        for key, value in (("value", 18120000000), ("value", 1.812e10), ("value", " 18120000000"), ("value", "18_120_000_000"),
                           ("value", "lots"), ("value", "NaN"), ("value", "Infinity"), ("value", "9" * 6000 + "x"),
                           ("ordinal", 1.0), ("ordinal", True), ("ordinal", -1), ("visible", 1), ("visible", "true")):
            with self.subTest(key=key, value=str(value)[:20]):
                self.assertEqual(check(lambda e: e["figures"][1].update({key: value}))["failure"], "malformed")

    def test_values_that_only_look_like_the_right_number_fail(self):
        arabic_indic = "".join(chr(0x0660 + int(d)) for d in "18120000000")
        for value in (arabic_indic, "１８１２００００００００", "1" * 61, "+18120000000", "0x10", "1e", ".5", "5."):
            with self.subTest(value=value):
                self.assertEqual(check(lambda e: e["figures"][1].update(value=value))["failure"], "malformed")

    def test_a_value_differing_only_far_past_the_decimal_point_still_differs(self):
        r = check(lambda e: e["figures"][1].update(value="18120000000." + "0" * 40 + "1"))
        self.assertEqual((r["failure"], paths(r)), ("differs", ["figures[1].value"]))

    def test_input_that_breaks_number_or_text_handling_fails_its_filing_and_does_not_raise(self):
        for change in (lambda e: e["figures"][1].update(value="1E+1000000"), lambda e: e["figures"][1].update(value="1E-1000000"),
                       lambda e: e["blocks"][0].update(text="lone \ud800 surrogate"), lambda e: e["figures"][1].update(name="\udfff")):
            self.assertEqual(check(change)["failure"], "malformed")

    def test_things_that_are_not_an_extraction_fail(self):
        for thing in (None, [], "text", 3, ce.Malformed("unreadable JSON: x")):
            self.assertEqual(ce.check_filing(PIN, PAGE, thing)["failure"], "malformed")


class Pins(unittest.TestCase):
    def test_a_filing_with_no_pin_fails(self):
        self.assertEqual(check(pin=None)["failure"], "not_pinned")

    def test_a_page_file_that_is_not_the_pinned_one_fails_even_if_it_reads_the_same(self):
        r = check(page=PAGE + b"\n")
        self.assertEqual(ce.pin_row("a", PAGE + b"\n")["reading_sha256"], PIN["reading_sha256"])
        self.assertEqual((r["pass"], r["failure"]), (False, "page_changed"))

    def test_a_reader_that_no_longer_gives_the_pinned_reading_is_reported_as_such(self):
        stale = dict(PIN, reading_sha256="0" * 64)
        self.assertEqual(check(pin=stale)["failure"], "reader_changed")

    def test_a_digest_that_matches_only_at_the_start_does_not_pass(self):
        almost = dict(PIN, reading_sha256=PIN["reading_sha256"][:32] + "0" * 32)
        self.assertFalse(check(pin=almost)["pass"])

    def test_a_pin_made_by_another_reader_version_fails_even_when_the_digests_agree(self):
        without = {k: v for k, v in PIN.items() if k != "reader_version"}
        for old in (dict(PIN, reader_version="0"), dict(PIN, reader_version=None), without):
            r = check(pin=old)
            self.assertEqual((r["pass"], r["failure"]), (False, "reader_changed"))
        self.assertIn("version", check(pin=dict(PIN, reader_version="0"))["differences"][0]["what"])

    def test_a_pin_row_names_the_page_the_reading_the_reader_and_the_counts(self):
        self.assertEqual(PIN["page_sha256"], hashlib.sha256(PAGE).hexdigest())
        self.assertEqual(PIN["reading_sha256"], pt.digest(ce.reading_of(PAGE)))
        self.assertEqual({k: PIN[k] for k in ("accession", "reader_version", "tables", "rows", "cells", "words", "figures", "figures_without_value")},
                         {"accession": "a", "reader_version": pt.READER_VERSION, "tables": 1, "rows": 3, "cells": 15, "words": 20,
                          "figures": 6, "figures_without_value": {"unparsable": 1}})


class Differences(unittest.TestCase):
    def test_equal_forms_have_none(self):
        form = ce.reading_of(PAGE)
        self.assertEqual(ce.differences(form, json.loads(json.dumps(form))), [])

    def test_a_key_on_one_side_only_is_a_difference(self):
        self.assertEqual(ce.differences({"a": 1}, {"a": 1, "b": 2}), [{"path": "b", "page": "(absent)", "extracted": 2}])
        self.assertEqual(ce.differences({"a": 1, "b": 2}, {"a": 1}), [{"path": "b", "page": 2, "extracted": "(absent)"}])

    def test_a_different_type_is_a_difference(self):
        self.assertEqual(ce.differences({"a": None}, {"a": "x"}), [{"path": "a", "page": None, "extracted": "x"}])
        self.assertEqual(ce.differences({"a": 1}, {"a": True}), [{"path": "a", "page": 1, "extracted": True}])

    def test_lists_of_objects_are_walked_after_their_length_is_compared(self):
        found = ce.differences({"rows": [{"n": 1}, {"n": 2}]}, {"rows": [{"n": 1}, {"n": 3}, {"n": 4}]})
        self.assertEqual(found, [{"path": "rows", "what": "length", "page": 2, "extracted": 3},
                                 {"path": "rows[1].n", "page": 2, "extracted": 3}])

    def test_a_list_of_plain_values_is_reported_once_with_its_surroundings(self):
        page, got = [str(i) for i in range(40)], [str(i) for i in range(40)]
        got[30] = "x"
        (d,) = ce.differences({"w": page}, {"w": got})
        self.assertEqual((d["path"], d["page"][0], d["page"][-1], len(d["page"])), ("w[30]", "18", "39", 22))
        self.assertEqual(ce.differences({"w": ["a"]}, {"w": ["a", "b"]})[0]["path"], "w[1]")

    def test_one_and_true_are_different(self):
        self.assertEqual(ce.differences({"f": [1]}, {"f": [True]})[0]["path"], "f[0]")
        self.assertEqual(ce.differences({"f": 1}, {"f": True}), [{"path": "f", "page": 1, "extracted": True}])
        self.assertEqual(ce.differences({"f": [1, 2]}, {"f": [1, 2]}), [])

    def test_a_large_value_is_logged_by_its_size_not_in_full(self):
        big = {"rows": [["word"] * 500]}
        (d,) = ce.differences({"t": big}, {"t": "none"})
        self.assertEqual((d["path"], d["extracted"]), ("t", "none"))
        self.assertTrue(d["page"].startswith("(dict of 1 items,"))
        (d,) = ce.differences({"t": "x" * 5000}, {"t": "y"})
        self.assertLess(len(d["page"]), 500)
        self.assertIn("5000 characters", d["page"])

    def test_the_limit_is_honoured(self):
        page = {"f": [{"v": i} for i in range(50)]}
        got = {"f": [{"v": -1} for _ in range(50)]}
        self.assertEqual(len(ce.differences(page, got, limit=7)), 7)
        self.assertEqual(len(ce.differences(page, got)), ce.MAX_DIFFERENCES + 1)


class Summary(unittest.TestCase):
    pins = {"a": PIN, "b": dict(PIN, accession="b")}

    def test_all_filings_passing_meets_the_mark_and_counts_come_from_the_pins(self):
        s = ce.summarise({"a": check(), "b": check()}, self.pins, unchecked=0)
        self.assertEqual({k: s[k] for k in ("met", "filings", "passed", "failed", "page_tables", "page_rows", "page_cells", "page_words",
                                            "page_figures", "figures_without_value")},
                         {"met": True, "filings": 2, "passed": 2, "failed": {}, "page_tables": 2, "page_rows": 6, "page_cells": 30,
                          "page_words": 40, "page_figures": 12, "figures_without_value": {"unparsable": 2}})

    def test_one_failing_filing_among_many_misses_the_mark(self):
        pins = {str(i): PIN for i in range(1001)}
        results = {str(i): check() for i in range(1000)} | {"1000": check(lambda e: e["figures"][0].update(value="1"))}
        s = ce.summarise(results, pins, unchecked=0)
        self.assertEqual((s["met"], s["passed"], s["failed"]), (False, 1000, {"differs": 1}))

    def test_a_partial_run_never_meets_the_mark(self):
        self.assertFalse(ce.summarise({"a": check()}, self.pins, unchecked=1)["met"])

    def test_no_filings_is_not_a_pass(self):
        self.assertFalse(ce.summarise({}, self.pins, unchecked=0)["met"])

    def test_pages_with_no_words_or_no_tagged_figure_are_not_a_pass(self):
        for page, extraction in ((b"<html><body><p>Only prose.</p></body></html>", {"blocks": [{"kind": "prose", "text": "Only prose.", "figures": []}], "figures": []}),
                                 (b"<html><body></body></html>", {"blocks": [], "figures": []})):
            pin = ce.pin_row("a", page)
            r = ce.check_filing(pin, page, extraction)
            self.assertTrue(r["pass"])
            self.assertFalse(ce.summarise({"a": r}, {"a": pin}, unchecked=0)["met"])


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
            (self.root / f"{name}.htm.gz").write_bytes(gzip.compress(PAGE))
            db.execute("INSERT INTO filings VALUES (?, '10-Q')", (name,))
            db.execute("INSERT INTO documents VALUES (?, 'x.htm', 1, 'fetched', ?)", (name, f"{name}.htm.gz"))
        db.commit()
        db.close()
        self.audit = self.root / "audit" / "check_extraction"

    def write(self, name, extraction):
        (self.root / "out" / f"{name}.json").write_text(json.dumps(extraction) if isinstance(extraction, dict) else extraction)

    def run_main(self, *argv):
        self.err = io.StringIO()
        with mock.patch.multiple(ce, ROOT=self.root, CATALOG=self.root / "catalog.sqlite", AUDIT=self.audit,
                                 PINS=self.root / "audit" / "page_readings.jsonl", PIN_LOG=self.root / "audit" / "pins.jsonl"), \
                mock.patch.object(sys, "argv", ["check_extraction.py", *argv]), redirect_stdout(io.StringIO()), redirect_stderr(self.err):
            return ce.main()

    def check_run(self, *extra):
        return self.run_main("--extractions", str(self.root / "out"), *extra)

    def pin(self, *extra):
        return self.run_main("--pin", *extra)

    def lines(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def runs(self):
        return self.lines(self.audit / "runs.jsonl")

    def failures(self, run=-1):
        return self.lines(self.audit / self.runs()[run]["run"] / "failures.jsonl")

    def test_pinning_needs_a_reason(self):
        self.assertEqual(self.pin(), 1)
        self.assertEqual(self.pin("--reason", "  "), 1)
        self.assertFalse((self.root / "audit" / "page_readings.jsonl").exists())

    def test_pinning_writes_a_row_per_filing_and_logs_the_act(self):
        self.assertEqual(self.pin("--reason", "first pin"), 0)
        rows = self.lines(self.root / "audit" / "page_readings.jsonl")
        self.assertEqual([(r["accession"], r["reading_sha256"]) for r in rows], [("a", PIN["reading_sha256"]), ("b", PIN["reading_sha256"])])
        (log,) = self.lines(self.root / "audit" / "pins.jsonl")
        self.assertEqual({k: log[k] for k in ("reason", "filings", "added", "changed", "removed", "reader_version")},
                         {"reason": "first pin", "filings": 2, "added": 2, "changed": 0, "removed": 0, "reader_version": pt.READER_VERSION})
        self.assertEqual(log["table_sha256"], hashlib.sha256((self.root / "audit" / "page_readings.jsonl").read_bytes()).hexdigest())

    def test_pinning_again_with_nothing_changed_is_allowed_and_logged(self):
        self.pin("--reason", "first")
        self.assertEqual(self.pin("--reason", "again"), 0)
        self.assertEqual([(e["reason"], e["added"], e["changed"]) for e in self.lines(self.root / "audit" / "pins.jsonl")],
                         [("first", 2, 0), ("again", 0, 0)])

    def test_a_pin_that_would_change_is_refused_unless_repinned_on_purpose(self):
        self.pin("--reason", "first")
        before = (self.root / "audit" / "page_readings.jsonl").read_bytes()
        (self.root / "b.htm.gz").write_bytes(gzip.compress(PAGE.replace(b"Cost", b"Costs")))
        self.assertEqual(self.pin("--reason", "page b was fetched again"), 1)
        self.assertIn("1 pinned readings would change and 0 would be removed", self.err.getvalue())
        self.assertEqual((self.root / "audit" / "page_readings.jsonl").read_bytes(), before)
        self.assertEqual(self.pin("--reason", "page b was fetched again", "--repin"), 0)
        self.assertEqual(self.lines(self.root / "audit" / "pins.jsonl")[-1]["changed"], 1)

    def tamper(self, change):
        path = self.root / "audit" / "page_readings.jsonl"
        rows = self.lines(path)
        change(rows)
        path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))

    def test_a_pin_table_edited_by_hand_is_refused_and_nothing_is_checked(self):
        self.pin("--reason", "first")
        wrong = faithful()
        wrong["figures"][1]["value"] = "1"
        self.write("a", wrong)
        self.write("b", faithful())
        blessed = pt.digest(ce.canonical_extraction(wrong))
        self.tamper(lambda rows: rows[0].update(reading_sha256=blessed))
        self.assertEqual(self.check_run(), 1)
        self.assertIn("changed without --pin", self.err.getvalue())
        (run,) = self.runs()
        self.assertEqual((run["status"], run["filings_checked"]), ("refused", 0))
        self.assertNotIn("summary", run)

    def test_only_the_last_log_line_vouches_for_the_table(self):
        self.pin("--reason", "first")
        first_table = (self.root / "audit" / "page_readings.jsonl").read_bytes()
        (self.root / "b.htm.gz").write_bytes(gzip.compress(PAGE.replace(b"Cost", b"Costs")))
        self.pin("--reason", "page b fetched again", "--repin")
        (self.root / "audit" / "page_readings.jsonl").write_bytes(first_table)     # rolled back to an earlier logged state
        self.write("a", faithful())
        self.assertEqual(self.check_run(), 1)
        self.assertEqual(self.runs()[0]["status"], "refused")

    def test_a_log_line_that_is_incomplete_or_unreadable_refuses_the_run_and_does_not_crash(self):
        self.pin("--reason", "first")
        log = self.root / "audit" / "pins.jsonl"
        table = hashlib.sha256((self.root / "audit" / "page_readings.jsonl").read_bytes()).hexdigest()
        full = self.lines(log)[-1]
        self.write("a", faithful())
        for text in (json.dumps({"table_sha256": table}), "{not json", json.dumps([table]),
                     json.dumps(full | {"filings": 99}), json.dumps({k: v for k, v in full.items() if k != "reason"})):
            log.write_text(text + "\n")
            self.assertEqual(self.check_run(), 1)
            self.assertEqual(self.runs()[-1]["status"], "refused", text[:40])

    # Revised 2026-12-02 (rebuild audit G3): the catalog is the run's scope, so a pinned
    # filing it does not list is counted as outside the scope, not failed as not_in_catalog.
    def test_a_pinned_filing_missing_from_the_catalog_is_counted_outside_the_scope(self):
        self.pin("--reason", "first")
        self.write("a", faithful())
        self.write("b", faithful())
        db = sqlite3.connect(self.root / "catalog.sqlite")
        db.execute("DELETE FROM documents WHERE accession = 'b'")
        db.commit()
        db.close()
        self.assertEqual(self.check_run(), 0)
        summary = self.runs()[-1]["summary"]
        self.assertEqual((summary["filings"], summary["pinned_outside_scope"], summary["failed"], summary["met"]),
                         (1, 1, {}, True))
        self.assertEqual(self.failures(), [])

    def test_a_limit_counts_only_filings_in_the_scope_as_unchecked(self):
        self.pin("--reason", "first")
        self.write("a", faithful())
        self.write("b", faithful())
        self.assertEqual(self.check_run("--limit", "1"), 1)
        self.assertEqual(self.runs()[-1]["summary"]["unchecked"], 1)
        db = sqlite3.connect(self.root / "catalog.sqlite")
        db.execute("DELETE FROM documents WHERE accession = 'b'")
        db.commit()
        db.close()
        self.assertEqual(self.check_run("--limit", "1"), 0)
        self.assertEqual((self.runs()[-1]["summary"]["unchecked"], self.runs()[-1]["summary"]["pinned_outside_scope"]), (0, 1))

    def test_a_pinned_filing_is_dropped_from_the_table_only_on_purpose(self):
        self.pin("--reason", "first")
        before = (self.root / "audit" / "page_readings.jsonl").read_bytes()
        db = sqlite3.connect(self.root / "catalog.sqlite")
        db.execute("DELETE FROM documents WHERE accession = 'a'")
        db.commit()
        db.close()
        self.assertEqual(self.pin("--reason", "routine"), 1)
        self.assertIn("1 would be removed", self.err.getvalue())
        self.assertEqual((self.root / "audit" / "page_readings.jsonl").read_bytes(), before)
        self.assertEqual(self.pin("--reason", "filing a withdrawn", "--repin"), 0)
        self.assertEqual(self.lines(self.root / "audit" / "pins.jsonl")[-1]["removed"], 1)

    def test_a_broken_pin_table_can_be_replaced_only_on_purpose(self):
        self.pin("--reason", "first")
        path = self.root / "audit" / "page_readings.jsonl"
        for broken in (path.read_text() + path.read_text().splitlines()[0] + "\n", "{not json\n", '{"no": "accession"}\n'):
            path.write_text(broken)
            self.assertEqual(self.pin("--reason", "repair"), 1)
            self.assertEqual(path.read_text(), broken)
            self.assertEqual(self.pin("--reason", "repair", "--repin"), 0)
            self.assertEqual([r["accession"] for r in self.lines(path)], ["a", "b"])

    def test_a_pin_table_with_no_log_of_its_pinning_is_refused(self):
        self.pin("--reason", "first")
        (self.root / "audit" / "pins.jsonl").unlink()
        self.write("a", faithful())
        self.assertEqual(self.check_run(), 1)
        self.assertEqual(self.runs()[0]["status"], "refused")

    def test_a_filing_listed_twice_in_the_pin_table_is_refused(self):
        self.pin("--reason", "first")
        path = self.root / "audit" / "page_readings.jsonl"
        path.write_text(path.read_text() + path.read_text().splitlines()[0] + "\n")
        log = self.root / "audit" / "pins.jsonl"
        entry = self.lines(log)[-1] | {"table_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        log.write_text(json.dumps(entry) + "\n")
        self.write("a", faithful())
        self.assertEqual(self.check_run(), 1)
        self.assertIn("listed twice", self.runs()[0]["error"])

    def test_every_filing_passing_exits_zero_and_logs_a_clean_run(self):
        self.pin("--reason", "first")
        self.write("a", faithful())
        self.write("b", faithful())
        self.assertEqual(self.check_run(), 0)
        (run,) = self.runs()
        self.assertEqual((run["status"], run["summary"]["met"], run["filings_checked"], run["failures_logged"], self.failures()),
                         ("completed", True, 2, 0, []))
        self.assertEqual(run["pins_sha256"], hashlib.sha256((self.root / "audit" / "page_readings.jsonl").read_bytes()).hexdigest())

    def test_every_difference_is_logged_with_its_filing_and_place(self):
        self.pin("--reason", "first")
        bad = faithful()
        bad["figures"][0]["value"] = "1"
        bad["blocks"][1]["rows"][1][0]["text"] = "Sales"
        self.write("a", bad)
        self.assertEqual(self.check_run(), 1)
        self.assertEqual([(f["accession"], f["failure"], f["path"]) for f in self.failures()],
                         [("a", "differs", "blocks[1].rows[1][0].words[0]"), ("a", "differs", "figures[0].value"), ("b", "absent", "")])
        self.assertEqual((self.failures()[0]["page"], self.failures()[0]["extracted"]), (["Revenue"], ["Sales"]))
        self.assertEqual((self.failures()[1]["page"], self.failures()[1]["extracted"]), ("-3000000", "1"))
        run = self.runs()[-1]
        self.assertEqual((run["failures_logged"], run["summary"]["met"], run["summary"]["failed"]), (3, False, {"differs": 1, "absent": 1}))

    def test_unpinned_filings_fail(self):
        self.write("a", faithful())
        self.write("b", faithful())
        self.assertEqual(self.check_run(), 1)
        self.assertEqual(self.runs()[-1]["summary"]["failed"], {"not_pinned": 2})

    def test_a_limited_run_exits_one_and_records_the_limit(self):
        self.pin("--reason", "first")
        self.write("a", faithful())
        self.write("b", faithful())
        self.assertEqual(self.check_run("--limit", "1"), 1)
        run = self.runs()[-1]
        self.assertEqual((run["limit"], run["summary"]["unchecked"], run["summary"]["met"]), (1, 1, False))

    def test_files_that_are_not_json_fail_their_filing_and_the_run_goes_on(self):
        self.pin("--reason", "first")
        self.write("a", "{not json")
        self.write("b", "[" * 200000 + "]" * 200000)      # valid JSON, nested too deep for the parser
        self.assertEqual(self.check_run(), 1)
        self.assertIn("RecursionError", self.failures()[1]["what"])
        self.assertEqual([(f["accession"], f["failure"]) for f in self.failures()], [("a", "malformed"), ("b", "malformed")])

    def test_nothing_to_check_exits_two_and_still_logs_the_run(self):
        self.assertEqual(self.check_run("--limit", "0"), 2)
        self.assertEqual((len(self.runs()), self.runs()[0]["filings_checked"]), (1, 0))

    def test_a_run_that_crashes_leaves_its_line_and_the_failures_found_so_far(self):
        self.pin("--reason", "first")
        self.write("a", "{not json")
        self.write("b", faithful())
        (self.root / "b.htm.gz").unlink()
        with self.assertRaises(FileNotFoundError):
            self.check_run()
        (run,) = self.runs()
        self.assertEqual((run["status"], run["filings_checked"], run["failures_logged"]), ("crashed", 1, 1))
        self.assertIn("FileNotFoundError", run["error"])
        self.assertNotIn("summary", run)
        self.assertEqual([f["accession"] for f in self.failures()], ["a"])

    def test_two_runs_in_the_same_second_keep_separate_records(self):
        self.pin("--reason", "first")
        self.write("a", "{not json")
        self.write("b", faithful())
        moment = ce.datetime(2030, 1, 1, tzinfo=ce.UTC)
        with mock.patch.object(ce, "datetime") as clock:
            clock.now.return_value = moment
            self.check_run()
            self.write("a", faithful())
            self.check_run()
        first, second = self.runs()
        self.assertEqual((first["run"], second["run"]), ("20300101T000000Z", "20300101T000000Z-2"))
        self.assertEqual((len(self.failures(0)), len(self.failures(1))), (1, 0))

    def test_the_run_line_identifies_the_extractions_it_judged(self):
        self.pin("--reason", "first")
        self.write("a", faithful())
        self.write("b", faithful())
        self.check_run()
        self.write("b", json.dumps(faithful()) + " ")
        self.check_run()
        first, second = self.runs()
        self.assertNotEqual(first["extractions_sha256"], second["extractions_sha256"])


class CommitState(unittest.TestCase):
    def test_a_file_not_yet_added_to_git_counts_as_an_uncommitted_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return ce.subprocess.run(
                    ["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                    capture_output=True, check=True)

            git("init", "-q")
            (root / "tracked").write_text("x")
            git("add", "tracked")
            git("commit", "-q", "-m", "first")
            # Revised 2026-12-02: the state is the code's repository (CODE), not --root.
            with mock.patch.object(ce, "CODE", root):
                clean = ce.commit_state()
                (root / "new-file").write_text("x")
                dirty = ce.commit_state()
            self.assertEqual((clean["uncommitted_changes"], dirty["uncommitted_changes"]), (False, True))
            self.assertEqual(len(clean["commit"]) >= 7, True)

    def test_files_written_under_audit_do_not_count_as_a_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return ce.subprocess.run(
                    ["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                    capture_output=True, check=True)

            git("init", "-q")
            (root / "tracked").write_text("x")
            for folder_name in ("check_extraction", "tests"):
                (root / "audit" / folder_name).mkdir(parents=True)
                (root / "audit" / folder_name / "runs.jsonl").write_text("{}\n")
            (root / "audit" / "page_readings.jsonl").write_text("{}\n")
            git("add", "-A")
            git("commit", "-q", "-m", "first")
            # Revised 2026-12-02: check_extraction reads git in CODE, run_tests in ROOT.
            for module, name in ((ce, "CODE"), (run_tests, "ROOT")):
                with self.subTest(module=module.__name__), mock.patch.object(module, name, root):
                    for folder_name in ("check_extraction", "tests"):
                        (root / "audit" / folder_name / "runs.jsonl").write_text("{}\n{}\n")
                        (root / "audit" / folder_name / "new.jsonl").write_text("{}\n")
                    self.assertEqual(module.commit_state()["uncommitted_changes"], False)
                    (root / "audit" / "page_readings.jsonl").write_text("{}\n{}\n")     # the answer key is not a run log
                    self.assertEqual(module.commit_state()["uncommitted_changes"], True)
                    git("checkout", "--", "audit/page_readings.jsonl")
                    (root / "tracked").write_text("y")
                    self.assertEqual(module.commit_state()["uncommitted_changes"], True)
                    git("checkout", "--", "tracked")

    def test_outside_a_repository_the_state_is_unknown_not_clean(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ce, "CODE", Path(folder)):     # revised 2026-12-02
            self.assertEqual(ce.commit_state(), {"commit": None, "uncommitted_changes": None})


if __name__ == "__main__":
    unittest.main()
