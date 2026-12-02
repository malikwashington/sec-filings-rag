import argparse
import gzip
import hashlib
import io
import json
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402

ISO4217 = "http://www.xbrl.org/2003/iso4217"
XBRLI = "http://www.xbrl.org/2003/instance"
CUSTOM = "http://example.test/custom"
ACC1 = "0001045810-25-000023"
ACC2 = "0001045810-26-000021"

UNIT_DECLARATIONS = """
<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="same_usd"><xbrli:measure>currency:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="U_MS_USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="USD_per_share"><xbrli:divide>
  <xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator>
  <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator>
</xbrli:divide></xbrli:unit>
<xbrli:unit id="customUSD"><xbrli:measure>custom:USD</xbrli:measure></xbrli:unit>
"""

LONG_PROSE = " ".join(
    f"Sentence {number} explains the company's operating context and its effect on reported performance."
    for number in range(40)
)


def _context(context_id, start, end, members=""):
    period = (
        f"<xbrli:instant>{end}</xbrli:instant>"
        if start is None
        else f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
    )
    return f'<xbrli:context id="{context_id}"><xbrli:period>{period}</xbrli:period>{members}</xbrli:context>'


def _figure(value, context, unit_id, name, scale=0, negative=False):
    """One inline-XBRL figure. A negative figure is written the way filings write it: the
    minus is the sign attribute and the page shows the digits in parentheses."""
    if not negative:
        return (f'<ix:nonFraction name="{name}" contextRef="{context}" unitRef="{unit_id}" '
                f'scale="{scale}">{value}</ix:nonFraction>')
    return (f'(<ix:nonFraction name="{name}" contextRef="{context}" unitRef="{unit_id}" '
            f'scale="{scale}" sign="-">{value}</ix:nonFraction>)')


def make_extraction(
    *,
    values=("120",),
    prior_values=("100",),
    unit_id="usd",
    unit_ids=None,
    scales=None,
    negative=False,
    name="us-gaap:Revenues",
    period_start="2025-01-27",
    period_end="2026-01-25",
    prior_period_start="2024-01-29",
    prior_period_end="2025-01-26",
    declarations=UNIT_DECLARATIONS,
    extra_header="",
    extra_body="",
    hidden=True,
    prose_text=LONG_PROSE,
):
    """Return (extract(page), page), with the extraction made by the real extractor.

    scales gives the scale attribute of each current-period figure (default 0) and negative
    writes them with sign="-" inside parentheses, so that a figure's value differs from its
    cell's text only through the page's own attributes."""
    contexts = "".join([
        _context("current", period_start, period_end),
        _context("prior", prior_period_start, prior_period_end),
    ])
    current_units = unit_ids if unit_ids is not None else (unit_id,) * len(values)
    if len(current_units) != len(values):
        raise ValueError("unit_ids and values must have the same length")
    current_scales = scales if scales is not None else (0,) * len(values)
    if len(current_scales) != len(values):
        raise ValueError("scales and values must have the same length")
    current = "".join(_figure(v, "current", u, name, scale, negative)
                      for v, u, scale in zip(values, current_units, current_scales))
    prior = "".join(_figure(v, "prior", unit_id, name) for v in prior_values)
    concealed = _figure("7", "current", unit_id, "us-gaap:HiddenFigure") if hidden else ""
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:iso4217="{ISO4217}" xmlns:currency="{ISO4217}"
 xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{declarations}{contexts}{extra_header}</ix:header>
