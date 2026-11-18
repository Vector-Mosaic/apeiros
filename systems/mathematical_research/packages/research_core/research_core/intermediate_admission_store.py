"""Prepare intermediate admissions for the Store's existing atomic revision command."""
from __future__ import annotations

from typing import Any, Mapping

from . import workspace_store as ws
from .complete_claim_admission import ADMISSION_DECISION_AUTHORIZE
from .intermediate_admission import (
    IntermediateCase, IntermediateDecision, IntermediateReview, PublishedClaim, intermediate_from_evidence,
)
from .participant_authority import validated_participant_binding
from .research_model import deep_thaw


def publication_from_payload(payload: Mapping[str, Any]) -> PublishedClaim:
    """Decode an entire typed publication, including its physical Evidence revision."""
    if not isinstance(payload, Mapping) or type(payload.get("revision")) is not int:
        raise ValueError("an intermediate publication needs its exact Evidence revision")
    document = dict(payload)
    revision = document.pop("revision")
    return PublishedClaim.from_evidence(ws._evidence_from_semantic_record(document, revision=revision))


def _command_for(record) -> str:
    if type(record) is IntermediateCase:
        return "commit_intermediate_case"
    if type(record) is IntermediateReview:
        return "commit_intermediate_review"
    if type(record) is IntermediateDecision:
        if record.disposition == ADMISSION_DECISION_AUTHORIZE:
            return "publish_intermediate_claim"
        return "commit_intermediate_decision"
    raise TypeError("an intermediate command requires an exact Case, Review or Decision")


def _submission_rows(record, source) -> tuple[Mapping[str, Any], ...]:
    if type(record) is IntermediateCase:
        if source is not None:
            raise ValueError("an intermediate Case derives from its frozen Candidate")
        return ()
    if (not isinstance(source, Mapping) or set(source) != {"capture_id", "artifact_ordinal", "exact_scope"}
        or not isinstance(source["capture_id"], str) or not source["capture_id"].strip()
        or type(source["artifact_ordinal"]) is not int or source["artifact_ordinal"] != 0
        or not isinstance(source["exact_scope"], Mapping)):
        raise ValueError("an intermediate submission requires its exact retained Capture artifact")
    scope = source["exact_scope"]
    grant_cut = scope.get("grant_project_commit_cut")
    if type(grant_cut) is not int or grant_cut < 0:
        raise ValueError("an intermediate submission requires its original formal grant cut")
    reviewing = type(record) is IntermediateReview
    actor = record.reviewer if reviewing else record.admitter
    expected = {
        "kind": "intermediate_admission_review_submission" if reviewing else "intermediate_admission_decision_submission",
        "candidate_id": record.candidate_ref.candidate_id, "candidate_revision": record.candidate_ref.revision,
        "candidate_digest": record.candidate_ref.digest_sha256,
        "case_id": record.case_ref.evidence_id, "case_digest": record.case_ref.payload_sha256,
        "grant_id": actor.grant_id, "grant_project_commit_cut": grant_cut,
    }
    if not reviewing:
        expected.update(review_id=record.review_ref.evidence_id, review_digest=record.review_ref.payload_sha256)
    if ws.canonical_payload(scope).sha256 != ws.canonical_payload(expected).sha256:
        raise ValueError("intermediate submission Capture scope differs from the frozen formal record")
    return ({"source_ordinal": 0, **source},)


def _projection(record, source, published):
    sources = _submission_rows(record, source)
    primary = record.evidence
    semantic, rows, advance = ws._evidence_revision_projection(primary, primary.subject, sources, (), None, None)
    advances = (advance,)
    if _command_for(record) != "publish_intermediate_claim":
        if published is not None:
            raise ValueError("an intermediate claim publication requires a positive Decision")
        return semantic, rows, advances
    if type(published) is not PublishedClaim or published.decision_ref != record.ref:
        raise ValueError("positive Decision requires its exact corresponding publication")
    prior = published.expected_head
    previous_revision = prior.revision if prior is not None and prior.revision > 0 else None
    previous_digest = prior.payload_sha256 if previous_revision is not None else None
    publication = published.evidence
    _, publication_rows, publication_advance = ws._evidence_revision_projection(
        publication, publication.subject, (), (), previous_revision, previous_digest)
    return ({**semantic, "publication": publication.to_payload()},
            (*rows, *publication_rows), (*advances, publication_advance))


