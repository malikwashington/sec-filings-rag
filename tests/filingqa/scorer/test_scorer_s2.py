"""SC10 to SC13 (design-v1-s2.md, B9 and part C, group R): the scorer compares search variants.

Two stores are used.

The scorer's hand-worked store of tests/support/s1b.py, searched for real. Those tests call
search_text with the arguments of SE10 to SE15 left at the values that mean "as today", so
they need search.py to accept them, and they read the period with search.read_period (SE11).

A store of this file, RRR's three filings, whose passages repeat each other in known ways.
There search.search_text is replaced by FakeSearch, which has the full signature of B8,
records what it was called with and returns the passages a test names. The ranks, and so every
count below, are then decided by the test and not by BM25. The texts are compared by the
scorer itself, with search.text_key (SE7) and search.shingle_share (SE15).

Sentences that name a period are the examples of SE11, word for word, inside a question.
None of them holds two years or a "Q2" form, so ruling F60 changes no reading used here.

Rulings F23 to F33 and F61 to F65 of part F are tested under the atom they belong to; each
such test names its ruling. F22 is open, so no test here inspects the parameters of score_gold
or run.
"""
import hashlib
import inspect
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, G_K1, assert_matches, build_store, filing, passage_id, scorer_store,
)

try:
    from filingqa import scorer
except ImportError:
    scorer = None

RESULT_KEYS = {"scorer_version", "mode", "ks", "store_sha256", "questions_sha256", "cases_sha256",
               "gold_sha256", "questions", "summary", "cases", "gold"}
GOLD_ROW_KEYS = {"id", "gold", "found", "hit"}
OPTION_ROW_KEYS = GOLD_ROW_KEYS | {"period", "results", "primary_filing_hit"}
VARIANT_KEYS = {"options", "gold", "repetition", "period"}
VARIANT_GOLD_KEYS = {"rows", "entries", "by_style", "by_topic"}

