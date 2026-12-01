"""The ledger's part of design sections 10.1 and 10.4: everything `admit` stores from a call
is bounded, whatever its shape. The tool name, the number, order and length of the argument
keys, long and unprintable numbers, nested values, lone surrogates and the cap of 6,000 code
points on the stored arguments are new here; the bounds of 9.9 (200 code points for a string,
20 items for a list) are pinned again beside them.

Only the interface of section 3.7 is used, and the bytes of the ledger's files: no table
or column is named. A test marked
DELIBERATE PIN passes before 10.1 is built; every other test fails until it is."""

import copy
import json
import math
import re
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa.tools import Scope  # noqa: E402


ELLIPSIS = "…"
REPLACEMENT = "\ufffd"
HIGH, LOW = "\ud800", "\udfff"
# 10.4: "one stored call is at most 64 code points of tool name and 6,000 of arguments".
NAME_BOUND = 64
ARGUMENT_BOUND = 6_000
# One code point each; two and four bytes in UTF-8, one and two units in UTF-16.
ACCENT, ASTRAL = "é", "😀"


def canonical_text(value):
    # Written out here rather than through filingqa.canonical, so the test does not share
    # the code under test.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def stored_size(entry):
    """The model-typed text one entry holds, as review 09 measured it: the tool name and the
    JSON text of the stored arguments, in code points."""
    return len(entry["tool"]) + len(canonical_text(entry["arguments"]))


def sized(target, filler="v"):
    """Arguments inside every bound of 10.1 (four short keys, lists of at most 20, strings
    of at most 200) whose canonical JSON is exactly `target` code points. `filler` is the
    character the long strings are made of; a control character is one code point as stored
    and six in the JSON text."""
    arguments = {"a": [], "b": [], "c": "", "d": ""}
    for name, item in (("a", filler * 200), ("b", "x" * 200)):
        while len(arguments[name]) < 20:
            arguments[name].append(item)
            if len(canonical_text(arguments)) > target:
                arguments[name].pop()
                break
    short = target - len(canonical_text(arguments))
    if not 0 <= short <= 400:
        raise ValueError(f"no arguments of this shape serialise to {target}")
    arguments["c"], arguments["d"] = "x" * min(short, 200), "x" * max(0, short - 200)
    if len(canonical_text(arguments)) != target:
        raise ValueError(f"built {len(canonical_text(arguments))}, wanted {target}")
    return arguments


def holds_text(directory, text):
    """Whether any file beside the ledger (journals included) holds the text, in any of the
    encodings SQLite stores text in."""
    for file in Path(directory).iterdir():
        data = file.read_bytes()
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            if text.encode(encoding) in data:
                return True
    return False


# A lone surrogate written out as a JSON escape, in either case.
ESCAPED_SURROGATE = re.compile(rb"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")


def holds_escaped_surrogate(directory):
    """Whether any file beside the ledger holds a lone surrogate spelt as a `\\uD800` escape,
    in UTF-8 or (the zero bytes taken out) in UTF-16."""
    for file in Path(directory).iterdir():
        data = file.read_bytes()
        if ESCAPED_SURROGATE.search(data) or ESCAPED_SURROGATE.search(data.replace(b"\0", b"")):
            return True
    return False


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "ledger.sqlite"
        self.ledger = ledger_module.Ledger(self.path)
        self.scope = Scope(tickers=("NVDA", "AMD"), forms=("10-K", "10-Q"))
        self.t0 = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
        self.ledger.open_question("q-1", "key-1", self.scope, 4000, 40_000_000, 60, self.t0)

    def entry(self, tool, arguments, ledger=None):
        """Admit one call and return the entry it left, as `entries` shows it."""
        call_id, allowance = self.ledger.admit("key-1", tool, arguments, self.t0)
        self.assertIsInstance(call_id, str)
        self.assertEqual(allowance, 6000)
        entries = (self.ledger if ledger is None else ledger).entries("q-1")
        self.assertEqual(entries[-1]["call_id"], call_id)
        return entries[-1]

    def stored(self, arguments):
        return self.entry("get_facts", arguments)["arguments"]

    def assert_refused(self, reason, operation, *args):
        with self.assertRaises(ledger_module.Refused) as caught:
            operation(*args)
        self.assertEqual(caught.exception.reason, reason)

    def assert_not_on_file(self, *marks):
        for mark in marks:
            self.assertFalse(holds_text(self.temporary.name, mark), mark)

    def assert_no_surrogate_on_file(self):
        # 10.1 says *stored* as U+FFFD: a ledger that kept the surrogate as an escape and
        # replaced it when read would still hold what cannot be written as UTF-8.
        self.assertFalse(
            holds_escaped_surrogate(self.temporary.name),
            "the ledger file holds a lone surrogate as a JSON escape",
        )


class ToolNameTests(LedgerCase):
    """10.1: the tool name is stored as its first 64 code points."""

    def test_a_tool_name_of_up_to_64_code_points_is_stored_whole(self):
        # DELIBERATE PIN: the near side of the bound. 64 accented letters are 128 bytes and
        # 64 astral characters are 128 UTF-16 units: neither is longer than 64 code points.
        names = {
            "ordinary": "get_facts",
            "63": "t" * 63,
            "64 ascii": "t" * 64,
            "64 accented": ACCENT * 64,
            "64 astral": ASTRAL * 64,
            "not a real tool": "no_such_tool",
            # 10.4: the name given to `admit` is a string; an empty one is stored empty.
            "empty": "",
        }
        for name, tool in names.items():
            with self.subTest(name):
                self.assertLessEqual(len(tool), 64)
                self.assertEqual(self.entry(tool, {"n": 1})["tool"], tool)

    def test_a_tool_name_over_64_code_points_is_stored_as_its_first_64(self):
        mixed = ACCENT * 63 + ASTRAL + "TAILMARK" + "x" * 28
        self.assertEqual(len(mixed), 100)
        names = {
            "65 ascii": "t" * 64 + "Z",
            "65 accented": ACCENT * 64 + "Z",
            "65 astral": ASTRAL * 65,
            "100 mixed": mixed,
            "100,000": "T" * 100_000,
            "64 and an ellipsis": "t" * 64 + ELLIPSIS,
        }
        for name, tool in names.items():
            with self.subTest(name):
                self.assertGreater(len(tool), 64)
                entry = self.entry(tool, {"n": 1})
                # The first 64 and nothing after them: no ellipsis is added to a tool name.
                self.assertEqual(entry["tool"], tool[:64])
                self.assertEqual(len(entry["tool"]), 64)
                self.assertEqual(entry["arguments"], {"n": 1})

    def test_the_cut_tool_name_is_what_the_file_holds_and_a_reopened_ledger_shows(self):
        tool = "search_text_" + "x" * 52 + "CUTTOOLMARK" + "y" * 5_000
        entry = self.entry(tool, {})
        self.assertEqual(entry["tool"], "search_text_" + "x" * 52)
        reopened = ledger_module.Ledger(self.path)
        self.assertEqual(reopened.entries("q-1")[0]["tool"], "search_text_" + "x" * 52)
        # Cut before it was stored, not when read back.
        self.assert_not_on_file("CUTTOOLMARK", "y" * 65)


