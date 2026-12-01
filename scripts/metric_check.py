import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filingqa import canonical, facts, meaning, store


def _selection(db, filing, metric):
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
        places = meaning.printed_places(db, item["handle"])
        row["label"] = next((place["row_label"] for place in places if place["row_label"]), None)
    return row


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
                }))
                filings[accession] = filing
            selected.append(_selection(db, filings[accession], entry["metric"]))
    (out / "selected.json").write_bytes(canonical(selected))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("select")
    select.add_argument("--store", type=Path, required=True)
    select.add_argument("--sample", type=Path, required=True)
    select.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    return _select(args.store, args.sample, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
