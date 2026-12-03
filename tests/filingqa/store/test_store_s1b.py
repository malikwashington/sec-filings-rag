"""ST16 to ST20 (design-v1-s1b.md, part C): a root given by the caller, selection by ticker,
compressed retention, the progress callback and the index for get_facts. Part F (the
designer's rulings) governs where it differs from part C; rulings 7 and 20 bear on this file."""
import builtins
import gzip
import hashlib
import inspect
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
import weakref
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
import page_truth as pt  # noqa: E402
from filingqa import facts, store  # noqa: E402
from tests.support.s1 import ACC1, ACC2, ISO4217, make_corpus, make_filing  # noqa: E402
from tests.support.s1b import checker_constants_restored  # noqa: E402

ACC3 = "0001045810-26-000030"
BRK = "0001067983-26-000007"
GOOGL_1 = "0001652044-25-000014"
GOOGL_2 = "0001652044-26-000018"
TSLA_UNFETCHED = "0001318605-26-000005"
TSLA_OTHER_FORM = "0001318605-26-000006"
NVDA_UNFETCHED = "0001045810-26-000099"
AAPL_UNPINNED = "0000320193-26-000013"
CONSTANTS = ("ROOT", "CATALOG", "AUDIT", "PINS", "PIN_LOG")
REPORT_KEYS = {"filings", "rows", "seconds", "bytes", "filings_without_figures", "units",
               "conflicts", "store_sha256"}
REPORT_TABLES = ("filing", "block", "row", "cell", "figure", "unit", "fact", "fact_figure",
                 "passage", "passage_fts", "meta")
EITHER_WAY = inspect.Parameter.POSITIONAL_OR_KEYWORD


def constants():
    return {name: getattr(ce, name) for name in CONSTANTS}


def rooted_corpus(folder, specs):
    """A corpus in the layout use_root points at: the catalog also at <root>/data/catalog.sqlite."""
    corpus = make_corpus(Path(folder), specs)
    (corpus.root / "data").mkdir()
    shutil.copyfile(corpus.catalog, corpus.root / "data" / "catalog.sqlite")
    shutil.copytree(corpus.audit, corpus.root / "data" / "check_extraction")     # where use_root reads the run log
    return corpus


def revenue_fact_id(accession, period_start="2025-01-27", period_end="2026-01-25"):
    """The fact id of section 3.3 for the fixture's us-gaap:Revenues figure in US dollars."""
    identity = [accession, "us-gaap:Revenues", [], [[[ISO4217, "USD"]], []], period_start, period_end]
    text = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "F-" + hashlib.sha256(text.encode()).hexdigest()[:16]


def split_first_prose_block(extraction):
    """Cut the first prose block in two at a space. The canonical form joins neighbouring prose
    blocks, so proof (a) still passes and only the ordered comparison of proof (b) can fail."""
    text = extraction["blocks"][0]["text"]
    cut = text.index(" ", 100)
    extraction["blocks"][0:1] = [
        {"kind": "prose", "text": text[:cut], "figures": []},
        {"kind": "prose", "text": text[cut + 1:], "figures": []},
    ]
    return extraction


class Stop(Exception):
    pass


class CountingFile:
    """Passes a file through and counts what it hands out, so that a second pass over the
    same handle (read, seek back, read again) shows as more than the file holds."""

    def __init__(self, handle, count):
        self._handle = handle
        self._count = count

    def __enter__(self):
        self._handle.__enter__()
        return self

    def __exit__(self, *exception):
        return self._handle.__exit__(*exception)

    def __getattr__(self, name):
        return getattr(self._handle, name)

    def __iter__(self):
        for line in self._handle:
            self._count(len(line))
            yield line

    def read(self, *args):
        data = self._handle.read(*args)
        self._count(len(data))
        return data

    def read1(self, *args):
        data = self._handle.read1(*args)
        self._count(len(data))
        return data

    def readall(self):
        data = self._handle.readall()
        self._count(len(data))
        return data

    def readline(self, *args):
        data = self._handle.readline(*args)
        self._count(len(data))
        return data

    def readlines(self, *args):
        lines = self._handle.readlines(*args)
        self._count(sum(len(line) for line in lines))
        return lines

    def readinto(self, buffer):
        size = self._handle.readinto(buffer)
        self._count(size or 0)
        return size


