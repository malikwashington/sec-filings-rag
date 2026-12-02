import csv
import io
import re
import tempfile
from datetime import date
from pathlib import Path
from threading import Lock

from .lineage_vendor import build_lineage


_LINEAGE_HEADER = [
    "n", "section", "claim", "handle", "kind", "company", "form", "filed",
    "accession", "sec_url", "link", "metric", "tag", "label", "period_start",
    "period_end", "unit", "value", "display", "scale", "display_source", "block",
    "row", "position", "start", "end", "quote", "call_sequence", "call_tool",
    "call_arguments", "call_id", "call_recorded", "payload_sha256", "store_sha256",
    "inputs", "question_id", "document_sha256", "fetched_at", "extraction_sha256",
    "setup_fingerprint",
]
_CSV_FIELD_LIMIT = 2 * 1024 * 1024
_CSV_LOCK = Lock()


def rows_from_csv(text: str) -> list[dict]:
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = []
    citation_numbers = set()
    row_number = 1
    # The CSV limit is shared by readers, so serialize lineage parses while raising it.
    with _CSV_LOCK:
        previous_limit = csv.field_size_limit()
        csv.field_size_limit(max(previous_limit, _CSV_FIELD_LIMIT))
        try:
            if next(reader, None) != _LINEAGE_HEADER:
                raise ValueError("the header is not the lineage header")

            row_number = 2
            for cells in reader:
                if len(rows) == 500:
                    raise ValueError("more than 500 rows")
                if len(cells) != len(_LINEAGE_HEADER):
                    raise ValueError(f"row {row_number} does not have 40 cells")
                number = cells[0]
                if not re.fullmatch(r"[1-9][0-9]{0,5}", number):
                    raise ValueError(f"row {row_number} has no citation number")
                if number in citation_numbers:
                    raise ValueError(f"citation number {number} is repeated")
                citation_numbers.add(number)
                rows.append(dict(zip(_LINEAGE_HEADER, cells)))
                row_number += 1
        except csv.Error as exc:
            if row_number == 1:
                raise ValueError("the header is not the lineage header") from exc
            if len(rows) == 500:
                raise ValueError("more than 500 rows") from exc
            raise ValueError(f"row {row_number} does not have 40 cells") from exc
        finally:
            csv.field_size_limit(previous_limit)
    return rows


_RECORDED = "recorded"
_UNMATCHED = "no matching call"
_EMPTY_TITLE = "Lineage of this answer"
_TEMPLATE = Path(build_lineage.__file__).with_name("lineage_template.html")
_WRITE_LOCK = Lock()
_CITATION_TYPES = {"tagged fact": "fact", "computed figure": "calc", "text": "quote"}
_CITATION_COLUMNS = (
    "section", "claim", "handle", "kind", "company", "form", "filed", "metric",
    "tag", "period_start", "period_end", "unit", "value", "display", "scale",
    "display_source", "block", "row", "position", "start", "end", "quote",
    "call_sequence", "call_tool", "call_arguments", "call_id", "call_recorded",
    "payload_sha256", "inputs",
)

CONFIG = {
    **build_lineage.load_config(None),
    "title": _EMPTY_TITLE,
    "howto": (
        "Left to right: the SEC's copy of each filing, the filing, the inputs of computed "
        "figures, each cited figure or quotation, the answer. Click a node to see its "
        "lineage row. Dashed or 'lead' edges are citations with no matching tool call."
    ),
    "types": [
        ["sec_document", "SEC copy", "c3", "rect"],
        ["filing", "Filing", "c1", "rect"],
        ["input", "Input", "c4", "circle"],
        ["fact", "Tagged fact", "c2", "rect"],
        ["calc", "Computed figure", "c7", "poly"],
        ["quote", "Quotation", "c5", "rect"],
        ["answer", "Answer", "c6", "circle"],
    ],
    "lanes": [[0, "SEC copies"], [1, "Filings"], [2, "Inputs"], [3, "Citations"], [4, "Answer"]],
    "layers": {"sec_document": 0, "filing": 1, "input": 2, "fact": 3, "calc": 3, "quote": 3, "answer": 4},
    "certainty_classes": {"mapping": [], "fact": [_RECORDED], "lead": [_UNMATCHED]},
}


def _add_filing(graph: build_lineage.Graph, row: dict, cite_id: str) -> None:
    accession = row["accession"]
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return

    filing_id = f"filing:{accession}"
    if filing_id not in graph.nodes:
        sec_id = f"sec:{accession}"
        digest = row["document_sha256"]
        graph.node(sec_id, "sec_document", f"SEC copy {accession}",
                   sec_url=row["sec_url"], link=row["link"], document_sha256=digest)
        graph.node(filing_id, "filing", f"{row['company']} {accession}", **{
            key: row[key] for key in (
                "company", "form", "filed", "accession", "document_sha256", "extraction_sha256", "fetched_at",
            )
        })
        served = graph.edge(sec_id, filing_id, "served", None, certainty=_RECORDED)
        served["evidence"].append(row["sec_url"])
        if digest:
            served["evidence"].append(f"SHA-256 {digest}")

    certainty = _UNMATCHED if row["call_sequence"] == _UNMATCHED else _RECORDED
    graph.edge(filing_id, cite_id, "cited_from", f"row {row['n']}, {row['handle']}", certainty=certainty)


def _add_citation(graph: build_lineage.Graph, row: dict) -> None:
    number = row["n"]
    cite_id = f"cite:{number}"
    citation_type = _CITATION_TYPES.get(row["kind"])
    if citation_type is None:
        raise ValueError(f"citation number {number} has an unknown kind")
    if citation_type == "quote":
        label = f"[{number}] “{row['quote'][:60]}”"
    else:
        label = f"[{number}] {row['metric']} {row['display']} {row['unit']}"
    graph.node(cite_id, citation_type, label, printed_label=row["label"],
               **{key: row[key] for key in _CITATION_COLUMNS})
    cites = graph.edge(cite_id, "answer", "cites", None, certainty=_RECORDED)
    cites["evidence"].append(row["claim"])
    _add_filing(graph, row, cite_id)

    if citation_type == "calc" and row["inputs"]:
        inputs = re.split(r"; (?=(?:plus|minus|over|current|prior) )", row["inputs"])
        for index, input_text in enumerate(inputs):
            input_id = f"input:{number}:{index}"
            graph.node(input_id, "input", input_text, role=input_text.partition(" ")[0])
            graph.edge(input_id, cite_id, "input_to", input_text, certainty=_RECORDED)


def render_graph(text: str) -> str:
    rows = rows_from_csv(text)
    graph = build_lineage.Graph()
    config = CONFIG.copy()
    if rows:
        answer = {key: rows[0][key] for key in ("question_id", "setup_fingerprint", "store_sha256")}
        graph.node("answer", "answer", "Answer", **answer)
        config["title"] = f"Lineage of answer {answer['question_id']}"
        for row in rows:
            _add_citation(graph, row)
    else:
        graph.node("answer", "answer", "Answer (no cited figure or quotation)")

    with tempfile.TemporaryDirectory() as directory:
        # The builder reads its module-level date throughout the write.
        with _WRITE_LOCK:
            build_lineage.TODAY = date.today().isoformat()
            build_lineage.write_outputs(graph, directory, config, _TEMPLATE)
        html = (Path(directory) / "lineage_graph.html").read_bytes().decode("utf-8")

    # A literal "<" in JSON can change how the HTML parser reads the script.
    return "\n".join(
        line.replace("<", r"\u003c") if line.startswith("const DATA = ") else line
        for line in html.split("\n")
    )
