"""A company table built for part of the catalog loads (rebuild audit G9).

company_aliases.json names targets from the whole catalog (amex -> AXP). A table built
for a few companies lacks most of them. Such an alias is dropped when the full table in
filingqa/resources holds its target; a target that no table holds is a typo and still
refused, for a partial table and for the full one.
"""
import json
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path

from filingqa import companies

RESOURCES = Path(companies.__file__).resolve().parent / "resources"
FULL = RESOURCES / "companies.json"
ALIASES = RESOURCES / "company_aliases.json"


def full_table():
    return json.loads(FULL.read_bytes())


class PartialScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.aliases = json.loads(ALIASES.read_bytes())

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def partial(self, tickers):
        table = full_table()
        kept = [row for row in table["companies"] if set(row["tickers"]) & set(tickers)]
        self.assertEqual(len(kept), len(tickers))
        return self.write("partial.json", {**table, "companies": kept})

    def test_a_partial_table_loads_with_the_tracked_aliases(self):
        path = self.partial(["KO", "JPM"])
        table = companies.load(companies_path=path)
        self.assertEqual({target for target in table.aliases["names"].values()}, {"KO", "JPM"})
        self.assertEqual(table.aliases["names"]["coke"], "KO")
        self.assertEqual(table.aliases["names"]["jpmorgan"], "JPM")
        self.assertNotIn("amex", table.aliases["names"])
        # The other parts of the alias file are kept as they are.
        for key in ("common_words", "ticker_words", "sectors"):
            self.assertEqual(table.aliases[key], self.aliases[key])

    def test_a_dropped_alias_is_not_resolved_and_does_not_fail(self):
        table = companies.load(companies_path=self.partial(["KO"]))
        self.assertEqual(companies.lookup(table, "coke")["ticker"], "KO")
        self.assertNotEqual(companies.lookup(table, "amex").get("ticker"), "AXP")

    def test_the_hash_is_of_the_files_as_read(self):
        path = self.partial(["KO"])
        once = companies.load(companies_path=path).sha256
        self.assertEqual(companies.load(companies_path=path).sha256, once)
        self.assertNotEqual(companies.load().sha256, once)

    def test_a_typo_target_is_refused_in_a_partial_table(self):
        aliases = self.write("aliases.json", {
            **self.aliases, "names": {**self.aliases["names"], "coca": "KOO"}})
        with self.assertRaises(ValueError) as error:
            companies.load(companies_path=self.partial(["KO"]), aliases_path=aliases)
        self.assertIn("'KOO'", str(error.exception))
        self.assertIn("aliases.json", str(error.exception))

    def test_a_typo_target_is_refused_in_the_full_table(self):
        aliases = self.write("aliases.json", {
            **self.aliases, "names": {**self.aliases["names"], "coca": "KOO"}})
        with self.assertRaises(ValueError) as error:
            companies.load(aliases_path=aliases)
        self.assertIn("'KOO'", str(error.exception))

    def test_a_non_string_target_is_refused_in_a_partial_table(self):
        aliases = self.write("aliases.json", {
            **self.aliases, "names": {**self.aliases["names"], "coca": ["KO"]}})
        with self.assertRaises(ValueError):
            companies.load(companies_path=self.partial(["KO"]), aliases_path=aliases)

    def test_the_full_table_is_strict_whatever_path_names_it(self):
        # The tracked file named by a relative path is still the full table: no alias
        # is dropped against itself.
        aliases = self.write("aliases.json", {
            **self.aliases, "names": {**self.aliases["names"], "coca": "KOO"}})
        with chdir(RESOURCES), self.assertRaises(ValueError):
            companies.load(companies_path=Path("companies.json"), aliases_path=aliases)

    def test_the_tracked_tables_load_unchanged(self):
        table = companies.load()
        self.assertEqual(table.aliases, self.aliases)
        self.assertEqual(len(table.companies), len(full_table()["companies"]))


if __name__ == "__main__":
    unittest.main()
