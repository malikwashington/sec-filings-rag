"""ST21 and ST22 (design-v1-s2.md, parts B2 and C, group R): the `company` table that `load`
fills from the catalog, and the nullable `passage.text_key` column with its index.

Rulings F16 to F21 of part F are followed where they differ from part C: the load report
gains no `companies` key (F16), a company without a name gets no row (F17), the rows are
inserted in order of ticker, then name (F18), `text_key` has no default clause (F19) and
`store_version` stays "1" (F20). The values `build_passages` writes into `text_key` are SE8's
and belong to the search tests (F21). Ruling F68: a name that is only whitespace is treated as
empty, so it gets no row either."""
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_extraction, make_filing  # noqa: E402
from tests.support.s1b import build_store, filing, passage_id  # noqa: E402

GOOGL_K = "0001652044-26-000018"
BAC_K = "0000070858-26-000010"
# Two registrants, one ticker, two names. The catalog lists BlackRock, Inc. first and its
# accession sorts first, while its name sorts second: neither order is the order of the rows.
BLK_INC = "0001364742-26-000009"
BLK_FINANCE = "0002012383-25-000005"
BRK_K = "0001067983-26-000007"
XOM_A = "0000034088-26-000011"         # two registrants, one ticker, one name
XOM_B = "0002000001-26-000003"
ODD_K = "0000000777-26-000001"         # its catalog company is ODD_CIK, not the accession's digits
ODD_CIK = 9990001
TSLA_K = "0001318605-26-000005"        # in the checked folder, never allowlisted

ODD_NAME = " Odd  Spacing co /NEW "    # kept as stored: the spaces, the case and the marker

# accession: (the catalog's ticker list, the ticker load gives, the catalog's name)
COMPANIES = {
    ACC1: ("NVDA", "NVDA", "NVIDIA Corporation"),
    ACC2: ("NVDA", "NVDA", "NVIDIA Corporation"),
    GOOGL_K: ("GOOGL,GOOG", "GOOGL", "Alphabet Inc."),
    BAC_K: ("BAC", "BAC", "BANK OF AMERICA CORP /DE/"),
    BLK_INC: ("BLK", "BLK", "BlackRock, Inc."),
    BLK_FINANCE: ("BLK", "BLK", "BlackRock Finance, Inc."),
    BRK_K: ("BRK.B", "BRK.B", "BERKSHIRE HATHAWAY INC"),
    XOM_A: ("XOM", "XOM", "EXXON MOBIL CORP"),
    XOM_B: ("XOM", "XOM", "EXXON MOBIL CORP"),
    ODD_K: ("ODD,ODDX", "ODD", ODD_NAME),
    TSLA_K: ("TSLA", "TSLA", "Tesla, Inc."),
}
EVERY_LOADED = [accession for accession in COMPANIES if accession != TSLA_K]
ALL_ROWS = [
    ("BAC", "BANK OF AMERICA CORP /DE/"),
    ("BLK", "BlackRock Finance, Inc."),
    ("BLK", "BlackRock, Inc."),
    ("BRK.B", "BERKSHIRE HATHAWAY INC"),
    ("GOOGL", "Alphabet Inc."),
    ("NVDA", "NVIDIA Corporation"),
    ("ODD", ODD_NAME),
    ("XOM", "EXXON MOBIL CORP"),
]
REPORT_KEYS = {"filings", "rows", "seconds", "bytes", "filings_without_figures", "units",
               "conflicts", "store_sha256"}
REPORT_TABLES = {"filing", "block", "row", "cell", "figure", "unit", "fact", "fact_figure",
                 "passage", "passage_fts", "meta"}
# name, type, notnull, default, primary-key position: the passage table as create_schema
# declares it before ST22 (read from today's schema, which ST22 leaves as it is).
FIVE_COLUMNS = [
    ("passage_id", "TEXT", 1, None, 1),
    ("accession", "TEXT", 1, None, 0),
    ("block", "INTEGER", 1, None, 0),
    ("start", "INTEGER", 1, None, 0),
    ("end", "INTEGER", 1, None, 0),
]
SIX_NAMES = ["passage_id", "accession", "block", "start", "end", "text_key"]
A_K = "0000000001-26-000001"
A_Q = "0000000001-26-000002"

