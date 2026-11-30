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
    def assert_rejected(self, block, reason):
        result = check(reply_with(block), EVIDENCE)
        self.assertEqual(result, {
            "schema_ok": True,
            "sections": [],
            "rejected": [{"section": 0, "block": 0, "reason": reason, "parts": block["parts"]}],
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
                self.assert_rejected(block, reason)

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
            {"section": 1, "block": 1, "reason": "literal_number", "parts": second["parts"]},
        ])
        self.assertEqual([entry["section"] for entry in result["rejected"]], [0, 1])
        self.assertEqual([section["kind"] for section in result["sections"]], ["figures", "discussion"])
        self.assertEqual(result["outcome"], "partial")


class LiteralTextTests(unittest.TestCase):
    def assert_literal_rejected(self, text, reason):
        block = claim({"ref": FACT}, {"text": text})
        result = check(reply_with(block), EVIDENCE)
        self.assertEqual(result["rejected"], [
            {"section": 0, "block": 0, "reason": reason, "parts": block["parts"]},
        ])
        self.assertEqual(result["sections"], [])

    def test_every_ascii_digit_rejects_and_non_ascii_digits_do_not(self):
        for digit in "0123456789":
            with self.subTest(digit=digit):
                self.assert_literal_rejected(f"Revenue {digit} changed", "literal_number")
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
                    self.assert_literal_rejected(f"The {variant} value changed", "literal_number")
            for longer in (f"x{word}y", f"{word}ish", f"pre{word}"):
                with self.subTest(word=word, longer=longer):
                    result = check(reply_with(claim({"ref": FACT}, {"text": longer})), EVIDENCE)
                    self.assertEqual(result["rejected"], [], longer)
                    self.assertEqual(result["outcome"], "answered")

    def test_always_rejected_quote_marks(self):
        for mark in ('"', "“", "”", "‘"):
            with self.subTest(mark=mark):
                self.assert_literal_rejected(f"Revenue {mark}changed", "literal_quote")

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
                self.assert_literal_rejected(text, "literal_quote")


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


if __name__ == "__main__":
    unittest.main()
