"""S8 CO1–CO4. The catalog, hand aliases and filings below are all local fixtures."""
import dataclasses
import hashlib
import importlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tests.support.s1b import build_store, filing


def entry(cik, ticker, name, names, sector, sub_industry, *, classes=(), aliases=(), former=()):
    return {
        "cik": cik, "name": name, "tickers": [ticker, *classes],
        "ticker_aliases": sorted({ticker, *classes, *aliases}), "names": names,
        "former_names": list(former), "sic": "7370", "sic_label": "Services",
        "sector": sector, "sub_industry": sub_industry,
    }


TECH = "Information Technology"
BANK = "Financials", "Regional Banks"
MEDIA = "Communication Services", "Interactive Media & Services"
OIL = "Energy", "Integrated Oil & Gas"
CATALOG = [
    entry(19617, "JPM", "JPMORGAN CHASE & CO", ["jpmorgan chase and"], "Financials", "Diversified Banks"),
    entry(34088, "XOM", "EXXON MOBIL CORP", ["exxon mobil"], *OIL),
    entry(49196, "HBAN", "HUNTINGTON BANCSHARES INC /MD/", ["huntington bancshares"], *BANK),
    entry(59478, "LLY", "ELI LILLY & Co", ["eli lilly and"], "Health Care", "Pharmaceuticals"),
    entry(60667, "LOW", "LOWES COMPANIES INC", ["lowes"], "Consumer Discretionary", "Home Improvement Retail"),
    entry(91576, "KEY", "KeyCorp", ["keycorp"], *BANK),
    entry(320193, "AAPL", "Apple Inc.", ["apple"], TECH, "Technology Hardware, Storage & Peripherals"),
    entry(789019, "MSFT", "MICROSOFT CORP", ["microsoft"], TECH, "Systems Software"),
    entry(1045810, "NVDA", "NVIDIA CORP", ["nvidia"], TECH, "Semiconductors"),
    entry(1067983, "BRK.B", "BERKSHIRE HATHAWAY INC", ["berkshire hathaway"], "Financials",
          "Multi-Sector Holdings", aliases=("BRK-B", "BRK", "BRK-A", "BRK.A")),
    entry(1281761, "RF", "REGIONS FINANCIAL CORP", ["regions financial", "regions"], *BANK),
    entry(1318605, "TSLA", "Tesla, Inc.", ["tesla"], "Consumer Discretionary", "Automobile Manufacturers"),
    entry(1326801, "META", "Meta Platforms, Inc.", ["meta platforms", "meta"], *MEDIA, former=("facebook",)),
    entry(1652044, "GOOGL", "Alphabet Inc.", ["alphabet"], *MEDIA, classes=("GOOG",)),
    entry(2115436, "XOM", "ExxonMobil Holdings Corp", ["exxonmobil"], *OIL),
]
ALIASES = {
    "v": 1, "names": {"google": "GOOGL", "berkshire": "BRK.B"},
    "common_words": ["target"], "ticker_words": ["KEY", "LOW"],
    "sectors": {"banks": ["Diversified Banks", "Regional Banks"], "big pharma": ["Pharmaceuticals"]},
}
STORED = ("RF", "GOOGL", "MSFT", "META", "BRK.B", "LOW", "NVDA", "XOM", "LLY", "HBAN", "KEY", "AAPL", "JPM")


