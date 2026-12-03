"""Inputs from old build-phase proofs that reported defects the design later ruled were not.

Each test pins dev's behaviour on the proof's exact input so the question stays answered.
"""
import unittest

from filingqa import search


class TextKeyProofTests(unittest.TestCase):
    def test_a_passage_that_starts_after_a_cut_has_the_key_of_its_stripped_text(self):
        # Ruling 82 (design-v1-s2): text_key strips the ends; SE7's spec is re.sub(r"\s+", " ", text).strip().casefold().
        self.assertEqual(search.text_key(" Revenue  grew.\n"), search.text_key("revenue grew."))
        self.assertEqual(search.text_key(" Revenue grew."), search.text_key("Revenue grew."))


class ReadPeriodProofTests(unittest.TestCase):
    def test_a_punctuation_mark_between_a_marker_and_its_year_cuts_the_reading(self):
        # Ruling 84 (design-v1-s2): SE11's part C rule has [^.?,;] between `fiscal`/`fy`/a quarter and the year.
        self.assertEqual(search.read_period("2023 and the fiscal year ended Sept. 27, 2025"), "2023")
        self.assertEqual(search.read_period("Q3, fiscal 2025"), "FY2025")


if __name__ == "__main__":
    unittest.main()
