"""Hold the extractor and the page reader to each other on the committed fixture pages.

For every page in tests/fixtures/extract_filing the extractor's output must
have the digest of page_truth's reading of the same page, judged by
check_extraction.check_filing. The pin table names no file, so a fixture is
matched to its pinned row by the SHA-256 of its page; the reader must then
still give the reading that row pins. A fixture whose page is in no row
fails: it is not a pinned page, or it is no longer the page that was pinned.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_extraction  # noqa: E402
import extract_filing  # noqa: E402

PAGES = ROOT / "tests" / "fixtures" / "extract_filing"


def main() -> int:
    try:
        pins, _ = check_extraction.trusted_pins()
    except check_extraction.PinsNotTrusted as refusal:
        print(f"FAIL audit/page_readings.jsonl: {refusal}")
        return 1
    pinned_by_page = {row["page_sha256"]: row for row in pins.values()}
    paths = sorted(PAGES.glob("*.htm.gz"))
    problems = 0 if paths else 1
    for path in paths:
        page = check_extraction.read_page_bytes(path)
        reading = check_extraction.pin_row(path.name, page)
        extraction = extract_filing.extract(page.decode("utf-8", errors="replace"))
        verdict = check_extraction.check_filing(reading, page, extraction)
        pinned = pinned_by_page.get(reading["page_sha256"])
        faults = []
        if not verdict["pass"]:
            first = verdict["differences"][0]
            faults.append(f"extractor and reader differ ({verdict['failure']}), first at {first.get('path')!r}: {first}")
        if pinned is None:
            faults.append("its page is in no row of audit/page_readings.jsonl")
        elif reading["reading_sha256"] != pinned["reading_sha256"]:
            faults.append(f"the reader no longer gives the reading pinned for {pinned['accession']}")
        accession = pinned["accession"] if pinned else "not pinned"
        print(f"{'FAIL' if faults else 'ok  '} {path.name} ({accession}) reading {reading['reading_sha256'][:12]}")
        for fault in faults:
            print(f"     {fault}")
        problems += bool(faults)
    print(f"{len(paths)} fixture pages, {problems} failed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