<p>{prose_text}</p>
<table><tr></tr><tr><th>Metric</th><th>Current</th><th>Prior</th></tr>
<tr><td>Revenue</td><td>{current}</td><td>{prior}</td></tr></table>
<span hidden>{concealed}</span><p>End of the exhibit.</p>{extra_body}
</body></html>""".encode()
    return extract(page.decode()), page


def make_filing(accession=ACC1, *, extraction=None, page=None, ticker="NVDA",
                registrant="NVIDIA Corporation", form="10-K", filed="2026-02-25",
                period_end="2026-01-25", is_amendment=0, sec_url=None, **extraction_options):
    # period_end here is the catalog's period of report. It is not passed to make_extraction:
    # a test that needs the figures' period moved builds the extraction itself.
    if extraction is None and page is None:
        extraction, page = make_extraction(**extraction_options)
    elif extraction is None or page is None or extraction_options:
        raise ValueError("give both extraction and page, or extraction options only")
    return {
        "accession": accession,
        "extraction": extraction,
        "page": page,
        "ticker": ticker,
        "registrant": registrant,
        "form": form,
        "filed": filed,
        "period_end": period_end,
        "is_amendment": is_amendment,
        "sec_url": sec_url or f"https://www.sec.gov/Archives/edgar/data/1045810/{accession.replace('-', '')}/filing.htm",
    }


@contextmanager
def serve_asgi(app, path="/mcp"):
    """Serve an ASGI application with uvicorn on a loopback port and yield its address.
    uvicorn runs the lifespan protocol and keeps one event loop for all requests."""
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="critical", access_log=False, lifespan="on",
    ))
    thread = threading.Thread(target=server.run, name="s1-test-asgi", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise AssertionError("the in-process server did not start")
            time.sleep(0.005)
        host, port = server.servers[0].sockets[0].getsockname()[:2]
        yield f"http://{host}:{port}{path}"
    finally:
        server.should_exit = True
        thread.join(10)
        if thread.is_alive():
            raise AssertionError("the in-process server did not stop")


@dataclass(frozen=True)
class Corpus:
    root: Path
    catalog: Path
    pages: Path
    extractions: Path
    pins: Path
    pin_log: Path
    audit: Path
    accessions: tuple[str, ...]
    run: dict

    @contextmanager
    def patched(self):
        with mock.patch.multiple(
            ce,
            ROOT=self.root,
            CATALOG=self.catalog,
            PINS=self.pins,
            PIN_LOG=self.pin_log,
            AUDIT=self.audit,
        ):
            yield self

    @property
    def pins_sha256(self):
        return hashlib.sha256(self.pins.read_bytes()).hexdigest()


def make_corpus(tmp: Path, filings: list[dict | str]) -> Corpus:
    root = Path(tmp)
    pages = root / "pages"
    extractions = root / "extractions"
    audit = root / "audit" / "check_extraction"
    pins = root / "audit" / "page_readings.jsonl"
    pin_log = root / "audit" / "pins.jsonl"
    catalog = root / "catalog.sqlite"
    pages.mkdir(parents=True)
    extractions.mkdir()
    specs = [make_filing(item) if isinstance(item, str) else item for item in filings]

    with closing(sqlite3.connect(catalog)) as db, db:
        db.executescript("""
            CREATE TABLE companies (cik INTEGER PRIMARY KEY, name TEXT, tickers TEXT);
            CREATE TABLE filings (
                accession TEXT PRIMARY KEY, cik INTEGER, form TEXT, is_amendment INTEGER,
                filing_date TEXT, period_of_report TEXT, primary_document TEXT, source_url TEXT
            );
            CREATE TABLE documents (
                accession TEXT, raw_path TEXT, is_main INTEGER, status TEXT, filename TEXT
            );
        """)
        for spec in specs:
            accession = spec["accession"]
            cik = int(accession[:10])
            raw_path = f"pages/{accession}.htm.gz"
            filename = f"{accession}.htm"
            (root / raw_path).write_bytes(gzip.compress(spec["page"], mtime=0))
            (extractions / f"{accession}.json").write_bytes(
                json.dumps(spec["extraction"], sort_keys=True, ensure_ascii=False,
                           separators=(",", ":")).encode() + b"\n"
            )
            db.execute("INSERT OR IGNORE INTO companies VALUES (?, ?, ?)",
                       (cik, spec["registrant"], spec["ticker"]))
            db.execute("INSERT INTO filings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (accession, cik, spec["form"], spec["is_amendment"], spec["filed"],
                        spec["period_end"], filename, spec["sec_url"]))
            db.execute("INSERT INTO documents VALUES (?, ?, 1, 'fetched', ?)",
                       (accession, raw_path, filename))

    corpus = Corpus(root, catalog, pages, extractions, pins, pin_log, audit,
                    tuple(sorted(spec["accession"] for spec in specs)), {})
    with corpus.patched():
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            pinned = ce.run_pin(argparse.Namespace(reason="S1 test fixture", repin=False),
                                datetime(2026, 1, 1, tzinfo=UTC))
            checked = ce.run_check(argparse.Namespace(extractions=extractions, limit=None),
                                   datetime(2026, 1, 2, tzinfo=UTC))
        if pinned != 0 or checked != 0:
            raise AssertionError(f"fixture checker failed: pin={pinned}, check={checked}: {errors.getvalue()}")
    run = json.loads((audit / "runs.jsonl").read_text().splitlines()[-1])
    return Corpus(root, catalog, pages, extractions, pins, pin_log, audit,
                  tuple(sorted(spec["accession"] for spec in specs)), run)
