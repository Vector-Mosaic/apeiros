"""Authenticated, cut-qualified reads of Mission intermediate mathematical publications."""

from __future__ import annotations

from contextlib import closing
from itertools import islice
import re

from . import workspace_store as ws
from .complete_claim_admission import (
    ADMISSION_DECISION_AUTHORIZE, ADMISSION_REVIEW_MATERIAL_OBJECTION,
    ADMISSION_REVIEW_NO_MATERIAL_OBJECTION, AdmissionEvidenceRef,
)
from .intermediate_admission import (
    IntermediateCase, IntermediateDecision, IntermediateReview, IntermediateSecondJudgmentRequest,
    PublishedClaim, intermediate_review_id, intermediate_second_judgment_request_id,
    published_claim_id, published_claim_prefix, requires_separate_decision,
)
from .owner_content_access import _index
from .owner_content_index import inventory_directory_key
from .scientific_target import for_project


def _metadata(connection):
    metadata = connection.execute(
        "SELECT project_id, root_digest_version, schema_version, current_project_commit "
        "FROM workspace_metadata WHERE singleton=1"
    ).fetchone()
    if metadata is None:
        raise ws.WorkspaceIntegrityError("Intermediate admission has no owning Store")
    return metadata


def _require_advance(journal, ref):
    advance = journal.evidence_head_advances_by_id.get(ref.evidence_id)
    if (advance is None or advance["target_revision"] != ref.revision
            or advance["target_payload_digest"] != ref.payload_sha256):
        raise ws.WorkspaceIntegrityError("Intermediate record was not selected by its creating command")


def _check_basis(connection, record, metadata, *, cas):
    # Operative custody applies even to exact historical reads. Use only
    # Evidence the Case or formal actor actually cites, including resolutions.
    refs = set(getattr(record, "source_closure", ())) | set(getattr(record, "cited_basis", ()))
    for resolution in getattr(record, "objection_resolutions", ()):
        refs.update(resolution.cited_basis)
    for ref in sorted(refs):
        if ref.kind != "evidence":
            continue
        payload = ws._require_exact_ordinary_evidence_dependency(
            connection, project_id=metadata["project_id"], root_digest_version=metadata["root_digest_version"],
            evidence_id=ref.identity, revision=ref.revision, payload_digest=ref.payload_sha256,
            label="Intermediate mathematical source", cas=cas,
        )
        if payload["record"]["subject"].get("mission_id") != record.mission_id:
            raise ws.WorkspaceIntegrityError("Intermediate mathematical source belongs to another Mission")


def _typed_record(connection, ref, record_type, *, metadata, origin, cas):
    payload = ws._require_exact_ordinary_evidence_dependency(
        connection, project_id=metadata["project_id"], root_digest_version=metadata["root_digest_version"],
        evidence_id=ref.evidence_id, revision=ref.revision, payload_digest=ref.payload_sha256,
        label="Intermediate admission Evidence", indexed_origin_commit=origin, cas=cas,
    )
    try:
        record = record_type.from_evidence(ws._evidence_from_semantic_record(payload["record"], revision=ref.revision))
    except (TypeError, ValueError, KeyError) as exc:
        raise ws.WorkspaceIntegrityError("Intermediate admission Evidence differs from its typed record") from exc
    if record.ref != ref or getattr(record, "project_id", metadata["project_id"]) != metadata["project_id"]:
        raise ws.WorkspaceIntegrityError("Intermediate admission Evidence differs from its scoped reference")
    if (isinstance(record, (IntermediateReview, IntermediateDecision, IntermediateSecondJudgmentRequest))
            and record.target_selector != for_project(metadata["project_id"]).selector):
        raise ws.WorkspaceIntegrityError("Intermediate judgment differs from the Store's scientific target")
    journal = ws._validated_commit_envelope(connection, project_id=metadata["project_id"], commit_no=origin)
    if journal is None:
        raise ws.WorkspaceIntegrityError("Intermediate record lacks its creating commit")
    command = {
        IntermediateCase: "commit_intermediate_case", IntermediateReview: "commit_intermediate_review",
        IntermediateDecision: "commit_intermediate_decision", PublishedClaim: "publish_intermediate_claim",
        IntermediateSecondJudgmentRequest: "request_intermediate_second_judgment",
    }[record_type]
    if record_type is IntermediateDecision and record.disposition == ADMISSION_DECISION_AUTHORIZE:
        command = "publish_intermediate_claim"
    if (record_type is IntermediateReview and journal.row["command_kind"] == "publish_intermediate_claim"
            and record.review_policy == "single_review" and not record.second_judgment_reason
            and record.disposition == ADMISSION_REVIEW_NO_MATERIAL_OBJECTION):
        command = "publish_intermediate_claim"
    if journal.row["command_kind"] != command:
        raise ws.WorkspaceIntegrityError("Intermediate record lacks its dedicated originating command")
    _require_advance(journal, ref)
    if record_type is PublishedClaim:
        _require_advance(journal, record.decision_ref or record.review_ref)
    _check_basis(connection, record, metadata, cas=cas)
    return record


