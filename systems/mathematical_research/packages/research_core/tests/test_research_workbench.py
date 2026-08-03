from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.json_support import loads_strict_json_object  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_workbench import (  # noqa: E402
    ResearchWorkbenchSnapshot,
    WORKBENCH_SCHEMA_REPO_PATH,
    bind_synthetic_workbench,
    load_synthetic_workbench_fixture,
    merge_literal_workbench_duplicate,
    serialize_workbench,
    transition_workbench_record,
    validate_workbench_document,
    workbench_document_digest,
    workbench_snapshot_failure,
)


FIXTURE = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "packages"
    / "research_core"
    / "tests"
    / "fixtures"
    / "reference_model"
    / "research_workbench.synthetic.json"
)
SCHEMA = REPO_ROOT / WORKBENCH_SCHEMA_REPO_PATH


class ResearchWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        canonical = load_canonical_snapshot(REPO_ROOT)
        if not canonical.ok:
            raise AssertionError(canonical.failure)
        cls.canonical = canonical.value
        cls.fixture = loads_strict_json_object(FIXTURE.read_bytes())
        cls.schema_raw = SCHEMA.read_bytes()
        cls.schema = loads_strict_json_object(cls.schema_raw)
        cls.schema_sha = hashlib.sha256(cls.schema_raw).hexdigest()

    def load(self):
        result = load_synthetic_workbench_fixture(REPO_ROOT, FIXTURE, self.canonical)
        self.assertTrue(result.ok, result.failure)
        return result.value

    def validate(self, document):
        return validate_workbench_document(document, self.canonical)

    def test_fixture_is_complete_self_bound_and_canonically_inert(self) -> None:
        embedded = self.fixture["contexts"][0]["authority_vector"]["workbench_sha256"]
        self.assertEqual(workbench_document_digest(self.fixture), embedded)
        workbench = self.load()
        document = workbench.document
        self.assertEqual(
            tuple(len(document[key]) for key in ("branches", "strategies", "contexts", "sessions", "candidates")),
            (1, 1, 1, 1, 1),
        )
        candidate = document["candidates"][0]
        self.assertEqual(candidate["conclusion"]["target_ref"]["id"], "node.rh")
        self.assertEqual(candidate["authority_class"], "candidate_only")
        self.assertEqual(candidate["canonical_effect"], "none")
        self.assertEqual(candidate["admission_state"], "not_admitted")
        self.assertEqual(self.canonical.raw_sha256, hashlib.sha256(self.canonical.authorized_path.read_bytes()).hexdigest())

    def test_binding_and_serialization_are_repeat_deterministic_and_immutable(self) -> None:
        first = bind_synthetic_workbench(self.fixture, self.canonical)
        second = bind_synthetic_workbench(self.fixture, self.canonical)
        self.assertEqual(serialize_workbench(first), serialize_workbench(second))
        self.assertEqual(workbench_document_digest(first), workbench_document_digest(second))
        with self.assertRaises(TypeError):
            first["document_revision"] = 2  # type: ignore[index]

    def test_authority_smuggling_and_stale_baseline_are_rejected(self) -> None:
        document = deep_thaw(self.load().document)
        document["authority_class"] = "canonical"
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        with self.assertRaises(TypeError):
            validate_workbench_document(  # type: ignore[call-arg]
                bind_synthetic_workbench(self.fixture, self.canonical),
                self.canonical,
                schema={},
                schema_sha256=self.schema_sha,
            )

        document = deep_thaw(self.load().document)
        document["unexpected_authority"] = "canonical"
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        document["candidates"][0]["authority_class"] = "canonical"
        raw = serialize_workbench(document)
        forged = ResearchWorkbenchSnapshot(
            document=document,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            normalized_workbench_sha256=workbench_document_digest(document),
            schema_sha256=self.schema_sha,
            source_class=self.load().source_class,
            canonical_snapshot=self.canonical,
        )
        failure = workbench_snapshot_failure(forged, self.canonical)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        document["canonical_baseline"]["canonical_state_sha256"] = "0" * 64
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "canonical_baseline_mismatch")

        document = deep_thaw(self.load().document)
        document["document_revision"] = 0
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_revision_conflict")

    def test_identity_collision_and_dangling_reference_are_rejected(self) -> None:
        document = deep_thaw(self.load().document)
        document["branches"].append(deep_thaw(document["branches"][0]))
        document = bind_synthetic_workbench(document, self.canonical)
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_identity_collision")

        document = deep_thaw(self.load().document)
        document["strategies"][0]["branch_ref"]["id"] = "branch.missing"
        document = bind_synthetic_workbench(document, self.canonical)
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "unresolved_reference")

    def test_target_strength_premise_and_candidate_cycles_are_rejected(self) -> None:
        document = deep_thaw(self.load().document)
        document["candidates"][0]["canonical_inputs"][1]["use"] = "premise"
        document = bind_synthetic_workbench(document, self.canonical)
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "candidate_target_strength_input")

        document = deep_thaw(self.load().document)
        document["contexts"][0]["target_strength_restrictions"] = [
            item
            for item in document["contexts"][0]["target_strength_restrictions"]
            if item["ref"]["id"] != "claim.T-001"
        ]
        document["candidates"][0]["canonical_inputs"][1]["use"] = "premise"
        document = bind_synthetic_workbench(document, self.canonical)
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "candidate_target_strength_input")

        document = deep_thaw(self.load().document)
        edge = document["candidates"][0]["proposed_edges"][0]
        edge["to_ref"] = deep_thaw(edge["from_ref"])
        document = bind_synthetic_workbench(document, self.canonical)
        result = self.validate(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "candidate_dependency_cycle")

    def test_reciprocal_graph_lifecycle_and_revision_ancestry_are_enforced(self) -> None:
        document = deep_thaw(self.load().document)
        second = copy.deepcopy(document["branches"][0])
        second["id"] = "branch.second"
        document["branches"].append(second)
        document["contexts"][0]["branch_ref"]["id"] = "branch.second"
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        document["sessions"][0]["output_refs"] = []
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        producer = document["sessions"][0]
        producer["authorization"]["allowed_actions"] = [
            "create_candidate_local_material",
            "perform_independent_review",
        ]
        document["candidates"][0]["construction_eligibility"] = {
            "status": "eligible",
            "reviewer": producer["id"],
            "basis": "The producing session attempts to review its own candidate.",
            "evidence_refs": [
                {"kind": "canonical_receipt", "id": "receipt.audit_2026_07_10"}
            ],
            "non_inferences": [
                "This eligibility label would not establish mathematical admission."
            ],
        }
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")
        self.assertIn("cannot serve as its own", result.failure.message)

        document = deep_thaw(self.load().document)
        document["sessions"][0]["lifecycle"] = "planned"
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        document["branches"][0]["revision"] = 2
        document["branches"][0]["previous_revision"] = 1
        document["contexts"][0]["invalidation_conditions"][1][
            "expected_revision"
        ] = 2
        with self.assertRaises(ValueError):
            bind_synthetic_workbench(document, self.canonical)

    def test_complete_applicable_universe_is_exactly_once_classified(self) -> None:
        document = deep_thaw(self.load().document)
        document["contexts"][0]["omissions"] = []
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "unadmitted_applicability_assertion")

        document = deep_thaw(self.load().document)
        guard = copy.deepcopy(
            document["contexts"][0]["target_strength_restrictions"][0]
        )
        guard["ref"]["id"] = "claim.C-02"
        document["contexts"][0]["target_strength_restrictions"].append(guard)
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "unadmitted_applicability_assertion")

        document = deep_thaw(self.load().document)
        document["contexts"][0]["inclusions"].append(
            copy.deepcopy(document["contexts"][0]["omissions"][0])
        )
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "unadmitted_applicability_assertion")

    def test_literal_strategy_duplicate_merges_to_alias_without_proof_effect(self) -> None:
        document = deep_thaw(self.load().document)
        duplicate = copy.deepcopy(document["strategies"][0])
        duplicate["id"] = "strategy.synthetic_duplicate"
        document["strategies"].append(duplicate)
        document["contexts"][0]["strategy_ref"]["id"] = duplicate["id"]
        document["sessions"][0]["strategy_ref"]["id"] = duplicate["id"]
        for field in ("inclusions", "complete_applicable_universe"):
            for item in document["contexts"][0][field]:
                if item["ref"]["kind"] == "strategy":
                    item["ref"]["id"] = duplicate["id"]
        prepared = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertTrue(prepared.ok, prepared.failure)
        merged = merge_literal_workbench_duplicate(
            prepared.value,
            duplicate_ref={"kind": "strategy", "id": duplicate["id"]},
            survivor_ref={
                "kind": "strategy",
                "id": "strategy.synthetic_full_proof",
            },
            expected_document_revision=1,
            reason="The two strategy records are byte-equivalent after identity normalization.",
        )
        self.assertTrue(merged.ok, merged.failure)
        self.assertEqual(len(merged.value.document["strategies"]), 1)
        self.assertEqual(len(merged.value.document["aliases"]), 1)
        self.assertEqual(
            merged.value.document["sessions"][0]["strategy_ref"]["id"],
            duplicate["id"],
        )
        self.assertEqual(
            merged.value.document["aliases"][0]["survivor_ref"]["id"],
            "strategy.synthetic_full_proof",
        )
        self.assertEqual(
            merged.value.document["contexts"][0]["approval_state"], "revoked"
        )
        self.assertEqual(
            merged.value.canonical_snapshot.raw_sha256, self.canonical.raw_sha256
        )

    def test_revision_checked_transition_is_pure_and_preserves_history(self) -> None:
        before = self.load()
        replacement = deep_thaw(before.document["candidates"][0])
        replacement["revision"] = 2
        replacement["previous_revision"] = 1
        replacement["gaps"] = ["One synthetic edge remains independently unaudited."]
        result = transition_workbench_record(
            before,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(result.ok, result.failure)
        after = result.value
        self.assertEqual(after.document["document_revision"], 3)
        self.assertEqual(after.document["candidates"][0]["revision"], 2)
        self.assertEqual(after.document["contexts"][0]["revision"], 2)
        self.assertEqual(after.document["contexts"][0]["approval_state"], "revoked")
        self.assertEqual(len(after.document["revision_history"]), 2)
        self.assertNotEqual(before.raw_sha256, after.raw_sha256)
        self.assertEqual(before.canonical_snapshot.raw_sha256, after.canonical_snapshot.raw_sha256)

        conflict = transition_workbench_record(
            before,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=2,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertFalse(conflict.ok)
        self.assertEqual(conflict.failure.code, "workbench_revision_conflict")

    def test_strategy_transition_preserves_revoked_context_binding_until_regeneration(
        self,
    ) -> None:
        before = self.load()
        old_vector = deep_thaw(before.document["contexts"][0]["authority_vector"])
        strategy = deep_thaw(before.document["strategies"][0])
        strategy.update(
            {
                "revision": 2,
                "previous_revision": 1,
                "cursor_status": "waiting",
                "attention_lifecycle": "dormant",
                "decision": "pause",
            }
        )
        transitioned = transition_workbench_record(
            before,
            record_ref={"kind": "strategy", "id": strategy["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=strategy,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        stale = transitioned.value
        self.assertEqual(stale.document["document_revision"], 3)
        self.assertEqual(stale.document["strategies"][0]["revision"], 2)
        self.assertEqual(stale.document["contexts"][0]["approval_state"], "revoked")
        self.assertEqual(
            deep_thaw(stale.document["contexts"][0]["authority_vector"]),
            old_vector,
        )
        forged = deep_thaw(stale.document)
        forged["contexts"][0]["authority_vector"]["canonical_state_sha256"] = (
            "0" * 64
        )
        rejected = self.validate(forged)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "workbench_revision_conflict")

        context = deep_thaw(stale.document["contexts"][0])
        context.update(
            {"revision": 3, "previous_revision": 2, "approval_state": "approved"}
        )
        regenerated = transition_workbench_record(
            stale,
            record_ref={"kind": "context", "id": context["id"]},
            expected_document_revision=3,
            expected_record_revision=2,
            replacement=context,
        )
        self.assertTrue(regenerated.ok, regenerated.failure)
        current = regenerated.value.document["contexts"][0]
        self.assertEqual(current["approval_state"], "approved")
        self.assertEqual(
            dict(current["authority_vector"])["workbench_record_revisions"],
            (
                {"ref": "branch:branch.synthetic_full_proof", "revision": 1},
                {"ref": "session:session.synthetic_full_proof", "revision": 1},
                {"ref": "strategy:strategy.synthetic_full_proof", "revision": 2},
            ),
        )
        self.assertEqual(
            regenerated.value.canonical_snapshot.raw_sha256,
            self.canonical.raw_sha256,
        )

    def test_initial_binding_cannot_silently_refresh_existing_history(self) -> None:
        before = self.load()
        strategy = deep_thaw(before.document["strategies"][0])
        strategy.update(
            {
                "revision": 2,
                "previous_revision": 1,
                "cursor_status": "waiting",
                "attention_lifecycle": "dormant",
                "decision": "pause",
            }
        )
        transitioned = transition_workbench_record(
            before,
            record_ref={"kind": "strategy", "id": strategy["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=strategy,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        document = deep_thaw(transitioned.value.document)
        with self.assertRaises(ValueError):
            bind_synthetic_workbench(document, self.canonical)
        direct = self.validate(document)
        self.assertFalse(direct.ok)
        self.assertEqual(direct.failure.code, "workbench_revision_conflict")

    def test_forged_revision_history_and_cross_candidate_cycle_are_rejected(self) -> None:
        document = deep_thaw(self.load().document)
        candidate = document["candidates"][0]
        candidate["revision"] = 2
        candidate["previous_revision"] = 1
        document["document_revision"] = 2
        document["revision_history"] = [
            {
                "document_revision": 2,
                "record_ref": {"kind": "candidate", "id": candidate["id"]},
                "from_revision": 1,
                "to_revision": 2,
                "prior_record_sha256": "0" * 64,
                "new_record_sha256": "0" * 64,
            }
        ]
        direct = self.validate(document)
        self.assertFalse(direct.ok)
        self.assertEqual(direct.failure.code, "workbench_revision_conflict")

        document = deep_thaw(self.load().document)
        first = document["candidates"][0]
        second = copy.deepcopy(first)
        second_id = "candidate.synthetic_second"
        second_bytes = serialize_workbench(second).decode("utf-8").replace(
            first["id"], second_id
        )
        second = loads_strict_json_object(second_bytes.encode("utf-8"))
        document["candidates"].append(second)
        document["sessions"][0]["output_refs"].append(
            {"kind": "candidate", "id": second_id}
        )
        first["proposed_edges"][0]["to_ref"] = deep_thaw(
            second["candidate_local_statements"][0]
        )
        first["proposed_edges"][0]["to_ref"] = {
            "kind": "candidate_statement",
            "id": second["candidate_local_statements"][0]["id"],
        }
        second["proposed_edges"][0]["to_ref"] = {
            "kind": "candidate_hypothesis",
            "id": first["candidate_local_hypotheses"][0]["id"],
        }
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "candidate_dependency_cycle")

    def test_gate_a_authorization_and_eligibility_cannot_smuggle_authority(self) -> None:
        document = deep_thaw(self.load().document)
        authorization = document["sessions"][0]["authorization"]
        authorization["allowed_actions"] = ["Write canonical state and declare RH proved."]
        authorization["forbidden_actions"] = []
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

        document = deep_thaw(self.load().document)
        document["candidates"][0]["construction_eligibility"] = {
            "status": "eligible",
            "reviewer": None,
            "basis": "Unsupported eligibility claim.",
            "evidence_refs": [],
            "non_inferences": [],
        }
        result = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "workbench_authority_violation")

    def test_literal_duplicate_comparison_does_not_rewrite_semantic_strings(self) -> None:
        document = deep_thaw(self.load().document)
        duplicate = copy.deepcopy(document["strategies"][0])
        duplicate["id"] = "strategy.synthetic_duplicate"
        duplicate["opportunity_cost_basis"] += " strategy.synthetic_duplicate"
        document["strategies"].append(duplicate)
        prepared = self.validate(bind_synthetic_workbench(document, self.canonical))
        self.assertTrue(prepared.ok, prepared.failure)
        merged = merge_literal_workbench_duplicate(
            prepared.value,
            duplicate_ref={"kind": "strategy", "id": duplicate["id"]},
            survivor_ref={"kind": "strategy", "id": "strategy.synthetic_full_proof"},
            expected_document_revision=1,
            reason="Attempt a broad string-normalized merge.",
        )
        self.assertFalse(merged.ok)
        self.assertEqual(merged.failure.code, "workbench_identity_collision")


if __name__ == "__main__":
    unittest.main()
