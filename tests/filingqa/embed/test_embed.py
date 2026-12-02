"""EM1 and EM3 (design-v1-s2.md, parts B7 and C, group V) and the OpenAI embedder of rulings
F85, F86, F89, F90, F92 to F99 and F103, which replace the local model of B7 and EM2.

What is tested: the fake embedder, rule for rule (EM1; it has no `count_tokens`: F93,
F103); `load_embedder` (F99); the OpenAI embedder's model and size, its batches, its
retries and waits, the errors, unit-length rows, the key, and that the key appears in no
error and no log (F85, F86, F90, F98, F103).

The names of F92, which sibling files share:

- the class is `embed.OpenAIEmbedder`, made with the keywords `transport=` and `sleeper=`;
- the transport is called as `transport(url, headers, body)` with the endpoint's address, a
  dict of header names to values and the request as JSON in bytes, and returns
  `(status, body)`: the HTTP status as an int and the response's bytes; a 200's body is
  OpenAI's JSON, `{"data": [{"index": 0, "embedding": [numbers]}, ...]}`;
- the sleeper is called as `sleeper(seconds)`.

F86 as the rulings read it: one request and then at most five more, counted for each
request; waits of 1, 2, 4, 8 and 16 seconds, starting again at 1 for each request (F103),
so F98's cap of 30 seconds is never reached and is checked only as "never more".

A request may hold fewer texts than the limits allow (F98), so a test that counts requests
embeds one text, or counts them by what they hold.

Left untested because nothing settles them: `Retry-After`, which the transport's shape
cannot carry; a 200 whose JSON is not the shape above, or holds a row more than was asked;
a key that changes after the first request.

No test opens a socket, sleeps or reads the real key: `setUp` makes a connection or a sleep
an error and takes `OPENAI_API_KEY` out of the environment, and a test that needs a key sets
a made-up one. The whole file is skipped while numpy is not installed (atom PY3 adds it)."""
import hashlib
import importlib
import inspect
import io
import json
import logging
import math
import os
import socket
import sys
import time
import traceback
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the embedder tests need it"
KEY_VARIABLE = "OPENAI_API_KEY"
MADE_UP_KEY = "sk-made-up-for-the-tests-7Qz4Lw9Xr2"
ENDPOINT = "https://api.openai.com/v1/embeddings"
MODEL = "text-embedding-3-small"
DIMS = 512
MAX_INPUTS = 256
MAX_CHARACTERS = 250_000


def tokens(text):
    """EM1's tokens, written without a pattern: runs of letters and digits, lower-cased."""
    found, word = [], ""
    for character in text.lower():
        if character.isalnum():
            word += character
        else:
            if word:
                found.append(word)
            word = ""
    return found + ([word] if word else [])


def place(token, dims):
    """EM1: where a token adds, and whether it adds +1 or -1."""
    digest = hashlib.sha256(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % dims, (1.0 if digest[4] % 2 == 0 else -1.0)


def fake_row(text, dims, max_tokens=512):
    """EM1's row for one text, worked with plain numbers."""
    row = [0.0] * dims
    for token in tokens(text)[:max_tokens]:
        position, sign = place(token, dims)
        row[position] += sign
    length = math.sqrt(sum(value * value for value in row))
    return [value / length for value in row] if length else row


def raw_vector(text):
    """What the fake endpoint answers for a text: 512 numbers that are NOT of length 1, so
    that a test can see the embedder make them so. A text of no word gets one 4."""
    row = [0.0] * DIMS
    for token in tokens(text):
        position, sign = place(token, DIMS)
        row[position] += 2.5 * sign
    if not any(row):
        row[0] = 4.0
    return row


def unit(row):
    length = math.sqrt(sum(value * value for value in row))
    return [value / length for value in row] if length else list(row)


class FakeTransport:
    """The injected HTTP transport: `transport(url, headers, body) -> (status, body)`.

    It answers the statuses it was given, one a request, and 200 with OpenAI's embeddings
    shape after them. Every refusal's body quotes the key, as the real endpoint's 401 quotes
    part of it, so a test can see that the body does not reach an error message."""

    def __init__(self, statuses=(), events=None, vector=raw_vector, change=None, raw=None):
        self.statuses = list(statuses)   # an exception among them is raised, not answered
        self.events = [] if events is None else events
        self.vector = vector
        self.change = change             # changes the list under "data" before it is sent
        self.raw = raw                   # bytes answered with a 200 in place of the JSON
        self.calls = []       # (url, headers, body) as given
        self.payloads = []    # the bodies, read as JSON

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        payload = json.loads(body)
        self.payloads.append(payload)
        self.events.append("request")
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, BaseException):
            raise status
        if status != 200:
            refusal = {"error": {"message": f"Incorrect API key provided: {MADE_UP_KEY}.",
                                 "type": "invalid_request_error", "code": None}}
            return status, json.dumps(refusal).encode("utf-8")
        data = [{"object": "embedding", "index": index, "embedding": self.vector(text)}
                for index, text in enumerate(payload["input"])]
        if self.raw is not None:
            return 200, self.raw
        if self.change is not None:
            data = self.change(data)
        answer = {"object": "list", "data": data, "model": payload["model"],
                  "usage": {"prompt_tokens": 1, "total_tokens": 1}}
        return 200, json.dumps(answer).encode("utf-8")

    def inputs(self):
        return [text for payload in self.payloads for text in payload["input"]]


class Sleeper:
    def __init__(self, events=None):
        self.waits = []
        self.events = [] if events is None else events

    def __call__(self, seconds):
        self.waits.append(seconds)
        self.events.append("sleep")


def header(headers, name):
    """A header's value, whatever the case of its name."""
    found = [value for key, value in dict(headers).items() if key.lower() == name.lower()]
    return found[0] if found else None


class EmbedCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(KEY_VARIABLE, None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"),
                            (socket, "gethostbyname"), (time, "sleep")):
            guard = mock.patch.object(owner, name,
                                      side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.embed = importlib.import_module("filingqa.embed")

    def use_key(self, value=MADE_UP_KEY):
        os.environ[KEY_VARIABLE] = value

    def openai(self, statuses=(), events=None, vector=raw_vector, change=None, raw=None):
        """An OpenAI embedder on a fake transport and a recording sleeper."""
        events = [] if events is None else events
        transport = FakeTransport(statuses, events, vector, change, raw)
        sleeper = Sleeper(events)
        return self.embed.OpenAIEmbedder(transport=transport, sleeper=sleeper), transport, sleeper

    def assert_rows(self, actual, expected, places=6):
        self.assertIsInstance(actual, np.ndarray)
        self.assertEqual(actual.dtype, np.float32)
        self.assertEqual(actual.shape, (len(expected), len(expected[0]) if expected else 0))
        for index, row in enumerate(expected):
            for position, value in enumerate(row):
                self.assertAlmostEqual(float(actual[index][position]), value, places=places,
                                       msg=f"row {index}, position {position}")


# ---------------------------------------------------------------------------------------
# EM1: the fake
# ---------------------------------------------------------------------------------------
class FakeEmbedderIdentityTests(EmbedCase):
    def test_defaults_are_sixteen_dimensions_and_512_tokens(self):
        fake = self.embed.FakeEmbedder()
        self.assertEqual((fake.name, fake.dims, fake.max_tokens), ("fake-16", 16, 512))

    def test_the_name_carries_the_dimensions(self):
        fake = self.embed.FakeEmbedder(64)
        self.assertEqual((fake.name, fake.dims, fake.max_tokens), ("fake-64", 64, 512))

    def test_dims_and_max_tokens_are_taken_by_keyword_too(self):
        fake = self.embed.FakeEmbedder(dims=8, max_tokens=3)
        self.assertEqual((fake.name, fake.dims, fake.max_tokens), ("fake-8", 8, 3))

    def test_the_fake_has_no_count_tokens(self):
        """F93, F103."""
        for fake in (self.embed.FakeEmbedder(), self.embed.FakeEmbedder(64, max_tokens=3),
                     self.embed.load_embedder("fake"), self.embed.load_embedder("fake-32")):
            self.assertFalse(hasattr(fake, "count_tokens"))
        self.assertFalse(hasattr(self.embed.FakeEmbedder, "count_tokens"))

    def test_the_module_imports_neither_torch_nor_sentence_transformers(self):
        """F89: the local model is not part of this build."""
        for line in inspect.getsource(self.embed).splitlines():
            words = line.replace(",", " ").split()
            if words[:1] in (["import"], ["from"]):
                self.assertNotIn("torch", [word.split(".")[0] for word in words], line)
                self.assertNotIn("sentence_transformers",
                                 [word.split(".")[0] for word in words], line)


class FakeEmbedderTokenTests(EmbedCase):
    """F93 drops `count_tokens`, so the tokens are seen through the rows they give."""

    def same_rows(self, text, spelled_out, dims=512):
        rows = self.embed.FakeEmbedder(dims).embed([text, spelled_out], "passage")
        self.assertTrue(rows[0].any(), text)
        self.assertTrue(np.array_equal(rows[0], rows[1]), f"{text!r} against {spelled_out!r}")

    def test_punctuation_separates_and_is_no_token(self):
        self.same_rows("tariff, risks; (again)!", "tariff risks again")
        self.same_rows("10-K filed 2026-02-25", "10 k filed 2026 02 25")

    def test_the_underscore_separates(self):
        self.same_rows("snake_case under_score", "snake case under score")
        self.same_rows("_tariff_", "tariff")

    def test_letters_beyond_ascii_are_letters(self):
        fake = self.embed.FakeEmbedder(512)
        rows = fake.embed(["café", "caf", "Élan", "lan"], "passage")
        self.assertFalse(np.array_equal(rows[0], rows[1]))
        self.assertFalse(np.array_equal(rows[2], rows[3]))
        self.assert_rows(rows[:1], [fake_row("café", 512)])
        self.assertAlmostEqual(float(rows[0][452]), -1.0, places=6)   # by hand: 452, -1

    def test_a_digit_run_is_a_token(self):
        """`42` is place 4 of 16 with +1."""
        rows = self.embed.FakeEmbedder().embed(["42"], "passage")
        self.assertAlmostEqual(float(rows[0][4]), 1.0, places=6)


class FakeEmbedderRowTests(EmbedCase):
    def test_one_token_puts_one_at_its_place(self):
        """Worked by hand from SHA-256: `tariff` is place 11 with -1, `lithium` 15 with +1,
        `cobalt` 1 with +1, of 16."""
        fake = self.embed.FakeEmbedder()
        rows = fake.embed(["tariff", "lithium", "cobalt"], "passage")
        expected = [[0.0] * 16 for _ in range(3)]
        expected[0][11] = -1.0
        expected[1][15] = 1.0
        expected[2][1] = 1.0
        self.assert_rows(rows, expected)

    def test_tokens_add_up_and_the_row_is_made_length_one(self):
        """`alpha` is place 13 with +1 and `beta` place 7 with -1: two places of 1/sqrt(2)."""
        rows = self.embed.FakeEmbedder().embed(["alpha beta"], "passage")
        expected = [0.0] * 16
        expected[13] = 1 / math.sqrt(2)
        expected[7] = -1 / math.sqrt(2)
        self.assert_rows(rows, [expected])

    def test_a_repeated_token_adds_each_time(self):
        """`tariff tariff tariff lithium`: -3 at 11 and +1 at 15, over sqrt(10)."""
        rows = self.embed.FakeEmbedder().embed(["tariff tariff tariff lithium"], "passage")
        expected = [0.0] * 16
        expected[11] = -3 / math.sqrt(10)
        expected[15] = 1 / math.sqrt(10)
        self.assert_rows(rows, [expected])

    def test_rows_match_the_rule_for_several_sizes(self):
        texts = ["Cobalt sourcing tariff lithium risks persist.",
                 "NVDA 10-K period ending 2026-01-25. Export controls widened sharply.",
                 "Élan café, 42 units; snake_case", "x"]
        for dims in (1, 2, 8, 16, 64, 512):
            with self.subTest(dims=dims):
                rows = self.embed.FakeEmbedder(dims).embed(texts, "passage")
                self.assert_rows(rows, [fake_row(text, dims) for text in texts])

    def test_the_result_is_a_float32_array_of_one_row_for_each_text(self):
        rows = self.embed.FakeEmbedder(8).embed(["one", "two", "three"], "query")
        self.assertIsInstance(rows, np.ndarray)
        self.assertEqual(rows.dtype, np.float32)
        self.assertEqual(rows.shape, (3, 8))

    def test_every_row_with_a_token_has_length_one(self):
        rows = self.embed.FakeEmbedder().embed(
            ["tariff", "alpha beta", "Cobalt sourcing tariff lithium risks persist."], "passage")
        for row in rows:
            self.assertAlmostEqual(math.sqrt(sum(float(value) ** 2 for value in row)), 1.0,
                                   places=6)

    def test_a_text_with_no_token_is_a_row_of_zeros(self):
        rows = self.embed.FakeEmbedder().embed(["", "  ", "-- __ !!"], "passage")
        self.assert_rows(rows, [[0.0] * 16] * 3)
        self.assertFalse(np.isnan(rows).any())

    def test_tokens_that_cancel_leave_a_row_of_zeros(self):
        """`alpha` and `gamma` are both place 13 of 16, with +1 and -1."""
        rows = self.embed.FakeEmbedder().embed(["alpha gamma"], "passage")
        self.assert_rows(rows, [[0.0] * 16])
        self.assertFalse(np.isnan(rows).any())

    def test_an_empty_list_gives_no_row_of_the_right_width(self):
        for dims in (16, 64):
            rows = self.embed.FakeEmbedder(dims).embed([], "passage")
            self.assertIsInstance(rows, np.ndarray)
            self.assertEqual(rows.shape, (0, dims))
            self.assertEqual(rows.dtype, np.float32)

    def test_case_and_punctuation_do_not_change_a_row(self):
        fake = self.embed.FakeEmbedder()
        rows = fake.embed(["Tariff RISKS, lithium!", "tariff risks lithium"], "passage")
        self.assertTrue(np.array_equal(rows[0], rows[1]))

    def test_equal_texts_give_equal_rows_in_one_call_and_across_calls(self):
        fake = self.embed.FakeEmbedder()
        text = "Cobalt sourcing tariff lithium risks persist."
        first = fake.embed([text, "other words", text], "passage")
        second = self.embed.FakeEmbedder().embed([text], "passage")
        self.assertTrue(np.array_equal(first[0], first[2]))
        self.assertTrue(np.array_equal(first[0], second[0]))

    def test_the_kind_does_not_change_the_result(self):
        fake = self.embed.FakeEmbedder()
        texts = ["tariff lithium risks", "alpha beta"]
        self.assertTrue(np.array_equal(fake.embed(texts, "passage"), fake.embed(texts, "query")))

    def test_an_unknown_kind_is_refused(self):
        fake = self.embed.FakeEmbedder()
        for kind in ("document", "Passage", "queries"):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError) as caught:
                    fake.embed(["tariff"], kind)
                self.assertEqual(str(caught.exception), f"unknown kind: {kind}")

    def test_an_unknown_kind_is_refused_for_an_empty_list_too(self):
        with self.assertRaises(ValueError) as caught:
            self.embed.FakeEmbedder().embed([], "document")
        self.assertEqual(str(caught.exception), "unknown kind: document")

    def test_only_the_first_max_tokens_tokens_count(self):
        fake = self.embed.FakeEmbedder(16, max_tokens=2)
        rows = fake.embed(["tariff lithium cobalt cobalt cobalt", "tariff lithium"], "passage")
        self.assertTrue(np.array_equal(rows[0], rows[1]))
        self.assert_rows(rows, [fake_row("tariff lithium", 16)] * 2)

    def test_exactly_max_tokens_tokens_all_count(self):
        fake = self.embed.FakeEmbedder(16, max_tokens=3)
        rows = fake.embed(["tariff lithium cobalt"], "passage")
        self.assert_rows(rows, [fake_row("tariff lithium cobalt", 16)])
        self.assertNotAlmostEqual(float(rows[0][1]), 0.0, places=3)   # cobalt, the third

    def test_texts_that_share_words_are_nearer_than_texts_that_share_none(self):
        """B7: a test can make the right passage nearest by construction."""
        fake = self.embed.FakeEmbedder(512)
        rows = fake.embed(["tariff lithium risks", "tariff lithium exposure",
                           "nickel hedges supply"], "passage")
        shared = float(rows[0] @ rows[1])
        none = float(rows[0] @ rows[2])
        self.assertAlmostEqual(shared, 2 / 3, places=6)
        self.assertAlmostEqual(none, 0.0, places=6)


