import hashlib
import json
import os
import sqlite3
import sys
import time
import zlib
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from filingqa import canonical, search
from filingqa.units import read_units

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_extraction
import page_truth


def use_root(root: Path) -> None:
    catalog = root / "data" / "catalog.sqlite"
    if not catalog.is_file():
        raise ValueError(f"no catalog under {root}")

    audit = root / "audit"
    check_extraction.ROOT = root
    check_extraction.CATALOG = catalog
    check_extraction.AUDIT = audit / "check_extraction"
    check_extraction.PINS = audit / "page_readings.jsonl"
    check_extraction.PIN_LOG = audit / "pins.jsonl"


def select_accessions(tickers: Sequence[str] | None = None) -> list[str]:
    if tickers is not None and not tickers:
        raise ValueError("no tickers")

    _, candidates = check_extraction.expected_accessions()
    if tickers is None:
        return sorted(candidates)

    requested = set(tickers)
    matched = set()
    selected = []
    with closing(open_store(check_extraction.CATALOG)) as catalog:
        rows = catalog.execute(
            """SELECT f.accession, c.tickers
               FROM filings AS f JOIN companies AS c USING (cik)"""
        )
        for accession, company_tickers in rows:
            if accession in candidates:
                matches = requested.intersection(company_tickers.split(","))
                if matches:
                    selected.append(accession)
                    matched.update(matches)

    unknown = [ticker for ticker in tickers if ticker not in matched]
    if unknown:
        raise ValueError(f"unknown ticker: {', '.join(unknown)}")
    return sorted(selected)


def create_schema(db: sqlite3.Connection) -> None:
    statements = (
        """CREATE TABLE company (
            ticker TEXT NOT NULL,
            name TEXT NOT NULL,
            PRIMARY KEY (ticker, name)
        )""",
        """CREATE TABLE filing (
            accession TEXT NOT NULL PRIMARY KEY,
            ticker TEXT,
            form TEXT,
            filed TEXT,
            period_end TEXT,
            is_amendment INTEGER,
            sec_url TEXT,
            page_sha256 TEXT,
            extraction_sha256 TEXT
        )""",
        """CREATE TABLE block (
            accession TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('prose', 'table')),
            text TEXT,
            PRIMARY KEY (accession, ordinal)
        )""",
        """CREATE TABLE row (
            accession TEXT NOT NULL,
            block INTEGER NOT NULL,
            row INTEGER NOT NULL,
            PRIMARY KEY (accession, block, row)
        )""",
        """CREATE TABLE cell (
            accession TEXT NOT NULL,
            block INTEGER NOT NULL,
            row INTEGER NOT NULL,
            position INTEGER NOT NULL,
            colspan INTEGER,
            rowspan INTEGER,
            text TEXT,
            PRIMARY KEY (accession, block, row, position)
        )""",
        """CREATE TABLE figure (
            accession TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            block INTEGER,
            row INTEGER,
            position INTEGER,
            list_position INTEGER,
            name TEXT,
            unit_id TEXT,
            visible INTEGER,
            value TEXT,
            skip TEXT,
            period_start TEXT,
            period_end TEXT,
            members TEXT,
            PRIMARY KEY (accession, ordinal)
        )""",
        """CREATE TABLE unit (
            accession TEXT NOT NULL,
            unit_id TEXT NOT NULL,
            numerator TEXT,
            denominator TEXT,
            label TEXT,
            conflict INTEGER,
            PRIMARY KEY (accession, unit_id)
        )""",
        """CREATE TABLE fact (
            fact_id TEXT NOT NULL PRIMARY KEY,
            accession TEXT NOT NULL,
            name TEXT,
            numerator TEXT,
            denominator TEXT,
            unit_label TEXT,
            period_start TEXT,
            period_end TEXT,
            span TEXT,
            members TEXT,
            value TEXT,
            conflict INTEGER
        )""",
        "CREATE INDEX fact_by_name ON fact (name, span, period_end)",
        """CREATE TABLE fact_figure (
            fact_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            PRIMARY KEY (fact_id, ordinal)
        )""",
        """CREATE TABLE passage (
            passage_id TEXT NOT NULL PRIMARY KEY,
            accession TEXT NOT NULL,
            block INTEGER NOT NULL,
            start INTEGER NOT NULL,
            end INTEGER NOT NULL,
            text_key TEXT
        )""",
        "CREATE INDEX passage_by_key ON passage (text_key)",
        """CREATE VIRTUAL TABLE passage_fts USING fts5(passage_id UNINDEXED, text)""",
        """CREATE TABLE meta (
            key TEXT NOT NULL PRIMARY KEY,
            value TEXT
        )""",
    )
    for statement in statements:
        db.execute(statement)


