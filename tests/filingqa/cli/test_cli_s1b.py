"""MN1 and CL5 to CL11 (design-v1-s1b.md, part C): python -m filingqa, the new load options,
the search command and the score command. Part F (the designer's rulings) governs where it
differs from part C; rulings 9, 10, 18 and 19 bear on this file."""
import gc
import importlib
import io
import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import cli, store  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_filing  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_Q0, assert_matches, build_store, canonical_text, checker_constants_restored, filing,
    passage_id, scorer_store, sha256_file,
)

try:
    from filingqa import scorer
except ImportError:      # the module does not exist before SC1
    scorer = None

GOOGL_1 = "0001652044-26-000018"


def invoke(argv):
    # make_corpus leaves its catalog connection for the collector, which reports it on
    # sys.stderr whenever it runs. Collect now, so that the report cannot land in the
    # captured stderr that the tests compare exactly.
    gc.collect()
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = cli.main(argv)
    return result, stdout.getvalue(), stderr.getvalue()


def load_argument(load_call, index, name, default=None):
    """An argument of a store.load call, whether it was passed by position or by name."""
    if len(load_call.args) > index:
        return load_call.args[index]
    return load_call.kwargs.get(name, default)


def allow_of(load_call):
    return list(load_argument(load_call, 2, "allow"))


def progress_of(load_call):
    return load_argument(load_call, 3, "progress")


class MainModuleTests(unittest.TestCase):
    """MN1."""

    def run_module(self, *arguments):
        return subprocess.run([sys.executable, "-m", "filingqa", *arguments], cwd=ROOT,
                              capture_output=True, text=True, timeout=120)

    def test_python_m_filingqa_runs_the_command_line(self):
        done = self.run_module("load", "--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--extractions", done.stdout)
        self.assertIn("--out", done.stdout)

    def test_the_process_exits_with_mains_return_value_and_passes_the_arguments(self):
        done = self.run_module("not-a-command")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertIn("not-a-command", done.stderr)

    def test_running_the_module_calls_main_once_and_exits_with_what_it_returns(self):
        with mock.patch.object(cli, "main", return_value=7) as main, \
                mock.patch.object(sys, "argv", ["filingqa", "load", "--help"]):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module("filingqa", run_name="__main__")
        self.assertEqual(caught.exception.code, 7)
        self.assertEqual(main.call_count, 1)
        # MN1 names the call: cli.main(), with no argument (main reads sys.argv itself).
        main.assert_called_once_with()

    def test_importing_the_module_without_running_it_calls_nothing(self):
        sys.modules.pop("filingqa.__main__", None)
        self.addCleanup(sys.modules.pop, "filingqa.__main__", None)
        with mock.patch.object(cli, "main") as main:
            importlib.import_module("filingqa.__main__")
        main.assert_not_called()


class LoadCommandTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.out = self.folder / "store.sqlite"

    def corpus(self, specs=None, patched=True):
        specs = specs if specs is not None else [
            make_filing(ACC1, filed="2025-02-26", period_end="2025-01-26"),
            make_filing(ACC2),
            make_filing(GOOGL_1, ticker="GOOGL,GOOG", registrant="Alphabet Inc."),
        ]
        corpus = make_corpus(self.folder / "corpus", specs)
        if patched:
            patch = corpus.patched()
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        return corpus

    def base(self, corpus=None):
        extractions = corpus.extractions if corpus is not None else self.folder / "extractions"
        return ["load", "--extractions", str(extractions), "--out", str(self.out)]

    def mocked_load(self):
        patch = mock.patch.object(store, "load", return_value={"filings": 0})
        load = patch.start()
        self.addCleanup(patch.stop)
        return load


class LoadRootTests(LoadCommandTestCase):
    """CL5."""

    def rooted(self):
        corpus = self.corpus(patched=False)
        (corpus.root / "data").mkdir()
        shutil.copyfile(corpus.catalog, corpus.root / "data" / "catalog.sqlite")
        shutil.copytree(corpus.audit, corpus.root / "data" / "check_extraction")     # where use_root reads the run log
        return corpus

    def test_root_points_the_loader_at_another_repository(self):
        with checker_constants_restored():
            corpus = self.rooted()
            code, stdout, stderr = invoke([*self.base(corpus), "--root", str(corpus.root), "--allow", ACC1])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(stdout.count("\n"), 1)
            report = json.loads(stdout)
            self.assertEqual(report["filings"], 1)
            self.assertEqual(report["store_sha256"], sha256_file(self.out))

    def test_use_root_is_called_with_the_folder_before_anything_else(self):
        order = mock.Mock()
        order.select_accessions.return_value = ["0000000000-00-000001"]
        order.load.return_value = {"filings": 0}
        root = self.folder / "elsewhere"
        with mock.patch.object(store, "use_root", order.use_root), \
                mock.patch.object(store, "select_accessions", order.select_accessions), \
                mock.patch.object(store, "load", order.load):
            code, stdout, stderr = invoke([*self.base(), "--tickers", "NVDA", "--root", str(root)])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual([call[0] for call in order.mock_calls], ["use_root", "select_accessions", "load"])
        given = order.use_root.call_args
        self.assertEqual(Path(given.args[0] if given.args else given.kwargs["root"]), root)
        self.assertEqual(len(given.args) + len(given.kwargs), 1)

    def test_a_root_without_a_catalog_prints_the_message_and_loads_nothing(self):
        load = self.mocked_load()
        root = self.folder / "no-catalog-here"
        root.mkdir()
        with checker_constants_restored():
            code, stdout, stderr = invoke([*self.base(), "--root", str(root), "--allow", ACC1])
        self.assertEqual((code, stdout, stderr), (1, "", f"no catalog under {root}\n"))
        load.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_root_is_checked_before_the_allow_file_is_read(self):
        # "Before anything else": with both paths bad, the root's message is the one printed.
        load = self.mocked_load()
        root = self.folder / "no-catalog-here"
        root.mkdir()
        missing = self.folder / "nowhere" / "allow.txt"
        with checker_constants_restored():
            for argv in ([*self.base(), "--root", str(root), "--allow-file", str(missing)],
                         [*self.base(), "--allow-file", str(missing), "--root", str(root)]):
                with self.subTest(first=argv[5]):
                    code, stdout, stderr = invoke(argv)
                    self.assertEqual((code, stdout, stderr), (1, "", f"no catalog under {root}\n"))
        load.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_without_root_use_root_is_not_called(self):
        # DELIBERATE PIN of "without --root nothing changes". It fails today only because
        # store.use_root (ST16) does not exist; once ST16 is built it passes whether or not
        # CL5 is, and it must keep passing.
        corpus = self.corpus()
        with mock.patch.object(store, "use_root") as use_root:
            code, stdout, stderr = invoke([*self.base(corpus), "--allow", ACC1])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["filings"], 1)
        use_root.assert_not_called()


