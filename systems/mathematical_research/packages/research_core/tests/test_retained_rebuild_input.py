"""Retained input units; run native/Store fixtures only on admitted RH staging.

These fixtures do not qualify full-corpus duration or independent source
semantics. They exercise exact byte hashing, transaction-coupled row progress,
and a file rename whose final catalog write was lost. No mock runtime profile.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core.retained_rebuild_input import InputMaterializationError, InputMaterializer
from research_core import retained_rebuild_input as input_module


class FileIdentityUnitTests(unittest.TestCase):
    @staticmethod
    def _entry(**changes):
        return SimpleNamespace(**{
            "st_dev": 3, "st_ino": 17, "st_size": 12,
            "st_mtime_ns": 200, "st_ctime_ns": 100, "st_birthtime_ns": 100,
            "st_mode": stat.S_IFREG | stat.S_IRUSR | stat.S_IWUSR, "st_nlink": 1,
            **changes,
        })

    def test_windows_readback_normalizes_path_and_descriptor_ctime(self):
        payload = b"copied range"
        path_entry = self._entry()
        descriptor_entry = self._entry(st_ctime_ns=300)
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.fstat = Mock(return_value=descriptor_entry)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "copied.part"
            path.write_bytes(payload)
            # Model the observed Windows stat representations while exercising
            # the real open/read/close path; do not change the process platform.
            with (patch.object(input_module, "os", windows_os),
                  patch.object(input_module, "_plain", return_value=path_entry)):
                expected = input_module._identity(path_entry)
                self.assertEqual(expected, [3, 17, 12, 200, 100, path_entry.st_mode, 1])
                self.assertEqual(input_module._identity(descriptor_entry), expected)
                self.assertEqual(input_module._read_chunk(
                    path, 0, len(payload), expected, protected=False), payload)
        self.assertEqual(windows_os.fstat.call_count, 2)

    def test_windows_readback_still_rejects_changed_canonical_identity(self):
        path_entry = self._entry()
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"
        windows_os.fstat = Mock()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "copied.part"
            path.write_bytes(b"copied range")
            with (patch.object(input_module, "os", windows_os),
                  patch.object(input_module, "_plain", return_value=path_entry)):
                expected = input_module._identity(path_entry)
                for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns",
                              "st_birthtime_ns", "st_mode", "st_nlink"):
                    with self.subTest(field=field):
                        windows_os.fstat.return_value = self._entry(
                            st_ctime_ns=300, **{field: getattr(path_entry, field) + 1})
                        with self.assertRaisesRegex(InputMaterializationError, "changed while opening"):
                            input_module._read_chunk(path, 0, 12, expected, protected=False)

    def test_windows_identity_rejects_missing_or_noninteger_birth_time(self):
        missing = self._entry()
        del missing.st_birthtime_ns
        with patch.object(input_module, "os", SimpleNamespace(name="nt")):
            for entry in (missing, *(self._entry(st_birthtime_ns=value)
                                    for value in (None, True, 100.0, "100"))):
                with self.subTest(birth=getattr(entry, "st_birthtime_ns", "missing")):
                    with self.assertRaisesRegex(InputMaterializationError, "integer birth timestamp"):
                        input_module._identity(entry)

    def test_posix_identity_preserves_ctime_and_existing_field_order(self):
        entry = self._entry(st_ctime_ns=300, st_birthtime_ns=None)
        with patch.object(input_module, "os", SimpleNamespace(name="posix")):
            self.assertEqual(input_module._identity(entry),
                [3, 17, 12, 200, 300, entry.st_mode, 1])


class InputCopyUnitTests(unittest.TestCase):
    def test_sql_row_copy_keeps_exact_values_and_row_cursor_in_one_transaction(self):
        with TemporaryDirectory() as directory, closing(sqlite3.connect(":memory:", isolation_level=None)) as output:
            source = Path(directory) / "input.sqlite3"
            with closing(sqlite3.connect(source)) as original:
                original.execute("CREATE TABLE science(id TEXT PRIMARY KEY, body TEXT, raw BLOB, n INTEGER)")
                original.execute("INSERT INTO science(rowid,id,body,raw,n) VALUES(?,?,?,?,?)",
                                 (-8, "first", "δ\x00🙂" * 8192, b"\x00\xff", None))
                original.execute("INSERT INTO science(rowid,id,body,raw,n) VALUES(?,?,?,?,?)",
                                 (7, "second", "", None, 2**62))
                original.commit()
            output.execute("ATTACH DATABASE ? AS retained_input", (source.as_uri() + "?mode=ro&immutable=1",))
            instance = object.__new__(InputMaterializer)
            instance.connection, instance._attached = output, True
            instance._objects = ({"type": "table", "name": "science", "table": "science",
                                  "sql": "CREATE TABLE science(id TEXT PRIMARY KEY, body TEXT, raw BLOB, n INTEGER)"},)
            cursor = dict(object=0, table=0, after=None, rows=0, row_bytes=0, largest_row_bytes=0)
            output.execute("BEGIN")
            instance._science_step(cursor, 32, 100, lambda: False)
            output.commit()
            saved = dict(cursor)
            output.execute("BEGIN")
            instance._science_step(cursor, 32, 100, lambda: False)
            self.assertEqual(cursor["rows"], 1)
            self.assertGreater(cursor["largest_row_bytes"], 32)
            output.rollback()
            self.assertEqual(output.execute("SELECT count(*) FROM science").fetchone()[0], 0)
            cursor = saved
            output.execute("BEGIN")
            instance._science_step(cursor, 32, 100, lambda: False)
            output.commit()
            self.assertEqual(cursor["after"], -8)
            output.execute("BEGIN")
            instance._science_step(cursor, 32, 100, lambda: False)
            output.commit()
            self.assertEqual(cursor["rows"], 2)
            self.assertEqual(tuple(output.execute("SELECT rowid,* FROM science ORDER BY rowid")),
                             tuple(output.execute("SELECT rowid,* FROM retained_input.science ORDER BY rowid")))

    def test_file_checkpoint_recovers_uncommitted_tail_and_final_rename(self):
        with TemporaryDirectory() as directory:
            instance = object.__new__(InputMaterializer)
            instance.target = Path(directory)
            cursor = dict(target_identity=None)
            relative = "cas/sha256/ab/" + "c" * 62
            instance._open_part(relative, cursor)
            identity = list(cursor["target_identity"])
            instance._write_chunk(relative, cursor, b"prefix", 0, final=False)
            # The file effect occurred, but the corresponding offset commit did
            # not. Reusing offset zero trims only that exact identified part.
            instance._write_chunk(relative, cursor, b"prefix", 0, final=False)
            instance._write_chunk(relative, cursor, b"tail", 6, final=True)
            self.assertEqual((instance.target / relative).read_bytes(), b"prefixtail")
            # Lost final database commit: final path is accepted only with the
            # same inode and exact expected tail, not as a caller-verified flag.
            instance._write_chunk(relative, {"target_identity": identity}, b"tail", 6, final=True)
            with self.assertRaises(InputMaterializationError):
                instance._write_chunk(relative, cursor, b"fail", 6, final=True)
            os.chmod(instance.target / relative, stat.S_IRUSR | stat.S_IWUSR)

    def test_unbound_nonempty_part_is_not_overwritten(self):
        with TemporaryDirectory() as directory:
            instance = object.__new__(InputMaterializer)
            instance.target = Path(directory)
            part = instance.target / "deletion_fence.json.retained-part"
            part.write_bytes(b"unowned")
            with self.assertRaises(InputMaterializationError):
                instance._open_part("deletion_fence.json", {"target_identity": None})
            self.assertEqual(part.read_bytes(), b"unowned")

    def test_final_read_only_part_finishes_rename_without_reopening_writable(self):
        with TemporaryDirectory() as directory:
            instance = object.__new__(InputMaterializer)
            instance.target = Path(directory)
            cursor = dict(target_identity=None)
            relative = "deletion_fence.json"
            instance._open_part(relative, cursor)
            instance._write_chunk(relative, cursor, b"prefixtail", 0, final=False)
            part = instance._part(relative)
            os.chmod(part, stat.S_IRUSR)
            instance._write_chunk(relative, cursor, b"tail", 6, final=True)
            self.assertFalse(part.exists())
            self.assertEqual((instance.target / relative).read_bytes(), b"prefixtail")
            os.chmod(instance.target / relative, stat.S_IRUSR | stat.S_IWUSR)


class WindowsFilePublicationUnitTests(unittest.TestCase):
    @contextmanager
    def windows_fixture(self):
        """Exercise real files; Linux models only Windows stat/API boundaries."""
        real_move = input_module._windows_move_write_through
        windows_os = SimpleNamespace(**vars(os))
        windows_os.name = "nt"

        def identity(entry):
            # The separate identity tests cover normalization. Linux has no
            # birth timestamp, so use a stable model value, never its ctime.
            birth = entry.st_birthtime_ns if os.name == "nt" else 0
            return [entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns,
                    birth, entry.st_mode, entry.st_nlink]

        def move(source, destination):
            if os.name == "nt":
                return real_move(source, destination)
            if os.path.lexists(destination):
                raise FileExistsError("fixture move cannot replace")
            os.rename(source, destination)

        with TemporaryDirectory() as directory:
            instance = input_module.ResumableFileTarget(Path(directory))
            with (patch.object(input_module, "os", windows_os),
                  patch.object(input_module, "_identity", side_effect=identity),
                  patch.object(input_module, "_windows_move_write_through", side_effect=move) as moves):
                try:
                    yield instance, windows_os, moves, move
                finally:
                    for path in instance.target.iterdir():
                        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)

    def test_windows_final_write_flushes_before_sealing_and_uses_write_through(self):
        with self.windows_fixture() as (instance, windows_os, moves, _):
            cursor = {}
            instance._open_part("payload", cursor)
            expected = list(cursor["target_identity"])
            events = []
            descriptor_reads = 0

            def fstat(descriptor):
                nonlocal descriptor_reads
                descriptor_reads += 1
                entry = os.fstat(descriptor)
                if descriptor_reads == 2:
                    # Windows may expose its final last-write time only after
                    # close; descriptor identity/extent still bind that file.
                    return SimpleNamespace(st_dev=entry.st_dev, st_ino=entry.st_ino,
                        st_size=entry.st_size, st_mtime_ns=entry.st_mtime_ns - 1,
                        st_birthtime_ns=getattr(entry, "st_birthtime_ns", 0),
                        st_mode=entry.st_mode, st_nlink=entry.st_nlink)
                return entry

            def fsync(descriptor):
                self.assertTrue(os.fstat(descriptor).st_mode & stat.S_IWUSR)
                events.append("data_fsync")
                return os.fsync(descriptor)

            def chmod(path, mode):
                events.append("protect")
                return os.chmod(path, mode)

            with (patch.object(windows_os, "fsync", side_effect=fsync),
                  patch.object(windows_os, "fstat", side_effect=fstat),
                  patch.object(windows_os, "chmod", side_effect=chmod),
                  patch.object(input_module, "_flush_file", side_effect=AssertionError("readonly fsync"))):
                instance._write_chunk("payload", cursor, b"prefixtail", 0, final=True)
            self.assertEqual(events, ["data_fsync", "protect"])
            self.assertEqual(moves.call_count, 1)
            final = instance.target / "payload"
            self.assertEqual(final.read_bytes(), b"prefixtail")
            self.assertEqual([final.stat().st_dev, final.stat().st_ino], expected)
            self.assertFalse(final.stat().st_mode & 0o222)
            self.assertFalse(instance._part("payload").exists())

    def test_windows_sealed_part_replay_never_reopens_writable(self):
        with self.windows_fixture() as (instance, windows_os, moves, _):
            cursor = {}
            instance._open_part("payload", cursor)
            instance._write_chunk("payload", cursor, b"prefixtail", 0, final=False)
            os.chmod(instance._part("payload"), stat.S_IRUSR)
            opens = []

            def open_file(path, flags, *args):
                opens.append(flags)
                return os.open(path, flags, *args)

            with (patch.object(windows_os, "open", side_effect=open_file),
                  patch.object(input_module, "_flush_file", side_effect=AssertionError("readonly fsync"))):
                instance._write_chunk("payload", cursor, b"tail", 6, final=True)
            self.assertTrue(opens)
            self.assertTrue(all(not flags & (os.O_WRONLY | os.O_RDWR) for flags in opens))
            self.assertEqual(moves.call_count, 1)
            self.assertEqual((instance.target / "payload").read_bytes(), b"prefixtail")

    def test_windows_ambiguous_move_recovers_each_publication_boundary(self):
        for published, move_number, after_effect in (
                (False, 1, False), (False, 1, True),
                (True, 1, False), (True, 1, True),
                (True, 2, False), (True, 2, True)):
            with self.subTest(published=published, move=move_number, after=after_effect):
                with self.windows_fixture() as (instance, _, moves, real_move):
                    cursor = {}
                    instance._open_part("payload", cursor)
                    instance._write_chunk("payload", cursor, b"prefix", 0, final=False)
                    if published:
                        instance._write_chunk("payload", cursor, b"tail", 6, final=True)
                    calls = 0

                    def interrupted(source, destination):
                        nonlocal calls
                        calls += 1
                        if calls == move_number and not after_effect:
                            raise OSError("fixture before move")
                        real_move(source, destination)
                        if calls == move_number and after_effect:
                            raise OSError("fixture after move")

                    moves.side_effect = interrupted
                    with self.assertRaises(OSError):
                        instance._write_chunk("payload", cursor, b"tail", 6, final=True)
                    locations = [path for path in (instance._part("payload"), instance.target / "payload")
                                 if path.exists()]
                    self.assertEqual(len(locations), 1)
                    retained = locations[0]
                    self.assertEqual(retained.read_bytes(), b"prefixtail")
                    self.assertEqual([retained.stat().st_dev, retained.stat().st_ino], cursor["target_identity"])
                    self.assertFalse(retained.stat().st_mode & 0o222)
                    moves.side_effect = real_move
                    instance._write_chunk("payload", cursor, b"tail", 6, final=True)
                    self.assertFalse(instance._part("payload").exists())
                    self.assertEqual((instance.target / "payload").read_bytes(), b"prefixtail")

    def test_windows_publication_rejects_collision_and_identity_substitution(self):
        with self.windows_fixture() as (instance, _, moves, _):
            cursor = {}
            instance._open_part("payload", cursor)
            instance._write_chunk("payload", cursor, b"prefixtail", 0, final=True)
            collision = instance._part("payload")
            collision.write_bytes(b"foreign")
            os.chmod(collision, stat.S_IRUSR)
            moves.reset_mock()
            with self.assertRaisesRegex(InputMaterializationError, "destination already exists"):
                instance._write_chunk("payload", cursor, b"tail", 6, final=True)
            self.assertEqual(moves.call_count, 0)
            self.assertEqual(collision.read_bytes(), b"foreign")
            self.assertEqual((instance.target / "payload").read_bytes(), b"prefixtail")
        with self.windows_fixture() as (instance, _, moves, _):
            cursor = {}
            instance._open_part("payload", cursor)
            instance._write_chunk("payload", cursor, b"prefixtail", 0, final=False)
            part = instance._part("payload")
            os.chmod(part, stat.S_IRUSR)
            publish = input_module._publish_read_only_part

            def substitute(source, destination, expected):
                os.rename(source, instance.target / "retained-original")
                source.write_bytes(b"prefixtail")
                os.chmod(source, stat.S_IRUSR)
                return publish(source, destination, expected)

            with patch.object(input_module, "_publish_read_only_part", side_effect=substitute):
                with self.assertRaisesRegex(InputMaterializationError, "authenticated identity"):
                    instance._write_chunk("payload", cursor, b"tail", 6, final=True)
            self.assertEqual(moves.call_count, 0)
            self.assertFalse((instance.target / "payload").exists())
            self.assertEqual((instance.target / "retained-original").read_bytes(), b"prefixtail")

    def test_windows_native_move_preserves_flags_and_numeric_failure(self):
        move = Mock(return_value=1)
        native_error = OSError(5, "fixture native failure")
        native_error.winerror = 5
        with (patch.object(input_module.ctypes, "WinDLL", create=True,
                           return_value=SimpleNamespace(MoveFileExW=move)) as library,
              patch.object(input_module.ctypes, "get_last_error", create=True, return_value=5),
              patch.object(input_module.ctypes, "WinError", create=True, return_value=native_error)):
            input_module._windows_move_write_through(Path("part"), Path("final"))
            library.assert_called_with("kernel32", use_last_error=True)
            move.assert_called_with("part", "final", 0x8)
            move.return_value = 0
            with self.assertRaises(OSError) as caught:
                input_module._windows_move_write_through(Path("part"), Path("final"))
            self.assertIs(caught.exception, native_error)
            self.assertEqual(caught.exception.winerror, 5)

    def test_posix_publication_preserves_flush_replace_directory_order(self):
        events = []
        posix_os = SimpleNamespace(**vars(os))
        posix_os.name = "posix"
        posix_os.replace = Mock(side_effect=lambda *_: events.append("replace"))
        with (patch.object(input_module, "os", posix_os),
              patch.object(input_module, "_flush_file", side_effect=lambda *_: events.append("flush")) as flush,
              patch.object(input_module.recovery, "_fsync_directory", side_effect=lambda *_: events.append("directory"))):
            input_module._publish_read_only_part(Path("part"), Path("final"), [])
            self.assertEqual(events, ["flush", "replace", "directory"])
            events.clear()
            flush.side_effect = OSError("fixture flush failure")
            with self.assertRaises(OSError):
                input_module._publish_read_only_part(Path("part"), Path("final"), [])
            self.assertEqual(events, [])


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the exact staging-admitted native library")
class NativeInputMaterializationTests(unittest.TestCase):
    def fixture(self):
        from test_workspace_recovery import WorkspaceRecoveryTests
        fixture = WorkspaceRecoveryTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        backup = fixture.create_backup("retained-input-unit")
        target = fixture.root / "retained-target"
        target.mkdir()
        from research_core.workspace_recovery import _remove_tree
        self.addCleanup(_remove_tree, target, owned_parent=fixture.root, ignore_errors=True)
        return fixture, backup, target

    def connect(self, target):
        from research_core import native_store, workspace_schema
        connection = workspace_schema._connect_workspace(target / "workspace.sqlite3")
        native_store.attach(connection)
        connection.execute("CREATE TABLE IF NOT EXISTS input_test_cursor(singleton INTEGER PRIMARY KEY, body TEXT)")
        connection.execute("INSERT OR IGNORE INTO input_test_cursor VALUES(1,'null')")
        return connection

    @staticmethod
    def cursor(connection):
        return json.loads(connection.execute("SELECT body FROM input_test_cursor WHERE singleton=1").fetchone()[0])

    def advance(self, instance, *, budget=16384, rollback=False, stop=False):
        connection = instance.connection
        cursor = self.cursor(connection)
        instance.prepare(cursor)
        connection.execute("BEGIN IMMEDIATE")
        try:
            result = instance.step(cursor, byte_budget=budget, row_budget=8, should_stop=lambda: stop)
            connection.execute("UPDATE input_test_cursor SET body=? WHERE singleton=1", (json.dumps(result.cursor),))
            connection.rollback() if rollback else connection.commit()
        except BaseException:
            connection.rollback()
            raise
        return result

    def test_complete_copy_reopens_checkpoint_without_rehashing_prior_bytes(self):
        from research_core.native_store_profile import scientific_schema_objects
        fixture, backup, target = self.fixture()
        connection = self.connect(target)
        instance = InputMaterializer(connection, backup_root=backup.path,
                                     manifest_sha256=backup.manifest.manifest_sha256, target_root=target)
        self.assertEqual(self.advance(instance, stop=True).cursor["verified_bytes"], 0)
        self.advance(instance)
        first = self.cursor(connection)
        self.assertGreater(first["offset"], 0)
        self.advance(instance, rollback=True)
        self.assertEqual(self.cursor(connection), first)
        instance.close()
        connection.close()
        connection = self.connect(target)
        try:
            instance = InputMaterializer(connection, backup_root=backup.path,
                                         manifest_sha256=backup.manifest.manifest_sha256, target_root=target)
            self.assertEqual(self.cursor(connection), first)
            for _ in range(10000):
                result = self.advance(instance)
                if result.done:
                    break
            else:
                self.fail("bounded fixture did not complete within its unit bound")
            instance.close()
            self.assertEqual(result.cursor["verified_bytes"], result.counters["input_bytes"])
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(tuple(connection.execute("PRAGMA foreign_key_check")), ())
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='owner_content_index_node'").fetchone())
            with closing(sqlite3.connect(backup.path.joinpath("workspace.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
                for item in scientific_schema_objects():
                    if item["type"] == "table":
                        table = '"' + item["name"].replace('"', '""') + '"'
                        self.assertEqual(tuple(tuple(row) for row in connection.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid")),
                                         tuple(source.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid")), item["name"])
            for record in backup.manifest.evidence_inventory:
                if record.sha256 in instance.restorable:
                    self.assertEqual(hashlib.sha256((target / record.logical_path).read_bytes()).hexdigest(), record.sha256)
                else:
                    self.assertFalse((target / record.logical_path).exists())
            self.assertEqual((target / "deletion_fence.json").read_bytes(), instance.fence)
        finally:
            connection.close()

    def test_resume_rejects_changed_source_custody_and_wrong_pin(self):
        _, backup, target = self.fixture()
        with closing(self.connect(target)) as connection:
            with self.assertRaises(InputMaterializationError):
                InputMaterializer(connection, backup_root=backup.path,
                                  manifest_sha256="0" * 64, target_root=target)
            instance = InputMaterializer(connection, backup_root=backup.path,
                                         manifest_sha256=backup.manifest.manifest_sha256, target_root=target)
            self.advance(instance)
            cursor = self.cursor(connection)
            changed = dict(cursor)
            changed["binding"] = {**cursor["binding"], "source_path": str(target)}
            with self.assertRaises(InputMaterializationError):
                instance.prepare(changed)
            changed = dict(cursor)
            changed["offset"] += 1
            with self.assertRaises(InputMaterializationError):
                instance.prepare(changed)
            instance.close()


if __name__ == "__main__":
    unittest.main()
