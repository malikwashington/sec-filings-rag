"""MC10/LG12. Inspect what a separate SQLite reader sees for real MCP calls."""
import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.testclient import TestClient

import filingqa
from filingqa import ask, embed, index, server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import A_K1, B_K1, build_store, filing


NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SCOPE = tools.Scope(("AAA",), ("10-K",))
TOKEN = "local-seam-token"
URL = "http://127.0.0.1/mcp"
ARGS = {"query": "tariff", "tickers": ["AAA"], "k": 1}
SEARCH_KEYS = ("mode", "collapse", "keep", "drop_names", "read_period", "depth",
               "period_window", "near_share", "rrf_k")
ASK_SETTINGS = {
    "ask_mode": "script", "model": "stand-in", "provider_extra": None, "retrieve": None,
    "instructions": "Cite the filing’s evidence.", "instructions_version": "révision-6",
    "max_tool_calls": 4, "max_result_chars": 17000, "scope_in_input": True,
}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def package_digest():
    package = Path(filingqa.__file__).parent
    digest = hashlib.sha256()
    files = [*package.rglob("*.py"), *(package / "resources").glob("*.json")]
    for path in sorted(files, key=lambda p: p.relative_to(package).as_posix()):
        digest.update(path.relative_to(package).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def expected_note(settings=None, index_path=None):
    package = Path(filingqa.__file__).parent
    settings = settings or tools.SearchSettings()
    return {
        "code_sha256": package_digest(),
        "metrics_sha256": sha((package / "resources" / "metrics.json").read_bytes()),
        "search": {name: getattr(settings, name) for name in SEARCH_KEYS},
        "embedder": settings.embedder.name if settings.embedder is not None else None,
        "index_sha256": sha(index_path.read_bytes()) if index_path is not None else None,
        "errors": {},
    }


def server_parts(note):
    return {
        "server_code_sha256": note["code_sha256"], "metrics_sha256": note["metrics_sha256"],
        "search": note["search"], "embedder": note["embedder"], "index_sha256": note["index_sha256"],
    }


def asking_parts(settings, schema, store_path):
    return {
        "ask_mode": settings["ask_mode"], "model": settings["model"],
        "instructions_version": settings["instructions_version"],
        "instructions_sha256": sha(settings["instructions"].encode("utf-8")),
        "reply_schema_sha256": sha(encoded(schema)), "provider_extra": settings.get("provider_extra"),
        "retrieve": settings["retrieve"], "scope_in_input": settings["scope_in_input"],
        "max_tool_calls": settings["max_tool_calls"], "max_result_chars": settings["max_result_chars"],
        "store_sha256": sha(store_path.read_bytes()), "code_sha256": package_digest(),
    }


def expected_setup(parts, errors):
    fingerprint = None if errors else sha(encoded({"v": 1, "parts": parts}))
    return {"parts": parts, "errors": errors, "fingerprint": fingerprint}


class SetupCase(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = build_store(self.root / "store.sqlite", [
            filing(B_K1, "BBB", "10-K", "2026-02-10", ["Freight costs fell."]),
            filing(A_K1, "AAA", "10-K", "2025-02-10", ["The tariff raised costs."]),
        ])
        self.path = self.root / "ledger.sqlite"
        self.reader = Ledger(self.path)
        self.writer = Ledger(self.path)

    def app(self, **options):
        return server_mcp.build_app(self.store, self.writer, TOKEN, clock=lambda: NOW, **options)

    def run_ask(self, provider, submission="submission", settings=None):
        return ask.ask("What affected costs?", SCOPE, submission, provider, self.store,
                       self.reader, self.root / "records", URL, TOKEN,
                       ASK_SETTINGS if settings is None else settings, now=lambda: NOW)


class ServerWritesSetupTests(SetupCase):
    def call(self, client, key, arguments=ARGS, tool="search_text"):
        response = client.post("/mcp", headers={
            "Authorization": f"Bearer {TOKEN}", "X-Request-Key": key,
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": tool, "arguments": arguments}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def test_each_admitted_call_has_its_apps_canonical_note_before_service(self):
        fake = embed.FakeEmbedder(64)
        fake.name = "café-64"
        path = self.root / "index.bin"
        index.build(self.store, path, fake)
        opened = self.enterContext(closing(index.open_index(path, sha(self.store.read_bytes()), fake.name)))
        other = tools.SearchSettings(mode="vector", embedder=fake, index=opened, collapse="near", keep="earliest",
                                    drop_names=True, read_period=True, depth=17, period_window=9,
                                    near_share=0.4, rrf_k=21)
        self.reader.open_question("q", "key", SCOPE, 4, 20000, 60, NOW)
        seen = []
        embed_text = fake.embed

        def inspect_note(texts, kind, **kwargs):
            if kind == "query":
                with closing(sqlite3.connect(self.path)) as db:
                    db.row_factory = sqlite3.Row
                    rows = db.execute("SELECT * FROM calls WHERE question_id = ? ORDER BY sequence", ("q",))
                    seen.append([(row["call_id"], dict(row).get("server_setup")) for row in rows])
            return embed_text(texts, kind, **kwargs)

        with (patch.object(fake, "embed", side_effect=inspect_note),
              TestClient(self.app()) as first, TestClient(self.app(settings=other)) as second):
            query = dict(ARGS, query="levy")
            results = [self.call(first, "key", query), self.call(second, "key", query),
                       self.call(second, "key", {"tickers": ["ZZZ"], "metric": "revenue", "span": "year"},
                                 tool="get_facts")]

        self.assertEqual([r["isError"] for r in results], [False, False, True])
        payloads = [json.loads(r["content"][0]["text"]) for r in results]
        self.assertEqual(payloads[0]["items"], [])
        self.assertTrue(payloads[1]["items"])
        indexed = expected_note(other, path)
        notes = [expected_note(), indexed, indexed]
        rows = [(payload["call_id"], encoded(note).decode()) for payload, note in zip(payloads, notes)]
        self.assertTrue(seen)
        for observed in seen:
            self.assertEqual(observed, rows[:2])
        # Once served, a vector search's note is written again with its query embedding's usage.
        served = {**indexed, "embedding": {"provider": "openai", "model": "café-64", "calls": 1, "tokens": None}}
        final = [(payload["call_id"], encoded(note).decode())
                 for payload, note in zip(payloads, [expected_note(), served, indexed])]
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT call_id, server_setup FROM calls ORDER BY sequence").fetchall(), final)
        self.assertEqual(self.reader.server_setups("q"), [expected_note(), served, indexed])

    def test_note_failure_leaves_one_missing_slot_and_still_serves(self):
        for error in (OSError("write failed"), ValueError("Unknown call id")):
            key = type(error).__name__
            with self.subTest(error=key):
                self.reader.open_question(key, key, SCOPE, 2, 12000, 60, NOW)
                write = self.writer.note_server_setup
                attempts = []

                def fail_once(call_id, setup):
                    attempts.append(call_id)
                    if len(attempts) == 1:
                        raise error
                    return write(call_id, setup)

                with patch.object(self.writer, "note_server_setup", new=fail_once), TestClient(self.app()) as client:
                    first = self.call(client, key)
                    second = self.call(client, key)
                self.assertEqual([first["isError"], second["isError"]], [False, False])
                self.assertEqual([row["disposition"] for row in self.reader.entries(key)], ["served", "served"])
                self.assertEqual(self.reader.server_setups(key), [None, expected_note()])

    def test_reopened_legacy_ledger_keeps_old_and_new_call_slots(self):
        self.reader.open_question("q", "key", SCOPE, 2, 12000, 60, NOW)
        old_id, _ = self.reader.admit("key", "search_text", ARGS, NOW)
        with closing(sqlite3.connect(self.path)) as db, db:
            if "server_setup" in {row[1] for row in db.execute("PRAGMA table_info(calls)")}:
                db.execute("ALTER TABLE calls DROP COLUMN server_setup")

        self.writer = Ledger(self.path)
        with TestClient(self.app()) as client:
            result = self.call(client, "key")
        self.assertFalse(result["isError"])
        new_id = json.loads(result["content"][0]["text"])["call_id"]
        self.assertEqual(Ledger(self.path).server_setups("q"), [None, expected_note()])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT call_id FROM calls ORDER BY sequence").fetchall(),
                             [(old_id,), (new_id,)])

    def test_one_startup_snapshot_serves_two_calls(self):
        from filingqa import provenance

        self.reader.open_question("q", "key", SCOPE, 2, 12000, 60, NOW)
        # Observe the public PV2 boundary whether build_app imports the module or the function.
        owner = server_mcp if hasattr(server_mcp, "server_setup") else provenance
        with patch.object(owner, "server_setup", wraps=provenance.server_setup) as compute:
            app = self.app()
            self.assertEqual(compute.call_count, 1)
            with TestClient(app) as client:
                for _ in range(2):
                    self.assertFalse(self.call(client, "key")["isError"])
            self.assertEqual(compute.call_count, 1)
        self.assertEqual(self.reader.server_setups("q"), [expected_note()] * 2)
