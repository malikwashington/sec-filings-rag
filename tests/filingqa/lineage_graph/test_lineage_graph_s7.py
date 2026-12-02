import csv
import importlib
import io
import json
import re
import tempfile
import unittest
from contextlib import chdir
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from filingqa.lineage_vendor import build_lineage

NAMES = (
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
DERIVED_NODE_KEYS = {"id", "type", "label", "layer", "in_scope_reach", "degree"}
HOWTO = (
    "Left to right: the SEC's copy of each filing, the filing, the inputs of computed figures, each cited figure "
    "or quotation, the answer. Click a node to see its lineage row. Dashed or 'lead' edges are citations with no "
    "matching tool call."
)


def lineage_row(number, **changes):
    row = {name: "" for name in NAMES}
    row.update({
        "n": str(number),
        "section": "summary",
        "claim": f"Revenue was [{number}]",
        "handle": f"F-0001045810-26-000021/{number}@0-1",
        "kind": "tagged fact",
        "company": "Example Corp",
        "form": "10-K (from the scope)",
        "filed": "2026-01-31",
        "accession": "0001045810-26-000021",
        "sec_url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/example.htm",
        "metric": "revenue",
        "tag": "us-gaap:Revenue",
        "label": 'Revenue "total"',
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "unit": "USD",
        "value": "60922",
        "display": "60,922",
        "scale": "thousands",
        "display_source": "cell",
        "block": "4",
        "row": "7",
        "position": "2",
        "call_sequence": "4",
        "call_tool": "get_filing",
        "call_arguments": '{"metric":"revenue"}',
        "call_id": "call-4",
        "call_recorded": "True",
        "payload_sha256": "ab" * 32,
        "store_sha256": "cd" * 32,
        "question_id": "question-42",
        "document_sha256": "ef" * 32,
        "fetched_at": "2026-02-01T12:34:56Z",
        "extraction_sha256": "12" * 32,
        "setup_fingerprint": "setup-fingerprint-42",
    })
    row.update(changes)
    return row


def csv_text(rows, header=NAMES):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    writer.writerow(header)
    writer.writerows([[row[name] for name in NAMES] for row in rows])
    return output.getvalue()


def graph_data(html):
    lines = [line for line in html.split("\n") if line.startswith("const DATA = ")]
    if len(lines) != 1:
        raise AssertionError(f"expected one data line, found {len(lines)}")
    payload = lines[0].removeprefix("const DATA = ")
    if not payload.endswith(";"):
        raise AssertionError("the data line does not end with a semicolon")
    return json.loads(payload[:-1]), lines[0]


def node(data, node_id):
    matches = [item for item in data["nodes"] if item["id"] == node_id]
    if len(matches) != 1:
        raise AssertionError(f"expected one node {node_id!r}, found {len(matches)}")
    return matches[0]


def edge(data, source, target, edge_type):
    matches = [item for item in data["edges"] if (item["source"], item["target"], item["type"])
               == (source, target, edge_type)]
    if len(matches) != 1:
        raise AssertionError(f"expected one {edge_type} edge {source!r} -> {target!r}, found {len(matches)}")
    return matches[0]


def attributes(item):
    return {key: value for key, value in item.items() if key not in DERIVED_NODE_KEYS}


def citation_attributes(row):
    return {("printed_label" if key == "label" else key): row[key] for key in CITE_COLUMNS}


def folder_snapshot(root):
    snapshot = []
    for path in root.rglob("*"):
        stat = path.lstat()
        snapshot.append((str(path.relative_to(root)), path.is_dir(), stat.st_size, stat.st_mtime_ns))
    return root.exists(), sorted(snapshot)


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.src_attributes = []
        self.link_tags = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "link":
            self.link_tags += 1
        self.src_attributes.extend(value for name, value in attrs if name.lower() == "src")


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.adapter = importlib.import_module("filingqa.lineage_graph")

    def render(self, rows):
        html = self.adapter.render_graph(csv_text(rows))
        self.assertIsInstance(html, str)
        data, data_line = graph_data(html)
        return html, data, data_line


class RowsFromCsvS7(AdapterTest):
    def test_header_only_text_returns_an_empty_list(self):
        self.assertEqual(self.adapter.rows_from_csv(csv_text([])), [])

    def test_cells_keep_guard_apostrophes_quotes_and_quoted_line_breaks(self):
        expected = lineage_row(
            1,
            claim="'=1+1,\r\nsecond \"line\"",
            label="'@printed\nlabel",
            quote='  quoted passage\twith a trailing line break\r\n',
            display="\ufeff 60,922 ",
            setup_fingerprint="plain\rtext",
        )
        rows = self.adapter.rows_from_csv(csv_text([expected]))
        self.assertEqual(rows, [expected])
        self.assertEqual(rows[0]["n"], "1")
        self.assertEqual(rows[0]["claim"], "'=1+1,\r\nsecond \"line\"")
        self.assertEqual(rows[0]["label"], "'@printed\nlabel")

    def test_wrong_header_has_its_fixed_error(self):
        renamed = tuple("printed_label" if name == "label" else name for name in NAMES)
        cases = {
            "no header": "",
            "swapped names": csv_text([], (NAMES[1], NAMES[0], *NAMES[2:])),
            "legacy header": csv_text([], NAMES[:36]),
            "missing column": csv_text([], NAMES[:-1]),
            "extra column": csv_text([], (*NAMES, "extra")),
            "renamed column": csv_text([], renamed),
        }
        for case, text in cases.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, r"^the header is not the lineage header\Z"):
                    self.adapter.rows_from_csv(text)

    def test_every_data_row_must_have_40_cells(self):
        for width in (39, 41):
            with self.subTest(width=width):
                output = io.StringIO(newline="")
                writer = csv.writer(output, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
                writer.writerow(NAMES)
                writer.writerow([""] * width)
                with self.assertRaisesRegex(ValueError, r"^row 2 does not have 40 cells\Z"):
                    self.adapter.rows_from_csv(output.getvalue())

    def test_citation_number_is_one_to_six_ascii_digits_without_a_leading_zero(self):
        for invalid in ("", "0", "01", "1234567", "1a", "+1", "-1", "１２", "1\n"):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, r"^row 2 has no citation number\Z"):
                    self.adapter.rows_from_csv(csv_text([lineage_row(1, n=invalid)]))
        accepted = [lineage_row(1, n="999999"), lineage_row(2, n="1")]
        self.assertEqual([row["n"] for row in self.adapter.rows_from_csv(csv_text(accepted))], ["999999", "1"])

    def test_citation_numbers_are_unique(self):
        with self.assertRaisesRegex(ValueError, r"^citation number 7 is repeated\Z"):
            self.adapter.rows_from_csv(csv_text([lineage_row(7), lineage_row(7)]))

    def test_500_rows_are_accepted_and_501_are_refused(self):
        rows = [lineage_row(n) for n in range(1, 501)]
        self.assertEqual(len(self.adapter.rows_from_csv(csv_text(rows))), 500)
        with self.assertRaisesRegex(ValueError, r"^more than 500 rows\Z"):
            self.adapter.rows_from_csv(csv_text(rows + [lineage_row(501)]))


