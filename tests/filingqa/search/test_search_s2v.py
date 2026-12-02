"""SE16 and SE17 (design-v1-s2.md, B8 and part C, group V): search_text with mode="vector"
and mode="hybrid", as rulings F8, F83, F90, F93, F97, F100 and F106 leave them.

What is read from the design, and tested here.

The steps of B8, in this order: (1) the argument checks; (2) the words, less the name words;
(3) the candidates: the first max(k, depth) of the vector list, or of the keyword list and
the vector list fused; (4) the period boost inside the first `period_window` candidates;
(5) collapsing; (6) the cut to k and the items. So a repeated paragraph is one item of a
vector list too, the copy served is chosen as SE14 says, and a group stands where its first
member stood after the boost (F46).

The vector list (SE16): `nearest(index, embedder.embed([text], "query")[0], accessions,
max(k, depth))`. `accessions` are the store's filings that pass the ticker and form filters,
so the scope is applied before any cut. The text is `vector_query`, or `query` when that is
None, exactly as given; with `drop_names` every run of letters and digits that is a name
word is deleted, and when any was, whitespace runs are made one space and the ends stripped
(F106.3), unless no word would be left. One request of the embedder for each search (F90),
of the kind "query", and none for a passage; none at all when the text has no word, a
filter list is empty or the scope holds no filing (F106.2), nor in a keyword mode, where an
index and an embedder are ignored and not checked (F106.4).

The refusals, in order (F106.1): the checks of F50 and F73, `rrf_k` last among the numbers
(an integer of 1 or more, not a bool); then "vector search needs an index and an embedder";
then IndexMismatch("embedder"); then "store has no text keys". All before any query, and
also for a call that would return nothing.

The fused list (SE17): a passage scores the sum of 1 / (rrf_k + rank) over the lists it is
in, rank from 1, rrf_k 10 unless given (F8). Order: score, then keyword rank with a passage
outside the keyword list after all inside it, then vector rank. Scores are compared exactly,
as fractions (F106.8): 1/3 + 1/6 ties with 1/4 + 1/4.

How the rankings are made by hand. Every passage of the ladder stores below has ten words,
each once, and the embedder is the deterministic fake at 2,048 dimensions (at 256 two
words of these stores fall on one position often enough to blur the orders). The text embedded
for a passage is its context line and the passage (IX1): eight more words. So a row has
eighteen words, and its score against a query of n words is the number of words it shares
with the query, divided by the square root of 18 n: the more of the query's words a passage
holds, the nearer it is. Each test first checks that reading of its own store against the
rows the index holds (assert_vector_order), with every two unequal scores clearly apart.
The keyword list is made as in test_search_s2.py: every passage a query finds holds the one
query word once among ten words, so all tie and come in accession, block, start order.

An id the index holds and the store does not is skipped after the cut (F106.7); only the
case where enough candidates remain is tested.

An index of another store, and an unfinished one, cannot reach search_text: `open_index`
refuses them (frozen in tests/filingqa/index/test_index.py), and the scorer's use of it is
tested in tests/filingqa/scorer/test_scorer_s2v.py.

A test marked DELIBERATE PIN passes before SE16: it pins what must not change, or checks
this file's own reading of its stores. Every other test fails until its atom is built.
No test opens a socket or sleeps. The whole file is skipped while numpy is not installed."""
import hashlib
import importlib
import inspect
import re
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1b import passage_id  # noqa: E402

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the vector tests need it"
SEARCH_KEYS = {"kind", "handle", "text", "ticker", "accession", "form", "filed", "passage_id"}
NEEDS_BOTH = "vector search needs an index and an embedder"
DIMS = 2048

# The eight words a vector query is made of. A ladder passage holds the first m of them.
METALS = ("copper", "nickel", "cobalt", "lithium", "zinc", "tin", "silver", "lead")
METAL_QUERY = " ".join(METALS)


def key_of(text):
    """SE7's rule, written out here so that the stores do not depend on search.text_key."""
    folded = re.sub(r"\s+", " ", text).strip().casefold()
    return "K-" + hashlib.sha256(folded.encode("utf-8")).hexdigest()[:16]


def rung(label, alpha, metals, last=None):
    """A ladder passage of ten words: a word of its own, `alpha` or a word of its own, the
    first `metals` of METALS, and words of its own to make ten. `last` replaces the tenth."""
    words = [f"note{label}", "alpha" if alpha else f"plain{label}", *METALS[:metals]]
    words += [f"pad{label}{number}" for number in range(10 - len(words))]
    if last is not None:
        words[9] = last
    assert len(words) == 10 and len(set(words)) == 10
    return " ".join(words) + "."


def filing(accession, ticker, form, filed, blocks, is_amendment=0):
    """blocks: a prose text, or (text, [cut offsets]). The period end is the filing date."""
    return {"accession": accession, "ticker": ticker, "form": form, "filed": filed,
            "is_amendment": is_amendment, "blocks": list(blocks)}


def write_store(path, filings, companies=(), text_keys=True):
    """A store written row by row, with a text key on every passage as SE8 writes it.
    text_keys=False gives a store as it was before ST22."""
    with closing(sqlite3.connect(path)) as db, db:
        store.create_schema(db)
        has_column = "text_key" in {row[1] for row in db.execute("PRAGMA table_info(passage)")}
        if text_keys and not has_column:
            db.execute("ALTER TABLE passage ADD COLUMN text_key TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS passage_by_key ON passage (text_key)")
        elif not text_keys and has_column:
            db.execute("DROP INDEX IF EXISTS passage_by_key")
            db.execute("ALTER TABLE passage DROP COLUMN text_key")
        db.execute("CREATE TABLE IF NOT EXISTS company (ticker TEXT NOT NULL, name TEXT NOT NULL, "
                   "PRIMARY KEY (ticker, name))")
        db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", list(companies))
        for item in filings:
            accession = item["accession"]
            db.execute(
                """INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment,
                                       sec_url, page_sha256, extraction_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (accession, item["ticker"], item["form"], item["filed"], item["filed"],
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
                                   (key_of(text[start:end]), identity))
                    db.execute("INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                               (identity, text[start:end]))
        db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
    return path


def evidence(source, text, block=0, word=None, start=0, end=None, chars=300, **extra):
    """The item expected for the passage [start, end) of a block (the whole block by
    default) of the filing `source`: its snippet starts at `word`, or at the passage's
    first character when no word is given, and is at most `chars` long."""
    end = len(text) if end is None else end
    passage = text[start:end]
    offset = 0 if word is None else passage.lower().index(word)
    stop = min(start + offset + chars, end)
    accession = source["accession"]
    return {"kind": "evidence", "handle": f"S-{accession}/{block}@{start + offset}-{stop}",
            "text": text[start + offset:stop], "ticker": source["ticker"], "accession": accession,
            "form": source["form"], "filed": source["filed"],
            "passage_id": passage_id(accession, block, start, end), **extra}


def repeats(filings, first_filed, last_filed, same_as_previous):
    return {"filings": filings, "first_filed": first_filed, "last_filed": last_filed,
            "same_as_previous": same_as_previous}


def similar(filings, first_filed, last_filed):
    return {"filings": filings, "first_filed": first_filed, "last_filed": last_filed}


class Recorder:
    """An embedder (`name`, `dims`, `max_tokens`, `embed`) that answers through the fake
    and keeps every request: (texts, kind)."""

    def __init__(self, inner, name=None, dims=None):
        self.inner = inner
        self.name = inner.name if name is None else name
        self.dims = inner.dims if dims is None else dims
        self.max_tokens = inner.max_tokens
        self.calls = []

    def embed(self, texts, kind):
        texts = list(texts)
        self.calls.append((texts, kind))
        return self.inner.embed(texts, kind)


class Built:
    """A store, its index opened against it, a connection, and a recording embedder of the
    index's model. `ids` names passages: label -> passage id."""

    def __init__(self, path, db, index, embedder, ids):
        self.path, self.db, self.index, self.embedder, self.ids = path, db, index, embedder, ids
        self.labels = {identity: label for label, identity in ids.items()}

    def find(self, query, tickers, forms, **options):
        """search_text with this store's index and embedder, unless the call names others."""
        options.setdefault("index", self.index)
        options.setdefault("embedder", self.embedder)
        return search.search_text(self.db, query, tickers, forms, **options)

    def named(self, items):
        return [self.labels[item["passage_id"]] for item in items]


class VectorCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"),
                            (time, "sleep")):
            guard = mock.patch.object(owner, name,
                                      side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.index_module = importlib.import_module("filingqa.index")
        self.embed_module = importlib.import_module("filingqa.embed")
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)

    def build(self, filings, ids=None, companies=(), text_keys=True, name="store", dims=None):
        """Write the store, build its index with the fake embedder, open both."""
        dims = DIMS if dims is None else dims
        path = write_store(self.folder / f"{name}.sqlite", filings, companies, text_keys)
        fake = self.embed_module.FakeEmbedder(dims)
        out = self.folder / f"{name}.index"
        self.index_module.build(path, out, fake)
        opened = self.index_module.open_index(out, store.fingerprint(path), fake.name)
        self.addCleanup(opened.close)
        db = store.open_store(path)          # read-only: a search writes nothing
        self.addCleanup(db.close)
        return Built(path, db, opened, Recorder(fake), ids or {})

    def reference(self, built, text, tickers=None, forms=None):
        """The vector list worked from the store, without `nearest`: (passage id, score),
        the score being the dot product of the query's row and the passage's row as an
        index of 16-bit floats holds it (F88); highest first, then passage id (IX3)."""
        fake = self.embed_module.FakeEmbedder(built.index.dims)
        rows = built.db.execute(
            """SELECT p.passage_id, f.ticker, f.form, f.period_end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p
               JOIN filing AS f ON f.accession = p.accession
               JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start""").fetchall()
        texts = [f"{ticker} {form} period ending {period_end}. " + passage
                 for _, ticker, form, period_end, passage in rows]
        stored = fake.embed(texts, "passage").astype(np.float16).astype(np.float32)
        scores = stored @ fake.embed([text], "query")[0]
        pairs = [(row[0], float(score)) for row, score in zip(rows, scores)
                 if (tickers is None or row[1] in tickers) and (forms is None or row[2] in forms)]
        pairs.sort(key=lambda pair: (-pair[1], pair[0]))
        return pairs

    def assert_vector_order(self, built, text, labels, tickers=None, forms=None, tied=()):
        """This file's reading of a store: the vector list for `text` is `labels`, in that
        order. Unequal scores stand clearly apart; the labels of `tied` score exactly the
        same, and only they do."""
        pairs = self.reference(built, text, tickers, forms)
        self.assertEqual([built.labels[identity] for identity, _ in pairs], list(labels),
                         "the test's own store is not ranked as its author wrote")
        for (first, higher), (second, lower) in zip(pairs, pairs[1:]):
            both = {built.labels[first], built.labels[second]}
            if both <= set(tied):
                self.assertEqual(higher, lower, f"{both} were meant to tie")
            else:
                self.assertGreater(higher - lower, 0.01, f"{both} score too close to order")

    def assert_served(self, built, items):
        """Design-v1 section 1: an evidence handle says exactly what was served. The handle's
        offsets are the block's, and the block's text between them is the item's text."""
        for item in items:
            with self.subTest(handle=item["handle"]):
                self.assertEqual(item["kind"], "evidence")
                match = re.fullmatch(r"S-([0-9-]+)/(\d+)@(\d+)-(\d+)", item["handle"])
                self.assertIsNotNone(match, item["handle"])
                accession, block, start, end = match[1], int(match[2]), int(match[3]), int(match[4])
                self.assertEqual(accession, item["accession"])
                (text,) = built.db.execute(
                    "SELECT text FROM block WHERE accession = ? AND ordinal = ?",
                    (accession, block)).fetchone()
                self.assertEqual(text[start:end], item["text"])
                low, high, ticker, form, filed = built.db.execute(
                    """SELECT p.start, p.end, f.ticker, f.form, f.filed FROM passage AS p
                       JOIN filing AS f ON f.accession = p.accession WHERE p.passage_id = ?""",
                    (item["passage_id"],)).fetchone()
                self.assertTrue(low <= start < end <= high, "the snippet is inside its passage")
                self.assertEqual((item["ticker"], item["form"], item["filed"]), (ticker, form, filed))

    def assert_refused_before_any_query(self, built, expected, *arguments, **options):
        """search_text raises `expected` (a ValueError message, or an IndexMismatch reason
        given as ("mismatch", reason)); by then no statement has read the search index, the
        filings, the blocks or the companies (F78), and the embedder has not been asked."""
        statements = []
        given = options.get("embedder")
        watched = [built.embedder] + ([given] if isinstance(given, Recorder) else [])
        before = [len(embedder.calls) for embedder in watched]
        mismatch = isinstance(expected, tuple)
        built.db.set_trace_callback(statements.append)
        try:
            with self.assertRaises(self.index_module.IndexMismatch if mismatch else ValueError) as caught:
                search.search_text(built.db, *arguments, **options)
        finally:
            built.db.set_trace_callback(None)
        if mismatch:
            self.assertEqual(caught.exception.reason, expected[1])
        else:
            self.assertEqual(str(caught.exception), expected)
        for statement in statements:
            self.assertIsNone(re.search(r"\b(passage_fts|filing|block|company|match)\b", statement,
                                        re.IGNORECASE), f"a query ran before the refusal: {statement}")
        self.assertEqual([len(embedder.calls) for embedder in watched], before, "the embedder was asked")

    def assert_quiet_refusal(self, built, message, *arguments, **options):
        """search_text raises ValueError(message); by then no SQL statement has run and the
        embedder has not been asked."""
        statements = []
        before = len(built.embedder.calls)
        built.db.set_trace_callback(statements.append)
        try:
            with self.assertRaises(ValueError) as caught:
                built.find(*arguments, **options)
        finally:
            built.db.set_trace_callback(None)
        self.assertEqual(str(caught.exception), message)
        self.assertEqual(statements, [], "a statement ran before the argument was refused")
        self.assertEqual(len(built.embedder.calls), before, "the embedder was asked")