class NotAnObjectTests(LedgerCase):
    """10.1: the arguments, if not an object, are stored as {}."""

    def test_arguments_that_are_not_an_object_are_stored_as_an_empty_object(self):
        cases = {
            "a list": ["NVDA", "revenue"],
            "an empty list": [],
            "a list of pairs": [["metric", "revenue"]],
            "a list holding an object": [{"metric": "revenue"}],
            "a string": "revenue",
            "a long string": "NOTOBJECTMARK" + "x" * 100_000,
            "JSON text of an object": '{"metric":"revenue"}',
            "an integer": 7,
            "a decimal": 0.5,
            "true": True,
            "false": False,
            "null": None,
        }
        for count, (name, arguments) in enumerate(cases.items(), start=1):
            with self.subTest(name):
                given = copy.deepcopy(arguments)
                entry = self.entry("get_facts", given)
                self.assertEqual(entry["arguments"], {})
                self.assertIsInstance(entry["arguments"], dict)
                self.assertEqual(entry["tool"], "get_facts")
                self.assertEqual(given, arguments)
                # The call took its slot as any other does.
                self.assertEqual(len(self.ledger.entries("q-1")), count)
        self.assertEqual(
            [entry["arguments"] for entry in ledger_module.Ledger(self.path).entries("q-1")],
            [{}] * len(cases),
        )
        self.assert_not_on_file("NOTOBJECTMARK")


class KeyTests(LedgerCase):
    """10.1: at most 20 keys are kept, the first 20 in sorted order; a key longer than 64 code
    points is stored as its first 64 followed by an ellipsis; of two keys that become equal
    the later one is dropped.

    10.4 gives the order of the steps: lone surrogates are replaced first; the keys are then
    sorted by code point; long keys are cut; of keys that are then equal the first in that
    order is kept; then the first 20 are kept."""

    @staticmethod
    def numbered(count, order):
        """`count` keys k00, k01, …, each with its number as its value, inserted in `order`."""
        return {f"k{number:02d}": number for number in order(range(count))}

    def test_up_to_20_keys_are_all_kept(self):
        # DELIBERATE PIN: the near side of the bound on keys.
        for count in (1, 19, 20):
            for order in (list, lambda numbers: list(reversed(numbers))):
                with self.subTest(keys=count, reversed=order is not list):
                    arguments = self.numbered(count, order)
                    self.assertEqual(len(arguments), count)
                    self.assertEqual(
                        self.stored(arguments), {f"k{n:02d}": n for n in range(count)},
                    )

    def test_over_20_keys_keeps_the_first_20_in_sorted_order(self):
        def interleaved(numbers):
            numbers = list(numbers)
            return numbers[1::2] + numbers[0::2]

        orders = {
            "sorted": list,
            # Reversed, the first 20 given are k20 down to k01 (of 21): not the first 20 sorted.
            "reversed": lambda numbers: list(reversed(numbers)),
            "interleaved": interleaved,
        }
        for count in (21, 25, 500):
            for name, order in orders.items():
                with self.subTest(keys=count, given=name):
                    width = len(str(count - 1))
                    arguments = {f"k{n:0{width}d}": n for n in order(range(count))}
                    self.assertEqual(len(arguments), count)
                    stored = self.stored(arguments)
                    self.assertEqual(stored, {f"k{n:0{width}d}": n for n in range(20)})
                    # Nothing stands in for the keys left out.
                    self.assertEqual(len(stored), 20)
                    self.assertNotIn(ELLIPSIS, stored)

    def test_the_keys_left_out_are_not_on_file(self):
        arguments = {f"k{n:02d}": f"value-{n:02d}" for n in reversed(range(25))}
        arguments["zCUTKEYMARK"] = "CUTKEYVALUEMARK"
        stored = self.stored(arguments)
        self.assertEqual(stored, {f"k{n:02d}": f"value-{n:02d}" for n in range(20)})
        self.assert_not_on_file("CUTKEYMARK", "CUTKEYVALUEMARK", "k20", "value-24")

    def test_a_key_of_up_to_64_code_points_is_stored_whole(self):
        # DELIBERATE PIN: the near side of the bound on a key's length.
        keys = {
            "63": "k" * 63,
            "64 ascii": "k" * 64,
            "64 accented": ACCENT * 64,
            "64 astral": ASTRAL * 64,
            "63 and an ellipsis": "k" * 63 + ELLIPSIS,
        }
        for name, key in keys.items():
            with self.subTest(name):
                self.assertLessEqual(len(key), 64)
                self.assertEqual(self.stored({key: 1, "metric": "revenue"}),
                                 {key: 1, "metric": "revenue"})

    def test_a_key_over_64_code_points_is_stored_as_its_first_64_and_an_ellipsis(self):
        keys = {
            "65 ascii": "k" * 64 + "Z",
            "65 accented": ACCENT * 64 + "Z",
            "65 astral": ASTRAL * 65,
            "65, astral last kept": "k" * 63 + ASTRAL + "Z",
            "100,000": "K" * 100_000,
            "64 and an ellipsis and more": "k" * 64 + ELLIPSIS + "Z",
            "201": "k" * 201,
        }
        for name, key in keys.items():
            with self.subTest(name):
                self.assertGreater(len(key), 64)
                stored = self.stored({key: 1, "metric": "revenue"})
                self.assertEqual(stored, {key[:64] + ELLIPSIS: 1, "metric": "revenue"})
                cut = next(k for k in stored if k != "metric")
                # 64 code points and exactly one more character, which is U+2026: a key is
                # not cut at 200 as a string value is.
                self.assertEqual(len(cut), 65)
                self.assertEqual(cut[64], "…")

    def test_the_value_under_a_cut_key_is_bounded_like_any_other(self):
        key = "k" * 64 + "CUTLONGKEYMARK"
        stored = self.stored({
            key: "v" * 200 + "CUTVALUEMARK",
            "a" * 70: [f"T{n}" for n in range(25)],
            "b" * 70: {"deep": "NESTEDMARK"},
        })
        self.assertEqual(stored, {
            "k" * 64 + ELLIPSIS: "v" * 200 + ELLIPSIS,
            "a" * 64 + ELLIPSIS: [f"T{n}" for n in range(20)],
            "b" * 64 + ELLIPSIS: ELLIPSIS,
        })
        self.assert_not_on_file("CUTLONGKEYMARK", "CUTVALUEMARK", "NESTEDMARK", "T20")

    def test_keys_are_sorted_by_code_point(self):
        # 21 keys each time, so the one left out shows the order. The values name the keys.
        cases = {
            # A capital sorts before every small letter: without regard to case `Zz` would
            # be last and left out.
            "capitals first": (
                [f"a{n:02d}" for n in range(20)] + ["Zz"],
                ["Zz"] + [f"a{n:02d}" for n in range(19)],
            ),
            # An accented letter sorts after all of ASCII: in a dictionary's order `é0`
            # would come before the f's and be kept.
            "accents after ASCII": (
                ["é0"] + [f"f{n:02d}" for n in range(20)],
                [f"f{n:02d}" for n in range(20)],
            ),
            # U+FF21 sorts before U+1F600 by code point and after it by UTF-16 unit.
            "code points, not UTF-16 units": (
                [ASTRAL, "Ａ"] + [f"a{n:02d}" for n in range(19)],
                [f"a{n:02d}" for n in range(19)] + ["Ａ"],
            ),
            "digits, capitals, small letters": (
                ["b", "B", "1", "a", "A", "0"] + [f"z{n:02d}" for n in range(15)],
                ["0", "1", "A", "B", "a", "b"] + [f"z{n:02d}" for n in range(14)],
            ),
        }
        for name, (given, kept) in cases.items():
            for order in ("as listed", "reversed"):
                with self.subTest(name, given=order):
                    keys = given if order == "as listed" else list(reversed(given))
                    self.assertEqual(len(set(keys)), 21)
                    self.assertEqual(kept, sorted(given)[:20])
                    self.assertEqual(
                        self.stored({key: f"value of {key}" for key in keys}),
                        {key: f"value of {key}" for key in kept},
                    )

    def test_of_equal_keys_the_first_as_sorted_is_kept_however_they_were_given(self):
        # 10.4: the keys are sorted before they are cut, so the one kept is the first of
        # the whole keys by code point, not the first given and not the last.
        stem = "K" * 64
        orders = {
            "given last": [stem + "c", stem + "b", stem + "a"],
            "given in the middle": [stem + "b", stem + "a", stem + "c"],
            "given first": [stem + "a", stem + "c", stem + "b"],
        }
        for name, keys in orders.items():
            with self.subTest(name):
                arguments = {key: f"value of …{key[-1]}" for key in keys}
                arguments["metric"] = "revenue"
                self.assertEqual(self.stored(arguments),
                                 {stem + ELLIPSIS: "value of …a", "metric": "revenue"})
        # A key that is already the cut form sorts after the letters: it loses to `…a`
        # although it is given first and is the very key that is stored.
        self.assertEqual(
            self.stored({stem + ELLIPSIS: "the cut form itself", stem + "a": "the first sorted"}),
            {stem + ELLIPSIS: "the first sorted"},
        )
        # The order is that of the whole keys: these differ only after their first 64.
        self.assertEqual(
            self.stored({stem + "z" + "a" * 500: 2, stem + "y" + "z" * 500: 1}),
            {stem + ELLIPSIS: 1},
        )

    def test_the_first_20_are_counted_after_equal_keys_are_dropped(self):
        # Five long keys that become one sort first; with 24 more there are 25 keys left
        # after the drop, and 20 of those are kept: the one cut key and k00 to k18. Counting
        # 20 first would keep 16.
        arguments = {f"k{n:02d}": n for n in reversed(range(24))}
        arguments.update({"A" * 64 + f"{n}": f"long {n}" for n in reversed(range(5))})
        self.assertEqual(len(arguments), 29)
        expected = {"A" * 64 + ELLIPSIS: "long 0", **{f"k{n:02d}": n for n in range(19)}}
        stored = self.stored(arguments)
        self.assertEqual(stored, expected)
        self.assertEqual(len(stored), 20)

    def test_keys_made_equal_only_by_replacing_a_surrogate_are_one_key(self):
        # 10.4: lone surrogates are replaced first, so these keys are equal before anything
        # else is done. The values are the same: which of keys that are equal from the start
        # is "first" is not settled.
        self.assertEqual(
            self.stored({HIGH: 1, LOW: 1, REPLACEMENT: 1, "metric": "revenue"}),
            {REPLACEMENT: 1, "metric": "revenue"},
        )
        self.assertEqual(
            self.stored({f"x{HIGH}y": "same", f"x{REPLACEMENT}y": "same", f"x{LOW}y": "same"}),
            {f"x{REPLACEMENT}y": "same"},
        )
        # They count as one key towards the 20.
        arguments = {f"k{n:02d}": n for n in range(19)}
        arguments.update({f"s{HIGH}": "s", f"s{LOW}": "s", f"s\udc00": "s"})
        self.assertEqual(
            self.stored(arguments),
            {**{f"k{n:02d}": n for n in range(19)}, f"s{REPLACEMENT}": "s"},
        )

    def test_keys_are_sorted_after_their_surrogates_are_replaced(self):
        # U+D800 sorts before U+E000, and U+FFFD, which replaces it, sorts after: with 19
        # other keys, the replaced key is the 21st and is left out. Sorted as given, it
        # would be the 20th and U+E000 would be left out.
        private = "\ue000"
        arguments = {HIGH: "was a surrogate", private: "private use"}
        arguments.update({f"k{n:02d}": n for n in range(19)})
        self.assertEqual(
            self.stored(arguments),
            {**{f"k{n:02d}": n for n in range(19)}, private: "private use"},
        )

    def test_of_keys_that_become_equal_only_the_first_is_kept(self):
        stem = "K" * 64
        two = {stem + "a": "first", stem + "b": "second"}
        self.assertEqual(list(two), sorted(two))
        self.assertEqual(self.stored(two), {stem + ELLIPSIS: "first"})

        # A key that is already 64 code points and an ellipsis is itself longer than 64, and
        # is stored as itself; it sorts after the letters and is the later one here.
        three = {stem + "a": 1, stem + "b": 2, stem + ELLIPSIS: 3, "metric": "revenue"}
        self.assertEqual(list(three), sorted(three))
        self.assertEqual(self.stored(three), {stem + ELLIPSIS: 1, "metric": "revenue"})

        # Many keys, one stored key: 100,000 code points each, differing only at the end.
        many = {"M" * 99_990 + f"{n:010d}": n for n in range(12)}
        self.assertEqual(list(many), sorted(many))
        self.assertEqual(self.stored(many), {"M" * 64 + ELLIPSIS: 0})

    def test_keys_that_differ_within_their_first_64_stay_apart(self):
        # The other side of the rule above: only keys that become equal collide.
        arguments = {"k" * 63 + "a" + "x" * 50: 1, "k" * 63 + "b" + "x" * 50: 2, "k" * 64: 3}
        self.assertEqual(self.stored(arguments), {
            "k" * 63 + "a" + ELLIPSIS: 1, "k" * 63 + "b" + ELLIPSIS: 2, "k" * 64: 3,
        })