class AllowFileTests(LoadCommandTestCase):
    """CL6."""

    def test_the_file_is_read_one_accession_per_line(self):
        load = self.mocked_load()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(
            f"# the two annual reports\n  {ACC2}  \n\n{ACC1}\r\n\t\n#{GOOGL_1}\n{ACC2}\n{ACC1}\t\n{GOOGL_1}",
            encoding="utf-8",
        )
        code, stdout, stderr = invoke([*self.base(), "--allow-file", str(allow_file)])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertEqual(load.call_count, 1)
        # Whitespace stripped, blank and comment lines skipped, repeats dropped, first kept.
        self.assertEqual(allow_of(load.call_args), [ACC2, ACC1, GOOGL_1])
        self.assertEqual(Path(load_argument(load.call_args, 0, "extractions")), self.folder / "extractions")
        self.assertEqual(Path(load_argument(load.call_args, 1, "out")), self.out)

    def test_a_repeat_keeps_its_first_place(self):
        # Keeping the last occurrence instead would give ACC1, ACC2.
        load = self.mocked_load()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(f"{ACC2}\n{ACC1}\n{ACC2}\n", encoding="utf-8")
        code, stdout, stderr = invoke([*self.base(), "--allow-file", str(allow_file)])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertEqual(allow_of(load.call_args), [ACC2, ACC1])

    def test_a_comment_is_a_whole_line_whose_first_character_after_stripping_is_a_hash(self):
        # Ruling 9: strip first, then look at the first character; there are no trailing
        # comments, so anything else on a line is the accession, whole.
        load = self.mocked_load()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(
            f"   # indented comment\n\t#{ACC2}\n{ACC1} # not a comment\n \t \n{ACC2}#nor this\n  {GOOGL_1}\t\n"
            f" #\n{ACC1} # not a comment\n",
            encoding="utf-8",
        )
        code, stdout, stderr = invoke([*self.base(), "--allow-file", str(allow_file)])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertEqual(load.call_count, 1)
        self.assertEqual(allow_of(load.call_args),
                         [f"{ACC1} # not a comment", f"{ACC2}#nor this", GOOGL_1])

    def test_a_real_load_from_an_allow_file(self):
        corpus = self.corpus()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(f"{ACC2}\n# not this year: {GOOGL_1}\n{ACC1}\n", encoding="utf-8")
        code, stdout, stderr = invoke([*self.base(corpus), "--allow-file", str(allow_file)])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(json.loads(stdout)["filings"], 2)
        with sqlite3.connect(self.out) as db:
            self.assertEqual(db.execute("SELECT accession FROM filing ORDER BY accession").fetchall(),
                             [(ACC1,), (ACC2,)])
        db.close()

    def test_a_missing_allow_file_prints_its_path_and_loads_nothing(self):
        load = self.mocked_load()
        missing = self.folder / "nowhere" / "allow.txt"
        code, stdout, stderr = invoke([*self.base(), "--allow-file", str(missing)])
        self.assertEqual((code, stdout, stderr), (1, "", f"no allow file: {missing}\n"))
        load.assert_not_called()

    def test_an_allow_file_with_no_accession_is_the_loaders_empty_allowlist(self):
        corpus = self.corpus()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text("# nothing yet\n\n   \n", encoding="utf-8")
        code, stdout, stderr = invoke([*self.base(corpus), "--allow-file", str(allow_file)])
        self.assertEqual((code, stdout, stderr), (1, "", "empty_allowlist\n"))
        self.assertFalse(self.out.exists())

    def test_allow_and_allow_file_together_exit_one(self):
        load = self.mocked_load()
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(f"{ACC1}\n", encoding="utf-8")
        # First, each alone is accepted, so that the refusal below is of the pair.
        self.assertEqual(invoke([*self.base(), "--allow-file", str(allow_file)])[0], 0)
        self.assertEqual(invoke([*self.base(), "--allow", ACC1, ACC2])[0], 0)
        self.assertEqual([allow_of(call) for call in load.call_args_list], [[ACC1], [ACC1, ACC2]])
        code, stdout, stderr = invoke([*self.base(), "--allow", ACC1, "--allow-file", str(allow_file)])
        self.assertEqual((code, stdout), (1, ""))
        self.assertNotEqual(stderr, "")
        self.assertEqual(load.call_count, 2)

    def test_none_of_the_ways_to_name_filings_exits_one(self):
        # DELIBERATE PIN: this passes today, before CL6 (then because --allow is required),
        # and must keep passing once the four ways form an exactly-one group.
        load = self.mocked_load()
        code, stdout, stderr = invoke(self.base())
        self.assertEqual((code, stdout), (1, ""))
        self.assertNotEqual(stderr, "")
        load.assert_not_called()


