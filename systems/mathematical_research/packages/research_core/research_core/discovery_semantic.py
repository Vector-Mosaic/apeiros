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

RECIPE = "core-authorized-linked-semantic-units-v3"
PREVIOUS_RECIPE = "core-authorized-semantic-units-v2"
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
    from .prepared_discovery import PreparedDiscoveryReader
    if isinstance(service, PreparedDiscoveryReader):
        authority, state = service.canonical_state()
    else:
        snapshot = canonical_snapshot_in_snapshot(service)
        authority = deep_thaw(snapshot.authority_vector.to_mapping())
        state = deep_thaw(snapshot.state)
    if digest(canonical_json_bytes(authority)) != authority_digest:
        raise WorkspaceIntegrityError("discovery canonical authority digest differs")
    records = []
    for family, value in sorted(state.items()):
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


def published_item(service: Any, selected: Mapping[str, Any], *, cut: int, revision: int | None,
                   cache: dict | None = None) -> Mapping[str, Any] | None:
    """Look up an admitted item in the caller's Store snapshot without reparsing its seed."""
    from .canonical_items import resolve_canonical_item

    return resolve_canonical_item(service, family=selected["family"], identity=selected["identity"],
                                  cut=cut, revision=revision, include_seed=False, cache=cache)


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
    from .discovery_continuity import index_scope, scientific_binding
    raw_binding = service._store.read_observation_cut(cut_project_commit=availability_cut)
    binding = {**raw_binding, **scientific_binding(index_scope(service, raw_binding))}
    authority_digest = selected.get("authority_digest")
    if binding["canonical_authority_digest"] != authority_digest:
        raise WorkspaceIntegrityError("canonical discovery source is not bound at its declared availability cut")
    declared_binding = metadata.get("source_binding", {})
    if (declared_binding.get("project_id") != service.project_id
        or declared_binding.get("mission_id") != service._mission_id
        or any(declared_binding.get(key) != binding[key] for key in
            ("project_commit", "root_identity", "root_digest", "transition_head_digest", "canonical_authority_digest"))):
        raise WorkspaceIntegrityError("canonical discovery availability binding differs")
    if "revision" in selected:
        revision = selected["revision"]
        if type(revision) is not int or revision < 1:
            raise WorkspaceIntegrityError("canonical discovery item revision is invalid")
        item = published_item(service, selected, cut=cut, revision=revision, cache=cache)
        if item is None:
            return None
        if (item["handle"] != metadata.get("source_handle")
            or item["origin_project_commit"] != availability_cut
            or digest(canonical_json_bytes(item["document"])) != source["original"]["sha256"]
            or deep_thaw(item["decision_ref"]) != selected.get("decision_ref")
            or (item["decision_ref"] is None and deep_thaw(item["review_ref"]) != selected.get("review_ref"))):
            raise WorkspaceIntegrityError("canonical discovery projection differs from its published item")
        return item["document"]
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


def _authored_units(document: Any, kind: str) -> list[tuple[str, Any, str]]:
    """Separate authored entries and their exact shared enclosing context.

    All other fields are retained once as a linked context unit. Entry reads must
    resolve that context before reliance; this projection does not promote a
    proof edge or a treatment to an independent theorem. No fields, restrictions
    or unknown future content are discarded and no summaries are generated.
    """
    collections = {
        "context": ("treatments",),
        "strategy": ("serious_opportunities", "selected_bets", "attention_actions"),
        "candidate": ("argument_edges", "argument_steps"),
    }.get(kind, ())
    if not isinstance(document, dict):
        return [("", document, "complete_record")]
    selected = {key: document[key] for key in collections if isinstance(document.get(key), (dict, list)) and document[key]}
    if not selected:
        return [("", document, "complete_record")]
    navigation = {"exposed_treatments": document["exposed_treatments"]} if kind == "context" and "exposed_treatments" in document else {}
    context = {key: value for key, value in document.items() if key not in selected and key not in navigation}
    result = [("", {"owner_context": context}, "owner_context")]
    for key, values in selected.items():
        entries = sorted(values.items()) if isinstance(values, dict) else enumerate(values)
        for identity, value in entries:
            pointer = "/" + pointer_part(key) + "/" + pointer_part(str(identity))
            result.append((pointer, {"authored_entry": {key: {str(identity): value}}}, "authored_entry"))
    for key, value in navigation.items():
        result.append(("/" + pointer_part(key), {"authored_entry": {key: value}}, "navigation"))
    return result


def semantic_passages(document: Any, *, kind: str, representation: str) -> list[dict[str, Any]]:
    """Render faithful authored units, qualifying any oversized fragments.

    Exact original JSON remains an authenticated read, independently of this
    readable whitespace projection. Unit bytes and linked enclosing-context bytes
    have independent digests. Equal text can reuse its vector, but the context
    digest remains in its scope to prevent coalescing changed qualifications.
    """
    passages = []
    units = _authored_units(document, kind)
    context_digest = None
    for unit_index, (pointer, unit, role) in enumerate(units):
        raw = json.dumps(unit, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2).encode("utf-8")
        if role == "owner_context":
            context_digest = digest(raw)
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
            location = {"json_pointer": pointer, "semantic_unit": unit_index,
                "semantic_unit_sha256": digest(raw), "unit_role": role,
                "fragment_index": fragment, "fragment_count": len(chunks),
                "unit_utf8_start": start, "unit_utf8_end": end}
            qualifications = (["fragment_of_complete_authored_unit_read_full_record_before_reliance"] if len(chunks) > 1 else [])
            if role in ("authored_entry", "navigation"):
                location["owner_context_ref"] = {"semantic_unit": 0, "semantic_unit_sha256": context_digest}
                qualifications.append("linked_owner_context_required_before_mathematical_reliance")
            elif role == "owner_context":
                qualifications.append("shared_owner_context_not_a_standalone_authored_result")
            passages.append({"passage_id": f"unit-{unit_index}-part-{fragment}", "ordinal": len(passages),
                "text": raw[start:end].decode("utf-8"), "representation": representation,
                "location": location,
                "extraction_recipe": RECIPE,
                "qualifications": qualifications})
    return passages
