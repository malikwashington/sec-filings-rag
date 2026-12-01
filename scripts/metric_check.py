import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filingqa import canonical, facts, meaning, store


def _selection(db, filing, metric, definition):
    accession, ticker, form, period_end = (
        filing[key] for key in ("accession", "ticker", "form", "period_end")
    )
    span = {"10-K": "year", "10-Q": "quarter"}[form]
    item, = facts.get_facts(db, [ticker], metric, span, period_end, [form])
    row = {
        "accession": accession,
        "ticker": ticker,
        "metric": metric,
        "span": span,
        "period_end": period_end,
        "status": item.get("status", "value"),
        "value": item.get("value"),
        "tag": item.get("tag"),
        "handle": item.get("handle"),
        "label": None,
    }
    if item["kind"] == "evidence":
        row["label"] = meaning.check(db, definition, item["handle"])["label"]
    return row


def _printed(cursor, accession, candidates):
    fact_ids = [fact["fact_id"] for fact in candidates]
    slots = ", ".join("?" for _ in fact_ids)
    links = [dict(row) for row in cursor.execute(
        f"SELECT * FROM fact_figure WHERE fact_id IN ({slots}) ORDER BY fact_id, ordinal",
        fact_ids,
    )]
    ordinals = sorted({link["ordinal"] for link in links})
    slots = ", ".join("?" for _ in ordinals)
    figures = {row["ordinal"]: dict(row) for row in cursor.execute(
        f"SELECT * FROM figure WHERE accession = ? AND ordinal IN ({slots})",
        (accession, *ordinals),
    )}
    blocks = sorted({row["block"] for row in figures.values() if row["position"] is not None})
    slots = ", ".join("?" for _ in blocks)
    figures.update((row["ordinal"], dict(row)) for row in cursor.execute(
        f"SELECT * FROM figure WHERE accession = ? AND block IN ({slots})",
        (accession, *blocks),
    ))
    cells = [dict(row) for row in cursor.execute(
        f"SELECT * FROM cell WHERE accession = ? AND block IN ({slots}) "
        "ORDER BY block, row, position",
        (accession, *blocks),
    )]
    return {"fact_figure": links, "figure": [figures[key] for key in sorted(figures)], "cell": cells}


def _select(store_path, sample_path, out):
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    metrics_path = Path(facts.__file__).with_name("resources") / "metrics.json"
    metrics = facts.load_metrics(metrics_path)
    tags = sorted({tag for definition in metrics.values() for tag in definition.get("candidates", [])})
    slots = ", ".join("?" for _ in tags)
    store_sha256 = store.fingerprint(store_path)
    fixtures = out / "facts"
    fixtures.mkdir(parents=True, exist_ok=True)
    selected = []
    filings = {}
    with closing(store.open_store(store_path)) as db:
        cursor = db.cursor()
        cursor.row_factory = sqlite3.Row
        for entry in sample:
            accession = entry["accession"]
            if accession not in filings:
                filing = dict(cursor.execute(
                    "SELECT * FROM filing WHERE accession = ?", (accession,)
                ).fetchone())
                candidates = [
                    dict(row) for row in cursor.execute(
                        f"SELECT * FROM fact WHERE accession = ? AND name IN ({slots}) ORDER BY fact_id",
                        (accession, *tags),
                    )
                ]
                (fixtures / f"{accession}.json").write_bytes(canonical({
                    "store_sha256": store_sha256,
                    "filing": filing,
                    "facts": candidates,
                    "printed": _printed(cursor, accession, candidates),
                }))
                filings[accession] = filing
            metric = entry["metric"]
            selected.append(_selection(db, filings[accession], metric, metrics[metric]))
    (out / "selected.json").write_bytes(canonical(selected))
    return 0


def _decimal(value):
    return None if value is None else Decimal(value)


def _verdict(pick, readings):
    for reading in readings:
        if reading.get("objection"):
            return "fail", None
        second = reading.get("second_value")
        if second is not None and Decimal(second) != _decimal(reading["value"]):
            return "fail", None

    if not {"independent", "adversarial"}.issubset(reading["role"] for reading in readings):
        return "unverified", None

    value = _decimal(pick["value"])
    if all(
        reading["period_end"] == pick["period_end"]
        and reading["span"] == pick["span"]
        and _decimal(reading["value"]) == value
        for reading in readings
    ):
        return "pass", None

    for reading in readings:
        expected = reading["expected"]
        reason = expected.get("reason")
        if expected["kind"] == "known_wrong" and reason and reason.strip():
            return "known_wrong", reason
    return "fail", None


def _compare(readings_path, selected_path):
    readings_by_key = defaultdict(list)
    for reading in json.loads(readings_path.read_text(encoding="utf-8")):
        readings_by_key[reading["accession"], reading["metric"]].append(reading)

    exit_code = 0
    seen = set()
    for pick in json.loads(selected_path.read_text(encoding="utf-8")):
        key = pick["accession"], pick["metric"]
        if key in seen:
            continue
        seen.add(key)
        result, reason = _verdict(pick, readings_by_key.get(key, ()))
        row = {"accession": key[0], "metric": key[1], "result": result, "status": pick["status"]}
        if reason is not None:
            row["reason"] = reason
        print(canonical(row).decode("utf-8"))
        if result in {"fail", "unverified"}:
            exit_code = 1
    return exit_code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("select")
    select.add_argument("--store", type=Path, required=True)
    select.add_argument("--sample", type=Path, required=True)
    select.add_argument("--out", type=Path, required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("--readings", type=Path, required=True)
    compare.add_argument("--selected", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "compare":
        return _compare(args.readings, args.selected)
    return _select(args.store, args.sample, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
