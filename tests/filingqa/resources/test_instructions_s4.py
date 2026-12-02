"""S4 atom IS2: the instruction texts `s4-1` (loop) and `s4-1r` (retrieve).

Design: plan-s4.md row IS2 and design-v1-s4.md part E (M2) and G9. The new texts are those of
`s3-1` and `s3-1r` (design-v1-s3.md A5, pinned by tests/filingqa/resources/test_resources_s3.py)
with two changes:

- the handle sentence reads "A handle starts with F- (a reported figure), C- (a figure we
  computed from reported figures) or S- (an excerpt)";
- the line "Do not calculate" is followed by "Ask get_facts for a computed figure by its name
  (for example ebitda) and cite its C- handle; say in words that it is computed".

`s3-1` and `s3-1r` stay exactly as they are.

The two new sentences may wrap onto two-space continuation lines, as in S3 A5.
All text outside the edits is compared exactly, including indentation and line breaks.
"""
import json
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

RESOURCES = ROOT / "filingqa" / "resources"
FILE = RESOURCES / "instructions.json"

# design-v1-s3.md A5, the text of s3-1, line by line (as test_resources_s3.py has it).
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

# design-v1-s3.md A5, the block that replaces HOW TO FIND EVIDENCE in s3-1r.
EVIDENCE_LINES = (
    "THE EVIDENCE",
    "- The evidence has already been fetched and is listed after the question. You cannot call tools.",
    "- Each call's result is JSON. Items of kind \"evidence\" carry a handle. A handle starts with",
    "  F- (a figure) or S- (an excerpt). Items of kind \"status\" are not evidence and cannot be cited.",
    "- If the evidence does not answer the question, say so in not_found.",
)

FIND_BLOCK = LOOP_LINES[LOOP_LINES.index("HOW TO FIND EVIDENCE"):LOOP_LINES.index("HOW TO REPLY") - 1]
RETRIEVE_LINES = tuple("\n".join(LOOP_LINES).replace("\n".join(FIND_BLOCK), "\n".join(EVIDENCE_LINES)).split("\n"))
S3 = {"s3-1": "\n".join(LOOP_LINES), "s3-1r": "\n".join(RETRIEVE_LINES)}

# IS2 quotes the words. Keep A5's sentence-ending punctuation and continuation indent.
OLD_HANDLE = "A handle starts with F- (a figure) or S- (an excerpt)."
S3_HANDLE = {"s3-1": OLD_HANDLE, "s3-1r": OLD_HANDLE.replace("with F-", "with\n  F-")}
NEW_HANDLE = ("A handle starts with F- (a reported figure), C- (a figure we computed from reported "
              "figures) or S- (an excerpt).")
ASK_BY_NAME = ("Ask get_facts for a computed figure by its name (for example ebitda) and cite its C- handle; "
               "say in words that it is computed.")

PAIRS = (("s4-1", "s3-1", "loop"), ("s4-1r", "s3-1r", "retrieve"))


def _no_constant(name):
    raise ValueError(f"not strict JSON: {name}")


def _no_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def load(test):
    test.assertTrue(FILE.is_file(), "filingqa/resources/instructions.json does not exist")
    return json.loads(FILE.read_bytes().decode("utf-8"), parse_constant=_no_constant,
                      object_pairs_hook=_no_duplicates)


def text_of(test, version):
    instructions = load(test)
    test.assertIn(version, instructions, f"no entry {version!r} in instructions.json")
    return instructions[version]["text"]


def wrapped_sentence(sentence):
    return r"(?: |\n  )".join(re.escape(word) for word in sentence.split(" "))


HANDLE_PATTERN = re.compile(wrapped_sentence(NEW_HANDLE))
# The addition may continue the calculation bullet or start the next bullet.
ASK_PATTERN = re.compile(r"(?: |\n  |\n- )" + wrapped_sentence(ASK_BY_NAME))


