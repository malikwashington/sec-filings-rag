"""Seam store_scorer, consuming end: the scorer accepts a store of the shape the loader
writes, and skips or refuses what part C and the rulings of part F say it skips or refuses.

Both stores here are written row by row, not loaded, so that this end is tested apart from
the loader. They have the loader's whole schema (store.create_schema, through
tests/support/s1b.py's build_store) and the four meta rows a load writes: section 3.3 gives
every store those tables, and part C does not promise a scorer that works without them.
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402
from tests.support.s1b import assert_matches, build_store, filing, passage_id  # noqa: E402

try:
    from filingqa import scorer
except ImportError:      # the module does not exist before SC1; each test then fails on use
    scorer = None

K_OLD, K_NEW, Q_NEW, OTHER, UNRELATED = (
    "0000000001-25-000001", "0000000001-26-000001", "0000000001-26-000002",
    "0000000002-26-000001", "0000000003-26-000001",
)
ROWS = [   # accession, ticker, form, filed, is_amendment, passage text
    (K_OLD, "AAA", "10-K", "2025-02-10", 0, "tariff lithium costs rose"),
    (K_NEW, "AAA", "10-K", "2026-02-10", 0, "tariff schedules shifted again"),
    (Q_NEW, "AAA", "10-Q", "2026-05-10", 0, "headcount grew within teams"),
    (OTHER, "CCC", "10-Q", "2026-04-01", 0, "lithium supply stayed tight"),
    (UNRELATED, "DDD", "10-K", "2026-03-01", 0, "warehouse leases renewed early"),
]
QUESTION = {"id": "Q001", "category": "risk", "period": "latest", "companies": ["AAA"],
            "question": "What tariff and lithium risks does AAA flag?"}

# The second store. Its filings have different numbers of passages, two blocks are cut into
# two passages, and AAA has every kind of filing the "latest" rule has to tell apart. Every
# passage has four words and "tariff", "lithium" and "risks" each occur once in exactly three
# of the sixteen passages, so a passage's score grows with the number of query words it holds
# and equal scores fall back on accession, block, start (section 3.5).
R_K0 = "0000000001-25-000001"   # AAA 10-K, filed 2025-02-10: the older annual report
R_Q0 = "0000000001-25-000002"   # AAA 10-Q, filed 2025-11-10: before the newest 10-K
R_Q2 = "0000000001-26-000003"   # AAA 10-Q, filed 2026-08-10: the later of two, lower accession
R_K1 = "0000000001-26-000005"   # AAA 10-K, filed 2026-02-10: the newest unamended one
R_QS = "0000000001-26-000006"   # AAA 10-Q, filed 2026-02-10: the same day, so not later
R_KA = "0000000001-26-000007"   # AAA 10-K amendment, filed 2026-03-01
R_QA = "0000000001-26-000008"   # AAA 10-Q amendment, filed 2026-06-01
R_Q1 = "0000000001-26-000009"   # AAA 10-Q, filed 2026-05-10: the earlier of two, higher accession
B_Q = "0000000002-25-000004"    # BBB 10-Q, filed 2025-10-15: before BBB's 10-K
B_K = "0000000002-26-000001"    # BBB 10-K, filed 2026-01-15
X_G = "0000000003-26-000001"    # ticker GOOG, 10-K
X_GL = "0000000004-26-000001"   # ticker GOOGL, 10-K: another company in this store
NICKEL_FIRST = "nickel hedges offset swings"
NICKEL_BLOCK = NICKEL_FIRST + " smelter outages delayed shipments"
REFUND_FIRST = "tariff refunds arrived late"
REFUND_BLOCK = REFUND_FIRST + " lithium supply stayed tight"
CUT = 27   # both first passages are 27 code points; the second starts with the space
RICH_FILINGS = (
    filing(R_K0, "AAA", "10-K", "2025-02-10", ["tariff lithium risks persist"]),
    filing(R_Q0, "AAA", "10-Q", "2025-11-10", ["quarterly logistics remained steady"]),
    filing(R_Q2, "AAA", "10-Q", "2026-08-10", ["pipeline maintenance costs increased"]),
    filing(R_K1, "AAA", "10-K", "2026-02-10", ["tariff exposure widened again", (NICKEL_BLOCK, [CUT])]),
    filing(R_QS, "AAA", "10-Q", "2026-02-10", ["headcount grew within teams"]),
    filing(R_KA, "AAA", "10-K", "2026-03-01", ["restated exhibit index only"], is_amendment=1),
    filing(R_QA, "AAA", "10-Q", "2026-06-01", ["amended cover page only"], is_amendment=1),
    filing(R_Q1, "AAA", "10-Q", "2026-05-10", ["lithium contracts were repriced"]),
    filing(B_Q, "BBB", "10-Q", "2025-10-15", ["risks around recalls grew"]),
    filing(B_K, "BBB", "10-K", "2026-01-15", [(REFUND_BLOCK, [CUT]), "warehouse leases renewed early"]),
    filing(X_G, "GOOG", "10-K", "2026-02-01", ["advertising risks rose again"]),
    filing(X_GL, "GOOGL", "10-K", "2026-02-03", ["cloud capacity expanded widely"]),
)
# Passages: AAA 10 (R_K1 has 3, the other seven filings 1 each), BBB 4 (B_K 3, B_Q 1),
# GOOG 1, GOOGL 1; 16 in all. AAA's expected filings are R_K1, R_Q1, R_Q2: 5 of its 10
# passages, but 3 of its 8 filings. BBB's is B_K: 3 of its 4 passages, 1 of its 2 filings.


def use(name):
    if scorer is None:
        raise AssertionError("filingqa.scorer does not exist")
    return getattr(scorer, name)


def with_load_meta(path: Path) -> Path:
    """Add the meta rows a load writes beside build_store's store_version."""
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", (
            ("extractions_sha256", "1" * 64), ("pins_sha256", "2" * 64),
            ("created", "2026-11-30T00:00:00+00:00"),
        ))
    return path


