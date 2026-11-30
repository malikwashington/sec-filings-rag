"""Seam store_scorer, producing end: a store built by store.load has what the scorer reads.

Two loaded stores are used. The small one is tests/support/s1b.py's seam store. The wide one
is defined here and is also what test_seam.py's second crossing test scores: its filings have
different numbers of passages, one block is cut into two passages, and there are three
companies, so that a scorer cannot count filings for passages, blocks for passages, or the
first company for all of them.
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    G_K, N_K, N_KA, N_OLD, N_Q, SEAM_FILINGS, SEAM_TEXTS, passage_id, seam_store,
)

EXHIBIT = "End of the exhibit."

# The wide store. Every filing page has its prose (block 0), a table (block 1) and the exhibit
# line (block 2); each further prose block follows a table of its own, so it is block 4.
# Every passage has four words except the two passages of the long block. "export", "supply"
# and "risks" each occur once in exactly three of the twenty passages, so those three words
# weigh the same; a passage holding more of a query's words outranks one holding fewer, a word
# found in one passage only outweighs one found in three, and equal scores fall back on
# accession, block, start (section 3.5).
N_Q0 = "0001045810-25-000090"    # NVDA 10-Q, filed 2025-08-27: before the newest 10-K
T_OLD = "0001318605-25-000014"   # TSLA 10-K, filed 2025-01-30
T_K = "0001318605-26-000009"     # TSLA 10-K, filed 2026-01-29: the newest
# The long block: LONG_FIRST is 1,400 code points and ends a sentence, and no other sentence
# ends between offsets 1,200 and 1,500, so the block is cut at 1,400 and the space after the
# cut opens the second passage (section 3.5).
LONG_FIRST = ("Hafnium offtake terms were renewed while zirconium came from two refiners"
              + " and ore lots were assayed" * 51 + ".")
LONG_REST = (" Smelter backlog at the second refiner delayed deliveries of sponge metal to the"
             " coating lines for most of the third fiscal period.")
LONG_BLOCK = LONG_FIRST + LONG_REST
LONG_CUT = 1400
LONG_END = 1531
WIDE_FILINGS = {   # accession: (catalog tickers, store ticker, registrant, form, filed, is_amendment)
    N_OLD: ("NVDA", "NVDA", "NVIDIA Corporation", "10-K", "2025-02-26", 0),
    N_Q0: ("NVDA", "NVDA", "NVIDIA Corporation", "10-Q", "2025-08-27", 0),
    N_K: ("NVDA", "NVDA", "NVIDIA Corporation", "10-K", "2026-02-25", 0),
    N_KA: ("NVDA", "NVDA", "NVIDIA Corporation", "10-K", "2026-03-10", 1),
    N_Q: ("NVDA", "NVDA", "NVIDIA Corporation", "10-Q", "2026-05-20", 0),
    T_OLD: ("TSLA", "TSLA", "Tesla, Inc.", "10-K", "2025-01-30", 0),
    T_K: ("TSLA", "TSLA", "Tesla, Inc.", "10-K", "2026-01-29", 0),
    G_K: ("GOOGL,GOOG", "GOOGL", "Alphabet Inc.", "10-K", "2026-02-05", 0),
}
WIDE_BLOCKS = {   # accession: {block: prose text}, the exhibit line (block 2) left out
    N_OLD: {0: "export supply risks curbs"},
    N_Q0: {0: "inventory charges eased quarterly"},
    N_K: {0: "export controls widened sharply", 4: LONG_BLOCK},
    N_KA: {0: "amended cover page only"},
    N_Q: {0: "supply delays eased somewhat"},
    T_OLD: {0: "export tariffs lifted costs", 4: "supply chains stayed tight"},
    T_K: {0: "risks around recalls grew"},
    G_K: {0: "advertising risks rose again", 4: "cloud capacity expanded widely"},
}
# Passages: NVDA 12 (N_K 4: its prose, the exhibit line and the long block's two; its other
# four filings 2 each), TSLA 5 (T_OLD 3, T_K 2), GOOGL 3; 20 in all. By filings the shares
# would be 5, 2 and 1 of 8.
WIDE_PASSAGES = {"NVDA": 12, "TSLA": 5, "GOOGL": 3}
SPACER = "<table><tr><td>Note</td><td>Detail</td></tr></table>"


def wide_passages(accession):
    """(block, start, end, text) of the filing's passages, in block and start order."""
    rows = []
    for block, text in sorted({**WIDE_BLOCKS[accession], 2: EXHIBIT}.items()):
        if text == LONG_BLOCK:
            rows.append((block, 0, LONG_CUT, LONG_FIRST))
            rows.append((block, LONG_CUT, LONG_END, LONG_REST))
        else:
            rows.append((block, 0, len(text), text))
    return rows


