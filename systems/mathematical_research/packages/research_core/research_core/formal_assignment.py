"""Resolve formal directions from authenticated owners before launch and at commit.

Only new directions are checked here. Historical records remain readable, including
broken assignments that Role1 needs to withdraw or repair. No direction issues a
personal grant, decides a claim or changes a hold.
"""
from __future__ import annotations

import hashlib
import re

from . import workspace_store as ws
from .complete_claim_admission import ADMISSION_CASE_EVIDENCE_ID_PREFIX, AdmissionEvidenceRef
from .intermediate_admission import INTERMEDIATE_CASE_PREFIX, IntermediateCase
from .json_support import canonical_json_bytes
from .mission_organization import OrganizationError, _disposition, role1_responsibility_id


class FormalAssignmentError(OrganizationError):
    """Closed corrections safe to show before any organization effect."""

    def __init__(self, code, message, *, revision=None):
        self.revision = revision
        super().__init__(code, message)


def _error(reason, message, *, revision=None):
    raise FormalAssignmentError("participant_formal_" + reason, message, revision=revision)


def require_context(connection, project_id, mission_id, context):
    # The first colon separates type from identity. Never guess a missing prefix
    # or silently substitute a newer Context for an explicitly selected revision.
    identity = context["id"].removeprefix("context:")
    if context["revision"] > 2**63 - 1:
        _error("context_absent", "The Context revision is outside the stored integer range.")
    row = connection.execute("SELECT * FROM context_revision WHERE object_id=? AND revision=?",
                             (identity, context["revision"])).fetchone()
    if row is None:
        _error("context_absent", "No such Context revision. Use context:<full stored identity> including any context. prefix.")
    document, _ = ws._read_historical_typed_revision(connection, project_id=project_id,
        object_id=ws.TypedWorkspaceId(ws.IdentityKind.CONTEXT, identity), row=row)
    if document["mission_id"] != mission_id or row["payload_digest"] != context["payload_sha256"]:
        _error("context_mismatch", "Use the SHA-256 and full selector of one exact Context in this Mission.")


def _scientific_context(connection, project_id, mission_id):
    mission_key = ws.TypedWorkspaceId(ws.IdentityKind.MISSION, mission_id)
    mission = ws._typed_head_from_connection(connection, mission_key)
    if mission is None:
        raise ws.WorkspaceIntegrityError("Commissioning Mission is absent")
    document, _ = ws._read_historical_typed_revision(connection, project_id=project_id, object_id=mission_key, row=mission)
    identity = document.get("scientific_context_id")
    row = ws._typed_head_from_connection(connection, ws.TypedWorkspaceId(ws.IdentityKind.CONTEXT, identity)) if identity else None
    if row is None:
        _error("scientific_context_unavailable", "This Mission has no current scientific Context. Supply an exact Context with assign_work.")
    return {"id": "context:" + identity, "revision": row["revision"], "payload_sha256": row["payload_digest"]}


def _open_targets(connection, project_id, mission_id):
    return {(item["candidate_id"], item["candidate_revision"]): item["candidate_digest"]
            for item in ws._current_candidate_a1_projection_routes(connection, project_id=project_id, mission_id=mission_id)}


def _available_for_commission(connection, state, identity, revisions):
    """Keep active, pending and deliberately suspended reviewers under their current owner."""
    rows = connection.execute(
        "SELECT h.record_id FROM mission_organization_head h JOIN mission_organization_revision r "
        "USING(mission_id,record_kind,record_id,revision,payload_digest) "
        "WHERE h.mission_id=? AND h.record_kind='assignment' "
        "AND json_extract(r.document_json,'$.formal_scope.target.identity')=? ORDER BY h.record_id",
        (state.mission_id, identity))
    for row in rows:
        assignment = state.read("assignment", row["record_id"])["document"]
        if assignment["role"] != "candidate_a1_reviewer":
            continue
        target = assignment["formal_scope"]["target"]
        if target["identity"] != identity or target["revision"] not in revisions:
            continue
        disposition = _disposition(state, "assignment", row["record_id"])
        participant = state.read("participant", assignment["current_holder_participant_id"])["document"]
        launch = state.read("launch", participant["launch_id"])["document"]
        if disposition == "suspend" or (disposition == "continue" and participant["status"] != "retired"
                and participant["execution_state"] not in ("stopped", "failed")
                and launch["state"] not in ("failed", "cancelled")):
            _error("review_assigned", "An existing reviewer is assigned, launching or held. Inspect a1_reviews before replacing work.",
                   revision=target["revision"])


def commission_inputs(connection, project_id, state, operation_id, value):
    """Expand only explicitly selected revisions. No latest-head selection."""
    identity = value["candidate_id"]
    revisions = value["revisions"]
    if (not isinstance(identity, str) or not identity.strip() or not isinstance(revisions, list) or not revisions
            or any(type(r) is not int or r <= 0 for r in revisions) or len(set(revisions)) != len(revisions)):
        _error("selection_invalid", "Use the bare candidate_id and a nonempty list of distinct positive integer revisions.")
    mission_id = state.mission_id
    targets = _open_targets(connection, project_id, mission_id)
    for revision in revisions:
        if (identity, revision) not in targets:
            _error("a1_not_open", "Select an exact open Candidate from list kind=a1_reviews.", revision=revision)
    _available_for_commission(connection, state, identity, revisions)
    context = _scientific_context(connection, project_id, mission_id)
    for revision in revisions:
        target = {"kind": "candidate", "identity": identity, "revision": revision,
                  "payload_sha256": targets[(identity, revision)]}
        suffix = ".a1." + hashlib.sha256(canonical_json_bytes([project_id, mission_id, operation_id, target])).hexdigest()
        yield {"role": "candidate_a1_reviewer", "responsibility_id": role1_responsibility_id(mission_id),
               "parent_assignment_id": None, "routine_succession": False, "assignment_id": "assignment" + suffix,
               "participant_id": "participant" + suffix, "launch_id": "launch" + suffix,
               "formal_scope": {"role": "candidate_a1_reviewer", "target": target, "context": context},
               "instructions": f"Independently triage candidate:{identity}@{revision} ({target['payload_sha256']}). "
                               "Retrieve your exact review packet. Check applicable shared calculations against this revision. "
                               "Record your own disposition for this revision or report the specific blocker to Role1."}