# ---------------------------------------------------------------------------------------
# EM3: load_embedder
# ---------------------------------------------------------------------------------------
class LoadEmbedderTests(EmbedCase):
    def test_fake_is_the_fake_with_its_defaults(self):
        loaded = self.embed.load_embedder("fake")
        self.assertIsInstance(loaded, self.embed.FakeEmbedder)
        self.assertEqual((loaded.name, loaded.dims, loaded.max_tokens), ("fake-16", 16, 512))

    def test_fake_with_a_number_is_the_fake_of_that_size(self):
        for name, dims in (("fake-1", 1), ("fake-16", 16), ("fake-32", 32), ("fake-512", 512)):
            with self.subTest(name=name):
                loaded = self.embed.load_embedder(name)
                self.assertIsInstance(loaded, self.embed.FakeEmbedder)
                self.assertEqual((loaded.name, loaded.dims, loaded.max_tokens), (name, dims, 512))

    def test_the_fake_needs_no_key(self):
        self.assertNotIn(KEY_VARIABLE, os.environ)
        rows = self.embed.load_embedder("fake-8").embed(["tariff"], "query")
        self.assertEqual(rows.shape, (1, 8))

    def test_the_model_name_gives_the_openai_embedder_and_asks_nothing(self):
        """F99. Making it sends nothing: `setUp` turns a connection into an error."""
        self.use_key()
        loaded = self.embed.load_embedder(MODEL)
        self.assertIsInstance(loaded, self.embed.OpenAIEmbedder)
        self.assertEqual((loaded.name, loaded.dims, loaded.max_tokens), (MODEL, DIMS, 8191))

    def test_the_model_name_needs_no_key_until_a_request(self):
        """F98: the key is read at the first request, so loading does not ask for it."""
        self.assertNotIn(KEY_VARIABLE, os.environ)
        loaded = self.embed.load_embedder(MODEL)
        self.assertEqual((loaded.name, loaded.dims), (MODEL, DIMS))

    def test_any_other_name_is_refused(self):
        for name in ("text-embedding-3-large", "BAAI/bge-small-en-v1.5", "openai", "", "FAKE",
                     "Fake-16", "fake-", "fake-0", "fake--3", "fake-x", "fake-1.5", "fake16",
                     "fake-16 ", " fake", "fakes", "text-embedding-3-small "):
            with self.subTest(name=name):
                self.use_key()
                with self.assertRaises(ValueError) as caught:
                    self.embed.load_embedder(name)
                self.assertEqual(str(caught.exception), f"unknown embedder: {name}")


