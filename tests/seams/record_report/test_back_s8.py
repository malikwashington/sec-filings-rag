"""A hand-written saved record crosses stdin into the real Node report renderer."""
import hashlib
import json
import re
import subprocess
import unittest
from copy import deepcopy
from decimal import ROUND_HALF_EVEN, Decimal
from html.parser import HTMLParser

from tests.seams.record_report.test_back_s4b import FIXTURE, NODE, ROOT, TableRows
from tests.seams.record_report.test_front_s8 import (
    COMPARE, FIGURE, METRIC, NAMES, NO_CLAIM, OUTSIDE, OVERVIEW, PASSAGE, TOPIC, WORDING,
    code_gap, expected_rows, resolution, workflow,
)


def handwritten(comparison=True):
    data = json.loads(FIXTURE.read_bytes())
    fact, quote = [deepcopy(b["parts"][1]) for b in data["sections"][0]["blocks"]]
    if comparison:
        fact["rendered"].update(company="GOOGL", accession="0001652044-26-000018", filed="2026-02-05",
                                sec_url="https://www.sec.gov/Archives/edgar/data/1652044/000165204426000018/report.htm")
    quote["rendered"]["company"] = "NVDA"

    def block(text, *refs):
        return {"type": "claim", "parts": [{"text": text}, *refs]}

    blocks = [block(PASSAGE, quote)]
    if comparison:
        blocks.extend([block(COMPARE, quote, fact), block(FIGURE, fact)])
    else:
        blocks[0]["parts"].append(fact)
    data["sections"] = [{"kind": "discussion", "blocks": blocks},
                        {"kind": "summary", "blocks": [block(OVERVIEW, quote)]}]
    data["reply"] = {"sections": deepcopy(data["sections"]), "not_found": []}
    for section in data["reply"]["sections"]:
        for item in section["blocks"]:
            for part in item["parts"]:
                part.pop("rendered", None)
    data.update(resolution=resolution(), unavailable=expected_rows(), not_found=[code_gap("GOOGL")], rejected=[])
    data["scope"]["tickers"] = []
    data["settings"]["ask_mode"] = "workflow"
    data["instructions_version"] = "s8-1w"

    actions, batches = [], []
    template = data["ledger"][0]
    data["ledger"] = []
    for i, (ticker, handles) in enumerate((("NVDA", [quote["ref"], "S-0001045810-25-000023/0@0-15"]),
                                           ("GOOGL", ["S-0001652044-26-000018/0@0-19"])), 1):
        args = dict(tickers=[ticker], query="risks", k=20, chars=1200)
        actions.append(dict(need=f"n{i}", tool="search_text", arguments=args, sequence=i))
        data["ledger"].append(dict(template, sequence=i, call_id=f"call-{i}", tool="search_text", arguments=args,
                                   matched=False, handles=handles))
        batches.append(dict(ticker=ticker, sequence=i, batch=1, model="stand-in", rubric="judge-1", status="scored",
                            none_answer=i == 2, usage={}, grades=[
                                dict(handle=h, grade="part" if h == quote["ref"] else "not relevant") for h in handles]))
    handles = [quote["ref"]]
    data["ledger"].append(dict(template, sequence=7, call_id="call-7", tool="select_evidence",
                               arguments={"handles": handles}, handles=handles))
    selections = [dict(ticker="NVDA", sequence=7, handles=handles)]
    sale_ticker = fact["rendered"]["company"]
    for seq, row in [(3, dict(ticker=sale_ticker, metric="revenue", span="year", period_end="2026-01-25")),
                     *((r["sequence"], r) for r in data["unavailable"] if r["sequence"] is not None)]:
        args = {"tickers": [row["ticker"]], "metric": row["metric"], "span": row["span"]}
        if row["period_end"]:
            args["period_end"] = row["period_end"]
        data["ledger"].append(dict(template, sequence=seq, call_id=f"call-{seq}", arguments=args, matched=seq != 6,
                                   disposition="error" if seq == 6 else "served", handles=[fact["ref"]] if seq == 3 else []))
        if seq in (3, 4):
            actions.append(dict(need=f"n{seq}", tool="get_facts", arguments=args, sequence=seq))
    data["ledger"].sort(key=lambda e: e["sequence"])
    data["workflow"] = workflow(actions, batches, selections, "NVDA", "GOOGL", sale_ticker)
    return data


