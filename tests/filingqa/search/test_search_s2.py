"""SE7 to SE15 (design-v1-s2.md, part C, group R): text keys, name words, the period read from
a query and its boost, and collapsing of repeated passages, exact and near-duplicate.
Rulings F3, F4, F7, F11, F21, F44 to F60 and F70 to F75 of part F bear on this file; where a
ruling differs from part C the ruling is what is tested. Ruling F22 is open, so the parameters
of search_text are stated by calling it and are not inspected.

The stores here are written row by row by write_store below. It starts from
store.create_schema and adds what ST21 and ST22 will add when they are not there yet: the
table company (ticker, name) and the nullable column passage.text_key with its index. The
keys it writes are worked out in this file (key_of), not by search.text_key, so that a test
of search_text does not depend on SE7 or SE8.

Every passage that a query of these tests can find has the same number of words as the
others in its store and holds the query word once, so all of them tie on rank and come in
accession, block, start order (design-v1-s1.md section 3.5). The order of the candidates is
therefore known by construction.

A refusal that the design places "before any query" is checked with a trace on the
connection: no SQL statement may have run when the error is raised (assert_refused). The one
refusal that must first look at the store, "store has no text keys", may read the definition
of the passage table and nothing else (assert_no_text_keys).

A test marked DELIBERATE PIN passes before any S2 code: it pins behaviour that must not
change. Every other test fails until its atom is built.
"""
import hashlib
import inspect
import itertools
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1 import make_corpus, make_filing  # noqa: E402
from tests.support.s1b import passage_id  # noqa: E402

SEARCH_KEYS = {"kind", "handle", "text", "ticker", "accession", "form", "filed", "passage_id"}
NINE_FORMS = ["2024", "2024-early", "2024-mid", "2024-late", "2024-Q1", "2024-03",
              "from-2024-03", "FY2025", "FY2025-Q3"]
BAD_PERIODS = ["garbage", "", "2024-Q5", "2024-Q0", "2024-13", "2024-00", "from-2024-13",
               "from-2024", "FY2025-Q5", "FY2025-Q0", "2024-spring", "24", "Q1-2024",
               # Ruling F51. A year outside 2000 to 2039:
               "1999", "2040", "2040-Q1", "1999-12", "from-1999-03", "from-2040-01", "FY1999",
               "FY2045", "FY2040-Q1", "2100-early", "20245", "02024",
               # lower-case FY or Q, or another case of the fixed words:
               "fy2025", "Fy2025", "fy2025-Q3", "FY2025-q3", "2024-q1", "FROM-2024-03",
               "From-2024-03", "2024-Early", "2024-MID",
               # a month that is not two digits:
               "2024-3", "from-2024-3", "2024-003",
               # anything around the form:
               " 2024", "2024 ", "2024\n", "\t2024-Q1", "FY2025 ", " from-2024-03", "FY 2025",
               "2024 - Q1",
               # a mixture of two forms:
               "FY2025-03", "FY2025-early", "from-2024-Q1", "from-FY2025", "from-2024-03-Q1",
               "2024-Q1-early", "from-2024-early"]
