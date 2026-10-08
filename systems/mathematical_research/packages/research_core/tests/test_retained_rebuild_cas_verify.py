"""Focused independent CAS coverage fixtures; execute only in the RH test lane."""

from __future__ import annotations

import errno
import hashlib
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core.evidence_store import BlobRecord, DeletionDirective, EvidenceTombstone, cas_relative_path
from research_core.json_support import canonical_json_bytes
from research_core import retained_rebuild_cas_verify as cas
from research_core import retained_rebuild_contract as contract
from research_core.workspace_recovery import _deletion_fence_payload


def capability(**changes):
    body = {"schema": "rh.cas_directory_capability.v1", "backend": "linux_getdents64_seek_v1",
            "fs_type": 123, "fsid_hex": "00" * 8,
            "kernel_release": os.uname().release if hasattr(os, "uname") else "fixture-kernel",
            "source_sha256": hashlib.sha256(Path(cas.__file__).read_bytes()).hexdigest(),
            "fixture_version": 1, "result": "passed", "entries": 1024,
            "pages": 100, "reopen_checks": 99}
    body.update(changes)
    body["result_sha256"] = hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    return body


def fixture_hash(db, state, chunk, final):
    """Fixture-only durable transcript oracle, not production SHA qualification.

    Production uses native portable SHA192. Its actual ABI/resume tests belong
    to that owner; this callback makes byte-cursor/rollback bugs observable.
    """
    db.execute("CREATE TABLE IF NOT EXISTS fixture_hash(id INTEGER PRIMARY KEY,body BLOB NOT NULL)")
    if state is None:
        cursor = db.execute("INSERT INTO fixture_hash(body) VALUES(?)", (chunk,))
        identity = cursor.lastrowid
        body = chunk
    else:
        identity = int.from_bytes(state[:8], "big")
        body = bytes(db.execute("SELECT body FROM fixture_hash WHERE id=?", (identity,)).fetchone()[0]) + chunk
        db.execute("UPDATE fixture_hash SET body=? WHERE id=?", (body, identity))
    return identity.to_bytes(8, "big") + bytes(184), hashlib.sha256(body).digest() if final else None


class CanonicalFenceTests(unittest.TestCase):
    def test_stream_matches_canonical_recovery_fence_including_long_strings(self):
        directive = DeletionDirective("d", "a" * 64, '\0\n"\\ß😀' * 3000,
                                      ("b" * 64, "c" * 64), (("e😀", 2 ** 100),))
        tombstone = EvidenceTombstone("t", "e😀", 2 ** 100, "d", "d" * 64)
        source = {"automatic_byte_deletion": False, "canonical_effect": "none",
                  "deletion_directives": (directive,), "effect": "retrieval_fence_only",
                  "tombstones": (tombstone,)}
        stack, chunks = [{"path": []}], []
        while stack:
            chunks.append(cas._json_chunk(source, stack, 128))
            self.assertLessEqual(len(chunks[-1]), 128)
            self.assertTrue(chunks[-1])
        self.assertEqual(b"".join(chunks), canonical_json_bytes(_deletion_fence_payload((directive,), (tombstone,))))

    def test_capability_requires_closed_artifact_and_exact_byte_binding(self):
        value = capability()
        sha = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        cas.validate_filesystem_capability(value, sha)
        for wrong in ({**value, "extra": True}, {**value, "entries": True}, {**value, "result": "failed"}):
            with self.assertRaises(cas.CasVerificationError):
                cas.validate_filesystem_capability(wrong, sha)
        with self.assertRaises(cas.CasVerificationError):
            cas.validate_filesystem_capability(value, "f" * 64)


