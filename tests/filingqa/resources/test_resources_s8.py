"""The S8 packaged resources, AL1 (B4), WJ1 (W4/W6/W7/W8) and IS3 (C5)."""

import hashlib
import json
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import canonical  # noqa: E402

RESOURCES = ROOT / "filingqa" / "resources"
OPUS = "claude-opus-5-5"

# B4. List order is part of the hand-kept file.
ALIASES = {
    "v": 1,
    "names": {
        "google": "GOOGL", "jpmorgan": "JPM", "jp morgan": "JPM", "j p morgan": "JPM",
        "berkshire": "BRK.B", "bofa": "BAC", "citi": "C", "coke": "KO", "pepsi": "PEP",
        "exxon": "XOM", "disney": "DIS", "lilly": "LLY", "j and j": "JNJ", "p and g": "PG",
        "goldman": "GS", "schwab": "SCHW", "amex": "AXP", "conoco": "COP", "bms": "BMY",
        "bristol myers": "BMY", "john deere": "DE", "unitedhealthcare": "UNH",
        "united health": "UNH", "bny mellon": "BNY", "bank of new york": "BNY",
        "ge aerospace": "GE", "dr pepper": "KDP", "chipotle": "CMG", "thermo fisher": "TMO",
        "t rowe price": "TROW", "t rowe": "TROW", "palo alto": "PANW", "lockheed": "LMT",
        "northrop": "NOC",
    },
    "common_words": [
        "target", "block", "square", "progressive", "waters", "travelers", "everest", "monster",
        "charter", "ball", "southern",
    ],
    "ticker_words": [
        "ALL", "ARE", "BE", "BEN", "CF", "DD", "DE", "DOC", "ECHO", "ED", "EL", "ES", "FAST",
        "FIX", "GEN", "HAS", "ICE", "IP", "IR", "IT", "KEY", "LOW", "MA", "MO", "NOW", "ON",
        "PM", "SO",
    ],
    "sectors": {
        "banks": ["Diversified Banks", "Regional Banks"],
        "big banks": ["Diversified Banks"],
        "pharma": ["Pharmaceuticals", "Biotechnology"],
        "big pharma": ["Pharmaceuticals", "Biotechnology"],
        "pharmaceutical": ["Pharmaceuticals", "Biotechnology"],
        "pharmaceuticals": ["Pharmaceuticals", "Biotechnology"],
        "pharmaceutical companies": ["Pharmaceuticals", "Biotechnology"],
        "drug companies": ["Pharmaceuticals", "Biotechnology"],
        "drug makers": ["Pharmaceuticals", "Biotechnology"],
        "biopharma": ["Pharmaceuticals", "Biotechnology"],
        "drugmakers": ["Pharmaceuticals", "Biotechnology"],
        "biotech": ["Biotechnology"],
        "chipmakers": ["Semiconductors"],
        "chip makers": ["Semiconductors"],
        "big oil": ["Integrated Oil & Gas"],
        "oil majors": ["Integrated Oil & Gas"],
        "oil companies": [
            "Integrated Oil & Gas", "Oil & Gas Exploration & Production",
            "Oil & Gas Refining & Marketing",
        ],
        "refiners": ["Oil & Gas Refining & Marketing"],
        "insurers": ["Property & Casualty Insurance", "Multi-line Insurance", "Reinsurance"],
        "health insurers": ["Managed Health Care"],
        "defense contractors": ["Aerospace & Defense"],
        "payment companies": ["Transaction & Payment Processing Services"],
        "payments companies": ["Transaction & Payment Processing Services"],
        "asset managers": ["Asset Management & Custody Banks"],
        "automakers": ["Automobile Manufacturers"],
        "carmakers": ["Automobile Manufacturers"],
        "beverage companies": ["Soft Drinks & Non-alcoholic Beverages"],
        "software companies": ["Application Software", "Systems Software"],
        "telecoms": ["Integrated Telecommunication Services"],
    },
}