class NormaliseTests(unittest.TestCase):
    def test_normalise(self):
        from filingqa.companies import normalise

        for raw, expected in [
            ("AT&T Inc.", "at and t inc"), ("Lowe's", "lowes"), ("Lowe’s", "lowes"),
            ("Coca-Cola", "coca cola"),
            ("JPMORGAN CHASE & CO", "jpmorgan chase and co"), ("  Straße_42/É  ", "strasse 42"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(normalise(text=raw), expected)


class CompanyFixture(unittest.TestCase):
    def setUp(self):
        self.api = importlib.import_module("filingqa.companies")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.catalog = self.root / "fixture-companies.json"
        self.aliases = self.root / "hand-aliases.json"
        self.store = self.root / "store.sqlite"

    def resources(self, entries=CATALOG, aliases=ALIASES):
        catalog = {"v": 1, "source": {"catalog_sha256": "0" * 64, "submissions": len(entries)},
                   "companies": sorted(entries, key=lambda row: row["cik"])}
        for path, value in ((self.catalog, catalog), (self.aliases, aliases)):
            path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    def filings(self, tickers):
        build_store(self.store, [
            filing(f"0000000001-25-{i:06d}", ticker, "10-K", "2025-03-01", [])
            for i, ticker in enumerate(tickers, 1)
        ])

    def load(self):
        return self.api.load(store_path=self.store, companies_path=self.catalog, aliases_path=self.aliases)

    def table(self, entries=CATALOG, stored=STORED, aliases=ALIASES):
        self.resources(entries, aliases)
        self.filings(stored)
        return self.load()


class LoadTests(CompanyFixture):
    def test_explicit_paths(self):
        self.resources()
        self.filings((*STORED, "MSFT"))
        raw = self.store.read_bytes()
        table = self.load()
        self.assertIsInstance(table, self.api.Table)
        self.assertTrue(dataclasses.is_dataclass(table))
        self.assertEqual(table.companies, tuple(CATALOG))
        self.assertEqual(table.aliases, ALIASES)
        self.assertIsInstance(table.stored, frozenset)
        self.assertEqual(table.stored, frozenset(STORED))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            table.sha256 = ""
        self.assertEqual(self.store.read_bytes(), raw)

    def test_digest_and_membership_on_reload(self):
        first = self.table()
        cat, aliases = self.catalog.read_bytes(), self.aliases.read_bytes()
        self.assertEqual(first.sha256, hashlib.sha256(cat + b"\0" + aliases + b"\0").hexdigest())
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("INSERT INTO filing (accession, ticker) VALUES ('0000000001-26-000001', 'TSLA')")
        before_load = self.store.read_bytes()
        second = self.load()
        self.assertEqual(second.stored, first.stored | {"TSLA"})
        self.assertEqual(second.sha256, first.sha256)
        self.assertEqual((self.catalog.read_bytes(), self.aliases.read_bytes()), (cat, aliases))
        self.assertEqual(self.store.read_bytes(), before_load)
        self.aliases.write_bytes(aliases + b" ")
        self.assertEqual(self.load().sha256, hashlib.sha256(cat + b"\0" + aliases + b" \0").hexdigest())
        self.catalog.write_bytes(b"\n" + cat)
        self.assertEqual(self.load().sha256, hashlib.sha256(b"\n" + cat + b"\0" + aliases + b" \0").hexdigest())

    def test_no_store(self):
        self.resources()
        table = self.api.load(companies_path=self.catalog, aliases_path=self.aliases)
        self.assertIsInstance(table.stored, frozenset)
        self.assertEqual(table.stored, frozenset())

    def test_read_only_open_cannot_create_a_store(self):
        self.resources()
        # Opening read-only cannot create a database. The missing-store error type
        # and message are unspecified, so only observe the filesystem effect.
        try:
            self.load()
        except Exception:
            pass
        self.assertFalse(self.store.exists())

    def test_package_defaults(self):
        # Import a private package copy so __file__, importlib.resources and module-level
        # defaults all see the fixture. Run from a different directory from the package.
        self.resources()
        package = self.root / "install" / "filingqa"
        source = Path(self.api.__file__).resolve().parent
        shutil.copytree(source, package, ignore=shutil.ignore_patterns(
            "__pycache__", ".env*", "companies.json", "company_aliases.json"))
        shutil.copyfile(self.catalog, package / "resources" / "companies.json")
        shutil.copyfile(self.aliases, package / "resources" / "company_aliases.json")
        child = """
import sys
sys.path[:0] = sys.argv[1:]
from filingqa.companies import load
print(load().sha256)
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", child, str(package.parent),
                                 str(source.parent / "scripts")], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), self.api.load(companies_path=self.catalog,
                                                               aliases_path=self.aliases).sha256)

    def test_bad_resource_names_file(self):
        for problem in ("missing", "not JSON", "wrong v"):
            messages = []
            for path in (self.catalog, self.aliases):
                with self.subTest(path=path.name, problem=problem):
                    self.resources()
                    if problem == "missing":
                        path.unlink()
                    elif problem == "not JSON":
                        path.write_bytes(b"{")
                    else:
                        value = json.loads(path.read_bytes())
                        path.write_text(json.dumps({**value, "v": 2}), encoding="utf-8")
                    with self.assertRaises(ValueError) as error:
                        self.api.load(companies_path=self.catalog, aliases_path=self.aliases)
                    self.assertIn(path.name, str(error.exception))
                    messages.append(str(error.exception))
            # Both filenames may appear as context. Swapping which file is bad
            # must still let the reader distinguish the two diagnoses.
            self.assertEqual(len(set(messages)), 2)

    def test_invalid_alias_target(self):
        self.resources(aliases={**ALIASES, "names": {"google": "GOOGL", "other": "NOPE"}})
        with self.assertRaises(ValueError) as error:
            self.api.load(companies_path=self.catalog, aliases_path=self.aliases)
        self.assertIn(self.aliases.name, str(error.exception))


class LookupTests(CompanyFixture):
    def test_match_kinds_and_membership(self):
        table = self.table()
        for text, status, ticker, name, how in [
            ("GOOGL", "found", "GOOGL", "Alphabet Inc.", "ticker"),
            ("gOoG", "found", "GOOGL", "Alphabet Inc.", "share class"),
            ("BRK-B", "found", "BRK.B", "BERKSHIRE HATHAWAY INC", "share class"),
            ("BRK.A", "found", "BRK.B", "BERKSHIRE HATHAWAY INC", "share class"),
            ("Meta Platforms", "found", "META", "Meta Platforms, Inc.", "name"),
            ("Regions", "found", "RF", "REGIONS FINANCIAL CORP", "name"),
            ("Facebook", "found", "META", "Meta Platforms, Inc.", "former name"),
            ("GoOgLe", "found", "GOOGL", "Alphabet Inc.", "alias"),
            ("Tesla", "not_in_corpus", "TSLA", "Tesla, Inc.", "name"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.api.lookup(table=table, text=text),
                                 {"status": status, "ticker": ticker, "name": name, "how": how})

    def test_precedence(self):
        table = self.table(stored=(*STORED, "GOOG"),
                           aliases={**ALIASES, "names": {"msft": "META", "microsoft": "GOOGL"}})
        for text, ticker, how in [("MSFT", "MSFT", "ticker"), ("Microsoft", "GOOGL", "alias"),
                                  ("GOOG", "GOOG", "ticker"), ("GOOGL", "GOOGL", "ticker")]:
            with self.subTest(text=text):
                match = self.api.lookup(table, text)
                self.assertEqual((match["ticker"], match["how"]), (ticker, how))

    def test_only_second_share_class_stored(self):
        table = self.table(stored=("GOOG",))
        for text, how in [("GOOG", "ticker"), ("GOOGL", "share class"), ("Alphabet", "name")]:
            with self.subTest(text=text):
                self.assertEqual(self.api.lookup(table, text), {
                    "status": "found", "ticker": "GOOG", "name": "Alphabet Inc.", "how": how})

    def test_explicit_tickers_excluded_from_question_text(self):
        citi = entry(831001, "C", "Citigroup Inc.", ["citigroup"], *BANK)
        table = self.table([*CATALOG, citi], [*STORED, "C"])
        for ticker, name in [("C", "Citigroup Inc."), ("KEY", "KeyCorp"), ("LOW", "LOWES COMPANIES INC")]:
            with self.subTest(ticker=ticker):
                self.assertEqual(self.api.lookup(table, ticker), {
                    "status": "found", "ticker": ticker, "name": name, "how": "ticker"})

    def test_catalog_only_spellings(self):
        table = self.table(stored=("MSFT",))
        for text, ticker, name, how in [("TSLA", "TSLA", "Tesla, Inc.", "ticker"),
                                        ("BRK-A", "BRK.B", "BERKSHIRE HATHAWAY INC", "share class"),
                                        ("Google", "GOOGL", "Alphabet Inc.", "alias")]:
            with self.subTest(text=text):
                self.assertEqual(self.api.lookup(table, text), {
                    "status": "not_in_corpus", "ticker": ticker, "name": name, "how": how})
        # Neither Alphabet class is stored. B5 still identifies the company,
        # without specifying which catalog ticker represents it in this case.
        match = self.api.lookup(table, "GOOG")
        self.assertEqual(match["status"], "not_in_corpus")
        self.assertEqual(match["name"], "Alphabet Inc.")
        self.assertIn(match["ticker"], ("GOOG", "GOOGL"))

    def test_nearest_ranking(self):
        # Against "alphabet", alphabe scores 14/15, the tied names 14/16,
        # alpha 10/13. The closest spelling belongs to a company with no filing.
        spellings = [("ZZZ", "alphabef"), ("MMM", "alphabe"), ("AAA", "alphabed"),
                     ("BBB", "alpha"), ("OUT", "alphabetx")]
        entries = [entry(i, ticker, name.title(), [name], *BANK)
                   for i, (ticker, name) in enumerate(spellings, 1)]
        table = self.table(entries, ["ZZZ", "MMM", "AAA", "BBB"], {**ALIASES, "names": {}})
        self.assertEqual(self.api.lookup(table, " ALPHABET! "), {"status": "unknown", "nearest": [
            {"ticker": "MMM", "name": "Alphabe"}, {"ticker": "AAA", "name": "Alphabed"},
            {"ticker": "ZZZ", "name": "Alphabef"}]})

    def test_nearest_cutoff_and_sources(self):
        # Against abcde, abczz scores 6/10, while abczzz scores only 6/11.
        table = self.table([entry(1, "THR", "Abczz", ["abczz"], *BANK),
                            entry(2, "LOW", "Abczzz", ["abczzz"], *BANK)],
                           ["THR", "LOW"], {**ALIASES, "names": {"periwinkle": "THR"}})
        for text, nearest in [("abcde", ["THR"]), ("PERIWINKL!", ["THR"]), ("thrx", ["THR"]), ("qqqq", [])]:
            with self.subTest(text=text):
                self.assertEqual(self.api.lookup(table, text), {"status": "unknown", "nearest": [
                    {"ticker": ticker, "name": "Abczz"} for ticker in nearest]})

    def test_shared_xom(self):
        table = self.table()
        nearest = self.api.lookup(table, "exxon mobilx")
        self.assertEqual(nearest["status"], "unknown")
        self.assertEqual([item["ticker"] for item in nearest["nearest"]], ["XOM"])
        for text in ("XOM", "Exxon Mobil", "ExxonMobil"):
            with self.subTest(text=text):
                match = self.api.lookup(table, text)
                self.assertEqual((match["status"], match["ticker"]), ("found", "XOM"))


class ResolveTests(CompanyFixture):
    def resolve(self, table, question):
        answer = self.api.resolve(table=table, question=question)
        self.assertEqual(list(answer), ["v", "companies", "sectors", "not_in_corpus", "table_sha256"])
        self.assertEqual(answer["v"], 1)
        self.assertEqual(answer["table_sha256"], table.sha256)
        for group, keys in (("companies", ["ticker", "name", "how", "text"]),
                            ("sectors", ["label", "text", "tickers"]),
                            ("not_in_corpus", ["ticker", "name", "text"])):
            for item in answer[group]:
                self.assertEqual(list(item), keys)
        return answer

    def test_market_questions(self):
        table = self.table()
        answer = self.resolve(table, "How do Microsoft and Alphabet each describe cloud demand?")
        self.assertEqual(answer["companies"], [
            {"ticker": "MSFT", "name": "MICROSOFT CORP", "how": "name", "text": "Microsoft"},
            {"ticker": "GOOGL", "name": "Alphabet Inc.", "how": "name", "text": "Alphabet"},
        ])
        self.assertEqual((answer["sectors"], answer["not_in_corpus"]), ([], []))
        answer = self.resolve(table, "What do the antitrust cases against Google concern?")
        self.assertEqual(answer["companies"], [
            {"ticker": "GOOGL", "name": "Alphabet Inc.", "how": "alias", "text": "Google"}])
        answer = self.resolve(table, "Compare Microsoft with GOOGL.")
        self.assertEqual([m["ticker"] for m in answer["companies"]], ["MSFT", "GOOGL"])

    def test_ticker_tokens(self):
        citi = entry(831001, "C", "Citigroup Inc.", ["citigroup"], *BANK)
        table = self.table([*CATALOG, citi], [*STORED, "C"])
        answer = self.resolve(table, "msft MsFt xMSFT MSFTz KEY LOW C ZZZZ pineapple FaceBookish googled; "
                                     "RF, GOOG and BRK-A.")
        self.assertEqual([(m["ticker"], m["how"], m["text"]) for m in answer["companies"]],
                         [("RF", "ticker", "RF"), ("GOOGL", "share class", "GOOG"),
                          ("BRK.B", "share class", "BRK-A")])
        self.assertEqual(answer["not_in_corpus"], [])

    def test_common_word_capital(self):
        target = entry(27419, "TGT", "Target Corp", ["target"], *BANK)
        table = self.table([*CATALOG, target], [*STORED, "TGT"])
        for written, matches in [("target", []), ("tArget", []), ("Target", ["TGT"]), ("TARGET", ["TGT"])]:
            with self.subTest(written=written):
                answer = self.resolve(table, f"What prices did {written} set?")
                self.assertEqual([item["ticker"] for item in answer["companies"]], matches)
        answer = self.resolve(table, "Did the target change after Target reported?")
        self.assertEqual(answer["companies"], [
            {"ticker": "TGT", "name": "Target Corp", "how": "name", "text": "Target"}])

    def test_possessives_and_name_sources(self):
        table = self.table()
        for lowes in ("Lowe's", "Lowe’s"):
            with self.subTest(lowes=lowes):
                answer = self.resolve(table, f"Compare Apple's, {lowes}, Facebook and regions.")
                self.assertEqual([(m["ticker"], m["how"], m["text"]) for m in answer["companies"]], [
                    ("AAPL", "name", "Apple's"), ("LOW", "name", lowes),
                    ("META", "former name", "Facebook"), ("RF", "name", "regions")])

    def test_shared_xom(self):
        answer = self.resolve(self.table(), "Compare Exxon Mobil and ExxonMobil.")
        self.assertEqual([item["ticker"] for item in answer["companies"]], ["XOM"])

    def test_longest_span(self):
        # The longer overlapping phrase begins after the shorter one.
        aliases = {**ALIASES, "names": {"bank of": "HBAN", "of north america": "KEY"}}
        table = self.table(aliases=aliases)
        answer = self.resolve(table, "Compare BANK of North America with bank of.")
        self.assertEqual([(m["ticker"], m["text"]) for m in answer["companies"]],
                         [("KEY", "of North America"), ("HBAN", "bank of")])

    def test_sectors(self):
        table = self.table()
        for question, label, text, tickers in [
            ("Which regional banks report losses?", "Regional Banks", "regional banks", ["HBAN", "KEY", "RF"]),
            ("How do semiconductor companies describe China?", "Semiconductors", "semiconductor", ["NVDA"]),
            ("Discuss Semiconductors.", "Semiconductors", "Semiconductors", ["NVDA"]),
        ]:
            with self.subTest(question=question):
                answer = self.resolve(table, question)
                self.assertEqual(answer["companies"], [])
                self.assertEqual(answer["sectors"], [{"label": label, "text": text, "tickers": tickers}])
        answer = self.resolve(table, "How does Big Pharma set prices?")
        self.assertEqual([(s["text"], s["tickers"]) for s in answer["sectors"]], [("Big Pharma", ["LLY"])])
        banks = self.resolve(table, "How do banks price deposits?")["sectors"]
        # Both labels start at the same word, so their relative order is immaterial.
        self.assertCountEqual(banks, [
            {"label": "Diversified Banks", "text": "banks", "tickers": ["JPM"]},
            {"label": "Regional Banks", "text": "banks", "tickers": ["HBAN", "KEY", "RF"]}])
        bare = self.resolve(table, "What did Information Technology report?")
        self.assertEqual((bare["companies"], bare["sectors"], bare["not_in_corpus"]), ([], [], []))
        mixed = self.resolve(table, "How do regional banks compare with Apple?")
        self.assertEqual([m["ticker"] for m in mixed["companies"]], ["AAPL"])
        self.assertEqual(mixed["sectors"], [])

    def test_sector_order(self):
        answer = self.resolve(self.table(), "Compare Semiconductors and Regional Banks.")
        self.assertEqual([s["label"] for s in answer["sectors"]], ["Semiconductors", "Regional Banks"])

    def test_sector_limit(self):
        tickers = [f"B{i:02d}" for i in range(22)]
        rows = [entry(i, ticker, f"Bank {i}", [f"bank {i}"], *BANK)
                for i, ticker in enumerate(reversed(tickers), 1)]
        table = self.table(rows, tickers[1:], {**ALIASES, "names": {}})
        sector, = self.resolve(table, "regional banks")["sectors"]
        self.assertEqual(sector["tickers"], tickers[1:21])

    def test_company_limit(self):
        tickers = [f"Q{i:02d}" for i in range(13)]
        rows = [entry(i, ticker, f"Firm {i}", [f"firm {i}"], *BANK) for i, ticker in enumerate(tickers, 1)]
        table = self.table(rows, tickers, {**ALIASES, "names": {}})
        # The last token is a ticker. A ticker-first pass would displace the
        # twelfth company even if it re-sorted the retained matches afterward.
        mentions = [ticker if i % 2 == 0 else f"Firm {i + 1}" for i, ticker in enumerate(tickers)]
        companies = self.resolve(table, ", ".join(reversed(mentions)))["companies"]
        self.assertEqual([m["ticker"] for m in companies], list(reversed(tickers))[:12])

    def test_not_in_corpus(self):
        table = self.table(stored=("MSFT",))
        answer = self.resolve(table, "Tesla, Microsoft and Alphabet.")
        self.assertEqual([m["ticker"] for m in answer["companies"]], ["MSFT"])
        self.assertEqual(answer["not_in_corpus"], [
            {"ticker": "TSLA", "name": "Tesla, Inc.", "text": "Tesla"},
            {"ticker": "GOOGL", "name": "Alphabet Inc.", "text": "Alphabet"},
        ])
        answer = self.resolve(table, "TSLA, BRK-A and Google.")
        self.assertEqual(answer["companies"], [])
        self.assertEqual(answer["not_in_corpus"], [
            {"ticker": "TSLA", "name": "Tesla, Inc.", "text": "TSLA"},
            {"ticker": "BRK.B", "name": "BERKSHIRE HATHAWAY INC", "text": "BRK-A"},
            {"ticker": "GOOGL", "name": "Alphabet Inc.", "text": "Google"}])
        answer = self.resolve(table, "Did GOOG report?")
        self.assertEqual(answer["companies"], [])
        self.assertEqual(len(answer["not_in_corpus"]), 1)
        match = answer["not_in_corpus"][0]
        self.assertEqual((match["name"], match["text"]), ("Alphabet Inc.", "GOOG"))
        self.assertIn(match["ticker"], ("GOOG", "GOOGL"))

    def test_only_second_share_class_stored(self):
        table = self.table(stored=("GOOG",))
        answer = self.resolve(table, "What did Alphabet report?")
        self.assertEqual(answer["companies"], [
            {"ticker": "GOOG", "name": "Alphabet Inc.", "how": "name", "text": "Alphabet"}])
        self.assertEqual(answer["not_in_corpus"], [])

    def test_text_limit(self):
        # A two-byte letter per word distinguishes Unicode code points from UTF-8 bytes.
        base = "Straße " * 8
        aliases = {"v": 1, "names": {}, "common_words": [], "ticker_words": [], "sectors": {}}
        phrases = [base + tail for tail in ("West", "North")]
        rows = [entry(i, f"L{i}", phrase, [phrase.casefold()], *BANK) for i, phrase in enumerate(phrases, 1)]
        table = self.table(rows, ["L1", "L2"], aliases)
        for index, written in enumerate(phrases, 1):
            with self.subTest(length=len(written)):
                item, = self.resolve(table, written)["companies"]
                self.assertEqual(item["ticker"], f"L{index}")
                text = item["text"]
                self.assertTrue(text and written.startswith(text))
                self.assertLessEqual(len(text), 60)
                if len(written) <= 60:
                    self.assertEqual(text, written)


class FindTests(CompanyFixture):
    def assert_items(self, items, tickers, stored, entries=CATALOG):
        self.assertIsInstance(items, list)
        self.assertEqual(len(items), len(tickers))
        by_ticker = {ticker: row for row in entries for ticker in row["tickers"]}
        for item, ticker in zip(items, tickers):
            with self.subTest(ticker=ticker):
                row = by_ticker[ticker]
                self.assertEqual(set(item), {"kind", "ticker", "name", "how", "sector", "sub_industry", "in_corpus"})
                self.assertEqual(item["kind"], "company")
                self.assertEqual(item["ticker"], ticker)
                for field in ("name", "sector", "sub_industry"):
                    self.assertEqual(item[field], row[field])
                self.assertIs(item["in_corpus"], ticker in stored)
                self.assertIsInstance(item["how"], str)
                self.assertTrue(item["how"])

    def test_lookup_first_by_name_and_ticker(self):
        # Both names are also valid sector phrases. Each exact match wins,
        # including the catalog-only one.
        aliases = {**ALIASES, "sectors": {**ALIASES["sectors"], "microsoft": ["Regional Banks"],
                                          "tesla": ["Regional Banks"]}}
        table = self.table(aliases=aliases)
        for text, ticker, how in [("Microsoft", "MSFT", "name"), ("Tesla", "TSLA", "name"),
                                  ("MSFT", "MSFT", "ticker"), ("GOOG", "GOOGL", "share class"),
                                  ("TSLA", "TSLA", "ticker"), ("Google", "GOOGL", "alias")]:
            with self.subTest(text=text):
                items = self.api.find(table=table, text=text)
                self.assert_items(items, [ticker], STORED)
                self.assertEqual(items[0]["how"], how)

    def test_sector_sub_industry_and_hand_phrase(self):
        stored = ("KEY", "JPM")
        # This close spelling must lose to the hand phrase.
        banksy = entry(1, "ART", "Banksy Inc.", ["banksy"], "Industrials", "Commercial Printing")
        table = self.table([banksy, *CATALOG], [*stored, "ART"])
        for text, tickers in [("Financials", ["JPM", "KEY", "BRK.B", "HBAN", "RF"]),
                              ("Regional Banks", ["KEY", "HBAN", "RF"]),
                              ("banks", ["JPM", "KEY", "HBAN", "RF"])]:
            with self.subTest(text=text):
                self.assert_items(self.api.find(table, text), tickers, stored)

    def test_nearest_fallback(self):
        rows = [entry(i, ticker, name.title(), [name], *BANK)
                for i, (ticker, name) in enumerate([("ZZZ", "alphabef"), ("MMM", "alphabe"),
                                                    ("AAA", "alphabed"), ("OUT", "alphabetx")], 1)]
        stored = ("AAA", "MMM", "ZZZ")
        table = self.table(rows, stored, {**ALIASES, "names": {}})
        self.assert_items(self.api.find(table, "alphabet"), ["MMM", "AAA", "ZZZ"], stored, rows)
        self.assert_items(self.api.find(table, "alphabet", limit=2), ["MMM", "AAA"], stored, rows)
        self.assertEqual(self.api.find(table, "qqqq"), [])

    def test_default_and_explicit_limit(self):
        tickers = [f"B{i:02d}" for i in range(10)]
        rows = [entry(i, ticker, f"Lender {i}", [f"lender {i}"], *BANK)
                for i, ticker in enumerate(reversed(tickers), 1)]
        stored = ("B09", "B07", "B05", "B03", "B01")
        ranked = ["B01", "B03", "B05", "B07", "B09", "B00", "B02", "B04", "B06", "B08"]
        table = self.table(rows, stored, {**ALIASES, "names": {}})
        self.assert_items(self.api.find(table, "banks"), ranked[:8], stored, rows)
        self.assert_items(self.api.find(table, "banks", limit=3), ranked[:3], stored, rows)
        self.assert_items(self.api.find(table, "banks", limit=9), ranked[:9], stored, rows)