class TickersAndAllTests(LoadCommandTestCase):
    """CL7."""

    def mocked_selection(self, **options):
        patch = mock.patch.object(store, "select_accessions", **options)
        select = patch.start()
        self.addCleanup(patch.stop)
        return select

    def test_tickers_are_selected_and_the_result_is_what_load_is_given(self):
        load = self.mocked_load()
        select = self.mocked_selection(return_value=["0000000000-00-000002", "0000000000-00-000001"])
        code, stdout, stderr = invoke([*self.base(), "--tickers", "NVDA", "GOOG", "BRK.B"])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertEqual(select.call_count, 1)
        given = select.call_args
        self.assertEqual(list(given.args[0] if given.args else given.kwargs["tickers"]),
                         ["NVDA", "GOOG", "BRK.B"])
        self.assertEqual(allow_of(load.call_args), ["0000000000-00-000002", "0000000000-00-000001"])

    def test_all_selects_with_none(self):
        load = self.mocked_load()
        select = self.mocked_selection(return_value=["0000000000-00-000001"])
        code, stdout, stderr = invoke([*self.base(), "--all"])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertEqual(select.call_count, 1)
        given = select.call_args
        self.assertEqual(len(given.args) + len(given.kwargs), 1)
        self.assertIsNone(given.args[0] if given.args else given.kwargs["tickers"])
        self.assertEqual(allow_of(load.call_args), ["0000000000-00-000001"])

    def test_a_selection_error_prints_its_message_and_loads_nothing(self):
        load = self.mocked_load()
        self.mocked_selection(side_effect=ValueError("unknown ticker: ZZZ, YYY"))
        code, stdout, stderr = invoke([*self.base(), "--tickers", "ZZZ", "NVDA", "YYY"])
        self.assertEqual((code, stdout, stderr), (1, "", "unknown ticker: ZZZ, YYY\n"))
        load.assert_not_called()

    def test_a_real_load_by_ticker_and_of_everything(self):
        corpus = self.corpus()
        code, stdout, stderr = invoke([*self.base(corpus), "--tickers", "GOOG"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["filings"], 1)
        with sqlite3.connect(self.out) as db:
            self.assertEqual(db.execute("SELECT accession, ticker FROM filing").fetchall(), [(GOOGL_1, "GOOGL")])
        db.close()

        code, stdout, stderr = invoke([*self.base(corpus), "--all"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["filings"], 3)
        with sqlite3.connect(self.out) as db:
            self.assertEqual(db.execute("SELECT accession FROM filing ORDER BY accession").fetchall(),
                             [(ACC1,), (ACC2,), (GOOGL_1,)])
        db.close()

    def test_a_real_unknown_ticker_exits_one_with_the_selections_message(self):
        corpus = self.corpus()
        code, stdout, stderr = invoke([*self.base(corpus), "--tickers", "NVDA", "TSLA"])
        self.assertEqual((code, stdout, stderr), (1, "", "unknown ticker: TSLA\n"))
        self.assertFalse(self.out.exists())

    def test_tickers_with_no_value_is_refused_and_is_not_all(self):
        # select_accessions as ST17 has it for an empty list, so that a command which hands
        # it [] is refused there; one which turns "no ticker" into None (--all) loads.
        def select(tickers=None):
            if tickers is not None and not list(tickers):
                raise ValueError("no tickers")
            return ["0000000000-00-000001"]

        load = self.mocked_load()
        chosen = self.mocked_selection(side_effect=select)
        self.assertEqual(invoke([*self.base(), "--tickers", "NVDA"])[0], 0)
        self.assertEqual((load.call_count, chosen.call_count), (1, 1))
        for argv in ([*self.base(), "--tickers"], ["load", "--tickers", *self.base()[1:]]):
            with self.subTest(last=argv[-1]):
                code, stdout, stderr = invoke(argv)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")
        self.assertEqual(load.call_count, 1)
        for given in chosen.call_args_list:
            self.assertIsNotNone(given.args[0] if given.args else given.kwargs.get("tickers"))

    def test_exactly_one_of_allow_allow_file_tickers_and_all(self):
        load = self.mocked_load()
        select = self.mocked_selection(return_value=["0000000000-00-000001"])
        allow_file = self.folder / "allow.txt"
        allow_file.write_text(f"{ACC1}\n", encoding="utf-8")
        ways = {
            "allow": ["--allow", ACC1],
            "allow-file": ["--allow-file", str(allow_file)],
            "tickers": ["--tickers", "NVDA"],
            "all": ["--all"],
        }
        # Each alone is accepted, so that every refusal below is of a pair.
        for name, arguments in ways.items():
            with self.subTest(alone=name):
                self.assertEqual(invoke([*self.base(), *arguments])[0], 0)
        self.assertEqual((load.call_count, select.call_count), (4, 2))
        names = list(ways)
        for index, first in enumerate(names):
            for second in names[index + 1:]:
                with self.subTest(pair=(first, second)):
                    code, stdout, stderr = invoke([*self.base(), *ways[first], *ways[second]])
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertNotEqual(stderr, "")
        self.assertEqual((load.call_count, select.call_count), (4, 2))


class ProgressFlagTests(LoadCommandTestCase):
    """CL8."""

    def lines_for(self, total):
        def load_and_report(extractions, out, allow, progress=None):
            for done in range(1, total + 1):
                progress(done, total, f"0000000000-00-{done:06d}")
            return {"filings": total}

        with mock.patch.object(store, "load", side_effect=load_and_report):
            return invoke([*self.base(), "--allow", ACC1, "--progress"])

    def test_progress_lines_at_each_hundred_and_at_the_end(self):
        self.assertEqual(self.lines_for(250), (0, '{"filings":250}\n',
                                               "loaded 100/250\nloaded 200/250\nloaded 250/250\n"))

    def test_the_last_line_is_not_repeated_when_the_total_is_a_multiple_of_a_hundred(self):
        self.assertEqual(self.lines_for(200), (0, '{"filings":200}\n', "loaded 100/200\nloaded 200/200\n"))
        self.assertEqual(self.lines_for(100), (0, '{"filings":100}\n', "loaded 100/100\n"))

    def test_a_small_load_prints_only_the_last_line(self):
        self.assertEqual(self.lines_for(3), (0, '{"filings":3}\n', "loaded 3/3\n"))
        self.assertEqual(self.lines_for(1), (0, '{"filings":1}\n', "loaded 1/1\n"))
        self.assertEqual(self.lines_for(101), (0, '{"filings":101}\n', "loaded 100/101\nloaded 101/101\n"))

    def test_each_line_is_printed_when_its_filing_is_loaded_not_after_the_load(self):
        seen = {}

        def load_and_watch(extractions, out, allow, progress=None):
            for done in range(1, 251):
                progress(done, 250, f"0000000000-00-{done:06d}")
                if done in (99, 100, 199, 200, 250):
                    seen[done] = sys.stderr.getvalue()   # invoke's capture, mid-load
            return {"filings": 250}

        with mock.patch.object(store, "load", side_effect=load_and_watch):
            code, stdout, stderr = invoke([*self.base(), "--allow", ACC1, "--progress"])
        self.assertEqual((code, stdout), (0, '{"filings":250}\n'))
        self.assertEqual(seen, {
            99: "",
            100: "loaded 100/250\n",
            199: "loaded 100/250\n",
            200: "loaded 100/250\nloaded 200/250\n",
            250: "loaded 100/250\nloaded 200/250\nloaded 250/250\n",
        })
        self.assertEqual(stderr, seen[250])

    def test_without_the_flag_stderr_stays_empty_and_with_it_load_gets_a_callback(self):
        # CL8 fixes what is seen, not what load is handed: without the flag a command may
        # pass None or a silent callback. So the loader here calls whatever it was given.
        def load_and_report(extractions, out, allow, progress=None):
            if progress is not None:
                for done in range(1, 201):
                    progress(done, 200, f"0000000000-00-{done:06d}")
            return {"filings": 200}

        with mock.patch.object(store, "load", side_effect=load_and_report):
            self.assertEqual(invoke([*self.base(), "--allow", ACC1]), (0, '{"filings":200}\n', ""))
        load = self.mocked_load()
        code, stdout, stderr = invoke([*self.base(), "--allow", ACC1, "--progress"])
        self.assertEqual((code, stdout, stderr), (0, '{"filings":0}\n', ""))
        self.assertTrue(callable(progress_of(load.call_args)))

    def test_a_real_load_with_progress(self):
        corpus = self.corpus()
        code, stdout, stderr = invoke([*self.base(corpus), "--all", "--progress"])
        self.assertEqual((code, stderr), (0, "loaded 3/3\n"))
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(json.loads(stdout)["filings"], 3)
        self.assertEqual(json.loads(stdout)["store_sha256"], sha256_file(self.out))

    def test_a_refused_load_with_progress_prints_only_the_refusal(self):
        corpus = self.corpus()
        (corpus.audit / "runs.jsonl").write_text("", encoding="utf-8")
        code, stdout, stderr = invoke([*self.base(corpus), "--allow", ACC1, "--progress"])
        self.assertEqual((code, stdout, stderr), (1, "", "no_passing_run\n"))


AMD_K = "0000002488-26-000010"
NVDA_K = "0001045810-26-000021"
NVDA_Q = "0001045810-26-000030"
INTC_K = "0009000001-26-000001"   # a third company; sorts after the others
AMD_8K = "0009000002-26-000001"   # a third form
LONG = "long " + "x" * 350
SPACED = "spaced  out\n\ttext \r\n here"
STOPWORDY = "what are the risks in 2025"   # every word but "risks" is one scorer.keywords drops
SEARCH_FILINGS = (
    filing(NVDA_Q, "NVDA", "10-Q", "2026-05-20", ["needle here", "needle here", "needle here",
                                                  "alpha lone words"]),
    filing(NVDA_K, "NVDA", "10-K", "2026-02-25", ["needle here", "needle here", LONG, SPACED,
                                                  "café terrace opens", "alpha beta joint",
                                                  STOPWORDY, "risks abound"]),
    filing(AMD_K, "AMD", "10-K", "2026-02-04", ["needle here", "needle here"]),
    filing(INTC_K, "INTC", "10-K", "2026-01-30", ["needle here"]),
    filing(AMD_8K, "AMD", "8-K", "2026-03-03", ["needle here"]),
)
FILED = {AMD_K: ("AMD", "10-K", "2026-02-04"), NVDA_K: ("NVDA", "10-K", "2026-02-25"),
         NVDA_Q: ("NVDA", "10-Q", "2026-05-20"), INTC_K: ("INTC", "10-K", "2026-01-30"),
         AMD_8K: ("AMD", "8-K", "2026-03-03")}
# The nine "needle here" passages are the same text, so they tie: accession, then block.
# The last two are there to be left out: INTC_K by a list of two other tickers, AMD_8K by a
# list of two other forms.
NEEDLES = [(AMD_K, 0), (AMD_K, 1), (NVDA_K, 0), (NVDA_K, 1), (NVDA_Q, 0), (NVDA_Q, 1), (NVDA_Q, 2),
           (INTC_K, 0), (AMD_8K, 0)]


def item(accession, block, text, whole=None, start=0):
    ticker, form, filed = FILED[accession]
    return {"kind": "evidence", "handle": f"S-{accession}/{block}@{start}-{start + len(text)}", "text": text,
            "ticker": ticker, "accession": accession, "form": form, "filed": filed,
            "passage_id": passage_id(accession, block, 0, len(whole if whole is not None else text))}


def needle_items(places):
    return [item(accession, block, "needle here") for accession, block in places]


def line(query, words, mode, items):
    return canonical_text({"query": query, "words": words, "mode": mode, "items": items}) + "\n"


class SearchCommandTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = build_store(self.folder / "store.sqlite", SEARCH_FILINGS)

    def search(self, *arguments, query="needle"):
        return invoke(["search", "--store", str(self.store_path), "--query", query, *arguments])


class SearchCommandTests(SearchCommandTestCase):
    """CL9."""

    def test_defaults_are_all_tickers_all_forms_k_five_and_one_canonical_line(self):
        code, stdout, stderr = self.search()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, line("needle", ["needle"], "all", needle_items(NEEDLES[:5])))
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(list(json.loads(stdout)), ["items", "mode", "query", "words"])

    def test_k_tickers_and_forms(self):
        cases = {
            ("--k", "7"): NEEDLES[:7],
            ("--k", "1"): NEEDLES[:1],
            ("--k", "50"): NEEDLES,
            ("--tickers", "NVDA"): NEEDLES[2:7],
            ("--tickers", "NVDA", "AMD", "--forms", "10-K"): NEEDLES[:4],
            ("--forms", "10-Q"): NEEDLES[4:7],
            ("--forms", "10-Q", "10-K", "--k", "6"): NEEDLES[:6],
            ("--tickers", "AMD", "--forms", "10-Q"): [],
            ("--tickers", "TSLA"): [],
            # A list of two must keep both and still leave the third out: a command that
            # drops a filter of more than one value, or keeps only one of the values, fails.
            ("--tickers", "NVDA", "AMD", "--k", "50"): [*NEEDLES[:7], NEEDLES[8]],
            ("--tickers", "AMD", "NVDA", "--k", "50"): [*NEEDLES[:7], NEEDLES[8]],
            ("--forms", "10-Q", "10-K", "--k", "50"): NEEDLES[:8],
            ("--forms", "10-K", "10-Q", "--k", "50"): NEEDLES[:8],
            ("--tickers", "INTC", "AMD", "--forms", "8-K", "10-Q"): NEEDLES[8:],
        }
        for arguments, places in cases.items():
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(stdout, line("needle", ["needle"], "all", needle_items(places)))

    def test_mode_all_is_the_default_and_any_returns_more(self):
        both = item(NVDA_K, 5, "alpha beta joint")
        one = item(NVDA_Q, 3, "alpha lone words")
        query = "Alpha, BETA?"
        self.assertEqual(self.search(query=query), (0, line(query, ["alpha", "beta"], "all", [both]), ""))
        self.assertEqual(self.search("--mode", "all", query=query),
                         (0, line(query, ["alpha", "beta"], "all", [both]), ""))
        self.assertEqual(self.search("--mode", "any", query=query),
                         (0, line(query, ["alpha", "beta"], "any", [both, one]), ""))

    def test_words_are_searchs_query_words_and_the_whole_query_is_searched(self):
        # Not scorer.keywords: stop words and words made of digits stay, in "words" and in
        # the search. With them dropped, "words" would be ["risks"] and the all-word search
        # would also return "risks abound".
        query = "What are the risks, the RISKS in 2025?"
        words = ["what", "are", "the", "risks", "in", "2025"]
        code, stdout, stderr = self.search(query=query)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["words"], words)
        self.assertEqual(stdout, line(query, words, "all", [item(NVDA_K, 6, STOPWORDY)]))
        # "risks" alone does find both (the shorter passage ranks first), so the single
        # item above is the work of the other five words.
        self.assertEqual(self.search(query="risks"),
                         (0, line("risks", ["risks"], "all", [
                             item(NVDA_K, 7, "risks abound"),
                             item(NVDA_K, 6, "risks in 2025", whole=STOPWORDY, start=13)]), ""))

    def test_snippet_chars_defaults_to_300(self):
        code, stdout, stderr = self.search(query="long")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, line("long", ["long"], "all", [item(NVDA_K, 2, LONG[:300], whole=LONG)]))
        code, stdout, stderr = self.search("--snippet-chars", "7", query="long")
        self.assertEqual(stdout, line("long", ["long"], "all", [item(NVDA_K, 2, "long xx", whole=LONG)]))

    def test_the_line_is_not_ascii_escaped_and_carries_the_query_as_typed(self):
        query = "  Café terrace!  "
        code, stdout, stderr = self.search(query=query)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, line(query, ["café", "terrace"], "all", [item(NVDA_K, 4, "café terrace opens")]))
        self.assertIn("café", stdout)

    def test_no_items_is_still_one_line_and_exit_zero(self):
        self.assertEqual(self.search(query="absentword"),
                         (0, '{"items":[],"mode":"all","query":"absentword","words":["absentword"]}\n', ""))
        self.assertEqual(self.search("--mode", "any", query="?!"),
                         (0, '{"items":[],"mode":"any","query":"?!","words":[]}\n', ""))

    def test_a_store_path_that_is_not_a_file(self):
        missing = self.folder / "missing.sqlite"
        for path in (missing, self.folder):
            with self.subTest(path=path.name):
                code, stdout, stderr = invoke(["search", "--store", str(path), "--query", "needle"])
                self.assertEqual((code, stdout, stderr), (1, "", f"no store: {path}\n"))
        self.assertFalse(missing.exists())

    def test_k_out_of_range_and_an_unknown_mode_exit_one(self):
        # First the command works, so that each refusal below is of the one bad value.
        self.assertEqual(self.search("--k", "50", "--mode", "any")[0], 0)
        for arguments in (("--k", "0"), ("--k", "51"), ("--k", "-1"), ("--mode", "some"), ("--mode", "ANY")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")

    def test_store_and_query_are_required(self):
        self.assertEqual(self.search()[0], 0)
        for argv, reason in ((["search", "--query", "needle"], "--store"),
                             (["search", "--store", str(self.store_path)], "--query")):
            with self.subTest(missing=reason):
                code, stdout, stderr = invoke(argv)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn(reason, stderr)

    def test_the_store_is_not_changed(self):
        before = self.store_path.read_bytes()
        self.assertEqual(self.search("--mode", "any")[0], 0)
        self.assertEqual(self.search("--text")[0], 0)
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["store.sqlite"])