EXPECTED_VARIANTS = {
    "keyword": {},
    "collapse": {"collapse": "exact"},
    "collapse-near": {"collapse": "near"},
    "names": {"drop_names": True},
    "period": {"period": True},
    "keyword+": {"collapse": "exact", "drop_names": True, "period": True},
    "keyword+near": {"collapse": "near", "drop_names": True, "period": True},
    "vector": {"mode": "vector"},
    "vector+": {"mode": "vector", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid": {"mode": "hybrid"},
    "hybrid+": {"mode": "hybrid", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid+near": {"mode": "hybrid", "collapse": "near", "drop_names": True, "period": True},
}
KEYWORD_VARIANTS = ("keyword", "collapse", "collapse-near", "names", "period", "keyword+", "keyword+near")
VECTOR_VARIANTS = ("vector", "vector+", "hybrid", "hybrid+", "hybrid+near")

# RRR's filings. Words of a text are runs of letters and digits; a text's shingles are its
# runs of five consecutive words (SE15).
F1 = "0000000007-24-000001"   # RRR 10-K, filed 2024-02-10
F2 = "0000000007-25-000001"   # RRR 10-K, filed 2025-02-10
F3 = "0000000007-25-000002"   # RRR 10-Q, filed 2025-05-10
FILED = {F1: "2024-02-10", F2: "2025-02-10", F3: "2025-05-10"}

ZINC = "Zinc supply contracts renew every third year."
ZINC_COPY = "zinc  supply contracts\nrenew every third YEAR."   # the same text key: case and spacing
# Nine words, so five shingles. NEAR_B has the first seven words and so the first three
# shingles: 3 of the smaller set's 5 is exactly 0.6. It is longer, so 3 of its own 9 is not.
NEAR_A = "Copper smelter output rose after the furnace was rebuilt."
NEAR_B = "Copper smelter output rose after the furnace restart finished ahead of the plan."
# Sixteen words each, so twelve shingles. The first eleven words are shared, so seven
# shingles are: 7 of 12 is 0.583, just under 0.6.
LONG_A = ("Silver refinery throughput climbed while energy tariffs eased and labour talks ended "
          "without any further stoppage.")
LONG_B = ("Silver refinery throughput climbed while energy tariffs eased and labour talks stalled "
          "before the spring recess.")
TIN_FIRST = "Tin inventories fell below the safety level."
TIN_BLOCK = TIN_FIRST + " Buyers paid a premium for prompt metal."
TIN_CUT = len(TIN_FIRST)
LEAD = "Lead prices stayed flat through the winter."
HEDGE = "Hedging cover expired without any renewal."
COBALT = "Cobalt permits were delayed once again."
# Texts with no word: shingle_share is 0.0 for them (SE15), whatever the other text.
RULE = "* * *"
RULE_COPY = "*  *  *"       # the same text key: spacing
DASHES = "- - -"

S2_FILINGS = (
    filing(F1, "RRR", "10-K", FILED[F1], [ZINC, NEAR_A, ZINC, NEAR_B, LEAD, RULE]),
    filing(F2, "RRR", "10-K", FILED[F2], [ZINC_COPY, LONG_A, (TIN_BLOCK, [TIN_CUT]), HEDGE, DASHES]),
    filing(F3, "RRR", "10-Q", FILED[F3], [NEAR_B, LONG_B, TIN_FIRST, COBALT, RULE_COPY]),
)
Z1 = passage_id(F1, 0, 0, len(ZINC))
NA = passage_id(F1, 1, 0, len(NEAR_A))
Z1_TWIN = passage_id(F1, 2, 0, len(ZINC))            # the same text in the same filing
NB_SAME = passage_id(F1, 3, 0, len(NEAR_B))          # NEAR_B in NEAR_A's own filing
LEAD_P = passage_id(F1, 4, 0, len(LEAD))
Z2 = passage_id(F2, 0, 0, len(ZINC_COPY))
LA = passage_id(F2, 1, 0, len(LONG_A))
T2_FIRST = passage_id(F2, 2, 0, TIN_CUT)             # the first passage of a block cut in two
T2_REST = passage_id(F2, 2, TIN_CUT, len(TIN_BLOCK))
HEDGE_P = passage_id(F2, 3, 0, len(HEDGE))
NB = passage_id(F3, 0, 0, len(NEAR_B))
LB = passage_id(F3, 1, 0, len(LONG_B))
T3 = passage_id(F3, 2, 0, len(TIN_FIRST))
COBALT_P = passage_id(F3, 3, 0, len(COBALT))
RULE_1 = passage_id(F1, 5, 0, len(RULE))
DASHES_2 = passage_id(F2, 4, 0, len(DASHES))
RULE_3 = passage_id(F3, 4, 0, len(RULE_COPY))
MISSING = passage_id(F2, 99, 0, 5)                   # an id of the right shape that no passage has
ACCESSION_OF = {Z1: F1, NA: F1, Z1_TWIN: F1, NB_SAME: F1, LEAD_P: F1, Z2: F2, LA: F2, T2_FIRST: F2,
                T2_REST: F2, HEDGE_P: F2, NB: F3, LB: F3, T3: F3, COBALT_P: F3,
                RULE_1: F1, DASHES_2: F2, RULE_3: F3, MISSING: F2}

# Questions whose period is one of SE11's examples, and two that name none.
Q_2024_Q1 = "Which zinc supply contracts did RRR renew in the first quarter of 2024?"
Q_2025_05 = "What copper output did RRR report for the year ended May 2025?"
Q_FROM_2023_03 = "What did RRR say about metal agreements received in March 2023?"
Q_2024_EARLY = "What followed its early-2024 blowout?"
Q_FY2026_Q3 = "Which supply contracts renewed in the fiscal third quarter of 2026?"
Q_NO_PERIOD = "Which lead prices stayed flat at RRR?"
Q_NO_PERIOD_2 = "How did smelting volumes move at RRR?"


def use(name):
    if scorer is None:
        raise AssertionError("filingqa.scorer does not exist")
    return getattr(scorer, name)


def write_json(path, value):
    Path(path).write_text(json.dumps(value), encoding="utf-8")
    return Path(path)


def text_key(text):
    """SE7's rule, written out here so that the store can be given its keys."""
    folded = re.sub(r"\s+", " ", text).strip().casefold()
    return "K-" + hashlib.sha256(folded.encode("utf-8")).hexdigest()[:16]


def with_text_keys(path):
    """build_store inserts passages with five columns. When the store has the text_key column
    of ST22, fill it as build_passages will (SE8), so that a key read from the store and a key
    made from the passage's text are the same key."""
    with closing(sqlite3.connect(path)) as db, db:
        if "text_key" in [column[1] for column in db.execute("PRAGMA table_info(passage)")]:
            passages = db.execute(
                """SELECT passage.passage_id, block.text, passage.start, passage.end
                FROM passage
                JOIN block ON block.accession = passage.accession AND block.ordinal = passage.block"""
            ).fetchall()
            for identity, text, start, end in passages:
                db.execute("UPDATE passage SET text_key = ? WHERE passage_id = ?",
                           (text_key(text[start:end]), identity))
    return path


def drop_text_key_column(path):
    """Make the store one from before ST22: passage has no text_key column and no index on it."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP INDEX IF EXISTS passage_by_key")
        if "text_key" in [column[1] for column in db.execute("PRAGMA table_info(passage)")]:
            db.execute("ALTER TABLE passage DROP COLUMN text_key")
    return path


def set_text_keys(path, keys):
    """Give passages the stored keys of {passage_id: key or None}. F23 is about the column,
    so a store without it (before ST22) fails the test that calls this."""
    with closing(sqlite3.connect(path)) as db, db:
        if "text_key" not in [column[1] for column in db.execute("PRAGMA table_info(passage)")]:
            raise AssertionError("the store has no passage.text_key column (ST22)")
        for identity, key in keys.items():
            changed = db.execute("UPDATE passage SET text_key = ? WHERE passage_id = ?", (key, identity))
            if changed.rowcount != 1:
                raise AssertionError(f"no such passage: {identity}")


class Untouchable(dict):
    """An entry that may be handed over but not read: any look at it fails the test."""

    def _refuse(self, *arguments, **named):
        raise AssertionError("the entry was looked at")

    __getitem__ = __contains__ = __iter__ = __len__ = _refuse
    get = keys = values = items = _refuse


def result_rows(*passages):
    """A row's "results" (SC11) for these passages of RRR, in this order."""
    return [{"rank": rank, "passage_id": identity, "accession": ACCESSION_OF[identity],
             "filed": FILED[ACCESSION_OF[identity]]}
            for rank, identity in enumerate(passages, start=1)]


def item(db, identity, repeats=False):
    """An item as search_text returns it, for a passage of the store."""
    accession, block, start, end, text, ticker, form, filed = db.execute(
        """SELECT passage.accession, passage.block, passage.start, passage.end, block.text,
                  filing.ticker, filing.form, filing.filed
        FROM passage
        JOIN block ON block.accession = passage.accession AND block.ordinal = passage.block
        JOIN filing ON filing.accession = passage.accession
        WHERE passage.passage_id = ?""",
        (identity,),
    ).fetchone()
    made = {"kind": "evidence", "handle": f"S-{accession}/{block}@{start}-{end}",
            "text": text[start:end], "ticker": ticker, "accession": accession, "form": form,
            "filed": filed, "passage_id": identity}
    if repeats:
        made["repeats"] = {"filings": 2, "first_filed": "2024-02-10", "last_filed": "2025-02-10",
                           "same_as_previous": False}
    return made


class FakeSearch:
    """Stands in for search.search_text, with the signature of B8. It records each call's
    arguments, db left out, and returns the items of the passages that answer(call) names,
    cut to k as the real one cuts. Under a collapse its items carry "repeats", as real ones may."""

    def __init__(self, answer=None):
        self.answer = answer if answer is not None else (lambda call: [])
        self.calls = []

    def __call__(self, db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                 drop_names=False, period=None, period_window=50, depth=100,
                 collapse="none", keep="latest", near_share=0.6,
                 index=None, embedder=None, vector_query=None, rrf_k=10):
        call = {"query": query, "tickers": tickers, "forms": forms, "k": k,
                "snippet_chars": snippet_chars, "mode": mode, "drop_names": drop_names,
                "period": period, "period_window": period_window, "depth": depth,
                "collapse": collapse, "keep": keep, "near_share": near_share, "index": index,
                "embedder": embedder, "vector_query": vector_query, "rrf_k": rrf_k}
        self.calls.append(call)
        return [item(db, identity, repeats=collapse != "none") for identity in self.answer(call)][:k]


# The arguments SC11 does not name: the search is made with their defaults.
UNNAMED_DEFAULTS = {"snippet_chars": 300, "period_window": 50, "depth": 100, "keep": "latest",
                    "near_share": 0.6, "index": None, "embedder": None, "vector_query": None,
                    "rrf_k": 10}


def entry(entry_id, question, *intervals, tickers=("RRR",), style=None, topic=None, passage=None,
          matches=None):
    """A gold entry. Each interval is (accession, block, start, end). With matches, every
    interval carries "match"; without, none does."""
    gold = [{"accession": accession, "block": block, "start": start, "end": end}
            for accession, block, start, end in intervals]
    if matches is not None:
        for interval, match in zip(gold, matches, strict=True):
            interval["match"] = match
    made = {"id": entry_id, "question": question, "tickers": list(tickers), "gold": gold}
    for key, value in (("style", style), ("topic", topic), ("passage_id", passage)):
        if value is not None:
            made[key] = value
    return made


def measure(hits, of):
    return {"hits": hits, "of": of, "rate": hits / of}


def gold_measure(hits, of, passages):
    """Ruling 19 of design-v1-s1b.md: beside the rate, the distinct passage_ids behind it."""
    return {"hits": hits, "of": of, "rate": hits / of, "passages": passages}


class S2TestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)

    def opened(self, path):
        db = store.open_store(path)   # read-only: the scorer must not write
        self.addCleanup(db.close)
        return db

    def s2_path(self):
        path = self.folder / "s2.sqlite"
        if not path.exists():
            with_text_keys(build_store(path, S2_FILINGS))
        return path

    def s2_db(self):
        return self.opened(self.s2_path())

    def scorer_path(self):
        path = self.folder / "store.sqlite"
        if not path.exists():
            with_text_keys(scorer_store(self.folder))
        return path

    def scorer_db(self):
        return self.opened(self.scorer_path())

    def replaced_search(self, answer=None):
        fake = FakeSearch(answer)
        patcher = mock.patch.object(search, "search_text", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake


class VariantsTests(unittest.TestCase):
    """SC10."""

    def test_variants_is_a_dict_of_exactly_the_twelve_option_sets(self):
        variants = use("VARIANTS")
        self.assertIs(type(variants), dict)
        self.assertEqual(len(variants), 12)
        assert_matches(self, variants, EXPECTED_VARIANTS, "VARIANTS")

    def test_a_plus_means_exact_collapse_names_and_period_together(self):
        # B9. "+near" is the same with the near collapse; the mode is the name's first word.
        variants = use("VARIANTS")
        for name, options in variants.items():
            with self.subTest(variant=name):
                if "+" in name:
                    rest = {key: value for key, value in options.items() if key != "mode"}
                    collapse = "near" if name.endswith("+near") else "exact"
                    self.assertEqual(rest, {"collapse": collapse, "drop_names": True, "period": True})
                mode = name.split("+")[0] if name.split("+")[0] in ("vector", "hybrid") else None
                self.assertEqual(options.get("mode"), mode)

    def test_the_option_sets_can_be_written_as_json(self):
        self.assertEqual(json.loads(json.dumps(use("VARIANTS"))), EXPECTED_VARIANTS)


NICKEL_QUESTION = "Where is nickel hedges discussed?"    # nickel, hedges, discussed
NICKEL_FIRST_P = passage_id(A_Q0, 1, 0, 44)
NICKEL_REST_P = passage_id(A_Q0, 1, 44, 92)
NICKEL_ROW = {"id": "G1", "gold": 1, "found": {"1": 0, "2": 1}, "hit": {"1": False, "2": True}}


class ScoreGoldOptionsTests(S2TestCase):
    """SC11."""

    def test_options_left_out_gives_the_four_keys_of_today(self):
        """DELIBERATE PIN: passes today. The row without options is SC7's, with no new key."""
        db = self.scorer_db()
        row = use("score_gold")(db, entry("G1", NICKEL_QUESTION, (A_Q0, 1, 50, 60), tickers=("AAA",)),
                                ks=(1, 2), aliases={})
        assert_matches(self, row, NICKEL_ROW)

    def test_options_none_is_the_result_of_today_exactly(self):
        db = self.scorer_db()
        score_gold = use("score_gold")
        for question in (NICKEL_QUESTION, "Where is nickel hedges discussed in the first quarter of 2024?"):
            with self.subTest(question=question):
                gold = entry("G1", question, (A_Q0, 1, 50, 60), tickers=("AAA",))
                row = score_gold(db, gold, ks=(1, 2), aliases={}, options=None)
                # No "period" key either, although the second question names a period.
                assert_matches(self, row, NICKEL_ROW)
                assert_matches(self, row, score_gold(db, gold, ks=(1, 2), aliases={}))

    def test_options_none_searches_as_today(self):
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        gold = entry("G1", Q_2024_Q1, (F1, 0, 0, 10))
        row = use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=None)
        assert_matches(self, row, {"id": "G1", "gold": 1, "found": {"1": 1, "2": 1},
                                   "hit": {"1": True, "2": True}})
        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        self.assertEqual((call["mode"], call["drop_names"], call["collapse"], call["period"]),
                         ("any", False, "none", None))

    def test_options_is_the_fifth_positional_argument(self):
        db = self.s2_db()
        self.replaced_search(lambda call: [Z1])
        row = use("score_gold")(db, entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10)), (1, 2), {}, {})
        self.assertEqual(set(row), OPTION_ROW_KEYS)

    def test_an_empty_dict_gives_the_row_of_today_and_three_more_keys(self):
        # The real search. Under {} it is the any-word search of SC7: for the nickel question
        # the two passages of A_Q0's block 1, [0, 44) and then [44, 92).
        db = self.scorer_db()
        gold = entry("G1", NICKEL_QUESTION, (A_Q0, 1, 50, 60), tickers=("AAA",))
        row = use("score_gold")(db, gold, ks=(1, 2), aliases={}, options={})
        assert_matches(self, row, dict(
            NICKEL_ROW,
            period=None,
            results=[
                {"rank": 1, "passage_id": NICKEL_FIRST_P, "accession": A_Q0, "filed": "2025-08-10"},
                {"rank": 2, "passage_id": NICKEL_REST_P, "accession": A_Q0, "filed": "2025-08-10"},
            ],
            primary_filing_hit={"1": True, "2": True},
        ))
        json.dumps(row)

    def test_the_default_ks_name_the_keys_of_the_primary_filing_hit(self):
        db = self.scorer_db()
        gold = entry("G1", NICKEL_QUESTION, (A_Q0, 1, 50, 60), tickers=("AAA",))
        row = use("score_gold")(db, gold, aliases={}, options={})
        assert_matches(self, row["primary_filing_hit"], {"5": True, "10": True})
        assert_matches(self, row["found"], {"5": 1, "10": 1})
        self.assertEqual([result["rank"] for result in row["results"]], [1, 2])

    def test_the_search_made_for_each_option(self):
        db = self.s2_db()
        keywords = " ".join(use("keywords")(Q_2024_Q1))
        self.assertEqual(keywords, "zinc supply contracts rrr renew first")
        cases = [
            ({}, ("any", False, "none", None)),
            ({"collapse": "exact"}, ("any", False, "exact", None)),
            ({"collapse": "near"}, ("any", False, "near", None)),
            ({"drop_names": True}, ("any", True, "none", None)),
            ({"period": True}, ("any", False, "none", "2024-Q1")),
            ({"period": False}, ("any", False, "none", None)),
            ({"mode": "all"}, ("all", False, "none", None)),
            ({"mode": "any", "collapse": "near", "drop_names": True, "period": True},
             ("any", True, "near", "2024-Q1")),
            ({"collapse": "exact", "drop_names": True, "period": True}, ("any", True, "exact", "2024-Q1")),
        ]
        for options, (mode, drop_names, collapse, period) in cases:
            with self.subTest(options=options):
                fake = self.replaced_search(lambda call: [Z1])
                given = dict(options)
                use("score_gold")(db, entry("G1", Q_2024_Q1, (F1, 0, 0, 10)), ks=(2, 7, 3), aliases={},
                                  options=given)
                self.assertEqual(given, options, "the options were changed")
                self.assertEqual(len(fake.calls), 1)
                call = fake.calls[0]
                # The query is the question's keywords, not the question.
                self.assertEqual(call["query"], keywords)
                self.assertEqual(list(call["tickers"]), ["RRR"])
                self.assertIsNone(call["forms"])
                self.assertEqual(call["k"], 7)
                self.assertEqual(call["mode"], mode)
                self.assertIs(call["drop_names"], drop_names)
                self.assertEqual(call["collapse"], collapse)
                self.assertEqual(call["period"], period)
                self.assertEqual({name: call[name] for name in UNNAMED_DEFAULTS}, UNNAMED_DEFAULTS)

    def test_every_keyword_variant_of_sc10_is_passed_on_as_sc11_says(self):
        db = self.s2_db()
        for name in KEYWORD_VARIANTS:
            options = EXPECTED_VARIANTS[name]
            with self.subTest(variant=name):
                fake = self.replaced_search()
                use("score_gold")(db, entry("G1", Q_2025_05, (F1, 1, 0, 10)), ks=(1, 2), aliases={},
                                  options=dict(options))
                call = fake.calls[0]
                self.assertEqual(
                    (call["mode"], call["drop_names"], call["collapse"], call["period"]),
                    ("any", options.get("drop_names", False), options.get("collapse", "none"),
                     "2025-05" if options.get("period") else None),
                )

    def test_the_period_passed_on_is_read_from_the_question_as_it_stands(self):
        # The keywords have no year (words of digits are dropped) and no "quarter" (a stop
        # word), so a period read from the query would be None every time.
        db = self.s2_db()
        expected = {Q_2024_Q1: "2024-Q1", Q_2025_05: "2025-05", Q_FROM_2023_03: "from-2023-03",
                    Q_2024_EARLY: "2024-early", Q_FY2026_Q3: "FY2026-Q3", Q_NO_PERIOD: None,
                    "What are the main risks?": None}
        for question, period in expected.items():
            with self.subTest(question=question):
                fake = self.replaced_search()
                row = use("score_gold")(db, entry("G1", question, (F1, 0, 0, 10)), ks=(1, 2), aliases={},
                                        options={"period": True})
                self.assertEqual(fake.calls[0]["period"], period)
                self.assertEqual(row["period"], period)

    def test_the_row_carries_the_period_whatever_the_options(self):
        db = self.s2_db()
        for options in ({}, {"collapse": "exact"}, {"drop_names": True}, {"period": False}, {"period": True}):
            with self.subTest(options=options):
                fake = self.replaced_search()
                gold = entry("G1", Q_FROM_2023_03, (F1, 0, 0, 10))
                row = use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=options)
                self.assertEqual(row["period"], "from-2023-03")
                self.assertEqual(fake.calls[0]["period"], "from-2023-03" if options.get("period") else None)
                none = use("score_gold")(db, dict(gold, question=Q_NO_PERIOD), ks=(1, 2), aliases={},
                                         options=options)
                self.assertIn("period", none)
                self.assertIsNone(none["period"])

    def test_results_are_the_items_returned_with_exactly_four_keys(self):
        db = self.s2_db()
        self.replaced_search(lambda call: [Z2, LEAD_P, NB, Z1])
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10), (F2, 0, 0, 10))
        for options in ({}, {"collapse": "exact"}):     # under a collapse the items carry "repeats"
            with self.subTest(options=options):
                row = use("score_gold")(db, gold, ks=(1, 3), aliases={}, options=options)
                # Cut to the largest k by the search: Z1, the fourth, is not among them.
                assert_matches(self, row, {
                    "id": "G1", "gold": 2, "found": {"1": 1, "3": 1}, "hit": {"1": True, "3": True},
                    "period": None,
                    "results": [
                        {"rank": 1, "passage_id": Z2, "accession": F2, "filed": "2025-02-10"},
                        {"rank": 2, "passage_id": LEAD_P, "accession": F1, "filed": "2024-02-10"},
                        {"rank": 3, "passage_id": NB, "accession": F3, "filed": "2025-05-10"},
                    ],
                    "primary_filing_hit": {"1": False, "3": True},
                })

    def test_found_and_hit_are_counted_on_the_items_the_search_returned(self):
        db = self.s2_db()
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10), (F2, 0, 0, 10), (F3, 3, 0, 5))
        lists = {"none": [LEAD_P, Z1, Z2], "exact": [COBALT_P, LEAD_P, Z2]}
        self.replaced_search(lambda call: lists[call["collapse"]])
        plain = use("score_gold")(db, gold, ks=(1, 2, 3), aliases={}, options={})
        assert_matches(self, plain["found"], {"1": 0, "2": 1, "3": 2})
        assert_matches(self, plain["hit"], {"1": False, "2": True, "3": True})
        self.assertEqual(plain["results"], result_rows(LEAD_P, Z1, Z2))
        collapsed = use("score_gold")(db, gold, ks=(1, 2, 3), aliases={}, options={"collapse": "exact"})
        assert_matches(self, collapsed["found"], {"1": 1, "2": 1, "3": 2})
        assert_matches(self, collapsed["hit"], {"1": True, "2": True, "3": True})
        self.assertEqual(collapsed["results"], result_rows(COBALT_P, LEAD_P, Z2))

    def test_found_counts_gold_intervals_not_results(self):
        # SC7's count, kept by SC11. One passage, the first of F2's cut block, overlaps two
        # of the three intervals; the block's second passage overlaps the third.
        db = self.s2_db()
        gold = entry("G1", Q_NO_PERIOD, (F2, 2, 0, 5), (F2, 2, 10, 20), (F2, 2, TIN_CUT + 5, TIN_CUT + 9))
        self.replaced_search(lambda call: [T2_FIRST, T2_REST, HEDGE_P])
        row = use("score_gold")(db, gold, ks=(1, 2, 3), aliases={}, options={})
        assert_matches(self, row["found"], {"1": 2, "2": 3, "3": 3})
        assert_matches(self, row["hit"], {"1": True, "2": True, "3": True})
        self.assertEqual(row["gold"], 3)
        # Two results in one interval are one interval found.
        self.replaced_search(lambda call: [Z1, Z1_TWIN, LEAD_P])
        twice = entry("G2", Q_NO_PERIOD, (F1, 0, 0, 10), (F1, 4, 0, 10))
        row = use("score_gold")(db, twice, ks=(1, 2, 3), aliases={}, options={})
        assert_matches(self, row["found"], {"1": 1, "2": 1, "3": 2})

    def test_no_item_gives_empty_results_and_no_hit(self):
        db = self.s2_db()
        self.replaced_search()
        row = use("score_gold")(db, entry("G4", Q_2024_EARLY, (F1, 0, 0, 10)), ks=(1, 2), aliases={},
                                options={"period": True})
        assert_matches(self, row, {
            "id": "G4", "gold": 1, "found": {"1": 0, "2": 0}, "hit": {"1": False, "2": False},
            "period": "2024-early", "results": [], "primary_filing_hit": {"1": False, "2": False},
        })

    def test_with_no_interval_marked_the_primary_filing_is_the_first_intervals(self):
        db = self.s2_db()
        self.replaced_search(lambda call: [LEAD_P, HEDGE_P, COBALT_P])   # F1, F2, F3
        intervals = ((F2, 0, 0, 10), (F1, 0, 0, 10), (F3, 0, 0, 10))
        row = use("score_gold")(db, entry("G1", Q_NO_PERIOD, *intervals), ks=(1, 2, 3), aliases={},
                                options={})
        assert_matches(self, row["primary_filing_hit"], {"1": False, "2": True, "3": True})
        # Marked, but none of them "primary": still the first interval's filing.
        marked = entry("G1", Q_NO_PERIOD, *intervals, matches=("same_fact", "same_fact", "verbatim"))
        row = use("score_gold")(db, marked, ks=(1, 2, 3), aliases={}, options={})
        assert_matches(self, row["primary_filing_hit"], {"1": False, "2": True, "3": True})

    def test_the_primary_filing_is_that_of_the_first_interval_marked_primary(self):
        db = self.s2_db()
        self.replaced_search(lambda call: [HEDGE_P, COBALT_P, LEAD_P])   # F2, F3, F1
        intervals = ((F2, 0, 0, 10), (F1, 0, 0, 10), (F3, 0, 0, 10))
        cases = {
            ("same_fact", "primary", "primary"): {"1": False, "2": False, "3": True},     # F1
            ("same_fact", "same_fact", "primary"): {"1": False, "2": True, "3": True},    # F3
            ("primary", "same_fact", "primary"): {"1": True, "2": True, "3": True},       # F2
        }
        for matches, expected in cases.items():
            with self.subTest(matches=matches):
                gold = entry("G1", Q_NO_PERIOD, *intervals, matches=matches)
                row = use("score_gold")(db, gold, ks=(1, 2, 3), aliases={}, options={})
                assert_matches(self, row["primary_filing_hit"], expected)

    def test_the_primary_filing_hit_is_by_accession_and_the_gold_hit_by_overlap(self):
        db = self.s2_db()
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10), (F2, 0, 0, 10), matches=("primary", "same_fact"))
        # Another passage of the primary filing: the filing is hit, the gold text is not.
        self.replaced_search(lambda call: [LEAD_P])
        row = use("score_gold")(db, gold, ks=(1, 2), aliases={}, options={})
        assert_matches(self, row["found"], {"1": 0, "2": 0})
        assert_matches(self, row["hit"], {"1": False, "2": False})
        assert_matches(self, row["primary_filing_hit"], {"1": True, "2": True})
        # The same fact in another filing: the gold text is hit, the primary filing is not.
        self.replaced_search(lambda call: [Z2, COBALT_P])
        row = use("score_gold")(db, gold, ks=(1, 2), aliases={}, options={})
        assert_matches(self, row["found"], {"1": 1, "2": 1})
        assert_matches(self, row["hit"], {"1": True, "2": True})
        assert_matches(self, row["primary_filing_hit"], {"1": False, "2": False})

    def test_the_tickers_searched_are_the_resolved_ones(self):
        db = self.scorer_db()
        gold = entry("G1", "Advertising risks?", (G_K1, 0, 0, 11), tickers=("GOOG", "ZZZ", "AAA"))
        fake = self.replaced_search()
        use("score_gold")(db, gold, ks=(1, 2), aliases={"GOOG": "GOOGL"}, options={})
        self.assertEqual(list(fake.calls[0]["tickers"]), ["GOOGL", "AAA"])
        fake = self.replaced_search()
        use("score_gold")(db, gold, ks=(1, 2), options={})      # aliases left out: no aliases
        self.assertEqual(list(fake.calls[0]["tickers"]), ["AAA"])

    def test_a_vector_or_hybrid_mode_needs_an_index(self):
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10))
        for name in VECTOR_VARIANTS:
            with self.subTest(variant=name):
                with self.assertRaises(ValueError) as caught:
                    use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=dict(EXPECTED_VARIANTS[name]))
                self.assertEqual(str(caught.exception), "variant needs an index")
                self.assertEqual(fake.calls, [], "F30: refused before any search")

    def test_a_mode_without_an_index_is_refused_before_the_entry_is_looked_at(self):
        # F30. An entry with no gold interval would raise "no gold interval: G9" if it were
        # read first; an entry that cannot be read at all would fail the test.
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        entries = {"no gold interval": entry("G9", Q_NO_PERIOD),
                   "unreadable": Untouchable(entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10)))}
        for name in VECTOR_VARIANTS:
            for kind, gold in entries.items():
                with self.subTest(variant=name, entry=kind):
                    with self.assertRaises(ValueError) as caught:
                        use("score_gold")(db, gold, ks=(1, 2), aliases={},
                                          options=dict(EXPECTED_VARIANTS[name]))
                    self.assertEqual(str(caught.exception), "variant needs an index")
                    self.assertEqual(fake.calls, [])

    def test_an_unknown_option_key_raises_value_error_naming_it(self):
        # F30. The keys are those of SC11: mode, collapse, drop_names, period.
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10))
        cases = (({"colapse": "exact"}, "colapse"), ({"collapse": "exact", "Period": True}, "Period"),
                 ({"names": True}, "names"), ({"drop_names": True, "k": 3}, "k"))
        for options, key in cases:
            with self.subTest(options=options):
                given = dict(options)
                with self.assertRaises(ValueError) as caught:
                    use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=given)
                self.assertEqual(str(caught.exception), f"unknown option: {key}")
                self.assertEqual(given, options, "the options were changed")
                self.assertEqual(fake.calls, [], "F63: refused before any search")

    def test_of_several_unknown_keys_the_first_in_sorted_order_is_named(self):
        # F63. Whatever the order the keys were given in.
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        gold = entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10))
        cases = (({"zeta": 1, "alpha": 2}, "alpha"), ({"alpha": 2, "zeta": 1}, "alpha"),
                 ({"names": True, "collapse": "exact", "k": 3, "depth": 7}, "depth"),
                 ({"window": 1, "period": True, "keep": "latest", "near": 0.5}, "keep"))
        for options, key in cases:
            with self.subTest(options=options):
                with self.assertRaises(ValueError) as caught:
                    use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=dict(options))
                self.assertEqual(str(caught.exception), f"unknown option: {key}")
                self.assertEqual(fake.calls, [])

    def test_an_unknown_option_key_is_refused_before_the_index_refusal(self):
        # F63. A vector or hybrid mode with no index and an unknown key: the key is reported.
        # The mode is refused before the entry is looked at (F30) and the key before the mode,
        # so the entry is not read here either.
        db = self.s2_db()
        fake = self.replaced_search(lambda call: [Z1])
        entries = {"plain": entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10)),
                   "unreadable": Untouchable(entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10)))}
        cases = (({"mode": "vector", "zeta": 1}, "zeta"), ({"zeta": 1, "mode": "hybrid"}, "zeta"),
                 ({"mode": "hybrid", "collapse": "near", "window": 5, "depth": 7}, "depth"),
                 (dict(EXPECTED_VARIANTS["vector+"], names=True), "names"))
        for options, key in cases:
            for kind, gold in entries.items():
                with self.subTest(options=options, entry=kind):
                    with self.assertRaises(ValueError) as caught:
                        use("score_gold")(db, gold, ks=(1, 2), aliases={}, options=dict(options))
                    self.assertEqual(str(caught.exception), f"unknown option: {key}")
                    self.assertEqual(fake.calls, [])

    def test_an_entry_with_no_gold_interval_still_raises(self):
        db = self.s2_db()
        self.replaced_search()
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(db, entry("G9", Q_NO_PERIOD), ks=(1, 2), aliases={}, options={})
        self.assertEqual(str(caught.exception), "no gold interval: G9")


