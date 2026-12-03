"""MC10 (S6 C3). Exercise tools/call in process against a small store and a real ledger."""
import hashlib
import inspect
import sqlite3
import unittest
from contextlib import ExitStack, closing, contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.testclient import TestClient

import filingqa
from filingqa import canonical, embed, index, server_mcp, store, tools
from filingqa.ledger import Ledger
from tests.support.s1b import build_store, filing


NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
SCOPE = tools.Scope(tickers=("AAA",), forms=("10-K",))
SEARCH = {"tickers": ["AAA"], "query": "tariff", "k": 1}
BAD_FACTS = {"tickers": ["ZZZ"], "metric": "revenue", "span": "year"}
BUDGET = '{"v":1,"error":{"code":"budget_spent"}}'
SEARCH_FIELDS = ("mode", "collapse", "keep", "drop_names", "read_period", "depth",
                 "period_window", "near_share", "rrf_k")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def expected_setup(settings, index_path):
    # Build the PV2 value from the files and the settings supplied to this app.
    package = Path(filingqa.__file__).parent
    files = sorted([*package.rglob("*.py"), *(package / "resources").glob("*.json")],
                   key=lambda p: p.relative_to(package).as_posix())
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(package).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    search = settings or tools.SearchSettings()
    return {
        "code_sha256": digest.hexdigest(), "metrics_sha256": sha(package / "resources" / "metrics.json"),
        "search": {key: getattr(search, key) for key in SEARCH_FIELDS},
        "embedder": search.embedder.name if search.embedder else None,
        "index_sha256": sha(index_path) if index_path is not None else None, "errors": {},
    }


@contextmanager
def observe_server_function(module, name, observer):
    """Cover module-qualified calls and direct imports under any local name."""
    original = getattr(module, name)
    with ExitStack() as stack:
        for alias, value in list(vars(server_mcp).items()):
            if value is original:
                stack.enter_context(patch.object(server_mcp, alias, observer))
        stack.enter_context(patch.object(module, name, observer))
        yield


class AppCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = build_store(self.root / "store.sqlite", [
            filing("0000000001-25-000001", "AAA", "10-K", "2025-02-10",
                   ["The tariff raised costs.", "A second tariff applied."]),
        ])
        self.ledger = Ledger(self.root / "ledger.sqlite")

    def question(self, key, max_calls=8, max_chars=24000, *, now=NOW):
        self.ledger.open_question(key, key, SCOPE, max_calls, max_chars, 60, now)

    def app(self, ledger=None, **kwargs):
        return server_mcp.build_app(self.store, self.ledger if ledger is None else ledger,
                                    "test-token", clock=lambda: NOW, **kwargs)

    def indexed_settings(self):
        fake = embed.FakeEmbedder(64)
        path = self.root / "index.bin"
        index.build(self.store, path, fake)
        return tools.SearchSettings(mode="vector", embedder=fake), path

    def post(self, client, key, method="tools/call", tool="search_text", arguments=SEARCH,
             token="test-token"):
        params = {"name": tool, "arguments": arguments} if method == "tools/call" else {}
        return client.post("/mcp", headers={
            "Authorization": f"Bearer {token}", "X-Request-Key": key,
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

    def call(self, client, key, tool="search_text", arguments=SEARCH):
        response = self.post(client, key, tool=tool, arguments=arguments)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def setups_without_embedding(self, setups, expected):
        """A served search that embedded its query also stores the embedding usage (MC23); the rest is the setup."""
        rest = []
        for setup in setups:
            setup = dict(setup)
            embedding = setup.pop("embedding", None)
            if expected["embedder"]:
                self.assertEqual(set(embedding), {"calls", "model", "provider", "tokens"})
            else:
                self.assertIsNone(embedding)
            rest.append(setup)
        return rest

    def assert_payload(self, result, text, *, error):
        self.assertIs(result["isError"], error)
        self.assertEqual(result["content"], [{"type": "text", "text": text}])

    def assert_entry(self, entry, key, tool, arguments, disposition, text, handles, sequence=1):
        self.assertEqual(entry, {
            "question_id": key, "call_id": entry["call_id"], "sequence": sequence, "tool": tool,
            "arguments": arguments, "disposition": disposition, "payload": text,
            "payload_sha256": hashlib.sha256(text.encode()).hexdigest(), "handles": handles,
            "store_sha256": sha(self.store), "index_sha256": None,
            "admitted": NOW.isoformat(), "recorded": NOW.isoformat(),
            # The setup noted for the call is pinned by the setup tests; here only the key must be there.
            "server_setup": entry["server_setup"],
        })

    def assert_served(self, result, key, entry, sequence=1):
        call_id = entry["call_id"]
        with closing(store.open_store(self.store)) as db:
            expected = tools.call(db, SCOPE, "search_text", SEARCH, call_id)
        self.assertTrue(expected["items"])
        text = canonical({"v": 1, "call_id": call_id, "tool": "search_text", **expected}).decode()
        self.assert_payload(result, text, error=False)
        self.assert_entry(entry, key, "search_text", SEARCH, "served", text, tools.handles(expected), sequence)

    def assert_unknown_ticker(self, result, key, entry):
        text = canonical({"v": 1, "call_id": entry["call_id"], "error": {
            "code": "unknown_ticker", "message": "No filing for ticker ZZZ",
        }}).decode()
        self.assert_payload(result, text, error=True)
        self.assert_entry(entry, key, "get_facts", BAD_FACTS, "error", text, [])


class AdmittedCallTests(AppCase):
    def check_setup(self, settings=None, index_path=None, *, open_at_build=False):
        options = {"settings": settings} if settings is not None else {}
        if open_at_build:
            options["index_path"] = index_path
        expected = expected_setup(settings, index_path)
        self.question("regular")
        self.question("tiny", max_chars=1)
        events = []
        real_call = tools.call

        def note(call_id, setup):
            events.append(("note", call_id, canonical(setup)))

        def serve(*args, **kwargs):
            bound = inspect.signature(real_call).bind(*args, **kwargs).arguments
            dispatch = ("serve", bound["call_id"])
            if bound["tool"] == "search_text":
                actual = bound.get("settings") or tools.SearchSettings()
                dispatch += (canonical({k: getattr(actual, k) for k in SEARCH_FIELDS}),
                             actual.embedder.name if actual.embedder else None,
                             actual.index.sha256 if actual.index else None)
            events.append(dispatch)
            return real_call(*args, **kwargs)

        with patch.object(self.ledger, "note_server_setup", note, create=True), \
                observe_server_function(tools, "call", serve), TestClient(self.app(**options)) as client:
            served = self.call(client, "regular")
            again = self.call(client, "regular", arguments=dict(SEARCH, k=2))
            error = self.call(client, "regular", "get_facts", BAD_FACTS)
            tiny = self.call(client, "tiny")

        self.assertEqual([result["isError"] for result in (served, again, error, tiny)],
                         [False, False, True, True])
        entries = self.ledger.entries("regular") + self.ledger.entries("tiny")
        self.assertEqual([e["disposition"] for e in entries], ["served", "served", "error", "refused"])
        expected_events = []
        for entry in entries:
            self.assertEqual(entry["index_sha256"], expected["index_sha256"])
            expected_events.append(("note", entry["call_id"], canonical(expected)))
            dispatch = ("serve", entry["call_id"])
            if entry["tool"] == "search_text":
                dispatch += (canonical(expected["search"]), expected["embedder"], expected["index_sha256"])
            expected_events.append(dispatch)
            if entry["tool"] == "search_text" and entry["disposition"] == "served" and expected["embedder"]:
                # MC23: a served search that embedded its query notes the embedding usage once more.
                embedding = {"calls": 1, "model": expected["embedder"], "provider": "openai", "tokens": None}
                expected_events.append(("note", entry["call_id"], canonical({**expected, "embedding": embedding})))
        self.assertEqual(events, expected_events)

    def test_default_search(self):
        self.check_setup()

    def test_keyword_search(self):
        self.check_setup(tools.SearchSettings(
            mode="any", collapse="near", keep="earliest", drop_names=True, read_period=True,
            depth=17, period_window=9, near_share=0.4, rrf_k=21,
        ))

    def test_indexed_search(self):
        settings, path = self.indexed_settings()
        with closing(index.open_index(path, sha(self.store), settings.embedder.name)) as opened:
            self.check_setup(replace(settings, index=opened), path)

    def test_index_path_search(self):
        settings, path = self.indexed_settings()
        real_open = index.open_index

        def open_index(*args, **kwargs):
            opened = real_open(*args, **kwargs)
            self.addCleanup(opened.close)
            return opened

        with observe_server_function(index, "open_index", open_index):
            self.check_setup(settings, path, open_at_build=True)

    def test_changed_store_search_notes_the_open_index(self):
        settings, path = self.indexed_settings()
        expected = expected_setup(settings, path)
        self.question("changed-store")
        events = []
        real_record = self.ledger.record

        def note(call_id, setup):
            events.append(("note", call_id, canonical(setup)))

        def record(call_id, *args, **kwargs):
            events.append(("record", call_id))
            return real_record(call_id, *args, **kwargs)

        with closing(index.open_index(path, sha(self.store), settings.embedder.name)) as opened, \
                patch.object(self.ledger, "note_server_setup", note, create=True), \
                patch.object(self.ledger, "record", record), \
                TestClient(self.app(settings=replace(settings, index=opened))) as client:
            other = build_store(self.root / "other.sqlite", [
                filing("0000000002-26-000001", "AAA", "10-K", "2026-02-10", ["A new filing."]),
            ])
            other.replace(self.store)
            result = self.call(client, "changed-store")
        entry, = self.ledger.entries("changed-store")
        self.assertEqual(entry["disposition"], "error")
        text = canonical({"v": 1, "call_id": entry["call_id"], "error": {
            "code": "index_mismatch", "message": "the store changed; rebuild the index",
        }}).decode()
        self.assert_payload(result, text, error=True)
        # This admitted error is decided by the server before tools.call runs.
        self.assertEqual(events, [("note", entry["call_id"], canonical(expected)), ("record", entry["call_id"])])

    def test_only_admitted_calls_get_notes(self):
        self.question("one", max_calls=1)
        self.question("live")
        self.question("expired", now=NOW - timedelta(minutes=2))
        self.question("closed")
        self.ledger.close("closed", NOW)
        self.question("closing")
        real_admit = self.ledger.admit
        notes = []

        def note(call_id, setup):
            notes.append((call_id, canonical(setup)))

        def admit(key, *args, **kwargs):
            if key == "closing":
                self.ledger.close(key, NOW)
            return real_admit(key, *args, **kwargs)

        with patch.object(self.ledger, "admit", admit), \
                patch.object(self.ledger, "note_server_setup", note, create=True), \
                TestClient(self.app()) as client:
            # A real admission first gives a misplaced note a stale call ID to reuse.
            self.assertFalse(self.call(client, "one")["isError"])
            entry, = self.ledger.entries("one")
            self.assertEqual(self.post(client, "live", "tools/list").status_code, 200)
            for method in ("tools/list", "tools/call"):
                self.assertEqual(self.post(client, "live", method, token="wrong").status_code, 401)
                for key in ("unknown", "expired", "closed"):
                    with self.subTest(method=method, key=key):
                        self.assertEqual(self.post(client, key, method).status_code, 403)
            self.assertEqual(self.post(client, "one", "tools/list").status_code, 403)
            self.assert_payload(self.call(client, "one"), BUDGET, error=True)
            self.assert_payload(self.call(client, "closing"), '{"v":1,"error":{"code":"refused"}}', error=True)
        self.assertEqual(notes, [(entry["call_id"], canonical(expected_setup(None, None)))])
        self.assertEqual(self.ledger.entries("one"), [entry])
        for key in ("live", "unknown", "expired", "closed", "closing"):
            self.assertEqual(self.ledger.entries(key), [])

    def test_note_exception_still_serves_and_records(self):
        self.question("write-failed")
        self.question("bad")
        self.question("small", max_chars=1)
        attempts = []
        failures = (ValueError("Unknown call id"), None, RuntimeError("write failed"),
                    sqlite3.OperationalError("write failed"))

        def intermittent_write(call_id, setup):
            attempts.append(call_id)
            fault = failures[len(attempts) - 1]
            if fault is not None:
                raise fault
            return Ledger.note_server_setup(self.ledger, call_id, setup)

        with patch.object(self.ledger, "note_server_setup", intermittent_write, create=True), \
                TestClient(self.app()) as client:
            served = self.call(client, "write-failed")
            again = self.call(client, "write-failed")
            error = self.call(client, "bad", "get_facts", BAD_FACTS)
            small = self.call(client, "small")
        first, second = self.ledger.entries("write-failed")
        bad, = self.ledger.entries("bad")
        refused, = self.ledger.entries("small")
        self.assertEqual(attempts, [e["call_id"] for e in (first, second, bad, refused)])
        self.assert_served(served, "write-failed", first)
        self.assert_served(again, "write-failed", second, sequence=2)
        self.assert_unknown_ticker(error, "bad", bad)
        self.assert_payload(small, BUDGET, error=True)
        self.assert_entry(refused, "small", "search_text", SEARCH, "refused", BUDGET, [])
        self.assertEqual(self.ledger.server_setups("write-failed"), [None, expected_setup(None, None)])
        self.assertEqual(self.ledger.server_setups("bad"), [None])
        self.assertEqual(self.ledger.server_setups("small"), [None])


class SetupLifetimeTests(AppCase):
    def test_computed_after_open_once_per_app(self):
        pv = import_module("filingqa.provenance")
        real_setup = pv.server_setup
        real_open = index.open_index
        events = []
        base, path = self.indexed_settings()
        other_ledger = Ledger(self.root / "other-ledger.sqlite")
        missing = self.root / "missing-metrics.json"
        apps = []

        def open_index(*args, **kwargs):
            opened = real_open(*args, **kwargs)
            self.addCleanup(opened.close)
            events.append("opened")
            return opened

        def server_setup(settings, index_sha256):
            events.append("computed")
            return real_setup(settings, index_sha256, metrics_path=missing)

        with observe_server_function(index, "open_index", open_index), \
                observe_server_function(pv, "server_setup", server_setup):
            for number, ledger in enumerate((self.ledger, other_ledger), start=1):
                settings = replace(base, depth=number * 17)
                expected = real_setup(settings, sha(path), metrics_path=missing)
                self.assertIsNone(expected["metrics_sha256"])
                self.assertTrue(expected["errors"]["metrics_sha256"])
                ledger.open_question("q", "q", SCOPE, 8, 24000, 60, NOW)
                apps.append((self.app(ledger=ledger, settings=settings, index_path=path), ledger, expected))
                self.assertEqual(events, ["opened", "computed"] * number)

            # Both apps have been built before either app serves a call.
            for app, ledger, expected in apps:
                with TestClient(app) as client:
                    for k in (1, 2):
                        self.assertFalse(self.call(client, "q", arguments=dict(SEARCH, k=k))["isError"])
                self.assertEqual(self.setups_without_embedding(ledger.server_setups("q"), expected), [expected, expected])
            self.assertEqual(events, ["opened", "computed"] * 2)

    def test_once_per_app_without_index_path(self):
        pv = import_module("filingqa.provenance")
        real_setup = pv.server_setup
        vector, path = self.indexed_settings()
        with closing(index.open_index(path, sha(self.store), vector.embedder.name)) as opened:
            for key, settings in (("default", None), ("keyword", tools.SearchSettings(mode="any")),
                                  ("preopened", replace(vector, index=opened))):
                with self.subTest(key=key):
                    computations = []

                    def compute(settings, index_sha256):
                        setup = real_setup(settings, index_sha256)
                        computations.append(deepcopy(setup))
                        return setup

                    expected = expected_setup(settings, path if key == "preopened" else None)
                    self.question(key)
                    with observe_server_function(pv, "server_setup", compute):
                        app = self.app(settings=settings)
                        self.assertEqual(computations, [expected])
                        with TestClient(app) as client:
                            for k in (1, 2):
                                self.assertFalse(self.call(client, key, arguments=dict(SEARCH, k=k))["isError"])
                        self.assertEqual(computations, [expected])
                    self.assertEqual(self.setups_without_embedding(self.ledger.server_setups(key), expected),
                                     [expected, expected])


class CompatibilityTests(AppCase):
    def test_build_app_parameters(self):
        """DELIBERATE PIN. Existing callers can use the same positional and keyword arguments."""
        params = inspect.signature(server_mcp.build_app).parameters
        self.assertEqual(list(params), ["store_path", "ledger", "bearer_token", "clock",
                                        "settings", "index_path", "companies", "soft_stop", "quota",
                                        "drop_served"])
        for param in params.values():
            self.assertIs(param.kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, param.name)
        for name in ("store_path", "ledger", "bearer_token"):
            self.assertIs(params[name].default, inspect.Parameter.empty)
        self.assertTrue(callable(params["clock"].default))
        self.assertIsNone(params["settings"].default)
        self.assertIsNone(params["index_path"].default)
        self.assertIsNone(params["companies"].default)
        self.assertIs(params["soft_stop"].default, False)
        self.assertIs(params["quota"].default, False)

    def test_payloads(self):
        """DELIBERATE PIN. Compare the exact served, tool-error and budget-refusal texts."""
        self.question("ok", max_calls=1)
        self.question("bad")
        self.question("small", max_chars=1)
        with TestClient(self.app()) as client:
            served = self.call(client, "ok")
            entry, = self.ledger.entries("ok")
            self.assert_served(served, "ok", entry)
            error = self.call(client, "bad", "get_facts", BAD_FACTS)
            bad, = self.ledger.entries("bad")
            self.assert_unknown_ticker(error, "bad", bad)
            self.assert_payload(self.call(client, "small"), BUDGET, error=True)
            refused, = self.ledger.entries("small")
            self.assertEqual((refused["disposition"], refused["payload"]), ("refused", BUDGET))
            self.assert_payload(self.call(client, "ok"), BUDGET, error=True)
