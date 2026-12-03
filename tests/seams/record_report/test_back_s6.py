"""RN28/RN29 at the consumer boundary. Node receives only serialized record JSON."""
import csv
import io
import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

from tests.seams.record_report.test_back_s4 import calculated_record

ROOT = Path(__file__).resolve().parents[3]
NODE = shutil.which("node")
FIELDS = ["document_sha256", "fetched_at", "extraction_sha256", "setup_fingerprint"]
COLUMNS = [
    "n", "section", "claim", "handle", "kind", "company", "form", "filed", "accession", "sec_url", "link",
    "metric", "tag", "label", "period_start", "period_end", "unit", "value", "display", "scale", "display_source",
    "block", "row", "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments",
    "call_id", "call_recorded", "payload_sha256", "store_sha256", "inputs", "question_id", *FIELDS,
]
HEADINGS = ["#", "Claim", "Evidence", "Company", "Filing", "Position", "Value or quotation",
            "Tool call", "Payload digest", "Store", "Inputs"]
FINGERPRINT = "e3" * 32
FETCH_REASON = "fetch time was not recorded when this corpus was fetched"
VERIFY = "filingqa verify-source --record FILE"
CHECK = ("Each figure can be checked against the SEC's copy of its filing. The SEC adds one script tag, "
         "whose address changes over time, just before the end of every HTML page it serves, so a digest of the page "
         "as downloaded does not repeat. The SHA-256 in each row is of the filing's document with that tag removed: "
         f"{VERIFY} downloads each filing this answer cites, removes the tag and compares. A row with no SHA-256 "
         "cannot be checked this way. A matching digest shows the answer was read from that exact document. "
         "It is not a signature and does not show that this report was not edited.")
LEGEND = ("“not recorded” marks missing filing form, quotation company or fact tag, and provenance "
          "in records made before it was recorded. The record also omits the choosing rule, payload "
          "text, per-call store fingerprints, restatements and SEC table-cell anchors. "
          "The SHA-256 column is of each document with the SEC's injected script tag removed; "
          "the record also keeps the digest of the page as served.")


def handmade_record():
    data = json.loads((ROOT / "tests/fixtures/s1/record.json").read_bytes())
    fact, passage = [block["parts"][1]["rendered"] for block in data["sections"][0]["blocks"]]
    fact["accession"] = "0001045810-26-000022"
    fact["sec_url"] = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000022/report.htm"
    sources = [
        {"accession": item["accession"], "sec_url": item["sec_url"], "document_sha256": page * 4,
         "document_canonical_sha256": page * 4, "extraction_sha256": extraction * 32, "fetched_at": None, "fetched_at_basis": None,
         "errors": {"fetched_at": FETCH_REASON}}
        for item, page, extraction in ((passage, "0123456789abcdef", "b2"), (fact, "FEDCBA9876543210", "d4"))
    ]
    data["provenance"] = {"v": 1, "setup": {"fingerprint": FINGERPRINT, "parts": {}, "errors": {}},
                          "sources": sources}
    return data


def render(serialized):
    program = """
        import {readFileSync} from 'node:fs';
        import {lineageRows, lineageCsv, renderLineage} from './web/report/render.mjs';
        const record = JSON.parse(readFileSync(0, 'utf8'));
        process.stdout.write(JSON.stringify({
            rows: lineageRows(record), csv: lineageCsv(record), html: renderLineage(record)
        }));
    """
    run = subprocess.run([NODE, "--input-type=module", "-e", program], cwd=ROOT, input=serialized,
                         capture_output=True, check=True, timeout=30)
    return json.loads(run.stdout)


class LineageHTML(HTMLParser):
    """Read visible paragraph and cell text, preserving code spans and their titles."""
    def __init__(self, html):
        super().__init__()
        self.paragraphs = {}
        self.before_table = []
        self.rows = []
        self.seen_table = False
        self.text_chunks = []
        self.element_starts = {}
        self.element_texts = []
        self.field = self.code = self.link = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.element_starts.setdefault(tag, []).append(len(self.text_chunks))
        if tag == "table":
            self.seen_table = True
        elif tag == "tr":
            self.rows.append([])
        elif tag in ("p", "td", "th"):
            self.field = {"text": "", "codes": [], "links": []}
            if tag == "p":
                for name in attrs.get("class", "").split():
                    self.paragraphs[name] = self.field
                    if not self.seen_table:
                        self.before_table.append(name)
            else:
                self.rows[-1].append(self.field)
        elif tag == "a" and self.field is not None:
            self.link = {"text": "", "href": attrs.get("href")}
            self.field["links"].append(self.link)
        elif tag == "code" and self.field is not None:
            self.code = {"text": "", "title": attrs.get("title")}
            self.field["codes"].append(self.code)

    def handle_data(self, text):
        self.text_chunks.append(text)
        for field in (self.field, self.code, self.link):
            if field is not None:
                field["text"] += text

    def handle_endtag(self, tag):
        if self.element_starts.get(tag):
            start = self.element_starts[tag].pop()
            self.element_texts.append(" ".join("".join(self.text_chunks[start:]).split()))
        if tag == "a":
            self.link = None
        if tag in ("p", "td", "th"):
            self.field = None
        elif tag == "code":
            self.code = None