NEEDS_TEXT = (
    "You plan the evidence needed to answer a question about SEC 10-K and 10-Q filings. Do not "
    "answer it. Use only the question and the lists given. List each thing that must be in hand "
    "to answer: a passage (what a company said), a fact (a reported figure, by metric name from "
    "the list), or a calculated figure (by metric name from the list). Name a company by ticker "
    "or name, or write \"each\" for every company in scope. If the question names a theme or "
    "group the resolution does not cover, propose up to 8 companies or up to 3 sub-industry "
    "labels from the list. Give up to 4 short search phrases (2 to 5 plain words) for the "
    "subject. Give the period only if the question names one. A metric not in the list goes in "
    "unknown_metrics, never in a need."
)
JUDGE_TEXT = (
    "You judge passages from SEC filings (10-K and 10-Q) for how well they answer a question "
    "about one company. You are given the question, the company and numbered candidate "
    "passages, each with its company, form and filing date. Use only the question and the "
    "passages; do not use outside knowledge.\n"
    "Grades, best first:\n"
    "answers: the passage states the answer to the question (for the company and the period the "
    "question asks about).\n"
    "part: the passage states a necessary part of the answer.\n"
    "related: the passage is about the same company, subject and period but does not state the "
    "answer.\n"
    "Leave out a passage about another period that the question excludes, about another "
    "subject, or boilerplate (risk-factor lists, forward-looking statements, tables of "
    "contents, heading fragments).\n"
    "Reply with one JSON object and nothing else: {\"items\": [{\"n\": passage number, \"grade\": "
    "\"answers\"|\"part\"|\"related\"}, best first, at most 10], \"none_answer\": true|false}. "
    "\"none_answer\" is true when no candidate states the answer or a necessary part of it."
)
ENOUGH_TEXT = (
    "You decide whether the evidence gathered is enough to answer a question about SEC filings. "
    "Do not answer it. For each need, say whether the evidence listed for it meets it, partly "
    "meets it, or does not. For a need not met, choose one next action from: search (give a "
    "different search phrase of 2 to 5 plain words), other_period (give the period to try), "
    "other_form (10-K or 10-Q), give_up (the filings do not hold it). Then give one verdict: "
    "enough (the answer can be written from what is listed), gather_more, or cannot_answer "
    "(this corpus cannot answer the question)."
)

# W6 supplies the JSON Schema itself. W4 and W7 specify the reply shapes.
JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items", "none_answer"],
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["n", "grade"],
            "properties": {"n": {"type": "integer"},
                           "grade": {"type": "string", "enum": ["answers", "part", "related"]}},
        }},
        "none_answer": {"type": "boolean"},
    },
}

WORKFLOW_LINES = """- The evidence is given by company. Write one claim per finding, citing that company's evidence.
  Write a comparison between companies as its own claim citing each company it compares.
- Lines under "Not found in the filings searched" name what was looked for and not found.
  Say in not_found that it was not found. Do not fill it from other evidence."""
LOOP_LINES = """- You have at most {max_tool_calls} tool calls. A result may carry a note; follow it.
  When a note says to answer now, answer from what you have.
- tickers may be tickers or company names. Leave tickers out of search_text to search
  every company. To compare companies, name all of them in one search_text call."""
OLD_LOOP_LINES = """- You have at most {max_tool_calls} tool calls. The companies and forms in scope are given
  with the question. A company outside the scope is refused."""

# SHA-256 of the exact UTF-8 text shipped before IS3, independent of the file under test.
LEGACY = {
    "s3-1": ("loop", "58b59f0ea96fae18d8dbb50815afb5306b9df2faea3a3a6bb5c78ca26d89b347"),
    "s3-1r": ("retrieve", "4428befbf8aeca82c6d481fae294795c462bec97fe3c82ebbabfdccfe4e829ae"),
    "s4-1": ("loop", "736736efb86b9d89de83cdd69a1d4a9c5fe3b705307a535e11033a6fbde35a71"),
    "s4-1r": ("retrieve", "e93523e7bea5237f96088742ffd6e26793c048bcda770f7a5ad38fcf15363001"),
}


def resource_bytes(case, name):
    path = RESOURCES / name
    case.assertTrue(path.is_file(), f"missing filingqa/resources/{name}")
    return path.read_bytes()


def load(case, name):
    return json.loads(resource_bytes(case, name).decode("utf-8"))


def catalog(case):
    configured = os.environ.get("FILINGQA_TEST_CATALOG")
    if configured is not None:
        path = Path(configured).expanduser().resolve()
        case.assertTrue(path.is_file(), f"FILINGQA_TEST_CATALOG does not name a file: {path}")
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))

    # The supplied virtual environment lives in the full corpus checkout.
    locations = (ROOT / "data/catalog.sqlite", Path(sys.prefix).parent / "data/catalog.sqlite")
    for path in locations:
        if path.is_file():
            return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))
    case.skipTest("full corpus catalog absent at " + ", ".join(map(str, locations))
                  + "; set FILINGQA_TEST_CATALOG for a separate corpus checkout")


