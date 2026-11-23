"""Real schema13 participant Admission chain with fixed engineering inputs.

Organization assignments, grants, original operation identities, captures and
immutable Evidence use their actual Core owners. Logical native identities and
all mathematical submissions are authored fixture inputs: no model/reviewer
competence, real RH result, canonical transaction or public effect is claimed.
The caller owns test cleanup or retained commissioning output and current lease.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core.candidate_a1_triage import CandidateA1Ref
from research_core.complete_claim_admission import AdmissionEvidenceRef
from research_core.context_revision import commit_context_revision, issue_context_revision
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.participant_authority import authority_actor
from research_core.participant_operations import participant_operation_scope
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD, for_project
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from test_complete_claim_admission import BSD_DISPROOF_RECONSTRUCTION, FINITE_SUM_RECONSTRUCTION
from test_workspace_organization_store import organization_store_fixture


@dataclass(frozen=True)
class CurrentParticipantAdmissionCase:
    harness: Any
    interface: MissionInterface
    candidate_ref: CandidateA1Ref
    triage_ref: AdmissionEvidenceRef
    case_ref: AdmissionEvidenceRef
    context_ref: dict
    actors: dict
    grants: dict
    operation_ids: dict
    submissions: dict
    outcomes: dict
    canonical_authority_digest: str

    @property
    def store(self):
        return self.harness.store

    @property
    def lease(self):
        return self.harness.lease

    def assign(self, role, *, name=None):
        target = {"kind": "evidence", "identity": self.case_ref.evidence_id,
                  "revision": self.case_ref.revision, "payload_sha256": self.case_ref.payload_sha256}
        label = name or role
        actor, grant = _assign_formal(self.harness, self.interface, self.context_ref, role, target, name=label)
        self.actors[label], self.grants[label] = deep_thaw(actor), deep_thaw(grant)
        return actor, grant


@dataclass(frozen=True)
class CurrentParticipantAdmissionFixture(CurrentParticipantAdmissionCase):
    review_ref: AdmissionEvidenceRef
    decision_ref: AdmissionEvidenceRef


def _evidence_ref(value):
    return AdmissionEvidenceRef(value["id"].removeprefix("evidence:"),
        value["revision"], value["payload_sha256"])


def _assign_formal(h, interface, context_ref, role, target, *, name=None):
    identity = "assignment.admission-fixture." + (name or role)
    actor = h.assignment(h.role1, responsibility_id="investigation.admission-fixture",
        identity=identity, role=role,
        formal_scope={"role": role, "target": target, "context": context_ref})
    assignment = h.store.read_mission_organization_record(h.mission_id, "assignment", identity)
    grant = interface.issue_participant_formal_grant({"participant_id": actor["participant_id"],
        "assignment_revision": assignment["revision"]}, binding=h.role1)
    return actor, grant


def current_participant_admission_case_fixture(testcase, *, commissioning_parent=None,
                                              commissioning_source_commit=None,
                                              commissioning_project_id="project.riemann_hypothesis",
                                              disposition="proof"):
    h = organization_store_fixture(testcase, quiesced=True,
        commissioning_parent=commissioning_parent,
        commissioning_source_commit=commissioning_source_commit,
        commissioning_project_id=commissioning_project_id)
    # Admission applies an exact delta to this canonical project. Generic Store
    # fixtures retain their historical project.rh default; this fixture must
    # carry the canonical identity from creation through its genuine genesis.
    testcase.assertEqual(h.store.project_id, h.fixture.canonical_snapshot.state["project"]["id"])
    interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
        canonical_snapshot=h.fixture.canonical_snapshot)
    interface.admit_participant_runtime()
    h.lease = interface._writer_lease()
    h.fixture.lease = h.lease
    h.role1 = h.bootstrap()
    h.investigation(h.role1, identity="investigation.admission-fixture")
    authority = interface._participant_authority(h.role1)
    context_operation = "participant-admission-fixture.context"

    # Genuine first-class Context uses the actual Mission root. The migration
    # fixture's thin historical Context is not a formal source document.
    mission = h.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, h.mission_id))
    testcase.assertIsNotNone(mission)
    mission_ref = {"kind": "mission", "identity": h.mission_id,
        "revision": mission.reference.revision, "payload_sha256": mission.payload_digest}
    context_id = "context.participant-admission-fixture"
    context = issue_context_revision(authority=authority, context_id=context_id,
        purpose="Exercise the actual participant Admission chain with fixed inputs.",
        question="Do exact roles, source references and original effects survive this engineering fixture?",
        indispensable_ground=[{"reference": mission_ref,
            "why": "The isolated Mission supplies the actual authority boundary."}],
        owner_source_references=[{"reference": mission_ref,
            "retrieval": "Exact native Store Mission revision.",
            "provenance": "Current owner in this isolated commissioning Store."}],
        known_omissions=["No mathematical proof or model review is performed."],
        restricted_uses=[], restrictions=[], invalidation_conditions=[],
        independence_treatment={"status": "not_independent",
            "treatment": "Fixed engineering inputs; distinct authenticated roles do not prove mathematical independence."})
    with participant_operation_scope(mission_id=h.mission_id,
            operation_id=context_operation, binding=h.role1,
            request={"operation": "record_context", "input": deep_thaw(context.document)}):
        commit_context_revision(h.store, authority=authority, record=context,
            lease=h.lease, actor=authority_actor(authority), command_id=context_operation)
    saved_context = h.store.read_context_revision(context_id)
    context_ref = {"id": "context:" + context_id, "revision": saved_context["revision"],
                   "payload_sha256": saved_context["payload_digest"]}

    return open_complete_case(testcase, h, interface, context_ref, label="participant-admission-fixture", disposition=disposition)


def open_complete_case(testcase, h, interface, context_ref, *, label, supporting_refs=(), disposition="proof",
                       promote_ordinary_id=None):
    target = for_project(h.store.project_id)
    canonical_digest = str(h.store.read_metadata()["canonical_authority_digest"])
    operations = {name: label + "." + name
        for name in ("context", "candidate", "triage", "case", "review", "decision")}
    candidate_id = promote_ordinary_id if promote_ordinary_id is not None else "candidate." + label
    candidate_input = {
        "candidate_id": "candidate:" + candidate_id, "proposal_kind": "proof_architecture",
        "exact_statement": (target.statement if disposition == "proof" else f"There is a counterexample to the statement: {target.statement}"),
        "mechanism": "Fixed synthetic purported argument for engineering qualification only.",
        "scope_and_reach": "An authored purported complete claim, not established mathematics.",
        "complete_target_claim": {"target": target.selector, "disposition": disposition},
        "standing": {"status": "open", "basis": "Synthetic input; no real mathematical review has occurred."},
        "non_inferences": ["No mathematical conclusion or public/canonical authority follows from this fixture."],
    }
    if target == BSD and disposition == "disproof":
        candidate_input["exact_statement"] = BSD_DISPROOF_RECONSTRUCTION["conclusion"]
        candidate_input["mechanism"] = " ".join((BSD_DISPROOF_RECONSTRUCTION["hypotheses"],
                                                BSD_DISPROOF_RECONSTRUCTION["derivation"]))
    if supporting_refs:
        candidate_input["supporting_refs"] = list(supporting_refs)
    candidate_request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                         "operation": "record_candidate", "input": candidate_input}
    if promote_ordinary_id is not None:
        ordinary_input = dict(candidate_input)
        del ordinary_input["complete_target_claim"]
        ordinary = interface.execute_participant_semantic_operation({**candidate_request, "input": ordinary_input},
            binding=h.role1, operation_id=operations["candidate"] + ".ordinary")
        testcase.assertEqual(ordinary["status"], "completed", ordinary)
        prior = h.store.read_candidate_revision(mission_id=h.mission_id, candidate_id=candidate_id)
        testcase.assertEqual(prior["revision"], 1)
        testcase.assertNotIn("complete_target_claim", prior["payload"])
        h.apply("grant_maintenance", {
            "grant_id": label + ".maintenance", "grantee_kind": "participant",
            "grantee_id": h.role1["participant_id"],
            "scope": {"owner_kind": "candidate", "owner_id": candidate_id, "treatment_ids": None},
            "reason": "Revise this exact fixture Candidate after checking its claimed reach.",
        }, h.role1)
        candidate_input["predecessor"] = {"id": candidate_input["candidate_id"], "revision": prior["revision"]}
    candidate_outcome = interface.execute_participant_semantic_operation(candidate_request,
        binding=h.role1, operation_id=operations["candidate"])
    testcase.assertEqual(candidate_outcome["status"], "completed", candidate_outcome)
    candidate = h.store.read_candidate_revision(mission_id=h.mission_id, candidate_id=candidate_id)
    candidate_ref = CandidateA1Ref(h.mission_id, candidate_id, candidate["revision"], candidate["payload_digest"])
    actors = {"author": deep_thaw(h.role1)}
    grants = {}

    actor, grant = _assign_formal(h, interface, context_ref, "candidate_a1_reviewer", {"kind": "candidate", "identity": candidate_id,
        "revision": candidate_ref.revision, "payload_sha256": candidate_ref.digest_sha256},
        name=None if label == "participant-admission-fixture" else label + "-triage")
    actors["candidate_a1_reviewer"], grants["candidate_a1_reviewer"] = deep_thaw(actor), deep_thaw(grant)
    submissions = {"triage": {"mode": "submit", "disposition": "admission_ready",
        "review_finding": "Fixed role-separated engineering submission; no mathematical conclusion is asserted.",
        "no_remaining_material_objection": True,
        "limitations": ["Synthetic input, not evidence that a complete mathematical claim survived review."],
        "non_inferences": ["No mathematical, canonical or public result is qualified."]}}
    triage = interface.execute_participant_formal(submissions["triage"], grant=grant,
        binding=actor, operation_id=operations["triage"])
    triage_ref = AdmissionEvidenceRef.from_payload(triage["triage_evidence_ref"])
    case = interface.open_participant_admission_case({"candidate_ref": {
        "id": "candidate:" + candidate_id, "revision": candidate_ref.revision,
        "payload_sha256": candidate_ref.digest_sha256}}, binding=h.role1, operation_id=operations["case"])
    case_ref = _evidence_ref(case["case_ref"])
    outcomes = {"candidate": deep_thaw(candidate_outcome), "triage": deep_thaw(triage), "case": deep_thaw(case)}
    return CurrentParticipantAdmissionCase(h, interface, candidate_ref, triage_ref, case_ref,
        context_ref, actors, grants, operations, submissions, outcomes, canonical_digest)


def current_participant_admission_fixture(testcase, *, commissioning_parent=None,
                                          commissioning_source_commit=None,
                                          commissioning_project_id="project.riemann_hypothesis",
                                              disposition="proof"):
    case = current_participant_admission_case_fixture(testcase, commissioning_parent=commissioning_parent,
        commissioning_source_commit=commissioning_source_commit, commissioning_project_id=commissioning_project_id,
        disposition=disposition)
    return finish_complete_case(testcase, case)


def finish_complete_case(testcase, case):
    """Apply the scripted independent-role review and exact decision to this fixture's case."""
    interface, operations, submissions = case.interface, case.operation_ids, case.submissions
    actor, grant = case.assign("admission_reviewer")
    frozen = case.store.read_complete_claim_admission_case(case.case_ref)
    bsd_disproof = frozen.project_id == BSD.project_id and frozen.candidate_disposition == "disproof"
    submissions["review"] = {"mode": "submit", "disposition": "no_material_objection",
        "review_finding": "Fixed synthetic review input over the exact Case; actual reviewer cognition is not exercised.",
        "reconstruction": BSD_DISPROOF_RECONSTRUCTION if bsd_disproof else FINITE_SUM_RECONSTRUCTION,
        "limitations": ["Engineering fixture only; canonical mutation remains separate."],
        "non_inferences": ["No real independent mathematical review is claimed."]}
    review = interface.execute_participant_formal(submissions["review"], grant=grant,
        binding=actor, operation_id=operations["review"])
    review_ref = _evidence_ref(review["record_ref"])

    actor, grant = case.assign("admitter")
    submissions["decision"] = {"mode": "submit", "disposition": "authorize_exact_delta",
        "verified_reconstruction": review_ref.payload_sha256,
        "decision_basis": ("The claimed disproof requires existence only: adding the equalities predicted for the two "
                           "rational curves contradicts their supplied unequal totals."
                           if bsd_disproof else "Pairing the two orders covers every summand and includes the empty case.")
                          + " This exercises the bound terminal decision on synthetic inputs only.",
        "limitations": ["The canonical writer is not invoked by this fixture."],
        "non_inferences": ["No mathematical proof, production authorization or publication follows."]}
    decision = interface.execute_participant_formal(submissions["decision"], grant=grant,
        binding=actor, operation_id=operations["decision"])
    decision_ref = _evidence_ref(decision["record_ref"])
    case.outcomes.update(review=deep_thaw(review), decision=deep_thaw(decision))
    for result in (case.outcomes["triage"], case.outcomes["case"], review, decision):
        testcase.assertEqual(result["canonical_effect"], "none")
        testcase.assertEqual(result["public_effect"], "none")
    testcase.assertEqual(case.store.read_metadata()["canonical_authority_digest"], case.canonical_authority_digest)
    testcase.assertEqual(case.store.read_metadata()["schema_version"], 13)
    testcase.assertEqual(len({value["participant_id"] for value in case.actors.values()}), 4)
    testcase.assertEqual(len({value["native_thread_id"] for value in case.actors.values()}), 4)
    return CurrentParticipantAdmissionFixture(**vars(case), review_ref=review_ref, decision_ref=decision_ref)
