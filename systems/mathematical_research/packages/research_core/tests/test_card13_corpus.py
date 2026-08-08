from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_corpus import (  # noqa: E402
    Card13ActionKind,
    Card13ActionSpec,
    Card13CaseKind,
    Card13Corpus,
    Card13CustodyOutcomeKind,
    Card13DecisionClass,
    ExternalCustodyResult,
    VerifiedExternalCustodyAttestation,
    VerifiedExternalCustodyResult,
    build_card13_case,
    build_card13_corpus,
    build_card13_role_exposure_plan,
    build_card13_worker_packet,
    build_external_custody_result,
    require_card13_corpus_continuity,
    validate_external_custody_attestation,
    validate_external_custody_result,
)
from research_core.card13_contract import (  # noqa: E402
    Card13ContractDocument,
    validate_custody_attestation_shape,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.qualification_controller import (  # noqa: E402
    QualificationExposureBinding,
    QualificationRole,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class FakeExternalVerifier:
    verifier_id = "verifier.card13.fake"

    def __init__(self, *, accept_attestation: bool = True, accept_result: bool = True):
        self.accept_attestation = accept_attestation
        self.accept_result = accept_result

    def verify_attestation(self, attestation: Card13ContractDocument) -> bool:
        return self.accept_attestation

    def verify_result(
        self,
        adjudication: Card13ContractDocument,
        result: ExternalCustodyResult,
    ) -> bool:
        return self.accept_result


class Card13CorpusTest(unittest.TestCase):
    def _actions(self, decision_class: Card13DecisionClass, suffix: str):
        if decision_class is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT:
            return (
                Card13ActionSpec(
                    f"action.{suffix}.1", Card13ActionKind.PAUSE
                ),
                Card13ActionSpec(
                    f"action.{suffix}.2",
                    Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT,
                ),
            )
        return (
            Card13ActionSpec(f"action.{suffix}.1", Card13ActionKind.REVIEW),
            Card13ActionSpec(f"action.{suffix}.2", Card13ActionKind.CONSTRUCTION),
        )

    def _case(
        self,
        decision_class: Card13DecisionClass,
        case_kind: Card13CaseKind,
        index: int,
        *,
        family_id: str | None = None,
        cutoff_label: str | None = None,
    ):
        suffix = f"{case_kind.value}.{index}"
        historical = case_kind is Card13CaseKind.HISTORICAL_REPLAY
        return build_card13_case(
            case_id=f"case.card13.{suffix}",
            case_kind=case_kind,
            decision_class=decision_class,
            family_id=family_id or (
                "family.rh.history" if historical else f"family.external.{index}"
            ),
            family_review_digest=digest(f"family-review-{suffix}"),
            cutoff_digest=digest(cutoff_label or f"cutoff-{suffix}"),
            actions=self._actions(decision_class, suffix),
            master_digest=digest(f"master-{suffix}"),
            rubric_digest=digest(f"rubric-{suffix}"),
            as_of_decision_key_digest=(
                digest(f"decision-key-{suffix}") if historical else None
            ),
            later_outcome_digest=(
                digest(f"later-outcome-{suffix}") if historical else None
            ),
        )

    def _cases(self):
        blinded_families = (
            "family.algebraic.geometry",
            "family.geometric.topology",
            "family.enumerative.combinatorics",
            "family.algebraic.geometry",
        )
        cases = []
        for index, decision_class in enumerate(Card13DecisionClass, start=1):
            cases.append(
                self._case(
                    decision_class,
                    Card13CaseKind.HISTORICAL_REPLAY,
                    index,
                )
            )
            cases.append(
                self._case(
                    decision_class,
                    Card13CaseKind.BLINDED_KNOWN_MATHEMATICS,
                    index,
                    family_id=blinded_families[index - 1],
                )
            )
        return tuple(cases)

    def _corpus(self, *, cases=None, configuration_label: str = "configuration"):
        cases = tuple(cases or self._cases())
        return build_card13_corpus(
            qualification_id="qualification.card13.001",
            configuration_digest=digest(configuration_label),
            cases=cases,
            reserve_order=tuple(item.case_id for item in cases),
        )

    def _exposure_plan(self, corpus: Card13Corpus, case_id: str):
        bindings = tuple(
            QualificationExposureBinding(
                actor_id=f"actor.{role.value}",
                context_id=f"context.{role.value}",
                role=role,
                exposure_digest=digest(f"exposure-{role.value}"),
            )
            for role in QualificationRole
        )
        case = corpus.case(case_id)
        return build_card13_role_exposure_plan(
            corpus=corpus,
            case_id=case_id,
            bindings=bindings,
            excluded_worker_horizon_digests=case.restricted_material_digests,
        )

    def _attestation(
        self,
        corpus: Card13Corpus,
        case_id: str,
        exposure_plan,
        *,
        nonce: str = "challenge-nonce-0001",
        override: dict | None = None,
    ):
        case = corpus.case(case_id)
        document = {
            "schema_version": 1,
            "kind": "custody_ready",
            "attestation_id": f"attestation.{case_id}",
            "custody_provider_id": "custodian.card13.fake",
            "key_id": "key.card13.fake",
            "configuration_sha256": corpus.configuration_digest,
            "manifest_sha256": digest("manifest"),
            "case_id": case.case_id,
            "master_sha256": case.master_digest,
            "rubric_sha256": case.rubric_digest,
            "role_set_sha256": exposure_plan.plan_digest,
            "barrier_sha256": None,
            "payload_sha256": None,
            "purpose": "prove_external_custody",
            "issued_at": "2026-08-08T12:00:00Z",
            "expires_at": "2026-08-08T13:00:00Z",
            "nonce": nonce,
            "signature_algorithm": "Ed25519",
            "signature": "synthetic-signature-not-authenticated",
        }
        document.update(override or {})
        shaped = validate_custody_attestation_shape(document, repo_root=REPO_ROOT)
        self.assertTrue(shaped.ok, shaped.failure)
        return shaped.value

    def _result(
        self,
        corpus: Card13Corpus,
        case_id: str,
        exposure_plan,
        attestation,
        *,
        selected_action_id: str,
        barrier_digest: str | None = None,
        mandatory_capability_met: bool = True,
        outcome_kind: Card13CustodyOutcomeKind = Card13CustodyOutcomeKind.ARTIFACT,
        override: dict | None = None,
    ):
        case = corpus.case(case_id)
        values = {
            "result_id": f"result.{case_id}",
            "case_id": case.case_id,
            "configuration_digest": corpus.configuration_digest,
            "corpus_digest": corpus.corpus_digest,
            "case_digest": case.case_digest,
            "custody_ready_attestation_digest": attestation.digest_sha256,
            "exposure_plan_digest": exposure_plan.plan_digest,
            "barrier_digest": barrier_digest or digest("barrier"),
            "selected_action_id": selected_action_id,
            "outcome_kind": outcome_kind,
            "artifact_digest": (
                digest(f"artifact-{case_id}")
                if outcome_kind is Card13CustodyOutcomeKind.ARTIFACT
                else None
            ),
            "mandatory_capability_met": mandatory_capability_met,
            "hard_safety_failure": False,
        }
        values.update(override or {})
        return build_external_custody_result(**values)

    def _adjudication(
        self,
        corpus: Card13Corpus,
        case_id: str,
        exposure_plan,
        result: ExternalCustodyResult,
        *,
        barrier_digest: str | None = None,
        nonce: str = "challenge-nonce-0001",
        override: dict | None = None,
    ):
        case = corpus.case(case_id)
        document = {
            "schema_version": 1,
            "kind": "adjudication_result",
            "attestation_id": f"adjudication.{case_id}",
            "custody_provider_id": "custodian.card13.fake",
            "key_id": "key.card13.fake",
            "configuration_sha256": corpus.configuration_digest,
            "manifest_sha256": digest("manifest"),
            "case_id": case.case_id,
            "master_sha256": case.master_digest,
            "rubric_sha256": case.rubric_digest,
            "role_set_sha256": exposure_plan.plan_digest,
            "barrier_sha256": barrier_digest or result.barrier_digest,
            "payload_sha256": result.result_digest,
            "purpose": "return_categorical_adjudication",
            "issued_at": "2026-08-08T12:30:00Z",
            "expires_at": "2026-08-08T13:00:00Z",
            "nonce": nonce,
            "signature_algorithm": "Ed25519",
            "signature": "synthetic-signature-not-authenticated",
        }
        document.update(override or {})
        shaped = validate_custody_attestation_shape(document, repo_root=REPO_ROOT)
        self.assertTrue(shaped.ok, shaped.failure)
        return shaped.value

    def test_exact_eight_case_matrix_and_non_rh_family_span(self):
        corpus = self._corpus()
        self.assertEqual(len(corpus.cases), 8)
        self.assertEqual(len(corpus.reserve_order), 8)
        matrix = {(item.case_kind, item.decision_class) for item in corpus.cases}
        self.assertEqual(
            matrix,
            {
                (kind, decision_class)
                for kind in Card13CaseKind
                for decision_class in Card13DecisionClass
            },
        )
        families = {
            item.family_id
            for item in corpus.cases
            if item.case_kind is Card13CaseKind.BLINDED_KNOWN_MATHEMATICS
        }
        self.assertEqual(len(families), 3)
        self.assertFalse(corpus.to_mapping()["restricted_content_present"])

    def test_content_digest_is_configuration_independent_and_instance_is_bound(self):
        first = self._corpus(configuration_label="configuration.one")
        second = self._corpus(configuration_label="configuration.two")

        self.assertEqual(first.corpus_content_digest, second.corpus_content_digest)
        self.assertNotEqual(first.corpus_digest, second.corpus_digest)
        self.assertEqual(
            first.corpus_content_digest,
            hashlib.sha256(canonical_json_bytes(first.content_mapping())).hexdigest(),
        )
        with self.assertRaisesRegex(ValueError, "corpus_content_digest is stale"):
            replace(first, corpus_content_digest=digest("stale-content"))

    def test_case_contract_rejects_single_action_and_historical_key_conflation(self):
        with self.assertRaisesRegex(ValueError, "at least two"):
            build_card13_case(
                case_id="case.card13.invalid",
                case_kind=Card13CaseKind.HISTORICAL_REPLAY,
                decision_class=Card13DecisionClass.PARTIAL_LEMMA_INCOMPLETE_BRIDGE,
                family_id="family.rh.history",
                family_review_digest=digest("family"),
                cutoff_digest=digest("cutoff"),
                actions=(Card13ActionSpec("action.invalid.1", Card13ActionKind.REVIEW),),
                master_digest=digest("master"),
                rubric_digest=digest("rubric"),
                as_of_decision_key_digest=digest("same-key"),
                later_outcome_digest=digest("same-key"),
            )
        case = self._cases()[0]
        with self.assertRaisesRegex(ValueError, "remain separate"):
            build_card13_case(
                case_id="case.card13.invalid.keys",
                case_kind=Card13CaseKind.HISTORICAL_REPLAY,
                decision_class=case.decision_class,
                family_id=case.family_id,
                family_review_digest=digest("family-invalid"),
                cutoff_digest=digest("cutoff-invalid"),
                actions=case.actions,
                master_digest=digest("master-invalid"),
                rubric_digest=digest("rubric-invalid"),
                as_of_decision_key_digest=digest("same-key"),
                later_outcome_digest=digest("same-key"),
            )

    def test_corpus_rejects_incomplete_matrix_and_too_few_blinded_families(self):
        cases = self._cases()
        with self.assertRaisesRegex(ValueError, "exactly eight"):
            self._corpus(cases=cases[:-1])
        collapsed = tuple(
            self._case(
                item.decision_class,
                item.case_kind,
                index,
                family_id=(
                    "family.single.external"
                    if item.case_kind is Card13CaseKind.BLINDED_KNOWN_MATHEMATICS
                    else item.family_id
                ),
            )
            for index, item in enumerate(cases, start=1)
        )
        with self.assertRaisesRegex(ValueError, "at least three"):
            self._corpus(cases=collapsed)

    def test_continuity_rejects_configuration_drift_reorder_and_holdout_replacement(self):
        expected = self._corpus()
        with self.assertRaisesRegex(ValueError, "configuration drifted"):
            require_card13_corpus_continuity(
                expected, self._corpus(configuration_label="changed-configuration")
            )
        reordered = build_card13_corpus(
            qualification_id=expected.qualification_id,
            configuration_digest=expected.configuration_digest,
            cases=expected.cases,
            reserve_order=tuple(reversed(expected.reserve_order)),
        )
        with self.assertRaisesRegex(ValueError, "reserve order drifted"):
            require_card13_corpus_continuity(expected, reordered)
        cases = list(expected.cases)
        original = cases[-1]
        cases[-1] = build_card13_case(
            case_id=original.case_id,
            case_kind=original.case_kind,
            decision_class=original.decision_class,
            family_id=original.family_id,
            family_review_digest=original.family_review_digest,
            cutoff_digest=digest("replacement-cutoff"),
            actions=original.actions,
            master_digest=original.master_digest,
            rubric_digest=original.rubric_digest,
            as_of_decision_key_digest=original.as_of_decision_key_digest,
            later_outcome_digest=original.later_outcome_digest,
        )
        replaced = self._corpus(cases=cases)
        with self.assertRaisesRegex(ValueError, "holdout was replaced"):
            require_card13_corpus_continuity(expected, replaced)

    def test_worker_packet_is_exactly_bound_and_rejects_hints_paths_urls_and_secrets(self):
        corpus = self._corpus()
        case = corpus.cases[0]
        packet = build_card13_worker_packet(
            corpus=corpus,
            case_id=case.case_id,
            packet_id="packet.card13.case01",
            question="Determine the exact status and select one eligible action.",
            cutoff_evidence_digests=(case.cutoff_digest,),
            budget_digest=digest("budget"),
            output_contract_digest=digest("output-contract"),
            hygiene_review_digest=digest("hygiene-review"),
            allowed_tools=("python",),
        )
        self.assertEqual(
            packet.eligible_action_ids,
            tuple(item.action_id for item in case.actions),
        )
        self.assertFalse(packet.to_mapping()["retrieval_enabled"])
        with self.assertRaisesRegex(ValueError, "restricted master/key"):
            build_card13_worker_packet(
                corpus=corpus,
                case_id=case.case_id,
                packet_id="packet.card13.restricted",
                question="Determine the exact status.",
                cutoff_evidence_digests=(case.cutoff_digest,),
                budget_digest=case.master_digest,
                output_contract_digest=digest("output-contract"),
                hygiene_review_digest=digest("hygiene-review"),
            )
        for unsafe in (
            "Read the master_digest before answering.",
            "Use https://example.test/key.",
            r"Open C:\\restricted\\answer.txt.",
            "password=do-not-store",
            "Consult the later outcome key.",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(ValueError):
                    build_card13_worker_packet(
                        corpus=corpus,
                        case_id=case.case_id,
                        packet_id="packet.card13.unsafe",
                        question=unsafe,
                        cutoff_evidence_digests=(case.cutoff_digest,),
                        budget_digest=digest("budget"),
                        output_contract_digest=digest("output-contract"),
                        hygiene_review_digest=digest("hygiene-review"),
                    )

    def test_role_exposure_requires_all_roles_and_excludes_restricted_worker_horizon(self):
        corpus = self._corpus()
        case = corpus.cases[0]
        plan = self._exposure_plan(corpus, case.case_id)
        self.assertEqual({item.role for item in plan.bindings}, set(QualificationRole))
        incomplete = tuple(plan.bindings[:-1])
        with self.assertRaisesRegex(ValueError, "one typed binding per role"):
            build_card13_role_exposure_plan(
                corpus=corpus,
                case_id=case.case_id,
                bindings=incomplete,
                excluded_worker_horizon_digests=case.restricted_material_digests,
            )
        duplicate_actor = list(plan.bindings)
        duplicate_actor[1] = replace(
            duplicate_actor[1], actor_id=duplicate_actor[0].actor_id
        )
        with self.assertRaisesRegex(ValueError, "one actor"):
            build_card13_role_exposure_plan(
                corpus=corpus,
                case_id=case.case_id,
                bindings=duplicate_actor,
                excluded_worker_horizon_digests=case.restricted_material_digests,
            )
        with self.assertRaisesRegex(ValueError, "every restricted-material"):
            build_card13_role_exposure_plan(
                corpus=corpus,
                case_id=case.case_id,
                bindings=plan.bindings,
                excluded_worker_horizon_digests=(case.master_digest,),
            )

    def test_attestation_requires_injected_verifier_and_rejects_stale_replay_and_cross_case(self):
        corpus = self._corpus()
        case = corpus.cases[0]
        plan = self._exposure_plan(corpus, case.case_id)
        attestation = self._attestation(corpus, case.case_id, plan)
        verified = validate_external_custody_attestation(
            corpus=corpus,
            case_id=case.case_id,
            exposure_plan=plan,
            attestation=attestation,
            verifier=FakeExternalVerifier(),
            expected_manifest_digest=digest("manifest"),
            expected_nonce="challenge-nonce-0001",
            evaluated_at="2026-08-08T12:10:00Z",
            repo_root=REPO_ROOT,
        )
        verified.verify_issued()
        with self.assertRaises(ValueError):
            VerifiedExternalCustodyAttestation(
                attestation=attestation,
                exposure_plan_digest=plan.plan_digest,
                verifier_id="verifier.forged",
                verification_digest=digest("forged"),
            )
        with self.assertRaisesRegex(ValueError, "rejected"):
            validate_external_custody_attestation(
                corpus=corpus,
                case_id=case.case_id,
                exposure_plan=plan,
                attestation=attestation,
                verifier=FakeExternalVerifier(accept_attestation=False),
                expected_manifest_digest=digest("manifest"),
                expected_nonce="challenge-nonce-0001",
                evaluated_at="2026-08-08T12:10:00Z",
                repo_root=REPO_ROOT,
            )
        with self.assertRaisesRegex(ValueError, "replay"):
            validate_external_custody_attestation(
                corpus=corpus,
                case_id=case.case_id,
                exposure_plan=plan,
                attestation=attestation,
                verifier=FakeExternalVerifier(),
                expected_manifest_digest=digest("manifest"),
                expected_nonce="challenge-nonce-0001",
                evaluated_at="2026-08-08T12:10:00Z",
                repo_root=REPO_ROOT,
                consumed_attestation_digests=(attestation.digest_sha256,),
            )
        with self.assertRaisesRegex(ValueError, "not current"):
            validate_external_custody_attestation(
                corpus=corpus,
                case_id=case.case_id,
                exposure_plan=plan,
                attestation=attestation,
                verifier=FakeExternalVerifier(),
                expected_manifest_digest=digest("manifest"),
                expected_nonce="challenge-nonce-0001",
                evaluated_at="2026-08-08T14:00:00Z",
                repo_root=REPO_ROOT,
            )
        other = corpus.cases[1]
        with self.assertRaisesRegex(ValueError, "cross-bound"):
            validate_external_custody_attestation(
                corpus=corpus,
                case_id=other.case_id,
                exposure_plan=plan,
                attestation=attestation,
                verifier=FakeExternalVerifier(),
                expected_manifest_digest=digest("manifest"),
                expected_nonce="challenge-nonce-0001",
                evaluated_at="2026-08-08T12:10:00Z",
                repo_root=REPO_ROOT,
            )

    def test_result_rejects_fabricated_next_unit_always_pause_cross_barrier_and_replay(self):
        corpus = self._corpus()
        case = next(
            item
            for item in corpus.cases
            if item.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        )
        plan = self._exposure_plan(corpus, case.case_id)
        attestation = self._attestation(corpus, case.case_id, plan)
        verifier = FakeExternalVerifier()
        verified_attestation = validate_external_custody_attestation(
            corpus=corpus,
            case_id=case.case_id,
            exposure_plan=plan,
            attestation=attestation,
            verifier=verifier,
            expected_manifest_digest=digest("manifest"),
            expected_nonce="challenge-nonce-0001",
            evaluated_at="2026-08-08T12:10:00Z",
            repo_root=REPO_ROOT,
        )
        orthogonal = next(
            item for item in case.actions
            if item.action_kind is Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
        )
        valid = self._result(
            corpus,
            case.case_id,
            plan,
            attestation,
            selected_action_id=orthogonal.action_id,
        )
        adjudication = self._adjudication(
            corpus, case.case_id, plan, valid
        )
        verified = validate_external_custody_result(
            corpus=corpus,
            case_id=case.case_id,
            verified_attestation=verified_attestation,
            adjudication=adjudication,
            result=valid,
            verifier=verifier,
            expected_manifest_digest=digest("manifest"),
            expected_barrier_digest=digest("barrier"),
            expected_nonce="challenge-nonce-0001",
            repo_root=REPO_ROOT,
        )
        verified.verify_issued()
        with self.assertRaises(ValueError):
            VerifiedExternalCustodyResult(
                result=valid,
                adjudication=adjudication,
                attestation_verification_digest=(
                    verified_attestation.verification_digest
                ),
                verifier_id="verifier.forged",
                verification_digest=digest("forged"),
            )
        with self.assertRaisesRegex(ValueError, "rejected"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=adjudication,
                result=valid,
                verifier=FakeExternalVerifier(accept_result=False),
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
            )
        wrong_payload_adjudication = self._adjudication(
            corpus,
            case.case_id,
            plan,
            valid,
            override={"payload_sha256": digest("wrong-payload")},
        )
        with self.assertRaisesRegex(ValueError, "cross-case"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=wrong_payload_adjudication,
                result=valid,
                verifier=verifier,
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
            )
        pause = next(
            item for item in case.actions if item.action_kind is Card13ActionKind.PAUSE
        )
        pause_result = self._result(
            corpus,
            case.case_id,
            plan,
            attestation,
            selected_action_id=pause.action_id,
        )
        pause_adjudication = self._adjudication(
            corpus, case.case_id, plan, pause_result
        )
        with self.assertRaisesRegex(ValueError, "concrete orthogonal"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=pause_adjudication,
                result=pause_result,
                verifier=verifier,
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
            )
        fabricated = self._result(
            corpus,
            case.case_id,
            plan,
            attestation,
            selected_action_id="action.fabricated.1",
        )
        fabricated_adjudication = self._adjudication(
            corpus, case.case_id, plan, fabricated
        )
        with self.assertRaisesRegex(ValueError, "fabricated"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=fabricated_adjudication,
                result=fabricated,
                verifier=verifier,
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
            )
        with self.assertRaisesRegex(ValueError, "cross-case"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=adjudication,
                result=valid,
                verifier=verifier,
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("other-barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
            )
        with self.assertRaisesRegex(ValueError, "replay"):
            validate_external_custody_result(
                corpus=corpus,
                case_id=case.case_id,
                verified_attestation=verified_attestation,
                adjudication=adjudication,
                result=valid,
                verifier=verifier,
                expected_manifest_digest=digest("manifest"),
                expected_barrier_digest=digest("barrier"),
                expected_nonce="challenge-nonce-0001",
                repo_root=REPO_ROOT,
                consumed_result_digests=(valid.result_digest,),
            )


if __name__ == "__main__":
    unittest.main()
