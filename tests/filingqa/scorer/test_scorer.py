"""TA1 and SC1 to SC9 (design-v1-s1b.md, parts B and C): the retrieval scorer.

The store is tests/support/s1b.py's SCORER_FILINGS: fourteen passages of six words each, in
which "tariff", "lithium" and "risks" each occur once in exactly three passages. A passage's
BM25 score is then proportional to the number of query words it holds, and equal scores are
ordered by accession, block, start. Every expected number below is worked out from that.

Passages per company: AAA 7, BBB 3, GOOGL 3, CCC 1.
Expected ("latest") filings: AAA A_K2 and A_Q1 (3 of its 7 passages), BBB B_K1 (2 of 3),
GOOGL G_K1 (3 of 3), CCC none (it has no 10-K).

Part F of the design (the designer's rulings) governs where it differs from part C. The
key names of the gold part of run's result are those of ruling 19.
"""
import fnmatch
import hashlib
import importlib.resources
import inspect
import io
import json
import os
import sqlite3
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, B_K0, B_K1, G_K1, NICKEL_BLOCK, NICKEL_CUT,
    assert_matches, build_store, chance, filing, passage_id, scorer_store, sha256_file,
)

try:
    from filingqa import scorer
except ImportError:      # the module does not exist before SC1; each test then fails on use
    scorer = None

ALIASES = {"BRK": "BRK.B", "GOOG": "GOOGL"}
STOPWORD_TEXT = """
a an and are as at be been both by can did do does each for from has have how i if in into is it
its just me more most my of on or our over per s say says so than that the their them there these
they this those to up us was we were what when where which who why will with would you your about
above across after also among any between during either ever every give given had he her his she
him list show tell much many
according company companies describe describes described disclose discloses filing filings flag
flags main mention mentions report reports reported latest recent recently changed change compare
compared differ different last year years quarter quarters since today
"""
ROW_KEYS = {"id", "category", "period", "status", "skip_reason", "query", "words",
            "all_words_results", "missing", "unscoped", "company_hit", "company_chance",
            "companies", "filing_hit", "filing_chance"}
COMPANY_KEYS = {"ticker", "store_ticker", "expected_filings", "results", "filing_hit", "filing_chance"}

# The first passage of each filing that matches one of the three query words.
P_A_K1 = passage_id(A_K1, 0, 0, 45)   # "Cobalt sourcing tariff lithium risks persist."  three words
P_A_K2 = passage_id(A_K2, 0, 0, 49)   # "Tariff lithium exposure widened again materially."  two
P_B_K1 = passage_id(B_K1, 0, 0, 47)   # "Lithium risks intensified amid Cobalt Sourcing."  two
P_A_Q1 = passage_id(A_Q1, 0, 0, 45)   # "Tariff schedules shifted across border lanes."  one
P_G_K1 = passage_id(G_K1, 0, 0, 51)   # "Advertising risks rose throughout European markets."  one

MAIN = {"id": "Q001", "category": "risk_compare", "period": "latest", "companies": ["AAA", "BBB"],
        "question": "What tariff and lithium risks do AAA and BBB flag?"}
# Any-word order for MAIN over the whole store: three words, then two (tie: accession),
# then one (tie: accession).
MAIN_UNSCOPED = [
    {"rank": 1, "ticker": "AAA", "accession": A_K1, "form": "10-K", "filed": "2025-02-10", "passage_id": P_A_K1},
    {"rank": 2, "ticker": "AAA", "accession": A_K2, "form": "10-K", "filed": "2026-02-10", "passage_id": P_A_K2},
    {"rank": 3, "ticker": "BBB", "accession": B_K1, "form": "10-K", "filed": "2026-01-15", "passage_id": P_B_K1},
    {"rank": 4, "ticker": "AAA", "accession": A_Q1, "form": "10-Q", "filed": "2026-05-10", "passage_id": P_A_Q1},
    {"rank": 5, "ticker": "GOOGL", "accession": G_K1, "form": "10-K", "filed": "2026-02-01", "passage_id": P_G_K1},
]
MAIN_AAA_RESULTS = [
    {"rank": 1, "accession": A_K1, "form": "10-K", "filed": "2025-02-10", "passage_id": P_A_K1},
    {"rank": 2, "accession": A_K2, "form": "10-K", "filed": "2026-02-10", "passage_id": P_A_K2},
    {"rank": 3, "accession": A_Q1, "form": "10-Q", "filed": "2026-05-10", "passage_id": P_A_Q1},
]
MAIN_BBB_RESULTS = [
    {"rank": 1, "accession": B_K1, "form": "10-K", "filed": "2026-01-15", "passage_id": P_B_K1},
]


def use(name):
    if scorer is None:
        raise AssertionError("filingqa.scorer does not exist")
    return getattr(scorer, name)


def write_json(path, value):
    Path(path).write_text(json.dumps(value), encoding="utf-8")
    return Path(path)


class ScorerTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)

    def scorer_db(self):
        self.store_path = scorer_store(self.folder)
        db = store.open_store(self.store_path)   # read-only: the scorer must not write
        self.addCleanup(db.close)
        return db

    def built(self, filings, name="other.sqlite"):
        db = store.open_store(build_store(self.folder / name, filings))
        self.addCleanup(db.close)
        return db


class AliasFileTests(unittest.TestCase):
    """TA1."""

    def test_the_alias_file_is_exactly_the_two_question_tickers(self):
        path = ROOT / "filingqa" / "resources" / "ticker_aliases.json"
        self.assertTrue(path.is_file(), "filingqa/resources/ticker_aliases.json does not exist")
        loaded = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(type(loaded), dict)
        self.assertEqual(loaded, {"BRK": "BRK.B", "GOOG": "GOOGL"})
        pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=list)
        self.assertEqual(sorted(pairs), [("BRK", "BRK.B"), ("GOOG", "GOOGL")])   # no repeated key

    def test_the_alias_file_is_where_the_package_data_rule_and_the_package_find_it(self):
        # TA1: "packaged by the existing resources/*.json rule". No distribution is built
        # here; this holds the rule in pyproject.toml and the file's place under it together.
        path = ROOT / "filingqa" / "resources" / "ticker_aliases.json"
        self.assertTrue(path.is_file(), "filingqa/resources/ticker_aliases.json does not exist")
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        rules = project["tool"]["setuptools"]["package-data"]["filingqa"]
        self.assertIn("resources/*.json", rules)
        self.assertTrue(any(fnmatch.fnmatchcase("resources/ticker_aliases.json", rule) for rule in rules))
        packaged = importlib.resources.files("filingqa").joinpath("resources", "ticker_aliases.json")
        self.assertEqual(json.loads(packaged.read_text(encoding="utf-8")), {"BRK": "BRK.B", "GOOG": "GOOGL"})


class KeywordTests(unittest.TestCase):
    """SC1."""

    def test_stopwords_is_a_frozenset_of_exactly_the_listed_words(self):
        stopwords = use("STOPWORDS")
        self.assertIs(type(stopwords), frozenset)
        expected = frozenset(STOPWORD_TEXT.split())
        self.assertEqual(len(expected), 128)
        self.assertEqual(stopwords - expected, frozenset())
        self.assertEqual(expected - stopwords, frozenset())

    def test_the_stated_example(self):
        self.assertEqual(use("keywords")("What are the main risks NVIDIA flags in its latest filings?"),
                         ["risks", "nvidia"])

    def test_words_of_digits_only_are_dropped_and_mixed_words_kept(self):
        keywords = use("keywords")
        self.assertEqual(keywords("Revenue 2025 q3 10k 10 K in fiscal 2024"), ["revenue", "q3", "10k", "k", "fiscal"])
        self.assertEqual(keywords("007 42"), [])

    def test_order_is_kept_words_are_lower_cased_and_not_repeated(self):
        keywords = use("keywords")
        # "Not repeated" is search.query_words' own behaviour (it keeps the first of each
        # word), which SC1 takes over by returning query_words' list without the stop words.
        self.assertEqual(keywords("Tesla THE Risks; apple's tesla supply-chain RISKS"),
                         ["tesla", "risks", "apple", "supply", "chain"])
        # No stemming: "reports" is a stop word and "reporting" is not; "risk" and "risks" both stay.
        self.assertEqual(keywords("risk risks reports reporting"), ["risk", "risks", "reporting"])

    def test_it_may_return_an_empty_list(self):
        keywords = use("keywords")
        self.assertEqual(keywords("What is it?"), [])
        self.assertEqual(keywords("The company's latest filings, 2025"), [])
        self.assertEqual(keywords(""), [])
        self.assertEqual(keywords("?! ___"), [])


class ResolveTests(ScorerTestCase):
    """SC2."""

    def test_a_ticker_the_store_has_is_returned_as_it_is(self):
        db = self.scorer_db()
        resolve = use("resolve")
        self.assertEqual(resolve(db, "AAA", {}), "AAA")
        self.assertEqual(resolve(db, "GOOGL", ALIASES), "GOOGL")
        # The store's own spelling wins over an alias for the same name.
        self.assertEqual(resolve(db, "AAA", {"AAA": "BBB"}), "AAA")

    def test_an_alias_is_used_only_when_the_store_has_its_target(self):
        db = self.scorer_db()
        resolve = use("resolve")
        self.assertEqual(resolve(db, "GOOG", ALIASES), "GOOGL")
        self.assertIsNone(resolve(db, "GOOG", {}))
        self.assertIsNone(resolve(db, "BRK", ALIASES))        # BRK.B is not in this store
        self.assertIsNone(resolve(db, "ZZZ", ALIASES))
        self.assertIsNone(resolve(db, "ZZZ", {"ZZZ": "YYY"}))

    def test_matching_is_exact(self):
        db = self.scorer_db()
        resolve = use("resolve")
        for ticker in ("aaa", "AA", "AAAA", "GOOG", "GOOGL "):
            with self.subTest(ticker=ticker):
                self.assertIsNone(resolve(db, ticker, {}))
        # An alias is followed once, not chained.
        self.assertIsNone(resolve(db, "X", {"X": "GOOG", "GOOG": "GOOGL"}))

    def test_matching_is_case_sensitive_for_the_ticker_the_alias_and_its_target(self):
        # Ruling 21: resolve matches tickers exactly, case-sensitively.
        db = self.scorer_db()
        resolve = use("resolve")
        self.assertIsNone(resolve(db, "googl", {}))
        self.assertIsNone(resolve(db, "Googl", ALIASES))
        self.assertIsNone(resolve(db, "goog", ALIASES))                 # the alias is "GOOG"
        self.assertIsNone(resolve(db, "GOOG", {"goog": "GOOGL"}))
        self.assertIsNone(resolve(db, "GOOG", {"GOOG": "googl"}))       # the store has "GOOGL"
        self.assertEqual(resolve(db, "GOOG", {"GOOG": "GOOGL", "goog": "AAA"}), "GOOGL")
        # A store with two tickers that differ in case only: each resolves to itself.
        mixed = self.built([filing("0000000006-26-000001", "Abc", "10-K", "2026-02-01", []),
                            filing("0000000007-26-000001", "ABC", "10-K", "2026-02-01", [])], "mixed.sqlite")
        self.assertEqual(resolve(mixed, "Abc", {}), "Abc")
        self.assertEqual(resolve(mixed, "ABC", {}), "ABC")
        self.assertIsNone(resolve(mixed, "abc", {}))
        self.assertEqual(resolve(mixed, "abc", {"abc": "Abc"}), "Abc")

    def test_a_filing_is_enough_the_company_needs_no_passage(self):
        db = self.built([filing("0000000006-26-000001", "WWW", "10-K", "2026-02-01", [])])
        resolve = use("resolve")
        self.assertEqual(db.execute("SELECT count(*) FROM passage").fetchone()[0], 0)
        self.assertEqual(resolve(db, "WWW", {}), "WWW")
        self.assertEqual(resolve(db, "W", {"W": "WWW"}), "WWW")     # as an alias's target too
        self.assertIsNone(resolve(db, "W", {}))