def loop_record(comparison):
    data = handwritten(comparison)
    data.update(workflow=None, not_found=[], instructions_version="s4-1")
    data["scope"]["tickers"] = ["GOOGL", "NVDA"]
    data["settings"]["ask_mode"] = "loop"
    data["unavailable"] = [r for r in data["unavailable"] if r["sequence"] in (5, 6) or r["ticker"] == "OUT"]
    data["ledger"] = [e for e in data["ledger"] if e["tool"] != "select_evidence"]
    for entry in data["ledger"]:
        if entry["tool"] == "search_text":
            entry["matched"] = True
    return data


class ReaderText(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.words = []
        self.citation_links = []
        self.cited_text = []
        self.quotes = []
        self.quote_start = None
        self.after_link = 0
        self.anchor = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.anchor = (dict(attrs).get("href") or "", len(self.words))
        if tag == "blockquote":
            self.quote_start = len(self.words)

    def handle_data(self, data):
        self.words.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            href, start = self.anchor
            label = "".join(self.words[start:]).strip()
            if re.fullmatch(r"\[\d+\]", label):
                self.citation_links.append((href, label))
                self.cited_text.append("".join(self.words[self.after_link:start]))
                self.after_link = len(self.words)
            self.anchor = None
        if tag == "blockquote" and self.quote_start is not None:
            self.quotes.append("".join(self.words[self.quote_start:]))
            self.quote_start = None


def visible(html):
    return "".join(ReaderText(html).words)


def render(serialized):
    program = """
        import { readFileSync } from 'node:fs';
        import { renderBody } from './web/report/render.mjs';
        process.stdout.write(renderBody(JSON.parse(readFileSync(0, 'utf8'))));
    """
    proc = subprocess.run([NODE, "--input-type=module", "-e", program], cwd=ROOT, input=serialized,
                          capture_output=True, check=True, timeout=30)
    return proc.stdout.decode()


def headings(html):
    return [(visible(m[2]).strip(), m.start(), m.end())
            for m in re.finditer(r"<h([1-6])\b[^>]*>(.*?)</h\1>", html, re.I | re.S)]


def printed_usd(evidence):
    """A USD figure as the report prints it: $215.9B, $4.5M, or the whole amount with commas."""
    value = abs(Decimal(evidence["value"]))
    for size, letter in ((10 ** 9, "B"), (10 ** 6, "M")):
        if value >= size:
            return f"${(value / size).quantize(Decimal('0.1'), rounding=ROUND_HALF_EVEN)}{letter}"
    return f"${value:,}"


def heading(ticker):
    return f"{NAMES[ticker]} ({ticker})"


def counts(gathered, relevant):
    # The counts are the first line under a company's heading, not part of the heading.
    # The report prints "1 passages", so the plural is not pinned.
    return re.compile(rf"{gathered} passages? gathered, {relevant} judged relevant")


def answer_digest(html):
    # Both single-company fixtures cite a figure. RN35 pins the answer
    # bytes as the 2026-12-02 body cleanup (B1) prints them, while RN33 can change the
    # header and RD16 can change lineage.
    start = html.index("</header>") + len("</header>")
    stop = html.index("<section><h2>Figures cited</h2>", start)
    return hashlib.sha256(html[start:stop].encode()).hexdigest()


def two_round_record():
    data = handwritten()
    trace = data["workflow"]
    first = trace["rounds"][0]
    nv, goog = first["judged"]
    # Eight relevant candidates compete for six places. Include a miss and
    # then an unscored retry, which counts as gathered only.
    new = [f"S-0001045810-26-000021/{n}@0-15" for n in range(20, 27)]
    grades = ["answers", "part", "related", "part", "part", "part", "part"]
    nv["grades"].extend(dict(handle=h, grade=g) for h, g in zip(new, grades))
    data["ledger"][0]["handles"] += new
    goog["status"] = "unscored"
    goog["grades"][0]["grade"] = "unscored"
    retry = "S-0001045810-26-000021/30@0-15"
    args = dict(first["actions"][0]["arguments"], query="foreign sales")
    retry_action = dict(need="n1", tool="search_text", arguments=args, sequence=7)
    batch = dict(nv, sequence=7, status="unscored", none_answer=False, grades=[dict(handle=retry, grade="unscored")])
    enough = deepcopy(first["enough"])
    first["enough"].update(verdict="gather_more")
    first["enough"]["needs"][0].update(state="partly", next={"action": "search", "value": args["query"]})
    trace["rounds"].append(dict(n=2, actions=[retry_action], judged=[batch], enough=enough))
    old_select = data["ledger"].pop()
    data["ledger"].append(dict(data["ledger"][0], sequence=7, call_id="call-7", arguments=args, handles=[retry]))
    chosen = [new[0], nv["grades"][0]["handle"], new[1], *new[3:6]]
    trace["selected"] = []
    for seq, (ticker, handles) in enumerate((("NVDA", chosen), ("GOOGL", [goog["grades"][0]["handle"]])), 8):
        data["ledger"].append(dict(old_select, sequence=seq, call_id=f"call-{seq}", arguments={"handles": handles},
                                   handles=handles))
        trace["selected"].append(dict(ticker=ticker, sequence=seq, handles=handles))
    return data


def assert_groups(case, html, data, comparison=True, active="NVDA", *, active_relevant=1, other_relevant=0):
    titles = headings(html)
    # The report-wide unavailable table follows the answer. Empty-company details
    # may themselves use headings and tables, so do not prescribe their markup.
    tables = [start for name, start, end in titles if name == "Not available, and why"]
    case.assertTrue(tables, "missing report-wide unavailable table")
    end_answer = min([tables[-1], *(s for name, s, _ in titles if name == "Figures cited")])
    answer = html[:end_answer]
    gathered = {"NVDA": 2, "GOOGL": 1}
    missing = "GOOGL" if active == "NVDA" else "NVDA"
    relevant_of = {active: active_relevant, missing: other_relevant}
    empty_heading = heading(missing)
    expected = {"Summary": [OVERVIEW], heading(active): [PASSAGE],
                empty_heading: [FIGURE] if comparison else []}
    if comparison:
        expected["Across companies"] = [COMPARE]
    groups = [(name, start, end) for name, start, end in headings(answer)
              if name in ("Summary", "Across companies") or re.search(r"\([A-Z][A-Z0-9.-]*\)", name)]
    if comparison:
        case.assertEqual([name for name, _, _ in groups], list(expected))
    else:
        # C2 leaves the order of an uncited company relative to cited ones open.
        case.assertCountEqual([name for name, _, _ in groups], list(expected))
        case.assertEqual(groups[0][0], "Summary")

    case.assertEqual(visible(answer).count(NO_CLAIM), int(not comparison))
    for marker in (OVERVIEW, PASSAGE, FIGURE, COMPARE):
        case.assertEqual(visible(answer).count(marker), sum(marker in xs for xs in expected.values()), marker)
    cited = [part["rendered"] for section in data["sections"] for block in section["blocks"]
             for part in block["parts"] if "ref" in part]
    for i, (title, _, end) in enumerate(groups):
        stop = groups[i + 1][1] if i + 1 < len(groups) else len(answer)
        group = ReaderText(answer[end:stop])
        text = "".join(group.words)
        for marker in expected[title]:
            case.assertEqual(text.count(marker), 1, title)
        company = next((t for t in gathered if f"({t})" in title), None)
        if company and data["workflow"] is not None:
            case.assertRegex(text, "^" + counts(gathered[company], relevant_of[company]).pattern, title)
        # Original citation numbers survive regrouping; a comparison keeps both refs.
        numbers = {OVERVIEW: [5 if comparison else 3], PASSAGE: [1] if comparison else [1, 2],
                   FIGURE: [4], COMPARE: [2, 3]}
        wanted = [n for marker in expected[title] for n in numbers[marker]]
        case.assertEqual(group.citation_links, [(f"#L{n}", f"[{n}]") for n in wanted], title)
        # A claim prints its sentence and citations first, then the quotation of each text
        # citation (in citation order) under it.
        # The plain Summary quotes nothing.
        quoted = [] if title == "Summary" else [cited[n - 1]["quote"] for n in wanted if cited[n - 1]["kind"] == "text"]
        case.assertEqual(group.quotes, quoted, title)
        for n, surrounding in zip(wanted, group.cited_text):
            if cited[n - 1]["kind"] != "text":
                # The figure is printed with units ($215.9B) before its citation.
                case.assertEqual(cited[n - 1]["unit"], "USD")
                case.assertIn(printed_usd(cited[n - 1]), surrounding, (title, n))
        if not comparison and title == empty_heading:
            for marker in (NO_CLAIM, TOPIC, WORDING, "cash", "not found in the filings searched"):
                case.assertEqual(text.count(marker), 1, marker)
            for foreign in ("desk_sales", "no tag found", OUTSIDE, METRIC):
                case.assertNotIn(foreign, text)
            for gap in data["not_found"]:
                if gap["subject"] != missing and "need" in gap:
                    case.assertNotIn(gap["need"], text)


def assert_unavailable_table(case, html, missing="GOOGL"):
    titles = headings(html)
    unavailable = [end for name, _, end in titles if name == "Not available, and why"]
    case.assertTrue(unavailable)
    gap_lists = [(start, end) for name, start, end in titles if name == "Not found" and start > unavailable[-1]]
    case.assertEqual(len(gap_lists), 1, "one report-wide Not found list")
    start, _ = gap_lists[0]
    table = TableRows()
    table.feed(html[unavailable[-1]:start])
    table.close()
    rows = [["Company", "Metric", "Period", "Why", "Call"]]
    for row in expected_rows(missing):
        rows.append(["" if row[k] is None else str(row[k]) for k in
                     ("ticker", "metric", "period_end", "status", "sequence")])
    case.assertEqual(table.tables, [rows])
    all_tables = TableRows()
    all_tables.feed(html)
    case.assertEqual(all_tables.tables.count(rows), 1, "duplicated report-wide table")


def assert_passage_item(case, html, missing="GOOGL"):
    titles = headings(html)
    lists = [end for name, _, end in titles if name == "Not found"]
    case.assertTrue(lists, "missing report-wide Not found list")
    end = lists[-1]
    stop = next((s for _, s, _ in titles if s >= end), len(html))
    items = re.findall(r"<li\b[^>]*>(.*?)</li>", html[end:stop], re.I | re.S)
    case.assertEqual(len(items), 1)
    text = visible(items[0])
    for fragment in (missing, WORDING, TOPIC):
        case.assertEqual(text.count(fragment), 1, text)
    case.assertLess(text.index(WORDING), text.index(TOPIC))


@unittest.skipUnless(NODE, "record/report consumer needs Node.js")
class MarketBodyTests(unittest.TestCase):
    def test_groups_counts_and_comparison(self):
        data = handwritten()
        assert_groups(self, render(json.dumps(data).encode()), data)

    def test_empty_company_has_its_own_gaps(self):
        data = handwritten(comparison=False)
        foreign_topic = "overdue receivables"
        trace = data["workflow"]
        trace["needs"]["items"].append(dict(id="n5", company="NVDA", kind="passage", topic=foreign_topic,
                                           metric=None, period=None))
        trace["unmet"].append(dict(need="n5", ticker="NVDA", metric=None, topic=foreign_topic))
        trace["rounds"][0]["enough"]["needs"].append(dict(id="n5", state="not_met",
                                                         next={"action": "give_up", "value": None}))
        data["not_found"].append(dict(code_gap("NVDA"), need=foreign_topic))
        assert_groups(self, render(json.dumps(data).encode()), data, comparison=False)

    def test_two_quotations_from_one_company_stay_together(self):
        data = handwritten(comparison=False)
        parts = data["sections"][0]["blocks"][0]["parts"]
        second = deepcopy(parts[1])
        batch = data["workflow"]["rounds"][0]["judged"][0]
        handle = batch["grades"][1]["handle"]
        batch["grades"][1]["grade"] = "related"
        second["ref"] = handle
        accession = "0001045810-25-000023"
        url = "https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/report.htm"
        second["rendered"].update(quote="Demand softened", context="Demand softened after year end.",
                                  accession=accession, sec_url=url, link=url, filed="2025-02-26", block=0,
                                  start=0, end=15)
        parts[-1] = second
        data["reply"]["sections"][0]["blocks"][0]["parts"][-1] = {"ref": handle}
        handles = [parts[1]["ref"], handle]
        data["workflow"]["selected"][0]["handles"] = handles
        data["ledger"][-1].update(arguments={"handles": handles}, handles=handles)
        assert_groups(self, render(json.dumps(data).encode()), data, comparison=False, active_relevant=2)

    def test_judge_totals_across_rounds_and_unscored_company(self):
        for status, grade, relevant in (("unscored", "unscored", 8), ("scored", "related", 9)):
            with self.subTest(retry=status):
                data = two_round_record()
                retry = data["workflow"]["rounds"][1]["judged"][0]
                retry.update(status=status, none_answer=grade == "related")
                retry["grades"][0]["grade"] = grade
                html = render(json.dumps(data).encode())
                lines = {visible(name).strip(): visible(line).strip() for name, line in re.findall(
                    r'<h2>([^<]*\([A-Z]+\))</h2><p class="passage-count">(.*?)</p>', html, re.S)}
                self.assertEqual(lines[heading("NVDA")], f"10 passages gathered, {relevant} judged relevant")
                self.assertEqual(lines[heading("GOOGL")],
                                 "1 passages gathered, relevance not judged (the judge's reply could not be read)")

    def test_resolved_scope_in_header(self):
        data = handwritten()
        header = render(json.dumps(data).encode()).split("</header>", 1)[0]
        companies = re.search(r'<th scope="row">Companies</th><td>(.*?)</td>', header, re.S)
        self.assertIsNotNone(companies)
        for text in ("GOOGL", "NVDA", "named in the question"):
            self.assertIn(text, companies[1])
        for text in ("OUT", "every company in the corpus"):
            self.assertNotIn(text, companies[1])

    def test_nonworkflow_groups_two_cited_companies(self):
        data = loop_record(comparison=True)
        assert_groups(self, render(json.dumps(data).encode()), data)

    def test_nonworkflow_single_company_answer_bytes(self):
        """DELIBERATE PIN. One cited company keeps the original answer bytes."""
        data = loop_record(comparison=False)
        self.assertEqual(answer_digest(render(json.dumps(data).encode())),
                         "7ea6ebcb9c38ecb4639dab2c985d36c19d150ad4da9c3093fcaaf50c4f660385")

    def test_global_unavailable_table(self):
        """DELIBERATE PIN. D3 keeps escaped cells and blanks for all three null fields."""
        assert_unavailable_table(self, render(json.dumps(handwritten()).encode()))

    def test_global_passage_need(self):
        assert_passage_item(self, render(json.dumps(handwritten()).encode()))
