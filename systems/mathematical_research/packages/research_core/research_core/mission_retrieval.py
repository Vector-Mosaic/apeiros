"""Read-only root discovery over existing owner revisions and journal facts.

Collection cursors retain an immutable first-page cut, not a database session.
The live Executive authority is checked independently on every call. Proof
attention instead pins its exact live projection: its mutable binding is not
misrepresented as historical state. Neither mechanism creates research state.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from .json_support import canonical_json_bytes
from .research_model import deep_thaw
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId
from .workspace_store import RawCaptureArtifactUnavailableError, StaleCommandError, WorkspaceIntegrityError


OWNER_KINDS = ("mission", "strategy", "branch", "candidate", "context", "evidence", "session")
_FAMILIES = {"branches": "branch", "candidates": "candidate", "strategies": "strategy", "contexts": "context", "evidence": "evidence", "capture_annotations": "capture-annotation"}
_ARRAY_FILTERS = {"kinds", "fields", "relations", "hook_classes", "owner_kinds", "epoch_ids", "thread_ids", "capture_kinds", "origin_epoch_states", "late_classifications"}


def _error(code: str, message: str) -> None:
    from .mission_interface import MissionInterfaceError
    raise MissionInterfaceError(code, message)


def _handle(kind: str, identity: str, revision: int | None = None) -> str:
    return f"{kind}:{identity}" + ("" if revision is None else f"@{revision}")


def _ref_handle(reference: Mapping[str, Any]) -> str:
    return _handle(str(reference["kind"]), str(reference["identity"]), int(reference["revision"]))


def _checkpoint(service: Any, checkpoint_id: str | None = None) -> Mapping[str, Any] | None:
    checkpoint = service._store.read_continuation_checkpoint(
        **({"latest_mission_id": service._mission_id} if checkpoint_id is None else {"checkpoint_id": checkpoint_id})
    )
    if checkpoint is not None and checkpoint["mission_id"] != service._mission_id:
        _error("mission_retrieval_wrong_mission", "The selected checkpoint belongs to another Mission.")
    if checkpoint_id is not None and checkpoint is None:
        _error("mission_retrieval_not_found", "The selected checkpoint is absent.")
    return checkpoint


def _retirements(facts: Mapping[str, Any]) -> dict[tuple[str, str], tuple[int, Mapping[str, Any]]]:
    return {
        (str(row["kind"]), str(row["object_id"])): (int(event["project_commit"]), row)
        for event in facts["post_cut_transitions"] for row in event["retired_heads"]
    }


def _head_selectors(facts: Mapping[str, Any], cut: int) -> list[tuple[str, str, int]]:
    """Reconstruct heads at a fixed cut; retained inert history is never a head."""
    selected: dict[tuple[str, str], int] = {}
    for row in facts["head_history"]:
        revisions = [value for value in row["revisions"] if int(value["project_commit"]) <= cut]
        if revisions:
            selected[(str(row["kind"]), str(row["identity"]))] = int(revisions[-1]["revision"])
    for key, (retired_at, row) in _retirements(facts).items():
        if retired_at <= cut:
            selected.pop(key, None)
        else:
            # The journal-authenticated retirement names the exact formerly
            # current revision. Select its history, not every retained record.
            history = [item for item in facts["retained_history"] if
                       _FAMILIES.get(str(item["source_family"])) == key[0]
                       and item["identity"] == key[1] and int(item["project_commit"]) <= cut]
            if history:
                selected[key] = max(int(item["revision"]) for item in history)
    for item in facts["retained_history"]:
        if item["source_family"] == "capture_annotations" and int(item["project_commit"]) <= cut:
            key = ("capture-annotation", str(item["identity"]))
            selected[key] = max(selected.get(key, 0), int(item["revision"]))
    return [(kind, identity, revision) for (kind, identity), revision in sorted(selected.items())]


def _owner(service: Any, kind: str, identity: str, revision: int | None) -> Mapping[str, Any] | None:
    if kind == "capture-annotation":
        row = service._store.read_capture_scope_annotation(identity, revision=revision)
        capture = service._store.read_raw_capture(str(row["capture_id"]))
        if capture["record"]["mission_id"] != service._mission_id:
            return None
        return {"document": deep_thaw(row), "reference": {"kind": kind, "identity": identity, "revision": row["revision"], "payload_sha256": row["payload_digest"]}}
    if kind not in OWNER_KINDS:
        return None
    if kind == "evidence":
        if revision is None:
            row = service._store.read_evidence_meaning_revision(identity)
            revision = int(row["record"]["revision"])
    elif revision is None:
        object_id = TypedWorkspaceId(IdentityKind(kind), identity)
        stored = service._store.get_head(object_id)
        if stored is None:
            return None
        revision = int(stored.reference.revision)
    assert revision is not None
    owner = service._read_recovery_owner_revision(kind=kind, identity=identity, revision=revision)
    return owner if owner["mission_id"] == service._mission_id else None


def _semantic_document(kind: str, document: Mapping[str, Any]) -> dict[str, Any]:
    from .executive_orientation import semantic_owner_document
    return semantic_owner_document(kind, document)


def _exact_read(service: Any, requested: str) -> dict[str, Any]:
    kind, identity, revision = service._parse_retrieval_id(requested)
    try:
        if kind in OWNER_KINDS or kind == "capture-annotation":
            if kind == "strategy":
                from .mission_frontier import read_strategy_revision
                from .mission_interface import _formal_request_projection
                exact_strategy = read_strategy_revision(
                    service._store,
                    mission_id=service._mission_id,
                    strategy_id=identity,
                    revision=revision,
                )
                owner = {
                    "reference": deep_thaw(exact_strategy.to_reference()),
                    "document": deep_thaw(exact_strategy.record.document),
                }
                document = _semantic_document(kind, owner["document"])
                document["formal_requests"] = _formal_request_projection(
                    exact_strategy
                )
            else:
                owner = _owner(service, kind, identity, revision)
                document = (
                    None
                    if owner is None
                    else _semantic_document(kind, owner["document"])
                )
            item = None if owner is None else {
                "id": _ref_handle(owner["reference"]), "kind": kind, "title": identity,
                "readable_content": canonical_json_bytes(document).decode("utf-8"),
                "completeness": "complete_declared_semantic_projection", "trust_class": "semantic_owner_projection",
            }
        else:
            item = service._direct_readable_item(requested)
            if item is not None:
                item = {**deep_thaw(item), "completeness": "complete" if kind == "capture-artifact" else "structured_view", "trust_class": "untrusted_raw_material" if kind == "capture-artifact" else "custody_descriptor"}
        if item is None:
            return {"requested_id": requested, "status": "not_found", "reason": "not_found_in_mission", "correction": "Select an exact handle from this Mission's bounded discovery."}
        return {"requested_id": requested, "status": "readable", **item}
    except RawCaptureArtifactUnavailableError as exc:
        return {"requested_id": requested, "status": "unavailable", "reason": str(exc.disposition), "correction": "This exact artifact is unavailable; keep its dependent decision unresolved and select other available material deliberately."}
    except (StaleCommandError, LookupError):
        return {"requested_id": requested, "status": "not_found", "reason": "not_found_in_mission", "correction": "Select an exact handle from this Mission's bounded discovery."}


def change_descriptors_in_snapshot(service: Any, facts: Mapping[str, Any] | None = None, *, cut: int | None = None, baseline: int | None = None) -> list[dict[str, Any]]:
    """Identity event counts/descriptors from validated history, including retirement."""
    facts = facts if facts is not None else service._store.read_direct_recovery_facts(cut_project_commit=None)
    cut = int(facts["observed_project_commit"]) if cut is None else cut
    if baseline is None:
        checkpoint = _checkpoint(service)
        if checkpoint is None:
            return []
        baseline = int(checkpoint["project_commit_no"])
    before = {(kind, identity): rev for kind, identity, rev in _head_selectors(facts, baseline)}
    after = {(kind, identity): rev for kind, identity, rev in _head_selectors(facts, cut)}
    events: dict[tuple[str, str], set[str]] = {}
    for event in facts["post_cut_transitions"]:
        if not baseline < int(event["project_commit"]) <= cut:
            continue
        for row in event["head_changes"]:
            key = (str(row["kind"]), str(row["identity"]))
            events.setdefault(key, set()).add("new" if int(row["revision"]) == 1 else "advanced")
        for row in event["evidence_head_advances"]:
            key = ("evidence", str(row["identity"]))
            events.setdefault(key, set()).add("new" if int(row["revision"]) == 1 else "advanced")
        for row in event["retired_heads"]:
            events.setdefault((str(row["kind"]), str(row["object_id"])), set()).add("retired")
    result = []
    for (kind, identity), changes in sorted(events.items()):
        if kind not in OWNER_KINDS:
            continue
        revision = after.get((kind, identity), before.get((kind, identity)))
        if revision is None:
            retired = _retirements(facts).get((kind, identity))
            revision = None if retired is None else int(retired[1]["revision"])
        owner = None if revision is None else _owner(service, kind, identity, revision)
        if owner is None or owner.get("recovery_internal") is not None:
            continue
        result.append({"kind": kind, "id": _handle(kind, identity),
                       "before_handle": None if (kind, identity) not in before else _handle(kind, identity, before[(kind, identity)]),
                       "current_handle": None if (kind, identity) not in after else _handle(kind, identity, after[(kind, identity)]),
                       "changes": [value for value in ("new", "advanced", "retired") if value in changes]})
    return result


def _owners(service: Any, facts: Mapping[str, Any], cut: int, kinds: set[str]) -> Iterator[Mapping[str, Any]]:
    for kind, identity, revision in _head_selectors(facts, cut):
        if kind in kinds:
            owner = _owner(service, kind, identity, revision)
            if owner is not None and owner.get("recovery_internal") is None:
                yield owner


def _coverage(service: Any, facts: Mapping[str, Any], cut: int) -> set[tuple[str, int]]:
    covered: set[tuple[str, int]] = set()
    for owner in _owners(service, facts, cut, {"evidence", "capture-annotation"}):
        document = owner["document"]
        if owner["reference"]["kind"] == "evidence":
            for source in document.get("sources", ()):
                if service._declares_complete_capture_artifact(source["exact_scope"]):
                    covered.add((str(source["capture_id"]), int(source["artifact_ordinal"])))
        else:
            scope = document["exact_scope"]
            if document["lifecycle"] == "active" and service._declares_complete_capture_artifact(scope) and isinstance(scope.get("artifact_ordinal"), int):
                covered.add((str(document["capture_id"]), int(scope["artifact_ordinal"])))
    return covered


def _captures(service: Any, facts: Mapping[str, Any], cut: int, checkpoint: Mapping[str, Any] | None) -> Iterator[dict[str, Any]]:
    from .executive_orientation import failed_output_is_relevant
    baseline = 0 if checkpoint is None else int(checkpoint["project_commit_no"])
    covered = _coverage(service, facts, cut)
    terminals = {str(row["executive_epoch_id"]): row for row in facts["terminal_epochs"] if row["mission_id"] == service._mission_id and int(row["project_commit"]) <= cut}
    for origin in sorted(facts["raw_capture_origins"], key=lambda row: str(row["capture_id"])):
        if origin["mission_id"] != service._mission_id or int(origin["project_commit"]) > cut:
            continue
        capture_id = str(origin["capture_id"])
        capture = service._store.read_raw_capture(capture_id)
        record = capture["record"]
        epoch = origin["executive_epoch_id"]
        terminal = terminals.get(str(epoch))
        terminal_kind = None if terminal is None else str(terminal["terminal_kind"])
        terminal_commit = None if terminal is None else int(terminal["project_commit"])
        late = ("unbound_to_epoch" if epoch is None else "epoch_not_terminal" if terminal is None else
                "at_or_before_terminal" if int(origin["project_commit"]) <= terminal_commit else
                "after_failed_terminal" if terminal_kind == "failed_before_checkpoint" else "after_checkpoint_terminal")
        artifacts = [{"handle": f"capture-artifact:{capture_id}#{item['ordinal']}", "ordinal": int(item["ordinal"]),
                      "role": str(item["role"]), "logical_name": str(item["logical_name"]),
                      "pending": (capture_id, int(item["ordinal"])) not in covered} for item in capture["artifacts"]]
        pending = any(item["pending"] for item in artifacts)
        lineage = service._native_capture_lineage(record)
        root_thread = record.get("provenance", {}).get("root_thread_id")
        if isinstance(root_thread, str) and root_thread:
            lineage = {**(lineage or {}), "root_thread_id": root_thread}
        yield {"id": _handle("capture", capture_id), "kind": "capture", "title": str(record["assignment_id"]),
               "capture_kind": str(origin["capture_kind"]), "origin_epoch_id": epoch,
               "origin_epoch_state": terminal_kind or ("unbound_to_epoch" if epoch is None else "epoch_not_terminal"),
               "late_classification": late, "cut_relation": "no_checkpoint" if checkpoint is None else "at_or_before_latest_checkpoint" if int(origin["project_commit"]) <= baseline else "after_latest_checkpoint",
               "pending_state": "current_pending" if pending else "fully_covered", "native_lineage": lineage,
               "artifacts": artifacts, "failed_interval_or_late_output": failed_output_is_relevant(
                   capture_kind=str(origin["capture_kind"]), origin_commit=int(origin["project_commit"]),
                   terminal_kind=terminal_kind, terminal_commit=terminal_commit, baseline_commit=baseline, pending=pending),
               "trust_class": "custody_descriptor", "completeness": "descriptor"}


def _normalized(selection: Mapping[str, Any]) -> dict[str, Any]:
    result = {key: deep_thaw(value) for key, value in selection.items() if key != "cursor"}
    result.setdefault("page_size", 25)
    for key in _ARRAY_FILTERS & result.keys():
        result[key] = sorted(result[key])
    mode = result["mode"]
    if mode in {"search", "inventory", "changes_since_checkpoint"}:
        result.setdefault("kinds", list(OWNER_KINDS) + (["capture", "capture-annotation"] if mode == "search" else []))
        result["kinds"] = sorted(result["kinds"])
    if mode == "search":
        result.setdefault("fields", ["content", "id", "title"])
    if mode == "changes_since_checkpoint":
        result.setdefault("relations", ["advanced", "new", "retired"])
    if mode == "hooks":
        result.setdefault("hook_classes", ["recombination", "reconsideration", "revival", "reversal", "unresolved"])
        result.setdefault("owner_kinds", sorted(OWNER_KINDS))
        result.setdefault("strategy_relation", "any")
    if mode == "captures":
        for key, default in (("view", "all"), ("cut_relation", "any"), ("pending_state", "any")):
            result.setdefault(key, default)
    return result


def _search_fields(service: Any, owner: Mapping[str, Any], fields: list[str]) -> dict[str, str]:
    reference = owner["reference"]
    values = {"id": _ref_handle(reference), "title": str(reference["identity"])}
    if "content" in fields:
        values["content"] = canonical_json_bytes(_semantic_document(str(reference["kind"]), owner["document"])).decode("utf-8")
    if "relationships" in fields:
        values["relationships"] = canonical_json_bytes([{"id": _handle(str(ref["kind"]), str(ref["identity"])), "revision": ref["revision"]} for ref in service._exact_references_in(owner["document"])]).decode("utf-8")
    return values


def _discovery(service: Any, selection: Mapping[str, Any], facts: Mapping[str, Any], cut: int, checkpoint: Mapping[str, Any] | None) -> Iterator[dict[str, Any]]:
    mode = selection["mode"]
    kinds = set(selection["kinds"])
    query = str(selection.get("query", "")).casefold()
    fields = list(selection.get("fields", ()))
    for owner in _owners(service, facts, cut, kinds):
        ref = owner["reference"]
        item = {"id": _ref_handle(ref), "kind": str(ref["kind"]), "title": str(ref["identity"]), "completeness": "descriptor", "trust_class": "semantic_owner_descriptor"}
        if mode == "search":
            values = _search_fields(service, owner, fields)
            matched = [field for field in fields if query in values.get(field, "").casefold()]
            if not matched:
                continue
            field = matched[0]
            value = values[field]
            offset = value.casefold().find(query)
            item.update({"preview": value[max(0, offset - 100):offset + len(query) + 200], "completeness": "preview", "match_provenance": [{"field": key, "query": selection["query"]} for key in matched]})
        yield item
    if "capture" in kinds:
        for item in _captures(service, facts, cut, checkpoint):
            if mode == "search":
                # Metadata and explicit lineage only: never fetch a raw body.
                values = {"id": item["id"], "title": item["title"], "content": canonical_json_bytes(item).decode("utf-8"), "relationships": canonical_json_bytes(item["native_lineage"]).decode("utf-8")}
                matched = [field for field in fields if query in values[field].casefold()]
                if not matched:
                    continue
                item["match_provenance"] = [{"field": field, "query": selection["query"]} for field in matched]
            yield item


def _checkpoint_items(service: Any, checkpoint: Mapping[str, Any] | None, section: str) -> Iterator[dict[str, Any]]:
    if checkpoint is None:
        return
    document = checkpoint["document"]
    if document["schema_version"] == 1:
        sections = {
            field: document[field]
            for field in (
                "transitive_owner_refs",
                "causal_pointers",
                "unresolved_pointers",
                "pending_capture_locators",
            )
        }
    elif section == "unresolved_pointers":
        # Compact v2 carries this operative set directly.  The other sections
        # are explicit historical reconstructions and are materialized only
        # when the caller actually selects one of them (or their summary).
        sections = {"unresolved_pointers": document["unresolved_pointers"]}
    else:
        sections = service._store.materialize_continuation_checkpoint_sections(
            checkpoint,
            recovery_facts=service._store.read_direct_recovery_facts(
                cut_project_commit=int(checkpoint["project_commit_no"])
            ),
        )
    if section == "summary":
        yield {"checkpoint_id": checkpoint["checkpoint_id"], "mission_root_handle": _ref_handle(document["mission_root"]), "strategy_root_handle": _ref_handle(document["strategy_root"]),
               "predecessor_checkpoint_id": None if document["predecessor_checkpoint"] is None else document["predecessor_checkpoint"]["checkpoint_id"],
               "counts": {field: len(sections[field]) for field in ("transitive_owner_refs", "causal_pointers", "unresolved_pointers", "pending_capture_locators")}}
    elif section == "transitive_owner_refs":
        for ref in sections[section]:
            yield {"id": _handle(str(ref["kind"]), str(ref["identity"])), "revision": int(ref["revision"]), "handle": _ref_handle(ref)}
    elif section in {"causal_pointers", "unresolved_pointers"}:
        for item in sections[section]:
            yield {"owner_handle": _ref_handle(item["owner_ref"]), "json_pointer": item["json_pointer"]}
    else:
        for item in sections[section]:
            capture_id = str(item["capture_id"])
            capture = service._store.read_raw_capture(capture_id)
            if capture["record"]["mission_id"] != service._mission_id:
                raise WorkspaceIntegrityError("Checkpoint Capture belongs to another Mission")
            ordinal = int(item["artifact_ordinal"])
            artifact = next((value for value in capture["artifacts"] if int(value["ordinal"]) == ordinal), None)
            if artifact is None:
                raise WorkspaceIntegrityError("Checkpoint artifact custody is absent")
            yield {"capture_handle": _handle("capture", capture_id), "artifact_handle": f"capture-artifact:{capture_id}#{ordinal}", "role": str(artifact["role"]), "logical_name": str(artifact["logical_name"])}


def _hooks(service: Any, selection: Mapping[str, Any], facts: Mapping[str, Any], cut: int) -> Iterator[dict[str, Any]]:
    from .executive_orientation import strategy_connections
    selected = list(_owners(service, facts, cut, {"mission", "strategy"}))
    mission = next(item for item in selected if item["reference"]["kind"] == "mission" and item["reference"]["identity"] == service._mission_id)
    strategies = set(mission["document"]["strategy_ids"])
    current = [item for item in selected if item["reference"]["kind"] == "strategy" and item["reference"]["identity"] in strategies]
    if len(current) != 1:
        raise WorkspaceIntegrityError("Root hook query requires one current Mission Strategy")
    connections = strategy_connections(current[0]["document"])
    for owner in _owners(service, facts, cut, set(selection["owner_kinds"])):
        ref = owner["reference"]
        key = (str(ref["kind"]), str(ref["identity"]), int(ref["revision"]), str(ref["payload_sha256"]))
        links = connections.get(key, [])
        if selection["strategy_relation"] == "directly_referenced" and not links or selection["strategy_relation"] == "not_directly_referenced" and links:
            continue
        # Reuse the accepted authored-field selector with a one-owner input;
        # never build global panorama or infer hooks from prose.
        buckets = service._recovery_authored_hooks({(key[0], key[1]): owner}, checkpoint_unresolved=(), candidate_a1_by_evidence={})
        projected = _semantic_document(key[0], owner["document"])
        for hook_class in selection["hook_classes"]:
            for item in buckets[hook_class]:
                value: Any = projected
                for encoded in str(item["json_pointer"])[1:].split("/"):
                    token = encoded.replace("~1", "/").replace("~0", "~")
                    value = value[int(token)] if isinstance(value, list) else value[token]
                value = deep_thaw(value)
                if selection.get("query", "").casefold() not in canonical_json_bytes(value).decode("utf-8").casefold():
                    continue
                yield {"hook_class": hook_class, "owner_handle": item["retrieval_handle"], "semantic_field": item["semantic_field"], "json_pointer": item["json_pointer"], "value": value, "strategy_connections": deep_thaw(links)}


def _filtered_captures(service: Any, selection: Mapping[str, Any], facts: Mapping[str, Any], cut: int, checkpoint: Mapping[str, Any] | None) -> Iterator[dict[str, Any]]:
    for item in _captures(service, facts, cut, checkpoint):
        if selection["view"] == "failed_interval_or_late_output" and not item["failed_interval_or_late_output"]:
            continue
        if any(key in selection and item[field] not in selection[key] for key, field in (("epoch_ids", "origin_epoch_id"), ("capture_kinds", "capture_kind"), ("origin_epoch_states", "origin_epoch_state"), ("late_classifications", "late_classification"))):
            continue
        if any(selection[key] != "any" and item[key] != selection[key] for key in ("cut_relation", "pending_state")):
            continue
        lineage = item["native_lineage"] or {}
        if "thread_ids" in selection and not set(selection["thread_ids"]) & set(lineage.values()):
            continue
        if selection.get("query", "").casefold() not in canonical_json_bytes(item).decode("utf-8").casefold():
            continue
        yield item


def root_retrieve(service: Any, selection: Mapping[str, Any], *, executive_epoch_id: str, root_query_context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute a validated model query under one read snapshot, with live authority."""
    mode = str(selection["mode"])
    if root_query_context is not None and (not isinstance(root_query_context, Mapping) or set(root_query_context) != {"cursor_mac_key"} or not isinstance(root_query_context["cursor_mac_key"], str) or re.fullmatch(r"[0-9a-f]{64}", root_query_context["cursor_mac_key"]) is None):
        _error("mission_retrieval_context_invalid", "The private root query context is invalid.")
    key = None if root_query_context is None else str(root_query_context["cursor_mac_key"])
    with service._store.direct_recovery_read_scope():
        authority = service._direct_epoch_authority(executive_epoch_id)
        if authority is None:
            _error("executive_epoch_unavailable", "No current Executive Epoch authorizes retrieval.")
        if mode == "read":
            return {"mode": mode, "purpose": selection["purpose"], "scope": {"basis": "exact_selection", "checkpoint_id": None, "selection": deep_thaw(selection)}, "completeness": "exhausted", "state": "present", "items": [_exact_read(service, value) for value in selection["ids"]], "next_cursor": None}
        query = _normalized(selection)
        cut = int(service._store.read_metadata()["current_project_commit"])
        checkpoint = _checkpoint(service, selection.get("checkpoint_id"))
        checkpoint_id = None if checkpoint is None else str(checkpoint["checkpoint_id"])
        cursor = selection.get("cursor")
        token = None
        if cursor is not None:
            if key is None:
                _error("mission_retrieval_context_required", "Root pagination requires its private Host signing context.")
            try:
                envelope = json.loads(base64.urlsafe_b64decode(str(cursor) + "=" * (-len(str(cursor)) % 4)))
                if set(envelope) != {"cut", "checkpoint_id", "token"} or type(envelope["cut"]) is not int or not 0 <= envelope["cut"] <= cut:
                    raise ValueError()
                cut = envelope["cut"]
                checkpoint_id = envelope["checkpoint_id"]
                if checkpoint_id is not None and not isinstance(checkpoint_id, str):
                    raise ValueError()
                checkpoint = None if checkpoint_id is None else _checkpoint(service, checkpoint_id)
                token = envelope["token"]
            except (ValueError, TypeError, KeyError, UnicodeError):
                _error("mission_retrieval_cursor_invalid", "The root query cursor is malformed or stale; refresh this query.")
        basis = "immutable_checkpoint" if mode == "checkpoint" else "current_at_first_page"
        proof = None
        proof_fingerprint = None
        if mode == "proof_attention":
            from .executive_orientation import proof_attention_in_snapshot
            proof = proof_attention_in_snapshot(service)
            proof_fingerprint = hashlib.sha256(canonical_json_bytes(proof)).hexdigest()
            basis = "live_proof_attention"
        scope = {"mission_id": service._mission_id, "epoch_id": authority.executive_epoch_id, "root_thread_id": authority.goal_thread_id,
                 "bound_event_digest": authority.bound_event_digest, "mission_root": deep_thaw(authority.mission_root),
                 "query": query, "cut": cut, "checkpoint_id": checkpoint_id, "proof_fingerprint": proof_fingerprint}
        position = 0
        if token is not None:
            try:
                position = service._store.read_historical_read_cursor(token, grant_id="root-query:" + key, scope=scope)
            except (ValueError, TypeError):
                _error("mission_retrieval_cursor_invalid", "The root query cursor no longer matches this exact query, authority or signing generation.")
        if mode in {"search", "inventory"}:
            facts = service._store.read_direct_recovery_facts(
                cut_project_commit=None
            )
            rows = _discovery(service, query, facts, cut, checkpoint)
        elif mode == "checkpoint":
            rows = _checkpoint_items(service, checkpoint, str(query["section"]))
        elif mode == "changes_since_checkpoint":
            facts = service._store.read_direct_recovery_facts(
                cut_project_commit=None
            )
            changes = [] if checkpoint is None else change_descriptors_in_snapshot(service, facts, cut=cut, baseline=int(checkpoint["project_commit_no"]))
            rows = (row for row in changes if row["kind"] in query["kinds"] and set(row["changes"]) & set(query["relations"]))
        elif mode == "hooks":
            facts = service._store.read_direct_recovery_facts(
                cut_project_commit=None
            )
            rows = _hooks(service, query, facts, cut)
        elif mode == "captures":
            facts = service._store.read_direct_recovery_facts(
                cut_project_commit=None
            )
            rows = _filtered_captures(service, query, facts, cut, checkpoint)
        else:
            rows = iter(proof["open_candidate_a1"])
        page = []
        more = False
        for index, row in enumerate(rows):
            if index < position:
                continue
            if len(page) == query["page_size"]:
                more = True
                break
            page.append(deep_thaw(row))
        next_cursor = None
        if more:
            if key is None:
                _error("mission_retrieval_context_required", "Root pagination requires its private Host signing context.")
            sealed = service._store.issue_historical_read_cursor(grant_id="root-query:" + key, scope=scope, position=position + len(page))
            next_cursor = base64.urlsafe_b64encode(canonical_json_bytes({"cut": cut, "checkpoint_id": checkpoint_id, "token": sealed})).decode("ascii").rstrip("=")
        result = {"mode": mode, "purpose": query["purpose"], "scope": {"basis": basis, "checkpoint_id": checkpoint_id, "selection": query},
                  "completeness": "page" if more else "exhausted", "state": "no_checkpoint" if checkpoint is None and mode in {"checkpoint", "changes_since_checkpoint"} else "present" if page else "none",
                  "items": page, "next_cursor": next_cursor}
        if proof is not None:
            result["admitted_result"] = deep_thaw(proof["admitted_result"])
        return result
