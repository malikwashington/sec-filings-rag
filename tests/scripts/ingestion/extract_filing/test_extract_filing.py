import errno
import gzip
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts import extract_filing as filing
from scripts.extract_filing import extract


ROOT = Path(__file__).resolve().parents[4]
SAMPLES = ROOT / "tests" / "fixtures" / "extract_filing"
PROGRAM = ROOT / "scripts" / "extract_filing.py"
INSTANT = '<ix:header><x:context id="c"><x:instant>2023-07-01</x:instant></x:context></ix:header>'


def prose(text, *figures):
    return {"kind": "prose", "text": text, "figures": list(figures)}


def cell(text, *figures, colspan=1, rowspan=1):
    return {"text": text, "colspan": colspan, "rowspan": rowspan, "figures": list(figures)}


def table(*rows):
    return {"kind": "table", "rows": list(rows)}


def tagged(text, attrs='contextref="c"'):
    return f'<ix:nonFraction {attrs}>{text}</ix:nonFraction>'


def figure(value, **changes):
    expected = {
        "ordinal": 0, "name": "", "unit": None, "visible": True, "value": value,
        "skip": None, "period_start": None, "period_end": "2023-07-01", "members": [],
    }
    return expected | changes


def crash_during_init(attempted):
    os._exit(7)


def stage_then_crash(index, root, path, target):
    temp = filing.stage_catalog_page(index, root, path, target)
    if path == "crash":
        os._exit(7)
    return temp