class ExpectedFilingsTests(ScorerTestCase):
    """SC3."""

    K_OLD, Q_OLD = "0000000009-25-000001", "0000000009-25-000002"
    K_NEW_A, K_NEW_B = "0000000009-26-000001", "0000000009-26-000002"
    Q_SAME_DAY, K_AMENDED = "0000000009-26-000003", "0000000009-26-000004"
    Q_LATE, Q_MID_2, Q_MID_1 = "0000000009-26-000005", "0000000009-26-000008", "0000000009-26-000009"
    Q_AMENDED, OTHER_FORM = "0000000009-26-000010", "0000000009-26-000011"
    K_EARLIER_HIGH = "0000000009-26-000099"   # filed before the newest 10-K, highest accession
    U_Q, V_K_AMENDED, V_Q, W_K, T_OTHER_Q = (
        "0000000008-26-000001", "0000000007-26-000001", "0000000007-26-000002",
        "0000000006-26-000001", "0000000005-26-000001",
    )

    def filings_db(self):
        return self.built([
            filing(self.K_OLD, "TTT", "10-K", "2025-02-01", []),
            filing(self.Q_OLD, "TTT", "10-Q", "2025-05-01", []),
            filing(self.K_NEW_A, "TTT", "10-K", "2026-02-01", []),
            filing(self.K_NEW_B, "TTT", "10-K", "2026-02-01", []),
            filing(self.Q_SAME_DAY, "TTT", "10-Q", "2026-02-01", []),
            filing(self.K_AMENDED, "TTT", "10-K", "2026-03-01", [], is_amendment=1),
            filing(self.Q_LATE, "TTT", "10-Q", "2026-08-01", []),
            filing(self.Q_MID_2, "TTT", "10-Q", "2026-05-01", []),
            filing(self.Q_MID_1, "TTT", "10-Q", "2026-05-01", []),
            filing(self.Q_AMENDED, "TTT", "10-Q", "2026-09-01", [], is_amendment=1),
            filing(self.OTHER_FORM, "TTT", "8-K", "2026-10-01", []),
            filing(self.K_EARLIER_HIGH, "TTT", "10-K", "2025-06-01", []),
            filing(self.T_OTHER_Q, "SSS", "10-Q", "2026-07-01", []),
            filing(self.U_Q, "UUU", "10-Q", "2026-06-01", []),
            filing(self.V_K_AMENDED, "VVV", "10-K", "2026-02-01", [], is_amendment=1),
            filing(self.V_Q, "VVV", "10-Q", "2026-06-01", []),
            filing(self.W_K, "WWW", "10-K", "2026-02-01", []),
        ])

    def test_latest_is_the_newest_unamended_10k_then_the_unamended_10qs_filed_after_it(self):
        db = self.filings_db()
        # Newest 10-K by (filed, accession): two were filed on 2026-02-01 and the later
        # accession wins; the amendment filed after them is skipped; the 10-K filed in 2025
        # with the highest accession of all loses, because filed comes first. Then the 10-Qs filed
        # strictly later, by (filed, accession): the two of 2026-05-01 in accession order,
        # then the one of 2026-08-01 although its accession is lower. Left out: the 10-Q of
        # the 10-K's own day, the earlier 10-Q, the amended 10-Q, the 8-K, another company's.
        self.assertEqual(use("expected_filings")(db, "TTT", "latest"),
                         [self.K_NEW_B, self.Q_MID_2, self.Q_MID_1, self.Q_LATE])

    def test_a_company_that_has_just_filed_its_10k_has_that_one_filing(self):
        db = self.filings_db()
        self.assertEqual(use("expected_filings")(db, "WWW", "latest"), [self.W_K])

    def test_none_when_the_company_has_no_unamended_10k(self):
        db = self.filings_db()
        expected_filings = use("expected_filings")
        self.assertIsNone(expected_filings(db, "UUU", "latest"))    # 10-Q only
        self.assertIsNone(expected_filings(db, "VVV", "latest"))    # its only 10-K is an amendment
        self.assertIsNone(expected_filings(db, "NONE", "latest"))   # not in the store

    def test_none_for_any_period_other_than_exactly_latest(self):
        db = self.filings_db()
        expected_filings = use("expected_filings")
        for period in ("last two years", "Latest", "latest ", "", "fiscal 2025 (year ended June 2025)"):
            with self.subTest(period=period):
                self.assertIsNone(expected_filings(db, "TTT", period))

    def test_on_the_scorer_store(self):
        db = self.scorer_db()
        expected_filings = use("expected_filings")
        self.assertEqual(expected_filings(db, "AAA", "latest"), [A_K2, A_Q1])
        self.assertEqual(expected_filings(db, "BBB", "latest"), [B_K1])
        self.assertEqual(expected_filings(db, "GOOGL", "latest"), [G_K1])
        self.assertIsNone(expected_filings(db, "CCC", "latest"))


