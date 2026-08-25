from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

import research_core.dot6_predecessor_backup as backup_module  # noqa: E402


SOURCE_RELEASE = "a" * 40
TARGET_RELEASE = "b" * 40


class Dot6PredecessorBackupTests(unittest.TestCase):
    def test_result_is_the_closed_host_shape_without_parallel_receipt(self) -> None:
        envelope_sha256 = "c" * 64
        result = backup_module.Dot6PredecessorBackupResult(
            mission_id=backup_module.DOT6_MISSION_ID,
            workspace_root="/workspace",
            target_release=TARGET_RELEASE,
            source_release=SOURCE_RELEASE,
            source_release_root=f"/releases/{SOURCE_RELEASE}",
            source_envelope_sha256=envelope_sha256,
            backup_id=f"backup.dot6.{envelope_sha256}",
            backup_manifest_sha256="d" * 64,
            closure_id="closure.latest",
            project_commit=12,
            project_root_digest="e" * 64,
            idempotent=False,
        ).to_payload()

        self.assertEqual(
            set(result),
            {
                "schema_version",
                "mission_id",
                "workspace_root",
                "target_release",
                "source_release",
                "source_release_root",
                "source_envelope_sha256",
                "backup_id",
                "backup_manifest_sha256",
                "closure_id",
                "project_commit",
                "project_root_digest",
                "idempotent",
            },
        )
        self.assertEqual(
            result["schema_version"],
            backup_module.DOT6_PREDECESSOR_BACKUP_PREPARE_RESULT_SCHEMA_VERSION,
        )
        self.assertEqual(result["backup_id"], f"backup.dot6.{envelope_sha256}")

    def test_installed_authority_requires_exact_sibling_release_names(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            releases = Path(temporary).resolve()
            source = releases / SOURCE_RELEASE
            target = releases / TARGET_RELEASE
            source.mkdir()
            target.mkdir()
            record = {
                "schema_version": "wc.rh_mission_host_release.v1",
                "release_sha": SOURCE_RELEASE,
                "bundle_sha256": "c" * 64,
                "bundle_size": 123,
                "node_version": "v1",
                "pnpm_version": "v2",
                "codex_version": "v3",
                "service_package": "@workstation-control/rh-mission-host",
            }
            (source / ".vector-mosaic-rh-mission-release.json").write_text(
                json.dumps(record),
                encoding="utf-8",
            )

            resolved, loaded = backup_module._validate_installed_source_release(
                source_release_root=source,
                source_release=SOURCE_RELEASE,
                target_release_root=target,
                target_release=TARGET_RELEASE,
            )
            self.assertEqual(resolved, source)
            self.assertEqual(dict(loaded), record)
            with self.assertRaises(backup_module.Dot6PredecessorBackupError):
                backup_module._validate_installed_source_release(
                    source_release_root=source,
                    source_release=SOURCE_RELEASE,
                    target_release_root=target,
                    target_release="f" * 40,
                )

    def test_predecessor_bridge_selects_unique_latest_journaled_closure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "source"
            workspace = root / "workspace"
            output_root = root / "output"
            workspace.mkdir()
            output_root.mkdir()
            (workspace / "workspace.sqlite3").write_bytes(b"live")
            package = (
                source
                / "systems"
                / "mathematical_research"
                / "packages"
                / "research_core"
                / "research_core"
            )
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "workspace_paths.py").write_text(
                textwrap.dedent(
                    """
                    from pathlib import Path

                    class WorkspacePaths:
                        def __init__(self, root):
                            self.root = Path(root).resolve(strict=True)
                            self.database = self.root / "workspace.sqlite3"

                        @classmethod
                        def from_root(cls, root):
                            return cls(root)

                        def revalidate_physical(self, **_requirements):
                            if not self.database.is_file():
                                raise ValueError("database absent")

                    def attest_current_principal():
                        return object()
                    """
                ),
                encoding="utf-8",
            )
            (package / "workspace_schema.py").write_text(
                textwrap.dedent(
                    """
                    class Connection:
                        def close(self):
                            pass

                    def open_snapshot_connection(_path):
                        return Connection()
                    """
                ),
                encoding="utf-8",
            )
            (package / "workspace_store.py").write_text(
                textwrap.dedent(
                    """
                    import dataclasses
                    import hashlib
                    from pathlib import Path
                    from types import SimpleNamespace

                    ROOT = "b" * 64
                    CANONICAL = "c" * 64
                    TRANSITION = "d" * 64
                    METADATA = {
                        "project_id": "project.riemann_hypothesis",
                        "schema_version": 8,
                        "root_digest_version": 4,
                        "operating_mode": "mission_runtime",
                        "lifecycle": "quiesced",
                        "current_writer_epoch": None,
                        "current_project_commit": 12,
                        "current_root_digest": ROOT,
                        "transition_head_digest": TRANSITION,
                        "canonical_authority_digest": CANONICAL,
                    }
                    COMMITS = {f"closure.{index}": index * 2 for index in range(1, 6)}

                    @dataclasses.dataclass
                    class BackupReport:
                        target: Path
                        project_id: str
                        root_identity: str
                        canonical_authority_digest: str
                        current_writer_epoch: object
                        writer_epoch_high_watermark: int
                        project_commit: int
                        root_digest: str
                        transition_head_digest: str
                        schema_version: int
                        operating_mode: str
                        root_digest_version: int
                        migration_digest: str
                        schema_object_digest: str
                        backup_sha256: str
                        byte_length: int
                        created_at: str

                    @dataclasses.dataclass
                    class IntegrityReport:
                        project_id: str
                        schema_version: int
                        current_writer_epoch: object
                        current_project_commit: int
                        current_root_digest: str
                        transition_head_digest: str
                        revision_count: int
                        command_count: int
                        journal_count: int

                    def _validated_transition_journal_chain(_connection, *, project_id):
                        assert project_id == METADATA["project_id"]
                        return [
                            SimpleNamespace(
                                auxiliary_writes=(
                                    {
                                        "table": "closure_manifest",
                                        "primary_key": {"closure_id": closure_id},
                                    },
                                )
                            )
                            for closure_id in COMMITS
                        ]

                    def _validated_persisted_closure_authority_at_write(
                        _connection, *, closure_id
                    ):
                        return SimpleNamespace(
                            closure_id=closure_id,
                            closure_digest=hashlib.sha256(closure_id.encode()).hexdigest(),
                            project_commit_no=COMMITS[closure_id],
                        )

                    class WorkspaceStore:
                        @classmethod
                        def open(cls, paths, *, expected_project_id):
                            assert expected_project_id == METADATA["project_id"]
                            return cls(paths)

                        def __init__(self, paths):
                            self.paths = paths

                        def read_metadata(self):
                            return dict(METADATA)

                        def verify_integrity(self):
                            return IntegrityReport(
                                METADATA["project_id"], 8, None, 12, ROOT,
                                TRANSITION, 1, 2, 3,
                            )

                        def export_verified_backup(self, target):
                            content = b"sealed-schema8"
                            Path(target).write_bytes(content)
                            return BackupReport(
                                Path(target), METADATA["project_id"], "root.identity",
                                CANONICAL, None, 4, 12, ROOT, TRANSITION, 8,
                                "mission_runtime", 4, "e" * 64, "f" * 64,
                                hashlib.sha256(content).hexdigest(), len(content),
                                "2026-08-24T00:00:00Z",
                            )
                    """
                ),
                encoding="utf-8",
            )

            output = output_root / "workspace.sqlite3"
            result = backup_module._run_predecessor_bridge(
                source_root=source,
                workspace_root=workspace,
                output_database=output,
            )

        self.assertEqual(result["closure"]["closure_id"], "closure.5")
        self.assertEqual(result["closure"]["project_commit"], 10)
        self.assertFalse(result["quiesced_now"])


if __name__ == "__main__":
    unittest.main()