# ---------------------------------------------------------------------------------------
# F85: the OpenAI embedder's identity, request and rows
# ---------------------------------------------------------------------------------------
class OpenAIIdentityTests(EmbedCase):
    def test_the_model_and_its_size(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        self.assertEqual((embedder.name, embedder.dims), (MODEL, DIMS))
        self.assertEqual(transport.calls, [])

    def test_the_input_limit_is_8191_tokens(self):
        """F89 names the model's limit; B7 has every embedder carry `max_tokens`."""
        self.use_key()
        embedder, _, _ = self.openai()
        self.assertEqual(embedder.max_tokens, 8191)

    def test_it_is_made_without_a_key_and_without_a_request(self):
        """F98: the key is read at the first request."""
        self.assertNotIn(KEY_VARIABLE, os.environ)
        embedder, transport, _ = self.openai()
        self.assertEqual((embedder.name, embedder.dims, embedder.max_tokens), (MODEL, DIMS, 8191))
        self.assertTrue(callable(embedder.embed))
        self.assertEqual(transport.calls, [])

    def test_embed_error_is_an_exception(self):
        self.assertTrue(issubclass(self.embed.EmbedError, Exception))


class OpenAIRequestTests(EmbedCase):
    def test_one_request_to_the_embeddings_endpoint(self):
        self.use_key()
        embedder, transport, sleeper = self.openai()
        embedder.embed(["Tariff risks rose."], "passage")
        self.assertEqual(len(transport.calls), 1)
        url, headers, body = transport.calls[0]
        self.assertEqual(url, ENDPOINT)
        self.assertIsInstance(url, str)
        self.assertIsInstance(headers, dict)
        self.assertIsInstance(body, bytes)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(payload["dimensions"], DIMS)
        self.assertIs(type(payload["dimensions"]), int)
        self.assertEqual(payload["input"], ["Tariff risks rose."])
        self.assertEqual(sleeper.waits, [])

    def test_several_texts_reach_the_endpoint_in_order_as_a_list_of_strings(self):
        """However many requests they are sent in (F98: a request need not be full)."""
        self.use_key()
        embedder, transport, _ = self.openai()
        texts = ["Tariff risks rose.", "Lithium supply eased.", "Cobalt"]
        embedder.embed(texts, "passage")
        self.assertEqual(transport.inputs(), texts)
        for url, _, body in transport.calls:
            self.assertEqual(url, ENDPOINT)
            payload = json.loads(body)
            self.assertIsInstance(payload["input"], list)
            self.assertEqual((payload["model"], payload["dimensions"]), (MODEL, DIMS))

    def test_the_key_of_the_environment_is_sent_as_the_bearer(self):
        for key in (MADE_UP_KEY, "sk-another-made-up-key-0001"):
            with self.subTest(key=key):
                self.use_key(key)
                embedder, transport, _ = self.openai()
                embedder.embed(["tariff"], "passage")
                self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {key}")

    def test_the_body_is_declared_as_json(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        embedder.embed(["tariff"], "passage")
        declared = header(transport.calls[0][1], "Content-Type")
        self.assertIsNotNone(declared)
        self.assertTrue(declared.lower().startswith("application/json"), declared)

    def test_text_beyond_ascii_reaches_the_endpoint_whole(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        texts = ["Élan café — naïve “quotes” 円", "line one\nline two\ttab"]
        embedder.embed(texts, "passage")
        self.assertEqual(transport.inputs(), texts)

    def test_a_query_is_one_request_with_the_same_model(self):
        """F90: one embeddings request per search, with the same model."""
        self.use_key()
        embedder, transport, _ = self.openai()
        question = "What export and supply risks does NVIDIA flag in its latest filings?"
        rows = embedder.embed([question], "query")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0][0], ENDPOINT)
        self.assertEqual(transport.payloads[0]["model"], MODEL)
        self.assertEqual(transport.payloads[0]["dimensions"], DIMS)
        self.assertEqual(transport.payloads[0]["input"], [question])
        self.assertEqual(rows.shape, (1, DIMS))


class OpenAIRowTests(EmbedCase):
    def test_one_float32_row_for_each_text_in_order(self):
        self.use_key()
        embedder, _, _ = self.openai()
        texts = ["tariff lithium risks", "nickel hedges", "cobalt"]
        rows = embedder.embed(texts, "passage")
        self.assert_rows(rows, [unit(raw_vector(text)) for text in texts])

    def test_rows_are_made_length_one(self):
        """F86. The fake endpoint answers rows of length 2.5 and more."""
        self.use_key()
        embedder, _, _ = self.openai()
        texts = ["tariff", "tariff lithium risks cobalt", "alpha beta gamma 42"]
        for text in texts:
            self.assertGreater(math.sqrt(sum(value * value for value in raw_vector(text))), 2.0)
        rows = embedder.embed(texts, "passage")
        for row in rows:
            self.assertAlmostEqual(math.sqrt(sum(float(value) ** 2 for value in row)), 1.0,
                                   places=6)

    def test_a_query_row_is_made_length_one_too(self):
        self.use_key()
        embedder, _, _ = self.openai()
        rows = embedder.embed(["tariff lithium risks"], "query")
        self.assert_rows(rows, [unit(raw_vector("tariff lithium risks"))])

    def test_a_row_of_zeros_stays_zeros(self):
        """B7: each row is of length 1, or all zero."""
        self.use_key()
        embedder, _, _ = self.openai(vector=lambda text: [0.0] * DIMS)
        rows = embedder.embed(["tariff"], "passage")
        self.assertFalse(np.isnan(rows).any())
        self.assert_rows(rows, [[0.0] * DIMS])

    def test_an_empty_list_gives_no_row_of_the_right_width(self):
        """B7: one row for each text."""
        self.use_key()
        embedder, _, _ = self.openai()
        rows = embedder.embed([], "passage")
        self.assertIsInstance(rows, np.ndarray)
        self.assertEqual(rows.shape, (0, DIMS))


# ---------------------------------------------------------------------------------------
# F98: what is sent for an odd text, and how the answer is read
# ---------------------------------------------------------------------------------------
class OpenAIAnswerTests(EmbedCase):
    def test_rows_are_placed_by_their_index(self):
        for name, change in (("backwards", lambda data: data[::-1]),
                             ("rotated", lambda data: data[2:] + data[:2]),
                             ("in order", lambda data: data)):
            with self.subTest(name):
                self.use_key()
                embedder, _, _ = self.openai(change=change)
                texts = ["tariff lithium", "cobalt", "nickel hedges supply", "alpha", "beta 42"]
                rows = embedder.embed(texts, "passage")
                self.assert_rows(rows, [unit(raw_vector(text)) for text in texts])

    def test_rows_are_placed_by_their_index_in_every_request(self):
        self.use_key()
        embedder, transport, _ = self.openai(change=lambda data: data[::-1])
        texts = [f"word{number} tariff" for number in range(300)]
        rows = embedder.embed(texts, "passage")
        self.assertGreaterEqual(len(transport.calls), 2)
        self.assert_rows(rows[:3], [unit(raw_vector(text)) for text in texts[:3]])
        self.assert_rows(rows[254:258], [unit(raw_vector(text)) for text in texts[254:258]])
        self.assert_rows(rows[297:], [unit(raw_vector(text)) for text in texts[297:]])

    def assert_bad_vectors_at_once(self, texts, kind="passage", **answer):
        """F98, F103: `EmbedError("bad vectors")` after one request and no wait."""
        self.use_key()
        embedder, transport, sleeper = self.openai(**answer)
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(texts, kind)
        self.assertEqual(str(caught.exception), "bad vectors")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(sleeper.waits, [])

    def test_a_missing_row_is_bad_vectors(self):
        """Each change leaves the first request without one of its rows, however many texts
        that request holds."""
        def another_s_index(data):
            return [dict(data[0], index=len(data))] + data[1:]

        def twice_the_last(data):
            return data[1:] + [data[-1]] if len(data) > 1 else []

        for name, change in (("the last is missing", lambda data: data[:-1]),
                             ("the first is missing", lambda data: data[1:]),
                             ("none came", lambda data: []),
                             ("an index beyond the texts", another_s_index),
                             ("one index twice, one never", twice_the_last)):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(name, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, change=change)

    def test_a_row_of_another_size_is_bad_vectors(self):
        def resized(position, size):
            def change(data):
                item = data[min(position, len(data) - 1)]
                item["embedding"] = (item["embedding"] + [0.5])[:size]
                return data
            return change

        for name, change in (("one number more", resized(1, DIMS + 1)),
                             ("one number fewer", resized(2, DIMS - 1)),
                             ("the first, one fewer", resized(0, DIMS - 1)),
                             ("no number", resized(0, 0))):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(name, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, change=change)

    def test_every_row_of_another_size_is_bad_vectors_for_a_query_too(self):
        self.assert_bad_vectors_at_once(["a question"], "query", vector=lambda text: [1.0] * 1536)

    def test_a_200_that_is_not_json_is_bad_vectors(self):
        """F103."""
        for raw in (b"<html><body>Bad gateway</body></html>", b"", b"not json", b'{"data": [',
                    b"\xff\xfe\x00"):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(raw=raw, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, raw=raw)

    def test_bad_vectors_after_a_retry_are_not_asked_again(self):
        self.use_key()
        embedder, transport, sleeper = self.openai([503], change=lambda data: data[:-1])
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "bad vectors")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(sleeper.waits, [1])

    def test_an_empty_text_is_sent_as_one_space(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        rows = embedder.embed(["tariff", "", "cobalt", ""], "passage")
        self.assertEqual(transport.inputs(), ["tariff", " ", "cobalt", " "])
        self.assert_rows(rows, [unit(raw_vector(text)) for text in ("tariff", " ", "cobalt", " ")])

    def test_an_empty_query_is_sent_as_one_space(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        rows = embedder.embed([""], "query")
        self.assertEqual(transport.inputs(), [" "])
        self.assertEqual(rows.shape, (1, DIMS))

    def test_a_text_of_spaces_is_sent_as_it_is(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        embedder.embed(["   ", "\n", " tariff "], "passage")
        self.assertEqual(transport.inputs(), ["   ", "\n", " tariff "])

    def test_the_kind_is_not_checked_and_changes_nothing(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        texts = ["tariff lithium"]
        expected = [unit(raw_vector(text)) for text in texts]
        for kind in ("passage", "query", "document", "", None):
            with self.subTest(kind=kind):
                self.assert_rows(embedder.embed(texts, kind), expected)
        self.assertEqual(len(transport.calls), 5)
        self.assertEqual(transport.payloads[0], transport.payloads[1])
        self.assertEqual(transport.payloads[0], transport.payloads[4])


# ---------------------------------------------------------------------------------------
# F86: batches
# ---------------------------------------------------------------------------------------
class OpenAIBatchTests(EmbedCase):
    def check_batches(self, texts):
        self.use_key()
        embedder, transport, sleeper = self.openai()
        rows = embedder.embed(texts, "passage")
        self.assertEqual(transport.inputs(), texts, "every text once, in order")
        for payload in transport.payloads:
            self.assertGreaterEqual(len(payload["input"]), 1)
            self.assertLessEqual(len(payload["input"]), MAX_INPUTS)
            if len(payload["input"]) > 1:   # F98: a text over the limit is sent alone
                self.assertLessEqual(sum(len(text) for text in payload["input"]), MAX_CHARACTERS)
            self.assertEqual((payload["model"], payload["dimensions"]), (MODEL, DIMS))
        self.assertEqual(rows.shape, (len(texts), DIMS))
        self.assertEqual(sleeper.waits, [])
        return rows, transport

    def test_no_request_holds_more_than_256_inputs(self):
        for count in (1, 256, 257, 513):
            with self.subTest(count=count):
                self.check_batches([f"passage number {number}" for number in range(count)])

    def test_257_inputs_are_more_than_one_request(self):
        _, transport = self.check_batches([f"passage {number}" for number in range(257)])
        self.assertGreaterEqual(len(transport.calls), 2)

    def test_rows_of_several_requests_come_back_in_the_order_of_the_texts(self):
        texts = [f"word{number} tariff" for number in range(600)]
        rows, _ = self.check_batches(texts)
        for index in (0, 1, 255, 256, 257, 511, 512, 599):
            position, sign = place(f"word{index}", DIMS)
            self.assertNotAlmostEqual(float(rows[index][position]), 0.0, places=3,
                                      msg=f"row {index} is not the row of text {index}")
        self.assert_rows(rows[254:259], [unit(raw_vector(text)) for text in texts[254:259]])

    def test_no_request_holds_more_than_250000_characters(self):
        for sizes in ([100_000] * 5, [249_999, 1, 1], [1, 249_999, 1], [60_000] * 9,
                      [250_000, 250_000], [200_000, 50_001, 49_999, 200_000]):
            with self.subTest(sizes=sizes):
                self.check_batches(["x" * size for size in sizes])

    def test_one_character_over_the_limit_is_two_requests(self):
        _, transport = self.check_batches(["x" * 125_000, "y" * 125_001])
        self.assertEqual(len(transport.calls), 2)

    def test_both_limits_hold_together(self):
        """300 passages of 1,500 characters: 256 of them would be 384,000 characters."""
        texts = [f"{number:04d} " + "z" * 1_495 for number in range(300)]
        self.assertEqual({len(text) for text in texts}, {1_500})
        _, transport = self.check_batches(texts)
        self.assertGreaterEqual(len(transport.calls), 2)

    def test_a_text_over_the_limit_is_sent_alone(self):
        """F98."""
        for sizes in ([250_001], [10, 250_001, 10], [300_000, 300_000], [10, 10, 400_000],
                      [250_001, 10, 10]):
            with self.subTest(sizes=sizes):
                texts = [chr(97 + number) * size for number, size in enumerate(sizes)]
                rows, transport = self.check_batches(texts)
                for payload in transport.payloads:
                    if any(len(text) > MAX_CHARACTERS for text in payload["input"]):
                        self.assertEqual(len(payload["input"]), 1)
                self.assertEqual(rows.shape, (len(sizes), DIMS))

    def test_many_short_texts_after_long_ones_are_still_held_to_256(self):
        self.check_batches(["x" * 240_000] + [f"t{number}" for number in range(600)])


# ---------------------------------------------------------------------------------------
# F86: retries, waits and the error
# ---------------------------------------------------------------------------------------
class OpenAIRetryTests(EmbedCase):
    def test_a_429_or_a_5xx_is_asked_again_after_a_wait(self):
        for status in (429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.openai([status], events)
                rows = embedder.embed(["tariff lithium"], "passage")
                self.assertEqual(events, ["request", "sleep", "request"])
                self.assertEqual(sleeper.waits, [1])
                self.assert_rows(rows, [unit(raw_vector("tariff lithium"))])

    def test_the_request_asked_again_is_the_same_request(self):
        self.use_key()
        embedder, transport, _ = self.openai([503, 429])
        embedder.embed(["tariff lithium"], "passage")
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(transport.payloads[0], transport.payloads[1])
        self.assertEqual(transport.payloads[0], transport.payloads[2])
        self.assertEqual({call[0] for call in transport.calls}, {ENDPOINT})
        for _, headers, _ in transport.calls:
            self.assertEqual(header(headers, "Authorization"), f"Bearer {MADE_UP_KEY}")

    def test_each_wait_is_twice_the_one_before(self):
        self.use_key()
        events = []
        embedder, transport, sleeper = self.openai([429, 503, 429, 500, 429], events)
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(events, ["request", "sleep"] * 5 + ["request"])
        self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16])   # F98: 1 second, then doubling
        self.assert_rows(rows, [unit(raw_vector("tariff"))])

    def test_the_fifth_retry_may_still_succeed(self):
        """F86 as confirmed: "retries up to five times" is one request and five more."""
        self.use_key()
        embedder, transport, sleeper = self.openai([429] * 5)
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 6)
        self.assertEqual(rows.shape, (1, DIMS))

    def test_after_five_retries_it_fails_naming_the_status(self):
        """F86 as confirmed: the sixth refusal in a row is the error; nothing waits after it."""
        for status in (429, 500, 503):
            with self.subTest(status=status):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.openai([status] * 6, events)
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(events, ["request", "sleep"] * 5 + ["request"])
                self.assertEqual(transport.statuses, [])
                self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16])

    def test_it_does_not_go_on_asking_after_the_error(self):
        self.use_key()
        embedder, transport, sleeper = self.openai([503] * 40)
        with self.assertRaises(self.embed.EmbedError):
            embedder.embed([f"passage {number}" for number in range(600)], "passage")
        self.assertEqual(len(transport.calls), 6)
        self.assertEqual(len(sleeper.waits), 5)

    def test_the_count_of_retries_belongs_to_one_request(self):
        """F86 as confirmed: two requests that each need five retries both succeed. F103:
        the wait starts again at 1 second for each of them."""
        self.use_key()
        transport = FakeTransport()
        sleeper = Sleeper()
        refused = {}

        def five_refusals_each(url, headers, body):
            """Refuses every request five times, then answers it."""
            refused[body] = refused.get(body, 0) + 1
            transport.statuses = [429] if refused[body] <= 5 else []
            return transport(url, headers, body)

        embedder = self.embed.OpenAIEmbedder(transport=five_refusals_each, sleeper=sleeper)
        texts = [f"passage {number}" for number in range(257)]
        rows = embedder.embed(texts, "passage")
        self.assertGreaterEqual(len(refused), 2)
        self.assertEqual(set(refused.values()), {6})
        self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16] * len(refused))
        self.assert_rows(rows[255:257], [unit(raw_vector(text)) for text in texts[255:257]])

    def test_another_4xx_is_an_error_at_once(self):
        """F98: no second request and no wait; the error names the status (F86)."""
        for status in (400, 401, 403, 404, 413, 422):
            with self.subTest(status=status):
                self.use_key()
                embedder, transport, sleeper = self.openai([status])
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeper.waits, [])

    def test_a_4xx_after_a_retry_is_an_error_at_once(self):
        self.use_key()
        embedder, transport, sleeper = self.openai([503, 400])
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertIn("400", str(caught.exception))
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(sleeper.waits, [1])

    def test_a_network_error_or_a_timeout_is_asked_again_like_a_5xx(self):
        """F98. The transport raises instead of answering."""
        for name, make in (("timeout", lambda: TimeoutError("timed out")),
                           ("connection reset", lambda: ConnectionResetError("reset by peer")),
                           ("connection refused", lambda: ConnectionRefusedError("refused")),
                           ("os error", lambda: OSError("network is unreachable")),
                           ("url error", lambda: urllib.error.URLError("no route to host"))):
            with self.subTest(name):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.openai([make(), make()], events)
                rows = embedder.embed(["tariff lithium"], "passage")
                self.assertEqual(events, ["request", "sleep", "request", "sleep", "request"])
                self.assertEqual(sleeper.waits, [1, 2])
                self.assertEqual(transport.payloads[0], transport.payloads[2])
                self.assert_rows(rows, [unit(raw_vector("tariff lithium"))])

    def test_network_errors_and_refusals_share_the_five_retries(self):
        self.use_key()
        embedder, transport, sleeper = self.openai(
            [TimeoutError("timed out"), 503, ConnectionResetError("reset"), 429, OSError("down")])
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 6)
        self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16])
        self.assertEqual(rows.shape, (1, DIMS))

    def test_after_five_retries_a_network_error_is_an_embed_error(self):
        for make in (lambda: TimeoutError("timed out"), lambda: OSError("network is down")):
            self.use_key()
            events = []
            embedder, transport, sleeper = self.openai([make() for _ in range(9)], events)
            with self.assertRaises(self.embed.EmbedError):
                embedder.embed(["tariff"], "passage")
            self.assertEqual(events, ["request", "sleep"] * 5 + ["request"])
            self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16])

    def test_the_wait_starts_again_at_one_second_in_the_next_call(self):
        """F103, across calls of one embedder as across requests of one call."""
        self.use_key()
        embedder, transport, sleeper = self.openai([503, 503, 503, 200, 429, 200, 500, 500])
        for _ in range(3):
            embedder.embed(["tariff"], "passage")
        self.assertEqual(sleeper.waits, [1, 2, 4, 1, 1, 2])

    def test_a_3xx_is_an_error_at_once(self):
        """F103. The fake transport would answer 200 to a second request."""
        for status in (301, 302, 304, 307, 308):
            with self.subTest(status=status):
                self.use_key()
                embedder, transport, sleeper = self.openai([status])
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeper.waits, [])

    def test_a_transport_error_that_is_no_os_error_reaches_the_caller(self):
        """F103: the same exception, after one request and no wait."""
        for error in (RuntimeError("transport broke"), KeyError("status"), ValueError("bad url"),
                      ZeroDivisionError("oops")):
            with self.subTest(error=type(error).__name__):
                self.use_key()
                embedder, transport, sleeper = self.openai([error])
                with self.assertRaises(type(error)) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIs(caught.exception, error)
                self.assertNotIsInstance(caught.exception, self.embed.EmbedError)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeper.waits, [])

    def test_no_wait_is_ever_longer_than_30_seconds(self):
        """F98's cap. With five retries a request's waits end at 16 seconds (F103: each
        request starts again at 1), so the cap is never reached."""
        self.use_key()
        transport = FakeTransport()
        sleeper = Sleeper()
        refused = {}

        def five_refusals_each(url, headers, body):
            refused[body] = refused.get(body, 0) + 1
            transport.statuses = [503] if refused[body] <= 5 else []
            return transport(url, headers, body)

        embedder = self.embed.OpenAIEmbedder(transport=five_refusals_each, sleeper=sleeper)
        rows = embedder.embed([f"passage {number}" for number in range(700)], "passage")
        self.assertEqual(rows.shape, (700, DIMS))
        self.assertGreaterEqual(len(refused), 3)
        self.assertEqual(sleeper.waits, [1, 2, 4, 8, 16] * len(refused))
        self.assertLessEqual(max(sleeper.waits), 30)

    def test_a_success_needs_no_wait(self):
        self.use_key()
        embedder, transport, sleeper = self.openai()
        embedder.embed([f"passage {number}" for number in range(600)], "passage")
        self.assertEqual(sleeper.waits, [])


