"""CK7, design Q3. Ruling 1 adopts M8's plural-possessive exception."""

import unittest
from copy import deepcopy
from unittest.mock import ANY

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


def check_blocks(*blocks, not_found=()):
    reply = {
        "sections": [{"kind": "discussion", "blocks": list(blocks)}],
        "not_found": list(not_found),
    }
    # Keep the originals for comparison even if check edits its input in place.
    return check(deepcopy(reply), deepcopy(EVIDENCE))


class PluralPossessiveTests(unittest.TestCase):
    def assert_claim(self, *texts, reason=None):
        parts = [{"text": text} for text in texts] + [{"ref": HANDLE}]
        self.assert_parts(parts, reason)

    def assert_parts(self, parts, reason):
        claim = {"type": "claim", "parts": parts}
        result = check_blocks(claim)
        self.assertTrue(result["schema_ok"])
        self.assertEqual(result["not_found"], [])
        if reason is None:
            self.assertEqual(result["rejected"], [])
            self.assertEqual(result["sections"], [{"kind": "discussion", "blocks": [claim]}])
            self.assertEqual(result["outcome"], "answered")
        else:
            # CK10 adds one detail field to literal rejections only.
            details = {"literal_number": {"matched": ANY}, "literal_quote": {"quote": ANY}}
            self.assertEqual(result["rejected"], [
                {"section": 0, "block": 0, "reason": reason, "parts": parts, **details.get(reason, {})},
            ])
            self.assertEqual(result["sections"], [])
            self.assertEqual(result["outcome"], "not_found")

    def test_five_run_texts_are_kept(self):
        """DELIBERATE PIN. CK7 keeps the five recorded claims with either apostrophe."""
        for record, text in RUN_TEXTS.items():
            for mark in ("’", "'"):
                with self.subTest(record=record, mark=mark):
                    self.assert_claim(text.replace("’", mark))

    def test_minimal_context_and_repeated_possessives(self):
        """DELIBERATE PIN. CK7 applies to each matching mark in each text part."""
        for mark in ("’", "'"):
            with self.subTest(mark=mark):
                self.assert_claim(f"As{mark} B", f"Clients{mark} needs affect lenders{mark} terms.")

    def test_unicode_letters_around_possessive(self):
        """DELIBERATE PIN. Accented letters qualify on either side of the possessive."""
        for mark in ("’", "'"):
            for text in (f"assurés{mark} claims", f"borrowers{mark} échéances"):
                with self.subTest(text=text):
                    self.assert_claim(text)

    def test_letter_before_lowercase_s(self):
        """DELIBERATE PIN. The s needs a preceding letter and must be lower-case."""
        for prefix in ("s", "-s", "١s", "AS", "revenue"):
            for mark in ("’", "'"):
                with self.subTest(prefix=prefix, mark=mark):
                    self.assert_claim(f"{prefix}{mark} ability", reason="literal_quote")

    def test_leading_apostrophe_cannot_use_letters_at_end(self):
        """DELIBERATE PIN. A leading mark has no preceding s in the text part."""
        for mark in ("’", "'"):
            with self.subTest(mark=mark):
                self.assert_claim(f"{mark} Banks cite rising risks", reason="literal_quote")

    def test_space_then_letter_in_same_part(self):
        """DELIBERATE PIN. All four characters around the mark must be in the same part."""
        for mark in ("’", "'"):
            for tail in ("", " ", ",", " .", " ١", "١", "  ability", "\tability", "\nability",
                         "\u00a0ability"):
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
        for mark in ("’", "'"):
            with self.subTest(mark=mark):
                self.assert_claim(f"borrowers{mark} ability to hold {mark}assets{mark}",
                                  reason="literal_quote")

    def test_quote_after_served_reference_rejects_whole_claim(self):
        """DELIBERATE PIN. A reference can be followed by another text part."""
        self.assert_parts([{"text": "borrowers’ ability"}, {"ref": HANDLE}, {"text": " 'assets'"}],
                          "literal_quote")

    def test_possessive_does_not_bypass_reference_checks(self):
        """DELIBERATE PIN. Reference failures retain their original reasons."""
        cases = (
            ([], "no_reference"),
            ([{"ref": "S-0001281761-25-000010/17@0-12"}], "unknown_reference"),
            ([{"ref": HANDLE, "start": -1, "end": 12}], "interval_outside_served"),
            ([{"ref": HANDLE, "start": 0, "end": 13}], "interval_outside_served"),
        )
        for refs, reason in cases:
            with self.subTest(refs=refs):
                self.assert_parts([{"text": "borrowers’ ability"}, *refs], reason)

    def test_mixed_section_keeps_possessive_and_rejects_quoted_block(self):
        """DELIBERATE PIN. A typed quotation rejects only its own block."""
        kept = {"type": "claim", "parts": [{"text": "borrowers’ ability"}, {"ref": HANDLE}]}
        quoted = {"type": "claim", "parts": [{"text": "'assets'"}, {"ref": HANDLE}]}
        result = check_blocks(kept, quoted)
        self.assertEqual(result, {
            "schema_ok": True,
            "sections": [{"kind": "discussion", "blocks": [kept]}],
            "rejected": [{"section": 0, "block": 1, "reason": "literal_quote", "parts": quoted["parts"], "quote": "'"}],
            "not_found": [],
            "outcome": "partial",
        })

    def test_unmet_need_survives_kept_possessive(self):
        """DELIBERATE PIN. An explicit unmet need makes the kept answer partial."""
        kept = {"type": "claim", "parts": [{"text": "providers’ systems"}, {"ref": HANDLE}]}
        missing = {"subject": "NVDA", "reason": "period not covered"}
        result = check_blocks(kept, not_found=[missing])
        self.assertEqual(result, {
            "schema_ok": True,
            "sections": [{"kind": "discussion", "blocks": [kept]}],
            "rejected": [],
            "not_found": [missing],
            "outcome": "partial",
        })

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
                self.assert_claim(f"l{mark}entreprise", reason="literal_quote")

    def test_literal_number_precedes_literal_quote(self):
        """DELIBERATE PIN. A typed figure or count anywhere still wins over a quote."""
        for texts in (("borrowers’ 7",), ("borrowers'7",), ("borrowers’ costs rose 7 percent",),
                      ("borrowers’ ability", "All four describe"),
                      ("‘assets’ held", "All four describe")):
            with self.subTest(texts=texts):
                self.assert_claim(*texts, reason="literal_number")
