"""Exact scientific provenance of a challenge to a closed complete-target verdict."""

import re
from collections.abc import Mapping

from . import workspace_store as ws
from .candidate_a1_triage import CandidateA1Ref
from .complete_claim_admission import admission_decision_from_evidence
from .evidence_store import EvidenceCAS
from .json_support import loads_strict_json_object


def _candidate(store, connection, ref):
    row = connection.execute("SELECT * FROM candidate_revision WHERE object_id=? AND revision=?",
                             (ref.candidate_id, ref.revision)).fetchone()
    if row is None or row["payload_digest"] != ref.digest_sha256:
        raise ws.StaleCommandError("Closed challenge requires its exact Candidate revision")
    identity = ws.TypedWorkspaceId(ws.IdentityKind.CANDIDATE, ref.candidate_id)
    ws._validate_typed_revision_row(identity, row)
    document = loads_strict_json_object(row["payload_json"])
    if ws._candidate_mission_identity(document) != ref.mission_id:
        raise ws.StaleCommandError("Closed challenge Candidate belongs to another Mission")
    origin = ws._require_historical_typed_revision_origin(
        connection, project_id=store.project_id, object_id=identity, row=row, allow_legacy_fallback=True)
    return document, origin


def read_closed_finding(store, connection, ref, as_of_project_commit=None):
    document, created = _candidate(store, connection, ref)
    if ((as_of_project_commit is not None and created > as_of_project_commit)
        or not ws._candidate_document_requires_a1(document)):
        return None
    binding = store._candidate_a1_binding_from_connection(
        connection, candidate_id=ref.candidate_id, candidate_revision=ref.revision,
        candidate_digest=ref.digest_sha256, expected_mission_id=ref.mission_id,
        require_current=False, require_open=False)
    if binding.triage_disposition == "invalidated":
        evidence_id = binding.triage_evidence_id
        digest = binding.triage_evidence_payload_digest
        actor = binding.triage_record["subject"]["reviewer"]
        thread, participant = actor["reviewer_thread_id"], actor.get("participant_binding")
        disposition = "invalidated"
    elif binding.admission_rejection is not None:
        evidence_id = binding.admission_decision_id
        digest = binding.admission_decision_digest
        evidence = ws._admission_evidence_from_connection(connection, evidence_id=evidence_id,
            subtype=ws.ADMISSION_DECISION_EVIDENCE_SUBTYPE, cas=EvidenceCAS(store.paths))
        decision = admission_decision_from_evidence(evidence)
        if decision.payload_digest != digest or decision.candidate_ref != ref or decision.disposition != "reject":
            raise ws.WorkspaceIntegrityError("Closed challenge differs from its exact Admission rejection")
        thread, participant = decision.admitter.thread_id, decision.admitter.participant_binding
        disposition = "reject"
    else:
        return None
    row = connection.execute("SELECT * FROM evidence_item_revision WHERE evidence_id=? AND revision=1",
                             (evidence_id,)).fetchone()
    if row is None or row["payload_digest"] != digest:
        raise ws.WorkspaceIntegrityError("Closed challenge lost its immutable verdict")
    origin = ws._require_historical_evidence_revision_origin(connection, row=row, project_id=store.project_id)
    if as_of_project_commit is not None and origin > as_of_project_commit:
        return None
    return {"record_ref": {"id": evidence_id, "revision": 1, "payload_sha256": digest},
            "disposition": disposition, "project_commit": origin,
            "actor": {"native_thread_id": thread, "participant_id": participant["participant_id"] if participant else None}}


def validate_answer(store, connection, record, sources):
    """Validate the exact negative decision for both ordinary and paired Evidence commits."""
    subject = record["subject"]
    marker = subject["answers_closed_finding"]
    if (record["rigor"] != "objection" or subject.get("semantic_role") != "objection"
        or not isinstance(marker, Mapping) or set(marker) != {"candidate_ref", "finding_ref", "answer_source_ordinals"}):
        raise ValueError("Closed-finding answer must identify the exact Candidate, verdict and answer scopes")
    ref = CandidateA1Ref.from_payload(marker["candidate_ref"])
    if ref.mission_id != subject.get("mission_id"):
        raise ValueError("Closed-finding answer belongs to another Mission")
    ordinals = marker["answer_source_ordinals"]
    if (not isinstance(ordinals, (list, tuple)) or not ordinals
        or any(type(index) is not int or not 0 <= index < len(sources) for index in ordinals)
        or list(ordinals) != sorted(set(ordinals))):
        raise ValueError("Closed-finding answer requires distinct exact answer source ordinals")
    closing = read_closed_finding(store, connection, ref)
    if closing is None or marker["finding_ref"] != closing["record_ref"]:
        raise ws.StaleCommandError("Closed-finding answer differs from the exact negative decision")