# The first and last year of each form (ruling F51: 2000 to 2039).
EDGE_PERIODS = ["2000", "2039", "2000-early", "2039-mid", "2039-late", "2000-Q1", "2039-Q4",
                "2000-01", "2039-12", "from-2000-01", "from-2039-12", "FY2000", "FY2039",
                "FY2000-Q1", "FY2039-Q4"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def key_of(text):
    """SE7's rule, written out here so that the stores do not depend on search.text_key."""
    folded = re.sub(r"\s+", " ", text).strip().casefold()
    return "K-" + hashlib.sha256(folded.encode("utf-8")).hexdigest()[:16]


def filing(accession, ticker, form, filed, blocks, period_end="filed", is_amendment=0, keyed=True):
    """blocks: a prose text, or (text, [cut offsets]). period_end defaults to the filing date
    and may be None. keyed=False leaves the text_key of the filing's passages NULL; a string
    is written as the key of every passage of the filing, whatever its text."""
    return {"accession": accession, "ticker": ticker, "form": form, "filed": filed,
            "period_end": filed if period_end == "filed" else period_end,
            "is_amendment": is_amendment, "blocks": list(blocks), "keyed": keyed}


def stored_key(item, text):
    if isinstance(item["keyed"], str):
        return item["keyed"]
    return key_of(text) if item["keyed"] else None


def write_store(path, filings, companies=(), company_table=True, text_keys=True):
    """text_keys=False gives a store as it was before ST22: passage has no text_key column."""
    with closing(sqlite3.connect(path)) as db, db:
        store.create_schema(db)
        has_column = "text_key" in {row[1] for row in db.execute("PRAGMA table_info(passage)")}
        if text_keys:
            if not has_column:
                db.execute("ALTER TABLE passage ADD COLUMN text_key TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS passage_by_key ON passage (text_key)")
        elif has_column:
            db.execute("DROP INDEX IF EXISTS passage_by_key")
            db.execute("ALTER TABLE passage DROP COLUMN text_key")
        db.execute("CREATE TABLE IF NOT EXISTS company (ticker TEXT NOT NULL, name TEXT NOT NULL, "
                   "PRIMARY KEY (ticker, name))")
        db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", list(companies))
        if not company_table:
            db.execute("DROP TABLE company")
        for item in filings:
            accession = item["accession"]
            db.execute(
                """INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment,
                                       sec_url, page_sha256, extraction_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (accession, item["ticker"], item["form"], item["filed"], item["period_end"],
                 item["is_amendment"], f"https://www.sec.gov/Archives/{accession}.htm",
                 "0" * 64, "0" * 64),
            )
            for ordinal, block in enumerate(item["blocks"]):
                text, cuts = (block, []) if isinstance(block, str) else block
                db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                           (accession, ordinal, text))
                edges = [0, *cuts, len(text)]
                for start, end in zip(edges, edges[1:]):
                    identity = passage_id(accession, ordinal, start, end)
                    db.execute(
                        "INSERT INTO passage (passage_id, accession, block, start, end) "
                        "VALUES (?, ?, ?, ?, ?)", (identity, accession, ordinal, start, end))
                    if text_keys:
                        db.execute("UPDATE passage SET text_key = ? WHERE passage_id = ?",
                                   (stored_key(item, text[start:end]), identity))
                    db.execute("INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                               (identity, text[start:end]))
        db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
    return path


def evidence(source, text, block=0, word="alpha", start=0, end=None, **extra):
    """The item expected for the passage [start, end) of a block (the whole block by
    default) of the filing `source`, its snippet starting at `word`."""
    end = len(text) if end is None else end
    passage = text[start:end]
    offset = passage.lower().index(word)
    accession = source["accession"]
    return {"kind": "evidence", "handle": f"S-{accession}/{block}@{start + offset}-{end}",
            "text": passage[offset:], "ticker": source["ticker"], "accession": accession,
            "form": source["form"], "filed": source["filed"],
            "passage_id": passage_id(accession, block, start, end), **extra}


def accessions(items):
    return [item["accession"] for item in items]


class S2TestCase(unittest.TestCase):
    maxDiff = None

    def db(self, filings, companies=(), company_table=True, text_keys=True):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = sqlite3.connect(write_store(Path(folder.name) / "store.sqlite", filings, companies,
                                         company_table, text_keys))
        self.addCleanup(db.close)
        return db

    def assert_refused(self, db, message, *arguments, **options):
        """search_text raises ValueError(message) and has run no SQL statement by then."""
        statements = []
        db.set_trace_callback(statements.append)
        try:
            with self.assertRaises(ValueError) as caught:
                search.search_text(db, *arguments, **options)
        finally:
            db.set_trace_callback(None)
        self.assertEqual(str(caught.exception), message)
        self.assertEqual(statements, [], "a statement ran before the argument was refused")

    def assert_no_text_keys(self, db, *arguments, **options):
        """Ruling F75: search_text raises ValueError("store has no text keys") before any
        query. Finding out that the column is missing may take a statement about the passage
        table itself; none may touch the search index, the filings, the blocks or the
        companies."""
        statements = []
        db.set_trace_callback(statements.append)
        try:
            with self.assertRaises(ValueError) as caught:
                search.search_text(db, *arguments, **options)
        finally:
            db.set_trace_callback(None)
        self.assertEqual(str(caught.exception), "store has no text keys")
        for statement in statements:
            self.assertIsNone(re.search(r"\b(passage_fts|filing|block|company|match)\b", statement,
                                        re.IGNORECASE), f"a query ran before the refusal: {statement}")


# --- SE7 -----------------------------------------------------------------------------------

class TextKeyTests(unittest.TestCase):
    """SE7: text_key(text)."""

    def test_the_stated_example_and_its_exact_value(self):
        self.assertEqual(search.text_key("Risk  Factors\n"), search.text_key("risk factors"))
        self.assertEqual(search.text_key("risk factors"), "K-50b2472982edef6f")
        self.assertEqual(search.text_key("Risk  Factors\n"), "K-50b2472982edef6f")

    def test_shape_is_k_dash_and_sixteen_lowercase_hex_digits_the_first_of_the_digest(self):
        for text in ("risk factors", "Net Revenue rose 12%.", "x", "é🙂 alpha"):
            with self.subTest(text=text):
                key = search.text_key(text)
                self.assertIs(type(key), str)
                self.assertRegex(key, r"\AK-[0-9a-f]{16}\Z")
                digest = hashlib.sha256(text.casefold().encode("utf-8")).hexdigest()
                self.assertEqual(key, "K-" + digest[:16])
                self.assertNotEqual(key, "K-" + digest[-16:])

    def test_whitespace_runs_become_one_space_and_the_ends_are_stripped(self):
        expected = search.text_key("risk factors remain")
        for text in ("risk factors remain", "risk  factors   remain", "risk\tfactors\nremain",
                     "risk\r\nfactors \t remain", "  risk factors remain", "risk factors remain \n\n",
                     "\n\trisk factors remain\t", "risk factors remain"):
            with self.subTest(text=text):
                self.assertEqual(search.text_key(text), expected)

    def test_case_is_folded_with_casefold_not_lower(self):
        self.assertEqual(search.text_key("RISK Factors"), search.text_key("risk factors"))
        # casefold turns the sharp s into "ss"; lower would leave it.
        self.assertEqual(search.text_key("STRASSE"), search.text_key("straße"))
        self.assertEqual(search.text_key("straße"),
                         "K-" + hashlib.sha256(b"strasse").hexdigest()[:16])

    def test_the_digest_is_of_the_utf8_bytes(self):
        self.assertEqual(search.text_key("Café é🙂"),
                         "K-" + hashlib.sha256("café é🙂".encode("utf-8")).hexdigest()[:16])

    def test_nothing_else_is_normalised(self):
        base = search.text_key("risk factors 2024")
        # Ruling F4: digits are not masked. Punctuation and joined words stay different too.
        for other in ("risk factors 2025", "risk factors 2024.", "riskfactors 2024",
                      "risk factors, 2024", "risk-factors 2024", "risk factors 20 24"):
            with self.subTest(other=other):
                self.assertNotEqual(search.text_key(other), base)

    def test_an_empty_or_blank_text_has_the_key_of_the_empty_string(self):
        expected = "K-" + hashlib.sha256(b"").hexdigest()[:16]
        self.assertEqual(expected, "K-e3b0c44298fc1c14")
        for text in ("", " ", "\n\t  "):
            with self.subTest(text=text):
                self.assertEqual(search.text_key(text), expected)

    def test_the_helper_of_this_file_agrees_with_text_key(self):
        for text in ("Risk  Factors\n", " alpha steady text here.", "STRASSE straße", ""):
            with self.subTest(text=text):
                self.assertEqual(search.text_key(text), key_of(text))


# --- SE8 -----------------------------------------------------------------------------------

BP1 = "0000000061-26-000001"
BP2 = "0000000061-26-000002"
BP_SPLIT = "alpha steady text here. alpha steady text here. Beta  CLOSING words."
BP_FILINGS = (
    filing(BP1, "BPA", "10-K", "2026-01-05", [BP_SPLIT, "Alpha Steady   text here."], keyed=False),
    filing(BP2, "BPA", "10-K", "2026-01-06", ["alpha steady text here.", ""], keyed=False),
)


class BuildPassagesKeyTests(S2TestCase):
    """SE8: build_passages writes text_key on every passage it makes."""

    def rows(self, db):
        return db.execute(
            "SELECT p.passage_id, p.accession, p.block, p.start, p.end, p.text_key, b.text "
            "FROM passage AS p JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block "
            "ORDER BY p.accession, p.block, p.start").fetchall()

    def test_every_passage_gets_the_key_of_its_own_text(self):
        db = self.db(BP_FILINGS)
        self.assertEqual(db.execute("SELECT COUNT(text_key) FROM passage").fetchone()[0], 0)
        made = search.build_passages(db, max_chars=24)
        rows = self.rows(db)
        self.assertEqual(made, len(rows))
        self.assertEqual([(row[1], row[2], row[3], row[4]) for row in rows], [
            (BP1, 0, 0, 23), (BP1, 0, 23, 47), (BP1, 0, 47, 68),
            (BP1, 1, 0, 24), (BP1, 1, 24, 25), (BP2, 0, 0, 23),
        ])
        for identity, accession, block, start, end, key, text in rows:
            with self.subTest(passage=(accession, block, start)):
                self.assertEqual(key, key_of(text[start:end]))
                self.assertEqual(identity, passage_id(accession, block, start, end))
        keys = [row[5] for row in rows]
        # The same sentence four times, cut with and without a leading space and in another
        # case and spacing: one key. The other passages have their own.
        self.assertEqual(keys[0], "K-" + hashlib.sha256(b"alpha steady text here.").hexdigest()[:16])
        self.assertEqual(keys[1], keys[0])
        self.assertEqual(keys[5], keys[0])
        self.assertEqual(keys[2], key_of("beta closing words."))
        self.assertEqual(len(set(keys)), 4)

    def test_default_limit_and_a_second_build_leave_every_passage_keyed(self):
        db = self.db(BP_FILINGS)
        self.assertEqual(search.build_passages(db), 3)
        self.assertEqual(search.build_passages(db), 3)
        rows = self.rows(db)
        self.assertEqual(len(rows), 3)
        self.assertEqual([row[5] for row in rows],
                         [key_of(BP_SPLIT), key_of("alpha steady text here."),
                          key_of("alpha steady text here.")])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM passage_fts").fetchone()[0], 3)

    def test_a_store_made_by_load_has_a_key_on_every_passage(self):
        # Needs ST22 as well: the column is the store's.
        accession = "0001045810-26-000021"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        spec = make_filing(accession, prose_text="Export  Controls widened", hidden=False)
        corpus = make_corpus(Path(folder.name), [spec])
        out = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, out, [accession])
        db = sqlite3.connect(out)
        self.addCleanup(db.close)
        self.assertIn("text_key", {row[1] for row in db.execute("PRAGMA table_info(passage)")})
        rows = self.rows(db)
        self.assertEqual(len(rows), 2)
        for _, _, block, start, end, key, text in rows:
            with self.subTest(block=block):
                self.assertEqual(key, key_of(text[start:end]))


# --- SE9 -----------------------------------------------------------------------------------

NAME_COMPANIES = (
    ("XOM", "EXXON MOBIL CORP"),
    ("BRK.B", "BERKSHIRE HATHAWAY INC"),
    ("BAC", "BANK OF AMERICA CORP /DE/"),
    ("AMD", "ADVANCED MICRO DEVICES INC"),
    ("GOOGL", "Alphabet Inc."),
    ("LMT", "LOCKHEED MARTIN CORP /MD/"),
    ("MDX", "LOCKHEED MARTIN CORP /MD"),
    ("MDY", "LOCKHEED MARTIN CORP  /Md/  "),
    ("MID", "ALPHA /MD/ BETA INC"),
    ("BLK", "BlackRock, Inc."),
    ("BLK", "BlackRock Finance, Inc."),
    ("TWO", "ALPHA INC"),
    ("TWO", "BETA INC"),
    ("BK", "BANK OF NEW YORK MELLON CORP"),
    ("FRM", "THE COMPANY HOLDINGS INC"),
    ("ALL", "Inc Corp Corporation Co Company Companies The Of And Group Holdings Holding Ltd "
            "Plc LLC LP SA NV De New NY Com Zeta"),
)


class NameWordsTests(S2TestCase):
    """SE9: name_words(db, tickers)."""

    def names(self, tickers, companies=NAME_COMPANIES, company_table=True):
        return search.name_words(self.db([], companies, company_table), tickers)

    def test_the_stated_examples(self):
        result = self.names(["XOM"])
        self.assertIsInstance(result, frozenset)
        self.assertEqual(result, {"exxon", "mobil", "exxonmobil", "xom"})
        self.assertEqual(self.names(["BRK.B"]),
                         {"berkshire", "hathaway", "berkshirehathaway", "brk", "b", "brkb"})

    def test_tickers_none_gives_the_empty_set(self):
        result = self.names(None)
        self.assertIsInstance(result, frozenset)
        self.assertEqual(result, frozenset())
        self.assertEqual(self.names([]), frozenset())

    def test_company_form_words_are_dropped_and_words_are_lower_cased(self):
        self.assertEqual(self.names(["GOOGL"]), {"alphabet", "googl"})
        self.assertEqual(self.names(["FRM"]), {"frm"})
        # Every word of the fixed list is dropped; the one other word of the name stays.
        self.assertEqual(self.names(["ALL"]), {"zeta", "all"})

    def test_every_run_of_two_or_more_neighbouring_words_is_joined(self):
        self.assertEqual(self.names(["AMD"]), {
            "advanced", "micro", "devices", "advancedmicro", "microdevices",
            "advancedmicrodevices", "amd"})
        # Neighbours are counted after the form words are dropped: "of", "new" and "corp" go.
        self.assertEqual(self.names(["BK"]), {
            "bank", "york", "mellon", "bankyork", "yorkmellon", "bankyorkmellon", "bk"})

    def test_a_trailing_state_marker_is_removed(self):
        self.assertEqual(self.names(["BAC"]), {"bank", "america", "bankamerica", "bac"})
        # "md" is not a form word, so only removing the marker keeps it out.
        expected = {"lockheed", "martin", "lockheedmartin"}
        self.assertEqual(self.names(["LMT"]), expected | {"lmt"})
        self.assertEqual(self.names(["MDX"]), expected | {"mdx"})
        self.assertEqual(self.names(["MDY"]), expected | {"mdy"})

    def test_a_marker_that_is_not_at_the_end_stays(self):
        self.assertEqual(self.names(["MID"]),
                         {"alpha", "md", "beta", "alphamd", "mdbeta", "alphamdbeta", "mid"})

    def test_two_names_of_one_ticker_are_each_read_on_their_own(self):
        self.assertEqual(self.names(["BLK"]), {"blackrock", "finance", "blackrockfinance", "blk"})
        # Words of two different names are not neighbours: there is no "alphabeta".
        self.assertEqual(self.names(["TWO"]), {"alpha", "beta", "two"})

    def test_several_tickers_give_the_union_and_only_the_scoped_companies(self):
        self.assertEqual(self.names(["XOM", "GOOGL"]),
                         {"exxon", "mobil", "exxonmobil", "xom", "alphabet", "googl"})
        self.assertEqual(self.names(["GOOGL", "BRK.B"]), {
            "alphabet", "googl", "berkshire", "hathaway", "berkshirehathaway", "brk", "b", "brkb"})

    def test_a_ticker_with_no_row_gives_its_own_words_only(self):
        self.assertEqual(self.names(["TSLA"]), {"tsla"})
        self.assertEqual(self.names(["BF.B"]), {"bf", "b", "bfb"})
        self.assertEqual(self.names(["XOM", "TSLA"]), {"exxon", "mobil", "exxonmobil", "xom", "tsla"})

    def test_a_ticker_is_matched_exactly_as_stored(self):
        """Ruling F57: `xom` is not the stored `XOM`, so it has no company row."""
        self.assertEqual(self.names(["xom"]), {"xom"})
        self.assertEqual(self.names(["Xom"]), {"xom"})
        self.assertEqual(self.names(["brk.b"]), {"brk", "b", "brkb"})
        self.assertEqual(self.names(["googl", "Amd"]), {"googl", "amd"})
        self.assertEqual(self.names(["xom", "XOM"]), {"exxon", "mobil", "exxonmobil", "xom"})

    def test_a_store_with_no_company_table_gives_the_tickers_words_only(self):
        self.assertEqual(self.names(["XOM"], company_table=False), {"xom"})
        self.assertEqual(self.names(["BRK.B", "XOM"], company_table=False), {"brk", "b", "brkb", "xom"})
        self.assertEqual(self.names(None, company_table=False), frozenset())


# --- SE10 ----------------------------------------------------------------------------------

X1 = filing("0000000071-26-000001", "XOM", "10-K", "2026-02-01", ["Exxon Mobil said pipeline costs rose"])
X2 = filing("0000000071-26-000002", "XOM", "10-K", "2026-02-02", ["pipeline leak costs rose again sharply"])
X3 = filing("0000000071-26-000003", "XOM", "10-K", "2026-02-03", ["Exxon Mobil posted record profit again"])
C1 = filing("0000000072-26-000001", "CVX", "10-K", "2026-02-04", ["Exxon rival Chevron grew pipeline volumes"])
DROP_FILINGS = (X1, X2, X3, C1)
DROP_COMPANIES = (("XOM", "EXXON MOBIL CORP"), ("CVX", "CHEVRON CORP"))


class DropNamesTests(S2TestCase):
    """SE10: search_text(drop_names=...)."""

    def setUp(self):
        self.store = self.db(DROP_FILINGS, DROP_COMPANIES)

    def find(self, query, tickers, **options):
        options.setdefault("k", 10)
        return search.search_text(self.store, query, tickers, None, **options)

    def test_false_is_the_default_and_todays_behaviour(self):
        expected = [evidence(X1, X1["blocks"][0], word="exxon")]
        self.assertEqual(self.find("Exxon Mobil pipeline", ["XOM"]), expected)
        self.assertEqual(self.find("Exxon Mobil pipeline", ["XOM"], drop_names=False), expected)

    def test_name_words_are_not_searched_and_the_snippet_uses_the_words_searched(self):
        items = self.find("Exxon Mobil pipeline", ["XOM"], drop_names=True)
        # Without the names every word left must match: both "pipeline" passages, which tie.
        # X1's snippet now starts at "pipeline" (offset 17), not at "Exxon".
        self.assertEqual(items, [evidence(X1, X1["blocks"][0], word="pipeline"),
                                 evidence(X2, X2["blocks"][0], word="pipeline")])
        self.assertEqual(items[0]["handle"], f"S-{X1['accession']}/0@17-36")
        self.assertEqual(items[0]["text"], "pipeline costs rose")
        self.assertEqual(items, self.find("pipeline", ["XOM"]))

    def test_the_joined_name_and_the_ticker_are_name_words_too(self):
        expected = self.find("pipeline", ["XOM"])
        self.assertEqual(len(expected), 2)
        for query in ("ExxonMobil pipeline", "XOM pipeline", "xom EXXON mobil exxonmobil Pipeline"):
            with self.subTest(query=query):
                self.assertEqual(self.find(query, ["XOM"]), [])
                self.assertEqual(self.find(query, ["XOM"], drop_names=True), expected)

    def test_in_any_word_mode_a_passage_with_the_name_alone_is_no_longer_found(self):
        before = self.find("Exxon Mobil pipeline", ["XOM"], mode="any")
        self.assertEqual(sorted(accessions(before)),
                         [X1["accession"], X2["accession"], X3["accession"]])
        after = self.find("Exxon Mobil pipeline", ["XOM"], mode="any", drop_names=True)
        self.assertEqual(accessions(after), [X1["accession"], X2["accession"]])
        self.assertEqual(after, self.find("pipeline", ["XOM"], mode="any"))

    def test_when_every_word_is_a_name_word_nothing_is_removed(self):
        for mode in ("all", "any"):
            for query in ("Exxon Mobil", "exxonmobil XOM mobil", "xom"):
                with self.subTest(mode=mode, query=query):
                    self.assertEqual(self.find(query, ["XOM"], mode=mode, drop_names=True),
                                     self.find(query, ["XOM"], mode=mode))
        self.assertEqual(accessions(self.find("Exxon Mobil", ["XOM"], drop_names=True)),
                         [X1["accession"], X3["accession"]])

    def test_with_no_ticker_filter_there_are_no_name_words(self):
        plain = self.find("Exxon pipeline", None)
        self.assertEqual(accessions(plain), [X1["accession"], C1["accession"]])
        self.assertEqual(self.find("Exxon pipeline", None, drop_names=True), plain)
        self.assertEqual(self.find("xom chevron cvx pipeline", None, drop_names=True), [])

    def test_only_the_scoped_companies_names_are_removed(self):
        # Exxon is not Chevron's name: the word stays and the snippet starts at it.
        self.assertEqual(self.find("Exxon pipeline", ["CVX"], drop_names=True),
                         [evidence(C1, C1["blocks"][0], word="exxon")])
        self.assertEqual(self.find("Chevron CVX pipeline", ["CVX"], drop_names=True),
                         [evidence(C1, C1["blocks"][0], word="pipeline")])
        self.assertEqual(self.find("Chevron pipeline", ["XOM"], drop_names=True), [])
        # Two tickers in scope: the names of both go.
        both = self.find("Chevron Exxon Mobil pipeline", ["XOM", "CVX"], drop_names=True)
        self.assertEqual(both, self.find("pipeline", ["XOM", "CVX"]))
        self.assertEqual(len(both), 3)

    def test_a_query_with_no_word_still_returns_nothing(self):
        self.assertEqual(self.find("?! ___", ["XOM"], drop_names=True), [])
        self.assertEqual(self.find("", ["XOM"], drop_names=True), [])

    def test_a_store_with_no_company_table_drops_the_tickers_words_only(self):
        db = self.db(DROP_FILINGS, company_table=False)
        plain = search.search_text(db, "pipeline", ["XOM"], None, k=10)
        self.assertEqual(len(plain), 2)
        self.assertEqual(search.search_text(db, "xom pipeline", ["XOM"], None, k=10, drop_names=True),
                         plain)
        self.assertEqual(search.search_text(db, "Exxon pipeline", ["XOM"], None, k=10, drop_names=True),
                         [evidence(X1, X1["blocks"][0], word="exxon")])


# --- SE11 ----------------------------------------------------------------------------------

class ReadPeriodTests(unittest.TestCase):
    """SE11: read_period(text)."""

    def check(self, cases):
        for text, expected in cases.items():
            with self.subTest(text=text):
                result = search.read_period(text)
                self.assertEqual(result, expected)
                if expected is not None:
                    self.assertIs(type(result), str)

    def test_the_stated_examples(self):
        self.check({
            "in the first quarter of 2024": "2024-Q1",
            "the year ended May 2025": "2025-05",
            "received in March 2023": "from-2023-03",
            "early fiscal 2026": "FY2026",
            "fiscal third quarter of 2026": "FY2026-Q3",
            "its early-2024 blowout": "2024-early",
            "main risks": None,
        })

    def test_each_of_the_nine_forms_can_be_read(self):
        cases = {
            "What did revenue do in 2024?": "2024",
            "the outlook in early 2024": "2024-early",
            "guidance given in mid-2024": "2024-mid",
            "the recall of late 2024": "2024-late",
            "margins in Q1 2024": "2024-Q1",
            "the quarter ended March 31, 2024": "2024-03",
            "the plant fire of March 2024": "from-2024-03",
            "capital spending in fiscal 2025": "FY2025",
            "the third quarter of fiscal 2025": "FY2025-Q3",
        }
        self.assertEqual(list(cases.values()), NINE_FORMS)
        self.check(cases)

    def test_no_year_gives_none(self):
        self.check({"": None, "main risks": None, "the first quarter": None, "fiscal year": None,
                    "in March": None, "Q3 results": None, "revenue of 12,500 million": None})

    def test_the_year_is_from_2000_to_2039_and_stands_alone(self):
        self.check({
            "in 2000": "2000", "in 2039": "2039", "in 1999": None, "in 2040": None,
            "in 2100": None, "item 20245": None, "form x2024": None, "note 2024a": None,
            "2024": "2024", "(2024)": "2024", "FY1999": None, "FY2040": None,
        })

    def test_with_no_year_marked_fiscal_the_first_year_in_the_text_is_the_one_read(self):
        self.check({
            "compare 2023 with the first quarter of 2024": "2023",
            "in the first quarter of 2024 and all of 2025": "2024-Q1",
            "received in March 2023 and again in 2024": "from-2023-03",
            "from 1999 to 2021": "2021",
        })

    def test_fiscal_years(self):
        self.check({
            "fiscal 2025": "FY2025", "Fiscal Year 2025": "FY2025", "FISCAL 2025": "FY2025",
            "FY 2025": "FY2025", "FY2025": "FY2025", "fy2025": "FY2025", "in FY2031 guidance": "FY2031",
            "by the end of fiscal 2027": "FY2027", "late fiscal 2025": "FY2025",
            "fiscal: 2025": "FY2025",
        })

    def test_a_year_marked_fiscal_is_preferred_over_a_bare_year_wherever_each_stands(self):
        """Ruling F60(a): `fiscal 2025`, `FY2025` and `FY 2025` are marked fiscal."""
        self.check({
            "FY2025 results": "FY2025",
            # The fiscal year stands first.
            "FY2025 results versus 2023": "FY2025",
            "FY 2025 margins against those of 2023": "FY2025",
            "fiscal 2025 results versus 2023": "FY2025",
            "between fiscal 2025 and March 2026": "FY2025",
            # The bare year stands first.
            "2023 results versus FY2025": "FY2025",
            "2023 margins against those of FY 2025": "FY2025",
            "in 2023 and fiscal 2025": "FY2025",
            "from 2021 through 2023, then fy2025": "FY2025",
            # The quarter read is the one that stands before the fiscal year.
            "the first quarter of 2023 was weaker than all of fiscal 2025": "FY2025",
            "all of 2023 was weaker than the second quarter of fiscal 2025": "FY2025-Q2",
            "all of 2023 was weaker than Q3 FY2025": "FY2025-Q3",
            "Q3 FY2025 was weaker than all of 2023": "FY2025-Q3",
            # Of two years marked fiscal the first is read.
            "fiscal 2026 against fiscal 2025": "FY2026",
            "FY2026 against FY2025 and 2024": "FY2026",
            "2024 against FY2026 and FY2025": "FY2026",
        })

    def test_marked_fiscal_is_fiscal_or_fy_up_to_thirty_characters_before_the_year(self):
        """Ruling F70: what F60(a) calls a year marked fiscal is SE11's own rule, `fiscal` or
        `fy` up to 30 characters before the year with no full stop, question mark, comma or
        semicolon between. A year so marked is preferred over a bare year that stands first."""
        def gap(length):
            return " " + "x" * (length - 2) + " "

        self.check({
            "2023 versus fiscal year 2025": "FY2025",
            "2023 versus FY year 2025": "FY2025",
            "results of 2023 against the fiscal year that closed in 2025": "FY2025",
            "2023 versus the second quarter of fiscal year 2025": "FY2025-Q2",
            "2023 against fiscal" + gap(30) + "2025": "FY2025",
            "2023 against fy" + gap(30) + "2025": "FY2025",
            # One character further and 2025 is a bare year too: the first year is read.
            "2023 against fiscal" + gap(31) + "2025": "2023",
            "2023 against fy" + gap(31) + "2025": "2023",
            # A mark between the word and the year cuts the reading, as in SE11.
            "2023 against fiscal, 2025": "2023",
            "2023 against the fiscal year; 2025": "2023",
            "the first quarter of 2023. Fiscal? 2025": "2023-Q1",
        })

    def test_a_month_wins_over_a_fiscal_year_that_stands_later(self):
        """Ruling F71: a month reading wins over everything, as designed. F60(a) chooses
        between a fiscal year and a bare year only, and a year with a month is not bare."""
        self.check({
            "in March 2023 and again in fiscal 2025": "from-2023-03",
            "received in March 2023, then FY2025": "from-2023-03",
            "on March 5, 2023 and in FY 2025": "from-2023-03",
            "in March 2023 versus fiscal year 2025": "from-2023-03",
            "the quarter ended March 31, 2023 against the third quarter of fiscal 2025": "2023-03",
            "the year ended May 2023 and fiscal 2025": "2023-05",
            # Without the month the same sentences read the fiscal year (F60(a)).
            "in 2023 and again in fiscal 2025": "FY2025",
            "the quarter of 2023 against the third quarter of fiscal 2025": "FY2025-Q3",
        })

    def test_calendar_quarters(self):
        self.check({
            "first quarter of 2024": "2024-Q1", "second quarter 2024": "2024-Q2",
            "Third Quarter of 2025": "2025-Q3", "the fourth quarter of 2023": "2023-Q4",
            "1st quarter of 2024": "2024-Q1", "2nd quarter of 2024": "2024-Q2",
            "3rd quarter of 2025": "2025-Q3", "4th quarter 2023": "2023-Q4",
            "Q1 2024": "2024-Q1", "q2 2024": "2024-Q2", "Q3 of 2024": "2024-Q3",
            "in Q4 2030": "2030-Q4", "the first three months of 2025": "2025-Q1",
            "first quarter - 2024": "2024-Q1",
            "Q5 2024": "2024", "fifth quarter of 2024": "2024", "2024 first quarter": "2024",
        })

    def test_fiscal_quarters(self):
        self.check({
            "fiscal third quarter of 2026": "FY2026-Q3",
            "second quarter of fiscal 2025": "FY2025-Q2",
            "4th quarter of fiscal year 2024": "FY2024-Q4",
            "first quarter of FY 2025": "FY2025-Q1",
            "Q2 fiscal 2025": "FY2025-Q2",
            "Q3 FY2025": "FY2025-Q3",
            "Q4 FY 2025": "FY2025-Q4",
            "the first three months of fiscal 2025": "FY2025-Q1",
            # Ruling F60(b).
            "Q2 of fiscal 2025": "FY2025-Q2",
            "Q1 of fiscal year 2026": "FY2026-Q1",
            "Q4 of the year 2024": "2024-Q4",
        })

    def test_every_month_is_read_and_a_bare_month_is_an_event(self):
        cases = {}
        for number, month in enumerate(MONTHS, start=1):
            cases[f"announced in {month} 2031"] = f"from-2031-{number:02d}"
            cases[f"the quarter ended {month.upper()} 2031"] = f"2031-{number:02d}"
        self.check(cases)

    def test_a_month_is_read_by_its_full_name_only(self):
        """Ruling F56: a shortened month name is not a month, so the year is read alone."""
        cases = {"in Mar 2024": "2024", "ended Sep 2024": "2024", "in Sept 2024": "2024",
                 "quarter ended Sept 30, 2024": "2024", "as of Dec 31, 2025": "2025",
                 "announced in Jan. 2025": "2025", "the Mar. 2024 quarter": "2024",
                 "the year ended May 2025": "2025-05"}
        for month in MONTHS:
            if len(month) > 3:
                cases[f"announced in {month[:3]} 2031"] = "2031"
                cases[f"the quarter ended {month[:3].upper()} 2031"] = "2031"
                cases[f"three months ended {month[:3]} 30, 2031"] = "2031"
        self.check(cases)

    def test_a_month_with_a_day_and_the_words_that_make_it_an_ended_month(self):
        self.check({
            "on March 5, 2024": "from-2024-03",
            "on March 15,  2024": "from-2024-03",
            "three months ended September 30, 2024": "2024-09",
            "the year ending June 2024": "2024-06",
            "at the end of September 2025": "2025-09",
            "As of December 31, 2025": "2025-12",
            "as of the December 31, 2025": "2025-12",
            "ended the March 2024": "2024-03",
            "the March 2024 quarter": "2024-03",
            "the June 30, 2025 quarter": "2025-06",
            "the March 2024 results": "from-2024-03",
            "ended in March 2024": "from-2024-03",
        })

    def test_a_month_that_is_not_just_before_the_year_is_not_read(self):
        self.check({"in March of 2024": "2024", "March, 2024": "2024", "March the 5th 2024": "2024",
                    "on March 5 2024": "2024", "ended March 31 2024": "2024"})

    def test_a_month_wins_over_fiscal_quarter_and_part(self):
        self.check({
            "fiscal year ended January 2025": "2025-01",
            "the fiscal first quarter ended April 30, 2025": "2025-04",
            "first quarter, which began in January 2025": "from-2025-01",
            "in early March 2024": "from-2024-03",
            "fiscal March 2024": "from-2024-03",
        })

    def test_parts_of_a_year(self):
        self.check({
            "early 2024": "2024-early", "the start of 2024": "2024-early",
            "spring 2024": "2024-early", "winter 2024": "2024-early",
            "mid 2024": "2024-mid", "mid-2024": "2024-mid", "summer 2024": "2024-mid",
            "late 2024": "2024-late", "late-2024": "2024-late", "by the end of 2024": "2024-late",
            "autumn 2024": "2024-late", "Fall 2024": "2024-late",
            "early  2024": "2024-early", "early - 2024": "2024-early",
            "early in 2024": "2024", "the fall of 2024": "2024", "earlier 2024": "2024",
        })

    def test_fiscal_wins_over_a_quarter_alone_and_a_quarter_over_a_part(self):
        self.check({
            "early fiscal 2026": "FY2026",
            "end of fiscal 2026": "FY2026",
            "late in the first quarter of 2024": "2024-Q1",
            "early Q2 2024": "2024-Q2",
        })

    def test_how_far_before_the_year_each_word_may_stand(self):
        def gap(length):
            return " " + "x" * (length - 2) + " "

        self.assertEqual((len(gap(30)), len(gap(10))), (30, 10))
        self.check({
            "fiscal" + gap(30) + "2024": "FY2024",
            "fiscal" + gap(31) + "2024": "2024",
            "fy" + gap(30) + "2024": "FY2024",
            "fy" + gap(31) + "2024": "2024",
            "first quarter" + gap(20) + "2024": "2024-Q1",
            "first quarter" + gap(21) + "2024": "2024",
            # Ruling F60(b): twenty characters after Q1 to Q4, as after a quarter in words.
            "q3" + gap(10) + "2024": "2024-Q3",
            "q3" + gap(11) + "2024": "2024-Q3",
            "q3" + gap(20) + "2024": "2024-Q3",
            "q3" + gap(21) + "2024": "2024",
            "first three months" + gap(12) + "2024": "2024-Q1",
            "first three months" + gap(13) + "2024": "2024",
        })
        # " of fiscal " is eleven characters: enough after "Q2" and after "quarter" alike.
        self.check({"Q2 of fiscal 2025": "FY2025-Q2", "second quarter of fiscal 2025": "FY2025-Q2"})

    def test_a_full_stop_question_mark_comma_or_semicolon_cuts_the_reading(self):
        cases = {}
        for mark in ".?,;":
            cases[f"fiscal{mark} 2024"] = "2024"
            cases[f"the first quarter{mark} 2024"] = "2024"
            cases[f"q3{mark} 2024"] = "2024"
            cases[f"first three months{mark} 2024"] = "2024"
            cases[f"fiscal first quarter{mark} 2024"] = "2024"
        self.check(cases)

    def test_every_period_read_is_one_period_filings_accepts(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store.create_schema(db)
        for text in ("in 2024", "early 2024", "mid-2024", "late 2024", "Q1 2024", "ended March 31, 2024",
                     "in March 2024", "fiscal 2025", "third quarter of fiscal 2025", "FY2039", "in 2000"):
            with self.subTest(text=text):
                self.assertEqual(search.period_filings(db, "NONE", search.read_period(text)), [])


# --- SE12 ----------------------------------------------------------------------------------

def cal(number, form, filed, period_end, is_amendment=0):
    return filing(f"0000000007-{number}", "CAL", form, filed, ["gamma delta words here"],
                  period_end=period_end, is_amendment=is_amendment)


# A company whose year ends in December. The accession numbers are not in filing order.
C_K23 = cal("24-000050", "10-K", "2024-02-15", "2023-12-31")
C_8K2 = cal("24-000030", "8-K", "2024-03-20", "2024-03-19")
C_8K = cal("24-000040", "8-K", "2024-03-20", "2024-03-18")
C_Q1 = cal("24-000020", "10-Q", "2024-05-02", "2024-03-31")
C_NULL = cal("24-000010", "8-K", "2024-07-15", None)
C_Q2 = cal("24-000060", "10-Q", "2024-08-01", "2024-06-30")
C_Q3 = cal("24-000005", "10-Q", "2024-10-31", "2024-09-30")
C_K24 = cal("25-000002", "10-K", "2025-02-14", "2024-12-31")
C_KA = cal("25-000001", "10-K", "2025-04-30", "2024-12-31", is_amendment=1)
C_Q1B = cal("25-000003", "10-Q", "2025-05-01", "2025-03-31")
CAL_FILINGS = [C_K23, C_8K2, C_8K, C_Q1, C_NULL, C_Q2, C_Q3, C_K24, C_KA, C_Q1B]


def other(ticker, number, form, filed, period_end):
    return filing(f"00000000{number}", ticker, form, filed, ["gamma delta words here"],
                  period_end=period_end)


# A company whose year ends in late January, named by where it ends or where it starts.
J_K24 = other("JAN", "08-24-000001", "10-K", "2024-02-21", "2024-01-28")
J_Q1 = other("JAN", "08-24-000002", "10-Q", "2024-05-29", "2024-04-28")
J_Q2 = other("JAN", "08-24-000003", "10-Q", "2024-08-28", "2024-07-28")
J_Q3 = other("JAN", "08-24-000004", "10-Q", "2024-11-20", "2024-10-27")
J_K25 = other("JAN", "08-25-000001", "10-K", "2025-02-26", "2025-01-26")
J_Q1B = other("JAN", "08-25-000002", "10-Q", "2025-05-28", "2025-04-27")
J_K26 = other("JAN", "08-26-000001", "10-K", "2026-02-25", "2026-01-25")
# A company with one annual report, for a year that ended in September.
S_K24 = other("SEP", "09-24-000001", "10-K", "2024-11-01", "2024-09-28")
S_Q0 = other("SEP", "09-25-000001", "10-Q", "2025-08-01", "2025-06-28")
S_Q = other("SEP", "09-26-000001", "10-Q", "2026-01-30", "2025-12-27")
# A company that moved its year end from January to December.
G_K24 = other("CHG", "12-24-000001", "10-K", "2024-03-01", "2024-01-28")
G_K25 = other("CHG", "12-25-000001", "10-K", "2025-03-01", "2025-01-26")
G_Q = other("CHG", "12-25-000002", "10-Q", "2025-11-01", "2025-09-30")
G_K25B = other("CHG", "12-26-000001", "10-K", "2026-02-01", "2025-12-31")
# A company with no annual report at all.
N_Q = other("NOK", "10-25-000001", "10-Q", "2025-08-05", "2025-06-30")
# Ruling F55. A company whose one true annual report ends 2024-12-31. It also has an annual
# report with no period end and an amended one whose period end, 2025-01-31, is in another
# year and in January: neither may be read as a fiscal year end.
A_Q23 = other("AMN", "13-23-000001", "10-Q", "2023-11-01", "2023-09-30")
A_Q24 = other("AMN", "13-24-000001", "10-Q", "2024-08-01", "2024-06-30")
A_K24 = other("AMN", "13-25-000001", "10-K", "2025-02-14", "2024-12-31")
A_KNULL = other("AMN", "13-25-000002", "10-K", "2025-03-01", None)
A_KA = filing("0000000013-25-000003", "AMN", "10-K", "2025-06-01", ["gamma delta words here"],
              period_end="2025-01-31", is_amendment=1)
A_Q25 = other("AMN", "13-25-000004", "10-Q", "2025-08-01", "2025-06-30")
# A company whose only annual report has no period end: it has no fiscal year end at all.
P_K = other("NPE", "14-25-000001", "10-K", "2025-02-01", None)
P_Q = other("NPE", "14-25-000002", "10-Q", "2025-08-05", "2025-06-30")
# A company whose one annual report ends in January 2024, with quarterly reports years later.
M_K24 = other("JMU", "15-24-000001", "10-K", "2024-02-21", "2024-01-28")
M_QA = other("JMU", "15-26-000001", "10-Q", "2026-11-20", "2026-10-25")
M_QB = other("JMU", "15-27-000001", "10-Q", "2027-11-20", "2027-10-31")
M_QC = other("JMU", "15-28-000001", "10-Q", "2028-05-25", "2028-04-30")
PERIOD_FILINGS = CAL_FILINGS[::-1] + [J_K24, J_Q1, J_Q2, J_Q3, J_K25, J_Q1B, J_K26,
                                      S_K24, S_Q0, S_Q, N_Q, G_K24, G_K25, G_Q, G_K25B,
                                      A_Q23, A_Q24, A_K24, A_KNULL, A_KA, A_Q25, P_K, P_Q,
                                      M_K24, M_QA, M_QB, M_QC]

# Probes for the edges: one 8-K per date. A period-end probe is filed in 2010, far from every
# range; a filing-date probe has no period end. EDG's one annual report ends 2025-12-31.
EDGE_ANNUAL = filing("0000000011-26-000001", "EDG", "10-K", "2026-02-10", ["gamma delta words here"],
                     period_end="2025-12-31")
EDGES = {   # period: (the column the rule reads, dates inside, dates outside)
    "2024-03": ("period_end", ["2024-02-23", "2024-04-07"], ["2024-02-22", "2024-04-08"]),
    "2024-02": ("period_end", ["2024-01-25", "2024-03-07"], ["2024-01-24", "2024-03-08"]),
    "2024-12": ("period_end", ["2024-11-24", "2025-01-07"], ["2024-11-23", "2025-01-08"]),
    "2024-Q1": ("period_end", ["2023-12-25", "2024-04-07"], ["2023-12-24", "2024-04-08"]),
    "2024-Q2": ("period_end", ["2024-03-25", "2024-07-07"], ["2024-03-24", "2024-07-08"]),
    "2024-Q3": ("period_end", ["2024-06-24", "2024-10-07"], ["2024-06-23", "2024-10-08"]),
    "2024-Q4": ("period_end", ["2024-09-24", "2025-01-07"], ["2024-09-23", "2025-01-08"]),
    "from-2024-03": ("filed", ["2024-03-01", "2025-04-05"], ["2024-02-29", "2025-04-06"]),
    "2024": ("filed", ["2024-01-01", "2025-03-31"], ["2023-12-31", "2025-04-01"]),
    "2024-early": ("filed", ["2024-01-01", "2024-07-31"], ["2023-12-31", "2024-08-01"]),
    "2024-mid": ("filed", ["2024-04-01", "2024-12-31"], ["2024-03-31", "2025-01-01"]),
    "2024-late": ("filed", ["2024-07-01", "2025-03-31"], ["2024-06-30", "2025-04-01"]),
    "FY2025": ("period_end", ["2025-03-16", "2026-01-20"], ["2025-03-15", "2026-01-21"]),
    "FY2025-Q4": ("period_end", ["2025-12-11", "2026-01-20"], ["2025-12-10", "2026-01-21"]),
    "FY2025-Q3": ("period_end", ["2025-09-11", "2025-10-21"], ["2025-09-10", "2025-10-22"]),
    "FY2025-Q2": ("period_end", ["2025-06-11", "2025-07-21"], ["2025-06-10", "2025-07-22"]),
    "FY2025-Q1": ("period_end", ["2025-03-12", "2025-04-21"], ["2025-03-11", "2025-04-22"]),
}


def edge_probes():
    probes = {}
    for column, inside, outside in EDGES.values():
        for day in inside + outside:
            if (column, day) not in probes:
                number = f"0000000011-10-{len(probes) + 1:06d}"
                probes[column, day] = filing(
                    number, "EDG", "8-K", day if column == "filed" else "2010-01-01",
                    ["gamma delta words here"], period_end=day if column == "period_end" else None)
    return probes


class PeriodFilingsTests(S2TestCase):
    """SE12: period_filings(db, ticker, period)."""

    def found(self, ticker, period):
        if not hasattr(self, "store"):
            self.store = self.db(PERIOD_FILINGS)
        return search.period_filings(self.store, ticker, period)

    def assert_filings(self, ticker, period, expected):
        result = self.found(ticker, period)
        self.assertIs(type(result), list)
        self.assertEqual(result, [item["accession"] for item in expected], (ticker, period))

    def test_forms_read_from_the_filing_date_in_filed_then_accession_order(self):
        # C_8K2 and C_8K were filed on one day: the lower accession comes first. Amendments,
        # other forms and a filing with no period end are all eligible.
        self.assert_filings("CAL", "2024", [C_K23, C_8K2, C_8K, C_Q1, C_NULL, C_Q2, C_Q3, C_K24])
        self.assert_filings("CAL", "2024-early", [C_K23, C_8K2, C_8K, C_Q1, C_NULL])
        self.assert_filings("CAL", "2024-mid", [C_Q1, C_NULL, C_Q2, C_Q3])
        self.assert_filings("CAL", "2024-late", [C_NULL, C_Q2, C_Q3, C_K24])
        self.assert_filings("CAL", "from-2024-03", [C_8K2, C_8K, C_Q1, C_NULL, C_Q2, C_Q3, C_K24])
        self.assert_filings("CAL", "2025", [C_K24, C_KA, C_Q1B])
        self.assert_filings("CAL", "from-2025-04", [C_KA, C_Q1B])
        self.assert_filings("CAL", "2022", [])

    def test_forms_read_from_the_period_end(self):
        # A filing with no period end (C_NULL) matches none of these.
        self.assert_filings("CAL", "2024-Q1", [C_K23, C_8K2, C_8K, C_Q1])
        self.assert_filings("CAL", "2024-03", [C_8K2, C_8K, C_Q1])
        self.assert_filings("CAL", "2024-Q2", [C_Q1, C_Q2])
        self.assert_filings("CAL", "2024-06", [C_Q2])
        self.assert_filings("CAL", "2024-Q3", [C_Q2, C_Q3])
        self.assert_filings("CAL", "2024-12", [C_K24, C_KA])
        self.assert_filings("CAL", "2024-Q4", [C_Q3, C_K24, C_KA])
        # The week before the month counts: the report for the period ended June 30.
        self.assert_filings("CAL", "2024-07", [C_Q2])
        self.assert_filings("CAL", "2024-08", [])

    def test_a_fiscal_year_is_the_year_that_ends_in_it(self):
        self.assert_filings("CAL", "FY2024", [C_8K2, C_8K, C_Q1, C_Q2, C_Q3, C_K24, C_KA])
        self.assert_filings("CAL", "FY2023", [C_K23])
        self.assert_filings("CAL", "FY2024-Q4", [C_K24, C_KA])
        self.assert_filings("CAL", "FY2024-Q3", [C_Q3])
        self.assert_filings("CAL", "FY2024-Q2", [C_Q2])
        self.assert_filings("CAL", "FY2024-Q1", [C_8K2, C_8K, C_Q1])

    def test_a_year_ending_in_january_or_february_also_takes_the_next_years_end(self):
        self.assert_filings("JAN", "FY2025", [J_Q1, J_Q2, J_Q3, J_K25, J_Q1B, J_K26])
        self.assert_filings("JAN", "FY2024", [J_K24, J_Q1, J_Q2, J_Q3, J_K25])
        self.assert_filings("JAN", "FY2025-Q4", [J_K25, J_K26])
        self.assert_filings("JAN", "FY2026", [J_Q1B, J_K26])
        # CAL's ends are in December, so its fiscal 2023 does not reach into the year that
        # ends in 2024, whatever JAN's ends are.
        self.assert_filings("CAL", "FY2023-Q4", [C_K23])
        # Only an end in January or February of the next year is added: CHG's fiscal 2024 is
        # the years ended 2024-01-28 and 2025-01-26, not the one ended 2025-12-31.
        self.assert_filings("CHG", "FY2024", [G_K24, G_K25])
        self.assert_filings("CHG", "FY2024-Q4", [G_K24, G_K25])
        self.assert_filings("CHG", "FY2025", [G_K25, G_Q, G_K25B])
        self.assert_filings("CHG", "FY2025-Q4", [G_K25, G_K25B])

    def test_with_no_end_in_the_year_one_is_made_up_from_the_latest_ends_month(self):
        # CAL has no annual report ending in 2025: the end is 2025-12-28.
        self.assert_filings("CAL", "FY2025", [C_Q1B])
        self.assert_filings("CAL", "FY2025-Q1", [C_Q1B])
        self.assert_filings("CAL", "FY2025-Q2", [])
        # SEP's one end is 2024-09-28, so fiscal 2026 ends 2026-09-28.
        self.assert_filings("SEP", "FY2026", [S_Q])
        self.assert_filings("SEP", "FY2026-Q1", [S_Q])
        self.assert_filings("SEP", "FY2025", [S_Q0])
        self.assert_filings("SEP", "FY2024", [S_K24])

    def test_a_company_with_no_annual_report_gets_a_december_end(self):
        self.assert_filings("NOK", "FY2025", [N_Q])
        self.assert_filings("NOK", "FY2025-Q2", [N_Q])
        self.assert_filings("NOK", "FY2025-Q4", [])
        self.assert_filings("NOK", "FY2026", [])

    def test_an_amended_annual_report_gives_no_fiscal_year_end(self):
        """Ruling F55. Were A_KA's period end (2025-01-31) a year end, fiscal 2024 would also
        take the year that ends in January 2025 and reach A_KA itself, and fiscal 2025 would
        be that year and not the one made up to end 2025-12-28."""
        self.assert_filings("AMN", "FY2024", [A_Q24, A_K24])
        self.assert_filings("AMN", "FY2024-Q4", [A_K24])
        self.assert_filings("AMN", "FY2024-Q2", [A_Q24])
        self.assert_filings("AMN", "FY2025", [A_Q25])
        self.assert_filings("AMN", "FY2025-Q2", [A_Q25])
        self.assert_filings("AMN", "FY2025-Q4", [])
        self.assert_filings("AMN", "FY2023", [A_Q23])
        # The amended report is still a filing that a period can prefer.
        self.assert_filings("AMN", "2025-01", [A_K24, A_KA])
        self.assert_filings("AMN", "2025-02", [A_KA])
        self.assert_filings("AMN", "2025", [A_K24, A_KNULL, A_KA, A_Q25])

    def test_an_annual_report_with_no_period_end_gives_no_fiscal_year_end(self):
        """Ruling F55. NPE's only annual report has no period end, so NPE is a company with
        no fiscal year end: December is assumed, as for a company with no annual report."""
        self.assert_filings("NPE", "FY2025", [P_Q])
        self.assert_filings("NPE", "FY2025-Q2", [P_Q])
        self.assert_filings("NPE", "FY2025-Q4", [])
        self.assert_filings("NPE", "FY2024", [])
        self.assert_filings("NPE", "2025", [P_K, P_Q])

    def test_a_made_up_end_in_january_also_takes_the_made_up_end_of_the_next_year(self):
        """Rulings F55 and F72. JMU's one end is 2024-01-28. Fiscal 2027 has no end, so one is
        made up, 2027-01-28, and as with a true January end the next one, 2028-01-28, counts too.
        M_QA (period end 2026-10-25) belongs to the first and M_QB (2027-10-31) to the
        second; M_QC (2028-04-30) to neither."""
        self.assert_filings("JMU", "FY2027", [M_QA, M_QB])
        self.assert_filings("JMU", "FY2027-Q3", [M_QA, M_QB])
        self.assert_filings("JMU", "FY2027-Q4", [])
        self.assert_filings("JMU", "FY2026", [M_QA])
        self.assert_filings("JMU", "FY2028", [M_QB, M_QC])
        # A true end is not replaced: fiscal 2023 and 2024 are the year ended 2024-01-28.
        self.assert_filings("JMU", "FY2024", [M_K24])
        self.assert_filings("JMU", "FY2023", [M_K24])

    def test_only_the_tickers_own_filings_are_returned(self):
        self.assert_filings("NOK", "2025", [N_Q])
        self.assert_filings("SEP", "2024", [S_K24])
        self.assert_filings("TSLA", "2024", [])
        self.assert_filings("TSLA", "FY2025", [])
        for period in NINE_FORMS:
            with self.subTest(period=period):
                self.assertTrue(set(self.found("CAL", period))
                                <= {item["accession"] for item in CAL_FILINGS})

    def test_each_range_is_inclusive_at_both_ends_and_no_wider(self):
        probes = edge_probes()
        db = self.db([EDGE_ANNUAL, *probes.values()])
        for period, (column, inside, outside) in EDGES.items():
            result = search.period_filings(db, "EDG", period)
            for day in inside:
                with self.subTest(period=period, inside=day):
                    self.assertIn(probes[column, day]["accession"], result)
            for day in outside:
                with self.subTest(period=period, outside=day):
                    self.assertNotIn(probes[column, day]["accession"], result)
            # A probe of the other column never matches: a filing-date rule does not read the
            # period end, and a filing with no period end matches no period-end rule.
            wrong = "filed" if column == "period_end" else "period_end"
            with self.subTest(period=period, column=wrong):
                self.assertEqual([number for (kind, _), probe in probes.items() if kind == wrong
                                  for number in [probe["accession"]] if number in result], [])

    def test_a_string_outside_the_nine_forms_is_refused(self):
        for value in BAD_PERIODS:
            for ticker in ("CAL", "TSLA"):
                with self.subTest(period=value, ticker=ticker):
                    with self.assertRaises(ValueError) as caught:
                        self.found(ticker, value)
                    self.assertEqual(str(caught.exception), f"bad period: {value}")

    def test_each_of_the_nine_forms_is_accepted(self):
        for period in NINE_FORMS:
            with self.subTest(period=period):
                self.assertIs(type(self.found("CAL", period)), list)

    def test_the_years_2000_and_2039_are_accepted_in_every_form(self):
        """Ruling F51."""
        for period in EDGE_PERIODS:
            with self.subTest(period=period):
                self.assertEqual(self.found("CAL", period), [])
                self.assertEqual(self.found("TSLA", period), [])


# --- SE13 ----------------------------------------------------------------------------------

LONE = "alpha lone words here"
OLD_DAY = "2023-06-15"
NEW_DAYS = ["2025-06-15", "2025-05-15", "2025-07-15"]   # "2025-mid" prefers each of these


def run_of(count, preferred, ticker="RUN"):
    """count filings of one passage each, all tying on "alpha". The 1-based positions in
    `preferred` are filed in 2025, on days that are in neither rising nor falling order, and
    the rest on OLD_DAY."""
    days = dict(zip(sorted(preferred), NEW_DAYS))
    return [filing(f"0000000020-26-{position:06d}", ticker, "10-K", days.get(position, OLD_DAY), [LONE])
            for position in range(1, count + 1)]


def positions(items):
    return [int(item["accession"][-6:]) for item in items]


class PeriodBoostTests(S2TestCase):
    """SE13: search_text(period=..., period_window=..., depth=...). Ruling F11: a boost,
    never a filter."""

    def test_preferred_filings_move_to_the_front_and_nothing_is_dropped(self):
        db = self.db(run_of(8, {3, 6}))
        plain = search.search_text(db, "alpha", ["RUN"], None, k=10)
        self.assertEqual(positions(plain), [1, 2, 3, 4, 5, 6, 7, 8])
        items = search.search_text(db, "alpha", ["RUN"], None, k=10, period="2025-mid")
        # The preferred ones keep their order (not that of their dates: the sixth was filed
        # before the third), then the others keep theirs.
        self.assertEqual(positions(items), [3, 6, 1, 2, 4, 5, 7, 8])
        self.assertEqual(sorted(items, key=lambda item: item["accession"]), plain)
        for item in items:
            self.assertEqual(set(item), SEARCH_KEYS)
        for mode in ("all", "any"):
            with self.subTest(mode=mode):
                self.assertEqual(search.search_text(db, "alpha", ["RUN"], ["10-K"], k=10, mode=mode,
                                                    period="2025-mid"), items)

    def test_the_list_is_cut_to_k_after_the_boost(self):
        db = self.db(run_of(8, {3, 6}))
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=1, period="2025-mid")),
                         [3])
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=3, period="2025-mid")),
                         [3, 6, 1])
        # The default k is still five.
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, period="2025-mid")),
                         [3, 6, 1, 2, 4])

    def test_an_empty_preferred_set_changes_nothing(self):
        db = self.db(run_of(8, {3, 6}))
        for k in (3, 10):
            plain = search.search_text(db, "alpha", ["RUN"], None, k=k)
            for period in ("2019", "FY2031-Q2", "2024-Q1", "from-2025-07"):
                with self.subTest(k=k, period=period):
                    self.assertEqual(search.search_text(db, "alpha", ["RUN"], None, k=k, period=period),
                                     plain)

    def test_period_none_is_the_default_and_todays_behaviour(self):
        db = self.db(run_of(8, {3, 6}))
        plain = search.search_text(db, "alpha", ["RUN"], None, k=4)
        self.assertEqual(positions(plain), [1, 2, 3, 4])
        self.assertEqual(search.search_text(db, "alpha", ["RUN"], None, k=4, period=None), plain)
        # With no period and no collapsing the list is today's first k whatever the pool is.
        self.assertEqual(search.search_text(db, "alpha", ["RUN"], None, k=4, period=None, depth=1,
                                            period_window=1), plain)

    def test_only_the_first_fifty_candidates_are_reordered_by_default(self):
        db = self.db(run_of(60, {7, 50, 51}))
        items = search.search_text(db, "alpha", ["RUN"], None, k=60, period="2025-mid")
        rest = [n for n in range(1, 51) if n not in (7, 50)]
        self.assertEqual(positions(items), [7, 50, *rest, 51, *range(52, 61)])
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=2, period="2025-mid")),
                         [7, 50])
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=3, period="2025-mid")),
                         [7, 50, 1])

    def test_period_window_sets_how_many_candidates_are_reordered(self):
        db = self.db(run_of(60, {7, 50, 51}))

        def boosted(window, k=60):
            return positions(search.search_text(db, "alpha", ["RUN"], None, k=k, period="2025-mid",
                                                period_window=window))

        everything = list(range(1, 61))
        self.assertEqual(boosted(6), everything)
        self.assertEqual(boosted(7), [7, *range(1, 7), *range(8, 61)])
        self.assertEqual(boosted(49), [7, *range(1, 7), *range(8, 61)])
        self.assertEqual(boosted(51), [7, 50, 51, *[n for n in everything if n not in (7, 50, 51)]])
        self.assertEqual(boosted(51, k=3), [7, 50, 51])
        self.assertEqual(boosted(6, k=3), [1, 2, 3])

    def test_a_window_wider_than_the_default_still_ends_where_it_says(self):
        db = self.db(run_of(60, {7, 58}))

        def boosted(window):
            return positions(search.search_text(db, "alpha", ["RUN"], None, k=60, period="2025-mid",
                                                period_window=window))

        self.assertEqual(boosted(57), [7, *range(1, 7), *range(8, 61)])
        self.assertEqual(boosted(58), [7, 58, *range(1, 7), *range(8, 58), 59, 60])
        # The default, fifty, leaves the fifty-eighth where it is.
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=60, period="2025-mid")),
                         [7, *range(1, 7), *range(8, 61)])

    def test_the_candidates_are_the_first_hundred_by_default(self):
        db = self.db(run_of(105, {100, 101}))

        def boosted(k, **options):
            return positions(search.search_text(db, "alpha", ["RUN"], None, k=k, period="2025-mid",
                                                period_window=200, **options))

        # The 101st passage is not a candidate, so it cannot be brought forward.
        self.assertEqual(boosted(1), [100])
        self.assertEqual(boosted(2), [100, 1])
        self.assertEqual(boosted(2, depth=100), [100, 1])
        self.assertEqual(boosted(2, depth=101), [100, 101])
        self.assertEqual(boosted(2, depth=99), [1, 2])

    def test_depth_sets_the_pool_and_k_widens_it_when_larger(self):
        db = self.db(run_of(60, {7, 50, 51}))

        def boosted(k, depth):
            return positions(search.search_text(db, "alpha", ["RUN"], None, k=k, period="2025-mid",
                                                depth=depth))

        self.assertEqual(boosted(2, 10), [7, 1])
        self.assertEqual(boosted(2, 6), [1, 2])
        self.assertEqual(boosted(2, 7), [7, 1])
        self.assertEqual(boosted(2, 50), [7, 50])
        # k = 8 is larger than depth = 3: the pool is the first eight.
        self.assertEqual(boosted(8, 3), [7, 1, 2, 3, 4, 5, 6, 8])

    def test_the_preferred_set_is_each_scoped_companys_own(self):
        # "FY2025-Q4" for AAA (year ends 2025-12-31) is period ends 2025-12-11 to 2026-01-20;
        # for BBB (year ends 2025-06-30) it is 2025-06-10 to 2025-07-20. BBB's quarterly report
        # for the period ended 2025-12-31 is inside AAA's range, not BBB's own.
        b_q = filing("0000000030-26-000001", "BBB", "10-Q", "2026-02-01", [LONE], period_end="2025-12-31")
        a_q = filing("0000000030-26-000002", "AAA", "10-Q", "2025-11-01", [LONE], period_end="2025-09-30")
        a_k = filing("0000000030-26-000003", "AAA", "10-K", "2026-02-15", [LONE], period_end="2025-12-31")
        b_k = filing("0000000030-26-000004", "BBB", "10-K", "2025-08-20", [LONE], period_end="2025-06-30")
        db = self.db([b_q, a_q, a_k, b_k])
        order = [b_q, a_q, a_k, b_k]
        self.assertEqual(accessions(search.search_text(db, "alpha", ["AAA", "BBB"], None, k=10)),
                         accessions(order))
        boosted = accessions([a_k, b_k, b_q, a_q])
        self.assertEqual(accessions(search.search_text(db, "alpha", ["AAA", "BBB"], None, k=10,
                                                       period="FY2025-Q4")), boosted)
        # With no ticker filter the set is the union over every ticker in the store.
        self.assertEqual(accessions(search.search_text(db, "alpha", None, None, k=10,
                                                       period="FY2025-Q4")), boosted)
        self.assertEqual(accessions(search.search_text(db, "alpha", ["BBB"], None, k=10,
                                                       period="FY2025-Q4")), accessions([b_k, b_q]))
        # The form filter still holds: the boost never brings in a filing outside the scope.
        self.assertEqual(accessions(search.search_text(db, "alpha", None, ["10-Q"], k=10,
                                                       period="FY2025-Q4")), accessions([b_q, a_q]))

    def test_a_bad_period_is_refused_before_anything_else(self):
        db = self.db(run_of(3, {2}))
        calls = {
            "plain": ("alpha", ["RUN"], None),
            "no word": ("?! ___", ["RUN"], ["10-K"]),
            "empty tickers": ("alpha", [], None),
            "empty forms": ("alpha", ["RUN"], []),
            "no filter": ("alpha", None, None),
            "nothing matches": ("missingword", ["RUN"], None),
        }
        for value in BAD_PERIODS:
            for name, (query, tickers, forms) in calls.items():
                with self.subTest(period=value, call=name):
                    self.assert_refused(db, f"bad period: {value}", query, tickers, forms,
                                        period=value)

    def test_each_of_the_nine_forms_is_accepted(self):
        db = self.db(run_of(3, {2}))
        for period in NINE_FORMS + EDGE_PERIODS:
            with self.subTest(period=period):
                items = search.search_text(db, "alpha", ["RUN"], None, k=10, period=period)
                self.assertEqual(sorted(positions(items)), [1, 2, 3])
                self.assertEqual(search.search_text(db, "?!", ["RUN"], None, period=period), [])
                self.assertEqual(search.search_text(db, "alpha", [], None, period=period), [])

    def test_an_unknown_mode_is_still_refused_with_the_new_arguments(self):
        db = self.db(run_of(3, {2}))
        self.assert_refused(db, "unknown mode: some", "alpha", ["RUN"], None, mode="some",
                            period="2025-mid", collapse="exact", drop_names=True)

    def test_the_boost_needs_no_text_keys(self):
        # A store made before ST22 can still be searched with a period (ruling F54 refuses
        # collapsing on it, nothing else).
        db = self.db(run_of(8, {3, 6}), text_keys=False)
        self.assertNotIn("text_key", {row[1] for row in db.execute("PRAGMA table_info(passage)")})
        self.assertEqual(positions(search.search_text(db, "alpha", ["RUN"], None, k=10,
                                                      period="2025-mid", collapse="none")),
                         [3, 6, 1, 2, 4, 5, 7, 8])


# --- SE14 ----------------------------------------------------------------------------------

T = "alpha steady text here"
U = "alpha other words here"
V = "alpha third words here"
NO_HIT = "gamma delta words here"

# AAA. E_LATE has the lowest accession and the latest filing date, so "latest" and "earliest"
# cannot be told from the accession, and the first candidate is not the earliest copy.
E_LATE = filing("0000000001-22-000009", "AAA", "10-K", "2025-02-10", [T, V])
E_K23 = filing("0000000001-23-000001", "AAA", "10-K", "2023-02-10", [U, T])
E_K24 = filing("0000000001-24-000001", "AAA", "10-K", "2024-02-10", [T, U])
E_Q24 = filing("0000000001-24-000002", "AAA", "10-Q", "2024-08-10", [T])
EXACT_FILINGS = (E_LATE, E_K23, E_K24, E_Q24)
# Candidates for "alpha", all tied: E_LATE/0 T, E_LATE/1 V, E_K23/0 U, E_K23/1 T, E_K24/0 T,
# E_K24/1 U, E_Q24/0 T.


def repeats(filings, first_filed, last_filed, same_as_previous):
    return {"filings": filings, "first_filed": first_filed, "last_filed": last_filed,
            "same_as_previous": same_as_previous}


def similar(filings, first_filed, last_filed):
    return {"filings": filings, "first_filed": first_filed, "last_filed": last_filed}


class CollapseExactTests(S2TestCase):
    """SE14: search_text(collapse="exact", keep=...) and the item key `repeats`. Ruling F3."""

    def find(self, db, tickers=("AAA",), forms=None, **options):
        options.setdefault("k", 10)
        options.setdefault("collapse", "exact")
        return search.search_text(db, "alpha", None if tickers is None else list(tickers), forms,
                                  **options)

    def assert_same(self, actual, expected):
        self.assertEqual(actual, expected)
        for got, wanted in zip(actual, expected):
            self.assertEqual(set(got), set(wanted))
            if "repeats" in wanted:
                self.assertIs(type(got["repeats"]["same_as_previous"]), bool)
                self.assertIs(type(got["repeats"]["filings"]), int)

    def test_none_is_the_default_and_todays_behaviour(self):
        db = self.db(EXACT_FILINGS)
        plain = search.search_text(db, "alpha", ["AAA"], None, k=10)
        self.assertEqual(plain, [
            evidence(E_LATE, T), evidence(E_LATE, V, block=1), evidence(E_K23, U),
            evidence(E_K23, T, block=1), evidence(E_K24, T), evidence(E_K24, U, block=1),
            evidence(E_Q24, T)])
        self.assertEqual(self.find(db, collapse="none"), plain)
        for keep in ("latest", "earliest"):
            with self.subTest(keep=keep):
                self.assertEqual(self.find(db, collapse="none", keep=keep, near_share=0.01, depth=1),
                                 plain)
        self.assertEqual(search.search_text(
            db, "alpha", ["AAA"], None, 10, 300, "all", False, None, 50, 100, "none", "latest", 0.6),
            plain)

    def test_default_call_on_a_keyed_store_is_unchanged(self):
        """DELIBERATE PIN: without the new arguments a store that has text keys, a company
        table and repeated passages is searched exactly as today: nothing is collapsed, no
        name is dropped and every item has today's keys only."""
        db = self.db(EXACT_FILINGS, companies=[("AAA", "ALPHA STEADY CORP")])
        items = search.search_text(db, "alpha", ["AAA"], None, k=10)
        self.assertEqual(items, [
            evidence(E_LATE, T), evidence(E_LATE, V, block=1), evidence(E_K23, U),
            evidence(E_K23, T, block=1), evidence(E_K24, T), evidence(E_K24, U, block=1),
            evidence(E_Q24, T)])
        for item in items:
            self.assertEqual(set(item), SEARCH_KEYS)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None, k=10, mode="any"), items)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None), items[:5])
        self.assertEqual(search.search_text(db, "alpha steady", ["AAA"], ["10-Q"], k=10),
                         [evidence(E_Q24, T)])

    def test_one_item_per_text_serving_the_latest_copy_with_repeats(self):
        db = self.db(EXACT_FILINGS)
        expected = [
            # T is in all four filings. The latest is E_LATE; the annual report before it,
            # E_K24, has the text too.
            evidence(E_LATE, T, repeats=repeats(4, "2023-02-10", "2025-02-10", True)),
            # V is in one filing: today's keys only.
            evidence(E_LATE, V, block=1),
            # U is in E_K23 and E_K24: its group stands where its first member stood, and the
            # copy served is E_K24's, in block 1.
            evidence(E_K24, U, block=1, repeats=repeats(2, "2023-02-10", "2024-02-10", True)),
        ]
        self.assert_same(self.find(db), expected)
        self.assert_same(self.find(db, keep="latest"), expected)
        self.assert_same(self.find(db, mode="any"), expected)
        self.assertEqual(set(expected[1]), SEARCH_KEYS)
        self.assertEqual(set(expected[0]), SEARCH_KEYS | {"repeats"})

    def test_keep_earliest_serves_the_first_filing_by_date_not_by_accession(self):
        db = self.db(EXACT_FILINGS)
        self.assert_same(self.find(db, keep="earliest"), [
            # Still in first place, though the copy served is the fourth candidate.
            evidence(E_K23, T, block=1, repeats=repeats(4, "2023-02-10", "2025-02-10", False)),
            evidence(E_LATE, V, block=1),
            evidence(E_K23, U, repeats=repeats(2, "2023-02-10", "2024-02-10", False)),
        ])

    def test_the_form_filter_bounds_the_copies_counted_and_served(self):
        db = self.db(EXACT_FILINGS)
        self.assert_same(self.find(db, forms=["10-K"]), [
            evidence(E_LATE, T, repeats=repeats(3, "2023-02-10", "2025-02-10", True)),
            evidence(E_LATE, V, block=1),
            evidence(E_K24, U, block=1, repeats=repeats(2, "2023-02-10", "2024-02-10", True)),
        ])
        # Only one quarterly report holds T: no `repeats`, and the 10-K copies are not served.
        self.assert_same(self.find(db, forms=["10-Q"]), [evidence(E_Q24, T)])
        self.assert_same(self.find(db, forms=["10-Q"], keep="earliest"), [evidence(E_Q24, T)])
        self.assert_same(self.find(db, forms=["10-K", "10-Q"]), self.find(db))

    def test_the_list_is_cut_to_k_after_collapsing(self):
        db = self.db(EXACT_FILINGS)
        whole = self.find(db)
        self.assert_same(self.find(db, k=2), whole[:2])
        self.assert_same(self.find(db, k=1), whole[:1])
        self.assert_same(search.search_text(db, "alpha", ["AAA"], None, collapse="exact"), whole)

    def test_depth_bounds_the_candidates_but_not_the_copies_looked_up(self):
        # Four copies of T, then V. The first candidate is neither the earliest nor the
        # latest copy: the earliest was filed last by accession.
        days = ["2022-03-01", "2023-03-01", "2024-03-01", "2021-03-01"]
        copies = [filing(f"0000000040-26-{n:06d}", "DDD", "10-K", day, [T])
                  for n, day in enumerate(days, start=1)]
        last = filing("0000000040-26-000005", "DDD", "10-K", "2025-03-01", [V])
        db = self.db([*copies, last])
        served = evidence(copies[2], T, repeats=repeats(4, "2021-03-01", "2024-03-01", True))
        self.assert_same(self.find(db, ["DDD"], k=2), [served, evidence(last, V)])
        self.assert_same(self.find(db, ["DDD"], k=2, depth=100), [served, evidence(last, V)])
        # With a pool of four, V is not a candidate: one item, fewer than k.
        self.assert_same(self.find(db, ["DDD"], k=2, depth=4), [served])
        self.assert_same(self.find(db, ["DDD"], k=2, depth=5), [served, evidence(last, V)])
        # k widens the pool when it is the larger.
        self.assert_same(self.find(db, ["DDD"], k=5, depth=1), [served, evidence(last, V)])
        # One candidate, the copy filed in 2022: the copy served, the count and both dates
        # still come from the whole store.
        self.assert_same(self.find(db, ["DDD"], k=1, depth=1), [served])
        self.assert_same(self.find(db, ["DDD"], k=1, depth=1, keep="earliest"), [
            evidence(copies[3], T, repeats=repeats(4, "2021-03-01", "2024-03-01", False))])
        self.assert_same(self.find(db, ["DDD"], k=1, depth=2), [served])

    def test_filings_made_on_one_day_are_ordered_by_accession(self):
        first = filing("0000000041-26-000001", "SAM", "10-K", "2026-03-01", [T])
        second = filing("0000000041-26-000002", "SAM", "10-K", "2026-03-01", [T])
        db = self.db([second, first])
        self.assert_same(self.find(db, ["SAM"]), [
            evidence(second, T, repeats=repeats(2, "2026-03-01", "2026-03-01", True))])
        self.assert_same(self.find(db, ["SAM"], keep="earliest"), [
            evidence(first, T, repeats=repeats(2, "2026-03-01", "2026-03-01", False))])

    def test_within_the_filing_the_lowest_block_then_start_is_served(self):
        twice = "alpha steady text here. alpha steady text here."
        old = filing("0000000042-25-000001", "TWI", "10-K", "2025-03-01", [T + "."])
        new = filing("0000000042-26-000001", "TWI", "10-K", "2026-03-01",
                     [NO_HIT, (twice, [23]), T + "."])
        db = self.db([old, new])
        # Four passages hold the text (one in `old`, three in `new`); two filings do.
        self.assert_same(self.find(db, ["TWI"]), [
            evidence(new, twice, block=1, start=0, end=23,
                     repeats=repeats(2, "2025-03-01", "2026-03-01", True))])
        # One filing holding a text several times is one item with no `repeats`.
        alone = self.db([new])
        self.assert_same(self.find(alone, ["TWI"]), [evidence(new, twice, block=1, start=0, end=23)])

    def test_copies_that_differ_in_case_and_spacing_are_one_text_and_the_served_one_is_cited(self):
        spaced = "lead  Alpha steady text"
        plain = "lead alpha STEADY text"
        old = filing("0000000043-25-000001", "VAR", "10-K", "2025-03-01", [spaced])
        new = filing("0000000043-26-000001", "VAR", "10-K", "2026-03-01", [plain])
        db = self.db([old, new])
        counted = {"filings": 2, "first_filed": "2025-03-01", "last_filed": "2026-03-01"}
        latest = self.find(db, ["VAR"])
        self.assert_same(latest, [evidence(new, plain, repeats={**counted, "same_as_previous": True})])
        self.assertEqual((latest[0]["handle"], latest[0]["text"]),
                         (f"S-{new['accession']}/0@5-22", "alpha STEADY text"))
        earliest = self.find(db, ["VAR"], keep="earliest")
        self.assert_same(earliest, [evidence(old, spaced, repeats={**counted, "same_as_previous": False})])
        self.assertEqual((earliest[0]["handle"], earliest[0]["text"]),
                         (f"S-{old['accession']}/0@6-23", "Alpha steady text"))
        short = self.find(db, ["VAR"], snippet_chars=5)
        self.assertEqual((short[0]["handle"], short[0]["text"]), (f"S-{new['accession']}/0@5-10", "alpha"))

    def test_the_same_text_in_two_companies_is_not_joined(self):
        a_old = filing("0000000044-25-000001", "AAA", "10-K", "2025-03-01", [T])
        b_one = filing("0000000044-25-000002", "BBB", "10-K", "2025-06-01", [T])
        a_new = filing("0000000044-26-000001", "AAA", "10-K", "2026-03-01", [T])
        db = self.db([a_old, b_one, a_new])
        expected = [evidence(a_new, T, repeats=repeats(2, "2025-03-01", "2026-03-01", True)),
                    evidence(b_one, T)]
        self.assert_same(self.find(db, ["AAA", "BBB"]), expected)
        self.assert_same(self.find(db, None), expected)
        self.assert_same(self.find(db, ["BBB"]), [evidence(b_one, T)])

    def test_a_passage_with_no_key_is_never_joined_or_counted(self):
        k_old = filing("0000000045-26-000001", "NUL", "10-K", "2025-03-01", [T])
        n_one = filing("0000000045-26-000002", "NUL", "10-K", "2025-06-01", [T], keyed=False)
        k_new = filing("0000000045-26-000003", "NUL", "10-K", "2026-03-01", [T])
        n_two = filing("0000000045-26-000004", "NUL", "10-K", "2026-06-01", [T], keyed=False)
        db = self.db([k_old, n_one, k_new, n_two])
        self.assert_same(self.find(db, ["NUL"]), [
            # The annual report before k_new is n_one, whose passage has no key.
            evidence(k_new, T, repeats=repeats(2, "2025-03-01", "2026-03-01", False)),
            evidence(n_one, T), evidence(n_two, T)])
        unkeyed = self.db([filing(f"0000000046-26-{n:06d}", "NUL", "10-K", f"2026-03-0{n}", [T],
                                  keyed=False) for n in (1, 2, 3)])
        plain = search.search_text(unkeyed, "alpha", ["NUL"], None, k=10)
        self.assertEqual(len(plain), 3)
        self.assert_same(self.find(unkeyed, ["NUL"]), plain)

    def previous_case(self, rows, keep="latest"):
        """rows: (form, filed, text, is_amendment) in filing order. Returns the T item."""
        filings = [filing(f"0000000047-26-{n:06d}", "SSS", form, filed, [text], is_amendment=amended)
                   for n, (form, filed, text, amended) in enumerate(rows, start=1)]
        items = self.find(self.db(filings), ["SSS"], keep=keep)
        self.assertEqual(len(items), 1)
        return filings, items[0]

    def test_same_as_previous_looks_at_the_preceding_filing_of_the_same_form(self):
        cases = {
            "the annual report before has the text": (
                [("10-K", "2024-02-10", T, 0), ("10-K", "2025-02-10", T, 0)], 1, 2, True),
            "a quarterly report in between is not looked at": (
                [("10-K", "2024-02-10", T, 0), ("10-Q", "2024-08-10", NO_HIT, 0),
                 ("10-K", "2025-02-10", T, 0)], 2, 2, True),
            "the annual report before lacks the text, an older one has it": (
                [("10-K", "2023-02-10", T, 0), ("10-K", "2024-02-10", NO_HIT, 0),
                 ("10-K", "2025-02-10", T, 0)], 2, 2, False),
            "an amendment in between is left out": (
                [("10-K", "2024-02-10", T, 0), ("10-K", "2024-06-10", NO_HIT, 1),
                 ("10-K", "2025-02-10", T, 0)], 2, 2, True),
            "an amendment holding the text does not stand in for the report before": (
                [("10-K", "2023-02-10", NO_HIT, 0), ("10-K", "2024-06-10", T, 1),
                 ("10-K", "2025-02-10", T, 0)], 2, 2, False),
            "the copy served is an amendment": (
                [("10-K", "2024-02-10", T, 0), ("10-K", "2025-03-10", T, 1)], 1, 2, False),
            "only a filing of another form has the text before": (
                [("10-Q", "2024-08-10", T, 0), ("10-K", "2025-02-10", T, 0)], 1, 2, False),
            "the quarterly report before has it, an annual report stands between": (
                [("10-Q", "2024-08-10", T, 0), ("10-K", "2025-02-10", NO_HIT, 0),
                 ("10-Q", "2025-05-10", T, 0)], 2, 2, True),
        }
        for name, (rows, served, count, expected) in cases.items():
            with self.subTest(case=name):
                filings, item = self.previous_case(rows)
                self.assertEqual(item["accession"], filings[served]["accession"])
                dates = [filed for _, filed, text, _ in rows if text == T]
                self.assertEqual(item["repeats"], repeats(count, min(dates), max(dates), expected))
                self.assertIs(item["repeats"]["same_as_previous"], expected)

    def test_same_as_previous_is_about_the_copy_served(self):
        rows = [("10-K", "2023-02-10", T, 0), ("10-K", "2024-02-10", T, 0), ("10-K", "2025-02-10", T, 0)]
        filings, item = self.previous_case(rows, keep="earliest")
        self.assertEqual(item["accession"], filings[0]["accession"])
        self.assertEqual(item["repeats"], repeats(3, "2023-02-10", "2025-02-10", False))
        filings, item = self.previous_case(rows)
        self.assertEqual(item["accession"], filings[2]["accession"])
        self.assertEqual(item["repeats"], repeats(3, "2023-02-10", "2025-02-10", True))

    def test_with_a_period_the_copy_from_a_preferred_filing_is_served(self):
        p22 = filing("0000000048-22-000001", "PPP", "10-K", "2022-03-01", [U])
        p23 = filing("0000000048-23-000001", "PPP", "10-K", "2023-02-10", [T])
        p24 = filing("0000000048-24-000001", "PPP", "10-K", "2024-02-10", [T])
        p25 = filing("0000000048-25-000001", "PPP", "10-K", "2025-02-10", [T])
        db = self.db([p22, p23, p24, p25])
        count = (3, "2023-02-10", "2025-02-10")
        latest = evidence(p25, T, repeats=repeats(*count, True))
        self.assert_same(self.find(db, ["PPP"]), [evidence(p22, U), latest])
        # "2024-early" prefers p24 alone. Its copy leads and is the one served; the count is
        # still of every filing that holds the text.
        self.assert_same(self.find(db, ["PPP"], period="2024-early"), [
            evidence(p24, T, repeats=repeats(*count, True)), evidence(p22, U)])
        self.assert_same(self.find(db, ["PPP"], period="2024-early", keep="earliest"), [
            evidence(p24, T, repeats=repeats(*count, True)), evidence(p22, U)])
        # "2024" prefers p24 and p25: `keep` chooses among the preferred copies only.
        self.assert_same(self.find(db, ["PPP"], period="2024"), [latest, evidence(p22, U)])
        self.assert_same(self.find(db, ["PPP"], period="2024", keep="earliest"), [
            evidence(p24, T, repeats=repeats(*count, True)), evidence(p22, U)])
        # "2022-early" prefers p22, which has no copy of T: every copy is eligible again.
        self.assert_same(self.find(db, ["PPP"], period="2022-early"), [evidence(p22, U), latest])
        self.assert_same(self.find(db, ["PPP"], period="2022-early", keep="earliest"), [
            evidence(p22, U), evidence(p23, T, repeats=repeats(*count, False))])
        # No filing is preferred: as without a period.
        self.assert_same(self.find(db, ["PPP"], period="2019"), [evidence(p22, U), latest])

    def test_unknown_collapse_and_keep_are_refused_before_anything_else(self):
        db = self.db(EXACT_FILINGS)
        calls = {
            "plain": ("alpha", ["AAA"], None),
            "no word": ("?! ___", ["AAA"], ["10-K"]),
            "empty tickers": ("alpha", [], None),
            "empty forms": ("alpha", ["AAA"], []),
            "no filter": ("alpha", None, None),
        }
        for name, (query, tickers, forms) in calls.items():
            for value in ("fuzzy", "EXACT", "Near", "", None, "latest"):
                with self.subTest(collapse=value, call=name):
                    self.assert_refused(db, f"unknown collapse: {value}", query, tickers, forms,
                                        collapse=value)
            for value in ("newest", "LATEST", "first", "", None, "exact"):
                for collapse in ("none", "exact", "near"):
                    with self.subTest(keep=value, collapse=collapse, call=name):
                        self.assert_refused(db, f"unknown keep: {value}", query, tickers, forms,
                                            collapse=collapse, keep=value)

    def test_a_store_with_no_text_key_column_cannot_be_collapsed(self):
        """Ruling F54: ValueError("store has no text keys"), not uncollapsed results and not
        an error of the database. Ruling F75: it is raised before any query, for every call
        with a collapse other than "none", one that would return nothing included."""
        db = self.db(EXACT_FILINGS, text_keys=False)
        self.assertNotIn("text_key", {row[1] for row in db.execute("PRAGMA table_info(passage)")})
        for collapse in ("exact", "near"):
            for options in ({}, {"keep": "earliest"}, {"period": "2024-early"}, {"mode": "any"},
                            {"forms": ["10-K"]}, {"k": 1, "depth": 1}, {"drop_names": True},
                            {"period": "FY2024", "drop_names": True, "mode": "any"}):
                with self.subTest(collapse=collapse, options=options):
                    rest = dict(options)
                    forms = rest.pop("forms", None)
                    self.assert_no_text_keys(db, "alpha", ["AAA"], forms, collapse=collapse, **rest)
            # F75: a call that would return nothing is refused all the same.
            for name, (query, tickers, forms) in REFUSED_CALLS.items():
                with self.subTest(collapse=collapse, call=name):
                    self.assert_no_text_keys(db, query, tickers, forms, collapse=collapse)
                    self.assertEqual(search.search_text(db, query, tickers, forms, collapse="none"),
                                     search.search_text(db, query, tickers, forms))
        # Without collapsing the store is searched as before.
        plain = search.search_text(db, "alpha", ["AAA"], None, k=10)
        self.assertEqual(len(plain), 7)
        self.assertEqual(self.find(db, collapse="none"), plain)
        self.assertEqual(self.find(db, collapse="none", keep="earliest"), plain)
        # A bad argument is still refused first, before any query (ruling F50).
        self.assert_refused(db, "unknown keep: newest", "alpha", ["AAA"], None, collapse="exact",
                            keep="newest")
        self.assert_refused(db, "bad period: 2024-Q5", "alpha", ["AAA"], None, collapse="near",
                            period="2024-Q5")
        self.assert_refused(db, "unknown collapse: fuzzy", "alpha", ["AAA"], None, collapse="fuzzy")
        # F75: after all the argument checks, the three numbers of F73 included.
        for collapse in ("exact", "near"):
            for name, value in (("near_share", 0), ("period_window", 0), ("depth", 0),
                                ("near_share", True), ("depth", 1.5)):
                with self.subTest(collapse=collapse, name=name, value=value):
                    self.assert_refused(db, f"bad {name}: {value}", "alpha", ["AAA"], None,
                                        collapse=collapse, **{name: value})


