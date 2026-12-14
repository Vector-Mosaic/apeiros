"""Live intermediate Admission through real participant and canonical read boundaries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from contextvars import Context, copy_context
from unittest.mock import patch

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from current_participant_admission_fixture import (
    _assign_formal, _evidence_ref, current_participant_admission_case_fixture, open_complete_case,
)
import test_bsd_mission_genesis_cli as bsd_genesis
from test_bsd_opening_science import BSDOpeningScienceTests
from test_complete_claim_admission import FINITE_SUM_RECONSTRUCTION
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.complete_claim_admission import AdmissionEvidenceRef
from research_core.intermediate_admission import intermediate_decision_id
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.research_model import deep_thaw
from research_core.scientific_target import RH, BSD
from research_core.workspace_store import StaleCommandError, WorkspaceStoreError


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class IntermediateAdmissionHarness(unittest.TestCase):
    project = RH

    def setUp(self):
        # Keep an unrelated, genuine complete-target A1 open throughout the test.
        self.existing = current_participant_admission_case_fixture(self, commissioning_project_id=self.project.project_id)
        self.h = self.existing.harness
        self.interface = self.existing.interface
        self.author = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.intermediate-author", role="researcher")
        self.reader = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.intermediate-reader", role="researcher")

    def read_item(self, handle, *, interface=None, binding=None):
        response = (interface or self.interface).execute_participant_research_read({
            "mode": "retrieve", "selection": {"mode": "read",
                "purpose": "Identify the statement and the exact premises available to this researcher.",
                "ids": [handle]},
        }, binding=self.reader if binding is None else binding, participant_query_context={"cursor_mac_key": "de" * 32})
        items = response["result"]["items"]
        self.assertEqual(len(items), 1, response)
        return json.loads(items[0]["readable_content"])

    def candidate(self, label, statement, derivation, *, identity=None, supporting_refs=(), **qualifications):
        if identity is None:
            identity = "candidate.intermediate-" + label
        request = {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": "record_candidate",
            "input": {
                "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
                "exact_statement": statement, "mechanism": derivation,
                "scope_and_reach": "A bounded fixture statement about the source identity.",
                "standing": {"status": "open", "basis": "Submitted for independent intermediate review."},
                "non_inferences": ["No complete-target verdict."],
                **qualifications,
            },
        }
        if supporting_refs:
            request["input"]["supporting_refs"] = list(supporting_refs)
        result = self.interface.execute_participant_semantic_operation(request, binding=self.author,
            operation_id="intermediate-fixture.candidate." + label)
        self.assertEqual(result["status"], "completed", result)
        saved = self.h.store.read_candidate_revision(mission_id=self.h.mission_id, candidate_id=identity)
        return {"id": "candidate:" + identity, "revision": saved["revision"],
                "payload_sha256": saved["payload_digest"]}

    def review_case(self, label, candidate_ref, *, claim_id, expected_head, dependencies, change_basis,
                    release_subjects=(), review_limitations=()):
        def check_release_subjects(packet):
            rows = [row for row in packet["items"] if row["role"] == "proof_criterion_release_subject"]
            self.assertCountEqual([(deep_thaw(row["reference"]), deep_thaw(row["document"])) for row in rows],
                                  [(item["current_ref"], item["document"]) for item in release_subjects])

        prefix = "intermediate-fixture." + label
        opened = self.interface.open_participant_admission_case({
            "candidate_ref": candidate_ref, "intermediate": {"claim_id": claim_id,
                "expected_head": expected_head, "dependencies": dependencies, "change_basis": change_basis},
        }, binding=self.h.role1, operation_id=prefix + ".open")
        self.assertEqual(opened["canonical_effect"], "none")
        case_ref = _evidence_ref(opened["case_ref"])
        target = {"kind": "evidence", "identity": case_ref.evidence_id, "revision": case_ref.revision,
                  "payload_sha256": case_ref.payload_sha256}
        reviewer, review_grant = _assign_formal(self.h, self.interface, self.existing.context_ref,
            "admission_reviewer", target, name=label + "-reviewer")
        packet = self.interface.execute_participant_formal({"mode": "retrieve"},
            binding=reviewer, grant=review_grant)
        self.assertEqual(packet["case_ref"], opened["case_ref"])
        roles = {row["role"] for row in packet["items"]}
        self.assertTrue({"frozen_intermediate_candidate", "admission_case"} <= roles)
        check_release_subjects(packet)
        self.assertEqual([deep_thaw(row["reference"]) for row in packet["items"]
            if row["role"] == "relied_canonical_claim"], dependencies)
        self.assertEqual([deep_thaw(row["reference"]) for row in packet["items"]
            if row["role"] == "canonical_claim_being_corrected"], [expected_head] if expected_head else [])
        self.assertEqual(review_grant["candidate_ref"]["payload_sha256"], candidate_ref["payload_sha256"])
        reviewed = self.interface.execute_participant_formal({
            "mode": "submit", "disposition": "no_material_objection",
            "review_finding": "The stated consequence follows in the domain of this fixed engineering example.",
            **({"limitations": list(review_limitations)} if review_limitations else {}),
        }, grant=review_grant, binding=reviewer, operation_id=prefix + ".review")
        self.assertEqual(reviewed["canonical_effect"], "none")
        admitter, decision_grant = _assign_formal(self.h, self.interface, self.existing.context_ref,
            "admitter", target, name=label + "-admitter")
        self.assertEqual(deep_thaw(decision_grant["review_ref"]), _evidence_ref(reviewed["record_ref"]).to_payload())
        decision_packet = self.interface.execute_participant_formal({"mode": "retrieve"},
            grant=decision_grant, binding=admitter)
        check_release_subjects(decision_packet)
        self.assertEqual([row["reference"] for row in decision_packet["items"]
            if row["role"] == "independent_admission_review"], [decision_grant["review_ref"]])
        return admitter, decision_grant

    def publish(self, label, candidate_ref, *, claim_id, expected_head, dependencies, change_basis):
        admitter, decision_grant = self.review_case(label, candidate_ref, claim_id=claim_id,
            expected_head=expected_head, dependencies=dependencies, change_basis=change_basis)
        decision = {"mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": "The exact reviewed statement and its specified scope are admitted in the fixture."}
        original = "intermediate-fixture." + label + ".decision"
        published = self.interface.execute_participant_formal(decision,
            grant=decision_grant, binding=admitter, operation_id=original)
        self.assertEqual(published["canonical_effect"], "published_intermediate_claim")
        self.assertEqual(published["mathematical_effect"], "admitted_intermediate_claim")
        self.assertEqual(published["candidate_a1_effect"], "none")
        self.assertEqual(published["public_effect"], "none")
        published_item = self.read_item("canonical:claims/" + claim_id)
        self.assertEqual(published_item["current_ref"], deep_thaw(published["published_claim"]))

        prior_cut = self.h.store.read_metadata()["current_project_commit"]
        with self.assertRaises(MissionInterfaceError):
            self.interface.execute_participant_formal(decision, grant=decision_grant,
                binding=admitter, operation_id=original)
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], prior_cut)
        return original, admitter, _evidence_ref(published["record_ref"])

    def check_complete_target_rechecks_its_published_premise_before_each_positive_effect(self):
        from pathlib import Path
        import tempfile
        from current_participant_admission_fixture import open_complete_case
        from research_core.canonical_admission import prepare_admitted_research_state
        from research_core.canonical_snapshot import canonical_state_path_for_project, load_canonical_snapshot
        from research_core.workspace_paths import attest_current_principal

        claim_id = "claim.terminal-premise-fixture"
        candidate = self.candidate("terminal-premise", "A fixed positive input has positive square.",
                                   "The square of a positive real number is positive.")
        self.publish("terminal-premise", candidate, claim_id=claim_id, expected_head=None,
                     dependencies=[], change_basis="A scoped premise for two engineering cases.")
        published = self.read_item("canonical:claims/" + claim_id)
        source = published["publication_ref"]
        selector = {"id": "evidence:" + source["evidence_id"], "revision": source["revision"]}
        def reviewed_case(label):
            case = open_complete_case(self, self.h, self.interface, self.existing.context_ref,
                                      label=label, supporting_refs=[selector])
            actor, grant = case.assign("admission_reviewer", name=label + "-review")
            self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
                "reconstruction": FINITE_SUM_RECONSTRUCTION,
                "review_finding": "Typed engineering fixture with a selected intermediate premise."},
                grant=grant, binding=actor, operation_id=case.operation_ids["review"])
            actor, grant = case.assign("admitter", name=label + "-admitter")
            return case, actor, grant
        def authorize(case, actor, grant):
            return self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
                "verified_reconstruction": grant["review_ref"]["payload_sha256"],
                "decision_basis": "The engineering case relies on its exact frozen premise."},
                grant=grant, binding=actor, operation_id=case.operation_ids["decision"])

        first = reviewed_case("terminal-with-current-premise")
        decision_ref = _evidence_ref(authorize(*first)["record_ref"])
        pending = reviewed_case("terminal-with-changing-premise")
        correction = self.candidate("terminal-premise-change", "The square of one is one.", "Multiply one by itself.")
        self.publish("terminal-premise-change", correction, claim_id=claim_id, expected_head=published["current_ref"],
                     dependencies=[], change_basis="Restrict the premise after the terminal Case was reviewed.")
        with self.assertRaisesRegex((MissionInterfaceError, WorkspaceStoreError), "premise|reassessment"):
            authorize(*pending)
        store = self.h.store
        mission_id = self.h.mission_id
        decision = store.read_complete_claim_admission_decision(decision_ref)
        metadata = store.read_metadata()
        store.prepare_inactive_participant(mission_id=mission_id, principal_attestation=attest_current_principal(),
            expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with self.assertRaisesRegex(WorkspaceStoreError, "premise|reassessment"):
            store.read_participant_admission(mission_id=mission_id, admission_decision_ref=decision_ref)
        with store.direct_recovery_read_scope():
            stopped = store.read_observation_cut()
        predecessor = {k: stopped[k] for k in ("project_commit", "root_digest", "canonical_authority_digest")}
        predecessor["source_root_identity"] = stopped["root_identity"]
        state, _, _ = prepare_admitted_research_state(deep_thaw(self.h.fixture.canonical_snapshot.state), decision)
        with tempfile.TemporaryDirectory() as target_dir:
            path = Path(target_dir) / canonical_state_path_for_project(store.project_id)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(state) + "\n")
            target = load_canonical_snapshot(Path(target_dir), project_id=store.project_id, source_commit="c" * 40)
            self.assertTrue(target.ok, target.failure)
            with self.assertRaisesRegex(WorkspaceStoreError, "premise|reassessment"):
                store.rebind_admitted_result(mission_id=mission_id, admission_decision_ref=decision_ref,
                    source_canonical_authority_digest=predecessor["canonical_authority_digest"],
                    target_canonical_snapshot=target.value, selected_release_sha="c" * 40,
                    predecessor_cut=predecessor)
        self.assertIsNone(store.read_admitted_result(mission_id))
        with store.direct_recovery_read_scope():
            self.assertEqual(store.read_observation_cut(), stopped)


class CurrentIntermediateAdmissionTests(IntermediateAdmissionHarness):
    def test_live_reviewed_theta_criterion_reaches_fresh_researcher_without_terminal_effect(self):
        from research_core.canonical_items import canonical_item_read
        from test_discovery_feed import assert_reviewed_criterion_consumers

        store = self.h.store
        mission = self.h.mission_id
        writer_epoch = store.read_metadata()["current_writer_epoch"]
        self.assertIsNotNone(writer_epoch)
        target = "claim.T-001"
        obligation = "obligation.stieltjes"
        handles = ["canonical:claims/" + target, "canonical:obligations/" + obligation]
        criterion_id = "claim.T-001.proof-criterion"

        # Exercise the same two independent publications as the real workflow.
        # All submissions in this store are authored engineering inputs.
        lemma = self.candidate("ladder-equivalence", "Either complete fixed Hankel ladder implies the other.",
            "Use the moment equivalence for the canonical xi sequence.")
        self.publish("ladder-equivalence", lemma, claim_id="claim.C-163", expected_head=None,
                     dependencies=[], change_basis="Retain the equivalence for this fixture.")
        premise = self.read_item("canonical:claims/claim.C-163")
        premise_ref = premise["current_ref"]
        evidence = premise["publication_ref"]
        statement = ("If the theta source gives positivity at every order for either one fixed ladder, "
                     "that ladder suffices for the Stieltjes obligation and the theta target.")
        gap = "An all-order positivity argument from the theta source remains open."
        candidate = self.candidate("theta-proof-criterion", statement,
            "Apply the admitted fixed-ladder equivalence to the independently established channel.",
            objects=[target, obligation], hypotheses=["The moments are those of the canonical xi sequence."],
            gaps=[gap], supporting_refs=[{"id": "evidence:" + evidence["evidence_id"], "revision": evidence["revision"]}])

        prior_cut = store.read_metadata()["current_project_commit"]
        original_subjects = [self.read_item(handle) for handle in handles]
        self.assertIn("must_prove_both_channels", original_subjects[0]["document"]["proof_restrictions"])
        self.assertEqual(original_subjects[1]["document"]["proof_status"], "unproved")
        for original in original_subjects:
            self.assertNotIn("proof_criterion", original)
        reviewer_limit = "Only the stated canonical sequence is covered."
        decision_limit = "A proof of the source inequality is still required."
        admitter, grant = self.review_case("theta-proof-criterion", candidate, claim_id=criterion_id,
            expected_head=None, dependencies=[premise_ref], change_basis="Recognize either complete fixed ladder.",
            release_subjects=original_subjects, review_limitations=[reviewer_limit])
        decision = self.interface.execute_participant_formal({
            "mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": "Admit the conditional sufficiency and its exact scope.",
            "limitations": [decision_limit],
        }, grant=grant, binding=admitter, operation_id="intermediate-fixture.theta-proof-criterion.decision")
        self.assertEqual(decision["canonical_effect"], "published_intermediate_claim")
        criterion_ref = deep_thaw(decision["published_claim"])
        self.assertEqual((criterion_ref["identity"], criterion_ref["revision"]), (criterion_id, 1))

        new_reader = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.theta-criterion-reader", role="researcher")
        fresh = MissionInterface.open(store.paths.root, store.project_id, mission,
                                      canonical_snapshot=self.h.fixture.canonical_snapshot)
        for handle, original in zip(handles, original_subjects):
            with self.subTest(handle=handle):
                subject = self.read_item(handle, interface=fresh, binding=new_reader)
                self.assertEqual(subject["document"], original["document"])
                self.assertEqual(subject["current_ref"], original["current_ref"])
                self.assertEqual(subject["proof_requirement_standing"], "reviewed_sufficient_route_applies")
                criterion = subject["proof_criterion"]
                self.assertEqual(criterion["exact_statement"], statement)
                self.assertEqual(criterion["claim"]["gaps"], [gap])
                self.assertEqual(criterion["dependencies"], [premise_ref])
                self.assertEqual(criterion["reference"], criterion_ref)
                self.assertEqual(criterion["premise_conflicts"], [])
                self.assertEqual(criterion["review_limitations"], [reviewer_limit])
                self.assertEqual(criterion["decision_limitations"], [decision_limit])
                self.assertEqual(criterion["decision_ref"], _evidence_ref(decision["record_ref"]).to_payload())
                linked = self.read_item(criterion["handle"], interface=fresh, binding=new_reader)
                self.assertEqual(linked["current_ref"], criterion_ref)
                with fresh._store.direct_recovery_read_scope():
                    historical = canonical_item_read(fresh, handle, cut=prior_cut)
                historical_document = json.loads(historical["readable_content"])
                self.assertEqual(historical_document["project_commit_cut"], prior_cut)
                self.assertEqual(historical_document["document"], original["document"])
                self.assertNotIn("proof_criterion", historical_document)

        assert_reviewed_criterion_consumers(self, fresh, criterion_handle=f"canonical:claims/{criterion_id}@1",
            before_cut=prior_cut, after_cut=store.read_metadata()["current_project_commit"])

        complete = self.existing.candidate_ref
        with self.assertRaisesRegex((MissionInterfaceError, ValueError, WorkspaceStoreError), "non-A1|[Cc]omplete.target"):
            self.interface.open_participant_admission_case({
                "candidate_ref": {"id": "candidate:" + complete.candidate_id, "revision": complete.revision,
                                  "payload_sha256": complete.digest_sha256},
                "intermediate": {"claim_id": criterion_id, "expected_head": criterion_ref,
                                 "dependencies": [premise_ref], "change_basis": "Attempt a complete target verdict."},
            }, binding=self.h.role1, operation_id="intermediate-fixture.theta-criterion-ineligible")
        self.assertEqual(store.read_intermediate_publication(mission, criterion_id).claim_ref.to_payload(), criterion_ref)
        self.assertIsNone(store.read_admitted_result(mission))
        self.assertEqual(store.read_metadata()["current_writer_epoch"], writer_epoch)
        a1 = store.read_candidate_a1_binding(candidate_id=complete.candidate_id,
            candidate_revision=complete.revision, candidate_digest=complete.digest_sha256)
        self.assertEqual(a1.hold_lifecycle, "open")

    def check_scientific_orientation(self, child, correction, latest):
        from research_core.context_revision import issue_context_revision_v3
        from research_core.executive_orientation import scientific_context_in_snapshot
        from research_core.mission_operation_contract import _validate_scientific_orientation_relationships

        # These are actual protected intermediate Evidence revisions. Bind them
        # as named uses in a genuine scientific Context in this isolated Store.
        context_id = "context.intermediate-orientation"
        treatments = {}
        for label, published in (("direct", correction), ("dependent", child)):
            ref = published.ref
            source = {"kind": "evidence", "identity": ref.evidence_id, "revision": ref.revision,
                      "payload_sha256": ref.payload_sha256}
            treatments[label] = {"question": "Can this earlier statement still support this treatment?",
                "account": "The treatment uses its precise cited statement.", "qualifications": [],
                "sources": [{"reference": source, "selection": None, "roles": ["reliance"],
                             "why": "This exact mathematical statement is a premise.", "dependency": None}]}
        context = issue_context_revision_v3(authority=self.interface._participant_authority(self.h.role1),
            context_id=context_id, purpose="Expose affected reliance.", question="Which premise changed?",
            treatments=treatments, exposed_treatments=[], known_omissions=[], restricted_uses=[],
            restrictions=[], independence_treatment={"approach": "Synthetic source-selection fixture."})
        response = self.interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_context",
            "input": {"mode": "scientific", "exposure_required": [], "updates": [
                {"context_id": "context:" + context_id, "expected_head": None, "patch": None,
                 "create": deep_thaw(context.document)}]}}, binding=self.h.role1,
            operation_id="intermediate-fixture.scientific-context")
        self.assertEqual(response["status"], "completed", response)
        # As in the independent scientific-orientation fixture, select the
        # Context for projection without changing the Mission's own root binding.
        mission = {"scientific_context_id": context_id}
        with self.interface._store.direct_recovery_read_scope():
            science = scientific_context_in_snapshot(self.interface, {"document": mission})
        self.assertEqual(science["state"], "available")
        _validate_scientific_orientation_relationships({"mission": mission, "scientific_context": science})
        changes = {entry["affected"][0]["treatment_id"]: entry for entry in science["source_changes"]}
        direct = changes["direct"]
        self.assertEqual(direct["state"], "advanced_same_identity")
        self.assertEqual(direct["qualification"]["subject"]["claim"]["exact_statement"], latest.claim["exact_statement"])
        dependent = changes["dependent"]
        self.assertEqual(dependent["state"], "premises_require_reconciliation")
        self.assertEqual(dependent["cited_reference"], dependent["current_reference"])
        conflict, = dependent["qualification"]["subject"]["premise_conflicts"]
        self.assertEqual(conflict["expected"], child.dependencies[0].to_payload())
        self.assertEqual(conflict["current"], latest.claim_ref.to_payload())

    def test_ordinary_evidence_writer_cannot_reserve_or_impersonate_intermediate_records(self):
        from research_core.evidence_store import EvidenceItemRevision
        from research_core.participant_authority import authority_actor
        from research_core.intermediate_admission import (
            INTERMEDIATE_CASE_PREFIX, INTERMEDIATE_CASE_SUBTYPE, INTERMEDIATE_DECISION_PREFIX,
            INTERMEDIATE_DECISION_SUBTYPE, INTERMEDIATE_REVIEW_PREFIX, INTERMEDIATE_REVIEW_SUBTYPE,
            INTERMEDIATE_PUBLICATION_SUBTYPE, published_claim_id,
        )

        capture = self.interface.capture_participant_material_observation({
            "observation_id": "intermediate-forgery", "material_kind": "output",
            "content": "An ordinary participant observation."}, binding=self.author)
        kind, capture_id = self.interface._parse_record_id(capture["material_id"])
        self.assertEqual(kind, "capture")
        authority = self.interface._participant_authority(self.author)
        store = self.h.store
        cut = store.read_metadata()["current_project_commit"]
        for reserved_id, reserved_type in (
            (INTERMEDIATE_CASE_PREFIX + "a" * 64, INTERMEDIATE_CASE_SUBTYPE),
            (INTERMEDIATE_REVIEW_PREFIX + "b" * 64, INTERMEDIATE_REVIEW_SUBTYPE),
            (INTERMEDIATE_DECISION_PREFIX + "c" * 64, INTERMEDIATE_DECISION_SUBTYPE),
            (published_claim_id(self.h.mission_id, "claim.fixture"), INTERMEDIATE_PUBLICATION_SUBTYPE),
        ):
            for identity, subtype in ((reserved_id, "evidence_meaning"), ("evidence.fixture", reserved_type)):
                with self.subTest(identity=identity, subtype=subtype):
                    record = EvidenceItemRevision(evidence_id=identity, revision=1, subtype=subtype,
                        subject={"mission_id": self.h.mission_id, "finding": "A recorded observation."},
                        exact_scope="The submitted observation", rigor="direct", limitations=(),
                        non_inferences=("No RH inference.",), security_classification="workspace_internal",
                        retention="mission", blob_roles=(), availability_state="verified_available")
                    with self.assertRaisesRegex(ValueError, "dedicated role-separated route"):
                        store.commit_evidence_meaning_revision(executive_epoch_id=None,
                            record=record, sources=({"source_ordinal": 0, "capture_id": capture_id,
                                "artifact_ordinal": 0, "exact_scope": {"kind": "observation"}},),
                            expected_head_revision=None, expected_head_payload_digest=None, lease=self.h.lease,
                            command_id="ordinary-forgery." + subtype, actor=authority_actor(authority),
                            participant_authority=authority.to_mapping(),
                            expected_canonical_authority_digest=authority.canonical_authority_digest)
        self.assertEqual(store.read_metadata()["current_project_commit"], cut)

    def test_changed_predecessor_and_changed_dependency_block_reviewed_publications_atomically(self):
        seed = self.read_item("canonical:claims/claim.C-02@0")["current_ref"]
        derived = "claim.fixture-derived-before-correction"
        outstanding = []
        for label, identity, prior, dependencies in (
            ("racing-correction", seed["identity"], seed, []),
            ("racing-dependent", derived, None, [seed]),
        ):
            candidate = self.candidate(label, "The integral is one at zero.",
                "Evaluate the original source identity at zero.")
            binding, grant = self.review_case(label, candidate, claim_id=identity, expected_head=prior,
                dependencies=dependencies, change_basis="Use the fixed source identity.")
            outstanding.append((label, binding, grant))

        winner = self.candidate("winning-correction", "At t=0, the normalized integral is one.",
            "At zero the integrand equals one throughout the probability space.")
        self.publish("winning-correction", winner, claim_id=seed["identity"], expected_head=seed,
            dependencies=[], change_basis="Retain only the normalization at zero.")
        winning_ref = self.read_item("canonical:claims/" + seed["identity"])["current_ref"]
        self.assertEqual(winning_ref["revision"], 1)
        store = self.interface._store
        for label, binding, grant in outstanding:
            with self.subTest(label=label):
                operation = "intermediate-fixture." + label + ".decision"
                with patch.object(store, "commit_intermediate_decision", wraps=store.commit_intermediate_decision) as commit:
                    with self.assertRaises(StaleCommandError):
                        self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
                            "decision_basis": "Admit the scope of the original reviewed argument."},
                            grant=grant, binding=binding, operation_id=operation)
                commit.assert_called_once()
                case_ref = AdmissionEvidenceRef.from_payload(grant["case_ref"])
                review_ref = AdmissionEvidenceRef.from_payload(grant["review_ref"])
                self.assertEqual(store.read_intermediate_review(review_ref).case_ref, case_ref)
                with self.assertRaisesRegex(StaleCommandError, "absent"):
                    store.read_evidence_meaning_revision(intermediate_decision_id(case_ref))
                recovered = self.interface.original_participant_operation(operation, binding=binding)
                effects = [effect["participant_operation"]["command_kind"] for effect in recovered["effects"]]
                self.assertIn("commit_raw_capture", effects)
                self.assertNotIn("publish_intermediate_claim", effects)
                self.assertNotIn("commit_intermediate_decision", effects)
        self.assertEqual(store.read_intermediate_publication(self.h.mission_id, seed["identity"]).claim_ref.to_payload(),
                         winning_ref)
        self.assertIsNone(store.read_intermediate_publication(self.h.mission_id, derived))

    def test_forged_review_bytes_and_grant_cannot_change_the_stored_scientific_finding(self):
        from dataclasses import replace

        store = self.interface._store
        commit = store.commit_intermediate_review
        original_records = []

        def attempt_forgery_before_real_review(**kwargs):
            genuine = kwargs["record"]
            prior_cut = store.read_metadata()["current_project_commit"]
            altered_text = replace(genuine, review_finding="This is not what the reviewer submitted.")
            altered_grant = replace(genuine, reviewer=replace(genuine.reviewer, grant_digest_sha256="0" * 64))
            for forged, reason in ((altered_text, "captured scientific submission"), (altered_grant, "personal grant")):
                with self.subTest(reason=reason), self.assertRaisesRegex(StaleCommandError, reason):
                    copy_context().run(commit, **{**kwargs, "record": forged})
                self.assertEqual(store.read_metadata()["current_project_commit"], prior_cut)
                self.assertEqual(store.read_intermediate_case_reviews(genuine.case_ref), ())
            result = commit(**kwargs)
            original_records.append(genuine)
            return result

        candidate = self.candidate("bound-review", "A square of a positive real number is positive.",
                                   "The product of two positive factors is positive.")
        with patch.object(store, "commit_intermediate_review", side_effect=attempt_forgery_before_real_review):
            self.review_case("bound-review", candidate, claim_id="claim.positive-square", expected_head=None,
                             dependencies=[], change_basis="Admit the stated scoped square lemma.")
        genuine, = original_records
        self.assertEqual(store.read_intermediate_case_reviews(genuine.case_ref), (genuine,))

    def test_exact_store_replay_after_a_later_revision_returns_its_original_commit(self):
        claim_id = "claim.fixture-normalization"
        candidate = self.candidate("first-normalization", "At zero, h is positive.",
            "The probability integral at zero is one.")
        store = self.interface._store
        commit = store.commit_intermediate_decision
        recorded = []

        def capture_original_command(**kwargs):
            # The owner derives the exact command ID and effect ordinal from
            # the participant invocation. Retain both as issued on first use.
            invocation = copy_context()
            outcome = commit(**kwargs)
            recorded.append((invocation, kwargs, outcome))
            return outcome

        with patch.object(store, "commit_intermediate_decision", side_effect=capture_original_command):
            self.publish("first-normalization", candidate, claim_id=claim_id, expected_head=None,
                dependencies=[], change_basis="State positivity at zero.")
        (invocation, original_command, original), = recorded
        first_pin = self.read_item("canonical:claims/" + claim_id)["current_ref"]
        replacement = self.candidate("second-normalization", "At zero, h equals one.",
            "The normalized integral of the constant one equals one.")
        self.publish("second-normalization", replacement, claim_id=claim_id, expected_head=first_pin,
            dependencies=[], change_basis="Retain the exact normalization.")
        second_pin = self.read_item("canonical:claims/" + claim_id)["current_ref"]
        self.assertEqual(second_pin["revision"], 2)
        cut = store.read_metadata()["current_project_commit"]
        replayed = invocation.run(commit, **original_command)
        self.assertTrue(replayed.replayed)
        for field in ("command_id", "project_commit", "root_digest", "transition_digest", "result"):
            self.assertEqual(getattr(replayed, field), getattr(original, field))
        self.assertEqual(replayed.result["result"]["published_claim"], first_pin)
        self.assertEqual(store.read_metadata()["current_project_commit"], cut)
        self.assertEqual(store.read_intermediate_publication(self.h.mission_id, claim_id).claim_ref.to_payload(), second_pin)

    def test_live_lemma_then_seed_correction_preserves_old_premise_and_open_rh_case(self):
        from research_core import workspace_store
        from research_core.evidence_store import DeletionDirective
        from test_discovery_feed import assert_published_discovery

        complete_ref = self.existing.candidate_ref
        terminal_selector = {"id": "candidate:" + complete_ref.candidate_id,
            "revision": complete_ref.revision, "payload_sha256": complete_ref.digest_sha256}
        claim_id = "claim.intermediate-source-positivity"
        with self.assertRaises((MissionInterfaceError, ValueError, WorkspaceStoreError)):
            self.interface.open_participant_admission_case({
                "candidate_ref": terminal_selector, "intermediate": {"claim_id": claim_id,
                    "expected_head": None, "dependencies": [], "change_basis": "Exercise the scope boundary."}
            }, binding=self.h.role1, operation_id="intermediate-fixture.complete-ineligible")

        old_seed = self.read_item("canonical:claims/claim.C-02@0")
        seed_ref = old_seed["current_ref"]
        self.assertEqual(seed_ref["revision"], 0)
        current_writer = self.h.store.read_metadata()["current_writer_epoch"]
        self.assertIsNotNone(current_writer)
        statement = "For real t, the positive-source identity implies h(t²)>0."
        child_ref = self.candidate("derived", statement,
            "Under the cited identity h(t²)=E[exp(tY)], the integrand is strictly positive.")
        operation, admitter, decision_ref = self.publish("derived", child_ref, claim_id=claim_id,
            expected_head=None, dependencies=[seed_ref], change_basis="Record the real-axis consequence separately.")
        descendant_handle = "canonical:claims/" + claim_id
        before_correction = self.read_item(descendant_handle)
        self.assertEqual(before_correction["current_ref"]["revision"], 1)
        self.assertEqual(before_correction["document"]["exact_statement"], statement)
        self.assertEqual(before_correction["dependencies"], [seed_ref])
        self.assertEqual(before_correction["decision_ref"], decision_ref.to_payload())
        self.assertEqual(before_correction["premise_conflicts"], [])

        source = before_correction["publication_ref"]
        context_id = "context.positive-treatment"
        premise = {"kind": "evidence", "identity": source["evidence_id"], "revision": source["revision"],
                   "payload_sha256": source["payload_sha256"]}
        unrelated = {"kind": "candidate", "identity": complete_ref.candidate_id, "revision": complete_ref.revision,
                     "payload_sha256": complete_ref.digest_sha256}
        def treatment(question, reference):
            return {"question": question, "account": "Use the exact cited source within its stated scope.",
                    "qualifications": [], "sources": [{"reference": reference, "selection": None,
                    "roles": ["reliance"], "why": "This treatment uses this result.", "dependency": None}]}
        document = {"schema_version": 3, "kind": "first_class_context", "project_id": self.h.store.project_id,
            "mission_id": self.h.mission_id, "context_id": context_id, "purpose": "Separate two mathematical questions.",
            "question": "Which premises enter the real-axis consequence?",
            "treatments": {"real-axis": treatment("What does real-axis positivity imply?", premise),
                           "other": treatment("Does the complete-target approach close?", unrelated)},
            "exposed_treatments": [], "known_omissions": [], "restricted_uses": [], "restrictions": [],
            "independence_treatment": {"basis": "Working research context."}}
        context_request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_context",
            "input": {"mode": "scientific", "updates": [{"context_id": "context:" + context_id,
                     "expected_head": None, "create": document, "patch": None}], "exposure_required": []}}
        recorded = self.interface.execute_participant_semantic_operation(context_request, binding=self.h.role1,
            operation_id="intermediate-fixture.treatment")
        self.assertEqual(recorded["status"], "completed", recorded)
        selected_context = self.h.store.read_context_revision(context_id)
        successor = self.candidate("twice-positive", "Twice h(t²) is positive on the real axis.",
            "Multiply the established positive value by two.",
            supporting_refs=[{"id": "context:" + context_id, "revision": selected_context["revision"],
                              "selection": {"mode": "treatments", "treatment_ids": ["real-axis"]}}])
        proposed = {"claim_id": "claim.twice-positive", "expected_head": None,
                    "dependencies": [], "change_basis": "Apply the exact positive-source lemma."}
        with self.assertRaisesRegex((WorkspaceStoreError, MissionInterfaceError), "omits a published claim"):
            self.interface.open_participant_admission_case({"candidate_ref": successor, "intermediate": proposed},
                binding=self.h.role1, operation_id="intermediate-fixture.omitted-citation")
        opened = self.interface.open_participant_admission_case({
            "candidate_ref": successor, "intermediate": {**proposed, "dependencies": [before_correction["current_ref"]]}},
            binding=self.h.role1, operation_id="intermediate-fixture.pinned-citation")
        frozen = self.h.store.read_intermediate_case(_evidence_ref(opened["case_ref"]))
        self.assertCountEqual([item.to_payload() for item in frozen.source_closure], [
            premise, {"kind": "context", "identity": context_id, "revision": selected_context["revision"],
                      "payload_sha256": selected_context["payload_digest"]}])

        # Restrict a premise in the isolated fixture and check an already-published
        # dependent whose full original argument remains available for inspection.
        replacement = self.candidate("restriction", "At t=0 the identity gives h(0)=1.",
            "The expectation of the constant exp(0Y)=1 equals one.")
        self.publish("restriction", replacement, claim_id="claim.C-02", expected_head=seed_ref,
            dependencies=[], change_basis="In this isolated Store restrict the source identity to t=0.")
        fresh = MissionInterface.open(self.h.store.paths.root, self.h.store.project_id, self.h.mission_id,
                                     canonical_snapshot=self.h.fixture.canonical_snapshot)
        head = self.read_item("canonical:claims/claim.C-02", interface=fresh)
        self.assertEqual(head["current_ref"]["revision"], 1)
        self.assertEqual(head["predecessor"], seed_ref)
        assert_published_discovery(self, fresh, claim_id="claim.C-02", seed_ref=seed_ref, published=head)
        previous = self.read_item("canonical:claims/claim.C-02@0", interface=fresh)
        self.assertEqual(previous["document"], old_seed["document"])
        self.assertEqual(previous["payload_sha256"], seed_ref["payload_sha256"])
        self.assertEqual(previous["temporal_status"], "superseded_at_cut")
        affected = self.read_item(descendant_handle, interface=fresh)
        self.assertEqual(affected["current_ref"], before_correction["current_ref"])
        self.assertEqual(affected["dependencies"], [seed_ref])
        self.assertEqual(affected["premise_conflicts"], [{"reason": "stale", "expected": seed_ref,
            "current": head["current_ref"], "via": claim_id}])
        source = affected["publication_ref"]
        physical = fresh.execute_participant_research_read({"mode": "retrieve", "selection": {
            "mode": "read", "purpose": "Check the publication cited through its original Evidence handle.",
            "ids": [f"evidence:{source['evidence_id']}@{source['revision']}"]}},
            binding=self.reader, participant_query_context={"cursor_mac_key": "de" * 32})["result"]["items"][0]
        self.assertEqual(physical["trust_class"], "semantic_owner_projection")
        status = json.loads(physical["readable_content"])["canonical_item"]
        self.assertEqual(status["current_ref"], affected["current_ref"])
        self.assertEqual(status["premise_conflicts"], affected["premise_conflicts"])

        store, mission_id = self.h.store, self.h.mission_id
        child, child_origin = store.read_intermediate_publication_with_origin(mission_id, claim_id)
        correction, correction_origin = store.read_intermediate_publication_with_origin(mission_id, "claim.C-02")
        self.assertEqual(child.claim_ref.to_payload(), before_correction["current_ref"])
        self.assertEqual(correction.claim_ref.to_payload(), head["current_ref"])
        self.assertLess(child_origin, correction_origin)
        self.assertIsNone(store.read_intermediate_publication(mission_id, claim_id, 1, project_commit=child_origin - 1))
        self.assertIsNone(store.read_intermediate_publication(mission_id, "claim.C-02", project_commit=child_origin))
        self.assertIsNone(store.read_intermediate_publication(mission_id, "claim.C-02", 1, project_commit=child_origin))

        def listed_at(cut):
            results, after, cursors = [], None, set()
            while True:
                records, after = store.list_intermediate_publications(mission_id, project_commit=cut, after=after, limit=1)
                self.assertLessEqual(len(records), 1)
                results.extend(record.claim_ref.to_payload() for record in records)
                if after is None:
                    return results
                self.assertNotIn(after, cursors)
                cursors.add(after)

        self.assertEqual(listed_at(child_origin - 1), [])
        self.assertEqual(listed_at(child_origin), [child.claim_ref.to_payload()])
        self.assertEqual(listed_at(correction_origin), [correction.claim_ref.to_payload(), child.claim_ref.to_payload()])

        # Supersede an actual Mission revision so a historical head lookup
        # must recover its predecessor from the newer serving index.
        revised = self.candidate("normalization", "At t=0, h(0)=1 and log h(0)=0.",
            "The constant integrand has expectation one, whose real logarithm is zero.")
        self.publish("normalization", revised, claim_id="claim.C-02", expected_head=head["current_ref"],
            dependencies=[], change_basis="Include the logarithmic normalization at the same point.")
        latest = store.read_intermediate_publication(mission_id, "claim.C-02")
        self.assertEqual(latest.evidence.revision, 2)
        self.assertEqual(store.read_intermediate_publication(mission_id, "claim.C-02", project_commit=correction_origin), correction)
        self.assertEqual(store.read_intermediate_publication(mission_id, "claim.C-02", 1), correction)
        self.assertIsNone(store.read_intermediate_publication(mission_id, "claim.C-02", 2, project_commit=correction_origin))
        self.assertEqual(listed_at(correction_origin), [correction.claim_ref.to_payload(), child.claim_ref.to_payload()])

        latest_cut = store.read_metadata()["current_project_commit"]
        for cut, restricted in ((latest_cut, latest), (correction_origin, correction)):
            with self.subTest(restricted_revision=restricted.revision):
                # Exercise current security enforcement on a formal basis of
                # the first sorted item, including a historical source cut.
                directive = DeletionDirective(directive_id="directive.restrict-claim-review",
                    authorization_sha256="a" * 64, reason="Protect the selected fixture Review.",
                    evidence_references=((restricted.review_ref.evidence_id, restricted.review_ref.revision),))
                with patch.object(workspace_store, "_closure_security_records", return_value=((directive,), ())):
                    with self.assertRaisesRegex(StaleCommandError, "security-disposed"):
                        store.read_intermediate_publication(mission_id, restricted.claim_id, project_commit=cut)
                    first, continuation = store.list_intermediate_publications(mission_id, project_commit=cut, limit=1)
                    self.assertEqual(first, ())
                    self.assertIsNotNone(continuation)
                    self.assertNotIn(restricted.claim_id, continuation)
                    rest, terminal = store.list_intermediate_publications(mission_id, project_commit=cut,
                                                                          after=continuation, limit=1)
                    self.assertEqual(rest, (child,))
                    self.assertIsNone(terminal)
        with patch("research_core.intermediate_admission_store_read._published_at",
                   side_effect=StaleCommandError("Missing authenticated source")):
            with self.assertRaisesRegex(StaleCommandError, "Missing authenticated source"):
                store.list_intermediate_publications(mission_id, project_commit=latest_cut, limit=1)
        self.check_scientific_orientation(child, correction, latest)

        recovered = fresh.original_participant_operation(operation, binding=admitter)
        self.assertEqual(recovered["state"], "effects_recorded")
        self.assertEqual(deep_thaw(recovered["original_binding"]), deep_thaw(admitter))
        self.assertFalse(recovered["may_reexecute_original_request"])
        publication, = [effect["original_command_result"] for effect in recovered["effects"]
            if effect["participant_operation"]["command_kind"] == "publish_intermediate_claim"]
        self.assertEqual(publication["canonical_effect"], "exact_authorized_delta")
        result = publication["result"]
        self.assertEqual(deep_thaw(result["published_claim"]), before_correction["current_ref"])
        self.assertEqual(result["canonical_effect"], "published_intermediate_claim")
        self.assertEqual(result["mathematical_effect"], "admitted_intermediate_claim")
        for field in ("strategy_effect", "mission_effect", "public_effect"):
            self.assertEqual(result[field], "none")
        self.assertEqual(self.h.store.read_metadata()["current_writer_epoch"], current_writer)
        self.assertIsNone(self.h.store.read_admitted_result(self.h.mission_id))
        a1 = self.h.store.read_candidate_a1_binding(candidate_id=complete_ref.candidate_id,
            candidate_revision=complete_ref.revision, candidate_digest=complete_ref.digest_sha256)
        self.assertEqual(a1.hold_lifecycle, "open")
        self.assertEqual(a1.triage_disposition, "admission_ready")


    def test_complete_target_rechecks_its_published_premise_before_each_positive_effect(self):
        self.check_complete_target_rechecks_its_published_premise_before_each_positive_effect()


class BSDIntermediateAdmissionTests(IntermediateAdmissionHarness):
    project = BSD
    run_genesis = bsd_genesis.BSDMissionGenesisCliTests.run_genesis

    def test_commissioned_case_original_effect_recovers_exact_reviewer_target(self):
        candidate = self.candidate("commission", "The fixture's integer is even.", "It is twice an integer.")
        request = {"commissioned_intermediate_case": {"candidate_ref": candidate, "intermediate": {
            "claim_id": "claim.BSD-COMMISSION-FIXTURE", "expected_head": None, "dependencies": [],
            "change_basis": "Independently examine the stated implication."}}}
        operation = "fixture-commissioned-opening"
        with self.assertRaises(MissionInterfaceError):
            self.interface.open_participant_admission_case(request, binding=self.reader, operation_id=operation + "-unauthorized")
        opened = self.interface.open_participant_admission_case(request, binding=self.h.role1, operation_id=operation)
        with self.assertRaises(MissionInterfaceError):
            self.interface.open_participant_admission_case(request, binding=self.h.role1, operation_id=operation)
        original = self.interface.original_participant_operation(operation, binding=self.h.role1)
        self.assertEqual(original["operation"], "open_commissioned_intermediate_case")
        self.assertEqual(len(original["effects"]), 1)
        case = _evidence_ref(opened["case_ref"])
        self.assertIn({"kind": "evidence", "identity": case.evidence_id, "revision": case.revision,
            "payload_sha256": case.payload_sha256}, original["effects"][0]["participant_operation"]["owner_references"])
        _, grant = self.assign_case(opened, "admission_reviewer", "commission-reviewer")
        self.assertEqual(grant["case_ref"]["evidence_id"], case.evidence_id)

    def setUp(self):
        from research_core.canonical_snapshot import load_canonical_snapshot

        bsd_genesis.BSDMissionGenesisCliTests.setUp(self)
        self.interface, self.h = bsd_genesis.BSDMissionGenesisCliTests.open_organization(self)
        BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.h.role1 = self.h.bootstrap()
        self.h.investigation(self.h.role1, identity="investigation.admission-fixture")
        context = self.h.store.read_context_revision("context.bsd.scientific")
        context_ref = {"id": "context:context.bsd.scientific", "revision": context["revision"],
                       "payload_sha256": context["payload_digest"]}
        self.existing = open_complete_case(self, self.h, self.interface, context_ref, label="unrelated-bsd-a1")
        snapshot = load_canonical_snapshot(bsd_genesis.REPO_ROOT, project_id=BSD.project_id, source_commit=self.release)
        self.assertTrue(snapshot.ok, snapshot.failure)
        self.h.fixture.canonical_snapshot = snapshot.value
        self.author = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.intermediate-author", role="researcher")
        self.reader = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.intermediate-reader", role="researcher")

    def open_lemma(self, label, candidate, *, claim_id, expected_head=None, dependencies=(), change_basis,
                  **options):
        opened = self.interface.open_participant_admission_case({"candidate_ref": candidate, "intermediate": {
            "claim_id": claim_id, "expected_head": expected_head, "dependencies": list(dependencies),
            "change_basis": change_basis, **options}}, binding=self.h.role1, operation_id=label + ".open")
        self.assertEqual(opened["canonical_effect"], "none")
        return opened

    def assign_case(self, opened, role, name):
        case = _evidence_ref(opened["case_ref"])
        target = {"kind": "evidence", "identity": case.evidence_id, "revision": case.revision,
                  "payload_sha256": case.payload_sha256}
        return _assign_formal(self.h, self.interface, self.existing.context_ref, role, target, name=name)

    def publish(self, label, candidate_ref, *, claim_id, expected_head, dependencies, change_basis):
        opened = self.open_lemma(label, candidate_ref, claim_id=claim_id, expected_head=expected_head,
                                dependencies=dependencies, change_basis=change_basis)
        actor, grant = self.assign_case(opened, "admission_reviewer", label + "-reviewer")
        request = {"mode": "submit", "disposition": "no_material_objection",
                   "review_finding": "Checked the claimed identity on the specified domain."}
        published = self.interface.execute_participant_formal(request, grant=grant, binding=actor,
                                                               operation_id=label + ".review")
        self.assertEqual(published["canonical_effect"], "published_intermediate_claim")
        self.assertEqual(published["candidate_a1_effect"], "none")
        self.assertEqual(published["public_effect"], "none")
        exact = self.read_item("canonical:claims/" + claim_id)
        self.assertEqual(deep_thaw(published["published_claim"]), exact["current_ref"])
        self.assertEqual(exact["review_ref"], _evidence_ref(published["record_ref"]).to_payload())
        self.assertIsNone(exact["decision_ref"])
        return published

    def test_ordinary_objection_then_source_backed_correction_publishes_qualified_claim_once(self):
        candidate = self.candidate("interval-square", "For every real x with x ≥ 1, x² ≥ x.",
            "Multiply the nonnegative x by x−1.", limitations=["Only the stated interval is covered."])
        claim_id = "claim.interval-square"
        opened = self.open_lemma("interval-square", candidate, claim_id=claim_id, change_basis="Admit the inequality.")
        reviewer, grant = self.assign_case(opened, "admission_reviewer", "interval-objection")
        objection = {"exact_objection": "The sign of x−1 is not specified.",
                     "affected_scope": "The inequality forcing x²−x ≥ 0.",
                     "materiality_basis": "Multiplication would allow a negative answer."}
        first = self.interface.execute_participant_formal({"mode": "submit", "disposition": "material_objection",
            "review_finding": "I could not find the lower bound on x.", "objections": [objection]},
            binding=reviewer, grant=grant, operation_id="interval.objection")
        self.assertEqual(first["canonical_effect"], "none")
        self.assertIsNone(self.h.store.read_intermediate_publication(self.h.mission_id, claim_id))
        cut_before_assignment = self.h.store.read_metadata()["current_project_commit"]
        with self.assertRaises(MissionInterfaceError) as unnecessary:
            self.assign_case(opened, "admitter", "interval-unrequested-admitter")
        self.assertEqual(unnecessary.exception.code, "participant_formal_second_judgment_unneeded")
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut_before_assignment)
        case_ref = _evidence_ref(opened["case_ref"])
        proposed_scope = {"role": "admitter", "target": {"kind": "evidence", "identity": case_ref.evidence_id,
            "revision": case_ref.revision, "payload_sha256": case_ref.payload_sha256}, "context": self.existing.context_ref}
        needless = {"assignment_id": "assignment.needless", "parent_assignment_id": None,
                    "responsibility_id": "investigation.admission-fixture", "role": "admitter",
                    "instructions": "Review the square.", "formal_scope": proposed_scope,
                    "participant_id": "p.needless", "launch_id": "l.needless", "routine_succession": True}
        def preflight(operation, payload):
            answer = self.interface.read_organization({"mode": "prepare_operation", "request": {
                "operation": operation, "operation_id": "preflight." + operation, "input": payload}}, binding=self.h.role1)
            self.assertEqual(answer["state"], "not_prepared")
            self.assertEqual(answer["error"]["code"], "participant_formal_second_judgment_unneeded")
            self.assertEqual(answer["error"]["outcome"], "not_executed")
        preflight("assign_work", needless)
        self.assertIsNone(self.h.store.read_mission_organization_record(self.h.mission_id, "launch", "l.needless"))
        # Previously reserved for the unrelated complete-target Case. Retargeting
        # it must not be a back door to launch an ordinary intermediate admitter.
        old_target = self.existing.case_ref
        existing = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.retarget-admitter", role="admitter", materialize=False,
            formal_scope={**proposed_scope, "target": {"kind": "evidence", "identity": old_target.evidence_id,
                "revision": old_target.revision, "payload_sha256": old_target.payload_sha256}})
        assignment_id = existing["assignment_id"]
        prior_revision = self.h.expected("assignment", assignment_id)
        retarget = {"assignment_id": assignment_id, **prior_revision, "formal_scope": proposed_scope,
                    "instructions": "Independently check the remaining bound.",
                    "reason": "Test whether the same Case eligibility applies on reassignment."}
        preflight("revise_assignment", retarget)
        with self.assertRaises(MissionInterfaceError) as retargeted:
            self.h.apply("revise_assignment", retarget, self.h.role1)
        self.assertEqual(retargeted.exception.code, "participant_formal_second_judgment_unneeded")
        self.assertEqual(self.h.expected("assignment", assignment_id), prior_revision)
        new_reviewer, new_grant = self.assign_case(opened, "admission_reviewer", "interval-reconsideration")
        self.assertEqual(_evidence_ref(first["record_ref"]).to_payload(), new_grant["review_ref"])
        citation = {"kind": "candidate", "identity": candidate["id"].removeprefix("candidate:"),
                    "revision": candidate["revision"], "payload_sha256": candidate["payload_sha256"]}
        finding = "The hypothesis gives x ≥ 1, hence x(x−1) ≥ 0."
        resolution = {"objection_index": 0, "resolution": "The first clause gives x ≥ 1.", "cited_basis": [citation]}
        submitted = {"mode": "submit", "disposition": "no_material_objection", "review_finding": finding,
            "cited_basis": [citation], "objection_resolutions": [resolution],
            "limitations": ["Reals on the specified interval only."], "non_inferences": ["No strict inequality at one."]}
        for actor in (self.author, self.h.role1):
            with self.assertRaises(MissionInterfaceError):
                self.interface.execute_participant_formal(submitted, binding=actor, grant=new_grant,
                    operation_id="interval-wrong-actor-" + actor["participant_id"])
        store = self.interface._store
        commit = store.commit_intermediate_review
        original_command = []

        def capture(**kwargs):
            invocation = copy_context()
            outcome = commit(**kwargs)
            original_command.append((invocation, kwargs, outcome))
            return outcome

        with patch.object(store, "commit_intermediate_review", side_effect=capture):
            committed = self.interface.execute_participant_formal(submitted, binding=new_reviewer, grant=new_grant,
                operation_id="interval.corrected-review")
        self.assertEqual(committed["canonical_effect"], "published_intermediate_claim")
        canonical = self.read_item("canonical:claims/" + claim_id + "@1")
        self.assertEqual(canonical["document"]["exact_statement"], "For every real x with x ≥ 1, x² ≥ x.")
        self.assertEqual(canonical["review_limitations"], submitted["limitations"])
        self.assertEqual(canonical["review_non_inferences"], submitted["non_inferences"])
        self.assertIsNone(canonical["decision_ref"])
        self.assertEqual(canonical["review_ref"], _evidence_ref(committed["record_ref"]).to_payload())
        review = self.read_item(committed["retrieval_handle"])["subject"]
        self.assertEqual(review["review_policy"], "single_review")
        self.assertEqual(review["review_finding"], finding)
        self.assertEqual(review["objection_resolutions"][0]["cited_basis"], [citation])
        self.assertEqual(self.read_item(first["retrieval_handle"])["subject"]["objections"][0], objection)
        self.assertIsNone(store.read_intermediate_adjudication(_evidence_ref(opened["case_ref"]))[2])
        with self.assertRaises(MissionInterfaceError):
            self.assign_case(opened, "admitter", "interval-after-publication")
        with self.assertRaises((MissionInterfaceError, WorkspaceStoreError)):
            self.interface.open_participant_admission_case({"case_ref": opened["case_ref"],
                "second_judgment_reason": "A later question about the already published interval."},
                binding=self.h.role1, operation_id="interval.too-late")
        invocation, same_kwargs, original = original_command[0]
        cut = store.read_metadata()["current_project_commit"]
        replay = invocation.run(commit, **same_kwargs)
        self.assertTrue(replay.replayed)
        self.assertEqual((replay.project_commit, replay.result), (original.project_commit, original.result))
        self.assertEqual(cut, store.read_metadata()["current_project_commit"])

        corollary = self.candidate("interval-squared-positive", "For x≥1, x²≥1.", "Combine x²≥x with x≥1.")
        dependent = self.open_lemma("interval-corollary", corollary, claim_id="claim.interval-corollary",
            dependencies=[canonical["current_ref"]], change_basis="Apply the approved bound on its stated interval.")
        actor, grant = self.assign_case(dependent, "admission_reviewer", "interval-corollary-reviewer")
        packet = self.interface.execute_participant_formal({"mode": "retrieve"}, binding=actor, grant=grant)
        premise, = [deep_thaw(item) for item in packet["items"] if item["role"] == "relied_canonical_claim"]
        self.assertEqual(premise["review_ref"], canonical["review_ref"])
        self.assertEqual(premise["review_limitations"], submitted["limitations"])
        self.assertEqual(premise["review_non_inferences"], submitted["non_inferences"])
        self.assertIsNone(premise["decision_ref"])
        self.assertEqual(premise["decision_limitations"], [])
        self.assertEqual(premise["decision_non_inferences"], [])

    def test_role1_pivotal_request_before_or_after_open_requires_an_independent_decision(self):
        for stage in ("at-open", "after-reviewer-grant", "during-publication"):
            with self.subTest(stage=stage):
                label = "pivotal-" + stage
                claim_id = "claim." + label
                why = "Several bounds rely on this sign. Check the endpoint x=1."
                candidate = self.candidate(label, "For real x ≥ 1, x² ≥ x.", "Use x(x−1) ≥ 0.")
                opened = self.open_lemma(label, candidate, claim_id=claim_id, change_basis="Admit the bound.",
                    **({"second_judgment_reason": why} if stage == "at-open" else {}))
                reviewer, grant = self.assign_case(opened, "admission_reviewer", label + "-reviewer")
                if stage == "after-reviewer-grant":
                    escalation = {"case_ref": opened["case_ref"], "second_judgment_reason": why}
                    with self.assertRaises(MissionInterfaceError):
                        self.interface.open_participant_admission_case(escalation, binding=self.reader,
                            operation_id=label + ".unauthorized-escalation")
                    requested = self.interface.open_participant_admission_case(escalation, binding=self.h.role1,
                        operation_id=label + ".escalate")
                    request_ref = _evidence_ref(requested["request_ref"])
                    request_handle = f"evidence:{request_ref.evidence_id}@{request_ref.revision}"
                    self.assertEqual(self.read_item(request_handle)["subject"]["second_judgment_reason"], why)
                def submit_review():
                    return self.interface.execute_participant_formal({"mode": "submit",
                        "disposition": "no_material_objection", "review_finding": "Both factors are nonnegative."},
                        binding=reviewer, grant=grant, operation_id=label + ".review")

                if stage == "during-publication":
                    store = self.interface._store
                    apply_command = store._apply_successor_storage_command
                    intercepted = []

                    def escalate_before_review_write(**kwargs):
                        if kwargs["command_kind"] == "publish_intermediate_claim" and not intercepted:
                            intercepted.append(True)
                            Context().run(self.interface.open_participant_admission_case,
                                {"case_ref": opened["case_ref"], "second_judgment_reason": why},
                                binding=self.h.role1, operation_id=label + ".escalate")
                        return apply_command(**kwargs)

                    with patch.object(store, "_apply_successor_storage_command", side_effect=escalate_before_review_write):
                        outcome = submit_review()
                    self.assertEqual(intercepted, [True])
                    receipt = self.interface.original_participant_operation(label + ".review", binding=reviewer)
                    kinds = [effect["participant_operation"]["command_kind"] for effect in receipt["effects"]]
                    self.assertEqual(kinds.count("commit_raw_capture"), 1)
                    self.assertEqual(kinds.count("commit_intermediate_review"), 1)
                    self.assertNotIn("publish_intermediate_claim", kinds)
                else:
                    outcome = submit_review()
                self.assertEqual(outcome["canonical_effect"], "none")
                self.assertIsNone(self.h.store.read_intermediate_publication(self.h.mission_id, claim_id))
                admitter, decision_grant = self.assign_case(opened, "admitter", label + "-admitter")
                packet = self.interface.execute_participant_formal({"mode": "retrieve"}, binding=admitter,
                                                                    grant=decision_grant)
                self.assertIn(why, json.dumps(deep_thaw(packet), ensure_ascii=False))
                decision = {"mode": "submit", "disposition": "authorize_exact_delta",
                            "decision_basis": "At x=1 the difference is zero. Else it is positive."}
                with self.assertRaises(MissionInterfaceError):
                    self.interface.execute_participant_formal(decision, binding=reviewer, grant=decision_grant,
                                                               operation_id=label + ".own-review")
                accepted = self.interface.execute_participant_formal(decision, binding=admitter, grant=decision_grant,
                                                                     operation_id=label + ".decision")
                self.assertEqual(accepted["canonical_effect"], "published_intermediate_claim")
                canonical = self.read_item("canonical:claims/" + claim_id)
                self.assertEqual(canonical["review_ref"], _evidence_ref(outcome["record_ref"]).to_payload())
                self.assertEqual(canonical["decision_ref"], _evidence_ref(accepted["record_ref"]).to_payload())

    def test_ordinary_review_cannot_publish_over_changed_head_or_superseded_premise(self):
        base = self.candidate("square-base", "At x=1, x²=1.",
                              "One times one is one. The auxiliary inequality x²≥1 holds for every real x.")
        opened = self.open_lemma("square-base", base, claim_id="claim.square-base",
            change_basis="Retain the computed square.", second_judgment_reason="Check use of the auxiliary inequality.")
        reviewer, grant = self.assign_case(opened, "admission_reviewer", "base-reviewer")
        review_limits = ["Use only the multiplication at x=1. The auxiliary inequality fails at zero."]
        review_non_inferences = ["No lower bound of one follows at arbitrary x."]
        reviewed = self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "The equality at the specified input follows from multiplication.",
            "limitations": review_limits, "non_inferences": review_non_inferences},
            binding=reviewer, grant=grant, operation_id="base.review")
        admitter, grant = self.assign_case(opened, "admitter", "base-admitter")
        decision_limits = ["The equality holds independently of the erroneous auxiliary inequality."]
        decision_non_inferences = ["The equality at one supplies no estimate at other inputs."]
        initial = self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": "At one the product equals one without any uniform estimate.",
            "limitations": decision_limits, "non_inferences": decision_non_inferences},
            binding=admitter, grant=grant, operation_id="base.decision")
        pin = deep_thaw(initial["published_claim"])
        original = self.read_item("canonical:claims/claim.square-base@1")
        awaiting = []
        for label, claim_id, head, dependencies in (
            ("racing-head", "claim.square-base", pin, []),
            ("racing-premise", "claim.uses-square", None, [pin]),
        ):
            candidate = self.candidate(label, "At x=1 the square is positive.", "Its square is one.")
            opened = self.open_lemma(label, candidate, claim_id=claim_id, expected_head=head, dependencies=dependencies,
                                     change_basis="Retain positivity at one.")
            actor, grant = self.assign_case(opened, "admission_reviewer", label + "-reviewer")
            awaiting.append((label, opened, actor, grant))
        new_base = self.candidate("square-new-base", "For x=±1, x²=1.", "Use 1·1 = (−1)(−1) = 1.")
        self.publish("square-new-base", new_base, claim_id="claim.square-base", expected_head=pin,
                     dependencies=[], change_basis="Both signs have the same square.")
        for label, opened, actor, grant in awaiting:
            packet = self.interface.execute_participant_formal({"mode": "retrieve"}, binding=actor, grant=grant)
            role = "canonical_claim_being_corrected" if label == "racing-head" else "relied_canonical_claim"
            row, = [deep_thaw(item) for item in packet["items"] if item["role"] == role]
            self.assertEqual(row["reference"], pin)
            self.assertEqual(row["document"], original["document"])
            self.assertEqual(row["publication_ref"], original["publication_ref"])
            self.assertEqual(row["case_ref"], original["case_ref"])
            self.assertEqual(row["review_ref"], _evidence_ref(reviewed["record_ref"]).to_payload())
            self.assertEqual(row["decision_ref"], _evidence_ref(initial["record_ref"]).to_payload())
            self.assertEqual(row["review_limitations"], review_limits)
            self.assertEqual(row["review_non_inferences"], review_non_inferences)
            self.assertEqual(row["decision_limitations"], decision_limits)
            self.assertEqual(row["decision_non_inferences"], decision_non_inferences)
            with self.subTest(label=label), self.assertRaises((StaleCommandError, MissionInterfaceError)):
                self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
                    "review_finding": "The examined premise states that the square is one."},
                    binding=actor, grant=grant, operation_id=label + ".stale-review")
            _, reviews, decision = self.h.store.read_intermediate_adjudication(_evidence_ref(opened["case_ref"]))
            self.assertFalse(reviews)
            self.assertIsNone(decision)
        self.assertEqual(self.read_item("canonical:claims/claim.square-base")["revision"], 2)
        self.assertEqual(self.read_item("canonical:claims/claim.square-base@1")["current_ref"]["revision"], 2)
        self.assertIsNone(self.h.store.read_intermediate_publication(self.h.mission_id, "claim.uses-square"))

    def bridge_request(self, directory, label, action, payload):
        from test_rh_mission_participant_bridge_cli import TOOL

        request_path = Path(directory) / (label + ".request.json")
        response_path = Path(directory) / (label + ".response.json")
        request_path.write_text(json.dumps({
            "schema_version": TOOL.MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION,
            "action": action,
            "binding": {"project_id": BSD.project_id, "mission_id": self.h.mission_id},
            "payload": deep_thaw(payload),
        }), encoding="utf-8")
        return_code = TOOL.main(["host-bridge", "--workspace-root", str(self.h.store.paths.root),
            "--project-id", BSD.project_id, "--mission-id", self.h.mission_id,
            "--request", str(request_path), "--response", str(response_path), "--format", "json"])
        return return_code, json.loads(response_path.read_text(encoding="utf-8"))

    def test_intermediate_case_reports_ineligible_kind_before_writing_and_accepts_linked_statement(self):
        from tempfile import TemporaryDirectory

        construction = self.candidate("diagonal", "Map each integer x to the pair (x,x).",
            "Use x in both coordinates.", proposal_kind="construction")
        proposal = {"claim_id": "claim.diagonal-equality", "expected_head": None, "dependencies": [],
                    "change_basis": "Compare the two coordinates for every input."}
        cut = self.h.store.read_metadata()["current_project_commit"]
        with TemporaryDirectory() as directory:
            def request_open(candidate_ref, operation_id):
                return self.bridge_request(directory, operation_id, "open_participant_admission_case", {
                    "binding": self.h.role1, "operation_id": operation_id,
                    "request": {"candidate_ref": candidate_ref, "intermediate": proposal}})

            for attempt in ("diagonal.first", "diagonal.retry"):
                code, result = request_open(construction, attempt)
                self.assertEqual(code, 1, result["errors"])
                error, = result["errors"]
                self.assertEqual(error["code"], "intermediate_admission_candidate_kind_ineligible", error)
                self.assertEqual(error["outcome"], "case_not_opened")
                self.assertEqual(error["candidate_kind"], "construction")
                self.assertEqual(error["eligible_candidate_kinds"], ["lemma", "mathematical_statement"])
                self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut)
            code, mismatch = request_open({**construction, "payload_sha256": "0" * 64}, "diagonal.wrong-digest")
            self.assertEqual(code, 1)
            error, = mismatch["errors"]
            self.assertEqual(error["code"], "admission_candidate_invalid", error)
            self.assertNotIn("candidate_kind", error)
            self.assertNotIn("outcome", error)
            self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut)

            source = {"id": construction["id"], "revision": construction["revision"]}
            qualifier = "Only pairs in the image of the selected map are covered."
            statement = self.candidate("diagonal-equality", "The two coordinates of every image agree.",
                "Both coordinates are the input integer x.", proposal_kind="mathematical_statement",
                supporting_refs=[source], genealogy=[{"relation": "derived_from", "candidate": source}],
                limitations=[qualifier])
            code, response = request_open(statement, "diagonal.statement")
            self.assertEqual(code, 0, response["errors"])
            opened = response["data"]
        case = self.h.store.read_intermediate_case(_evidence_ref(opened["case_ref"]))
        self.assertEqual(opened["status"], "opened")
        self.assertEqual(opened["mathematical_effect"], "none")
        self.assertEqual(case.candidate_ref.digest_sha256, statement["payload_sha256"])
        self.assertEqual(case.claim["proposal_kind"], "mathematical_statement")
        self.assertIn(qualifier, case.claim["limitations"])
        self.assertIn(construction["payload_sha256"], [row.payload_sha256 for row in case.source_closure])

    def test_grant_distinguishes_pending_launch_from_ineligible_assignment_and_bound_worker(self):
        from tempfile import TemporaryDirectory

        ref = self.existing.case_ref
        target = {"kind": "evidence", "identity": ref.evidence_id,
                  "revision": ref.revision, "payload_sha256": ref.payload_sha256}
        def reserve(name, role, target_ref=target):
            return self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
                identity="assignment." + name, role=role, materialize=False,
                formal_scope={"role": role, "target": target_ref, "context": self.existing.context_ref})

        worker = reserve("pending.reviewer", "admission_reviewer")
        with TemporaryDirectory() as directory:
            def resolve(label, selected, issuer=None, revision=1, **options):
                return self.bridge_request(directory, label, "issue_participant_formal_grant", {
                    "request": {"participant_id": selected["participant_id"], "assignment_revision": revision},
                    "binding": issuer or self.h.role1, **options})

            def assert_pending(label, selected):
                cut = self.h.store.read_metadata()["current_project_commit"]
                code, response = resolve(label, selected)
                self.assertEqual(code, 1, response["errors"])
                error, = response["errors"]
                self.assertEqual(error["code"], "participant_formal_grant_launch_pending", error)
                self.assertEqual(error["outcome"], "grant_not_issued")
                self.assertNotIn("grant_id", response["data"])
                self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut)

            assert_pending("authorized", worker)
            for label, options, expected in (
                ("stale", {"revision": 2}, "participant_formal_assignment_stale"),
                ("unrelated", {"issuer": self.reader}, "participant_formal_permission_denied"),
                ("retained", {"retained_grant": {}}, None),
            ):
                code, response = resolve(label, worker, **options)
                self.assertNotEqual(code, 0)
                error, = response["errors"]
                if label == "stale":
                    self.assertEqual(error["outcome"], "grant_not_issued")
                else:
                    self.assertNotIn("outcome", error)
                if expected:
                    self.assertEqual(error["code"], expected)

            missing_review = reserve("pending.admitter", "admitter")
            code, response = resolve("missing-review", missing_review)
            self.assertEqual(code, 1)
            self.assertEqual(response["errors"][0]["code"], "participant_formal_review_missing")
            self.assertEqual(response["errors"][0]["outcome"], "grant_not_issued")
            from research_core.formal_assignment import FormalAssignmentError
            with self.assertRaises(FormalAssignmentError) as invalid:
                reserve("pending.wrong-case", "admission_reviewer", {**target, "payload_sha256": "0" * 64})
            self.assertEqual(invalid.exception.code, "participant_formal_case_mismatch")
            withdrawn = reserve("pending.withdrawn", "admission_reviewer")
            self.h.change_state(self.h.role1, "assignment", withdrawn["assignment_id"], "withdrawn")
            code, response = resolve("withdrawn", withdrawn, revision=2)
            self.assertNotEqual(code, 0)
            self.assertNotIn("outcome", response["errors"][0])

            launch_id = worker["launch_id"]
            self.h.apply("authorize_dispatch", {"launch_id": launch_id, "dispatch_id": "dispatch.review",
                         **self.h.expected("launch", launch_id)}, host=True)
            assert_pending("dispatched", worker)
            bound = self.h.apply("bind_materialization", {"launch_id": launch_id, "dispatch_id": "dispatch.review",
                "execution_id": "execution.pending-review", "native_thread_id": "thread.pending-review"}, host=True)
            binding = {key: bound[key] for key in ("participant_id", "execution_id", "native_thread_id")}
            self.h.apply("report_execution", {**binding, "execution_state": "running"}, host=True)
            code, response = resolve("personal-grant", worker, issuer=binding)
            self.assertEqual(code, 0, response["errors"])
            grant = response["data"]
            self.assertEqual(grant["participant_binding"], {**binding, "responsibility_id": "investigation.admission-fixture",
                "assignment_id": worker["assignment_id"], "assignment_revision": 1})
            self.assertEqual(grant["case_ref"], ref.to_payload())
            self.assertEqual(resolve("retained-personal-grant", worker, issuer=binding, retained_grant=grant)[1]["data"], grant)

            review = self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
                "reconstruction": FINITE_SUM_RECONSTRUCTION,
                "review_finding": "The fixed engineering submission has no unresolved objection in this exercise."},
                grant=grant, binding=binding, operation_id="pending.qualified-review")
            assert_pending("admitter-with-review", missing_review)
            admitter = self.h.materialize(missing_review["launch_id"])
            code, response = resolve("admitter-personal-grant", missing_review, issuer=admitter)
            self.assertEqual(code, 0, response["errors"])
            self.assertEqual(response["data"]["role"], "admitter")
            self.assertEqual(response["data"]["participant_binding"]["native_thread_id"], admitter["native_thread_id"])
            self.assertEqual(response["data"]["review_ref"], _evidence_ref(review["record_ref"]).to_payload())

    def test_objection_reconsideration_and_successor_after_rejection(self):
        claim_id = "claim.positive-square"
        candidate = self.candidate("all-positive", "For every real x, x² is positive.",
                                   "A nonzero real square is positive.")
        opened = self.interface.open_participant_admission_case({"candidate_ref": candidate, "intermediate": {
            "claim_id": claim_id, "expected_head": None, "dependencies": [], "change_basis": "Test strict positivity."}},
            binding=self.h.role1, operation_id="square-case")
        case = _evidence_ref(opened["case_ref"])
        target = {"kind": "evidence", "identity": case.evidence_id, "revision": case.revision,
                  "payload_sha256": case.payload_sha256}
        citation = {"kind": "candidate", "identity": candidate["id"].removeprefix("candidate:"),
                    "revision": candidate["revision"], "payload_sha256": candidate["payload_sha256"]}

        def assign(role, name):
            return _assign_formal(self.h, self.interface, self.existing.context_ref, role, target, name=name)

        reviewer, grant = assign("admission_reviewer", "square-objection")
        usage = self.interface.execute_participant_formal({"mode": "usage"}, grant=grant, binding=reviewer)
        self.assertEqual(usage["target_retrieval_handle"], opened["retrieval_handle"])
        self.assertEqual(self.read_item(usage["target_retrieval_handle"], binding=reviewer)["subject"]["claim_id"], claim_id)
        opening = self.interface.execute_participant_formal({"mode": "retrieve", "page_size": 1}, grant=grant, binding=reviewer)
        self.assertEqual(opening["formal_guidance"], usage)
        self.assertEqual([item["role"] for item in opening["items"]], ["frozen_intermediate_candidate"])
        second = self.interface.execute_participant_formal({"mode": "retrieve", "page_size": 1, "cursor": opening["next_cursor"]},
                                                          grant=grant, binding=reviewer)
        continued = self.interface.execute_participant_formal(opening["continue_packet"], grant=grant, binding=reviewer)
        self.assertEqual(continued["items"][0], second["items"][0])
        self.assertIn("admission_case", [item["role"] for item in continued["items"]])
        self.assertNotIn("frozen_intermediate_candidate", [item["role"] for item in continued["items"]])
        self.assertNotIn("formal_guidance", second)
        self.assertEqual([item["role"] for item in second["items"]], ["admission_context"])
        self.assertEqual(opening["continue_packet"]["page_size"], 25)
        self.assertEqual(second["continue_packet"],
                         {"mode": "retrieve", "page_size": 1, "cursor": second["next_cursor"]})
        head = self.interface.execute_participant_formal({"mode": "retrieve", "page_size": 2}, grant=grant, binding=reviewer)
        self.assertEqual(head["continue_packet"], {"mode": "retrieve", "page_size": 2, "cursor": head["next_cursor"]})
        with self.assertRaises(MissionInterfaceError) as mismatch:
            self.interface.execute_participant_formal({**head["continue_packet"], "page_size": 1}, grant=grant, binding=reviewer)
        self.assertEqual(mismatch.exception.code, "admission_cursor_invalid")
        tail = self.interface.execute_participant_formal(head["continue_packet"], grant=grant, binding=reviewer)
        self.assertEqual(head["items"] + tail["items"], opening["items"] + continued["items"])
        self.assertIsNone(tail["next_cursor"])
        self.assertNotIn("continue_packet", tail)
        self.assertIn("review_finding", usage["submission_fields"])
        self.assertNotIn("terminal_reconstruction", usage)
        with self.assertRaises(MissionInterfaceError) as refused:
            self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
                "review_finding": "Intermediate-only case.", "reconstruction": FINITE_SUM_RECONSTRUCTION},
                grant=grant, binding=reviewer, operation_id="square-terminal-review-field")
        self.assertEqual(refused.exception.code, "intermediate_admission_terminal_field")
        self.assertFalse(self.h.store.read_intermediate_adjudication(case)[1])
        objection = {"exact_objection": "The domain of x is missing.", "affected_scope": "The asserted inequality.",
                     "materiality_basis": "Over the complex numbers, order is undefined."}
        initial = self.interface.execute_participant_formal({"mode": "submit", "disposition": "material_objection",
            "review_finding": "The real-domain quantifier appears absent.", "objections": [objection]},
            grant=grant, binding=reviewer, operation_id="square-review")
        corrected_reviewer, grant = assign("admission_reviewer", "square-correction")
        self.assertEqual(grant["review_ref"], _evidence_ref(initial["record_ref"]).to_payload())
        correction = self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "The argument does specify the real domain.",
            "second_judgment_reason": "The domain includes zero. Check whether strict positivity survives.",
            "objection_resolutions": [{
                "objection_index": 0, "resolution": "The first four words quantify over all real x.",
                "cited_basis": [citation]}]}, grant=grant, binding=corrected_reviewer, operation_id="square-reconsider")
        admitter, grant = assign("admitter", "square-admitter")
        usage = self.interface.execute_participant_formal({"mode": "usage"}, grant=grant, binding=admitter)
        self.assertEqual(usage["review_retrieval_handle"], correction["retrieval_handle"])
        self.assertIn("decision_basis", usage["submission_fields"])
        self.assertNotIn("terminal_reconstruction", usage)
        with self.assertRaises(MissionInterfaceError) as refused:
            self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
                "decision_basis": "Intermediate-only case.", "verified_reconstruction": grant["review_ref"]["payload_sha256"]},
                grant=grant, binding=admitter, operation_id="square-terminal-decision-field")
        self.assertEqual(refused.exception.code, "intermediate_admission_terminal_field")
        self.assertIsNone(self.h.store.read_intermediate_adjudication(case)[2])
        packet = self.interface.execute_participant_formal({"mode": "retrieve"}, grant=grant, binding=admitter)
        self.assertEqual([row["retrieval_handle"] for row in packet["items"] if row["role"] == "admission_case"],
                         [opened["retrieval_handle"]])
        self.assertEqual([row["retrieval_handle"] for row in packet["items"] if row["role"] == "independent_admission_review"],
                         [initial["retrieval_handle"], correction["retrieval_handle"]])
        self.assertEqual(self.read_item(usage["review_retrieval_handle"], binding=admitter)["subject"]["review_finding"],
                         "The argument does specify the real domain.")
        pending_actor, pending_grant = assign("admitter", "square-pending-admitter")
        request = {"participant_id": admitter["participant_id"],
                   "assignment_revision": grant["participant_binding"]["assignment_revision"]}
        current_cut = self.h.store.read_metadata()["current_project_commit"]
        self.assertGreater(current_cut, grant["project_commit_cut"])
        for issuer in (admitter, self.h.role1):
            self.assertEqual(self.interface.issue_participant_formal_grant(request, binding=issuer,
                retained_grant=grant), grant)
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], current_cut)
        rejection = self.interface.execute_participant_formal({"mode": "submit", "disposition": "reject",
            "decision_basis": "Zero is admitted by the domain and has square zero.", "cited_basis": [citation],
            "objections": [{"exact_objection": "Set x = 0.", "affected_scope": "Strict positivity for all real x.",
                            "materiality_basis": "Zero is its own square and is not strictly positive."}]},
            grant=grant, binding=admitter, operation_id="square-reject")
        self.assertEqual(rejection["candidate_a1_effect"], "none")
        self.assertIsNone(self.h.store.read_intermediate_publication(self.h.mission_id, claim_id))
        decision = self.h.store.read_intermediate_decision(_evidence_ref(rejection["record_ref"]))
        self.assertEqual(decision.disposition, "reject")
        original_packet = self.interface.execute_participant_formal({"mode": "retrieve"}, grant=grant, binding=admitter)
        self.assertEqual(original_packet["case_ref"], packet["case_ref"])
        with self.assertRaises(MissionInterfaceError) as stale:
            self.interface.execute_participant_formal({"mode": "retrieve"}, grant=pending_grant, binding=pending_actor)
        self.assertEqual(stale.exception.code, "participant_formal_case_decided")
        with self.assertRaises(MissionInterfaceError) as closed:
            assign("admitter", "square-fresh-admitter")
        self.assertEqual(closed.exception.code, "participant_formal_case_decided")
        self.assertIn(decision.evidence_id, str(closed.exception))
        waiting = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity="assignment.square-decided-before-launch", role="admitter", materialize=False,
            formal_scope={"role": "admitter", "target": target, "context": self.existing.context_ref})
        with self.assertRaises(MissionInterfaceError) as closed_before_launch:
            self.interface.issue_participant_formal_grant({"participant_id": waiting["participant_id"],
                "assignment_revision": 1}, binding=self.h.role1)
        self.assertEqual(closed_before_launch.exception.code, "participant_formal_case_decided")
        with self.assertRaises(MissionInterfaceError) as retained_after_decision:
            self.interface.issue_participant_formal_grant(request, binding=self.h.role1, retained_grant=grant)
        self.assertEqual(retained_after_decision.exception.code, "participant_formal_case_decided")

        judgment_handle = rejection["retrieval_handle"]
        self.assertEqual(judgment_handle, f"evidence:{decision.evidence_id}@1")
        judgment = self.read_item(judgment_handle)
        self.assertEqual(judgment["subject"]["objections"][0]["exact_objection"], "Set x = 0.")
        invalid_basis = self.interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate",
            "input": {"candidate_id": "candidate:candidate.repair-attempt", "proposal_kind": "lemma",
                "exact_statement": "For every nonzero real x, x² is positive.",
                "standing": {"status": "open", "basis": "The repaired proof uses strict positivity."},
                "supporting_refs": [{"id": rejection["record_ref"]["id"], "revision": 1}]}},
            binding=self.author, operation_id="square-judgment-as-premise")
        self.assertEqual(invalid_basis["error"]["code"], "mission_candidate_rejected")
        self.assertIn("adjudication record", invalid_basis["error"]["message"])
        successor = self.candidate("nonzero-positive", "For every nonzero real x, x² is positive.",
            "For x positive both factors are positive; for x negative, x² = (−x)² with −x positive.",
            genealogy=[{"relation": "repair_of", "candidate": {"id": candidate["id"], "revision": candidate["revision"]}}],
            objections=[f"The counterexample in {judgment_handle} is excluded by the new nonzero hypothesis."])
        self.publish("nonzero-positive", successor, claim_id=claim_id, expected_head=None, dependencies=[],
                     change_basis="Exclude the exact counterexample in the previous Decision.")
        self.assertEqual(self.read_item("canonical:claims/" + claim_id)["revision"], 1)
        self.assertEqual(self.h.store.read_intermediate_decision(decision.ref), decision)

    def test_complete_target_rechecks_its_published_premise_before_each_positive_effect(self):
        self.check_complete_target_rechecks_its_published_premise_before_each_positive_effect()

    def test_published_lemma_correction_and_protected_rank_target(self):
        target_handle = "canonical:claims/" + BSD.claim_id
        target = self.read_item(target_handle)
        self.assertEqual(target["revision"], 0)
        claim_id = "claim.square-identity"
        handle = "canonical:claims/" + claim_id
        first = self.candidate("square-one", "For an integer r, (r+1)²−r² = 2r+1.",
                               "Expand the square and subtract r².", identity="2-square-difference")
        wrong_digest = {**first, "payload_sha256": "f" * 64}
        self.assertNotEqual(wrong_digest["payload_sha256"], first["payload_sha256"])
        with self.assertRaises(MissionInterfaceError) as mismatch:
            self.interface.open_participant_admission_case({"candidate_ref": wrong_digest, "intermediate": {
                "claim_id": claim_id, "expected_head": None, "dependencies": [],
                "change_basis": "Test the frozen argument's exact digest."}}, binding=self.h.role1,
                operation_id="square-one.wrong-digest")
        self.assertEqual(mismatch.exception.code, "admission_candidate_invalid")
        self.publish("square-one", first, claim_id=claim_id, expected_head=None, dependencies=[],
                     change_basis="Record the identity for integer inputs.")
        old = self.read_item(handle)
        second = self.candidate("square-real", "For a real r, (r+1)²−r² = 2r+1.",
                                "The same ring identity applies to every real input.")
        self.publish("square-real", second, claim_id=claim_id, expected_head=old["current_ref"], dependencies=[],
                     change_basis="Broaden the domain from integer to real inputs.")
        with self.assertRaisesRegex((MissionInterfaceError, ValueError, WorkspaceStoreError), "protected target"):
            self.interface.open_participant_admission_case({"candidate_ref": second, "intermediate": {
                "claim_id": BSD.claim_id, "expected_head": target["current_ref"], "dependencies": [],
                "change_basis": "Test the independent protection on changing the final target."}},
                binding=self.h.role1, operation_id="intermediate-fixture.protect-bsd")
        fresh = MissionInterface.open(self.h.store.paths.root, BSD.project_id, self.h.mission_id,
                                      canonical_snapshot=self.h.fixture.canonical_snapshot)
        latest = self.read_item(handle, interface=fresh)
        self.assertEqual(latest["revision"], 2)
        self.assertEqual(latest["predecessor"], old["current_ref"])
        previous = self.read_item(handle + "@1", interface=fresh)
        self.assertEqual(previous["document"], old["document"])
        self.assertEqual(previous["temporal_status"], "superseded_at_cut")
        self.assertEqual(self.read_item(target_handle, interface=fresh)["current_ref"], target["current_ref"])
        self.assertIsNone(self.h.store.read_admitted_result(self.h.mission_id))

        # A complete BSD Case relying on this publication reopens the bound
        # BSD release when its admitter checks the cited mathematical premise.
        premise = latest["publication_ref"]
        complete = open_complete_case(self, self.h, self.interface, self.existing.context_ref, label="bsd-using-lemma",
            promote_ordinary_id="389-rank-comparison",
            supporting_refs=[{"id": "evidence:" + premise["evidence_id"], "revision": premise["revision"]}])
        triage = {"grant": complete.grants["candidate_a1_reviewer"], "binding": complete.actors["candidate_a1_reviewer"]}
        first = self.interface.execute_participant_formal({"mode": "retrieve", "page_size": 1}, **triage)
        self.assertEqual(first["continue_packet"]["page_size"], 25)
        rest = self.interface.execute_participant_formal(first["continue_packet"], **triage)
        second = self.interface.execute_participant_formal({"mode": "retrieve", "cursor": first["next_cursor"], "page_size": 1}, **triage)
        self.assertEqual(second["continue_packet"], {"mode": "retrieve", "page_size": 1, "cursor": second["next_cursor"]})
        with self.assertRaises(MissionInterfaceError) as mismatch:
            self.interface.execute_participant_formal({**second["continue_packet"], "page_size": 2}, **triage)
        self.assertEqual(mismatch.exception.code, "candidate_a1_review_cursor_invalid")
        third = self.interface.execute_participant_formal(second["continue_packet"], **triage)
        self.assertEqual(third["items"], rest["items"][1:2])
        self.assertIsNone(rest["next_cursor"])
        self.assertNotIn("continue_packet", rest)
        reviewer, grant = complete.assign("admission_reviewer", name="bsd-using-lemma-review")
        self.interface.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
            "reconstruction": {"hypotheses": "The fixture uses an integer r.",
                               "derivation": "Expanding (r+1)² and subtracting r² leaves 2r+1.",
                               "conclusion": "The retained identity holds for every integer r."},
            "review_finding": "Engineering fixture cites the current intermediate claim."}, grant=grant,
            binding=reviewer, operation_id=complete.operation_ids["review"])
        admitter, grant = complete.assign("admitter", name="bsd-using-lemma-admitter")
        decision = self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
            "verified_reconstruction": grant["review_ref"]["payload_sha256"],
            "decision_basis": "The exact fixture source still matches the reviewed revision."}, grant=grant,
            binding=admitter, operation_id=complete.operation_ids["decision"])
        self.assertEqual(decision["canonical_result_binding"]["target"], BSD.selector)
        frozen = self.h.store.read_complete_claim_admission_decision(_evidence_ref(decision["record_ref"]))
        self.assertEqual(frozen.candidate_ref, complete.candidate_ref)
        self.assertEqual((frozen.candidate_ref.candidate_id, frozen.candidate_ref.revision), ("389-rank-comparison", 2))
        self.assertIsNone(self.h.store.read_admitted_result(self.h.mission_id))


if __name__ == "__main__":
    unittest.main()
