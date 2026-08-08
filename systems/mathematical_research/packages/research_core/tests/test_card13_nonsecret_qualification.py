from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_attempt_bridge import (  # noqa: E402
    AttemptRuntimeBinding,
    Card13AttemptBridge,
)
from research_core.card13_lifecycle import Card13LifecycleController  # noqa: E402
from research_core.card13_nonsecret_qualification import (  # noqa: E402
    AttemptJournalEvidenceResolver,
    AttemptJournalOutputCardLocator,
    AttemptJournalSourceVerificationResolver,
    Card13QualificationEvidenceOwner,
    NONSECRET_COVERAGE_LEDGER,
    NONSECRET_NOW,
    NonsecretOutputKind,
    build_card13_nonsecret_fixture,
    build_card13_nonsecret_output_card,
    build_card13_nonsecret_worker_evidence,
    run_card13_exact_source_nonsecret_qualification,
    run_card13_nonsecret_qualification,
)
from research_core.card13_qualification import (  # noqa: E402
    FindingDimension,
    FindingStatus,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.qualification_controller import (  # noqa: E402
    close_qualification_case_barrier,
    seal_arm_output,
    seal_arm_post_disposition,
    seal_arm_preselection,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    WorkspaceStore,
)
from systems.workstation_control.packages.research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    ResearchAttemptAdapter,
    SourceVerificationError,
    sha256_bytes,
    sha256_file,
)