def _answer_authors(store, connection, mission_id, reference, prior, finding, cutoff):
    identity, revision = reference["id"], reference["revision"]
    row = connection.execute("SELECT * FROM evidence_item_revision WHERE evidence_id=? AND revision=?",
                             (identity, revision)).fetchone()
    if row is None or row["payload_digest"] != reference["digest_sha256"]:
        raise ws.WorkspaceIntegrityError("Closed challenge lost an exact supporting Evidence revision")
    if row["subtype"] != "evidence_meaning":
        return
    value = ws._successor_evidence_payload_from_connection(connection, evidence_id=identity, revision=revision)
    record = value["record"]
    subject = record["subject"]
    if subject.get("mission_id") != mission_id or subject.get("semantic_role") != "objection":
        return
    origin = ws._require_historical_evidence_revision_origin(connection, row=row, project_id=store.project_id)
    if not finding["project_commit"] < origin < cutoff:
        return
    marker = subject.get("answers_closed_finding")
    sources = value["sources"]
    if marker is not None:
        if marker["candidate_ref"] != prior.to_payload() or marker["finding_ref"] != finding["record_ref"]:
            return
        ordinals = marker["answer_source_ordinals"]
    else:
        # Older researchers preserved both exact handles in prose. Recognize
        # that actual verdict without inferring authorship from all citations.
        scope = str(record["exact_scope"]) + "\n" + subject["statement"]
        verdict = finding["record_ref"]
        handle = "evidence:" + verdict["id"] + "@" + str(verdict["revision"])
        names_exact_handle = re.search(re.escape(handle) + r"(?![0-9])", scope) is not None
        if not names_exact_handle and not (verdict["id"] in scope and verdict["payload_sha256"] in scope):
            return
        ordinals = range(len(sources))
    journal = ws._validated_commit_envelope(connection, project_id=store.project_id, commit_no=origin)
    ws._require_evidence_source_references(connection, row, journal)
    command = journal.row["command_kind"]
    if command not in ("commit_evidence_meaning_revision", "commit_scientific_context_publication"):
        raise ws.WorkspaceIntegrityError("Closed challenge Evidence has an unexpected publishing command")
    author = ws._participant_publisher_at_commit(connection, project_id=store.project_id, mission_id=mission_id,
                                                  commit_no=origin, command_kind=command)
    if author is not None:
        yield author
    for index in ordinals:
        source = ws._validated_raw_capture_payload_and_origin_from_connection(
            connection, project_id=store.project_id, capture_id=sources[index]["capture_id"])
        if source is None:
            raise ws.WorkspaceIntegrityError("Closed-finding answer lost its exact source Capture")
        captured, capture_origin = source
        body = captured["record"]
        if body["mission_id"] != mission_id or body["capture_kind"] != "output":
            continue
        provenance = body["provenance"]
        original = provenance.get("original_participant_binding")
        if provenance.get("bridge") in ("participant_interpret_material", "managed_participant_observation", "participant_shared_files"):
            original = {key: provenance[key] for key in ("participant_id", "execution_id", "native_thread_id")}
        if original is not None:
            yield ws._historical_participant_identity(connection, project_id=store.project_id, mission_id=mission_id,
                binding=original, before_commit=capture_origin)
            lineage = provenance.get("native_lineage")
            if lineage is not None and provenance.get("bridge") == "managed_participant_observation":
                yield {"native_thread_id": lineage["child_thread_id"], "participant_id": None}
        elif body.get("executive_epoch_id") is not None:
            yield ws._epoch_author_identity(connection, mission_id=mission_id, executive_epoch_id=body["executive_epoch_id"])


def closed_challenge_conflicts(store, connection, ref):
    """Traverse only exact successor links to Candidates already negatively closed when filed."""
    seen, actors, pending = set(), set(), [ref]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        document, origin = _candidate(store, connection, current)
        for edge in document.get("genealogy", ()):
            if edge["relation"] != "successor_of":
                continue
            linked = edge["candidate_ref"]
            prior = CandidateA1Ref(current.mission_id, linked["candidate_id"], linked["revision"], linked["digest_sha256"])
            finding = read_closed_finding(store, connection, prior, origin - 1)
            if finding is None:
                continue
            original, _ = _candidate(store, connection, prior)
            author = ws._candidate_author_identity(connection, original, candidate_revision=prior.revision,
                                                  candidate_digest=prior.digest_sha256)
            if author is None:
                raise ws.WorkspaceIntegrityError("Closed challenge cannot identify the original Candidate author")
            participants = [finding["actor"], *author["contributors"]]
            for reference in document.get("supporting_refs", ()):
                if reference["kind"] == "evidence":
                    participants.extend(_answer_authors(store, connection, current.mission_id, reference, prior, finding, origin))
            actors.update((actor["native_thread_id"], actor["participant_id"]) for actor in participants)
            pending.append(prior)
    return tuple({"native_thread_id": thread, "participant_id": participant} for thread, participant in actors)


def require_independent(store, connection, ref, document, thread, binding):
    if not any(edge["relation"] == "successor_of" for edge in document.get("genealogy", ())):
        return
    participant = None if binding is None else binding["participant_id"]
    if any(actor["native_thread_id"] == thread or (participant is not None and actor["participant_id"] == participant)
           for actor in closed_challenge_conflicts(store, connection, ref)):
        raise ws.StaleCommandError("An original author, rebuttal contributor or challenged judge cannot adjudicate this successor")