# --- The stores ----------------------------------------------------------------------------

# SCOPE: three companies, two forms. The label is the company's letter and the number of
# METALS the passage holds, which is its place in the vector list for METAL_QUERY: b8 first.
# AAA has the lowest accessions and BBB the nearest passages, so neither the order of the
# accessions nor a cut made before the scope gives the right answer. "alpha" is in b8, a3,
# a2 and c1 only.
S_AK = filing("0000000011-25-000001", "AAA", "10-K", "2025-02-12", [rung("a5", False, 5), rung("a3", True, 3)])
S_AQ = filing("0000000011-25-000002", "AAA", "10-Q", "2025-08-12", [rung("a4", False, 4), rung("a2", True, 2)])
S_BK = filing("0000000012-25-000001", "BBB", "10-K", "2025-02-11", [rung("b8", True, 8), rung("b7", False, 7)])
S_BQ = filing("0000000012-25-000002", "BBB", "10-Q", "2025-08-11", [rung("b6", False, 6)])
S_CK = filing("0000000013-25-000001", "CCC", "10-K", "2025-02-13", [rung("c1", True, 1)])
SCOPE_FILINGS = (S_AK, S_AQ, S_BK, S_BQ, S_CK)
SCOPE_PLACES = {"a5": (S_AK, 0), "a3": (S_AK, 1), "a4": (S_AQ, 0), "a2": (S_AQ, 1),
                "b8": (S_BK, 0), "b7": (S_BK, 1), "b6": (S_BQ, 0), "c1": (S_CK, 0)}
SCOPE_ORDER = ["b8", "b7", "b6", "a5", "a4", "a3", "a2", "c1"]


def ids_of(places):
    """label -> passage id, for whole-block passages: {label: (filing, block)}."""
    return {label: passage_id(source["accession"], block, 0, len(source["blocks"][block]))
            for label, (source, block) in places.items()}


def scope_item(label, word=None, chars=300):
    source, block = SCOPE_PLACES[label]
    return evidence(source, source["blocks"][block], block=block, word=word, chars=chars)


# TIE: three filings of one company with one form and one date, each holding the same
# sentence twice: six rows that are the same row (F100), and one other passage.
TIE_TEXT = rung("t", True, 4)
TIE_FILINGS = tuple(
    filing(f"0000000014-26-{number:06d}", "TIE", "10-K", "2026-02-11", [TIE_TEXT, TIE_TEXT])
    for number in (1, 2, 3)
) + (filing("0000000014-26-000004", "TIE", "10-K", "2026-02-11", [rung("u", True, 1)]),)

# CUT: one filing whose second block is cut into two passages; the second passage starts
# with the space after the first sentence (design-v1-s1.md section 3.5).
CUT_OPENING = "Opening remarks covered copper supply and Nickel demand."
CUT_FIRST = "Cobalt permits were delayed once again."
CUT_BLOCK = CUT_FIRST + " Later the copper nickel cobalt smelter reopened fully."
CUT_AT = len(CUT_FIRST)
CUT_FILING = filing("0000000015-26-000001", "CUT", "10-Q", "2026-05-11", [CUT_OPENING, (CUT_BLOCK, [CUT_AT])])
CUT_QUERY = "copper nickel cobalt"

# NAM: Exxon's four passages. (name words held, metals held): n1 (3, 0), n2 (0, 2),
# n3 (1, 3), n4 (0, 1). "alpha" is in n1 and n2.
NAM_COMPANIES = [("XOM", "EXXON MOBIL CORP"), ("OTH", "COPPER STATE INC")]
N1 = "results of exxon mobil exxonmobil alpha padn10 padn11 padn12 padn13."
N2 = "noten2 alpha copper nickel padn20 padn21 padn22 padn23 padn24 padn25."
N3 = "noten3 exxon copper nickel cobalt padn30 padn31 padn32 padn33 padn34."
N4 = "noten4 plainn4 copper padn40 padn41 padn42 padn43 padn44 padn45 padn46."
NAM_FILING = filing("0000000016-26-000001", "XOM", "10-K", "2026-02-11", [N1, N2, N3, N4])
NAM_IDS = {label: passage_id(NAM_FILING["accession"], block, 0, len(text))
           for block, (label, text) in enumerate((("n1", N1), ("n2", N2), ("n3", N3), ("n4", N4)))}
NAM_QUERY = "copper Exxon Mobil ExxonMobil nickel cobalt"

# REP: one paragraph, T, in five annual reports; a near copy of it, T2, in a quarterly
# report; and three other passages. Metals held: T 8, T2 7, U 5, V 3, W 1. T2 has T's first
# nine words, so five of its six five-word sequences are T's: a share of 0.83. U has two of
# T's six, V and W none. Every passage holds "alpha".
REP_T = rung("t", True, 8)
REP_T2 = rung("t", True, 7, last="closing")
REP_U, REP_V, REP_W = rung("u", True, 5), rung("v", True, 3), rung("w", True, 1)
R1 = filing("0000000017-21-000001", "REP", "10-K", "2021-03-01", [REP_T])
R2 = filing("0000000017-22-000001", "REP", "10-K", "2022-03-01", [REP_T])
R3 = filing("0000000017-23-000001", "REP", "10-K", "2023-03-01", [REP_T, REP_U])
R4 = filing("0000000017-24-000001", "REP", "10-K", "2024-03-01", [REP_T, REP_V])
R5 = filing("0000000017-25-000001", "REP", "10-K", "2025-03-01", [REP_T, REP_W])
R6 = filing("0000000017-25-000002", "REP", "10-Q", "2025-06-01", [REP_T2])
REP_FILINGS = (R1, R2, R3, R4, R5, R6)
REP_PLACES = {"t1": (R1, 0), "t2": (R2, 0), "t3": (R3, 0), "t4": (R4, 0), "t5": (R5, 0),
              "u": (R3, 1), "v": (R4, 1), "w": (R5, 1), "near": (R6, 0)}
REP_COMPANIES = [("REP", "REPEAT METALS INC")]
T_REPEATS = repeats(5, "2021-03-01", "2025-03-01", True)
T_SIMILAR = similar(1, "2025-06-01", "2025-06-01")

# ORD: the same paragraph in two annual reports, and one other passage. The vector query
# names the year 2021, which is a word of the context line of the 2021 filing's passages
# (IX1) and of no other. Words shared with ORD_QUERY: `a` 7, `t21` 6, `t23` 5.
ORD_T = rung("t", True, 5)
O21 = filing("0000000018-21-000001", "ORD", "10-K", "2021-03-01", [rung("a", True, 6), ORD_T])
O23 = filing("0000000018-23-000001", "ORD", "10-K", "2023-03-01", [ORD_T])
ORD_PLACES = {"a": (O21, 0), "t21": (O21, 1), "t23": (O23, 0)}
ORD_QUERY = METAL_QUERY + " 2021"
ORD_REPEATS = repeats(2, "2021-03-01", "2023-03-01", True)


def ladder(ticker, cik, steps):
    """One filing for each (label, alpha, metals), in that order of accession: the keyword
    list for "alpha" is the labels with alpha in the order given, and the vector list for
    METAL_QUERY is the labels by metals, most first."""
    filings = [filing(f"00000000{cik}-26-{position:06d}", ticker, "10-K", "2026-02-11",
                      [rung(label, alpha, metals)])
               for position, (label, alpha, metals) in enumerate(steps, start=1)]
    places = {label: (source, 0) for (label, _, _), source in zip(steps, filings)}
    return filings, places


# H1: keyword list A B C D; vector list E D C F B A.
H1 = (("A", True, 1), ("B", True, 2), ("C", True, 4), ("D", True, 5), ("E", False, 6), ("F", False, 3))
# H2: keyword list X Q R Y; vector list S T U Y W R Q X.
H2 = (("X", True, 1), ("Q", True, 2), ("R", True, 3), ("Y", True, 5),
      ("S", False, 8), ("T", False, 7), ("U", False, 6), ("W", False, 4))
# H3: keyword list A B D; vector list B A C D.
H3 = (("A", True, 3), ("B", True, 4), ("C", False, 2), ("D", True, 1))
# H4: keyword list A; vector list E A. The vector-only passage has the lower accession.
H4 = (("E", False, 6), ("A", True, 1))
# H5: keyword list I J P K L Q; vector list Q I P K L J.
H5 = (("I", True, 5), ("J", True, 1), ("P", True, 4), ("K", True, 3), ("L", True, 2), ("Q", True, 6))


class HybridCase(VectorCase):
    def ladder(self, steps, name="store", cik="21"):
        """Build a ladder store and check this file's reading of it: both lists."""
        filings, places = ladder("HYB", cik, steps)
        built = self.build(filings, ids_of(places), name=name)
        built.places = places
        by_metals = [label for label, _, _ in sorted(steps, key=lambda step: -step[2])]
        self.assert_vector_order(built, METAL_QUERY, by_metals)
        built.vector_list = by_metals
        built.keyword_list = [label for label, alpha, _ in steps if alpha]
        return built

    def fused(self, built, **options):
        options.setdefault("k", 10)
        options.setdefault("vector_query", METAL_QUERY)
        return built.named(built.find("alpha", ["HYB"], None, mode="hybrid", **options))


# --- SE16: the ranking ---------------------------------------------------------------------

