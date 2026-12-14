from __future__ import annotations

import hashlib
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.candidate_a1_triage import (  # noqa: E402
    CANDIDATE_A1_REVIEWER_ROLE,
    CandidateA1Ref,
    CandidateA1ReviewerProvenance,
    candidate_a1_triage_from_evidence,
    prepare_candidate_a1_triage,
)
from research_core.complete_claim_admission import (  # noqa: E402
    ADMISSION_ADMITTER_ROLE,
    ADMISSION_REVIEWER_ROLE,
    AdmissionActorProvenance,
    AdmissionEvidenceRef,
    admission_decision_from_evidence,
    admission_review_from_evidence,
    prepare_admission_case,
    prepare_admission_decision,
    prepare_admission_review,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_interface import MissionInterfaceError  # noqa: E402
from research_core.participant_authority import issue_participant_authority  # noqa: E402
from research_core.participant_formal import (  # noqa: E402
    _target_content,
    issue_participant_formal_grant,
    validate_formal_actor_source,
    validate_formal_commit,
    validate_formal_scope,
    validate_grant,
    validated_formal_participant_binding,
)
from research_core.research_model import deep_thaw  # noqa: E402


def _identity(suffix: str = "reviewer") -> dict:
    return {
        "participant_id": f"participant.{suffix}",
        "execution_id": f"execution.{suffix}",
        "native_thread_id": f"thread.{suffix}",
        "responsibility_id": "investigation.one",
        "assignment_id": f"assignment.{suffix}",
        "assignment_revision": 2,
    }


def _binding(identity: dict) -> dict:
    return {key: identity[key] for key in ("participant_id", "execution_id", "native_thread_id")}


def _actor_values(suffix: str = "reviewer", *, participant: bool = True) -> dict:
    identity = _identity(suffix)
    values = {
        "root_thread_id": None if participant else "thread.legacy-root",
        "parent_thread_id": None if participant else "thread.legacy-root",
        "assignment_id": identity["assignment_id"],
        "context_id": "context:review",
        "context_revision": 3,
        "context_digest_sha256": "c" * 64,
        "grant_id": f"grant.{suffix}",
        "grant_digest_sha256": "d" * 64,
    }
    if participant:
        values["participant_binding"] = identity
    return values


class ParticipantFormalProvenanceTests(unittest.TestCase):
    def reviewer(self, *, participant=True):
        return CandidateA1ReviewerProvenance(
            reviewer_identity="actor.reviewer", reviewer_thread_id="thread.reviewer",
            **_actor_values(participant=participant),
        )

    def admission_actor(self, suffix="reviewer", *, participant=True):
        return AdmissionActorProvenance(
            role=ADMISSION_REVIEWER_ROLE if suffix == "reviewer" else ADMISSION_ADMITTER_ROLE,
            identity=f"actor.{suffix}", thread_id=f"thread.{suffix}",
            **_actor_values(suffix, participant=participant),
        )

    def test_legacy_reviewer_payload_retains_its_exact_lineage_shape(self):
        expected = {
            "reviewer_role": CANDIDATE_A1_REVIEWER_ROLE,
            "reviewer_identity": "actor.reviewer", "reviewer_thread_id": "thread.reviewer",
            "child_lineage": {"root_thread_id": "thread.legacy-root", "parent_thread_id": "thread.legacy-root", "assignment_id": "assignment.reviewer"},
            "context_ref": {"context_id": "context:review", "revision": 3, "digest_sha256": "c" * 64},
            "grant_ref": {"grant_id": "grant.reviewer", "digest_sha256": "d" * 64},
        }
        reviewer = self.reviewer(participant=False)
        self.assertEqual(canonical_json_bytes(reviewer.to_payload()), canonical_json_bytes(expected))
        self.assertEqual(CandidateA1ReviewerProvenance.from_payload(expected), reviewer)

    def test_legacy_admission_actor_payload_retains_its_exact_lineage_shape(self):
        expected = {
            "role": ADMISSION_REVIEWER_ROLE, "identity": "actor.reviewer", "thread_id": "thread.reviewer",
            "child_lineage": {"root_thread_id": "thread.legacy-root", "parent_thread_id": "thread.legacy-root", "assignment_id": "assignment.reviewer"},
            "context_ref": {"context_id": "context:review", "revision": 3, "digest_sha256": "c" * 64},
            "grant_ref": {"grant_id": "grant.reviewer", "digest_sha256": "d" * 64},
        }
        actor = self.admission_actor(participant=False)
        self.assertEqual(canonical_json_bytes(actor.to_payload()), canonical_json_bytes(expected))
        self.assertEqual(AdmissionActorProvenance.from_payload(expected), actor)

    def test_independent_root_a1_round_trips_through_immutable_evidence(self):
        reviewer = self.reviewer()
        payload = reviewer.to_payload()
        self.assertNotIn("child_lineage", payload)
        self.assertEqual(payload["participant_binding"], _identity())
        record = prepare_candidate_a1_triage(
            candidate_ref=CandidateA1Ref("mission.rh", "candidate.claim", 2, "a" * 64),
            disposition="admission_ready", reviewer=reviewer,
            review_finding="The exact claim was independently reconstructed.",
            no_remaining_material_objection=True,
        )
        self.assertEqual(candidate_a1_triage_from_evidence(record.evidence), record)
        self.assertEqual(record.evidence.canonical_effect, "none")
        self.assertEqual(record.public_effect, "none")

    def test_independent_admission_review_and_decision_preserve_canonical_boundary(self):
        candidate = CandidateA1Ref("mission.rh", "candidate.claim", 2, "a" * 64)
        case = prepare_admission_case(
            project_id="project.rh", candidate_ref=candidate,
            triage_ref=AdmissionEvidenceRef("evidence.triage", 1, "b" * 64),
            candidate_disposition="proof", exact_claim="The exact argument proves RH.",
            candidate_author_thread_id="thread.author", triage_reviewer_thread_id="thread.triage",
            source_closure=(),
        )
        case_ref = AdmissionEvidenceRef(case.evidence.evidence_id, 1, case.payload_digest)
        review = prepare_admission_review(
            candidate_ref=candidate, case_ref=case_ref, reviewer=self.admission_actor(),
            disposition="no_material_objection", review_finding="Exact independent review completed.",
        )
        review_ref = AdmissionEvidenceRef(review.evidence.evidence_id, 1, review.payload_digest)
        decision = prepare_admission_decision(
            candidate_ref=candidate, case_ref=case_ref, review_ref=review_ref,
            admitter=self.admission_actor("admitter"), disposition="authorize_exact_delta",
            decision_basis="The exact Case and independent Review warrant this delta.",
            candidate_disposition="proof", exact_claim=case.exact_claim,
        )
        self.assertEqual(admission_review_from_evidence(review.evidence), review)
        self.assertEqual(admission_decision_from_evidence(decision.evidence), decision)
        for record in (review, decision):
            self.assertEqual(record.evidence.canonical_effect, "none")
            self.assertEqual(record.subject_payload()["public_effect"], "none")
        self.assertEqual(decision.canonical_result_binding["result"], "proved")

    def test_participant_provenance_rejects_fictional_ancestry_and_wrong_actor(self):
        for actor in (self.reviewer(), self.admission_actor()):
            with self.subTest(actor=type(actor).__name__):
                with self.assertRaises(ValueError):
                    replace(actor, root_thread_id="thread.invented", parent_thread_id="thread.invented")
                with self.assertRaises(ValueError):
                    replace(actor, participant_binding={**_identity(), "native_thread_id": "thread.someone-else"})
                with self.assertRaises(ValueError):
                    replace(actor, participant_binding={**_identity(), "assignment_id": "assignment.other"})

    def test_closed_provenance_does_not_accept_both_authority_formats(self):
        for actor in (self.reviewer(), self.admission_actor()):
            payload = actor.to_payload()
            payload["child_lineage"] = {"root_thread_id": "thread.root", "parent_thread_id": "thread.root", "assignment_id": actor.assignment_id}
            with self.subTest(actor=type(actor).__name__), self.assertRaises(ValueError):
                type(actor).from_payload(payload)

    def test_formal_binding_is_immutable_and_requires_exact_execution_facts(self):
        value = _identity()
        frozen = validated_formal_participant_binding(value)
        value["execution_id"] = "execution.changed-after-validation"
        self.assertEqual(frozen["execution_id"], "execution.reviewer")
        for update in ({"assignment_revision": True}, {"execution_id": ""}, {"claimed_role": "admitter"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validated_formal_participant_binding({**_identity(), **update})


class _FormalSources:
    """Read-only source fixture; authority is supplied independently of the grant."""

    def __init__(self):
        self.commit = 40
        self.author_thread = "thread.author"
        self.snapshot = None
        self.snapshot_sequence = 0

    @contextmanager
    def direct_recovery_read_scope(self):
        if self.snapshot is not None:
            raise AssertionError("direct recovery scopes cannot be nested")
        self.snapshot_sequence += 1
        self.snapshot = self.snapshot_sequence
        try:
            yield
        finally:
            self.snapshot = None

    def read_metadata(self):
        return {"current_project_commit": self.commit}

    def read_candidate_author_root_thread(self, reference):
        return self.author_thread

    def read_candidate_author_identity(self, reference):
        author = {"native_thread_id": self.author_thread, "participant_id": None, "execution_id": None}
        return {**author, "contributors": (author, *getattr(self, "publishers", ()))}

    def read_closed_challenge_conflicts(self, reference, document):
        return ()

    def read_complete_claim_admission_case(self, reference):
        expected = AdmissionEvidenceRef(self.case.evidence.evidence_id, 1, self.case.payload_digest)
        if reference != expected:
            raise ValueError("wrong exact Case")
        return self.case

    def read_complete_case_judgments(self, case_ref):
        self.read_complete_claim_admission_case(case_ref)
        return ((self.review,) if self.review is not None else ()), None

    def read_complete_claim_admission_review(self, reference):
        expected = AdmissionEvidenceRef(self.review.evidence.evidence_id, 1, self.review.payload_digest)
        if reference != expected:
            raise ValueError("wrong exact Review")
        return self.review

    def read_evidence_meaning_revision(self, evidence_id, revision):
        if evidence_id != self.review.evidence.evidence_id or revision != 1:
            raise ValueError("wrong exact Review Evidence")
        return {"payload_digest": self.review.payload_digest}


class _FormalService:
    project_id = "project.rh"
    _mission_id = "mission.rh"

    def __init__(self):
        self._store = _FormalSources()
        self.identity = _identity()
        self.issuer = {"participant_id": "participant.role1", "execution_id": "execution.role1", "native_thread_id": "thread.role1"}
        self.scope = {
            "role": "candidate_a1_reviewer",
            "target": {"kind": "candidate", "identity": "candidate.claim", "revision": 2, "payload_sha256": "a" * 64},
            "context": {"id": "context:review", "revision": 3, "payload_sha256": "c" * 64},
        }
        self.assignment = {"revision": 2, "payload_digest": "d" * 64, "document": {"formal_scope": self.scope, "instructions": "Independently examine the exact frozen claim."}}
        self.supervisor_revision = 1
        self.supervisor_holder = "participant.executive.one"
        self.current_holder = True
        self.preparing = False
        self.disposition = "continue"
        self.role = "candidate_a1_reviewer"
        self.candidate_provenance = {"kind": "mission_participant", "participant_id": "participant.author"}
        self.triage = SimpleNamespace(triage_record=None)
        self.control_reads = []

    def _participant_authority(self, binding):
        with self._store.direct_recovery_read_scope():
            return self._participant_authority_in_snapshot(binding)

    def _participant_authority_in_snapshot(self, binding):
        if self._store.snapshot is None:
            raise AssertionError("participant authority requires a held read snapshot")
        self.control_reads.append(("authority", binding["participant_id"], self._store.snapshot))
        is_issuer = dict(binding) == self.issuer
        if not is_issuer and dict(binding) != _binding(self.identity):
            raise ValueError("unrecognized actual participant execution")
        facts = {
            "role": "role1" if is_issuer else self.role,
            "responsibility_id": "mission.rh.role1" if is_issuer else self.identity["responsibility_id"],
            "assignment_id": None if is_issuer else self.identity["assignment_id"],
            "current_holder": True if is_issuer else self.current_holder,
            "preparing": False if is_issuer else self.preparing,
            "work_disposition": "continue" if is_issuer else self.disposition,
            "responsibility_revision": self.supervisor_revision,
            "supervisor_holder": self.supervisor_holder,
        }
        return issue_participant_authority(
            project_id=self.project_id, root_identity="root.workspace", canonical_authority_digest="f" * 64,
            mission_id=self._mission_id, binding=binding, authorization=facts,
        )

    def _organization_state(self):
        if self._store.snapshot is None:
            raise AssertionError("organization state requires a held read snapshot")
        return self

    def read(self, kind, identity):
        if self._store.snapshot is not None:
            self.control_reads.append((kind, identity, self._store.snapshot))
        if kind == "assignment" and identity == self.identity["assignment_id"]:
            return self.assignment
        if kind == "participant" and identity == self.identity["participant_id"]:
            return {"document": {"record_id": identity, "role": self.role, "status": "active", "execution_state": "running",
                                 "execution_id": self.identity["execution_id"], "native_thread_id": self.identity["native_thread_id"]}}
        raise ValueError("fixture has no such exact owner")

    @staticmethod
    def _parse_record_id(value):
        return tuple(value.split(":", 1))

    def _candidate_a1_selection_for_ref(self, *, candidate_id, revision, payload_sha256, permit_committed_triage):
        with self._store.direct_recovery_read_scope():
            if (candidate_id, revision, payload_sha256) != ("candidate.claim", 2, "a" * 64):
                raise ValueError("wrong exact Candidate")
            return self.triage, {"document": {"provenance": self.candidate_provenance}}

    def _candidate_a1_review_source_closure(self, candidate):
        with self._store.direct_recovery_read_scope():
            return ()

    def select_admission(self, role):
        candidate = CandidateA1Ref(self._mission_id, "candidate.claim", 2, "a" * 64)
        self.triage.triage_record = {"subject": {"reviewer": {"participant_binding": _identity("triage")}}}
        self._store.case = prepare_admission_case(
            project_id=self.project_id, candidate_ref=candidate,
            triage_ref=AdmissionEvidenceRef("evidence.triage", 1, "b" * 64),
            candidate_disposition="proof", exact_claim="The exact argument proves RH.",
            candidate_author_thread_id="thread.author", triage_reviewer_thread_id="thread.triage", source_closure=(),
        )
        case = self._store.case
        case_ref = AdmissionEvidenceRef(case.evidence.evidence_id, 1, case.payload_digest)
        actor = AdmissionActorProvenance(
            role=ADMISSION_REVIEWER_ROLE, identity="actor.admission-reviewer", thread_id="thread.admission-reviewer",
            **_actor_values("admission-reviewer"),
        )
        self._store.review = prepare_admission_review(
            candidate_ref=candidate, case_ref=case_ref, reviewer=actor,
            disposition="no_material_objection", review_finding="The independent review found no material objection.",
        )
        if role == "admission_reviewer":
            self._store.review = None
        self.role = role
        self.scope["role"] = role
        self.scope["target"] = {"kind": "evidence", "identity": case_ref.evidence_id, "revision": 1, "payload_sha256": case_ref.payload_sha256}


class ParticipantFormalGrantTests(unittest.TestCase):
    def setUp(self):
        self.service = _FormalService()
        self.context = SimpleNamespace(payload_digest="c" * 64, record=SimpleNamespace(document={"mission_id": "mission.rh"}))
        context_read = patch("research_core.participant_formal.read_context_revision", return_value=self.context)
        self.context_read = context_read.start()
        self.addCleanup(context_read.stop)

    def issue(self):
        return issue_participant_formal_grant(
            self.service,
            {"participant_id": self.service.identity["participant_id"], "assignment_revision": self.service.assignment["revision"]},
            binding=self.service.issuer,
        )

    def validate(self, grant):
        return validate_grant(self.service, grant, binding=_binding(self.service.identity))

    @staticmethod
    def redigest(grant):
        result = deep_thaw(grant)
        material = {key: value for key, value in result.items() if key not in {"grant_id", "grant_digest_sha256"}}
        digest = hashlib.sha256(canonical_json_bytes(material)).hexdigest()
        result.update(grant_id=digest, grant_digest_sha256=digest)
        return result

    def test_private_retained_grant_rejects_changed_content_and_origin(self):
        original = self.issue()
        request = {"participant_id": self.service.identity["participant_id"],
                   "assignment_revision": self.service.assignment["revision"]}
        self.service._store.commit += 1
        def resolve(retained):
            return issue_participant_formal_grant(self.service, request, binding=self.service.issuer,
                                                 retained_grant=retained)
        self.assertEqual(resolve(original), original)
        self.assertNotEqual(self.issue()["grant_digest_sha256"], original["grant_digest_sha256"])
        for field, changed in (
            ("project_id", "project.other"), ("mission_id", "mission.other"), ("role", "admitter"),
            ("assignment_digest", "9" * 64), ("assignment", "Different instructions."),
            ("participant_binding", {**original["participant_binding"], "execution_id": "execution.other"}),
            ("candidate_ref", {**original["candidate_ref"], "revision": True}),
            ("source_closure", [{"id": "evidence:other"}]), ("allowed_modes", ["retrieve"]),
            ("project_commit_cut", True), ("project_commit_cut", -1),
            ("project_commit_cut", self.service._store.commit + 1),
        ):
            with self.subTest(field=field, changed=changed), self.assertRaises(MissionInterfaceError) as forged:
                resolve(self.redigest({**original, field: changed}))
            self.assertEqual(forged.exception.code, "participant_formal_grant_invalid")
        for field, changed in (("grant_id", "0" * 64), ("grant_digest_sha256", "0" * 64),
                               ("project_commit_cut", self.service._store.commit)):
            with self.subTest(field=field), self.assertRaises(MissionInterfaceError) as tampered:
                resolve({**original, field: changed})
            self.assertEqual(tampered.exception.code, "participant_formal_grant_invalid")
        with self.assertRaisesRegex(ValueError, "closed shape"):
            issue_participant_formal_grant(self.service, {**request, "retained_grant": original}, binding=self.service.issuer)

    def test_grant_survives_another_executives_succession_without_reissuing_assignment(self):
        grant = self.issue()
        original_authority = self.validate(grant)[1]
        self.service.supervisor_revision += 1
        self.service.supervisor_holder = "participant.executive.successor"
        accepted, current_authority = self.validate(grant)
        self.assertNotEqual(original_authority.authority_sha256, current_authority.authority_sha256)
        self.assertEqual(accepted, grant)
        self.assertEqual(accepted["participant_binding"]["assignment_revision"], 2)

    def test_grant_control_reads_share_a_snapshot_and_validation_reads_fresh_authority(self):
        grant = self.issue()
        reads = self.service.control_reads
        self.assertEqual([(kind, identity) for kind, identity, _ in reads], [
            ("authority", self.service.issuer["participant_id"]),
            ("participant", self.service.identity["participant_id"]),
            ("authority", self.service.identity["participant_id"]),
            ("assignment", self.service.identity["assignment_id"]),
        ])
        self.assertEqual(len({snapshot for _, _, snapshot in reads}), 1)
        issuance_snapshot = reads[0][2]
        reads.clear()
        self.assertEqual(self.validate(grant)[0], grant)
        self.assertEqual([(kind, identity) for kind, identity, _ in reads], [
            ("authority", self.service.identity["participant_id"]),
            ("assignment", self.service.identity["assignment_id"]),
        ])
        self.assertEqual(len({snapshot for _, _, snapshot in reads}), 1)
        self.assertNotEqual(reads[0][2], issuance_snapshot)
        self.assertIsNone(self.service._store.snapshot)

    def test_grant_cut_is_the_control_snapshot_when_scientific_reads_follow_a_commit(self):
        control_cut = self.service._store.commit

        def read_after_commit(service, scope, *, permit_triaged):
            self.assertIsNone(service._store.snapshot)
            service._store.commit = control_cut + 1
            return _target_content(service, scope, permit_triaged=permit_triaged)

        with patch("research_core.participant_formal._target_content", side_effect=read_after_commit):
            grant = self.issue()
        self.assertEqual(self.service._store.commit, control_cut + 1)
        self.assertEqual(grant["project_commit_cut"], control_cut)
        self.assertEqual(self.validate(grant)[0], grant)

    def test_replacement_actor_cannot_inherit_predecessors_personal_grant(self):
        grant = self.issue()
        self.service.identity.update(participant_id="participant.successor", execution_id="execution.successor", native_thread_id="thread.successor")
        with self.assertRaisesRegex(MissionInterfaceError, "exact participant and assignment"):
            self.validate(grant)
        successor_grant = self.issue()
        self.assertNotEqual(successor_grant["grant_id"], grant["grant_id"])
        self.assertEqual(self.validate(successor_grant)[0], successor_grant)

    def test_own_assignment_revision_and_execution_change_each_revoke_grant(self):
        for change in ("assignment", "execution"):
            with self.subTest(change=change):
                self.service = _FormalService()
                grant = self.issue()
                if change == "assignment":
                    self.service.assignment["revision"] += 1
                    self.service.assignment["payload_digest"] = "e" * 64
                else:
                    self.service.identity["execution_id"] = "execution.renewed"
                with self.assertRaisesRegex(MissionInterfaceError, "exact participant and assignment"):
                    self.validate(grant)

    def test_rehashing_a_grant_does_not_allow_another_role_or_target(self):
        grant = self.issue()
        for field, value in (("role", "admitter"), ("candidate_ref", {"candidate_id": "candidate.unassigned", "revision": 2, "payload_sha256": "a" * 64})):
            forged = deep_thaw(grant)
            forged[field] = value
            with self.subTest(field=field), self.assertRaises(MissionInterfaceError):
                self.validate(self.redigest(forged))

    def test_no_formal_role_or_inactive_assignment_cannot_use_existing_grant(self):
        grant = self.issue()
        for field, value in (("role", "researcher"), ("current_holder", False), ("preparing", True), ("disposition", "stop")):
            old = getattr(self.service, field)
            setattr(self.service, field, value)
            with self.subTest(field=field), self.assertRaises(MissionInterfaceError):
                self.validate(grant)
            setattr(self.service, field, old)

    def test_author_cannot_review_by_thread_or_by_renewing_its_execution(self):
        self.service._store.author_thread = self.service.identity["native_thread_id"]
        with self.assertRaisesRegex(MissionInterfaceError, "conflicting author"):
            self.issue()
        self.service._store.author_thread = "thread.author.previous-execution"
        self.service.candidate_provenance["participant_id"] = self.service.identity["participant_id"]
        with self.assertRaisesRegex(MissionInterfaceError, "execution renewal"):
            self.issue()

    def test_exact_context_and_assigned_packet_cannot_drift(self):
        grant = self.issue()
        self.context.payload_digest = "e" * 64
        with self.assertRaisesRegex(MissionInterfaceError, "exact assigned revision"):
            self.validate(grant)
        self.context.payload_digest = "c" * 64
        forged = deep_thaw(grant)
        forged["source_closure"] = [{"kind": "evidence", "identity": "unassigned", "revision": 1, "payload_sha256": "e" * 64}]
        with self.assertRaisesRegex(MissionInterfaceError, "exact assigned source"):
            self.validate(self.redigest(forged))

    def test_successor_publisher_cannot_review_inherited_authorship(self):
        for role in ("candidate_a1_reviewer", "admission_reviewer", "admitter"):
            with self.subTest(role=role):
                self.service = _FormalService()
                if role != "candidate_a1_reviewer":
                    self.service.select_admission(role)
                self.service._store.publishers = ({
                    "participant_id": self.service.identity["participant_id"],
                    "execution_id": "execution.publisher.original",
                    "native_thread_id": "thread.publisher.original",
                },)
                self.assertNotEqual(self.service._store.author_thread, self.service.identity["native_thread_id"])
                with self.assertRaises(MissionInterfaceError) as raised:
                    self.issue()
                self.assertEqual(raised.exception.code, "participant_formal_role_conflict")

    def test_scope_cannot_turn_a_candidate_assignment_into_admission_authority(self):
        scope = deep_thaw(self.service.scope)
        scope["role"] = "admitter"
        with self.assertRaisesRegex(ValueError, "target kind"):
            validate_formal_scope(scope)
        with self.assertRaises(ValueError):
            issue_participant_formal_grant(
                self.service,
                {"participant_id": self.service.identity["participant_id"], "assignment_revision": 2, "role": "admitter"},
                binding=self.service.issuer,
            )

    def test_admission_actor_cannot_hide_prior_author_or_reviewer_role_by_renewing_execution(self):
        for role, prior_role in (("admission_reviewer", "author"), ("admitter", "author"), ("admission_reviewer", "triage"), ("admitter", "triage"), ("admitter", "admission-reviewer")):
            with self.subTest(role=role, prior_role=prior_role):
                self.service = _FormalService()
                self.service.select_admission(role)
                self.service.identity.update(
                    participant_id=f"participant.{prior_role}",
                    execution_id=f"execution.{prior_role}.renewed",
                    native_thread_id=f"thread.{prior_role}.renewed",
                )
                with self.assertRaises(MissionInterfaceError) as raised:
                    self.issue()
                self.assertEqual(raised.exception.code, "participant_formal_role_conflict")

    def test_disjoint_admission_actor_keeps_exact_case_and_review_binding(self):
        for role in ("admission_reviewer", "admitter"):
            with self.subTest(role=role):
                self.service = _FormalService()
                self.service.select_admission(role)
                grant = self.issue()
                self.assertEqual(self.validate(grant)[0], grant)
                self.assertEqual(grant["case_ref"]["payload_sha256"], self.service._store.case.payload_digest)
                if role == "admitter":
                    self.assertEqual(grant["review_ref"]["payload_sha256"], self.service._store.review.payload_digest)
                else:
                    self.assertIsNone(grant["review_ref"])

    def test_same_grant_can_recover_its_triage_but_cannot_replace_another_review(self):
        grant = self.issue()
        reference = {"grant_id": grant["grant_id"], "digest_sha256": grant["grant_digest_sha256"]}
        self.service.triage.triage_record = {"subject": {"reviewer": {"grant_ref": reference}}}
        self.assertEqual(self.validate(grant)[0], grant)
        reference["grant_id"] = "another-personal-grant"
        with self.assertRaises(MissionInterfaceError) as raised:
            self.validate(grant)
        self.assertEqual(raised.exception.code, "candidate_a1_review_already_completed")

    def formal_record(self):
        authority = self.service._participant_authority(_binding(self.service.identity))
        reviewer = CandidateA1ReviewerProvenance(
            reviewer_identity="mission-participant:participant.reviewer:execution.reviewer",
            reviewer_thread_id="thread.reviewer", **_actor_values(),
        )
        record = prepare_candidate_a1_triage(
            candidate_ref=CandidateA1Ref("mission.rh", "candidate.claim", 2, "a" * 64),
            reviewer=reviewer, disposition="admission_ready", review_finding="Exact review complete.",
            no_remaining_material_objection=True,
        )
        return authority.to_mapping(), record

    def test_commit_checks_effective_assignment_again_after_grant_validation(self):
        grant = self.issue()
        self.validate(grant)
        authority, record = self.formal_record()
        facts = deep_thaw(authority["authorization"])
        with patch("research_core.mission_organization.authorize_participant", return_value=facts):
            validate_formal_commit(self.service, authority, "commit_candidate_a1_triage_revision", record)
            self.service.assignment["revision"] += 1
            with self.assertRaisesRegex(ValueError, "assignment or holder change"):
                validate_formal_commit(self.service, authority, "commit_candidate_a1_triage_revision", record)
            self.service.assignment["revision"] -= 1
            facts["work_disposition"] = "stop"
            with self.assertRaisesRegex(ValueError, "current active holder"):
                validate_formal_commit(self.service, authority, "commit_candidate_a1_triage_revision", record)

    def test_commit_preserves_supervisor_succession_but_rejects_a_changed_target(self):
        authority, record = self.formal_record()
        current_facts = {**deep_thaw(authority["authorization"]), "responsibility_revision": 9, "supervisor_holder": "participant.executive.successor"}
        with patch("research_core.mission_organization.authorize_participant", return_value=current_facts):
            validate_formal_commit(self.service, authority, "commit_candidate_a1_triage_revision", record)
            self.service.scope["target"]["identity"] = "candidate.other"
            with self.assertRaisesRegex(ValueError, "exact assigned target"):
                validate_formal_commit(self.service, authority, "commit_candidate_a1_triage_revision", record)

    def test_original_actor_validation_does_not_transfer_authorship_to_successor(self):
        authority, record = self.formal_record()
        self.service.identity.update(participant_id="participant.successor", execution_id="execution.successor", native_thread_id="thread.successor")
        validate_formal_actor_source(record.reviewer, authority)
        successor = self.service._participant_authority(_binding(self.service.identity)).to_mapping()
        with self.assertRaisesRegex(ValueError, "original participant execution"):
            validate_formal_actor_source(record.reviewer, successor)


if __name__ == "__main__":
    unittest.main()
