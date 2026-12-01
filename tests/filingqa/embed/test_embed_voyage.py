"""EM4 (design-v1-s2.md, rulings F108, F110 and F111): the Voyage embedder, `embed.VoyageEmbedder`, and
`load_embedder("voyage-4-large")`; and ruling F105, the cleaning of a key, for the Voyage
embedder and for the OpenAI embedder, whose tests in test_embed.py were written before it.

F108 builds the Voyage embedder "like the OpenAI embedder", so the names of F92 are used
again: `VoyageEmbedder(transport=..., sleeper=...)`, `transport(url, headers, body) ->
(status, body)` with the request as JSON in bytes, `sleeper(seconds)`, `embed.EmbedError`.

The shapes the fake transport answers are the ones the run of 2026-12-01 met (the script and
log beside the measured vectors): a 200 is `{"object": "list", "data": [{"object":
"embedding", "embedding": [...], "index": 0}, ...], "model": "voyage-4-large", "usage":
{"total_tokens": n}}`; a 429 is `{"detail": "You have exceeded the project's Tokens Per
Minute (TPM) rate limit ..."}`; no rate-limit header came with either. A refusal's body here
also quotes the key, so that a test can see the body reach no error and no log.

What F108 states and is tested: the model and its 1,024 dimensions; the address; `model`,
`input` and `input_type` (`document` for a passage, `query` for a query); the key of
`VOYAGE_API_KEY`, read at the first request and cleaned (F105); at most 64 inputs and
100,000 characters a request; a 429, a 5xx or a transport `OSError` asked again up to eight
times after waits of 1, 2, 4, 8, 16, 30, 30 and 30 seconds, starting again at 1 for each
request; rows placed by `index` and made unit-length float32; `EmbedError` and `bad vectors`
as F98, F103 and F104 have them for the OpenAI embedder; the three kinds of name
`load_embedder` knows.

A request may hold fewer texts than the limits allow (F98), so a test that counts requests
embeds one text.

F110 adds: `max_tokens` is 32,000; the body holds exactly the three keys; an empty text is
sent as one space and a text over 100,000 characters alone, and the kind is not checked, as
F98 has them for the OpenAI embedder; cleaning a key strips spaces, tabs, carriage returns
and line feeds only, and a refused key is not remembered.

F111: any kind other than `query` is sent as `document`; F110.4's "other white space is no
key" is the Voyage embedder's rule only, and the OpenAI embedder stays as built.

Left untested: a NUL in a key, which an environment variable cannot hold; the transport an
embedder uses when none is given, of which no ruling says anything (every test injects one).

F108.3 is tested at the end through the index module as built (IX1, IX2): an index made with
this embedder names its model, is refused for the other model's name, and holds no key.

Eleven tests pass before EM4 is built and are marked DELIBERATE PIN: the eight of F105 for
the OpenAI embedder, and three that EM4 must leave as they are.

No test opens a socket, sleeps or reads a real key: `setUp` makes a connection or a sleep an
error and takes `VOYAGE_API_KEY` and `OPENAI_API_KEY` out of the environment, and a test
that needs a key sets a made-up one. The file is skipped where numpy is not installed."""
import hashlib
import importlib
import io
import json
import logging
import math
import os
import socket
import sqlite3
import sys
import tempfile
import time
import traceback
import unittest
import urllib.error
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

try:
    import numpy as np
except ImportError:
    np = None

NO_NUMPY = "numpy is not installed: the embedder tests need it"
VOYAGE_VARIABLE = "VOYAGE_API_KEY"
OPENAI_VARIABLE = "OPENAI_API_KEY"
VOYAGE_KEY = "pa-made-up-for-the-tests-3Hk8Vt1Zq6"
OPENAI_KEY = "sk-made-up-for-the-tests-7Qz4Lw9Xr2"
VOYAGE_ENDPOINT = "https://api.voyageai.com/v1/embeddings"
OPENAI_ENDPOINT = "https://api.openai.com/v1/embeddings"
VOYAGE_MODEL = "voyage-4-large"
OPENAI_MODEL = "text-embedding-3-small"
VOYAGE_DIMS = 1024
OPENAI_DIMS = 512
MAX_INPUTS = 64
MAX_CHARACTERS = 100_000
WAITS = [1, 2, 4, 8, 16, 30, 30, 30]   # F108: eight retries
RATE_LIMITED = ("You have exceeded the project's Tokens Per Minute (TPM) rate limit of "
                "3,000,000 tokens per minute for voyage-4-large. In the minute before this "
                "request, you used 2,987,094 tokens.")


def tokens(text):
    """Runs of letters and digits, lower-cased."""
    return "".join(c if c.isalnum() else " " for c in text.lower()).split()


def raw_vector(text, dims=VOYAGE_DIMS):
    """What the fake endpoint answers for a text: numbers that are NOT of length 1, so that
    a test can see the embedder make them so. A text of no word gets one 4."""
    row = [0.0] * dims
    for token in tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        row[int.from_bytes(digest[:4], "big") % dims] += 2.5 if digest[4] % 2 == 0 else -2.5
    if not any(row):
        row[0] = 4.0
    return row


def unit(row):
    length = math.sqrt(sum(value * value for value in row))
    return [value / length for value in row] if length else list(row)


class FakeTransport:
    """The injected transport: `transport(url, headers, body) -> (status, body)`.

    It answers the statuses it was given, one a request, and then 200 in the measured shape.
    An exception among the statuses is raised. A refusal's body is the measured `detail`
    object, with the key added."""

    def __init__(self, statuses=(), events=None, dims=VOYAGE_DIMS, change=None, raw=None,
                 key=VOYAGE_KEY):
        self.statuses = list(statuses)
        self.events = [] if events is None else events
        self.dims = dims
        self.change = change    # changes the list under "data" before it is sent
        self.raw = raw          # bytes answered with a 200 in place of the JSON
        self.key = key
        self.calls = []
        self.payloads = []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        payload = json.loads(body)
        self.payloads.append(payload)
        self.events.append("request")
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, BaseException):
            raise status
        if status != 200:
            detail = {"detail": f"{RATE_LIMITED} Provided API key: {self.key}."}
            return status, json.dumps(detail).encode("utf-8")
        if self.raw is not None:
            return 200, self.raw
        data = [{"object": "embedding", "embedding": raw_vector(text, self.dims), "index": index}
                for index, text in enumerate(payload["input"])]
        if self.change is not None:
            data = self.change(data)
        answer = {"object": "list", "data": data, "model": payload["model"],
                  "usage": {"total_tokens": 7 * len(payload["input"])}}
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
    found = [value for key, value in dict(headers).items() if key.lower() == name.lower()]
    return found[0] if found else None


