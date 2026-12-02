"""S6 PV1–PV4 and PV6. Part H fixes the fetch-time value for this corpus."""

import hashlib
import inspect
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import filingqa
from filingqa import canonical, store
from filingqa.tools import SearchSettings
from tests.support.s1b import assert_matches, build_store, filing


PACKAGE = Path(filingqa.__file__).resolve().parent
SEARCH_KEYS = ("mode", "collapse", "keep", "drop_names", "read_period", "depth",
               "period_window", "near_share", "rrf_k")
SERVER_KEYS = ("server_code_sha256", "metrics_sha256", "search", "embedder", "index_sha256")
FETCH_REASON = "fetch time was not recorded when this corpus was fetched"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def recipe(files):
    """The oracle takes named bytes, independently of how the module discovers files."""
    return sha(b"".join(name.encode("utf-8") + b"\0" + files[name] + b"\0"
                        for name in sorted(files)))


def installed_digest():
    paths = [*PACKAGE.rglob("*.py"), *(PACKAGE / "resources").glob("*.json")]
    return recipe({p.relative_to(PACKAGE).as_posix(): p.read_bytes() for p in paths if p.is_file()})


class ProvenanceCase(unittest.TestCase):
    def setUp(self):
        # Import per test so discovery reports each missing contract before PV1 lands.
        self.pv = import_module("filingqa.provenance")

    def reason_for(self, result, part):
        errors = result["errors"]
        self.assertIn(part, errors)
        reason = errors[part]
        self.assertIsInstance(reason, str)
        self.assertTrue(reason.strip(), errors)
        return reason


class InterfaceTests(ProvenanceCase):
    def test_public_signatures(self):
        required = inspect.Parameter.empty
        for name, expected in (
            ("code_digest", [("package", None)]),
            ("server_setup", [("settings", required), ("index_sha256", required), ("metrics_path", None)]),
            ("asker_parts", [("settings", required), ("request", required), ("store_sha256", required), ("source_digests", None)]),
            ("setup", [("asker", required), ("server_setups", required)]),
            ("sources", [("db", required), ("sections", required), ("fetch_times", required), ("source_digests", None)]),
        ):
            with self.subTest(function=name):
                params = inspect.signature(getattr(self.pv, name)).parameters.values()
                self.assertEqual([(p.name, p.default) for p in params], expected)
                self.assertTrue(all(p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD for p in params))


class CodeDigestTests(ProvenanceCase):
    def test_ac1_recipe(self):
        included = {"z.py": b"end\r\n", "resources/z.json": b"{}\n",
                    "lib/deep/a.py": b"x\0y", "lib.py": b"", "resources/a.json": b"[]",
                    "resources/sub/tool.py": b"# code", "a.py": b"# first\n"}
        ignored = {"z.pyc": b"compiled", "other.json": b"{}", "notes.txt": b"notes",
                   "resources/notes.txt": b"A", "resources/sub/x.json": b"[]",
                   "nested/resources/a.json": b"{}", "nested/junk.pyc": b"compiled"}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in (included | ignored).items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            self.assertEqual(self.pv.code_digest(package=root), recipe(included))

    def test_default_installed_package(self):
        self.assertEqual(self.pv.code_digest(), installed_digest())

    def test_unreadable_counts_as_empty(self):
        # The audit hook denies a real open, even for privileged users. Keep it in a child.
        child = """
import os, sys
from pathlib import Path
from filingqa.provenance import code_digest

root = Path(sys.argv[1])
denied = root / "closed.py"
def deny_read(event, args):
    if event == "open" and not isinstance(args[0], int) and os.path.abspath(args[0]) == str(denied):
        raise PermissionError("unreadable fixture")
sys.addaudithook(deny_read)
print(code_digest(root))
"""
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "closed.py").write_bytes(b"must never contribute")
            (root / "z.py").write_bytes(b"still readable")
            result = subprocess.run([sys.executable, "-B", "-c", child, str(root)],
                                    cwd=PACKAGE.parent, capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout.strip(), recipe({"closed.py": b"", "z.py": b"still readable"}))

    def test_once_per_process_and_folder(self):
        with TemporaryDirectory() as folder:
            for name, content in (("first", b"one"), ("second", b"two")):
                root = Path(folder) / name
                root.mkdir()
                (root / "v.py").write_bytes(content)
                self.assertEqual(self.pv.code_digest(root), recipe({"v.py": content}))
                (root / "v.py").write_bytes(b"changed on disk")
            self.assertEqual(self.pv.code_digest(Path(folder) / "first"), recipe({"v.py": b"one"}))
            self.assertEqual(self.pv.code_digest(Path(folder) / "second"), recipe({"v.py": b"two"}))
            child = ("import sys\nfrom pathlib import Path\nfrom filingqa.provenance import code_digest\n"
                     "print(code_digest(Path(sys.argv[1])))")
            fresh = subprocess.run(
                [sys.executable, "-B", "-c", child, str(Path(folder) / "first")],
                cwd=PACKAGE.parent, capture_output=True, check=True, text=True,
            )
            self.assertEqual(fresh.stdout.strip(), recipe({"v.py": b"changed on disk"}))