def _projection_from_source(source):
    """Independently reconstruct the physical effect from the exact typed input."""
    semantic = source.semantic_payload
    primary = intermediate_from_evidence(ws._evidence_from_semantic_record(semantic.get("record"), revision=1))
    if (source.command_kind != _command_for(primary) or source.target_head_key != "evidence:" + primary.evidence_id
        or source.expected_target_revision is not None or source.dependency_heads):
        raise ValueError("intermediate command differs from its exact formal record")
    captures = semantic.get("sources")
    if not isinstance(captures, (list, tuple)) or len(captures) > 1:
        raise ValueError("intermediate command has an invalid Capture inventory")
    submission = None
    if captures:
        if not isinstance(captures[0], Mapping):
            raise ValueError("intermediate command has a malformed Capture")
        submission = dict(captures[0])
        submission.pop("source_ordinal", None)
    published = publication_from_payload(semantic["publication"]) if "publication" in semantic else None
    expected, rows, advances = _projection(primary, submission, published)
    if (ws.canonical_payload(semantic).sha256 != ws.canonical_payload(expected).sha256
        or source.projection_digest != ws._successor_projection_digest((), rows, advances)):
        raise ValueError("intermediate command rows or head preconditions differ from their scientific owners")
    return rows, advances


def validate_intermediate_projection(source) -> None:
    _projection_from_source(source)


def validate_intermediate_actor(source, actor: str) -> None:
    binding = validated_participant_binding(source.participant_authority["binding"])
    if actor != "mission-participant:" + binding["participant_id"] + ":" + binding["execution_id"]:
        raise ValueError("intermediate command actor differs from its participant execution")


def commit_intermediate(store, expected_type, record, source, participant_authority, lease, actor,
                        command_id, expected_canonical_authority_digest, baseline_snapshot):
    if type(record) is not expected_type:
        raise TypeError("intermediate Admission requires the exact record for this command")
    record.verify_prepared()
    command = _command_for(record)
    published = None
    if command == "publish_intermediate_claim":
        with store.direct_recovery_read_scope():
            case = store.read_intermediate_case(record.case_ref)
            review = store.read_intermediate_review(record.review_ref)
        published = PublishedClaim.from_authorization(case, review, record)
    semantic, rows, advances = _projection(record, source, published)
    return store._apply_successor_storage_command(
        family=ws.RevisionCommandFamily.EVIDENCE, command_kind=command, command_id=command_id,
        lease=lease, actor=actor, executive_epoch_id=None, participant_authority=participant_authority,
        baseline_snapshot=baseline_snapshot, expected_canonical_authority_digest=expected_canonical_authority_digest,
        request={"evidence_id": record.evidence_id, "semantic_payload_digest": ws.canonical_payload(semantic).sha256},
        semantic_payload=semantic, auxiliary_writes=rows, evidence_head_advances=advances,
        target_head_key="evidence:" + record.evidence_id)


def verify_intermediate_replay(store, connection, source, project_commit: int) -> None:
    """Acknowledge only the exact original durable transition, independently of today's heads."""
    from .intermediate_admission_authority import validate_intermediate_inputs

    journal = ws._validated_commit_envelope(connection, project_id=store.project_id, commit_no=project_commit)
    rows, advances = _projection_from_source(source)
    if (journal is None or journal.row["command_kind"] != source.command_kind or journal.changed_heads
        or len(journal.auxiliary_writes) != len(rows) or len(journal.evidence_head_advances) != len(advances)):
        raise ws.WorkspaceIntegrityError("intermediate replay differs from its original atomic transition")
    for index, advance in enumerate(advances):
        recorded = journal.evidence_head_advances_by_id.get(advance.evidence_id)
        if (recorded is None or recorded["target_revision"] != advance.target_revision
            or recorded["target_payload_digest"] != advance.target_payload_digest
            or recorded["expected_revision"] != advance.expected_revision
            or recorded["expected_payload_digest"] != advance.expected_payload_digest):
            raise ws.WorkspaceIntegrityError("intermediate replay differs from its committed head change")
        row = connection.execute(
            "SELECT * FROM evidence_item_revision WHERE evidence_id=? AND revision=?",
            (advance.evidence_id, advance.target_revision)).fetchone()
        if row is None or row["project_commit_no"] != project_commit:
            raise ws.WorkspaceIntegrityError("intermediate replay lost its exact retained Evidence revision")
        retained = ws._validated_evidence_payload_from_row(
            connection, row, journal=journal, auxiliary_specs=ws._ROOT6_AUXILIARY_SPECS)
        ws._require_evidence_source_references(connection, row, journal, auxiliary_specs=ws._ROOT6_AUXILIARY_SPECS)
        expected = (source.semantic_payload["publication"] if index else
                    {**source.semantic_payload["record"], "revision": advance.target_revision})
        if ws.canonical_payload(expected).sha256 != ws.canonical_payload(retained).sha256:
            raise ws.WorkspaceIntegrityError("intermediate replay Evidence differs from its exact request")
        sources = ws._successor_evidence_payload_from_connection(
            connection, evidence_id=advance.evidence_id, revision=advance.target_revision)["sources"]
        if sources != deep_thaw(source.semantic_payload["sources"] if index == 0 else ()):
            raise ws.WorkspaceIntegrityError("intermediate replay lost its original Capture citation")
    validate_intermediate_inputs(store, connection, source, rows, cas=ws.EvidenceCAS(store.paths), replay=True)
