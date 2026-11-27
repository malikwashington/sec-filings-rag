import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import page_truth as pt  # noqa: E402

HEADER = """<ix:header><ix:resources>
<xbrli:context id="q3"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:startDate>2023-07-31</xbrli:startDate><xbrli:endDate>2023-10-29</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="dc"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">nvda:DataCenterMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
<xbrli:period><xbrli:startDate>2023-07-31</xbrli:startDate><xbrli:endDate>2023-10-29</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="bs"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:instant>2023-10-29</xbrli:instant></xbrli:period></xbrli:context>
</ix:resources></ix:header>"""


def page(body: str) -> pt.PageTruth:
    return pt.read_page(f"<html><head><title>10-Q</title></head><body><div style='display: none'>{HEADER}</div>{body}</body></html>")


def figure(text: str, context: str = "q3", **attrs: str) -> str:
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<ix:nonFraction name="us-gaap:Revenues" contextRef="{context}" unitRef="usd"{extra}>{text}</ix:nonFraction>'


def prose(truth: pt.PageTruth) -> list[list[str]]:
    return [b.words for b in truth.blocks if b.kind == "prose"]


class FigureValue(unittest.TestCase):
    def test_scale_multiplies_the_printed_number(self):
        self.assertEqual(pt.figure_value("18,120", "ixt:num-dot-decimal", "6", None), (Decimal("18120000000"), None))

    def test_a_negative_scale_divides(self):
        self.assertEqual(pt.figure_value("25", None, "-2", None), (Decimal("0.25"), None))

    def test_sign_attribute_negates(self):
        self.assertEqual(pt.figure_value("42", None, "0", "-"), (Decimal("-42"), None))

    def test_no_sign_attribute_leaves_the_number_positive(self):
        self.assertEqual(pt.figure_value("42", None, "0", None), (Decimal("42"), None))

    def test_comma_decimal_formats_read_a_european_number(self):
        for fmt in ("ixt:numcommadecimal", "ixt:num-comma-decimal", "ixt:numdotcomma"):
            self.assertEqual(pt.figure_value("1.234,5", fmt, None, None), (Decimal("1234.5"), None))

    def test_the_old_name_numcommadot_means_comma_thousands_and_dot_decimal(self):
        self.assertEqual(pt.figure_value("1,234.56", "ixt:numcommadot", None, None), (Decimal("1234.56"), None))

    def test_a_dash_tagged_as_zero_is_zero(self):
        for fmt in ("ixt:fixed-zero", "ixt:zerodash"):
            self.assertEqual(pt.figure_value("—", fmt, "6", None), (Decimal(0), None))

    def test_a_number_written_as_a_word_is_not_guessed(self):
        self.assertEqual(pt.figure_value("three", "ixt-sec:numwordsen", None, None), (None, "format_unsupported"))

    def test_text_that_is_not_a_number_is_unparsable(self):
        for text in ("n/a", "", "NaN", "Infinity"):
            self.assertEqual(pt.figure_value(text, None, None, None), (None, "unparsable"))

    def test_an_absurd_or_broken_scale_is_unparsable_not_a_crash(self):
        for scale in ("999999999999", "six"):
            self.assertEqual(pt.figure_value("1", None, scale, None), (None, "unparsable"))