class RenderGraphMappingS7(AdapterTest):
    def test_render_graph_applies_csv_validation(self):
        with self.assertRaisesRegex(ValueError, r"^row 2 has no citation number\Z"):
            self.adapter.render_graph(csv_text([lineage_row(1, n='7"')]))

    def test_fact_answer_filing_sec_copy_and_their_edges(self):
        fact = lineage_row(1)
        _, data, _ = self.render([fact])

        answer = node(data, "answer")
        self.assertEqual((answer["type"], answer["label"]), ("answer", "Answer"))
        self.assertEqual(attributes(answer), {
            "question_id": fact["question_id"],
            "setup_fingerprint": fact["setup_fingerprint"],
            "store_sha256": fact["store_sha256"],
        })

        cited = node(data, "cite:1")
        self.assertEqual((cited["type"], cited["label"]), ("fact", "[1] revenue 60,922 USD"))
        self.assertEqual(attributes(cited), citation_attributes(fact))
        self.assertIn("printed_label", cited)
        self.assertEqual(cited["printed_label"], fact["label"])

        filing = node(data, "filing:0001045810-26-000021")
        self.assertEqual((filing["type"], filing["label"]), ("filing", "Example Corp 0001045810-26-000021"))
        self.assertEqual(attributes(filing), {key: fact[key] for key in (
            "company", "form", "filed", "accession", "document_sha256", "extraction_sha256", "fetched_at",
        )})
        sec = node(data, "sec:0001045810-26-000021")
        self.assertEqual((sec["type"], sec["label"]), ("sec_document", "SEC copy 0001045810-26-000021"))
        self.assertEqual(attributes(sec), {key: fact[key] for key in ("sec_url", "link", "document_sha256")})

        self.assertEqual(edge(data, "cite:1", "answer", "cites"), {
            "source": "cite:1", "target": "answer", "type": "cites",
            "evidence": [fact["claim"]], "certainty": "recorded",
        })
        self.assertEqual(edge(data, filing["id"], "cite:1", "cited_from"), {
            "source": filing["id"], "target": "cite:1", "type": "cited_from",
            "evidence": [f"row 1, {fact['handle']}"], "certainty": "recorded",
        })
        self.assertEqual(edge(data, sec["id"], filing["id"], "served"), {
            "source": sec["id"], "target": filing["id"], "type": "served",
            "evidence": [fact["sec_url"], f"SHA-256 {fact['document_sha256']}"], "certainty": "recorded",
        })
        self.assertEqual(len(data["nodes"]), 4)
        self.assertEqual(len(data["edges"]), 3)

    def test_quotation_and_computed_figure_with_two_inputs(self):
        quote = "🙂" * 59 + "AB"
        passage = lineage_row(
            2,
            kind="text",
            accession="0001045810-24-000001",
            metric="", tag="", label="", period_start="", period_end="", unit="", value="", display="",
            scale="", display_source="", row="", position="", start="10", end="70", quote=quote,
            link="https://www.sec.gov/Archives/edgar/data/1045810/passage.htm#:~:text=Revenue",
        )
        input_texts = (
            'current revenue 60922 "Revenue; Restated"',
            'prior revenue 53000 "Revenue"',
        )
        computed = lineage_row(
            3,
            kind="computed figure",
            accession="0001045810-25-000002",
            metric="revenue_growth", tag="", label="computed by us", unit="ratio", value="0.1500",
            display="15.0%", scale="", display_source="", block="", row="", position="",
            inputs="; ".join(input_texts),
        )
        _, data, _ = self.render([passage, computed])

        quoted = node(data, "cite:2")
        self.assertEqual((quoted["type"], quoted["label"]), ("quote", f"[2] “{quote[:60]}”"))
        self.assertEqual(attributes(quoted), citation_attributes(passage))
        calc = node(data, "cite:3")
        self.assertEqual((calc["type"], calc["label"]), ("calc", "[3] revenue_growth 15.0% ratio"))
        self.assertEqual(attributes(calc), citation_attributes(computed))

        input_ids = self.assert_input_mapping(data, "3", input_texts)
        expected_edges = [(input_id, "cite:3", "input_to") for input_id in input_ids]
        for row in (passage, computed):
            cite_id = f"cite:{row['n']}"
            filing_id = f"filing:{row['accession']}"
            expected_edges.extend([
                (f"sec:{row['accession']}", filing_id, "served"),
                (filing_id, cite_id, "cited_from"),
                (cite_id, "answer", "cites"),
            ])
            self.assertEqual(edge(data, filing_id, cite_id, "cited_from")["evidence"],
                             [f"row {row['n']}, {row['handle']}"])
            self.assertEqual(edge(data, cite_id, "answer", "cites")["evidence"], [row["claim"]])
        self.assertCountEqual([(e["source"], e["target"], e["type"]) for e in data["edges"]], expected_edges)

    def assert_input_mapping(self, data, number, input_texts):
        inputs = [item for item in data["nodes"] if item["type"] == "input"]
        self.assertCountEqual([item["label"] for item in inputs], input_texts)
        for item in inputs:
            self.assertRegex(item["id"], rf"^input:{number}:[0-9]+\Z")
            expected_role = item["label"].split(" ", 1)[0]
            self.assertEqual(attributes(item), {"role": expected_role})
            self.assertEqual(edge(data, item["id"], f"cite:{number}", "input_to"), {
                "source": item["id"], "target": f"cite:{number}", "type": "input_to",
                "evidence": [item["label"]], "certainty": "recorded",
            })
        return [item["id"] for item in inputs]

    def test_each_role_starts_an_input_only_after_semicolon_space(self):
        for role in ("plus", "minus", "over", "current", "prior"):
            with self.subTest(role=role):
                texts = ['plus revenue 8 "Sales; priority; prior-year;prior total"', f'{role} cost 2 "Cost"']
                _, data, _ = self.render([lineage_row(8, kind="computed figure", inputs="; ".join(texts))])
                self.assert_input_mapping(data, "8", texts)

    def test_only_nonempty_computed_inputs_make_input_nodes_and_edges(self):
        rows = [lineage_row(1, kind="computed figure", inputs=""), lineage_row(2, inputs="plus revenue 8")]
        _, data, _ = self.render(rows)
        self.assertFalse(any(item["type"] == "input" for item in data["nodes"]))
        self.assertFalse(any(item["type"] == "input_to" for item in data["edges"]))

    def test_first_row_for_an_accession_wins(self):
        first = lineage_row(1)
        second = lineage_row(
            2,
            company="Later Corp", form="8-K", filed="2026-02-02", sec_url="https://www.sec.gov/later",
            link="https://www.sec.gov/later#passage", document_sha256="aa" * 32,
            extraction_sha256="bb" * 32, fetched_at="2026-02-03T00:00:00Z",
            question_id="later-question", setup_fingerprint="later-setup", store_sha256="98" * 32,
        )
        _, data, _ = self.render([first, second])
        filing = attributes(node(data, "filing:0001045810-26-000021"))
        self.assertEqual(filing, {key: first[key] for key in (
            "company", "form", "filed", "accession", "document_sha256", "extraction_sha256", "fetched_at",
        )})
        sec = attributes(node(data, "sec:0001045810-26-000021"))
        self.assertEqual(sec, {key: first[key] for key in ("sec_url", "link", "document_sha256")})
        self.assertEqual(attributes(node(data, "answer")), {key: first[key] for key in (
            "question_id", "setup_fingerprint", "store_sha256",
        )})
        self.assertEqual(data["title"], f"Lineage of answer {first['question_id']}")
        filing_id = f"filing:{first['accession']}"
        served = edge(data, f"sec:{first['accession']}", filing_id, "served")
        self.assertEqual(served["evidence"], [first["sec_url"], f"SHA-256 {first['document_sha256']}"])
        for row in (first, second):
            cited_from = edge(data, filing_id, f"cite:{row['n']}", "cited_from")
            self.assertEqual(cited_from["evidence"], [f"row {row['n']}, {row['handle']}"])
        self.assertEqual(len(data["edges"]), 5)

    def test_missing_filing_provenance_keeps_the_csv_values(self):
        for value in ("", "not recorded"):
            with self.subTest(value=value):
                row = lineage_row(1, document_sha256=value, extraction_sha256=value, fetched_at=value)
                _, data, _ = self.render([row])
                filing = node(data, f"filing:{row['accession']}")
                sec = node(data, f"sec:{row['accession']}")
                for key in ("document_sha256", "extraction_sha256", "fetched_at"):
                    self.assertEqual(filing[key], value)
                self.assertEqual(sec["document_sha256"], value)
                expected = [row["sec_url"]] if value == "" else [row["sec_url"], "SHA-256 not recorded"]
                self.assertEqual(edge(data, sec["id"], filing["id"], "served")["evidence"], expected)

    def test_empty_and_malformed_accessions_make_no_filing_or_sec_node(self):
        for accession in ("", '0001045810-26-000021"><script>', "123-26-000021", "0001045810-26-000021\n"):
            with self.subTest(accession=accession):
                _, data, _ = self.render([lineage_row(4, accession=accession)])
                self.assertCountEqual([item["id"] for item in data["nodes"]], ["answer", "cite:4"])
                self.assertEqual([item["type"] for item in data["edges"]], ["cites"])

    def test_unmatched_call_is_a_lead_only_on_cited_from(self):
        unmatched = lineage_row(1, call_sequence="no matching call")
        matched = lineage_row(2, call_tool="no matching call")
        _, data, _ = self.render([unmatched, matched])
        cited_from = edge(data, "filing:0001045810-26-000021", "cite:1", "cited_from")
        self.assertEqual(cited_from["certainty"], "no matching call")
        self.assertEqual(edge(data, "filing:0001045810-26-000021", "cite:2", "cited_from")["certainty"], "recorded")
        self.assertEqual(edge(data, "cite:1", "answer", "cites")["certainty"], "recorded")
        self.assertEqual(
            edge(data, "sec:0001045810-26-000021", "filing:0001045810-26-000021", "served")["certainty"],
            "recorded",
        )

    def test_header_only_csv_has_one_answer_node_and_its_own_title(self):
        _, data, _ = self.render([])
        self.assertEqual(len(data["nodes"]), 1)
        self.assertEqual(
            {key: data["nodes"][0][key] for key in ("id", "type", "label")},
            {"id": "answer", "type": "answer", "label": "Answer (no cited figure or quotation)"},
        )
        self.assertEqual(data["edges"], [])
        self.assertEqual(data["title"], "Lineage of this answer")

    def test_config_has_the_contract_text_types_lanes_and_certainty_classes(self):
        _, data, _ = self.render([lineage_row(1)])
        self.assertEqual(data["title"], "Lineage of answer question-42")
        self.assertEqual(data["howto"], HOWTO)
        self.assertEqual(
            {item[0] for item in data["config"]["types"]},
            {"sec_document", "filing", "input", "fact", "calc", "quote", "answer"},
        )
        self.assertEqual(len(data["config"]["types"]), 7)
        self.assertEqual({item[0] for item in data["config"]["lanes"]}, {0, 1, 2, 3, 4})
        self.assertEqual(len(data["config"]["lanes"]), 5)
        self.assertEqual({key: self.adapter.CONFIG["layers"][key] for key in (
            "sec_document", "filing", "input", "fact", "calc", "quote", "answer",
        )}, {
            "sec_document": 0, "filing": 1, "input": 2, "fact": 3, "calc": 3, "quote": 3, "answer": 4,
        })
        classes = self.adapter.CONFIG["certainty_classes"]
        self.assertEqual(classes["fact"], ["recorded"])
        self.assertEqual(classes["lead"], ["no matching call"])


