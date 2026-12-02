import hashlib
import json
import re
from pathlib import Path


_SCRIPT_TAG = re.compile(
    rb'<script type="text/javascript"  src="/[A-Za-z0-9/_-]{1,512}"></script>'
    rb'(?=[ \t\n\r\f]*</[Bb][Oo][Dd][Yy]>)'
)


def canonical(data: bytes) -> tuple[bytes, bool]:
    last_match = None
    for match in _SCRIPT_TAG.finditer(data):
        last_match = match
    if last_match is None:
        return data, False

    start, end = last_match.span()
    return data[:start] + data[end:], True


def _is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_entry(entry):
    if not isinstance(entry, dict):
        return False
    size = entry.get("bytes")
    return (
        _is_sha256(entry.get("canonical_sha256"))
        and _is_sha256(entry.get("document_sha256"))
        and type(size) is int
        and size >= 0
        and isinstance(entry.get("tag_removed"), bool)
    )


def _reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def _refusal(reason):
    return {"sha256": None, "filings": None, "reason": reason}


def read_digests(store_path, store_sha256):
    unreadable = "the source digests file could not be read"
    try:
        raw = Path(f"{store_path}.source-digests.json").read_bytes()
        data = json.loads(raw, parse_constant=_reject_constant)
    except FileNotFoundError:
        return _refusal("no source digests file beside the store")
    except (OSError, ValueError, RecursionError):
        return _refusal(unreadable)

    if not isinstance(data, dict):
        return _refusal(unreadable)
    for key in ("v", "rule"):
        version = data.get(key)
        if type(version) is not int or version != 1:
            return _refusal(unreadable)

    filings = data.get("filings")
    file_sha256 = data.get("store_sha256")
    if (
        not isinstance(filings, dict)
        or not all(_valid_entry(entry) for entry in filings.values())
        or not _is_sha256(file_sha256)
    ):
        return _refusal(unreadable)
    if store_sha256 is None:
        return _refusal("the store could not be fingerprinted")
    if file_sha256 != store_sha256:
        return _refusal("the source digests file was built for another store")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "filings": filings, "reason": None}
