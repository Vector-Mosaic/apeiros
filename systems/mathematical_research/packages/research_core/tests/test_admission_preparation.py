from __future__ import annotations

import copy
import sys
import unittest
from collections import UserDict
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.admission_preparation import (  # noqa: E402
    AdmissionSimulation,
    INCUMBENT_ADMISSION_ADAPTER_ID,
    INCUMBENT_ADMISSION_ADAPTER_SHA256,
    INCUMBENT_ADMISSION_ADAPTER_VERSION,
    prepare_admission_case,
    preparation_evidence_refs_are_exact_closure_members,
    rebind_after_admission,
    simulate_admission_case,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureManifest,
    ClosureMember,
    ClosureReference,
)
from research_core_test_support import (  # noqa: E402
    admission_canonical_before as canonical_before,
    admission_case_document as case_document,
)


class AdmissionPreparationTests(unittest.TestCase):
    def test_complete_case_simulates_on_disposable_copy_only(self) -> None:
        before = canonical_before()
        original = copy.deepcopy(before)
        prepared = prepare_admission_case(case_document())
        self.assertTrue(prepared.ok, prepared.failure)
        simulation = simulate_admission_case(prepared.value, before)
        self.assertTrue(simulation.ok, simulation.failure)
        self.assertEqual(before, original)
        self.assertFalse(simulation.value.canonical_write_performed)
        self.assertEqual(
            simulation.value.changed_pointers,
            ("/claims/@id=claim.1/status",),
        )
        self.assertEqual(simulation.value.mathematical_effect, "none")
        self.assertEqual(
            simulation.value.simulation_adapter_sha256,
            INCUMBENT_ADMISSION_ADAPTER_SHA256,
        )
        self.assertTrue(simulation.value.verify_issued())

    def test_simulation_cannot_be_constructed_or_replaced_outside_issuer(self) -> None:
        with self.assertRaisesRegex(ValueError, "only be issued"):
            AdmissionSimulation(
                case_id="admission.case.forged",
                before_sha256="a" * 64,
                after_sha256="b" * 64,
                changed_pointers=("/claims",),
                disposable_after={},
                expected_post_state_sha256="b" * 64,
                simulation_adapter_id=INCUMBENT_ADMISSION_ADAPTER_ID,
                simulation_adapter_version=INCUMBENT_ADMISSION_ADAPTER_VERSION,
                simulation_adapter_sha256=INCUMBENT_ADMISSION_ADAPTER_SHA256,
                seal_sha256="c" * 64,
            )

        issued = simulate_admission_case(
            prepare_admission_case(case_document()).value,
            canonical_before(),
        ).value
        self.assertTrue(issued.verify_issued())
        with self.assertRaisesRegex(ValueError, "only be issued"):
            replace(issued, after_sha256="f" * 64)

    def test_stale_seal_blocks_verification_and_rebind(self) -> None:
        issued = simulate_admission_case(
            prepare_admission_case(case_document()).value,
            canonical_before(),
        ).value
        object.__setattr__(issued, "after_sha256", "f" * 64)
        self.assertFalse(issued.verify_issued())
        with self.assertRaisesRegex(ValueError, "seal-valid"):
            rebind_after_admission(issued, "f" * 64)

    def test_preparation_evidence_must_be_exact_available_closure_member(self) -> None:
        prepared = prepare_admission_case(case_document()).value
        root = ClosureReference(
            relation="evidence",
            target_kind="evidence",
            target_id="evidence.derivation.1",
            target_revision=1,
        )
        exact = ClosureMember(
            kind="evidence",
            member_id="evidence.derivation.1",
            revision=1,
            payload_sha256="a" * 64,
        )

        def closure(member: ClosureMember) -> ClosureManifest:
            return ClosureManifest(
                closure_id="closure:admission",
                root=root,
                members=(member,),
                omissions=(),
                conflicts=(),
                canonical_pre_state={},
                manifest_sha256="b" * 64,
            )

        self.assertTrue(
            preparation_evidence_refs_are_exact_closure_members(
                prepared, closure(exact)
            )
        )
        self.assertFalse(
            preparation_evidence_refs_are_exact_closure_members(
                prepared, closure(replace(exact, revision=2))
            )
        )
        self.assertFalse(
            preparation_evidence_refs_are_exact_closure_members(
                prepared, closure(replace(exact, available=False))
            )
        )

    def test_mission_cannot_decide_and_admission_authority_is_independent(self) -> None:
        document = case_document()
        document["decision_authority_kind"] = "mission"
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_authority_violation")

        document = case_document()
        document["decision_authority_kind"] = "mission_controller"
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_authority_violation")

        document = case_document()
        document["review_bindings"][0]["reviewer_ref"]["id"] = document[
            "author_ref"
        ]["id"]
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_review_incomplete")

        document = case_document()
        document["decision_authority_ref"]["id"] = document["author_ref"]["id"]
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_authority_violation")

    def test_reviews_and_objections_block_without_mutation(self) -> None:
        before = canonical_before()
        original = copy.deepcopy(before)
        document = case_document()
        document["review_bindings"][0]["status"] = "pending"
        prepared = prepare_admission_case(document)
        self.assertTrue(prepared.ok, prepared.failure)
        result = simulate_admission_case(prepared.value, before)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_review_incomplete")
        self.assertEqual(before, original)

        document = case_document()
        document["objections"][0]["status"] = "blocking"
        document["objections"][0]["resolution_ref"] = None
        prepared = prepare_admission_case(document)
        result = simulate_admission_case(prepared.value, before)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_objection_blocking")
        self.assertEqual(before, original)

    def test_delta_preconditions_and_adapter_binding_leave_source_unchanged(self) -> None:
        before = canonical_before()
        original = copy.deepcopy(before)
        document = case_document()
        document["proposed_delta"][0]["before"] = "already-verified"
        prepared = prepare_admission_case(document).value
        result = simulate_admission_case(prepared, before)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_delta_precondition_failed")
        self.assertEqual(before, original)

        document = case_document()
        document["simulation_adapter_sha256"] = "f" * 64
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_adapter_invalid")

    def test_exact_delta_and_malicious_adapter_cannot_change_caller_source(self) -> None:
        document = case_document()
        document["proposed_delta"][0]["after"] = "false_claim"
        prepared = prepare_admission_case(document)
        self.assertTrue(prepared.ok, prepared.failure)
        result = simulate_admission_case(prepared.value, canonical_before())
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_post_state_mismatch")

        before = UserDict(canonical_before())
        original = copy.deepcopy(before)
        prepared = prepare_admission_case(case_document()).value
        result = simulate_admission_case(prepared, before)
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(before, original)

    def test_rebind_is_current_or_stale_without_reversing_admission(self) -> None:
        prepared = prepare_admission_case(case_document()).value
        simulation = simulate_admission_case(prepared, canonical_before()).value
        current = rebind_after_admission(simulation, simulation.after_sha256)
        self.assertEqual(current.status, "current")
        self.assertTrue(current.workspace_activation_allowed)
        stale = rebind_after_admission(simulation, "f" * 64)
        self.assertEqual(stale.status, "stale_blocked")
        self.assertFalse(stale.workspace_activation_allowed)
        self.assertTrue(stale.reconciliation_required)
        self.assertTrue(stale.canonical_result_preserved)
        self.assertEqual(stale.admitted_post_state_sha256, simulation.after_sha256)


if __name__ == "__main__":
    unittest.main()