class SearchTextOutputTests(SearchCommandTestCase):
    """CL10."""

    def test_one_tab_separated_line_per_item_with_rank_from_one(self):
        code, stdout, stderr = self.search("--text", "--k", "3", "--tickers", "NVDA")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, "".join([
            f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/0@0-11\tneedle here\n",
            f"2\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/1@0-11\tneedle here\n",
            f"3\tNVDA\t10-Q\t2026-05-20\tS-{NVDA_Q}/0@0-11\tneedle here\n",
        ]))

    def test_every_run_of_whitespace_in_the_text_becomes_one_space(self):
        code, stdout, stderr = self.search("--text", query="spaced")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/3@0-{len(SPACED)}\tspaced out text here\n")

    def test_the_text_column_is_the_items_snippet_not_the_whole_passage(self):
        code, stdout, stderr = self.search("--text", "--snippet-chars", "7", query="long")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/2@0-7\tlong xx\n")

    def test_whitespace_at_the_end_of_the_text_becomes_one_space_and_is_not_dropped(self):
        # CL10 says every run of whitespace is made one space; it does not say the ends are
        # trimmed. The snippet here is "spaced  out" and a newline (section 3.5 keeps a
        # snippet's trailing whitespace), so " ".join(text.split()) would lose the last space.
        self.assertEqual(SPACED[:12], "spaced  out\n")
        code, stdout, stderr = self.search("--text", "--snippet-chars", "12", query="spaced")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/3@0-12\tspaced out \n")

    def test_text_output_follows_mode_and_default_k(self):
        code, stdout, stderr = self.search("--text", "--mode", "any", query="alpha beta")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, "".join([
            f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/5@0-16\talpha beta joint\n",
            f"2\tNVDA\t10-Q\t2026-05-20\tS-{NVDA_Q}/3@0-16\talpha lone words\n",
        ]))
        self.assertEqual(self.search("--text")[1].count("\n"), 5)

    def test_no_items_prints_no_results(self):
        self.assertEqual(self.search("--text", query="absentword"), (0, "no results\n", ""))
        self.assertEqual(self.search("--text", "--tickers", "TSLA"), (0, "no results\n", ""))

    def test_errors_are_the_same_with_text(self):
        missing = self.folder / "missing.sqlite"
        code, stdout, stderr = invoke(["search", "--store", str(missing), "--query", "needle", "--text"])
        self.assertEqual((code, stdout, stderr), (1, "", f"no store: {missing}\n"))