class RenderGraphSafetyS7(AdapterTest):
    def test_data_line_has_no_angle_bracket_and_ids_have_no_quote_or_angle_bracket(self):
        marker = '<!--<script>"</script>'
        fact = lineage_row(1, label=f"printed {marker}", claim=f"claim {marker}", question_id=f"question {marker}")
        passage = lineage_row(2, kind="text", quote=f"quote {marker}")
        operand = f'plus revenue 8 "input {marker}"'
        calc = lineage_row(3, kind="computed figure", inputs=operand)
        html, data, data_line = self.render([fact, passage, calc])
        self.assertNotIn("<", data_line)
        self.assertEqual(node(data, "cite:1")["printed_label"], fact["label"])
        self.assertEqual(edge(data, "cite:1", "answer", "cites")["evidence"], [fact["claim"]])
        self.assertEqual(node(data, "cite:2")["label"], f"[2] “{passage['quote']}”")
        self.assertEqual(data["title"], f"Lineage of answer {fact['question_id']}")
        self.assertEqual(node(data, "answer")["question_id"], fact["question_id"])
        inputs = [item for item in data["nodes"] if item["type"] == "input"]
        self.assertEqual([item["label"] for item in inputs], [operand])
        self.assertEqual(edge(data, inputs[0]["id"], "cite:3", "input_to")["evidence"], [operand])
        for item in data["nodes"]:
            self.assertNotRegex(item["id"], """['"<>]""")

        template = Path(build_lineage.__file__).with_name("lineage_template.html").read_text(encoding="utf-8")
        self.assertEqual(html.replace(data_line, "/*__DATA__*/", 1), template)

    def test_page_has_no_external_loader_or_scheme_other_than_svg_namespace(self):
        html, _, data_line = self.render([lineage_row(1)])
        parser = PageParser()
        parser.feed(html)
        self.assertEqual(parser.src_attributes, [])
        self.assertEqual(parser.link_tags, 0)
        without_data = html.replace(data_line, "")
        addresses = re.findall(r"\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+", without_data, flags=re.IGNORECASE)
        self.assertEqual(set(addresses), {"http://www.w3.org/2000/svg"})

    def test_build_date_is_reset_to_today(self):
        before = date.today().isoformat()
        with mock.patch.object(build_lineage, "TODAY", "1900-01-01"):
            _, data, _ = self.render([])
        self.assertIn(data["generated"], (before, date.today().isoformat()))

    def test_rendering_does_not_change_the_working_folder(self):
        package = Path(self.adapter.__file__).resolve().parent
        records, web = package.parent / "records", package.parent / "web"
        with tempfile.TemporaryDirectory() as sandbox:
            work, temp = Path(sandbox, "work"), Path(sandbox, "temp")
            work.mkdir()
            temp.mkdir()
            watched = (work, package, records, web)
            before = [folder_snapshot(root) for root in watched]
            created = []
            output_dirs = []
            mkdtemp = tempfile.mkdtemp

            def observe_tempdir(*args, **kwargs):
                directory = mkdtemp(*args, **kwargs)
                created.append(Path(directory).resolve())
                return directory

            # The unchanged kit opens the HTML in the directory passed to write_outputs.
            def observe_open(path, mode="r", **kwargs):
                if mode == "w" and Path(path).name == "lineage_graph.html":
                    output_dirs.append(Path(path).resolve().parent)
                return open(path, mode, **kwargs)

            with (chdir(work), mock.patch.object(tempfile, "tempdir", str(temp)),
                  mock.patch.object(tempfile, "mkdtemp", side_effect=observe_tempdir),
                  mock.patch.object(build_lineage, "open", create=True, side_effect=observe_open)):
                self.render([lineage_row(1)])
            self.assertEqual(len(output_dirs), 1)
            output = output_dirs[0]
            self.assertIn(output, created)
            self.assertFalse(output.is_relative_to(records) or output.is_relative_to(web), output)
            self.assertFalse(output.exists(), output)
            self.assertEqual(list(temp.iterdir()), [])
            self.assertEqual([folder_snapshot(root) for root in watched], before)


if __name__ == "__main__":
    unittest.main()