class NumberTests(LedgerCase):
    """10.1: a number, true, false or null is stored as it is, except that an integer or
    decimal whose text is longer than 40 characters is stored as the string of its first 40
    followed by an ellipsis."""

    def test_numbers_of_up_to_40_characters_true_false_and_null_are_stored_as_they_are(self):
        # DELIBERATE PIN: the near side of the bound. The sign is part of a number's text.
        forty_digits = 10 ** 39
        negative_forty = -(10 ** 38)
        self.assertEqual((len(str(forty_digits)), len(str(negative_forty))), (40, 40))
        arguments = {
            "zero": 0, "k": 5, "negative": -7, "forty": forty_digits,
            "forty nines": 10 ** 40 - 1, "negative forty": negative_forty,
            "decimal": 0.5, "small": 1e-300, "large": 1.7976931348623157e308,
            "long decimal": 0.30000000000000004, "yes": True, "no": False, "nothing": None,
            "in a list": [forty_digits, negative_forty, 0.5, True, False, None],
        }
        stored = self.stored(copy.deepcopy(arguments))
        self.assertEqual(stored, arguments)
        # Equal is not enough: 1 == True and "5" would not be a number.
        for name in ("zero", "k", "negative", "forty", "forty nines", "negative forty"):
            self.assertIs(type(stored[name]), int, name)
        for name in ("decimal", "small", "large", "long decimal"):
            self.assertIs(type(stored[name]), float, name)
        self.assertIs(stored["yes"], True)
        self.assertIs(stored["no"], False)
        self.assertIsNone(stored["nothing"])
        self.assertEqual(
            [type(item) for item in stored["in a list"]],
            [int, int, float, bool, bool, type(None)],
        )

    def test_an_integer_whose_text_is_over_40_characters_is_stored_as_a_cut_string(self):
        # As long as this interpreter prints (4,000 digits unless its limit is lower); the
        # numbers are built by arithmetic, so no text is turned into an integer here.
        limit = sys.get_int_max_str_digits()
        longest = min(4_000, limit) if limit else 4_000
        numbers = {
            "41 digits": 10 ** 40,
            "41 nines": 10 ** 41 - 1,
            "41 characters with the sign": -(10 ** 39),
            "42 characters with the sign": -(10 ** 40),
            "100 digits": 10 ** 99 + 12_345,
            "as long as prints": 7 * 10 ** (longest - 1) + 3,
        }
        for name, number in numbers.items():
            with self.subTest(name):
                text = str(number)
                self.assertGreater(len(text), 40)
                stored = self.stored({"k": number, "metric": "revenue"})
                self.assertEqual(stored, {"k": text[:40] + ELLIPSIS, "metric": "revenue"})
                self.assertIs(type(stored["k"]), str)
                self.assertEqual(len(stored["k"]), 41)

    def test_a_long_integer_inside_a_list_is_cut_the_same_way(self):
        long_number = int("9" * 40 + "7" * 300)
        text = str(long_number)
        stored = self.stored({"tickers": ["NVDA", long_number, 5, -(10 ** 39), 10 ** 39]})
        self.assertEqual(stored, {"tickers": [
            "NVDA", text[:40] + ELLIPSIS, 5, "-1" + "0" * 38 + ELLIPSIS, 10 ** 39,
        ]})
        self.assert_not_on_file("7" * 50)


    def test_an_integer_too_long_for_python_to_print_is_stored_as_an_ellipsis(self):
        # 10.4. Python refuses to print an integer of more digits than
        # sys.get_int_max_str_digits() (4,300 unless changed; 0 means no limit).
        limit = sys.get_int_max_str_digits()
        if limit == 0:
            self.skipTest("this interpreter prints integers of any length")
        numbers = {
            "one digit over": 10 ** limit,
            "one digit over, negative": -(10 ** limit),
            "100,000 digits": 10 ** 99_999 if limit < 100_000 else 10 ** (10 * limit),
        }
        for name, number in numbers.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    str(number)
                stored = self.stored({"k": number, "tickers": ["NVDA", number, 5]})
                self.assertEqual(stored, {"k": ELLIPSIS, "tickers": ["NVDA", ELLIPSIS, 5]})
        # The near side: the longest integer Python prints is cut like any long integer.
        printable = 10 ** (limit - 1)
        self.assertEqual(len(str(printable)), limit)
        self.assertEqual(
            self.stored({"k": printable, "n": -printable}),
            {"k": "1" + "0" * 39 + ELLIPSIS, "n": "-1" + "0" * 38 + ELLIPSIS},
        )

    def test_nan_and_the_infinities_are_stored_as_an_ellipsis(self):
        values = {
            "NaN": math.nan, "infinity": math.inf, "minus infinity": -math.inf,
            "overflow": 1e308 * 10,
        }
        for name, value in values.items():
            with self.subTest(name):
                stored = self.stored({"k": value, "tickers": ["NVDA", value, 0.5]})
                self.assertEqual(stored, {"k": ELLIPSIS, "tickers": ["NVDA", ELLIPSIS, 0.5]})
                self.assertIs(type(stored["k"]), str)
        # What is stored is strict JSON: no NaN or Infinity token is in the file.
        self.assert_not_on_file("NaN", "Infinity")


