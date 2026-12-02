"""McDonald's three first-reported EBITDA figures, from a filing store to the saved report."""
import asyncio
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import TreeBuilder

import httpx2

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import ask, canonical, facts, ledger, server_mcp, standin, store, tools  # noqa: E402

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
TOKEN = "made-up-s4-case-token"
QUESTION = "What was McDonald's EBITDA in each of its last three fiscal years?"
CLAIM_TEXT = "We calculated McDonald's EBITDA as "
ACCESSIONS = ("0000063908-24-000072", "0000063908-25-000012", "0000063908-26-000035")
FILED = ("2024-02-22", "2025-02-25", "2026-02-24")
OPERATING = "OperatingIncomeLoss"
PARTIAL = "DepreciationDepletionAndAmortization"
TOTAL = "DepreciationAndAmortization"
METRICS = ("operating_income", "depreciation_amortization")
LABELS = ("Operating income", "Depreciation and amortization")

# B5/C6/F1 checked totals and the two tagged statement cells in each original 10-K.
# Each input is (F-handle, USD, printed millions, block, row); current-year column is 1.
EXPECTED = (
    ("13624900000", ("F-551000e8f983d229", "11646700000", "11,646.7", 75, 20),
     ("F-fdf304d92aa5d6b6", "1978200000", "1,978.2", 87, 6)),
    ("13809000000", ("F-22e87695f4d45c10", "11712000000", "11,712", 75, 19),
     ("F-f5301d39e69447ba", "2097000000", "2,097", 87, 6)),
    ("14592000000", ("F-2fb226e177f8ac4e", "12393000000", "12,393", 69, 19),
     ("F-71725b26efe6daad", "2199000000", "2,199", 81, 6)),
)

# A portable slice of the three source filings for checkouts predating the B4 exports.
# Each statement row keeps its original block, row, first figure ordinal, and three
# printed annual columns (newest first). Both D&A rows really do have the same label.
STATEMENT_ROWS = (
    ((75, 20, 41, "11,646.7", "9,371.0", "10,356.0"),
     (75, 15, 29, "381.7", "370.4", "329.7"), (87, 6, 210, "1,978.2", "1,870.6", "1,868.1")),
    ((75, 19, 41, "11,712", "11,647", "9,371"),
     (75, 15, 29, "447", "382", "370"), (87, 6, 212, "2,097", "1,978", "1,871")),
    ((69, 19, 41, "12,393", "11,712", "11,647"),
     (69, 15, 29, "457", "447", "382"), (81, 6, 210, "2,199", "2,097", "1,978")),
)


def sec_url(accession, year):
    return (f"https://www.sec.gov/Archives/edgar/data/63908/{accession.replace('-', '')}/"
            f"mcd-{year}1231.htm")


def insert_slice(db, index):
    accession = ACCESSIONS[index]
    year = 2023 + index
    db.execute("""INSERT INTO filing (accession,ticker,form,filed,period_end,is_amendment,sec_url)
                  VALUES (?, 'MCD', '10-K', ?, ?, 0, ?)""",
               (accession, FILED[index], f"{year}-12-31", sec_url(accession, year)))
    db.execute("INSERT INTO unit VALUES (?, 'usd', ?, '[]', 'USD', 0)",
               (accession, '[["http://www.xbrl.org/2003/iso4217","USD"]]'))
    for tag, label, row_data in zip((OPERATING, PARTIAL, TOTAL), (LABELS[0], LABELS[1], LABELS[1]),
                                    STATEMENT_ROWS[index], strict=True):
        block, row, ordinal, *amounts = row_data
        db.execute("INSERT INTO cell VALUES (?, ?, ?, 0, 1, 1, ?)", (accession, block, row, label))
        for offset, printed in enumerate(amounts):
            position = 1 + 3 * offset
            period = year - offset
            value = str(int(Decimal(printed.replace(",", "")) * 1_000_000))
            db.execute("INSERT INTO cell VALUES (?, ?, ?, ?, 1, 1, ?)",
                       (accession, block, row, position, printed))
            db.execute("""INSERT INTO figure (accession,ordinal,block,row,position,name,unit_id,
                          visible,value,period_start,period_end,members)
                          VALUES (?, ?, ?, ?, ?, ?, 'usd', 1, ?, ?, ?, '[]')""",
                       (accession, ordinal + offset, block, row, position, "us-gaap:" + tag,
                        value, f"{period}-01-01", f"{period}-12-31"))
    # H16(d): recognise the income statement from its own undimensioned tags.
    block, op_row = STATEMENT_ROWS[index][0][:2]
    for tag, ordinal, row, position in (
        ("IncomeTaxExpenseBenefit", 56, op_row + 4, 1),
        ("NetIncomeLoss", 59 if index == 0 else 60, op_row + 5, 2),
        ("EarningsPerShareDiluted", 65 if index == 0 else 66, op_row + 7, 2),
    ):
        db.execute("""INSERT INTO figure (accession,ordinal,block,row,position,name,members)
                      VALUES (?, ?, ?, ?, ?, ?, '[]')""",
                   (accession, ordinal, block, row, position, "us-gaap:" + tag))
    store.derive_facts(db, accession)


