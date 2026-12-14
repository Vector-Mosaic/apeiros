"""Exact proof-review progress for executive, Host and operator reads in a held Store cut."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

from .candidate_a1_triage import CandidateA1Ref, candidate_a1_triage_evidence_id
from .complete_claim_admission import (
    ADMISSION_REVIEW_MATERIAL_OBJECTION, AdmissionEvidenceRef, admission_case_evidence_id,
    admission_decision_evidence_id, admission_review_evidence_id,
)
from .json_support import canonical_json_bytes
from .mission_organization import _assignment_chain, _disposition
from .workspace_store import (
    WorkspaceIntegrityError, _candidate_mission_identity, _current_candidate_a1_projection_routes,
)


def _owner_ref(kind, identity, revision, digest):
    return {"kind": kind, "identity": identity, "revision": revision, "payload_sha256": digest}


def _evidence_ref(ref):
    return _owner_ref("evidence", ref.evidence_id, ref.revision, ref.payload_sha256)


def _evidence_head(connection, identity):
    row = connection.execute("SELECT revision,payload_digest FROM evidence_item_head WHERE evidence_id=?",
                             (identity,)).fetchone()
    return None if row is None else AdmissionEvidenceRef(identity, row["revision"], row["payload_digest"])


def review_stage_in_snapshot(store, mission_id, binding):
    """Use the same committed Case, effective Review and Decision that govern formal review."""
    binding.verify_issued()
    candidate_ref = CandidateA1Ref(mission_id, binding.candidate_id, binding.candidate_revision, binding.candidate_digest)
    case_ref = review = decision = None
    stage = "awaiting_a1_review"
    if binding.triage_disposition == "admission_ready":
        stage = "awaiting_admission_case"
        with store._connection(read_only=True) as connection:
            case_ref = _evidence_head(connection, admission_case_evidence_id(store.project_id, candidate_ref))
            if case_ref is not None:
                case = store.read_complete_claim_admission_case(case_ref)
                if case.candidate_ref != candidate_ref:
                    raise WorkspaceIntegrityError("Admission Case differs from its exact Candidate A1")
                stage = "awaiting_admission_review"
                reviews, decision = store.read_complete_case_judgments(case_ref)
                if reviews:
                    review = reviews[-1]
                    if review.candidate_ref != candidate_ref or review.case_ref != case_ref:
                        raise WorkspaceIntegrityError("Admission Review differs from the Candidate or Case")
                    stage = "awaiting_admission_decision"
                    if decision is not None:
                        stage = "awaiting_external_canonical_rebind"
    if binding.hold_lifecycle == "open":
        if (binding.triage_disposition not in (None, "admission_ready")
            or (decision is not None and decision.disposition != "authorize_exact_delta")):
            raise WorkspaceIntegrityError("OPEN A1 has a resolving review or decision")
    elif binding.admitted_result is not None:
        stage = "canonically_admitted"
    elif binding.admission_rejection is not None:
        stage = "rejected_at_admission"
    elif binding.triage_disposition == "invalidated":
        stage = "invalidated"
    else:
        stage = "resolved"
    return candidate_ref, stage, case_ref, review, decision


def _stage_assignments(store, mission_id, target, roles, prior_reviewer, organization_available):
    if not roles or not organization_available:
        return []
    state = store.read_mission_organization_state(mission_id)
    with store._connection(read_only=True) as connection:
        # Select only current assignment heads with the exact target identity; authenticate
        # every selected record and compare the complete immutable target before using it.
        matches = connection.execute(
            "SELECT h.record_id FROM mission_organization_head h JOIN mission_organization_revision r "
            "USING(mission_id,record_kind,record_id,revision,payload_digest) "
            "WHERE h.mission_id=? AND h.record_kind='assignment' "
            "AND json_extract(r.document_json,'$.formal_scope.target.identity')=? ORDER BY h.record_id",
            (mission_id, target["identity"]))
        assignments = []
        for row in matches:
            assigned = state.read("assignment", row["record_id"])
            assignment = assigned["document"]
            formal = assignment["formal_scope"]
            role = assignment["role"]
            if role not in roles or formal is None or formal["target"] != target:
                continue
            holder_id = assignment["current_holder_participant_id"]
            holder = state.read("participant", holder_id)
            participant = holder["document"]
            if participant["assignment_id"] != row["record_id"] or participant["role"] != role:
                raise WorkspaceIntegrityError("Formal assignment and its current holder disagree")
            if prior_reviewer and role == "admission_reviewer":
                original = prior_reviewer.participant_binding
                same_reviewer = (prior_reviewer.thread_id == participant["native_thread_id"]
                                 or (original and original["participant_id"] == holder_id))
                if same_reviewer:
                    # The completed original Review alone is not ongoing correction work.
                    # Role1 can explicitly renew the same holder's assignment on that Case.
                    renewed = original and assignment["lifecycle"] == "active" and (
                        original["assignment_id"] != row["record_id"]
                        or original["assignment_revision"] != assigned["revision"]
                        or original["execution_id"] != participant["execution_id"])
                    if not renewed:
                        continue
            launch = state.read("launch", participant["launch_id"])
            if launch["document"]["participant_id"] != holder_id:
                raise WorkspaceIntegrityError("Formal holder and its current launch disagree")
            directions = [*(_assignment_chain(state, row["record_id"])),
                          state.read("responsibility", assignment["responsibility_id"])]
            # A suspended or closed ancestor changes the holder's effective work.
            relevant_times = [item["created_at"] for item in directions if item["document"]["lifecycle"] != "active"]
            assignments.append({
                "assignment_id": row["record_id"], "assignment_revision": assigned["revision"],
                "role": role, "lifecycle": assignment["lifecycle"],
                "participant_id": holder_id, "participant_revision": holder["revision"],
                "participant_status": participant["status"], "execution_state": participant["execution_state"],
                "execution_id": participant["execution_id"], "native_thread_id": participant["native_thread_id"],
                "launch_state": launch["document"]["state"],
                "work_disposition": _disposition(state, "assignment", row["record_id"]),
                "last_progress_at": max(assigned["created_at"], holder["created_at"], launch["created_at"], *relevant_times),
            })
    return assignments


def candidate_a1_progress_in_snapshot(store, mission_id, binding):
    """Private metadata only. Timestamps come from committed facts, never observation time."""
    from .mission_interface import MissionInterface

    candidate, stage, case, review, decision = review_stage_in_snapshot(store, mission_id, binding)
    claim_ref = _owner_ref("candidate", candidate.candidate_id, candidate.revision, candidate.digest_sha256)
    exact = store._read_current_bound_owner_revision(**claim_ref)
    document = exact["document"]
    if _candidate_mission_identity(document) != mission_id or binding.project_id != store.project_id:
        raise WorkspaceIntegrityError("A1 progress crosses its bound Mission or Store")
    claim = MissionInterface._candidate_a1_disposition(document)
    triage = None if binding.triage_evidence_id is None else _owner_ref(
        "evidence", binding.triage_evidence_id, binding.triage_evidence_revision, binding.triage_evidence_payload_digest)
    case_ref = _evidence_ref(case) if case else None
    review_ref = _evidence_ref(review.ref) if review else None
    decision_ref = _owner_ref("evidence", decision.evidence.evidence_id, 1, decision.payload_digest) if decision else None
    stage_ref = decision_ref or review_ref or case_ref or triage or claim_ref
    roles = {
        "awaiting_a1_review": ("candidate_a1_reviewer",),
        "awaiting_admission_review": ("admission_reviewer",),
        "awaiting_admission_decision": (("admitter", "admission_reviewer") if review and
            review.disposition == ADMISSION_REVIEW_MATERIAL_OBJECTION else ("admitter",)),
    }.get(stage, ())
    organization_available = int(store.read_metadata()["schema_version"]) >= 13
    assignments = _stage_assignments(store, mission_id, case_ref or claim_ref, roles,
                                     review.reviewer if review else None, organization_available)
    with store._connection(read_only=True) as connection:
        if binding.admission_project_commit is not None and stage == "canonically_admitted":
            row = connection.execute("SELECT created_at FROM transition_journal WHERE project_commit_no=?",
                                     (binding.admission_project_commit,)).fetchone()
        elif binding.resolution_id is not None and stage == "resolved":
            row = connection.execute("SELECT created_at FROM hold_resolution WHERE resolution_id=?",
                                     (binding.resolution_id,)).fetchone()
        else:
            origin = stage_ref if stage_ref["kind"] == "evidence" else {
                "identity": binding.evidence_id, "revision": binding.evidence_revision}
            row = connection.execute("SELECT created_at FROM evidence_item_revision WHERE evidence_id=? AND revision=?",
                                     (origin["identity"], origin["revision"])).fetchone()
    if row is None:
        raise WorkspaceIntegrityError("Exact A1 stage has lost its originating committed record")
    return {"candidate_ref": candidate.to_payload(), "claim_disposition": claim, "stage": stage,
            "stage_ref": stage_ref, "triage_ref": triage, "case_ref": case_ref, "review_ref": review_ref,
            "decision_ref": decision_ref, "review_disposition": review.disposition if review else None,
            "review_corrected": bool(review and review.prior_review_ref),
            "review_objection_count": len(review.objections) if review else None,
            "last_progress_at": max([row["created_at"], *(item["last_progress_at"] for item in assignments)]),
            "organization_available": organization_available, "assignments": assignments}


def _poll_key(store, mission_id, metadata):
    """Track only open claims, their possible formal heads and Mission organization changes."""
    with store._connection(read_only=True) as connection:
        if int(metadata["root_digest_version"]) != 6:
            # Earlier Stores lack the authenticated open-route projection. Keep the
            # existing exact binding reader, invalidating on each changed source cut.
            key = [store.project_id, metadata["root_identity"], mission_id, metadata["current_root_digest"]]
            return hashlib.sha256(canonical_json_bytes(key)).hexdigest(), True
        routes = _current_candidate_a1_projection_routes(connection, project_id=store.project_id, mission_id=mission_id)
        material = [store.project_id, metadata["root_identity"], mission_id]
        for route in routes:
            ref = CandidateA1Ref(mission_id, route["candidate_id"], route["candidate_revision"], route["candidate_digest"])
            heads = []
            def lookup(identity):
                head = _evidence_head(connection, identity)
                if head is not None:
                    heads.append(head.to_payload())
                return head
            lookup(candidate_a1_triage_evidence_id(candidate_id=ref.candidate_id,
                   candidate_revision=ref.revision, candidate_digest_sha256=ref.digest_sha256))
            case = lookup(admission_case_evidence_id(store.project_id, ref))
            if case:
                review = lookup(admission_review_evidence_id(case))
                if review:
                    lookup(admission_decision_evidence_id(case, review))
                    corrected = lookup(admission_review_evidence_id(case, review))
                    if corrected:
                        lookup(admission_decision_evidence_id(case, corrected))
            material.append([dict(route), heads])
        if routes and int(metadata["schema_version"]) >= 13:
            # The schema13 cut index finds this Mission's last organization write directly.
            last = connection.execute(
                "SELECT j.digest_sha256 FROM transition_journal j WHERE j.project_commit_no=("
                "SELECT project_commit_no FROM mission_organization_revision WHERE mission_id=? "
                "AND record_kind IN ('responsibility','assignment','participant','launch') ORDER BY project_commit_no DESC LIMIT 1)", (mission_id,)).fetchone()
            material.append(last[0] if last else None)
    return hashlib.sha256(canonical_json_bytes(material)).hexdigest(), bool(routes)


def valid_proof_progress_key(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _diagnose_assignments(store, mission_id, progress, checked):
    """Augment private direction reads only. Do not infer a review from a finished turn."""
    from .formal_assignment import FormalAssignmentError, _check_direction, require_context
    state = store.read_mission_organization_state(mission_id)
    with store._connection(read_only=True) as connection:
        for assignment in progress["assignments"]:
            document = state.read("assignment", assignment["assignment_id"])["document"]
            context = document["formal_scope"]["context"]
            key = (context["id"], context["revision"], context["payload_sha256"])
            if key not in checked:
                try:
                    require_context(connection, store.project_id, mission_id, context)
                    checked[key] = None
                except FormalAssignmentError as exc:
                    checked[key] = exc.code
            issues = [checked[key]] if checked[key] else []
            try:
                _check_direction(document)
            except FormalAssignmentError as exc:
                issues.append(exc.code)
            if assignment["work_disposition"] == "suspend":
                issues.append("work_suspended")
            elif assignment["launch_state"] in ("failed", "cancelled"):
                issues.append("launch_" + assignment["launch_state"])
            elif assignment["execution_state"] in ("failed", "stopped"):
                issues.append("execution_" + assignment["execution_state"])
            elif assignment["work_disposition"] == "stop":
                issues.append("assignment_ended")
            assignment["blockers"] = issues
    return progress


def a1_review_page(store, mission_id, after, page_size, *, reviewer_target=None):
    """Group exact pending triage. Share references, never grants or decisions."""
    from .research_model import deep_thaw
    pending = [b for b in store._list_open_mission_candidate_a1_bindings(mission_id)
               if b.triage_disposition is None and (reviewer_target is None or b.candidate_id == reviewer_target["identity"])]
    def key(binding):
        return (binding.candidate_id, binding.candidate_revision)
    if after is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", after[1]):
            raise ValueError("use the previous a1_reviews next_after cursor")
        pending = [b for b in pending if key(b) > (after[0], int(after[1]))]
    selected = sorted(pending, key=key)[:page_size]
    groups, checked, sources, source_ids = {}, {}, [], {}
    previous = None
    for binding in selected:
        identity, revision = key(binding)
        target = {"kind": "candidate", "identity": identity, "revision": revision, "payload_sha256": binding.candidate_digest}
        exact = store._read_current_bound_owner_revision(**target)
        document = exact["document"]
        group = groups.setdefault(identity, [])
        refs = []
        for source in document.get("supporting_refs", ()):
            # A different selected passage or owner revision is different support.
            encoded = canonical_json_bytes(source)
            if encoded not in source_ids:
                source_ids[encoded] = len(sources)
                sources.append(deep_thaw(source))
            refs.append(source_ids[encoded])
        row = {"revision": revision, "payload_sha256": binding.candidate_digest,
               "support_indexes": refs,
               "standing": document.get("standing", {}).get("status") if isinstance(document.get("standing"), Mapping) else None}
        if reviewer_target is None:
            progress = candidate_a1_progress_in_snapshot(store, mission_id, binding)
            row["assignments"] = _diagnose_assignments(store, mission_id, progress, checked)["assignments"]
        else:
            row["assigned_target"] = reviewer_target == target
        if group:
            row["compared_with"] = group[-1]["revision"]
            row["changed_fields"] = sorted(k for k in set(document) | set(previous)
                                           if k not in document or k not in previous or document[k] != previous[k])
        group.append(row)
        previous = document
    return {"mission_id": mission_id, "source_project_commit": store.read_metadata()["current_project_commit"],
            "candidates": [{"candidate_id": identity, "revisions": rows} for identity, rows in groups.items()],
            "support": sources, "next_after": [identity, str(revision)] if len(pending) > page_size else None,
            "meaning": "Pending exact triage. Support indexes are zero-based within this page. Changed fields compare "
                       "the indicated revisions only. Read your assigned packet and check reuse independently. "
                       "An author correction, shared calculation or ended execution settles no disposition."}


def host_proof_progress_in_snapshot(store, mission_id, metadata, known_key):
    """Host-only poll. A matching key reuses the previously verified projection."""
    key, has_open = _poll_key(store, mission_id, metadata)
    if known_key == key:
        return {"proof_progress_key": key, "open_a1": None}
    claims = []
    if has_open:
        checked = {}
        for binding in store._list_open_mission_candidate_a1_bindings(mission_id):
            claims.append(_diagnose_assignments(store, mission_id,
                candidate_a1_progress_in_snapshot(store, mission_id, binding), checked))
    return {"proof_progress_key": key, "open_a1": claims}
