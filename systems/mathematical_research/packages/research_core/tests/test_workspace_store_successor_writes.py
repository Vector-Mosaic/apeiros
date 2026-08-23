from __future__ import annotations

import sys
import tempfile
import unittest
import hashlib
from datetime import datetime, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    assert_executive_epoch_authority_current,
    commit_executive_epoch,
    prepare_executive_epoch_record,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    WorkspaceStore,
    _validated_schema_v7_root_transition,
    _validated_schema_v8_root_refresh,
)
from research_core.workspace_schema import (  # noqa: E402
    _OfflineMigrationExecution,
    _apply_offline_migration_plan,
    _iter_statements,
    _offline_migration_capability,
    load_migrations,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402
class SuccessorWorkspaceWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        self.store = WorkspaceStore.initialize_mission_runtime(
            WorkspacePaths.from_root(Path(self.temporary.name) / "workspace"),
            project_id="project.rh",
            canonical_snapshot=loaded.value,
            actor="successor-writer-test",
        )
        metadata = self.store.read_metadata()
        self.authority_digest = str(metadata["canonical_authority_digest"])
        self.lease = self.store.claim_writer(
            owner="successor-writer-test",
            creation_basis="focused-root5-writer-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )

    def _commit_context(
        self,
        *,
        context_id: str,
        payload: dict[str, object],
        command_id: str,
        expected_revision: int | None,
        expected_digest: str | None,
        dependencies: dict[str, tuple[int, str]] | None = None,
    ):
        return self.store.commit_context_revision(
            context_id=context_id,
            payload=payload,
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
            dependency_heads=dependencies,
            lease=self.lease,
            command_id=command_id,
            actor="successor-writer-test",
            expected_canonical_authority_digest=self.authority_digest,
        )

    def test_context_replay_noop_and_staleness_are_target_local(self) -> None:
        first_payload = {
            "purpose": "test one target-local Context owner",
            "decision_use": "choose between exact constructions",
        }
        first = self._commit_context(
            context_id="context.primary",
            payload=first_payload,
            command_id="context.primary.create",
            expected_revision=None,
            expected_digest=None,
        )
        replay = self._commit_context(
            context_id="context.primary",
            payload=first_payload,
            command_id="context.primary.create",
            expected_revision=None,
            expected_digest=None,
        )
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        first_head = self.store.read_context_revision("context.primary")

        with self.assertRaises(CommandConflictError):
            self._commit_context(
                context_id="context.primary",
                payload={**first_payload, "decision_use": "changed envelope"},
                command_id="context.primary.create",
                expected_revision=None,
                expected_digest=None,
            )

        metadata_before_noop = self.store.read_metadata()
        with self.store.snapshot_connection() as connection:
            journal_count_before = int(
                connection.execute("SELECT COUNT(*) FROM transition_journal").fetchone()[0]
            )
        semantic_noop = self._commit_context(
            context_id="context.primary",
            payload=first_payload,
            command_id="context.primary.same-semantic",
            expected_revision=int(first_head["revision"]),
            expected_digest=str(first_head["payload_digest"]),
        )
        metadata_after_noop = self.store.read_metadata()
        with self.store.snapshot_connection() as connection:
            journal_count_after = int(
                connection.execute("SELECT COUNT(*) FROM transition_journal").fetchone()[0]
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM command_result WHERE command_id = ?",
                    ("context.primary.same-semantic",),
                ).fetchone()
            )
        self.assertTrue(semantic_noop.result["semantic_noop"])
        self.assertEqual(
            metadata_after_noop["current_project_commit"],
            metadata_before_noop["current_project_commit"],
        )
        self.assertEqual(journal_count_after, journal_count_before)

        self._commit_context(
            context_id="context.dependency",
            payload={"purpose": "independent dependency owner"},
            command_id="context.dependency.create",
            expected_revision=None,
            expected_digest=None,
        )
        dependency_head = self.store.read_context_revision("context.dependency")

        updated_primary = self._commit_context(
            context_id="context.primary",
            payload={**first_payload, "known_omissions": ["one omitted branch"]},
            command_id="context.primary.update",
            expected_revision=int(first_head["revision"]),
            expected_digest=str(first_head["payload_digest"]),
        )
        self.assertFalse(updated_primary.replayed)
        primary_head = self.store.read_context_revision("context.primary")

        self._commit_context(
            context_id="context.dependency",
            payload={
                "purpose": "independent dependency owner",
                "material_delta": "new exact source",
            },
            command_id="context.dependency.update",
            expected_revision=int(dependency_head["revision"]),
            expected_digest=str(dependency_head["payload_digest"]),
        )
        with self.assertRaisesRegex(StaleCommandError, "dependency head"):
            self._commit_context(
                context_id="context.primary",
                payload={**first_payload, "known_omissions": []},
                command_id="context.primary.stale-dependency",
                expected_revision=int(primary_head["revision"]),
                expected_digest=str(primary_head["payload_digest"]),
                dependencies={
                    "context:context.dependency": (
                        int(dependency_head["revision"]),
                        str(dependency_head["payload_digest"]),
                    )
                },
            )

        report = self.store.verify_integrity()
        self.assertEqual(report.schema_version, 9)
        self.assertEqual(self.store.read_metadata()["root_digest_version"], 5)

    def test_root5_retains_exact_schema7_and_schema8_provenance(self) -> None:
        from test_migration_executor import SchemaV7MigrationTests

        root = Path(self.temporary.name) / "historical-workspace"
        root.mkdir()
        paths = WorkspacePaths.from_root(root)
        database = paths.database
        fixture = SchemaV7MigrationTests(methodName="runTest")
        connection, execution7, capability7, pending7, _metadata = (
            fixture._v7_transition_fixture(
                database,
                suffix="successor-history",
                root_identity=paths.root_identity,
                populated=False,
            )
        )
        _apply_offline_migration_plan(
            connection,
            pending_migrations=pending7,
            execution=execution7,
            capability=capability7,
        )
        history_payload = [
            {
                "version": int(row["version"]),
                "name": str(row["name"]),
                "digest_sha256": str(row["digest_sha256"]),
                "applied_at": str(row["applied_at"]),
            }
            for row in connection.execute(
                "SELECT version, name, digest_sha256, applied_at "
                "FROM schema_migration ORDER BY version"
            )
        ]
        migration8 = load_migrations()[7]
        execution8 = _OfflineMigrationExecution(
            execution_id="migration.schema-v8-successor-history",
            attempt_id="schema-v8-successor-history.attempt.0001",
            source_schema_version=7,
            target_schema_version=8,
            verified_backup_manifest_sha256=hashlib.sha256(b"backup").hexdigest(),
            applied_history_sha256=hashlib.sha256(
                canonical_json_bytes(history_payload)
            ).hexdigest(),
            plan_sha256=hashlib.sha256(b"plan").hexdigest(),
            started_at="2026-08-23T00:00:00Z",
            completed_at="2026-08-23T00:01:00Z",
        )
        _apply_offline_migration_plan(
            connection,
            pending_migrations=(
                (
                    migration8.version,
                    migration8.name,
                    migration8.digest_sha256,
                ),
            ),
            execution=execution8,
            capability=_offline_migration_capability(
                database,
                root_identity=capability7.root_identity,
            ),
        )

        migration9 = load_migrations()[8]
        applied_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        connection.execute("PRAGMA foreign_keys = OFF")
        for statement in _iter_statements(migration9.sql):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migration(version, name, digest_sha256, applied_at) "
            "VALUES (?, ?, ?, ?)",
            (migration9.version, migration9.name, migration9.digest_sha256, applied_at),
        )
        connection.execute("PRAGMA user_version = 9")
        connection.execute(
            "UPDATE workspace_metadata SET schema_version = 9, "
            "root_digest_version = 5 "
            "WHERE singleton = 1"
        )
        connection.execute("PRAGMA foreign_keys = ON")
        connection.close()

        historical_store = WorkspaceStore(paths, "riemann_hypothesis")
        metadata = historical_store.read_metadata()
        historical_lease = historical_store.claim_writer(
            owner="successor-history-test",
            creation_basis="prove-retained-v7-v8-provenance-under-root5",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        historical_store.commit_context_revision(
            context_id="context.successor-history",
            payload={"purpose": "advance one real root5 project commit"},
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=historical_lease,
            command_id="context.successor-history.create",
            actor="successor-history-test",
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )

        with historical_store.snapshot_connection() as snapshot:
            transition = _validated_schema_v7_root_transition(snapshot)
            _validated_schema_v8_root_refresh(snapshot)
        self.assertEqual(transition.project_commit_no, 1)
        report = historical_store.verify_integrity()
        self.assertEqual(report.schema_version, 9)

    def test_first_class_context_does_not_stale_executive_authority(self) -> None:
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        metadata = self.store.read_metadata()
        self.store.persist_mission_runtime_bundle(
            validated.value,
            lease=self.lease,
            command_id="successor-authority.bootstrap",
            actor="successor-writer-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )
        cas = EvidenceCAS(self.store.paths)
        epoch = prepare_executive_epoch_record(
            self.store,
            cas=cas,
            mission_id="mission.1",
            executive_epoch_id="epoch.successor-authority.1",
            objective="Prove successor-owned Context is locally concurrent.",
            non_goals=("Do not mutate canonical mathematics.",),
            resource_limits={
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=("Retain exact Executive authority.",),
            stopping_conditions=("Stop after the currentness assertion.",),
            goal_thread_id="goal-thread:successor-authority",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-23T12:00:00Z",
        )
        opened = commit_executive_epoch(
            self.store,
            cas=cas,
            record=epoch,
            lease=self.lease,
            command_id="successor-authority.epoch.open",
            actor="successor-writer-test",
        )
        self.assertIsNotNone(opened.authority)
        assert opened.authority is not None
        aggregate_before = self.store.read_mission_runtime_snapshot()
        self._commit_context(
            context_id="context.successor-authority",
            payload={"purpose": "advance an unrelated first-class owner"},
            command_id="context.successor-authority.create",
            expected_revision=None,
            expected_digest=None,
        )
        aggregate_after = self.store.read_mission_runtime_snapshot()
        self.maxDiff = None
        self.assertEqual(
            aggregate_after.research_control.to_mapping(),
            aggregate_before.research_control.to_mapping(),
        )
        current = assert_executive_epoch_authority_current(
            self.store,
            cas=cas,
            authority=opened.authority,
        )
        self.assertEqual(
            current.mission_bundle.digest_sha256,
            opened.authority.mission_bundle_sha256,
        )


if __name__ == "__main__":
    unittest.main()
