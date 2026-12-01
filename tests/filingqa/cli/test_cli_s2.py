"""CL12 and CL13 (design-v1-s2.md, part C, group R): the new options of `filingqa search`
and `filingqa score --variants`.

Where the command must pass something on, search.search_text or scorer.run is replaced by a
recorder that has the full signature of the design (B8, SC14), so a test states the value
each argument ends up with and not how it was passed. The end-to-end tests use only what
needs no new table or column of the store.

Rulings F34 to F41 of part F are followed: `options` has group R's six keys when no index is
asked for (F34) and is added when a new flag is typed, even at its default (F35); `words` is
the words searched (F36); a `--text` line of an item with `similar` and no `repeats` ends
`similar text in <n> filings` (F37); `--read-period` with `--period` is refused in fixed
words (F38); `--depth` and `--period-window` are integers of 1 or more (F39); `--variants`
needs a name, a repeated name is scored once and an unknown name is reported before a missing
gold file (F40); `--period` is passed as typed (F41).

Rulings F67 and F69: a `--text` suffix says `1 filing` for a count of one and `<n> filings`
otherwise, for `same text in` and `similar text in` alike (F67); the command finds
`search.search_text` and `scorer.run` through their modules when it runs, which is what lets
the recorders below stand in for them (F69).

The period examples are SE11's own; none holds two years or a `Q1` to `Q4` form, so ruling
F60 changes no reading used here ("early fiscal 2026" is still `FY2026`).
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import cli, scorer, search  # noqa: E402
from tests.support.s1b import build_store, canonical_text, filing, passage_id, scorer_store  # noqa: E402

NVDA_K = "0001045810-26-000021"
NVDA_Q = "0001045810-26-000030"
AMD_K = "0000002488-26-000010"
FILINGS = (
    filing(NVDA_Q, "NVDA", "10-Q", "2026-05-20", ["needle here", "alpha lone words"]),
    filing(NVDA_K, "NVDA", "10-K", "2026-02-25", ["needle here", "needle here", "alpha beta joint"]),
    filing(AMD_K, "AMD", "10-K", "2026-02-04", ["needle here"]),
)
# The four "needle here" passages tie, so they come by accession, then block.
NEEDLE_HANDLES = [f"S-{AMD_K}/0@0-11", f"S-{NVDA_K}/0@0-11", f"S-{NVDA_K}/1@0-11", f"S-{NVDA_Q}/0@0-11"]
# What search_text is given when no new flag is typed (its own defaults, B8).
PLAIN = {"collapse": "none", "keep": "latest", "drop_names": False, "period": None,
         "depth": 100, "period_window": 50}
OPTION_KEYS = {"collapse", "keep", "drop_names", "period", "depth", "period_window"}
REPEATS = {"filings": 7, "first_filed": "2022-03-18", "last_filed": "2026-02-25", "same_as_previous": True}
SIMILAR = {"filings": 3, "first_filed": "2023-05-26", "last_filed": "2025-11-19"}


def invoke(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = cli.main(argv)
    return result, stdout.getvalue(), stderr.getvalue()


def served(block, text="needle here", **more):
    """An item as search_text makes it: one served copy with its handle, plus what is given."""
    return {"kind": "evidence", "handle": f"S-{NVDA_K}/{block}@0-{len(text)}", "text": text,
            "ticker": "NVDA", "accession": NVDA_K, "form": "10-K", "filed": "2026-02-25",
            "passage_id": passage_id(NVDA_K, block, 0, len(text)), **more}


class SearchRecorder:
    """Stands in for search.search_text. Its arguments are those of B8, so `calls` holds the
    value of every argument whether it was passed by position, by name or left to default.
    An argument B8 does not have is kept in "unknown" and fails the test that looks."""

    def __init__(self, items=(), error=None):
        self.items = list(items)
        self.error = error
        self.calls = []

    def __call__(self, db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                 drop_names=False, period=None, period_window=50, depth=100,
                 collapse="none", keep="latest", near_share=0.6,
                 index=None, embedder=None, vector_query=None, rrf_k=10, **unknown):
        given = dict(locals())
        del given["self"]
        self.calls.append(given)
        if self.error is not None:
            raise self.error
        return [dict(item) for item in self.items]


class SearchOptionsTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = build_store(self.folder / "store.sqlite", FILINGS)

    def search(self, *arguments, query="needle"):
        return invoke(["search", "--store", str(self.store_path), "--query", query, *arguments])

    def recorder(self, items=(), error=None):
        recorder = SearchRecorder(items, error)
        patch = mock.patch.object(search, "search_text", recorder)
        patch.start()
        self.addCleanup(patch.stop)
        return recorder

    def last_call(self, recorder, calls=1):
        self.assertEqual(len(recorder.calls), calls)
        given = recorder.calls[-1]
        self.assertEqual(given["unknown"], {}, "an argument search_text does not have")
        return given

    def assert_searched(self, given, **expected):
        for name, value in {**PLAIN, **expected}.items():
            self.assertEqual(given[name], value, name)
            self.assertIs(type(given[name]), type(value), name)

    def line(self, query, words, mode, items, **options):
        return canonical_text({"query": query, "words": words, "mode": mode, "items": items,
                               "options": {**PLAIN, **options}}) + "\n"


class SearchOptionsReachSearchTests(SearchOptionsTestCase):
    """CL12: the options are passed to search_text."""

    def test_without_a_new_flag_the_search_and_the_line_are_todays(self):
        """DELIBERATE PIN: with none of the flags, search_text gets every new argument at
        its default and the JSON line has today's four keys. It passes today."""
        recorder = self.recorder([served(0)])
        code, stdout, stderr = self.search("--tickers", "NVDA", "--forms", "10-K", "--mode", "any", "--k", "7",
                                           "--snippet-chars", "20", query="needle in the first quarter of 2024")
        self.assertEqual((code, stderr), (0, ""))
        given = self.last_call(recorder)
        self.assert_searched(given, query="needle in the first quarter of 2024", k=7, mode="any",
                             snippet_chars=20)
        self.assertEqual(stdout, canonical_text({
            "query": "needle in the first quarter of 2024",
            "words": ["needle", "in", "the", "first", "quarter", "of", "2024"],
            "mode": "any", "items": [served(0)]}) + "\n")

    def test_each_flag_reaches_search_and_the_others_stay_at_their_defaults(self):
        cases = (
            (("--collapse", "exact"), {"collapse": "exact"}),
            (("--collapse", "near"), {"collapse": "near"}),
            (("--keep", "earliest"), {"keep": "earliest"}),
            (("--drop-names",), {"drop_names": True}),
            (("--period", "2024-Q1"), {"period": "2024-Q1"}),
            (("--period", "from-2023-03"), {"period": "from-2023-03"}),
            (("--depth", "7"), {"depth": 7}),
            (("--period-window", "3"), {"period_window": 3}),
        )
        recorder = self.recorder([served(0)])
        for count, (arguments, changed) in enumerate(cases, start=1):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                given = self.last_call(recorder, count)
                self.assert_searched(given, query="needle", k=5, mode="all", snippet_chars=300, **changed)
                self.assertIsNone(given["tickers"])
                self.assertIsNone(given["forms"])
                self.assertEqual(stdout, self.line("needle", ["needle"], "all", [served(0)], **changed))

    def test_all_the_flags_together_with_the_old_ones(self):
        recorder = self.recorder([served(0)])
        code, stdout, stderr = self.search(
            "--collapse", "near", "--keep", "earliest", "--drop-names", "--period", "FY2026-Q3",
            "--depth", "250", "--period-window", "120", "--tickers", "NVDA", "AMD", "--forms", "10-K",
            "--k", "9", "--mode", "any", "--snippet-chars", "40")
        self.assertEqual((code, stderr), (0, ""))
        changed = {"collapse": "near", "keep": "earliest", "drop_names": True, "period": "FY2026-Q3",
                   "depth": 250, "period_window": 120}
        given = self.last_call(recorder)
        self.assert_searched(given, query="needle", k=9, mode="any", snippet_chars=40, **changed)
        self.assertEqual((list(given["tickers"]), list(given["forms"])), (["NVDA", "AMD"], ["10-K"]))
        self.assertEqual(stdout, self.line("needle", ["needle"], "any", [served(0)], **changed))

    def test_the_period_is_passed_as_typed(self):
        # F41: the command does not judge or tidy a period; search_text does (see the error tests).
        recorder = self.recorder()
        for count, period in enumerate(("not a period", " 2024-Q1 ", "2024-q1"), start=1):
            with self.subTest(period=period):
                code, stdout, stderr = self.search("--period", period)
                self.assertEqual((code, stderr), (0, ""))
                self.assert_searched(self.last_call(recorder, count), period=period)
                self.assertEqual(json.loads(stdout)["options"]["period"], period)

    def test_words_are_the_words_searched_without_the_dropped_name_words(self):
        """F36. With --drop-names the name words of the --tickers are not in `words` (SE9: a
        ticker with no company row still gives the ticker's own words). The query reaches
        search_text as typed."""
        recorder = self.recorder([served(0)])
        cases = (
            (("--tickers", "NVDA", "--drop-names"), "NVDA needle", ["needle"]),
            (("--tickers", "NVDA", "AMD", "--drop-names"), "Amd needle nvda here", ["needle", "here"]),
            # Without the flag nothing is dropped; with no tickers there are no name words (B4).
            (("--tickers", "NVDA", "--collapse", "none"), "NVDA needle", ["nvda", "needle"]),
            (("--drop-names",), "NVDA needle", ["nvda", "needle"]),
            # Only the tickers of the search give name words.
            (("--tickers", "AMD", "--drop-names"), "NVDA needle", ["nvda", "needle"]),
            # SE10: when that leaves no word, the original words are used.
            (("--tickers", "NVDA", "--drop-names"), "NVDA", ["nvda"]),
        )
        for count, (arguments, query, words) in enumerate(cases, start=1):
            with self.subTest(arguments=arguments, query=query):
                code, stdout, stderr = self.search(*arguments, query=query)
                self.assertEqual((code, stderr), (0, ""))
                given = self.last_call(recorder, count)
                self.assertEqual((given["query"], given["drop_names"]), (query, "--drop-names" in arguments))
                report = json.loads(stdout)
                self.assertEqual(report["words"], words)
                self.assertEqual(report["query"], query)


