"""Private scientific provenance of a participant's exact A1 operation."""

from .candidate_a1_triage import CandidateA1Ref, CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX
from .candidate_revision import candidate_requires_a1, read_candidate_revision
from .complete_claim_admission import (
    ADMISSION_DECISION_EVIDENCE_ID_PREFIX, ADMISSION_REVIEW_EVIDENCE_ID_PREFIX, AdmissionEvidenceRef,
)
from .research_model import deep_thaw
from .workspace_store import (IdentityKind, TypedWorkspaceId, WorkspaceIntegrityError,
                              _require_historical_typed_revision_origin, _validated_commit_envelope,
                              loads_strict_json_object)


def _record(store, mission_id, ref):
    identity, revision, digest = ref["identity"], ref["revision"], ref.get("payload_sha256")
    if ref["kind"] == "candidate":
        candidate = read_candidate_revision(store, mission_id=mission_id, candidate_id=identity, revision=revision)
        if candidate.payload_digest != digest:
            raise WorkspaceIntegrityError("Candidate receipt differs from its immutable revision")
        if candidate_requires_a1(candidate.record.document):
            return "candidate", CandidateA1Ref(mission_id, identity, revision, digest), None
    if ref["kind"] != "evidence":
        return None
    if identity.startswith(CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX):
        with store._connection(read_only=True) as connection:
            row = connection.execute("SELECT subject_json FROM evidence_item_revision WHERE evidence_id=? "
                                     "AND revision=? AND payload_digest=?", (identity, revision, digest)).fetchone()
        if row is None:
            raise WorkspaceIntegrityError("Missing immutable triage receipt")
        candidate = CandidateA1Ref.from_payload(loads_strict_json_object(row["subject_json"])["candidate_ref"])
        triage = store.read_candidate_a1_triage_revision(mission_id=mission_id, candidate_id=candidate.candidate_id,
            candidate_revision=candidate.revision, candidate_digest=candidate.digest_sha256)
        if (triage is None or candidate != triage.candidate_ref or triage.evidence.evidence_id != identity
                or triage.evidence.revision != revision or triage.payload_digest != digest):
            raise WorkspaceIntegrityError("Triage submission differs from its exact Candidate")
        return "triage", candidate, triage.reviewer.participant_binding
    if identity.startswith(ADMISSION_REVIEW_EVIDENCE_ID_PREFIX):
        record = store.read_complete_claim_admission_review(AdmissionEvidenceRef(identity, revision, digest))
        return "review", record.candidate_ref, record.reviewer.participant_binding
    if identity.startswith(ADMISSION_DECISION_EVIDENCE_ID_PREFIX):
        record = store.read_complete_claim_admission_decision(AdmissionEvidenceRef(identity, revision, digest))
        return "decision", record.candidate_ref, record.admitter.participant_binding
    return None


def _publication(connection, store, mission_id, row):
    """Recover an exact write and its participant operation, including older pre-receipt writes."""
    commit = _require_historical_typed_revision_origin(connection, project_id=store.project_id,
        object_id=TypedWorkspaceId(IdentityKind.CANDIDATE, row["object_id"]), row=row)
    journal = _validated_commit_envelope(connection, project_id=store.project_id, commit_no=commit)
    if journal is None or journal.row["command_kind"] != "commit_candidate_revision":
        raise WorkspaceIntegrityError("Candidate lost its exact publication")
    result = connection.execute("SELECT result_json FROM command_result WHERE command_id=?",
                                (journal.row["command_id"],)).fetchone()
    if result is None:
        raise WorkspaceIntegrityError("Candidate publication lost its receipt")
    receipt = loads_strict_json_object(result["result_json"])["result"].get("participant_operation")
    if receipt is None:
        return None, None
    if receipt["mission_id"] != mission_id:
        raise WorkspaceIntegrityError("Candidate publisher belongs to another Mission")
    return receipt.get("binding"), receipt.get("operation_id")


def _authorship(store, candidate):
    identity = store.read_candidate_author_identity(candidate)
    author = {key: identity[key] for key in ("participant_id", "execution_id", "native_thread_id")}
    with store._connection(read_only=True) as connection:
        rows = connection.execute("SELECT * FROM candidate_revision WHERE object_id=? AND revision<=? "
                                  "ORDER BY revision DESC", (candidate.candidate_id, candidate.revision))
        current = rows.fetchone()
        if current is None or current["payload_digest"] != candidate.digest_sha256:
            raise WorkspaceIntegrityError("Candidate authorship differs from its source selection")
        publisher, operation = _publication(connection, store, candidate.mission_id, current)
        if publisher is not None and publisher not in identity["contributors"]:
            raise WorkspaceIntegrityError("Publication receipt is outside the authenticated contributors")
        if publisher == author:
            return author, publisher, operation
        # Authorship can remain inherited across revisions. Only an actual
        # matching publisher of the same immutable provenance supplies a turn locator.
        provenance = loads_strict_json_object(current["payload_json"]).get("provenance")
        original = None
        for prior in rows:
            if loads_strict_json_object(prior["payload_json"]).get("provenance") != provenance:
                break
            actor, source = _publication(connection, store, candidate.mission_id, prior)
            if actor == author and source:
                original = source
        return author, publisher, original


def read_a1_visible_source(store, mission_id, operation_id):
    result = {"mission_id": mission_id, "operation_id": operation_id, "sources": []}
    # The original-operation reader opens its own snapshot. The second read
    # follows only immutable revision/digest selections issued by that receipt.
    original = store.read_mission_participant_operation(mission_id=mission_id, operation_id=operation_id,
                                                        binding=None, host_action=True)
    if original.get("state") != "effects_recorded":
        return result
    with store.direct_recovery_read_scope():
        submitter = original["original_binding"]
        for effect in original["effects"]:
            for ref in effect["participant_operation"]["owner_references"]:
                selection = _record(store, mission_id, ref)
                if selection is None:
                    continue
                stage, candidate, actor = selection
                if candidate.mission_id != mission_id:
                    raise WorkspaceIntegrityError("A1 source belongs to another Mission")
                author, publisher, author_operation = _authorship(store, candidate)
                actor = publisher if stage == "candidate" else actor
                if actor is None or any(actor.get(key) != value for key, value in submitter.items()):
                    raise WorkspaceIntegrityError("A1 submitter differs from its exact scientific receipt")
                with store._connection(read_only=True) as connection:
                    journal = _validated_commit_envelope(connection, project_id=store.project_id,
                                                         commit_no=effect["project_commit"])
                    if journal is None or journal.row["command_id"] != effect["command_id"]:
                        raise WorkspaceIntegrityError("Scientific record lost its committing envelope")
                    recorded_at = journal.row["created_at"]
                source = {"project_commit": effect["project_commit"], "recorded_at": recorded_at, "stage": stage, "candidate_ref": {"candidate_id": candidate.candidate_id,
                    "revision": candidate.revision, "payload_sha256": candidate.digest_sha256},
                    "scientific_ref": {key: ref[key] for key in ("identity", "revision", "payload_sha256")},
                    "submitter": deep_thaw(submitter), "author": author, "publisher": publisher,
                    "author_operation_id": author_operation}
                if source not in result["sources"]:
                    result["sources"].append(source)
    return result