class Words(unittest.TestCase):
    def test_the_head_and_the_hidden_header_are_not_seen(self):
        self.assertEqual(prose(page("<p>Revenue was strong.</p><script>var x = 1;</script>")), [["Revenue", "was", "strong."]])

    def test_text_split_across_inline_elements_is_one_word(self):
        self.assertEqual(prose(page("<p>Re<span>sul</span>ts of <b>op</b>erations</p>")), [["Results", "of", "operations"]])

    def test_a_block_boundary_ends_a_word(self):
        self.assertEqual(prose(page("<div>Revenue</div><div>18,120</div>")), [["Revenue", "18,120"]])

    def test_a_line_break_ends_a_word(self):
        self.assertEqual(prose(page("<p>line one<br>line two</p>")), [["line", "one", "line", "two"]])

    def test_a_non_breaking_space_ends_a_word(self):
        self.assertEqual(prose(page("<p>200&#160;million</p>")), [["200", "million"]])

    def test_zero_width_characters_are_dropped(self):
        self.assertEqual(prose(page("<p>Rev​enue​</p><p>​</p>")), [["Revenue"]])

    def test_a_character_reference_is_read_as_a_browser_reads_it(self):
        self.assertEqual(prose(page("<p>Brand&#153; &amp; Co</p>")), [["Brand™", "&", "Co"]])

    def test_hidden_by_attribute_or_style_is_not_seen(self):
        body = ("<div hidden>a</div><div style='visibility: hidden'>b</div>"
                "<div style='display:none'>c<br>d</div><p>shown</p>")
        self.assertEqual(prose(page(body)), [["shown"]])

    def test_a_stray_end_tag_does_not_unhide_hidden_text(self):
        self.assertEqual(prose(page("<div style='display:none'></span>still hidden</div><p>shown</p>")), [["shown"]])

    def test_an_element_with_no_end_tag_does_not_hide_what_follows_it(self):
        self.assertEqual(prose(page("<p><img hidden>shown</p><p><input style='display:none'>also shown</p>")),
                         [["shown", "also", "shown"]])

    def test_hidden_text_between_two_parts_of_a_word_does_not_split_it(self):
        self.assertEqual(prose(page("<p>Rev<span style='display:none'> x </span>enue</p>")), [["Revenue"]])

    def test_html_header_element_is_seen(self):
        self.assertEqual(prose(page("<header>Form 10-Q</header>")), [["Form", "10-Q"]])


class Tables(unittest.TestCase):
    TABLE = ("<p>Before</p><table><tr><td colspan='2'>Three months</td></tr>"
             f"<tr><td>Revenue</td><td>{figure('18,120', scale='6')}</td></tr></table><p>After</p>")

    def test_a_table_splits_the_prose_into_runs(self):
        truth = page(self.TABLE)
        self.assertEqual([b.kind for b in truth.blocks], ["prose", "table", "prose"])
        self.assertEqual(prose(truth), [["Before"], ["After"]])

    def test_cells_keep_their_spans_words_and_figures(self):
        rows = page(self.TABLE).blocks[1].rows
        self.assertEqual([[(c.colspan, c.words, c.figures) for c in row] for row in rows],
                         [[(2, ["Three", "months"], [])], [(1, ["Revenue"], []), (1, ["18,120"], [0])]])

    def test_a_figure_outside_a_table_belongs_to_its_prose_run(self):
        truth = page(f"<p>Revenue was {figure('18,120')} million.</p>")
        self.assertEqual((truth.blocks[0].words, truth.blocks[0].figures), (["Revenue", "was", "18,120", "million."], [0]))

    def test_an_empty_row_and_an_empty_cell_are_kept(self):
        rows = page("<table><tr></tr><tr><td></td><td>x</td></tr></table>").blocks[0].rows
        self.assertEqual([len(r) for r in rows], [0, 2])

    def test_a_nested_table_is_part_of_its_cell(self):
        truth = page("<table><tr><td>outer <table><tr><td>inner</td></tr></table></td><td>next</td></tr></table>")
        self.assertEqual(len(truth.blocks), 1)
        self.assertEqual([c.words for c in truth.blocks[0].rows[0]], [["outer", "inner"], ["next"]])
        self.assertEqual(truth.nested_tables, 1)

    def test_a_header_cell_is_a_cell(self):
        rows = page("<table><tr><th colspan='2'>Year</th></tr><tr><td>a</td><td>b</td></tr></table>").blocks[0].rows
        self.assertEqual([[(c.colspan, c.words) for c in r] for r in rows], [[(2, ["Year"])], [(1, ["a"]), (1, ["b"])]])

    def test_a_figure_in_a_table_but_outside_its_cells_goes_to_the_next_prose_run(self):
        truth = page(f"<table><caption>{figure('7')}</caption><tr><td>x</td></tr></table><p>after</p>")
        self.assertEqual([(b.kind, b.figures) for b in truth.blocks], [("table", []), ("prose", [0])])

    def test_a_hidden_row_is_not_a_row(self):
        rows = page("<table><tr style='display:none'><td>gone</td></tr><tr><td>kept</td></tr></table>").blocks[0].rows
        self.assertEqual([[c.words for c in r] for r in rows], [[["kept"]]])

    def test_text_outside_cells_is_counted_and_in_no_block(self):
        truth = page("<table><caption>Table one</caption><tr><td>x</td></tr></table>")
        self.assertEqual(truth.words_outside_cells, 2)
        self.assertEqual([c.words for c in truth.blocks[0].rows[0]], [["x"]])

    def test_grid_columns_follow_colspans(self):
        rows = page("<table><tr><td colspan='3'>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>").blocks[0].rows
        self.assertEqual([[c.column for c in r] for r in rows], [[0, 3], [0, 1]])

    def test_a_cell_spanning_rows_pushes_the_next_row_right(self):
        rows = page("<table><tr><td rowspan='2'>a</td><td>b</td></tr><tr><td>c</td></tr><tr><td>d</td></tr></table>").blocks[0].rows
        self.assertEqual([[c.column for c in r] for r in rows], [[0, 1], [1], [0]])

    def test_a_span_that_is_not_a_positive_number_is_one(self):
        rows = page("<table><tr><td colspan='0'>a</td><td colspan='x'>b</td></tr></table>").blocks[0].rows
        self.assertEqual([(c.colspan, c.column) for c in rows[0]], [(1, 0), (1, 1)])


