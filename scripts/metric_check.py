import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filingqa import canonical, facts, meaning, store

RESOURCES = Path(facts.__file__).with_name("resources")
# The accepted labels of every tagged metric on the full store (store-all-s2, 2026-12-02),
# and the sample of design-v1-s4.md B2 drawn from that store.
KNOWN_LABELS = RESOURCES / "known_labels.json"
SAMPLE = RESOURCES / "metric_sample.json"
WITHHELD = ("label mismatch", "not in statement", "no printed label")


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


def _labels(store_path, known_path, write_known):
    metrics = facts.load_metrics(RESOURCES / "metrics.json")
    try:
        known = json.loads(known_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not write_known:
            print(f"known labels {str(known_path)!r} not found: every accepted label counts as new",
                  file=sys.stderr)
        known = {}

    accepted = {}
    has_new = False
    totals = Counter()
    with closing(store.open_store(store_path)) as db:
        annual = defaultdict(list)
        for period_end, ticker in db.execute(
            "SELECT DISTINCT period_end, ticker FROM filing "
            "WHERE form = '10-K' AND period_end IS NOT NULL ORDER BY period_end, ticker"
        ):
            annual[period_end].append(ticker)

        for metric, definition in sorted(metrics.items()):
            if definition["kind"] not in {"duration", "instant"}:
                continue
            served = 0
            refused = Counter()
            refused_labels = defaultdict(set)
            labels = set()
            for period_end, tickers in annual.items():
                for item in facts.get_facts(db, tickers, metric, "year", period_end, ["10-K"]):
                    if item["kind"] == "evidence":
                        served += 1
                        label = meaning.check(db, definition, item["handle"])["label"]
                        if label is not None:
                            labels.add(label)
                    else:
                        status = item["status"]
                        cause = status.partition(": ")[0]
                        refused[cause] += 1
                        if cause in WITHHELD:
                            refused_labels[status].add(item["ticker"])

            accepted[metric] = sorted(labels)
            withheld = sum(refused[cause] for cause in WITHHELD)
            totals.update(served=served, withheld=withheld, new_labels=0)
            totals.update({cause: refused[cause] for cause in WITHHELD})
            new_labels = sorted(labels.difference(known.get(metric, ())))
            has_new |= bool(new_labels)
            print(canonical({
                "metric": metric,
                "served": served,
                "refused": dict(refused),
                "refused_labels": {status: sorted(tickers) for status, tickers in refused_labels.items()},
                "new_labels": new_labels,
            }).decode("utf-8"))
            totals["new_labels"] += len(new_labels)

    # The figure the README quotes: annual figures withheld by the label check, of all
    # that had a candidate (served plus withheld).
    print(canonical({
        "total": {
            "served": totals["served"],
            "withheld": totals["withheld"],
            "of": totals["served"] + totals["withheld"],
            "withheld_by_cause": {cause: totals[cause] for cause in WITHHELD},
            "new_labels": totals["new_labels"],
        },
    }).decode("utf-8"))

    if write_known:
        known_path.write_bytes(canonical(accepted))
        return 0
    return int(has_new)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("select")
    select.add_argument("--store", type=Path, required=True)
    select.add_argument("--sample", type=Path, default=SAMPLE,
                        help=f"JSON list of {{accession, metric}} (default: {SAMPLE.name} in filingqa/resources)")
    select.add_argument("--out", type=Path, required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("--readings", type=Path, required=True)
    compare.add_argument("--selected", type=Path, required=True)
    labels = commands.add_parser("labels")
    labels.add_argument("--store", type=Path, required=True)
    labels.add_argument("--known", type=Path, default=None,
                        help=f"accepted labels per metric (default: {KNOWN_LABELS.name} in filingqa/resources)")
    labels.add_argument("--write-known", action="store_true",
                        help="write this store's accepted labels to --known, which must then be given")
    args = parser.parse_args(argv)
    if args.command == "labels" and args.known is None:
        if args.write_known:
            # The default list is tracked: replacing it is a choice to make by name.
            parser.error("--write-known needs --known FILE")
        args.known = KNOWN_LABELS
    if args.command == "compare":
        return _compare(args.readings, args.selected)
    if args.command == "labels":
        return _labels(args.store, args.known, args.write_known)
    return _select(args.store, args.sample, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
