from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from collections import UserDict
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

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
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.historical_replay import compare_json_pointer_delta  # noqa: E402


def digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def ref(kind, identity, revision=1):
    return {"kind": kind, "id": identity, "revision": revision}


def canonical_before():
    return {
        "claims": [{"id": "claim.1", "status": "unproved"}],
        "metadata": {"version": 1},
    }


def case_document():
    before = canonical_before()
    after = copy.deepcopy(before)
    after["claims"][0]["status"] = "verified"
    proposed = [item.to_mapping() for item in compare_json_pointer_delta(before, after)]
    return {
        "case_id": "admission.case.1",
        "candidate_ref": ref("candidate", "candidate.rh.1"),
        "author_ref": ref("author", "person.author.1"),
        "exact_statement": "The frozen candidate establishes both required Hankel ladders.",
        "hypotheses": ["canonical theta normalization", "audited source domain"],
        "domain": "real test polynomials on the named dense core",
        "normalization": "h(x)=xi(1/2+sqrt(x))/xi(1/2)",
        "composition_path": ["candidate", "B0 and B1", "Stieltjes bridge", "RH"],
        "circularity_analysis": "No zero expansion, RH, or target-equivalent premise is used.",
        "prohibited_inputs": ["RH", "zeta-zero expansion"],
        "counterexample_refs": [ref("counterexample", "CE-001")],
        "source_refs": [ref("source", "theta-source")],
        "non_inferences": ["finite diagnostics do not prove all-order positivity"],
        "canonical_baseline_sha256": digest(before),
        "full_rh_case": True,
        "human_boundary_ref": "human.approval.rh.1",
        "decision_authority_kind": "human",
        "decision_authority_ref": ref("human", "person.decision.1"),
        "mission_observer_refs": [ref("mission", "mission.1")],
        "evidence_refs": [ref("evidence", "evidence.derivation.1")],
        "review_bindings": [
            {
                "reviewer_ref": ref("reviewer", "reviewer.independent.1"),
                "role": "blind_rederivation",
                "evidence_refs": [ref("evidence", "evidence.derivation.1")],
                "status": "accepted",
            }
        ],
        "objections": [
            {
                "objection_id": "objection.1",
                "raised_by_ref": ref("reviewer", "reviewer.adversarial.1"),
                "statement": "check normalization",
                "status": "resolved",
                "resolution_ref": "evidence.normalization.1",
            }
        ],
        "allowlisted_delta_pointers": ["/claims/@id=claim.1/status"],
        "proposed_delta": proposed,
        "expected_post_state_sha256": digest(after),
        "simulation_adapter_id": INCUMBENT_ADMISSION_ADAPTER_ID,
        "simulation_adapter_version": INCUMBENT_ADMISSION_ADAPTER_VERSION,
        "simulation_adapter_sha256": INCUMBENT_ADMISSION_ADAPTER_SHA256,
    }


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

    def test_mission_cannot_decide_and_full_rh_requires_human_boundary(self) -> None:
        document = case_document()
        document["decision_authority_kind"] = "mission"
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_authority_violation")

        document = case_document()
        document["human_boundary_ref"] = None
        result = prepare_admission_case(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_case_invalid")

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