# F17 and the exactness of the pair: accession: (ticker, the catalog's name)
NULL_NAME_K = "0000000101-26-000001"
EMPTY_NAME_K = "0000000102-26-000001"
HALF_NAMELESS_K = "0000000103-26-000001"   # one ticker, two registrants, one of them nameless
HALF_NAMED_K = "0000000104-26-000001"
CASE_LOWER_K = "0000000105-26-000001"      # one ticker, two names that differ only in case
CASE_UPPER_K = "0000000106-26-000001"
BLANK_NAME_K = "0000000107-26-000001"      # F68: a name that is only whitespace
BLANK_NAME = " \t\n "
NAMELESS = {
    NULL_NAME_K: ("NUL", None),
    EMPTY_NAME_K: ("EMP", ""),
    HALF_NAMELESS_K: ("HALF", None),
    HALF_NAMED_K: ("HALF", "Half Named Co"),
    CASE_LOWER_K: ("CASE", "Case Co"),
    CASE_UPPER_K: ("CASE", "CASE CO"),
    BLANK_NAME_K: ("BLANK", BLANK_NAME),
    ACC1: ("NVDA", "NVIDIA Corporation"),
}
NAMELESS_ROWS = [
    ("CASE", "CASE CO"),
    ("CASE", "Case Co"),
    ("HALF", "Half Named Co"),
    ("NVDA", "NVIDIA Corporation"),
]


def schema():
    db = sqlite3.connect(":memory:")
    store.create_schema(db)
    return db


def insert_passage(db, identity, accession=A_K, block=0, start=0, end=10):
    """The insert every caller makes today: the five present columns, by name."""
    db.execute("INSERT INTO passage (passage_id, accession, block, start, end) VALUES (?, ?, ?, ?, ?)",
               (identity, accession, block, start, end))


class S2TestCase(unittest.TestCase):
    def assert_has_company(self, db):
        self.assertEqual(
            db.execute("SELECT type FROM sqlite_master WHERE name = 'company'").fetchall(),
            [("table",)], "the store has no company table")

    def company_rows(self, db):
        self.assert_has_company(db)
        return db.execute("SELECT ticker, name FROM company ORDER BY ticker, name").fetchall()

    def company_rows_as_inserted(self, db):
        """`company` is an ordinary rowid table, so rowid order is the order of the inserts."""
        self.assert_has_company(db)
        return db.execute("SELECT ticker, name FROM company ORDER BY rowid").fetchall()

    def assert_has_text_key(self, db):
        self.assertIn("text_key", [row[1] for row in db.execute("PRAGMA table_info(passage)")],
                      "passage has no text_key column")

    def assert_plain_key_index(self, db):
        """`CREATE INDEX passage_by_key ON passage (text_key)`: not unique, not partial, the
        one column ascending in the default collation."""
        self.assertEqual(
            db.execute("SELECT type, tbl_name FROM sqlite_master WHERE name = 'passage_by_key'").fetchall(),
            [("index", "passage")])
        self.assertEqual([row[2] for row in db.execute("PRAGMA index_info(passage_by_key)")], ["text_key"])
        listed = {name: (unique, origin, partial)
                  for _, name, unique, origin, partial in db.execute("PRAGMA index_list(passage)")}
        self.assertEqual(listed["passage_by_key"], (0, "c", 0))
        key_columns = [(name, descending, collation)
                       for _, _, name, descending, collation, key in db.execute("PRAGMA index_xinfo(passage_by_key)")
                       if key]
        self.assertEqual(key_columns, [("text_key", 0, "BINARY")])