# --- SE15 ----------------------------------------------------------------------------------

def words(tag, count):
    return [f"{tag}{number}" for number in range(count)]


# Twenty-four words to a passage, so twenty five-word sequences. X is a shared opening of
# sixteen words with "alpha" as its ninth.
X = [*words("c", 8), "alpha", *words("d", 7)]
NEAR_A = " ".join(X + words("ta", 8))                    # the base text
NEAR_B = " ".join(X + words("tb", 8))                    # 12 of 20 sequences shared with A: 0.6
NEAR_B2 = " ".join(X + words("tc", 8))                   # 0.6 with A and with B
NEAR_C = " ".join(X[:15] + words("tf", 9))               # 11 of 20 shared with A: 0.55
NEAR_D = " ".join(words("y", 4) + X[4:] + words("tb", 8))   # 16 of 20 with B, 8 of 20 with A
NEAR_Z = " ".join(["alpha", *words("z", 23)])            # nothing shared
NEAR_A_COMMAS = NEAR_A.replace(" ", ", ")                # the words of A, another text key


def near_filing(number, filed, blocks, ticker="NNN", form="10-K", keyed=True):
    return filing(f"0000000050-26-{number:06d}", ticker, form, filed, blocks, keyed=keyed)


class ShingleShareTests(unittest.TestCase):
    """SE15: shingle_share(a, b)."""

    def test_the_fixture_texts_have_the_shares_the_search_tests_rely_on(self):
        for a, b, expected in ((NEAR_A, NEAR_B, 0.6), (NEAR_A, NEAR_B2, 0.6), (NEAR_B, NEAR_B2, 0.6),
                               (NEAR_A, NEAR_C, 0.55), (NEAR_B, NEAR_D, 0.8), (NEAR_A, NEAR_D, 0.4),
                               (NEAR_A, NEAR_Z, 0.0), (NEAR_A, NEAR_A, 1.0), (NEAR_B, NEAR_Z, 0.0),
                               (NEAR_A, NEAR_A_COMMAS, 1.0), (NEAR_B, NEAR_A_COMMAS, 0.6)):
            with self.subTest(a=a[-8:], b=b[-8:]):
                self.assertEqual(search.shingle_share(a, b), expected)
                self.assertEqual(search.shingle_share(b, a), expected)
                self.assertIs(type(search.shingle_share(a, b)), float)
        self.assertNotEqual(key_of(NEAR_A), key_of(NEAR_A_COMMAS))

    def test_the_share_is_counted_against_the_text_with_fewer_sequences(self):
        short = " ".join(words("w", 10))                       # 6 sequences
        longer = " ".join(words("w", 10) + words("v", 20))     # 26 sequences, 6 of them shared
        self.assertEqual(search.shingle_share(short, longer), 1.0)
        self.assertEqual(search.shingle_share(longer, short), 1.0)
        half = " ".join(words("w", 7) + words("u", 3))         # 6 sequences, 3 shared with short
        self.assertEqual(search.shingle_share(half, longer), 0.5)
        self.assertEqual(search.shingle_share(short, half), 0.5)

    def test_words_are_runs_of_letters_and_digits_with_case_folded(self):
        self.assertEqual(search.shingle_share("One, two_three; FOUR (five) six!",
                                              "one two three four five six"), 1.0)
        self.assertEqual(search.shingle_share("STRASSE one two three four", "straße one two three four"), 1.0)
        self.assertEqual(search.shingle_share("a1 b2 c3 d4 e5", "a1 b2 c3 d4 e6"), 0.0)
        # The order of the words matters.
        self.assertEqual(search.shingle_share("one two three four five", "five four three two one"), 0.0)

    def test_a_text_of_fewer_than_five_words_is_one_sequence_of_all_its_words(self):
        self.assertEqual(search.shingle_share("alpha beta gamma", "Alpha  beta, gamma"), 1.0)
        self.assertEqual(search.shingle_share("alpha", "alpha"), 1.0)
        self.assertEqual(search.shingle_share("alpha beta gamma", "alpha beta gamma delta"), 0.0)
        self.assertEqual(search.shingle_share("alpha beta gamma", "alpha beta gamma delta epsilon zeta"), 0.0)
        self.assertEqual(search.shingle_share("a b c d", "a b c d e"), 0.0)
        # Exactly five words are one five-word sequence.
        self.assertEqual(search.shingle_share("a b c d e", "x a b c d e y"), 1.0)

    def test_sequences_are_a_set(self):
        self.assertEqual(search.shingle_share("a a a a a a a", "a a a a a"), 1.0)
        # Three runs of one sequence are one sequence, so the smaller set has one member.
        self.assertEqual(search.shingle_share("a a a a a a a", "a a a a a b c"), 1.0)
        self.assertEqual(search.shingle_share("a a a a a b c", "a a a a a a a"), 1.0)

    def test_a_text_with_no_word_gives_zero(self):
        for a, b in (("", ""), ("", "alpha beta"), ("alpha beta", ""), ("?! ___", "alpha"),
                     ("?! ___", "?! ___"), ("   ", "\n")):
            with self.subTest(a=a, b=b):
                result = search.shingle_share(a, b)
                self.assertEqual(result, 0.0)
                self.assertIs(type(result), float)


