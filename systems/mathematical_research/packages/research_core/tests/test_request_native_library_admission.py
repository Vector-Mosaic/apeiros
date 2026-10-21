"""Request-local sealed-library admission; staging only, no extension loading.

Real files and fork establish identity/hash/custody isolation. The read spy counts
actual file bytes; it does not replace authentication with a successful mock.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import native_store as native
from research_core.release_native_runtime import release_native_environment


@unittest.skipUnless(sys.platform == "linux" and hasattr(os, "fork"), "Linux staging sealed-file owner")
class RequestNativeLibraryAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-request-admission-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.body = b"actual sealed admission bytes\n" * 100
        self.path = self.root / "native-fixture.so"
        self.path.write_bytes(self.body)
        self.path.chmod(0o444)
        self.binding = (str(self.path), hashlib.sha256(self.body).hexdigest())

    @contextmanager
    def count_library_reads(self):
        original = os.read
        total = [0]
        def counted(descriptor, size):
            raw = original(descriptor, size)
            entry = os.fstat(descriptor)
            if entry.st_dev == self.path.stat().st_dev and entry.st_ino == self.path.stat().st_ino:
                total[0] += len(raw)
            return raw
        with mock.patch.object(native.os, "read", side_effect=counted):
            yield total

    def test_only_same_request_reuses_bytes_and_every_borrow_reopens_sealed_file(self):
        with self.count_library_reads() as count:
            original_open = os.open
            with mock.patch.object(native.os, "open", wraps=original_open) as opened:
                with native._request_native_library_admission():
                    self.assertEqual(native.admitted_library(binding=self.binding), (self.path, self.binding[1]))
                    native.admitted_library(binding=self.binding)
                    self.assertEqual(count[0], len(self.body))
                    self.assertEqual(opened.call_count, 2)
                with native._request_native_library_admission():
                    native.admitted_library(binding=self.binding)
                self.assertEqual(count[0], 2 * len(self.body))
                native.admitted_library(binding=self.binding)
                native.admitted_library(binding=self.binding)
                self.assertEqual(count[0], 4 * len(self.body))

    def test_warm_admission_rejects_changed_binding_custody_and_replaced_bytes(self):
        with native._request_native_library_admission():
            native.admitted_library(binding=self.binding)
            with self.assertRaisesRegex(ValueError, "digest differs"):
                native.admitted_library(binding=(str(self.path), "0" * 64))
            # A warm receipt cannot waive the sealed-file check.
            self.path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "sealed"):
                native.admitted_library(binding=self.binding)
            self.path.chmod(0o444)
            native.admitted_library(binding=self.binding)
            alias = self.root / "second-link.so"
            os.link(self.path, alias)
            with self.assertRaisesRegex(ValueError, "single-link"):
                native.admitted_library(binding=self.binding)
            alias.unlink()
            replacement = self.root / "replacement.so"
            replacement.write_bytes(b"x" * len(self.body))
            replacement.chmod(0o444)
            os.replace(replacement, self.path)
            with self.assertRaisesRegex(ValueError, "digest differs"):
                native.admitted_library(binding=self.binding)
            # Rejection must not turn the bad bytes into a reusable receipt.
            with self.assertRaisesRegex(ValueError, "digest differs"):
                native.admitted_library(binding=self.binding)

    def test_real_fork_never_reuses_inherited_request_byte_admission(self):
        with native._request_native_library_admission(), self.count_library_reads() as count:
            native.admitted_library(binding=self.binding)
            self.assertEqual(count[0], len(self.body))
            read_fd, write_fd = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(read_fd)
                try:
                    before = count[0]
                    native.admitted_library(binding=self.binding)
                    raw = json.dumps({"bytes": count[0] - before}).encode()
                    os.write(write_fd, raw)
                    os._exit(0)
                except BaseException:
                    os._exit(1)
            os.close(write_fd)
            reaped = False
            try:
                self.assertTrue(select.select([read_fd], [], [], 10)[0], "fork admission timed out")
                raw = os.read(read_fd, 4096)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    waited, status = os.waitpid(pid, os.WNOHANG)
                    if waited:
                        reaped = True
                        self.assertTrue(os.WIFEXITED(status))
                        self.assertEqual(os.WEXITSTATUS(status), 0)
                        break
                    time.sleep(0.01)
                self.assertTrue(reaped, "admission child was not collected")
                self.assertEqual(json.loads(raw), {"bytes": len(self.body)})
                self.assertEqual(count[0], len(self.body), "child changes leaked into parent")
                native.admitted_library(binding=self.binding)
                self.assertEqual(count[0], len(self.body))
            finally:
                os.close(read_fd)
                if not reaped:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(pid, 0)

    def test_dispatch_scope_is_fresh_and_resets_after_body_or_admission_failure(self):
        names = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256",
                 "RH_NATIVE_INDEX_READER_ADMISSION", "RH_NATIVE_INDEX_READER_ADMISSION_SHA256",
                 "RH_NATIVE_INDEX_WRITER_ADMISSION", "RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256")
        environment = {key: value for key, value in os.environ.items() if key not in names}
        environment.update(zip(names[:2], self.binding))
        with mock.patch.dict(os.environ, environment, clear=True), self.count_library_reads() as count:
            with self.assertRaisesRegex(RuntimeError, "fixture body failure"):
                with release_native_environment(self.root):
                    native.admitted_library()
                    native.admitted_library()
                    self.assertEqual(count[0], len(self.body))
                    raise RuntimeError("fixture body failure")
            self.assertIsNone(native._REQUEST_LIBRARY_ADMISSION.get())
            with release_native_environment(self.root):
                native.admitted_library()
            self.assertEqual(count[0], 2 * len(self.body))
            os.environ["RH_NATIVE_INDEX_SHA256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "digest differs"):
                with release_native_environment(self.root):
                    self.fail("failed byte admission entered dispatch")
            self.assertIsNone(native._REQUEST_LIBRARY_ADMISSION.get())
            os.environ["RH_NATIVE_INDEX_SHA256"] = self.binding[1]
            with release_native_environment(self.root):
                native.admitted_library()
            self.assertEqual(count[0], 4 * len(self.body))


if __name__ == "__main__":
    unittest.main()