def _check_direction(document):
    """Reject explicit contradictory selectors. Free text can never retarget a grant."""
    target = document["formal_scope"]["target"]
    instructions = document["instructions"]
    identity = target["identity"]
    name = "candidate:" + identity if target["kind"] == "candidate" else identity
    # Directions can discuss other mathematics. A competing explicit formal
    # handle or a different revision of this same named target is ambiguous.
    prefix = "candidate:" if target["kind"] == "candidate" else r"evidence:(?:complete-claim-admission-case:|intermediate-admission-case:)"
    typed = "" if target["kind"] == "candidate" else r"(?:evidence:)?"
    handles = re.findall(r"(?<![\w:.-])" + typed + "(" + prefix + r"[^\s@,;()]+)@([0-9]+)\b", instructions)
    revisions = re.findall(r"(?<![\w.-])" + re.escape(identity) + r"(?:@|\s+(?i:revision)\s+)([0-9]+)\b", instructions)
    subject = "candidate" if target["kind"] == "candidate" else "case"
    revisions += re.findall(r"(?i)\b(?:triage|review|adjudicate|target)\s+(?:the\s+)?(?:" + subject +
                            r"\s+)?(?:@|revision\s+)([0-9]+)\b", instructions)
    expected = str(target["revision"])
    if (any(label != name or revision.lstrip("0") != expected for label, revision in handles)
            or any(revision.lstrip("0") != expected for revision in revisions)):
        _error("direction_conflict", "The written target differs from formal_scope. Specify just the assigned target and its exact revision.")


def _require_case(connection, project_id, mission_id, target, cas):
    if target["revision"] > 2**63 - 1:
        _error("case_mismatch", "The Case revision is outside the stored integer range.")
    ref = AdmissionEvidenceRef(target["identity"], target["revision"], target["payload_sha256"])
    try:
        if ref.evidence_id.startswith(INTERMEDIATE_CASE_PREFIX):
            from .intermediate_admission_store_read import read_record
            case = read_record(connection, ref, IntermediateCase, cas=cas)
        elif ref.evidence_id.startswith(ADMISSION_CASE_EVIDENCE_ID_PREFIX):
            case = ws._admission_case_from_connection(connection, ref, cas=cas)
        else:
            _error("case_mismatch", "Select the exact frozen Admission Case, including its full Evidence identity.")
    except ws.StaleCommandError:
        _error("case_mismatch", "The Admission Case identity, revision or SHA-256 is stale.")
    if case.candidate_ref.mission_id != mission_id or case.project_id != project_id:
        _error("case_mismatch", "The Admission Case belongs to another Mission.")


def check_assignments(connection, project_id, mission_id, request, change, *, cas):
    """Both preflight and the writer resolve the exact scientific owners."""
    if request["operation"] not in ("assign_work", "revise_assignment", "commission_a1_review"):
        return
    contexts = set()
    targets = None
    for item in change.writes:
        if item.record_kind != "assignment" or item.document["formal_scope"] is None:
            continue
        if request["operation"] == "revise_assignment" and "formal_scope" not in request["input"]:
            _error("scope_required", "Repeat or replace the full formal_scope on every formal revision. Text cannot change the target.")
        _check_direction(item.document)
        scope = item.document["formal_scope"]
        context = scope["context"]
        key = (context["id"], context["revision"], context["payload_sha256"])
        if key not in contexts:
            require_context(connection, project_id, mission_id, context)
            contexts.add(key)
        target = scope["target"]
        if target["kind"] == "evidence":
            _require_case(connection, project_id, mission_id, target, cas)
            continue
        if targets is None:
            targets = _open_targets(connection, project_id, mission_id)
        identity, revision = target["identity"], target["revision"]
        digest = targets.get((identity, revision))
        if digest is None:
            _error("a1_not_open", "The exact Candidate has no open A1 in this Mission. Read a1_reviews.", revision=revision)
        if digest != target["payload_sha256"]:
            _error("candidate_mismatch", "The Candidate SHA-256 differs from this exact revision.", revision=revision)
        candidate = ws.TypedWorkspaceId(ws.IdentityKind.CANDIDATE, identity)
        row = connection.execute("SELECT * FROM candidate_revision WHERE object_id=? AND revision=?",
                                 (identity, revision)).fetchone()
        if row is None or row["payload_digest"] != digest:
            raise ws.WorkspaceIntegrityError("Projected A1 is missing its exact Candidate")
        document, _ = ws._read_historical_typed_revision(connection, project_id=project_id, object_id=candidate, row=row)
        if ws._candidate_mission_identity(document) != mission_id or not ws._candidate_document_requires_a1(document):
            raise ws.WorkspaceIntegrityError("Projected A1 differs from its Candidate")
        # Admission-ready claims can still have an open hold after triage.
        if ws._candidate_a1_triage_from_connection(connection, mission_id=mission_id, candidate_id=identity,
                candidate_revision=revision, candidate_digest=digest, cas=cas) is not None:
            _error("a1_already_triaged", "Triage is recorded. Read proof_attention for the next stage.", revision=revision)
