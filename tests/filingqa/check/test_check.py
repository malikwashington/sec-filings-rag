import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa.check import check  # noqa: E402

FACT = "F-0123456789abcdef"
TEXT = "S-0001045810-26-000021/12@100-200"
EVIDENCE = {
    FACT: {
        "kind": "evidence", "handle": FACT, "ticker": "NVDA", "metric": "revenue", "span": "year",
        "period_start": "2025-01-27", "period_end": "2026-01-25", "unit": "USD",
        "value": "215938000000", "tag": "us-gaap:Revenues", "rule": "first",
        "accession": "0001045810-26-000021", "filed": "2026-02-25", "restated_in": [],
    },
    TEXT: {
        "kind": "evidence", "handle": TEXT, "text": "served text", "ticker": "NVDA",
        "accession": "0001045810-26-000021", "form": "10-K", "filed": "2026-02-25",
        "passage_id": "P-0123456789abcdef",
    },
}
NUMBER_WORDS = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    "hundred", "thousand", "million", "billion", "trillion", "half", "double", "triple", "percent",
)
REASONS = ("no evidence served", "company not in corpus", "period not covered", "metric not available")


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


def reply_with(*blocks):
    return {"sections": [{"kind": "summary", "blocks": list(blocks)}], "not_found": []}


def valid_reply():
    return {
        "sections": [
            {"kind": kind, "blocks": [claim({"text": "See "}, {"ref": FACT}, {"text": "."})]}
            for kind in ("summary", "figures", "discussion", "comparison")
        ] + [{
            "kind": "summary",
            "blocks": [
                claim({"ref": TEXT}),
                claim({"text": "Narrowed: "}, {"ref": TEXT, "start": 100, "end": 200}),
                claim({"ref": TEXT, "start": 125, "end": 126}),
            ],
        }],
        "not_found": [
            {"reason": reason, "subject": subject}
            for reason, subject in zip(REASONS, ("NVDA", "0001045810-26-000021", "NVDA", "NVDA"))
        ],
    }


def schema_failure(reply):
    return {"schema_ok": False, "sections": [], "rejected": [], "not_found": [], "outcome": None}


