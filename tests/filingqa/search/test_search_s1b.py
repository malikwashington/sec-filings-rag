"""SE5 and SE6 (design-v1-s1b.md, part C): any-word mode and "no filter" for search_text.
Rulings 8 and 16 of part F bear on this file. Every filter given here is a list or None: what
a tuple does for tickers or forms is not specified and not tested (ruling 16)."""
import inspect
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1 import make_corpus, make_filing  # noqa: E402
from tests.support.s1b import build_store, filing, passage_id  # noqa: E402

SEARCH_KEYS = {"kind", "handle", "text", "ticker", "accession", "form", "filed", "passage_id"}
BREAK = "<table><tr><td>break</td></tr></table>"

AMD_K = "0000002488-26-000010"      # AMD 10-K: "alpha" only
AMD_OTHER = "0000002488-26-000011"  # AMD 10-K: neither word
NVDA_OLD = "0001045810-25-000023"   # NVDA 10-K: "beta" only, in blocks 0 and 4
NVDA_K = "0001045810-26-000021"     # NVDA 10-K: both words
NVDA_Q = "0001045810-26-000030"     # NVDA 10-Q: "alpha" only, after an introduction

# Every matching passage has four words, and "alpha" and "beta" each occur once in exactly
# three passages. So the passage with both words ranks first and the others tie, and a tie is
# ordered by accession, block, start (section 3.5).
TEXTS = {
    AMD_K: "alpha lone words here",
    AMD_OTHER: "gamma delta words here",
    NVDA_OLD: "beta lone words here",
    NVDA_K: "alpha beta joint here",
    NVDA_Q: "intro alpha lone here",
}
ANY_ORDER = [(NVDA_K, 0), (AMD_K, 0), (NVDA_OLD, 0), (NVDA_OLD, 4), (NVDA_Q, 0)]


def specs():
    return [
        make_filing(NVDA_Q, prose_text=TEXTS[NVDA_Q], hidden=False, form="10-Q", filed="2026-05-20"),
        make_filing(NVDA_K, prose_text=TEXTS[NVDA_K], hidden=False, filed="2026-02-25"),
        make_filing(NVDA_OLD, prose_text=TEXTS[NVDA_OLD], hidden=False, filed="2025-02-26",
                    extra_body=BREAK + f"<p>{TEXTS[NVDA_OLD]}</p>"),
        make_filing(AMD_K, prose_text=TEXTS[AMD_K], hidden=False, ticker="AMD",
                    registrant="Advanced Micro Devices", filed="2026-02-04"),
        make_filing(AMD_OTHER, prose_text=TEXTS[AMD_OTHER], hidden=False, ticker="AMD",
                    registrant="Advanced Micro Devices", filed="2026-02-05"),
    ]


# The stores below are written row by row (tests/support/s1b.build_store), so that a test
# decides every passage, its length and the order in which the rows are inserted.

# Ties. Seven passages hold "alpha" once in four words, so all seven tie on rank and only
# accession, block, start can order them. Three of them are cut from one block of T1.
# T1's number is chosen so that the ids of its three cut passages sort in neither direction.
T1 = "0000000011-26-000002"   # AAA 8-K: block 0 cut into three passages, block 1 one passage
T2 = "0000000012-26-000001"   # BRK.B 20-F
T3 = "0000000013-26-000001"   # CCC 10-K
T4 = "0000000014-26-000001"   # DDD 10-Q
T5 = "0000000015-26-000001"   # DDD 10-K: no "alpha"
SPLIT = "alpha one two three. alpha four five six. alpha seven eight nine."
SPLIT_CUTS = [20, 41]         # passages 0-20, 20-41, 41-65; each later one starts with a space
TIE_FILINGS = (
    filing(T1, "AAA", "8-K", "2026-01-05", [(SPLIT, SPLIT_CUTS), "alpha tail words here"]),
    filing(T2, "BRK.B", "20-F", "2026-01-06", ["alpha solo words here"]),
    filing(T3, "CCC", "10-K", "2026-01-07", ["alpha third words here"]),
    filing(T4, "DDD", "10-Q", "2026-01-08", ["alpha fourth words here"]),
    filing(T5, "DDD", "10-K", "2026-01-09", ["gamma delta words here"]),
)
TIE_TICKERS = ["AAA", "BRK.B", "CCC", "DDD"]
TIE_FORMS = ["8-K", "20-F", "10-K", "10-Q"]
# (handle, passage id) in accession, block, start order. A handle's interval is the snippet:
# it starts at "alpha", one past the passage's start where the passage starts with a space.
TIE_ORDER = [
    (f"S-{T1}/0@0-20", passage_id(T1, 0, 0, 20)),
    (f"S-{T1}/0@21-41", passage_id(T1, 0, 20, 41)),
    (f"S-{T1}/0@42-65", passage_id(T1, 0, 41, 65)),
    (f"S-{T1}/1@0-21", passage_id(T1, 1, 0, 21)),
    (f"S-{T2}/0@0-21", passage_id(T2, 0, 0, 21)),
    (f"S-{T3}/0@0-22", passage_id(T3, 0, 0, 22)),
    (f"S-{T4}/0@0-23", passage_id(T4, 0, 0, 23)),
]

