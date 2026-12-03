"""CB1 and CB2: build the derived company table (design-v1-s8.md B1 and B3).

Part H10's recommendation is tested here: this is a file-built resource, and the
builder leaves its catalog and submissions inputs untouched. Store membership
is not an input to this script.
"""
import contextlib
import hashlib
import importlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import canonical  # noqa: E402


COMPANIES = [
    (10, "Berkshire Hathaway Inc /DE/", "BRK.B,BRK.A"),
    (20, "Root Holdings Inc", "BRK"),
    (30, "Brown Forman Corporation", "BF.B"),
    (40, "JPMorgan Chase & Co.", "JPM"),
    (50, "The Alpha Holdings Group Inc /DE/", "ALPH"),
    (60, "Other Company Inc", "OTHR"),
    (70, "Meta Platforms, Inc.", "META"),
    (80, "Abx Systems Inc", "ABXS"),
    (90, "Abcd Systems Inc", "ABCD"),
    (100, "Unique Widgets Inc", "ACME"),
    (110, "Acme Technologies Inc", "ACT"),
    (120, "Acme Corporation", "ACM"),
    (130, "Beta Systems Technologies Inc", "BETA"),
    (140, "Missing Systems Inc", "MISS"),
    (150, "O'Brien & Straße Group 24, Inc. /NY/", "OBS-A"),
    (160, "Alphabet Inc.", "GOOGL,GOOG"),
    (170, "Root Predecessor Inc", "BRK"),
    (180, "Cedar Networks Inc", "CEDN"),
    (190, "Cedar Industries Inc", "CEDI"),
    (191, "Sysco Corp", "SYY"),
    (192, "Thermo Fisher Scientific Inc", "TMO"),
    (193, "Bank of the Ozarks Inc", "OZRK"),
    (194, "Northstar Telecom Inc", "NST"),
    (195, "Smith&Jones-North Inc", "SJN"),
]

SUBMISSIONS = {
    10: {"tickers": ["BRK-B", "AMJB", "JPM-PC", "JPM-A", "BRK-WT"], "formerNames": []},
    20: {"tickers": ["BRK", "NOTE"], "formerNames": []},
    30: {"tickers": ["BF-A", "BF-B", "VYLD"], "formerNames": []},
    40: {"tickers": ["JPM", "JPM-A", "JPM-PC", "AMJB"], "formerNames": []},
    50: {
        "tickers": ["ALPH"],
        "formerNames": [
            {"name": "The Former Technologies Corporation /DE/"},
            {"name": "Other Inc"},
            {"name": "Meta Incorporated"},
            {"name": "Other Energy Inc"},
            {"name": "IT Systems Inc"},
            {"name": "Echo Technologies Ltd"},
        ],
    },
    70: {"tickers": ["META", "METAM"], "formerNames": [{"name": "Facebook Inc"}]},
    150: {"tickers": ["OBS.C"], "formerNames": []},
    160: {"tickers": ["GOOGL", "GOOG", "GOOGM", "GOOGN"], "formerNames": []},
}

ENTRY_KEYS = {
    "cik", "name", "tickers", "ticker_aliases", "names", "former_names",
    "sic", "sic_label", "sector", "sub_industry",
}


def classifications(cik):
    if cik == 10:
        return ("6331", "Fire, Marine & Casualty Insurance", "Financials", "Multi-line Insurance")
    return (str(1000 + cik), f"SIC label {cik}", f"Sector {cik}", f"Sub-industry {cik}")


def insert_company(db, cik, name, tickers):
    db.execute("INSERT INTO companies VALUES (?, ?, ?, ?, ?, ?)",
               (cik, name, tickers, "1231", "Large accelerated filer", "DE"))
    sic, sic_label, sector, sub_industry = classifications(cik)
    db.executemany("INSERT INTO classifications VALUES (?, ?, ?, ?, ?, 'test')", [
        (cik, "SIC", "industry", sic, sic_label),
        (cik, "GICS", "sector", None, sector),
        (cik, "GICS", "sub_industry", None, sub_industry),
        (cik, "SEC_OFFICE", "office", "09", "Crypto Assets"),
    ])


