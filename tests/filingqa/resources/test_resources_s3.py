"""S3 atoms PR1 and IS1: the two packaged resource files of the live provider.

filingqa/resources/prices.json (design-v1-s3.md A7, A11) and
filingqa/resources/instructions.json (A5). Shape and exact values only; how the
adapter uses a price is tested in tests/filingqa/openai_provider.
"""
import fnmatch
import json
import sys
import tomllib
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

RESOURCES = ROOT / "filingqa" / "resources"
PRICING_PAGE = "https://developers.openai.com/api/docs/pricing"

# A11, US dollars per million tokens: input, cached input, output.
PRICES = {
    "gpt-6.2-astra": ("8.00", "0.40", "40.00"),
    "gpt-6.2-sol": ("2.00", "0.10", "10.00"),
    "gpt-6.1-terra": ("1.00", "0.05", "5.00"),
    "gpt-6-luna": ("0.10", "0.01", "0.50"),
}

# A5, the text of s3-1, line by line.
LOOP_LINES = (
    "You answer questions about SEC 10-K and 10-Q filings for a private-equity deal team.",
    "You may use only the tools of the server named filings. Use nothing you remember.",
    "",
    "HOW TO FIND EVIDENCE",
    "- Fetch before you claim. Call a tool, read the result, then write.",
    "- get_facts returns reported figures. The metrics available are: {metrics}.",
    "  Ask for ONE company per call. Leave period_end out to get every period the filings report,",
    "  then cite the periods the question needs. span is \"year\" or \"quarter\".",
    "- search_text returns short excerpts. Use two to four plain words per query, not a sentence.",
    "  Try different words if a search returns nothing.",
    "- You have at most {max_tool_calls} tool calls. The companies and forms in scope are given",
    "  with the question. A company outside the scope is refused.",
    "- Items of kind \"evidence\" carry a handle. A handle starts with F- (a figure) or S- (an excerpt).",
    "  Items of kind \"status\" are not evidence and cannot be cited.",
    "",
    "HOW TO REPLY",
    "- Reply with one JSON object in the given schema and nothing else.",
    "- A claim is a list of parts. A part is {\"text\": \"...\"} or {\"ref\": \"<handle>\"}.",
    "  Every claim must hold at least one ref.",
    "- NEVER type a digit, a number word (one, two, half, double, percent, million, billion),",
    "  a year, a date or a quotation mark in a text part. The application prints the figure with",
    "  its company, period and unit, or the quoted words, in place of each ref. Write only the",
    "  words around them.",
    "  Example: [{\"text\": \"Revenue for the latest fiscal year was \"}, {\"ref\": \"F-0123456789abcdef\"}, {\"text\": \".\"}]",
    "- Cite a whole excerpt by its handle. Do not add start and end unless you are sure of them.",
    "- Do not calculate. Give no growth rate, sum, difference or ratio. You may say higher or",
    "  lower in words when both figures are cited in the same claim.",
    "- Use only handles you received in this request. Any other handle is rejected.",
    "- Section kinds: \"summary\" (one or two claims, first), \"figures\" (claims that cite figures),",
    "  \"discussion\" (claims that cite excerpts), \"comparison\" (claims that compare companies).",
    "- Put what you looked for and did not find in not_found. reason is one of:",
    "  \"no evidence served\", \"company not in corpus\", \"period not covered\", \"metric not available\".",
    "  subject is the company's ticker.",
)

# A5, the block that replaces HOW TO FIND EVIDENCE in s3-1r.
EVIDENCE_LINES = (
    "THE EVIDENCE",
    "- The evidence has already been fetched and is listed after the question. You cannot call tools.",
    "- Each call's result is JSON. Items of kind \"evidence\" carry a handle. A handle starts with",
    "  F- (a figure) or S- (an excerpt). Items of kind \"status\" are not evidence and cannot be cited.",
    "- If the evidence does not answer the question, say so in not_found.",
)