class VectorRankingTests(VectorCase):
    """SE16: the candidates are the index's nearest passages of the scope's filings."""

    def scope(self):
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        self.assert_vector_order(built, METAL_QUERY, SCOPE_ORDER)
        return built

    def find(self, built, tickers=None, forms=None, **options):
        options.setdefault("k", 10)
        return built.named(built.find(METAL_QUERY, tickers, forms, mode="vector", **options))

    def test_the_stores_of_this_file_are_ranked_as_their_author_wrote(self):
        """DELIBERATE PIN: passes before SE16. The reading every test below rests on, checked
        against the rows an index holds, without search_text: a passage is nearer the more
        of the query's words it holds, and equal rows score the same."""
        scope = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES), name="scope")
        self.assert_vector_order(scope, METAL_QUERY, SCOPE_ORDER)
        self.assert_vector_order(scope, METAL_QUERY, ["a5", "a4", "a3", "a2"], tickers=["AAA"])
        self.assert_vector_order(scope, METAL_QUERY, ["b6", "a4", "a2"], forms=["10-Q"])
        # The score is the share of words: b8 holds all eight of the query's eight words
        # among its eighteen, a4 four of them.
        scores = dict(self.reference(scope, METAL_QUERY))
        self.assertAlmostEqual(scores[scope.ids["b8"]], 8 / (8 * 18) ** 0.5, delta=2e-3)
        self.assertAlmostEqual(scores[scope.ids["a4"]], 4 / (8 * 18) ** 0.5, delta=2e-3)
        self.assertAlmostEqual(scores[scope.ids["c1"]], 1 / (8 * 18) ** 0.5, delta=2e-3)
        rep = self.build(REP_FILINGS, ids_of(REP_PLACES), REP_COMPANIES, name="rep")
        copies = sorted(["t1", "t2", "t3", "t4", "t5"], key=lambda label: rep.ids[label])
        self.assert_vector_order(rep, METAL_QUERY, [*copies, "near", "u", "v", "w"], tied=copies)
        order = self.build([O21, O23], ids_of(ORD_PLACES), name="ord")
        self.assert_vector_order(order, ORD_QUERY, ["a", "t21", "t23"])
        names = self.build([NAM_FILING], NAM_IDS, NAM_COMPANIES, name="nam")
        self.assert_vector_order(names, NAM_QUERY, ["n3", "n1", "n2", "n4"])
        for name, steps in (("h1", H1), ("h2", H2), ("h3", H3), ("h4", H4), ("h5", H5)):
            filings, places = ladder("HYB", "21", steps)
            built = self.build(filings, ids_of(places), name=name)
            self.assert_vector_order(built, METAL_QUERY,
                                     [label for label, _, _ in sorted(steps, key=lambda s: -s[2])])
            # The keyword list, as today: every passage with "alpha", in accession order.
            self.assertEqual(
                built.named(search.search_text(built.db, "alpha", ["HYB"], None, k=10, mode="any")),
                [label for label, alpha, _ in steps if alpha])

    def test_the_ranking_is_the_nearest_passages_in_order(self):
        built = self.scope()
        items = built.find(METAL_QUERY, None, None, k=10, mode="vector")
        self.assertEqual(built.named(items), SCOPE_ORDER)
        # The same list `nearest` gives for the embedded query, id for id.
        vector = self.embed_module.FakeEmbedder(DIMS).embed([METAL_QUERY], "query")[0]
        self.assertEqual([item["passage_id"] for item in items],
                         [identity for identity, _ in self.index_module.nearest(built.index, vector)])
        self.assertEqual([item["passage_id"] for item in items],
                         [identity for identity, _ in self.reference(built, METAL_QUERY)])
        # The words of the query are METALS: each snippet starts at "copper".
        self.assertEqual(items, [scope_item(label, "copper") for label in SCOPE_ORDER])

    def test_another_query_gives_another_order(self):
        built = self.scope()
        text = "plainb6 notea2 pada20 pada21 padb60 padb61 pada22"   # four of a2's words, three of b6's
        self.assert_vector_order(built, text, ["a2", "b6", "a4"], tickers=["AAA", "BBB"], forms=["10-Q"])
        items = built.find("anything", ["AAA", "BBB"], ["10-Q"], k=2, mode="vector", vector_query=text)
        self.assertEqual(built.named(items), ["a2", "b6"])

    def test_the_default_k_is_five_and_k_cuts_the_list(self):
        built = self.scope()
        self.assertEqual(built.named(built.find(METAL_QUERY, None, None, mode="vector")), SCOPE_ORDER[:5])
        for k in (1, 3, 8, 9):
            with self.subTest(k=k):
                self.assertEqual(self.find(built, k=k), SCOPE_ORDER[:k])

    def test_the_ticker_scope_is_applied_before_the_cut(self):
        """The three nearest passages of the store are BBB's. A list cut to k or to depth
        before the scope would hold none of AAA's."""
        built = self.scope()
        self.assertEqual(self.find(built, ["AAA"], k=2, depth=2), ["a5", "a4"])
        self.assertEqual(self.find(built, ["AAA"], k=1, depth=1), ["a5"])
        self.assertEqual(self.find(built, ["AAA"], k=4, depth=1), ["a5", "a4", "a3", "a2"])
        self.assertEqual(self.find(built, ["CCC"], k=1, depth=1), ["c1"])
        self.assertEqual(self.find(built, ["CCC", "AAA"], k=5, depth=5), ["a5", "a4", "a3", "a2", "c1"])
        self.assertEqual(self.find(built, ["BBB"]), ["b8", "b7", "b6"])
        self.assertEqual(self.find(built, ["AAA"]), ["a5", "a4", "a3", "a2"])

    def test_the_form_scope_is_applied_before_the_cut(self):
        built = self.scope()
        self.assertEqual(self.find(built, None, ["10-Q"], k=2, depth=2), ["b6", "a4"])
        self.assertEqual(self.find(built, None, ["10-Q"], k=3, depth=1), ["b6", "a4", "a2"])
        self.assertEqual(self.find(built, None, ["10-K"]), ["b8", "b7", "a5", "a3", "c1"])
        self.assertEqual(self.find(built, None, ["10-K", "10-Q"]), SCOPE_ORDER)

    def test_a_ticker_and_a_form_together(self):
        built = self.scope()
        self.assertEqual(self.find(built, ["AAA"], ["10-K"], k=2, depth=2), ["a5", "a3"])
        self.assertEqual(self.find(built, ["AAA"], ["10-Q"], k=1, depth=1), ["a4"])
        self.assertEqual(self.find(built, ["AAA", "BBB"], ["10-Q"], k=2, depth=2), ["b6", "a4"])
        self.assertEqual(self.find(built, ["CCC"], ["10-Q"]), [])

    def test_a_scoped_search_returns_k_results_when_k_eligible_passages_exist(self):
        built = self.scope()
        eligible = {(("AAA",), None): ["a5", "a4", "a3", "a2"], (None, ("10-Q",)): ["b6", "a4", "a2"],
                    (("AAA", "CCC"), ("10-K",)): ["a5", "a3", "c1"], (("CCC",), None): ["c1"]}
        for (tickers, forms), labels in eligible.items():
            for k in range(1, len(labels) + 1):
                for depth in (1, k, 100):
                    with self.subTest(tickers=tickers, forms=forms, k=k, depth=depth):
                        found = self.find(built, None if tickers is None else list(tickers),
                                          None if forms is None else list(forms), k=k, depth=depth)
                        self.assertEqual(found, labels[:k])

    def test_an_empty_filter_list_or_a_scope_with_no_filing_returns_nothing(self):
        built = self.scope()
        self.assertEqual(self.find(built, []), [])
        self.assertEqual(self.find(built, None, []), [])
        self.assertEqual(self.find(built, ["AAA"], []), [])
        self.assertEqual(self.find(built, [], ["10-K"]), [])
        self.assertEqual(self.find(built, ["ZZZ"]), [])
        self.assertEqual(self.find(built, None, ["8-K"]), [])

    def test_equal_scores_are_ordered_by_passage_id(self):
        built = self.build(TIE_FILINGS)
        copies = sorted(passage_id(source["accession"], block, 0, len(TIE_TEXT))
                        for source in TIE_FILINGS[:3] for block in (0, 1))
        # The order of the ids is not the order of the accessions and blocks.
        by_place = [passage_id(source["accession"], block, 0, len(TIE_TEXT))
                    for source in TIE_FILINGS[:3] for block in (0, 1)]
        self.assertNotEqual(copies, by_place)
        pairs = self.reference(built, METAL_QUERY)
        self.assertEqual(len({score for _, score in pairs[:6]}), 1)
        self.assertGreater(pairs[5][1], pairs[6][1])
        items = built.find(METAL_QUERY, ["TIE"], None, k=10, mode="vector")
        self.assertEqual([item["passage_id"] for item in items[:6]], copies)
        self.assertEqual(len(items), 7)
        for k in (1, 2, 4):
            with self.subTest(k=k):
                cut = built.find(METAL_QUERY, ["TIE"], None, k=k, depth=k, mode="vector")
                self.assertEqual([item["passage_id"] for item in cut], copies[:k])

    def test_the_words_of_the_query_do_not_rank_a_vector_list(self):
        """Nothing falls back on keyword search: `query` finds "alpha" in b8, a3, a2 and
        c1 only, or nothing at all, and the list is the vector list every time."""
        built = self.scope()
        self.assertEqual(
            built.named(search.search_text(built.db, "alpha", None, None, k=10, mode="any")),
            ["a3", "a2", "b8", "c1"])
        self.assertEqual(search.search_text(built.db, "zebra", None, None, k=10, mode="any"), [])
        for query in ("alpha", "zebra", "alpha zebra copper"):
            with self.subTest(query=query):
                items = built.find(query, None, None, k=10, mode="vector", vector_query=METAL_QUERY)
                self.assertEqual(built.named(items), SCOPE_ORDER)

    def test_a_passage_the_store_does_not_hold_is_skipped(self):
        """SE16: a returned id with no row in `passage` is skipped. The index here was built
        from a store that also held BBB's annual report."""
        full = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES), name="full")
        smaller = write_store(self.folder / "smaller.sqlite", [S_AK, S_AQ, S_BQ, S_CK])
        db = store.open_store(smaller)
        self.addCleanup(db.close)
        items = search.search_text(db, METAL_QUERY, None, None, k=10, mode="vector",
                                   index=full.index, embedder=full.embedder)
        self.assertEqual(full.named(items), ["b6", "a5", "a4", "a3", "a2", "c1"])

        def found(**options):
            return full.named(search.search_text(db, METAL_QUERY, None, None, mode="vector",
                                                 index=full.index, embedder=full.embedder, **options))

        # F106.7: skipped after the cut, so such an index can return fewer than k. The two
        # nearest, b8 and b7, are the ones the store lacks; nothing is taken in their place.
        self.assertEqual(found(k=1, depth=1), [])
        self.assertEqual(found(k=2, depth=2), [])
        self.assertEqual(found(k=3, depth=3), ["b6"])
        self.assertEqual(found(k=3, depth=5), ["b6", "a5", "a4"])
        self.assertEqual(found(k=5, depth=1), ["b6", "a5", "a4"])


# --- SE16: the text embedded ---------------------------------------------------------------

class VectorTextTests(VectorCase):
    """SE16 and F90: what is embedded for the query, and how often."""

    def names(self):
        return self.build([NAM_FILING], NAM_IDS, NAM_COMPANIES)

    def asked(self, built, query, tickers=("XOM",), mode="vector", **options):
        """The requests one search makes of the embedder."""
        before = len(built.embedder.calls)
        built.find(query, None if tickers is None else list(tickers), None, mode=mode, **options)
        return built.embedder.calls[before:]

    def test_one_request_for_the_query_and_none_for_a_passage(self):
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        for count, options in enumerate((
                {}, {"k": 1}, {"tickers": ["AAA"]}, {"forms": ["10-Q"]}, {"depth": 2},
                {"collapse": "exact"}, {"collapse": "near"}, {"period": "2025-late"},
                {"drop_names": True, "tickers": ["AAA"]},
                {"collapse": "near", "period": "2025", "drop_names": True, "tickers": ["BBB"], "k": 8}),
                start=1):
            with self.subTest(options=options):
                options = dict(options)
                tickers, forms = options.pop("tickers", None), options.pop("forms", None)
                items = built.find(METAL_QUERY, tickers, forms, mode="vector", **options)
                self.assertTrue(items)
                self.assertEqual(len(built.embedder.calls), count)
                self.assertEqual(built.embedder.calls[-1], ([METAL_QUERY], "query"))
        self.assertEqual({kind for _, kind in built.embedder.calls}, {"query"})

    def test_the_row_the_embedder_returns_is_the_one_the_list_is_ranked_by(self):
        """SE16: `nearest(index, embedder.embed([text], "query")[0], …)`. This embedder has
        the index's name and size and answers every request with the row of another text;
        the list follows the row, not the text."""
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        other = "notea2 pada20 pada21 pada22 pada23 plainb6 padb60 padb61"    # five of a2's words, three of b6's
        self.assert_vector_order(built, other, ["a2", "b6", "a4"], forms=["10-Q"])

        class Answering(Recorder):
            def embed(self, texts, kind):
                self.calls.append((list(texts), kind))
                return self.inner.embed([other for _ in texts], kind)

        embedder = Answering(self.embed_module.FakeEmbedder(DIMS))
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                items = search.search_text(built.db, "zebra", None, ["10-Q"], k=3, mode=mode,
                                           vector_query=METAL_QUERY, index=built.index, embedder=embedder)
                self.assertEqual(built.named(items), ["a2", "b6", "a4"])
        self.assertEqual(embedder.calls, [([METAL_QUERY], "query")] * 2)
        self.assertEqual(built.named(built.find("zebra", None, ["10-Q"], k=3, mode="vector",
                                                vector_query=METAL_QUERY)), ["b6", "a4", "a2"])

    def test_the_text_is_vector_query_as_it_stands(self):
        built = self.names()
        text = "  Which  COPPER, nickel &\n\tcobalt_grades?  "
        self.assertEqual(self.asked(built, "alpha", vector_query=text), [([text], "query")])
        self.assertEqual(self.asked(built, "alpha", tickers=None, vector_query=text), [([text], "query")])

    def test_the_text_is_the_query_when_vector_query_is_none(self):
        built = self.names()
        query = "Nickel  and Cobalt?"     # n3 holds both metals, n2 one, n4 and n1 neither
        self.assertEqual(self.asked(built, query), [([query], "query")])
        self.assertEqual(self.asked(built, query, vector_query=None), [([query], "query")])
        # And the list is the one the same text gives as vector_query.
        self.assertEqual(built.find(query, ["XOM"], None, mode="vector"),
                         built.find(query, ["XOM"], None, mode="vector", vector_query=query))
        nearest = self.reference(built, query)
        self.assertEqual([built.labels[identity] for identity, _ in nearest[:2]], ["n3", "n2"])
        self.assertGreater(nearest[0][1] - nearest[1][1], 0.01)
        self.assertGreater(nearest[1][1] - nearest[2][1], 0.01)
        self.assertEqual(built.named(built.find(query, ["XOM"], None, k=2, mode="vector")), ["n3", "n2"])

    def test_name_words_are_deleted_from_the_text_and_whitespace_runs_made_one_space(self):
        built = self.names()
        cases = {
            "What does Exxon Mobil say about copper nickel?": "What does say about copper nickel?",
            "Does XOM or ExxonMobil mine copper, and is EXXON's nickel hedged?":
                "Does or mine copper, and is 's nickel hedged?",
            "Is the Exxon\n Mobil   copper output up?": "Is the copper output up?",
            # A word that only holds a name word is not one.
            "Do Mobile exxonmobils or Mobil's units mine copper?":
                "Do Mobile exxonmobils or 's units mine copper?",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.asked(built, "alpha", vector_query=text, drop_names=True),
                                 [([expected], "query")])
        # The query itself, when no vector_query is given.
        self.assertEqual(self.asked(built, "Does Exxon mine copper?", drop_names=True),
                         [(["Does mine copper?"], "query")])

    def test_when_a_name_word_is_deleted_the_ends_are_stripped(self):
        """F106.3."""
        built = self.names()
        for text, expected in (("Exxon Mobil copper output", "copper output"),
                               ("copper output of ExxonMobil", "copper output of"),
                               ("  Exxon\tcopper  output \n", "copper output"),
                               ("XOM: copper (Exxon)", ": copper ()"),
                               ("exxon copper mobil", "copper")):
            with self.subTest(text=text):
                self.assertEqual(self.asked(built, "alpha", vector_query=text, drop_names=True),
                                 [([expected], "query")])
        self.assertEqual(self.asked(built, "Exxon copper  nickel ", drop_names=True),
                         [(["copper nickel"], "query")])

    def test_when_no_name_word_is_deleted_the_text_is_exactly_as_given(self):
        """F106.3: `drop_names` alone changes nothing, not the whitespace and not the ends."""
        built = self.names()
        text = "  Which  COPPER, nickel &\n\tcobalt_grades?  "
        for tickers in (("XOM",), ("XOM", "OTH"), None):
            with self.subTest(tickers=tickers):
                # "copper" is a name word of OTH, which has no filing here: with both
                # tickers in scope it is deleted, and only then is the text tidied.
                expected = "Which , nickel & cobalt_grades?" if tickers == ("XOM", "OTH") else text
                self.assertEqual(self.asked(built, "alpha", tickers=tickers, vector_query=text,
                                            drop_names=True), [([expected], "query")])
        self.assertEqual(self.asked(built, " nickel  cobalt ", drop_names=True),
                         [([" nickel  cobalt "], "query")])

    def test_the_embedder_is_not_asked_for_a_search_that_cannot_return_anything(self):
        """F106.2: a text with no word, an empty filter list, a scope that holds no filing."""
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        nothing = [
            ("no word", ("?!", ["AAA"], None), {}),
            ("no word in vector_query", ("alpha", ["AAA"], None), {"vector_query": " ... "}),
            ("empty tickers", (METAL_QUERY, [], None), {}),
            ("empty forms", (METAL_QUERY, None, []), {}),
            ("empty forms, a ticker", (METAL_QUERY, ["AAA"], []), {}),
            ("a ticker with no filing", (METAL_QUERY, ["ZZZ"], None), {}),
            ("a form with no filing", (METAL_QUERY, None, ["8-K"]), {}),
            ("a ticker without that form", (METAL_QUERY, ["CCC"], ["10-Q"]), {}),
        ]
        for name, arguments, options in nothing:
            for extra in ({}, {"collapse": "near", "period": "2025", "drop_names": True}):
                with self.subTest(call=name, extra=extra):
                    self.assertEqual(built.find(*arguments, mode="vector", **options, **extra), [])
                    self.assertEqual(built.embedder.calls, [])
        # Hybrid: the same scopes; and with no text the keyword list alone, unasked.
        for name, arguments, options in nothing[2:]:
            with self.subTest(call=name, mode="hybrid"):
                self.assertEqual(built.find("alpha", *arguments[1:], mode="hybrid",
                                            vector_query=METAL_QUERY), [])
                self.assertEqual(built.embedder.calls, [])
        found = built.find("alpha", ["AAA"], None, mode="hybrid", vector_query="?!")
        self.assertEqual(built.named(found), ["a3", "a2"])
        self.assertEqual(built.find("?!", ["AAA"], None, mode="hybrid"), [])
        self.assertEqual(built.embedder.calls, [])
        # One that can return something is asked once.
        self.assertTrue(built.find(METAL_QUERY, ["CCC"], ["10-K"], mode="vector"))
        self.assertEqual(len(built.embedder.calls), 1)

    def test_a_text_of_name_words_only_is_embedded_unchanged(self):
        built = self.names()
        for text in ("Exxon  Mobil", "ExxonMobil?", " XOM,\nexxon "):
            with self.subTest(text=text):
                self.assertEqual(self.asked(built, "alpha", vector_query=text, drop_names=True),
                                 [([text], "query")])

    def test_only_the_scoped_companies_names_are_deleted(self):
        # OTH is "COPPER STATE INC" and has a filing of its own here.
        other = filing("0000000016-26-000002", "OTH", "10-K", "2026-02-11", [rung("o", True, 2)])
        built = self.build([NAM_FILING, other], NAM_IDS, NAM_COMPANIES)
        self.assertEqual(search.name_words(built.db, ["OTH"]), {"copper", "state", "copperstate", "oth"})
        text = "Is Exxon copper state output up?"
        self.assertEqual(self.asked(built, "alpha", vector_query=text, drop_names=True),
                         [(["Is copper state output up?"], "query")])
        self.assertEqual(self.asked(built, "alpha", tickers=("OTH",), vector_query=text, drop_names=True),
                         [(["Is Exxon output up?"], "query")])
        self.assertEqual(self.asked(built, "alpha", tickers=("XOM", "OTH"), vector_query=text,
                                    drop_names=True), [(["Is output up?"], "query")])
        # With no ticker filter there are no name words (B4).
        self.assertEqual(self.asked(built, "alpha", tickers=None, vector_query=text, drop_names=True),
                         [([text], "query")])
        # Without drop_names nothing is deleted.
        self.assertEqual(self.asked(built, "alpha", vector_query=text, drop_names=False),
                         [([text], "query")])

    def test_a_text_with_no_word_returns_nothing(self):
        built = self.names()
        for options in ({"vector_query": "?! ... _"}, {"vector_query": ""}, {"vector_query": " \n"}):
            with self.subTest(options=options):
                self.assertEqual(built.find("alpha copper", ["XOM"], None, mode="vector", **options), [])
        for query in ("", "?!", "___"):
            with self.subTest(query=query):
                self.assertEqual(built.find(query, ["XOM"], None, mode="vector"), [])
                self.assertEqual(built.find(query, None, None, mode="vector", drop_names=True), [])

    def test_a_query_with_no_word_does_not_empty_a_vector_list(self):
        """The text decides (SE16). With no word of `query` to look for, every snippet
        starts at the first character of its passage."""
        built = self.names()
        self.assert_vector_order(built, "copper nickel cobalt", ["n3", "n2", "n4", "n1"],
                                 tied=())
        for query in ("", "?!"):
            with self.subTest(query=query):
                items = built.find(query, ["XOM"], None, mode="vector", vector_query="copper nickel cobalt")
                self.assertEqual(items, [evidence(NAM_FILING, N3, block=2), evidence(NAM_FILING, N2, block=1),
                                         evidence(NAM_FILING, N4, block=3), evidence(NAM_FILING, N1, block=0)])