def find_record(connection, evidence_id, record_type, *, cas, mission_id=None):
    """Read an immutable intermediate formal record by its deterministic identity."""
    if record_type not in (IntermediateCase, IntermediateReview, IntermediateDecision, IntermediateSecondJudgmentRequest):
        raise TypeError("Intermediate formal read requires an immutable record type")
    row = connection.execute(
        "SELECT payload_digest,project_commit_no FROM evidence_item_revision WHERE evidence_id=? AND revision=1",
        (evidence_id,),
    ).fetchone()
    if row is None:
        if mission_id is not None:
            inventory = _intermediate_inventory(connection, project_commit=None)
            if inventory is not None:
                with inventory[1].operation():
                    if _posting(inventory, mission_id, evidence_id, None) is not None:
                        raise ws.WorkspaceIntegrityError("Indexed intermediate formal record is physically missing")
        return None
    head = ws._validated_evidence_head_from_connection(connection, evidence_id)
    if (head is None or head["revision"] != 1 or head["payload_digest"] != row["payload_digest"]
            or type(row["project_commit_no"]) is not int or head["project_commit_no"] != row["project_commit_no"]):
        raise ws.WorkspaceIntegrityError("Intermediate formal Evidence lacks its exact immutable head")
    record = _typed_record(connection, AdmissionEvidenceRef(evidence_id, 1, row["payload_digest"]), record_type,
                           metadata=_metadata(connection), origin=row["project_commit_no"], cas=cas)
    if mission_id is not None and record.mission_id != mission_id:
        raise ws.WorkspaceIntegrityError("Intermediate formal record belongs to another Mission")
    return record


def read_record(connection, ref, record_type, *, cas):
    if type(ref) is not AdmissionEvidenceRef or ref.revision != 1:
        raise ws.StaleCommandError("Intermediate formal read requires an exact revision-one Evidence reference")
    record = find_record(connection, ref.evidence_id, record_type, cas=cas)
    if record is None or record.ref != ref:
        raise ws.StaleCommandError("Intermediate formal Evidence reference is absent or stale")
    return record


def read_case_reviews(connection, case, *, cas):
    case_ref = case.ref
    original = find_record(connection, intermediate_review_id(case_ref), IntermediateReview, cas=cas, mission_id=case.mission_id)
    if original is None:
        return ()
    if original.case_ref != case_ref or original.candidate_ref != case.candidate_ref or original.prior_review_ref is not None:
        raise ws.WorkspaceIntegrityError("Original intermediate Review differs from its Case")
    if original.disposition != ADMISSION_REVIEW_MATERIAL_OBJECTION:
        return (original,)
    successor = find_record(connection, intermediate_review_id(case_ref, original.ref), IntermediateReview,
                            cas=cas, mission_id=case.mission_id)
    if successor is None:
        return (original,)
    try:
        successor.check_prior_review(original)
    except ValueError as exc:
        raise ws.WorkspaceIntegrityError("Intermediate Review lost its objection-resolution basis") from exc
    return original, successor


def read_second_judgment_request(connection, case, *, cas):
    request = find_record(connection, intermediate_second_judgment_request_id(case.ref),
                          IntermediateSecondJudgmentRequest, cas=cas, mission_id=case.mission_id)
    if request is not None and (request.case_ref != case.ref or request.candidate_ref != case.candidate_ref):
        raise ws.WorkspaceIntegrityError("Second judgment request differs from its exact intermediate Case")
    return request


def require_admitter_assignment(connection, project_id, mission_id, request, target, *, cas):
    from .intermediate_admission import INTERMEDIATE_CASE_PREFIX
    from .mission_organization import OrganizationError

    if request["operation"] == "revise_assignment":
        previous = ws._organization_record_from_connection(connection, project_id=project_id, mission_id=mission_id,
            record_kind="assignment", record_id=request["input"]["assignment_id"])
        if previous is not None and previous["document"]["formal_scope"]["target"] == target:
            return
    if not target["identity"].startswith(INTERMEDIATE_CASE_PREFIX):
        raise OrganizationError("participant_formal_case_mismatch",
            "Select the exact intermediate Case as the admitter's formal target.")
    ref = AdmissionEvidenceRef(target["identity"], target["revision"], target["payload_sha256"])
    case = read_record(connection, ref, IntermediateCase, cas=cas)
    if case.mission_id != mission_id or case.project_id != project_id:
        raise OrganizationError("participant_formal_case_mismatch", "The intermediate Case belongs to another Mission.")
    reviews = read_case_reviews(connection, case, cas=cas)
    escalation = read_second_judgment_request(connection, case, cas=cas)
    if not requires_separate_decision(case, reviews, escalation):
        from .mission_interface import IntermediateSecondJudgmentUnneeded
        raise IntermediateSecondJudgmentUnneeded(reviews[-1].ref if reviews else None)


