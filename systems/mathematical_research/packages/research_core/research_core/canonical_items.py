"""Cut-bound mathematical claim reads across the immutable release and admitted revisions."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .executive_orientation import canonical_snapshot_in_snapshot
from .json_support import canonical_json_bytes
from .research_model import CanonicalStateSnapshot
from .workspace_store import WorkspaceIntegrityError


_CLAIM_HANDLE = re.compile(r"canonical:claims/(claim\.[A-Za-z0-9_.:-]{1,154})(?:@(0|[1-9][0-9]*))?")
_REF_FIELDS = ("family", "identity", "revision", "payload_sha256")


def seed_claim_index(snapshot: CanonicalStateSnapshot) -> dict[str, Mapping[str, Any]]:
    """The validated release already enforces unique mathematical identities."""
    return {claim["id"]: claim for claim in snapshot.state["claims"]}


def _seed_reference(identity: str, document: Mapping[str, Any]) -> dict[str, Any]:
    return {"family": "claims", "identity": identity, "revision": 0,
            "payload_sha256": hashlib.sha256(canonical_json_bytes(document)).hexdigest()}


def seed_item(snapshot: CanonicalStateSnapshot, *, family: str, identity: str,
              index: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    if family != "claims":
        return None
    claims = seed_claim_index(snapshot) if index is None else index
    document = claims.get(identity)
    if document is None:
        return None
    return {
        **_seed_reference(identity, document), "handle": f"canonical:claims/{identity}@0",
        "document": document, "predecessor": None, "decision_ref": None,
        "release_authority": snapshot.authority_vector.to_mapping(),
        "dependencies": [_seed_reference(dep, claims[dep])
                         for dep in document.get("depends_on", ()) if dep in claims],
        # The release is an input to the Mission, not a Mission-authored commit.
        "origin_project_commit": None,
    }


def _publication_item(record: Any, origin: int) -> dict[str, Any]:
    reference = record.claim_ref.to_payload()
    return {
        **reference, "handle": f"canonical:claims/{record.claim_id}@{reference['revision']}",
        "origin_project_commit": origin, "document": record.claim,
        "predecessor": None if record.expected_head is None else record.expected_head.to_payload(),
        "change_basis": record.change_basis, "candidate_ref": record.candidate_ref.to_payload(),
        "case_ref": record.case_ref.to_payload(), "review_ref": record.review_ref.to_payload(),
        "decision_ref": record.decision_ref.to_payload(),
        "publication_ref": record.ref.to_payload(), "baseline_authority_digest": record.baseline_authority_digest,
        "review_limitations": record.review_limitations, "review_non_inferences": record.review_non_inferences,
        "decision_limitations": record.decision_limitations, "decision_non_inferences": record.decision_non_inferences,
        "dependencies": [dep.to_payload() for dep in record.dependencies],
    }


class CanonicalClaimLookup:
    """Memoize repeated premises inside one caller-held, authenticated read cut."""

    def __init__(self, service: Any, cut: int, *, include_seed: bool = True):
        self.service = service
        self.cut = cut
        self.include_seed = include_seed
        self.snapshot = None
        self.seeds = None
        self.publications: dict[tuple[str, str, int | None], dict[str, Any] | None] = {}
        self.seed_items: dict[str, dict[str, Any] | None] = {}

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
        if family != "claims" or not self.include_seed or revision not in (0, None):
            return None
        if self.snapshot is None:
            binding = self.service._store.read_observation_cut(cut_project_commit=self.cut)
            self.snapshot = canonical_snapshot_in_snapshot(self.service)
            authority = self.snapshot.authority_vector.to_mapping()
            digest = hashlib.sha256(canonical_json_bytes(authority)).hexdigest()
            if binding["canonical_authority_digest"] != digest:
                raise WorkspaceIntegrityError("Historical canonical claim requires its exact release seed")
            self.seeds = seed_claim_index(self.snapshot)
        if identity not in self.seed_items:
            self.seed_items[identity] = seed_item(self.snapshot, family=family, identity=identity, index=self.seeds)
        return self.seed_items[identity]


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


def canonical_item_read(service: Any, requested: str, *, cut: int) -> dict[str, Any] | None:
    match = _CLAIM_HANDLE.fullmatch(requested)
    if match is None:
        return None
    identity, version = match.groups()
    lookup = CanonicalClaimLookup(service, cut)
    selected = lookup("claims", identity, None if version is None else int(version))
    if selected is None:
        return {"requested_id": requested, "status": "not_found", "reason": "canonical_claim_absent_at_cut",
                "correction": "Select an available claim identity and a revision established by the requested cut."}
    current = selected if version is None else lookup("claims", identity)
    if current is None:
        raise WorkspaceIntegrityError("An exact canonical claim lost its effective head")
    document = {
        **selected, "project_commit_cut": cut, **_standing(lookup, selected, current),
    }
    title = selected["document"].get("title") or identity
    return {"requested_id": requested, "status": "readable", "id": selected["handle"],
            "kind": "canonical_claim", "title": title, "trust_class": "authenticated_canonical_item",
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
