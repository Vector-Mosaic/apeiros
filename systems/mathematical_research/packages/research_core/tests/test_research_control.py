from __future__ import annotations

import hashlib
import sys
import unittest
from copy import deepcopy
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_control import (  # noqa: E402
    ResearchControlSourceSnapshot,
    bind_research_control_source_snapshot,
    derive_research_control,
)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64


def sha(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def context(
    context_id: str,
    session_id: str,
    topology: str,
    *,
    stale_key: str | None = None,
) -> dict[str, object]:
    if topology == "branch_work":
        bound = {
            "project": "project@1",
            "mission": "mission:M1@1",
            "branch": "branch:B1@1",
            "strategy": "strategy:ST1@1",
            "ready_unit": DIGEST_A,
        }
    else:
        bound = {
            "project": "project@1",
            "mission": "mission:M1@1",
            "support_function": "synthesis",
        }
    current = dict(bound)
    if stale_key is not None:
        current[stale_key] = f"{current[stale_key]}:advanced"
    return {
        "context_id": context_id,
        "session_id": session_id,
        "topology": topology,
        "bound_heads": bound,
        "current_heads": current,
        "invalidation_keys": list(bound),
    }


def branch_session(
    session_id: str = "session:branch",
    *,
    context_id: str = "context:branch",
    session_function: str = "branch_generation",
    requirement_id: str | None = None,
    lifecycle: str = "planned",
) -> dict[str, object]:
    return {
        "session_id": session_id,
        "mission_id": "mission:M1",
        "context_id": context_id,
        "topology": "branch_work",
        "session_function": session_function,
        "branch_id": "branch:B1",
        "strategy_id": "strategy:ST1",
        "ready_unit_digest": DIGEST_A,
        "bound_requirement_id": requirement_id,
        "input_references": [],
        "lifecycle": lifecycle,
    }


def support_session(
    session_id: str = "session:support",
    *,
    context_id: str = "context:support",
    session_function: str = "synthesis",
    requirement_id: str | None = None,
    lifecycle: str = "planned",
) -> dict[str, object]:
    return {
        "session_id": session_id,
        "mission_id": "mission:M1",
        "context_id": context_id,
        "topology": "mission_support",
        "session_function": session_function,
        "branch_id": None,
        "strategy_id": None,
        "ready_unit_digest": None,
        "bound_requirement_id": requirement_id,
        "input_references": [
            {"kind": "program", "identity": "program:admission", "revision": 1}
        ],
        "lifecycle": lifecycle,
    }


def requirement(
    requirement_id: str,
    session_id: str,
    requirement_kind: str,
) -> dict[str, object]:
    return {
        "requirement_id": requirement_id,
        "session_id": session_id,
        "requirement_kind": requirement_kind,
        "source_evidence_ref": f"evidence:output:{session_id}",
        "target_evidence_ref": f"evidence:requirement:{requirement_id}",
        "authored_trigger_basis": {"basis": "authored exact discrepancy"},
        "subject_scope": {"candidate_ref": "candidate:C1"},
    }


def source_document() -> dict[str, object]:
    return {
        "schema_version": 2,
        "kind": "research_control_source_snapshot",
        "authority_class": "non_authoritative",
        "mathematical_effect": "none",
        "project_id": "riemann_hypothesis",
        "project_commit": 11,
        "root_digest": DIGEST_B,
        "canonical_authority_digest": DIGEST_C,
        "mission": {
            "mission_id": "mission:M1",
            "lifecycle": "active",
            "effective": True,
        },
        "strategies": [
            {
                "strategy_id": "strategy:ST1",
                "mission_id": "mission:M1",
                "branch_id": "branch:B1",
                "lifecycle": "active",
                "is_current": True,
                "attention_state": "active",
                "selected_action": "derive a source-defined invariant",
                "rationale": "the invariant is the smallest live discriminator",
                "ready_unit": {
                    "ready_unit_ref": "ready:ST1:1",
                    "digest_sha256": DIGEST_A,
                    "session_function": "branch_generation",
                    "bound_requirement_id": None,
                },
                "no_unit_reason": None,
            }
        ],
        "contexts": [
            context("context:branch", "session:branch", "branch_work"),
            context("context:support", "session:support", "mission_support"),
        ],
        "sessions": [branch_session(), support_session()],
        "settlements": [],
        "resolution_requirements": [],
        "satisfaction_uses": [],
        "holds": [],
        "reservations": [
            {
                "reservation_id": "reservation:branch",
                "session_id": "session:branch",
                "resource_kind": "worker_minutes",
                "amount": 12,
                "status": "reserved",
            },
            {
                "reservation_id": "reservation:support",
                "session_id": "session:support",
                "resource_kind": "worker_minutes",
                "amount": 8,
                "status": "released",
            },
        ],
        "a1_intakes": [],
        "admission_a1_routes": [],
        "launch_control": {
            "adapter_state": "active",
            "recovery_mode": False,
            "explicit_resume_authorized": False,
        },
    }


def bind(document: dict[str, object]) -> ResearchControlSourceSnapshot:
    result = bind_research_control_source_snapshot(
        document, expected_digest_sha256=sha(document)
    )
    if not result.ok or result.value is None:
        raise AssertionError(result.failure)
    return result.value


class ResearchControlTests(unittest.TestCase):
    def test_only_exact_candidate_bound_admission_session_bypasses_its_a1_hold(self) -> None:
        source = source_document()
        admission = support_session(
            session_id="session:admission-case",
            context_id="context:admission-case",
            session_function="admission_case",
            lifecycle="active",
        )
        admission["input_references"] = [
            {"kind": "candidate", "identity": "candidate:C1", "revision": 1}
        ]
        admission_context = context(
            "context:admission-case",
            "session:admission-case",
            "mission_support",
        )
        admission_context["bound_heads"]["support_function"] = (
            "admission_case"
        )
        admission_context["current_heads"]["support_function"] = (
            "admission_case"
        )
        source["sessions"] = [admission]
        source["contexts"] = [admission_context]
        source["reservations"] = [
            {
                "reservation_id": "reservation:admission-case",
                "session_id": "session:admission-case",
                "resource_kind": "worker_minutes",
                "amount": 8,
                "status": "reserved",
            }
        ]
        source["holds"] = [
            {
                "hold_id": "hold:a1:C1",
                "mission_id": "mission:M1",
                "session_id": None,
                "status": "active",
                "reason": "alert:A1",
            }
        ]
        source["a1_intakes"] = [
            {
                "intake_id": "intake:C1",
                "evidence_commit_sha256": DIGEST_B,
                "expected_hold_id": "hold:a1:C1",
            }
        ]
        source["admission_a1_routes"] = [
            {
                "candidate_input": {
                    "kind": "candidate",
                    "identity": "candidate:C1",
                    "revision": 1,
                },
                "candidate_digest": DIGEST_A,
                "hold_id": "hold:a1:C1",
                "a1_binding_sha256": DIGEST_C,
                "case_id": None,
                "case_input": None,
                "declared_review_roles": [],
                "review_inputs": [],
            }
        ]

        projection = derive_research_control(bind(source))
        self.assertTrue(projection.ok, projection.failure)
        eligibility = projection.value.payload["session_eligibility"][0]
        self.assertTrue(eligibility["admission_a1_exception_eligible"])
        self.assertTrue(eligibility["launch_eligible"])

        wrong_candidate = deepcopy(source)
        wrong_candidate["sessions"][0]["input_references"][0]["identity"] = (
            "candidate:C2"
        )
        blocked = derive_research_control(bind(wrong_candidate))
        self.assertTrue(blocked.ok, blocked.failure)
        blocked_eligibility = blocked.value.payload["session_eligibility"][0]
        self.assertFalse(blocked_eligibility["admission_a1_exception_eligible"])
        self.assertIn("active_hold", blocked_eligibility["ineligibility_reasons"])

        unrelated_hold = deepcopy(source)
        unrelated_hold["holds"].append(
            {
                "hold_id": "hold:a2:foreign",
                "mission_id": "mission:M1",
                "session_id": None,
                "status": "active",
                "reason": "alert:A2",
            }
        )
        blocked = derive_research_control(bind(unrelated_hold))
        self.assertTrue(blocked.ok, blocked.failure)
        blocked_eligibility = blocked.value.payload["session_eligibility"][0]
        self.assertFalse(blocked_eligibility["admission_a1_exception_eligible"])
        self.assertIn("active_hold", blocked_eligibility["ineligibility_reasons"])

    def test_branch_and_support_topologies_share_one_deterministic_projection(self) -> None:
        source = source_document()
        snapshot = bind(source)
        result = derive_research_control(snapshot)

        self.assertTrue(result.ok, result.failure)
        projection = result.value
        assert projection is not None
        payload = projection.payload
        self.assertEqual(
            payload["selected_ready_units"][0]["rationale"],
            "the invariant is the smallest live discriminator",
        )
        self.assertEqual(
            [item["topology"] for item in payload["session_eligibility"]],
            ["branch_work", "mission_support"],
        )
        self.assertTrue(
            all(item["activation_eligible"] for item in payload["session_eligibility"])
        )
        self.assertTrue(
            all(not item["launch_eligible"] for item in payload["session_eligibility"])
        )
        self.assertEqual(payload["context_freshness"][0]["status"], "fresh")
        self.assertEqual(payload["context_freshness"][1]["status"], "fresh")
        self.assertEqual(payload["mission"]["unresolved_decision_bundle_occupancy"], 0)
        self.assertEqual(payload["reservations"]["open_totals"], {"worker_minutes": 12.0})
        self.assertEqual(
            payload["zero_launch_reasons"],
            ("no_launch_eligible_session",),
        )
        self.assertEqual(projection.mathematical_effect, "none")

    def test_unresolved_bundles_remain_visible_without_launch_backpressure(self) -> None:
        source = source_document()
        old = support_session(
            "session:old",
            context_id="context:old",
            lifecycle="closed",
        )
        debt = support_session(
            "session:debt",
            context_id="context:debt",
            session_function="normalization",
            requirement_id="requirement:R1",
        )
        source["sessions"].extend([old, debt])
        source["contexts"].extend(
            [
                context("context:old", "session:old", "mission_support"),
                context("context:debt", "session:debt", "mission_support"),
            ]
        )
        source["settlements"] = [
            {"settlement_id": "settlement:old", "session_id": "session:old"}
        ]
        source["resolution_requirements"] = [
            requirement("requirement:R1", "session:old", "normalization"),
            requirement("requirement:R2", "session:old", "collision"),
        ]
        source["satisfaction_uses"] = [
            {
                "satisfaction_id": "use:R2",
                "requirement_id": "requirement:R2",
                "consumer_evidence_ref": "evidence:collision-review",
                "target_evidence_ref": "evidence:requirement:requirement:R2",
                "satisfaction_scope": {
                    "scope_kind": "resolution_requirement_satisfaction",
                    "consumer_use": "satisfies_resolution_requirement",
                    "requirement_relation_id": "requirement:R2",
                },
            }
        ]

        result = derive_research_control(bind(source))
        self.assertTrue(result.ok, result.failure)
        payload = result.value.payload
        self.assertEqual(
            payload["unresolved_decision_bundles"],
            (
                {
                    "settled_session_id": "session:old",
                    "requirement_ids": ("requirement:R1",),
                    "requirement_kinds": ("normalization",),
                },
            ),
        )
        self.assertEqual(payload["mission"]["unresolved_decision_bundle_occupancy"], 1)
        self.assertNotIn("unresolved_decision_bundle_ceiling", payload["mission"])
        self.assertNotIn("ceiling_saturated", payload["mission"])
        eligibility = {item["session_id"]: item for item in payload["session_eligibility"]}
        self.assertTrue(eligibility["session:branch"]["selection_eligible"])
        self.assertTrue(eligibility["session:debt"]["debt_clearing_eligible"])
        self.assertTrue(eligibility["session:debt"]["activation_eligible"])
        self.assertFalse(eligibility["session:debt"]["launch_eligible"])
        self.assertEqual(payload["zero_launch_reasons"], ("no_launch_eligible_session",))

    def test_more_than_sixteen_unresolved_bundles_do_not_gate_new_work(self) -> None:
        source = source_document()
        for index in range(17):
            session_id = f"session:old:{index}"
            context_id = f"context:old:{index}"
            requirement_id = f"requirement:old:{index}"
            source["sessions"].append(
                support_session(session_id, context_id=context_id, lifecycle="closed")
            )
            source["contexts"].append(
                context(context_id, session_id, "mission_support")
            )
            source["settlements"].append(
                {"settlement_id": f"settlement:old:{index}", "session_id": session_id}
            )
            source["resolution_requirements"].append(
                requirement(requirement_id, session_id, "normalization")
            )

        result = derive_research_control(bind(source))
        self.assertTrue(result.ok, result.failure)
        payload = result.value.payload
        self.assertEqual(
            payload["mission"]["unresolved_decision_bundle_occupancy"], 17
        )
        branch = next(
            item
            for item in payload["session_eligibility"]
            if item["session_id"] == "session:branch"
        )
        self.assertTrue(branch["selection_eligible"])
        self.assertTrue(branch["activation_eligible"])
        self.assertFalse(branch["launch_eligible"])
        self.assertNotIn("broad_generation_backpressure", payload["zero_launch_reasons"])

    def test_frozen_debt_map_rejects_a_mismatched_function(self) -> None:
        source = source_document()
        source["sessions"].append(
            support_session(
                "session:old",
                context_id="context:old",
                lifecycle="closed",
            )
        )
        source["contexts"].append(
            context("context:old", "session:old", "mission_support")
        )
        source["settlements"] = [
            {"settlement_id": "settlement:old", "session_id": "session:old"}
        ]
        source["resolution_requirements"] = [
            requirement("requirement:R1", "session:old", "normalization")
        ]
        source["sessions"].append(
            support_session(
                "session:mismatch",
                context_id="context:mismatch",
                session_function="review",
                requirement_id="requirement:R1",
            )
        )
        source["contexts"].append(
            context("context:mismatch", "session:mismatch", "mission_support")
        )

        payload = derive_research_control(bind(source)).value.payload
        eligibility = {item["session_id"]: item for item in payload["session_eligibility"]}
        mismatch = eligibility["session:mismatch"]
        self.assertFalse(mismatch["debt_clearing_eligible"])
        self.assertFalse(mismatch["selection_eligible"])
        self.assertIn("requirement_function_mismatch", mismatch["ineligibility_reasons"])
        self.assertNotIn("broad_generation_backpressure", payload["zero_launch_reasons"])

    def test_ready_unallocated_attention_is_never_launchable(self) -> None:
        source = source_document()
        source["strategies"][0]["attention_state"] = "ready_unallocated"

        payload = derive_research_control(bind(source)).value.payload
        strategy = payload["strategies"][0]
        self.assertEqual(strategy["attention_state"], "ready_unallocated")
        self.assertFalse(strategy["ready_unit"]["selection_eligible"])
        self.assertIn(
            "strategy_attention_ready_unallocated",
            strategy["ready_unit"]["ineligibility_reasons"],
        )
        branch = next(
            item
            for item in payload["session_eligibility"]
            if item["session_id"] == "session:branch"
        )
        self.assertFalse(branch["launch_eligible"])
        self.assertIn("strategy_ready_binding_stale", branch["ineligibility_reasons"])

    def test_generic_or_wrong_target_consumer_use_cannot_clear_debt(self) -> None:
        source = source_document()
        old = support_session(
            "session:old",
            context_id="context:old",
            lifecycle="closed",
        )
        source["sessions"].append(old)
        source["contexts"].append(
            context("context:old", "session:old", "mission_support")
        )
        source["settlements"] = [
            {"settlement_id": "settlement:old", "session_id": "session:old"}
        ]
        source["resolution_requirements"] = [
            requirement("requirement:R1", "session:old", "review")
        ]
        valid_use = {
            "satisfaction_id": "use:R1",
            "requirement_id": "requirement:R1",
            "consumer_evidence_ref": "evidence:review",
            "target_evidence_ref": "evidence:requirement:requirement:R1",
            "satisfaction_scope": {
                "scope_kind": "resolution_requirement_satisfaction",
                "consumer_use": "satisfies_resolution_requirement",
                "requirement_relation_id": "requirement:R1",
            },
        }

        for field, wrong in (
            ("target_evidence_ref", "evidence:other"),
            (
                "consumer_evidence_ref",
                "evidence:output:session:old",
            ),
            (
                "consumer_evidence_ref",
                "evidence:requirement:requirement:R1",
            ),
            (
                "satisfaction_scope",
                {
                    "scope_kind": "resolution_requirement_satisfaction",
                    "consumer_use": "satisfies_resolution_requirement",
                    "requirement_relation_id": "requirement:other",
                },
            ),
        ):
            with self.subTest(field=field):
                invalid = deepcopy(source)
                invalid_use = deepcopy(valid_use)
                invalid_use[field] = wrong
                invalid["satisfaction_uses"] = [invalid_use]
                result = bind_research_control_source_snapshot(
                    invalid, expected_digest_sha256=sha(invalid)
                )
                self.assertFalse(result.ok)
                self.assertEqual(
                    result.failure.code, "research_control_source_invalid"
                )

        source["satisfaction_uses"] = [valid_use]
        payload = derive_research_control(bind(source)).value.payload
        self.assertEqual(
            payload["mission"]["unresolved_decision_bundle_occupancy"], 0
        )

    def test_source_rejects_the_removed_bundle_ceiling_field(self) -> None:
        source = source_document()
        source["mission"]["unresolved_decision_bundle_ceiling"] = 1
        result = bind_research_control_source_snapshot(
            source, expected_digest_sha256=sha(source)
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "research_control_source_invalid")

    def test_stale_context_a1_gap_recovery_and_relation_gap_are_visible_and_zero_launch(self) -> None:
        source = source_document()
        source["contexts"][0] = context(
            "context:branch",
            "session:branch",
            "branch_work",
            stale_key="strategy",
        )
        source["resolution_requirements"] = [
            requirement("requirement:orphan", "session:support", "source")
        ]
        source["a1_intakes"] = [
            {
                "intake_id": "intake:A1",
                "evidence_commit_sha256": DIGEST_A,
                "expected_hold_id": "hold:A1",
            }
        ]
        source["launch_control"] = {
            "adapter_state": "active",
            "recovery_mode": True,
            "explicit_resume_authorized": False,
        }

        payload = derive_research_control(bind(source)).value.payload
        contexts = {item["context_id"]: item for item in payload["context_freshness"]}
        self.assertEqual(contexts["context:branch"]["status"], "stale")
        self.assertTrue(payload["a1_intake_incomplete"]["present"])
        self.assertEqual(payload["a1_intake_incomplete"]["intake_ids"], ("intake:A1",))
        self.assertTrue(payload["ambiguity"]["present"])
        self.assertIn(
            "requirement_without_settlement:requirement:orphan",
            payload["ambiguity"]["reasons"],
        )
        self.assertIn("a1_intake_incomplete", payload["zero_launch_reasons"])
        self.assertIn("recovery_resume_required", payload["zero_launch_reasons"])
        self.assertIn("research_control_ambiguity", payload["zero_launch_reasons"])
        self.assertTrue(all(not item["launch_eligible"] for item in payload["session_eligibility"]))

    def test_resolved_a1_hold_remains_a_complete_intake_without_blocking_launch(self) -> None:
        source = source_document()
        source["a1_intakes"] = [
            {
                "intake_id": "intake:A1",
                "evidence_commit_sha256": DIGEST_A,
                "expected_hold_id": "hold:A1",
            }
        ]
        source["holds"] = [
            {
                "hold_id": "hold:A1",
                "mission_id": "mission:M1",
                "session_id": None,
                "status": "released",
                "reason": "independent validation completed",
            }
        ]

        payload = derive_research_control(bind(source)).value.payload
        self.assertFalse(payload["a1_intake_incomplete"]["present"])
        self.assertNotIn("active_hold", payload["zero_launch_reasons"])
        self.assertTrue(
            any(item["activation_eligible"] for item in payload["session_eligibility"])
        )

    def test_source_and_projection_are_digest_bound_and_deeply_immutable(self) -> None:
        source = source_document()
        stale = bind_research_control_source_snapshot(
            source, expected_digest_sha256=DIGEST_A
        )
        self.assertFalse(stale.ok)
        self.assertEqual(stale.failure.code, "research_control_source_stale")

        snapshot = bind(source)
        source["mission"]["effective"] = False
        self.assertTrue(snapshot.document["mission"]["effective"])
        with self.assertRaises(TypeError):
            snapshot.document["mission"]["effective"] = False

        projection = derive_research_control(snapshot).value
        with self.assertRaises(TypeError):
            projection.payload["mission"]["effective"] = False
        expected = hashlib.sha256(
            canonical_json_bytes(projection.to_mapping(include_digest=False))
        ).hexdigest()
        self.assertEqual(projection.digest_sha256, expected)

    def test_mission_support_cannot_claim_branch_strategy_or_ready_ownership(self) -> None:
        source = source_document()
        source["sessions"][1]["branch_id"] = "branch:B1"
        result = bind_research_control_source_snapshot(
            source, expected_digest_sha256=sha(source)
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "research_control_source_invalid")
        self.assertIn("explicit absent", result.failure.message)

    def test_semantic_payload_is_order_independent_without_hiding_source_identity(self) -> None:
        first = source_document()
        second = deepcopy(first)
        second["contexts"].reverse()
        second["sessions"].reverse()
        second["reservations"].reverse()

        projection_a = derive_research_control(bind(first)).value
        projection_b = derive_research_control(bind(second)).value
        self.assertEqual(projection_a.payload, projection_b.payload)
        self.assertNotEqual(
            projection_a.source_snapshot_sha256,
            projection_b.source_snapshot_sha256,
        )
        self.assertNotEqual(projection_a.digest_sha256, projection_b.digest_sha256)


if __name__ == "__main__":
    unittest.main()