def _intermediate_inventory(connection, *, project_commit):
    metadata = _metadata(connection)
    cut = metadata["current_project_commit"] if project_commit is None else project_commit
    if type(cut) is not int or not 0 <= cut <= metadata["current_project_commit"]:
        raise ValueError("Intermediate publication cut is outside retained project history")
    # The writer requires schema12/root6. Earlier stores and cuts have no
    # admissible publication, including when attached to a later bootstrapped index.
    if metadata["root_digest_version"] != 6 or metadata["schema_version"] < 12:
        return None
    binding = ws._owner_content_binding_at_cut(connection, project_id=metadata["project_id"], source_project_commit=cut)
    if binding["prebootstrap_source"]:
        return None
    index = _index(connection, binding["owner_content_index"])
    historical = binding["descriptor_authentication_commit"] > cut
    return metadata, index, cut, historical


def _directory(metadata, mission_id, scope):
    return inventory_directory_key(metadata["project_id"], mission_id, scope, "root", "evidence")


def _next(index, directory, identity, ordinal):
    with closing(index.postings(directory, after=("evidence", identity, ordinal))) as postings:
        return next(postings, None)


def _posting(inventory, mission_id, evidence_id, revision):
    metadata, index, cut, historical = inventory
    key = ("evidence", evidence_id)
    if revision is None and not historical:
        posting = index.posting_at_or_before(_directory(metadata, mission_id, "current_at_cut"),
                                              (*key, (1 << 63) - 1))
        return posting if posting is not None and posting.key[:2] == key else None
    directory = _directory(metadata, mission_id, "retained_history")
    if revision is not None:
        posting = index.posting(directory, (*key, revision))
        return posting if posting is not None and posting.origin_commit <= cut else None
    # Publications always create and select one contiguous revision together.
    # Binary search that item's committed origins when the serving index is newer.
    posting = index.posting_at_or_before(directory, (*key, (1 << 63) - 1))
    if posting is None or posting.key[:2] != key:
        return None
    if posting.origin_commit > cut:
        low, high = 1, posting.key[2] - 1
        posting = None
        while low <= high:
            mid = (low + high) // 2
            probe = index.posting(directory, (*key, mid))
            if probe is None:
                raise ws.WorkspaceIntegrityError("Intermediate publication inventory contains a revision gap")
            if probe.origin_commit <= cut:
                posting, low = probe, mid + 1
            else:
                high = mid - 1
    if posting is not None:
        retired = posting.metadata.get("retired_at_commit")
        if retired is not None and retired <= cut:
            return None
    return posting


def _published_at(connection, inventory, mission_id, posting, *, cas):
    metadata, _, cut, _ = inventory
    evidence_id, revision = posting.key[1:]
    origin = posting.origin_commit
    ref = AdmissionEvidenceRef(evidence_id, revision, posting.payload_digest)
    expected = {"kind": "evidence", "identity": evidence_id, "revision": revision, "payload_sha256": ref.payload_sha256}
    if (posting.metadata.get("reference") != expected or posting.reference != f"evidence:{evidence_id}@{revision}"
            or origin > cut or posting.source_origin_commit not in (None, origin)
            or posting.metadata.get("selected_at_commit") != origin):
        raise ws.WorkspaceIntegrityError("Intermediate publication differs from its indexed origin or selection")
    claim = _typed_record(connection, ref, PublishedClaim, metadata=metadata, origin=origin, cas=cas)
    if claim.mission_id != mission_id:
        raise ws.WorkspaceIntegrityError("Intermediate publication belongs to another Mission")
    case = read_record(connection, claim.case_ref, IntermediateCase, cas=cas)
    review = read_record(connection, claim.review_ref, IntermediateReview, cas=cas)
    if review.prior_review_ref is not None:
        prior = read_record(connection, review.prior_review_ref, IntermediateReview, cas=cas)
        review.check_prior_review(prior)
        if claim.decision_ref is None and requires_separate_decision(case, (prior, review)):
            raise ws.WorkspaceIntegrityError("Corrected Review requires a separately authorized publication")
    decision = (read_record(connection, claim.decision_ref, IntermediateDecision, cas=cas)
                if claim.decision_ref is not None else None)
    if PublishedClaim.from_authorization(case, review, decision) != claim:
        raise ws.WorkspaceIntegrityError("Intermediate publication differs from its authorized mathematical content")
    return claim, origin


