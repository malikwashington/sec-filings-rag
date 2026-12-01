"""SC14 (design-v1-s2.md, B9 and part C, group V): the scorer scores the vector and hybrid
variants. Rulings F30, F63, F64, F76, F83, F90, F97, F106 and F109 bear on this file.

What is read from the design, and tested here.

`score_gold(db, entry, ks, aliases, options, index, embedder)`: when the options' mode is
`vector` or `hybrid` the search is the one of SC11 with `index`, `embedder` and
`vector_query=<the question as it stands>` added. The keyword query is still the question's
keywords (B9). With no index the mode is refused as before, whatever the embedder; with an
index and no embedder it is `an index needs an embedder` (F106.5). For any other mode the
index and the embedder are not passed on (F106.4).

`run(..., variants, index_path, embedder)` refuses, in this order and before any file is
read (F106.6): an unknown variant, a missing gold file, a vector or hybrid variant with no
index path, an index path with no embedder. The index is opened against the fingerprint of
the store the run scores and the embedder's name before anything is scored, also in a
keyword-only run, so an index of another store, an unfinished index, a file that is no index
and another model's index are refused by `open_index`'s own error. `run` closes the index.
The result gains `index_sha256` and `embedder` only when an index path is given.

Two kinds of test. In some, search.search_text is replaced by FakeSearch, which has the
signature of B8 and records what it was called with. In the others the search is the real
one over a store and an index built here with the fake embedder at 2,048 dimensions; the
two rankings are made by hand as tests/filingqa/search/test_search_s2v.py makes them, and
each such test first checks that reading of its store (assert_lists).

How one question gives two different lists in the side-by-side store: the keyword query
leaves out the scorer's stop words ("what", "does", "say", "about", "its", "and"), and the
vector text is the whole question, so a passage that holds those words is near the question
and is found by no keyword.

`run` closes the index whether the scoring returns or raises (F109.1). Not specified and not
tested (F109.2): an embedder of the index's name and another size in a keyword-only run.

A test marked DELIBERATE PIN passes before SC14. Every other test fails until SC14, SE16
and SE17 are built. No test opens a socket or sleeps. The whole file is skipped while numpy
is not installed."""
import hashlib
import importlib
import inspect
import json
import re
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1b import assert_matches, passage_id, sha256_file  # noqa: E402

try:
    from filingqa import scorer
except ImportError:
    scorer = None

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the vector tests need it"
DIMS = 2048
RESULT_KEYS = {"scorer_version", "mode", "ks", "store_sha256", "questions_sha256", "cases_sha256",
               "gold_sha256", "questions", "summary", "cases", "gold"}
