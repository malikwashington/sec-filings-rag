"""MC6 (design-v1-s1b.md, part C, and ruling 17 of part F): the store fingerprint is computed
once per store file."""
import asyncio
import builtins
import hashlib
import inspect
import io
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module, server_mcp, store, tools  # noqa: E402
import httpx2  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

TOKEN = "static-bearer-token"
KEY = "live-request-key"
SECOND_KEY = "second-live-request-key"
FACT_ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
BAD_ARGUMENTS = dict(FACT_ARGUMENTS, metric="nope")
SEARCH_ARGUMENTS = {"query": "export controls", "tickers": ["NVDA"]}
LONG_NOTE = "a longer note " * 20
# Half past a whole second, so that one nanosecond more is the same second and the same float.
MTIME_NS = 1_800_000_000 * 10**9 + 500_000_000
RESULT = {
    "items": [{"kind": "evidence", "handle": "F-0123456789abcdef", "value": "120"}],
    "left_out": None,
}


class ReadyServer(uvicorn.Server):
    def __init__(self, config):
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.ready.set()


class RunningApp:
    """The application on a loopback port, as in the server's first test module."""

    def __init__(self, app):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.port = self.socket.getsockname()[1]
        config = uvicorn.Config(app, log_level="critical", access_log=False)
        self.server = ReadyServer(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        if not self.server.ready.wait(10):
            self.server.should_exit = True
            self.thread.join(10)
            self.socket.close()
            raise AssertionError("uvicorn did not start")
        return f"http://127.0.0.1:{self.port}/mcp"

    def __exit__(self, exc_type, exc_value, traceback):
        self.server.should_exit = True
        self.thread.join(10)
        self.socket.close()
        if self.thread.is_alive():
            raise AssertionError("uvicorn did not stop")


@asynccontextmanager
async def mcp_session(url, key=KEY):
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": key}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


def store_bytes(folder: Path, name: str, rows: int, note: str) -> bytes:
    """The bytes of a small valid SQLite file. Files made with the same rows and notes of the
    same length have the same size and different content."""
    path = folder / name
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE note (text TEXT)")
        db.executemany("INSERT INTO note VALUES (?)", [(note,)] * rows)
    db.close()
    data = path.read_bytes()
    path.unlink()
    return data


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class CountedReads:
    """A file object that adds the bytes read through it to a list."""

    def __init__(self, handle, counts):
        self._handle = handle
        self._counts = counts

    def __getattr__(self, name):
        return getattr(self._handle, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._handle.close()

    def _counted(self, data):
        self._counts.append(len(data))
        return data

    def read(self, *args):
        return self._counted(self._handle.read(*args))

    def read1(self, *args):
        return self._counted(self._handle.read1(*args))

    def readall(self):
        return self._counted(self._handle.readall())

    def readinto(self, buffer):
        count = self._handle.readinto(buffer)
        self._counts.append(count or 0)
        return count

    def readinto1(self, buffer):
        count = self._handle.readinto1(buffer)
        self._counts.append(count or 0)
        return count


class FingerprintOncePerStoreFileTests(unittest.IsolatedAsyncioTestCase):
    """Every test here fails until MC6 is built, on a count of `store.fingerprint` calls (or, in
    one test, of bytes read). The assertions on the recorded SHA-256 values and on the notes
    served pass today: they are deliberate pins of behaviour MC6 must not change."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = self.root / "store.sqlite"
        self.first = store_bytes(self.root, "first.sqlite", 1, "first")
        self.same_size = store_bytes(self.root, "same.sqlite", 1, "other")
        self.third = store_bytes(self.root, "third.sqlite", 1, "third")
        self.larger = store_bytes(self.root, "larger.sqlite", 2000, LONG_NOTE)
        self.assertEqual(len(self.first), len(self.same_size))
        self.assertEqual(len(self.first), len(self.third))
        self.assertEqual(len({self.first, self.same_size, self.third}), 3)
        self.assertGreater(len(self.larger), len(self.first))
        self.note_of = {
            sha256(self.first): "first", sha256(self.same_size): "other",
            sha256(self.third): "third", sha256(self.larger): LONG_NOTE,
        }
        self.store_path.write_bytes(self.first)
        self.ledger = ledger_module.Ledger(self.root / "ledger.sqlite")
        self.scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
        self.now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
        self.open_key("q-1", KEY)

        self.real_fingerprint = store.fingerprint
        fingerprints = mock.patch.object(store, "fingerprint", wraps=store.fingerprint)
        self.fingerprint = fingerprints.start()
        self.addCleanup(fingerprints.stop)

        # The note each call read through the connection it was given: which file was served.
        self.served = []

        def fake_call(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000):
            self.served.append(db.execute("SELECT text FROM note LIMIT 1").fetchone()[0])
            if arguments.get("metric") == "nope":
                raise tools.ToolError("unknown_metric", "Unknown metric: nope")
            return json.loads(json.dumps(RESULT))

        calls = mock.patch.object(tools, "call", side_effect=fake_call)
        calls.start()
        self.addCleanup(calls.stop)
        self.app = self.build(self.store_path)

    def build(self, store_path):
        return server_mcp.build_app(store_path, self.ledger, TOKEN, clock=lambda: self.now)

    def open_key(self, question_id, key):
        # A week to live, so that a test may move the clock a day on.
        self.ledger.open_question(question_id, key, self.scope, 12, 60000, 7 * 86400, self.now)

    def recorded(self, question_id="q-1"):
        return [entry["store_sha256"] for entry in self.ledger.entries(question_id)]

    def stat_triple(self, path=None):
        status = (path or self.store_path).stat()
        return status.st_size, status.st_mtime_ns, status.st_ino

    def rewrite_in_place(self, data, mtime_ns):
        """New content in the same file (same inode), with the modification time given."""
        with self.store_path.open("r+b") as handle:
            handle.write(data)
        os.utime(self.store_path, ns=(mtime_ns, mtime_ns))

    def fingerprint_paths(self):
        """The `path` of each `store.fingerprint` call, however it was passed, resolved."""
        signature = inspect.signature(self.real_fingerprint)
        return [Path(signature.bind(*call.args, **call.kwargs).arguments["path"]).resolve()
                for call in self.fingerprint.call_args_list]

    def assert_served_and_recorded(self, contents, question_id="q-1"):
        """Each entry of the question names the given file, and (when the question is the only
        one called) each call read that same file: the hash is of the store served."""
        self.assertEqual(self.recorded(question_id), [sha256(data) for data in contents])
        if question_id == "q-1" and not self.ledger.entries("q-2"):
            self.assertEqual(self.served, [self.note_of[sha256(data)] for data in contents])

    async def test_fingerprint_runs_once_across_served_and_error_calls_on_an_unchanged_store(self):
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                first = await session.call_tool("get_facts", FACT_ARGUMENTS)
                failed = await session.call_tool("get_facts", BAD_ARGUMENTS)
                third = await session.call_tool("get_facts", FACT_ARGUMENTS)
                # The other tool: a fingerprint kept per tool would hash again here.
                searched = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                fifth = await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertEqual([result.is_error for result in (first, failed, third, searched, fifth)],
                         [False, True, False, False, False])
        entries = self.ledger.entries("q-1")
        self.assertEqual([entry["disposition"] for entry in entries],
                         ["served", "error", "served", "served", "served"])
        self.assertEqual([entry["tool"] for entry in entries],
                         ["get_facts", "get_facts", "get_facts", "search_text", "get_facts"])
        self.assert_served_and_recorded([self.first] * 5)
        self.assertEqual(self.recorded(), [sha256(self.store_path.read_bytes())] * 5)
        self.assertEqual(self.fingerprint.call_count, 1)
        # Part C fixes the function called, not how its argument is spelled.
        self.assertEqual(self.fingerprint_paths(), [self.store_path.resolve()])

    async def test_one_fingerprint_serves_every_key_and_session_of_the_app(self):
        self.open_key("q-2", SECOND_KEY)
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
            async with mcp_session(url, SECOND_KEY) as other:
                await other.call_tool("search_text", SEARCH_ARGUMENTS)
                await other.call_tool("get_facts", BAD_ARGUMENTS)
            async with mcp_session(url) as again:
                await again.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertEqual(self.recorded("q-1"), [sha256(self.first)] * 2)
        self.assertEqual(self.recorded("q-2"), [sha256(self.first)] * 2)
        self.assertEqual(self.served, ["first"] * 4)
        self.assertEqual(self.fingerprint.call_count, 1)

    async def test_overlapping_first_calls_on_an_unchanged_store_hash_it_once(self):
        # Part C: "across N calls on an unchanged store, store.fingerprint runs once", and
        # ruling 17: overlapping first calls hash it once. A slow hash keeps the first call
        # busy while the second arrives. A server that hashes on its event loop cannot
        # overlap and passes; one that hashes elsewhere needs a guard.
        def slow(path):
            time.sleep(0.3)
            return self.real_fingerprint(path)

        self.fingerprint.side_effect = slow
        self.open_key("q-2", SECOND_KEY)
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session, mcp_session(url, SECOND_KEY) as other:
                await asyncio.gather(
                    session.call_tool("get_facts", FACT_ARGUMENTS),
                    other.call_tool("get_facts", FACT_ARGUMENTS),
                )
        self.assertEqual(self.recorded("q-1"), [sha256(self.first)])
        self.assertEqual(self.recorded("q-2"), [sha256(self.first)])
        self.assertEqual(self.fingerprint.call_count, 1)

    async def test_a_call_on_an_unchanged_store_does_not_read_the_file_through_again(self):
        # Ruling 17: a call that finds the triple unchanged may stat the file and must not
        # read it through. Counting store.fingerprint calls would miss a server that hashes
        # the file itself on every call. Bytes read through Python's open are counted;
        # SQLite's own reads are not.
        counts = []
        real_open = io.open
        store_file = os.path.realpath(self.store_path)

        def counting_open(file, *args, **kwargs):
            handle = real_open(file, *args, **kwargs)
            if isinstance(file, (str, bytes, os.PathLike)) and \
                    os.path.realpath(os.fsdecode(file)) == store_file:
                return CountedReads(handle, counts)
            return handle

        with mock.patch.object(io, "open", counting_open), \
                mock.patch.object(builtins, "open", counting_open), \
                RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                read_by_first_call = sum(counts)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", BAD_ARGUMENTS)
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
                read_by_later_calls = sum(counts) - read_by_first_call
        self.assert_served_and_recorded([self.first] * 4)
        # The counter sees a hash of the file: the first call read all of it.
        self.assertGreaterEqual(read_by_first_call, len(self.first))
        # Three more calls together read less than one copy of it.
        self.assertLess(read_by_later_calls, len(self.first))

    async def test_a_replaced_store_file_gives_the_new_value_on_the_next_call_and_is_hashed_once(self):
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                # Asserted after the session: a failure raised inside it would come out wrapped.
                count_before_replacement = self.fingerprint.call_count

                replacement = self.root / "replacement.sqlite"
                replacement.write_bytes(self.larger)
                os.replace(replacement, self.store_path)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", BAD_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        # The notes served show the replacement was also the file read from then on.
        self.assert_served_and_recorded([self.first] * 2 + [self.larger] * 3)
        self.assertEqual(count_before_replacement, 1)
        self.assertEqual(self.fingerprint.call_count, 2)

    async def test_a_tool_error_on_the_first_call_after_a_replacement_carries_the_new_value(self):
        # An error path that records the last value without looking at the file would be stale.
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                replacement = self.root / "replacement.sqlite"
                replacement.write_bytes(self.larger)
                os.replace(replacement, self.store_path)
                failed = await session.call_tool("get_facts", BAD_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertTrue(failed.is_error)
        self.assertEqual([entry["disposition"] for entry in self.ledger.entries("q-1")],
                         ["served", "served", "error", "served"])
        self.assert_served_and_recorded([self.first] * 2 + [self.larger] * 2)
        self.assertEqual(self.fingerprint.call_count, 2)

    async def test_each_part_of_size_mtime_and_inode_alone_makes_the_fingerprint_stale(self):
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                size, mtime_ns, inode = self.stat_triple()

                # Only the inode differs: another file of the same size and time takes the name.
                replacement = self.root / "replacement.sqlite"
                replacement.write_bytes(self.same_size)
                os.utime(replacement, ns=(mtime_ns, mtime_ns))
                os.replace(replacement, self.store_path)
                after_inode = self.stat_triple()
                await session.call_tool("get_facts", FACT_ARGUMENTS)

                # Only the time differs: the same file is rewritten in place with the first bytes.
                self.rewrite_in_place(self.first, mtime_ns + 1_000_000_000)
                after_time = self.stat_triple()
                await session.call_tool("get_facts", FACT_ARGUMENTS)

                # Only the size differs: the same file grows and its time is put back.
                self.rewrite_in_place(self.larger, after_time[1])
                after_size = self.stat_triple()
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        # The three changes were what they were meant to be: one part of the triple each.
        self.assertEqual(after_inode[:2], (size, mtime_ns))
        self.assertNotEqual(after_inode[2], inode)
        self.assertEqual((after_time[0], after_time[2]), (after_inode[0], after_inode[2]))
        self.assertNotEqual(after_time[1], after_inode[1])
        self.assertEqual(after_size[1:], after_time[1:])
        self.assertNotEqual(after_size[0], after_time[0])
        self.assert_served_and_recorded(
            [self.first, self.same_size, self.first, self.larger, self.larger])
        self.assertEqual(self.fingerprint.call_count, 4)

    async def test_one_nanosecond_of_mtime_alone_makes_the_fingerprint_stale(self):
        # Part C names st_mtime_ns. Whole seconds, or the float st_mtime, cannot see this change.
        probe = self.root / "probe"
        probe.write_bytes(b"")
        os.utime(probe, ns=(MTIME_NS + 1, MTIME_NS + 1))
        if probe.stat().st_mtime_ns != MTIME_NS + 1:
            self.skipTest("this filesystem does not keep modification times to the nanosecond")
        os.utime(self.store_path, ns=(MTIME_NS, MTIME_NS))
        before = self.store_path.stat()
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                self.rewrite_in_place(self.same_size, MTIME_NS + 1)
                after = self.store_path.stat()
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertEqual((after.st_size, after.st_ino), (before.st_size, before.st_ino))
        self.assertEqual((before.st_mtime_ns, after.st_mtime_ns), (MTIME_NS, MTIME_NS + 1))
        self.assertEqual(after.st_mtime, before.st_mtime)
        self.assert_served_and_recorded([self.first] * 2 + [self.same_size] * 2)
        self.assertEqual(self.fingerprint.call_count, 2)

    async def test_a_triple_seen_before_is_hashed_again_when_it_is_not_the_last_one(self):
        # Part C keeps the last fingerprint only, and ruling 17 says so: a triple seen earlier
        # but not the last one is hashed again. A table of every triple seen would give the
        # first file's value for the third file here, which has the first file's triple.
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                original = self.stat_triple()
                self.rewrite_in_place(self.same_size, original[1] + 1_000_000_000)
                between = self.stat_triple()
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                self.rewrite_in_place(self.third, original[1])
                back = self.stat_triple()
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertNotEqual(between, original)
        self.assertEqual(back, original)
        self.assert_served_and_recorded([self.first, self.same_size, self.third, self.third])
        self.assertEqual(self.fingerprint.call_count, 3)

    async def test_a_change_of_ctime_alone_does_not_hash_again(self):
        # "Only when that triple differs": the change time is not in the triple.
        self.store_path.chmod(0o600)
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                before = self.store_path.stat()
                time.sleep(0.01)
                self.store_path.chmod(0o644)
                after = self.store_path.stat()
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertNotEqual(after.st_ctime_ns, before.st_ctime_ns)
        self.assertEqual((after.st_size, after.st_mtime_ns, after.st_ino),
                         (before.st_size, before.st_mtime_ns, before.st_ino))
        self.assert_served_and_recorded([self.first] * 3)
        self.assertEqual(self.fingerprint.call_count, 1)

    async def test_the_passing_of_time_alone_does_not_hash_again(self):
        # "Only when that triple differs": the fingerprint has no time to live.
        started = self.now
        with RunningApp(self.app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                self.now = started + timedelta(days=1)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                self.now = started + timedelta(days=2)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
        entries = self.ledger.entries("q-1")
        self.assertEqual([entry["disposition"] for entry in entries], ["served"] * 3)
        # The server did see the clock move.
        self.assertEqual(len({entry["recorded"] for entry in entries}), 3)
        self.assert_served_and_recorded([self.first] * 3)
        self.assertEqual(self.fingerprint.call_count, 1)

    async def test_two_apps_on_two_store_files_keep_a_fingerprint_each(self):
        # build_app keeps the fingerprint. One kept for the whole module would be thrown away
        # at every turn here, or would name the other app's store.
        other_path = self.root / "other.sqlite"
        other_path.write_bytes(self.same_size)
        os.utime(other_path, ns=(self.stat_triple()[1],) * 2)
        self.assertEqual(self.stat_triple(other_path)[:2], self.stat_triple()[:2])
        self.open_key("q-2", SECOND_KEY)
        with RunningApp(self.app) as url, RunningApp(self.build(other_path)) as other_url:
            async with mcp_session(url) as session, \
                    mcp_session(other_url, SECOND_KEY) as other:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await other.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await other.call_tool("get_facts", BAD_ARGUMENTS)
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertEqual(self.recorded("q-1"), [sha256(self.first)] * 3)
        self.assertEqual(self.recorded("q-2"), [sha256(self.same_size)] * 2)
        self.assertEqual(self.served, ["first", "other", "first", "other", "first"])
        self.assertEqual(self.fingerprint_paths(),
                         [self.store_path.resolve(), other_path.resolve()])

    async def test_two_apps_on_the_same_store_file_keep_a_fingerprint_each(self):
        # Ruling 17: the fingerprint is kept per application returned by build_app. Two
        # applications on one file each hash it once; one kept per path for the whole module
        # would hash it once in all.
        self.open_key("q-2", SECOND_KEY)
        with RunningApp(self.app) as url, RunningApp(self.build(self.store_path)) as other_url:
            async with mcp_session(url) as session, \
                    mcp_session(other_url, SECOND_KEY) as other:
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                count_after_the_first_app = self.fingerprint.call_count
                await other.call_tool("get_facts", FACT_ARGUMENTS)
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
                await other.call_tool("get_facts", BAD_ARGUMENTS)
                await session.call_tool("get_facts", FACT_ARGUMENTS)
                await other.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertEqual(self.recorded("q-1"), [sha256(self.first)] * 3)
        self.assertEqual(self.recorded("q-2"), [sha256(self.first)] * 3)
        self.assertEqual(self.served, ["first"] * 6)
        self.assertEqual(count_after_the_first_app, 1)
        self.assertEqual(self.fingerprint_paths(), [self.store_path.resolve()] * 2)


if __name__ == "__main__":
    unittest.main()
