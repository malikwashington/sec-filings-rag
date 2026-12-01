import os
from contextlib import closing
from fcntl import LOCK_EX, flock
from pathlib import Path
from struct import Struct
from time import perf_counter

import numpy as np

from filingqa import canonical, store


_BATCH_COUNT = Struct("<I")
_PASSAGE_COUNT = Struct("<Q")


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


def build(store_path: Path, out: Path, embedder, batch: int = 256, progress=None) -> dict:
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
            passages = db.execute(
                """SELECT p.passage_id, p.accession, f.ticker, f.form, f.period_end,
                          substr(b.text, p.start + 1, p.end - p.start)
                   FROM passage AS p
                   JOIN filing AS f ON f.accession = p.accession
                   JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
                   ORDER BY p.accession, p.block, p.start
                   LIMIT -1 OFFSET ?""",
                (done,),
            )
            while rows := passages.fetchmany(batch):
                texts = [
                    f"{ticker or ''} {form or ''} period ending {period_end or ''}. " + text
                    for _, _, ticker, form, period_end, text in rows
                ]
                vectors = embedder.embed(texts, "passage")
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