# Rank. Twelve passages of four words and two that hold "delta". "common" and "usual" are
# each in four passages and "rare" is in one, so BM25 weighs "rare" above "common" and
# "usual" together (inverse document frequency: ln(11.5/1.5) = 2.0 against 2 x ln(8.5/4.5)
# = 1.3 when the store had twelve passages; the two "delta" passages move it little).
# A passage with the one rare word therefore outranks a passage with both common words, and
# of two passages with the same single word the shorter outranks the longer.
R = ["0000000021-26-%06d" % number for number in range(1, 15)]
RANK_TEXTS = [
    "common usual words here",      # R[0]: both common words
    "rare lone words here",         # R[1]: the rare word only
    "common extra words here",      # R[2]
    "common other words here",      # R[3]
    "usual extra words here",       # R[4]
    "usual other words here",       # R[5]
    "common usual twice here",      # R[6]: both common words
    "plain filler words here",      # R[7] to R[11]: none of the words
    "plain filler words here",
    "plain filler words here",
    "plain filler words here",
    "plain filler words here",
    "delta then eleven more plain filler words that only add length here",   # R[12]: long
    "delta brief",                                                           # R[13]: short
]
RANK_FILINGS = tuple(filing(accession, "RRR", "10-K", "2026-02-01", [text])
                     for accession, text in zip(R, RANK_TEXTS))

# Snippets and passage edges.
N1 = "0000000031-26-000001"   # SNA: no "alpha"; "Beta", capitalised, at offset 5
N2 = "0000000031-26-000002"   # SNB: "beta" at 5, before "alpha" at 14, a word between them
N3 = "0000000031-26-000003"   # SNC: three passages; "alpha" only in the middle one
MIDDLE = "Opening words stand here. Middle alpha sits inside. Closing words end here."
MIDDLE_CUTS = [25, 51]        # the middle passage is 25-51, " Middle alpha sits inside."
SNIPPET_FILINGS = (
    filing(N1, "SNA", "10-K", "2026-03-01", ["lead Beta words here"]),
    filing(N2, "SNB", "10-K", "2026-03-02", ["lead beta mid alpha end"]),
    filing(N3, "SNC", "10-K", "2026-03-03", [(MIDDLE, MIDDLE_CUTS)]),
)

# Words that are FTS5 operators. Each of the first four passages has exactly one of them and
# three words, so the four tie and come in accession order.
O = ["0000000041-26-%06d" % number for number in range(1, 6)]
OPERATOR_TEXTS = ["this or that", "do not go", "near green shore", "salt and pepper",
                  "plain filler words"]
OPERATOR_FILINGS = tuple(filing(accession, "OPS", "10-K", "2026-04-01", [text])
                         for accession, text in zip(O, OPERATOR_TEXTS))


def located(items):
    return [(item["accession"], int(item["handle"].split("/")[1].split("@")[0])) for item in items]


