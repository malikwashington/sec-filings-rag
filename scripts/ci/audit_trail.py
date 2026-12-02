"""Fail unless the pin table is the one its pin log recorded and every audit log line is a JSON object.

The trust rule is check_extraction.trusted_pins, pointed at each pin table in
turn: the corpus table in audit/, and the S1 fixture table when the branch
has one.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_extraction  # noqa: E402

AUDIT = ROOT / "audit"
S1 = ROOT / "tests" / "fixtures" / "s1"


def table_fault(table: Path, log: Path) -> str | None:
    check_extraction.PINS, check_extraction.PIN_LOG = table, log
    try:
        pins, sha256 = check_extraction.trusted_pins()
    except check_extraction.PinsNotTrusted as refusal:
        return str(refusal)
    if sha256 is None:
        return "there is no pin table"
    print(f"ok   {table.relative_to(ROOT)}: {len(pins)} rows, the table {log.name} last recorded")
    return None


def line_faults(log: Path) -> list[str]:
    if not log.is_file():
        return ["the file is missing"]
    faults = []
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    for number, line in enumerate(lines, 1):
        try:
            is_object = isinstance(json.loads(line), dict)
        except ValueError:
            is_object = False
        if not is_object:
            faults.append(f"line {number} is not a JSON object")
    if not faults:
        print(f"ok   {log.relative_to(ROOT)}: {len(lines)} lines, each a JSON object")
    return faults


def main() -> int:
    tables = [(AUDIT / "page_readings.jsonl", AUDIT / "pins.jsonl")]
    logs = [AUDIT / "pins.jsonl", AUDIT / "check_extraction" / "runs.jsonl", AUDIT / "tests" / "runs.jsonl"]
    if S1.is_dir():
        tables.append((S1 / "page_readings.jsonl", S1 / "pins.jsonl"))
        logs.append(S1 / "pins.jsonl")
    faults = []
    for table, log in tables:
        fault = table_fault(table, log)
        if fault:
            faults.append(f"{table.relative_to(ROOT)}: {fault}")
    for log in logs:
        faults += [f"{log.relative_to(ROOT)}: {fault}" for fault in line_faults(log)]
    for fault in faults:
        print(f"FAIL {fault}")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
