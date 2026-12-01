"""Seam store_index, producing end: a store built by store.load has what index.build reads.

The index is made from five things of a store: each passage's id, its filing's accession,
ticker, form and period end, and the passage's own text, cut out of its block; the passages
are taken in (accession, block, start) order; and the store file's fingerprint is what ties
an index to it (design-v1-s2.md, B6 and IX1). This end states them on a store that the real
loader made, without building an index.

The store is defined here and is also what test_seam.py indexes and searches: four filings
of three companies, with different forms and period ends, so that no two context lines are
the same; one filing has a block long enough to be cut into two passages, so that passages
cannot be counted by blocks or by filings; one company has two tickers in the catalog.

Every test here is a DELIBERATE PIN: the loader is built, so each passes today. They pin
what `index.build` relies on and what a later change of the loader must not move.
"""
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402
from tests.support.s1b import passage_id  # noqa: E402

EXHIBIT = "End of the exhibit."
N_K = "0001045810-26-000021"    # NVDA 10-K, filed 2026-02-25, period ending 2026-01-25
N_Q = "0001045810-26-000030"    # NVDA 10-Q, filed 2026-05-20, period ending 2026-04-26
T_K = "0001318605-26-000009"    # TSLA 10-K, filed 2026-01-29, period ending 2025-12-31
G_K = "0001652044-26-000018"    # Alphabet (GOOGL,GOOG) 10-K, filed 2026-02-05, period ending 2025-12-31
# The long block: LONG_FIRST is 1,400 code points and ends a sentence, and no other sentence
# ends between offsets 1,200 and 1,500, so the block is cut at 1,400 and the space after the
# cut opens the second passage (design-v1-s1b.md, section 3.5).
LONG_FIRST = ("Hafnium offtake terms were renewed while zirconium came from two refiners"
              + " and ore lots were assayed" * 51 + ".")
LONG_REST = (" Smelter backlog at the second refiner delayed deliveries of sponge metal to the"
             " coating lines for most of the third fiscal period.")
LONG_BLOCK = LONG_FIRST + LONG_REST
LONG_CUT = 1400
LONG_END = 1531
FILINGS = {   # accession: (catalog tickers, store ticker, registrant, form, filed, period end)
    N_K: ("NVDA", "NVDA", "NVIDIA Corporation", "10-K", "2026-02-25", "2026-01-25"),
    N_Q: ("NVDA", "NVDA", "NVIDIA Corporation", "10-Q", "2026-05-20", "2026-04-26"),
    T_K: ("TSLA", "TSLA", "Tesla, Inc.", "10-K", "2026-01-29", "2025-12-31"),
    G_K: ("GOOGL,GOOG", "GOOGL", "Alphabet Inc.", "10-K", "2026-02-05", "2025-12-31"),
}
# Every filing page has its prose (block 0), a table (block 1) and the exhibit line
# (block 2); a further prose block follows a table of its own, so it is block 4.
BLOCKS = {   # accession: {block: prose text}, the exhibit line (block 2) left out
    N_K: {0: "export controls widened sharply", 4: LONG_BLOCK},
    N_Q: {0: "supply delays eased somewhat"},
    T_K: {0: "recall risks grew again", 4: "battery supply stayed tight"},
    G_K: {0: "advertising risks rose again"},
}
SPACER = "<table><tr><td>Note</td><td>Detail</td></tr></table>"
PASSAGES = 11   # N_K 4 (prose, exhibit, the long block's two), T_K 3, N_Q 2, G_K 2


def passages_of(accession, blocks=None):
    """(block, start, end, text) of the filing's passages, in block and start order."""
    rows = []
    for block, text in sorted({**(blocks or BLOCKS)[accession], 2: EXHIBIT}.items()):
        if text == LONG_BLOCK:
            rows.append((block, 0, LONG_CUT, LONG_FIRST))
            rows.append((block, LONG_CUT, LONG_END, LONG_REST))
        else:
            rows.append((block, 0, len(text), text))
    return rows


def expected_rows(blocks=None):
    """What index.build reads, written out from the constants above: (passage id, accession,
    ticker, form, period end, passage text) in (accession, block, start) order."""
    rows = []
    for accession in sorted(FILINGS):
        _, ticker, _, form, _, period_end = FILINGS[accession]
        for block, start, end, text in passages_of(accession, blocks):
            rows.append((passage_id(accession, block, start, end), accession, ticker, form, period_end, text))
    return rows


def context_text(row):
    """The text embedded for a passage (B6, `context-v1`): its context line and the passage."""
    _, _, ticker, form, period_end, text = row
    return f"{ticker} {form} period ending {period_end}. {text}"


def read_rows(store_path):
    """The same six columns, read from a store as IX1 says the index reads them."""
    with closing(sqlite3.connect(store_path)) as db:
        return db.execute(
            """SELECT p.passage_id, p.accession, f.ticker, f.form, f.period_end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p
               JOIN filing AS f ON f.accession = p.accession
               JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start""").fetchall()