class FileTests(unittest.TestCase):
    def test_the_file_holds_exactly_the_s3_s4_and_s8_versions(self):
        self.assertEqual(set(load(self)), {"s3-1", "s3-1r", "s4-1", "s4-1r", "s8-1", "s8-1r", "s8-1w"})

    def test_each_s4_version_has_exactly_mode_and_text_and_its_own_mode(self):
        instructions = load(self)
        for version, _, mode in PAIRS:
            with self.subTest(version=version):
                self.assertIn(version, instructions)
                self.assertEqual(set(instructions[version]), {"mode", "text"})
                self.assertEqual(instructions[version]["mode"], mode)
                self.assertIs(type(instructions[version]["mode"]), str)
                self.assertIs(type(instructions[version]["text"]), str)

    def test_the_file_is_strict_json_with_no_key_written_twice(self):
        """DELIBERATE PIN: the loading rule of IS1 holds for the file IS2 extends."""
        self.assertIsInstance(load(self), dict)
        self.assertFalse(FILE.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_the_file_is_still_packaged_by_the_existing_resources_rule(self):
        """DELIBERATE PIN: IS2 adds entries to a file pyproject.toml already packages."""
        rules = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["filingqa"]
        self.assertIn("resources/*.json", rules)
        self.assertTrue(FILE.is_file())


class S3UnchangedTests(unittest.TestCase):
    def test_the_s3_entries_are_unchanged_byte_for_byte(self):
        """DELIBERATE PIN: IS2 leaves `s3-1` and `s3-1r` exactly as IS1 wrote them."""
        instructions = load(self)
        for version, mode in (("s3-1", "loop"), ("s3-1r", "retrieve")):
            with self.subTest(version=version):
                self.assertEqual(instructions[version], {"mode": mode, "text": S3[version]})

    def test_the_s3_texts_still_say_a_handle_starts_with_f_or_s(self):
        """DELIBERATE PIN: the new handle sentence is in the s4 texts only."""
        instructions = load(self)
        for version in ("s3-1", "s3-1r"):
            with self.subTest(version=version):
                self.assertIn(S3_HANDLE[version], instructions[version]["text"])
                self.assertNotIn("C-", instructions[version]["text"])
                self.assertNotIn("computed", instructions[version]["text"])


class S4TextTests(unittest.TestCase):
    def test_the_handle_sentence_names_f_c_and_s_handles(self):
        for version, _, _ in PAIRS:
            with self.subTest(version=version):
                self.assertEqual(len(HANDLE_PATTERN.findall(text_of(self, version))), 1)

    def test_the_computed_figure_instruction_immediately_follows_the_calculation_rule(self):
        rule_end = "lower in words when both figures are cited in the same claim."
        following_rule = "\n- Use only handles you received in this request."
        pattern = re.escape(rule_end) + ASK_PATTERN.pattern + re.escape(following_rule)
        for version, _, _ in PAIRS:
            with self.subTest(version=version):
                self.assertRegex(text_of(self, version), pattern)

    def test_restoring_only_the_two_edits_recovers_the_exact_s3_text(self):
        for version, base, _ in PAIRS:
            with self.subTest(version=version):
                text = text_of(self, version)
                restored, handles = HANDLE_PATTERN.subn(S3_HANDLE[base], text)
                self.assertEqual(handles, 1, "expected one computed-handle sentence")
                restored, additions = ASK_PATTERN.subn("", restored)
                self.assertEqual(additions, 1, "expected one Ask get_facts sentence")
                self.assertEqual(restored, S3[base])


class PlaceholderTests(unittest.TestCase):
    def test_the_loop_text_holds_each_placeholder_exactly_once(self):
        text = text_of(self, "s4-1")
        self.assertEqual(text.count("{metrics}"), 1)
        self.assertEqual(text.count("{max_tool_calls}"), 1)
        self.assertIn("The metrics available are: {metrics}.", text)
        self.assertIn("You have at most {max_tool_calls} tool calls.", text)

    def test_filling_the_placeholders_by_replacement_leaves_every_other_brace_alone(self):
        text = text_of(self, "s4-1")
        filled = text.replace("{metrics}", "revenue, ebitda").replace("{max_tool_calls}", "12")
        self.assertIn("The metrics available are: revenue, ebitda.", filled)
        self.assertIn("You have at most 12 tool calls.", filled)
        self.assertIn('A part is {"text": "..."} or {"ref": "<handle>"}.', filled)
        self.assertEqual(filled.count("{"), text.count("{") - 2)
        self.assertEqual(filled.count("}"), text.count("}") - 2)

    def test_the_retrieve_text_holds_no_placeholder_and_still_says_no_tool_can_be_called(self):
        text = text_of(self, "s4-1r")
        self.assertNotIn("{metrics}", text)
        self.assertNotIn("{max_tool_calls}", text)
        self.assertNotIn("search_text", text)
        self.assertIn("You cannot call tools.", text)

    def test_both_texts_name_the_four_reasons_and_the_four_section_kinds_of_the_reply(self):
        for version, _, _ in PAIRS:
            text = text_of(self, version)
            for word in ("no evidence served", "company not in corpus", "period not covered",
                         "metric not available", "summary", "figures", "discussion", "comparison"):
                with self.subTest(version=version, word=word):
                    self.assertIn(f'"{word}"', text)


if __name__ == "__main__":
    unittest.main()