class UseRootTests(unittest.TestCase):
    """ST16."""

    def test_sets_exactly_the_five_constants_from_the_root(self):
        with tempfile.TemporaryDirectory() as folder, checker_constants_restored():
            root = Path(folder) / "repository"
            (root / "data").mkdir(parents=True)
            sqlite3.connect(root / "data" / "catalog.sqlite").close()
            self.assertIsNone(store.use_root(root))
            self.assertEqual(constants(), {
                "ROOT": root,
                "CATALOG": root / "data" / "catalog.sqlite",
                "AUDIT": root / "data" / "check_extraction",     # revised 2026-12-02: run logs left audit/
                "PINS": root / "audit" / "page_readings.jsonl",
                "PIN_LOG": root / "audit" / "pins.jsonl",
            })

    def test_root_is_one_parameter_given_by_position_or_by_keyword(self):
        parameters = inspect.signature(store.use_root).parameters
        self.assertEqual(list(parameters), ["root"])
        self.assertIs(parameters["root"].kind, EITHER_WAY)
        with tempfile.TemporaryDirectory() as folder, checker_constants_restored():
            root = Path(folder) / "repository"
            (root / "data").mkdir(parents=True)
            sqlite3.connect(root / "data" / "catalog.sqlite").close()
            self.assertIsNone(store.use_root(root=root))
            self.assertEqual(ce.ROOT, root)
            self.assertEqual(ce.CATALOG, root / "data" / "catalog.sqlite")

    def test_no_catalog_raises_value_error_naming_the_root_and_sets_nothing(self):
        with tempfile.TemporaryDirectory() as folder, checker_constants_restored():
            before = constants()
            missing_data = Path(folder) / "empty"
            missing_data.mkdir()
            catalog_is_a_folder = Path(folder) / "folder"
            (catalog_is_a_folder / "data" / "catalog.sqlite").mkdir(parents=True)
            absent = Path(folder) / "absent"
            for root in (missing_data, catalog_is_a_folder, absent):
                with self.subTest(root=root.name):
                    with self.assertRaises(ValueError) as caught:
                        store.use_root(root)
                    self.assertEqual(str(caught.exception), f"no catalog under {root}")
                    self.assertEqual(constants(), before)

    def test_a_failed_call_after_a_good_one_keeps_the_good_root(self):
        with tempfile.TemporaryDirectory() as folder, checker_constants_restored():
            good = Path(folder) / "good"
            (good / "data").mkdir(parents=True)
            sqlite3.connect(good / "data" / "catalog.sqlite").close()
            store.use_root(good)
            after_good = constants()
            with self.assertRaises(ValueError):
                store.use_root(Path(folder) / "bad")
            self.assertEqual(constants(), after_good)
            self.assertEqual(ce.ROOT, good)

    def test_load_reads_catalog_pins_run_log_and_pages_under_the_root(self):
        with tempfile.TemporaryDirectory() as folder, checker_constants_restored():
            spec = make_filing(ACC1)
            corpus = rooted_corpus(folder, [spec])
            out = Path(folder) / "store.sqlite"
            # No patching of the checker here: use_root alone points the loader at the corpus.
            store.use_root(corpus.root)
            report = store.load(corpus.extractions, out, [ACC1])
            self.assertEqual(report["filings"], 1)
            with sqlite3.connect(out) as db:
                self.assertEqual(db.execute("SELECT accession, ticker FROM filing").fetchall(),
                                 [(ACC1, "NVDA")])
                self.assertEqual(store.rebuild(db, ACC1), spec["extraction"])
            db.close()