class NestedValueTests(LedgerCase):
    """10.1: any other value (an object, or a list inside a list, at any depth) is stored as
    the string `…`."""

    def test_an_object_as_a_value_is_stored_as_an_ellipsis(self):
        deep = "leaf"
        for _ in range(50):
            deep = {"down": deep}
        objects = {
            "small": {"deep": "x"},
            "empty": {},
            "holding 100,000 characters": {"deep": "Revenue was 999 billion. " * 4000},
            "holding a list": {"tickers": ["NVDA"]},
            "50 objects deep": deep,
            "many keys": {f"k{n}": n for n in range(500)},
        }
        for name, value in objects.items():
            with self.subTest(name):
                stored = self.stored({"note": value, "metric": "revenue"})
                self.assertEqual(stored, {"note": ELLIPSIS, "metric": "revenue"})
                self.assertIs(type(stored["note"]), str)
        self.assert_not_on_file("Revenue was 999 billion", "leaf", "down")

    def test_an_object_or_a_list_inside_a_list_is_stored_as_an_ellipsis(self):
        deep = ["leaf"]
        for _ in range(50):
            deep = [deep]
        items = {
            "a list": ["x" * 100_000],
            "an empty list": [],
            "a list of short strings": ["NVDA", "AMD"],
            "a list in a list": [["INNERMOSTMARK"]],
            "50 lists deep": deep,
            "an object": {"ticker": "NVDA"},
            "an empty object": {},
            "an object holding a list": {"tickers": ["NVDA"]},
        }
        for name, item in items.items():
            with self.subTest(name):
                self.assertEqual(
                    self.stored({"tickers": [copy.deepcopy(item)], "metric": "revenue"}),
                    {"tickers": [ELLIPSIS], "metric": "revenue"},
                )
        self.assert_not_on_file("x" * 65, "INNERMOSTMARK", "leaf")

    def test_a_value_nested_deeper_than_python_recurses_is_stored_as_an_ellipsis(self):
        # "At any depth": 100,000 levels, built by a loop. Whatever walks or copies such a
        # value level by level raises RecursionError; `admit` must not, and need not look
        # inside a nested value at all.
        deep_object, deep_list = "DEEPLEAFMARK", ["DEEPLEAFMARK"]
        for _ in range(100_000):
            deep_object = {"down": deep_object}
            deep_list = [deep_list]
        try:
            stored = self.stored({"note": deep_object, "tickers": ["NVDA", deep_list]})
        except RecursionError:
            self.fail("admit raised RecursionError on a deeply nested value")
        self.assertEqual(stored, {"note": ELLIPSIS, "tickers": ["NVDA", ELLIPSIS]})
        self.assert_not_on_file("DEEPLEAFMARK")

    def test_the_other_items_of_a_list_keep_their_places(self):
        stored = self.stored({"tickers": [
            "NVDA", ["x"], {"a": 1}, 7, None, "t" * 201, [], True, [["y"]], "AMD",
        ]})
        self.assertEqual(stored, {"tickers": [
            "NVDA", ELLIPSIS, ELLIPSIS, 7, None, "t" * 200 + ELLIPSIS, ELLIPSIS, True,
            ELLIPSIS, "AMD",
        ]})

    def test_a_long_list_of_nested_values_keeps_20_ellipses(self):
        stored = self.stored({
            "lists": [[f"LISTITEMMARK{n}"] for n in range(30)],
            "objects": [{"n": f"OBJECTITEMMARK{n}"} for n in range(21)],
        })
        self.assertEqual(stored, {"lists": [ELLIPSIS] * 20, "objects": [ELLIPSIS] * 20})
        self.assert_not_on_file("LISTITEMMARK", "OBJECTITEMMARK")