def make_catalog(path):
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE companies (
                cik INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                tickers TEXT NOT NULL,
                fiscal_year_end TEXT,
                filer_category TEXT,
                state_of_incorporation TEXT
            );
            CREATE TABLE classifications (
                cik INTEGER NOT NULL REFERENCES companies(cik),
                scheme TEXT NOT NULL,
                level TEXT NOT NULL,
                code TEXT,
                label TEXT NOT NULL,
                source TEXT NOT NULL,
                PRIMARY KEY (cik, scheme, level)
            );
            CREATE TABLE company_relations (
                cik INTEGER NOT NULL REFERENCES companies(cik),
                related_cik INTEGER NOT NULL REFERENCES companies(cik),
                relation TEXT NOT NULL,
                PRIMARY KEY (cik, related_cik, relation)
            );
            CREATE VIEW company_classes AS
            SELECT c.cik, c.name, c.tickers,
                   MAX(CASE WHEN k.scheme='SIC' THEN k.code END) AS sic,
                   MAX(CASE WHEN k.scheme='SIC' THEN k.label END) AS sic_label,
                   MAX(CASE WHEN k.scheme='SEC_OFFICE' THEN k.label END) AS sec_office,
                   MAX(CASE WHEN k.scheme='GICS' AND k.level='sector' THEN k.label END) AS gics_sector,
                   MAX(CASE WHEN k.scheme='GICS' AND k.level='sub_industry' THEN k.label END) AS gics_sub_industry
            FROM companies c LEFT JOIN classifications k USING (cik) GROUP BY c.cik;
        """)
        for company in COMPANIES:
            insert_company(db, *company)
        db.execute("INSERT INTO company_relations VALUES (170, 20, 'predecessor_of')")


def write_submission(folder, cik, tickers):
    document = SUBMISSIONS.get(cik, {"tickers": tickers.split(","), "formerNames": []})
    former = [{**item, "from": "2005-01-01T00:00:00.000Z", "to": "2021-12-31T00:00:00.000Z"}
              for item in document["formerNames"]]
    content = {**document, "cik": f"{cik:010d}", "formerNames": former}
    (folder / f"CIK{cik:010d}.json").write_text(json.dumps(content), encoding="utf-8")


def tree_state(root):
    state = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        state[relative] = ("dir", None) if path.is_dir() else ("file", path.read_bytes())
    return state


class BuildCase(unittest.TestCase):
    def setUp(self):
        # Like the other script tests, import here so a missing script fails each test.
        self.tool = importlib.import_module("build_companies")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.catalog = self.work / "catalog.sqlite"
        self.submissions = self.work / "submissions"
        make_catalog(self.catalog)
        self.submissions.mkdir()
        for cik, _, tickers in COMPANIES:
            write_submission(self.submissions, cik, tickers)

    def build(self):
        with contextlib.chdir(self.work):
            return self.tool.build(catalog_path=self.catalog, submissions_dir=self.submissions)

    def by_cik(self, cik, document=None):
        document = self.build() if document is None else document
        return next(row for row in document["companies"] if row["cik"] == cik)

    def run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (contextlib.chdir(self.work), contextlib.redirect_stdout(stdout),
              contextlib.redirect_stderr(stderr)):
            code = self.tool.main(argv=[str(item) for item in argv])
        return code, stderr.getvalue()


class BuildTests(BuildCase):
    def test_document_shape_and_cik_order(self):
        document = self.build()
        self.assertEqual(set(document), {"v", "source", "companies"})
        self.assertIs(type(document["v"]), int)
        self.assertEqual(document["v"], 1)
        self.assertEqual(set(document["source"]), {"catalog_sha256", "submissions"})
        self.assertIsInstance(document["companies"], list)
        expected_ciks = sorted(row[0] for row in COMPANIES)
        self.assertEqual([row["cik"] for row in document["companies"]], expected_ciks)
        for row, (cik, name, tickers) in zip(document["companies"], sorted(COMPANIES), strict=True):
            with self.subTest(cik=cik):
                self.assertEqual(set(row), ENTRY_KEYS)
                self.assertIs(type(row["cik"]), int)
                self.assertEqual(row["name"], name)
                for field in ("tickers", "ticker_aliases", "names", "former_names"):
                    self.assertIsInstance(row[field], list, field)
                self.assertEqual(row["tickers"], tickers.split(","))

    def test_current_name_normalisation(self):
        document = self.build()
        self.assertCountEqual(self.by_cik(50, document)["names"], ["alpha"])
        self.assertCountEqual(self.by_cik(150, document)["names"], ["obrien and strasse group 24"])
        self.assertEqual(self.by_cik(195, document)["names"], ["smith and jones north"])

    def test_affixes_are_whole_words(self):
        document = self.build()
        for cik, name in ((191, "sysco"), (192, "thermo fisher scientific"),
                          (193, "bank of the ozarks"), (194, "northstar telecom")):
            with self.subTest(cik=cik):
                self.assertEqual(self.by_cik(cik, document)["names"], [name])

    def test_legal_and_generic_word_lists(self):
        legal = ("inc incorporated corp corporation co company companies ltd limited plc "
                 "llc lp nv sa ag se holdings holding group").split()
        generic = ("technologies technology systems sciences communications financial wholesale motor "
                   "platforms health international solutions enterprise entertainment brands com "
                   "laboratories pharmaceuticals semiconductors networks worldwide industries services "
                   "energy beverage").split()
        cases = []
        with contextlib.closing(sqlite3.connect(self.catalog)) as db, db:
            for cik, word in enumerate(legal + generic, 200):
                stem = f"sample{cik}"
                insert_company(db, cik, f"{stem} {word}", f"T{cik}")
                write_submission(self.submissions, cik, f"T{cik}")
                expected = [stem] if word in legal else [f"{stem} {word}", stem]
                cases.append((cik, word, expected))
        document = self.build()
        for cik, word, expected in cases:
            with self.subTest(word=word):
                self.assertCountEqual(self.by_cik(cik, document)["names"], expected)

    def test_short_name_boundaries(self):
        expected = {
            70: ["meta platforms", "meta"],
            80: ["abx systems"],
            90: ["abcd systems", "abcd"],
            100: ["unique widgets"],
            110: ["acme technologies"],
            120: ["acme"],
            130: ["beta systems technologies", "beta systems"],
            180: ["cedar networks"],
            190: ["cedar industries"],
        }
        document = self.build()
        for cik, names in expected.items():
            with self.subTest(cik=cik):
                self.assertCountEqual(self.by_cik(cik, document)["names"], names)

    def test_former_names(self):
        document = self.build()
        self.assertCountEqual(self.by_cik(50, document)["former_names"],
                              ["former technologies", "former", "other energy", "it systems",
                               "echo technologies", "echo"])
        self.assertCountEqual(self.by_cik(70, document)["former_names"], ["facebook"])

    def test_share_class_aliases(self):
        document = self.build()
        self.assertCountEqual(self.by_cik(10, document)["ticker_aliases"],
                              ["BRK.B", "BRK.A", "BRK-B", "BRK-A"])
        self.assertCountEqual(self.by_cik(30, document)["ticker_aliases"],
                              ["BF.B", "BF-B", "BF", "BF.A", "BF-A"])
        self.assertCountEqual(self.by_cik(150, document)["ticker_aliases"],
                              ["OBS-A", "OBS.A", "OBS", "OBS.C", "OBS-C"])
        self.assertCountEqual(self.by_cik(40, document)["ticker_aliases"], ["JPM", "JPM-A", "JPM.A"])
        self.assertEqual(self.by_cik(160, document)["ticker_aliases"], ["GOOG", "GOOGL"])

    def test_excluded_sec_tickers(self):
        document = self.build()
        for cik, excluded in ((10, {"AMJB", "JPM-PC", "JPM-A", "JPM.A", "BRK-WT"}),
                              (20, {"NOTE"}), (30, {"VYLD"}), (40, {"AMJB", "JPM-PC"})):
            with self.subTest(cik=cik):
                aliases = self.by_cik(cik, document)["ticker_aliases"]
                self.assertTrue(excluded.isdisjoint(aliases), (excluded, aliases))

    def test_classification_fields(self):
        for row in self.build()["companies"]:
            sic, sic_label, sector, sub_industry = classifications(row["cik"])
            with self.subTest(cik=row["cik"]):
                self.assertEqual((row["sic"], row["sic_label"], row["sector"], row["sub_industry"]),
                                 (sic, sic_label, sector, sub_industry))

    def test_source_digest_and_count(self):
        for name in ("README.json", "CIK123.json", "CIK0000000010.json.bak"):
            (self.submissions / name).write_text("not a submission", encoding="utf-8")
        digest = hashlib.sha256(self.catalog.read_bytes()).hexdigest()
        document = self.build()
        self.assertEqual(document["source"], {"catalog_sha256": digest, "submissions": len(COMPANIES)})

    def test_submission_outside_catalog(self):
        write_submission(self.submissions, 999, "ORPH")
        document = self.build()
        self.assertEqual([row["cik"] for row in document["companies"]], sorted(cik for cik, _, _ in COMPANIES))
        # B1 doesn't give a count for a directory with an unmatched CIK.
        # Count only the files that contributed to a catalog entry.
        self.assertEqual(document["source"]["submissions"], len(COMPANIES))

    def test_missing_company_submission(self):
        # The author brief treats an individual file as optional.
        (self.submissions / "CIK0000000140.json").unlink()
        document = self.build()
        row = self.by_cik(140, document)
        self.assertEqual(row["former_names"], [])
        self.assertCountEqual(row["ticker_aliases"], ["MISS"])
        self.assertEqual(document["source"]["submissions"], len(COMPANIES) - 1)

    def test_build_writes_nothing(self):
        before = tree_state(self.work)
        self.build()
        self.assertEqual(tree_state(self.work), before)

    def test_catalog_connection_refuses_writes(self):
        catalog_connections = set()

        def probe(_frame, event, method):
            # Observe the live handle regardless of where connect was imported.
            if event != "c_call":
                return
            db = getattr(method, "__self__", None)
            if isinstance(db, sqlite3.Cursor):
                db = db.connection
            if not isinstance(db, sqlite3.Connection) or db in catalog_connections:
                return
            for _, schema, filename in db.execute("PRAGMA database_list"):
                if not filename or Path(filename).resolve() != self.catalog.resolve():
                    continue
                catalog_connections.add(db)
                in_transaction = db.in_transaction
                try:
                    with self.assertRaises(sqlite3.OperationalError) as error:
                        schema_name = schema.replace('"', '""')
                        db.execute(f'UPDATE "{schema_name}".companies SET name = name WHERE 0')
                    self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY)
                finally:
                    if not in_transaction and db.in_transaction:
                        db.rollback()

        previous_profile = sys.getprofile()
        try:
            sys.setprofile(probe)
            self.build()
        finally:
            sys.setprofile(previous_profile)
        self.assertTrue(catalog_connections, "no catalog connection was probed")


class CommandLineTests(BuildCase):
    def test_required_flags(self):
        arguments = ["--catalog", self.catalog, "--submissions", self.submissions,
                     "--out", self.work / "companies.json"]
        # Revised 2026-12-02 (rebuild audit G9): --out has a default now, so only the two
        # inputs are required; the default output is tested in test_build_companies_scope.py.
        for index in (0, 2):
            with self.subTest(missing=arguments[index]):
                argv = arguments[:index] + arguments[index + 2:]
                try:
                    code, _ = self.run_main(argv)
                except SystemExit as error:  # A usage error may come from argparse.
                    code = error.code
                self.assertNotEqual(code, 0)
                self.assertIsNotNone(code)
                self.assertFalse((self.work / "companies.json").exists())

    def test_canonical_rebuild(self):
        out = self.work / "companies.json"
        expected = canonical(self.build())
        argv = ["--catalog", self.catalog, "--submissions", self.submissions, "--out", out]
        before = tree_state(self.work)
        code, _ = self.run_main(argv)
        self.assertIs(type(code), int)
        self.assertEqual(code, 0)
        self.assertEqual(out.read_bytes(), expected)
        self.assertFalse(out.read_bytes().endswith((b"\n", b"\r")))
        self.assertEqual(tree_state(self.work), before | {out.name: ("file", expected)})

        # Keep a valid, now stale output. Rebuild after the catalog changes,
        # then run again with the same inputs in a fresh interpreter.
        with contextlib.closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE companies SET name = ? WHERE cik = 140", ("Renamed Systems Inc",))
        updated = self.build()
        self.assertEqual(self.by_cik(140, updated)["name"], "Renamed Systems Inc")
        expected = canonical(updated)
        self.assertNotEqual(out.read_bytes(), expected)
        before = tree_state(self.work)
        for seed in ("1", "2"):
            with self.subTest(hash_seed=seed):
                run = subprocess.run(
                    [sys.executable, str(ROOT / "scripts/build_companies.py"), *map(str, argv)],
                    cwd=self.work, capture_output=True, text=True,
                    env={"PYTHONPATH": str(ROOT), "PYTHONHASHSEED": seed,
                         "PYTHONDONTWRITEBYTECODE": "1"},
                )
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(out.read_bytes(), expected)
                self.assertEqual(tree_state(self.work), before | {out.name: ("file", expected)})

    def test_missing_inputs(self):
        cases = (
            ("catalog", self.work / "absent.sqlite", self.submissions),
            ("submissions", self.catalog, self.work / "absent-submissions"),
        )
        for name, catalog, submissions in cases:
            with self.subTest(missing=name):
                missing = catalog if name == "catalog" else submissions
                out = self.work / f"out-for-missing-{name}.json"
                for existing in (False, True):
                    with self.subTest(existing_output=existing):
                        if existing:
                            out.write_bytes(b"previous output")
                        before = tree_state(self.work)
                        code, stderr = self.run_main(
                            ["--catalog", catalog, "--submissions", submissions, "--out", out])
                        self.assertIs(type(code), int)
                        self.assertEqual(code, 1)
                        self.assertEqual(len(stderr.splitlines()), 1, stderr)
                        self.assertIn(missing.name, stderr)
                        self.assertEqual(tree_state(self.work), before)


if __name__ == "__main__":
    unittest.main()