SCORE_QUESTIONS = [
    {"id": "Q001", "category": "risk_compare", "period": "latest", "companies": ["AAA", "BBB"],
     "question": "What tariff and lithium risks do AAA and BBB flag?"},
    {"id": "Q016", "category": "risk", "period": "latest", "companies": ["GOOG"],
     "question": "Which risks does GOOG flag?"},
    {"id": "Q090", "category": "control", "period": "latest", "companies": [],
     "question": "Which company will have the best stock next year?"},
]
SCORE_CASES = {"cases": [{"question": "What tariff and lithium risks does the company flag?",
                          "expect": {"AAA": ["cobalt sourcing"], "BBB": ["cobalt sourcing"]}}]}
# Ruling 14: besides SC7's four fields an entry carries style, topic, passage_id and expected.
SCORE_GOLD = [{"id": "G1", "question": "Where is nickel hedges discussed?", "tickers": ["AAA"],
               "gold": [{"accession": A_Q0, "block": 1, "start": 50, "end": 60}],
               "style": "lexical", "topic": "hedging", "passage_id": "P01", "expected": "answer"}]
NO_ANSWER = {"id": "N01", "question": "Which nickel smelter did the company buy?", "tickers": ["AAA"],
             "gold": [], "style": "no_answer", "topic": "hedging", "passage_id": None,
             "expected": "no_answer"}
AUDIT_KEYS = {"when", "commit", "store_sha256", "questions_sha256", "cases_sha256", "gold_sha256",
              "scorer_version", "mode", "ks", "total", "cases", "gold", "out"}


def package_commit():
    try:
        done = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT / "filingqa",
                              capture_output=True, text=True)
    except OSError:
        return None
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