def wide_id(accession, block, start=0):
    """The passage id of the wide store's passage that starts there."""
    for found, begin, end, _ in wide_passages(accession):
        if (found, begin) == (block, start):
            return passage_id(accession, block, begin, end)
    raise KeyError((accession, block, start))


def wide_store(folder) -> Path:
    """Load the wide store's eight filings with store.load and return the store's path."""
    from tests.support.s1 import make_corpus, make_filing

    specs = []
    for accession, (tickers, _, registrant, form, filed, amended) in WIDE_FILINGS.items():
        blocks = WIDE_BLOCKS[accession]
        specs.append(make_filing(
            accession, prose_text=blocks[0], hidden=False, ticker=tickers, registrant=registrant,
            form=form, filed=filed, is_amendment=amended,
            extra_body="".join(f"{SPACER}<p>{text}</p>" for block, text in sorted(blocks.items()) if block),
        ))
    corpus = make_corpus(Path(folder) / "corpus", specs)
    out = Path(folder) / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, out, list(WIDE_FILINGS))
    return out


def brief(items):
    return [(item["ticker"], item["accession"], item["form"], item["filed"], item["passage_id"])
            for item in items]


def wide_item(accession, block, start=0):
    _, ticker, _, form, filed, _ = WIDE_FILINGS[accession]
    return (ticker, accession, form, filed, wide_id(accession, block, start))


