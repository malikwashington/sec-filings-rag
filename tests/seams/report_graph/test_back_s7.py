"""S7 report/graph back: render_graph consumes a hand-written lineage CSV."""
import csv
import io
import json
import unittest

from tests.seams.report_graph.test_front_s7 import (
    CALC_ACC, COLUMNS, FACT_ACC, QUOTE_ACC, citation_attributes,
)

DERIVED_KEYS = {"id", "type", "label", "layer", "in_scope_reach", "degree"}
INPUT_LABELS = (
    'plus revenue 5 "Revenue; Restated; overall"',
    'minus cost 3 "Costs"',
    'plus gain 4 "Gains"',
    'over sales 8 "Total"',
    'current sales 9 "Sales; currently reported"',
    'prior sales 7 "Sales"',
)


def lineage_row(number, **changes):
    row = dict.fromkeys(COLUMNS, "")
    row.update({
        "n": str(number), "section": "summary", "claim": f"claim-{number}",
        "handle": f"F-row-{number}@0-1", "kind": "tagged fact", "company": "Example Corp",
        "form": "10-K (from the scope)", "filed": "2026-02-25", "accession": FACT_ACC,
        "sec_url": "https://www.sec.gov/fact.htm", "link": "", "metric": "revenue",
        "tag": "us-gaap:Revenue", "label": "Revenue", "period_start": "2025-01-27",
        "period_end": "2026-01-25", "unit": "USD", "value": "60922", "display": "60,922",
        "scale": "thousands", "display_source": "cell", "block": "4", "row": "7", "position": "2",
        "call_sequence": "4", "call_tool": "get_facts", "call_arguments": '{"metric":"revenue"}',
        "call_id": "call-4", "call_recorded": "2026-02-25T01:00:00Z", "payload_sha256": "ab" * 32,
        "store_sha256": "cd" * 32, "question_id": "q-s7-back", "document_sha256": "ef" * 32,
        "fetched_at": "2026-02-26T00:00:00Z", "extraction_sha256": "12" * 32,
        "setup_fingerprint": "setup-fingerprint-s7",
    })
    row.update(changes)
    return row


def handwritten_rows():
    quote = "<!--<script></script>" + "🙂" * 59 + "AB"
    fact = lineage_row(1, call_sequence="no matching call", label="'=Revenue\n(restated)")
    passage = lineage_row(2, **{
        "kind": "text", "accession": QUOTE_ACC, "sec_url": "https://www.sec.gov/quote.htm",
        "link": "https://www.sec.gov/quote.htm#:~:text=passage", "quote": quote,
        "start": "10", "end": str(10 + len(quote)), "document_sha256": "", "extraction_sha256": "56" * 32,
        "call_tool": "no matching call",
        **dict.fromkeys(("metric", "tag", "label", "period_start", "period_end", "unit", "value",
                         "display", "scale", "display_source", "row", "position"), ""),
    })
    computed = lineage_row(3, **{
        "kind": "computed figure", "accession": CALC_ACC, "sec_url": "https://www.sec.gov/calc.htm",
        "metric": "revenue_growth", "tag": "", "label": "computed by us", "unit": "ratio",
        "value": "0.1000", "display": "10.0%", "scale": "", "display_source": "",
        "block": "", "row": "", "position": "", "document_sha256": "78" * 32,
        "extraction_sha256": "90" * 32,
        "inputs": "; ".join(INPUT_LABELS),
    })
    return [fact, passage, computed]


def handwritten_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    writer.writerow(COLUMNS)
    writer.writerows([[row[name] for name in COLUMNS] for row in rows])
    return output.getvalue()


def graph_data(html):
    lines = [line for line in html.split("\n") if line.startswith("const DATA = ")]
    if len(lines) != 1 or not lines[0].endswith(";"):
        raise AssertionError("expected one complete const DATA line")
    if "<" in lines[0]:
        raise AssertionError("literal < in the graph DATA line")
    return json.loads(lines[0].removeprefix("const DATA = ")[:-1])


def attributes(item):
    return {key: value for key, value in item.items() if key not in DERIVED_KEYS}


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


