import gzip
import re
from pathlib import Path
from urllib.parse import urlsplit


def targets(record) -> list:
    if not isinstance(record, dict) or record.get("provenance") is None:
        raise ValueError("the record has no provenance")

    result = []
    for source in record["provenance"]["sources"]:
        sec_url = source["sec_url"]
        expected = source["document_sha256"]
        reason = None
        if expected is None:
            reason = "no document digest"
        elif not isinstance(sec_url, str) or not sec_url.startswith(
            "https://www.sec.gov/Archives/edgar/data/"
        ):
            reason = "not an SEC archive address"
        result.append({
            "accession": source["accession"],
            "sec_url": sec_url,
            "expected": expected,
            "reason": reason,
        })
    return result


def local_reader(folder):
    folder = Path(folder)

    def read(target) -> bytes:
        archive_path = urlsplit(target["sec_url"]).path
        match = re.fullmatch(r"/Archives/edgar/data/([0-9]+)/[0-9]+/([^/]+)", archive_path)
        accession = target["accession"]
        if match is None or Path(accession).name != accession or accession in {"", ".", ".."}:
            raise LookupError("no local copy")
        cik, filename = match.groups()
        if filename in {".", ".."}:
            raise LookupError("no local copy")

        path = folder / cik / accession / filename
        if path.is_file():
            return path.read_bytes()
        compressed = path.with_name(filename + ".gz")
        if compressed.is_file():
            with gzip.open(compressed, "rb") as document:
                return document.read()
        raise LookupError("no local copy")

    return read
