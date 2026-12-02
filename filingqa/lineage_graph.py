import csv
import io
import re


_LINEAGE_HEADER = [
    "n", "section", "claim", "handle", "kind", "company", "form", "filed",
    "accession", "sec_url", "link", "metric", "tag", "label", "period_start",
    "period_end", "unit", "value", "display", "scale", "display_source", "block",
    "row", "position", "start", "end", "quote", "call_sequence", "call_tool",
    "call_arguments", "call_id", "call_recorded", "payload_sha256", "store_sha256",
    "inputs", "question_id", "document_sha256", "fetched_at", "extraction_sha256",
    "setup_fingerprint",
]


def rows_from_csv(text: str) -> list[dict]:
    reader = csv.reader(io.StringIO(text, newline=""))
    if next(reader, None) != _LINEAGE_HEADER:
        raise ValueError("the header is not the lineage header")

    rows = []
    citation_numbers = set()
    for row_number, cells in enumerate(reader, start=2):
        if len(rows) == 500:
            raise ValueError("more than 500 rows")
        if len(cells) != len(_LINEAGE_HEADER):
            raise ValueError(f"row {row_number} does not have 40 cells")
        number = cells[0]
        if not re.fullmatch(r"[1-9][0-9]{0,5}", number):
            raise ValueError(f"row {row_number} has no citation number")
        if number in citation_numbers:
            raise ValueError(f"citation number {number} is repeated")
        citation_numbers.add(number)
        rows.append(dict(zip(_LINEAGE_HEADER, cells)))
    return rows