class ServerSetupTests(ProvenanceCase):
    def test_default_search_metrics_and_keyword_nulls(self):
        result = self.pv.server_setup(settings=None, index_sha256=None)
        assert_matches(self, result, {
            "code_sha256": installed_digest(),
            "metrics_sha256": sha((PACKAGE / "resources" / "metrics.json").read_bytes()),
            "search": {key: getattr(SearchSettings(), key) for key in SEARCH_KEYS},
            "embedder": None, "index_sha256": None, "errors": {},
        })

    def test_custom_search_embedder_index_and_raw_metrics(self):
        search = dict(mode="hybrid", collapse="near", keep="earliest", drop_names=True,
                      read_period=True, depth=31, period_window=7, near_share=0.25, rrf_k=13)
        settings = SearchSettings(**search, embedder=SimpleNamespace(name="fixture-embedder"))
        raw = '{ "units": "€", "x": 1 }\r\n'.encode()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_bytes(raw)
            result = self.pv.server_setup(settings, "a" * 64, metrics_path=path)
        assert_matches(self, result, {"code_sha256": installed_digest(), "metrics_sha256": sha(raw),
                                      "search": search, "embedder": "fixture-embedder",
                                      "index_sha256": "a" * 64, "errors": {}})

    def test_unreadable_metrics_carries_its_error(self):
        with TemporaryDirectory() as folder:
            absent = Path(folder) / "absent.json"
            with self.assertRaises(FileNotFoundError) as caught:
                absent.read_bytes()
            result = self.pv.server_setup(None, "b" * 64, absent)
        reason = self.reason_for(result, "metrics_sha256")
        self.assertTrue(caught.exception.strerror in reason or str(absent) in reason, reason)
        self.assertEqual(result, {
            "code_sha256": installed_digest(), "metrics_sha256": None,
            "search": {key: getattr(SearchSettings(), key) for key in SEARCH_KEYS},
            "embedder": None, "index_sha256": "b" * 64,
            "errors": {"metrics_sha256": reason},
        })


def request():
    return {"instructions": "  règles — 証拠\r\n", "model": "model-fixture",
            "text": {"format": {"type": "json_schema", "name": "reply", "strict": True,
                                "schema": {"type": "object", "properties": {"é": {"type": "string"}}}}}}


def ask_settings():
    return {"ask_mode": "retrieve", "instructions_version": "règles-4",
            "provider_extra": {"parallel_tool_calls": False, "reasoning": {"effort": "medium"},
                               "max_output_tokens": 789},
            "max_tool_calls": 5, "max_result_chars": 13579, "scope_in_input": True,
            "retrieve": {"max_calls": 4, "all_words": True}}


def asking_values(req=None):
    if req is None:
        req = request()
    return {**ask_settings(), "instructions_sha256": sha(req["instructions"].encode("utf-8")),
            "reply_schema_sha256": sha(canonical(req["text"]["format"]["schema"])),
            "source_digests_sha256": None,
            "model": req["model"], "store_sha256": "1" * 64, "code_sha256": installed_digest()}