def load_store(folder, blocks=None, name="store.sqlite"):
    """Load the four filings with store.load; return (the store's path, the load report)."""
    from tests.support.s1 import make_corpus, make_filing

    blocks = blocks or BLOCKS
    specs = []
    for accession, (tickers, _, registrant, form, filed, period_end) in FILINGS.items():
        specs.append(make_filing(
            accession, prose_text=blocks[accession][0], hidden=False, ticker=tickers, registrant=registrant,
            form=form, filed=filed, period_end=period_end,
            extra_body="".join(f"{SPACER}<p>{text}</p>"
                               for block, text in sorted(blocks[accession].items()) if block),
        ))
    corpus = make_corpus(Path(folder) / f"corpus-{name}", specs)
    out = Path(folder) / name
    with corpus.patched():
        report = store.load(corpus.extractions, out, list(FILINGS))
    return out, report


class StoreIndexFrontTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.path, self.report = load_store(self.folder)

    def test_the_loaded_store_has_every_column_the_index_reads_with_the_values_expected(self):
        """DELIBERATE PIN, passes today: id, accession, ticker, form, period end and text of
        every passage, in (accession, block, start) order."""
        rows = read_rows(self.path)
        self.assertEqual(rows, expected_rows())
        self.assertEqual(len(rows), PASSAGES)
        self.assertEqual(len({row[0] for row in rows}), PASSAGES)
        # No column the context line is made of is NULL or empty in a loaded store.
        for row in rows:
            for value in row:
                self.assertIs(type(value), str)
                self.assertNotEqual(value, "")

    def test_the_context_lines_are_those_written_out_by_hand(self):
        """DELIBERATE PIN, passes today: the test's own reading of what is embedded."""
        texts = [context_text(row) for row in read_rows(self.path)]
        self.assertEqual(texts[:2], [
            "NVDA 10-K period ending 2026-01-25. export controls widened sharply",
            "NVDA 10-K period ending 2026-01-25. End of the exhibit.",
        ])
        self.assertEqual(texts[2], "NVDA 10-K period ending 2026-01-25. " + LONG_FIRST)
        self.assertEqual(texts[3], "NVDA 10-K period ending 2026-01-25. " + LONG_REST)
        self.assertEqual(texts[4:6], [
            "NVDA 10-Q period ending 2026-04-26. supply delays eased somewhat",
            "NVDA 10-Q period ending 2026-04-26. End of the exhibit.",
        ])
        self.assertEqual(texts[6:], [
            "TSLA 10-K period ending 2025-12-31. recall risks grew again",
            "TSLA 10-K period ending 2025-12-31. End of the exhibit.",
            "TSLA 10-K period ending 2025-12-31. battery supply stayed tight",
            "GOOGL 10-K period ending 2025-12-31. advertising risks rose again",
            "GOOGL 10-K period ending 2025-12-31. End of the exhibit.",
        ])
        self.assertEqual(len(set(texts)), PASSAGES)   # no two passages embed the same text

    def test_a_long_block_is_two_passages_and_passages_are_not_counted_by_filings(self):
        """DELIBERATE PIN, passes today."""
        with closing(store.open_store(self.path)) as db:
            self.assertEqual(db.execute(
                "SELECT accession, COUNT(*) FROM passage GROUP BY accession ORDER BY accession").fetchall(),
                [(N_K, 4), (N_Q, 2), (T_K, 3), (G_K, 2)])
            self.assertEqual(db.execute(
                "SELECT start, end FROM passage WHERE accession = ? AND block = 4 ORDER BY start",
                (N_K,)).fetchall(), [(0, LONG_CUT), (LONG_CUT, LONG_END)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM filing").fetchone(), (4,))
            self.assertEqual(db.execute(
                "SELECT ticker, form, period_end FROM filing ORDER BY accession").fetchall(),
                [("NVDA", "10-K", "2026-01-25"), ("NVDA", "10-Q", "2026-04-26"),
                 ("TSLA", "10-K", "2025-12-31"), ("GOOGL", "10-K", "2025-12-31")])

    def test_the_fingerprint_is_the_sha256_of_the_store_file_and_the_load_report_s(self):
        """DELIBERATE PIN, passes today: what an index records as `store_sha256`."""
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(store.fingerprint(self.path), digest)
        self.assertEqual(self.report["store_sha256"], digest)

    def test_the_store_opens_read_only(self):
        """DELIBERATE PIN, passes today: reading a store to index it cannot change it."""
        with closing(store.open_store(self.path)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM passage")
        self.assertEqual(store.fingerprint(self.path), self.report["store_sha256"])

    def test_a_store_loaded_again_with_one_text_changed_is_another_file_with_the_other_ids_kept(self):
        """DELIBERATE PIN, passes today: a rebuilt store has a new fingerprint (B6), and a
        passage that did not move keeps its id."""
        changed = {**BLOCKS, T_K: {0: "recall costs fell again", 4: BLOCKS[T_K][4]}}
        other, report = load_store(self.folder, changed, "rebuilt.sqlite")
        self.assertNotEqual(report["store_sha256"], self.report["store_sha256"])
        self.assertEqual(store.fingerprint(other), report["store_sha256"])
        self.assertEqual(read_rows(other), expected_rows(changed))
        # The changed prose has the same length, so every id is the same and one text differs.
        self.assertEqual([row[0] for row in read_rows(other)], [row[0] for row in read_rows(self.path)])
        self.assertEqual(sum(old != new for old, new in zip(read_rows(self.path), read_rows(other))), 1)


if __name__ == "__main__":
    unittest.main()
