"""The figures table, claim and lineage read a saved fact's printed label."""
import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests/fixtures/s1/record.json"
NODE = shutil.which("node")


class TableRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.cell = None
        self.titles = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self.tables[-1].append([])
        elif tag in ("td", "th"):
            self.cell = []
            self.titles.append(dict(attrs).get("title"))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.tables[-1][-1].append("".join(self.cell).strip())
            self.cell = None


@unittest.skipUnless(NODE, "record/report consumer needs Node.js")
class RecordReportBackS4bTests(unittest.TestCase):
    def test_present_null_and_older_missing_labels_in_figures_and_lineage(self):
        # The angle brackets are printed text. Treating them as markup loses part
        # of the label when HTMLParser reads the reader-visible table cell.
        label = "Net sales <North> & services"
        for stored, expected in (({"label": label}, label), ({"label": None}, ""), ({}, "not recorded")):
            with self.subTest(stored=stored):
                saved = json.loads(FIXTURE.read_bytes())
                part = saved["sections"][0]["blocks"][0]["parts"][1]
                part["rendered"].pop("label", None)
                part["rendered"].update(stored)
                run = subprocess.run([NODE, "--input-type=module", "-e", """
                    import {readFileSync} from 'node:fs';
                    import {figureRows, lineageRows, renderBody} from './web/report/render.mjs';
                    const record = JSON.parse(readFileSync(0, 'utf8'));
                    console.log(JSON.stringify([figureRows(record), lineageRows(record), renderBody(record)]));
                """], cwd=ROOT, input=json.dumps(saved), capture_output=True, text=True, check=True, timeout=30)
                figures, lineage, html = json.loads(run.stdout)
                figure, = figures
                self.assertIn("label", figure)
                self.assertEqual(figure["label"], expected)
                self.assertEqual([(row["handle"], row["label"]) for row in lineage],
                                 [(part["ref"], expected),
                                  (saved["sections"][0]["blocks"][1]["parts"][1]["ref"], "")])
                parsed = TableRows()
                parsed.feed(html)
                table, = [rows for rows in parsed.tables if rows and "Value source" in rows[0]]
                headers, values = table
                # The figures table no longer has a label column; the printed label is in the
                # value cell's hover text, after the figure itself, and only when there is one.
                self.assertEqual(headers, ["Company", "Measure", "Period", "Value", "Value source", "Source", "Lineage"])
                hover = next(title for title in parsed.titles if title and "NVDA" in title)
                if expected in ("", "not recorded"):
                    self.assertNotIn("printed as", hover)
                else:
                    self.assertIn(f'printed as "{expected}"', hover)
