""".env.example names every variable the code reads from the environment, with no values."""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
READ = re.compile(r"""os\.environ(?:\.get\(|\[)\s*["']([A-Z][A-Z0-9_]*)["']""")


def example() -> dict[str, str]:
    pairs = {}
    for line in (REPO / ".env.example").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, _, value = line.partition("=")
            pairs[name.strip()] = value.strip()
    return pairs


def read_by_code() -> set[str]:
    names = set()
    for folder in ("filingqa", "scripts"):
        for path in (REPO / folder).rglob("*.py"):
            names |= set(READ.findall(path.read_text()))
    return names


class EnvExample(unittest.TestCase):
    def test_lists_every_variable_the_code_reads(self):
        self.assertLessEqual(read_by_code(), set(example()))

    def test_lists_the_sec_contact_and_the_keys(self):
        self.assertLessEqual({"SEC_CONTACT", "OPENAI_API_KEY", "VOYAGE_API_KEY", "ANTHROPIC_API_KEY",
                              "FILINGQA_TOKEN"}, set(example()))

    def test_holds_no_values(self):
        self.assertEqual({k: v for k, v in example().items() if v}, {})

    def test_the_embedder_key_names_are_found(self):
        # embed.py reads its key through a class attribute, not a literal in os.environ.get.
        source = (REPO / "filingqa" / "embed.py").read_text()
        for name in re.findall(r'_key_variable = "([A-Z_]+)"', source):
            self.assertIn(name, example())


if __name__ == "__main__":
    unittest.main()