class ScoreQuestionCompanyTests(ScorerTestCase):
    """SC4."""

    def test_signature(self):
        parameters = inspect.signature(use("score_question")).parameters
        self.assertEqual(list(parameters), ["db", "question", "ks", "aliases"])
        self.assertEqual(tuple(parameters["ks"].default), (5, 10))
        self.assertIsNone(parameters["aliases"].default)

    def test_a_control_question_is_skipped_with_five_keys_and_nothing_else(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q090", category="control")
        self.assertEqual(use("score_question")(db, question, aliases={}), {
            "id": "Q090", "category": "control", "period": "latest",
            "status": "skipped", "skip_reason": "control",
        })
        # A control that names no company the store has is still skipped as a control.
        nowhere = dict(question, companies=["ZZZ"])
        self.assertEqual(use("score_question")(db, nowhere, aliases={})["skip_reason"], "control")

    def test_a_question_whose_companies_all_fail_to_resolve_is_skipped(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q050", companies=["ZZZ", "GOOG"], period="last two years")
        self.assertEqual(use("score_question")(db, question, aliases={}), {
            "id": "Q050", "category": "risk_compare", "period": "last two years",
            "status": "skipped", "skip_reason": "company_not_in_store",
        })

    def test_words_query_and_the_all_word_count(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        self.assertEqual((row["id"], row["category"], row["period"]), ("Q001", "risk_compare", "latest"))
        self.assertEqual((row["status"], row["skip_reason"]), ("scored", None))
        self.assertEqual(row["words"], ["tariff", "lithium", "risks", "aaa", "bbb"])
        self.assertEqual(row["query"], "tariff lithium risks aaa bbb")
        # No passage holds all five words; any-word search still finds five.
        self.assertIs(type(row["all_words_results"]), int)
        self.assertEqual(row["all_words_results"], 0)
        self.assertEqual(row["missing"], [])

    def test_all_words_results_counts_all_word_matches_up_to_the_largest_k(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q002", companies=["AAA"], question="Tariff lithium?")
        # "tariff" and "lithium" are both in two passages (A_K1 and A_K2).
        self.assertEqual(use("score_question")(db, question, ks=(1, 3), aliases={})["all_words_results"], 2)
        self.assertEqual(use("score_question")(db, question, aliases={})["all_words_results"], 2)
        self.assertEqual(use("score_question")(db, question, ks=(1,), aliases={})["all_words_results"], 1)

    def test_the_all_word_search_is_over_every_company_not_the_named_ones(self):
        db = self.scorer_db()
        score_question = use("score_question")
        # "lithium" and "risks" are both in A_K1 and in B_K1: two over all companies, one in BBB.
        lithium = dict(MAIN, id="Q008", companies=["BBB"], question="Lithium risks?")
        self.assertEqual(score_question(db, lithium, ks=(1, 3), aliases={})["all_words_results"], 2)
        # "tariff" and "lithium" are both in A_K1 and A_K2 only: two over all, none in BBB.
        tariff = dict(MAIN, id="Q009", companies=["BBB"], question="Tariff lithium?")
        row = score_question(db, tariff, ks=(1, 3), aliases={})
        self.assertEqual((row["status"], row["all_words_results"]), ("scored", 2))

    def test_unscoped_is_the_any_word_list_over_all_companies_cut_to_the_largest_k(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        self.assertEqual(row["unscoped"], MAIN_UNSCOPED[:3])
        default = use("score_question")(db, MAIN, aliases={})
        self.assertEqual(default["unscoped"], MAIN_UNSCOPED)

    def test_company_hit_needs_every_resolved_company_in_the_first_k(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        # First 1: AAA only. First 3: AAA, AAA, BBB.
        assert_matches(self, row["company_hit"], {"1": False, "3": True})
        default = use("score_question")(db, MAIN, aliases={})
        assert_matches(self, default["company_hit"], {"5": True, "10": True})
        two = use("score_question")(db, MAIN, ks=(2, 3), aliases={})
        assert_matches(self, two["company_hit"], {"2": False, "3": True})

    def test_company_chance_is_the_product_of_each_companys_share_of_all_passages(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        # AAA has 7 of the 14 passages, BBB 3.
        assert_matches(self, row["company_chance"], {
            "1": (7 / 14) * (3 / 14),                                     # 0.107142857...
            "3": (1 - (7 / 14) ** 3) * (1 - (11 / 14) ** 3),              # 0.875 * 0.514941...
        })
        default = use("score_question")(db, MAIN, aliases={})
        assert_matches(self, default["company_chance"], {
            "5": chance(7 / 14, 5) * chance(3 / 14, 5),
            "10": chance(7 / 14, 10) * chance(3 / 14, 10),
        })
        self.assertAlmostEqual(row["company_chance"]["1"], 0.10714285714285714, places=12)
        self.assertAlmostEqual(row["company_chance"]["3"], 0.45057397959183676, places=12)

    def test_unresolved_companies_are_listed_as_missing_and_left_out_of_hit_and_chance(self):
        db = self.scorer_db()
        question = {"id": "Q003", "category": "risk", "period": "latest", "companies": ["ZZZ", "GOOG", "YYY"],
                    "question": "Which risks does GOOG flag versus ZZZ?"}
        row = use("score_question")(db, question, ks=(1, 3), aliases=ALIASES)
        self.assertEqual(row["status"], "scored")
        self.assertEqual(row["words"], ["risks", "goog", "versus", "zzz"])
        self.assertEqual(row["missing"], ["ZZZ", "YYY"])
        # "risks" is in one passage each of AAA, BBB and GOOGL: a three-way tie in accession order.
        self.assertEqual([(item["rank"], item["ticker"], item["accession"]) for item in row["unscoped"]],
                         [(1, "AAA", A_K1), (2, "BBB", B_K1), (3, "GOOGL", G_K1)])
        # Only GOOGL counts: it is the store's ticker that must appear, at rank 3.
        assert_matches(self, row["company_hit"], {"1": False, "3": True})
        assert_matches(self, row["company_chance"], {"1": 3 / 14, "3": 1 - (11 / 14) ** 3})

    def test_a_question_with_no_keyword_is_scored_with_empty_lists(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q004", question="What is it?")
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        self.assertEqual((row["status"], row["words"], row["query"]), ("scored", [], ""))
        self.assertEqual((row["all_words_results"], row["unscoped"]), (0, []))
        assert_matches(self, row["company_hit"], {"1": False, "3": False})
        assert_matches(self, row["company_chance"], {
            "1": (7 / 14) * (3 / 14), "3": (1 - (7 / 14) ** 3) * (1 - (11 / 14) ** 3),
        })

    def test_stop_words_are_not_searched_for(self):
        db = self.scorer_db()
        # Every word is a stop word, and two of them are in the store: "across" in A_Q1's
        # passage and "last" in CCC's. A search with the question as it stands finds both.
        question = dict(MAIN, id="Q010", companies=["AAA"], question="Across the last year?")
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        self.assertEqual((row["status"], row["words"], row["query"]), ("scored", [], ""))
        self.assertEqual((row["all_words_results"], row["unscoped"]), (0, []))
        self.assertEqual(row["companies"][0]["results"], [])
        assert_matches(self, row["company_hit"], {"1": False, "3": False})
        assert_matches(self, row["filing_hit"], {"1": False, "3": False})

    def test_aliases_left_out_means_no_aliases(self):
        # Ruling 2: only run reads the packaged file, which does map GOOG.
        db = self.scorer_db()
        score_question = use("score_question")
        assert_matches(self, score_question(db, MAIN, ks=(1, 3)), score_question(db, MAIN, ks=(1, 3), aliases={}))
        assert_matches(self, score_question(db, MAIN, (1, 3), None), score_question(db, MAIN, ks=(1, 3), aliases={}))
        goog = {"id": "Q016", "category": "risk", "period": "latest", "companies": ["GOOG"],
                "question": "Which risks does GOOG flag?"}
        self.assertEqual(score_question(db, goog, ks=(1, 3)), {
            "id": "Q016", "category": "risk", "period": "latest",
            "status": "skipped", "skip_reason": "company_not_in_store",
        })
        mixed = score_question(db, dict(goog, companies=["GOOG", "AAA"]), ks=(1, 3))
        self.assertEqual((mixed["status"], mixed["missing"]), ("scored", ["GOOG"]))

    def test_a_question_that_names_no_company_is_skipped_as_no_company(self):
        # Ruling 6.
        db = self.scorer_db()
        question = dict(MAIN, id="Q080", category="trend", companies=[])
        self.assertEqual(use("score_question")(db, question, ks=(1, 3), aliases=ALIASES), {
            "id": "Q080", "category": "trend", "period": "latest",
            "status": "skipped", "skip_reason": "no_company",
        })
        # A control that names no company is still skipped as a control.
        control = dict(question, id="Q090", category="control")
        self.assertEqual(use("score_question")(db, control, aliases={})["skip_reason"], "control")

    def test_keys_of_a_question_beyond_the_five_are_ignored(self):
        # The real questions also carry type, expected, why, needs, difficulty, paraphrase_of
        # and control_type (B3: "why" is not used).
        db = self.scorer_db()
        extra = dict(MAIN, type="Risk comparison", expected="answer", why="AAA 10-K filed 2025-02-10",
                     needs="Both companies' risks", difficulty="easy", paraphrase_of=None, control_type=None)
        assert_matches(self, use("score_question")(db, extra, ks=(1, 3), aliases={}),
                       use("score_question")(db, MAIN, ks=(1, 3), aliases={}))
        self.assertEqual(set(use("score_question")(db, extra, ks=(1, 3), aliases={})), ROW_KEYS)


class ScoreQuestionFilingTests(ScorerTestCase):
    """SC5."""

    def test_a_scored_row_has_exactly_the_keys_of_b5(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        self.assertEqual(set(row), ROW_KEYS)
        for company in row["companies"]:
            self.assertEqual(set(company), COMPANY_KEYS)
        for item in row["unscoped"]:
            self.assertEqual(set(item), {"rank", "ticker", "accession", "form", "filed", "passage_id"})
        for item in row["companies"][0]["results"]:
            self.assertEqual(set(item), {"rank", "accession", "form", "filed", "passage_id"})
        json.dumps(row)   # the row is plain JSON

    def test_one_scoped_any_word_search_per_company_in_the_questions_order(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        assert_matches(self, row["companies"], [
            {"ticker": "AAA", "store_ticker": "AAA", "expected_filings": [A_K2, A_Q1],
             "results": MAIN_AAA_RESULTS,
             # Rank 1 is the older 10-K; the newest 10-K is rank 2.
             "filing_hit": {"1": False, "3": True},
             # 3 of AAA's 7 passages are in the expected filings.
             "filing_chance": {"1": 3 / 7, "3": 1 - (4 / 7) ** 3}},
            {"ticker": "BBB", "store_ticker": "BBB", "expected_filings": [B_K1],
             "results": MAIN_BBB_RESULTS,
             "filing_hit": {"1": True, "3": True},
             # 2 of BBB's 3 passages.
             "filing_chance": {"1": 2 / 3, "3": 1 - (1 / 3) ** 3}},
        ])
        swapped = use("score_question")(db, dict(MAIN, companies=["BBB", "AAA"]), ks=(1, 3), aliases={})
        self.assertEqual([company["ticker"] for company in swapped["companies"]], ["BBB", "AAA"])
        self.assertEqual(swapped["companies"][1]["results"], MAIN_AAA_RESULTS)

    def test_every_company_counts_whichever_comes_first(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        swapped = use("score_question")(db, dict(MAIN, companies=["BBB", "AAA"]), ks=(1, 3), aliases={})
        # At 1 the unscoped list holds AAA only, so BBB is missing whichever is named last;
        # BBB's own filing hit at 1 is true and AAA's false, so the row's is false whichever
        # is named first.
        assert_matches(self, swapped["company_hit"], {"1": False, "3": True})
        assert_matches(self, swapped["companies"][0]["filing_hit"], {"1": True, "3": True})
        assert_matches(self, swapped["companies"][1]["filing_hit"], {"1": False, "3": True})
        assert_matches(self, swapped["filing_hit"], {"1": False, "3": True})
        assert_matches(self, swapped["company_chance"], row["company_chance"])
        assert_matches(self, swapped["filing_chance"], row["filing_chance"])
        self.assertEqual(swapped["unscoped"], row["unscoped"])

    def test_the_rows_filing_hit_needs_every_company_and_its_chance_is_the_product(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(1, 3), aliases={})
        assert_matches(self, row["filing_hit"], {"1": False, "3": True})
        assert_matches(self, row["filing_chance"], {
            "1": (3 / 7) * (2 / 3),                                   # 0.285714...
            "3": (1 - (4 / 7) ** 3) * (1 - (1 / 3) ** 3),             # 0.813411... * 0.962962...
        })
        self.assertAlmostEqual(row["filing_chance"]["1"], 0.2857142857142857, places=12)
        self.assertAlmostEqual(row["filing_chance"]["3"], 0.7832847424684159, places=12)

    def test_scoped_results_run_to_the_largest_k_and_first_k_is_a_prefix(self):
        db = self.scorer_db()
        row = use("score_question")(db, MAIN, ks=(2, 1), aliases={})
        self.assertEqual(row["companies"][0]["results"], MAIN_AAA_RESULTS[:2])
        assert_matches(self, row["companies"][0]["filing_hit"], {"2": True, "1": False})
        assert_matches(self, row["filing_hit"], {"2": True, "1": False})
        default = use("score_question")(db, MAIN, aliases={})
        self.assertEqual(default["companies"][0]["results"], MAIN_AAA_RESULTS)
        assert_matches(self, default["filing_hit"], {"5": True, "10": True})
        assert_matches(self, default["filing_chance"], {
            "5": chance(3 / 7, 5) * chance(2 / 3, 5), "10": chance(3 / 7, 10) * chance(2 / 3, 10),
        })

    def test_an_aliased_company_keeps_the_questions_ticker_and_the_stores(self):
        db = self.scorer_db()
        question = {"id": "Q003", "category": "risk", "period": "latest", "companies": ["ZZZ", "GOOG"],
                    "question": "Which risks does GOOG flag versus ZZZ?"}
        row = use("score_question")(db, question, ks=(1, 3), aliases=ALIASES)
        assert_matches(self, row["companies"], [
            {"ticker": "GOOG", "store_ticker": "GOOGL", "expected_filings": [G_K1],
             "results": [{"rank": 1, "accession": G_K1, "form": "10-K", "filed": "2026-02-01",
                          "passage_id": P_G_K1}],
             "filing_hit": {"1": True, "3": True},
             "filing_chance": {"1": 1.0, "3": 1.0}},     # all 3 of GOOGL's passages are expected
        ])
        assert_matches(self, row["filing_hit"], {"1": True, "3": True})
        assert_matches(self, row["filing_chance"], {"1": 1.0, "3": 1.0})

    def test_a_period_other_than_latest_gives_null_filing_measures(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q005", period="last two years")
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        self.assertEqual(row["status"], "scored")
        for company in row["companies"]:
            with self.subTest(ticker=company["ticker"]):
                self.assertIsNone(company["expected_filings"])
                self.assertIsNone(company["filing_hit"])
                self.assertIsNone(company["filing_chance"])
        self.assertEqual(row["companies"][0]["results"], MAIN_AAA_RESULTS)
        self.assertIsNone(row["filing_hit"])
        self.assertIsNone(row["filing_chance"])
        # The company measure does not depend on the period.
        assert_matches(self, row["company_hit"], {"1": False, "3": True})

    def test_one_company_without_expected_filings_makes_the_rows_measures_null(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q006", companies=["AAA", "CCC"])
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        by_ticker = {company["ticker"]: company for company in row["companies"]}
        assert_matches(self, by_ticker["AAA"]["filing_hit"], {"1": False, "3": True})
        assert_matches(self, by_ticker["AAA"]["filing_chance"], {"1": 3 / 7, "3": 1 - (4 / 7) ** 3})
        self.assertEqual(by_ticker["CCC"]["expected_filings"], None)
        self.assertEqual(by_ticker["CCC"]["results"], [])
        self.assertIsNone(by_ticker["CCC"]["filing_hit"])
        self.assertIsNone(by_ticker["CCC"]["filing_chance"])
        self.assertIsNone(row["filing_hit"])
        self.assertIsNone(row["filing_chance"])

    def test_no_result_from_an_expected_filing_is_a_miss_not_a_null(self):
        db = self.scorer_db()
        question = dict(MAIN, id="Q007", companies=["AAA"], question="Which cobalt sourcing?")
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        # "cobalt" and "sourcing" are in AAA's older 10-K only.
        self.assertEqual([item["accession"] for item in row["companies"][0]["results"]], [A_K1])
        assert_matches(self, row["companies"][0]["filing_hit"], {"1": False, "3": False})
        assert_matches(self, row["filing_hit"], {"1": False, "3": False})
        assert_matches(self, row["filing_chance"], {"1": 3 / 7, "3": 1 - (4 / 7) ** 3})


CASE_QUESTION = "What tariff and lithium risks does the company flag?"   # tariff, lithium, risks


class ScoreCaseTests(ScorerTestCase):
    """SC6."""

    def test_signature(self):
        parameters = inspect.signature(use("score_case")).parameters
        self.assertEqual(list(parameters), ["db", "case", "ks", "aliases"])
        self.assertEqual(tuple(parameters["ks"].default), (5, 10))
        self.assertIsNone(parameters["aliases"].default)

    def test_pairs_hits_chances_and_first_ranks(self):
        db = self.scorer_db()
        case = {"question": CASE_QUESTION, "expect": {
            "AAA": ["no such phrase", "Schedules Shifted"],   # in A_Q1's passage: rank 3 for AAA
            "BBB": ["COBALT sourcing"],                       # "Cobalt Sourcing" in B_K1: rank 1
            "GOOG": ["cloud capacity"],                       # in a GOOGL passage the query misses
            "ZZZ": ["tariff"],                                # not in the store
        }}
        result = use("score_case")(db, case, ks=(1, 3), aliases=ALIASES)
        self.assertEqual(set(result), {"question", "pairs", "hit"})
        self.assertEqual(result["question"], CASE_QUESTION)
        self.assertEqual([pair["ticker"] for pair in result["pairs"]], ["AAA", "BBB", "GOOG", "ZZZ"])
        for pair in result["pairs"]:
            self.assertEqual(set(pair), {"ticker", "store_ticker", "hit", "chance", "first_rank"})
        aaa, bbb, goog, zzz = result["pairs"]
        assert_matches(self, aaa, {"ticker": "AAA", "store_ticker": "AAA", "first_rank": 3,
                                   "hit": {"1": False, "3": True},
                                   "chance": {"1": 1 / 7, "3": 1 - (6 / 7) ** 3}})    # 1 of 7 passages
        assert_matches(self, bbb, {"ticker": "BBB", "store_ticker": "BBB", "first_rank": 1,
                                   "hit": {"1": True, "3": True},
                                   "chance": {"1": 1 / 3, "3": 1 - (2 / 3) ** 3}})    # 1 of 3
        assert_matches(self, goog, {"ticker": "GOOG", "store_ticker": "GOOGL", "first_rank": None,
                                    "hit": {"1": False, "3": False},
                                    "chance": {"1": 1 / 3, "3": 1 - (2 / 3) ** 3}})   # 1 of 3
        self.assertEqual(zzz["ticker"], "ZZZ")
        assert_matches(self, zzz["hit"], {"1": False, "3": False})
        self.assertIsNone(zzz["chance"])
        self.assertIsNone(zzz["first_rank"])
        self.assertIsNone(zzz["store_ticker"])      # ruling 5
        assert_matches(self, result["hit"], {"1": False, "3": False})

    def test_the_case_hits_at_k_when_every_pair_hits_at_k(self):
        db = self.scorer_db()
        case = {"question": CASE_QUESTION,
                "expect": {"AAA": ["schedules shifted"], "BBB": ["cobalt sourcing"]}}
        result = use("score_case")(db, case, ks=(1, 3), aliases={})
        assert_matches(self, result["hit"], {"1": False, "3": True})
        default = use("score_case")(db, case, aliases={})
        assert_matches(self, default["hit"], {"5": True, "10": True})
        assert_matches(self, default["pairs"][0]["chance"], {"5": chance(1 / 7, 5), "10": chance(1 / 7, 10)})

    def test_the_whole_passage_is_searched_for_the_phrase_not_the_snippet(self):
        db = self.scorer_db()
        # In A_K1's passage "Cobalt sourcing" stands before the first query word, so a search
        # item's snippet text (which starts at "tariff") does not hold it.
        case = {"question": CASE_QUESTION, "expect": {"AAA": ["cobalt SOURCING"]}}
        result = use("score_case")(db, case, ks=(1, 3), aliases={})
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": 1, "hit": {"1": True, "3": True},
            "chance": {"1": 1 / 7, "3": 1 - (6 / 7) ** 3},
        })

    def test_the_text_is_the_passages_slice_of_its_block_not_the_whole_block(self):
        db = self.scorer_db()
        self.assertEqual(NICKEL_CUT, 44)
        self.assertEqual(NICKEL_BLOCK[NICKEL_CUT:], " Smelter outages delayed nickel shipments twice.")
        question = "Where is nickel hedges?"     # nickel, hedges: the first passage has both
        second = {"question": question, "expect": {"AAA": ["smelter outages"]}}
        result = use("score_case")(db, second, ks=(1, 2), aliases={})
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": 2, "hit": {"1": False, "2": True},
            "chance": {"1": 1 / 7, "2": 1 - (6 / 7) ** 2},
        })
        # A phrase that runs across the cut is in the block and in neither passage.
        across = {"question": question, "expect": {"AAA": ["partly. Smelter"]}}
        result = use("score_case")(db, across, ks=(1, 2), aliases={})
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": None, "hit": {"1": False, "2": False},
            "chance": {"1": 0.0, "2": 0.0},
        })

    def test_a_passage_with_several_of_the_phrases_counts_once_towards_chance(self):
        db = self.scorer_db()
        case = {"question": CASE_QUESTION,
                "expect": {"AAA": ["cobalt", "sourcing", "persist", "headcount"]}}
        result = use("score_case")(db, case, ks=(1, 3), aliases={})
        # Two of AAA's seven passages hold a phrase: A_K1's (three of them) and "Headcount ...".
        assert_matches(self, result["pairs"][0]["chance"], {"1": 2 / 7, "3": 1 - (5 / 7) ** 3})
        self.assertEqual(result["pairs"][0]["first_rank"], 1)

    def test_first_rank_is_looked_for_in_the_first_largest_k_results_only(self):
        db = self.scorer_db()
        # The query matches A_Q1's passage, at rank 3 for AAA: beyond the largest k of (1, 2).
        case = {"question": CASE_QUESTION, "expect": {"AAA": ["schedules shifted"]}}
        result = use("score_case")(db, case, ks=(1, 2), aliases={})
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": None, "hit": {"1": False, "2": False},
            "chance": {"1": 1 / 7, "2": 1 - (6 / 7) ** 2},
        })
        assert_matches(self, result["hit"], {"1": False, "2": False})

    def test_the_search_is_for_the_keywords_not_the_question_as_it_stands(self):
        db = self.scorer_db()
        # "across" is a stop word and stands in A_Q1's passage, which holds the phrase.
        case = {"question": "Across?", "expect": {"AAA": ["schedules shifted"]}}
        result = use("score_case")(db, case, ks=(1, 3), aliases={})
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": None, "hit": {"1": False, "3": False},
            "chance": {"1": 1 / 7, "3": 1 - (6 / 7) ** 3},
        })
        # With a word that is kept, the same passage is found first.
        found = use("score_case")(db, dict(case, question="Across border lanes?"), ks=(1, 3), aliases={})
        self.assertEqual(found["pairs"][0]["first_rank"], 1)

    def test_aliases_left_out_means_no_aliases(self):
        # Ruling 2, and ruling 5 for the pair that then does not resolve.
        db = self.scorer_db()
        case = {"question": CASE_QUESTION, "expect": {"GOOG": ["advertising risks"], "BBB": ["cobalt sourcing"]}}
        for call in (lambda: use("score_case")(db, case, ks=(1, 3)),
                     lambda: use("score_case")(db, case, (1, 3), None)):
            result = call()
            assert_matches(self, result["pairs"], [
                {"ticker": "GOOG", "store_ticker": None, "first_rank": None,
                 "hit": {"1": False, "3": False}, "chance": None},
                {"ticker": "BBB", "store_ticker": "BBB", "first_rank": 1,
                 "hit": {"1": True, "3": True}, "chance": {"1": 1 / 3, "3": 1 - (2 / 3) ** 3}},
            ])
            assert_matches(self, result["hit"], {"1": False, "3": False})
        # With the alias the same pair resolves and hits: "risks" puts G_K1's first passage first.
        resolved = use("score_case")(db, case, ks=(1, 3), aliases=ALIASES)
        assert_matches(self, resolved["pairs"][0], {
            "ticker": "GOOG", "store_ticker": "GOOGL", "first_rank": 1,
            "hit": {"1": True, "3": True}, "chance": {"1": 1 / 3, "3": 1 - (2 / 3) ** 3},
        })


NICKEL_QUESTION = "Where is nickel hedges discussed?"    # nickel, hedges, discussed
BLOCK_END = len(NICKEL_BLOCK)


def gold_entry(*intervals, tickers=("AAA",), question=NICKEL_QUESTION, entry_id="G1"):
    """An entry with the four fields of SC7 and no other."""
    return {"id": entry_id, "question": question, "tickers": list(tickers),
            "gold": [{"accession": accession, "block": block, "start": start, "end": end}
                     for accession, block, start, end in intervals]}


def file_entry(entry_id, style, topic, passage, ticker, question, *intervals):
    """An entry with the fields of retrieval-gold.json (ruling 14): the four of SC7, then
    style, topic, passage_id and expected, and the fields the scorer has no use for. With no
    interval it is a no-answer entry, as the last six of that file are."""
    entry = {"id": entry_id, "question": question, "tickers": [ticker],
             "gold": [{"accession": accession, "block": block, "start": start, "end": end,
                       "quote": "(the text of the interval)", "match": "same_fact" if index else "primary",
                       "form": "10-K", "filed": "2026-01-15"}
                      for index, (accession, block, start, end) in enumerate(intervals)],
             "topic": topic, "passage_id": passage, "company": ticker + " CORP", "sector": "Materials",
             "form": "10-K" if intervals else None, "filed": "2026-01-15" if intervals else None,
             "expected": "answer" if intervals else "no_answer", "style": style}
    if not intervals:
        entry.update(absent_patterns=["cadmium"], filings_searched=4, why="The filings never mention it.")
    return entry


class ScoreGoldTests(ScorerTestCase):
    """SC7. For the nickel question AAA's results are the two passages of A_Q0's block 1:
    [0, 44) at rank 1 (two query words) and [44, 92) at rank 2 (one)."""

    def test_signature(self):
        parameters = inspect.signature(use("score_gold")).parameters
        self.assertEqual(list(parameters)[:4], ["db", "entry", "ks", "aliases"])
        self.assertEqual(tuple(parameters["ks"].default), (5, 10))
        self.assertIsNone(parameters["aliases"].default)

    def test_exact_result_for_an_interval_inside_the_second_passage(self):
        db = self.scorer_db()
        self.assertEqual(BLOCK_END, 92)
        result = use("score_gold")(db, gold_entry((A_Q0, 1, 50, 60)), ks=(1, 2), aliases={})
        assert_matches(self, result, {"id": "G1", "gold": 1, "found": {"1": 0, "2": 1},
                                      "hit": {"1": False, "2": True}})

    def test_overlap_is_of_half_open_intervals(self):
        db = self.scorer_db()
        cases = {
            (30, 44): 1,              # ends where the first passage ends: overlaps it
            (43, 44): 1,              # its last code point
            (44, 50): 0,              # starts where the first passage ends: only the second
            (44, 45): 0,
            (0, 1): 1,
            (40, 60): 1,              # across the cut
        }
        for (start, end), found_at_one in cases.items():
            with self.subTest(interval=(start, end)):
                result = use("score_gold")(db, gold_entry((A_Q0, 1, start, end)), ks=(1, 2), aliases={})
                assert_matches(self, result["found"], {"1": found_at_one, "2": 1})
                assert_matches(self, result["hit"], {"1": bool(found_at_one), "2": True})
        for (start, end), found in {(BLOCK_END, BLOCK_END + 10): 0, (BLOCK_END - 1, BLOCK_END + 10): 1}.items():
            with self.subTest(interval=(start, end)):
                result = use("score_gold")(db, gold_entry((A_Q0, 1, start, end)), ks=(1, 2), aliases={})
                assert_matches(self, result["found"], {"1": 0, "2": found})

    def test_accession_and_block_must_both_be_the_passages(self):
        db = self.scorer_db()
        for interval in ((A_Q0, 0, 0, 44), (A_K2, 1, 0, 44), (A_Q0, 2, 0, 44)):
            with self.subTest(interval=interval):
                result = use("score_gold")(db, gold_entry(interval), ks=(1, 2), aliases={})
                assert_matches(self, result, {"id": "G1", "gold": 1, "found": {"1": 0, "2": 0},
                                              "hit": {"1": False, "2": False}})

    def test_found_counts_gold_intervals_not_passages(self):
        db = self.scorer_db()
        entry = gold_entry((A_Q0, 1, 0, 5), (A_Q0, 1, 60, 70), (A_Q0, 0, 0, 5), (A_Q0, 1, 10, 20),
                           entry_id="G7")
        result = use("score_gold")(db, entry, ks=(1, 2), aliases={})
        # At 1: the two intervals in [0, 44). At 2: also the one in [44, 92). Block 0: never.
        assert_matches(self, result, {"id": "G7", "gold": 4, "found": {"1": 2, "2": 3},
                                      "hit": {"1": True, "2": True}})
        default = use("score_gold")(db, entry, aliases={})
        assert_matches(self, default, {"id": "G7", "gold": 4, "found": {"5": 3, "10": 3},
                                       "hit": {"5": True, "10": True}})

    def test_one_search_scoped_to_all_the_resolved_tickers(self):
        db = self.scorer_db()
        # "lithium risks": A_K1 and B_K1 hold both words and tie; A_K1 has the lower accession.
        # With one search over both companies B_K1's passage is rank 2, not rank 1.
        entry = gold_entry((B_K1, 0, 0, 10), tickers=("BBB", "AAA"), question="Lithium risks?")
        result = use("score_gold")(db, entry, ks=(1, 2), aliases={})
        assert_matches(self, result["found"], {"1": 0, "2": 1})
        # Scoped to BBB alone it is rank 1; a passage of a company outside the scope is never found.
        alone = use("score_gold")(db, dict(entry, tickers=["BBB"]), ks=(1, 2), aliases={})
        assert_matches(self, alone["found"], {"1": 1, "2": 1})
        outside = gold_entry((A_K1, 0, 0, 10), tickers=("BBB",), question="Lithium risks?")
        assert_matches(self, use("score_gold")(db, outside, ks=(1, 2), aliases={})["found"], {"1": 0, "2": 0})

    def test_tickers_are_resolved_through_the_aliases(self):
        db = self.scorer_db()
        entry = gold_entry((G_K1, 0, 0, 11), tickers=("GOOG",), question="Advertising risks?")
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases=ALIASES),
                       {"id": "G1", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "G1", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}})

    def test_an_entry_with_no_gold_interval_raises_value_error_naming_its_id(self):
        db = self.scorer_db()
        entry = {"id": "G9", "question": NICKEL_QUESTION, "tickers": ["AAA"], "gold": []}
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(db, entry, ks=(1, 2), aliases={})
        self.assertEqual(str(caught.exception), "no gold interval: G9")
        # Ruling 14: so it does for a no-answer entry of the gold file; run is what leaves it out.
        no_answer = file_entry("N01", "no_answer", "risk", None, "AAA", "What does AAA say about cadmium?")
        self.assertEqual(no_answer["gold"], [])
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(db, no_answer, aliases={})
        self.assertEqual(str(caught.exception), "no gold interval: N01")

    def test_only_a_passage_that_is_among_the_results_can_find_an_interval(self):
        db = self.scorer_db()
        # "smelter" is in the second passage only, which starts at 44. An interval that ends
        # at 44 touches it and does not overlap it.
        for (start, end), found in {(30, 44): 0, (43, 44): 0, (0, 44): 0, (44, 50): 1, (43, 45): 1,
                                    (91, 92): 1, (92, 99): 0}.items():
            with self.subTest(interval=(start, end)):
                entry = gold_entry((A_Q0, 1, start, end), question="Smelter?")
                result = use("score_gold")(db, entry, ks=(1, 2), aliases={})
                assert_matches(self, result, {"id": "G1", "gold": 1, "found": {"1": found, "2": found},
                                              "hit": {"1": bool(found), "2": bool(found)}})
        # "hedges" is in the first passage only, which ends at 44.
        for (start, end), found in {(44, 50): 0, (43, 50): 1, (0, 1): 1}.items():
            with self.subTest(interval=(start, end), word="hedges"):
                entry = gold_entry((A_Q0, 1, start, end), question="Hedges?")
                result = use("score_gold")(db, entry, ks=(1, 2), aliases={})
                assert_matches(self, result["found"], {"1": found, "2": found})

    def test_the_search_is_for_the_keywords_not_the_question_as_it_stands(self):
        db = self.scorer_db()
        # "across" is a stop word and stands in A_Q1's passage.
        entry = gold_entry((A_Q1, 0, 0, 10), question="Across?")
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "G1", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}})
        kept = dict(entry, question="Across border lanes?")
        assert_matches(self, use("score_gold")(db, kept, ks=(1, 2), aliases={})["found"], {"1": 1, "2": 1})

    def test_aliases_left_out_means_no_aliases(self):
        # Ruling 2.
        db = self.scorer_db()
        entry = gold_entry((G_K1, 0, 0, 11), tickers=("GOOG",), question="Advertising risks?")
        missed = {"id": "G1", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}}
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2)), missed)
        assert_matches(self, use("score_gold")(db, entry, (1, 2), None), missed)
        direct = dict(entry, tickers=["GOOGL"])
        assert_matches(self, use("score_gold")(db, direct, ks=(1, 2)),
                       {"id": "G1", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})

    def test_an_entry_of_the_gold_file_gives_the_same_four_keys(self):
        # Ruling 14: the file's entries carry more fields than SC7 names; the result does not.
        db = self.scorer_db()
        entry = file_entry("PB1-L", "lexical", "customers_suppliers", "PB1", "BBB",
                           "What lithium risks intensified at BBB?", (B_K1, 0, 0, 47), (B_K0, 0, 0, 10))
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "PB1-L", "gold": 2, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})

    def test_a_no_company_entry_is_searched_within_its_ticker_like_any_other(self):
        # Ruling 15. The question does not name BBB. Over all companies A_K1's passage ties
        # with B_K1's and comes first, so the interval would be found at 2 and not at 1.
        db = self.scorer_db()
        entry = file_entry("PB1-N", "no_company", "customers_suppliers", "PB1", "BBB",
                           "Lithium risks?", (B_K1, 0, 0, 47))
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "PB1-N", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})