class Case(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(VOYAGE_VARIABLE, None)
        os.environ.pop(OPENAI_VARIABLE, None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"),
                            (socket, "gethostbyname"), (socket, "gethostbyname_ex"),
                            (time, "sleep")):
            guard = mock.patch.object(owner, name,
                                      side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.embed = importlib.import_module("filingqa.embed")

    def use_key(self, value=VOYAGE_KEY, variable=VOYAGE_VARIABLE):
        os.environ[variable] = value

    def voyage(self, statuses=(), events=None, **answer):
        """A Voyage embedder on a fake transport and a recording sleeper."""
        events = [] if events is None else events
        transport = FakeTransport(statuses, events, **answer)
        sleeper = Sleeper(events)
        return self.embed.VoyageEmbedder(transport=transport, sleeper=sleeper), transport, sleeper

    def openai(self, statuses=()):
        transport = FakeTransport(statuses, dims=OPENAI_DIMS, key=OPENAI_KEY)
        sleeper = Sleeper()
        return self.embed.OpenAIEmbedder(transport=transport, sleeper=sleeper), transport, sleeper

    def assert_rows(self, actual, texts, dims=VOYAGE_DIMS):
        """One unit-length float32 row for each text, the fake endpoint's row for it."""
        self.assertIsInstance(actual, np.ndarray)
        self.assertEqual(actual.dtype, np.float32)
        self.assertEqual(actual.shape, (len(texts), dims))
        expected = np.array([unit(raw_vector(text, dims)) for text in texts], dtype=np.float64)
        worst = float(np.max(np.abs(actual.astype(np.float64) - expected))) if texts else 0.0
        self.assertLess(worst, 1e-6)

    def rendered(self, error):
        """Everything an error would show: the traceback as printed, and the text, the
        arguments and the attributes of the error and of every error it was raised from
        (a cause, or a context that is not suppressed)."""
        parts = ["".join(traceback.format_exception(error))]
        seen = set()
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            parts += [str(error), repr(error), repr(error.args), repr(vars(error)),
                      repr(getattr(error, "doc", None)), repr(getattr(error, "object", None))]
            error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        return "\n".join(parts)

    def assert_key_absent(self, text, key=VOYAGE_KEY):
        """Not the key, nor its start, its end or either half."""
        half = len(key) // 2
        for part in (key, key[:12], key[-12:], key[:half], key[half:]):
            self.assertNotIn(part, text)


# ---------------------------------------------------------------------------------------
# F108.1: identity and request
# ---------------------------------------------------------------------------------------
class VoyageIdentityTests(Case):
    def test_the_model_and_its_size(self):
        embedder, transport, _ = self.voyage()
        self.assertEqual((embedder.name, embedder.dims), (VOYAGE_MODEL, VOYAGE_DIMS))
        self.assertIs(type(embedder.name), str)
        self.assertIs(type(embedder.dims), int)
        self.assertEqual(transport.calls, [])

    def test_it_has_the_interface_of_f93(self):
        """`name`, `dims`, `max_tokens` and `embed`. F110.1: 32,000 tokens."""
        embedder, _, _ = self.voyage()
        self.assertIs(type(embedder.max_tokens), int)
        self.assertEqual(embedder.max_tokens, 32000)
        self.assertTrue(callable(embedder.embed))
        self.assertFalse(hasattr(embedder, "count_tokens"))

    def test_it_is_made_without_a_key_and_without_a_request(self):
        self.assertNotIn(VOYAGE_VARIABLE, os.environ)
        embedder, transport, sleeper = self.voyage()
        self.assertEqual(embedder.name, VOYAGE_MODEL)
        self.assertEqual(transport.calls, [])
        self.assertEqual(sleeper.waits, [])

    def test_it_is_another_embedder_than_openai_s(self):
        """F108.3: an index names its model, so the two names must differ."""
        voyage, _, _ = self.voyage()
        openai, _, _ = self.openai()
        self.assertNotEqual(voyage.name, openai.name)
        self.assertEqual((openai.name, openai.dims), (OPENAI_MODEL, OPENAI_DIMS))


class VoyageRequestTests(Case):
    def test_one_passage_is_one_request_to_voyage_s_endpoint(self):
        self.use_key()
        embedder, transport, sleeper = self.voyage()
        embedder.embed(["Tariff risks rose."], "passage")
        self.assertEqual(len(transport.calls), 1)
        url, headers, body = transport.calls[0]
        self.assertEqual(url, VOYAGE_ENDPOINT)
        self.assertIsInstance(headers, dict)
        self.assertIsInstance(body, bytes)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["model"], VOYAGE_MODEL)
        self.assertEqual(payload["input"], ["Tariff risks rose."])
        self.assertEqual(payload["input_type"], "document")
        self.assertEqual(sleeper.waits, [])

    def test_a_passage_is_a_document_and_a_query_is_a_query(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        embedder.embed(["Tariff risks rose."], "passage")
        embedder.embed(["What tariff risks does the company name?"], "query")
        embedder.embed(["Lithium supply eased."], "passage")
        self.assertEqual([payload["input_type"] for payload in transport.payloads],
                         ["document", "query", "document"])
        self.assertEqual([payload["model"] for payload in transport.payloads], [VOYAGE_MODEL] * 3)
        self.assertEqual({call[0] for call in transport.calls}, {VOYAGE_ENDPOINT})

    def test_a_query_is_one_request_with_the_text_as_given(self):
        """F90: one embeddings request for a search."""
        self.use_key()
        embedder, transport, _ = self.voyage()
        question = "What export and supply risks does NVIDIA flag in its latest filings?"
        rows = embedder.embed([question], "query")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.payloads[0]["input"], [question])
        self.assertEqual(transport.payloads[0]["input_type"], "query")
        self.assert_rows(rows, [question])

    def test_every_request_of_a_long_list_has_the_kind_s_input_type(self):
        self.use_key()
        for kind, input_type in (("passage", "document"), ("query", "query")):
            with self.subTest(kind=kind):
                embedder, transport, _ = self.voyage()
                embedder.embed([f"passage {number}" for number in range(200)], kind)
                self.assertGreaterEqual(len(transport.calls), 4)
                self.assertEqual({payload["input_type"] for payload in transport.payloads},
                                 {input_type})

    def test_the_body_holds_exactly_three_keys(self):
        """F110.3: `model`, `input`, `input_type` and no other, in every request: the first,
        a later one of a long list, a query's, and one sent again after a refusal."""
        self.use_key()
        embedder, transport, _ = self.voyage([429, 503])
        embedder.embed([f"passage {number}" for number in range(150)], "passage")
        embedder.embed(["a question"], "query")
        embedder.embed(["", "x" * 100_001], "passage")
        self.assertGreaterEqual(len(transport.payloads), 8)
        for payload in transport.payloads:
            self.assertIsInstance(payload, dict)
            self.assertEqual(set(payload), {"model", "input", "input_type"})
            self.assertEqual(payload["model"], VOYAGE_MODEL)
            self.assertIn(payload["input_type"], ("document", "query"))
            for text in payload["input"]:
                self.assertIs(type(text), str)

    def test_the_key_of_the_environment_is_sent_as_the_bearer(self):
        for key in (VOYAGE_KEY, "pa-another-made-up-key-0001"):
            with self.subTest(key=key):
                self.use_key(key)
                embedder, transport, _ = self.voyage()
                embedder.embed(["tariff"], "passage")
                self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {key}")

    def test_the_body_is_declared_as_json(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        embedder.embed(["tariff"], "passage")
        declared = header(transport.calls[0][1], "Content-Type")
        self.assertIsNotNone(declared)
        self.assertTrue(declared.lower().startswith("application/json"), declared)

    def test_several_texts_reach_the_endpoint_in_order_as_a_list_of_strings(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        texts = ["Tariff risks rose.", "Élan café — naïve “quotes” 円", "line one\nline two\ttab"]
        embedder.embed(texts, "passage")
        self.assertEqual(transport.inputs(), texts)
        for payload in transport.payloads:
            self.assertIsInstance(payload["input"], list)


# ---------------------------------------------------------------------------------------
# F108.1: rows
# ---------------------------------------------------------------------------------------
class VoyageRowTests(Case):
    def test_one_unit_length_float32_row_for_each_text_in_order(self):
        self.use_key()
        embedder, _, _ = self.voyage()
        texts = ["tariff lithium risks", "nickel hedges", "cobalt", "alpha beta gamma 42"]
        for text in texts:
            self.assertGreater(math.sqrt(sum(v * v for v in raw_vector(text))), 2.0)
        rows = embedder.embed(texts, "passage")
        self.assert_rows(rows, texts)
        for row in rows:
            self.assertAlmostEqual(float(np.linalg.norm(row.astype(np.float64))), 1.0, places=6)

    def test_a_query_row_is_made_length_one_too(self):
        self.use_key()
        embedder, _, _ = self.voyage()
        self.assert_rows(embedder.embed(["tariff lithium risks"], "query"), ["tariff lithium risks"])

    def test_rows_are_placed_by_their_index(self):
        for name, change in (("backwards", lambda data: data[::-1]),
                             ("rotated", lambda data: data[2:] + data[:2]),
                             ("in order", lambda data: data)):
            with self.subTest(name):
                self.use_key()
                embedder, _, _ = self.voyage(change=change)
                texts = ["tariff lithium", "cobalt", "nickel hedges supply", "alpha", "beta 42"]
                self.assert_rows(embedder.embed(texts, "passage"), texts)

    def test_rows_are_placed_by_their_index_in_every_request(self):
        self.use_key()
        embedder, transport, _ = self.voyage(change=lambda data: data[::-1])
        texts = [f"word{number} tariff" for number in range(150)]
        rows = embedder.embed(texts, "passage")
        self.assertGreaterEqual(len(transport.calls), 3)
        self.assert_rows(rows, texts)

    def test_a_row_of_zeros_stays_zeros(self):
        """B7: each row is of length 1, or all zero."""
        self.use_key()

        def zeros(data):
            for item in data:
                item["embedding"] = [0.0] * VOYAGE_DIMS
            return data

        embedder, _, _ = self.voyage(change=zeros)
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(rows.shape, (1, VOYAGE_DIMS))
        self.assertFalse(np.isnan(rows).any())
        self.assertFalse(rows.any())

    def test_an_empty_list_gives_no_row_of_the_right_width_and_no_request(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        rows = embedder.embed([], "passage")
        self.assertIsInstance(rows, np.ndarray)
        self.assertEqual(rows.shape, (0, VOYAGE_DIMS))
        self.assertEqual(rows.dtype, np.float32)
        self.assertEqual(transport.calls, [])

    def test_an_empty_list_needs_no_key(self):
        """F98: the key is read at the first request, and no text is no request."""
        self.assertNotIn(VOYAGE_VARIABLE, os.environ)
        for value in (None, "", "not a key \x7f"):
            if value is not None:
                self.use_key(value)
            for kind in ("passage", "query"):
                with self.subTest(value=value, kind=kind):
                    embedder, transport, _ = self.voyage()
                    rows = embedder.embed([], kind)
                    self.assertEqual((rows.shape, rows.dtype), ((0, VOYAGE_DIMS), np.float32))
                    self.assertEqual(transport.calls, [])


# ---------------------------------------------------------------------------------------
# F110.2: an empty text and an unknown kind, as F98 has them for the OpenAI embedder
# ---------------------------------------------------------------------------------------
class VoyageOddInputTests(Case):
    def test_an_empty_text_is_sent_as_one_space(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        rows = embedder.embed(["tariff", "", "cobalt", ""], "passage")
        self.assertEqual(transport.inputs(), ["tariff", " ", "cobalt", " "])
        self.assert_rows(rows, ["tariff", " ", "cobalt", " "])

    def test_an_empty_query_is_sent_as_one_space(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        rows = embedder.embed([""], "query")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.inputs(), [" "])
        self.assertEqual(transport.payloads[0]["input_type"], "query")
        self.assertEqual(rows.shape, (1, VOYAGE_DIMS))

    def test_a_text_of_spaces_is_sent_as_it_is(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        embedder.embed(["   ", "\n", " tariff "], "passage")
        self.assertEqual(transport.inputs(), ["   ", "\n", " tariff "])

    def test_a_kind_that_is_neither_is_not_refused_and_changes_no_row(self):
        """F110.2, F111.2: the kind is not checked, and any kind other than `query` is sent
        as `document`."""
        self.use_key()
        embedder, transport, sleeper = self.voyage()
        kinds = ("document", "Passage", "Query", "QUERY", " query", "queries", "", None)
        for kind in kinds:
            with self.subTest(kind=kind):
                rows = embedder.embed(["tariff lithium"], kind)
                self.assert_rows(rows, ["tariff lithium"])
                self.assertEqual(transport.payloads[-1]["input_type"], "document")
        self.assertEqual(len(transport.calls), len(kinds))
        self.assertEqual(transport.inputs(), ["tariff lithium"] * len(kinds))
        self.assertEqual(sleeper.waits, [])

    def test_a_kind_that_is_neither_is_not_what_refuses_a_missing_key(self):
        """No error of its own comes before the key's."""
        embedder, transport, _ = self.voyage()
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "document")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])


# ---------------------------------------------------------------------------------------
# F108.1: at most 64 inputs and 100,000 characters a request
# ---------------------------------------------------------------------------------------
class VoyageBatchTests(Case):
    def check_batches(self, texts, kind="passage"):
        """Both limits hold on what is sent (an empty text is sent as one space)."""
        self.use_key()
        embedder, transport, sleeper = self.voyage()
        rows = embedder.embed(texts, kind)
        sent = [text or " " for text in texts]
        self.assertEqual(transport.inputs(), sent, "every text once, in order")
        for payload in transport.payloads:
            self.assertGreaterEqual(len(payload["input"]), 1)
            self.assertLessEqual(len(payload["input"]), MAX_INPUTS)
            if len(payload["input"]) > 1:   # F111.2: a text over the limit is sent alone
                self.assertLessEqual(sum(len(text) for text in payload["input"]), MAX_CHARACTERS)
            self.assertEqual((payload["model"], payload["input_type"]),
                             (VOYAGE_MODEL, "query" if kind == "query" else "document"))
        self.assertEqual(rows.shape, (len(texts), VOYAGE_DIMS))
        self.assertEqual(sleeper.waits, [])
        return rows, transport

    def test_the_limits_hold_for_queries_as_for_passages(self):
        for name, texts in (("65", [f"question {number}" for number in range(65)]),
                            ("66", [f"question {number}" for number in range(66)]),
                            ("200", [f"question {number}" for number in range(200)]),
                            ("two halves and one", ["x" * 50_000, "y" * 50_001]),
                            ("five long", [chr(97 + number) * 40_000 for number in range(5)]),
                            ("one over the limit", ["q", "x" * 100_001, "q"])):
            with self.subTest(name):
                rows, transport = self.check_batches(texts, "query")
                self.assertGreaterEqual(len(transport.calls), 2)
                self.assert_rows(rows, texts)

    def test_an_empty_text_counts_as_the_one_space_it_is_sent_as(self):
        """100,000 characters and an empty text are 100,001 characters once sent."""
        for texts in (["x" * 100_000, ""], ["", "x" * 100_000], ["x" * 99_999, "", ""],
                      ["x" * 99_998, "", "", ""]):
            with self.subTest(sizes=[len(text) for text in texts]):
                _, transport = self.check_batches(texts)
                self.assertGreaterEqual(len(transport.calls), 2)
        self.check_batches(["x" * 99_999, ""])
        self.check_batches([""] * 130)

    def test_no_request_holds_more_than_64_inputs(self):
        for count in (1, 64, 65, 129, 256):
            with self.subTest(count=count):
                self.check_batches([f"passage number {number}" for number in range(count)])

    def test_65_inputs_are_more_than_one_request(self):
        _, transport = self.check_batches([f"passage {number}" for number in range(65)])
        self.assertGreaterEqual(len(transport.calls), 2)

    def test_rows_of_several_requests_come_back_in_the_order_of_the_texts(self):
        texts = [f"word{number} tariff" for number in range(200)]
        rows, _ = self.check_batches(texts)
        self.assert_rows(rows, texts)

    def test_no_request_holds_more_than_100000_characters(self):
        for sizes in ([40_000] * 5, [99_999, 1, 1], [1, 99_999, 1], [30_000] * 9,
                      [100_000, 100_000], [80_000, 20_001, 19_999, 80_000]):
            with self.subTest(sizes=sizes):
                self.check_batches([chr(97 + number) * size for number, size in enumerate(sizes)])

    def test_one_character_over_the_limit_is_two_requests(self):
        _, transport = self.check_batches(["x" * 50_000, "y" * 50_001])
        self.assertEqual(len(transport.calls), 2)

    def test_both_limits_hold_together(self):
        """64 passages of 1,500 characters are 96,000 characters; of 1,600, 102,400."""
        for size in (1_500, 1_600, 4_000):
            with self.subTest(size=size):
                texts = [f"{number:04d} " + "z" * (size - 5) for number in range(130)]
                self.assertEqual({len(text) for text in texts}, {size})
                _, transport = self.check_batches(texts)
                self.assertGreaterEqual(len(transport.calls), 3)

    def test_a_text_over_the_limit_is_sent_alone(self):
        """F110.2, as F98 for the OpenAI embedder: whole, in a request of its own."""
        for sizes in ([100_001], [10, 100_001, 10], [150_000, 150_000], [10, 10, 250_000],
                      [100_001, 10, 10]):
            with self.subTest(sizes=sizes):
                texts = [chr(97 + number) * size for number, size in enumerate(sizes)]
                rows, transport = self.check_batches(texts)
                long_ones = 0
                for payload in transport.payloads:
                    if any(len(text) > MAX_CHARACTERS for text in payload["input"]):
                        self.assertEqual(len(payload["input"]), 1)
                        long_ones += 1
                self.assertEqual(long_ones, sum(size > MAX_CHARACTERS for size in sizes))
                self.assert_rows(rows, texts)

    def test_many_short_texts_after_a_long_one_are_still_held_to_64(self):
        self.check_batches(["x" * 99_000] + [f"t{number}" for number in range(200)])


# ---------------------------------------------------------------------------------------
# F108.1: eight retries, waits of 1, 2, 4, 8, 16, 30, 30, 30
# ---------------------------------------------------------------------------------------
class VoyageRetryTests(Case):
    def test_a_429_or_a_5xx_is_asked_again_after_one_second(self):
        for status in (429, 500, 502, 503, 504, 529):
            with self.subTest(status=status):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.voyage([status], events)
                rows = embedder.embed(["tariff lithium"], "passage")
                self.assertEqual(events, ["request", "sleep", "request"])
                self.assertEqual(sleeper.waits, [1])
                self.assertEqual(transport.payloads[0], transport.payloads[1])
                self.assertEqual(transport.calls[0][0], transport.calls[1][0])
                self.assert_rows(rows, ["tariff lithium"])

    def test_the_waits_are_1_2_4_8_16_30_30_30(self):
        self.use_key()
        events = []
        embedder, transport, sleeper = self.voyage([429, 503, 429, 500, 429, 429, 502, 429], events)
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(events, ["request", "sleep"] * 8 + ["request"])
        self.assertEqual(sleeper.waits, WAITS)
        self.assertEqual(len(transport.calls), 9)
        self.assert_rows(rows, ["tariff"])
        for _, headers, _ in transport.calls:
            self.assertEqual(header(headers, "Authorization"), f"Bearer {VOYAGE_KEY}")

    def test_each_shorter_run_of_refusals_waits_the_start_of_the_list(self):
        for refusals in range(9):
            with self.subTest(refusals=refusals):
                self.use_key()
                embedder, transport, sleeper = self.voyage([429] * refusals)
                embedder.embed(["tariff"], "passage")
                self.assertEqual(sleeper.waits, WAITS[:refusals])
                self.assertEqual(len(transport.calls), refusals + 1)

    def test_after_eight_retries_it_fails_naming_the_status(self):
        """Nine refusals in a row are the error; nothing waits after the last."""
        for status in (429, 500, 503):
            with self.subTest(status=status):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.voyage([status] * 9, events)
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(events, ["request", "sleep"] * 8 + ["request"])
                self.assertEqual(sleeper.waits, WAITS)
                self.assertEqual(transport.statuses, [])

    def test_it_does_not_go_on_asking_after_the_error(self):
        self.use_key()
        embedder, transport, sleeper = self.voyage([503] * 60)
        with self.assertRaises(self.embed.EmbedError):
            embedder.embed([f"passage {number}" for number in range(200)], "passage")
        self.assertEqual(len(transport.calls), 9)
        self.assertEqual(sleeper.waits, WAITS)

    def test_the_count_and_the_waits_start_again_for_each_request(self):
        """Every request is refused eight times and then answered."""
        self.use_key()
        transport = FakeTransport()
        sleeper = Sleeper()
        refused = {}

        def eight_refusals_each(url, headers, body):
            payload = json.loads(body)   # a request is known by what it says, not its bytes
            request = (payload["model"], payload["input_type"], tuple(payload["input"]))
            refused[request] = refused.get(request, 0) + 1
            transport.statuses = [429] if refused[request] <= 8 else []
            return transport(url, headers, body)

        embedder = self.embed.VoyageEmbedder(transport=eight_refusals_each, sleeper=sleeper)
        texts = [f"passage {number}" for number in range(130)]
        rows = embedder.embed(texts, "passage")
        self.assertGreaterEqual(len(refused), 3)
        self.assertEqual(set(refused.values()), {9})
        self.assertEqual(sleeper.waits, WAITS * len(refused))
        self.assert_rows(rows, texts)

    def test_the_waits_start_again_in_the_next_call(self):
        self.use_key()
        embedder, _, sleeper = self.voyage([503, 503, 503, 200, 429, 200, 500, 500])
        for _ in range(3):
            embedder.embed(["tariff"], "passage")
        self.assertEqual(sleeper.waits, [1, 2, 4, 1, 1, 2])

    def test_a_network_error_or_a_timeout_is_asked_again_like_a_5xx(self):
        for name, make in (("timeout", lambda: TimeoutError("timed out")),
                           ("connection reset", lambda: ConnectionResetError("reset by peer")),
                           ("os error", lambda: OSError("network is unreachable")),
                           ("url error", lambda: urllib.error.URLError("no route to host"))):
            with self.subTest(name):
                self.use_key()
                events = []
                embedder, transport, sleeper = self.voyage([make(), make()], events)
                rows = embedder.embed(["tariff lithium"], "passage")
                self.assertEqual(events, ["request", "sleep", "request", "sleep", "request"])
                self.assertEqual(sleeper.waits, [1, 2])
                self.assert_rows(rows, ["tariff lithium"])

    def test_only_the_request_that_failed_is_sent_again(self):
        """A network error or a refusal on a later request does not send the earlier ones
        again: every text is answered exactly once."""
        for name, failure in (("os error", lambda: OSError("connection reset")),
                              ("timeout", lambda: TimeoutError("timed out")),
                              ("503", lambda: 503), ("429", lambda: 429)):
            with self.subTest(name):
                self.use_key()
                transport = FakeTransport()
                sleeper = Sleeper()
                asked, answered = [], []
                texts = [f"passage {number}" for number in range(150)]

                def fails_twice_after_the_first(url, headers, body):
                    inputs = json.loads(body)["input"]
                    asked.append(inputs)
                    later = inputs[0] != texts[0]
                    if later and sum(1 for seen in asked if seen == inputs) <= 2:
                        transport.statuses = [failure()]
                    else:
                        answered.extend(inputs)
                    return transport(url, headers, body)

                embedder = self.embed.VoyageEmbedder(transport=fails_twice_after_the_first,
                                                     sleeper=sleeper)
                rows = embedder.embed(texts, "passage")
                self.assertEqual(answered, texts)
                self.assertEqual(sum(1 for inputs in asked if inputs[0] == texts[0]), 1)
                requests = len({tuple(inputs) for inputs in asked})
                self.assertGreaterEqual(requests, 3)
                self.assertEqual(len(asked), 1 + 3 * (requests - 1))
                self.assertEqual(sleeper.waits, [1, 2] * (requests - 1))
                self.assert_rows(rows, texts)

    def test_network_errors_and_refusals_share_the_eight_retries(self):
        self.use_key()
        embedder, transport, sleeper = self.voyage(
            [TimeoutError("timed out"), 503, ConnectionResetError("reset"), 429, OSError("down"),
             429, TimeoutError("timed out"), 500])
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 9)
        self.assertEqual(sleeper.waits, WAITS)
        self.assert_rows(rows, ["tariff"])

    def test_after_eight_retries_a_network_error_is_an_embed_error(self):
        for make in (lambda: TimeoutError("timed out"), lambda: OSError("network is down")):
            self.use_key()
            events = []
            embedder, transport, sleeper = self.voyage([make() for _ in range(12)], events)
            with self.assertRaises(self.embed.EmbedError):
                embedder.embed(["tariff"], "passage")
            self.assertEqual(events, ["request", "sleep"] * 8 + ["request"])
            self.assertEqual(sleeper.waits, WAITS)

    def test_another_4xx_or_a_3xx_is_an_error_at_once(self):
        """F98, F103: no second request and no wait; the error names the status."""
        for status in (400, 401, 403, 404, 413, 422, 301, 302, 307):
            with self.subTest(status=status):
                self.use_key()
                embedder, transport, sleeper = self.voyage([status])
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeper.waits, [])

    def test_a_4xx_after_retries_is_an_error_at_once(self):
        self.use_key()
        embedder, transport, sleeper = self.voyage([429, 503, 400])
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertIn("400", str(caught.exception))
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(sleeper.waits, [1, 2])

    def test_a_transport_error_that_is_no_os_error_reaches_the_caller(self):
        """F103: the same exception, after one request and no wait."""
        for error in (RuntimeError("transport broke"), KeyError("status"), ValueError("bad url")):
            with self.subTest(error=type(error).__name__):
                self.use_key()
                embedder, transport, sleeper = self.voyage([error])
                with self.assertRaises(type(error)) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assertIs(caught.exception, error)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeper.waits, [])

    def test_a_success_needs_no_wait(self):
        self.use_key()
        embedder, _, sleeper = self.voyage()
        embedder.embed([f"passage {number}" for number in range(200)], "passage")
        self.assertEqual(sleeper.waits, [])


