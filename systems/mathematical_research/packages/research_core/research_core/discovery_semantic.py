"""Exact authored-unit extraction and canonical discovery authority.

This is a derived projection of the existing Core readers, not another
scientific reader or a proof interpretation. Referenced artifacts are not
expanded by following repository paths.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from .executive_orientation import canonical_snapshot_in_snapshot
from .json_support import canonical_json_bytes
from .research_model import deep_thaw
from .workspace_store import WorkspaceIntegrityError

RECIPE = "core-authorized-semantic-units-v2"
LEGACY_RECIPE = "core-authorized-text-utf8-contiguous-v1"


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def pointer_part(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def canonical_records(service: Any, *, authority_digest: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Enumerate the entire validated state through its persisted authority.

    The caller's held Store cut must bind this authority. A selected runtime
    checkout is never treated as the scientific source or historical authorship.
    """
    metadata = service._store.read_metadata()
    if metadata["canonical_authority_digest"] != authority_digest:
        raise WorkspaceIntegrityError("discovery canonical authority differs from selected source cut")
    snapshot = canonical_snapshot_in_snapshot(service)
    authority = deep_thaw(snapshot.authority_vector.to_mapping())
    if digest(canonical_json_bytes(authority)) != authority_digest:
        raise WorkspaceIntegrityError("discovery canonical authority digest differs")
    records = []
    for family, value in sorted(deep_thaw(snapshot.state).items()):
        # Enumerate every schema-owned family, including scalar metadata and
        # empty arrays. No benchmark-specific IDs and no field allowlist loss.
        entries = list(enumerate(value)) if isinstance(value, list) and value else [(None, value)]
        identities: set[str] = set()
        for index, document in entries:
            identity = str(document["id"]) if index is not None and isinstance(document, dict) and "id" in document else (str(index) if index is not None else "root")
            if identity in identities:
                raise WorkspaceIntegrityError("canonical discovery family has duplicate record identities")
            identities.add(identity)
            pointer = "/" + pointer_part(family) + ("" if index is None else "/" + str(index))
            records.append({"family": family, "identity": identity, "json_pointer": pointer, "document": document})
    return authority, records


def canonical_handle(authority_digest: str, family: str, identity: str) -> str:
    return "canonical:" + pointer_part(family) + "/" + pointer_part(identity) + "@" + authority_digest


def canonical_source_document(service: Any, source: Mapping[str, Any], *, cut: int,
                              cache: dict[str, Any] | None = None) -> Any | None:
    """Reauthenticate a discovered canonical record; never follow an index path."""
    metadata = source["metadata"]
    selected = metadata.get("canonical_record")
    if not isinstance(selected, Mapping):
        raise WorkspaceIntegrityError("canonical discovery source lacks its exact record selection")
    availability_cut = source["source_commit"]
    if type(availability_cut) is not int or not 0 <= availability_cut <= cut:
        return None
    binding = service._store.read_observation_cut(cut_project_commit=availability_cut)
    authority_digest = selected.get("authority_digest")
    if binding["canonical_authority_digest"] != authority_digest:
        raise WorkspaceIntegrityError("canonical discovery source is not bound at its declared availability cut")
    declared_binding = metadata.get("source_binding", {})
    if (declared_binding.get("project_id") != service.project_id
        or declared_binding.get("mission_id") != service._mission_id
        or any(declared_binding.get(key) != binding[key] for key in
            ("project_commit", "root_identity", "root_digest", "transition_head_digest", "canonical_authority_digest"))):
        raise WorkspaceIntegrityError("canonical discovery availability binding differs")
    # We expose only what the authenticated canonical reader can actually read.
    # An old index body does not become authority after a canonical rebind.
    current = service._store.read_metadata()["canonical_authority_digest"]
    if current != authority_digest:
        return None
    if cache is not None and authority_digest in cache:
        authority, records = cache[authority_digest]
    else:
        authority, records = canonical_records(service, authority_digest=authority_digest)
        if cache is not None:
            cache[authority_digest] = (authority, records)
    if authority != metadata.get("canonical_authority"):
        raise WorkspaceIntegrityError("canonical discovery authority vector differs")
    for record in records:
        if (record["family"], record["identity"]) != (selected.get("family"), selected.get("identity")):
            continue
        expected = canonical_handle(authority_digest, record["family"], record["identity"])
        if (metadata.get("source_handle") != expected
            or selected.get("json_pointer") != record["json_pointer"]
            or digest(canonical_json_bytes(record["document"])) != source["original"]["sha256"]):
            raise WorkspaceIntegrityError("canonical discovery projection differs from its exact authenticated record")
        return record["document"]
    raise WorkspaceIntegrityError("canonical discovery selected record is absent from its exact authority")