INDEX_KEYS = {"index_sha256", "embedder"}
GOLD_ROW_KEYS = {"id", "gold", "found", "hit"}
OPTION_ROW_KEYS = GOLD_ROW_KEYS | {"period", "results", "primary_filing_hit"}
VARIANT_KEYS = {"options", "gold", "repetition", "period"}
EXPECTED_VARIANTS = {
    "keyword": {},
    "keyword+": {"collapse": "exact", "drop_names": True, "period": True},
    "vector": {"mode": "vector"},
    "vector+": {"mode": "vector", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid": {"mode": "hybrid"},
    "hybrid+": {"mode": "hybrid", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid+near": {"mode": "hybrid", "collapse": "near", "drop_names": True, "period": True},
}
VECTOR_VARIANTS = ("vector", "vector+", "hybrid", "hybrid+", "hybrid+near")
# The arguments of search_text that neither SC11 nor SC14 names: left at their defaults.
UNNAMED_DEFAULTS = {"snippet_chars": 300, "period_window": 50, "depth": 100, "keep": "latest",
                    "near_share": 0.6, "rrf_k": 10}
CONTROL = [{"id": "Q090", "category": "control", "period": "latest", "companies": [],
            "question": "Which company will have the best stock next year?"}]
METALS = ("copper", "nickel", "cobalt", "lithium", "zinc", "tin", "silver", "lead")


def use(name):
    if scorer is None:
        raise AssertionError("filingqa.scorer does not exist")
    return getattr(scorer, name)


def write_json(path, value):
    Path(path).write_text(json.dumps(value), encoding="utf-8")
    return Path(path)


def key_of(text):
    """SE7's rule, written out here so that the stores do not depend on search.text_key."""
    folded = re.sub(r"\s+", " ", text).strip().casefold()
    return "K-" + hashlib.sha256(folded.encode("utf-8")).hexdigest()[:16]


def filing(accession, ticker, form, filed, blocks):
    return {"accession": accession, "ticker": ticker, "form": form, "filed": filed, "blocks": list(blocks)}


def write_store(path, filings, companies=()):
    """A store written row by row: every block one passage, with its text key (SE8)."""
    with closing(sqlite3.connect(path)) as db, db:
        store.create_schema(db)
        if "text_key" not in {row[1] for row in db.execute("PRAGMA table_info(passage)")}:
            db.execute("ALTER TABLE passage ADD COLUMN text_key TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS passage_by_key ON passage (text_key)")
        db.execute("CREATE TABLE IF NOT EXISTS company (ticker TEXT NOT NULL, name TEXT NOT NULL, "
                   "PRIMARY KEY (ticker, name))")
        db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", list(companies))
        for item in filings:
            accession = item["accession"]
            db.execute(
                """INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment,
                                       sec_url, page_sha256, extraction_sha256)
                   VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)""",
                (accession, item["ticker"], item["form"], item["filed"], item["filed"],
                 f"https://www.sec.gov/Archives/{accession}.htm", "0" * 64, "0" * 64),
            )
            for ordinal, text in enumerate(item["blocks"]):
                identity = passage_id(accession, ordinal, 0, len(text))
                db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                           (accession, ordinal, text))
                db.execute("INSERT INTO passage (passage_id, accession, block, start, end) "
                           "VALUES (?, ?, ?, ?, ?)", (identity, accession, ordinal, 0, len(text)))
                db.execute("UPDATE passage SET text_key = ? WHERE passage_id = ?", (key_of(text), identity))
                db.execute("INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)", (identity, text))
        db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
    return path


def entry(entry_id, question, *intervals, tickers=("HYB",), style=None, topic=None, passage=None):
    """A gold entry. Each interval is (accession, block, start, end); the first is primary."""
    gold = [{"accession": accession, "block": block, "start": start, "end": end,
             "match": "primary" if position == 0 else "same_fact"}
            for position, (accession, block, start, end) in enumerate(intervals)]
    made = {"id": entry_id, "question": question, "tickers": list(tickers), "gold": gold}
    for key, value in (("style", style), ("topic", topic), ("passage_id", passage)):
        if value is not None:
            made[key] = value
    return made


def at(*values, ks=(1, 3, 5)):
    return {str(k): value for k, value in zip(ks, values, strict=True)}


def measure(hits, of):
    return {"hits": hits, "of": of, "rate": hits / of}


def gold_measure(hits, of, passages):
    return {"hits": hits, "of": of, "rate": hits / of, "passages": passages}


class Untouchable(dict):
    """An entry that may be handed over but not read: any look at it fails the test."""

    def _refuse(self, *arguments, **named):
        raise AssertionError("the entry was looked at")

    __getitem__ = __contains__ = __iter__ = __len__ = _refuse
    get = keys = values = items = _refuse


class Recorder:
    """An embedder (`name`, `dims`, `max_tokens`, `embed`) that answers through the fake
    and keeps every request: (texts, kind)."""

    def __init__(self, inner):
        self.inner = inner
        self.name, self.dims, self.max_tokens = inner.name, inner.dims, inner.max_tokens
        self.calls = []

    def embed(self, texts, kind):
        texts = list(texts)
        self.calls.append((texts, kind))
        return self.inner.embed(texts, kind)


class Stopping(Recorder):
    """Answers its first request and refuses the second: a build it is given stops there."""

    def embed(self, texts, kind):
        if self.calls:
            raise RuntimeError("stopped")
        return super().embed(texts, kind)


class FakeSearch:
    """Stands in for search.search_text, with the signature of B8. It records each call's
    arguments, db left out, and returns the items of the passages that answer(call) names,
    cut to k as the real one cuts."""

    def __init__(self, answer=None):
        self.answer = answer if answer is not None else (lambda call: [])
        self.calls = []

    def __call__(self, db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                 drop_names=False, period=None, period_window=50, depth=100,
                 collapse="none", keep="latest", near_share=0.6,
                 index=None, embedder=None, vector_query=None, rrf_k=10):
        call = {"query": query, "tickers": tickers, "forms": forms, "k": k,
                "snippet_chars": snippet_chars, "mode": mode, "drop_names": drop_names,
                "period": period, "period_window": period_window, "depth": depth,
                "collapse": collapse, "keep": keep, "near_share": near_share, "index": index,
                "embedder": embedder, "vector_query": vector_query, "rrf_k": rrf_k}
        self.calls.append(call)
        items = []
        for identity in self.answer(call):
            accession, block, start, end, text, ticker, form, filed = db.execute(
                """SELECT p.accession, p.block, p.start, p.end, b.text, f.ticker, f.form, f.filed
                   FROM passage AS p
                   JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
                   JOIN filing AS f ON f.accession = p.accession
                   WHERE p.passage_id = ?""", (identity,)).fetchone()
            items.append({"kind": "evidence", "handle": f"S-{accession}/{block}@{start}-{end}",
                          "text": text[start:end], "ticker": ticker, "accession": accession,
                          "form": form, "filed": filed, "passage_id": identity})
        return items[:k]


# --- The side-by-side store ----------------------------------------------------------------

# HYB's five filings, one passage of ten words each. The question's keywords are "hyb",
# "copper" and "nickel"; the words of the whole question are those and the six stop words.
#   p1: both metals, no stop word       keyword rank 1          shares 2 words with the question
#   p2: copper and all six stop words   keyword rank 2 (ties    shares 7
#   p3: nickel and three stop words     with p3, accession)     shares 4
#   p4: five stop words, no metal       not in the keyword list shares 5
#   p5: none of them                    not in the keyword list shares 0
# (and each shares "hyb", a word of every passage's context line, IX1). So:
#   keyword list:  p1, p2, p3
#   vector list:   p2, p4, p3, p1, p5
#   fused, rrf_k 10:  p2 1/12 + 1/11 = 0.1742   p1 1/11 + 1/14 = 0.1623   p3 2/13 = 0.1538
#                     p4 1/12 = 0.0833          p5 1/15 = 0.0667
QUESTION = "What does HYB say about its copper and nickel?"
QUESTION_KEYWORDS = "hyb copper nickel"
P_TEXTS = {
    "p1": "notep1 copper nickel padp10 padp11 padp12 padp13 padp14 padp15 padp16.",
    "p2": "what does say about its and copper padp20 padp21 padp22.",
    "p3": "notep3 what does say nickel padp30 padp31 padp32 padp33 padp34.",
    "p4": "notep4 what does say about its padp40 padp41 padp42 padp43.",
    "p5": "notep5 padp50 padp51 padp52 padp53 padp54 padp55 padp56 padp57 padp58.",
}
HYB_FILINGS = tuple(filing(f"0000000031-26-{number:06d}", "HYB", "10-K", "2026-02-11", [text])
                    for number, text in enumerate(P_TEXTS.values(), start=1))
ACC = {label: source["accession"] for label, source in zip(P_TEXTS, HYB_FILINGS)}
PID = {label: passage_id(ACC[label], 0, 0, len(text)) for label, text in P_TEXTS.items()}
HYB_DROPPED = "What does say about its copper and nickel?"      # the question less "HYB"
KEYWORD_LIST = ["p1", "p2", "p3"]
VECTOR_LIST = ["p2", "p4", "p3", "p1", "p5"]
FUSED_LIST = ["p2", "p1", "p3", "p4", "p5"]
# Two entries with the one question: the passage only a vector finds, and the keyword's first.
G4 = entry("G4", QUESTION, (ACC["p4"], 0, 0, 10), style="paraphrase", topic="say", passage="X4")
G1 = entry("G1", QUESTION, (ACC["p1"], 0, 0, 10), style="lexical", topic="metals", passage="X1")

# --- The store of repeats ------------------------------------------------------------------

# REP: one paragraph, T, in five annual reports; a near copy, T2, in a quarterly report (it
# has T's first nine words: five of its six five-word sequences); and U, V, W. Metals held:
# T 8, T2 7, U 5, V 3, W 1. The question holds all eight metals, so both lists are the five
# copies, then T2, U, V, W.
def rung(label, metals, last=None):
    words = [f"note{label}", "alpha", *METALS[:metals]]
    words += [f"pad{label}{number}" for number in range(10 - len(words))]
    if last is not None:
        words[9] = last
    return " ".join(words) + "."


REP_T, REP_T2 = rung("t", 8), rung("t", 7, last="closing")
REP_U, REP_V, REP_W = rung("u", 5), rung("v", 3), rung("w", 1)
R1 = filing("0000000017-21-000001", "REP", "10-K", "2021-03-01", [REP_T])
R2 = filing("0000000017-22-000001", "REP", "10-K", "2022-03-01", [REP_T])
R3 = filing("0000000017-23-000001", "REP", "10-K", "2023-03-01", [REP_T, REP_U])
R4 = filing("0000000017-24-000001", "REP", "10-K", "2024-03-01", [REP_T, REP_V])
R5 = filing("0000000017-25-000001", "REP", "10-K", "2025-03-01", [REP_T, REP_W])
R6 = filing("0000000017-25-000002", "REP", "10-Q", "2025-06-01", [REP_T2])
REP_FILINGS = (R1, R2, R3, R4, R5, R6)
REP_COMPANIES = [("REP", "REPEAT METALS INC")]
REP_QUESTION = "Does REP hold copper nickel cobalt lithium zinc tin silver lead?"
REP_DROPPED = "Does hold copper nickel cobalt lithium zinc tin silver lead?"
REP_COPIES = [passage_id(source["accession"], 0, 0, len(REP_T)) for source in (R1, R2, R3, R4, R5)]
REP_T5 = passage_id(R5["accession"], 0, 0, len(REP_T))        # the latest copy: the one served
REP_NEAR = passage_id(R6["accession"], 0, 0, len(REP_T2))
REP_UP = passage_id(R3["accession"], 1, 0, len(REP_U))
REP_VP = passage_id(R4["accession"], 1, 0, len(REP_V))
REP_WP = passage_id(R5["accession"], 1, 0, len(REP_W))


class IndexCase(unittest.TestCase):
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
        self.questions = write_json(self.folder / "questions.json", CONTROL)

    def fake(self, dims=DIMS):
        return self.embed_module.FakeEmbedder(dims)

    def store_and_index(self, filings=HYB_FILINGS, companies=(), name="store", dims=DIMS):
        """The paths of a store and of its finished index."""
        path = write_store(self.folder / f"{name}.sqlite", filings, companies)
        out = self.folder / f"{name}.index"
        self.index_module.build(path, out, self.fake(dims))
        return path, out

    def opened(self, path, out):
        """A read-only connection and the index opened against the store."""
        db = store.open_store(path)
        self.addCleanup(db.close)
        index = self.index_module.open_index(out, store.fingerprint(path))
        self.addCleanup(index.close)
        return db, index

    def replaced_search(self, answer=None):
        fake = FakeSearch(answer)
        patcher = mock.patch.object(search, "search_text", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def gold_file(self, entries, name="gold.json"):
        return write_json(self.folder / name, entries)

    def vector_list(self, db, dims, text, ticker):
        """The vector list worked from the store, without `nearest`: passage ids by the
        dot product of the query's row and each passage's row as 16-bit floats hold it,
        highest first, then passage id. Unequal scores must stand clearly apart."""
        fake = self.fake(dims)
        rows = db.execute(
            """SELECT p.passage_id, f.ticker, f.form, f.period_end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p
               JOIN filing AS f ON f.accession = p.accession
               JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               WHERE f.ticker = ? ORDER BY p.accession, p.block, p.start""", (ticker,)).fetchall()
        texts = [f"{name} {form} period ending {period_end}. " + passage
                 for _, name, form, period_end, passage in rows]
        stored = fake.embed(texts, "passage").astype(np.float16).astype(np.float32)
        scores = stored @ fake.embed([text], "query")[0]
        pairs = sorted(((row[0], float(score)) for row, score in zip(rows, scores)),
                       key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower:
                self.assertGreater(higher - lower, 0.01, "the test's scores are too close to order")
        return [identity for identity, _ in pairs]

    def assert_lists(self, db):
        """This file's reading of the side-by-side store: both lists for QUESTION."""
        self.assertEqual(" ".join(use("keywords")(QUESTION)), QUESTION_KEYWORDS)
        found = search.search_text(db, QUESTION_KEYWORDS, ["HYB"], None, k=10, mode="any")
        self.assertEqual([item["passage_id"] for item in found], [PID[label] for label in KEYWORD_LIST])
        self.assertEqual(self.vector_list(db, DIMS, QUESTION, "HYB"), [PID[label] for label in VECTOR_LIST])


def results(labels):
    """A row's "results" (SC11) for these passages of HYB, in this order."""
    return [{"rank": rank, "passage_id": PID[label], "accession": ACC[label], "filed": "2026-02-11"}
            for rank, label in enumerate(labels, start=1)]


def row(entry_id, found, primary, labels):
    """A variant's row at ks (1, 3, 5): found and primary filing hit at each k."""
    return {"id": entry_id, "gold": 1, "found": at(*found), "hit": at(*(count >= 1 for count in found)),
            "period": None, "results": results(labels), "primary_filing_hit": at(*primary)}


# What each list is worth: p4 is the second of the vector list, the fourth of the fused one
# and in no keyword list; p1 is the first keyword, the fourth vector, the second fused.
KEYWORD_ROWS = [row("G4", (0, 0, 0), (False, False, False), KEYWORD_LIST),
                row("G1", (1, 1, 1), (True, True, True), KEYWORD_LIST)]
VECTOR_ROWS = [row("G4", (0, 1, 1), (False, True, True), VECTOR_LIST),
               row("G1", (0, 0, 1), (False, False, True), VECTOR_LIST)]
HYBRID_ROWS = [row("G4", (0, 0, 1), (False, False, True), FUSED_LIST),
               row("G1", (0, 1, 1), (False, True, True), FUSED_LIST)]


class FixtureTests(IndexCase):
    def test_the_stores_of_this_file_are_ranked_as_their_author_wrote(self):
        """DELIBERATE PIN: passes before SC14. The two lists every real-search test below
        rests on, checked without the new modes."""
        path, out = self.store_and_index()
        db, _ = self.opened(path, out)
        self.assert_lists(db)
        # Less the name word "hyb" the lists are the same: no passage holds it, and the
        # context line of every passage does.
        self.assertEqual(self.vector_list(db, DIMS, HYB_DROPPED, "HYB"), [PID[label] for label in VECTOR_LIST])
        found = search.search_text(db, "copper nickel", ["HYB"], None, k=10, mode="any")
        self.assertEqual([item["passage_id"] for item in found], [PID[label] for label in KEYWORD_LIST])
        path, out = self.store_and_index(REP_FILINGS, REP_COMPANIES, name="rep")
        db, _ = self.opened(path, out)
        # Less the name word "rep", in both lists: the five copies (all equal to the
        # keywords, in accession order; equal rows to the vectors, in id order), then the
        # near copy, U, V, W.
        rest = [REP_NEAR, REP_UP, REP_VP, REP_WP]
        self.assertEqual(self.vector_list(db, DIMS, REP_QUESTION, "REP"), [*sorted(REP_COPIES), *rest])
        self.assertEqual(self.vector_list(db, DIMS, REP_DROPPED, "REP"), [*sorted(REP_COPIES), *rest])
        keywords = [word for word in use("keywords")(REP_QUESTION) if word != "rep"]
        self.assertEqual(keywords, ["hold", *METALS])
        found = search.search_text(db, " ".join(keywords), ["REP"], None, k=10, mode="any")
        self.assertEqual([item["passage_id"] for item in found], [*REP_COPIES, *rest])
        self.assertEqual(search.name_words(db, ["REP"]), {"repeat", "metals", "repeatmetals", "rep"})


# --- SC14: score_gold ----------------------------------------------------------------------

PERIOD_QUESTION = "What does HYB say about its copper and nickel in the first quarter of 2024?"


class ScoreGoldIndexTests(IndexCase):
    """SC14: score_gold(…, options, index, embedder)."""

    def setUp(self):
        super().setUp()
        self.path, self.out = self.store_and_index()
        self.db, self.index = self.opened(self.path, self.out)
        self.embedder = Recorder(self.fake())

    def test_a_vector_or_hybrid_variant_reaches_the_search_with_the_index_the_embedder_and_the_question(self):
        gold = entry("G1", PERIOD_QUESTION, (ACC["p1"], 0, 0, 10))
        self.assertEqual(search.read_period(PERIOD_QUESTION), "2024-Q1")
        for name in VECTOR_VARIANTS:
            options = EXPECTED_VARIANTS[name]
            with self.subTest(variant=name):
                fake = self.replaced_search(lambda call: [PID["p1"]])
                given = dict(options)
                made = use("score_gold")(self.db, gold, ks=(2, 7, 3), aliases={}, options=given,
                                         index=self.index, embedder=self.embedder)
                self.assertEqual(given, options, "the options were changed")
                self.assertEqual(set(made), OPTION_ROW_KEYS)
                self.assertEqual(len(fake.calls), 1)
                call = fake.calls[0]
                self.assertIs(call["index"], self.index)
                self.assertIs(call["embedder"], self.embedder)
                # B9: the vector text is the whole question; the keyword query its keywords.
                self.assertEqual(call["vector_query"], PERIOD_QUESTION)
                self.assertEqual(call["query"], "hyb copper nickel first")
                self.assertEqual(list(call["tickers"]), ["HYB"])
                self.assertIsNone(call["forms"])
                self.assertEqual(call["k"], 7)
                self.assertEqual(call["mode"], options["mode"])
                self.assertIs(call["drop_names"], options.get("drop_names", False))
                self.assertEqual(call["collapse"], options.get("collapse", "none"))
                self.assertEqual(call["period"], "2024-Q1" if options.get("period") else None)
                self.assertEqual({key: call[key] for key in UNNAMED_DEFAULTS}, UNNAMED_DEFAULTS)
        self.assertEqual(self.embedder.calls, [], "score_gold itself asks the embedder nothing")

    def test_the_vector_text_is_the_question_as_it_stands(self):
        # Not its keywords, not lower-cased, with its digits, stop words and spacing.
        gold_at = (ACC["p1"], 0, 0, 10)
        for question in ("What  does HYB say,\n about its COPPER (and nickel) in 2024?",
                         "  the of and  ", "HYB"):
            for mode in ("vector", "hybrid"):
                with self.subTest(question=question, mode=mode):
                    fake = self.replaced_search()
                    use("score_gold")(self.db, entry("G1", question, gold_at), ks=(1,), aliases={},
                                      options={"mode": mode, "drop_names": True},
                                      index=self.index, embedder=self.embedder)
                    self.assertEqual(fake.calls[0]["vector_query"], question)
                    self.assertEqual(fake.calls[0]["query"], " ".join(use("keywords")(question)))

    def test_index_and_embedder_are_the_sixth_and_seventh_arguments(self):
        fake = self.replaced_search()
        use("score_gold")(self.db, G1, (1, 2), {}, {"mode": "hybrid"}, self.index, self.embedder)
        self.assertIs(fake.calls[0]["index"], self.index)
        self.assertIs(fake.calls[0]["embedder"], self.embedder)
        parameters = inspect.signature(use("score_gold")).parameters
        self.assertEqual(list(parameters)[:7], ["db", "entry", "ks", "aliases", "options", "index", "embedder"])
        for name in ("options", "index", "embedder"):
            self.assertIsNone(parameters[name].default, name)

    def test_without_an_index_the_mode_is_refused_whatever_the_embedder(self):
        """SC14: still `variant needs an index`, before the entry is looked at and before
        any search (F30)."""
        fake = self.replaced_search(lambda call: [PID["p1"]])
        entries = {"plain": G1, "no gold interval": entry("G9", QUESTION),
                   "unreadable": Untouchable(G1)}
        for name in VECTOR_VARIANTS:
            for kind, gold in entries.items():
                for given in ({"embedder": self.embedder}, {"index": None, "embedder": self.embedder},
                              {"index": None}):
                    with self.subTest(variant=name, entry=kind, given=sorted(given)):
                        with self.assertRaises(ValueError) as caught:
                            use("score_gold")(self.db, gold, ks=(1, 2), aliases={},
                                              options=dict(EXPECTED_VARIANTS[name]), **given)
                        self.assertEqual(str(caught.exception), "variant needs an index")
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.embedder.calls, [])

    def test_with_an_index_and_no_embedder_the_mode_is_refused(self):
        """F106.5. Nothing is searched. With neither, the index is what is missed."""
        fake = self.replaced_search(lambda call: [PID["p1"]])
        for name in VECTOR_VARIANTS:
            for given in ({"index": self.index}, {"index": self.index, "embedder": None}):
                with self.subTest(variant=name, given=sorted(given)):
                    with self.assertRaises(ValueError) as caught:
                        use("score_gold")(self.db, G1, ks=(1, 2), aliases={},
                                          options=dict(EXPECTED_VARIANTS[name]), **given)
                    self.assertEqual(str(caught.exception), "an index needs an embedder")
            with self.assertRaises(ValueError) as caught:
                use("score_gold")(self.db, G1, ks=(1, 2), aliases={}, options=dict(EXPECTED_VARIANTS[name]))
            self.assertEqual(str(caught.exception), "variant needs an index")
        # An unknown option is still the first refusal (F63).
        with self.assertRaises(ValueError) as caught:
            use("score_gold")(self.db, G1, ks=(1, 2), aliases={}, options={"mode": "vector", "zeta": 1},
                              index=self.index)
        self.assertEqual(str(caught.exception), "unknown option: zeta")
        self.assertEqual(fake.calls, [])
        # A keyword mode needs neither.
        made = use("score_gold")(self.db, G1, ks=(1, 2), aliases={}, options={}, index=self.index)
        self.assertEqual(set(made), OPTION_ROW_KEYS)
        self.assertEqual(len(fake.calls), 1)

    def test_a_keyword_mode_is_not_handed_the_index_or_the_embedder(self):
        """F106.4: `score_gold` passes them only for a vector or hybrid mode."""
        for options in (None, {}, {"mode": "all"}, {"mode": "any"}, EXPECTED_VARIANTS["keyword+"]):
            with self.subTest(options=options):
                fake = self.replaced_search()
                use("score_gold")(self.db, G1, ks=(1, 2), aliases={},
                                  options=None if options is None else dict(options),
                                  index=self.index, embedder=self.embedder)
                self.assertEqual(len(fake.calls), 1)
                call = fake.calls[0]
                self.assertIsNone(call["index"])
                self.assertIsNone(call["embedder"])
                self.assertIsNone(call["vector_query"])
                self.assertEqual(call["rrf_k"], 10)

    def test_an_unknown_option_is_still_refused_first(self):
        # F63, with an index and an embedder given.
        fake = self.replaced_search()
        for options, key in (({"mode": "vector", "zeta": 1}, "zeta"),
                             ({"mode": "hybrid", "rrf_k": 60, "depth": 7}, "depth"),
                             ({"index": 1}, "index"), ({"mode": "vector", "vector_query": "x"}, "vector_query")):
            for gold in (G1, Untouchable(G1)):
                with self.subTest(options=options):
                    with self.assertRaises(ValueError) as caught:
                        use("score_gold")(self.db, gold, ks=(1, 2), aliases={}, options=dict(options),
                                          index=self.index, embedder=self.embedder)
                    self.assertEqual(str(caught.exception), f"unknown option: {key}")
        self.assertEqual(fake.calls, [])

    def test_a_vector_row_and_a_hybrid_row_with_the_real_search(self):
        self.assert_lists(self.db)
        score_gold = use("score_gold")
        for mode, rows in (("vector", VECTOR_ROWS), ("hybrid", HYBRID_ROWS)):
            for gold, expected in zip((G4, G1), rows):
                with self.subTest(mode=mode, entry=gold["id"]):
                    before = len(self.embedder.calls)
                    made = score_gold(self.db, gold, ks=(1, 3, 5), aliases={}, options={"mode": mode},
                                      index=self.index, embedder=self.embedder)
                    assert_matches(self, made, expected)
                    # F90: one request for the search, of the whole question.
                    self.assertEqual(self.embedder.calls[before:], [([QUESTION], "query")])
                    json.dumps(made)
        # The default ks.
        made = score_gold(self.db, G4, aliases={}, options={"mode": "vector"}, index=self.index,
                          embedder=self.embedder)
        assert_matches(self, made["found"], {"5": 1, "10": 1})
        self.assertEqual(made["results"], results(VECTOR_LIST))

    def test_the_plus_variants_drop_the_name_from_the_text_embedded(self):
        # HYB has no company row: its name words are the ticker's, "hyb". The keyword
        # query loses it too; the lists stay the same, since no passage holds the word and
        # every context line does.
        self.assert_lists(self.db)
        dropped = HYB_DROPPED
        for name, labels in (("vector+", VECTOR_LIST), ("hybrid+", FUSED_LIST), ("hybrid+near", FUSED_LIST)):
            with self.subTest(variant=name):
                before = len(self.embedder.calls)
                made = use("score_gold")(self.db, G4, ks=(1, 3, 5), aliases={},
                                         options=dict(EXPECTED_VARIANTS[name]),
                                         index=self.index, embedder=self.embedder)
                self.assertEqual(self.embedder.calls[before:], [([dropped], "query")])
                self.assertEqual(made["results"], results(labels))

    def test_a_keyword_variant_scores_the_same_with_an_index_and_asks_the_embedder_nothing(self):
        score_gold = use("score_gold")
        for options in (None, {}, {"mode": "all"}, EXPECTED_VARIANTS["keyword+"],
                        {"collapse": "near", "drop_names": True, "period": True}):
            for gold in (G4, G1):
                with self.subTest(options=options, entry=gold["id"]):
                    given = None if options is None else dict(options)
                    plain = score_gold(self.db, gold, ks=(1, 3, 5), aliases={}, options=given)
                    made = score_gold(self.db, gold, ks=(1, 3, 5), aliases={}, options=given,
                                      index=self.index, embedder=self.embedder)
                    assert_matches(self, made, plain)
                    self.assertEqual(set(made), GOLD_ROW_KEYS if options is None else OPTION_ROW_KEYS)
        self.assertEqual(self.embedder.calls, [])
        assert_matches(self, score_gold(self.db, G1, ks=(1, 3, 5), aliases={}, options={},
                                        index=self.index, embedder=self.embedder), KEYWORD_ROWS[1])

    def test_an_embedder_that_is_not_the_index_s_is_refused_by_the_search(self):
        # SE16's refusal reaches the scorer's caller: no row is returned.
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                with self.assertRaises(self.index_module.IndexMismatch) as caught:
                    use("score_gold")(self.db, G1, ks=(1, 3), aliases={}, options={"mode": mode},
                                      index=self.index, embedder=self.fake(128))
                self.assertEqual(caught.exception.reason, "embedder")


# --- SC14: run -----------------------------------------------------------------------------

class RunIndexTests(IndexCase):
    """SC14: run(…, variants, index_path, embedder)."""

    def setUp(self):
        super().setUp()
        self.path, self.out = self.store_and_index()
        self.gold = self.gold_file([G4, G1])

    def run_real(self, variants, embedder=None, **options):
        options.setdefault("ks", (1, 3, 5))
        options.setdefault("gold_path", self.gold)
        return use("run")(self.path, self.questions, variants=variants, index_path=self.out,
                          embedder=self.fake() if embedder is None else embedder, **options)

    def test_keyword_vector_and_hybrid_variants_are_scored_side_by_side(self):
        db, _ = self.opened(self.path, self.out)
        self.assert_lists(db)
        result = self.run_real(["keyword", "vector", "hybrid"])
        self.assertEqual(set(result), RESULT_KEYS | {"variants"} | INDEX_KEYS)
        self.assertEqual(list(result["variants"]), ["keyword", "vector", "hybrid"])
        for name, rows in (("keyword", KEYWORD_ROWS), ("vector", VECTOR_ROWS), ("hybrid", HYBRID_ROWS)):
            with self.subTest(variant=name):
                variant = result["variants"][name]
                self.assertEqual(set(variant), VARIANT_KEYS)
                assert_matches(self, variant["options"], EXPECTED_VARIANTS[name])
                self.assertIsNot(variant["options"], use("VARIANTS")[name])
                assert_matches(self, variant["gold"]["rows"], rows)
                self.assertEqual(variant["period"], {})
        # G4 is the paraphrase entry and G1 the lexical one; one passage behind each.
        keyword, vector, hybrid = (result["variants"][name] for name in ("keyword", "vector", "hybrid"))
        assert_matches(self, keyword["gold"]["by_style"], {
            "paraphrase": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1), gold_measure(0, 1, 1)),
            "lexical": at(gold_measure(1, 1, 1), gold_measure(1, 1, 1), gold_measure(1, 1, 1))})
        assert_matches(self, vector["gold"]["by_style"], {
            "paraphrase": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "lexical": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1), gold_measure(1, 1, 1))})
        assert_matches(self, hybrid["gold"]["by_style"], {
            "paraphrase": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1), gold_measure(1, 1, 1)),
            "lexical": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1), gold_measure(1, 1, 1))})
        assert_matches(self, keyword["gold"]["entries"],
                       at(gold_measure(1, 2, 2), gold_measure(1, 2, 2), gold_measure(1, 2, 2)))
        assert_matches(self, vector["gold"]["entries"],
                       at(gold_measure(0, 2, 2), gold_measure(1, 2, 2), gold_measure(2, 2, 2)))
        assert_matches(self, hybrid["gold"]["entries"],
                       at(gold_measure(0, 2, 2), gold_measure(1, 2, 2), gold_measure(2, 2, 2)))
        assert_matches(self, vector["gold"]["by_topic"], {
            "say": at(gold_measure(0, 1, 1), gold_measure(1, 1, 1), gold_measure(1, 1, 1)),
            "metals": at(gold_measure(0, 1, 1), gold_measure(0, 1, 1), gold_measure(1, 1, 1))})
        # The one paraphrase list: three, five and five passages, no text twice.
        for variant, distinct in ((keyword, 3.0), (vector, 5.0), (hybrid, 5.0)):
            assert_matches(self, variant["repetition"], {
                "style": "paraphrase", "k": 5, "lists": 1, "with_repeat": 0, "with_near": 0,
                "mean_distinct": distinct})
        # The gold of today is beside them, unchanged: the keyword variant's measures.
        for key in ("entries", "by_style", "by_topic"):
            assert_matches(self, result["gold"][key], keyword["gold"][key], key)
        for made in result["gold"]["rows"]:
            self.assertEqual(set(made), GOLD_ROW_KEYS)
        self.assertEqual(result["mode"], "any")
        json.dumps(result)

    def test_the_embedder_is_asked_once_for_each_vector_or_hybrid_search(self):
        # Two entries, three variants that embed: six requests, each the whole question.
        # The keyword variants, the gold of today and the questions ask nothing.
        embedder = Recorder(self.fake())
        result = self.run_real(["keyword", "vector", "keyword+", "hybrid", "vector+"], embedder=embedder)
        dropped = HYB_DROPPED
        self.assertEqual({kind for _, kind in embedder.calls}, {"query"})
        self.assertEqual(Counter(tuple(texts) for texts, _ in embedder.calls),
                         Counter({(QUESTION,): 4, (dropped,): 2}))
        self.assertEqual(result["embedder"], embedder.name)
        # F27 with an index: a name given twice is scored, and paid for, once.
        embedder = Recorder(self.fake())
        result = self.run_real(["vector", "hybrid", "vector", "vector"], embedder=embedder)
        self.assertEqual(list(result["variants"]), ["vector", "hybrid"])
        self.assertEqual(embedder.calls, [([QUESTION], "query")] * 4)

    def test_the_result_names_the_index_and_the_embedder_it_was_scored_with(self):
        result = self.run_real(["vector"])
        self.assertEqual(set(result), RESULT_KEYS | {"variants"} | INDEX_KEYS)
        self.assertIs(type(result["index_sha256"]), str)
        self.assertEqual(result["index_sha256"], sha256_file(self.out))
        self.assertEqual(result["index_sha256"], self.index_module.fingerprint(self.out))
        self.assertNotEqual(result["index_sha256"], result["store_sha256"])
        self.assertEqual(result["store_sha256"], sha256_file(self.path))
        self.assertIs(type(result["embedder"]), str)
        self.assertEqual(result["embedder"], f"fake-{DIMS}")
        # The same store with another model's index: both names follow.
        other = self.folder / "other.index"
        self.index_module.build(self.path, other, self.fake(512))
        again = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5),
                           variants=["vector"], index_path=other, embedder=self.fake(512))
        self.assertEqual(again["index_sha256"], sha256_file(other))
        self.assertNotEqual(again["index_sha256"], result["index_sha256"])
        self.assertEqual(again["embedder"], "fake-512")
        self.assertEqual(json.loads(json.dumps(again))["embedder"], "fake-512")

    def test_the_two_keys_are_there_whenever_an_index_path_is_given(self):
        # With keyword variants only, and with no variant at all.
        plain = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5))
        self.assertEqual(set(plain), RESULT_KEYS)
        for variants in (None, [], ["keyword"]):
            with self.subTest(variants=variants):
                result = self.run_real(variants)
                expected = RESULT_KEYS | INDEX_KEYS | ({"variants"} if variants else set())
                self.assertEqual(set(result), expected)
                self.assertEqual(result["index_sha256"], sha256_file(self.out))
                self.assertEqual(result["embedder"], f"fake-{DIMS}")
                # Everything else is the run without an index.
                assert_matches(self, {key: result[key] for key in RESULT_KEYS}, plain)
        without_gold = use("run")(self.path, self.questions, index_path=self.out, embedder=self.fake())
        self.assertEqual(set(without_gold), RESULT_KEYS | INDEX_KEYS)

    def test_without_an_index_path_the_result_has_the_keys_of_today(self):
        """DELIBERATE PIN: passes before SC14. No `index_sha256` and no `embedder`."""
        result = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5))
        self.assertEqual(set(result), RESULT_KEYS)
        result = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5),
                            variants=["keyword", "keyword+"])
        self.assertEqual(set(result), RESULT_KEYS | {"variants"})
        assert_matches(self, result["variants"]["keyword"]["gold"]["rows"], KEYWORD_ROWS)

    def test_an_embedder_without_an_index_path_changes_nothing(self):
        plain = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5),
                           variants=["keyword"])
        embedder = Recorder(self.fake())
        for given in ({"embedder": embedder}, {"embedder": embedder, "index_path": None},
                      {"index_path": None, "embedder": None}):
            with self.subTest(given=sorted(given)):
                result = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5),
                                    variants=["keyword"], **given)
                self.assertEqual(set(result), RESULT_KEYS | {"variants"})
                assert_matches(self, result, plain)
        self.assertEqual(embedder.calls, [])

    def test_keyword_variants_and_the_gold_of_today_are_the_same_with_an_index(self):
        names = ["keyword", "keyword+"]
        plain = use("run")(self.path, self.questions, gold_path=self.gold, ks=(1, 3, 5), variants=names)
        embedder = Recorder(self.fake())
        result = self.run_real(names, embedder=embedder)
        assert_matches(self, {key: value for key, value in result.items() if key not in INDEX_KEYS}, plain)
        self.assertEqual(embedder.calls, [])

    def test_an_index_needs_an_embedder(self):
        self.replaced_search()
        for variants in (None, ["keyword"], ["vector"], ["keyword", "hybrid+near"]):
            for given in ({}, {"embedder": None}):
                with self.subTest(variants=variants, given=sorted(given)):
                    with self.assertRaises(ValueError) as caught:
                        use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                                   index_path=self.out, **given)
                    self.assertEqual(str(caught.exception), "an index needs an embedder")

    def test_a_vector_or_hybrid_variant_without_an_index_path_is_refused_by_name(self):
        """F64, F76: `variant <name> needs an index`, whatever the embedder, before any
        file is read and before anything is scored."""
        fake = self.replaced_search()
        embedder = Recorder(self.fake())
        absent = self.folder / "absent"
        for name in VECTOR_VARIANTS:
            for variants in ([name], ["keyword", name], ["keyword+", name, "keyword"]):
                for given in ({"embedder": embedder}, {"embedder": embedder, "index_path": None}):
                    with self.subTest(variants=variants, given=sorted(given)):
                        with self.assertRaises(ValueError) as caught:
                            use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                                       **given)
                        self.assertEqual(str(caught.exception), f"variant {name} needs an index")
                        # No file named here exists: reading one would raise something else.
                        with self.assertRaises(ValueError) as caught:
                            use("run")(absent / "store.sqlite", absent / "questions.json",
                                       gold_path=absent / "gold.json", variants=variants, **given)
                        self.assertEqual(str(caught.exception), f"variant {name} needs an index")
        self.assertEqual(fake.calls, [])
        self.assertEqual(embedder.calls, [])
        # The first of several, in the order given.
        with self.assertRaises(ValueError) as caught:
            use("run")(self.path, self.questions, gold_path=self.gold, embedder=embedder,
                       variants=["hybrid+", "vector", "hybrid"])
        self.assertEqual(str(caught.exception), "variant hybrid+ needs an index")
        # An unknown name and a missing gold file are still reported first (F76).
        with self.assertRaises(ValueError) as caught:
            use("run")(self.path, self.questions, gold_path=self.gold, variants=["vector", "nope"])
        self.assertEqual(str(caught.exception), "unknown variant: nope")
        with self.assertRaises(ValueError) as caught:
            use("run")(self.path, self.questions, variants=["vector"])
        self.assertEqual(str(caught.exception), "variants need a gold file")

    def test_the_four_refusals_come_in_order_before_any_file_is_read(self):
        """F106.6: unknown variant, missing gold file, a vector or hybrid variant with no
        index path, an index path with no embedder. No file named here exists."""
        absent = self.folder / "absent"
        store_path, questions, gold, index = (absent / name for name in
                                              ("store.sqlite", "questions.json", "gold.json", "x.index"))
        embedder = self.fake()
        cases = [
            # everything wrong at once: the unknown name
            ({"variants": ["vector", "nope"], "index_path": None}, "unknown variant: nope"),
            ({"variants": ["nope"], "index_path": index}, "unknown variant: nope"),
            # then the gold file
            ({"variants": ["vector"]}, "variants need a gold file"),
            ({"variants": ["vector"], "index_path": index}, "variants need a gold file"),
            ({"variants": ["keyword"], "index_path": index}, "variants need a gold file"),
            # then the variant's need of an index
            ({"variants": ["keyword", "hybrid"], "gold_path": gold}, "variant hybrid needs an index"),
            ({"variants": ["vector+"], "gold_path": gold, "embedder": embedder}, "variant vector+ needs an index"),
            # then the index's need of an embedder
            ({"variants": ["vector"], "gold_path": gold, "index_path": index}, "an index needs an embedder"),
            ({"variants": ["keyword"], "gold_path": gold, "index_path": index}, "an index needs an embedder"),
            ({"index_path": index}, "an index needs an embedder"),
            ({"index_path": index, "gold_path": gold, "embedder": None}, "an index needs an embedder"),
        ]
        for given, message in cases:
            with self.subTest(given={key: str(value) for key, value in given.items()}):
                with self.assertRaises(ValueError) as caught:
                    use("run")(store_path, questions, **given)
                self.assertEqual(str(caught.exception), message)
        # With all four satisfied the first file is missed.
        with self.assertRaises(OSError):
            use("run")(store_path, questions, gold_path=gold, variants=["vector"], index_path=index,
                       embedder=embedder)

    def test_the_index_is_opened_before_anything_is_scored_also_in_a_keyword_only_run(self):
        """F106.6: against the store's fingerprint and the embedder's name. A refused index
        means nothing was searched, and a result never names an embedder the index was not
        built with."""
        fake = self.replaced_search()
        _, other_index = self.store_and_index(REP_FILINGS, REP_COMPANIES, name="rep")
        junk = self.folder / "junk.index"
        junk.write_bytes(b"not an index at all\n")
        renamed = Recorder(self.fake())
        renamed.name = "text-embedding-3-small"
        refused = {"another store": (other_index, self.fake(), "store_changed"),
                   "no index": (junk, self.fake(), "not_an_index"),
                   "another model": (self.out, self.fake(128), "embedder"),
                   "another name": (self.out, renamed, "embedder")}
        questions = write_json(self.folder / "scored.json", [
            {"id": "Q001", "category": "risk", "period": "latest", "companies": ["HYB"],
             "question": "What copper risks does HYB flag?"}])
        for variants in (None, ["keyword"], ["keyword", "keyword+"], ["vector"], ["keyword", "hybrid"]):
            for name, (out, embedder, reason) in refused.items():
                with self.subTest(variants=variants, index=name):
                    with self.assertRaises(self.index_module.IndexMismatch) as caught:
                        use("run")(self.path, questions, gold_path=self.gold, variants=variants,
                                   index_path=out, embedder=embedder)
                    self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(FileNotFoundError):
            use("run")(self.path, questions, gold_path=self.gold, variants=["keyword"],
                       index_path=self.folder / "absent.index", embedder=self.fake())
        self.assertEqual(fake.calls, [], "something was scored before the index was opened")
        self.assertEqual(renamed.calls, [])
        # The same run with the index's own embedder scores the question and the gold.
        result = use("run")(self.path, questions, gold_path=self.gold, variants=["keyword"],
                            index_path=self.out, embedder=self.fake())
        self.assertEqual(result["embedder"], f"fake-{DIMS}")
        self.assertTrue(fake.calls)

    def test_run_closes_the_index(self):
        """F106.6. `close` is counted on the class of IX2; the index is open while the
        searches are made and closed once when the result is returned."""
        closed = []
        original = self.index_module.Index.close

        def close(index):
            closed.append(index)
            return original(index)

        patcher = mock.patch.object(self.index_module.Index, "close", close)
        patcher.start()
        self.addCleanup(patcher.stop)
        during = []
        fake = self.replaced_search(lambda call: during.append(len(closed)) or [])
        for variants in (["vector", "keyword", "hybrid"], ["keyword"], None):
            with self.subTest(variants=variants):
                del closed[:], during[:], fake.calls[:]
                use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                           index_path=self.out, embedder=self.fake())
                self.assertEqual(len(closed), 1)
                self.assertEqual(during, [0] * len(fake.calls))
                self.assertTrue(fake.calls)
                handed = [call["index"] for call in fake.calls if call["index"] is not None]
                for index in handed:
                    self.assertIs(index, closed[0])
        # Without an index path there is nothing to close.
        del closed[:]
        use("run")(self.path, self.questions, gold_path=self.gold, variants=["keyword"])
        self.assertEqual(closed, [])

    def test_run_closes_the_index_when_the_scoring_raises(self):
        """F109.1: closed once whether the scoring returns or raises, and the error is
        passed on unchanged. The replaced search raises at its first, second or fifth
        call: in the gold of today, in a keyword variant, in a vector variant."""
        closed = []
        original = self.index_module.Index.close

        def close(index):
            closed.append(index)
            return original(index)

        patcher = mock.patch.object(self.index_module.Index, "close", close)
        patcher.start()
        self.addCleanup(patcher.stop)

        class Boom(Exception):
            pass

        for variants in (["keyword", "vector"], ["keyword"], None):
            for fail_at in (1, 2, 5):
                with self.subTest(variants=variants, fail_at=fail_at):
                    error = Boom(f"search {fail_at} failed")
                    state = {"calls": 0}

                    def answer(call, error=error, fail_at=fail_at, state=state):
                        state["calls"] += 1
                        self.assertEqual(closed, [], "the index was closed while searches were being made")
                        if state["calls"] == fail_at:
                            raise error
                        return []

                    self.replaced_search(answer)
                    del closed[:]
                    # Two entries: two searches for the gold of today and two for each variant.
                    expected = 2 + 2 * len(variants or ())
                    if fail_at > expected:
                        use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                                   index_path=self.out, embedder=self.fake())
                    else:
                        with self.assertRaises(Boom) as caught:
                            use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                                       index_path=self.out, embedder=self.fake())
                        self.assertIs(caught.exception, error)
                        self.assertEqual(state["calls"], fail_at)
                    self.assertEqual(len(closed), 1)

    def test_with_an_index_path_no_variant_is_refused_for_want_of_an_index(self):
        self.replaced_search()
        result = self.run_real(list(VECTOR_VARIANTS))
        self.assertEqual(list(result["variants"]), list(VECTOR_VARIANTS))
        for name, variant in result["variants"].items():
            assert_matches(self, variant["options"], EXPECTED_VARIANTS[name], name)

    def test_each_vector_or_hybrid_search_is_made_with_the_run_s_index_and_embedder(self):
        fake = self.replaced_search(lambda call: [PID["p5"], PID["p3"]])
        embedder = Recorder(self.fake())
        other = entry("G7", PERIOD_QUESTION, (ACC["p3"], 0, 0, 10), style="lexical")
        gold = self.gold_file([G4, other], "two.json")
        names = ["keyword", *VECTOR_VARIANTS]
        result = self.run_real(names, embedder=embedder, gold_path=gold, ks=(2, 4))
        self.assertEqual(list(result["variants"]), names)
        for call in fake.calls:
            if call["mode"] not in ("vector", "hybrid"):       # F106.4
                self.assertEqual((call["index"], call["embedder"], call["vector_query"]), (None, None, None))
        vector_calls = [call for call in fake.calls if call["mode"] in ("vector", "hybrid")]
        # Five variants, two entries each.
        self.assertEqual(len(vector_calls), 10)
        self.assertEqual(len(fake.calls), 2 + 2 + 10)       # the gold of today, "keyword", these
        seen = []
        for call in vector_calls:
            self.assertIs(call["embedder"], embedder)
            index = call["index"]
            self.assertIsNotNone(index)
            # The index of the path given, opened against the store that is scored.
            self.assertEqual(index.sha256, sha256_file(self.out))
            self.assertEqual(index.store_sha256, sha256_file(self.path))
            self.assertEqual((index.embedder, index.dims), (f"fake-{DIMS}", DIMS))
            self.assertEqual(call["k"], 4)
            self.assertEqual(list(call["tickers"]), ["HYB"])
            self.assertEqual({key: call[key] for key in UNNAMED_DEFAULTS}, UNNAMED_DEFAULTS)
            seen.append((call["mode"], call["collapse"], call["drop_names"], call["vector_query"],
                         call["query"], call["period"]))
        expected = []
        for name in VECTOR_VARIANTS:
            options = EXPECTED_VARIANTS[name]
            for question, keywords, period in ((QUESTION, QUESTION_KEYWORDS, None),
                                               (PERIOD_QUESTION, "hyb copper nickel first", "2024-Q1")):
                expected.append((options["mode"], options.get("collapse", "none"),
                                 options.get("drop_names", False), question, keywords,
                                 period if options.get("period") else None))
        self.assertEqual(sorted(seen, key=repr), sorted(expected, key=repr))
        self.assertEqual(result["index_sha256"], sha256_file(self.out))
        self.assertEqual(embedder.calls, [], "the replaced search embeds nothing, and run nothing itself")
        # B9: each variant's row carries the period read from the question, whatever its
        # options, and the period measures are over the entry that names one. The replaced
        # search answers p5 then p3; G7's gold is in p3: second.
        for name in names:
            with self.subTest(variant=name):
                variant = result["variants"][name]
                self.assertEqual([made["period"] for made in variant["gold"]["rows"]], [None, "2024-Q1"])
                assert_matches(self, variant["gold"]["rows"][1]["found"], {"2": 1, "4": 1})
                assert_matches(self, variant["period"], {"lexical": {
                    "of": 1, "gold": {"2": measure(1, 1), "4": measure(1, 1)},
                    "primary_filing": {"2": measure(1, 1), "4": measure(1, 1)}}})

    def test_an_index_of_another_store_is_refused(self):
        """B6, the tie: the index is opened against the fingerprint of the store that is
        scored. Nothing is returned."""
        _, other_index = self.store_and_index(REP_FILINGS, REP_COMPANIES, name="rep")
        # A store with one passage more, and so another fingerprint, is another store.
        grown = write_store(self.folder / "grown.sqlite", [
            *HYB_FILINGS, filing("0000000031-26-000009", "HYB", "10-K", "2026-02-11", ["One more passage here."])])
        # A store with the same passages, ids and count, and one letter of one text changed.
        reworded = list(HYB_FILINGS)
        reworded[4] = filing(ACC["p5"], "HYB", "10-K", "2026-02-11", [P_TEXTS["p5"].replace("padp58", "padp59")])
        rewritten = write_store(self.folder / "rewritten.sqlite", reworded)
        with closing(sqlite3.connect(rewritten)) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT passage_id FROM passage ORDER BY 1")],
                             sorted(PID.values()))
        for variants in (["vector"], ["hybrid"], ["keyword"], None):
            for name, (path, out) in {"another company's": (self.path, other_index),
                                      "this store's, for a store since changed": (grown, self.out),
                                      "this store's, for a store reworded": (rewritten, self.out)}.items():
                with self.subTest(variants=variants, index=name):
                    with self.assertRaises(self.index_module.IndexMismatch) as caught:
                        use("run")(path, self.questions, gold_path=self.gold, variants=variants,
                                   index_path=out, embedder=self.fake())
                    self.assertEqual(caught.exception.reason, "store_changed")

    def test_an_unfinished_index_or_a_file_that_is_no_index_is_refused(self):
        unfinished = self.folder / "unfinished.index"
        with self.assertRaises(RuntimeError):
            self.index_module.build(self.path, unfinished, Stopping(self.fake()), batch=2)
        self.assertTrue(unfinished.exists(), "the interrupted build left its file (F95)")
        junk = self.folder / "junk.index"
        junk.write_bytes(b"not an index at all\n")
        empty = self.folder / "empty.index"
        empty.write_bytes(b"")
        for variants in (["vector"], ["hybrid+"], ["keyword"], None):
            for out in (unfinished, junk, empty, self.path):
                with self.subTest(variants=variants, index=out.name):
                    with self.assertRaises(self.index_module.IndexMismatch) as caught:
                        use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                                   index_path=out, embedder=self.fake())
                    self.assertEqual(caught.exception.reason, "not_an_index")

    def test_a_missing_index_file_is_file_not_found(self):
        for variants in (["vector"], None):
            with self.subTest(variants=variants):
                with self.assertRaises(FileNotFoundError):
                    use("run")(self.path, self.questions, gold_path=self.gold, variants=variants,
                               index_path=self.folder / "absent.index", embedder=self.fake())

    def test_an_embedder_that_is_not_the_index_s_is_refused(self):
        fake = self.embed_module.FakeEmbedder
        renamed = Recorder(fake(DIMS))
        renamed.name = "text-embedding-3-small"
        resized = Recorder(fake(128))
        resized.name = f"fake-{DIMS}"
        for name, embedder in {"another model": fake(128), "another name": renamed}.items():
            for variants in (["vector"], ["hybrid"], ["keyword", "vector+"], ["hybrid+near"]):
                with self.subTest(embedder=name, variants=variants):
                    with self.assertRaises(self.index_module.IndexMismatch) as caught:
                        self.run_real(variants, embedder=embedder)
                    self.assertEqual(caught.exception.reason, "embedder")
        # The index's name with another size: the search refuses it (SE16).
        with self.assertRaises(self.index_module.IndexMismatch) as caught:
            self.run_real(["vector"], embedder=resized)
        self.assertEqual(caught.exception.reason, "embedder")

    def test_another_store_is_reported_before_another_embedder(self):
        _, other_index = self.store_and_index(REP_FILINGS, REP_COMPANIES, name="rep", dims=128)
        with self.assertRaises(self.index_module.IndexMismatch) as caught:
            use("run")(self.path, self.questions, gold_path=self.gold, variants=["vector"],
                       index_path=other_index, embedder=self.fake())
        self.assertEqual(caught.exception.reason, "store_changed")

    def test_variants_index_path_and_embedder_are_the_seventh_to_ninth_arguments(self):
        result = use("run")(self.path, self.questions, None, self.gold, None, (1, 3, 5), ["hybrid"],
                            self.out, self.fake())
        assert_matches(self, result["variants"]["hybrid"]["gold"]["rows"], HYBRID_ROWS)
        self.assertEqual(result["index_sha256"], sha256_file(self.out))
        parameters = inspect.signature(use("run")).parameters
        self.assertEqual(list(parameters)[:9], ["store_path", "questions_path", "cases_path", "gold_path",
                                                "aliases_path", "ks", "variants", "index_path", "embedder"])
        for name in ("variants", "index_path", "embedder"):
            self.assertIsNone(parameters[name].default, name)


