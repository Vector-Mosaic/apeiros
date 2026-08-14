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

from research_core.admission_contract import AdmissionCase  # noqa: E402
from research_core.admission_preparation import (  # noqa: E402
    AdmissionSimulation,
    INCUMBENT_ADMISSION_ADAPTER_ID,
    INCUMBENT_ADMISSION_ADAPTER_SHA256,
    INCUMBENT_ADMISSION_ADAPTER_VERSION,
    admission_case_evidence_refs_are_exact_closure_members,
    rebind_after_admission,
    simulate_admission_case,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureManifest,
    ClosureMember,
    ClosureReference,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core_test_support import (  # noqa: E402
    autonomous_loop_admission_case_fixture,
    autonomous_loop_issue_candidate_fixture,
    autonomous_loop_successor_fixture,
)


class AdmissionSimulationTests(unittest.TestCase):
    def _fixture(self):
        candidate, _verified = autonomous_loop_issue_candidate_fixture(self)
        case, _successor_bytes = autonomous_loop_admission_case_fixture(candidate)
        snapshot, _bytes, _poststate, _delta = autonomous_loop_successor_fixture()
        return case, deep_thaw(snapshot.state)

    def test_exact_case_simulates_on_disposable_copy_only(self) -> None:
        case, before = self._fixture()
        original = copy.deepcopy(before)
        simulation = simulate_admission_case(case, before)
        self.assertTrue(simulation.ok, simulation.failure)
        self.assertEqual(before, original)
        self.assertFalse(simulation.value.canonical_write_performed)
        self.assertEqual(simulation.value.changed_pointers, ("/project/title",))
        self.assertEqual(simulation.value.mathematical_effect, "none")
        self.assertEqual(
            simulation.value.simulation_adapter_sha256,
            INCUMBENT_ADMISSION_ADAPTER_SHA256,
        )
        self.assertTrue(simulation.value.verify_issued())

    def test_simulation_requires_the_singular_admission_case_type(self) -> None:
        _case, before = self._fixture()
        result = simulate_admission_case(UserDict(), before)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_case_invalid")

    def test_simulation_cannot_be_constructed_or_replaced_outside_issuer(self) -> None:
        with self.assertRaisesRegex(ValueError, "only be issued"):
            AdmissionSimulation(
                case_id="admission.case.forged",
                before_sha256="a" * 64,
                after_sha256="b" * 64,
                changed_pointers=("/project/title",),
                disposable_after={},
                expected_post_state_sha256="b" * 64,
                simulation_adapter_id=INCUMBENT_ADMISSION_ADAPTER_ID,
                simulation_adapter_version=INCUMBENT_ADMISSION_ADAPTER_VERSION,
                simulation_adapter_sha256=INCUMBENT_ADMISSION_ADAPTER_SHA256,
                seal_sha256="c" * 64,
            )

        case, before = self._fixture()
        issued = simulate_admission_case(case, before).value
        self.assertTrue(issued.verify_issued())
        with self.assertRaisesRegex(ValueError, "only be issued"):
            replace(issued, after_sha256="f" * 64)

    def test_stale_seal_blocks_verification_and_rebind(self) -> None:
        case, before = self._fixture()
        issued = simulate_admission_case(case, before).value
        object.__setattr__(issued, "after_sha256", "f" * 64)
        self.assertFalse(issued.verify_issued())
        with self.assertRaisesRegex(ValueError, "seal-valid"):
            rebind_after_admission(issued, "f" * 64)

    def test_case_evidence_must_be_exact_available_closure_member(self) -> None:
        case, _before = self._fixture()
        references = tuple(case.document["evidence_refs"])
        reference = references[0]
        root = ClosureReference(
            relation="evidence",
            target_kind="evidence",
            target_id=reference["id"],
            target_revision=reference["revision"],
        )
        exact = tuple(
            ClosureMember(
                kind="evidence",
                member_id=item["id"],
                revision=item["revision"],
                payload_sha256=item["digest_sha256"],
            )
            for item in references
        )

        def closure(members: tuple[ClosureMember, ...]) -> ClosureManifest:
            return ClosureManifest(
                closure_id="closure:admission",
                root=root,
                members=members,
                omissions=(),
                conflicts=(),
                canonical_pre_state={},
                manifest_sha256="b" * 64,
            )

        self.assertTrue(
            admission_case_evidence_refs_are_exact_closure_members(
                case, closure(exact)
            )
        )
        self.assertFalse(
            admission_case_evidence_refs_are_exact_closure_members(
                case,
                closure(
                    (replace(exact[0], revision=exact[0].revision + 1), *exact[1:])
                ),
            )
        )
        self.assertFalse(
            admission_case_evidence_refs_are_exact_closure_members(
                case,
                closure((replace(exact[0], payload_sha256="f" * 64), *exact[1:])),
            )
        )
        self.assertFalse(
            admission_case_evidence_refs_are_exact_closure_members(
                case,
                closure((replace(exact[0], available=False), *exact[1:])),
            )
        )

    def test_stale_baseline_and_forged_delta_leave_source_unchanged(self) -> None:
        case, before = self._fixture()
        original = copy.deepcopy(before)
        stale = copy.deepcopy(before)
        stale["project"]["title"] = "stale"
        result = simulate_admission_case(case, stale)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_baseline_stale")

        document = deep_thaw(case.document)
        document["proposed_delta"][0]["after"] = "forged title"
        with self.assertRaisesRegex(ValueError, "only from verified Session output"):
            AdmissionCase(document=document, digest_sha256="f" * 64)
        self.assertEqual(before, original)

    def test_rebind_is_current_or_stale_without_reversing_admission(self) -> None:
        case, before = self._fixture()
        simulation = simulate_admission_case(case, before).value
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