class ReplySchemaTests(unittest.TestCase):
    def test_every_stated_valid_shape_is_accepted_and_preserved(self):
        reply = valid_reply()
        result = check(reply, EVIDENCE)
        self.assertTrue(result["schema_ok"])
        self.assertEqual(result["sections"], reply["sections"])
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["not_found"], reply["not_found"])
        self.assertEqual(result["outcome"], "partial")
        self.assertEqual(set(result), {"schema_ok", "sections", "rejected", "not_found", "outcome"})

    def test_empty_sections_and_blocks_are_valid_and_empty_sections_are_dropped(self):
        reply = {"sections": [{"kind": "figures", "blocks": []}], "not_found": []}
        self.assertEqual(check(reply, EVIDENCE), {
            "schema_ok": True, "sections": [], "rejected": [], "not_found": [], "outcome": "not_found",
        })
        reply["not_found"] = [{"reason": "period not covered", "subject": "NVDA"}]
        result = check(reply, EVIDENCE)
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["not_found"], reply["not_found"])
        self.assertEqual(result["outcome"], "not_found")

    def test_every_kind_of_schema_deviation_returns_the_stated_empty_result(self):
        def section(reply):
            return reply["sections"][0]

        def block(reply):
            return reply["sections"][0]["blocks"][0]

        def part(reply):
            return reply["sections"][0]["blocks"][0]["parts"][0]

        cases = [
            ("root list", lambda value: []),
            ("root null", lambda value: None),
            ("missing sections", lambda value: value.pop("sections")),
            ("missing not_found", lambda value: value.pop("not_found")),
            ("extra root key", lambda value: value.update(extra=True)),
            ("sections not list", lambda value: value.update(sections={})),
            ("section not object", lambda value: value["sections"].__setitem__(0, "summary")),
            ("section missing kind", lambda value: section(value).pop("kind")),
            ("section missing blocks", lambda value: section(value).pop("blocks")),
            ("section extra key", lambda value: section(value).update(title="Model title")),
            ("section kind outside enum", lambda value: section(value).update(kind="other")),
            ("blocks not list", lambda value: section(value).update(blocks={})),
            ("block not object", lambda value: section(value)["blocks"].__setitem__(0, "claim")),
            ("block missing type", lambda value: block(value).pop("type")),
            ("block missing parts", lambda value: block(value).pop("parts")),
            ("block wrong type", lambda value: block(value).update(type="table")),
            ("block extra key", lambda value: block(value).update(id="b0")),
            ("parts not list", lambda value: block(value).update(parts={})),
            ("parts empty", lambda value: block(value).update(parts=[])),
            ("part not object", lambda value: block(value)["parts"].__setitem__(0, "text")),
            ("part has no text or ref", lambda value: block(value)["parts"].__setitem__(0, {})),
            ("empty text", lambda value: part(value).update(text="")),
            ("text not string", lambda value: part(value).update(text=1)),
            ("text with extra ref", lambda value: part(value).update(ref=FACT)),
            ("empty ref", lambda value: part(value).update(ref="")),
            ("ref not string", lambda value: part(value).update(ref=1)),
            ("start without end", lambda value: part(value).update(ref=TEXT, start=100)),
            ("end without start", lambda value: part(value).update(ref=TEXT, end=200)),
            ("start not integer", lambda value: part(value).update(ref=TEXT, start="100", end=200)),
            ("end not integer", lambda value: part(value).update(ref=TEXT, start=100, end="200")),
            ("start boolean", lambda value: part(value).update(ref=TEXT, start=True, end=200)),
            ("end boolean", lambda value: part(value).update(ref=TEXT, start=100, end=False)),
            ("part extra key", lambda value: part(value).update(rendered={})),
            ("fact cannot carry interval", lambda value: part(value).update(ref=FACT, start=0, end=1)),
            ("not_found not list", lambda value: value.update(not_found={})),
            ("not_found entry not object", lambda value: value["not_found"].__setitem__(0, "NVDA")),
            ("not_found missing reason", lambda value: value["not_found"][0].pop("reason")),
            ("not_found missing subject", lambda value: value["not_found"][0].pop("subject")),
            ("not_found bad reason", lambda value: value["not_found"][0].update(reason="unknown")),
            ("not_found non-string subject", lambda value: value["not_found"][0].update(subject=1)),
            ("not_found extra key", lambda value: value["not_found"][0].update(wording="Model wording")),
        ]
        original = {
            "sections": [{"kind": "summary", "blocks": [claim({"text": "See "})]}],
            "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
        }
        for name, change in cases:
            with self.subTest(case=name):
                if name == "root list":
                    reply = []
                elif name == "root null":
                    reply = None
                else:
                    reply = copy.deepcopy(original)
                    change(reply)
                self.assertEqual(check(reply, EVIDENCE), schema_failure(reply))


class ReferenceRejectionTests(unittest.TestCase):
    def assert_rejected(self, block, reason, **details):
        result = check(reply_with(block), EVIDENCE)
        self.assertEqual(result, {
            "schema_ok": True,
            "sections": [],
            "rejected": [{"section": 0, "block": 0, "reason": reason, "parts": block["parts"], **details}],
            "not_found": [],
            "outcome": "not_found",
        })

    def test_no_reference_and_unknown_reference(self):
        self.assert_rejected(claim({"text": "Uncited prose."}), "no_reference")
        self.assert_rejected(claim({"ref": "F-ffffffffffffffff"}), "unknown_reference")
        self.assert_rejected(claim({"ref": "S-0001045810-26-000021/12@0-50"}), "unknown_reference")

    def test_every_invalid_narrowing_is_interval_outside_served(self):
        intervals = [
            (99, 150), (100, 201), (99, 201), (100, 100), (150, 150), (200, 200),
            (151, 150), (-1, 150), (100, -1), (201, 202),
        ]
        for start, end in intervals:
            with self.subTest(start=start, end=end):
                self.assert_rejected(claim({"ref": TEXT, "start": start, "end": end}), "interval_outside_served")

    def test_bare_and_boundary_narrowed_text_references_are_accepted(self):
        blocks = [claim({"ref": TEXT}), claim({"ref": TEXT, "start": 100, "end": 200})]
        result = check(reply_with(*blocks), EVIDENCE)
        self.assertEqual(result["sections"][0]["blocks"], blocks)
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["outcome"], "answered")

    def test_first_applicable_rejection_reason_wins(self):
        cases = [
            ("no_reference before literals", claim({"text": "2026 \"revenue\""}), "no_reference"),
            ("unknown before interval and literals", claim(
                {"text": "2026"}, {"ref": "S-0001045810-26-000021/12@0-20", "start": -1, "end": 30},
            ), "unknown_reference"),
            ("interval before literals", claim(
                {"text": "2026"}, {"ref": TEXT, "start": 99, "end": 200},
            ), "interval_outside_served"),
            ("number before quote", claim({"ref": FACT}, {"text": "2026 \"revenue\""}), "literal_number"),
        ]
        for name, block, reason in cases:
            with self.subTest(case=name):
                details = {"matched": ["2026"]} if reason == "literal_number" else {}
                self.assert_rejected(block, reason, **details)

    def test_rejected_entries_use_zero_based_indexes_and_input_order(self):
        kept = claim({"text": "Kept "}, {"ref": FACT})
        first = claim({"text": "No citation."})
        second = claim({"text": "Two risks."}, {"ref": FACT})
        reply = {
            "sections": [
                {"kind": "summary", "blocks": [first]},
                {"kind": "figures", "blocks": [kept, second]},
                {"kind": "discussion", "blocks": [kept]},
            ],
            "not_found": [],
        }
        result = check(reply, EVIDENCE)
        self.assertEqual(result["rejected"], [
            {"section": 0, "block": 0, "reason": "no_reference", "parts": first["parts"]},
            {"section": 1, "block": 1, "reason": "literal_number", "parts": second["parts"], "matched": ["two"]},
        ])
        self.assertEqual([entry["section"] for entry in result["rejected"]], [0, 1])
        self.assertEqual([section["kind"] for section in result["sections"]], ["figures", "discussion"])
        self.assertEqual(result["outcome"], "partial")


