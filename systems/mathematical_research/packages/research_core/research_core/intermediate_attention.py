"""Read-only executive navigation through intermediate admission.

SQL supplies candidate keys and ordering only. Never derive a verdict from a
string match, assignment or number of reviewers. Reopen the exact chain through
the existing formal owners in the caller's current authenticated Store snapshot.
"""
from __future__ import annotations

from .complete_claim_admission import (
    ADMISSION_DECISION_REJECT, ADMISSION_REVIEW_MATERIAL_OBJECTION, AdmissionEvidenceRef,
)
from .intermediate_admission import (
    INTERMEDIATE_CASE_PREFIX, published_claim_prefix, requires_separate_decision,
)
from .workspace_store import StaleCommandError, WorkspaceIntegrityError, _OrdinarySecurityDispositionError


def _keys(service, focus, cut):
    """Visit the two reserved identity ranges, never the entire Evidence corpus."""
    prefix = published_claim_prefix(service._mission_id)
    since = focus.get("since", 0)
    if since > cut:
        raise ValueError("since must be at or before the current project commit.")
    with service._store.snapshot_connection() as connection:
        # Split the rows by the presence of a publication join solely to put
        # cases without a recorded publication first, including closed objections.
        rows = connection.execute("""
            WITH publications AS MATERIALIZED (
                SELECT json_extract(subject_json, '$.case_ref.evidence_id') AS case_id,
                       'evidence:' || evidence_id || '@' || revision AS publication
                  FROM evidence_item_revision WHERE evidence_id >= ? AND evidence_id < ?
                   AND project_commit_no <= ?
            )
            SELECT r.evidence_id, r.project_commit_no, r.payload_digest, p.publication,
                   'candidate:' || json_extract(r.subject_json, '$.candidate_ref.candidate_id') ||
                    '@' || json_extract(r.subject_json, '$.candidate_ref.revision') AS candidate
              FROM evidence_item_revision r LEFT JOIN publications p ON p.case_id = r.evidence_id
             WHERE r.evidence_id >= ? AND r.evidence_id < ? AND r.revision = 1
               AND r.project_commit_no > ? AND r.project_commit_no <= ?
               AND json_extract(r.subject_json, '$.mission_id') = ?
             ORDER BY p.publication IS NOT NULL, r.project_commit_no DESC, r.evidence_id
        """, (prefix, prefix[:-1] + ";", cut, INTERMEDIATE_CASE_PREFIX, INTERMEDIATE_CASE_PREFIX[:-1] + ";",
              since, cut, service._mission_id))
        return [(AdmissionEvidenceRef(name, 1, digest), origin) for name, origin, digest, pub, candidate in rows
                if "source" not in focus or focus["source"] in (candidate, f"evidence:{name}@1", pub)]


def judgment_path(service, case, reviews, decision, request):
    """Keep the admission selector distinct from the formal assignment identity."""
    ref = case.ref
    separate = requires_separate_decision(case, reviews, request)
    if decision is not None:
        state = "decided"
    elif not reviews:
        state = "awaiting_review"
    elif reviews[-1].disposition == ADMISSION_REVIEW_MATERIAL_OBJECTION:
        state = "material_objection"
    elif separate:
        state = "awaiting_separate_decision"
    else:
        state = "single_review_complete"
    source = (request if request is not None else case if case.second_judgment_reason else
              next((r for r in reversed(reviews) if r.second_judgment_reason), None))
    result = {"case_ref": service._admission_outward_ref(ref), "stage": state,
              "separate_decision_required": separate,
              "requested_in": source.ref.retrieval_handle if source else None,
              "review": reviews[-1].ref.retrieval_handle if reviews else None,
              "decision": decision.ref.retrieval_handle if decision else None,
              "inspect_case": {"operation": "list", "input": {"kind": "research_decisions",
                 "focus": {"view": "reviews", "source": ref.retrieval_handle}}}}
    if state == "awaiting_separate_decision":
        result.update(formal_target={"kind": "evidence", "identity": ref.evidence_id,
                                    "revision": ref.revision, "payload_sha256": ref.payload_sha256},
                      next_step="Check existing assignments. If uncovered, assign an independent admitter to "
                                "this formal_scope.target with the appropriate Context. No new opening or request is needed.")
    return result


