"""CK10. Rejection details describe the literals that actually failed the check."""
import unittest

from filingqa.check import check
from tests.filingqa.check.test_check import EVIDENCE, TEXT, claim, reply_with


class RejectionDetailTests(unittest.TestCase):
    def rejected(self, reason, *parts, evidence=EVIDENCE, **kwargs):
        result = check(reply_with(claim(*parts)), evidence, **kwargs)
        self.assertEqual(result["sections"], [])
        entry, = result["rejected"]
        self.assertEqual(entry["reason"], reason)
        self.assertEqual(entry["parts"], list(parts))
        return entry

    def test_all_three_without_count(self):
        entry = self.rejected("literal_number", {"text": "Regulation matters to all three."},
                              {"ref": TEXT}, company_count=None)
        self.assertEqual(entry["matched"], ["three"])

    def test_number_words_and_digits_in_text_order(self):
        entry = self.rejected("literal_number", {"text": "TWO risks and One restriction "},
                              {"ref": TEXT}, {"text": "across 12 sites and TWO regions."})
        self.assertEqual(entry["matched"], ["two", "one", "12", "two"])

    def test_whole_figures_keep_their_spelling(self):
        for text, expected in (
            ("Revenue was $21.5 billion.", "$21.5 billion"),
            ("Revenue rose 15%.", "15%"),
            ("Volume was 1,234.", "1,234"),
            ("Volume was 1,234 million.", "1,234 million"),
            ("Revenue was $21.5 BILLION.", "$21.5 BILLION"),
            ("The margin was 15 Percent.", "15 Percent"),
        ):
            with self.subTest(text=text):
                entry = self.rejected("literal_number", {"text": text}, {"ref": TEXT})
                self.assertEqual(entry["matched"], [expected])

    def test_word_and_currency_figure_in_one_sentence(self):
        entry = self.rejected("literal_number", {"text": "All THREE reported $21.5 billion."},
                              {"ref": TEXT}, company_count=None)
        self.assertEqual(entry["matched"], ["three", "$21.5 billion"])

    def test_hyphenated_number_is_one_lowercase_match_with_its_suffix(self):
        for text, expected in (
            ("They operate twenty-one sites.", "twenty-one"),
            ("They operate FoRtY-TwO sites.", "forty-two"),
            ("They operate ninety-nine sites.", "ninety-nine"),
            ("Volume was twenty-one million.", "twenty-one million"),
            ("Volume was TWENTY-ONE MILLION.", "twenty-one MILLION"),
        ):
            with self.subTest(text=text):
                entry = self.rejected("literal_number", {"text": text}, {"ref": TEXT})
                self.assertEqual(entry["matched"], [expected])

    def test_space_separated_number_words_match_individually(self):
        entry = self.rejected("literal_number", {"text": "They operate twenty one sites."},
                              {"ref": TEXT})
        self.assertEqual(entry["matched"], ["twenty", "one"])

    def test_one_time_and_one_off_claims_are_kept(self):
        for adjective in ("one-time", "one-off", "One-time", "ONE-OFF", "One-Time", "one-offs", "ONE-OFFS"):
            with self.subTest(adjective=adjective):
                parts = [{"text": f"A {adjective} charge."}, {"ref": TEXT}]
                reply = reply_with(claim(*parts))
                result = check(reply, EVIDENCE)
                self.assertEqual(result["outcome"], "answered")
                self.assertEqual(result["rejected"], [])
                self.assertEqual(result["sections"], reply["sections"])

    def test_two_year_and_three_month_are_quantities_and_stay_rejected(self):
        for text, expected in (("A two-year program.", "two"), ("A three-month period.", "three"),
                               ("A Two-Year program.", "two"), ("A THREE-MONTH period.", "three")):
            with self.subTest(text=text):
                entry = self.rejected("literal_number", {"text": text}, {"ref": TEXT})
                self.assertEqual(entry["matched"], [expected])

    def test_one_alone_is_a_literal_number(self):
        entry = self.rejected("literal_number", {"text": "one"}, {"ref": TEXT})
        self.assertEqual(entry["matched"], ["one"])

    def test_only_the_amount_matches_in_a_one_time_or_one_off_charge(self):
        for adjective in ("one-time", "one-off", "One-time", "ONE-OFF"):
            with self.subTest(adjective=adjective):
                entry = self.rejected("literal_number",
                                      {"text": f"A {adjective} charge of $21.5 billion."},
                                      {"ref": TEXT})
                self.assertEqual(entry["matched"], ["$21.5 billion"])

    def test_year_ranges_match_both_years(self):
        for text in ("2024-2025", "FY2024-2025"):
            with self.subTest(text=text):
                entry = self.rejected("literal_number", {"text": text}, {"ref": TEXT})
                self.assertEqual(entry["matched"], ["2024", "2025"])

    def test_duration_range_matches_both_endpoints(self):
        entry = self.rejected("literal_number", {"text": "from 3-5 years"}, {"ref": TEXT})
        self.assertEqual(entry["matched"], ["3", "5"])

    def test_leading_negative_percentage_keeps_its_sign(self):
        entry = self.rejected("literal_number", {"text": "-5%"}, {"ref": TEXT})
        self.assertEqual(entry["matched"], ["-5%"])

    def test_compounds_keep_text_order_and_duplicates_among_other_numbers(self):
        entry = self.rejected("literal_number",
                              {"text": "At forty-two sites, costs rose 15%."}, {"ref": TEXT},
                              {"text": " Of those sites, three grew and FORTY-TWO stayed open."})
        self.assertEqual(entry["matched"], ["forty-two", "15%", "three", "forty-two"])

    def test_only_literals_remaining_after_the_count_exemption(self):
        entry = self.rejected("literal_number", {"text": "All three report three risks and FOUR delays."},
                              {"ref": TEXT}, company_count=3)
        self.assertEqual(entry["matched"], ["three", "four"])

    def test_quote_is_the_offending_character(self):
        for mark in ('"', "“", "”", "‘", "'", "’"):
            with self.subTest(mark=mark):
                entry = self.rejected("literal_quote", {"text": "The company's and borrowers’ risks "},
                                      {"ref": TEXT}, {"text": f"include {mark}disruption."})
                self.assertEqual(entry["quote"], mark)

    def test_reference_rejections_keep_their_keys(self):
        """DELIBERATE PIN. An earlier reference failure carries only the original four fields."""
        invalid_calc = "C-0123456789abcdef"
        evidence = {**EVIDENCE, invalid_calc: {}}
        for reason, refs in (
            ("no_reference", []),
            ("unknown_reference", [{"ref": "S-missing"}]),
            ("interval_outside_served", [{"ref": TEXT, "start": 99, "end": 120}]),
            ("calculation_mismatch", [{"ref": invalid_calc}]),
        ):
            with self.subTest(reason=reason):
                entry = self.rejected(reason, {"text": 'Three "risks"'}, *refs, evidence=evidence)
                self.assertEqual(set(entry), {"section", "block", "reason", "parts"})
