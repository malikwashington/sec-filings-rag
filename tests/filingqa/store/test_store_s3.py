"""S3 additions for the store: atom ST23, `cached_fingerprint(path)` (design-v1-s3.md finding 4
and part I ruling 7; plan-s3.md group 1).

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until ST23 is built.

What invalidates the cache, exactly: a change of the file's size, of its modification time in
nanoseconds, or of its inode. Nothing else does. Both sides are tested here: each of the three
alone makes the next call read the file again, and bytes rewritten with all three held still
are NOT seen (the stated limit of the cache, accepted in part I.17 ruling 6). A missing file is
never answered from the cache.

Part I.17 ruling 2 adds: the cache is keyed on the absolute form of the path, given as a `str`
or a `Path`; it is not bounded; it calls `store.fingerprint` through the module at call time;
the file's stamp is taken before and after hashing and the value is kept only when the two
agree.

The files here are a few bytes long: a fingerprint is the SHA-256 of the file, whatever it holds.
"""
import hashlib
import inspect
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import store  # noqa: E402

A_BYTES = b"store A: forty bytes of made-up content."
B_BYTES = b"store B: forty bytes of other content..."
assert len(A_BYTES) == len(B_BYTES)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stamp(path: Path) -> tuple[int, int, int]:
    """The three things the cache is keyed on."""
    status = path.stat()
    return status.st_size, status.st_mtime_ns, status.st_ino


def rewrite_in_place(path: Path, data: bytes) -> None:
    """Write `data` over the file's bytes without making a new file: the inode stays."""
    with path.open("r+b") as handle:
        handle.write(data)
        handle.truncate()


def set_mtime_ns(path: Path, mtime_ns: int) -> None:
    os.utime(path, ns=(path.stat().st_atime_ns, mtime_ns))


class CachedFingerprintCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "store.sqlite"
        self.path.write_bytes(A_BYTES)

    def cached(self, path=None):
        return store.cached_fingerprint(self.path if path is None else path)


class SignatureTests(unittest.TestCase):
    def test_cached_fingerprint_takes_one_argument_named_path(self):
        self.assertEqual(list(inspect.signature(store.cached_fingerprint).parameters), ["path"])


class ValueTests(CachedFingerprintCase):
    """ST23: the value is that of `fingerprint(path)`, the SHA-256 of the file as lower-case hex."""

    def test_the_value_is_the_fingerprint_of_the_file(self):
        value = self.cached()
        self.assertIsInstance(value, str)
        self.assertEqual(value, sha256(A_BYTES))
        self.assertEqual(value, store.fingerprint(self.path))

    def test_a_second_and_a_third_call_give_the_same_value(self):
        self.assertEqual([self.cached() for _ in range(3)], [sha256(A_BYTES)] * 3)

    def test_the_value_is_kept_per_path(self):
        other = self.root / "other.sqlite"
        other.write_bytes(B_BYTES)
        empty = self.root / "empty.sqlite"
        empty.write_bytes(b"")
        for _ in range(2):
            self.assertEqual(self.cached(), sha256(A_BYTES))
            self.assertEqual(self.cached(other), sha256(B_BYTES))
            self.assertEqual(self.cached(empty), sha256(b""))

    def test_two_files_with_the_same_bytes_have_the_same_value(self):
        twin = self.root / "twin.sqlite"
        twin.write_bytes(A_BYTES)
        self.assertEqual(self.cached(twin), self.cached())


class ReusedWhileUnchangedTests(CachedFingerprintCase):
    """ST23: the value is reused while size, modification time (ns) and inode are unchanged.
    These tests show the reuse by its one visible effect: the file is not read again."""

    def test_bytes_rewritten_with_size_mtime_and_inode_held_still_are_not_seen(self):
        # The stated limit of the cache, written down as a test so that nobody widens or
        # narrows the key without saying so. `fingerprint` itself still sees the change.
        self.assertEqual(self.cached(), sha256(A_BYTES))
        before = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(stamp(self.path), before)
        self.assertEqual(self.path.read_bytes(), B_BYTES)
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.assertEqual(store.fingerprint(self.path), sha256(B_BYTES))

    def test_a_file_that_can_no_longer_be_read_is_still_answered_while_its_stamp_holds(self):
        if not hasattr(os, "geteuid") or os.geteuid() == 0:
            self.skipTest("needs a user whose reads a file mode can refuse")
        self.assertEqual(self.cached(), sha256(A_BYTES))
        before = stamp(self.path)
        os.chmod(self.path, 0)
        self.addCleanup(os.chmod, self.path, 0o600)
        self.assertEqual(stamp(self.path), before)
        with self.assertRaises(PermissionError):
            store.fingerprint(self.path)
        self.assertEqual(self.cached(), sha256(A_BYTES))