class LoneSurrogateTests(LedgerCase):
    """10.1: a lone surrogate anywhere in a stored string, key or tool name is stored as
    U+FFFD. Such a code point cannot be written as UTF-8; `admit` must still admit the call."""

    def test_a_lone_surrogate_in_a_string_value_is_stored_as_the_replacement_character(self):
        strings = {
            "high alone": (HIGH, REPLACEMENT),
            "low alone": (LOW, REPLACEMENT),
            "inside text": (f"See {HIGH}: 42", f"See {REPLACEMENT}: 42"),
            "several": (f"{LOW}a{HIGH}b\udc00", f"{REPLACEMENT}a{REPLACEMENT}b{REPLACEMENT}"),
            "beside an astral character": (f"{ASTRAL}{HIGH}{ASTRAL}",
                                           f"{ASTRAL}{REPLACEMENT}{ASTRAL}"),
            "last one kept by the cut": ("a" * 199 + HIGH + "b",
                                         "a" * 199 + REPLACEMENT + ELLIPSIS),
            # 10.4: two surrogate code points side by side are each lone, in either order,
            # even where the two would spell one character in UTF-16.
            "a high and a low side by side": ("\ud83d\ude00", REPLACEMENT * 2),
            "a low and a high side by side": (f"a{LOW}{HIGH}b", f"a{REPLACEMENT * 2}b"),
            "200 of them": (HIGH * 200, REPLACEMENT * 200),
            "201 of them": (LOW * 201, REPLACEMENT * 200 + ELLIPSIS),
        }
        for name, (given, expected) in strings.items():
            with self.subTest(name, where="value"):
                self.assertEqual(self.stored({"query": given, "metric": "revenue"}),
                                 {"query": expected, "metric": "revenue"})
            with self.subTest(name, where="in a list"):
                self.assertEqual(self.stored({"tickers": ["NVDA", given]}),
                                 {"tickers": ["NVDA", expected]})
        self.assert_no_surrogate_on_file()

    def test_a_lone_surrogate_in_a_key_is_stored_as_the_replacement_character(self):
        keys = {
            "high alone": (HIGH, REPLACEMENT),
            "low alone": (LOW, REPLACEMENT),
            "inside a name": (f"metric{HIGH}name", f"metric{REPLACEMENT}name"),
            "a high and a low side by side": ("k\ud83d\ude00", f"k{REPLACEMENT * 2}"),
            "64 of them": (HIGH * 64, REPLACEMENT * 64),
            "65 of them": (LOW * 65, REPLACEMENT * 64 + ELLIPSIS),
            "last one kept by the cut": ("k" * 63 + HIGH + "Z", "k" * 63 + REPLACEMENT + ELLIPSIS),
        }
        for name, (given, expected) in keys.items():
            with self.subTest(name):
                self.assertEqual(self.stored({given: "revenue"}), {expected: "revenue"})
        self.assert_no_surrogate_on_file()

    def test_a_lone_surrogate_in_the_tool_name_is_stored_as_the_replacement_character(self):
        names = {
            "high alone": (HIGH, REPLACEMENT),
            "low alone": (LOW, REPLACEMENT),
            "inside a name": (f"get{HIGH}facts", f"get{REPLACEMENT}facts"),
            "a high and a low side by side": ("get\ud83d\ude00", f"get{REPLACEMENT * 2}"),
            "64 of them": (HIGH * 64, REPLACEMENT * 64),
            "65 of them": (LOW * 65, REPLACEMENT * 64),
            "last one kept by the cut": ("t" * 63 + HIGH + "Z", "t" * 63 + REPLACEMENT),
        }
        for name, (given, expected) in names.items():
            with self.subTest(name):
                entry = self.entry(given, {"metric": "revenue"})
                self.assertEqual(entry["tool"], expected)
                self.assertEqual(entry["arguments"], {"metric": "revenue"})
        self.assert_no_surrogate_on_file()

    def test_a_call_with_lone_surrogates_everywhere_is_admitted_and_read_back(self):
        arguments = {
            f"key{HIGH}": f"value{LOW}",
            "tickers": [f"NV{HIGH}DA", LOW, "AMD"],
            "note": {f"deep{HIGH}": LOW},
        }
        given = copy.deepcopy(arguments)
        call_id, allowance = self.ledger.admit("key-1", f"search{LOW}text", given, self.t0)
        self.assertEqual(allowance, 6000)
        self.assertEqual(given, arguments)
        expected = {
            f"key{REPLACEMENT}": f"value{REPLACEMENT}",
            "tickers": [f"NV{REPLACEMENT}DA", REPLACEMENT, "AMD"],
            "note": ELLIPSIS,
        }
        for ledger in (self.ledger, ledger_module.Ledger(self.path)):
            entries = ledger.entries("q-1")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["call_id"], call_id)
            self.assertEqual(entries[0]["tool"], f"search{REPLACEMENT}text")
            self.assertEqual(entries[0]["arguments"], expected)
        # What was stored can be written out again, which the call as given could not.
        canonical_text(self.ledger.entries("q-1")).encode("utf-8")
        self.assert_no_surrogate_on_file()
        self.ledger.record(call_id, "error", b'{"v":1}', [], "store-a", self.t0)
        self.assertEqual(self.ledger.entries("q-1")[0]["arguments"], expected)
        self.assert_no_surrogate_on_file()


