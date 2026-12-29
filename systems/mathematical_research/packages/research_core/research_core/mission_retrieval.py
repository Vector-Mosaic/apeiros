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
from contextlib import ExitStack
from typing import Any

from .json_support import canonical_json_bytes
from .operation_timing import operation_timing_stage
from .mission_operation_contract import HISTORICAL_RETRIEVE_MODES, HISTORICAL_SOURCE_FAMILIES
from .research_model import deep_thaw
from .workspace_schema import IdentityKind, TypedWorkspaceId
from .workspace_store import (
    RawCaptureArtifactUnavailableError,
    StaleCommandError,
    WorkspaceIntegrityError,
    _OrdinarySecurityDispositionError,
    _ROOT_HOOK_FIELD_CLASSES,
)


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


@operation_timing_stage("history_checkpoint")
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


def _owner(
    service: Any,
    kind: str,
    identity: str,
    revision: int | None,
    *,
    include_evidence_sources: bool = False,
    source_project_commit: int | None = None,
    indexed_owners: dict[str, Mapping[str, Any]] | None = None,
) -> Mapping[str, Any] | None:
    if source_project_commit is not None:
        indexed = service._store.read_indexed_observation_owner(
            mission_id=service._mission_id, kind=kind, identity=identity,
            revision=revision, source_project_commit=source_project_commit,
        )
        if indexed is None:
            return None
        selected = indexed["owner"]
        if kind == "session" or (kind == "evidence" and include_evidence_sources):
            # Keep the formal Session owner and separately journaled Evidence
            # source relations. Their exact revision was selected at the cut;
            # neither read may substitute today's head or another payload.
            owner = _owner(service, kind, identity, int(selected["reference"]["revision"]),
                           include_evidence_sources=include_evidence_sources)
            if owner is None or owner["reference"] != selected["reference"]:
                raise WorkspaceIntegrityError("cut-selected owner differs from its exact domain read")
            selected = owner
        if indexed_owners is not None:
            indexed_owners[_ref_handle(selected["reference"])] = indexed
        return selected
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
    owner = service._read_recovery_owner_revision(
        kind=kind,
        identity=identity,
        revision=revision,
        **({"include_evidence_sources": True} if include_evidence_sources else {}),
    )
    return owner if owner["mission_id"] == service._mission_id else None


def _semantic_document(kind: str, document: Mapping[str, Any]) -> dict[str, Any]:
    from .executive_orientation import semantic_owner_document
    return semantic_owner_document(kind, document)


def evidence_source_navigation(sources: Any) -> dict[str, Any]:
    """Project already authenticated revision-owned source relations, not bytes."""
    return {
        "schema_version": "mathematical_research.evidence_source_navigation.v1",
        "relation": "recorded_capture_scopes",
        "items": [
            {"ordinal": int(source["source_ordinal"]),
             "handle": f"capture-artifact:{source['capture_id']}#{source['artifact_ordinal']}",
             "exact_scope": deep_thaw(source["exact_scope"])}
            for source in sources
        ],
    }


_CANDIDATE_LINK_PAGE_SIZE = 8


def _candidate_link_notices(service: Any, handle: str, cut: int) -> dict[str, Any]:
    from .candidate_a1_triage import CandidateA1Ref
    from .candidate_revision import candidate_requires_a1

    _, identity, revision = service._parse_retrieval_id(handle)
    target = {"id": "candidate:" + identity, "revision": revision}
    # This prefix covers all genealogy kinds in the canonical typed projection.
    # Most Candidates have no incoming links and need just one indexed probe.
    prefix = canonical_json_bytes({"candidate_ref": target}).decode("utf-8")[:-1] + ',"relation":'
    search = dict(mission_id=service._mission_id, projection_variant="root",
                  kinds=("candidate",), fields=("content",), source_project_commit=cut,
                  after=None, page_size=_CANDIDATE_LINK_PAGE_SIZE)
    first = service._store.read_owner_content_search_page(**search, query=prefix, revision_scope="retained_history")
    if not first["items"] and not first["has_more"]:
        return {}
    notices = {}
    heads = {}
    for kind, field in (("repair_of", "linked_repair_candidates"),
                        ("successor_of", "linked_complete_target_successors")):
        relation = {"candidate_ref": target, "relation": kind}
        marker = canonical_json_bytes(relation).decode("utf-8")
        # Keep each list bounded independently. Obsolete revisions and other
        # genealogy kinds must not crowd current repairs out of the first page.
        page = (service._store.read_owner_content_search_page(**search, query=marker, revision_scope="current_at_cut")
                if first["has_more"] else first)
        handles = []
        for match in page["items"]:
            ref = match["reference"]
            linked_id = ref["identity"]
            if linked_id not in heads:
                current = _owner(service, "candidate", linked_id, None, source_project_commit=cut)
                if current is None:
                    heads[linked_id] = None
                else:
                    document = current["document"]
                    genealogy = _semantic_document("candidate", {"genealogy": document.get("genealogy", [])})
                    heads[linked_id] = (current["reference"], genealogy["genealogy"], candidate_requires_a1(document))
            head = heads[linked_id]
            if head is None or head[0] != ref or relation not in head[1]:
                continue
            if kind == "successor_of" and not head[2]:
                continue
            handles.append((_ref_handle(ref), match["source_origin_project_commit"]))
        if not handles and not page["has_more"]:
            continue
        purpose = "Find Candidates linking this exact revision as a repair."
        if kind == "successor_of":
            original = _owner(service, "candidate", identity, revision, source_project_commit=cut)
            if original is None or not candidate_requires_a1(original["document"]):
                continue
            finding = service._store.read_candidate_a1_closed_finding(
                CandidateA1Ref(service._mission_id, identity, revision, original["reference"]["payload_sha256"]),
                as_of_project_commit=cut,
            )
            if finding is None:
                continue
            handles = [(h, origin) for h, origin in handles if origin > finding["project_commit"]]
            if not handles and not page["has_more"]:
                continue
            purpose = "Find successor links and check which complete-target revisions postdate the closed finding."
        notice = {"as_of_project_commit": cut, "handles": [h for h, _ in handles]}
        if page["has_more"]:
            notice["search"] = {"mode": "search", "purpose": purpose, "kinds": ["candidate"],
                                "fields": ["content"], "query": marker}
        notices[field] = notice
    return notices


def working_record_navigation(service: Any, handle: str, *, cut: int, cache: dict,
                              known_current: bool = False) -> dict[str, Any]:
    """Add navigation for an authenticated exact working record at the reader's cut."""
    key = ("working_record_navigation", cut, handle)
    if key in cache:
        return cache[key]
    kind, identity, revision = service._parse_retrieval_id(handle)
    if kind not in {"evidence", "candidate"} or revision is None:
        raise ValueError("Working record navigation requires exact Evidence or Candidate")
    notices = _candidate_link_notices(service, handle, cut) if kind == "candidate" else {}
    if not known_current:
        head_key = ("working_record_head", cut, kind, identity)
        if head_key not in cache:
            head = _owner(service, kind, identity, None, source_project_commit=cut)
            cache[head_key] = head["reference"] if head is not None else None
        head_ref = cache[head_key]
        if head_ref is not None and head_ref["revision"] > revision:
            notices["newer_revision"] = {"as_of_project_commit": cut, "handle": _ref_handle(head_ref)}
    cache[key] = notices
    return notices


@operation_timing_stage("read_navigation")
def _attach_working_record_navigation(service: Any, items: list, *, cut: int, known_current: bool = False) -> None:
    """Keep current working relationships outside the original content and search match."""
    records = [item for item in items if item.get("kind") in {"evidence", "candidate"} and item.get("id")]
    if not records or service._store.read_metadata()["schema_version"] not in {12, 13}:
        return
    cache: dict = {}
    for item in records:
        request_selected_head = item.get("requested_id") == item["id"].rsplit("@", 1)[0]
        item.update(working_record_navigation(service, item["id"], cut=cut, cache=cache,
                                              known_current=known_current or request_selected_head))


def _display_context_ground_citations(
    service: Any, document: dict[str, Any], *, indexed_cut: int | None, heads: dict[str, int | None],
) -> None:
    """Keep the citation with the reason even when a worker selects only the why string."""
    for ground in document.get("indispensable_ground", ()):
        source_id = ground["reference"]["id"]
        revision = ground["reference"]["revision"]
        citation = f"Cited: {source_id}@{revision}"
        kind, _, identity = source_id.partition(":")
        if indexed_cut is not None and (kind in OWNER_KINDS or kind == "capture-annotation"):
            if source_id not in heads:
                selected = service._store.read_indexed_observation_reference(
                    mission_id=service._mission_id, kind=kind, identity=identity, source_project_commit=indexed_cut,
                )
                heads[source_id] = selected[0]["revision"] if selected is not None else None
            head_revision = heads[source_id]
            if head_revision is not None and head_revision > revision:
                citation += f" | Newer at this read: {source_id}@{head_revision}"
        ground["why"] += f"\n[{citation}]"


