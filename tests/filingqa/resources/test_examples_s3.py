"""S3 atom EX1: filingqa/resources/examples.json, the example questions of the page.

Design: design-v1-s3.md part E3 (the five demo questions and the spare) and part B3 (the
`examples` of GET /api/options and the rules a question must pass at POST /api/ask).
The titles are not given by the design, so only their type is tested.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

PATH = ROOT / "filingqa" / "resources" / "examples.json"

# Part E3, in its order: the five questions, then the spare.
EXPECTED = [
    ("What was NVIDIA's revenue in each of its last three fiscal years?", ["NVDA"]),
    ("What does NVIDIA say about export controls and their effect on its business?", ["NVDA"]),
    ("Compare the latest fiscal-year revenue of these restaurant companies.",
     ["MCD", "CMG", "SBUX", "YUM", "DRI", "DPZ"]),
    ("What was Chipotle's revenue in its latest fiscal year, and what does it say about labor costs?",
     ["CMG"]),
    ("What was NVIDIA's revenue in fiscal 2015?", ["NVDA"]),
    ("What does Microsoft say about cybersecurity incidents and how it responds?", ["MSFT"]),
]
# S4 F1 adds these questions to the six original examples.
S4_EXAMPLES = [
    ("What was McDonald's EBITDA in each of its last three fiscal years?", ["MCD"]),
    ("Compare the EBITDA margin of these restaurant companies in their latest fiscal year.",
     ["MCD", "CMG", "SBUX", "YUM", "DRI", "DPZ"]),
    ("How fast did NVIDIA's revenue grow in its latest fiscal year, and what was its operating margin?", ["NVDA"]),
    ("What was Microsoft's free cash flow in its latest fiscal year, and how much did it spend on capital expenditure?",
     ["MSFT"]),
    ("What was JPMorgan's EBITDA and net income in its latest fiscal year?", ["JPM"]),
]


def refuse_constant(name):
    raise ValueError(f"not strict JSON: {name}")


def refuse_repeated_keys(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key is given twice")
    return dict(pairs)


def load():
    return json.loads(PATH.read_bytes().decode("utf-8"), parse_constant=refuse_constant,
                      object_pairs_hook=refuse_repeated_keys)


class ExamplesFileTests(unittest.TestCase):
    def test_the_file_is_strict_json_in_utf8_and_holds_a_list(self):
        self.assertTrue(PATH.is_file(), "filingqa/resources/examples.json is missing")
        self.assertIsInstance(load(), list)

    def test_the_six_original_questions_are_followed_by_the_five_s4_questions(self):
        questions = [entry["question"] for entry in load()]
        self.assertEqual(questions[:6], [question for question, _ in EXPECTED])
        self.assertCountEqual(questions[6:], [question for question, _ in S4_EXAMPLES])

    def test_every_entry_has_exactly_the_five_keys(self):
        for index, entry in enumerate(load()):
            with self.subTest(index=index):
                self.assertIsInstance(entry, dict)
                self.assertEqual(set(entry), {"title", "question", "tickers", "forms", "period"})

    def test_the_companies_of_each_question_in_the_order_of_the_design(self):
        entries = load()
        self.assertEqual([entry["tickers"] for entry in entries[:6]], [tickers for _, tickers in EXPECTED])
        self.assertCountEqual([(entry["question"], entry["tickers"]) for entry in entries[6:]], S4_EXAMPLES)

    def test_every_question_uses_the_one_form_10_k(self):
        """One form per question, so that the lineage table's form column is filled (E3, D3)."""
        self.assertEqual([entry["forms"] for entry in load()], [["10-K"]] * 11)

    def test_every_period_is_the_empty_string(self):
        for index, entry in enumerate(load()):
            with self.subTest(index=index):
                self.assertIs(type(entry["period"]), str)
                self.assertEqual(entry["period"], "")

    def test_every_title_is_text_that_can_be_shown(self):
        for index, entry in enumerate(load()):
            with self.subTest(index=index):
                self.assertIs(type(entry["title"]), str)
                self.assertNotEqual(entry["title"].strip(), "")

    def test_every_string_can_be_served_as_utf8(self):
        """/api/options serves the entries as canonical JSON, which is UTF-8: a lone surrogate
        written as an escape in the file would load here and could not be sent."""
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for key, item in value.items():
                    yield key
                    yield from strings(item)
            elif isinstance(value, list):
                for item in value:
                    yield from strings(item)

        found = list(strings(load()))
        self.assertGreaterEqual(len(found), 6 * 9)
        for text in found:
            with self.subTest(text=text[:30].encode("unicode_escape")):
                text.encode("utf-8")
        json.dumps(load(), ensure_ascii=False).encode("utf-8")

    def test_every_value_has_the_type_the_page_sends(self):
        for index, entry in enumerate(load()):
            with self.subTest(index=index):
                self.assertIs(type(entry["question"]), str)
                self.assertIs(type(entry["tickers"]), list)
                self.assertIs(type(entry["forms"]), list)
                for value in entry["tickers"] + entry["forms"]:
                    self.assertIs(type(value), str)

    def test_every_example_passes_the_rules_of_post_api_ask(self):
        """Part B3: 1 to 12 distinct tickers and distinct forms out of 10-K and 10-Q. (The
        question and the period are fixed exactly by the tests above.)"""
        for index, entry in enumerate(load()):
            with self.subTest(index=index):
                self.assertTrue(1 <= len(entry["tickers"]) <= 12)
                self.assertEqual(len(set(entry["tickers"])), len(entry["tickers"]))
                self.assertTrue(entry["forms"])
                self.assertEqual(len(set(entry["forms"])), len(entry["forms"]))
                self.assertLessEqual(set(entry["forms"]), {"10-K", "10-Q"})


if __name__ == "__main__":
    unittest.main()