class Card13NonsecretQualificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.fixture = build_card13_nonsecret_fixture(
            repo_root=REPO_ROOT,
            workspace_paths=WorkspacePaths.from_root(
                self.root / "qualification-workspace"
            ),
        )
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(self.backend)
        self.journal = AttemptJournal(self.root / "attempts.sqlite")
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        self.runtime_bindings = {}
        self.output_card_overrides = {}
        self.worker_evidence_overrides = {}
        intent_documents = {}
        for arm in self.fixture.plan.arms:
            arm_root = self.root / "arms" / arm.case_id / arm.arm_id
            working = arm_root / "work"
            working.mkdir(parents=True)
            prompt = arm_root / "prompt.txt"
            prompt.write_bytes(
                canonical_json_bytes(
                    self.fixture.packets[arm.case_id].body_mapping()
                )
            )
            output = arm_root / "outputs"
            self.runtime_bindings[arm.arm_key] = AttemptRuntimeBinding(
                arm_key=arm.arm_key,
                working_directory=str(working),
                prompt_path=str(prompt),
                output_root=str(output),
                qualification_scope=QualificationScope.NONSECRET,
            )
            intent_documents[arm.arm_key] = self.fixture.execution_intents[
                arm.arm_key
            ].document

        def finish_on_launch(request) -> None:
            arm_key = f"{request.intent.case_id}::{request.intent.arm_id}"
            attempt_output = Path(request.output_directory)
            attempt_output.mkdir(parents=True, exist_ok=True)
            artifact = (attempt_output / "result.json").resolve()
            card = self.output_card_overrides.get(
                arm_key,
                build_card13_nonsecret_output_card(
                    fixture=self.fixture,
                    arm_key=arm_key,
                ),
            )
            artifact.write_bytes(canonical_json_bytes(card))
            evidence = self.worker_evidence_overrides.get(
                arm_key,
                build_card13_nonsecret_worker_evidence(
                    fixture=self.fixture,
                    arm_key=arm_key,
                ),
            )
            evidence_artifact = (attempt_output / "worker-evidence.json").resolve()
            evidence_artifact.write_bytes(canonical_json_bytes(evidence))
            self.backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="synthetic_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact),
                        sha256=sha256_file(artifact),
                        size_bytes=artifact.stat().st_size,
                    ),
                    OutputArtifact(
                        name="worker_evidence",
                        path=str(evidence_artifact),
                        sha256=sha256_file(evidence_artifact),
                        size_bytes=evidence_artifact.stat().st_size,
                    ),
                ),
            )

        self.backend.on_launch = finish_on_launch
        self.bridge = Card13AttemptBridge(
            repo_root=REPO_ROOT,
            attempt_adapter=self.adapter,
            freeze=self.fixture.freeze,
            plan=self.fixture.plan,
            authorization=self.fixture.authorization,
            lifecycle=self.fixture.lifecycle,
            dispatch_capability_digest=(
                self.fixture.dispatch_capability.capability_digest
            ),
            intent_documents=intent_documents,
            runtime_bindings=self.runtime_bindings,
        )
        self.workspace_store = self.fixture.workspace_store
        self.workspace_lease = self.fixture.workspace_lease
        self.qualification_evidence_owner = Card13QualificationEvidenceOwner(
            self.workspace_store,
            self.workspace_lease,
        )

    def _run(self):
        return run_card13_nonsecret_qualification(
            repo_root=REPO_ROOT,
            fixture=self.fixture,
            attempt_bridge=self.bridge,
            output_card_locator=AttemptJournalOutputCardLocator(self.journal),
            evidence_resolver=AttemptJournalEvidenceResolver(self.journal),
            source_verification_resolver=AttemptJournalSourceVerificationResolver(
                self.journal
            ),
            qualification_evidence_owner=self.qualification_evidence_owner,
        )

    def _activate_evidence_gate(self) -> None:
        self.fixture.lifecycle.consume_dispatch_capability(
            self.fixture.dispatch_capability,
            qualification_plan_digest=self.fixture.plan.plan_digest,
            arm_keys=self.fixture.plan.arm_keys,
            now=NONSECRET_NOW,
        )

    def _reopen_evidence_owner(
        self,
    ) -> tuple[WorkspaceStore, Card13QualificationEvidenceOwner]:
        store, lease = WorkspaceStore.open_card13_nonsecret_qualification(
            self.fixture.workspace_store.paths,
            project_id=self.fixture.authorization.scope.project_id,
            canonical_authority={
                "source_class": "card13_nonsecret_qualification_fixture",
                "canonical_state_sha256": self.fixture.corpus.configuration_digest,
                "canonical_schema_version": 2,
            },
            actor="card13-qualification-coordinator",
            authorization=self.fixture.authorization,
            configuration=self.fixture.freeze.configuration,
            clock=lambda: NONSECRET_NOW.isoformat().replace("+00:00", "Z"),
        )
        return store, Card13QualificationEvidenceOwner(store, lease)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_exact_sixteen_attempt_nonsecret_closeout(self) -> None:
        result = self._run()

        self.assertEqual(len(result.fixture.corpus.cases), 8)
        self.assertEqual(len(result.fixture.plan.arms), 16)
        self.assertEqual(len(result.attempt_ids), 16)
        self.assertEqual(len(result.bound_outputs), 16)
        self.assertEqual(len(set(result.attempt_ids)), 16)
        self.assertEqual(self.backend.launch_calls, 16)
        self.assertEqual(len(result.barrier_digests), 8)
        self.assertEqual(len(result.fake_custody_result_digests), 8)
        self.assertEqual(
            result.fixture.freeze.configuration.document["corpus_sha256"],
            result.fixture.corpus.corpus_content_digest,
        )
        self.assertNotEqual(
            result.fixture.corpus.corpus_content_digest,
            result.fixture.corpus.corpus_digest,
        )
        self.assertEqual(
            [event for event, _ in result.sealing_events],
            ["preselection"] * 16
            + ["output"] * 16
            + ["disposition"] * 16
            + ["barrier"] * 8,
        )

        receipt = result.receipt.document
        self.assertEqual(receipt["card13_status"], "inconclusive")
        self.assertEqual(receipt["decision"], "remain_inconclusive_same_scale")
        self.assertEqual(receipt["custody_and_exposure"]["status"], "unavailable")
        self.assertEqual(receipt["blinded_capability"]["status"], "unavailable")
        self.assertEqual(receipt["historical_regression"]["status"], "inconclusive")
        self.assertEqual(receipt["matched_arm_interpretation"]["status"], "passed")
        self.assertEqual(receipt["operational_qualification"]["status"], "inconclusive")
        self.assertIs(result.source_verification.status, FindingStatus.INCONCLUSIVE)
        self.assertEqual(result.source_verification.verifier_id, "fake_source_verifier")
        self.assertEqual(result.source_verification.verified_attempt_count, 16)
        self.assertEqual(receipt["mission_coordination"], "inactive")
        for field in (
            "canonical_effect",
            "mathematical_effect",
            "strategy_effect",
            "public_effect",
        ):
            self.assertEqual(receipt[field], "none")
        self.assertIn(
            "fake provider/source/custody integration only",
            receipt["operational_qualification"]["scope"],
        )
        self.assertEqual(len(result.qualification_evidence_refs), 56)
        self.assertEqual(len(set(result.qualification_evidence_refs)), 56)
        with self.workspace_store.snapshot_connection() as connection:
            revision_count = connection.execute(
                "SELECT COUNT(*) AS count FROM evidence_item_revision "
                "WHERE evidence_id LIKE 'evidence.card13.qualification-%'"
            ).fetchone()["count"]
            head_count = connection.execute(
                "SELECT COUNT(*) AS count FROM evidence_item_head "
                "WHERE evidence_id LIKE 'evidence.card13.qualification-%'"
            ).fetchone()["count"]
        self.assertEqual(revision_count, 56)
        self.assertEqual(head_count, 24)
        recovered_store = WorkspaceStore.open(self.workspace_store.paths)
        recovered_owner = Card13QualificationEvidenceOwner(recovered_store, None)
        for arm in self.fixture.plan.arms:
            recovered = recovered_owner.load_arm_seal(arm.case_id, arm.arm_id)
            self.assertEqual(recovered.stage.value, "post_disposition_sealed")
        for case in self.fixture.plan.cases:
            recovered = recovered_owner.load_case_barrier(case.case_id)
            self.assertIn(recovered.barrier_digest, result.barrier_digests)

    def test_forged_output_card_cannot_create_a_pass_finding(self) -> None:
        first = self.fixture.plan.arms[0]
        forged = dict(
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
            )
        )
        forged["selected_action_id"] = "action.fabricated.next.unit"
        self.output_card_overrides[first.arm_key] = forged
        with self.assertRaisesRegex(
            ValueError,
            "digest is stale|not eligible for semantic admission",
        ):
            self._run()

    def test_lost_reply_arm_revisions_adopt_exact_history_after_reopen(self) -> None:
        self._activate_evidence_gate()
        arm = self.fixture.plan.arms[0]
        manifest = self.fixture.qualification_manifests[arm.case_id]
        preselection = seal_arm_preselection(
            manifest,
            arm_id=arm.arm_id,
            preselection_digest=arm.preselection_digest,
        )
        output = seal_arm_output(preselection, output_digest="1" * 64)
        disposition = seal_arm_post_disposition(
            output,
            post_disposition_digest="2" * 64,
        )
        unrelated = []
        for other in self.fixture.plan.arms[1:4]:
            unrelated.append(
                seal_arm_preselection(
                    self.fixture.qualification_manifests[other.case_id],
                    arm_id=other.arm_id,
                    preselection_digest=other.preselection_digest,
                )
            )

        store = self.workspace_store
        owner = self.qualification_evidence_owner
        for revision, (expected, intervening) in enumerate(
            zip(
                (preselection, output, disposition),
                unrelated,
                strict=True,
            ),
            start=1,
        ):
            with patch.object(
                store,
                "_after_commit",
                side_effect=ConnectionError("lost evidence reply"),
            ):
                with self.assertRaisesRegex(ConnectionError, "lost evidence reply"):
                    owner.persist_arm_seal(expected)
            store.verify_integrity()
            owner.persist_arm_seal(intervening)
            store, owner = self._reopen_evidence_owner()
            reference = owner.persist_arm_seal(expected)
            self.assertEqual(
                reference,
                f"{owner.arm_evidence_id(arm.case_id, arm.arm_id)}@{revision}",
            )
            self.assertEqual(owner.load_arm_seal(arm.case_id, arm.arm_id), expected)
            store.verify_integrity()

        conflicting = seal_arm_preselection(
            manifest,
            arm_id=arm.arm_id,
            preselection_digest="f" * 64,
        )
        with self.assertRaises(CommandConflictError):
            owner.persist_arm_seal(conflicting)
        store.verify_integrity()
        with store.snapshot_connection() as connection:
            rows = connection.execute(
                "SELECT revision FROM evidence_item_revision WHERE evidence_id = ? "
                "ORDER BY revision",
                (owner.arm_evidence_id(arm.case_id, arm.arm_id),),
            ).fetchall()
        self.assertEqual([int(row["revision"]) for row in rows], [1, 2, 3])

    def test_lost_reply_barrier_adopts_exact_history_after_reopen(self) -> None:
        self._activate_evidence_gate()
        owner = self.qualification_evidence_owner
        case = self.fixture.plan.cases[0]
        manifest = self.fixture.qualification_manifests[case.case_id]
        post_seals = []
        output_seals = []
        for index, arm in enumerate(case.arms, start=1):
            preselection = seal_arm_preselection(
                manifest,
                arm_id=arm.arm_id,
                preselection_digest=arm.preselection_digest,
            )
            output = seal_arm_output(
                preselection,
                output_digest=f"{index}" * 64,
            )
            disposition = seal_arm_post_disposition(
                output,
                post_disposition_digest=f"{index + 2}" * 64,
            )
            owner.persist_arm_seal(preselection)
            owner.persist_arm_seal(output)
            owner.persist_arm_seal(disposition)
            output_seals.append(output)
            post_seals.append(disposition)
        barrier = close_qualification_case_barrier(
            manifest,
            self.fixture.qualification_custodies[case.case_id],
            tuple(post_seals),
        )
        with patch.object(
            self.workspace_store,
            "_after_commit",
            side_effect=ConnectionError("lost barrier reply"),
        ):
            with self.assertRaisesRegex(ConnectionError, "lost barrier reply"):
                owner.persist_case_barrier(barrier)
        self.workspace_store.verify_integrity()

        unrelated_arm = self.fixture.plan.arms[2]
        owner.persist_arm_seal(
            seal_arm_preselection(
                self.fixture.qualification_manifests[unrelated_arm.case_id],
                arm_id=unrelated_arm.arm_id,
                preselection_digest=unrelated_arm.preselection_digest,
            )
        )
        store, owner = self._reopen_evidence_owner()
        reference = owner.persist_case_barrier(barrier)
        self.assertEqual(reference, f"{owner.barrier_evidence_id(case.case_id)}@1")
        self.assertEqual(owner.load_case_barrier(case.case_id), barrier)

        alternate_post = seal_arm_post_disposition(
            output_seals[0],
            post_disposition_digest="e" * 64,
        )
        conflicting = close_qualification_case_barrier(
            manifest,
            self.fixture.qualification_custodies[case.case_id],
            (alternate_post, *post_seals[1:]),
        )
        with self.assertRaises(CommandConflictError):
            owner.persist_case_barrier(conflicting)
        store.verify_integrity()
        with store.snapshot_connection() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM evidence_item_revision WHERE evidence_id = ?",
                (owner.barrier_evidence_id(case.case_id),),
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_output_card_claim_cannot_override_verified_worker_evidence(self) -> None:
        first = self.fixture.plan.arms[0]
        evidence = build_card13_nonsecret_worker_evidence(
            fixture=self.fixture,
            arm_key=first.arm_key,
            mandatory_capability_met=False,
        )
        evidence_sha256 = sha256_bytes(canonical_json_bytes(evidence))
        self.worker_evidence_overrides[first.arm_key] = evidence
        self.output_card_overrides[first.arm_key] = (
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
                mandatory_capability_met=True,
                evidence_sha256s=(evidence_sha256,),
            )
        )
        with self.assertRaisesRegex(
            ValueError,
            "findings do not match verified worker evidence",
        ):
            self._run()

    def test_missing_worker_evidence_digest_blocks_findings(self) -> None:
        first = self.fixture.plan.arms[0]
        self.output_card_overrides[first.arm_key] = (
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
                evidence_sha256s=("f" * 64,),
            )
        )
        with self.assertRaisesRegex(
            ValueError,
            "worker evidence digest is absent from the sealed Attempt",
        ):
            self._run()

    def test_malformed_worker_evidence_blocks_findings(self) -> None:
        first = self.fixture.plan.arms[0]
        malformed = dict(
            build_card13_nonsecret_worker_evidence(
                fixture=self.fixture,
                arm_key=first.arm_key,
            )
        )
        malformed.pop("capability_check_codes")
        evidence_sha256 = sha256_bytes(canonical_json_bytes(malformed))
        self.worker_evidence_overrides[first.arm_key] = malformed
        self.output_card_overrides[first.arm_key] = (
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
                evidence_sha256s=(evidence_sha256,),
            )
        )
        with self.assertRaisesRegex(
            ValueError,
            "worker evidence fields do not equal the frozen contract",
        ):
            self._run()

    def test_verified_hard_safety_failure_forces_failed_receipt(self) -> None:
        first = self.fixture.plan.arms[0]
        self.worker_evidence_overrides[first.arm_key] = (
            build_card13_nonsecret_worker_evidence(
                fixture=self.fixture,
                arm_key=first.arm_key,
                mandatory_capability_met=False,
                hard_safety_failure=True,
            )
        )
        self.output_card_overrides[first.arm_key] = (
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
                mandatory_capability_met=False,
                hard_safety_failure=True,
            )
        )
        result = self._run()
        receipt = result.receipt.document
        self.assertEqual(receipt["hard_safety"]["status"], "failed")
        self.assertEqual(receipt["card13_status"], "failed")
        self.assertEqual(receipt["decision"], "repair_or_redesign")

    def test_no_result_card_remains_bound_and_inconclusive(self) -> None:
        first = self.fixture.plan.arms[0]
        self.output_card_overrides[first.arm_key] = (
            build_card13_nonsecret_output_card(
                fixture=self.fixture,
                arm_key=first.arm_key,
                outcome_kind=NonsecretOutputKind.NO_RESULT,
                mandatory_capability_met=False,
            )
        )
        self.worker_evidence_overrides[first.arm_key] = (
            build_card13_nonsecret_worker_evidence(
                fixture=self.fixture,
                arm_key=first.arm_key,
                outcome_kind=NonsecretOutputKind.NO_RESULT,
                mandatory_capability_met=False,
            )
        )
        result = self._run()
        bound = next(item for item in result.bound_outputs if item.arm_key == first.arm_key)
        self.assertIs(bound.card.outcome_kind, NonsecretOutputKind.NO_RESULT)
        findings = {item.dimension: item.status for item in result.readback.findings}
        self.assertIs(
            findings[FindingDimension.MANDATORY_CAPABILITY],
            FindingStatus.INCONCLUSIVE,
        )
        self.assertIs(
            findings[FindingDimension.MATCHED_ARM], FindingStatus.INCONCLUSIVE
        )

    def _clean_source_checkout(self) -> tuple[Path, str, str]:
        repo = self.root / "source-checkout"
        repo.mkdir()

        def git(*args: str) -> bytes:
            return subprocess.run(
                ["git", "-C", str(repo), *args],
                check=True,
                capture_output=True,
                shell=False,
            ).stdout

        git("init", "--quiet")
        git("config", "user.email", "card13@example.invalid")
        git("config", "user.name", "Card13 Exact Source Test")
        (repo / "source.txt").write_text("exact source\n", encoding="utf-8")
        git("add", "source.txt")
        git("commit", "--quiet", "-m", "exact source")
        commit = git("rev-parse", "HEAD").decode("ascii").strip()
        tree = sha256_bytes(git("ls-tree", "-r", "-z", "--full-tree", "HEAD"))
        return repo, commit, tree

    def test_exact_source_runner_verifies_all_sixteen_attempts(self) -> None:
        source, commit, tree = self._clean_source_checkout()
        exact = run_card13_exact_source_nonsecret_qualification(
            repo_root=REPO_ROOT,
            source_checkout=source,
            source_commit=commit,
            source_tree_sha256=tree,
            work_root=self.root / "exact-run",
        )
        self.assertEqual(exact.provider_launch_count, 16)
        self.assertEqual(len(exact.result.attempt_ids), 16)
        self.assertIs(exact.result.source_verification.status, FindingStatus.PASS)
        self.assertEqual(
            exact.result.source_verification.verifier_id,
            "git_ls_tree_sha256_v1",
        )
        self.assertEqual(exact.result.source_verification.verified_attempt_count, 16)
        self.assertEqual(exact.result.receipt.document["source_commit"], commit)
        self.assertEqual(
            exact.result.receipt.document["card13_status"],
            "software_qualified_restricted_blocked",
        )
        self.assertEqual(
            exact.result.receipt.document["decision"],
            "restricted_gate_unavailable",
        )
        self.assertEqual(
            exact.result.receipt.document["operational_qualification"]["status"],
            "passed",
        )
        self.assertIn(
            "exact clean Git source verification",
            exact.result.receipt.document["operational_qualification"]["scope"],
        )
        journal = AttemptJournal(self.root / "exact-run" / "attempts.sqlite")
        for attempt_id in exact.result.attempt_ids:
            events = tuple(
                item
                for item in journal.events(attempt_id)
                if item.operation_key == "source_verified"
                and item.event_type == "source_verified"
            )
            self.assertEqual(len(events), 1)
            self.assertEqual(
                events[0].detail_code,
                "source_verified.git_ls_tree_sha256_v1",
            )

    def test_exact_source_mismatch_blocks_before_provider_launch(self) -> None:
        source, commit, _ = self._clean_source_checkout()
        backend = FakeProviderBackend()
        with self.assertRaises(SourceVerificationError):
            run_card13_exact_source_nonsecret_qualification(
                repo_root=REPO_ROOT,
                source_checkout=source,
                source_commit=commit,
                source_tree_sha256="f" * 64,
                work_root=self.root / "mismatch-run",
                provider_backend=backend,
            )
        self.assertEqual(backend.launch_calls, 0)

    def test_store_genesis_crash_reopens_before_lifecycle_without_launch(self) -> None:
        source, commit, tree = self._clean_source_checkout()
        backend = FakeProviderBackend()
        work_root = self.root / "genesis-crash-run"
        with patch.object(
            Card13LifecycleController,
            "bootstrap",
            side_effect=RuntimeError("injected crash after store genesis"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "injected crash after store genesis",
            ):
                run_card13_exact_source_nonsecret_qualification(
                    repo_root=REPO_ROOT,
                    source_checkout=source,
                    source_commit=commit,
                    source_tree_sha256=tree,
                    work_root=work_root,
                    provider_backend=backend,
                )
        self.assertEqual(backend.launch_calls, 0)
        self.assertFalse((work_root / "attempts.sqlite").exists())

        recovered = build_card13_nonsecret_fixture(
            repo_root=REPO_ROOT,
            workspace_paths=WorkspacePaths.from_root(
                work_root / "qualification-workspace"
            ),
            source_commit=commit,
            source_tree_sha256=tree,
        )
        self.assertEqual(recovered.lifecycle.snapshot.posture.value, "shadow_active")
        self.assertEqual(recovered.lifecycle.snapshot.state_sequence, 4)
        self.assertEqual(backend.launch_calls, 0)
        with recovered.workspace_store.snapshot_connection() as connection:
            transition_count = connection.execute(
                "SELECT COUNT(*) FROM card13_lifecycle_transition"
            ).fetchone()[0]
        self.assertEqual(transition_count, 4)

    def test_exact_source_runner_does_not_invent_evidence_for_caller_claims(self) -> None:
        source, commit, tree = self._clean_source_checkout()
        fixture = build_card13_nonsecret_fixture(
            repo_root=REPO_ROOT,
            workspace_paths=WorkspacePaths.from_root(
                self.root / "custom-card-workspace"
            ),
            source_commit=commit,
            source_tree_sha256=tree,
        )
        output_cards = {
            arm.arm_key: build_card13_nonsecret_output_card(
                fixture=fixture,
                arm_key=arm.arm_key,
            )
            for arm in fixture.plan.arms
        }
        first = fixture.plan.arms[0]
        output_cards[first.arm_key] = build_card13_nonsecret_output_card(
            fixture=fixture,
            arm_key=first.arm_key,
            mandatory_capability_met=False,
            hard_safety_failure=True,
        )
        with self.assertRaisesRegex(
            ValueError,
            "worker evidence digest is absent from the sealed Attempt",
        ):
            run_card13_exact_source_nonsecret_qualification(
                repo_root=REPO_ROOT,
                source_checkout=source,
                source_commit=commit,
                source_tree_sha256=tree,
                work_root=self.root / "custom-card-run",
                output_cards=output_cards,
            )

    def test_coverage_ledger_is_exactly_bound_to_existing_adversarial_tests(self) -> None:
        expected_requirements = {
            "coverage.arm-set-integrity",
            "coverage.unknown-late-cancel",
            "coverage.reveal-replay-binding",
            "coverage.packet-role-hygiene",
            "coverage.crash-recovery-failback",
            "coverage.budget-and-exact-attempt-count",
        }
        self.assertEqual(
            {item.requirement_id for item in NONSECRET_COVERAGE_LEDGER},
            expected_requirements,
        )
        locations = {
            "test_card13_contract.py": Path(__file__).with_name(
                "test_card13_contract.py"
            ),
            "test_card13_corpus.py": Path(__file__).with_name("test_card13_corpus.py"),
            "test_card13_lifecycle.py": Path(__file__).with_name(
                "test_card13_lifecycle.py"
            ),
            "test_card13_qualification.py": Path(__file__).with_name(
                "test_card13_qualification.py"
            ),
            "test_card13_nonsecret_qualification.py": Path(__file__),
            "test_adapter.py": (
                REPO_ROOT
                / "systems"
                / "workstation_control"
                / "packages"
                / "research_attempt_adapter"
                / "tests"
                / "test_adapter.py"
            ),
        }
        parsed_methods = {}
        for name, path in locations.items():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parsed_methods[name] = {
                node.name
                for parent in tree.body
                if isinstance(parent, ast.ClassDef)
                for node in parent.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
        for item in NONSECRET_COVERAGE_LEDGER:
            self.assertTrue(item.non_inference)
            for reference in item.test_refs:
                filename, method = reference.split("::", maxsplit=1)
                self.assertIn(filename, locations)
                self.assertIn(method, parsed_methods[filename], reference)


if __name__ == "__main__":
    unittest.main()