class ChangedFileIsSeenTests(CachedFingerprintCase):
    """ST23: a changed file is fingerprinted again. Each test changes one of the three things
    the cache is keyed on and holds the other two still."""

    def test_a_change_of_size_alone(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        rewrite_in_place(self.path, A_BYTES + b"!")
        set_mtime_ns(self.path, mtime_ns)
        self.assertEqual(stamp(self.path), (size + 1, mtime_ns, inode))
        self.assertEqual(self.cached(), sha256(A_BYTES + b"!"))

    def test_a_shorter_file_alone(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        rewrite_in_place(self.path, A_BYTES[:-1])
        set_mtime_ns(self.path, mtime_ns)
        self.assertEqual(stamp(self.path), (size - 1, mtime_ns, inode))
        self.assertEqual(self.cached(), sha256(A_BYTES[:-1]))

    def test_a_change_of_modification_time_alone_by_one_second(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        self.assertEqual(stamp(self.path), (size, mtime_ns + 1_000_000_000, inode))
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_a_modification_time_set_back_is_a_change_too(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns - 5_000_000_000)
        self.assertEqual(stamp(self.path), (size, mtime_ns - 5_000_000_000, inode))
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_a_change_of_modification_time_alone_by_one_nanosecond(self):
        # The key is the time in nanoseconds, not in seconds or as a float (a float of today's
        # date cannot tell two instants a nanosecond apart).
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1)
        if stamp(self.path) != (size, mtime_ns + 1, inode):
            self.skipTest("this file system does not keep nanoseconds")
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_a_change_of_inode_alone(self):
        # A new file of the same size and the same modification time renamed into place, which
        # is how `filingqa load` replaces a store.
        self.assertEqual(self.cached(), sha256(A_BYTES))
        size, mtime_ns, inode = stamp(self.path)
        staged = self.root / "staged.sqlite"
        staged.write_bytes(B_BYTES)
        set_mtime_ns(staged, mtime_ns)
        os.replace(staged, self.path)
        new_size, new_mtime_ns, new_inode = stamp(self.path)
        self.assertEqual((new_size, new_mtime_ns), (size, mtime_ns))
        self.assertNotEqual(new_inode, inode)
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_an_ordinary_rewrite_is_seen_and_the_new_value_is_then_the_kept_one(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        before = stamp(self.path)
        self.path.write_bytes(B_BYTES + b" and more")
        if stamp(self.path)[1] == before[1]:
            set_mtime_ns(self.path, before[1] + 1_000_000_000)
        self.assertEqual(self.cached(), sha256(B_BYTES + b" and more"))
        self.assertEqual(self.cached(), sha256(B_BYTES + b" and more"))

    def test_a_file_changed_and_changed_back_has_its_first_value_again(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        mtime_ns = stamp(self.path)[1]
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        self.assertEqual(self.cached(), sha256(B_BYTES))
        rewrite_in_place(self.path, A_BYTES)
        set_mtime_ns(self.path, mtime_ns + 2_000_000_000)
        self.assertEqual(self.cached(), sha256(A_BYTES))

    def test_a_stamp_seen_before_is_not_trusted_once_the_file_has_changed_since(self):
        # A under its first stamp, then B under a later one, then other bytes brought back
        # under the first stamp: the file changed since the last call, so it is read. A cache
        # that remembered every stamp it ever saw would answer with A's fingerprint.
        c_bytes = b"store C: forty bytes of a third content."
        self.assertEqual(len(c_bytes), len(A_BYTES))
        self.assertEqual(self.cached(), sha256(A_BYTES))
        first = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, first[1] + 1_000_000_000)
        self.assertEqual(self.cached(), sha256(B_BYTES))
        rewrite_in_place(self.path, c_bytes)
        set_mtime_ns(self.path, first[1])
        self.assertEqual(stamp(self.path), first)
        self.assertEqual(self.cached(), sha256(c_bytes))

    def test_a_change_to_one_path_does_not_touch_the_value_of_another(self):
        other = self.root / "other.sqlite"
        other.write_bytes(A_BYTES)
        self.assertEqual((self.cached(), self.cached(other)), (sha256(A_BYTES), sha256(A_BYTES)))
        mtime_ns = stamp(self.path)[1]
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        self.assertEqual((self.cached(), self.cached(other)), (sha256(B_BYTES), sha256(A_BYTES)))


class MissingFileTests(CachedFingerprintCase):
    """ST23: a missing file raises as `fingerprint` does. The cache never answers for a file
    that is not there (ask reports `store_unavailable` from exactly this, design-v1-s1.md 9.1)."""

    def raised_by_fingerprint(self, path):
        with self.assertRaises(OSError) as caught:
            store.fingerprint(path)
        return type(caught.exception)

    def test_a_file_that_never_existed(self):
        missing = self.root / "missing.sqlite"
        expected = self.raised_by_fingerprint(missing)
        self.assertIs(expected, FileNotFoundError)
        with self.assertRaises(OSError) as caught:
            self.cached(missing)
        self.assertIs(type(caught.exception), expected)

    def test_a_file_removed_after_its_value_was_kept(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.path.unlink()
        with self.assertRaises(OSError) as caught:
            self.cached()
        self.assertIs(type(caught.exception), FileNotFoundError)
        # And again: the failure itself is not turned into a kept answer.
        with self.assertRaises(FileNotFoundError):
            self.cached()

    def test_a_file_put_back_after_it_was_missing_is_fingerprinted_again(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.cached()
        self.path.write_bytes(B_BYTES)
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_a_path_that_is_a_folder_raises_as_fingerprint_does(self):
        folder = self.root / "folder"
        folder.mkdir()
        expected = self.raised_by_fingerprint(folder)
        for _ in range(2):
            with self.assertRaises(OSError) as caught:
                self.cached(folder)
            self.assertIs(type(caught.exception), expected)

    def test_a_folder_put_where_a_kept_file_was_raises(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.path.unlink()
        self.path.mkdir()
        expected = self.raised_by_fingerprint(self.path)
        with self.assertRaises(OSError) as caught:
            self.cached()
        self.assertIs(type(caught.exception), expected)


class PathFormTests(CachedFingerprintCase):
    """I.17 ruling 2: the cache is keyed on the absolute form of the path, a `str` or a `Path`."""

    def hold_new_bytes_under_the_old_stamp(self):
        """After this the file holds B and only a kept value still says A."""
        before = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(stamp(self.path), before)

    def in_folder(self, folder):
        previous = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, previous)

    def test_a_path_given_as_a_string_is_fingerprinted(self):
        self.assertEqual(store.cached_fingerprint(str(self.path)), sha256(A_BYTES))
        other = self.root / "other.sqlite"
        other.write_bytes(B_BYTES)
        self.assertEqual(store.cached_fingerprint(str(other)), sha256(B_BYTES))
        with self.assertRaises(FileNotFoundError):
            store.cached_fingerprint(str(self.root / "missing.sqlite"))

    def test_a_string_and_a_path_share_one_kept_value(self):
        for name, first, second in (("path then string", self.path, str(self.path)),
                                    ("string then path", str(self.path), self.path)):
            with self.subTest(order=name):
                self.path.write_bytes(A_BYTES)
                set_mtime_ns(self.path, stamp(self.path)[1] + 1_000_000_000)
                self.assertEqual(store.cached_fingerprint(first), sha256(A_BYTES))
                self.hold_new_bytes_under_the_old_stamp()
                self.assertEqual(store.cached_fingerprint(second), sha256(A_BYTES))

    def test_a_relative_and_an_absolute_path_share_one_kept_value(self):
        self.in_folder(self.root)
        relative = Path("store.sqlite")
        self.assertFalse(relative.is_absolute())
        # The folder as the process names it (a temporary folder can sit behind a link).
        absolute = Path(os.getcwd()) / "store.sqlite"
        self.assertEqual(store.cached_fingerprint(absolute), sha256(A_BYTES))
        self.hold_new_bytes_under_the_old_stamp()
        self.assertEqual(store.cached_fingerprint(relative), sha256(A_BYTES))
        self.assertEqual(store.cached_fingerprint("store.sqlite"), sha256(A_BYTES))

    def test_a_relative_path_kept_first_serves_the_absolute_one(self):
        self.in_folder(self.root)
        self.assertEqual(store.cached_fingerprint(Path("store.sqlite")), sha256(A_BYTES))
        self.hold_new_bytes_under_the_old_stamp()
        self.assertEqual(store.cached_fingerprint(Path(os.getcwd()) / "store.sqlite"), sha256(A_BYTES))
        self.assertEqual(store.cached_fingerprint(os.path.join(os.getcwd(), "store.sqlite")), sha256(A_BYTES))

    def test_the_same_relative_path_in_another_folder_is_another_file(self):
        first, second = self.root / "one", self.root / "two"
        for folder, data in ((first, A_BYTES), (second, B_BYTES)):
            folder.mkdir()
            (folder / "s.sqlite").write_bytes(data)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        seen = []
        for folder in (first, second, first):
            os.chdir(folder)
            seen.append(store.cached_fingerprint(Path("s.sqlite")))
        self.assertEqual(seen, [sha256(A_BYTES), sha256(B_BYTES), sha256(A_BYTES)])


class NotBoundedTests(CachedFingerprintCase):
    """I.17 ruling 2: the cache is not bounded."""

    def test_the_first_of_many_paths_is_still_kept_after_all_the_others(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        others = []
        for index in range(600):
            other = self.root / f"other-{index}.sqlite"
            other.write_bytes(b"%d" % index)
            others.append(other)
            self.assertEqual(self.cached(other), sha256(b"%d" % index))
        before = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(stamp(self.path), before)
        self.assertEqual(self.cached(), sha256(A_BYTES))
        # And the second, by the other sign of a kept value: `store.fingerprint` is not called.
        with mock.patch.object(store, "fingerprint", side_effect=AssertionError("read again")):
            self.assertEqual(self.cached(others[0]), sha256(b"0"))
            self.assertEqual(self.cached(others[299]), sha256(b"299"))


class ThroughTheModuleTests(CachedFingerprintCase):
    """I.17 ruling 2: `cached_fingerprint` calls `store.fingerprint` through the module at call
    time, so a test (and the frozen ask tests, which replace it) sees every read."""

    def counting(self, value=None):
        real = store.fingerprint
        calls = []

        def fingerprint(path):
            calls.append(path)
            return real(path) if value is None else value

        patcher = mock.patch.object(store, "fingerprint", fingerprint)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_cold_path_is_read_once_through_store_fingerprint_and_a_warm_one_not_at_all(self):
        calls = self.counting()
        self.assertEqual([self.cached() for _ in range(4)], [sha256(A_BYTES)] * 4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(os.path.abspath(calls[0]), os.path.abspath(self.path))

    def test_a_changed_file_is_read_once_more(self):
        calls = self.counting()
        self.cached()
        mtime_ns = stamp(self.path)[1]
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        self.assertEqual([self.cached() for _ in range(3)], [sha256(B_BYTES)] * 3)
        self.assertEqual(len(calls), 2)

    def test_the_value_is_whatever_store_fingerprint_gives_when_it_is_called(self):
        made_up = "f" * 64
        calls = self.counting(value=made_up)
        self.assertEqual(self.cached(), made_up)
        self.assertEqual(self.cached(), made_up)
        self.assertEqual(len(calls), 1)

    def test_a_relative_string_and_the_absolute_path_are_read_once_between_them(self):
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        calls = self.counting()
        values = [store.cached_fingerprint("store.sqlite"),
                  store.cached_fingerprint(Path(os.getcwd()) / "store.sqlite"),
                  store.cached_fingerprint(Path("store.sqlite")),
                  store.cached_fingerprint(os.path.join(os.getcwd(), "store.sqlite"))]
        self.assertEqual(values, [sha256(A_BYTES)] * 4)
        self.assertEqual(len(calls), 1)

    def test_two_paths_asked_for_in_turn_are_read_once_each(self):
        other = self.root / "other.sqlite"
        other.write_bytes(B_BYTES)
        calls = self.counting()
        for _ in range(5):
            self.assertEqual((self.cached(), self.cached(other)), (sha256(A_BYTES), sha256(B_BYTES)))
        self.assertEqual(len(calls), 2)

    def test_many_paths_are_read_once_each_and_the_earliest_are_still_kept(self):
        calls = self.counting()
        paths = []
        for index in range(600):
            path = self.root / f"many-{index}.sqlite"
            path.write_bytes(b"%d" % index)
            paths.append(path)
            self.cached(path)
        self.assertEqual(len(calls), 600)
        for index in (0, 1, 2, 299, 599):
            self.assertEqual(self.cached(paths[index]), sha256(b"%d" % index))
        self.assertEqual(len(calls), 600)

    def test_a_read_that_fails_after_a_change_raises_and_the_old_value_is_not_given(self):
        self.assertEqual(self.cached(), sha256(A_BYTES))
        mtime_ns = stamp(self.path)[1]
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        with mock.patch.object(store, "fingerprint", side_effect=PermissionError("denied")):
            for _ in range(2):
                with self.assertRaises(PermissionError):
                    self.cached()
        self.assertEqual(self.cached(), sha256(B_BYTES))

    def test_a_missing_file_is_not_read_and_a_failed_read_is_not_kept(self):
        calls = self.counting()
        with self.assertRaises(FileNotFoundError):
            self.cached(self.root / "missing.sqlite")
        with mock.patch.object(store, "fingerprint", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.cached()
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.assertEqual(len(calls), 1)


class StampBeforeAndAfterTests(CachedFingerprintCase):
    """I.17 ruling 2: the file's stamp is taken before and after hashing and the value is kept
    only when the two agree."""

    def changing_while_hashed(self, change):
        """`store.fingerprint` that hashes the file and then, the first time, runs `change`:
        the file is replaced while its fingerprint is being taken."""
        real = store.fingerprint
        calls = []

        def fingerprint(path):
            value = real(path)
            calls.append(value)
            if len(calls) == 1:
                change()
            return value

        patcher = mock.patch.object(store, "fingerprint", fingerprint)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_file_changed_while_it_was_hashed_is_not_kept(self):
        size, mtime_ns, inode = stamp(self.path)

        def change():
            rewrite_in_place(self.path, B_BYTES)
            set_mtime_ns(self.path, mtime_ns + 1_000_000_000)

        calls = self.changing_while_hashed(change)
        self.assertEqual(self.cached(), sha256(A_BYTES))
        # Nothing was kept, under the stamp before or the stamp after: the next call reads.
        self.assertEqual(self.cached(), sha256(B_BYTES))
        self.assertEqual(calls, [sha256(A_BYTES), sha256(B_BYTES)])
        self.assertEqual(self.cached(), sha256(B_BYTES))
        self.assertEqual(len(calls), 2)

    def test_a_file_renamed_into_place_while_it_was_hashed_is_not_kept(self):
        mtime_ns = stamp(self.path)[1]

        def change():
            staged = self.root / "staged.sqlite"
            staged.write_bytes(B_BYTES)
            set_mtime_ns(staged, mtime_ns)
            os.replace(staged, self.path)

        calls = self.changing_while_hashed(change)
        self.assertEqual(self.cached(), sha256(A_BYTES))
        self.assertEqual(self.cached(), sha256(B_BYTES))
        self.assertEqual(len(calls), 2)

    def test_the_value_is_not_kept_under_the_stamp_taken_before(self):
        # Changed while hashed, then brought back to the first stamp with yet other bytes: a
        # value kept under the first stamp would now be given for bytes it never described.
        c_bytes = b"store C: forty bytes of a third content."
        self.assertEqual(len(c_bytes), len(A_BYTES))
        before = stamp(self.path)

        def change():
            rewrite_in_place(self.path, B_BYTES)
            set_mtime_ns(self.path, before[1] + 1_000_000_000)

        calls = self.changing_while_hashed(change)
        self.assertEqual(self.cached(), sha256(A_BYTES))
        rewrite_in_place(self.path, c_bytes)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(stamp(self.path), before)
        self.assertEqual(self.cached(), sha256(c_bytes))
        self.assertEqual(len(calls), 2)

    def test_an_unchanged_file_is_kept_after_one_read(self):
        calls = self.changing_while_hashed(lambda: None)
        self.assertEqual([self.cached(), self.cached()], [sha256(A_BYTES)] * 2)
        self.assertEqual(len(calls), 1)


class TwoThreadsTests(CachedFingerprintCase):
    """ST23: safe to call from two threads."""

    def run_threads(self, work, count=8):
        barrier = threading.Barrier(count)
        errors = []

        def body(index):
            try:
                barrier.wait(10)
                work(index)
            except BaseException as error:  # noqa: BLE001 - reported below
                errors.append(error)

        threads = [threading.Thread(target=body, args=(index,)) for index in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertFalse(any(thread.is_alive() for thread in threads), "a thread did not finish")
        self.assertEqual(errors, [])

    def test_many_threads_asking_for_a_cold_path_all_get_its_fingerprint(self):
        seen = []
        self.run_threads(lambda index: seen.append(self.cached()))
        self.assertEqual(seen, [sha256(A_BYTES)] * 8)

    def test_threads_over_several_paths_never_get_the_value_of_another_path(self):
        paths = {}
        for index in range(4):
            path = self.root / f"store-{index}.sqlite"
            path.write_bytes(A_BYTES + bytes([index]))
            paths[path] = sha256(A_BYTES + bytes([index]))
        wrong = []

        def work(index):
            for turn in range(50):
                path = list(paths)[(index + turn) % len(paths)]
                value = store.cached_fingerprint(path)
                if value != paths[path]:
                    wrong.append((path.name, value))

        self.run_threads(work)
        self.assertEqual(wrong, [])

    def test_a_file_changed_between_two_rounds_of_threads_is_seen_by_every_thread(self):
        first, second = [], []
        self.run_threads(lambda index: first.append(self.cached()))
        mtime_ns = stamp(self.path)[1]
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
        self.run_threads(lambda index: second.append(self.cached()))
        self.assertEqual((first, second), ([sha256(A_BYTES)] * 8, [sha256(B_BYTES)] * 8))


class ThreadsShareTheCacheTests(CachedFingerprintCase):
    """ST23, "safe to call from two threads", seen through `store.fingerprint`."""

    def in_thread(self, work):
        seen = {}

        def body():
            try:
                seen["value"] = work()
            except BaseException as error:  # noqa: BLE001 - reported by the caller
                seen["error"] = error

        thread = threading.Thread(target=body)
        thread.start()
        return thread, seen

    def test_a_value_kept_by_one_thread_is_used_by_another_without_a_read(self):
        thread, seen = self.in_thread(self.cached)
        thread.join(60)
        self.assertEqual(seen, {"value": sha256(A_BYTES)})
        with mock.patch.object(store, "fingerprint", side_effect=AssertionError("read again")):
            thread, seen = self.in_thread(self.cached)
            thread.join(60)
            self.assertEqual(seen, {"value": sha256(A_BYTES)})
            self.assertEqual(self.cached(), sha256(A_BYTES))

    def test_a_file_changed_while_one_thread_hashes_it_is_never_given_its_old_fingerprint_later(self):
        # Thread one is held inside `store.fingerprint` with the hash of A in hand. The file
        # becomes B. Thread two asks, and thread one is let go as soon as thread two is on its
        # way: whichever finishes first, thread two and every later call must get B's value,
        # because A's was computed for a file that is no longer there.
        real = store.fingerprint
        hashing, release, second_started = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def fingerprint(path):
            value = real(path)
            calls.append(value)
            if len(calls) == 1:
                hashing.set()
                if not release.wait(60):
                    raise AssertionError("the first thread was never released")
            return value

        def second():
            second_started.set()
            return self.cached()

        with mock.patch.object(store, "fingerprint", fingerprint):
            first_thread, first_seen = self.in_thread(self.cached)
            self.assertTrue(hashing.wait(60), "the first thread never reached store.fingerprint")
            mtime_ns = stamp(self.path)[1]
            rewrite_in_place(self.path, B_BYTES)
            set_mtime_ns(self.path, mtime_ns + 1_000_000_000)
            second_thread, second_seen = self.in_thread(second)
            self.assertTrue(second_started.wait(60))
            release.set()
            first_thread.join(60)
            second_thread.join(60)
            self.assertFalse(first_thread.is_alive() or second_thread.is_alive(), "a thread did not finish")
            # Thread one may give the hash it took, or B's if it looked again; never an error.
            self.assertIn(first_seen.get("value"), (sha256(A_BYTES), sha256(B_BYTES)), first_seen)
            self.assertEqual(second_seen, {"value": sha256(B_BYTES)})
            self.assertEqual([self.cached(), self.cached()], [sha256(B_BYTES)] * 2)


class FingerprintItselfTests(CachedFingerprintCase):
    def test_fingerprint_still_reads_the_file_every_time(self):
        """DELIBERATE PIN: `fingerprint` is not the cached function. With size, modification
        time and inode held still it sees new bytes at once; ask relies on that when no
        function is injected (AK7)."""
        self.assertEqual(store.fingerprint(self.path), sha256(A_BYTES))
        before = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(stamp(self.path), before)
        self.assertEqual(store.fingerprint(self.path), sha256(B_BYTES))

    def test_fingerprint_is_not_changed_by_the_cache_being_warm(self):
        # Warm the cache, change the bytes under an unchanged stamp, and ask `fingerprint`.
        self.assertEqual(self.cached(), sha256(A_BYTES))
        before = stamp(self.path)
        rewrite_in_place(self.path, B_BYTES)
        set_mtime_ns(self.path, before[1])
        self.assertEqual(store.fingerprint(self.path), sha256(B_BYTES))


if __name__ == "__main__":
    unittest.main()