FIND_BLOCK = LOOP_LINES[LOOP_LINES.index("HOW TO FIND EVIDENCE"):LOOP_LINES.index("HOW TO REPLY") - 1]
LOOP_TEXT = "\n".join(LOOP_LINES)
RETRIEVE_TEXT = LOOP_TEXT.replace("\n".join(FIND_BLOCK), "\n".join(EVIDENCE_LINES))


def _no_constant(name):
    raise ValueError(f"not strict JSON: {name}")


def _no_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def load(test, name):
    path = RESOURCES / name
    test.assertTrue(path.is_file(), f"filingqa/resources/{name} does not exist")
    return json.loads(path.read_bytes().decode("utf-8"), parse_constant=_no_constant,
                      object_pairs_hook=_no_duplicates)


def assert_packaged(test, name):
    path = RESOURCES / name
    test.assertTrue(path.is_file(), f"filingqa/resources/{name} does not exist")
    # A5: the file "matches the package-data pattern resources/*.json, so pyproject.toml does not change".
    # No distribution is built here, as in the frozen check of ticker_aliases.json.
    rules = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["filingqa"]
    test.assertIn("resources/*.json", rules)
    test.assertTrue(fnmatch.fnmatchcase(f"resources/{name}", "resources/*.json"))
    test.assertEqual(path.parent, ROOT / "filingqa" / "resources")


class PricesFileTests(unittest.TestCase):
    def test_the_file_is_one_strict_json_object_keyed_by_exactly_the_four_models(self):
        prices = load(self, "prices.json")
        self.assertIsInstance(prices, dict)
        # The four OpenAI models, plus the Voyage embedding model priced since RD23.
        self.assertEqual(set(prices), set(PRICES) | {"voyage-4-large"})

    def test_every_entry_has_exactly_the_five_keys(self):
        prices = load(self, "prices.json")
        for model in PRICES:
            with self.subTest(model=model):
                self.assertIsInstance(prices[model], dict)
                self.assertEqual(set(prices[model]), {"input", "cached_input", "output", "read", "source"})

    def test_every_price_is_the_string_of_a11_written_with_two_decimal_places(self):
        # Ruling I.15.10: every price is written with two decimal places.
        prices = load(self, "prices.json")
        for model, expected in PRICES.items():
            for name, value in zip(("input", "cached_input", "output"), expected):
                with self.subTest(model=model, price=name):
                    held = prices[model][name]
                    self.assertIs(type(held), str)
                    self.assertRegex(held, r"\A[0-9]+\.[0-9]{2}\Z")
                    self.assertEqual(held, value)

    def test_the_whole_file_is_exactly_the_table_of_a11(self):
        self.assertEqual(load(self, "prices.json"), {
            **{model: {"input": a, "cached_input": b, "output": c, "read": "2026-12-01", "source": PRICING_PAGE}
               for model, (a, b, c) in PRICES.items()},
            "voyage-4-large": {"input": "0.12", "read": "2026-12-02",
                               "source": "https://docs.voyageai.com/docs/pricing"},
        })

    def test_cached_input_is_cheaper_than_input_and_input_than_output_for_every_model(self):
        prices = load(self, "prices.json")
        for model in PRICES:
            with self.subTest(model=model):
                entry = prices[model]
                self.assertLess(Decimal(entry["cached_input"]), Decimal(entry["input"]))
                self.assertLess(Decimal(entry["input"]), Decimal(entry["output"]))

    def test_every_entry_says_when_and_where_the_price_was_read(self):
        prices = load(self, "prices.json")
        for model in PRICES:
            with self.subTest(model=model):
                self.assertEqual(prices[model]["read"], "2026-12-01")
                self.assertEqual(prices[model]["source"], PRICING_PAGE)

    def test_the_file_is_packaged_by_the_existing_resources_rule(self):
        assert_packaged(self, "prices.json")


