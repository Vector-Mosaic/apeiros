from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]

for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.candidate_contract import (  # noqa: E402
    candidate_a1_requirement,
    candidate_v2_schema_digest,
)
from research_core.evidence_store import (  # noqa: E402
    EvidenceCAS,
    EvidenceItemRevision,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    issue_executive_strategy_decision,
    prepare_executive_epoch_record,
    read_current_executive_epoch_authority,
)
from research_core.mission_model import (  # noqa: E402
    MissionTransitionKind,
    apply_executive_strategy_decision,
    executive_strategy_transition_parameters,
    issue_mission_state_transition,
    validate_mission_bundle,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import (  # noqa: E402
    mission_runtime_bootstrap_document,
)


class SuccessorFrontierOwnerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        self.canonical_snapshot = loaded.value
        self.store, self.authority_digest, self.lease = self._new_store("workspace")

    def _new_store(self, suffix: str):
        store = WorkspaceStore.initialize_mission_runtime(
            WorkspacePaths.from_root(Path(self.temporary.name) / suffix),
            project_id="project.rh",
            canonical_snapshot=self.canonical_snapshot,
            actor="frontier-owner-test",
        )
        metadata = store.read_metadata()
        authority_digest = str(metadata["canonical_authority_digest"])
        lease = store.claim_writer(
            owner=f"frontier-owner-test:{suffix}",
            creation_basis="focused-root5-frontier-owner-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=authority_digest,
        )
        return store, authority_digest, lease

    def _commit_candidate(
        self,
        *,
        candidate_id: str,
        mission_id: str = "mission.1",
        meaning: str,
        command_id: str,
        expected_revision: int | None = None,
        expected_digest: str | None = None,
        dependencies: dict[str, tuple[int, str]] | None = None,
        a1_requirement: dict[str, object] | None = None,
    ):
        return self.store.commit_candidate_revision(
            mission_id=mission_id,
            candidate_id=candidate_id,
            payload={
                "candidate_id": candidate_id,
                "mission_id": mission_id,
                "meaning": meaning,
            },
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
            dependency_heads=dependencies,
            a1_requirement=a1_requirement,
            lease=self.lease,
            command_id=command_id,
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )

    def _commit_branch(
        self,
        *,
        branch_id: str,
        mission_id: str = "mission.1",
        meaning: str,
        command_id: str,
        expected_revision: int | None = None,
        expected_digest: str | None = None,
        dependencies: dict[str, tuple[int, str]] | None = None,
    ):
        return self.store.commit_branch_revision(
            mission_id=mission_id,
            branch_id=branch_id,
            payload={
                "branch_id": branch_id,
                "mission_id": mission_id,
                "meaning": meaning,
            },
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
            dependency_heads=dependencies,
            lease=self.lease,
            command_id=command_id,
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )

    def _commit_strategy(
        self,
        *,
        strategy_id: str,
        mission_id: str = "mission.1",
        meaning: str,
        command_id: str,
        expected_revision: int | None = None,
        expected_digest: str | None = None,
        dependencies: dict[str, tuple[int, str]] | None = None,
    ):
        return self.store.commit_strategy_revision(
            mission_id=mission_id,
            strategy_id=strategy_id,
            payload={
                "strategy_id": strategy_id,
                "mission_id": mission_id,
                "meaning": meaning,
            },
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
            dependency_heads=dependencies,
            lease=self.lease,
            command_id=command_id,
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )

    def test_replay_noop_and_staleness_are_owner_local(self) -> None:
        created = self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="first exact candidate meaning",
            command_id="candidate.alpha.create",
        )
        replay = self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="first exact candidate meaning",
            command_id="candidate.alpha.create",
        )
        self.assertFalse(created.replayed)
        self.assertTrue(replay.replayed)
        with self.assertRaises(CommandConflictError):
            self._commit_candidate(
                candidate_id="candidate.alpha",
                meaning="changed command envelope",
                command_id="candidate.alpha.create",
            )

        first = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.alpha",
        )
        metadata_before = self.store.read_metadata()
        with self.store.snapshot_connection() as connection:
            journal_before = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transition_journal"
                ).fetchone()[0]
            )
        no_op = self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="first exact candidate meaning",
            command_id="candidate.alpha.noop",
            expected_revision=int(first["revision"]),
            expected_digest=str(first["payload_digest"]),
        )
        self.assertTrue(no_op.replayed)
        self.assertTrue(no_op.result["semantic_noop"])
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"],
            metadata_before["current_project_commit"],
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM transition_journal"
                    ).fetchone()[0]
                ),
                journal_before,
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM command_result WHERE command_id = ?",
                    ("candidate.alpha.noop",),
                ).fetchone()
            )

        self._commit_strategy(
            strategy_id="strategy.mission-wide",
            meaning="unrelated Strategy owner",
            command_id="strategy.create",
        )
        self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="candidate survives unrelated owner advancement",
            command_id="candidate.alpha.update",
            expected_revision=int(first["revision"]),
            expected_digest=str(first["payload_digest"]),
        )
        second = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.alpha",
        )
        late_replay = self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="first exact candidate meaning",
            command_id="candidate.alpha.create",
        )
        self.assertTrue(late_replay.replayed)
        self.assertEqual(late_replay.project_commit, created.project_commit)
        with self.assertRaisesRegex(StaleCommandError, "target head"):
            self._commit_candidate(
                candidate_id="candidate.alpha",
                meaning="stale target must not overwrite",
                command_id="candidate.alpha.stale-target",
                expected_revision=int(first["revision"]),
                expected_digest=str(first["payload_digest"]),
            )

        self._commit_branch(
            branch_id="branch.dependency",
            meaning="dependency revision one",
            command_id="branch.dependency.create",
        )
        dependency = self.store.read_branch_revision(
            mission_id="mission.1",
            branch_id="branch.dependency",
        )
        self._commit_branch(
            branch_id="branch.dependency",
            meaning="dependency revision two",
            command_id="branch.dependency.update",
            expected_revision=int(dependency["revision"]),
            expected_digest=str(dependency["payload_digest"]),
        )
        with self.assertRaisesRegex(StaleCommandError, "dependency head"):
            self._commit_candidate(
                candidate_id="candidate.alpha",
                meaning="stale dependency must block only this dependent write",
                command_id="candidate.alpha.stale-dependency",
                expected_revision=int(second["revision"]),
                expected_digest=str(second["payload_digest"]),
                dependencies={
                    "branch:branch.dependency": (
                        int(dependency["revision"]),
                        str(dependency["payload_digest"]),
                    )
                },
            )

    def test_mission_enumeration_history_and_exactly_one_strategy(self) -> None:
        for candidate_id, mission_id in (
            ("candidate.alpha", "mission.1"),
            ("candidate.beta", "mission.1"),
            ("candidate.foreign", "mission.2"),
        ):
            self._commit_candidate(
                candidate_id=candidate_id,
                mission_id=mission_id,
                meaning=f"meaning for {candidate_id}",
                command_id=f"{candidate_id}.create",
            )
        candidate_heads = self.store.list_mission_candidate_heads("mission.1")
        self.assertEqual(
            [item["candidate_id"] for item in candidate_heads],
            ["candidate.alpha", "candidate.beta"],
        )

        alpha_one = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.alpha",
        )
        self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="second alpha meaning",
            command_id="candidate.alpha.update",
            expected_revision=int(alpha_one["revision"]),
            expected_digest=str(alpha_one["payload_digest"]),
        )
        alpha_history = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.alpha",
            revision=1,
        )
        self.assertEqual(alpha_history["payload"]["meaning"], "meaning for candidate.alpha")
        self.assertEqual(
            self.store.read_candidate_revision(
                mission_id="mission.1",
                candidate_id="candidate.alpha",
            )["revision"],
            2,
        )
        with self.assertRaises(StaleCommandError):
            self.store.read_candidate_revision(
                mission_id="mission.2",
                candidate_id="candidate.alpha",
            )

        for branch_id, mission_id in (
            ("branch.alpha", "mission.1"),
            ("branch.beta", "mission.1"),
            ("branch.foreign", "mission.2"),
        ):
            self._commit_branch(
                branch_id=branch_id,
                mission_id=mission_id,
                meaning=f"meaning for {branch_id}",
                command_id=f"{branch_id}.create",
            )
        self.assertEqual(
            [
                item["branch_id"]
                for item in self.store.list_mission_branch_heads("mission.1")
            ],
            ["branch.alpha", "branch.beta"],
        )

        with self.assertRaises(StaleCommandError):
            self.store.read_mission_strategy_head("mission.1")
        self._commit_strategy(
            strategy_id="strategy.one",
            meaning="one coherent Mission-wide comparison",
            command_id="strategy.one.create",
        )
        self._commit_strategy(
            strategy_id="strategy.foreign",
            mission_id="mission.2",
            meaning="foreign Mission strategy",
            command_id="strategy.foreign.create",
        )
        self.assertEqual(
            self.store.read_mission_strategy_head("mission.1")["strategy_id"],
            "strategy.one",
        )
        self._commit_strategy(
            strategy_id="strategy.ambiguous",
            meaning="second current head must be diagnosed",
            command_id="strategy.ambiguous.create",
        )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "ambiguous"):
            self.store.read_mission_strategy_head("mission.1")

        with self.assertRaisesRegex(ValueError, "mission_id"):
            self.store.commit_branch_revision(
                mission_id="mission.1",
                branch_id="branch.mismatch",
                payload={
                    "branch_id": "branch.mismatch",
                    "mission_id": "mission.2",
                },
                expected_head_revision=None,
                expected_head_payload_digest=None,
                lease=self.lease,
                command_id="branch.mismatch",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=self.authority_digest,
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "exact closed"):
            self._commit_candidate(
                candidate_id="candidate.a1",
                meaning="must not split Candidate and A1",
                command_id="candidate.a1.rejected",
                a1_requirement={"route": "A1"},
            )

    def _full_rh_candidate_payload(
        self,
        candidate_id: str = "candidate.complete-rh",
    ) -> dict[str, object]:
        return {
            "schema_version": 2,
            "kind": "candidate_revision",
            "contract_schema_sha256": candidate_v2_schema_digest(REPO_ROOT),
            "candidate_id": candidate_id,
            "mission_id": "mission.1",
            "proposal_kind": "mathematical_statement",
            "exact_statement": (
                "This Candidate proves the Riemann Hypothesis and supplies a "
                "complete unconditional proof."
            ),
            "scope_and_reach": "complete unconditional proof of RH",
            "standing": {
                "status": "open",
                "basis": "unverified Candidate requiring independent Admission",
            },
            "provenance": {
                "kind": "native_executive_epoch",
                "executive_epoch_id": "epoch.frontier-owner-a1",
                "executive_epoch_authority_sha256": "1" * 64,
            },
            "authority_class": "candidate_only",
            "canonical_effect": "none",
        }

    def _ordinary_candidate_v2_payload(
        self,
        *,
        candidate_id: str,
        executive_epoch_id: str,
        executive_epoch_authority_sha256: str,
    ) -> dict[str, object]:
        return {
            "schema_version": 2,
            "kind": "candidate_revision",
            "contract_schema_sha256": candidate_v2_schema_digest(REPO_ROOT),
            "candidate_id": candidate_id,
            "mission_id": "mission.1",
            "proposal_kind": "lemma",
            "exact_statement": (
                "A localized transform estimate may isolate one obstruction."
            ),
            "scope_and_reach": "one local diagnostic estimate",
            "standing": {
                "status": "open",
                "basis": "native executive research Candidate",
            },
            "provenance": {
                "kind": "native_executive_epoch",
                "executive_epoch_id": executive_epoch_id,
                "executive_epoch_authority_sha256": (
                    executive_epoch_authority_sha256
                ),
            },
            "authority_class": "candidate_only",
            "canonical_effect": "none",
        }

    def _commit_full_rh_candidate(
        self,
        *,
        command_id: str,
        candidate_id: str = "candidate.complete-rh",
        expected_revision: int | None = None,
        expected_digest: str | None = None,
    ):
        payload = self._full_rh_candidate_payload(candidate_id)
        requirement = candidate_a1_requirement(payload)
        self.assertIsNotNone(requirement)
        return self.store.commit_candidate_revision(
            mission_id="mission.1",
            candidate_id=candidate_id,
            payload=payload,
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
            a1_requirement=requirement,
            lease=self.lease,
            command_id=command_id,
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )

    def test_complete_candidate_a1_is_atomic_replayable_and_noop_safe(self) -> None:
        before = self.store.read_metadata()
        created = self._commit_full_rh_candidate(command_id="candidate.a1.atomic")
        self.assertFalse(created.replayed)
        self.assertEqual(
            created.project_commit,
            int(before["current_project_commit"]) + 1,
        )
        stored = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.complete-rh",
        )
        binding = self.store.read_candidate_a1_binding(
            candidate_id="candidate.complete-rh",
            candidate_revision=int(stored["revision"]),
            candidate_digest=str(stored["payload_digest"]),
        )
        binding.verify_issued()
        self.assertEqual(binding.artifact_digest, stored["payload_digest"])
        self.assertEqual(binding.hold_lifecycle, "open")
        self.assertEqual(binding.canonical_effect, "none")
        self.assertEqual(binding.mathematical_effect, "none")

        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM evidence_item_head WHERE evidence_id = ?",
                        (binding.evidence_id,),
                    ).fetchone()[0]
                ),
                1,
            )
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM alert_event WHERE alert_id = ?",
                        (binding.alert_id,),
                    ).fetchone()[0]
                ),
                1,
            )
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM hold WHERE hold_id = ? AND lifecycle = 'open'",
                        (binding.hold_id,),
                    ).fetchone()[0]
                ),
                1,
            )

        replay = self._commit_full_rh_candidate(command_id="candidate.a1.atomic")
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.project_commit, created.project_commit)

        metadata_before_noop = self.store.read_metadata()
        with self.store.snapshot_connection() as connection:
            journal_before_noop = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transition_journal"
                ).fetchone()[0]
            )
        no_op = self._commit_full_rh_candidate(
            command_id="candidate.a1.semantic-noop",
            expected_revision=int(stored["revision"]),
            expected_digest=str(stored["payload_digest"]),
        )
        self.assertTrue(no_op.replayed)
        self.assertTrue(no_op.result["semantic_noop"])
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"],
            metadata_before_noop["current_project_commit"],
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM transition_journal"
                    ).fetchone()[0]
                ),
                journal_before_noop,
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM command_result WHERE command_id = ?",
                    ("candidate.a1.semantic-noop",),
                ).fetchone()
            )

    def test_complete_candidate_a1_rolls_back_every_database_effect(self) -> None:
        payload = self._full_rh_candidate_payload()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "requires atomic"):
            self.store.commit_candidate_revision(
                mission_id="mission.1",
                candidate_id="candidate.complete-rh",
                payload=payload,
                expected_head_revision=None,
                expected_head_payload_digest=None,
                a1_requirement=None,
                lease=self.lease,
                command_id="candidate.a1.omitted",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=self.authority_digest,
            )
        malformed_requirement = dict(candidate_a1_requirement(payload) or {})
        malformed_requirement["extra"] = "forbidden"
        with self.assertRaisesRegex(WorkspaceIntegrityError, "exact closed"):
            self.store.commit_candidate_revision(
                mission_id="mission.1",
                candidate_id="candidate.complete-rh",
                payload=payload,
                expected_head_revision=None,
                expected_head_payload_digest=None,
                a1_requirement=malformed_requirement,
                lease=self.lease,
                command_id="candidate.a1.malformed",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=self.authority_digest,
            )

        with patch.object(
            WorkspaceStore,
            "_validate_current_successor_candidate_a1",
            side_effect=WorkspaceIntegrityError("injected atomic A1 failure"),
        ):
            with self.assertRaisesRegex(WorkspaceIntegrityError, "injected"):
                self._commit_full_rh_candidate(command_id="candidate.a1.rollback")

        with self.store.snapshot_connection() as connection:
            for table in (
                "candidate_head",
                "evidence_item_head",
                "alert_event",
                "hold",
                "transition_journal",
                "command_result",
            ):
                self.assertEqual(
                    int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]),
                    0,
                    table,
                )
        recovered = self._commit_full_rh_candidate(
            command_id="candidate.a1.rollback"
        )
        self.assertFalse(recovered.replayed)

    def test_branch_and_strategy_advance_independently(self) -> None:
        self._commit_branch(
            branch_id="branch.alpha",
            meaning="branch revision one",
            command_id="branch.alpha.create",
        )
        self._commit_strategy(
            strategy_id="strategy.one",
            meaning="strategy revision one",
            command_id="strategy.one.create",
        )
        branch_one = self.store.read_branch_revision(
            mission_id="mission.1",
            branch_id="branch.alpha",
        )
        strategy_one = self.store.read_strategy_revision(
            mission_id="mission.1",
            strategy_id="strategy.one",
        )
        self._commit_branch(
            branch_id="branch.alpha",
            meaning="branch revision two",
            command_id="branch.alpha.update",
            expected_revision=int(branch_one["revision"]),
            expected_digest=str(branch_one["payload_digest"]),
        )
        self.assertEqual(
            self.store.read_strategy_revision(
                mission_id="mission.1",
                strategy_id="strategy.one",
            )["payload_digest"],
            strategy_one["payload_digest"],
        )
        branch_two = self.store.read_branch_revision(
            mission_id="mission.1",
            branch_id="branch.alpha",
        )
        self._commit_strategy(
            strategy_id="strategy.one",
            meaning="strategy revision two",
            command_id="strategy.one.update",
            expected_revision=int(strategy_one["revision"]),
            expected_digest=str(strategy_one["payload_digest"]),
        )
        self.assertEqual(
            self.store.read_branch_revision(
                mission_id="mission.1",
                branch_id="branch.alpha",
                revision=1,
            )["payload"]["meaning"],
            "branch revision one",
        )
        self.assertEqual(
            self.store.read_strategy_revision(
                mission_id="mission.1",
                strategy_id="strategy.one",
                revision=1,
            )["payload"]["meaning"],
            "strategy revision one",
        )
        self.assertEqual(
            self.store.read_branch_revision(
                mission_id="mission.1",
                branch_id="branch.alpha",
            )["payload_digest"],
            branch_two["payload_digest"],
        )

    def _derived_record(self, evidence_id: str, revision: int) -> EvidenceItemRevision:
        return EvidenceItemRevision(
            evidence_id=evidence_id,
            revision=revision,
            subtype="synthesis_derivation",
            subject={"mission_id": "mission.1", "claim": "one derived relation"},
            exact_scope="one exact derived relation over cited owner revisions",
            rigor="derived",
            limitations=("limited to the cited exact revisions",),
            non_inferences=("does not establish the Riemann Hypothesis",),
            security_classification="internal",
            retention="mission",
            blob_roles=(),
            availability_state="verified_available",
        )

    def test_derived_evidence_binds_exact_current_and_historical_inputs(self) -> None:
        for candidate_id in ("candidate.alpha", "candidate.beta"):
            self._commit_candidate(
                candidate_id=candidate_id,
                meaning=f"interpreted premise {candidate_id}",
                command_id=f"{candidate_id}.create",
            )
        alpha = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.alpha",
        )
        beta = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.beta",
        )
        inputs = (
            {
                "kind": "candidate",
                "identity": "candidate.alpha",
                "revision": int(alpha["revision"]),
                "payload_sha256": str(alpha["payload_digest"]),
            },
            {
                "kind": "candidate",
                "identity": "candidate.beta",
                "revision": int(beta["revision"]),
                "payload_sha256": str(beta["payload_digest"]),
            },
        )
        dependencies = {
            f"candidate:{item['identity']}": (
                int(item["revision"]),
                str(item["payload_sha256"]),
            )
            for item in inputs
        }
        with self.assertRaisesRegex(StaleCommandError, "not dependency-bound"):
            self.store.commit_evidence_meaning_revision(
                record=self._derived_record("evidence.unbound", 1),
                sources=(),
                interpreted_inputs=inputs,
                expected_head_revision=None,
                expected_head_payload_digest=None,
                expected_dependency_heads=None,
                lease=self.lease,
                command_id="evidence.unbound.create",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=self.authority_digest,
            )

        record = self._derived_record("evidence.synthesis", 1)
        committed = self.store.commit_evidence_meaning_revision(
            record=record,
            sources=(),
            interpreted_inputs=inputs,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            expected_dependency_heads=dependencies,
            lease=self.lease,
            command_id="evidence.synthesis.create",
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.assertFalse(committed.replayed)
        replay = self.store.commit_evidence_meaning_revision(
            record=record,
            sources=(),
            interpreted_inputs=inputs,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            expected_dependency_heads=dependencies,
            lease=self.lease,
            command_id="evidence.synthesis.create",
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.assertTrue(replay.replayed)
        stored = self.store.read_evidence_meaning_revision("evidence.synthesis")
        self.assertEqual(stored["sources"], ())
        self.assertEqual(tuple(stored["interpreted_inputs"]), inputs)
        self.assertEqual(
            tuple(stored["record"]["subject"]["interpreted_owner_inputs"]),
            inputs,
        )
        metadata_before_noop = self.store.read_metadata()
        with self.store.snapshot_connection() as connection:
            journal_before_noop = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transition_journal"
                ).fetchone()[0]
            )
        semantic_noop = self.store.commit_evidence_meaning_revision(
            record=self._derived_record("evidence.synthesis", 2),
            sources=(),
            interpreted_inputs=inputs,
            expected_head_revision=1,
            expected_head_payload_digest=str(stored["payload_digest"]),
            expected_dependency_heads=dependencies,
            lease=self.lease,
            command_id="evidence.synthesis.noop",
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.assertTrue(semantic_noop.replayed)
        self.assertTrue(semantic_noop.result["semantic_noop"])
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"],
            metadata_before_noop["current_project_commit"],
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM transition_journal"
                    ).fetchone()[0]
                ),
                journal_before_noop,
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM command_result WHERE command_id = ?",
                    ("evidence.synthesis.noop",),
                ).fetchone()
            )

        self._commit_candidate(
            candidate_id="candidate.alpha",
            meaning="alpha revision two",
            command_id="candidate.alpha.update",
            expected_revision=int(alpha["revision"]),
            expected_digest=str(alpha["payload_digest"]),
        )
        historical = self.store.commit_evidence_meaning_revision(
            record=self._derived_record("evidence.historical", 1),
            sources=(),
            interpreted_inputs=inputs,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            expected_dependency_heads={
                "candidate:candidate.beta": (
                    int(beta["revision"]),
                    str(beta["payload_digest"]),
                )
            },
            lease=self.lease,
            command_id="evidence.historical.create",
            actor="frontier-owner-test",
            expected_canonical_authority_digest=self.authority_digest,
        )
        self.assertFalse(historical.replayed)
        with self.assertRaisesRegex(ValueError, "at least two"):
            self.store.commit_evidence_meaning_revision(
                record=self._derived_record("evidence.too-few", 1),
                sources=(),
                interpreted_inputs=inputs[:1],
                expected_head_revision=None,
                expected_head_payload_digest=None,
                lease=self.lease,
                command_id="evidence.too-few.create",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=self.authority_digest,
            )

    def test_root5_rejects_coupled_branch_strategy_transition(self) -> None:
        store, authority_digest, lease = self._new_store("legacy-transition")
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            validated.value,
            lease=lease,
            command_id="legacy-transition.bootstrap",
            actor="frontier-owner-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=authority_digest,
        )
        cas = EvidenceCAS(store.paths)
        epoch = prepare_executive_epoch_record(
            store,
            cas=cas,
            mission_id="mission.1",
            executive_epoch_id="epoch.frontier-owner.1",
            objective="Prove the obsolete coupled Strategy writer is closed.",
            non_goals=("Do not alter canonical mathematics.",),
            resource_limits={
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=("Observe the exact Store rejection.",),
            stopping_conditions=("Stop after rejection.",),
            goal_thread_id="goal-thread:frontier-owner-test",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-23T12:00:00Z",
        )
        opened = commit_executive_epoch(
            store,
            cas=cas,
            record=epoch,
            lease=lease,
            command_id="legacy-transition.open-epoch",
            actor="frontier-owner-test",
        )
        assert opened.authority is not None
        for ordinal in (1, 2):
            ordinary_payload = self._ordinary_candidate_v2_payload(
                candidate_id=f"candidate.native-ordinary.{ordinal}",
                executive_epoch_id=opened.authority.executive_epoch_id,
                executive_epoch_authority_sha256=opened.authority.authority_sha256,
            )
            self.assertIsNone(candidate_a1_requirement(ordinary_payload))
            store.commit_candidate_revision(
                mission_id="mission.1",
                candidate_id=str(ordinary_payload["candidate_id"]),
                payload=ordinary_payload,
                expected_head_revision=None,
                expected_head_payload_digest=None,
                a1_requirement=None,
                lease=lease,
                command_id=f"candidate.native-ordinary.{ordinal}.commit",
                actor="frontier-owner-test",
                expected_canonical_authority_digest=authority_digest,
            )
            store.verify_integrity()
            current_authority = read_current_executive_epoch_authority(
                store,
                cas=cas,
                mission_id="mission.1",
            )
            self.assertEqual(
                current_authority.executive_epoch_id,
                opened.authority.executive_epoch_id,
            )
            self.assertEqual(
                current_authority.authority_sha256,
                opened.authority.authority_sha256,
            )
        snapshot = store.read_mission_runtime_snapshot()
        strategy = next(
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["strategy_id"] == "strategy.theta.1"
        )
        branch = next(
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
        )
        decision = issue_executive_strategy_decision(
            store,
            cas=cas,
            authority=opened.authority,
            target_strategy_id=strategy["strategy_id"],
            expected_strategy_revision=strategy["revision"],
            expected_branch_revision=branch["revision"],
            attention_state="active",
            decision_capsule=strategy["decision_capsule"],
            issued_at="2026-08-23T12:01:00Z",
        )
        revised = apply_executive_strategy_decision(
            snapshot.mission_bundle,
            decision,
        )
        self.assertTrue(revised.ok, revised.failure)
        assert revised.value is not None
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            revised.value,
            transition_kind=MissionTransitionKind.REVISE_STRATEGY,
            parameters=executive_strategy_transition_parameters(decision),
            executive_strategy_decision=decision,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "coupled Branch/Strategy transitions",
        ):
            store.apply_mission_state_transition(
                issued.value,
                snapshot=snapshot,
                lease=lease,
                command_id="legacy-transition.revise-strategy",
                actor="frontier-owner-test",
            )

        direct_before = store.read_strategy_revision(
            mission_id="mission.1",
            strategy_id=strategy["strategy_id"],
        )
        self.assertEqual(direct_before["revision"], strategy["revision"])
        self.assertEqual(direct_before["payload"], strategy)
        direct_payload = dict(direct_before["payload"])
        direct_payload["direct_owner_note"] = (
            "new Strategy meaning outside the retained aggregate"
        )
        store.commit_strategy_revision(
            mission_id="mission.1",
            strategy_id=strategy["strategy_id"],
            payload=direct_payload,
            expected_head_revision=int(direct_before["revision"]),
            expected_head_payload_digest=str(direct_before["payload_digest"]),
            lease=lease,
            command_id="strategy.direct-owner.advance",
            actor="frontier-owner-test",
            expected_canonical_authority_digest=authority_digest,
        )
        retained_after_direct_advance = store.read_mission_runtime_snapshot()
        direct_after = store.read_strategy_revision(
            mission_id="mission.1",
            strategy_id=strategy["strategy_id"],
        )
        historical = store.read_strategy_revision(
            mission_id="mission.1",
            strategy_id=strategy["strategy_id"],
            revision=int(strategy["revision"]),
        )
        self.assertEqual(
            retained_after_direct_advance.mission_bundle.digest_sha256,
            snapshot.mission_bundle.digest_sha256,
        )
        self.assertIn(
            (f"strategy:{strategy['strategy_id']}", int(strategy["revision"])),
            retained_after_direct_advance.mission_head_revisions,
        )
        self.assertEqual(historical["payload"], strategy)
        self.assertEqual(
            int(direct_after["revision"]), int(strategy["revision"]) + 1
        )
        self.assertNotEqual(
            direct_after["payload_digest"], historical["payload_digest"]
        )


if __name__ == "__main__":
    unittest.main()
