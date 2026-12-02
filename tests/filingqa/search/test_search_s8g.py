"""SE18 and SE19. Read a latest-filing restriction and resolve it per ticker."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search  # noqa: E402
from tests.support.s1b import build_store, filing  # noqa: E402


GOOGLE_QUESTION = "What does Google say about antitrust risk in its latest annual report?"
PERIOD_CASES = (
    ("the latest annual report for fiscal 2023", "FY2023"),
    ("Q2 2024 compared with the newest 10-Q", "2024-Q2"),
    ("latest quarter in 2024", "2024"),
)


class ReadLatestTests(unittest.TestCase):
    def test_google_question_and_other_examples(self):
        read_latest = search.read_latest
        for text, form in (
            (GOOGLE_QUESTION, "10-K"),
            ("in the most recent 10-Q", "10-Q"),
            ("its last quarterly report", "10-Q"),
            ("current fiscal year", "10-K"),
        ):
            with self.subTest(text=text):
                self.assertEqual(read_latest(text=text), {"form": form, "which": "latest"})

    def test_recency_words_and_filing_phrases_ignore_case(self):
        read_latest = search.read_latest
        phrases = {
            "10-K": ("annual report", "annual filing", "10-K", "form 10-K", "fiscal year",
                     "full-year report"),
            "10-Q": ("quarter", "quarterly report", "quarterly filing", "10-Q", "form 10-Q"),
        }
        for form, names in phrases.items():
            for name in names:
                for recency in ("latest", "most recent", "newest", "last", "current"):
                    # Two intervening words force "form 10-K/Q" to count as a whole target.
                    text = f"Compare the {recency.upper()} publicly available {name.upper()}."
                    with self.subTest(text=text):
                        self.assertEqual(read_latest(text), {"form": form, "which": "latest"})

    def test_gap_allows_zero_one_or_two_words_but_excludes_three(self):
        read_latest = search.read_latest
        for target, form in (("annual filing", "10-K"), ("quarterly filing", "10-Q")):
            for gap in ("", "published ", "publicly available "):
                text = f"latest {gap}{target}"
                with self.subTest(text=text):
                    self.assertEqual(read_latest(text), {"form": form, "which": "latest"})
            text = f"latest publicly available audited {target}"
            with self.subTest(text=text):
                self.assertIsNone(read_latest(text))

    def test_absent_reversed_and_partial_phrases(self):
        read_latest = search.read_latest
        for text in ("What is Apple's business?", "last year", "annual report", "most recent",
                     "annual report is current", "quarterly filing is latest", "lastly annual report",
                     "latest quarterly results", "outlast annual filing",
                     "latest annual reporting", "latest quarterfinal", "latest 10-Keeper"):
            with self.subTest(text=text):
                self.assertIsNone(read_latest(text))

    def test_explicit_period_anywhere_in_question_wins(self):
        read_latest = search.read_latest
        for text, period in PERIOD_CASES:
            with self.subTest(text=text, period=period):
                self.assertIsNone(read_latest(text))

    def test_non_year_number_does_not_suppress_latest(self):
        """DELIBERATE PIN. A product number does not identify a filing period."""
        text = "What does the latest annual report say about product 1234?"
        self.assertIsNone(search.read_period(text))
        self.assertEqual(search.read_latest(text), {"form": "10-K", "which": "latest"})

    def test_first_matching_phrase_wins_in_either_order(self):
        read_latest = search.read_latest
        for text, form in (("its newest quarter compared with its latest annual report", "10-Q"),
                           ("its latest annual report compared with its newest quarter", "10-K")):
            with self.subTest(text=text):
                self.assertEqual(read_latest(text), {"form": form, "which": "latest"})

    def test_read_period_on_latest_questions(self):
        """DELIBERATE PIN. Reading a relative phrase preserves the existing period grammar."""
        for text, period in (*PERIOD_CASES, (GOOGLE_QUESTION, None), ("in the most recent 10-Q", None),
                             ("its last quarterly report", None), ("current fiscal year", None),
                             ("What is Apple's business?", None), ("last year", None),
                             ("lastly annual report", None)):
            with self.subTest(text=text):
                self.assertEqual(search.read_period(text), period)


class LatestFilingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # AAA's older annual has a larger accession and a later period_end than either
        # same-day candidate. The newer amendment and quarterly filing are both ineligible.
        rows = [
            filing("0000000001-25-000099", "AAA", "10-K", "2025-02-03", []),
            filing("0000000001-25-000011", "AAA", "10-K", "2025-02-10", []),
            filing("0000000001-25-000012", "AAA", "10-K", "2025-02-10", []),
            filing("0000000001-25-000025", "AAA", "10-Q", "2025-05-10", []),
            filing("0000000001-25-000031", "AAA", "10-K/A", "2025-06-02", [], is_amendment=1),
            filing("0000000001-25-000032", "AAA", "10-Q/A", "2025-06-03", [], is_amendment=1),
            filing("0000000002-25-000001", "BBB", "10-K", "2025-01-15", []),
            filing("0000000002-25-000010", "BBB", "10-Q", "2025-05-08", []),
            filing("0000000002-25-000008", "BBB", "10-Q", "2025-05-08", []),
            filing("0000000002-25-000007", "BBB", "10-Q", "2025-04-01", []),
            filing("0000000003-25-000001", "CCC", "10-Q", "2025-07-01", []),
            filing("0000000004-25-000001", "DDD", "10-K/A", "2025-07-01", [], is_amendment=1),
        ]
        self.db = sqlite3.connect(build_store(Path(folder.name) / "store.sqlite", rows))
        self.addCleanup(self.db.close)
        # build_store seeds period_end with filed. Give the winners distinct row values,
        # including a SQL NULL, so deriving period_end from filed would be visible.
        with self.db:
            self.db.executemany("UPDATE filing SET period_end = ? WHERE accession = ?", [
                ("2024-12-31", "0000000001-25-000012"),
                (None, "0000000002-25-000001"),
                ("2025-03-31", "0000000001-25-000025"),
                ("2025-04-06", "0000000002-25-000010"),
            ])

    def test_annual_winners_by_filed_then_accession_per_requested_ticker(self):
        self.assertEqual(search.latest_filing(db=self.db, tickers=["BBB", "AAA"], form="10-K"), {
            "AAA": {"accession": "0000000001-25-000012", "filed": "2025-02-10",
                    "period_end": "2024-12-31"},
            "BBB": {"accession": "0000000002-25-000001", "filed": "2025-01-15",
                    "period_end": None},
        })

    def test_quarterly_winners_exclude_unrequested_tickers(self):
        """DELIBERATE PIN. The latest exact quarterly form excludes later amendments."""
        self.assertEqual(search.latest_filing(self.db, ["AAA", "BBB"], "10-Q"), {
            "AAA": {"accession": "0000000001-25-000025", "filed": "2025-05-10",
                    "period_end": "2025-03-31"},
            "BBB": {"accession": "0000000002-25-000010", "filed": "2025-05-08",
                    "period_end": "2025-04-06"},
        })

    def test_missing_tickers_and_tickers_without_exact_form_are_omitted(self):
        self.assertEqual(search.latest_filing(self.db, ["CCC", "DDD", "UNKNOWN", "BBB"], "10-K"), {
            "BBB": {"accession": "0000000002-25-000001", "filed": "2025-01-15",
                    "period_end": None},
        })

    def test_empty_ticker_list_returns_empty_mapping(self):
        self.assertEqual(search.latest_filing(self.db, [], "10-K"), {})
