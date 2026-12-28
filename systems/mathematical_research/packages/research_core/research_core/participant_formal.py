"""Exact A1 and Admission authority for independently hosted participants.

The organization owns the current formal assignment. This adapter freezes its
exact target and binds its personal grant to the actual participant execution;
it does not invent native ancestry or transfer a predecessor's reviewer identity.
Scientific values, source closure, immutable Evidence and canonical boundaries
remain with their existing owners.
"""
from __future__ import annotations


import hashlib
import re
from typing import Any, Mapping

from .candidate_a1_triage import (
    CandidateA1ConcreteDefect, CandidateA1Ref, CandidateA1ReviewerProvenance,
    CANDIDATE_A1_TRIAGE_ADMISSION_READY, prepare_candidate_a1_triage,
)
from .complete_claim_admission import (
    ADMISSION_ADMITTER_ROLE, ADMISSION_REVIEWER_ROLE,
    ADMISSION_DECISION_AUTHORIZE, ADMISSION_DECISION_REJECT,
    ADMISSION_REVIEW_NO_MATERIAL_OBJECTION, ADMISSION_REVIEW_MATERIAL_OBJECTION, AdmissionActorProvenance,
    AdmissionEvidenceRef, AdmissionMaterialObjection, AdmissionOwnerRevisionRef,
    parse_objection_resolutions, validate_objection_resolution, prepare_admission_case,
    prepare_admission_review, prepare_admission_decision, TERMINAL_RECONSTRUCTION_GUIDANCE,
)
from .intermediate_admission import (
    INTERMEDIATE_CASE_PREFIX, ClaimRevisionRef, IneligibleIntermediateClaimKind, IntermediateCase, IntermediateDecision,
    IntermediateReview, IntermediateSecondJudgmentRequest, candidate_claim, requires_separate_decision,
)
from .context_revision import read_context_revision
from .json_support import canonical_json_bytes
from .mission_operation_contract import (
    INTERMEDIATE_DECISION_GUIDANCE, INTERMEDIATE_REVIEW_GUIDANCE,
    validate_participant_admission_case_request, validate_admission_review_request,
    validate_admission_decision_request, validate_candidate_a1_review_request,
    MissionOperationContractError, valid_a1_citation_selector,
)
from .participant_authority import authority_actor, validated_participant_binding
from .research_model import deep_freeze, deep_thaw
from .scientific_target import RH, for_project


FORMAL_ROLES = frozenset({"candidate_a1_reviewer", "admission_reviewer", "admitter"})
_GRANT_SCHEMA = "mathematical_research.participant_formal_grant.v1"
_GRANT_KEYS = frozenset({
    "schema_version", "project_id", "mission_id", "role", "participant_binding",
    "assignment_digest", "assignment", "context", "candidate_ref", "case_ref",
    "review_ref", "source_closure", "allowed_modes", "project_commit_cut",
    "grant_id", "grant_digest_sha256",
})
_PARTICIPANT_KEYS = frozenset({"participant_id", "execution_id", "native_thread_id",
                              "responsibility_id", "assignment_id", "assignment_revision"})


def _fail(code: str, message: str) -> None:
    # MissionInterface owns the public error protocol; import only when needed.
    from .mission_interface import MissionInterfaceError
    raise MissionInterfaceError(code, message)