class AskerPartsTests(ProvenanceCase):
    def test_all_twelve_parts_from_settings_and_request(self):
        settings = {**ask_settings(), "model": "settings-decoy", "k": 10}
        result = self.pv.asker_parts(settings=settings, request=request(), store_sha256="1" * 64)
        assert_matches(self, result, {"parts": asking_values(), "errors": {}})

    def test_hashes_follow_each_built_request(self):
        for changed in ("instructions", "schema"):
            with self.subTest(changed=changed):
                original = request()
                modified = deepcopy(original)
                if changed == "instructions":
                    modified["instructions"] += "第二版\n"
                else:
                    modified["text"]["format"]["schema"]["required"] = ["é"]
                for req in (original, modified):
                    expected = asking_values(req)
                    result = self.pv.asker_parts(ask_settings(), req, "1" * 64)
                    self.assertEqual(result, {"parts": expected, "errors": {}})

    def test_null_settings_and_missing_settings(self):
        for mode in ("script", "loop"):
            settings = {**ask_settings(), "ask_mode": mode, "retrieve": None, "provider_extra": None}
            expected = {**asking_values(), "ask_mode": mode, "retrieve": None, "provider_extra": None}
            with self.subTest(mode=mode):
                self.assertEqual(self.pv.asker_parts(settings, request(), "1" * 64),
                                 {"parts": expected, "errors": {}})
        keys = ("ask_mode", "instructions_version", "retrieve", "provider_extra")
        for missing in keys:
            settings = ask_settings()
            del settings[missing]
            with self.subTest(missing=missing):
                self.assertEqual(self.pv.asker_parts(settings, request(), "1" * 64), {
                    "parts": {**asking_values(), missing: None}, "errors": {missing: "not given to ask"}})
        for key in ("ask_mode", "instructions_version"):
            with self.subTest(explicit_null=key):
                result = self.pv.asker_parts(ask_settings() | {key: None}, request(), "1" * 64)
                self.assertEqual(result, {"parts": asking_values() | {key: None},
                                          "errors": {key: "not given to ask"}})

    def test_default_budgets_and_literal_true(self):
        settings = ask_settings()
        for key in ("max_tool_calls", "max_result_chars", "scope_in_input"):
            del settings[key]
        for override, expected in (({}, False), ({"scope_in_input": 1}, False),
                                   ({"scope_in_input": False}, False), ({"scope_in_input": True}, True)):
            with self.subTest(override=override):
                result = self.pv.asker_parts(settings | override, request(), "1" * 64)
                self.assertEqual(result["errors"], {})
                parts = result["parts"]
                self.assertIs(parts["scope_in_input"], expected)
                self.assertEqual((parts["max_tool_calls"], parts["max_result_chars"]), (8, 24000))

    def test_no_request(self):
        keys = ("instructions_sha256", "reply_schema_sha256", "model")
        result = self.pv.asker_parts(ask_settings(), None, "1" * 64)
        self.assertEqual(result, {
            "parts": {**asking_values(), **dict.fromkeys(keys)}, "errors": dict.fromkeys(keys, "no request was built"),
        })

    def test_store_could_not_be_fingerprinted(self):
        self.assertEqual(self.pv.asker_parts(ask_settings(), request(), None), {
            "parts": {**asking_values(), "store_sha256": None},
            "errors": {"store_sha256": "the store could not be fingerprinted"},
        })

    def test_request_without_model(self):
        req = request()
        del req["model"]
        self.assertEqual(self.pv.asker_parts(ask_settings(), req, "1" * 64), {
            "parts": {**asking_values(), "model": None}, "errors": {"model": "no model in the request"}})

    def test_built_request_missing_instructions_or_schema(self):
        for path, part in ((("instructions",), "instructions_sha256"), (("text",), "reply_schema_sha256"),
                           (("text", "format"), "reply_schema_sha256"),
                           (("text", "format", "schema"), "reply_schema_sha256")):
            with self.subTest(missing=path):
                req = request()
                parent = req
                for key in path[:-1]:
                    parent = parent[key]
                del parent[path[-1]]
                asker = self.pv.asker_parts(ask_settings(), req, "1" * 64)
                reason = self.reason_for(asker, part)
                self.assertNotEqual(reason, "no request was built")
                self.assertEqual(asker, {"parts": asking_values() | {part: None}, "errors": {part: reason}})
                merged = self.pv.setup(asker, [self.pv.server_setup(None, None)])
                self.assertIsNone(merged["fingerprint"])
                self.assertEqual(merged["errors"], {part: reason})