class AliasTests(unittest.TestCase):
    def test_canonical_b4_contents(self):
        # Includes the exact uppercase ticker words and normalized common words.
        self.assertEqual(resource_bytes(self, "company_aliases.json"), canonical(ALIASES))

    def test_catalog_tickers(self):
        names = load(self, "company_aliases.json")["names"]
        with catalog(self) as db:
            rows = db.execute("SELECT tickers FROM companies")
            tickers = {t.strip() for (tickers_csv,) in rows for t in tickers_csv.split(",")}
        self.assertEqual(set(names.values()) - tickers, set())

    def test_catalog_sub_industries(self):
        sectors = load(self, "company_aliases.json")["sectors"]
        with catalog(self) as db:
            labels = {row[0] for row in db.execute("SELECT DISTINCT gics_sub_industry FROM company_classes")}
        for sector, targets in sectors.items():
            with self.subTest(sector=sector):
                self.assertEqual(set(targets) - labels, set())


def schema_nodes(value):
    if isinstance(value, dict):
        yield value
        for key, child in value.items():
            if key in {"properties", "$defs", "definitions"}:
                for schema in child.values():
                    yield from schema_nodes(schema)
            else:
                yield from schema_nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from schema_nodes(child)


class WorkflowTests(unittest.TestCase):
    def rubric(self, name):
        return load(self, "workflow.json")["rubrics"][name]

    def test_version_and_rubric_keys(self):
        workflow = load(self, "workflow.json")
        self.assertEqual(set(workflow), {"v", "rubrics", "defaults", "prices"})
        self.assertEqual(canonical(workflow["v"]), b"1")
        self.assertEqual(set(workflow["rubrics"]), {"needs-1", "judge-1", "enough-1"})
        for name, rubric in workflow["rubrics"].items():
            self.assertEqual(set(rubric), {"text", "schema"}, name)

    def test_canonical_bytes(self):
        raw = resource_bytes(self, "workflow.json")
        self.assertEqual(raw, canonical(json.loads(raw)))

    def test_rubric_texts(self):
        # Read the W4 inline code span as the field name in the rendered prompt.
        self.assertEqual(self.rubric("needs-1")["text"], NEEDS_TEXT)
        self.assertEqual(self.rubric("judge-1")["text"], JUDGE_TEXT)
        self.assertEqual(self.rubric("enough-1")["text"], ENOUGH_TEXT)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_defaults_and_bounds(self):
        """DELIBERATE PIN on builds with WJ2. Compare the whole defaults object."""
        expected = {
            "effort": "low", "candidates": 20, "chars": 1200, "per_company": 6,
            "bounds": {"rounds": 2, "companies": 8, "cost_usd": "0.75", "seconds": 60,
                       "needs_per_company": 4, "candidate_searches": 3},
        }
        defaults = load(self, "workflow.json")["defaults"]
        model_keys = {"model", "models", "needs_model", "judge_model", "enough_model"}
        self.assertEqual(set(defaults) - model_keys, set(expected))
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(canonical(defaults[key]), canonical(value))

    def test_helper_models(self):
        defaults = load(self, "workflow.json")["defaults"]
        # WJ1 specifies one model for the three steps. W2 names each setting.
        if "model" in defaults:
            self.assertEqual(defaults["model"], OPUS)
        if "models" in defaults:
            self.assertEqual(defaults["models"], {step: OPUS for step in ("needs", "judge", "enough")})
        for step in ("needs", "judge", "enough"):
            with self.subTest(step=step):
                fallback = defaults.get("models", {}).get(step, defaults.get("model"))
                self.assertEqual(defaults.get(step + "_model", fallback), OPUS)

    def test_opus_price(self):
        self.assertEqual(load(self, "workflow.json")["prices"],
                         {OPUS: {"input": "4.00", "output": "20.00"}})

    def test_schema_constraints(self):
        # W4 and W7 describe types, homogeneous arrays, finite labels and closed
        # objects. W7 also relates state to next. Value checks belong to code.
        shape_keywords = {
            "type", "properties", "required", "additionalProperties", "items",
            "enum", "const", "anyOf", "oneOf", "allOf", "$ref", "$defs", "definitions",
            "$schema", "title", "description", "$comment",
        }
        members = {
            "needs-1": [
                {"companies", "sectors", "phrases", "period", "needs", "unknown_metrics"},
                {"id", "kind", "company", "topic", "metric", "period"},
            ],
            "enough-1": [{"needs", "verdict"}, {"id", "state", "next"}, {"action", "value"}],
        }
        for name, allowed_members in members.items():
            keywords = shape_keywords
            if name == "enough-1":
                keywords = keywords | {"if", "then", "else"}
            for node in schema_nodes(self.rubric(name)["schema"]):
                with self.subTest(rubric=name, node=node):
                    self.assertEqual(node.keys() - keywords, set())
                kinds = node.get("type", [])
                if ("object" in kinds or "additionalProperties" in node
                        or set(node.get("properties", {})) in allowed_members):
                    with self.subTest(rubric=name, properties=list(node.get("properties", {}))):
                        self.assertIs(node.get("additionalProperties"), False)
                        self.assertIn(set(node["properties"]), allowed_members)

    def test_judge_schema(self):
        self.assertEqual(canonical(self.rubric("judge-1")["schema"]), canonical(JUDGE_SCHEMA))

    def check_reply_shape(self, rubric, sample, fields, enums):
        # Exercise the schema as delivered to the client. No remote schema retrieval.
        schema = self.rubric(rubric)["schema"]
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, registry=Registry())
        self.assertTrue(validator.is_valid(sample), f"{rubric} rejects its example reply")
        # Also try the labels declared by the schema itself.
        labels = {"unknown"}
        for node in schema_nodes(schema):
            labels.update(value for value in node.get("enum", []) if isinstance(value, str))
            if isinstance(node.get("const"), str):
                labels.add(node["const"])
        for path, allowed in enums.items():
            fields.append((path, [], sorted(labels - set(allowed)) + [None, 1]))
        for path, allowed, refused in fields:
            for valid, values in ((True, allowed), (False, refused)):
                for value in values:
                    reply = deepcopy(sample)
                    parent = reply
                    for key in path[:-1]:
                        parent = parent[key]
                    parent[path[-1]] = value
                    with self.subTest(path=path, value=value):
                        self.assertEqual(validator.is_valid(reply), valid)

        def check_object(node, path):
            """Every displayed member is required and each object rejects undeclared keys."""
            if isinstance(node, list):
                for index, child in enumerate(node):
                    check_object(child, (*path, index))
            if isinstance(node, dict):
                for key in (*node, "__extra__"):
                    reply = deepcopy(sample)
                    parent = reply
                    for part in path:
                        parent = parent[part]
                    if key == "__extra__":
                        parent[key] = None
                    else:
                        del parent[key]
                    with self.subTest(path=path, changed_key=key):
                        self.assertFalse(validator.is_valid(reply))
                for key, child in node.items():
                    check_object(child, (*path, key))

        check_object(sample, ())
        for other in (None, [], 1, "reply"):
            self.assertFalse(validator.is_valid(other), other)

    def test_needs_schema(self):
        need = {"id": "n1", "kind": "passage", "company": "Exxon Mobil", "topic": "oil prices",
                "metric": None, "period": "2025"}
        fact = dict(need, id="n2", kind="fact", topic=None, metric="revenue", period="2025")
        calculated = dict(fact, id="n3", kind="calculated", metric="ebitda")
        sample = {
            "companies": ["COP", "Exxon Mobil"],
            "sectors": ["Integrated Oil & Gas", "Oil & Gas Exploration & Production"],
            "phrases": ["oil prices", "gas prices"], "period": None, "needs": [need],
            "unknown_metrics": ["oil_sales", "gas_sales"],
        }
        fields = [
            ((key,), [[]], [None, "XOM", [1], [None], ["valid string", 17], {}])
            for key in ("companies", "sectors", "phrases", "unknown_metrics")
        ]
        fields += [
            (("phrases",), [["oil prices", "refining costs", "capital spending", "cash flow", "gas prices"]], []),
            (("period",), [None, "2025", "Q3 2025", "unrecognized period"], [True, 2025, [], {}]),
            (("needs",), [[], [need, fact, calculated], [dict(need, id=f"n{i}") for i in range(1, 14)]],
             [None, need, ["n1"], [None], [need, dict(fact, id=2)]]),
            (("needs", 0, "id"), ["n2"], [None, 1, {}]),
            (("needs", 0, "company"), ["each", "XOM"], [None, 1, []]),
            (("needs", 0, "period"), [None, "Q3 2025"], []),
        ]
        for key in ("topic", "metric", "period"):
            fields.append((("needs", 0, key), [], [False, 2, [], {}]))
        self.check_reply_shape("needs-1", sample, fields, {
            ("needs", 0, "kind"): ["passage", "fact", "calculated"],
        })

    def test_enough_schema(self):
        action = {"action": "search", "value": "oil prices"}
        need = {"id": "n1", "state": "not_met", "next": action}
        met = {"id": "n2", "state": "met", "next": None}
        sample = {"needs": [need, met], "verdict": "gather_more"}
        other_actions = [
            {"action": "other_period", "value": "2025"},
            {"action": "other_form", "value": "10-K"},
            {"action": "give_up", "value": None},
        ]
        self.check_reply_shape("enough-1", sample, [
            (("needs",), [[], [met], [met, need]], [None, need, [1], [None], [met, dict(need, id=2)]]),
            (("verdict",), ["enough", "cannot_answer"], ["retry"]),
            (("needs", 0, "id"), ["n2"], [None, 1, []]),
            (("needs", 0, "state"), ["partly", "met"], ["unmet", None, 5]),
            (("needs", 0, "next"), [None, *other_actions], [[], "give_up", 0]),
            (("needs", 0, "next", "value"), ["x", "x" * 81], [False, 2, [], {}]),
            (("needs", 1, "next"), [action, *other_actions], []),
        ], {
            ("verdict",): ["enough", "gather_more", "cannot_answer"],
            ("needs", 0, "state"): ["met", "partly", "not_met"],
            ("needs", 0, "next", "action"): ["search", "other_period", "other_form", "give_up"],
        })