class LiteralTextTests(unittest.TestCase):
    def assert_literal_rejected(self, text, reason, **details):
        block = claim({"ref": FACT}, {"text": text})
        result = check(reply_with(block), EVIDENCE)
        self.assertEqual(result["rejected"], [
            {"section": 0, "block": 0, "reason": reason, "parts": block["parts"], **details},
        ])
        self.assertEqual(result["sections"], [])

    def test_every_ascii_digit_rejects_and_non_ascii_digits_do_not(self):
        for digit in "0123456789":
            with self.subTest(digit=digit):
                self.assert_literal_rejected(f"Revenue {digit} changed", "literal_number", matched=[digit])
        for text in ("Arabic digit ١", "full-width digit １", "superscript ²"):
            with self.subTest(text=text):
                result = check(reply_with(claim({"ref": FACT}, {"text": text})), EVIDENCE)
                self.assertEqual(result["rejected"], [])
                self.assertEqual(result["outcome"], "answered")

    def test_full_number_word_list_in_mixed_case_and_inside_longer_words(self):
        for word in NUMBER_WORDS:
            mixed = "".join(character.upper() if index % 2 else character.lower()
                            for index, character in enumerate(word))
            for variant in (word, mixed, word.upper()):
                with self.subTest(word=word, variant=variant):
                    self.assert_literal_rejected(f"The {variant} value changed", "literal_number", matched=[word])
            for longer in (f"x{word}y", f"{word}ish", f"pre{word}"):
                with self.subTest(word=word, longer=longer):
                    result = check(reply_with(claim({"ref": FACT}, {"text": longer})), EVIDENCE)
                    self.assertEqual(result["rejected"], [], longer)
                    self.assertEqual(result["outcome"], "answered")

    def test_always_rejected_quote_marks(self):
        for mark in ('"', "“", "”", "‘"):
            with self.subTest(mark=mark):
                self.assert_literal_rejected(f"Revenue {mark}changed", "literal_quote", quote=mark)

    def test_apostrophes_between_letters_are_allowed(self):
        for text in ("company's exposure", "company’s exposure", "l’entreprise", "rock'n'roll"):
            with self.subTest(text=text):
                result = check(reply_with(claim({"ref": FACT}, {"text": text})), EVIDENCE)
                self.assertEqual(result["rejected"], [])
                self.assertEqual(result["outcome"], "answered")

    def test_other_straight_and_curly_apostrophes_are_literal_quotes(self):
        # The last two put a non-letter beside the apostrophe. It is a non-ASCII digit because
        # an ASCII digit is rejected as literal_number, which comes first in the order.
        for text in ("'revenue", "revenue'", "’revenue", "revenue’", "a 'word' here",
                     "a ’word’ here", "rock''n'roll", "a١'s", "a’١"):
            with self.subTest(text=text):
                self.assert_literal_rejected(text, "literal_quote", quote="’" if "’" in text else "'")