class SearchS1bTestCase(unittest.TestCase):
    def loaded(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        filings = specs()
        corpus = make_corpus(Path(folder.name), filings)
        output = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [spec["accession"] for spec in filings])
        db = sqlite3.connect(output)
        self.addCleanup(db.close)
        return db

    def rows(self, filings, reverse=False):
        """A store written row by row. With reverse, the passage rows and the index rows are
        put back in the opposite order, so that the order of insertion is the reverse of
        accession, block, start and cannot stand in for the sort."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = sqlite3.connect(build_store(Path(folder.name) / "store.sqlite", filings))
        self.addCleanup(db.close)
        if reverse:
            passages = db.execute("SELECT passage_id, accession, block, start, end FROM passage "
                                  "ORDER BY accession, block, start").fetchall()
            texts = dict(db.execute("SELECT passage_id, text FROM passage_fts").fetchall())
            db.execute("DELETE FROM passage_fts")
            db.execute("DELETE FROM passage")
            for row in reversed(passages):
                db.execute("INSERT INTO passage (passage_id, accession, block, start, end) "
                           "VALUES (?, ?, ?, ?, ?)", row)
                db.execute("INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                           (row[0], texts[row[0]]))
            db.commit()
        return db


class ModeTests(SearchS1bTestCase):
    """SE5."""

    def test_signature_has_mode_last_with_default_all(self):
        parameters = inspect.signature(search.search_text).parameters
        self.assertEqual(list(parameters)[:7],
                         ["db", "query", "tickers", "forms", "k", "snippet_chars", "mode"])
        self.assertEqual(parameters["mode"].default, "all")
        self.assertEqual(parameters["k"].default, 5)
        self.assertEqual(parameters["snippet_chars"].default, 300)
        # The caller always gives both filters, None included: neither has a default.
        for name in ("db", "query", "tickers", "forms"):
            with self.subTest(parameter=name):
                self.assertIs(parameters[name].default, inspect.Parameter.empty)
        for name, parameter in parameters.items():
            with self.subTest(parameter=name):
                self.assertIs(parameter.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)

    def test_mode_all_is_todays_behaviour_and_the_default(self):
        db = self.loaded()
        default = search.search_text(db, "alpha beta", ["NVDA", "AMD"], ["10-K", "10-Q"], k=10)
        explicit = search.search_text(db, "alpha beta", ["NVDA", "AMD"], ["10-K", "10-Q"], k=10,
                                      mode="all")
        self.assertEqual(explicit, default)
        self.assertEqual(located(explicit), [(NVDA_K, 0)])
        positional = search.search_text(db, "alpha beta", ["NVDA", "AMD"], ["10-K", "10-Q"], 10, 300, "all")
        self.assertEqual(positional, default)

    def test_mode_any_returns_what_all_misses_in_rank_then_accession_block_start_order(self):
        db = self.loaded()
        scope = (["NVDA", "AMD"], ["10-K", "10-Q"])
        every = search.search_text(db, "alpha beta", *scope, k=10, mode="all")
        some = search.search_text(db, "alpha beta", *scope, k=10, mode="any")
        self.assertEqual(located(every), [(NVDA_K, 0)])
        # The passage with both words first; the four with one word tie and follow in
        # accession, then block order. The passage with neither word is absent.
        self.assertEqual(located(some), ANY_ORDER)
        self.assertEqual(some[0], every[0])
        self.assertNotIn(AMD_OTHER, [item["accession"] for item in some])

    def test_mode_any_items_have_the_same_shape_handles_and_snippet_rule(self):
        db = self.loaded()
        items = search.search_text(db, "alpha beta", ["NVDA"], ["10-Q"], k=10, snippet_chars=5, mode="any")
        text = TEXTS[NVDA_Q]
        # The snippet starts at the first query word in the passage, "alpha" at offset 6.
        self.assertEqual(items, [{
            "kind": "evidence", "handle": f"S-{NVDA_Q}/0@6-11", "text": "alpha",
            "ticker": "NVDA", "accession": NVDA_Q, "form": "10-Q", "filed": "2026-05-20",
            "passage_id": passage_id(NVDA_Q, 0, 0, len(text)),
        }])
        whole = search.search_text(db, "alpha beta", ["NVDA", "AMD"], ["10-K", "10-Q"], k=10, mode="any")
        for item in whole:
            with self.subTest(handle=item["handle"]):
                self.assertEqual(set(item), SEARCH_KEYS)
                prefix, interval = item["handle"].split("@")
                start, end = map(int, interval.split("-"))
                block = int(prefix.split("/")[1])
                stored = db.execute("SELECT text FROM block WHERE accession=? AND ordinal=?",
                                    (item["accession"], block)).fetchone()[0]
                self.assertEqual(item["text"], stored[start:end])
                self.assertEqual(item["passage_id"], passage_id(item["accession"], block, 0, len(stored)))
        self.assertEqual([item["handle"] for item in whole], [
            f"S-{NVDA_K}/0@0-21", f"S-{AMD_K}/0@0-21", f"S-{NVDA_OLD}/0@0-20",
            f"S-{NVDA_OLD}/4@0-20", f"S-{NVDA_Q}/0@6-21",
        ])

    def test_mode_any_is_cut_to_k_and_keeps_the_ticker_and_form_filters(self):
        db = self.loaded()
        both = (["NVDA", "AMD"], ["10-K", "10-Q"])
        self.assertEqual(located(search.search_text(db, "alpha beta", *both, k=2, mode="any")),
                         ANY_ORDER[:2])
        self.assertEqual(len(search.search_text(db, "alpha beta", *both, mode="any")), 5)
        self.assertEqual(located(search.search_text(db, "alpha beta", ["NVDA"], ["10-K"], k=10, mode="any")),
                         [(NVDA_K, 0), (NVDA_OLD, 0), (NVDA_OLD, 4)])
        self.assertEqual(located(search.search_text(db, "alpha beta", ["AMD"], ["10-K", "10-Q"], k=10, mode="any")),
                         [(AMD_K, 0)])
        self.assertEqual(search.search_text(db, "alpha beta", ["AMD"], ["10-Q"], k=10, mode="any"), [])

    def test_mode_any_with_one_matching_word_of_several_and_with_none(self):
        db = self.loaded()
        scope = (["NVDA", "AMD"], ["10-K", "10-Q"])
        self.assertEqual(search.search_text(db, "gamma missingword", *scope, k=10, mode="all"), [])
        self.assertEqual(located(search.search_text(db, "gamma missingword", *scope, k=10, mode="any")),
                         [(AMD_OTHER, 0)])
        self.assertEqual(search.search_text(db, "missingword absentword", *scope, k=10, mode="any"), [])
        self.assertEqual(search.search_text(db, "?! ___", *scope, k=10, mode="any"), [])
        # Every word of the query counts, not only the first two: here the fourth alone hits.
        self.assertEqual(located(search.search_text(db, "missingword absentword nothere gamma", *scope,
                                                    k=10, mode="any")), [(AMD_OTHER, 0)])
        # One word matches, once in each of three passages of four words: a tie, so accession order.
        self.assertEqual(located(search.search_text(db, "missingword absentword beta", ["NVDA"], ["10-K"],
                                                    k=10, mode="any")),
                         [(NVDA_OLD, 0), (NVDA_OLD, 4), (NVDA_K, 0)])
        # A single word gives the same list in both modes.
        self.assertEqual(search.search_text(db, "beta", *scope, k=10, mode="any"),
                         search.search_text(db, "beta", *scope, k=10, mode="all"))

    def test_mode_any_treats_fts5_operator_words_as_plain_words(self):
        db = self.loaded()
        items = search.search_text(db, "joint OR NOT near AND", ["NVDA", "AMD"], ["10-K", "10-Q"],
                                   k=10, mode="any")
        self.assertEqual(located(items), [(NVDA_K, 0)])

    def test_mode_any_finds_a_passage_by_an_fts5_operator_word_alone(self):
        # Dropping the operator words from the query, or passing them to FTS5 unquoted, fails
        # here: each passage is found only by its one operator word.
        db = self.rows(OPERATOR_FILINGS)
        items = search.search_text(db, "OR NOT near AND", ["OPS"], ["10-K"], k=10, mode="any")
        self.assertEqual(located(items), [(O[0], 0), (O[1], 0), (O[2], 0), (O[3], 0)])
        self.assertEqual([item["text"] for item in items],
                         ["or that", "not go", "near green shore", "and pepper"])
        for word, accession in (("OR", O[0]), ("not", O[1]), ("NEAR", O[2]), ("and", O[3])):
            with self.subTest(word=word):
                self.assertEqual(located(search.search_text(db, f"{word} missingword", ["OPS"], ["10-K"],
                                                            k=10, mode="any")), [(accession, 0)])

    def test_mode_all_still_matches_words_in_any_order_and_apart(self):
        # "all" is FTS5 AND, not a phrase: "beta" comes before "alpha" with a word between.
        db = self.rows(SNIPPET_FILINGS)
        scope = (["SNA", "SNB", "SNC"], ["10-K"])
        expected = [{
            "kind": "evidence", "handle": f"S-{N2}/0@5-23", "text": "beta mid alpha end",
            "ticker": "SNB", "accession": N2, "form": "10-K", "filed": "2026-03-02",
            "passage_id": passage_id(N2, 0, 0, 23),
        }]
        self.assertEqual(search.search_text(db, "alpha beta", *scope, k=10, mode="all"), expected)
        self.assertEqual(search.search_text(db, "alpha beta", *scope, k=10), expected)

    def test_mode_any_orders_by_bm25_not_by_the_number_of_words_matched(self):
        db = self.rows(RANK_FILINGS)
        scope = (["RRR"], ["10-K"])
        items = search.search_text(db, "common usual rare", *scope, k=10, mode="any")
        # The one rare word first, then the two passages with both common words, then the
        # four with one common word, which tie and follow in accession order.
        self.assertEqual(located(items), [(R[1], 0), (R[0], 0), (R[6], 0),
                                          (R[2], 0), (R[3], 0), (R[4], 0), (R[5], 0)])
        self.assertEqual(located(search.search_text(db, "common usual rare", *scope, k=1, mode="any")),
                         [(R[1], 0)])
        # One word each, so the same count of matched words: the shorter passage ranks first
        # although its accession is the later one.
        self.assertEqual(located(search.search_text(db, "delta missingword", *scope, k=10, mode="any")),
                         [(R[13], 0), (R[12], 0)])
        self.assertEqual(located(search.search_text(db, "delta missingword", None, None, k=10, mode="any")),
                         [(R[13], 0), (R[12], 0)])

    def test_mode_any_breaks_ties_by_accession_block_start_whatever_the_insertion_order(self):
        db = self.rows(TIE_FILINGS, reverse=True)
        # The fixture must not let another order pass for the right one: the passage ids of
        # the cut block are not in the order of their starts, and neither are the rows.
        cut_ids = [identity for _, identity in TIE_ORDER[:3]]
        self.assertNotEqual(cut_ids, sorted(cut_ids))
        self.assertNotEqual(cut_ids, sorted(cut_ids, reverse=True))
        inserted = [row[0] for row in db.execute("SELECT passage_id FROM passage_fts ORDER BY rowid")]
        self.assertEqual(inserted[-7:], [identity for _, identity in reversed(TIE_ORDER)])
        items = search.search_text(db, "alpha missingword", TIE_TICKERS, TIE_FORMS, k=10, mode="any")
        self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER)
        for k in (1, 2, 3, 6):
            with self.subTest(k=k):
                cut = search.search_text(db, "alpha missingword", TIE_TICKERS, TIE_FORMS, k=k, mode="any")
                self.assertEqual([(item["handle"], item["passage_id"]) for item in cut], TIE_ORDER[:k])

    def test_mode_any_uses_the_default_k_of_five_when_more_passages_match(self):
        db = self.rows(TIE_FILINGS, reverse=True)
        items = search.search_text(db, "alpha missingword", TIE_TICKERS, TIE_FORMS, mode="any")
        self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER[:5])
        self.assertEqual(len(search.search_text(db, "alpha missingword", TIE_TICKERS, TIE_FORMS,
                                                k=7, mode="any")), 7)

    def test_mode_any_snippet_starts_at_the_earliest_query_word_in_the_passage(self):
        db = self.rows(SNIPPET_FILINGS)
        forms = ["10-K"]
        # The passage lacks the query's first word; its second, capitalised, is at offset 5.
        self.assertEqual(search.search_text(db, "alpha beta", ["SNA"], forms, k=10, mode="any"), [{
            "kind": "evidence", "handle": f"S-{N1}/0@5-20", "text": "Beta words here",
            "ticker": "SNA", "accession": N1, "form": "10-K", "filed": "2026-03-01",
            "passage_id": passage_id(N1, 0, 0, 20),
        }])
        # Both words are there and the query's second comes first in the passage: the snippet
        # starts at the earlier occurrence, not at the word the query lists first.
        both = {"kind": "evidence", "handle": f"S-{N2}/0@5-23", "text": "beta mid alpha end",
                "ticker": "SNB", "accession": N2, "form": "10-K", "filed": "2026-03-02",
                "passage_id": passage_id(N2, 0, 0, 23)}
        self.assertEqual(search.search_text(db, "alpha beta", ["SNB"], forms, k=10, mode="any"), [both])
        self.assertEqual(search.search_text(db, "ALPHA Beta", ["SNB"], forms, k=10, mode="any"), [both])
        short = search.search_text(db, "alpha beta", ["SNB"], forms, k=10, snippet_chars=4, mode="any")
        self.assertEqual([(item["handle"], item["text"]) for item in short], [(f"S-{N2}/0@5-9", "beta")])

    def test_mode_any_hit_in_a_middle_passage_keeps_that_passages_id_and_end(self):
        db = self.rows(SNIPPET_FILINGS)
        # The hit is the second of three passages of block 0, offsets 25 to 51. The id is that
        # passage's, not the block's, and the snippet stops at the passage's end, not at the
        # block's (75).
        middle = {"kind": "evidence", "handle": f"S-{N3}/0@33-51", "text": "alpha sits inside.",
                  "ticker": "SNC", "accession": N3, "form": "10-K", "filed": "2026-03-03",
                  "passage_id": passage_id(N3, 0, 25, 51)}
        self.assertEqual(MIDDLE[33:51], middle["text"])
        self.assertEqual(search.search_text(db, "alpha missingword", ["SNC"], ["10-K"], k=10, mode="any"),
                         [middle])
        self.assertIn(middle, search.search_text(db, "alpha missingword", None, None, k=10, mode="any"))
        short = search.search_text(db, "missingword alpha", ["SNC"], None, k=10, snippet_chars=5, mode="any")
        self.assertEqual(short, [{**middle, "handle": f"S-{N3}/0@33-38", "text": "alpha"}])
        # "words" is in the first and the last passage of the block and not in the middle one.
        edges = search.search_text(db, "words missingword", ["SNC"], ["10-K"], k=10, mode="any")
        self.assertEqual([(item["handle"], item["text"], item["passage_id"]) for item in edges], [
            (f"S-{N3}/0@8-25", "words stand here.", passage_id(N3, 0, 0, 25)),
            (f"S-{N3}/0@60-75", "words end here.", passage_id(N3, 0, 51, 75)),
        ])

    def test_unknown_mode_raises_value_error_naming_the_value(self):
        db = self.loaded()
        for value in ("some", "ANY", "All", ""):
            with self.subTest(mode=value):
                with self.assertRaises(ValueError) as caught:
                    search.search_text(db, "alpha beta", ["NVDA"], ["10-K"], mode=value)
                self.assertEqual(str(caught.exception), f"unknown mode: {value}")

    def test_unknown_mode_is_refused_before_anything_else(self):
        # Ruling 8 of part F: the mode is validated first, so the calls that return [] for a
        # known mode (no word in the query, an empty filter list) raise for an unknown one.
        db = self.loaded()
        calls = {
            "no word": ("?! ___", ["NVDA"], ["10-K"]),
            "empty query": ("", ["NVDA"], ["10-K"]),
            "empty tickers": ("alpha", [], ["10-K"]),
            "empty forms": ("alpha", ["NVDA"], []),
            "both empty": ("alpha", [], []),
            "empty tickers, no form filter": ("alpha", [], None),
            "no filter": ("alpha", None, None),
            "no word, no filter": ("?!", None, None),
            "nothing matches": ("missingword", ["NVDA"], ["10-K"]),
        }
        for value in ("some", "ANY"):
            for name, (query, tickers, forms) in calls.items():
                with self.subTest(mode=value, call=name):
                    with self.assertRaises(ValueError) as caught:
                        search.search_text(db, query, tickers, forms, mode=value)
                    self.assertEqual(str(caught.exception), f"unknown mode: {value}")
                with self.subTest(mode=value, call=name, positional=True):
                    with self.assertRaises(ValueError) as caught:
                        search.search_text(db, query, tickers, forms, 5, 300, value)
                    self.assertEqual(str(caught.exception), f"unknown mode: {value}")

    def test_mode_none_is_an_unknown_mode_not_the_default(self):
        # Ruling 16: None is an unknown mode and never means the default; like any unknown
        # mode it is refused before anything else (ruling 8).
        db = self.loaded()
        for name, (query, tickers, forms) in {
            "plain": ("alpha beta", ["NVDA"], ["10-K"]),
            "no word": ("?! ___", ["NVDA"], ["10-K"]),
            "empty tickers": ("alpha", [], ["10-K"]),
            "no filter": ("alpha", None, None),
        }.items():
            with self.subTest(call=name):
                with self.assertRaises(ValueError) as caught:
                    search.search_text(db, query, tickers, forms, mode=None)
                self.assertEqual(str(caught.exception), "unknown mode: None")


class NoFilterTests(SearchS1bTestCase):
    """SE6."""

    def test_tickers_none_searches_every_company(self):
        db = self.loaded()
        items = search.search_text(db, "alpha", None, ["10-K", "10-Q"], k=10)
        # One word, three passages of four words each: all tie, so accession order.
        self.assertEqual(located(items), [(AMD_K, 0), (NVDA_K, 0), (NVDA_Q, 0)])
        self.assertEqual([item["ticker"] for item in items], ["AMD", "NVDA", "NVDA"])
        self.assertEqual(items, search.search_text(db, "alpha", ["AMD", "NVDA"], ["10-K", "10-Q"], k=10))

    def test_forms_none_searches_every_form(self):
        db = self.loaded()
        items = search.search_text(db, "alpha", ["NVDA"], None, k=10)
        self.assertEqual(located(items), [(NVDA_K, 0), (NVDA_Q, 0)])
        self.assertEqual([item["form"] for item in items], ["10-K", "10-Q"])
        self.assertEqual(items, search.search_text(db, "alpha", ["NVDA"], ["10-K", "10-Q"], k=10))

    def test_both_none_search_the_whole_store_in_either_mode(self):
        db = self.loaded()
        self.assertEqual(located(search.search_text(db, "alpha beta", None, None, k=10)), [(NVDA_K, 0)])
        self.assertEqual(located(search.search_text(db, "alpha beta", None, None, k=10, mode="any")),
                         ANY_ORDER)
        self.assertEqual(located(search.search_text(db, "alpha beta", None, None, k=3, mode="any")),
                         ANY_ORDER[:3])

    def test_none_for_one_filter_leaves_the_other_filter_in_force(self):
        db = self.loaded()
        self.assertEqual(located(search.search_text(db, "alpha", None, ["10-Q"], k=10)), [(NVDA_Q, 0)])
        self.assertEqual(located(search.search_text(db, "alpha", ["AMD"], None, k=10)), [(AMD_K, 0)])
        self.assertEqual(search.search_text(db, "alpha", None, ["8-K"], k=10), [])
        self.assertEqual(search.search_text(db, "alpha", ["TSLA"], None, k=10), [])

    def test_none_for_one_filter_leaves_the_other_filter_in_force_in_any_mode(self):
        # Five passages match "alpha beta" in any-word mode; a branch that searched the whole
        # store as soon as one filter is None would return all five each time.
        db = self.loaded()
        self.assertEqual(located(search.search_text(db, "alpha beta", None, ["10-Q"], k=10, mode="any")),
                         [(NVDA_Q, 0)])
        self.assertEqual(located(search.search_text(db, "alpha beta", ["AMD"], None, k=10, mode="any")),
                         [(AMD_K, 0)])
        self.assertEqual(located(search.search_text(db, "alpha beta", ["NVDA"], None, k=10, mode="any")),
                         [(NVDA_K, 0), (NVDA_OLD, 0), (NVDA_OLD, 4), (NVDA_Q, 0)])
        self.assertEqual(located(search.search_text(db, "alpha beta", None, ["10-K"], k=10, mode="any")),
                         [(NVDA_K, 0), (AMD_K, 0), (NVDA_OLD, 0), (NVDA_OLD, 4)])
        self.assertEqual(search.search_text(db, "alpha beta", None, ["8-K"], k=10, mode="any"), [])
        self.assertEqual(search.search_text(db, "alpha beta", ["TSLA"], None, k=10, mode="any"), [])

    def test_forms_none_reaches_forms_other_than_10_k_and_10_q(self):
        # None is no filter, not a list of the usual forms: the store holds an 8-K and a 20-F.
        db = self.rows(TIE_FILINGS)
        items = search.search_text(db, "alpha", TIE_TICKERS, None, k=10)
        self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER)
        self.assertEqual([item["form"] for item in items],
                         ["8-K", "8-K", "8-K", "8-K", "20-F", "10-K", "10-Q"])
        self.assertEqual(located(search.search_text(db, "alpha", TIE_TICKERS, ["10-K", "10-Q"], k=10)),
                         [(T3, 0), (T4, 0)])
        self.assertEqual(search.search_text(db, "alpha", None, None, k=10), items)
        self.assertEqual(located(search.search_text(db, "alpha", None, ["20-F"], k=10)), [(T2, 0)])

    def test_tickers_none_reaches_every_ticker_in_the_store(self):
        db = self.rows(TIE_FILINGS)
        items = search.search_text(db, "alpha", None, TIE_FORMS, k=10)
        self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER)
        self.assertEqual([item["ticker"] for item in items],
                         ["AAA", "AAA", "AAA", "AAA", "BRK.B", "CCC", "DDD"])
        self.assertEqual(located(search.search_text(db, "alpha", None, ["8-K", "20-F"], k=10)),
                         [(T1, 0), (T1, 0), (T1, 0), (T1, 1), (T2, 0)])
        self.assertEqual(located(search.search_text(db, "gamma", None, None, k=10)), [(T5, 0)])

    def test_no_filter_breaks_ties_by_accession_block_start_whatever_the_insertion_order(self):
        db = self.rows(TIE_FILINGS, reverse=True)
        for name, (tickers, forms) in {"no tickers": (None, TIE_FORMS), "no forms": (TIE_TICKERS, None),
                                       "neither": (None, None)}.items():
            with self.subTest(filters=name):
                items = search.search_text(db, "alpha", tickers, forms, k=10)
                self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER)
            with self.subTest(filters=name, mode="any"):
                items = search.search_text(db, "missingword alpha", tickers, forms, k=10, mode="any")
                self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER)

    def test_no_filter_uses_the_default_k_of_five_when_more_passages_match(self):
        db = self.rows(TIE_FILINGS, reverse=True)
        items = search.search_text(db, "alpha", None, None)
        self.assertEqual([(item["handle"], item["passage_id"]) for item in items], TIE_ORDER[:5])
        some = search.search_text(db, "alpha missingword", None, None, mode="any")
        self.assertEqual(some, items)

    def test_an_empty_list_with_none_for_the_other_filter_still_returns_nothing(self):
        db = self.loaded()
        for mode in ("all", "any"):
            with self.subTest(mode=mode):
                self.assertEqual(search.search_text(db, "alpha", [], None, k=10, mode=mode), [])
                self.assertEqual(search.search_text(db, "alpha", None, [], k=10, mode=mode), [])
                self.assertEqual(search.search_text(db, "alpha", [], [], k=10, mode=mode), [])

    def test_an_empty_list_for_either_filter_still_returns_nothing(self):
        # Pins behaviour that SE6 must not change; it passes before SE6 by design.
        db = self.loaded()
        self.assertEqual(search.search_text(db, "alpha", [], ["10-K", "10-Q"], k=10), [])
        self.assertEqual(search.search_text(db, "alpha", ["NVDA"], [], k=10), [])
        self.assertEqual(located(search.search_text(db, "alpha", ["NVDA"], ["10-K"], k=10)), [(NVDA_K, 0)])


if __name__ == "__main__":
    unittest.main()
