import hashlib
import json
import os
from contextlib import closing, contextmanager
from contextvars import ContextVar
from fcntl import LOCK_EX, flock
from pathlib import Path
from struct import Struct
from threading import Lock
from time import perf_counter

import numpy as np

from filingqa import canonical, store


_BATCH_COUNT = Struct("<I")
_PASSAGE_COUNT = Struct("<Q")
_scan_seconds = ContextVar("_scan_seconds", default=None)


def _checkpoint(index_file, header, dims):
    if index_file.readline(len(header)) != header:
        index_file.seek(0)
        index_file.truncate()
        index_file.write(header)
        return 0, False

    # Each batch has a row count, a JSON line of [passage_id, accession] pairs,
    # and tightly packed float16 rows. A zero row count introduces the final count.
    size = os.fstat(index_file.fileno()).st_size
    done = 0
    while True:
        start = index_file.tell()
        count = index_file.read(_BATCH_COUNT.size)
        if len(count) != _BATCH_COUNT.size:
            break
        rows, = _BATCH_COUNT.unpack(count)
        if rows == 0:
            count = index_file.read(_PASSAGE_COUNT.size)
            if count == _PASSAGE_COUNT.pack(done) and index_file.tell() == size:
                return done, True
            break

        identities = index_file.readline()
        end = index_file.tell() + rows * dims * 2
        if not identities.endswith(b"\n") or end > size:
            break
        index_file.seek(end)
        done += rows

    index_file.seek(start)
    index_file.truncate()
    return done, False


_PASSAGE_TEXTS = """SELECT p.passage_id, p.accession, f.ticker, f.form, f.period_end,
                          substr(b.text, p.start + 1, p.end - p.start)
                   FROM passage AS p
                   JOIN filing AS f ON f.accession = p.accession
                   JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
                   ORDER BY p.accession, p.block, p.start
                   LIMIT -1 OFFSET ?"""
# voyage-4-large read this corpus's passages at about 4.7 characters a token
# (198 million tokens for the whole store, against OpenAI's 187 million at five
# characters a token). The estimate uses 4, so it errs high.
CHARACTERS_PER_TOKEN = 4


def _passage_text(ticker, form, period_end, text) -> str:
    return f"{ticker or ''} {form or ''} period ending {period_end or ''}. " + text


