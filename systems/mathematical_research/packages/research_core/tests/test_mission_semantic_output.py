from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.mission_semantic_output import (  # noqa: E402
    RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH,
    RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH,
    RESEARCH_STRATEGY_DECISION_SCHEMA_REPO_PATH,
    RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH,
    ResearchStrategyDecision,
    ResearchSynthesisOutcome,
    VerifiedSessionSemanticOutput,
    load_verified_session_semantic_output,
    semantic_output_contract,
    semantic_output_contract_digest,
    validate_research_admission_decision_outcome,
    validate_research_admission_review_outcome,
    validate_research_strategy_decision,
    validate_research_synthesis_outcome,
)
from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.mission_attempt_runtime import (  # noqa: E402
    dispatch_prepared_mission_session_attempt,
    prepare_mission_session_attempt,
)
from research_core.mission_model import (  # noqa: E402
    CONTROLLER_ONLY_SESSION_FUNCTIONS,
    STRATEGY_READY_SESSION_FUNCTIONS,
    record_verified_session_semantic_outcome,
)
from research_core.mission_runtime import (  # noqa: E402
    MissionSupportSessionRequest,
    plan_and_activate_mission_support_session,
)
from research_core.research_projections import project_autonomous_context  # noqa: E402
from research_core_test_support import (  # noqa: E402
    StoreBoundMissionSemanticOutputFixture,
    autonomous_loop_admission_decision_document as admission_decision_document,
    autonomous_loop_admission_review_document as admission_review_document,
    autonomous_loop_compose_store_context,
    current_attempt_reservations,
    current_single_attempt_policy,
    autonomous_loop_reload_and_close_semantic_session,
    autonomous_loop_run_support_session,
    autonomous_loop_strategy_document as strategy_document,
    autonomous_loop_synthesis_document as synthesis_document,
)


