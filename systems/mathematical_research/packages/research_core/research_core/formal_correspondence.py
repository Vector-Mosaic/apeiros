"""Exact scientific readback alongside an unchanged responsibility-addressed message."""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Mapping

from .candidate_a1_triage import CandidateA1Ref
from .complete_claim_admission import AdmissionEvidenceRef
from .intermediate_admission import INTERMEDIATE_CASE_PREFIX
from .mission_organization import role1_responsibility_id
from .participant_authority import validated_participant_binding

_FORMAL_ROLES = frozenset({"candidate_a1_reviewer", "admission_reviewer", "admitter"})
_log = logging.getLogger(__name__)


def optional_lookup(operation, *args):
    """A failed optional scientific read cannot refuse a valid send or hide its original."""
    try:
        return operation(*args)
    except Exception as exc:
        _log.warning("formal correspondence lookup unavailable (%s)", type(exc).__name__)
        return None


def _scope(service, sender, assignment_id, revision, formal, holder, cut):
    if not holder or not formal or formal["role"] not in _FORMAL_ROLES:
        return None
    target = formal["target"]
    case_ref = None
    if formal["role"] == "candidate_a1_reviewer":
        if target["kind"] != "candidate":
            return None
        frozen = service._candidate_a1_binding_for_ref(candidate_id=target["identity"], revision=target["revision"],
            payload_sha256=target["payload_sha256"], permit_committed_triage=True)
        candidate = CandidateA1Ref(service._mission_id, frozen.candidate_id, frozen.candidate_revision, frozen.candidate_digest)
    else:
        if target["kind"] != "evidence":
            return None
        case_ref = AdmissionEvidenceRef(target["identity"], target["revision"], target["payload_sha256"])
        if case_ref.evidence_id.startswith(INTERMEDIATE_CASE_PREFIX):
            case = service._store.read_intermediate_case(case_ref)
        else:
            case = service._store.read_complete_claim_admission_case(case_ref)
        candidate = case.candidate_ref
        if candidate.mission_id != service._mission_id or case.project_id != service.project_id:
            return None
    return {"mission_id": service._mission_id, "sender": dict(sender), "role": formal["role"],
            "assignment_id": assignment_id, "assignment_revision": revision,
            "addressed_holder_id": holder, "case_ref": case_ref.to_payload() if case_ref else None,
            "candidate_ref": candidate.to_payload(), "project_commit": cut}


def capture_scope(service, facts, destination_kind, destination_id):
    if (facts["role"] not in _FORMAL_ROLES or not facts["current_holder"] or facts["preparing"]
            or facts["work_disposition"] != "continue" or destination_kind != "responsibility"
            or destination_id != role1_responsibility_id(service._mission_id)):
        return None
    holder = service._organization_state().read("responsibility", destination_id)["document"]["current_holder_participant_id"]
    sender = {key: facts[key] for key in ("participant_id", "execution_id", "native_thread_id")}
    cut = service._store.read_metadata()["current_project_commit"]
    return _scope(service, sender, facts["assignment_id"], facts["assignment_revision"], facts["formal_scope"], holder, cut)


