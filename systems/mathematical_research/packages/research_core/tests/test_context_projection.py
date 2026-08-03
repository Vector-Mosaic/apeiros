from __future__ import annotations

import sys
import unittest
from pathlib import Path
import hashlib
from types import MappingProxyType


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.context_projection import (  # noqa: E402
    CONTEXT_PROFILES,
    CONTEXT_RENDERER_VERSION,
    calibrate_context_profiles,
    render_context,
)
from research_core.research_model import (  # noqa: E402
    DerivedView,
    ProjectionBundle,
    deep_thaw,
)
from research_core.research_projections import (  # noqa: E402
    PROJECTION_CONTRACT_VERSION,
    project_reference_model,
)
from research_core.research_workbench import (  # noqa: E402
    WORKBENCH_SCHEMA_REPO_PATH,
    bind_synthetic_workbench,
    load_synthetic_workbench_fixture,
    serialize_workbench,
    transition_workbench_record,
    validate_workbench_document,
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
CONTEXT_ID = "context.synthetic_full_proof"


class ContextProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        if not campaign.ok:
            raise AssertionError(campaign.failure)
        cls.campaign = campaign.value
        cls.canonical = campaign.value.canonical_snapshot
        workbench = load_synthetic_workbench_fixture(REPO_ROOT, FIXTURE, cls.canonical)
        if not workbench.ok:
            raise AssertionError(workbench.failure)
        cls.workbench = workbench.value
        schema_raw = (REPO_ROOT / WORKBENCH_SCHEMA_REPO_PATH).read_bytes()
        cls.schema = loads_strict_json_object(schema_raw)
        cls.schema_sha256 = hashlib.sha256(schema_raw).hexdigest()
        projections = project_reference_model(
            cls.canonical,
            campaign_snapshot=cls.campaign,
            workbench=cls.workbench,
        )
        if not projections.ok:
            raise AssertionError(projections.failure)
        cls.projections = projections.value

    def render(self, workbench, profile="minimal"):
        return render_context(
            self.canonical,
            self.projections,
            workbench,
            context_id=CONTEXT_ID,
            profile=profile,
        )

    def projections_for(self, workbench):
        result = project_reference_model(
            self.canonical,
            campaign_snapshot=self.campaign,
            workbench=workbench,
        )
        self.assertTrue(result.ok, result.failure)
        return result.value

    def validate_document(self, document):
        bound = bind_synthetic_workbench(document, self.canonical)
        return validate_workbench_document(bound, self.canonical)

    def test_three_profiles_are_differentiated_deterministic_and_under_budget(self) -> None:
        packets = {}
        for profile in CONTEXT_PROFILES:
            first = self.render(self.workbench, profile)
            second = self.render(self.workbench, profile)
            self.assertTrue(first.ok, first.failure)
            self.assertTrue(second.ok, second.failure)
            self.assertEqual(first.value.utf8_bytes, second.value.utf8_bytes)
            self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
            self.assertLessEqual(len(first.value.utf8_bytes), 600000)
            self.assertEqual(first.value.mathematical_effect, "none")
            self.assertEqual(first.authority_vector.renderer_contract_version, CONTEXT_RENDERER_VERSION)
            self.assertEqual(
                first.authority_vector.workbench_sha256,
                self.workbench.normalized_workbench_sha256,
            )
            packets[profile] = first.value

        self.assertEqual(
            [item["name"] for item in packets["minimal"].sections["base_views"]],
            ["universal_proof_kernel"],
        )
        self.assertEqual(
            [item["name"] for item in packets["theta_route"].sections["base_views"]],
            ["universal_proof_kernel", "theta_program_compatibility"],
        )
        self.assertEqual(
            [item["name"] for item in packets["complete_applicable"].sections["base_views"]],
            ["universal_proof_kernel", "theta_program_compatibility", "certified_frontier"],
        )
        self.assertLess(len(packets["minimal"].utf8_bytes), len(packets["theta_route"].utf8_bytes))
        self.assertLess(len(packets["theta_route"].utf8_bytes), len(packets["complete_applicable"].utf8_bytes))

    def test_authored_inclusions_omissions_and_consumption_are_separate(self) -> None:
        before = serialize_workbench(self.workbench)
        result = self.render(self.workbench, "complete_applicable")
        self.assertTrue(result.ok, result.failure)
        packet = result.value
        included = {(item["ref"]["kind"], item["ref"]["id"]) for item in packet.included_references}
        omitted = {(item["ref"]["kind"], item["ref"]["id"]) for item in packet.omitted_references}
        self.assertEqual(
            included,
            {
                ("canonical_claim", "claim.C-01"),
                ("canonical_claim", "claim.T-001"),
                ("canonical_dag_node", "node.rh"),
                ("branch", "branch.synthetic_full_proof"),
                ("strategy", "strategy.synthetic_full_proof"),
            },
        )
        self.assertEqual(omitted, {("canonical_counterexample", "counterexample.CE-001")})
        self.assertFalse(packet.sections["output_contract"]["semantic_retrieval_used"])
        self.assertFalse(packet.sections["output_contract"]["inferred_applicability_used"])
        self.assertFalse(packet.sections["output_contract"]["silent_truncation_allowed"])
        self.assertEqual(before, serialize_workbench(self.workbench))

    def test_stale_authority_renderer_and_record_revision_are_rejected(self) -> None:
        for mutator in (
            lambda value: value["contexts"][0]["authority_vector"].__setitem__(
                "canonical_state_sha256", "0" * 64
            ),
            lambda value: value["contexts"][0]["authority_vector"].__setitem__(
                "renderer_contract_version", "obsolete-renderer"
            ),
            lambda value: value["branches"][0].__setitem__("revision", 2),
        ):
            document = deep_thaw(self.workbench.document)
            mutator(document)
            result = validate_workbench_document(document, self.canonical)
            self.assertFalse(result.ok)
            self.assertIn(
                result.failure.code,
                {"canonical_baseline_mismatch", "workbench_revision_conflict"},
            )

    def test_budget_failures_never_truncate(self) -> None:
        document = deep_thaw(self.workbench.document)
        document["contexts"][0]["budgets"]["max_utf8_bytes"] = 100
        validated = self.validate_document(document)
        self.assertTrue(validated.ok, validated.failure)
        result = render_context(
            self.canonical,
            self.projections_for(validated.value),
            validated.value,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "context_budget_exceeded")
        self.assertGreater(result.metrics["utf8_bytes"], result.metrics["utf8_budget"])

        document = deep_thaw(self.workbench.document)
        document["contexts"][0]["budgets"]["max_references"] = 1
        validated = self.validate_document(document)
        self.assertTrue(validated.ok, validated.failure)
        result = render_context(
            self.canonical,
            self.projections_for(validated.value),
            validated.value,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "context_budget_exceeded")
        self.assertGreater(result.metrics["reference_count"], result.metrics["reference_budget"])

    def test_unresolved_authored_reference_fails_without_selection_fallback(self) -> None:
        document = deep_thaw(self.workbench.document)
        document["contexts"][0]["inclusions"][0]["ref"]["id"] = "claim.missing"
        result = self.validate_document(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "unresolved_reference")

    def test_raw_mapping_cannot_enter_projection_or_context_planes(self) -> None:
        document = deep_thaw(self.workbench.document)
        document["candidates"][0]["authority_class"] = "canonical"
        bound = bind_synthetic_workbench(document, self.canonical)
        projected = project_reference_model(self.canonical, workbench=bound)
        self.assertFalse(projected.ok)
        self.assertEqual(projected.failure.code, "workbench_authority_violation")
        rendered = self.render(bound)
        self.assertFalse(rendered.ok)
        self.assertEqual(rendered.failure.code, "workbench_authority_violation")

    def test_forged_projection_payload_is_rejected_even_with_recomputed_digests(self) -> None:
        views = dict(self.projections.views)
        original = views["universal_proof_kernel"]
        payload = deep_thaw(original.payload)
        payload["forged_target"] = "claim.T-001"
        view_envelope = {
            "contract_version": PROJECTION_CONTRACT_VERSION,
            "name": original.name,
            "authority_class": original.authority_class,
            "source_vector": original.source_vector.to_mapping(),
            "payload": payload,
        }
        forged_view = DerivedView(
            name=original.name,
            authority_class=original.authority_class,
            source_vector=original.source_vector,
            payload=payload,
            digest_sha256=hashlib.sha256(
                canonical_json_bytes(view_envelope)
            ).hexdigest(),
        )
        views[original.name] = forged_view
        bundle_digest = hashlib.sha256(
            canonical_json_bytes(
                {
                    "contract_version": PROJECTION_CONTRACT_VERSION,
                    "view_digests": {
                        name: view.digest_sha256
                        for name, view in sorted(views.items())
                    },
                }
            )
        ).hexdigest()
        forged = ProjectionBundle(
            views=MappingProxyType(views), digest_sha256=bundle_digest
        )
        result = render_context(
            self.canonical,
            forged,
            self.workbench,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "projection_nondeterministic")

    def test_candidate_transition_invalidates_context_until_authored_regeneration(self) -> None:
        replacement = deep_thaw(self.workbench.document["candidates"][0])
        replacement["revision"] = 2
        replacement["previous_revision"] = 1
        replacement["gaps"] = ["Synthetic post-review gap."]
        transitioned = transition_workbench_record(
            self.workbench,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        stale_workbench = transitioned.value
        stale = render_context(
            self.canonical,
            self.projections_for(stale_workbench),
            stale_workbench,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertFalse(stale.ok)
        self.assertEqual(stale.failure.code, "context_manifest_stale")

        context_replacement = deep_thaw(stale_workbench.document["contexts"][0])
        context_replacement["revision"] = 3
        context_replacement["previous_revision"] = 2
        context_replacement["approval_state"] = "approved"
        regenerated = transition_workbench_record(
            stale_workbench,
            record_ref={"kind": "context", "id": CONTEXT_ID},
            expected_document_revision=3,
            expected_record_revision=2,
            replacement=context_replacement,
        )
        self.assertTrue(regenerated.ok, regenerated.failure)
        rendered = render_context(
            self.canonical,
            self.projections_for(regenerated.value),
            regenerated.value,
            context_id=CONTEXT_ID,
            profile="complete_applicable",
        )
        self.assertTrue(rendered.ok, rendered.failure)
        self.assertEqual(rendered.value.manifest_revision, 3)

    def test_complete_applicable_is_bound_to_the_authored_material_universe(self) -> None:
        rendered = self.render(self.workbench, profile="complete_applicable")
        self.assertTrue(rendered.ok, rendered.failure)
        context = self.workbench.document["contexts"][0]
        classifications = rendered.value.sections[
            "complete_applicable_classification"
        ]
        self.assertEqual(
            len(classifications), len(context["complete_applicable_universe"])
        )
        self.assertEqual(
            {item["classification"] for item in classifications},
            {"included", "intentionally_omitted"},
        )
        self.assertFalse(
            rendered.value.sections["output_contract"][
                "archive_wide_completeness_claimed"
            ]
        )

    def test_calibration_declares_prospective_outcomes_and_no_proof_effect(self) -> None:
        result = calibrate_context_profiles(
            self.canonical,
            self.projections,
            self.workbench,
            context_id=CONTEXT_ID,
        )
        self.assertTrue(result.ok, result.failure)
        calibration = result.value
        self.assertEqual(set(calibration.packet_digests), set(CONTEXT_PROFILES))
        self.assertTrue(calibration.repeated_bytes_equal)
        self.assertFalse(calibration.silent_truncation)
        self.assertIn("two deterministic renders", calibration.horizon)
        self.assertEqual(
            set(calibration.measurement_ledger),
            {
                "disclosure_fidelity",
                "anchoring_exposure",
                "error_escape",
                "cost",
                "comprehension",
            },
        )
        self.assertEqual(
            calibration.measurement_ledger["comprehension"]["status"],
            "unmeasured_requires_human_review",
        )
        self.assertEqual(
            set(calibration.prospective_outcomes),
            {"confirming", "disconfirming", "inconclusive", "decision_consequence"},
        )
        self.assertEqual(calibration.mathematical_effect, "none")


if __name__ == "__main__":
    unittest.main()