class ReportGraphBackS7Tests(unittest.TestCase):
    def setUp(self):
        from filingqa.lineage_graph import render_graph
        self.render_graph = render_graph

    def render(self, rows):
        return graph_data(self.render_graph(handwritten_csv(rows)))

    def test_all_part_c_nodes_labels_and_attributes(self):
        rows = handwritten_rows()
        data = self.render(rows)
        answer = node(data, "answer")
        self.assertEqual((answer["type"], answer["label"]), ("answer", "Answer"))
        self.assertEqual(attributes(answer), {key: rows[0][key]
                                              for key in ("question_id", "setup_fingerprint", "store_sha256")})

        expected_cites = {
            "cite:1": ("fact", "[1] revenue 60,922 USD"),
            "cite:2": ("quote", f"[2] “{rows[1]['quote'][:60]}”"),
            "cite:3": ("calc", "[3] revenue_growth 10.0% ratio"),
        }
        for row, (node_id, (node_type, label)) in zip(rows, expected_cites.items(), strict=True):
            cited = node(data, node_id)
            self.assertEqual((cited["type"], cited["label"]), (node_type, label))
            self.assertEqual(attributes(cited), citation_attributes(row))

        for row in rows:
            accession = row["accession"]
            filing = node(data, "filing:" + accession)
            self.assertEqual((filing["type"], filing["label"]), ("filing", f"Example Corp {accession}"))
            self.assertEqual(attributes(filing), {key: row[key] for key in (
                "company", "form", "filed", "accession", "document_sha256", "extraction_sha256", "fetched_at",
            )})
            sec = node(data, "sec:" + accession)
            self.assertEqual((sec["type"], sec["label"]), ("sec_document", "SEC copy " + accession))
            self.assertEqual(attributes(sec), {key: row[key] for key in ("sec_url", "link", "document_sha256")})

        for index, label in enumerate(INPUT_LABELS):
            item = node(data, f"input:3:{index}")
            self.assertEqual((item["type"], item["label"]), ("input", label))
            self.assertEqual(attributes(item), {"role": label.split(" ", 1)[0]})
        self.assertEqual(len(data["nodes"]), 1 + 3 * len(rows) + len(INPUT_LABELS))

    def test_all_part_c_edges_evidence_and_certainty(self):
        rows = handwritten_rows()
        data = self.render(rows)
        for row in rows:
            number, accession = row["n"], row["accession"]
            certainty = "no matching call" if row["call_sequence"] == "no matching call" else "recorded"
            self.assertEqual(edge(data, "cite:" + number, "answer", "cites"), {
                "source": "cite:" + number, "target": "answer", "type": "cites",
                "evidence": [row["claim"]], "certainty": "recorded",
            })
            self.assertEqual(edge(data, "filing:" + accession, "cite:" + number, "cited_from"), {
                "source": "filing:" + accession, "target": "cite:" + number, "type": "cited_from",
                "evidence": [f"row {number}, {row['handle']}"], "certainty": certainty,
            })
            evidence = [row["sec_url"]]
            if row["document_sha256"]:
                evidence.append(f"SHA-256 {row['document_sha256']}")
            self.assertEqual(edge(data, "sec:" + accession, "filing:" + accession, "served"), {
                "source": "sec:" + accession, "target": "filing:" + accession, "type": "served",
                "evidence": evidence, "certainty": "recorded",
            })
        for item in data["nodes"]:
            if item["type"] == "input":
                self.assertEqual(edge(data, item["id"], "cite:3", "input_to"), {
                    "source": item["id"], "target": "cite:3", "type": "input_to",
                    "evidence": [item["label"]], "certainty": "recorded",
                })
        self.assertEqual(len(data["edges"]), 3 * len(rows) + len(INPUT_LABELS))

    def test_first_row_supplies_answer_and_shared_filing_for_both_citations(self):
        first = lineage_row(8, fetched_at="")
        later = lineage_row(2, question_id="later", store_sha256="23" * 32, setup_fingerprint="45" * 32,
                            form="10-Q", filed="2026-03-15", document_sha256="67" * 32,
                            extraction_sha256="89" * 32, fetched_at="2026-03-16T00:00:00Z")
        data = self.render([first, later])
        self.assertEqual(attributes(node(data, "answer")), {key: first[key] for key in (
            "question_id", "store_sha256", "setup_fingerprint",
        )})
        filing, sec = "filing:" + FACT_ACC, "sec:" + FACT_ACC
        self.assertCountEqual([item["id"] for item in data["nodes"]], ["answer", "cite:8", "cite:2", filing, sec])
        self.assertEqual(attributes(node(data, filing)), {key: first[key] for key in (
            "company", "form", "filed", "accession", "document_sha256", "extraction_sha256", "fetched_at",
        )})
        self.assertEqual(node(data, sec)["document_sha256"], first["document_sha256"])
        self.assertEqual(edge(data, sec, filing, "served")["evidence"],
                         [first["sec_url"], "SHA-256 " + first["document_sha256"]])
        for row in (first, later):
            cite = "cite:" + row["n"]
            self.assertEqual(edge(data, filing, cite, "cited_from")["evidence"], [f"row {row['n']}, {row['handle']}"])
            self.assertEqual(edge(data, cite, "answer", "cites")["evidence"], [row["claim"]])
        self.assertEqual(len(data["edges"]), 5)

    def test_invalid_accessions_retain_only_the_citation_and_its_answer_edge(self):
        for accession in ("", "not recorded", FACT_ACC + '"', FACT_ACC.replace("-", ""), "x" + FACT_ACC):
            with self.subTest(accession=accession):
                data = self.render([lineage_row(7, accession=accession)])
                self.assertCountEqual([item["id"] for item in data["nodes"]], ["answer", "cite:7"])
                self.assertEqual(len(data["edges"]), 1)
                self.assertEqual(edge(data, "cite:7", "answer", "cites")["certainty"], "recorded")


if __name__ == "__main__":
    unittest.main()
