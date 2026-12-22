"""Commit-time authority for live publication of intermediate mathematical claims."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .candidate_revision import candidate_requires_a1
from .complete_claim_admission import (
    ADMISSION_DECISION_AUTHORIZE, ADMISSION_REVIEW_NO_MATERIAL_OBJECTION,
    AdmissionEvidenceRef, AdmissionMaterialObjection, AdmissionOwnerRevisionRef,
    parse_objection_resolutions,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import deep_thaw
from .scientific_target import RH, for_project


def _pin(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        value = value.to_payload()
    return {key: value[key] for key in ("family", "identity", "revision", "payload_sha256")}


def premise_conflicts(
    dependencies: Iterable[Any], *, lookup: Callable[..., Mapping[str, Any] | None],
    subject_identity: str | None = None,
) -> tuple[dict[str, Any], ...]:
    """Report the first stale, missing or circular boundaries on each relied path.

    The caller owns the snapshot. A correction of a premise changes applicability,
    without making any mathematical assertion about the dependent statement.
    Inspect each current item's own pinned premises once; mark only nodes on the
    active DFS path as cyclic, so a shared lemma in a diamond stays usable.
    """
    pending = [(False, _pin(dep), subject_identity) for dep in reversed(tuple(dependencies))]
    visited: set[tuple[str, str]] = set()
    active = {("claims", subject_identity)} if subject_identity is not None else set()
    current: dict[tuple[str, str], Mapping[str, Any] | None] = {}
    conflicts: list[dict[str, Any]] = []
    while pending:
        leaving, expected, via = pending.pop()
        key = (expected["family"], expected["identity"])
        if leaving:
            active.remove(key)
            visited.add(key)
            continue
        if key not in current:
            current[key] = lookup(*key)
        item = current[key]
        actual = None if item is None else _pin(item)
        if actual != expected or key in active:
            reason = "missing" if item is None else ("stale" if actual != expected else "circular")
            conflicts.append({"reason": reason, "expected": expected, "current": actual, "via": via})
            continue
        if key not in visited:
            active.add(key)
            pending.append((True, expected, via))
            for dep in reversed(tuple(item["dependencies"])):
                pending.append((False, _pin(dep), expected["identity"]))
    return tuple(conflicts)


def validate_intermediate_formal_actor(
    state: Any, authority: Mapping[str, Any], command: str, record: Any,
) -> None:
    from .intermediate_admission import IntermediateReview
    from .participant_formal import validate_formal_commit

    formal_command = command
    if command == "commit_intermediate_case" and record.opened_by != authority["binding"]:
        raise ValueError("Intermediate Case opener differs from actual Role1")
    if command == "request_intermediate_second_judgment":
        if record.requested_by != authority["binding"]:
            raise ValueError("Second judgment requester differs from actual Role1")
        formal_command = "commit_intermediate_case"
    if command == "publish_intermediate_claim":
        formal_command = "commit_intermediate_review" if isinstance(record, IntermediateReview) else "commit_intermediate_decision"
    validate_formal_commit(state, authority, formal_command, record)


def _lookup_for_commit(connection, *, mission_id, cas, snapshot, baseline_digest):
    from . import workspace_store as ws
    from .canonical_items import seed_claim_index, seed_item
    from .intermediate_admission_store_read import read_publication

    metadata = connection.execute(
        "SELECT project_id,canonical_authority_json,canonical_authority_digest FROM workspace_metadata WHERE singleton=1"
    ).fetchone()
    if metadata is None or snapshot is None:
        raise ws.StaleCommandError("Intermediate publication requires its bound mathematical release")
    verified = ws.canonical_payload(ws._verified_live_canonical_authority(snapshot, project_id=metadata["project_id"]))
    if (verified.text != metadata["canonical_authority_json"] or verified.sha256 != baseline_digest
            or verified.sha256 != metadata["canonical_authority_digest"]):
        raise ws.StaleCommandError("Intermediate publication requires the bound release's authenticated mathematics")
    seed = seed_claim_index(snapshot)

    def lookup(family, identity, revision=None):
        if family != "claims":
            raise ws.WorkspaceIntegrityError("Unknown intermediate mathematical source family")
        item = None if revision == 0 else read_publication(
            connection, mission_id=mission_id, claim_id=identity, revision=revision, cas=cas)
        if item is not None:
            return {**_pin(item.claim_ref), "dependencies": item.dependencies}
        if revision is not None and revision != 0:
            return None
        return seed_item(snapshot, family=family, identity=identity, index=seed)
    return lookup


def _authenticate_candidate(connection, case, *, cas, require_current):
    from . import workspace_store as ws
    from .intermediate_admission import candidate_claim
    ref = case.candidate_ref
    row = connection.execute(
        "SELECT payload_json,payload_digest FROM candidate_revision WHERE object_id=? AND revision=?",
        (ref.candidate_id, ref.revision),
    ).fetchone()
    if row is None or row["payload_digest"] != ref.digest_sha256:
        raise ws.StaleCommandError("Intermediate Case requires its exact Candidate bytes")
    if require_current:
        head = ws._typed_head_from_connection(connection, ws.TypedWorkspaceId(ws.IdentityKind.CANDIDATE, ref.candidate_id))
        if head is None or head["revision"] != ref.revision or head["payload_digest"] != ref.digest_sha256:
            raise ws.StaleCommandError("Intermediate Case cannot open against a superseded Candidate")
    document = loads_strict_json_object(row["payload_json"])
    if document["mission_id"] != ref.mission_id or candidate_requires_a1(document):
        raise ws.StaleCommandError("Complete-target or cross-Mission Candidate cannot enter intermediate Admission")
    if candidate_claim(document) != case.claim:
        raise ws.StaleCommandError("Intermediate Case changes the Candidate's proposition or qualifications")
    author = ws._candidate_author_identity(
        connection, document, candidate_revision=ref.revision, candidate_digest=ref.digest_sha256)
    if author is None:
        raise ws.StaleCommandError("Intermediate Admission needs established Candidate authorship")
    contributors = {(a["participant_id"], a["native_thread_id"]) for a in author["contributors"]}
    if contributors != {(a["participant_id"], a["native_thread_id"]) for a in case.contributors}:
        raise ws.StaleCommandError("Intermediate Case omits or alters a Candidate contributor")
    closure = ws._candidate_admission_source_closure_from_connection(
        connection, mission_id=ref.mission_id, candidate_ref=ref, cas=cas)
    if tuple(sorted(closure)) != tuple(sorted(case.source_closure)):
        raise ws.StaleCommandError("Intermediate Case differs from the exact Candidate-authored basis")


def _prohibit_conflict(actor, contributors):
    from . import workspace_store as ws
    for contributor in contributors:
        if (contributor["native_thread_id"] == actor.thread_id
                or contributor.get("participant_id") == actor.participant_binding["participant_id"]):
            raise ws.StaleCommandError("Intermediate Admission requires distinct authors, proposer, reviewer and admitter")


def _publication_pins(connection, mission_id, references, cas):
    from . import workspace_store as ws
    from .intermediate_admission import is_published_claim_id, published_claim_prefix
    from .intermediate_admission_store_read import read_publication

    pins = set()
    for reference in references:
        if reference.kind == "evidence" and is_published_claim_id(reference.identity):
            prefix = published_claim_prefix(mission_id)
            if not reference.identity.startswith(prefix):
                raise ws.StaleCommandError("Intermediate publication reference belongs to another Mission")
            publication = read_publication(connection, mission_id=mission_id, claim_id=reference.identity[len(prefix):],
                                           revision=reference.revision, cas=cas)
            if publication is None or publication.ref != AdmissionEvidenceRef(
                    reference.identity, reference.revision, reference.payload_sha256):
                raise ws.StaleCommandError("Intermediate publication differs from its exact cited revision")
            pins.add(publication.claim_ref)
    return pins


def _require_applicability(dependencies, lookup, *, subject_identity=None):
    from .workspace_store import StaleCommandError

    conflicts = premise_conflicts(dependencies, lookup=lookup, subject_identity=subject_identity)
    if conflicts:
        raise StaleCommandError(f"Intermediate mathematical premise needs reassessment: {conflicts[0]}")


def assert_publication_premises_current(
    connection, *, mission_id, evidence_refs, cas, canonical_snapshot=None, source_release_root=None,
):
    """Require exact published premises used for an affirmative downstream effect."""
    from pathlib import Path
    from . import workspace_store as ws
    from .canonical_snapshot import load_canonical_snapshot

    pins = _publication_pins(connection, mission_id, evidence_refs, cas)
    if not pins:
        return
    metadata = connection.execute(
        "SELECT project_id,canonical_authority_json,canonical_authority_digest FROM workspace_metadata WHERE singleton=1"
    ).fetchone()
    if metadata is None:
        raise ws.WorkspaceIntegrityError("Publication premises have no Workspace authority")
    if canonical_snapshot is None:
        authority = ws._validated_current_canonical_authority_json(
            metadata["canonical_authority_json"], expected_project_id=metadata["project_id"])
        release = Path(__file__).resolve().parents[5] if source_release_root is None else Path(source_release_root)
        loaded = load_canonical_snapshot(release, project_id=metadata["project_id"], source_commit=authority["source_commit"])
        if not loaded.ok or loaded.value is None:
            raise ws.WorkspaceIntegrityError("Bound mathematical release is unavailable for premise checking")
        canonical_snapshot = loaded.value
    lookup = _lookup_for_commit(connection, mission_id=mission_id, cas=cas, snapshot=canonical_snapshot,
                                baseline_digest=metadata["canonical_authority_digest"])
    _require_applicability(pins, lookup)


def _organization_at_cut(connection, case, cut):
    from . import workspace_store as ws
    from .mission_organization import OrganizationState

    class Records(ws._OrganizationRecords):
        def __getitem__(self, key):
            if key not in self.cache:
                kind, identity = key
                row = connection.execute(
                    "SELECT revision FROM mission_organization_revision WHERE mission_id=? AND record_kind=? "
                    "AND record_id=? AND project_commit_no<=? ORDER BY revision DESC LIMIT 1",
                    (case.mission_id, kind, identity, cut)).fetchone()
                self.cache[key] = None if row is None else ws._organization_record_from_connection(
                    connection, project_id=case.project_id, mission_id=case.mission_id,
                    record_kind=kind, record_id=identity, revision=row[0])
            if self.cache[key] is None:
                raise KeyError(key)
            return self.cache[key]

    return OrganizationState(case.mission_id, Records(connection, case.project_id, case.mission_id))


def _authenticate_grant(connection, *, case, record, actor, source, cut, capture_origin, cas):
    from . import workspace_store as ws
    from .intermediate_admission import IntermediateReview
    from .participant_formal import build_personal_grant

    if type(cut) is not int or not 0 <= cut < capture_origin:
        raise ws.StaleCommandError("Intermediate submission grant has an invalid project cut")
    state = _organization_at_cut(connection, case, cut)
    try:
        validate_intermediate_formal_actor(state, source.participant_authority, source.command_kind, record)
        assignment = state.read("assignment", actor.assignment_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise ws.StaleCommandError("Intermediate submission had no effective personal grant at the specified cut") from exc
    ref = case.candidate_ref
    prior = record.prior_review_ref if isinstance(record, IntermediateReview) else record.review_ref
    for ref_at_cut in (case.ref, prior):
        if ref_at_cut is None:
            continue
        origin = connection.execute("SELECT project_commit_no FROM evidence_item_revision "
            "WHERE evidence_id=? AND revision=? AND payload_digest=?", (ref_at_cut.evidence_id, ref_at_cut.revision,
                                                                        ref_at_cut.payload_sha256)).fetchone()
        if origin is None or origin[0] > cut:
            raise ws.StaleCommandError("Intermediate grant cut predates its Case or assigned Review")
    context = {"id": actor.context_id, "revision": actor.context_revision,
               "payload_sha256": actor.context_digest_sha256}
    ws._require_review_cited_owner_from_connection(
        connection, reference=AdmissionOwnerRevisionRef("context", actor.context_id.partition(":")[2],
            actor.context_revision, actor.context_digest_sha256), mission_id=case.mission_id, cas=cas)
    # Match the same exact, personal material hashed at grant issuance. Merely
    # echoing a nonce-like actor.grant_id in the captured submission proves less.
    grant = build_personal_grant(
        project_id=case.project_id, mission_id=case.mission_id, role=assignment["document"]["formal_scope"]["role"],
        participant_binding=actor.participant_binding, assignment=assignment, context=context,
        candidate_ref={"candidate_id": ref.candidate_id, "revision": ref.revision, "payload_sha256": ref.digest_sha256},
        case_ref=case.ref.to_payload(), review_ref=None if prior is None else prior.to_payload(),
        source_closure=tuple(item.to_payload() for item in case.source_closure), project_commit_cut=cut)
    if grant["grant_id"] != actor.grant_id or grant["grant_digest_sha256"] != actor.grant_digest_sha256:
        raise ws.StaleCommandError("Intermediate submission differs from its exact personal grant")


def _authenticate_submission(connection, source, prepared_auxiliary, *, case, record, actor, cas):
    from . import workspace_store as ws
    from .intermediate_admission import IntermediateReview, IntermediateDecision
    from .mission_operation_contract import validate_admission_review_request, validate_admission_decision_request

    ws._admission_capture_matches_actor(connection, source_rows=prepared_auxiliary,
                                        mission_id=case.mission_id, actor=actor, cas=cas)
    row, = (item for item in prepared_auxiliary if item.table is ws.AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE)
    captured, capture_origin = ws._validated_raw_capture_payload_and_origin_from_connection(
        connection, project_id=case.project_id, capture_id=row.values["capture_id"])
    if captured["record"]["provenance"].get("native_lineage") is not None:
        raise ws.StaleCommandError("An organic child's output cannot submit the holder's intermediate adjudication")
    scope = source.semantic_payload["sources"][0]["exact_scope"]
    _authenticate_grant(connection, case=case, record=record, actor=actor, source=source, cut=scope.get("grant_project_commit_cut"),
                        capture_origin=capture_origin, cas=cas)
    artifact, = (artifact for artifact in captured["artifacts"] if artifact["ordinal"] == 0)
    blob = ws._blob_record_from_row(ws._exact_blob_row(connection, artifact["blob_sha256"]),
                                    label="intermediate adjudication submission")
    raw = cas._read_verified_record_bytes(blob)
    reviewing = isinstance(record, IntermediateReview)
    validator = validate_admission_review_request if reviewing else validate_admission_decision_request
    request = validator(loads_strict_json_object(raw))
    if request["mode"] != "submit" or raw != canonical_json_bytes(request):
        raise ws.StaleCommandError("Intermediate adjudication requires its exact submitted request bytes")
    common = {
        "target_selector": for_project(case.project_id).selector,
        "candidate_ref": case.candidate_ref, "case_ref": case.ref, "disposition": request["disposition"],
        "objections": tuple(AdmissionMaterialObjection.from_payload(i) for i in request.get("objections", ())),
        "cited_basis": tuple(AdmissionOwnerRevisionRef.from_payload(i) for i in request.get("cited_basis", ())),
        "limitations": tuple(request.get("limitations", ())), "non_inferences": tuple(request.get("non_inferences", ())),
    }
    if reviewing:
        submitted = IntermediateReview(**common, reviewer=actor, review_finding=request["review_finding"],
            review_policy=record.review_policy, second_judgment_reason=request.get("second_judgment_reason"),
            prior_review_ref=record.prior_review_ref, objection_resolutions=parse_objection_resolutions(
                request.get("objection_resolutions", ()), AdmissionOwnerRevisionRef.from_payload))
    else:
        submitted = IntermediateDecision(**common, admitter=actor, decision_basis=request["decision_basis"],
                                         review_ref=record.review_ref)
    if submitted != record:
        raise ws.StaleCommandError("Intermediate adjudication differs from the captured scientific submission")


def _citations(record):
    citations = set(record.cited_basis)
    for resolution in getattr(record, "objection_resolutions", ()):
        citations.update(resolution.cited_basis)
    return citations


def _require_pinned_sources(connection, *, case, snapshot, cas):
    from .proof_criteria import THETA_CRITERION_RELEASE_SUBJECTS
    from .workspace_store import StaleCommandError

    # The predecessor may be cited as the subject of a correction. Every
    # other published result in the supporting packet is a relied premise.
    used = _publication_pins(connection, case.mission_id, case.source_closure, cas)
    if used.difference(case.dependencies, (case.expected_head,)):
        raise StaleCommandError("Intermediate Case omits a published claim used by its mathematical sources")
    if case.proof_criterion_subjects:
        for family, identity in THETA_CRITERION_RELEASE_SUBJECTS:
            if not any(item["id"] == identity for item in snapshot.state[family]):
                raise StaleCommandError("Proof criterion subjects are absent from the bound mathematical release")
        if not used.intersection(case.dependencies):
            raise StaleCommandError("Proof criterion needs a relied admitted premise in the Candidate's frozen basis")


def validate_intermediate_inputs(store, connection, source, prepared_auxiliary, *, cas, replay=False):
    """Bind a closed, actor-authorized formal effect to its exact scientific inputs."""
    from . import workspace_store as ws
    from .intermediate_admission import (
        IntermediateCase, IntermediateDecision, IntermediateReview, IntermediateSecondJudgmentRequest, PublishedClaim,
        intermediate_decision_id, intermediate_from_evidence, requires_separate_decision,
    )
    from .intermediate_admission_store_read import find_record, read_case_reviews, read_record, read_second_judgment_request
    from .participant_formal import validate_formal_actor_source
    from .proof_criteria import THETA_CRITERION_ID

    command = source.command_kind
    primary = {"commit_intermediate_case": (IntermediateCase,), "commit_intermediate_review": (IntermediateReview,),
               "request_intermediate_second_judgment": (IntermediateSecondJudgmentRequest,),
               "commit_intermediate_decision": (IntermediateDecision,),
               "publish_intermediate_claim": (IntermediateDecision, IntermediateReview)}
    evidence = ws._evidence_from_semantic_record(source.semantic_payload.get("record"), revision=1)
    record = intermediate_from_evidence(evidence)
    if type(record) not in primary[command] or source.target_head_key != f"evidence:{evidence.evidence_id}":
        raise ws.WorkspaceIntegrityError("Intermediate scientific record differs from its command or target")
    opening = isinstance(record, IntermediateCase)
    requesting = isinstance(record, IntermediateSecondJudgmentRequest)
    reviewing = isinstance(record, IntermediateReview)
    authorized = command == "publish_intermediate_claim"
    if authorized != ("publication" in source.semantic_payload):
        raise ws.WorkspaceIntegrityError("An intermediate publication requires its same-commit favorable judgment")
    if isinstance(record, IntermediateDecision) and authorized != (record.disposition == ADMISSION_DECISION_AUTHORIZE):
        raise ws.WorkspaceIntegrityError("An authorizing intermediate Decision requires its same-commit publication")
    case = record if opening else read_record(connection, record.case_ref, IntermediateCase, cas=cas)
    authority = source.participant_authority
    if (authority is None or authority["mission_id"] != case.mission_id or case.candidate_ref != record.candidate_ref
            or authority["project_id"] != store.project_id or case.project_id != store.project_id
            or (not opening and record.target_selector != for_project(case.project_id).selector)
            or authority["canonical_authority_digest"] != case.baseline_authority_digest):
        raise ws.StaleCommandError("Intermediate adjudication requires its original Mission, Project, Candidate and baseline")
    actor = None if opening or requesting else record.reviewer if reviewing else record.admitter
    try:
        if opening:
            if case.opened_by != authority["binding"]:
                raise ValueError("Case opener differs from its original execution")
        elif not requesting:
            validate_formal_actor_source(actor, authority)
            case.check_independent_actor(actor)
        if replay:
            origin = connection.execute(
                "SELECT project_commit_no FROM evidence_item_revision WHERE evidence_id=? AND revision=1 AND payload_digest=?",
                (record.evidence_id, record.payload_digest)).fetchone()
            if origin is None:
                raise ws.WorkspaceIntegrityError("Intermediate replay lost its retained original operation")
            state = _organization_at_cut(connection, case, origin[0] - 1)
        else:
            state = ws._organization_state(connection, project_id=case.project_id, mission_id=case.mission_id)
        validate_intermediate_formal_actor(state, authority, command, record)
    except (KeyError, TypeError, ValueError) as exc:
        raise ws.StaleCommandError("Intermediate formal actor differs from its eligible role or assigned subject") from exc

    _authenticate_candidate(connection, case, cas=cas, require_current=opening and not replay)
    if not replay and (opening or authorized):
        lookup = _lookup_for_commit(connection, mission_id=case.mission_id, cas=cas,
                                    snapshot=source.baseline_snapshot, baseline_digest=case.baseline_authority_digest)
        current = lookup("claims", case.claim_id)
        expected = None if case.expected_head is None else _pin(case.expected_head)
        if (None if current is None else _pin(current)) != expected:
            raise ws.StaleCommandError("Intermediate Case predecessor is stale")
        # A previously opened, ordinary Case can finish as an ordinary claim.
        # Only a Case opened with the authenticated scope can confer the new effect.
        if opening and for_project(case.project_id) == RH and case.claim_id == THETA_CRITERION_ID and not case.proof_criterion_subjects:
            raise ws.StaleCommandError("The proof-criterion identity requires a scoped scientific Case")
        _require_applicability(case.dependencies, lookup, subject_identity=case.claim_id)
        _require_pinned_sources(connection, case=case, snapshot=source.baseline_snapshot, cas=cas)
    if opening:
        return
    reviews = read_case_reviews(connection, case, cas=cas)
    target = for_project(case.project_id)
    request = (read_second_judgment_request(connection, case, cas=cas)
               if target.single_review_intermediates else None)
    if requesting:
        if not replay:
            decided = find_record(connection, intermediate_decision_id(case.ref), IntermediateDecision,
                                  cas=cas, mission_id=case.mission_id)
            if decided is not None or (reviews and reviews[-1].disposition == ADMISSION_REVIEW_NO_MATERIAL_OBJECTION
                                      and not requires_separate_decision(case, reviews, request)):
                raise ws.StaleCommandError("A second judgment must be requested before the Case is decided")
        return
    _authenticate_submission(connection, source, prepared_auxiliary, case=case, record=record, actor=actor, cas=cas)
    for citation in _citations(record):
        ws._require_review_cited_owner_from_connection(connection, reference=citation, mission_id=case.mission_id, cas=cas)
    if reviewing:
        if not replay:
            if target.single_review_intermediates and record.review_policy != "single_review":
                raise ws.StaleCommandError(f"New {target.short_name} intermediate Reviews require the current admission policy")
            decided = find_record(connection, intermediate_decision_id(case.ref), IntermediateDecision,
                                  cas=cas, mission_id=case.mission_id)
            expected_prior = reviews[-1].ref if reviews else None
            if decided is not None or record.prior_review_ref != expected_prior:
                raise ws.StaleCommandError("Intermediate Review requires the latest unresolved Case")
        chain = (record,)
        if record.prior_review_ref is not None:
            prior = read_record(connection, record.prior_review_ref, IntermediateReview, cas=cas)
            record.check_prior_review(prior)
            chain = (prior, record)
        should_publish = (record.disposition == ADMISSION_REVIEW_NO_MATERIAL_OBJECTION
                          and not requires_separate_decision(case, chain, request))
        if authorized and not should_publish and request is not None and not replay:
            from .intermediate_admission_store import SecondJudgmentRequestedDuringReview
            raise SecondJudgmentRequestedDuringReview("Role1 requested a second judgment before publication")
        if authorized != should_publish:
            raise ws.StaleCommandError("The required Review or separate Decision changed before publication")
        if authorized and PublishedClaim.from_authorization(case, record, None).evidence.to_payload() != deep_thaw(
                source.semantic_payload["publication"]):
            raise ws.WorkspaceIntegrityError("Published mathematics differs from the exact reviewed Case")
        return
    if not requires_separate_decision(case, reviews, request):
        raise ws.StaleCommandError("A separate Decision requires a requested second judgment on this Case")
    if not reviews or record.review_ref != reviews[-1].ref:
        raise ws.StaleCommandError("Intermediate Decision requires the latest authenticated Review")
    for review in reviews:
        _prohibit_conflict(actor, (review.reviewer.participant_binding,))
    review = reviews[-1]
    if review.case_ref != case.ref or review.candidate_ref != case.candidate_ref:
        raise ws.StaleCommandError("Intermediate Decision and Review differ on their Case or Candidate")
    if authorized:
        published = PublishedClaim.from_authorization(case, review, record)
        if published.evidence.to_payload() != deep_thaw(source.semantic_payload["publication"]):
            raise ws.WorkspaceIntegrityError("Published mathematics differs from the exact authorized Case")