def build_fixture(db):
    store.create_schema(db)
    for index, accession in enumerate(ACCESSIONS):
        path = ROOT / "tests" / "fixtures" / "s4" / "facts" / f"{accession}.json"
        if not path.is_file():
            insert_slice(db, index)
            continue
        export = json.loads(path.read_text(encoding="utf-8"))
        tables = {"filing": [export["filing"]], "fact": export["facts"], **export["printed"]}
        for table in ("filing", "fact", "fact_figure", "figure", "cell"):
            rows = tables[table]
            if rows:
                columns = [col[1] for col in db.execute(f"PRAGMA table_info({table})")]
                db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})",
                               ([row[col] for col in columns] for row in rows))


@asynccontextmanager
async def in_process_client(app, headers):
    """Use the stand-in's MCP client and the real ASGI app without a listening socket."""
    incoming = asyncio.Queue()
    outgoing = asyncio.Queue()
    await incoming.put({"type": "lifespan.startup"})
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(app({"type": "lifespan"}, incoming.get, outgoing.put))
        started = await asyncio.wait_for(outgoing.get(), 5)
        if started["type"] != "lifespan.startup.complete":
            raise RuntimeError(started)
        try:
            async with httpx2.AsyncClient(headers=headers, transport=httpx2.ASGITransport(app=app)) as client:
                yield client
        finally:
            await incoming.put({"type": "lifespan.shutdown"})


def calc_handle(item):
    fields = {key: v for key, v in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canonical(fields)).hexdigest()[:16]


def script(indices, period_end=None):
    args = {"tickers": ["MCD"], "metric": "ebitda", "span": "year"}
    if period_end:
        args["period_end"] = period_end
    claims = [{"type": "claim", "parts": [
        {"text": CLAIM_TEXT}, {"ref": f"$handle:0:{index}"}, {"text": "."},
    ]} for index in indices]
    reply = ({"sections": [{"kind": "figures", "blocks": claims}], "not_found": []} if claims else
             {"sections": [], "not_found": [{"reason": "metric not available", "subject": "MCD"}]})
    return {"calls": [{"tool": "get_facts", "arguments": args}], "reply": reply}


class OmitCompletedCall(standin.ScriptedProvider):
    def create_response(self, request):
        response = super().create_response(request)
        response["output"] = [item for item in response["output"] if item["type"] != "mcp_call"]
        return response