class RunRepeatsTests(IndexCase):
    """SC14 with SC12 and SC13: the repetition measure sees what collapsing does to a
    vector list and to a fused one."""

    def test_a_repeated_paragraph_fills_the_plain_lists_and_not_the_collapsed_ones(self):
        path, out = self.store_and_index(REP_FILINGS, REP_COMPANIES, name="rep")
        gold = self.gold_file([entry("R1", REP_QUESTION, (R3["accession"], 1, 0, 10), tickers=("REP",),
                                     style="paraphrase", topic="metals", passage="XU")])
        embedder = Recorder(self.fake())
        names = ["vector", "vector+", "hybrid", "hybrid+", "hybrid+near"]
        result = use("run")(path, self.questions, gold_path=gold, ks=(1, 5), variants=names,
                            index_path=out, embedder=embedder)
        variants = result["variants"]
        self.assertEqual(list(variants), names)

        def ids(name):
            return [made["passage_id"] for made in variants[name]["gold"]["rows"][0]["results"]]

        def repetition(with_repeat, with_near, mean_distinct):
            return {"style": "paraphrase", "k": 5, "lists": 1, "with_repeat": with_repeat,
                    "with_near": with_near, "mean_distinct": mean_distinct}

        # Plain: the five copies, in both modes. U, the gold passage, is not among them.
        for name in ("vector", "hybrid"):
            with self.subTest(variant=name):
                self.assertEqual(sorted(ids(name)), sorted(REP_COPIES))
                assert_matches(self, variants[name]["repetition"], repetition(1, 1, 1.0))
                assert_matches(self, variants[name]["gold"]["rows"][0]["hit"], {"1": False, "5": False})
        # Exact: the latest copy, the near copy, U, V, W. The near copy is still "near".
        for name in ("vector+", "hybrid+"):
            with self.subTest(variant=name):
                self.assertEqual(ids(name), [REP_T5, REP_NEAR, REP_UP, REP_VP, REP_WP])
                assert_matches(self, variants[name]["repetition"], repetition(0, 1, 5.0))
                assert_matches(self, variants[name]["gold"]["rows"][0]["hit"], {"1": False, "5": True})
                assert_matches(self, variants[name]["gold"]["rows"][0]["primary_filing_hit"],
                               {"1": False, "5": True})
        # Near: the near copy is folded into the paragraph.
        self.assertEqual(ids("hybrid+near"), [REP_T5, REP_UP, REP_VP, REP_WP])
        assert_matches(self, variants["hybrid+near"]["repetition"], repetition(0, 0, 4.0))
        assert_matches(self, variants["hybrid+near"]["gold"]["entries"],
                       {"1": gold_measure(0, 1, 1), "5": gold_measure(1, 1, 1)})
        # One request for each search; the "+" variants embed the question less "REP".
        dropped = REP_DROPPED
        self.assertEqual({kind for _, kind in embedder.calls}, {"query"})
        self.assertEqual(Counter(tuple(texts) for texts, _ in embedder.calls),
                         Counter({(REP_QUESTION,): 2, (dropped,): 3}))
        json.dumps(result)


if __name__ == "__main__":
    unittest.main()