def minimal_store(path: Path) -> Path:
    """Five filings of one passage each, in the loader's schema
    (tests/seams/store_scorer/test_front.py checks the loader's side)."""
    return with_load_meta(build_store(path, [
        filing(accession, ticker, form, filed, [text], is_amendment=amended)
        for accession, ticker, form, filed, amended, text in ROWS
    ]))


def listed(rank, accession, form, filed, start=0, end=None, ticker=None):
    """One row of a company's `results`, or with a ticker one row of `unscoped`, for the
    passage of the filing's block 0 with those offsets."""
    row = {"rank": rank, "accession": accession, "form": form, "filed": filed,
           "passage_id": passage_id(accession, 0, start, end)}
    return row if ticker is None else dict(row, ticker=ticker)


class StoreScorerBackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = minimal_store(self.folder / "store.sqlite")

    def db(self):
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        return db

    def rich(self):
        db = store.open_store(with_load_meta(build_store(self.folder / "rich.sqlite", RICH_FILINGS)))
        self.addCleanup(db.close)
        return db

    def write(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_the_scorer_accepts_a_store_of_the_loaders_schema(self):
        row = use("score_question")(self.db(), QUESTION, ks=(1, 2), aliases={})
        # Keywords tariff, lithium, risks, aaa. K_OLD holds two of them; K_NEW and OTHER one
        # each and tie, K_NEW's accession being lower. AAA has 3 of the 5 passages, 2 of them
        # in its expected filings K_NEW and Q_NEW.
        assert_matches(self, row, {
            "id": "Q001", "category": "risk", "period": "latest", "status": "scored", "skip_reason": None,
            "query": "tariff lithium risks aaa", "words": ["tariff", "lithium", "risks", "aaa"],
            "all_words_results": 0, "missing": [],
            "unscoped": [
                {"rank": 1, "ticker": "AAA", "accession": K_OLD, "form": "10-K", "filed": "2025-02-10",
                 "passage_id": passage_id(K_OLD, 0, 0, 25)},
                {"rank": 2, "ticker": "AAA", "accession": K_NEW, "form": "10-K", "filed": "2026-02-10",
                 "passage_id": passage_id(K_NEW, 0, 0, 30)},
            ],
            "company_hit": {"1": True, "2": True},
            "company_chance": {"1": 3 / 5, "2": 1 - (2 / 5) ** 2},
            "companies": [{
                "ticker": "AAA", "store_ticker": "AAA", "expected_filings": [K_NEW, Q_NEW],
                "results": [
                    {"rank": 1, "accession": K_OLD, "form": "10-K", "filed": "2025-02-10",
                     "passage_id": passage_id(K_OLD, 0, 0, 25)},
                    {"rank": 2, "accession": K_NEW, "form": "10-K", "filed": "2026-02-10",
                     "passage_id": passage_id(K_NEW, 0, 0, 30)},
                ],
                "filing_hit": {"1": False, "2": True},
                "filing_chance": {"1": 2 / 3, "2": 1 - (1 / 3) ** 2},
            }],
            "filing_hit": {"1": False, "2": True},
            "filing_chance": {"1": 2 / 3, "2": 1 - (1 / 3) ** 2},
        })

    def test_cases_and_gold_are_scored_on_that_store(self):
        db = self.db()
        case = {"question": QUESTION["question"], "expect": {"AAA": ["Schedules Shifted"], "ZZZ": ["tariff"]}}
        result = use("score_case")(db, case, ks=(1, 2), aliases={})
        self.assertEqual(set(result), {"question", "pairs", "hit"})
        self.assertEqual(result["question"], QUESTION["question"])
        self.assertEqual(len(result["pairs"]), 2)
        assert_matches(self, result["pairs"][0], {
            "ticker": "AAA", "store_ticker": "AAA", "first_rank": 2, "hit": {"1": False, "2": True},
            "chance": {"1": 1 / 3, "2": 1 - (2 / 3) ** 2},
        })
        # A ticker the store does not have: no hit, and no chance or rank at all.
        assert_matches(self, result["pairs"][1]["hit"], {"1": False, "2": False})
        self.assertIsNone(result["pairs"][1]["chance"])
        self.assertIsNone(result["pairs"][1]["first_rank"])
        # Ruling 5: its store_ticker is null, and the pair has the same five keys.
        assert_matches(self, result["pairs"][1], {
            "ticker": "ZZZ", "store_ticker": None, "first_rank": None, "hit": {"1": False, "2": False},
            "chance": None,
        })
        assert_matches(self, result["hit"], {"1": False, "2": False})

        entry = {"id": "G1", "question": QUESTION["question"], "tickers": ["AAA"],
                 "gold": [{"accession": K_NEW, "block": 0, "start": 7, "end": 16}]}
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "G1", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}})

    def test_questions_the_store_cannot_answer_are_skipped_not_scored(self):
        db = self.db()
        score_question = use("score_question")
        self.assertEqual(score_question(db, dict(QUESTION, category="control"), aliases={}), {
            "id": "Q001", "category": "control", "period": "latest",
            "status": "skipped", "skip_reason": "control"})
        self.assertEqual(score_question(db, dict(QUESTION, companies=["ZZZ", "GOOG"]), aliases={}), {
            "id": "Q001", "category": "risk", "period": "latest",
            "status": "skipped", "skip_reason": "company_not_in_store"})
        # Ruling 6: a question that is not a control and names no company.
        self.assertEqual(score_question(db, dict(QUESTION, companies=[]), aliases={}), {
            "id": "Q001", "category": "risk", "period": "latest",
            "status": "skipped", "skip_reason": "no_company"})
        # SC4: a control is skipped as a control whatever it names.
        self.assertEqual(score_question(db, dict(QUESTION, category="control", companies=[]), aliases={}), {
            "id": "Q001", "category": "control", "period": "latest",
            "status": "skipped", "skip_reason": "control"})

    def test_filing_measures_are_null_where_the_store_gives_no_expected_filings(self):
        db = self.db()
        score_question = use("score_question")
        other_period = score_question(db, dict(QUESTION, period="fiscal 2025"), ks=(1, 2), aliases={})
        self.assertIsNone(other_period["companies"][0]["expected_filings"])
        self.assertIsNone(other_period["filing_hit"])
        self.assertIsNone(other_period["filing_chance"])
        # The company's own measures are null too, not zeros; its results are still listed.
        self.assertIsNone(other_period["companies"][0]["filing_hit"])
        self.assertIsNone(other_period["companies"][0]["filing_chance"])
        self.assertEqual([item["accession"] for item in other_period["companies"][0]["results"]], [K_OLD, K_NEW])
        assert_matches(self, other_period["company_hit"], {"1": True, "2": True})
        # CCC has a 10-Q and no 10-K.
        no_annual = score_question(db, dict(QUESTION, companies=["CCC"]), ks=(1, 2), aliases={})
        self.assertEqual(no_annual["status"], "scored")
        self.assertIsNone(no_annual["companies"][0]["expected_filings"])
        self.assertIsNone(no_annual["companies"][0]["filing_hit"])
        self.assertIsNone(no_annual["companies"][0]["filing_chance"])
        self.assertIsNone(no_annual["filing_hit"])
        self.assertIsNone(no_annual["filing_chance"])
        assert_matches(self, no_annual["company_chance"], {"1": 1 / 5, "2": 1 - (4 / 5) ** 2})
        # The first two results over all companies are both AAA's (K_OLD, then K_NEW), so
        # CCC is not among them: a company hit needs the company, not just any result.
        self.assertEqual([item["ticker"] for item in no_annual["unscoped"]], ["AAA", "AAA"])
        assert_matches(self, no_annual["company_hit"], {"1": False, "2": False})
        # CCC's own list is its one passage, which the first two over all companies lack.
        assert_matches(self, no_annual["companies"][0]["results"],
                       [{"rank": 1, "accession": OTHER, "form": "10-Q", "filed": "2026-04-01",
                         "passage_id": passage_id(OTHER, 0, 0, 27)}])

    def test_malformed_input_is_refused_with_the_stated_errors(self):
        db = self.db()
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(db, {"id": "G9", "question": "Tariff?", "tickers": ["AAA"], "gold": []},
                              aliases={})
        self.assertEqual(str(caught.exception), "no gold interval: G9")
        # Ruling 14: score_gold still refuses an empty list when the entry is a whole
        # no_answer entry of the gold file.
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(db, {"id": "N01", "question": "Tariff?", "tickers": ["AAA"], "gold": [],
                                   "style": "no_answer", "topic": "risk", "passage_id": None,
                                   "expected": "no_answer"}, aliases={})
        self.assertEqual(str(caught.exception), "no gold interval: N01")

        run = use("run")
        good = self.write("questions.json", [QUESTION])
        for name, value in (("an object", {"questions": [QUESTION]}), ("a list of numbers", [1, 2]),
                            ("a question without companies",
                             [{key: QUESTION[key] for key in QUESTION if key != "companies"}])):
            with self.subTest(shape=name):
                with self.assertRaises(ValueError) as caught:
                    run(self.store_path, self.write("bad.json", value))
                self.assertEqual(str(caught.exception), "bad questions file")
        # Ruling 11: a questions file that is not JSON.
        not_json = self.folder / "not.json"
        not_json.write_text("[{'id': 'Q001'},", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            run(self.store_path, not_json)
        self.assertIn("bad questions file", str(caught.exception))
        with self.assertRaises(FileNotFoundError):
            run(self.folder / "absent.sqlite", good)
        self.assertFalse((self.folder / "absent.sqlite").exists())
        with self.assertRaises(FileNotFoundError):
            run(self.store_path, self.folder / "absent.json")
        self.assertEqual(run(self.store_path, good)["questions"][0]["status"], "scored")

    def test_run_leaves_an_entry_with_no_gold_interval_out_and_does_not_refuse_the_file(self):
        # Ruling 14: the gold file holds no_answer entries whose gold list is empty; run does
        # not pass them to score_gold, and they are in no hit rate.
        questions = self.write("questions.json", [QUESTION])
        gold = self.write("gold.json", [
            {"id": "P01-L", "question": QUESTION["question"], "tickers": ["AAA"],
             "gold": [{"accession": K_NEW, "block": 0, "start": 7, "end": 16}],
             "style": "lexical", "topic": "risk", "passage_id": "P01", "expected": "answer"},
            {"id": "N01", "question": "What did AAA pay for its lithium mine?", "tickers": ["AAA"],
             "gold": [], "style": "no_answer", "topic": "mna_restructuring", "passage_id": None,
             "expected": "no_answer"},
        ])
        outcome = use("run")(self.store_path, questions, gold_path=gold, aliases_path=self.write("a.json", {}),
                             ks=(1, 2))
        # Ruling 19: the whole gold result. One entry is scored, on one passage; the entry
        # with no interval is counted in gold_no_answer and makes no group of its own.
        one = {"1": {"hits": 0, "of": 1, "rate": 0.0, "passages": 1},
               "2": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1}}
        assert_matches(self, outcome["gold"], {
            "rows": [{"id": "P01-L", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}}],
            "entries": one,
            "by_style": {"lexical": one},
            "by_topic": {"risk": one},
            "gold_no_answer": 1,
        })

    def test_the_latest_rule_on_a_company_with_every_kind_of_filing(self):
        db = self.rich()
        expected_filings = use("expected_filings")
        # AAA: the newest unamended 10-K is R_K1 (the amendment R_KA is later and skipped).
        # Of its 10-Qs only those filed after 2026-02-10 and not amended follow: not R_Q0
        # (earlier), not R_QS (the same day), not R_QA (an amendment). The two that remain
        # are in (filed, accession) order, which here is not accession order.
        self.assertEqual(expected_filings(db, "AAA", "latest"), [R_K1, R_Q1, R_Q2])
        # BBB's only 10-Q was filed before its 10-K.
        self.assertEqual(expected_filings(db, "BBB", "latest"), [B_K])
        self.assertIsNone(expected_filings(db, "AAA", "fiscal 2025"))
        self.assertIsNone(expected_filings(db, "AAA", "Latest"))
        self.assertIsNone(expected_filings(db, "ZZZ", "latest"))

    def test_a_ticker_resolves_to_the_stores_own_spelling_first_and_never_by_prefix(self):
        db = self.rich()
        resolve = use("resolve")
        # The store has both GOOG and GOOGL: the spelling asked for wins over its alias.
        self.assertEqual(resolve(db, "GOOG", {"GOOG": "GOOGL"}), "GOOG")
        self.assertEqual(resolve(db, "GOOGL", {"GOOGL": "GOOG"}), "GOOGL")
        self.assertEqual(resolve(db, "ZZZ", {"ZZZ": "BBB"}), "BBB")
        self.assertIsNone(resolve(db, "ZZZ", {"ZZZ": "YYY"}))
        self.assertIsNone(resolve(db, "ZZZ", {}))
        # Exact match only: neither a prefix of a store ticker nor another case of it.
        self.assertIsNone(resolve(db, "GOO", {}))
        self.assertIsNone(resolve(db, "AA", {}))
        self.assertIsNone(resolve(db, "GOOGLE", {}))
        row = use("score_question")(db, dict(QUESTION, companies=["GOOG"], question="Which risks does it flag?"),
                                    ks=(1, 2), aliases={"GOOG": "GOOGL"})
        self.assertEqual([(company["ticker"], company["store_ticker"], company["expected_filings"])
                          for company in row["companies"]], [("GOOG", "GOOG", [X_G])])
        assert_matches(self, row["companies"][0]["results"], [listed(1, X_G, "10-K", "2026-02-01", end=28)])

    def test_several_companies_are_each_searched_and_counted_by_passages(self):
        db = self.rich()
        question = {"id": "Q013", "category": "risk_compare", "period": "latest",
                    "companies": ["BBB", "ZZZ", "AAA"],
                    "question": "What tariff and lithium risks do BBB, ZZZ and AAA flag?"}
        row = use("score_question")(db, question, ks=(1, 3), aliases={})
        # Over all companies: R_K0 holds three of the words; the passages with one word tie
        # and follow in accession order, and AAA's accessions come first. So the first three
        # are all AAA's and BBB, which resolves, is not among them.
        # BBB alone: its three one-word passages tie: B_Q, then B_K's block 0 at offsets 0
        # and 27. Its expected filing is B_K only (3 of its 4 passages; 1 of its 2 filings).
        # AAA alone: R_K0, R_K1, R_Q1; expected R_K1, R_Q1, R_Q2 (5 of 10 passages; 3 of 8
        # filings). Of the 16 passages BBB has 4 and AAA 10.
        assert_matches(self, row, {
            "id": "Q013", "category": "risk_compare", "period": "latest", "status": "scored",
            "skip_reason": None,
            "query": "tariff lithium risks bbb zzz aaa",
            "words": ["tariff", "lithium", "risks", "bbb", "zzz", "aaa"],
            "all_words_results": 0, "missing": ["ZZZ"],
            "unscoped": [
                listed(1, R_K0, "10-K", "2025-02-10", end=28, ticker="AAA"),
                listed(2, R_K1, "10-K", "2026-02-10", end=29, ticker="AAA"),
                listed(3, R_Q1, "10-Q", "2026-05-10", end=31, ticker="AAA"),
            ],
            "company_hit": {"1": False, "3": False},
            "company_chance": {"1": (4 / 16) * (10 / 16),
                               "3": (1 - (12 / 16) ** 3) * (1 - (6 / 16) ** 3)},
            "companies": [
                {"ticker": "BBB", "store_ticker": "BBB", "expected_filings": [B_K],
                 "results": [
                     listed(1, B_Q, "10-Q", "2025-10-15", end=25),
                     listed(2, B_K, "10-K", "2026-01-15", start=0, end=CUT),
                     listed(3, B_K, "10-K", "2026-01-15", start=CUT, end=len(REFUND_BLOCK)),
                 ],
                 "filing_hit": {"1": False, "3": True},
                 "filing_chance": {"1": 3 / 4, "3": 1 - (1 / 4) ** 3}},
                {"ticker": "AAA", "store_ticker": "AAA", "expected_filings": [R_K1, R_Q1, R_Q2],
                 "results": [
                     listed(1, R_K0, "10-K", "2025-02-10", end=28),
                     listed(2, R_K1, "10-K", "2026-02-10", end=29),
                     listed(3, R_Q1, "10-Q", "2026-05-10", end=31),
                 ],
                 "filing_hit": {"1": False, "3": True},
                 "filing_chance": {"1": 5 / 10, "3": 1 - (5 / 10) ** 3}},
            ],
            "filing_hit": {"1": False, "3": True},
            "filing_chance": {"1": (3 / 4) * (5 / 10), "3": (1 - (1 / 4) ** 3) * (1 - (5 / 10) ** 3)},
        })

    def test_the_all_word_count_is_taken_over_all_companies_and_cut_at_the_largest_k(self):
        db = self.rich()
        question = dict(QUESTION, companies=["GOOGL"], question="Which risks does it flag?")
        row = use("score_question")(db, question, ks=(1, 2), aliases={})
        # The one keyword is in three passages (R_K0, B_Q, X_G), none of them GOOGL's. The
        # all-word search has no company filter and k = max(ks) = 2, so the count is 2: not
        # 0 (scoped to GOOGL), not 3 (uncut).
        self.assertEqual((row["query"], row["words"]), ("risks", ["risks"]))
        self.assertIs(type(row["all_words_results"]), int)
        self.assertEqual(row["all_words_results"], 2)
        assert_matches(self, row["unscoped"], [
            listed(1, R_K0, "10-K", "2025-02-10", end=28, ticker="AAA"),
            listed(2, B_Q, "10-Q", "2025-10-15", end=25, ticker="BBB"),
        ])
        assert_matches(self, row["company_hit"], {"1": False, "2": False})
        assert_matches(self, row["company_chance"], {"1": 1 / 16, "2": 1 - (15 / 16) ** 2})
        # GOOGL's own list is empty: GOOG's passage, the third over all companies, belongs
        # to another ticker.
        assert_matches(self, row["companies"], [{
            "ticker": "GOOGL", "store_ticker": "GOOGL", "expected_filings": [X_GL], "results": [],
            "filing_hit": {"1": False, "2": False}, "filing_chance": {"1": 1.0, "2": 1.0},
        }])
        # With ks = (1, 3) the same count is 3.
        self.assertEqual(use("score_question")(db, question, ks=(1, 3), aliases={})["all_words_results"], 3)

    def test_a_phrase_is_looked_for_in_the_passage_not_in_its_block_or_its_snippet(self):
        db = self.rich()
        score_case = use("score_case")
        # Keywords nickel, hedges, help: AAA's only match is the first passage of R_K1's
        # block 1. "Smelter Outages" is in that block's second passage, which is not a
        # result: no hit, though the block holds the phrase. One of AAA's 10 passages holds it.
        sibling = score_case(db, {"question": "Did nickel hedges help?",
                                  "expect": {"AAA": ["Smelter Outages"], "ZZZ": ["nickel"]}},
                             ks=(1, 2), aliases={})
        assert_matches(self, sibling, {
            "question": "Did nickel hedges help?",
            "pairs": [
                {"ticker": "AAA", "store_ticker": "AAA", "first_rank": None, "hit": {"1": False, "2": False},
                 "chance": {"1": 1 / 10, "2": 1 - (9 / 10) ** 2}},
                {"ticker": "ZZZ", "store_ticker": None, "first_rank": None, "hit": {"1": False, "2": False},
                 "chance": None},
            ],
            "hit": {"1": False, "2": False},
        })
        # Keywords hedges, offset, swings: the same passage is rank 1 and search's snippet
        # of it starts at "hedges". "NICKEL HEDGES" starts before that, inside the passage:
        # a hit, compared without regard to case.
        before = score_case(db, {"question": "Which hedges offset swings?", "expect": {"AAA": ["NICKEL HEDGES"]}},
                            ks=(1, 2), aliases={})
        assert_matches(self, before, {
            "question": "Which hedges offset swings?",
            "pairs": [{"ticker": "AAA", "store_ticker": "AAA", "first_rank": 1, "hit": {"1": True, "2": True},
                       "chance": {"1": 1 / 10, "2": 1 - (9 / 10) ** 2}}],
            "hit": {"1": True, "2": True},
        })

    def test_a_gold_interval_is_found_by_accession_block_and_overlap(self):
        db = self.rich()
        # The entry has the gold file's own fields (ruling 14). Keywords nickel, hedges,
        # help: the one result is R_K1, block 1, offsets 0 to 27.
        entry = {"id": "P07-L", "question": "Did nickel hedges help?", "tickers": ["AAA"],
                 "style": "lexical", "topic": "risk", "passage_id": "P07", "expected": "answer",
                 "gold": [
                     {"accession": R_K1, "block": 1, "start": 20, "end": 40},   # runs past the passage's end: found
                     {"accession": R_K1, "block": 1, "start": CUT, "end": 40},  # starts where it ends: not found
                     {"accession": R_K1, "block": 0, "start": 0, "end": 10},    # another block of the filing
                     {"accession": B_K, "block": 1, "start": 0, "end": 10},     # the same block number elsewhere
                 ]}
        assert_matches(self, use("score_gold")(db, entry, ks=(1, 2), aliases={}),
                       {"id": "P07-L", "gold": 4, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}})
        for name, interval, found in (
            ("inside the passage", (R_K1, 1, 7, 13), 1),
            ("holding the whole passage", (R_K1, 1, 0, 60), 1),
            ("the first code point of the passage", (R_K1, 1, 0, 1), 1),
            ("the last code point of the passage", (R_K1, 1, CUT - 1, CUT), 1),
            ("wholly in the neighbouring passage", (R_K1, 1, CUT + 1, 40), 0),
        ):
            with self.subTest(interval=name):
                accession, block, start, end = interval
                one = dict(entry, gold=[{"accession": accession, "block": block, "start": start, "end": end}])
                assert_matches(self, use("score_gold")(db, one, ks=(1, 2), aliases={}),
                               {"id": "P07-L", "gold": 1, "found": {"1": found, "2": found},
                                "hit": {"1": bool(found), "2": bool(found)}})


if __name__ == "__main__":
    unittest.main()
