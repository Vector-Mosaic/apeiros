"""Installed backup of the joined runtime history, with observational verification."""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import fields
from pathlib import Path
from unittest.mock import patch

TEST_ROOT = Path(__file__).resolve().parent
if str(TEST_ROOT) not in sys.path:
    sys.path.insert(0, str(TEST_ROOT))

import test_workspace_recovery as fixtures  # noqa: E402
from research_core.mission_interface import MissionInterface  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    PortableBackupVerificationReport,
    RecoveryError,
    _protect_closed_tree,
    _windows_acl_principal,
    create_installed_current_backup,
    verify_backup_set,
    verify_portable_backup_set,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402


class CurrentRuntimeBackupTests(unittest.TestCase):
    # Reuse the owner/Store/CAS fixture without inheriting its unrelated tests.
    complete_checkpoint_and_keep_writer = (
        fixtures.WorkspaceRecoveryTests.complete_checkpoint_and_keep_writer
    )
    start_successor_epoch = fixtures.WorkspaceRecoveryTests.start_successor_epoch
    advance_live_branch = fixtures.WorkspaceRecoveryTests.advance_live_branch
    release_writer = fixtures.WorkspaceRecoveryTests.release_writer
    installed_release_fixture = (
        fixtures.WorkspaceRecoveryTests.installed_release_fixture
    )
    portable_copy = fixtures.WorkspaceRecoveryTests.portable_copy
    rewrite_manifest = fixtures.WorkspaceRecoveryTests.rewrite_manifest
    rebind_manifest_to_database = (
        fixtures.WorkspaceRecoveryTests.rebind_manifest_to_database
    )
    unlock_fixture_tree = fixtures.WorkspaceRecoveryTests.unlock_fixture_tree

    def setUp(self):
        genesis = fixtures.direct_genesis_fixture

        def historical_seed(**kwargs):
            seed = genesis(**kwargs)
            seed["mission"]["execution_policy"]["model"] = "gpt-5.6-sol"
            return seed

        with patch.object(fixtures, "direct_genesis_fixture", historical_seed):
            fixtures.WorkspaceRecoveryTests.setUp(self)

    @staticmethod
    def tables(database):
        with closing(
            sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        ) as connection:
            names = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                )
            ]
            return {
                name: tuple(connection.execute(f'SELECT * FROM "{name}"'))
                for name in names
            }

    @staticmethod
    def tree_state(root):
        paths = [root, *sorted(root.rglob("*"))]
        entries = tuple(
            (
                path.relative_to(root).as_posix(),
                path.stat().st_mode,
                path.stat().st_file_attributes if os.name == "nt" else None,
                fixtures.digest(path.read_bytes()) if path.is_file() else None,
            )
            for path in paths
        )
        # Read every DACL; do not use the verifier's own protection oracle.
        acls = None
        if os.name == "nt":
            result = subprocess.run(
                ["icacls", str(root), "/T", "/Q"],
                capture_output=True,
                text=True,
                check=True,
            )
            acls = result.stdout
        return entries, acls

    def joined_backup(self):
        lease, checkpoint = self.complete_checkpoint_and_keep_writer()
        self.addCleanup(self.release_writer, lease)
        epoch_id = self.start_successor_epoch(lease, checkpoint)
        owner = MissionInterface(
            store=self.store,
            cas=self.cas,
            expected_mission_id=self.mission_id,
            canonical_snapshot=self.snapshot,
        )
        mission_id = TypedWorkspaceId(IdentityKind.MISSION, self.mission_id)
        # The recovery fixture owns a real custom writer lease. Reuse it at the
        # facade's lease boundary; all semantic preparation and Store writes run.
        with patch.object(owner, "_writer_lease", return_value=lease):
            owner.fence_mission_from_owner(
                {
                    "threadId": "thread:asr0a-active-goal",
                    "reason": "mission_consistency_failure",
                    "containmentScope": "mission_fence",
                },
                executive_epoch_id=epoch_id,
            )
            failed = owner.record_direct_failed_executive_epoch_from_owner(
                {
                    "executiveEpochId": epoch_id,
                    "reconciliation": {
                        "stage": "goal_runtime",
                        "failure_reason": "synthetic interrupted epoch",
                    },
                }
            )
            self.assertEqual(failed["state"], "failed_before_checkpoint")
            revoked = self.store.get_head(mission_id)
            events = self.store.read_executive_epoch_events(executive_epoch_id=epoch_id)
            grant = owner.reauthorize_mission_from_owner(
                expected_mission_revision=revoked.reference.revision,
                expected_mission_payload_sha256=revoked.payload_digest,
                executive_epoch_id=epoch_id,
                root_thread_id="thread:asr0a-active-goal",
                expected_terminal_event_sha256=events[-1]["row_digest"],
                expected_canonical_authority_digest=self.authority_digest,
            )
            owner.migrate_model_policy_from_owner(
                expected_mission_revision=grant["target_mission_ref"]["revision"],
                expected_mission_payload_sha256=grant["target_mission_ref"][
                    "payload_sha256"
                ],
                expected_canonical_authority_digest=self.authority_digest,
            )
        self.assertEqual(self.store.get_revision(revoked.reference), revoked)
        self.assertEqual(
            self.store.read_executive_epoch_events(executive_epoch_id=epoch_id), events
        )
        self.assertEqual(
            self.store.get_head(mission_id).payload["execution_policy"]["model"],
            "gpt-6-astra",
        )
        self.store.verify_integrity()
        cut = self.tables(self.paths.database)
        release_root, release_sha = self.installed_release_fixture()
        self.assertFalse((release_root / ".git").exists())
        advances = []

        def after_cut(event, _path, _value):
            if event == "after_sqlite_snapshot" and not advances:
                with patch.object(
                    owner,
                    "_writer_lease_for_epoch_authorization",
                    return_value=(lease, None),
                ):
                    advances.append(
                        owner.authorize_executive_epoch_from_owner(
                            {"expected_cut": owner.host_snapshot()["authorization_cut"]}
                        )
                    )

        with patch(
            "research_core.workspace_recovery._git_head",
            side_effect=AssertionError("Git is unavailable"),
        ):
            backup, report = create_installed_current_backup(
                store=self.store,
                cas=self.cas,
                backup_id="asr0a.joined-history",
                mission_id=self.mission_id,
                project_id=self.project_id,
                installed_release_root=release_root,
                executing_release_sha=release_sha,
                fault_hook=after_cut,
            )
        self.assertEqual(len(advances), 1)
        self.assertNotEqual(self.tables(self.paths.database), cut)
        self.assertEqual(self.tables(backup.path / "workspace.sqlite3"), cut)
        self.assertEqual(report.checkpoint_id, checkpoint.document["checkpoint_id"])
        self.assertNotEqual(
            report.canonical_source_commit, report.executing_release_sha
        )
        self.assertEqual(
            report.canonical_source_commit, self.snapshot.authority_vector.source_commit
        )
        self.assertEqual(report.cas_object_count, len(cut["blob"]))
        for blob in backup.manifest.evidence_inventory:
            self.assertEqual(
                (backup.path / blob.logical_path).read_bytes(),
                (self.paths.root / blob.logical_path).read_bytes(),
            )
        return backup, report, cut

    def verify_without_effects(self, moved, expected_error=None):
        before = self.tree_state(moved)
        live = self.tables(self.paths.database)
        # Creating/reissuing a writer during verification is always a defect.
        with (
            patch.object(
                fixtures.WorkspaceStore,
                "claim_writer",
                side_effect=AssertionError("writer created"),
            ),
            patch.object(
                fixtures.WorkspaceStore,
                "reissue_writer_lease",
                side_effect=AssertionError("writer reissued"),
            ),
        ):
            if expected_error:
                with self.assertRaises(RecoveryError) as rejected:
                    verify_portable_backup_set(moved)
                self.assertEqual(rejected.exception.code, expected_error)
                report = None
            else:
                report = verify_portable_backup_set(moved)
                self.assertIs(type(report), PortableBackupVerificationReport)
                self.assertTrue(
                    all(
                        type(getattr(report, field.name))
                        in (str, int, bool, type(None))
                        for field in fields(report)
                    )
                )
                self.assertFalse(report.capability_bearing_values_returned)
        self.assertEqual(self.tree_state(moved), before)
        self.assertEqual(self.tables(self.paths.database), live)
        return report

    def test_joined_history_survives_moved_cut_and_rejects_resealed_provenance(self):
        backup, created, cut = self.joined_backup()
        moved = self.portable_copy(backup, "another-physical-root/joined")
        with self.assertRaises(RecoveryError):
            verify_backup_set(moved)
        report = self.verify_without_effects(moved)
        self.assertEqual(report.source_root_identity, self.paths.root_identity)
        self.assertEqual(report.checkpoint_id, created.checkpoint_id)
        self.assertEqual(report.checkpoint_sha256, created.checkpoint_sha256)
        self.assertEqual(report.cas_object_count, created.cas_object_count)
        self.assertEqual(self.tables(moved / "workspace.sqlite3"), cut)
        altered = self.portable_copy(backup, "altered-source")
        self.rewrite_manifest(
            altered, lambda payload: payload["store"].update(root_identity="e" * 64)
        )
        _protect_closed_tree(altered, deny_delete=False)
        self.verify_without_effects(altered, "backup_store_binding_invalid")
        altered = self.portable_copy(backup, "altered-lifecycle")
        self.unlock_fixture_tree(altered)
        database = altered / "workspace.sqlite3"
        os.chmod(database, stat.S_IREAD | stat.S_IWRITE)
        with closing(sqlite3.connect(database)) as connection:
            connection.execute(
                "UPDATE transition_journal SET request_digest = ? WHERE command_kind = ?",
                ("e" * 64, "fence_mission_revision"),
            )
            self.assertEqual(connection.total_changes, 1)
            connection.commit()
        self.rebind_manifest_to_database(altered)
        self.verify_without_effects(altered, "backup_semantic_integrity_failed")

    def test_rejected_writable_directory_does_not_change_protection_or_membership(self):
        backup = fixtures.WorkspaceRecoveryTests.create_backup(self, "nonmutation")
        moved = self.portable_copy(backup, "writable-directory")
        self.unlock_fixture_tree(moved)
        self.verify_without_effects(moved, "backup_tree_protection_invalid")

    @unittest.skipUnless(os.name == "nt", "native Windows DACL semantics")
    def test_isolated_writable_child_acl_is_rejected_without_repair(self):
        backup = fixtures.WorkspaceRecoveryTests.create_backup(self, "child-acl")
        cas_relative = backup.manifest.evidence_inventory[0].logical_path
        for label, relative in (
            ("file", cas_relative),
            ("directory", str(Path(cas_relative).parent)),
        ):
            with self.subTest(label=label):
                moved = self.portable_copy(backup, f"child-acl-{label}")
                child = moved / relative
                subprocess.run(
                    ["icacls", str(child), "/inheritance:d"],
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    [
                        "icacls",
                        str(child),
                        "/remove:d",
                        _windows_acl_principal(),
                    ],
                    capture_output=True,
                    check=True,
                )
                self.verify_without_effects(moved, "backup_tree_protection_invalid")


if __name__ == "__main__":
    unittest.main()
