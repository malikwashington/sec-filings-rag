"""CK7, design Q3 and ruling M8. Exercise the reply checker with served evidence."""

import unittest

from filingqa.check import check


HANDLE = "S-0001281761-25-000010/16@0-12"
EVIDENCE = {HANDLE: {"kind": "evidence", "handle": HANDLE, "text": "Served text."}}

# The complete rejected text parts from the saved records (design Q2).
RUN_TEXTS = {
    "run 2 Q1 Regions": (
        "Regions describes remote work as a structural shift that has raised vacancies, could reduce "
        "leasing demand and weaken borrowers’ ability to repay, and may keep office risk elevated "
        "for years. It cites rising vacancies and falling net effective rents as reasons for keeping "
        "business offices on its list of higher-risk portfolios, even as it later reports improving "
        "credit quality."
    ),
    "run 2 Q3 Tesla": (
        "Tesla: Failures or disruptions in its own or its providers’ systems can interfere with "
        "procurement, manufacturing, delivery, servicing and financial reporting."
    ),
    "run 2 Q4 Pfizer": (
        "Pfizer monitors product safety for as long as a product is available to patients, collects "
        "and reports safety data to regulators, and conducts postmarketing trials voluntarily or at "
        "regulators’ request. Safety findings can lead to label changes, use restrictions or market "
        "removal. "
    ),
    "run 3 Q1 KeyCorp": (
        "KeyCorp describes office as the hardest-hit commercial real estate segment and quantifies "
        "its non-owner-occupied office exposure. It warns that a broader real estate correction "
        "could impair borrowers’ ability to service debt or refinance at maturity. "
    ),
    "run 3 Q1 Regions": (
        "Regions describes remote work as a structural shift that has raised vacancies and could "
        "reduce leasing needs and weaken borrowers’ ability to repay. It says the heightened risk "
        "could persist for several years. "
    ),
}


class PluralPossessiveTests(unittest.TestCase):
    def assert_claim(self, *texts, reason=None):
        parts = [{"text": text} for text in texts] + [{"ref": HANDLE}]
        claim = {"type": "claim", "parts": parts}
        sections = [{"kind": "discussion", "blocks": [claim]}]
        result = check({"sections": sections, "not_found": []}, EVIDENCE)
        self.assertTrue(result["schema_ok"])
        if reason is None:
            self.assertEqual(result["rejected"], [])
            self.assertEqual(result["sections"], sections)
            self.assertEqual(result["outcome"], "answered")
        else:
            self.assertEqual(result["rejected"], [
                {"section": 0, "block": 0, "reason": reason, "parts": parts},
            ])
            self.assertEqual(result["sections"], [])
            self.assertEqual(result["outcome"], "not_found")

    def test_five_run_texts_are_kept(self):
        for record, text in RUN_TEXTS.items():
            for mark in ("’", "'"):
                with self.subTest(record=record, mark=mark):
                    self.assert_claim(text.replace("’", mark))

    def test_minimal_context_and_repeated_possessives(self):
        for mark in ("’", "'"):
            with self.subTest(mark=mark):
                self.assert_claim(f"As{mark} B", f"Clients{mark} needs affect lenders{mark} terms.")

    def test_letter_before_lowercase_s(self):
        """DELIBERATE PIN. The s needs a preceding letter and must be lower-case."""
        for prefix in ("s", "-s", "١s", "AS", "revenue"):
            for mark in ("’", "'"):
                with self.subTest(prefix=prefix, mark=mark):
                    self.assert_claim(f"{prefix}{mark} ability", reason="literal_quote")

    def test_space_then_letter_in_same_part(self):
        """DELIBERATE PIN. All four characters around the mark must be in the same part."""
        for mark in ("’", "'"):
            for tail in ("", " ", ",", " .", " ١", "١", "  ability", "\tability", "\nability"):
                with self.subTest(mark=mark, tail=tail):
                    self.assert_claim(f"borrowers{mark}{tail}", reason="literal_quote")
            for parts in ((f"borrowers{mark}", " ability"), (f"borrowers{mark} ", "ability"),
                          ("borrower", f"s{mark} ability")):
                with self.subTest(parts=parts):
                    self.assert_claim(*parts, reason="literal_quote")

    def test_opening_quote_survives_a_possessive_shaped_closer(self):
        """DELIBERATE PIN. A closing mark after s cannot excuse an opening mark."""
        for opening, closing in (("'", "'"), ("'", "’"), ("‘", "’"), ("’", "’"), ('"', '"'), ("“", "”")):
            for text in (f"{opening}assets{closing}", f"They held {opening}assets{closing} abroad"):
                with self.subTest(text=text):
                    self.assert_claim(text, reason="literal_quote")

    def test_valid_possessive_does_not_hide_a_later_quote(self):
        """DELIBERATE PIN. Scan the remaining characters and the remaining text parts."""
        for texts in (("borrowers’ ability to hold 'assets'",), ("borrowers' ability", " demand'")):
            with self.subTest(texts=texts):
                self.assert_claim(*texts, reason="literal_quote")

    def test_frozen_apostrophes_and_quote_marks(self):
        """DELIBERATE PIN. Keep ordinary apostrophes and the exact frozen quote reason."""
        for text in ("company's exposure", "company’s exposure", "l’entreprise", "rock'n'roll"):
            with self.subTest(text=text):
                self.assert_claim(text)
        for text in ("'revenue", "revenue'", "’revenue", "revenue’", "a 'word' here",
                     "a ’word’ here", "rock''n'roll", "a١'s", "a’١", " demand'",
                     ' "strong" demand', " ‘strong’ demand", " “strong”", 'The "computed" figure '):
            with self.subTest(text=text):
                self.assert_claim(text, reason="literal_quote")
        for mark in ('"', "“", "”", "‘"):
            with self.subTest(mark=mark):
                self.assert_claim(f"Revenue {mark}changed", reason="literal_quote")
                self.assert_claim(f"borrowers{mark} ability", reason="literal_quote")

    def test_literal_number_precedes_literal_quote(self):
        """DELIBERATE PIN. A typed figure or count anywhere still wins over a quote."""
        for texts in (("borrowers’ 7",), ("borrowers'7",), ("borrowers’ ability", "All four describe"),
                      ("‘assets’ held", "All four describe")):
            with self.subTest(texts=texts):
                self.assert_claim(*texts, reason="literal_number")
