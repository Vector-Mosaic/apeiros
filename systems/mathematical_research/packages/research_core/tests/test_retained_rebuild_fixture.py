"""Focused fixture contract checks; execute through the RH staging owner."""
from __future__ import annotations

from pathlib import Path
import hashlib
import os
import tempfile
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import retained_rebuild_fixture as fixture
import retained_rebuild_fixture_qualify as consumer
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.owner_content_projection import project_root_owner_fields, project_delegated_owner_fields
from research_core.retained_rebuild_contract import COMPLETION_SCHEMA, RESULT_SCHEMA, request_digest, safe_failure
from test_retained_rebuild_job import request_fixture


class RetainedRebuildFixtureContractTests(unittest.TestCase):
    def test_prepared_software_binding_is_exact_and_not_full_corpus_authority(self):
        release, native = "a" * 40, "b" * 64
        record = {"schema": "wc.rh_staging_retained_rebuild_software.v1", "status": "prepared",
            "release_sha": release, "native_sha256": native, "full_corpus_admitted": False}
        fixture._check_software_record(record, release, native)
        for key, value in (("status", "preparing"), ("release_sha", "c" * 40),
                           ("native_sha256", "c" * 64), ("full_corpus_admitted", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                fixture._check_software_record({**record, key: value}, release, native)

    def test_literal_withdrawal_does_not_erase_retained_history(self):
        rows = fixture._search_cases(4, 5, 6)
        current = [(row["cut"], row["context_revisions"]) for row in rows
            if row["query"] == fixture.TOKEN and row["revision_scope"] == "current_at_cut"]
        retained = [(row["cut"], row["context_revisions"]) for row in rows
            if row["query"] == fixture.TOKEN and row["revision_scope"] == "retained_history"]
        self.assertEqual(current, [(3, []), (4, [1]), (5, []), (6, [3])])
        self.assertEqual(retained, [(3, []), (4, [1]), (5, [1]), (6, [1, 3])])

    def test_filesystem_binding_rejects_rehashed_or_unadmitted_capability(self):
        # Contract-only literal, not a filesystem result or provenance admission.
        body = {"schema": "rh.cas_directory_capability.v1", "backend": "linux_getdents64_seek_v1",
            "fs_type": 61267, "fsid_hex": "0" * 16, "kernel_release": "fixture-kernel",
            "source_sha256": "c" * 64, "fixture_version": 1, "result": "passed",
            "entries": 1024, "pages": 3, "reopen_checks": 2}
        value = {**body, "result_sha256": hashlib.sha256(canonical_json_bytes(body)).hexdigest()}
        digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        software = {"cas_verify_sha256": "c" * 64, "filesystem_capability_sha256": digest}
        fixture._check_capability_record(value, digest, software)
        for candidate, sha, admitted in (({**value, "entries": 1023}, digest, software),
                (value, "d" * 64, software), (value, digest, {**software, "cas_verify_sha256": "e" * 64})):
            with self.subTest(sha=sha), self.assertRaises(ValueError):
                fixture._check_capability_record(candidate, sha, admitted)

    def test_cli_requires_and_forwards_exact_filesystem_binding(self):
        path = Path("/fixed-job/filesystem-capability.json")
        arguments = ["--fixture-root", "/fixed-job/fixture", "--job-id", "a" * 32,
            "--release-sha", "b" * 40, "--native-sha256", "c" * 64,
            "--filesystem-capability-file", str(path), "--filesystem-capability-sha256", "d" * 64]
        with patch.object(fixture, "create_fixture", return_value={"request_sha256": "e" * 64}) as create, \
                patch.object(fixture, "_durable_json"), patch("builtins.print"):
            self.assertEqual(fixture.main(arguments), 0)
        self.assertEqual(create.call_args.kwargs["filesystem_capability_file"], path)
        self.assertEqual(create.call_args.kwargs["filesystem_capability_sha256"], "d" * 64)
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            fixture.main(arguments[:-4])

    def test_long_unicode_value_is_present_in_both_real_projection_variants(self):
        reference = {"kind": "context", "identity": fixture.CONTEXT, "revision": 1,
            "payload_sha256": "d" * 64}
        document = {"mission_id": fixture.MISSION, "purpose": fixture.TOKEN,
            "question": fixture.LONG_TEXT, "restricted_uses": ""}
        for projector in (project_root_owner_fields, project_delegated_owner_fields):
            fields = projector(reference, document)
            self.assertIn(fixture.TOKEN, fields["content"])
            self.assertIn("strasse", fields["content"].casefold())
            self.assertIn("σίσυφοσ", fields["content"].casefold())
            self.assertGreater(len(fields["content"].encode("utf-8")), 128 * 1024)
        # An empty value remains source data, not an assertion of an empty field.
        self.assertEqual(document["restricted_uses"], "")

    def test_durable_json_is_create_only(self):
        with tempfile.TemporaryDirectory(prefix="rh-fixture-contract-") as directory:
            path = Path(directory) / "request.json"
            fixture._durable_json(path, {"retained": True})
            with self.assertRaises(FileExistsError):
                fixture._durable_json(path, {"retained": False})
            self.assertEqual(loads_strict_json_object(path.read_bytes()), {"retained": True})
            # These are tiny contract-test documents, never rebuilt databases.
            path.chmod(0o600)

    @unittest.skipUnless(os.name == "posix", "closed staging fixture is POSIX-only")
    def test_empty_fixture_mount_is_exclusively_claimed(self):
        with tempfile.TemporaryDirectory(prefix="rh-fixture-contract-") as directory:
            root = Path(directory) / ("e" * 32) / "fixture"
            root.mkdir(parents=True, mode=0o700)
            fixture._claim_fixture_root(root, job_id="e" * 32, release_sha="a" * 40, native_sha256="b" * 64)
            marker = root / "fixture-creation.json"
            original = marker.read_bytes()
            with self.assertRaises(ValueError):
                fixture._claim_fixture_root(root, job_id="e" * 32, release_sha="a" * 40, native_sha256="b" * 64)
            self.assertEqual(marker.read_bytes(), original)
            marker.chmod(0o600)


class RetainedFixtureConsumerTests(unittest.TestCase):
    """Wrapper control/receipt guards; the retained lane owns the real oracle run."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rh-fixture-consumer-contract-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.request = request_fixture()
        self.attempt = "b" * 32
        self.database = root / "target-sentinel"
        self.database.write_bytes(b"not a database; unchanged control fixture")
        self.layout = SimpleNamespace(root=root, workspace=SimpleNamespace(database=self.database))
        self.completion = {"schema": COMPLETION_SCHEMA, "job_id": self.request["job_id"],
            "request_sha256": request_digest(self.request),
            "source_manifest_sha256": self.request["source"]["manifest_sha256"],
            "source_database_sha256": self.request["source"]["database_sha256"],
            "source_commit": 17, "target_commit": 18,
            "release_sha": self.request["software"]["release_sha"],
            "native_sha256": self.request["software"]["native_sha256"],
            "format_id": self.request["software"]["format_id"],
            "projection_digest": self.request["software"]["projection_digest"],
            "index_descriptor_sha256": "c" * 64, "index_root_digest": "d" * 64,
            "database_relative_path": "workspace/workspace.sqlite3"}
        self.completion_raw = canonical_json_bytes(self.completion)
        (root / "completion.json").write_bytes(self.completion_raw)

    def result(self, status="complete"):
        return {"schema": RESULT_SCHEMA, "job_id": self.request["job_id"], "attempt_id": self.attempt,
            "request_sha256": request_digest(self.request), "action": "qualify", "status": status,
            "checkpoint": {"owner": "verification", "sequence": 4, "phase": "qualified" if status == "complete" else "qualification",
                "completed_units": 8, "completed_bytes": None, "verified": True},
            "built": True, "sealed": True, "qualified": status == "complete",
            "completion_sha256": hashlib.sha256(self.completion_raw).hexdigest(),
            "qualification_sha256": "e" * 64 if status == "complete" else None,
            "diagnostics_complete": True,
            "failure": safe_failure(ValueError("private scientific failure")) if status == "failed" else None}

    def run_wrapper(self, result, *, oracle_error=None, stop_at=None, delivery_error=False, changed_record=False):
        recorded = {**result, "attempt_id": "f" * 32} if changed_record else result
        core_bytes = canonical_json_bytes(recorded)
        (self.layout.root / "result.json").write_bytes(core_bytes)
        original_target = self.database.read_bytes()
        observed = []
        seal_calls = 0

        def execute(action, _request, _root, attempt, *, stop):
            self.assertEqual((action, attempt), ("qualify", self.attempt))
            self.control = stop
            if stop_at == "handoff":
                stop.request()
            return result

        @contextmanager
        def held(_layout, _request, stop):
            self.assertIs(stop, self.control)
            yield

        def oracle(store, value, *, check):
            observed.append("oracle")
            self.assertIs(store, opened)
            if stop_at == "oracle":
                self.control.request()
            check()
            if oracle_error is not None:
                raise oracle_error

        def verify_seal(_layout):
            nonlocal seal_calls
            seal_calls += 1
            if seal_calls == 2 and stop_at == "final_seal":
                self.control.request()

        opened = object()
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "_admit_fixture", return_value=({"literal": True}, "a" * 64)), \
                patch.object(consumer, "execute", execute), \
                patch.object(consumer, "held_attempt", held), \
                patch.object(consumer, "verify_sealed", side_effect=verify_seal) as seal, \
                patch.object(consumer.WorkspaceStore, "open_sealed_read_only", return_value=opened) as opening, \
                patch.object(consumer.fixture, "verify_rebuilt_fixture", oracle):
            if delivery_error:
                with patch.object(consumer, "atomic_snapshot", side_effect=OSError("private delivery failure")):
                    returned, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
            else:
                returned, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
        self.assertEqual((self.layout.root / "result.json").read_bytes(), core_bytes)
        self.assertEqual(self.database.read_bytes(), original_target)
        self.assertEqual(returned, result)
        return tool, delivered, opening, seal, observed

    def test_independent_failure_stop_and_tool_success_remain_distinct(self):
        for status in ("failed", "stopped", "complete"):
            with self.subTest(status=status):
                # Separate exact attempt evidence; never replace an earlier one.
                self.attempt = {"failed": "b", "stopped": "c", "complete": "d"}[status] * 32
                tool, delivered, opening, seal, observed = self.run_wrapper(self.result(status))
                self.assertTrue(delivered)
                self.assertEqual(tool["status"], "complete" if status == "complete" else "not_run")
                self.assertIsNone(tool["failure"])
                if status == "complete":
                    opening.assert_called_once_with(self.layout.workspace,
                        expected_project_id=self.request["source"]["project_id"])
                    self.assertEqual(seal.call_count, 2)
                    self.assertEqual(observed, ["oracle"])
                    self.assertEqual(tool["phase"], "complete")
                else:
                    opening.assert_not_called()
                    self.assertEqual(observed, [])
                retained = self.layout.root / "fixture-tool-attempts" / (self.attempt + ".json")
                self.assertEqual(loads_strict_json_object(retained.read_bytes()), tool)
        self.assertEqual(len(list((self.layout.root / "fixture-tool-attempts").iterdir())), 3)

    def test_consumer_failure_stop_mismatch_and_delivery_never_promote_core_result(self):
        scenarios = (("handoff", None, False, False, "stopped"),
                     ("oracle", None, False, False, "stopped"),
                     ("final_seal", None, False, False, "stopped"),
                     (None, AssertionError("private oracle mismatch"), False, False, "failed"),
                     (None, None, False, True, "failed"),
                     (None, None, True, False, "complete"))
        for ordinal, (stop, error, delivery, mismatch, expected) in enumerate(scenarios):
            self.attempt = str(ordinal + 1) * 32
            with self.subTest(ordinal=ordinal):
                tool, delivered, opening, _, observed = self.run_wrapper(self.result(), oracle_error=error,
                    stop_at=stop, delivery_error=delivery, changed_record=mismatch)
                self.assertEqual(tool["status"], expected)
                self.assertEqual(delivered, not delivery)
                self.assertNotIn("private", canonical_json_bytes(tool).decode())
                if stop == "handoff" or mismatch:
                    opening.assert_not_called()
                    self.assertFalse(observed)
                if error is not None:
                    self.assertEqual(tool["failure"]["category"], "operation_error")

    def test_exact_attempt_and_retained_request_are_required(self):
        result = self.result()
        for candidate in ({**result, "attempt_id": "f" * 32},
                          {**result, "request_sha256": "f" * 64}, {**result, "action": "build"}):
            with self.assertRaises(ValueError):
                consumer._qualified(candidate, self.request, self.attempt)
        self.run_wrapper(result)
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "execute") as execute:
            with self.assertRaisesRegex(ValueError, "already retained"):
                consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
            execute.assert_not_called()
        with patch.object(consumer, "read_request", return_value=self.request), \
                patch.object(consumer, "_read_record") as read:
            with self.assertRaisesRegex(ValueError, "fixed retained job"):
                consumer._admit_job(Path("request"), self.layout.root, self.attempt)
            read.assert_not_called()
        job = self.layout.root / self.request["job_id"]
        request = {**self.request, "source": {**self.request["source"], "backup_root": str(job / "fixture/source")}}
        marker = {"schema": "research_core.retained_rebuild_fixture_creation.v1", "job_id": request["job_id"],
            "release_sha": request["software"]["release_sha"], "native_sha256": request["software"]["native_sha256"],
            "purpose": "fixed lifecycle rehearsal only", "automatic_cleanup": False}
        oracle = {"schema": fixture.ORACLE_SCHEMA, "job_id": request["job_id"], "source_cut": 17,
            "mission_id": fixture.MISSION, "context_id": fixture.CONTEXT}
        for key, invalid in (("job_id", "f" * 32), ("source_cut", 18), ("context_id", "context.foreign")):
            with self.subTest(key=key), \
                    patch.object(consumer, "_read_record", side_effect=[(marker, "b" * 64),
                        ({**oracle, key: invalid}, "c" * 64)]), \
                    patch.object(consumer.fixture, "_prepared_source", return_value={}), \
                    patch.object(consumer.fixture, "_admitted_filesystem"), \
                    patch.object(consumer.JobLayout, "open") as opening:
                with self.assertRaisesRegex(ValueError, "oracle differs"):
                    consumer._admit_fixture(request, SimpleNamespace(root=job / "state"))
                opening.assert_not_called()

    def test_failed_retained_success_delivery_cannot_publish_latest_complete(self):
        publish = consumer.atomic_snapshot
        def failure(path, value):
            if path.parent.name == "fixture-tool-attempts" and value["status"] == "complete":
                raise OSError("retained terminal publication unavailable")
            publish(path, value)
        with patch.object(consumer, "atomic_snapshot", failure):
            tool, delivered, _, _, _ = self.run_wrapper(self.result())
        self.assertEqual(tool["status"], "complete")  # In-memory oracle outcome only.
        self.assertFalse(delivered)
        latest = loads_strict_json_object((self.layout.root / "fixture-tool-result.json").read_bytes())
        self.assertNotEqual(latest["status"], "complete")

    def test_frozen_oracle_failure_is_retained_before_native_execution(self):
        with patch.object(consumer, "_admit_job", return_value=(self.request, self.layout)), \
                patch.object(consumer, "_admit_fixture", side_effect=ValueError("private changed oracle")), \
                patch.object(consumer, "execute") as execute:
            result, tool, delivered = consumer.qualify_fixture(Path("request"), self.layout.root, self.attempt)
        self.assertIsNone(result)
        self.assertTrue(delivered)
        self.assertEqual((tool["status"], tool["phase"]), ("failed", "independent_qualification"))
        self.assertIsNone(tool["oracle_sha256"])
        self.assertNotIn("private", canonical_json_bytes(tool).decode())
        execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