# --- SE16: the items -----------------------------------------------------------------------

class VectorItemTests(VectorCase):
    """SE16: the item shape and the snippet rule are those of the other modes."""

    def cut(self):
        built = self.build([CUT_FILING], {
            "opening": passage_id(CUT_FILING["accession"], 0, 0, len(CUT_OPENING)),
            "first": passage_id(CUT_FILING["accession"], 1, 0, CUT_AT),
            "later": passage_id(CUT_FILING["accession"], 1, CUT_AT, len(CUT_BLOCK)),
        })
        self.assert_vector_order(built, CUT_QUERY, ["later", "opening", "first"])
        return built

    def expected(self, word, chars=300):
        """The three items in vector order, each snippet starting at `word` when the
        passage has it."""
        def has(text):
            return word if word is not None and word in text.lower() else None
        return [
            evidence(CUT_FILING, CUT_BLOCK, block=1, start=CUT_AT, word=has(CUT_BLOCK[CUT_AT:]), chars=chars),
            evidence(CUT_FILING, CUT_OPENING, block=0, word=has(CUT_OPENING), chars=chars),
            evidence(CUT_FILING, CUT_BLOCK, block=1, end=CUT_AT, word=has(CUT_FIRST), chars=chars),
        ]

    def test_an_item_has_todays_keys_and_its_handle_says_what_was_served(self):
        built = self.cut()
        items = built.find("nickel", ["CUT"], None, mode="vector", vector_query=CUT_QUERY)
        self.assertEqual(len(items), 3)
        for item in items:
            self.assertEqual(set(item), SEARCH_KEYS)
            self.assertEqual(item["kind"], "evidence")
            for key in SEARCH_KEYS:
                self.assertIs(type(item[key]), str, key)
        self.assert_served(built, items)
        accession = CUT_FILING["accession"]
        # Written out once in full. The second passage of block 1 starts at 39 with a
        # space and ends at 94; "nickel" is 18 characters into it, and "Nickel" 42 into
        # block 0.
        self.assertEqual(items, [
            {"kind": "evidence", "handle": f"S-{accession}/1@57-94",
             "text": "nickel cobalt smelter reopened fully.", "ticker": "CUT", "accession": accession,
             "form": "10-Q", "filed": "2026-05-11", "passage_id": built.ids["later"]},
            {"kind": "evidence", "handle": f"S-{accession}/0@42-56", "text": "Nickel demand.",
             "ticker": "CUT", "accession": accession, "form": "10-Q", "filed": "2026-05-11",
             "passage_id": built.ids["opening"]},
            {"kind": "evidence", "handle": f"S-{accession}/1@0-39", "text": CUT_FIRST,
             "ticker": "CUT", "accession": accession, "form": "10-Q", "filed": "2026-05-11",
             "passage_id": built.ids["first"]},
        ])
        self.assertEqual(items, self.expected("nickel"))

    def test_the_snippet_starts_at_the_first_word_of_the_query_that_occurs(self):
        built = self.cut()
        for query, word in (("nickel", "nickel"), ("COBALT", "cobalt"), ("zebra smelter", "smelter"),
                            ("zebra", None)):
            with self.subTest(query=query):
                items = built.find(query, ["CUT"], None, mode="vector", vector_query=CUT_QUERY)
                self.assertEqual(items, self.expected(word))
                self.assert_served(built, items)
        # The words are those of `query`, not of the text embedded: "copper" is the first
        # word of the vector text and is in two of the passages.
        items = built.find("demand reopened", ["CUT"], None, mode="vector", vector_query=CUT_QUERY)
        self.assertEqual([item["text"] for item in items], ["reopened fully.", "demand.", CUT_FIRST])
        # With no vector_query the words of the query are both: the text and the snippet's.
        items = built.find(CUT_QUERY, ["CUT"], None, mode="vector")
        self.assertEqual(items, [
            evidence(CUT_FILING, CUT_BLOCK, block=1, start=CUT_AT, word="copper"),
            evidence(CUT_FILING, CUT_OPENING, block=0, word="copper"),
            evidence(CUT_FILING, CUT_BLOCK, block=1, end=CUT_AT, word="cobalt"),
        ])

    def test_snippet_chars_bounds_the_text_and_the_handle(self):
        built = self.cut()
        for chars in (1, 10, 14, 36, 37, 300):
            with self.subTest(snippet_chars=chars):
                items = built.find("nickel", ["CUT"], None, mode="vector", vector_query=CUT_QUERY,
                                   snippet_chars=chars)
                self.assertEqual(items, self.expected("nickel", chars))
                self.assert_served(built, items)
                for item in items:
                    self.assertLessEqual(len(item["text"]), chars)
        ten = built.find("nickel", ["CUT"], None, mode="vector", vector_query=CUT_QUERY, snippet_chars=10)
        self.assertEqual([(item["handle"].split("@")[1], item["text"]) for item in ten],
                         [("57-67", "nickel cob"), ("42-52", "Nickel dem"), ("0-10", "Cobalt per")])

    def test_every_vector_and_hybrid_item_of_the_other_stores_is_served_as_its_handle_says(self):
        built = self.build(REP_FILINGS, ids_of(REP_PLACES), REP_COMPANIES)
        for mode in ("vector", "hybrid"):
            for options in ({}, {"collapse": "exact"}, {"collapse": "near", "period": "2023"},
                            {"snippet_chars": 17, "drop_names": True}, {"keep": "earliest", "collapse": "exact"}):
                with self.subTest(mode=mode, options=options):
                    items = built.find("silver alpha", ["REP"], None, k=10, mode=mode,
                                       vector_query=METAL_QUERY, **options)
                    self.assertTrue(items)
                    self.assert_served(built, items)
                    for item in items:
                        self.assertLessEqual(set(item), SEARCH_KEYS | {"repeats", "similar"})
                        self.assertLessEqual(SEARCH_KEYS, set(item))


# --- SE16: the index and the embedder must be there and must match -------------------------

