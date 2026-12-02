"""S7 report/graph front: the existing Node lineageCsv producer contract."""
import csv
import io
import json
import shutil
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NODE = shutil.which("node")
COLUMNS = (
    "n", "section", "claim", "handle", "kind", "company", "form", "filed", "accession", "sec_url", "link",
    "metric", "tag", "label", "period_start", "period_end", "unit", "value", "display", "scale", "display_source",
    "block", "row", "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments",
    "call_id", "call_recorded", "payload_sha256", "store_sha256", "inputs", "question_id",
    "document_sha256", "fetched_at", "extraction_sha256", "setup_fingerprint",
)
CITE_COLUMNS = (
    "section", "claim", "handle", "kind", "company", "form", "filed", "metric", "tag", "label",
    "period_start", "period_end", "unit", "value", "display", "scale", "display_source", "block", "row",
    "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments", "call_id",
    "call_recorded", "payload_sha256", "inputs",
)
FACT_ACC = "0001045810-26-000021"
QUOTE_ACC = "0003201213-25-000009"
CALC_ACC = "0000063908-25-000035"


def fixture_record():
    data = json.loads((ROOT / "tests/fixtures/s1/record.json").read_bytes())
    data["question_id"] = "q-s7-seam"
    data["store_sha256"] = "ab" * 32
    fact_part = data["sections"][0]["blocks"][0]["parts"][1]
    quote_part = data["sections"][0]["blocks"][1]["parts"][1]
    fact = fact_part["rendered"]
    quote = quote_part["rendered"]
    fact["label"] = '=Revenue, "as printed"\n(restated)'
    excerpt = "Export controls <!-- <script> and </script> in the filing."
    quote_part["ref"] = f"S-{QUOTE_ACC}/4@10-{10 + len(excerpt)}"
    quote.update(
        accession=QUOTE_ACC,
        filed="2026-03-01",
        quote=excerpt, context=excerpt, block=4, start=10, end=10 + len(excerpt),
        sec_url="https://www.sec.gov/Archives/edgar/data/3201213/000320121325000009/quote.htm",
        link="https://www.sec.gov/Archives/edgar/data/3201213/000320121325000009/quote.htm#:~:text=Export",
    )
    # The quotation still cites the filing even without a serving ledger entry.
    del data["ledger"][1]

    def input_fact(role, value, display, label):
        rendered = deepcopy(fact)
        rendered.update(value=value, display=display, label=label)
        return {"role": role, "metric": "revenue", "rendered": rendered}

    calc_ref = "C-s7-revenue-growth"
    calculated = {
        "kind": "calc", "value": "0.1000", "unit": "ratio", "display": "10.0%", "company": "NVDA",
        "metric": "revenue_growth", "rule": "growth", "places": 4,
        "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": CALC_ACC,
        "filed": "2026-02-24",
        "sec_url": "https://www.sec.gov/Archives/edgar/data/63908/000006390825000035/calc.htm",
        "inputs": [
            input_fact("current", "110", "110", "Revenue; Restated; overall"),
            input_fact("prior", "100", "100", "Revenue"),
        ],
    }
    data["sections"][0]["blocks"].append({"type": "claim", "parts": [
        {"text": "Growth, computed by us, was "}, {"ref": calc_ref, "rendered": calculated}, {"text": "."},
    ]})
    data["ledger"].append({
        "call_id": "call-s7-calc", "sequence": 3, "tool": "get_facts",
        "arguments": {"tickers": ["NVDA"], "metric": "revenue_growth"}, "disposition": "served",
        "payload_sha256": "33" * 32, "handles": [calc_ref], "matched": True,
        "admitted": "2026-11-30T19:00:04Z", "recorded": "2026-11-30T19:00:05Z",
    })
    sources = []
    for accession, served, canonical, extraction in (
        (QUOTE_ACC, "d2" * 32, "c2" * 32, "bb" * 32),
        (CALC_ACC, "d3" * 32, "c3" * 32, "cc" * 32),
        (FACT_ACC, "d1" * 32, "c1" * 32, "aa" * 32),
    ):
        sources.append({
            "accession": accession,
            "sec_url": next(part["rendered"]["sec_url"] for block in data["sections"][0]["blocks"]
                            for part in block["parts"] if part.get("rendered", {}).get("accession") == accession),
            "document_sha256": served, "document_canonical_sha256": canonical, "extraction_sha256": extraction,
            "fetched_at": None, "fetched_at_basis": None,
            "errors": {"fetched_at": "fetch time was not recorded when this corpus was fetched"},
        })
    data["provenance"] = {
        "v": 1, "setup": {"fingerprint": "f0" * 32, "parts": {}, "errors": {}}, "sources": sources,
    }
    return data