class ReadPeriodTests(SearchOptionsTestCase):
    """CL12: --read-period uses read_period of the query."""

    def test_the_period_read_from_the_query_is_searched_and_reported(self):
        # The readings are SE11's own examples.
        recorder = self.recorder([served(0)])
        cases = (("needle in the first quarter of 2024", "2024-Q1"),
                 ("needle received in March 2023", "from-2023-03"),
                 ("needle in early fiscal 2026", "FY2026"))
        for count, (query, period) in enumerate(cases, start=1):
            with self.subTest(query=query):
                code, stdout, stderr = self.search("--read-period", query=query)
                self.assertEqual((code, stderr), (0, ""))
                self.assert_searched(self.last_call(recorder, count), query=query, period=period)
                self.assertEqual(stdout, self.line(query, search.query_words(query), "all", [served(0)],
                                                   period=period))

    def test_a_query_that_names_no_period_searches_with_none_and_reports_null(self):
        recorder = self.recorder([served(0)])
        code, stdout, stderr = self.search("--read-period", query="main risks")
        self.assertEqual((code, stderr), (0, ""))
        self.assert_searched(self.last_call(recorder), query="main risks", period=None)
        self.assertEqual(stdout, self.line("main risks", ["main", "risks"], "all", [served(0)]))

    def test_read_period_is_asked_with_the_query_as_typed(self):
        recorder = self.recorder([served(0)])
        query = "  Late-2025 NEEDLE curbs?  "
        with mock.patch.object(search, "read_period", create=True, return_value="2025-late") as reader:
            code, stdout, stderr = self.search("--read-period", query=query)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(reader.call_count, 1)
        asked = reader.call_args
        self.assertEqual(len(asked.args) + len(asked.kwargs), 1)
        self.assertEqual(asked.args[0] if asked.args else asked.kwargs["text"], query)
        self.assert_searched(self.last_call(recorder), query=query, period="2025-late")
        self.assertEqual(json.loads(stdout)["options"]["period"], "2025-late")

    def test_without_the_flag_no_period_is_read_from_the_query(self):
        recorder = self.recorder([served(0)])
        code, stdout, stderr = self.search("--collapse", "exact", query="needle in the first quarter of 2024")
        self.assertEqual((code, stderr), (0, ""))
        self.assert_searched(self.last_call(recorder), collapse="exact", period=None)
        self.assertIsNone(json.loads(stdout)["options"]["period"])

    def test_read_period_with_period_exits_one_and_searches_nothing(self):
        """F38: `use --period or --read-period, not both` on stderr, exit 1."""
        recorder = self.recorder([served(0)])
        query = "needle in the first quarter of 2024"
        # Each alone is accepted, so that the refusal below is of the pair.
        self.assertEqual(self.search("--read-period", query=query)[0], 0)
        self.assertEqual(self.search("--period", "2024-Q1", query=query)[0], 0)
        self.assertEqual(len(recorder.calls), 2)
        for arguments in (("--read-period", "--period", "2024-Q1"), ("--period", "2024-Q1", "--read-period"),
                          ("--text", "--period", "2023", "--read-period")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments, query=query)
                self.assertEqual((code, stdout, stderr),
                                 (1, "", "use --period or --read-period, not both\n"))
        self.assertEqual(len(recorder.calls), 2)


