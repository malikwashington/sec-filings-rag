"""A table that rounds a more precise prose figure is not a conflict either.

FactSet's 10-K prints options outstanding as 2,089 (thousands) in a table and 2,089,231 in the
text; both are tagged as one fact. The table value is the prose value rounded to the last digit
the cell prints, so derive_facts keeps the table value. The cell's printed precision is read from
its text; when the cell holds anything but the number, no rounding is assumed.

Figures and cells are inserted straight into an in-memory store.
"""
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402

ACC = "0001013237-22-000159"
TAG = "us-gaap:ShareBasedCompensationArrangementByShareBasedPaymentAwardOptionsOutstandingNumber"


def table(value, text):
    return ("table", value, text)


def prose(value):
    return ("prose", value, None)


def derive(*figures):
    """figures: table(value, cell text) or prose(value). Returns (value, conflict)."""
    db = sqlite3.connect(":memory:")
    store.create_schema(db)
    db.execute("""INSERT INTO unit (accession, unit_id, numerator, denominator, label, conflict)
                  VALUES (?, 'shares', '[[\"http://www.xbrl.org/2003/instance\",\"shares\"]]', '[]', 'shares', 0)""",
               (ACC,))
    for ordinal, (place, value, text) in enumerate(figures):
        block, row, position = (10, ordinal, 1) if place == "table" else (20 + ordinal, None, None)
        if place == "table":
            db.execute("INSERT INTO cell VALUES (?, ?, ?, ?, 1, 1, ?)", (ACC, block, row, position, text))
        db.execute(
            """INSERT INTO figure (accession, ordinal, block, row, position, list_position, name,
                                   unit_id, visible, value, skip, period_start, period_end, members)
               VALUES (?, ?, ?, ?, ?, 0, ?, 'shares', 1, ?, NULL, NULL, '2022-08-31', '[]')""",
            (ACC, ordinal, block, row, position, TAG, value),
        )
    store.derive_facts(db, ACC)
    rows = db.execute("SELECT value, conflict FROM fact").fetchall()
    db.close()
    assert len(rows) == 1
    return rows[0]


class ReverseRoundingTests(unittest.TestCase):
    def test_factset_options_outstanding_keep_the_table_value(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2089231")), ("2089000", 0))

    def test_the_order_of_the_figures_does_not_matter(self):
        self.assertEqual(derive(prose("2089231"), table("2089000", "2,089")), ("2089000", 0))

    def test_a_table_that_is_not_the_rounding_of_the_prose_is_a_conflict(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2091500")), (None, 1))

    def test_half_a_unit_away_agrees(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2089500")), ("2089000", 0))
        self.assertEqual(derive(table("2089000", "2,089"), prose("2088500")), ("2089000", 0))

    def test_just_over_half_a_unit_away_is_a_conflict(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2089501")), (None, 1))
        self.assertEqual(derive(table("2089000", "2,089"), prose("2088499")), (None, 1))

    def test_a_decimal_cell_prints_to_its_last_decimal(self):
        # "2.1" (millions) prints to the hundred thousand: it rounds prose within 50,000 of it.
        self.assertEqual(derive(table("2100000", "2.1"), prose("2049000")), (None, 1))
        self.assertEqual(derive(table("2100000", "2.1"), prose("2051000")), ("2100000", 0))

    def test_a_cell_holding_more_than_the_number_assumes_no_rounding(self):
        self.assertEqual(derive(table("2089000", "2,089 (a)"), prose("2089231")), (None, 1))

    def test_table_and_prose_at_the_same_precision_must_be_equal(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2088000")), (None, 1))

    def test_coarser_prose_still_agrees_with_a_finer_table(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2100000")), ("2089000", 0))

    def test_rounding_both_ways_in_one_fact_keeps_the_table_value(self):
        self.assertEqual(derive(table("2089000", "2,089"), prose("2089231"), prose("2100000")),
                         ("2089000", 0))


class NegativeInParenthesesTests(unittest.TestCase):
    def test_a_parenthesised_whole_number_prints_to_the_thousand(self):
        self.assertEqual(store._printed_exponent("-1234000", "(1,234)"), 3)

    def test_a_parenthesised_decimal_prints_to_the_hundred_thousand(self):
        self.assertEqual(store._printed_exponent("-1200000", "(1.2)"), 5)

    def test_a_parenthesised_dollar_figure_is_read_the_same(self):
        self.assertEqual(store._printed_exponent("-1234000", "($1,234)"), 3)

    def test_a_negative_table_value_in_parentheses_keeps_the_table_value_over_rounded_prose(self):
        self.assertEqual(derive(table("-2089000", "(2,089)"), prose("-2089231")), ("-2089000", 0))

    def test_a_negative_decimal_cell_rounds_prose_within_half_a_unit(self):
        self.assertEqual(derive(table("-2100000", "(2.1)"), prose("-2051000")), ("-2100000", 0))
        self.assertEqual(derive(table("-2100000", "(2.1)"), prose("-2049000")), (None, 1))


if __name__ == "__main__":
    unittest.main()