def read_publication_with_origin(connection, *, mission_id, claim_id, revision=None, project_commit=None, cas):
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("Published intermediate revision must be positive")
    evidence_id = published_claim_id(mission_id, claim_id)
    inventory = _intermediate_inventory(connection, project_commit=project_commit)
    if inventory is None:
        return None
    with inventory[1].operation():
        posting = _posting(inventory, mission_id, evidence_id, revision)
        return None if posting is None else _published_at(connection, inventory, mission_id, posting, cas=cas)


def read_publication(connection, *, mission_id, claim_id, revision=None, project_commit=None, cas):
    row = read_publication_with_origin(connection, mission_id=mission_id, claim_id=claim_id, revision=revision,
                                       project_commit=project_commit, cas=cas)
    return None if row is None else row[0]


def may_have_publications(connection, mission_id, *, project_commit):
    """Exclude an empty Mission namespace without accessing anyone's source content.

    When a newer index serves a historical cut, a future publication may
    cause a positive hint. Only the cut-qualified exact read supplies a fact.
    """
    prefix = published_claim_prefix(mission_id)
    inventory = _intermediate_inventory(connection, project_commit=project_commit)
    if inventory is None:
        return False
    metadata, index, _, historical = inventory
    directory = _directory(metadata, mission_id, "retained_history" if historical else "current_at_cut")
    with index.operation():
        # All physical IDs have an ASCII claim suffix. One inclusive upper
        # bound finds the last matching descriptor without fetching a page.
        posting = index.posting_at_or_before(directory, ("evidence", prefix + "~", 0))
    return posting is not None and posting.key[1].startswith(prefix)


def _publication_position(connection, metadata, prefix, cut, after):
    if after is None:
        return prefix
    if not isinstance(after, str) or re.fullmatch(rf"{cut}\.([1-9][0-9]{{0,18}})", after) is None:
        raise ValueError("Intermediate publication continuation differs from its cut")
    origin = int(after.partition(".")[2])
    if origin > metadata["current_project_commit"]:
        raise ValueError("Intermediate publication continuation is outside retained history")
    journal = ws._validated_commit_envelope(connection, project_id=metadata["project_id"], commit_no=origin)
    if journal is None or journal.row["command_kind"] != "publish_intermediate_claim":
        raise ValueError("Intermediate publication continuation lacks its originating publication")
    matching = [identity for identity in journal.evidence_head_advances_by_id if identity.startswith(prefix)]
    if len(matching) != 1:
        raise ValueError("Intermediate publication continuation differs from its Mission")
    return matching[0]


def _list_accessible_claim(connection, inventory, mission_id, posting, claims, *, cas):
    try:
        claim, _ = _published_at(connection, inventory, mission_id, posting, cas=cas)
    except ws.StaleCommandError as exc:
        if not isinstance(exc.__cause__, ws._OrdinarySecurityDispositionError):
            raise
    else:
        claims.append(claim)


def list_publications(connection, mission_id, *, project_commit, after=None, limit=25, cas):
    prefix = published_claim_prefix(mission_id)
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Intermediate publication page size must be 1..1000")
    inventory = _intermediate_inventory(connection, project_commit=project_commit)
    if inventory is None:
        if after is not None:
            raise ValueError("Intermediate publication continuation requires an indexed source cut")
        return (), None
    metadata, index, cut, historical = inventory
    directory = _directory(metadata, mission_id, "retained_history" if historical else "current_at_cut")
    cursor = _publication_position(connection, metadata, prefix, cut, after)
    # The host signs continuations. The journal origin lets the next page
    # resume without disclosing the identity of a skipped protected claim.
    continuation = None
    claims = []
    with index.operation():
        if not historical:
            # Current inventory has one posting per item. Stream it once, so
            # a native page is fetched only once irrespective of result count.
            with closing(index.postings(directory, after=("evidence", cursor, (1 << 63) - 1))) as postings:
                for scanned, posting in enumerate(islice(postings, limit + 1)):
                    if not posting.key[1].startswith(prefix):
                        break
                    if scanned == limit:
                        return tuple(claims), continuation
                    _list_accessible_claim(connection, inventory, mission_id, posting, claims, cas=cas)
                    continuation = f"{cut}.{posting.origin_commit}"
            return tuple(claims), None
        for _ in range(limit):
            posting = _next(index, directory, cursor, (1 << 63) - 1)
            if posting is None or not posting.key[1].startswith(prefix):
                return tuple(claims), None
            cursor = posting.key[1]
            continuation = f"{cut}.{posting.origin_commit}"
            posting = _posting(inventory, mission_id, cursor, None)
            if posting is not None:
                _list_accessible_claim(connection, inventory, mission_id, posting, claims, cas=cas)
        following = _next(index, directory, cursor, (1 << 63) - 1)
    return tuple(claims), continuation if following is not None and following.key[1].startswith(prefix) else None