class OptionsInTheLineTests(SearchOptionsTestCase):
    """CL12: when any of the flags is given the JSON line gains "options"."""

    def test_options_has_exactly_the_six_keys(self):
        self.recorder([served(0, repeats=REPEATS), served(1, similar=SIMILAR)])
        code, stdout, stderr = self.search("--collapse", "near")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        report = json.loads(stdout)
        self.assertEqual(list(report), ["items", "mode", "options", "query", "words"])
        self.assertEqual(set(report["options"]), OPTION_KEYS)
        self.assertEqual(report["options"], {"collapse": "near", "keep": "latest", "drop_names": False,
                                             "period": None, "depth": 100, "period_window": 50})
        self.assertIs(report["options"]["drop_names"], False)
        # The items are search_text's, with what collapsing added.
        self.assertEqual(report["items"], [served(0, repeats=REPEATS), served(1, similar=SIMILAR)])
        self.assertEqual(stdout, canonical_text(report) + "\n")

    def test_a_flag_given_with_its_default_value_still_adds_options(self):
        # "When any of these flags is given": the flag, whatever its value.
        self.recorder([served(0)])
        for arguments in (("--collapse", "none"), ("--keep", "latest"), ("--depth", "100"),
                          ("--period-window", "50")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(stdout, self.line("needle", ["needle"], "all", [served(0)]))

    def test_no_items_is_still_one_line_with_options(self):
        self.recorder([])
        self.assertEqual(self.search("--drop-names", "--depth", "12", query="absentword"),
                         (0, '{"items":[],"mode":"all","options":{"collapse":"none","depth":12,'
                             '"drop_names":true,"keep":"latest","period":null,"period_window":50},'
                             '"query":"absentword","words":["absentword"]}\n', ""))


class SearchErrorTests(SearchOptionsTestCase):
    """CL12: a ValueError is printed on stderr as its message, exit 1."""

    def test_a_value_error_of_the_search_is_its_message_on_stderr(self):
        for message in ("bad period: 2024-13", "unknown collapse: fuzzy", "anything search says"):
            for extra in ((), ("--text",)):
                with self.subTest(message=message, extra=extra):
                    recorder = self.recorder(error=ValueError(message))
                    code, stdout, stderr = self.search("--period", "2024-13", *extra)
                    self.assertEqual(len(recorder.calls), 1)
                    self.assertEqual((code, stdout, stderr), (1, "", message + "\n"))

    def test_a_bad_period_is_refused_by_the_real_search(self):
        # SE13: ValueError("bad period: <value>"), raised before any query.
        # F51: exactly the nine forms, so upper-case Q and no surrounding spaces.
        for period in ("Q5-2024", "2024-13", "last year", " 2024-Q1 ", "2024-q1"):
            for extra in ((), ("--text",), ("--collapse", "exact")):
                with self.subTest(period=period, extra=extra):
                    code, stdout, stderr = self.search("--period", period, *extra)
                    self.assertEqual((code, stdout, stderr), (1, "", f"bad period: {period}\n"))

    def test_a_value_outside_the_choices_exits_one(self):
        # First the command works, so that each refusal below is of the one bad value.
        self.assertEqual(self.search("--collapse", "exact", "--keep", "earliest")[0], 0)
        for arguments in (("--collapse", "fuzzy"), ("--collapse", "EXACT"), ("--collapse",),
                          ("--keep", "newest"), ("--keep", "first"), ("--keep",)):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")

    def test_depth_and_period_window_must_be_integers_of_one_or_more(self):
        """F39: anything else is a usage error, exit 1, and nothing is searched."""
        recorder = self.recorder([served(0)])
        # First the smallest values work, so that each refusal below is of the one bad value.
        self.assertEqual(self.search("--depth", "1", "--period-window", "1")[0], 0)
        for flag in ("--depth", "--period-window"):
            for bad in (("0",), ("-1",), ("x",), ("1.5",), ("",), ()):
                for extra in ((), ("--text",)):
                    arguments = (*extra, flag, *bad)
                    with self.subTest(arguments=arguments):
                        code, stdout, stderr = self.search(*arguments)
                        self.assertEqual((code, stdout), (1, ""))
                        self.assertNotEqual(stderr, "")
            with self.subTest(arguments=f"{flag}=-3"):
                code, stdout, stderr = self.search(f"{flag}=-3")
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")
        self.assertEqual(len(recorder.calls), 1)


class SearchTextRepeatsTests(SearchOptionsTestCase):
    """CL12: with --text, a line whose item has `repeats` ends with a tab and
    `same text in <n> filings, <first_filed> to <last_filed>`. F37: a line whose item has
    `similar` and no `repeats` ends with a tab and `similar text in <n> filings`. F67: for a
    count of one both say `1 filing`."""

    def test_a_repeated_text_says_in_how_many_filings_and_between_which_dates(self):
        other = {"filings": 2, "first_filed": "2025-08-10", "last_filed": "2026-02-10", "same_as_previous": False}
        one = {"filings": 1, "first_filed": "2024-05-01", "last_filed": "2024-05-01"}
        self.recorder([served(0, repeats=REPEATS), served(1, "alpha  beta\njoint"),
                       served(2, repeats=other, similar=SIMILAR), served(3, similar=SIMILAR),
                       served(4, similar=one),
                       served(5, repeats={**one, "same_as_previous": False}),
                       served(6, repeats={**one, "same_as_previous": False}, similar=one)])
        code, stdout, stderr = self.search("--text", "--collapse", "near")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, "".join([
            f"1\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/0@0-11\tneedle here"
            "\tsame text in 7 filings, 2022-03-18 to 2026-02-25\n",
            # An item without repeats is the line of CL10, with no tab after the text.
            f"2\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/1@0-17\talpha beta joint\n",
            # With both, the line ends as CL12 says: with the repeats.
            f"3\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/2@0-11\tneedle here"
            "\tsame text in 2 filings, 2025-08-10 to 2026-02-10\n",
            # F37: `similar` and no `repeats`.
            f"4\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/3@0-11\tneedle here\tsimilar text in 3 filings\n",
            # F67: a count of one is `1 filing`, in both suffixes.
            f"5\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/4@0-11\tneedle here\tsimilar text in 1 filing\n",
            f"6\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/5@0-11\tneedle here"
            "\tsame text in 1 filing, 2024-05-01 to 2024-05-01\n",
            f"7\tNVDA\t10-K\t2026-02-25\tS-{NVDA_K}/6@0-11\tneedle here"
            "\tsame text in 1 filing, 2024-05-01 to 2024-05-01\n",
        ]))

    def test_text_output_has_no_options_and_no_results_is_unchanged(self):
        self.recorder([])
        self.assertEqual(self.search("--text", "--collapse", "exact", "--drop-names"), (0, "no results\n", ""))


