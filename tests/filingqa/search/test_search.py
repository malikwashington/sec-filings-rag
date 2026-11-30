import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_filing  # noqa: E402

SEARCH_KEYS = {"kind", "handle", "text", "ticker", "accession", "form", "filed", "passage_id"}
# The extractor starts a new prose block only at a table, so prose that must sit in a
# block of its own follows one.
BREAK = "<table><tr><td>break</td></tr></table>"


def passage_id(accession, block, start, end):
    return "P-" + hashlib.sha256(f"{accession}|{block}|{start}|{end}".encode()).hexdigest()[:16]


class SearchTestCase(unittest.TestCase):
    def loaded(self, folder, specs):
        corpus = make_corpus(Path(folder), specs)
        output = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [spec["accession"] for spec in specs])
        db = sqlite3.connect(output)
        self.addCleanup(db.close)
        return db

    def passages(self, db, block=0):
        return db.execute(
            "SELECT start, end FROM passage WHERE block=? ORDER BY start", (block,)
        ).fetchall()

    def assert_block_coverage(self, db, intervals, block=0):
        text = db.execute("SELECT text FROM block WHERE ordinal=?", (block,)).fetchone()[0]
        self.assertEqual(intervals[0][0] if intervals else 0, 0)
        self.assertEqual(intervals[-1][1] if intervals else 0, len(text))
        for (start, end), following in zip(intervals, intervals[1:] + [(len(text), len(text))]):
            self.assertLessEqual(start, end)
            self.assertEqual(end, following[0])
        self.assertEqual("".join(text[start:end] for start, end in intervals), text)


class BuildPassagesTests(SearchTestCase):
    def set_block_text(self, db, text, block=0):
        # The extractor never writes a run of whitespace or an empty prose block, so those
        # texts are put into the store's block row directly.
        changed = db.execute("UPDATE block SET text=? WHERE ordinal=? AND kind='prose'", (text, block))
        self.assertEqual(changed.rowcount, 1)
        db.commit()

    def run_builder(self, text, max_chars, expected, stored_directly=False):
        with tempfile.TemporaryDirectory() as folder:
            spec = make_filing(ACC1, prose_text="placeholder" if stored_directly else text, hidden=False)
            db = self.loaded(folder, [spec])
            if stored_directly:
                self.set_block_text(db, text)
            self.assertEqual(db.execute("SELECT text FROM block WHERE ordinal=0").fetchone(), (text,))
            made = search.build_passages(db, max_chars=max_chars)
            actual = self.passages(db)
            self.assertEqual(actual, expected)
            self.assertEqual(made, len(expected) + 1)  # "End of the exhibit." is block 2.
            self.assert_block_coverage(db, actual)
            for start, end in actual:
                self.assertLessEqual(end - start, max_chars)
                row = db.execute("SELECT passage_id FROM passage WHERE block=0 AND start=? AND end=?",
                                 (start, end)).fetchone()
                self.assertEqual(row, (passage_id(ACC1, 0, start, end),))

    def test_short_remainder_is_exactly_one_passage(self):
        self.run_builder("short. text", 20, [(0, 11)])

    def test_each_sentence_mark_cuts_after_the_last_end_in_the_last_fifth(self):
        for mark in (".", "?", "!"):
            with self.subTest(mark=mark):
                text = f"aa. bb. cc. dd. ee{mark} ff"
                self.run_builder(text, 20, [(0, 19), (19, 22)])

    def test_the_last_eligible_sentence_end_wins(self):
        self.run_builder("0123456789012345. A? tail", 20, [(0, 20), (20, 25)])

    def test_whitespace_after_a_cut_belongs_to_the_next_passage(self):
        self.run_builder("0123456789012345.   abcdef", 20, [(0, 17), (17, 26)], stored_directly=True)

    def test_no_eligible_sentence_end_uses_the_hard_limit(self):
        self.run_builder("abcdefghijklmnopqrstuvwxyz", 20, [(0, 20), (20, 26)])

    def test_offsets_are_unicode_code_points_not_utf8_bytes_or_utf16_units(self):
        text = "é🙂abcdefghijklmnopqrstuvwxyz"
        self.run_builder(text, 20, [(0, 20), (20, 28)])

    def test_empty_prose_makes_no_passage(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="placeholder", hidden=False)])
            self.set_block_text(db, "")
            self.assertEqual(search.build_passages(db, max_chars=20), 1)
            self.assertEqual(self.passages(db), [])
            self.assertEqual(db.execute("SELECT text FROM block WHERE ordinal=0").fetchone(), ("",))

    def test_default_limit_is_1500_code_points(self):
        for length, expected in ((1500, 1), (1501, 2)):
            with self.subTest(length=length), tempfile.TemporaryDirectory() as folder:
                db = self.loaded(folder, [make_filing(ACC1, prose_text="x" * length, hidden=False)])
                self.assertEqual(search.build_passages(db), expected + 1)
                intervals = self.passages(db)
                self.assertEqual(intervals, [(0, 1500)] if length == 1500 else [(0, 1500), (1500, 1501)])