D_8K = "0000000005-26-000001"   # DDD 8-K, filed 2026-03-01
D_K = "0000000005-26-000002"    # DDD 10-K, filed 2026-02-01
E_K = "0000000006-26-000001"    # EEE 10-K, filed 2026-02-01
# Six words in every passage again. "copper" is once in both of DDD's, which therefore tie
# and stand in accession order: the 8-K first.
FORM_FILINGS = (
    filing(D_8K, "DDD", "8-K", "2026-03-01", ["Copper smelter restarted after long repairs."]),
    filing(D_K, "DDD", "10-K", "2026-02-01", ["Copper output fell during spring floods."]),
    filing(E_K, "EEE", "10-K", "2026-02-01", ["Retail stores opened across northern towns."]),
)
P_D_8K = passage_id(D_8K, 0, 0, 44)
P_D_K = passage_id(D_K, 0, 0, 40)
COPPER = {"id": "Q060", "category": "risk", "period": "latest", "companies": ["DDD"], "question": "Copper?"}


class EveryFormTests(ScorerTestCase):
    """The rule above SC1: every search of the scorer is made with forms=None. Here the
    first result is a passage of an 8-K, which a search of 10-K and 10-Q filings leaves out."""

    def form_db(self):
        self.assertEqual((len(FORM_FILINGS[0]["blocks"][0]), len(FORM_FILINGS[1]["blocks"][0])), (44, 40))
        return self.built(FORM_FILINGS, "forms.sqlite")

    def test_score_question_counts_and_lists_a_passage_of_another_form(self):
        db = self.form_db()
        row = use("score_question")(db, COPPER, ks=(1, 2), aliases={})
        self.assertEqual(row["all_words_results"], 2)
        self.assertEqual(row["unscoped"], [
            {"rank": 1, "ticker": "DDD", "accession": D_8K, "form": "8-K", "filed": "2026-03-01", "passage_id": P_D_8K},
            {"rank": 2, "ticker": "DDD", "accession": D_K, "form": "10-K", "filed": "2026-02-01", "passage_id": P_D_K},
        ])
        assert_matches(self, row["company_hit"], {"1": True, "2": True})
        assert_matches(self, row["company_chance"], {"1": 2 / 3, "2": 1 - (1 / 3) ** 2})   # 2 of 3 passages
        assert_matches(self, row["companies"], [
            {"ticker": "DDD", "store_ticker": "DDD", "expected_filings": [D_K],
             "results": [
                 {"rank": 1, "accession": D_8K, "form": "8-K", "filed": "2026-03-01", "passage_id": P_D_8K},
                 {"rank": 2, "accession": D_K, "form": "10-K", "filed": "2026-02-01", "passage_id": P_D_K},
             ],
             # The 8-K's passage is first, so the 10-K is hit at 2 and not at 1.
             "filing_hit": {"1": False, "2": True},
             # 1 of DDD's 2 passages is in the expected filing: the 8-K's passage counts below the line.
             "filing_chance": {"1": 1 / 2, "2": 1 - (1 / 2) ** 2}},
        ])

    def test_score_case_finds_a_phrase_in_a_passage_of_another_form(self):
        db = self.form_db()
        case = {"question": "Copper?", "expect": {"DDD": ["restarted after"]}}
        assert_matches(self, use("score_case")(db, case, ks=(1, 2), aliases={})["pairs"], [
            {"ticker": "DDD", "store_ticker": "DDD", "first_rank": 1, "hit": {"1": True, "2": True},
             "chance": {"1": 1 / 2, "2": 1 - (1 / 2) ** 2}},
        ])

    def test_score_gold_finds_an_interval_in_a_passage_of_another_form(self):
        db = self.form_db()
        entry = gold_entry((D_8K, 0, 0, 10), tickers=("DDD",), question="Copper?")
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "G1", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})
        other = gold_entry((D_K, 0, 0, 10), tickers=("DDD",), question="Copper?")
        assert_matches(self, use("score_gold")(db, other, ks=(1, 2), aliases={})["found"], {"1": 0, "2": 1})