class StoreScorerFrontTests(unittest.TestCase):
    def loaded(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = store.open_store(seam_store(folder.name))
        self.addCleanup(db.close)
        return db

    def test_the_loaded_store_has_the_tables_columns_and_values_the_scorer_queries(self):
        # DELIBERATE PIN, passes today: the store's shape is unchanged by S1b, so this passes
        # before the scorer exists, by design. It pins what the scorer relies on.
        db = self.loaded()
        # Tickers are the first of the catalog's list; an amendment keeps the base form and
        # is marked; filing dates are ISO text, so that they sort as dates.
        self.assertEqual(
            db.execute("SELECT accession, ticker, form, filed, is_amendment FROM filing ORDER BY accession").fetchall(),
            [(accession, ticker, form, filed, amended)
             for accession, (_, ticker, form, filed, amended) in sorted(SEAM_FILINGS.items())],
        )
        self.assertEqual(db.execute("SELECT DISTINCT typeof(filed), typeof(is_amendment) FROM filing").fetchall(),
                         [("text", "integer")])
        self.assertEqual([row[0] for row in db.execute("SELECT accession FROM filing ORDER BY filed, accession")],
                         [N_OLD, G_K, N_K, N_KA, N_Q])
        # Passages: one per prose block, with half-open offsets into block.text.
        expected = []
        for accession in sorted(SEAM_FILINGS):
            expected.append((passage_id(accession, 0, 0, len(SEAM_TEXTS[accession])), accession, 0, 0,
                             len(SEAM_TEXTS[accession]), SEAM_TEXTS[accession]))
            expected.append((passage_id(accession, 2, 0, len(EXHIBIT)), accession, 2, 0, len(EXHIBIT), EXHIBIT))
        self.assertEqual(db.execute(
            """SELECT p.passage_id, p.accession, p.block, p.start, p.end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start"""
        ).fetchall(), expected)
        # The shares the chance values are made of.
        self.assertEqual(db.execute(
            """SELECT f.ticker, COUNT(*) FROM passage AS p JOIN filing AS f USING (accession)
               GROUP BY f.ticker ORDER BY f.ticker"""
        ).fetchall(), [("GOOGL", 2), ("NVDA", 8)])
        # The keyword index holds each passage's text under its id.
        self.assertEqual(db.execute("SELECT passage_id, text FROM passage_fts ORDER BY passage_id").fetchall(),
                         sorted((row[0], row[5]) for row in expected))

    def test_any_word_search_over_all_companies_gives_the_items_the_scorer_reads(self):
        db = self.loaded()
        items = search.search_text(db, "export supply risks nvidia", None, None, k=10, mode="any")
        # N_OLD holds three of the words; the other three passages hold one each and tie, so
        # they follow in accession order. The amendment's passages hold none.
        self.assertEqual(
            [(item["ticker"], item["accession"], item["form"], item["filed"], item["passage_id"]) for item in items],
            [("NVDA", N_OLD, "10-K", "2025-02-26", passage_id(N_OLD, 0, 0, 25)),
             ("NVDA", N_K, "10-K", "2026-02-25", passage_id(N_K, 0, 0, 31)),
             ("NVDA", N_Q, "10-Q", "2026-05-20", passage_id(N_Q, 0, 0, 28)),
             ("GOOGL", G_K, "10-K", "2026-02-05", passage_id(G_K, 0, 0, 28))],
        )
        self.assertEqual(search.search_text(db, "export supply risks nvidia", None, None, k=10), [])
        for item in items:
            with self.subTest(passage=item["passage_id"]):
                accession, block, start, end = db.execute(
                    "SELECT accession, block, start, end FROM passage WHERE passage_id = ?",
                    (item["passage_id"],)).fetchone()
                self.assertEqual((accession, block, start, end),
                                 (item["accession"], 0, 0, len(SEAM_TEXTS[item["accession"]])))
        scoped = search.search_text(db, "export supply risks nvidia", ["GOOGL"], None, k=10, mode="any")
        self.assertEqual([item["accession"] for item in scoped], [G_K])
        # An amendment's passages are searchable like any other: nothing in the store or in
        # search leaves an amendment out, so SC3 has to skip amendments itself. (This replaces
        # an assertNotIn that the exact list above already implied.)
        amended = search.search_text(db, "amended cover", None, None, k=10, mode="any")
        self.assertEqual([(item["ticker"], item["accession"], item["form"], item["passage_id"]) for item in amended],
                         [("NVDA", N_KA, "10-K", passage_id(N_KA, 0, 0, 23))])
        self.assertEqual(db.execute("SELECT is_amendment FROM filing WHERE accession = ?", (N_KA,)).fetchone(), (1,))


class StoreScorerFrontWideTests(unittest.TestCase):
    """The same end on the wide store, which test_seam.py's second crossing test scores."""

    def loaded(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = store.open_store(wide_store(folder.name))
        self.addCleanup(db.close)
        return db

    def test_the_wide_store_has_unequal_passage_counts_a_cut_block_and_three_companies(self):
        # DELIBERATE PIN, passes today: the loader's output is not changed by the S1b scorer
        # and search atoms. It pins the numbers the wide crossing test's shares are made of.
        self.assertEqual((len(LONG_FIRST), len(LONG_BLOCK)), (LONG_CUT, LONG_END))
        self.assertEqual(LONG_FIRST.index("zirconium"), 41)
        db = self.loaded()
        self.assertEqual(
            db.execute("SELECT accession, ticker, form, filed, is_amendment FROM filing ORDER BY accession").fetchall(),
            [(accession, ticker, form, filed, amended)
             for accession, (_, ticker, _, form, filed, amended) in sorted(WIDE_FILINGS.items())],
        )
        # Per company in (filed, accession) order, which is the order SC3 works in.
        self.assertEqual(
            db.execute("SELECT ticker, accession FROM filing ORDER BY ticker, filed, accession").fetchall(),
            [("GOOGL", G_K), ("NVDA", N_OLD), ("NVDA", N_Q0), ("NVDA", N_K), ("NVDA", N_KA), ("NVDA", N_Q),
             ("TSLA", T_OLD), ("TSLA", T_K)],
        )
        # Blocks keep the extraction's numbering: tables are blocks 1 and 3 and have no text,
        # so a prose block's number is not its rank among prose blocks.
        self.assertEqual(
            db.execute("SELECT ordinal, kind, text IS NULL FROM block WHERE accession = ? ORDER BY ordinal",
                       (N_K,)).fetchall(),
            [(0, "prose", 0), (1, "table", 1), (2, "prose", 0), (3, "table", 1), (4, "prose", 0)],
        )
        self.assertEqual(db.execute("SELECT text FROM block WHERE accession = ? AND ordinal = 4", (N_K,)).fetchone(),
                         (LONG_BLOCK,))
        # Passages: half-open offsets into block.text; the long block gives two, cut at 1,400.
        expected = [
            (passage_id(accession, block, start, end), accession, block, start, end, text)
            for accession in sorted(WIDE_FILINGS)
            for block, start, end, text in wide_passages(accession)
        ]
        self.assertEqual(len(expected), 20)
        self.assertEqual(db.execute(
            """SELECT p.passage_id, p.accession, p.block, p.start, p.end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start"""
        ).fetchall(), expected)
        self.assertEqual(
            db.execute("SELECT block, start, end FROM passage WHERE accession = ? AND block = 4 ORDER BY start",
                       (N_K,)).fetchall(),
            [(4, 0, 1400), (4, 1400, 1531)],
        )
        # The shares the chance values are made of, by company and by filing. Counting
        # filings in place of passages would give 5, 2 and 1 of 8.
        self.assertEqual(dict(db.execute(
            """SELECT f.ticker, COUNT(*) FROM passage AS p JOIN filing AS f USING (accession)
               GROUP BY f.ticker"""
        ).fetchall()), WIDE_PASSAGES)
        self.assertEqual(dict(db.execute("SELECT accession, COUNT(*) FROM passage GROUP BY accession").fetchall()),
                         {N_OLD: 2, N_Q0: 2, N_K: 4, N_KA: 2, N_Q: 2, T_OLD: 3, T_K: 2, G_K: 3})
        self.assertEqual(db.execute("SELECT passage_id, text FROM passage_fts ORDER BY passage_id").fetchall(),
                         sorted((row[0], row[5]) for row in expected))
        # What the scorer's hand-worked ranks rest on: the three words weigh the same.
        for word in ("export", "supply", "risks"):
            with self.subTest(word=word):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM passage_fts WHERE passage_fts MATCH ?",
                                            (word,)).fetchone(), (3,))

    def test_any_word_search_on_the_wide_store_scoped_and_over_all_companies(self):
        db = self.loaded()
        query = "export supply risks tesla amd nvidia"
        # Over all companies: N_OLD holds three of the words. The six passages that hold one
        # tie and follow in accession, block order.
        self.assertEqual(brief(search.search_text(db, query, None, None, k=10, mode="any")), [
            wide_item(N_OLD, 0), wide_item(N_K, 0), wide_item(N_Q, 0),
            wide_item(T_OLD, 0), wide_item(T_OLD, 4), wide_item(T_K, 0), wide_item(G_K, 0),
        ])
        # Scoped to one company the list is that company's own first k, which is not the
        # first k over all companies with the others taken out: TSLA has nothing in the
        # first two above.
        self.assertEqual(brief(search.search_text(db, query, None, None, k=2, mode="any")),
                         [wide_item(N_OLD, 0), wide_item(N_K, 0)])
        self.assertEqual(brief(search.search_text(db, query, ["TSLA"], None, k=2, mode="any")),
                         [wide_item(T_OLD, 0), wide_item(T_OLD, 4)])
        self.assertEqual(brief(search.search_text(db, query, ["NVDA", "TSLA"], None, k=3, mode="any")),
                         [wide_item(N_OLD, 0), wide_item(N_K, 0), wide_item(N_Q, 0)])
        # A word of the long block's first passage finds that passage and not its neighbour
        # in the same block; the item says which filing, and the passage row says which
        # block and offsets (the consumer reads both).
        items = search.search_text(db, "nvidia buy zirconium", ["NVDA"], None, k=2, mode="any")
        self.assertEqual(brief(items), [wide_item(N_K, 4)])
        self.assertEqual(
            db.execute("SELECT accession, block, start, end FROM passage WHERE passage_id = ?",
                       (items[0]["passage_id"],)).fetchone(),
            (N_K, 4, 0, 1400),
        )
        # The item's text is a snippet from the first query word on, 300 code points at
        # most, so it is not the passage: a consumer that needs the passage's text has to
        # take block.text[start:end].
        self.assertEqual(items[0]["text"], LONG_FIRST[41:341])
        self.assertNotIn("Hafnium offtake", items[0]["text"])
        self.assertEqual(search.search_text(db, "tesla margins move", None, None, k=2, mode="any"), [])

    def test_all_word_search_over_all_companies_counts_what_the_scorer_records(self):
        db = self.loaded()
        # "risks" is in three passages, which tie; k cuts the list at two. This is the list
        # whose length the scorer records as all_words_results.
        self.assertEqual(brief(search.search_text(db, "risks", None, None, k=2)),
                         [wide_item(N_OLD, 0), wide_item(T_K, 0)])
        self.assertEqual(brief(search.search_text(db, "risks", None, None, k=10, mode="all")),
                         [wide_item(N_OLD, 0), wide_item(T_K, 0), wide_item(G_K, 0)])
        # Scoped to GOOGL the same query finds one, so a count taken with a company filter
        # differs from the count over all companies.
        self.assertEqual(brief(search.search_text(db, "risks", ["GOOGL"], None, k=2)), [wide_item(G_K, 0)])
        self.assertEqual(brief(search.search_text(db, "export supply risks", None, None, k=2)),
                         [wide_item(N_OLD, 0)])
        self.assertEqual(search.search_text(db, "export supply risks tesla amd nvidia", None, None, k=2), [])


if __name__ == "__main__":
    unittest.main()