class ReportHTML(HTMLParser):
    """Read visible paragraphs, table cells and links without depending on CSS classes."""
    def __init__(self, html):
        super().__init__()
        self.builder = TreeBuilder()
        self.builder.start("root", {})
        self.feed(html)
        self.close()
        self.builder.end("root")
        self.root = self.builder.close()

    def handle_starttag(self, tag, attrs):
        self.builder.start(tag, dict(attrs))
        if tag in self.void_elements:
            self.builder.end(tag)

    def handle_endtag(self, tag):
        if tag not in self.void_elements:
            self.builder.end(tag)

    void_elements = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                     "meta", "param", "source", "track", "wbr"}

    def handle_data(self, data):
        self.builder.data(data)

    def table_rows(self, column):
        for table in self.root.iter("table"):
            rows = list(table.iter("tr"))
            if not rows:
                continue
            heads = [visible(head) for head in rows[0].findall("th")]
            if column in heads:
                return [dict(zip(heads, row.findall("td"), strict=True)) for row in rows[1:]]
        return []


def plain_claim(document, index):
    return [p for p in document.root.iter("p") if visible(p).startswith(CLAIM_TEXT)][index]


def usd(dollars):
    """A USD amount as the report prints it: $13.6B, $456.0M, or the whole amount."""
    amount = abs(Decimal(dollars))
    for size, letter in ((10 ** 9, "B"), (10 ** 6, "M")):
        if amount >= size:
            return f"${(amount / size).quantize(Decimal('0.1'), rounding=ROUND_HALF_EVEN)}{letter}"
    return f"${amount:,}"


def visible(element):
    return " ".join("".join(element.itertext()).split())


class McDonaldsEbitdaCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "store.sqlite"
        with closing(sqlite3.connect(self.store)) as db, db:
            build_fixture(db)
        self.ledger = ledger.Ledger(self.root / "ledger.sqlite")

    def ask_case(self, question, provider):
        app = server_mcp.build_app(self.store, self.ledger, TOKEN, clock=lambda: NOW)
        with patch.object(standin, "create_mcp_http_client",
                          side_effect=lambda headers: in_process_client(app, headers)):
            result = ask.ask(question, tools.Scope(("MCD",), ("10-K",)), "mcd-case", provider,
                             self.store, self.ledger, self.root, "http://127.0.0.1/mcp", TOKEN,
                             {"max_tool_calls": 8, "max_result_chars": 24000,
                              "instructions_version": "s4-1", "model": "stand-in"}, now=lambda: NOW)
        self.assertEqual(provider.calls, 1)
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual(len(entries), 1, result.get("failure"))
        entry = entries[0]
        self.assertEqual(entry["disposition"], "served", entry["payload"])
        payload = json.loads(entry["payload"])
        self.assertEqual((entry["sequence"], payload["tool"], payload["left_out"]), (1, "get_facts", None))
        self.assertEqual(result["status"], "ok", result.get("failure"))
        self.assertEqual(result["instructions_version"], "s4-1")
        self.assertEqual(len(result["ledger"]), 1)
        self.assertEqual(result["ledger"][0]["handles"], entry["handles"])
        self.saved = self.root / f"{result['question_id']}.json"
        self.assertEqual(json.loads(self.saved.read_text(encoding="utf-8")), result)
        return result, payload["items"]

    def render(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is required to render the saved case")
        renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
        js = f"""
import {{readFileSync}} from 'node:fs';
import {{renderReport, renderBody, lineageRows}} from {json.dumps(renderer)};
const record = JSON.parse(readFileSync(process.argv[1], 'utf8'));
process.stdout.write(JSON.stringify([renderReport(record), renderBody(record), lineageRows(record)]));
"""
        run = subprocess.run([node, "--input-type=module", "-e", js, str(self.saved)],
                             text=True, capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        plain, body, lineage = json.loads(run.stdout)
        return ReportHTML(plain), ReportHTML(body), lineage

    def test_one_question_crosses_tools_receipt_check_record_and_report(self):
        # The three exports cover 2021–2025. The stand-in cites the last three.
        result, items = self.ask_case(QUESTION, standin.ScriptedProvider(script((2, 3, 4))))
        self.assertEqual([item["period_end"] for item in items], [f"{y}-12-31" for y in range(2021, 2026)])
        self.assertEqual(result["outcome"], "answered")
        self.assertEqual(result["unavailable"], [])
        self.assertEqual(result["rejected"], [])
        entry = result["ledger"][0]
        self.assertIs(entry["matched"], True)
        self.assertEqual(entry["arguments"], {"tickers": ["MCD"], "metric": "ebitda", "span": "year"})
        self.assertEqual(entry["handles"], [item["handle"] for item in items])
        self.assertEqual(len(result["sections"]), 1)
        blocks = result["sections"][0]["blocks"]
        self.assertEqual([b["parts"][1]["ref"] for b in blocks], [i["handle"] for i in items[-3:]])
        plain, body, lineage = self.render()
        figures = body.table_rows("Value source")
        lineage_table = body.table_rows("Evidence")
        self.assertEqual([len(x) for x in (figures, lineage, lineage_table)], [3, 3, 3])
        self.assertIn("Computed figures are our arithmetic on the filing's tagged figures. "
                      "They are not the company's own adjusted measures.", visible(body.root))
        for document in (plain, body):
            # A loose partial amount in a note or table would escape a check of the claims alone.
            self.assertNotRegex(visible(document.root), r"(?<![\w.,-])457(?:,000,000|000000)?(?![\w,])")

        for i, (value, operating, depreciation) in enumerate(EXPECTED):
            year = 2023 + i
            with self.subTest(year=year):
                start, end = f"{year}-01-01", f"{year}-12-31"
                accession, filed = ACCESSIONS[i], FILED[i]
                url = sec_url(accession, year)
                item = items[-3:][i]
                display = f"{int(value):,}"
                inputs = [{"role": "plus", "metric": metric, "handle": source[0], "value": source[1]}
                          for metric, source in zip(METRICS, (operating, depreciation), strict=True)]
                expected = dict(kind="evidence", ticker="MCD", metric="ebitda", span="year",
                                period_start=start, period_end=end, unit="USD", value=value, rule="sum",
                                version=1, places=None, accession=accession, filed=filed, inputs=inputs,
                                basis="operating", label="EBITDA")
                self.assertEqual(item, dict(expected, handle=calc_handle(expected)))
                source_fields = dict(company="MCD", unit="USD", period_start=start, period_end=end,
                                     accession=accession, filed=filed, sec_url=url)
                recorded_inputs = []
                for metric, label, source in zip(METRICS, LABELS, (operating, depreciation), strict=True):
                    handle, dollars, printed, block, row = source
                    with closing(store.open_store(self.store)) as db:
                        stored = db.execute("""SELECT name, value, accession, period_start, period_end
                                               FROM fact WHERE fact_id=?""", (handle,)).fetchone()
                    tag = OPERATING if metric == METRICS[0] else TOTAL
                    self.assertEqual(stored, ("us-gaap:" + tag, dollars, accession, start, end))
                    fact = dict(source_fields, kind="fact", metric=metric, label=label, value=dollars,
                                display=printed, display_source="cell", scale="millions",
                                location={"block": block, "row": row, "position": 1})
                    recorded_inputs.append({"role": "plus", "metric": metric, "rendered": fact})
                self.assertEqual(blocks[i]["parts"][1]["rendered"],
                                 dict(source_fields, kind="calc", metric="ebitda", rule="sum", places=None,
                                      value=value, display=display, inputs=recorded_inputs,
                                      basis="operating", label="EBITDA"))

                printed_value = usd(value)
                for document in (plain, body):
                    claims = [p for p in document.root.iter("p") if visible(p).startswith(CLAIM_TEXT)]
                    self.assertEqual(len(claims), 3)
                    self.assertIn(printed_value, visible(claims[i]))
                    # The whole amount, the period and each input's printed label are in the
                    # hover title of the computed figure, in the plain report and in the body.
                    calc = next(e for e in claims[i].iter("span") if e.get("class") == "calc")
                    for text in (display + " USD", "computed by us", start, end):
                        self.assertIn(text, calc.get("title"))
                    for source, label in zip((operating, depreciation), LABELS, strict=True):
                        self.assertIn(f'printed as "{label}"', calc.get("title"))
                        self.assertIn(usd(source[1]), calc.get("title"))
                for source, label in zip((operating, depreciation), LABELS, strict=True):
                    # The plain report prints each input with its link; the fact's own title
                    # carries its printed label.
                    facts_with_link = [element for element in plain_claim(plain, i).iter()
                                       if any(a.get("href") == url and visible(a) == usd(source[1])
                                              for a in element.findall("a"))]
                    self.assertEqual(len(facts_with_link), 1, usd(source[1]))
                    self.assertIn(f'printed as "{label}"', facts_with_link[0].get("title"))
                self.assertIn("computed by us", visible(plain_claim(plain, i)))
                self.assertIn(start, visible(plain_claim(plain, i)))
                self.assertIn(end, visible(plain_claim(plain, i)))

                cells = figures[i]
                self.assertEqual(list(cells), ["Company", "Measure", "Period", "Value", "Value source",
                                               "Source", "Lineage"])
                for head, text in (("Company", "MCD"), ("Measure", "ebitda"), ("Period", f"{start} to {end}"),
                                   ("Value", printed_value), ("Value source", "computed by us")):
                    self.assertEqual(visible(cells[head]), text)
                self.assertEqual([a.get("href") for a in cells["Source"].iter("a")], [url])
                row = lineage[i]
                for key, wanted in dict(kind="computed figure", handle=item["handle"], **source_fields,
                                        metric="ebitda", display=display, value=value).items():
                    self.assertEqual(row[key], wanted)
                entries = row["inputs"].split("; ")
                self.assertEqual(len(entries), 2)
                for text, metric, label in zip(entries, METRICS, LABELS, strict=True):
                    self.assertTrue(text.startswith("plus " + metric + " "), text)
                    self.assertTrue(text.endswith(f'"{label}"'), text)  # G8(e) leaves the middle open.
                self.assertEqual(visible(lineage_table[i]["Inputs"]),
                                 "; ".join(f"plus {metric} {usd(source[1])}"
                                           for metric, source in zip(METRICS, (operating, depreciation), strict=True)))
                self.assertIn(accession, visible(lineage_table[i]["Filing"]))
                self.assertIn("computed figure", visible(lineage_table[i]["Evidence"]))

    def test_incomplete_first_filing_advances_both_inputs(self):
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE cell SET text='Depreciation and amortization including impairments' "
                       "WHERE accession=? AND block=87 AND row=6 AND position=0", (ACCESSIONS[0],))
            # Distinguish the labels of the two candidates in the first complete filing.
            db.execute("UPDATE cell SET text='Depreciation and amortization expense' "
                       "WHERE accession=? AND block=75 AND row=15 AND position=0", (ACCESSIONS[1],))
        result, items = self.ask_case("What was McDonald's EBITDA in fiscal 2023?",
                                     standin.ScriptedProvider(script((0,), "2023-12-31")))
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item["accession"], item["filed"], item["value"]),
                         (ACCESSIONS[1], FILED[1], "13625000000"))
        self.assertEqual([i["handle"] for i in item["inputs"]], ["F-4cfddc30d9a22279", "F-94c9b93c2a4f8e16"])
        recorded = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]["inputs"]
        self.assertEqual(recorded[1]["rendered"]["label"], LABELS[1])
        self.assertEqual(recorded[1]["rendered"]["location"], {"block": 87, "row": 6, "position": 4})

    def test_refused_largest_reports_its_cause_instead_of_serving_the_partial_line(self):
        label = "Depreciation and amortization including impairments"
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE cell SET text=? WHERE accession=? AND block=81 AND row=6 AND position=0",
                       (label, ACCESSIONS[-1]))
        result, items = self.ask_case("What was McDonald's EBITDA in fiscal 2025?",
                                     standin.ScriptedProvider(script((), "2025-12-31")))
        reason = f'inputs missing: depreciation_amortization (label mismatch: "{label}")'
        status = dict(ticker="MCD", metric="ebitda", span="year", period_end="2025-12-31", status=reason)
        self.assertEqual(items, [dict(status, kind="status")])
        self.assertEqual(result["unavailable"], [dict(status, sequence=1)])
        self.assertIs(result["ledger"][0]["matched"], True)
        self.assertEqual(result["ledger"][0]["handles"], [])
        self.assertEqual((result["outcome"], result["sections"]), ("not_found", []))
        _, body, lineage = self.render()
        self.assertEqual(lineage, [])
        self.assertIn("Not available, and why", [visible(h) for h in body.root.iter("h2")])
        rows = body.table_rows("Why")
        self.assertEqual(len(rows), 1)
        self.assertEqual([visible(rows[0][c]) for c in ("Company", "Metric", "Why", "Call")],
                         ["MCD", "ebitda", reason, "1"])
        self.assertIn("2025-12-31", visible(rows[0]["Period"]))

    def assert_rejected(self, result, item, reason):
        self.assertEqual((result["outcome"], result["sections"]), ("not_found", []))
        self.assertEqual(len(result["rejected"]), 1)
        rejected = result["rejected"][0]
        self.assertEqual((rejected["reason"], rejected["parts"][1]["ref"]), (reason, item["handle"]))
        plain, body, lineage = self.render()
        self.assertEqual(lineage, [])
        self.assertEqual(body.table_rows("As printed"), [])
        for document in (plain, body):
            self.assertNotIn(f"{int(item['value']):,} USD", visible(document.root))

    def test_matched_rehashed_wrong_sum_is_rejected(self):
        get_facts = facts.get_facts

        def wrong_sum(*args, **kwargs):
            items = get_facts(*args, **kwargs)
            items[0]["value"] = "14592000001"
            items[0]["handle"] = calc_handle(items[0])
            return items

        with patch.object(facts, "get_facts", side_effect=wrong_sum):
            result, items = self.ask_case("What was McDonald's EBITDA in fiscal 2025?",
                                         standin.ScriptedProvider(script((0,), "2025-12-31")))
        self.assertIs(result["ledger"][0]["matched"], True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["handle"], calc_handle(items[0]))
        self.assertEqual([i["value"] for i in items[0]["inputs"]], ["12393000000", "2199000000"])
        self.assert_rejected(result, items[0], "calculation_mismatch")

    def test_equivalent_decimal_input_still_renders_its_printed_cell(self):
        # RD7 compares decimals. These bytes differ from the stored whole-dollar spelling.
        get_facts = facts.get_facts

        def equivalent_input(*args, **kwargs):
            items = get_facts(*args, **kwargs)
            items[0]["inputs"][0]["value"] += ".0"
            items[0]["handle"] = calc_handle(items[0])
            return items

        with patch.object(facts, "get_facts", side_effect=equivalent_input):
            result, items = self.ask_case("What was McDonald's EBITDA in fiscal 2023?",
                                         standin.ScriptedProvider(script((0,), "2023-12-31")))
        self.assertEqual(items[0]["inputs"][0]["value"], "11646700000.0")
        self.assertEqual(result["outcome"], "answered")
        calc = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        fact = calc["inputs"][0]["rendered"]
        self.assertIsNotNone(fact)
        self.assertEqual((fact["display"], fact["scale"], fact["label"]),
                         ("11,646.7", "millions", "Operating income"))
        self.assertEqual(fact["location"], {"block": 75, "row": 20, "position": 1})

    def test_served_sum_without_completed_receipt_is_rejected(self):
        result, items = self.ask_case("What was McDonald's EBITDA in fiscal 2025?",
                                     OmitCompletedCall(script((0,), "2025-12-31")))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["value"], "14592000000")
        self.assertEqual(result["ledger"][0]["handles"], [items[0]["handle"]])
        self.assertIs(result["ledger"][0]["matched"], False)
        self.assert_rejected(result, items[0], "unknown_reference")


if __name__ == "__main__":
    unittest.main()