class RealSearchOptionsTests(SearchOptionsTestCase):
    """End to end on a store row-built with today's columns: only what needs no new table."""

    def items_of(self, *arguments, query="needle"):
        code, stdout, stderr = self.search(*arguments, query=query)
        self.assertEqual((code, stderr), (0, ""))
        return json.loads(stdout)

    def test_flags_that_ask_for_nothing_new_give_todays_items_and_the_options(self):
        today = self.items_of("--k", "3")
        self.assertEqual(list(today), ["items", "mode", "query", "words"])
        self.assertEqual([item["handle"] for item in today["items"]], NEEDLE_HANDLES[:3])
        cases = (
            # B8 step 3: with no period and no collapsing the candidates are today's first k,
            # so a depth under k cuts nothing.
            (("--depth", "1"), {"depth": 1}),
            (("--period-window", "1"), {"period_window": 1}),
            (("--keep", "earliest"), {"keep": "earliest"}),
            (("--collapse", "none"), {}),
            # B4: with no tickers there are no name words.
            (("--drop-names",), {"drop_names": True}),
            # SE11: no year, no period.
            (("--read-period",), {}),
        )
        for arguments, changed in cases:
            with self.subTest(arguments=arguments):
                report = self.items_of("--k", "3", *arguments)
                self.assertEqual(report, {**today, "options": {**PLAIN, **changed}})

    def test_drop_names_searches_without_the_name_words_and_says_so(self):
        """F36, end to end. No passage holds "nvda", so the all-word search finds nothing
        until the name word is dropped; then `words` is what was searched."""
        kept = self.items_of("--tickers", "NVDA", "--collapse", "none", query="NVDA needle")
        self.assertEqual((kept["words"], kept["items"]), (["nvda", "needle"], []))
        dropped = self.items_of("--tickers", "NVDA", "--drop-names", query="NVDA needle")
        self.assertEqual(dropped["words"], ["needle"])
        self.assertEqual([item["handle"] for item in dropped["items"]], NEEDLE_HANDLES[1:])
        self.assertEqual(dropped["options"], {**PLAIN, "drop_names": True})
        self.assertEqual(dropped["query"], "NVDA needle")

    def test_a_period_that_no_filing_matches_changes_nothing(self):
        # SE13: an empty preferred set changes nothing. Every filing here is filed in 2026;
        # the year 2031 prefers filings filed from 2031-01-01 to 2032-03-31 (SE12).
        today = self.items_of("--k", "4", "--mode", "any", query="needle alpha")
        report = self.items_of("--k", "4", "--mode", "any", "--period", "2031", query="needle alpha")
        self.assertEqual(report, {**today, "options": {**PLAIN, "period": "2031"}})
        self.assertEqual(len(report["items"]), 4)

    def test_text_lines_without_repeats_are_those_of_today(self):
        today = self.search("--text", "--k", "4")
        self.assertEqual(today[1].count("\n"), 4)
        self.assertEqual(self.search("--text", "--k", "4", "--depth", "2", "--keep", "earliest"), today)

    def test_the_store_is_not_changed(self):
        before = self.store_path.read_bytes()
        self.assertEqual(self.search("--drop-names", "--read-period", "--depth", "5")[0], 0)
        self.assertEqual(self.search("--period", "2031", "--text")[0], 0)
        self.assertEqual(self.store_path.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["store.sqlite"])