@operation_timing_stage("read_records")
def _ordinary_read_items(
    service: Any, handles: list[str], *, cut: int,
    indexed_owners: dict[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    indexed_cut = cut if service._store.read_metadata()["schema_version"] in {12, 13} else None
    heads: dict[str, int | None] = {}
    return [_exact_read(service, handle, source_project_commit=indexed_cut, canonical_cut=cut,
                        context_source_heads=heads, indexed_owners=indexed_owners) for handle in handles]


def _exact_read(
    service: Any, requested: str, *, source_project_commit: int | None = None,
    canonical_cut: int | None = None, include_publication_standing: bool = True,
    context_source_heads: dict[str, int | None] | None = None,
    indexed_owners: dict[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Optional output lets a reader derive links from the same authenticated owner.

    Consume that owner only after a readable outcome, within the held read.
    It is private Core data, never part of the scientific response.
    """
    from .mission_interface import _RetainedStrategyFormatUnavailable

    try:
        if requested.startswith("canonical:"):
            from .canonical_items import canonical_item_read
            if canonical_cut is None:
                canonical_cut = source_project_commit
            if canonical_cut is None:
                canonical_cut = int(service._store.read_root_retrieval_cut()["project_commit"])
            item = canonical_item_read(service, requested, cut=canonical_cut)
            if item is None:
                _error("mission_retrieval_invalid_handle", "The canonical mathematical item handle is malformed.")
            return item
        kind, identity, revision = service._parse_retrieval_id(requested)
        if kind in OWNER_KINDS or kind == "capture-annotation":
            if kind == "strategy":
                if source_project_commit is not None:
                    # The held schema12 cut authenticates the indexed origin,
                    # including retained root5 history. Do not rediscover that
                    # history through the generic Store revision proof or fall
                    # back to it when this index is absent or inconsistent.
                    indexed = service._store.read_indexed_observation_owner(
                        mission_id=service._mission_id, kind=kind,
                        identity=identity, revision=revision,
                        source_project_commit=source_project_commit,
                    )
                    if indexed is None:
                        raise StaleCommandError("Strategy is absent from this Mission")
                    selected = indexed["owner"]
                    reference = selected["reference"]
                    strategy_document, selected_revision, indexed_content = service._historical_strategy_from_stored(identity, {
                        "strategy_id": reference["identity"],
                        "mission_id": selected["mission_id"],
                        "revision": reference["revision"],
                        "payload": selected["document"],
                        "payload_digest": reference["payload_sha256"],
                        **selected["revision_provenance"],
                    })
                else:
                    strategy_document, selected_revision, indexed_content = service._read_historical_strategy(identity, revision)
                owner = {
                    "reference": {"kind": kind, "identity": identity, "revision": selected_revision},
                    "document": strategy_document,
                }
                document = service._historical_strategy_scientific_document(identity, strategy_document, indexed_content)
                if source_project_commit is not None and indexed_owners is not None:
                    indexed_owners[_ref_handle(reference)] = indexed
            else:
                owner = _owner(
                    service,
                    kind,
                    identity,
                    revision,
                    include_evidence_sources=kind == "evidence",
                    source_project_commit=source_project_commit,
                    indexed_owners=indexed_owners,
                )
                document = (
                    None
                    if owner is None
                    else _semantic_document(kind, owner["document"])
                )
                if (kind == "context" and owner is not None and context_source_heads is not None
                        and owner["document"].get("kind") == "first_class_context"):
                    _display_context_ground_citations(service, document, indexed_cut=source_project_commit,
                                                      heads=context_source_heads)
                if owner is not None and "evidence_sources" in owner:
                    assert document is not None
                    document["source_navigation"] = evidence_source_navigation(owner["evidence_sources"])
                if kind == "evidence" and include_publication_standing and owner is not None:
                    from .canonical_items import publication_status_for_evidence
                    assert document is not None
                    reference = owner["reference"]
                    status = publication_status_for_evidence(service, evidence_id=reference["identity"],
                        revision=reference["revision"], payload_sha256=reference["payload_sha256"],
                        cut=canonical_cut if canonical_cut is not None else source_project_commit)
                    if status is not None:
                        document["canonical_item"] = status
            item = None if owner is None else {
                "id": _ref_handle(owner["reference"]), "kind": kind, "title": identity,
                "readable_content": canonical_json_bytes(document).decode("utf-8"),
                "completeness": "complete_declared_semantic_projection", "trust_class": "semantic_owner_projection",
            }
        else:
            # Immutable Capture bytes retain current availability/security,
            # but their descriptor must already exist at the selected cut.
            source_family = {"capture": "captures", "capture-artifact": "capture_artifacts"}.get(kind)
            retained = (service._store.read_retained_history_record(
                source_family=source_family, identity=identity, revision=revision,
                cut_project_commit=source_project_commit,
            ) if source_project_commit is not None and source_family is not None else True)
            item = None if retained is None else service._direct_readable_item(requested)
            if item is not None:
                item = {**deep_thaw(item), "completeness": "complete" if kind == "capture-artifact" else "structured_view", "trust_class": "untrusted_raw_material" if kind == "capture-artifact" else "custody_descriptor"}
        if item is not None:
            return {"requested_id": requested, "status": "readable", **item}
    except RawCaptureArtifactUnavailableError as exc:
        return {"requested_id": requested, "status": "unavailable", "reason": str(exc.disposition), "correction": "This exact artifact is unavailable; keep its dependent decision unresolved and select other available material deliberately."}
    except _RetainedStrategyFormatUnavailable:
        return {"requested_id": requested, "status": "unavailable", "reason": "retained_format_unavailable", "correction": "This exact retained Strategy format is not supported by the scientific reader; keep its gap explicit without substituting the current Strategy."}
    except (StaleCommandError, LookupError) as exc:
        if isinstance(exc.__cause__, _OrdinarySecurityDispositionError):
            return {"requested_id": requested, "status": "unavailable", "reason": "security_disposed",
                    "correction": "The selected research or its supporting Evidence is unavailable for ordinary use. Keep the dependent judgment unresolved."}
        if requested.startswith("canonical:") and isinstance(exc, StaleCommandError):
            return {"requested_id": requested, "status": "unavailable", "reason": "canonical_basis_unavailable",
                    "correction": "The selected publication could not establish its required Evidence at this cut."}

    from .candidate_a1_triage import CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX
    from .complete_claim_admission import ADMISSION_RESERVED_PREFIXES
    from .intermediate_admission import INTERMEDIATE_RESERVED_PREFIXES

    correction = "Select an exact handle from this Mission's bounded discovery."
    if requested.startswith((*ADMISSION_RESERVED_PREFIXES, *INTERMEDIATE_RESERVED_PREFIXES,
                             CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX)):
        # Formal Evidence identities themselves begin with "evidence:". Only
        # suggest their typed handle if its exact record is readable at this
        # cut. A legitimate original selector always retains its own result.
        alternative = _exact_read(service, _handle("evidence", requested),
                                  source_project_commit=source_project_commit, canonical_cut=canonical_cut,
                                  include_publication_standing=include_publication_standing)
        if alternative["status"] == "readable":
            correction = f"This value names a formal Evidence identity. Its exact scientific read handle is {alternative['id']}"
    return {"requested_id": requested, "status": "not_found", "reason": "not_found_in_mission", "correction": correction}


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
    for row in facts["retained_history"]:
        if (
            row["source_family"] == "capture_annotations"
            and baseline < int(row["project_commit"]) <= cut
        ):
            events.setdefault(
                ("capture-annotation", str(row["identity"])),
                set(),
            ).add("new" if int(row["revision"]) == 1 else "advanced")
    capture_origins = {
        str(row["capture_id"]): row
        for row in facts.get("raw_capture_origins", ())
        if row["mission_id"] == service._mission_id
        and int(row["project_commit"]) <= cut
    }
    for capture_id, row in capture_origins.items():
        if baseline < int(row["project_commit"]):
            events.setdefault(("capture", capture_id), set()).add("new")
    result = []
    for (kind, identity), changes in sorted(events.items()):
        if kind not in {*OWNER_KINDS, "capture", "capture-annotation"}:
            continue
        if kind == "capture":
            if identity not in capture_origins:
                continue
            handle = _handle("capture", identity)
            result.append(
                {
                    "kind": kind,
                    "id": handle,
                    "before_handle": None,
                    "current_handle": handle,
                    "changes": [
                        value
                        for value in ("new", "advanced", "retired")
                        if value in changes
                    ],
                }
            )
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
        if (lineage is None or "root_thread_id" not in lineage) and isinstance(root_thread, str) and root_thread:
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
    from .mission_discovery import MODES, normalize
    if selection["mode"] in MODES:
        return normalize(selection)
    result = {key: deep_thaw(value) for key, value in selection.items() if key != "cursor"}
    if result["mode"] in HISTORICAL_RETRIEVE_MODES:
        result.setdefault("source_families", list(HISTORICAL_SOURCE_FAMILIES))
        result["source_families"] = sorted(result["source_families"])
        if result["mode"] in {"history_inventory", "history_search"}:
            result.setdefault("revision_scope", "retained_history")
        if result["mode"] == "history_read":
            result.setdefault("include_raw_bodies", False)
        for name in ("fields", "relationship_kinds"):
            if name in result:
                result[name] = sorted(result[name])
        return result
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


def _cursor_query(selection: Mapping[str, Any]) -> dict[str, Any]:
    """Bind source selection, not the explanation or size of the next page."""
    return {
        key: value for key, value in _normalized(selection).items()
        if key not in {"purpose", "page_size"}
    }


def _search_fields(service: Any, owner: Mapping[str, Any], fields: list[str]) -> dict[str, str]:
    from .owner_content_projection import project_root_owner_fields

    values = project_root_owner_fields(owner["reference"], owner["document"])
    return {field: values[field] for field in fields}


def _indexed_position(value: int | str | None) -> Any:
    """Unwrap an index seek only after the existing caller/cut MAC is checked."""
    if value is None or value == 0:
        return None
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
    except (TypeError, ValueError):
        parsed = None
    if not isinstance(parsed, Mapping) or set(parsed) != {"owner_content_after", "index_binding"}:
        _error("mission_retrieval_cursor_invalid", "Indexed search continuation is invalid.")
    return parsed["owner_content_after"]


def _index_binding(batch: Mapping[str, Any]) -> dict[str, Any]:
    return {"source_project_commit": batch["source_project_commit"],
            "projection_profile_digest": batch["owner_content_index"]["projection_profile_digest"]}


def _validate_indexed_binding(position: int | str | None, batch: Mapping[str, Any]) -> None:
    if position is not None and position != 0:
        # The outer root/delegated MAC binds caller, query and scientific cut.
        # Serving pages can change or be reclaimed without changing that cut's
        # results. Bind their semantic projection, not an obsolete physical root.
        _indexed_position(position)
        retained = json.loads(position)["index_binding"]
        if retained == _index_binding(batch):
            return
        # Accept an already issued, MAC-authenticated pre-conversion cursor.
        # Validate its descriptor metadata without trying to load deleted pages;
        # the next continuation is emitted in the logical-cut format above.
        if isinstance(retained, Mapping) and set(retained) == {"descriptor_authentication_commit", "owner_content_index"}:
            from .owner_content_index import validate_descriptor
            authentication_commit = retained["descriptor_authentication_commit"]
            if (type(authentication_commit) is int
                    and batch["source_project_commit"] <= authentication_commit <= batch["descriptor_authentication_commit"]):
                try:
                    validate_descriptor(retained["owner_content_index"],
                                        batch["owner_content_index"]["projection_profile_digest"])
                except (TypeError, ValueError):
                    pass
                else:
                    return
        _error("mission_retrieval_cursor_invalid", "Indexed search logical cut or projection binding changed.")


def _seal_indexed_position(batch: Mapping[str, Any]) -> str:
    return canonical_json_bytes({"owner_content_after": deep_thaw(batch["next_after"]),
                                 "index_binding": _index_binding(batch)}).decode("utf-8")


def _indexed_search_page(
    service: Any, selection: Mapping[str, Any], *, cut: int,
    position: int | str | None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Read only authenticated lexical candidates, then check the real strings.

    Missing access is an explicit failure. This function deliberately has no
    owner/capture scan fallback and does not change the default nine families.
    """
    projections: dict[tuple[Any, ...], Mapping[str, str]] = {}

    def projection_key(candidate: Mapping[str, Any]) -> tuple[Any, ...]:
        reference = candidate["reference"]
        return tuple(reference[name] for name in ("kind", "identity", "revision", "payload_sha256")) + (
            candidate["origin_project_commit"], candidate["source_origin_project_commit"],
            candidate["projection_commit"],
        )

    def selected_projection(candidate: Mapping[str, Any], values: Mapping[str, str]) -> None:
        key = projection_key(candidate)
        if key in projections or set(values) != set(selection["fields"]) or any(
            not isinstance(value, str) for value in values.values()
        ):
            raise WorkspaceIntegrityError("indexed root search projection handoff differs")
        projections[key] = values

    batch = service._store.read_owner_content_search_page(
        mission_id=service._mission_id,
        projection_variant="root",
        kinds=tuple(selection["kinds"]), fields=tuple(selection["fields"]),
        query=str(selection["query"]), source_project_commit=cut,
        revision_scope="current_at_cut", after=_indexed_position(position),
        page_size=int(selection["page_size"]),
        selected_projection=selected_projection,
    )
    _validate_indexed_binding(position, batch)
    result: list[dict[str, Any]] = []
    folded = str(selection["query"]).casefold()
    for candidate in batch["items"]:
        reference = candidate["reference"]
        kind, identity = str(reference["kind"]), str(reference["identity"])
        if kind == "capture":
            # The Store authenticates the complete cut-dependent metadata
            # projection; captured artifact bodies are never searched here.
            item = deep_thaw(candidate["capture_descriptor"])
        else:
            owner = _owner(service, kind, identity, int(reference["revision"]))
            if owner is None or owner.get("recovery_internal") is not None:
                raise WorkspaceIntegrityError("indexed root source is outside its Mission")
            if owner["reference"] != reference:
                raise WorkspaceIntegrityError("indexed root source reference changed")
            item = {"id": _ref_handle(reference), "kind": kind, "title": identity,
                    "completeness": "preview", "trust_class": "semantic_owner_descriptor"}
        # The stronger root owner/Session checks above remain mandatory. Their
        # exact authenticated reference now matches the Store's same-snapshot
        # projection, so rendering those strings again adds no new authority.
        values = projections.pop(projection_key(candidate), None)
        if values is None:
            raise WorkspaceIntegrityError("indexed root search lost its selected projection")
        matched = [field for field in selection["fields"]
                   if folded in values[field].casefold()]
        if not matched or sorted(matched) != sorted(candidate["matched_fields"]):
            raise WorkspaceIntegrityError("owner content index differs from authenticated search projection")
        item["match_provenance"] = [
            {"field": field, "query": selection["query"]} for field in matched
        ]
        if kind != "capture":
            value = values[matched[0]]
            offset = value.casefold().find(folded)
            item["preview"] = value[max(0, offset - 100):offset + len(folded) + 200]
        result.append(item)
    if projections:
        raise WorkspaceIntegrityError("indexed root search returned unused projections")
    more = bool(batch["has_more"])
    after = batch["next_after"]
    if more and after is None:
        raise WorkspaceIntegrityError("indexed root search lost its exact continuation")
    sealed = _seal_indexed_position(batch) if more else None
    return result, sealed, more


def _discovery(service: Any, selection: Mapping[str, Any], facts: Mapping[str, Any], cut: int, checkpoint: Mapping[str, Any] | None) -> Iterator[dict[str, Any]]:
    kinds = set(selection["kinds"])
    for owner in _owners(service, facts, cut, kinds):
        ref = owner["reference"]
        item = {"id": _ref_handle(ref), "kind": str(ref["kind"]), "title": str(ref["identity"]), "completeness": "descriptor", "trust_class": "semantic_owner_descriptor"}
        yield item
    if "capture" in kinds:
        for item in _captures(service, facts, cut, checkpoint):
            yield item


def _indexed_inventory_page(
    service: Any, selection: Mapping[str, Any], *, cut: int,
    checkpoint: Mapping[str, Any] | None, position: int | str | None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Page sealed owner descriptors first, then the existing Capture view.

    Inventory does not need owner bodies. The index owns exact head selection
    at the pinned cut, including a continued cut after advance or retirement.
    Capture custody descriptors keep their own projection and follow owners;
    lexically merging their kind into the owner stream would change that order.
    """
    seek = _indexed_position(position)
    if seek is None:
        phase, after = "owners", None
    elif (isinstance(seek, Mapping) and set(seek) == {"phase", "after"}
          and seek["phase"] in {"owners", "captures"}):
        phase, after = seek["phase"], seek["after"]
    else:
        _error("mission_retrieval_cursor_invalid", "The indexed inventory cursor has an invalid phase.")
    kinds = tuple(kind for kind in selection["kinds"] if kind != "capture")
    with_captures = "capture" in selection["kinds"]
    page_size = int(selection["page_size"])
    page: list[dict[str, Any]] = []

    def continuation(batch: Mapping[str, Any], phase: str, after: Any) -> str:
        return _seal_indexed_position({**batch, "next_after": {"phase": phase, "after": after}})

    if phase == "owners" and kinds:
        batch = service._store.read_owner_content_inventory_page(
            mission_id=service._mission_id, projection_variant="root", kinds=kinds,
            source_project_commit=cut, revision_scope="current_at_cut",
            after=after, page_size=page_size,
        )
        _validate_indexed_binding(position, batch)
        for item in batch["items"]:
            reference = item["reference"]
            page.append({"id": _ref_handle(reference), "kind": str(reference["kind"]),
                         "title": str(reference["identity"]), "completeness": "descriptor",
                         "trust_class": "semantic_owner_descriptor"})
        if batch["has_more"]:
            if batch["next_after"] is None:
                raise WorkspaceIntegrityError("indexed inventory lost its owner continuation")
            return page, continuation(batch, "owners", batch["next_after"]), True
        if with_captures and len(page) == page_size:
            return page, continuation(batch, "captures", None), True
    if with_captures:
        batch = service._store.read_owner_content_capture_page(
            mission_id=service._mission_id, source_project_commit=cut,
            checkpoint_project_commit=None if checkpoint is None else int(checkpoint["project_commit_no"]),
            after=after if phase == "captures" else None,
            page_size=page_size - len(page), examination_limit=_NATIVE_EXAMINATION_QUANTUM,
            matches=lambda descriptor: True,
        )
        _validate_indexed_binding(position, batch)
        page.extend(deep_thaw(item) for item in batch["items"])
        if batch["has_more"]:
            if batch["next_after"] is None:
                raise WorkspaceIntegrityError("indexed inventory lost its Capture continuation")
            return page, continuation(batch, "captures", batch["next_after"]), True
    elif phase == "captures":
        _error("mission_retrieval_cursor_invalid", "The indexed inventory cursor selected an absent Capture phase.")
    return page, None, False


def _checkpoint_items(service: Any, checkpoint: Mapping[str, Any] | None, section: str) -> Iterator[dict[str, Any]]:
    if checkpoint is None:
        return
    document = checkpoint["document"]
    fields = ("transitive_owner_refs", "causal_pointers", "unresolved_pointers", "pending_capture_locators")
    if section == "summary":
        counts = (
            {field: len(document[field]) for field in fields}
            if document["schema_version"] == 1
            else dict(service._store.read_continuation_checkpoint_counts(checkpoint))
        )
        yield {"checkpoint_id": checkpoint["checkpoint_id"], "mission_root_handle": _ref_handle(document["mission_root"]), "strategy_root_handle": _ref_handle(document["strategy_root"]),
               "predecessor_checkpoint_id": None if document["predecessor_checkpoint"] is None else document["predecessor_checkpoint"]["checkpoint_id"],
               "counts": counts}
        return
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
    else:
        sections = service._store.read_continuation_checkpoint_sections(
            checkpoint, sections=(section,),
        )
    if section == "transitive_owner_refs":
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


_NATIVE_OWNER_ORDER = (
    "branch",
    "candidate",
    "capture-annotation",
    "context",
    "evidence",
    "mission",
    "session",
    "strategy",
)
_NATIVE_HORIZON_KEYS = (*_NATIVE_OWNER_ORDER, "capture")
_NATIVE_EXAMINATION_QUANTUM = 256


def _native_position(
    value: int | str | None,
) -> tuple[Mapping[str, int] | None, Mapping[str, Any] | None]:
    if value is None:
        return None, None
    if not isinstance(value, str):
        _error(
            "mission_retrieval_cursor_invalid",
            "The native root query cursor does not carry a seek continuation.",
        )
    try:
        position = json.loads(value)
    except (TypeError, ValueError):
        _error(
            "mission_retrieval_cursor_invalid",
            "The native root query cursor has an invalid seek continuation.",
        )
    if (
        not isinstance(position, Mapping)
        or set(position) != {"horizon", "seek"}
        or not isinstance(position["horizon"], Mapping)
        or set(position["horizon"]) != set(_NATIVE_HORIZON_KEYS)
        or position["seek"] is not None
        and not isinstance(position["seek"], Mapping)
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The native root query cursor has an invalid seek continuation.",
        )
    horizon: dict[str, int] = {}
    for key in _NATIVE_HORIZON_KEYS:
        item = position["horizon"][key]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            _error(
                "mission_retrieval_cursor_invalid",
                "The native root query cursor has an invalid key horizon.",
            )
        horizon[key] = item
    return horizon, position["seek"]


def _seal_native_position(
    horizon: Mapping[str, int],
    seek: Mapping[str, Any],
) -> str:
    return canonical_json_bytes(
        {"horizon": deep_thaw(horizon), "seek": deep_thaw(seek)}
    ).decode("utf-8")


def _native_owner_candidates(
    service: Any,
    *,
    kinds: set[str],
    cut: int,
    horizon: Mapping[str, int],
    after: Mapping[str, Any] | None,
) -> Iterator[tuple[Mapping[str, Any] | None, Mapping[str, Any]]]:
    requested = tuple(kind for kind in _NATIVE_OWNER_ORDER if kind in kinds)
    if not requested:
        return
    continuation = after
    while True:
        page = service._store.read_root_owner_page(
            kinds=requested,
            cut_project_commit=cut,
            horizon=horizon,
            after=continuation,
            limit=1,
        )
        scanned = page["scanned_through"]
        if scanned is None:
            return
        key = {
            "kind": str(scanned["kind"]),
            "rowid": int(scanned["rowid"]),
            "identity": str(scanned["identity"]),
        }
        eligible: Mapping[str, Any] | None = None
        for record in page["records"]:
            owner = deep_thaw(record["owner"])
            if (
                owner is not None
                and owner.get("mission_id") == service._mission_id
                and owner.get("recovery_internal") is None
            ):
                eligible = owner
        yield eligible, key
        continuation = page["next_after"]
        if continuation is None:
            return


def _native_capture_descriptor(
    service: Any,
    material: Mapping[str, Any],
    *,
    checkpoint: Mapping[str, Any] | None,
) -> dict[str, Any]:
    from .owner_content_capture import build_capture_descriptor

    return build_capture_descriptor(material, checkpoint=checkpoint)


def _native_capture_candidates(
    service: Any,
    *,
    cut: int,
    checkpoint: Mapping[str, Any] | None,
    horizon: Mapping[str, int],
    after: Mapping[str, Any] | None,
) -> Iterator[tuple[dict[str, Any] | None, Mapping[str, Any]]]:
    continuation = after
    while True:
        page = service._store.read_root_capture_page(
            mission_id=service._mission_id,
            cut_project_commit=cut,
            horizon=horizon,
            after=continuation,
            limit=1,
        )
        scanned = page["scanned_through"]
        if scanned is None:
            return
        descriptor = None
        for material in page["records"]:
            descriptor = _native_capture_descriptor(
                service,
                material,
                checkpoint=checkpoint,
            )
        key = {"rowid": int(scanned["rowid"]), "identity": str(scanned["identity"])}
        yield descriptor, key
        continuation = page["next_after"]
        if continuation is None:
            return


def _native_capture_matches(
    selection: Mapping[str, Any],
    item: Mapping[str, Any],
) -> bool:
    if (
        selection["view"] == "failed_interval_or_late_output"
        and not item["failed_interval_or_late_output"]
    ):
        return False
    if any(
        key in selection and item[field] not in selection[key]
        for key, field in (
            ("epoch_ids", "origin_epoch_id"),
            ("capture_kinds", "capture_kind"),
            ("origin_epoch_states", "origin_epoch_state"),
            ("late_classifications", "late_classification"),
        )
    ):
        return False
    if any(
        selection[key] != "any" and item[key] != selection[key]
        for key in ("cut_relation", "pending_state")
    ):
        return False
    lineage = item["native_lineage"] or {}
    if "thread_ids" in selection and not set(selection["thread_ids"]) & set(
        lineage.values()
    ):
        return False
    return selection.get("query", "").casefold() in canonical_json_bytes(
        item
    ).decode("utf-8").casefold()


def _native_discovery(
    service: Any,
    selection: Mapping[str, Any],
    *,
    cut: int,
    checkpoint: Mapping[str, Any] | None,
    horizon: Mapping[str, int],
    position: Mapping[str, Any] | None,
) -> Iterator[tuple[dict[str, Any] | None, Mapping[str, Any]]]:
    if position is not None and (
        set(position) != {"phase", "after"}
        or position["phase"] not in {"owners", "captures"}
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root discovery cursor has an invalid seek continuation.",
        )
    kinds = set(selection["kinds"])
    phase = "owners" if position is None else str(position["phase"])
    if phase == "owners":
        after = None if position is None else position["after"]
        if after is not None and (
            not isinstance(after, Mapping)
            or set(after) != {"kind", "rowid", "identity"}
            or after["kind"] not in kinds
            or isinstance(after["rowid"], bool)
            or not isinstance(after["rowid"], int)
            or after["rowid"] < 1
            or not isinstance(after["identity"], str)
            or not after["identity"]
        ):
            _error(
                "mission_retrieval_cursor_invalid",
                "The root discovery owner continuation is invalid.",
            )
        for owner, key in _native_owner_candidates(
            service,
            kinds=kinds,
            cut=cut,
            horizon=horizon,
            after=after,
        ):
            if owner is None:
                yield None, {"phase": "owners", "after": key}
                continue
            ref = owner["reference"]
            item = {
                "id": _ref_handle(ref),
                "kind": str(ref["kind"]),
                "title": str(ref["identity"]),
                "completeness": "descriptor",
                "trust_class": "semantic_owner_descriptor",
            }
            yield item, {"phase": "owners", "after": key}
    if "capture" not in kinds:
        return
    capture_after = (
        None
        if phase == "owners"
        else position["after"] if position is not None else None
    )
    if capture_after is not None and (
        not isinstance(capture_after, Mapping)
        or set(capture_after) != {"rowid", "identity"}
        or isinstance(capture_after["rowid"], bool)
        or not isinstance(capture_after["rowid"], int)
        or capture_after["rowid"] < 1
        or not isinstance(capture_after["identity"], str)
        or not capture_after["identity"]
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root discovery Capture continuation is invalid.",
        )
    for item, capture_id in _native_capture_candidates(
        service,
        cut=cut,
        checkpoint=checkpoint,
        horizon=horizon,
        after=capture_after,
    ):
        if item is None:
            yield None, {"phase": "captures", "after": capture_id}
            continue
        yield item, {"phase": "captures", "after": capture_id}


def _indexed_changes_page(
    service: Any, selection: Mapping[str, Any], *, cut: int,
    baseline: int, position: int | str | None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    after = None
    if position is not None:
        try:
            if not isinstance(position, str):
                raise ValueError()
            after = json.loads(position)
            if (not isinstance(after, list) or len(after) != 2
                    or not all(isinstance(value, str) and value for value in after)
                    or after[0] not in selection["kinds"]):
                raise ValueError()
        except (ValueError, TypeError):
            _error("mission_retrieval_cursor_invalid", "The indexed change continuation is invalid.")
    result = service._store.read_owner_content_changes_page(
        mission_id=service._mission_id, baseline_project_commit=baseline,
        cut_project_commit=cut, kinds=tuple(selection["kinds"]),
        relations=tuple(selection["relations"]), after=after,
        page_size=selection["page_size"], examination_limit=_NATIVE_EXAMINATION_QUANTUM,
    )
    more = bool(result["has_more"])
    next_after = result["next_after"]
    if more != (next_after is not None) or result["source_project_commit"] != cut:
        raise WorkspaceIntegrityError("indexed changes lost their fixed-cut continuation")
    return ([deep_thaw(item) for item in result["items"]],
            None if next_after is None else canonical_json_bytes(list(next_after)).decode("utf-8"),
            more)


def _native_changes(
    service: Any,
    selection: Mapping[str, Any],
    *,
    cut: int,
    baseline: int,
    horizon: Mapping[str, int],
    position: Mapping[str, Any] | None,
) -> Iterator[tuple[dict[str, Any] | None, Mapping[str, Any]]]:
    """Compare bounded current owner pages at the checkpoint and fixed cut."""

    if position is not None and (
        set(position) != {"phase", "after"}
        or position["phase"] != "changes"
        or not isinstance(position["after"], Mapping)
        or set(position["after"]) != {"kind", "rowid", "identity"}
        or position["after"].get("kind") not in set(selection["kinds"])
        or isinstance(position["after"].get("rowid"), bool)
        or not isinstance(position["after"].get("rowid"), int)
        or position["after"]["rowid"] < 1
        or not isinstance(position["after"].get("identity"), str)
        or not position["after"]["identity"]
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root change cursor has an invalid seek continuation.",
        )
    continuation = None if position is None else position["after"]
    while True:
        page = service._store.read_root_change_page(
            mission_id=service._mission_id,
            baseline_project_commit=baseline,
            cut_project_commit=cut,
            kinds=tuple(selection["kinds"]),
            relations=tuple(selection["relations"]),
            horizon=horizon,
            after=continuation,
            limit=1,
        )
        emitted = False
        for record in page["records"]:
            item = deep_thaw(record)
            record_position = item.pop("position")
            yield item, {"phase": "changes", "after": record_position}
            emitted = True
        if not emitted and page["scanned_through"] is not None:
            yield None, {
                "phase": "changes",
                "after": deep_thaw(page["scanned_through"]),
            }
        if page["exhausted"]:
            return
        continuation = page["next_after"]
        if continuation is None:
            raise WorkspaceIntegrityError(
                "native root change page lost its seek continuation"
            )


def _native_hooks(
    service: Any,
    selection: Mapping[str, Any],
    *,
    cut: int,
    horizon: Mapping[str, int],
    position: Mapping[str, Any] | None,
) -> Iterator[tuple[dict[str, Any] | None, Mapping[str, Any]]]:
    """Seek authenticated hook items without reopening an active owner."""

    def valid_reference(value: Any, *, kind: str | None = None) -> bool:
        return (
            isinstance(value, Mapping)
            and set(value) == {"kind", "identity", "revision", "payload_sha256"}
            and (kind is None or value.get("kind") == kind)
            and isinstance(value.get("kind"), str)
            and isinstance(value.get("identity"), str)
            and bool(value.get("identity"))
            and not isinstance(value.get("revision"), bool)
            and isinstance(value.get("revision"), int)
            and value["revision"] >= 1
            and isinstance(value.get("payload_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", value["payload_sha256"]) is not None
        )

    hook_fields = {
        field
        for specifications in _ROOT_HOOK_FIELD_CLASSES.values()
        for _hook_class, field in specifications
    }

    def valid_descriptor(value: Any, *, family: str) -> bool:
        keys = {
            "owner_reference",
            "origin_project_commit",
            "root_digest",
            "entry_count",
        }
        if family == "hook_item":
            keys.add("field_counts")
        return (
            isinstance(value, Mapping)
            and set(value) == keys
            and valid_reference(
                value.get("owner_reference"),
                kind="strategy" if family == "strategy_connection" else None,
            )
            and isinstance(value.get("root_digest"), str)
            and re.fullmatch(r"[0-9a-f]{64}", value["root_digest"]) is not None
            and not isinstance(value.get("origin_project_commit"), bool)
            and isinstance(value.get("origin_project_commit"), int)
            and 1 <= value["origin_project_commit"] <= cut
            and not isinstance(value.get("entry_count"), bool)
            and isinstance(value.get("entry_count"), int)
            and value["entry_count"] >= 0
            and (
                family != "hook_item"
                or isinstance(value.get("field_counts"), Mapping)
                and set(value["field_counts"]) == hook_fields
                and all(
                    not isinstance(count, bool)
                    and isinstance(count, int)
                    and count >= 0
                    for count in value["field_counts"].values()
                )
                and sum(value["field_counts"].values()) == value["entry_count"]
            )
        )

    def valid_owner_key(value: Any) -> bool:
        return (
            isinstance(value, Mapping)
            and set(value) == {"kind", "rowid", "identity"}
            and value.get("kind") in set(selection["owner_kinds"])
            and not isinstance(value.get("rowid"), bool)
            and isinstance(value.get("rowid"), int)
            and value["rowid"] >= 1
            and isinstance(value.get("identity"), str)
            and bool(value.get("identity"))
        )

    if position is not None and (
        not isinstance(position, Mapping)
        or set(position) != {"phase", "after", "hook_after", "strategy"}
        or position.get("phase") != "hooks"
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root hook cursor has an invalid seek continuation.",
        )
    after = None if position is None else position["after"]
    hook_after = None if position is None else position["hook_after"]
    strategy = (
        deep_thaw(
            service._store.read_root_hook_strategy_descriptor(
                mission_id=service._mission_id,
                cut_project_commit=cut,
            )
        )
        if position is None
        else position["strategy"]
    )
    if after is not None and not valid_owner_key(after):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root hook owner continuation is invalid.",
        )
    if (
        not isinstance(strategy, Mapping)
        or set(strategy) != {"mission_reference", "connection_index"}
        or not valid_reference(strategy.get("mission_reference"), kind="mission")
        or strategy["mission_reference"].get("identity") != service._mission_id
        or not valid_descriptor(
            strategy.get("connection_index"), family="strategy_connection"
        )
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root hook Strategy continuation is invalid.",
        )
    if hook_after is not None and (
        not isinstance(hook_after, Mapping)
        or set(hook_after)
        != {"owner", "descriptor", "hook_class", "semantic_field", "item_index"}
        or not valid_owner_key(hook_after.get("owner"))
        or not valid_descriptor(hook_after.get("descriptor"), family="hook_item")
        or hook_after["descriptor"]["owner_reference"].get("kind")
        != hook_after["owner"].get("kind")
        or hook_after["descriptor"]["owner_reference"].get("identity")
        != hook_after["owner"].get("identity")
        or hook_after.get("hook_class") not in set(selection["hook_classes"])
        or not isinstance(hook_after.get("semantic_field"), str)
        or isinstance(hook_after.get("item_index"), bool)
        or not isinstance(hook_after.get("item_index"), int)
        or hook_after["item_index"] < -1
    ):
        _error(
            "mission_retrieval_cursor_invalid",
            "The root hook item continuation is invalid.",
        )

    def owner_rows(
        *, continuation: Mapping[str, Any] | None,
    ) -> Iterator[tuple[Mapping[str, Any] | None, Mapping[str, Any]]]:
        requested = tuple(
            kind for kind in _NATIVE_OWNER_ORDER
            if kind in set(selection["owner_kinds"])
            and kind in _ROOT_HOOK_FIELD_CLASSES
        )
        while requested:
            page = service._store.read_root_owner_page(
                kinds=requested,
                cut_project_commit=cut,
                horizon=horizon,
                after=continuation,
                limit=1,
                include_hook_index=True,
            )
            scanned = page["scanned_through"]
            if scanned is None:
                return
            key = {
                "kind": str(scanned["kind"]),
                "rowid": int(scanned["rowid"]),
                "identity": str(scanned["identity"]),
            }
            selected = None
            for record in page["records"]:
                owner = deep_thaw(record["owner"])
                if (
                    owner.get("mission_id") == service._mission_id
                    and owner.get("recovery_internal") is None
                    and "hook_index" in record
                ):
                    selected = {
                        "owner": owner,
                        "descriptor": deep_thaw(record["hook_index"]),
                    }
            yield selected, key
            continuation = page["next_after"]
            if continuation is None:
                return

    query = selection.get("query", "").casefold()

    def project_owner(
        *, key: Mapping[str, Any], descriptor: Mapping[str, Any],
        start: tuple[str, str, int] | None,
    ) -> Iterator[tuple[dict[str, Any] | None, Mapping[str, Any]]]:
        reference = descriptor["owner_reference"]
        owner_kind = str(reference["kind"])
        specs = tuple(
            (hook_class, field)
            for hook_class in selection["hook_classes"]
            for candidate_class, field in _ROOT_HOOK_FIELD_CLASSES.get(
                owner_kind, ()
            )
            if candidate_class == hook_class
        )
        start_spec, start_index = 0, 0
        if start is not None:
            target = (start[0], start[1])
            try:
                start_spec = specs.index(target)
            except ValueError:
                _error(
                    "mission_retrieval_cursor_invalid",
                    "The root hook continuation selected an unavailable field.",
                )
            field_count = int(descriptor["field_counts"][target[1]])
            if start[2] >= field_count:
                _error(
                    "mission_retrieval_cursor_invalid",
                    "The root hook continuation lies beyond its selected field.",
                )
            start_index = start[2] + 1

        links = service._store.read_root_strategy_connections(
            descriptor=strategy["connection_index"],
            owner_reference=reference,
        )
        relation_excluded = (
            selection["strategy_relation"] == "directly_referenced" and not links
        ) or (
            selection["strategy_relation"] == "not_directly_referenced" and links
        )
        if relation_excluded:
            if start is not None:
                _error(
                    "mission_retrieval_cursor_invalid",
                    "The root hook continuation no longer matches its Strategy relation.",
                )
            return

        if start is None:
            first = next(
                (
                    (hook_class, field)
                    for hook_class, field in specs
                    if int(descriptor["field_counts"][field]) > 0
                ),
                None,
            )
            if first is not None:
                yield None, {
                    "phase": "hooks",
                    "after": after,
                    "hook_after": {
                        "owner": deep_thaw(key),
                        "descriptor": deep_thaw(descriptor),
                        "hook_class": first[0],
                        "semantic_field": first[1],
                        "item_index": -1,
                    },
                    "strategy": deep_thaw(strategy),
                }

        for spec_ordinal, (hook_class, field) in enumerate(
            specs[start_spec:], start=start_spec
        ):
            index_start = start_index if spec_ordinal == start_spec else 0
            for item_index in range(
                index_start, int(descriptor["field_counts"][field])
            ):
                value = deep_thaw(
                    service._store.read_root_hook_item(
                        descriptor=descriptor,
                        hook_class=hook_class,
                        semantic_field=field,
                        item_index=item_index,
                    )
                )
                source_item_index = item_index
                if owner_kind == "candidate" and field == "genealogy":
                    if (
                        not isinstance(value, Mapping)
                        or set(value) != {"source_item_index", "authored_value"}
                        or isinstance(value["source_item_index"], bool)
                        or not isinstance(value["source_item_index"], int)
                        or value["source_item_index"] < 0
                        or not isinstance(value["authored_value"], Mapping)
                        or value["authored_value"].get("relation") != "recombines"
                    ):
                        raise WorkspaceIntegrityError(
                            "Candidate recombination hook index value is invalid"
                        )
                    source_item_index = int(value["source_item_index"])
                    value = deep_thaw(value["authored_value"])
                row = None
                if query in canonical_json_bytes(value).decode(
                    "utf-8"
                ).casefold():
                    row = {
                        "hook_class": hook_class,
                        "owner_handle": (
                            f"{owner_kind}:{reference['identity']}@"
                            f"{reference['revision']}"
                        ),
                        "semantic_field": field,
                        "json_pointer": f"/{field}/{source_item_index}",
                        "value": value,
                        "strategy_connections": deep_thaw(links),
                    }
                yield row, {
                    "phase": "hooks",
                    "after": after,
                    "hook_after": {
                        "owner": deep_thaw(key),
                        "descriptor": deep_thaw(descriptor),
                        "hook_class": hook_class,
                        "semantic_field": field,
                        "item_index": item_index,
                    },
                    "strategy": deep_thaw(strategy),
                }

    if hook_after is not None:
        if dict(hook_after["owner"]) == after:
            _error(
                "mission_retrieval_cursor_invalid",
                "The root hook continuation already consumed its owner.",
            )
        yield from project_owner(
            key=hook_after["owner"],
            descriptor=hook_after["descriptor"],
            start=(
                str(hook_after["hook_class"]),
                str(hook_after["semantic_field"]),
                int(hook_after["item_index"]),
            ),
        )
        after = hook_after["owner"]
        yield None, {
            "phase": "hooks", "after": deep_thaw(after),
            "hook_after": None, "strategy": deep_thaw(strategy),
        }

    for selected, key in owner_rows(continuation=after):
        if selected is not None:
            descriptor = selected["descriptor"]
            if not valid_descriptor(descriptor, family="hook_item"):
                raise WorkspaceIntegrityError(
                    "root hook owner lost its derived index commitment"
                )
            yield from project_owner(
                key=key, descriptor=descriptor, start=None,
            )
        after = key
        yield None, {
            "phase": "hooks", "after": deep_thaw(after),
            "hook_after": None, "strategy": deep_thaw(strategy),
        }

def _research_selected_context(
    service: Any, selection: Mapping[str, Any], *, cut: int,
    indexed_owner: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from .context_revision import context_reference_projection, validate_context_source_selection
    from .executive_orientation import source_qualification_document

    kind, identity, revision = service._parse_retrieval_id(str(selection["id"]))
    # A comparison may already have authenticated this exact version at this
    # cut. Reuse the internal owner, never a projection supplied on the wire.
    owner = indexed_owner
    if owner is None:
        owner = service._store.read_indexed_observation_owner(
            mission_id=service._mission_id, kind=kind, identity=identity,
            revision=revision, source_project_commit=cut,
        )
    if (owner is None or owner["owner"]["mission_id"] != service._mission_id
            or owner["project_commit"] > cut or kind != "context"
            or (indexed_owner is not None and _ref_handle(owner["owner"]["reference"]) != selection["id"])):
        _error("research_read_material_unavailable", "The selected Context revision is not available in this Mission at the read cut.")
    document = owner["owner"]["document"]
    chosen = selection["selection"]
    try:
        validate_context_source_selection(owner["owner"]["reference"], chosen)
        if document.get("schema_version") != 3:
            raise ValueError("selected scientific Context reads require a v3 Context")
        # This owner validates the complete Context and every selected key. The
        # qualification projector may omit missing keys for its partial-view
        # caller, so it must not be used alone for an exact requested read.
        context_reference_projection(
            document, purpose="discovery",
            treatment_ids=chosen.get("treatment_ids"),
            whole_context=chosen["mode"] == "whole_context",
        )
    except (ValueError, TypeError) as exc:
        _error("research_read_selection_invalid", str(exc))
    item = {"requested_id": selection["id"], "status": "readable",
            "id": _ref_handle(owner["owner"]["reference"]), "kind": "context", "title": identity,
            "readable_content": canonical_json_bytes(source_qualification_document("context", document, chosen)).decode("utf-8"),
            "completeness": "complete_declared_semantic_projection", "trust_class": "semantic_owner_projection"}
    return {"mode": "selected_context", "purpose": selection["purpose"], "items": [item], "next_cursor": None}


@operation_timing_stage("read_selection")
def research_retrieve(
    service: Any, selection: Mapping[str, Any], *, caller: Mapping[str, Any],
    research_query_context: Mapping[str, Any],
    project_commit_cut: int | None = None,
    participant_snapshot=None,
) -> tuple[dict[str, Any], int]:
    """Read within the caller's held snapshot; never enter the root console.

    The public family boundary supplies its actual caller authority. Shared
    workers bind their lineage; the fixed operator reader binds its authenticated
    source incarnation. Both retain ordinary custody/index semantics. An explicit
    cut must agree with any continuation, rather than relabeling older results.
    """
    from .mission_operation_contract import HISTORICAL_RETRIEVE_MODES, HISTORICAL_SOURCE_FAMILIES, RETRIEVE

    if (not isinstance(research_query_context, Mapping)
        or set(research_query_context) != {"cursor_mac_key"}
        or not isinstance(research_query_context["cursor_mac_key"], str)
        or re.fullmatch(r"[0-9a-f]{64}", research_query_context["cursor_mac_key"]) is None):
        _error("research_read_context_invalid", "Research reads require their private Host signing context.")
    signing_id = "research-query:" + research_query_context["cursor_mac_key"]
    current = service._store.read_root_retrieval_cut()
    cut = int(current["project_commit"])
    if project_commit_cut is not None:
        if type(project_commit_cut) is not int or not 0 <= project_commit_cut <= cut:
            _error("research_read_cut_invalid", "Research read cut is outside the held source snapshot.")
        cut = project_commit_cut
        service._store.read_root_retrieval_cut(cut_project_commit=cut)
    query = {key: deep_thaw(value) for key, value in selection.items() if key != "cursor"}
    mode = str(query["mode"])
    from .discovery_collections import DEFAULT_DELIVERY, RESUME_PREFIX, participant_wait
    wait = (participant_wait(service, *participant_snapshot) if participant_snapshot is not None
            and mode in ("discover", "discover_batch", "discovery_status", "source_read", "compare") else None)
    inquiry = mode == "discover" and selection.get("cursor", "").startswith(RESUME_PREFIX)
    # Participants use either the shared reader or the executive's root
    # interface. Keep the fixed observer and direct Epoch single-reader
    # contracts intact. Never infer delivery from availability of a pause probe.
    worker_reader = ("participant_id" in caller or "child_thread_id" in caller
                     or "participant_binding" in caller.get("root_reader", {}))
    single_default = DEFAULT_DELIVERY if worker_reader else "complete"

    def cursor_scope(entry, *, grouped=False):
        if grouped:
            # One-reader normalization would conflate an omitted collection
            # with an explicit project read and erase the original selection.
            return {"schema_version": "mathematical_research.discovery_remaining.v1",
                    **deep_thaw(caller), "query": {k: v for k, v in entry.items()
                                                  if k not in ("purpose", "delivery", "cursor")}}
        return {"schema_version": "mathematical_research.research_read_cursor_scope.v3",
                **deep_thaw(caller), "query": _cursor_query(entry)}

    cut_binding = None

    def sign(entry, position, *, grouped=False):
        nonlocal cut_binding
        if cut_binding is None:
            basis = service._store.read_root_retrieval_cut(cut_project_commit=cut)
            cut_binding = {key: basis[key] for key in ("root_digest", "transition_head_digest", "canonical_authority_digest")}
        return service._store.issue_historical_read_cursor(
            grant_id=signing_id, scope=cursor_scope(entry, grouped=grouped),
            position=canonical_json_bytes({"cut": cut, "cut_binding": cut_binding, "position": position}).decode("utf-8"),
        )

    # Route before normalization erases the distinction between an explicit
    # project scope and ordinary exploration. Existing method cursors,
    # including earlier project continuations, still name a single reader.
    if mode in ("discover", "discover_batch", "discovery_status") and "cursor" not in selection:
        from .discovery_collections import explore
        grouped = explore(service, query, cut=cut, sign=sign, single_default=single_default, wait=wait)
        if grouped is not None:
            return grouped, cut
    from .mission_discovery import MODES as DISCOVERY_MODES
    if not inquiry and (mode in {"search", "canonical_items"} or mode in DISCOVERY_MODES):
        query = _normalized(query)
    elif mode in HISTORICAL_RETRIEVE_MODES:
        query = _normalized(query)
    continuation = None
    if selection.get("cursor") is not None:
        try:
            def authenticate(entry):
                return service._store.read_historical_read_cursor(
                    str(selection["cursor"]).removeprefix(RESUME_PREFIX) if inquiry else str(selection["cursor"]),
                    grant_id=signing_id, scope=cursor_scope(entry, grouped=inquiry),
                )

            # An automatic question has two signed methods for the same words.
            # If the caller omitted the method again, the cursor itself can
            # authenticate the other preview. Never reinterpret explicit scope,
            # text syntax, deeper ranking, a changed query or a different caller.
            recovered_preview = False
            try:
                raw = authenticate(query)
            except ValueError:
                if inquiry or mode != "discover" or selection.keys() & {
                        "matching", "text_mode", "exclude", "bibliography", "source_ids", "ranking_depth"}:
                    raise
                query = _normalized({**selection, "matching": "description"})
                raw = authenticate(query)
                recovered_preview = True
            decoded = json.loads(raw)
            if (not isinstance(decoded, dict) or set(decoded) != {"cut", "cut_binding", "position"}
                or type(decoded["cut"]) is not int or not 0 <= decoded["cut"] <= cut
                or (project_commit_cut is not None and decoded["cut"] != project_commit_cut)):
                raise ValueError("invalid research continuation")
            cut = decoded["cut"]
            fixed = service._store.read_root_retrieval_cut(cut_project_commit=cut)
            if decoded["cut_binding"] != {key: fixed[key] for key in ("root_digest", "transition_head_digest", "canonical_authority_digest")}:
                raise ValueError("research source cut changed")
            continuation = decoded["position"]
            if recovered_preview and (not isinstance(continuation, dict) or "preview_candidates" not in continuation):
                raise ValueError("only an automatic preview can supply its omitted matching method")
        except (ValueError, TypeError, KeyError, UnicodeError):
            _error("research_read_cursor_invalid",
                   "Research continuation no longer matches this exact caller/Epoch/query/cut. "
                   "Copy coverage.resume unchanged, or use a method's own selection and next_cursor or details_cursor.")
    if inquiry:
        from .discovery_collections import resume
        return resume(service, query, cut=cut, position=continuation, sign=sign, wait=wait), cut
    if mode in DISCOVERY_MODES:
        from .mission_discovery import retrieve
        with operation_timing_stage("read_discovery"):
            if mode == "discover":
                from .discovery_collections import single_page
                from .mission_bridge_worker import discovery_pause_probe
                delivery = selection.get("delivery", single_default)
                if delivery != "complete" or discovery_pause_probe() is not None:
                    return single_page(service, query, cut=cut, position=continuation,
                                       delivery=delivery, sign=sign, wait=wait), cut
            result, continuation = retrieve(service, query, cut=cut, position=continuation, wait=wait)
    elif mode in {"compare", "contributions"}:
        if service._store.read_metadata()["schema_version"] not in {12, 13}:
            _error("research_read_index_unavailable", "These selections require the authenticated owner index.")
        if mode == "compare":
            from .scientific_comparison import compare
            result, continuation = compare(service, query, cut=cut, position=continuation, sign=sign,
                                           reader=caller.get("participant_id"), wait=wait)
        else:
            from .contribution_retrieval import contributions
            result, continuation = contributions(service, query, cut=cut, position=continuation)
    elif mode == "canonical_items":
        from .canonical_items import canonical_item_page
        page = canonical_item_page(service, cut=cut, after=continuation, limit=query["page_size"])
        continuation = page["next_after"]
        result = {"mode": mode, "purpose": query["purpose"],
                  "scope": {"basis": "current_at_first_page", "checkpoint_id": None, "selection": query},
                  "completeness": "exhausted" if continuation is None else "page",
                  "state": "present" if page["items"] else "none",
                  "items": page["items"], "next_cursor": None}
    elif mode == "read":
        indexed = ("participant_id" in caller and service._store.read_metadata()["schema_version"] in {12, 13})
        owners = {} if indexed else None
        result = {"mode": mode, "purpose": query["purpose"],
                  "scope": {"basis": "exact_selection", "checkpoint_id": None, "selection": query},
                  "completeness": "exhausted", "state": "present",
                  "items": _ordinary_read_items(service, query["ids"], cut=cut, indexed_owners=owners),
                  "next_cursor": None}
        if owners:
            from .scientific_comparison import source_checks
            with operation_timing_stage("read_navigation"):
                notices = source_checks(service, result["items"], owners, cut=cut,
                                        reader=caller.get("participant_id"))
            if notices:
                result["source_checks"] = notices
    elif mode == "selected_context":
        result = _research_selected_context(service, query, cut=cut)
    elif mode == "search":
        with operation_timing_stage("read_search"):
            page, continuation, more = _indexed_search_page(service, query, cut=cut, position=continuation)
        result = {"mode": mode, "purpose": query["purpose"],
                  "scope": {"basis": "current_at_first_page", "checkpoint_id": None, "selection": query},
                  "completeness": "page" if more else "exhausted", "state": "present" if page else "none",
                  "items": page, "next_cursor": None}
    else:
        historical_query = deep_thaw(query)
        if continuation is not None:
            historical_query["cursor"] = continuation
        with operation_timing_stage("read_history"):
            historical = service._execute_scientific_history_read(
                historical_query, project_commit_cut=cut,
                cursor_mac_key=research_query_context["cursor_mac_key"],
            )
        result = deep_thaw(historical["result"])
        continuation = result["next_cursor"]
        result["next_cursor"] = None
    if mode in {"read", "search", "history_read", "history_search"}:
        _attach_working_record_navigation(service, result["items"], cut=cut, known_current=mode == "search")
    if continuation is not None:
        result["next_cursor"] = sign(query, continuation)
    return result, cut


def root_retrieve(service: Any, selection: Mapping[str, Any], *, executive_epoch_id: str | None,
                  root_query_context: Mapping[str, Any] | None = None,
                  participant_authority: Any = None) -> dict[str, Any]:
    """Execute a validated model query under one read snapshot, with live authority."""
    mode = str(selection["mode"])
    if root_query_context is not None and (not isinstance(root_query_context, Mapping) or set(root_query_context) != {"cursor_mac_key"} or not isinstance(root_query_context["cursor_mac_key"], str) or re.fullmatch(r"[0-9a-f]{64}", root_query_context["cursor_mac_key"]) is None):
        _error("mission_retrieval_context_invalid", "The private root query context is invalid.")
    key = None if root_query_context is None else str(root_query_context["cursor_mac_key"])
    with ExitStack() as snapshot:
        snapshot.enter_context(service._store.direct_recovery_read_scope())
        cut_profile = service._store.read_root_retrieval_cut()
        mission = service._require_mission()
        if mission["lifecycle"] != "active" or mission["effective"] is not True:
            _error(
                "mission_interface_mission_fenced",
                "Mission is fenced or no longer effective.",
            )
        authority = (service._participant_authority_in_snapshot(participant_authority.binding)
                     if participant_authority is not None else service._direct_epoch_authority(
                         executive_epoch_id, root_retrieval_cut=cut_profile))
        if authority is None:
            _error("executive_epoch_unavailable", "No current Executive Epoch authorizes retrieval.")
        from .mission_discovery import MODES as DISCOVERY_MODES
        if mode == "canonical_items" or mode in DISCOVERY_MODES:
            if key is None:
                _error("mission_retrieval_context_required", "This cut-bound research query requires its private Host query context.")
            caller = ({"participant_binding": deep_thaw(authority.binding)}
                      if participant_authority is not None else
                      {"epoch_id": authority.executive_epoch_id, "root_thread_id": authority.goal_thread_id})
            result, _ = research_retrieve(service, selection, caller={"root_reader": caller},
                                         research_query_context={"cursor_mac_key": key},
                                         participant_snapshot=(snapshot, authority) if participant_authority is not None else None)
            return result
        if mode == "publication_result":
            result = service._store.read_scientific_publication_result(
                mission_id=service._mission_id, command_id=str(selection["command_id"]),
            )
            if result is None:
                return {
                    "mode": "publication_result", "command_id": str(selection["command_id"]),
                    "state": "not_committed_at_observed_cut",
                    "observed_project_commit": int(cut_profile["project_commit"]),
                    "pending_status": "unknown",
                }
            return deep_thaw(result)
        if mode == "read":
            cut = int(cut_profile["project_commit"])
            items = _ordinary_read_items(service, selection["ids"], cut=cut)
            _attach_working_record_navigation(service, items, cut=cut)
            return {"mode": mode, "purpose": selection["purpose"], "scope": {"basis": "exact_selection", "checkpoint_id": None, "selection": deep_thaw(selection)}, "completeness": "exhausted", "state": "present", "items": items, "next_cursor": None}
        if mode in HISTORICAL_RETRIEVE_MODES and key is None:
            _error("mission_retrieval_context_required", "Root history retrieval requires its private Host signing context.")
        query = _normalized(selection)
        cut = int(cut_profile["project_commit"])
        # History uses its own authenticated source cut, not a checkpoint's
        # materialization or Capture dependency replay.
        checkpoint = None if mode in HISTORICAL_RETRIEVE_MODES else _checkpoint(service, selection.get("checkpoint_id"))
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
                if mode in HISTORICAL_RETRIEVE_MODES and checkpoint_id is not None:
                    raise ValueError()
                checkpoint = None if checkpoint_id is None else _checkpoint(service, checkpoint_id)
                token = envelope["token"]
            except (ValueError, TypeError, KeyError, UnicodeError):
                _error("mission_retrieval_cursor_invalid", "The root query cursor is malformed or stale; refresh this query.")
            cut_profile = service._store.read_root_retrieval_cut(
                cut_project_commit=cut
            )
        basis = "immutable_checkpoint" if mode == "checkpoint" else "current_at_first_page"
        proof = None
        proof_fingerprint = None
        if mode == "proof_attention":
            from .executive_orientation import proof_attention_in_snapshot
            proof = proof_attention_in_snapshot(service)
            proof_fingerprint = hashlib.sha256(canonical_json_bytes(proof)).hexdigest()
            basis = "live_proof_attention"
        store_route = str(cut_profile["route"])
        indexed_changes = (mode == "changes_since_checkpoint"
                           and service._store.read_metadata()["schema_version"] in {12, 13})
        indexed_captures = (mode == "captures"
                            and store_route == "migrated_root5_exhaustive_compatibility"
                            and service._store.read_metadata()["schema_version"] in {12, 13})
        indexed_inventory = (mode == "inventory"
                             and store_route == "migrated_root5_exhaustive_compatibility"
                             and service._store.read_metadata()["schema_version"] in {12, 13})
        if indexed_inventory:
            cursor_route = "authenticated_owner_then_capture_inventory"
        elif indexed_captures:
            cursor_route = "authenticated_capture_inventory"
        elif indexed_changes:
            cursor_route = "authenticated_retained_identity_changes"
        elif mode == "search":
            cursor_route = "authenticated_owner_content_index"
        elif mode in HISTORICAL_RETRIEVE_MODES:
            cursor_route = "retained_scientific_history"
        elif mode == "checkpoint":
            cursor_route = (
                "checkpoint_compact_direct"
                if checkpoint is not None
                and checkpoint["document"].get("schema_version") == 2
                and query["section"] == "unresolved_pointers"
                else "checkpoint_explicit_materialization"
            )
        elif mode == "proof_attention":
            cursor_route = "live_proof_projection"
        else:
            cursor_route = store_route
        caller = ({"participant_binding": deep_thaw(authority.binding)}
                  if participant_authority is not None else
                  {"epoch_id": authority.executive_epoch_id, "root_thread_id": authority.goal_thread_id,
                   "bound_event_digest": authority.bound_event_digest, "mission_root": deep_thaw(authority.mission_root)})
        scope = {"mission_id": service._mission_id, **caller,
                 "cursor_version": 3, "query": _cursor_query(query), "cut": cut, "cut_binding": {
                     "root_digest": cut_profile["root_digest"],
                     "transition_head_digest": cut_profile["transition_head_digest"],
                     "canonical_authority_digest": cut_profile["canonical_authority_digest"],
                 }, "route": cursor_route, "checkpoint_id": checkpoint_id, "proof_fingerprint": proof_fingerprint}
        position: int | str | None = None
        if token is not None:
            try:
                position = service._store.read_historical_read_cursor(token, grant_id="root-query:" + key, scope=scope)
            except (ValueError, TypeError):
                _error("mission_retrieval_cursor_invalid", "The root query cursor no longer matches this exact query, authority or signing generation.")
        native = store_route == "native_root6_indexed"
        native_modes = {
            "inventory",
            "changes_since_checkpoint",
            "hooks",
            "captures",
        }
        page: list[dict[str, Any]] = []
        more = False
        next_position: int | str | None = None
        historical_result = None
        if mode in HISTORICAL_RETRIEVE_MODES:
            historical_query = deep_thaw(query)
            if position is not None:
                if not isinstance(position, str):
                    _error("mission_retrieval_cursor_invalid", "The root history cursor has an invalid continuation.")
                historical_query["cursor"] = position
            historical = service._execute_scientific_history_read(
                historical_query, project_commit_cut=cut, cursor_mac_key=key,
            )
            historical_result = deep_thaw(historical["result"])
            next_position = historical_result["next_cursor"]
            more = next_position is not None
        elif mode == "search":
            page, next_position, more = _indexed_search_page(
                service, query, cut=cut, position=position,
            )
        elif indexed_inventory:
            page, next_position, more = _indexed_inventory_page(
                service, query, cut=cut, checkpoint=checkpoint, position=position,
            )
        elif indexed_captures:
            batch = service._store.read_owner_content_capture_page(
                mission_id=service._mission_id, source_project_commit=cut,
                checkpoint_project_commit=None if checkpoint is None else int(checkpoint["project_commit_no"]),
                after=_indexed_position(position), page_size=int(query["page_size"]),
                examination_limit=_NATIVE_EXAMINATION_QUANTUM,
                matches=lambda descriptor: _native_capture_matches(query, descriptor),
            )
            _validate_indexed_binding(position, batch)
            page = [deep_thaw(item) for item in batch["items"]]
            more = bool(batch["has_more"])
            next_position = _seal_indexed_position(batch) if more else None
        elif indexed_changes:
            if checkpoint is not None:
                page, next_position, more = _indexed_changes_page(
                    service, query, cut=cut,
                    baseline=int(checkpoint["project_commit_no"]), position=position,
                )
        elif native and mode in native_modes:
            horizon, seek = _native_position(position)
            if horizon is None:
                horizon = deep_thaw(
                    service._store.read_root_retrieval_horizon(
                        cut_project_commit=cut
                    )
                )
            if mode == "inventory":
                native_rows = _native_discovery(
                    service,
                    query,
                    cut=cut,
                    checkpoint=checkpoint,
                    horizon=horizon,
                    position=seek,
                )
            elif mode == "changes_since_checkpoint":
                native_rows = iter(()) if checkpoint is None else _native_changes(
                    service,
                    query,
                    cut=cut,
                    baseline=int(checkpoint["project_commit_no"]),
                    horizon=horizon,
                    position=seek,
                )
            elif mode == "hooks":
                native_rows = _native_hooks(
                    service,
                    query,
                    cut=cut,
                    horizon=horizon,
                    position=seek,
                )
            else:
                if seek is not None and (
                    set(seek) != {"phase", "after"}
                    or seek["phase"] != "captures"
                    or not isinstance(seek["after"], Mapping)
                    or set(seek["after"]) != {"rowid", "identity"}
                    or isinstance(seek["after"].get("rowid"), bool)
                    or not isinstance(seek["after"].get("rowid"), int)
                    or seek["after"]["rowid"] < 1
                    or not isinstance(seek["after"].get("identity"), str)
                    or not seek["after"]["identity"]
                ):
                    _error(
                        "mission_retrieval_cursor_invalid",
                        "The root Capture cursor has an invalid seek continuation.",
                    )
                native_rows = (
                    (
                        item
                        if item is not None and _native_capture_matches(query, item)
                        else None,
                        {"phase": "captures", "after": capture_position},
                    )
                    for item, capture_position in _native_capture_candidates(
                        service,
                        cut=cut,
                        checkpoint=checkpoint,
                        horizon=horizon,
                        after=None if seek is None else seek["after"],
                    )
                )
            last_examined = seek
            examination_budget = _NATIVE_EXAMINATION_QUANTUM
            examined = 0
            rows = iter(native_rows)
            while examined < examination_budget:
                try:
                    row, row_position = next(rows)
                except StopIteration:
                    break
                examined += 1
                if row is not None and len(page) == query["page_size"]:
                    if last_examined is None:
                        raise WorkspaceIntegrityError(
                            "native root pagination lost its pre-match seek position"
                        )
                    next_position = _seal_native_position(horizon, last_examined)
                    more = True
                    break
                last_examined = row_position
                if row is not None:
                    page.append(deep_thaw(row))
            else:
                try:
                    row, row_position = next(rows)
                except StopIteration:
                    pass
                else:
                    if last_examined is None:
                        raise WorkspaceIntegrityError(
                            "native root pagination lost its examination seek position"
                        )
                    next_position = _seal_native_position(horizon, last_examined)
                    more = True
        else:
            if position is None:
                ordinal_position = 0
            elif isinstance(position, int) and not isinstance(position, bool):
                ordinal_position = position
            else:
                _error(
                    "mission_retrieval_cursor_invalid",
                    "The exhaustive root query cursor has an invalid position.",
                )
            if mode == "inventory":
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
            for index, row in enumerate(rows):
                if index < ordinal_position:
                    continue
                if len(page) == query["page_size"]:
                    more = True
                    break
                page.append(deep_thaw(row))
            if more:
                next_position = ordinal_position + len(page)
        next_cursor = None
        if more:
            if key is None:
                _error("mission_retrieval_context_required", "Root pagination requires its private Host signing context.")
            if next_position is None:
                raise WorkspaceIntegrityError(
                    "root query pagination lost its exact continuation"
                )
            sealed = service._store.issue_historical_read_cursor(grant_id="root-query:" + key, scope=scope, position=next_position)
            next_cursor = base64.urlsafe_b64encode(canonical_json_bytes({"cut": cut, "checkpoint_id": checkpoint_id, "token": sealed})).decode("ascii").rstrip("=")
        if historical_result is not None:
            # Never expose the inner history cursor without the root's live
            # Epoch/query/cut binding, including after a fresh facade opens.
            historical_result["next_cursor"] = next_cursor
            if mode in {"history_read", "history_search"}:
                _attach_working_record_navigation(service, historical_result["items"], cut=cut)
            return historical_result
        if mode == "search":
            _attach_working_record_navigation(service, page, cut=cut, known_current=True)
        result = {"mode": mode, "purpose": query["purpose"], "scope": {"basis": basis, "checkpoint_id": checkpoint_id, "selection": query},
                  "completeness": "page" if more else "exhausted", "state": "no_checkpoint" if checkpoint is None and mode in {"checkpoint", "changes_since_checkpoint"} else "present" if page else "none",
                  "items": page, "next_cursor": next_cursor}
        if proof is not None:
            result["admitted_result"] = deep_thaw(proof["admitted_result"])
        return result