def measure(hits, of, rate, chance_value):
    return {"hits": hits, "of": of, "rate": rate, "chance": chance_value}


def summary_row(row_id, category, *, all_words=0, unscoped=1, company=None, company_chance=None,
                filing=None, filing_chance=None):
    return {"id": row_id, "category": category, "period": "latest", "status": "scored",
            "skip_reason": None, "query": "q", "words": ["q"], "all_words_results": all_words,
            "missing": [],
            "unscoped": [{"rank": rank, "ticker": "AAA", "accession": A_K1, "form": "10-K",
                          "filed": "2025-02-10", "passage_id": P_A_K1} for rank in range(1, unscoped + 1)],
            "company_hit": company, "company_chance": company_chance, "companies": [],
            "filing_hit": filing, "filing_chance": filing_chance}


def skipped_row(row_id, category, reason):
    return {"id": row_id, "category": category, "period": "latest", "status": "skipped",
            "skip_reason": reason}


SUMMARY_ROWS = [
    summary_row("Q1", "risk", all_words=2, company={"5": True, "10": True},
                company_chance={"5": 0.2, "10": 0.4}, filing={"5": False, "10": True},
                filing_chance={"5": 0.5, "10": 0.75}),
    summary_row("Q2", "risk", company={"5": False, "10": True}, company_chance={"5": 0.4, "10": 0.6}),
    summary_row("Q3", "trend", unscoped=0, company={"5": False, "10": False},
                company_chance={"5": 0.0, "10": 0.125}, filing={"5": True, "10": True},
                filing_chance={"5": 0.25, "10": 0.5}),
    skipped_row("Q4", "control", "control"),
    skipped_row("Q5", "risk", "company_not_in_store"),
    skipped_row("Q6", "control", "control"),
]
EMPTY_MEASURE = measure(0, 0, None, None)


class SummariseTests(unittest.TestCase):
    """SC8."""

    def test_signature(self):
        parameters = inspect.signature(use("summarise")).parameters
        self.assertEqual(list(parameters), ["rows", "ks"])
        self.assertEqual(tuple(parameters["ks"].default), (5, 10))

    def test_total(self):
        result = use("summarise")(SUMMARY_ROWS)
        self.assertEqual(set(result), {"total", "by_category"})
        assert_matches(self, result["total"], {
            "questions": 6,
            "skipped": {"control": 2, "company_not_in_store": 1},
            "scored": 3,
            "nonempty_all": {"hits": 1, "of": 3},
            "nonempty_any": {"hits": 2, "of": 3},
            "company": {
                "5": measure(1, 3, 1 / 3, (0.2 + 0.4 + 0.0) / 3),         # chance 0.2
                "10": measure(2, 3, 2 / 3, (0.4 + 0.6 + 0.125) / 3),      # chance 0.375
            },
            # Only the two rows whose filing_hit is not null count.
            "filing": {
                "5": measure(1, 2, 0.5, (0.5 + 0.25) / 2),                # chance 0.375
                "10": measure(2, 2, 1.0, (0.75 + 0.5) / 2),               # chance 0.625
            },
        })

    def test_by_category(self):
        result = use("summarise")(SUMMARY_ROWS)
        self.assertEqual(set(result["by_category"]), {"risk", "trend", "control"})
        assert_matches(self, result["by_category"]["risk"], {
            "questions": 3, "skipped": {"company_not_in_store": 1}, "scored": 2,
            "nonempty_all": {"hits": 1, "of": 2}, "nonempty_any": {"hits": 2, "of": 2},
            "company": {"5": measure(1, 2, 0.5, (0.2 + 0.4) / 2), "10": measure(2, 2, 1.0, (0.4 + 0.6) / 2)},
            "filing": {"5": measure(0, 1, 0.0, 0.5), "10": measure(1, 1, 1.0, 0.75)},
        })
        assert_matches(self, result["by_category"]["trend"], {
            "questions": 1, "skipped": {}, "scored": 1,
            "nonempty_all": {"hits": 0, "of": 1}, "nonempty_any": {"hits": 0, "of": 1},
            "company": {"5": measure(0, 1, 0.0, 0.0), "10": measure(0, 1, 0.0, 0.125)},
            "filing": {"5": measure(1, 1, 1.0, 0.25), "10": measure(1, 1, 1.0, 0.5)},
        })
        # A category with nothing scored: rate and chance are null, not zero.
        assert_matches(self, result["by_category"]["control"], {
            "questions": 2, "skipped": {"control": 2}, "scored": 0,
            "nonempty_all": {"hits": 0, "of": 0}, "nonempty_any": {"hits": 0, "of": 0},
            "company": {"5": EMPTY_MEASURE, "10": EMPTY_MEASURE},
            "filing": {"5": EMPTY_MEASURE, "10": EMPTY_MEASURE},
        })

    def test_filing_of_zero_gives_null_rate_and_chance_while_company_is_counted(self):
        rows = [SUMMARY_ROWS[1], SUMMARY_ROWS[3]]
        result = use("summarise")(rows)
        assert_matches(self, result["total"]["filing"], {"5": EMPTY_MEASURE, "10": EMPTY_MEASURE})
        assert_matches(self, result["total"]["company"],
                       {"5": measure(0, 1, 0.0, 0.4), "10": measure(1, 1, 1.0, 0.6)})

    def test_every_skip_reason_is_counted_under_its_own_name(self):
        # Ruling 6 adds the reason "no_company".
        rows = SUMMARY_ROWS + [skipped_row("Q7", "risk", "no_company"), skipped_row("Q8", "trend", "no_company")]
        result = use("summarise")(rows)
        total = result["total"]
        self.assertEqual((total["questions"], total["scored"]), (8, 3))
        assert_matches(self, total["skipped"], {"control": 2, "company_not_in_store": 1, "no_company": 2})
        assert_matches(self, result["by_category"]["risk"]["skipped"], {"company_not_in_store": 1, "no_company": 1})
        assert_matches(self, result["by_category"]["trend"]["skipped"], {"no_company": 1})
        self.assertEqual((result["by_category"]["trend"]["questions"], result["by_category"]["trend"]["scored"]),
                         (2, 1))
        # The measures are those of the scored rows, as before.
        assert_matches(self, total["company"], use("summarise")(SUMMARY_ROWS)["total"]["company"])
        assert_matches(self, total["filing"], use("summarise")(SUMMARY_ROWS)["total"]["filing"])

    def test_the_ks_argument_names_the_keys(self):
        rows = [
            summary_row("Q1", "risk", company={"1": True, "3": True}, company_chance={"1": 0.5, "3": 0.75},
                        filing={"1": False, "3": True}, filing_chance={"1": 0.25, "3": 0.5}),
            skipped_row("Q2", "control", "control"),
        ]
        result = use("summarise")(rows, ks=(1, 3))
        assert_matches(self, result["total"], {
            "questions": 2, "skipped": {"control": 1}, "scored": 1,
            "nonempty_all": {"hits": 0, "of": 1}, "nonempty_any": {"hits": 1, "of": 1},
            "company": {"1": measure(1, 1, 1.0, 0.5), "3": measure(1, 1, 1.0, 0.75)},
            "filing": {"1": measure(0, 1, 0.0, 0.25), "3": measure(1, 1, 1.0, 0.5)},
        })

    def test_no_rows(self):
        result = use("summarise")([])
        assert_matches(self, result, {
            "total": {
                "questions": 0, "skipped": {}, "scored": 0,
                "nonempty_all": {"hits": 0, "of": 0}, "nonempty_any": {"hits": 0, "of": 0},
                "company": {"5": EMPTY_MEASURE, "10": EMPTY_MEASURE},
                "filing": {"5": EMPTY_MEASURE, "10": EMPTY_MEASURE},
            },
            "by_category": {},
        })


RUN_QUESTIONS = [
    MAIN,
    {"id": "Q090", "category": "control", "period": "latest", "companies": [],
     "question": "Which company will have the best stock next year?"},
    {"id": "Q050", "category": "risk", "period": "latest", "companies": ["ZZZ"],
     "question": "Which risks does ZZZ flag?"},
    {"id": "Q016", "category": "risk", "period": "latest", "companies": ["GOOG"],
     "question": "Which risks does GOOG flag?"},
    {"id": "Q070", "category": "trend", "period": "last two years", "companies": ["AAA"],
     "question": "Tariff lithium?"},
]
RUN_CASES = {"about": "phrase cases", "cases": [
    {"question": CASE_QUESTION, "expect": {"AAA": ["cobalt sourcing"], "BBB": ["COBALT sourcing"]}},
    {"question": CASE_QUESTION, "expect": {"AAA": ["schedules shifted"], "GOOG": ["cloud capacity"]}},
]}
RUN_GOLD = [
    file_entry("G1", "lexical", "risk", "P01", "AAA", NICKEL_QUESTION, (A_Q0, 1, 50, 60)),
    file_entry("G2", "paraphrase", "results", "P02", "BBB", "Lithium risks?", (A_K1, 0, 0, 10)),
]
RESULT_KEYS = {"scorer_version", "mode", "ks", "store_sha256", "questions_sha256", "cases_sha256",
               "gold_sha256", "questions", "summary", "cases", "gold"}
# Ruling 19: what rulings 14 and 15 add to part C's {"rows", "entries"}.
GOLD_KEYS = {"rows", "entries", "by_style", "by_topic", "gold_no_answer"}


