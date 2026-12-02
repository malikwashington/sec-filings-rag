"""Seam store_scorer, crossing: a store loaded by store.load, scored by scorer.run.

Two crossings. The first scores tests/support/s1b.py's seam store. The second scores the wide
store of test_front.py (filings with different numbers of passages, a block cut into two
passages, three companies) with a gold file in the shape of the real one, retrieval-gold.json:
one entry of each style and one whose gold list is empty.

Ruling 19 fixes the gold part of run's result: {"rows", "entries", "by_style", "by_topic",
"gold_no_answer"}, each measure being {"hits", "of", "rate", "passages"}. Both crossings assert
that structure whole.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tests.seams.store_scorer import test_front as front  # noqa: E402  (the wide store is defined there)
from tests.support.s1b import (  # noqa: E402
    G_K, N_K, N_OLD, N_Q, SEAM_QUESTION, assert_matches, passage_id, seam_store, sha256_file,
)

try:
    from filingqa import scorer
except ImportError:      # the module does not exist before SC1; the test then fails on use
    scorer = None

P_OLD = passage_id(N_OLD, 0, 0, 25)   # "export supply risks curbs"
P_K = passage_id(N_K, 0, 0, 31)       # "export controls widened sharply"
P_G = passage_id(G_K, 0, 0, 28)       # "advertising risks rose again"
QUESTIONS = [
    {"id": "Q001", "category": "risk", "period": "latest", "companies": ["NVDA"], "question": SEAM_QUESTION},
    {"id": "Q016", "category": "risk", "period": "latest", "companies": ["GOOG"],
     "question": "Which advertising risks does GOOG flag?"},
    {"id": "Q090", "category": "control", "period": "latest", "companies": ["NVDA"],
     "question": "Will NVIDIA's stock rise next year?"},
    {"id": "Q050", "category": "trend", "period": "last two years", "companies": ["TSLA"],
     "question": "How has Tesla's margin changed?"},
]
CASES = {"cases": [{"question": SEAM_QUESTION, "expect": {"NVDA": ["Export Controls"]}}]}
GOLD = [{"id": "G1", "question": SEAM_QUESTION, "tickers": ["NVDA"],
         "gold": [{"accession": N_K, "block": 0, "start": 0, "end": 6}]}]

# The second crossing. Passages of the wide store: NVDA 12, TSLA 5, GOOGL 3; 20 in all.
T_OLD, T_K, N_Q0 = front.T_OLD, front.T_K, front.N_Q0
WIDE_QUESTIONS = [
    {"id": "Q013", "category": "risk_compare", "period": "latest", "companies": ["TSLA", "AMD", "NVDA"],
     "question": "Compare the export and supply risks Tesla, AMD and NVIDIA flag."},
    {"id": "Q016", "category": "risk", "period": "latest", "companies": ["GOOG"],
     "question": "Which risks does it flag?"},
    {"id": "Q050", "category": "trend", "period": "last two years", "companies": ["NVDA"],
     "question": "How has NVIDIA's inventory changed?"},
    {"id": "Q060", "category": "trend", "period": "fiscal 2025", "companies": ["TSLA"],
     "question": "How did Tesla's margins move?"},
    {"id": "Q077", "category": "trend", "period": "latest", "companies": [],
     "question": "How have chip export rules changed?"},
    {"id": "Q090", "category": "control", "period": "latest", "companies": ["NVDA"],
     "question": "Will NVIDIA's stock rise next year?"},
    {"id": "Q095", "category": "figure", "period": "latest", "companies": ["AMD"],
     "question": "What was AMD's revenue?"},
]
ZIRCONIUM = "Where is zirconium sourced?"
WIDE_CASES = {"cases": [
    {"question": ZIRCONIUM, "expect": {"NVDA": ["Hafnium Offtake"], "AMD": ["zirconium"]}},
    {"question": ZIRCONIUM, "expect": {"NVDA": ["smelter backlog"]}},
    {"question": SEAM_QUESTION, "expect": {"GOOG": ["RISKS ROSE"]}},
]}
CONTROLS = {"accession": N_K, "block": 0, "start": 7, "end": 15}   # "controls" in N_K's prose


def gold_entry(entry_id, style, topic, passage, question, gold):
    """An entry with the fields of retrieval-gold.json that rulings 14 and 15 name."""
    return {"id": entry_id, "question": question, "tickers": ["NVDA"], "gold": gold,
            "style": style, "topic": topic, "passage_id": passage,
            "expected": "answer" if gold else "no_answer"}


WIDE_GOLD = [
    # Three questions on one passage, as in the real file, and one question on another.
    gold_entry("P01-L", "lexical", "risk", "P01", "What export controls widened sharply for NVIDIA?", [CONTROLS]),
    gold_entry("P01-P", "paraphrase", "risk", "P01", "Did chip export curbs tighten?", [CONTROLS]),
    gold_entry("P01-N", "no_company", "risk", "P01", "Which advertising controls rose?", [CONTROLS]),
    gold_entry("P02-L", "lexical", "customers_suppliers", "P02", "Where does NVIDIA buy zirconium despite curbs?", [
        {"accession": N_K, "block": 4, "start": 1390, "end": 1410},   # runs past the first passage's end
        {"accession": N_K, "block": 4, "start": 1400, "end": 1420},   # starts where that passage ends
        {"accession": N_K, "block": 2, "start": 0, "end": 10},        # another block of the same filing
        {"accession": T_OLD, "block": 4, "start": 0, "end": 10},      # the same block number, another filing
    ]),
    gold_entry("N01", "no_answer", "mna_restructuring", None, "How much did NVIDIA pay for Arm?", []),
]


def measure(hits, of, rate, chance):
    return {"hits": hits, "of": of, "rate": rate, "chance": chance}


def nothing_scored(reason):
    """S of a category whose one question was skipped."""
    empty = {"1": measure(0, 0, None, None), "2": measure(0, 0, None, None)}
    return {"questions": 1, "skipped": {reason: 1}, "scored": 0,
            "nonempty_all": {"hits": 0, "of": 0}, "nonempty_any": {"hits": 0, "of": 0},
            "company": empty, "filing": dict(empty)}


def gold_measure(hits, of, rate, passages):
    """Ruling 19's measure for gold entries: `passages` is the number of distinct passage_ids
    behind the rate (an entry with no passage_id counts under its own id)."""
    return {"hits": hits, "of": of, "rate": rate, "passages": passages}


def wide_row(rank, accession, block=0, start=0, ticker=None):
    """One row of `results`, or with ticker=True one row of `unscoped`, on the wide store."""
    _, store_ticker, _, form, filed, _ = front.WIDE_FILINGS[accession]
    row = {"rank": rank, "accession": accession, "form": form, "filed": filed,
           "passage_id": front.wide_id(accession, block, start)}
    return dict(row, ticker=store_ticker) if ticker else row


def need_scorer():
    if scorer is None:
        raise AssertionError("filingqa.scorer does not exist")
    return scorer


class StoreScorerCrossingTests(unittest.TestCase):
    def test_a_loaded_store_is_scored_with_the_rows_worked_out_by_hand(self):
        if scorer is None:
            raise AssertionError("filingqa.scorer does not exist")
        with tempfile.TemporaryDirectory() as folder:
            store_path = seam_store(folder)
            paths = {}
            for name, value in (("questions", QUESTIONS), ("cases", CASES), ("gold", GOLD)):
                paths[name] = Path(folder) / f"{name}.json"
                paths[name].write_text(json.dumps(value), encoding="utf-8")
            before = sha256_file(store_path)
            listing = sorted(path.name for path in Path(folder).iterdir())
            # No alias file is named: GOOG resolves through the packaged one.
            result = scorer.run(store_path, paths["questions"], paths["cases"], paths["gold"], ks=(1, 2))

            self.assertEqual((result["scorer_version"], result["mode"], result["ks"]), (1, "any", [1, 2]))
            for name, path in (("store_sha256", store_path), ("questions_sha256", paths["questions"]),
                               ("cases_sha256", paths["cases"]), ("gold_sha256", paths["gold"])):
                self.assertEqual(result[name], sha256_file(path))
            # The store is read, not written: the digest reported is that of the file as it
            # was given, the file is the same afterwards, and nothing was left beside it.
            self.assertEqual(result["store_sha256"], before)
            self.assertEqual(sha256_file(store_path), before)
            self.assertEqual(sorted(path.name for path in Path(folder).iterdir()), listing)

            nvda, goog, control, absent = result["questions"]
            # NVDA has 8 of the store's 10 passages. Its newest unamended 10-K is N_K (the
            # amendment filed after it is skipped) and N_Q follows it: 4 of the 8 passages.
            # Rank 1 is the older 10-K, which holds three of the keywords; N_K is rank 2.
            assert_matches(self, nvda, {
                "id": "Q001", "category": "risk", "period": "latest", "status": "scored", "skip_reason": None,
                "query": "export supply risks nvidia", "words": ["export", "supply", "risks", "nvidia"],
                "all_words_results": 0, "missing": [],
                "unscoped": [
                    {"rank": 1, "ticker": "NVDA", "accession": N_OLD, "form": "10-K", "filed": "2025-02-26",
                     "passage_id": P_OLD},
                    {"rank": 2, "ticker": "NVDA", "accession": N_K, "form": "10-K", "filed": "2026-02-25",
                     "passage_id": P_K},
                ],
                "company_hit": {"1": True, "2": True},
                "company_chance": {"1": 0.8, "2": 1 - 0.2 ** 2},
                "companies": [{
                    "ticker": "NVDA", "store_ticker": "NVDA", "expected_filings": [N_K, N_Q],
                    "results": [
                        {"rank": 1, "accession": N_OLD, "form": "10-K", "filed": "2025-02-26", "passage_id": P_OLD},
                        {"rank": 2, "accession": N_K, "form": "10-K", "filed": "2026-02-25", "passage_id": P_K},
                    ],
                    "filing_hit": {"1": False, "2": True},
                    "filing_chance": {"1": 0.5, "2": 0.75},
                }],
                "filing_hit": {"1": False, "2": True},
                "filing_chance": {"1": 0.5, "2": 0.75},
            })
            # GOOG is GOOGL in the store: 2 of the 10 passages, both in its one 10-K. Its
            # passage holds two keywords; the older NVDA 10-K holds one and is rank 2.
            assert_matches(self, goog, {
                "id": "Q016", "category": "risk", "period": "latest", "status": "scored", "skip_reason": None,
                "query": "advertising risks goog", "words": ["advertising", "risks", "goog"],
                "all_words_results": 0, "missing": [],
                "unscoped": [
                    {"rank": 1, "ticker": "GOOGL", "accession": G_K, "form": "10-K", "filed": "2026-02-05",
                     "passage_id": P_G},
                    {"rank": 2, "ticker": "NVDA", "accession": N_OLD, "form": "10-K", "filed": "2025-02-26",
                     "passage_id": P_OLD},
                ],
                "company_hit": {"1": True, "2": True},
                "company_chance": {"1": 0.2, "2": 1 - 0.8 ** 2},
                "companies": [{
                    "ticker": "GOOG", "store_ticker": "GOOGL", "expected_filings": [G_K],
                    "results": [{"rank": 1, "accession": G_K, "form": "10-K", "filed": "2026-02-05",
                                 "passage_id": P_G}],
                    "filing_hit": {"1": True, "2": True},
                    "filing_chance": {"1": 1.0, "2": 1.0},
                }],
                "filing_hit": {"1": True, "2": True},
                "filing_chance": {"1": 1.0, "2": 1.0},
            })
            self.assertEqual(control, {"id": "Q090", "category": "control", "period": "latest",
                                       "status": "skipped", "skip_reason": "control"})
            self.assertEqual(absent, {"id": "Q050", "category": "trend", "period": "last two years",
                                      "status": "skipped", "skip_reason": "company_not_in_store"})

            assert_matches(self, result["summary"]["total"], {
                "questions": 4, "skipped": {"control": 1, "company_not_in_store": 1}, "scored": 2,
                "nonempty_all": {"hits": 0, "of": 2}, "nonempty_any": {"hits": 2, "of": 2},
                "company": {"1": measure(2, 2, 1.0, (0.8 + 0.2) / 2),
                            "2": measure(2, 2, 1.0, ((1 - 0.2 ** 2) + (1 - 0.8 ** 2)) / 2)},
                "filing": {"1": measure(1, 2, 0.5, (0.5 + 1.0) / 2),
                           "2": measure(2, 2, 1.0, (0.75 + 1.0) / 2)},
            })
            self.assertEqual(set(result["summary"]["by_category"]), {"risk", "control", "trend"})
            self.assertEqual(result["summary"]["by_category"]["risk"]["scored"], 2)
            # Each category has its own rows only: the two skipped questions' categories
            # have nothing scored, zero denominators and null rates, not the total's values.
            assert_matches(self, result["summary"]["by_category"]["control"], nothing_scored("control"))
            assert_matches(self, result["summary"]["by_category"]["trend"], nothing_scored("company_not_in_store"))
            assert_matches(self, result["summary"]["by_category"]["risk"],
                           dict(result["summary"]["total"], questions=2, skipped={}))

            # The phrase is in N_K's passage, rank 2 for NVDA, and in 1 of NVDA's 8 passages.
            self.assertEqual(set(result["cases"]), {"rows", "pairs", "cases"})
            assert_matches(self, result["cases"]["rows"], [{
                "question": SEAM_QUESTION,
                "pairs": [{"ticker": "NVDA", "store_ticker": "NVDA", "first_rank": 2,
                           "hit": {"1": False, "2": True},
                           "chance": {"1": 1 / 8, "2": 1 - (7 / 8) ** 2}}],
                "hit": {"1": False, "2": True},
            }])
            assert_matches(self, result["cases"]["pairs"], {
                "1": measure(0, 1, 0.0, 1 / 8), "2": measure(1, 1, 1.0, 1 - (7 / 8) ** 2),
            })
            # The one case misses at 1 and hits at 2. Ruling 3: a case's own chance is null.
            assert_matches(self, result["cases"]["cases"], {
                "1": measure(0, 1, 0.0, None), "2": measure(1, 1, 1.0, None),
            })
            # Ruling 19, whole. The entry has SC7's four fields only: with no style and no
            # topic it is counted in "entries" only, and with no passage_id it counts as one
            # passage under its own id.
            assert_matches(self, result["gold"], {
                "rows": [{"id": "G1", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}}],
                "entries": {"1": gold_measure(0, 1, 0.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
                "by_style": {},
                "by_topic": {},
                "gold_no_answer": 0,
            })

    def test_goog_is_found_on_a_loaded_store_only_through_the_alias_file(self):
        need_scorer()
        with tempfile.TemporaryDirectory() as folder:
            store_path = seam_store(folder)
            questions = Path(folder) / "questions.json"
            questions.write_text(json.dumps(QUESTIONS), encoding="utf-8")
            no_aliases = Path(folder) / "aliases.json"
            no_aliases.write_text("{}", encoding="utf-8")
            result = scorer.run(store_path, questions, aliases_path=no_aliases, ks=(1, 2))
            # The loaded store spells Alphabet GOOGL. With an empty alias file GOOG is not
            # in the store, whatever tickers begin with those letters.
            self.assertEqual(result["questions"][1], {"id": "Q016", "category": "risk", "period": "latest",
                                                      "status": "skipped", "skip_reason": "company_not_in_store"})
            self.assertEqual([row["status"] for row in result["questions"]],
                             ["scored", "skipped", "skipped", "skipped"])
            self.assertEqual(result["summary"]["total"]["skipped"], {"control": 1, "company_not_in_store": 2})
            self.assertEqual(result["summary"]["total"]["scored"], 1)
            self.assertIsNone(result["cases"])
            self.assertIsNone(result["gold"])
            self.assertIsNone(result["cases_sha256"])
            self.assertIsNone(result["gold_sha256"])
            # With the packaged file (none named) the same question is scored as GOOGL.
            packaged = scorer.run(store_path, questions, ks=(1, 2))
            self.assertEqual([(company["ticker"], company["store_ticker"])
                              for company in packaged["questions"][1]["companies"]], [("GOOG", "GOOGL")])


class StoreScorerWideCrossingTests(unittest.TestCase):
    """store.load on the wide store's eight filings, then scorer.run on what it wrote."""

    def run_wide(self):
        need_scorer()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store_path = front.wide_store(folder.name)
        paths = {}
        for name, value in (("questions", WIDE_QUESTIONS), ("cases", WIDE_CASES), ("gold", WIDE_GOLD)):
            paths[name] = Path(folder.name) / f"{name}.json"
            paths[name].write_text(json.dumps(value), encoding="utf-8")
        self.before = sha256_file(self.store_path)
        return scorer.run(self.store_path, paths["questions"], paths["cases"], paths["gold"], ks=(1, 2))

    def test_questions_on_a_store_whose_filings_have_different_numbers_of_passages(self):
        result = self.run_wide()
        self.assertEqual(result["store_sha256"], self.before)
        self.assertEqual(sha256_file(self.store_path), self.before)
        self.assertEqual([row["id"] for row in result["questions"]],
                         ["Q013", "Q016", "Q050", "Q060", "Q077", "Q090", "Q095"])
        several, alias, other_period, no_match, unnamed, control, absent = result["questions"]

        # Q013 names TSLA, AMD and NVDA; AMD is not in the store. Keywords export, supply,
        # risks, tesla, amd, nvidia. Over all companies N_OLD holds three of them and the six
        # passages with one tie, N_K's first by accession: both of the first two are NVDA's,
        # so TSLA, which resolves, is not there and the company measure misses.
        # TSLA alone: its three one-word passages tie: T_OLD's block 0, T_OLD's block 4, then
        # T_K. Its newest 10-K is T_K, the whole expected set: 2 of TSLA's 5 passages (1 of
        # its 2 filings), and neither of the first two.
        # NVDA alone: N_OLD, then N_K. Expected N_K and N_Q (not N_Q0, filed before N_K; not
        # the amendment N_KA): 4 + 2 of NVDA's 12 passages (2 of its 5 filings).
        # Shares of all 20 passages: TSLA 5, NVDA 12 (of the 8 filings they have 2 and 5).
        assert_matches(self, several, {
            "id": "Q013", "category": "risk_compare", "period": "latest", "status": "scored",
            "skip_reason": None,
            "query": "export supply risks tesla amd nvidia",
            "words": ["export", "supply", "risks", "tesla", "amd", "nvidia"],
            "all_words_results": 0, "missing": ["AMD"],
            "unscoped": [wide_row(1, N_OLD, ticker=True), wide_row(2, N_K, ticker=True)],
            "company_hit": {"1": False, "2": False},
            "company_chance": {"1": (5 / 20) * (12 / 20),
                               "2": (1 - (15 / 20) ** 2) * (1 - (8 / 20) ** 2)},
            "companies": [
                {"ticker": "TSLA", "store_ticker": "TSLA", "expected_filings": [T_K],
                 "results": [wide_row(1, T_OLD), wide_row(2, T_OLD, block=4)],
                 "filing_hit": {"1": False, "2": False},
                 "filing_chance": {"1": 2 / 5, "2": 1 - (3 / 5) ** 2}},
                {"ticker": "NVDA", "store_ticker": "NVDA", "expected_filings": [N_K, N_Q],
                 "results": [wide_row(1, N_OLD), wide_row(2, N_K)],
                 "filing_hit": {"1": False, "2": True},
                 "filing_chance": {"1": 6 / 12, "2": 1 - (6 / 12) ** 2}},
            ],
            "filing_hit": {"1": False, "2": False},
            "filing_chance": {"1": (2 / 5) * (6 / 12), "2": (1 - (3 / 5) ** 2) * (1 - (6 / 12) ** 2)},
        })

        # Q016: the one keyword, risks, is in three passages (N_OLD, T_K, G_K), which tie.
        # The all-word search over all companies gives all three, cut at max(ks) = 2. The
        # first two over all companies are NVDA's and TSLA's, so GOOGL misses there, while
        # its own list, scoped, has its passage at rank 1. GOOGL: 3 of 20 passages, all in
        # its one 10-K.
        assert_matches(self, alias, {
            "id": "Q016", "category": "risk", "period": "latest", "status": "scored", "skip_reason": None,
            "query": "risks", "words": ["risks"], "all_words_results": 2, "missing": [],
            "unscoped": [wide_row(1, N_OLD, ticker=True), wide_row(2, T_K, ticker=True)],
            "company_hit": {"1": False, "2": False},
            "company_chance": {"1": 3 / 20, "2": 1 - (17 / 20) ** 2},
            "companies": [{
                "ticker": "GOOG", "store_ticker": "GOOGL", "expected_filings": [G_K],
                "results": [wide_row(1, G_K)],
                "filing_hit": {"1": True, "2": True}, "filing_chance": {"1": 1.0, "2": 1.0},
            }],
            "filing_hit": {"1": True, "2": True}, "filing_chance": {"1": 1.0, "2": 1.0},
        })

        # Q050: scored, but its period is not "latest", so it has no filing measure.
        # Keywords nvidia, inventory: the one match is N_Q0's prose.
        assert_matches(self, other_period, {
            "id": "Q050", "category": "trend", "period": "last two years", "status": "scored",
            "skip_reason": None, "query": "nvidia inventory", "words": ["nvidia", "inventory"],
            "all_words_results": 0, "missing": [],
            "unscoped": [wide_row(1, N_Q0, ticker=True)],
            "company_hit": {"1": True, "2": True},
            "company_chance": {"1": 12 / 20, "2": 1 - (8 / 20) ** 2},
            "companies": [{"ticker": "NVDA", "store_ticker": "NVDA", "expected_filings": None,
                           "results": [wide_row(1, N_Q0)], "filing_hit": None, "filing_chance": None}],
            "filing_hit": None, "filing_chance": None,
        })

        # Q060: no passage holds tesla, margins or move.
        assert_matches(self, no_match, {
            "id": "Q060", "category": "trend", "period": "fiscal 2025", "status": "scored",
            "skip_reason": None, "query": "tesla margins move", "words": ["tesla", "margins", "move"],
            "all_words_results": 0, "missing": [], "unscoped": [],
            "company_hit": {"1": False, "2": False},
            "company_chance": {"1": 5 / 20, "2": 1 - (15 / 20) ** 2},
            "companies": [{"ticker": "TSLA", "store_ticker": "TSLA", "expected_filings": None,
                           "results": [], "filing_hit": None, "filing_chance": None}],
            "filing_hit": None, "filing_chance": None,
        })

        self.assertEqual(unnamed, {"id": "Q077", "category": "trend", "period": "latest",
                                   "status": "skipped", "skip_reason": "no_company"})
        self.assertEqual(control, {"id": "Q090", "category": "control", "period": "latest",
                                   "status": "skipped", "skip_reason": "control"})
        self.assertEqual(absent, {"id": "Q095", "category": "figure", "period": "latest",
                                  "status": "skipped", "skip_reason": "company_not_in_store"})

        # Four scored rows. Company: only Q050 hits, at both k. Filing: only Q013 and Q016
        # have the measure (2 of the 4 scored); Q016 hits at both k, Q013 at neither.
        q013_company = {"1": (5 / 20) * (12 / 20), "2": (1 - (15 / 20) ** 2) * (1 - (8 / 20) ** 2)}
        q013_filing = {"1": (2 / 5) * (6 / 12), "2": (1 - (3 / 5) ** 2) * (1 - (6 / 12) ** 2)}
        googl = {"1": 3 / 20, "2": 1 - (17 / 20) ** 2}
        nvda = {"1": 12 / 20, "2": 1 - (8 / 20) ** 2}
        tsla = {"1": 5 / 20, "2": 1 - (15 / 20) ** 2}
        summary = result["summary"]
        assert_matches(self, summary["total"], {
            "questions": 7, "skipped": {"no_company": 1, "control": 1, "company_not_in_store": 1},
            "scored": 4,
            "nonempty_all": {"hits": 1, "of": 4}, "nonempty_any": {"hits": 3, "of": 4},
            "company": {k: measure(1, 4, 0.25, (q013_company[k] + googl[k] + nvda[k] + tsla[k]) / 4)
                        for k in ("1", "2")},
            "filing": {k: measure(1, 2, 0.5, (q013_filing[k] + 1.0) / 2) for k in ("1", "2")},
        })
        self.assertEqual(set(summary["by_category"]), {"risk_compare", "risk", "trend", "control", "figure"})
        assert_matches(self, summary["by_category"]["risk_compare"], {
            "questions": 1, "skipped": {}, "scored": 1,
            "nonempty_all": {"hits": 0, "of": 1}, "nonempty_any": {"hits": 1, "of": 1},
            "company": {k: measure(0, 1, 0.0, q013_company[k]) for k in ("1", "2")},
            "filing": {k: measure(0, 1, 0.0, q013_filing[k]) for k in ("1", "2")},
        })
        assert_matches(self, summary["by_category"]["risk"], {
            "questions": 1, "skipped": {}, "scored": 1,
            "nonempty_all": {"hits": 1, "of": 1}, "nonempty_any": {"hits": 1, "of": 1},
            "company": {k: measure(0, 1, 0.0, googl[k]) for k in ("1", "2")},
            "filing": {k: measure(1, 1, 1.0, 1.0) for k in ("1", "2")},
        })
        # trend: Q050 and Q060 scored, Q077 skipped; neither scored row has a filing measure.
        assert_matches(self, summary["by_category"]["trend"], {
            "questions": 3, "skipped": {"no_company": 1}, "scored": 2,
            "nonempty_all": {"hits": 0, "of": 2}, "nonempty_any": {"hits": 1, "of": 2},
            "company": {k: measure(1, 2, 0.5, (nvda[k] + tsla[k]) / 2) for k in ("1", "2")},
            "filing": {k: measure(0, 0, None, None) for k in ("1", "2")},
        })
        assert_matches(self, summary["by_category"]["control"], nothing_scored("control"))
        assert_matches(self, summary["by_category"]["figure"], nothing_scored("company_not_in_store"))

    def test_phrase_cases_read_the_passage_text_of_a_cut_block(self):
        result = self.run_wide()
        self.assertEqual(set(result["cases"]), {"rows", "pairs", "cases"})
        # Keywords zirconium, sourced: for NVDA the one match is the long block's first
        # passage (N_K, block 4, offsets 0 to 1,400).
        # Case 1: "Hafnium Offtake" opens that passage, 41 code points before "zirconium",
        # where search's snippet starts: a hit at rank 1, though the snippet lacks it. AMD
        # is not in the store: a miss, with null store_ticker, chance and rank (rulings 4, 5).
        # Case 2: "smelter backlog" is in the block's second passage, which is not a result:
        # no hit, though the block holds it.
        # Each phrase is in 1 of NVDA's 12 passages.
        # Case 3: GOOG is GOOGL; of the seam question's keywords its prose holds "risks";
        # the phrase is in 1 of GOOGL's 3 passages.
        twelfth = {"1": 1 / 12, "2": 1 - (11 / 12) ** 2}
        third = {"1": 1 / 3, "2": 1 - (2 / 3) ** 2}
        assert_matches(self, result["cases"]["rows"], [
            {"question": ZIRCONIUM,
             "pairs": [
                 {"ticker": "NVDA", "store_ticker": "NVDA", "first_rank": 1, "hit": {"1": True, "2": True},
                  "chance": twelfth},
                 {"ticker": "AMD", "store_ticker": None, "first_rank": None, "hit": {"1": False, "2": False},
                  "chance": None},
             ],
             "hit": {"1": False, "2": False}},
            {"question": ZIRCONIUM,
             "pairs": [{"ticker": "NVDA", "store_ticker": "NVDA", "first_rank": None,
                        "hit": {"1": False, "2": False}, "chance": twelfth}],
             "hit": {"1": False, "2": False}},
            {"question": SEAM_QUESTION,
             "pairs": [{"ticker": "GOOG", "store_ticker": "GOOGL", "first_rank": 1,
                        "hit": {"1": True, "2": True}, "chance": third}],
             "hit": {"1": True, "2": True}},
        ])
        # Four pairs, two of them hits at both k. The AMD pair counts in `of` as a miss and
        # is left out of the mean of chance (ruling 4), which is over the other three.
        assert_matches(self, result["cases"]["pairs"], {
            k: measure(2, 4, 0.5, (twelfth[k] + twelfth[k] + third[k]) / 3) for k in ("1", "2")
        })
        # Three cases; only the third hits. A case's own chance is null (ruling 3).
        assert_matches(self, result["cases"]["cases"], {k: measure(1, 3, 1 / 3, None) for k in ("1", "2")})

    def test_gold_entries_of_every_style_and_one_with_no_gold_interval(self):
        result = self.run_wide()
        gold = result["gold"]
        # All four are scoped to NVDA (ruling 15: also the no_company one).
        # P01-L: export, controls, widened, sharply, nvidia. N_K's prose holds four of them
        #   and is rank 1: its gold interval is found at 1.
        # P01-P: chip, export, curbs, tighten. N_OLD holds two and is rank 1; N_K holds one
        #   and is rank 2: found at 2 only.
        # P01-N: advertising, controls, rose. NVDA's only match is N_K's prose, rank 1: found
        #   at 1. (Over all companies G_K's prose, with two of the words, would be rank 1.)
        # P02-L: nvidia, buy, zirconium, despite, curbs. N_OLD's prose and the long block's
        #   first passage each hold one word that no other passage has; the longer passage
        #   scores lower (BM25), so it is rank 2. Of the four intervals only the one that
        #   overlaps that passage (block 4, offsets 0 to 1,400) is found: not the one that
        #   starts at 1,400, not the one in block 2, not the one in TSLA's block 4.
        # N01 has no gold interval: it is not scored and has no row (ruling 14).
        assert_matches(self, gold["rows"], [
            {"id": "P01-L", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
            {"id": "P01-P", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}},
            {"id": "P01-N", "gold": 1, "found": {"1": 1, "2": 1}, "hit": {"1": True, "2": True}},
            {"id": "P02-L", "gold": 4, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}},
        ])
        # Ruling 19: the five keys, and the top-level keys of the result as part C lists them.
        self.assertEqual(set(gold), {"rows", "entries", "by_style", "by_topic", "gold_no_answer"})
        self.assertEqual(set(result), {"scorer_version", "mode", "ks", "store_sha256", "questions_sha256",
                                       "cases_sha256", "gold_sha256", "questions", "summary", "cases", "gold"})
        # Four entries are in the rates, on two passages (P01 three times, P02 once); the
        # fifth entry is counted apart.
        assert_matches(self, gold["entries"], {"1": gold_measure(2, 4, 0.5, 2), "2": gold_measure(4, 4, 1.0, 2)})
        self.assertIs(type(gold["gold_no_answer"]), int)
        self.assertEqual(gold["gold_no_answer"], 1)

    def test_gold_rates_by_style_and_by_topic(self):
        # Rulings 15 and 19: {style: {k: M}} and {topic: {k: M}}, M carrying the number of
        # distinct passage_ids behind the rate. A group exists only for entries that were
        # scored: N01's style, no_answer, and its topic, mna_restructuring, have none.
        gold = self.run_wide()["gold"]
        assert_matches(self, gold["by_style"], {
            # P01-L (found at 1) and P02-L (at 2 only): two entries, two passages.
            "lexical": {"1": gold_measure(1, 2, 0.5, 2), "2": gold_measure(2, 2, 1.0, 2)},
            # P01-P (at 2 only). The lexical and paraphrase rates differ at 1.
            "paraphrase": {"1": gold_measure(0, 1, 0.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
            # P01-N (at 1).
            "no_company": {"1": gold_measure(1, 1, 1.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
        })
        assert_matches(self, gold["by_topic"], {
            # The three P01 entries, two of them found at 1: three entries, one passage.
            "risk": {"1": gold_measure(2, 3, 2 / 3, 1), "2": gold_measure(3, 3, 1.0, 1)},
            # P02-L.
            "customers_suppliers": {"1": gold_measure(0, 1, 0.0, 1), "2": gold_measure(1, 1, 1.0, 1)},
        })


if __name__ == "__main__":
    unittest.main()