# ---------------------------------------------------------------------------------------
# F98, F103, F104: bad vectors
# ---------------------------------------------------------------------------------------
class VoyageBadVectorsTests(Case):
    def assert_bad_vectors_at_once(self, texts, kind="passage", **answer):
        self.use_key()
        embedder, transport, sleeper = self.voyage(**answer)
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(texts, kind)
        self.assertEqual(str(caught.exception), "bad vectors")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(sleeper.waits, [])

    def test_a_missing_row_is_bad_vectors(self):
        def another_s_index(data):
            return [dict(data[0], index=len(data))] + data[1:]

        def twice_the_last(data):
            return data[1:] + [data[-1]] if len(data) > 1 else []

        def first_below_zero(data):
            return [dict(data[0], index=-1)] + data[1:]

        def last_counted_from_the_end(data):
            return data[:-1] + [dict(data[-1], index=-1)]

        for name, change in (("the last is missing", lambda data: data[:-1]),
                             ("the first is missing", lambda data: data[1:]),
                             ("none came", lambda data: []),
                             ("an index beyond the texts", another_s_index),
                             ("an index of -1 for the first", first_below_zero),
                             ("an index of -1 for the last", last_counted_from_the_end),
                             ("one index twice, one never", twice_the_last)):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(name, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, change=change)

    def test_a_row_more_than_was_asked_is_bad_vectors(self):
        """F104."""
        for name, change in (("the last again", lambda data: data + [dict(data[-1])]),
                             ("one with the next index",
                              lambda data: data + [dict(data[0], index=len(data))])):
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

        for name, change in (("one number more", resized(1, VOYAGE_DIMS + 1)),
                             ("one number fewer", resized(2, VOYAGE_DIMS - 1)),
                             ("openai's size", resized(0, OPENAI_DIMS)),
                             ("no number", resized(0, 0))):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(name, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, change=change)

    def test_rows_of_openai_s_size_are_bad_vectors_for_a_query_too(self):
        self.assert_bad_vectors_at_once(["a question"], "query", dims=OPENAI_DIMS)

    def test_a_200_that_is_not_json_or_has_no_data_is_bad_vectors(self):
        """F103, F104."""
        for raw in (b"<html><body>Bad gateway</body></html>", b"", b"not json", b'{"data": [',
                    b"\xff\xfe\x00", b"{}", b'{"object": "list", "usage": {"total_tokens": 3}}',
                    b'{"detail": "ok"}', b"[]", b"null", b'{"data": null}', b'{"data": {}}'):
            for texts in (["tariff", "lithium", "cobalt"], ["tariff"]):
                with self.subTest(raw=raw, texts=len(texts)):
                    self.assert_bad_vectors_at_once(texts, raw=raw)

    def test_bad_vectors_after_a_retry_are_not_asked_again(self):
        self.use_key()
        embedder, transport, sleeper = self.voyage([429], change=lambda data: data[:-1])
        with self.assertRaises(self.embed.EmbedError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "bad vectors")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(sleeper.waits, [1])