class IndexNeededTests(VectorCase):
    """SE16, SE17: the refusals. Nothing falls back on keyword search."""

    def scope(self):
        return self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))

    def test_an_index_of_another_store_or_an_unfinished_one_cannot_be_opened_for_a_search(self):
        """DELIBERATE PIN: passes before SE16 (IX2 is built). search_text is handed an index
        that is already open, so the tie to the store (B6) is `open_index`'s: the callers
        open it against the fingerprint of the store they search. This is that refusal,
        in the exact words, for the stores of this file."""
        built = self.scope()
        other = write_store(self.folder / "other.sqlite", TIE_FILINGS)
        with self.assertRaises(self.index_module.IndexMismatch) as caught:
            self.index_module.open_index(self.folder / "store.index", store.fingerprint(other))
        self.assertEqual(caught.exception.reason, "store_changed")
        self.assertEqual(str(caught.exception), "store_changed")

        class Stopping(Recorder):
            def embed(self, texts, kind):
                if self.calls:
                    raise RuntimeError("stopped")
                return super().embed(texts, kind)

        unfinished = self.folder / "unfinished.index"
        with self.assertRaises(RuntimeError):
            self.index_module.build(built.path, unfinished, Stopping(self.embed_module.FakeEmbedder(DIMS)),
                                    batch=3)
        self.assertTrue(unfinished.exists())
        for fingerprint in (store.fingerprint(built.path), None):
            with self.assertRaises(self.index_module.IndexMismatch) as caught:
                self.index_module.open_index(unfinished, fingerprint)
            self.assertEqual(caught.exception.reason, "not_an_index")
        with self.assertRaises(self.index_module.IndexMismatch) as caught:
            self.index_module.open_index(self.folder / "store.index", store.fingerprint(built.path), "fake-128")
        self.assertEqual(caught.exception.reason, "embedder")

    def test_vector_and_hybrid_need_an_index_and_an_embedder(self):
        built = self.scope()
        fake = self.embed_module.FakeEmbedder(DIMS)
        # The keyword search of today would answer each of these calls.
        self.assertTrue(search.search_text(built.db, "alpha", ["AAA"], None, mode="any"))
        missing = {"neither": {}, "no embedder": {"index": built.index}, "no index": {"embedder": fake},
                   "both none": {"index": None, "embedder": None},
                   "embedder none": {"index": built.index, "embedder": None},
                   "index none": {"index": None, "embedder": fake}}
        for mode in ("vector", "hybrid"):
            for name, given in missing.items():
                for extra in ({}, {"vector_query": METAL_QUERY}, {"k": 1, "tickers": None}):
                    with self.subTest(mode=mode, missing=name, extra=extra):
                        extra = dict(extra)
                        tickers = extra.pop("tickers", ["AAA"])
                        with self.assertRaises(ValueError) as caught:
                            search.search_text(built.db, "alpha", tickers, None, mode=mode, **given, **extra)
                        self.assertEqual(str(caught.exception), NEEDS_BOTH)
                        self.assertNotIsInstance(caught.exception, self.index_module.IndexMismatch)

    def test_an_embedder_that_is_not_the_index_s_is_refused(self):
        """SE16: another name or another size is IndexMismatch("embedder"), whichever of
        the two differs."""
        built = self.scope()
        fake = self.embed_module.FakeEmbedder
        others = {
            "another size and name": fake(128),
            "a wider one": fake(512),
            "the name of the index, another size": Recorder(fake(128), name=f"fake-{DIMS}"),
            "the size of the index, another name": Recorder(fake(DIMS), name="text-embedding-3-small"),
            "a name that differs in case": Recorder(fake(DIMS), name=f"Fake-{DIMS}"),
        }
        for mode in ("vector", "hybrid"):
            for name, embedder in others.items():
                for options in ({}, {"k": 1, "depth": 1}, {"collapse": "near", "period": "2025"}):
                    with self.subTest(mode=mode, embedder=name, options=options):
                        with self.assertRaises(self.index_module.IndexMismatch) as caught:
                            search.search_text(built.db, "alpha", ["AAA"], None, mode=mode,
                                               index=built.index, embedder=embedder,
                                               vector_query=METAL_QUERY, **options)
                        self.assertEqual(caught.exception.reason, "embedder")
                        if isinstance(embedder, Recorder):
                            self.assertEqual(embedder.calls, [], "the wrong model was asked")

    def test_rrf_k_must_be_an_integer_of_one_or_more(self):
        """F106.1: ValueError("bad rrf_k: <value>"), in every mode, before any query."""
        built = self.scope()
        for value in (0, -1, 1.5, "10", None, True, False, 10.0):
            for mode in ("all", "any", "vector", "hybrid"):
                for arguments in (("alpha", ["AAA"], None), ("?!", ["AAA"], None), ("alpha", [], None)):
                    with self.subTest(rrf_k=value, mode=mode, arguments=arguments):
                        self.assert_quiet_refusal(built, f"bad rrf_k: {value}", *arguments, mode=mode,
                                                  rrf_k=value)
        for value in (1, 2, 10, 1000):
            with self.subTest(rrf_k=value):
                self.assertEqual(len(built.find("alpha", ["AAA"], None, mode="hybrid", rrf_k=value,
                                                vector_query=METAL_QUERY)), 4)

    def test_rrf_k_is_the_last_of_the_numbers_and_comes_before_the_index(self):
        built = self.scope()
        self.assert_quiet_refusal(built, "bad depth: 0", "alpha", ["AAA"], None, mode="hybrid", depth=0, rrf_k=0)
        self.assert_quiet_refusal(built, "bad period_window: 0", "alpha", ["AAA"], None, period_window=0,
                                  rrf_k=0)
        self.assert_quiet_refusal(built, "bad near_share: 2", "alpha", ["AAA"], None, near_share=2, rrf_k=True)
        self.assert_quiet_refusal(built, "bad period: x", "alpha", ["AAA"], None, period="x", rrf_k=0)
        for mode in ("vector", "hybrid"):
            for given in ({"index": None, "embedder": None}, {"embedder": None},
                          {"embedder": Recorder(self.embed_module.FakeEmbedder(128))}):
                with self.subTest(mode=mode, given=sorted(given)):
                    self.assert_quiet_refusal(built, "bad rrf_k: 0", "alpha", ["AAA"], None, mode=mode,
                                              rrf_k=0, **given)

    def test_the_refusals_come_in_the_order_of_f106(self):
        """Numbers, then the index and the embedder, then the embedder's match, then the
        text keys: each before any query, and for calls that would return nothing too."""
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES), text_keys=False)
        other = Recorder(self.embed_module.FakeEmbedder(128))
        calls = {"plain": ("alpha", ["AAA"], None), "no word": ("?! ___", ["AAA"], None),
                 "empty tickers": ("alpha", [], None), "empty forms": ("alpha", None, []),
                 "no filing": ("alpha", ["ZZZ"], None)}
        for mode in ("vector", "hybrid"):
            for name, arguments in calls.items():
                with self.subTest(mode=mode, call=name):
                    # A bad number, no index, and a collapse the store cannot do.
                    self.assert_refused_before_any_query(
                        built, "bad depth: 0", *arguments, mode=mode, depth=0, collapse="exact")
                    # No index or no embedder, and a collapse the store cannot do.
                    for given in ({}, {"index": built.index}, {"embedder": other}):
                        self.assert_refused_before_any_query(
                            built, NEEDS_BOTH, *arguments, mode=mode, collapse="exact", **given)
                        self.assert_refused_before_any_query(built, NEEDS_BOTH, *arguments, mode=mode, **given)
                    # An embedder of another model, and a collapse the store cannot do.
                    self.assert_refused_before_any_query(
                        built, ("mismatch", "embedder"), *arguments, mode=mode, collapse="near",
                        index=built.index, embedder=other)
                    self.assert_refused_before_any_query(
                        built, ("mismatch", "embedder"), *arguments, mode=mode,
                        index=built.index, embedder=other)
                    # Only the text keys are missing.
                    self.assert_refused_before_any_query(
                        built, "store has no text keys", *arguments, mode=mode, collapse="exact",
                        index=built.index, embedder=built.embedder)

    def test_a_keyword_mode_ignores_the_index_and_the_embedder_entirely(self):
        """F106.4: they are not checked: a mismatched embedder, one of the two alone, or
        things that are neither, change nothing."""
        built = self.scope()
        other = Recorder(self.embed_module.FakeEmbedder(128))
        for mode in ("all", "any"):
            for options in ({}, {"collapse": "near", "period": "2025-late", "drop_names": True}):
                bare = search.search_text(built.db, "alpha copper", ["AAA", "BBB"], None, k=10, mode=mode,
                                          **options)
                self.assertTrue(bare)
                for given in ({"index": built.index, "embedder": other}, {"index": built.index},
                              {"embedder": other}, {"index": object(), "embedder": object()},
                              {"index": "no index", "embedder": 7, "vector_query": 5}):
                    with self.subTest(mode=mode, options=options, given=sorted(given)):
                        self.assertEqual(search.search_text(built.db, "alpha copper", ["AAA", "BBB"], None,
                                                            k=10, mode=mode, **options, **given), bare)
        self.assertEqual(other.calls, [])

    def test_any_embedder_of_the_index_s_name_and_size_is_accepted(self):
        built = self.scope()
        expected = built.find(METAL_QUERY, ["AAA"], None, mode="vector")
        self.assertEqual(built.named(expected), ["a5", "a4", "a3", "a2"])
        for embedder in (self.embed_module.FakeEmbedder(DIMS), Recorder(self.embed_module.FakeEmbedder(DIMS))):
            self.assertEqual(search.search_text(built.db, METAL_QUERY, ["AAA"], None, mode="vector",
                                                index=built.index, embedder=embedder), expected)
        if hasattr(self.embed_module, "load_embedder"):     # EM3
            self.assertEqual(search.search_text(
                built.db, METAL_QUERY, ["AAA"], None, mode="vector", index=built.index,
                embedder=self.embed_module.load_embedder(f"fake-{DIMS}")), expected)

    def test_a_bad_mode_collapse_keep_or_period_is_refused_before_anything_else(self):
        """B8 step 1, with an index and an embedder that match: the value is reported, no
        statement has run and the embedder has not been asked."""
        built = self.scope()
        for mode in ("vector", "hybrid"):
            for options, message in (({"collapse": "fuzzy"}, "unknown collapse: fuzzy"),
                                     ({"keep": "newest"}, "unknown keep: newest"),
                                     ({"period": "2024-Q5"}, "bad period: 2024-Q5"),
                                     ({"collapse": "fuzzy", "keep": "newest", "period": "x"},
                                      "unknown collapse: fuzzy"),
                                     ({"keep": "newest", "period": "x", "collapse": "exact"},
                                      "unknown keep: newest")):
                with self.subTest(mode=mode, options=options):
                    self.assert_quiet_refusal(built, message, METAL_QUERY, ["AAA"], None, mode=mode, **options)
        for mode in ("Vector", "vectors", "VECTOR", "hybrid ", "Hybrid", "rrf", "vector+", "keyword"):
            with self.subTest(mode=mode):
                self.assert_quiet_refusal(built, f"unknown mode: {mode}", METAL_QUERY, ["AAA"], None, mode=mode)
                self.assert_quiet_refusal(built, f"unknown mode: {mode}", METAL_QUERY, ["AAA"], None,
                                          mode=mode, collapse="fuzzy", period="x")

    def test_a_bad_number_is_refused_before_any_query(self):
        """F58 and F73 hold in the new modes."""
        built = self.scope()
        for mode in ("vector", "hybrid"):
            for options, message in (({"near_share": 0}, "bad near_share: 0"),
                                     ({"period_window": 0}, "bad period_window: 0"),
                                     ({"depth": 0}, "bad depth: 0"), ({"depth": True}, "bad depth: True"),
                                     ({"depth": 2.5, "period_window": "3"}, "bad period_window: 3"),
                                     ({"depth": 0, "collapse": "fuzzy"}, "unknown collapse: fuzzy")):
                with self.subTest(mode=mode, options=options):
                    statements = []
                    built.db.set_trace_callback(statements.append)
                    try:
                        with self.assertRaises(ValueError) as caught:
                            built.find(METAL_QUERY, ["AAA"], None, mode=mode, **options)
                    finally:
                        built.db.set_trace_callback(None)
                    self.assertEqual(str(caught.exception), message)
                    self.assertEqual(statements, [])

    def test_collapsing_needs_text_keys_in_the_new_modes_too(self):
        """F54, F75: a store from before ST22 is searched by vector, and refuses a collapse."""
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES), text_keys=False)
        self.assertNotIn("text_key", {row[1] for row in built.db.execute("PRAGMA table_info(passage)")})
        self.assertEqual(built.named(built.find(METAL_QUERY, ["AAA"], None, mode="vector")),
                         ["a5", "a4", "a3", "a2"])
        self.assertEqual(built.named(built.find(METAL_QUERY, ["AAA"], None, mode="vector",
                                                period="2025-late")), ["a4", "a2", "a5", "a3"])
        self.assertEqual(built.named(built.find("alpha", ["AAA"], None, mode="hybrid",
                                                vector_query=METAL_QUERY)), ["a3", "a2", "a5", "a4"])
        for mode in ("vector", "hybrid"):
            for collapse in ("exact", "near"):
                with self.subTest(mode=mode, collapse=collapse):
                    statements = []
                    built.db.set_trace_callback(statements.append)
                    try:
                        with self.assertRaises(ValueError) as caught:
                            built.find(METAL_QUERY, ["AAA"], None, mode=mode, collapse=collapse)
                    finally:
                        built.db.set_trace_callback(None)
                    self.assertEqual(str(caught.exception), "store has no text keys")
                    for statement in statements:
                        self.assertIsNone(
                            re.search(r"\b(passage_fts|filing|block|company|match)\b", statement,
                                      re.IGNORECASE), f"a query ran before the refusal: {statement}")


# --- SE17: fusion --------------------------------------------------------------------------