def estimate(store_path: Path) -> dict:
    """Passages and characters `build` would send for a store, and the tokens
    that is likely to be. Nothing is embedded."""
    characters = 0
    with closing(store.open_store(store_path)) as db:
        passages = 0
        for _, _, ticker, form, period_end, text in db.execute(_PASSAGE_TEXTS, (0,)):
            passages += 1
            characters += len(_passage_text(ticker, form, period_end, text))
    return {"passages": passages, "characters": characters,
            "estimated_tokens": -(-characters // CHARACTERS_PER_TOKEN)}


def build(store_path: Path, out: Path, embedder, batch: int = 256, progress=None, usage=None) -> dict:
    """Embed every passage of the store into `out`, resuming a build cut short.

    `usage`, when given, is passed to each embed call, which adds its calls and
    the tokens the provider reported; embedders that report nothing take no
    `usage` argument and are called without it."""
    started = perf_counter()
    if batch < 1:
        raise ValueError("bad batch")

    store_sha256 = store.fingerprint(store_path)
    dims = embedder.dims
    metadata = {"store_sha256": store_sha256, "embedder": embedder.name, "dims": str(dims)}
    header = canonical(metadata) + b"\n"

    with closing(store.open_store(store_path)) as db, out.open("a+b") as index_file:
        flock(index_file.fileno(), LOCK_EX)
        index_file.seek(0)
        done, finished = _checkpoint(index_file, header, dims)
        total, filings = db.execute(
            "SELECT count(*), count(DISTINCT accession) FROM passage"
        ).fetchone()

        if not finished:
            passages = db.execute(_PASSAGE_TEXTS, (done,))
            while rows := passages.fetchmany(batch):
                texts = [_passage_text(ticker, form, period_end, text)
                         for _, _, ticker, form, period_end, text in rows]
                if usage is None:
                    vectors = embedder.embed(texts, "passage")
                else:
                    vectors = embedder.embed(texts, "passage", usage=usage)
                if (not isinstance(vectors, np.ndarray)
                        or vectors.dtype != np.float32
                        or vectors.shape != (len(rows), dims)):
                    raise ValueError("bad vectors")

                identities = canonical([(row[0], row[1]) for row in rows])
                payload = vectors.astype("<f2").tobytes()
                index_file.write(_BATCH_COUNT.pack(len(rows)) + identities + b"\n" + payload)
                index_file.flush()
                os.fsync(index_file.fileno())
                done += len(rows)
                if progress is not None:
                    progress(done, total)

            index_file.write(_BATCH_COUNT.pack(0) + _PASSAGE_COUNT.pack(done))
            index_file.flush()
            os.fsync(index_file.fileno())

        index_sha256 = store.fingerprint(out)
        size = os.fstat(index_file.fileno()).st_size

    return {
        "passages": done,
        "filings": filings,
        "dims": dims,
        "embedder": embedder.name,
        "seconds": perf_counter() - started,
        "bytes": size,
        "store_sha256": store_sha256,
        "index_sha256": index_sha256,
    }


class IndexMismatch(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Index:
    def __init__(self, index_file, meta: dict[str, str], sha256: str) -> None:
        self._file = index_file
        self._data_offset = index_file.tell()
        self._scan_lock = Lock()
        self.meta = meta
        self.dims = int(meta["dims"])
        self.embedder = meta["embedder"]
        self.store_sha256 = meta["store_sha256"]
        self.sha256 = sha256

    def close(self) -> None:
        self._file.close()


def fingerprint(path: Path) -> str:
    return store.fingerprint(path)


def _read_index_meta(index_file) -> dict[str, str]:
    if index_file.peek(1)[:1] != b"{":
        raise IndexMismatch("not_an_index")
    header = index_file.readline()
    try:
        meta = json.loads(header)
        if (not isinstance(meta, dict)
                or meta.keys() != {"store_sha256", "embedder", "dims"}
                or not all(isinstance(value, str) for value in meta.values())):
            raise IndexMismatch("not_an_index")
        dims = int(meta["dims"])
    except (ValueError, RecursionError) as exc:
        raise IndexMismatch("not_an_index") from exc
    if dims < 1 or not header.endswith(b"\n"):
        raise IndexMismatch("not_an_index")

    size = os.fstat(index_file.fileno()).st_size
    passages = 0
    while len(count := index_file.read(_BATCH_COUNT.size)) == _BATCH_COUNT.size:
        rows, = _BATCH_COUNT.unpack(count)
        if rows == 0:
            if (index_file.read(_PASSAGE_COUNT.size) == _PASSAGE_COUNT.pack(passages)
                    and index_file.tell() == size):
                return {**meta, "passages": str(passages)}
            break

        identities = index_file.readline()
        end = index_file.tell() + rows * dims * 2
        if not identities.endswith(b"\n") or end > size:
            break
        index_file.seek(end)
        passages += rows

    raise IndexMismatch("not_an_index")


def open_index(path: Path, store_sha256: str | None = None,
               embedder: str | None = None) -> Index:
    index_file = path.open("rb")
    try:
        meta = _read_index_meta(index_file)
        if store_sha256 is not None and store_sha256 != meta["store_sha256"]:
            raise IndexMismatch("store_changed")
        if embedder is not None and embedder != meta["embedder"]:
            raise IndexMismatch("embedder")

        index_file.seek(0)
        sha256 = hashlib.file_digest(index_file, "sha256").hexdigest()
        index_file.seek(0)
        index_file.readline()
        return Index(index_file, meta, sha256)
    except BaseException:
        index_file.close()
        raise


@contextmanager
def scan_timer():
    """Yield a one-item list that sums the seconds ``nearest`` spends inside the block."""
    spent = [0.0]
    token = _scan_seconds.set(spent)
    try:
        yield spent
    finally:
        _scan_seconds.reset(token)


def nearest(index, vector, accessions=None, n=100) -> list[tuple[str, float]]:
    start = perf_counter()
    try:
        return _nearest(index, vector, accessions, n)
    finally:
        spent = _scan_seconds.get()
        if spent is not None:
            spent[0] += perf_counter() - start


def _nearest(index, vector, accessions, n):
    vector = np.asarray(vector)
    if vector.shape != (index.dims,):
        raise ValueError("bad vector")
    vector = vector.astype(np.float32, copy=False)
    scope = None if accessions is None else set(accessions)
    if n == 0 or (scope is not None and not scope):
        return []

    pairs = []
    with index._scan_lock:
        index_file = index._file
        index_file.seek(index._data_offset)
        while True:
            rows, = _BATCH_COUNT.unpack(index_file.read(_BATCH_COUNT.size))
            if rows == 0:
                break
            identities = json.loads(index_file.readline())
            size = rows * index.dims * 2
            if scope is not None and not any(owner in scope for _, owner in identities):
                index_file.seek(size, os.SEEK_CUR)
                continue

            stored = np.frombuffer(index_file.read(size), dtype="<f2").reshape(rows, index.dims)
            # A row uses the same reduction even in a short final batch.
            scores = np.sum(stored.astype(np.float32) * vector, axis=1)
            pairs.extend(
                (passage_id, float(score))
                for (passage_id, owner), score in zip(identities, scores)
                if scope is None or owner in scope
            )

    pairs.sort(key=lambda pair: (-pair[1], pair[0]))
    return pairs[:n]
