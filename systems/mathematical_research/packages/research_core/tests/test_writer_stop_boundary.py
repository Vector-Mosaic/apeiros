from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.mission_model import (  # noqa: E402
    MissionFenceReason,
    MissionTransitionKind,
    fence_mission,
    issue_mission_state_transition,
    validate_mission_bundle,
)
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    _issue_principal_attestation,
    stable_principal_owner_binding,
)
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    StaleWriterError,
    WorkspaceStore,
    WriterLease,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


class WriterStopBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "writer-stop-workspace"
        )
        self.store = WorkspaceStore.initialize_mission_runtime(
            self.paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="writer-stop-test",
        )
        self.paths = self.store.paths
        self.principal = self._principal()
        self.owner = stable_principal_owner_binding(self.principal)
        self.lease = self.store.claim_writer(
            owner=self.owner,
            creation_basis="disposable-gate-a-writer-stop-test",
            **self._preconditions(),
        )
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.store.persist_mission_runtime_bundle(
            validated.value,
            lease=self.lease,
            command_id="writer-stop.bootstrap",
            actor="writer-stop-test",
            **self._preconditions(),
        )

    @staticmethod
    def _principal(
        *,
        host_name: str = "workstation",
        principal_name: str = "research operator",
        principal_sid: str = "S-1-5-21-1000-2000-3000-1001",
        session_id: int = 1,
    ):
        return _issue_principal_attestation(
            {
                "host_name": host_name,
                "principal_name": principal_name,
                "principal_sid": principal_sid,
                "session_id": session_id,
                "process_id": os.getpid(),
            }
        )

    def _preconditions(self) -> dict[str, object]:
        metadata = self.store.read_metadata()
        return {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }

    def _owner_stop_transition(self):
        snapshot = self.store.read_mission_runtime_snapshot()
        mission = next(
            item
            for item in snapshot.mission_bundle.document["missions"]
            if item["mission_id"] == "mission.1"
        )
        effective_at = "2026-08-12T12:00:00+00:00"
        fenced = fence_mission(
            snapshot.mission_bundle,
            "mission.1",
            expected_mission_revision=int(mission["revision"]),
            reason=MissionFenceReason.REVOKED,
            effective_at=effective_at,
        )
        self.assertTrue(fenced.ok, fenced.failure)
        assert fenced.value is not None
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            fenced.value,
            transition_kind=MissionTransitionKind.FENCE_MISSION,
            parameters={
                "mission_id": "mission.1",
                "expected_mission_revision": int(mission["revision"]),
                "reason": MissionFenceReason.REVOKED.value,
                "effective_at": effective_at,
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        return snapshot, issued.value

    def _fresh_process(self, source: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join(
            tuple(
                value
                for value in (
                    str(PACKAGE_ROOT),
                    environment.get("PYTHONPATH", ""),
                )
                if value
            )
        )
        return subprocess.run(
            [sys.executable, "-c", source, *arguments],
            cwd=REPO_ROOT,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )

    def _stored_stop_envelope_digest(self, command_id: str) -> str:
        with self.store.snapshot_connection() as connection:
            row = connection.execute(
                "SELECT request_digest FROM command_result WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        return str(row[0])

    def test_writer_lease_is_store_issued_and_stable_owner_excludes_volatile_fields(self) -> None:
        same_identity = self._principal(
            principal_name="research operator Renamed",
            session_id=99,
        )
        foreign_identity = self._principal(principal_sid="S-1-5-21-9999")
        self.assertEqual(
            stable_principal_owner_binding(self.principal),
            stable_principal_owner_binding(same_identity),
        )
        self.assertNotEqual(
            stable_principal_owner_binding(self.principal),
            stable_principal_owner_binding(foreign_identity),
        )
        with self.assertRaisesRegex(TypeError, "issued only by WorkspaceStore"):
            WriterLease(
                project_id="project.rh",
                epoch=1,
                owner=self.owner,
                issuer_token=object(),
                issuer_seal="0" * 64,
            )

    def test_reissue_requires_exact_owner_and_survives_a_fresh_process(self) -> None:
        foreign = self._principal(principal_sid="S-1-5-21-foreign")
        with self.assertRaisesRegex(StaleWriterError, "another stable OS principal"):
            self.store.reissue_writer_lease(foreign)

        child = self._fresh_process(
            """
import json, os, sys
from research_core.workspace_paths import WorkspacePaths, _issue_principal_attestation
from research_core.workspace_store import WorkspaceStore
attestation = _issue_principal_attestation({
    'host_name': 'workstation',
    'principal_name': 'research operator in fresh process',
    'principal_sid': 'S-1-5-21-1000-2000-3000-1001',
    'session_id': 77,
    'process_id': os.getpid(),
})
store = WorkspaceStore.open(
    WorkspacePaths.from_root(sys.argv[1]),
    expected_project_id='project.rh',
)
lease = store.reissue_writer_lease(attestation)
print(json.dumps({'project_id': lease.project_id, 'epoch': lease.epoch, 'owner': lease.owner}))
""",
            str(self.paths.root),
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        payload = json.loads(child.stdout)
        self.assertEqual(payload["project_id"], "project.rh")
        self.assertEqual(payload["epoch"], self.lease.epoch)
        self.assertEqual(payload["owner"], self.owner)

        reissued = self.store.reissue_writer_lease(self.principal)
        self.store.release_writer(
            reissued,
            lifecycle="revoked",
            **self._preconditions(),
        )
        with self.assertRaisesRegex(StaleWriterError, "no active writer"):
            self.store.reissue_writer_lease(self.principal)
        with self.assertRaises(StaleWriterError):
            self.store.release_writer(
                self.lease,
                lifecycle="revoked",
                **self._preconditions(),
            )

    def test_stop_fences_before_release_and_fresh_process_recovers_exact_envelope(self) -> None:
        snapshot, certificate = self._owner_stop_transition()
        command_id = "writer-stop.stop-now"
        observed_faults: list[str] = []

        def crash_after_fence(stage: str) -> None:
            observed_faults.append(stage)
            raise RuntimeError("simulated process loss")

        with self.assertRaisesRegex(RuntimeError, "simulated process loss"):
            self.store.stop_mission(
                certificate,
                snapshot=snapshot,
                principal_attestation=self.principal,
                command_id=command_id,
                actor="writer-stop-test",
                fault_hook=crash_after_fence,
            )
        self.assertEqual(
            observed_faults,
            ["after_durable_mission_fence_before_writer_revocation"],
        )
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["current_writer_epoch"], self.lease.epoch)
        self.assertEqual(metadata["lifecycle"], "active")
        mission = self.store.read_mission_runtime_snapshot().mission_bundle.document[
            "missions"
        ][0]
        self.assertEqual(mission["fence_reason"], "revoked")
        self.assertFalse(mission["effective"])
        envelope_before = self._stored_stop_envelope_digest(command_id)

        replay = self.store.apply_mission_state_transition(
            certificate,
            snapshot=snapshot,
            lease=self.lease,
            command_id=command_id,
            actor="writer-stop-test",
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(
            self._stored_stop_envelope_digest(command_id),
            envelope_before,
        )
        with self.assertRaisesRegex(
            StaleCommandError,
            "durable owner STOP_NOW fence blocks new semantic mutation",
        ):
            self.store.apply_mission_state_transition(
                certificate,
                snapshot=snapshot,
                lease=self.lease,
                command_id="writer-stop.forbidden-after-fence",
                actor="writer-stop-test",
            )
        with self.assertRaisesRegex(
            CommandConflictError,
            "different complete command envelope",
        ):
            self.store.apply_mission_state_transition(
                certificate,
                snapshot=snapshot,
                lease=self.lease,
                command_id=command_id,
                actor="other-actor",
            )
        with self.assertRaisesRegex(
            StaleWriterError,
            "requires revoked writer release",
        ):
            self.store.release_writer(
                self.lease,
                lifecycle="quiesced",
                **self._preconditions(),
            )
        foreign = self._principal(principal_sid="S-1-5-21-foreign")
        with self.assertRaises(StaleWriterError):
            self.store.recover_mission_stop(
                principal_attestation=foreign,
                command_id=command_id,
                actor="writer-stop-test",
            )
        self.assertIsNotNone(self.store.read_metadata()["current_writer_epoch"])

        child = self._fresh_process(
            """
import json, os, sys
from research_core.workspace_paths import WorkspacePaths, _issue_principal_attestation
from research_core.workspace_store import WorkspaceStore
attestation = _issue_principal_attestation({
    'host_name': 'workstation',
    'principal_name': 'research operator in recovery process',
    'principal_sid': 'S-1-5-21-1000-2000-3000-1001',
    'session_id': 101,
    'process_id': os.getpid(),
})
store = WorkspaceStore.open(
    WorkspacePaths.from_root(sys.argv[1]),
    expected_project_id='project.rh',
)
outcome = store.recover_mission_stop(
    principal_attestation=attestation,
    command_id=sys.argv[2],
    actor='writer-stop-test',
)
print(json.dumps(outcome.to_mapping(), sort_keys=True))
""",
            str(self.paths.root),
            command_id,
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        recovered = json.loads(child.stdout)
        self.assertTrue(recovered["fence_replayed"])
        self.assertTrue(recovered["recovered_after_fence"])
        self.assertEqual(recovered["writer_lifecycle"], "revoked")
        self.assertEqual(recovered["fence_envelope_digest"], envelope_before)
        metadata = self.store.read_metadata()
        self.assertIsNone(metadata["current_writer_epoch"])
        self.assertEqual(metadata["lifecycle"], "blocked_read_only")
        self.assertEqual(
            self._stored_stop_envelope_digest(command_id),
            envelope_before,
        )
        replay_after_revocation = self.store.apply_mission_state_transition(
            certificate,
            snapshot=snapshot,
            lease=self.lease,
            command_id=command_id,
            actor="writer-stop-test",
        )
        self.assertTrue(replay_after_revocation.replayed)
        self.assertEqual(
            replay_after_revocation.transition_digest,
            replay.transition_digest,
        )

        idempotent = self.store.recover_mission_stop(
            principal_attestation=self.principal,
            command_id=command_id,
            actor="writer-stop-test",
        )
        self.assertEqual(idempotent.writer_lifecycle, "revoked")
        self.assertTrue(idempotent.recovered_after_fence)
        with self.assertRaises(StaleWriterError):
            self.store.release_writer(
                self.lease,
                lifecycle="revoked",
                **self._preconditions(),
            )

    def test_stop_without_crash_returns_complete_revocation(self) -> None:
        snapshot, certificate = self._owner_stop_transition()
        outcome = self.store.stop_mission(
            certificate,
            snapshot=snapshot,
            principal_attestation=self.principal,
            command_id="writer-stop.direct",
            actor="writer-stop-test",
        )
        self.assertEqual(outcome.writer_lifecycle, "revoked")
        self.assertFalse(outcome.fence_replayed)
        self.assertFalse(outcome.recovered_after_fence)
        self.assertEqual(outcome.canonical_effect, "none")
        self.assertEqual(outcome.mathematical_effect, "none")
        with self.assertRaisesRegex(
            StaleWriterError,
            "durable owner STOP_NOW fence forbids a replacement writer",
        ):
            self.store.claim_writer(
                owner=self.owner,
                creation_basis="forbidden-after-stop",
                **self._preconditions(),
            )


if __name__ == "__main__":
    unittest.main()