class HybridFusionTests(HybridCase):
    """SE17: the any-word list and the vector list fused by reciprocal rank. Each fused
    order below is worked out by hand from the two lists in the comment beside it."""

    def test_the_fused_order_is_neither_list_s(self):
        # keyword: A 1, B 2, C 3, D 4.   vector: E 1, D 2, C 3, F 4, B 5, A 6.   rrf_k = 10.
        #   D  1/14 + 1/12 = 0.15476
        #   C  1/13 + 1/13 = 0.15385
        #   A  1/11 + 1/16 = 0.15341
        #   B  1/12 + 1/15 = 0.15000
        #   E         1/11 = 0.09091
        #   F         1/14 = 0.07143
        built = self.ladder(H1)
        self.assertEqual(built.keyword_list, ["A", "B", "C", "D"])
        self.assertEqual(built.vector_list, ["E", "D", "C", "F", "B", "A"])
        self.assertEqual(self.fused(built), ["D", "C", "A", "B", "E", "F"])
        # The two lists themselves, through search_text.
        self.assertEqual(built.named(built.find("alpha", ["HYB"], None, k=10, mode="any")), ["A", "B", "C", "D"])
        self.assertEqual(built.named(built.find("alpha", ["HYB"], None, k=10, mode="vector",
                                                vector_query=METAL_QUERY)), ["E", "D", "C", "F", "B", "A"])

    def test_the_constant_is_ten_unless_given(self):
        built = self.ladder(H1)
        default = built.find("alpha", ["HYB"], None, k=10, mode="hybrid", vector_query=METAL_QUERY)
        self.assertEqual(built.named(default), ["D", "C", "A", "B", "E", "F"])
        self.assertEqual(built.find("alpha", ["HYB"], None, k=10, mode="hybrid", vector_query=METAL_QUERY,
                                    rrf_k=10), default)
        self.assertNotEqual(built.named(default), self.fused(built, rrf_k=8))

    def test_rrf_k_changes_the_order_at_the_boundary_between_eight_and_ten(self):
        # A is first in one list and sixth in the other; C is third in both.
        #   1/(k+1) + 1/(k+6) against 2/(k+3): equal at k = 9, A above C below it, C above A
        #   over it.
        #   k = 8:   D 1/12 + 1/10 = 0.18333   A 1/9 + 1/14 = 0.18254   C 2/11 = 0.18182
        #            B 1/10 + 1/13 = 0.17692   E 1/9 = 0.11111          F 1/12 = 0.08333
        #   k = 10:  D 0.15476   C 0.15385   A 0.15341   B 0.15000   E 0.09091   F 0.07143
        built = self.ladder(H1)
        self.assertEqual(self.fused(built, rrf_k=8), ["D", "A", "C", "B", "E", "F"])
        self.assertEqual(self.fused(built, rrf_k=10), ["D", "C", "A", "B", "E", "F"])
        # A small constant lets the first ranks decide:
        #   k = 2:   A 1/3 + 1/8 = 0.45833   D 1/6 + 1/4 = 0.41667   C 2/5 = 0.40000
        #            B 1/4 + 1/7 = 0.39286   E 1/3 = 0.33333         F 1/6 = 0.16667
        self.assertEqual(self.fused(built, rrf_k=2), ["A", "D", "C", "B", "E", "F"])
        # The usual constant of 60 orders these six as 10 does:
        #   D 1/64 + 1/62 = 0.031754   C 2/63 = 0.031746   A 1/61 + 1/66 = 0.031545
        #   B 1/62 + 1/65 = 0.031514   E 1/61 = 0.016393   F 1/64 = 0.015625
        self.assertEqual(self.fused(built, rrf_k=60), ["D", "C", "A", "B", "E", "F"])

    def test_rrf_k_changes_the_order_at_the_boundary_between_ten_and_sixty(self):
        # keyword: X 1, Q 2, R 3, Y 4.   vector: S 1, T 2, U 3, Y 4, W 5, R 6, Q 7, X 8.
        # X is first in one list and eighth in the other; Y is fourth in both: equal at
        # k = 20 (1/21 + 1/28 = 2/24).
        #   k = 10:  X 1/11 + 1/18 = 0.14646   Y 2/14 = 0.14286   Q 1/12 + 1/17 = 0.14216
        #            R 1/13 + 1/16 = 0.13942   S 1/11 = 0.09091   T 1/12 = 0.08333
        #            U 1/13 = 0.07692          W 1/15 = 0.06667
        #   k = 60:  Y 2/64 = 0.031250   X 1/61 + 1/68 = 0.031099   Q 1/62 + 1/67 = 0.031054
        #            R 1/63 + 1/66 = 0.031025   S 0.016393   T 0.016129   U 0.015873   W 0.015385
        built = self.ladder(H2)
        self.assertEqual(built.keyword_list, ["X", "Q", "R", "Y"])
        self.assertEqual(built.vector_list, ["S", "T", "U", "Y", "W", "R", "Q", "X"])
        self.assertEqual(self.fused(built), ["X", "Y", "Q", "R", "S", "T", "U", "W"])
        self.assertEqual(self.fused(built, rrf_k=10), ["X", "Y", "Q", "R", "S", "T", "U", "W"])
        self.assertEqual(self.fused(built, rrf_k=60), ["Y", "X", "Q", "R", "S", "T", "U", "W"])
        self.assertEqual(self.fused(built, rrf_k=19), ["X", "Y", "Q", "R", "S", "T", "U", "W"])
        # At 20 the two are exactly equal, 1/12 (F106.8): X, first in the keyword list, leads.
        self.assertEqual(self.fused(built, rrf_k=20), ["X", "Y", "Q", "R", "S", "T", "U", "W"])
        self.assertEqual(self.fused(built, rrf_k=21), ["Y", "X", "Q", "R", "S", "T", "U", "W"])

    def test_rank_starts_at_one(self):
        # H1 with rrf_k = 1. keyword: A 1, B 2, C 3, D 4.   vector: E 1, D 2, C 3, F 4, B 5, A 6.
        #   ranks from one:   A 1/2 + 1/7 = 0.6429   D 1/5 + 1/3 = 0.5333   E 1/2 = 0.5
        #                     B 1/3 + 1/6 = 0.5      C 1/4 + 1/4 = 0.5      F 1/5 = 0.2
        #   ranks from zero:  A 1/1 + 1/6 = 1.1667   E 1/1 = 1.0            D 1/4 + 1/2 = 0.75
        # From one, D is second and above E. B, C and E are each exactly 1/2 (F106.8):
        # B then C by keyword rank, then E, which is in no keyword list.
        built = self.ladder(H1)
        self.assertEqual(self.fused(built, rrf_k=1), ["A", "D", "B", "C", "E", "F"])

    def test_scores_are_compared_exactly_as_fractions(self):
        """F106.8: two different sums that are mathematically equal tie, and the tie rule
        decides."""
        # H5 with rrf_k = 9. keyword: I 1, J 2, P 3, K 4, L 5, Q 6.   vector: Q 1, I 2, P 3,
        # K 4, L 5, J 6.
        #   I 1/10 + 1/11 = 21/110 = 0.1909
        #   P 1/12 + 1/12 = 1/6          Q 1/15 + 1/10 = 1/6: equal; P is third in the
        #   keyword list and Q sixth, so P comes first. (As 64-bit floats Q's sum is the
        #   larger by one unit in the last place, which would put Q first.)
        #   J 1/11 + 1/15 = 0.1576   K 2/13 = 0.1538   L 2/14 = 0.1429
        built = self.ladder(H5)
        self.assertEqual(built.keyword_list, ["I", "J", "P", "K", "L", "Q"])
        self.assertEqual(built.vector_list, ["Q", "I", "P", "K", "L", "J"])
        self.assertGreater(1 / 15 + 1 / 10, 1 / 12 + 1 / 12)       # what floats would say
        self.assertEqual(self.fused(built, rrf_k=9), ["I", "P", "Q", "J", "K", "L"])
        # H1 with rrf_k = 1: B 1/3 + 1/6, C 1/4 + 1/4 and E 1/2 are all one half.
        built = self.ladder(H1, name="h1")
        self.assertEqual(self.fused(built, rrf_k=1), ["A", "D", "B", "C", "E", "F"])
        # H1 with rrf_k = 9: A 1/10 + 1/15 and C 1/12 + 1/12 are both 1/6; A is first in
        # the keyword list. D 1/13 + 1/11 = 0.1678 is above them, B 1/11 + 1/14 = 0.1623 below.
        self.assertEqual(self.fused(built, rrf_k=9), ["D", "A", "C", "B", "E", "F"])

    def test_equal_scores_are_ordered_by_keyword_rank(self):
        # keyword: A 1, B 2, D 3.   vector: B 1, A 2, C 3, D 4.   rrf_k = 10.
        #   A 1/11 + 1/12 and B 1/12 + 1/11: the same two terms. A is first in the keyword
        #   list, B in the vector list: A comes first.
        #   D 1/13 + 1/14 = 0.14835   C 1/13 = 0.07692
        built = self.ladder(H3)
        self.assertEqual(built.keyword_list, ["A", "B", "D"])
        self.assertEqual(built.vector_list, ["B", "A", "C", "D"])
        self.assertEqual(self.fused(built), ["A", "B", "D", "C"])
        self.assertEqual(self.fused(built, rrf_k=60), ["A", "B", "D", "C"])
        self.assertEqual(self.fused(built, k=1), ["A"])

    def test_a_passage_in_one_list_scores_that_list_s_term_only(self):
        # H1 with each list cut to three (depth = 3): keyword A B C, vector E D C.
        #   C 1/13 + 1/13 = 0.15385
        #   A 1/11 and E 1/11: equal; A is in the keyword list, so it comes first.
        #   B 1/12 and D 1/12: equal; B is in the keyword list.
        built = self.ladder(H1)
        self.assertEqual(self.fused(built, k=3, depth=3), ["C", "A", "E"])
        self.assertEqual(self.fused(built, k=1, depth=3), ["C"])
        self.assertEqual(self.fused(built, k=2, depth=2), ["A", "E"])     # A 1/11, E 1/11, B 1/12, D 1/12

    def test_a_passage_outside_the_keyword_list_comes_after_an_equal_one_inside_it(self):
        # H4. keyword: A 1.   vector: E 1, A 2.   Each list cut to one: A 1/11, E 1/11.
        # E has the lower accession and is first in the vector list; A is in the keyword
        # list and comes first.
        built = self.ladder(H4, cik="22")
        self.assertEqual(built.keyword_list, ["A"])
        self.assertEqual(built.vector_list, ["E", "A"])
        self.assertEqual(self.fused(built, k=1, depth=1), ["A"])
        # With both lists whole: A 1/11 + 1/12 = 0.17424, E 1/11 = 0.09091.
        self.assertEqual(self.fused(built), ["A", "E"])
        # Here A has the lower passage id; in H1 E has, and there too A comes first
        # (test_a_passage_in_one_list_scores_that_list_s_term_only). So neither the
        # accession nor the passage id decides.
        self.assertLess(built.ids["A"], built.ids["E"])
        self.assertGreater(ids_of(ladder("HYB", "21", H1)[1])["A"], ids_of(ladder("HYB", "21", H1)[1])["E"])

    def test_depth_is_the_length_of_each_list(self):
        # H1. depth = 4: keyword A B C D, vector E D C F.
        #   D 1/14 + 1/12 = 0.15476   C 2/13 = 0.15385   A 1/11 = E 1/11 (A first)
        #   B 1/12 = 0.08333          F 1/14 = 0.07143
        built = self.ladder(H1)
        self.assertEqual(self.fused(built, k=4, depth=4), ["D", "C", "A", "E"])
        # depth = 5: vector E D C F B, so B scores 1/12 + 1/15 = 0.15 and A still 1/11.
        self.assertEqual(self.fused(built, k=5, depth=5), ["D", "C", "B", "A", "E"])
        # depth = 6 and the default of 100: every passage, the order of the first test.
        self.assertEqual(self.fused(built, k=6, depth=6), ["D", "C", "A", "B", "E", "F"])
        self.assertEqual(self.fused(built, k=3), ["D", "C", "A"])
        self.assertEqual(self.fused(built, k=3, depth=100), ["D", "C", "A"])
        self.assertEqual(self.fused(built, k=3, depth=3), ["C", "A", "E"])
        # k widens both lists when it is the larger: max(k, depth).
        self.assertEqual(self.fused(built, k=6, depth=1), ["D", "C", "A", "B", "E", "F"])
        self.assertEqual(self.fused(built, k=4, depth=3), ["D", "C", "A", "E"])

    def test_the_fused_list_is_cut_to_k_and_the_default_k_is_five(self):
        built = self.ladder(H1)
        whole = built.find("alpha", ["HYB"], None, k=10, mode="hybrid", vector_query=METAL_QUERY)
        for k in (1, 2, 5, 6, 7):
            with self.subTest(k=k):
                self.assertEqual(built.find("alpha", ["HYB"], None, k=k, mode="hybrid",
                                            vector_query=METAL_QUERY), whole[:k])
        self.assertEqual(built.find("alpha", ["HYB"], None, mode="hybrid", vector_query=METAL_QUERY), whole[:5])

    def test_with_no_word_the_vector_list_is_used_alone(self):
        built = self.ladder(H1)
        for query in ("", "?! ___"):
            with self.subTest(query=query):
                self.assertEqual(built.named(built.find(query, ["HYB"], None, k=10, mode="hybrid",
                                                        vector_query=METAL_QUERY)), built.vector_list)
        self.assertEqual(built.named(built.find("", ["HYB"], None, k=2, depth=2, mode="hybrid",
                                                vector_query=METAL_QUERY)), ["E", "D"])

    def test_with_no_text_the_keyword_list_is_used_alone(self):
        built = self.ladder(H1)
        for text in ("", "?! ___"):
            with self.subTest(vector_query=text):
                items = built.find("alpha", ["HYB"], None, k=10, mode="hybrid", vector_query=text)
                self.assertEqual(built.named(items), built.keyword_list)
                self.assertEqual(items, search.search_text(built.db, "alpha", ["HYB"], None, k=10, mode="any"))

    def test_with_no_word_and_no_text_there_is_nothing(self):
        built = self.ladder(H1)
        self.assertEqual(built.find("?!", ["HYB"], None, mode="hybrid", vector_query="..."), [])
        self.assertEqual(built.find("", ["HYB"], None, mode="hybrid"), [])
        self.assertEqual(built.find("?!", None, None, mode="hybrid"), [])

    def test_a_word_no_passage_holds_leaves_the_vector_list(self):
        # keyword: nothing.   vector: E 1 ... A 6. Every score is one term, in vector order.
        built = self.ladder(H1)
        self.assertEqual(built.named(built.find("zebra", ["HYB"], None, k=10, mode="hybrid",
                                                vector_query=METAL_QUERY)), built.vector_list)

    def test_the_keyword_list_is_the_any_word_list(self):
        # "alpha zebra" finds nothing under mode "all"; the hybrid's keyword list is the
        # any-word list, so the fused order is that of the first test.
        built = self.ladder(H1)
        self.assertEqual(search.search_text(built.db, "alpha zebra", ["HYB"], None, k=10), [])
        self.assertEqual(built.named(built.find("alpha zebra", ["HYB"], None, k=10, mode="hybrid",
                                                vector_query=METAL_QUERY)), ["D", "C", "A", "B", "E", "F"])

    def test_one_request_of_the_embedder_for_each_hybrid_search(self):
        built = self.ladder(H1)
        before = len(built.embedder.calls)
        built.find("alpha", ["HYB"], None, mode="hybrid", vector_query=METAL_QUERY)
        built.find("alpha", ["HYB"], None, mode="hybrid", vector_query=METAL_QUERY, collapse="near", k=2)
        self.assertEqual(built.embedder.calls[before:], [([METAL_QUERY], "query")] * 2)
        # With no vector_query the text embedded is the query.
        built.find("alpha copper", ["HYB"], None, mode="hybrid")
        self.assertEqual(built.embedder.calls[before + 2:], [(["alpha copper"], "query")])

    def test_the_scope_bounds_both_lists_before_any_cut(self):
        # SCOPE, AAA only. keyword: a3 1, a2 2.   vector: a5 1, a4 2, a3 3, a2 4.
        #   whole lists:   a3 1/11 + 1/13 = 0.16783   a2 1/12 + 1/14 = 0.15476
        #                  a5 1/11 = 0.09091          a4 1/12 = 0.08333
        #   depth = 2:     keyword a3 a2, vector a5 a4: a3 1/11 = a5 1/11 (a3 first),
        #                  a2 1/12 = a4 1/12 (a2 first)
        # The store's nearest passages and its first "alpha" passage by rank are BBB's.
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        self.assert_vector_order(built, METAL_QUERY, ["a5", "a4", "a3", "a2"], tickers=["AAA"])
        self.assertEqual(built.named(search.search_text(built.db, "alpha", ["AAA"], None, mode="any")),
                         ["a3", "a2"])

        def fused(tickers, forms, **options):
            return built.named(built.find("alpha", tickers, forms, mode="hybrid",
                                          vector_query=METAL_QUERY, **options))

        self.assertEqual(fused(["AAA"], None, k=4), ["a3", "a2", "a5", "a4"])
        self.assertEqual(fused(["AAA"], None, k=2, depth=2), ["a3", "a5"])
        self.assertEqual(fused(["AAA"], None, k=4, depth=2), ["a3", "a2", "a5", "a4"])
        # One form: keyword a2 1, vector a4 1, a2 2: a2 1/11 + 1/12, a4 1/11.
        self.assertEqual(fused(["AAA"], ["10-Q"], k=2, depth=2), ["a2", "a4"])
        self.assertEqual(fused(["AAA"], ["10-Q"], k=1, depth=1), ["a2"])
        self.assertEqual(fused([], None), [])
        self.assertEqual(fused(["AAA"], []), [])

    def test_the_items_are_todays_and_a_passage_without_the_word_starts_at_its_first_character(self):
        built = self.ladder(H1)
        items = built.find("alpha", ["HYB"], None, k=6, mode="hybrid", vector_query=METAL_QUERY)
        expected = []
        for label in ("D", "C", "A", "B", "E", "F"):
            source, block = built.places[label]
            text = source["blocks"][block]
            expected.append(evidence(source, text, word="alpha" if "alpha" in text else None))
        self.assertEqual(items, expected)
        self.assertEqual(items[0]["text"], "alpha copper nickel cobalt lithium zinc padD0 padD1 padD2.")
        self.assertEqual(items[4]["text"], "noteE plainE copper nickel cobalt lithium zinc tin padE0 padE1.")
        for item in items:
            self.assertEqual(set(item), SEARCH_KEYS)
        self.assert_served(built, items)
        short = built.find("alpha", ["HYB"], None, k=6, mode="hybrid", vector_query=METAL_QUERY,
                           snippet_chars=12)
        self.assertEqual([item["text"] for item in short],
                         ["alpha copper", "alpha copper", "alpha copper", "alpha copper", "noteE plainE", "noteF plainF"])
        self.assert_served(built, short)


