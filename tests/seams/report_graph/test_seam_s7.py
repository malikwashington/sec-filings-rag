"""S7 report/graph seam: Node CSV through build_app to the graph HTML."""
import asyncio
import csv
import io
import tempfile
import unittest
from pathlib import Path

from filingqa import server_http
from tests.seams.report_graph.test_back_s7 import attributes, edge, graph_data, node
from tests.seams.report_graph.test_front_s7 import (
    CALC_ACC, COLUMNS, NODE, QUOTE_ACC, citation_attributes, citation_parts, failed_record, fixture_record,
    incomplete_provenance_record, parsed_csv, render_csv,
)


def post_csv(app, text):
    body = text.encode("utf-8")

    async def run():
        messages = []
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        await app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/api/lineage-graph",
            "raw_path": b"/api/lineage-graph", "query_string": b"",
            "headers": [(b"host", b"127.0.0.1"), (b"content-length", str(len(body)).encode("ascii")),
                        (b"content-type", b"text/csv;charset=utf-8")],
            "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8000),
        }, receive, send)
        start = next(message for message in messages if message["type"] == "http.response.start")
        response_body = b"".join(message.get("body", b"") for message in messages
                                 if message["type"] == "http.response.body")
        return start["status"], response_body

    return asyncio.run(run())


