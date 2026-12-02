"""Build and check the two NVIDIA filings used by the S1 fixtures."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import check_extraction

ROOT = Path(__file__).resolve().parent.parent
ACCESSIONS = ("0001045810-25-000023", "0001045810-26-000021")


def copy_fixtures(data: Path, out: Path) -> None:
    catalog = (data / "catalog.sqlite").resolve().as_uri()
    with closing(sqlite3.connect(f"{catalog}?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        pages = {}
        copies = []
        for accession in ACCESSIONS:
            page, = source.execute(
                "SELECT filename, raw_path FROM documents JOIN filings USING (accession) "
                "WHERE accession = ? AND is_main = 1 AND status = 'fetched' "
                "AND form IN ('10-K', '10-Q') AND lower(filename) LIKE '%.htm%'",
                (accession,),
            ).fetchall()
            raw = data.resolve().parent / page["raw_path"]
            destination = out / "pages" / raw.name
            pages[accession, page["filename"]] = destination.relative_to(out).as_posix()
            extraction = f"{accession}.json"
            copies.extend(
                (
                    (raw, destination),
                    (data / "extractions" / "run3" / extraction, out / "extractions" / extraction),
                )
            )

        out.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=out) as staging:
            fixture_catalog = Path(staging) / "catalog.sqlite"
            with closing(sqlite3.connect(fixture_catalog)) as target, target:
                for (sql,) in source.execute(
                    "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL "
                    "AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'trigger' THEN 2 ELSE 1 END, rowid"
                ):
                    target.execute(sql)

                for table, condition in (
                    ("companies", "cik IN (SELECT cik FROM filings WHERE accession IN (?, ?))"),
                    ("filings", "accession IN (?, ?)"),
                    ("documents", "accession IN (?, ?)"),
                ):
                    for row in source.execute(f"SELECT * FROM {table} WHERE {condition}", ACCESSIONS):
                        values = dict(row)
                        if table == "documents":
                            values["raw_path"] = pages.get((row["accession"], row["filename"]))
                        placeholders = ", ".join("?" for _ in values)
                        target.execute(f"INSERT INTO {table} VALUES ({placeholders})", tuple(values.values()))

            for original, destination in copies:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, destination)
            fixture_catalog.replace(out / "catalog.sqlite")


def check_fixtures(out: Path) -> None:
    paths = {
        "ROOT": out,
        "CATALOG": out / "catalog.sqlite",
        "PINS": out / "page_readings.jsonl",
        "PIN_LOG": out / "pins.jsonl",
        "AUDIT": out / "check_extraction",
    }
    original = {name: getattr(check_extraction, name) for name in paths}
    try:
        for name, path in paths.items():
            setattr(check_extraction, name, path)

        pin_args = argparse.Namespace(reason="Pin the two S1 fixture filings", repin=False)
        if check_extraction.run_pin(pin_args, datetime.now(UTC)) != 0:
            raise SystemExit("S1 fixture pinning failed")

        check_args = argparse.Namespace(extractions=out / "extractions", limit=None)
        if check_extraction.run_check(check_args, datetime.now(UTC)) != 0:
            raise SystemExit("S1 fixture extraction check failed")

        runs = (paths["AUDIT"] / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        summary = json.loads(runs[-1]).get("summary", {})
        if summary.get("met") is not True or summary.get("filings") != 2:
            raise SystemExit("S1 fixture extraction check must pass for exactly two filings")
    finally:
        for name, path in original.items():
            setattr(check_extraction, name, path)


def write_manifest(out: Path) -> None:
    manifest = out / "MANIFEST.json"
    files = {}
    for path in out.rglob("*"):
        if path in (manifest, out / "record.json") or not path.is_file():
            continue
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        files[path.relative_to(out).as_posix()] = {"sha256": digest, "size": path.stat().st_size}

    manifest.write_text(
        json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"), help="source data directory")
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures/s1"), help="fixture directory")
    args = parser.parse_args()
    out = args.out.resolve()
    for name in ("extractions", "pages", "check_extraction"):
        try:
            shutil.rmtree(out / name)
        except FileNotFoundError:
            pass
    for name in ("catalog.sqlite", "page_readings.jsonl", "pins.jsonl", "MANIFEST.json"):
        (out / name).unlink(missing_ok=True)

    copy_fixtures(args.data, out)
    check_fixtures(out)
    write_manifest(out)


if __name__ == "__main__":
    main()