def visible(field):
    return " ".join(field["text"].split())


def download(report):
    return list(csv.DictReader(io.StringIO(report["csv"], newline="")))


def filing_cells(report):
    header, *rows = LineageHTML(report["html"]).rows
    column = [visible(cell) for cell in header].index("Filing")
    return [row[column] for row in rows]


@unittest.skipUnless(NODE, "record/report consumer needs Node.js")
class RecordReportBackS6Tests(unittest.TestCase):
    def assert_provenance_fields(self, report, expected):
        for name, rows in (("rows", report["rows"]), ("CSV", download(report))):
            with self.subTest(output=name):
                self.assertEqual([[row[key] for key in FIELDS] for row in rows], expected)

    def assert_digest_cell(self, filing, source):
        digest = source["document_canonical_sha256"]
        self.assertIn(source["accession"], visible(filing))
        self.assertIn({"text": "SEC filing", "href": source["sec_url"]}, filing["links"])
        self.assertTrue(visible(filing).endswith(" · SHA-256 " + digest[:12]), visible(filing))
        self.assertIn({"title": digest, "text": digest[:12]}, filing["codes"])

    def test_rows_and_download(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        report = render(json.dumps(data).encode())
        passage, fact = data["provenance"]["sources"]
        fields = ["accession", "sec_url", *FIELDS]
        expected = [[s["accession"], s["sec_url"], s["document_canonical_sha256"], "", s["extraction_sha256"], FINGERPRINT]
                    for s in (fact, passage)]
        reader = csv.DictReader(io.StringIO(report["csv"], newline=""))
        self.assertEqual(reader.fieldnames, COLUMNS)
        for rows in (report["rows"], list(reader)):
            self.assertEqual([[row[key] for key in fields] for row in rows], expected)
            for row in rows:
                self.assertEqual(list(row), COLUMNS)

    def test_csv_guards_provenance_cells(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        fact = data["provenance"]["sources"][1]
        fact["document_sha256"] = "=1+2"
        fact["document_canonical_sha256"] = "=1+2"
        fact["extraction_sha256"] = "+3"
        data["provenance"]["setup"]["fingerprint"] = "@example"
        report = render(json.dumps(data).encode())
        fields = ("document_sha256", "extraction_sha256", "setup_fingerprint")
        self.assertEqual([report["rows"][0][key] for key in fields], ["=1+2", "+3", "@example"])
        exported = download(report)[0]
        self.assertEqual([exported[key] for key in fields], ["'=1+2", "'+3", "'@example"])

    def test_computed_row_uses_its_own_filing(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        passage, fact = data["provenance"]["sources"]
        calculated = calculated_record()
        computed = calculated["sections"][0]["blocks"][0]["parts"][1]
        figure = computed["rendered"]
        figure.update(accession=fact["accession"], sec_url=fact["sec_url"])
        for item in figure["inputs"]:
            item["rendered"].update(accession=passage["accession"], sec_url=passage["sec_url"])
        data["ledger"] = calculated["ledger"]
        data["sections"][0]["blocks"] = [{"type": "claim", "parts": [computed]}]
        report = render(json.dumps(data).encode())
        self.assert_provenance_fields(report, [[fact["document_canonical_sha256"], "", fact["extraction_sha256"], FINGERPRINT]])
        for rows in (report["rows"], download(report)):
            row, = rows
            self.assertEqual((row["accession"], row["sec_url"]), (fact["accession"], fact["sec_url"]))
        filing, = filing_cells(report)
        self.assert_digest_cell(filing, fact)

    def test_lineage_paragraphs_and_filing_cells(self):
        data = handmade_record()
        report = render(json.dumps(data).encode())
        html = LineageHTML(report["html"])
        self.assertIn("lineage-check", html.before_table)
        self.assertIn("lineage-setup", html.before_table)
        self.assertLess(html.before_table.index("lineage-check"), html.before_table.index("lineage-setup"))
        check = html.paragraphs["lineage-check"]
        self.assertEqual(visible(check), CHECK)
        self.assertEqual([visible(code) for code in check["codes"]], [VERIFY])
        setup = html.paragraphs["lineage-setup"]
        self.assertEqual(visible(setup), "Setup fingerprint: " + FINGERPRINT)
        self.assertEqual([visible(code) for code in setup["codes"]], [FINGERPRINT])
        self.assertIn(LEGEND, html.element_texts)

        header, *rows = html.rows
        self.assertEqual([visible(cell) for cell in header], HEADINGS)
        self.assertEqual([len(row) for row in rows], [len(HEADINGS)] * 2)
        passage, fact = data["provenance"]["sources"]
        for row, source in zip(rows, (fact, passage), strict=True):
            self.assert_digest_cell(row[HEADINGS.index("Filing")], source)
        text = data["sections"][0]["blocks"][1]["parts"][1]["rendered"]
        # The page derives its own text fragment from the quote (first word dropped, the next six
        # words made only of letters), not from the record's stored link.
        link = text["sec_url"] + "#:~:text=and%20may%20continue%20to%20affect%20our"
        self.assertIn({"text": "open at this passage", "href": link}, rows[1][HEADINGS.index("Filing")]["links"])

    def test_null_fingerprint_explains_errors(self):
        data = handmade_record()
        errors = {"search": "tool calls disagree", "metrics_sha256": "cannot read <metrics> & retry"}
        data["provenance"]["setup"] = {"fingerprint": None, "parts": dict.fromkeys(errors), "errors": errors}
        report = render(json.dumps(data).encode())
        setup = LineageHTML(report["html"]).paragraphs["lineage-setup"]
        self.assertEqual(visible(setup), "Setup fingerprint: not computed "
                         "(metrics_sha256: cannot read <metrics> & retry; search: tool calls disagree)")
        for rows in (report["rows"], download(report)):
            self.assertEqual([r["setup_fingerprint"] for r in rows], ["", ""])

    def test_missing_source_and_legacy_record(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        data["provenance"]["sources"].pop()  # The fact has no source. The passage still has one.
        passage, = data["provenance"]["sources"]
        report = render(json.dumps(data).encode())
        self.assert_provenance_fields(report, [
            ["not recorded", "not recorded", "not recorded", FINGERPRINT],
            [passage["document_canonical_sha256"], "", passage["extraction_sha256"], FINGERPRINT],
        ])
        fact_cell, passage_cell = filing_cells(report)
        self.assertTrue(visible(fact_cell).endswith(" · SHA-256 not recorded"))
        self.assert_digest_cell(passage_cell, passage)

        for state in ("absent", "null"):
            with self.subTest(state=state):
                if state == "absent":
                    del data["provenance"]
                else:
                    data["provenance"] = None
                report = render(json.dumps(data).encode())
                self.assert_provenance_fields(report, [["not recorded"] * 4] * 2)
                for filing in filing_cells(report):
                    self.assertTrue(visible(filing).endswith(" · SHA-256 not recorded"), visible(filing))
                setup = LineageHTML(report["html"]).paragraphs["lineage-setup"]
                self.assertEqual(visible(setup), "Setup fingerprint: not recorded")

    def test_present_source_with_null_digest(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        passage, fact = data["provenance"]["sources"]
        fact["document_sha256"] = None
        fact["document_canonical_sha256"] = None
        fact["errors"]["document_sha256"] = "not in the store"
        report = render(json.dumps(data).encode())
        self.assert_provenance_fields(report, [
            ["", "", fact["extraction_sha256"], FINGERPRINT],
            [passage["document_canonical_sha256"], "", passage["extraction_sha256"], FINGERPRINT],
        ])
        fact_cell, passage_cell = filing_cells(report)
        self.assertNotIn("SHA-256", visible(fact_cell))
        self.assert_digest_cell(passage_cell, passage)

    def test_malformed_digest_has_no_filing_suffix(self):
        """DELIBERATE PIN. Both source digests carry the same fixture value."""
        data = handmade_record()
        fact = data["provenance"]["sources"][1]
        for digest in ("a" * 63, "a" * 65, "g" + "a" * 63):
            with self.subTest(digest=digest):
                fact["document_sha256"] = digest
                fact["document_canonical_sha256"] = digest
                report = render(json.dumps(data).encode())
                self.assertEqual(report["rows"][0]["document_sha256"], digest)
                fact_cell, _ = filing_cells(report)
                self.assertNotIn("SHA-256", visible(fact_cell))