def _instant(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("correspondence chronology needs an explicit time zone")
    return timestamp


def _historical_row(service, connection, kind, identity, cut, sent):
    if cut is not None:
        row = connection.execute(
            "SELECT revision FROM mission_organization_revision WHERE mission_id=? AND record_kind=? "
            "AND record_id=? AND project_commit_no<=? ORDER BY revision DESC LIMIT 1",
            (service._mission_id, kind, identity, cut)).fetchone()
        revision = None if row is None else row["revision"]
    else:
        # Older messages retain the original Host timestamp to milliseconds. A
        # same-millisecond transition or out-of-order clock cannot choose an owner.
        revision = None
        previous = None
        following = None
        rows = connection.execute(
            "SELECT revision,created_at FROM mission_organization_revision WHERE mission_id=? "
            "AND record_kind=? AND record_id=? ORDER BY revision",
            (service._mission_id, kind, identity))
        for row in rows:
            instant = _instant(row["created_at"])
            if (previous is not None and instant < previous) or sent <= instant < sent + timedelta(milliseconds=1):
                return None
            if instant < sent:
                revision = row["revision"]
            elif following is None:
                following = row["revision"]
            previous = instant
        # Authenticate the closing edge too, when it exists. A raw timestamp
        # cannot extend a former participant or assignment's tenure.
        if following is not None and service._store.read_mission_organization_record(
                service._mission_id, kind, identity, following) is None:
            return None
    return None if revision is None else service._store.read_mission_organization_record(
        service._mission_id, kind, identity, revision)


def _at_send(service, connection, sender, retained, sent):
    cut = None
    if retained is not None:
        if not isinstance(retained, Mapping):
            return None
        cut = retained.get("project_commit")
        if type(cut) is not int or not 0 < cut <= service._store.read_metadata()["current_project_commit"]:
            return None
    participant = _historical_row(service, connection, "participant", sender["participant_id"], cut, sent)
    if participant is None:
        return None
    author = participant["document"]
    if (author["role"] not in _FORMAL_ROLES or author["status"] != "active"
            or author["execution_id"] != sender["execution_id"] or author["native_thread_id"] != sender["native_thread_id"]):
        return None
    row = _historical_row(service, connection, "assignment", author["assignment_id"], cut, sent)
    if row is None:
        return None
    assignment = row["document"]
    if (assignment["role"] != author["role"] or assignment["lifecycle"] != "active"
            or assignment["current_holder_participant_id"] != sender["participant_id"]
            or assignment["responsibility_id"] != author["responsibility_id"]):
        return None
    root = _historical_row(service, connection, "responsibility", role1_responsibility_id(service._mission_id), cut, sent)
    if root is None:
        return None
    actual = _scope(service, sender, author["assignment_id"], row["revision"], assignment["formal_scope"],
                    root["document"]["current_holder_participant_id"], cut)
    if actual is None or (retained is not None and actual != retained):
        return None
    return actual


def read_outcome(service, correspondence):
    if not isinstance(correspondence, Mapping) or not {"sender", "sent_at"} <= set(correspondence) <= {"sender", "sent_at", "scope"}:
        return None
    sender = validated_participant_binding(correspondence["sender"])
    sent = _instant(correspondence["sent_at"])
    with service._store._connection(read_only=True) as connection:
        scope = _at_send(service, connection, sender, correspondence.get("scope"), sent)
        if scope is None:
            return None
        candidate = CandidateA1Ref.from_payload(scope["candidate_ref"])
        case_ref = AdmissionEvidenceRef.from_payload(scope["case_ref"]) if scope["case_ref"] else None
        if case_ref is None:
            triage = service._store.read_candidate_a1_triage_revision(mission_id=candidate.mission_id,
                candidate_id=candidate.candidate_id, candidate_revision=candidate.revision, candidate_digest=candidate.digest_sha256)
            kind, records = "triage", (() if triage is None else (triage,))
        else:
            if case_ref.evidence_id.startswith(INTERMEDIATE_CASE_PREFIX):
                _, reviews, decision = service._store.read_intermediate_adjudication(case_ref)
            else:
                reviews, decision = service._store.read_complete_case_judgments(case_ref)
            if scope["role"] == "admission_reviewer":
                kind, records = "review", reviews
            else:
                kind, records = "decision", (() if decision is None else (decision,))
        later = []
        for record in records:
            actor = record.admitter if kind == "decision" else record.reviewer
            binding = actor.participant_binding
            if (binding is None or any(binding[key] != sender[key] for key in sender)
                    or binding["assignment_id"] != scope["assignment_id"]
                    or binding["assignment_revision"] != scope["assignment_revision"]
                    or candidate != record.candidate_ref or (case_ref is not None and record.case_ref != case_ref)):
                continue
            # The typed formal reader authenticated this exact evidence origin.
            ref = AdmissionEvidenceRef(record.evidence.evidence_id, record.evidence.revision, record.payload_digest)
            origin = connection.execute(
                "SELECT e.project_commit_no, p.created_at FROM evidence_item_revision AS e JOIN project_commit AS p "
                "ON p.commit_no=e.project_commit_no WHERE e.evidence_id=? AND e.revision=? AND e.payload_digest=?",
                (ref.evidence_id, ref.revision, ref.payload_sha256)).fetchone()
            if origin is None:
                return None
            if (_instant(origin["created_at"]) < sent + timedelta(milliseconds=1)
                    or (scope["project_commit"] is not None and origin["project_commit_no"] <= scope["project_commit"])):
                continue
            objections = ([d.exact_defect for d in record.concrete_defects] if kind == "triage"
                          else [o.exact_objection for o in record.objections])
            later.append({"kind": kind, "disposition": record.disposition, "record_handle": ref.retrieval_handle,
                          "project_commit": origin["project_commit_no"], "objections": objections})
        if not later:
            return None
        return {**later[0], "case_handle": case_ref.retrieval_handle if case_ref else None,
                "candidate_handle": f"candidate:{candidate.candidate_id}@{candidate.revision}",
                "assignment_id": scope["assignment_id"], "assignment_revision": scope["assignment_revision"],
                "addressed_holder_id": scope["addressed_holder_id"], "subsequent_records": later[1:]}
