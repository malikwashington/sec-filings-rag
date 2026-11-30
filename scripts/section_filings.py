"""Split each downloaded 10-K and 10-Q into its numbered items.

Writes one row per item to the `sections` table, as line ranges into the text
file, and prints how many filings yielded usable risk-factor and
management-discussion sections. That share is the coverage figure for
section-aware retrieval: filings outside it fall back to whole-document
passages.

Usage: python3 scripts/section_filings.py [--rebuild]
"""
from __future__ import annotations

import argparse
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "catalog.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sections (
    accession TEXT NOT NULL REFERENCES filings(accession),
    part TEXT NOT NULL,           -- 'I' or 'II' for 10-Q; '' for 10-K, whose item numbers are unique
    item TEXT NOT NULL,           -- e.g. '1A', '7'
    title TEXT,
    start_line INTEGER NOT NULL,  -- 0-based, heading line included
    end_line INTEGER NOT NULL,    -- exclusive
    chars INTEGER NOT NULL,
    PRIMARY KEY (accession, part, item)
);
"""

ITEM = re.compile(r"^item\s*(\d{1,2}[a-c]?)\s*[.:\-—–]?\s*(.*)$", re.I)
PART = re.compile(r"^part\s+(i{1,3}|iv)\b", re.I)

# 10-Q item numbers repeat across Part I and Part II, and many filings print
# "Part II" only in the table of contents, so the part is read from the item's
# title where one is present. Titles are fixed by Form 10-Q.
TENQ_TITLES = [
    ("management", ("I", "2")), ("financial statements", ("I", "1")),
    ("quantitative and qualitative", ("I", "3")), ("controls and procedures", ("I", "4")),
    ("legal proceedings", ("II", "1")), ("risk factors", ("II", "1A")),
    ("unregistered sales", ("II", "2")), ("defaults upon", ("II", "3")),
    ("mine safety", ("II", "4")), ("other information", ("II", "5")), ("exhibits", ("II", "6")),
]

# A section shorter than this is a table-of-contents entry or a pointer such
# as "see pages 50-170", not the disclosure itself.
MIN_CHARS = 3000


def split_items(lines: list[str], form: str) -> list[tuple]:
    """Return (part, item, title, start, end, chars), one per item.

    Every item heading appears at least twice: once in the table of contents
    and once above the body. The longest span between consecutive headings is
    taken as the body.
    """
    headings = []
    part = ""
    for i, line in enumerate(lines):
        if len(line) > 200:
            continue  # body sentences can begin with "Item 7 of ..."
        if form == "10-Q" and (m := PART.match(line)):
            part = m.group(1).upper()
            continue
        if m := ITEM.match(line):
            item, title = m.group(1).upper(), m.group(2).strip()[:120]
            if not title:
                # Tables of contents often put the title on the line below the number.
                title = next((line.strip()[:120] for line in lines[i + 1:i + 4] if line.strip()), "")
                if ITEM.match(title) or PART.match(title):
                    title = ""
            item_part = part
            if form == "10-Q":
                for keyword, (titled_part, titled_item) in TENQ_TITLES:
                    if title.lower().startswith(keyword) and titled_item == item:
                        item_part = titled_part
                        break
            headings.append((i, item_part, item, title))

    best: dict[tuple, tuple] = {}
    for n, (start, part, item, title) in enumerate(headings):
        end = headings[n + 1][0] if n + 1 < len(headings) else len(lines)
        chars = sum(len(line) + 1 for line in lines[start:end])
        key = (part, item)
        if key not in best or chars > best[key][-1]:
            best[key] = (part, item, title, start, end, chars)
    return list(best.values())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true", help="re-section filings already done")
    args = ap.parse_args()

    db = sqlite3.connect(DB, timeout=60)
    db.executescript(SCHEMA)
    if args.rebuild:
        db.execute("DELETE FROM sections")
    todo = db.execute(
        "SELECT accession, form, text_path FROM filings "
        "WHERE text_status='fetched' AND form IN ('10-K','10-Q') AND is_amendment=0 "
        "AND accession NOT IN (SELECT accession FROM sections)").fetchall()
    for accession, form, text_path in todo:
        lines = (ROOT / text_path).read_text().splitlines()
        rows = split_items(lines, form)
        db.executemany("INSERT OR REPLACE INTO sections VALUES (?,?,?,?,?,?,?)",
                       [(accession, *r) for r in rows])
    db.commit()
    print(f"sectioned {len(todo)} filings")

    report = [
        ("10-K risk factors (Item 1A)", "10-K", "", "1A"),
        ("10-K management discussion (Item 7)", "10-K", "", "7"),
        ("10-Q management discussion (Part I Item 2)", "10-Q", "I", "2"),
    ]
    for label, form, part, item in report:
        total, usable = db.execute(
            "SELECT COUNT(*), SUM(EXISTS (SELECT 1 FROM sections s WHERE s.accession=f.accession "
            "AND s.part=? AND s.item=? AND s.chars>=?)) FROM filings f "
            "WHERE f.text_status='fetched' AND f.form=? AND f.is_amendment=0",
            (part, item, MIN_CHARS, form)).fetchone()
        print(f"{label}: {usable or 0}/{total} filings")


if __name__ == "__main__":
    main()