class CollapseNearTests(S2TestCase):
    """SE15: search_text(collapse="near", near_share=...) and the item key `similar`.
    Ruling F4."""

    def find(self, db, tickers=("NNN",), **options):
        options.setdefault("k", 10)
        options.setdefault("collapse", "near")
        return search.search_text(db, "alpha", None if tickers is None else list(tickers), None,
                                  **options)

    def test_a_near_duplicate_is_folded_into_the_earlier_result(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_B])
        n3 = near_filing(3, "2025-03-01", [NEAR_Z])
        db = self.db([n1, n2, n3])
        plain = [evidence(n1, NEAR_A), evidence(n2, NEAR_B), evidence(n3, NEAR_Z)]
        self.assertEqual(self.find(db, collapse="exact"), plain)
        items = self.find(db)
        # The earlier one is served; the folded one is described, with no handle and no text.
        self.assertEqual(items, [
            evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01")),
            evidence(n3, NEAR_Z)])
        self.assertEqual(set(items[0]), SEARCH_KEYS | {"similar"})
        self.assertEqual(set(items[0]["similar"]), {"filings", "first_filed", "last_filed"})
        self.assertIs(type(items[0]["similar"]["filings"]), int)
        self.assertEqual(set(items[1]), SEARCH_KEYS)
        self.assertEqual(self.find(db, mode="any"), items)
        self.assertEqual(self.find(db, k=1), items[:1])

    def test_the_threshold_is_sixty_percent_inclusive_by_default(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        at = self.db([n1, near_filing(2, "2024-03-01", [NEAR_B])])        # share 0.6
        below = self.db([n1, near_filing(2, "2024-03-01", [NEAR_C])])     # share 0.55
        folded = [evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01"))]
        self.assertEqual(self.find(at), folded)
        self.assertEqual(self.find(at, near_share=0.6), folded)
        self.assertEqual(len(self.find(below)), 2)
        self.assertEqual(self.find(below), self.find(below, collapse="exact"))
        for item in self.find(below):
            self.assertEqual(set(item), SEARCH_KEYS)

    def test_near_share_moves_the_threshold(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        at = self.db([n1, near_filing(2, "2024-03-01", [NEAR_B])])        # share 0.6
        below = self.db([n1, near_filing(2, "2024-03-01", [NEAR_C])])     # share 0.55
        folded = [evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01"))]
        self.assertEqual(len(self.find(at, near_share=0.61)), 2)
        self.assertEqual(len(self.find(at, near_share=0.9)), 2)
        self.assertEqual(self.find(at, near_share=0.5), folded)
        self.assertEqual(self.find(below, near_share=0.55), folded)
        self.assertEqual(self.find(below, near_share=0.5), folded)
        self.assertEqual(len(self.find(below, near_share=0.56)), 2)
        # Under "exact" the argument does nothing.
        self.assertEqual(len(self.find(at, collapse="exact", near_share=0.01)), 2)
        self.assertEqual(self.find(at, near_share=0.01), folded)

    def test_a_share_of_one_folds_only_a_text_whose_every_sequence_is_shared(self):
        """Ruling F58: 1 is the largest share allowed."""
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_A_COMMAS])
        n3 = near_filing(3, "2025-03-01", [NEAR_B])
        db = self.db([n1, n2, n3])
        # The commas make another text key, so "exact" keeps all three.
        self.assertEqual(self.find(db, collapse="exact"),
                         [evidence(n1, NEAR_A), evidence(n2, NEAR_A_COMMAS), evidence(n3, NEAR_B)])
        for share in (1.0, 1, 0.61):
            with self.subTest(near_share=share):
                self.assertEqual(self.find(db, near_share=share), [
                    evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01")),
                    evidence(n3, NEAR_B)])
        self.assertEqual(self.find(db), [
            evidence(n1, NEAR_A, similar=similar(2, "2024-03-01", "2025-03-01"))])

    def test_a_passage_with_no_key_is_never_folded(self):
        """Ruling F52: under "near" too, however much of its text an earlier result shares."""
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_B], keyed=False)
        n3 = near_filing(3, "2025-03-01", [NEAR_A], keyed=False)
        n4 = near_filing(4, "2026-03-01", [NEAR_B2])
        db = self.db([n1, n2, n3, n4])
        items = self.find(db)
        # The two unkeyed passages stay, one of them the very text of the first result. The
        # keyed B2 after them is folded into A as usual.
        self.assertEqual(items, [
            evidence(n1, NEAR_A, similar=similar(1, "2026-03-01", "2026-03-01")),
            evidence(n2, NEAR_B), evidence(n3, NEAR_A)])
        self.assertEqual(self.find(db, near_share=0.01), items)
        unkeyed = self.db([near_filing(1, "2023-03-01", [NEAR_A, NEAR_B], keyed=False),
                           near_filing(2, "2024-03-01", [NEAR_A, NEAR_B2], keyed=False)])
        plain = search.search_text(unkeyed, "alpha", ["NNN"], None, k=10)
        self.assertEqual(len(plain), 4)
        self.assertEqual(self.find(unkeyed), plain)
        self.assertEqual(self.find(unkeyed, near_share=0.01), plain)

    def test_a_keyed_result_is_never_folded_into_an_unkeyed_one(self):
        """Ruling F74: a passage with no key takes no part in collapsing, as the result that
        is folded or as the one folded into."""
        n1 = near_filing(1, "2023-03-01", [NEAR_A], keyed=False)
        n2 = near_filing(2, "2024-03-01", [NEAR_B])           # 0.6 with A
        n3 = near_filing(3, "2025-03-01", [NEAR_A_COMMAS])    # 1.0 with A, 0.6 with B
        db = self.db([n1, n2, n3])
        plain = [evidence(n1, NEAR_A), evidence(n2, NEAR_B), evidence(n3, NEAR_A_COMMAS)]
        self.assertEqual(search.search_text(db, "alpha", ["NNN"], None, k=10), plain)
        # B stays, though the unkeyed A before it shares 0.6 of its sequences. The third
        # result folds into B, the first keyed result it is near, and not into A.
        items = self.find(db)
        self.assertEqual(items, [
            evidence(n1, NEAR_A),
            evidence(n2, NEAR_B, similar=similar(1, "2025-03-01", "2025-03-01"))])
        self.assertEqual(set(items[0]), SEARCH_KEYS)
        # At a share of 1 only the unkeyed A is near enough to the third, so nothing folds.
        self.assertEqual(self.find(db, near_share=1.0), plain)
        self.assertEqual(self.find(db, near_share=0.61), plain)
        # The unkeyed passage first, then its very text with a key: two items.
        same = self.db([near_filing(1, "2023-03-01", [NEAR_A], keyed=False),
                        near_filing(2, "2024-03-01", [NEAR_A])])
        both = search.search_text(same, "alpha", ["NNN"], None, k=10)
        self.assertEqual(len(both), 2)
        self.assertEqual(self.find(same), both)
        self.assertEqual(self.find(same, near_share=0.01), both)
        self.assertEqual(self.find(same, collapse="exact"), both)

    def test_a_result_is_compared_with_the_kept_results_only(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_B])
        n3 = near_filing(3, "2025-03-01", [NEAR_D])
        db = self.db([n1, n2, n3])
        # B folds into A. D is near B (0.8) but not near A (0.4), and B was not kept.
        self.assertEqual(self.find(db), [
            evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01")),
            evidence(n3, NEAR_D)])

    def test_a_result_near_two_kept_results_folds_into_the_first(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_D])
        n3 = near_filing(3, "2025-03-01", [NEAR_B])
        db = self.db([n1, n2, n3])
        # B is nearer to D (0.8) than to A (0.6), but A is the first kept result it is near.
        self.assertEqual(self.find(db), [
            evidence(n1, NEAR_A, similar=similar(1, "2025-03-01", "2025-03-01")),
            evidence(n2, NEAR_D)])

    def test_near_texts_of_two_companies_are_not_folded(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        o1 = near_filing(2, "2024-03-01", [NEAR_B], ticker="OOO")
        o2 = near_filing(3, "2025-03-01", [NEAR_B2], ticker="OOO")
        db = self.db([n1, o1, o2])
        expected = [evidence(n1, NEAR_A),
                    evidence(o1, NEAR_B, similar=similar(1, "2025-03-01", "2025-03-01"))]
        self.assertEqual(self.find(db, ["NNN", "OOO"]), expected)
        self.assertEqual(self.find(db, None), expected)

    def test_similar_counts_the_folded_filings_that_repeats_does_not(self):
        m1 = near_filing(1, "2022-03-01", [NEAR_A])
        m2 = near_filing(2, "2023-03-01", [NEAR_A, NEAR_B])
        m3 = near_filing(3, "2024-03-01", [NEAR_B, NEAR_B2])
        m4 = near_filing(4, "2025-03-01", [NEAR_B2])
        db = self.db([m1, m2, m3, m4])
        # Exact first: A is in m1 and m2, B in m2 and m3, B2 in m3 and m4. Then B and B2 fold
        # into A. The four folded candidates are in m2, m3 (twice) and m4: filings are
        # counted, not passages, and m2 is already counted in `repeats`.
        self.assertEqual(self.find(db), [evidence(
            m2, NEAR_A, repeats=repeats(2, "2022-03-01", "2023-03-01", True),
            similar=similar(2, "2024-03-01", "2025-03-01"))])
        self.assertEqual(self.find(db, keep="earliest"), [evidence(
            m1, NEAR_A, repeats=repeats(2, "2022-03-01", "2023-03-01", False),
            similar=similar(2, "2024-03-01", "2025-03-01"))])
        self.assertEqual(self.find(db, collapse="exact"), [
            evidence(m2, NEAR_A, repeats=repeats(2, "2022-03-01", "2023-03-01", True)),
            evidence(m3, NEAR_B, repeats=repeats(2, "2023-03-01", "2024-03-01", True)),
            evidence(m4, NEAR_B2, repeats=repeats(2, "2024-03-01", "2025-03-01", True))])

    def test_similar_is_absent_when_every_folded_filing_is_already_in_repeats(self):
        m1 = near_filing(1, "2022-03-01", [NEAR_A])
        m2 = near_filing(2, "2023-03-01", [NEAR_A, NEAR_B])
        db = self.db([m1, m2])
        items = self.find(db)
        self.assertEqual(items, [evidence(m2, NEAR_A, repeats=repeats(2, "2022-03-01", "2023-03-01", True))])
        self.assertEqual(set(items[0]), SEARCH_KEYS | {"repeats"})

    def test_similar_never_counts_the_served_filing(self):
        """Ruling F53: a near text in the served filing itself is folded and not counted,
        whether or not the item has `repeats`."""
        one = near_filing(1, "2023-03-01", [NEAR_A, NEAR_B])
        items = self.find(self.db([one]))
        self.assertEqual(items, [evidence(one, NEAR_A)])
        self.assertEqual(set(items[0]), SEARCH_KEYS)
        # Another filing's near text is counted; the served filing's still is not.
        two = near_filing(2, "2024-03-01", [NEAR_B2])
        both = self.find(self.db([one, two]))
        self.assertEqual(both, [evidence(one, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01"))])
        self.assertEqual(set(both[0]), SEARCH_KEYS | {"similar"})
        # The served copy is in a filing that is not the first candidate's: B2's group is
        # served from `late`, where A stands too, and A is folded into it.
        early = near_filing(1, "2023-03-01", [NEAR_B2])
        late = near_filing(2, "2024-03-01", [NEAR_A, NEAR_B2])
        self.assertEqual(self.find(self.db([early, late])), [
            evidence(late, NEAR_B2, block=1, repeats=repeats(2, "2023-03-01", "2024-03-01", True))])

    def test_the_texts_compared_are_those_of_the_copies_served(self):
        """Ruling F59. Copies of one text key have the same words, so which copy is compared
        cannot be seen with true keys. Here two different texts are stored under one key,
        which is the stored value search goes by (SE14)."""
        forged = "K-00000000000000aa"
        # The earlier group's served copy: A and Z share a key, B is near A and not near Z.
        g1 = near_filing(1, "2023-03-01", [NEAR_A], keyed=forged)
        g2 = near_filing(2, "2024-03-01", [NEAR_B])
        g3 = near_filing(3, "2025-03-01", [NEAR_Z], keyed=forged)
        db = self.db([g1, g2, g3])
        self.assertEqual(self.find(db), [
            evidence(g3, NEAR_Z, repeats=repeats(2, "2023-03-01", "2025-03-01", False)),
            evidence(g2, NEAR_B)])
        self.assertEqual(self.find(db, keep="earliest"), [
            evidence(g1, NEAR_A, repeats=repeats(2, "2023-03-01", "2025-03-01", False),
                     similar=similar(1, "2024-03-01", "2024-03-01"))])
        # The later group's served copy: Z and B share a key, and only B is near A.
        h1 = near_filing(1, "2023-03-01", [NEAR_A])
        h2 = near_filing(2, "2024-03-01", [NEAR_Z], keyed=forged)
        h3 = near_filing(3, "2025-03-01", [NEAR_B], keyed=forged)
        db = self.db([h1, h2, h3])
        self.assertEqual(self.find(db), [
            evidence(h1, NEAR_A, similar=similar(2, "2024-03-01", "2025-03-01"))])
        self.assertEqual(self.find(db, keep="earliest"), [
            evidence(h1, NEAR_A),
            evidence(h2, NEAR_Z, repeats=repeats(2, "2024-03-01", "2025-03-01", False))])

    def test_similar_counts_candidates_only(self):
        n1 = near_filing(1, "2023-03-01", [NEAR_A])
        n2 = near_filing(2, "2024-03-01", [NEAR_B])
        n3 = near_filing(3, "2025-03-01", [NEAR_B2])
        db = self.db([n1, n2, n3])
        self.assertEqual(self.find(db), [evidence(n1, NEAR_A, similar=similar(2, "2024-03-01", "2025-03-01"))])
        # With a pool of two, B2 is not considered, though it is in the store.
        self.assertEqual(self.find(db, k=1, depth=2),
                         [evidence(n1, NEAR_A, similar=similar(1, "2024-03-01", "2024-03-01"))])
        self.assertEqual(self.find(db, k=1, depth=1), [evidence(n1, NEAR_A)])

    def test_near_collapses_exact_repeats_first(self):
        db = self.db(EXACT_FILINGS)
        exact = search.search_text(db, "alpha", ["AAA"], None, k=10, collapse="exact")
        self.assertEqual(len(exact), 3)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None, k=10, collapse="near"), exact)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None, k=10, collapse="near",
                                            keep="earliest"),
                         search.search_text(db, "alpha", ["AAA"], None, k=10, collapse="exact",
                                            keep="earliest"))

    def test_with_a_period_the_preferred_filings_version_is_the_one_kept(self):
        n1 = near_filing(1, "2024-02-10", [NEAR_A])
        n2 = near_filing(2, "2025-02-10", [NEAR_B])
        db = self.db([n1, n2])
        self.assertEqual(self.find(db), [evidence(n1, NEAR_A, similar=similar(1, "2025-02-10", "2025-02-10"))])
        # Ruling F3: the boost comes first, so the version from the period named leads and
        # the other period's version is the one folded away.
        self.assertEqual(self.find(db, period="2025-early"),
                         [evidence(n2, NEAR_B, similar=similar(1, "2024-02-10", "2024-02-10"))])
        self.assertEqual(self.find(db, period="2024-early"),
                         [evidence(n1, NEAR_A, similar=similar(1, "2025-02-10", "2025-02-10"))])