AUDIT_KEYS = {"when", "commit", "store_sha256", "questions_sha256", "cases_sha256", "gold_sha256",
              "scorer_version", "mode", "ks", "total", "cases", "gold", "out"}
QUESTIONS = [{"id": "Q001", "category": "risk", "period": "latest", "companies": ["AAA"],
              "question": "What tariff risks does AAA flag?"}]
GOLD = [{"id": "G1", "question": "Where is nickel hedges discussed?", "tickers": ["AAA"],
         "gold": [{"accession": "0000000001-25-000002", "block": 1, "start": 50, "end": 60}],
         "style": "lexical", "topic": "hedging", "passage_id": "P01", "expected": "answer"}]


def measure(hits, of):
    return {"hits": hits, "of": of, "rate": hits / of, "passages": of}


def variant_result(name, hits):
    """One entry of scorer.run's result["variants"] (SC13), told apart by its hit counts."""
    return {
        "options": {"made for": name},
        "gold": {"rows": [{"id": "G1", "variant": name}],
                 "entries": {"5": measure(hits, 9), "10": measure(hits + 1, 9)},
                 "by_style": {"lexical": {"5": measure(hits, 5), "10": measure(hits, 5)},
                              "paraphrase": {"5": measure(hits - 1, 4), "10": measure(hits, 4)}},
                 "by_topic": {"hedging": {"5": measure(hits, 9), "10": measure(hits + 1, 9)}}},
        "repetition": {"style": "paraphrase", "k": 5, "lists": 4, "with_repeat": hits, "with_near": hits + 1,
                       "mean_distinct": 4.5},
        "period": {"lexical": {"of": 2, "gold": {"5": {"hits": hits, "of": 2, "rate": hits / 2}},
                               "primary_filing": {"5": {"hits": 1, "of": 2, "rate": 0.5}}}},
    }