class MissionSemanticOutputContractTests(unittest.TestCase):
    def test_ready_unit_schemas_match_the_closed_strategy_function_set(self) -> None:
        expected = {item.value for item in STRATEGY_READY_SESSION_FUNCTIONS}
        synthesis_schema = semantic_output_contract(
            REPO_ROOT, "research_synthesis_outcome"
        ).schema_document
        strategy_schema = semantic_output_contract(
            REPO_ROOT, "research_strategy_decision"
        ).schema_document
        synthesis_enum = synthesis_schema["$defs"]["readyUnit"]["properties"][
            "unit_kind"
        ]["enum"]
        strategy_enum = strategy_schema["$defs"]["readyUnit"]["oneOf"][0][
            "properties"
        ]["unit_kind"]["enum"]
        frontier_enum = strategy_schema["$defs"]["eligibilityItem"][
            "properties"
        ]["unit_kind"]["enum"]
        self.assertEqual(set(synthesis_enum), expected)
        self.assertEqual(len(synthesis_enum), len(expected))
        self.assertEqual(set(strategy_enum), expected)
        self.assertEqual(len(strategy_enum), len(expected))
        self.assertEqual(set(frontier_enum), expected)
        self.assertEqual(len(frontier_enum), len(expected))
        self.assertIn("review", expected)

        generic_ready = copy.deepcopy(
            strategy_document()["decision_capsule"]["selected_ready_unit"]
        )
        generic_ready["unit_kind"] = "review"
        synthesis = synthesis_document()
        synthesis["proposed_ready_units"] = [copy.deepcopy(generic_ready)]
        self.assertTrue(
            validate_research_synthesis_outcome(
                synthesis, repo_root=REPO_ROOT
            ).ok
        )
        strategy = strategy_document()
        strategy["decision_capsule"]["selected_ready_unit"] = generic_ready
        self.assertTrue(
            validate_research_strategy_decision(
                strategy, repo_root=REPO_ROOT
            ).ok
        )

        for function in (
            *(item.value for item in CONTROLLER_ONLY_SESSION_FUNCTIONS),
            "admission_preparation",
            "validation",
        ):
            with self.subTest(function=function):
                forbidden = copy.deepcopy(generic_ready)
                forbidden["unit_kind"] = function
                synthesis = synthesis_document()
                synthesis["proposed_ready_units"] = [copy.deepcopy(forbidden)]
                self.assertFalse(
                    validate_research_synthesis_outcome(
                        synthesis, repo_root=REPO_ROOT
                    ).ok
                )
                strategy = strategy_document()
                strategy["decision_capsule"]["selected_ready_unit"] = forbidden
                self.assertFalse(
                    validate_research_strategy_decision(
                        strategy, repo_root=REPO_ROOT
                    ).ok
                )

    def test_contract_digests_are_exact_schema_bytes(self) -> None:
        for kind, relative in (
            (
                "research_synthesis_outcome",
                RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH,
            ),
            (
                "research_strategy_decision",
                RESEARCH_STRATEGY_DECISION_SCHEMA_REPO_PATH,
            ),
            (
                "research_admission_review_outcome",
                RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH,
            ),
            (
                "research_admission_decision_outcome",
                RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH,
            ),
        ):
            expected = hashlib.sha256((REPO_ROOT / relative).read_bytes()).hexdigest()
            self.assertEqual(semantic_output_contract_digest(REPO_ROOT, kind), expected)
            contract = semantic_output_contract(REPO_ROOT, kind)
            self.assertEqual(contract.schema_sha256, expected)
            self.assertEqual(contract.schema_repo_path, relative)
            self.assertEqual(contract.schema_document["type"], "object")

    def test_all_synthesis_dispositions_are_closed_and_proof_neutral(self) -> None:
        for disposition in (
            "candidate_update",
            "refutation",
            "open_question",
            "no_result",
        ):
            with self.subTest(disposition=disposition):
                result = validate_research_synthesis_outcome(
                    synthesis_document(disposition=disposition),
                    repo_root=REPO_ROOT,
                )
                self.assertTrue(result.ok, result.failure)
                self.assertIs(type(result.value), ResearchSynthesisOutcome)
                self.assertEqual(result.value.canonical_effect, "none")
                self.assertEqual(result.value.mathematical_effect, "none")

    def test_synthesis_rejects_mixed_disposition_and_forward_argument_reference(self) -> None:
        mixed = synthesis_document(disposition="candidate_update")
        mixed["refutation"] = synthesis_document(disposition="refutation")[
            "refutation"
        ]
        result = validate_research_synthesis_outcome(mixed, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "semantic_output_disposition_invalid")

        forward = synthesis_document(disposition="candidate_update")
        forward["candidate"]["argument_steps"][0]["premise_refs"] = ["step.2"]
        result = validate_research_synthesis_outcome(forward, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(
            result.failure.code,
            "semantic_output_candidate_argument_invalid",
        )

    def test_candidate_cannot_claim_review_readiness_with_known_debt(self) -> None:
        document = synthesis_document(disposition="candidate_update")
        document["candidate"]["proposed_lifecycle"] = (
            "ready_for_independent_review"
        )
        result = validate_research_synthesis_outcome(document, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(
            result.failure.code,
            "semantic_output_candidate_readiness_invalid",
        )

    def test_strategy_value_is_strict_but_carries_no_transition_authority(self) -> None:
        result = validate_research_strategy_decision(
            strategy_document(),
            repo_root=REPO_ROOT,
        )
        self.assertTrue(result.ok, result.failure)
        self.assertIs(type(result.value), ResearchStrategyDecision)
        self.assertEqual(result.value.canonical_effect, "none")

        extra = copy.deepcopy(strategy_document())
        extra["decision_capsule"]["unreviewed_hint"] = True
        result = validate_research_strategy_decision(extra, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "semantic_output_contract_invalid")

    def test_admission_agent_outputs_are_proposals_without_role_authority(self) -> None:
        for disposition in ("supports", "rejects"):
            review = validate_research_admission_review_outcome(
                admission_review_document(disposition=disposition),
                repo_root=REPO_ROOT,
            )
            self.assertTrue(review.ok, review.failure)
            self.assertEqual(review.value.canonical_effect, "none")
        for rejected in (False, True):
            decision = validate_research_admission_decision_outcome(
                admission_decision_document(rejected=rejected),
                repo_root=REPO_ROOT,
            )
            self.assertTrue(decision.ok, decision.failure)
            self.assertEqual(decision.value.canonical_effect, "none")

        contradiction = admission_review_document(disposition="supports")
        contradiction["blocking_objections"] = admission_review_document(
            disposition="rejects"
        )["blocking_objections"]
        review = validate_research_admission_review_outcome(
            contradiction,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(review.ok)
        self.assertEqual(
            review.failure.code,
            "semantic_output_admission_review_invalid",
        )

        unauthorized = admission_decision_document(rejected=True)
        unauthorized["disposition"] = "authorize_exact_delta"
        decision = validate_research_admission_decision_outcome(
            unauthorized,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(decision.ok)
        self.assertEqual(
            decision.failure.code,
            "semantic_output_admission_decision_invalid",
        )


class StoreBoundMissionSemanticOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = StoreBoundMissionSemanticOutputFixture(self)

    def test_loader_reads_only_exact_store_bound_final_message(self) -> None:
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()
        verified = load_verified_session_semantic_output(
            store=self.fixture.store,
            cas=EvidenceCAS(self.fixture.store.paths),
            mission_bundle=self.fixture.settled_mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
            actor="semantic-output-reader",
        )
        self.assertIs(type(verified), VerifiedSessionSemanticOutput)
        self.assertIs(type(verified.value), ResearchSynthesisOutcome)
        self.assertEqual(
            verified.attempt_id,
            self.fixture.journal.list_attempts()[0].attempt_id,
        )
        self.assertEqual(
            verified.context_digest,
            self.fixture.store.read_mission_attempt_snapshot(
                session_id="session.1"
            ).intent["envelope"]["context_digest"],
        )
        snapshot = self.fixture.store.read_mission_attempt_snapshot(
            session_id="session.1"
        )
        receipt = next(
            item
            for item in snapshot.result_receipts
            if item["envelope_digest"] == verified.result_digest
        )
        self.assertEqual(verified.finished_at, receipt["envelope"]["finished_at"])
        with self.assertRaisesRegex(ValueError, "issuer binding is stale"):
            replace(verified, finished_at="2026-08-04T12:03:00Z")
        verified.verify_issued()
        self.fixture.store.verify_integrity()

    def test_loader_rejects_noncurrent_mission_bundle(self) -> None:
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()
        with self.assertRaisesRegex(ValueError, "exact current WorkspaceStore Mission"):
            load_verified_session_semantic_output(
                store=self.fixture.store,
                cas=EvidenceCAS(self.fixture.store.paths),
                mission_bundle=self.fixture.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )

    def test_verified_synthesis_closes_its_session_exactly_once(self) -> None:
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()
        settled = self.fixture.store.read_mission_runtime_snapshot().mission_bundle
        verified = load_verified_session_semantic_output(
            store=self.fixture.store,
            cas=EvidenceCAS(self.fixture.store.paths),
            mission_bundle=settled,
            session_id="session.1",
            repo_root=REPO_ROOT,
            actor="semantic-output-reader",
        )

        closed = record_verified_session_semantic_outcome(settled, verified)
        self.assertTrue(closed.ok, closed.failure)
        session = next(
            item
            for item in closed.value.document["sessions"]
            if item["session_id"] == "session.1"
        )
        self.assertEqual(session["lifecycle"], "closed")
        self.assertEqual(
            session["semantic_outcome_binding"]["outcome_class"],
            "noncandidate",
        )
        self.assertEqual(
            session["semantic_outcome_binding"]["result_digest"],
            verified.result_digest,
        )
        self.assertEqual(
            closed.value.document["reservations"],
            settled.document["reservations"],
        )
        self.assertTrue(
            all(
                item["status"] in {"reserved", "held"}
                for item in closed.value.document["reservations"]
                if item["session_id"] == "session.1"
            )
        )

        duplicate = record_verified_session_semantic_outcome(closed.value, verified)
        self.assertFalse(duplicate.ok)
        self.assertEqual(
            duplicate.failure.code,
            "mission_semantic_outcome_stale",
        )

    def test_verified_worker_strategy_is_proposal_only_and_closes_session(self) -> None:
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        self.assertTrue(campaign.ok, campaign.failure)
        canonical = campaign.value.canonical_snapshot
        projections = project_autonomous_context(canonical)
        self.assertTrue(projections.ok, projections.failure)
        vector = canonical.authority_vector
        fixture = StoreBoundMissionSemanticOutputFixture(
            self,
            canonical_authority={
                "source_class": vector.source_class.value,
                "canonical_state_sha256": vector.canonical_state_sha256,
                "canonical_schema_version": vector.canonical_schema_version,
            },
            session_count_ceiling=2,
            allow_no_program=True,
        )
        fixture.arrange_output(fixture.exact_output())
        fixture.execute()
        autonomous_loop_reload_and_close_semantic_session(
            fixture,
            session_id="session.1",
            command_id="semantic.close.strategy-prerequisite.1",
        )
        input_references = (
            {
                "kind": "branch",
                "identity": "branch.theta",
                "revision": 1,
            },
        )
        composed_context = autonomous_loop_compose_store_context(
            store=fixture.store,
            canonical_snapshot=canonical,
            projections=projections.value,
            topology="mission_support",
            session_id="session.support.strategy.1",
            context_id="context.support.strategy.1",
            semantic_output_kind="research_strategy_decision",
            mission_id="mission.1",
            support_function="strategy_work",
            exact_question="Select the exact successor Strategy state.",
            input_references=input_references,
            repo_root=REPO_ROOT,
        )
        request = MissionSupportSessionRequest(
            composed_context=composed_context,
            resource_reservations=current_attempt_reservations(
                identity_prefix="reservation.support.1",
            ),
            attempt_policy=current_single_attempt_policy(),
        )
        plan_and_activate_mission_support_session(
            fixture.store,
            adapter=fixture.adapter,
            lease=fixture.lease,
            canonical_snapshot=canonical,
            projections=projections.value,
            request=request,
            actor="semantic-output-fixture",
        )
        active = fixture.store.read_mission_runtime_snapshot().mission_bundle
        support_session = next(
            item
            for item in active.document["sessions"]
            if item["session_id"] == request.session_id
        )
        decision_document = strategy_document()
        decision_document.update(
            {
                "mission_id": support_session["mission_id"],
                "mission_revision": support_session["mission_revision"],
                "session_id": support_session["session_id"],
                "session_revision": support_session["revision"],
                "context_id": support_session["context_id"],
                "context_revision": support_session["context_revision"],
                "output_contract_sha256": support_session[
                    "output_contract_sha256"
                ],
            }
        )
        fixture.arrange_output(decision_document)
        configuration = replace(
            fixture.configuration,
            configuration_id="configuration.support.strategy.1",
            output_root=str(fixture.root / "provider-output-support"),
        )
        prepared = prepare_mission_session_attempt(
            store=fixture.store,
            lease=fixture.lease,
            adapter=fixture.adapter,
            mission_bundle=active,
            session_id=request.session_id,
            configuration=configuration,
            repo_root=REPO_ROOT,
            actor="semantic-output-fixture",
        )
        self.assertEqual(prepared.status, "prepared")
        self.assertFalse(prepared.provider_launch_performed)
        dispatched = dispatch_prepared_mission_session_attempt(
            store=fixture.store,
            lease=fixture.lease,
            adapter=fixture.adapter,
            mission_bundle=active,
            session_id=request.session_id,
            repo_root=REPO_ROOT,
            actor="semantic-output-fixture",
        )
        self.assertEqual(dispatched.status, "settled")
        self.assertTrue(dispatched.provider_launch_performed)
        attempt_snapshot = fixture.store.read_mission_attempt_snapshot(
            session_id=request.session_id
        )
        self.assertEqual(attempt_snapshot.intent["envelope"]["schema_version"], 5)
        result_envelope = attempt_snapshot.result_receipts[0]["envelope"]
        self.assertEqual(result_envelope["schema_version"], 5)
        self.assertIsNone(result_envelope["branch_id"])
        self.assertIsNone(result_envelope["strategy_id"])
        settled = fixture.store.read_mission_runtime_snapshot().mission_bundle
        reservation_prestate = settled.document["reservations"]
        verified = load_verified_session_semantic_output(
            store=fixture.store,
            cas=EvidenceCAS(fixture.store.paths),
            mission_bundle=settled,
            session_id=request.session_id,
            repo_root=REPO_ROOT,
            actor="semantic-output-reader",
        )
        applied = record_verified_session_semantic_outcome(settled, verified)
        self.assertTrue(applied.ok, applied.failure)
        closed_session = next(
            item
            for item in applied.value.document["sessions"]
            if item["session_id"] == request.session_id
        )
        self.assertEqual(closed_session["lifecycle"], "closed")
        self.assertEqual(
            closed_session["semantic_outcome_binding"]["outcome_class"],
            "strategy_proposal",
        )
        revised_strategy = next(
            item
            for item in applied.value.document["strategies"]
            if item["strategy_id"] == "strategy.theta.1"
        )
        self.assertEqual(revised_strategy["revision"], 1)
        self.assertFalse(
            any(
                item["lifecycle"] != "closed"
                and item["authorization_id"] == "auth.child.2"
                for item in applied.value.document["sessions"]
            )
        )
        self.assertEqual(
            applied.value.document["reservations"],
            reservation_prestate,
        )
        self.assertTrue(
            all(
                item["status"] in {"reserved", "held"}
                for item in applied.value.document["reservations"]
                if item["session_id"] == request.session_id
            )
        )
        duplicate = record_verified_session_semantic_outcome(applied.value, verified)
        self.assertFalse(duplicate.ok)
        self.assertEqual(
            duplicate.failure.code,
            "mission_semantic_outcome_stale",
        )

    def test_generic_review_produces_and_closes_a_synthesis_outcome(self) -> None:
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        self.assertTrue(campaign.ok, campaign.failure)
        canonical = campaign.value.canonical_snapshot
        projections = project_autonomous_context(canonical)
        self.assertTrue(projections.ok, projections.failure)
        vector = canonical.authority_vector
        fixture = StoreBoundMissionSemanticOutputFixture(
            self,
            canonical_authority={
                "source_class": vector.source_class.value,
                "canonical_state_sha256": vector.canonical_state_sha256,
                "canonical_schema_version": vector.canonical_schema_version,
            },
            session_count_ceiling=2,
            allow_no_program=True,
        )
        fixture.arrange_output(fixture.exact_output())
        fixture.execute()
        autonomous_loop_reload_and_close_semantic_session(
            fixture,
            session_id="session.1",
            command_id="semantic.close.generic-review-prerequisite.1",
        )
        verified = autonomous_loop_run_support_session(
            fixture,
            canonical_snapshot=canonical,
            projections=projections.value,
            support_function="review",
            semantic_output_kind="research_synthesis_outcome",
            session_id="session.support.review.1",
            context_id="context.support.review.1",
            exact_question="Independently review the exact current Branch.",
            input_references=(
                {
                    "kind": "branch",
                    "identity": "branch.theta",
                    "revision": 1,
                },
            ),
            output_document=synthesis_document(),
        )
        settled = fixture.store.read_mission_runtime_snapshot().mission_bundle
        closed = record_verified_session_semantic_outcome(settled, verified)
        self.assertTrue(closed.ok, closed.failure)
        session = next(
            item
            for item in closed.value.document["sessions"]
            if item["session_id"] == verified.session_id
        )
        self.assertEqual(session["lifecycle"], "closed")
        self.assertEqual(
            session["semantic_outcome_binding"]["outcome_class"],
            "noncandidate",
        )

    def test_loader_rejects_unbound_schema_claim(self) -> None:
        wrong = self.fixture.exact_output()
        wrong["output_contract_sha256"] = "f" * 64
        self.fixture.arrange_output(wrong)
        self.fixture.execute()
        with self.assertRaisesRegex(ValueError, "exact dispatched Mission Session"):
            load_verified_session_semantic_output(
                store=self.fixture.store,
                cas=EvidenceCAS(self.fixture.store.paths),
                mission_bundle=self.fixture.settled_mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )

    def test_loader_rejects_settled_generic_artifact(self) -> None:
        self.fixture.arrange_output(self.fixture.exact_output(), name="result")
        self.fixture.execute()
        with self.assertRaisesRegex(ValueError, "exactly one Workstation-sealed"):
            load_verified_session_semantic_output(
                store=self.fixture.store,
                cas=EvidenceCAS(self.fixture.store.paths),
                mission_bundle=self.fixture.settled_mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )

if __name__ == "__main__":
    unittest.main()