def failed_record():
    data = fixture_record()
    data.update(status="failed", failure="made-up failure", outcome=None)
    return data


def render_csv(record):
    program = """
        import {readFileSync} from 'node:fs';
        import {lineageCsv} from './web/report/render.mjs';
        const record = JSON.parse(readFileSync(0, 'utf8'));
        process.stdout.write(lineageCsv(record));
    """
    run = subprocess.run([NODE, "--input-type=module", "-e", program], cwd=ROOT,
                         input=json.dumps(record).encode("utf-8"), capture_output=True, check=True, timeout=30)
    return run.stdout.decode("utf-8")


def parsed_csv(text):
    return list(csv.reader(io.StringIO(text, newline="")))


def citation_parts(record):
    return [part for block in record["sections"][0]["blocks"] for part in block["parts"] if "ref" in part]


def incomplete_provenance_record():
    record = fixture_record()
    sources = record["provenance"]["sources"]
    sources[:] = [source for source in sources if source["accession"] != QUOTE_ACC]
    calc = next(source for source in sources if source["accession"] == CALC_ACC)
    calc["document_canonical_sha256"] = None
    calc["errors"]["document_canonical_sha256"] = "not in the source digests file"
    return record


def citation_attributes(row):
    return {("printed_label" if key == "label" else key): row[key] for key in CITE_COLUMNS}


@unittest.skipUnless(NODE, "report/graph producer needs Node.js")
class ReportGraphFrontS7Tests(unittest.TestCase):
    def test_fact_quotation_and_computed_figure_have_the_40_column_csv_header_and_three_rows(self):
        """DELIBERATE PIN: lineageCsv already satisfies this S7 producer contract."""
        record = fixture_record()
        text = render_csv(record)
        rows = parsed_csv(text)
        canonical = io.StringIO(newline="")
        csv.writer(canonical, quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerows(rows)
        self.assertEqual(text, canonical.getvalue())
        self.assertEqual(rows[0], list(COLUMNS))
        self.assertEqual([row[0] for row in rows[1:]], ["1", "2", "3"])
        self.assertEqual([row[COLUMNS.index("kind")] for row in rows[1:]],
                         ["tagged fact", "text", "computed figure"])
        cells = [dict(zip(COLUMNS, row, strict=True)) for row in rows[1:]]
        for part, row in zip(citation_parts(record), cells, strict=True):
            self.assertEqual((row["handle"], row["accession"]), (part["ref"], part["rendered"]["accession"]))
        fact, quote, calc = cells
        rendered = citation_parts(record)[0]["rendered"]
        self.assertEqual((fact["value"], fact["display"]), (rendered["value"], rendered["display"]))
        self.assertEqual(fact["label"], "'" + rendered["label"])
        self.assertEqual(quote["quote"], citation_parts(record)[1]["rendered"]["quote"])
        self.assertEqual(quote["call_sequence"], "no matching call")
        sources = {source["accession"]: source for source in record["provenance"]["sources"]}
        for row, call in zip((fact, calc), record["ledger"], strict=True):
            self.assertEqual(row["payload_sha256"], call["payload_sha256"])
            self.assertEqual(row["document_sha256"], sources[row["accession"]]["document_canonical_sha256"])

    def test_null_source_fields_and_absent_source_have_different_csv_cells(self):
        """DELIBERATE PIN: S6 C7 distinguishes a present null from a missing source."""
        text = render_csv(incomplete_provenance_record())
        fact, quote, calc = csv.DictReader(io.StringIO(text, newline=""))
        self.assertEqual(fact["fetched_at"], "")
        self.assertEqual((quote["document_sha256"], quote["fetched_at"], quote["extraction_sha256"]),
                         ("not recorded",) * 3)
        self.assertEqual((calc["document_sha256"], calc["fetched_at"], calc["extraction_sha256"]),
                         ("", "", "cc" * 32))

    def test_failed_record_has_the_header_only(self):
        """DELIBERATE PIN: a failed record already produces the header-only CSV used by the seam."""
        self.assertEqual(parsed_csv(render_csv(failed_record())), [list(COLUMNS)])


if __name__ == "__main__":
    unittest.main()
