"""COH builds spelling vocabularies from an already-loaded catalog."""
import copy
import unittest
from dataclasses import replace
from unittest.mock import patch

from filingqa import companies
from tests.filingqa.companies.test_companies_s8 import BANK, entry


class SpellingNamesTests(unittest.TestCase):
    def setUp(self):
        self.table = companies.Table(
            companies=(
                entry(1, "HBAN", "HUNTINGTON&Bancshares Inc.", ["bancshares", "O'Brien",
                      "dealer2BROKER"], *BANK, classes=("HBANP",), former=("People’s Trust", "United")),
                entry(2, "ES", "Eversource", ["utilities"], *BANK, former=("Northeast",)),
                entry(3, "RF", "Regions", ["Financial", "United"], *BANK, former=("AmSouth",)),
            ),
            aliases={"v": 1, "names": {"Northern/Bankers": "HBAN", "Valley Bank Financial": "RF"},
                     "common_words": ["unused"], "ticker_words": [], "sectors": {}},
            stored=frozenset({"HBANP", "ES"}), sha256="a" * 64,
        )
        self.bank = ["bancshares", "broker", "dealer", "huntington", "obrien", "peoples", "united"]
        self.known = sorted(self.bank + ["amsouth", "bankers", "eversource", "financial",
                                        "northeast", "northern", "regions", "utilities", "valley"])

    def test_scope_uses_catalog_words_for_resolved_tickers(self):
        resolution = {"companies": [
            {"ticker": ticker, "name": "Display only"} for ticker in ("HBANP", "MISSING", "ES", "HBANP")
        ], "not_in_corpus": [{"ticker": "RF", "name": "Regions"}]}
        self.assertEqual(companies.spelling_names(self.table, resolution), {
            "scope": {"ES": ["eversource", "northeast", "utilities"], "HBANP": self.bank},
            "known": self.known,
        })

    def test_global_words_survive_absent_or_unsuccessful_resolution(self):
        for resolution in (None, {"v": 1, "error": "unresolved"}, {"v": 1}, {"companies": []}):
            with self.subTest(resolution=resolution):
                self.assertEqual(companies.spelling_names(self.table, resolution),
                                 {"scope": {}, "known": self.known})

    def test_first_catalog_row_supplies_words_for_a_shared_ticker(self):
        summit = entry(20, "DUP", "Summit", ["highlands"], *BANK, former=("Ridgeway",))
        alpine = entry(10, "DUP", "Alpine", ["foothills"], *BANK, former=("Lowland",))
        known = ["alpine", "foothills", "highlands", "lowland", "ridgeway", "summit"]
        for first, second, scoped in (
            (summit, alpine, ["highlands", "ridgeway", "summit"]),
            (alpine, summit, ["alpine", "foothills", "lowland"]),
        ):
            with self.subTest(first=first["name"]):
                table = replace(self.table, companies=(first, second), stored=frozenset({"DUP"}),
                                aliases={**self.table.aliases, "names": {}})
                resolution = {"companies": [{"ticker": "DUP", "name": second["name"]}]}
                self.assertEqual(companies.spelling_names(table, resolution),
                                 {"scope": {"DUP": scoped}, "known": known})

    def test_repeat_calls_are_pure_and_use_only_the_given_table(self):
        resolution = {"companies": [{"ticker": "ES", "name": "Eversource"}]}
        original = copy.deepcopy((self.table, resolution))
        small = companies.Table(companies=(entry(4, "F", "Ford Motor", ["ford"], *BANK),),
                                aliases={**self.table.aliases, "names": {"Lincoln": "F"}},
                                stored=frozenset({"F"}), sha256="b" * 64)
        with (patch("builtins.open", side_effect=AssertionError("unexpected file read")),
              patch("io.open", side_effect=AssertionError("unexpected file read"))):
            for _ in range(2):
                self.assertEqual(companies.spelling_names(self.table, resolution),
                                 {"scope": {"ES": ["eversource", "northeast", "utilities"]},
                                  "known": self.known})
                self.assertEqual(companies.spelling_names(small, {"companies": [{"ticker": "F"}]}),
                                 {"scope": {"F": []}, "known": ["lincoln"]})
        self.assertEqual((self.table, resolution), original)