def gold_measure(hits, of, rate, passages):
    """Ruling 19's measure: beside each rate, the number of distinct passage_ids among its
    entries (an entry with no passage_id counts under its own id)."""
    return {"hits": hits, "of": of, "rate": rate, "passages": passages}


# A gold set in the shape of retrieval-gold.json: three passages, each asked for in several
# styles, and one no-answer entry. Worked for ks=(1, 2); every search is scoped to the
# entry's one ticker.
PA1 = (A_Q0, 1, 50, 60)       # in AAA's passage [44, 92), " Smelter outages delayed nickel shipments twice."
PB1 = (B_K1, 0, 0, 47)        # BBB's "Lithium risks intensified amid Cobalt Sourcing."
PB1_ALSO = (B_K0, 0, 0, 10)   # a second acceptable interval, in a passage no query below matches
PG1 = (G_K1, 0, 0, 51)        # GOOGL's "Advertising risks rose throughout European markets."
STYLE_GOLD = [
    # aaa, smelter, outages: the passage [44, 92) alone. Found at 1.
    file_entry("PA1-L", "lexical", "risk", "PA1", "AAA", "What does AAA say about smelter outages?", PA1),
    # aaa, discuss, nickel, hedges: [0, 44) has two of the words, [44, 92) one. Found at 2.
    file_entry("PA1-P", "paraphrase", "risk", "PA1", "AAA", "Where does AAA discuss nickel hedges?", PA1),
    # currency, swings, offset: [0, 44) alone. Never found.
    file_entry("PA1-N", "no_company", "risk", "PA1", "AAA", "Which currency swings were offset?", PA1),
    # lithium, risks, intensified, bbb: B_K1's first passage alone. One of two intervals, at 1.
    file_entry("PB1-L", "lexical", "customers_suppliers", "PB1", "BBB",
               "What lithium risks intensified at BBB?", PB1, PB1_ALSO),
    # bbb, warehouse, leases, renewed: B_K1's second passage alone. Never found.
    file_entry("PB1-P", "paraphrase", "customers_suppliers", "PB1", "BBB",
               "Which BBB warehouse leases were renewed?", PB1, PB1_ALSO),
    # lithium, risks: within BBB, B_K1's first passage alone, at 1. Over all companies
    # A_K1's passage would come first and this would be found at 2 only.
    file_entry("PB1-N", "no_company", "customers_suppliers", "PB1", "BBB", "Lithium risks?", PB1, PB1_ALSO),
    # advertising, risks, googl: G_K1's first passage alone. Found at 1.
    file_entry("PG1-L", "lexical", "risk", "PG1", "GOOGL", "Advertising risks at GOOGL?", PG1),
    # cloud, capacity, advertising: the second passage has two of the words, the first one. At 2.
    file_entry("PG1-P", "paraphrase", "risk", "PG1", "GOOGL", "Cloud capacity or advertising?", PG1),
    file_entry("N01", "no_answer", "risk", None, "AAA", "What does AAA say about its cadmium plants?"),
]
STYLE_GOLD_ROWS = [
    {"id": "PA1-L", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
    {"id": "PA1-P", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}},
    {"id": "PA1-N", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}},
    {"id": "PB1-L", "gold": 2, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
    {"id": "PB1-P", "gold": 2, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}},
    {"id": "PB1-N", "gold": 2, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
    {"id": "PG1-L", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
    {"id": "PG1-P", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}},
]


