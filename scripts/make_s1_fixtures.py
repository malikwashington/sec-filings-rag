"""Copy the two NVIDIA filings used by the S1 fixtures."""

import argparse
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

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
            destination = out / "pages" / accession / raw.name
            pages[accession, page["filename"]] = os.path.relpath(destination, ROOT)
            extraction = Path("extractions") / "run3" / f"{accession}.json"
            copies.extend(((raw, destination), (data / extraction, out / extraction)))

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
                            page_path = pages.get((row["accession"], row["filename"]))
                            if page_path is not None:
                                values["raw_path"] = page_path
                        placeholders = ", ".join("?" for _ in values)
                        target.execute(f"INSERT INTO {table} VALUES ({placeholders})", tuple(values.values()))

            for original, destination in copies:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, destination)
            fixture_catalog.replace(out / "catalog.sqlite")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"), help="source data directory")
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures/s1"), help="fixture directory")
    args = parser.parse_args()
    copy_fixtures(args.data, args.out.resolve())


if __name__ == "__main__":
    main()