def _chain(service, ref, origin, cut):
    store = service._store
    case, reviews, decision = store.read_intermediate_adjudication(ref)
    if case.mission_id != service._mission_id or case.project_id != store.project_id:
        raise WorkspaceIntegrityError("Intermediate case belongs to another Mission or project.")
    request = store.read_intermediate_second_judgment_request(ref)
    path = judgment_path(service, case, reviews, decision, request)
    revision = 1 if case.expected_head is None else case.expected_head.revision + 1
    publication = store.read_intermediate_publication_with_origin(
        service._mission_id, case.claim_id, revision=revision, project_commit=cut)
    if publication is not None and publication[0].case_ref != ref:
        publication = None  # A different proposal for the same intended claim.
    candidate = f"candidate:{case.candidate_ref.candidate_id}@{case.candidate_ref.revision}"

    def entry(record):
        result = store.read_indexed_observation_reference(
            mission_id=service._mission_id, kind="evidence", identity=record.evidence_id,
            revision=record.revision, source_project_commit=cut)
        if (not result or result[0]["payload_sha256"] != record.ref.payload_sha256
                or not origin <= result[1] <= cut):
            raise WorkspaceIntegrityError("Intermediate record differs from its indexed origin.")
        return {"id": record.ref.retrieval_handle, "project_commit": result[1]}

    opened = entry(case)
    if opened["project_commit"] != origin:
        raise WorkspaceIntegrityError("Intermediate opening commit differs from the selected case.")
    if publication:
        stage = "published"
    elif decision and decision.disposition == ADMISSION_DECISION_REJECT:
        stage = "rejected"
    elif path["stage"] in ("decided", "single_review_complete"):
        stage = "reviewed_without_publication"
    else:
        stage = path["stage"]
    pub = entry(publication[0]) if publication else None
    return {
        "claim_id": case.claim_id, "candidate": candidate, "case": opened,
        **{k: v for k, v in path.items() if k not in ("stage", "review", "decision", "inspect_case")},
        "stage": stage,
        "reviews": [dict(entry(r), disposition=r.disposition) for r in reviews],
        "second_judgment_request": entry(request) if request else None,
        "decision": dict(entry(decision), disposition=decision.disposition) if decision else None,
        "publication": pub,
        "dependencies": [f"canonical:claims/{d.identity}@{d.revision}" for d in case.dependencies],
        "inspect": {"mode": "read", "ids": [candidate, opened["id"]] + ([pub["id"]] if pub else []),
                    "purpose": "Read the exact proposal, its qualifications and any publication standing."},
        "uses": {"mode": "contributions", "id": pub["id"] if pub else candidate, "direction": "incoming",
                 "purpose": "Check what later work actually uses and which consequences would change."},
    }


def review_page(service, focus, after, page_size, cut):
    keys = _keys(service, focus, cut)
    positions = [[str(origin), ref.evidence_id] for ref, origin in keys]
    if after and after not in positions:
        raise ValueError("Copy next_after for this intermediate case selection.")
    start = positions.index(after) + 1 if after else 0
    end = min(start + page_size, len(keys))
    records, unavailable = [], 0
    for ref, origin in keys[start:end]:
        try:
            records.append(_chain(service, ref, origin, cut))
        except StaleCommandError as exc:
            if not isinstance(exc.__cause__, _OrdinarySecurityDispositionError):
                raise
            unavailable += 1
    return {"state": "present" if records else "none", "records": records, "unavailable": unavailable,
            "next_after": positions[end - 1] if end < len(keys) else None,
            "limits": "Current intermediate cases only, ordered by absence of recorded publication then latest opening. "
                      "Updates can move cases between pages. Check exact reviews and current qualifications. "
                      "A publication here is historical internal admission only. Use a1_reviews for complete targets."}