class RunRecorder:
    """Stands in for scorer.run, with the arguments of SC13 and SC14. It returns a result of
    today's shape, and with variants the "variants" entry of SC13."""

    def __init__(self, error=None):
        self.error = error
        self.calls = []
        self.results = []

    def __call__(self, store_path, questions_path, cases_path=None, gold_path=None, aliases_path=None,
                 ks=(5, 10), variants=None, index_path=None, embedder=None, **unknown):
        given = dict(locals())
        del given["self"]
        self.calls.append(given)
        if self.error is not None:
            raise self.error
        result = {
            "scorer_version": 1, "mode": "any", "ks": list(ks),
            "store_sha256": "a" * 64, "questions_sha256": "b" * 64,
            "cases_sha256": None, "gold_sha256": "c" * 64 if gold_path is not None else None,
            "questions": [], "summary": {"total": {"questions": 0, "scored": 0, "skipped": {}}},
            "cases": None,
            "gold": None if gold_path is None else {
                "rows": [], "entries": {"5": measure(7, 9), "10": measure(8, 9)},
                "by_style": {"lexical": {"5": measure(4, 5)}}, "by_topic": {}, "gold_no_answer": 0},
        }
        if variants is not None:
            result["variants"] = {name: variant_result(name, hits)
                                  for hits, name in enumerate(variants, start=2)}
        self.results.append(json.loads(canonical_text(result)))
        return result


