"""Helpers for the S1b tests (store for the corpus, search command, retrieval scorer).

build_store writes a store row by row, with the schema of store.create_schema, so that a test
decides every passage and can work the scores out by hand. The stores of the seam tests are
built by store.load through tests/support/s1.py instead.
"""
import hashlib
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
from filingqa import store  # noqa: E402


def canonical_text(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_file(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def passage_id(accession, block, start, end):
    return "P-" + hashlib.sha256(f"{accession}|{block}|{start}|{end}".encode()).hexdigest()[:16]


@contextmanager
def checker_constants_restored():
    """Puts the checker's five path constants back on exit, whatever the body set them to."""
    with mock.patch.multiple(ce, ROOT=ce.ROOT, CATALOG=ce.CATALOG, AUDIT=ce.AUDIT,
                             PINS=ce.PINS, PIN_LOG=ce.PIN_LOG):
        yield


def filing(accession, ticker, form, filed, blocks, is_amendment=0):
    """blocks: a prose text, or (text, [cut offsets]) for a block cut into several passages."""
    return {"accession": accession, "ticker": ticker, "form": form, "filed": filed,
            "is_amendment": is_amendment, "blocks": list(blocks)}


def build_store(path: Path, filings) -> Path:
    """Write a store holding the given filings. Each block is prose; each is one passage
    unless cut offsets are given. A cut's following whitespace belongs to the next passage,
    as section 3.5 has it, because the offsets are used as given."""
    with closing(sqlite3.connect(path)) as db, db:
        store.create_schema(db)
        for item in filings:
            accession = item["accession"]
            db.execute(
                """INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment,
                                       sec_url, page_sha256, extraction_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (accession, item["ticker"], item["form"], item["filed"], item["filed"],
                 item["is_amendment"],
                 f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/f.htm",
                 "0" * 64, "0" * 64),
            )
            for ordinal, block in enumerate(item["blocks"]):
                text, cuts = (block, []) if isinstance(block, str) else block
                db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                           (accession, ordinal, text))
                edges = [0, *cuts, len(text)]
                for start, end in zip(edges, edges[1:]):
                    identity = passage_id(accession, ordinal, start, end)
                    db.execute("INSERT INTO passage (passage_id, accession, block, start, end) "
                               "VALUES (?, ?, ?, ?, ?)", (identity, accession, ordinal, start, end))
                    db.execute("INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                               (identity, text[start:end]))
        db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
    return path


# The scorer's hand-worked store. Every passage has exactly six words, so that BM25's length
# term is the same for all of them, and each of the three query words "tariff", "lithium" and
# "risks" occurs once in exactly three of the fourteen passages, so that the three have the
# same weight. A passage's score is then proportional to the number of query words it holds,
# and equal scores fall back on accession, block, start (section 3.5).
A_K1 = "0000000001-25-000001"   # AAA 10-K, filed 2025-02-10: the older annual report
A_Q0 = "0000000001-25-000002"   # AAA 10-Q, filed 2025-08-10: before the newest 10-K
A_K2 = "0000000001-26-000001"   # AAA 10-K, filed 2026-02-10: the newest
A_Q1 = "0000000001-26-000002"   # AAA 10-Q, filed 2026-05-10: after the newest 10-K
B_K0 = "0000000002-25-000001"   # BBB 10-K, filed 2025-01-15
B_K1 = "0000000002-26-000001"   # BBB 10-K, filed 2026-01-15: the newest
G_K1 = "0000000003-26-000001"   # GOOGL 10-K, filed 2026-02-01
C_Q1 = "0000000004-26-000001"   # CCC 10-Q, filed 2026-04-01: a company with no 10-K

NICKEL_FIRST = "Nickel hedges offset currency swings partly."
NICKEL_BLOCK = NICKEL_FIRST + " Smelter outages delayed nickel shipments twice."
NICKEL_CUT = len(NICKEL_FIRST)   # 44: the second passage starts with the space

SCORER_FILINGS = (
    filing(A_K1, "AAA", "10-K", "2025-02-10", ["Cobalt sourcing tariff lithium risks persist."]),
    filing(A_Q0, "AAA", "10-Q", "2025-08-10", ["Quarterly logistics remained broadly steady overall.",
                                               (NICKEL_BLOCK, [NICKEL_CUT])]),
    filing(A_K2, "AAA", "10-K", "2026-02-10", ["Tariff lithium exposure widened again materially.",
                                               "Headcount grew modestly within engineering teams."]),
    filing(A_Q1, "AAA", "10-Q", "2026-05-10", ["Tariff schedules shifted across border lanes."]),
    filing(B_K0, "BBB", "10-K", "2025-01-15", ["Legacy plants closed during prior restructuring."]),
    filing(B_K1, "BBB", "10-K", "2026-01-15", ["Lithium risks intensified amid Cobalt Sourcing.",
                                               "Warehouse leases renewed under longer terms."]),
    filing(G_K1, "GOOGL", "10-K", "2026-02-01", ["Advertising risks rose throughout European markets.",
                                                 "Cloud capacity expanded with new regions.",
                                                 "Search traffic patterns stayed largely stable."]),
    filing(C_Q1, "CCC", "10-Q", "2026-04-01", ["Pipeline maintenance costs increased last winter."]),
)
# Passages: AAA 7 (A_K1 1, A_Q0 3, A_K2 2, A_Q1 1), BBB 3, GOOGL 3, CCC 1; 14 in all.


def scorer_store(folder) -> Path:
    return build_store(Path(folder) / "store.sqlite", SCORER_FILINGS)


def chance(share, k):
    return 1 - (1 - share) ** k


def assert_matches(case, actual, expected, path="result"):
    """Equality that is exact for keys, order, strings, integers, booleans and null, and to
    twelve places for floats. A boolean never matches an integer."""
    if isinstance(expected, dict):
        case.assertIsInstance(actual, dict, path)
        case.assertEqual(set(actual), set(expected), path)
        for key, value in expected.items():
            assert_matches(case, actual[key], value, f"{path}[{key!r}]")
    elif isinstance(expected, (list, tuple)):
        case.assertIsInstance(actual, list, path)
        case.assertEqual(len(actual), len(expected), path)
        for index, value in enumerate(expected):
            assert_matches(case, actual[index], value, f"{path}[{index}]")
    elif isinstance(expected, float):
        case.assertIsInstance(actual, (int, float), path)
        case.assertNotIsInstance(actual, bool, path)
        case.assertAlmostEqual(actual, expected, places=12, msg=path)
    else:
        case.assertIs(type(actual), type(expected), path)
        case.assertEqual(actual, expected, path)


# The store of the store_scorer seam, loaded by store.load from a checked corpus. Each filing
# has two passages: its prose (block 0, four words) and "End of the exhibit." (block 2).
# "export", "supply" and "risks" each occur in exactly two of the ten passages.
N_OLD = "0001045810-25-000023"   # NVDA 10-K, filed 2025-02-26: all three words
N_K = "0001045810-26-000021"     # NVDA 10-K, filed 2026-02-25, the newest: "export"
N_KA = "0001045810-26-000025"    # NVDA 10-K amendment, filed 2026-03-10: none of the words
N_Q = "0001045810-26-000030"     # NVDA 10-Q, filed 2026-05-20: "supply"
G_K = "0001652044-26-000018"     # Alphabet (GOOGL,GOOG) 10-K, filed 2026-02-05: "risks"
SEAM_TEXTS = {
    N_OLD: "export supply risks curbs",
    N_K: "export controls widened sharply",
    N_KA: "amended cover page only",
    N_Q: "supply delays eased somewhat",
    G_K: "advertising risks rose again",
}
SEAM_FILINGS = {   # accession: (ticker list in the catalog, store ticker, form, filed, is_amendment)
    N_OLD: ("NVDA", "NVDA", "10-K", "2025-02-26", 0),
    N_K: ("NVDA", "NVDA", "10-K", "2026-02-25", 0),
    N_KA: ("NVDA", "NVDA", "10-K", "2026-03-10", 1),
    N_Q: ("NVDA", "NVDA", "10-Q", "2026-05-20", 0),
    G_K: ("GOOGL,GOOG", "GOOGL", "10-K", "2026-02-05", 0),
}
SEAM_QUESTION = "What export and supply risks does NVIDIA flag in its latest filings?"
# Its keywords are export, supply, risks, nvidia. Any-word order over the whole store: N_OLD
# (three words), then the three passages with one word each, which tie: N_K, N_Q, G_K.


def seam_specs():
    from tests.support.s1 import make_filing

    return [
        make_filing(accession, prose_text=SEAM_TEXTS[accession], hidden=False, ticker=tickers,
                    registrant="Alphabet Inc." if store_ticker == "GOOGL" else "NVIDIA Corporation",
                    form=form, filed=filed, is_amendment=is_amendment)
        for accession, (tickers, store_ticker, form, filed, is_amendment) in SEAM_FILINGS.items()
    ]


def seam_store(folder) -> Path:
    """Load the seam's five filings with store.load and return the store's path."""
    from tests.support.s1 import make_corpus

    corpus = make_corpus(Path(folder) / "corpus", seam_specs())
    out = Path(folder) / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, out, list(SEAM_FILINGS))
    return out