NOTHING = {"distinct": 0, "repeat": False, "near": False}


class RepetitionTests(S2TestCase):
    """SC12."""

    def measured(self, *passages, **arguments):
        if not hasattr(self, "db"):
            self.db = self.s2_db()
        return use("repetition")(self.db, result_rows(*passages), **arguments)

    def test_signature(self):
        parameters = inspect.signature(use("repetition")).parameters
        self.assertEqual(list(parameters), ["db", "results", "k"])
        self.assertEqual(parameters["k"].default, 5)

    def test_an_empty_list(self):
        assert_matches(self, self.measured(), NOTHING)
        assert_matches(self, self.measured(k=1), NOTHING)

    def test_one_result(self):
        assert_matches(self, self.measured(Z1), {"distinct": 1, "repeat": False, "near": False})

    def test_the_same_text_from_two_filings_is_a_repeat(self):
        # ZINC and ZINC_COPY differ in case and spacing only: one text key. Every shingle is
        # shared too, so the two are also near.
        assert_matches(self, self.measured(Z1, Z2), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(Z2, Z1), {"distinct": 1, "repeat": True, "near": True})

    def test_the_same_text_twice_in_one_filing_is_not_a_repeat(self):
        assert_matches(self, self.measured(Z1, Z1_TWIN), {"distinct": 1, "repeat": False, "near": False})

    def test_a_share_of_exactly_six_tenths_between_two_filings_is_near(self):
        assert_matches(self, self.measured(NA, NB), {"distinct": 2, "repeat": False, "near": True})
        assert_matches(self, self.measured(NB, NA), {"distinct": 2, "repeat": False, "near": True})

    def test_a_share_just_under_six_tenths_is_not_near(self):
        assert_matches(self, self.measured(LA, LB), {"distinct": 2, "repeat": False, "near": False})

    def test_near_texts_in_one_filing_are_not_near(self):
        assert_matches(self, self.measured(NA, NB_SAME), {"distinct": 2, "repeat": False, "near": False})

    def test_the_text_is_the_passages_slice_of_its_block(self):
        # F2's block 2 is cut in two. Its first passage is TIN_FIRST, which is all of F3's
        # block 2; the whole block is not.
        assert_matches(self, self.measured(T2_FIRST, T3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(T2_REST, T3), {"distinct": 2, "repeat": False, "near": False})

    def test_any_two_results_count_not_only_neighbours(self):
        assert_matches(self, self.measured(Z1, LEAD_P, Z2), {"distinct": 2, "repeat": True, "near": True})
        assert_matches(self, self.measured(NA, LEAD_P, HEDGE_P, NB), {"distinct": 4, "repeat": False, "near": True})

    def test_distinct_counts_text_keys(self):
        assert_matches(self, self.measured(Z1, Z1_TWIN, Z2, NA), {"distinct": 2, "repeat": True, "near": True})
        assert_matches(self, self.measured(LEAD_P, HEDGE_P, COBALT_P, LA, LB),
                       {"distinct": 5, "repeat": False, "near": False})

    def test_only_the_first_k_results_are_measured_and_k_defaults_to_five(self):
        sixth = (Z1, LEAD_P, HEDGE_P, COBALT_P, NA, Z2)      # the copy is the sixth
        assert_matches(self, self.measured(*sixth), {"distinct": 5, "repeat": False, "near": False})
        assert_matches(self, self.measured(*sixth, k=5), {"distinct": 5, "repeat": False, "near": False})
        assert_matches(self, self.measured(*sixth, k=6), {"distinct": 5, "repeat": True, "near": True})
        fifth = (Z1, LEAD_P, HEDGE_P, COBALT_P, Z2, NA)      # the copy is the fifth
        assert_matches(self, self.measured(*fifth), {"distinct": 4, "repeat": True, "near": True})
        assert_matches(self, self.measured(*fifth, k=4), {"distinct": 4, "repeat": False, "near": False})
        assert_matches(self, self.measured(*fifth, k=1), {"distinct": 1, "repeat": False, "near": False})

    def test_near_is_looked_for_in_the_first_k_only(self):
        sixth = (NA, LEAD_P, HEDGE_P, COBALT_P, Z1, NB)
        assert_matches(self, self.measured(*sixth), {"distinct": 5, "repeat": False, "near": False})
        assert_matches(self, self.measured(*sixth, k=6), {"distinct": 6, "repeat": False, "near": True})

    def test_a_null_key_is_computed_from_the_passages_text(self):
        # F23. The key of a passage whose text_key is NULL is made from its text (SE7).
        path = self.s2_path()
        set_text_keys(path, {Z2: None, LEAD_P: None, HEDGE_P: None, T3: None, T2_REST: None})
        # One keyed and one not, the same text in two filings.
        assert_matches(self, self.measured(Z1, Z2), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(T2_FIRST, T3), {"distinct": 1, "repeat": True, "near": True})
        # Two without a key and with different texts are not the same text.
        assert_matches(self, self.measured(LEAD_P, HEDGE_P), {"distinct": 2, "repeat": False, "near": False})
        assert_matches(self, self.measured(LEAD_P, HEDGE_P, T2_REST, T3),
                       {"distinct": 4, "repeat": False, "near": False})

    def test_with_every_key_null_the_counts_are_those_of_the_texts(self):
        # F23, on a store whose passages were inserted without keys, as build_store leaves them.
        path = self.s2_path()
        set_text_keys(path, dict.fromkeys(ACCESSION_OF.keys() - {MISSING}))
        assert_matches(self, self.measured(Z1, Z1_TWIN, Z2, NA), {"distinct": 2, "repeat": True, "near": True})
        assert_matches(self, self.measured(LEAD_P, HEDGE_P, COBALT_P, LA, LB),
                       {"distinct": 5, "repeat": False, "near": False})
        # The text a key is made from is the passage's slice, not its whole block.
        assert_matches(self, self.measured(T2_FIRST, T3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(T2_REST, T3), {"distinct": 2, "repeat": False, "near": False})

    def test_a_stored_key_is_read_and_not_made_again(self):
        # F23. Keys that the texts would not give, so that reading and computing differ.
        path = self.s2_path()
        set_text_keys(path, {LEAD_P: "K-0123456789abcdef", HEDGE_P: "K-0123456789abcdef",
                             Z2: "K-fedcba9876543210"})
        # Different texts in two filings under one stored key: one text, and a repeat.
        # F32 and F62: a repeat is near, although these two share no shingle.
        assert_matches(self, self.measured(LEAD_P, HEDGE_P), {"distinct": 1, "repeat": True, "near": True})
        # The same text under two stored keys: two texts, no repeat. Near is by the texts.
        assert_matches(self, self.measured(Z1, Z2), {"distinct": 2, "repeat": False, "near": True})
        assert_matches(self, self.measured(Z1, Z2, LEAD_P, HEDGE_P, COBALT_P),
                       {"distinct": 4, "repeat": True, "near": True})

    def test_a_passage_id_that_is_not_in_the_store_is_skipped(self):
        # F24. The results before and after it are still measured.
        assert_matches(self, self.measured(MISSING), NOTHING)
        assert_matches(self, self.measured(LEAD_P, MISSING), {"distinct": 1, "repeat": False, "near": False})
        assert_matches(self, self.measured(Z1, MISSING, Z2), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(MISSING, NA, MISSING, NB, LEAD_P),
                       {"distinct": 3, "repeat": False, "near": True})

    def test_the_first_k_are_taken_before_an_unknown_id_is_skipped(self):
        # F61. A result beyond the first k does not move up into the place of a skipped one.
        nothing_alike = {"distinct": 1, "repeat": False, "near": False}
        assert_matches(self, self.measured(Z1, MISSING, Z2, k=2), nothing_alike)
        assert_matches(self, self.measured(Z1, MISSING, Z2, k=3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(MISSING, MISSING, Z1, Z2, k=3), nothing_alike)
        assert_matches(self, self.measured(MISSING, Z1, k=1), NOTHING)
        assert_matches(self, self.measured(NA, MISSING, NB, k=2), nothing_alike)
        # The default k: the first five hold four passages of the store, and the copy of ZINC
        # is the sixth result.
        sixth = (MISSING, Z1, LEAD_P, HEDGE_P, COBALT_P, Z2)
        assert_matches(self, self.measured(*sixth), {"distinct": 4, "repeat": False, "near": False})
        assert_matches(self, self.measured(*sixth, k=6), {"distinct": 4, "repeat": True, "near": True})

    def test_a_store_with_no_text_key_column_is_measured_by_its_texts(self):
        # F65. A store from before ST22: every key is made from the passage's text (SE7).
        path = drop_text_key_column(self.s2_path())
        self.db = self.opened(path)
        self.assertNotIn("text_key", [column[1] for column in self.db.execute("PRAGMA table_info(passage)")])
        assert_matches(self, self.measured(Z1, Z1_TWIN, Z2, NA), {"distinct": 2, "repeat": True, "near": True})
        assert_matches(self, self.measured(LEAD_P, HEDGE_P, COBALT_P, LA, LB),
                       {"distinct": 5, "repeat": False, "near": False})
        assert_matches(self, self.measured(NA, NB), {"distinct": 2, "repeat": False, "near": True})
        # The text a key is made from is the passage's slice, not its whole block.
        assert_matches(self, self.measured(T2_FIRST, T3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(T2_REST, T3), {"distinct": 2, "repeat": False, "near": False})
        # F62 holds here too: a repeat with no shingle shared is near.
        assert_matches(self, self.measured(RULE_1, RULE_3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(Z1, MISSING, Z2), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(), NOTHING)

    def test_an_exact_repeat_is_near_even_when_the_texts_share_no_shingle(self):
        # F32 and F62. RULE has no word, so its shingle_share with anything is 0.0 (SE15); its
        # copy in another filing is a repeat all the same, and near is true whenever repeat is.
        assert_matches(self, self.measured(RULE_1, RULE_3), {"distinct": 1, "repeat": True, "near": True})
        assert_matches(self, self.measured(LEAD_P, RULE_3, HEDGE_P, RULE_1),
                       {"distinct": 3, "repeat": True, "near": True})
        # Two different texts with no word are neither.
        assert_matches(self, self.measured(RULE_1, DASHES_2), {"distinct": 2, "repeat": False, "near": False})

    def test_k_is_the_third_positional_argument(self):
        db = self.s2_db()
        assert_matches(self, use("repetition")(db, result_rows(Z1, LEAD_P, Z2), 2),
                       {"distinct": 2, "repeat": False, "near": False})
        assert_matches(self, use("repetition")(db, result_rows(Z1, LEAD_P, Z2), 3),
                       {"distinct": 2, "repeat": True, "near": True})

    def test_it_measures_the_results_of_a_scored_row(self):
        db = self.s2_db()
        self.replaced_search(lambda call: [NA, Z1, NB, Z2])
        row = use("score_gold")(db, entry("G1", Q_NO_PERIOD, (F1, 0, 0, 10)), ks=(1, 4), aliases={},
                                options={})
        assert_matches(self, use("repetition")(db, row["results"]),
                       {"distinct": 3, "repeat": True, "near": True})
        assert_matches(self, use("repetition")(db, row["results"], k=2),
                       {"distinct": 2, "repeat": False, "near": False})


CONTROL = [{"id": "Q090", "category": "control", "period": "latest", "companies": [],
            "question": "Which company will have the best stock next year?"}]

# The gold file of the replaced-search runs. PZ is ZINC (its primary filing F1, the same fact
# in F2), PC is NEAR_A in F1, PL is LEAD in F1, PH is HEDGE in F2.
PZ = ((F1, 0, 0, 10), (F2, 0, 0, 10))
PC = ((F1, 1, 0, 10),)
PL = ((F1, 4, 0, 10),)
PH = ((F2, 3, 0, 10),)
PRIMARY_FIRST = ("primary", "same_fact")
FAKE_GOLD = [
    entry("L1", Q_2024_Q1, *PZ, style="lexical", topic="supply", passage="PZ", matches=PRIMARY_FIRST),
    entry("L2", Q_2025_05, *PC, style="lexical", topic="output", passage="PC", matches=("primary",)),
    entry("L3", Q_NO_PERIOD, *PL, style="lexical", topic="prices", passage="PL", matches=("primary",)),
    entry("P1", Q_FROM_2023_03, *PZ, style="paraphrase", topic="supply", passage="PZ", matches=PRIMARY_FIRST),
    entry("N0", "What does RRR say about its cadmium plants?", style="no_answer", topic="supply"),
    entry("P2", Q_NO_PERIOD_2, *PC, style="paraphrase", topic="output", passage="PC", matches=("primary",)),
    entry("P3", Q_2024_EARLY, *PH, style="paraphrase", topic="hedges", passage="PH", matches=("primary",)),
    entry("N1", Q_FY2026_Q3, *PZ, style="no_company", topic="supply", passage="PZ", matches=PRIMARY_FIRST),
]
PERIOD_OF = {"L1": "2024-Q1", "L2": "2025-05", "L3": None, "P1": "from-2023-03", "P2": None,
             "P3": "2024-early", "N1": "FY2026-Q3"}
# What the replaced search returns, by entry: as today; under a collapse; with a period.
PLAIN = {"L1": [Z2, Z1, LEAD_P], "L2": [HEDGE_P, COBALT_P, NB], "L3": [LEAD_P], "P1": [Z1, Z2, NA],
         "P2": [NA, NB, COBALT_P], "P3": [COBALT_P], "N1": [LEAD_P, Z1]}
COLLAPSED = dict(PLAIN, L1=[COBALT_P, Z2, HEDGE_P], P1=[Z2, NA, NB], P2=[NA, COBALT_P, HEDGE_P])
WITH_PERIOD = dict(PLAIN, L1=[Z1, Z2, COBALT_P], L2=[LEAD_P, NA, HEDGE_P], P1=[NA, Z1, COBALT_P],
                   P3=[LEAD_P, HEDGE_P], N1=[Z1, LEAD_P])


def scored(entry_id, gold, found, primary, passages):
    """A variant's row at ks (1, 3): found and primary filing hit as (at 1, at 3)."""
    return {"id": entry_id, "gold": gold, "found": {"1": found[0], "3": found[1]},
            "hit": {"1": found[0] >= 1, "3": found[1] >= 1}, "period": PERIOD_OF[entry_id],
            "results": result_rows(*passages),
            "primary_filing_hit": {"1": primary[0], "3": primary[1]}}


def at(first, third):
    return {"1": first, "3": third}


class RunVariantsTests(S2TestCase):
    """SC13."""

    def setUp(self):
        super().setUp()
        self.questions = write_json(self.folder / "questions.json", CONTROL)

    def fake_run(self, variants, gold=FAKE_GOLD, ks=(1, 3), tables=(PLAIN, COLLAPSED, WITH_PERIOD)):
        """run over RRR's store with the search replaced. The list returned for an entry is
        the period table's when a period is passed, else the collapse table's under a
        collapse, else the plain one."""
        plain, collapsed, with_period = tables
        by_query = {" ".join(use("keywords")(item["question"])): item["id"] for item in gold}
        self.assertEqual(len(by_query), len(gold), "two entries have the same keywords")

        def answer(call):
            entry_id = by_query[call["query"]]
            if call["period"] is not None:
                return with_period[entry_id]
            if call["collapse"] != "none":
                return collapsed[entry_id]
            return plain[entry_id]

        store_path = self.s2_path()
        gold_path = write_json(self.folder / "gold.json", gold)
        self.fake = self.replaced_search(answer)
        result = use("run")(store_path, self.questions, gold_path=gold_path, ks=ks, variants=variants)
        return result

    def test_without_variants_the_result_has_the_keys_of_today(self):
        """DELIBERATE PIN: passes today. No "variants" key unless variants are asked for."""
        gold = write_json(self.folder / "gold.json", [entry("G1", NICKEL_QUESTION, (A_Q0, 1, 50, 60),
                                                            tickers=("AAA",))])
        result = use("run")(self.scorer_path(), self.questions, gold_path=gold)
        self.assertEqual(set(result), RESULT_KEYS)

    def test_variants_none_leaves_the_result_as_it_is_today(self):
        store_path = self.scorer_path()
        gold = write_json(self.folder / "gold.json", [
            entry("G1", "Where is nickel hedges discussed in the first quarter of 2024?",
                  (A_Q0, 1, 50, 60), tickers=("AAA",), style="paraphrase", topic="risk", passage="P1"),
        ])
        result = use("run")(store_path, self.questions, gold_path=gold, ks=(1, 2), variants=None)
        self.assertEqual(set(result), RESULT_KEYS)
        assert_matches(self, result["gold"]["rows"], [NICKEL_ROW])
        assert_matches(self, result, use("run")(store_path, self.questions, gold_path=gold, ks=(1, 2)))

    def test_an_unknown_variant_raises_value_error_naming_it(self):
        store_path = self.scorer_path()
        gold = write_json(self.folder / "gold.json", [])
        for variants, name in ((["nope"], "nope"), (["keyword", "keyword-"], "keyword-"),
                               (["Keyword"], "Keyword")):
            with self.subTest(variants=variants):
                with self.assertRaises(ValueError) as caught:
                    use("run")(store_path, self.questions, gold_path=gold, variants=variants)
                self.assertEqual(str(caught.exception), f"unknown variant: {name}")

    def test_an_unknown_name_is_reported_before_a_missing_gold_file(self):
        # F28.
        store_path = self.scorer_path()
        for variants, name in ((["nope"], "nope"), (["keyword", "nope", "period"], "nope"),
                               (["keyword-", "nope"], "keyword-")):
            with self.subTest(variants=variants):
                with self.assertRaises(ValueError) as caught:
                    use("run")(store_path, self.questions, variants=variants)
                self.assertEqual(str(caught.exception), f"unknown variant: {name}")

    def test_both_variant_errors_come_before_any_file_is_read(self):
        # F28. No file named here exists: reading one would raise something else first.
        absent = {name: self.folder / "absent" / name
                  for name in ("store.sqlite", "questions.json", "cases.json", "gold.json", "aliases.json")}
        every = {"cases_path": absent["cases.json"], "gold_path": absent["gold.json"],
                 "aliases_path": absent["aliases.json"]}
        for arguments in ({}, {"gold_path": absent["gold.json"]}, every):
            with self.subTest(error="unknown variant", arguments=sorted(arguments)):
                with self.assertRaises(ValueError) as caught:
                    use("run")(absent["store.sqlite"], absent["questions.json"],
                               variants=["keyword", "nope"], **arguments)
                self.assertEqual(str(caught.exception), "unknown variant: nope")
        for arguments in ({}, {"cases_path": absent["cases.json"], "aliases_path": absent["aliases.json"]}):
            with self.subTest(error="no gold file", arguments=sorted(arguments)):
                with self.assertRaises(ValueError) as caught:
                    use("run")(absent["store.sqlite"], absent["questions.json"],
                               variants=["keyword"], **arguments)
                self.assertEqual(str(caught.exception), "variants need a gold file")

    def test_an_empty_list_of_variants_is_the_same_as_none(self):
        # F27: no "variants" key, and no gold file is asked for.
        store_path = self.scorer_path()
        gold = write_json(self.folder / "gold.json", [
            entry("G1", NICKEL_QUESTION, (A_Q0, 1, 50, 60), tickers=("AAA",), style="paraphrase"),
        ])
        result = use("run")(store_path, self.questions, gold_path=gold, ks=(1, 2), variants=[])
        self.assertEqual(set(result), RESULT_KEYS)
        assert_matches(self, result, use("run")(store_path, self.questions, gold_path=gold, ks=(1, 2)))
        without_gold = use("run")(store_path, self.questions, ks=(1, 2), variants=[])
        self.assertEqual(set(without_gold), RESULT_KEYS)
        assert_matches(self, without_gold, use("run")(store_path, self.questions, ks=(1, 2)))

    def test_a_name_given_twice_is_scored_once_and_the_keys_keep_the_order_given(self):
        # F27. The order asked for is not the alphabet's, nor that of VARIANTS.
        gold = [FAKE_GOLD[0], FAKE_GOLD[2]]          # L1 and L3
        result = self.fake_run(["period", "keyword", "period", "collapse", "keyword"], gold=gold)
        self.assertEqual(list(result["variants"]), ["period", "keyword", "collapse"])
        for name, variant in result["variants"].items():
            assert_matches(self, variant["options"], EXPECTED_VARIANTS[name], name)
        # The first "period" was not overwritten by anything else: L1's list is the period's.
        self.assertEqual(result["variants"]["period"]["gold"]["rows"][0]["results"],
                         result_rows(*WITH_PERIOD["L1"]))
        # Two searches for the gold of today, and two for each of the three variants.
        made = Counter((call["collapse"], call["period"] is not None) for call in self.fake.calls)
        self.assertEqual(made, Counter({("none", False): 2 + 2 + 1, ("exact", False): 2, ("none", True): 1}))
        self.assertEqual(list(json.loads(json.dumps(result))["variants"]), ["period", "keyword", "collapse"])

    def test_variants_without_a_gold_file_raise_value_error(self):
        store_path = self.scorer_path()
        cases = write_json(self.folder / "cases.json", {"cases": []})
        for arguments in ({}, {"cases_path": cases}):
            with self.subTest(arguments=sorted(arguments)):
                with self.assertRaises(ValueError) as caught:
                    use("run")(store_path, self.questions, variants=["keyword"], **arguments)
                self.assertEqual(str(caught.exception), "variants need a gold file")

    def test_the_keyword_variant_with_the_real_search_equals_the_gold_of_today(self):
        # The scorer's store, searched for real. U1: tariff, risks, aaa, first, 2024 dropped.
        # Within AAA: A_K1 (two of the words), then A_K2 and A_Q1 (one each, accession order).
        # U2: the nickel question, the two passages of A_Q0's block 1. U3: GOOGL's one
        # passage with "advertising" or "risks", reached through the packaged alias of GOOG.
        store_path = self.scorer_path()
        gold = [
            entry("U1", "What tariff risks did AAA flag in the first quarter of 2024?", (A_K2, 0, 0, 10),
                  tickers=("AAA",), style="lexical", topic="risk", passage="PU", matches=("primary",)),
            entry("U2", "Where is nickel hedges discussed in the first quarter of 2024?", (A_Q0, 1, 50, 60),
                  tickers=("AAA",), style="paraphrase", topic="risk", passage="PU", matches=("primary",)),
            entry("U3", "Advertising risks?", (G_K1, 0, 0, 11), tickers=("GOOG",), style="paraphrase",
                  topic="risk", passage="PG", matches=("primary",)),
            entry("U0", "What does AAA say about its cadmium plants?", tickers=("AAA",), style="no_answer"),
        ]
        gold_path = write_json(self.folder / "gold.json", gold)
        result = use("run")(store_path, self.questions, gold_path=gold_path, ks=(1, 3), variants=["keyword"])
        self.assertEqual(set(result), RESULT_KEYS | {"variants"})
        self.assertEqual(set(result["variants"]), {"keyword"})
        variant = result["variants"]["keyword"]
        self.assertEqual(set(variant), VARIANT_KEYS)
        self.assertEqual(variant["options"], {})

        # Everything but "variants" is the result of a run without variants.
        plain = use("run")(store_path, self.questions, gold_path=gold_path, ks=(1, 3))
        assert_matches(self, {key: value for key, value in result.items() if key != "variants"}, plain)
        self.assertEqual(result["gold"]["gold_no_answer"], 1)

        # The variant's gold: ruling 19's measures, without "gold_no_answer".
        self.assertEqual(set(variant["gold"]), VARIANT_GOLD_KEYS)
        for key in ("entries", "by_style", "by_topic"):
            assert_matches(self, variant["gold"][key], plain["gold"][key], key)
        assert_matches(self, variant["gold"]["entries"], {"1": gold_measure(1, 3, 2), "3": gold_measure(3, 3, 2)})
        assert_matches(self, variant["gold"]["by_style"], {
            "lexical": {"1": gold_measure(0, 1, 1), "3": gold_measure(1, 1, 1)},
            "paraphrase": {"1": gold_measure(1, 2, 2), "3": gold_measure(2, 2, 2)},
        })
        tariff = [passage_id(A_K1, 0, 0, 45), passage_id(A_K2, 0, 0, 49), passage_id(A_Q1, 0, 0, 45)]
        assert_matches(self, variant["gold"]["rows"], [
            {"id": "U1", "gold": 1, "found": at(0, 1), "hit": at(False, True), "period": "2024-Q1",
             "results": [
                 {"rank": 1, "passage_id": tariff[0], "accession": A_K1, "filed": "2025-02-10"},
                 {"rank": 2, "passage_id": tariff[1], "accession": A_K2, "filed": "2026-02-10"},
                 {"rank": 3, "passage_id": tariff[2], "accession": A_Q1, "filed": "2026-05-10"},
             ],
             "primary_filing_hit": at(False, True)},
            {"id": "U2", "gold": 1, "found": at(0, 1), "hit": at(False, True), "period": "2024-Q1",
             "results": [
                 {"rank": 1, "passage_id": NICKEL_FIRST_P, "accession": A_Q0, "filed": "2025-08-10"},
                 {"rank": 2, "passage_id": NICKEL_REST_P, "accession": A_Q0, "filed": "2025-08-10"},
             ],
             "primary_filing_hit": at(True, True)},
            {"id": "U3", "gold": 1, "found": at(1, 1), "hit": at(True, True), "period": None,
             "results": [
                 {"rank": 1, "passage_id": passage_id(G_K1, 0, 0, 51), "accession": G_K1, "filed": "2026-02-01"},
             ],
             "primary_filing_hit": at(True, True)},
        ])
        # Without the three new keys the rows are the rows of today.
        assert_matches(self, [{key: row[key] for key in GOLD_ROW_KEYS} for row in variant["gold"]["rows"]],
                       plain["gold"]["rows"])

        # The two paraphrase lists: two passages and one, no text twice. F33: the largest k
        # is 3, so the first three results are measured and "k" says 3.
        assert_matches(self, variant["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 2, "with_repeat": 0, "with_near": 0, "mean_distinct": 1.5,
        })
        # U1 and U2 name a period; U3 does not.
        assert_matches(self, variant["period"], {
            "lexical": {"of": 1, "gold": at(measure(0, 1), measure(1, 1)),
                        "primary_filing": at(measure(0, 1), measure(1, 1))},
            "paraphrase": {"of": 1, "gold": at(measure(0, 1), measure(1, 1)),
                           "primary_filing": at(measure(1, 1), measure(1, 1))},
        })
        json.dumps(result)

    def test_three_variants_in_one_run(self):
        result = self.fake_run(["keyword", "collapse", "period"])
        self.assertEqual(set(result), RESULT_KEYS | {"variants"})
        self.assertEqual(list(result["variants"]), ["keyword", "collapse", "period"])
        for name, variant in result["variants"].items():
            with self.subTest(variant=name):
                self.assertEqual(set(variant), VARIANT_KEYS)
                assert_matches(self, variant["options"], EXPECTED_VARIANTS[name])
                self.assertIsNot(variant["options"], use("VARIANTS")[name], "F29: a copy")
                self.assertEqual(set(variant["gold"]), VARIANT_GOLD_KEYS)
                self.assertEqual([row["id"] for row in variant["gold"]["rows"]],
                                 ["L1", "L2", "L3", "P1", "P2", "P3", "N1"])
                for row in variant["gold"]["rows"]:
                    self.assertEqual(set(row), OPTION_ROW_KEYS)
                    self.assertEqual(row["period"], PERIOD_OF[row["id"]])

        keyword = result["variants"]["keyword"]
        assert_matches(self, keyword["gold"]["rows"], [
            scored("L1", 2, (1, 2), (False, True), PLAIN["L1"]),
            scored("L2", 1, (0, 0), (False, False), PLAIN["L2"]),
            scored("L3", 1, (1, 1), (True, True), PLAIN["L3"]),
            scored("P1", 2, (1, 2), (True, True), PLAIN["P1"]),
            scored("P2", 1, (1, 1), (True, True), PLAIN["P2"]),
            scored("P3", 1, (0, 0), (False, False), PLAIN["P3"]),
            scored("N1", 2, (0, 1), (True, True), PLAIN["N1"]),
        ])
        assert_matches(self, keyword["gold"]["entries"], at(gold_measure(4, 7, 4), gold_measure(5, 7, 4)))
        assert_matches(self, keyword["gold"]["by_style"], {
            "lexical": at(gold_measure(2, 3, 3), gold_measure(2, 3, 3)),
            "paraphrase": at(gold_measure(2, 3, 3), gold_measure(2, 3, 3)),
            "no_company": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1)),
        })
        assert_matches(self, keyword["gold"]["by_topic"], {
            "supply": at(gold_measure(2, 3, 1), gold_measure(3, 3, 1)),
            "output": at(gold_measure(1, 2, 1), gold_measure(1, 2, 1)),
            "prices": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "hedges": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1)),
        })
        # P1 holds ZINC from F1 and from F2; P2 holds NEAR_A (F1) and NEAR_B (F3); P3 one passage.
        assert_matches(self, keyword["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 3, "with_repeat": 1, "with_near": 2, "mean_distinct": 2.0,
        })
        # With a period: L1 and L2; P1 and P3; N1.
        assert_matches(self, keyword["period"], {
            "lexical": {"of": 2, "gold": at(measure(1, 2), measure(1, 2)),
                        "primary_filing": at(measure(0, 2), measure(1, 2))},
            "paraphrase": {"of": 2, "gold": at(measure(1, 2), measure(1, 2)),
                           "primary_filing": at(measure(1, 2), measure(1, 2))},
            "no_company": {"of": 1, "gold": at(measure(0, 1), measure(1, 1)),
                           "primary_filing": at(measure(1, 1), measure(1, 1))},
        })
        # The keyword variant is the search of today: its measures are those of result["gold"].
        for key in ("entries", "by_style", "by_topic"):
            assert_matches(self, result["gold"][key], keyword["gold"][key], key)
        self.assertEqual(result["gold"]["gold_no_answer"], 1)
        for row in result["gold"]["rows"]:
            self.assertEqual(set(row), GOLD_ROW_KEYS)

        collapse = result["variants"]["collapse"]
        assert_matches(self, collapse["gold"]["rows"], [
            scored("L1", 2, (0, 1), (False, False), COLLAPSED["L1"]),
            scored("L2", 1, (0, 0), (False, False), COLLAPSED["L2"]),
            scored("L3", 1, (1, 1), (True, True), COLLAPSED["L3"]),
            scored("P1", 2, (1, 1), (False, True), COLLAPSED["P1"]),
            scored("P2", 1, (1, 1), (True, True), COLLAPSED["P2"]),
            scored("P3", 1, (0, 0), (False, False), COLLAPSED["P3"]),
            scored("N1", 2, (0, 1), (True, True), COLLAPSED["N1"]),
        ])
        assert_matches(self, collapse["gold"]["entries"], at(gold_measure(3, 7, 4), gold_measure(5, 7, 4)))
        assert_matches(self, collapse["gold"]["by_style"], {
            "lexical": at(gold_measure(1, 3, 3), gold_measure(2, 3, 3)),
            "paraphrase": at(gold_measure(2, 3, 3), gold_measure(2, 3, 3)),
            "no_company": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1)),
        })
        assert_matches(self, collapse["gold"]["by_topic"], {
            "supply": at(gold_measure(1, 3, 1), gold_measure(3, 3, 1)),
            "output": at(gold_measure(1, 2, 1), gold_measure(1, 2, 1)),
            "prices": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "hedges": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1)),
        })
        # P1 now holds NEAR_A (F1) and NEAR_B (F3) and no text twice; P2 nothing alike.
        assert_matches(self, collapse["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 3, "with_repeat": 0, "with_near": 1, "mean_distinct": 7 / 3,
        })
        assert_matches(self, collapse["period"], {
            "lexical": {"of": 2, "gold": at(measure(0, 2), measure(1, 2)),
                        "primary_filing": at(measure(0, 2), measure(0, 2))},
            "paraphrase": {"of": 2, "gold": at(measure(1, 2), measure(1, 2)),
                           "primary_filing": at(measure(0, 2), measure(1, 2))},
            "no_company": {"of": 1, "gold": at(measure(0, 1), measure(1, 1)),
                           "primary_filing": at(measure(1, 1), measure(1, 1))},
        })

        period = result["variants"]["period"]
        assert_matches(self, period["gold"]["rows"], [
            scored("L1", 2, (1, 2), (True, True), WITH_PERIOD["L1"]),
            scored("L2", 1, (0, 1), (True, True), WITH_PERIOD["L2"]),
            scored("L3", 1, (1, 1), (True, True), PLAIN["L3"]),          # names no period
            scored("P1", 2, (0, 1), (True, True), WITH_PERIOD["P1"]),
            scored("P2", 1, (1, 1), (True, True), PLAIN["P2"]),          # names no period
            scored("P3", 1, (0, 1), (False, True), WITH_PERIOD["P3"]),
            scored("N1", 2, (1, 1), (True, True), WITH_PERIOD["N1"]),
        ])
        assert_matches(self, period["gold"]["entries"], at(gold_measure(4, 7, 4), gold_measure(7, 7, 4)))
        assert_matches(self, period["gold"]["by_style"], {
            "lexical": at(gold_measure(2, 3, 3), gold_measure(3, 3, 3)),
            "paraphrase": at(gold_measure(1, 3, 3), gold_measure(3, 3, 3)),
            "no_company": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
        })
        assert_matches(self, period["gold"]["by_topic"], {
            "supply": at(gold_measure(2, 3, 1), gold_measure(3, 3, 1)),
            "output": at(gold_measure(1, 2, 1), gold_measure(2, 2, 1)),
            "prices": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "hedges": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1)),
        })
        assert_matches(self, period["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 3, "with_repeat": 0, "with_near": 1, "mean_distinct": 8 / 3,
        })
        assert_matches(self, period["period"], {
            "lexical": {"of": 2, "gold": at(measure(1, 2), measure(2, 2)),
                        "primary_filing": at(measure(2, 2), measure(2, 2))},
            "paraphrase": {"of": 2, "gold": at(measure(0, 2), measure(2, 2)),
                           "primary_filing": at(measure(1, 2), measure(2, 2))},
            "no_company": {"of": 1, "gold": at(measure(1, 1), measure(1, 1)),
                           "primary_filing": at(measure(1, 1), measure(1, 1))},
        })
        json.dumps(result)

    def test_each_variants_options_reach_the_search_once_for_each_entry(self):
        gold = [FAKE_GOLD[0], FAKE_GOLD[2]]          # L1 names 2024-Q1; L3 names no period
        queries = {item["id"]: " ".join(use("keywords")(item["question"])) for item in gold}
        today = ("any", False, "none")
        for name in KEYWORD_VARIANTS:
            options = EXPECTED_VARIANTS[name]
            with self.subTest(variant=name):
                result = self.fake_run([name], gold=gold)
                self.assertEqual(set(result["variants"]), {name})
                assert_matches(self, result["variants"][name]["options"], options)
                self.assertIsNot(result["variants"][name]["options"], use("VARIANTS")[name], "F29: a copy")
                asked = ("any", options.get("drop_names", False), options.get("collapse", "none"))
                expected = Counter({
                    # The gold of today, then the variant.
                    (queries["L1"], *today, None): 1,
                    (queries["L3"], *today, None): 1,
                })
                expected.update([
                    (queries["L1"], *asked, "2024-Q1" if options.get("period") else None),
                    (queries["L3"], *asked, None),
                ])
                made = Counter((call["query"], call["mode"], call["drop_names"], call["collapse"],
                                call["period"]) for call in self.fake.calls)
                self.assertEqual(made, expected)
                for call in self.fake.calls:
                    self.assertEqual(list(call["tickers"]), ["RRR"])
                    self.assertIsNone(call["forms"])
                    self.assertEqual(call["k"], 3)
                    self.assertEqual({key: call[key] for key in UNNAMED_DEFAULTS}, UNNAMED_DEFAULTS)

    def test_the_measures_use_the_runs_ks_and_repetition_the_first_five(self):
        # At the default ks the search returns up to ten. P1's copy of ZINC is the sixth
        # result as today and the fifth under a collapse table made for this test.
        gold = [FAKE_GOLD[3]]
        plain = {"P1": [Z1, LEAD_P, HEDGE_P, COBALT_P, NA, Z2, NB]}
        collapsed = {"P1": [Z1, LEAD_P, HEDGE_P, COBALT_P, Z2, NA, NB]}
        store_path = self.s2_path()
        gold_path = write_json(self.folder / "gold.json", gold)
        self.replaced_search(lambda call: (collapsed if call["collapse"] != "none" else plain)["P1"])
        result = use("run")(store_path, self.questions, gold_path=gold_path, variants=["keyword", "collapse"])
        self.assertEqual(result["ks"], [5, 10])
        keyword, collapse = result["variants"]["keyword"], result["variants"]["collapse"]
        self.assertEqual(len(keyword["gold"]["rows"][0]["results"]), 7)
        # In the first five: no copy and no NEAR_B. Among all seven there are both.
        assert_matches(self, keyword["repetition"], {
            "style": "paraphrase", "k": 5, "lists": 1, "with_repeat": 0, "with_near": 0, "mean_distinct": 5.0,
        })
        assert_matches(self, collapse["repetition"], {
            "style": "paraphrase", "k": 5, "lists": 1, "with_repeat": 1, "with_near": 1, "mean_distinct": 4.0,
        })
        # Z1 (the primary interval) is first; Z2 (the same fact) adds nothing to the hit.
        assert_matches(self, keyword["gold"]["entries"], {"5": gold_measure(1, 1, 1), "10": gold_measure(1, 1, 1)})
        assert_matches(self, keyword["period"], {
            "paraphrase": {"of": 1, "gold": {"5": measure(1, 1), "10": measure(1, 1)},
                           "primary_filing": {"5": measure(1, 1), "10": measure(1, 1)}},
        })

    def test_repetition_counts_the_paraphrase_entries_only(self):
        # The same lists under other styles: L1 (lexical) and N1 (no_company) hold ZINC twice.
        plain = dict(PLAIN, L1=[Z1, Z2], N1=[Z1, Z2], P1=[LEAD_P], P2=[HEDGE_P, COBALT_P], P3=[NA])
        result = self.fake_run(["keyword"], tables=(plain, plain, plain))
        assert_matches(self, result["variants"]["keyword"]["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 3, "with_repeat": 0, "with_near": 0, "mean_distinct": 4 / 3,
        })

    def test_period_is_empty_when_no_entry_names_a_period(self):
        # F25. L3 and P2 name none. The key is there, holding nothing.
        result = self.fake_run(["keyword", "period"], gold=[FAKE_GOLD[2], FAKE_GOLD[5]])
        for name in ("keyword", "period"):
            with self.subTest(variant=name):
                variant = result["variants"][name]
                self.assertEqual(set(variant), VARIANT_KEYS)
                self.assertEqual(variant["period"], {})
                self.assertEqual([row["period"] for row in variant["gold"]["rows"]], [None, None])

    def test_period_leaves_out_a_style_that_names_none_and_an_entry_with_no_style(self):
        # F25. L3 (lexical) names no period; P1 (paraphrase) names one; X1 names one and has
        # no style. X1 is scored like any entry, and is in no group of "period".
        unstyled = entry("X1", Q_2025_05, *PC, topic="output", passage="PC", matches=("primary",))
        gold = [FAKE_GOLD[2], FAKE_GOLD[3], unstyled]
        plain = dict(PLAIN, X1=[NA, HEDGE_P])
        result = self.fake_run(["keyword"], gold=gold, tables=(plain, plain, plain))
        variant = result["variants"]["keyword"]
        self.assertEqual([(row["id"], row["period"]) for row in variant["gold"]["rows"]],
                         [("L3", None), ("P1", "from-2023-03"), ("X1", "2025-05")])
        assert_matches(self, variant["gold"]["entries"], at(gold_measure(3, 3, 3), gold_measure(3, 3, 3)))
        assert_matches(self, variant["gold"]["by_style"], {
            "lexical": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "paraphrase": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
        })
        assert_matches(self, variant["period"], {
            "paraphrase": {"of": 1, "gold": at(measure(1, 1), measure(1, 1)),
                           "primary_filing": at(measure(1, 1), measure(1, 1))},
        })

    def test_with_no_paraphrase_entry_mean_distinct_is_null(self):
        # F26. L1's list holds ZINC from two filings, but L1 is lexical.
        result = self.fake_run(["keyword"], gold=[FAKE_GOLD[0], FAKE_GOLD[2]])
        assert_matches(self, result["variants"]["keyword"]["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 0, "with_repeat": 0, "with_near": 0, "mean_distinct": None,
        })
        json.dumps(result)

    def test_a_paraphrase_entry_with_no_result_is_a_list_of_distinct_zero(self):
        # F26. P1's search returns nothing: three lists, of 0, 3 and 1 distinct texts.
        gold = [FAKE_GOLD[3], FAKE_GOLD[5], FAKE_GOLD[6]]         # P1, P2, P3
        plain = dict(PLAIN, P1=[], P2=[NA, COBALT_P, HEDGE_P], P3=[Z1, Z2])
        result = self.fake_run(["keyword"], gold=gold, tables=(plain, plain, plain))
        variant = result["variants"]["keyword"]
        self.assertEqual(variant["gold"]["rows"][0]["results"], [])
        assert_matches(self, variant["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 3, "with_repeat": 1, "with_near": 1, "mean_distinct": 4 / 3,
        })
        # Every list empty: the mean is 0, not null, since there is a list.
        result = self.fake_run(["keyword"], gold=[FAKE_GOLD[3]], tables=(plain, plain, plain))
        assert_matches(self, result["variants"]["keyword"]["repetition"], {
            "style": "paraphrase", "k": 3, "lists": 1, "with_repeat": 0, "with_near": 0, "mean_distinct": 0.0,
        })

    def test_a_list_with_several_alike_pairs_is_counted_once(self):
        # with_repeat and with_near count lists, not pairs. P1's list holds ZINC from F1 and
        # F2 and TIN_FIRST from F2 and F3: two repeating pairs in one list. P2's holds NEAR_A
        # with NEAR_B and LONG_A, LEAD beside: one near pair. F32: with_near >= with_repeat.
        gold = [FAKE_GOLD[3], FAKE_GOLD[5]]                       # P1, P2
        plain = {"P1": [Z1, Z2, T2_FIRST, T3], "P2": [NA, LA, NB, LEAD_P]}
        result = self.fake_run(["keyword"], gold=gold, ks=(2, 4), tables=(plain, plain, plain))
        assert_matches(self, result["variants"]["keyword"]["repetition"], {
            "style": "paraphrase", "k": 4, "lists": 2, "with_repeat": 1, "with_near": 2, "mean_distinct": 3.0,
        })

    def test_repetition_is_measured_on_the_first_five_or_the_largest_k_if_smaller(self):
        # F33: the first min(5, max(ks)) results, and "k" is that number. The copy of ZINC is
        # the sixth result, so it is never among those measured.
        gold = [FAKE_GOLD[3]]
        plain = {"P1": [Z1, LEAD_P, HEDGE_P, COBALT_P, NA, Z2, NB]}
        for ks, k in (((1, 2), 2), ((2, 4), 4), ((4, 1), 4), ((5,), 5), ((6,), 5), ((3, 7), 5)):
            with self.subTest(ks=ks):
                result = self.fake_run(["keyword"], gold=gold, ks=ks, tables=(plain, plain, plain))
                self.assertEqual(len(result["variants"]["keyword"]["gold"]["rows"][0]["results"]),
                                 min(7, max(ks)))
                assert_matches(self, result["variants"]["keyword"]["repetition"], {
                    "style": "paraphrase", "k": k, "lists": 1, "with_repeat": 0, "with_near": 0,
                    "mean_distinct": float(k),
                })

    def test_a_variant_that_needs_an_index_raises_value_error(self):
        # F64: from SC13 on, run checks every variant's need for an index before anything is
        # scored. The message is run's own (SC14), which names the variant; score_gold's
        # "variant needs an index" is never reached from run. Nothing is searched, not for
        # the gold of today and not for a keyword variant named before the refused one.
        gold = [FAKE_GOLD[2], entry("N9", Q_NO_PERIOD_2, style="no_answer")]
        for name in VECTOR_VARIANTS:
            for variants in ([name], ["keyword", name], ["period", name, "collapse"]):
                with self.subTest(variants=variants):
                    with self.assertRaises(ValueError) as caught:
                        self.fake_run(variants, gold=gold)
                    self.assertEqual(str(caught.exception), f"variant {name} needs an index")
                    self.assertEqual(self.fake.calls, [], "F64: refused before anything is scored")


if __name__ == "__main__":
    unittest.main()
