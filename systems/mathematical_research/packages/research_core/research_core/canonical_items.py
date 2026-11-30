"""Cut-bound reads of release mathematics, admitted claims and their proof criteria."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .executive_orientation import canonical_snapshot_in_snapshot
from .json_support import canonical_json_bytes
from .research_model import CanonicalStateSnapshot
from .project_preparation import CHARTER_PATHS
from .scientific_target import for_project
from .workspace_store import WorkspaceIntegrityError


_CLAIM_HANDLE = re.compile(r"canonical:claims/(claim\.[A-Za-z0-9_.:-]{1,154})(?:@(0|[1-9][0-9]*))?")
_OBLIGATION_HANDLE = re.compile(r"canonical:obligations/(obligation\.[A-Za-z0-9_.:-]+)(?:@(0|[1-9][0-9]*))?")
_REF_FIELDS = ("family", "identity", "revision", "payload_sha256")


def seed_claim_index(snapshot: CanonicalStateSnapshot) -> dict[str, Mapping[str, Any]]:
    """The validated release already enforces unique mathematical identities."""
    if snapshot.state.get("project", {}).get("id") in CHARTER_PATHS:
        target = snapshot.state["target"]
        return {target["id"]: target}
    return {claim["id"]: claim for claim in snapshot.state["claims"]}


def _seed_reference(identity: str, document: Mapping[str, Any], family: str = "claims") -> dict[str, Any]:
    return {"family": family, "identity": identity, "revision": 0,
            "payload_sha256": hashlib.sha256(canonical_json_bytes(document)).hexdigest()}


def seed_item(snapshot: CanonicalStateSnapshot, *, family: str, identity: str,
              index: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    if family not in ("claims", "obligations"):
        return None
    dependencies = []
    if family == "claims":
        claims = seed_claim_index(snapshot) if index is None else index
        document = claims.get(identity)
        if document is not None:
            dependencies = [_seed_reference(dep, claims[dep]) for dep in document.get("depends_on", ()) if dep in claims]
    else:
        document = next((row for row in snapshot.state.get("obligations", ()) if row["id"] == identity), None)
    if document is None:
        return None
    item = {
        **_seed_reference(identity, document, family), "handle": f"canonical:{family}/{identity}@0",
        "document": document, "predecessor": None, "decision_ref": None,
        "release_authority": snapshot.authority_vector.to_mapping(),
        "dependencies": dependencies,
        # The release is an input to the Mission, not a Mission-authored commit.
        "origin_project_commit": None,
    }
    if "source_ref" in document:
        source = next((row for row in snapshot.state["sources"] if row["id"] == document["source_ref"]), None)
        if source is None:
            raise WorkspaceIntegrityError("release mathematical item refers to a missing source")
        item["cited_source"] = source
    return item


def _publication_item(record: Any, origin: int) -> dict[str, Any]:
    reference = record.claim_ref.to_payload()
    return {
        **reference, "handle": f"canonical:claims/{record.claim_id}@{reference['revision']}",
        "origin_project_commit": origin, "document": record.claim,
        "predecessor": None if record.expected_head is None else record.expected_head.to_payload(),
        "change_basis": record.change_basis, "candidate_ref": record.candidate_ref.to_payload(),
        "case_ref": record.case_ref.to_payload(), "review_ref": record.review_ref.to_payload(),
        "decision_ref": record.decision_ref.to_payload() if record.decision_ref is not None else None,
        "publication_ref": record.ref.to_payload(), "baseline_authority_digest": record.baseline_authority_digest,
        "review_limitations": record.review_limitations, "review_non_inferences": record.review_non_inferences,
        "decision_limitations": record.decision_limitations, "decision_non_inferences": record.decision_non_inferences,
        "dependencies": [dep.to_payload() for dep in record.dependencies],
        **({"proof_criterion_subjects": tuple(record.proof_criterion_subjects)}
           if getattr(record, "proof_criterion_subjects", ()) else {}),
    }


class CanonicalClaimLookup:
    """Memoize repeated premises inside one caller-held, authenticated read cut."""

    def __init__(self, service: Any, cut: int, *, include_seed: bool = True):
        self.service = service
        self.cut = cut
        self.include_seed = include_seed
        self.bound_release_digest: str | None = None
        self.snapshot = None
        self.seeds = None
        self.publications: dict[tuple[str, str, int | None], dict[str, Any] | None] = {}
        self.seed_items: dict[tuple[str, str], dict[str, Any] | None] = {}

    def release_digest(self) -> str:
        if self.bound_release_digest is None:
            binding = self.service._store.read_observation_cut(cut_project_commit=self.cut)
            self.bound_release_digest = binding["canonical_authority_digest"]
        return self.bound_release_digest

    def publication(self, family: str, identity: str, revision: int | None = None) -> dict[str, Any] | None:
        if family != "claims" or revision == 0:
            return None
        key = (family, identity, revision)
        if key not in self.publications:
            row = self.service._store.read_intermediate_publication_with_origin(
                self.service._mission_id, identity, revision, project_commit=self.cut)
            result = _publication_item(*row) if row is not None else None
            self.publications[key] = result
            if result is not None:
                self.publications[(family, identity, result["revision"])] = result
        return self.publications[key]

    def __call__(self, family: str, identity: str, revision: int | None = None) -> dict[str, Any] | None:
        if revision is not None and (type(revision) is not int or revision < 0):
            raise ValueError("canonical claim revision must be nonnegative")
        published = self.publication(family, identity, revision)
        if published is not None:
            return published
        if family not in ("claims", "obligations") or not self.include_seed or revision not in (0, None):
            return None
        if self.snapshot is None:
            self.snapshot = canonical_snapshot_in_snapshot(self.service)
            authority = self.snapshot.authority_vector.to_mapping()
            digest = hashlib.sha256(canonical_json_bytes(authority)).hexdigest()
            if self.release_digest() != digest:
                raise WorkspaceIntegrityError("Historical canonical claim requires its exact release seed")
            self.seeds = seed_claim_index(self.snapshot)
        key = (family, identity)
        if key not in self.seed_items:
            self.seed_items[key] = seed_item(self.snapshot, family=family, identity=identity, index=self.seeds)
        return self.seed_items[key]


def _cut_lookup(service: Any, cut: int, cache: dict | None) -> CanonicalClaimLookup:
    if cache is None:
        return CanonicalClaimLookup(service, cut)
    key = ("canonical_item_lookup", cut)
    if key not in cache:
        cache[key] = CanonicalClaimLookup(service, cut)
    return cache[key]


def resolve_canonical_item(service: Any, *, family: str, identity: str, cut: int,
                           revision: int | None = None, include_seed: bool = True,
                           cache: dict | None = None) -> dict[str, Any] | None:
    """Select an exact item at its cut; an unpublished non-seed identity is absent."""
    lookup = _cut_lookup(service, cut, cache)
    if not include_seed:
        return lookup.publication(family, identity, revision)
    return lookup(family, identity, revision)


def _ref(item: Mapping[str, Any]) -> dict[str, Any]:
    return {key: item[key] for key in _REF_FIELDS}


def _standing(lookup: CanonicalClaimLookup, selected: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    from .intermediate_admission_authority import premise_conflicts

    return {
        "current_ref": _ref(current),
        "temporal_status": "current_at_cut" if _ref(current) == _ref(selected) else "superseded_at_cut",
        "premise_conflicts": premise_conflicts(
            selected["dependencies"], lookup=lookup, subject_identity=selected["identity"]),
    }


def canonical_premise_conflicts(service: Any, *, identity: str, cut: int, revision: int | None = None,
                               cache: dict | None = None) -> tuple:
    """Inspect the declared claim premises of a discovery hit at its authenticated Store cut."""
    from .intermediate_admission_authority import premise_conflicts

    cache = {} if cache is None else cache
    published_key = ("has_canonical_publications", cut)
    if published_key not in cache:
        cache[published_key] = service._store.may_have_intermediate_publications(service._mission_id, project_commit=cut)
    if not cache[published_key]:
        return ()
    lookup = _cut_lookup(service, cut, cache)
    item = lookup("claims", identity, revision)
    if item is None:
        raise WorkspaceIntegrityError("The discovered canonical claim is absent at its authenticated cut")
    return premise_conflicts(item["dependencies"], lookup=lookup, subject_identity=identity)


def proof_criterion_for_subject(service: Any, *, family: str, identity: str, cut: int,
                               cache: dict | None = None) -> dict[str, Any] | None:
    """Read only the criterion independently authorized for these subjects at this cut."""
    from .proof_criteria import THETA_CRITERION_ID, THETA_CRITERION_RELEASE_SUBJECTS, THETA_CRITERION_SUBJECTS

    from .scientific_target import RH, for_project

    if (family, identity) not in THETA_CRITERION_RELEASE_SUBJECTS or for_project(service.project_id) != RH:
        return None
    lookup = _cut_lookup(service, cut, cache)
    criterion = lookup.publication("claims", THETA_CRITERION_ID)
    if (criterion is None or criterion.get("proof_criterion_subjects") != THETA_CRITERION_SUBJECTS
            or criterion["baseline_authority_digest"] != lookup.release_digest()):
        return None
    standing = _standing(lookup, criterion, criterion)
    return {
        "handle": criterion["handle"], "reference": standing["current_ref"],
        "temporal_status": standing["temporal_status"], "premise_conflicts": standing["premise_conflicts"],
        "exact_statement": criterion["document"]["exact_statement"], "claim": criterion["document"],
        **{key: criterion[key] for key in (
            "case_ref", "review_ref", "decision_ref", "dependencies", "review_limitations", "review_non_inferences",
            "decision_limitations", "decision_non_inferences",
        )},
    }


def canonical_item_read(service: Any, requested: str, *, cut: int) -> dict[str, Any] | None:
    match = _CLAIM_HANDLE.fullmatch(requested)
    family = "claims"
    if match is None:
        match = _OBLIGATION_HANDLE.fullmatch(requested)
        if match is None:
            return None
        family = "obligations"
    identity, version = match.groups()
    cache: dict = {}
    lookup = _cut_lookup(service, cut, cache)
    selected = lookup(family, identity, None if version is None else int(version))
    if selected is None:
        reason = "canonical_claim_absent_at_cut" if family == "claims" else "canonical_obligation_absent_at_cut"
        return {"requested_id": requested, "status": "not_found", "reason": reason,
                "correction": "Select an available identity and a revision established by the requested cut."}
    current = selected if version is None else lookup(family, identity)
    if current is None:
        raise WorkspaceIntegrityError("An exact canonical claim lost its effective head")
    document = {
        **selected, "project_commit_cut": cut, **_standing(lookup, selected, current),
    }
    if (cut > 0 and service.project_id in CHARTER_PATHS and family == "claims"
            and identity == for_project(service.project_id).claim_id):
        mission = service._store.read_indexed_observation_owner(
            mission_id=service._mission_id, kind="mission", identity=service._mission_id,
            source_project_commit=cut,
        )
        if mission is not None:
            owner = mission["owner"]
            document["mission_proof_standard"] = {
                "mission_revision": owner["reference"],
                "proof_standard": owner["document"]["purpose"]["proof_standard"],
                "scope": "This Mission revision governs what qualifies as a proof or disproof at the selected cut. "
                         "The frozen charter describes an individually certified witness as one sufficient route.",
            }
    criterion = proof_criterion_for_subject(service, family=family, identity=identity, cut=cut, cache=cache)
    if criterion is not None:
        document["proof_criterion"] = criterion
        document["proof_requirement_standing"] = (
            "reviewed_criterion_premises_require_reconciliation" if criterion["premise_conflicts"]
            else "reviewed_sufficient_route_applies"
        )
        document["proof_requirement_scope"] = (
            "The document preserves the original release wording and its joint proof route. "
            "Read the separately reviewed proof criterion and its qualifications for the scope of sufficiency. "
            "A criterion with a changed premise needs reassessment before reliance. "
            "The mathematical target and its proof status have their own authority."
        )
    title = selected["document"].get("title") or selected["document"].get("label") or identity
    return {"requested_id": requested, "status": "readable", "id": selected["handle"],
            "kind": "canonical_claim" if family == "claims" else "canonical_obligation",
            "title": title, "trust_class": "authenticated_canonical_item",
            "completeness": "complete_declared_semantic_projection",
            "readable_content": canonical_json_bytes(document).decode("utf-8")}


def canonical_item_page(service: Any, *, cut: int, after: str | None, limit: int) -> dict[str, Any]:
    publications, next_after = service._store.list_intermediate_publications(
        service._mission_id, project_commit=cut, after=after, limit=limit)
    items = []
    for published in publications:
        ref = published.claim_ref.to_payload()
        items.append({**ref, "handle": f"canonical:claims/{ref['identity']}@{ref['revision']}"})
    return {"items": items, "next_after": next_after}


def publication_status_for_evidence(service: Any, *, evidence_id: str, revision: int,
                                    payload_sha256: str, cut: int | None, cache: dict | None = None) -> dict[str, Any] | None:
    from .intermediate_admission import published_claim_prefix

    prefix = published_claim_prefix(service._mission_id)
    if not evidence_id.startswith(prefix):
        return None
    if cut is None:
        cut = int(service._store.read_root_retrieval_cut()["project_commit"])
    lookup = _cut_lookup(service, cut, cache)
    identity = evidence_id[len(prefix):]
    exact = lookup("claims", identity, revision)
    current = lookup("claims", identity)
    if exact is None or current is None or revision < 1 or exact["payload_sha256"] != payload_sha256:
        raise WorkspaceIntegrityError("The Evidence revision does not authenticate its published claim")
    return {**_standing(lookup, exact, current), "handle": exact["handle"], "current_handle": current["handle"]}


def publication_conflicts(service: Any, evidence_refs: Iterable[Any], *, cut: int) -> tuple:
    """Check exact canonical publication Evidence pins in a relied closure.

    Ordinary Evidence remains noncanonical. A frozen historical publication
    remains readable. Only reliance as a current premise needs reconciliation.
    """
    from .intermediate_admission import published_claim_prefix
    from .intermediate_admission_authority import premise_conflicts

    lookup = CanonicalClaimLookup(service, cut)
    prefix = published_claim_prefix(service._mission_id)
    pins = []
    for value in evidence_refs:
        ref = value.to_payload() if hasattr(value, "to_payload") else value
        if ref.get("kind", "evidence") != "evidence":
            continue
        evidence_id = ref.get("evidence_id", ref.get("identity"))
        if not isinstance(evidence_id, str) or not evidence_id.startswith(prefix):
            continue
        identity = evidence_id[len(prefix):]
        pinned = lookup("claims", identity, ref["revision"])
        if pinned is None or ref["revision"] < 1 or pinned["payload_sha256"] != ref["payload_sha256"]:
            raise WorkspaceIntegrityError("Canonical publication Evidence pin does not match the exact claim revision")
        pins.append(_ref(pinned))
    return premise_conflicts(pins, lookup=lookup)