def _authored_units(document: Any, kind: str) -> list[tuple[str, Any]]:
    """Separate authored entries while retaining their inherited restrictions.

    All other fields stay in the unit's context. Empty collections and unknown
    fields remain in the complete record. No summaries or mathematical inferences
    are generated. A proof edge is not promoted to a standalone theorem.
    """
    collections = {
        "context": ("treatments",),
        "strategy": ("serious_opportunities", "selected_bets", "attention_actions"),
        "candidate": ("argument_edges", "argument_steps"),
    }.get(kind, ())
    if not isinstance(document, dict):
        return [("", document)]
    selected = {key: document[key] for key in collections if isinstance(document.get(key), (dict, list)) and document[key]}
    if not selected:
        return [("", document)]
    navigation = {"exposed_treatments": document["exposed_treatments"]} if kind == "context" and "exposed_treatments" in document else {}
    context = {key: value for key, value in document.items() if key not in selected and key not in navigation}
    result = []
    for key, values in selected.items():
        entries = sorted(values.items()) if isinstance(values, dict) else enumerate(values)
        for identity, value in entries:
            pointer = "/" + pointer_part(key) + "/" + pointer_part(str(identity))
            result.append((pointer, {"owner_context": context, "authored_entry": {key: {str(identity): value}}}))
    for key, value in navigation.items():
        result.append(("/" + pointer_part(key), {"owner_context": context, "authored_entry": {key: value}}))
    return result


def semantic_passages(document: Any, *, kind: str, representation: str) -> list[dict[str, Any]]:
    """Render faithful authored units, qualifying any oversized fragments.

    Exact original JSON remains an authenticated read, independently of this
    readable whitespace projection. The unit digest covers all included context
    and restrictions, so equal fragments of changed arguments cannot coalesce.
    """
    passages = []
    for unit_index, (pointer, unit) in enumerate(_authored_units(document, kind)):
        raw = json.dumps(unit, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2).encode("utf-8")
        chunks = []
        start = 0
        while start < len(raw):
            end = min(len(raw), start + 16384)
            while end < len(raw) and raw[end] & 0xC0 == 0x80:
                end -= 1
            if end < len(raw):
                boundary = raw.rfind(b"\n", start + (end - start) // 2, end)
                if boundary >= 0:
                    end = boundary + 1
            chunks.append((start, end))
            start = end
        for fragment, (start, end) in enumerate(chunks):
            passages.append({"passage_id": f"unit-{unit_index}-part-{fragment}", "ordinal": len(passages),
                "text": raw[start:end].decode("utf-8"), "representation": representation,
                "location": {"json_pointer": pointer, "semantic_unit": unit_index,
                    "semantic_unit_sha256": digest(raw), "fragment_index": fragment, "fragment_count": len(chunks),
                    "unit_utf8_start": start, "unit_utf8_end": end},
                "extraction_recipe": RECIPE,
                "qualifications": (["fragment_of_complete_authored_unit_read_full_record_before_reliance"] if len(chunks) > 1 else [])})
    return passages