class ScoreCommandTests(unittest.TestCase):
    """CL11."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = scorer_store(self.folder)
        self.questions = self.write("questions.json", SCORE_QUESTIONS)
        self.cases = self.write("cases.json", SCORE_CASES)
        self.gold = self.write("gold.json", SCORE_GOLD)
        self.out = self.folder / "score.json"
        self.audit = self.folder / "audit" / "evaluation" / "retrieval_runs.jsonl"

    def write(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def score(self, *arguments, questions=None):
        return invoke(["score", "--store", str(self.store_path),
                       "--questions", str(questions if questions is not None else self.questions),
                       "--out", str(self.out), *arguments])

    def run_scorer(self, **options):
        if scorer is None:
            raise AssertionError("filingqa.scorer does not exist")
        return json.loads(json.dumps(scorer.run(self.store_path, self.questions, **options)))

    def failing_run(self, error):
        """Make scorer.run raise the given error for the rest of the test."""
        if scorer is None:
            raise AssertionError("filingqa.scorer does not exist")
        patch = mock.patch.object(scorer, "run", side_effect=error)
        run = patch.start()
        self.addCleanup(patch.stop)
        return run

    def fake_git(self, body, replace=False):
        """Put a git that runs the given shell lines first, and alone, on the search path.
        With replace, write the lines into the git a first call put there."""
        folder = self.folder / "bin"
        program = folder / "git"
        if not replace:
            folder.mkdir()
        program.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        program.chmod(0o755)
        if not replace:
            patch = mock.patch.dict(os.environ, {"PATH": str(folder)})
            patch.start()
            self.addCleanup(patch.stop)

    def assert_message_only(self, stderr):
        """Ruling 18: an error is printed as its message and a newline, with no traceback."""
        self.assertNotEqual(stderr.strip(), "")
        self.assertTrue(stderr.endswith("\n"))
        self.assertFalse(stderr.endswith("\n\n"))
        self.assertNotIn("Traceback", stderr)

    def assert_nothing_written(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(self.audit.exists())
        # Ruling 10: the audit folder is created only when the run succeeds.
        self.assertFalse(self.audit.parent.exists())
        self.assertFalse((self.folder / "audit").exists())

    def test_the_result_file_is_scorer_runs_result_as_canonical_json(self):
        code, stdout, stderr = self.score()
        self.assertEqual((code, stderr), (0, ""))
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, self.run_scorer())
        # Ruling 10: canonical JSON and then exactly one newline.
        self.assertEqual(self.out.read_bytes(), (canonical_text(written) + "\n").encode("utf-8"))
        # A few values worked out by hand (tests/filingqa/scorer has the rest).
        self.assertEqual((written["scorer_version"], written["mode"], written["ks"]), (1, "any", [5, 10]))
        self.assertEqual([row["status"] for row in written["questions"]], ["scored", "scored", "skipped"])
        assert_matches(self, written["summary"]["total"]["filing"]["5"], {
            "hits": 2, "of": 2, "rate": 1.0,
            "chance": ((1 - (4 / 7) ** 5) * (1 - (1 / 3) ** 5) + 1.0) / 2,
        })
        self.assertIsNone(written["cases"])
        self.assertIsNone(written["gold"])

    def test_the_audit_object_is_printed_as_one_json_line(self):
        before = datetime.now().astimezone()
        code, stdout, stderr = self.score()
        after = datetime.now().astimezone()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        self.assertTrue(stdout.endswith("\n"))
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS)
        # Ruling 18: the printed line is the canonical line, whether or not it is also appended.
        self.assertEqual(stdout, canonical_text(audit) + "\n")
        result = self.run_scorer()
        when = datetime.fromisoformat(audit["when"])
        self.assertEqual(when.utcoffset(), timedelta(0))
        self.assertLessEqual(before - timedelta(seconds=1), when)
        self.assertLessEqual(when, after + timedelta(seconds=1))
        self.assertEqual(audit["commit"], package_commit())
        self.assertEqual(audit["store_sha256"], sha256_file(self.store_path))
        self.assertEqual(audit["questions_sha256"], sha256_file(self.questions))
        self.assertIsNone(audit["cases_sha256"])
        self.assertIsNone(audit["gold_sha256"])
        self.assertEqual((audit["scorer_version"], audit["mode"], audit["ks"]), (1, "any", [5, 10]))
        self.assertEqual(audit["total"], result["summary"]["total"])
        self.assertEqual((audit["total"]["questions"], audit["total"]["scored"], audit["total"]["skipped"]),
                         (3, 2, {"control": 1}))
        self.assertIsNone(audit["cases"])
        self.assertIsNone(audit["gold"])
        self.assertEqual(audit["out"], str(self.out))
        self.assertFalse(self.audit.exists())

    def test_out_in_the_audit_object_is_the_path_as_typed(self):
        # Ruling 18. A relative path stays relative: it is not resolved against the folder
        # the command runs in.
        with chdir(self.folder):
            code, stdout, stderr = invoke(["score", "--store", str(self.store_path),
                                           "--questions", str(self.questions), "--out", "typed-score.json",
                                           "--audit", "typed-audit/runs.jsonl"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["out"], "typed-score.json")
        self.assertTrue((self.folder / "typed-score.json").is_file())
        self.assertEqual((self.folder / "typed-audit" / "runs.jsonl").read_text(encoding="utf-8"), stdout)

    def test_the_commit_is_looked_up_in_the_packages_folder_not_the_callers(self):
        expected = package_commit()
        if expected is None:
            self.skipTest("the package is not in a git repository here, so the two folders cannot differ")
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        outside = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=elsewhere,
                                 capture_output=True, text=True)
        if outside.returncode == 0:
            self.skipTest("the temporary folder is inside a git repository")
        with chdir(elsewhere):
            code, stdout, stderr = self.score()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["commit"], expected)

    def test_the_commit_is_gits_output_and_null_when_git_fails(self):
        self.fake_git("echo abc1234")
        code, stdout, stderr = self.score()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["commit"], "abc1234")
        (self.folder / "bin" / "git").write_text(
            "#!/bin/sh\necho 'fatal: not a git repository' >&2\nexit 128\n", encoding="utf-8")
        code, stdout, stderr = self.score("--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS)
        self.assertIsNone(audit["commit"])
        self.assertIn('"commit":null', self.audit.read_text(encoding="utf-8"))
        # Ruling 18: looked up on each run. The same process is asked a third time.
        self.fake_git("echo def5678", replace=True)
        code, stdout, stderr = self.score()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["commit"], "def5678")

    def test_the_commit_is_null_when_git_is_not_installed(self):
        # Ruling 18. The search path holds one empty folder, so there is no git to run.
        empty = self.folder / "no-programs"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            self.assertIsNone(shutil.which("git"))
            code, stdout, stderr = self.score("--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS)
        self.assertIsNone(audit["commit"])
        self.assertEqual(self.audit.read_text(encoding="utf-8"), stdout)
        self.assertTrue(self.out.is_file())

    def test_cases_alone_and_gold_alone(self):
        ways = {
            "cases": (("--cases", str(self.cases)), dict(cases_path=self.cases)),
            "gold": (("--gold", str(self.gold)), dict(gold_path=self.gold)),
        }
        for given, (arguments, options) in ways.items():
            other = "gold" if given == "cases" else "cases"
            with self.subTest(only=given):
                code, stdout, stderr = self.score(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                result = self.run_scorer(**options)
                written = json.loads(self.out.read_text(encoding="utf-8"))
                self.assertEqual(written, result)
                self.assertIsNotNone(written[given])
                self.assertIsNone(written[other])
                audit = json.loads(stdout)
                self.assertEqual(set(audit), AUDIT_KEYS)
                self.assertEqual(audit[f"{given}_sha256"], sha256_file(getattr(self, given)))
                self.assertIsNone(audit[f"{other}_sha256"])
                self.assertIsNone(audit[other])
                self.assertEqual(audit[given], result["gold"]["entries"] if given == "gold" else
                                 {"pairs": result["cases"]["pairs"], "cases": result["cases"]["cases"]})
                self.assertEqual(set(audit[given]), {"5", "10"} if given == "gold" else {"pairs", "cases"})
                if given == "gold":
                    # Rulings 18 and 19: the audit's gold is the entries map as it stands,
                    # "passages" included; the rest of the gold result is in the file only.
                    assert_matches(self, audit["gold"], {"5": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1},
                                                         "10": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1}})
                    self.assertEqual(set(written["gold"]),
                                     {"rows", "entries", "by_style", "by_topic", "gold_no_answer"})

    def test_a_gold_entry_with_no_interval_does_not_fail_the_command(self):
        # Ruling 14: run leaves a no-answer entry out of every hit rate and never hands it
        # to score_gold, so "no gold interval" cannot come from a gold file.
        gold = self.write("gold-with-no-answer.json", [*SCORE_GOLD, NO_ANSWER])
        code, stdout, stderr = self.score("--gold", str(gold), "--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, self.run_scorer(gold_path=gold))
        audit = json.loads(stdout)
        self.assertEqual(audit["gold_sha256"], sha256_file(gold))
        # One entry behind the rates, not two (the audit's gold is the entries map, ruling 19).
        self.assertEqual({k: measure["of"] for k, measure in audit["gold"].items()}, {"5": 1, "10": 1})
        self.assertEqual(audit["gold"], written["gold"]["entries"])
        assert_matches(self, audit["gold"], {"5": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1},
                                             "10": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1}})
        # Ruling 18: the count of such entries and the summaries by style and by topic are
        # in the result file only. There is no "no_answer" group and no "hedging" entry of N01's.
        self.assertEqual(written["gold"]["gold_no_answer"], 1)
        self.assertEqual(set(written["gold"]["by_style"]), {"lexical"})
        self.assertEqual(set(written["gold"]["by_topic"]), {"hedging"})
        assert_matches(self, written["gold"]["by_topic"]["hedging"], audit["gold"])
        self.assertNotIn("gold_no_answer", stdout)
        self.assertNotIn("by_style", stdout)
        self.assertNotIn("by_topic", stdout)
        self.assertEqual(stdout, canonical_text(audit) + "\n")
        self.assertEqual(self.audit.read_bytes(), (canonical_text(audit) + "\n").encode("utf-8"))

    def test_cases_gold_and_k_reach_the_scorer_and_the_audit_object(self):
        code, stdout, stderr = self.score("--cases", str(self.cases), "--gold", str(self.gold), "--k", "1", "3")
        self.assertEqual((code, stderr), (0, ""))
        result = self.run_scorer(cases_path=self.cases, gold_path=self.gold, ks=(1, 3))
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, result)
        self.assertEqual(written["ks"], [1, 3])
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS)
        self.assertEqual(audit["ks"], [1, 3])
        self.assertEqual(audit["cases_sha256"], sha256_file(self.cases))
        self.assertEqual(audit["gold_sha256"], sha256_file(self.gold))
        self.assertEqual(audit["total"], result["summary"]["total"])
        self.assertEqual(audit["cases"], {"pairs": result["cases"]["pairs"], "cases": result["cases"]["cases"]})
        self.assertEqual(audit["gold"], result["gold"]["entries"])
        # Worked by hand: both phrase pairs hit at rank 1; the gold interval is in the passage at rank 2.
        assert_matches(self, audit["cases"]["pairs"], {
            "1": {"hits": 2, "of": 2, "rate": 1.0, "chance": (1 / 7 + 1 / 3) / 2},
            "3": {"hits": 2, "of": 2, "rate": 1.0, "chance": ((1 - (6 / 7) ** 3) + (1 - (2 / 3) ** 3)) / 2},
        })
        assert_matches(self, audit["gold"], {"1": {"hits": 0, "of": 1, "rate": 0.0, "passages": 1},
                                             "3": {"hits": 1, "of": 1, "rate": 1.0, "passages": 1}})
        assert_matches(self, audit["total"]["company"]["1"], {
            "hits": 0, "of": 2, "rate": 0.0, "chance": ((7 / 14) * (3 / 14) + 3 / 14) / 2,
        })

    def test_aliases_names_the_alias_file(self):
        empty = self.write("aliases.json", {})
        code, stdout, stderr = self.score("--aliases", str(empty))
        self.assertEqual((code, stderr), (0, ""))
        audit = json.loads(stdout)
        self.assertEqual((audit["total"]["scored"], audit["total"]["skipped"]),
                         (1, {"company_not_in_store": 1, "control": 1}))
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, self.run_scorer(aliases_path=empty))

    def test_the_audit_line_is_appended_and_its_folder_made(self):
        self.assertFalse(self.audit.parent.exists())
        code, first, stderr = self.score("--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        # Ruling 10: the audit line is canonical JSON (sorted keys, no spaces, not ASCII-escaped).
        self.assertEqual(self.audit.read_bytes(), (canonical_text(json.loads(first)) + "\n").encode("utf-8"))
        # Ruling 18: the line printed is that same line.
        self.assertEqual(first.encode("utf-8"), self.audit.read_bytes())
        code, second, stderr = self.score("--audit", str(self.audit), "--k", "1", "3")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.audit.read_text(encoding="utf-8"), first + second)
        lines = self.audit.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, [canonical_text(json.loads(first)), canonical_text(json.loads(second))])
        self.assertEqual([json.loads(text)["ks"] for text in lines], [[5, 10], [1, 3]])
        self.assertEqual(set(json.loads(lines[1])), AUDIT_KEYS)

    def test_a_missing_file_goes_to_stderr_and_nothing_is_written(self):
        absent = self.folder / "absent.json"
        # First the command works, so that each refusal below is of the one missing file.
        self.assertEqual(self.score()[0], 0)
        self.out.unlink()
        cases = {
            "questions": dict(questions=absent),
            "cases": dict(arguments=("--cases", str(absent))),
            "gold": dict(arguments=("--gold", str(absent))),
            "aliases": dict(arguments=("--aliases", str(absent))),
        }
        for name, options in cases.items():
            with self.subTest(missing=name):
                code, stdout, stderr = self.score("--audit", str(self.audit), *options.get("arguments", ()),
                                                  questions=options.get("questions"))
                self.assertEqual((code, stdout), (1, ""))
                self.assert_message_only(stderr)
                self.assert_nothing_written()
        with self.subTest(missing="store"):
            # Ruling 13: a missing store is a FileNotFoundError like any other missing input.
            absent_store = self.folder / "absent.sqlite"
            code, stdout, stderr = invoke(["score", "--store", str(absent_store),
                                           "--questions", str(self.questions), "--out", str(self.out),
                                           "--audit", str(self.audit)])
            self.assertEqual((code, stdout), (1, ""))
            self.assert_message_only(stderr)
            self.assert_nothing_written()
            self.assertFalse(absent_store.exists())

    def test_a_file_not_found_error_reaches_stderr(self):
        # A handler that prints a fixed word in place of the error would lose the path.
        run = self.failing_run(FileNotFoundError("no such thing: /nowhere/marker-7f3a.json"))
        code, stdout, stderr = self.score("--audit", str(self.audit))
        self.assertEqual(run.call_count, 1)
        # Ruling 18: the error's message and a newline, and nothing else.
        self.assertEqual((code, stdout, stderr), (1, "", "no such thing: /nowhere/marker-7f3a.json\n"))
        self.assert_nothing_written()

    def test_a_missing_parent_folder_for_out_is_a_failure_and_nothing_is_created(self):
        # Ruling 18: the folder of --out is not made (the audit folder is, on success).
        nowhere = self.folder / "nowhere"
        out = nowhere / "deeper" / "score.json"
        code, stdout, stderr = invoke(["score", "--store", str(self.store_path),
                                       "--questions", str(self.questions), "--out", str(out),
                                       "--audit", str(self.audit)])
        self.assertEqual((code, stdout), (1, ""))
        self.assert_message_only(stderr)
        self.assertFalse(nowhere.exists())
        self.assert_nothing_written()
        # One level missing is the same failure.
        code, stdout, stderr = invoke(["score", "--store", str(self.store_path),
                                       "--questions", str(self.questions), "--out", str(nowhere / "score.json")])
        self.assertEqual((code, stdout), (1, ""))
        self.assert_message_only(stderr)
        self.assertFalse(nowhere.exists())
        # The same command with the folder there succeeds, so the refusal is of the folder.
        nowhere.mkdir()
        code, stdout, stderr = invoke(["score", "--store", str(self.store_path),
                                       "--questions", str(self.questions), "--out", str(nowhere / "score.json")])
        self.assertEqual((code, stderr), (0, ""))
        self.assertTrue((nowhere / "score.json").is_file())

    def test_a_failed_run_leaves_an_earlier_result_and_audit_file_as_they_were(self):
        earlier_result = b'{"earlier":"result"}\n'
        earlier_audit = b'{"earlier":"line one"}\n{"earlier":"line two"}\n'
        self.out.write_bytes(earlier_result)
        self.audit.parent.mkdir(parents=True)
        self.audit.write_bytes(earlier_audit)

        def unchanged():
            self.assertEqual(self.out.read_bytes(), earlier_result)
            self.assertEqual(self.audit.read_bytes(), earlier_audit)
            self.assertEqual(sorted(path.name for path in self.audit.parent.iterdir()), [self.audit.name])

        with self.subTest(failure="a missing questions file"):
            code, stdout, stderr = self.score("--audit", str(self.audit), questions=self.folder / "absent.json")
            self.assertEqual((code, stdout), (1, ""))
            unchanged()
        with self.subTest(failure="a missing cases file"):
            code, stdout, stderr = self.score("--audit", str(self.audit), "--cases", str(self.folder / "absent.json"))
            self.assertEqual((code, stdout), (1, ""))
            unchanged()
        with self.subTest(failure="a questions file of another shape"):
            bad_questions = self.write("bad.json", {"questions": SCORE_QUESTIONS})
            code, stdout, stderr = self.score("--audit", str(self.audit), questions=bad_questions)
            self.assertEqual((code, stdout), (1, ""))
            unchanged()
        # And the command does write over both when it succeeds, so the above is not idle.
        code, stdout, stderr = self.score("--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        self.assertNotEqual(self.out.read_bytes(), earlier_result)
        self.assertEqual(self.audit.read_bytes(),
                         earlier_audit + (canonical_text(json.loads(stdout)) + "\n").encode("utf-8"))

    def test_a_value_error_goes_to_stderr_as_its_message_and_nothing_is_written(self):
        bad_questions = self.write("bad.json", {"questions": SCORE_QUESTIONS})
        code, stdout, stderr = self.score("--audit", str(self.audit), questions=bad_questions)
        self.assertEqual((code, stdout, stderr), (1, "", "bad questions file\n"))
        self.assert_nothing_written()

        # Any ValueError of scorer.run, not only that one. (Since ruling 14 a gold file with
        # an empty gold list no longer raises this, so the error is raised here by hand.)
        run = self.failing_run(ValueError("no gold interval: G9"))
        code, stdout, stderr = self.score("--audit", str(self.audit), "--gold", str(self.gold))
        self.assertEqual(run.call_count, 1)
        self.assertEqual((code, stdout, stderr), (1, "", "no gold interval: G9\n"))
        self.assert_nothing_written()

    def test_a_questions_file_that_is_not_json_is_a_bad_questions_file(self):
        # Ruling 11: a ValueError whose message contains "bad questions file".
        for name, content in (("text.json", "Q001: what are the risks?\n"), ("cut.json", '[{"id": "Q001"'),
                              ("empty.json", "")):
            with self.subTest(file=name):
                not_json = self.folder / name
                not_json.write_text(content, encoding="utf-8")
                code, stdout, stderr = self.score("--audit", str(self.audit), questions=not_json)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn("bad questions file", stderr)
                self.assertNotIn("Traceback", stderr)
                self.assert_nothing_written()

    def test_store_questions_and_out_are_required(self):
        self.assertEqual(self.score()[0], 0)
        complete = {"--store": str(self.store_path), "--questions": str(self.questions), "--out": str(self.out)}
        for missing in complete:
            with self.subTest(missing=missing):
                argv = ["score"]
                for name, value in complete.items():
                    if name != missing:
                        argv += [name, value]
                code, stdout, stderr = invoke(argv)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn(missing, stderr)


if __name__ == "__main__":
    unittest.main()