class SearchTextTests(SearchTestCase):
    def test_word_splitting_lowercasing_and_and_semantics(self):
        with tempfile.TemporaryDirectory() as folder:
            matching = make_filing(ACC1, prose_text="prefix ALPHA beta 42 suffix", hidden=False)
            missing_one = make_filing(ACC2, prose_text="ALPHA beta only", hidden=False)
            db = self.loaded(folder, [matching, missing_one])
            search.build_passages(db)
            items = search.search_text(db, "  alpha,BETA_42! ", ["NVDA"], ["10-K"])
            self.assertEqual([(item["accession"], item["text"]) for item in items],
                             [(ACC1, "ALPHA beta 42 suffix")])

    def test_rank_precedes_accession_order(self):
        with tempfile.TemporaryDirectory() as folder:
            first = make_filing(ACC1, prose_text="alpha beta gamma delta", hidden=False)
            second = make_filing(ACC2, prose_text="alpha alpha gamma delta", hidden=False)
            db = self.loaded(folder, [first, second])
            search.build_passages(db)
            items = search.search_text(db, "alpha", ["NVDA"], ["10-K"])
            self.assertEqual([item["accession"] for item in items], [ACC2, ACC1])

    def test_equal_rank_is_ordered_by_accession_block_and_start(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(accession, prose_text="needle one", hidden=False,
                                 extra_body=BREAK + "<p>needle two</p>") for accession in (ACC2, ACC1)]
            db = self.loaded(folder, specs)
            search.build_passages(db)
            items = search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)
            self.assertEqual([(item["accession"], item["handle"].split("/")[1].split("@")[0])
                              for item in items],
                             [(ACC1, "0"), (ACC1, "4"), (ACC2, "0"), (ACC2, "4")])

    def test_equal_rank_within_one_block_is_ordered_by_start(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="needle " * 3, hidden=False)])
            search.build_passages(db, max_chars=7)
            items = search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)
            self.assertEqual([item["handle"] for item in items], [
                f"S-{ACC1}/0@0-7", f"S-{ACC1}/0@7-14", f"S-{ACC1}/0@14-20",
            ])

    def test_snippet_starts_at_first_query_word_moves_to_word_start_and_has_exact_shape(self):
        # FTS5 matches whole words, so the passage also holds "alpha" as a word; the first
        # occurrence of a query word is still the one inside "xxAlphAyy".
        text = "pre xxAlphAyy beta alpha tail"
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text=text, hidden=False)])
            search.build_passages(db)
            items = search.search_text(db, "beta alpha", ["NVDA"], ["10-K"], snippet_chars=5)
            self.assertEqual(items, [{
                "kind": "evidence", "handle": f"S-{ACC1}/0@4-9", "text": "xxAlp",
                "ticker": "NVDA", "accession": ACC1, "form": "10-K", "filed": "2026-02-25",
                "passage_id": passage_id(ACC1, 0, 0, len(text)),
            }])
            self.assertEqual(set(items[0]), SEARCH_KEYS)
            self.assertEqual(items[0]["text"], text[4:9])

    def test_snippet_is_clipped_at_passage_end_and_equals_the_block_slice(self):
        text = "pre xxAlphAyy alpha tail"
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text=text, hidden=False)])
            search.build_passages(db)
            item = search.search_text(db, "alpha", ["NVDA"], ["10-K"], snippet_chars=300)[0]
            self.assertEqual(item["handle"], f"S-{ACC1}/0@4-24")
            self.assertEqual(item["text"], "xxAlphAyy alpha tail")
            stored = db.execute("SELECT text FROM block WHERE ordinal=0").fetchone()[0]
            self.assertEqual(item["text"], stored[4:24])

    def test_snippet_length_and_handle_offsets_count_non_ascii_code_points(self):
        text = "é🙂 alpha éé"  # "alpha" stands as a word of its own so that FTS5 matches it
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text=text, hidden=False)])
            search.build_passages(db)
            item = search.search_text(db, "ALPHA", ["NVDA"], ["10-K"], snippet_chars=7)[0]
            self.assertEqual((item["handle"], item["text"]), (f"S-{ACC1}/0@3-10", "alpha é"))
            self.assertEqual(item["text"], text[3:10])

    def test_default_k_is_five_and_default_snippet_length_is_300(self):
        paragraphs = "".join(f"{BREAK}<p>needle word{index}</p>" for index in range(6))
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="needle zero", hidden=False,
                                                   extra_body=paragraphs)])
            search.build_passages(db)
            items = search.search_text(db, "needle", ["NVDA"], ["10-K"])
            self.assertEqual(len(items), 5)
            blocks = [int(item["handle"].split("/")[1].split("@")[0]) for item in items]
            self.assertEqual(blocks, [0, 4, 6, 8, 10])
            self.assertEqual(len(search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)), 7)

        with tempfile.TemporaryDirectory() as folder:
            text = "alpha " + "x" * 350
            db = self.loaded(folder, [make_filing(ACC1, prose_text=text, hidden=False)])
            search.build_passages(db)
            item = search.search_text(db, "alpha", ["NVDA"], ["10-K"])[0]
            self.assertEqual(item["text"], text[:300])
            self.assertEqual(len(item["text"]), 300)

    def test_query_with_no_letters_or_digits_returns_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="alpha beta", hidden=False)])
            search.build_passages(db)
            for query in ("", "?! ___ --"):
                with self.subTest(query=query):
                    self.assertEqual(search.search_text(db, query, ["NVDA"], ["10-K"]), [])