class CompanySchemaTests(S2TestCase):
    """ST21: `company (ticker TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY (ticker, name))`."""

    def setUp(self):
        self.db = schema()
        self.addCleanup(self.db.close)

    def test_create_schema_makes_company_with_ticker_then_name(self):
        """Two columns in this order, both TEXT NOT NULL, the primary key (ticker, name)."""
        self.assert_has_company(self.db)
        self.assertEqual(self.db.execute("PRAGMA table_info(company)").fetchall(), [
            (0, "ticker", "TEXT", 1, None, 1),
            (1, "name", "TEXT", 1, None, 2),
        ])

    def test_create_schema_leaves_company_empty(self):
        """create_schema fills nothing: the rows are load's."""
        self.assertEqual(self.company_rows(self.db), [])

    def test_a_ticker_may_have_two_names_and_a_name_two_tickers(self):
        """The key is the pair, so neither column is unique alone."""
        self.assert_has_company(self.db)
        rows = [("BLK", "BlackRock, Inc."), ("BLK", "BlackRock Finance, Inc."), ("BLK2", "BlackRock, Inc.")]
        self.db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", rows)
        self.assertEqual(self.company_rows(self.db), sorted(rows))

    def test_the_same_pair_twice_is_refused(self):
        """PRIMARY KEY (ticker, name)."""
        self.assert_has_company(self.db)
        self.db.execute("INSERT INTO company (ticker, name) VALUES ('XOM', 'EXXON MOBIL CORP')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO company (ticker, name) VALUES ('XOM', 'EXXON MOBIL CORP')")
        self.assertEqual(self.company_rows(self.db), [("XOM", "EXXON MOBIL CORP")])

    def test_a_null_ticker_or_a_null_name_is_refused(self):
        """Both columns are NOT NULL."""
        self.assert_has_company(self.db)
        for row in ((None, "EXXON MOBIL CORP"), ("XOM", None)):
            with self.subTest(row=row):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.db.execute("INSERT INTO company (ticker, name) VALUES (?, ?)", row)
        self.assertEqual(self.company_rows(self.db), [])