# ---------------------------------------------------------------------------------------
# F85: the key
# ---------------------------------------------------------------------------------------
class OpenAIKeyTests(EmbedCase):
    def rendered(self, error):
        """Everything an error would show: its text, its arguments and its whole chain."""
        return "\n".join([str(error), repr(error), repr(error.args), repr(vars(error)),
                          "".join(traceback.format_exception(error))])

    def test_a_missing_key_is_refused_at_the_first_request_and_nothing_is_sent(self):
        """F98: making the embedder asks for no key; the first request does."""
        self.assertNotIn(KEY_VARIABLE, os.environ)
        for kind in ("passage", "query"):
            with self.subTest(kind=kind):
                transport = FakeTransport()
                embedder = self.embed.OpenAIEmbedder(transport=transport, sleeper=Sleeper())
                with self.assertRaises(ValueError) as caught:
                    embedder.embed(["tariff"], kind)
                self.assertEqual(str(caught.exception), "no embedding key")
                self.assertNotIsInstance(caught.exception, self.embed.EmbedError)
                self.assertEqual(transport.calls, [])

    def test_an_empty_key_is_a_missing_key(self):
        self.use_key("")
        embedder, transport, sleeper = self.openai()
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])
        self.assertEqual(sleeper.waits, [])

    def test_a_key_set_after_the_embedder_is_made_is_the_key_sent(self):
        """F98: the key is read at the first request, not when the embedder is made."""
        embedder, transport, _ = self.openai()
        self.use_key("sk-made-up-and-set-late-0002")
        embedder.embed(["tariff"], "passage")
        self.assertEqual(header(transport.calls[0][1], "Authorization"),
                         "Bearer sk-made-up-and-set-late-0002")

    def test_the_key_present_when_the_embedder_was_made_is_not_the_one_kept(self):
        self.use_key("sk-made-up-and-set-early-0003")
        embedder, transport, _ = self.openai()
        self.use_key(MADE_UP_KEY)
        embedder.embed(["tariff"], "passage")
        self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {MADE_UP_KEY}")

    def test_a_key_taken_away_before_the_first_request_is_missing(self):
        self.use_key()
        embedder, transport, _ = self.openai()
        del os.environ[KEY_VARIABLE]
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])

    def test_the_key_is_not_in_the_error_after_the_retries(self):
        """The fake endpoint's refusals quote the key in their body."""
        self.use_key()
        embedder, transport, _ = self.openai([429] * 6)
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 6)
        self.assertNotIn(MADE_UP_KEY, self.rendered(caught.exception))
        self.assertNotIn(MADE_UP_KEY[-12:], self.rendered(caught.exception))

    def test_the_key_is_not_in_the_error_of_a_refused_key(self):
        for status in (400, 401, 403):
            with self.subTest(status=status):
                self.use_key()
                embedder, transport, _ = self.openai([status])
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertNotIn(MADE_UP_KEY, self.rendered(caught.exception))
                self.assertNotIn(MADE_UP_KEY[-12:], self.rendered(caught.exception))

    def test_the_key_is_not_in_the_error_of_a_network_failure(self):
        """A transport's own error may quote the request it could not send."""
        self.use_key()
        failures = [OSError(f"could not send Authorization: Bearer {MADE_UP_KEY}")
                    for _ in range(6)]
        embedder, transport, _ = self.openai(failures)
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 6)
        self.assertNotIn(MADE_UP_KEY, self.rendered(caught.exception))
        self.assertNotIn(MADE_UP_KEY[-12:], self.rendered(caught.exception))
        self.assertNotIn(MADE_UP_KEY[:12], self.rendered(caught.exception))

    def test_the_key_is_not_in_the_error_of_bad_vectors(self):
        self.use_key()
        embedder, _, _ = self.openai(change=lambda data: data[:-1])
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff", "lithium"], "passage")
        self.assertNotIn(MADE_UP_KEY, self.rendered(caught.exception))
        echoing = f'<html>bad gateway for Bearer {MADE_UP_KEY}'.encode()
        embedder, _, _ = self.openai(raw=echoing)
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertNotIn(MADE_UP_KEY, self.rendered(caught.exception))
        self.assertNotIn(MADE_UP_KEY[-12:], self.rendered(caught.exception))

    def test_the_key_is_not_in_what_an_index_takes_from_the_embedder(self):
        """An index stores the name and the size (B6, F87). The key is read at the first
        request (F98), so they are looked at after one, and after a refused one."""
        self.use_key()
        embedder, _, _ = self.openai()
        embedder.embed(["tariff"], "passage")
        refused, _, _ = self.openai([401])
        with self.assertRaises(self.embed.EmbedError):
            refused.embed(["tariff"], "passage")
        for used in (embedder, refused):
            self.assertEqual((used.name, used.dims, used.max_tokens), (MODEL, DIMS, 8191))
            self.assertIs(type(used.name), str)
            self.assertIs(type(used.dims), int)

    def test_the_key_is_never_logged_or_printed(self):
        """Every record any logger handles is kept, whatever the logger's own handlers and
        whether it passes records on; the transport's errors and refusals quote the key."""
        self.use_key()
        records = []
        root = logging.getLogger()
        level = root.level
        was_disabled = logging.root.manager.disable
        handled = mock.patch.object(logging.Logger, "handle",
                                    lambda logger, record: records.append(record))
        printed, errors = io.StringIO(), io.StringIO()
        root.setLevel(logging.NOTSET)
        logging.disable(logging.NOTSET)
        module_logger = logging.getLogger(self.embed.__name__)
        module_level = module_logger.level
        handled.start()
        try:
            module_logger.setLevel(logging.NOTSET)
            module_logger.disabled = False
            with redirect_stdout(printed), redirect_stderr(errors), \
                    mock.patch.object(sys, "__stdout__", printed), \
                    mock.patch.object(sys, "__stderr__", errors):
                embedder, _, _ = self.openai([429, 503])
                embedder.embed([f"passage {number}" for number in range(300)], "passage")
                embedder.embed(["a question"], "query")
                failing, _, _ = self.openai([500] * 6)
                with self.assertRaises(self.embed.EmbedError):
                    failing.embed(["tariff"], "passage")
                refused, _, _ = self.openai([401])
                with self.assertRaises(self.embed.EmbedError):
                    refused.embed(["tariff"], "passage")
                quoting = [OSError(f"could not send Authorization: Bearer {MADE_UP_KEY}")
                           for _ in range(6)]
                dropped, _, _ = self.openai(quoting)
                with self.assertRaises(self.embed.EmbedError):
                    dropped.embed(["tariff"], "passage")
                once, _, _ = self.openai([TimeoutError(f"timed out sending {MADE_UP_KEY}")])
                once.embed(["tariff"], "passage")
                garbled, _, _ = self.openai(raw=f"<html>{MADE_UP_KEY}</html>".encode())
                with self.assertRaises(self.embed.EmbedError):
                    garbled.embed(["tariff"], "passage")
        finally:
            module_logger.setLevel(module_level)
            handled.stop()
            root.setLevel(level)
            logging.disable(was_disabled)
        logged = "\n".join(
            f"{record.getMessage()} {record.args!r} {vars(record)!r}" for record in records)
        for text in (logged, printed.getvalue(), errors.getvalue()):
            self.assertNotIn(MADE_UP_KEY, text)
            self.assertNotIn(MADE_UP_KEY[-12:], text)


if __name__ == "__main__":
    unittest.main()