class InstructionTests(unittest.TestCase):
    def text(self, version):
        instructions = load(self, "instructions.json")
        self.assertIn(version, instructions)
        return instructions[version]["text"]

    def test_versions_and_modes(self):
        instructions = load(self, "instructions.json")
        modes = {"s8-1w": "workflow", "s8-1": "loop", "s8-1r": "retrieve"}
        self.assertEqual(set(instructions), set(LEGACY) | set(modes))
        for version, mode in modes.items():
            with self.subTest(version=version):
                self.assertEqual(set(instructions[version]), {"mode", "text"})
                self.assertEqual(instructions[version]["mode"], mode)

    def test_workflow_insertion(self):
        first, rest = self.text("s4-1r").split("\n\n", 1)
        # Retain the first paragraph and compare every line on both sides of the edit.
        self.assertIn(self.text("s8-1w"), [
            first + "\n\n" + WORKFLOW_LINES + after + rest for after in ("\n\n", "\n")
        ])

    def test_loop_replacement(self):
        original = self.text("s4-1")
        self.assertEqual(original.count(OLD_LOOP_LINES), 1)
        self.assertEqual(self.text("s8-1"), original.replace(OLD_LOOP_LINES, LOOP_LINES))

    def test_retrieve_copy(self):
        self.assertEqual(self.text("s8-1r"), self.text("s4-1r"))

    def test_placeholders(self):
        for version, expected in (("s8-1", 1), ("s8-1w", 0), ("s8-1r", 0)):
            text = self.text(version)
            for token in ("{metrics}", "{max_tool_calls}"):
                with self.subTest(version=version, token=token):
                    self.assertEqual(text.count(token), expected)

    def test_legacy_entries(self):
        """DELIBERATE PIN: IS3 preserves the four released modes and exact texts."""
        instructions = load(self, "instructions.json")
        for version, (mode, digest) in LEGACY.items():
            with self.subTest(version=version):
                entry = instructions[version]
                self.assertEqual(set(entry), {"mode", "text"})
                self.assertEqual(entry["mode"], mode)
                self.assertEqual(hashlib.sha256(entry["text"].encode("utf-8")).hexdigest(), digest)

    def test_no_final_line_break(self):
        """DELIBERATE PIN: S3 ruling 9 applies to each instruction text."""
        for version, entry in load(self, "instructions.json").items():
            self.assertFalse(entry["text"].endswith(("\r", "\n")), version)


if __name__ == "__main__":
    unittest.main()