class Figures(unittest.TestCase):
    def test_a_figure_gets_its_period_from_its_context(self):
        f = page(f"<p>{figure('18,120', scale='6')}</p>").figures[0]
        self.assertEqual((f.value, f.skip, f.printed, f.unit_ref), (Decimal("18120000000"), None, "18,120", "usd"))
        self.assertEqual((f.context.period_start, f.context.period_end, f.context.members), ("2023-07-31", "2023-10-29", ()))

    def test_a_point_in_time_context_has_no_start(self):
        c = page(figure("5", context="bs")).figures[0].context
        self.assertEqual((c.period_start, c.period_end), (None, "2023-10-29"))

    def test_breakdown_members_are_read_from_the_context(self):
        self.assertEqual(page(figure("14,514", context="dc")).figures[0].context.members,
                         (("us-gaap:StatementBusinessSegmentsAxis", "nvda:DataCenterMember"),))

    def test_ordinals_count_figures_in_page_order(self):
        truth = page(figure("1") + "<p>between</p>" + figure("2"))
        self.assertEqual([(f.ordinal, f.printed) for f in truth.figures], [(0, "1"), (1, "2")])

    def test_an_unknown_context_is_a_skip_not_a_value(self):
        f = page(figure("7", context="nowhere")).figures[0]
        self.assertEqual((f.value, f.skip), (None, "no_context"))

    def test_a_nil_figure_is_a_skip_whatever_the_prefix(self):
        for attr in ("xsi:nil", "xs:nil"):
            f = page(figure("", **{attr: "true"})).figures[0]
            self.assertEqual((f.value, f.skip), (None, "nil"))

    def test_a_hidden_figure_is_listed_unseen_and_in_no_block(self):
        truth = page(f"<div style='display:none'>{figure('9')}</div><p>shown</p>")
        self.assertFalse(truth.figures[0].visible)
        self.assertEqual([(b.words, b.figures) for b in truth.blocks], [(["shown"], [])])

    def test_other_namespace_prefixes_are_read_the_same(self):
        markup = ("<html><body><IX:header><x:context id='c'><x:period><x:instant>2024-01-01</x:instant></x:period></x:context></IX:header>"
                  "<p><j:nonFraction name='n' contextRef='c'>7</j:nonFraction></p></body></html>")
        f = pt.read_page(markup).figures[0]
        self.assertEqual((f.value, f.context.period_end), (Decimal(7), "2024-01-01"))


if __name__ == "__main__":
    unittest.main()
