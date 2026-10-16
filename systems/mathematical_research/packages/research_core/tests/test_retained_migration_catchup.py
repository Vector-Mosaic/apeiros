"""Small real sealed seed + serial BackupSet catch-up; RH staging only.

Only root issuer custody is substituted, as in the seed/writer fixture. Source
backup inspection, table/rowid copying, CAS, native cuts, rollback and reopening
are genuine owners. Fixture limits are not a full-corpus runtime admission.
"""
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import asdict
import hashlib
import os
import signal
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from research_core import retained_migration_catchup as catchup
from research_core import retained_migration_delta as delta_owner
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from research_core.retained_rebuild_job import StopControl
from research_core.workspace_paths import WorkspacePaths
from test_retained_migration_seed import RetainedMigrationSeedTests as _SeedFixture
from test_retained_staging_derivative import REPO_ROOT


class RetainedMigrationCatchupTests(_SeedFixture):
    """Select the intended methods explicitly, not inherited fixture suites."""

    def _sealed_record(self, name, value):
        path = self.case_root / name
        raw = canonical_json_bytes(value)
        path.write_bytes(raw)
        path.chmod(0o444)
        self.addCleanup(path.chmod, 0o600)
        return path, hashlib.sha256(raw).hexdigest()

    def _catchup_prepared(self):
        paths = self._prepared()
        serial_root = self.case_root / "serial" / "research-staging" / "workspaces" / self.fixture.mission_id
        serial_root.parent.mkdir(parents=True)
        self.prepare(arm="serial", target_root=serial_root, state_root=self.case_root / "serial-state")
        serial = store_module.WorkspaceStore.open(WorkspacePaths.from_root(serial_root))
        self.catchup_source_store = serial
        metadata = serial.read_metadata()
        lease = serial.claim_writer(owner="catchup-source", creation_basis="genuine finite serial source tail",
            expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        for number in range(2):
            prior = serial.read_context_revision(self.context_id)
            serial.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                context_id=self.context_id,
                payload={"mission_id": self.fixture.mission_id, "purpose": "catchup replacement " + str(number)},
                expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                lease=lease, command_id="catchup.source." + str(number), actor="catchup-source",
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        metadata = serial.read_metadata()
        serial.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        backup = recovery.create_bound_backup(store=serial, cas=EvidenceCAS(serial.paths),
            backup_id="catchup-source", authority_repo_root=REPO_ROOT,
            closure_id=self.fixture.closure.closure_id)
        _verified, inspection = recovery.inspect_portable_backup_set(backup.path,
            expected_manifest_sha256=backup.manifest.manifest_sha256)
        inspection_path, inspection_sha = self._sealed_record("source-inspection.json", asdict(inspection))
        self.catchup_source_paths = WorkspacePaths.from_root(backup.path)
        entry = self.catchup_source_paths.database.stat()
        source_path, source_sha = self._sealed_record("source-binding.json", {
            "schema": "rh.retained_catchup_source.v1", "status": "admitted", "source_root": str(backup.path),
            "source_manifest_sha256": backup.manifest.manifest_sha256,
            "source_database_sha256": backup.manifest.sqlite_sha256,
            "source_database_identity": [entry.st_dev, entry.st_ino],
            "inspection_receipt_path": str(inspection_path), "inspection_receipt_sha256": inspection_sha,
            "project_id": self.fixture.project_id, "mission_id": self.fixture.mission_id})
        with self._candidate(paths):
            normalized = self._normalize()
            common = dict(source_binding_path=source_path, source_binding_sha256=source_sha,
                target_root=paths.root, seed_result_sha256=catchup._sha(normalized), mission_id=self.fixture.mission_id)
            limits = dict(journal_bytes=16 * 1024 * 1024, journal_items=10000, affected_owners=1000,
                source_bytes=16 * 1024 * 1024, projection_bytes=16 * 1024 * 1024,
                source_fields=10000, scope_actions=10000)
            copy_limits = dict(rows=2, bytes=4 * 1024 * 1024, cas_bytes=4096, disk_reserve_bytes=1)
            first = catchup.preflight(**common, state_root=self.case_root / "preflight", attempt_id=uuid.uuid4().hex,
                limits=limits, copy_limits=copy_limits, max_units=1)
            self.assertEqual(first["status"], "stopped")
            inspected = catchup.preflight(**common, state_root=self.case_root / "preflight", attempt_id=uuid.uuid4().hex,
                limits=limits, copy_limits=copy_limits)
            self.assertEqual(inspected["status"], "complete")
            self.assertEqual(inspected["cuts"], 2)
            preflight_path, preflight_sha = self._sealed_record("preflight-admitted.json", inspected)
        self.catchup_inspected = inspected
        self.catchup_arguments = dict(**common, state_root=self.case_root / "catchup",
            preflight_path=preflight_path, preflight_sha256=preflight_sha)
        self.catchup_backup = backup
        return paths, backup

    def _run_catchup(self, *, through_native_cut=None, admitted_start=None, continuation=False, **extra):
        attempt = uuid.uuid4().hex
        database = WorkspacePaths.from_root(self.catchup_arguments["target_root"]).database
        with closing(sqlite3.connect(database)) as connection:
            exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (catchup.TABLE,)).fetchone()
            if exists:
                cursor = loads_strict_json_bytes(connection.execute(
                    f"SELECT cursor_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()[0].encode())
                start = {"kind": "cursor", "sha256": catchup._sha(cursor)}
                saved_binding = loads_strict_json_bytes(connection.execute(
                    f"SELECT binding_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()[0].encode())
                execution = catchup.execution_record(connection)
            else:
                start = {"kind": "seed", "sha256": self.catchup_arguments["seed_result_sha256"]}
        if admitted_start is not None:
            start = admitted_start
        record = {
            "schema": catchup.ADMISSION, "status": "qualified",
            "preflight_sha256": self.catchup_arguments["preflight_sha256"],
            "binding_sha256": self.catchup_inspected["binding_sha256"], "attempt_id": attempt,
            "start": start, "through_native_cut": (self.catchup_inspected["binding"]["source_interval"]["source_cut"]
                if through_native_cut is None else through_native_cut),
            "executor_native_sha256": os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"],
            "executor_qualification_sha256": os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"],
            "unit_qualification_sha256": "a" * 64, "stop_resume_verified": True,
            "unit_seconds_ceiling": 3600}
        if continuation:
            previous = saved_binding if execution is None else execution["segments"][-1]
            record["continuation"] = ({"operation_binding_sha256": catchup._sha(saved_binding),
                "previous_executor_native_sha256": previous["executor_native_sha256"],
                "previous_executor_qualification_sha256": previous["executor_qualification_sha256"],
                "previous_execution_sha256": None if execution is None else catchup._sha(execution),
                "writer_admission_sha256": os.environ["RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256"]}
                if continuation is True else continuation)
        admission_path, admission_sha = self._sealed_record("unit-admission-" + attempt + ".json", record)
        return catchup.run(**self.catchup_arguments, attempt_id=attempt,
            admission_path=admission_path, admission_sha256=admission_sha, **extra)

    @contextmanager
    def _previous_candidate(self, paths):
        # Actual preserved previous shared library, never a relabeled same file.
        names = ("LIBRARY", "SHA256", "QUALIFICATION_SHA256")
        if not all(os.environ.get("RH_NATIVE_INDEX_PREVIOUS_TEST_" + name) for name in names):
            self.skipTest("requires explicit preserved previous native library and qualification")
        self.assertNotEqual(os.environ["RH_NATIVE_INDEX_PREVIOUS_TEST_SHA256"],
                            os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"])
        environment = {"RH_NATIVE_INDEX_WRITER_TEST_" + name: os.environ["RH_NATIVE_INDEX_PREVIOUS_TEST_" + name]
                       for name in names}
        with patch.dict(os.environ, environment), self._candidate(paths):
            yield

    def _caught_up_replaced(self):
        paths, backup = self._catchup_prepared()
        base = self.request["source"]["project_commit"]
        with self._previous_candidate(paths):
            prefix = self._run_catchup(through_native_cut=base + 1)
        self.assertEqual(prefix["native_cut"], base + 1)
        with self._candidate(paths):
            report = self._run_catchup(continuation=True)
        self.assertEqual(report["status"], "complete")
        with closing(sqlite3.connect(paths.database)) as connection:
            binding = loads_strict_json_bytes(connection.execute(
                f"SELECT binding_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()[0].encode())
        return paths, backup, binding, report["result"]

    def test_qualified_executor_replacement_is_atomic_fenced_and_portable(self):
        paths, _backup = self._catchup_prepared()
        base = self.request["source"]["project_commit"]
        with self._previous_candidate(paths):
            first = self._run_catchup(through_native_cut=base + 1)
        with closing(sqlite3.connect(paths.database)) as connection:
            original_row = connection.execute(f"SELECT * FROM {catchup.TABLE}").fetchone()
            origin_manifest = connection.execute("SELECT manifest,next_page FROM rhx_index_meta").fetchone()
            self.assertEqual(catchup.control_ddl(connection), catchup.DDL)
        with self._candidate(paths):
            with self.assertRaisesRegex(recovery.RecoveryError, "explicit exact-cursor"):
                self._run_catchup()
            stopped = StopControl()
            actual = catchup.CatchupJob._save
            def stop_after_real_unit_and_layout(job):
                actual(job)
                self.assertEqual(catchup.control_ddl(job.connection), catchup.EXECUTION_DDL)
                os.kill(os.getpid(), signal.SIGTERM)
                stopped.check()
            with patch.object(catchup.CatchupJob, "_save", stop_after_real_unit_and_layout):
                rolled_back = self._run_catchup(continuation=True, stop=stopped)
            self.assertEqual(rolled_back["status"], "stopped")
            self.assertEqual(rolled_back["cursor_sha256"], first["cursor_sha256"])
            self.assertIsNone(rolled_back["execution_sha256"])
            with closing(sqlite3.connect(paths.database)) as connection:
                self.assertEqual(catchup.control_ddl(connection), catchup.DDL)
                self.assertEqual(connection.execute(f"SELECT * FROM {catchup.TABLE}").fetchone(), original_row)
                self.assertEqual(connection.execute("SELECT manifest,next_page FROM rhx_index_meta").fetchone(), origin_manifest)
            # A no-work admitted resume must not claim a new executor.
            no_work = self._run_catchup(continuation=True, through_native_cut=base + 1)
            self.assertEqual(no_work["cursor_sha256"], first["cursor_sha256"])
            self.assertIsNone(no_work["execution_sha256"])
            observations = []
            actual_readback = catchup.CatchupJob.readback
            def record_readback(job, status, **kwargs):
                observation = getattr(job, "unit_progress", None)
                if observation is not None:
                    observations.append(dict(observation))
                return actual_readback(job, status, **kwargs)
            # No elapsed sampling interval: phase/dispatch transitions must
            # still reach the actual progress files before native work starts.
            with patch.object(catchup, "time", SimpleNamespace(monotonic=lambda: 0)), patch.object(
                    catchup.CatchupJob, "readback", record_readback):
                advanced = self._run_catchup(continuation=True, max_units=1)
            points = {item["point"] for item in observations}
            self.assertTrue({"source_derivation", "before_native_control", "before_native_finalize"} <= points)
            self.assertEqual(advanced["native_cut"], base + 2)
            self.assertIsNotNone(advanced["execution_sha256"])
            with closing(sqlite3.connect(paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                execution = catchup.execution_record(connection)
                self.assertEqual(len(execution["segments"]), 1)
                # Exact legacy DDL owner fails closed after a committed handoff.
                with patch.object(catchup, "control_ddl", return_value=catchup.DDL):
                    with self.assertRaisesRegex(recovery.RecoveryError, "physical schema"):
                        catchup._target_schema(connection, started=True)
                saved_binding = loads_strict_json_bytes(connection.execute(
                    f"SELECT binding_json FROM {catchup.TABLE}").fetchone()[0].encode())
            stale = deepcopy(execution["segments"][0]["first_admission"]["continuation"])
            with self.assertRaisesRegex(recovery.RecoveryError, "stale|another runtime"):
                self._run_catchup(continuation=stale)
            complete = self._run_catchup(continuation=True)
            result = complete["result"]
            self.assertEqual(len(result["execution"]["segments"]), 1)
            self.assertEqual(result["executor_native_sha256"], os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"])
            self.assertEqual(saved_binding["executor_native_sha256"], os.environ["RH_NATIVE_INDEX_PREVIOUS_TEST_SHA256"])
            self.assertEqual(result["binding_sha256"], first["binding_sha256"])
            self.assertEqual(self._run_catchup(continuation=True)["result"], result)
            catchup.validate_completed_receipt(saved_binding, result, seed_result=saved_binding["seed_result"])
            for below_start in (True, False):
                changed = deepcopy(result)
                segment = changed["execution"]["segments"][0]
                segment["first_admission"]["through_native_cut"] = segment["start"]["native_cut"] - int(below_start)
                segment["first_admission_sha256"] = catchup._sha(segment["first_admission"])
                segment["last_admission_sha256"] = segment["first_admission_sha256"]
                with self.assertRaises(recovery.RecoveryError):
                    catchup.validate_completed_receipt(saved_binding, changed, seed_result=saved_binding["seed_result"])
            for damage in (
                lambda v: v["execution"]["segments"][0]["start"].update(native_cut=base),
                lambda v: v["execution"]["segments"][0].update(previous_sha256="0" * 64),
                lambda v: v["execution"]["segments"][0]["writer_admission"]["target"].update(database_identity=[0, 0]),
                lambda v: v.update(executor_native_sha256=saved_binding["executor_native_sha256"]),
            ):
                changed = deepcopy(result); damage(changed)
                with self.assertRaises(recovery.RecoveryError):
                    catchup.validate_completed_receipt(saved_binding, changed, seed_result=saved_binding["seed_result"])
            with closing(self._open_native(paths)[0]) as connection:
                bridge = catchup.native.bridge_for(connection)
                self.assertEqual(self._matches(bridge, result["descriptor"], base, "strasse"),
                                 [(self.context_id, self.source_context["revision"])])
                self.assertTrue(self._matches(bridge, result["descriptor"], base + 2, "replacement"))
            with closing(sqlite3.connect(paths.database)) as connection:
                self.assertEqual(tuple(connection.execute(f"SELECT binding_json,binding_sha256 FROM {catchup.TABLE}").fetchone()), original_row[1:3])
        # A different qualified library opening an already complete operation
        # does not become its final producer without doing any committed work.
        with self._previous_candidate(paths):
            terminal = self._run_catchup(continuation=True)
        self.assertEqual(terminal["result"], result)
        self.assertEqual(terminal["execution_sha256"], complete["execution_sha256"])


    def _caught_up(self):
        paths, backup = self._catchup_prepared()
        with self._candidate(paths):
            report = self._run_catchup()
        self.assertEqual(report["status"], "complete")
        with closing(sqlite3.connect(paths.database)) as connection:
            binding_json = connection.execute(f"SELECT binding_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()[0]
        return paths, backup, loads_strict_json_bytes(binding_json.encode()), report["result"]

    def test_copy_resume_native_rollback_and_exact_endpoint_preservation(self):
        paths, backup = self._catchup_prepared()
        with self._candidate(paths):
            first = self._run_catchup(max_units=3)
            self.assertEqual(first["status"], "stopped")
            self.assertGreater(first["units"], 0)
            next_copy = self._run_catchup(max_units=1)
            self.assertEqual(first["native_cut"], next_copy["native_cut"])
            self.assertNotEqual(first["cursor_sha256"], next_copy["cursor_sha256"])
            # The whole durable cursor matters even before native work starts.
            for start in (
                {"kind": "seed", "sha256": self.catchup_arguments["seed_result_sha256"]},
                {"kind": "cursor", "sha256": first["cursor_sha256"]},
                {"kind": "cursor", "sha256": "0" * 64},
            ):
                with self.assertRaisesRegex(recovery.RecoveryError, "exact durable start cursor"):
                    self._run_catchup(admitted_start=start)
            with closing(sqlite3.connect(paths.database)) as connection:
                unchanged = loads_strict_json_bytes(connection.execute(
                    f"SELECT cursor_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()[0].encode())
                immutable_before = connection.execute(
                    f"SELECT binding_json,binding_sha256 FROM {catchup.TABLE} WHERE singleton=1").fetchone()
            self.assertEqual(catchup._sha(unchanged), next_copy["cursor_sha256"])
            # A real signal does not relabel an unrelated demonstrated failure.
            unrelated_stop = StopControl()
            def fail_with_concurrent_signal(_job):
                os.kill(os.getpid(), signal.SIGTERM)
                raise RuntimeError("fixture independent failure concurrent with stop")
            with patch.object(catchup.CatchupJob, "_scientific", fail_with_concurrent_signal), self.assertRaisesRegex(RuntimeError, "independent failure"):
                self._run_catchup(stop=unrelated_stop)
            failure = loads_strict_json_bytes((self.catchup_arguments["state_root"] / "result.json").read_bytes())
            self.assertEqual(failure["status"], "failed")
            self.assertEqual(failure["units"], next_copy["units"])
            stopped = StopControl()
            actual = delta_owner.apply_cut
            applied = []
            def stop_after_actual_finalize(*args, **kwargs):
                descriptor = actual(*args, **kwargs)
                applied.append(descriptor)
                # Deliver to this isolated fixture process under the actual
                # installed owner handler, never to an external/production job.
                os.kill(os.getpid(), signal.SIGTERM)
                stopped.check()
            with patch.object(delta_owner, "apply_cut", side_effect=stop_after_actual_finalize):
                interrupted = self._run_catchup(stop=stopped)
            self.assertEqual(len(applied), 1)
            self.assertEqual(interrupted["status"], "stopped")
            self.assertEqual(interrupted["native_cut"], self.request["source"]["project_commit"])
            base = self.request["source"]["project_commit"]
            with patch.object(delta_owner, "apply_cut", wraps=actual) as native_calls:
                prefix = self._run_catchup(through_native_cut=base + 1)
            self.assertEqual(prefix["status"], "stopped")
            self.assertEqual(prefix["stop_reason"], "native_prefix")
            self.assertEqual(prefix["phase"], "native")
            self.assertEqual(prefix["native_cut"], base + 1)
            self.assertEqual(native_calls.call_count, 1)
            self.assertNotEqual(prefix["admission_sha256"], interrupted["admission_sha256"])
            with patch.object(delta_owner, "apply_cut", wraps=actual) as native_calls:
                at_frontier = self._run_catchup(through_native_cut=base + 1)
            self.assertEqual(at_frontier["cursor_sha256"], prefix["cursor_sha256"])
            self.assertEqual(at_frontier["stop_reason"], "native_prefix")
            self.assertEqual(native_calls.call_count, 0)
            with self.assertRaisesRegex(recovery.RecoveryError, "exact durable start cursor"):
                self._run_catchup(admitted_start={"kind": "cursor", "sha256": interrupted["cursor_sha256"]})
            complete = self._run_catchup()
            self.assertEqual(complete["status"], "complete")
            self.assertEqual(complete["native_cut"], base + 2)
            self.assertEqual(complete["through_native_cut"], base + 2)
            with closing(sqlite3.connect(paths.database)) as connection:
                immutable_after = connection.execute(
                    f"SELECT binding_json,binding_sha256 FROM {catchup.TABLE} WHERE singleton=1").fetchone()
            self.assertEqual(immutable_before, immutable_after)
            self.assertEqual(complete["binding_sha256"], first["binding_sha256"])
            self.assertNotEqual(complete["admission_sha256"], prefix["admission_sha256"])
            self.assertEqual(self._run_catchup()["result"], complete["result"])
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
                store_module.WorkspaceStore.open(paths)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = catchup.native.bridge_for(connection)
                result = complete["result"]
                base = self.request["source"]["project_commit"]
                self.assertEqual(self._matches(bridge, result["descriptor"], base, "strasse"),
                                 [(self.context_id, self.source_context["revision"])])
                self.assertEqual(self._matches(bridge, result["descriptor"], base + 2, "strasse"), [])
                self.assertTrue(self._matches(bridge, result["descriptor"], base + 2, "replacement"))
                self.assertTrue(self._matches(bridge, result["descriptor"], base + 2, "strasse", "retained_history"))
        # Complete exact scientific coverage, including rowids and mutable
        # lifecycle/head tables; only physical root custody differs.
        with closing(sqlite3.connect(paths.database)) as target, closing(
                schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as source:
            for table in catchup._tables():
                quoted = catchup._quote(table)
                expected = [tuple(row) for row in source.execute(f"SELECT rowid,* FROM {quoted} ORDER BY rowid")]
                actual = [tuple(row) for row in target.execute(f"SELECT rowid,* FROM {quoted} ORDER BY rowid")]
                if table == "workspace_metadata":
                    columns = ["rowid", *catchup._columns(source, table)]
                    at = columns.index("root_identity")
                    expected = [row[:at] + (paths.root_identity,) + row[at + 1:] for row in expected]
                self.assertEqual(actual, expected, table)
        for record in recovery._restorable_inventory(backup.manifest.evidence_inventory, backup.manifest.deletion_directives):
            self.assertEqual((paths.root / record.logical_path).read_bytes(), (backup.path / record.logical_path).read_bytes())

    def test_closed_completed_receipt_rejects_seed_target_and_coverage_drift(self):
        _paths, _backup, binding, result = self._caught_up()
        catchup.validate_completed_receipt(binding, result, seed_result=binding["seed_result"])
        import copy
        for mutate in (
            lambda value: value.update(undeclared=True),
            lambda value: value["source_interval"].update(base_cut=0),
            lambda value: value["target"].update(root_identity="0" * 64),
            lambda value: value["expected"].update(scientific_rows=value["expected"]["scientific_rows"] + 1),
        ):
            damaged = copy.deepcopy(binding)
            mutate(damaged)
            relabeled = dict(result, binding_sha256=catchup._sha(damaged))
            with self.assertRaises(recovery.RecoveryError):
                catchup.validate_completed_receipt(damaged, relabeled, seed_result=binding["seed_result"])

