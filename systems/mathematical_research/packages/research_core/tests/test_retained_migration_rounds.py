"""Three focused genuine C-to-D continuation cases; RH staging only.

The inherited fixture supplies a real sealed build, normalized private seed,
serial BackupSets and loaded native libraries. Only root issuer custody is
substituted by that fixture. Whole-file/row comparisons below are small fixture
oracles, never a retained-corpus scan or a large-operation timing claim.
"""
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
import os
from pathlib import Path
import signal
import sqlite3
from unittest.mock import patch
import uuid

from research_core import retained_migration_catchup as catchup
from research_core import retained_migration_delta as delta_owner
from research_core import retained_migration_protection as protection
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import loads_strict_json_bytes
from research_core.retained_rebuild_input import _identity
from research_core.retained_rebuild_job import StopControl
from research_core.workspace_paths import WorkspacePaths
from test_retained_migration_protection import RetainedMigrationProtectionTests as _Fixture
from test_retained_staging_derivative import REPO_ROOT


class RetainedMigrationRoundTests(_Fixture):
    """Select these three methods explicitly, not inherited fixture suites."""

    def _later_source(self, *, serial=None, revisions=2, label="round-source"):
        serial = self.catchup_source_store if serial is None else serial
        metadata = serial.read_metadata()
        lease = serial.claim_writer(owner=label, creation_basis="genuine later finite source tail",
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        for number in range(revisions):
            prior = serial.read_context_revision(self.context_id)
            serial.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                context_id=self.context_id,
                payload={"mission_id": self.fixture.mission_id, "purpose": label + " delta " + str(number)},
                expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                lease=lease, command_id=label + "." + str(number), actor=label,
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        metadata = serial.read_metadata()
        serial.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        backup = recovery.create_bound_backup(store=serial, cas=EvidenceCAS(serial.paths),
            backup_id=label, authority_repo_root=REPO_ROOT, closure_id=self.fixture.closure.closure_id)
        _verified, inspection = recovery.inspect_portable_backup_set(backup.path,
            expected_manifest_sha256=backup.manifest.manifest_sha256)
        suffix = uuid.uuid4().hex
        inspected_path, inspected_sha = self._sealed_record("round-source-inspection-" + suffix + ".json",
            asdict(inspection))
        source_paths = WorkspacePaths.from_root(backup.path)
        entry = source_paths.database.stat()
        source_path, source_sha = self._sealed_record("round-source-binding-" + suffix + ".json", {
            "schema": "rh.retained_catchup_source.v1", "status": "admitted", "source_root": str(backup.path),
            "source_manifest_sha256": backup.manifest.manifest_sha256,
            "source_database_sha256": backup.manifest.sqlite_sha256,
            "source_database_identity": [entry.st_dev, entry.st_ino],
            "inspection_receipt_path": str(inspected_path), "inspection_receipt_sha256": inspected_sha,
            "project_id": self.fixture.project_id, "mission_id": self.fixture.mission_id})
        return backup, source_paths, dict(source_binding_path=source_path, source_binding_sha256=source_sha)

    def _prepare_round(self, paths, prior_result, source, *, predecessor_sha=None):
        backup, source_paths, source_arguments = source
        common = dict(**source_arguments, target_root=paths.root,
            seed_result_sha256=self.catchup_arguments["seed_result_sha256"],
            mission_id=self.fixture.mission_id,
            predecessor_result_sha256=catchup._sha(prior_result) if predecessor_sha is None else predecessor_sha)
        limits = dict(journal_bytes=16 * 1024 * 1024, journal_items=10000, affected_owners=1000,
            source_bytes=16 * 1024 * 1024, projection_bytes=16 * 1024 * 1024,
            source_fields=10000, scope_actions=10000)
        copy_limits = dict(rows=2, bytes=4 * 1024 * 1024, cas_bytes=4096, disk_reserve_bytes=1)
        inspected = catchup.preflight(**common, state_root=self.case_root / ("round-preflight-" + uuid.uuid4().hex),
            attempt_id=uuid.uuid4().hex, limits=limits, copy_limits=copy_limits)
        self.assertEqual(inspected["status"], "complete")
        self.assertEqual(inspected["schema"], catchup.ROUND_PREFLIGHT)
        self.assertEqual(inspected["binding"]["schema"], catchup.ROUND_SCHEMA)
        self.assertEqual(inspected["binding"]["source_interval"]["base_cut"], prior_result["native_cut"])
        self.assertEqual(inspected["binding"]["predecessor"]["result"], prior_result)
        self.assertEqual(inspected["cuts"], backup.manifest.store.project_commit_id - prior_result["native_cut"])
        admitted_path, admitted_sha = self._sealed_record("round-preflight-admitted-" + uuid.uuid4().hex + ".json",
            inspected)
        self.round_inspected = inspected
        self.round_arguments = dict(**common, state_root=self.case_root / ("round-state-" + uuid.uuid4().hex),
            preflight_path=admitted_path, preflight_sha256=admitted_sha)
        self.catchup_source_paths = source_paths
        return inspected

    def _round_control(self):
        database = WorkspacePaths.from_root(self.round_arguments["target_root"]).database
        with closing(sqlite3.connect(database)) as connection:
            binding_raw, cursor_raw = connection.execute(
                f"SELECT binding_json,cursor_json FROM {catchup.TABLE} WHERE singleton=1").fetchone()
        return loads_strict_json_bytes(binding_raw.encode()), loads_strict_json_bytes(cursor_raw.encode())

    def _run_round(self, *, admitted_start=None, through_native_cut=None, **extra):
        attempt = uuid.uuid4().hex
        binding, cursor = self._round_control()
        inspected = self.round_inspected["binding"]
        # The durable binding adds executor/preflight/coverage/fence fields;
        # its digest is intentionally not the preflight input-binding digest.
        if (binding.get("schema") == catchup.ROUND_SCHEMA
                and binding.get("predecessor") == inspected["predecessor"]
                and binding["source_binding_sha256"] == inspected["source_binding_sha256"]
                and binding["source_interval"] == inspected["source_interval"]):
            start = {"kind": "cursor", "sha256": catchup._sha(cursor)}
        else:
            start = {"kind": "predecessor", "sha256": catchup._sha(self.round_inspected["binding"]["predecessor"])}
        record = {"schema": catchup.ROUND_ADMISSION, "status": "qualified",
            "preflight_sha256": self.round_arguments["preflight_sha256"],
            "binding_sha256": self.round_inspected["binding_sha256"], "attempt_id": attempt,
            "start": start if admitted_start is None else admitted_start,
            "through_native_cut": self.round_inspected["binding"]["source_interval"]["source_cut"]
                if through_native_cut is None else through_native_cut,
            "executor_native_sha256": os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"],
            "executor_qualification_sha256": os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"],
            "unit_qualification_sha256": "a" * 64, "stop_resume_verified": True,
            "unit_seconds_ceiling": 3600}
        admission_path, admission_sha = self._sealed_record("round-admission-" + attempt + ".json", record)
        return catchup.run(**self.round_arguments, attempt_id=attempt,
            admission_path=admission_path, admission_sha256=admission_sha, **extra)

    def _assert_source_rows(self, paths):
        with closing(sqlite3.connect(paths.database)) as target, closing(
                schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as source:
            for table in catchup._tables():
                quoted = catchup._quote(table)
                expected = [tuple(row) for row in source.execute(f"SELECT rowid,* FROM {quoted} ORDER BY rowid")]
                actual = [tuple(row) for row in target.execute(f"SELECT rowid,* FROM {quoted} ORDER BY rowid")]
                if table == "workspace_metadata":
                    at = ["rowid", *catchup._columns(source, table)].index("root_identity")
                    expected = [row[:at] + (paths.root_identity,) + row[at + 1:] for row in expected]
                self.assertEqual(actual, expected, table)

    def test_restored_private_c_continues_only_new_tail_and_publishes(self):
        paths, _backup, prior_binding, prior_result = self._caught_up()
        private_bytes = paths.database.read_bytes()
        target_identity = _identity(paths.database.stat())[:2]
        protected = self._protection_binding(paths)
        with self._candidate(paths):
            self.assertEqual(self._protection_attempt(protected)["status"], "complete")
        receipt = protection.small(Path(protected["state_root"]) / "receipt.json")
        self._publish_and_save(paths, prior_binding, prior_result)
        image = Path(protected["image_root"]) / "workspace.sqlite3"
        image.chmod(0o444)
        Path(protected["image_root"]).chmod(0o555)
        self.addCleanup(Path(protected["image_root"]).chmod, 0o700)
        restoring = self._protection_binding(paths, action="restore", prior=(protected, receipt))
        with self._candidate(paths):
            restored = self._protection_attempt(restoring)
        self.assertEqual(restored["status"], "complete")
        self.assertFalse(restored["restore_fenced"])
        self.assertEqual(_identity(paths.database.stat())[:2], target_identity)
        self.assertEqual(paths.database.read_bytes(), private_bytes)

        source = self._later_source()
        base = prior_result["native_cut"]
        with self._candidate(paths):
            inspected = self._prepare_round(paths, prior_result, source)
            self.assertEqual(inspected["binding"]["predecessor"]["binding"], prior_binding)
            with patch.object(delta_owner, "apply_cut", wraps=delta_owner.apply_cut) as applied:
                complete = self._run_round()
            self.assertEqual([call.kwargs["target_cut"] for call in applied.call_args_list], [base + 1, base + 2])
            self.assertEqual(complete["status"], "complete")
            result = complete["result"]
            self.assertEqual(result["native_cut"], base + 2)
            binding, _cursor = self._round_control()
            catchup.validate_completed_receipt(binding, result, seed_result=binding["seed_result"])
            self.assertEqual(binding["predecessor"]["result"], prior_result)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = catchup.native.bridge_for(connection)
                self.assertTrue(self._matches(bridge, result["descriptor"], base, "replacement"))
                self.assertTrue(self._matches(bridge, result["descriptor"], base + 2, "round-source delta"))
                self.assertEqual(self._matches(bridge, result["descriptor"], base + 2, "disposable successor"), [])
        self._assert_source_rows(paths)
        with closing(sqlite3.connect(paths.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM command_result WHERE command_id IN (?,?)",
                ("protection.publish", "protection.successor")).fetchone()[0], 0)
        ordinary = self._publish_and_save(paths, binding, result)
        with self._publication_executor(paths):
            cold = store_module.WorkspaceStore.open(paths, expected_project_id=self.fixture.project_id)
            self.assertEqual(cold.read_metadata()["current_project_commit"], base + 4)
            self.assertTrue(self._ordinary_matches(cold, base + 2, "round-source delta"))
            self.assertTrue(self._ordinary_matches(cold, base + 4, "disposable successor"))
        self.assertEqual(ordinary.paths.root, paths.root)
        self.assertEqual(image.read_bytes(), private_bytes)
        self.assertEqual(_identity(paths.database.stat())[:2], target_identity)

    def test_round_adoption_copy_native_stop_resume_and_legacy_fence(self):
        paths, _backup, _prior_binding, prior_result = self._caught_up()
        source = self._later_source()
        base = prior_result["native_cut"]
        with self._candidate(paths):
            self._prepare_round(paths, prior_result, source)
            stopped = StopControl()
            def stop_before_science(_job):
                os.kill(os.getpid(), signal.SIGTERM)
                stopped.check()
            with patch.object(catchup.CatchupJob, "_scientific", stop_before_science):
                adopted = self._run_round(stop=stopped)
            self.assertEqual(adopted["status"], "stopped")
            self.assertEqual(adopted["native_cut"], base)
            self.assertEqual(adopted["units"], 0)
            with closing(sqlite3.connect(paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                self.assertEqual(catchup.control_ddl(connection), catchup.ROUND_DDL)
                with patch.object(catchup, "control_ddl", return_value=catchup.DDL):
                    with self.assertRaises(recovery.RecoveryError):
                        catchup._target_schema(connection, started=True)
            with self.assertRaises(recovery.RecoveryError):
                self._run_catchup()
            copied = self._run_round(max_units=3)
            self.assertEqual(copied["status"], "stopped")
            self.assertEqual(copied["native_cut"], base)
            self.assertNotEqual(copied["cursor_sha256"], adopted["cursor_sha256"])
            self.assertGreater(copied["units"], adopted["units"])

            stopped = StopControl()
            apply_cut = delta_owner.apply_cut
            applied = []
            def stop_after_native(*args, **kwargs):
                descriptor = apply_cut(*args, **kwargs)
                applied.append(kwargs["target_cut"])
                os.kill(os.getpid(), signal.SIGTERM)
                stopped.check()
                return descriptor
            with patch.object(delta_owner, "apply_cut", side_effect=stop_after_native):
                interrupted = self._run_round(stop=stopped)
            self.assertEqual(interrupted["status"], "stopped")
            self.assertEqual(applied, [base + 1])
            self.assertEqual(interrupted["native_cut"], base)
            with patch.object(delta_owner, "apply_cut", wraps=apply_cut) as retried:
                prefix = self._run_round(through_native_cut=base + 1)
            self.assertEqual(prefix["status"], "stopped")
            self.assertEqual(prefix["native_cut"], base + 1)
            self.assertEqual([call.kwargs["target_cut"] for call in retried.call_args_list], [base + 1])
            with patch.object(delta_owner, "apply_cut", wraps=apply_cut) as tail:
                complete = self._run_round()
            self.assertEqual(complete["status"], "complete")
            self.assertEqual([call.kwargs["target_cut"] for call in tail.call_args_list], [base + 2])
            self.assertEqual(self._run_round()["result"], complete["result"])
            with closing(self._open_native(paths)[0]) as connection:
                self.assertTrue(self._matches(catchup.native.bridge_for(connection),
                    complete["result"]["descriptor"], base + 2, "round-source delta"))
        self._assert_source_rows(paths)

    def test_round_rejects_wrong_predecessor_fork_stale_cursor_and_receipt_drift(self):
        paths, _backup, prior_binding, prior_result = self._caught_up()
        source = self._later_source()
        baseline = self._publication_snapshot(paths.database)
        with self._candidate(paths):
            with self.assertRaises(recovery.RecoveryError):
                self._prepare_round(paths, prior_result, source, predecessor_sha="0" * 64)
        self.assertEqual(self._publication_snapshot(paths.database), baseline)

        # A genuine alternate serial lineage shares B but has different C
        # commits. A later endpoint alone must not admit it as this C's tail.
        fork_root = self.case_root / "fork" / "research-staging" / "workspaces" / self.fixture.mission_id
        fork_root.parent.mkdir(parents=True)
        self.prepare(arm="serial", target_root=fork_root, state_root=self.case_root / "fork-state")
        fork = store_module.WorkspaceStore.open(WorkspacePaths.from_root(fork_root))
        fork_source = self._later_source(serial=fork, revisions=4, label="forked-round")
        with self._candidate(paths):
            with self.assertRaises(recovery.RecoveryError):
                self._prepare_round(paths, prior_result, fork_source)
        self.assertEqual(self._publication_snapshot(paths.database), baseline)

        with self._candidate(paths):
            inspected = self._prepare_round(paths, prior_result, source)
            predecessor_start = {"kind": "predecessor", "sha256": catchup._sha(inspected["binding"]["predecessor"])}
            first = self._run_round(max_units=1)
            second = self._run_round(max_units=1)
            self.assertNotEqual(first["cursor_sha256"], second["cursor_sha256"])
            unchanged = self._publication_snapshot(paths.database)
            for start in (predecessor_start, {"kind": "cursor", "sha256": first["cursor_sha256"]},
                          {"kind": "cursor", "sha256": "0" * 64}):
                with self.assertRaises(recovery.RecoveryError):
                    self._run_round(admitted_start=start)
                self.assertEqual(self._publication_snapshot(paths.database), unchanged)
            completed = self._run_round()
            result = completed["result"]
            binding, _cursor = self._round_control()
            self.assertEqual(binding["predecessor"]["binding"], prior_binding)
            self.assertEqual(binding["predecessor"]["result"], prior_result)
            catchup.validate_completed_receipt(binding, result, seed_result=binding["seed_result"])
            for mutate in (
                lambda value: value["predecessor"]["result"].update(native_cut=prior_result["native_cut"] - 1),
                lambda value: value["predecessor"]["binding"]["target"].update(database_identity=[0, 0]),
                lambda value: value["predecessor"].update(undeclared=True),
                lambda value: value["source_interval"].update(base_cut=self.request["source"]["project_commit"]),
            ):
                damaged = deepcopy(binding)
                mutate(damaged)
                relabeled = dict(result, binding_sha256=catchup._sha(damaged))
                with self.assertRaises(recovery.RecoveryError):
                    catchup.validate_completed_receipt(damaged, relabeled, seed_result=binding["seed_result"])