# --- The argument checks -------------------------------------------------------------------

REFUSED_CALLS = {
    "plain": ("alpha", ["AAA"], None),
    "no word": ("?! ___", ["AAA"], ["10-K"]),
    "empty tickers": ("alpha", [], None),
    "empty forms": ("alpha", ["AAA"], []),
    "no filter": ("alpha", None, None),
    "nothing matches": ("missingword", ["AAA"], None),
}
BAD_FOUR = {   # in the order of ruling F50
    "mode": ("some", "unknown mode: some"),
    "collapse": ("fuzzy", "unknown collapse: fuzzy"),
    "keep": ("newest", "unknown keep: newest"),
    "period": ("2024-Q5", "bad period: 2024-Q5"),
}
BAD_NUMBERS = {   # rulings F58 and F73 (the type: a bool is not a number here)
    "near_share": (0, 0.0, -0.5, 1.01, 2, 60, True, False, "0.6", None),
    "period_window": (0, -1, 1.5, "10", None, True, False, 50.0),
    "depth": (0, -3, 2.5, "100", None, True, False, 100.0),
}


class ArgumentCheckTests(S2TestCase):
    """Rulings F50, F58 and F73: which bad argument of search_text is reported, and when."""

    def setUp(self):
        self.store = self.db(EXACT_FILINGS)

    def test_the_checks_run_in_the_order_mode_collapse_keep_period(self):
        """Ruling F50. With several bad values the first of the four in that order is the
        one reported, and no query has run by then."""
        names = list(BAD_FOUR)
        self.assertEqual(names, ["mode", "collapse", "keep", "period"])
        for size in range(1, 5):
            for chosen in itertools.combinations(names, size):
                options = {name: BAD_FOUR[name][0] for name in chosen}
                for call, arguments in REFUSED_CALLS.items():
                    with self.subTest(bad=chosen, call=call):
                        self.assert_refused(self.store, BAD_FOUR[chosen[0]][1], *arguments, **options)
        # Given in another order, and with the valid values that use the bad one.
        self.assert_refused(self.store, "unknown collapse: fuzzy", "alpha", ["AAA"], None,
                            period="garbage", keep="first", collapse="fuzzy", mode="any")
        self.assert_refused(self.store, "unknown keep: first", "alpha", ["AAA"], None,
                            period="garbage", keep="first", collapse="near", drop_names=True)

    def test_near_share_period_window_and_depth_must_be_in_range(self):
        """Ruling F58: ValueError("bad <name>: <value>"), whether or not the call would use
        the argument. Ruling F73: before any query; `near_share` must be an int or a float
        and not a bool, `period_window` and `depth` ints and not bools."""
        for name, values in BAD_NUMBERS.items():
            for value in values:
                for call, arguments in REFUSED_CALLS.items():
                    for options in ({}, {"collapse": "exact"}, {"collapse": "near", "period": "2024"},
                                    {"period": "2024-early", "mode": "any"}, {"drop_names": True}):
                        with self.subTest(name=name, value=value, call=call, options=options):
                            self.assert_refused(self.store, f"bad {name}: {value}", *arguments,
                                                **{name: value}, **options)

    def test_the_three_numbers_are_checked_in_the_order_near_share_period_window_depth(self):
        """Ruling F73. With several bad values the first of the three in that order is the
        one reported, and no query has run by then."""
        names = list(BAD_NUMBERS)
        self.assertEqual(names, ["near_share", "period_window", "depth"])
        for size in range(1, 4):
            for chosen in itertools.combinations(names, size):
                for pick in (0, 1, 5):
                    options = {name: BAD_NUMBERS[name][pick] for name in chosen}
                    message = f"bad {chosen[0]}: {options[chosen[0]]}"
                    for call, arguments in REFUSED_CALLS.items():
                        with self.subTest(bad=chosen, pick=pick, call=call):
                            self.assert_refused(self.store, message, *arguments, **options)
        # Given in another order, with a collapse and a period that would use them.
        self.assert_refused(self.store, "bad near_share: True", "alpha", ["AAA"], None, depth=True,
                            period_window=False, near_share=True, collapse="near", period="2024")
        self.assert_refused(self.store, "bad period_window: False", "alpha", ["AAA"], None, depth=True,
                            period_window=False, collapse="exact")
        self.assert_refused(self.store, "bad depth: 2.5", "alpha", ["AAA"], None, depth=2.5,
                            period_window=1, near_share=1)

    def test_they_are_checked_after_the_four(self):
        """Ruling F58: a bad mode, collapse, keep or period is reported first."""
        for four, (bad, message) in BAD_FOUR.items():
            for name, values in BAD_NUMBERS.items():
                for value in values[:3]:
                    with self.subTest(four=four, name=name, value=value):
                        self.assert_refused(self.store, message, "alpha", ["AAA"], None,
                                            **{four: bad, name: value})
        self.assert_refused(self.store, "bad period: 2024-Q5", "alpha", ["AAA"], None, period="2024-Q5",
                            near_share=0, period_window=0, depth=0)

    def test_the_smallest_and_largest_allowed_values_are_accepted(self):
        plain = search.search_text(self.store, "alpha", ["AAA"], None, k=10)
        self.assertEqual(len(plain), 7)
        for share in (1, 1.0, 0.6, 0.001):
            with self.subTest(near_share=share):
                self.assertEqual(search.search_text(self.store, "alpha", ["AAA"], None, k=10,
                                                    near_share=share), plain)
        self.assertEqual(search.search_text(self.store, "alpha", ["AAA"], None, k=10, depth=1,
                                            period_window=1), plain)
        exact = search.search_text(self.store, "alpha", ["AAA"], None, k=10, collapse="exact")
        self.assertEqual(len(exact), 3)
        # T, U and V share no word sequence, so no share above 0 folds them.
        for share in (1, 1.0, 0.001):
            with self.subTest(near_share=share, collapse="near"):
                self.assertEqual(search.search_text(self.store, "alpha", ["AAA"], None, k=10,
                                                    collapse="near", near_share=share), exact)
        # A pool of one and a window of one, with a period: E_LATE's T is the one candidate.
        self.assertEqual(
            search.search_text(self.store, "alpha", ["AAA"], None, k=1, depth=1, period_window=1,
                               period="2024-early", collapse="exact"),
            [evidence(E_K24, T, repeats=repeats(4, "2023-02-10", "2025-02-10", True))])


