"""A prose mention that rounds a table figure is not a conflict.

Merck's 2025 10-K prints depreciation of 2,104 (million) in the cash-flow statement and says
"$2.1 billion" in a note; both are tagged us-gaap:Depreciation for 2024 and so form one fact.
derive_facts keeps the table value when every table figure agrees and every prose figure is
that value rounded to the prose figure's own precision. Any other disagreement stays a conflict.

Figures are inserted straight into the figure and unit tables of an in-memory store.
"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402

ACC = "0000310158-26-000063"
TAG = "us-gaap:Depreciation"
TABLE, PROSE, HIDDEN = (95, 6, 4), (96, None, None), (None, None, None)


def derive(*figures):
    """figures: (place, value) pairs; place is TABLE, PROSE or HIDDEN. Returns (value, conflict)."""
    db = sqlite3.connect(":memory:")
    store.create_schema(db)
    db.execute("""INSERT INTO unit (accession, unit_id, numerator, denominator, label, conflict)
                  VALUES (?, 'usd', '[[\"http://www.xbrl.org/2003/iso4217\",\"USD\"]]', '[]', 'USD', 0)""",
               (ACC,))
    for ordinal, ((block, row, position), value) in enumerate(figures):
        db.execute(
            """INSERT INTO figure (accession, ordinal, block, row, position, list_position, name,
                                   unit_id, visible, value, skip, period_start, period_end, members)
               VALUES (?, ?, ?, ?, ?, 0, ?, 'usd', ?, ?, NULL, '2024-01-01', '2024-12-31', '[]')""",
            (ACC, ordinal, block, row, position, TAG, int(block is not None), value),
        )
    store.derive_facts(db, ACC)
    rows = db.execute("SELECT value, conflict FROM fact").fetchall()
    figures_linked = db.execute("SELECT COUNT(*) FROM fact_figure").fetchone()[0]
    db.close()
    assert len(rows) == 1 and figures_linked == len(figures)
    return rows[0]


class RoundedProseTests(unittest.TestCase):
    def test_merck_depreciation_keeps_the_table_value(self):
        self.assertEqual(derive((TABLE, "2104000000"), (PROSE, "2100000000")), ("2104000000", 0))

    def test_the_table_value_wins_whichever_figure_comes_first(self):
        self.assertEqual(derive((PROSE, "2100000000"), (TABLE, "2104000000")), ("2104000000", 0))

    def test_several_prose_roundings_and_repeated_table_figures_agree(self):
        self.assertEqual(derive((TABLE, "2104000000"), (PROSE, "2000000000"), (PROSE, "2100000000"),
                                (TABLE, "2104000000")), ("2104000000", 0))

    def test_half_a_unit_away_still_agrees(self):
        self.assertEqual(derive((TABLE, "2150000000"), (PROSE, "2100000000")), ("2150000000", 0))

    def test_a_prose_figure_that_is_not_the_rounding_is_a_conflict(self):
        self.assertEqual(derive((TABLE, "2104000000"), (PROSE, "2200000000")), (None, 1))

    def test_a_prose_figure_as_precise_as_the_table_must_equal_it(self):
        self.assertEqual(derive((TABLE, "2104000000"), (PROSE, "2105000000")), (None, 1))

    def test_two_table_figures_that_differ_stay_a_conflict(self):
        self.assertEqual(derive((TABLE, "2104000000"), (TABLE, "2105000000"), (PROSE, "2100000000")),
                         (None, 1))

    def test_prose_figures_without_a_table_figure_stay_a_conflict(self):
        self.assertEqual(derive((PROSE, "2104000000"), (PROSE, "2100000000")), (None, 1))

    def test_a_hidden_figure_is_not_treated_as_rounded_prose(self):
        self.assertEqual(derive((TABLE, "2104000000"), (HIDDEN, "2100000000")), (None, 1))

    def test_figures_that_agree_are_unchanged(self):
        self.assertEqual(derive((TABLE, "2104000000"), (PROSE, "2104000000")), ("2104000000", 0))


if __name__ == "__main__":
    unittest.main()