class InstructionsFileTests(unittest.TestCase):
    def test_the_file_is_one_strict_json_object_with_exactly_the_seven_versions(self):
        instructions = load(self, "instructions.json")
        self.assertIsInstance(instructions, dict)
        self.assertEqual(set(instructions), {"s3-1", "s3-1r", "s4-1", "s4-1r", "s8-1", "s8-1r", "s8-1w"})

    def test_each_version_has_exactly_mode_and_text_and_its_own_mode(self):
        instructions = load(self, "instructions.json")
        for version, mode in (("s3-1", "loop"), ("s3-1r", "retrieve")):
            with self.subTest(version=version):
                self.assertEqual(set(instructions[version]), {"mode", "text"})
                self.assertEqual(instructions[version]["mode"], mode)
                self.assertIs(type(instructions[version]["text"]), str)

    def test_the_loop_text_is_the_text_of_a5_exactly(self):
        text = load(self, "instructions.json")["s3-1"]["text"]
        self.assertEqual(text.split("\n"), list(LOOP_LINES))

    def test_the_retrieve_text_is_the_loop_text_with_the_evidence_block_in_place_of_how_to_find(self):
        text = load(self, "instructions.json")["s3-1r"]["text"]
        self.assertEqual(text.split("\n"), RETRIEVE_TEXT.split("\n"))

    def test_the_retrieve_text_follows_from_the_files_own_loop_text(self):
        instructions = load(self, "instructions.json")
        loop = instructions["s3-1"]["text"]
        find = "\n".join(FIND_BLOCK)
        self.assertEqual(loop.count(find), 1)
        self.assertEqual(instructions["s3-1r"]["text"], loop.replace(find, "\n".join(EVIDENCE_LINES)))

    def test_neither_text_ends_with_a_line_break_or_holds_a_carriage_return(self):
        # Ruling I.15.9: an instruction text has no final line break.
        instructions = load(self, "instructions.json")
        for version, last in (("s3-1", LOOP_LINES[-1]), ("s3-1r", LOOP_LINES[-1])):
            with self.subTest(version=version):
                text = instructions[version]["text"]
                self.assertTrue(text.endswith(last), repr(text[-40:]))
                self.assertFalse(text.startswith(("\n", " ")))
                self.assertNotIn("\r", text)

    def test_the_loop_text_holds_each_placeholder_exactly_once(self):
        text = load(self, "instructions.json")["s3-1"]["text"]
        self.assertEqual(text.count("{metrics}"), 1)
        self.assertEqual(text.count("{max_tool_calls}"), 1)
        self.assertIn("The metrics available are: {metrics}.", text)
        self.assertIn("You have at most {max_tool_calls} tool calls.", text)

    def test_filling_the_placeholders_by_replacement_leaves_the_json_examples_alone(self):
        # The caller replaces the two placeholders (A5); the braces of the JSON examples stay.
        text = load(self, "instructions.json")["s3-1"]["text"]
        filled = text.replace("{metrics}", "revenue").replace("{max_tool_calls}", "12")
        self.assertIn("The metrics available are: revenue.", filled)
        self.assertIn("You have at most 12 tool calls.", filled)
        self.assertIn('A part is {"text": "..."} or {"ref": "<handle>"}.', filled)
        self.assertEqual(filled.count("{"), text.count("{") - 2)
        self.assertEqual(filled.count("}"), text.count("}") - 2)

    def test_the_retrieve_text_names_neither_tool_and_holds_no_placeholder(self):
        text = load(self, "instructions.json")["s3-1r"]["text"]
        self.assertNotIn("get_facts", text)
        self.assertNotIn("search_text", text)
        self.assertNotIn("{metrics}", text)
        self.assertNotIn("{max_tool_calls}", text)
        self.assertIn("You cannot call tools.", text)

    def test_both_texts_name_the_four_reasons_and_the_four_section_kinds_of_the_reply(self):
        instructions = load(self, "instructions.json")
        for version in ("s3-1", "s3-1r"):
            for word in ("no evidence served", "company not in corpus", "period not covered",
                         "metric not available", "summary", "figures", "discussion", "comparison"):
                with self.subTest(version=version, word=word):
                    self.assertIn(f'"{word}"', instructions[version]["text"])

    def test_the_file_is_packaged_by_the_existing_resources_rule(self):
        assert_packaged(self, "instructions.json")


if __name__ == "__main__":
    unittest.main()
