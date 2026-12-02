"""S8c packaged resources: WJ2 (design C2) and AL2 (design F2)."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import canonical, companies  # noqa: E402

RESOURCES = ROOT / "filingqa" / "resources"
LEGACY_WORKFLOW_SHA256 = "049b9241da5d53655b3c3cef9f485a752aca67bf1ec3b9c8195329e5ec1d0fe9"
LEGACY_ALIASES_SHA256 = "eb9971278e6b1cd498339a46d1da3454970e77e4114c05f61d8a5cfa226acf10"
PHARMA_LABELS = ["Pharmaceuticals", "Biotechnology"]
PHARMA_ALIASES = {
    "big pharma": PHARMA_LABELS,
    "pharma": PHARMA_LABELS,
    "pharmaceutical": PHARMA_LABELS,
    "pharmaceuticals": PHARMA_LABELS,
    "pharmaceutical companies": PHARMA_LABELS,
    "drug companies": PHARMA_LABELS,
    "drug makers": PHARMA_LABELS,
    "biopharma": PHARMA_LABELS,
    "drugmakers": PHARMA_LABELS,
}
PHARMA_TICKERS = {
    "Pharmaceuticals": ["BMY", "JNJ", "LLY", "MRK", "PFE", "VTRS", "ZTS"],
    "Biotechnology": ["ABBV", "AMGN", "BIIB", "GILD", "INCY", "MRNA", "REGN", "VRTX"],
}
PHARMA_QUESTION = "What regulatory risks do the major pharmaceutical companies face?"


def resource_bytes(case, name):
    path = RESOURCES / name
    case.assertTrue(path.is_file(), f"missing filingqa/resources/{name}")
    return path.read_bytes()


def load(case, name):
    return json.loads(resource_bytes(case, name).decode("utf-8"))


def table_with_filings(tickers):
    with tempfile.TemporaryDirectory() as folder:
        store = Path(folder) / "store.sqlite"
        with closing(sqlite3.connect(store)) as db, db:
            db.execute("CREATE TABLE filing (ticker TEXT NOT NULL)")
            db.executemany("INSERT INTO filing (ticker) VALUES (?)", ((ticker,) for ticker in tickers))
        return companies.load(store_path=store)


class WorkflowResourceTests(unittest.TestCase):
    def test_new_bounds_and_every_other_value(self):
        workflow = load(self, "workflow.json")
        bounds = workflow["defaults"]["bounds"]
        self.assertEqual(bounds, {
            "companies": 8,
            "candidate_searches": 3,
            "cost_usd": "5.00",
            "needs_per_company": 4,
            "rounds": 3,
            "seconds": 90,
        })
        for key in ("needs_per_company", "candidate_searches"):
            self.assertIs(type(bounds[key]), int, key)
        legacy = deepcopy(workflow)
        del legacy["defaults"]["bounds"]["needs_per_company"]
        del legacy["defaults"]["bounds"]["candidate_searches"]
        # WJ4/WJ5 raised these three; everything else must still hash as it did.
        legacy["defaults"]["bounds"].update(rounds=2, cost_usd="0.75", seconds=60)
        self.assertEqual(hashlib.sha256(canonical(legacy)).hexdigest(), LEGACY_WORKFLOW_SHA256)

    def test_canonical_bytes(self):
        """DELIBERATE PIN: WJ2 retains canonical JSON bytes."""
        raw = resource_bytes(self, "workflow.json")
        self.assertEqual(raw, canonical(json.loads(raw)))

    def test_no_final_line_break(self):
        """DELIBERATE PIN: WJ2 retains the resource file's absent final line break."""
        self.assertFalse(resource_bytes(self, "workflow.json").endswith((b"\r", b"\n")))


class CompanyAliasResourceTests(unittest.TestCase):
    def test_nine_f2_entries_and_every_other_value(self):
        aliases = load(self, "company_aliases.json")
        sectors = aliases["sectors"]
        self.assertEqual({phrase: sectors.get(phrase) for phrase in PHARMA_ALIASES}, PHARMA_ALIASES)

        legacy = deepcopy(aliases)
        for phrase in ("big pharma", "pharma"):
            legacy["sectors"][phrase] = ["Pharmaceuticals"]
        for phrase in PHARMA_ALIASES.keys() - {"big pharma", "pharma", "drugmakers"}:
            del legacy["sectors"][phrase]
        self.assertEqual(hashlib.sha256(canonical(legacy)).hexdigest(), LEGACY_ALIASES_SHA256)

    def test_canonical_bytes(self):
        """DELIBERATE PIN: AL2 retains canonical JSON bytes."""
        raw = resource_bytes(self, "company_aliases.json")
        self.assertEqual(raw, canonical(json.loads(raw)))

    def test_no_final_line_break(self):
        """DELIBERATE PIN: AL2 retains the resource file's absent final line break."""
        self.assertFalse(resource_bytes(self, "company_aliases.json").endswith((b"\r", b"\n")))

    def test_every_sector_target_is_a_real_sub_industry(self):
        """DELIBERATE PIN: every hand sector target is a label in the real company table."""
        table = companies.load()
        labels = {company["sub_industry"] for company in table.companies}
        self.assertTrue(labels)
        for phrase, targets in table.aliases["sectors"].items():
            with self.subTest(phrase=phrase):
                self.assertEqual(set(targets) - labels, set())

    def assert_resolves_to(self, table, question, expected, matched_text):
        answer = companies.resolve(table, question)
        self.assertEqual(answer["companies"], [])
        self.assertEqual(answer["not_in_corpus"], [])
        self.assertCountEqual(
            answer["sectors"],
            [{"label": label, "tickers": tickers, "text": matched_text}
             for label, tickers in expected.items()],
        )

    def test_pharmaceutical_question_resolves_both_labels_and_fifteen_members(self):
        table = table_with_filings(PHARMA_TICKERS["Pharmaceuticals"] + PHARMA_TICKERS["Biotechnology"])
        self.assert_resolves_to(table, PHARMA_QUESTION, PHARMA_TICKERS, "pharmaceutical companies")

    def test_bare_pharmaceutical_spellings_resolve_both_labels(self):
        table = table_with_filings(PHARMA_TICKERS["Pharmaceuticals"] + PHARMA_TICKERS["Biotechnology"])
        for phrase in ("pharmaceutical", "pharmaceuticals"):
            with self.subTest(phrase=phrase):
                question = f"What regulatory risks does the {phrase} sector face?"
                self.assert_resolves_to(table, question, PHARMA_TICKERS, phrase)

    def test_pharmaceutical_question_returns_only_stored_sector_members(self):
        expected = {
            "Pharmaceuticals": PHARMA_TICKERS["Pharmaceuticals"],
            "Biotechnology": [ticker for ticker in PHARMA_TICKERS["Biotechnology"] if ticker != "ABBV"],
        }
        table = table_with_filings(expected["Pharmaceuticals"] + expected["Biotechnology"] + ["AAPL"])
        self.assert_resolves_to(table, PHARMA_QUESTION, expected, "pharmaceutical companies")


if __name__ == "__main__":
    unittest.main()
