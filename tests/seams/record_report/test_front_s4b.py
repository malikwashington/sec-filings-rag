"""The record takes the label, display and location from the accepted printed occurrence."""
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts, record, store  # noqa: E402
from tests.support.s1 import ACC2, make_corpus, make_filing  # noqa: E402


def operating_income_table(label, digits, scale, suffix=""):
    return f"""<table><tr><td>{label}</td><td>
<ix:nonFraction name="us-gaap:OperatingIncomeLoss" contextRef="current"
 unitRef="usd" scale="{scale}">{digits}</ix:nonFraction>{suffix}</td></tr></table>"""


class RecordReportFrontS4bTests(unittest.TestCase):
    def test_fact_display_and_label_come_from_the_same_statement_cell(self):
        for suffix, display, scale, source in (
            ("", "8,127", "millions", "cell"),
            (" (a)", "8,127,000,000", "units", "tag"),
        ):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                # Both occurrences have the same fact identity and a passing label.
                # Only the later one is in the income statement.
                outside = operating_income_table("Operating profit", "8,127,000", 3)
                inside = operating_income_table("Operating income (Note 6)", "8,127", 6, suffix)
                filing = make_filing(ACC2, extra_body=outside + "<p>CONSOLIDATED STATEMENTS OF INCOME</p>" + inside)
                corpus = make_corpus(root / "corpus", [filing])
                path = root / "store.sqlite"
                with corpus.patched():
                    store.load(corpus.extractions, path, [ACC2])
                with closing(store.open_store(path)) as db:
                    item, = facts.get_facts(db, ["NVDA"], "operating_income", "year", "2026-01-25", ["10-K"])
                    self.assertNotIn("label", item)
                    cells = db.execute("""
                        SELECT f.block, f.row, f.position FROM figure AS f
                        JOIN fact_figure AS link ON link.ordinal=f.ordinal
                        WHERE f.accession=? AND link.fact_id=? ORDER BY f.ordinal
                    """, (ACC2, item["handle"])).fetchall()
                    self.assertEqual(len(cells), 2)
                    rendered = record.render_fact(db, item)
                self.assertIn("label", rendered)
                self.assertEqual(rendered["label"], "Operating income (Note 6)")
                self.assertEqual(rendered["location"], dict(zip(("block", "row", "position"), cells[1])))
                self.assertEqual((rendered["display"], rendered["scale"], rendered["display_source"]),
                                 (display, scale, source))
                self.assertEqual(rendered["value"], "8127000000")