@unittest.skipUnless(NODE, "report/graph crossing needs Node.js")
class ReportGraphSeamS7Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.records = root / "records"
        self.web = root / "web"
        self.records.mkdir()
        self.web.mkdir()
        (self.web / "index.html").write_text("<!doctype html><title>Filing QA</title>", encoding="utf-8")
        self.app = server_http.build_app(self.records, self.web, asker=None, store_path=None)

    def post(self, text):
        status, body = post_csv(self.app, text)
        self.assertEqual(status, 200, body[:500])
        return graph_data(body.decode("utf-8"))

    def assert_calc_inputs(self, data, number, inputs):
        input_ids = []
        for index, input_fact in enumerate(inputs):
            input_id = f"input:{number}:{index}"
            input_ids.append(input_id)
            role, metric, fact = input_fact["role"], input_fact["metric"], input_fact["rendered"]
            label = f'{role} {metric} {fact["value"]} "{fact["label"]}"'
            item = node(data, input_id)
            self.assertEqual((item["type"], item["role"], item["label"]), ("input", role, label))
            feeds = edge(data, input_id, f"cite:{number}", "input_to")
            self.assertEqual((feeds["evidence"], feeds["certainty"]), ([label], "recorded"))
        self.assertCountEqual([item["id"] for item in data["nodes"] if item["type"] == "input"], input_ids)
        return input_ids

    def test_node_csv_round_trip_preserves_every_citation_and_its_provenance(self):
        record = fixture_record()
        text = render_csv(record)
        rows = list(csv.DictReader(io.StringIO(text, newline="")))
        self.assertEqual(list(rows[0]), list(COLUMNS))
        data = self.post(text)

        parts = citation_parts(record)
        sources = {source["accession"]: source for source in record["provenance"]["sources"]}
        calls = {handle: call for call in record["ledger"] for handle in call["handles"]}
        expected_nodes = ["answer"]
        for number, (part, row) in enumerate(zip(parts, rows, strict=True), start=1):
            rendered = part["rendered"]
            cite_id = f"cite:{number}"
            accession = rendered["accession"]
            filing_id, sec_id = "filing:" + accession, "sec:" + accession
            expected_nodes.extend([cite_id, filing_id, sec_id])
            cited = node(data, cite_id)
            self.assertEqual((row["n"], row["handle"], row["accession"]), (str(number), part["ref"], accession))
            self.assertEqual(attributes(cited), citation_attributes(row))
            if rendered["kind"] == "fact":
                self.assertEqual((cited["value"], cited["display"]), (rendered["value"], rendered["display"]))
                self.assertEqual(cited["printed_label"], "'" + rendered["label"])
            if rendered["kind"] == "text":
                self.assertEqual(cited["quote"], rendered["quote"])
                self.assertEqual(cited["label"], f"[{number}] “{rendered['quote'][:60]}”")

            call = calls.get(part["ref"])
            self.assertEqual(cited["payload_sha256"], call["payload_sha256"] if call else "no matching call")
            cites = edge(data, cite_id, "answer", "cites")
            self.assertEqual((cites["evidence"], cites["certainty"]), ([row["claim"]], "recorded"))
            origin = edge(data, filing_id, cite_id, "cited_from")
            self.assertEqual((origin["evidence"], origin["certainty"]),
                             ([f"row {number}, {part['ref']}"], "recorded" if call else "no matching call"))
            source = sources[accession]
            self.assertEqual(node(data, filing_id)["document_sha256"], source["document_canonical_sha256"])
            served = edge(data, sec_id, filing_id, "served")
            self.assertEqual((served["evidence"], served["certainty"]),
                             ([source["sec_url"], "SHA-256 " + source["document_canonical_sha256"]], "recorded"))

        inputs = parts[2]["rendered"]["inputs"]
        expected_nodes.extend(self.assert_calc_inputs(data, 3, inputs))
        self.assertCountEqual([item["id"] for item in data["nodes"]], expected_nodes)
        self.assertEqual(len(data["edges"]), 3 * len(parts) + len(inputs))

    def test_ratio_inputs_keep_their_roles_and_order_through_the_post(self):
        record = fixture_record()
        calc = citation_parts(record)[2]["rendered"]
        fact = calc["inputs"][0]["rendered"]
        calc.update(rule="ratio", metric="net_margin", value="0.4000", display="40.0%", inputs=[])
        for role, metric, value, label in (
            ("plus", "sales", "100", "Sales; overall"),
            ("plus", "gain", "10", "Other gains"),
            ("minus", "cost", "70", "Costs"),
            ("over", "sales", "100", "Sales; overall"),
        ):
            calc["inputs"].append({"role": role, "metric": metric,
                                   "rendered": dict(fact, metric=metric, value=value, display=value, label=label)})
        data = self.post(render_csv(record))
        self.assert_calc_inputs(data, 3, calc["inputs"])

    def test_null_and_missing_source_provenance_reaches_the_filing_and_served_evidence(self):
        record = incomplete_provenance_record()
        text = render_csv(record)
        data = self.post(text)
        rows = {row["accession"]: row for row in csv.DictReader(io.StringIO(text, newline=""))}
        for accession, expected in ((QUOTE_ACC, ("not recorded",) * 3), (CALC_ACC, ("", "", "cc" * 32))):
            with self.subTest(accession=accession):
                row = rows[accession]
                filing = node(data, "filing:" + accession)
                keys = ("document_sha256", "fetched_at", "extraction_sha256")
                self.assertEqual(tuple(row[key] for key in keys), expected)
                self.assertEqual(tuple(filing[key] for key in keys), expected)
                served = edge(data, "sec:" + accession, filing["id"], "served")
                evidence = [row["sec_url"]]
                if expected[0]:
                    evidence.append("SHA-256 " + expected[0])
                self.assertEqual(served["evidence"], evidence)

    def test_failed_records_header_only_csv_returns_the_single_answer_node(self):
        text = render_csv(failed_record())
        self.assertEqual(parsed_csv(text), [list(COLUMNS)])
        data = self.post(text)
        self.assertEqual(len(data["nodes"]), 1)
        self.assertEqual({key: data["nodes"][0][key] for key in ("id", "type", "label")}, {
            "id": "answer", "type": "answer", "label": "Answer (no cited figure or quotation)",
        })
        self.assertEqual(attributes(data["nodes"][0]), {})
        self.assertEqual(data["edges"], [])
        self.assertEqual(data["title"], "Lineage of this answer")


if __name__ == "__main__":
    unittest.main()
