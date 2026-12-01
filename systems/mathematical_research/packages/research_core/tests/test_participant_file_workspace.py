import builtins
import concurrent.futures
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from research_core import participant_file_workspace as workspace


def read_bytes(root, paths):
    with workspace.seal_workspace_files(root, paths) as sealed:
        return [(name, path.read_bytes()) for name, path, _, _ in sealed]


def publish_bytes(root, destination, files):
    manifest = [(name, len(data), hashlib.sha256(data).hexdigest(),
                 lambda stream, data=data: stream.write(data)) for name, data in files]
    workspace.publish_workspace_files(root, destination, manifest)


class ParticipantFileWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / "author"
        self.recipient = self.base / "reader"
        self.source.mkdir()
        self.recipient.mkdir()

    def test_ordered_binary_empty_nested_files_and_idempotent_private_receive(self):
        (self.source / "math").mkdir()
        (self.source / "math" / "last").write_bytes(b"")
        (self.source / "raw").write_bytes(bytes(range(256)))
        paths = ["raw", "math/last"]
        files = read_bytes(self.source, paths)
        self.assertEqual(files, [("raw", bytes(range(256))), ("math/last", b"")])
        (self.recipient / "tools").mkdir()
        publish_bytes(self.recipient, "tools/version", files)
        dest = self.recipient / "tools/version"
        first = (dest / "raw").stat()
        self.assertEqual(read_bytes(dest, paths), files)
        self.assertEqual(first.st_mode & 0o777, 0o600)
        publish_bytes(self.recipient, "tools/version", files[::-1])
        self.assertEqual(first.st_ino, (dest / "raw").stat().st_ino)
        publish_bytes(self.recipient, "empty", [])
        publish_bytes(self.recipient, "empty", [])
        self.assertEqual(list((self.recipient / "empty").iterdir()), [])

    def test_streamed_source_is_stable_and_bounded_through_capture_and_receive(self):
        content = bytes(range(256)) * 200
        original = self.source / "source.bin"
        original.write_bytes(content)
        read_sizes = []
        def open_pinned(path, *args, **kwargs):
            handle = builtins.open(path, *args, **kwargs)
            if not str(path).startswith("/proc/self/fd/"):
                return handle
            class CheckedReader:
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    handle.close()
                def read(inner, size):
                    self.assertGreater(size, 0)
                    self.assertLessEqual(size, 4096)
                    chunk = handle.read(size)
                    read_sizes.append(len(chunk))
                    return chunk
            return CheckedReader()
        with mock.patch.object(workspace, "_CHUNK", 4096), mock.patch.object(workspace, "open", open_pinned, create=True):
            with workspace.seal_workspace_files(self.source, ["source.bin"]) as files:
                name, sealed, length, digest = files[0]
                self.assertEqual(sealed.stat().st_mode & 0o777, 0o400)
                self.assertEqual((length, digest), (len(content), hashlib.sha256(content).hexdigest()))
                original.write_bytes(b"later version")
                def copy_to(stream):
                    with sealed.open("rb") as f:
                        while chunk := f.read(7000):
                            self.assertEqual(stream.write(chunk), len(chunk))
                workspace.publish_workspace_files(self.recipient, "received", [(name, length, digest, copy_to)])
        self.assertFalse(sealed.exists())
        self.assertGreater(read_sizes.count(4096), 1)
        self.assertEqual((self.recipient / "received/source.bin").read_bytes(), content)

    def test_bad_capture_or_missing_source_reports_the_file_and_leaves_destination_absent(self):
        with self.assertRaises(FileNotFoundError) as error:
            read_bytes(self.source, ["missing/directory/input"])
        self.assertEqual(error.exception.filename, "missing/directory/input")
        with self.assertRaisesRegex(ValueError, "second.bin"):
            workspace.publish_workspace_files(self.recipient, "result", [
                ("first", 0, hashlib.sha256(b"").hexdigest(), lambda s: None),
                ("second.bin", 3, hashlib.sha256(b"abc").hexdigest(), lambda s: s.write(b"acb"))])
        self.assertEqual(list(self.recipient.iterdir()), [])

    def test_invalid_protected_or_colliding_paths_have_no_effect(self):
        for path in ("/tmp/external", "", "a//b", "./a", "a/b/..", "a/", "../a",
                     "a\\b", "x\ny", ".git/config", ".codex", "x/.agents/job"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    read_bytes(self.source, [path])
                with self.assertRaises(ValueError):
                    publish_bytes(self.recipient, path, [("x", b"")])
                with self.assertRaises(ValueError):
                    publish_bytes(self.recipient, "result", [(path, b"")])
        for names in (["a", "a"], ["a", "a/x"], ["a/x", "a"]):
            with self.assertRaises(ValueError):
                publish_bytes(self.recipient, "result", [(n, b"") for n in names])
        self.assertEqual(list(self.recipient.iterdir()), [])

    def test_refuse_links_devices_and_unsafe_ancestors(self):
        external = self.base / "elsewhere"
        external.mkdir()
        (external / "private").write_bytes(b"outside")
        (self.source / "linked").symlink_to(external, target_is_directory=True)
        (self.source / "file").symlink_to(external / "private")
        os.link(external / "private", self.source / "hard")
        os.mkfifo(self.source / "pipe")
        for p in ("linked/private", "file", "hard", "pipe", "linked"):
            with self.subTest(path=p), self.assertRaises((ValueError, OSError)):
                read_bytes(self.source, [p])
        with self.assertRaises(OSError):
            read_bytes(self.source / "linked", ["private"])
        (self.recipient / "linked").symlink_to(external, target_is_directory=True)
        for dest in ("linked", "linked/received", "absent/received"):
            with self.subTest(dest=dest), self.assertRaises((ValueError, OSError)):
                publish_bytes(self.recipient, dest, [("private", b"replaced")])
        self.assertEqual(list(external.iterdir()), [external / "private"])
        self.assertEqual((external / "private").read_bytes(), b"outside")

    def test_existing_directory_must_have_exactly_the_expected_contents(self):
        dest = self.recipient / "result"
        dest.mkdir()
        with self.assertRaises((ValueError, OSError)):
            publish_bytes(self.recipient, "result", [("a", b"x")])
        (dest / "a").write_bytes(b"y")
        with self.assertRaises(ValueError):
            publish_bytes(self.recipient, "result", [("a", b"x")])
        self.assertEqual((dest / "a").read_bytes(), b"y")
        (dest / "a").write_bytes(b"x")
        (dest / "extra").mkdir()
        with self.assertRaises(ValueError):
            publish_bytes(self.recipient, "result", [("a", b"x")])
        (dest / "extra").rmdir()
        os.link(dest / "a", self.base / "external-alias")
        with self.assertRaises(ValueError):
            publish_bytes(self.recipient, "result", [("a", b"x")])

    def test_two_writers_publish_only_a_complete_tree_and_do_not_overwrite(self):
        rendezvous = threading.Barrier(3)
        publish_now = threading.Event()
        real_rename = workspace._rename_new
        def rename_when_ready(*args):
            rendezvous.wait(timeout=5)
            if not publish_now.wait(timeout=5):
                raise AssertionError("missing publication signal")
            real_rename(*args)
        def submit(data):
            try:
                publish_bytes(self.recipient, "result", [("x", data), ("y/z", data)])
                return "published"
            except ValueError:
                return "conflicted"
        with mock.patch.object(workspace, "_rename_new", rename_when_ready), concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(submit, d) for d in (b"first", b"second")]
            try:
                rendezvous.wait(timeout=5)
                self.assertFalse((self.recipient / "result").exists())
            finally:
                publish_now.set()
            self.assertCountEqual([f.result() for f in futures], ["published", "conflicted"])
        self.assertEqual(list(self.recipient.iterdir()), [self.recipient / "result"])
        self.assertEqual((self.recipient / "result/x").read_bytes(), (self.recipient / "result/y/z").read_bytes())

    def test_failed_publication_preserves_existing_files_and_removes_temporary_data(self):
        with mock.patch.object(workspace, "_rename_new", side_effect=OSError("injected filesystem failure")):
            with self.assertRaisesRegex(OSError, "injected filesystem failure"):
                publish_bytes(self.recipient, "result", [("one/two", b"contents")])
        self.assertEqual(list(self.recipient.iterdir()), [])

    def test_failure_cleanup_preserves_unrelated_concurrent_writes(self):
        def fail_after_external_write(parent, temporary, dest):
            (self.recipient / temporary / "one" / "new-work").write_bytes(b"unrelated")
            raise OSError("injected filesystem failure")
        with mock.patch.object(workspace, "_rename_new", side_effect=fail_after_external_write):
            with self.assertRaisesRegex(OSError, "injected filesystem failure"):
                publish_bytes(self.recipient, "result", [("one/two", b"ours")])
        self.assertFalse((self.recipient / "result").exists())
        pending = next(self.recipient.iterdir())
        self.assertFalse((pending / "one/two").exists())
        self.assertEqual((pending / "one/new-work").read_bytes(), b"unrelated")

    @unittest.skipUnless(Path("/sys/fs/cgroup/cgroup.controllers").exists(), "requires Linux cgroup2")
    def test_separate_mount_rejected_even_when_the_named_file_exists(self):
        with self.assertRaisesRegex(ValueError, "crosses the participant workspace mount"):
            read_bytes("/sys", ["fs/cgroup/cgroup.controllers"])


if __name__ == "__main__":
    unittest.main()
