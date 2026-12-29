"""Check the custody boundary independently of the installed writer test."""
import ctypes
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from research_core import mission_inventory_restart as restart
from research_core import native_store, release_native_runtime


@unittest.skipUnless(sys.platform == "linux", "the private bridge uses Linux directory descriptors")
class RestartInventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.run = self.root / "runtime"
        self.run.mkdir(mode=0o700)
        self.file = self.run / restart._NAME
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.handle = Mock()
        self.handle.rhx_copy_ordinary_slots.side_effect = self.copy
        self.handle.rhx_adopt_ordinary_slots.side_effect = self.adopt
        self.accepted = []
        self.bits = os.urandom(524928)
        self.engine = "a" * 64
        self.census = "b" * 64
        fake = patch.object(release_native_runtime, "_read_release", side_effect=self.release)
        fake.start()
        self.addCleanup(fake.stop)

    def release(self, root):
        return (("library", self.engine), object.__new__(native_store.InstalledPostingSegmentUpgrade),
                ("inventory", self.census))

    def new(self, project="p", mission="m", handle=True):
        return restart.RestartInventory(self.handle if handle else None, self.workspace, project,
                                        mission, self.run, self.root / "release")

    def copy(self, buf, length):
        self.assertEqual(length, len(self.bits))
        ctypes.memmove(buf, self.bits, length)
        return 1

    def adopt(self, buf, length):
        self.accepted.append(ctypes.string_at(buf, length))
        return 1

    def publish(self):
        first = self.new()
        self.assertFalse(first.restore())
        self.assertTrue(first.save())
        self.assertFalse(first.save())
        self.assertFalse(first.restore())
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)

    def test_across_clean_exits(self):
        self.publish()
        second = self.new()
        self.assertTrue(second.restore())
        self.assertEqual(self.accepted, [self.bits])
        self.assertFalse(second.restore())
        self.bits = os.urandom(len(self.bits))
        self.assertTrue(second.save())
        self.assertTrue(self.new().restore())
        self.assertEqual(self.accepted[-1], self.bits)
        self.assertEqual(list(self.run.iterdir()), [self.file])

    def test_binding(self):
        self.publish()
        self.assertFalse(self.new("old").restore())
        self.assertFalse(self.new(mission="elsewhere").restore())
        self.assertFalse(self.new(handle=False).restore())
        self.engine = "e" * 64
        self.assertFalse(self.new().restore())
        self.engine = "a" * 64
        self.census = "d" * 64
        self.assertFalse(self.new().restore())
        self.census = "b" * 64
        self.workspace.rename(self.root / "original")
        self.workspace.mkdir()
        self.assertFalse(self.new().restore())
        self.assertFalse(self.accepted)

    def test_damaged_incomplete_or_trailing_image(self):
        self.publish()
        full = self.file.read_bytes()
        for data in (full[1:], full[:-1], full + b"!", b"", full[:100] + bytes(len(full) - 100)):
            self.file.write_bytes(data)
            self.assertFalse(self.new().restore())
        self.assertFalse(self.accepted)

    def test_unsafe_custody_and_failed_write(self):
        self.publish()
        full = self.file.read_bytes()
        self.file.chmod(0o640)
        self.assertFalse(self.new().restore())
        self.file.chmod(0o600)
        self.run.chmod(0o750)
        self.assertFalse(self.new().restore())
        self.run.chmod(0o700)
        for make in (os.link, os.symlink):
            original = self.run / "outside"
            self.file.rename(original)
            make(original, self.file)
            session = self.new()
            self.assertFalse(session.restore())
            self.assertFalse(session.save())
            self.assertEqual(original.read_bytes(), full)
            self.file.unlink()
            original.rename(self.file)
        self.assertFalse(self.accepted)
        second = self.new()
        self.assertTrue(second.restore())
        self.bits = bytes(len(self.bits))
        with patch.object(os, "replace", side_effect=OSError):
            self.assertFalse(second.save())
        self.assertEqual(list(self.run.iterdir()), [self.file])
        self.assertEqual(self.file.read_bytes(), full)

    def test_unsupported_hooks_and_child_cannot_restore_or_publish(self):
        self.publish()
        task = self.new()
        with patch.object(os, "getpid", return_value=task._pid + 1):
            self.assertFalse(task.restore())
        self.assertTrue(task.restore())
        with patch.object(os, "getpid", return_value=task._pid + 1):
            self.assertFalse(task.save())
        self.handle = object()
        old = self.new()
        self.assertFalse(old.restore())
        self.assertFalse(old.save())
