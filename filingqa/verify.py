import gzip
import hashlib
import math
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from filingqa import source_digest


def targets(record) -> list:
    if not isinstance(record, dict) or record.get("provenance") is None:
        raise ValueError("the record has no provenance")

    result = []
    for source in record["provenance"]["sources"]:
        sec_url = source["sec_url"]
        expected = source.get("document_canonical_sha256")
        reason = None
        if expected is None:
            reason = "no canonical digest recorded"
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


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sec_reader(contact, open_url=urllib.request.urlopen, clock=time.monotonic,
               sleep=time.sleep, per_second=4, timeout=60):
    if not contact:
        raise ValueError("SEC contact is required")
    if open_url is urllib.request.urlopen:
        open_url = urllib.request.build_opener(_RefuseRedirect()).open

    interval = 1 / per_second
    next_start = None

    def read(target) -> bytes:
        nonlocal next_start
        try:
            url = target["sec_url"]
            if not url.startswith("https://www.sec.gov/Archives/edgar/data/"):
                raise LookupError("not an SEC archive address")
            request = urllib.request.Request(url, headers={
                "User-Agent": f"filingqa-verify {contact}",
                "Accept-Encoding": "identity",
            }, method="GET")
            started = clock()
            while next_start is not None and started < next_start:
                sleep(next_start - started)
                started = clock()
            next_start = started + interval
            # Adding the interval can round down at the clock's current magnitude.
            if next_start - started < interval:
                next_start = math.nextafter(next_start, math.inf)
            with open_url(request, timeout=timeout) as response:
                status = getattr(response, "status", None)
                if isinstance(status, int) and not 200 <= status < 300:
                    raise LookupError(f"SEC returned HTTP {status}")
                return response.read()
        except Exception as exc:
            reason = " ".join(str(exc).splitlines()).strip()
            raise LookupError(reason or "SEC request failed") from exc

    return read


def verify(record, read) -> list:
    results = []
    for target in targets(record):
        reason = target["reason"]
        expected = target["expected"]
        actual = None
        status = "not checked"
        if reason is None:
            try:
                body = read(target)
            except LookupError as exc:
                reason = str(exc)
            else:
                actual = hashlib.sha256(source_digest.canonical(body)[0]).hexdigest()
                status = "match" if actual == expected else "mismatch"
        results.append({
            "accession": target["accession"],
            "status": status,
            "expected": expected,
            "actual": actual,
            "reason": reason,
        })
    return results


def lines(results) -> list[str]:
    output = []
    counts = {"match": 0, "mismatch": 0, "not checked": 0}
    for row in results:
        status = row["status"]
        accession = row["accession"]
        counts[status] += 1
        if status == "match":
            output.append(f"match {accession} {row['actual']}")
        elif status == "mismatch":
            output.append(f"mismatch {accession} expected {row['expected']} got {row['actual']}")
        else:
            output.append(f"not checked {accession} {row['reason']}")
    output.append(
        f"{len(results)} filings: {counts['match']} match, "
        f"{counts['mismatch']} mismatch, {counts['not checked']} not checked"
    )
    return output


def exit_code(results) -> int:
    statuses = {row["status"] for row in results}
    if "mismatch" in statuses:
        return 1
    if not statuses or "not checked" in statuses:
        return 2
    return 0