class AdmitUnchangedTests(LedgerCase):
    """10.1: what the tool receives is unchanged, so `admit` bounds a copy; and what `admit`
    returns and reserves does not depend on what it stored."""

    HUGE = {
        "note": {"deep": "Revenue was 999 billion. " * 4000},
        "tickers": [["x" * 100_000], "NVDA", {"a": [1, 2, 3]}] + [f"T{n}" for n in range(30)],
        "K" * 100_000: 1,
        "metric": "m" * 100_000,
        "k": 10 ** 100,
        **{f"extra{n:02d}": [n] for n in range(30)},
    }

    def test_the_callers_arguments_are_not_changed_by_the_bounding(self):
        given = copy.deepcopy(self.HUGE)
        inner_note, inner_list = given["note"], given["tickers"]
        nested_list, nested_object = given["tickers"][0], given["tickers"][2]
        order = list(given)

        stored = self.entry("T" * 100_000, given)

        # Bounded in the ledger ...
        self.assertEqual(stored["tool"], "T" * 64)
        self.assertEqual(len(stored["arguments"]), 20)
        self.assertEqual(stored["arguments"]["K" * 64 + ELLIPSIS], 1)
        self.assertEqual(stored["arguments"]["extra00"], [0])
        self.assertNotIn("note", stored["arguments"])
        # ... and whole, and the very same objects in the same order, for the caller.
        self.assertEqual(given, self.HUGE)
        self.assertEqual(list(given), order)
        self.assertIs(given["note"], inner_note)
        self.assertIs(given["tickers"], inner_list)
        self.assertIs(given["tickers"][0], nested_list)
        self.assertIs(given["tickers"][2], nested_object)
        self.assertEqual(len(given["tickers"]), 33)
        self.assertEqual(len(given["tickers"][0][0]), 100_000)

    def test_values_that_are_kept_and_cut_are_cut_in_a_copy(self):
        # Every key here is kept, so every value is one the ledger had to cut: a list of 25,
        # long strings inside it, a nested list and object, a long string, a long key.
        arguments = {
            "tickers": ["t" * 300, ["inner", "list"], {"inner": "object"}]
                       + [f"T{n}" for n in range(22)],
            "metric": "m" * 300,
            "note": {"deep": ["x", "y"]},
            "k" * 70: ["v" * 300] * 25,
            "big": 10 ** 60,
        }
        given = copy.deepcopy(arguments)
        kept_list, kept_long = given["tickers"], given["k" * 70]
        stored = self.entry("get_facts", given)["arguments"]
        self.assertEqual(stored, {
            "tickers": ["t" * 200 + ELLIPSIS, ELLIPSIS, ELLIPSIS] + [f"T{n}" for n in range(17)],
            "metric": "m" * 200 + ELLIPSIS,
            "note": ELLIPSIS,
            "k" * 64 + ELLIPSIS: ["v" * 200 + ELLIPSIS] * 20,
            "big": "1" + "0" * 39 + ELLIPSIS,
        })
        self.assertEqual(given, arguments)
        self.assertIs(given["tickers"], kept_list)
        self.assertIs(given["k" * 70], kept_long)
        self.assertEqual((len(kept_list), len(kept_long)), (25, 25))
        self.assertEqual(kept_list[1], ["inner", "list"])
        self.assertEqual(kept_list[2], {"inner": "object"})

    def test_a_huge_call_is_admitted_and_reserves_as_any_other(self):
        # DELIBERATE PIN: `admit` returns the call id and min(6000, characters remaining)
        # and takes one slot, whatever the size or shape of the call. Nothing is charged for
        # the arguments at admission.
        self.ledger.open_question("q-2", "key-2", self.scope, 3, 7000, 60, self.t0)
        first = self.ledger.admit("key-2", "T" * 100_000, copy.deepcopy(self.HUGE), self.t0)
        second = self.ledger.admit("key-2", "get_facts", copy.deepcopy(self.HUGE), self.t0)
        self.assertIsInstance(first, tuple)
        self.assertEqual(len(first), 2)
        self.assertIsInstance(first[0], str)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual((first[1], second[1]), (6000, 1000))
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-2", "get_facts", self.HUGE, self.t0,
        )
        entries = self.ledger.entries("q-2")
        self.assertEqual([entry["call_id"] for entry in entries], [first[0], second[0]])
        self.assertEqual([entry["sequence"] for entry in entries], [1, 2])

    def test_recording_an_error_charges_its_payload_and_nothing_for_the_arguments(self):
        # DELIBERATE PIN: 10.4 withdrew 10.1's charge. A call that ends in an `error` or a
        # `refused` entry costs what the frozen tests say, however large its arguments
        # were: the payload's length for an error, nothing for the fixed refusal (9.6).
        capped = {f"k{n:02d}": ["v" * 300] * 30 for n in range(30)}
        self.ledger.open_question("q-2", "key-2", self.scope, 10, 6000, 60, self.t0)
        first, allowance = self.ledger.admit("key-2", "T" * 100_000, copy.deepcopy(self.HUGE),
                                             self.t0)
        self.assertEqual(allowance, 6000)
        self.ledger.record(first, "error", b'{"v":1}', [], "store-a", self.t0)
        second, allowance = self.ledger.admit("key-2", "get_facts", capped, self.t0)
        self.assertEqual(allowance, 6000 - 7)
        self.ledger.record(second, "error", ("é" * 93).encode(), [], "store-a", self.t0)
        third, allowance = self.ledger.admit("key-2", "get_facts", copy.deepcopy(self.HUGE),
                                             self.t0)
        self.assertEqual(allowance, 6000 - 7 - 93)
        self.ledger.record(
            third, "refused", b'{"v":1,"error":{"code":"budget_spent"}}', [], "store-a", self.t0,
        )
        fourth, allowance = self.ledger.admit("key-2", "get_facts", capped, self.t0)
        self.assertEqual(allowance, 6000 - 7 - 93)
        self.ledger.record(fourth, "served", b"s" * 900, [], "store-a", self.t0)
        self.assertEqual(self.ledger.admit("key-2", "get_facts", {}, self.t0)[1], 5000)

    def test_a_refused_admission_leaves_nothing_of_the_call_on_file(self):
        # DELIBERATE PIN: 10.1 bounds everything the ledger stores from a call, and a call
        # that is not admitted is not stored at all, whatever the reason for the refusal.
        arguments = {
            "note": {"deep": "REFUSEDNESTEDMARK"}, "metric": "m" * 200 + "REFUSEDVALUEMARK",
            "k" * 64 + "REFUSEDKEYMARK": 1,
        }
        tool = "t" * 64 + "REFUSEDTOOLMARK"
        self.ledger.open_question("q-spent", "key-spent", self.scope, 1, 24000, 60, self.t0)
        self.ledger.admit("key-spent", "get_facts", {"n": 1}, self.t0)
        self.ledger.open_question("q-closed", "key-closed", self.scope, 4, 24000, 60, self.t0)
        self.ledger.close("q-closed", self.t0)
        self.ledger.open_question("q-old", "key-old", self.scope, 4, 24000, 60, self.t0)
        later = self.t0.replace(hour=20)
        refusals = {
            "budget_spent": ("key-spent", self.t0), "closed": ("key-closed", self.t0),
            "expired": ("key-old", later), "unknown_key": ("key-none", self.t0),
        }
        for reason, (key, now) in refusals.items():
            with self.subTest(reason):
                self.assert_refused(
                    reason, self.ledger.admit, key, tool, copy.deepcopy(arguments), now,
                )
                self.assert_not_on_file(
                    "REFUSEDNESTEDMARK", "REFUSEDVALUEMARK", "REFUSEDKEYMARK", "REFUSEDTOOLMARK",
                )
        self.assertEqual(len(self.ledger.entries("q-spent")), 1)
        self.assertEqual(self.ledger.entries("q-closed"), [])
        self.assertEqual(self.ledger.entries("q-old"), [])

    def test_a_question_holds_no_more_calls_than_its_slots_each_within_the_cap(self):
        # 10.4: "a question's ledger holds at most max_tool_calls times that". Two slots and
        # characters to spare; two calls over the cap take them; a third is refused and
        # leaves nothing.
        capped = {f"k{n:02d}": ["v" * 300] * 30 for n in range(30)}
        bounded = {f"k{n:02d}": ["v" * 200 + ELLIPSIS] * 20 for n in range(20)}
        size = len(canonical_text(bounded))
        self.ledger.open_question("q-2", "key-2", self.scope, 2, 24000, 60, self.t0)
        for _ in range(2):
            call_id, allowance = self.ledger.admit("key-2", "T" * 1_000, capped, self.t0)
            self.assertEqual(allowance, 6000)
            self.ledger.record(call_id, "error", b'{"v":1}', [], "store-a", self.t0)
        self.assert_refused(
            "budget_spent", self.ledger.admit, "key-2", "LATECALLMARK" * 100, capped, self.t0,
        )
        entries = self.ledger.entries("q-2")
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertEqual((entry["tool"], entry["arguments"]), ("T" * 64, {ELLIPSIS: size}))
        self.assertLessEqual(
            sum(stored_size(entry) for entry in entries), 2 * (NAME_BOUND + ARGUMENT_BOUND),
        )
        self.assert_not_on_file("LATECALLMARK", "T" * 65, "v" * 201)


class ReadersTests(LedgerCase):
    def test_the_bounded_form_is_what_the_file_holds_and_every_reader_sees(self):
        arguments = {
            "note": {"deep": "NESTEDOBJECTMARK"},
            "tickers": ["NVDA", ["LISTINLISTMARK"], "t" * 200 + "CUTINNERMARK"],
            "k" * 64 + "CUTKEYMARK": "revenue",
            "big": int("9" * 40 + "7" * 60),
            "query": "q" * 200 + "CUTSTRINGMARK",
            "odd": f"sur{HIGH}rogate",
        }
        expected = {
            "note": ELLIPSIS,
            "tickers": ["NVDA", ELLIPSIS, "t" * 200 + ELLIPSIS],
            "k" * 64 + ELLIPSIS: "revenue",
            "big": "9" * 40 + ELLIPSIS,
            "query": "q" * 200 + ELLIPSIS,
            "odd": f"sur{REPLACEMENT}rogate",
        }
        marks = ("NESTEDOBJECTMARK", "LISTINLISTMARK", "CUTINNERMARK", "CUTKEYMARK",
                 "CUTSTRINGMARK", "CUTTOOLMARK", "7" * 41)
        tool = "t" * 64 + "CUTTOOLMARK"
        call_id, allowance = self.ledger.admit("key-1", tool, copy.deepcopy(arguments), self.t0)
        self.assertEqual(allowance, 6000)

        def seen(ledger):
            entry = ledger.entries("q-1")[0]
            self.assertEqual(entry["call_id"], call_id)
            return entry["tool"], entry["arguments"]

        # While admitted and unrecorded, from this object and from a new one.
        self.assertEqual(seen(self.ledger), ("t" * 64, expected))
        self.assertEqual(seen(ledger_module.Ledger(self.path)), ("t" * 64, expected))
        # Bounded before it was stored, not when read back: the cut text is not on file.
        self.assert_not_on_file(*marks)
        self.assert_no_surrogate_on_file()

        # After recording, and after the question is closed.
        self.ledger.record(call_id, "error", b'{"v":1}', [], "store-a", self.t0)
        self.assertEqual(seen(self.ledger), ("t" * 64, expected))
        cancelled, _ = self.ledger.admit("key-1", tool, copy.deepcopy(arguments), self.t0)
        self.ledger.close("q-1", self.t0)
        reopened = ledger_module.Ledger(self.path)
        self.assertEqual(
            [(entry["call_id"], entry["disposition"], entry["tool"], entry["arguments"])
             for entry in reopened.entries("q-1")],
            [(call_id, "error", "t" * 64, expected),
             (cancelled, "cancelled", "t" * 64, expected)],
        )
        self.assert_not_on_file(*marks)


