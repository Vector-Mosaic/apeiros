from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Mapping


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.candidate_contract import prepare_candidate_revision  # noqa: E402
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    DirectContinuationCheckpoint,
    OwnerRevisionRef,
    owner_revision_ref_from_mapping,
    prepare_direct_continuation_checkpoint,
    prepare_direct_executive_epoch_checkpointed_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.mission_frontier import read_mission_strategy_head  # noqa: E402
from research_core.mission_interface import MissionInterface  # noqa: E402
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import attest_current_principal  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    RevisionRef,
    TypedWorkspaceId,
)
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
    WorkspaceIntegrityError,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


def _digest(document: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(document)).hexdigest()


class DirectStoreGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        capsule = document["strategies"][0]["decision_capsule"]
        capsule["evidence_basis"] = []
        document["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(capsule)
        ).hexdigest()
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.interface = MissionInterface.initialize_from_owner(
            Path(self.temporary.name) / "mission",
            project_id="project.rh",
            mission_id="mission.1",
            canonical_snapshot=self.canonical,
            mission_bundle=validated.value,
            authority_source_ref="owner.authorization.research.1",
            owner_command_id="direct-store-guards.genesis",
        )
        self.store = self.interface._store

    def _bind(self):
        authorized = self.interface.authorize_executive_epoch_from_owner({})
        epoch_id = str(authorized["executive_epoch_id"])
        goal_workspace = Path(self.temporary.name) / "goal"
        goal_workspace.mkdir()
        self.interface.bind_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "rootThreadId": "goal-thread:store-guards",
                "workspaceRoot": str(goal_workspace.resolve()),
            }
        )
        chain = self.store.read_active_executive_epoch("mission.1")
        self.assertIsNotNone(chain)
        metadata = self.store.read_metadata()
        return reissue_direct_executive_epoch_authority(
            event_readbacks=chain,
            project_id=str(metadata["project_id"]),
            root_identity=str(metadata["root_identity"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        )

    def _checkpoint(self, authority):
        strategy = read_mission_strategy_head(
            self.store,
            mission_id="mission.1",
        )
        strategy_root = OwnerRevisionRef(
            "strategy",
            str(strategy.record.document["strategy_id"]),
            strategy.revision,
            strategy.record.payload_sha256,
        )
        metadata = self.store.read_metadata()
        return prepare_direct_continuation_checkpoint(
            mission_root=owner_revision_ref_from_mapping(authority.mission_root),
            strategy_root=strategy_root,
            resolver=self.interface._resolve_direct_checkpoint_owner,
            predecessor_checkpoint=authority.predecessor_checkpoint,
            authoring_epoch_id=authority.executive_epoch_id,
            project_commit=int(metadata["current_project_commit"]) + 1,
        )

    def _commit_checkpoint(self, authority, checkpoint, *, lease, command_id: str):
        event = prepare_direct_executive_epoch_checkpointed_event(checkpoint)
        return self.store.commit_direct_continuation_checkpoint(
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            checkpoint_document=checkpoint,
            event=event,
            expected_event_ordinal=authority.bound_event_ordinal,
            expected_event_digest=authority.bound_event_digest,
            lease=lease,
            command_id=command_id,
            actor="direct-store-guard-test",
            expected_canonical_authority_digest=(
                authority.canonical_authority_digest
            ),
        )

    def test_store_rejects_incomplete_or_unreachable_declared_checkpoint_cut(self) -> None:
        authority = self._bind()
        lease = self.store.reissue_writer_lease(attest_current_principal())
        with self.store.direct_checkpoint_write_scope():
            checkpoint = self._checkpoint(authority)
            self.assertTrue(checkpoint.document["transitive_owner_refs"])

            incomplete_document = deep_thaw(checkpoint.document)
            incomplete_document["transitive_owner_refs"] = []
            incomplete = DirectContinuationCheckpoint(
                incomplete_document,
                _digest(incomplete_document),
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "exact complete Store closure",
            ):
                self._commit_checkpoint(
                    authority,
                    incomplete,
                    lease=lease,
                    command_id="checkpoint.incomplete-bypass",
                )

            current_branch = checkpoint.document["transitive_owner_refs"][0]
            historical = self.store.get_revision(
                RevisionRef(
                    TypedWorkspaceId(
                        IdentityKind.BRANCH,
                        str(current_branch["identity"]),
                    ),
                    1,
                )
            )
            self.assertIsNotNone(historical)
            assert historical is not None
            unreachable_document = deep_thaw(checkpoint.document)
            unreachable_document["transitive_owner_refs"].append(
                {
                    "kind": "branch",
                    "identity": str(current_branch["identity"]),
                    "revision": 1,
                    "payload_sha256": str(historical.payload_digest),
                }
            )
            unreachable_document["transitive_owner_refs"] = sorted(
                unreachable_document["transitive_owner_refs"],
                key=lambda item: (
                    item["kind"],
                    item["identity"],
                    item["revision"],
                    item["payload_sha256"],
                ),
            )
            unreachable = DirectContinuationCheckpoint(
                unreachable_document,
                _digest(unreachable_document),
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "exact complete Store closure",
            ):
                self._commit_checkpoint(
                    authority,
                    unreachable,
                    lease=lease,
                    command_id="checkpoint.unreachable-bypass",
                )

    def test_store_rejects_fabricated_pointer_in_exact_persisted_owner(self) -> None:
        authority = self._bind()
        lease = self.store.reissue_writer_lease(attest_current_principal())
        with self.store.direct_checkpoint_write_scope():
            checkpoint = self._checkpoint(authority)
            fabricated_document = deep_thaw(checkpoint.document)
            fabricated_document["causal_pointers"] = [
                {
                    "owner_ref": deep_thaw(checkpoint.document["strategy_root"]),
                    "json_pointer": "/fabricated",
                }
            ]
            fabricated = DirectContinuationCheckpoint(
                fabricated_document,
                _digest(fabricated_document),
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "does not resolve in its exact owner",
            ):
                self._commit_checkpoint(
                    authority,
                    fabricated,
                    lease=lease,
                    command_id="checkpoint.fabricated-pointer-bypass",
                )

    def _candidate_payload(self, authority, candidate_id: str):
        return deep_thaw(
            prepare_candidate_revision(
                authority=authority,
                candidate_id=candidate_id,
                proposal_kind="mathematical_statement",
                exact_statement="A bounded diagnostic statement remains open.",
                standing={
                    "status": "open",
                    "basis": "Focused Store-boundary fixture.",
                },
            ).document
        )

    def _commit_candidate(self, authority, payload, *, command_id: str):
        return self.store.commit_candidate_revision(
            executive_epoch_id=authority.executive_epoch_id,
            mission_id="mission.1",
            candidate_id=str(payload["candidate_id"]),
            payload=payload,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            dependency_heads={},
            a1_requirement=None,
            lease=self.store.reissue_writer_lease(attest_current_principal()),
            command_id=command_id,
            actor="direct-store-guard-test",
            expected_canonical_authority_digest=(
                authority.canonical_authority_digest
            ),
        )

    def test_store_binds_native_candidate_provenance_but_preserves_formal_route(self) -> None:
        authority = self._bind()

        wrong_epoch = self._candidate_payload(authority, "candidate.wrong-epoch")
        wrong_epoch["provenance"]["executive_epoch_id"] = "epoch.other"
        with self.assertRaisesRegex(
            StaleCommandError,
            "native provenance differs",
        ):
            self._commit_candidate(
                authority,
                wrong_epoch,
                command_id="candidate.wrong-epoch-bypass",
            )

        wrong_authority = self._candidate_payload(
            authority,
            "candidate.wrong-authority",
        )
        wrong_authority["provenance"][
            "executive_epoch_authority_sha256"
        ] = "0" * 64
        with self.assertRaisesRegex(
            StaleCommandError,
            "native provenance differs",
        ):
            self._commit_candidate(
                authority,
                wrong_authority,
                command_id="candidate.wrong-authority-bypass",
            )

        formal = self._candidate_payload(authority, "candidate.formal-route")
        formal["provenance"] = {
            "kind": "formal_attempt",
            "session_ref": {
                "session_id": "session.formal-route",
                "revision": 1,
                "digest_sha256": "1" * 64,
            },
            "attempt_ref": {
                "attempt_id": "attempt.formal-route",
                "digest_sha256": "2" * 64,
            },
        }
        outcome = self._commit_candidate(
            authority,
            formal,
            command_id="candidate.formal-route",
        )
        self.assertFalse(outcome.replayed)
        persisted = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.formal-route",
        )
        self.assertEqual(persisted["payload"]["provenance"], formal["provenance"])


if __name__ == "__main__":
    unittest.main()