# --- The arguments -------------------------------------------------------------------------

class SignatureTests(S2TestCase):
    """B8: the new arguments of search_text and their defaults."""

    def test_the_new_arguments_follow_mode_in_the_stated_order_with_the_stated_defaults(self):
        """B8, stated by calling: ruling F22 is open, so the parameters of search_text are not
        inspected. The seven new arguments are given by position after `mode`, in the stated
        order; the defaults are pinned one by one in the tests of SE10, SE13, SE14 and SE15."""
        db = self.db(EXACT_FILINGS)
        # Every stated default, by position, is the bare call.
        bare = search.search_text(db, "alpha", ["AAA"], None)
        self.assertEqual(len(bare), 5)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None, 5, 300, "all",
                                            False, None, 50, 100, "none", "latest", 0.6), bare)
        # Other values by position are the same values by name.
        named = search.search_text(db, "alpha", ["AAA"], None, k=2, snippet_chars=9, mode="any",
                                   drop_names=True, period="2024-early", period_window=3, depth=4,
                                   collapse="near", keep="earliest", near_share=0.5)
        self.assertEqual(len(named), 2)
        self.assertEqual(search.search_text(db, "alpha", ["AAA"], None, 2, 9, "any",
                                            True, "2024-early", 3, 4, "near", "earliest", 0.5), named)
        self.assertNotEqual(named, bare[:2])
        # Each place is its own argument: a bad value given there is reported under its name.
        good = [5, 300, "all", False, None, 50, 100, "none", "latest", 0.6]
        places = {2: ("some", "unknown mode: some"), 4: ("2024-Q5", "bad period: 2024-Q5"),
                  5: (0, "bad period_window: 0"), 6: (0, "bad depth: 0"),
                  7: ("fuzzy", "unknown collapse: fuzzy"), 8: ("newest", "unknown keep: newest"),
                  9: (0, "bad near_share: 0")}
        for place, (bad, message) in places.items():
            with self.subTest(place=place):
                given = list(good)
                given[place] = bad
                self.assert_refused(db, message, "alpha", ["AAA"], None, *given)

    def test_the_new_functions_take_the_stated_arguments(self):
        for name, expected in (("text_key", ["text"]), ("name_words", ["db", "tickers"]),
                               ("read_period", ["text"]), ("period_filings", ["db", "ticker", "period"]),
                               ("shingle_share", ["a", "b"])):
            with self.subTest(function=name):
                parameters = inspect.signature(getattr(search, name)).parameters
                self.assertEqual(list(parameters), expected)
                for parameter in parameters.values():
                    self.assertIs(parameter.default, inspect.Parameter.empty)

    def test_every_default_spelled_out_gives_the_result_of_the_bare_call(self):
        db = self.db([*EXACT_FILINGS, X1, X2, X3, C1], DROP_COMPANIES)
        calls = [("alpha", ["AAA"], None, {}), ("alpha", ["AAA"], ["10-K"], {"k": 2}),
                 ("alpha steady", None, None, {"mode": "any", "k": 10}),
                 ("Exxon Mobil pipeline", ["XOM"], None, {"snippet_chars": 9}),
                 ("?!", ["AAA"], None, {}), ("alpha", [], None, {})]
        for query, tickers, forms, options in calls:
            with self.subTest(query=query, tickers=tickers, options=options):
                bare = search.search_text(db, query, tickers, forms, **options)
                spelled = search.search_text(db, query, tickers, forms, drop_names=False, period=None,
                                             period_window=50, depth=100, collapse="none",
                                             keep="latest", near_share=0.6, **options)
                self.assertEqual(spelled, bare)
                for item in spelled:
                    self.assertEqual(set(item), SEARCH_KEYS)


if __name__ == "__main__":
    unittest.main()