class WholeCallCapTests(LedgerCase):
    """10.4: after the bounds of 10.1 are applied, if the canonical JSON of the stored
    arguments is longer than 6,000 code points, the arguments are stored as
    `{"…": <that length as an integer>}`. So one stored call is at most 64 code points of
    tool name and 6,000 of arguments."""

    FILLERS = {
        "plain": "v",
        # One code point each as stored, six each in the JSON text.
        "control characters": "\x01",
        # One code point each, two each in the JSON text.
        "quotes": '"',
        # One code point each: two and four bytes in UTF-8, one and two units in UTF-16.
        "accented": ACCENT,
        "astral": ASTRAL,
    }

    def test_arguments_of_up_to_6000_code_points_of_json_are_stored_whole(self):
        # DELIBERATE PIN: the near side of the cap. Exactly 6,000 is not "longer than".
        for name, filler in self.FILLERS.items():
            for target in (5_999, 6_000):
                with self.subTest(name, json=target):
                    arguments = sized(target, filler)
                    self.assertEqual(len(canonical_text(arguments)), target)
                    stored = self.stored(copy.deepcopy(arguments))
                    self.assertEqual(stored, arguments)
                    self.assertNotIn(ELLIPSIS, stored)

    def test_arguments_over_6000_code_points_of_json_are_stored_as_that_length(self):
        for name, filler in self.FILLERS.items():
            for target in (6_001, 6_002, 7_500):
                with self.subTest(name, json=target):
                    arguments = sized(target, filler)
                    self.assertEqual(len(canonical_text(arguments)), target)
                    stored = self.stored(arguments)
                    self.assertEqual(stored, {ELLIPSIS: target})
                    self.assertIs(type(stored[ELLIPSIS]), int)

    def test_the_cap_measures_the_json_text_in_code_points(self):
        # Control characters: 1,000 code points as stored and 6,000 in the JSON text is
        # within the cap, and one more is not, although far fewer than 6,000 are stored.
        within, over = sized(6_000, "\x01"), sized(6_001, "\x01")
        for arguments in (within, over):
            self.assertLess(sum(len(item) for item in arguments["a"]), 1_200)
        self.assertEqual(self.stored(copy.deepcopy(within)), within)
        self.assertEqual(self.stored(over), {ELLIPSIS: 6_001})
        # Astral characters: 6,000 code points is over 12,000 bytes and near 12,000 UTF-16
        # units, and is within the cap; a text of 3,100 code points is not capped for
        # being more than 6,000 bytes or units.
        wide = sized(6_000, ASTRAL)
        self.assertGreater(len(canonical_text(wide).encode("utf-8")), 12_000)
        self.assertEqual(self.stored(copy.deepcopy(wide)), wide)
        narrow = sized(3_100, ASTRAL)
        self.assertGreater(len(canonical_text(narrow).encode("utf-16-le")) // 2, 6_000)
        self.assertEqual(self.stored(copy.deepcopy(narrow)), narrow)

    def test_the_cap_is_applied_after_the_other_bounds(self):
        # Sent, these are far over 6,000; bounded, they are under it and are stored bounded.
        arguments = {
            "query": "q" * 100_000,
            "tickers": [f"T{n:05d}" for n in range(10_000)],
            "note": {"deep": "x" * 100_000},
            "K" * 100_000: [["y" * 100_000]] * 500,
            "metric": ["m" * 100_000] * 15,
            "span": ["s" * 100_000] * 10,
        }
        expected = {
            "query": "q" * 200 + ELLIPSIS,
            "tickers": [f"T{n:05d}" for n in range(20)],
            "note": ELLIPSIS,
            "K" * 64 + ELLIPSIS: [ELLIPSIS] * 20,
            "metric": ["m" * 200 + ELLIPSIS] * 15,
            "span": ["s" * 200 + ELLIPSIS] * 10,
        }
        self.assertLessEqual(len(canonical_text(expected)), ARGUMENT_BOUND)
        self.assertEqual(self.stored(arguments), expected)
        # One more long string in the list takes the bounded form over 6,000: the length
        # stored is that of the bounded form, not of what was sent.
        arguments["metric"] = ["m" * 100_000] * 30
        expected["metric"] = ["m" * 200 + ELLIPSIS] * 20
        size = len(canonical_text(expected))
        self.assertGreater(size, ARGUMENT_BOUND)
        self.assertLess(size, 10_000)
        self.assertEqual(self.stored(arguments), {ELLIPSIS: size})

    def test_the_largest_call_there_is_is_stored_in_64_and_6000_code_points(self):
        # Every bound of 10.1 at once and every one exceeded: a tool name of 100,000, 30 keys
        # of 1,000 code points that stay apart when cut, each a list of 30 strings of 1,000.
        # Accented letters, so a length counted in bytes would be twice the length stored.
        tool = ACCENT * 100_000
        arguments = {
            f"{n:02d}" + ACCENT * 998: [f"{n:02d}{item:02d}" + ACCENT * 996 for item in range(30)]
            for n in reversed(range(30))
        }
        bounded = {
            f"{n:02d}" + ACCENT * 62 + ELLIPSIS: [
                f"{n:02d}{item:02d}" + ACCENT * 196 + ELLIPSIS for item in range(20)
            ]
            for n in range(20)
        }
        size = len(canonical_text(bounded))
        # What 10.1 alone would store: about 83,000 code points.
        self.assertGreater(size, 80_000)
        entry = self.entry(tool, arguments)
        self.assertEqual(entry["tool"], ACCENT * NAME_BOUND)
        self.assertEqual(entry["arguments"], {ELLIPSIS: size})
        self.assertLessEqual(stored_size(entry), NAME_BOUND + ARGUMENT_BOUND)
        # What was sent was about 31 million code points; the file holds none of the rest.
        self.assert_not_on_file(ACCENT * 65)
        self.assertEqual(
            ledger_module.Ledger(self.path).entries("q-1")[0]["arguments"], {ELLIPSIS: size},
        )

    def test_no_call_is_stored_in_more_than_64_and_6000_code_points(self):
        # name -> (arguments, runs of what was sent that the file must not hold, written
        # plainly or as JSON escapes).
        control, escaped = "\x01" * 201, "\\u0001" * 201
        calls = {
            "strings of control characters": (
                {f"k{n:02d}": "\x01" * 500 for n in range(40)}, (control, escaped)),
            "lists of control characters": (
                {f"{n:02d}" + "k" * 100: ["\x01" * 300] * 30 for n in range(40)},
                (control, escaped, "k" * 65)),
            "lists of quotes and backslashes": (
                {f"k{n}": ['"\\' * 200] * 25 for n in range(25)}, ('"\\' * 101, '\\"\\\\' * 101)),
            "at the cap": (sized(6_000, "\x01"), ()),
            "one over the cap": (sized(6_001, ASTRAL), (ASTRAL * 100,)),
            "nested only": (
                {f"k{n:03d}": {"deep": ["w" * 10_000] * 50} for n in range(200)}, ("w" * 65,)),
            "long numbers": (
                {f"k{n:02d}": [7 * 10 ** 500 + n] * 30 for n in range(30)}, ("0" * 60,)),
            "not an object": (["y" * 100_000] * 100, ("y" * 65,)),
        }
        for name, (arguments, marks) in calls.items():
            with self.subTest(name):
                entry = self.entry("T" * 100_000, arguments)
                self.assertEqual(entry["tool"], "T" * NAME_BOUND)
                self.assertLessEqual(len(canonical_text(entry["arguments"])), ARGUMENT_BOUND)
                self.assert_not_on_file("T" * 65, *marks)

    def test_the_cap_counts_the_escapes_in_keys_as_it_does_in_values(self):
        # Twenty keys of 64 code points, 63 of them a control character that is six in the
        # JSON text: about 1,300 code points as stored and over 7,000 as JSON, with nothing
        # but 0 for a value. Fifteen such keys are under the cap and are stored as they are.
        def keyed(count):
            return {f"{chr(65 + n)}" + "\x01" * 63: 0 for n in range(count)}

        over, under = keyed(20), keyed(15)
        self.assertLess(sum(len(key) for key in over), 1_300)
        self.assertGreater(len(canonical_text(over)), 7_000)
        self.assertLess(len(canonical_text(under)), ARGUMENT_BOUND)
        self.assertEqual(self.stored(dict(over)), {ELLIPSIS: len(canonical_text(over))})
        self.assertEqual(self.stored(dict(under)), under)

    def test_an_argument_named_with_an_ellipsis_is_bounded_like_any_other(self):
        # 10.6: a real argument object {"…": 5} reads the same as a capped call, and that
        # is accepted. It does not make the key special: its value is bounded as any other
        # is, and an object that holds the key is not taken to be capped already.
        self.assertEqual(self.stored({ELLIPSIS: 5}), {ELLIPSIS: 5})
        self.assertEqual(
            self.stored({ELLIPSIS: {"deep": "ELLIPSISKEYMARK" * 10_000}}), {ELLIPSIS: ELLIPSIS},
        )
        self.assertEqual(
            self.stored({ELLIPSIS: 5, "metric": "m" * 300, "tickers": [["x"], "NVDA"]}),
            {ELLIPSIS: 5, "metric": "m" * 200 + ELLIPSIS, "tickers": [ELLIPSIS, "NVDA"]},
        )
        over = {ELLIPSIS: 5, **{f"k{n:02d}": ["v" * 300] * 30 for n in range(30)}}
        bounded = {**{f"k{n:02d}": ["v" * 200 + ELLIPSIS] * 20 for n in range(20)}}
        self.assertNotIn(ELLIPSIS, bounded)  # U+2026 sorts after the 20 keys kept
        self.assertEqual(self.stored(over), {ELLIPSIS: len(canonical_text(bounded))})
        self.assert_not_on_file("ELLIPSISKEYMARK", "v" * 201)

    def test_a_call_made_only_of_nested_values_is_stored_in_a_few_hundred(self):
        arguments = {f"k{n:03d}": {"deep": ["x" * 10_000] * 50} for n in range(200)}
        entry = self.entry("get_facts", arguments)
        self.assertEqual(entry["arguments"], {f"k{n:03d}": ELLIPSIS for n in range(20)})
        self.assertLess(stored_size(entry), 300)

    def test_the_capped_form_is_what_the_file_holds_and_every_reader_sees(self):
        arguments = {f"k{n:02d}": [f"CAPPEDMARK{n:02d}" + "v" * 150] * 20 for n in range(20)}
        bounded_size = len(canonical_text(arguments))
        self.assertGreater(bounded_size, ARGUMENT_BOUND)
        given = copy.deepcopy(arguments)
        call_id, allowance = self.ledger.admit("key-1", "search_text", given, self.t0)
        self.assertEqual(allowance, 6000)
        # The caller's arguments are whole: the tool receives them, not the capped form.
        self.assertEqual(given, arguments)
        expected = {ELLIPSIS: bounded_size}
        self.assertEqual(self.ledger.entries("q-1")[0]["arguments"], expected)
        self.assert_not_on_file("CAPPEDMARK")
        self.ledger.record(call_id, "error", b'{"v":1}', [], "store-a", self.t0)
        self.ledger.close("q-1", self.t0)
        reopened = ledger_module.Ledger(self.path).entries("q-1")
        self.assertEqual([(entry["call_id"], entry["arguments"]) for entry in reopened],
                         [(call_id, expected)])
        self.assert_not_on_file("CAPPEDMARK")


class EarlierBoundsTests(LedgerCase):
    """9.9 as restated in 10.1: a string value is bounded at 200 code points, a list keeps its
    first 20 items, and a string inside a top-level list is bounded the same way. The frozen
    tests require these; they are pinned here so that the wider bounding does not move them."""

    def test_the_bounds_of_200_and_20_still_hold_on_both_sides(self):
        # DELIBERATE PIN. The largest arguments the frozen files store (20 strings of 200,
        # each cut from a longer one: 4,093 code points of JSON) are under the cap of 10.4.
        frozen = {"tickers": [f"{n:02d}" + ACCENT * 250 for n in range(30)]}
        self.assertEqual(
            self.stored(frozen),
            {"tickers": [f"{n:02d}" + ACCENT * 198 + ELLIPSIS for n in range(20)]},
        )
        self.assertEqual(self.stored({"tickers": [ASTRAL * 200] * 20}),
                         {"tickers": [ASTRAL * 200] * 20})
        whole = {
            "query": ASTRAL * 200,
            "tickers": [ACCENT * 200] * 20,
            "numbers": list(range(20)),
            "metric": "revenue",
        }
        self.assertEqual(self.stored(copy.deepcopy(whole)), whole)
        over = {
            "query": ASTRAL * 201,
            "tickers": [f"{n:02d}" + ACCENT * 199 for n in range(21)],
            "numbers": list(range(21)),
            "metric": "m" * 100_000,
        }
        self.assertEqual(self.stored(over), {
            "query": ASTRAL * 200 + ELLIPSIS,
            "tickers": [f"{n:02d}" + ACCENT * 198 + ELLIPSIS for n in range(20)],
            "numbers": list(range(20)),
            "metric": "m" * 200 + ELLIPSIS,
        })

    def test_the_bounds_of_200_and_20_hold_beside_the_new_ones(self):
        # The same bounds in a call that also needs every new rule: none replaces another.
        arguments = {
            "query": "q" * 201,
            "tickers": ["t" * 201, ["x"]] + [f"T{n}" for n in range(30)],
            "K" * 65: ["v" * 201] * 21,
            "note": {"deep": 1},
            "k": 10 ** 40,
        }
        self.assertEqual(self.entry("T" * 65, arguments)["arguments"], {
            "query": "q" * 200 + ELLIPSIS,
            "tickers": ["t" * 200 + ELLIPSIS, ELLIPSIS] + [f"T{n}" for n in range(18)],
            "K" * 64 + ELLIPSIS: ["v" * 200 + ELLIPSIS] * 20,
            "note": ELLIPSIS,
            "k": "1" + "0" * 39 + ELLIPSIS,
        })


if __name__ == "__main__":
    unittest.main()