def _closed(value: Any, keys: set[str] | frozenset[str], name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ValueError(f"{name} has the wrong closed shape")
    return value


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value


def _revision(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("formal revision must be a positive integer")
    return value


def _digest(value: Any) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("formal digest must be lowercase SHA256")
    return value


def validated_formal_participant_binding(value: Mapping[str, Any]) -> Mapping[str, Any]:
    value = _closed(value, _PARTICIPANT_KEYS, "formal participant binding")
    for key in _PARTICIPANT_KEYS - {"assignment_revision"}:
        _text(value[key], key)
    _revision(value["assignment_revision"])
    return deep_freeze(deep_thaw(value))


def validate_formal_scope(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate an exact formal assignment; this function grants no authority."""
    value = _closed(value, {"role", "target", "context"}, "formal scope")
    if value["role"] not in FORMAL_ROLES:
        raise ValueError("formal scope role is unsupported")
    target = _closed(value["target"], {"kind", "identity", "revision", "payload_sha256"}, "formal target")
    if target["kind"] != ("candidate" if value["role"] == "candidate_a1_reviewer" else "evidence"):
        raise ValueError("formal target kind differs from its role")
    _text(target["identity"], "formal target identity")
    _revision(target["revision"])
    _digest(target["payload_sha256"])
    context = _closed(value["context"], {"id", "revision", "payload_sha256"}, "formal Context")
    if not _text(context["id"], "formal Context id").startswith("context:"):
        raise ValueError("formal Context must be an exact Context selector")
    _revision(context["revision"])
    _digest(context["payload_sha256"])
    return deep_freeze(deep_thaw(value))


def _current_assignment(service: Any, binding: Mapping[str, Any]) -> tuple[Any, Mapping[str, Any], Mapping[str, Any]]:
    with service._store.direct_recovery_read_scope():
        return _current_assignment_in_snapshot(service, binding)


def _current_assignment_in_snapshot(service: Any, binding: Mapping[str, Any]) -> tuple[Any, Mapping[str, Any], Mapping[str, Any]]:
    authority = service._participant_authority_in_snapshot(binding)
    facts = authority.material["authorization"]
    if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        _fail("participant_formal_inactive", "Formal submission needs its effective active assignment holder.")
    if authority.assignment_id is None or authority.role not in FORMAL_ROLES:
        _fail("participant_formal_permission_denied", "The participant has no formal assignment.")
    assignment = service._organization_state().read("assignment", authority.assignment_id)
    return authority, assignment, _formal_assignment_scope(assignment, authority.role)


def _formal_assignment_scope(assignment: Mapping[str, Any], role: str) -> Mapping[str, Any]:
    scope = validate_formal_scope(assignment["document"].get("formal_scope"))
    if scope["role"] != role:
        _fail("participant_formal_permission_denied", "The formal role differs from its current assignment.")
    return scope


def _formal_identity(authority: Any, assignment: Mapping[str, Any]) -> Mapping[str, Any]:
    return validated_formal_participant_binding({
        **deep_thaw(authority.binding), "responsibility_id": authority.responsibility_id,
        "assignment_id": authority.assignment_id, "assignment_revision": assignment["revision"],
    })


def validate_formal_actor_source(actor: Any, authority: Mapping[str, Any]) -> None:
    """Check immutable authorship without reviving current authority on replay."""
    bound = validated_formal_participant_binding(actor.participant_binding)
    source_binding = validated_participant_binding(authority["binding"])
    if any(bound[key] != source_binding[key] for key in source_binding):
        raise ValueError("formal actor differs from original participant execution")
    expected_actor = "mission-participant:" + bound["participant_id"] + ":" + bound["execution_id"]
    actual_actor = getattr(actor, "reviewer_identity", getattr(actor, "identity", None))
    if actual_actor != expected_actor:
        raise ValueError("formal actor identity differs from original participant")


def participant_formal_capture_matches(capture: Mapping[str, Any] | None, actor: Any, mission_id: str) -> bool:
    """Match managed formal custody; historical child custody keeps its old owner."""
    if capture is None or actor.participant_binding is None:
        return False
    bound = validated_formal_participant_binding(actor.participant_binding)
    provenance = capture.get("provenance")
    return (isinstance(provenance, Mapping) and capture.get("mission_id") == mission_id
        and capture.get("capture_kind") == "output" and capture.get("executive_epoch_id") is None
        and capture.get("assignment_id") == bound["assignment_id"]
        and provenance.get("bridge") == "managed_participant_observation"
        and provenance.get("material_kind") == "output"
        and provenance.get("observation_id") == "participant-formal-" + actor.grant_id
        and all(provenance.get(key) == bound[key] for key in _PARTICIPANT_KEYS - {"assignment_revision"}))


def validate_formal_commit(state: Any, authority: Mapping[str, Any], command: str, record: Any) -> None:
    """Revalidate personal authority inside the Store's committing transaction.

    This is called only for a new effect. Original-operation replay verifies its
    authenticated original envelope and actor, without asking a successor to
    reacquire the predecessor's expired scientific permission.
    """
    from .mission_organization import authorize_participant
    facts = authorize_participant(state, authority["binding"])
    if not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        raise ValueError("formal effect requires its current active holder")
    if command in {"commit_complete_claim_admission_case", "commit_intermediate_case", "request_intermediate_second_judgment"}:
        if facts["role"] != "role1":
            raise ValueError("only Role1 may open a formal Admission Case")
        return
    roles = {"commit_intermediate_review": "admission_reviewer",
             "commit_intermediate_decision": "admitter",
             "commit_candidate_a1_triage_revision": "candidate_a1_reviewer",
             "commit_complete_claim_admission_review": "admission_reviewer",
             "commit_complete_claim_admission_decision": "admitter"}
    if command not in roles or facts["role"] != roles[command] or facts["assignment_id"] is None:
        raise ValueError("formal effect differs from its exact assigned role")
    actor = record.admitter if roles[command] == "admitter" else record.reviewer
    validate_formal_actor_source(actor, authority)
    assignment = state.read("assignment", facts["assignment_id"])
    scope = validate_formal_scope(assignment["document"].get("formal_scope"))
    if scope["role"] != roles[command]:
        raise ValueError("formal assignment scope differs from its role")
    expected_binding = {**deep_thaw(authority["binding"]),
        "responsibility_id": facts["responsibility_id"], "assignment_id": facts["assignment_id"],
        "assignment_revision": assignment["revision"]}
    if actor.participant_binding != expected_binding:
        raise ValueError("formal actor is stale after an assignment or holder change")
    if command == "commit_candidate_a1_triage_revision":
        ref = record.candidate_ref
        target = {"kind": "candidate", "identity": ref.candidate_id,
                  "revision": ref.revision, "payload_sha256": ref.digest_sha256}
    else:
        ref = record.case_ref
        target = {"kind": "evidence", "identity": ref.evidence_id,
                  "revision": ref.revision, "payload_sha256": ref.payload_sha256}
    if target != scope["target"] or scope["context"] != {
        "id": actor.context_id, "revision": actor.context_revision,
        "payload_sha256": actor.context_digest_sha256,
    }:
        raise ValueError("formal effect changes the exact assigned target or Context")


def _require_undecided_case_or_original_grant(decision, reviews, grant_id):
    if decision is None:
        return
    if grant_id == decision.admitter.grant_id or any(grant_id == item.reviewer.grant_id for item in reviews):
        return
    from .mission_interface import FormalCaseDecided
    evidence = decision.evidence
    raise FormalCaseDecided(f"evidence:{evidence.evidence_id}@{evidence.revision}", decision.disposition)


def _target_content(service: Any, scope: Mapping[str, Any], *, permit_triaged: bool, grant_id: str | None = None) -> Mapping[str, Any]:
    target = scope["target"]
    context = scope["context"]
    from .workspace_store import StaleCommandError
    if not context["id"].removeprefix("context:").strip():
        _fail("participant_formal_context_absent", "The formal Context has no owner identity after context:.")
    kind, context_id = service._parse_record_id(context["id"])
    try:
        persisted = read_context_revision(service._store, context_id=context_id, revision=context["revision"])
    except StaleCommandError:
        _fail("participant_formal_context_absent", "The exact Context revision is absent. Retain the full stored identity after context:.")
    if kind != "context" or persisted.payload_digest != context["payload_sha256"] or persisted.record.document["mission_id"] != service._mission_id:
        _fail("participant_formal_context_mismatch", "Formal Context differs from the exact assigned revision.")
    if scope["role"] == "candidate_a1_reviewer":
        candidate_ref = {"candidate_id": target["identity"], "revision": target["revision"], "payload_sha256": target["payload_sha256"]}
        triage, candidate = service._candidate_a1_selection_for_ref(**candidate_ref, permit_committed_triage=permit_triaged)
        ref = CandidateA1Ref(service._mission_id, target["identity"], target["revision"], target["payload_sha256"])
        author_identity = service._store.read_candidate_author_identity(ref)
        author = author_identity["native_thread_id"]
        if not isinstance(author, str) or not author:
            _fail("participant_formal_author_unknown", "Exact Candidate authorship is required for independent review.")
        contributors = [*author_identity["contributors"],
                        *service._store.read_closed_challenge_conflicts(ref, candidate["document"])]
        return {"candidate_ref": candidate_ref, "case_ref": None, "review_ref": None,
                "source_closure": tuple(service._candidate_a1_review_source_closure(candidate)),
                "prohibited_threads": {item["native_thread_id"] for item in contributors},
                "prohibited_participants": {item["participant_id"] for item in contributors if item["participant_id"] is not None},
                "triage": triage, "candidate": candidate}
    case_ref = AdmissionEvidenceRef(target["identity"], target["revision"], target["payload_sha256"])
    if case_ref.evidence_id.startswith(INTERMEDIATE_CASE_PREFIX):
        case, reviews, decision = service._store.read_intermediate_adjudication(case_ref)
        candidate = read_intermediate_candidate(service, case.candidate_ref)
        contributors = (*case.contributors, case.opened_by)
        prohibited = {item["native_thread_id"] for item in contributors}
        prohibited_participants = {item["participant_id"] for item in contributors if item["participant_id"] is not None}
    else:
        case = service._store.read_complete_claim_admission_case(case_ref)
        triage, candidate = service._candidate_a1_selection_for_ref(
            candidate_id=case.candidate_ref.candidate_id, revision=case.candidate_ref.revision,
            payload_sha256=case.candidate_ref.digest_sha256, permit_committed_triage=True)
        author_identity = service._store.read_candidate_author_identity(case.candidate_ref)
        contributors = [*author_identity["contributors"], *service._store.read_closed_challenge_conflicts(
            case.candidate_ref, candidate["document"])]
        prohibited = {case.candidate_author_thread_id, case.triage_reviewer_thread_id}
        prohibited.update(item["native_thread_id"] for item in contributors)
        prohibited_participants = {item["participant_id"] for item in contributors if item["participant_id"] is not None}
        if triage.triage_record is not None:
            identity = triage.triage_record.get("subject", {}).get("reviewer", {}).get("participant_binding", {})
            if isinstance(identity.get("participant_id"), str):
                prohibited_participants.add(identity["participant_id"])
        reviews, decision = service._store.read_complete_case_judgments(case_ref)
    if case.candidate_ref.mission_id != service._mission_id or case.project_id != service.project_id:
        _fail("participant_formal_case_mismatch", "Formal Case belongs to another Mission.")
    candidate_ref = {"candidate_id": case.candidate_ref.candidate_id, "revision": case.candidate_ref.revision,
                     "payload_sha256": case.candidate_ref.digest_sha256}
    if any(item.candidate_ref != case.candidate_ref for item in reviews):
        _fail("participant_formal_review_mismatch", "The relied Review differs from the exact Case.")
    _require_undecided_case_or_original_grant(decision, reviews, grant_id)
    review_ref = None
    if scope["role"] == "admitter":
        if isinstance(case, IntermediateCase) and for_project(case.project_id).single_review_intermediates:
            request = service._store.read_intermediate_second_judgment_request(case_ref)
            if not requires_separate_decision(case, reviews, request):
                from .mission_interface import IntermediateSecondJudgmentUnneeded
                raise IntermediateSecondJudgmentUnneeded(reviews[-1].ref if reviews else None)
        if not reviews:
            _fail("participant_formal_review_missing", "The exact Case has no independent Admission Review.")
        review_ref = reviews[-1].ref
        for item in reviews:
            prohibited.add(item.reviewer.thread_id)
            if item.reviewer.participant_binding is not None:
                prohibited_participants.add(item.reviewer.participant_binding["participant_id"])
    elif reviews:
        own_submission = next((item for item in reviews if item.reviewer.grant_id == grant_id), None)
        if own_submission is not None:
            review_ref = own_submission.prior_review_ref
        elif reviews[-1].disposition == ADMISSION_REVIEW_MATERIAL_OBJECTION:
            review_ref = reviews[-1].ref
        else:
            _fail("participant_formal_review_completed", "The Case already has an effective no-material-objection Review.")
    return {"candidate_ref": candidate_ref,
            "case_ref": case_ref.to_payload(), "review_ref": None if review_ref is None else review_ref.to_payload(),
            "source_closure": tuple(item.to_payload() for item in case.source_closure),
            "prohibited_threads": prohibited, "prohibited_participants": prohibited_participants,
            "case": case, "candidate": candidate}


def _check_independence(participant_id: str, native_thread_id: str | None, content: Mapping[str, Any]) -> None:
    if native_thread_id in content["prohibited_threads"] or participant_id in content.get("prohibited_participants", ()):
        _fail("participant_formal_role_conflict", "The actual actor has a conflicting author or reviewer identity.")
    candidate = content.get("candidate", {}).get("document", {})
    provenance = candidate.get("provenance", {})
    if provenance.get("kind") == "mission_participant" and provenance.get("participant_id") == participant_id:
        _fail("participant_formal_role_conflict", "An author's execution renewal does not create an independent reviewer.")


def issue_participant_formal_grant(service: Any, request: Mapping[str, Any], *, binding: Mapping[str, Any],
                                  retained_grant: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Resolve a Role1-issued exact assignment into one personal execution grant."""
    from .mission_organization import pending_formal_assignment
    from .mission_interface import FormalGrantReferenceRejected, MissionInterfaceError
    from .workspace_store import StaleCommandError

    parsed = _closed(request, {"participant_id", "assignment_revision"}, "formal grant request")
    _text(parsed["participant_id"], "formal participant")
    _revision(parsed["assignment_revision"])
    with service._store.direct_recovery_read_scope():
        issuer = service._participant_authority_in_snapshot(binding)
        issuer_facts = issuer.material["authorization"]
        if not issuer_facts["current_holder"] or issuer_facts["preparing"] or issuer_facts["work_disposition"] != "continue":
            _fail("participant_formal_permission_denied", "Formal grant issuance needs current effective authority.")
        if issuer.role != "role1" and issuer.participant_id != parsed["participant_id"]:
            _fail("participant_formal_permission_denied", "Only Role1 or the exact assigned participant may resolve its formal grant.")
        state = service._organization_state()
        participant = state.read("participant", parsed["participant_id"])["document"]
        target_binding = {"participant_id": parsed["participant_id"], "execution_id": participant["execution_id"], "native_thread_id": participant["native_thread_id"]}
        pending = pending_formal_assignment(state, participant) if issuer.role == "role1" and retained_grant is None else None
        if pending is None:
            authority, assignment, scope = _current_assignment_in_snapshot(service, target_binding)
        else:
            assignment = pending
            scope = _formal_assignment_scope(assignment, participant["role"])
        if assignment["revision"] != parsed["assignment_revision"]:
            raise FormalGrantReferenceRejected("participant_formal_assignment_stale", "The formal assignment has changed.")
        if retained_grant is None and participant["execution_state"] in {"stopped", "failed"}:
            raise FormalGrantReferenceRejected("participant_formal_execution_ended",
                "The execution ended. Assignment edits do not restart it. Select a fresh eligible reviewer.")
        # This is the control/assignment snapshot cut; exact scientific owners
        # below may read their sources in later scopes.
        project_commit_cut = int(service._store.read_metadata()["current_project_commit"])
    try:
        content = _target_content(service, scope, permit_triaged=False)
        _check_independence(participant["record_id"], participant["native_thread_id"], content)
    except StaleCommandError as exc:
        raise FormalGrantReferenceRejected("participant_formal_source_stale",
            "A frozen mathematical source could not be resolved. Have Role1 inspect the exact assignment.") from exc
    except MissionInterfaceError as exc:
        if exc.code not in {"participant_formal_context_absent", "participant_formal_context_mismatch",
                "participant_formal_role_conflict", "participant_formal_review_missing", "participant_formal_review_completed",
                "participant_formal_author_unknown", "participant_formal_case_mismatch", "candidate_a1_review_candidate_invalid",
                "candidate_a1_review_already_completed", "candidate_a1_review_candidate_closed"}:
            raise
        raise FormalGrantReferenceRejected(exc.code, str(exc)) from exc
    if pending is not None:
        from .mission_interface import FormalGrantLaunchPending
        raise FormalGrantLaunchPending()
    if retained_grant is not None:
        origin_cut = retained_grant.get("project_commit_cut") if isinstance(retained_grant, Mapping) else None
        if type(origin_cut) is not int or not 0 <= origin_cut <= project_commit_cut:
            _fail("participant_formal_grant_invalid", "The retained grant project cut is invalid.")
        # The Host supplies the original personal grant from its private execution custody.
        # Resolve today's eligibility above, then compare the complete contract at its original cut.
        project_commit_cut = origin_cut
    grant = build_personal_grant(project_id=service.project_id, mission_id=service._mission_id,
        role=authority.role, participant_binding=_formal_identity(authority, assignment),
        assignment=assignment, context=scope["context"], candidate_ref=content["candidate_ref"],
        case_ref=content["case_ref"], review_ref=content["review_ref"],
        source_closure=content["source_closure"], project_commit_cut=project_commit_cut)
    if retained_grant is not None and canonical_json_bytes(grant) != canonical_json_bytes(retained_grant):
        raise FormalGrantReferenceRejected("participant_formal_grant_invalid", "The retained grant differs from the exact authorized grant.")
    return grant


def build_personal_grant(*, project_id: str, mission_id: str, role: str,
                         participant_binding: Mapping[str, Any], assignment: Mapping[str, Any],
                         context: Mapping[str, Any], candidate_ref: Mapping[str, Any],
                         case_ref: Mapping[str, Any] | None, review_ref: Mapping[str, Any] | None,
                         source_closure: Any, project_commit_cut: int) -> Mapping[str, Any]:
    """Derive the same personal grant from issuance or authenticated historical state."""
    material = {"schema_version": _GRANT_SCHEMA, "project_id": project_id,
                "mission_id": mission_id, "role": role,
                "participant_binding": deep_thaw(participant_binding),
                "assignment_digest": assignment["payload_digest"], "assignment": assignment["document"]["instructions"],
                "context": deep_thaw(context), "candidate_ref": deep_thaw(candidate_ref),
                "case_ref": deep_thaw(case_ref), "review_ref": deep_thaw(review_ref),
                "source_closure": deep_thaw(source_closure),
                "allowed_modes": ["usage", "retrieve", "submit"],
                "project_commit_cut": project_commit_cut}
    digest = hashlib.sha256(canonical_json_bytes(material)).hexdigest()
    return deep_freeze({**material, "grant_id": digest, "grant_digest_sha256": digest})


def validate_grant(service: Any, grant: Mapping[str, Any], *, binding: Mapping[str, Any]) -> tuple[Mapping[str, Any], Any]:
    grant = _closed(grant, _GRANT_KEYS, "participant formal grant")
    material = {key: deep_thaw(value) for key, value in grant.items() if key not in {"grant_id", "grant_digest_sha256"}}
    digest = hashlib.sha256(canonical_json_bytes(material)).hexdigest()
    if grant["schema_version"] != _GRANT_SCHEMA or grant["grant_id"] != digest or grant["grant_digest_sha256"] != digest:
        _fail("participant_formal_grant_invalid", "The formal grant content differs from its exact identity.")
    authority, assignment, scope = _current_assignment(service, validated_participant_binding(binding))
    if (grant["project_id"] != service.project_id or grant["mission_id"] != service._mission_id
        or grant["participant_binding"] != _formal_identity(authority, assignment)
        or grant["assignment_digest"] != assignment["payload_digest"]
        or grant["assignment"] != assignment["document"]["instructions"]
        or grant["role"] != authority.role or grant["context"] != scope["context"]
        or tuple(grant["allowed_modes"]) != ("usage", "retrieve", "submit")):
        _fail("participant_formal_grant_inactive", "The grant no longer belongs to this exact participant and assignment.")
    cut = grant["project_commit_cut"]
    if type(cut) is not int or cut < 0 or cut > int(service._store.read_metadata()["current_project_commit"]):
        _fail("participant_formal_grant_invalid", "The grant project cut is invalid.")
    content = _target_content(service, scope, permit_triaged=True, grant_id=grant["grant_id"])
    _check_independence(authority.participant_id, authority.native_thread_id, content)
    for key in ("candidate_ref", "case_ref", "review_ref", "source_closure"):
        if deep_thaw(grant[key]) != deep_thaw(content[key]):
            _fail("participant_formal_grant_invalid", f"The grant {key} differs from its exact assigned source.")
    triage = content.get("triage")
    if triage is not None and triage.triage_record is not None:
        stored = triage.triage_record.get("subject", {}).get("reviewer", {}).get("grant_ref", {})
        if stored.get("grant_id") != grant["grant_id"] or stored.get("digest_sha256") != grant["grant_digest_sha256"]:
            _fail("candidate_a1_review_already_completed", "The exact A1 was triaged under another personal grant.")
    return deep_freeze(deep_thaw(grant)), authority


def _capture(service: Any, request: Mapping[str, Any], grant: Mapping[str, Any], authority: Any) -> str:
    result = service.capture_participant_material_observation({
        "observation_id": "participant-formal-" + grant["grant_id"],
        "material_kind": "output", "content": canonical_json_bytes(request).decode("utf-8"),
    }, binding=authority.binding)
    kind, capture_id = service._parse_record_id(result["material_id"])
    if kind != "capture":
        raise ValueError("formal custody returned a non-Capture identity")
    return capture_id


def _actor_values(grant: Mapping[str, Any]) -> dict[str, Any]:
    identity = grant["participant_binding"]
    return {"root_thread_id": None, "parent_thread_id": None,
            "assignment_id": identity["assignment_id"], "participant_binding": deep_thaw(identity),
            "context_id": grant["context"]["id"], "context_revision": grant["context"]["revision"],
            "context_digest_sha256": grant["context"]["payload_sha256"],
            "grant_id": grant["grant_id"], "grant_digest_sha256": grant["grant_digest_sha256"]}


def _intermediate_submission_effect(project_id: str) -> str:
    target = for_project(project_id)
    if target.single_review_intermediates:
        return (f"One favorable independent review ordinarily publishes the exact {target.short_name} "
                "intermediate claim with its reasoning and qualifications. Role1 or the reviewer can "
                "request a separate admitter by naming a pivotal issue in second_judgment_reason "
                "before publication. A material objection blocks publication. A previously recorded "
                "two-stage Review retains its required Decision.")
    return ("An author-disjoint approve Decision after a separate favorable review atomically publishes "
            "only this intermediate claim revision. The complete-target process owns the terminal verdict.")


def _formal_usage(service: Any, grant: Mapping[str, Any]) -> Mapping[str, Any]:
    role = grant["role"]
    target = grant["case_ref"]
    intermediate = target is not None and target["evidence_id"].startswith(INTERMEDIATE_CASE_PREFIX)
    return deep_freeze({"schema_version": "mathematical_research.participant_formal_usage.v1", "mode": "usage",
                        "role": role, "allowed_modes": ["usage", "retrieve", "submit"],
                        "purpose": "Independently examine the exact assigned claim. A correction reviewer receives the prior material-objection Review and may report no remaining objection only with an individually source-backed resolution of each indexed objection on the unchanged case. Shared scientific sources remain available.",
                        **({"terminal_reconstruction": TERMINAL_RECONSTRUCTION_GUIDANCE}
                           if role != "candidate_a1_reviewer" and not intermediate else {}),
                        **({"submission_fields": INTERMEDIATE_REVIEW_GUIDANCE if role == "admission_reviewer" else INTERMEDIATE_DECISION_GUIDANCE,
                            "submission_effect": _intermediate_submission_effect(service.project_id)}
                           if intermediate else {}),
                        "target": deep_thaw(grant["candidate_ref"] if role == "candidate_a1_reviewer" else grant["case_ref"]),
                        "target_retrieval_handle": (
                            f"candidate:{grant['candidate_ref']['candidate_id']}@{grant['candidate_ref']['revision']}"
                            if target is None else AdmissionEvidenceRef.from_payload(target).retrieval_handle
                        ),
                        **({"review_retrieval_handle": AdmissionEvidenceRef.from_payload(grant["review_ref"]).retrieval_handle}
                           if grant["review_ref"] is not None else {}),
                        "canonical_effect": "none", "public_effect": "none"})


def execute_participant_formal(service: Any, request: Mapping[str, Any], *, grant: Mapping[str, Any], binding: Mapping[str, Any]) -> Mapping[str, Any]:
    grant, authority = validate_grant(service, grant, binding=binding)
    role = grant["role"]
    validator = {"candidate_a1_reviewer": validate_candidate_a1_review_request,
                 "admission_reviewer": validate_admission_review_request,
                 "admitter": validate_admission_decision_request}[role]
    try:
        parsed = validator(request)
    except MissionOperationContractError as exc:
        if role != "candidate_a1_reviewer" or request.get("mode") != "submit":
            raise
        return _a1_refusal(service, request, grant, exc.location)
    if parsed["mode"] == "usage":
        return _formal_usage(service, grant)
    if parsed["mode"] == "retrieve":
        packet = (service._candidate_a1_review_retrieve(parsed, grant) if role == "candidate_a1_reviewer"
                  else service._admission_retrieve(parsed, grant))
        if role == "candidate_a1_reviewer":
            packet = deep_freeze({**packet, "items": [
                {**item, "citation": _a1_citation(item["reference"])} if item["reference"]["kind"] == "evidence" else item
                for item in packet["items"]]})
        if parsed.get("page_size") == 1 and "cursor" not in parsed:
            opening = {"formal_guidance": _formal_usage(service, grant), **packet}
            if packet["next_cursor"] is not None:
                # The ordinary cursor binds page size. Offer the standard packet size
                # starting after this first item, so a long case need not be read one item at a time.
                cursor = (service._candidate_a1_review_cursor(grant_id=grant["grant_id"], page_size=25, position=1)
                          if role == "candidate_a1_reviewer" else service._admission_cursor(grant["grant_id"], 25, 1))
                opening["continue_packet"] = {"mode": "retrieve", "page_size": 25, "cursor": cursor}
            return deep_freeze(opening)
        return packet
    return (_submit_triage(service, parsed, grant, authority) if role == "candidate_a1_reviewer"
            else _submit_admission(service, parsed, grant, authority))


def _a1_refusal(service: Any, request: Mapping[str, Any], grant: Mapping[str, Any], location: str) -> Mapping[str, Any]:
    """Only before capture. Show source metadata, never substitute it into a judgment."""
    from .workspace_store import StaleCommandError

    issues = []
    citations = request.get("cited_basis")
    if isinstance(citations, (tuple, list)):
        by_digest = {entry["payload_sha256"]: entry for entry in grant["source_closure"] if entry["kind"] == "evidence"}
        seen = set()
        for index, item in enumerate(citations):
            path = f"$.cited_basis[{index}]"
            if not valid_a1_citation_selector(item):
                issues.append({"location": path, "reason": "exact_evidence_id_and_revision_required"})
                continue
            digest = item.get("payload_sha256")
            key = (item["id"], item["revision"])
            try:
                source = service._read_recovery_owner_revision(
                    kind="evidence", identity=item["id"].removeprefix("evidence:"), revision=item["revision"])
            except StaleCommandError:
                source = None
            if source is None or source["mission_id"] != service._mission_id:
                issue = {"location": path, "reason": "evidence_revision_unavailable"}
                match = by_digest.get(digest) if isinstance(digest, str) else None
                if match:
                    issue["same_digest_in_packet"] = _a1_citation(match)
                issues.append(issue)
            elif source["reference"]["payload_sha256"] != digest:
                issues.append({"location": path + ".payload_sha256",
                               "reason": ("digest_mismatch" if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
                                          else "expected_64_lowercase_hex_digits"),
                               "stored_reference": _a1_citation(source["reference"])})
            elif key in seen:
                issues.append({"location": path, "reason": "duplicate_citation"})
            seen.add(key)
    if not re.fullmatch(r"\$(?:\.[a-z_][a-z0-9_]*|\[[0-9]+\])*", location):
        location = "$"
    return deep_freeze({"mode": "submit", "status": "rejected",
        "error": {"code": "candidate_a1_review_request_invalid", "outcome": "not_executed",
                  "location": issues[0]["location"] if issues and location == "$.cited_basis" else location},
        "correction": {"citation_issues": issues, "usage_call": {"tool": "rh_mission_a1_review", "arguments": {"mode": "usage"}}},
        "meaning": "No Capture or disposition was written. Check the indicated fields and re-read the sources. "
                   "Use only exact Evidence revisions actually relied on. Correct the input in a fresh submit call."})


def _a1_citation(reference: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": "evidence:" + reference["identity"], "revision": reference["revision"],
            "payload_sha256": reference["payload_sha256"]}


def _submit_triage(service: Any, parsed: Mapping[str, Any], grant: Mapping[str, Any], authority: Any) -> Mapping[str, Any]:
    from .mission_interface import MissionInterfaceError
    from .workspace_store import StaleCommandError

    try:
        basis = tuple(service._candidate_a1_review_evidence_ref(item, mission_id=service._mission_id)
                      for item in parsed.get("cited_basis", ()))
    except (StaleCommandError, MissionInterfaceError) as exc:
        if isinstance(exc, MissionInterfaceError) and exc.code not in {"review_cited_basis_invalid", "candidate_a1_review_basis_invalid"}:
            raise
        return _a1_refusal(service, parsed, grant, "$.cited_basis")
    if len(set(basis)) != len(basis):
        return _a1_refusal(service, parsed, grant, "$.cited_basis")
    ref = grant["candidate_ref"]
    candidate_ref = CandidateA1Ref(service._mission_id, ref["candidate_id"], ref["revision"], ref["payload_sha256"])
    reviewer = CandidateA1ReviewerProvenance(reviewer_identity=authority_actor(authority),
        reviewer_thread_id=authority.native_thread_id, **_actor_values(grant))
    record = prepare_candidate_a1_triage(project_id=service.project_id, candidate_ref=candidate_ref, reviewer=reviewer,
        disposition=parsed["disposition"], review_finding=parsed["review_finding"],
        cited_basis=basis,
        concrete_defects=tuple(CandidateA1ConcreteDefect(**deep_thaw(item)) for item in parsed.get("concrete_defects", ())),
        no_remaining_material_objection=parsed["no_remaining_material_objection"],
        limitations=tuple(parsed.get("limitations", ())), non_inferences=tuple(parsed.get("non_inferences", ())))
    capture_id = _capture(service, parsed, grant, authority)
    outcome = service._store.commit_candidate_a1_triage_revision(
        executive_epoch_id=None, participant_authority=authority.to_mapping(), record=record,
        source={"capture_id": capture_id, "artifact_ordinal": 0, "exact_scope": {
            "kind": "candidate_a1_triage_submission", "candidate_id": candidate_ref.candidate_id,
            "candidate_revision": candidate_ref.revision, "candidate_digest": candidate_ref.digest_sha256, "grant_id": reviewer.grant_id}},
        lease=service._writer_lease(), command_id="candidate-a1-triage:" + reviewer.grant_id,
        actor=reviewer.reviewer_identity, expected_canonical_authority_digest=authority.canonical_authority_digest)
    evidence_ref = AdmissionEvidenceRef(record.evidence.evidence_id, record.evidence.revision, record.payload_digest)
    return deep_freeze({"schema_version": "mathematical_research.candidate_a1_review_submission.v1",
        "mode": "submit", "status": "completed", "disposition": record.disposition,
        "candidate_ref": candidate_ref.to_payload(), "triage_evidence_ref": evidence_ref.to_payload(),
        "retrieval_handle": evidence_ref.retrieval_handle,
        "replayed": outcome.replayed, "canonical_effect": "none", "public_effect": "none"})


def read_intermediate_candidate(service: Any, reference: CandidateA1Ref) -> Mapping[str, Any]:
    candidate = service._read_recovery_owner_revision(
        kind="candidate", identity=reference.candidate_id, revision=reference.revision)
    if (reference.mission_id != service._mission_id or candidate["mission_id"] != reference.mission_id
        or candidate["reference"]["payload_sha256"] != reference.digest_sha256):
        _fail("admission_candidate_invalid", "Intermediate Admission requires the exact authenticated Mission Candidate.")
    return candidate


def _intermediate_baseline(service: Any) -> Any:
    from .executive_orientation import canonical_snapshot_in_snapshot
    with service._store.direct_recovery_read_scope():
        return canonical_snapshot_in_snapshot(service)


def _submit_admission(service: Any, parsed: Mapping[str, Any], grant: Mapping[str, Any], authority: Any) -> Mapping[str, Any]:
    reviewing = grant["role"] == "admission_reviewer"
    case_ref = AdmissionEvidenceRef.from_payload(grant["case_ref"])
    intermediate = case_ref.evidence_id.startswith(INTERMEDIATE_CASE_PREFIX)
    if intermediate:
        if "reconstruction" in parsed or "verified_reconstruction" in parsed:
            _fail("intermediate_admission_terminal_field",
                  INTERMEDIATE_REVIEW_GUIDANCE if reviewing else INTERMEDIATE_DECISION_GUIDANCE)
        case, previous_reviews, _ = service._store.read_intermediate_adjudication(case_ref)
        baseline = _intermediate_baseline(service)
    else:
        case = service._store.read_complete_claim_admission_case(case_ref)
    target = for_project(case.project_id)
    if "second_judgment_reason" in parsed and (not intermediate or not target.single_review_intermediates):
        _fail("admission_second_judgment_ineligible", "Only an eligible intermediate Review accepts a pivotal issue for a second judgment.")
    actor = AdmissionActorProvenance(role=ADMISSION_REVIEWER_ROLE if reviewing else ADMISSION_ADMITTER_ROLE,
        identity=authority_actor(authority), thread_id=authority.native_thread_id, **_actor_values(grant))
    def resolve_citation(value: Mapping[str, Any]) -> AdmissionOwnerRevisionRef:
        return service._review_cited_owner_ref(value, mission_id=service._mission_id)

    common = {"candidate_ref": case.candidate_ref, "case_ref": case_ref,
              "disposition": parsed["disposition"],
              "objections": tuple(AdmissionMaterialObjection.from_payload(item) for item in parsed.get("objections", ())),
              "cited_basis": tuple(resolve_citation(item) for item in parsed.get("cited_basis", ())),
              "limitations": tuple(parsed.get("limitations", ())), "non_inferences": tuple(parsed.get("non_inferences", ()))}
    domain = "intermediate_admission" if intermediate else "complete_claim_admission"
    stage = "review" if reviewing else "decision"
    scope = {"kind": f"{domain}_{stage}_submission", "candidate_id": case.candidate_ref.candidate_id,
             "candidate_revision": case.candidate_ref.revision, "candidate_digest": case.candidate_ref.digest_sha256,
             "case_id": case_ref.evidence_id, "case_digest": case_ref.payload_sha256, "grant_id": actor.grant_id}
    if intermediate:
        common["target_selector"] = target.selector
        scope["grant_project_commit_cut"] = grant["project_commit_cut"]
    if reviewing:
        prior = AdmissionEvidenceRef.from_payload(grant["review_ref"]) if grant["review_ref"] is not None else None
        details = {**common, "reviewer": actor, "review_finding": parsed["review_finding"],
                   "prior_review_ref": prior, "objection_resolutions": parse_objection_resolutions(
                       parsed.get("objection_resolutions", ()), resolve_citation)}
        if intermediate:
            original = next((r for r in previous_reviews if r.reviewer.grant_id == actor.grant_id), None)
            policy = "single_review" if target.single_review_intermediates else None
            record = IntermediateReview(**details, review_policy=original.review_policy if original else policy,
                                        second_judgment_reason=parsed.get("second_judgment_reason"))
            if prior is not None:
                record.check_prior_review(service._store.read_intermediate_review(prior))
            commit = service._store.commit_intermediate_review
        else:
            service._require_terminal_reconstruction(parsed, case_ref, actor.grant_id)
            record = prepare_admission_review(**details, project_id=case.project_id, reconstruction=parsed.get("reconstruction"))
            if prior is not None:
                validate_objection_resolution(service._store.read_complete_claim_admission_review(prior), record)
            commit = service._store.commit_complete_claim_admission_review
    else:
        review_ref = AdmissionEvidenceRef.from_payload(grant["review_ref"])
        review = (service._store.read_intermediate_review(review_ref) if intermediate
                  else service._store.read_complete_claim_admission_review(review_ref))
        if parsed["disposition"] == ADMISSION_DECISION_AUTHORIZE and review.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION:
            _fail("admission_authorization_denied", "authorize_exact_delta requires the exact no_material_objection Review.")
        details = {**common, "review_ref": review_ref, "admitter": actor, "decision_basis": parsed["decision_basis"]}
        if intermediate:
            record = IntermediateDecision(**details)
            commit = service._store.commit_intermediate_decision
        else:
            service._require_terminal_reconstruction(parsed, case_ref, actor.grant_id, review=review)
            record = prepare_admission_decision(**details, project_id=case.project_id, candidate_disposition=case.candidate_disposition,
                                                exact_claim=case.exact_claim, verified_reconstruction=parsed.get("verified_reconstruction"))
            commit = service._store.commit_complete_claim_admission_decision
        scope.update(review_id=review_ref.evidence_id, review_digest=review_ref.payload_sha256)
    capture_id = _capture(service, parsed, grant, authority)
    command = domain.replace("_", "-") + "-" + stage + ":" + actor.grant_id
    outcome = commit(**({"baseline_snapshot": baseline} if intermediate else {"executive_epoch_id": None}),
        participant_authority=authority.to_mapping(), record=record,
        source={"capture_id": capture_id, "artifact_ordinal": 0, "exact_scope": scope}, lease=service._writer_lease(),
        command_id=command, actor=actor.identity, expected_canonical_authority_digest=authority.canonical_authority_digest)
    published_claim = outcome.result["result"].get("published_claim") if intermediate else None
    ref = AdmissionEvidenceRef(record.evidence.evidence_id, 1, record.payload_digest)
    return deep_freeze({"schema_version": f"mathematical_research.{domain}_submission.v1",
        "mode": "submit", "status": "completed", "role": actor.role, "disposition": record.disposition,
        "record_ref": service._admission_outward_ref(ref), "retrieval_handle": ref.retrieval_handle,
        **({"published_claim": published_claim} if published_claim is not None else {}),
        "canonical_result_binding": deep_thaw(getattr(record, "canonical_result_binding", None)),
        "candidate_a1_effect": "resolve_exact_a1_as_independently_invalidated" if not intermediate and not reviewing and record.disposition == ADMISSION_DECISION_REJECT else "none",
        "replayed": outcome.replayed, "canonical_effect": "published_intermediate_claim" if published_claim is not None else "none",
        "mathematical_effect": "admitted_intermediate_claim" if published_claim is not None else "none",
        "mission_effect": "none", "strategy_effect": "none", "public_effect": "none"})


def _open_intermediate_case(service: Any, proposal: Mapping[str, Any], ref: CandidateA1Ref, authority: Any, *, commissioned: bool = False) -> Mapping[str, Any]:
    from .proof_criteria import THETA_CRITERION_ID, THETA_CRITERION_SUBJECTS

    candidate = read_intermediate_candidate(service, ref)
    try:
        claim = candidate_claim(candidate["document"])
    except IneligibleIntermediateClaimKind as exc:
        from .mission_interface import IntermediateCaseCandidateKindIneligible
        raise IntermediateCaseCandidateKindIneligible(exc.kind) from exc
    authors = service._store.read_candidate_author_identity(ref)
    case = IntermediateCase(project_id=service.project_id, candidate_ref=ref, opened_by=authority.binding,
        baseline_authority_digest=authority.canonical_authority_digest, claim_id=proposal["claim_id"],
        expected_head=None if proposal["expected_head"] is None else ClaimRevisionRef.from_payload(proposal["expected_head"]),
        dependencies=tuple(ClaimRevisionRef.from_payload(item) for item in proposal["dependencies"]),
        change_basis=proposal["change_basis"], claim=claim, second_judgment_reason=proposal.get("second_judgment_reason"),
        proof_criterion_subjects=(THETA_CRITERION_SUBJECTS
            if for_project(service.project_id) == RH and proposal["claim_id"] == THETA_CRITERION_ID else ()),
        source_closure=tuple(AdmissionOwnerRevisionRef.from_payload(item) for item in
                             service._candidate_a1_review_source_closure(candidate, require_a1=False)),
        contributors=tuple({key: row[key] for key in ("native_thread_id", "participant_id")} for row in authors["contributors"]))
    case_ref = case.ref
    # A commissioned opening is a single-effect phase with a stable original
    # operation ID. Even concurrent recovery across a change of baseline must
    # use the same Store command slot; a changed Case cannot commit twice.
    command_id = "commissioned-intermediate-case" if commissioned else "intermediate-admission-case:" + case_ref.evidence_id
    outcome = service._store.commit_intermediate_case(record=case, baseline_snapshot=_intermediate_baseline(service),
        participant_authority=authority.to_mapping(), lease=service._writer_lease(), actor=authority_actor(authority),
        command_id=command_id, expected_canonical_authority_digest=authority.canonical_authority_digest)
    return deep_freeze({"schema_version": "mathematical_research.intermediate_admission_case_result.v1", "status": "opened",
        "case_ref": service._admission_outward_ref(case_ref), "retrieval_handle": case_ref.retrieval_handle,
        "candidate_ref": ref.to_payload(), "replayed": outcome.replayed,
        "canonical_effect": "none", "mathematical_effect": "none", "mission_effect": "none", "strategy_effect": "none", "public_effect": "none"})


def open_participant_admission_case(service: Any, request: Mapping[str, Any], *, binding: Mapping[str, Any], commissioned: bool = False) -> Mapping[str, Any]:
    from .workspace_store import StaleCommandError
    parsed = validate_participant_admission_case_request(request)
    authority = service._participant_authority(binding)
    facts = authority.material["authorization"]
    if authority.role != "role1" or not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue":
        _fail("participant_formal_permission_denied", "Opening a formal Case requires the current Role1 holder.")
    if "case_ref" in parsed:
        from .intermediate_attention import judgment_path
        from .mission_interface import IntermediateRequestRefused

        target = for_project(service.project_id)
        selector = parsed["case_ref"]
        # Only this reserved Case namespace has two published spellings.
        # Never try arbitrary identity prefixes or recover a missing digest.
        stored = selector["id"]
        if stored.startswith("evidence:" + INTERMEDIATE_CASE_PREFIX):
            stored = stored.removeprefix("evidence:")
        if not target.single_review_intermediates or not re.fullmatch(
                re.escape(INTERMEDIATE_CASE_PREFIX) + r"[0-9a-f]{64}", stored):
            raise IntermediateRequestRefused("invalid_case")
        case_ref = AdmissionEvidenceRef(stored, selector["revision"], selector["payload_sha256"])
        with service._store.direct_recovery_read_scope():
            try:
                case, reviews, decision = service._store.read_intermediate_adjudication(case_ref)
            except StaleCommandError as exc:
                raise IntermediateRequestRefused("invalid_case") from exc
            if case.mission_id != service._mission_id or case.project_id != service.project_id:
                raise IntermediateRequestRefused("invalid_case")
            previous = service._store.read_intermediate_second_judgment_request(case_ref)
            path = judgment_path(service, case, reviews, decision, previous)
            if path["stage"] in ("decided", "single_review_complete"):
                raise IntermediateRequestRefused("closed_case")
            if path["separate_decision_required"]:
                # Readback, never a receipt for a new reason, an assignment,
                # a replayed write, a grant or a mathematical judgment.
                return deep_freeze({"schema_version": "mathematical_research.intermediate_judgment_status.v1",
                    "status": "separate_decision_already_required", **path,
                    "request_recorded": False, "canonical_effect": "none", "mathematical_effect": "none",
                    "mission_effect": "none", "strategy_effect": "none", "public_effect": "none"})
        record = IntermediateSecondJudgmentRequest(candidate_ref=case.candidate_ref, case_ref=case_ref,
            requested_by=authority.binding, second_judgment_reason=parsed["second_judgment_reason"], target_selector=target.selector)
        outcome = service._store.request_intermediate_second_judgment(record=record,
            baseline_snapshot=_intermediate_baseline(service), participant_authority=authority.to_mapping(),
            lease=service._writer_lease(), actor=authority_actor(authority),
            command_id="intermediate-second-judgment:" + record.evidence_id,
            expected_canonical_authority_digest=authority.canonical_authority_digest)
        return deep_freeze({"schema_version": "mathematical_research.intermediate_second_judgment_request_result.v1",
            "status": "second_judgment_requested", "case_ref": service._admission_outward_ref(case_ref),
            "request_ref": service._admission_outward_ref(record.ref), "retrieval_handle": record.ref.retrieval_handle,
            "replayed": outcome.replayed, "canonical_effect": "none", "mathematical_effect": "none",
            "mission_effect": "none", "strategy_effect": "none", "public_effect": "none"})
    selector = parsed["candidate_ref"]
    kind, candidate_id = service._parse_record_id(selector["id"])
    if kind != "candidate":
        _fail("admission_candidate_invalid", "Admission requires one exact Candidate revision.")
    ref = CandidateA1Ref(service._mission_id, candidate_id, selector["revision"], selector["payload_sha256"])
    if "intermediate" in parsed:
        return _open_intermediate_case(service, parsed["intermediate"], ref, authority, commissioned=commissioned)
    triage, candidate = service._candidate_a1_selection_for_ref(candidate_id=candidate_id, revision=ref.revision,
        payload_sha256=ref.digest_sha256, permit_committed_triage=True)
    if triage.hold_lifecycle != "open" or triage.triage_disposition != CANDIDATE_A1_TRIAGE_ADMISSION_READY or triage.triage_record is None:
        _fail("admission_candidate_ineligible", "Admission requires an OPEN exact A1 with admission_ready triage.")
    claim = candidate["document"].get("complete_target_claim")
    if not isinstance(claim, Mapping) or claim.get("target") != for_project(service.project_id).selector:
        _fail("admission_candidate_ineligible", "Admission requires the exact complete claim for the Mission project.")
    author = service._store.read_candidate_author_root_thread(ref)
    reviewer = triage.triage_record.get("subject", {}).get("reviewer", {}).get("reviewer_thread_id")
    if not isinstance(author, str) or not isinstance(reviewer, str):
        _fail("admission_candidate_author_unknown", "Admission needs the exact Candidate author and triage reviewer.")
    record = prepare_admission_case(project_id=service.project_id, candidate_ref=ref,
        triage_ref=AdmissionEvidenceRef(triage.triage_evidence_id, triage.triage_evidence_revision, triage.triage_evidence_payload_digest),
        candidate_disposition=claim["disposition"], exact_claim=candidate["document"]["exact_statement"],
        candidate_author_thread_id=author, triage_reviewer_thread_id=reviewer,
        source_closure=tuple(AdmissionOwnerRevisionRef.from_payload(item) for item in service._candidate_a1_review_source_closure(candidate)),
        limitations=("canonical result creation remains a separate authorized effect",))
    case_ref = AdmissionEvidenceRef(record.evidence.evidence_id, 1, record.payload_digest)
    try:
        existing = service._store.read_complete_claim_admission_case(case_ref)
    except StaleCommandError:
        existing = None
    if existing is not None:
        if existing != record:
            raise ValueError("Admission Case identity resolves to different exact content")
        replayed = True
    else:
        outcome = service._store.commit_complete_claim_admission_case(executive_epoch_id=None,
            participant_authority=authority.to_mapping(), record=record, lease=service._writer_lease(),
            command_id="complete-claim-admission-case:" + record.evidence.evidence_id,
            actor=authority_actor(authority), expected_canonical_authority_digest=authority.canonical_authority_digest)
        replayed = outcome.replayed
    case_ref = AdmissionEvidenceRef(record.evidence.evidence_id, record.evidence.revision, record.payload_digest)
    return deep_freeze({"schema_version": "mathematical_research.complete_claim_admission_case_result.v1",
        "status": "opened", "case_ref": service._admission_outward_ref(case_ref), "retrieval_handle": case_ref.retrieval_handle,
        "candidate_ref": ref.to_payload(), "replayed": replayed, "canonical_effect": "none",
        "mathematical_effect": "none", "mission_effect": "none", "strategy_effect": "none", "public_effect": "none"})