class OutcomeTests(unittest.TestCase):
    def test_outcome_order_is_exact(self):
        kept = claim({"text": "Kept "}, {"ref": FACT})
        rejected = claim({"text": "Not cited."})
        missing = {"reason": "period not covered", "subject": "NVDA"}
        cases = [
            ("no claims", reply_with(), "not_found"),
            ("no kept claim despite rejection", reply_with(rejected), "not_found"),
            ("not_found does not outrank kept partial", {
                "sections": [{"kind": "summary", "blocks": [kept, rejected]}], "not_found": [missing],
            }, "partial"),
            ("rejection makes partial", reply_with(kept, rejected), "partial"),
            ("not_found makes partial", {
                "sections": [{"kind": "summary", "blocks": [kept]}], "not_found": [missing],
            }, "partial"),
            ("all kept and no not_found", reply_with(kept), "answered"),
        ]
        for name, reply, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(check(reply, EVIDENCE)["outcome"], expected)


class WholeClaimTests(unittest.TestCase):
    """Q3 and Q5: a claim with any failed reference is rejected whole, with its parts as sent."""

    UNSERVED_FACT = "F-ffffffffffffffff"
    UNSERVED_TEXT = "S-0001045810-26-000021/12@0-50"

    def assert_rejected_whole(self, block, reason):
        result = check(reply_with(block), EVIDENCE)
        self.assertEqual(result, {
            "schema_ok": True,
            "sections": [],
            "rejected": [{"section": 0, "block": 0, "reason": reason, "parts": block["parts"]}],
            "not_found": [],
            "outcome": "not_found",
        })

    def test_a_served_reference_does_not_carry_an_unserved_one(self):
        for unserved in (self.UNSERVED_FACT, self.UNSERVED_TEXT):
            blocks = {
                "served first": claim({"text": "See "}, {"ref": FACT}, {"text": " and "}, {"ref": unserved}),
                "unserved first": claim({"text": "See "}, {"ref": unserved}, {"text": " and "}, {"ref": FACT}),
                "unserved in the middle": claim({"ref": FACT}, {"ref": unserved}, {"ref": TEXT}),
                "unserved last of several": claim({"ref": TEXT}, {"ref": FACT}, {"ref": FACT}, {"ref": unserved}),
            }
            for name, block in blocks.items():
                with self.subTest(unserved=unserved, case=name):
                    self.assert_rejected_whole(block, "unknown_reference")

    def test_a_served_reference_does_not_carry_an_out_of_bounds_narrowing(self):
        outside = {"ref": TEXT, "start": 150, "end": 201}
        blocks = {
            "fact first": claim({"text": "See "}, {"ref": FACT}, {"text": " and "}, outside),
            "fact last": claim(outside, {"text": " and "}, {"ref": FACT}),
            "valid narrowing first": claim({"ref": TEXT, "start": 100, "end": 150}, outside),
            "valid narrowing last": claim(outside, {"ref": TEXT, "start": 100, "end": 150}),
            "bare handle first": claim({"ref": TEXT}, outside),
        }
        for name, block in blocks.items():
            with self.subTest(case=name):
                self.assert_rejected_whole(block, "interval_outside_served")

    def test_a_rejected_claim_does_not_take_its_neighbours_with_it(self):
        good = claim({"text": "Kept "}, {"ref": FACT})
        bad = claim({"text": "See "}, {"ref": FACT}, {"ref": self.UNSERVED_FACT})
        result = check(reply_with(good, bad, good), EVIDENCE)
        self.assertEqual(result["sections"], [{"kind": "summary", "blocks": [good, good]}])
        self.assertEqual(result["rejected"], [
            {"section": 0, "block": 1, "reason": "unknown_reference", "parts": bad["parts"]},
        ])
        self.assertEqual(result["outcome"], "partial")