class ExtractionTests(unittest.TestCase):
    def check(self, markup, blocks, *figures):
        self.assertEqual(extract(markup), {"blocks": blocks, "figures": list(figures)})

    def test_word_split_across_inline_elements(self):
        self.check('Re<span>su<i>l</i></span><ix:continuation>ts</ix:continuation>.', [prose("Results.")])

    def test_block_boundaries(self):
        self.check('one<div style="display:inline">two</div>three', [prose("one two three")])

    def test_br_boundary(self):
        self.check("one<br>two", [prose("one two")])

    def test_nonbreaking_space(self):
        self.check("one&nbsp;two&#160;three", [prose("one two three")])

    def test_browser_character_references(self):
        self.check("ACME&#153; &amp; Co.", [prose("ACME™ & Co.")])

    def test_zero_width(self):
        self.check("in\u200bvi\u200cs\u200di\u2060b\ufeffle", [prose("invisible")])

    def test_comments_and_declarations(self):
        self.check('<!doctype html>Re<!--1--><?instruction?>sult', [prose("Result")])

    def test_each_unseen_condition(self):
        for tag, attrs in [
            ("head", ""), ("script", ""), ("style", ""), ("title", ""), ("custom:Header", ""),
            ("span", "hidden"), ("div", "HIDDEN=false"), ("span", 'style="Display : NoNe"'),
            ("div", 'style="VISIBILITY: Hidden;"'),
        ]:
            with self.subTest(tag=tag, attrs=attrs):
                self.check(f"a<{tag} {attrs}>bad<table><tr><td>x</td></tr></table></{tag}>b",
                           [prose("ab")])

    def test_html_header(self):
        self.check("a<header>b</header>c", [prose("a b c")])

    def test_hidden_void_element(self):
        self.check("a<img hidden>b<br hidden/>c", [prose("abc")])

    def test_duplicate_attributes_and_case(self):
        self.check('<SPAN style="display:none" STYLE="">Case</SPAN>', [prose("Case")])

    def test_sloppy_end_tags_and_unclosed_elements(self):
        self.check("a<div><span hidden>ignored</div>b</extra>c<table><tr><td>d",
                   [prose("a bc"), table([cell("d")])])

    def test_colspan_and_rowspan(self):
        self.check('<table><thead><tr><th colspan="03" rowspan="2">$</th></tr></thead>'
                   '<tbody><tr><td>A</td></tr></tbody></table>',
                   [table([cell("$", colspan=3, rowspan=2)], [cell("A")])])

    def test_invalid_spans(self):
        for raw in ["", "0", "-2", "2.5", " 3", "x", "²"]:
            with self.subTest(raw=raw):
                self.check(f'<table><tr><td rowspan="{raw}" colspan="{raw}"></td></tr></table>',
                           [table([cell("")])])

    def test_empty_rows_and_cells(self):
        self.check("<table><tr></tr><tr><th> </th><td/></tr></table>",
                   [table([], [cell(""), cell("")])])

    def test_cells_outside_rows(self):
        self.check("<table><tr/><td>A</td><td>B</td></table>",
                   [table([], [cell("A")], [cell("B")])])

    def test_hidden_rows_and_cells(self):
        self.check('<table><tr hidden><td>A</td></tr><tr><td hidden>B</td><th>C</th></tr></table>',
                   [table([cell("C")])])

    def test_nested_table(self):
        self.check(INSTANT + '<table><tr><th>A<table><tr><td>B</td><td>' + tagged("3")
                   + '</td></tr></table>D</th></tr></table>',
                   [table([cell("A B 3 D", 0)])], figure("3"))

    def test_table_text_and_figure_outside_cells(self):
        self.check(INSTANT + 'before<table><caption>Note ' + tagged("1")
                   + '</caption></table><table/>after',
                   [prose("before"), table(), prose("", 0), table(), prose("after")], figure("1"))

    def test_figure_ownership_and_attributes(self):
        self.check(INSTANT + '<table><tr><td>$' + tagged("18", 'name="Tax:A" UNITREF="Usd" contextref=c')
                   + '</td></tr></table>Up ' + tagged("3") + '%',
                   [table([cell("$18", 0)]), prose("Up 3%", 1)],
                   figure("18", name="Tax:A", unit="Usd"), figure("3", ordinal=1))

    def test_hidden_figure(self):
        self.check(INSTANT + "a<span hidden>" + tagged("9") + "</span>b",
                   [prose("ab")], figure("9", visible=False))

    def test_figure_printed_text(self):
        self.check(INSTANT + tagged(' 1<div hidden>2</div><br>3\u200b '),
                   [prose("1 3", 0)], figure("123"))

    def test_nested_figures_in_start_order(self):
        self.check(INSTANT + tagged("4" + tagged("5")), [prose("45", 0, 1)],
                   figure("45"), figure("5", ordinal=1))

    def test_scale_and_sign(self):
        self.check(INSTANT + tagged("3.0", 'contextref=c scale=6 sign="-"'),
                   [prose("3.0", 0)], figure("-3000000"))

    def test_decimal_formats(self):
        for fmt, printed in [
            ("A:num-dot-decimal", "1,234.5"), ("NUMCOMMADOT", "1,234.5"),
            ("numspacedot", "1 234.5"), ("numcommadecimal", "1.234,5"),
            ("numdotcomma", "1.234,5"), ("numspacecomma", "1 234,5"),
        ]:
            with self.subTest(fmt=fmt):
                self.check(INSTANT + tagged(printed, f'contextref=c format="{fmt}"'),
                           [prose(printed, 0)], figure("1234.5"))

    def test_zero_formats(self):
        for fmt in ["zero-dash", "fixedzero"]:
            with self.subTest(fmt=fmt):
                self.check(INSTANT + tagged("any", f"contextref=c format={fmt}"),
                           [prose("any", 0)], figure("0"))

    def test_no_context_precedes_nil(self):
        self.check(tagged("x", 'contextref=unknown x:nil=true format=other'),
                   [prose("x", 0)], figure(None, skip="no_context", period_end=None))

    def test_nil_precedes_format(self):
        self.check(INSTANT + tagged("x", 'contextref=c xyz:nil=true format=other'),
                   [prose("x", 0)], figure(None, skip="nil"))

    def test_nil_requires_namespace_and_exact_value(self):
        self.check(INSTANT + tagged("1", 'contextref=c nil=true x:nil=True'),
                   [prose("1", 0)], figure("1"))

    def test_unsupported_format_precedes_number_and_scale(self):
        self.check(INSTANT + tagged("x", 'contextref=c format=ixt:numwordsen scale=bad'),
                   [prose("x", 0)], figure(None, skip="format_unsupported"))

    def test_unparsable_number(self):
        for printed in ["", "1.2.3", "NaN", "-Infinity", "many"]:
            with self.subTest(printed=printed):
                self.check(INSTANT + tagged(printed), [prose(printed, 0)],
                           figure(None, skip="unparsable"))

    def test_unparsable_scale(self):
        for scale in ["", "1.0", "bad", "31", "-31"]:
            with self.subTest(scale=scale):
                self.check(INSTANT + tagged("x", f'contextref=c format=fixedzero scale="{scale}"'),
                           [prose("x", 0)], figure(None, skip="unparsable"))

    def test_canonical_values(self):
        for printed, scale, expected in [
            ("+001.2300", 0, "1.23"), ("-.00", 1, "0"), (".250e1", -1, "0.25"),
            ("10.0", 0, "10"), ("1", -30, "0." + "0" * 29 + "1"), ("1", 30, "1" + "0" * 30),
            ("123456789012345678901234567890.1234500", -1, "12345678901234567890123456789.012345"),
        ]:
            with self.subTest(printed=printed, scale=scale):
                self.check(INSTANT + tagged(printed, f"contextref=c scale={scale}"),
                           [prose(printed, 0)], figure(expected))

    def test_period_and_sorted_members(self):
        context = """<ix:header><x:context id="c">
            <x:startDate> 2023-01-01 </x:startDate><x:endDate>2023-06-30</x:endDate>
            <d:explicitMember dimension="z:X"> ns:Member </d:explicitMember>
            <d:typedMember dimension="a:Y"> A <dim:value> BC </dim:value> D </d:typedMember>
            <d:explicitMember> Q </d:explicitMember>
            </x:context></ix:header>"""
        self.check(tagged("1") + context, [prose("1", 0)],
                   figure("1", period_start="2023-01-01", period_end="2023-06-30",
                          members=[["", "Q"], ["a:Y", "ABCD"], ["z:X", "ns:Member"]]))

    def test_later_instant_context(self):
        self.check(INSTANT.replace("2023-07-01", "earlier") + tagged("1") + INSTANT,
                   [prose("1", 0)], figure("1"))

    def test_context_without_end(self):
        self.check(INSTANT.replace("instant", "startDate") + tagged("1"), [prose("1", 0)],
                   figure(None, skip="no_context", period_end=None))

    def test_contract_block_elements(self):
        tags = ("address article aside blockquote body br caption center dd div dl dt fieldset "
                "figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p "
                "pre section table tbody td tfoot th thead tr ul")
        for tag in tags.split():
            with self.subTest(tag=tag):
                if tag in {"br", "hr"}:
                    self.check(f"x<{tag}>y", [prose("x y")])
                elif tag == "table":
                    self.check("x<table>y</table>z", [prose("x"), table(), prose("z")])
                else:
                    self.check(f"x<{tag}>y</{tag}>z", [prose("x y z")])

    def test_contract_void_elements(self):
        for tag in "area base br col embed hr img input link meta source track wbr".split():
            with self.subTest(tag=tag):
                self.check(f"a<{tag} hidden>b", [prose("ab")])
        for tag in ["p", "li"]:
            with self.subTest(tag=tag):
                self.check(f"a<{tag} hidden>b</{tag}>c", [prose("ac")])

    def test_inline_formatting(self):
        self.check("x<font>y</font><u>z</u>", [prose("xyz")])

    def test_printed_minus(self):
        for attrs, expected in [("", "-5"), (' sign="-"', "5")]:
            with self.subTest(attrs=attrs):
                self.check(INSTANT + tagged("-5", "contextref=c" + attrs),
                           [prose("-5", 0)], figure(expected))

    def test_trimmed_scale(self):
        self.check(INSTANT + tagged("2", 'contextref=c scale=" +1 "'), [prose("2", 0)], figure("20"))

    def test_only_namespaced_figures_and_contexts_count(self):
        self.check(INSTANT + "<nonfraction contextref=c>5</nonfraction>", [prose("5")])
        self.check(INSTANT.replace("x:context", "context") + tagged("5"),
                   [prose("5", 0)], figure(None, skip="no_context", period_end=None))

    def test_context_requires_explicit_id(self):
        self.check(INSTANT.replace(' id="c"', "") + tagged("5", 'contextref=""'),
                   [prose("5", 0)], figure(None, skip="no_context", period_end=None))

    def test_incomplete_duplicate_context(self):
        self.check(INSTANT + '<x:context id="c"/>' + tagged("5"), [prose("5", 0)], figure("5"))

    def test_large_spans(self):
        expected = (10 ** 5000 - 1) // 9
        self.check('<table><td colspan="' + '1' * 5000 + '" rowspan="１２３４５">x</td></table>',
                   [table([cell("x", colspan=expected, rowspan=12345)])])

    def test_exponents_and_formatting_budget(self):
        for raw, scale, expected in [("1e60", 1, "1" + "0" * 61),
                                     ("1e-59", -1, "0." + "0" * 59 + "1"),
                                     ("0e30000000", 30, "0"),
                                     ("1." + "0" * 5000, 0, "1")]:
            with self.subTest(raw=raw[:20]):
                self.check(INSTANT + tagged(raw, f"contextref=c scale={scale}"),
                           [prose(raw, 0)], figure(expected))
        for raw in ["1e30000000", "-1e-30000000"]:
            with self.subTest(raw=raw), patch.object(filing, "format", wraps=format, create=True) as render:
                with self.assertRaises(ValueError):
                    extract(INSTANT + tagged(raw))
                render.assert_not_called()

    def test_formatting_budget_boundary(self):
        for text, expected in [("1e4095", "1" + "0" * 4095), ("-1e4094", "-1" + "0" * 4094),
                               ("1e-4094", "0." + "0" * 4093 + "1"),
                               ("-1e-4093", "-0." + "0" * 4092 + "1"),
                               ("9." + "1" * 4094, "9." + "1" * 4094)]:
            with self.subTest(text=text[:10]):
                self.check(INSTANT + tagged(text), [prose(text, 0)], figure(expected))
        for text in ["1e4096", "-1e4095", "1e-4095", "-1e-4094", "9." + "1" * 4095]:
            with self.subTest(text=text[:10]), self.assertRaises(ValueError):
                extract(INSTANT + tagged(text))

    def test_stray_end_tags_do_not_scan_the_stack(self):
        class CountingStack(list):
            reads = 0

            def __getitem__(self, key):
                self.reads += 1
                return super().__getitem__(key)

        parser = filing.FilingParser()
        parser.feed("<p>" * 200 + "<i><i></p>")
        parser.stack = CountingStack(parser.stack)
        parser.feed("</i></missing>" * 200)
        self.assertLess(parser.stack.reads, 1000)
        parser.feed("word")
        self.assertEqual(parser.result(), {"blocks": [prose("word")], "figures": []})