# --- The built improvements, in the new modes ----------------------------------------------

class ImprovementTests(HybridCase):
    """B8 steps 2 to 6 with a vector or a fused list: name words, then the candidates, then
    the period boost, then collapsing, then the cut to k."""

    def rep(self):
        built = self.build(REP_FILINGS, ids_of(REP_PLACES), REP_COMPANIES)
        copies = sorted(["t1", "t2", "t3", "t4", "t5"], key=lambda label: built.ids[label])
        self.assert_vector_order(built, METAL_QUERY, [*copies, "near", "u", "v", "w"], tied=copies)
        return built

    def vector(self, built, **options):
        options.setdefault("k", 5)
        return built.find(METAL_QUERY, ["REP"], None, mode="vector", **options)

    def hybrid(self, built, **options):
        options.setdefault("k", 5)
        return built.find("alpha", ["REP"], None, mode="hybrid", vector_query=METAL_QUERY, **options)

    # The items of the vector searches below: the query is METAL_QUERY, so every snippet
    # starts at "copper", the first of its words in each passage.
    T5 = staticmethod(lambda word="copper", **extra: evidence(R5, REP_T, word=word, **extra))
    NEAR = evidence(R6, REP_T2, word="copper")
    U = evidence(R3, REP_U, block=1, word="copper")
    V = evidence(R4, REP_V, block=1, word="copper")
    W = evidence(R5, REP_W, block=1, word="copper")

    def test_without_collapsing_a_repeated_paragraph_fills_a_vector_list(self):
        built = self.rep()
        items = self.vector(built)
        self.assertEqual(len(items), 5)
        self.assertEqual({item["text"] for item in items}, {REP_T[REP_T.index("copper"):]})
        self.assertEqual(sorted(item["accession"] for item in items),
                         [source["accession"] for source in (R1, R2, R3, R4, R5)])
        for item in items:
            self.assertEqual(set(item), SEARCH_KEYS)

    def test_exact_collapsing_makes_the_paragraph_one_item_of_a_vector_list(self):
        # vector: the five copies of T, then T2, U, V, W. One group for T, standing first;
        # the copy served is the latest filing's, and the annual report before it has it too.
        built = self.rep()
        expected = [self.T5(repeats=T_REPEATS), self.NEAR, self.U, self.V, self.W]
        self.assertEqual(self.vector(built, collapse="exact"), expected)
        self.assertEqual(self.vector(built, collapse="exact", keep="latest", k=10), expected)
        self.assertEqual(set(expected[0]), SEARCH_KEYS | {"repeats"})
        self.assertEqual(self.vector(built, collapse="exact", keep="earliest")[0],
                         evidence(R1, REP_T, word="copper",
                                  repeats=repeats(5, "2021-03-01", "2025-03-01", False)))

    def test_the_list_is_cut_to_k_after_collapsing(self):
        built = self.rep()
        whole = self.vector(built, collapse="exact", k=10)
        self.assertEqual(len(whole), 5)
        for k in (1, 2, 4):
            with self.subTest(k=k):
                self.assertEqual(self.vector(built, collapse="exact", k=k), whole[:k])
                self.assertEqual(self.hybrid(built, collapse="exact", k=k),
                                 self.hybrid(built, collapse="exact", k=10)[:k])

    def test_depth_bounds_the_candidates_that_are_collapsed(self):
        # The pool is the five copies when depth is five: one item, fewer than k. The count
        # of filings still comes from the whole store (SE14).
        built = self.rep()
        self.assertEqual(self.vector(built, collapse="exact", k=3, depth=5), [self.T5(repeats=T_REPEATS)])
        self.assertEqual(self.vector(built, collapse="exact", k=3, depth=6),
                         [self.T5(repeats=T_REPEATS), self.NEAR])
        self.assertEqual(self.vector(built, collapse="exact", k=1, depth=1), [self.T5(repeats=T_REPEATS)])
        # k widens the pool when it is the larger: seven candidates, the copies, T2 and U.
        self.assertEqual(self.vector(built, collapse="exact", k=7, depth=1),
                         [self.T5(repeats=T_REPEATS), self.NEAR, self.U])

    def test_near_collapsing_folds_the_near_copy_into_the_paragraph(self):
        built = self.rep()
        self.assertGreaterEqual(search.shingle_share(REP_T, REP_T2), 0.6)
        self.assertLess(search.shingle_share(REP_T, REP_U), 0.6)
        expected = [self.T5(repeats=T_REPEATS, similar=T_SIMILAR), self.U, self.V, self.W]
        self.assertEqual(self.vector(built, collapse="near"), expected)
        self.assertEqual(self.vector(built, collapse="near", near_share=0.8), expected)
        # Five of six shared sequences is 0.83: a share of 0.9 does not fold it.
        self.assertEqual(self.vector(built, collapse="near", near_share=0.9),
                         self.vector(built, collapse="exact"))

    def test_the_period_boost_moves_the_period_s_filings_to_the_front_of_a_vector_list(self):
        # "2023" is filings made from 2023-01-01 to 2024-03-31: R3 and R4. Their passages
        # are the copies t3 and t4, then U and V, in the order they stood in.
        built = self.rep()
        items = self.vector(built, period="2023", k=9)
        self.assertEqual({built.labels[item["passage_id"]] for item in items[:2]}, {"t3", "t4"})
        self.assertEqual(items[2:4], [self.U, self.V])
        self.assertEqual({built.labels[item["passage_id"]] for item in items[4:7]}, {"t1", "t2", "t5"})
        self.assertEqual(items[7:], [self.NEAR, self.W])
        self.assertEqual(sorted(items, key=lambda item: item["passage_id"]),
                         sorted(self.vector(built, k=9), key=lambda item: item["passage_id"]))
        # The boost is cut to k afterwards.
        self.assertEqual(self.vector(built, period="2023", k=4)[2:], [self.U, self.V])
        # A period no filing falls in changes nothing (F11: a boost, never a filter).
        self.assertEqual(self.vector(built, period="2019", k=9), self.vector(built, k=9))

    def test_the_boost_then_the_collapse(self):
        # After the boost: t3 or t4, the other, U, V, three more copies, T2, W. The group of
        # T stands first, and the copy served is the one from the period: R4's, the later
        # of the two preferred filings. T2 now stands after U and V.
        built = self.rep()
        served = evidence(R4, REP_T, word="copper", repeats=T_REPEATS)
        self.assertEqual(self.vector(built, period="2023", collapse="exact"),
                         [served, self.U, self.V, self.NEAR, self.W])
        self.assertEqual(self.vector(built, period="2023", collapse="near"),
                         [dict(served, similar=T_SIMILAR), self.U, self.V, self.W])
        self.assertEqual(self.vector(built, period="2023", collapse="exact", keep="earliest")[0],
                         evidence(R3, REP_T, word="copper", repeats=T_REPEATS))

    def test_the_collapse_comes_after_the_boost_not_before(self):
        # vector for ORD_QUERY: a, t21, t23. The period "2023" prefers the 2023 filing.
        # A window of two holds a and t21, neither preferred: nothing moves. Then the two
        # copies are one group where t21 stood, second, serving the 2023 copy. Collapsing
        # first and boosting the groups would put that group first.
        built = self.build([O21, O23], ids_of(ORD_PLACES))
        self.assert_vector_order(built, ORD_QUERY, ["a", "t21", "t23"])

        def find(**options):
            return built.find(ORD_QUERY, ["ORD"], None, mode="vector", **options)

        first = evidence(O21, O21["blocks"][0], word="copper")
        group = evidence(O23, ORD_T, word="copper", repeats=ORD_REPEATS)
        self.assertEqual(built.named(find(period="2023", period_window=2)), ["a", "t21", "t23"])
        self.assertEqual(find(period="2023", period_window=2, collapse="exact"), [first, group])
        # A window of three holds the 2023 copy: it moves to the front, and so does its group.
        self.assertEqual(built.named(find(period="2023", period_window=3)), ["t23", "a", "t21"])
        self.assertEqual(find(period="2023", period_window=3, collapse="exact"), [group, first])
        self.assertEqual(find(period="2023", collapse="exact"), [group, first])
        # Without a period the group stands second and still serves the latest copy.
        self.assertEqual(find(collapse="exact"), [first, group])
        self.assertEqual(find(collapse="exact", k=1), [first])

    def test_depth_bounds_the_candidates_before_the_boost(self):
        # SCOPE, AAA only. vector: a5, a4, a3, a2. "2025-late" is filings made from
        # 2025-07-01: the quarterly report, which holds a4 and a2.
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))

        def boosted(**options):
            return built.named(built.find(METAL_QUERY, ["AAA"], None, mode="vector",
                                          period="2025-late", **options))

        self.assertEqual(boosted(k=4), ["a4", "a2", "a5", "a3"])
        self.assertEqual(boosted(k=1, depth=1), ["a5"])       # a4 is not a candidate
        self.assertEqual(boosted(k=1, depth=2), ["a4"])
        self.assertEqual(boosted(k=2, depth=2), ["a4", "a5"])
        self.assertEqual(boosted(k=2, depth=4), ["a4", "a2"])
        self.assertEqual(boosted(k=3, depth=1), ["a4", "a5", "a3"])   # the pool is max(k, depth)
        self.assertEqual(boosted(k=2, depth=4, period_window=1), ["a5", "a4"])
        self.assertEqual(boosted(k=2, depth=4, period_window=3), ["a4", "a5"])
        # The scope still holds: the boost never brings in a filing outside it.
        self.assertEqual(built.named(built.find(METAL_QUERY, ["AAA"], ["10-K"], mode="vector",
                                                period="2025-late")), ["a5", "a3"])

    def test_the_period_boost_moves_the_candidates_of_a_fused_list(self):
        # SCOPE, AAA only. keyword: a3 1, a2 2.   vector: a5 1, a4 2, a3 3, a2 4.
        #   fused: a3 1/11 + 1/13 = 0.1678, a2 1/12 + 1/14 = 0.1548, a5 1/11, a4 1/12.
        # "2025-late" prefers the quarterly report, which holds a2 and a4: they move to the
        # front in the order they stood in.
        built = self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))
        self.assert_vector_order(built, METAL_QUERY, ["a5", "a4", "a3", "a2"], tickers=["AAA"])

        def fused(**options):
            return built.named(built.find("alpha", ["AAA"], None, mode="hybrid", vector_query=METAL_QUERY,
                                          **options))

        self.assertEqual(fused(k=4), ["a3", "a2", "a5", "a4"])
        self.assertEqual(fused(k=4, period="2025-late"), ["a2", "a4", "a3", "a5"])
        self.assertEqual(fused(k=2, period="2025-late"), ["a2", "a4"])
        # A window of two holds a3 and a2 only; of three, a5 as well: a4 stays last.
        self.assertEqual(fused(k=4, period="2025-late", period_window=2), ["a2", "a3", "a5", "a4"])
        self.assertEqual(fused(k=4, period="2025-late", period_window=3), ["a2", "a3", "a5", "a4"])
        # Lists of two (depth 2): fused a3, a5, a2, a4 (two ties, the keyword's first).
        self.assertEqual(fused(k=2, depth=2), ["a3", "a5"])
        self.assertEqual(fused(k=2, depth=2, period="2025-late"), ["a2", "a4"])
        self.assertEqual(fused(k=4, period="2019"), ["a3", "a2", "a5", "a4"])

    def test_a_fused_list_is_collapsed_and_boosted_too(self):
        # keyword ("alpha", every passage ties): t1 1, t2 2, t3 3, U 4, t4 5, V 6, t5 7,
        # W 8, T2 9.   vector: the five copies 1 to 5, T2 6, U 7, V 8, W 9.
        #   t1 is at least 1/11 + 1/15 = 0.1576, whatever its place among the copies
        #   U   1/14 + 1/17 = 0.1303
        #   V   1/16 + 1/18 = 0.1181
        #   T2  1/19 + 1/16 = 0.1151
        #   W   1/18 + 1/19 = 0.1082
        # So the group of T is first, then U, V, T2, W: T2 after U and V, where the vector
        # list has it before them.
        built = self.rep()
        self.assertEqual(
            built.named(search.search_text(built.db, "alpha", ["REP"], None, k=10, mode="any")),
            ["t1", "t2", "t3", "u", "t4", "v", "t5", "w", "near"])
        self.assertEqual(self.hybrid(built, collapse="exact"),
                         [self.T5(word="alpha", repeats=T_REPEATS), *(self.alpha(item) for item in
                                                                    (self.U, self.V, self.NEAR, self.W))])
        self.assertEqual(self.hybrid(built, collapse="near"),
                         [self.T5(word="alpha", repeats=T_REPEATS, similar=T_SIMILAR),
                          *(self.alpha(item) for item in (self.U, self.V, self.W))])
        # With the period: t3 is at least 1/13 + 1/15 = 0.1436, above U, so the group of T
        # is still first; it serves R4's copy.
        self.assertEqual(self.hybrid(built, collapse="exact", period="2023"),
                         [evidence(R4, REP_T, word="alpha", repeats=T_REPEATS),
                          *(self.alpha(item) for item in (self.U, self.V, self.NEAR, self.W))])
        # Uncollapsed, the first of the fused list is a copy of T and so are the next two:
        # the third best copy scores at least 1/13 + 1/15, above U.
        plain = self.hybrid(built, k=3)
        self.assertEqual({item["text"] for item in plain}, {REP_T[REP_T.index("alpha"):]})

    @staticmethod
    def alpha(item):
        """The same item with its snippet starting at "alpha", the word of the query."""
        accession, block = item["accession"], int(item["handle"].split("/")[1].split("@")[0])
        source = next(source for source in REP_FILINGS if source["accession"] == accession)
        return evidence(source, source["blocks"][block], block=block, word="alpha")

    def test_name_words_do_not_rank_a_vector_list(self):
        # NAM_QUERY is "copper Exxon Mobil ExxonMobil nickel cobalt". Words shared with it:
        #   as it stands:        n3 4 (exxon and three metals), n1 3 (the three name words),
        #                        n2 2, n4 1
        #   less the name words: n3 3, n2 2, n4 1, n1 0
        built = self.build([NAM_FILING], NAM_IDS, NAM_COMPANIES)
        self.assert_vector_order(built, NAM_QUERY, ["n3", "n1", "n2", "n4"])
        self.assert_vector_order(built, "copper nickel cobalt", ["n3", "n2", "n4", "n1"])
        self.assertEqual(search.name_words(built.db, ["XOM"]), {"exxon", "mobil", "exxonmobil", "xom"})

        def find(**options):
            return built.named(built.find(NAM_QUERY, ["XOM"], None, mode="vector", **options))

        self.assertEqual(find(), ["n3", "n1", "n2", "n4"])
        self.assertEqual(find(drop_names=False), ["n3", "n1", "n2", "n4"])
        self.assertEqual(find(drop_names=True), ["n3", "n2", "n4", "n1"])
        self.assertEqual(find(drop_names=True, k=2, depth=2), ["n3", "n2"])
        self.assertEqual(built.embedder.calls[-1], (["copper nickel cobalt"], "query"))
        # With no ticker filter there are no name words.
        self.assertEqual(built.named(built.find(NAM_QUERY, None, None, mode="vector", drop_names=True)),
                         ["n3", "n1", "n2", "n4"])

    def test_the_snippet_uses_the_words_of_the_query_after_name_dropping(self):
        built = self.build([NAM_FILING], NAM_IDS, NAM_COMPANIES)
        text = "copper nickel cobalt"

        def find(query, **options):
            return built.find(query, ["XOM"], None, mode="vector", vector_query=text, **options)

        # As it stands "exxon" is a word of the query: n3 and n1 start there.
        self.assertEqual(find("Exxon alpha"), [
            evidence(NAM_FILING, N3, block=2, word="exxon"), evidence(NAM_FILING, N2, block=1, word="alpha"),
            evidence(NAM_FILING, N4, block=3), evidence(NAM_FILING, N1, block=0, word="exxon")])
        # Less the name words the query is "alpha": n3 has none of it and starts at its
        # first character; n1 starts at "alpha".
        self.assertEqual(find("Exxon alpha", drop_names=True), [
            evidence(NAM_FILING, N3, block=2), evidence(NAM_FILING, N2, block=1, word="alpha"),
            evidence(NAM_FILING, N4, block=3), evidence(NAM_FILING, N1, block=0, word="alpha")])
        # A query of name words only keeps its words (SE10).
        self.assertEqual(find("Exxon Mobil", drop_names=True)[3],
                         evidence(NAM_FILING, N1, block=0, word="exxon"))

    def test_name_words_leave_both_lists_of_a_hybrid_search(self):
        # query "Exxon alpha", less the name words "alpha": keyword n1 1, n2 2.
        # text NAM_QUERY, less the name words: vector n3 1, n2 2, n4 3, n1 4.   rrf_k = 10.
        #   n2 1/12 + 1/12 = 0.16667
        #   n1 1/11 + 1/14 = 0.16234
        #   n3        1/11 = 0.09091
        #   n4        1/13 = 0.07692
        built = self.build([NAM_FILING], NAM_IDS, NAM_COMPANIES)
        self.assert_vector_order(built, "copper nickel cobalt", ["n3", "n2", "n4", "n1"])
        self.assertEqual(built.named(search.search_text(built.db, "Exxon alpha", ["XOM"], None, mode="any",
                                                        drop_names=True)), ["n1", "n2"])
        items = built.find("Exxon alpha", ["XOM"], None, mode="hybrid", vector_query=NAM_QUERY,
                           drop_names=True)
        self.assertEqual(built.named(items), ["n2", "n1", "n3", "n4"])
        self.assertEqual(built.embedder.calls, [(["copper nickel cobalt"], "query")])
        self.assertEqual(items, [
            evidence(NAM_FILING, N2, block=1, word="alpha"), evidence(NAM_FILING, N1, block=0, word="alpha"),
            evidence(NAM_FILING, N3, block=2), evidence(NAM_FILING, N4, block=3)])

    def test_names_period_and_collapse_together(self):
        # REP's name words are repeat, metals, repeatmetals and rep. The text less them is
        # METAL_QUERY, so the list is the one of test_the_boost_then_the_collapse.
        built = self.rep()
        self.assertEqual(search.name_words(built.db, ["REP"]), {"repeat", "metals", "repeatmetals", "rep"})
        text = "copper nickel cobalt lithium Repeat Metals zinc tin silver lead"
        served = evidence(R4, REP_T, repeats=T_REPEATS, similar=T_SIMILAR)
        whole = [evidence(R3, REP_U, block=1), evidence(R4, REP_V, block=1), evidence(R5, REP_W, block=1)]
        # In vector mode the query has no word of any passage: each snippet is from the
        # passage's first character.
        for mode, expected in (("vector", [served, *whole]),
                               ("hybrid", [evidence(R4, REP_T, word="alpha", repeats=T_REPEATS,
                                                    similar=T_SIMILAR),
                                           *(self.alpha(item) for item in (self.U, self.V, self.W))])):
            with self.subTest(mode=mode):
                before = len(built.embedder.calls)
                items = built.find("Rep alpha" if mode == "hybrid" else "zebra", ["REP"], None, mode=mode,
                                   vector_query=text, drop_names=True, period="2023", collapse="near")
                self.assertEqual(built.embedder.calls[before:], [([METAL_QUERY], "query")])
                self.assertEqual(items, expected)
                self.assert_served(built, items)