class SetupTests(ProvenanceCase):
    def setUp(self):
        super().setUp()
        self.asker = {"parts": asking_values(), "errors": {}}
        self.server = {"code_sha256": "2" * 64, "metrics_sha256": "3" * 64,
                       "search": {k: getattr(SearchSettings(), k) for k in SEARCH_KEYS},
                       "embedder": "fixture", "index_sha256": "4" * 64, "errors": {}}
        self.parts = {**self.asker["parts"], "server_code_sha256": self.server["code_sha256"],
                      **{k: self.server[k] for k in SERVER_KEYS if k != "server_code_sha256"}}

    def assert_setup(self, result, parts, errors):
        digest = None if errors else sha(canonical({"v": 1, "parts": parts}))
        self.assertEqual(result, {"fingerprint": digest, "parts": parts, "errors": errors})

    def test_agreement_and_canonical_fingerprint(self):
        self.assert_setup(self.pv.setup(asker=self.asker, server_setups=[self.server, deepcopy(self.server)]),
                          self.parts, {})

    def test_no_calls_missing_call_setup_and_unreadable_ledger(self):
        for setups, reason in (([], "no tool call was made"), (None, "the ledger could not be read"),
                               ([self.server, None], "a tool call carried no server setup"),
                               ([None, self.server], "a tool call carried no server setup")):
            with self.subTest(reason=reason, setups=setups):
                self.assert_setup(self.pv.setup(self.asker, setups), {**self.parts, **dict.fromkeys(SERVER_KEYS)},
                                  dict.fromkeys(SERVER_KEYS, reason))

    def test_disagreement_only_nulls_the_disputed_part(self):
        for part, other in (("server_code_sha256", "5" * 64), ("metrics_sha256", "6" * 64),
                            ("search", {**self.server["search"], "depth": 23}),
                            ("embedder", None), ("index_sha256", None)):
            key = "code_sha256" if part == "server_code_sha256" else part
            conflicting = {**self.server, key: other}
            for position in (1, 2):
                with self.subTest(part=part, conflicting_call=position + 1):
                    setups = [self.server] * 3
                    setups[position] = conflicting
                    self.assert_setup(self.pv.setup(self.asker, setups),
                                      {**self.parts, part: None}, {part: "tool calls disagree"})

    def test_missing_key_in_present_server_setup(self):
        for part in SERVER_KEYS:
            key = "code_sha256" if part == "server_code_sha256" else part
            partial = dict(self.server)
            del partial[key]
            complete = self.server | {key: None} if key in ("index_sha256", "embedder") else self.server
            for setups in ([partial], [complete, partial]):
                with self.subTest(missing=key, calls=len(setups)):
                    result = self.pv.setup(self.asker, setups)
                    reason = self.reason_for(result, part)
                    self.assertNotIn(reason, ("tool calls disagree", "a tool call carried no server setup",
                                              "no tool call was made", "the ledger could not be read"))
                    self.assert_setup(result, self.parts | {part: None}, {part: reason})

    def test_first_server_error_in_ledger_order(self):
        def failed(reason):
            return self.server | {"metrics_sha256": None, "errors": {"metrics_sha256": reason}}

        first, second = failed("permission denied"), failed("file not found")
        for earlier, later in ((first, second), (second, first)):
            with self.subTest(earlier=earlier["errors"]):
                self.assert_setup(self.pv.setup(self.asker, [earlier, later]),
                                  self.parts | {"metrics_sha256": None}, earlier["errors"])

    def test_server_code_error_belongs_to_server_part(self):
        reason = "could not read server code"
        failed = self.server | {"code_sha256": None, "errors": {"code_sha256": reason}}
        self.assert_setup(self.pv.setup(self.asker, [failed]), self.parts | {"server_code_sha256": None},
                          {"server_code_sha256": reason})

    def test_server_error_precedes_disagreement_and_asker_error_survives(self):
        errors = {"model": "no model in the request", "metrics_sha256": "metrics permission denied"}
        asker = {"parts": {**self.asker["parts"], "model": None}, "errors": {"model": errors["model"]}}
        bad = {**self.server, "metrics_sha256": None, "errors": {"metrics_sha256": errors["metrics_sha256"]}}
        self.assert_setup(self.pv.setup(self.asker, [bad]), {**self.parts, "metrics_sha256": None},
                          bad["errors"])
        for setups in ([bad, self.server], [self.server, bad]):
            with self.subTest(setups=setups):
                self.assert_setup(self.pv.setup(asker, setups), {**self.parts, "model": None,
                                                                 "metrics_sha256": None}, errors)
        self.assert_setup(self.pv.setup(asker, [self.server]), {**self.parts, "model": None}, asker["errors"])

    def test_inapplicable_parts_still_fingerprint(self):
        absent = {"provider_extra": None, "retrieve": None}
        asker = {"parts": {**self.asker["parts"], **absent, "ask_mode": "script"}, "errors": {}}
        server = {**self.server, "embedder": None, "index_sha256": None}
        self.assert_setup(self.pv.setup(asker, [server, deepcopy(server)]),
                          {**self.parts, **asker["parts"], "embedder": None, "index_sha256": None}, {})

    def test_each_of_seventeen_parts_changes_fingerprint(self):
        changes = {"ask_mode": "loop", "instructions_version": "new", "instructions_sha256": "6" * 64,
                   "reply_schema_sha256": "7" * 64, "model": "other", "provider_extra": None,
                   "max_tool_calls": 9, "max_result_chars": 20, "scope_in_input": False, "retrieve": None,
                   "store_sha256": "8" * 64, "code_sha256": "9" * 64, "server_code_sha256": "a" * 64,
                   "metrics_sha256": "b" * 64, "search": {**self.server["search"], "depth": 32},
                   "embedder": "other", "index_sha256": "c" * 64}
        original = self.pv.setup(self.asker, [self.server])["fingerprint"]
        for part, value in changes.items():
            asker, server = deepcopy(self.asker), deepcopy(self.server)
            if part in asker["parts"]:
                asker["parts"][part] = value
            else:
                key = "code_sha256" if part == "server_code_sha256" else part
                server[key] = value
            with self.subTest(part=part):
                result = self.pv.setup(asker, [server])
                self.assert_setup(result, {**self.parts, part: value}, {})
                self.assertNotEqual(original, result["fingerprint"])


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