class EveryTextPartTests(unittest.TestCase):
    """Q4: every literal text part of a claim is checked, wherever it stands."""

    def reason_for(self, *parts):
        result = check(reply_with(claim(*parts)), EVIDENCE)
        self.assertEqual(result["sections"], [])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(result["rejected"][0]["parts"], list(parts))
        return result["rejected"][0]["reason"]

    def test_a_number_in_any_text_part_rejects_the_claim(self):
        for literal in (" in 2025", " for three years", " rose by half", " (Q4)"):
            cases = {
                "after the reference": ({"text": "Revenue was "}, {"ref": FACT}, {"text": literal}),
                "last of three texts": ({"text": "Revenue "}, {"text": "was "}, {"ref": FACT}, {"text": literal}),
                "between references": ({"ref": FACT}, {"text": literal}, {"ref": TEXT}),
                "second text before the reference": ({"text": "Revenue"}, {"text": literal}, {"ref": FACT}),
            }
            for name, parts in cases.items():
                with self.subTest(literal=literal, case=name):
                    self.assertEqual(self.reason_for(*parts), "literal_number")

    def test_a_quote_mark_in_any_text_part_rejects_the_claim(self):
        for literal in (' "strong" demand', " ‘strong’ demand", " “strong”", " demand'"):
            cases = {
                "after the reference": ({"text": "It reported "}, {"ref": FACT}, {"text": literal}),
                "between references": ({"ref": FACT}, {"text": literal}, {"ref": TEXT}),
            }
            for name, parts in cases.items():
                with self.subTest(literal=literal, case=name):
                    self.assertEqual(self.reason_for(*parts), "literal_quote")

    def test_a_number_in_a_later_part_outranks_a_quote_in_an_earlier_one(self):
        self.assertEqual(
            self.reason_for({"text": 'It said "growth"'}, {"ref": FACT}, {"text": " in 2025"}),
            "literal_number",
        )


class ReferencePartSchemaTests(unittest.TestCase):
    """Section 3.10: the shapes a reference part may take, tested on parts that hold nothing
    but the reference, and the section 7 ruling on what a not_found subject is."""

    def assert_schema_failure(self, reply):
        self.assertEqual(check(reply, EVIDENCE), {
            "schema_ok": False, "sections": [], "rejected": [], "not_found": [], "outcome": None,
        })

    def test_malformed_reference_parts_are_schema_failures(self):
        parts = {
            "empty ref": {"ref": ""},
            "ref not string": {"ref": 1},
            "ref null": {"ref": None},
            "start without end": {"ref": TEXT, "start": 100},
            "end without start": {"ref": TEXT, "end": 200},
            "start is a string": {"ref": TEXT, "start": "100", "end": 200},
            "end is a string": {"ref": TEXT, "start": 100, "end": "200"},
            "start is a float": {"ref": TEXT, "start": 100.0, "end": 200},
            "start is boolean": {"ref": TEXT, "start": True, "end": 200},
            "end is boolean": {"ref": TEXT, "start": 100, "end": False},
            "start is null": {"ref": TEXT, "start": None, "end": 200},
            "fact handle with an interval": {"ref": FACT, "start": 0, "end": 1},
            "extra key": {"ref": FACT, "rendered": {}},
            "extra key beside an interval": {"ref": TEXT, "start": 100, "end": 200, "quote": "x"},
        }
        for name, part in parts.items():
            for position in ("alone", "after a valid reference"):
                with self.subTest(case=name, position=position):
                    block = claim(part) if position == "alone" else claim({"ref": FACT}, part)
                    self.assert_schema_failure(reply_with(block))

    def test_subject_must_be_a_ticker_or_an_accession(self):
        def reply(subject):
            return {"sections": [], "not_found": [{"reason": "period not covered", "subject": subject}]}

        for subject in ("NVDA", "A", "BRK.B", "BF-B", "A123456789", "0001045810-26-000021"):
            with self.subTest(valid=subject):
                result = check(reply(subject), EVIDENCE)
                self.assertTrue(result["schema_ok"])
                self.assertEqual(result["not_found"], reply(subject)["not_found"])
        for subject in ("", "nvda", "Nvidia", "NVIDIA Corporation", "Apple Inc.", " NVDA", "NVDA ", "NVDA\n",
                        "1NVDA", ".NVDA", "ABCDEFGHIJK", "NV_DA", "0001045810-26-00002",
                        "0001045810-26-0000211", "0001045810/26/000021", "000104581026000021",
                        "0001045810-26-000021 ", "the company"):
            with self.subTest(invalid=subject):
                self.assert_schema_failure(reply(subject))


if __name__ == "__main__":
    unittest.main()