# --- Defaults ------------------------------------------------------------------------------

class DefaultsTests(VectorCase):
    """B8: the four new arguments, their places and their defaults. Without them every
    call is today's."""

    def scope(self):
        return self.build(SCOPE_FILINGS, ids_of(SCOPE_PLACES))

    def test_a_keyword_search_of_these_stores_is_todays(self):
        """DELIBERATE PIN: passes before SE16."""
        built = self.scope()
        items = search.search_text(built.db, "alpha", None, None, k=10)
        self.assertEqual(built.named(items), ["a3", "a2", "b8", "c1"])
        self.assertEqual(items, [scope_item(label, "alpha") for label in ("a3", "a2", "b8", "c1")])
        self.assertEqual(search.search_text(built.db, "alpha", None, None, k=10, mode="any"), items)
        self.assertEqual(search.search_text(built.db, "alpha copper", ["AAA"], ["10-K"]),
                         [scope_item("a3", "alpha")])
        self.assertEqual(search.search_text(built.db, "?!", None, None), [])

    def test_the_new_defaults_spelled_out_give_the_bare_call(self):
        built = self.scope()
        calls = [("alpha", None, None, {"k": 10}), ("alpha", ["AAA"], None, {}),
                 ("alpha copper", None, ["10-K"], {"mode": "any", "k": 3}),
                 ("alpha", ["AAA", "BBB"], None, {"mode": "any", "collapse": "exact", "period": "2025"}),
                 ("alpha", None, None, {"collapse": "near", "drop_names": True, "snippet_chars": 9}),
                 ("?!", ["AAA"], None, {}), ("alpha", [], None, {})]
        for query, tickers, forms, options in calls:
            with self.subTest(query=query, tickers=tickers, options=options):
                bare = search.search_text(built.db, query, tickers, forms, **options)
                spelled = search.search_text(built.db, query, tickers, forms, index=None, embedder=None,
                                             vector_query=None, rrf_k=10, **options)
                self.assertEqual(spelled, bare)

    def test_a_keyword_search_does_not_use_the_index_or_ask_the_embedder(self):
        """F90: a request of the embedder is made by a search in a vector or hybrid mode,
        and by no other."""
        built = self.scope()
        for mode in ("all", "any"):
            for options in ({}, {"collapse": "exact"}, {"period": "2025-late", "drop_names": True}):
                with self.subTest(mode=mode, options=options):
                    bare = search.search_text(built.db, "alpha copper", ["AAA", "BBB"], None, k=10,
                                              mode=mode, **options)
                    self.assertTrue(bare)
                    given = built.find("alpha copper", ["AAA", "BBB"], None, k=10, mode=mode,
                                       vector_query=METAL_QUERY, rrf_k=3, **options)
                    self.assertEqual(given, bare)
        self.assertEqual(built.embedder.calls, [])

    def test_rrf_k_does_not_change_a_vector_list(self):
        built = self.scope()
        plain = built.find(METAL_QUERY, None, None, k=10, mode="vector")
        for rrf_k in (1, 10, 60):
            self.assertEqual(built.find(METAL_QUERY, None, None, k=10, mode="vector", rrf_k=rrf_k), plain)

    def test_the_new_arguments_follow_near_share_in_the_stated_order(self):
        """B8, stated by calling: index, embedder, vector_query and rrf_k are the fifteenth
        to eighteenth arguments."""
        built = self.scope()
        named = built.find("alpha", ["AAA"], None, k=4, mode="hybrid", vector_query=METAL_QUERY, rrf_k=10)
        self.assertEqual(built.named(named), ["a3", "a2", "a5", "a4"])
        self.assertEqual(search.search_text(built.db, "alpha", ["AAA"], None, 4, 300, "hybrid", False, None,
                                            50, 100, "none", "latest", 0.6, built.index, built.embedder,
                                            METAL_QUERY, 10), named)
        self.assertEqual(search.search_text(built.db, "alpha", ["AAA"], None, 4, 300, "hybrid", False, None,
                                            50, 100, "none", "latest", 0.6, built.index, built.embedder,
                                            METAL_QUERY), named)
        vector = search.search_text(built.db, "alpha", ["AAA"], None, 4, 300, "vector", False, None,
                                    50, 100, "none", "latest", 0.6, built.index, built.embedder, METAL_QUERY)
        self.assertEqual(built.named(vector), ["a5", "a4", "a3", "a2"])
        # The fourteen arguments of today, by position, with the new ones left out.
        self.assertEqual(search.search_text(built.db, "alpha", ["AAA"], None, 5, 300, "all", False, None,
                                            50, 100, "none", "latest", 0.6),
                         search.search_text(built.db, "alpha", ["AAA"], None))

    def test_the_signature_is_the_one_of_b8(self):
        """F83: the present parameters come first, in order; B8 gives the four that follow."""
        parameters = inspect.signature(search.search_text).parameters
        self.assertEqual(list(parameters)[:18], [
            "db", "query", "tickers", "forms", "k", "snippet_chars", "mode", "drop_names", "period",
            "period_window", "depth", "collapse", "keep", "near_share", "index", "embedder",
            "vector_query", "rrf_k"])
        for name in ("index", "embedder", "vector_query"):
            self.assertIsNone(parameters[name].default, name)
        self.assertEqual(parameters["rrf_k"].default, 10)
        self.assertIs(type(parameters["rrf_k"].default), int)
        for name in list(parameters)[:18]:
            self.assertIs(parameters[name].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)


if __name__ == "__main__":
    unittest.main()