@unittest.skipUnless(sys.platform == "linux", "production Linux directory capability")
class CasCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.parent = Path(self.temp.name)
        self.root = self.parent / "target"
        self.root.mkdir()
        self.db_path = self.parent / "verifier.sqlite3"
        self.records, self.directives, self.tombstones = [], [], []
        # Semantic fixtures do not manufacture a production FS admission. The
        # separate fixed callable below qualifies real transport/cookie behavior.
        self.check_patch = patch.object(cas._LinuxDirectoryPages, "check", return_value=None)
        self.check_patch.start()

    def tearDown(self):
        self.check_patch.stop()
        for directory, subdirs, files in os.walk(self.parent):
            os.chmod(directory, 0o700)
            for name in files:
                path = Path(directory) / name
                if not path.is_symlink():
                    os.chmod(path, 0o600)
        self.temp.cleanup()

    def blob(self, body=b"content", *, expected=True):
        digest = hashlib.sha256(body).hexdigest()
        relative = cas_relative_path(digest)
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        if expected:
            self.records.append(BlobRecord(digest, len(body), "application/octet-stream", None, relative))
        return path

    def seal(self, *, fence_suffix=b""):
        (self.root / "deletion_fence.json").write_bytes(canonical_json_bytes(
            _deletion_fence_payload(self.directives, self.tombstones)) + fence_suffix)
        for directory, _, files in os.walk(self.root):
            for name in files:
                if not (Path(directory) / name).is_symlink():
                    os.chmod(Path(directory) / name, 0o400)
            os.chmod(directory, 0o500)

    def verifier(self, db, **changes):
        cap = capability()
        binding = {"request_sha256": "1" * 64, "completion_sha256": "2" * 64,
                   "manifest_sha256": "3" * 64, "target_root_identity": "target-identity",
                   "filesystem_capability": cap,
                   "filesystem_capability_sha256": hashlib.sha256(canonical_json_bytes(cap)).hexdigest()}
        binding.update(changes)
        manifest = SimpleNamespace(manifest_sha256="3" * 64,
                                   evidence_inventory=tuple(sorted(self.records, key=lambda x: x.sha256)),
                                   deletion_directives=tuple(self.directives), tombstones=tuple(self.tombstones))
        return cas.CasCoverageVerifier(db, binding=binding, manifest=manifest,
                                      target_root=self.root, hash_step=fixture_hash)

    def run_complete(self):
        for _ in range(1500):
            # Reopen the actual retained verifier for every single bounded unit.
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("BEGIN")
                verifier = self.verifier(db)
                verifier.initialize()
                progress = verifier.step({"max_units": 1, "max_bytes": 8192})
                self.assertLessEqual(progress["step_bytes"], 8192)
                if progress["complete_cas"]:
                    return progress
        self.fail("fixture did not complete in its bound")

    def test_reopens_every_checkpoint_and_hashes_large_and_empty_objects(self):
        self.blob(b"abcdef" * 6000)
        self.blob(b"")
        self.seal()
        # Existing mode-only protection needs no filesystem-proof fallback.
        with patch.object(cas.os, "fstatvfs", side_effect=AssertionError("unexpected proof")):
            progress = self.run_complete()
        self.assertEqual(progress["hashed_files"], 2)
        self.assertEqual(progress["hashed_bytes"], 36000)
        self.assertTrue(progress["namespace_complete"])

        other = CasCoverageTests()
        other.setUp()
        try:
            path = other.blob(b"abcdef" * 6000)
            other.blob(b"")
            other.seal()
            objects = [other.root, *other.root.rglob("*")]
            expected = set()
            for item in objects:
                os.chmod(item, 0o700 if item.is_dir() else 0o600)
                info = item.stat()
                expected.add((info.st_dev, info.st_ino))
            seen = set()

            def readonly_fd(fd):
                info = os.fstat(fd)
                seen.add((info.st_dev, info.st_ino))
                return SimpleNamespace(f_flag=os.ST_RDONLY)

            # This models only the kernel descriptor reply, not an actual RO
            # mount. Real files, no-follow opens, hashing and cold checkpoints
            # remain exercised. The retained evaluator supplies mount evidence.
            with patch.object(cas.os, "fstatvfs", side_effect=readonly_fd):
                mounted = other.run_complete()
                self.assertEqual(mounted["hashed_bytes"], 36000)
                self.assertEqual(mounted["hashed_files"], 2)
                self.assertTrue(expected <= seen)
                # Effective RO never substitutes for plain type, single-link
                # or no-follow custody, even after successful verification.
                with closing(sqlite3.connect(other.db_path)) as db, db:
                    verifier = other.verifier(db)
                    with self.assertRaises(cas.CasVerificationError):
                        with verifier._open("cas", directory=False):
                            self.fail("directory admitted as file")
                    alias = other.parent / "alias"
                    os.link(path, alias)
                    with self.assertRaises(cas.CasVerificationError):
                        with verifier._open(path.relative_to(other.root).as_posix(), directory=False):
                            self.fail("hardlink admitted")
                    alias.unlink()
                    path.unlink()
                    outside = other.parent / "outside"
                    outside.write_bytes(b"abcdef" * 6000)
                    path.symlink_to(outside)
                    with self.assertRaises(cas.CasVerificationError):
                        with verifier._open(path.relative_to(other.root).as_posix(), directory=False):
                            self.fail("symlink admitted")
        finally:
            other.tearDown()

    def test_missing_expected_extra_and_blocked_objects_fail(self):
        for mode in ("missing", "extra", "blocked"):
            with self.subTest(mode=mode):
                # Distinct method instances avoid accidental mutable test reuse.
                other = CasCoverageTests()
                other.setUp()
                try:
                    path = other.blob()
                    if mode == "missing":
                        path.unlink()
                    elif mode == "extra":
                        other.blob(b"unexpected", expected=False)
                    else:
                        other.directives.append(DeletionDirective("d", "a" * 64, "fence", (other.records[0].sha256,)))
                    other.seal()
                    with self.assertRaises(cas.CasVerificationError):
                        other.run_complete()
                finally:
                    other.tearDown()

    def test_corrupt_same_length_bytes_fail(self):
        path = self.blob(b"abcdef")
        path.write_bytes(b"abcdeg")
        self.seal()
        with self.assertRaisesRegex(cas.CasVerificationError, "content hash"):
            self.run_complete()

    def test_noncanonical_fence_suffix_fails(self):
        self.blob()
        self.seal(fence_suffix=b"\n")
        with self.assertRaisesRegex(cas.CasVerificationError, "fence"):
            self.run_complete()

    def test_hardlinked_file_rejected(self):
        path = self.blob()
        os.link(path, self.parent / "alias")
        self.seal()
        with self.assertRaisesRegex(cas.CasVerificationError, "custody"):
            self.run_complete()

    def test_symlink_rejected(self):
        path = self.blob()
        raw = path.read_bytes()
        path.unlink()
        other = self.parent / "outside"
        other.write_bytes(raw)
        path.symlink_to(other)
        self.seal()
        with self.assertRaises(cas.CasVerificationError):
            self.run_complete()

    def test_mutable_file_rejected(self):
        path = self.blob()
        self.seal()
        os.chmod(path, 0o600)
        with self.assertRaisesRegex(cas.CasVerificationError, "custody"):
            self.run_complete()

    def test_empty_absent_cas_allowed(self):
        self.seal()
        self.assertEqual(self.run_complete()["hashed_files"], 0)

    def test_stop_and_outer_rollback_reuse_exact_durable_cursor(self):
        self.blob(b"x" * 40000)
        self.seal()
        db = sqlite3.connect(self.db_path)
        try:
            db.execute("BEGIN")
            verifier = self.verifier(db)
            verifier.initialize()
            db.rollback()
            db.execute("BEGIN")
            verifier.initialize()
            db.commit()
            for _ in range(30):
                db.execute("BEGIN")
                p = verifier.step({"max_units": 1, "max_bytes": 8192})
                db.commit()
                if p["hashed_bytes"]:
                    break
            before = verifier.progress()
            db.execute("BEGIN")
            stopped = verifier.step({"stop_requested": lambda: True})
            self.assertEqual(stopped["hashed_bytes"], before["hashed_bytes"])
            verifier.step({"max_units": 1, "max_bytes": 8192})
            db.rollback()
            self.assertEqual(verifier.progress(), before)
            db.execute("BEGIN")
            with self.assertRaisesRegex(cas.CasVerificationError, "incompatible"):
                self.verifier(db, completion_sha256="4" * 64).initialize()
            db.rollback()
        finally:
            db.close()
        self.assertTrue(self.run_complete()["complete_cas"])

    def test_resumed_initialize_rejects_changed_root(self):
        self.seal()
        os.chmod(self.root, 0o700)
        fence = self.root / "deletion_fence.json"
        os.chmod(fence, 0o600)
        # A real writable temporary directory is not protected merely because
        # the verifier opens it O_RDONLY. Rejection occurs before CAS state DDL.
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("BEGIN")
            with self.assertRaises(cas.CasReadOnlyCustodyError) as failed:
                self.verifier(db).initialize()
            failure = contract.safe_failure(failed.exception)
            contract._failure(failure)
            self.assertEqual(failure["causes"][0]["reason"], "target_not_readonly")
            self.assertEqual(failure["causes"][0]["operation"], "cas_custody")
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])

        readonly = SimpleNamespace(f_flag=os.ST_RDONLY)
        with patch.object(cas.os, "fstatvfs", return_value=readonly):
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("BEGIN")
                self.verifier(db).initialize()
                before = db.execute("SELECT state FROM rcv_state").fetchone()[0]
        # Each fresh open must supply its own current proof. Missing/error/RW
        # replies cannot reuse a former mount claim or advance the checkpoint.
        cases = (
            ("fstatvfs", {"return_value": SimpleNamespace(f_flag=0)}),
            ("fstatvfs", {"new": None}),
            ("ST_RDONLY", {"new": None}),
            ("fstatvfs", {"side_effect": OSError(errno.EIO, "private fixture detail", str(fence))}),
        )
        for attribute, options in cases:
            with self.subTest(attribute=attribute, options=tuple(options)):
                with patch.object(cas.os, attribute, **options):
                    with closing(sqlite3.connect(self.db_path)) as db, db:
                        db.execute("BEGIN")
                        with self.assertRaises(cas.CasReadOnlyCustodyError) as failed:
                            self.verifier(db).initialize()
                        failure = contract.safe_failure(failed.exception)
                        contract._failure(failure)
                        self.assertEqual(failure["causes"][0]["reason"], "target_not_readonly")
                        self.assertEqual(failure["causes"][0]["operation"], "cas_custody")
                        if "side_effect" in options:
                            self.assertEqual(failure["causes"][1]["errno"], errno.EIO)
                        self.assertNotIn("private fixture detail", str(failure))
                        self.assertNotIn(str(fence), str(failure))
                        self.assertEqual(db.execute("SELECT state FROM rcv_state").fetchone()[0], before)

        root_identity = (self.root.stat().st_dev, self.root.stat().st_ino)

        def root_only_readonly(fd):
            info = os.fstat(fd)
            return SimpleNamespace(f_flag=os.ST_RDONLY if (info.st_dev, info.st_ino) == root_identity else 0)

        with patch.object(cas.os, "fstatvfs", side_effect=root_only_readonly):
            with closing(sqlite3.connect(self.db_path)) as db, db:
                # Models a nested RW object: the root proof is not sufficient.
                with self.assertRaises(cas.CasReadOnlyCustodyError):
                    with self.verifier(db)._open("deletion_fence.json", directory=False):
                        self.fail("descendant borrowed root protection")
        with patch.object(cas.os, "fstatvfs", return_value=readonly):
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("BEGIN")
                self.verifier(db).initialize()
                self.assertEqual(db.execute("SELECT state FROM rcv_state").fetchone()[0], before)
        (self.root / "unexpected").touch()
        with patch.object(cas.os, "fstatvfs", return_value=readonly):
            with closing(sqlite3.connect(self.db_path)) as db, db:
                db.execute("BEGIN")
                with self.assertRaisesRegex(cas.CasVerificationError, "root changed"):
                    self.verifier(db).initialize()


@unittest.skipUnless(sys.platform == "linux", "actual staging filesystem fixture")
class FilesystemCapabilityTests(unittest.TestCase):
    def test_fixed_empty_directory_fixture_and_closed_result(self):
        with tempfile.TemporaryDirectory() as directory:
            try:
                source = hashlib.sha256(Path(cas.__file__).read_bytes()).hexdigest()
                result = cas.qualify_directory_continuation(directory, source_sha256=source)
                cas.validate_filesystem_capability(result, hashlib.sha256(canonical_json_bytes(result)).hexdigest())
                self.assertGreater(result["reopen_checks"], 100)
                self.assertEqual(result["entries"], 1024)
                with self.assertRaisesRegex(cas.CasVerificationError, "empty"):
                    cas.qualify_directory_continuation(directory, source_sha256=source)
            finally:
                for root, _, _ in os.walk(directory):
                    os.chmod(root, 0o700)


if __name__ == "__main__":
    unittest.main()