class SentenceCutQualificationTests(SearchTestCase):
    """Section 3.5: a passage ends after a mark only when whitespace or the block's end follows
    the mark and the mark's end lies in the last fifth of the window."""

    set_block_text = BuildPassagesTests.set_block_text
    run_builder = BuildPassagesTests.run_builder

    def test_a_mark_followed_by_a_letter_or_digit_is_not_a_cut(self):
        for mark in (".", "?", "!"):
            for following in ("x", "9", ")", ","):
                with self.subTest(mark=mark, following=following):
                    text = f"0123456789012345{mark}{following} tail more"
                    self.assertEqual(text[16], mark)
                    self.run_builder(text, 20, [(0, 20), (20, len(text))])

    def test_a_decimal_point_and_an_abbreviation_are_not_cuts(self):
        self.run_builder("Revenue rose to 215.9 billion dollars", 20, [(0, 20), (20, 37)])
        self.run_builder("Sales in the U.S.A rose sharply", 20, [(0, 20), (20, 31)])

    def test_the_later_unqualified_mark_does_not_hide_an_earlier_qualified_one(self):
        # "." at offset 16 is followed by a space; "!" at offset 18 is followed by a letter.
        self.run_builder("0123456789012345. !abc tail", 20, [(0, 17), (17, 27)])

    def test_a_qualified_mark_before_the_last_fifth_is_not_a_cut(self):
        for text in ("abc. efghijklmnopqrstuvwxyz", "0123456789012. 6789abcdefgh"):
            with self.subTest(text=text):
                self.run_builder(text, 20, [(0, 20), (20, 27)])

    def test_marks_ending_at_the_window_end_and_inside_the_last_fifth(self):
        # Marks whose end offsets are 20 (the window's end) and 18, both inside the last fifth.
        self.run_builder("0123456789012345678. tail", 20, [(0, 20), (20, 25)])
        self.run_builder("01234567890123456. abc tail", 20, [(0, 18), (18, 27)])


class RebuildPassagesTests(SearchTestCase):
    """Section 7: build_passages replaces any passages already in the store."""

    def test_a_second_build_leaves_no_stale_passage_or_duplicate_hit(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="needle " * 3, hidden=False)])
            self.assertEqual(search.build_passages(db, max_chars=7), 3 + 3)
            self.assertEqual(self.passages(db), [(0, 7), (7, 14), (14, 20)])
            self.assertEqual(len(search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)), 3)

            self.assertEqual(search.build_passages(db), 2)
            self.assertEqual(self.passages(db), [(0, 20)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM passage").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM passage_fts").fetchone()[0], 2)
            items = search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)
            self.assertEqual([item["handle"] for item in items], [f"S-{ACC1}/0@0-20"])

            self.assertEqual(search.build_passages(db), 2)
            self.assertEqual(len(search.search_text(db, "needle", ["NVDA"], ["10-K"], k=10)), 1)
            self.assertEqual(len(search.search_text(db, "exhibit", ["NVDA"], ["10-K"], k=10)), 1)


class TickerAndFormFilterTests(SearchTestCase):
    def test_only_the_asked_tickers_and_forms_are_searched(self):
        aapl, quarterly = "0000000001-26-000001", "0000000001-26-000002"
        with tempfile.TemporaryDirectory() as folder:
            specs = [
                make_filing(ACC1, prose_text="needle one", hidden=False),
                make_filing(aapl, ticker="AAPL", registrant="Apple Inc.", prose_text="needle two", hidden=False),
                make_filing(quarterly, ticker="AAPL", registrant="Apple Inc.", form="10-Q",
                            prose_text="needle six", hidden=False),
            ]
            db = self.loaded(folder, specs)
            search.build_passages(db)
            cases = [
                (["NVDA"], ["10-K"], [ACC1]),
                (["AAPL"], ["10-K"], [aapl]),
                (["AAPL"], ["10-Q"], [quarterly]),
                (["AAPL"], ["10-K", "10-Q"], [aapl, quarterly]),
                (["NVDA", "AAPL"], ["10-K"], [aapl, ACC1]),
                (["NVDA"], ["10-Q"], []),
                (["MSFT"], ["10-K"], []),
            ]
            for tickers, forms, expected in cases:
                with self.subTest(tickers=tickers, forms=forms):
                    items = search.search_text(db, "needle", tickers, forms, k=10)
                    self.assertEqual([item["accession"] for item in items], expected)
                    for item in items:
                        self.assertIn(item["ticker"], tickers)
                        self.assertIn(item["form"], forms)


if __name__ == "__main__":
    unittest.main()