def insert_extraction(db, accession: str, extraction: dict) -> None:
    locations = {}
    for block_ordinal, block in enumerate(extraction["blocks"]):
        db.execute(
            "INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, ?, ?)",
            (accession, block_ordinal, block["kind"], block.get("text")),
        )
        if block["kind"] == "prose":
            for list_position, ordinal in enumerate(block["figures"]):
                locations[ordinal] = (block_ordinal, None, None, list_position)
            continue

        for row_ordinal, row in enumerate(block["rows"]):
            db.execute(
                "INSERT INTO row (accession, block, row) VALUES (?, ?, ?)",
                (accession, block_ordinal, row_ordinal),
            )
            for position, cell in enumerate(row):
                db.execute(
                    """INSERT INTO cell (accession, block, row, position, colspan, rowspan, text)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (accession, block_ordinal, row_ordinal, position,
                     cell["colspan"], cell["rowspan"], cell["text"]),
                )
                for list_position, ordinal in enumerate(cell["figures"]):
                    locations[ordinal] = (block_ordinal, row_ordinal, position, list_position)

    for figure in extraction["figures"]:
        ordinal = figure["ordinal"]
        block_ordinal, row_ordinal, position, list_position = locations.get(
            ordinal, (None, None, None, None)
        )
        db.execute(
            """INSERT INTO figure (
                   accession, ordinal, block, row, position, list_position, name, unit_id, visible,
                   value, skip, period_start, period_end, members
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (accession, ordinal, block_ordinal, row_ordinal, position, list_position,
             figure["name"], figure["unit"], int(figure["visible"]),
             figure["value"], figure["skip"], figure["period_start"], figure["period_end"],
             canonical(figure["members"]).decode("utf-8")),
        )


def derive_facts(db, accession: str) -> None:
    groups = {}
    for ordinal, name, members, numerator, denominator, start, end, label, value, place, printed in db.execute(
        """SELECT f.ordinal, f.name, CAST(f.members AS TEXT),
                  CAST(u.numerator AS TEXT), CAST(u.denominator AS TEXT),
                  f.period_start, f.period_end, u.label, f.value,
                  CASE WHEN f.row IS NOT NULL THEN 'table'
                       WHEN f.block IS NOT NULL THEN 'prose' END,
                  c.text
           FROM figure AS f JOIN unit AS u USING (accession, unit_id)
           LEFT JOIN cell AS c ON c.accession = f.accession AND c.block = f.block
                              AND c.row = f.row AND c.position = f.position
           WHERE f.accession = ? AND f.value IS NOT NULL AND f.period_end IS NOT NULL
             AND u.conflict = 0
           ORDER BY f.ordinal""",
        (accession,),
    ):
        key = (name, members, numerator, denominator, start, end)
        groups.setdefault(key, []).append((ordinal, label, value, place, printed))

    for (name, members, numerator, denominator, start, end), figures in groups.items():
        identity = [
            accession, name, json.loads(members),
            [json.loads(numerator), json.loads(denominator)], start, end,
        ]
        fact_id = "F-" + hashlib.sha256(canonical(identity)).hexdigest()[:16]
        if start is None:
            span = "instant"
        else:
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if 80 <= days <= 100:
                span = "quarter"
            elif 350 <= days <= 380:
                span = "year"
            else:
                span = "other"

        _, label, value, _, _ = figures[0]
        first_value = Decimal(value)
        conflict = any(Decimal(other_value) != first_value for _, _, other_value, _, _ in figures[1:])
        if conflict:
            settled = _table_value_with_rounded_prose(figures)
            if settled is not None:
                label, value = settled
                conflict = False
        db.execute(
            """INSERT INTO fact (fact_id, accession, name, numerator, denominator, unit_label,
                                 period_start, period_end, span, members, value, conflict)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (fact_id, accession, name, numerator, denominator, label,
             start, end, span, members, None if conflict else value, int(conflict)),
        )
        db.executemany(
            "INSERT INTO fact_figure (fact_id, ordinal) VALUES (?, ?)",
            ((fact_id, ordinal) for ordinal, _, _, _, _ in figures),
        )


def _printed_exponent(value: str, text: str | None) -> int:
    """The exponent of the last digit a table cell prints, in the fact's units.

    "2,089" holding 2089000 prints to the thousand: 3. When the cell text is
    not just the number (or is missing), the value is taken as printed in
    full, so no rounding is assumed.
    """
    whole = Decimal(value)
    number = (text or "").strip().replace(",", "").replace("$", "").strip()
    if number.startswith("(") and number.endswith(")"):
        number = number[1:-1].strip()
    try:
        printed = Decimal(number)
    except InvalidOperation:
        printed = None
    if printed is not None and printed.is_finite():
        sign, digits, exponent = printed.as_tuple()
        for shift in (0, 3, 6, 9):
            # Shifting the exponent avoids rounding through the decimal context.
            if Decimal((0, digits, exponent + shift)) == abs(whole):
                return exponent + shift
    return whole.as_tuple().exponent


def _table_value_with_rounded_prose(figures):
    """The (label, value) of a fact whose figures disagree only by rounding.

    A statement prints "2,104" while the text says "$2.1 billion", or prints
    "2,089" (thousands) while the text says 2,089,231: each pair is tagged as
    one fact. Every table figure must give the same value, and every other
    figure must be visible prose that agrees with it once the more precise of
    the two is rounded to the other's precision: the prose's last non-zero
    digit, or the last digit the table cell prints. The fact keeps the table
    value. Anything else, including two table figures that differ, is a real
    conflict and gives None.
    """
    table = [(label, value, printed) for _, label, value, place, printed in figures if place == "table"]
    if not table or any(Decimal(value) != Decimal(table[0][1]) for _, value, _ in table):
        return None
    exact = Decimal(table[0][1])
    table_precision = min(_printed_exponent(value, printed) for _, value, printed in table)
    for _, _, value, place, _ in figures:
        if place == "table":
            continue
        if place != "prose":
            return None
        other = Decimal(value)
        if other == exact:
            continue
        precision = other.normalize().as_tuple().exponent
        # The coarser figure must be the finer one rounded: within half a unit of its last digit.
        coarser = max(precision, table_precision)
        if precision == table_precision or 2 * abs(exact - other) > Decimal(1).scaleb(coarser):
            return None
    return table[0][:2]


def rebuild(db: sqlite3.Connection, accession: str) -> dict:
    references = {}
    for block, row, position, ordinal in db.execute(
        """SELECT block, row, position, ordinal FROM figure
           WHERE accession = ? AND block IS NOT NULL
           ORDER BY block, row, position, list_position""",
        (accession,),
    ):
        references.setdefault((block, row, position), []).append(ordinal)

    blocks = {}
    for ordinal, kind, text in db.execute(
        "SELECT ordinal, kind, text FROM block WHERE accession = ? ORDER BY ordinal",
        (accession,),
    ):
        if kind == "prose":
            blocks[ordinal] = {
                "kind": kind, "text": text, "figures": references.get((ordinal, None, None), []),
            }
        else:
            blocks[ordinal] = {"kind": kind, "rows": []}

    rows = {}
    for block, row in db.execute(
        "SELECT block, row FROM row WHERE accession = ? ORDER BY block, row",
        (accession,),
    ):
        cells = []
        rows[block, row] = cells
        blocks[block]["rows"].append(cells)

    for block, row, position, colspan, rowspan, text in db.execute(
        """SELECT block, row, position, colspan, rowspan, text FROM cell
           WHERE accession = ? ORDER BY block, row, position""",
        (accession,),
    ):
        rows[block, row].append({
            "text": text,
            "colspan": colspan,
            "rowspan": rowspan,
            "figures": references.get((block, row, position), []),
        })

    figures = []
    for ordinal, name, unit, visible, value, skip, period_start, period_end, members in db.execute(
        """SELECT ordinal, name, unit_id, visible, value, skip, period_start, period_end, members
           FROM figure WHERE accession = ? ORDER BY rowid""",
        (accession,),
    ):
        figures.append({
            "ordinal": ordinal,
            "name": name,
            "unit": unit,
            "visible": bool(visible),
            "value": value,
            "skip": skip,
            "period_start": period_start,
            "period_end": period_end,
            "members": json.loads(members),
        })

    return {"blocks": list(blocks.values()), "figures": figures}


def open_store(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)


def fingerprint(path: Path) -> str:
    with path.open("rb") as store_file:
        return hashlib.file_digest(store_file, "sha256").hexdigest()


_fingerprints: dict[Path, tuple[tuple[int, int, int], str]] = {}
_fingerprint_lock = Lock()


def _fingerprint_stamp(path: Path) -> tuple[int, int, int]:
    status = path.stat()
    return status.st_size, status.st_mtime_ns, status.st_ino


def cached_fingerprint(path: str | Path) -> str:
    absolute = Path(path).absolute()
    with _fingerprint_lock:
        try:
            before = _fingerprint_stamp(absolute)
        except OSError:
            _fingerprints.pop(absolute, None)
            raise

        cached = _fingerprints.get(absolute)
        if cached is not None and cached[0] == before:
            return cached[1]

        _fingerprints.pop(absolute, None)
        value = fingerprint(absolute)
        try:
            after = _fingerprint_stamp(absolute)
        except OSError:
            return value
        if before == after:
            _fingerprints[absolute] = before, value
        return value


class LoadRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _scan_extractions(
    extractions: Path, allow: Sequence[str]
) -> tuple[str, dict[str, tuple[str, bytes]], dict[str, str]]:
    if not allow:
        raise LoadRefused("empty_allowlist")

    allowlisted = set(allow)
    retained = {}
    accessions, catalog = check_extraction.expected_accessions()
    listing = check_extraction.Listing()
    for accession in accessions:
        path = extractions / f"{accession}.json"
        if accession not in catalog or not path.is_file():
            continue
        raw = path.read_bytes()
        listing.add(accession, raw)
        if accession in allowlisted:
            retained[accession] = (hashlib.sha256(raw).hexdigest(), zlib.compress(raw, 1))

    if allowlisted - retained.keys():
        raise LoadRefused("not_in_listing")
    return listing.hexdigest(), retained, catalog


def load(
    extractions: Path, out: Path, allow: Sequence[str],
    progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    started = time.perf_counter()
    extractions_sha256, retained, page_paths = _scan_extractions(extractions, allow)
    try:
        runs = (check_extraction.AUDIT / "runs.jsonl").read_bytes()
    except FileNotFoundError:
        raise LoadRefused("no_passing_run") from None

    for line in reversed(runs.split(b"\n")):
        try:
            run = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(run, dict):
            continue
        summary = run.get("summary")
        if (
            run.get("status") == "completed"
            and "limit" in run and run["limit"] is None
            and run.get("extractions_sha256") == extractions_sha256
            and "pins_sha256" in run
            and isinstance(summary, dict)
            and summary.get("met") is True
            and summary.get("unchecked") == 0
        ):
            break
    else:
        raise LoadRefused("no_passing_run")

    pins, pins_sha256 = check_extraction.trusted_pins()
    if run["pins_sha256"] != pins_sha256:
        raise LoadRefused("pins_changed")

    company_rows = set()
    filing_rows = []
    unit_rows = []
    accessions = tuple(retained)
    sorted_accessions = sorted(accessions)
    total = len(sorted_accessions)
    with closing(open_store(check_extraction.CATALOG)) as catalog:
        for accession in accessions:
            page = check_extraction.read_page_bytes(check_extraction.ROOT / page_paths[accession])
            page_sha256 = hashlib.sha256(page).hexdigest()
            if page_sha256 != pins[accession]["page_sha256"]:
                raise LoadRefused("page_changed")

            for unit_id, unit in read_units(page).items():
                numerator = [[measure.namespace, measure.local] for measure in unit.numerator]
                denominator = [[measure.namespace, measure.local] for measure in unit.denominator]
                unit_rows.append((
                    accession, unit_id, canonical(numerator).decode("utf-8"),
                    canonical(denominator).decode("utf-8"), unit.label(), int(unit.conflict),
                ))

            tickers, name, form, filed, period_end, is_amendment, sec_url = catalog.execute(
                """SELECT c.tickers, c.name, f.form, f.filing_date, f.period_of_report,
                          f.is_amendment, f.source_url
                   FROM filings AS f JOIN companies AS c USING (cik)
                   WHERE f.accession = ?""",
                (accession,),
            ).fetchone()
            ticker = tickers.partition(",")[0]
            if name and name.strip():
                company_rows.add((ticker, name))
            filing_rows.append((
                accession, ticker, form, filed, period_end, is_amendment, sec_url,
                page_sha256, retained[accession][0],
            ))

    with NamedTemporaryFile(dir=out.parent, prefix=f".{out.name}.", delete=False) as temporary:
        store_path = Path(temporary.name)

    try:
        with closing(sqlite3.connect(store_path)) as db, db:
            db.execute("BEGIN")
            create_schema(db)
            db.executemany("INSERT INTO company (ticker, name) VALUES (?, ?)", sorted(company_rows))
            db.executemany(
                """INSERT INTO filing (
                       accession, ticker, form, filed, period_end, is_amendment, sec_url,
                       page_sha256, extraction_sha256
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                filing_rows,
            )
            for done, accession in enumerate(sorted_accessions, start=1):
                extraction = json.loads(zlib.decompress(retained[accession][1]))
                insert_extraction(db, accession, extraction)
                rebuilt = rebuild(db, accession)
                reading_sha256 = page_truth.digest(check_extraction.canonical_extraction(rebuilt))
                if reading_sha256 != pins[accession]["reading_sha256"]:
                    raise LoadRefused("digest_mismatch")
                if rebuilt != extraction:
                    raise LoadRefused("order_mismatch")
                del retained[accession]
                if progress is not None:
                    progress(done, total, accession)

            db.executemany(
                """INSERT INTO unit (accession, unit_id, numerator, denominator, label, conflict)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                unit_rows,
            )
            for accession in sorted_accessions:
                derive_facts(db, accession)

            search.build_passages(db)

            db.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                (
                    ("store_version", "1"),
                    ("extractions_sha256", extractions_sha256),
                    ("pins_sha256", pins_sha256),
                    ("created", datetime.now(UTC).isoformat()),
                ),
            )
            rows = {
                table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in (
                    "filing", "block", "row", "cell", "figure", "unit", "fact", "fact_figure",
                    "passage", "passage_fts", "meta",
                )
            }
            filings_without_figures = [accession for (accession,) in db.execute(
                """SELECT accession FROM filing
                   WHERE NOT EXISTS (SELECT 1 FROM figure WHERE figure.accession = filing.accession)
                   ORDER BY accession"""
            )]
            conflicts = db.execute("SELECT COUNT(*) FROM fact WHERE conflict = 1").fetchone()[0]

        units = {accession: {} for accession in accessions}
        for accession, unit_id, _, _, label, _ in unit_rows:
            units[accession][unit_id] = label

        size = store_path.stat().st_size
        store_sha256 = fingerprint(store_path)
        os.replace(store_path, out)
    except BaseException:
        store_path.unlink(missing_ok=True)
        raise
    return {
        "filings": rows["filing"],
        "rows": rows,
        "seconds": time.perf_counter() - started,
        "bytes": size,
        "filings_without_figures": filings_without_figures,
        "units": units,
        "conflicts": conflicts,
        "store_sha256": store_sha256,
    }