class SampleTests(unittest.TestCase):
    def check_counts(self, name):
        expected = json.loads((SAMPLES / "counts.json").read_text())[name]
        page = extract(gzip.decompress((SAMPLES / name).read_bytes()).decode("utf-8", "replace"))
        blocks, figures = page["blocks"], page["figures"]
        tables = [b for b in blocks if b["kind"] == "table"]
        runs = [b for b in blocks if b["kind"] == "prose"]
        rows = [r for table_block in tables for r in table_block["rows"]]
        cells = [c for row in rows for c in row]
        self.assertEqual({
            "blocks": len(blocks), "tables": len(tables), "rows": len(rows), "cells": len(cells),
            "words": sum(len(item["text"].split()) for item in cells + runs),
            "figures": len(figures),
            "figures_without_value": dict(Counter(f["skip"] for f in figures if f["value"] is None)),
            "rowspans": sum(c["rowspan"] > 1 for c in cells),
            "hidden_figures": sum(not f["visible"] for f in figures),
            "prose_figures": sum(len(run["figures"]) for run in runs),
        }, expected)

    def test_nvda(self):
        self.check_counts("nvda-20231029.htm.gz")

    def test_dis(self):
        self.check_counts("dis-20251227.htm.gz")

    def test_wfc(self):
        self.check_counts("wfc-20251231_d2.htm.gz")

    def test_aig(self):
        self.check_counts("aig-20221231.htm.gz")

    def test_jpm(self):
        self.check_counts("jpm-20230331.htm.gz")

    def test_ecl(self):
        self.check_counts("ecl-20221231x10k.htm.gz")


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.catalog = self.root / "catalog.sqlite"
        self.out = self.root / "nested" / "out"
        self.args = ["--catalog", str(self.catalog), "--root", str(self.root),
                     "--out", str(self.out), "--workers", "2"]
        with closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                CREATE TABLE documents(accession,raw_path,is_main,status,filename);
                CREATE TABLE filings(accession PRIMARY KEY,form);
            """)

    def add(self, n, path="good", *, form="10-K", filename="a.htm", main=1, status="fetched"):
        key = f"0000000000-26-{n:06}" if isinstance(n, int) else n
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("INSERT OR IGNORE INTO filings VALUES(?,?)", (key, form))
            db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (key, path, main, status, filename))
        return key

    def run_command(self, args):
        return subprocess.run([sys.executable, PROGRAM, *args], capture_output=True, text=True)

    def summary(self, result, code, selected, written, failed):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertEqual(json.loads(result.stdout), {
            "selected": selected, "written": written, "failed": failed, "python": sys.version,
        })

    def test_catalog_continues_after_unreadable_page(self):
        bad = self.add(1, "bad")
        good = self.add(2, form="10-Q", filename="b.HTML")
        self.add(3, form="8-K")
        self.add(4, filename="d.xml")
        self.add(5, main=0)
        self.add(6, status="pending")
        (self.root / "bad").write_bytes(b"corrupt")
        (self.root / "good").write_bytes(gzip.compress(b"valid"))
        result = self.run_command(self.args)
        self.summary(result, 1, 2, 1, 1)
        self.assertRegex(result.stderr, rf"^{bad}: BadGzipFile: .+")
        self.assertEqual(set(self.out.iterdir()), {self.out / filing.LOCK_NAME, self.out / f"{good}.json"})
        self.assertEqual(json.loads((self.out / f"{good}.json").read_bytes()), extract("valid"))
        (self.root / "bad").write_bytes(gzip.compress(b"repaired"))
        self.summary(self.run_command(self.args + ["--reuse"]), 0, 2, 2, 0)
        self.assertEqual(json.loads((self.out / f"{bad}.json").read_bytes()), extract("repaired"))

    def test_refusal_and_reuse(self):
        key = self.add(1)
        self.out.mkdir(parents=True)
        target = self.out / f"{key}.json"
        target.write_bytes(b"old")
        stale = ["absent.json", ".also-stale.json"]
        for name in stale:
            (self.out / name).touch()
        result = self.run_command(self.args)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--reuse", result.stderr)
        self.assertEqual(target.read_bytes(), b"old")
        result = self.run_command(self.args + ["--reuse"])
        self.summary(result, 1, 1, 0, 1)
        self.assertFalse(target.exists())
        (self.root / "good").write_bytes(gzip.compress(b"valid"))
        result = self.run_command(self.args + ["--reuse"])
        self.summary(result, 1, 1, 1, 0)
        for name in stale:
            self.assertIn(name, result.stderr)
        self.assertNotIn(target.name, result.stderr)

    def test_refusal_preserves_temporary_file(self):
        key = self.add(1)
        self.out.mkdir(parents=True)
        temp = self.out / f".{key}.json.a1b_2345"
        temp.write_bytes(b"keep")
        unrelated = self.out / f".{key}.json.backup"
        unrelated.touch()
        result = self.run_command(self.args)
        self.summary(result, 1, 1, 0, 1)
        self.assertIn("--reuse", result.stderr)
        self.assertEqual(temp.read_bytes(), b"keep")
        self.assertEqual(set(self.out.iterdir()), {temp, unrelated})

    def test_cleanup_exact_writer_names_and_file_types(self):
        key = self.add(1)
        (self.root / "good").write_bytes(gzip.compress(b"page"))
        self.out.mkdir(parents=True)
        prefix = f".{key}.json."
        valid = self.out / (prefix + "a1b_2345")
        valid.touch()
        neighbors = [
            ".notes.json.abcdefgh", f"{key}.json.abcdefgh", f".{key}.abcdefgh",
            f".{key}Xjson.abcdefgh", f".{key}.jsonXabcdefgh",
            prefix + "abcdefg", prefix + "abcdefghi", prefix + "abcdefg!",
            prefix + "Abcdefgh", prefix + "abcdefgé", prefix + "abcdefg_~",
        ]
        for bad in ["000000000-26-000001", "00000000000-26-000001", "0000000000-2-000001",
                    "0000000000-026-000001", "0000000000-26-00001", "0000000000-26-0000001",
                    key.replace("-", "_"), "９" + key[1:]]:
            neighbors.append(f".{bad}.json.abcdefgh")
        for name in neighbors:
            (self.out / name).write_bytes(b"keep")
        directory = self.out / (prefix + "dir_1234")
        directory.mkdir()
        link = self.out / (prefix + "ijklmnop")
        link.symlink_to(self.root / "good")
        fifo = self.out / (prefix + "qrstuvwx")
        os.mkfifo(fifo)
        self.summary(self.run_command(self.args + ["--reuse"]), 0, 1, 1, 0)
        self.assertFalse(valid.exists())
        self.assertTrue(directory.is_dir())
        self.assertTrue(link.is_symlink())
        self.assertTrue(fifo.is_fifo())
        for name in neighbors:
            with self.subTest(name=name):
                self.assertEqual((self.out / name).read_bytes(), b"keep")

    def test_only_temporary_files_do_not_require_reuse(self):
        key = self.add(1)
        (self.root / "good").write_bytes(gzip.compress(b"page"))
        self.out.mkdir(parents=True)
        temp = self.out / f".{key}.json.a1b_2345"
        temp.touch()
        self.summary(self.run_command(self.args), 0, 1, 1, 0)
        self.assertFalse(temp.exists())

    def test_empty_selection(self):
        self.summary(self.run_command(self.args), 1, 0, 0, 0)

    def test_null_empty_and_truncated_pages(self):
        bad = [(self.add(1, None), "ValueError")]
        for n, data, exc in [(2, b"", "ValueError"), (3, gzip.compress(b""), "ValueError"),
                             (4, gzip.compress(" \t\n ".encode()), "ValueError"),
                             (5, gzip.compress(b"data")[:-3], "EOFError"),
                             (6, gzip.compress(b"data")[:10] + b"\x07" + bytes(8), "error")]:
            (self.root / str(n)).write_bytes(data)
            bad.append((self.add(n, str(n)), exc))
        good = self.add(7)
        (self.root / "good").write_bytes(gzip.compress(b"<p hidden>text</p>"))
        result = self.run_command(self.args)
        self.summary(result, 1, 7, 1, 6)
        for key, exc in bad:
            self.assertRegex(result.stderr, rf"(?m)^{key}: {exc}: .+")
        self.assertEqual(json.loads((self.out / f"{good}.json").read_bytes()), extract(""))

    def test_invalid_and_duplicate_accessions(self):
        first = self.add(1)
        self.add(1, "missing")
        invalid = ["../escaped", "sub/x", "１２３４５６７８９０-12-123456", first + "x", 2.5]
        for key in invalid:
            self.add(key)
        (self.root / "good").write_bytes(gzip.compress(b"first"))
        self.out.mkdir(parents=True)
        escaped = self.out.parent / "escaped.json"
        escaped.write_bytes(b"untouched")
        result = self.run_command(self.args + ["--reuse"])
        self.summary(result, 1, 7, 1, 6)
        for key in [first, *invalid]:
            self.assertIn(f"{key}: ValueError: ", result.stderr)
        self.assertEqual(escaped.read_bytes(), b"untouched")
        self.assertEqual(set(self.out.iterdir()), {self.out / filing.LOCK_NAME, self.out / f"{first}.json"})
        self.assertEqual(json.loads((self.out / f"{first}.json").read_bytes()), extract("first"))

    def test_submissions_bounded_by_worker_count(self):
        for i in range(10):
            self.add(i)
        (self.root / "good").write_bytes(gzip.compress(b"page"))
        outstanding = set()
        high_water = 0
        submit = filing.ProcessPoolExecutor.submit

        def track_submit(pool, *args):
            nonlocal high_water
            future = submit(pool, *args)
            result = future.result
            outstanding.add(future)
            high_water = max(high_water, len(outstanding))

            def consume(*args, **kwargs):
                outstanding.discard(future)
                return result(*args, **kwargs)

            future.result = consume
            return future

        with patch.object(filing.ProcessPoolExecutor, "submit", track_submit), \
             patch.object(sys, "argv", [str(PROGRAM), *self.args]), redirect_stdout(StringIO()):
            self.assertEqual(filing.main(), 0)
        self.assertLessEqual(high_water, 2)

    def test_worker_death_accounts_for_entire_selection(self):
        good = self.add(0)
        keys = [self.add(1, "crash")] + [self.add(i) for i in range(2, 12)]
        for name in ["good", "crash"]:
            (self.root / name).write_bytes(gzip.compress(b"page"))
        self.out.mkdir(parents=True)
        for key in keys:
            (self.out / f"{key}.json").write_text("stale")

        out, err = StringIO(), StringIO()
        args = [str(PROGRAM), *self.args[:-1], "1", "--reuse"]
        with patch.object(filing, "stage_catalog_page", stage_then_crash), patch.object(sys, "argv", args), \
             redirect_stdout(out), redirect_stderr(err):
            code = filing.main()
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue()), {
            "selected": 12, "written": 1, "failed": 11, "python": sys.version,
        })
        for key in keys:
            self.assertIn(f"{key}: BrokenProcessPool: ", err.getvalue())
        self.assertTrue((self.out / f"{good}.json").is_file())
        self.assertFalse((self.out / f"{keys[0]}.json").exists())
        for key in keys[1:]:
            target = self.out / f"{key}.json"
            self.assertEqual(target.read_bytes(), b"stale")
            self.assertIn(f"not written: {target}", err.getvalue())

    def test_worker_death_before_attempt_preserves_submitted_target(self):
        key = self.add(1)
        self.out.mkdir(parents=True)
        target = self.out / f"{key}.json"
        target.write_bytes(b"prior")
        out, err = StringIO(), StringIO()
        with patch.object(filing, "init_worker", crash_during_init), \
             patch.object(sys, "argv", [str(PROGRAM), *self.args, "--reuse"]), \
             redirect_stdout(out), redirect_stderr(err):
            code = filing.main()
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["failed"], 1)
        self.assertIn(f"{key}: BrokenProcessPool:", err.getvalue())
        self.assertIn(f"not written: {target}", err.getvalue())
        self.assertEqual(target.read_bytes(), b"prior")

    @contextmanager
    def blocked_run(self):
        fifo = self.root / "slow"
        os.mkfifo(fifo)
        proc = subprocess.Popen([sys.executable, PROGRAM, *self.args[:-1], "1", "--reuse"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                    break
                except OSError as exc:
                    if exc.errno != errno.ENXIO or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            try:
                yield proc, writer
            finally:
                os.close(writer)
                if proc.poll() is None:
                    proc.wait(timeout=4)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            fifo.unlink()

    def test_interrupt_counts_and_preserves_unattempted_pages(self):
        good = self.add(0)
        slow = self.add(1, "slow")
        later = [self.add(i) for i in range(2, 10)]
        (self.root / "good").write_bytes(gzip.compress(b"new"))
        self.out.mkdir(parents=True)
        for group in [False, True]:
            with self.subTest(group=group):
                for key in [good, slow, *later]:
                    (self.out / f"{key}.json").write_bytes(b"old")
                with self.blocked_run() as (proc, _):
                    (os.killpg if group else os.kill)(proc.pid, signal.SIGINT)
                    stdout, stderr = proc.communicate(timeout=4)
                self.summary(subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr),
                             130, 10, 1, 9)
                self.assertNotIn("Traceback", stderr)
                self.assertEqual(json.loads((self.out / f"{good}.json").read_bytes()), extract("new"))
                self.assertFalse((self.out / f"{slow}.json").exists())
                for key in later:
                    self.assertIn(key, stderr)
                    self.assertEqual((self.out / f"{key}.json").read_bytes(), b"old")

    def test_interrupt_at_atomic_rename_counts_published_target(self):
        first, second = self.add(1), self.add(2)
        (self.root / "good").write_bytes(gzip.compress(b"page"))
        replace = os.replace

        def interrupt_after_replace(source, target):
            replace(source, target)
            signal.raise_signal(signal.SIGINT)

        out, err = StringIO(), StringIO()
        with patch.object(os, "replace", interrupt_after_replace), \
             patch.object(sys, "argv", [str(PROGRAM), *self.args[:-1], "1"]), \
             redirect_stdout(out), redirect_stderr(err):
            code = filing.main()
        self.assertEqual(code, 130)
        self.assertEqual(json.loads(out.getvalue()), {
            "selected": 2, "written": 1, "failed": 1, "python": sys.version,
        })
        self.assertEqual(json.loads((self.out / f"{first}.json").read_bytes()), extract("page"))
        self.assertFalse((self.out / f"{second}.json").exists())
        self.assertIn(second, err.getvalue())

    def test_concurrent_run_cannot_clean_active_directory(self):
        key = self.add(1, "slow")
        with self.blocked_run() as (proc, writer):
            temp = self.out / f".{key}.json.a1b_2345"
            temp.write_bytes(b"in progress")
            # The contender has a readable input so a missing lock fails immediately.
            other = self.root / "other"
            other.mkdir()
            (other / "slow").write_bytes(gzip.compress(b"other"))
            args = self.args.copy()
            args[args.index("--root") + 1] = str(other)
            before = {p.name: p.read_bytes() for p in self.out.iterdir()}
            result = self.run_command(args + ["--reuse"])
            self.summary(result, 1, 1, 0, 1)
            self.assertIn("lock", result.stderr.lower())
            self.assertIn(str(proc.pid), result.stderr)
            self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, before)
            os.write(writer, gzip.compress(b"first"))
        self.assertEqual(proc.returncode, 0)
        self.summary(self.run_command(args + ["--reuse"]), 0, 1, 1, 0)
        self.assertFalse(temp.exists())

    def test_large_span_json_and_unexpected_page_error(self):
        big = self.add(1, "span")
        bad = self.add(2, "huge")
        digits = "1" * 5000
        (self.root / "span").write_bytes(gzip.compress(f'<table><td colspan="{digits}">'.encode()))
        (self.root / "huge").write_bytes(gzip.compress((INSTANT + tagged("1e30000000")).encode()))
        result = self.run_command(self.args)
        self.summary(result, 1, 2, 1, 1)
        self.assertIn(f"{bad}: ValueError: ", result.stderr)
        self.assertIn(f'"colspan":{digits},'.encode(), (self.out / f"{big}.json").read_bytes())

    def test_single_page_encoding_and_replacement(self):
        source, target = self.root / "page.gz", self.root / "out.json"
        source.write_bytes(gzip.compress(b'\xff&#153;'))
        target.write_bytes(b"previous")
        result = self.run_command([source, target])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target.read_bytes(),
                         '{"blocks":[{"kind":"prose","text":"�™","figures":[]}],"figures":[]}'.encode())
        self.assertEqual(set(self.root.iterdir()), {self.catalog, source, target})

    def test_unanticipated_exception_in_page_handler(self):
        with patch.object(filing, "write_page", side_effect=LookupError("injected")):
            self.assertEqual(filing.process_page(self.root / "page", self.root / "target"),
                             "LookupError: injected")

    def test_single_page_failure(self):
        target = self.root / "target"
        result = self.run_command([self.root / "missing", target])
        self.assertEqual(result.returncode, 1)
        self.assertFalse(target.exists())

    def test_unopenable_catalog(self):
        missing = self.root / "missing"
        result = self.run_command(["--catalog", missing, "--root", self.root, "--out", self.out])
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.strip())
        self.assertFalse(missing.exists())
        self.assertFalse(self.out.exists())

    def test_catalog_connection_is_read_only(self):
        connect = sqlite3.connect

        def check_connection(*args, **kwargs):
            db = connect(*args, **kwargs)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE write_probe(id)")
            return db

        with patch.object(sqlite3, "connect", check_connection), \
             patch.object(sys, "argv", [str(PROGRAM), *self.args]), redirect_stdout(StringIO()):
            self.assertEqual(filing.main(), 1)

    def test_zero_workers(self):
        result = self.run_command(self.args + ["--workers", "0"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--workers", result.stderr)

    def test_partial_write_preserves_target_and_cleans_temp(self):
        source, target = self.root / "page.gz", self.root / "target.json"
        source.write_bytes(gzip.compress(b"page"))
        for previous in [None, b"previous"]:
            with self.subTest(previous=previous):
                if previous is not None:
                    target.write_bytes(previous)

                def fail_dump(obj, stream, **kwargs):
                    self.assertEqual(Path(stream.name).parent, target.parent)
                    stream.write("{")
                    stream.flush()
                    self.assertEqual(target.read_bytes() if target.exists() else None, previous)
                    raise OSError("injected write failure")

                with patch.object(json, "dump", fail_dump), self.assertRaises(OSError):
                    filing.write_page(source, target)
                self.assertEqual(target.read_bytes() if target.exists() else None, previous)
                expected = {self.catalog, source}
                if previous is not None:
                    expected.add(target)
                self.assertEqual(set(self.root.iterdir()), expected)

    def test_fsync_before_publication_and_mode(self):
        source, target = self.root / "page.gz", self.root / "target.json"
        source.write_bytes(gzip.compress(b"page"))
        def check_sync(fd):
            self.assertFalse(target.exists())
            self.assertGreater(os.fstat(fd).st_size, 0)

        with patch.object(os, "fsync", side_effect=check_sync) as sync:
            filing.write_page(source, target)
        sync.assert_called_once()
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_python_version_guard(self):
        for version in [(3, 13), (3, 15)]:
            with self.subTest(version=version), patch.object(sys, "version_info", version), \
                 self.assertRaisesRegex(SystemExit, r"Python 3\.14"):
                filing.main()
