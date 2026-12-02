import argparse
import gzip
import sqlite3
import sys
import tempfile
import time
import zlib
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filingqa import canonical, source_digest, store


def _publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temporary:
        temporary.write(canonical(data))
        temporary.close()
        Path(temporary.name).replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build canonical source digests from local filings.")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args(argv)

    start = time.perf_counter()
    store_sha256 = store.fingerprint(args.store)
    store_uri = f"{args.store.absolute().as_uri()}?mode=ro&immutable=1"
    catalog_uri = f"{args.catalog.absolute().as_uri()}?mode=ro"
    filings = {}
    refused = False
    tag_removed = 0
    size_matches_index = 0
    size_differs = []

    with (
        closing(sqlite3.connect(store_uri, uri=True)) as db,
        closing(sqlite3.connect(catalog_uri, uri=True)) as catalog,
    ):
        for accession, sec_url, page_sha256 in db.execute(
            "SELECT accession, sec_url, page_sha256 FROM filing ORDER BY accession"
        ):
            filename = urlsplit(sec_url or "").path.rsplit("/", 1)[-1]
            document = catalog.execute(
                "SELECT raw_path, size_bytes FROM documents WHERE accession = ? AND filename = ?",
                (accession, filename),
            ).fetchone()
            if document is None:
                print(f"{accession} missing catalog row", file=sys.stderr)
                refused = True
                continue

            raw_path, size_bytes = document
            try:
                if not raw_path:
                    raise FileNotFoundError
                with gzip.open(args.root / raw_path, "rb") as compressed:
                    page = compressed.read()
            except FileNotFoundError:
                print(f"{accession} missing raw file", file=sys.stderr)
                refused = True
                continue
            except (OSError, EOFError, zlib.error):
                print(f"{accession} could not decompress", file=sys.stderr)
                refused = True
                continue

            if sha256(page).hexdigest() != page_sha256:
                print(f"{accession} hash mismatch", file=sys.stderr)
                refused = True
                continue

            stripped, removed = source_digest.canonical(page)
            size = len(stripped)
            filings[accession] = {
                "canonical_sha256": sha256(stripped).hexdigest(),
                "bytes": size,
                "tag_removed": removed,
                "document_sha256": page_sha256,
            }
            tag_removed += removed
            if size == size_bytes:
                size_matches_index += 1
            elif len(size_differs) < 20:
                size_differs.append(accession)

    if refused:
        return 1

    _publish(Path(f"{args.store}.source-digests.json"), {
        "v": 1,
        "rule": 1,
        "store_sha256": store_sha256,
        "filings": filings,
    })
    print(canonical({
        "filings": len(filings),
        "tag_removed": tag_removed,
        "size_matches_index": size_matches_index,
        "size_differs": size_differs,
        "seconds": time.perf_counter() - start,
    }).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