def cite(kind, accession, **fields):
    suffix = sha(accession.encode())[:16]
    ref = {"fact": "F-" + suffix, "text": f"S-{accession}/0@0-6", "calc": "C-" + suffix}[kind]
    return {"ref": ref,
            "rendered": {"kind": kind, "accession": accession, "sec_url": None, **fields}}


class SourcesTests(ProvenanceCase):
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ids = [f"0000000001-25-{i:06d}" for i in range(1, 7)]
        self.path = build_store(Path(temp.name) / "store.sqlite",
                                [filing(a, "AAA", "10-K", "2025-02-10", []) for a in self.ids])
        self.rows = {}
        with closing(sqlite3.connect(self.path)) as db, db:
            for accession in self.ids:
                url = f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/filing.htm"
                document = sha(("page " + accession).encode())
                extraction = sha(("extraction " + accession).encode())
                db.execute("UPDATE filing SET sec_url=?, page_sha256=?, extraction_sha256=? WHERE accession=?",
                           (url, document, extraction, accession))
                self.rows[accession] = {"accession": accession, "sec_url": url, "document_sha256": document,
                                        "document_canonical_sha256": None,
                                        "extraction_sha256": extraction, "fetched_at": None, "fetched_at_basis": None}
        self.db = store.open_store(self.path)
        self.addCleanup(self.db.close)

    def assert_source(self, source, fields, store_errors=None):
        store_errors = store_errors or {}
        self.assertNotIn(FETCH_REASON, store_errors.values())
        errors = {"fetched_at": FETCH_REASON, "document_canonical_sha256": "no source digests given", **store_errors}
        self.assertEqual(source, fields | {"errors": errors})

    def test_all_cited_accessions_sorted_and_unique(self):
        a, b, c, d, e, _ = self.ids
        inputs = [{"role": "current", "metric": "revenue", "rendered": cite("fact", c)["rendered"]},
                  {"role": "prior", "metric": "revenue", "rendered": cite("fact", a)["rendered"]},
                  {"role": "prior", "metric": "revenue", "rendered": None}]
        sections = [{"kind": "figures", "blocks": [claim({"text": "Computed "}, cite("calc", e, inputs=inputs)),
                                                    claim(cite("fact", d))]},
                    {"kind": "discussion", "blocks": [claim(cite("text", b, sec_url=self.rows[a]["sec_url"]),
                                                            cite("fact", d))]}]
        result = self.pv.sources(db=self.db, sections=sections, fetch_times=None)
        self.assertIsInstance(result, list)
        self.assertEqual([s["accession"] for s in result], [a, b, c, d, e])
        for source in result:
            self.assert_source(source, self.rows[source["accession"]])

    def test_absent_filing_row(self):
        absent = "0000000009-25-000999"
        sections = [{"kind": "figures", "blocks": [claim(cite("fact", absent))]}]
        result = self.pv.sources(self.db, sections, None)
        self.assertEqual(len(result), 1)
        columns = ("sec_url", "document_sha256", "extraction_sha256")
        self.assert_source(result[0], {"accession": absent, "sec_url": None, "document_sha256": None,
                                       "document_canonical_sha256": None, "extraction_sha256": None,
                                       "fetched_at": None, "fetched_at_basis": None},
                           dict.fromkeys(columns, "not in the store"))

    def test_fetch_time_always_unrecorded(self):
        a = self.ids[0]
        sections = [{"kind": "figures", "blocks": [claim(cite("fact", a))]}]
        supplied = {"times": {a: {"fetched_at": "2026-11-22T12:30:58Z",
                                  "document_sha256": self.rows[a]["document_sha256"]}}, "error": None}
        result = self.pv.sources(self.db, sections, supplied)
        self.assertEqual(len(result), 1)
        self.assert_source(result[0], self.rows[a])

    def test_sec_url_uses_record_filter(self):
        a = self.ids[0]
        sections = [{"kind": "figures", "blocks": [claim(cite("fact", a))]}]
        for url, expected in (("https://www.sec.gov/outside-archives", "https://www.sec.gov/outside-archives"),
                              ("https://www.sec.gov.example.test/filing.htm", None),
                              ("http://www.sec.gov/filing.htm", None)):
            with self.subTest(url=url):
                with closing(sqlite3.connect(self.path)) as writable, writable:
                    writable.execute("UPDATE filing SET sec_url=? WHERE accession=?", (url, a))
                source, = self.pv.sources(self.db, sections, None)
                errors = {} if expected else {"sec_url": self.reason_for(source, "sec_url")}
                self.assert_source(source, self.rows[a] | {"sec_url": expected}, errors)

    def test_existing_row_missing_one_source_field(self):
        columns = (("sec_url", "sec_url"), ("page_sha256", "document_sha256"),
                   ("extraction_sha256", "extraction_sha256"))
        for accession, (column, part) in zip(self.ids, columns):
            sections = [{"kind": "figures", "blocks": [claim(cite("fact", accession))]}]
            for missing in (None, ""):
                with self.subTest(column=column, missing=missing):
                    with closing(sqlite3.connect(self.path)) as writable, writable:
                        writable.execute(f"UPDATE filing SET {column}=? WHERE accession=?", (missing, accession))
                    source, = self.pv.sources(self.db, sections, None)
                    reason = self.reason_for(source, part)
                    self.assert_source(source, self.rows[accession] | {part: None}, {part: reason})

    def test_no_store(self):
        sections = [{"kind": "figures", "blocks": [claim(cite("fact", self.ids[0]))]}]
        self.assertEqual(self.pv.sources(None, sections, None), [])

    def test_filing_read_by_primary_key(self):
        a = self.ids[2]
        sections = [{"kind": "figures", "blocks": [claim(cite("fact", a))]}]
        statements = []
        self.db.set_trace_callback(statements.append)
        self.pv.sources(self.db, sections, None)
        self.db.set_trace_callback(None)
        # Let SQLite distinguish a keyed lookup from a full scan, without pinning the SQL text.
        plans = [row[3].lower() for sql in statements for row in self.db.execute("EXPLAIN QUERY PLAN " + sql)]
        self.assertTrue(any("search " in p and "(accession=?)" in p for p in plans), plans)
        self.assertFalse(any(p.startswith("scan filing") for p in plans), plans)