class SelectAccessionsTests(unittest.TestCase):
    """ST17."""

    # The candidates: the keys of the second value of expected_accessions(), which today are
    # the 10-K and 10-Q filings whose main page was fetched (check_extraction.catalog_pages).
    CANDIDATES = [AAPL_UNPINNED, ACC1, BRK, GOOGL_1, GOOGL_2]

    def corpus(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        corpus = make_corpus(Path(folder.name), [
            make_filing(GOOGL_2, ticker="GOOGL,GOOG", registrant="Alphabet Inc."),
            make_filing(ACC1),
            make_filing(ACC2),
            make_filing(BRK, ticker="BRK.B", registrant="Berkshire Hathaway"),
            make_filing(GOOGL_1, ticker="GOOGL,GOOG", registrant="Alphabet Inc.", filed="2025-02-05"),
        ])
        # Changes made after the pin table and the run log were written, so that the catalog's
        # candidates and the pin table's accessions differ in both directions:
        # - ACC2 stays pinned, but its page is no longer a fetched one: pinned, not a candidate.
        # - AAPL_UNPINNED is a fetched 10-K the pin table never saw: a candidate, not pinned.
        # - TSLA_UNFETCHED and NVDA_UNFETCHED are rows of `filings` whose page was never
        #   fetched, and TSLA_OTHER_FORM is a fetched page of a form the checker does not
        #   visit. None of the three is a key of expected_accessions()[1], so none is a
        #   candidate. Tesla has no other filing.
        rows = (
            (TSLA_UNFETCHED, 1318605, "10-K", "missing"),
            (TSLA_OTHER_FORM, 1318605, "8-K", "fetched"),
            (NVDA_UNFETCHED, 1045810, "10-K", "missing"),
            (AAPL_UNPINNED, 320193, "10-K", "fetched"),
        )
        with sqlite3.connect(corpus.catalog) as db:
            db.execute("UPDATE documents SET status = 'missing' WHERE accession = ?", (ACC2,))
            db.execute("INSERT INTO companies VALUES (1318605, 'Tesla, Inc.', 'TSLA')")
            db.execute("INSERT INTO companies VALUES (320193, 'Apple Inc.', 'AAPL')")
            for accession, cik, form, status in rows:
                db.execute("INSERT INTO filings VALUES (?, ?, ?, 0, '2026-01-29', '2025-12-31', 'f.htm', ?)",
                           (accession, cik, form, "https://www.sec.gov/Archives/f.htm"))
                db.execute("INSERT INTO documents VALUES (?, ?, 1, ?, 'f.htm')",
                           (accession, f"pages/{accession}.htm.gz", status))
        db.close()
        patch = corpus.patched()
        patch.__enter__()
        self.addCleanup(patch.__exit__, None, None, None)
        return corpus

    def test_signature_defaults_to_none(self):
        parameters = inspect.signature(store.select_accessions).parameters
        self.assertEqual(list(parameters), ["tickers"])
        self.assertIsNone(parameters["tickers"].default)
        self.assertIs(parameters["tickers"].kind, EITHER_WAY)

    def test_none_returns_every_catalogued_accession_sorted(self):
        self.corpus()
        self.assertEqual(store.select_accessions(None), self.CANDIDATES)
        self.assertEqual(store.select_accessions(), self.CANDIDATES)
        self.assertEqual(store.select_accessions(tickers=None), self.CANDIDATES)
        self.assertEqual(sorted(ce.expected_accessions()[1]), self.CANDIDATES)

    def test_candidates_are_the_catalogs_and_not_the_pin_tables(self):
        self.corpus()
        pins, _ = ce.trusted_pins()
        visited, catalogued = ce.expected_accessions()
        # The fixture: ACC2 is pinned and visited by the checker but is not a key of the
        # second value; AAPL_UNPINNED is a key of the second value and is not pinned.
        self.assertIn(ACC2, pins)
        self.assertIn(ACC2, visited)
        self.assertNotIn(ACC2, catalogued)
        self.assertNotIn(AAPL_UNPINNED, pins)
        self.assertIn(AAPL_UNPINNED, catalogued)
        self.assertEqual(store.select_accessions(["AAPL"]), [AAPL_UNPINNED])
        self.assertEqual(store.select_accessions(["NVDA"]), [ACC1])
        everything = store.select_accessions(None)
        self.assertIn(AAPL_UNPINNED, everything)
        self.assertNotIn(ACC2, everything)

    def test_any_ticker_of_a_company_selects_all_its_accessions(self):
        self.corpus()
        self.assertEqual(store.select_accessions(["GOOG"]), [GOOGL_1, GOOGL_2])
        self.assertEqual(store.select_accessions(["GOOGL"]), [GOOGL_1, GOOGL_2])
        self.assertEqual(store.select_accessions(["GOOG", "GOOGL"]), [GOOGL_1, GOOGL_2])
        self.assertEqual(store.select_accessions(["BRK.B"]), [BRK])
        self.assertEqual(store.select_accessions(("NVDA",)), [ACC1])
        self.assertEqual(store.select_accessions(tickers=["NVDA"]), [ACC1])

    def test_result_is_sorted_by_accession_whatever_the_ticker_order(self):
        self.corpus()
        self.assertEqual(store.select_accessions(["GOOG", "NVDA"]), [ACC1, GOOGL_1, GOOGL_2])
        self.assertEqual(store.select_accessions(["BRK.B", "GOOGL", "NVDA", "NVDA"]),
                         [ACC1, BRK, GOOGL_1, GOOGL_2])
        self.assertIsInstance(store.select_accessions(["NVDA"]), list)

    def test_empty_list_raises_no_tickers(self):
        self.corpus()
        with self.assertRaises(ValueError) as caught:
            store.select_accessions([])
        self.assertEqual(str(caught.exception), "no tickers")

    def test_unknown_tickers_are_all_named_in_the_order_given(self):
        self.corpus()
        with self.assertRaises(ValueError) as caught:
            store.select_accessions(["ZZZ", "NVDA", "AAA"])
        self.assertEqual(str(caught.exception), "unknown ticker: ZZZ, AAA")
        with self.assertRaises(ValueError) as caught:
            store.select_accessions(["MSFT"])
        self.assertEqual(str(caught.exception), "unknown ticker: MSFT")

    def test_matching_is_exact_and_case_sensitive(self):
        self.corpus()
        for ticker in ("nvda", "Nvda", "GOO", "GOOGLE", "BRK", "BRK.", "GOOGL,GOOG", " NVDA"):
            with self.subTest(ticker=ticker):
                with self.assertRaises(ValueError) as caught:
                    store.select_accessions([ticker])
                self.assertEqual(str(caught.exception), f"unknown ticker: {ticker}")

    def test_a_ticker_whose_filings_are_not_candidates_selects_nothing(self):
        # Tesla is in the catalog's tables, with one filing whose page was never fetched and
        # one of another form. Neither is a key of expected_accessions()[1].
        self.corpus()
        self.assertEqual(sorted(ce.expected_accessions()[1]), self.CANDIDATES)
        with self.assertRaises(ValueError) as caught:
            store.select_accessions(["TSLA"])
        self.assertEqual(str(caught.exception), "unknown ticker: TSLA")
        self.assertNotIn(NVDA_UNFETCHED, store.select_accessions(["NVDA"]))
        everything = store.select_accessions(None)
        self.assertNotIn(TSLA_UNFETCHED, everything)
        self.assertNotIn(TSLA_OTHER_FORM, everything)

    def test_it_opens_no_extraction_file(self):
        corpus = self.corpus()
        # The files are there to be opened, in the fixture's folder and where a repository
        # keeps them, under the root the checker's constants name.
        elsewhere = corpus.root / "data" / "extractions" / "run3"
        shutil.copytree(corpus.extractions, elsewhere)
        folders = {corpus.extractions.resolve(), elsewhere.resolve()}
        self.assertEqual(len(list(corpus.extractions.glob("*.json"))), 5)
        opened = []
        real_open = io.open

        def watching_open(file, *args, **kwargs):
            if isinstance(file, (str, Path)):
                path = Path(file).resolve()
                if path.parent in folders or re.fullmatch(r"\d{10}-\d{2}-\d{6}\.json", path.name):
                    opened.append(str(path))
            return real_open(file, *args, **kwargs)

        with mock.patch.object(io, "open", watching_open), mock.patch.object(builtins, "open", watching_open):
            self.assertEqual(store.select_accessions(None), self.CANDIDATES)
            self.assertEqual(store.select_accessions(["GOOG"]), [GOOGL_1, GOOGL_2])
        self.assertEqual(opened, [])

        # And it answers the same when there is no extraction file at all.
        shutil.rmtree(corpus.extractions)
        shutil.rmtree(elsewhere)
        self.assertEqual(store.select_accessions(None), self.CANDIDATES)
        self.assertEqual(store.select_accessions(["GOOG"]), [GOOGL_1, GOOGL_2])


class LoadTestCase(unittest.TestCase):
    def corpus(self, specs):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        corpus = make_corpus(Path(folder.name) / "corpus", specs)
        patch = corpus.patched()
        patch.__enter__()
        self.addCleanup(patch.__exit__, None, None, None)
        out_folder = Path(folder.name) / "out"
        out_folder.mkdir()
        return corpus, out_folder / "store.sqlite"

    def three(self):
        return [
            make_filing(ACC2, values=("220",), filed="2026-02-25"),
            make_filing(ACC3, values=("330",), form="10-Q", filed="2026-05-20"),
            make_filing(ACC1, values=("120",), filed="2025-02-26", period_end="2025-01-26"),
        ]

    def assert_report_describes(self, report, out):
        """The report of section 3.3, checked against the store file it describes."""
        self.assertEqual(set(report), REPORT_KEYS)
        self.assertEqual(report["bytes"], out.stat().st_size)
        self.assertEqual(report["store_sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertIsInstance(report["seconds"], (int, float))
        self.assertNotIsInstance(report["seconds"], bool)
        self.assertGreaterEqual(report["seconds"], 0)
        self.assertEqual(set(report["rows"]), set(REPORT_TABLES))
        with sqlite3.connect(out) as db:
            for table in REPORT_TABLES:
                with self.subTest(table=table):
                    self.assertEqual(report["rows"][table],
                                     db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            self.assertEqual(report["filings"], db.execute("SELECT COUNT(*) FROM filing").fetchone()[0])
            self.assertEqual(report["conflicts"],
                             db.execute("SELECT COUNT(*) FROM fact WHERE conflict = 1").fetchone()[0])
            self.assertEqual(set(report["units"]),
                             {accession for (accession,) in db.execute("SELECT accession FROM filing")})
        db.close()


class CompressedRetentionTests(LoadTestCase):
    """ST18."""

    def test_scan_keeps_the_digest_and_the_compressed_bytes_of_each_allowlisted_file(self):
        corpus, _ = self.corpus(self.three())
        # Three values, with the retained mapping second, is the function's shape before ST18
        # (folder digest, retained, page paths). Part C changes only what the mapping holds.
        digest, retained, pages = store._scan_extractions(corpus.extractions, [ACC1, ACC3])
        self.assertEqual(digest, corpus.run["extractions_sha256"])
        self.assertEqual(set(pages), {ACC1, ACC2, ACC3})
        self.assertEqual(set(retained), {ACC1, ACC3})
        held = total = 0
        for accession in (ACC1, ACC3):
            with self.subTest(accession=accession):
                raw = (corpus.extractions / f"{accession}.json").read_bytes()
                kept_digest, kept_bytes = retained[accession]
                self.assertEqual(kept_digest, hashlib.sha256(raw).hexdigest())
                self.assertEqual(kept_bytes, zlib.compress(raw, 1))
                self.assertEqual(zlib.decompress(kept_bytes), raw)
                held += len(kept_bytes)
                total += len(raw)
        # The stated property: for compressible files, less than half the files' size is held.
        self.assertLess(held, total / 2)

    def test_files_are_compressed_and_expanded_through_the_zlib_module(self):
        # Ruling 20: zlib.compress(raw, 1) and zlib.decompress(...), both looked up on the
        # zlib module when they are called, so that a test (the next one) can watch them.
        corpus, out = self.corpus(self.three())
        raws = {accession: (corpus.extractions / f"{accession}.json").read_bytes()
                for accession in (ACC1, ACC2, ACC3)}
        packed = {accession: zlib.compress(raw, 1) for accession, raw in raws.items()}
        with mock.patch.object(zlib, "compress", wraps=zlib.compress) as compress, \
                mock.patch.object(zlib, "decompress", wraps=zlib.decompress) as decompress:
            report = store.load(corpus.extractions, out, [ACC1, ACC3])
        self.assertEqual(report["filings"], 2)

        def first_argument(call):
            return call.args[0] if call.args else next(iter(call.kwargs.values()))

        def level(call):
            return call.args[1] if len(call.args) > 1 else call.kwargs.get("level")

        # Each allowlisted file's bytes are compressed, at level 1. (Whether a file that is
        # only scanned, ACC2 here, is compressed and thrown away is not stated.)
        for accession in (ACC1, ACC3):
            with self.subTest(compressed=accession):
                levels = [level(call) for call in compress.call_args_list
                          if first_argument(call) == raws[accession]]
                self.assertTrue(levels, "zlib.compress was not called with this file's bytes")
                self.assertEqual(set(levels), {1})
        # Each is expanded, in accession order, from the bytes the scan kept.
        expanded = [first_argument(call) for call in decompress.call_args_list
                    if first_argument(call) in packed.values()]
        self.assertEqual(list(dict.fromkeys(expanded)), [packed[ACC1], packed[ACC3]])

    def test_load_holds_one_filing_at_a_time_and_drops_each_before_its_progress_call(self):
        # What the loader holds is watched through the objects themselves, not through the
        # container: the compressed bytes the scan hands over, and the bytes zlib.decompress
        # gives back, are replaced by equal bytes that record when they are freed. So a copy
        # of the scan's mapping, or a queue built from it, is judged like the mapping itself.
        #
        # The decompression is watched at zlib.decompress, looked up on the zlib module when
        # it is called, and the proofs at store.rebuild, as the S1 tests do.
        corpus, out = self.corpus(self.three())
        order = (ACC1, ACC2, ACC3)
        accession_of = {(corpus.extractions / f"{accession}.json").read_bytes(): accession
                        for accession in order}
        scan, inflate, read_back = store._scan_extractions, zlib.decompress, store.rebuild
        freed = []

        class Watched(bytes):
            def __del__(self):
                freed.append(getattr(self, "label", None))

        class Mapping(dict):
            pass

        mapping = []
        inflated = {}
        events = []
        during_proofs = {}
        at_progress = []

        def packed_held():
            return {accession for accession in order if ("packed", accession) not in freed}

        def raw_held():
            return {accession for accession, labels in inflated.items()
                    if any(label not in freed for label in labels)}

        def keys():
            """The keys left in the mapping the scan returned, or None once nothing holds it."""
            returned = mapping[0]()
            return None if returned is None else set(returned)

        def watching_scan(extractions, allow):
            digest, retained, pages = scan(extractions, allow)
            watched = Mapping()
            for accession, (kept_digest, kept_bytes) in retained.items():
                blob = Watched(kept_bytes)
                blob.label = ("packed", accession)
                watched[accession] = (kept_digest, blob)
            mapping.append(weakref.ref(watched))
            return digest, watched, pages

        def watching_inflate(data, *args, **kwargs):
            raw = inflate(data, *args, **kwargs)
            accession = accession_of.get(raw)
            if accession is None:
                return raw
            raw = Watched(raw)
            raw.label = ("raw", accession, len(events))
            inflated.setdefault(accession, []).append(raw.label)
            events.append(("decompress", accession))
            return raw

        def watching_rebuild(db, accession):
            during_proofs[accession] = (packed_held(), keys())
            return read_back(db, accession)

        def progress(done, total, accession):
            events.append(("progress", accession))
            at_progress.append((packed_held(), keys(), raw_held()))

        with mock.patch.object(store, "_scan_extractions", watching_scan), \
                mock.patch.object(zlib, "decompress", watching_inflate), \
                mock.patch.object(store, "rebuild", watching_rebuild):
            report = store.load(corpus.extractions, out, list(order), progress=progress)
        self.assertEqual(report["filings"], 3)

        # One filing at a time: a filing is decompressed only after the one before it has
        # passed and been reported. (Immediate repeats of an event count as one.)
        in_turn = [event for index, event in enumerate(events) if index == 0 or event != events[index - 1]]
        self.assertEqual(in_turn, [
            ("decompress", ACC1), ("progress", ACC1),
            ("decompress", ACC2), ("progress", ACC2),
            ("decompress", ACC3), ("progress", ACC3),
        ])
        self.assertEqual(len(at_progress), 3)
        for position, accession in enumerate(order):
            earlier, later = set(order[:position]), set(order[position + 1:])
            with self.subTest(accession=accession, when="while its proofs run"):
                # Not dropped early: the entry is deleted once the proofs pass, not before.
                self.assertIn(accession, during_proofs)
                held, left = during_proofs[accession]
                self.assertIn(accession, held)
                if left is not None:
                    self.assertIn(accession, left)
            with self.subTest(accession=accession, when="at its progress call"):
                held, left, raw = at_progress[position]
                # The filings before it are gone, compressed and decompressed alike.
                self.assertEqual(held & earlier, set())
                self.assertEqual(raw & earlier, set())
                # The filings after it still wait, compressed.
                self.assertEqual(held & later, later)
                self.assertEqual(raw & later, set())
                # Rulings 7 and 20: its own entry is dropped first and progress is called
                # after. Dropped means no reference to its compressed or expanded bytes is
                # kept anywhere, a local variable included: both objects have been freed.
                self.assertNotIn(accession, held, f"{accession}'s compressed bytes are still referenced "
                                                  "when progress is called for it")
                self.assertNotIn(accession, raw, f"{accession}'s expanded bytes are still referenced "
                                                 "when progress is called for it")
                if left is not None:
                    self.assertNotIn(accession, left)
        self.assertEqual(packed_held(), set())
        self.assertEqual(raw_held(), set())

    def test_each_extraction_file_is_still_opened_exactly_once_and_rows_are_the_same(self):
        # A deliberate pin of behaviour that ST18 must not change: it passes before ST18.
        specs = self.three()
        corpus, out = self.corpus(specs)
        names = [f"{ACC1}.json", f"{ACC2}.json", f"{ACC3}.json"]
        opened = []
        handed_out = dict.fromkeys(names, 0)
        real_open = io.open

        def counting_open(file, *args, **kwargs):
            handle = real_open(file, *args, **kwargs)
            if isinstance(file, (str, Path)) and Path(file).parent == corpus.extractions:
                name = Path(file).name
                opened.append(name)

                def count(amount, name=name):
                    handed_out[name] = handed_out.get(name, 0) + amount

                return CountingFile(handle, count)
            return handle

        with mock.patch.object(io, "open", counting_open), mock.patch.object(builtins, "open", counting_open):
            report = store.load(corpus.extractions, out, [ACC1, ACC3])
        self.assertEqual(sorted(opened), names)
        # One pass over each handle: no more is handed out than the file holds.
        for name in names:
            with self.subTest(name=name):
                self.assertLessEqual(handed_out[name], (corpus.extractions / name).stat().st_size)
        self.assertEqual(report["filings"], 2)
        self.assert_report_describes(report, out)
        with sqlite3.connect(out) as db:
            self.assertEqual(db.execute("SELECT accession, extraction_sha256 FROM filing ORDER BY accession").fetchall(), [
                (accession, hashlib.sha256((corpus.extractions / f"{accession}.json").read_bytes()).hexdigest())
                for accession in (ACC1, ACC3)
            ])
            by_accession = {spec["accession"]: spec for spec in specs}
            for accession in (ACC1, ACC3):
                self.assertEqual(store.rebuild(db, accession), by_accession[accession]["extraction"])
                self.assertEqual(store.rebuild(db, accession),
                                 json.loads((corpus.extractions / f"{accession}.json").read_bytes()))
            # The fact ids are the ones section 3.3 defines, so the evidence handles callers
            # were given stay the same.
            self.assertEqual(
                db.execute("""SELECT accession, fact_id, value FROM fact
                              WHERE name = 'us-gaap:Revenues' AND period_end = '2026-01-25'
                              ORDER BY accession""").fetchall(),
                [(ACC1, revenue_fact_id(ACC1), "120"), (ACC3, revenue_fact_id(ACC3), "330")],
            )
            self.assertEqual(
                db.execute("""SELECT fact.accession, fact_figure.ordinal FROM fact_figure
                              JOIN fact USING (fact_id)
                              WHERE fact.name = 'us-gaap:Revenues' AND fact.period_end = '2026-01-25'
                              ORDER BY fact.accession""").fetchall(),
                [(ACC1, 0), (ACC3, 0)],
            )
        db.close()


class ProgressTests(LoadTestCase):
    """ST19."""

    def test_signature_is_extractions_out_allow_progress_none(self):
        parameters = inspect.signature(store.load).parameters
        self.assertEqual(list(parameters), ["extractions", "out", "allow", "progress"])
        self.assertIsNone(parameters["progress"].default)
        for name in ("extractions", "out", "allow", "progress"):
            with self.subTest(name=name):
                self.assertIs(parameters[name].kind, EITHER_WAY)

    def test_called_once_per_allowlisted_filing_in_accession_order_before_the_store_exists(self):
        corpus, out = self.corpus(self.three())
        calls = []

        def progress(done, total, accession):
            calls.append((done, total, accession, out.exists()))

        report = store.load(corpus.extractions, out, [ACC3, ACC1, ACC2], progress)
        self.assertEqual(calls, [(1, 3, ACC1, False), (2, 3, ACC2, False), (3, 3, ACC3, False)])
        self.assertEqual(report["filings"], 3)
        self.assertTrue(out.is_file())

    def test_total_counts_distinct_allowlisted_accessions_only(self):
        corpus, out = self.corpus(self.three())
        calls = []
        # Every argument by keyword: the names of part C are part of the interface.
        report = store.load(extractions=corpus.extractions, out=out, allow=[ACC3, ACC1, ACC3, ACC1],
                            progress=lambda done, total, accession: calls.append((done, total, accession)))
        # ACC2 is in the folder and is scanned, but it is not allowlisted.
        self.assertEqual(calls, [(1, 2, ACC1), (2, 2, ACC3)])
        self.assertEqual(report["filings"], 2)

    def test_a_filing_is_reported_only_after_its_proofs_pass(self):
        corpus, out = self.corpus(self.three())
        read_back = store.rebuild
        calls = []

        def tamper_second(db, accession):
            extraction = read_back(db, accession)
            if accession == ACC2:
                extraction["figures"][0]["value"] = "999"
            return extraction

        with mock.patch.object(store, "rebuild", side_effect=tamper_second):
            with self.assertRaises(store.LoadRefused) as caught:
                store.load(corpus.extractions, out, [ACC1, ACC2, ACC3],
                           progress=lambda done, total, accession: calls.append((done, total, accession)))
        self.assertEqual(caught.exception.reason, "digest_mismatch")
        self.assertEqual(calls, [(1, 3, ACC1)])
        self.assertFalse(out.exists())

    def test_a_filing_that_passes_the_first_proof_only_is_not_reported(self):
        # "After its proofs pass" means both. The second filing's rows read back with one
        # prose block cut in two: the canonical form of proof (a) is the same, the ordered
        # comparison of proof (b) is not. A callback placed between the two would report it.
        corpus, out = self.corpus(self.three())
        read_back = store.rebuild
        pin = ce.parse_pins(corpus.pins.read_text())[ACC2]
        calls = []

        def reorder_second(db, accession):
            extraction = read_back(db, accession)
            if accession == ACC2:
                split_first_prose_block(extraction)
                if pt.digest(ce.canonical_extraction(extraction)) != pin["reading_sha256"]:
                    raise AssertionError("the injected change must be invisible to proof (a)")
            return extraction

        with mock.patch.object(store, "rebuild", side_effect=reorder_second):
            with self.assertRaises(store.LoadRefused) as caught:
                store.load(corpus.extractions, out, [ACC1, ACC2, ACC3],
                           progress=lambda done, total, accession: calls.append((done, total, accession)))
        self.assertEqual(caught.exception.reason, "order_mismatch")
        self.assertEqual(calls, [(1, 3, ACC1)])
        self.assertFalse(out.exists())

    def test_no_call_when_the_load_is_refused_before_any_filing(self):
        corpus, out = self.corpus(self.three())
        (corpus.audit / "runs.jsonl").write_text("", encoding="utf-8")
        calls = []
        with self.assertRaises(store.LoadRefused) as caught:
            store.load(corpus.extractions, out, [ACC1], progress=lambda *args: calls.append(args))
        self.assertEqual(caught.exception.reason, "no_passing_run")
        self.assertEqual(calls, [])

    def test_an_exception_from_progress_propagates_and_leaves_out_untouched(self):
        class Stop(Exception):
            pass

        def stop_at_second(done, total, accession):
            if done == 2:
                raise Stop("stopped by the caller")

        corpus, out = self.corpus(self.three())
        with self.assertRaises(Stop) as caught:
            store.load(corpus.extractions, out, [ACC1, ACC2, ACC3], progress=stop_at_second)
        self.assertEqual(str(caught.exception), "stopped by the caller")
        self.assertFalse(out.exists())
        # Ruling 20: the temporary file beside out is removed. out has a folder to itself.
        self.assertEqual(list(out.parent.iterdir()), [])

        out.write_bytes(b"previous store bytes")
        with self.assertRaises(Stop):
            store.load(corpus.extractions, out, [ACC1, ACC2, ACC3], progress=stop_at_second)
        self.assertEqual(out.read_bytes(), b"previous store bytes")
        self.assertEqual(list(out.parent.iterdir()), [out])

    def test_an_exception_from_the_last_progress_call_also_leaves_out_untouched(self):
        # The last call is the one a loader could make after the store is already in place.
        calls = []

        def stop_at_last(done, total, accession):
            calls.append((done, total, accession))
            if done == total:
                raise Stop("stopped at the last filing")

        corpus, out = self.corpus(self.three())
        with self.assertRaises(Stop) as caught:
            store.load(corpus.extractions, out, [ACC1, ACC2, ACC3], progress=stop_at_last)
        self.assertEqual(str(caught.exception), "stopped at the last filing")
        self.assertEqual(calls, [(1, 3, ACC1), (2, 3, ACC2), (3, 3, ACC3)])
        self.assertFalse(out.exists())
        self.assertEqual(list(out.parent.iterdir()), [])     # ruling 20: no temporary file is left

        out.write_bytes(b"previous store bytes")
        with self.assertRaises(Stop):
            store.load(corpus.extractions, out, [ACC1, ACC2, ACC3], progress=stop_at_last)
        self.assertEqual(out.read_bytes(), b"previous store bytes")

        # One allowlisted filing: its only call is also the last.
        del calls[:]
        with self.assertRaises(Stop):
            store.load(corpus.extractions, out, [ACC2], progress=stop_at_last)
        self.assertEqual(calls, [(1, 1, ACC2)])
        self.assertEqual(out.read_bytes(), b"previous store bytes")
        self.assertEqual(list(out.parent.iterdir()), [out])

    def test_progress_none_gives_the_same_store_rows_as_a_callback(self):
        corpus, out = self.corpus(self.three())
        other = out.with_name("other.sqlite")
        plain = store.load(corpus.extractions, out, [ACC1, ACC2], progress=None)
        watched = store.load(corpus.extractions, other, [ACC1, ACC2], progress=lambda *args: None)
        for key in ("filings", "rows", "filings_without_figures", "units", "conflicts"):
            with self.subTest(key=key):
                self.assertEqual(plain[key], watched[key])
        self.assertEqual(plain["filings"], 2)
        # Each report is complete and describes its own store file.
        self.assert_report_describes(plain, out)
        self.assert_report_describes(watched, other)
        self.assertEqual(plain["bytes"], watched["bytes"])
        self.assertEqual(plain["filings_without_figures"], [])
        with sqlite3.connect(out) as first, sqlite3.connect(other) as second:
            for table in ("filing", "block", "cell", "figure", "unit", "fact", "fact_figure", "passage"):
                with self.subTest(table=table):
                    self.assertEqual(first.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall(),
                                     second.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall())
        first.close()
        second.close()

    def test_progress_none_writes_nothing_to_stdout_or_stderr(self):
        # "With progress=None the behaviour is today's", and today's load prints nothing.
        corpus, out = self.corpus(self.three())
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            given = store.load(corpus.extractions, out, [ACC1, ACC2, ACC3], progress=None)
            defaulted = store.load(corpus.extractions, out.with_name("other.sqlite"), [ACC1, ACC2, ACC3])
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(given["filings"], 3)
        self.assertEqual(defaulted["filings"], 3)


class RefusalsWithProgressTests(LoadTestCase):
    """ST18 and ST19: every refusal code arises in the same cases as before, now that the
    scan keeps pairs and the load takes a callback. The S1 tests state the cases with three
    arguments; these give a callback as well, and check that a refusal which comes before
    any filing is proved reports none. `digest_mismatch`, `order_mismatch` and
    `no_passing_run` are in ProgressTests. In every case here no call is made (for
    `page_changed` by ruling 20)."""

    def refused(self, corpus, out, allow, reason, calls=()):
        made = []
        out.write_bytes(b"previous store bytes")
        with self.assertRaises(store.LoadRefused) as caught:
            store.load(corpus.extractions, out, allow, progress=lambda *args: made.append(args))
        self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(out.read_bytes(), b"previous store bytes")
        self.assertEqual(made, list(calls))

    def test_empty_allowlist(self):
        corpus, out = self.corpus(self.three())
        self.refused(corpus, out, [], "empty_allowlist")

    def test_not_in_listing_for_an_accession_the_catalog_does_not_have(self):
        corpus, out = self.corpus(self.three())
        self.refused(corpus, out, [ACC1, "0001045810-26-000777"], "not_in_listing")

    def test_not_in_listing_for_a_catalogued_accession_whose_file_is_absent(self):
        # Nothing is retained for ACC3, so a loader that looks its entry up must still refuse
        # with the code and not with a KeyError.
        corpus, out = self.corpus(self.three())
        (corpus.extractions / f"{ACC3}.json").unlink()
        self.refused(corpus, out, [ACC1, ACC3], "not_in_listing")

    def test_pins_changed(self):
        corpus, out = self.corpus(self.three())
        corpus.pins.write_bytes(corpus.pins.read_bytes() + b"\n")
        entries = [json.loads(line) for line in corpus.pin_log.read_text().splitlines()]
        entries[-1]["table_sha256"] = hashlib.sha256(corpus.pins.read_bytes()).hexdigest()
        corpus.pin_log.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        self.refused(corpus, out, [ACC1, ACC2, ACC3], "pins_changed")

    def test_page_changed(self):
        specs = self.three()
        corpus, out = self.corpus(specs)
        page = next(spec["page"] for spec in specs if spec["accession"] == ACC2)
        (corpus.pages / f"{ACC2}.htm.gz").write_bytes(gzip.compress(page + b" ", mtime=0))
        # Ruling 20: every allowlisted page is checked against its pin before any filing is
        # proved, so the first filing is not reported although its own page is unchanged.
        self.refused(corpus, out, [ACC1, ACC2, ACC3], "page_changed")

    def test_page_changed_for_the_last_filing_is_refused_before_any_proof_is_run(self):
        # Ruling 20, seen from the proofs: the page of the last filing in accession order has
        # changed, and no filing's rows are read back (store.rebuild is what both proofs
        # start from) before the refusal.
        specs = self.three()
        corpus, out = self.corpus(specs)
        page = next(spec["page"] for spec in specs if spec["accession"] == ACC3)
        (corpus.pages / f"{ACC3}.htm.gz").write_bytes(gzip.compress(page + b" ", mtime=0))
        with mock.patch.object(store, "rebuild", wraps=store.rebuild) as read_back:
            self.refused(corpus, out, [ACC1, ACC2, ACC3], "page_changed")
        read_back.assert_not_called()
        self.assertEqual(sorted(path.name for path in out.parent.iterdir()), [out.name])


class FactIndexTests(LoadTestCase):
    """ST20."""

    def assert_plain_index(self, db):
        """`CREATE INDEX fact_by_name ON fact (name, span, period_end)`: not unique, not
        partial, the three columns ascending in the default collation, and nothing else."""
        self.assertEqual(
            db.execute("SELECT type, tbl_name FROM sqlite_master WHERE name = 'fact_by_name'").fetchall(),
            [("index", "fact")],
        )
        self.assertEqual([row[2] for row in db.execute("PRAGMA index_info(fact_by_name)")],
                         ["name", "span", "period_end"])
        listed = {name: (unique, origin, partial)
                  for _, name, unique, origin, partial in db.execute("PRAGMA index_list(fact)")}
        self.assertIn("fact_by_name", listed)
        self.assertEqual(listed["fact_by_name"], (0, "c", 0))
        key_columns = [(name, descending, collation)
                       for _, _, name, descending, collation, key in db.execute("PRAGMA index_xinfo(fact_by_name)")
                       if key]
        self.assertEqual(key_columns, [("name", 0, "BINARY"), ("span", 0, "BINARY"), ("period_end", 0, "BINARY")])

    def test_create_schema_makes_the_index_on_name_span_period_end(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store.create_schema(db)
        self.assertEqual(
            db.execute("SELECT type, tbl_name FROM sqlite_master WHERE name = 'fact_by_name'").fetchall(),
            [("index", "fact")],
        )
        self.assertEqual([row[2] for row in db.execute("PRAGMA index_info(fact_by_name)")],
                         ["name", "span", "period_end"])
        self.assert_plain_index(db)

    def test_a_loaded_store_lists_the_index(self):
        corpus, out = self.corpus(self.three())
        store.load(corpus.extractions, out, [ACC1, ACC2, ACC3])
        db = store.open_store(out)
        self.addCleanup(db.close)
        self.assertEqual(
            db.execute("SELECT type, tbl_name FROM sqlite_master WHERE name = 'fact_by_name'").fetchall(),
            [("index", "fact")],
        )
        self.assertEqual([row[2] for row in db.execute("PRAGMA index_info(fact_by_name)")],
                         ["name", "span", "period_end"])
        self.assert_plain_index(db)

    def test_the_get_facts_query_uses_the_index_and_no_longer_scans_fact(self):
        corpus, out = self.corpus(self.three())
        store.load(corpus.extractions, out, [ACC1, ACC2, ACC3])
        db = store.open_store(out)
        self.addCleanup(db.close)
        for period_end in (None, "2026-01-25"):
            with self.subTest(period_end=period_end):
                statements = []
                db.set_trace_callback(statements.append)
                items = facts.get_facts(db, ["NVDA"], "revenue", "year", period_end, ["10-K"])
                db.set_trace_callback(None)
                self.assertTrue(items)
                # Whatever get_facts runs against the fact table, however it is spelled and
                # in however many statements: the plans name the index and none scans fact.
                queries = [statement for statement in statements
                           if re.match(r"\s*(SELECT|WITH)\b", statement, re.IGNORECASE)
                           and re.search(r"\bfact\b", statement, re.IGNORECASE)]
                self.assertTrue(queries, statements)
                plan = [row[3] for query in queries for row in db.execute("EXPLAIN QUERY PLAN " + query)]
                self.assertTrue(any("fact_by_name" in step for step in plan), plan)
                self.assertFalse(any(step.startswith("SCAN fact") for step in plan), plan)
                # Ruling 20: get_facts queries the table under its own name, without an
                # alias, so the plan's step names it "fact" (an alias would stand there
                # in its place, and "SCAN fact" above could then never be seen).
                self.assertTrue(any(re.match(r"SEARCH fact USING (COVERING )?INDEX fact_by_name\b", step)
                                    for step in plan), plan)

    def test_get_facts_and_rebuild_results_are_what_they_were(self):
        # A deliberate pin of behaviour that ST20 must not change: it passes before ST20.
        specs = self.three()
        corpus, out = self.corpus(specs)
        store.load(corpus.extractions, out, [ACC1, ACC2, ACC3])
        db = store.open_store(out)
        self.addCleanup(db.close)
        items = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])
        # The earliest filing by (filed, accession) is ACC1, value 120; ACC2 restates it as 220.
        self.assertEqual([(item["accession"], item["value"], item["restated_in"]) for item in items], [
            (ACC1, "120", [{"accession": ACC2, "filed": "2026-02-25", "value": "220"}]),
        ])
        # The whole item, with the handle section 3.3 defines: an index changes no result.
        self.assertEqual(items, [{
            "kind": "evidence", "handle": revenue_fact_id(ACC1), "ticker": "NVDA", "metric": "revenue",
            "span": "year", "period_start": "2025-01-27", "period_end": "2026-01-25", "unit": "USD",
            "value": "120", "tag": "us-gaap:Revenues", "rule": "first", "accession": ACC1,
            "filed": "2025-02-26",
            "restated_in": [{"accession": ACC2, "filed": "2026-02-25", "value": "220"}],
        }])
        self.assertEqual(
            db.execute("""SELECT accession, fact_id FROM fact
                          WHERE name = 'us-gaap:Revenues' AND period_end = '2026-01-25'
                          ORDER BY accession""").fetchall(),
            [(accession, revenue_fact_id(accession)) for accession in (ACC1, ACC2, ACC3)],
        )
        every_period = facts.get_facts(db, ["NVDA"], "revenue", "year", None, ["10-K"])
        self.assertEqual([(item["period_end"], item["handle"], item["value"], item["restated_in"])
                          for item in every_period], [
            ("2025-01-26", revenue_fact_id(ACC1, "2024-01-29", "2025-01-26"), "100", []),
            ("2026-01-25", revenue_fact_id(ACC1), "120",
             [{"accession": ACC2, "filed": "2026-02-25", "value": "220"}]),
        ])
        for spec in specs:
            self.assertEqual(store.rebuild(db, spec["accession"]), spec["extraction"])


if __name__ == "__main__":
    unittest.main()