class RunTests(ScorerTestCase):
    """SC9."""

    def setUp(self):
        super().setUp()
        self.store_path = scorer_store(self.folder)
        self.questions = write_json(self.folder / "questions.json", RUN_QUESTIONS)
        self.cases = write_json(self.folder / "cases.json", RUN_CASES)
        self.gold = write_json(self.folder / "gold.json", RUN_GOLD)
        self.no_aliases = write_json(self.folder / "aliases.json", {})

    def test_signature(self):
        parameters = inspect.signature(use("run")).parameters
        self.assertEqual(list(parameters)[:6], ["store_path", "questions_path", "cases_path", "gold_path",
                                            "aliases_path", "ks"])
        for name in ("cases_path", "gold_path", "aliases_path"):
            self.assertIsNone(parameters[name].default)
        self.assertEqual(tuple(parameters["ks"].default), (5, 10))

    def test_questions_only_gives_the_stated_keys_digests_and_nulls(self):
        result = use("run")(self.store_path, self.questions)
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertIs(type(result["scorer_version"]), int)
        self.assertEqual((result["scorer_version"], result["mode"], result["ks"]), (1, "any", [5, 10]))
        self.assertEqual(result["store_sha256"], sha256_file(self.store_path))
        self.assertEqual(result["questions_sha256"],
                         hashlib.sha256(self.questions.read_bytes()).hexdigest())
        self.assertIsNone(result["cases_sha256"])
        self.assertIsNone(result["gold_sha256"])
        self.assertIsNone(result["cases"])
        self.assertIsNone(result["gold"])
        self.assertEqual([row["id"] for row in result["questions"]], ["Q001", "Q090", "Q050", "Q016", "Q070"])
        json.dumps(result)

    def test_rows_are_score_questions_rows_in_file_order(self):
        result = use("run")(self.store_path, self.questions, ks=(1, 3))
        self.assertEqual(result["ks"], [1, 3])
        main, control, unknown, aliased, trend = result["questions"]
        self.assertEqual(set(main), ROW_KEYS)
        self.assertEqual(main["unscoped"], MAIN_UNSCOPED[:3])
        assert_matches(self, main["company_hit"], {"1": False, "3": True})
        assert_matches(self, main["filing_hit"], {"1": False, "3": True})
        assert_matches(self, main["filing_chance"], {"1": (3 / 7) * (2 / 3),
                                                     "3": (1 - (4 / 7) ** 3) * (1 - (1 / 3) ** 3)})
        self.assertEqual(control, {"id": "Q090", "category": "control", "period": "latest",
                                   "status": "skipped", "skip_reason": "control"})
        self.assertEqual(unknown, {"id": "Q050", "category": "risk", "period": "latest",
                                   "status": "skipped", "skip_reason": "company_not_in_store"})
        self.assertEqual(trend["all_words_results"], 2)
        self.assertIsNone(trend["filing_hit"])
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        for question, row in zip(RUN_QUESTIONS, result["questions"]):
            with self.subTest(id=question["id"]):
                assert_matches(self, row, use("score_question")(db, question, ks=(1, 3), aliases=ALIASES))

    def test_the_default_alias_file_is_the_packaged_one(self):
        result = use("run")(self.store_path, self.questions, ks=(1, 3))
        aliased = result["questions"][3]
        self.assertEqual(aliased["status"], "scored")
        self.assertEqual([(company["ticker"], company["store_ticker"]) for company in aliased["companies"]],
                         [("GOOG", "GOOGL")])
        # "risks": AAA, BBB, GOOGL tie in accession order, so GOOGL is rank 3.
        assert_matches(self, aliased["company_hit"], {"1": False, "3": True})
        assert_matches(self, aliased["filing_hit"], {"1": True, "3": True})

    def test_a_given_alias_file_replaces_the_packaged_one(self):
        result = use("run")(self.store_path, self.questions, aliases_path=self.no_aliases, ks=(1, 3))
        self.assertEqual(result["questions"][3], {"id": "Q016", "category": "risk", "period": "latest",
                                                  "status": "skipped", "skip_reason": "company_not_in_store"})
        other = write_json(self.folder / "other-aliases.json", {"ZZZ": "BBB"})
        result = use("run")(self.store_path, self.questions, aliases_path=other, ks=(1, 3))
        self.assertEqual([row["status"] for row in result["questions"]],
                         ["scored", "skipped", "scored", "skipped", "scored"])
        self.assertEqual(result["questions"][2]["companies"][0]["store_ticker"], "BBB")

    def test_summary_is_summarise_of_the_rows_with_the_same_ks(self):
        result = use("run")(self.store_path, self.questions, ks=(1, 3))
        # Scored: Q001 (AAA, BBB), Q016 (GOOGL), Q070 (AAA; first result is AAA's; no filing measure).
        main_company = {"1": (7 / 14) * (3 / 14), "3": (1 - (7 / 14) ** 3) * (1 - (11 / 14) ** 3)}
        main_filing = {"1": (3 / 7) * (2 / 3), "3": (1 - (4 / 7) ** 3) * (1 - (1 / 3) ** 3)}
        googl = {"1": 3 / 14, "3": 1 - (11 / 14) ** 3}
        aaa = {"1": 7 / 14, "3": 1 - (7 / 14) ** 3}
        assert_matches(self, result["summary"]["total"], {
            "questions": 5, "skipped": {"control": 1, "company_not_in_store": 1}, "scored": 3,
            "nonempty_all": {"hits": 1, "of": 3}, "nonempty_any": {"hits": 3, "of": 3},
            "company": {
                "1": measure(1, 3, 1 / 3, (main_company["1"] + googl["1"] + aaa["1"]) / 3),
                "3": measure(3, 3, 1.0, (main_company["3"] + googl["3"] + aaa["3"]) / 3),
            },
            "filing": {
                "1": measure(1, 2, 0.5, (main_filing["1"] + 1.0) / 2),
                "3": measure(2, 2, 1.0, (main_filing["3"] + 1.0) / 2),
            },
        })
        self.assertEqual(set(result["summary"]["by_category"]), {"risk_compare", "control", "risk", "trend"})
        assert_matches(self, result["summary"], use("summarise")(result["questions"], ks=(1, 3)))
        default = use("run")(self.store_path, self.questions)
        self.assertEqual(set(default["summary"]["total"]["company"]), {"5", "10"})
        assert_matches(self, default["summary"], use("summarise")(default["questions"]))

    def test_cases_rows_and_the_measures_for_pairs_and_cases(self):
        result = use("run")(self.store_path, self.questions, cases_path=self.cases, ks=(1, 3))
        self.assertEqual(result["cases_sha256"], hashlib.sha256(self.cases.read_bytes()).hexdigest())
        self.assertEqual(set(result["cases"]), {"rows", "pairs", "cases"})
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        assert_matches(self, result["cases"]["rows"],
                       [use("score_case")(db, case, ks=(1, 3), aliases=ALIASES) for case in RUN_CASES["cases"]])
        # Pairs: AAA/cobalt (hit at 1), BBB/cobalt (hit at 1), AAA/schedules (hit at 3),
        # GOOG/cloud (never). Shares of passages with a phrase: 1/7, 1/3, 1/7, 1/3.
        assert_matches(self, result["cases"]["pairs"], {
            "1": measure(2, 4, 0.5, (1 / 7 + 1 / 3 + 1 / 7 + 1 / 3) / 4),
            "3": measure(3, 4, 0.75, 2 * ((1 - (6 / 7) ** 3) + (1 - (2 / 3) ** 3)) / 4),
        })
        # Cases: the first hits at 1; the second never (its GOOG pair misses). Ruling 3: a
        # case has no chance of its own, so the measure's chance is null.
        assert_matches(self, result["cases"]["cases"], {
            "1": measure(1, 2, 0.5, None),
            "3": measure(1, 2, 0.5, None),
        })

    def test_a_pair_whose_company_is_not_in_the_store_is_a_miss_and_has_no_chance(self):
        # Rulings 4 and 5.
        cases = write_json(self.folder / "unresolved-cases.json", {"cases": [
            {"question": CASE_QUESTION, "expect": {"AAA": ["cobalt sourcing"], "ZZZ": ["tariff"]}},
            {"question": CASE_QUESTION, "expect": {"BBB": ["cobalt sourcing"]}},
        ]})
        result = use("run")(self.store_path, self.questions, cases_path=cases, ks=(1, 3))
        assert_matches(self, result["cases"]["rows"][0]["pairs"][1], {
            "ticker": "ZZZ", "store_ticker": None, "first_rank": None,
            "hit": {"1": False, "3": False}, "chance": None,
        })
        # Three pairs: AAA and BBB hit at 1, ZZZ counts and misses. The chance is the mean
        # over the two pairs that have one: 1 of AAA's 7 passages, 1 of BBB's 3.
        assert_matches(self, result["cases"]["pairs"], {
            "1": measure(2, 3, 2 / 3, (1 / 7 + 1 / 3) / 2),
            "3": measure(2, 3, 2 / 3, ((1 - (6 / 7) ** 3) + (1 - (2 / 3) ** 3)) / 2),
        })
        self.assertAlmostEqual(result["cases"]["pairs"]["1"]["chance"], 0.23809523809523808, places=12)
        # The first case misses because of ZZZ; the second hits.
        assert_matches(self, result["cases"]["cases"], {
            "1": measure(1, 2, 0.5, None),
            "3": measure(1, 2, 0.5, None),
        })

    def test_gold_rows_and_the_measure_for_entries(self):
        result = use("run")(self.store_path, self.questions, gold_path=self.gold, ks=(1, 3))
        self.assertEqual(result["gold_sha256"], hashlib.sha256(self.gold.read_bytes()).hexdigest())
        self.assertIsNone(result["cases"])
        self.assertEqual(set(result["gold"]), GOLD_KEYS)
        found_at_3 = {"1": gold_measure(0, 1, 0.0, 1), "3": gold_measure(1, 1, 1.0, 1)}
        never = {"1": gold_measure(0, 1, 0.0, 1), "3": gold_measure(0, 1, 0.0, 1)}
        assert_matches(self, result["gold"], {
            "rows": [
                {"id": "G1", "gold": 1, "found": {"1": 0, "3": 1}, "hit": {"1": False, "3": True}},
                {"id": "G2", "gold": 1, "found": {"1": 0, "3": 0}, "hit": {"1": False, "3": False}},
            ],
            "entries": {"1": gold_measure(0, 2, 0.0, 2), "3": gold_measure(1, 2, 0.5, 2)},
            "by_style": {"lexical": found_at_3, "paraphrase": never},
            "by_topic": {"risk": found_at_3, "results": never},
            "gold_no_answer": 0,
        })
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        assert_matches(self, result["gold"]["rows"],
                       [use("score_gold")(db, entry, ks=(1, 3), aliases=ALIASES) for entry in RUN_GOLD])

    def test_gold_is_summarised_in_total_by_style_and_by_topic(self):
        # Rulings 14 and 15, on STYLE_GOLD: eight entries with intervals over three passages,
        # and one no-answer entry. Hits at 1: PA1-L, PB1-L, PB1-N, PG1-L. At 2 also PA1-P, PG1-P.
        gold = write_json(self.folder / "style-gold.json", STYLE_GOLD)
        result = use("run")(self.store_path, self.questions, gold_path=gold, ks=(1, 2))
        self.assertEqual(result["gold_sha256"], hashlib.sha256(gold.read_bytes()).hexdigest())
        found = result["gold"]
        self.assertEqual(set(found), GOLD_KEYS)
        # The no-answer entry is not scored: it has no row, and it is in no count below.
        assert_matches(self, found["rows"], STYLE_GOLD_ROWS)
        self.assertIs(type(found["gold_no_answer"]), int)
        self.assertEqual(found["gold_no_answer"], 1)
        assert_matches(self, found["entries"], {
            "1": gold_measure(4, 8, 0.5, 3),
            "2": gold_measure(6, 8, 0.75, 3),
        })
        # Ruling 19: a group exists only for entries that were scored, so there is no
        # "no_answer" group; assert_matches is exact about the keys.
        self.assertNotIn("no_answer", found["by_style"])
        assert_matches(self, found["by_style"], {
            # The comparison the owner asked for: the same three passages, worded two ways.
            "lexical": {"1": gold_measure(3, 3, 1.0, 3), "2": gold_measure(3, 3, 1.0, 3)},
            "paraphrase": {"1": gold_measure(0, 3, 0.0, 3), "2": gold_measure(2, 3, 2 / 3, 3)},
            # PG1 has no question of this style: two entries, two passages.
            "no_company": {"1": gold_measure(1, 2, 0.5, 2), "2": gold_measure(1, 2, 0.5, 2)},
        })
        # The no-answer entry's topic is "risk": it adds nothing to that topic's five entries.
        assert_matches(self, found["by_topic"], {
            # PA1's three questions and PG1's two: five entries, two passages.
            "risk": {"1": gold_measure(2, 5, 0.4, 2), "2": gold_measure(4, 5, 0.8, 2)},
            # PB1's three questions: one passage.
            "customers_suppliers": {"1": gold_measure(2, 3, 2 / 3, 1), "2": gold_measure(2, 3, 2 / 3, 1)},
        })
        json.dumps(result)

    def test_gold_rates_at_the_default_ks(self):
        gold = write_json(self.folder / "style-gold.json", STYLE_GOLD)
        found = use("run")(self.store_path, self.questions, gold_path=gold)["gold"]
        # No company has more than seven passages, so at 5 and at 10 every passage a query
        # matches is among the results: all but PA1-N and PB1-P are found.
        assert_matches(self, found["entries"], {"5": gold_measure(6, 8, 0.75, 3), "10": gold_measure(6, 8, 0.75, 3)})
        assert_matches(self, found["by_style"]["paraphrase"],
                       {"5": gold_measure(2, 3, 2 / 3, 3), "10": gold_measure(2, 3, 2 / 3, 3)})
        assert_matches(self, found["by_style"]["no_company"],
                       {"5": gold_measure(1, 2, 0.5, 2), "10": gold_measure(1, 2, 0.5, 2)})
        assert_matches(self, found["by_topic"]["risk"],
                       {"5": gold_measure(4, 5, 0.8, 2), "10": gold_measure(4, 5, 0.8, 2)})
        self.assertEqual(found["gold_no_answer"], 1)

    def test_a_no_company_entry_is_searched_within_its_ticker(self):
        # Ruling 15. PB1-N asks "Lithium risks?" and names no company; its ticker is BBB.
        # Within BBB its interval is found at 1. Over all companies A_K1's passage is first.
        gold = write_json(self.folder / "no-company-gold.json", [STYLE_GOLD[5]])
        found = use("run")(self.store_path, self.questions, gold_path=gold, ks=(1, 2))["gold"]
        assert_matches(self, found["rows"],
                       [{"id": "PB1-N", "gold": 2, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}}])
        assert_matches(self, found["entries"], {"1": gold_measure(1, 1, 1.0, 1), "2": gold_measure(1, 1, 1.0, 1)})
        assert_matches(self, found["by_style"], {
            "no_company": {"1": gold_measure(1, 1, 1.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
        })

    def test_an_entry_with_an_empty_gold_list_is_left_out_wherever_it_stands(self):
        # Ruling 14 names the empty list, not the style, as what keeps an entry from
        # score_gold. Here one stands first and is called lexical; nothing is raised.
        empty = dict(file_entry("G9", "lexical", "risk", "P09", "AAA", "Nickel?"), expected="answer")
        self.assertEqual(empty["gold"], [])
        gold = write_json(self.folder / "empty-gold.json", [empty, RUN_GOLD[0], STYLE_GOLD[-1]])
        found = use("run")(self.store_path, self.questions, gold_path=gold, ks=(1, 3))["gold"]
        self.assertEqual(found["gold_no_answer"], 2)
        assert_matches(self, found["rows"],
                       [{"id": "G1", "gold": 1, "found": {"1": 0, "3": 1}, "hit": {"1": False, "3": True}}])
        assert_matches(self, found["entries"], {"1": gold_measure(0, 1, 0.0, 1), "3": gold_measure(1, 1, 1.0, 1)})
        assert_matches(self, found["by_style"]["lexical"],
                       {"1": gold_measure(0, 1, 0.0, 1), "3": gold_measure(1, 1, 1.0, 1)})
        assert_matches(self, found["by_topic"]["risk"],
                       {"1": gold_measure(0, 1, 0.0, 1), "3": gold_measure(1, 1, 1.0, 1)})

    def test_a_gold_file_of_no_answer_entries_only_has_no_rate(self):
        # of is 0, so the rate is null, as SC8 has it for every measure.
        entries = [STYLE_GOLD[-1], dict(STYLE_GOLD[-1], id="N02", tickers=["BBB"])]
        gold = write_json(self.folder / "no-answer-gold.json", entries)
        found = use("run")(self.store_path, self.questions, gold_path=gold, ks=(1, 3))["gold"]
        self.assertEqual(set(found), GOLD_KEYS)
        self.assertEqual(found["rows"], [])
        self.assertEqual(found["gold_no_answer"], 2)
        assert_matches(self, found["entries"], {"1": gold_measure(0, 0, None, 0), "3": gold_measure(0, 0, None, 0)})
        # Ruling 19: a group exists only for entries that were scored. None was.
        self.assertEqual(found["by_style"], {})
        self.assertEqual(found["by_topic"], {})

    def test_an_entry_without_style_topic_or_passage_id_is_counted_as_ruling_19_says(self):
        # Ruling 19: an entry with no style or no topic is counted in "entries" only, and an
        # entry with no passage_id counts under its own id. The keys are absent here, as
        # they are in an entry that has SC7's four fields and no other.
        no_style = file_entry("PA1-X", "lexical", "risk", "PA1", "AAA", "Where does AAA discuss nickel hedges?", PA1)
        del no_style["style"]
        no_topic = file_entry("PA1-Y", "paraphrase", "risk", "PA1", "AAA", "Which currency swings were offset?", PA1)
        del no_topic["topic"]
        entries = [
            STYLE_GOLD[0],        # PA1-L: lexical, risk, passage PA1. Found at 1.
            no_style,             # topic risk, passage PA1. Found at 2 only.
            no_topic,             # style paraphrase, passage PA1. Never found.
            # Two entries with the four fields only. Both are found at 1; they have the same
            # interval and no passage_id, so they count as two passages, "B1" and "B2".
            gold_entry(PB1, tickers=("BBB",), question="Lithium risks?", entry_id="B1"),
            gold_entry(PB1, tickers=("BBB",), question="Lithium risks?", entry_id="B2"),
        ]
        gold = write_json(self.folder / "bare-gold.json", entries)
        found = use("run")(self.store_path, self.questions, gold_path=gold, ks=(1, 2))["gold"]
        assert_matches(self, found, {
            "rows": [
                {"id": "PA1-L", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
                {"id": "PA1-X", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}},
                {"id": "PA1-Y", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False}},
                {"id": "B1", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
                {"id": "B2", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
            ],
            # All five entries; the passages behind them are PA1, B1 and B2.
            "entries": {"1": gold_measure(3, 5, 0.6, 3), "2": gold_measure(4, 5, 0.8, 3)},
            # PA1-X has no style and the two bare entries have none: no group for them.
            "by_style": {
                "lexical": {"1": gold_measure(1, 1, 1.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
                "paraphrase": {"1": gold_measure(0, 1, 0.0, 1), "2": gold_measure(0, 1, 0.0, 1)},
            },
            # PA1-L and PA1-X; PA1-Y has no topic.
            "by_topic": {"risk": {"1": gold_measure(1, 2, 0.5, 1), "2": gold_measure(2, 2, 1.0, 1)}},
            "gold_no_answer": 0,
        })
        # A file of bare entries only: rates in total, and no group at all.
        bare = write_json(self.folder / "only-bare-gold.json", entries[3:])
        found = use("run")(self.store_path, self.questions, gold_path=bare, ks=(1, 2))["gold"]
        assert_matches(self, found["entries"], {"1": gold_measure(2, 2, 1.0, 2), "2": gold_measure(2, 2, 1.0, 2)})
        self.assertEqual((found["by_style"], found["by_topic"], found["gold_no_answer"]), ({}, {}, 0))

    def test_the_pairs_mean_chance_is_null_when_no_pair_has_a_chance(self):
        # Ruling 19 (with ruling 4): every pair here is unresolved, so each counts as a miss
        # and none has a chance to average.
        cases = write_json(self.folder / "unresolved-only.json", {"cases": [
            {"question": CASE_QUESTION, "expect": {"ZZZ": ["tariff"], "YYY": ["lithium"]}},
            {"question": CASE_QUESTION, "expect": {"XXX": ["risks"]}},
        ]})
        found = use("run")(self.store_path, self.questions, cases_path=cases, ks=(1, 3))["cases"]
        assert_matches(self, found["pairs"], {"1": measure(0, 3, 0.0, None), "3": measure(0, 3, 0.0, None)})
        assert_matches(self, found["cases"], {"1": measure(0, 2, 0.0, None), "3": measure(0, 2, 0.0, None)})
        # No case at all: of is 0, so the rate is null as well (SC8's measure).
        empty = write_json(self.folder / "no-cases.json", {"cases": []})
        found = use("run")(self.store_path, self.questions, cases_path=empty, ks=(1, 3))["cases"]
        assert_matches(self, found, {"rows": [], "pairs": {"1": EMPTY_MEASURE, "3": EMPTY_MEASURE},
                                     "cases": {"1": EMPTY_MEASURE, "3": EMPTY_MEASURE}})

    def test_fields_the_scorer_does_not_use_change_nothing(self):
        # Ruling 21: a question, a case, a gold entry and a gold interval each carry, in the
        # real files, fields the scorer has no use for. With them and without them the
        # result is the same, the digests of the three files apart.
        used = {"entry": ("id", "question", "tickers", "gold", "style", "topic", "passage_id"),
                "interval": ("accession", "block", "start", "end")}
        plain_gold = [{**{key: entry[key] for key in used["entry"]},
                       "gold": [{key: interval[key] for key in used["interval"]} for interval in entry["gold"]]}
                      for entry in STYLE_GOLD]
        # The fixture does carry them: every field ruling 21 lists, on an entry or an interval.
        self.assertEqual(set(STYLE_GOLD[0]) - set(used["entry"]), {"company", "sector", "form", "filed", "expected"})
        self.assertEqual(set(STYLE_GOLD[-1]) - set(STYLE_GOLD[0]), {"absent_patterns", "filings_searched", "why"})
        self.assertEqual(set(STYLE_GOLD[0]["gold"][0]) - set(used["interval"]), {"quote", "match", "form", "filed"})
        rich_questions = [dict(question, type="A type", expected="answer", why="AAA 10-K filed 2025-02-10",
                               needs="A citation", difficulty="easy", paraphrase_of=None, control_type=None)
                          for question in RUN_QUESTIONS]
        rich_cases = {"about": "phrase cases", "cases": [
            dict(case, note="confirmed by hand", source="AAA 10-K", expect=dict(case["expect"]))
            for case in RUN_CASES["cases"]]}
        plain = use("run")(self.store_path,
                           self.questions,
                           write_json(self.folder / "plain-cases.json", {"cases": RUN_CASES["cases"]}),
                           write_json(self.folder / "plain-gold.json", plain_gold), ks=(1, 2))
        rich = use("run")(self.store_path,
                          write_json(self.folder / "rich-questions.json", rich_questions),
                          write_json(self.folder / "rich-cases.json", rich_cases),
                          write_json(self.folder / "rich-gold.json", STYLE_GOLD), ks=(1, 2))
        digests = ("questions_sha256", "cases_sha256", "gold_sha256")
        for name in digests:
            self.assertNotEqual(rich[name], plain[name])
        assert_matches(self, {key: value for key, value in rich.items() if key not in digests},
                       {key: value for key, value in plain.items() if key not in digests})
        # The comparison is of results that are not empty: the hand values of the test above.
        assert_matches(self, rich["gold"]["rows"], STYLE_GOLD_ROWS)
        assert_matches(self, rich["gold"]["entries"], {"1": gold_measure(4, 8, 0.5, 3), "2": gold_measure(6, 8, 0.75, 3)})
        self.assertEqual(rich["gold"]["gold_no_answer"], 1)
        # And each scorer by itself.
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        for rich_case, case in zip(rich_cases["cases"], RUN_CASES["cases"]):
            assert_matches(self, use("score_case")(db, rich_case, ks=(1, 2), aliases=ALIASES),
                           use("score_case")(db, case, ks=(1, 2), aliases=ALIASES))
        for rich_entry, entry in zip(STYLE_GOLD[:-1], plain_gold):
            assert_matches(self, use("score_gold")(db, rich_entry, ks=(1, 2), aliases={}),
                           use("score_gold")(db, entry, ks=(1, 2), aliases={}))

    def test_everything_given_at_once_with_default_ks(self):
        aliases = write_json(self.folder / "given-aliases.json", ALIASES)
        result = use("run")(self.store_path, self.questions, self.cases, self.gold, aliases)
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertEqual(result["ks"], [5, 10])
        self.assertEqual(set(result["cases"]["pairs"]), {"5", "10"})
        self.assertEqual(set(result["gold"]), GOLD_KEYS)
        assert_matches(self, result["gold"]["entries"],
                       {"5": gold_measure(1, 2, 0.5, 2), "10": gold_measure(1, 2, 0.5, 2)})
        self.assertEqual(result["gold"]["gold_no_answer"], 0)
        assert_matches(self, result["cases"]["cases"], {"5": measure(1, 2, 0.5, None), "10": measure(1, 2, 0.5, None)})
        for name, path in (("store_sha256", self.store_path), ("questions_sha256", self.questions),
                           ("cases_sha256", self.cases), ("gold_sha256", self.gold)):
            self.assertEqual(result[name], sha256_file(path))

    def test_the_store_is_opened_read_only_and_left_as_it_was(self):
        before = self.store_path.read_bytes()
        listing = sorted(path.name for path in self.folder.iterdir())
        use("run")(self.store_path, self.questions, self.cases, self.gold)
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), listing)

    def test_every_connection_to_the_store_refuses_a_write(self):
        # A run that only reads leaves the file as it was whatever the connection allows, so
        # the test above cannot tell. This one tries a write on each connection as it is
        # opened. It sees connections made through sqlite3.connect, as store.open_store's are.
        run = use("run")
        real_connect = sqlite3.connect
        accepted_a_write = []

        def probing_connect(database, *args, **kwargs):
            connection = real_connect(database, *args, **kwargs)
            if self.store_path.name in os.fsdecode(database):
                try:
                    connection.execute("CREATE TABLE scorer_write_probe (x)")
                except sqlite3.OperationalError:
                    accepted_a_write.append(False)
                else:
                    connection.execute("DROP TABLE scorer_write_probe")
                    connection.commit()
                    accepted_a_write.append(True)
            return connection

        with mock.patch("sqlite3.connect", probing_connect):
            run(self.store_path, self.questions, self.cases, self.gold)
        self.assertTrue(accepted_a_write, "run opened no connection to the store through sqlite3.connect")
        self.assertEqual(set(accepted_a_write), {False})

    def test_the_packaged_alias_file_is_read_by_the_run_not_copied_into_the_code(self):
        # A table written into scorer.py would also turn GOOG into GOOGL. Here every open of
        # the packaged file is answered with another file's content, and the run must follow
        # it. It sees a read made through open or a Path (also importlib.resources) during
        # run; a read made once at import is not seen and fails this test.
        run = use("run")
        packaged = (ROOT / "filingqa" / "resources" / "ticker_aliases.json").resolve()
        self.assertTrue(packaged.is_file(), "filingqa/resources/ticker_aliases.json does not exist")
        stand_in = write_json(self.folder / "stand-in-aliases.json", {"GOOG": "BBB"})
        real_open = io.open

        def redirecting_open(file, *args, **kwargs):
            try:
                same = Path(os.fsdecode(file)).resolve() == packaged
            except TypeError:        # a file descriptor
                same = False
            return real_open(stand_in if same else file, *args, **kwargs)

        with mock.patch("io.open", redirecting_open), mock.patch("builtins.open", redirecting_open):
            result = run(self.store_path, self.questions, ks=(1, 3))
            given = run(self.store_path, self.questions, aliases_path=self.no_aliases, ks=(1, 3))
        aliased = result["questions"][3]
        self.assertEqual([(company["ticker"], company["store_ticker"]) for company in aliased["companies"]],
                         [("GOOG", "BBB")])
        self.assertEqual(given["questions"][3]["skip_reason"], "company_not_in_store")

    def test_the_aliases_reach_the_cases_and_the_gold_entries_too(self):
        # Ruling 2: run reads the aliases and passes them down to all three scorers.
        cases = write_json(self.folder / "alias-cases.json", {"cases": [
            {"question": CASE_QUESTION, "expect": {"ZED": ["cobalt sourcing"], "GOOG": ["advertising risks"]}},
        ]})
        gold = write_json(self.folder / "alias-gold.json", [
            file_entry("G1", "lexical", "risk", "P01", "ZED", "Lithium risks?", (B_K1, 0, 0, 10)),
            file_entry("G2", "lexical", "risk", "P02", "GOOG", "Advertising risks?", (G_K1, 0, 0, 11)),
        ])
        hit = {"first_rank": 1, "hit": {"1": True, "3": True}, "chance": {"1": 1 / 3, "3": 1 - (2 / 3) ** 3}}
        miss = {"store_ticker": None, "first_rank": None, "hit": {"1": False, "3": False}, "chance": None}
        found = {"gold": 1, "found": {"1": 1, "3": 1}, "hit": {"1": True, "3": True}}
        not_found = {"gold": 1, "found": {"1": 0, "3": 0}, "hit": {"1": False, "3": False}}

        # The packaged file: GOOG is GOOGL, ZED is nothing.
        packaged = use("run")(self.store_path, self.questions, cases, gold, ks=(1, 3))
        assert_matches(self, packaged["cases"]["rows"][0]["pairs"], [
            dict(miss, ticker="ZED"), dict(hit, ticker="GOOG", store_ticker="GOOGL"),
        ])
        assert_matches(self, packaged["gold"]["rows"], [dict(not_found, id="G1"), dict(found, id="G2")])

        # A given file: ZED is BBB, and GOOG is nothing because the packaged file is not read.
        zed = write_json(self.folder / "zed-aliases.json", {"ZED": "BBB"})
        given = use("run")(self.store_path, self.questions, cases, gold, zed, ks=(1, 3))
        assert_matches(self, given["cases"]["rows"][0]["pairs"], [
            dict(hit, ticker="ZED", store_ticker="BBB"), dict(miss, ticker="GOOG"),
        ])
        assert_matches(self, given["gold"]["rows"], [dict(found, id="G1"), dict(not_found, id="G2")])
        assert_matches(self, given["gold"]["entries"],
                       {"1": gold_measure(1, 2, 0.5, 2), "3": gold_measure(1, 2, 0.5, 2)})

    def test_a_question_that_names_no_company_is_skipped_and_counted(self):
        # Ruling 6.
        questions = write_json(self.folder / "no-company.json", [
            MAIN,
            {"id": "Q080", "category": "trend", "period": "latest", "companies": [],
             "question": "Which tariff risks matter?"},
        ])
        result = use("run")(self.store_path, questions, ks=(1, 3))
        self.assertEqual(result["questions"][1], {"id": "Q080", "category": "trend", "period": "latest",
                                                  "status": "skipped", "skip_reason": "no_company"})
        total = result["summary"]["total"]
        self.assertEqual((total["questions"], total["scored"]), (2, 1))
        assert_matches(self, total["skipped"], {"no_company": 1})
        trend = result["summary"]["by_category"]["trend"]
        self.assertEqual((trend["questions"], trend["scored"]), (1, 0))
        assert_matches(self, trend["skipped"], {"no_company": 1})

    def test_questions_with_the_real_files_other_keys_give_the_same_rows(self):
        # sample-questions.json has seven keys beyond the five SC9 names; B3: "why" is not used.
        extra = [dict(question, type="A type", expected="answer", why="AAA 10-K filed 2025-02-10",
                      needs="A citation", difficulty="easy", paraphrase_of=None, control_type=None)
                 for question in RUN_QUESTIONS]
        path = write_json(self.folder / "questions-with-why.json", extra)
        with_extra = use("run")(self.store_path, path, ks=(1, 3))
        plain = use("run")(self.store_path, self.questions, ks=(1, 3))
        self.assertEqual([row["status"] for row in with_extra["questions"]],
                         ["scored", "skipped", "skipped", "scored", "scored"])
        assert_matches(self, with_extra["questions"], plain["questions"])
        assert_matches(self, with_extra["summary"], plain["summary"])

    def test_a_missing_file_raises_file_not_found(self):
        absent = self.folder / "absent.json"
        run = use("run")
        calls = {
            "store": lambda: run(self.folder / "absent.sqlite", self.questions),
            "questions": lambda: run(self.store_path, absent),
            "cases": lambda: run(self.store_path, self.questions, cases_path=absent),
            "gold": lambda: run(self.store_path, self.questions, gold_path=absent),
            "aliases": lambda: run(self.store_path, self.questions, aliases_path=absent),
        }
        for name, call in calls.items():
            with self.subTest(missing=name):
                with self.assertRaises(FileNotFoundError):
                    call()
        self.assertFalse((self.folder / "absent.sqlite").exists())

    def test_a_questions_file_of_another_shape_raises_bad_questions_file(self):
        shapes = {
            "an object": {"questions": RUN_QUESTIONS},
            "a list of strings": ["Q001"],
            "an object among the questions lacks a key": [MAIN, {"id": "Q002", "category": "risk"}],
            "a string": "questions",
        }
        for name, value in shapes.items():
            with self.subTest(shape=name):
                path = write_json(self.folder / "bad.json", value)
                with self.assertRaises(ValueError) as caught:
                    use("run")(self.store_path, path)
                self.assertEqual(str(caught.exception), "bad questions file")
        for key in ("id", "category", "question", "companies", "period"):
            with self.subTest(missing_key=key):
                lacking = {name: value for name, value in MAIN.items() if name != key}
                path = write_json(self.folder / "bad.json", [lacking])
                with self.assertRaises(ValueError) as caught:
                    use("run")(self.store_path, path)
                self.assertEqual(str(caught.exception), "bad questions file")

    def test_a_questions_file_that_is_not_json_raises_a_value_error_that_says_so(self):
        # Ruling 11: the message contains "bad questions file" (it may say more).
        run = use("run")
        for name, data in {"not json": b"not json {", "empty": b"", "cut off": b'[{"id": "Q001"'}.items():
            with self.subTest(content=name):
                path = self.folder / "not-json.json"
                path.write_bytes(data)
                with self.assertRaises(ValueError) as caught:
                    run(self.store_path, path)
                self.assertIn("bad questions file", str(caught.exception))

    def test_a_gold_entry_without_intervals_does_not_stop_the_run(self):
        # Ruling 14 replaces part C here: SC7's error is score_gold's own, and run does not
        # call score_gold for such an entry.
        gold = write_json(self.folder / "empty-gold.json",
                          [RUN_GOLD[0], {"id": "G9", "question": "Nickel?", "tickers": ["AAA"], "gold": [],
                                         "style": "no_answer", "topic": "risk", "passage_id": None,
                                         "expected": "no_answer"}])
        result = use("run")(self.store_path, self.questions, gold_path=gold)
        self.assertEqual([row["id"] for row in result["gold"]["rows"]], ["G1"])
        self.assertEqual(result["gold"]["gold_no_answer"], 1)
        assert_matches(self, result["gold"]["entries"],
                       {"5": gold_measure(1, 1, 1.0, 1), "10": gold_measure(1, 1, 1.0, 1)})


if __name__ == "__main__":
    unittest.main()