class CompanyLoadTests(S2TestCase):
    """ST21: `load` fills `company` from the catalog. One checked corpus of eleven filings and
    ten registrants serves every test; each test reads a store loaded from it."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        extraction, page = make_extraction(prose_text="Export controls widened sharply.", hidden=False)
        cls.corpus = make_corpus(Path(folder.name) / "corpus", [
            make_filing(accession, extraction=extraction, page=page, ticker=tickers, registrant=name)
            for accession, (tickers, _, name) in COMPANIES.items()
        ])
        with closing(sqlite3.connect(cls.corpus.catalog)) as catalog, catalog:
            # A company of the catalog that has no filing at all.
            catalog.execute("INSERT INTO companies VALUES (320193, 'Apple Inc.', 'AAPL')")
            # The odd filing's company is found through `filings.cik`. The company whose cik is
            # the first ten digits of that accession is another one, with no filing.
            odd_digits = int(ODD_K[:10])
            catalog.execute("UPDATE companies SET cik = ? WHERE cik = ?", (ODD_CIK, odd_digits))
            catalog.execute("UPDATE filings SET cik = ? WHERE accession = ?", (ODD_CIK, ODD_K))
            catalog.execute("INSERT INTO companies VALUES (?, 'Decoy Corp', 'DCOY')", (odd_digits,))
        cls.folder = Path(folder.name)
        cls.loaded = {}

    def load(self, name, allow):
        """The store loaded with this allowlist, and its report (loaded once per class)."""
        if name not in self.loaded:
            out = self.folder / f"{name}.sqlite"
            with self.corpus.patched():
                report = store.load(self.corpus.extractions, out, allow)
            self.loaded[name] = (out, report)
        out, report = self.loaded[name]
        db = store.open_store(out)
        self.addCleanup(db.close)
        return db, report

    def everything(self):
        return self.load("everything", EVERY_LOADED)

    def test_one_row_for_each_name_of_each_company_that_has_a_loaded_filing(self):
        """The whole table, exactly: (the ticker load gives, the catalog's name)."""
        db, report = self.everything()
        self.assertEqual(report["filings"], 10)
        self.assertEqual(self.company_rows(db), ALL_ROWS)

    def test_the_rows_are_inserted_in_order_of_ticker_then_name(self):
        """F18. Neither the catalog's order (NVIDIA first; BlackRock, Inc. before BlackRock
        Finance) nor the order of the accessions (the odd company first; the same BlackRock
        order) is the order of ticker, then name."""
        db, _ = self.everything()
        self.assertEqual(self.company_rows_as_inserted(db), ALL_ROWS)
        self.assertLess(BLK_INC, BLK_FINANCE)
        self.assertEqual(list(COMPANIES)[0], ACC1)
        self.assertEqual(min(EVERY_LOADED), ODD_K)

    def test_the_company_is_the_one_the_catalog_gives_the_filing(self):
        """The name comes through `filings.cik`, not from the digits of the accession."""
        db, _ = self.everything()
        with closing(sqlite3.connect(self.corpus.catalog)) as catalog:
            self.assertEqual(
                catalog.execute("SELECT name FROM companies WHERE cik = ?", (int(ODD_K[:10]),)).fetchall(),
                [("Decoy Corp",)])
        rows = self.company_rows(db)
        self.assertIn(("ODD", ODD_NAME), rows)
        self.assertNotIn("Decoy Corp", [name for _, name in rows])
        self.assertNotIn("DCOY", [ticker for ticker, _ in rows])

    def test_a_company_with_two_loaded_filings_has_one_row(self):
        db, _ = self.everything()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM filing WHERE ticker = 'NVDA'").fetchone()[0], 2)
        self.assertEqual([row for row in self.company_rows(db) if row[0] == "NVDA"],
                         [("NVDA", "NVIDIA Corporation")])

    def test_the_ticker_is_the_one_load_gives_the_companys_filings(self):
        """`GOOGL,GOOG` in the catalog is `GOOGL` in `filing`, and so in `company`: no row for
        the list as written and none for its second ticker."""
        db, _ = self.everything()
        tickers = {ticker for ticker, _ in self.company_rows(db)}
        self.assertEqual(tickers, {"BAC", "BLK", "BRK.B", "GOOGL", "NVDA", "ODD", "XOM"})
        self.assertEqual(tickers, {ticker for (ticker,) in db.execute("SELECT ticker FROM filing")})
        for accession in EVERY_LOADED:
            with self.subTest(accession=accession):
                _, ticker, name = COMPANIES[accession]
                self.assertEqual(
                    db.execute("""SELECT company.ticker, company.name FROM filing JOIN company USING (ticker)
                                  WHERE filing.accession = ? AND company.name = ?""",
                               (accession, name)).fetchall(),
                    [(ticker, name)])

    def test_the_name_is_the_catalogs_exactly_as_stored(self):
        """Nothing is trimmed, folded or cut: the state marker, the case, the punctuation and
        the spaces of `companies.name` are kept."""
        db, _ = self.everything()
        names = {name for _, name in self.company_rows(db)}
        for name in ("BANK OF AMERICA CORP /DE/", "Alphabet Inc.", "BlackRock Finance, Inc.",
                     "EXXON MOBIL CORP", ODD_NAME):
            with self.subTest(name=name):
                self.assertIn(name, names)
        with closing(sqlite3.connect(self.corpus.catalog)) as catalog:
            stored = {name for (name,) in catalog.execute("SELECT name FROM companies")}
        self.assertLessEqual(names, stored)

    def test_two_registrants_with_one_ticker_give_two_rows(self):
        db, _ = self.everything()
        self.assertEqual([row for row in self.company_rows(db) if row[0] == "BLK"],
                         [("BLK", "BlackRock Finance, Inc."), ("BLK", "BlackRock, Inc.")])

    def test_two_registrants_with_one_ticker_and_one_name_give_one_row(self):
        """The rows are the distinct pairs, so the load neither fails nor repeats the pair."""
        db, _ = self.everything()
        self.assertEqual(
            db.execute("SELECT accession FROM filing WHERE ticker = 'XOM' ORDER BY accession").fetchall(),
            [(XOM_A,), (XOM_B,)])
        self.assertEqual([row for row in self.company_rows(db) if row[0] == "XOM"],
                         [("XOM", "EXXON MOBIL CORP")])

    def test_a_company_with_no_loaded_filing_has_no_row(self):
        """Tesla's filing is in the checked folder and is not allowlisted; Apple has no filing
        in the catalog at all."""
        db, _ = self.everything()
        with closing(sqlite3.connect(self.corpus.catalog)) as catalog:
            self.assertEqual(
                catalog.execute("SELECT name FROM companies WHERE tickers IN ('TSLA', 'AAPL') ORDER BY name").fetchall(),
                [("Apple Inc.",), ("Tesla, Inc.",)])
        self.assertTrue((self.corpus.extractions / f"{TSLA_K}.json").is_file())
        rows = self.company_rows(db)
        self.assertNotIn("TSLA", [ticker for ticker, _ in rows])
        self.assertNotIn("AAPL", [ticker for ticker, _ in rows])
        self.assertEqual(len(rows), 8)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM company").fetchone()[0], 8)

    def test_a_smaller_allowlist_gives_only_its_own_companies(self):
        """Loaded: one of NVIDIA's two filings, one of BlackRock's two registrants, one of
        Exxon's two. The registrant that shares the ticker BLK but has no loaded filing has
        no row, although its ticker is in the store."""
        db, report = self.load("part", [XOM_B, ACC2, BLK_INC])
        self.assertEqual(report["filings"], 3)
        self.assertEqual(self.company_rows(db), [
            ("BLK", "BlackRock, Inc."),
            ("NVDA", "NVIDIA Corporation"),
            ("XOM", "EXXON MOBIL CORP"),
        ])

    def test_the_other_registrant_alone_gives_its_own_name(self):
        """The other side of the same boundary: only BlackRock Finance is loaded."""
        db, report = self.load("finance", [BLK_FINANCE])
        self.assertEqual(report["filings"], 1)
        self.assertEqual(self.company_rows(db), [("BLK", "BlackRock Finance, Inc.")])

    def test_the_report_keeps_its_present_keys(self):
        """DELIBERATE PIN. F16: the report has the eight keys it has today and no `companies`.
        `report["rows"]` has the eleven tables it has today and no key for `company` (B1.3);
        each count is still its table's."""
        db, report = self.everything()
        self.assertEqual(set(report), REPORT_KEYS)
        self.assertNotIn("companies", report)
        self.assertEqual(set(report["rows"]), REPORT_TABLES)
        for table in sorted(REPORT_TABLES):
            with self.subTest(table=table):
                self.assertEqual(report["rows"][table],
                                 db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        self.assertEqual(report["rows"]["filing"], 10)

    def test_store_version_stays_1(self):
        """DELIBERATE PIN. F20: a table and a column more are not a new store version."""
        db, _ = self.everything()
        self.assertEqual(db.execute("SELECT value FROM meta WHERE key = 'store_version'").fetchall(),
                         [("1",)])


class NamelessCompanyLoadTests(S2TestCase):
    """F17: a catalog company whose name is NULL or empty gets no `company` row and the load
    does not fail. F68: nor does one whose name is only whitespace. Also here: names that
    differ only in case are two names. One corpus of eight filings, loaded once."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        extraction, page = make_extraction(prose_text="Export controls widened sharply.", hidden=False)
        cls.corpus = make_corpus(Path(folder.name) / "corpus", [
            make_filing(accession, extraction=extraction, page=page, ticker=ticker, registrant=name)
            for accession, (ticker, name) in NAMELESS.items()
        ])
        cls.out = Path(folder.name) / "store.sqlite"
        cls.error = cls.report = None
        try:
            with cls.corpus.patched():
                cls.report = store.load(cls.corpus.extractions, cls.out, list(NAMELESS))
        except Exception as error:   # reported by each test, not as a class error
            cls.error = error

    def setUp(self):
        with closing(sqlite3.connect(self.corpus.catalog)) as catalog:
            self.assertEqual(
                catalog.execute("""SELECT f.accession, c.tickers, c.name FROM filings AS f
                                   JOIN companies AS c USING (cik) ORDER BY f.accession""").fetchall(),
                sorted((accession, ticker, name) for accession, (ticker, name) in NAMELESS.items()))
        self.assertIsNone(self.error, f"the load failed: {self.error!r}")
        self.db = store.open_store(self.out)
        self.addCleanup(self.db.close)

    def filings_of(self, ticker):
        return [accession for (accession,) in self.db.execute(
            "SELECT accession FROM filing WHERE ticker = ? ORDER BY accession", (ticker,))]

    def test_the_load_does_not_fail_and_loads_every_filing(self):
        self.assert_has_company(self.db)
        self.assertEqual(self.report["filings"], 8)
        self.assertEqual(
            [accession for (accession,) in self.db.execute("SELECT accession FROM filing ORDER BY accession")],
            sorted(NAMELESS))
        self.assertEqual(self.db.execute("SELECT COUNT(DISTINCT accession) FROM passage").fetchone()[0], 8)

    def test_a_company_with_a_null_name_has_no_row(self):
        rows = self.company_rows(self.db)
        self.assertEqual(self.filings_of("NUL"), [NULL_NAME_K])
        self.assertEqual([row for row in rows if row[0] == "NUL"], [])

    def test_a_company_with_an_empty_name_has_no_row(self):
        rows = self.company_rows(self.db)
        self.assertEqual(self.filings_of("EMP"), [EMPTY_NAME_K])
        self.assertEqual([row for row in rows if row[0] == "EMP"], [])

    def test_a_company_whose_name_is_only_whitespace_has_no_row(self):
        """F68: spaces, a tab and a line break are no name. The filing is loaded all the same.
        A name with spaces around its words is kept as stored (ODD_NAME above)."""
        with closing(sqlite3.connect(self.corpus.catalog)) as catalog:
            self.assertEqual(
                catalog.execute("SELECT name FROM companies WHERE tickers = 'BLANK'").fetchall(),
                [(BLANK_NAME,)])
        self.assertEqual(BLANK_NAME.strip(), "")
        self.assertNotEqual(BLANK_NAME.strip(" "), "")
        rows = self.company_rows(self.db)
        self.assertEqual(self.filings_of("BLANK"), [BLANK_NAME_K])
        self.assertEqual([row for row in rows if row[0] == "BLANK"], [])

    def test_a_nameless_registrant_leaves_the_named_one_of_its_ticker_alone(self):
        rows = self.company_rows(self.db)
        self.assertEqual(self.filings_of("HALF"), [HALF_NAMELESS_K, HALF_NAMED_K])
        self.assertEqual([row for row in rows if row[0] == "HALF"], [("HALF", "Half Named Co")])

    def test_names_that_differ_only_in_case_are_two_rows(self):
        """ST21: each distinct pair, the name exactly as stored."""
        rows = self.company_rows(self.db)
        self.assertEqual([row for row in rows if row[0] == "CASE"],
                         [("CASE", "CASE CO"), ("CASE", "Case Co")])

    def test_the_whole_table_has_no_nameless_row_and_is_in_order(self):
        self.assertEqual(self.company_rows(self.db), NAMELESS_ROWS)
        self.assertEqual(self.company_rows_as_inserted(self.db), NAMELESS_ROWS)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM company WHERE name IS NULL OR name = ''").fetchone()[0], 0)
        # F68: no row holds a name that is only whitespace.
        self.assertEqual([row for row in self.company_rows(self.db) if not row[1].strip()], [])


class TextKeyColumnTests(S2TestCase):
    """ST22: `passage.text_key TEXT`, nullable, after the five present columns."""

    def setUp(self):
        self.db = schema()
        self.addCleanup(self.db.close)

    def test_text_key_is_the_sixth_column_and_the_five_before_it_are_unchanged(self):
        """F19: `text_key TEXT` and no more: it may be NULL and has no default clause (a
        declared `DEFAULT NULL` is reported as the string "NULL"). design-v1-s1.md allows
        columns beyond the stated ones, so only the first six are compared."""
        columns = [(name, kind, notnull, default, key)
                   for _, name, kind, notnull, default, key in self.db.execute("PRAGMA table_info(passage)")]
        self.assertEqual(columns[:6], FIVE_COLUMNS + [("text_key", "TEXT", 0, None, 0)])

    def test_an_insert_naming_the_five_present_columns_leaves_null(self):
        """B1.4: the frozen tests and helpers insert passages this way."""
        self.assert_has_text_key(self.db)
        insert_passage(self.db, "P-one")
        self.assertEqual(
            self.db.execute(f"SELECT {', '.join(SIX_NAMES)} FROM passage").fetchall(),
            [("P-one", A_K, 0, 0, 10, None)])
        self.assertEqual(self.db.execute("SELECT passage_id FROM passage WHERE text_key IS NULL").fetchall(),
                         [("P-one",)])

    def test_a_key_can_be_written_and_read_back(self):
        self.assert_has_text_key(self.db)
        self.db.execute(
            "INSERT INTO passage (passage_id, accession, block, start, end, text_key) VALUES (?, ?, ?, ?, ?, ?)",
            ("P-one", A_K, 0, 0, 10, "K-0123456789abcdef"))
        insert_passage(self.db, "P-two", start=10, end=20)
        self.db.execute("UPDATE passage SET text_key = 'K-fedcba9876543210' WHERE passage_id = 'P-two'")
        self.assertEqual(self.db.execute("SELECT passage_id, text_key FROM passage ORDER BY passage_id").fetchall(),
                         [("P-one", "K-0123456789abcdef"), ("P-two", "K-fedcba9876543210")])

    def test_the_support_helpers_store_still_builds_and_has_null_keys(self):
        """tests/support/s1b.py writes passages with five named columns into create_schema's
        tables; every one of them has a NULL key."""
        with tempfile.TemporaryDirectory() as folder:
            path = build_store(Path(folder) / "store.sqlite", [
                filing(A_K, "AAA", "10-K", "2026-02-10", ["Tariff lithium exposure widened.", ("One. Two.", [4])]),
            ])
            db = store.open_store(path)
            self.addCleanup(db.close)
            self.assert_has_text_key(db)
            self.assertEqual(
                db.execute("SELECT passage_id, block, start, end, text_key FROM passage ORDER BY block, start").fetchall(),
                [(passage_id(A_K, 0, 0, 32), 0, 0, 32, None),
                 (passage_id(A_K, 1, 0, 4), 1, 0, 4, None),
                 (passage_id(A_K, 1, 4, 9), 1, 4, 9, None)])


class TextKeyIndexTests(S2TestCase):
    """ST22: `CREATE INDEX passage_by_key ON passage (text_key)`."""

    def setUp(self):
        self.db = schema()
        self.addCleanup(self.db.close)

    def test_create_schema_makes_the_index_on_text_key_alone(self):
        self.assert_plain_key_index(self.db)

    def test_many_passages_may_share_a_key_and_many_may_have_none(self):
        """The index is not unique: the same text in several filings has one key, and a
        passage without a key (NULL) is no clash either."""
        self.assert_has_text_key(self.db)
        for number, (accession, key) in enumerate([(A_K, "K-aaaaaaaaaaaaaaaa"), (A_Q, "K-aaaaaaaaaaaaaaaa"),
                                                   (A_K, None), (A_Q, None), (A_Q, "K-bbbbbbbbbbbbbbbb"),
                                                   (A_K, "K-aaaaaaaaaaaaaaaa")]):   # twice in one filing
            insert_passage(self.db, f"P-{number}", accession=accession, block=number)
            self.db.execute("UPDATE passage SET text_key = ? WHERE passage_id = ?", (key, f"P-{number}"))
        self.assertEqual(
            self.db.execute("SELECT passage_id, accession FROM passage "
                            "WHERE text_key = 'K-aaaaaaaaaaaaaaaa' ORDER BY passage_id").fetchall(),
            [("P-0", A_K), ("P-1", A_Q), ("P-5", A_K)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM passage WHERE text_key IS NULL").fetchone()[0], 2)

    def test_where_else_is_this_text_is_one_index_lookup(self):
        """B2: a search of passage by key uses passage_by_key and does not scan the table."""
        self.assert_has_text_key(self.db)
        plan = [row[3] for row in self.db.execute(
            "EXPLAIN QUERY PLAN SELECT passage_id, accession FROM passage WHERE text_key = ?",
            ("K-aaaaaaaaaaaaaaaa",))]
        self.assertTrue(any(re.match(r"SEARCH passage USING (COVERING )?INDEX passage_by_key\b", step)
                            for step in plan), plan)
        self.assertFalse(any(step.startswith("SCAN passage") for step in plan), plan)

    def test_a_loaded_store_has_the_column_the_index_and_the_company_table(self):
        """What create_schema makes is in the file `load` writes."""
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder) / "corpus", [
                make_filing(ACC1, prose_text="Export controls widened sharply.", hidden=False),
            ])
            out = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, out, [ACC1])
            db = store.open_store(out)
            self.addCleanup(db.close)
            self.assertEqual([row[1] for row in db.execute("PRAGMA table_info(passage)")][:6], SIX_NAMES)
            self.assert_plain_key_index(db)
            self.assertEqual(self.company_rows(db), [("NVDA", "NVIDIA Corporation")])


if __name__ == "__main__":
    unittest.main()