# ---------------------------------------------------------------------------------------
# F108.1: the key of VOYAGE_API_KEY
# ---------------------------------------------------------------------------------------
class VoyageKeyTests(Case):
    def test_a_missing_key_is_refused_at_the_first_request_and_nothing_is_sent(self):
        self.assertNotIn(VOYAGE_VARIABLE, os.environ)
        for kind in ("passage", "query"):
            with self.subTest(kind=kind):
                embedder, transport, sleeper = self.voyage()
                with self.assertRaises(ValueError) as caught:
                    embedder.embed(["tariff"], kind)
                self.assertEqual(str(caught.exception), "no embedding key")
                self.assertNotIsInstance(caught.exception, self.embed.EmbedError)
                self.assertEqual(transport.calls, [])
                self.assertEqual(sleeper.waits, [])

    def test_a_key_set_after_a_refusal_for_no_key_is_used_by_the_same_embedder(self):
        """F110.5: a refusal is not remembered, also when there was no variable at all."""
        self.assertNotIn(VOYAGE_VARIABLE, os.environ)
        embedder, transport, _ = self.voyage()
        for _ in range(2):
            with self.assertRaises(ValueError) as caught:
                embedder.embed(["tariff"], "passage")
            self.assertEqual(str(caught.exception), "no embedding key")
        self.use_key("")
        with self.assertRaises(ValueError):
            embedder.embed(["tariff"], "query")
        self.assertEqual(transport.calls, [])
        self.use_key()
        rows = embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {VOYAGE_KEY}")
        self.assert_rows(rows, ["tariff"])

    def test_openai_s_key_is_not_voyage_s(self):
        """With only `OPENAI_API_KEY` set, the Voyage embedder has no key."""
        self.use_key(OPENAI_KEY, OPENAI_VARIABLE)
        embedder, transport, _ = self.voyage()
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])

    def test_voyage_s_key_is_not_openai_s(self):
        """DELIBERATE PIN: passes before EM4; EM4 must not make the OpenAI embedder read
        Voyage's variable."""
        self.use_key(VOYAGE_KEY, VOYAGE_VARIABLE)
        embedder, transport, _ = self.openai()
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])

    def test_each_embedder_sends_its_own_key_to_its_own_endpoint(self):
        self.use_key(VOYAGE_KEY, VOYAGE_VARIABLE)
        self.use_key(OPENAI_KEY, OPENAI_VARIABLE)
        voyage, to_voyage, _ = self.voyage()
        openai, to_openai, _ = self.openai()
        voyage.embed(["tariff"], "passage")
        openai.embed(["tariff"], "passage")
        self.assertEqual(to_voyage.calls[0][0], VOYAGE_ENDPOINT)
        self.assertEqual(header(to_voyage.calls[0][1], "Authorization"), f"Bearer {VOYAGE_KEY}")
        self.assertEqual(to_openai.calls[0][0], OPENAI_ENDPOINT)
        self.assertEqual(header(to_openai.calls[0][1], "Authorization"), f"Bearer {OPENAI_KEY}")
        for url, headers, body in to_voyage.calls:
            self.assertNotIn(OPENAI_KEY, f"{url} {headers!r} {body!r}")
        for url, headers, body in to_openai.calls:
            self.assertNotIn(VOYAGE_KEY, f"{url} {headers!r} {body!r}")

    def test_a_key_set_after_the_embedder_is_made_is_the_key_sent(self):
        embedder, transport, _ = self.voyage()
        self.use_key("pa-made-up-and-set-late-0002")
        embedder.embed(["tariff"], "passage")
        self.assertEqual(header(transport.calls[0][1], "Authorization"),
                         "Bearer pa-made-up-and-set-late-0002")

    def test_the_key_present_when_the_embedder_was_made_is_not_the_one_kept(self):
        self.use_key("pa-made-up-and-set-early-0003")
        embedder, transport, _ = self.voyage()
        self.use_key(VOYAGE_KEY)
        embedder.embed(["tariff"], "passage")
        self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {VOYAGE_KEY}")

    def test_a_key_taken_away_before_the_first_request_is_missing(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        del os.environ[VOYAGE_VARIABLE]
        with self.assertRaises(ValueError) as caught:
            embedder.embed(["tariff"], "passage")
        self.assertEqual(str(caught.exception), "no embedding key")
        self.assertEqual(transport.calls, [])

    def test_the_key_is_only_in_the_authorization_header(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        embedder.embed(["tariff", "lithium"], "passage")
        for url, headers, body in transport.calls:
            self.assertNotIn(VOYAGE_KEY, url)
            self.assertNotIn(VOYAGE_KEY.encode(), body)
            others = {name: value for name, value in headers.items()
                      if name.lower() != "authorization"}
            self.assertNotIn(VOYAGE_KEY, repr(others))

    def test_the_key_is_not_in_what_an_index_takes_from_the_embedder(self):
        """The key is read at the first request, so the name and the size an index stores
        are looked at after one, and after a refused one. (The index itself: the last class.)"""
        self.use_key()
        embedder, _, _ = self.voyage()
        embedder.embed(["tariff"], "passage")
        refused, _, _ = self.voyage([401])
        with self.assertRaises(self.embed.EmbedError):
            refused.embed(["tariff"], "passage")
        for used in (embedder, refused):
            self.assertEqual((used.name, used.dims, used.max_tokens),
                             (VOYAGE_MODEL, VOYAGE_DIMS, 32000))

    def test_the_key_is_in_no_error(self):
        """Every refusal's body, and the transport's own error, quote the key."""
        quoting = [OSError(f"could not send Authorization: Bearer {VOYAGE_KEY}") for _ in range(9)]
        cases = (("nine 429s", {"statuses": [429] * 9}),
                 ("nine 503s", {"statuses": [503] * 9}),
                 ("nine 500s after a 429", {"statuses": [429] + [500] * 9}),
                 ("a 401", {"statuses": [401]}),
                 ("a 400", {"statuses": [400]}),
                 ("a 302", {"statuses": [302]}),
                 ("nine network errors", {"statuses": quoting}),
                 ("a missing row", {"change": lambda data: data[:-1]}),
                 ("not json", {"raw": f"<html>bad gateway for {VOYAGE_KEY}</html>".encode()}))
        for name, answer in cases:
            with self.subTest(name):
                self.use_key()
                embedder, _, _ = self.voyage(**answer)
                with self.assertRaises(self.embed.EmbedError) as caught:
                    embedder.embed(["tariff"], "passage")
                self.assert_key_absent(self.rendered(caught.exception))

    def test_the_key_is_never_logged_or_printed(self):
        """Every record any logger handles is kept; errors and refusals quote the key."""
        self.use_key()
        records = []
        root = logging.getLogger()
        level, was_disabled = root.level, logging.root.manager.disable
        module_logger = logging.getLogger(self.embed.__name__)
        module_level = module_logger.level
        handled = mock.patch.object(logging.Logger, "handle",
                                    lambda logger, record: records.append(record))
        printed, errors = io.StringIO(), io.StringIO()
        root.setLevel(logging.NOTSET)
        logging.disable(logging.NOTSET)
        handled.start()
        try:
            module_logger.setLevel(logging.NOTSET)
            with redirect_stdout(printed), redirect_stderr(errors), \
                    mock.patch.object(sys, "__stdout__", printed), \
                    mock.patch.object(sys, "__stderr__", errors):
                embedder, _, _ = self.voyage([429, 503])
                embedder.embed([f"passage {number}" for number in range(150)], "passage")
                embedder.embed(["a question"], "query")
                for status in (429, 503, 500):
                    failing, _, _ = self.voyage([status] * 9)
                    with self.assertRaises(self.embed.EmbedError):
                        failing.embed(["tariff"], "passage")
                refused, _, _ = self.voyage([401])
                with self.assertRaises(self.embed.EmbedError):
                    refused.embed(["tariff"], "passage")
                dropped, _, _ = self.voyage(
                    [OSError(f"could not send Bearer {VOYAGE_KEY}") for _ in range(9)])
                with self.assertRaises(self.embed.EmbedError):
                    dropped.embed(["tariff"], "passage")
                once, _, _ = self.voyage([TimeoutError(f"timed out sending {VOYAGE_KEY}")])
                once.embed(["tariff"], "passage")
                garbled, _, _ = self.voyage(raw=f"<html>{VOYAGE_KEY}</html>".encode())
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
            self.assert_key_absent(text)


# ---------------------------------------------------------------------------------------
# F105: a key is cleaned before it is used, for both embedders
# ---------------------------------------------------------------------------------------
class KeyCleaning:
    """The tests of F105, run for each real embedder by the two classes below."""
    variable = None
    key = None

    def make(self):
        raise NotImplementedError

    def test_white_space_round_the_key_is_stripped(self):
        """A key read from a file with CRLF line ends, or typed with spaces, is the key."""
        for before, after in (("", "\n"), ("", "\r\n"), (" ", " "), ("\t", "\t"), ("\n", "\n"),
                              ("  \t", " \r\n\r\n"), ("\r\n", ""), ("", " ")):
            with self.subTest(before=before, after=after):
                self.use_key(before + self.key + after, self.variable)
                embedder, transport, _ = self.make()
                embedder.embed(["tariff"], "passage")
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(header(transport.calls[0][1], "Authorization"),
                                 f"Bearer {self.key}")
                for value in transport.calls[0][1].values():
                    self.assertNotIn("\n", value)
                    self.assertNotIn("\r", value)

    def test_a_clean_key_is_sent_as_it_is(self):
        for key in (self.key, "!#$%&'()*+,-./0189:;<=>?@AZ[\\]^_`az{|}~", "x", '"quoted"'):
            with self.subTest(key=key):
                self.use_key(key, self.variable)
                embedder, transport, _ = self.make()
                embedder.embed(["tariff"], "passage")
                self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {key}")

    def refused(self, value):
        self.use_key(value, self.variable)
        embedder, transport, sleeper = self.make()
        for kind in ("passage", "query"):
            with self.assertRaises(ValueError) as caught:
                embedder.embed(["tariff"], kind)
            self.assertEqual(str(caught.exception), "no embedding key")
            self.assertNotIsInstance(caught.exception, self.embed.EmbedError)
            shown = self.rendered(caught.exception)
            for part in (value, value.strip(), self.key, self.key[:12], self.key[-12:]):
                if len(part) >= 8:
                    self.assertNotIn(part, shown)
        self.assertEqual(transport.calls, [])
        self.assertEqual(sleeper.waits, [])

    def test_a_key_that_is_empty_once_stripped_is_no_key(self):
        for value in ("", " ", "\n", "\r\n", " \t \r\n "):
            with self.subTest(value=value):
                self.refused(value)

    def test_a_key_holding_white_space_is_no_key(self):
        half = len(self.key) // 2
        for inside in (" ", "\t", "\n", "\r", "\r\n", "  "):
            with self.subTest(inside=inside):
                self.refused(self.key[:half] + inside + self.key[half:])
        self.refused(self.key + "\r\n" + self.key)       # two lines of a file
        self.refused(f"Bearer {self.key}")

    def test_a_key_holding_a_control_character_is_no_key(self):
        half = len(self.key) // 2
        # An environment variable cannot hold a NUL, so it is not among them.
        for character in ("\x01", "\x07", "\x08", "\x1b", "\x7f"):
            with self.subTest(character=character):
                self.refused(self.key[:half] + character + self.key[half:])
                self.refused(character + self.key)
                self.refused(self.key + character)

    def test_a_key_holding_a_character_outside_printable_ascii_is_no_key(self):
        half = len(self.key) // 2
        for character in ("é", "ß", "–", "“", "円", "\U0001f511", "﻿", "​"):
            with self.subTest(character=character):
                self.refused(self.key[:half] + character + self.key[half:])
        self.refused("﻿" + self.key)               # a byte-order mark at a file's start
        self.refused(self.key + "​")

    def test_a_refused_key_is_never_logged_or_printed(self):
        records = []
        handled = mock.patch.object(logging.Logger, "handle",
                                    lambda logger, record: records.append(record))
        root = logging.getLogger()
        level, was_disabled = root.level, logging.root.manager.disable
        printed = io.StringIO()
        root.setLevel(logging.NOTSET)
        logging.disable(logging.NOTSET)
        handled.start()
        try:
            with redirect_stdout(printed), redirect_stderr(printed):
                half = len(self.key) // 2
                self.refused(self.key[:half] + "\r\n" + self.key[half:])
                self.refused(self.key + "\x1b")
                self.refused(self.key + "é")
        finally:
            handled.stop()
            root.setLevel(level)
            logging.disable(was_disabled)
        shown = printed.getvalue() + "\n".join(
            f"{record.getMessage()} {vars(record)!r}" for record in records)
        self.assert_key_absent(shown, self.key)

    def test_a_refused_key_is_looked_at_again_at_the_next_request(self):
        """F98: the key is read at the first request; a refusal is no request."""
        self.use_key(self.key + "\x7f", self.variable)
        embedder, transport, _ = self.make()
        with self.assertRaises(ValueError):
            embedder.embed(["tariff"], "passage")
        self.use_key(f" {self.key}\r\n", self.variable)
        embedder.embed(["tariff"], "passage")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {self.key}")


class VoyageKeyCleaningTests(KeyCleaning, Case):
    variable = VOYAGE_VARIABLE
    key = VOYAGE_KEY

    def make(self):
        return self.voyage()

    def test_only_spaces_tabs_and_line_ends_are_stripped(self):
        """F110.4: any other white space round the key, or in it, makes it no key. (For the
        Voyage embedder only: the OpenAI embedder as built strips these.)"""
        half = len(self.key) // 2
        others = {"no-break space": "\u00a0", "vertical tab": "\x0b", "form feed": "\x0c",
                  "file separator": "\x1c", "unit separator": "\x1f", "next line": "\x85",
                  "line separator": "\u2028", "ideographic space": "\u3000",
                  "en space": "\u2002"}
        for name, character in others.items():
            with self.subTest(name):
                self.refused(character + self.key)
                self.refused(self.key + character)
                self.refused(self.key[:half] + character + self.key[half:])
                self.refused(" " + self.key + character + "\r\n")
                self.refused(character)

    def test_every_mix_of_the_four_is_stripped(self):
        self.use_key(" \t\r\n\n\r\t " + self.key + "\r \n\t \r\n", self.variable)
        embedder, transport, _ = self.make()
        embedder.embed(["tariff"], "query")
        self.assertEqual(header(transport.calls[0][1], "Authorization"), f"Bearer {self.key}")


class OpenAIKeyCleaningTests(KeyCleaning, Case):
    """DELIBERATE PIN, all eight: F105 is built for the OpenAI embedder (atom EM2's gate found
    it), and test_embed.py, written before the ruling, does not hold it."""
    variable = OPENAI_VARIABLE
    key = OPENAI_KEY

    def make(self):
        return self.openai()


# ---------------------------------------------------------------------------------------
# F108.2: load_embedder
# ---------------------------------------------------------------------------------------
class LoadEmbedderTests(Case):
    def test_the_voyage_model_s_name_gives_the_voyage_embedder(self):
        self.use_key()
        loaded = self.embed.load_embedder(VOYAGE_MODEL)
        self.assertIsInstance(loaded, self.embed.VoyageEmbedder)
        self.assertEqual((loaded.name, loaded.dims, loaded.max_tokens),
                         (VOYAGE_MODEL, VOYAGE_DIMS, 32000))

    def test_it_needs_no_key_and_makes_no_request(self):
        """`setUp` turns a connection into an error and no key is set."""
        self.assertNotIn(VOYAGE_VARIABLE, os.environ)
        self.assertNotIn(OPENAI_VARIABLE, os.environ)
        loaded = self.embed.load_embedder(VOYAGE_MODEL)
        self.assertIsInstance(loaded, self.embed.VoyageEmbedder)
        self.assertEqual((loaded.name, loaded.dims), (VOYAGE_MODEL, VOYAGE_DIMS))

    def test_the_loaded_embedder_asks_for_voyage_s_key_at_its_first_request(self):
        """The real transport is never reached: the key is missing."""
        self.use_key(OPENAI_KEY, OPENAI_VARIABLE)
        loaded = self.embed.load_embedder(VOYAGE_MODEL)
        with self.assertRaises(ValueError) as caught:
            loaded.embed(["tariff"], "query")
        self.assertEqual(str(caught.exception), "no embedding key")

    def test_openai_s_model_name_still_gives_the_openai_embedder(self):
        loaded = self.embed.load_embedder(OPENAI_MODEL)
        self.assertIsInstance(loaded, self.embed.OpenAIEmbedder)
        self.assertNotIsInstance(loaded, self.embed.VoyageEmbedder)
        self.assertEqual((loaded.name, loaded.dims, loaded.max_tokens),
                         (OPENAI_MODEL, OPENAI_DIMS, 8191))

    def test_the_fake_s_names_still_give_the_fake(self):
        """DELIBERATE PIN: passes before EM4 and must after it."""
        for name, dims in (("fake", 16), ("fake-32", 32), ("fake-1024", 1024)):
            with self.subTest(name=name):
                loaded = self.embed.load_embedder(name)
                self.assertIsInstance(loaded, self.embed.FakeEmbedder)
                self.assertEqual((loaded.name, loaded.dims), (f"fake-{dims}", dims))

    def test_any_other_name_is_still_refused(self):
        """DELIBERATE PIN: passes before EM4, when every name of Voyage's is unknown; after
        it, only the one model's exact name is known."""
        for name in ("voyage", "voyage-4", "voyage-4-lite", "voyage-4-large ", " voyage-4-large",
                     "Voyage-4-Large", "VOYAGE-4-LARGE", "voyage-4-large-2", "voyage_4_large",
                     "voyage-3-large", "voyage-finance-2", "voyageai/voyage-4-large",
                     "voyage-4-large\n", "text-embedding-3-large", "text-embedding-3-small-512",
                     "openai", ""):
            with self.subTest(name=name):
                self.use_key()
                with self.assertRaises(ValueError) as caught:
                    self.embed.load_embedder(name)
                self.assertEqual(str(caught.exception), f"unknown embedder: {name}")


# ---------------------------------------------------------------------------------------
# F108.3, F85: an index made with the Voyage embedder
# ---------------------------------------------------------------------------------------
class VoyageIndexTests(Case):
    """Through `filingqa.index` as built (IX1, IX2), on a store of three passages."""

    def setUp(self):
        super().setUp()
        self.index = importlib.import_module("filingqa.index")
        self.store = importlib.import_module("filingqa.store")
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.path = self.folder / "store.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            self.store.create_schema(db)
            db.execute("INSERT INTO filing (accession, ticker, form, filed, period_end, "
                       "is_amendment) VALUES ('0000000001-26-000001', 'AAA', '10-K', "
                       "'2026-02-10', '2025-12-31', 0)")
            for ordinal, text in enumerate(("Tariff lithium exposure widened again.",
                                            "Headcount grew within engineering teams.",
                                            "Warehouse leases renewed under longer terms.")):
                db.execute("INSERT INTO block (accession, ordinal, kind, text) "
                           "VALUES ('0000000001-26-000001', ?, 'prose', ?)", (ordinal, text))
                db.execute("INSERT INTO passage (passage_id, accession, block, start, end) "
                           "VALUES (?, '0000000001-26-000001', ?, 0, ?)",
                           (f"P-{ordinal:016d}", ordinal, len(text)))
            db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
        self.out = self.folder / "index.bin"

    def build(self):
        self.use_key()
        embedder, transport, _ = self.voyage()
        report = self.index.build(self.path, self.out, embedder)
        return embedder, transport, report

    def test_the_index_names_the_voyage_model_and_its_size(self):
        embedder, transport, report = self.build()
        self.assertEqual((report["embedder"], report["dims"], report["passages"]),
                         (VOYAGE_MODEL, VOYAGE_DIMS, 3))
        self.assertEqual({payload["input_type"] for payload in transport.payloads}, {"document"})
        self.assertEqual(transport.inputs(), [
            "AAA 10-K period ending 2025-12-31. Tariff lithium exposure widened again.",
            "AAA 10-K period ending 2025-12-31. Headcount grew within engineering teams.",
            "AAA 10-K period ending 2025-12-31. Warehouse leases renewed under longer terms."])
        opened = self.index.open_index(self.out, self.store.fingerprint(self.path), VOYAGE_MODEL)
        self.addCleanup(opened.close)
        self.assertEqual((opened.embedder, opened.dims), (VOYAGE_MODEL, VOYAGE_DIMS))
        vector = embedder.embed(["Headcount grew within engineering teams."], "query")[0]
        self.assertEqual(self.index.nearest(opened, vector, None, 1)[0][0], "P-0000000000000001")

    def test_an_index_built_with_one_model_is_refused_for_the_other(self):
        """F108.3."""
        self.build()
        fingerprint = self.store.fingerprint(self.path)
        for name in (OPENAI_MODEL, "voyage-4", "fake-1024"):
            with self.subTest(name=name):
                with self.assertRaises(self.index.IndexMismatch) as caught:
                    self.index.open_index(self.out, fingerprint, name)
                self.assertEqual(caught.exception.reason, "embedder")
        openai_out = self.folder / "openai.bin"
        self.use_key(OPENAI_KEY, OPENAI_VARIABLE)
        openai, _, _ = self.openai()
        self.index.build(self.path, openai_out, openai)
        self.index.open_index(openai_out, fingerprint, OPENAI_MODEL).close()
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(openai_out, fingerprint, VOYAGE_MODEL)
        self.assertEqual(caught.exception.reason, "embedder")

    def test_the_key_is_in_no_file_the_build_leaves(self):
        """F85."""
        _, _, report = self.build()
        files = [item for item in self.folder.rglob("*") if item.is_file()]
        self.assertIn(self.out, files)
        for item in files:
            content = item.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                self.assertNotIn(VOYAGE_KEY.encode(encoding), content, item.name)
                self.assertNotIn(VOYAGE_KEY[-12:].encode(encoding), content, item.name)
        self.assertNotIn(VOYAGE_KEY, json.dumps(report))


if __name__ == "__main__":
    unittest.main()