class ScoreVariantsTests(unittest.TestCase):
    """CL13."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = scorer_store(self.folder)
        self.questions = self.write("questions.json", QUESTIONS)
        self.gold = self.write("gold.json", GOLD)
        self.out = self.folder / "score.json"
        self.audit = self.folder / "audit" / "evaluation" / "retrieval_runs.jsonl"

    def write(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def score(self, *arguments):
        return invoke(["score", "--store", str(self.store_path), "--questions", str(self.questions),
                       "--out", str(self.out), *arguments])

    def recorder(self, error=None):
        recorder = RunRecorder(error)
        patch = mock.patch.object(scorer, "run", recorder)
        patch.start()
        self.addCleanup(patch.stop)
        return recorder

    def one_call(self, recorder):
        self.assertEqual(len(recorder.calls), 1)
        given = recorder.calls[0]
        self.assertEqual(given["unknown"], {}, "an argument scorer.run does not have")
        return given

    def assert_nothing_written(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(self.audit.exists())
        self.assertFalse((self.folder / "audit").exists())

    def test_without_the_flag_run_gets_no_variants_and_the_audit_object_is_todays(self):
        """DELIBERATE PIN: without --variants the scorer is asked for none and the audit
        object has today's thirteen keys. It passes today."""
        recorder = self.recorder()
        code, stdout, stderr = self.score("--gold", str(self.gold), "--k", "5", "10")
        self.assertEqual((code, stderr), (0, ""))
        given = self.one_call(recorder)
        self.assertIsNone(given["variants"])
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS)
        # Each value is still the run's.
        self.assertEqual({key: audit[key] for key in AUDIT_KEYS - {"when", "commit"}}, {
            "store_sha256": "a" * 64, "questions_sha256": "b" * 64, "cases_sha256": None,
            "gold_sha256": "c" * 64, "scorer_version": 1, "mode": "any", "ks": [5, 10],
            "total": {"questions": 0, "scored": 0, "skipped": {}}, "cases": None,
            "gold": {"5": measure(7, 9), "10": measure(8, 9)}, "out": str(self.out)})
        self.assertNotIn("variants", self.out.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8")), recorder.results[0])

    def test_the_names_are_passed_to_run_in_the_order_typed(self):
        recorder = self.recorder()
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "keyword+", "collapse-near",
                                          "keyword", "--k", "1", "3")
        self.assertEqual((code, stderr), (0, ""))
        given = self.one_call(recorder)
        self.assertEqual(list(given["variants"]), ["keyword+", "collapse-near", "keyword"])
        # The other arguments reach run as before.
        self.assertEqual((Path(given["store_path"]), Path(given["questions_path"]), Path(given["gold_path"])),
                         (self.store_path, self.questions, self.gold))
        self.assertEqual((given["cases_path"], given["aliases_path"], list(given["ks"])), (None, None, [1, 3]))

    def test_one_name_is_a_list_of_one(self):
        recorder = self.recorder()
        code, stdout, stderr = self.score("--variants", "keyword", "--gold", str(self.gold))
        self.assertEqual((code, stderr), (0, ""))
        given = self.one_call(recorder)
        self.assertNotIsInstance(given["variants"], str)
        self.assertEqual(list(given["variants"]), ["keyword"])
        # The name is passed on as typed: it is run that knows the names.
        self.assertEqual(set(json.loads(stdout)["variants"]), {"keyword"})

    def test_the_audit_object_gains_each_variants_by_style_repetition_and_period(self):
        self.recorder()
        # The log already has a line: the new one is appended after it.
        self.audit.parent.mkdir(parents=True)
        self.audit.write_bytes(b'{"an":"earlier run"}\n')
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "keyword", "keyword+near",
                                          "--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        audit = json.loads(stdout)
        self.assertEqual(set(audit), AUDIT_KEYS | {"variants"})
        keyword, near = variant_result("keyword", 2), variant_result("keyword+near", 3)
        self.assertEqual(audit["variants"], {
            "keyword": {"by_style": keyword["gold"]["by_style"], "repetition": keyword["repetition"],
                        "period": keyword["period"]},
            "keyword+near": {"by_style": near["gold"]["by_style"], "repetition": near["repetition"],
                             "period": near["period"]},
        })
        for name in ("keyword", "keyword+near"):
            self.assertEqual(set(audit["variants"][name]), {"by_style", "repetition", "period"})
        # The rest of the audit object is as before: its gold is the run's own entries map.
        self.assertEqual(audit["gold"], {"5": measure(7, 9), "10": measure(8, 9)})
        self.assertEqual((audit["store_sha256"], audit["gold_sha256"], audit["ks"], audit["out"]),
                         ("a" * 64, "c" * 64, [5, 10], str(self.out)))
        # The line printed is canonical and is the line appended.
        self.assertEqual(stdout, canonical_text(audit) + "\n")
        self.assertEqual(self.audit.read_bytes(), b'{"an":"earlier run"}\n' + stdout.encode("utf-8"))

    def test_the_result_file_holds_the_whole_variants_result(self):
        recorder = self.recorder()
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "keyword", "period")
        self.assertEqual((code, stderr), (0, ""))
        written = json.loads(self.out.read_text(encoding="utf-8"))
        # The whole of what run returned: today's keys and `variants`.
        self.assertEqual(written, recorder.results[0])
        self.assertLess({"questions", "summary", "gold", "store_sha256", "variants"}, set(written))
        self.assertEqual(written["variants"], {"keyword": variant_result("keyword", 2),
                                               "period": variant_result("period", 3)})
        self.assertEqual(self.out.read_bytes(), (canonical_text(written) + "\n").encode("utf-8"))
        # Rows, options and by_topic are in the file only.
        self.assertNotIn("by_topic", stdout)
        self.assertNotIn("made for", stdout)
        self.assertNotIn('"rows"', stdout)

    def test_a_value_error_goes_to_stderr_and_nothing_is_written(self):
        for message in ("unknown variant: bogus", "variants need a gold file", "variant needs an index"):
            with self.subTest(message=message):
                recorder = self.recorder(ValueError(message))
                code, stdout, stderr = self.score("--variants", "bogus", "--audit", str(self.audit))
                self.assertEqual(len(recorder.calls), 1)
                self.assertEqual((code, stdout, stderr), (1, "", message + "\n"))
                self.assert_nothing_written()

    def test_a_value_error_leaves_an_earlier_result_and_the_log_as_they_were(self):
        """CL13: nothing is written, so nothing that was there is changed or removed."""
        self.out.write_bytes(b'{"an":"earlier result"}\n')
        self.audit.parent.mkdir(parents=True)
        self.audit.write_bytes(b'{"an":"earlier run"}\n')
        self.recorder(ValueError("unknown variant: bogus"))
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "bogus", "--audit", str(self.audit))
        self.assertEqual((code, stdout, stderr), (1, "", "unknown variant: bogus\n"))
        self.assertEqual(self.out.read_bytes(), b'{"an":"earlier result"}\n')
        self.assertEqual(self.audit.read_bytes(), b'{"an":"earlier run"}\n')
        self.assertEqual(sorted(path.name for path in self.audit.parent.iterdir()), [self.audit.name])

    def test_variants_with_no_name_is_a_usage_error(self):
        """F40: exit 1, the scorer is not run and nothing is written."""
        recorder = self.recorder()
        # First the flag works with a name, so that each refusal below is of the missing name.
        self.assertEqual(self.score("--gold", str(self.gold), "--variants", "keyword")[0], 0)
        self.assertEqual(len(recorder.calls), 1)
        self.out.unlink()
        for arguments in (("--gold", str(self.gold), "--variants"),
                          ("--variants", "--gold", str(self.gold)),
                          ("--gold", str(self.gold), "--audit", str(self.audit), "--variants")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.score(*arguments)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")
                self.assertEqual(len(recorder.calls), 1)
                self.assert_nothing_written()

    def test_the_real_scorer_reports_an_unknown_name_before_a_missing_gold_file(self):
        """F40 (F28): both faults at once."""
        code, stdout, stderr = self.score("--variants", "keyword", "bogus-name", "--audit", str(self.audit))
        self.assertEqual((code, stdout, stderr), (1, "", "unknown variant: bogus-name\n"))
        self.assert_nothing_written()

    def test_a_name_typed_twice_is_one_variant_in_the_result_and_the_audit_line(self):
        """F40 (F27), with the real scorer: a repeated name is scored once."""
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "keyword", "keyword",
                                          "--audit", str(self.audit))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(list(json.loads(stdout)["variants"]), ["keyword"])
        self.assertEqual(list(json.loads(self.out.read_text(encoding="utf-8"))["variants"]), ["keyword"])
        self.assertEqual(self.audit.read_bytes(), stdout.encode("utf-8"))

    def test_the_real_scorer_refuses_an_unknown_name(self):
        # SC13: ValueError("unknown variant: <name>").
        code, stdout, stderr = self.score("--gold", str(self.gold), "--variants", "keyword", "bogus-name",
                                          "--audit", str(self.audit))
        self.assertEqual((code, stdout, stderr), (1, "", "unknown variant: bogus-name\n"))
        self.assert_nothing_written()

    def test_the_real_scorer_refuses_variants_without_a_gold_file(self):
        # SC13: ValueError("variants need a gold file").
        code, stdout, stderr = self.score("--variants", "keyword", "--audit", str(self.audit))
        self.assertEqual((code, stdout, stderr), (1, "", "variants need a gold file\n"))
        self.assert_nothing_written()


if __name__ == "__main__":
    unittest.main()
